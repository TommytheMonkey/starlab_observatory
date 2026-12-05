"""The login gate in front of BlueWatch's UI: Starlab session required, writes need a same-origin Origin,
BlueWatch's machine and auth APIs never forwarded, Starlab's cookie never reaches BlueWatch, SSE streams."""
from __future__ import annotations

import hashlib
import hmac
import http.server
import json
import socket
import threading
import time
import urllib.error
import urllib.request

import pytest
import uvicorn

from aobs.bluetoothwatch import gate

KEY = b"k" * 32
ME = "tommy@takeoffmonkey.com"
LOGINS = (ME,)
SECRET = "g" * 48


def signer(purpose, exp):
    return hmac.new(KEY, f"{purpose}.{exp}".encode(), hashlib.sha256).hexdigest()[:40]


def cookie(until=None):
    until = until or int(time.time()) + 3600
    return f"aobs_rf={until}.{signer('session', until)}"


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


class Upstream(http.server.BaseHTTPRequestHandler):
    seen: list = []

    def log_message(self, *a):
        pass

    def _reply(self):
        n = int(self.headers.get("content-length") or 0)
        body = self.rfile.read(n) if n else b""
        Upstream.seen.append({"method": self.command, "path": self.path, "headers": dict(self.headers), "body": body})
        if self.path == "/api/live-events":
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            for i in range(3):
                data = f"data: tick {i}\n\n".encode()
                self.wfile.write(f"{len(data):x}\r\n".encode() + data + b"\r\n")
                self.wfile.flush()
                time.sleep(0.05)
            self.wfile.write(b"0\r\n\r\n")
            return
        out = json.dumps({"ok": True, "path": self.path}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(out)))
        self.send_header("Set-Cookie", "bw_pref=1")
        self.end_headers()
        self.wfile.write(out)

    do_GET = do_POST = do_DELETE = _reply


@pytest.fixture(scope="module")
def stack():
    up = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Upstream)
    threading.Thread(target=up.serve_forever, daemon=True).start()
    port = free_port()
    app = gate.build_app(signer, LOGINS, f"http://127.0.0.1:{up.server_address[1]}", gate_secret=SECRET)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    threading.Thread(target=server.run, daemon=True).start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.05)
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True
    up.shutdown()


def call(base, path, method="GET", headers=None, body=None, login=ME):
    h = dict(headers or {})
    if login is not None:
        h.setdefault("Tailscale-User-Login", login)
    req = urllib.request.Request(base + path, method=method, headers=h, data=body)
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, r.headers, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.headers, e.read()


@pytest.fixture(autouse=True)
def clear():
    Upstream.seen.clear()


def test_no_session_no_bluewatch(stack):
    assert call(stack, "/")[0] == 401
    st, _, body = call(stack, "/", headers={"Accept": "text/html"})
    assert st == 401 and b"Sign in to Starlab first" in body
    expired = int(time.time()) - 5
    assert call(stack, "/", headers={"Cookie": cookie(expired)})[0] == 401
    assert call(stack, "/", headers={"Cookie": "aobs_rf=9999999999.forged"})[0] == 401
    assert Upstream.seen == []


def test_signed_in_read_is_forwarded_without_starlabs_cookie(stack):
    st, hdrs, body = call(stack, "/api/devices?x=1", headers={"Cookie": cookie() + "; other=2",
                                                                "Authorization": "Bearer secret"})
    assert st == 200 and json.loads(body)["path"] == "/api/devices?x=1"
    sent = {k.lower(): v for k, v in Upstream.seen[-1]["headers"].items()}
    assert sent.get("cookie") == "other=2"
    assert "authorization" not in sent
    assert hdrs["Content-Security-Policy"] == "frame-ancestors 'none'" and hdrs["Set-Cookie"] == "bw_pref=1"


@pytest.mark.parametrize("path", ["/api/site/v1/summary", "/api/ears/v1/heard", "/api/auth/setup", "/api/auth/status"])
def test_machine_and_auth_apis_are_never_forwarded(stack, path):
    method = "POST" if path.endswith(("heard", "setup")) else "GET"
    st, _, _ = call(stack, path, method=method, headers={"Cookie": cookie(), "Origin": stack}, body=b"{}")
    assert st == 404 and Upstream.seen == []


def test_writes_need_a_same_origin_origin(stack):
    h = {"Cookie": cookie(), "Content-Type": "application/json"}
    assert call(stack, "/api/device/AA/watch", "POST", h, b"{}")[0] == 403
    assert call(stack, "/api/device/AA/watch", "POST", {**h, "Origin": "https://evil.example"}, b"{}")[0] == 403
    assert call(stack, "/api/device/AA/watch", "POST", {**h, "Origin": "null"}, b"{}")[0] == 403
    assert Upstream.seen == []
    st, _, _ = call(stack, "/api/device/AA/watch", "POST", {**h, "Origin": stack}, b'{"watched": true}')
    assert st == 200 and Upstream.seen[-1]["body"] == b'{"watched": true}'


def test_origin_matches_the_served_host():
    class R:
        def __init__(self, h):
            self.headers = h
    served = {"host": "127.0.0.1:8756", "x-forwarded-host": "observatory.tail1234.ts.net:8445"}
    assert gate.origin_ok(R({**served, "origin": "https://observatory.tail1234.ts.net:8445"}), None)
    assert not gate.origin_ok(R({**served, "origin": "https://observatory.tail1234.ts.net"}), None)
    assert gate.origin_ok(R({"origin": "https://h:8445"}), "https://h:8445")
    assert not gate.origin_ok(R({"origin": "https://h:8445", "host": "h:8445"}), "https://other:8445")
    # behind Serve's unix: proxy Host is not the public name: the browser's own same-origin marker counts
    assert gate.origin_ok(R({"host": "localhost", "origin": "https://observatory.tail3eac32.ts.net:8445",
                             "sec-fetch-site": "same-origin"}), None)
    assert not gate.origin_ok(R({**served, "origin": "https://observatory.tail1234.ts.net:8445",
                                 "sec-fetch-site": "cross-site"}), None)
    assert gate.origin_ok(R({"host": "localhost", "x-forwarded-host": "a, observatory.tail1234.ts.net:8445",
                             "origin": "https://observatory.tail1234.ts.net:8445"}), None)


def test_server_sent_events_stream_through(stack):
    req = urllib.request.Request(stack + "/api/live-events", headers={"Cookie": cookie(), "Tailscale-User-Login": ME})
    with urllib.request.urlopen(req, timeout=5) as r:
        assert r.headers["Content-Type"] == "text/event-stream"
        assert r.read() == b"".join(f"data: tick {i}\n\n".encode() for i in range(3))


def test_bluewatch_down_is_a_clear_503():
    port = free_port()
    app = gate.build_app(signer, LOGINS, f"http://127.0.0.1:{free_port()}")
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    threading.Thread(target=server.run, daemon=True).start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.05)
    st, _, body = call(f"http://127.0.0.1:{port}", "/", headers={"Cookie": cookie()})
    server.should_exit = True
    assert st == 503 and json.loads(body)["watch_down"] is True


def test_upstream_must_be_local_http():
    for bad in ("https://127.0.0.1:8755", "http://192.168.4.66:8755", "http://example.com"):
        with pytest.raises(ValueError):
            gate.build_app(signer, LOGINS, bad)


@pytest.mark.parametrize("listen", ["0.0.0.0:8756", "127.0.0.1:8756", "tcp:127.0.0.1:8756"])
def test_gate_refuses_tcp_where_any_local_process_could_forge_the_login(listen, tmp_path):
    f = tmp_path / "logins.toml"
    f.write_text(f'allowed_logins = ["{ME}"]')
    with pytest.raises(SystemExit):
        gate.main(["--listen", listen, "--logins", str(f)])


def test_gate_refuses_to_start_without_logins(tmp_path):
    f = tmp_path / "logins.toml"
    f.write_text("allowed_logins = []")
    with pytest.raises(SystemExit):
        gate.main(["--logins", str(f)])
    with pytest.raises(SystemExit):
        gate.main(["--logins", str(tmp_path / "missing.toml")])
    with pytest.raises(ValueError):
        gate.build_app(signer, ())
    f.write_text(f'allowed_logins = ["{ME}", " "]')
    assert gate.load_logins(str(f)) == (ME,)


@pytest.mark.parametrize("login", ["leah@takeoffmonkey.com", "rakesh02@takeoff-monkey.com", "", None,
                                   "TOMMY@takeoffmonkey.com", ME + " ", "tagged-devices"])
def test_other_tailnet_users_are_refused_even_with_a_starlab_session(stack, login):
    if login == ME + " ":        # surrounding space is trimmed: still me
        assert call(stack, "/", headers={"Cookie": cookie()}, login=login)[0] == 200
        return
    st, _, body = call(stack, "/", headers={"Cookie": cookie()}, login=login)
    assert st == 403 and b"tailnet login" in body
    st, _, _ = call(stack, "/api/device/AA/watch", "POST", {"Cookie": cookie(), "Origin": stack}, b"{}", login=login)
    assert st == 403
    assert Upstream.seen == []


def test_my_login_without_a_starlab_session_is_still_refused(stack):
    assert call(stack, "/")[0] == 401
    assert Upstream.seen == []


def test_tailscale_identity_headers_are_not_forwarded(stack):
    call(stack, "/api/devices", headers={"Cookie": cookie(), "Tailscale-User-Name": "Tommy",
                                         "Tailscale-User-Profile-Pic": "x"})
    sent = {k.lower() for k in Upstream.seen[-1]["headers"]}
    assert not any(k.startswith("tailscale-") for k in sent)


def test_session_check_uses_starlabs_signature():
    until = int(time.time()) + 60
    assert gate.session_ok(f"{until}.{signer('session', until)}", signer)
    assert not gate.session_ok(f"{until}.{signer('login', until)}", signer)   # a login-link sig isn't a session
    assert not gate.session_ok(None, signer)


def test_socket_is_private(tmp_path):
    import os
    import stat
    sock = gate.bind_private(str(tmp_path / "gate.sock"))
    try:
        mode = stat.S_IMODE(os.stat(tmp_path / "gate.sock").st_mode)
        assert mode == 0o600
    finally:
        sock.close()
    sock = gate.bind_private(str(tmp_path / "gate.sock"))      # a stale socket from the last run is replaced
    sock.close()


def test_mesh_send_through_the_gate_carries_the_transmit_key(stack):
    h = {"Cookie": cookie(), "Content-Type": "application/json", "Origin": stack, "X-Starlab-Gate": "forged" * 8}
    st, _, _ = call(stack, "/api/mesh/send", "POST", h, b'{"text": "hi"}')
    assert st == 200
    sent = {k.lower(): v for k, v in Upstream.seen[-1]["headers"].items()}
    assert sent["x-starlab-gate"] == SECRET                     # the gate's, never the client's copy


def test_refused_requests_never_carry_the_key_anywhere(stack):
    h = {"Cookie": cookie(), "Content-Type": "application/json"}
    for login, headers in (("konur@example.com", {**h, "Origin": stack}), (ME, {"Origin": stack}),
                           (ME, {**h, "Origin": "https://evil.example"})):
        st, hdrs, body = call(stack, "/api/mesh/send", "POST", headers, b"{}", login=login)
        assert st in (401, 403) and SECRET.encode() not in body and SECRET not in str(dict(hdrs))
    assert Upstream.seen == []


def test_gate_secret_from_credentials(tmp_path, monkeypatch):
    (tmp_path / gate.GATE_CREDENTIAL).write_text(SECRET + "\n")
    monkeypatch.setenv("CREDENTIALS_DIRECTORY", str(tmp_path))
    assert gate.load_gate_secret() == SECRET
    (tmp_path / "short").write_text("abc")
    assert gate.load_gate_secret(str(tmp_path / "short")) is None
    assert gate.load_gate_secret(str(tmp_path / "missing")) is None


def test_only_the_mesh_page_sends_a_referer_and_only_its_origin(stack):
    # OSM's tile usage policy needs a Referer on tile requests from the Mesh page's map (403 without one)
    _, hdrs, _ = call(stack, "/mesh", headers={"Cookie": cookie()})
    assert hdrs["Referrer-Policy"] == "strict-origin-when-cross-origin"
    assert hdrs["Content-Security-Policy"] == "frame-ancestors 'none'" and hdrs["X-Content-Type-Options"] == "nosniff"
    for path in ("/", "/mesh2", "/mesh/x", "/api/mesh/nodes", "/meshy"):
        assert call(stack, path, headers={"Cookie": cookie()})[1]["Referrer-Policy"] == "no-referrer", path
    assert call(stack, "/mesh", headers={"Accept": "text/html"})[1]["Referrer-Policy"] == "no-referrer"   # sign-in page
    st, hdrs, _ = call(stack, "/mesh?node=1", headers={"Cookie": cookie()})   # the query doesn't change the page
    assert st == 200 and hdrs["Referrer-Policy"] == "strict-origin-when-cross-origin"
