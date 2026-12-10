"""The pirate watch on OBS-R02 (2026-12-10): Trivec Avant AV2055-3 > 230-297 MHz bandpass > R02, no LNA.

The shipped example config is what goes to ~/.config/starlab/piratewatch.toml, so these tests read it: R02 by serial,
no switch port, 44.5 dB, a fresh data folder, no comb mask from R05's discone, bias tee off under every lease,
scheduled recordings on R02 still win, and a wedged R02 power-cycles only its own port of the Plugable hub."""

from __future__ import annotations

import pathlib
from typing import Any

import pytest

from aobs.hardware import usbports
from aobs.piratewatch import config as pwconfig
from aobs.piratewatch.config import load
from aobs.piratewatch.daemon import Interrupted, Watch
from aobs.piratewatch.lease import LeaseKeeper
from aobs.piratewatch.store import Store
from aobs.piratewatch.transcribe import Transcriber, WhisperProcess

from test_piratewatch import FakeBroker
from test_piratewatch_hubcycle import Rig, three
from test_usbports import add_device, remove_device

ROOT = pathlib.Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / "deploy" / "piratewatch.example.toml"
UNIT = ROOT / "deploy" / "systemd" / "starlab-pirate-watch.service"

# uhubctl -l 3-8.4 on the station, 2026-12-10: R02, R05 and R07 share the Plugable's nested RTS5411 (per-port: ppps)
UHUBCTL_3_8_4 = """Current status for hub 3-8.4 [0bda:5411 Generic USB2.1 Hub, USB 2.10, 4 ports, ppps]
  Port 1: 0503 power highspeed enable connect [0bda:2838 Realtek RTL2838UHIDIR OBS-R02]
  Port 2: 0503 power highspeed enable connect [0bda:2838 Nooelec NESDR SMArt v5 OBS-R05]
  Port 3: 0100 power
  Port 4: 0503 power highspeed enable connect [0bda:2838 RTLSDRBlog Blog V4L OBS-R07]
"""


@pytest.fixture
def r02(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.setattr(pwconfig, "tailscale_ipv4", lambda: None)
    s = load(EXAMPLE)
    s.data_dir = str(tmp_path / "d")
    s.tool_prefix = str(tmp_path)          # no rtl_* mocks: nothing may reach a real tool
    return s


class RecordingBroker(FakeBroker):
    def __init__(self) -> None:
        super().__init__()
        self.bodies: list[dict[str, Any]] = []

    def call(self, method: str, path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        if method == "POST" and path == "/v1/lease":
            self.bodies.append(dict(body or {}))
        return super().call(method, path, body)


def test_example_config_is_r02_direct_at_44_5_db_with_a_fresh_folder(r02: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    s = load(EXAMPLE)
    assert s.receiver == "OBS-R02"
    assert s.lease_port is None                                  # wired straight to the Trivec: no switch port
    assert s.gain_db == 44.5
    assert s.data_dir == "/data/archive/pirate-watch-r02"        # never R05's or R09's baseline/history
    assert s.comb_masks == [] and s.static_ranges() == []        # the R05/discone 245.254 MHz comb is not R02's
    assert "0bda:5411:4" in s.hub_unswitchable_ports


def test_lease_is_taken_on_r02_by_serial_and_the_bias_tee_goes_off_before_any_radio_work(r02: Any) -> None:
    fb = RecordingBroker()
    keeper = LeaseKeeper(fb, r02.receiver, r02.lease_owner, r02.lease_port, 120, renew_every_s=3600)  # type: ignore[arg-type]
    events: list[str] = []
    w = Watch(r02, keeper=keeper, device_index=lambda serial: events.append(f"index {serial}") or 0,
              holders=lambda _s: [], bias_forced=lambda _i: False, bias_off=lambda serial: events.append(f"bias off {serial}"),
              usb_port=lambda _s: None,
              transcriber=Transcriber(r02, Store(r02.root / "x.sqlite3"), worker=WhisperProcess(r02, ["true"])))
    w.wait = lambda _s: None

    def sweep(_index: int) -> Any:
        events.append("sweep")
        raise Interrupted("test")
    w.sweep = sweep
    w.cycle()
    assert fb.bodies == [{"owner": "pirate-watch", "purpose": "satcom pirate watch (243-270 MHz)", "ttl_s": 120,
                          "receiver": "OBS-R02", "port": None}]   # no "yields": only scheduled jobs end it
    assert events == ["index OBS-R02", "bias off OBS-R02", "sweep"]


def test_r02_with_its_eeprom_forcing_the_bias_tee_is_refused_and_released(r02: Any) -> None:
    fb = FakeBroker()
    keeper = LeaseKeeper(fb, r02.receiver, r02.lease_owner, None, 120, renew_every_s=3600)  # type: ignore[arg-type]
    offs: list[str] = []
    w = Watch(r02, keeper=keeper, device_index=lambda _s: 2, holders=lambda _s: [], bias_forced=lambda _i: True,
              bias_off=offs.append, usb_port=lambda _s: None,
              transcriber=Transcriber(r02, Store(r02.root / "x.sqlite3"), worker=WhisperProcess(r02, ["true"])))
    w.wait = lambda _s: None
    w.cycle()
    assert w.state == "blocked" and "OBS-R02" in w.detail and "rtl_eeprom -d 2 -b 0" in w.detail
    assert offs == [] and ("DELETE", "/v1/lease/tok") in fb.calls


@pytest.mark.parametrize("room,revoked", [(10, False), (None, True)])
def test_a_scheduled_recording_on_r02_takes_it_back(r02: Any, room: float | None, revoked: bool) -> None:
    fb = FakeBroker()
    fb.ttl_room = room                  # the broker caps the lease 30 s before R02's next booking
    k = LeaseKeeper(fb, r02.receiver, r02.lease_owner, None, 120, renew_every_s=3600)  # type: ignore[arg-type]
    k.acquire()
    fb.revoked = revoked                # or the booking started and ended the lease
    k.renew_once()
    assert k.lost.is_set()
    k.release()


@pytest.fixture
def hub_r02(tmp_path: pathlib.Path, r02: Any) -> Any:
    from aobs.piratewatch.radio import HubPorts

    def build(receiver: str = "OBS-R02") -> Any:
        rig = Rig(tmp_path / "sys")
        remove_device(rig.root, "3-5")              # the fixture's R02 sits on a root port; today's is on the Plugable
        add_device(rig.root, "3-8.4.1", "0bda", "2838", serial="OBS-R02", product="RTL2838UHIDIR")
        add_device(rig.root, "3-8.4.2", "0bda", "2838", serial="OBS-R05-hub", product="NESDR SMArt v5")
        rig.listing_out = UHUBCTL_3_8_4
        r02.receiver = receiver
        r02.usb_reenumerate_s = 0.2
        keeper = LeaseKeeper(FakeBroker(), receiver, r02.lease_owner, None, 120, renew_every_s=3600)  # type: ignore[arg-type]
        hub = HubPorts(r02, sysfs=rig.root, uhubctl=usbports.Uhubctl(r02.uhubctl, rig.runner))
        w = Watch(r02, keeper=keeper, device_index=lambda _s: 0, holders=lambda _s: [], bias_forced=lambda _i: False,
                  bias_off=lambda _s: None, usb_port=rig.where, usb_reset=rig.reset, hub=hub, alert=lambda *_: None,
                  transcriber=Transcriber(r02, Store(tmp_path / "x.sqlite3"), worker=WhisperProcess(r02, ["true"])))
        w.wait = lambda _s: None

        def no_data(_index: int) -> Any:
            from aobs.piratewatch.daemon import NoData
            raise NoData("rtl_power gave no data for 19 s")
        w.sweep = no_data
        return w, rig
    return build


def test_a_wedged_r02_power_cycles_only_its_own_port_by_exact_path(hub_r02: Any) -> None:
    w, rig = hub_r02()
    three(w)
    # -e: exactly 3-8.4 port 1, not its USB3 peer on the companion hub; the other receivers stay put
    assert rig.cycles == [["uhubctl", "-e", "-l", "3-8.4", "-p", "1", "-a", "cycle", "-d", "3"]]
    assert rig.resets == []
    assert usbports.locate("OBS-R02", rig.root).path == "3-8.4.1"
    for other in ("OBS-R05-hub", "OBS-R07", "OBS-R01", "009a"):
        assert usbports.locate(other, rig.root).connected


def test_the_plugable_rightmost_port_is_never_cycled(hub_r02: Any) -> None:
    w, rig = hub_r02(receiver="OBS-R07")                         # port 4: listed unswitchable in the example config
    three(w)
    assert rig.cycles == [] and rig.resets == ["3-8.4.4"]


def test_unit_runs_the_installed_starlab() -> None:
    text = UNIT.read_text()
    assert "ExecStart=/opt/starlab/venv/bin/python -m aobs.piratewatch run" in text
    assert "starlab-dev/.venv" not in text and "WorkingDirectory=/home/tommy/starlab-dev" not in text
    assert "User=tommy" in text and "PIRATEWATCH_CONFIG=/home/tommy/.config/starlab/piratewatch.toml" in text


def test_make_lendable_follows_the_config_backs_up_and_restarts_only_when_quiet() -> None:
    sh = (ROOT / "deploy" / "piratewatch" / "make-lendable.sh").read_text()
    assert '["piratewatch"]["receiver"]' in sh and not __import__("re").search(r'RX="?OBS-R\d', sh)   # from the config
    i_quiet = sh.index("while why=$(busy)")
    i_backup = sh.index('cp -p "$STARLAB_TOML" "$STARLAB_TOML.bak-piratewatch"')
    i_restart = sh.index("systemctl restart starlab.service")
    assert i_quiet < i_backup < i_restart
    assert sh.count("systemctl restart") == 1 and "starlab-rf-log" not in sh and "uhubctl" not in sh
    assert 'if lendable; then say "$RX is already lendable' in sh                   # idempotent: no second restart
