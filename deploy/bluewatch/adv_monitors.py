#!/usr/bin/python3 -I
"""Read or clear the kernel's advertisement monitors for one adapter, over the Bluetooth management socket.

    adv_monitors.py [--index 0] features      handles the kernel holds, and the limits (read-only)
    adv_monitors.py [--index 0] remove-all    remove every monitor (MGMT handle 0), then read back: exit 0 only
                                              if none are left
    adv_monitors.py [--index 0] clear-when-powered [--wait 20]
                                              bluetooth.service's ExecStartPost (starlab-bluewatch-monitors.conf):
                                              wait until the adapter is powered, remove-all, print one line for
                                              the journal, always exit 0 (never fails the bluetooth start)

clear-when-powered is why this exists. bluetoothd 5.85 exits without removing its monitors, and the next
bluetoothd's own "remove all" runs before the adapter is powered and fails ("Failed to reset Adv Monitors: Failed
(0x03)"). The kernel keeps the old monitors, owned by nobody, and loads them into the controller at power-on, and
the controller then refuses new ones (0x12): on 2026-12-03 10:05 it refused 10 of BlueWatch's 11. Run after
bluetoothd has powered the adapter, the same removal works. It is one process with no children, so
bluetooth.service's sandbox (LimitNPROC=1, MemoryDenyWriteExecute, CAP_NET_ADMIN only) is enough.

Why not btmgmt: in one-line mode (`btmgmt --index 0 monitor.features`) it prints "Unable to send advertising monitor
features command" (observatory, bluez 5.85, 2026-12-04); only its interactive shell works. This talks to the same
kernel interface directly (HCI_CHANNEL_CONTROL), with no shell and no parsing of colored output.

Needs root (or CAP_NET_ADMIN): for anyone else the kernel answers Permission Denied (0x14), which this reports.
Only monitor commands are sent: nothing here powers, resets or blocks the adapter.

Exit codes: 0 ok, 1 the kernel refused or monitors were left, 2 no answer / socket error.
"""

import argparse
import ctypes
import select
import socket
import struct
import sys
import time

AF_BLUETOOTH = 31
BTPROTO_HCI = 1
HCI_DEV_NONE = 0xFFFF
HCI_CHANNEL_CONTROL = 3

EV_CMD_COMPLETE = 0x0001
EV_CMD_STATUS = 0x0002
OP_READ_INFO = 0x0004
OP_READ_ADV_MONITOR_FEATURES = 0x0051
OP_REMOVE_ADV_MONITOR = 0x0053

STATUS = {0x00: "Success", 0x01: "Unknown Command", 0x02: "Not Connected", 0x03: "Failed", 0x0A: "Busy",
          0x0B: "Rejected", 0x0C: "Not Supported", 0x0D: "Invalid Parameters", 0x0F: "Not Powered",
          0x11: "Invalid Index", 0x14: "Permission Denied"}


class MgmtError(Exception):
    def __init__(self, op: int, status: int):
        self.op, self.status = op, status
        super().__init__(f"command 0x{op:04x}: {STATUS.get(status, 'status')} (0x{status:02x})")


def open_control() -> socket.socket:
    s = socket.socket(AF_BLUETOOTH, socket.SOCK_RAW | socket.SOCK_CLOEXEC, BTPROTO_HCI)
    addr = struct.pack("<HHH", AF_BLUETOOTH, HCI_DEV_NONE, HCI_CHANNEL_CONTROL)   # struct sockaddr_hci
    libc = ctypes.CDLL(None, use_errno=True)                                        # Python's bind() can't set the channel
    if libc.bind(s.fileno(), ctypes.c_char_p(addr), len(addr)) != 0:
        err = ctypes.get_errno()
        s.close()
        raise OSError(err, f"bind to the Bluetooth management channel: {socket.errno.errorcode.get(err, err)}")
    return s


def command(sock, op: int, index: int, params: bytes = b"", timeout: float = 5.0) -> bytes:
    """Send one command, return the reply parameters (raises MgmtError on a non-zero status)."""
    sock.send(struct.pack("<HHH", op, index, len(params)) + params)
    while True:
        ready, _, _ = select.select([sock], [], [], timeout)
        if not ready:
            raise TimeoutError(f"no answer to command 0x{op:04x} within {timeout:g}s")
        data = sock.recv(65536)
        if len(data) < 9:
            continue
        ev, ev_index, _ = struct.unpack_from("<HHH", data)
        if ev not in (EV_CMD_COMPLETE, EV_CMD_STATUS) or ev_index != index:
            continue                                     # other events on the channel (device found, ...)
        ev_op, status = struct.unpack_from("<HB", data, 6)
        if ev_op != op:
            continue
        if status != 0:
            raise MgmtError(op, status)
        return data[9:]


def parse_features(p: bytes) -> dict:
    supported, enabled, max_handles, max_patterns, n = struct.unpack_from("<IIHBH", p)
    handles = list(struct.unpack_from(f"<{n}H", p, 13))
    return {"supported": supported, "enabled": enabled, "max_handles": max_handles,
            "max_patterns": max_patterns, "handles": handles}


def features(sock, index: int) -> dict:
    return parse_features(command(sock, OP_READ_ADV_MONITOR_FEATURES, index))


def remove_all(sock, index: int) -> dict:
    command(sock, OP_REMOVE_ADV_MONITOR, index, struct.pack("<H", 0))
    return features(sock, index)


def powered(sock, index: int) -> bool:
    """Read Controller Information: bit 0 of the current settings (allowed without root too)."""
    p = command(sock, OP_READ_INFO, index)
    return bool(struct.unpack_from("<I", p, 13)[0] & 1)     # bdaddr 6, version 1, manufacturer 2, supported 4


def clear_when_powered(sock, index: int, wait: float, sleep=time.sleep) -> str:
    """The journal line; never raises."""
    try:
        waited = 0.0
        while not powered(sock, index):
            if waited >= wait:
                return f"starlab-bluewatch: hci{index} not powered after {wait:g}s; advertisement monitors not cleared"
            sleep(0.5)
            waited += 0.5
        before = features(sock, index)["handles"]
        after = remove_all(sock, index)
        if after["handles"]:
            return (f"starlab-bluewatch: could not clear advertisement monitors (rc=1): "
                    f"{len(after['handles'])} still held after removing all")
        return (f"starlab-bluewatch: cleared advertisement monitors left by earlier bluetoothd runs (rc=0): "
                f"removed {len(before)}; now {describe(after)}")
    except MgmtError as e:
        return f"starlab-bluewatch: could not clear advertisement monitors (rc=1): the kernel refused {e}"
    except (OSError, TimeoutError) as e:
        return f"starlab-bluewatch: could not clear advertisement monitors (rc=2): {e}"


def describe(f: dict) -> str:
    hs = ", ".join(f"0x{h:04x}" for h in f["handles"]) or "none"
    return (f"supported 0x{f['supported']:08x}, enabled 0x{f['enabled']:08x}, max handles {f['max_handles']}, "
            f"max patterns {f['max_patterns']}; {len(f['handles'])} monitor(s) held: {hs}")


def main(argv=None, opener=open_control) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--index", type=int, default=0, help="adapter index (hci0 = 0)")
    ap.add_argument("action", choices=["features", "remove-all", "clear-when-powered"])
    ap.add_argument("--wait", type=float, default=20.0, help="clear-when-powered: seconds to wait for power")
    a = ap.parse_args(argv)
    if a.action == "clear-when-powered":
        try:
            sock = opener()
        except OSError as e:
            print(f"starlab-bluewatch: could not clear advertisement monitors (rc=2): {e}")
            return 0
        try:
            print(clear_when_powered(sock, a.index, a.wait))
        finally:
            sock.close()
        return 0
    try:
        sock = opener()
        try:
            if a.action == "features":
                print(f"hci{a.index}: {describe(features(sock, a.index))}")
                return 0
            before = features(sock, a.index)["handles"]
            after = remove_all(sock, a.index)
            print(f"hci{a.index}: removed {len(before)} advertisement monitor(s); now {describe(after)}")
            return 0 if not after["handles"] else 1
        finally:
            sock.close()
    except MgmtError as e:
        print(f"hci{a.index}: the kernel refused {e}", file=sys.stderr)
        return 1
    except (OSError, TimeoutError) as e:
        print(f"hci{a.index}: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
