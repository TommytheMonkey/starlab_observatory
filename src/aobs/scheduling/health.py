"""/radio-health: functional checks, each PASS / WARNING / FAIL / UNKNOWN with an action.

Nothing here opens an SDR. The SDRplay enumeration (through the API service, no device open)
is skipped while any RSP1B recording may be active.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import pathlib
import re
import shutil
import tempfile
from typing import Any

from sqlalchemy import and_, select

from ..timeutil import fmt_clock
from ..db.schema import artifacts, proc_attempts, sched_jobs
from .status import _run, holders, storage, unit_state
from .store import HOLDING, Scheduler

NEEDED_WITHIN_H = 2            # an unplugged receiver is a problem only with a recording booked this soon


def check(area: str, name: str, status: str, detail: str, action: str = "") -> dict[str, str]:
    return {"area": area, "check": name, "status": status, "detail": detail, "action": action}


def health(s: Scheduler, service: Any = None, processor: Any = None) -> dict[str, Any]:
    now = s.clock()
    out: list[dict[str, str]] = []

    # ---------------------------------------------------------------- hardware
    from ..hardware import rtlsdr
    rtls = rtlsdr.list_rtl_devices()
    serials = [d.serial for d in rtls]
    unplugged: list[str] = []
    for rx in s.receivers.values():
        p = s.presence(rx)
        if p.connected is False:
            # Unplugged is normal (not every receiver fits at once). It matters only when a recording needs it soon.
            soon = s.jobs(receiver=rx.id, status=["scheduled"], start=now, end=now + dt.timedelta(hours=NEEDED_WITHIN_H))
            if not soon:
                unplugged.append(rx.id)
                continue
            first = min(soon, key=lambda j: str(j["record_start"]))
            out.append(check("hardware", f"{rx.id} detected", "FAIL",
                             f"unplugged, and {first.get('target') or first['job_name']} is booked on it at "
                             f"{fmt_clock(first['record_start'])}" + (f" (+{len(soon) - 1} more)" if len(soon) > 1 else ""),
                             "plug it in, or move the recording to another receiver"))
            continue
        out.append(check("hardware", f"{rx.id} detected", {True: "PASS"}.get(p.connected, "UNKNOWN"), p.detail,
                         "sudo systemctl restart sdrplay.service (only between recordings)"
                         if p.connected is None and p.reason == "api_unavailable" else ""))
    if unplugged:
        names = sorted(unplugged, key=lambda r: [int(t) if t.isdigit() else t for t in re.split(r"(\d+)", r)])
        out.append(check("hardware", "unplugged receivers", "PASS",
                         f"{len(names)} unplugged, nothing booked on them in the next {NEEDED_WITHIN_H} h: {', '.join(names)}"))
    dup = sorted({x for x in serials if serials.count(x) > 1})
    out.append(check("hardware", "unique RTL-SDR serials", "FAIL" if dup else "PASS",
                     f"duplicates: {dup}" if dup else f"{len(serials)} RTL-SDR(s): {', '.join(serials)}",
                     "reprogram one EEPROM serial (rtl_eeprom -s) so locks cannot be confused" if dup else ""))
    usb_ports = receiver_usb_ports(s)
    for rid, p in usb_ports.items():
        if not (isinstance(p, dict) and p.get("status") == "not_connected"):     # unplugged: said once above
            out.append(usb_port_check(rid, p))
    rc, klog = _run(["journalctl", "-k", "--since", "-24h", "--no-pager", "-q"], 15)
    if rc == 0:
        errs = [ln for ln in klog.splitlines() if re.search(r"usb .*(error|reset|disconnect)|over-current", ln, re.I)]
        out.append(check("hardware", "USB errors (24 h kernel log)", "WARNING" if errs else "PASS",
                         f"{len(errs)} USB error/reset/disconnect line(s)" + (f"; last: {errs[-1][-120:]}" if errs else ""),
                         "look for a failing hub, cable or power supply" if errs else ""))
    else:
        out.append(check("hardware", "USB errors", "UNKNOWN", "kernel log not readable"))
    rsps = [rx for rx in s.receivers.values() if rx.driver == "sdrplay" and not rx.remote]
    busy = [rx.id for rx in rsps if s.sdrplay_recording_window(rx)]
    if busy:
        out.append(check("hardware", "SDRplay API enumeration", "UNKNOWN", f"skipped: a {', '.join(busy)} recording window is open"))
    elif rsps:
        from ..hardware import sdrplay
        found = sdrplay.api_find(20)
        missing = [rx.id for rx in rsps if rx.serial not in found.serials]
        out.append(check("hardware", "SDRplay API enumeration", "PASS" if found.ok and not missing else
                         "FAIL" if found.ok else "UNKNOWN", found.detail + (f"; missing {missing}" if found.ok and missing else ""),
                         "" if found.ok and not missing else "sudo systemctl restart sdrplay.service between recordings; "
                         "check SoapySDRPlay3 is installed"))

    from .rxhealth import latest
    for rx in s.receivers.values():
        if rx.driver != "rtlsdr":
            continue
        h = latest(s, rx.id)
        if h is None:
            out.append(check("hardware", f"{rx.id} IQ health", "UNKNOWN", "no assessed recording in the last 14 days"))
            continue
        st = {"healthy": "PASS", "weak_signal": "WARNING", "possible_overload": "WARNING",
              "suspicious_flat": "FAIL", "capture_failure": "FAIL",
              "repeating_buffer": "FAIL"}.get(h["status"], "WARNING")   # basic-check statuses
        gr = (h.get("gain_response") or {}).get("note")
        rep = (f"; repeats every {h['period_bytes']:,} bytes ({h['period_ms']} ms)"
               + (f", first found {h['first_offset_s']:g} s in" if h.get("first_offset_s") else "")) if h.get("period_bytes") else ""
        if h.get("source") == "pretest":
            detail = f"{h['label']}: pre-pass check of {h['recording_id']} ({fmt_clock(h['at'], day=True)}){rep}"
        else:
            detail = (f"{h['label']} in {h['recording_id']} ({fmt_clock(h['at'], day=True)}): RMS {h['rms_dbfs']} dBFS, "
                      f"spread {h['sample_spread_lsb']} LSB, {h['unique_codes'][0]}/{h['unique_codes'][1]} I/Q codes, "
                      f"gain {h['requested_gain_db']} dB{rep}" + (f"; {gr}" if gr else "")
                      + (f"; tuner {h['tuner_status']}" if h.get("tuner_status") else ""))
        out.append(check("hardware", f"{rx.id} IQ health", st, detail,
                         "the dongle is replaying one USB buffer: unplug it (or power off its hub port) for ~10 s between "
                         "passes; a software reset does not clear it" if h["status"] == "repeating_buffer" else
                         {"FAIL": "possible stuck receiver: record ~30 s at two gains when idle; if unchanged, reconnect its "
                                  "USB cable between passes (never during one)",
                          "WARNING": "check gain and RF path"}.get(st, "")))

    # ---------------------------------------------------------------- software
    out.append(check("software", "broker", "PASS", f"answering (pid {os.getpid()})"))
    if service is not None:
        lp = getattr(service, "last_plan", {}) or {}
        age = (now - dt.datetime.fromisoformat(lp["at"])).total_seconds() if lp.get("at") else None
        errs = [k for k, v in lp.items() if isinstance(v, dict) and v.get("error")]
        st = "PASS" if age is not None and age < 900 and not errs else ("UNKNOWN" if age is None else "WARNING")
        out.append(check("software", "planner", st, f"last plan {int(age)} s ago" if age is not None else "not run yet"
                         + (f"; errors for {errs}" if errs else ""), "see broker log" if st == "WARNING" else ""))
        lc = getattr(service, "last_calendar", {}) or {}
        if not lc:
            out.append(check("software", "Google Calendar sync", "UNKNOWN", "no sync yet (or calendar disabled)"))
        elif isinstance(lc.get("error"), str):
            out.append(check("software", "Google Calendar sync", "FAIL", lc["error"][:200],
                             "check the OAuth token (aobs calendar auth) and network"))
        else:
            out.append(check("software", "Google Calendar sync", "WARNING" if lc.get("error") else "PASS",
                             f"last sync {fmt_clock(lc.get('at'), day=True)}: {lc.get('create', 0)} created, {lc.get('update', 0)} "
                             f"updated, {lc.get('error', 0)} errors"))
    sd = shutil.which(s.settings.get("satdump_path", "satdump")) or s.settings.get("satdump_path")
    rc, txt = _run([sd], 20) if sd and os.path.exists(sd) else (127, "missing")
    ok = "Usage" in txt or "pipeline name" in txt
    out.append(check("software", "SatDump runs", "PASS" if ok else "FAIL",
                     "binary starts and answers (no-argument run)" if ok else txt[-160:],
                     "" if ok else "reinstall satdump"))
    need = {"meteor_m2-x_lrpt", "noaa_apt"}
    miss = need - set(s.pipelines)
    out.append(check("software", "SatDump pipelines", "WARNING" if miss else "PASS",
                     f"{len(s.pipelines)} pipelines" + (f"; missing {sorted(miss)}" if miss else "")))
    out.append(check("software", "SatDump invocation", "PASS",
                     "decodes run with --disable_multi_modules (the fused mode skips the demodulator in this build)"))
    atest = shutil.which(s.settings.get("atest_path") or "atest")
    out.append(check("software", "Direwolf (APRS decoding)", "PASS" if atest else "WARNING",
                     atest or "atest not on PATH: APRS downlinks are recorded but not decoded",
                     "" if atest else "sudo apt install direwolf"))
    for b in ("rtl_sdr", "SoapySDRUtil"):
        out.append(check("software", f"{b} installed", "PASS" if shutil.which(b) else "FAIL", shutil.which(b) or "not on PATH"))
    out.append(check("software", "sdrplay.service", "PASS" if unit_state("sdrplay.service") == "active" else "FAIL",
                     unit_state("sdrplay.service")))
    for rx in s.receivers.values():
        if rx.legacy_unit:
            st = unit_state(rx.legacy_unit)
            want = rx.mode in ("legacy", "shadow")
            good = (st == "active") == want
            out.append(check("software", rx.legacy_unit, "PASS" if good else "FAIL",
                             f"{st} ({'expected active' if want else 'expected stopped'}: {rx.id} is {rx.mode})",
                             "" if good else ("start it, or migrate the receiver" if want else
                                              "it must not run after migration: sudo systemctl disable --now " + rx.legacy_unit)))
    rc, ntp = _run(["timedatectl", "show", "-p", "NTPSynchronized", "--value"], 5)
    out.append(check("scheduling", "clock synchronized (NTP)", "PASS" if ntp.strip() == "yes" else "FAIL",
                     f"NTPSynchronized={ntp.strip()}", "" if ntp.strip() == "yes" else "check systemd-timesyncd/chrony"))

    # ---------------------------------------------------------------- storage
    st = storage(s)
    out.append(check("storage", "data disk mounted", "PASS" if st.get("mounted") else "FAIL",
                     f"{st.get('path')} is on {st.get('mount_point')}" if st.get("mounted") else
                     f"{st.get('path')} is on the system disk (its data disk isn't mounted); recordings would fill it",
                     "" if st.get("mounted") else "mount the data disk before scheduling anything"))
    if "free_gb" in st:
        out.append(check("storage", "free space", {"HEALTHY": "PASS", "LOW": "WARNING"}.get(st["state"], "FAIL"),
                         f"{st['free_gb']} GB free of {st['total_gb']} GB", "" if st["state"] == "HEALTHY" else "free space under /data"))
        out.append(check("storage", "inodes", "PASS" if st["inodes_free_pct"] > 5 else "FAIL", f"{st['inodes_free_pct']}% free"))
    for d in {s.settings.get("default_output_root"), s.settings.get("auto_output_root"), str(s.config.data_root)} - {None}:
        p = pathlib.Path(d)
        try:
            p.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(dir=p, prefix=".healthcheck-"):
                pass
            out.append(check("storage", f"{d} writable", "PASS", "test file created and removed"))
        except OSError as exc:
            out.append(check("storage", f"{d} writable", "FAIL", str(exc), "fix ownership/permissions"))

    # ---------------------------------------------------------------- scheduling
    with s.engine.connect() as conn:
        rows = conn.execute(select(sched_jobs).where(and_(sched_jobs.c.status.in_(HOLDING),
                                                         sched_jobs.c.reservation_end > now))).mappings().all()
        overlaps = []
        by_dev: dict[str, list[Any]] = {}
        for r in rows:
            by_dev.setdefault(r["device_serial"], []).append(r)
        for dev, rs in by_dev.items():
            rs.sort(key=lambda r: r["reservation_start"])
            for a, b in zip(rs, rs[1:]):
                if b["reservation_start"] < a["reservation_end"] and not (a["source"] == b["source"] == "legacy"):
                    overlaps.append(f"{a['job_id']}/{b['job_id']} on {dev}")
        stuck = conn.execute(select(sched_jobs.c.job_id).where(and_(
            sched_jobs.c.status.in_(("preparing", "recording")), sched_jobs.c.record_end < now - dt.timedelta(minutes=10)))).scalars().all()
        unmarked = conn.execute(select(sched_jobs.c.job_id).where(and_(
            sched_jobs.c.executes.is_(True), sched_jobs.c.status == "scheduled",
            sched_jobs.c.record_end < now - dt.timedelta(minutes=2)))).scalars().all()
        missed = conn.execute(select(sched_jobs.c.job_id).where(and_(
            sched_jobs.c.status == "missed", sched_jobs.c.record_end > now - dt.timedelta(hours=24)))).scalars().all()
    out.append(check("scheduling", "overlapping reservations", "FAIL" if overlaps else "PASS",
                     "; ".join(overlaps) if overlaps else f"{len(rows)} reservations, none overlap on a device",
                     "cancel one of them" if overlaps else ""))
    out.append(check("scheduling", "stale running jobs", "FAIL" if stuck else "PASS",
                     f"{stuck} still preparing/recording >10 min after their end" if stuck else "none",
                     "restart the broker (it reconciles them) and check the capture log" if stuck else ""))
    out.append(check("scheduling", "unexecuted past jobs", "FAIL" if unmarked else "PASS",
                     f"{unmarked} passed without being executed" if unmarked else "none",
                     "the runner is not running" if unmarked else ""))
    out.append(check("scheduling", "missed recordings (24 h)", "WARNING" if missed else "PASS", f"{len(missed)} missed"))
    try:
        state = json.loads((s.config.data_root / "broker" / "lease.json").read_text() or "{}")
        stale = [r for r, l in state.items() if dt.datetime.fromisoformat(l["expires_at"]) < now - dt.timedelta(minutes=5)]
        out.append(check("scheduling", "stale receiver locks", "FAIL" if stale else "PASS",
                         f"expired leases still recorded: {stale}" if stale else f"{len(state)} active lease(s)"))
    except (OSError, ValueError, KeyError):
        out.append(check("scheduling", "stale receiver locks", "UNKNOWN", "lease state unreadable"))
    for rx in s.receivers.values():
        if rx.driver != "rtlsdr" or rx.remote or not s._present(rx):
            continue
        hs, unreadable = holders(rx)
        foreign = [h for h in hs if h["owner"] in ("SDR++", "other")]
        if foreign:
            out.append(check("scheduling", f"{rx.id} foreign users", "WARNING",
                             ", ".join(f"{h['owner']}[{h['pid']}]" for h in foreign),
                             "a process outside the broker holds it; scheduled jobs on it will fail until it exits"))

    # ---------------------------------------------------------------- processing
    with s.engine.connect() as conn:
        long = conn.execute(select(proc_attempts.c.attempt_id).where(and_(
            proc_attempts.c.status == "running",
            proc_attempts.c.started_at < now - dt.timedelta(seconds=int(s.settings.get("satdump_timeout_seconds", 3600)) * 2)))).scalars().all()
        failed = conn.execute(select(proc_attempts.c.attempt_id).where(and_(
            proc_attempts.c.status == "failed", proc_attempts.c.queued_at > now - dt.timedelta(hours=24)))).scalars().all()
        missing = conn.execute(select(artifacts.c.path).where(artifacts.c.deleted_at.is_(None))).scalars().all()
        badmeta = conn.execute(select(sched_jobs.c.job_id, sched_jobs.c.spec).where(
            sched_jobs.c.status.in_(("recorded", "completed")))).all()
    gone = [p for p in missing if not os.path.exists(p)]
    out.append(check("processing", "stuck attempts", "FAIL" if long else "PASS", f"{long}" if long else "none",
                     "/radio-cancel processing=<id>" if long else ""))
    out.append(check("processing", "failed attempts (24 h)", "WARNING" if failed else "PASS", f"{len(failed)} failed",
                     "/radio-results <recording> shows why" if failed else ""))
    out.append(check("processing", "indexed artifacts present", "WARNING" if gone else "PASS",
                     f"{len(gone)} indexed file(s) missing on disk" if gone else f"{len(missing)} artifacts present",
                     "retention removed them; the index marks them deleted on its next sweep" if gone else ""))
    bad = [j for j, sp in badmeta if not ((sp or {}).get("radio") or {}).get("sample_rate_hz")]
    out.append(check("processing", "recording metadata", "WARNING" if bad else "PASS",
                     f"{len(bad)} recording(s) without a sample rate: {bad[:5]}" if bad else "every recording has rate/format",
                     "correct with /radio-recordings ... or the metadata API" if bad else ""))
    order = {"FAIL": 0, "WARNING": 1, "UNKNOWN": 2, "PASS": 3}
    overall = min((c["status"] for c in out), key=lambda x: order[x]) if out else "UNKNOWN"
    return {"at": now.isoformat(), "overall": overall, "checks": sorted(out, key=lambda c: (order[c["status"]], c["area"])),
            "usb_ports": usb_ports}


def receiver_usb_ports(s: Scheduler) -> dict[str, Any]:
    """Each local receiver's USB path, hub and port, from sysfs only ([usb_hubs] in starlab.toml says which hubs
    are power-switchable; uhubctl is not run here)."""
    from ..hardware import usbports
    try:
        return usbports.receiver_ports(s.receivers.values(), usbports.policy_from_config(s.config.section("usb_hubs")))
    except Exception as exc:  # noqa: BLE001 - informational: never break the health report
        return {"error": str(exc)}


def usb_port_check(rid: str, p: dict[str, Any]) -> dict[str, str]:
    if not isinstance(p, dict) or "status" not in p:
        return check("hardware", "receiver USB ports", "UNKNOWN", str(p.get("error") if isinstance(p, dict) else p))
    if p["status"] == "not_connected":
        return check("hardware", f"{rid} USB port", "WARNING", "not connected")
    if p["status"] == "duplicate":
        return check("hardware", f"{rid} USB port", "FAIL", f"duplicate serial on {', '.join(p['duplicates'])}",
                     "reprogram one serial so the two cannot be confused")
    hub = "root hub" if p["root_hub"] else f"hub {p['hub']} ({p['hub_id']}{', ' + p['hub_product'] if p['hub_product'] else ''})"
    power = "power-switchable" if p["switchable"] else f"port not power-switchable: {p['switchable_detail']}"
    return check("hardware", f"{rid} USB port", "PASS", f"{p['path']}: {hub} port {p['port']}; {power}")
