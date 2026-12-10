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
    assert a[a.index("--device") + 1] == "OBS-R09" and a[a.index("--device-type") + 1] == "rtlsdr"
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


def make_watch(tmp_path, keeper=None, lender=None, **over):
    """Around the clock on R01 (how the watch ran before the Aircraft Tracker) unless the test says otherwise."""
    over.setdefault("on_demand", False)
    over.setdefault("receiver", "OBS-R01")
    s = settings(tmp_path, **over)
    procs, bias = [], []
    mono = Clock()
    w = daemon.Watch(s, keeper or FakeKeeper(), popen=lambda argv, **kw: procs.append(FakeProc(argv)) or procs[-1],
                     bias_off=bias.append, holders=lambda serial: [], sleep=lambda s: None, monotonic=mono,
                     lender=lender)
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
        assert get("/v1/adsb/want", token="nope", method="POST")[0] == 401
        code, body = get("/v1/adsb/scope")
        assert code == 200 and body["tracking"] is True and body["aircraft"][0]["hex"] == "A"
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
                 *ROOT.glob("docs/shadowbroker/*.md"), ROOT / "docs/aircraft-tracker.md", ROOT / "src/aobs/web/aircraft.html",
                 ROOT / "src/aobs/web/adsb_proxy.py"]:
        text = path.read_text()
        assert not any(n in text for n in needles), path


# ------------------------------------------------------------------ the Aircraft Tracker: on demand, R09 borrowed from the RF log
class FakeLender:
    def __init__(self, down: bool = False):
        self.calls: list[float] = []
        self.down = down

    def __call__(self, seconds):
        self.calls.append(seconds)
        if self.down:
            raise OSError("connection refused")
        return {"lent": bool(seconds), "rflog_let_go": True}


def on_demand(tmp_path, **over):
    lender = over.pop("lender", None) or FakeLender()
    w, s, procs, bias, mono = make_watch(tmp_path, lender=lender, on_demand=True, receiver="OBS-R09", **over)
    return w, s, procs, lender, mono


def test_on_demand_holds_nothing_until_the_page_asks(tmp_path):
    w, s, procs, lender, mono = on_demand(tmp_path)
    for _ in range(3):
        w.step()
        mono.t += 30
    assert w.state == "idle" and not procs and w.keeper.acquired == 0 and lender.calls == []
    assert "with the RF log" in w.detail and w.status()["wanted"] is False


def test_opening_the_page_borrows_r09_and_closing_it_gives_it_back(tmp_path):
    w, s, procs, lender, mono = on_demand(tmp_path)
    st = w.want()
    assert st["wanted"] is True and st["wanted_for_s"] == 120 and w.wake.is_set()
    w.step()
    assert lender.calls == [240] and w.keeper.acquired == 1 and w.state == "running" and "OBS-R09" in procs[0].argv
    for _ in range(3):                                  # heartbeats every 30 s: the lend is renewed, readsb keeps going
        mono.t += 30
        w.want()
        w.step()
    assert lender.calls == [240] * 4 and len(procs) == 1 and procs[0].code is None
    mono.t += 121                                       # the page closed: no heartbeat for hold_s
    w.step()
    assert w.state == "idle" and procs[0].code == -15 and w.keeper.released == 1 and lender.calls[-1] == 0
    assert w.status()["borrowed_from_rflog"] is False
    w.step()
    assert lender.calls.count(0) == 1                    # handed back once, not on every step


def test_give_it_back_now_stops_at_once(tmp_path):
    w, s, procs, lender, mono = on_demand(tmp_path)
    w.want()
    w.step()
    w.done()
    w.step()
    assert w.state == "idle" and procs[0].code == -15 and lender.calls == [240, 0]


def test_a_refused_lease_is_retried_soon_while_someone_waits(tmp_path):
    keeper = FakeKeeper(refuse=True)
    w, s, procs, lender, mono = on_demand(tmp_path, keeper=keeper)
    w.want()
    w.step()
    assert w.state == "waiting" and "booked for a recording" in w.detail
    keeper.refuse = False
    mono.t += 4
    w.step()
    assert not procs                                    # want_retry_s = 5
    mono.t += 2
    w.step()
    assert w.state == "running" and len(procs) == 1


def test_the_rf_log_not_answering_does_not_block_the_lease(tmp_path):
    w, s, procs, lender, mono = on_demand(tmp_path, lender=FakeLender(down=True))
    w.want()
    w.step()
    assert w.state == "running" and "did not answer" in w.status()["lend_note"]
    mono.t += 10
    w.want()
    w.step()
    assert len(lender.calls) == 1                       # not asked again before lend_every_s


def test_scope_gives_distance_bearing_nearest_first():
    doc = {"now": 1, "messages": 9, "aircraft": [
        {"hex": "far1", "flight": "FAR1  ", "seen": 1, "lat": LAT, "lon": LON + 1, "seen_pos": 1, "alt_baro": 35000,
         "gs": 450.2, "track": 270, "rssi": -20.5},
        {"hex": "near", "seen": 2, "lat": LAT + 0.1, "lon": LON, "seen_pos": 2, "alt_baro": "ground"},
        {"hex": "nopos", "seen": 3, "alt_baro": 12000},
        {"hex": "stale", "seen": 200, "lat": LAT, "lon": LON},
        {"hex": "oldpos", "seen": 1, "lat": LAT, "lon": LON, "seen_pos": 300}]}
    out = daemon.scope(doc, LAT, LON)
    assert [a["hex"] for a in out] == ["NEAR", "FAR1", "NOPOS", "OLDPOS"]
    near, far = out[0], out[1]
    assert near["bearing"] == pytest.approx(0, abs=0.1) and near["dist_nm"] == pytest.approx(6.0, abs=0.1)
    assert near["alt_ft"] == "ground" and far["bearing"] == pytest.approx(89.6, abs=0.5) and far["flight"] == "FAR1"
    assert out[3]["dist_nm"] is None and out[3]["lat"] is None          # a position older than a minute isn't drawn


def test_on_demand_settings_are_checked():
    s = config.Settings(lat=1, lon=1).validate()
    assert s.receiver == "OBS-R09" and s.on_demand is True and s.rflog_url == "http://127.0.0.1:8757"
    for bad in ({"hold_s": 5}, {"lend_s": 30}, {"lend_every_s": 200}, {"rflog_url": "http://10.0.0.2:8757"},
                {"on_demand": "yes"}):
        with pytest.raises(ValueError):
            config.Settings(lat=1, lon=1, **bad).validate()


def test_rflog_lender_posts_the_lend_with_the_token():
    import http.server
    seen = []

    class H(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            seen.append((self.path, self.headers["Authorization"], json.loads(self.rfile.read(int(self.headers["Content-Length"])))))
            code, body = (409, {"detail": "lent to someone else"}) if len(seen) > 1 else (200, {"lent": True})
            data = json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        lend = daemon.rflog_lender(f"http://127.0.0.1:{srv.server_address[1]}", "tok")
        assert lend(240) == {"lent": True}
        assert seen[0] == ("/v1/rflog/lend", "Bearer tok", {"to": "adsb", "seconds": 240})
        with pytest.raises(RuntimeError, match="409"):
            lend(240)
    finally:
        srv.shutdown()


# ------------------------------------------------------------------ Starlab's proxy and the page
@pytest.fixture
def stack(tmp_path):
    from fastapi import FastAPI
    from test_piratewatch_proxy import TOKEN, _call, _serve, ui_auth
    from aobs.web import adsb_proxy
    w, s, procs, lender, mono = on_demand(tmp_path)
    srv = control.ControlServer(s, TOKEN, w, port=0)
    srv.start()
    unit = tmp_path / "unit.service"
    unit.write_text("x")
    sec = {"url": f"http://127.0.0.1:{srv.port}", "unit": str(unit)}

    class Cfg:
        def section(self, name):
            return dict(sec) if name == "adsb" else {}
    app = FastAPI()
    adsb_proxy.register(app, ui_auth, TOKEN, lambda: Cfg(), {"X-Page": "1"})
    port, server = _serve(app)
    yield _call(port), w, lender, sec, unit
    server.should_exit = True
    srv.stop()


def test_proxy_status_never_borrows_and_the_page_heartbeat_does(stack):
    call, w, lender, sec, unit = stack
    cookie = {"Cookie": "aobs_rf=good"}
    write = {**cookie, "X-AOBS-RF": "1"}
    assert call("/v1/adsb")[0] == 401
    code, body, _ = call("/v1/adsb", headers=cookie)                   # the sidebar's probe
    assert code == 200 and body["state"] == "starting" and body["wanted"] is False and body["antenna"] == "discone (via the LaNA)"
    assert call("/v1/adsb/scope", headers=cookie)[1] == {"tracking": False, "state": "starting", "now": None,
                                                          "messages": None, "aircraft": []}
    assert call("/v1/adsb/want", "POST", {}, cookie)[0] == 403          # writes need X-AOBS-RF
    code, body, _ = call("/v1/adsb/want", "POST", {}, write)
    assert code == 200 and body["wanted"] is True
    assert call("/v1/adsb/done", "POST", {}, write)[1]["wanted"] is False
    assert call("/v1/adsb/aircraft", headers=cookie)[0] == 404          # the raw file stays on loopback
    assert call("/v1/adsb/report?minutes=30", headers=cookie)[1]["minutes"] == 30
    assert call("/v1/adsb/../rflog", headers=cookie)[0] == 404
    assert call("/v1/adsb/start", "POST", {}, write)[0] == 404
    code, page, headers = call("/watches/aircraft/stats")
    assert code == 200 and b"<h1>Aircraft Tracker</h1>" in page and headers["X-Page"] == "1"
    sec["url"] = "http://127.0.0.1:9"
    assert call("/v1/adsb/scope", headers=cookie)[0] == 503
    unit.unlink()
    code, body, _ = call("/v1/adsb", headers=cookie)
    assert code == 404 and body["installed"] is False
    assert lender.calls == []                                           # nothing stepped: the loop does the borrowing


def test_page_sidebar_and_deploy():
    page = (ROOT / "src/aobs/web/aircraft.html").read_text()
    assert set(re.findall(r"/v1/adsb(?:/[a-z]+)?", page)) <= {"/v1/adsb", "/v1/adsb/want", "/v1/adsb/done", "/v1/adsb/basemap",
                                                              "/v1/adsb/scope", "/v1/adsb/report"}
    assert "Give ${rx} back now" in page and "on_demand === false" in page and "visibilitychange" in page and "HEARTBEAT_MS = 30000" in page
    shell = (ROOT / "src/aobs/web/shell.js").read_text()
    assert 'name: "Aircraft Tracker", href: "/watches/aircraft/live"' in shell and 'probe("/v1/adsb")' in shell
    assert "adsb_proxy.register(app, ui_auth, api_token" in (ROOT / "src/aobs/coordination/api.py").read_text()
    import subprocess
    for script in ("deploy/adsb/setup-adsb.sh", "deploy/adsb/check-aircraft.sh"):
        subprocess.run(["bash", "-n", str(ROOT / script)], check=True)
    assert "OBS-R09" in (ROOT / "deploy/systemd/starlab-adsb.service").read_text()


# ------------------------------------------------------------------ the outline map (basemap.py)
def test_projection_and_clipping_keep_what_is_inside_the_circle():
    from aobs.adsb import basemap
    proj = basemap.Projection(LAT, LON, 50)
    x, y = proj.xy(LAT + 0.5, LON)                       # 30 nm north
    assert x == pytest.approx(0, abs=0.01) and y == pytest.approx(30.0, abs=0.1)
    x, y = proj.xy(LAT, LON + 0.5)                       # east
    assert x > 20 and abs(y) < 0.3
    line = [[LON, LAT - 2], [LON, LAT - 0.5], [LON, LAT], [LON, LAT + 0.5], [LON, LAT + 2], [LON + 5, LAT + 5]]
    runs = list(basemap.clip_line(proj, line))
    assert len(runs) == 1                                 # one run, with one point beyond each edge, straight -> simplified
    ys = runs[0][1::2]
    assert ys[0] < -500 and ys[-1] > 500 and len(ys) == 2
    assert list(basemap.clip_line(proj, [[LON + 20, LAT], [LON + 21, LAT]])) == []
    assert basemap.simplify([(0, 0), (1, 0.01), (2, 0)]) == [(0, 0), (2, 0)]
    assert basemap.simplify([(0, 0), (1, 1), (2, 0)]) == [(0, 0), (1, 1), (2, 0)]


def test_build_from_small_sources(tmp_path):
    from aobs.adsb import basemap
    feat = lambda geom, **p: {"type": "Feature", "properties": p, "geometry": geom}           # noqa: E731
    line = {"type": "LineString", "coordinates": [[LON - 0.3, LAT], [LON + 0.3, LAT]]}
    gj = lambda *f: json.dumps({"type": "FeatureCollection", "features": list(f)})           # noqa: E731
    src = {}
    for k in ("coast", "lakes", "states", "counties"):
        src[k] = tmp_path / f"{k}.geojson"
        src[k].write_text(gj(feat(line)))
    src["roads"] = tmp_path / "roads.geojson"
    src["roads"].write_text(gj(feat(line, type="Major Highway"), feat(line, type="Secondary Highway"), feat(line, type="Ferry")))
    src["cities"] = tmp_path / "cities.geojson"
    src["cities"].write_text(gj(feat({"type": "Point", "coordinates": [LON, LAT + 0.1]}, name="Town", pop_max=5000),
                                feat({"type": "Point", "coordinates": [LON + 40, LAT]}, name="Far", pop_max=9)))
    src["airports"] = tmp_path / "airports.csv"
    src["airports"].write_text("ident,type,name,latitude_deg,longitude_deg\nKAAA,large_airport,Big,45.1,10.0\n"
                               "H1,heliport,Pad,45.0,10.0\nKBBB,small_airport,Strip,45.0,10.1\n")
    src["runways"] = tmp_path / "runways.csv"
    src["runways"].write_text("airport_ident,closed,le_latitude_deg,le_longitude_deg,he_latitude_deg,he_longitude_deg\n"
                              "KAAA,0,45.09,10.0,45.11,10.0\nKBBB,0,45.0,10.09,45.0,10.11\n")
    doc = basemap.build(LAT, LON, 60, src)
    L = doc["layers"]
    assert len(L["roads"]) == 1 and len(L["roads2"]) == 1 and len(L["coast"]) == 1
    assert [c[2] for c in L["cities"]] == ["Town"] and [a[2] for a in L["airports"]] == ["KAAA", "KBBB"]
    assert len(L["runways"]) == 1                          # only large/medium airports get runways
    assert str(LAT) not in json.dumps(doc) and str(LON) not in json.dumps(doc)    # relative coordinates only


def test_basemap_through_the_api(tmp_path):
    w, s, procs, bias, mono = make_watch(tmp_path)
    srv = control.ControlServer(s, "tok", w, port=0)
    srv.start()
    url = f"http://127.0.0.1:{srv.port}/v1/adsb/basemap"
    req = lambda: urllib.request.Request(url, headers={"Authorization": "Bearer tok"})   # noqa: E731
    try:
        with pytest.raises(urllib.error.HTTPError) as exc:
            urllib.request.urlopen(req(), timeout=5)
        assert exc.value.code == 404
        s.path("basemap.json").parent.mkdir(parents=True, exist_ok=True)
        s.path("basemap.json").write_text('{"version": 1, "layers": {}}')
        with urllib.request.urlopen(req(), timeout=5) as r:
            assert json.loads(r.read())["version"] == 1
    finally:
        srv.stop()
