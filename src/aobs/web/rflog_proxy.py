"""The RF log watch (aobs.rflog) through Starlab's web UI: its status, the OBS-R09 handover between the RF log and
the pirate watch, and the RF log's ANTSW-01 port. Same sign-in as the rest of Starlab (ui_auth: the session cookie
plus X-AOBS-RF on writes); the watch's own endpoint (127.0.0.1:8757) takes the broker token, added here.

  GET  /v1/rflog
  POST /v1/rflog/owner    {"owner": "rflog" | "piratewatch" | "none"}
  POST /v1/rflog/antenna  {"port": 1 | 2}
  POST /v1/rflog/gain     {"gain": "auto" | dB}

[rflog] url in the Starlab config overrides where the watch listens (default http://127.0.0.1:8757).
"""

from __future__ import annotations

import json
import logging
import pathlib
import urllib.error
import urllib.request
from typing import Any, Callable

from fastapi import Depends, FastAPI
from fastapi.responses import JSONResponse, Response

LOG = logging.getLogger("aobs.rflog.web")
DEFAULT_URL = "http://127.0.0.1:8757"
SCRIPT = pathlib.Path(__file__).resolve().parent / "rflog.js"
DOWN = ("The RF log watch is not answering at {url}. It may be stopped (systemctl status starlab-rf-log) or "
        "restarting.")


def watch_url(config: Any) -> str:
    try:
        return str(config.section("rflog").get("url") or DEFAULT_URL).rstrip("/")
    except Exception:  # noqa: BLE001 - no config (tests, early start): the default
        return DEFAULT_URL


def register(app: FastAPI, ui_auth: Callable[..., str], api_token: str, url: Callable[[], str],
             opener: Callable[..., Any] = urllib.request.urlopen) -> None:

    def forward(method: str, path: str, body: dict[str, Any] | None = None, timeout: float = 10.0) -> Response:
        base = url()
        req = urllib.request.Request(f"{base}/v1/rflog{'/' + path if path else ''}", method=method,
                                     data=json.dumps(body).encode() if body is not None else None,
                                     headers={"Authorization": f"Bearer {api_token}",
                                              **({"Content-Type": "application/json"} if body is not None else {})})
        try:
            with opener(req, timeout=timeout) as r:
                status, data = r.status, r.read()
        except urllib.error.HTTPError as e:
            status, data = e.code, e.read()
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            LOG.info("RF log watch unreachable at %s: %s", base, exc)
            return JSONResponse({"error": DOWN.format(url=base), "watch_down": True}, status_code=503)
        return Response(content=data, status_code=status, media_type="application/json",
                        headers={"Cache-Control": "no-store"})

    @app.get("/ui/rflog.js")
    def rflog_script() -> Response:              # read per request, like the pages, so UI edits need no restart
        return Response(SCRIPT.read_text(), media_type="text/javascript", headers={"Cache-Control": "no-store"})

    @app.get("/v1/rflog")
    def rflog_status(who: str = Depends(ui_auth)) -> Response:
        return forward("GET", "")

    @app.post("/v1/rflog/owner")
    def rflog_owner(body: dict[str, Any], who: str = Depends(ui_auth)) -> Response:
        owner = body.get("owner")
        if owner not in ("rflog", "piratewatch", "none"):
            return JSONResponse({"error": "owner must be rflog, piratewatch or none"}, status_code=400)
        LOG.info("OBS-R09 handover to %s by %s", owner, who)
        return forward("POST", "owner", {"owner": owner}, timeout=60.0)       # waits for both watches to confirm

    @app.post("/v1/rflog/antenna")
    def rflog_antenna(body: dict[str, Any], who: str = Depends(ui_auth)) -> Response:
        port = body.get("port")
        if isinstance(port, bool) or port not in (1, 2):
            return JSONResponse({"error": "port must be 1 or 2"}, status_code=400)
        LOG.info("RF log antenna -> ANTSW-01 port %s by %s", port, who)
        return forward("POST", "antenna", {"port": port})

    @app.post("/v1/rflog/gain")
    def rflog_gain(body: dict[str, Any], who: str = Depends(ui_auth)) -> Response:
        gain = body.get("gain")
        if not isinstance(gain, (str, int, float)) or isinstance(gain, bool):
            return JSONResponse({"error": "gain must be \"auto\" or a number of dB"}, status_code=400)
        LOG.info("RF log gain -> %s by %s", str(gain)[:16], who)
        return forward("POST", "gain", {"gain": gain})
