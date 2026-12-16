"""2m Sats API on 127.0.0.1 (broker bearer token; Starlab's web UI reaches it through web/sats2m_proxy.py):

  GET  /v1/sats2m                         status: state, badge, lease, bias tee, next pass, settings, USB note
  GET  /v1/sats2m/passes                  the planned passes (next 24 h) with what the watch does about each, and why
  GET  /v1/sats2m/bookings?hours=72       the passes it booked and what came of them
  GET  /v1/sats2m/decodes?hours=72        last decodes: AO-73 telemetry, SSTV images, FM audio, APRS per pass
  GET  /v1/sats2m/packets?hours=24[&kind=idle|pass]   APRS heard (decoded text also <rf_data>-wrapped)
  GET  /v1/sats2m/stations?hours=24       APRS stations heard, with counts
  GET  /v1/sats2m/targets                 each target: status verdict (SatNOGS DB / AMSAT), downlinks, settings
  GET  /v1/sats2m/events?hours=24
  POST /v1/sats2m/settings {…}            enabled, idle_aprs, booking, targets {key: {enabled, min_max_elevation_deg,
                                          extra_downlinks, windows [{start, end, note}] (ISS, SONATE-2),
                                          events_only (ISS)}}
  POST /v1/sats2m/on, /v1/sats2m/off      the R05 card's switch (enabled true / false)
"""
from __future__ import annotations

import datetime as dt
import hmac
import json
import logging
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlsplit

from .config import Settings, read_live
from .daemon import Watch
from .store import iso
from .targets import OPTIONAL_DOWNLINKS, TARGETS, enabled, with_live

LOG = logging.getLogger("aobs.sats2m.control")


def targets_view(watch: Watch) -> list[dict[str, Any]]:
    live = read_live(watch.s)
    out = []
    for t in TARGETS:
        tl = with_live(t, live)
        st = watch.tstatus.get(t.key) or {}
        out.append({"key": t.key, "name": t.name, "norad": t.norad, "priority": t.priority,
                    "enabled": enabled(t, live), "min_max_elevation_deg": tl.min_max_elevation_deg,
                    "sunlit_only": t.sunlit_only, "post": t.post,
                    "downlinks": [{k: d[k] for k in ("id", "hz", "mode", "pipeline")} for d in tl.dls()],
                    "optional_downlinks": list(OPTIONAL_DOWNLINKS.get(t.key, ())),
                    "gate": t.gate, "mode_unknown": t.mode_unknown, "events_only": tl.events_only,
                    "windows": [{"start": a, "end": b, "note": n} for a, b, n in tl.windows],
                    "status": {k: st.get(k) for k in ("ok", "why", "satnogs", "amsat", "evidence", "checked_at",
                                                      "error")}})
    return out


def make_handler(s: Settings, token: str, watch: Watch) -> type[BaseHTTPRequestHandler]:
    store = watch.store

    class Handler(BaseHTTPRequestHandler):
        server_version = "starlab-sats2m"
        sys_version = ""

        def log_message(self, fmt: str, *args: Any) -> None:
            LOG.debug(fmt, *args)

        def _send(self, code: int, body: Any) -> None:
            data = json.dumps(body, default=str).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def _authorized(self) -> bool:
            return hmac.compare_digest(self.headers.get("Authorization", "").encode(), f"Bearer {token}".encode())

        def _since(self, q: dict[str, list[str]], default: float) -> str:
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
                if path == "/v1/sats2m":
                    return self._send(200, watch.status())
                if path == "/v1/sats2m/passes":
                    return self._send(200, {"at": watch.plan_at, "error": watch.plan_error, "passes": watch.plan_rows})
                if path == "/v1/sats2m/bookings":
                    return self._send(200, {"bookings": store.bookings(self._since(q, 72))})
                if path == "/v1/sats2m/decodes":
                    return self._send(200, {"decodes": store.decodes(self._since(q, 72))})
                if path == "/v1/sats2m/packets":
                    kind = (q.get("kind") or [""])[0]
                    if kind not in ("", "idle", "pass"):
                        raise ValueError("kind must be idle or pass")
                    return self._send(200, {"packets": store.packets(self._since(q, 24), kind or None)})
                if path == "/v1/sats2m/stations":
                    return self._send(200, {"stations": store.stations(self._since(q, 24))})
                if path == "/v1/sats2m/targets":
                    return self._send(200, {"targets": targets_view(watch)})
                if path == "/v1/sats2m/events":
                    return self._send(200, {"events": store.events(self._since(q, 24))})
            except ValueError as exc:
                return self._send(400, {"error": str(exc)})
            return self._send(404, {"error": "not found"})

        def do_POST(self) -> None:  # noqa: N802
            if not self._authorized():
                return self._send(401, {"error": "broker token required"})
            path = urlsplit(self.path).path.rstrip("/")
            try:
                n = int(self.headers.get("Content-Length") or 0)
                if n > 65536:
                    raise ValueError("body too large")
                body = json.loads(self.rfile.read(n) or b"{}") if n else {}
                if not isinstance(body, dict):
                    raise ValueError("JSON object expected")
                if path == "/v1/sats2m/settings":
                    return self._send(200, {"settings": watch.change(body)})
                if path in ("/v1/sats2m/on", "/v1/sats2m/off"):
                    watch.change({"enabled": path.endswith("/on")})
                    return self._send(200, watch.status())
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
        self._thread = threading.Thread(target=self.httpd.serve_forever, name="sats2m-control", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
