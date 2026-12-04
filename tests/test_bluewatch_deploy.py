"""deploy/bluewatch: the systemd sandbox, the bluetoothd drop-in, the hash lock and the scripts (spec B1)."""
from __future__ import annotations

import os
import pathlib
import re
import subprocess

import pytest

from aobs import devtools

D = pathlib.Path(__file__).resolve().parents[1] / "deploy" / "bluewatch"
UNIT = (D / "systemd" / "bluewatch.service").read_text()


def directives(text: str) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for line in text.splitlines():
        if line.strip() and not line.lstrip().startswith(("#", "[")) and "=" in line:
            k, v = line.split("=", 1)
            out.setdefault(k.strip(), []).append(v.strip())
    return out


U = directives(UNIT)


@pytest.mark.parametrize("key,value", [
    ("User", "bluewatch"), ("Group", "bluewatch"),
    ("CapabilityBoundingSet", ""), ("AmbientCapabilities", ""), ("NoNewPrivileges", "yes"),
    ("PrivateDevices", "yes"), ("DevicePolicy", "closed"),
    ("ProtectSystem", "strict"), ("ProtectHome", "yes"), ("PrivateTmp", "yes"),
    ("ReadWritePaths", "/var/lib/bluewatch"), ("StateDirectory", "bluewatch"),
    ("IPAddressDeny", "any"), ("IPAddressAllow", "localhost"),
    ("RestrictAddressFamilies", "AF_UNIX AF_INET AF_INET6"),
])
def test_unit_sandbox(key, value):
    assert U.get(key) == [value]


def test_unit_has_no_capabilities_device_or_network_escape_hatch():
    assert "CAP_" not in UNIT
    assert "AF_BLUETOOTH" not in UNIT and "AF_NETLINK" not in UNIT
    assert "DeviceAllow" not in UNIT and "BindPaths" not in UNIT
    assert not any(k.startswith("IPAddressAllow") and v != ["localhost"] for k, v in U.items())


def test_unit_listens_on_loopback_on_the_b0_ports():
    env = dict(e.split("=", 1) for e in U["Environment"])
    assert env["BLUEWATCH_HOST"] == "127.0.0.1"
    assert env["BLUEWATCH_DATA_DIR"] == "/var/lib/bluewatch"
    assert env["BLUEWATCH_ADAPTER"] == "hci0"
    assert U["ExecStart"] == ["/opt/bluewatch/venv/bin/bluewatch --adapter hci0 --port 8755 --metrics-port 9199"]


def test_unit_retention_defaults():
    env = dict(e.split("=", 1) for e in U["Environment"])
    assert env["BLUEWATCH_PRUNE_DAYS"] == "30" and env["BLUEWATCH_PRUNE_MIN_SIGHTINGS"] == "3"
    assert env["BLUEWATCH_SIGHTINGS_KEEP_DAYS"] == "30"
    assert U["EnvironmentFile"] == ["-/etc/bluewatch/bluewatch.env"]


def test_bluetoothd_dropin_only_adds_experimental():
    d = directives((D / "systemd" / "bluetooth-experimental.conf").read_text())
    assert d == {"ExecStart": ["", "/usr/libexec/bluetooth/bluetoothd -E"]}


def test_lock_is_fully_hashed_and_leaves_out_online_lookups():
    text = (D / "requirements.lock").read_text()
    reqs = re.findall(r"^([a-z0-9_.-]+)==([^ \\\n]+)", text, re.M)
    assert len(reqs) >= 15
    names = {n for n, _ in reqs}
    assert "bleak" in names and "aiohttp" in names
    assert not names & {"mac-vendor-lookup", "zeroconf", "meshtastic", "meshcore", "requests"}
    blocks = re.split(r"\n(?=[a-z])", text.split("\n\n", 1)[1].strip())
    assert all("--hash=sha256:" in b for b in blocks)


def test_scripts_parse_and_pin_matches_the_audit():
    for s in ("lib.sh", "setup-bluewatch.sh", "check-bluewatch.sh"):
        subprocess.run(["bash", "-n", str(D / s)], check=True)
    pin = re.search(r"^PIN_UPSTREAM=([0-9a-f]{40})", (D / "lib.sh").read_text(), re.M).group(1)
    audit = (D.parents[1] / "docs" / "bluewatch" / "B0-audit.md").read_text()
    assert pin == "dfb225d1f1fbdea60ddfb5bada862e2a95c84c64" and pin in audit


def test_setup_restarts_bluetooth_only_in_a_quiet_window():
    s = (D / "setup-bluewatch.sh").read_text()
    restart = s.index("run systemctl restart bluetooth.service")
    gate = s.index('quiet_window 15 >/dev/null')
    assert gate < restart and "bt_audio_snapshot" in s[gate:restart]


def test_bluewatch_ports_are_production_ports():
    assert {8751, 8755, 8756, 9199} <= devtools.PRODUCTION_PORTS


def test_check_and_setup_watch_for_bluetoothd_crashes():
    # 2026-12-03: an oversized passive monitor crashed bluetoothd while every other check passed
    check = (D / "check-bluewatch.sh").read_text()
    assert "NRestarts" in check and "buffer overflow detected" in check
    assert "Failed to Add Adv Patterns Monitor" in check
    setup = (D / "setup-bluewatch.sh").read_text()
    i = setup.index("bluetoothd crashed after bluewatch started")
    assert "systemctl disable --now bluewatch.service" in setup[setup.rindex("\n", 0, i - 200):i]


GATE = directives((D / "systemd" / "starlab-bluewatch-gate.service").read_text())


@pytest.mark.parametrize("key,value", [
    ("User", "starlab"), ("CapabilityBoundingSet", ""), ("NoNewPrivileges", "yes"), ("PrivateDevices", "yes"),
    ("DevicePolicy", "closed"), ("ProtectSystem", "strict"), ("ProtectHome", "yes"),
    ("IPAddressDeny", "any"), ("IPAddressAllow", "localhost"),
])
def test_gate_unit_sandbox(key, value):
    assert GATE[key] == [value]


def test_gate_listens_on_a_private_unix_socket_and_forwards_to_8755_only():
    cmd = GATE["ExecStart"][0]
    assert "-m aobs.bluetoothwatch.gate" in cmd
    assert "--listen unix:/run/starlab-bluewatch-gate/gate.sock" in cmd and "--upstream http://127.0.0.1:8755" in cmd
    assert "--logins /etc/starlab/bluewatch-gate.toml" in cmd
    assert GATE["RuntimeDirectory"] == ["starlab-bluewatch-gate"] and GATE["RuntimeDirectoryMode"] == ["0700"]


def test_only_tommys_tailnet_login_by_default():
    lib = (D / "lib.sh").read_text()
    assert re.search(r"^DEFAULT_LOGIN=tommy@takeoffmonkey\.com\b", lib, re.M)
    setup = (D / "setup-bluewatch.sh").read_text()
    assert 'put_file "$GATE_LOGINS" 640 root:starlab' in setup
    assert "unix:$GATE_SOCK" in setup and "127.0.0.1:8756" not in setup
    check = (D / "check-bluewatch.sh").read_text()
    assert "someone-else@example.com" in check and "runuser -u nobody" in check


def test_starlab_gets_read_access_through_the_group_only():
    drop = directives((D / "systemd" / "starlab-bluewatch-group.conf").read_text())
    assert drop == {"SupplementaryGroups": ["bluewatch"]}
    assert U["StateDirectoryMode"] == ["0750"] and U["UMask"] == ["0027"]


def test_setup_never_restarts_starlab_service():
    setup = (D / "setup-bluewatch.sh").read_text()
    assert "restart starlab.service" not in setup.replace("# ", "")
    assert not re.search(r"systemctl\s+(try-)?(re)?start\s+starlab\.service", setup)


STUBS = {
    "id": 'echo 0',
    "systemctl": r'''case "$*" in
  *"-p MainPID --value starlab-bluewatch-gate"*) echo 4343 ;; *"-p MainPID"*) echo 4242 ;; *"-p NRestarts"*) echo 0 ;; *"-p ControlGroup"*) echo /system.slice/bluewatch.service ;;
  *"show bluewatch.service -p"*) printf '%s\n' User=bluewatch CapabilityBoundingSet= AmbientCapabilities= NoNewPrivileges=yes \
     PrivateDevices=yes DevicePolicy=closed PrivateTmp=yes ProtectSystem=strict ProtectHome=yes \
     ReadWritePaths=/var/lib/bluewatch "IPAddressDeny=0.0.0.0/0 ::/0" "IPAddressAllow=127.0.0.0/8 ::1/128" ;;
esac; exit 0''',
    "ss": '''echo 'LISTEN 0 128 127.0.0.1:8755 0.0.0.0:* users:(("bluewatch",pid=4242,fd=5))'
echo 'LISTEN 0 128 127.0.0.1:9199 0.0.0.0:* users:(("bluewatch",pid=4242,fd=6))' ''',
    "ip": 'exit 0', "curl": 'echo -n 000', "runuser": 'echo -n 000; exit 7', "btmon": 'exit 0', "sleep": 'exit 0',
    "chown": 'exit 0', "systemd-analyze": 'echo exposure', "journalctl": 'exit 0', "sudo": 'exit 1',
}


def test_check_never_exits_silently(tmp_path):
    """2026-12-03: the gate rightly has no TCP listener, `grep` found nothing, and set -e + pipefail ended the
    check without a word. It must get past that, and any unexpected stop must be a FAIL line plus the summary."""
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    for name, body in STUBS.items():
        (bin_ / name).write_text("#!/bin/bash\n" + body + "\n")
        (bin_ / name).chmod(0o755)
    env = {"PATH": f"{bin_}:/usr/bin:/bin", "HOME": str(tmp_path), "LC_ALL": "C"}
    r = subprocess.run(["bash", str(D / "check-bluewatch.sh"), "--seconds", "1"], capture_output=True, text=True,
                       env=env, timeout=60)
    out = r.stdout + r.stderr
    outdir = re.search(r"Report and trace: (\S+)", out)
    try:
        assert "PASS  gate has no TCP listener" in out, out
        # the stand-in database read fails (no BlueWatch database here): a FAIL with its line, then the summary
        assert re.search(r"FAIL  check-bluewatch\.sh stopped at line \d+ \(exit \d+\): ", out), out
        assert outdir and re.search(r"\d+ passed, \d+ failed\.", out)
        assert r.returncode == 1
    finally:
        if outdir and outdir.group(1).startswith("/var/tmp/bluewatch-check-"):
            import shutil
            shutil.rmtree(outdir.group(1), ignore_errors=True)


# ---------------------------------------------------------------- monitors left in the kernel (2026-12-03 10:05)
def test_bluewatch_lives_and_dies_with_bluetoothd():
    # its monitors die with the bluetoothd they were registered with; it must start again with the next one
    assert U["BindsTo"] == ["bluetooth.service"] and U["After"] == ["bluetooth.service"]
    assert "Wants" not in U
    assert set(U["WantedBy"][0].split()) == {"multi-user.target", "bluetooth.service"}


def test_bluetoothd_start_clears_leftover_monitors_and_never_fails_the_start():
    drop = directives((D / "systemd" / "bluetooth-clear-monitors.conf").read_text())
    assert drop == {"ExecStartPost": ["-/usr/local/libexec/starlab-bluewatch-clear-monitors"]}
    script = (D / "clear-adv-monitors.sh").read_text()
    body = "\n".join(l for l in script.splitlines() if not l.lstrip().startswith("#"))
    assert "btmgmt --timeout 5 --index 0 monitor.remove 0" in body            # handle 0: every monitor
    assert "Adapter1 Powered" in body                                          # only once the adapter is up
    # only removes monitors: never powers, resets or rfkills the controller
    assert not re.search(r"\b(power|reset|rfkill|hciconfig|bluetoothctl)\b", body.replace("Powered", ""))
    assert body.rstrip().endswith("exit 0") and "set -e" not in body
    assert os.access(D / "clear-adv-monitors.sh", os.X_OK)


def test_clear_script_waits_for_power_then_removes(tmp_path):
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    log = tmp_path / "calls"
    (bin_ / "busctl").write_text(f"#!/bin/sh\nn=$(cat {tmp_path}/n 2>/dev/null || echo 0); echo $((n+1)) > {tmp_path}/n\n"
                                 f"[ $n -ge 2 ] && echo 'b true' || echo 'b false'\n")
    (bin_ / "btmgmt").write_text(f"#!/bin/sh\necho \"$@\" >> {log}\necho 'Advertisement monitor with handle: 0x0000 removed'\n")
    (bin_ / "sleep").write_text("#!/bin/sh\n")
    for f in bin_.iterdir():
        f.chmod(0o755)
    r = subprocess.run(["sh", str(D / "clear-adv-monitors.sh"), "--wait", "3"], capture_output=True, text=True,
                       env={"PATH": f"{bin_}:/usr/bin:/bin"}, timeout=30)
    assert r.returncode == 0 and log.read_text() == "--timeout 5 --index 0 monitor.remove 0\n"
    assert "cleared advertisement monitors" in r.stdout and "rc=0" in r.stdout
    (bin_ / "busctl").write_text("#!/bin/sh\necho 'b false'\n")
    log.unlink()
    r = subprocess.run(["sh", str(D / "clear-adv-monitors.sh"), "--wait", "1"], capture_output=True, text=True,
                       env={"PATH": f"{bin_}:/usr/bin:/bin"}, timeout=30)
    assert r.returncode == 0 and "not powered" in r.stdout and not log.exists()


def test_setup_installs_the_cleanup_and_restarts_bluewatch_through_it():
    setup = (D / "setup-bluewatch.sh").read_text()
    assert 'put_file "$CLEAR_BIN" 755 root:root < "$HERE/clear-adv-monitors.sh"' in setup
    assert 'put_file "$MONITORS_DROPIN" 644 root:root < "$HERE/systemd/bluetooth-clear-monitors.conf"' in setup
    i_stop, i_clear, i_start = (setup.index(x) for x in ('run systemctl stop bluewatch.service',
                                                         '"$CLEAR_BIN" --wait 5', 'run systemctl start bluewatch.service'))
    assert i_stop < i_clear < i_start
    assert "systemctl restart bluewatch.service" not in setup        # a plain restart wouldn't clear leftovers
    assert '[ -L "$WANTS_LINK" ]' in setup                            # re-enable to get the bluetooth.service link
    assert 'rm -f "$MONITORS_DROPIN" "$CLEAR_BIN"' in setup            # --remove takes them away
    assert "passive monitors: all" in setup and "only ${counts% *} of ${counts#* } running" in setup


def test_check_proves_every_monitor_runs_before_and_after_a_bluetooth_restart():
    check = (D / "check-bluewatch.sh").read_text()
    assert 'check_monitors "after start"' in check and 'check_monitors "after the bluetooth.service restart"' in check
    assert "bluewatch was restarted with bluetooth.service (BindsTo)" in check
    assert "leftover advertisement monitors cleared at bluetoothd start" in check


def test_monitor_counts_survive_pipefail_when_bluewatch_is_down(tmp_path):
    r = subprocess.run(["bash", "-c", f'set -euo pipefail; . "{D}/lib.sh"; x=$(monitor_counts); echo "[$x]"'],
                       capture_output=True, text=True, env={"PATH": "/usr/bin:/bin"}, timeout=30)
    assert r.returncode == 0 and re.fullmatch(r"\[(\d+ \d+)?\]", r.stdout.strip().splitlines()[-1]), r
