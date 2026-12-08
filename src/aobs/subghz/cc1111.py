"""A receive-only client for the YARD Stick One (TI CC1111, rfcat firmware), over pyusb.

Speaks the rfcat firmware's EP5 protocol (rflib's chipcon_usb/chipcon_nic, rfcat 2.0.1), but only the part a receiver
needs: read memory, write the radio's receive registers, switch between RX and IDLE, run the firmware's RSSI sweep, and
read the packets it hands up. There is no transmit in here: the firmware's NIC transmit commands are not defined, the
radio can only be put in RX, IDLE or calibrate, and writes are refused outside the receive-path registers (the PA table,
the GPIO config and the RF data register included). The PA table is zeroed when the dongle is opened, so even a
firmware fault could not put power on the antenna. tests/test_subghz.py holds these properties.

Messages: host -> dongle  app(1) cmd(1) len(2, LE) payload;  dongle -> host  '@' app cmd len(2, LE) payload.
"""
from __future__ import annotations

import logging
import struct
import time
from collections import deque
from dataclasses import dataclass
from typing import Any, Callable

LOG = logging.getLogger("aobs.subghz.cc1111")

VENDOR, PRODUCT = 0x1D50, 0x605B           # Great Scott Gadgets YARD Stick One (rfcat firmware)
XTAL_MHZ = 24                              # CC1111
EP_OUT, EP_IN = 0x05, 0x85
USB_CHUNK = 64

APP_SYSTEM, APP_NIC, APP_SPECAN, APP_DEBUG = 0xFF, 0x42, 0x43, 0xFE
SYS_PEEK, SYS_POKE, SYS_PING, SYS_RFMODE, SYS_BUILDTYPE, SYS_PARTNUM = 0x80, 0x81, 0x82, 0x88, 0x86, 0x8E
NIC_RECV = 0x01                            # dongle -> host only: a received packet
SPECAN_START, SPECAN_STOP, SPECAN_QUEUE = 0x40, 0x41, 0x01

# The only (app, cmd) pairs this client ever sends.
ALLOWED_COMMANDS = frozenset({(APP_SYSTEM, SYS_PEEK), (APP_SYSTEM, SYS_POKE), (APP_SYSTEM, SYS_PING),
                              (APP_SYSTEM, SYS_RFMODE), (APP_SYSTEM, SYS_BUILDTYPE), (APP_SYSTEM, SYS_PARTNUM),
                              (APP_NIC, SPECAN_START), (APP_NIC, SPECAN_STOP)})

# Radio strobes (RFST) and states.
RFST_SCAL, RFST_SRX, RFST_SIDLE = 0x01, 0x02, 0x04
RX_SAFE_STROBES = frozenset({RFST_SCAL, RFST_SRX, RFST_SIDLE})       # never STX (0x03) or FSTXON (0x00)
MARC_IDLE, MARC_RX = 0x01, 0x0D

# Radio registers (XDATA).
SYNC1, SYNC0, PKTLEN, PKTCTRL1, PKTCTRL0, ADDR, CHANNR = 0xDF00, 0xDF01, 0xDF02, 0xDF03, 0xDF04, 0xDF05, 0xDF06
FSCTRL1, FSCTRL0, FREQ2, FREQ1, FREQ0 = 0xDF07, 0xDF08, 0xDF09, 0xDF0A, 0xDF0B
MDMCFG4, MDMCFG3, MDMCFG2, MDMCFG1, MDMCFG0, DEVIATN = 0xDF0C, 0xDF0D, 0xDF0E, 0xDF0F, 0xDF10, 0xDF11
AGCCTRL2, AGCCTRL1, AGCCTRL0, FREND1, FREND0 = 0xDF17, 0xDF18, 0xDF19, 0xDF1A, 0xDF1B
FSCAL3, FSCAL2, FSCAL1, FSCAL0, TEST2, TEST1, TEST0 = 0xDF1C, 0xDF1D, 0xDF1E, 0xDF1F, 0xDF23, 0xDF24, 0xDF25
PA_TABLE = range(0xDF27, 0xDF2F)            # PA_TABLE7..PA_TABLE0
RSSI, MARCSTATE, X_RFST = 0xDF3A, 0xDF3B, 0xDFE1
RADIO_CONFIG, RADIO_CONFIG_LEN = 0xDF00, 0x3E

# Writable: the receive path, SYNC1 (0xDF00) to TEST0 (0xDF25). Not the PA table (0xDF27-0xDF2E, zeros only), the GPIO
# config (IOCFG*), the RF data register (RFD, SFR 0xD9) or anything else in memory.
RX_REGISTERS = range(0xDF00, 0xDF26)

MOD_2FSK, MOD_GFSK, MOD_OOK, MOD_MSK = 0x00, 0x10, 0x30, 0x70
MODULATIONS = {"2fsk": MOD_2FSK, "gfsk": MOD_GFSK, "ook": MOD_OOK, "msk": MOD_MSK}
SYNC_NONE = 0                               # no preamble/sync: the radio hands up a continuous raw bit stream

# The CC1111's tuning ranges, and the VCO edges rflib uses to pick FSCAL2.
BANDS_HZ = ((300_000_000, 348_000_000), (391_000_000, 464_000_000), (782_000_000, 928_000_000))
FREQ_EDGE_400, FREQ_EDGE_900 = 369_000_000, 615_000_000
FREQ_MID_300, FREQ_MID_400, FREQ_MID_900 = 318_000_000, 424_000_000, 848_000_000
# AGCCTRL2/1/0 with the full gain range (TI's defaults). The firmware's RSSI sweep sets AGCCTRL2 to 0xC3 (top DVGA
# gains off) and leaves it there: the YS1 then reads a flat -81 to -85 dBm floor everywhere. Measured 2026-12-07.
AGC_FULL = (0x03, 0x40, 0x91)
RSSI_OFFSET_DB = 74                         # CC1111 datasheet: dBm = RSSI(signed)/2 - offset (approximate)


class RadioError(Exception):
    """The dongle is missing, went away, or did not answer."""


class Refused(Exception):
    """A request that would leave the receive path (transmit, PA, GPIO, anything else). A bug if it ever fires."""


# ------------------------------------------------------------------ register math (rflib's formulas, 24 MHz crystal)
def in_band(hz: float) -> bool:
    return any(lo <= hz <= hi for lo, hi in BANDS_HZ)


def freq_regs(hz: float) -> tuple[bytes, int]:
    """FREQ2/1/0 and FSCAL2 (VCO selection) for a carrier frequency."""
    if not in_band(hz):
        raise ValueError(f"{hz / 1e6:.3f} MHz is outside the CC1111's ranges (300-348, 391-464, 782-928 MHz)")
    num = int(hz * (0x10000 / 1e6) / XTAL_MHZ)
    low_vco = FREQ_EDGE_900 < hz < FREQ_MID_900 or FREQ_EDGE_400 < hz < FREQ_MID_400 or hz < FREQ_MID_300
    return struct.pack("3B", num >> 16, (num >> 8) & 0xFF, num & 0xFF), 0x0A if low_vco else 0x2A


def freq_from_regs(b: bytes) -> float:
    return ((b[0] << 16) | (b[1] << 8) | b[2]) * XTAL_MHZ * 1e6 / 0x10000


def chanspc_regs(hz: float) -> tuple[int, int, float]:
    """(exponent, mantissa, actual Hz) for the channel spacing; 25-374 kHz."""
    for e in range(4):
        m = int((hz * 2 ** 18 / (1e6 * XTAL_MHZ * 2 ** e)) - 256 + .5)
        if 0 <= m < 256:
            return e, m, 1e6 * XTAL_MHZ / 2 ** 18 * (256 + m) * 2 ** e
    raise ValueError(f"channel spacing {hz / 1e3:.1f} kHz is outside 25-374 kHz")


def chanbw_regs(hz: float) -> tuple[int, int, float]:
    """(exponent, mantissa, actual Hz) for the receive filter bandwidth; 58-812 kHz."""
    for e in range(4):
        m = int((XTAL_MHZ * 1e6 / (hz * 2 ** e * 8.0)) - 4 + .5)
        if 0 <= m < 4:
            return e, m, 1e6 * XTAL_MHZ / (8.0 * (4 + m) * 2 ** e)
    raise ValueError(f"filter bandwidth {hz / 1e3:.0f} kHz is outside 58-812 kHz")


def drate_regs(baud: float) -> tuple[int, int, float]:
    """(exponent, mantissa, actual baud) for the data rate; 0.6-500 kBaud."""
    for e in range(16):
        m = int((baud * 2 ** 28 / (2 ** e * XTAL_MHZ * 1e6)) - 256 + .5)
        if 0 <= m < 256:
            return e, m, 1e6 * XTAL_MHZ * (256 + m) * 2 ** e / 2 ** 28
    raise ValueError(f"data rate {baud:.0f} Bd is outside 600-500000 Bd")


def deviation_regs(hz: float) -> tuple[int, int, float]:
    """(exponent, mantissa, actual Hz) for the FSK deviation; 1.6-380 kHz."""
    for e in range(8):
        m = int((hz * 2 ** 17 / (2 ** e * XTAL_MHZ * 1e6)) - 8 + .5)
        if 0 <= m < 8:
            return e, m, 1e6 * XTAL_MHZ * (8 + m) * 2 ** e / 2 ** 17
    raise ValueError(f"deviation {hz / 1e3:.1f} kHz is outside 1.6-380 kHz")


def rssi_dbm(raw: int) -> float:
    """The RSSI register (two's complement, half-dB steps) as approximate dBm."""
    s = raw - 256 if raw > 127 else raw
    return s / 2 - RSSI_OFFSET_DB


# ------------------------------------------------------------------ the dongle
@dataclass
class ListenConfig:
    freq_hz: float
    modulation: str = "ook"                 # ook | 2fsk | gfsk | msk
    baud: float = 4800                      # the bit-sampling rate for raw OOK; the symbol rate for FSK
    bandwidth_hz: float = 203_000
    deviation_hz: float = 20_000            # FSK only
    packet_len: int = 48                    # bytes per hand-up: 48 B at 4.8 kBd = 80 ms of samples


class Dongle:
    """One YARD Stick One, opened by its USB serial (or the first one when serial is empty).

    `usb` is the pyusb module (injected for tests); `clock` is time.monotonic. Not thread-safe: the daemon drives it from
    one thread."""

    def __init__(self, serial: str = "", usb: Any = None, clock: Callable[[], float] = time.monotonic):
        self.serial_wanted = serial.strip()
        self._usb = usb
        self._clock = clock
        self.dev: Any = None
        self.serial = ""
        self.build = ""
        self.partnum = 0
        self._buf = bytearray()
        self._mail: dict[tuple[int, int], deque[bytes]] = {}
        self.mode = "closed"                 # closed | idle | rx | sweep

    # ------------------------------------------------ USB
    def _usb_mod(self) -> Any:
        if self._usb is None:
            import usb.core  # noqa: F401 - pyusb
            import usb.util  # noqa: F401
            import usb as _usb
            self._usb = _usb
        return self._usb

    def open(self) -> None:
        usb = self._usb_mod()
        devs = list(usb.core.find(find_all=True, idVendor=VENDOR, idProduct=PRODUCT) or [])
        if not devs:
            raise RadioError("no YARD Stick One on USB")
        chosen = None
        for d in devs:
            try:
                sn = usb.util.get_string(d, d.iSerialNumber) or ""
            except Exception:  # noqa: BLE001 - a busy or half-enumerated device
                sn = ""
            if not self.serial_wanted or sn.strip().lower() == self.serial_wanted.lower():
                chosen, self.serial = d, sn.strip()
                break
        if chosen is None:
            raise RadioError(f"no YARD Stick One with serial {self.serial_wanted} (found {len(devs)} other)")
        try:                       # like rflib: never re-set an active configuration (it resets the endpoints)
            chosen.get_active_configuration()
        except Exception:  # noqa: BLE001 - unconfigured
            chosen.set_configuration()
        try:
            usb.util.claim_interface(chosen, 0)
        except Exception as exc:  # noqa: BLE001
            raise RadioError(f"cannot claim the YARD Stick One: {exc}") from exc
        self.dev = chosen
        self._buf.clear()
        self._mail.clear()
        self.drain(0.3)                                       # old packets from a previous owner
        self.build = self.call(APP_SYSTEM, SYS_BUILDTYPE).rstrip(b"\x00").decode("ascii", "replace")
        self.partnum = self.call(APP_SYSTEM, SYS_PARTNUM)[0]
        self.idle()
        self._poke_pa_zero()
        self.mode = "idle"
        LOG.info("opened YARD Stick One %s (%s, part 0x%02x)", self.serial or "?", self.build, self.partnum)

    def close(self) -> None:
        if self.dev is None:
            return
        try:
            self.idle()
        except Exception:  # noqa: BLE001 - it may already be gone
            pass
        try:
            usb = self._usb_mod()
            usb.util.release_interface(self.dev, 0)
            usb.util.dispose_resources(self.dev)
        except Exception:  # noqa: BLE001
            pass
        self.dev = None
        self.mode = "closed"

    def _write(self, data: bytes) -> None:
        for i in range(0, len(data), USB_CHUNK):
            chunk = data[i:i + USB_CHUNK]
            try:
                n = self.dev.write(EP_OUT, chunk, 1000)
            except Exception as exc:  # noqa: BLE001
                raise RadioError(f"USB write failed: {exc}") from exc
            if n != len(chunk):
                raise RadioError("short USB write")

    def _read_once(self, timeout_ms: int) -> None:
        try:
            data = bytes(self.dev.read(EP_IN, 512, timeout_ms))
        except Exception as exc:  # noqa: BLE001
            s = str(exc).lower()
            if "timed out" in s or "timeout" in s or getattr(exc, "errno", None) == 110:
                return
            raise RadioError(f"USB read failed: {exc}") from exc
        self.feed(data)

    def feed(self, data: bytes) -> None:
        """Parse raw EP5 bytes into the mailboxes (public for tests)."""
        self._buf += data
        while True:
            at = self._buf.find(b"@")
            if at < 0:
                self._buf.clear()
                return
            if at:
                del self._buf[:at]
            if len(self._buf) < 5:
                return
            app, cmd = self._buf[1], self._buf[2]
            n = struct.unpack_from("<H", self._buf, 3)[0]
            if len(self._buf) < 5 + n:
                return
            payload = bytes(self._buf[5:5 + n])
            del self._buf[:5 + n]
            if app == APP_DEBUG:
                continue
            box = self._mail.setdefault((app, cmd), deque(maxlen=4096))
            box.append(payload)

    def take(self, app: int, cmd: int, timeout: float) -> bytes | None:
        """The next message for (app, cmd), reading USB until it comes or `timeout` seconds pass."""
        end = self._clock() + timeout
        while True:
            box = self._mail.get((app, cmd))
            if box:
                return box.popleft()
            left = end - self._clock()
            if left <= 0:
                return None
            self._read_once(max(5, min(100, int(left * 1000))))

    def drain(self, seconds: float) -> None:
        end = self._clock() + seconds
        while self._clock() < end:
            self._read_once(50)
        self._mail.clear()

    def call(self, app: int, cmd: int, payload: bytes = b"", timeout: float = 2.0) -> bytes:
        if (app, cmd) not in ALLOWED_COMMANDS:
            raise Refused(f"command {app:#04x}/{cmd:#04x} is not a receive command")
        if self.dev is None:
            raise RadioError("the YARD Stick One is not open")
        self._write(struct.pack("<BBH", app, cmd, len(payload)) + payload)
        r = self.take(app, cmd, timeout)
        if r is None:
            raise RadioError(f"no answer to {app:#04x}/{cmd:#04x}")
        return r

    # ------------------------------------------------ memory
    def peek(self, addr: int, n: int = 1) -> bytes:
        return self.call(APP_SYSTEM, SYS_PEEK, struct.pack("<HH", n, addr))

    def poke(self, addr: int, data: bytes) -> None:
        check_poke(addr, data)
        self.call(APP_SYSTEM, SYS_POKE, struct.pack("<H", addr) + data)

    def _poke_pa_zero(self) -> None:
        self.call(APP_SYSTEM, SYS_POKE, struct.pack("<H", PA_TABLE.start) + bytes(len(PA_TABLE)))

    def rssi(self) -> float:
        return rssi_dbm(self.peek(RSSI)[0])

    def marcstate(self) -> int:
        return self.peek(MARCSTATE)[0] & 0x1F

    # ------------------------------------------------ radio state
    def _rfmode(self, strobe: int) -> None:
        if strobe not in (RFST_SRX, RFST_SIDLE):
            raise Refused("the radio can only be put in RX or IDLE")
        self.call(APP_SYSTEM, SYS_RFMODE, bytes([strobe]))

    def idle(self) -> None:
        self._rfmode(RFST_SIDLE)
        self.mode = "idle" if self.dev is not None else self.mode

    def rx(self) -> None:
        self._rfmode(RFST_SRX)
        self.mode = "rx"

    def strobe(self, s: int) -> None:
        self.poke(X_RFST, bytes([s]))

    # ------------------------------------------------ receive setup
    def tune(self, hz: float) -> None:
        f, fscal2 = freq_regs(hz)
        self.poke(FREQ2, f)
        self.poke(FSCAL2, bytes([fscal2]))

    def configure_listen(self, c: ListenConfig) -> dict[str, float]:
        """Raw receive: no preamble/sync or CRC, fixed packets, preamble quality 0 (lowball level 0). Returns the
        values the registers actually give."""
        if c.modulation not in MODULATIONS:
            raise ValueError(f"modulation must be one of {', '.join(MODULATIONS)}")
        if not 8 <= c.packet_len <= 255:
            raise ValueError("packet_len must be 8-255")
        self.idle()
        cur = self.peek(RADIO_CONFIG, RADIO_CONFIG_LEN)
        reg = lambda a: cur[a - RADIO_CONFIG]                         # noqa: E731
        self.tune(c.freq_hz)
        de, dm, baud = drate_regs(c.baud)
        be, bm, bw = chanbw_regs(c.bandwidth_hz)
        self.poke(MDMCFG4, bytes([(be << 6) | (bm << 4) | de]))
        self.poke(MDMCFG3, bytes([dm]))
        mdm2 = (reg(MDMCFG2) & ~0x7F & 0xFF) | MODULATIONS[c.modulation] | SYNC_NONE     # Manchester off
        self.poke(MDMCFG2, bytes([mdm2]))
        dev = 0.0
        if c.modulation != "ook":
            ve, vm, dev = deviation_regs(c.deviation_hz)
            self.poke(DEVIATN, bytes([(ve << 4) | vm]))
        self._front_end(bw)
        self.poke(AGCCTRL2, bytes([AGC_FULL[0]]))                      # see AGC_FULL
        self.poke(AGCCTRL1, bytes([AGC_FULL[1]]))
        self.poke(AGCCTRL0, bytes([AGC_FULL[2]]))
        self.poke(PKTCTRL1, bytes([reg(PKTCTRL1) & 0x18]))            # PQT 0, no status append, no address check
        self.poke(PKTCTRL0, bytes([reg(PKTCTRL0) & 0x30]))            # fixed length, no CRC, no whitening
        self.poke(PKTLEN, bytes([c.packet_len]))
        self.poke(CHANNR, b"\x00")
        self.strobe(RFST_SCAL)
        self.rx()
        return {"freq_hz": freq_from_regs(freq_regs(c.freq_hz)[0]), "baud": baud, "bandwidth_hz": bw,
                "deviation_hz": dev}

    def _front_end(self, bw: float) -> None:
        # TI's SmartRF values: FREND1 0x56 and TEST2/1 0x81/0x35 up to 325 kHz, 0xB6 and 0x88/0x31 above. (rfcat 3's
        # FREND1 0xB6 from 102 kHz lifted the YS1's RSSI floor ~18 dB and flattened it: measured 2026-12-07.)
        wide = bw > 325e3
        self.poke(FREND1, bytes([0xB6 if wide else 0x56]))
        self.poke(TEST2, bytes([0x88 if wide else 0x81]))
        self.poke(TEST1, bytes([0x31 if wide else 0x35]))

    def next_packet(self, timeout: float) -> bytes | None:
        return self.take(APP_NIC, NIC_RECV, timeout)

    # ------------------------------------------------ the firmware's RSSI sweep
    def sweep_start(self, lo_hz: float, step_hz: float, count: int) -> tuple[float, float]:
        """Sweep `count` channels from lo_hz in step_hz steps; frames then come from sweep_frame(). Returns the actual
        (base Hz, step Hz)."""
        if not 2 <= count <= 255:
            raise ValueError("count must be 2-255")
        e, m, step = chanspc_regs(step_hz)
        if not (in_band(lo_hz) and in_band(lo_hz + step * (count - 1))):
            raise ValueError("the sweep leaves the CC1111's ranges")
        self.idle()
        self.tune(lo_hz)
        # the receive filter about as wide as a channel step, so nothing falls between channels
        be, bm, bw = chanbw_regs(min(812e3, max(58e3, step * 1.15)))
        mdm4 = self.peek(MDMCFG4)[0]
        self.poke(MDMCFG4, bytes([(be << 6) | (bm << 4) | (mdm4 & 0x0F)]))
        self._front_end(bw)
        mdm1 = self.peek(MDMCFG1)[0]
        self.poke(MDMCFG1, bytes([(mdm1 & ~0x03 & 0xFF) | e]))
        self.poke(MDMCFG0, bytes([m]))
        self.poke(CHANNR, b"\x00")
        self._mail.pop((APP_SPECAN, SPECAN_QUEUE), None)
        self.call(APP_NIC, SPECAN_START, bytes([count]))
        self.poke(AGCCTRL2, bytes([AGC_FULL[0]]))       # the firmware's sweep caps the gain (0xC3): floor -85.5 dBm
        self.take(APP_SPECAN, SPECAN_QUEUE, 3.0)        # the first frame is (partly) still at the capped gain
        self.mode = "sweep"
        return freq_from_regs(freq_regs(lo_hz)[0]), step

    def sweep_frame(self, timeout: float = 3.0) -> list[float] | None:
        raw = self.take(APP_SPECAN, SPECAN_QUEUE, timeout)
        return None if raw is None else [rssi_dbm(x) for x in raw]

    def sweep_stop(self) -> None:
        self.call(APP_NIC, SPECAN_STOP)
        self._mail.pop((APP_SPECAN, SPECAN_QUEUE), None)
        self.idle()
        self.poke(AGCCTRL2, bytes([AGC_FULL[0]]))       # the firmware leaves its capped gain behind


def check_poke(addr: int, data: bytes) -> None:
    """Refuse any write outside the receive registers, and any strobe that is not RX, IDLE or calibrate."""
    if addr == X_RFST:
        if len(data) != 1 or data[0] not in RX_SAFE_STROBES:
            raise Refused("only the RX, IDLE and calibrate strobes are allowed")
        return
    end = addr + len(data)
    if not data or addr < RX_REGISTERS.start or end > RX_REGISTERS.stop:
        raise Refused(f"write to {addr:#06x}..{end - 1:#06x} is outside the receive registers")
