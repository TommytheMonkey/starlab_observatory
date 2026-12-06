"""The RF observatory's API (aobs.rfobs.control), Starlab's proxy and page (web/rfobs_proxy.py, rfobs.html), the
sidebar entry, and its unit and setup."""
from __future__ import annotations

import pathlib
import re
import subprocess

import pytest
from fastapi import FastAPI

from aobs.rfobs import config, control, store
from aobs.web import rfobs_proxy
from test_piratewatch_proxy import _call, _serve, ui_auth
from test_rfobs import ACURITE, FAN, SCMPLUS, T0, at, feed

ROOT = pathlib.Path(__file__).resolve().parents[1]
TOKEN = "broker-token"
COOKIE = {"Cookie": "aobs_rf=good"}
WRITE = {**COOKIE, "X-AOBS-RF": "1"}


class Cfg:
    def __init__(self, sec):
        self.sec = sec

    def section(self, name):
        return dict(self.sec) if name == "rfobs" else {}


@pytest.fixture
def stack(tmp_path):
    s = config.Settings(data_dir=str(tmp_path))
    st = store.Store(s.db_path, s)
    for i in range(5):
        feed(st, ACURITE, at(i))
    feed(st, FAN, at(6))
    feed(st, SCMPLUS, at(7))
    srv = control.ControlServer(st, TOKEN, 0, clock=lambda: at(10))
    srv.start()
    unit = tmp_path / "unit.service"
    unit.write_text("x")
    sec = {"url": f"http://127.0.0.1:{srv.port}", "unit": str(unit)}
    app = FastAPI()
    rfobs_proxy.register(app, ui_auth, TOKEN, lambda: Cfg(sec), {"X-Page": "1"})
    port, server = _serve(app)
    yield _call(port), st, srv, sec, unit
    server.should_exit = True
    srv.stop()
    st.close()


def direct(srv):
    return _call(srv.port)


def test_api_needs_the_broker_token(stack):
    call, st, srv, sec, unit = stack
    assert direct(srv)("/v1/rfobs/overview")[0] == 401
    assert direct(srv)("/v1/rfobs/overview", headers={"Authorization": "Bearer nope"})[0] == 401
    code, d, _ = direct(srv)("/v1/rfobs/overview", headers={"Authorization": f"Bearer {TOKEN}"})
    assert code == 200 and d["devices"]["total"] == 3


def test_proxy_needs_the_sign_in_and_forwards(stack):
    call, *_ = stack
    assert call("/v1/rfobs/overview")[0] == 401
    for path in ("overview", "devices?category=thermo", "devices/1", "devices/1/telemetry", "packets?limit=3",
                 "spectrum?range=24h&tz=60", "analytics?range=7d", "protocols?all=1", "protocols/SCMplus",
                 "discoveries?state=all", "receivers", "climate?range=all", "climate?range=30d&receiver=OBS-R09", "environment?tz=-300"):
        code, d, h = call(f"/v1/rfobs/{path}", headers=COOKIE)
        assert code == 200, (path, d)
        assert h["cache-control"] == "no-store"
    code, d, _ = call("/v1/rfobs/devices?category=thermo", headers=COOKIE)
    assert d["total"] == 1 and d["devices"][0]["model"] == "Acurite-606TX"
    assert call("/v1/rfobs/devices?range=1y&sort=bogus", headers=COOKIE)[0] == 400


def test_proxy_forwards_only_known_paths(stack):
    call, *_ = stack
    for path in ("/v1/rfobs/../rflog", "/v1/rfobs/admin", "/v1/rfobs/devices/1/../../x", "/v1/rfobs/protocols/a/b"):
        assert call(path, headers=COOKIE)[0] == 404, path
    assert call("/v1/rfobs/receivers/x", "POST", {}, headers=WRITE)[0] == 404


def test_writes_need_the_csrf_header(stack):
    call, st, *_ = stack
    did = st.one("SELECT id FROM devices WHERE model='UniFan-24V'")["id"]
    assert call(f"/v1/rfobs/devices/{did}", "POST", {"name": "Fan"}, headers=COOKIE)[0] == 403
    code, d, _ = call(f"/v1/rfobs/devices/{did}", "POST", {"name": "Bedroom fan", "ownership": "owned"}, headers=WRITE)
    assert code == 200 and d["name"] == "Bedroom fan" and d["authorized"] is True
    assert call(f"/v1/rfobs/devices/{did}", "POST", {"ownership": "mine!"}, headers=WRITE)[0] == 400
    code, d, _ = call("/v1/rfobs/discoveries", "POST", {"ids": "all", "state": "ack"}, headers=WRITE)
    assert code == 200 and d["changed"] > 0
    assert call("/v1/rfobs/discoveries", "POST", {"ids": ["1"], "state": "ack"}, headers=WRITE)[0] == 400
    code, d, _ = call("/v1/rfobs/purge", "POST", {"what": "others"}, headers=WRITE)
    assert code == 200 and d["deleted_packets"] == 6                          # the fan's packet is yours now
    assert call("/v1/rfobs/purge", "POST", {"what": "everything"}, headers=WRITE)[0] == 400
    code, d, _ = call(f"/v1/rfobs/devices/{did}/forget", "POST", {}, headers=WRITE)
    assert code == 200 and d["deleted"]["devices"] == 1
    assert call(f"/v1/rfobs/devices/{did}", headers=COOKIE)[0] == 404


def test_export_download(stack):
    call, st, *_ = stack
    did = st.one("SELECT id FROM devices WHERE model='Acurite-606TX'")["id"]
    st.update_device(did, ownership="owned")
    code, body, h = call(f"/v1/rfobs/export?format=csv&device={did}", headers=COOKIE)
    assert code == 200 and h["content-type"].startswith("text/csv")
    assert re.fullmatch(r'attachment; filename="rf-observations-\d{8}-\d{4}\.csv"', h["content-disposition"])
    assert body.decode().splitlines()[0].startswith("id,at,device_key")


def test_probe_hides_the_sidebar_until_installed(stack):
    call, st, srv, sec, unit = stack
    code, d, _ = call("/v1/rfobs", headers=COOKIE)
    assert code == 200 and d == {"installed": True, "receivers": 0, "down": []}
    st.receiver_update("OBS-R09", connected=0)
    assert call("/v1/rfobs", headers=COOKIE)[1]["down"] == ["OBS-R09"]
    unit.unlink()
    code, d, _ = call("/v1/rfobs", headers=COOKIE)
    assert code == 404 and d["installed"] is False


def test_observatory_down_is_a_clear_503(stack):
    call, st, srv, sec, unit = stack
    srv.stop()
    code, d, _ = call("/v1/rfobs/overview", headers=COOKIE)
    assert code == 503 and d["watch_down"] is True and "starlab-rf-observatory" in d["error"]


def test_page_routes(stack):
    call, *_ = stack
    for path in ("/watches/rf", "/watches/rf/overview", "/watches/rf/spectrum", "/watches/rf/device/12"):
        code, body, h = call(path)
        assert code == 200 and h["x-page"] == "1" and b"RF Devices" in body, path


def test_page_draws_safely_and_says_what_is_measured():
    page = (ROOT / "src/aobs/web/rfobs.html").read_text()
    for tab in ("overview", "devices", "live", "spectrum", "telemetry", "protocols", "discoveries", "receivers"):
        assert f'["{tab}", ' in page, tab
    assert "Decoded packet activity, not a spectrum measurement." in page and "Measured noise floor" in page
    assert "is not a measure of distance" in page and "A level is not a distance" in page
    assert "Long-term record" in page and "/v1/rfobs/climate" in page and "Health, link by link" in page
    assert "A running process is not a healthy receiver" in page
    assert "/v1/rfobs/environment" in page and "Environmental sensors" in page and "History is kept only for sensors marked yours" in page
    assert '"X-AOBS-RF": "1"' in page and "<iframe" not in page
    assert "eval(" not in page and "new Function" not in page and "alert(" not in page and "confirm(" not in page
    # text that comes from radio decodes or the user never goes into the page unescaped
    raw = re.findall(r"\$\{\w+\.(?:name|model|detail|title|notes|description|last_error|key|native_id|label|reference)\}", page)
    assert raw == []
    assert 'rel="noopener noreferrer"' in page and "/^https:\\/\\//.test(p.reference" in page


def test_sidebar_and_registration():
    shell = (ROOT / "src/aobs/web/shell.js").read_text()
    bt, rf = shell.index('key: "watches/bluetooth"'), shell.index('key: "watches/rf"')
    assert bt < rf < shell.index('key: "watches/stratolink"')
    assert 'probe: "/v1/rfobs"' in shell and "badges.has_ro = !!ro" in shell
    api = (ROOT / "src/aobs/coordination/api.py").read_text()
    assert "rfobs_proxy.register(app, ui_auth, api_token" in api


def test_unit_reads_only():
    unit = (ROOT / "deploy/systemd/starlab-rf-observatory.service").read_text()
    assert "-m aobs.rfobs run" in unit and "User=tommy" in unit and "PrivateDevices=true" in unit
    assert "IPAddressDeny=any" in unit and "IPAddressAllow=localhost" in unit
    assert "ReadWritePaths=/data/archive/rf-log" in unit and "ProtectSystem=strict" in unit
    assert "DeviceAllow" not in unit and "plugdev" not in unit


def test_setup_script():
    sh = ROOT / "deploy/rflog/setup-rfobs.sh"
    assert subprocess.run(["bash", "-n", str(sh)]).returncode == 0
    text = sh.read_text()
    for forbidden in ("systemctl restart starlab.service", "rflog owner", "tailscale", "broker.env"):
        assert forbidden not in text, forbidden
    assert "--ref feature/rf-observatory" in text and "starlab-rf-observatory.service" in text
    # the download is written by the same user that created the temp file (fs.protected_regular, 2026-12-06)
    assert 'runuser -u tommy -- curl -fsS -m 10 "http://127.0.0.1:8755/api/rf-log' in text
    conf = (ROOT / "deploy/rflog/rfobs.toml").read_text()
    import tomllib
    s = config.Settings(**tomllib.loads(conf)["rfobs"]).validate()
    assert [b["name"] for b in s.bands] == ["315 MHz", "345 MHz", "390 MHz", "433 MHz", "868 MHz", "915 MHz"]


def test_rflog_status_reports_its_sample_rate():
    src = (ROOT / "src/aobs/rflog/daemon.py").read_text()
    assert '"sample_rate": self.s.sample_rate' in src


def test_check_script_only_reads():
    sh = ROOT / "deploy/rflog/check-rfobs.sh"
    assert subprocess.run(["bash", "-n", str(sh)]).returncode == 0
    text = sh.read_text()
    for forbidden in ("sudo ", "systemctl restart", "systemctl stop", "DELETE", "POST", "print(tok", "print(starlab_tok"):
        assert forbidden not in text, forbidden
    assert "mode=ro" in text and "feed_clients" in text and "/v1/jobs" in text



def test_units_default_to_imperial_and_only_a_click_saves_them():
    page = (ROOT / "src/aobs/web/rfobs.html").read_text()
    assert 'const UNITS_KEY = "starlab.rf.units";' in page
    assert 'units: store.get(UNITS_KEY) === "metric" ? "metric" : "imperial"' in page
    assert 'store.get("starlab.units")' not in page             # the old key was written on every load: not a choice
    assert "setUnits(b.dataset.units, true)" in page and page.rstrip().count("setUnits(S.units);") == 1
