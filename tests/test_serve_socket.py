"""[broker] serve_socket: Tailscale Serve's own way in, where only [web] allowed_logins get an answer; TCP stays for
this computer's processes, where a Tailscale-User-Login header counts for nothing (web/access.py)."""
from __future__ import annotations

import http.client
import json
import os
import shutil
import socket
import stat
import tempfile
import threading
import time
from typing import Any

import pytest

from aobs.web import access
from test_rflayout import FakeRunnerHw, env, planner, rf  # noqa: F401 - fixtures

TOMMY = "tommy@takeoffmonkey.com"


class UnixHTTP(http.client.HTTPConnection):
    def __init__(self, path: str):
        super().__init__("localhost", timeout=10)
        self.path_ = path

    def connect(self) -> None:
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(10)
        self.sock.connect(self.path_)


@pytest.fixture
def both(env, rf):  # noqa: F811
    """The real app on 127.0.0.1:<port> and a Serve socket, from one uvicorn server, as cmd_broker runs it."""
    import uvicorn

    from aobs.coordination.api import create_app
    from aobs.coordination.broker import Broker
    from aobs.scheduling.runner import Runner
    from aobs.scheduling.service import SchedulerService
    from test_broker import FakeHw

    d = tempfile.mkdtemp(prefix="sl-")          # AF_UNIX paths are limited to 108 bytes; pytest's tmp_path isn't
    path = os.path.join(d, "serve.sock")
    env.cfg.raw["broker"] = {"receivers": ["OBS-R05"], "serve_socket": path}
    env.cfg.raw["web"] = {"allowed_logins": [TOMMY]}
    serve = access.serve_socket(env.cfg)
    svc = SchedulerService(env.s, planner(env, []), Runner(env.s, FakeRunnerHw()))
    svc.start = lambda: None
    app = create_app(Broker(env.cfg, FakeHw(), env.clock), "t", scheduler=svc, access=access.AccessRules(),
                     serve=serve)
    ucfg = uvicorn.Config(app, host="127.0.0.1", port=0, log_level="error")
    tcp = ucfg.bind_socket()
    port = tcp.getsockname()[1]
    server = uvicorn.Server(ucfg)
    threading.Thread(target=server.run, kwargs={"sockets": [tcp, access.bind_private(path)]}, daemon=True).start()
    while not server.started:
        time.sleep(0.02)

    def call(via: str, target: str, headers: dict[str, str] | None = None) -> tuple[int, Any]:
        conn = UnixHTTP(path) if via == "serve" else http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        conn.request("GET", target, headers=headers or {})
        r = conn.getresponse()
        raw = r.read().decode()
        conn.close()
        return r.status, (json.loads(raw) if r.getheader("content-type", "").startswith("application/json") else raw)

    yield call, path
    server.should_exit = True
    time.sleep(0.2)
    shutil.rmtree(d, ignore_errors=True)


def test_serve_socket_refuses_other_logins_and_tagged_devices(both):
    call, _ = both
    code, body = call("serve", "/v1/rf", {"Authorization": "Bearer t"})
    assert code == 403 and "no tailnet login (tagged)" in body and TOMMY in body
    code, body = call("serve", "/v1/rf", {"Authorization": "Bearer t", "Tailscale-User-Login": "konur@example.com"})
    assert code == 403 and "konur@example.com" in body


def test_serve_socket_lets_the_allowed_login_through_to_the_usual_sign_in(both):
    call, _ = both
    who = {"Tailscale-User-Login": TOMMY}
    code, body = call("serve", "/v1/rf", who)
    assert code == 401 and "not signed in" in body["detail"]          # the login alone is not a sign-in
    assert call("serve", "/v1/rf", {**who, "Authorization": "Bearer t"})[0] == 200


def test_links_built_behind_serve_use_its_public_name_and_https(both):
    call, _ = both
    code, body = call("serve", "/v1/rf/link", {"Tailscale-User-Login": TOMMY, "Authorization": "Bearer t",
                                               "Host": "localhost", "X-Forwarded-Host": "observatory.example.ts.net"})
    assert code == 200 and body["url"].startswith("https://observatory.example.ts.net/rf/login/")


def test_station_enrollment_needs_no_login(both):
    call, _ = both
    assert call("serve", "/node/install.sh")[0] == 200
    assert call("serve", "/node/enroll?code=nope")[0] == 400               # the code is the check
    assert call("serve", "/node/other")[0] == 403                          # only those paths


def test_on_tcp_the_login_header_counts_for_nothing(both):
    call, _ = both
    code, body = call("tcp", "/v1/rf", {"Tailscale-User-Login": TOMMY})
    assert code == 401                                                    # still needs the cookie or the token
    assert call("tcp", "/v1/rf", {"Authorization": "Bearer t"})[0] == 200  # this computer's own processes


def test_only_this_account_can_open_the_socket(both):
    _, path = both
    mode = os.stat(path).st_mode
    assert stat.S_ISSOCK(mode) and stat.S_IMODE(mode) == 0o600


def test_config_rules():
    class Cfg:
        def __init__(self, raw):
            self.raw = raw

        def section(self, name):
            return dict(self.raw.get(name, {}))
    assert access.serve_socket(Cfg({"broker": {}})) is None
    with pytest.raises(ValueError, match="allowed_logins is empty"):
        access.serve_socket(Cfg({"broker": {"serve_socket": "/run/starlab/serve.sock"}}))
    with pytest.raises(ValueError, match="absolute path"):
        access.ServeSocket("serve.sock", [TOMMY])
    s = access.serve_socket(Cfg({"broker": {"serve_socket": "/run/starlab/serve.sock"}, "web": {"allowed_logins": [TOMMY]}}))
    assert s.via({"server": ("/run/starlab/serve.sock", None)})
    assert not s.via({"server": ("127.0.0.1", 8751)}) and not s.via({"server": ("/run/other.sock", None)})
    assert not s.via({})


def test_web_link_offers_https_when_serve_points_at_the_socket():
    serve = {"Web": {"observatory.example.ts.net:443": {"Handlers": {"/": {"Proxy": "unix:/run/starlab/serve.sock"}}}}}
    assert access.serve_proxies_to(serve, 8751, "/run/starlab/serve.sock")
    assert not access.serve_proxies_to(serve, 8751)
    assert access.serve_proxies_to({"Web": {"x:443": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:8751"}}}}}, 8751)
