"""The World Watch page (/watches/world): Starlab's summary of the ShadowBroker sidecar (spec S2), with the same
sign-in as the rest of the web page.

Starlab reads only the backend's public health endpoint over loopback (127.0.0.1:8759/api/health: version, uptime,
item counts and per-feed freshness) and checks that the map's frontend answers (127.0.0.1:8758). It never sends
the admin key and never writes anything. The full map is a link to https://<this host>:8446/, which Tailscale Serve
sends to the view-only gate (aobs.worldwatch.gate).

[world] in the Starlab config overrides: api_url (http://127.0.0.1:8759), ui_url (http://127.0.0.1:8758),
ui_port (8446), install_marker (/opt/starlab-shadowbroker/compose.yml).

GET /v1/world answers 404 until World Watch is installed, so the sidebar shows it only once it exists.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import pathlib
import urllib.error
import urllib.request
from typing import Any, Callable

from fastapi import Depends, FastAPI
from fastapi.responses import HTMLResponse, JSONResponse

LOG = logging.getLogger("aobs.worldwatch.web")
PAGE = pathlib.Path(__file__).resolve().parent / "world.html"
UI_PORT = 8446
# The World layers (S1) and the backend freshness keys that show them, with the age after which a feed is stale.
FEEDS: tuple[tuple[str, str, tuple[str, ...], int], ...] = (
    ("aircraft", "Aircraft (adsb.lol and fill-ins)", ("commercial_flights", "private_flights", "private_jets"), 600),
    ("military", "Military aircraft", ("military_flights",), 600),
    ("tracked", "Tracked aircraft", ("tracked_flights",), 600),
    ("satellites", "Satellites (CelesTrak)", ("satellites",), 3 * 3600),
    ("earthquakes", "Earthquakes (USGS)", ("earthquakes",), 1800),
    ("weather_alerts", "Weather alerts (NWS)", ("weather_alerts",), 1800),
    ("space_weather", "Space weather (NOAA SWPC)", ("space_weather",), 1800),
    ("volcanoes", "Volcanoes (Smithsonian)", ("volcanoes",), 1800),
    ("kiwisdr", "KiwiSDR receivers", ("kiwisdr",), 2 * 86400),
)
COUNTS = ("flights", "military", "satellites", "earthquakes")


def settings(config: Any) -> dict[str, Any]:
    try:
        sec = config.section("world") if config is not None else {}
    except Exception:  # noqa: BLE001 - no config (tests, early start): the defaults
        sec = {}
    return {"api_url": str(sec.get("api_url") or "http://127.0.0.1:8759").rstrip("/"),
            "ui_url": str(sec.get("ui_url") or "http://127.0.0.1:8758").rstrip("/"),
            "ui_port": int(sec.get("ui_port") or UI_PORT),
            "marker": pathlib.Path(sec.get("install_marker") or "/opt/starlab-shadowbroker/compose.yml")}


def _get(url: str, timeout: float = 5.0) -> tuple[int, bytes]:
    req = urllib.request.Request(url, headers={"User-Agent": "starlab-world-status"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:         # noqa: S310 - loopback only (settings)
            return r.status, r.read(2_000_000)
    except urllib.error.HTTPError as e:
        return e.code, b""


def _utc(ts: Any) -> dt.datetime | None:
    """The backend's freshness stamps are naive UTC ISO strings."""
    try:
        t = dt.datetime.fromisoformat(str(ts))
    except ValueError:
        return None
    return t if t.tzinfo else t.replace(tzinfo=dt.timezone.utc)


def summarize(health: dict[str, Any], now: dt.datetime | None = None) -> dict[str, Any]:
    now = now or dt.datetime.now(dt.timezone.utc)
    fresh = health.get("freshness") or {}
    feeds = []
    for key, label, stamps, stale_s in FEEDS:
        times = [t for t in (_utc(fresh.get(s)) for s in stamps) if t]
        last = max(times) if times else None
        age = (now - last).total_seconds() if last else None
        feeds.append({"key": key, "label": label, "last": last.isoformat() if last else None,
                      "age_s": round(age) if age is not None else None,
                      "state": "never" if last is None else ("stale" if age > stale_s else "ok")})
    sources = health.get("sources") or {}
    return {"version": health.get("version"), "uptime_s": health.get("uptime_seconds"),
            "last_updated": (_utc(health.get("last_updated")) or now).isoformat() if health.get("last_updated") else None,
            "counts": {k: sources.get(k) for k in COUNTS if isinstance(sources.get(k), int)},
            "feeds": feeds, "stale": [f["key"] for f in feeds if f["state"] != "ok"]}


def status(s: dict[str, Any], get: Callable[..., tuple[int, bytes]] = _get) -> dict[str, Any]:
    out: dict[str, Any] = {"installed": True, "ui_port": s["ui_port"], "view_only": True}
    try:
        code, body = get(s["api_url"] + "/api/health")
        health = json.loads(body) if code == 200 else None
        out["backend"] = {"up": health is not None, **({} if health else {"error": f"HTTP {code}"})}
    except (OSError, ValueError) as exc:
        health = None
        out["backend"] = {"up": False, "error": str(exc)[:200]}
    try:
        code, _ = get(s["ui_url"] + "/", timeout=5.0)
        out["frontend"] = {"up": code == 200, **({} if code == 200 else {"error": f"HTTP {code}"})}
    except OSError as exc:
        out["frontend"] = {"up": False, "error": str(exc)[:200]}
    if health:
        out.update(summarize(health))
    return out


def register(app: FastAPI, ui_auth: Callable[..., str], config: Callable[[], Any], page_headers: dict[str, str],
             get: Callable[..., tuple[int, bytes]] = _get) -> None:

    @app.get("/watches/world", response_class=HTMLResponse)
    @app.get("/watches/world/{tab}", response_class=HTMLResponse)
    def world_page(tab: str = "") -> HTMLResponse:
        return HTMLResponse(PAGE.read_text(), headers=page_headers)

    @app.get("/v1/world")
    def world_status(who: str = Depends(ui_auth)) -> JSONResponse:
        s = settings(config())
        if not s["marker"].exists():
            return JSONResponse({"error": "World Watch is not installed (deploy/shadowbroker/setup-world.sh)",
                                 "installed": False}, status_code=404)
        return JSONResponse(status(s, get), headers={"Cache-Control": "no-store"})
