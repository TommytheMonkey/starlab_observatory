"""The Starlab Brain chat drawer on every Starlab page (brain spec M3b).

The chat itself lives on monkeybrain (the brain API and its chat page, behind monkeybrain's Tailscale Serve, which is
what identifies Tommy). Starlab only embeds it: /ui/brain.js adds a "Brain" button and a slide-out panel holding an
iframe of `[brain] url`, and every HTML page's CSP gets `frame-src <that origin>`. With no `[brain] url` in the
config nothing is added. Starlab's own sign-in doesn't authorize the chat and isn't sent to it.

    [brain]
    url = "https://monkeybrain.example.ts.net:8444"
"""

from __future__ import annotations

import json
import pathlib
from typing import Any, Callable
from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from fastapi.responses import Response

SCRIPT = pathlib.Path(__file__).resolve().parent / "brain_drawer.js"


def brain_url(config: Any) -> str:
    """The brain's https origin from [brain] url, or "" (no drawer)."""
    try:
        url = str(config.section("brain").get("url") or "").strip().rstrip("/")
    except Exception:  # noqa: BLE001 - no config (tests, early start): no drawer
        return ""
    parts = urlsplit(url)
    if parts.scheme != "https" or not parts.hostname or parts.path not in ("", "/") or parts.query or parts.fragment:
        return ""                                   # only a plain https origin can be framed
    return f"{parts.scheme}://{parts.netloc}"


def with_frame_src(csp: str, origin: str) -> str:
    """Let the page frame the brain's chat, and fetch from it (System › Logs reads the brain's service logs there;
    the brain API checks who is asking through its own Tailscale Serve)."""
    if not origin:
        return csp
    out = csp.rstrip("; ")
    if "frame-src" not in out:
        out += f"; frame-src {origin}"
    if "connect-src" not in out:
        out += f"; connect-src 'self' {origin}"
    return out


def register(app: FastAPI, url: Callable[[], str]) -> None:
    @app.get("/ui/brain.js")
    def brain_script() -> Response:                 # no secrets in it: just the brain's address
        js = SCRIPT.read_text().replace("__BRAIN_URL__", json.dumps(url()).replace("<", "\\u003c"))
        return Response(js, media_type="text/javascript", headers={"Cache-Control": "no-store"})

    @app.middleware("http")
    async def frame_brain(request: Request, call_next: Callable[..., Any]) -> Any:
        resp = await call_next(request)
        csp = resp.headers.get("content-security-policy")
        if csp and resp.headers.get("content-type", "").startswith("text/html"):
            origin = url()
            if origin:
                resp.headers["content-security-policy"] = with_frame_src(csp, origin)
        return resp
