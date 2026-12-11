"""The 2m Sats watch (aobs.sats2m: the 2 m amateur satellites on OBS-R05) through Starlab's web UI: the Watches › 2m Sats
page, the on/off switch on its receiver's card (/ui/sats2m-card.js) and their API, with the same sign-in as the rest of
Starlab (ui_auth: the session cookie plus X-AOBS-RF on writes). The watch's own endpoint (127.0.0.1:8766) takes the
broker token, added here; only the paths below are forwarded.

  GET  /watches/sats2m, /watches/sats2m/<tab>            the page
  GET  /v1/sats2m                                        status (404 until installed: the sidebar shows it only then)
  GET  /v1/sats2m/{passes,bookings,decodes,packets,stations,targets,events}
  POST /v1/sats2m/{settings,on,off}

[sats2m] url in the Starlab config overrides where the watch listens (default http://127.0.0.1:8766).
"""

from __future__ import annotations

import json
import logging
import pathlib
import re
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable

from fastapi import Depends, FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response

LOG = logging.getLogger("aobs.sats2m.web")
DEFAULT_URL = "http://127.0.0.1:8766"
PAGE = pathlib.Path(__file__).resolve().parent / "sats2m.html"
CARD = pathlib.Path(__file__).resolve().parent / "sats2m-card.js"
UNIT = pathlib.Path("/etc/systemd/system/starlab-sats2m.service")
DOWN = "The 2m Sats watch is not answering at {url}. It may be stopped (systemctl status starlab-sats2m) or restarting."
GET_PATHS = re.compile(r"passes|bookings|decodes|packets|stations|targets|events")
POST_PATHS = re.compile(r"settings|on|off")
PASS_HEADERS = ("Content-Type",)


def settings(config: Any) -> dict[str, Any]:
    try:
        sec = config.section("sats2m") if config is not None else {}
    except Exception:  # noqa: BLE001 - no config (tests, early start): the defaults
        sec = {}
    return {"url": str(sec.get("url") or DEFAULT_URL).rstrip("/"), "unit": pathlib.Path(sec.get("unit") or UNIT)}


def register(app: FastAPI, ui_auth: Callable[..., str], api_token: str, config: Callable[[], Any],
             page_headers: dict[str, str], opener: Callable[..., Any] = urllib.request.urlopen) -> None:

    def forward(method: str, path: str, query: str = "", body: bytes | None = None, timeout: float = 20.0) -> Response:
        base = settings(config())["url"]
        req = urllib.request.Request(f"{base}/v1/sats2m{'/' + path if path else ''}{'?' + query if query else ''}",
                                     method=method, data=body if method == "POST" else None,
                                     headers={"Authorization": f"Bearer {api_token}",
                                              **({"Content-Type": "application/json"} if method == "POST" else {})})
        try:
            with opener(req, timeout=timeout) as r:
                status, data, hdrs = r.status, r.read(), r.headers
        except urllib.error.HTTPError as e:
            status, data, hdrs = e.code, e.read(), e.headers
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            LOG.info("2m Sats unreachable at %s: %s", base, exc)
            return JSONResponse({"error": DOWN.format(url=base), "watch_down": True}, status_code=503)
        keep = {k: hdrs.get(k) for k in PASS_HEADERS if hdrs is not None and hdrs.get(k)}
        keep.setdefault("Content-Type", "application/json")
        return Response(content=data, status_code=status, media_type=keep.pop("Content-Type"),
                        headers={**keep, "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})

    @app.get("/watches/sats2m", response_class=HTMLResponse)
    @app.get("/watches/sats2m/{tab:path}", response_class=HTMLResponse)
    def sats2m_page(tab: str = "") -> HTMLResponse:          # read per request, like the other pages
        return HTMLResponse(PAGE.read_text(), headers=page_headers)

    @app.get("/ui/sats2m-card.js")
    def sats2m_card() -> Response:
        return Response(CARD.read_text(), media_type="text/javascript", headers={"Cache-Control": "no-cache"})

    @app.get("/v1/sats2m")
    def sats2m_status(who: str = Depends(ui_auth)) -> Response:
        if not settings(config())["unit"].exists():
            return JSONResponse({"error": "2m Sats is not installed (deploy/sats2m/setup-sats2m.sh)",
                                 "installed": False}, status_code=404)
        return forward("GET", "", timeout=10.0)

    @app.get("/v1/sats2m/{path:path}")
    def sats2m_get(path: str, request: Request, who: str = Depends(ui_auth)) -> Response:
        if not GET_PATHS.fullmatch(path):
            return JSONResponse({"error": "not found"}, status_code=404)
        return forward("GET", urllib.parse.quote(path, safe="/."), request.url.query, timeout=20.0)

    @app.post("/v1/sats2m/{path:path}")
    async def sats2m_post(path: str, request: Request, who: str = Depends(ui_auth)) -> Response:
        if not POST_PATHS.fullmatch(path):
            return JSONResponse({"error": "not found"}, status_code=404)
        body = await request.body()
        if len(body) > 16384:
            return JSONResponse({"error": "body too large"}, status_code=413)
        try:
            doc = json.loads(body or b"{}")
        except ValueError:
            return JSONResponse({"error": "JSON expected"}, status_code=400)
        LOG.info("2m Sats: %s %s %s", who, path, json.dumps(doc)[:200] if path == "settings" else "")
        return forward("POST", path, body=json.dumps(doc).encode(), timeout=20.0)
