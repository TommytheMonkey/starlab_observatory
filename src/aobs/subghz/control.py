"""The Sub-GHz watch's API on 127.0.0.1:<control_port> (broker bearer token). Starlab's web page reaches it through
aobs.web.subghz_proxy with the usual sign-in; nothing else listens.

  GET  /v1/subghz                   status, mode, listen preset, the latest sweep, burst counts
  GET  /v1/subghz/spectrum          ?range=15m|1h|6h|24h|7d | from&to     waterfall rows (peak per bin)
  GET  /v1/subghz/summary           ?range | from&to                      peak and floor per bin over the window
  GET  /v1/subghz/bursts            ?range | from&to, preset, before, limit
  GET  /v1/subghz/bursts/<id>       one burst with all its bits
  GET  /v1/subghz/bursts/<id>/decode   rtl_433 over the burst's pulses (a file input: no SDR is opened)
  GET  /v1/subghz/peaks             ?range | from&to   band-monitor peaks with a plain-English label
  GET  /v1/subghz/bands             what the tunable frequencies are used for
Bursts carry "explain": plain English for the burst (explain.describe).
  POST /v1/subghz/mode    {"mode": "both" | "monitor" | "listen" | "off"}
  POST /v1/subghz/listen  {"preset": key | "custom", "custom": {freq_mhz, modulation, baud, bandwidth_khz,
                                                                deviation_khz}, "squelch_db": 2-40}
There is no transmit endpoint, and the client underneath has no transmit command (cc1111.py).
"""
from __future__ import annotations

import datetime as dt
import hmac
import json
import logging
import re
import threading
from collections import OrderedDict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlsplit

from . import bands, explain
from .config import MODES, PRESETS, Settings, listen_config, read_control, write_control
from .daemon import Watch
from .store import Store, iso, parse

LOG = logging.getLogger("aobs.subghz.control")
UTC = dt.timezone.utc
RANGES = {"15m": dt.timedelta(minutes=15), "1h": dt.timedelta(hours=1), "6h": dt.timedelta(hours=6),
          "24h": dt.timedelta(hours=24), "7d": dt.timedelta(days=7), "30d": dt.timedelta(days=30)}
CUSTOM_KEYS = ("freq_mhz", "modulation", "baud", "bandwidth_khz", "deviation_khz")


def window(q: dict[str, list[str]], now: dt.datetime, default: str = "1h") -> tuple[dt.datetime, dt.datetime]:
    frm, to = (q.get("from") or [""])[0], (q.get("to") or [""])[0]
    if frm:
        a = parse(frm)
        b = parse(to) if to else now
        if not a < b or b - a > dt.timedelta(days=31):
            raise ValueError("from must be before to, at most 31 days apart")
        return a, b
    r = (q.get("range") or [default])[0]
    if r not in RANGES:
        raise ValueError(f"range must be one of {', '.join(RANGES)}")
    return now - RANGES[r], now


def snapshot(s: Settings, watch: Watch, store: Store) -> dict[str, Any]:
    now = watch.now()
    ctl = read_control(s)
    return {"status": watch.status(), "control": ctl, "modes": list(MODES),
            "presets": {k: v for k, v in PRESETS.items()},
            "segments": s.segments, "cycle": {"sweep_s": s.sweep_s, "listen_s": s.listen_s},
            "bursts_24h": store.burst_counts(now - dt.timedelta(hours=24)), "last_burst": explained(lb) if (lb := store.last_burst()) else None,
            "retention": {"spectrum_days": s.spectrum_days, "bursts_days": s.bursts_days}, "now": iso(now),
            "receive_only": True}


def explained(b: dict[str, Any]) -> dict[str, Any]:
    return {**b, "explain": explain.describe(b)}


def make_handler(s: Settings, token: str, watch: Watch, store: Store) -> type[BaseHTTPRequestHandler]:
    decoded: OrderedDict[int, dict[str, Any]] = OrderedDict()      # burst id -> rtl_433 result (bursts don't change)
    decode_lock = threading.Lock()

    class Handler(BaseHTTPRequestHandler):
        server_version = "starlab-subghz"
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
            u = urlsplit(self.path)
            q = parse_qs(u.query)
            now = watch.now()
            try:
                if u.path == "/v1/subghz":
                    return self._send(200, snapshot(s, watch, store))
                if u.path == "/v1/subghz/spectrum":
                    frm, to = window(q, now)
                    return self._send(200, {"from": iso(frm), "to": iso(to), **store.spectrum(frm, to)})
                if u.path == "/v1/subghz/summary":
                    frm, to = window(q, now)
                    return self._send(200, {"from": iso(frm), "to": iso(to),
                                            "segments": store.spectrum_summary(frm, to)})
                if u.path == "/v1/subghz/bursts":
                    frm, to = window(q, now, "24h")
                    preset = (q.get("preset") or [""])[0]
                    if preset and preset not in PRESETS and preset != "custom":
                        raise ValueError("unknown preset")
                    before = int((q.get("before") or ["0"])[0] or 0)
                    limit = max(1, min(500, int((q.get("limit") or ["100"])[0] or 100)))
                    return self._send(200, {"from": iso(frm), "to": iso(to),
                                            "bursts": [explained(b) for b in
                                                       store.bursts(frm, to, preset, before, limit)]})
                if u.path == "/v1/subghz/peaks":
                    frm, to = window(q, now, "24h")
                    return self._send(200, {"from": iso(frm), "to": iso(to), "busy_db": bands.BUSY_DB,
                                            "peaks": bands.find_peaks(store.spectrum_rows(frm, to))})
                if u.path == "/v1/subghz/bands":
                    return self._send(200, {"allocations": bands.allocations(0, 2e9)})
                m = re.fullmatch(r"/v1/subghz/bursts/(\d{1,12})(/decode)?", u.path)
                if m:
                    bid = int(m.group(1))
                    b = store.burst(bid)
                    if not b:
                        return self._send(404, {"detail": "no such burst"})
                    if not m.group(2):
                        return self._send(200, explained(b))
                    with decode_lock:                                 # one rtl_433 at a time
                        if bid not in decoded:
                            decoded[bid] = explain.decode(b)
                            while len(decoded) > 256:
                                decoded.popitem(last=False)
                        return self._send(200, {"id": bid, **decoded[bid]})
            except ValueError as exc:
                return self._send(400, {"detail": str(exc)})
            self._send(404, {"detail": "not found"})

        def do_POST(self) -> None:  # noqa: N802
            if not self._authorized():
                return
            try:
                body = self._body()
                if self.path == "/v1/subghz/mode":
                    mode = body.get("mode")
                    if mode not in MODES:
                        raise ValueError(f"mode must be one of {', '.join(MODES)}")
                    write_control(s, mode=mode)
                    LOG.info("mode -> %s", mode)
                elif self.path == "/v1/subghz/listen":
                    changes: dict[str, Any] = {}
                    preset = body.get("preset")
                    if preset is not None:
                        if preset == "custom":
                            raw = body.get("custom")
                            if not isinstance(raw, dict):
                                raise ValueError("custom needs freq_mhz, modulation, baud, bandwidth_khz")
                            custom = {k: raw[k] for k in CUSTOM_KEYS if k in raw}
                            listen_config(custom)                       # validate
                            changes["custom"] = custom
                        elif preset not in PRESETS:
                            raise ValueError(f"preset must be custom or one of {', '.join(PRESETS)}")
                        changes["preset"] = preset
                    if "squelch_db" in body:
                        sq = body["squelch_db"]
                        if isinstance(sq, bool) or not isinstance(sq, (int, float)) or not 2 <= sq <= 40:
                            raise ValueError("squelch_db must be a number, 2-40")
                        changes["squelch_db"] = float(sq)
                    if not changes:
                        raise ValueError("nothing to change: preset and/or squelch_db")
                    write_control(s, **changes)
                    LOG.info("listen -> %s", changes)
                else:
                    return self._send(404, {"detail": "not found"})
            except ValueError as exc:
                return self._send(400, {"detail": str(exc)})
            watch.changed.set()
            self._send(200, snapshot(s, watch, store))

    return Handler


class ControlServer:
    def __init__(self, s: Settings, token: str, watch: Watch, store: Store, port: int | None = None):
        self.httpd = ThreadingHTTPServer(("127.0.0.1", s.control_port if port is None else port),
                                         make_handler(s, token, watch, store))
        self.port = self.httpd.server_address[1]
        self._thread = threading.Thread(target=self.httpd.serve_forever, kwargs={"poll_interval": 0.5},
                                        name="subghz-control", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
