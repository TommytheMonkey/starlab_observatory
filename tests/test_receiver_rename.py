"""Renaming a web-added receiver's ID (starlab receiver-rename): every reference moves, history files keep theirs."""

from __future__ import annotations

from typing import Any

import pytest
from sqlalchemy import select

from aobs.db.schema import inv_events, rf_layouts, sched_jobs
from aobs.inventory.rename import rename_receiver, replace_id
from aobs.inventory.store import InventoryError, effective_readiness
from aobs.scheduling import rflayout
from test_scheduler import env, errors, rtl_job, submit  # noqa: F401


def add_r08(env: Any) -> None:
    """Like the NESDR added on 2026-12-07 (ID OBS-R08, serial OBS-R05); the test config already has an OBS-R05,
    so the new ID here is OBS-R15."""
    env.s.inventory.create(rid="OBS-R08", name="OBS-R08", driver="rtlsdr", serial="OBS-R15", identity="serial",
                           usb_path="3-1.4", usb_vid="0bda", usb_pid="2838", manufacturer="Nooelec",
                           model="NESDR SMArt v5", config={}, capabilities=None, actor="owner (web)")
    env.s.inventory.record_readiness("OBS-R08", True, {"test_id": "t1", "job_id": "m0"}, "test t1")
    env.present.add("OBS-R15")
    env.s.reload_receivers()


def test_replace_id_matches_whole_strings_and_keys_only():
    doc = {"OBS-R08": {"receiver_id": "OBS-R08", "name": "OBS-R08 spare", "list": ["OBS-R08", "OBS-R081"]}}
    assert replace_id(doc, "OBS-R08", "OBS-R05") == {
        "OBS-R05": {"receiver_id": "OBS-R05", "name": "OBS-R08 spare", "list": ["OBS-R05", "OBS-R081"]}}


def test_rename_moves_the_receiver_its_bookings_events_and_layout_lane(env):
    add_r08(env)
    rf = rflayout.RfLayout(env.s)
    rf.load()
    rf.set_lane("OBS-R08", {"managed": True, "chain": []}, "owner (web)", "added")
    job = rtl_job(rx="OBS-R08")
    job["receiver"]["serial"] = "OBS-R15"
    r = submit(env, job)
    assert r["results"][0]["ok"], errors(r)
    jid = r["results"][0]["job_id"]

    dry = rename_receiver(env.s.engine, "OBS-R08", "OBS-R15", "test", apply=False)
    assert dry["rows"]["sched_jobs.receiver_id"] == 1 and dry["json"]["sched_jobs.spec"] == 1
    assert dry["rf_layout"]["changes"] and not dry["applied"]
    assert env.s.inventory.get("OBS-R08") is not None                      # a dry run writes nothing

    rename_receiver(env.s.engine, "OBS-R08", "OBS-R15", "test", apply=True)
    assert env.s.inventory.get("OBS-R08") is None
    row = env.s.inventory.get("OBS-R15")
    assert row["name"] == "OBS-R15" and row["serial"] == "OBS-R15" and row["config"]["former_ids"] == ["OBS-R08"]
    assert effective_readiness(row) == ("verified", False)                 # same hardware: still verified
    with env.s.engine.connect() as conn:
        j = conn.execute(select(sched_jobs).where(sched_jobs.c.job_id == jid)).mappings().first()
        assert j["receiver_id"] == "OBS-R15" and j["spec"]["resolved"]["receiver_id"] == "OBS-R15"
        assert "OBS-R08" in j["spec"]["resolved"]["paths"]["raw"]            # file names keep the name they had
        actions = [e.action for e in conn.execute(select(inv_events).where(inv_events.c.receiver_id == "OBS-R15"))]
        assert actions[0] == "created" and actions[-1] == "renamed"
        layouts = conn.execute(select(rf_layouts).order_by(rf_layouts.c.version)).mappings().all()
    assert "OBS-R15" in layouts[-1]["layout"]["receivers"] and "OBS-R08" not in layouts[-1]["layout"]["receivers"]
    assert "OBS-R08" in layouts[-2]["layout"]["receivers"]                 # history is kept as it was


def test_rename_refuses_taken_ids_toml_receivers_and_bad_ids(env):
    add_r08(env)
    with pytest.raises(InventoryError, match="already a receiver OBS-R02"):
        rename_receiver(env.s.engine, "OBS-R08", "OBS-R02", "test", apply=True)
    with pytest.raises(InventoryError, match="observatory.toml"):
        rename_receiver(env.s.engine, "OBS-R02", "OBS-R09", "test", apply=True)
    with pytest.raises(InventoryError, match="receiver ID"):
        rename_receiver(env.s.engine, "OBS-R08", "bad id!", "test", apply=True)


def test_records_already_under_the_new_id_need_merge(env):
    add_r08(env)
    with env.s.engine.begin() as conn:
        from aobs.db.schema import rf_test_presets
        from aobs.timeutil import utc_now
        conn.execute(rf_test_presets.insert().values(preset_id="p1", name="old", receiver_id="OBS-R15", params={},
                                                     created_at=utc_now()))
    dry = rename_receiver(env.s.engine, "OBS-R08", "OBS-R15", "test", apply=False)
    assert dry["merged_with_existing"] == {"rf_test_presets.receiver_id": 1}
    with pytest.raises(InventoryError, match="--merge"):
        rename_receiver(env.s.engine, "OBS-R08", "OBS-R15", "test", apply=True)
    assert rename_receiver(env.s.engine, "OBS-R08", "OBS-R15", "test", apply=True, merge=True)["applied"]


def test_rf_chain_and_receiver_rename_commands(env, monkeypatch, capsys):
    """The two commands Tommy runs with Starlab stopped (2026-12-08), end to end through the CLI."""
    from aobs import cli
    from aobs.scheduling.rflayout import RfLayout
    add_r08(env)
    rf = RfLayout(env.s)
    lay = rf.load()["layout"]
    lay["components"]["MLA-30-LOOP"] = {"id": "MLA-30-LOOP", "name": "MLA-30-LOOP", "kind": "antenna",
                                        "status": "working", "power": "external", "min_mhz": 0.1, "max_mhz": 30}
    lay["components"]["HAMITUP-125"] = {"id": "HAMITUP-125", "name": "HAMITUP-125", "kind": "other",
                                        "status": "working", "power": "external"}
    lay["receivers"]["OBS-R08"] = {"id": "OBS-R08", "chain": []}
    rf.save(lay, rf.current["version"], "owner (web)")
    path = env.s.config.path
    monkeypatch.setattr(cli, "load_config", lambda p: env.s.config)
    monkeypatch.setattr(cli, "_broker_running", lambda: [])

    assert cli.main(["--config", str(path), "receiver-rename", "OBS-R08", "OBS-R15", "--yes"]) == 0
    assert cli.main(["--config", str(path), "rf-chain", "OBS-R15", "MLA-30-LOOP", "HAMITUP-125",
                     "--converter", "HAMITUP-125:125"]) == 0                     # dry run
    assert "dry run" in capsys.readouterr().out
    assert cli.main(["--config", str(path), "rf-chain", "OBS-R15", "MLA-30-LOOP", "HAMITUP-125",
                     "--converter", "HAMITUP-125:125", "--yes"]) == 0
    cur = RfLayout(env.s).load()["layout"]
    assert cur["receivers"]["OBS-R15"]["chain"] == ["MLA-30-LOOP", "HAMITUP-125"] and "OBS-R08" not in cur["receivers"]
    assert cur["components"]["HAMITUP-125"]["kind"] == "converter" and cur["components"]["HAMITUP-125"]["lo_mhz"] == 125
    monkeypatch.setattr(cli, "_broker_running", lambda: [4321])
    assert cli.main(["--config", str(path), "receiver-rename", "OBS-R15", "OBS-R16", "--yes"]) == 1
