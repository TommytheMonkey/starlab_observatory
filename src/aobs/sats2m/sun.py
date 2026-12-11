"""Is a satellite in sunlight? Low-precision Sun (Astronomical Almanac, ~0.01°) and a cylindrical Earth shadow: good to
a few seconds at the shadow's edge, which is plenty to tell a sunlit AO-7 pass from an eclipsed one. No ephemeris file.
"""
from __future__ import annotations

import datetime as dt
import math

import numpy as np

EARTH_RADIUS_KM = 6378.137
J2000 = dt.datetime(2000, 1, 1, 12, tzinfo=dt.timezone.utc)


def sun_unit(t: dt.datetime) -> np.ndarray:
    """Unit vector to the Sun, equatorial (GCRS-aligned to well under a degree)."""
    n = (t - J2000).total_seconds() / 86400.0
    g = math.radians((357.528 + 0.9856003 * n) % 360)
    lam = math.radians((280.460 + 0.9856474 * n + 1.915 * math.sin(g) + 0.020 * math.sin(2 * g)) % 360)
    eps = math.radians(23.439 - 0.0000004 * n)
    return np.array([math.cos(lam), math.cos(eps) * math.sin(lam), math.sin(eps) * math.sin(lam)])


def sunlit(position_km: np.ndarray, t: dt.datetime) -> bool:
    """position_km: the satellite's geocentric position (Skyfield .position.km, GCRS)."""
    s = sun_unit(t)
    r = np.asarray(position_km, dtype=float)
    along = float(r @ s)
    if along >= 0:
        return True
    return float(np.linalg.norm(r - along * s)) > EARTH_RADIUS_KM


def sunlit_fraction(rec: dict, start: dt.datetime, end: dt.datetime, step_s: float = 30.0) -> float:
    """Share of [start, end] the satellite (fmaudio.elements_record) spends in sunlight."""
    from skyfield.api import load
    from ..scheduling.fmaudio import _satellite
    ts = load.timescale(builtin=True)
    sat = _satellite(rec, ts)
    n = max(2, int((end - start).total_seconds() // step_s) + 1)
    times = [start + dt.timedelta(seconds=i * (end - start).total_seconds() / (n - 1)) for i in range(n)]
    pos = sat.at(ts.from_datetimes(times)).position.km.T
    return sum(sunlit(p, t) for p, t in zip(pos, times)) / n
