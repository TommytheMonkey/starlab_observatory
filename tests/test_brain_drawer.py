"""Starlab's side of the brain chat (M3b): the drawer script and the CSP that lets pages frame the brain's origin."""

from __future__ import annotations

import socket
import threading
import time
import types
import urllib.request
from typing import Any

import pytest

fastapi = pytest.importorskip("fastapi")
from fastapi import FastAPI  # noqa: E402
from fastapi.responses import HTMLResponse  # noqa: E402

from aobs.web import brain_drawer as bd  # noqa: E402

ORIGIN = "https://monkeybrain.example-tailnet.ts.net:8444"


def cfg(brain: dict[str, Any] | None) -> Any:
    return types.SimpleNamespace(section=lambda name: dict(brain or {}) if name == "brain" else {})


@pytest.mark.parametrize("url,want", [
    (ORIGIN, ORIGIN), (ORIGIN + "/", ORIGIN), ("", ""), (None, ""),
    ("http://monkeybrain:8770", ""),                       # not https: never framed
    (ORIGIN + "/chat", ""), (ORIGIN + "/?x=1", ""), ("javascript:alert(1)", ""),
])
def test_brain_url(url: Any, want: str) -> None:
    assert bd.brain_url(cfg({"url": url} if url is not None else None)) == want
    assert bd.brain_url(None) == ""


def test_frame_src_added_once() -> None:
    base = "default-src 'self'; frame-ancestors 'none'"
    assert bd.with_frame_src(base, ORIGIN) == f"{base}; frame-src {ORIGIN}; connect-src 'self' {ORIGIN}"
    assert bd.with_frame_src(base, "") == base
    assert bd.with_frame_src(f"{base}; frame-src x", ORIGIN).count("frame-src") == 1


def _serve(app: FastAPI) -> tuple[int, Any]:
    import uvicorn
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))
    threading.Thread(target=server.run, daemon=True).start()
    while not server.started:
        time.sleep(0.02)
    return port, server


def _get(port: int, path: str) -> tuple[Any, str]:
    with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}", timeout=5) as r:
        return r.headers, r.read().decode()


@pytest.mark.parametrize("origin", [ORIGIN, ""])
def test_pages_and_script(origin: str) -> None:
    app = FastAPI()

    @app.get("/rf", response_class=HTMLResponse)
    def page() -> HTMLResponse:
        return HTMLResponse("<p>x</p>", headers={"Content-Security-Policy": "default-src 'self'; frame-ancestors 'none'"})

    @app.get("/v1/thing")
    def api() -> dict[str, int]:
        return {"x": 1}
    bd.register(app, lambda: origin)
    port, server = _serve(app)
    try:
        h, _ = _get(port, "/rf")
        assert (f"frame-src {origin}" in h["Content-Security-Policy"]) is bool(origin)
        assert "frame-ancestors 'none'" in h["Content-Security-Policy"]          # Starlab itself still can't be framed
        h, js = _get(port, "/ui/brain.js")
        assert h["Content-Type"].startswith("text/javascript") and "__BRAIN_URL__" not in js
        assert f'const BRAIN = "{origin}";' in js
        assert "content-security-policy" not in {k.lower() for k in _get(port, "/v1/thing")[0].keys()}
    finally:
        server.should_exit = True


def test_every_page_loads_the_drawer() -> None:
    import pathlib
    src = pathlib.Path(bd.__file__).resolve().parents[1]
    for page in ("scheduling/rf_ui.html", "web/setup.html", "web/piratewatch.html", "web/sstvwatch.html",
                 "web/stratolink.html"):
        assert '<script src="/ui/brain.js" defer></script>' in (src / page).read_text(), page


def test_create_app_serves_the_script_without_config(tmp_config: Any) -> None:
    from aobs.coordination.api import create_app
    from aobs.coordination.broker import Broker
    from test_broker import FakeHw
    port, server = _serve(create_app(Broker(tmp_config, FakeHw()), "t"))
    try:
        h, js = _get(port, "/ui/brain.js")                 # no scheduler/config: an empty address, so no drawer
        assert 'const BRAIN = "";' in js and "if (!BRAIN" in js
        h, _ = _get(port, "/setup")
        assert "frame-src" not in h["Content-Security-Policy"]
    finally:
        server.should_exit = True
