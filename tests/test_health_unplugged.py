"""Unplugged receivers are normal (not every receiver fits at once): one quiet PASS line for all of them, and a FAIL
only for one that has a recording booked on it within the next 2 hours."""

from __future__ import annotations

from test_scheduler import env, rtl_job, submit  # noqa: F401


def hardware(env) -> dict[str, dict]:
    from aobs.scheduling.health import health
    return {c["check"]: c for c in health(env.s)["checks"] if c["area"] == "hardware"}


def test_unplugged_receivers_are_one_pass_line_not_a_fail_each(env) -> None:
    env.present.clear()
    env.present.add("OBS-R01")
    chk = hardware(env)
    assert chk["OBS-R01 detected"]["status"] == "PASS"
    gone = chk["unplugged receivers"]
    assert gone["status"] == "PASS" and gone["detail"].startswith(f"{len(env.s.receivers) - 1} unplugged, nothing booked")
    assert "OBS-R02" in gone["detail"] and "OBS-R02 detected" not in chk
    assert not [c for c in chk.values() if c["status"] in ("FAIL", "WARNING") and "USB port" in c["check"]]


def test_unplugged_receiver_with_a_recording_soon_fails(env) -> None:
    assert submit(env, rtl_job(start=60, end=76))["results"][0]["job_id"]
    env.present.discard("OBS-R02")
    chk = hardware(env)
    c = chk["OBS-R02 detected"]
    assert c["status"] == "FAIL" and c["detail"].startswith("unplugged, and METEOR-M2-4 is booked on it at")
    assert "plug it in" in c["action"] and "OBS-R02" not in chk.get("unplugged receivers", {}).get("detail", "")
