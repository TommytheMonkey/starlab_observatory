"""The Sub-GHz watch (aobs.subghz, the YARD Stick One) through Starlab's web UI: the Watches › Sub-GHz page and its
API, with the same sign-in as the rest of Starlab (ui_auth: the session cookie plus X-AOBS-RF on writes). The watch's own
endpoint (127.0.0.1:8763) takes the broker token, added here; only the paths below are forwarded.

  GET  /watches/subghz, /watches/subghz/<tab>          the page
  GET  /v1/subghz                                      status (404 until installed: the sidebar shows it only then)
  GET  /v1/subghz/{spectrum,summary,peaks,bands,bursts,bursts/<id>,bursts/<id>/decode}
  POST /v1/subghz/mode, /v1/subghz/listen

Receive only: there is no transmit path here or in the watch. [subghz] url in the Starlab config overrides where the
watch listens (default http://127.0.0.1:8763).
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

LOG = logging.getLogger("aobs.subghz.web")
DEFAULT_URL = "http://127.0.0.1:8763"
PAGE = pathlib.Path(__file__).resolve().parent / "subghz.html"
UNIT = pathlib.Path("/etc/systemd/system/starlab-subghz.service")
DOWN = ("The Sub-GHz watch is not answering at {url}. It may be stopped (systemctl status starlab-subghz) or "
        "restarting.")
GET_PATHS = re.compile(r"(spectrum|summary|peaks|bands|bursts|bursts/\d{1,12}(/decode)?)")
POST_PATHS = re.compile(r"(mode|listen)")


def settings(config: Any) -> dict[str, Any]:
    try:
        sec = config.section("subghz") if config is not None else {}
    except Exception:  # noqa: BLE001 - no config (tests, early start): the defaults
        sec = {}
    return {"url": str(sec.get("url") or DEFAULT_URL).rstrip("/"), "unit": pathlib.Path(sec.get("unit") or UNIT)}


def register(app: FastAPI, ui_auth: Callable[..., str], api_token: str, config: Callable[[], Any],
             page_headers: dict[str, str], opener: Callable[..., Any] = urllib.request.urlopen) -> None:

    def forward(method: str, path: str, query: str = "", body: dict[str, Any] | None = None,
                timeout: float = 20.0) -> Response:
        base = settings(config())["url"]
        req = urllib.request.Request(f"{base}/v1/subghz{'/' + path if path else ''}{'?' + query if query else ''}",
                                     method=method, data=json.dumps(body).encode() if body is not None else None,
                                     headers={"Authorization": f"Bearer {api_token}",
                                              **({"Content-Type": "application/json"} if body is not None else {})})
        try:
            with opener(req, timeout=timeout) as r:
                status, data = r.status, r.read()
        except urllib.error.HTTPError as e:
            status, data = e.code, e.read()
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            LOG.info("Sub-GHz watch unreachable at %s: %s", base, exc)
            return JSONResponse({"error": DOWN.format(url=base), "watch_down": True}, status_code=503)
        return Response(content=data, status_code=status, media_type="application/json",
                        headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})

    @app.get("/watches/subghz", response_class=HTMLResponse)
    @app.get("/watches/subghz/{tab}", response_class=HTMLResponse)
    def subghz_page(tab: str = "") -> HTMLResponse:          # read per request, like the other pages
        return HTMLResponse(PAGE.read_text(), headers=page_headers)

    @app.get("/v1/subghz")
    def subghz_status(who: str = Depends(ui_auth)) -> Response:
        if not settings(config())["unit"].exists():
            return JSONResponse({"error": "The Sub-GHz watch is not installed (deploy/subghz/setup-subghz.sh)",
                                 "installed": False}, status_code=404)
        return forward("GET", "", timeout=10.0)

    @app.get("/v1/subghz/{path:path}")
    def subghz_get(path: str, request: Request, who: str = Depends(ui_auth)) -> Response:
        if not GET_PATHS.fullmatch(path):
            return JSONResponse({"error": "not found"}, status_code=404)
        return forward("GET", urllib.parse.quote(path, safe="/"), request.url.query)

    @app.post("/v1/subghz/{path:path}")
    def subghz_post(path: str, body: dict[str, Any], who: str = Depends(ui_auth)) -> Response:
        if not POST_PATHS.fullmatch(path):
            return JSONResponse({"error": "not found"}, status_code=404)
        LOG.info("Sub-GHz %s by %s: %s", path, who, json.dumps(body)[:160])
        return forward("POST", path, body=body)
