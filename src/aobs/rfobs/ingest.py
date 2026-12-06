"""Reading the receiver feeds: one thread per feed (tcp:127.0.0.1:PORT, the RF log watch's rtl_433 output).

The feed is exactly what rtl_433 prints with `-F json -F log -v -M level -M noise:N` after a hello line
{"starlab_feed": "rtl433", "plan": [...], "receiver": "OBS-R09"}:
  - JSON lines with "model" are decodes -> Store.ingest + the discovery engine
  - "SDR: Tuned to 433.920MHz." says where the receiver is now
  - "Auto Level: Current noise level -41.7 dB, estimated noise -41.6 dB" is rtl_433's noise-floor estimate at that
    frequency: stored as a measurement (Store.add_noise)
Nothing is ever sent to the feed, and this process opens no radio: the RF log watch owns the receiver (through the
broker's lease), so scheduled recordings and other watches are unaffected by anything here.

The watch's status file (status_file, e.g. /data/archive/rf-log/status.json) adds antenna, gain, sample rate and
whether rtl_433 is running, so a silent feed while the watch is off is not reported as a fault.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import os
import pathlib
import re
import socket
import threading
import time
from typing import Any, Callable

from . import discovery
from .store import Store, iso

LOG = logging.getLogger("aobs.rfobs.ingest")
UTC = dt.timezone.utc
TUNED = re.compile(r"Tuned to (\d+(?:\.\d+)?)\s*MHz")
NOISE = re.compile(r"estimated noise (-?\d+(?:\.\d+)?) dB")
LEVEL = b"Auto Level:"
# librtlsdr / libusb trouble, as rtl_433 and librtlsdr print it (the RF log sends rtl_433's stderr to the feed too)
USB_ERROR = re.compile(r"cb transfer status|async read (?:failed|stalled)|rtlsdr_read_async|LIBUSB_ERROR|"
                       r"usb_claim_interface|usb_open error|Failed to open rtlsdr|No supported devices|"
                       r"rtlsdr_demod_write_reg failed|r82xx_write: i2c wr failed|device lost", re.I)
WRITE_EVERY_S = 10.0
MAX_LINE = 65536
CLK_TCK = os.sysconf("SC_CLK_TCK") if hasattr(os, "sysconf") else 100


class FeedReader:
    def __init__(self, store: Store, feed: dict[str, Any], clock: Callable[[], dt.datetime] = lambda: dt.datetime.now(UTC),
                 connect: Callable[..., socket.socket] = socket.create_connection, retry_s: float = 15.0):
        self.store, self.feed, self.clock, self.connect, self.retry_s = store, feed, clock, connect, retry_s
        t = feed["target"]
        host, _, port = t[4:].rpartition(":")
        self.addr = (host, int(port))
        self.name = feed.get("name") or t          # until the hello names the receiver
        self.tuned: float | None = None
        self.status: dict[str, Any] = {}
        self.stopping = threading.Event()
        self.thread = threading.Thread(target=self.run, name=f"rfobs-feed-{port}", daemon=True)
        self.store.receiver_update(self.name, target=t, model=feed.get("receiver_model"),
                                   hostname=socket.gethostname(), connected=0)
        self.lines = 0
        self.proc_root = pathlib.Path(feed.get("proc_root") or "/proc")
        self._cpu: tuple[int, float, float] | None = None       # (pid, cpu seconds, monotonic time)
        self._written: dict[str, float] = {}

    def start(self) -> None:
        self.thread.start()

    def run(self) -> None:
        while not self.stopping.is_set():
            try:
                self.session()
            except OSError as exc:
                self.store.receiver_update(self.name, connected=0, last_error=f"feed: {exc}"[:300])
            if self.stopping.wait(self.retry_s):
                break

    def read_status(self) -> None:
        path = self.feed.get("status_file")
        if not path:
            return
        try:
            st = json.loads(pathlib.Path(path).read_text())
        except (OSError, ValueError):
            return
        self.status = st = st if isinstance(st, dict) else {}
        plan = st.get("plan")
        pid = st.get("rtl433_pid") if isinstance(st.get("rtl433_pid"), int) else None
        self.store.receiver_update(
            self.name, antenna=_s(st.get("antenna")), gain=_s(st.get("gain_running") or st.get("gain")),
            hop_s=st.get("hop_s") if isinstance(st.get("hop_s"), (int, float)) else None,
            sample_rate=_s(st.get("sample_rate") or self.feed.get("sample_rate"), 16),
            plan=json.dumps(plan) if isinstance(plan, list) else None,
            watch_state=_s(st.get("state")), watch_detail=_s(st.get("detail"), 200),
            lease_held=1 if st.get("lease_held") else 0, status_at=_s(st.get("at"), 40),
            lease_expires=_s(st.get("lease_expires"), 40), rtl433_pid=pid, rtl433_cpu_pct=self.cpu_pct(pid))

    def cpu_pct(self, pid: int | None) -> float | None:
        """rtl_433's CPU use since the last status read (from /proc/PID/stat), or None (unknown)."""
        if not pid:
            self._cpu = None
            return None
        try:
            fields = (self.proc_root / str(pid) / "stat").read_text().rsplit(")", 1)[1].split()
            cpu = (int(fields[11]) + int(fields[12])) / CLK_TCK
        except (OSError, IndexError, ValueError):
            self._cpu = None
            return None
        now, prev = time.monotonic(), self._cpu
        self._cpu = (pid, cpu, now)
        if not prev or prev[0] != pid or now - prev[2] < 1:
            return None
        return round(100.0 * (cpu - prev[1]) / (now - prev[2]), 2)

    def mark(self, column: str, now: dt.datetime, force: bool = False) -> None:
        """Write a "last seen" time at most every WRITE_EVERY_S (the feed can carry many lines a second)."""
        t = time.monotonic()
        if force or t - self._written.get(column, -1e9) >= WRITE_EVERY_S:
            self._written[column] = t
            self.store.receiver_update(self.name, **{column: iso(now)}, lines=self.lines)

    def session(self) -> None:
        sock = self.connect(self.addr, timeout=10)
        sock.settimeout(5)
        lines = LineReader(sock)
        try:
            hello = None
            deadline = time.monotonic() + 10
            while hello is None and time.monotonic() < deadline and not self.stopping.is_set():
                hello = lines.next()
            info = _json(hello) or {}
            if info.get("starlab_feed") == "rtl433":
                old = self.name
                self.name = _s(info.get("receiver"), 40) or self.name
                if old != self.name:
                    self.store.execute("DELETE FROM receivers WHERE name=? AND packets=0", (old,))
                self.store.receiver_update(
                    self.name, target=self.feed["target"], model=self.feed.get("receiver_model"),
                    hostname=socket.gethostname(), plan=json.dumps(info.get("plan") or []),
                    decoder="rtl_433 -F json -F log -v -M level -M noise")
            elif hello:
                self.handle(hello)
            self.store.receiver_update(self.name, connected=1, connected_at=iso(self.clock()), last_error=None)
            self.read_status()
            LOG.info("feed %s connected (%s)", self.feed["target"], self.name)
            last_status = time.monotonic()
            while not self.stopping.is_set():
                line = lines.next()
                if time.monotonic() - last_status > 15:
                    self.read_status()
                    last_status = time.monotonic()
                if line is None:
                    continue
                if line == b"":
                    break
                self.handle(line)
        finally:
            self.store.receiver_update(self.name, connected=0, disconnected_at=iso(self.clock()))
            LOG.info("feed %s closed", self.feed["target"])
            try:
                sock.close()
            except OSError:
                pass

    def handle(self, line: bytes) -> None:
        now = self.clock()
        self.lines += 1
        self.mark("last_line_at", now)
        text = line.strip()
        if text.startswith(b"{"):
            data = _json(text)
            if data is None:
                self.store.receiver_error(self.name, "unparseable JSON line")
                return
            if "model" not in data:
                return
            try:
                r = self.store.ingest(data, self.name, now, antenna=_s(self.status.get("antenna")))
                if r:
                    discovery.on_ingest(self.store, r, now)
            except Exception as exc:  # noqa: BLE001 - one bad line never stops the feed
                LOG.warning("decode not stored: %s", exc)
                self.store.receiver_error(self.name, f"store: {exc}")
            return
        s = text.decode(errors="replace")
        m = TUNED.search(s)
        if m:
            self.tuned = float(m.group(1))
            self.store.receiver_update(self.name, tuned_mhz=self.tuned, last_tuned_at=iso(now))
            return
        if text.startswith(LEVEL):
            self.mark("last_level_at", now)
        m = NOISE.search(s)
        if m and self.tuned is not None:
            self.store.add_noise(self.name, self.tuned, float(m.group(1)), now,
                                 gain=_s(self.status.get("gain_running") or self.status.get("gain"), 16))
            return
        if USB_ERROR.search(s):
            self.store.receiver_usb_error(self.name, _s(s, 300) or "", now)

    def stop(self) -> None:
        self.stopping.set()


class LineReader:
    """Lines from a socket with a timeout: next() is a line, None (nothing yet) or b"" (closed). Over-long lines
    are cut at MAX_LINE (the rest is dropped up to the next newline)."""

    def __init__(self, sock: socket.socket):
        self.sock, self.buf, self.skipping = sock, b"", False

    def next(self) -> bytes | None:
        while True:
            i = self.buf.find(b"\n")
            if i >= 0:
                line, self.buf = self.buf[:i + 1], self.buf[i + 1:]
                if self.skipping:
                    self.skipping = False
                    continue
                return line
            if len(self.buf) > MAX_LINE:
                self.buf, self.skipping = b"", True
            try:
                chunk = self.sock.recv(65536)
            except socket.timeout:
                return None
            if not chunk:
                return b""
            self.buf += chunk


def _json(b: bytes | None) -> dict[str, Any] | None:
    if not b or not b.lstrip().startswith(b"{"):
        return None
    try:
        d = json.loads(b)
    except (ValueError, UnicodeDecodeError):
        return None
    return d if isinstance(d, dict) else None


def _s(v: Any, limit: int = 64) -> str | None:
    if v is None or isinstance(v, (dict, list)):
        return None
    t = "".join(ch for ch in str(v) if ch.isprintable()).strip()[:limit]
    return t or None
