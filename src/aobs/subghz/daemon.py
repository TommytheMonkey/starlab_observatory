"""The Sub-GHz watch: the YARD Stick One as a receive-only band monitor and burst logger.

One thread drives the dongle. Mode "both" alternates sweep_s of band monitor (the firmware's RSSI sweep over every
segment, kept per minute as peak and mean per bin) with listen_s of listening on the chosen preset (bursts to the
database). "monitor" and "listen" do one of them; "off" lets go of the dongle so rfcat can use it. A change from the
page (control.json + the `changed` event) takes effect within about a second.

The dongle is not a Starlab receiver and holds no broker lease: nothing else in Starlab uses it. Unplugged is a quiet
state (retry every retry_s), never an alarm.
"""
from __future__ import annotations

import datetime as dt
import logging
import signal
import threading
import time
from typing import Any, Callable

from .cc1111 import Dongle, RadioError
from .config import Settings, active_listen, listen_config, read_control, segment_plan
from .detect import BurstDetector
from .store import Store, iso

LOG = logging.getLogger("aobs.subghz")
RSSI_EVERY_S = 0.04
UTC = dt.timezone.utc


def utcnow() -> dt.datetime:
    return dt.datetime.now(UTC)


class _Acc:
    """One segment's frames within the current minute."""

    def __init__(self, lo: float, step: float, n: int):
        self.lo, self.step, self.n = lo, step, n
        self.peak = [-200.0] * n
        self.sum = [0.0] * n
        self.frames = 0

    def add(self, f: list[float]) -> None:
        f = (f + [f[-1]] * self.n)[:self.n] if f else [-140.0] * self.n
        self.peak = [max(a, b) for a, b in zip(self.peak, f)]
        self.sum = [a + b for a, b in zip(self.sum, f)]
        self.frames += 1


class Watch:
    def __init__(self, s: Settings, store: Store, dongle_factory: Callable[[], Any] | None = None,
                 clock: Callable[[], float] = time.monotonic, now: Callable[[], dt.datetime] = utcnow):
        self.s, self.store, self.clock, self.now = s, store, clock, now
        self.dongle_factory = dongle_factory or (lambda: Dongle(s.serial))
        self.dongle: Any = None
        self.changed = threading.Event()
        self.stopping = threading.Event()
        self.lock = threading.Lock()
        self._status: dict[str, Any] = {"state": "starting", "detail": "", "phase": None, "since": iso(now())}
        self._latest: dict[int, dict[str, Any]] = {}
        self._listen: dict[str, Any] = {}
        self._acc: dict[int, _Acc] = {}
        self._acc_minute: dt.datetime | None = None
        self._last_prune = 0.0

    # ------------------------------------------------ status
    def _set(self, state: str, detail: str = "", phase: str | None = None) -> None:
        with self.lock:
            if state != self._status["state"]:
                self._status["since"] = iso(self.now())
                LOG.info("state %s: %s", state, detail)
            self._status.update(state=state, detail=detail, phase=phase)

    def status(self) -> dict[str, Any]:
        d = self.dongle
        with self.lock:
            return {**self._status,
                    "dongle": ({"serial": d.serial, "firmware": d.build, "part": f"0x{d.partnum:02x}"}
                               if d is not None and getattr(d, "dev", None) is not None else None),
                    "listen": dict(self._listen) if self._listen else None,
                    "latest": [dict(v) for _, v in sorted(self._latest.items())]}

    def _wait(self, seconds: float) -> None:
        end = self.clock() + seconds
        while not self.stopping.is_set() and not self.changed.is_set() and self.clock() < end:
            self.stopping.wait(min(0.5, max(0.0, end - self.clock())))

    def _busy(self, end: float) -> bool:
        return not self.stopping.is_set() and not self.changed.is_set() and self.clock() < end

    # ------------------------------------------------ the loop
    def run(self) -> None:
        while not self.stopping.is_set():
            self.changed.clear()
            ctl = read_control(self.s)
            if ctl["mode"] == "off":
                self._close()
                self._set("off", "turned off on the page: the YARD Stick One is free for rfcat")
                self._wait(3600)
                continue
            if self.dongle is None:
                try:
                    d = self.dongle_factory()
                    d.open()
                    self.dongle = d
                except RadioError as exc:
                    self._close()
                    gone = "no YARD Stick One" in str(exc)
                    self._set("unplugged" if gone else "error", str(exc))
                    self._wait(self.s.retry_s)
                    continue
            try:
                if ctl["mode"] in ("both", "monitor"):
                    self._sweep_phase(self.s.sweep_s if ctl["mode"] == "both" else 60)
                if ctl["mode"] in ("both", "listen") and not self.changed.is_set():
                    self._listen_phase(ctl, self.s.listen_s if ctl["mode"] == "both" else 60)
            except RadioError as exc:
                LOG.warning("radio: %s", exc)
                self._close()
                self._set("error", f"{exc}; reopening")
                self._wait(5)
            self._housekeeping()
        self._flush(force=True)
        self._close()
        self._set("stopped", "")

    def _close(self) -> None:
        if self.dongle is not None:
            try:
                self.dongle.close()
            except Exception:  # noqa: BLE001 - it may be gone already
                pass
        self.dongle = None

    def _housekeeping(self) -> None:
        if self._acc_minute is not None and self.now().replace(second=0, microsecond=0) != self._acc_minute:
            self._flush()                                    # a finished minute, also when only listening now
        if self.clock() - self._last_prune > 3600:
            self._last_prune = self.clock()
            n = self.store.prune(self.now(), self.s.spectrum_days, self.s.bursts_days)
            if any(n.values()):
                LOG.info("pruned %s", n)

    # ------------------------------------------------ band monitor
    def _sweep_phase(self, seconds: float) -> None:
        d, end = self.dongle, self.clock() + seconds
        self._set("running", "band monitor: sweeping", "sweep")
        while self._busy(end):
            for i, seg in enumerate(self.s.segments):
                if not self._busy(end):
                    break
                lo, step, n = segment_plan(seg)
                base, step = d.sweep_start(lo, step, n)
                frames = []
                try:
                    for _ in range(self.s.frames_per_segment):
                        f = d.sweep_frame(3.0)
                        if f is None:
                            raise RadioError("the sweep stopped sending data")
                        frames.append(f[:n])
                finally:
                    d.sweep_stop()
                self._add_frames(i, base, step, n, frames)

    def _add_frames(self, i: int, base: float, step: float, n: int, frames: list[list[float]]) -> None:
        now = self.now()
        minute = now.replace(second=0, microsecond=0)
        if self._acc_minute is not None and minute != self._acc_minute:
            self._flush()
        self._acc_minute = minute
        acc = self._acc.get(i)
        if acc is None or (acc.lo, acc.step, acc.n) != (base, step, n):
            acc = self._acc[i] = _Acc(base, step, n)
        peak = [-200.0] * n
        for f in frames:
            acc.add(f)
            peak = [max(a, b) for a, b in zip(peak, f)]
        with self.lock:
            self._latest[i] = {"seg": i, "lo_hz": base, "step_hz": step, "n": n, "at": iso(now),
                               "levels": [round(v, 1) for v in peak]}

    def _flush(self, force: bool = False) -> None:
        if self._acc_minute is None:
            return
        for i, a in self._acc.items():
            if a.frames:
                self.store.put_spectrum(self._acc_minute, i, a.lo, a.step, a.frames, a.peak,
                                        [x / a.frames for x in a.sum])
        self._acc = {}
        self._acc_minute = None

    # ------------------------------------------------ listen
    def _listen_phase(self, ctl: dict[str, Any], seconds: float) -> None:
        d, end = self.dongle, self.clock() + seconds
        key, p = active_listen(self.s, ctl)
        cfg = listen_config(p)
        got = d.configure_listen(cfg)
        packet_s = cfg.packet_len * 8 / got["baud"]
        det = BurstDetector(ook=cfg.modulation == "ook", baud=got["baud"], packet_s=packet_s,
                            squelch_db=ctl["squelch_db"])
        with self.lock:
            self._listen = {"preset": key, "label": p.get("label", key), "freq_hz": got["freq_hz"],
                            "modulation": cfg.modulation, "baud": round(got["baud"], 1),
                            "bandwidth_hz": round(got["bandwidth_hz"]), "squelch_db": ctl["squelch_db"],
                            "floor": None, "threshold": None, "level": None, "handups": 0, "bursts": 0,
                            "since": iso(self.now())}
        self._set("running", f"listening on {got['freq_hz'] / 1e6:.3f} MHz", "listen")
        peak, last_data, bursts = -200.0, self.clock(), 0
        try:
            while self._busy(end):
                pkt = d.next_packet(RSSI_EVERY_S)               # RSSI ~25 times a second, hand-up or not
                rssi = d.rssi()
                peak = max(peak, rssi)
                t = self.clock()
                if pkt is None:
                    if t - last_data > 5:
                        raise RadioError("the receiver stopped handing up data")
                    continue
                last_data = t
                for b in det.feed(t, pkt, peak):
                    self._save(b, key, cfg, got)
                    bursts += 1
                peak = -200.0
                with self.lock:
                    self._listen.update(floor=None if det.floor is None else round(det.floor, 1),
                                        threshold=None if det.threshold() is None else round(det.threshold(), 1),
                                        level=round(rssi, 1), handups=det.handups, bursts=bursts)
        finally:
            for b in det.flush():
                self._save(b, key, cfg, got)
            if self.dongle is not None:
                try:
                    d.idle()
                except RadioError:
                    pass

    def _save(self, b: dict[str, Any], key: str, cfg: Any, got: dict[str, float]) -> None:
        at = self.now() - dt.timedelta(seconds=max(0.0, self.clock() - b["t0"]))
        bid = self.store.add_burst(at, got["freq_hz"], key, cfg.modulation, got["baud"], b)
        LOG.info("burst %d at %.3f MHz: %s", bid, got["freq_hz"] / 1e6, b["summary"])


def main(s: Settings) -> int:
    from ..piratewatch.lease import read_token
    from .control import ControlServer

    token = read_token(s.broker_token_file)
    store = Store(s.path("subghz.sqlite3"))
    watch = Watch(s, store)
    server = ControlServer(s, token, watch, store)
    server.start()
    LOG.info("Sub-GHz watch: control on 127.0.0.1:%d, data in %s", server.port, s.data_dir)

    def stop(*_: Any) -> None:
        watch.stopping.set()

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    try:
        watch.run()
    finally:
        server.stop()
        store.close()
    return 0
