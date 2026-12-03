"""The Bluetooth watch page (/watches/bluetooth): Starlab's own summary of BlueWatch, with the same sign-in as the
rest of the web page.

Starlab never talks to BlueWatch's web UI from here. It reads BlueWatch's database read-only and its metrics
(aobs.bluetoothwatch.summary), and the adapter from sysfs (aobs.bluetoothwatch.adapter). The full BlueWatch UI is a
link to https://<this host>:8445/, which Tailscale Serve sends to Starlab's login gate (aobs.bluetoothwatch.gate).

[bluetooth] in the Starlab config overrides: db (default /var/lib/bluewatch/bluewatch.db), metrics_url
(http://127.0.0.1:9199/metrics), ui_port (8445), adapter (hci0).

GET /v1/bluetooth answers 404 until BlueWatch is installed, so the sidebar shows the watch only once it exists.
"""

from __future__ import annotations

import logging
import pathlib
from typing import Any, Callable

from fastapi import Depends, FastAPI
from fastapi.responses import HTMLResponse, JSONResponse

from ..bluetoothwatch import adapter, summary

LOG = logging.getLogger("aobs.bluetoothwatch.web")
PAGE = pathlib.Path(__file__).resolve().parent / "bluetooth.html"
UI_PORT = 8445


def settings(config: Any) -> dict[str, Any]:
    try:
        sec = config.section("bluetooth") if config is not None else {}
    except Exception:  # noqa: BLE001 - no config (tests, early start): the defaults
        sec = {}
    return {"db": pathlib.Path(sec.get("db") or summary.DEFAULT_DB),
            "metrics_url": str(sec.get("metrics_url") or summary.DEFAULT_METRICS),
            "ui_port": int(sec.get("ui_port") or UI_PORT), "adapter": str(sec.get("adapter") or "hci0")}


def register(app: FastAPI, ui_auth: Callable[..., str], config: Callable[[], Any], page_headers: dict[str, str],
             adapters: Callable[..., list[dict[str, Any]]] = adapter.adapters,
             health: Callable[..., dict[str, Any]] = summary.read_health) -> None:

    @app.get("/watches/bluetooth", response_class=HTMLResponse)
    @app.get("/watches/bluetooth/{tab}", response_class=HTMLResponse)
    def bluetooth_page(tab: str = "") -> HTMLResponse:          # read per request, like the other watch pages
        return HTMLResponse(PAGE.read_text(), headers=page_headers)

    @app.get("/v1/bluetooth")
    def bluetooth_status(who: str = Depends(ui_auth)) -> JSONResponse:
        s = settings(config())
        if not summary.installed(s["db"]):
            return JSONResponse({"error": "BlueWatch is not installed (deploy/bluewatch/setup-bluewatch.sh)",
                                 "installed": False}, status_code=404)
        try:
            data: dict[str, Any] = {"summary": summary.read_summary(s["db"]), "readable": True}
        except summary.Unavailable as exc:
            LOG.info("bluetooth summary unavailable: %s", exc)
            data = {"summary": None, "readable": False,
                    "error": f"{exc}. Starlab's account needs the bluewatch group (deploy/bluewatch/setup-bluewatch.sh)."}
        data.update(installed=True, health=health(s["metrics_url"]),
                    adapters=adapters(scanner=s["adapter"]), ui_port=s["ui_port"])
        return JSONResponse(data, headers={"Cache-Control": "no-store"})
