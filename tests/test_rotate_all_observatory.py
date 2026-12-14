"""deploy/rotate-all-observatory.sh must restart and check every watch that reads the broker token at startup.

A watch missing from its lists keeps the old token after a rotation: its broker calls and Starlab's page for it then
fail with 401 until someone restarts it by hand (2m Sats, Sonde Watch, ADS-B and Sub-GHz were missing until
2026-12-14).
"""
from __future__ import annotations

import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parents[1]
SCRIPT = (ROOT / "deploy/rotate-all-observatory.sh").read_text()
# restarted and checked by deploy/rotate-broker-token.sh itself
ROTATED_BY_ROTATE_SCRIPT = {"starlab-pirate-watch"}


def _array(name: str) -> list[str]:
    m = re.search(rf"^{name}=\((.*?)\)", SCRIPT, re.S | re.M)
    assert m, f"{name}=(...) not found"
    return [a or b for a, b in re.findall(r'"([^"]+)"|(\S+)', m.group(1))]


def _token_units() -> dict[str, str]:
    """unit name -> aobs package, for every unit whose package reads broker_token_file"""
    out = {}
    for unit in sorted((ROOT / "deploy/systemd").glob("starlab-*.service")):
        m = re.search(r"^ExecStart=\S+ -m aobs\.(\w+) ", unit.read_text(), re.M)
        if not m:
            continue
        config = ROOT / "src/aobs" / m.group(1) / "config.py"
        if config.exists() and "broker_token_file" in config.read_text():
            out[unit.stem] = m.group(1)
    return out


def test_finds_the_token_units():
    units = _token_units()
    for unit in ("starlab-rf-log", "starlab-sats2m", "starlab-sonde", "starlab-adsb", "starlab-subghz",
                 "starlab-pirate-watch"):
        assert unit in units


def test_every_token_unit_is_restarted():
    missing = set(_token_units()) - set(_array("RESTART")) - ROTATED_BY_ROTATE_SCRIPT
    assert not missing, f"not restarted by rotate-all-observatory.sh: {sorted(missing)}"


def test_every_token_unit_is_checked():
    endpoints = " ".join(_array("ENDPOINTS"))
    for unit, pkg in _token_units().items():
        assert f"/v1/{pkg}" in endpoints, f"{unit}: no /v1/{pkg} endpoint check"


def test_names_match_endpoints():
    assert len(_array("NAMES")) == len(_array("ENDPOINTS"))


def test_guard_is_20_minutes():
    assert "GUARD_MIN=${GUARD_MIN:-20}" in SCRIPT


def test_rotation_never_upgrades():
    assert 'NO_UPGRADE=1 "$ROTATE"' in SCRIPT
    rotate = (ROOT / "deploy/rotate-broker-token.sh").read_text()
    assert '[ -z "${NO_UPGRADE:-}" ] && [ "$installed" != "$head" ]' in rotate
