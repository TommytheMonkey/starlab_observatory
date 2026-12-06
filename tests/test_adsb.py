"""The ADS-B watch (aobs.adsb): readsb's command line (by serial, no network, never fed), the statistics from
aircraft.json, the lease life cycle and the stall restart, the read-only API, and the unit/setup safety rules."""
from __future__ import annotations

import datetime as dt
import json
import pathlib
import re
import threading
import urllib.error
import urllib.request

import pytest

from aobs.adsb import config, control, daemon

ROOT = pathlib.Path(__file__).resolve().parents[1]
LAT, LON = 45.0, 10.0                      # a made-up position: tests never carry the observatory's


def settings(tmp_path, **over) -> config.Settings:
    return config.Settings(lat=LAT, lon=LON, json_dir=str(tmp_path / "json"), data_dir=str(tmp_path / "data"),
                           **over).validate()


def aircraft_doc(now: float, messages: int, planes: list[tuple[str, float, float, float]]) -> dict:
    """planes: (hex, seen, lat, lon); lat None for no position."""
    return {"now": now, "messages": messages,
            "aircraft": [{"hex": h, "seen": seen, **({"lat": la, "lon": lo, "seen_pos": seen} if la is not None else {})}
                         for h, seen, la, lo in planes]}


# ------------------------------------------------------------------ settings and command line
def test_gain_and_position_are_checked():
    assert config.parse_gain("49.6") == "49.6" and config.parse_gain(43.9) == "43.9" and config.parse_gain("AUTO") == "auto"
    for bad in ("50", "49.7", True, "max", None):
        with pytest.raises(ValueError):
            config.parse_gain(bad)
    with pytest.raises(ValueError, match="lat and lon"):
        config.Settings().validate()
    with pytest.raises(ValueError, match="serial"):
        config.Settings(lat=1, lon=1, receiver="0").validate()


def test_readsb_runs_by_serial_with_no_network_and_feeds_nobody(tmp_path):
    a = daemon.readsb_argv(settings(tmp_path))
    assert a[a.index("--device") + 1] == "OBS-R01" and a[a.index("--device-type") + 1] == "rtlsdr"
    assert a[a.index("--gain") + 1] == "49.6"
    assert "--net" not in a and a[a.index("--net-bind-address") + 1] == "127.0.0.1"
    assert not any(x.startswith(("--net-connector", "--net-ingest", "--forward-mlat", "--uuid-file", "--net-") )
                   for x in a if x != "--net-bind-address")
    assert a[a.index("--json-location-accuracy") + 1] == "0"      # the position stays out of readsb's JSON


# ------------------------------------------------------------------ statistics
def test_distance_and_snapshot():
    assert daemon.distance_nm(0, 0, 0, 1) == pytest.approx(60.04, abs=0.05)      # 1° of longitude at the equator
    doc = aircraft_doc(1000, 500, [("abc123", 2, LAT + 1, LON), ("def456", 30, None, None), ("old999", 300, LAT, LON)])
    snap = daemon.snapshot(doc, LAT, LON)
    assert snap["aircraft"] == 2 and snap["positions"] == 1                       # old999 last heard 5 min ago
    assert snap["max_nm"] == pytest.approx(60.0, abs=0.2) and snap["furthest"][0] == "ABC123"


def test_rates_skip_a_readsb_restart_and_ranges_take_the_furthest():
    st = daemon.Stats()
    prev = None
    for i, (msgs, far) in enumerate([(0, 0.5), (1000, 1.0), (2000, 2.0), (50, 0.2), (1050, 0.3)]):   # restart at i=3
        snap = daemon.snapshot(aircraft_doc(1000 + 10 * i, msgs, [("a", 1, LAT + far, LON)]), LAT, LON)
        st.add(snap, prev)
        prev = snap
    r = st.summary(30)
    assert r["messages_per_s"] == pytest.approx(100.0) and r["messages_per_s_peak"] == pytest.approx(100.0)
    assert r["max_range_nm"] == pytest.approx(120.0, abs=0.5) and r["max_range_km"] == pytest.approx(222.2, abs=1)
    assert r["aircraft_max"] == 1 and r["covered_minutes"] == pytest.approx(0.7, abs=0.05)
    assert daemon.Stats().summary(30) == {"minutes": 30, "samples": 0}


# ------------------------------------------------------------------ the watch
class FakeKeeper:
    def __init__(self, refuse: bool = False):
        self.refuse, self.token, self.expires_at = refuse, None, None
        self.lost, self.lost_reason, self.acquired, self.released = threading.Event(), "", 0, 0

    @property
    def held(self) -> bool:
        return self.token is not None and not self.lost.is_set()

    def acquire(self):
        from aobs.piratewatch.lease import LeaseError
        if self.refuse:
            raise LeaseError("OBS-R01 is booked for a recording")
        self.acquired += 1
        self.token, self.expires_at = "t", dt.datetime(2026, 12, 6, 23, 0, tzinfo=dt.timezone.utc)
        return {"token": "t", "expires_at": "2026-12-06T23:00:00Z"}

    def release(self):
        if self.token:
            self.released += 1
        self.token = None


class FakeProc:
    def __init__(self, argv):
        self.argv, self.code, self.pid, self.stderr = argv, None, 4242, []

    def poll(self):
        return self.code

    @property
    def returncode(self):
        return self.code

    def terminate(self):
        self.code = -15

    def wait(self, timeout=None):
        return self.code

    def kill(self):
        self.code = -9


class Clock:
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t


def make_watch(tmp_path, keeper=None, **over):
    s = settings(tmp_path, **over)
    procs, bias = [], []
    mono = Clock()
    w = daemon.Watch(s, keeper or FakeKeeper(), popen=lambda argv, **kw: procs.append(FakeProc(argv)) or procs[-1],
                     bias_off=bias.append, holders=lambda serial: [], sleep=lambda s: None, monotonic=mono)
    return w, s, procs, bias, mono


def write_aircraft(s, now, messages, planes=(("a", 1, LAT + 0.5, LON),)):
    p = pathlib.Path(s.json_dir)
    p.mkdir(parents=True, exist_ok=True)
    (p / "aircraft.json").write_text(json.dumps(aircraft_doc(now, messages, list(planes))))


def test_watch_leases_switches_the_bias_tee_off_and_samples(tmp_path):
    w, s, procs, bias, mono = make_watch(tmp_path)
    w.step()
    assert w.state == "running" and len(procs) == 1 and bias == ["OBS-R01"] and w.keeper.acquired == 1
    assert "--device" in procs[0].argv and "OBS-R01" in procs[0].argv
    for i in range(4):
        write_aircraft(s, 1000 + 10 * i, 800 * i)
        mono.t += 10
        w.step()
    st = json.loads(s.path("status.json").read_text())
    assert st["lease_held"] and st["readsb_pid"] == 4242 and st["now"]["messages_per_s"] == pytest.approx(80.0)
    assert "80.0 msg/s, 1 aircraft" in st["detail"] and str(LAT) not in json.dumps(st)


def test_a_stalled_stream_restarts_readsb_and_a_lost_lease_stops_it(tmp_path):
    w, s, procs, bias, mono = make_watch(tmp_path, stall_s=60)
    w.step()
    write_aircraft(s, 1000, 500)
    w.step()
    for i in range(1, 8):                          # readsb keeps writing the file, but the count never moves
        write_aircraft(s, 1000 + 10 * i, 500)
        mono.t += 10
        w.step()
    assert w.restarts == 1 and len(procs) == 2 and procs[0].code == -15 and "no messages for 60 s" in w.detail
    w.keeper.lost.set()
    w.keeper.lost_reason = "a booked job on OBS-R01 starts"
    w.step()
    assert w.state == "waiting" and procs[1].code == -15 and w.keeper.released == 1 and "booked job" in w.detail


def test_readsb_exiting_and_a_refused_lease_are_reported(tmp_path):
    w, s, procs, bias, mono = make_watch(tmp_path)
    w.step()
    procs[0].code, procs[0].stderr = 1, [b"rtlsdr: no device matching 'OBS-R01'\n"]
    w._drain(procs[0])
    w.step()
    assert w.state == "error" and "exit 1" in w.detail and "no device matching" in w.detail and w.keeper.released == 1
    w2, *_ = make_watch(tmp_path / "b", keeper=FakeKeeper(refuse=True))
    w2.step()
    assert w2.state == "waiting" and "booked for a recording" in w2.detail


# ------------------------------------------------------------------ the API
def test_api_needs_the_token_and_is_read_only(tmp_path):
    w, s, procs, bias, mono = make_watch(tmp_path)
    w.step()
    write_aircraft(s, 1000, 0)
    w.step()
    srv = control.ControlServer(s, "tok", w, port=0)
    srv.start()
    base = f"http://127.0.0.1:{srv.port}"

    def get(path, token="tok", method="GET"):
        req = urllib.request.Request(base + path, method=method, headers={"Authorization": f"Bearer {token}"})
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read())
    try:
        assert get("/v1/adsb", token="nope")[0] == 401
        code, body = get("/v1/adsb")
        assert code == 200 and body["receiver"] == "OBS-R01" and body["gain"] == "49.6"
        assert get("/v1/adsb/report?minutes=30")[1]["minutes"] == 30
        assert get("/v1/adsb/report?minutes=0")[0] == 400
        assert get("/v1/adsb/aircraft")[1]["messages"] == 0
        assert get("/v1/adsb", method="POST")[0] == 405
    finally:
        srv.stop()


# ------------------------------------------------------------------ deploy files
def test_unit_and_setup_keep_readsb_local_and_by_serial():
    unit = (ROOT / "deploy/systemd/starlab-adsb.service").read_text()
    assert "User=tommy" in unit and "IPAddressDeny=any" in unit and "IPAddressAllow=localhost" in unit
    assert "-m aobs.adsb run" in unit and "RuntimeDirectory=starlab-adsb" in unit
    setup = (ROOT / "deploy/adsb/setup-adsb.sh").read_text()
    cmds = "\n".join(l for l in setup.splitlines() if not l.lstrip().startswith("#"))
    assert cmds.index("systemctl mask readsb.service") < cmds.index("apt-get install")   # masked before installed
    assert not re.search(r"^[^#]*apt-get[^#\n]*autoremove", setup, re.M)       # rtl_433 needs its librtlsdr
    for path in ("deploy/adsb/setup-adsb.sh", "deploy/systemd/starlab-adsb.service", "src/aobs/adsb/daemon.py",
                 "src/aobs/adsb/config.py"):
        text = (ROOT / path).read_text().lower()
        code = "\n".join(l for l in text.splitlines() if not l.lstrip().startswith("#"))
        assert not re.search(r"(adsbexchange|opensky-network|flightaware|flightradar24|adsb\.fi|adsb\.lol|"
                             r"airplanes\.live)\.(com|org|net|live)|piaware|fr24feed", code), path   # feed hosts
        assert not re.search(r"--net-connector[ =]['\"]?[\w.-]+,\d+", code), path     # a real feed: host,port,...


def test_the_observatorys_position_is_not_in_the_repository():
    """Checked against this machine's own station file when there is one (the position itself is never written
    into the repository, not even as a test pattern)."""
    site_file = pathlib.Path("/etc/observatory-sdr/config.json")
    if not site_file.is_file():
        pytest.skip("no station file on this machine")
    site = json.loads(site_file.read_text())["site"]
    needles = [f"{float(site[k]):.2f}" for k in ("latitude_degrees", "longitude_degrees")]
    for path in [*ROOT.glob("src/aobs/adsb/*.py"), *ROOT.glob("deploy/adsb/*"), ROOT / "deploy/systemd/starlab-adsb.service",
                 *ROOT.glob("docs/shadowbroker/*.md")]:
        text = path.read_text()
        assert not any(n in text for n in needles), path
