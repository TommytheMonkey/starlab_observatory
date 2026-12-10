"""The Aircraft Tracker (aobs.adsb: readsb on OBS-R09 and the discone) through Starlab's web UI: the Watches › Aircraft
Tracker page and its API, with the same sign-in as the rest of Starlab (ui_auth: the session cookie plus X-AOBS-RF on
writes). The watch's own endpoint (127.0.0.1:8762) takes the broker token, added here; only the paths below are
forwarded.

  GET  /watches/aircraft, /watches/aircraft/<tab>      the page
  GET  /v1/adsb                                        status (404 until installed: the sidebar shows it only then)
  GET  /v1/adsb/{scope,report}                         aircraft heard now; messages/s, aircraft and range over time
  GET  /v1/adsb/basemap                                the outline map (built once on disk; nothing fetched live)
  POST /v1/adsb/want                                   the open page's heartbeat: borrow R09 and track (on demand)
  POST /v1/adsb/done                                   give R09 back to the RF log now

The sidebar's probe is a GET of /v1/adsb, which never borrows anything: only the page, open, says "want".
[adsb] url in the Starlab config overrides where the watch listens (default http://127.0.0.1:8762).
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

LOG = logging.getLogger("aobs.adsb.web")
DEFAULT_URL = "http://127.0.0.1:8762"
PAGE = pathlib.Path(__file__).resolve().parent / "aircraft.html"
UNIT = pathlib.Path("/etc/systemd/system/starlab-adsb.service")
DOWN = ("The Aircraft Tracker is not answering at {url}. It may be stopped (systemctl status starlab-adsb) or "
        "restarting.")
GET_PATHS = re.compile(r"(scope|report|basemap)")
POST_PATHS = re.compile(r"(want|done)")


def settings(config: Any) -> dict[str, Any]:
    try:
        sec = config.section("adsb") if config is not None else {}
    except Exception:  # noqa: BLE001 - no config (tests, early start): the defaults
        sec = {}
    return {"url": str(sec.get("url") or DEFAULT_URL).rstrip("/"), "unit": pathlib.Path(sec.get("unit") or UNIT)}


def register(app: FastAPI, ui_auth: Callable[..., str], api_token: str, config: Callable[[], Any],
             page_headers: dict[str, str], opener: Callable[..., Any] = urllib.request.urlopen) -> None:

    def forward(method: str, path: str, query: str = "", timeout: float = 20.0) -> Response:
        base = settings(config())["url"]
        req = urllib.request.Request(f"{base}/v1/adsb{'/' + path if path else ''}{'?' + query if query else ''}",
                                     method=method, data=b"{}" if method == "POST" else None,
                                     headers={"Authorization": f"Bearer {api_token}",
                                              **({"Content-Type": "application/json"} if method == "POST" else {})})
        try:
            with opener(req, timeout=timeout) as r:
                status, data = r.status, r.read()
        except urllib.error.HTTPError as e:
            status, data = e.code, e.read()
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            LOG.info("Aircraft Tracker unreachable at %s: %s", base, exc)
            return JSONResponse({"error": DOWN.format(url=base), "watch_down": True}, status_code=503)
        return Response(content=data, status_code=status, media_type="application/json",
                        headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})

    @app.get("/watches/aircraft", response_class=HTMLResponse)
    @app.get("/watches/aircraft/{tab}", response_class=HTMLResponse)
    def aircraft_page(tab: str = "") -> HTMLResponse:        # read per request, like the other pages
        return HTMLResponse(PAGE.read_text(), headers=page_headers)

    @app.get("/v1/adsb")
    def adsb_status(who: str = Depends(ui_auth)) -> Response:
        if not settings(config())["unit"].exists():
            return JSONResponse({"error": "The Aircraft Tracker is not installed (deploy/adsb/setup-adsb.sh)",
                                 "installed": False}, status_code=404)
        return forward("GET", "", timeout=10.0)

    @app.get("/v1/adsb/{path:path}")
    def adsb_get(path: str, request: Request, who: str = Depends(ui_auth)) -> Response:
        if not GET_PATHS.fullmatch(path):
            return JSONResponse({"error": "not found"}, status_code=404)
        return forward("GET", urllib.parse.quote(path, safe="/"), request.url.query, timeout=10.0)

    @app.post("/v1/adsb/{path:path}")
    def adsb_post(path: str, who: str = Depends(ui_auth)) -> Response:
        if not POST_PATHS.fullmatch(path):
            return JSONResponse({"error": "not found"}, status_code=404)
        if path == "done":
            LOG.info("Aircraft Tracker: %s gave R09 back from the page", who)
        return forward("POST", path, timeout=10.0)
