"""scripts/rewire_attic_2026_12_08.py against a layout shaped like the observatory's on 2026-12-08: OBS-R09 behind
ANTSW-01 (port 1 = the 2 m M2 Eggbeater, port 2 = the discone) with a LaNA and an FM bandstop, and another receiver
with its own LaNA and FM bandstop (R07's 70 cm path)."""
from __future__ import annotations

import importlib.util
import pathlib

import pytest

from aobs.db import init_db, make_engine
from aobs.scheduling.rflayout import RfLayout
from aobs.scheduling.store import Scheduler
from aobs.settings.store import SettingsStore
from test_scheduler import Clock, sched_config

ROOT = pathlib.Path(__file__).resolve().parents[1]


def part(cid, kind, name, **kw):
    return {"id": cid, "name": name, "kind": kind, "status": "working", "power": "none", **kw}


@pytest.fixture
def site(tmp_config, tmp_path, monkeypatch):
    cfg = sched_config(tmp_config, tmp_path)
    cfg.raw["antenna_switch"].update(receiver="", base_url="http://antswitch.local")
    cfg.raw["scheduler"]["receivers"]["OBS-R05"]["antenna"] = "UNSPECIFIED"     # no toml-declared switch receiver
    engine = make_engine(cfg.database_url)
    init_db(engine)
    s = Scheduler(cfg, engine, Clock(), disk_free=lambda _: 10**12, present=lambda rx: True)
    s.inventory.create(rid="OBS-R09", name="OBS-R09", driver="rtlsdr", serial="OBS-R09", identity="serial",
                       usb_path="3-11", usb_vid="0bda", usb_pid="2838", manufacturer="RTL-SDR Blog", model="V3",
                       config={"notes": "Dongle swap test since 2026-11-15, planned 5–7 days\nUSB 3-11"},
                       capabilities=None, actor="owner (web)")
    s.reload_receivers()
    RfLayout(s).load()                                     # version 1, seeded before R09 is the switch's receiver
    st = SettingsStore(engine)
    cur = st.current("integrations")
    st.save("integrations", {**cur["data"], "antenna_switch_receiver": "OBS-R09",
                             "antenna_switch_url": "http://antswitch.local"}, cur["version"], "owner (web)", config=cfg)
    s = Scheduler(cfg, engine, Clock(), disk_free=lambda _: 10**12, present=lambda rx: True)
    rf = RfLayout(s)
    lay = rf.load()["layout"]
    c = lay["components"]
    c["ANTSW-01"] = {**c.get("ANTSW-01", part("ANTSW-01", "switch", "ANTSW-01 antenna switch")),
                     "ports": {"1": "PART-3", "2": "DISCONE"}}
    c["PART-3"] = part("PART-3", "antenna", "M2 Eggbeater 135-150", model="EB144RK2M", min_mhz=135, max_mhz=150)
    c["DISCONE"] = part("DISCONE", "antenna", "Discone Antenna", min_mhz=25, max_mhz=1300)
    c["NOOELEC-LA"] = part("NOOELEC-LA", "amplifier", "Nooelec LaNA", power="bias_tee")
    c["NOOELEC-FM-BANDST"] = part("NOOELEC-FM-BANDST", "filter", "Nooelec FM bandstop")
    c["EGG-70"] = part("EGG-70", "antenna", "M2 Eggbeater 400-470 MHz", min_mhz=400, max_mhz=470)
    c["NOOELEC-LAN"] = part("NOOELEC-LAN", "amplifier", "NOOELEC LANA WB", power="external", supply="connected")
    c["NOOELEC-FM-BANDSTO"] = part("NOOELEC-FM-BANDSTO", "filter", "NOOELEC FM Bandstop")
    lay["receivers"]["OBS-R09"] = {"id": "OBS-R09", "chain": ["ANTSW-01", "NOOELEC-LA", "NOOELEC-FM-BANDST"],
                                   "notes": "RTL-SDR Blog V3\ndongle swap test since 2026-11-15 (5-7 days planned)",
                                   "gain_profiles": [
                                       {"name": "Discone + LaNA", "antenna": "DISCONE", "gain_mode": "manual",
                                        "gain_db": 20.7, "default": True},
                                       {"name": "Eggbeater 2m", "antenna": "PART-3", "gain_mode": "manual",
                                        "gain_db": 38.6, "default": True}]}
    lay["receivers"]["OBS-R02"]["chain"] = ["EGG-70", "NOOELEC-FM-BANDSTO", "NOOELEC-LAN"]
    rf.save(lay, rf.current["version"], "owner (web)")

    spec = importlib.util.spec_from_file_location("rewire", ROOT / "scripts/rewire_attic_2026_12_08.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    monkeypatch.setattr(mod, "load_config", lambda _: cfg)
    monkeypatch.setattr(mod, "make_engine", lambda _: engine)
    from aobs import cli
    monkeypatch.setattr(cli, "_broker_running", lambda: [])
    return mod, cfg, engine


def run(mod, monkeypatch, *args):
    monkeypatch.setattr("sys.argv", ["rewire", *args])
    return mod.main()


def latest(cfg, engine):
    s = Scheduler(cfg, engine, Clock(), disk_free=lambda _: 10**12, present=lambda rx: True)
    return RfLayout(s).load()["layout"], s


def test_plan_changes_nothing_and_resolves_the_parts(site, monkeypatch, capsys):
    mod, cfg, engine = site
    before, _ = latest(cfg, engine)
    assert run(mod, monkeypatch) == 0
    out = capsys.readouterr().out
    assert "discone=DISCONE (" in out and "LaNA=NOOELEC-LA (in R09's chain now)" in out
    assert "M2 Eggbeater 2 m=PART-3" in out and "NOT DECIDED" in out and "plan only" in out
    assert "Settings='OBS-R09'" in out
    after, _ = latest(cfg, engine)
    assert after == before


def test_apply_without_the_switch(site, monkeypatch, capsys):
    mod, cfg, engine = site
    assert run(mod, monkeypatch, "--apply") == 1                         # the two answers are required
    assert run(mod, monkeypatch, "--apply", "--fm-bandstop", "no", "--lana-supply", "connected") == 0
    out = capsys.readouterr().out
    assert "saved layout version" in out and "inventory OBS-R09 notes updated" in out
    lay, s = latest(cfg, engine)
    r = lay["receivers"]
    assert r["OBS-R09"]["chain"] == ["DISCONE", "NOOELEC-LA"]
    gp = r["OBS-R09"]["gain_profiles"]
    assert [(g["name"], g.get("antenna"), g["gain_db"], g.get("default")) for g in gp] == [
        ("Discone + LaNA", None, 20.7, True)]
    assert "validates" in out and "does NOT" not in out
    assert r["OBS-R02"]["chain"] == ["EGG-70", "NOOELEC-FM-BANDSTO", "NOOELEC-LAN"]       # the other path untouched
    c = lay["components"]
    assert all(v is None for v in c["ANTSW-01"]["ports"].values()) and "parts bin" in c["ANTSW-01"]["notes"]
    assert not any(x in rr["chain"] for rr in r.values() for x in ("ANTSW-01", "PART-3", "NOOELEC-FM-BANDST"))
    assert "OBS-R11" in c["PART-3"]["notes"]
    assert c["NOOELEC-LA"]["power"] == "external" and c["NOOELEC-LA"]["supply"] == "connected"
    assert r["OBS-R09"]["notes"].startswith("Permanent rtl_433 receiver") and "swap" not in r["OBS-R09"]["notes"]
    assert "RTL-SDR Blog V3" in r["OBS-R09"]["notes"]
    inv = s.inventory.get("OBS-R09")["config"]["notes"]
    assert "swap" not in inv and "USB 3-11" in inv
    integ = SettingsStore(engine).current("integrations")["data"]
    assert integ["antenna_switch_receiver"] is None and integ["antenna_switch_url"] is None
    from aobs.scheduling.rflayout import switch_receiver
    assert switch_receiver(s) == ""


def test_apply_with_the_fm_bandstop(site, monkeypatch):
    mod, cfg, engine = site
    assert run(mod, monkeypatch, "--apply", "--fm-bandstop", "yes", "--lana-supply", "unknown",
               "--keep-switch-url") == 0
    lay, _ = latest(cfg, engine)
    assert lay["receivers"]["OBS-R09"]["chain"] == ["DISCONE", "NOOELEC-LA", "NOOELEC-FM-BANDST"]
    assert SettingsStore(engine).current("integrations")["data"]["antenna_switch_url"] == "http://antswitch.local"


def test_refuses_another_receivers_part_and_a_running_broker(site, monkeypatch, capsys):
    mod, cfg, engine = site
    assert run(mod, monkeypatch, "--apply", "--fm-bandstop", "no", "--lana-supply", "connected",
               "--lana", "NOOELEC-LAN") == 1
    assert "NOOELEC-LAN is in the chain of OBS-R02" in capsys.readouterr().out
    from aobs import cli
    monkeypatch.setattr(cli, "_broker_running", lambda: [4321])
    assert run(mod, monkeypatch, "--apply", "--fm-bandstop", "no", "--lana-supply", "connected") == 1
    lay, _ = latest(cfg, engine)
    assert lay["receivers"]["OBS-R09"]["chain"][0] == "ANTSW-01"                           # nothing changed
