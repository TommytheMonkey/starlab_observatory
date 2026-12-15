"""Sonde Watch (Watches › Sonde Watch): radiosonde_auto_rx on OBS-R07 under an ad-hoc broker lease that yields.

  - When: inside the launch windows (control.json, default 10:45-13:30Z and 22:45-01:30Z), or whenever R07 is idle if
    "always when idle" is on, or after "Scan now" on the page. Never near a booking on R07: the ISS SSTV passes always
    win. Before taking R07 the watch asks the scheduler (GET /v1/jobs?receiver=…) for bookings and won't start within
    no_start_within_s of one; while running it lets R07 go release_before_s before the next one starts (auto_rx
    stopped, bias tee off, lease released), logs it, and comes back after. The broker's own cap (ad-hoc leases end 30 s
    before a reservation) is the backstop if the schedule can't be read.
  - Taking R07: lease (yields=True, so Verify/Test runs can take it too) -> nothing else may hold the device -> a short
    400-406 MHz IQ check (rtl_power) -> bias tee on (the LaNA in R07's chain) -> auto_rx with a station.cfg written for
    this start. auto_rx's rtl_fm / rtl_power also get -T, since rtl tools set the tee on every open.
  - Letting go: auto_rx's process group stopped -> bias tee off -> lease released. The ISS job sets the tee itself from
    Antennas & chains when it starts.
  - Decodes: auto_rx's payload summaries (UDP on 127.0.0.1) -> the archive (store.py), each frame with its SNR and its
    distance / elevation / bearing from the station. Each sonde gets a launch site (SondeHub's match with upload on,
    else the nearest-site guess) and, while it flies, a Tawhiri prediction every predict_every_s.
Status in <data_dir>/status.json and on 127.0.0.1:control_port (/v1/sonde, the broker token).
"""
from __future__ import annotations

import collections
import datetime as dt
import hashlib
import json
import logging
import os
import pathlib
import re
import signal
import socket
import subprocess
import threading
import time
import urllib.parse
from typing import Any, Callable

from ..piratewatch.lease import BrokerClient, LeaseError, LeaseKeeper, read_token
from ..stratolink.geo import bearing_deg, distance_m, elevation_deg
from . import autorx, iqcheck, schedule, sites
from .config import Settings, read_live, write_live
from .predict import ascent_rate, predictor
from .store import Store, iso

LOG = logging.getLogger("aobs.sonde")
UTC = dt.timezone.utc
LIVE_S = 90                    # a sonde heard this recently is "live"
IN_FLIGHT_S = 900              # heard this recently when R07 had to go: noted as interrupted mid-flight
SITE_RETRY_S = 600
HOLDING = "scheduled,preparing,recording"


def _parse(v: Any) -> dt.datetime | None:
    return dt.datetime.fromisoformat(str(v).replace("Z", "+00:00")) if v else None


def lost_lease(receiver: str, reason: str) -> str:
    """The lease keeper's reason -> what happened, in words. A renew answered 404 means Starlab no longer knows the
    lease: it restarted (leases live in its memory) or the lease ran out."""
    if "404" in reason and "renew" in reason:
        return f"lost the lease on {receiver}: Starlab restarted or the lease ran out (renew answered 404)"
    return f"lost the lease on {receiver}: {re.sub(r'/v1/lease/[^/\s]+', '/v1/lease/…', reason)}"   # no lease token


class Watch:
    def __init__(self, s: Settings, keeper: LeaseKeeper, store: Store,
                 jobs: Callable[[], list[dict[str, Any]]],
                 popen: Callable[..., subprocess.Popen] = subprocess.Popen,
                 bias: Callable[[str, bool], None] | None = None,
                 holders: Callable[[str], list[str]] | None = None,
                 iq: Callable[[], dict[str, Any]] | None = None,
                 predict: Callable[..., dict[str, Any]] | None = None,
                 site_match: Callable[[str], dict[str, Any] | None] | None = None,
                 clock: Callable[[], dt.datetime] = lambda: dt.datetime.now(UTC),
                 sleep: Callable[[float], None] = time.sleep, monotonic: Callable[[], float] = time.monotonic):
        self.s, self.keeper, self.store, self.jobs, self.popen = s, keeper, store, jobs, popen
        self.bias = bias or _default_bias
        self.holders = holders or _default_holders
        self.iq = iq or (lambda: iqcheck.run(s.rtl_power, s.receiver, s.iq_check_s, s.bias_tee, s.gain))
        self.predict, self.site_match = predict, site_match
        self.clock, self.sleep, self.mono = clock, sleep, monotonic
        self.proc: subprocess.Popen | None = None
        self.cfg_hash = ""
        self.state, self.detail = "starting", ""
        self.plan: dict[str, Any] = {}
        self.retry_at = 0.0
        self.started_at = iso(clock())
        self.books: list[dict[str, Any]] = []
        self.books_at: float | None = None
        self.books_error = ""
        self.bias_state = "unknown"                 # what the watch last set: "on" / "off" / "unknown" / "error: …"
        self.held_since: str | None = None
        self.yielded: dict[str, Any] | None = None  # the booking R07 went to, until the watch is back
        self.iq_wanted = False
        self.iq_note = ""
        self.live: dict[str, dict[str, Any]] = {}   # serial -> {flight row, last frame}, for sondes heard this run
        self.site_tried: dict[str, float] = {}
        self.out_tail: collections.deque[str] = collections.deque(maxlen=300)   # auto_rx's own log, newest last
        self.wake = threading.Event()
        self.stopping = threading.Event()
        self._lock = threading.Lock()

    # ---- status
    def set_state(self, state: str, detail: str = "") -> None:
        if (state, detail) != (self.state, self.detail):
            LOG.info("%s%s", state, f": {detail}" if detail else "")
        self.state, self.detail = state, detail
        self.write_status()

    def heard(self, within_s: float = LIVE_S) -> list[dict[str, Any]]:
        cut = self.clock() - dt.timedelta(seconds=within_s)
        with self._lock:
            return [dict(v["flight"], last=v["frame"]) for v in self.live.values()
                    if (_parse(v["frame"]["t"]) or cut) >= cut]

    def badge(self) -> str:
        if self.state in ("scanning", "live"):
            return "live" if self.heard() else "scanning"
        return {"waiting": "waiting", "yielding": "yielding", "off": "off"}.get(self.state, self.state)

    def status(self) -> dict[str, Any]:
        try:
            live = read_live(self.s)
        except ValueError as exc:
            live = {"error": str(exc)}
        nb = next((b for b in self.books if b["end"] > self.clock()), None)
        until = self.plan.get("until")
        return {"at": iso(self.clock()), "pid": os.getpid(), "started_at": self.started_at, "state": self.state,
                "badge": self.badge(), "detail": self.detail, "receiver": self.s.receiver, "antenna": self.s.antenna,
                "scan_mhz": [self.s.min_freq_mhz, self.s.max_freq_mhz], "lease_held": self.keeper.held,
                "held_since": self.held_since, "bias_tee": self.bias_state, "bias_tee_wanted": self.s.bias_tee,
                "autorx_pid": self.proc.pid if self.running() and self.proc is not None else None,
                "until": iso(until) if isinstance(until, dt.datetime) else None,
                "next_booking": {"title": nb["title"], "start": iso(nb["start"]), "end": iso(nb["end"])} if nb else None,
                "schedule_note": self.books_error, "release_before_s": self.s.release_before_s,
                "settings": live, "live": [{k: f.get(k) for k in ("serial", "type", "site", "last")} for f in self.heard()],
                "iq_note": self.iq_note}

    def write_status(self) -> None:
        p = self.s.path("status.json")
        try:
            p.parent.mkdir(parents=True, exist_ok=True)
            tmp = p.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.status(), indent=2, default=str))
            tmp.replace(p)
        except OSError as exc:
            LOG.warning("status.json not written: %s", exc)

    def event(self, kind: str, text: str, serial: str | None = None) -> None:
        LOG.info("%s: %s", kind, text)
        self.store.event(iso(self.clock()), kind, text, serial)

    # ---- the schedule
    def refresh_bookings(self, force: bool = False) -> bool:
        if not force and self.books_at is not None and self.mono() - self.books_at < self.s.bookings_every_s:
            return True
        try:
            self.books = schedule.bookings(self.jobs(), self.clock())
            self.books_at, self.books_error = self.mono(), ""
            return True
        except Exception as exc:                                  # noqa: BLE001
            self.books_error = f"can't read R07's schedule: {exc}"
            LOG.warning("%s", self.books_error)
            return False

    # ---- the radio
    def running(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def start_autorx(self, live: dict[str, Any]) -> None:
        text = autorx.station_cfg(self.s, live)
        run = pathlib.Path(self.s.run_dir)
        run.mkdir(parents=True, exist_ok=True)
        cfg = run / "station.cfg"
        fd = os.open(cfg, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)   # it holds the station's position
        with os.fdopen(fd, "w") as fh:
            fh.write(text)
        self.s.path("autorx-log").mkdir(parents=True, exist_ok=True)
        self.cfg_hash = hashlib.sha256(text.encode()).hexdigest()
        LOG.info("starting auto_rx on %s, %.2f-%.2f MHz, SondeHub upload %s", self.s.receiver, self.s.min_freq_mhz,
                 self.s.max_freq_mhz, "on" if live.get("upload") else "off")
        self.proc = self.popen(autorx.argv(self.s, cfg), cwd=self.s.autorx_dir, stdout=subprocess.PIPE,
                               stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, start_new_session=True)
        threading.Thread(target=self._drain, args=(self.proc,), name="sonde-autorx-out", daemon=True).start()

    def _drain(self, proc: subprocess.Popen) -> None:
        """auto_rx's log (stdout and stderr) into the journal, so System › Logs and the page show what it finds."""
        for line in proc.stdout or []:
            text = line.decode(errors="replace").rstrip() if isinstance(line, bytes) else str(line).rstrip()
            if not text or ":DEBUG:" in text or " DEBUG:" in text:
                continue
            text = text[-400:]
            self.out_tail.append(text)
            if "ERROR" in text or "Traceback" in text or "WARNING" in text:
                LOG.warning("auto_rx: %s", text)
            else:
                LOG.info("auto_rx: %s", text)

    def stop_autorx(self) -> None:
        proc, self.proc = self.proc, None
        if proc is None or proc.poll() is not None:
            return
        try:
            os.killpg(proc.pid, signal.SIGTERM)                  # auto_rx and its rtl_fm / rtl_power / decoders
        except (ProcessLookupError, PermissionError):
            proc.terminate()
        try:
            proc.wait(timeout=20)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                proc.kill()
            proc.wait()

    def set_bias(self, on: bool) -> bool:
        if not self.s.bias_tee and on:
            return True
        try:
            self.bias(self.s.receiver, on)
            self.bias_state = "on" if on else "off"
            return True
        except Exception as exc:                                  # noqa: BLE001
            self.bias_state = f"error: {exc}"
            LOG.warning("bias tee %s on %s failed: %s", "on" if on else "off", self.s.receiver, exc)
            return False

    def let_go(self, state: str, detail: str, retry_s: float = 0.0) -> None:
        """auto_rx stopped -> the device free -> bias tee off -> lease released, in that order."""
        had = self.keeper.token is not None or self.running()
        self.stop_autorx()
        if had:
            for _ in range(10):                                   # rtl_fm's children may take a moment to exit
                if not self.holders(self.s.receiver):
                    break
                self.sleep(1)
            self.set_bias(False)
        self.keeper.release()
        self.held_since = None
        self.retry_at = self.mono() + retry_s
        self.set_state(state, detail)

    # ---- decodes
    def on_packet(self, pkt: dict[str, Any]) -> None:
        got = autorx.frame_of(pkt)
        if got is None:
            return
        serial, f, kind, sub = got
        s = self.s
        if f["alt"] is not None:
            f["km"] = round(distance_m(s.lat, s.lon, f["lat"], f["lon"]) / 1000, 2)
            f["elev"] = round(elevation_deg(s.lat, s.lon, s.alt_m, f["lat"], f["lon"], f["alt"]), 2)
            f["az"] = round(bearing_deg(s.lat, s.lon, f["lat"], f["lon"]), 1)
        row = self.store.add_frame(serial, f, kind, sub)
        with self._lock:
            self.live[serial] = {"flight": row, "frame": f}
        if row["new"]:
            self.event("sonde", f"new sonde {serial} ({kind or '?'}) on {f.get('freq_mhz') or '?'} MHz at "
                                f"{(f['alt'] or 0) / 1000:.1f} km, {f.get('km', '?')} km away", serial)
            self.wake.set()

    def name_sites(self, live: dict[str, Any]) -> None:
        """A launch site for each sonde in flight that SondeHub hasn't named yet: SondeHub's match (a read-only GET, asked
        with upload on or off; retried while it flies), else the nearest guess (once)."""
        for fl in self.heard(IN_FLIGHT_S):
            serial = fl["serial"]
            if fl.get("site_source") == "sondehub":
                continue
            if fl.get("site_source") == "guess" and self.site_match is None:
                continue
            if self.mono() - self.site_tried.get(serial, -1e9) < SITE_RETRY_S:
                continue
            self.site_tried[serial] = self.mono()
            found, source = None, None
            if self.site_match is not None:
                try:
                    found = self.site_match(serial)
                    source = "sondehub" if found else None
                except Exception as exc:                          # noqa: BLE001
                    LOG.info("SondeHub site match for %s failed: %s", serial, exc)
            if found is None and fl.get("site_source") != "guess":
                found = sites.guess(fl["first_lat"], fl["first_lon"], fl.get("first_alt"))
                source = "guess"
            if found is not None or source == "guess":       # a failed retry after a guess keeps the guess
                self.store.set_site(serial, found["code"] if found else None, source, iso(self.clock()))
                with self._lock:
                    if serial in self.live:
                        self.live[serial]["flight"].update(site=found["code"] if found else None, site_source=source)

    def run_predictions(self) -> None:
        if self.predict is None:
            return
        for fl in self.heard(120):
            last, serial = fl["last"], fl["serial"]
            done = _parse(fl.get("predicted_at"))
            if done and (self.clock() - done).total_seconds() < self.s.predict_every_s:
                continue
            if last.get("alt") is None or (last["alt"] < 1500 and (last.get("vel_v") or 0) <= 0):
                continue                                          # on (or nearly on) the ground: nothing to predict
            try:
                rate = ascent_rate(self.store.track(fl["id"])[-180:])
                pred = self.predict(last, rate, None, self.clock())     # None: the usual 33 km burst
            except Exception as exc:                              # noqa: BLE001
                LOG.info("prediction for %s failed: %s", serial, exc)
                continue
            at = iso(self.clock())
            self.store.set_prediction(serial, pred, at)
            with self._lock:
                if serial in self.live:
                    self.live[serial]["flight"].update(prediction=pred, predicted_at=at)

    # ---- the IQ check
    def want_iq(self) -> dict[str, Any]:
        if self.running():
            return {"queued": False, "error": f"{self.s.receiver} is decoding now; the next check runs the next time "
                                              "Sonde Watch takes it (see the last one below)"}
        self.iq_wanted = True
        self.wake.set()
        return {"queued": True}

    def iq_check(self, why: str) -> None:
        try:
            res = self.iq()
        except Exception as exc:                                  # noqa: BLE001
            self.iq_note = f"IQ check failed: {exc}"
            LOG.warning("%s", self.iq_note)
            return
        self.iq_note = ""
        self.store.add_iq(iso(self.clock()), why, res)
        LOG.info("IQ check (%s): floor %.1f dB, peak %.1f dB at %.3f MHz", why, res["floor_db"], res["peak_db"],
                 res["peak_mhz"])

    # ---- one step of the loop
    def step(self) -> None:
        try:
            live = read_live(self.s)
        except ValueError as exc:
            if self.running() or self.keeper.token:
                self.let_go("error", str(exc), self.s.retry_s)
            return self.set_state("error", str(exc))
        now = self.clock()
        fresh = self.refresh_bookings(force=not self.running())
        self.plan = schedule.decide(live, self.books, now, self.running(), self.s.release_before_s,
                                    self.s.no_start_within_s)
        if self.running() or self.keeper.token:
            return self._step_running(live, now)
        if self.yielded and self.plan.get("state") != "yielding":
            b, self.yielded = self.yielded, None
            if self.plan["run"]:
                self.event("resumed", f"back on {self.s.receiver} after {b['title']}")
        if self.iq_wanted:
            self.iq_wanted = False
            near = next((b for b in self.books
                         if b["start"] - dt.timedelta(seconds=self.s.no_start_within_s) <= now < b["end"]), None)
            if near:
                self.iq_note = f"IQ check not run: {self.s.receiver} is booked ({near['title']} at {near['start']:%H:%M}Z)"
            else:
                self._standalone_iq()
        if not self.plan["run"]:
            until = self.plan.get("until")
            return self.set_state(self.plan["state"], self.plan["reason"] +
                                  (f" (until {until:%H:%M}Z)" if isinstance(until, dt.datetime) else ""))
        if not fresh and self.books_at is None:
            return self.set_state("waiting", self.books_error + "; not taking R07 without it")
        if self.mono() < self.retry_at:
            return
        others = self.holders(self.s.receiver)
        if others:
            self.retry_at = self.mono() + self.s.retry_s
            return self.set_state("waiting", f"{self.s.receiver} is open in {', '.join(others)}")
        try:
            self.keeper.acquire()
        except LeaseError as exc:
            self.retry_at = self.mono() + self.s.retry_s
            return self.set_state("waiting", f"no lease on {self.s.receiver}: {exc}")
        if self.keeper.lost.is_set():
            return self.let_go("waiting", self.keeper.lost_reason, self.s.retry_s)
        self.held_since = iso(now)
        self.iq_check("taking R07")
        if not self.set_bias(True):
            return self.let_go("error", f"bias tee would not switch on: {self.bias_state}", self.s.retry_s)
        try:
            self.start_autorx(live)
        except Exception as exc:                                  # noqa: BLE001
            return self.let_go("error", f"auto_rx did not start: {exc}", self.s.retry_s)
        self.sleep(3)
        if not self.running():
            return self.step()                                    # reports why it stopped
        self.set_state("scanning", f"auto_rx on {self.s.receiver} ({self.plan['reason']})")

    def _step_running(self, live: dict[str, Any], now: dt.datetime) -> None:
        if self.keeper.lost.is_set():
            why = lost_lease(self.s.receiver, self.keeper.lost_reason)
            self._note_interrupt(why, kind="lost")
            return self.let_go("yielding", f"{why}; trying again in {self.s.retry_s:g} s", self.s.retry_s)
        if not self.plan["run"]:
            if self.plan["state"] == "yielding":
                b = self.plan["booking"]
                self.yielded = b
                self._note_interrupt(f"{b['title']} at {b['start']:%H:%M}Z")
                return self.let_go("yielding", self.plan["reason"])
            self.event("stopped", f"{self.s.receiver} released: {self.plan['reason']}")
            return self.let_go(self.plan["state"], self.plan["reason"])
        if not self.running():
            code = self.proc.returncode if self.proc is not None else None
            err = " | ".join(list(self.out_tail)[-6:])[-400:]
            self.event("error", f"auto_rx stopped (exit {code}){': ' + err if err else ''}")
            return self.let_go("error", f"auto_rx stopped (exit {code}); retrying", self.s.retry_s)
        if hashlib.sha256(autorx.station_cfg(self.s, live).encode()).hexdigest() != self.cfg_hash:
            LOG.info("settings changed (SondeHub upload / callsign): restarting auto_rx")
            self.stop_autorx()
            self.start_autorx(live)
        self.name_sites(live)
        self.run_predictions()
        n = self.heard()
        self.set_state("live" if n else "scanning",
                       (f"decoding {', '.join(f['serial'] for f in n)}" if n else
                        f"auto_rx scanning {self.s.min_freq_mhz:g}-{self.s.max_freq_mhz:g} MHz")
                       + f" ({self.plan['reason']})")

    def _note_interrupt(self, why: str, kind: str = "yield") -> None:
        """kind "yield": R07 went to a booking (why names it); "lost": the lease was gone (why says so in full)."""
        flying = self.heard(IN_FLIGHT_S)
        tail = f"; {len(flying)} sonde(s) in flight ({', '.join(f['serial'] for f in flying)}), resuming after" \
            if flying else ""
        text = f"released {self.s.receiver} for {why}" if kind == "yield" else why
        self.event(kind, text + tail, flying[0]["serial"] if flying else None)

    def _standalone_iq(self) -> None:
        """"Run now" on the R07 card, while R07 is free: lease it for the sweep only."""
        if self.holders(self.s.receiver):
            self.iq_note = f"{self.s.receiver} is in use; IQ check not run"
            return
        try:
            self.keeper.acquire()
        except LeaseError as exc:
            self.iq_note = f"IQ check not run: no lease on {self.s.receiver} ({exc})"
            return
        try:
            if not self.keeper.lost.is_set():
                self.iq_check("asked on the R07 card")
        finally:
            self.set_bias(False)
            self.keeper.release()

    # ---- controls (the page and the Brain)
    def start_now(self, minutes: float) -> dict[str, Any]:
        live = read_live(self.s)
        live.update(manual_until=iso(self.clock() + dt.timedelta(minutes=minutes)), paused_until=None)
        write_live(self.s, live)
        self.event("control", f"scan now for {minutes:g} min")
        self.wake.set()
        return self.status()

    def stop_now(self) -> dict[str, Any]:
        live = read_live(self.s)
        now = self.clock()
        plan = schedule.decide(live, [], now, True, self.s.release_before_s, self.s.no_start_within_s)
        until = plan.get("until") if plan.get("run") and isinstance(plan.get("until"), dt.datetime) else None
        live.update(manual_until=None, paused_until=iso(until or now + dt.timedelta(hours=2)))
        write_live(self.s, live)
        self.event("control", f"stopped from the page until {live['paused_until']}")
        self.wake.set()
        return self.status()

    def resume(self) -> dict[str, Any]:
        live = read_live(self.s)
        live.update(paused_until=None)
        write_live(self.s, live)
        self.wake.set()
        return self.status()

    def change(self, body: dict[str, Any]) -> dict[str, Any]:
        allowed = {"enabled", "windows", "always_when_idle", "upload", "callsign", "share_position"}
        bad = sorted(set(body) - allowed)
        if bad:
            raise ValueError(f"can't change {', '.join(bad)} here")
        live = write_live(self.s, {**read_live(self.s), **body})
        self.event("settings", "changed " + ", ".join(f"{k}={live[k]}" for k in sorted(body)))
        self.wake.set()
        return live

    def run(self) -> None:
        while not self.stopping.is_set():
            try:
                self.step()
            except Exception:                                     # noqa: BLE001 - the watch must keep going
                LOG.exception("step failed")
            self.wake.wait(5 if self.running() else 10)
            self.wake.clear()
        self.shutdown()

    def shutdown(self) -> None:
        self.let_go("off", "stopped")


def listen(port: int, watch: Watch) -> threading.Thread:
    """auto_rx's payload summaries on 127.0.0.1:port."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(("127.0.0.1", port))
    sock.settimeout(1.0)

    def loop() -> None:
        while not watch.stopping.is_set():
            try:
                data, _ = sock.recvfrom(65536)
            except socket.timeout:
                continue
            except OSError:
                return
            try:
                watch.on_packet(json.loads(data))
            except Exception:                                     # noqa: BLE001
                LOG.exception("payload summary not stored")
        sock.close()
    t = threading.Thread(target=loop, name="sonde-udp", daemon=True)
    t.start()
    return t


def _default_bias(serial: str, on: bool) -> None:
    from ..piratewatch.radio import hardware_blocked
    from ..scheduling.stepcapture import set_rtl_bias_tee
    if hardware_blocked():
        raise RuntimeError("bias tee control is disabled in tests/development")
    set_rtl_bias_tee(serial, on)


def _default_holders(serial: str) -> list[str]:
    from ..piratewatch.radio import NOT_ON_USB, default_holders
    found = default_holders(serial)
    return [] if found == [f"{serial} {NOT_ON_USB}"] else found


def jobs_client(client: BrokerClient, receiver: str, hours: float = 12) -> Callable[[], list[dict[str, Any]]]:
    def jobs() -> list[dict[str, Any]]:
        q = urllib.parse.urlencode({"receiver": receiver, "status": HOLDING, "hours_back": 0, "hours_ahead": hours})
        return client.call("GET", f"/v1/jobs?{q}").get("jobs") or []
    return jobs


def main(s: Settings) -> int:
    from .control import ControlServer
    token = read_token(s.broker_token_file)
    client = BrokerClient(s.broker_url, token)
    keeper = LeaseKeeper(client, s.receiver, s.lease_owner, None, s.lease_ttl_s, s.renew_every_s,
                         purpose="Sonde Watch (radiosonde_auto_rx, 400-406 MHz)", yields=True)
    store = Store(s.path("sonde.sqlite3"))
    watch = Watch(s, keeper, store, jobs_client(client, s.receiver), predict=predictor(s.predictor_url),
                  site_match=sites.sondehub_matcher(s.sondehub_url))
    control = ControlServer(s, token, watch)
    control.start()
    listen(s.summary_port, watch)

    def stop(*_: Any) -> None:
        watch.stopping.set()
        watch.wake.set()
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    LOG.info("Sonde Watch on %s, control 127.0.0.1:%s", s.receiver, s.control_port)
    watch.let_go("starting", "")                 # a lease or bias tee left over from before a restart
    watch.run()
    control.stop()
    store.close()
    return 0
