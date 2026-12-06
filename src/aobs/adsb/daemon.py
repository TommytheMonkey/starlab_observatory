"""The ADS-B watch: readsb on OBS-R01 (by serial) under a permanent ad-hoc broker lease, like the RF log on R09.

  - The lease is renewed every renew_every_s. A booked job on R01 still wins: the broker ends the lease before it,
    readsb is stopped, and the watch asks again retry_lease_s later.
  - Before every start: the bias tee is switched off (R01 has no LNA), and nothing else may hold the device.
  - readsb gets no --net (no listening port at all), --net-bind-address 127.0.0.1 in case one is ever added, and
    never --net-connector: nothing is fed to ADSBexchange, OpenSky, FlightAware or anyone. readsb checks Mode S CRC
    itself; only messages that pass it are counted.
  - Every sample_every_s the watch reads aircraft.json from json_dir and keeps 24 h of samples: messages/s, aircraft
    heard in the last minute, aircraft with a position, and the furthest position (great circle from lat/lon).
  - readsb running but its message count not moving for stall_s means a dead stream: readsb is restarted.
Status in <data_dir>/status.json and on 127.0.0.1:control_port (/v1/adsb, the broker token).
"""
from __future__ import annotations

import collections
import datetime as dt
import json
import logging
import math
import os
import pathlib
import signal
import subprocess
import threading
import time
from typing import Any, Callable

from ..piratewatch.lease import BrokerClient, LeaseError, LeaseKeeper, read_token
from .config import FORBIDDEN_ARGS, Settings

LOG = logging.getLogger("aobs.adsb")
UTC = dt.timezone.utc
NM_PER_KM = 1 / 1.852


def iso(t: dt.datetime) -> str:
    return t.astimezone(UTC).isoformat().replace("+00:00", "Z")


def readsb_argv(s: Settings) -> list[str]:
    argv = [s.readsb, "--device-type", "rtlsdr", "--device", s.receiver, "--gain", s.gain,
            "--lat", f"{float(s.lat):.5f}", "--lon", f"{float(s.lon):.5f}", "--max-range", f"{s.max_range_nm:g}",
            "--write-json", s.json_dir, "--write-json-every", "1",
            "--json-location-accuracy", "0",           # the observatory's position stays out of readsb's JSON files
            "--net-bind-address", "127.0.0.1", "--quiet"]
    assert not any(a.startswith(FORBIDDEN_ARGS) for a in argv) and "--net" not in argv
    return argv


def distance_nm(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2, dl = math.radians(lat1), math.radians(lat2), math.radians(lon2 - lon1)
    c = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * 6371.0088 * math.asin(min(1.0, math.sqrt(c))) * NM_PER_KM


def snapshot(doc: dict[str, Any], lat: float, lon: float) -> dict[str, Any]:
    """aircraft.json -> {now, messages, aircraft (heard in the last 60 s), positions, max_nm, furthest}."""
    seen = [a for a in doc.get("aircraft") or [] if isinstance(a, dict) and float(a.get("seen", 1e9)) <= 60]
    pos = [a for a in seen if isinstance(a.get("lat"), (int, float)) and isinstance(a.get("lon"), (int, float))
           and float(a.get("seen_pos", 1e9)) <= 60]
    far = max(pos, key=lambda a: distance_nm(lat, lon, a["lat"], a["lon"]), default=None)
    return {"now": float(doc.get("now") or 0), "messages": int(doc.get("messages") or 0), "aircraft": len(seen),
            "positions": len(pos),
            "max_nm": round(distance_nm(lat, lon, far["lat"], far["lon"]), 1) if far else None,
            "furthest": (str(far.get("hex") or "").upper(), str(far.get("flight") or "").strip()) if far else None}


class Stats:
    """24 h of samples. A readsb restart resets its message counter; that interval is skipped, not counted."""

    def __init__(self, keep_s: float = 86400):
        self.keep_s = keep_s
        self.samples: collections.deque[dict[str, Any]] = collections.deque()
        self._lock = threading.Lock()

    def add(self, snap: dict[str, Any], prev: dict[str, Any] | None) -> None:
        rate = None
        if prev and snap["now"] > prev["now"] and snap["messages"] >= prev["messages"]:
            rate = (snap["messages"] - prev["messages"]) / (snap["now"] - prev["now"])
        with self._lock:
            self.samples.append({**snap, "rate": rate})
            while self.samples and snap["now"] - self.samples[0]["now"] > self.keep_s:
                self.samples.popleft()

    def summary(self, minutes: float, now: float | None = None) -> dict[str, Any]:
        with self._lock:
            xs = list(self.samples)
        if not xs:
            return {"minutes": minutes, "samples": 0}
        end = now if now is not None else xs[-1]["now"]
        win = [x for x in xs if end - x["now"] <= minutes * 60]
        rates = [x["rate"] for x in win if x["rate"] is not None]
        far = max((x for x in win if x["max_nm"] is not None), key=lambda x: x["max_nm"], default=None)
        return {"minutes": minutes, "samples": len(win),
                "covered_minutes": round((win[-1]["now"] - win[0]["now"]) / 60, 1) if len(win) > 1 else 0,
                "messages_per_s": round(sum(rates) / len(rates), 1) if rates else None,
                "messages_per_s_peak": round(max(rates), 1) if rates else None,
                "aircraft_now": win[-1]["aircraft"], "positions_now": win[-1]["positions"],
                "aircraft_max": max(x["aircraft"] for x in win),
                "aircraft_avg": round(sum(x["aircraft"] for x in win) / len(win), 1),
                "max_range_nm": far["max_nm"] if far else None,
                "max_range_km": round(far["max_nm"] * 1.852, 1) if far else None,
                "furthest": far["furthest"] if far else None}


class Watch:
    def __init__(self, s: Settings, keeper: LeaseKeeper, popen: Callable[..., subprocess.Popen] = subprocess.Popen,
                 bias_off: Callable[[str], None] | None = None, holders: Callable[[str], list[str]] | None = None,
                 clock: Callable[[], dt.datetime] = lambda: dt.datetime.now(UTC),
                 sleep: Callable[[float], None] = time.sleep, monotonic: Callable[[], float] = time.monotonic):
        self.s, self.keeper, self.popen, self.clock, self.sleep, self.mono = s, keeper, popen, clock, sleep, monotonic
        self.bias_off = bias_off or _default_bias_off
        self.holders = holders or _default_holders
        self.proc: subprocess.Popen | None = None
        self.state, self.detail = "starting", ""
        self.retry_at = 0.0
        self.started_at = iso(clock())
        self.radio_started = 0.0
        self.stats = Stats()
        self.last: dict[str, Any] | None = None      # the previous aircraft.json snapshot
        self.moved_at = 0.0                          # monotonic time the message count last went up
        self.restarts = 0
        self.err_tail: collections.deque[str] = collections.deque(maxlen=5)
        self.stopping = threading.Event()

    # ---- status
    def set_state(self, state: str, detail: str = "") -> None:
        if (state, detail) != (self.state, self.detail):
            LOG.info("%s%s", state, f": {detail}" if detail else "")
        self.state, self.detail = state, detail
        self.write_status()

    def status(self) -> dict[str, Any]:
        return {"at": iso(self.clock()), "pid": os.getpid(), "started_at": self.started_at, "state": self.state,
                "detail": self.detail, "receiver": self.s.receiver, "gain": self.s.gain,
                "lease_held": self.keeper.held,
                "lease_expires": iso(self.keeper.expires_at) if self.keeper.held and self.keeper.expires_at else None,
                "readsb_pid": self.proc.pid if self.running() else None, "stall_restarts": self.restarts,
                "now": self.stats.summary(1), "last_30min": self.stats.summary(30), "last_24h": self.stats.summary(1440)}

    def write_status(self) -> None:
        p = self.s.path("status.json")
        try:
            p.parent.mkdir(parents=True, exist_ok=True)
            tmp = p.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.status(), indent=2))
            tmp.replace(p)
        except OSError as exc:
            LOG.warning("status.json not written: %s", exc)

    # ---- radio
    def running(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def start_radio(self) -> None:
        self.bias_off(self.s.receiver)
        argv = readsb_argv(self.s)
        shown = ["…" if i and argv[i - 1] in ("--lat", "--lon") else a for i, a in enumerate(argv)]
        LOG.info("starting %s", " ".join(shown))                  # the observatory's position isn't logged
        self.proc = self.popen(argv, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL,
                               start_new_session=True)
        self.err_tail.clear()
        threading.Thread(target=self._drain, args=(self.proc,), name="adsb-readsb-stderr", daemon=True).start()
        self.radio_started = self.moved_at = self.mono()
        self.last = None

    def _drain(self, proc: subprocess.Popen) -> None:
        """readsb's stderr, so a full pipe can never block it; the last lines explain an exit."""
        for line in proc.stderr or []:
            self.err_tail.append(line.decode(errors="replace").strip() if isinstance(line, bytes) else str(line).strip())

    def stop_radio(self) -> None:
        proc, self.proc = self.proc, None
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()

    def let_go(self, state: str, detail: str, retry_s: float = 0.0) -> None:
        self.stop_radio()
        self.keeper.release()
        self.retry_at = self.mono() + retry_s
        self.set_state(state, detail)

    def sample(self) -> None:
        """Read aircraft.json once; note whether readsb's message count moved."""
        try:
            doc = json.loads((pathlib.Path(self.s.json_dir) / "aircraft.json").read_text())
        except (OSError, ValueError):
            return
        snap = snapshot(doc, float(self.s.lat), float(self.s.lon))
        if self.last is not None and snap["now"] <= self.last["now"]:
            return                                    # readsb hasn't written a new file since
        if self.last is None or snap["messages"] > self.last["messages"]:
            self.moved_at = self.mono()
        self.stats.add(snap, self.last)
        self.last = snap

    # ---- one step of the loop
    def step(self) -> None:
        if self.running():
            if self.keeper.lost.is_set():
                return self.let_go("waiting", f"gave {self.s.receiver} up: {self.keeper.lost_reason}",
                                   self.s.retry_lease_s)
            self.sample()
            if self.mono() - self.moved_at > self.s.stall_s:
                self.restarts += 1
                LOG.warning("readsb's message count hasn't moved for %.0f s: restarting it", self.s.stall_s)
                self.stop_radio()
                try:
                    self.start_radio()
                except Exception as exc:                          # noqa: BLE001
                    return self.let_go("error", str(exc), self.s.retry_lease_s)
                return self.set_state("running", f"restarted readsb: no messages for {self.s.stall_s:.0f} s")
            n = self.stats.summary(1)
            self.set_state("running", f"readsb on {self.s.receiver}, gain {self.s.gain}"
                                      + (f", {n['messages_per_s']} msg/s, {n['aircraft_now']} aircraft"
                                         if n.get("messages_per_s") is not None else ""))
            return
        if self.proc is not None or self.keeper.token:             # readsb ended on its own
            code = self.proc.returncode if self.proc is not None else None
            err = "; ".join(l for l in self.err_tail if l)[-300:]
            return self.let_go("error", f"readsb stopped (exit {code}){': ' + err if err else ''}; retrying",
                               self.s.retry_lease_s)
        if self.mono() < self.retry_at:
            return
        others = self.holders(self.s.receiver)
        if others:
            self.retry_at = self.mono() + self.s.retry_lease_s
            return self.set_state("waiting", f"{self.s.receiver} is open in {', '.join(others)}")
        try:
            self.keeper.acquire()
        except LeaseError as exc:
            self.retry_at = self.mono() + self.s.retry_lease_s
            return self.set_state("waiting", f"no lease: {exc}")
        if self.keeper.lost.is_set():
            return self.let_go("waiting", self.keeper.lost_reason, self.s.retry_lease_s)
        try:
            self.start_radio()
        except Exception as exc:                                  # noqa: BLE001
            return self.let_go("error", str(exc), self.s.retry_lease_s)
        self.sleep(2)
        if not self.running():
            return self.step()                                    # reports why it stopped
        self.set_state("running", f"readsb on {self.s.receiver}, gain {self.s.gain}")

    def run(self) -> None:
        while not self.stopping.is_set():
            try:
                self.step()
            except Exception:                                     # noqa: BLE001 - the watch must keep going
                LOG.exception("step failed")
            self.stopping.wait(self.s.sample_every_s if self.running() else 2)
        self.shutdown()

    def shutdown(self) -> None:
        self.let_go("off", "stopped")


def _default_bias_off(serial: str) -> None:
    from ..piratewatch.radio import default_bias_off
    default_bias_off(serial)


def _default_holders(serial: str) -> list[str]:
    from ..piratewatch.radio import NOT_ON_USB, default_holders
    found = default_holders(serial)
    return [] if found == [f"{serial} {NOT_ON_USB}"] else found


def main(s: Settings) -> int:
    from .control import ControlServer
    token = read_token(s.broker_token_file)
    keeper = LeaseKeeper(BrokerClient(s.broker_url, token), s.receiver, s.lease_owner, None, s.lease_ttl_s,
                         s.renew_every_s, purpose="ADS-B (readsb on 1090 MHz, never fed anywhere)")
    watch = Watch(s, keeper)
    control = ControlServer(s, token, watch)
    control.start()

    def stop(*_: Any) -> None:
        watch.stopping.set()
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    LOG.info("ADS-B watch on %s, control 127.0.0.1:%s", s.receiver, s.control_port)
    watch.run()
    control.stop()
    return 0
