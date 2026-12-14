"""World Watch's view-only gate (spec S2): tailnet login + Starlab session, GET/HEAD only, the admin/mesh/agent/recon
and click-lookup routes refused even for GET, unclear /api paths refused, and nothing sensitive forwarded either way."""
from __future__ import annotations

import hashlib
import hmac
import http.client
import http.server
import json
import socket
import threading
import time

import pytest
import uvicorn

from aobs.worldwatch import gate

KEY = b"w" * 32
ME = "tommy@takeoffmonkey.com"


def signer(purpose, exp):
    return hmac.new(KEY, f"{purpose}.{exp}".encode(), hashlib.sha256).hexdigest()[:40]


def cookie(until=None):
    until = until or int(time.time()) + 3600
    return f"aobs_rf={until}.{signer('session', until)}"


class Upstream(http.server.BaseHTTPRequestHandler):
    seen: list = []

    def log_message(self, *a):
        pass

    def _reply(self):
        n = int(self.headers.get("content-length") or 0)
        body = self.rfile.read(n) if n else b""
        Upstream.seen.append({"method": self.command, "path": self.path, "headers": dict(self.headers), "body": body})
        out = json.dumps({"ok": True, "path": self.path}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(out)))
        self.send_header("Set-Cookie", "sb_admin=1; HttpOnly")
        self.send_header("X-Frame-Options", "DENY")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(out)

    do_GET = do_HEAD = do_POST = do_PUT = do_PATCH = do_DELETE = do_OPTIONS = _reply


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


@pytest.fixture(scope="module")
def stack():
    up = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Upstream)
    threading.Thread(target=up.serve_forever, daemon=True).start()
    port = free_port()
    app = gate.build_app(signer, (ME,), f"http://127.0.0.1:{up.server_address[1]}")
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    threading.Thread(target=server.run, daemon=True).start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.05)
    yield port, up.server_address[1]
    server.should_exit = True
    up.shutdown()


def call(stack, path, method="GET", headers=None, login=ME, signed_in=True, body=None):
    """Raw http.client, so paths like /api//mesh and /api/%6Desh go out exactly as written."""
    port = stack[0]
    h = dict(headers or {})
    if login is not None:
        h.setdefault("Tailscale-User-Login", login)
    if signed_in:
        h["Cookie"] = cookie() + ("; " + h["Cookie"] if "Cookie" in h else "")
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    conn.request(method, path, body=body, headers=h)
    r = conn.getresponse()
    data = r.read()
    conn.close()
    return r.status, {k.lower(): v for k, v in r.getheaders()}, data


@pytest.fixture(autouse=True)
def clear():
    Upstream.seen.clear()


def test_needs_an_allowed_login_and_a_starlab_session(stack):
    assert call(stack, "/", login=None)[0] == 403
    assert call(stack, "/", login="someone@else.example")[0] == 403
    st, _, body = call(stack, "/", signed_in=False, headers={"Accept": "text/html"})
    assert st == 401 and b"Sign in to Starlab first" in body
    expired = int(time.time()) - 5
    assert call(stack, "/", signed_in=False, headers={"Cookie": cookie(expired)})[0] == 401
    assert Upstream.seen == []


def test_signed_in_get_reaches_the_map(stack):
    st, hdrs, body = call(stack, "/?x=1")
    assert st == 200 and json.loads(body)["path"] == "/?x=1"
    assert hdrs["x-frame-options"] == "DENY" and hdrs["referrer-policy"] == "no-referrer"
    assert "set-cookie" not in hdrs                                     # the frontend never sets cookies through here
    assert call(stack, "/api/health")[0] == 200 and call(stack, "/_next/static/x.js", "HEAD")[0] == 200


@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE", "OPTIONS"])
def test_view_only_every_write_is_refused(stack, method):
    for path in ("/api/layers", "/api/admin/session", "/", "/api/viewport"):
        st, hdrs, body = call(stack, path, method, body=b'{"layers":{"cctv":true}}')
        assert st == 405 and json.loads(body)["view_only"] is True and hdrs["allow"] == "GET, HEAD"
    assert Upstream.seen == []


@pytest.mark.parametrize("path", [
    "/api/admin/session", "/api/settings/api-keys", "/api/settings/tor/start", "/api/debug-latest", "/api/refresh",
    "/api/mesh/status", "/api/mesh", "/api/wormhole/identity", "/api/infonet/status", "/api/oracle/x",
    "/api/ai/tools", "/api/ai/channel/ws", "/api/agent-shell/ws", "/api/voice/session/ws", "/api/analytics/x",
    "/api/osint/dns", "/api/tools/shodan/search", "/api/sigint/aprs", "/api/radio/stream", "/api/ais/feed",
    "/api/region-dossier", "/api/geocode/reverse", "/api/wikipedia", "/api/route-report", "/api/route/plan",
    "/api/sentinel2/x", "/api/sar/x", "/api/thermal", "/api/road-corridors", "/api/cctv/media",
    "/api/telegram-feed", "/api/telegram", "/api/liveuamap", "/api/prediction-markets",
    "/API/Mesh/status", "/api/mesh/",
])
def test_blocked_gets(stack, path):
    st, _, body = call(stack, path)
    assert st == 404 and b"view-only" in body
    assert Upstream.seen == []


@pytest.mark.parametrize("path", ["/api//mesh/status", "/api/%6Desh/status", "/api/x/../mesh/status", "/api/./mesh",
                                  "/api/x/..", "/api/mesh;x", "/api\\mesh"])
def test_unclear_api_paths_are_refused(stack, path):
    assert call(stack, path)[0] == 404
    assert Upstream.seen == []


def test_allowed_gets_are_not_caught_by_the_blocklist():
    for p in ("/", "/api/health", "/api/live-data/fast", "/api/layers", "/api/osm-tile/3/1/2", "/api/aviation/x",
              "/api/basemap-config", "/api/summary", "/api/aisstream-status", "/_next/static/chunks/a.js"):
        assert not gate.blocked(p) and not gate.unclear(p), p


def test_nothing_sensitive_is_forwarded(stack):
    call(stack, "/api/health", headers={"Authorization": "Bearer x", "X-Admin-Key": "k", "X-SB-Signature": "s",
                                         "X-SB-Timestamp": "1", "X-Forwarded-For": "1.2.3.4", "X-Real-IP": "1.2.3.4",
                                         "Tailscale-User-Name": "Tommy", "Forwarded": "for=1.2.3.4",
                                         "Cookie": "other=2"})
    sent = {k.lower(): v for k, v in Upstream.seen[-1]["headers"].items()}
    for k in ("authorization", "x-admin-key", "x-sb-signature", "x-sb-timestamp", "x-forwarded-for", "x-real-ip",
              "tailscale-user-login", "tailscale-user-name", "forwarded"):
        assert k not in sent, k
    assert sent["cookie"] == "other=2"                                 # Starlab's session cookie is stripped
    assert sent["host"].startswith("127.0.0.1:")


def test_frontend_down_is_a_clear_503():
    port = free_port()
    app = gate.build_app(signer, (ME,), f"http://127.0.0.1:{free_port()}")
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    threading.Thread(target=server.run, daemon=True).start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.05)
    try:
        st, _, body = call((port, None), "/")
        assert st == 503 and json.loads(body)["watch_down"] is True and b"starlab-shadowbroker" in body
    finally:
        server.should_exit = True


def test_upstream_must_be_local_http():
    for bad in ("https://127.0.0.1:8758", "http://192.0.2.1:8758", "http://example.org"):
        with pytest.raises(ValueError):
            gate.build_app(signer, (ME,), bad)
    with pytest.raises(ValueError):
        gate.build_app(signer, (), "http://127.0.0.1:8758")


@pytest.mark.parametrize("listen", ["127.0.0.1:8446", "tcp:0.0.0.0:8446", "http://127.0.0.1:8446"])
def test_gate_refuses_tcp(listen, tmp_path):
    logins = tmp_path / "l.toml"
    logins.write_text(f'allowed_logins = ["{ME}"]\n')
    with pytest.raises(SystemExit):
        gate.main(["--listen", listen, "--logins", str(logins)])


def _handshake(port: int, path: str, signed_in: bool) -> bytes:
    """A real WebSocket opening handshake, raw, so nothing in between can quietly drop the Upgrade headers."""
    h = (f"GET {path} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
         f"Sec-WebSocket-Version: 13\r\nSec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\nTailscale-User-Login: {ME}\r\n"
         + (f"Cookie: {cookie()}\r\n" if signed_in else "") + "\r\n")
    with socket.create_connection(("127.0.0.1", port), timeout=5) as s:
        s.sendall(h.encode())
        return s.recv(4096)


@pytest.mark.parametrize("path", ["/api/agent-shell/ws", "/api/voice/session/ws", "/api/ai/channel/ws", "/",
                                  "/_next/webpack-hmr"])
@pytest.mark.parametrize("signed_in", [True, False])
def test_websocket_upgrades_are_refused_signed_in_or_not(stack, path, signed_in):
    reply = _handshake(stack[0], path, signed_in)
    status = reply.split(b"\r\n", 1)[0]
    assert b" 101 " not in status and b" 403 " in status, reply[:200]
    assert Upstream.seen == []


def test_an_upgrade_header_on_a_plain_request_is_refused_before_the_sign_in(stack):
    """An upgrade uvicorn hands over as plain HTTP (h2c here; a WebSocket one if no WebSocket library is installed)
    is refused by the gate itself. A WebSocket upgrade without a handshake key uvicorn rejects first (400)."""
    for signed_in in (True, False):
        st, _, body = call(stack, "/api/health", headers={"Upgrade": "h2c", "Connection": "Upgrade, HTTP2-Settings"},
                           signed_in=signed_in)
        assert st == 403 and b"WebSockets are not available" in body
        st, _, _ = call(stack, "/", headers={"Connection": "keep-alive, Upgrade"}, signed_in=signed_in)
        assert st == 403
        assert call(stack, "/", headers={"Upgrade": "websocket", "Connection": "Upgrade"},
                    signed_in=signed_in)[0] in (400, 403)
    assert Upstream.seen == []
