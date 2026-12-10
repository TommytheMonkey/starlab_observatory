"""The RF log watch through Starlab's web UI (web/rflog_proxy.py), its unit and setup, and the page hooks."""
from __future__ import annotations

import pathlib
import re

import pytest
from fastapi import FastAPI

from aobs.rflog import config, control, daemon
from aobs.web import rflog_proxy
from test_piratewatch_proxy import _call, _serve, ui_auth
from test_rflog import make

ROOT = pathlib.Path(__file__).resolve().parents[1]
TOKEN = "broker-token"          # what test_piratewatch_proxy.ui_auth accepts as the bearer token
COOKIE = {"Cookie": "aobs_rf=good"}
WRITE = {**COOKIE, "X-AOBS-RF": "1"}


@pytest.fixture
def stack(tmp_path):
    s = config.Settings(data_dir=str(tmp_path))
    w, broker, events = make(s)
    srv = control.ControlServer(s, TOKEN, w, port=0)
    srv.start()
    url = {"value": f"http://127.0.0.1:{srv.port}"}
    app = FastAPI()
    rflog_proxy.register(app, ui_auth, TOKEN, lambda: url["value"])
    port, server = _serve(app)
    yield _call(port), s, None, url
    server.should_exit = True
    srv.stop()


def test_status_needs_the_sign_in(stack):
    call, s, pirate, url = stack
    assert call("/v1/rflog")[0] == 401
    code, d, _ = call("/v1/rflog", headers=COOKIE)
    assert code == 200 and d["owner"] == "none" and "pirate" not in d
    assert "discone" in d["coverage_note"]


def test_on_off_through_the_web_needs_x_aobs_rf(stack):
    call, s, pirate, url = stack
    assert call("/v1/rflog/owner", "POST", {"owner": "rflog"}, COOKIE)[0] == 403
    assert daemon.read_control(s)["owner"] == "none"
    code, d, _ = call("/v1/rflog/owner", "POST", {"owner": "rflog"}, WRITE)
    assert code == 200 and d["owner"] == "rflog"
    assert daemon.read_control(s)["owner"] == "rflog"
    assert call("/v1/rflog/owner", "POST", {"owner": "sdr++"}, WRITE)[0] == 400
    assert call("/v1/rflog/owner", "POST", {"owner": "piratewatch"}, WRITE)[0] == 400    # the R09 handover is gone
    assert daemon.read_control(s)["owner"] == "rflog"


def test_antenna_through_the_web(stack):
    call, s, pirate, url = stack
    code, d, _ = call("/v1/rflog/antenna", "POST", {"port": 1}, WRITE)
    assert code == 200 and d["warning"].startswith("Only the discone")
    assert call("/v1/rflog/antenna", "POST", {"port": True}, WRITE)[0] == 400
    assert daemon.read_control(s)["antenna_port"] == 1


def test_gain_through_the_web(stack):
    call, s, pirate, url = stack
    assert call("/v1/rflog/gain", "POST", {"gain": "20.7"}, COOKIE)[0] == 403
    code, d, _ = call("/v1/rflog/gain", "POST", {"gain": "20.7"}, WRITE)
    assert code == 200 and d["status"]["gain"] == "20.7"
    assert call("/v1/rflog/gain", "POST", {"gain": True}, WRITE)[0] == 400
    assert call("/v1/rflog/gain", "POST", {"gain": [1]}, WRITE)[0] == 400
    assert daemon.read_control(s)["gain"] == "20.7"


def test_watch_down_is_a_clear_503(stack):
    call, s, pirate, url = stack
    url["value"] = "http://127.0.0.1:9"
    code, d, _ = call("/v1/rflog", headers=COOKIE)
    assert code == 503 and d["watch_down"] and "starlab-rf-log" in d["error"]


def test_widget_script_is_served(stack):
    call, *_ = stack
    code, body, hdrs = call("/ui/rflog.js")
    assert code == 200 and b"StarlabRflog" in body and hdrs["content-type"].startswith("text/javascript")


# ------------------------------------------------------------ pages
def test_pages_mount_the_r09_controls_once_and_none_of_them_touches_the_pirate_watch():
    bt = (ROOT / "src/aobs/web/bluetooth.html").read_text()
    assert '<div id="rflog"></div>' in bt and bt.count("StarlabRflog.mount") == 1
    body = bt[bt.index("function render(d)"):bt.index("async function load()")]
    assert "rflog" not in body                                   # not inside the 30 s re-render
    rf = (ROOT / "src/aobs/scheduling/rf_ui.html").read_text()
    assert 'const RFLOG_RX = "OBS-R09"' in rf and "data-rflog-slot" in rf and '<script src="/ui/rflog.js">' in rf
    assert "Shared: RF log / pirate watch" not in rf
    pw = (ROOT / "src/aobs/web/piratewatch.html").read_text()
    assert "r09owner" not in pw and "StarlabRflog" not in pw and "/ui/rflog.js" not in pw
    js = (ROOT / "src/aobs/web/rflog.js").read_text()
    assert "piratewatch" not in js and "Pirate watch" not in js
    assert js.count('toggle("') == 1                              # one toggle: the RF log
    assert '"X-AOBS-RF": "1"' in js and "el.isConnected" in js and js.count("setInterval") == 1
    assert "confirm(" not in js and "alert(" not in js


# ------------------------------------------------------------ deploy
def directives(text):
    out = {}
    for line in text.splitlines():
        if "=" in line and not line.startswith("#") and not line.startswith("["):
            k, v = line.split("=", 1)
            out.setdefault(k.strip(), []).append(v.strip())
    return out


def test_unit_runs_the_installed_starlab_as_tommy():
    u = directives((ROOT / "deploy/systemd/starlab-rf-log.service").read_text())
    assert u["User"] == ["tommy"] and u["ExecStart"] == ["/opt/starlab/venv/bin/python -m aobs.rflog run"]
    assert "RFLOG_CONFIG=/home/tommy/.config/starlab/rflog.toml" in u["Environment"]
    assert u["NoNewPrivileges"] == ["true"] and u["WantedBy"] == ["multi-user.target"]


def test_bluewatch_reads_the_feed_and_still_has_no_radio():
    u = directives((ROOT / "deploy/bluewatch/systemd/bluewatch.service").read_text())
    assert "BLUEWATCH_RTL433_FEED=tcp:127.0.0.1:5051" in u["Environment"]
    assert u["DeviceAllow"] == ["/dev/starlab-meshnode rw"] and u["IPAddressAllow"] == ["localhost"]
    assert config.Settings().feed_port == 5051


def test_example_config_loads_and_is_the_us_plan(tmp_path):
    p = tmp_path / "rflog.toml"
    p.write_text((ROOT / "deploy/rflog/rflog.toml").read_text())
    s = config.load(str(p))
    assert s.frequencies == config.US_PLAN and s.antenna_port == "direct" and s.lease_port is None and s.hop_s == 15


def test_setup_turns_on_only_after_the_watch_answers_and_never_touches_the_scheduler():
    sh = (ROOT / "deploy/rflog/setup-rflog.sh").read_text()
    i_start = sh.index("systemctl restart starlab-rf-log.service")
    i_answer = sh.index('snap=$(rflog status) || die')
    i_hand = sh.index("out=$(rflog owner rflog)")
    assert i_start < i_answer < i_hand
    assert "rflog owner none" in sh and "piratewatch" not in sh  # --off / --remove; no pirate watch handover
    for forbidden in ("systemctl stop starlab-pirate-watch", "systemctl restart starlab.service",
                      "/v1/jobs", "tailscale"):
        assert forbidden not in sh, forbidden
    assert re.search(r'install -o tommy -g tommy -m 644 "\$HERE/rflog.toml" "\$CONF"', sh)
    assert '[ -f "$CONF" ]' in sh                                # never overwrites the config
