"""Sonde Watch (aobs.sonde): the windows and the ISS yield, the lease / bias tee / auto_rx order, the station.cfg it
writes (nothing uploaded without a callsign, nothing listening beyond loopback), decodes into the archive, launch
sites, predictions, the IQ check, and the API."""
from __future__ import annotations

import datetime as dt
import json
import pathlib
import threading
import urllib.error
import urllib.request

import pytest

from aobs.sonde import autorx, config, control, daemon, iqcheck, predict, schedule, sites
from aobs.sonde.store import Store

ROOT = pathlib.Path(__file__).resolve().parents[1]
LAT, LON = 36.5, -79.0                     # a made-up position: tests never carry the observatory's
UTC = dt.timezone.utc
AUTORX_EXAMPLE = """[sdr]
sdr_type = RTLSDR
[sdr_1]
device_idx = 0
bias = False
[sdr_2]
device_idx = 00000002
[search_params]
min_freq = 400.05
max_freq = 403.0
[location]
station_lat = 0.0
[habitat]
uploader_callsign = CHANGEME
upload_listener_position = True
[sondehub]
sondehub_enabled = True
[aprs]
aprs_enabled = False
[oziplotter]
payload_summary_host = <broadcast>
[web]
web_host = 0.0.0.0
web_control = False
"""


def settings(tmp_path, **over) -> config.Settings:
    ar = tmp_path / "auto_rx"
    ar.mkdir(exist_ok=True)
    (ar / "station.cfg.example").write_text(AUTORX_EXAMPLE)
    return config.Settings(lat=LAT, lon=LON, alt_m=200, data_dir=str(tmp_path / "data"), run_dir=str(tmp_path / "run"),
                           autorx_dir=str(ar), **over).validate()


def T(h, m=0, sec=0, day=10):
    return dt.datetime(2026, 12, day, h, m, sec, tzinfo=UTC)


# ---- settings and windows

def test_live_settings_defaults_and_checks():
    d = config.check_live({})
    assert d["windows"] == ["10:45-13:30", "22:45-01:30"] and not d["always_when_idle"] and not d["upload"]
    assert d["callsign"] == ""
    with pytest.raises(ValueError, match="callsign before"):
        config.check_live({"upload": True})
    with pytest.raises(ValueError, match="HH:MM"):
        config.check_live({"windows": ["25:00-01:00"]})
    with pytest.raises(ValueError, match="unknown"):
        config.check_live({"gain": 3})
    assert config.check_live({"share_position": True})["share_position"] is False      # only with upload


def test_windows_cross_midnight():
    w = ["10:45-13:30", "22:45-01:30"]
    assert schedule.window_at(w, T(11)) == (T(10, 45), T(13, 30))
    assert schedule.window_at(w, T(0, 30, day=11)) == (T(22, 45), T(1, 30, day=11))
    assert schedule.window_at(w, T(23)) == (T(22, 45), T(1, 30, day=11))
    assert schedule.window_at(w, T(14)) is None
    assert schedule.next_window(w, T(14)) == (T(22, 45), T(1, 30, day=11))
    assert schedule.next_window(w, T(23, 30)) == (T(10, 45, day=11), T(13, 30, day=11))


def book(start, minutes=12, title="ISS SSTV 437.550"):
    return {"reservation_start": start.isoformat(), "reservation_end": (start + dt.timedelta(minutes=minutes)).isoformat(),
            "job_name": title, "job_id": "j1"}


def test_decide_yields_to_bookings():
    live = config.check_live({})
    books = schedule.bookings([book(T(11, 20))], T(11))
    # not running: a booking 20 min away is fine, 9 min away is not (no_start_within 600 s)
    assert schedule.decide(live, books, T(11), False, 180, 600)["run"]
    d = schedule.decide(live, books, T(11, 11), False, 180, 600)
    assert not d["run"] and d["state"] == "yielding" and d["until"] == T(11, 32)
    # running: keep going until 3 min before, then let go
    assert schedule.decide(live, books, T(11, 16), True, 180, 600)["run"]
    assert not schedule.decide(live, books, T(11, 17), True, 180, 600)["run"]
    # the booking is over: back to the window
    assert schedule.decide(live, books, T(11, 33), False, 180, 600)["run"]


def test_decide_outside_windows_idle_toggle_and_controls():
    live = config.check_live({})
    assert schedule.decide(live, [], T(15), False, 180, 600)["state"] == "waiting"
    assert schedule.decide({**live, "always_when_idle": True}, [], T(15), False, 180, 600)["run"]
    assert schedule.decide({**live, "manual_until": "2026-12-10T16:00:00Z"}, [], T(15), False, 180, 600)["run"]
    d = schedule.decide({**live, "paused_until": "2026-12-10T13:30:00Z"}, [], T(11), False, 180, 600)
    assert not d["run"] and d["state"] == "off"
    assert schedule.decide({**live, "enabled": False}, [], T(11), False, 180, 600)["state"] == "off"


# ---- auto_rx's station.cfg

def test_station_cfg_loopback_only_and_no_upload_without_callsign(tmp_path):
    s = settings(tmp_path)
    text = autorx.station_cfg(s, config.check_live({}))
    import configparser
    cp = configparser.ConfigParser(interpolation=None)
    cp.read_string(text)
    assert cp["sdr_1"]["device_idx"] == "OBS-R07" and cp["sdr_1"]["bias"] == "True"
    assert not cp.has_section("sdr_2")
    assert cp["search_params"]["min_freq"] == "400.050" and cp["search_params"]["max_freq"] == "406.000"
    assert cp["web"]["web_host"] == "127.0.0.1" and cp["web"]["web_control"] == "False"
    assert cp["oziplotter"]["payload_summary_host"] == "127.0.0.1"
    assert cp["sondehub"]["sondehub_enabled"] == "False"
    assert cp["habitat"]["upload_listener_position"] == "False" and cp["habitat"]["uploader_callsign"] == "N0CALL"
    assert cp["aprs"]["aprs_enabled"] == "False" and cp["email"]["email_enabled"] == "False"
    on = autorx.station_cfg(s, config.check_live({"upload": True, "callsign": "TEST-1"}))
    cp.read_string(on)
    assert cp["sondehub"]["sondehub_enabled"] == "True" and cp["habitat"]["uploader_callsign"] == "TEST-1"
    assert cp["habitat"]["upload_listener_position"] == "False"            # the position needs its own toggle


def test_autorx_argv_runs_in_its_dir_with_our_cfg(tmp_path):
    s = settings(tmp_path)
    a = autorx.argv(s, pathlib.Path("/run/x/station.cfg"))
    assert a[:2] == [s.autorx_python, "auto_rx.py"] and a[a.index("-c") + 1] == "/run/x/station.cfg"
    assert a[a.index("-l") + 1].endswith("sonde-watch/autorx-log/") or "autorx-log" in a[a.index("-l") + 1]


def pkt(serial="26038475", t="2026-12-10T11:30:00+00:00", lat=36.2, lon=-79.8, alt=5000.0, **kw):
    return {"type": "PAYLOAD_SUMMARY", "callsign": serial, "latitude": lat, "longitude": lon, "altitude": alt,
            "model": "DFM", "freq": "403.400 MHz", "f_centre": 403400242.0, "temp": -12.5, "humidity": 55.0,
            "pressure": -1.0, "frame": 100, "datetime": t, "snr": 18.2, "vel_v": 5.3, "vel_h": 7.0, "batt": -1,
            "sats": 9, "subtype": "DFM17", **kw}


def test_frame_of_cleans_sentinels():
    serial, f, kind, sub = autorx.frame_of(pkt())
    assert serial == "26038475" and kind == "DFM" and sub == "DFM17"
    assert f["t"] == "2026-12-10T11:30:00Z" and f["freq_mhz"] == 403.4002
    assert f["pressure"] is None and f["batt"] is None and f["humidity"] == 55.0 and f["snr"] == 18.2
    assert autorx.frame_of(pkt(temp=-273.0))[1]["temp"] is None
    assert autorx.frame_of(pkt(lat=0.0, lon=0.0)) is None
    assert autorx.frame_of({"type": "OTHER"}) is None


# ---- the archive

def test_store_flight_burst_and_reach(tmp_path):
    st = Store(tmp_path / "s.sqlite3")
    alts = [1000, 15000, 30000, 31000, 30500, 20000]
    for i, a in enumerate(alts):
        st.add_frame("S1", {"t": f"2026-12-10T11:{i:02d}:00Z", "lat": 36.0, "lon": -79.0, "alt": a,
                            "vel_v": 5 if i < 4 else -20, "snr": 10 + i, "km": 50 + i, "elev": 10}, "DFM", "DFM17")
    fl = st.by_serial("S1")
    assert fl["frames"] == 6 and fl["max_alt"] == 31000 and fl["burst"] and fl["best_snr"] == 15
    assert fl["min_km"] == 50 and fl["max_km"] == 55 and fl["day"] == "2026-12-10"
    assert st.flight(fl["id"])["serial"] == "S1"
    assert [d["day"] for d in st.days()] == ["2026-12-10"]
    assert len(st.reach("2026-12-10T00:00:00Z")) == 6
    assert len(st.track(fl["id"], every=4)) == 3          # 0, 4, and the last


def test_numeric_serial_is_never_taken_for_an_id(tmp_path):
    st = Store(tmp_path / "s.sqlite3")
    st.add_frame("1", {"t": "2026-12-10T11:00:00Z", "lat": 36.0, "lon": -79.0, "alt": 1000}, "DFM")
    st.add_frame("26038475", {"t": "2026-12-10T11:00:00Z", "lat": 36.0, "lon": -79.0, "alt": 1000}, "DFM")
    assert st.by_serial("1")["serial"] == "1" and st.by_serial("26038475")["serial"] == "26038475"


# ---- sites, predictions, IQ check

def test_site_guess():
    assert sites.guess(36.12, -79.95, 800)["code"] == "GSO"
    assert sites.guess(38.95, -77.5, 500)["code"] == "IAD"
    assert sites.guess(36.12, -79.95, 20000) is None       # first heard too high to say
    assert sites.guess(30.0, -90.0, 500) is None           # nowhere near any of them


def test_sondehub_match_asks_each_site():
    asked = []

    class R:
        def __init__(self, body): self.body = body
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def read(self): return self.body

    def opener(req, timeout):
        asked.append(req.full_url)
        return R(json.dumps({"26038475": {}} if req.full_url.endswith("/72318") else {}).encode())
    assert sites.sondehub_matcher("https://x", opener)("26038475")["code"] == "RNK"
    assert asked == ["https://x/sondes/site/72317", "https://x/sondes/site/72318"]


def test_prediction_request_climbing_and_falling():
    now = T(11)
    up = predict.request({"lat": 36.1, "lon": -79.9, "alt": 5000, "vel_v": 5.2}, 5.2, None, now)
    assert up["burst_altitude"] == 33000 and up["ascent_rate"] == 5.2 and up["launch_longitude"] == pytest.approx(280.1)
    down = predict.request({"lat": 36.1, "lon": -79.9, "alt": 20000, "vel_v": -25}, None, None, now)
    assert down["burst_altitude"] == 20010 and 5 < down["descent_rate"] < 12     # brought back to sea level
    doc = {"prediction": [{"stage": "ascent", "trajectory": [{"latitude": 36, "longitude": 280, "altitude": 5000},
                                                             {"latitude": 36.5, "longitude": 281, "altitude": 33000}]},
                          {"stage": "descent", "trajectory": [{"latitude": 36.5, "longitude": 281, "altitude": 33000},
                                                              {"latitude": 36.6, "longitude": 281.5, "altitude": 100,
                                                               "datetime": "x"}]}]}
    p = predict.parse(doc, False)
    assert p["burst"]["alt"] == 33000 and p["landing"]["lon"] == -78.5 and p["mode"] == "ascent"


def test_iq_parse_and_argv():
    a = iqcheck.argv("/usr/local/bin/rtl_power", "OBS-R07", 10, True)
    assert a[a.index("-d") + 1] == "OBS-R07" and "-T" in a and a[a.index("-f") + 1] == "400M:406M:10k"
    csvtext = "2026-12-10, 11:00:00, 400000000, 403000000, 1000000.00, 10, -40, -41, -20\n" \
              "2026-12-10, 11:00:00, 403000000, 406000000, 1000000.00, 10, -42, -40, -39\n"
    r = iqcheck.parse(csvtext)
    assert r["floor_db"] == -40.0 and r["peak_db"] == -20.0 and r["peak_mhz"] == 402.0 and len(r["bins"]) == 6
    with pytest.raises(ValueError):
        iqcheck.parse("")


# ---- the watch: lease, bias tee, auto_rx, the ISS yield

class FakeKeeper:
    def __init__(self, refuse=False):
        self.refuse, self.token, self.expires_at = refuse, None, None
        self.lost, self.lost_reason, self.acquired, self.released = threading.Event(), "", 0, 0

    @property
    def held(self):
        return self.token is not None and not self.lost.is_set()

    def acquire(self):
        from aobs.piratewatch.lease import LeaseError
        if self.refuse:
            raise LeaseError("HTTP 403 OBS-R07 is not lendable")
        self.acquired += 1
        self.token = "t"
        return {"token": "t"}

    def release(self):
        if self.token:
            self.released += 1
        self.token = None


class FakeProc:
    def __init__(self, argv):
        self.argv, self.code, self.pid, self.stdout = argv, None, 999999, []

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


class Now:
    def __init__(self, t):
        self.t = t

    def __call__(self):
        return self.t


def make_watch(tmp_path, now, jobs=None, keeper=None, **over):
    s = settings(tmp_path, **over)
    procs, log = [], []
    clock = Now(now)
    js = jobs if jobs is not None else []

    def popen(argv, **kw):
        log.append("autorx")
        procs.append(FakeProc(argv))
        return procs[-1]

    def bias(serial, on):
        log.append(f"bias {'on' if on else 'off'} {serial}")

    def iq():
        log.append("iq")
        return {"floor_db": -40.0, "peak_db": -30.0, "peak_mhz": 403.4, "start_mhz": 400.0, "step_khz": 20, "bins": [-40]}
    k = keeper or FakeKeeper()
    orig_acq, orig_rel = k.acquire, k.release
    k.acquire = lambda: (log.append("lease"), orig_acq())[1]
    k.release = lambda: (log.append("release") if k.token else None, orig_rel())[1]
    w = daemon.Watch(s, k, Store(s.path("sonde.sqlite3")), lambda: list(js), popen=popen, bias=bias,
                     holders=lambda serial: [], iq=iq, clock=clock, sleep=lambda x: None)
    w.stop_autorx = lambda: (log.append("stop autorx") if w.running() else None,
                             setattr(w.proc, "code", -15) if w.proc else None, setattr(w, "proc", None))[2]
    return w, s, procs, log, clock, js


def test_takes_r07_in_order_inside_a_window(tmp_path):
    w, s, procs, log, clock, _ = make_watch(tmp_path, T(11))
    w.step()
    assert w.state == "scanning" and log == ["lease", "iq", "bias on OBS-R07", "autorx"]
    cfg = pathlib.Path(s.run_dir) / "station.cfg"
    assert cfg.stat().st_mode & 0o777 == 0o600
    assert procs[0].argv[1] == "auto_rx.py"
    assert w.store.iq_checks()[0]["why"] == "taking R07"


def test_waits_outside_the_windows(tmp_path):
    w, s, procs, log, clock, _ = make_watch(tmp_path, T(15))
    w.step()
    assert w.state == "waiting" and not procs and "outside" in w.detail


def test_releases_three_minutes_before_the_iss_pass_and_comes_back(tmp_path):
    jobs = [book(T(11, 30))]
    w, s, procs, log, clock, _ = make_watch(tmp_path, T(11), jobs)
    w.step()
    assert w.state == "scanning"
    w.on_packet(pkt(t="2026-12-10T11:26:30Z"))           # a sonde in flight
    clock.t = T(11, 26, 30)
    w.books_at = None                                    # the next refresh
    w.step()
    assert w.state == "live"                             # 3.5 min before: still decoding
    clock.t = T(11, 27, 1)
    w.books_at = None
    log.clear()
    w.step()
    assert w.state == "yielding" and log == ["stop autorx", "bias off OBS-R07", "release"]
    ev = w.store.events()
    assert ev[0]["kind"] == "yield" and "26038475" in ev[0]["text"] and "resuming after" in ev[0]["text"]
    clock.t = T(11, 35)                                   # during the pass: stays away
    w.step()
    assert w.state == "yielding" and len(procs) == 1
    jobs.clear()                                          # the pass is over
    clock.t = T(11, 43)
    w.step()
    assert w.state == "scanning" and len(procs) == 2
    assert w.store.events()[0]["kind"] == "resumed"


def test_does_not_start_within_ten_minutes_of_a_booking(tmp_path):
    w, s, procs, log, clock, _ = make_watch(tmp_path, T(11), [book(T(11, 9))])
    w.step()
    assert w.state == "yielding" and not procs and log == []


def test_lost_lease_lets_go_and_turns_the_tee_off(tmp_path):
    w, s, procs, log, clock, _ = make_watch(tmp_path, T(11))
    w.step()
    log.clear()
    w.keeper.lost.set()
    w.keeper.lost_reason = "lease ends in 10 s (scheduled job ahead)"
    w.step()
    assert w.state == "yielding" and log == ["stop autorx", "bias off OBS-R07", "release"]


def test_refused_lease_keeps_waiting(tmp_path):
    w, s, procs, log, clock, _ = make_watch(tmp_path, T(11), keeper=FakeKeeper(refuse=True))
    w.step()
    assert w.state == "waiting" and "not lendable" in w.detail and not procs and "bias on OBS-R07" not in log


def test_no_schedule_no_start(tmp_path):
    w, s, procs, log, clock, _ = make_watch(tmp_path, T(11))
    w.jobs = lambda: (_ for _ in ()).throw(OSError("broker down"))
    w.step()
    assert w.state == "waiting" and "schedule" in w.detail and not procs


def test_autorx_exit_is_an_error_and_cleans_up(tmp_path):
    w, s, procs, log, clock, _ = make_watch(tmp_path, T(11))
    w.step()
    procs[0].code = 1
    log.clear()
    w.step()
    assert w.state == "error" and "bias off OBS-R07" in log and "release" in log


def test_window_end_releases(tmp_path):
    w, s, procs, log, clock, _ = make_watch(tmp_path, T(13, 20))
    w.step()
    clock.t = T(13, 31)
    log.clear()
    w.step()
    assert w.state == "waiting" and log == ["stop autorx", "bias off OBS-R07", "release"]


def test_upload_change_restarts_autorx(tmp_path):
    w, s, procs, log, clock, _ = make_watch(tmp_path, T(11))
    w.step()
    w.change({"callsign": "TEST-1", "upload": True})
    w.step()
    assert len(procs) == 2 and w.keeper.acquired == 1     # same lease, new config


def test_packets_become_flights_with_look_angles_and_a_site(tmp_path):
    w, s, procs, log, clock, _ = make_watch(tmp_path, T(11, 31))
    w.step()
    w.on_packet(pkt(lat=36.12, lon=-79.95, alt=900, t="2026-12-10T11:30:00Z"))
    fl = w.store.by_serial("26038475")
    assert fl["frames"] == 1 and fl["min_km"] > 0
    w.step()
    assert w.store.by_serial("26038475")["site"] == "GSO" and w.store.by_serial("26038475")["site_source"] == "guess"
    assert w.state == "live" and w.badge() == "live"


def test_controls_start_stop(tmp_path):
    w, s, procs, log, clock, _ = make_watch(tmp_path, T(15))
    w.start_now(30)
    w.step()
    assert w.state == "scanning"
    w.stop_now()
    w.step()
    assert w.state == "off" and not w.running()
    w.resume()                                            # back to the windows (the manual scan was ended by stop)
    w.step()
    assert w.state == "waiting"


def test_standalone_iq_check_only_while_free(tmp_path):
    w, s, procs, log, clock, _ = make_watch(tmp_path, T(15))
    assert w.want_iq()["queued"]
    w.step()
    assert log == ["lease", "iq", "bias off OBS-R07", "release"] and w.state == "waiting"
    w.start_now(30)
    w.step()
    assert not w.want_iq()["queued"]


# ---- API

def call(port, path, token="tok", body=None):
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", method="POST" if body is not None else "GET",
                                 data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def test_api(tmp_path):
    w, s, procs, log, clock, _ = make_watch(tmp_path, T(11))
    w.step()
    w.on_packet(pkt(t="2026-12-10T10:59:30Z"))
    srv = control.ControlServer(s, "tok", w, port=0)
    srv.start()
    try:
        assert call(srv.port, "/v1/sonde", token="bad")[0] == 401
        code, body = call(srv.port, "/v1/sonde")
        st = json.loads(body)
        assert code == 200 and st["badge"] == "live" and st["receiver"] == "OBS-R07" and st["bias_tee"] == "on"
        assert "lat" not in json.dumps(st["settings"])
        live = json.loads(call(srv.port, "/v1/sonde/live")[1])
        assert live["sondes"][0]["serial"] == "26038475" and live["sondes"][0]["track"]
        fl = json.loads(call(srv.port, "/v1/sonde/flights?day=2026-12-10")[1])["flights"]
        assert len(fl) == 1
        code, kml = call(srv.port, f"/v1/sonde/flights/{fl[0]['id']}/export.kml")
        assert code == 200 and b"<gx:Track>" in kml
        assert call(srv.port, "/v1/sonde/flights?day=bad")[0] == 400
        assert call(srv.port, "/v1/sonde/settings", body={"upload": True})[0] == 400       # no callsign yet
        assert call(srv.port, "/v1/sonde/settings", body={"lat": 1})[0] == 400
        code, body = call(srv.port, "/v1/sonde/settings", body={"windows": ["11:00-13:00"]})
        assert code == 200 and json.loads(body)["settings"]["windows"] == ["11:00-13:00"]
        assert call(srv.port, "/v1/sonde/iq-check", body={})[0] == 409                    # decoding right now
        assert call(srv.port, "/v1/sonde/basemap")[0] == 404
        assert call(srv.port, "/v1/sonde/reach?hours=48")[0] == 200
    finally:
        srv.stop()


def test_station_position_stays_out_of_logs_and_status(tmp_path, caplog):
    w, s, procs, log, clock, _ = make_watch(tmp_path, T(11))
    w.step()
    assert str(LAT) not in json.dumps(w.status()) and str(LAT) not in caplog.text


# ---- deploy files

def test_unit_and_setup_rules():
    unit = (ROOT / "deploy/systemd/starlab-sonde.service").read_text()
    assert "User=tommy" in unit and "-m aobs.sonde run" in unit and "RuntimeDirectory=starlab-sonde" in unit
    assert "RequiresMountsFor=/data/archive" in unit
    setup = (ROOT / "deploy/sonde/setup-sonde.sh").read_text()
    assert "5d5e7ccc7a3a243dfa721b4e04b7d34855d36e82f5b19ca9524021d0fd1e1443" in setup
    assert "--require-hashes" in setup and "rm -rf /opt/radiosonde_auto_rx" not in setup


# ---- Starlab's proxy, the page, the R07 card

@pytest.fixture
def stack(tmp_path):
    from fastapi import FastAPI
    from test_piratewatch_proxy import TOKEN, _call, _serve, ui_auth
    from aobs.web import sonde_proxy
    w, s, procs, log, clock, _ = make_watch(tmp_path, T(11))
    w.step()
    w.on_packet(pkt(t="2026-12-10T10:59:30Z"))
    srv = control.ControlServer(s, TOKEN, w, port=0)
    srv.start()
    unit = tmp_path / "unit.service"
    unit.write_text("x")
    sec = {"url": f"http://127.0.0.1:{srv.port}", "unit": str(unit)}

    class Cfg:
        def section(self, name):
            return dict(sec) if name == "sonde" else {}
    app = FastAPI()
    sonde_proxy.register(app, ui_auth, TOKEN, lambda: Cfg(), {"X-Page": "1"})
    port, server = _serve(app)
    yield _call(port), w, sec, unit
    server.should_exit = True
    srv.stop()


def test_proxy(stack):
    call, w, sec, unit = stack
    cookie = {"Cookie": "aobs_rf=good"}
    write = {**cookie, "X-AOBS-RF": "1"}
    assert call("/v1/sonde")[0] == 401
    code, body, _ = call("/v1/sonde", headers=cookie)
    assert code == 200 and body["badge"] == "live" and body["receiver"] == "OBS-R07"
    code, live, _ = call("/v1/sonde/live", headers=cookie)
    assert code == 200 and live["sondes"][0]["track"][0]["xy"] and {x["code"] for x in live["sites"]} == {"GSO", "RNK", "MHX", "CHS", "IAD", "FFC"}
    fid = live["sondes"][0]["id"]
    code, body, headers = call(f"/v1/sonde/flights/{fid}/export.csv", headers=cookie)
    assert code == 200 and headers["content-type"].startswith("text/csv") and "attachment" in headers["content-disposition"]
    assert call("/v1/sonde/settings", "POST", {"windows": ["11:00-12:00"]}, cookie)[0] == 403      # writes need X-AOBS-RF
    code, body, _ = call("/v1/sonde/settings", "POST", {"windows": ["11:00-12:00"]}, write)
    assert code == 200 and body["settings"]["windows"] == ["11:00-12:00"]
    assert call("/v1/sonde/settings", "POST", {"upload": True}, write)[0] == 400                    # no callsign
    assert call("/v1/sonde/../adsb", headers=cookie)[0] == 404
    assert call("/v1/sonde/lend", "POST", {}, write)[0] == 404
    code, page, headers = call("/watches/sonde/archive/2026-12-10")
    assert code == 200 and b"<h1>Sonde Watch</h1>" in page and headers["X-Page"] == "1"
    assert call("/ui/sonde-card.js")[0] == 200
    sec["url"] = "http://127.0.0.1:9"
    assert call("/v1/sonde/live", headers=cookie)[0] == 503
    unit.unlink()
    code, body, _ = call("/v1/sonde", headers=cookie)
    assert code == 404 and body["installed"] is False


def test_page_sidebar_card_and_registration():
    page = (ROOT / "src/aobs/web/sonde.html").read_text()
    import re
    used = set(re.findall(r"/v1/sonde(?:/[a-z-]+)?", page))
    assert used <= {"/v1/sonde", "/v1/sonde/live", "/v1/sonde/flights", "/v1/sonde/events", "/v1/sonde/days",
                    "/v1/sonde/reach", "/v1/sonde/settings", "/v1/sonde/basemap", "/v1/sonde/autorx-log"}, used
    assert "http://" not in page.replace("http://www.w3.org", "") and "https://" not in page   # nothing fetched from outside
    shell = (ROOT / "src/aobs/web/shell.js").read_text()
    assert 'name: "Sonde Watch", href: "/watches/sonde/live"' in shell and 'probe("/v1/sonde")' in shell
    assert "sonde_proxy.register(app, ui_auth, api_token" in (ROOT / "src/aobs/coordination/api.py").read_text()
    rf = (ROOT / "src/aobs/scheduling/rf_ui.html").read_text()
    assert 'SONDE_RX = "OBS-R07"' in rf and "data-sonde-slot" in rf and "/ui/sonde-card.js" in rf
    import subprocess
    for script in ("deploy/sonde/setup-sonde.sh", "deploy/sonde/check-sonde.sh"):
        assert subprocess.run(["bash", "-n", str(ROOT / script)]).returncode == 0


# ---- launch sites from SondeHub (2026-12-14): the DFM- prefix, matching with upload off, rematch, the lost lease

class _Body:
    def __init__(self, body): self.body = body
    def __enter__(self): return self
    def __exit__(self, *a): return False
    def read(self): return self.body


def test_six_sites_with_upper_air_codes():
    assert [x["code"] for x in sites.SITES] == ["GSO", "RNK", "MHX", "CHS", "IAD", "FFC"]
    assert sites.BY_ID["72215"]["code"] == "FFC" and sites.guess(33.4, -84.5, 2000)["code"] == "FFC"
    assert sites.BY_ID["72208"]["code"] == "CHS" and sites.BY_ID["72403"]["code"] == "IAD"
    assert sites.guess(32.95, -80.05, 3000)["code"] == "CHS"


def test_matcher_finds_our_dfm_serial_under_its_bare_number():
    """SondeHub keys a site's sondes by "26055582"; auto_rx calls the same sonde "DFM-26055582"."""
    def opener(req, timeout):
        return _Body(json.dumps({"26055582": {}} if req.full_url.endswith("/72208") else {}).encode())
    assert sites.sondehub_matcher("https://x", opener)("DFM-26055582")["code"] == "CHS"
    assert sites.sondehub_serials("DFM-26055582") == ["DFM-26055582", "26055582"]
    assert sites.sondehub_serials("V1234567") == ["V1234567"]


def test_sites_matched_with_upload_off(tmp_path):
    asked = []
    w, s, procs, log, clock, _ = make_watch(tmp_path, T(11, 31))
    w.site_match = lambda serial: (asked.append(serial), dict(sites.BY_ID["72208"]))[1]
    w.step()
    assert config.DEFAULT_LIVE["upload"] is False                         # no control.json: upload is off
    w.on_packet(pkt(serial="DFM-26055744", lat=33.1, lon=-80.1, alt=20000, t="2026-12-10T11:30:00Z"))
    w.step()
    fl = w.store.by_serial("DFM-26055744")
    assert asked == ["DFM-26055744"] and fl["site"] == "CHS" and fl["site_source"] == "sondehub"


def test_a_guess_is_retried_with_sondehub_and_kept_when_it_fails(tmp_path):
    w, s, procs, log, clock, _ = make_watch(tmp_path, T(11, 31))
    calls = []

    def boom(serial):
        calls.append(serial)
        raise OSError("timed out")
    w.site_match = boom
    t = [0.0]
    w.mono = lambda: t[0]
    w.step()
    w.on_packet(pkt(lat=36.12, lon=-79.95, alt=900, t="2026-12-10T11:30:00Z"))
    w.step()
    assert w.store.by_serial("26038475")["site"] == "GSO" and w.store.by_serial("26038475")["site_source"] == "guess"
    t[0] += daemon.SITE_RETRY_S + 1
    w.step()
    assert len(calls) == 2 and w.store.by_serial("26038475")["site"] == "GSO"


def test_from_track_prefers_sondehubs_launch_site():
    pk = [{"datetime": "2026-12-12T11:19:02Z", "lat": 36.09, "lon": -79.94, "alt": 600, "launch_site": "72317"}]
    assert sites.from_track(pk) == (sites.BY_ID["72317"], "sondehub")
    site, src = sites.from_track([{"datetime": "x", "lat": 30.4, "lon": -81.7, "alt": 50, "launch_site": "72206"}])
    assert src == "sondehub" and site["code"] == "72206"                  # a site outside our list: its id


def test_from_track_uses_the_first_fix_when_sondehub_named_no_site():
    """DFM-26055744 (2026-12-14): no launch_site, first fix 3.2 km up about 20 km from Charleston AFB."""
    pk = [{"datetime": "2026-12-14T11:50:00Z", "lat": 33.3, "lon": -79.9, "alt": 9000.0},
          {"datetime": "2026-12-14T11:34:48Z", "lat": 33.07223, "lon": -80.08669, "alt": 3185.9}]
    site, src = sites.from_track(pk)
    assert site["code"] == "CHS" and src == "sondehub_track"
    assert sites.from_track([{"datetime": "t", "lat": 33.07, "lon": -80.08, "alt": 20000}]) == (None, None)
    assert sites.from_track([]) == (None, None)


def test_rematch_asks_the_bare_serial_first_and_reads_gzip():
    import gzip
    import urllib.error
    asked = []

    def opener(req, timeout):
        asked.append(req.full_url)
        if req.full_url.endswith("/26038412"):
            return _Body(gzip.compress(json.dumps([{"datetime": "t", "lat": 36.1, "lon": -79.9, "alt": 600,
                                                   "launch_site": "72317"}]).encode()))
        raise urllib.error.HTTPError(req.full_url, 404, "Not Found", {}, None)
    assert sites.rematch("DFM-26038412", "https://x", opener) == (sites.BY_ID["72317"], "sondehub")
    assert asked == ["https://x/sonde/26038412"]
    asked.clear()
    assert sites.rematch("DFM-1", "https://x", opener) == (None, None)
    assert asked == ["https://x/sonde/1", "https://x/sonde/DFM-1"]


def test_rematch_command_changes_only_what_sondehub_names(tmp_path, capsys):
    from aobs.sonde import cli
    s = settings(tmp_path)
    # flights through the watch's own path, so the rows look like the real ones
    w, *_ = make_watch(tmp_path, T(11, 31))
    for n in (1, 2, 3):
        w.on_packet(pkt(serial=f"DFM-{n}", lat=33.0, lon=-79.0, alt=20000, t=f"2026-12-10T11:3{n}:00Z"))
    w.store.set_site("DFM-3", "GSO", "sondehub", "2026-12-10T11:40:00Z")
    found = {"DFM-1": (sites.BY_ID["72208"], "sondehub_track"), "DFM-2": (None, None)}
    asked = []
    find = lambda serial: (asked.append(serial), found[serial])[1]       # noqa: E731
    assert cli.rematch(s, [], True, find) == 0
    assert w.store.by_serial("DFM-1")["site_source"] in (None, "guess")    # dry run: nothing written
    assert cli.rematch(s, [], False, find) == 0
    assert sorted(asked) == ["DFM-1", "DFM-1", "DFM-2", "DFM-2"]            # DFM-3 is SondeHub's already
    assert w.store.by_serial("DFM-1")["site"] == "CHS" and w.store.by_serial("DFM-1")["site_source"] == "sondehub_track"
    assert w.store.by_serial("DFM-2")["site_source"] in (None, "guess")    # SondeHub said nothing: kept
    assert w.store.by_serial("DFM-3")["site"] == "GSO"
    assert cli.rematch(s, ["DFM-9"], False, find) == 1 and "not in the sonde database" in capsys.readouterr().out


def test_lost_lease_says_starlab_restarted_and_never_logs_the_token(tmp_path):
    w, s, procs, log, clock, _ = make_watch(tmp_path, T(11, 31))
    w.step()
    w.on_packet(pkt(t="2026-12-10T11:30:00Z"))
    w.keeper.lost.set()
    w.keeper.lost_reason = "POST /v1/lease/GjsxSECRETtoken/renew: HTTP 404 Unknown or expired lease token"
    w.step()
    ev = [e for e in w.store.events() if e["kind"] == "lost"]
    text = ev[0]["text"]
    assert "Starlab restarted" in text and "resuming after" in text and "SECRET" not in text and "released OBS-R07 for POST" not in text
    assert "SECRET" not in w.detail and "trying again in" in w.detail
    other = daemon.lost_lease("OBS-R07", "POST /v1/lease/abcSECRET/renew: HTTP 500 boom")
    assert "SECRET" not in other and "/v1/lease/…/renew" in other


def test_station_cfg_starlab_nc_upload_without_position(tmp_path):
    """Tommy's choice (2026-12-14): callsign STARLAB-NC, upload on, listener position off."""
    import configparser
    s = settings(tmp_path)
    cp = configparser.ConfigParser(interpolation=None)
    cp.read_string(autorx.station_cfg(s, config.check_live({"upload": True, "callsign": "STARLAB-NC",
                                                            "share_position": False})))
    assert cp["sondehub"]["sondehub_enabled"] == "True" and cp["habitat"]["uploader_callsign"] == "STARLAB-NC"
    assert cp["habitat"]["upload_listener_position"] == "False"
    assert cp["aprs"]["aprs_enabled"] == "False" and cp["aprs"]["station_beacon_enabled"] == "False"
