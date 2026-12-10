"""Burst and landing predictions for a sonde in flight, from SondeHub's Tawhiri predictor (asked by the watch, so the
page never reaches outside Starlab).

Climbing: launch = the sonde now, at its measured ascent rate, bursting at the site's usual burst altitude (33 km if
unknown). Falling: "burst" just above where it is, with today's descent rate brought back to sea level (Tawhiri wants
the sea-level rate; a falling sonde is much faster up high where the air is thin).
"""
from __future__ import annotations

import datetime as dt
import json
import math
import urllib.parse
import urllib.request
from typing import Any, Callable

DEFAULT_BURST_M = 33000.0
DEFAULT_ASCENT = 5.0
DEFAULT_DESCENT = 5.0
PATH_POINTS = 120


def density(alt_m: float) -> float:
    """Air density (kg/m³) from NASA's simple atmosphere model."""
    if alt_m < 11000:
        t = 15.04 - 0.00649 * alt_m
        p = 101.29 * ((t + 273.1) / 288.08) ** 5.256
    elif alt_m < 25000:
        t = -56.46
        p = 22.65 * math.exp(1.73 - 0.000157 * alt_m)
    else:
        t = -131.21 + 0.00299 * alt_m
        p = 2.488 * ((t + 273.1) / 216.6) ** -11.388
    return p / (0.2869 * (t + 273.1))


def sea_level_descent(rate: float, alt_m: float) -> float:
    return abs(rate) * math.sqrt(density(alt_m) / density(0))


def request(f: dict[str, Any], ascent_rate: float | None, burst_m: float | None, now: dt.datetime) -> dict[str, Any]:
    """The Tawhiri query for a sonde last heard at frame f."""
    alt = float(f["alt"] or 0)
    falling = (f.get("vel_v") or 0) < -1.0
    q = {"launch_latitude": round(f["lat"], 5), "launch_longitude": round(f["lon"] % 360, 5),
         "launch_datetime": now.astimezone(dt.timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
         "launch_altitude": round(max(0.0, alt))}
    if falling:
        q.update(ascent_rate=DEFAULT_ASCENT, burst_altitude=round(alt + 10),
                 descent_rate=round(max(2.0, min(20.0, sea_level_descent(f["vel_v"], alt))), 2))
    else:
        q.update(ascent_rate=round(max(1.0, min(12.0, ascent_rate or DEFAULT_ASCENT)), 2),
                 burst_altitude=round(max(alt + 100, burst_m or DEFAULT_BURST_M)), descent_rate=DEFAULT_DESCENT)
    q["profile"] = "standard_profile"
    return q


def _lon(x: float) -> float:
    return x - 360 if x > 180 else x


def parse(doc: dict[str, Any], falling: bool) -> dict[str, Any]:
    stages = {s.get("stage"): s.get("trajectory") or [] for s in doc.get("prediction") or []}
    asc, desc = stages.get("ascent") or [], stages.get("descent") or []
    if not desc:
        raise ValueError("the predictor returned no descent")
    pts = ([] if falling else asc) + desc
    k = max(1, len(pts) // PATH_POINTS)
    path = [[round(p["latitude"], 5), round(_lon(p["longitude"]), 5), round(p["altitude"])] for p in pts[::k]]
    end = desc[-1]
    path.append([round(end["latitude"], 5), round(_lon(end["longitude"]), 5), round(end["altitude"])])
    out = {"mode": "descent" if falling else "ascent", "path": path,
           "landing": {"lat": round(end["latitude"], 5), "lon": round(_lon(end["longitude"]), 5),
                       "t": end.get("datetime")}}
    if not falling and asc:
        b = asc[-1]
        out["burst"] = {"lat": round(b["latitude"], 5), "lon": round(_lon(b["longitude"]), 5),
                        "alt": round(b["altitude"]), "t": b.get("datetime")}
    return out


def ascent_rate(track: list[dict[str, Any]]) -> float | None:
    """Mean climb over the last few minutes of frames (vel_v when the sonde reports it)."""
    xs = [f["vel_v"] for f in track[-180:] if f.get("vel_v") is not None and f["vel_v"] > 0.5]
    return sum(xs) / len(xs) if xs else None


def predictor(url: str, opener: Callable[..., Any] = urllib.request.urlopen,
              timeout: float = 30.0) -> Callable[[dict[str, Any], float | None, float | None, dt.datetime], dict[str, Any]]:
    def predict(f: dict[str, Any], rate: float | None, burst_m: float | None, now: dt.datetime) -> dict[str, Any]:
        q = request(f, rate, burst_m, now)
        req = urllib.request.Request(f"{url}?{urllib.parse.urlencode(q)}",
                                     headers={"User-Agent": "starlab-sonde-watch", "Accept-Encoding": "identity"})
        with opener(req, timeout=timeout) as r:
            doc = json.loads(r.read() or b"{}")
        if "error" in doc:
            raise ValueError(str(doc["error"].get("description") if isinstance(doc["error"], dict) else doc["error"]))
        return {**parse(doc, (f.get("vel_v") or 0) < -1.0), "at": q["launch_datetime"]}
    return predict
