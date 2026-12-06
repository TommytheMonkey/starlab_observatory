"""/v1/world and /watches/world (spec S2): World Watch's public health over loopback, the page, the sidebar entry,
and the gate's unit and setup."""
from __future__ import annotations

import datetime as dt
import json
import pathlib
import re
import subprocess

from fastapi import FastAPI

from aobs.web import worldwatch_api as ww

ROOT = pathlib.Path(__file__).resolve().parents[1]
NOW = dt.datetime(2026, 12, 6, 0, 40, tzinfo=dt.timezone.utc)


class Cfg:
    def __init__(self, sec):
        self.sec = sec

    def section(self, name):
        return dict(self.sec) if name == "world" else {}


def endpoint(app, path):
    return next(r.endpoint for r in app.routes if getattr(r, "path", None) == path)


HEALTH = {"status": "error", "version": "0.9.85", "uptime_seconds": 490, "last_updated": "2026-12-06T00:35:05.9",
          "sources": {"flights": 5, "military": 17, "satellites": 383, "earthquakes": 50, "cctv": 0},
          "freshness": {"commercial_flights": "2026-12-06T00:39:05", "private_flights": "2026-12-06T00:38:00",
                        "military_flights": "2026-12-06T00:39:05", "tracked_flights": "2026-12-06T00:20:00",
                        "satellites": "2026-12-06T00:39:00", "earthquakes": "2026-12-06T00:35:00",
                        "weather_alerts": "2026-12-06T00:35:00", "space_weather": "2026-12-06T00:35:00",
                        "volcanoes": "2026-12-06T00:35:00"}}


def fake_get(routes):
    seen = []

    def get(url, timeout=5.0):
        seen.append(url)
        r = routes.get(url)
        if isinstance(r, Exception):
            raise r
        return r if r else (404, b"")
    get.seen = seen
    return get


def make(tmp_path, get, installed=True):
    marker = tmp_path / "compose.yml"
    if installed:
        marker.write_text("x")
    app = FastAPI()
    ww.register(app, lambda: "owner", lambda: Cfg({"install_marker": str(marker)}), {"X-T": "1"}, get=get)
    return app


def test_not_installed_is_404_so_the_sidebar_hides_it(tmp_path):
    r = endpoint(make(tmp_path, fake_get({}), installed=False), "/v1/world")(who="owner")
    assert r.status_code == 404 and json.loads(r.body)["installed"] is False


def test_status_reads_only_the_public_health_and_the_map_over_loopback(tmp_path):
    get = fake_get({"http://127.0.0.1:8759/api/health": (200, json.dumps(HEALTH).encode()),
                    "http://127.0.0.1:8758/": (200, b"<html>")})
    r = endpoint(make(tmp_path, get), "/v1/world")(who="owner")
    d = json.loads(r.body)
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
    assert d["backend"] == {"up": True} and d["frontend"] == {"up": True} and d["version"] == "0.9.85"
    assert d["view_only"] is True and d["ui_port"] == 8446
    assert d["counts"] == {"flights": 5, "military": 17, "satellites": 383, "earthquakes": 50}
    assert get.seen == ["http://127.0.0.1:8759/api/health", "http://127.0.0.1:8758/"]


def test_feed_freshness():
    s = ww.summarize(HEALTH, now=NOW)
    by = {f["key"]: f for f in s["feeds"]}
    assert by["aircraft"]["state"] == "ok" and by["aircraft"]["age_s"] == 55        # newest of the aircraft stamps
    assert by["tracked"]["state"] == "stale"                                          # 20 min > 10 min
    assert by["kiwisdr"]["state"] == "never" and by["kiwisdr"]["last"] is None
    assert s["stale"] == ["tracked", "kiwisdr"]
    assert all(f["key"] != "cctv" for f in s["feeds"])                                # only the World layers


def test_backend_down_and_map_down_are_said_plainly(tmp_path):
    get = fake_get({"http://127.0.0.1:8759/api/health": ConnectionRefusedError("refused"),
                    "http://127.0.0.1:8758/": (502, b"")})
    d = json.loads(endpoint(make(tmp_path, get), "/v1/world")(who="owner").body)
    assert d["backend"]["up"] is False and "refused" in d["backend"]["error"]
    assert d["frontend"] == {"up": False, "error": "HTTP 502"} and "feeds" not in d


def test_never_sends_a_key_or_writes():
    src = (ROOT / "src/aobs/web/worldwatch_api.py").read_text()
    for forbidden in ("ADMIN_KEY", "X-Admin-Key", "X-SB-", "POST", "method=", "/api/layers", "8000"):
        assert forbidden not in src, forbidden
    assert ww.settings(None)["api_url"] == "http://127.0.0.1:8759" and ww.settings(None)["ui_url"] == "http://127.0.0.1:8758"


def test_page_and_sidebar(tmp_path):
    r = endpoint(make(tmp_path, fake_get({})), "/watches/world/{tab}")(tab="status")
    page = r.body.decode()
    assert r.headers["x-t"] == "1" and "World Watch" in page and "Open full map" in page
    assert ":${d.ui_port || 8446}/" in page and 'rel="noopener noreferrer"' in page
    assert 'StarlabShell.page({page: "world", here: "watches/world"' in page
    assert "innerHTML" in page and "esc(" in page and "<iframe" not in page
    shell = (ROOT / "src/aobs/web/shell.js").read_text()
    bt = shell.index('key: "watches/bluetooth"')
    world = shell.index('key: "watches/world"')
    assert bt < world < shell.index('key: "watches/stratolink"')                      # next to Bluetooth
    assert 'probe: "/v1/world"' in shell and "badges.has_ww = !!ww" in shell
    api = (ROOT / "src/aobs/coordination/api.py").read_text()
    assert "worldwatch_api.register(app, ui_auth" in api


def test_gate_unit_and_setup():
    unit = (ROOT / "deploy/systemd/starlab-world-gate.service").read_text()
    assert "-m aobs.worldwatch.gate --listen unix:/run/starlab-world-gate/gate.sock" in unit
    assert "--upstream http://127.0.0.1:8758" in unit and "User=starlab" in unit
    assert "IPAddressDeny=any" in unit and "IPAddressAllow=localhost" in unit and "LoadCredential" not in unit
    assert "RuntimeDirectoryMode=0700" in unit and "UMask=0077" in unit and "bluewatch" not in unit.lower()
    sh = (ROOT / "deploy/shadowbroker/setup-world-gate.sh").read_text()
    assert subprocess.run(["bash", "-n", str(ROOT / "deploy/shadowbroker/setup-world-gate.sh")]).returncode == 0
    assert 'chown root:starlab "$LOGINS.new"; chmod 640' in sh
    assert "sudo tailscale serve --bg --https=8446 unix:$SOCK" in sh
    for line in sh.splitlines():                                     # prints the Serve command, never runs it
        if "tailscale serve" in line:
            assert line.lstrip().startswith(("say ", "#")), line
    for forbidden in ("systemctl restart starlab.service", "ADMIN_KEY", "/opt/starlab-shadowbroker/.env"):
        assert forbidden not in sh, forbidden


def test_check_has_the_gate_section():
    check = (ROOT / "deploy/shadowbroker/check-world.sh").read_text()
    body = check[check.index("view-only gate (https:8446)"):]
    for needle in ("no tailnet login -> 403", "without a Starlab session -> 401", "the map loads (200)",
                   "/api/layers refused (405)", "POST /api/admin/session refused (405)", "--path-as-is",
                   "'/api//mesh/status'", "'/api/%6Desh/status'", "unset ck"):
        assert needle in body, needle
    assert not re.search(r"(echo|printf|tee).*\$ck", body)            # the test session cookie is never printed
