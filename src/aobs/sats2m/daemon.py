"""2m Sats watch (Watches › 2m Sats): the 2 m amateur satellites on OBS-R05.

Two loops:
  - planner (every plan_every_s): predicts each target's passes from Starlab's own orbital elements, checks the
    target's status (status.py: SatNOGS DB / AMSAT, daily) and, for AO-7, sunlight; books the wanted passes within
    book_ahead_h through Starlab's scheduler (POST /v1/scheduler/manual: an ordinary R05 recording at the watch's
    gain and rate, IQ kept, the downlink's decoders and FM audio with Doppler run by Starlab afterwards); then reads
    what came of past passes (harvest.py), runs gr-satellites on AO-73's, the Doppler-tracked signal test on every
    one (tracked.py), and names each pass's outcome, asking SatNOGS Network whether others heard it.
    Gates (targets.gate): the ISS only inside announced windows; SONATE-2 and NO-44 only when SatNOGS Network heard
    them lately (SONATE-2 also inside an announced activation window).
  - radio (the idle job): between bookings, Direwolf on 144.390 MHz under an ad-hoc broker lease that yields
    (rtl_fm | direwolf, receive only). It won't start within no_start_within_s of a booking on R05 and lets R05 go
    release_before_s before one; the broker's 30 s cap is the backstop.
Taking R05: lease -> nothing else holds it -> its EEPROM must not force the bias tee on (rtl_eeprom read) -> bias tee
off by serial -> rtl_fm (no -T) | direwolf. Letting go: both stopped -> bias tee off -> lease released.
USB: when R05 is gone from USB or rtl_fm fails usb_cycle_after times in a row, usb.py power-cycles R05's own hub port
(3-8.4 port 2, uhubctl -e) under its checks, at most usb_cycles_per_hour.
Receive only: no APRS-IS, no SatNOGS or FUNcube upload, nothing with the station's position leaves the machine.
Status in <data_dir>/status-watch.json and on 127.0.0.1:control_port (/v1/sats2m, the broker token).
"""
from __future__ import annotations

import datetime as dt
import json
import logging
import os
import pathlib
import signal
import subprocess
import threading
import time
import urllib.parse
from typing import Any, Callable

from ..piratewatch.lease import BrokerClient, LeaseError, LeaseKeeper, read_token
from ..sonde import schedule as sched
from . import aprs, planner, status as tstatus
from .config import Settings, read_live, write_live
from .harvest import harvest
from .store import Store, iso
from .targets import TARGETS, enabled, with_live
from .usb import UsbRecovery

LOG = logging.getLogger("aobs.sats2m")
UTC = dt.timezone.utc
HOLDING = "scheduled,preparing,recording"
SHOW_AHEAD_H = 24.0
HEALTHY_S = 120.0              # rtl_fm ran this long: its next failure is not "in a row"


class Watch:
    def __init__(self, s: Settings, keeper: LeaseKeeper, store: Store, jobs: Callable[[], list[dict[str, Any]]],
                 api: Callable[..., dict[str, Any]] | None = None,
                 popen: Callable[..., subprocess.Popen] = subprocess.Popen,
                 bias_off: Callable[[str], None] | None = None,
                 bias_forced: Callable[[str], "bool | None"] | None = None,
                 holders: Callable[[str], list[str]] | None = None,
                 usb: UsbRecovery | None = None,
                 passes: Callable[[list[int], dt.datetime, float], list[dict[str, Any]]] | None = None,
                 sunlit: Callable[[dict[str, Any]], float | None] | None = None,
                 doppler: Callable[..., Any] | None = None,
                 status_fetch: Callable[[str], Any] | None = None,
                 network_fetch: Callable[[str], tuple[Any, "str | None"]] | None = None,
                 clock: Callable[[], dt.datetime] = lambda: dt.datetime.now(UTC),
                 sleep: Callable[[float], None] = time.sleep, monotonic: Callable[[], float] = time.monotonic):
        self.s, self.keeper, self.store, self.jobs, self.api, self.popen = s, keeper, store, jobs, api, popen
        self.bias_off = bias_off or _default_bias_off
        self.bias_forced = bias_forced or (lambda serial: _default_bias_forced(serial, s))
        self.holders = holders or _default_holders
        self.usb = usb or UsbRecovery(s)
        self.passes_fn, self.sunlit_fn, self.doppler = passes, sunlit, doppler
        self.status_fetch, self.network_fetch = status_fetch, network_fetch
        self.clock, self.sleep, self.mono = clock, sleep, monotonic
        self.procs: list[subprocess.Popen] = []
        self.state, self.detail = "starting", ""
        self.retry_at = 0.0
        self.started_at = iso(clock())
        self.books: list[dict[str, Any]] = []
        self.books_at: float | None = None
        self.books_error = ""
        self.bias_state = "unknown"
        self.held_since: str | None = None
        self.fails = 0
        self.started_mono = 0.0
        self.usb_note = ""
        self.plan_rows: list[dict[str, Any]] = []
        self.plan_at: str | None = None
        self.plan_error = ""
        self.refused: dict[str, str] = {}             # pass_id -> why Starlab refused it (not retried)
        self.tstatus: dict[str, Any] = tstatus.cached(s)
        self.tail = aprs.LogTail(s.path("aprs-log"))
        self.wake = threading.Event()
        self.stopping = threading.Event()
        self._lock = threading.Lock()

    # ---- status
    def set_state(self, state: str, detail: str = "") -> None:
        if (state, detail) != (self.state, self.detail):
            LOG.info("%s%s", state, f": {detail}" if detail else "")
        self.state, self.detail = state, detail
        self.write_status()

    def event(self, kind: str, text: str) -> None:
        LOG.info("%s: %s", kind, text)
        self.store.event(iso(self.clock()), kind, text)

    def badge(self) -> str:
        if self.state == "recording":
            return "pass"
        return {"aprs": "aprs", "waiting": "waiting", "yielding": "pass", "off": "off"}.get(self.state, self.state)

    def status(self) -> dict[str, Any]:
        try:
            live = read_live(self.s)
        except ValueError as exc:
            live = {"error": str(exc)}
        now = self.clock()
        nxt = next((r for r in self.plan_rows if r["decision"] in ("book", "booked") and
                    planner._t(r["los"]) > now), None)
        nb = next((b for b in self.books if b["end"] > now), None)
        return {"at": iso(now), "pid": os.getpid(), "started_at": self.started_at, "state": self.state,
                "badge": self.badge(), "detail": self.detail, "receiver": self.s.receiver, "antenna": self.s.antenna,
                "gain_db": self.s.gain_db, "sample_rate_hz": self.s.sample_rate_hz, "aprs_hz": self.s.aprs_hz,
                "lease_held": self.keeper.held, "held_since": self.held_since, "bias_tee": self.bias_state,
                "aprs_running": self.running(), "next_pass": nxt,
                "next_booking": {"title": nb["title"], "start": iso(nb["start"]), "end": iso(nb["end"])} if nb else None,
                "schedule_note": self.books_error, "plan_at": self.plan_at, "plan_error": self.plan_error,
                "usb_note": self.usb_note, "usb_port": self.s.usb_port, "settings": live, "data_dir": self.s.data_dir}

    def write_status(self) -> None:
        p = self.s.path("status-watch.json")
        try:
            p.parent.mkdir(parents=True, exist_ok=True)
            tmp = p.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.status(), indent=2, default=str))
            tmp.replace(p)
        except OSError as exc:
            LOG.warning("status-watch.json not written: %s", exc)

    # ---- R05's bookings
    def refresh_bookings(self, force: bool = False) -> bool:
        if not force and self.books_at is not None and self.mono() - self.books_at < self.s.bookings_every_s:
            return True
        try:
            self.books = sched.bookings(self.jobs(), self.clock())
            self.books_at, self.books_error = self.mono(), ""
            return True
        except Exception as exc:                                  # noqa: BLE001
            self.books_error = f"can't read {self.s.receiver}'s schedule: {exc}"
            LOG.warning("%s", self.books_error)
            return False

    def booked_within(self, seconds: float) -> bool:
        now = self.clock()
        return any(b["start"] - dt.timedelta(seconds=seconds) <= now < b["end"] for b in self.books)

    def decide(self, live: dict[str, Any]) -> dict[str, Any]:
        if not live.get("enabled", True):
            return {"run": False, "state": "off", "reason": "the 2m Sats watch is turned off"}
        if not live.get("idle_aprs", True):
            return {"run": False, "state": "waiting", "reason": "idle APRS is off; R05 is free between passes"}
        now = self.clock()
        margin = self.s.release_before_s if self.running() else self.s.no_start_within_s
        for b in self.books:
            if b["start"] - dt.timedelta(seconds=margin) <= now < b["end"]:
                return {"run": False, "state": "yielding", "booking": b,
                        "reason": f"{b['title']} at {b['start']:%H:%M}Z"}
        return {"run": True, "state": "aprs", "reason": f"APRS {self.s.aprs_hz / 1e6:.3f} MHz between passes"}

    # ---- the idle job's processes
    def running(self) -> bool:
        return bool(self.procs) and all(p.poll() is None for p in self.procs)

    def start_aprs(self) -> None:
        logdir = self.s.path("aprs-log")
        logdir.mkdir(parents=True, exist_ok=True)
        conf = self.s.path("direwolf.conf")
        conf.write_text(aprs.conf_text())
        LOG.info("idle APRS: rtl_fm on %s %.3f MHz %.1f dB | direwolf (receive only)", self.s.receiver,
                 self.s.aprs_hz / 1e6, self.s.gain_db)
        rtl = self.popen(aprs.rtl_fm_argv(self.s), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                         stdin=subprocess.DEVNULL, start_new_session=True)
        dw = self.popen(aprs.direwolf_argv(self.s, conf, logdir), stdin=rtl.stdout, stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL, start_new_session=True, cwd=str(logdir))
        if rtl.stdout is not None:
            rtl.stdout.close()                                    # direwolf owns the pipe now
        self.procs = [rtl, dw]

    def stop_aprs(self) -> None:
        procs, self.procs = self.procs, []
        for p in procs:
            if p.poll() is None:
                try:
                    os.killpg(p.pid, signal.SIGTERM)
                except (ProcessLookupError, PermissionError):
                    p.terminate()
        for p in procs:
            try:
                p.wait(timeout=10)
            except subprocess.TimeoutExpired:
                p.kill()
                p.wait()

    def let_go(self, state: str, detail: str, retry_s: float = 0.0) -> None:
        had = self.keeper.token is not None or self.running()
        self.stop_aprs()
        self.read_packets()
        if had:
            for _ in range(10):
                if not [h for h in self.holders(self.s.receiver) if "not on USB" not in h]:
                    break
                self.sleep(1)
            self._bias_off()
        self.keeper.release()
        self.held_since = None
        self.retry_at = self.mono() + retry_s
        self.set_state(state, detail)

    def _bias_off(self) -> bool:
        try:
            self.bias_off(self.s.receiver)
            self.bias_state = "off"
            return True
        except Exception as exc:                                  # noqa: BLE001
            self.bias_state = f"error: {exc}"
            LOG.warning("bias tee off on %s failed: %s", self.s.receiver, exc)
            return False

    def read_packets(self) -> int:
        try:
            rows = self.tail.read()
        except Exception as exc:                                  # noqa: BLE001
            LOG.warning("direwolf log not read: %s", exc)
            return 0
        return self.store.add_packets("idle", rows, None, None) if rows else 0

    # ---- USB
    def try_usb(self, why: str) -> None:
        self.stop_aprs()
        r = self.usb.recover(self.booked_within)
        self.usb_note = f"{why}: {r['why']}" + ("" if r.get("back") else f"; {self.s.receiver} not back")
        self.event("usb", self.usb_note)
        if r.get("ok"):
            self.fails = 0

    # ---- one step of the radio loop
    def step(self) -> None:
        try:
            live = read_live(self.s)
        except ValueError as exc:
            if self.running() or self.keeper.token:
                self.let_go("error", str(exc), self.s.retry_s)
            return self.set_state("error", str(exc))
        fresh = self.refresh_bookings(force=not self.running())
        if self.running():
            self.read_packets()
        plan = self.decide(live)
        if self.running() or self.keeper.token:
            return self._step_held(plan)
        if not plan["run"]:
            return self.set_state(plan["state"], plan["reason"])
        if not fresh and self.books_at is None:
            return self.set_state("waiting", self.books_error + f"; not taking {self.s.receiver} without it")
        if self.mono() < self.retry_at:
            return
        if not self.usb.present():
            self.set_state("error", f"{self.s.receiver} is not on USB at {self.s.usb_port}")
            self.try_usb(f"{self.s.receiver} gone from USB")
            self.retry_at = self.mono() + self.s.retry_s
            return
        others = [h for h in self.holders(self.s.receiver) if "not on USB" not in h]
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
        self.held_since = iso(self.clock())
        try:
            forced = self.bias_forced(self.s.receiver)
        except Exception as exc:                                  # noqa: BLE001
            return self.let_go("error", f"could not read {self.s.receiver}'s EEPROM: {exc}", self.s.retry_s)
        if forced:
            self.event("error", f"{self.s.receiver}'s EEPROM forces the bias tee on; not using it "
                                "(clear it with rtl_eeprom -b 0, then replug)")
            return self.let_go("error", "EEPROM forces the bias tee on: R05 must keep its bias tee off", 3600)
        if not self._bias_off():
            return self.let_go("error", f"bias tee would not switch off: {self.bias_state}", self.s.retry_s)
        try:
            self.start_aprs()
        except Exception as exc:                                  # noqa: BLE001
            return self.let_go("error", f"rtl_fm / direwolf did not start: {exc}", self.s.retry_s)
        self.started_mono = self.mono()
        self.sleep(3)
        if not self.running():
            return self._failed("rtl_fm / direwolf stopped right after starting")
        self.set_state("aprs", f"Direwolf on {self.s.aprs_hz / 1e6:.3f} MHz ({plan['reason']})")

    def _failed(self, why: str) -> None:
        # failures in a row: a radio that ran HEALTHY_S since its last start begins a fresh count
        self.fails = 1 if self.mono() - self.started_mono > HEALTHY_S else self.fails + 1
        if self.fails >= self.s.usb_cycle_after:
            self.let_go("error", f"{why} ({self.fails} times in a row)", 0)
            self.try_usb(f"{why}, {self.fails} times in a row")
            self.retry_at = self.mono() + self.s.retry_s
            return
        self.let_go("error", f"{why} ({self.fails} in a row); retrying", self.s.retry_s)

    def _step_held(self, plan: dict[str, Any]) -> None:
        if self.keeper.lost.is_set():
            return self.let_go("yielding", f"gave {self.s.receiver} up: {self.keeper.lost_reason}", self.s.retry_s)
        if not plan["run"]:
            if plan["state"] == "yielding":
                self.event("yield", f"released {self.s.receiver} for {plan['reason']}")
            return self.let_go(plan["state"], plan["reason"])
        if not self.running():
            return self._failed("rtl_fm / direwolf stopped")
        self.set_state("aprs", f"Direwolf on {self.s.aprs_hz / 1e6:.3f} MHz ({plan['reason']})")

    # ---- planning and booking
    def plan_once(self) -> list[dict[str, Any]]:
        live = read_live(self.s)
        now = self.clock()
        if self.status_fetch is not None and self._status_stale(now):
            self.tstatus = tstatus.refresh(self.s, TARGETS, self.status_fetch, lambda: now, self.network_fetch)
        targets = [(with_live(t, live), enabled(t, live)) for t in TARGETS]
        # from 30 min back, so a pass being recorded now is still listed
        passes = self.passes_fn([t.norad for t, _ in targets], now - dt.timedelta(minutes=30), SHOW_AHEAD_H + 0.5) \
            if self.passes_fn else []
        sun = {}
        for p in passes:
            t = next((t for t, _ in targets if t.norad == p["norad"]), None)
            if t is not None and t.sunlit_only and self.sunlit_fn is not None:
                sun[planner.pass_id(p["norad"], p["aos"])] = self.sunlit_fn(p)
        self.refresh_bookings(force=True)
        jobs = self.jobs()
        ours = self.store.ours(iso(now - dt.timedelta(hours=1)))
        rows = planner.plan(targets, passes, self.tstatus, sun, jobs, ours, now, self.s.book_ahead_h,
                            self.s.pre_aos_s, self.s.post_los_s)
        if live.get("enabled", True) and live.get("booking", True) and self.api is not None:
            for r in rows:
                if r["decision"] == "book" and r["pass_id"] in self.refused:
                    r.update(decision="skip", why=self.refused[r["pass_id"]])
                elif r["decision"] == "book":
                    self._book(next(t for t, _ in targets if t.key == r["target"]), r)
        self.plan_rows, self.plan_at, self.plan_error = rows, iso(now), ""
        return rows

    def _status_stale(self, now: dt.datetime) -> bool:
        times = [planner._t(v["checked_at"]) for v in self.tstatus.values() if v.get("checked_at")]
        return not times or now - min(times) > dt.timedelta(hours=self.s.status_every_h) or \
            set(self.tstatus) != {t.key for t in TARGETS}

    def _book(self, t: Any, r: dict[str, Any]) -> None:
        form = planner.form(t, r, self.s)
        try:
            res = self.api("POST", "/v1/scheduler/manual", {"form": form})
        except LeaseError as exc:
            r.update(decision="skip", why=f"Starlab refused: {exc}"[:300])
            if exc.status in (400, 409):                          # a duplicate, a clash: asking again won't help
                self.refused[r["pass_id"]] = r["why"]
            self.event("booking", f"{t.name} {r['aos'][:16]}Z not booked: {exc}")
            return
        job_id = res.get("job_id") or ((res.get("jobs") or [{}])[0]).get("job_id")
        if not job_id:
            r.update(decision="skip", why="Starlab answered without a job id")
            return
        self.store.add_booking(r, job_id, iso(self.clock()))
        r.update(decision="booked", job_id=job_id)
        self.event("booking", f"booked {t.name} {r['aos'][11:16]}Z max {r['max_elevation_deg']}° on "
                              f"{self.s.receiver} ({job_id})")
        self.books_at = None                                      # re-read R05's bookings on the next step
        self.wake.set()

    def harvest_once(self) -> int:
        n = 0
        now = self.clock()
        for b in self.store.unharvested(iso(now)):
            try:
                job = self.api("GET", f"/v1/jobs/{urllib.parse.quote(b['job_id'])}") if self.api else None
            except LeaseError as exc:
                if exc.status == 404:
                    job = None
                else:
                    LOG.warning("job %s not read: %s", b["job_id"], exc)
                    continue
            try:
                done = harvest(self.s, self.store, b, job, self.doppler, now, self._pass_evidence)
            except Exception as exc:                              # noqa: BLE001
                LOG.exception("harvest of %s failed", b["pass_id"])
                self.store.set_booking(b["pass_id"], error=f"harvest failed: {exc}"[:300])
                continue
            if done is not None:
                n += 1
                self.event("pass", f"{b['name']} {b['aos'][11:16]}Z: " + ", ".join(
                    f"{k} {v}" for k, v in done.items() if not isinstance(v, dict) and v not in (None, 0, 0.0)))
        return n

    def _pass_evidence(self, t: Any, aos: dt.datetime, los: dt.datetime) -> dict[str, Any] | None:
        if self.network_fetch is None:
            return None
        return tstatus.pass_evidence(self.s, t, aos, los, self.network_fetch, self.clock())

    def planner_loop(self) -> None:
        while not self.stopping.is_set():
            try:
                self.plan_once()
            except Exception as exc:                              # noqa: BLE001
                self.plan_error = f"planning failed: {exc}"
                LOG.exception("planning failed")
            try:
                self.harvest_once()
            except Exception:                                     # noqa: BLE001
                LOG.exception("harvest failed")
            self.write_status()
            self.stopping.wait(self.s.plan_every_s)

    # ---- controls (the page, the R05 card, the Brain)
    def change(self, body: dict[str, Any]) -> dict[str, Any]:
        allowed = {"enabled", "idle_aprs", "booking", "targets"}
        bad = sorted(set(body) - allowed)
        if bad:
            raise ValueError(f"can't change {', '.join(bad)} here")
        cur = read_live(self.s)
        if "targets" in body:
            merged = dict(cur["targets"])
            for k, v in (body["targets"] or {}).items():
                merged[k] = {**merged.get(k, {}), **(v or {})}
            body = {**body, "targets": merged}
        live = write_live(self.s, {**cur, **body})
        self.event("settings", "changed " + ", ".join(sorted(body)))
        self.wake.set()
        return live

    def run(self) -> None:
        threading.Thread(target=self.planner_loop, name="sats2m-planner", daemon=True).start()
        while not self.stopping.is_set():
            try:
                self.step()
            except Exception:                                     # noqa: BLE001
                LOG.exception("step failed")
            self.wake.wait(5 if self.running() else 10)
            self.wake.clear()
        self.let_go("off", "stopped")


# ---- the real world (tests inject fakes)
def _default_bias_off(serial: str) -> None:
    from ..piratewatch.radio import default_bias_off
    default_bias_off(serial)


def _default_bias_forced(serial: str, s: Settings) -> bool | None:
    from ..piratewatch.radio import default_device_index, eeprom_bias_forced
    return eeprom_bias_forced(default_device_index(serial), s.tool_prefix or None)


def _default_holders(serial: str) -> list[str]:
    from ..piratewatch.radio import default_holders
    return default_holders(serial)


def jobs_client(client: BrokerClient, receiver: str, hours: float) -> Callable[[], list[dict[str, Any]]]:
    def jobs() -> list[dict[str, Any]]:
        q = urllib.parse.urlencode({"receiver": receiver, "status": HOLDING, "hours_back": 1, "hours_ahead": hours})
        return client.call("GET", f"/v1/jobs?{q}").get("jobs") or []
    return jobs


def location(client: BrokerClient) -> tuple[float, float, float]:
    """The observatory's position from Starlab's settings: kept in memory for predictions and Doppler, never written."""
    o = ((client.call("GET", "/v1/config/observatory").get("current") or {}).get("data") or {})
    if o.get("latitude") is None or o.get("longitude") is None:
        raise RuntimeError("Starlab has no observatory position (Settings → Observatory)")
    return float(o["latitude"]), float(o["longitude"]), float(o.get("elevation_m") or 0)


def sky(s: Settings, client: BrokerClient) -> tuple[Callable[..., Any], Callable[..., Any], Callable[..., Any]]:
    """passes(norads, start, hours), sunlit(pass row), doppler(norad, start, duration_s, hz) on Starlab's elements."""
    from ..satellites import predict
    from ..scheduling.fmaudio import doppler_curve, elements_record
    from .sun import sunlit_fraction
    here: dict[str, Any] = {}

    def loc() -> tuple[float, float, float]:
        if "loc" not in here:
            here["loc"] = location(client)
        return here["loc"]

    def elements() -> dict[int, Any]:
        return predict.load_elements(pathlib.Path(s.starlab_data_root))

    def passes(norads: list[int], start: dt.datetime, hours: float) -> list[dict[str, Any]]:
        return predict.predict_passes(elements(), norads, *loc(), start, hours, 0.0)

    def sunlit(p: dict[str, Any]) -> float | None:
        e = elements().get(int(p["norad"]))
        if e is None:
            return None
        return sunlit_fraction(elements_record(e), planner._t(p["aos"]), planner._t(p["los"]))

    def doppler(norad: int, start: dt.datetime, duration_s: float, hz: float) -> Any:
        e = elements().get(int(norad))
        if e is None:
            return None
        return doppler_curve(elements_record(e), *loc(), start, duration_s, hz)
    return passes, sunlit, doppler


def main(s: Settings) -> int:
    from .control import ControlServer
    token = read_token(s.broker_token_file)
    client = BrokerClient(s.broker_url, token)
    keeper = LeaseKeeper(client, s.receiver, s.lease_owner, None, s.lease_ttl_s, s.renew_every_s,
                         purpose="2m Sats (idle APRS 144.390 between passes)", yields=True)
    store = Store(s.path("sats2m.sqlite3"))
    passes, sunlit, doppler = sky(s, client)
    watch = Watch(s, keeper, store, jobs_client(client, s.receiver, s.book_ahead_h + 1), api=client.call,
                  passes=passes, sunlit=sunlit, doppler=doppler, status_fetch=tstatus.http_json,
                  network_fetch=tstatus.http_page)
    control = ControlServer(s, token, watch)
    control.start()

    def stop(*_: Any) -> None:
        watch.stopping.set()
        watch.wake.set()
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    LOG.info("2m Sats on %s, control 127.0.0.1:%s", s.receiver, s.control_port)
    watch.let_go("starting", "")                 # a lease or bias tee left over from before a restart
    watch.run()
    control.stop()
    store.close()
    return 0
