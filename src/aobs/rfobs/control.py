"""The RF observatory's API on 127.0.0.1:<control_port> (the broker token). Starlab's web page reaches it through
aobs.web.rfobs_proxy with the usual sign-in; nothing else listens.

  GET  /v1/rfobs/overview          ?today=ISO (the browser's local midnight)
  GET  /v1/rfobs/devices           ?q category model band ownership receiver active=1h|24h|7d|30d monitor=1 sort limit offset
  GET  /v1/rfobs/devices/<id>      ?range|from/to
  GET  /v1/rfobs/devices/<id>/telemetry  ?field=..&range
  GET  /v1/rfobs/packets           ?q model band receiver category modulation device range|from/to after before limit repeats=0
  GET  /v1/rfobs/export            the packet filters + format=json|csv (owned / authorized devices only)
  GET  /v1/rfobs/spectrum          ?range|from/to receiver tz
  GET  /v1/rfobs/analytics         ?range|from/to
  GET  /v1/rfobs/environment       ?tz=minutes   sensor cards; history for owned / authorized sensors only
  GET  /v1/rfobs/climate           ?range|from/to receiver   the long-term record (no device identities)
  GET  /v1/rfobs/protocols         ?all=1
  GET  /v1/rfobs/protocols/<model>
  GET  /v1/rfobs/discoveries       ?state=new|ack|dismissed|all kind severity category before limit
  GET  /v1/rfobs/receivers
  POST /v1/rfobs/devices/<id>      {name, notes, ownership: ""|owned|authorized, monitor, max_silence_s, category_override}
  POST /v1/rfobs/devices/<id>/forget
  POST /v1/rfobs/discoveries       {ids: [..] | "all", state: ack|dismissed|new}
  POST /v1/rfobs/purge             {what: "others" | "all", before?: ISO}   (packets)
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import re
import secrets
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable
from urllib.parse import parse_qs, unquote, urlsplit

from . import views
from .store import Store, parse

LOG = logging.getLogger("aobs.rfobs.control")
UTC = dt.timezone.utc


def make_handler(st: Store, token: str, clock: Callable[[], dt.datetime]) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        server_version = "starlab-rfobs/1"

        def log_message(self, fmt: str, *args: Any) -> None:
            LOG.debug("%s %s", self.address_string(), fmt % args)

        def _send(self, code: int, body: Any, ctype: str = "application/json", extra: dict[str, str] | None = None) -> None:
            data = body if isinstance(body, bytes) else json.dumps(body, default=str).encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(data)

        def _authorized(self) -> bool:
            got = self.headers.get("Authorization", "")
            if got.startswith("Bearer ") and token and secrets.compare_digest(got[7:].strip(), token):
                return True
            self._send(401, {"detail": "bad or missing bearer token"})
            return False

        def _body(self) -> dict[str, Any]:
            n = min(int(self.headers.get("Content-Length") or 0), 16384)
            try:
                body = json.loads(self.rfile.read(n) or b"{}")
            except ValueError:
                body = None
            if not isinstance(body, dict):
                raise views.BadRequest("the body must be a JSON object")
            return body

        def do_GET(self) -> None:  # noqa: N802
            if not self._authorized():
                return
            url = urlsplit(self.path)
            path, q, now = url.path.rstrip("/"), parse_qs(url.query), clock()
            try:
                if path == "/v1/rfobs/overview":
                    return self._send(200, views.overview(st, q, now))
                if path == "/v1/rfobs/devices":
                    return self._send(200, views.devices(st, q, now))
                if m := re.fullmatch(r"/v1/rfobs/devices/(\d{1,12})", path):
                    d = views.device_detail(st, int(m.group(1)), q, now)
                    return self._send(200, d) if d else self._send(404, {"detail": "no such device (forgotten?)"})
                if m := re.fullmatch(r"/v1/rfobs/devices/(\d{1,12})/telemetry", path):
                    return self._send(200, views.telemetry_series(st, int(m.group(1)), q, now))
                if path == "/v1/rfobs/packets":
                    return self._send(200, views.packets(st, q, now))
                if path == "/v1/rfobs/export":
                    name, body, ctype = views.export(st, q, now)
                    return self._send(200, body, ctype, {"Content-Disposition": f'attachment; filename="{name}"'})
                if path == "/v1/rfobs/spectrum":
                    return self._send(200, views.spectrum(st, q, now))
                if path == "/v1/rfobs/analytics":
                    return self._send(200, views.analytics(st, q, now))
                if path == "/v1/rfobs/environment":
                    return self._send(200, views.environment(st, q, now))
                if path == "/v1/rfobs/climate":
                    return self._send(200, views.climate_view(st, q, now))
                if path == "/v1/rfobs/protocols":
                    return self._send(200, views.protocols(st, q))
                if m := re.fullmatch(r"/v1/rfobs/protocols/([^/]{1,80})", path):
                    return self._send(200, views.protocol(st, unquote(m.group(1))))
                if path == "/v1/rfobs/discoveries":
                    return self._send(200, views.discoveries(st, q))
                if path == "/v1/rfobs/receivers":
                    return self._send(200, views.receivers(st, now))
            except views.BadRequest as exc:
                return self._send(400, {"detail": str(exc)})
            self._send(404, {"detail": "not found"})

        def do_POST(self) -> None:  # noqa: N802
            if not self._authorized():
                return
            path, now = urlsplit(self.path).path.rstrip("/"), clock()
            try:
                body = self._body()
                if m := re.fullmatch(r"/v1/rfobs/devices/(\d{1,12})", path):
                    d = st.update_device(int(m.group(1)), **body)
                    LOG.info("device %s updated: %s", m.group(1), ", ".join(sorted(body)))
                    return self._send(200, d) if d else self._send(404, {"detail": "no such device"})
                if m := re.fullmatch(r"/v1/rfobs/devices/(\d{1,12})/forget", path):
                    n = st.forget_device(int(m.group(1)))
                    LOG.info("device %s forgotten: %s", m.group(1), n)
                    return self._send(200, {"deleted": n})
                if path == "/v1/rfobs/discoveries":
                    ids = body.get("ids")
                    if ids != "all" and not (isinstance(ids, list) and all(isinstance(i, int) and not isinstance(i, bool)
                                                                            for i in ids) and len(ids) <= 1000):
                        raise views.BadRequest('ids must be a list of ids or "all"')
                    n = st.set_discovery_state(None if ids == "all" else ids, str(body.get("state")), now)
                    return self._send(200, {"changed": n})
                if path == "/v1/rfobs/purge":
                    what = body.get("what")
                    if what not in ("others", "all"):
                        raise views.BadRequest('what must be "others" or "all"')
                    before = parse(body.get("before")) if body.get("before") else None
                    n = st.purge_packets(before, owned=False if what == "others" else None)
                    LOG.info("purged %s packets (%s, before %s)", n, what, before)
                    return self._send(200, {"deleted_packets": n})
            except (views.BadRequest, ValueError, TypeError) as exc:
                return self._send(400, {"detail": str(exc)})
            self._send(404, {"detail": "not found"})

    return Handler


class ControlServer:
    def __init__(self, st: Store, token: str, port: int, clock: Callable[[], dt.datetime] = lambda: dt.datetime.now(UTC)):
        self.httpd = ThreadingHTTPServer(("127.0.0.1", port), make_handler(st, token, clock))
        self.httpd.daemon_threads = True
        self.port = self.httpd.server_address[1]
        self._thread = threading.Thread(target=self.httpd.serve_forever, kwargs={"poll_interval": 0.5},
                                        name="rfobs-control", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
