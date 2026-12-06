"""Receiver health (aobs.rfobs.health), the schema 1 -> 2 migration, and the long-term record (aobs.rfobs.climate)."""
from __future__ import annotations

import datetime as dt
import json
import socket
import sqlite3
import threading

import pytest

from aobs.rfobs import climate, config, daemon, discovery, health, ingest, store, views
from test_rfobs import ACURITE, FAN, SCMPLUS, T0, TPMS, at, feed

H = 3600.0


@pytest.fixture
def st(tmp_path):
    s = config.Settings(data_dir=str(tmp_path))
    x = store.Store(s.db_path, s)
    yield x
    x.close()


def running(st, now, **over):
    """A receiver the way a healthy R09 looks: watch running, lease, fresh lines, levels, retunes and CPU."""
    t = store.iso(now)
    last = over.pop("last_decode", None)
    fields = dict(connected=1, connected_at=store.iso(now - dt.timedelta(minutes=10)), watch_state="running",
                  status_at=t, rtl433_pid=4242, rtl433_cpu_pct=1.4, lease_held=1,
                  lease_expires=store.iso(now + dt.timedelta(minutes=2)), last_line_at=t, last_level_at=t,
                  last_tuned_at=t, plan=json.dumps(["433.92M", "315M", "433.92M", "915M"]), hop_s=15, gain="auto",
                  tuned_mhz=433.92)
    fields.update(over)
    st.receiver_update("OBS-R09", **fields)
    if last:
        st.execute("UPDATE receivers SET last_decode=? WHERE name='OBS-R09'", (last,))
    return st.one("SELECT * FROM receivers WHERE name='OBS-R09'")


def by_key(cs):
    return {c["key"]: c for c in cs}


def noise_history(st, freq, level, start, hours, gain="auto"):
    t = start
    while t < start + dt.timedelta(hours=hours):
        st.add_noise("OBS-R09", freq, level, t, gain=gain)
        t += dt.timedelta(minutes=5)


# ------------------------------------------------------------------ migration
def test_schema_1_database_is_migrated_in_place(tmp_path):
    path = tmp_path / "observatory.sqlite3"
    db = sqlite3.connect(path)
    db.executescript("""
        CREATE TABLE receivers (name TEXT PRIMARY KEY, target TEXT, connected INTEGER NOT NULL DEFAULT 0,
          packets INTEGER NOT NULL DEFAULT 0, errors INTEGER NOT NULL DEFAULT 0, tuned_mhz REAL, noise_db REAL);
        CREATE TABLE noise (t TEXT NOT NULL, receiver TEXT NOT NULL, freq_mhz REAL NOT NULL,
          level_sum REAL NOT NULL DEFAULT 0, n INTEGER NOT NULL DEFAULT 0, level_min REAL, level_max REAL,
          PRIMARY KEY (t, receiver, freq_mhz));
        INSERT INTO receivers (name, target, packets) VALUES ('OBS-R09', 'tcp:127.0.0.1:5051', 40);
        INSERT INTO noise VALUES ('2026-12-06T12:00', 'OBS-R09', 315.0, -51.6, 2, -25.9, -25.7);
        PRAGMA user_version=1;""")
    db.close()
    s = config.Settings(data_dir=str(tmp_path))
    x = store.Store(path, s)
    assert x.one("PRAGMA user_version")["user_version"] == 2
    rx = x.one("SELECT * FROM receivers")
    assert rx["packets"] == 40 and rx["usb_errors"] == 0 and rx["status_at"] is None
    assert x.one("SELECT gain, n FROM noise") == {"gain": None, "n": 2}
    x.add_noise("OBS-R09", 315.0, -25.0, T0, gain="auto")                       # same bucket: gain is filled in
    assert x.one("SELECT gain, n FROM noise") == {"gain": "auto", "n": 3}
    for t in climate.TABLES + ("climate_days", "day_seen"):
        x.one(f"SELECT COUNT(*) FROM {t}")
    x.close()
    x = store.Store(path, s)                                                     # reopening is a no-op
    x.close()
    sqlite3.connect(path).execute("PRAGMA user_version=3").connection.commit()
    with pytest.raises(RuntimeError, match="newer"):
        store.Store(path, s)


# ------------------------------------------------------------------ the chain, link by link
def test_healthy_receiver_and_each_link_failing(st):
    now = at(0)
    c = by_key(health.checks(st, running(st, now), now))
    assert [k for k in c] == ["service", "sdr", "lease", "samples", "hopping", "decoder", "decodes", "noise",
                              "pipeline"]
    assert all(x["state"] in ("ok", "unknown") for x in c.values()), c
    assert c["noise"]["state"] == "unknown"                                    # no baseline yet: not a fault
    rx = running(st, now, status_at=store.iso(now - dt.timedelta(minutes=5)))
    c = by_key(health.checks(st, rx, now))
    assert c["service"]["state"] == "bad" and "hung" in c["service"]["detail"]
    rx = running(st, now, lease_held=0)
    assert by_key(health.checks(st, rx, now))["lease"]["state"] == "bad"
    rx = running(st, now, last_level_at=store.iso(now - dt.timedelta(minutes=3)))
    c = by_key(health.checks(st, rx, now))
    assert c["samples"]["state"] == "bad" and c["decodes"]["state"] == "unknown"   # not judged without samples
    rx = running(st, now, last_tuned_at=store.iso(now - dt.timedelta(minutes=5)))
    assert by_key(health.checks(st, rx, now))["hopping"]["state"] == "warn"
    rx = running(st, now, rtl433_cpu_pct=0.0)
    assert by_key(health.checks(st, rx, now))["decoder"]["state"] == "bad"
    st.receiver_usb_error("OBS-R09", "cb transfer status: 1, canceling...", now - dt.timedelta(minutes=2))
    c = by_key(health.checks(st, running(st, now), now))
    assert c["sdr"]["state"] == "bad" and "cb transfer" in c["sdr"]["detail"]
    later = now + dt.timedelta(minutes=15)
    c = by_key(health.checks(st, running(st, later), later))
    assert c["sdr"]["state"] == "ok" and "1 USB errors" in c["sdr"]["detail"]
    rx = running(st, now, last_line_at=store.iso(now - dt.timedelta(minutes=5)))
    assert by_key(health.checks(st, rx, now))["pipeline"]["state"] == "bad"


def test_a_watch_that_is_off_is_not_a_fault(st):
    now = at(0)
    rx = running(st, now, watch_state="off", watch_detail="nobody is using OBS-R09", lease_held=0,
                 last_line_at=store.iso(now - dt.timedelta(hours=5)), last_level_at=None)
    cs = health.checks(st, rx, now)
    assert {c["state"] for c in cs} == {"off"} and health.summary(cs, rx) == "idle"
    assert discovery.health_discoveries(st, rx, now) == []


# ------------------------------------------------------------------ decodes against the receiver's own rate
def test_quiet_is_judged_against_the_usual_rate(st):
    now = T0 + dt.timedelta(days=7)
    start = T0
    for f in (433.92, 315.0, 915.0):
        noise_history(st, f, -41.7, start, 7 * 24)                              # 7 days of receiving
    for i in range(int(7 * 24 / 4)):                                            # one meter decode every 4 h
        feed(st, SCMPLUS, start + dt.timedelta(hours=4 * i))
    last = st.one("SELECT MAX(at) AS t FROM packets")["t"]
    rx = running(st, now, last_decode=last)
    d = by_key(health.checks(st, rx, now))["decodes"]
    assert d["rate"]["per_hour"] == pytest.approx(0.25, abs=0.01) and d["rate"]["limit_h"] == pytest.approx(20, abs=1)
    assert d["state"] == "ok"                                                   # 4 h silence is normal here
    st.execute("UPDATE receivers SET last_decode=NULL")                         # backfilled: packets only
    assert by_key(health.checks(st, running(st, now), now))["decodes"]["silent_s"] == 4 * 3600
    rx = running(st, now + dt.timedelta(hours=21), last_decode=last)
    assert by_key(health.checks(st, rx, now + dt.timedelta(hours=21)))["decodes"]["state"] == "warn"


def test_a_busy_band_going_quiet_is_reported_while_others_decode(st):
    now = T0 + dt.timedelta(days=2)
    for f in (433.92, 915.0):
        noise_history(st, f, -41.7, T0, 48)
    t = T0
    while t < T0 + dt.timedelta(hours=40):                                     # 433: every 31 s for 40 h
        feed(st, ACURITE, t)
        t += dt.timedelta(seconds=31 * 20)                                      # (thinned: ~6/h)
    for i in range(96):                                                         # 915: a meter every 30 min
        feed(st, SCMPLUS, T0 + dt.timedelta(minutes=30 * i))
    rx = running(st, now, last_decode=st.one("SELECT MAX(at) AS t FROM packets")["t"])
    d = by_key(health.checks(st, rx, now))["decodes"]
    assert d["state"] == "warn" and "433 MHz" in d["detail"] and "915" not in d["detail"]
    made = discovery.health_discoveries(st, rx, now)
    ev = st.one("SELECT * FROM discoveries WHERE kind='quiet'")
    assert made and ev["severity"] == "warning" and "433 MHz" in ev["detail"]
    feed(st, ACURITE, now)
    rx = running(st, now + dt.timedelta(minutes=1), last_decode=store.iso(now))
    discovery.health_discoveries(st, rx, now + dt.timedelta(minutes=1))
    assert st.one("SELECT resolved_at FROM discoveries WHERE kind='quiet'")["resolved_at"]


# ------------------------------------------------------------------ the noise floor against its baseline
def test_noise_rise_fall_overload_and_gain(st):
    now = T0 + dt.timedelta(days=1)
    noise_history(st, 433.92, -41.7, T0, 23)
    noise_history(st, 315.0, -35.0, T0, 23)
    noise_history(st, 433.92, -41.5, now - dt.timedelta(minutes=10), 0.2)
    noise_history(st, 315.0, -25.8, now - dt.timedelta(minutes=10), 0.2)       # R09 today
    rx = running(st, now)
    n = by_key(health.checks(st, rx, now))["noise"]
    f = {x["freq_mhz"]: x for x in n["freqs"]}
    assert f[433.92]["state"] == "ok" and f[315.0]["state"] == "warn" and f[315.0]["delta"] == pytest.approx(9.2)
    assert n["state"] == "warn" and "315.0 MHz -25.8 dB, 9.2 dB above its 7-day median -35.0" in n["detail"]
    assert discovery.health_discoveries(st, rx, now)
    assert st.one("SELECT kind, severity FROM discoveries") == {"kind": "noise_floor", "severity": "warning"}
    # a different gain has no baseline: a gain change is not a noise event
    st.execute("DELETE FROM noise WHERE t>=?", (store.five_min(now - dt.timedelta(minutes=20)),))
    noise_history(st, 315.0, -15.0, now - dt.timedelta(minutes=10), 0.2, gain="40.2")
    n = by_key(health.checks(st, running(st, now, gain="40.2"), now))["noise"]
    assert n["state"] == "unknown"
    # near overload whatever the baseline
    noise_history(st, 315.0, -5.0, now - dt.timedelta(minutes=10), 0.2, gain="40.2")
    assert by_key(health.checks(st, running(st, now, gain="40.2"), now))["noise"]["state"] == "bad"
    # a floor that falls (antenna off, LNA unpowered)
    st.execute("DELETE FROM noise WHERE t>=?", (store.five_min(now - dt.timedelta(minutes=20)),))
    noise_history(st, 433.92, -55.0, now - dt.timedelta(minutes=10), 0.2)
    n = by_key(health.checks(st, running(st, now), now))["noise"]
    assert n["state"] == "warn" and "below" in n["detail"]
    # twice the threshold -> critical
    st.execute("DELETE FROM noise WHERE t>=?", (store.five_min(now - dt.timedelta(minutes=20)),))
    noise_history(st, 433.92, -20.0, now - dt.timedelta(minutes=10), 0.2)
    assert by_key(health.checks(st, running(st, now), now))["noise"]["state"] == "bad"


def test_receivers_view_carries_the_checks(st):
    now = at(0)
    running(st, now)
    r = views.receivers(st, now)["receivers"][0]
    assert r["health"] == "ok" and r["problems"] == [] and len(r["checks"]) == 9
    running(st, now, rtl433_cpu_pct=0.0)
    r = views.receivers(st, now)["receivers"][0]
    assert r["health"] == "bad" and r["problems"] == ["Decoder"]
    st.receiver_update("OBS-R09", connected=0)
    assert views.receivers(st, now)["receivers"][0]["health"] == "down"


# ------------------------------------------------------------------ the feed reader's new signals
def test_feed_reader_reads_levels_usb_errors_cpu_and_gain(st, tmp_path):
    proc = tmp_path / "proc" / "4242"
    proc.mkdir(parents=True)
    stat = lambda ticks: f"4242 (rtl_433) S 1 2 3 4 5 6 7 8 9 10 {ticks} 0 0 0 20 0 1 0 1 1 1"  # noqa: E731
    (proc / "stat").write_text(stat(100))
    status = tmp_path / "status.json"
    status.write_text(json.dumps({"at": store.iso(T0), "state": "running", "gain_running": "auto", "hop_s": 15,
                                  "lease_held": True, "lease_expires": store.iso(T0 + dt.timedelta(minutes=2)),
                                  "rtl433_pid": 4242, "plan": ["433.92M", "315M"]}))
    r = ingest.FeedReader(st, {"target": "tcp:127.0.0.1:1", "status_file": str(status),
                               "proc_root": str(tmp_path / "proc")}, clock=lambda: T0)
    r.read_status()
    assert st.one("SELECT rtl433_cpu_pct FROM receivers WHERE name=?", (r.name,))["rtl433_cpu_pct"] is None
    r._cpu = (4242, 0.5, r._cpu[2] - 10)                                       # 10 s ago it had used 0.5 s
    r.read_status()
    rx = st.one("SELECT * FROM receivers WHERE name=?", (r.name,))
    assert rx["rtl433_cpu_pct"] == pytest.approx(5.0, abs=0.2) and rx["rtl433_pid"] == 4242
    assert rx["status_at"] and rx["lease_expires"] and rx["lease_held"] == 1
    for line in (b"SDR: Tuned to 315.000MHz.\n", b"Auto Level: Current noise level -25.9 dB, estimated noise -25.5 dB\n",
                 b"cb transfer status: 1, canceling...\n", b"Allocating 15 zero-copy buffers\n"):
        r.handle(line)
    rx = st.one("SELECT * FROM receivers WHERE name=?", (r.name,))
    assert rx["last_tuned_at"] and rx["last_level_at"] and rx["usb_errors"] == 1
    assert rx["last_usb_error"] == "cb transfer status: 1, canceling..."
    assert st.one("SELECT freq_mhz, gain FROM noise") == {"freq_mhz": 315.0, "gain": "auto"}
    (proc / "stat").unlink()
    r.read_status()
    assert st.one("SELECT rtl433_cpu_pct FROM receivers WHERE name=?", (r.name,))["rtl433_cpu_pct"] is None


def test_rflog_sends_rtl433_errors_to_the_feed():
    import pathlib
    src = (pathlib.Path(__file__).resolve().parents[1] / "src/aobs/rflog/daemon.py").read_text()
    assert "stderr=subprocess.STDOUT" in src and "stderr=subprocess.DEVNULL" not in src


# ------------------------------------------------------------------ the long-term record
def day_of_traffic(st, day0):
    """Three Acurite sensors (common), one TPMS car (rare, third party), your fan (owned), a meter, noise."""
    fan = feed(st, FAN, day0 + dt.timedelta(hours=1))["device"]["id"]
    st.update_device(fan, ownership="owned")
    for i, ident in enumerate((23, 24, 25)):
        for h in range(0, 24, 3):
            feed(st, ACURITE, day0 + dt.timedelta(hours=h, minutes=i), id=ident)
    feed(st, TPMS, day0 + dt.timedelta(hours=8))
    feed(st, SCMPLUS, day0 + dt.timedelta(hours=9))
    feed(st, FAN, day0 + dt.timedelta(hours=20))
    noise_history(st, 315.0, -35.0, day0, 24)
    noise_history(st, 433.92, -41.7, day0, 24)


def test_long_term_record_keeps_counts_not_devices(st):
    day0 = dt.datetime(2026, 12, 4, tzinfo=dt.timezone.utc)
    day_of_traffic(st, day0)
    now = day0 + dt.timedelta(days=1, minutes=5)
    assert climate.roll_up(st, now) == ["2026-12-04"]
    act = {(r["band"], r["model"]): r for r in st.q("SELECT * FROM climate_activity")}
    assert act[("433 MHz", "Acurite-606TX")]["devices"] == 3 and act[("433 MHz", "Acurite-606TX")]["transmissions"] == 24
    assert act[("433 MHz", "UniFan-24V")]["devices"] == 1                       # yours: named
    assert ("315 MHz", "Abarth-124Spider") not in act                           # one car: not named, not counted
    rare = act[("315 MHz", "(rare)")]
    assert rare["devices"] is None and rare["category"] == "automotive" and rare["packets"] == 1
    assert act[("915 MHz", "(rare)")]["category"] == "utility"
    div = {r["band"]: r for r in st.q("SELECT * FROM climate_diversity")}
    assert div["433 MHz"]["protocols"] == 2 and div["315 MHz"]["protocols"] == 1
    hourly = st.q("SELECT * FROM climate_hourly WHERE band='315 MHz'")
    assert hourly == []                                                         # vehicles: not hour by hour
    assert sum(r["transmissions"] for r in st.q("SELECT * FROM climate_hourly WHERE band='433 MHz'")) == 26
    nz = {r["freq_mhz"]: r for r in st.q("SELECT * FROM climate_noise")}
    assert nz[315.0]["p50"] == -35.0 and nz[315.0]["buckets"] == 288 and nz[315.0]["gain"] == "auto"
    rx = st.one("SELECT * FROM climate_receiver")
    assert rx["sample_minutes"] == 1440 and rx["protocols"] == 4 and rx["snr_p50"] is not None
    assert st.one("SELECT COUNT(*) AS n FROM day_seen WHERE day='2026-12-04'")["n"] == 0
    # no identifier of any device anywhere in the record
    keys = [d["key"] for d in st.q("SELECT key FROM devices")] + [str(x) for x in (23, 24, 25, 720954, 130584824)]
    keys += ["c19defda"]
    for t in climate.TABLES:
        blob = json.dumps(st.q(f"SELECT * FROM {t}"))
        cols = {c[1] for c in st.db.execute(f"PRAGMA table_info({t})")}
        assert not cols & {"device_id", "key", "native_id", "channel", "raw"}, t
        for k in keys:
            assert f'"{k}"' not in blob and f":{k}" not in blob, (t, k)


def test_record_survives_deletion_and_retention_and_is_rolled_once(st):
    day0 = dt.datetime(2026, 12, 4, tzinfo=dt.timezone.utc)
    day_of_traffic(st, day0)
    now = day0 + dt.timedelta(days=1, minutes=5)
    daemon.housekeeping(st, now)                                                # rolls up, then prunes
    before = st.q("SELECT * FROM climate_activity ORDER BY band, model")
    assert before
    for d in st.q("SELECT id FROM devices"):
        st.forget_device(d["id"])
    st.purge_packets()
    later = now + dt.timedelta(days=500)
    daemon.housekeeping(st, later)                                              # hourly aged out; record kept
    assert st.one("SELECT COUNT(*) AS n FROM hourly")["n"] == 0
    assert st.q("SELECT * FROM climate_activity ORDER BY band, model") == before
    assert climate.roll_up(st, later) == []                                     # done days aren't redone
    st.s.climate_days = 30
    assert climate.prune(st, later) > 0 and st.one("SELECT COUNT(*) AS n FROM climate_activity")["n"] == 0


def test_climate_api(st):
    day0 = dt.datetime(2026, 12, 4, tzinfo=dt.timezone.utc)
    day_of_traffic(st, day0)
    now = day0 + dt.timedelta(days=1, minutes=5)
    climate.roll_up(st, now)
    v = views.climate_view(st, {"range": ["30d"]}, now)
    assert v["span"]["days"] == 1 and v["k"] == 3
    assert {r["band"] for r in v["by_band"]} == {"315 MHz", "433 MHz", "915 MHz"}
    assert v["noise"] and v["receivers"][0]["day"] == "2026-12-04"
    assert {r["model"] for r in v["protocols_ever"]} == {"UniFan-24V", "Acurite-606TX", "Abarth-124Spider", "SCMplus"}
    assert views.climate_view(st, {"range": ["all"], "receiver": ["nope"]}, now)["by_band"] == []
    with pytest.raises(views.BadRequest):
        views.climate_view(st, {"range": ["1y"]}, now)


def test_settings_for_health_and_climate(tmp_path):
    with pytest.raises(ValueError, match="climate"):
        config.Settings(climate_k=0).validate()
    with pytest.raises(ValueError, match="quiet_factor"):
        config.Settings(quiet_factor=0).validate()
    p = tmp_path / "rfobs.toml"
    p.write_text("[rfobs]\nnoise_rise_db = 8.0\nclimate_days = 0\nclimate_hourly_exclude = ['automotive']\n")
    s = config.load(str(p))
    assert s.noise_rise_db == 8.0 and s.climate_hourly_exclude == ["automotive"]
