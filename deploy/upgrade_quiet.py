"""Is now a quiet moment to restart Starlab? Prints why not ("" = quiet). Used by deploy/upgrade-from-head.sh.

  python3 upgrade_quiet.py STATUS_JSON TOKEN_FILE GUARD_MIN SETTLE_MIN FORCE SONDE_CONFIG

Not quiet while:
  - the pirate watch is recording, or a scheduled capture runs;
  - a booked recording's reservation starts within GUARD_MIN minutes or is under way;
  - (not with --force) a recording ended less than SETTLE_MIN minutes ago, or a recording of the last hours is still
    `recorded` or `processing` (a restart would interrupt its post-recording processing);
  - (not with --force) a Sonde Watch launch window is open or starts within GUARD_MIN minutes, or "Scan now" is on:
    a restart drops the sonde watch's R07 lease mid-flight (2026-12-14 19:17 EST).
Cannot read the schedule: not quiet.
"""
from __future__ import annotations

import datetime as dt
import json
import pathlib
import subprocess
import sys
import tomllib
import urllib.request
from typing import Any

UTC = dt.timezone.utc
ACTIVE = ("scheduled", "preparing", "recording")
UNPROCESSED = ("recorded", "processing")
PROCESSING_LOOKBACK_H = 6          # older jobs stuck in processing are a health problem, not a reason to wait forever


def _t(v: Any) -> dt.datetime | None:
    if not v:
        return None
    t = dt.datetime.fromisoformat(str(v).replace("Z", "+00:00"))
    return t if t.tzinfo else t.replace(tzinfo=UTC)


def job_reasons(jobs: list[dict[str, Any]], now: dt.datetime, guard_min: float, settle_min: float,
                force: bool) -> list[str]:
    why = []
    for j in jobs:
        a, b = _t(j.get("reservation_start")), _t(j.get("reservation_end"))
        name = f"{j.get('job_name')} on {j.get('receiver_id')}"
        if j.get("status") in ACTIVE:
            if a and b and a - dt.timedelta(minutes=guard_min) < now < b:
                why.append(f"{name} is reserved from {a:%H:%M} UTC")
            continue
        if force:
            continue
        end = _t(j.get("record_end"))
        upd = _t(j.get("updated_at"))
        if end is None:
            continue
        if upd is not None and upd < end:          # ended early (failed, cancelled, partial)
            end = upd
        if end > now or now - end > dt.timedelta(hours=PROCESSING_LOOKBACK_H):
            continue
        if j.get("status") in UNPROCESSED:
            why.append(f"{name} ended {end:%H:%M} UTC and is still {j['status']}")
        elif now - end < dt.timedelta(minutes=settle_min):
            why.append(f"{name} ended {end:%H:%M:%S} UTC; settling until "
                       f"{end + dt.timedelta(minutes=settle_min):%H:%M:%S}")
    return why


def _minutes(hhmm: str) -> int:
    h, m = hhmm.strip().split(":")
    return int(h) * 60 + int(m)


def sonde_reasons(live: dict[str, Any], now: dt.datetime, guard_min: float) -> list[str]:
    """The sonde watch's control.json -> why its launch windows say not now."""
    if not live or not live.get("enabled", True):
        return []
    paused = _t(live.get("paused_until"))
    if paused and paused > now:
        return []
    why = []
    manual = _t(live.get("manual_until"))
    if manual and manual > now:
        why.append(f"Sonde Watch is scanning now (Scan now until {manual:%H:%M} UTC)")
    day = now.astimezone(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    lead = dt.timedelta(minutes=guard_min)
    for w in live.get("windows") or []:
        a_s, _, b_s = str(w).partition("-")
        a, b = _minutes(a_s), _minutes(b_s)
        for d in (-1, 0, 1):                       # past midnight: may have started yesterday; may start tomorrow
            start = day + dt.timedelta(days=d, minutes=a)
            end = start + dt.timedelta(minutes=(b - a) % 1440 or 1440)
            if start - lead < now < end:
                state = "is open" if now >= start else f"opens at {start:%H:%M} UTC"
                why.append(f"Sonde Watch launch window {w} UTC {state}")
                break
    return why


def sonde_live(sonde_config: str) -> dict[str, Any]:
    """control.json of the sonde watch, {} if it isn't installed."""
    data_dir = "/data/archive/sonde-watch"
    try:
        c = tomllib.loads(pathlib.Path(sonde_config).read_text()).get("sonde", {})
        data_dir = c.get("data_dir", data_dir)
    except (OSError, ValueError):
        pass
    try:
        return json.loads((pathlib.Path(data_dir).expanduser() / "control.json").read_text())
    except FileNotFoundError:
        return {}


def main(argv: list[str]) -> str:
    status, token_file, guard_min, settle_min, force, sonde_config = argv
    guard, settle, forced = float(guard_min), float(settle_min), force == "1"
    why = []
    now = dt.datetime.now(UTC)
    try:
        s = json.load(open(status))
        age = (now - _t(s["at"])).total_seconds()
        if s.get("state") == "recording" and age < 120:
            why.append(f"the watch is recording ({s.get('detail')})")
    except (OSError, ValueError, KeyError, TypeError):
        pass
    ps = subprocess.run(["ps", "-eo", "args"], capture_output=True, text=True).stdout.splitlines()
    if any("aobs.scheduling.capture" in ln for ln in ps):
        why.append("a scheduled capture is running")
    try:
        tok = open(token_file).read().strip()
        req = urllib.request.Request(f"http://127.0.0.1:8751/v1/jobs?hours_back={PROCESSING_LOOKBACK_H + 2}"
                                     "&hours_ahead=2", headers={"Authorization": f"Bearer {tok}"})
        jobs = json.load(urllib.request.urlopen(req, timeout=10))
        jobs = jobs.get("jobs", jobs) if isinstance(jobs, dict) else jobs
        why += job_reasons(jobs, now, guard, settle, forced)
    except Exception as exc:  # noqa: BLE001 - cannot see the schedule: not quiet
        why.append(f"cannot read the schedule ({exc})")
    if not forced:
        try:
            why += sonde_reasons(sonde_live(sonde_config), now, guard)
        except Exception as exc:  # noqa: BLE001
            why.append(f"cannot read Sonde Watch's launch windows ({exc}; --force to ignore them)")
    return "; ".join(why)


if __name__ == "__main__":
    print(main(sys.argv[1:]))
