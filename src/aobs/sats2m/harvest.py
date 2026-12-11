"""After a booked pass: what came of it. Reads Starlab's own processing results for the job (APRS packets, SSTV images,
FM audio tracks) into the watch's store, and runs the watch's own decoder where the target has one (AO-73).
Read-only on Starlab's files; the watch's products go to <data_dir>/passes/<pass_id>/.
"""
from __future__ import annotations

import datetime as dt
import json
import logging
import pathlib
import re
from typing import Any, Callable

from . import ao73
from .store import Store, iso
from .targets import BY_KEY

LOG = logging.getLogger("aobs.sats2m.harvest")
DONE = {"completed", "failed", "cancelled", "missed", "preempted", "interrupted", "expired", "rejected", "error"}
RAW_NAME = re.compile(r"_(\d{6,})_(\d{5,})\.cu8$")       # <...>_<center Hz>_<rate S/s>.cu8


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


def run_ao73(s: Any, store: Store, b: dict[str, Any], job: dict[str, Any], doppler: Callable[..., Any] | None,
             at: str, decode: Callable[..., dict[str, Any]] | None = None) -> dict[str, Any]:
    raw = pathlib.Path(str((job.get("paths") or {}).get("raw") or ""))
    m = RAW_NAME.search(raw.name)
    if not raw.is_file() or not m:
        return {"ok": False, "error": f"no IQ file ({raw})"}
    center, rate = int(m[1]), int(m[2])
    t = BY_KEY[b["target"]]
    target_hz = t.primary_hz
    try:                                         # the sidecar has when samples really started
        side = json.loads(raw.with_name(raw.name + ".json").read_text())
    except (OSError, ValueError):
        side = {}
    start = _t(side.get("actual_recording_start") or side.get("start_time") or job.get("record_start"))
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


def harvest(s: Any, store: Store, b: dict[str, Any], job: dict[str, Any] | None,
            doppler: Callable[..., Any] | None, now: dt.datetime) -> dict[str, Any] | None:
    """One past booking. None while Starlab is still recording or processing it; else the summary (stored)."""
    at = iso(now)
    if job is None:
        summary = {"error": "Starlab has no such job any more"}
        store.set_booking(b["pass_id"], job_status="gone", harvested_at=at, summary=summary)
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
    store.set_booking(b["pass_id"], job_status=status, harvested_at=at, summary=summary,
                      error=None if status == "completed" else (job.get("status_reason") or status)[:300])
    return summary
