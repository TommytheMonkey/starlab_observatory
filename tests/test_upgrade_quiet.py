"""deploy/upgrade_quiet.py: when upgrade-from-head.sh may restart Starlab.

Added 2026-12-15: the 06:09 deploy restarted Starlab right as the ISS captures ended (their processing was queued
behind the restart), and the 12-14 19:17 restart dropped Sonde Watch's R07 lease with a sonde in flight.
"""
from __future__ import annotations

import datetime as dt
import importlib.util
import json
import pathlib

ROOT = pathlib.Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("upgrade_quiet", ROOT / "deploy" / "upgrade_quiet.py")
uq = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(uq)
SCRIPT = (ROOT / "deploy" / "upgrade-from-head.sh").read_text()

NOW = dt.datetime(2026, 12, 16, 3, 0, tzinfo=dt.timezone.utc)
WINDOWS = {"enabled": True, "windows": ["10:45-13:30", "22:45-01:30"], "manual_until": None, "paused_until": None}


def job(status, start_min, end_min, updated_min=None, name="ISS"):
    t = lambda m: (NOW + dt.timedelta(minutes=m)).isoformat()  # noqa: E731
    return {"job_name": name, "receiver_id": "OBS-R05", "status": status,
            "reservation_start": t(start_min - 1), "reservation_end": t(end_min + 1),
            "record_end": t(end_min), "updated_at": t(end_min if updated_min is None else updated_min)}


def test_bookings_block_as_before():
    assert uq.job_reasons([job("scheduled", 15, 30)], NOW, 20, 2, False)
    assert uq.job_reasons([job("recording", -5, 5)], NOW, 20, 2, True)            # --force never skips these
    assert not uq.job_reasons([job("scheduled", 25, 40)], NOW, 20, 2, False)


def test_waits_for_processing_of_recent_recordings():
    why = uq.job_reasons([job("processing", -20, -10)], NOW, 20, 2, False)
    assert why and "still processing" in why[0]
    assert uq.job_reasons([job("recorded", -20, -10)], NOW, 20, 2, False)
    assert not uq.job_reasons([job("processing", -20, -10)], NOW, 20, 2, True)     # --force
    assert not uq.job_reasons([job("processing", -600, -590)], NOW, 20, 2, False)  # stuck for hours: health, not us


def test_settles_two_minutes_after_a_recording_ends():
    assert "settling" in uq.job_reasons([job("completed", -10, -1)], NOW, 20, 2, False)[0]
    assert not uq.job_reasons([job("completed", -10, -3)], NOW, 20, 2, False)
    # failed a minute ago although booked to run on: settles from when it actually ended
    assert uq.job_reasons([job("failed", -10, 10, updated_min=-1)], NOW, 20, 2, False)
    assert not uq.job_reasons([job("completed", -10, -1)], NOW, 20, 2, True)


def test_sonde_windows_count_like_bookings():
    at = lambda h, m: NOW.replace(hour=h, minute=m)  # noqa: E731
    assert "is open" in uq.sonde_reasons(WINDOWS, at(11, 0), 20)[0]
    assert "is open" in uq.sonde_reasons(WINDOWS, at(0, 30), 20)[0]                # past midnight, started yesterday
    assert "opens at 22:45" in uq.sonde_reasons(WINDOWS, at(22, 30), 20)[0]        # within the guard
    assert not uq.sonde_reasons(WINDOWS, at(22, 20), 20)
    assert not uq.sonde_reasons(WINDOWS, at(3, 0), 20)
    assert not uq.sonde_reasons(WINDOWS, at(13, 30), 20)
    assert not uq.sonde_reasons({**WINDOWS, "enabled": False}, at(11, 0), 20)
    assert not uq.sonde_reasons({**WINDOWS, "paused_until": at(12, 0).isoformat()}, at(11, 0), 20)
    assert "Scan now" in uq.sonde_reasons({**WINDOWS, "manual_until": at(4, 0).isoformat()}, at(3, 0), 20)[0]
    assert not uq.sonde_reasons({}, at(11, 0), 20)                                 # no sonde watch installed


def test_sonde_live_reads_control_json_from_its_data_dir(tmp_path):
    (tmp_path / "control.json").write_text(json.dumps(WINDOWS))
    cfg = tmp_path / "sonde.toml"
    cfg.write_text(f'[sonde]\ndata_dir = "{tmp_path}"\n')
    assert uq.sonde_live(str(cfg))["windows"] == WINDOWS["windows"]
    cfg.write_text(f'[sonde]\ndata_dir = "{tmp_path / "none"}"\n')
    assert uq.sonde_live(str(cfg)) == {}


def test_script_passes_force_settle_and_sonde_config():
    assert "--force) FORCE=1" in SCRIPT and "SETTLE_MIN=${SETTLE_MIN:-2}" in SCRIPT
    assert '"$HERE/upgrade_quiet.py" "$STATUS" "$TOKEN_FILE" "$GUARD_MIN" "$SETTLE_MIN" "$FORCE"' in SCRIPT
    assert "GUARD_MIN=${GUARD_MIN:-20}" in SCRIPT
