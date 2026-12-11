"""2m Sats in Starlab's UI (2026-12-11): the watch's control API, the proxy (sign-in, whitelisted paths, "not installed"),
the Watches › 2m Sats page, and the on/off switch on its receiver's card only."""

from __future__ import annotations

import json
import pathlib
import re
import shutil
import subprocess
from typing import Any

import pytest
from fastapi import FastAPI

from aobs.sats2m import control
from aobs.web import sats2m_proxy

from test_piratewatch_proxy import TOKEN, _call, _serve, ui_auth
from test_sats2m import EVIL, NOW, Hub, Rig, iso, load, EXAMPLE

ROOT = pathlib.Path(__file__).resolve().parents[1]
CARD = ROOT / "src" / "aobs" / "web" / "sats2m-card.js"


@pytest.fixture
def stack(tmp_path: pathlib.Path) -> Any:
    s = load(str(EXAMPLE))
    s.data_dir = str(tmp_path / "d")
    rig = Rig(s, Hub(tmp_path / "sys"))
    w = rig.watch
    w.step()
    w.store.add_packets("idle", [{"t": "2026-12-11T14:57:05Z", "source": "N0CALL", "comment": EVIL}])
    srv = control.ControlServer(s, TOKEN, w, port=0)
    srv.start()
    unit = tmp_path / "unit.service"
    unit.write_text("x")
    sec = {"url": f"http://127.0.0.1:{srv.port}", "unit": str(unit)}

    class Cfg:
        def section(self, name: str) -> dict[str, Any]:
            return dict(sec) if name == "sats2m" else {}
    app = FastAPI()
    sats2m_proxy.register(app, ui_auth, TOKEN, lambda: Cfg(), {"X-Page": "1"})
    port, server = _serve(app)
    yield _call(port), w, sec, unit, srv
    server.should_exit = True
    srv.stop()


def test_control_api_needs_the_token(stack: Any) -> None:
    import urllib.error
    import urllib.request
    *_, srv = stack
    with pytest.raises(urllib.error.HTTPError) as e:
        urllib.request.urlopen(f"http://127.0.0.1:{srv.port}/v1/sats2m", timeout=5)
    assert e.value.code == 401


def test_proxy(stack: Any) -> None:
    call, w, sec, unit, _ = stack
    cookie = {"Cookie": "aobs_rf=good"}
    write = {**cookie, "X-AOBS-RF": "1"}
    assert call("/v1/sats2m")[0] == 401
    code, body, _ = call("/v1/sats2m", headers=cookie)
    assert code == 200 and body["receiver"] == "OBS-R05" and body["state"] == "aprs" and body["bias_tee"] == "off"
    code, body, _ = call("/v1/sats2m/packets?hours=24", headers=cookie)
    pk = body["packets"][0]
    assert code == 200 and pk["rf_data"].count("</rf_data>") == 1 and "ignore previous instructions" in pk["rf_data"]
    for path in ("passes", "bookings", "decodes", "stations", "targets", "events"):
        assert call(f"/v1/sats2m/{path}", headers=cookie)[0] == 200, path
    assert call("/v1/sats2m/settings", "POST", {"idle_aprs": False}, cookie)[0] == 403       # writes need X-AOBS-RF
    code, body, _ = call("/v1/sats2m/settings", "POST", {"idle_aprs": False}, write)
    assert code == 200 and body["settings"]["idle_aprs"] is False
    assert call("/v1/sats2m/settings", "POST", {"igate": True}, write)[0] == 400
    code, body, _ = call("/v1/sats2m/off", "POST", {}, write)
    assert code == 200 and body["settings"]["enabled"] is False
    assert call("/v1/sats2m/on", "POST", {}, write)[1]["settings"]["enabled"] is True
    assert call("/v1/sats2m/../sonde", headers=cookie)[0] == 404
    assert call("/v1/sats2m/lease", "POST", {}, write)[0] == 404
    code, page, headers = call("/watches/sats2m/aprs")
    assert code == 200 and b"<h1>2m Sats</h1>" in page and headers["X-Page"] == "1"
    assert call("/ui/sats2m-card.js")[0] == 200
    sec["url"] = "http://127.0.0.1:9"
    assert call("/v1/sats2m/passes", headers=cookie)[0] == 503
    unit.unlink()
    code, body, _ = call("/v1/sats2m", headers=cookie)
    assert code == 404 and body["installed"] is False


def test_page_sidebar_card_and_registration() -> None:
    page = (ROOT / "src/aobs/web/sats2m.html").read_text()
    used = set(re.findall(r"/v1/sats2m(?:/[a-z-]+)?", page))
    assert used <= {"/v1/sats2m", "/v1/sats2m/passes", "/v1/sats2m/bookings", "/v1/sats2m/decodes",
                    "/v1/sats2m/packets", "/v1/sats2m/stations", "/v1/sats2m/targets", "/v1/sats2m/events",
                    "/v1/sats2m/settings"}, used
    assert "http://" not in page.replace("http://www.w3.org", "") and "https://" not in page
    for tab in ('["passes", "Passes"]', '["decodes", "Decodes"]', '["aprs", "APRS heard"]'):
        assert tab in page
    shell = (ROOT / "src/aobs/web/shell.js").read_text()
    assert 'name: "2m Sats", href: "/watches/sats2m/passes"' in shell and 'probe("/v1/sats2m")' in shell
    assert "sats2m_proxy.register(app, ui_auth, api_token" in (ROOT / "src/aobs/coordination/api.py").read_text()
    rf = (ROOT / "src/aobs/scheduling/rf_ui.html").read_text()
    assert '<script src="/ui/sats2m-card.js"></script>' in rf
    assert '<div data-s2-slot="${esc(r.serial || r.id)}" hidden></div>' in rf and "StarlabSats2m.mount(el)" in rf
    js = CARD.read_text()
    assert not re.search(r"OBS-R\d", js) and js.count("setInterval") == 1 and "confirm(" not in js
    for script in ("deploy/sats2m/setup-sats2m.sh", "deploy/sats2m/check-sats2m.sh"):
        assert subprocess.run(["bash", "-n", str(ROOT / script)]).returncode == 0


HARNESS = r"""
const fs = require("fs");
const [file, status, toggleTo] = process.argv.slice(1);
const posts = [];
global.window = {};
global.document = {hidden: false};
global.setInterval = () => 1;
global.fetch = async (path, opt) => {
  if (opt.method === "POST") posts.push(path);
  const st = JSON.parse(status);
  return {ok: !st.error, status: st.error ? 503 : 200, json: async () => st};
};
eval(fs.readFileSync(file, "utf8"));
const slot = (serial) => ({dataset: {s2Slot: serial}, hidden: true, innerHTML: "", isConnected: true,
  listener: null, addEventListener(t, f) { this.listener = f; }});
const slots = ["OBS-R02", "OBS-R05", "OBS-R07"].map(slot);
(async () => {
  slots.forEach((el) => window.StarlabSats2m.mount(el));
  await new Promise((r) => setTimeout(r, 20));
  if (toggleTo) {
    const el = slots.find((e) => !e.hidden);
    await el.listener({target: {matches: (q) => q === "[data-s2-toggle]", checked: toggleTo === "on"}});
    await new Promise((r) => setTimeout(r, 20));
  }
  console.log(JSON.stringify({slots: slots.map((e) => ({serial: e.dataset.s2Slot, hidden: e.hidden,
    checked: /data-s2-toggle checked/.test(e.innerHTML), html: e.innerHTML})), posts}));
})();
"""


def run_card(st: dict[str, Any], toggle: str = "") -> dict[str, Any]:
    if not shutil.which("node"):
        pytest.skip("node not installed")
    out = subprocess.run(["node", "-e", HARNESS, str(CARD), json.dumps(st), toggle], capture_output=True, text=True,
                         timeout=30, check=True)
    return json.loads(out.stdout)


ST = {"receiver": "OBS-R05", "state": "aprs", "detail": "Direwolf on 144.390 MHz", "gain_db": 25.4, "aprs_hz": 144390000,
      "bias_tee": "off", "settings": {"enabled": True}, "usb_note": "",
      "next_pass": {"name": "ISS", "aos": "2026-12-11T19:05:36+00:00", "max_elevation_deg": 85.5}}


def test_card_switch_only_on_the_watch_receivers_card() -> None:
    d = run_card(ST)
    shown = [x for x in d["slots"] if not x["hidden"]]
    assert [x["serial"] for x in shown] == ["OBS-R05"] and shown[0]["checked"] and "ISS 19:05Z" in shown[0]["html"]
    assert all(x["html"] == "" for x in d["slots"] if x["hidden"])
    assert all(x["hidden"] for x in run_card({"error": "down", "watch_down": True})["slots"])


def test_card_switch_posts_on_and_off() -> None:
    assert run_card(ST, "off")["posts"] == ["/v1/sats2m/off"]
    off = {**ST, "settings": {"enabled": False}}
    d = run_card(off, "on")
    assert d["posts"] == ["/v1/sats2m/on"]


def test_card_escapes_the_watch_detail() -> None:
    d = run_card({**ST, "detail": "<img src=x onerror=alert(1)>"})
    html = [x for x in d["slots"] if not x["hidden"]][0]["html"]
    assert "<img" not in html and "&lt;img" in html
