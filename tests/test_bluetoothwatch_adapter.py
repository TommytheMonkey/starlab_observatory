"""Bluetooth adapter receiver card: read from sysfs, never written."""
from __future__ import annotations

import builtins
import pathlib

from aobs.bluetoothwatch import adapter


def fake_sysfs(tmp_path, soft="0", hard="0", vid="8087", pid="0033"):
    usbdev = tmp_path / "devices" / "3-14"
    iface = usbdev / "3-14:1.0"
    drv = tmp_path / "drivers" / "btusb"
    for d in (iface, drv):
        d.mkdir(parents=True)
    (usbdev / "idVendor").write_text(vid + "\n")
    (usbdev / "idProduct").write_text(pid + "\n")
    (iface / "driver").symlink_to(drv)
    root = tmp_path / "class"
    hci = root / "hci0"
    (hci / "rfkill0").mkdir(parents=True)
    (hci / "device").symlink_to(iface)
    (hci / "reset").write_text("")
    (hci / "rfkill0" / "soft").write_text(soft)
    (hci / "rfkill0" / "hard").write_text(hard)
    return root


def test_ax211_card(tmp_path):
    [a] = adapter.adapters(fake_sysfs(tmp_path))
    assert a == {"id": "hci0", "kind": "bluetooth", "chipset": "Intel AX211 (Bluetooth 5.3)", "usb_id": "8087:0033",
                 "usb_path": "3-14", "driver": "btusb", "state": "on", "role": "BlueWatch scanner (listen only)"}


def test_blocked_and_unknown_chipset(tmp_path):
    [a] = adapters = adapter.adapters(fake_sysfs(tmp_path, soft="1", vid="1234", pid="abcd"))
    assert a["state"] == "blocked (rfkill)" and a["chipset"] == "USB 1234:abcd"
    assert adapters


def test_no_adapter_is_just_an_empty_list(tmp_path):
    assert adapter.adapters(tmp_path / "missing") == []


def test_never_opens_anything_for_writing(tmp_path, monkeypatch):
    root = fake_sysfs(tmp_path)
    real_open = builtins.open

    def guarded(file, mode="r", *a, **k):
        assert not any(c in mode for c in "wax+"), f"opened {file} with {mode}"
        return real_open(file, mode, *a, **k)
    monkeypatch.setattr(builtins, "open", guarded)
    monkeypatch.setattr(pathlib.Path, "write_text", lambda *a, **k: (_ for _ in ()).throw(AssertionError("write")))
    assert adapter.adapters(root)[0]["state"] == "on"


def test_this_computer_reads_without_error():
    for a in adapter.adapters():
        assert a["id"].startswith("hci") and a["state"]


def test_inventory_overview_lists_it_and_survives_errors(monkeypatch):
    from aobs.inventory import service
    monkeypatch.setattr(adapter, "adapters", lambda: [{"id": "hci0"}])
    assert service._other_receivers() == [{"id": "hci0"}]
    monkeypatch.setattr(adapter, "adapters", lambda: 1 / 0)
    assert service._other_receivers() == []
