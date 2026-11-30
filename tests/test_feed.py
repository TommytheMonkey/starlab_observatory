"""The notifications only Slack used to send (decoded, upcoming, receiver, stranded, storage), now in the feed."""

from __future__ import annotations

import datetime as dt
import json

from aobs.scheduling import reassign
from aobs.scheduling.feed import FeedWatch, remove_slack_leftovers
from test_reassign import book
from test_scheduler import NOW, FakeRunnerHw, drain, env, rtl_job, run_job, submit  # noqa: F401
from test_sstv import recs, run_iss, sstv_env  # noqa: F401


def feed(env, kind):
    return [n for n in env.s.notifications(0, 500) if n["kind"] == kind]


def watch(env):
    w = FeedWatch(env.s)
    w._init_state()
    return w


def test_upcoming_passes_once_and_receivers_going_offline(env):
    w = watch(env)
    jid = submit(env, rtl_job(satdump={"enabled": False}, postprocess={"decode": False}))["results"][0]["job_id"]
    w.tick()
    assert not feed(env, "upcoming")                                    # 60 min away
    env.clock.now = NOW + dt.timedelta(minutes=50)
    w.tick()
    w.tick()
    up = feed(env, "upcoming")
    assert len(up) == 1 and up[0]["job_id"] == jid and "in 10 min" in up[0]["text"]
    env.present.discard("OBS-R02")
    w.tick()
    env.present.add("OBS-R02")
    w.tick()
    rx = [n for n in feed(env, "receiver") if n["data"]["receiver_id"] == "OBS-R02"]
    assert [n["data"]["connected"] for n in rx] == [False, True]
    assert "is unplugged" in rx[0]["text"] and "plugged in again" in rx[1]["text"]


def test_no_history_is_replayed_and_kinds_can_be_switched_off(env):
    jid = submit(env, rtl_job(satdump={"enabled": False}, postprocess={"decode": False}))["results"][0]["job_id"]
    env.clock.now = NOW + dt.timedelta(minutes=50)
    env.s.settings["notifications_disabled"] = ["upcoming"]
    w = watch(env)
    w.tick()
    assert not feed(env, "upcoming")
    assert jid in json.loads(w.state_path.read_text())["announced"]    # skipped, not saved for later


def test_stranded_recordings_are_said_once(env):
    w = watch(env)
    jid = book(env)
    w.tick()
    env.s.receivers.pop("OBS-R02")                            # disabled: no longer a receiver the scheduler uses
    w.tick()
    w.tick()
    got = feed(env, "stranded")
    assert len(got) == 1 and "OBS-R02 was removed" in got[0]["text"] and "Choose a receiver" in got[0]["text"]
    assert got[0]["data"]["job_ids"] == [jid]
    reassign.apply(env.s, [{"job_id": jid, "action": "cancel"}], "owner (web)")
    w.tick()
    assert len(feed(env, "stranded")) == 1


def test_low_storage_at_most_every_six_hours(env, monkeypatch):
    from aobs.scheduling import archive
    env.s.settings["reserve_free_gib"] = 64
    disk = {"free_bytes": 10 * 1024**3, "folders": ["/data/starlab"]}
    monkeypatch.setattr(archive, "storage_usage", lambda s: {"disks": [disk]})
    w = watch(env)
    w.tick()
    w.tick()
    got = feed(env, "storage")
    assert len(got) == 1 and got[0]["text"].startswith("Storage low: 11 GB free") and "/data/starlab" in got[0]["text"]


def test_decoded_output_goes_to_the_feed_with_its_files(env, tmp_path):
    from test_archive import fake_satdump
    env.s.settings["satdump_path"] = fake_satdump(tmp_path, good=True)
    w = watch(env)
    jid, runner = run_job(env, FakeRunnerHw(), rtl_job(satdump={"enabled": False}, postprocess={"decode": False}))
    env.clock.now = NOW + dt.timedelta(minutes=80)
    drain(runner.proc)
    runner.proc.submit(jid, "decode", {"search_offsets_hz": [0]})
    drain(runner.proc)
    w.tick()
    w.tick()
    got = feed(env, "decoded")
    assert len(got) == 1 and "2 frames" in got[0]["text"] and got[0]["job_id"] == jid
    d = got[0]["data"]
    assert d["recording_id"] == jid and d["attempt_id"] and d["decoder"] == "satdump" and d["frames"] == 2


def test_iss_sstv_images_are_listed(sstv_env, recs):
    w = watch(sstv_env)
    run_iss(sstv_env, recs["cu8"])
    w.tick()
    got = feed(sstv_env, "decoded")
    assert len(got) == 1 and "ISS" in got[0]["text"] and "2 SSTV image(s)" in got[0]["text"]
    assert got[0]["data"]["decoder"] == "sstv" and len(got[0]["data"]["images"]) == 2


def test_slack_leftovers_are_deleted(env):
    cfg = env.s.config
    (cfg.data_root / "run").mkdir(parents=True, exist_ok=True)
    cfg.secrets_dir.mkdir(parents=True, exist_ok=True)
    (cfg.data_root / "run" / "slack-state.json").write_text("{}")
    (cfg.secrets_dir / "slack.json").write_text("{}")
    assert len(remove_slack_leftovers(cfg)) == 2
    assert not (cfg.secrets_dir / "slack.json").exists() and remove_slack_leftovers(cfg) == []
