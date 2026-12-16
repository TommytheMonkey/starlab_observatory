"""Bias-tee injectors in a signal path (2026-12-16): an LNA powered over the coax by an external injector (OBS-R10's and
RX-01's GPIO Labs USB bias tee) is not the receiver's job. OBS-R10 warned "cannot supply bias-tee power, but
Uputronics 137.5 preamp (RX-02) needs it" although the injector was in its path, drawn as an "other" part."""
from __future__ import annotations

import copy
import types
from typing import Any

from aobs.scheduling import rflayout
from aobs.scheduling.rflayout import _power_warnings, bias_tee_plan, derive, is_injector
from test_rflayout import owner_layout, rf  # noqa: F401
from test_scheduler import env  # noqa: F401


def rx(supported: bool = False, control: bool = False, fixed: bool | None = None) -> Any:
    return types.SimpleNamespace(id="RX", bias_tee_supported=supported, bias_tee_control=control, bias_tee_fixed=fixed)


def part(cid: str, kind: str, power: str = "none", **kw: Any) -> dict[str, Any]:
    c = {"id": cid, "name": kw.pop("name", cid), "kind": kind, "power": power, "status": "working", "model": "", **kw}
    if kind not in ("antenna", "rotator"):
        c.setdefault("dc_pass", "unknown")
    return c


QFH = part("QFH", "antenna")
BANDSTOP = part("FM-STOP", "filter")
PREAMP = part("UPU", "amplifier", "bias_tee", name="Uputronics 137.5 preamp (RX-02)")
# as R10's was saved in layout v87: kind "other", own supply, supply not recorded
LEGACY_INJ = part("USB-BIAS-TE", "other", "external", name="USB Bias-Tee", model="Bias Tee / USB Power Injector",
                  supply="unknown")
INJ = part("INJ", "injector", "external", name="GPIO Labs bias tee", supply="connected")


def layout(*chain: dict[str, Any]) -> dict[str, Any]:
    return {"components": {c["id"]: c for c in chain}, "receivers": {"RX": {"id": "RX", "chain": [c["id"] for c in chain]}}}


def test_legacy_other_parts_named_as_injectors_count():
    assert is_injector(LEGACY_INJ) and is_injector(INJ)
    assert is_injector(part("X", "other", name="Power injector"))
    assert not is_injector(part("X", "other", name="USB hub")) and not is_injector(part("X", "connector", name="Bias-Tee"))


def test_r10_chain_with_the_injector_does_not_warn():
    """QFH > FM bandstop > Uputronics preamp (bias tee) > USB Bias-Tee > OBS-R10 (an Airspy HF+: no bias tee)."""
    for inj in (LEGACY_INJ, INJ):
        assert _power_warnings("OBS-R10", {}, [QFH, BANDSTOP, PREAMP, inj], rx(supported=False)) == []
    # without it, the old warning is still right
    w = _power_warnings("OBS-R10", {}, [QFH, BANDSTOP, PREAMP], rx(supported=False))
    assert w == ["OBS-R10 cannot supply bias-tee power, but Uputronics 137.5 preamp (RX-02) needs it"]


def test_rx01_chain_with_an_own_supply_preamp_and_injector_does_not_warn():
    """RX-01: Copper dipole > Uputronics preamp (drawn as own supply) > USB Bias-Tee > RX-01."""
    pre = part("UPU1", "amplifier", "external", name="Uputronics 137.5 preamp (RX-01)", supply="unknown")
    inj = part("USB-BIAS-TEE", "other", "external", name="USB Bias-Tee", model="Bias Tee / USB Power injector")
    assert _power_warnings("RX-01", {}, [part("DIPOLE", "antenna"), pre, inj], rx(supported=True, control=True)) == []


def test_an_injector_fed_lna_never_switches_the_receivers_bias_tee_on():
    p = bias_tee_plan(layout(QFH, PREAMP, INJ), rx(supported=True, control=True))
    assert not p["enable"] and p["powered"] == []
    assert p["reason"] == "off: Uputronics 137.5 preamp (RX-02) is powered by a bias-tee injector, not by RX"
    # a second LNA on the receiver side of the injector still gets the receiver's DC, but not across the injector
    lna2 = part("LNA2", "amplifier", "bias_tee")
    p = bias_tee_plan(layout(QFH, PREAMP, INJ, lna2), rx(supported=True, control=True))
    assert p["enable"] and p["powered"] == ["LNA2"]


def test_injector_warnings_supply_dc_block_and_always_on_receiver():
    missing = {**INJ, "supply": "missing"}
    assert "OBS-R10: GPIO Labs bias tee needs its own power supply, which is marked not connected" in \
        _power_warnings("OBS-R10", {}, [QFH, PREAMP, missing], rx())
    block = part("DCB", "filter", dc_pass="no")
    w = _power_warnings("OBS-R10", {}, [QFH, PREAMP, block, INJ], rx())
    assert w == ["OBS-R10: DCB is marked \"Blocks DC\" and sits between GPIO Labs bias tee and Uputronics 137.5 preamp "
                 "(RX-02), so Uputronics 137.5 preamp (RX-02) gets no power from the injector"]
    w = _power_warnings("RX", {}, [QFH, PREAMP, INJ], rx(supported=True, fixed=True))
    assert any("permanently on and its DC reaches the receiver port of GPIO Labs bias tee" in x for x in w)


def test_r05_lana_on_its_own_supply_is_power_unverified():
    """OBS-R05: M2 Eggbeater > 2 m band-pass > LaNA (own USB power, supply never recorded) > NESDR."""
    lana = part("LANA", "amplifier", "external", name="NOOELEC LANA", supply="unknown")
    w = _power_warnings("OBS-R05", {}, [part("EGG", "antenna"), part("BPF", "filter"), lana], rx(supported=True))
    assert w == ["OBS-R05: power unverified: NOOELEC LANA has its own supply, but whether it is connected is not "
                 "recorded (set it in the part's \"Its power supply\")"]
    assert _power_warnings("OBS-R05", {}, [part("EGG", "antenna"), {**lana, "supply": "connected"}], rx()) == []


def test_derive_reports_an_injector_fed_amplifier_as_externally_powered():
    assert derive(layout(QFH, BANDSTOP, PREAMP, LEGACY_INJ), "RX")["amplifier_power"] == "external"
    assert derive(layout(QFH, BANDSTOP, PREAMP), "RX")["amplifier_power"] == "bias_tee"


def test_the_editor_saves_an_injector_with_its_supply(rf, env):  # noqa: F811
    lay = owner_layout(rf)
    lay["components"]["INJ"] = {"id": "INJ", "name": "GPIO Labs bias tee", "kind": "injector", "power": "external",
                                "supply": "connected"}
    lay["components"]["PRE"] = {"id": "PRE", "name": "Mast LNA", "kind": "amplifier", "power": "bias_tee"}
    lay["receivers"]["OBS-R01"]["chain"] += ["PRE", "INJ"]
    dry = rf.save(copy.deepcopy(lay), 1, "owner (web)", dry_run=True)
    assert dry["ok"], dry["errors"]
    assert not any("Mast LNA" in w for w in dry["warnings"]), dry["warnings"]
    assert "injector" in rflayout.KINDS
