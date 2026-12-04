"""deploy/bluewatch/adv_monitors.py: the kernel's advertisement monitors over the management socket."""
import importlib.util
import pathlib
import socket
import struct

import pytest

D = pathlib.Path(__file__).resolve().parents[1] / "deploy" / "bluewatch"
spec = importlib.util.spec_from_file_location("adv_monitors", D / "adv_monitors.py")
am = importlib.util.module_from_spec(spec)
spec.loader.exec_module(am)


def features_reply(handles, index=0, max_handles=32, max_patterns=16):
    p = struct.pack("<IIHBH", 1, 1, max_handles, max_patterns, len(handles)) + struct.pack(f"<{len(handles)}H", *handles)
    return struct.pack("<HHH", am.EV_CMD_COMPLETE, index, 3 + len(p)) + struct.pack("<HB", 0x0051, 0) + p


class FakeKernel:
    """A socketpair end standing in for HCI_CHANNEL_CONTROL; the other end plays the kernel."""
    def __init__(self, handles, remove_status=0, deny=False):
        self.app, self.k = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        self.handles, self.remove_status, self.deny, self.sent = list(handles), remove_status, deny, []

    def serve(self):
        while True:
            try:
                data = self.k.recv(1024)
            except OSError:
                return
            if not data:
                return
            op, idx, ln = struct.unpack_from("<HHH", data)
            self.sent.append((op, idx, data[6:6 + ln]))
            # unrelated traffic first, as on a live adapter
            self.k.send(struct.pack("<HHH", 0x0012, idx, 4) + b"\0" * 4)
            if self.deny:
                self.k.send(struct.pack("<HHH", am.EV_CMD_STATUS, idx, 3) + struct.pack("<HB", op, 0x14))
            elif op == am.OP_READ_ADV_MONITOR_FEATURES:
                self.k.send(features_reply(self.handles, idx))
            elif op == am.OP_REMOVE_ADV_MONITOR:
                if self.remove_status:
                    self.k.send(struct.pack("<HHH", am.EV_CMD_STATUS, idx, 3) + struct.pack("<HB", op, self.remove_status))
                else:
                    if struct.unpack("<H", data[6:8])[0] == 0:
                        self.handles = []
                    self.k.send(struct.pack("<HHH", am.EV_CMD_COMPLETE, idx, 5) + struct.pack("<HBH", op, 0, 0))


def run(kernel, argv, capsys):
    import threading
    threading.Thread(target=kernel.serve, daemon=True).start()
    rc = am.main(argv, opener=lambda: kernel.app)
    kernel.k.close()
    return rc, capsys.readouterr()


def test_parse_features_as_seen_on_observatory():
    # what btmgmt's interactive shell showed on 2026-12-04: 32 handles, 16 patterns, 10 held (0x0002-0x000b)
    f = am.parse_features(features_reply(list(range(2, 12)))[9:])
    assert f["max_handles"] == 32 and f["max_patterns"] == 16 and f["handles"] == list(range(2, 12))


def test_features_is_read_only(capsys):
    k = FakeKernel(range(2, 12))
    rc, out = run(k, ["features"], capsys)
    assert rc == 0 and [op for op, _, _ in k.sent] == [am.OP_READ_ADV_MONITOR_FEATURES]
    assert "max handles 32, max patterns 16; 10 monitor(s) held: 0x0002" in out.out


def test_remove_all_uses_handle_zero_and_reads_back(capsys):
    k = FakeKernel(range(2, 12))
    rc, out = run(k, ["remove-all"], capsys)
    assert rc == 0
    assert k.sent == [(am.OP_READ_ADV_MONITOR_FEATURES, 0, b""), (am.OP_REMOVE_ADV_MONITOR, 0, b"\0\0"),
                      (am.OP_READ_ADV_MONITOR_FEATURES, 0, b"")]
    assert "removed 10 advertisement monitor(s); now" in out.out and "0 monitor(s) held: none" in out.out


def test_remove_all_failing_like_bluetoothd_at_start_is_exit_1(capsys):
    rc, out = run(FakeKernel(range(2, 12), remove_status=0x03), ["remove-all"], capsys)
    assert rc == 1 and "Failed (0x03)" in out.err


def test_without_root_the_kernel_says_permission_denied(capsys):
    rc, out = run(FakeKernel([], deny=True), ["features"], capsys)
    assert rc == 1 and "Permission Denied (0x14)" in out.err


def test_no_answer_is_exit_2(monkeypatch, capsys):
    a, b = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
    def silent(*a, **k):
        raise TimeoutError("no answer to command 0x0051 within 5s")
    monkeypatch.setattr(am, "command", silent)
    assert am.main(["features"], opener=lambda: a) == 2 and "no answer" in capsys.readouterr().err


def test_only_monitor_and_read_info_commands_are_ever_sent():
    src = (D / "adv_monitors.py").read_text()
    ops = {int(x, 16) for x in __import__("re").findall(r"^OP_\w+ = (0x[0-9A-Fa-f]{4})", src, __import__("re").M)}
    assert ops == {0x0004, 0x0051, 0x0053}      # read info, read monitor features, remove monitor: nothing else


def info_reply(powered, index=0):
    p = b"\x06\x05\x04\x03\x02\x01" + b"\x0c" + struct.pack("<H", 2) + struct.pack("<II", 0x1FFFF, int(powered)) + b"\0" * 252
    return struct.pack("<HHH", am.EV_CMD_COMPLETE, index, 3 + len(p)) + struct.pack("<HB", am.OP_READ_INFO, 0) + p


class Scripted:
    """Answers each command from a queue of replies, per opcode."""
    def __init__(self, replies):
        self.replies, self.sent, self.buf = replies, [], []

    def send(self, data):
        op = struct.unpack_from("<H", data)[0]
        self.sent.append(op)
        self.buf.append(self.replies[op].pop(0))

    def recv(self, n):
        return self.buf.pop(0)

    def fileno(self):
        return -1


@pytest.fixture
def no_select(monkeypatch):
    monkeypatch.setattr(am.select, "select", lambda r, w, x, t: (r, [], []))


def test_clear_when_powered_waits_for_power_then_clears(no_select):
    sock = Scripted({am.OP_READ_INFO: [info_reply(False), info_reply(False), info_reply(True)],
                     am.OP_READ_ADV_MONITOR_FEATURES: [features_reply(list(range(2, 12)))[0:], features_reply([])],
                     am.OP_REMOVE_ADV_MONITOR: [struct.pack("<HHH", 1, 0, 5) + struct.pack("<HBH", am.OP_REMOVE_ADV_MONITOR, 0, 0)]})
    slept = []
    line = am.clear_when_powered(sock, 0, 20, sleep=slept.append)
    assert slept == [0.5, 0.5]
    assert sock.sent == [4, 4, 4, 0x51, 0x53, 0x51]
    assert line.startswith("starlab-bluewatch: cleared advertisement monitors") and "(rc=0)" in line and "removed 10" in line


def test_clear_when_never_powered_gives_up_without_removing(no_select):
    sock = Scripted({am.OP_READ_INFO: [info_reply(False)] * 10})
    line = am.clear_when_powered(sock, 0, 1, sleep=lambda s: None)
    assert "not powered after 1s" in line and am.OP_REMOVE_ADV_MONITOR not in sock.sent


def test_clear_when_powered_reports_a_refusal(no_select):
    sock = Scripted({am.OP_READ_INFO: [info_reply(True)],
                     am.OP_READ_ADV_MONITOR_FEATURES: [struct.pack("<HHH", 2, 0, 3) + struct.pack("<HB", 0x51, 0x14)]})
    line = am.clear_when_powered(sock, 0, 1, sleep=lambda s: None)
    assert "could not clear" in line and "(rc=1)" in line and "Permission Denied" in line


def test_clear_when_powered_always_exits_0(capsys):
    def broken():
        raise PermissionError(1, "Operation not permitted")
    assert am.main(["clear-when-powered"], opener=broken) == 0
    assert "could not clear advertisement monitors (rc=2)" in capsys.readouterr().out
