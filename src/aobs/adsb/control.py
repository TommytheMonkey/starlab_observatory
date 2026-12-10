"""ADS-B watch API on 127.0.0.1 (broker bearer token; Starlab's web UI reaches it through web/adsb_proxy.py):

  GET  /v1/adsb                      status: lease, readsb, the last minute / 30 min / 24 h
  GET  /v1/adsb/report?minutes=30    messages/s, aircraft, max range over the last N minutes (1-1440)
  GET  /v1/adsb/aircraft             readsb's aircraft.json as it is (Starlab's cross-check with World Watch reads it)
  GET  /v1/adsb/scope                the aircraft heard in the last minute with distance and bearing, nearest first
  GET  /v1/adsb/basemap              the outline map around the observatory (basemap.py; 404 until built)
  POST /v1/adsb/want                 the Aircraft Tracker page's heartbeat: track for hold_s from now (on demand)
  POST /v1/adsb/done                 give the receiver back now

Nothing here changes what readsb does with what it hears: it never feeds anyone.
"""
from __future__ import annotations

import hmac
import json
import logging
import pathlib
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlsplit

from .config import Settings
from .daemon import Watch, scope

LOG = logging.getLogger("aobs.adsb.control")


def make_handler(s: Settings, token: str, watch: Watch) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        server_version = "starlab-adsb"
        sys_version = ""

        def log_message(self, fmt: str, *args: Any) -> None:
            LOG.debug(fmt, *args)

        def _send(self, code: int, body: Any) -> None:
            data = body if isinstance(body, bytes) else json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def _authorized(self) -> bool:
            return hmac.compare_digest(self.headers.get("Authorization", "").encode(), f"Bearer {token}".encode())

        def do_GET(self) -> None:  # noqa: N802
            if not self._authorized():
                return self._send(401, {"error": "broker token required"})
            url = urlsplit(self.path)
            path, q = url.path.rstrip("/"), parse_qs(url.query)
            if path == "/v1/adsb":
                return self._send(200, watch.status())
            if path == "/v1/adsb/report":
                try:
                    minutes = float((q.get("minutes") or ["30"])[0])
                except ValueError:
                    minutes = -1
                if not 1 <= minutes <= 1440:
                    return self._send(400, {"error": "minutes must be 1-1440"})
                return self._send(200, {"receiver": s.receiver, "gain": s.gain, **watch.stats.summary(minutes)})
            if path == "/v1/adsb/scope":
                doc: dict[str, Any] = {}
                if watch.running():
                    try:
                        doc = json.loads((pathlib.Path(s.json_dir) / "aircraft.json").read_text())
                    except (OSError, ValueError):
                        doc = {}
                return self._send(200, {"tracking": watch.running(), "state": watch.state,
                                        "now": doc.get("now"), "messages": doc.get("messages"),
                                        "aircraft": scope(doc, float(s.lat), float(s.lon)) if doc else []})
            if path == "/v1/adsb/basemap":
                try:
                    return self._send(200, s.path("basemap.json").read_bytes())
                except OSError:
                    return self._send(404, {"error": "no map yet: python -m aobs.adsb basemap", "built": False})
            if path == "/v1/adsb/aircraft":
                try:
                    return self._send(200, (pathlib.Path(s.json_dir) / "aircraft.json").read_bytes())
                except OSError:
                    return self._send(503, {"error": "no aircraft.json yet (readsb not running?)"})
            return self._send(404, {"error": "not found"})

        def do_POST(self) -> None:  # noqa: N802
            if not self._authorized():
                return self._send(401, {"error": "broker token required"})
            path = urlsplit(self.path).path.rstrip("/")
            if path == "/v1/adsb/want":
                return self._send(200, watch.want())
            if path == "/v1/adsb/done":
                return self._send(200, watch.done())
            self._send(405, {"error": "read-only"})

    return Handler


class ControlServer:
    def __init__(self, s: Settings, token: str, watch: Watch, port: int | None = None):
        self.httpd = ThreadingHTTPServer(("127.0.0.1", s.control_port if port is None else port),
                                         make_handler(s, token, watch))
        self.port = self.httpd.server_address[1]
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        self._thread = threading.Thread(target=self.httpd.serve_forever, name="adsb-control", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
