"""Receiver health: a running process is not a healthy receiver. Each link of the chain is checked on its own:

  service   the RF log watch is running rtl_433 and its status file is fresh (not hung)
  sdr       rtl_433 has the SDR open: running, and no USB errors in the last 10 minutes
  lease     the watch holds the broker's lease on the receiver
  samples   samples reach rtl_433: its level lines ("Auto Level") keep coming
  hopping   the hop plan is followed: "Tuned to" lines every hop
  decoder   rtl_433 is using CPU (it is demodulating, not blocked)
  decodes   packets are decoded about as often as this receiver usually decodes them (per receiver and per band)
  noise     the measured noise floor at each frequency is near its own baseline at the same gain
  pipeline  the observatory's feed connection is delivering lines

Baselines come from the receiver's own history (`baseline_days`), so a naturally quiet band (R09 hears a few meters
a day) isn't reported, while a busy band going quiet is. Decode silence is judged against the usual rate: silent for
`quiet_factor` expected gaps (a chance of under 1 % for a steady rate at the default 5). Noise is compared only with
readings at the same frequency and tuner gain, because a gain change moves the floor by design.

States: ok, warn, bad, off (the watch isn't running: nothing is expected), unknown (no data or no baseline yet).
"""

from __future__ import annotations

import datetime as dt
import json
import statistics
from typing import Any

from .store import Store, five_min, hour_key, iso, parse

ORDER = {"ok": 0, "unknown": 0, "off": 0, "warn": 1, "bad": 2}
LABELS = {"service": "Service", "sdr": "SDR", "lease": "Receiver lease", "samples": "Samples", "hopping": "Hopping",
          "decoder": "Decoder", "decodes": "Decodes", "noise": "Noise floor", "pipeline": "Ingestion"}


def _c(key: str, state: str, detail: str, **extra: Any) -> dict[str, Any]:
    return {"key": key, "label": LABELS[key], "state": state, "detail": detail, **extra}


def _age(now: dt.datetime, s: str | None) -> float | None:
    t = parse(s)
    return (now - t).total_seconds() if t else None


def _dur(sec: float) -> str:
    if sec < 120:
        return f"{sec:.0f} s"
    if sec < 7200:
        return f"{sec / 60:.0f} min"
    return f"{sec / 3600:.1f} h"


def receiving_hours(st: Store, rx: str, since: dt.datetime, until: dt.datetime) -> float:
    """Hours the receiver was demodulating: 5-minute buckets that have a noise estimate."""
    r = st.one("SELECT COUNT(DISTINCT t) AS n FROM noise WHERE receiver=? AND t>=? AND t<?",
               (rx, five_min(since), five_min(until)))
    return (r["n"] if r else 0) / 12.0


def decode_rate(st: Store, rx: str, now: dt.datetime, band: str | None = None) -> dict[str, Any]:
    s = st.s
    since = now - dt.timedelta(days=s.baseline_days)
    hours = receiving_hours(st, rx, since, now)
    q = "SELECT COALESCE(SUM(transmissions),0) AS n FROM hourly WHERE receiver=? AND hour>=?"
    args: list[Any] = [rx, hour_key(since)]
    if band is not None:
        q += " AND band=?"
        args.append(band)
    tx = st.one(q, args)["n"]
    if hours < s.baseline_min_hours or tx < 3:
        return {"hours": round(hours, 1), "transmissions": tx, "per_hour": None, "limit_h": None}
    per_hour = tx / hours
    limit = min(s.quiet_max_h, max(s.quiet_min_h, s.quiet_factor / per_hour))
    return {"hours": round(hours, 1), "transmissions": tx, "per_hour": round(per_hour, 3), "limit_h": round(limit, 2)}


def _last_band_decode(st: Store, rx: str, band: str) -> str | None:
    r = st.one("SELECT MAX(at) AS t FROM packets WHERE receiver=? AND band=?", (rx, band))
    if r and r["t"]:
        return r["t"]
    r = st.one("SELECT MAX(hour) AS h FROM hourly WHERE receiver=? AND band=?", (rx, band))
    return f"{r['h']}:59:59.000Z" if r and r["h"] else None


def noise_status(st: Store, rx: dict[str, Any], now: dt.datetime) -> list[dict[str, Any]]:
    """Per frequency: the last noise_window_min against the median of the baseline window at the same gain."""
    s = st.s
    gain = rx.get("gain") or ""
    recent_from = five_min(now - dt.timedelta(minutes=s.noise_window_min))
    base_from = five_min(now - dt.timedelta(days=s.baseline_days))
    base_to = five_min(now - dt.timedelta(hours=1))
    out = []
    for r in st.q("SELECT freq_mhz, SUM(level_sum)/SUM(n) AS level FROM noise WHERE receiver=? AND t>=? "
                  "AND COALESCE(gain, ?)=? GROUP BY freq_mhz ORDER BY freq_mhz", (rx["name"], recent_from, gain, gain)):
        base = [b["m"] for b in st.q(
            "SELECT level_sum/n AS m FROM noise WHERE receiver=? AND freq_mhz=? AND t>=? AND t<? AND n>0 "
            "AND COALESCE(gain, ?)=?", (rx["name"], r["freq_mhz"], base_from, base_to, gain, gain))]
        level = round(r["level"], 1)
        item: dict[str, Any] = {"freq_mhz": r["freq_mhz"], "level": level, "gain": gain or None,
                                "baseline": None, "delta": None, "buckets": len(base), "state": "unknown"}
        if len(base) >= s.noise_min_buckets:
            med = statistics.median(base)
            item["baseline"], item["delta"] = round(med, 1), round(level - med, 1)
            d = level - med
            item["state"] = ("bad" if d >= 2 * s.noise_rise_db else "warn" if d >= s.noise_rise_db
                             else "warn" if d <= -s.noise_fall_db else "ok")
        if level >= s.noise_overload_db:
            item["state"] = "bad"
            item["overload"] = True
        out.append(item)
    return out


def checks(st: Store, rx: dict[str, Any], now: dt.datetime) -> list[dict[str, Any]]:
    s, name = st.s, rx["name"]
    running = rx.get("watch_state") in (None, "running")
    out: list[dict[str, Any]] = []
    # ---- service
    status_age = _age(now, rx.get("status_at"))
    if status_age is not None and status_age > s.status_stale_s:
        out.append(_c("service", "bad", f"The RF log watch hasn't updated its status for {_dur(status_age)}: "
                                        "the process may be hung (systemctl status starlab-rf-log)."))
        running = False
    elif rx.get("watch_state") == "error":
        out.append(_c("service", "bad", rx.get("watch_detail") or "The RF log watch reports an error."))
    elif not running:
        out.append(_c("service", "off", f"The RF log watch is {rx.get('watch_state')}"
                                        + (f": {rx['watch_detail']}" if rx.get("watch_detail") else "") + "."))
    else:
        out.append(_c("service", "ok", "The RF log watch is running rtl_433"
                                       + (f" (pid {rx['rtl433_pid']})" if rx.get("rtl433_pid") else "") + "."))
    if not running:
        for k in ("sdr", "lease", "samples", "hopping", "decoder", "decodes", "noise"):
            out.append(_c(k, "off", "Not expected while the watch isn't running."))
        out.append(_pipeline(rx, now, s) if not rx.get("connected")
                   else _c("pipeline", "off", "Connected; the feed is quiet while the watch is off."))
        return out
    # ---- sdr
    usb_age = _age(now, rx.get("last_usb_error_at"))
    if usb_age is not None and usb_age < 600:
        out.append(_c("sdr", "bad", f"USB error {_dur(usb_age)} ago: {rx.get('last_usb_error')}"))
    elif rx.get("rtl433_pid") or rx.get("watch_state") == "running":
        extra = f" ({rx['usb_errors']} USB errors since the observatory started)" if rx.get("usb_errors") else ""
        out.append(_c("sdr", "ok", "rtl_433 has the receiver open." + extra))
    else:
        out.append(_c("sdr", "unknown", "No status from the RF log watch yet."))
    # ---- lease
    exp = parse(rx.get("lease_expires"))
    if rx.get("lease_held") and (exp is None or exp > now):
        out.append(_c("lease", "ok", "Held" + (f" until {iso(exp)} (renewed)" if exp else "") + "."))
    elif rx.get("lease_held") is None:
        out.append(_c("lease", "unknown", "No lease state from the RF log watch."))
    else:
        out.append(_c("lease", "bad", "Running without a valid lease: a booked pass could open the receiver."))
    # ---- samples, hopping
    lvl_age = _age(now, rx.get("last_level_at"))
    since_conn = _age(now, rx.get("connected_at")) or 0
    samples_ok = True
    if lvl_age is None:
        state = "bad" if rx.get("connected") and since_conn > s.samples_stale_s else "unknown"
        samples_ok = state != "bad"
        out.append(_c("samples", state, "No level readings from rtl_433 since the feed connected."
                      if state == "bad" else "Waiting for rtl_433's first level reading."))
    elif lvl_age > s.samples_stale_s:
        samples_ok = False
        out.append(_c("samples", "bad", f"No level readings for {_dur(lvl_age)}: samples aren't reaching rtl_433 "
                                        "(USB stall, or rtl_433 blocked)."))
    else:
        out.append(_c("samples", "ok", f"Level readings {_dur(lvl_age)} ago."))
    plan = json.loads(rx.get("plan") or "[]") if isinstance(rx.get("plan"), str) else rx.get("plan") or []
    hop = float(rx.get("hop_s") or 0)
    tuned_age = _age(now, rx.get("last_tuned_at"))
    if len(plan) < 2 or not hop:
        out.append(_c("hopping", "ok" if plan else "unknown", "One frequency, no hopping." if plan else "No plan."))
    elif tuned_age is None:
        out.append(_c("hopping", "unknown", "No retune seen yet."))
    elif tuned_age > max(3 * hop, 60):
        out.append(_c("hopping", "warn", f"Last retune {_dur(tuned_age)} ago; the plan hops every {hop:.0f} s."))
    else:
        out.append(_c("hopping", "ok", f"Hopping {', '.join(plan)} every {hop:.0f} s; now "
                                       f"{rx.get('tuned_mhz') or '?'} MHz."))
    # ---- decoder
    cpu = rx.get("rtl433_cpu_pct")
    if cpu is None:
        out.append(_c("decoder", "unknown", "rtl_433's CPU use isn't readable."))
    elif cpu < s.decoder_min_cpu_pct:
        out.append(_c("decoder", "bad", f"rtl_433 used {cpu:.2f} % CPU: it isn't demodulating."))
    else:
        out.append(_c("decoder", "ok", f"rtl_433 at {cpu:.1f} % CPU."))
    # ---- decodes (the receiver, then each band that is usually busy)
    out.append(_decodes(st, rx, now, samples_ok))
    # ---- noise
    nz = noise_status(st, rx, now)
    worst = max(nz, key=lambda x: (ORDER[x["state"]], x.get("delta") or 0), default=None)
    if not nz:
        out.append(_c("noise", "unknown", "No noise readings in the last minutes.", freqs=nz))
    elif worst["state"] in ("warn", "bad"):
        parts = []
        for x in nz:
            if x["state"] not in ("warn", "bad"):
                continue
            if x.get("overload"):
                parts.append(f"{x['freq_mhz']} MHz at {x['level']} dBFS: near overload")
            elif x["delta"] is not None:
                parts.append(f"{x['freq_mhz']} MHz {x['level']} dB, {abs(x['delta'])} dB "
                             f"{'above' if x['delta'] > 0 else 'below'} its {s.baseline_days:.0f}-day median "
                             f"{x['baseline']}")
        out.append(_c("noise", worst["state"], "; ".join(parts) + f" (gain {rx.get('gain') or '?'}).", freqs=nz))
    elif all(x["state"] == "unknown" for x in nz):
        out.append(_c("noise", "unknown", "Building a baseline at this gain (3 h of readings per frequency).",
                      freqs=nz))
    else:
        out.append(_c("noise", "ok", "Within its usual range at every frequency.", freqs=nz))
    out.append(_pipeline(rx, now, s))
    return out


def _decodes(st: Store, rx: dict[str, Any], now: dt.datetime, samples_ok: bool) -> dict[str, Any]:
    s, name = st.s, rx["name"]
    rate = decode_rate(st, name, now)
    start = parse(rx.get("connected_at"))
    last = parse(rx.get("last_decode"))
    if last is None:                            # a backfilled or older database: the packets still say
        r = st.one("SELECT MAX(at) AS t FROM packets WHERE receiver=?", (name,))
        last = parse(r["t"]) if r else None
    since = last or start                       # a decode before an observatory restart still counts
    silent = (now - since).total_seconds() if since else 0.0
    limit_h = rate["limit_h"] if rate["limit_h"] is not None else s.quiet_alert_h
    usual = (f"usually {rate['per_hour']:.2f}/h over {rate['hours']:.0f} h receiving" if rate["per_hour"] is not None
             else f"no {s.baseline_days:.0f}-day baseline yet, limit {s.quiet_alert_h:.0f} h")
    bands = []
    for b in st.q("SELECT DISTINCT band FROM hourly WHERE receiver=? AND band!='' AND hour>=?",
                  (name, hour_key(now - dt.timedelta(days=s.baseline_days)))):
        br = decode_rate(st, name, now, b["band"])
        if br["per_hour"] is None or br["per_hour"] * 24 < s.band_min_per_day:
            continue
        lb = parse(_last_band_decode(st, name, b["band"]))
        bsince = lb or start
        bsil = (now - bsince).total_seconds() if bsince else 0.0
        bands.append({"band": b["band"], "per_hour": br["per_hour"], "limit_h": br["limit_h"],
                      "silent_s": round(bsil), "state": "warn" if bsil > br["limit_h"] * 3600 else "ok"})
    extra = {"rate": rate, "bands": bands, "silent_s": round(silent)}
    if not samples_ok:
        return _c("decodes", "unknown", "Not judged while no samples reach rtl_433.", **extra)
    if silent > limit_h * 3600:
        return _c("decodes", "warn", f"Nothing decoded for {_dur(silent)} ({usual}; warning after {limit_h:.1f} h).",
                  **extra)
    quiet = [b for b in bands if b["state"] == "warn"]
    if quiet:
        return _c("decodes", "warn", "; ".join(f"{b['band']}: nothing for {_dur(b['silent_s'])}, usually "
                                               f"{b['per_hour']:.1f}/h" for b in quiet) + ".", **extra)
    return _c("decodes", "ok", (f"Last decode {_dur(silent)} ago" if last else "No decodes yet") + f" ({usual}).",
              **extra)


def _pipeline(rx: dict[str, Any], now: dt.datetime, s: Any) -> dict[str, Any]:
    if not rx.get("connected"):
        return _c("pipeline", "bad", f"Feed {rx.get('target') or ''} not connected"
                  + (f": {rx['last_error']}" if rx.get("last_error") else "") + ".")
    age = _age(now, rx.get("last_line_at"))
    conn = _age(now, rx.get("connected_at")) or 0
    if (age if age is not None else conn) > max(s.samples_stale_s, 3 * float(rx.get("hop_s") or 0)):
        return _c("pipeline", "bad", f"Feed connected but silent for {_dur(age if age is not None else conn)}.")
    return _c("pipeline", "ok", f"{rx.get('lines') or 0} lines read; {rx.get('errors') or 0} not stored.")


def summary(cs: list[dict[str, Any]], rx: dict[str, Any]) -> str:
    """ok | warn | bad | idle | down: what the overview and the sidebar probe show."""
    if not rx.get("connected"):
        return "down"
    if next((c for c in cs if c["key"] == "service"), {}).get("state") == "off":
        return "idle"
    worst = max((ORDER[c["state"]] for c in cs), default=0)
    return {0: "ok", 1: "warn", 2: "bad"}[worst]
