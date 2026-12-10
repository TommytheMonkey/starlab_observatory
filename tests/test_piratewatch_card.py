"""Pirate watch on / off on its receiver's card (2026-12-10): the card is picked from the watch's own status (its
piratewatch.toml receiver), never named in the page; the R09 handover and its toggles are gone."""

from __future__ import annotations

import json
import pathlib
import re
import shutil
import subprocess

import pytest

from test_piratewatch_proxy import _call, _serve, ui_auth

ROOT = pathlib.Path(__file__).resolve().parents[1]
CARD = ROOT / "src" / "aobs" / "web" / "piratewatch-card.js"
RF_UI = ROOT / "src" / "aobs" / "scheduling" / "rf_ui.html"

# Loads the real widget with fake elements and fetch; prints what each slot shows and what was posted.
HARNESS = r"""
const fs = require("fs");
const [file, status, toggleTo] = process.argv.slice(1);
const posts = [];
global.window = {};
global.document = {hidden: false};
global.setInterval = () => 1;
global.fetch = async (path, opt) => {
  if (opt.method === "POST") posts.push([path, opt.body ? JSON.parse(opt.body) : null]);
  const st = JSON.parse(status);
  return {ok: !st.error, status: st.error ? 503 : 200, json: async () => st};
};
eval(fs.readFileSync(file, "utf8"));
const slot = (serial) => ({dataset: {pwSlot: serial}, hidden: true, innerHTML: "", isConnected: true,
  listener: null, addEventListener(t, f) { this.listener = f; }});
const slots = ["OBS-R02", "OBS-R09", "OBS-R05"].map(slot);
(async () => {
  slots.forEach((el) => window.StarlabPirateCard.mount(el));
  await new Promise((r) => setTimeout(r, 20));
  if (toggleTo) {
    const el = slots.find((e) => !e.hidden);
    await el.listener({target: {matches: (q) => q === "[data-pw-toggle]", checked: toggleTo === "on"}});
    await new Promise((r) => setTimeout(r, 20));
  }
  console.log(JSON.stringify({slots: slots.map((e) => ({serial: e.dataset.pwSlot, hidden: e.hidden,
    checked: /data-pw-toggle checked/.test(e.innerHTML), html: e.innerHTML})), posts}));
})();
"""


def run_card(status: dict, toggle: str = "") -> dict:
    if not shutil.which("node"):
        pytest.skip("node not installed")
    out = subprocess.run(["node", "-e", HARNESS, str(CARD), json.dumps(status), toggle],
                         capture_output=True, text=True, timeout=30, check=True)
    return json.loads(out.stdout)


SWEEPING = {"receiver": "OBS-R02", "state": "sweeping", "detail": "", "released": False}


def test_only_the_watch_receivers_card_shows_the_toggle() -> None:
    d = run_card(SWEEPING)
    shown = [s for s in d["slots"] if not s["hidden"]]
    assert [s["serial"] for s in shown] == ["OBS-R02"] and shown[0]["checked"]
    assert all(s["html"] == "" for s in d["slots"] if s["hidden"])          # nothing on R09's (or R05's) card
    moved = run_card({**SWEEPING, "receiver": "OBS-R05"})                     # follows piratewatch.toml, not the page
    assert [s["serial"] for s in moved["slots"] if not s["hidden"]] == ["OBS-R05"]


def test_no_card_shows_it_while_the_watch_is_down() -> None:
    d = run_card({"error": "The pirate watch is not answering", "watch_down": True})
    assert all(s["hidden"] for s in d["slots"])


def test_off_releases_until_turned_back_on_and_on_resumes() -> None:
    assert run_card(SWEEPING, "off")["posts"] == [["/v1/piratewatch/release", {"minutes": 0}]]
    released = {**SWEEPING, "state": "released", "released": True}
    d = run_card(released, "on")
    assert d["posts"] == [["/v1/piratewatch/resume", {}]]
    assert not [s for s in d["slots"] if not s["hidden"]][0]["checked"]      # shows off while released


def test_receiver_cards_carry_a_slot_and_nothing_names_the_pirate_receiver() -> None:
    rf = RF_UI.read_text()
    assert '<script src="/ui/piratewatch-card.js"></script>' in rf
    assert '<div data-pw-slot="${esc(r.serial || r.id)}" hidden></div>' in rf
    assert 'StarlabPirateCard.mount(el)' in rf
    assert "pirate watch on OBS-R" not in rf and "Satcom pirate watch on ${st ? st.receiver" in rf
    js = CARD.read_text()
    assert not re.search(r"OBS-R\d", js) and "rflog" not in js              # no receiver, no RF log handover
    assert '"X-AOBS-RF": "1"' in js and js.count("setInterval") == 1 and "confirm(" not in js


def test_the_pirate_watch_page_keeps_its_own_controls_without_the_r09_panel() -> None:
    pw = (ROOT / "src/aobs/web/piratewatch.html").read_text()
    assert '"/v1/piratewatch/release"' in pw and '"/v1/piratewatch/resume"' in pw
    assert "r09" not in pw.lower() and "rflog" not in pw


def test_bluetooth_page_has_no_pirate_watch_toggle() -> None:
    bt = (ROOT / "src/aobs/web/bluetooth.html").read_text()
    assert "piratewatch" not in bt.lower() and "pirate watch" not in bt.lower()


def test_the_card_script_is_served_with_the_sign_in_free_assets() -> None:
    from fastapi import FastAPI
    from aobs.web import piratewatch_proxy
    app = FastAPI()
    piratewatch_proxy.register(app, ui_auth, "broker-token", lambda: "http://127.0.0.1:9", {})
    port, server = _serve(app)
    try:
        code, body, hdrs = _call(port)("/ui/piratewatch-card.js")
        assert code == 200 and b"StarlabPirateCard" in body and hdrs["content-type"].startswith("text/javascript")
        code, d, _ = _call(port)("/v1/piratewatch")
        assert code == 401                                                     # the status still needs the sign-in
    finally:
        server.should_exit = True
