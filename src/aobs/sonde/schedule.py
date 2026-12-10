"""When Sonde Watch may hold OBS-R07: its own windows, and never near a booking (the ISS SSTV passes always win).

Pure functions; the daemon feeds them the clock, control.json and the scheduler's bookings on R07
(GET /v1/jobs?receiver=OBS-R07&status=scheduled,preparing,recording).
"""
from __future__ import annotations

import datetime as dt
from typing import Any

from .config import parse_window

UTC = dt.timezone.utc


def _t(v: Any) -> dt.datetime | None:
    if not v:
        return None
    t = dt.datetime.fromisoformat(str(v).replace("Z", "+00:00"))
    return t if t.tzinfo else t.replace(tzinfo=UTC)


def window_at(windows: list[str], now: dt.datetime) -> tuple[dt.datetime, dt.datetime] | None:
    """The window (start, end) that `now` is inside, or None."""
    day = now.astimezone(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    for w in windows:
        a, b = parse_window(w)
        for d in (-1, 0):                    # a window past midnight may have started yesterday
            start = day + dt.timedelta(days=d, minutes=a)
            end = day + dt.timedelta(days=d + (1 if b <= a else 0), minutes=b)
            if start <= now < end:
                return start, end
    return None


def next_window(windows: list[str], now: dt.datetime) -> tuple[dt.datetime, dt.datetime] | None:
    """The next window starting after `now`."""
    day = now.astimezone(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    best = None
    for w in windows:
        a, b = parse_window(w)
        for d in (0, 1):
            start = day + dt.timedelta(days=d, minutes=a)
            end = start + dt.timedelta(minutes=(b - a) % 1440)
            if start > now and (best is None or start < best[0]):
                best = (start, end)
    return best


def bookings(jobs: list[dict[str, Any]], now: dt.datetime) -> list[dict[str, Any]]:
    """The scheduler's jobs -> [{start, end, title}] still to come or under way, soonest first."""
    out = []
    for j in jobs:
        s, e = _t(j.get("reservation_start")), _t(j.get("reservation_end"))
        if s and e and e > now:
            out.append({"start": s, "end": e, "id": j.get("job_id"),
                        "title": str(j.get("job_name") or j.get("target") or j.get("job_id") or "a booking")[:80]})
    return sorted(out, key=lambda b: b["start"])


def decide(live: dict[str, Any], books: list[dict[str, Any]], now: dt.datetime, running: bool,
           release_before_s: float, no_start_within_s: float) -> dict[str, Any]:
    """-> {run, state, reason, until?, booking?}

    state: "off" (disabled or paused), "waiting" (outside the windows), "yielding" (a booking on R07 is near or under
    way), "scan" (may hold R07). When running, a booking within release_before_s means stop; when not running, one
    within no_start_within_s means don't start."""
    if not live.get("enabled", True):
        return {"run": False, "state": "off", "reason": "Sonde Watch is turned off in Settings"}
    paused = _t(live.get("paused_until"))
    if paused and now < paused:
        return {"run": False, "state": "off", "reason": "stopped from the page", "until": paused}
    manual = _t(live.get("manual_until"))
    win = window_at(live.get("windows") or [], now)
    if manual and now < manual:
        why, until = "scan started from the page", manual
    elif win:
        why, until = f"launch window {win[0]:%H:%M}-{win[1]:%H:%M}Z", win[1]
    elif live.get("always_when_idle"):
        why, until = "always scanning while R07 is idle", None
    else:
        nxt = next_window(live.get("windows") or [], now)
        return {"run": False, "state": "waiting", "reason": "outside the launch windows",
                "until": nxt[0] if nxt else None}
    lead = release_before_s if running else no_start_within_s
    for b in books:
        if b["start"] - dt.timedelta(seconds=lead) <= now < b["end"]:
            return {"run": False, "state": "yielding", "reason": f"R07 is booked: {b['title']} at {b['start']:%H:%M}Z",
                    "until": b["end"], "booking": b}
    nb = next((b for b in books if b["start"] > now), None)
    stop_by = nb["start"] - dt.timedelta(seconds=release_before_s) if nb else None
    return {"run": True, "state": "scan", "reason": why, "until": until, "stop_by": stop_by,
            "booking": nb}
