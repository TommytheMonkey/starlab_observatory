"""Sonde Watch API on 127.0.0.1 (broker bearer token; Starlab's web UI reaches it through web/sonde_proxy.py, and the
Starlab Brain through its sonde_watch tool):

  GET  /v1/sonde                          status: state, badge, lease, bias tee, next booking on R07, settings, live sondes
  GET  /v1/sonde/live                     sondes heard in the last 15 min: telemetry, track, prediction, look angles
  GET  /v1/sonde/flights?day=YYYY-MM-DD   that day's flights (UTC; default today), or ?since=ISO
  GET  /v1/sonde/flights/<id>             one flight with its track (?every=N thins it)
  GET  /v1/sonde/flights/<id>/export.(csv|geojson|kml)
  GET  /v1/sonde/days                     days with flights, newest first (the archive)
  GET  /v1/sonde/reach?hours=24           signal level against distance and elevation, every frame
  GET  /v1/sonde/events?hours=24          sondes found, ISS yields and resumes, settings changes, errors
  GET  /v1/sonde/autorx-log               auto_rx's own last 200 log lines (scans, detections, decoders)
  GET  /v1/sonde/iq                       the last IQ checks of 400-406 MHz (the R07 card)
  GET  /v1/sonde/basemap                  the outline map around the observatory (404 until built)
  POST /v1/sonde/start {"minutes": 120}   scan now, regardless of the windows (bookings on R07 still win)
  POST /v1/sonde/stop                     stop until the end of the current window
  POST /v1/sonde/resume                   undo stop
  POST /v1/sonde/settings {…}             enabled, windows, always_when_idle, upload, callsign, share_position
  POST /v1/sonde/iq-check                 sweep 400-406 MHz now (only while R07 is free)
"""
from __future__ import annotations

import csv
import datetime as dt
import hmac
import io
import json
import logging
import math
import re
import threading
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlsplit

from ..stratolink.geo import bearing_deg, distance_m
from . import sites as launch_sites
from .config import Settings
from .daemon import IN_FLIGHT_S, Watch
from .store import iso

LOG = logging.getLogger("aobs.sonde.control")
FLIGHT = re.compile(r"/v1/sonde/flights/(\d{1,9})(?:/export\.(csv|geojson|kml))?")
DAY = re.compile(r"\d{4}-\d{2}-\d{2}")
TYPES = {"csv": "text/csv", "geojson": "application/geo+json", "kml": "application/vnd.google-earth.kml+xml"}


COLUMNS = ("t", "lat", "lon", "alt", "vel_v", "vel_h", "heading", "temp", "humidity", "pressure", "snr", "freq_mhz",
           "batt", "sats", "km", "elev", "az")


def export(kind: str, fl: dict[str, Any], track: list[dict[str, Any]]) -> str:
    name = f"Sonde {fl['serial']} {fl['day']}"
    if kind == "csv":
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(COLUMNS)
        for f in track:
            w.writerow(["" if f.get(c) is None else f[c] for c in COLUMNS])
        return buf.getvalue()
    if kind == "geojson":
        meta = {k: fl.get(k) for k in ("serial", "type", "subtype", "freq_mhz", "site", "max_alt", "first_heard",
                                       "last_heard")}
        line = {"type": "Feature", "properties": {"name": name, **meta, "times": [f["t"] for f in track]},
                "geometry": {"type": "LineString", "coordinates": [[f["lon"], f["lat"], f["alt"] or 0] for f in track]}}
        return json.dumps({"type": "FeatureCollection", "name": name, "features": [line]})
    coords = " ".join(f"{f['lon']:.6f},{f['lat']:.6f},{(f['alt'] or 0):.0f}" for f in track)
    when = "".join(f"<when>{escape(f['t'])}</when>" for f in track)
    gx = "".join(f"<gx:coord>{f['lon']:.6f} {f['lat']:.6f} {(f['alt'] or 0):.0f}</gx:coord>" for f in track)
    return ('<?xml version="1.0" encoding="UTF-8"?>\n<kml xmlns="http://www.opengis.net/kml/2.2" '
            'xmlns:gx="http://www.google.com/kml/ext/2.2"><Document>'
            f"<name>{escape(name)}</name><Placemark><name>{escape(name)}</name><gx:Track>"
            f"<altitudeMode>absolute</altitudeMode>{when}{gx}</gx:Track></Placemark>"
            f"<Placemark><name>{escape(name)} path</name><LineString><altitudeMode>absolute</altitudeMode>"
            f"<coordinates>{coords}</coordinates></LineString></Placemark></Document></kml>\n")


def rel(s: Settings, lat: float, lon: float) -> list[int]:
    """lat/lon -> [east, north] in tenths of a nautical mile from the station: the outline map's own units, so the page
    draws sondes without ever knowing where the station is."""
    d = distance_m(float(s.lat), float(s.lon), lat, lon) / 1852
    b = math.radians(bearing_deg(float(s.lat), float(s.lon), lat, lon))
    return [round(d * math.sin(b) * 10), round(d * math.cos(b) * 10)]


def placed(s: Settings, fl: dict[str, Any], track: list[dict[str, Any]]) -> dict[str, Any]:
    """A flight for the page: every point, the burst and the prediction with map coordinates too."""
    out = {k: v for k, v in fl.items() if k != "new"}
    out["track"] = [{**f, "xy": rel(s, f["lat"], f["lon"])} for f in track if f.get("lat") is not None]
    if fl.get("max_alt_lat") is not None and fl.get("burst"):
        out["burst_xy"] = rel(s, fl["max_alt_lat"], fl["max_alt_lon"])
    pred = fl.get("prediction")
    if pred:
        pred = dict(pred)
        pred["path_xy"] = [rel(s, la, lo) for la, lo, _ in pred.get("path") or []]
        for k in ("landing", "burst"):
            if pred.get(k):
                pt = pred[k]
                pred[k] = {**pt, "xy": rel(s, pt["lat"], pt["lon"]),
                           "km": round(distance_m(float(s.lat), float(s.lon), pt["lat"], pt["lon"]) / 1000, 1),
                           "az": round(bearing_deg(float(s.lat), float(s.lon), pt["lat"], pt["lon"]))}
        out["prediction"] = pred
    return out


def make_handler(s: Settings, token: str, watch: Watch) -> type[BaseHTTPRequestHandler]:
    store = watch.store

    class Handler(BaseHTTPRequestHandler):
        server_version = "starlab-sonde"
        sys_version = ""

        def log_message(self, fmt: str, *args: Any) -> None:
            LOG.debug(fmt, *args)

        def _send(self, code: int, body: Any, ctype: str = "application/json", name: str = "") -> None:
            data = body if isinstance(body, bytes) else (body.encode() if isinstance(body, str)
                                                         else json.dumps(body, default=str).encode())
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            if name:
                self.send_header("Content-Disposition", f'attachment; filename="{name}"')
            self.end_headers()
            self.wfile.write(data)

        def _authorized(self) -> bool:
            return hmac.compare_digest(self.headers.get("Authorization", "").encode(), f"Bearer {token}".encode())

        def _body(self) -> dict[str, Any]:
            n = int(self.headers.get("Content-Length") or 0)
            if n > 65536:
                raise ValueError("body too large")
            doc = json.loads(self.rfile.read(n) or b"{}") if n else {}
            if not isinstance(doc, dict):
                raise ValueError("JSON object expected")
            return doc

        def _hours(self, q: dict[str, list[str]], default: float) -> str:
            try:
                h = float((q.get("hours") or [str(default)])[0])
            except ValueError:
                h = -1
            if not 0 < h <= 24 * 31:
                raise ValueError("hours must be 1-744")
            return iso(watch.clock() - dt.timedelta(hours=h))

        def do_GET(self) -> None:  # noqa: N802
            if not self._authorized():
                return self._send(401, {"error": "broker token required"})
            url = urlsplit(self.path)
            path, q = url.path.rstrip("/"), parse_qs(url.query)
            try:
                return self._get(path, q)
            except ValueError as exc:
                return self._send(400, {"error": str(exc)})

        def _get(self, path: str, q: dict[str, list[str]]) -> None:
            if path == "/v1/sonde":
                return self._send(200, watch.status())
            if path == "/v1/sonde/live":
                out = [placed(s, fl, store.track(fl["id"], every=max(1, fl["frames"] // 1500)))
                       for fl in watch.heard(IN_FLIGHT_S)]
                return self._send(200, {"at": iso(watch.clock()), "state": watch.state, "badge": watch.badge(),
                                        "sondes": out, "sites": [{**x, "xy": rel(s, x["lat"], x["lon"])}
                                                                 for x in launch_sites.SITES]})
            if path == "/v1/sonde/flights":
                day, since = (q.get("day") or [""])[0], (q.get("since") or [""])[0]
                if day and not DAY.fullmatch(day):
                    raise ValueError("day must be YYYY-MM-DD")
                if not day and not since:
                    day = iso(watch.clock())[:10]
                return self._send(200, {"day": day or None, "flights": store.flights(day=day or None,
                                                                                     since=since or None)})
            m = FLIGHT.fullmatch(path)
            if m:
                fl = store.flight(int(m[1]))
                if fl is None:
                    return self._send(404, {"error": "no such flight"})
                if m[2]:
                    return self._send(200, export(m[2], fl, store.track(fl["id"])), TYPES[m[2]],
                                      f"sonde-{fl['serial']}-{fl['day']}.{m[2]}")
                every = int((q.get("every") or ["1"])[0] or 1)
                return self._send(200, placed(s, fl, store.track(fl["id"], every=max(1, min(every, 100)))))
            if path == "/v1/sonde/days":
                return self._send(200, {"days": store.days()})
            if path == "/v1/sonde/reach":
                return self._send(200, {"frames": store.reach(self._hours(q, 24))})
            if path == "/v1/sonde/events":
                return self._send(200, {"events": store.events(self._hours(q, 24))})
            if path == "/v1/sonde/autorx-log":
                return self._send(200, {"running": watch.running(), "lines": list(watch.out_tail)[-200:]})
            if path == "/v1/sonde/iq":
                return self._send(200, {"checks": store.iq_checks(), "note": watch.iq_note,
                                        "receiver": s.receiver, "running": watch.running()})
            if path == "/v1/sonde/basemap":
                try:
                    return self._send(200, s.path("basemap.json").read_bytes())
                except OSError:
                    return self._send(404, {"error": "no map yet: python -m aobs.sonde basemap", "built": False})
            return self._send(404, {"error": "not found"})

        def do_POST(self) -> None:  # noqa: N802
            if not self._authorized():
                return self._send(401, {"error": "broker token required"})
            path = urlsplit(self.path).path.rstrip("/")
            try:
                body = self._body()
                if path == "/v1/sonde/start":
                    minutes = float(body.get("minutes", 120))
                    if not 5 <= minutes <= 720:
                        raise ValueError("minutes must be 5-720")
                    return self._send(200, watch.start_now(minutes))
                if path == "/v1/sonde/stop":
                    return self._send(200, watch.stop_now())
                if path == "/v1/sonde/resume":
                    return self._send(200, watch.resume())
                if path == "/v1/sonde/settings":
                    return self._send(200, {"settings": watch.change(body)})
                if path == "/v1/sonde/iq-check":
                    r = watch.want_iq()
                    return self._send(202 if r.get("queued") else 409, r)
            except ValueError as exc:
                return self._send(400, {"error": str(exc)})
            return self._send(404, {"error": "not found"})

    return Handler


class ControlServer:
    def __init__(self, s: Settings, token: str, watch: Watch, port: int | None = None):
        self.httpd = ThreadingHTTPServer(("127.0.0.1", s.control_port if port is None else port),
                                         make_handler(s, token, watch))
        self.port = self.httpd.server_address[1]
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        self._thread = threading.Thread(target=self.httpd.serve_forever, name="sonde-control", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
