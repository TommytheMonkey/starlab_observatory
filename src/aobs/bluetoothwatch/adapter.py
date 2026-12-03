"""The Bluetooth adapter as a receiver card on the Hardware page (spec B2): adapter, chipset, state.

Reads sysfs only (/sys/class/bluetooth/hciN, its USB parent and its rfkill switch) and never writes there: hciN
has a writable `reset` attribute, and rfkill would cut the desktop's paired devices. Listen-only, so it is not a
schedulable receiver and never enters the scheduler. No adapter is not a problem (unplugged receivers are normal).
"""

from __future__ import annotations

import pathlib
from typing import Any

SYSFS = pathlib.Path("/sys/class/bluetooth")
CHIPSETS = {                                   # USB vendor:product -> name
    "8087:0033": "Intel AX211 (Bluetooth 5.3)",
    "8087:0026": "Intel AX201 (Bluetooth 5.2)",
    "8087:0029": "Intel AX200 (Bluetooth 5.2)",
    "8087:0032": "Intel AX210 (Bluetooth 5.3)",
    "8087:0a2b": "Intel 8260/8265 (Bluetooth 4.2)",
    "0bda:8771": "Realtek RTL8761B (Bluetooth 5.0)",
    "0a12:0001": "CSR8510 (Bluetooth 4.0)",
}


def _read(p: pathlib.Path) -> str:
    try:
        return p.read_text().strip()
    except OSError:
        return ""


def adapters(root: pathlib.Path = SYSFS, scanner: str = "hci0") -> list[dict[str, Any]]:
    out = []
    for hci in sorted(root.glob("hci*")):
        dev = hci / "device"
        usb = dev / ".."
        vid, pid = _read(usb / "idVendor"), _read(usb / "idProduct")
        usb_id = f"{vid}:{pid}" if vid and pid else ""
        try:
            driver = (dev / "driver").resolve().name if (dev / "driver").exists() else ""
        except OSError:
            driver = ""
        rf = next(iter(sorted(hci.glob("rfkill*"))), None)
        soft, hard = (_read(rf / "soft"), _read(rf / "hard")) if rf else ("", "")
        if hard == "1":
            state = "blocked by hardware switch"
        elif soft == "1":
            state = "blocked (rfkill)"
        else:
            state = "on"
        usb_path = ""
        try:
            usb_path = usb.resolve().name          # e.g. 3-14, like the SDRs' port paths
        except OSError:
            pass
        out.append({"id": hci.name, "kind": "bluetooth", "chipset": CHIPSETS.get(usb_id) or
                    (" ".join(x for x in (_read(usb / "manufacturer"), _read(usb / "product")) if x) or
                     (f"USB {usb_id}" if usb_id else "unknown")),
                    "usb_id": usb_id, "usb_path": usb_path, "driver": driver, "state": state,
                    "role": "BlueWatch scanner (listen only)" if hci.name == scanner else "not used by Starlab"})
    return out
