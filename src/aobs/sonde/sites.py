"""The NWS launch sites Sonde Watch expects to hear, and naming a sonde's site.

Positions from SondeHub's site list (api.v2.sondehub.org/sites). With SondeHub upload on, the site is SondeHub's own
match (GET /sondes/site/<station>, the sondes it has tied to that site); otherwise, or when SondeHub doesn't know the
sonde yet, it's a guess: the nearest site to the first position heard, if the sonde was still low there.
"""
from __future__ import annotations

import json
import urllib.request
from typing import Any, Callable

from ..stratolink.geo import distance_m

SITES = [
    {"id": "72317", "code": "KGSO", "name": "Greensboro NC", "lat": 36.0981, "lon": -79.9428, "types": "DFM-17"},
    {"id": "72318", "code": "KRNK", "name": "Blacksburg VA", "lat": 37.2039, "lon": -80.4142, "types": "DFM-17"},
    {"id": "72305", "code": "KMHX", "name": "Morehead City (Newport) NC", "lat": 34.7761, "lon": -76.8767,
     "types": "DFM-17"},
    {"id": "72403", "code": "KLWX", "name": "Sterling VA", "lat": 38.9767, "lon": -77.4858, "types": "RS41-NG"},
]
BY_ID = {s["id"]: s for s in SITES}
GUESS_MAX_KM = 120.0          # further than this from every site: "unknown" rather than a wild guess
GUESS_MAX_ALT_M = 12000.0     # first heard above this: the climb already carried it too far to say


def guess(lat: float, lon: float, alt_m: float | None) -> dict[str, Any] | None:
    """The nearest site to where the sonde was first heard, or None if that says nothing."""
    if alt_m is not None and alt_m > GUESS_MAX_ALT_M:
        return None
    best = min(SITES, key=lambda s: distance_m(lat, lon, s["lat"], s["lon"]))
    km = distance_m(lat, lon, best["lat"], best["lon"]) / 1000
    return {**best, "km": round(km, 1)} if km <= GUESS_MAX_KM else None


def sondehub_matcher(base: str, opener: Callable[..., Any] = urllib.request.urlopen,
                     timeout: float = 20.0) -> Callable[[str], dict[str, Any] | None]:
    """serial -> the site SondeHub tied it to (one request per site), or None."""
    def match(serial: str) -> dict[str, Any] | None:
        for site in SITES:
            req = urllib.request.Request(f"{base.rstrip('/')}/sondes/site/{site['id']}",
                                         headers={"User-Agent": "starlab-sonde-watch", "Accept-Encoding": "identity"})
            with opener(req, timeout=timeout) as r:
                doc = json.loads(r.read() or b"{}")
            if isinstance(doc, dict) and serial in doc:
                return dict(site)
        return None
    return match
