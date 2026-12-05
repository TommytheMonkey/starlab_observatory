"""The W10 Meshtastic node for BlueWatch's Mesh page: udev rule, replug helper, setup and check steps, transmit key."""
from __future__ import annotations

import importlib.util
import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parents[1]
D = ROOT / "deploy" / "bluewatch"
RULES = (D / "udev" / "61-starlab-meshnode.rules").read_text()
SETUP = (D / "setup-bluewatch.sh").read_text()
CHECK = (D / "check-bluewatch.sh").read_text()
LIB = (D / "lib.sh").read_text()
GATE_UNIT = (D / "systemd" / "starlab-bluewatch-gate.service").read_text()
REPLUG = (D / "meshnode_replug.sh").read_text()


def rules():
    return [ln for ln in RULES.splitlines() if ln.strip() and not ln.startswith("#")]


def test_udev_rule_matches_only_the_w10_by_serial():
    tty = next(r for r in rules() if 'SUBSYSTEM=="tty"' in r)
    for want in ('ATTRS{idVendor}=="303a"', 'ATTRS{idProduct}=="1001"', 'ATTRS{serial}=="44BD8DEBE7D0"',
                 'SYMLINK+="starlab-meshnode"', 'ENV{ID_MM_DEVICE_IGNORE}="1"', 'GROUP="dialout"', 'MODE="0660"',
                 'ENV{SYSTEMD_WANTS}+="starlab-meshnode-replug.service"'):
        assert want in tty, want
    usb = next(r for r in rules() if 'SUBSYSTEM=="usb"' in r)
    assert 'ATTR{serial}=="44BD8DEBE7D0"' in usb and 'ENV{ID_MM_DEVICE_IGNORE}="1"' in usb
    assert "MODE=\"066" not in usb and "RUN" not in RULES


def test_replug_restarts_only_when_the_device_number_changed():
    i_cmp = REPLUG.index('if [ "$want" = "$have" ]')
    assert REPLUG.index("systemctl stop bluewatch.service") > i_cmp
    # same order as setup: stop -> clear leftover monitors -> start
    assert (REPLUG.index("systemctl stop bluewatch.service") < REPLUG.index("clear-when-powered")
            < REPLUG.index("systemctl start bluewatch.service"))


def test_setup_installs_the_node_before_restarting_bluewatch_and_the_key_before_the_gate():
    i_secret = SETUP.index('if [ -s "$GATE_SECRET" ]')
    i_rules = SETUP.index('put_file "$MESHNODE_RULES"')
    i_unit = SETUP.index('put_file "$UNIT" 644')
    i_gate = SETUP.index('put_file "$GATE_UNIT"')
    i_node = SETUP.index('--meshtastic "$MESHNODE"')
    assert i_secret < i_rules < i_unit < i_gate < i_node
    assert "chmod 600 \"$GATE_SECRET\"" in SETUP and "chown root:root \"$GATE_SECRET\"" in SETUP
    assert "--action=change" in SETUP                     # a re-run never fires the replug unit
    assert "import bluewatch.daemon, bluewatch.passive, meshtastic.serial_interface" in SETUP
    # settings go through BlueWatch's API with the key, the hub's listener too
    assert SETUP.count('mesh_settings.py" --gate-secret "$GATE_SECRET"') == 1
    assert 'rm -f "$MESHNODE_RULES" "$MESHNODE_REPLUG" "$MESHNODE_REPLUG_UNIT"' in SETUP


def test_both_units_get_the_same_key_as_a_credential():
    assert "LoadCredential=bluewatch-gate-secret:/etc/bluewatch/gate.secret" in GATE_UNIT
    assert "GATE_SECRET=/etc/bluewatch/gate.secret" in LIB


def test_check_expects_exactly_the_w10_and_probes_every_other_usb_node():
    sec3 = CHECK[CHECK.index("devices_section() {"):CHECK.index("# ---------------------------------------------------------------- 1. sandbox")]
    assert "/dev/ttyACM* /dev/ttyUSB* /dev/hidraw* /dev/bus/usb/*/*" in sec3
    # root inside the cgroup (file permissions can't refuse root), control outside it must open
    assert 'r=$(open_probe in "$d"); c=$(open_probe out "$d")' in sec3
    assert '[ "$r" = EPERM ] && [ "$c" != EPERM ] && [ "$c" != EACCES ]' in sec3
    assert "setpriv" not in sec3 and "--groups" not in sec3
    assert 'bpftool cgroup show "/sys/fs/cgroup$cg"' in sec3
    assert '[ "$d" != "$w10" ]' in sec3                                  # never opens the W10 itself (ESP32 reset)
    assert '"$unit_rdev" = "$host_rdev"' in sec3 and 'DeviceAllow' in sec3
    assert "O_NONBLOCK" in sec3 and "O_NOCTTY" in sec3 and "O_RDWR" not in sec3 and "O_WRONLY" not in sec3
    # --only devices runs this section alone, before anything else
    assert CHECK.index('if [ "$ONLY" = devices ]; then') < CHECK.index("# ---------------------------------------------------------------- 1. sandbox")
    assert CHECK.index("# ---------------------------------------------------------------- 3. devices") < CHECK.rindex("devices_section")


def test_check_transmit_probes_cover_every_route_and_are_harmless():
    sec10 = CHECK[CHECK.index("# ---------------------------------------------------------------- 9. Meshtastic node"):]
    routes = re.search(r"for route in ([^;]+);", sec10).group(1).split()
    assert set(routes) == {"/api/mesh/send", "/api/mesh2/ask", "/api/mesh2/discover", "/api/mesh/advert",
                           "/api/mesh/settings", "/api/mesh/config"}
    assert '"text": ""' in sec10 and '"meshtastic": "tcp:"' in sec10     # refused bodies even without the lock
    assert "X-Starlab-Gate: forged" in sec10


def _mesh_settings():
    spec = importlib.util.spec_from_file_location("mesh_settings", D / "mesh_settings.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_node_plan_sets_the_node_and_keeps_the_rest():
    ms = _mesh_settings()
    settings = {"meshtastic": "", "meshcore": "", "keep_days": 90, "sniffers": ["tcp:127.0.0.1:5050"], "hashtags": []}
    assert ms.node_plan(settings, "/dev/starlab-meshnode") == {
        "meshtastic": "/dev/starlab-meshnode", "meshcore": "", "keep_days": 90, "sniffers": ["tcp:127.0.0.1:5050"],
        "hashtags": []}
    assert ms.node_plan({**settings, "meshtastic": "/dev/starlab-meshnode"}, "/dev/starlab-meshnode") is None


def test_mesh_settings_sends_the_key_only_on_writes(monkeypatch):
    ms = _mesh_settings()
    seen = []

    class R:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return b'{"status": "ok"}'

    monkeypatch.setattr(ms.urllib.request, "urlopen", lambda req, timeout: seen.append(req) or R())
    monkeypatch.setattr(ms, "GATE_KEY", "k" * 64)
    ms._call("http://x/api/mesh/settings")
    ms._call("http://x/api/mesh/settings", {"meshtastic": "/dev/starlab-meshnode"})
    assert seen[0].get_header("X-starlab-gate") is None and seen[1].get_header("X-starlab-gate") == "k" * 64
