"""The RF observatory (aobs.rfobs) through Starlab's web UI: the Watches › RF devices page and its API, with the same
sign-in as the rest of Starlab (ui_auth: the session cookie plus X-AOBS-RF on writes). The observatory's own
endpoint (127.0.0.1:8760) takes the broker token, added here; only the paths below are forwarded.

  GET  /watches/rf, /watches/rf/<tab>, /watches/rf/device/<id>     the page
  GET  /v1/rfobs/{overview,devices,devices/<id>,devices/<id>/telemetry,packets,export,spectrum,analytics,
                  climate,environment,protocols,protocols/<model>,discoveries,receivers}
  POST /v1/rfobs/devices/<id>, /v1/rfobs/devices/<id>/forget, /v1/rfobs/discoveries, /v1/rfobs/purge

GET /v1/rfobs answers 404 until the observatory is installed (no unit file), so the sidebar shows it only then.
[rfobs] url in the Starlab config overrides where it listens (default http://127.0.0.1:8760).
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

LOG = logging.getLogger("aobs.rfobs.web")
DEFAULT_URL = "http://127.0.0.1:8760"
PAGE = pathlib.Path(__file__).resolve().parent / "rfobs.html"
UNIT = pathlib.Path("/etc/systemd/system/starlab-rf-observatory.service")
DOWN = ("The RF observatory is not answering at {url}. It may be stopped (systemctl status starlab-rf-observatory) "
        "or restarting.")
GET_PATHS = re.compile(r"(overview|devices|devices/\d{1,12}|devices/\d{1,12}/telemetry|packets|export|spectrum|"
                       r"analytics|climate|environment|protocols|protocols/[A-Za-z0-9_.+\-]{1,80}|discoveries|receivers)")
POST_PATHS = re.compile(r"(devices/\d{1,12}|devices/\d{1,12}/forget|discoveries|purge)")


def settings(config: Any) -> dict[str, Any]:
    try:
        sec = config.section("rfobs") if config is not None else {}
    except Exception:  # noqa: BLE001 - no config (tests, early start): the defaults
        sec = {}
    return {"url": str(sec.get("url") or DEFAULT_URL).rstrip("/"),
            "unit": pathlib.Path(sec.get("unit") or UNIT)}


def register(app: FastAPI, ui_auth: Callable[..., str], api_token: str, config: Callable[[], Any],
             page_headers: dict[str, str], opener: Callable[..., Any] = urllib.request.urlopen) -> None:

    def forward(method: str, path: str, query: str = "", body: dict[str, Any] | None = None,
                timeout: float = 30.0) -> Response:
        base = settings(config())["url"]
        req = urllib.request.Request(f"{base}/v1/rfobs/{path}{'?' + query if query else ''}", method=method,
                                     data=json.dumps(body).encode() if body is not None else None,
                                     headers={"Authorization": f"Bearer {api_token}",
                                              **({"Content-Type": "application/json"} if body is not None else {})})
        try:
            with opener(req, timeout=timeout) as r:
                status, data, ctype = r.status, r.read(), r.headers.get("Content-Type", "application/json")
                disp = r.headers.get("Content-Disposition")
        except urllib.error.HTTPError as e:
            status, data, ctype, disp = e.code, e.read(), "application/json", None
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            LOG.info("RF observatory unreachable at %s: %s", base, exc)
            return JSONResponse({"error": DOWN.format(url=base), "watch_down": True}, status_code=503)
        headers = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}
        if disp and re.fullmatch(r'attachment; filename="rf-observations-[0-9-]+\.(json|csv)"', disp):
            headers["Content-Disposition"] = disp
        if ctype not in ("application/json", "text/csv"):
            ctype = "application/json"
        return Response(content=data, status_code=status, media_type=ctype, headers=headers)

    @app.get("/watches/rf", response_class=HTMLResponse)
    @app.get("/watches/rf/{tab}", response_class=HTMLResponse)
    @app.get("/watches/rf/device/{device_id}", response_class=HTMLResponse)
    def rfobs_page(tab: str = "", device_id: str = "") -> HTMLResponse:    # read per request, like the other pages
        return HTMLResponse(PAGE.read_text(), headers=page_headers)

    @app.get("/v1/rfobs")
    def rfobs_probe(who: str = Depends(ui_auth)) -> Response:
        if not settings(config())["unit"].exists():
            return JSONResponse({"error": "The RF observatory is not installed (deploy/rflog/setup-rfobs.sh)",
                                 "installed": False}, status_code=404)
        r = forward("GET", "receivers", timeout=10.0)
        if r.status_code != 200:
            return r
        d = json.loads(r.body)
        down = [x["name"] for x in d.get("receivers", []) if x.get("health") == "down"]
        return JSONResponse({"installed": True, "receivers": len(d.get("receivers", [])), "down": down},
                            headers={"Cache-Control": "no-store"})

    @app.get("/v1/rfobs/{path:path}")
    def rfobs_get(path: str, request: Request, who: str = Depends(ui_auth)) -> Response:
        if not GET_PATHS.fullmatch(path):
            return JSONResponse({"error": "not found"}, status_code=404)
        return forward("GET", urllib.parse.quote(path, safe="/"), request.url.query)

    @app.post("/v1/rfobs/{path:path}")
    def rfobs_post(path: str, body: dict[str, Any], who: str = Depends(ui_auth)) -> Response:
        if not POST_PATHS.fullmatch(path):
            return JSONResponse({"error": "not found"}, status_code=404)
        LOG.info("RF observatory %s by %s: %s", path, who, ", ".join(sorted(body))[:120])
        return forward("POST", path, body=body)
