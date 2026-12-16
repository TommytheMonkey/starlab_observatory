"""The NWS launch sites Sonde Watch expects to hear, and naming a sonde's site.

Positions, altitudes and sonde types from SondeHub's site list (api.v2.sondehub.org/sites, read 2026-12-14; FFC 2026-12-16); codes are
the upper-air station identifiers. A sonde's site is, best first:
  sondehub       SondeHub's own match: the site's recent sondes (GET /sondes/site/<station>, while it flies), or the
                 launch_site SondeHub put on its telemetry (rematch, from the sonde's archived track);
  sondehub_track the nearest site to the lowest early fix in SondeHub's archived track (rematch): other stations hear
                 the climb from much lower than R07 does;
  guess          the nearest site to where R07 first heard it, if the sonde was still low and near a site.
Asking SondeHub is a read-only GET (the site id or the sonde's serial): nothing of the station's goes with it, so it
runs whether or not upload is on.
"""
from __future__ import annotations

import datetime as dt
import gzip
import json
import urllib.error
import urllib.request
from typing import Any, Callable

from ..stratolink.geo import distance_m

SITES = [
    {"id": "72317", "code": "GSO", "name": "Greensboro NC", "lat": 36.0981, "lon": -79.9428, "alt_m": 282,
     "types": "DFM-17"},
    {"id": "72318", "code": "RNK", "name": "Blacksburg VA", "lat": 37.2039, "lon": -80.4142, "alt_m": 653,
     "types": "DFM-17"},
    {"id": "72305", "code": "MHX", "name": "Newport/Morehead City NC", "lat": 34.7761, "lon": -76.8767, "alt_m": 11,
     "types": "DFM-17"},
    {"id": "72208", "code": "CHS", "name": "Charleston SC", "lat": 32.895, "lon": -80.0275, "alt_m": 14,
     "types": "DFM-17"},
    {"id": "72403", "code": "IAD", "name": "Sterling VA (Dulles)", "lat": 38.9767, "lon": -77.4858, "alt_m": 95,
     "types": "RS41-NG, DFM-17"},
    {"id": "72215", "code": "FFC", "name": "Peachtree City GA", "lat": 33.3558, "lon": -84.5672, "alt_m": 262,
     "types": "DFM-17"},
]
BY_ID = {s["id"]: s for s in SITES}
GUESS_MAX_KM = 120.0          # further than this from every site: "unknown" rather than a wild guess
GUESS_MAX_ALT_M = 12000.0     # first heard above this: the climb already carried it too far to say
UA = {"User-Agent": "starlab-sonde-watch", "Accept-Encoding": "identity"}


def guess(lat: float, lon: float, alt_m: float | None) -> dict[str, Any] | None:
    """The nearest site to where the sonde was first heard, or None if that says nothing."""
    if alt_m is not None and alt_m > GUESS_MAX_ALT_M:
        return None
    best = min(SITES, key=lambda s: distance_m(lat, lon, s["lat"], s["lon"]))
    km = distance_m(lat, lon, best["lat"], best["lon"]) / 1000
    return {**best, "km": round(km, 1)} if km <= GUESS_MAX_KM else None


def sondehub_serials(serial: str) -> list[str]:
    """Our serial (auto_rx's callsign, "DFM-26055582") -> the forms SondeHub may key it by ("26055582" for a DFM)."""
    out = [serial]
    if "-" in serial:
        out.append(serial.split("-", 1)[1])
    return out


def _get_json(url: str, opener: Callable[..., Any], timeout: float) -> Any:
    with opener(urllib.request.Request(url, headers=UA), timeout=timeout) as r:
        body = r.read() or b"null"
    if body[:2] == b"\x1f\x8b":                     # SondeHub's archive (S3) may hand back the stored gzip as is
        body = gzip.decompress(body)
    return json.loads(body)


def sondehub_matcher(base: str, opener: Callable[..., Any] = urllib.request.urlopen,
                     timeout: float = 20.0) -> Callable[[str], dict[str, Any] | None]:
    """serial -> the site SondeHub tied it to (one request per site), or None. Each site's list holds only its latest
    sondes, so this works while the sonde flies; rematch() covers older flights."""
    def match(serial: str) -> dict[str, Any] | None:
        keys = sondehub_serials(serial)
        for site in SITES:
            doc = _get_json(f"{base.rstrip('/')}/sondes/site/{site['id']}", opener, timeout)
            if isinstance(doc, dict) and any(k in doc for k in keys):
                return dict(site)
        return None
    return match


def _when(p: dict[str, Any]) -> str:
    return str(p.get("datetime") or p.get("time_received") or "")


def from_track(packets: list[dict[str, Any]]) -> tuple[dict[str, Any] | None, str | None]:
    """SondeHub's archived telemetry of one sonde -> (site, source): its launch_site if SondeHub set one (a site
    outside our list comes back as just its id), else the nearest site to the first fix, if that fix was low enough
    to say. (None, None) when it says nothing."""
    for p in packets:
        sid = str(p.get("launch_site") or "")
        if sid:
            return dict(BY_ID.get(sid) or {"id": sid, "code": sid}), "sondehub"
    fixes = [p for p in packets if isinstance(p.get("lat"), (int, float)) and isinstance(p.get("lon"), (int, float))]
    if not fixes:
        return None, None
    first = min(fixes, key=_when)
    found = guess(first["lat"], first["lon"], first.get("alt"))
    return (found, "sondehub_track") if found else (None, None)


def rematch(serial: str, base: str, opener: Callable[..., Any] = urllib.request.urlopen,
            timeout: float = 120.0) -> tuple[dict[str, Any] | None, str | None]:
    """One finished flight's site from SondeHub's archive of it (GET /sonde/<serial>, a redirect to its telemetry;
    up to a few MB). Tries each form of the serial; (None, None) when SondeHub has nothing that says."""
    for key in reversed(sondehub_serials(serial)):              # the bare form first: that's how SondeHub keys DFMs
        try:
            doc = _get_json(f"{base.rstrip('/')}/sonde/{key}", opener, timeout)
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                continue
            raise
        packets = doc if isinstance(doc, list) else []
        if packets:
            return from_track(packets)
    return None, None


def now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
