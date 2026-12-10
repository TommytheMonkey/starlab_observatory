"""The Aircraft Tracker's map: an outline map around the observatory, built once, then served from disk.

    python -m aobs.adsb basemap [--radius-nm 320] [--cache DIR]     (as tommy; ADSB_CONFIG for the position)

Downloads public-domain data once (Natural Earth 1:10m: coastline, lakes, state and county lines, major roads, towns;
OurAirports: airports and runways) into the cache, keeps what lies within radius_nm of the observatory, and writes
<data_dir>/basemap.json. Every point is stored as distance east/north of the observatory in tenths of a nautical mile
(an azimuthal equidistant projection, the same one the scope uses), so the page needs no position and the file needs
no network to draw. Nothing is fetched at run time; rebuild only to change the radius or refresh the data.

The downloaded files are treated as data only: GeoJSON goes through json, the airport lists through csv.
"""
from __future__ import annotations

import csv
import datetime as dt
import json
import math
import pathlib
import urllib.request
from typing import Any, Iterable, Iterator

from .daemon import bearing_deg, distance_nm

NE = "https://raw.githubusercontent.com/nvkelso/natural-earth-vector/master/geojson/{}.geojson"
OA = "https://davidmegginson.github.io/ourairports-data/{}.csv"
SOURCES = {"coast": NE.format("ne_10m_coastline"), "lakes": NE.format("ne_10m_lakes"),
           "states": NE.format("ne_10m_admin_1_states_provinces_lines"),
           "counties": NE.format("ne_10m_admin_2_counties"), "roads": NE.format("ne_10m_roads"),
           "cities": NE.format("ne_10m_populated_places_simple"),
           "airports": OA.format("airports"), "runways": OA.format("runways")}
ATTRIBUTION = "Natural Earth (public domain); OurAirports (public domain)"
AIRPORT_TYPES = {"large_airport": "L", "medium_airport": "M", "small_airport": "S"}
SIMPLIFY_NM = 0.15
NM_PER_DEG_LAT = 60.04


class Projection:
    """lat/lon -> (east, north) in nm from the observatory, and a cheap box test before the trigonometry."""

    def __init__(self, lat: float, lon: float, radius_nm: float):
        self.lat, self.lon, self.r = lat, lon, radius_nm
        dlat = radius_nm * 1.1 / NM_PER_DEG_LAT
        dlon = dlat / max(0.05, math.cos(math.radians(min(89.0, abs(lat) + dlat))))
        self.box = (lat - dlat, lat + dlat, lon - dlon, lon + dlon)

    def near(self, lat: float, lon: float) -> bool:
        return self.box[0] <= lat <= self.box[1] and self.box[2] <= lon <= self.box[3]

    def xy(self, lat: float, lon: float) -> tuple[float, float]:
        d = distance_nm(self.lat, self.lon, lat, lon)
        b = math.radians(bearing_deg(self.lat, self.lon, lat, lon))
        return d * math.sin(b), d * math.cos(b)

    def inside(self, x: float, y: float) -> bool:
        return x * x + y * y <= self.r * self.r


def simplify(pts: list[tuple[float, float]], tol: float = SIMPLIFY_NM) -> list[tuple[float, float]]:
    """Ramer-Douglas-Peucker, iterative."""
    if len(pts) < 3:
        return pts
    keep = [False] * len(pts)
    keep[0] = keep[-1] = True
    stack = [(0, len(pts) - 1)]
    while stack:
        a, b = stack.pop()
        (ax, ay), (bx, by) = pts[a], pts[b]
        dx, dy = bx - ax, by - ay
        norm = math.hypot(dx, dy) or 1e-9
        far, idx = -1.0, -1
        for i in range(a + 1, b):
            px, py = pts[i]
            d = abs(dy * (px - ax) - dx * (py - ay)) / norm if (dx or dy) else math.hypot(px - ax, py - ay)
            if d > far:
                far, idx = d, i
        if far > tol:
            keep[idx] = True
            stack += [(a, idx), (idx, b)]
    return [p for p, k in zip(pts, keep) if k]


def clip_line(proj: Projection, coords: Iterable[Any]) -> Iterator[list[float]]:
    """One GeoJSON line ([lon, lat], ...) -> runs inside the circle, each with one point beyond each end so lines
    reach the edge, simplified, as flat [x10, y10, ...] ints."""
    run: list[tuple[float, float]] = []
    prev: tuple[float, float] | None = None          # the last point outside, as lat/lon (projected only if needed)
    for c in coords:
        try:
            lon, lat = float(c[0]), float(c[1])
        except (TypeError, ValueError, IndexError):
            continue
        p = proj.xy(lat, lon) if proj.near(lat, lon) else None
        if p is not None and proj.inside(*p):
            if not run and prev is not None:
                run.append(proj.xy(*prev))
            run.append(p)
            prev = None
        else:
            if run:
                run.append(p if p is not None else proj.xy(lat, lon))
                yield from _flat(run)
                run = []
            prev = (lat, lon)
    yield from _flat(run)


def _flat(run: list[tuple[float, float]]) -> Iterator[list[float]]:
    if len(run) >= 2:
        out: list[float] = []
        for x, y in simplify(run):
            out += [round(x * 10), round(y * 10)]
        yield out


def lines_of(geom: dict[str, Any] | None) -> Iterator[list[Any]]:
    """Every line (or polygon ring) of a GeoJSON geometry."""
    if not isinstance(geom, dict):
        return
    t, c = geom.get("type"), geom.get("coordinates") or []
    if t == "LineString":
        yield c
    elif t in ("MultiLineString", "Polygon"):
        yield from c
    elif t == "MultiPolygon":
        for poly in c:
            yield from poly


def geo_layer(doc: dict[str, Any], proj: Projection, keep: Any = None) -> list[list[float]]:
    out: list[list[float]] = []
    for f in doc.get("features") or []:
        props = f.get("properties") or {}
        if keep is not None and not keep(props):
            continue
        for line in lines_of(f.get("geometry")):
            out += clip_line(proj, line)
    return out


def cities_layer(doc: dict[str, Any], proj: Projection) -> list[list[Any]]:
    out = []
    for f in doc.get("features") or []:
        g, p = f.get("geometry") or {}, f.get("properties") or {}
        try:
            lon, lat = (float(v) for v in g["coordinates"][:2])
        except (KeyError, TypeError, ValueError):
            continue
        if proj.near(lat, lon) and proj.inside(*(xy := proj.xy(lat, lon))):
            out.append([round(xy[0] * 10), round(xy[1] * 10), str(p.get("name") or "")[:40], int(p.get("pop_max") or 0)])
    return sorted(out, key=lambda c: -c[3])


def airports_layer(rows: Iterable[dict[str, str]], proj: Projection) -> list[list[Any]]:
    out = []
    for r in rows:
        kind = AIRPORT_TYPES.get(r.get("type", ""))
        try:
            lat, lon = float(r["latitude_deg"]), float(r["longitude_deg"])
        except (KeyError, TypeError, ValueError):
            continue
        if kind and proj.near(lat, lon) and proj.inside(*(xy := proj.xy(lat, lon))):
            out.append([round(xy[0] * 10), round(xy[1] * 10), (r.get("ident") or "")[:8], (r.get("name") or "")[:60], kind])
    return out


def runways_layer(rows: Iterable[dict[str, str]], proj: Projection, airports: set[str]) -> list[list[int]]:
    out = []
    for r in rows:
        if r.get("airport_ident") not in airports or r.get("closed") == "1":
            continue
        try:
            a = proj.xy(float(r["le_latitude_deg"]), float(r["le_longitude_deg"]))
            b = proj.xy(float(r["he_latitude_deg"]), float(r["he_longitude_deg"]))
        except (KeyError, TypeError, ValueError):
            continue
        if proj.inside(*a):
            out.append([round(a[0] * 10), round(a[1] * 10), round(b[0] * 10), round(b[1] * 10)])
    return out


def build(lat: float, lon: float, radius_nm: float, src: dict[str, pathlib.Path]) -> dict[str, Any]:
    proj = Projection(lat, lon, radius_nm)
    load = lambda k: json.loads(src[k].read_text(encoding="utf-8"))           # noqa: E731
    with src["airports"].open(encoding="utf-8", newline="") as fh:
        airports = airports_layer(csv.DictReader(fh), proj)
    big = {a[2] for a in airports if a[4] in ("L", "M")}
    with src["runways"].open(encoding="utf-8", newline="") as fh:
        runways = runways_layer(csv.DictReader(fh), proj, big)
    roads = load("roads")
    return {"version": 1, "radius_nm": radius_nm, "unit": "0.1 nm east/north of the observatory",
            "built_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
            "attribution": ATTRIBUTION,
            "layers": {"coast": geo_layer(load("coast"), proj), "lakes": geo_layer(load("lakes"), proj),
                       "states": geo_layer(load("states"), proj), "counties": geo_layer(load("counties"), proj),
                       "roads": geo_layer(roads, proj, lambda p: p.get("type") == "Major Highway"),
                       "roads2": geo_layer(roads, proj, lambda p: p.get("type") == "Secondary Highway"),
                       "cities": cities_layer(load("cities"), proj), "airports": airports, "runways": runways}}


def fetch(cache: pathlib.Path, log: Any = print) -> dict[str, pathlib.Path]:
    cache.mkdir(parents=True, exist_ok=True)
    out = {}
    for key, url in SOURCES.items():
        dest = cache / url.rsplit("/", 1)[1]
        if not dest.exists() or dest.stat().st_size == 0:
            log(f"downloading {url}")
            tmp = dest.with_suffix(dest.suffix + ".part")
            req = urllib.request.Request(url, headers={"User-Agent": "starlab-aircraft-tracker (one-time basemap build)"})
            with urllib.request.urlopen(req, timeout=120) as r, tmp.open("wb") as fh:
                while chunk := r.read(1 << 20):
                    fh.write(chunk)
            tmp.replace(dest)
        out[key] = dest
    return out


def main(s: Any, radius_nm: float, cache: str) -> int:
    src = fetch(pathlib.Path(cache).expanduser())
    doc = build(float(s.lat), float(s.lon), radius_nm, src)
    out = s.path("basemap.json")
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(".tmp")
    tmp.write_text(json.dumps(doc, separators=(",", ":")))
    tmp.replace(out)
    counts = {k: len(v) for k, v in doc["layers"].items()}
    print(f"wrote {out} ({out.stat().st_size / 1e6:.1f} MB, {radius_nm:g} nm): {counts}")
    return 0
