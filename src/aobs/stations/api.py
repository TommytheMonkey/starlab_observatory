"""Field stations over HTTP (Field Stations F1).

Signed-in (the web page or the API token):
    GET    /v1/stations                 every station with its last health
    POST   /v1/stations {"hostname", "name"}   look it up on the tailnet, add it, make an enrollment code
    POST   /v1/stations/{id}/code       a new code (the old one stops working)
    POST   /v1/stations/{id}/check      ask the station now (instead of waiting for the 30 s round)
    DELETE /v1/stations/{id}            forget it here; returns what to run on the station to remove the agent

For the station's installer (no sign-in; the enrollment code is the key, single use, 30 min):
    GET  /node/install.sh               the one command's script (no secrets in it)
    GET  /node/agent.py                 starlab-node itself
    GET  /node/enroll?code=             the node token and the brain's key, once
    POST /node/enrolled                 what the installer did (user, OS, SSH host keys)
"""

from __future__ import annotations

import pathlib
import shlex
from typing import Any, Callable

from fastapi import Depends, FastAPI, Request
from fastapi.responses import JSONResponse, Response

from .service import StationError, Stations

AGENT = pathlib.Path(__file__).resolve().parents[1] / "node" / "agent.py"
SCRIPT = pathlib.Path(__file__).resolve().parents[1] / "web" / "stations.js"
INSTALL_SH = """#!/bin/sh
# Starlab field station installer: fetches starlab-node from Starlab and runs its installer with your one-time code.
# Linux stations: run with sudo. Macs: run as yourself (no sudo). It never asks for a password.
set -eu
STARLAB=${1:?usage: install.sh <starlab url> <enrollment code>}
CODE=${2:?usage: install.sh <starlab url> <enrollment code>}
PY=$(command -v python3 || true)
if [ -z "$PY" ] || ! "$PY" -c 'import sys; sys.exit(sys.version_info < (3, 9))' 2>/dev/null; then
  echo "starlab-node needs python3 3.9 or newer. On a Mac: xcode-select --install (or Homebrew). On a Pi: sudo apt install python3" >&2
  exit 1
fi
TMP=$(mktemp)
trap 'rm -f "$TMP"' EXIT
curl -fsSL "$STARLAB/node/agent.py" -o "$TMP"
"$PY" "$TMP" install --starlab "$STARLAB" --code "$CODE"
"""


def command(base: str, code: str, kind: str) -> str:
    q = shlex.quote
    return (f"curl -fsSL {q(base + '/node/install.sh')} | " + ("sudo " if kind == "linux" else "")
            + f"sh -s -- {q(base)} {q(code)}")


def register(app: FastAPI, ui_auth: Callable[..., str], service: Callable[[], Stations]) -> None:
    def err(exc: StationError) -> JSONResponse:
        return JSONResponse({"error": str(exc)}, status_code=exc.status)

    def base_url(request: Request) -> str:
        cfg = service().config()
        if cfg.get("starlab_url"):
            return str(cfg["starlab_url"]).rstrip("/")
        host = request.headers.get("x-forwarded-host") or request.headers.get("host") or "observatory:8751"
        proto = request.headers.get("x-forwarded-proto") or request.url.scheme
        return f"{proto}://{host}"

    def with_command(res: dict[str, Any], request: Request) -> dict[str, Any]:
        st = res["station"]
        res["command"] = command(base_url(request), res.pop("code"), st["kind"])
        res["run_as"] = ("on the station, in a terminal (it asks for your sudo password there, not here)"
                         if st["kind"] == "linux" else "on the Mac, in Terminal, as yourself (no sudo)")
        return res

    @app.get("/v1/stations")
    def stations_list(who: str = Depends(ui_auth)) -> Any:
        return {"stations": service().listing()}

    @app.post("/v1/stations")
    def stations_add(body: dict[str, Any], request: Request, who: str = Depends(ui_auth)) -> Any:
        try:
            return with_command(service().add(str(body.get("hostname") or ""), str(body.get("name") or ""), who), request)
        except StationError as exc:
            return err(exc)

    @app.post("/v1/stations/{sid}/code")
    def stations_code(sid: str, request: Request, who: str = Depends(ui_auth)) -> Any:
        try:
            return with_command(service().new_code(sid, who), request)
        except StationError as exc:
            return err(exc)

    @app.post("/v1/stations/{sid}/check")
    def stations_check(sid: str, who: str = Depends(ui_auth)) -> Any:
        try:
            service().get(sid)
            res = service().round().get(sid, "not enrolled yet")
            return {"result": res, "station": service().public(service().get(sid))}
        except StationError as exc:
            return err(exc)

    @app.delete("/v1/stations/{sid}")
    def stations_remove(sid: str, who: str = Depends(ui_auth)) -> Any:
        try:
            return service().remove(sid, who)
        except StationError as exc:
            return err(exc)

    @app.get("/ui/stations.js")
    def stations_script() -> Response:                # read per request, like the pages
        return Response(SCRIPT.read_text(), media_type="text/javascript", headers={"Cache-Control": "no-store"})

    @app.get("/node/install.sh")
    def node_install() -> Response:
        return Response(INSTALL_SH, media_type="text/x-shellscript", headers={"Cache-Control": "no-store"})

    @app.get("/node/agent.py")
    def node_agent() -> Response:
        return Response(AGENT.read_text(), media_type="text/x-python", headers={"Cache-Control": "no-store"})

    @app.get("/node/enroll")
    def node_enroll(code: str = "") -> Any:
        try:
            return JSONResponse(service().enroll(code), headers={"Cache-Control": "no-store"})
        except StationError as exc:
            return err(exc)

    @app.post("/node/enrolled")
    def node_enrolled(body: dict[str, Any]) -> Any:
        try:
            return service().enrolled(body)
        except StationError as exc:
            return err(exc)
