"""RF log control API on 127.0.0.1 (broker bearer token; Starlab's web UI reaches it through web/rflog_proxy.py):

  GET  /v1/rflog                    status, who has the receiver, the pirate watch's state
  POST /v1/rflog/owner   {"owner": "rflog" | "piratewatch" | "none"}   the handover (daemon.set_owner)
  POST /v1/rflog/antenna {"port": 1 | 2}                               ANTSW-01 for the RF log (only the discone,
                                                                        port 2, covers 315/433/915 MHz)
  POST /v1/rflog/gain    {"gain": "auto" | dB}                         R09's tuner gain for the RF log (rtl_433 -g;
                                                                        restarts rtl_433 under the same lease)
  POST /v1/rflog/lend    {"to": "adsb", "seconds": 0-900}              lend the receiver for a while (daemon.lend:
                                                                        the RF log lets go, and takes it back when the
                                                                        lend runs out; 0 = hand it back now)
"""
from __future__ import annotations

import hmac
import json
import logging
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from .config import TUNER_GAINS, Settings, parse_gain
from .daemon import (ANTENNAS, BORROWERS, Pirate, Watch, lend, pirate_summary, read_control, set_owner,
                     write_control)

LOG = logging.getLogger("aobs.rflog.control")
COVERAGE_NOTE = "Only the discone (port 2) covers 315, 433.92 and 915 MHz; the M2 Eggbeater is a 135-150 MHz antenna."


def who_has(s: Settings, owner: str, pirate: dict[str, Any], lent_to: str | None = None,
            lent_until: str | None = None) -> str:
    if owner == "rflog" and lent_to:
        return f"{s.receiver} is lent to {BORROWERS.get(lent_to, lent_to)} until {(lent_until or '')[11:19]} UTC"
    if owner == "rflog":
        return f"{s.receiver} is the RF log's (pirate watch off until turned back on)"
    if owner == "piratewatch":
        return f"{s.receiver} is the pirate watch's (RF log off)"
    return f"{s.receiver}: RF log and pirate watch both off"


def snapshot(s: Settings, watch: Watch, pirate: Pirate) -> dict[str, Any]:
    st = watch.status()
    p = pirate_summary(pirate.status())
    return {"status": st, "owner": st["owner"], "pirate": p, "who_has": who_has(s, st["owner"], p, st.get("lent_to"), st.get("lent_until")),
            "antennas": {} if s.direct else {str(k): v for k, v in ANTENNAS.items()},
            "coverage_note": "" if s.direct else COVERAGE_NOTE,
            "gains": ["auto"] + [f"{g:.1f}" for g in TUNER_GAINS]}


def make_handler(s: Settings, token: str, watch: Watch, pirate: Pirate) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        server_version = "starlab-rflog"
        sys_version = ""

        def log_message(self, fmt: str, *args: Any) -> None:
            LOG.debug(fmt, *args)

        def _send(self, code: int, body: dict[str, Any]) -> None:
            data = json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _authorized(self) -> bool:
            got = self.headers.get("Authorization", "")
            if hmac.compare_digest(got.encode(), f"Bearer {token}".encode()):
                return True
            self._send(401, {"detail": "broker token required"})
            return False

        def _body(self) -> dict[str, Any]:
            n = int(self.headers.get("Content-Length") or 0)
            if n > 4096:
                raise ValueError("body too large")
            body = json.loads(self.rfile.read(n) or b"{}")
            if not isinstance(body, dict):
                raise ValueError("a JSON object is expected")
            return body

        def do_GET(self) -> None:  # noqa: N802
            if not self._authorized():
                return
            if self.path.split("?")[0] == "/v1/rflog":
                return self._send(200, snapshot(s, watch, pirate))
            self._send(404, {"detail": "not found"})

        def do_POST(self) -> None:  # noqa: N802
            if not self._authorized():
                return
            try:
                if self.path == "/v1/rflog/owner":
                    owner = self._body().get("owner")
                    done = set_owner(s, watch.status, pirate, owner)
                    return self._send(200, {**done, **snapshot(s, watch, pirate)})
                if self.path == "/v1/rflog/lend":
                    body = self._body()
                    done = lend(s, watch.status, body.get("to"), body.get("seconds"), clock=watch.clock)
                    return self._send(200, {**done, **snapshot(s, watch, pirate)})
                if self.path == "/v1/rflog/antenna":
                    port = self._body().get("port")
                    if s.direct:
                        return self._send(409, {"detail": f"{s.receiver} is wired directly to the {s.antenna}: there is "
                                                          "no antenna switch to change (antenna_port = \"direct\" in "
                                                          "rflog.toml)"})
                    if isinstance(port, bool) or port not in ANTENNAS:
                        raise ValueError("port must be 1 (M2 Eggbeater) or 2 (discone)")
                    if read_control(s)["owner"] == "piratewatch":
                        return self._send(409, {"detail": "the pirate watch has the receiver and uses its own antenna "
                                                          "setting (antenna_port in piratewatch.toml)"})
                    write_control(s, antenna_port=port)
                    out = snapshot(s, watch, pirate)
                    out["status"]["antenna_port"], out["status"]["antenna"] = port, ANTENNAS[port]
                    if port != 2:
                        out["warning"] = COVERAGE_NOTE
                    return self._send(200, out)
                if self.path == "/v1/rflog/gain":
                    gain = parse_gain(self._body().get("gain"))
                    if read_control(s)["owner"] == "piratewatch":
                        return self._send(409, {"detail": "the pirate watch has the receiver and uses its own gain "
                                                          "setting (piratewatch.toml)"})
                    write_control(s, gain=gain)
                    LOG.info("gain -> %s", gain)
                    out = snapshot(s, watch, pirate)
                    out["status"]["gain"] = gain
                    return self._send(200, out)
            except ValueError as exc:
                return self._send(400, {"detail": str(exc)})
            except RuntimeError as exc:
                return self._send(409, {"detail": str(exc)})
            self._send(404, {"detail": "not found"})

    return Handler


class ControlServer:
    def __init__(self, s: Settings, token: str, watch: Watch, pirate: Pirate, port: int | None = None):
        self.httpd = ThreadingHTTPServer(("127.0.0.1", s.control_port if port is None else port),
                                         make_handler(s, token, watch, pirate))
        self.port = self.httpd.server_address[1]
        self._thread = threading.Thread(target=self.httpd.serve_forever, kwargs={"poll_interval": 0.5},
                                        name="rflog-control", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
