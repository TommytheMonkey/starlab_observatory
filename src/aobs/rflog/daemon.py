"""RF log watch: holds a receiver (OBS-R09) through the broker's ad-hoc lease, runs rtl_433 on it, and serves the
output lines to BlueWatch on 127.0.0.1 (BlueWatch's BLUEWATCH_RTL433_FEED). BlueWatch never touches the radio.

Who has the receiver is one setting, `owner` in <data_dir>/control.json:
  "rflog"        this watch leases it and runs rtl_433 (the pirate watch is released until resumed)
  "piratewatch"  the pirate watch has it; this watch holds nothing
  "none"         neither (both off)
set_owner() makes the handover in the safe order: the side giving the receiver up lets go first (lease released,
radio stopped), then the other side starts. It survives restarts: both control files are on disk.

lend() lends the receiver for a while without changing the owner: the Aircraft Tracker (aobs.adsb) borrows R09 that
way while its page is open and renews the lend every 30 s. The RF log lets go at once and takes the receiver back by
itself when the lend runs out, so a borrower that dies can never keep it off the air for longer than one lend.

Scheduled recordings always win, the same way as for the pirate watch: the broker caps the lease to end 30 s before
the next booked job on the receiver and a starting job ends the lease; the keeper notices (lost) and the watch stops
rtl_433 at once, then asks again after retry_lease_s. It never pre-empts anything: a refused lease is just a wait.
"""
from __future__ import annotations

import datetime as dt
import json
import logging
import os
import pathlib
import signal
import socket
import socketserver
import subprocess
import threading
import time
import urllib.error
import urllib.request
from typing import Any, Callable

from ..piratewatch.lease import BrokerClient, LeaseError, LeaseKeeper, read_token
from .config import Settings, parse_gain

LOG = logging.getLogger("aobs.rflog")
UTC = dt.timezone.utc
OWNERS = ("rflog", "piratewatch", "none")
BORROWERS = {"adsb": "the Aircraft Tracker"}     # who may borrow the receiver with lend(), and how the page names them
MAX_LEND_S = 900
ANTENNAS = {1: "M2 Eggbeater (135-150 MHz)", 2: "discone"}
FEED_HELLO = "rtl433"


def iso(t: dt.datetime) -> str:
    return t.astimezone(UTC).isoformat().replace("+00:00", "Z")


def rtl433_argv(s: Settings, gain: str | None = None) -> list[str]:
    """rtl_433 by serial (-d :OBS-R09), the output flags BlueWatch's parser expects: JSON decodes with level, plus
    rtl_433's own log lines (retunes, noise floor) for its band monitor. Receive only: rtl_433 has no transmit.
    gain "auto" leaves -g out (the tuner's AGC); otherwise -g <dB>."""
    gain = s.gain if gain is None else gain
    argv = [s.rtl_433, "-d", f":{s.receiver}", "-F", "json", "-F", "log", "-v", "-M", "level",
            "-M", f"noise:{int(s.noise_interval_s)}", "-s", s.sample_rate]
    if gain != "auto":
        argv += ["-g", gain]
    for f in s.frequencies:
        argv += ["-f", f]
    if len(s.frequencies) > 1:
        argv += ["-H", str(int(s.hop_s))]
    return argv


def antenna_name(s: Settings, port: int | None) -> str:
    return s.antenna if port is None else ANTENNAS[port]


# ------------------------------------------------------------ control file
def read_control(s: Settings) -> dict[str, Any]:
    try:
        ctl = json.loads(s.path("control.json").read_text())
    except (OSError, ValueError):
        ctl = {}
    if ctl.get("owner") not in OWNERS:
        ctl["owner"] = "none"
    if s.direct:                                     # no switch: a port saved by the page earlier means nothing now
        ctl["antenna_port"] = None
    elif ctl.get("antenna_port") not in ANTENNAS:
        ctl["antenna_port"] = s.antenna_port
    try:
        ctl["gain"] = parse_gain(ctl.get("gain", s.gain))
    except ValueError:
        ctl["gain"] = s.gain
    if ctl.get("lent_to") not in BORROWERS or not isinstance(ctl.get("lent_until"), str):
        ctl["lent_to"] = ctl["lent_until"] = None
    return ctl


def lent_now(ctl: dict[str, Any], now: dt.datetime) -> bool:
    """A lend that has not run out yet (an unreadable end time counts as run out)."""
    try:
        return bool(ctl.get("lent_to")) and dt.datetime.fromisoformat(ctl["lent_until"].replace("Z", "+00:00")) > now
    except (AttributeError, TypeError, ValueError):
        return False


def write_control(s: Settings, **fields: Any) -> dict[str, Any]:
    ctl = {**read_control(s), **fields}
    p = s.path("control.json")
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(ctl, indent=2))
    tmp.replace(p)
    return ctl


# ------------------------------------------------------------ feed to BlueWatch
class Feed:
    """127.0.0.1:<feed_port>. Each client gets a hello line ({"starlab_feed": "rtl433", "plan", "receiver"}) and then
    every line rtl_433 prints, as printed. Slow clients lose lines rather than slowing rtl_433. Nothing a client
    sends is read."""

    def __init__(self, s: Settings, port: int | None = None):
        self.s = s
        self._clients: list[socket.socket] = []
        self._lock = threading.Lock()
        feed = self

        class Handler(socketserver.BaseRequestHandler):
            def handle(self) -> None:
                self.request.settimeout(2)
                try:
                    self.request.sendall(feed.hello())
                except OSError:
                    return
                with feed._lock:
                    feed._clients.append(self.request)
                while True:          # keep the socket until the client goes; read nothing it sends
                    try:
                        if not self.request.recv(1024):
                            break
                    except socket.timeout:
                        continue
                    except OSError:
                        break
                with feed._lock:
                    if self.request in feed._clients:
                        feed._clients.remove(self.request)

        socketserver.ThreadingTCPServer.allow_reuse_address = True
        self.server = socketserver.ThreadingTCPServer(("127.0.0.1", s.feed_port if port is None else port), Handler)
        self.server.daemon_threads = True
        self.port = self.server.server_address[1]
        self._thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.5},
                                        name="rflog-feed", daemon=True)

    def hello(self) -> bytes:
        return (json.dumps({"starlab_feed": FEED_HELLO, "plan": list(self.s.frequencies),
                            "receiver": self.s.receiver}) + "\n").encode()

    def start(self) -> None:
        self._thread.start()

    def clients(self) -> int:
        with self._lock:
            return len(self._clients)

    def send(self, line: bytes) -> None:
        with self._lock:
            clients = list(self._clients)
        for c in clients:
            try:
                c.sendall(line)
            except OSError:
                with self._lock:
                    if c in self._clients:
                        self._clients.remove(c)
                try:
                    c.close()
                except OSError:
                    pass

    def stop(self) -> None:
        self.server.shutdown()
        self.server.server_close()


# ------------------------------------------------------------ the pirate watch, over its own control API
class Pirate:
    def __init__(self, url: str, token: str, timeout: float = 30.0):
        self.url, self.token, self.timeout = url.rstrip("/"), token, timeout

    def call(self, method: str, path: str, body: dict | None = None) -> dict[str, Any]:
        req = urllib.request.Request(self.url + path, method=method,
                                     data=json.dumps(body).encode() if body is not None else None,
                                     headers={"Authorization": f"Bearer {self.token}",
                                              "Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=self.timeout) as r:
            return json.loads(r.read() or b"{}")

    def status(self) -> dict[str, Any] | None:
        try:
            return self.call("GET", "/v1/piratewatch")
        except (urllib.error.URLError, OSError, ValueError):
            return None

    def release(self) -> dict[str, Any]:
        return self.call("POST", "/v1/piratewatch/release", {"minutes": 0})       # 0 = until resumed

    def resume(self) -> dict[str, Any]:
        return self.call("POST", "/v1/piratewatch/resume", {})


def pirate_summary(snap: dict[str, Any] | None) -> dict[str, Any]:
    if snap is None:
        return {"reachable": False}
    st = snap.get("status") if isinstance(snap.get("status"), dict) else snap
    ctl = snap.get("control") if isinstance(snap.get("control"), dict) else {}
    released = bool(st.get("released") or ctl.get("released"))
    return {"reachable": True, "state": st.get("state"), "receiver": st.get("receiver"),
            "lease_held": st.get("lease_held"), "released": released,
            # a timed release would hand the receiver back by itself: only "until resumed" counts as off
            "released_for_good": released and not (st.get("released_until") or ctl.get("until"))}


# ------------------------------------------------------------ the watch
class Watch:
    def __init__(self, s: Settings, keeper: LeaseKeeper, feed: Feed | None = None,
                 popen: Callable[..., subprocess.Popen] = subprocess.Popen,
                 bias_off: Callable[[str], None] | None = None,
                 bias_forced: Callable[[str], bool] | None = None,
                 holders: Callable[[str], list[str]] | None = None,
                 clock: Callable[[], dt.datetime] = lambda: dt.datetime.now(UTC),
                 sleep: Callable[[float], None] = time.sleep):
        self.s, self.keeper, self.feed = s, keeper, feed
        self.popen, self.clock, self.sleep = popen, clock, sleep
        self.bias_off = bias_off or _default_bias_off
        self.bias_forced = bias_forced or _default_bias_forced
        self.holders = holders or _default_holders
        self.proc: subprocess.Popen | None = None
        self.gain: str | None = None                # the gain rtl_433 was started with
        self.state, self.detail = "starting", ""
        self.retry_at = 0.0
        self.started_at = iso(clock())
        self.decodes = 0
        self.decodes_this_lease = 0
        self.last_decode_at: str | None = None
        self.stopping = threading.Event()
        self._reader: threading.Thread | None = None
        self._lock = threading.Lock()

    # ---- status
    def set_state(self, state: str, detail: str = "") -> None:
        if (state, detail) != (self.state, self.detail):
            LOG.info("%s%s", state, f": {detail}" if detail else "")
        self.state, self.detail = state, detail
        self.write_status()

    def status(self) -> dict[str, Any]:
        ctl = read_control(self.s)
        return {"at": iso(self.clock()), "pid": os.getpid(), "started_at": self.started_at,
                "state": self.state, "detail": self.detail, "receiver": self.s.receiver, "owner": ctl["owner"],
                "lent_to": ctl["lent_to"] if lent_now(ctl, self.clock()) else None,
                "lent_until": ctl["lent_until"] if lent_now(ctl, self.clock()) else None,
                "antenna_port": ctl["antenna_port"], "antenna": antenna_name(self.s, ctl["antenna_port"]),
                "antenna_direct": self.s.direct, "gain": ctl["gain"],
                "gain_running": self.gain if self.running() else None,
                "plan": list(self.s.frequencies), "hop_s": self.s.hop_s, "sample_rate": self.s.sample_rate,
                "lease_held": self.keeper.held,
                "lease_expires": iso(self.keeper.expires_at) if self.keeper.held and self.keeper.expires_at else None,
                "decodes": self.decodes, "last_decode_at": self.last_decode_at,
                "feed_clients": self.feed.clients() if self.feed else 0,
                "rtl433_pid": self.proc.pid if self.running() else None}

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

    def _read(self, proc: subprocess.Popen) -> None:
        for line in proc.stdout:                   # type: ignore[union-attr]
            if line.lstrip().startswith(b"{") and b'"model"' in line:
                with self._lock:
                    self.decodes += 1
                    self.decodes_this_lease += 1
                    self.last_decode_at = iso(self.clock())
            if self.feed:
                self.feed.send(line)

    def start_radio(self, gain: str | None = None) -> None:
        if self.bias_forced(self.s.receiver):
            raise RuntimeError(f"{self.s.receiver}'s EEPROM forces the bias tee on; not starting "
                               f"(clear it with rtl_eeprom -b 0, then replug)")
        self.bias_off(self.s.receiver)
        self.gain = self.s.gain if gain is None else gain
        argv = rtl433_argv(self.s, self.gain)
        LOG.info("starting %s", " ".join(argv))
        self.proc = self.popen(argv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                               start_new_session=True)
        self.decodes_this_lease = 0
        self._reader = threading.Thread(target=self._read, args=(self.proc,), name="rflog-rtl433", daemon=True)
        self._reader.start()

    def stop_radio(self) -> None:
        proc, self.proc = self.proc, None
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()

    def let_go(self, state: str, detail: str, retry_s: float = 0.0) -> None:
        self.stop_radio()
        self.keeper.release()
        self.retry_at = time.monotonic() + retry_s
        self.set_state(state, detail)

    # ---- one step of the loop
    def step(self) -> None:
        ctl = read_control(self.s)
        if ctl["owner"] != "rflog":
            if self.running() or self.keeper.token:
                self.let_go("off", "")
            who = {"piratewatch": "the pirate watch has", "none": "nobody is using"}[ctl["owner"]]
            self.set_state("off", f"{who} {self.s.receiver}")
            return
        if lent_now(ctl, self.clock()):
            if self.running() or self.keeper.token:
                self.let_go("lent", "")
            until = ctl["lent_until"][11:19]
            self.set_state("lent", f"{self.s.receiver} is lent to {BORROWERS[ctl['lent_to']]} until {until} UTC; "
                                   "the RF log takes it back after")
            return
        if self.state == "lent":                                  # the lend ended: back on the air at once
            self.retry_at = 0.0
        if self.running():
            if self.keeper.lost.is_set():
                return self.let_go("waiting", f"gave {self.s.receiver} up: {self.keeper.lost_reason}",
                                   self.s.retry_lease_s)
            if ctl["antenna_port"] != self.keeper.port:
                self.select_antenna(ctl["antenna_port"])
            if ctl["gain"] != self.gain:
                return self.change_gain(ctl["gain"])
            self.set_state("running", self.running_detail())
            return
        if self.proc is not None or self.keeper.token:          # rtl_433 ended on its own
            code = self.proc.returncode if self.proc is not None else None
            return self.let_go("error", f"rtl_433 stopped (exit {code}); retrying", self.s.retry_lease_s)
        if time.monotonic() < self.retry_at:
            return
        others = [h for h in self.holders(self.s.receiver)]
        if others:
            self.retry_at = time.monotonic() + self.s.retry_lease_s
            return self.set_state("waiting", f"{self.s.receiver} is open in {', '.join(others)}")
        self.keeper.port = ctl["antenna_port"]
        try:
            self.keeper.acquire()
        except LeaseError as exc:
            self.retry_at = time.monotonic() + self.s.retry_lease_s
            return self.set_state("waiting", f"no lease: {exc}")
        if self.keeper.lost.is_set():
            return self.let_go("waiting", self.keeper.lost_reason, self.s.retry_lease_s)
        try:
            self.start_radio(ctl["gain"])
        except Exception as exc:                                  # noqa: BLE001
            return self.let_go("blocked" if "bias tee" in str(exc) else "error", str(exc), self.s.retry_lease_s)
        self.sleep(2)
        if not self.running():
            return self.let_go("error", f"rtl_433 exited at start (exit {self.proc and self.proc.returncode}); "
                                        f"is {self.s.receiver} on USB?", self.s.retry_lease_s)
        self.set_state("running", self.running_detail())

    def running_detail(self) -> str:
        gain = "auto gain" if self.gain == "auto" else f"gain {self.gain} dB"
        return f"rtl_433 on {', '.join(self.s.frequencies)} ({antenna_name(self.s, self.keeper.port)}, {gain})"

    def change_gain(self, gain: str) -> None:
        """rtl_433 takes the gain only at start: restart it under the same lease (about 2 s off the air)."""
        LOG.info("gain %s -> %s: restarting rtl_433", self.gain, gain)
        self.stop_radio()
        try:
            self.start_radio(gain)
        except Exception as exc:                                  # noqa: BLE001
            return self.let_go("error", str(exc), self.s.retry_lease_s)
        self.sleep(2)
        if not self.running():
            return self.let_go("error", f"rtl_433 exited at start with gain {gain}", self.s.retry_lease_s)
        self.set_state("running", self.running_detail())

    def select_antenna(self, port: int) -> None:
        if not self.keeper.token:
            self.keeper.port = port
            return
        try:
            self.keeper.client.call("POST", f"/v1/lease/{self.keeper.token}/port", {"port": port})
            self.keeper.port = port
            LOG.info("ANTSW-01 -> port %s (%s)", port, ANTENNAS[port])
        except LeaseError as exc:
            LOG.warning("antenna port %s not selected: %s", port, exc)

    def run(self) -> None:
        try:
            while not self.stopping.is_set():
                self.step()
                self.stopping.wait(1.0)
        finally:
            self.shutdown()

    def shutdown(self) -> None:
        self.stop_radio()
        self.keeper.release()
        self.set_state("stopped")


# ------------------------------------------------------------ handover
def set_owner(s: Settings, watch_status: Callable[[], dict[str, Any]], pirate: Pirate, owner: str,
              wait_s: float = 20.0, poll: Callable[[float], None] = time.sleep) -> dict[str, Any]:
    """Make `owner` the one using the receiver. The side giving it up stops first; the other starts after."""
    if owner not in OWNERS:
        raise ValueError(f"owner must be one of {', '.join(OWNERS)}")
    before = read_control(s)["owner"]
    snap = pirate.status()
    pirate_here = snap is not None and pirate_summary(snap).get("receiver") in (None, s.piratewatch_receiver)
    notes: list[str] = []
    if owner in ("rflog", "none") and pirate_here and not pirate_summary(snap).get("released_for_good"):
        r = pirate.release()
        if not r.get("confirmed"):
            raise RuntimeError("the pirate watch has not confirmed the release yet; nothing changed, try again")
        notes.append("pirate watch released until resumed")
    elif snap is None and owner == "rflog":
        notes.append("pirate watch not reachable (not running?): nothing to release")
    write_control(s, owner=owner, owner_set_at=iso(dt.datetime.now(UTC)), owner_before=before)
    if owner != "rflog":
        deadline = time.monotonic() + wait_s
        while watch_status().get("lease_held") and time.monotonic() < deadline:
            poll(0.5)
        if watch_status().get("lease_held"):
            raise RuntimeError(f"the RF log has not let go of {s.receiver} yet; the pirate watch was not resumed")
    if owner == "piratewatch":
        if snap is None:
            raise RuntimeError("the pirate watch is not reachable (is starlab-pirate-watch running?); "
                               "the RF log is off")
        pirate.resume()
        notes.append("pirate watch resumed")
    return {"owner": owner, "before": before, "notes": notes}


def lend(s: Settings, watch_status: Callable[[], dict[str, Any]], to: str, seconds: float, wait_s: float = 20.0,
         poll: Callable[[float], None] = time.sleep,
         clock: Callable[[], dt.datetime] = lambda: dt.datetime.now(UTC)) -> dict[str, Any]:
    """Lend the receiver to `to` for `seconds` (renewing replaces the end time; 0 hands it back now). The owner setting
    is not touched. On a lend, waits until the RF log has let go of its lease, so the borrower can lease at once."""
    if to not in BORROWERS:
        raise ValueError(f"only {', '.join(BORROWERS)} can borrow {s.receiver}")
    if isinstance(seconds, bool) or not isinstance(seconds, (int, float)) or not 0 <= seconds <= MAX_LEND_S:
        raise ValueError(f"seconds must be 0-{MAX_LEND_S}")
    ctl = read_control(s)
    if seconds == 0:
        if ctl["lent_to"] in (None, to):
            write_control(s, lent_to=None, lent_until=None)
            if ctl["lent_to"]:
                LOG.info("%s handed %s back", to, s.receiver)
        return {"lent": False, "owner": ctl["owner"]}
    if lent_now(ctl, clock()) and ctl["lent_to"] != to:
        raise RuntimeError(f"{s.receiver} is lent to {BORROWERS[ctl['lent_to']]} already")
    until = iso(clock() + dt.timedelta(seconds=seconds))
    if not lent_now(ctl, clock()):
        LOG.info("%s lent to %s until %s", s.receiver, to, until)
    write_control(s, lent_to=to, lent_until=until)
    deadline = time.monotonic() + wait_s
    while watch_status().get("lease_held") and time.monotonic() < deadline:
        poll(0.5)
    held = bool(watch_status().get("lease_held"))
    return {"lent": True, "lent_to": to, "lent_until": until, "owner": ctl["owner"], "rflog_let_go": not held}


# ------------------------------------------------------------ defaults that touch hardware
def _default_bias_off(serial: str) -> None:
    from ..piratewatch.radio import default_bias_off
    default_bias_off(serial)


def _default_bias_forced(serial: str) -> bool:
    from ..piratewatch.radio import default_device_index, eeprom_bias_forced
    return bool(eeprom_bias_forced(default_device_index(serial), None))


def _default_holders(serial: str) -> list[str]:
    from ..piratewatch.radio import NOT_ON_USB, default_holders
    found = default_holders(serial)
    return [] if found == [f"{serial} {NOT_ON_USB}"] else found     # not on USB: rtl_433 says so itself


def main(s: Settings) -> int:
    from .control import ControlServer
    token = read_token(s.broker_token_file)
    keeper = LeaseKeeper(BrokerClient(s.broker_url, token), s.receiver, s.lease_owner, s.lease_port,
                         s.lease_ttl_s, s.renew_every_s, purpose="RF log (rtl_433 for BlueWatch)")
    feed = Feed(s)
    feed.start()
    watch = Watch(s, keeper, feed)
    pirate = Pirate(s.piratewatch_url, token)
    control = ControlServer(s, token, watch, pirate)
    control.start()

    def stop(*_: Any) -> None:
        watch.stopping.set()
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    LOG.info("RF log watch on %s, feed 127.0.0.1:%s, control 127.0.0.1:%s", s.receiver, feed.port, s.control_port)
    watch.run()
    control.stop()
    feed.stop()
    return 0
