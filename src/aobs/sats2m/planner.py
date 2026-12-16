"""Which passes the watch books on R05. Pure: the daemon hands in the predicted passes, each target's status, the
sunlit shares and R05's bookings; this returns one row per pass with what to do about it.

  decision "book"      free, wanted, within book_ahead_h: the daemon books it now
           "booked"    the watch's own booking for this pass exists (or the pass is already being recorded)
           "planned"   wanted, but its AOS is further out than book_ahead_h (booked on a later round)
           "skip"      with `why`: disabled, low, eclipse, status (dead / transmitter off), the target's gate (no
                       announced window, nobody on SatNOGS heard it lately), or a clash

Clashes: R05 records one pass at a time. Someone else's booking on R05 always wins. Between two wanted passes the
higher-priority target wins, then the higher pass; the watch never cancels a booking it already made.
"""
from __future__ import annotations

import datetime as dt
from typing import Any

from . import status as tstatus
from .targets import Target

UTC = dt.timezone.utc
HOLD_S = 30                       # Starlab's pre/post roll around the recording (the receiver is held that long)


def _t(v: Any) -> dt.datetime:
    t = v if isinstance(v, dt.datetime) else dt.datetime.fromisoformat(str(v).replace("Z", "+00:00"))
    return t if t.tzinfo else t.replace(tzinfo=UTC)


def pass_id(norad: int, aos: Any) -> str:
    return f"{int(norad)}@{_t(aos).astimezone(UTC):%Y%m%dT%H%M}Z"


def window(p: dict[str, Any], pre_aos_s: int, post_los_s: int) -> tuple[dt.datetime, dt.datetime]:
    """When R05 is held for this pass: the recording ± Starlab's 30 s pre/post roll."""
    return (_t(p["aos"]) - dt.timedelta(seconds=pre_aos_s + HOLD_S),
            _t(p["los"]) + dt.timedelta(seconds=post_los_s + HOLD_S))


def in_window(t: Target, aos: dt.datetime, los: dt.datetime) -> str | None:
    """The note (or "announced window") of a page window that overlaps the pass, else None."""
    for a, b, note in t.windows:
        if _t(a) < los and aos < _t(b):
            return note or "announced window"
    return None


def gate(t: Target, aos: dt.datetime, los: dt.datetime, st: dict[str, Any] | None) -> tuple[str, str]:
    """(why not, what let it through): one of the two is empty."""
    win = in_window(t, aos, los)
    ev = (st or {}).get("evidence")
    ok = tstatus.evidence_ok(t, ev)
    mhz = f"{t.primary_hz / 1e6:.3f} MHz"
    seen = f"SatNOGS: heard {str(ev.get('last_heard') or '')[:16]}Z" if ok else ""
    if t.gate == "events":
        if not t.events_only:
            return "", ""
        return ("", f"window: {win}") if win else (
            f"{t.name} on 2 m only for announced events (ARISS contact, SSTV): no window covers this pass "
            "(add one under Settings)", "")
    if t.gate in ("evidence", "evidence_or_window"):
        if win and t.gate == "evidence_or_window":
            return "", f"window: {win}"
        if ok is None:
            return "", "SatNOGS not checked yet: recorded anyway"
        if ok:
            return "", seen
        h = f"{(ev or {}).get('hours', 48):g}"
        return (f"SatNOGS: nobody heard {t.name} on {mhz} in {h} h"
                + (" and no announced activation window" if t.gate == "evidence_or_window" else ""), "")
    return "", ""


def plan(targets: list[tuple[Target, bool]], passes: list[dict[str, Any]], status: dict[str, dict[str, Any]],
         sunlit: dict[str, float], jobs: list[dict[str, Any]], ours: dict[str, str], now: dt.datetime,
         book_ahead_h: float, pre_aos_s: int, post_los_s: int) -> list[dict[str, Any]]:
    """targets: (target, enabled). passes: predict_passes rows. status: key -> {ok, why}. sunlit: pass_id -> share.
    jobs: R05's bookings (GET /v1/jobs rows). ours: pass_id -> job_id for the passes the watch booked."""
    by_norad = {t.norad: (t, on) for t, on in targets}
    ours_jobs = set(ours.values())
    busy = [(_t(j["reservation_start"]), _t(j["reservation_end"]), str(j.get("job_name") or j.get("job_id")))
            for j in jobs if j.get("job_id") not in ours_jobs and j.get("reservation_start") and j.get("reservation_end")]
    rows: list[dict[str, Any]] = []
    for p in passes:
        if p["norad"] not in by_norad:
            continue
        t, on = by_norad[p["norad"]]
        pid = pass_id(p["norad"], p["aos"])
        a, b = window(p, pre_aos_s, post_los_s)
        row = {"pass_id": pid, "target": t.key, "name": t.name, "norad": t.norad, "aos": _t(p["aos"]).isoformat(),
               "los": _t(p["los"]).isoformat(), "max_elevation_deg": p["max_elevation_deg"],
               "max_at": p.get("max_at"), "aos_azimuth_deg": p.get("aos_azimuth_deg"),
               "los_azimuth_deg": p.get("los_azimuth_deg"), "priority": t.priority, "hold": [a.isoformat(), b.isoformat()],
               "downlink": t.downlink_key, "post": t.post, "sunlit": sunlit.get(pid), "job_id": ours.get(pid),
               "decision": None, "why": "", "gate": ""}
        if pid in ours:
            row["decision"] = "booked"
        elif b <= now:
            continue
        elif not on:
            row.update(decision="skip", why="target turned off")
        elif p["max_elevation_deg"] < t.min_max_elevation_deg:
            row.update(decision="skip", why=f"max {p['max_elevation_deg']}° is under {t.min_max_elevation_deg:g}°")
        elif not (status.get(t.key) or {}).get("ok", True):
            row.update(decision="skip", why=(status.get(t.key) or {}).get("why") or "status: not transmitting")
        elif t.gate and (g := gate(t, _t(p["aos"]), _t(p["los"]), status.get(t.key)))[0]:
            row.update(decision="skip", why=g[0])
        elif t.sunlit_only and (sunlit.get(pid) is None or sunlit[pid] < 0.5):
            row.update(decision="skip", why="in eclipse (AO-7 runs on sunlight alone)" if sunlit.get(pid) is not None
                       else "sunlight unknown (no orbital elements)")
        elif a <= now + dt.timedelta(seconds=60):
            row.update(decision="skip", why="too close to book")
        else:
            if t.gate:
                row["gate"] = gate(t, _t(p["aos"]), _t(p["los"]), status.get(t.key))[1]
            clash = next((n for s, e, n in busy if s < b and a < e), None)
            if clash:
                row.update(decision="skip", why=f"R05 is booked for {clash}")
            elif a > now + dt.timedelta(hours=book_ahead_h):
                row["decision"] = "planned"
            else:
                row["decision"] = "book"
        rows.append(row)
    # one pass at a time: the watch's existing bookings first, then by priority and height
    taken = [(_t(r["hold"][0]), _t(r["hold"][1]), r["name"]) for r in rows if r["decision"] == "booked"]
    for r in sorted((r for r in rows if r["decision"] in ("book", "planned")),
                    key=lambda r: (-r["priority"], -r["max_elevation_deg"], r["aos"])):
        a, b = _t(r["hold"][0]), _t(r["hold"][1])
        clash = next((n for s, e, n in taken if s < b and a < e), None)
        if clash:
            r.update(decision="skip", why=f"overlaps the {clash} pass")
        else:
            taken.append((a, b, r["name"]))
    return sorted(rows, key=lambda r: r["aos"])


def form(t: Target, row: dict[str, Any], s: Any) -> dict[str, Any]:
    """The Starlab recording form (POST /v1/scheduler/manual) for one planned pass: R05, the watch's gain and rate,
    the target's downlinks (their decoders and FM audio follow from the catalog)."""
    aos, los = _t(row["aos"]), _t(row["los"])
    start, end = aos - dt.timedelta(seconds=s.pre_aos_s), los + dt.timedelta(seconds=s.post_los_s)
    dls = t.dls()
    pipe = next((d["pipeline"] for d in dls if d.get("pipeline")), None)
    return {
        "name": f"2m Sats {t.name} {aos:%Y-%m-%d %H%M}Z",
        "norad": t.norad, "downlink": t.downlink_key, "receiver_id": s.receiver, "receiver_ids": [s.receiver],
        "start": start.isoformat(), "end": end.isoformat(), "timezone": "UTC",
        "frequency_hz": int(dls[0]["hz"]), "sample_rate_hz": int(s.sample_rate_hz),
        "gain_mode": "manual", "gain_db": float(s.gain_db), "format": "cu8",
        "decode": bool(pipe), "pipeline": pipe, "pre_roll_s": HOLD_S, "post_roll_s": HOLD_S,
        "notes": f"Booked by the 2m Sats watch (pass {row['pass_id']}, max {row['max_elevation_deg']}°"
                 + (f", sunlit {row['sunlit']:.0%}" if row.get("sunlit") is not None else "") + ").",
        "pass": {"name": t.name, "aos": aos.isoformat(), "los": los.isoformat(),
                 "max_elevation_deg": row["max_elevation_deg"], "aos_azimuth_deg": row.get("aos_azimuth_deg"),
                 "los_azimuth_deg": row.get("los_azimuth_deg")},
    }
