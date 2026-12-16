"""After a booked pass: what came of it. Reads Starlab's own processing results for the job (APRS packets, SSTV images,
FM audio tracks) into the watch's store, and runs the watch's own decoder where the target has one (AO-73).
Read-only on Starlab's files; the watch's products go to <data_dir>/passes/<pass_id>/.

Then the pass's outcome (2026-12-16), one of OUTCOMES, with the reason in outcome_why:
  capture_failed     Starlab's job did not complete, or the recording is far shorter than the pass
  decoded            APRS packets, SSTV images or telemetry frames came out of it
  heard_not_decoded  the Doppler-tracked test (tracked.py) found the downlink above its controls, nothing decoded
  missed             nothing here, but SatNOGS stations heard it within outcome_window_h of the pass: our station
  mode_unknown       (AO-7) nothing here and nobody on SatNOGS heard its 2 m downlink: probably in mode A (10 m)
  probably_off       nothing here and nobody on SatNOGS heard it either
  no_signal          nothing here and SatNOGS could not be asked (lookup failed): missed or off, can't tell
"""
from __future__ import annotations

import datetime as dt
import json
import logging
import pathlib
import re
from typing import Any, Callable

from . import ao73, tracked
from .store import Store, iso
from .targets import BY_KEY, Target

LOG = logging.getLogger("aobs.sats2m.harvest")
DONE = {"completed", "failed", "cancelled", "missed", "preempted", "interrupted", "expired", "rejected", "error"}
RAW_NAME = re.compile(r"_(\d{6,})_(\d{5,})\.cu8$")       # <...>_<center Hz>_<rate S/s>.cu8
OUTCOMES = ("decoded", "heard_not_decoded", "missed", "probably_off", "mode_unknown", "capture_failed", "no_signal")
SHORT_FRACTION = 0.5          # a recording shorter than this share of AOS-LOS: the capture failed
Evidence = Callable[[Target, dt.datetime, dt.datetime], "dict[str, Any] | None"]


def _t(v: Any) -> dt.datetime | None:
    if not v:
        return None
    t = dt.datetime.fromisoformat(str(v).replace("Z", "+00:00"))
    return t if t.tzinfo else t.replace(tzinfo=dt.timezone.utc)


def results(job_dir: pathlib.Path) -> list[tuple[dict[str, Any], dict[str, Any], pathlib.Path]]:
    """(attempt.json, result.json, attempt dir) for every finished processing attempt of the job."""
    out = []
    for res in sorted(job_dir.glob("processing/*/*/result.json")):
        try:
            out.append((json.loads(res.with_name("attempt.json").read_text()), json.loads(res.read_text()), res.parent))
        except (OSError, ValueError):
            continue
    return out


def starlab_products(store: Store, b: dict[str, Any], job_dir: pathlib.Path, at: str) -> dict[str, Any]:
    summary: dict[str, Any] = {"aprs_packets": 0, "sstv_images": 0, "audio_tracks": 0, "audio_active_s": 0.0}
    for att, res, d in results(job_dir):
        pipe = (att.get("params") or {}).get("pipeline")
        if att.get("kind") == "decode" and pipe == "aprs":
            try:
                doc = json.loads((d / "aprs.json").read_text())
            except (OSError, ValueError):
                continue
            start = _t(b["aos"])
            rows = [{"t": iso(start + dt.timedelta(seconds=p.get("at_s") or 0)) if start else b["aos"],
                     "source": (p.get("source") or "")[:16], "heard": ",".join(p.get("path") or [])[:120],
                     "comment": p.get("info"), "raw": p.get("tnc2")} for p in doc.get("packets") or []]
            store.add_packets("pass", rows, b["job_id"], b["name"])
            summary["aprs_packets"] += len(rows)
            store.add_decode(at, b["job_id"], b["target"], "aprs", f"{len(rows)} APRS packets", str(d / "aprs.json"),
                             len(rows), "\n".join(r["raw"] or "" for r in rows[:20]) or None)
        elif att.get("kind") == "decode" and pipe == "sstv":
            for a in res.get("artifacts") or []:
                if a.get("kind") == "image" and "(blank)" not in (a.get("label") or ""):
                    summary["sstv_images"] += store.add_decode(at, b["job_id"], b["target"], "sstv", a.get("label"),
                                                               a.get("path"))
        elif att.get("kind") == "audio":
            try:
                doc = json.loads((d / "audio.json").read_text())
            except (OSError, ValueError):
                continue
            for tr in doc.get("tracks") or []:
                files = tr.get("files") or {}
                path = files.get("browser") or files.get("wav")
                active = float(tr.get("active_s") or 0)
                summary["audio_tracks"] += 1
                summary["audio_active_s"] += active
                store.add_decode(at, b["job_id"], b["target"], "audio",
                                 f"{(tr.get('frequency_hz') or 0) / 1e6:.4f} MHz FM audio, {active:.0f} s active"
                                 + (" (Doppler tracked)" if tr.get("doppler_tracked") else ""),
                                 str(path) if path else None, len(tr.get("segments") or []))
    return summary


def raw_iq(job: dict[str, Any]) -> tuple[pathlib.Path, int, int, dt.datetime | None] | None:
    """(the kept cu8, its center Hz, rate, when its first sample was taken) or None."""
    raw = pathlib.Path(str((job.get("paths") or {}).get("raw") or ""))
    m = RAW_NAME.search(raw.name)
    if not raw.is_file() or not m:
        return None
    try:                                         # the sidecar has when samples really started
        side = json.loads(raw.with_name(raw.name + ".json").read_text())
    except (OSError, ValueError):
        side = {}
    start = _t((side.get("capture") or {}).get("actual_start") or side.get("actual_recording_start")
               or side.get("start_time") or job.get("record_start"))
    return raw, int(m[1]), int(m[2]), start


def run_ao73(s: Any, store: Store, b: dict[str, Any], job: dict[str, Any], doppler: Callable[..., Any] | None,
             at: str, decode: Callable[..., dict[str, Any]] | None = None) -> dict[str, Any]:
    info = raw_iq(job)
    if info is None:
        return {"ok": False, "error": f"no IQ file ({(job.get('paths') or {}).get('raw')})"}
    raw, center, rate, start = info
    t = BY_KEY[b["target"]]
    target_hz = t.primary_hz
    curve = None
    if doppler is not None and start is not None:
        dur = raw.stat().st_size / 2 / rate
        try:
            curve = doppler(t.norad, start, dur, target_hz)
        except Exception as exc:                                   # noqa: BLE001
            LOG.warning("no Doppler curve for %s: %s", b["pass_id"], exc)
    out = s.path("passes") / b["pass_id"].replace("@", "_")
    r = (decode or ao73.decode)(s, raw, rate, center, target_hz, curve, out, t.gr_satellites_name or "AO-73")
    store.add_decode(at, b["job_id"], b["target"], "telemetry",
                     f"{r.get('packets', 0)} FUNcube telemetry packets" + ("" if r.get("ok") else " (decoder failed)"),
                     r.get("log"), r.get("packets"), r.get("last_telemetry") or None)
    return r


def signal_test(s: Any, b: dict[str, Any], t: Target, job: dict[str, Any],
                doppler: Callable[..., Any] | None) -> dict[str, Any]:
    info = raw_iq(job)
    if info is None:
        return {"ok": False, "error": "no IQ file kept"}
    raw, center, rate, start = info
    aos, los = _t(b["aos"]), _t(b["los"])
    dur, want = raw.stat().st_size / 2 / rate, (los - aos).total_seconds() if aos and los else 0.0
    if dur < SHORT_FRACTION * want:
        return {"ok": False, "short": True, "error": f"recording is {dur:.0f} s for a {want:.0f} s pass"}
    if start is None or aos is None or los is None:
        return {"ok": False, "error": "no start time for the recording"}
    png = s.path("passes") / b["pass_id"].replace("@", "_") / "tracked.png"
    try:
        return tracked.measure(raw, rate, center, [int(d["hz"]) for d in t.dls()], start, aos, los, doppler, t.norad,
                               png)
    except Exception as exc:                                        # noqa: BLE001
        LOG.warning("signal test of %s failed: %s", b["pass_id"], exc)
        return {"ok": False, "error": f"signal test failed: {exc}"[:200]}


def outcome(t: Target | None, b: dict[str, Any], status: str, summary: dict[str, Any],
            evidence: Evidence | None) -> tuple[str, str]:
    """(one of OUTCOMES, why)"""
    sig = summary.get("signal") or {}
    if status != "completed":
        return "capture_failed", f"Starlab's job ended {status}"
    if sig.get("short"):
        return "capture_failed", sig["error"]
    got = [f"{summary[k]} {k.replace('_', ' ')}" for k in ("aprs_packets", "sstv_images") if summary.get(k)]
    if (summary.get("telemetry") or {}).get("packets"):
        got.append(f"{summary['telemetry']['packets']} telemetry packets")
    if got:
        return "decoded", ", ".join(got)
    if sig.get("heard"):
        best = max((x for x in sig["links"] if x.get("heard")), key=lambda x: x["peak_bin_db"])
        return "heard_not_decoded", (f"{best['hz'] / 1e6:.3f} MHz {best['peak_bin_db']} dB over its usual on the "
                                     f"Doppler track (controls {best['ctl_peak_bin_max_db']} dB, "
                                     f"{best['rows_over_ctl_max']} rows over them); decodes need about "
                                     f"{tracked.DECODABLE_DB:g} dB")
    here = (f"nothing on the Doppler track (peak {sig['peak_bin_db']} dB)" if sig.get("ok")
            else f"nothing decoded ({sig.get('error') or 'no signal test'})")
    ev = evidence(t, _t(b["aos"]), _t(b["los"])) if (evidence is not None and t is not None) else None
    if ev is None:
        return "no_signal", f"{here}; SatNOGS could not be asked: missed or off, can't tell"
    if ev["heard"]:
        return "missed", (f"{here}, but SatNOGS stations heard it {ev['heard']} time(s) within ±3 h "
                          f"(last {str(ev.get('last_heard') or '')[:16]}Z)")
    nobody = (f"{ev['observations']} SatNOGS observation(s) within ±3 h, none heard it" if ev["observations"]
              else "no SatNOGS station observed it within ±3 h")
    if t is not None and t.mode_unknown:
        return "mode_unknown", f"{here}; {nobody} on 2 m: mode unknown (likely mode A, 10 m)"
    return "probably_off", f"{here}; {nobody}"


def harvest(s: Any, store: Store, b: dict[str, Any], job: dict[str, Any] | None,
            doppler: Callable[..., Any] | None, now: dt.datetime,
            evidence: Evidence | None = None) -> dict[str, Any] | None:
    """One past booking. None while Starlab is still recording or processing it; else the summary (stored).
    evidence(target, aos, los): SatNOGS Network around the pass (status.pass_evidence); None when it can't be asked."""
    at = iso(now)
    if job is None:
        summary = {"error": "Starlab has no such job any more"}
        store.set_booking(b["pass_id"], job_status="gone", harvested_at=at, summary=summary, outcome="capture_failed",
                          outcome_why="Starlab has no such job any more")
        return summary
    status = str(job.get("status") or "")
    if status not in DONE:
        return None
    summary: dict[str, Any] = {"job_status": status}
    directory = (job.get("paths") or {}).get("directory")
    if directory and pathlib.Path(directory).is_dir():
        summary.update(starlab_products(store, b, pathlib.Path(directory), at))
    t = BY_KEY.get(b["target"])
    if status == "completed" and t is not None and t.post == "gr_satellites":
        r = run_ao73(s, store, b, job, doppler, at)
        summary["telemetry"] = {k: r.get(k) for k in ("ok", "packets", "frames", "doppler_corrected", "error", "exit")}
    if status == "completed" and t is not None:
        summary["signal"] = signal_test(s, b, t, job, doppler)
    name, why = outcome(t, b, status, summary, evidence)
    summary["outcome"] = name
    store.set_booking(b["pass_id"], job_status=status, harvested_at=at, summary=summary, outcome=name,
                      outcome_why=why[:400],
                      error=None if status == "completed" else (job.get("status_reason") or status)[:300])
    return summary
