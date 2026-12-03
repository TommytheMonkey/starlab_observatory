"""/v1/bluetooth and /watches/bluetooth: Starlab's Bluetooth watch page (BlueWatch's database, read-only)."""
from __future__ import annotations

import json
import re
import sqlite3

from fastapi import FastAPI

from aobs.web import bluetoothwatch_api as bw


class Cfg:
    def __init__(self, sec):
        self.sec = sec

    def section(self, name):
        return dict(self.sec) if name == "bluetooth" else {}


def endpoint(app, path):
    return next(r.endpoint for r in app.routes if getattr(r, "path", None) == path)


def make(tmp_path, sec=None):
    app = FastAPI()
    bw.register(app, lambda: "owner", lambda: Cfg(sec or {"db": str(tmp_path / "bluewatch.db")}), {"X-T": "1"},
                adapters=lambda scanner: [{"id": "hci0", "state": "on", "scanner": scanner}],
                health=lambda url: {"up": True, "url": url})
    return app


def test_not_installed_is_404_so_the_sidebar_hides_it(tmp_path):
    r = endpoint(make(tmp_path, {"db": str(tmp_path / "nothing" / "bluewatch.db")}), "/v1/bluetooth")(who="owner")
    assert r.status_code == 404 and json.loads(r.body)["installed"] is False


def test_status_with_a_database(tmp_path):
    con = sqlite3.connect(tmp_path / "bluewatch.db")
    con.execute("CREATE TABLE devices (mac TEXT PRIMARY KEY, vendor TEXT, friendly_name TEXT, device_type TEXT, ignored INTEGER,"
                " first_seen TIMESTAMP, last_seen TIMESTAMP, watched INTEGER DEFAULT 0)")
    con.commit()
    con.close()
    r = endpoint(make(tmp_path, {"db": str(tmp_path / "bluewatch.db"), "metrics_url": "http://127.0.0.1:1/m",
                                 "adapter": "hci1", "ui_port": 9445}), "/v1/bluetooth")(who="owner")
    d = json.loads(r.body)
    assert r.status_code == 200 and d["readable"] and d["summary"]["known"] == 0
    assert d["health"] == {"up": True, "url": "http://127.0.0.1:1/m"} and d["adapters"][0]["scanner"] == "hci1"
    assert d["ui_port"] == 9445 and r.headers["cache-control"] == "no-store"


def test_unreadable_database_says_what_to_do(tmp_path):
    (tmp_path / "bluewatch.db").write_bytes(b"x" * 4096)
    d = json.loads(endpoint(make(tmp_path), "/v1/bluetooth")(who="owner").body)
    assert d["readable"] is False and "bluewatch group" in d["error"]


def test_page_is_served_and_escapes_device_fields(tmp_path):
    r = endpoint(make(tmp_path), "/watches/bluetooth/{tab}")(tab="status")
    page = r.body.decode()
    assert r.status_code == 200 and r.headers["x-t"] == "1" and "<h1>Bluetooth Watch</h1>" in page
    # every device-supplied field goes through esc(); names are set by whoever owns the device
    script = page.split("<script>")[1]
    uses = re.findall(r"\$\{([^{}]*\b(?:w|a|x)\.(?:name|mac|type|vendor|chipset|role|state|id)[^{}]*)\}", script)
    assert uses and all(u.startswith("esc(") for u in uses), [u for u in uses if not u.startswith("esc(")]
    assert ".innerHTML = d." not in script
    assert 'rel="noopener noreferrer"' in page


def test_defaults():
    s = bw.settings(None)
    assert str(s["db"]) == "/var/lib/bluewatch/bluewatch.db" and s["ui_port"] == 8445
    assert s["metrics_url"] == "http://127.0.0.1:9199/metrics" and s["adapter"] == "hci0"
