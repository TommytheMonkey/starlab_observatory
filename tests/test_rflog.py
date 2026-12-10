"""RF log watch (aobs.rflog): rtl_433 on OBS-R09 under a broker lease, decodes fed to BlueWatch on loopback,
the R09 handover with the pirate watch, and yielding to scheduled recordings."""
from __future__ import annotations

import datetime as dt
import io
import json
import pathlib
import socket
import time
import urllib.error
import urllib.request

import pytest

from aobs.piratewatch.lease import LeaseError, LeaseKeeper
from aobs.rflog import config, control, daemon

ROOT = pathlib.Path(__file__).resolve().parents[1]
UTC = dt.timezone.utc
TOKEN = "t" * 40
DECODE = b'{"time":"2026-12-04 20:00:00","model":"Acurite-Tower","id":1,"temperature_C":3.5,"freq":433.92,"rssi":-7.0}\n'


class FakeBroker:
    def __init__(self, refuse: str | None = None):
        self.calls: list[tuple] = []
        self.refuse = refuse

    def call(self, method, path, body=None):
        self.calls.append((method, path, body))
        if method == "POST" and path == "/v1/lease":
            if self.refuse:
                raise LeaseError(self.refuse, 409)
            exp = dt.datetime.now(UTC) + dt.timedelta(seconds=120)
            return {"token": "L1", "expires_at": exp.isoformat(), "receiver": body["receiver"], "port": body["port"]}
        if path.endswith("/renew"):
            return {"expires_at": (dt.datetime.now(UTC) + dt.timedelta(seconds=120)).isoformat()}
        return {}


class FakeProc:
    pid = 4242

    def __init__(self, lines=(DECODE,), exits=False):
        self.stdout = io.BytesIO(b"".join(lines))
        self.returncode = 1 if exits else None
        self.terminated = False

    def poll(self):
        return self.returncode

    def terminate(self):
        self.terminated = True
        self.returncode = -15

    def wait(self, timeout=None):
        return self.returncode

    def kill(self):
        self.returncode = -9


class FakePirate:
    def __init__(self, state="sweeping", released=False, until=None, confirm=True, reachable=True):
        self.snap = {"receiver": "OBS-R09", "state": state, "lease_held": not released, "released": released,
                     "released_until": until}
        self.confirm, self.reachable = confirm, reachable
        self.log: list[str] = []

    def status(self):
        return dict(self.snap) if self.reachable else None

    def release(self):
        self.log.append("release")
        if self.confirm:
            self.snap.update(state="released", released=True, released_until=None, lease_held=False)
        return {**self.snap, "confirmed": self.confirm}

    def resume(self):
        self.log.append("resume")
        self.snap.update(state="sweeping", released=False, released_until=None)
        return self.snap


@pytest.fixture
def s(tmp_path):
    return config.Settings(data_dir=str(tmp_path), retry_lease_s=60)


def make(s, broker=None, procs=None, holders=(), forced=False, events=None):
    events = events if events is not None else []
    broker = broker or FakeBroker()
    keeper = LeaseKeeper(broker, s.receiver, s.lease_owner, s.lease_port, s.lease_ttl_s, 3600)
    procs = list(procs if procs is not None else [FakeProc()])

    def popen(argv, **kw):
        events.append(("popen", argv))
        return procs.pop(0)
    w = daemon.Watch(s, keeper, popen=popen, bias_off=lambda r: events.append(("bias_off", r)),
                     bias_forced=lambda r: forced, holders=lambda r: list(holders), sleep=lambda x: None)
    return w, broker, events


def test_rtl433_by_serial_with_the_flags_bluewatch_parses():
    argv = daemon.rtl433_argv(config.Settings())
    assert argv[:3] == ["rtl_433", "-d", ":OBS-R09"]
    for flag in (["-F", "json"], ["-F", "log"], ["-M", "level"], ["-M", "noise:5"], ["-s", "1000k"], ["-H", "15"]):
        assert any(argv[i:i + 2] == flag for i in range(len(argv))), flag
    assert [argv[i + 1] for i, a in enumerate(argv) if a == "-f"] == ["433.92M", "315M", "433.92M", "915M"]
    assert not any(a in argv for a in ("-T", "-w", "-W"))          # no bias tee option, nothing written anywhere


def test_off_by_default_and_never_leases(s):
    w, broker, events = make(s)
    w.step()
    assert w.state == "off" and broker.calls == [] and events == []


def test_owner_rflog_leases_port_2_bias_off_then_rtl433(s):
    daemon.write_control(s, owner="rflog")
    w, broker, events = make(s)
    w.step()
    assert broker.calls[0][:2] == ("POST", "/v1/lease")
    assert broker.calls[0][2]["receiver"] == "OBS-R09" and broker.calls[0][2]["port"] == 2
    assert [e[0] for e in events] == ["bias_off", "popen"]
    assert w.state == "running" and w.keeper.held
    time.sleep(0.1)
    assert w.decodes == 1 and w.status()["last_decode_at"]
    st = json.loads(s.path("status.json").read_text())
    assert st["state"] == "running" and st["owner"] == "rflog" and st["antenna_port"] == 2


def test_direct_antenna_leases_no_switch_port(tmp_path):
    # 2026-12-08: ANTSW-01 bypassed, R09 wired straight to the discone (via the LaNA); a stale port in control.json from
    # the page is ignored, and the broker is never asked for a port (it would refuse one for a receiver it doesn't switch)
    s = config.Settings(data_dir=str(tmp_path), antenna_port="direct", antenna="discone (via the LaNA)").validate()
    daemon.write_control(s, owner="rflog", antenna_port=2)
    w, broker, events = make(s)
    w.step()
    assert broker.calls[0][:2] == ("POST", "/v1/lease") and broker.calls[0][2].get("port") is None
    st = w.status()
    assert w.state == "running" and st["antenna_port"] is None and st["antenna_direct"] is True
    assert st["antenna"] == "discone (via the LaNA)" and "discone (via the LaNA)" in w.detail
    w.step()                                                  # nothing tries to select a port while running
    assert not any("/port" in c[1] for c in broker.calls)
    srv = control.ControlServer(s, TOKEN, w, FakePirate(), port=0)
    srv.start()
    try:
        code, out = _call(srv.port, "POST", "/v1/rflog/antenna", {"port": 2})
        assert code == 409 and "wired directly" in out["detail"]
        code, snap = _call(srv.port, "GET", "/v1/rflog")
        assert snap["antennas"] == {} and snap["coverage_note"] == "" and snap["status"]["antenna_direct"] is True
    finally:
        srv.stop()


def test_scheduled_recording_takes_the_receiver_and_the_watch_waits(s):
    daemon.write_control(s, owner="rflog")
    w, broker, events = make(s)
    w.step()
    proc = w.proc
    w.keeper._lose("lease ends in 10 s (scheduled job ahead)")
    w.step()
    assert proc.terminated and w.proc is None and w.keeper.token is None
    assert ("DELETE", "/v1/lease/L1", None) in broker.calls
    assert w.state == "waiting" and "scheduled job" in w.detail
    n = len(broker.calls)
    w.step()                                     # within retry_lease_s: no new lease asked
    assert len(broker.calls) == n


def test_a_refused_lease_is_a_wait_never_a_fight(s):
    daemon.write_control(s, owner="rflog")
    w, broker, events = make(s, broker=FakeBroker(refuse="OBS-R09 is reserved for a scheduled recording starting x"))
    w.step()
    assert w.state == "waiting" and "reserved" in w.detail and events == []
    assert [c[1] for c in broker.calls] == ["/v1/lease"]


def test_another_program_on_the_dongle_means_wait(s):
    daemon.write_control(s, owner="rflog")
    w, broker, events = make(s, holders=["sdrpp_server[99]"])
    w.step()
    assert w.state == "waiting" and "sdrpp_server" in w.detail and broker.calls == [] and events == []


def test_forced_bias_tee_blocks_and_gives_the_lease_back(s):
    daemon.write_control(s, owner="rflog")
    w, broker, events = make(s, forced=True)
    w.step()
    assert w.state == "blocked" and not any(e[0] == "popen" for e in events)
    assert ("DELETE", "/v1/lease/L1", None) in broker.calls


def test_rtl433_exiting_at_start_releases(s):
    daemon.write_control(s, owner="rflog")
    w, broker, events = make(s, procs=[FakeProc(exits=True)])
    w.step()
    assert w.state == "error" and "on USB" in w.detail and w.keeper.token is None


def test_handing_r09_to_the_pirate_watch_stops_the_radio_first(s):
    daemon.write_control(s, owner="rflog")
    w, broker, events = make(s)
    w.step()
    proc = w.proc
    daemon.write_control(s, owner="piratewatch")
    w.step()
    assert proc.terminated and w.keeper.token is None and w.state == "off" and "pirate watch has" in w.detail


def test_antenna_change_while_running_goes_through_the_lease(s):
    daemon.write_control(s, owner="rflog")
    w, broker, events = make(s)
    w.step()
    daemon.write_control(s, antenna_port=1)
    w.step()
    assert ("POST", "/v1/lease/L1/port", {"port": 1}) in broker.calls and w.keeper.port == 1


def test_gain_auto_leaves_g_out_and_a_number_passes_it():
    assert "-g" not in daemon.rtl433_argv(config.Settings())
    argv = daemon.rtl433_argv(config.Settings(), "20.7")
    assert argv[argv.index("-g") + 1] == "20.7"


def test_gain_change_while_running_restarts_rtl433_under_the_same_lease(s):
    daemon.write_control(s, owner="rflog")
    w, broker, events = make(s, procs=[FakeProc(), FakeProc()])
    w.step()
    first = w.proc
    assert w.gain == "auto" and "auto gain" in w.detail
    daemon.write_control(s, gain="20.7")
    w.step()
    assert first.terminated and w.proc is not first and w.gain == "20.7"
    assert [c[1] for c in broker.calls].count("/v1/lease") == 1 and w.keeper.token == "L1"
    assert w.state == "running" and "gain 20.7 dB" in w.detail and w.status()["gain_running"] == "20.7"
    n = len([e for e in events if e[0] == "popen"])
    w.step()                                     # same gain: nothing restarted
    assert len([e for e in events if e[0] == "popen"]) == n
    assert events[-1][1][events[-1][1].index("-g") + 1] == "20.7"


def test_bad_gain_in_control_file_falls_back_to_the_config(s):
    daemon.write_control(s, gain="loud")
    assert daemon.read_control(s)["gain"] == "auto"


# ------------------------------------------------------------ handover
def test_set_owner_rflog_releases_the_pirate_watch_until_resumed_first(s):
    p = FakePirate()
    out = daemon.set_owner(s, lambda: {"lease_held": False}, p, "rflog")
    assert p.log == ["release"] and daemon.read_control(s)["owner"] == "rflog"
    assert out["before"] == "none" and "released until resumed" in out["notes"][0]


def test_set_owner_rflog_changes_nothing_if_the_pirate_watch_does_not_confirm(s):
    p = FakePirate(confirm=False)
    with pytest.raises(RuntimeError, match="not confirmed"):
        daemon.set_owner(s, lambda: {"lease_held": False}, p, "rflog")
    assert daemon.read_control(s)["owner"] == "none"


def test_a_timed_pirate_release_is_made_permanent(s):
    p = FakePirate(state="released", released=True, until="2026-12-05T01:00:00Z")
    daemon.set_owner(s, lambda: {"lease_held": False}, p, "rflog")
    assert p.log == ["release"]
    p2 = FakePirate(state="released", released=True, until=None)
    daemon.set_owner(s, lambda: {"lease_held": False}, p2, "rflog")
    assert p2.log == []


def test_set_owner_piratewatch_waits_for_the_rf_log_to_let_go_then_resumes(s):
    daemon.write_control(s, owner="rflog")
    p = FakePirate(state="released", released=True)
    held = iter([True, True, False, False])
    daemon.set_owner(s, lambda: {"lease_held": next(held)}, p, "piratewatch", poll=lambda x: None)
    assert p.log == ["resume"] and daemon.read_control(s)["owner"] == "piratewatch"


def test_pirate_is_not_resumed_while_the_rf_log_still_holds_r09(s):
    daemon.write_control(s, owner="rflog")
    p = FakePirate(state="released", released=True)
    with pytest.raises(RuntimeError, match="not let go"):
        daemon.set_owner(s, lambda: {"lease_held": True}, p, "piratewatch", wait_s=0.01, poll=lambda x: None)
    assert p.log == []


def test_pirate_on_another_receiver_is_left_alone(s):
    p = FakePirate()
    p.snap["receiver"] = "OBS-R05"
    daemon.set_owner(s, lambda: {"lease_held": False}, p, "rflog")
    assert p.log == []


# ------------------------------------------------------------ feed and control API
def test_feed_sends_hello_then_rtl433_lines_on_loopback(s):
    feed = daemon.Feed(s, port=0)
    feed.start()
    try:
        assert feed.server.server_address[0] == "127.0.0.1"
        c = socket.create_connection(("127.0.0.1", feed.port), timeout=3)
        f = c.makefile("rb")
        hello = json.loads(f.readline())
        assert hello == {"starlab_feed": "rtl433", "plan": ["433.92M", "315M", "433.92M", "915M"],
                         "receiver": "OBS-R09"}
        for _ in range(50):
            if feed.clients():
                break
            time.sleep(0.02)
        feed.send(b"Tuned to 433.920MHz.\n")
        feed.send(DECODE)
        assert f.readline() == b"Tuned to 433.920MHz.\n" and f.readline() == DECODE
        c.close()
    finally:
        feed.stop()


def _call(port, method, path, body=None, token=TOKEN):
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", method=method,
                                 data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


def test_control_api(s):
    w, broker, events = make(s)
    p = FakePirate()
    srv = control.ControlServer(s, TOKEN, w, p, port=0)
    srv.start()
    try:
        assert srv.httpd.server_address[0] == "127.0.0.1"
        assert _call(srv.port, "GET", "/v1/rflog", token="wrong")[0] == 401
        code, snap = _call(srv.port, "GET", "/v1/rflog")
        assert code == 200 and snap["owner"] == "none" and snap["pirate"]["state"] == "sweeping"
        code, out = _call(srv.port, "POST", "/v1/rflog/owner", {"owner": "rflog"})
        assert code == 200 and out["owner"] == "rflog" and p.log == ["release"] and "RF log's" in out["who_has"]
        code, out = _call(srv.port, "POST", "/v1/rflog/antenna", {"port": 1})
        assert code == 200 and "discone" in out["warning"] and out["status"]["antenna_port"] == 1
        assert _call(srv.port, "POST", "/v1/rflog/antenna", {"port": 3})[0] == 400
        code, out = _call(srv.port, "POST", "/v1/rflog/gain", {"gain": 28})
        assert code == 200 and out["status"]["gain"] == "28.0" and "auto" in out["gains"]
        assert daemon.read_control(s)["gain"] == "28.0"
        assert _call(srv.port, "POST", "/v1/rflog/gain", {"gain": 60})[0] == 400
        assert _call(srv.port, "POST", "/v1/rflog/gain", {"gain": 0})[0] == 400      # rtl_433: -g 0 = auto
        assert _call(srv.port, "POST", "/v1/rflog/gain", {"gain": "max"})[0] == 400
        assert _call(srv.port, "POST", "/v1/rflog/owner", {"owner": "sdrpp"})[0] == 400
        code, out = _call(srv.port, "POST", "/v1/rflog/owner", {"owner": "piratewatch"})
        assert code == 200 and p.log == ["release", "resume"] and "pirate watch's" in out["who_has"]
        assert _call(srv.port, "POST", "/v1/rflog/antenna", {"port": 2})[0] == 409
        assert _call(srv.port, "POST", "/v1/rflog/gain", {"gain": "auto"})[0] == 409
    finally:
        srv.stop()


def test_config_refuses_unknown_keys_and_bad_values(tmp_path):
    p = tmp_path / "rflog.toml"
    p.write_text('[rflog]\nreciever = "OBS-R09"\n')
    with pytest.raises(ValueError, match="unknown"):
        config.load(str(p))
    p.write_text("[rflog]\nantenna_port = \"direct\"\n")
    assert config.load(str(p)).lease_port is None and config.load(str(p)).direct
    p.write_text("[rflog]\nantenna_port = 3\n")
    with pytest.raises(ValueError, match="antenna_port"):
        config.load(str(p))
    p.write_text('[rflog]\nfrequencies = ["433.92"]\n')
    with pytest.raises(ValueError, match="433.92M"):
        config.load(str(p))
    p.write_text('[rflog]\ngain = "high"\n')
    with pytest.raises(ValueError, match="gain"):
        config.load(str(p))
    p.write_text("[rflog]\ngain = 20.7\n")
    assert config.load(str(p)).gain == "20.7"
    assert config.load(str(tmp_path / "missing.toml")).receiver == "OBS-R09"


# ------------------------------------------------------------------ lending R09 to the Aircraft Tracker
def test_a_lend_stops_rtl433_and_the_rf_log_takes_r09_back_when_it_runs_out(s):
    daemon.write_control(s, owner="rflog")
    w, broker, events = make(s, procs=[FakeProc(), FakeProc()])
    w.step()
    proc = w.proc
    out = daemon.lend(s, w.status, "adsb", 240, wait_s=0)
    assert out["lent"] is True and out["owner"] == "rflog"
    w.step()
    assert proc.terminated and w.keeper.token is None and ("DELETE", "/v1/lease/L1", None) in broker.calls
    st = w.status()
    assert w.state == "lent" and "the Aircraft Tracker" in w.detail and st["lent_to"] == "adsb"
    assert daemon.read_control(s)["owner"] == "rflog"                  # the owner setting is not touched
    n = len(broker.calls)
    w.step()
    assert len(broker.calls) == n                                     # lent: no lease asked
    daemon.write_control(s, lent_until="2020-01-01T00:00:00Z")        # the borrower stopped renewing
    w.step()
    assert w.state == "running" and w.keeper.held and w.status()["lent_to"] is None


def test_handing_it_back_puts_the_rf_log_on_the_air_at_once(s):
    daemon.write_control(s, owner="rflog")
    w, broker, events = make(s, procs=[FakeProc(), FakeProc()])
    w.step()
    daemon.lend(s, w.status, "adsb", 240, wait_s=0)
    w.step()
    assert daemon.lend(s, w.status, "adsb", 0) == {"lent": False, "owner": "rflog"}
    w.step()
    assert w.state == "running" and len([e for e in events if e[0] == "popen"]) == 2


def test_lend_checks_who_and_how_long(s):
    w, broker, events = make(s)
    for to, secs in (("sdrpp", 60), ("adsb", 901), ("adsb", -1), ("adsb", True), ("adsb", "60")):
        with pytest.raises(ValueError):
            daemon.lend(s, w.status, to, secs, wait_s=0)
    daemon.write_control(s, lent_to="nobody", lent_until="2099-01-01T00:00:00Z")
    assert daemon.read_control(s)["lent_to"] is None                  # an unknown borrower in the file means no lend
    daemon.write_control(s, lent_to="adsb", lent_until="garbage")
    assert daemon.lent_now(daemon.read_control(s), dt.datetime.now(UTC)) is False


def test_lend_waits_for_the_rf_log_to_let_go(s):
    held = iter([True, True, False, False])
    ticks = []
    out = daemon.lend(s, lambda: {"lease_held": next(held)}, "adsb", 60, poll=ticks.append)
    assert out["rflog_let_go"] is True and ticks == [0.5, 0.5]
    out = daemon.lend(s, lambda: {"lease_held": True}, "adsb", 60, wait_s=0)
    assert out["rflog_let_go"] is False


def test_lend_through_the_api(s):
    daemon.write_control(s, owner="rflog")
    w, broker, events = make(s)
    srv = control.ControlServer(s, TOKEN, w, FakePirate(), port=0)
    srv.start()
    try:
        assert _call(srv.port, "POST", "/v1/rflog/lend", {"to": "adsb", "seconds": 60}, token="wrong")[0] == 401
        code, out = _call(srv.port, "POST", "/v1/rflog/lend", {"to": "adsb", "seconds": 60})
        assert code == 200 and out["lent"] is True and "lent to the Aircraft Tracker" in out["who_has"]
        assert _call(srv.port, "POST", "/v1/rflog/lend", {"to": "adsb", "seconds": 5000})[0] == 400
        code, out = _call(srv.port, "POST", "/v1/rflog/lend", {"to": "adsb", "seconds": 0})
        assert code == 200 and out["lent"] is False and "RF log's" in out["who_has"]
    finally:
        srv.stop()
