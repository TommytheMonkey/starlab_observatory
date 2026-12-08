"""The Sub-GHz watch (aobs.subghz): the receive-only YARD Stick One client, burst detection, the store, the daemon with a
fake dongle, its API, Starlab's proxy and page, and the unit and setup."""
from __future__ import annotations

import datetime as dt
import json
import pathlib
import re
import struct
import subprocess
import threading
import time

import pytest
from fastapi import FastAPI

from aobs.subghz import bands, cc1111, config, control, daemon, detect, explain, store
from aobs.web import subghz_proxy
from test_piratewatch_proxy import _call, _serve, ui_auth

ROOT = pathlib.Path(__file__).resolve().parents[1]
TOKEN = "broker-token"
COOKIE = {"Cookie": "aobs_rf=good"}
WRITE = {**COOKIE, "X-AOBS-RF": "1"}
T0 = dt.datetime(2026, 12, 7, 12, 0, 30, tzinfo=dt.timezone.utc)


# ------------------------------------------------------------------ register math (rflib's formulas; values seen live)
def test_register_math_matches_the_dongle():
    f, fscal2 = cc1111.freq_regs(433.92e6)
    assert f == bytes([0x12, 0x14, 0x7A]) and fscal2 == 0x2A          # read back from the YS1 on 2026-12-07
    assert cc1111.freq_regs(315e6)[1] == 0x0A and cc1111.freq_regs(906.875e6)[1] == 0x2A
    assert cc1111.freq_regs(820e6)[1] == 0x0A
    assert abs(cc1111.freq_from_regs(f) - 433.9197e6) < 100
    e, m, baud = cc1111.drate_regs(4800)
    assert (e, m) == (7, 163) and abs(baud - 4795.07) < 0.01
    assert cc1111.chanbw_regs(203e3)[:2] == (1, 3) and round(cc1111.chanbw_regs(203e3)[2]) == 214286
    assert abs(cc1111.chanspc_regs(100e3)[2] - 99975.6) < 1                # rflib's specan step at 100 kHz
    with pytest.raises(ValueError):
        cc1111.freq_regs(370e6)                                            # between the CC1111's ranges
    with pytest.raises(ValueError):
        cc1111.chanspc_regs(500e3)
    assert cc1111.rssi_dbm(0x00) == -74 and cc1111.rssi_dbm(0xCC) == -26 - 74


# ------------------------------------------------------------------ receive only
class FakeDev:
    """A pyusb device that answers every command like the rfcat firmware (echo app/cmd), and records what was sent."""
    iSerialNumber = 3

    def __init__(self):
        self.sent: list[tuple[int, int, bytes]] = []
        self.out = bytearray()
        self.mem: dict[int, int] = {}

    def get_active_configuration(self):
        return object()

    def write(self, ep, data, timeout):
        data = bytes(data)
        app, cmd, n = struct.unpack_from("<BBH", data)
        body = data[4:4 + n]
        self.sent.append((app, cmd, body))
        reply = b""
        if (app, cmd) == (0xFF, 0x86):
            reply = b"YARDSTICKONE r0606\x00"
        elif (app, cmd) == (0xFF, 0x8E):
            reply = b"\x11"
        elif (app, cmd) == (0xFF, 0x80):
            cnt, addr = struct.unpack("<HH", body)
            reply = bytes(self.mem.get(addr + i, 0) for i in range(cnt))
        elif (app, cmd) == (0xFF, 0x81):
            addr = struct.unpack_from("<H", body)[0]
            for i, b in enumerate(body[2:]):
                self.mem[addr + i] = b
        elif (app, cmd) == (0x42, 0x40):
            # the firmware starts sweeping: one capped-gain frame, then a real one
            self.out += b"@" + bytes([0x43, 0x01]) + struct.pack("<H", 4) + bytes([0xE0] * 4)
            self.out += b"@" + bytes([0x43, 0x01]) + struct.pack("<H", 4) + bytes([0x40, 0x41, 0x42, 0x43])
        self.out += b"@" + bytes([app, cmd]) + struct.pack("<H", len(reply)) + reply
        return len(data)

    def read(self, ep, n, timeout):
        if not self.out:
            raise TimeoutError("Operation timed out")
        data, self.out = bytes(self.out[:n]), self.out[n:]
        return data


class FakeUsb:
    def __init__(self, dev):
        self.dev = dev
        outer = self

        class core:  # noqa: N801
            @staticmethod
            def find(find_all, idVendor, idProduct):                      # noqa: N803
                return [outer.dev] if outer.dev else []

        class util:  # noqa: N801
            @staticmethod
            def get_string(d, i):
                return "009a"

            claim_interface = release_interface = staticmethod(lambda d, i: None)
            dispose_resources = staticmethod(lambda d: None)

        self.core, self.util = core, util


def opened() -> tuple[cc1111.Dongle, FakeDev]:
    dev = FakeDev()
    d = cc1111.Dongle("009A", usb=FakeUsb(dev))
    d.open()
    return d, dev


def test_open_reads_the_dongle_and_zeroes_the_pa_table():
    d, dev = opened()
    assert (d.serial, d.build, d.partnum) == ("009a", "YARDSTICKONE r0606", 0x11)
    pa = [b for a, c, b in dev.sent if (a, c) == (0xFF, 0x81) and struct.unpack_from("<H", b)[0] == 0xDF27]
    assert pa == [struct.pack("<H", 0xDF27) + bytes(8)]
    assert (0xFF, 0x88, bytes([cc1111.RFST_SIDLE])) in dev.sent


def test_there_is_no_transmit_path():
    src = (ROOT / "src/aobs/subghz/cc1111.py").read_text()
    code = re.sub(r'""".*?"""', "", src, flags=re.S)
    assert not re.search(r"xmit|RFST_STX|FSTXON\s*=|setModeTX|0x0[23]\b.*NIC", code, re.I)
    for app, cmd in cc1111.ALLOWED_COMMANDS:
        assert (app, cmd) not in {(0x42, 0x02), (0x42, 0x0C), (0x42, 0x0D), (0xFF, 0x87), (0xFF, 0x8F)}
    assert cc1111.RX_SAFE_STROBES == {0x01, 0x02, 0x04}
    d, dev = opened()
    n = len(dev.sent)
    for bad in [lambda: d.call(0x42, 0x02, b"\x01\x02"),                  # NIC_XMIT
                lambda: d.call(0x42, 0x0C, b""),                          # NIC_LONG_XMIT
                lambda: d.call(0xFF, 0x87),                               # bootloader
                lambda: d._rfmode(0x03),                                  # RFMODE TX
                lambda: d.strobe(0x03), lambda: d.strobe(0x00),           # STX, FSTXON
                lambda: d.poke(0xDF2E, b"\xc0"),                          # PA_TABLE0
                lambda: d.poke(0xDF20, bytes(10)),                        # runs into the PA table
                lambda: d.poke(0xDF2F, b"\x00"),                          # IOCFG2
                lambda: d.poke(0x00D9, b"\x55"),                          # RFD
                lambda: d.poke(0xF000, b"\x00")]:
        with pytest.raises(cc1111.Refused):
            bad()
    assert len(dev.sent) == n                                             # nothing reached the dongle
    for path in ("src/aobs/subghz/control.py", "src/aobs/web/subghz_proxy.py", "src/aobs/web/subghz.html"):
        assert not re.search(r"/v1/subghz/(tx|transmit|send|replay|jam)", (ROOT / path).read_text(), re.I)


def test_framing_splits_and_garbage():
    d = cc1111.Dongle(usb=FakeUsb(None))
    msg = b"@" + bytes([0x42, 0x01]) + struct.pack("<H", 3) + b"abc"
    dbg = b"@" + bytes([0xFE, 0xF0]) + struct.pack("<H", 1) + b"x"
    d.feed(b"zz" + dbg + msg[:4])
    assert not d._mail.get((0x42, 0x01))
    d.feed(msg[4:])
    assert list(d._mail[(0x42, 0x01)]) == [b"abc"] and (0xFE, 0xF0) not in d._mail


def test_sweep_drops_the_capped_gain_frame_and_restores_gain():
    d, dev = opened()
    base, step = d.sweep_start(424e6, 160e3, 4)
    assert abs(base - 424e6) < 400 and abs(step - 160e3) < 1000
    assert d.sweep_frame(1.0) == [cc1111.rssi_dbm(x) for x in (0x40, 0x41, 0x42, 0x43)]   # not the 0xE0 frame
    d.sweep_stop()
    assert dev.mem[cc1111.AGCCTRL2] == cc1111.AGC_FULL[0]


def test_listen_config_is_raw_receive():
    d, dev = opened()
    got = d.configure_listen(cc1111.ListenConfig(433.92e6))
    m = dev.mem
    assert m[cc1111.MDMCFG2] & 0x77 == cc1111.MOD_OOK | cc1111.SYNC_NONE
    assert m[cc1111.PKTCTRL1] >> 5 == 0 and m[cc1111.PKTCTRL0] & 0x07 == 0 and m[cc1111.PKTLEN] == 48
    assert m[cc1111.FREND1] == 0x56 and m[cc1111.AGCCTRL2] == 0x03
    assert dev.sent[-1] == (0xFF, 0x88, bytes([cc1111.RFST_SRX])) and round(got["baud"]) == 4795


# ------------------------------------------------------------------ detection
def test_bursts_from_level_and_pulse_shape():
    det = detect.BurstDetector(ook=True, baud=4800, packet_s=0.08, squelch_db=8)
    # 2-sample pulses and 6-sample gaps at 4800 Bd: ~417 µs high, ~1250 µs gaps
    sig = bytes([0b11000000, 0b11000000, 0b11000000]) * 16
    out = []
    t = 0.0
    for i in range(30):
        t += 0.08
        data, lvl = (sig, -70.0) if 10 <= i < 14 else (b"\xff" * 48, -100.0)   # quiet: the slicer reads all ones
        out += det.feed(t, data, lvl)
    out += det.flush()
    assert len(out) == 1
    b = out[0]
    assert b["handups"] == 4 and b["rssi_max"] == -70.0 and abs(b["floor"] + 100) < 0.5
    assert b["shape"]["high_us"] == [417] and b["shape"]["gap_us"] == [1250] and b["shape"]["pulses"] > 50
    assert "pulses, high 417 µs" in b["summary"]


def test_lone_spikes_and_the_tuning_transient_are_not_bursts():
    det = detect.BurstDetector(ook=False, baud=38400, packet_s=0.05, squelch_db=8)
    levels = [-60, -100, -100] + [-100] * 20 + [-85] + [-100] * 10 + [-85] + [-100] * 10    # settle, then two spikes
    out = [b for i, lv in enumerate(levels) for b in det.feed(i * 0.05, b"\x00" * 8, lv)] + det.flush()
    assert out == [] and det.dropped == 2 and abs(det.floor + 100) < 0.5


def test_one_quiet_handup_is_bridged_and_long_carriers_are_cut():
    det = detect.BurstDetector(ook=False, baud=38400, packet_s=0.05, squelch_db=8)
    levels = [-100] * 15 + [-80, -100, -80] + [-100] * 5 + [-80] * 300
    out = []
    for i, lv in enumerate(levels):
        out += det.feed(i * 0.05, b"\x00" * 8, lv)
    assert out[0]["handups"] == 2 and out[0]["shape"] is None            # -80, quiet, -80 = one burst
    assert any(b["duration_s"] >= detect.MAX_BURST_S for b in out[1:])


# ------------------------------------------------------------------ config and store
def test_default_segments_and_presets_fit_the_chip():
    s = config.Settings().validate()
    for seg in s.segments:
        lo, step, n = config.segment_plan(seg)
        assert 2 <= n <= 255
    for p in config.PRESETS.values():
        c = config.listen_config(p)
        assert 16 <= c.packet_len <= 240
    with pytest.raises(ValueError):
        config.listen_config({"freq_mhz": 370, "modulation": "ook"})
    with pytest.raises(ValueError):
        config.listen_config({"freq_mhz": 433.92, "modulation": "ook", "baud": 200})
    with pytest.raises(ValueError):
        config.Settings(segments=[[300.5, 348, 100]]).validate()            # 476 channels


def test_control_json(tmp_path):
    s = config.Settings(data_dir=str(tmp_path))
    assert config.read_control(s)["mode"] == "both"
    config.write_control(s, mode="off", squelch_db=12.0)
    assert config.read_control(s)["mode"] == "off" and config.read_control(s)["squelch_db"] == 12.0
    (tmp_path / "control.json").write_text('{"mode": "jam", "preset": "custom"}')
    c = config.read_control(s)
    assert c["mode"] == "both" and c["preset"] == "433-ook"


def test_store_spectrum_and_bursts(tmp_path):
    st = store.Store(tmp_path / "x.sqlite3")
    for k in range(3):
        st.put_spectrum(T0 + dt.timedelta(minutes=k), 0, 300.5e6, 1e5, 2, [-100.0, -60.0 + k], [-101.0, -90.0])
    sp = st.spectrum(T0 - dt.timedelta(minutes=1), T0 + dt.timedelta(minutes=5))
    rows = sp["segments"][0]["rows"]
    assert len(rows) == 3 and store.dec(__import__("base64").b64decode(rows[-1][1])) == [-100.0, -58.0]
    summ = st.spectrum_summary(T0 - dt.timedelta(minutes=1), T0 + dt.timedelta(minutes=5))[0]
    assert summ["peak"] == [-100.0, -58.0] and summ["floor"] == [-101.0, -90.0]
    b = {"duration_s": 0.3, "handups": 4, "rssi_max": -70.0, "floor": -100.0, "ones": 0.2, "summary": "x",
         "shape": {"pulses": 3}, "bits": "c0c0"}
    bid = st.add_burst(T0, 433.92e6, "433-ook", "ook", 4795, b)
    assert st.burst(bid)["bits"] == "c0c0" and "bits" not in st.bursts(None, None)[0]
    assert st.burst_counts(T0 - dt.timedelta(hours=1)) == {"433-ook": 1}
    assert st.prune(T0 + dt.timedelta(days=40), 7, 30) == {"spectrum": 3, "bursts": 1}


# ------------------------------------------------------------------ the daemon, with a fake dongle
class FakeDongle:
    def __init__(self, levels=None):
        self.serial, self.build, self.partnum, self.dev = "009a", "YARDSTICKONE r0606", 0x11, object()
        self.levels = list(levels or [])
        self.opened = self.closed = 0
        self.mode = "idle"

    def open(self):
        self.opened += 1

    def close(self):
        self.closed += 1
        self.dev = None

    def idle(self):
        self.mode = "idle"

    def sweep_start(self, lo, step, n):
        self.n = n
        return lo, step

    def sweep_frame(self, timeout):
        return [-100.0] * (self.n - 1) + [-50.0]

    def sweep_stop(self):
        pass

    def configure_listen(self, c):
        return {"freq_hz": c.freq_hz, "baud": c.baud, "bandwidth_hz": c.bandwidth_hz, "deviation_hz": 0}

    def next_packet(self, timeout):
        return b"\x00" * 48

    def rssi(self):
        return self.levels.pop(0) if self.levels else -100.0


class Clock:
    def __init__(self, step=0.05):
        self.t, self.step = 0.0, step

    def __call__(self):
        self.t += self.step
        return self.t


def make_watch(tmp_path, fake, **kw):
    s = config.Settings(data_dir=str(tmp_path), **kw)
    st = store.Store(s.path("subghz.sqlite3"))
    w = daemon.Watch(s, st, dongle_factory=lambda: fake, clock=Clock(), now=lambda: T0)
    return s, st, w


def test_listen_phase_logs_a_burst(tmp_path):
    fake = FakeDongle([-100.0] * 40 + [-70.0] * 6 + [-100.0] * 200)
    s, st, w = make_watch(tmp_path, fake)
    w.dongle = fake
    w._listen_phase(config.read_control(s), seconds=8)
    bursts = st.bursts(None, None)
    assert len(bursts) == 1 and bursts[0]["preset"] == "433-ook" and bursts[0]["rssi_max"] == -70.0
    status = w.status()
    assert status["listen"]["floor"] == -100.0 and status["listen"]["bursts"] == 1


def test_sweep_phase_keeps_latest_and_minutes(tmp_path):
    fake = FakeDongle()
    s, st, w = make_watch(tmp_path, fake)
    w.dongle = fake
    w._sweep_phase(seconds=3)
    latest = w.status()["latest"]
    assert len(latest) == len(s.segments) and latest[0]["levels"][-1] == -50.0
    w._flush(force=True)
    assert len(st.spectrum(T0 - dt.timedelta(hours=1), T0 + dt.timedelta(hours=1))["segments"]) == len(s.segments)


def run_until(w, state, timeout=5.0):
    th = threading.Thread(target=w.run, daemon=True)
    th.start()
    end = time.monotonic() + timeout
    while time.monotonic() < end and w.status()["state"] != state:
        time.sleep(0.02)
    seen = w.status()
    w.stopping.set()
    th.join(5)
    return seen


def test_unplugged_is_a_quiet_state(tmp_path):
    s = config.Settings(data_dir=str(tmp_path), retry_s=0.1)
    st = store.Store(s.path("subghz.sqlite3"))

    def gone():
        raise cc1111.RadioError("no YARD Stick One on USB")

    w = daemon.Watch(s, st, dongle_factory=gone)
    seen = run_until(w, "unplugged")
    assert seen["state"] == "unplugged" and seen["dongle"] is None


def test_off_releases_the_dongle(tmp_path):
    fake = FakeDongle()
    s = config.Settings(data_dir=str(tmp_path))
    config.write_control(s, mode="off")
    st = store.Store(s.path("subghz.sqlite3"))
    w = daemon.Watch(s, st, dongle_factory=lambda: fake)
    assert run_until(w, "off")["state"] == "off" and fake.opened == 0


# ------------------------------------------------------------------ API and proxy
class Cfg:
    def __init__(self, sec):
        self.sec = sec

    def section(self, name):
        return dict(self.sec) if name == "subghz" else {}


@pytest.fixture
def stack(tmp_path):
    fake = FakeDongle()
    s, st, w = make_watch(tmp_path, fake, control_port=0)
    st.add_burst(T0, 433.92e6, "433-ook", "ook", 4795, {"duration_s": 0.3, "handups": 4, "rssi_max": -70.0,
                                                          "floor": -100.0, "ones": 0.2, "summary": "s", "shape": None,
                                                          "bits": "c0"})
    srv = control.ControlServer(s, TOKEN, w, st)
    srv.start()
    unit = tmp_path / "unit.service"
    unit.write_text("x")
    sec = {"url": f"http://127.0.0.1:{srv.port}", "unit": str(unit)}
    app = FastAPI()
    subghz_proxy.register(app, ui_auth, TOKEN, lambda: Cfg(sec), {"X-Page": "1"})
    port, server = _serve(app)
    yield _call(port), s, w, srv, sec, unit
    server.should_exit = True
    srv.stop()
    st.close()


def test_api_needs_the_token_and_validates(stack):
    call, s, w, srv, sec, unit = stack
    direct = _call(srv.port)
    assert direct("/v1/subghz")[0] == 401
    auth = {"Authorization": f"Bearer {TOKEN}"}
    code, body, _ = direct("/v1/subghz", headers=auth)
    assert code == 200 and body["receive_only"] is True and body["control"]["mode"] == "both"
    assert direct("/v1/subghz/mode", "POST", {"mode": "transmit"}, auth)[0] == 400
    assert direct("/v1/subghz/listen", "POST", {"preset": "custom", "custom": {"freq_mhz": 370}}, auth)[0] == 400
    assert direct("/v1/subghz/listen", "POST", {"squelch_db": 99}, auth)[0] == 400
    assert direct("/v1/subghz/bursts?range=2y", headers=auth)[0] == 400
    assert direct("/v1/subghz/bursts/999", headers=auth)[0] == 404
    w.changed.clear()
    code, body, _ = direct("/v1/subghz/listen", "POST", {"preset": "custom", "squelch_db": 10,
                                                          "custom": {"freq_mhz": 345, "modulation": "ook", "x": 1}}, auth)
    assert code == 200 and w.changed.is_set()
    assert body["control"]["preset"] == "custom" and body["control"]["custom"] == {"freq_mhz": 345, "modulation": "ook"}


def test_proxy(stack):
    call, s, w, srv, sec, unit = stack
    assert call("/v1/subghz")[0] == 401
    code, body, _ = call("/v1/subghz", headers=COOKIE)
    assert code == 200 and body["bursts_24h"] == {"433-ook": 1}
    code, body, _ = call("/v1/subghz/bursts?from=2026-12-07T11:00:00Z&to=2026-12-07T13:00:00Z", headers=COOKIE)
    assert code == 200 and len(body["bursts"]) == 1
    assert call(f"/v1/subghz/bursts/{body['bursts'][0]['id']}", headers=COOKIE)[1]["bits"] == "c0"
    assert call("/v1/subghz/../rfobs", headers=COOKIE)[0] == 404
    assert call("/v1/subghz/tx", "POST", {"x": 1}, WRITE)[0] == 404
    assert call("/v1/subghz/mode", "POST", {"mode": "off"}, COOKIE)[0] == 403         # needs X-AOBS-RF
    assert call("/v1/subghz/mode", "POST", {"mode": "off"}, WRITE)[1]["control"]["mode"] == "off"
    code, page, headers = call("/watches/subghz/waterfall")
    assert code == 200 and b"Sub-GHz" in page and headers["X-Page"] == "1"
    sec["url"] = "http://127.0.0.1:9"
    assert call("/v1/subghz/bursts", headers=COOKIE)[0] == 503
    unit.unlink()
    code, body, _ = call("/v1/subghz", headers=COOKIE)
    assert code == 404 and body["installed"] is False


def test_explanations_through_the_api_and_proxy(stack, monkeypatch):
    call, s, w, srv, sec, unit = stack
    seen = []
    monkeypatch.setattr(explain, "decode", lambda b: seen.append(b["id"]) or {"tool": "rtl_433", "ran": True,
                                                                               "decodes": [], "error": None})
    for k in range(40):
        w.store.put_spectrum(T0 + dt.timedelta(minutes=k), 0, 391.5e6, 150e3, 4, [-95, -70, -95, -95], [-96] * 4)
    code, body, _ = call("/v1/subghz/peaks?from=2026-12-07T11:00:00Z&to=2026-12-07T13:00:00Z", headers=COOKIE)
    assert code == 200 and len(body["peaks"]) == 1 and body["peaks"][0]["freq_hz"] == 391.65e6
    assert body["peaks"][0]["busy_share"] == 1.0 and body["peaks"][0]["kind"] == "constant"
    assert any(a["name"] == "433.92 MHz ISM" for a in call("/v1/subghz/bands", headers=COOKIE)[1]["allocations"])
    code, body, _ = call("/v1/subghz/bursts?from=2026-12-07T11:00:00Z&to=2026-12-07T13:00:00Z", headers=COOKIE)
    bid = body["bursts"][0]["id"]
    assert body["bursts"][0]["explain"]["band"]["name"] == "433.92 MHz ISM"
    assert call(f"/v1/subghz/bursts/{bid}", headers=COOKIE)[1]["explain"]["read_bytes"] == 29
    for _ in range(2):                                          # the second answer comes from the cache
        code, body, _ = call(f"/v1/subghz/bursts/{bid}/decode", headers=COOKIE)
        assert code == 200 and body["ran"] is True and body["id"] == bid
    assert seen == [bid]
    assert call("/v1/subghz/bursts/999/decode", headers=COOKIE)[0] == 404
    assert call(f"/v1/subghz/bursts/{bid}/decodex", headers=COOKIE)[0] == 404


def test_page_sidebar_and_deploy():
    page = (ROOT / "src/aobs/web/subghz.html").read_text()
    paths = set(re.findall(r"/v1/subghz(?:/[a-z]+)?", page))
    assert paths <= {"/v1/subghz", "/v1/subghz/mode", "/v1/subghz/listen", "/v1/subghz/summary", "/v1/subghz/spectrum",
                     "/v1/subghz/bursts", "/v1/subghz/peaks", "/v1/subghz/bands"}
    assert "What am I looking at?" in page and "/decode`" in page
    shell = (ROOT / "src/aobs/web/shell.js").read_text()
    assert 'key: "watches/subghz"' in shell and 'probe("/v1/subghz")' in shell
    assert "subghz_proxy.register(app, ui_auth, api_token" in (ROOT / "src/aobs/coordination/api.py").read_text()
    unit = (ROOT / "deploy/systemd/starlab-subghz.service").read_text()
    assert "User=tommy" in unit and "DevicePolicy=closed" in unit and "DeviceAllow=char-usb_device rw" in unit
    assert "PrivateDevices" not in unit and "ExecStart=/opt/starlab/venv/bin/python -m aobs.subghz run" in unit
    subprocess.run(["bash", "-n", str(ROOT / "deploy/subghz/setup-subghz.sh")], check=True)
    import tomllib
    conf = tomllib.loads((ROOT / "deploy/subghz/subghz.toml").read_text())["subghz"]
    config.Settings(**conf).validate()
    assert "pyusb" in (ROOT / "pyproject.toml").read_text()


# ------------------------------------------------------------------ plain English: bands, peaks, bursts, rtl_433
def test_allocations_narrowest_first():
    assert bands.allocations(433.92e6)[0]["name"] == "433.92 MHz ISM"
    assert [a["name"] for a in bands.allocations(433.92e6)][1] == "70 cm ham"
    assert bands.allocations(908.42e6)[0]["name"] == "Z-Wave 908.42"
    assert "key fobs" in bands.allocations(315e6)[0]["use"]
    assert bands.allocations(370e6) == []
    assert bands.on_clock_harmonic(312.0e6, 100e3) and bands.on_clock_harmonic(420.03e6, 150e3)
    assert not bands.on_clock_harmonic(816.13e6, 300e3) and not bands.on_clock_harmonic(315e6, 100e3)


def spectrum_minutes(n_minutes, lo=300.5e6, step=100e3, n=200, extra=lambda k, levels: None):
    rows = []
    for k in range(n_minutes):
        peak = [-95.0] * n
        extra(k, peak)
        rows.append({"seg": 0, "lo_hz": lo, "step_hz": step, "n": n, "peak": peak, "mean": [-96.0] * n})
    return rows


def test_find_peaks_labels_spurs_constants_and_devices():
    def extra(k, peak):
        peak[115] = -70.0                       # 312.0 MHz, every minute: on a 12 MHz multiple
        peak[50] = -72.0                        # 305.5 MHz, every minute
        if k % 5 == 0:
            peak[145] = -60.0                   # 315.0 MHz, a fifth of the minutes
        for b in range(170, 190):
            peak[b] = -80.0                     # 317.5-319.4 MHz, a wide hump, every minute
    got = {round(p["freq_hz"] / 1e6, 2): p for p in bands.find_peaks(spectrum_minutes(60, extra=extra))}
    assert got[312.0]["kind"] == "spur" and "spur" in got[312.0]["label"]
    assert got[305.5]["kind"] == "constant" and got[305.5]["label"].startswith("Always there")
    assert got[315.0]["kind"] == "sometimes" and got[315.0]["busy_share"] == 0.2
    assert got[315.0]["label"].startswith("Probably car key fobs") and got[315.0]["over_floor_db"] == 36.0
    hump = [p for p in got.values() if 317.5 <= p["freq_hz"] / 1e6 <= 319.4]
    assert len(hump) == 1 and hump[0]["kind"] == "constant" and "broadband" in hump[0]["label"]
    assert len(got) == 4
    assert bands.find_peaks(spectrum_minutes(60)) == []
    few = bands.find_peaks(spectrum_minutes(10, extra=lambda k, p: p.__setitem__(50, -60.0)))
    assert few[0]["kind"] != "constant"                       # 10 minutes are too few to call it "always"


def test_describe_a_burst():
    b = {"freq_hz": 433.92e6, "modulation": "ook", "baud": 4795.07, "handups": 3, "ones": 0.93,
         "shape": {"pulses": 3, "high_us": [834, 2920, 33368], "gap_us": [209], "sample_us": 209}}
    x = explain.describe(b)
    assert x["headline"] == "Unknown, 3 pulses" and x["band"]["name"] == "433.92 MHz ISM"
    assert x["pulses"] == "most common on-times 834 µs, 2.9 ms, 33.4 ms; gaps 209 µs"
    assert any("93 %" in n for n in x["notes"]) and any("209 µs" in n for n in x["notes"])
    assert any("3 reads of 48 ms" in n for n in x["notes"]) and x["read_bytes"] == 29
    fsk = explain.describe({**b, "modulation": "2fsk", "baud": 38400, "shape": None, "ones": 0.5, "freq_hz": 915e6})
    assert fsk["headline"] == "Unknown, 2FSK signal" and fsk["band"]["name"] == "Utility meters"
    assert explain.read_bytes(38400) == 240 and explain.read_bytes(600) == 16


def test_pulse_data_for_rtl_433():
    text = explain.pulse_data("0f0f00", 1e6 / 200, 433.92e6)      # 200 µs a sample
    assert text.splitlines() == [";pulse data", ";version 1", ";timescale 1us", ";freq1 433920000",
                                 "800 800", "800 1600", ";end"]
    assert explain.pulse_data("0f0f", 1e6 / 200, 433.92e6).splitlines()[-2] == "800 10000"
    assert explain.pulse_data("0000", 4800, 433.92e6) is None


def test_decode_runs_rtl_433_on_a_file(tmp_path):
    fake = tmp_path / "rtl_433"
    fake.write_text("""#!/bin/sh
# args: -F json -r FILE
head -1 "$4" | grep -q '^;pulse data' || exit 3
echo 'rtl_433 banner'
echo '{"time": "x", "model": "Acurite-606TX", "id": 23, "channel": 1, "temperature_C": 17.2, "mic": "CHECKSUM"}'
""")
    fake.chmod(0o755)
    b = {"modulation": "ook", "bits": "0f0f00", "baud": 5000.0, "freq_hz": 433.92e6}
    r = explain.decode(b, binary=str(fake))
    assert r["ran"] and r["error"] is None and len(r["decodes"]) == 1
    d = r["decodes"][0]
    assert d["key"] == "Acurite-606TX:23:1" and d["fields"]["temperature_C"] == 17.2 and "time" not in d["fields"]
    assert explain.decode(b, binary=str(tmp_path / "missing"))["error"].startswith("rtl_433 is not installed")
    assert "OOK" in explain.decode({**b, "modulation": "2fsk"}, binary=str(fake))["error"]
    assert explain.decode({**b, "bits": "00"}, binary=str(fake))["error"] == "No pulses to decode."
    fake.write_text("#!/bin/sh\necho 'usb_open error' >&2\nexit 1\n")
    assert explain.decode(b, binary=str(fake))["error"] == "usb_open error"
    assert explain.device_key({"model": "SCMplus", "id": 5}) == "SCMplus:5"
