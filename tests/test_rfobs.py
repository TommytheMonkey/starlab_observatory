"""The RF observatory (aobs.rfobs): identity, classification, deduplication, privacy, retention, discoveries, analytics
and the feed reader, against real decodes heard on OBS-R09 (2026-12-05/06) and synthetic ones."""
from __future__ import annotations

import csv
import datetime as dt
import io
import json
import socket
import threading

import pytest

from aobs.rfobs import config, discovery, ingest, normalize, registry, store, views

UTC = dt.timezone.utc
T0 = dt.datetime(2026, 12, 6, 12, 0, tzinfo=UTC)

# Real decodes from OBS-R09's rtl_433 (BlueWatch's RF log, 2026-12-05/06). The SCMplus one is as rtl_433 prints it
# (BlueWatch's copy had the meter fields removed): consumption is there in the decoder output.
ACURITE = {"time": "2026-12-06T00:04:52Z", "model": "Acurite-606TX", "id": 23, "channel": 1, "battery_ok": 1,
           "button": 0, "temperature_C": 17.2, "mic": "CHECKSUM", "mod": "ASK", "freq": 433.906, "rssi": -6.954,
           "snr": 10.112, "noise": -17.066}
SCMPLUS = {"time": "2026-12-06T12:13:10Z", "model": "SCMplus", "id": 130584824, "protocol_id": "0x1E",
           "endpoint_type": "0x07", "endpoint_id": 130584824, "consumption": 4729381, "tamper": "0x0000",
           "crc": "0x5D2F", "mic": "CRC", "mod": "ASK", "freq": 914.63, "rssi": -12.144, "snr": 20.969, "noise": -33.113}
TPMS = {"time": "2026-12-05T18:32:25Z", "model": "Abarth-124Spider", "type": "TPMS", "id": "c19defda", "flags": "b0",
        "pressure_kPa": 238.74, "temperature_C": 19.0, "status": 1, "mic": "CHECKSUM", "mod": "FSK", "freq1": 315.061,
        "freq2": 314.953, "rssi": -11.83, "snr": 19.9, "noise": -31.73}
FAN = {"time": "2026-12-06T01:29:54Z", "model": "UniFan-24V", "id": 720954, "button": "Unknown", "button_code": 8,
       "counter": 0, "mic": "CHECKSUM", "mod": "ASK", "freq": 433.926, "rssi": -12.144, "snr": 17.212, "noise": -29.357}


@pytest.fixture
def st(tmp_path):
    s = config.Settings(data_dir=str(tmp_path))
    x = store.Store(s.db_path, s)
    yield x
    x.close()


def feed(st, data, at, receiver="OBS-R09", **over):
    r = st.ingest({**data, **over}, receiver, at)
    if r:
        discovery.on_ingest(st, r, at)
    return r


def at(minutes=0.0, seconds=0.0):
    return T0 + dt.timedelta(minutes=minutes, seconds=seconds)


# ------------------------------------------------------------------ identity and classification
def test_identity_kinds():
    assert normalize.identity(ACURITE)[0::3] == ("Acurite-606TX:23:1", "id")
    assert normalize.identity({"model": "Nexus-TH", "channel": 2})[0::3] == ("Nexus-TH:ch2", "channel")
    assert normalize.identity({"model": "Generic-Remote"})[0::3] == ("Generic-Remote:?", "none")
    assert normalize.identity({"model": "IDM", "ERTSerialNumber": 555})[0] == "IDM:555"
    assert normalize.identity({"id": 3}) is None


def test_fsk_frequency_is_the_mean_of_mark_and_space():
    assert normalize.frequency(TPMS) == pytest.approx(315.007, abs=0.001)
    assert normalize.frequency({"freq": "x"}) is None


def test_clean_bounds_garbage():
    raw = normalize.clean({"model": "X\x00Y", "a" * 60: 1, "nan": float("nan"), "lst": list(range(100)), "s": "z" * 999})
    assert raw["model"] == "XY" and "nan" not in raw and len(raw["lst"]) == 64 and len(raw["s"]) == 256


@pytest.mark.parametrize("model,raw,cat", [
    ("Acurite-606TX", ACURITE, "thermo"), ("SCMplus", SCMPLUS, "utility"), ("ERT-SCM", {}, "utility"),
    ("Abarth-124Spider", TPMS, "automotive"), ("UniFan-24V", FAN, "appliance"),
    ("Mystery-TPMS", {"type": "TPMS"}, "automotive"), ("Foo-Rain", {"rain_mm": 1}, "weather"),
    ("Foo-Soil", {"moisture": 3}, "agriculture"), ("Totally-Unknown", {}, "unknown"),
])
def test_classification(model, raw, cat):
    assert registry.classify(model, raw)["category"] == cat


def test_protocol_is_not_the_product():
    c = registry.classify("Abarth-124Spider", TPMS)
    assert c["manufacturer"] == "" and "Mazda MX-5 (ND)" in c["candidates"]
    scm = registry.classify("SCMplus", SCMPLUS)
    assert scm["manufacturer"] == "Itron (ERT)" and scm["manufacturer_evidence"] == "protocol (single-vendor)"


def test_library_entries_and_the_real_decoder_list():
    decs = registry.decoders()
    assert "25.12" in decs["source"] and len(decs["decoders"]) > 250
    d = registry.describe("UniFan-24V")
    assert d["source"] == "curated" and d["decoders"][0]["n"] == 286 and "Fan" in d["decoders"][0]["name"]
    assert registry.describe("SCMplus")["decoders"][0]["n"] == 154
    unknown = registry.describe("Some-NewThing")
    assert unknown["source"] == "inferred" and "description" in unknown["uncertain"]
    # every curated decoder number exists in the installed rtl_433
    nums = {x["n"] for x in decs["decoders"]}
    assert all(n in nums for p in registry.PROTOCOLS for n in p.decoder)


def test_decoder_guess_is_marked_uncertain():
    g = registry.decoder_guess("Govee-Water")
    assert g and g["match"] >= 0.5 and "Govee" in g["name"]


# ------------------------------------------------------------------ dedup, repeats, interval, collisions
def test_repeats_inside_a_burst_are_one_transmission(st):
    for i in range(3):                                   # rtl_433 prints a burst's copies within a second
        feed(st, TPMS, at(seconds=i * 0.3))
    d = st.one("SELECT * FROM devices")
    assert (d["packets"], d["transmissions"]) == (3, 1)
    assert [p["repeat"] for p in st.q("SELECT repeat FROM packets ORDER BY id")] == [0, 1, 1]


def test_interval_is_the_median_gap(st):
    for i, s in enumerate([0, 31, 62, 92, 124, 600]):    # one long gap (hopping away) doesn't move the median
        feed(st, ACURITE, at(seconds=s), temperature_C=17 + i * 0.1)
    d = st.one("SELECT interval_s FROM devices")
    assert d["interval_s"] == 31.0


def test_two_sensors_sharing_an_id_are_flagged(st):
    for i in range(12):
        feed(st, ACURITE, at(minutes=i))
    feed(st, ACURITE, at(minutes=12))
    feed(st, ACURITE, at(minutes=12, seconds=1), temperature_C=4.0)      # a second sensor, same id and channel
    d = st.one("SELECT collisions FROM devices")
    assert d["collisions"] == 1
    ev = st.q("SELECT * FROM discoveries WHERE kind='unusual'")
    assert len(ev) == 1 and "share this identity" in ev[0]["detail"]


def test_distinct_identities_are_distinct_devices(st):
    feed(st, ACURITE, at())
    feed(st, ACURITE, at(1), id=24)
    feed(st, ACURITE, at(2), channel=2)
    assert st.one("SELECT COUNT(*) AS n FROM devices")["n"] == 3


# ------------------------------------------------------------------ privacy
def test_meter_readings_only_for_your_own_meter(st):
    """The SCMplus question: rtl_433 decodes the consumption; BlueWatch's ingestion removed it (meter_safe). Here it
    is kept for a meter marked owned/authorized and removed (and said so) for the rest."""
    feed(st, SCMPLUS, at())
    p = json.loads(st.one("SELECT raw FROM packets")["raw"])
    assert "consumption" not in p and p["_redacted"] == ["consumption"] and p["tamper"] == "0x0000"
    dev = st.one("SELECT id, last_telemetry FROM devices")
    assert "consumption" not in json.loads(dev["last_telemetry"])
    st.update_device(dev["id"], ownership="owned")
    feed(st, SCMPLUS, at(5), consumption=4729390)
    p = json.loads(st.one("SELECT raw FROM packets ORDER BY id DESC")["raw"])
    assert p["consumption"] == 4729390 and "_redacted" not in p
    tel = st.q("SELECT field, value FROM telemetry")
    assert {"field": "consumption", "value": 4729390.0} in tel


def test_telemetry_history_only_for_authorized_devices(st):
    feed(st, ACURITE, at())
    assert st.q("SELECT * FROM telemetry") == []
    dev_id = st.one("SELECT id FROM devices")["id"]
    st.update_device(dev_id, ownership="authorized")              # the kept packet is charted from now on
    assert {r["field"] for r in st.q("SELECT field FROM telemetry")} == {"temperature_C", "battery_ok", "button"}
    feed(st, ACURITE, at(1), temperature_C=18.0)
    assert [r["value"] for r in st.q("SELECT value FROM telemetry WHERE field='temperature_C' ORDER BY at")] == [17.2, 18.0]
    st.update_device(dev_id, ownership="")                 # no longer authorized: its history goes
    assert st.q("SELECT * FROM telemetry") == []
    d = views.device_detail(st, dev_id, {}, at(2))
    assert d["timeline"] is None


def test_third_party_vehicles_are_forgotten_and_never_announced(st):
    feed(st, TPMS, at())
    assert st.q("SELECT * FROM discoveries WHERE kind='new_device'") == []     # no per-car event
    assert st.q("SELECT * FROM discoveries WHERE kind='new_protocol'")          # the protocol is news
    st.prune(at(60 * 23))
    assert st.one("SELECT COUNT(*) AS n FROM devices")["n"] == 1
    st.prune(at(60 * 25))
    assert st.one("SELECT COUNT(*) AS n FROM devices")["n"] == 0
    assert st.one("SELECT COUNT(*) AS n FROM packets")["n"] == 0
    assert st.one("SELECT SUM(packets) AS n FROM hourly")["n"] == 1             # the anonymous statistics stay


def test_your_own_car_is_kept(st):
    feed(st, TPMS, at())
    st.update_device(st.one("SELECT id FROM devices")["id"], ownership="owned", name="Left front")
    st.prune(at(60 * 48))
    assert st.one("SELECT name FROM devices")["name"] == "Left front"


def test_retention_windows(st):
    feed(st, ACURITE, at())
    feed(st, FAN, at())
    st.update_device(st.one("SELECT id FROM devices WHERE model='UniFan-24V'")["id"], ownership="owned")
    st.prune(at(60 * 24 * 3))                       # 3 days: third-party packets gone, yours kept
    assert [r["model"] for r in st.q("SELECT model FROM packets")] == ["UniFan-24V"]
    st.prune(at(60 * 24 * 91))                      # 91 days: an unnamed third-party device not heard is removed
    assert [r["model"] for r in st.q("SELECT model FROM devices")] == ["UniFan-24V"]


def test_forget_and_purge(st):
    feed(st, ACURITE, at())
    feed(st, FAN, at())
    did = st.one("SELECT id FROM devices WHERE model='UniFan-24V'")["id"]
    assert st.forget_device(did) == {"packets": 1, "telemetry": 0, "discoveries": 1, "devices": 1}
    assert st.purge_packets(owned=False) == 1


def test_update_device_validates(st):
    feed(st, ACURITE, at())
    did = st.one("SELECT id FROM devices")["id"]
    with pytest.raises(ValueError):
        st.update_device(did, ownership="stolen")
    with pytest.raises(ValueError):
        st.update_device(did, category_override="spaceship")
    d = st.update_device(did, name="Porch\x07 sensor", category_override="weather", max_silence_s=5, monitor=True)
    assert d["name"] == "Porch sensor" and d["category"] == "weather" and d["max_silence_s"] == 60.0 and d["monitor"] == 1
    feed(st, ACURITE, at(1))
    assert st.device(did)["category"] == "weather"                             # the override survives ingest


# ------------------------------------------------------------------ discoveries
def test_discoveries_are_made_once(st):
    for i in range(5):
        feed(st, ACURITE, at(i))
    kinds = sorted(r["kind"] for r in st.q("SELECT kind FROM discoveries"))
    assert kinds == ["new_band", "new_device", "new_frequency", "new_modulation", "new_protocol"]
    feed(st, FAN, at(6))
    assert sorted(r["kind"] for r in st.q("SELECT kind FROM discoveries WHERE subject LIKE 'UniFan%'")) == \
        ["new_device", "new_protocol"]                                         # same band, frequency, modulation


def test_hopping_meters_dont_flood_new_frequencies(st):
    for i, f in enumerate([903.1, 908.2, 914.6, 921.9]):
        feed(st, SCMPLUS, at(i), freq=f, id=1000 + i)
    assert st.q("SELECT * FROM discoveries WHERE kind='new_frequency'") == []


def test_unusual_frequency_and_rate(st):
    for i in range(12):
        feed(st, ACURITE, at(i), temperature_C=17.0)
    feed(st, ACURITE, at(12), freq=434.6)
    ev = st.q("SELECT detail FROM discoveries WHERE kind='unusual'")
    assert len(ev) == 1 and "outside its usual" in ev[0]["detail"]
    feed(st, ACURITE, at(12, 5))                    # also unusual, same day: still one event
    assert len(st.q("SELECT * FROM discoveries WHERE kind='unusual'")) == 1


def test_low_battery_only_for_yours_and_once_per_episode(st):
    feed(st, ACURITE, at(), battery_ok=0)
    assert st.q("SELECT * FROM discoveries WHERE kind='battery_low'") == []    # not yours: nothing
    did = st.one("SELECT id FROM devices")["id"]
    st.update_device(did, ownership="owned")
    feed(st, ACURITE, at(1), battery_ok=0)
    feed(st, ACURITE, at(2), battery_ok=0)
    assert len(st.q("SELECT * FROM discoveries WHERE kind='battery_low'")) == 1
    feed(st, ACURITE, at(3), battery_ok=1)                                     # batteries changed: resolved
    feed(st, ACURITE, at(60), battery_ok=0)                                    # and a later episode is new
    ev = st.q("SELECT resolved_at FROM discoveries WHERE kind='battery_low' ORDER BY id")
    assert len(ev) == 2 and ev[0]["resolved_at"] and ev[1]["resolved_at"] is None


def test_monitored_device_silence(st):
    for i in range(4):
        feed(st, ACURITE, at(seconds=31 * i))
    did = st.one("SELECT id FROM devices")["id"]
    st.update_device(did, monitor=True)
    assert discovery.check(st, at(10)) == []                                    # 4x31 s < 15 min floor
    assert len(discovery.check(st, at(20))) == 1
    assert discovery.check(st, at(30)) == []                                    # once
    feed(st, ACURITE, at(31))
    ev = st.one("SELECT * FROM discoveries WHERE kind='silent'")
    assert ev["resolved_at"] and ev["severity"] == "warning"


def test_feed_down_and_quiet_receiver(st):
    st.receiver_update("OBS-R09", connected=0, disconnected_at=store.iso(at()), last_error="feed: refused")
    assert discovery.check(st, at(5)) == []
    made = discovery.check(st, at(11))
    assert len(made) == 1 and "refused" in st.one("SELECT detail FROM discoveries")["detail"]
    st.receiver_update("OBS-R09", connected=1, connected_at=store.iso(at(12)), watch_state="running")
    discovery.check(st, at(13))
    assert st.one("SELECT resolved_at FROM discoveries WHERE kind='feed_down'")["resolved_at"]
    st.receiver_update("OBS-R09", last_level_at=store.iso(at(12 + 60 * 7)), last_line_at=store.iso(at(12 + 60 * 7)))
    assert discovery.check(st, at(12 + 60 * 7))                                  # 7 h connected, nothing decoded
    assert st.one("SELECT kind FROM discoveries WHERE kind='quiet'")
    st.receiver_update("OBS-R09", watch_state="off")                            # the watch is off: not a fault
    st.execute("DELETE FROM discoveries")
    assert discovery.check(st, at(12 + 60 * 9)) == []


def test_discovery_states(st):
    feed(st, ACURITE, at())
    ids = [r["id"] for r in st.q("SELECT id FROM discoveries")]
    assert st.set_discovery_state(ids[:1], "dismissed", at()) == 1
    assert st.set_discovery_state(None, "ack", at()) == len(ids) - 1
    with pytest.raises(ValueError):
        st.set_discovery_state(None, "deleted", at())
    assert [e["id"] for e in views.discoveries(st, {})["discoveries"]] == ids[:0:-1]


# ------------------------------------------------------------------ views
def _populate(st):
    for i in range(20):
        feed(st, ACURITE, at(i * 2), temperature_C=17 + i / 10)
    feed(st, SCMPLUS, at(5))
    feed(st, TPMS, at(7))
    feed(st, FAN, at(9))


def test_overview(st):
    _populate(st)
    o = views.overview(st, {"today": [store.iso(T0.replace(hour=0))]}, at(40))
    assert o["devices"]["total"] == 4 and o["devices"]["active_1h"] == 4 and o["devices"]["new_today"] == 4
    assert o["protocols"] == 4 and o["new_protocols_today"] == 4 and o["packets_total"] == 23
    assert {b["band"] for b in o["active_bands"]} == {"433 MHz", "315 MHz", "915 MHz"}
    assert o["strongest"][0]["model"] == "Acurite-606TX" and len(o["strip"]) == 24
    assert o["derived_from"] == "decoded packets"


def test_device_list_filters_search_and_paging(st):
    _populate(st)
    assert views.devices(st, {"category": ["utility"]}, at(40))["total"] == 1
    assert views.devices(st, {"q": ["Abarth"]}, at(40))["devices"][0]["category"] == "automotive"
    page = views.devices(st, {"limit": ["2"], "offset": ["2"], "sort": ["model"]}, at(40))
    assert page["total"] == 4 and [d["model"] for d in page["devices"]] == ["SCMplus", "UniFan-24V"]
    with pytest.raises(views.BadRequest):
        views.devices(st, {"sort": ["id; DROP TABLE devices"]}, at(40))
    assert views.devices(st, {}, at(40))["devices"][0]["status"] == "active"


def test_packets_live_paging_and_search(st):
    _populate(st)
    first = views.packets(st, {"limit": ["5"]}, at(40))
    assert len(first["packets"]) == 5 and first["packets"][0]["id"] == first["last_id"]
    feed(st, FAN, at(41))
    newer = views.packets(st, {"after": [str(first["last_id"])]}, at(41))
    assert [p["model"] for p in newer["packets"]] == ["UniFan-24V"]
    assert {p["model"] for p in views.packets(st, {"q": ["pressure_kPa"]}, at(41))["packets"]} == {"Abarth-124Spider"}
    assert all(p["band"] == "433 MHz" for p in views.packets(st, {"band": ["433 MHz"]}, at(41))["packets"])


def test_export_is_yours_only_and_csv_safe(st):
    _populate(st)
    fan = st.one("SELECT id FROM devices WHERE model='UniFan-24V'")["id"]
    name, body, ctype = views.export(st, {"format": ["csv"]}, at(40))
    assert ctype == "text/csv" and body.decode().count("\n") == 1                # header only: nothing is yours
    st.update_device(fan, ownership="owned", name="=HYPERLINK(\"x\")")
    feed(st, FAN, at(41))
    _, body, _ = views.export(st, {"format": ["csv"]}, at(42))
    rows = list(csv.DictReader(io.StringIO(body.decode())))
    assert len(rows) == 2 and rows[0]["device_name"].startswith("'=") and rows[0]["button_code"] == "8"
    _, body, ctype = views.export(st, {"format": ["json"], "device": [str(fan)]}, at(42))
    assert ctype == "application/json" and len(json.loads(body)) == 2
    with pytest.raises(views.BadRequest):
        views.export(st, {"format": ["xml"]}, at(42))


def test_spectrum_is_labelled_packet_derived(st):
    _populate(st)
    sp = views.spectrum(st, {"range": ["24h"], "tz": ["-300"]}, at(40))
    assert "not a spectrum measurement" in sp["note"]
    assert {b["name"] for b in sp["bands"]} == {"315 MHz", "345 MHz", "390 MHz", "433 MHz", "868 MHz", "915 MHz"}
    assert sum(b["packets"] for b in sp["bands"]) == 23
    assert {x["mhz"] for x in sp["by_freq"]} >= {433.9, 914.6, 315.0}
    assert sum(sp["hour_of_day"]) == 23 and sp["hour_of_day"][7] == 23            # 12 UTC = 07 at UTC-5
    assert {m["modulation"] for m in sp["modulation"]} == {"ASK", "FSK"}


def test_noise_floor_is_stored_as_a_measurement(st):
    st.receiver_update("OBS-R09")
    for i in range(3):
        st.add_noise("OBS-R09", 433.92, -41.0 - i, at(seconds=i * 5))
    sp = views.spectrum(st, {"range": ["1h"]}, at(1))
    assert len(sp["noise"]) == 1 and sp["noise"][0]["level"] == pytest.approx(-42.0)
    assert sp["noise"][0]["level_min"] == -43.0 and sp["noise"][0]["level_max"] == -41.0


def test_ranges():
    now = at()
    assert views.range_of({"range": ["7d"]}, now)[0] == now - dt.timedelta(days=7)
    frm, to, r = views.range_of({"from": ["2026-12-01T00:00:00Z"], "to": ["2026-12-02T00:00:00Z"]}, now)
    assert r == "custom" and (to - frm).days == 1
    for bad in ({"range": ["1y"]}, {"from": ["yesterday"]}, {"from": ["2026-12-07T00:00:00Z"]}):
        with pytest.raises(views.BadRequest):
            views.range_of(bad, now)


def test_analytics_and_protocol_library(st):
    _populate(st)
    a = views.analytics(st, {"range": ["24h"]}, at(40))
    assert a["bucket"] == "hour" and sum(x["packets"] for x in a["activity"]) == 23
    assert a["devices"][0]["new_devices"] == 4
    lib = views.protocols(st, {"all": ["1"]})
    heard = [p for p in lib["protocols"] if p["observed"]]
    assert len(heard) == 4 and any(not p["observed"] for p in lib["protocols"])
    p = views.protocol(st, "SCMplus")
    assert p["observed"] and "consumption" not in {f["key"] for f in p["observed_fields"]}


def test_units():
    assert views.unit_convert("temperature_C", 20.0, "imperial") == (68.0, "°F")
    assert views.unit_convert("pressure_kPa", 238.74, "imperial") == (34.63, "PSI")
    assert views.unit_convert("temperature_F", 68.0, "metric") == (20.0, "°C")
    assert views.unit_convert("rain_in", 1.0, "metric") == (25.4, "mm")
    assert views.unit_convert("humidity", 50, "imperial") == (50, "%")


def test_store_migrates_and_refuses_newer(tmp_path):
    s = config.Settings(data_dir=str(tmp_path))
    store.Store(s.db_path, s).close()
    import sqlite3
    db = sqlite3.connect(s.db_path)
    assert db.execute("PRAGMA user_version").fetchone()[0] == store.SCHEMA_VERSION
    db.execute("PRAGMA user_version=99")
    db.commit()
    db.close()
    with pytest.raises(RuntimeError):
        store.Store(s.db_path, s)


def test_config(tmp_path):
    p = tmp_path / "rfobs.toml"
    p.write_text('[rfobs]\npackets_days_other = 1\n[[rfobs.bands]]\nname = "433"\nlo = 433\nhi = 435\n')
    s = config.load(str(p))
    assert s.packets_days_other == 1 and s.bands == [{"name": "433", "lo": 433.0, "hi": 435.0}]
    for bad in ('[rfobs]\nfeeds = [{target = "tcp:192.0.2.1:5051"}]', '[rfobs]\nbogus = 1',
                '[[rfobs.bands]]\nname = "x"\nlo = 5\nhi = 4'):
        p.write_text(bad)
        with pytest.raises(ValueError):
            config.load(str(p))


# ------------------------------------------------------------------ the feed reader
def test_feed_reader_against_a_fake_rflog_feed(st, tmp_path):
    status = tmp_path / "status.json"
    status.write_text(json.dumps({"state": "running", "antenna": "discone", "gain_running": "auto", "hop_s": 15,
                                  "sample_rate": "1000k", "lease_held": True, "plan": ["433.92M", "315M"]}))
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    port = srv.getsockname()[1]
    lines = [json.dumps({"starlab_feed": "rtl433", "plan": ["433.92M", "315M"], "receiver": "OBS-R09"}),
             "SDR: Tuned to 433.920MHz.", "Auto Level: Current noise level -41.7 dB, estimated noise -41.6 dB",
             json.dumps(ACURITE), "{not json", json.dumps({"no": "model"}), "x" * 70000, json.dumps(FAN)]
    sent = threading.Event()

    def serve():
        c, _ = srv.accept()
        for ln in lines:
            c.sendall(ln.encode() + b"\n")
        sent.set()
        c.recv(1)                                       # hold until the reader closes
        c.close()
    threading.Thread(target=serve, daemon=True).start()
    r = ingest.FeedReader(st, {"target": f"tcp:127.0.0.1:{port}", "status_file": str(status), "receiver_model": "V3"},
                          clock=lambda: T0, retry_s=0.1)
    t = threading.Thread(target=r.session, daemon=True)
    t.start()
    sent.wait(5)
    for _ in range(100):
        if st.one("SELECT COUNT(*) AS n FROM packets")["n"] == 2:
            break
        threading.Event().wait(0.05)
    r.stop()
    t.join(10)
    rx = st.one("SELECT * FROM receivers WHERE name='OBS-R09'")
    assert rx["antenna"] == "discone" and rx["sample_rate"] == "1000k" and rx["model"] == "V3"
    assert rx["tuned_mhz"] == 433.92 and rx["noise_db"] == -41.6 and rx["errors"] == 1 and rx["packets"] == 2
    assert rx["connected"] == 0 and rx["disconnected_at"]
    assert {p["model"] for p in st.q("SELECT model FROM packets")} == {"Acurite-606TX", "UniFan-24V"}
    assert st.one("SELECT antenna FROM devices WHERE model='Acurite-606TX'")["antenna"] == "discone"
    srv.close()


def test_feed_reader_never_writes_to_the_feed():
    src = (ingest.__file__)
    text = open(src).read()
    assert ".send(" not in text and "sendall" not in text


def test_backfill_from_bluewatch_export(tmp_path):
    from aobs.rfobs import cli
    exp = tmp_path / "rf-log.json"
    exp.write_text(json.dumps([{"id": 2, "timestamp": "2026-12-06T00:04:57Z", "model": "Acurite-606TX", "raw": ACURITE},
                               {"id": 1, "timestamp": "2026-12-05T15:22:53Z", "model": "SCMplus",
                                "raw": {"model": "SCMplus", "id": 1, "mod": "ASK", "freq": 914.8}}]))
    s = config.Settings(data_dir=str(tmp_path / "d"))
    assert cli.backfill(s, exp, "OBS-R09") == {"stored": 2, "skipped": 0, "database": str(s.db_path)}
    x = store.Store(s.db_path, s)
    assert [r["model"] for r in x.q("SELECT model FROM packets ORDER BY id")] == ["SCMplus", "Acurite-606TX"]
    assert x.one("SELECT first_seen FROM protocols WHERE model='SCMplus'")["first_seen"].startswith("2026-12-05T15:22")


# ------------------------------------------------------------------ environmental sensor cards
WEATHER = {"model": "Fineoffset-WH24", "id": 140, "battery_ok": 0, "temperature_C": 3.1, "humidity": 82,
           "wind_dir_deg": 225, "wind_avg_m_s": 1.4, "wind_max_m_s": 2.2, "rain_mm": 120.6, "uv": 2, "light_lux": 1800,
           "mic": "CRC", "freq": 433.92, "rssi": -9.0, "snr": 15.0}
SOIL = {"model": "Fineoffset-WH51", "id": "0d4e2a", "battery_ok": 1, "battery_mV": 1600, "moisture": 37,
        "freq": 433.92, "rssi": -14.0, "snr": 12.0}


def test_env_fields_are_found_by_key_not_by_model():
    assert registry.env_fields(ACURITE) == ["temperature_C"]
    assert registry.env_fields({**WEATHER, "temperature_1_F": 40.0}) == [
        "temperature_1_F", "temperature_C", "humidity", "rain_mm", "wind_avg_m_s", "wind_max_m_s", "wind_dir_deg",
        "light_lux", "uv"]
    assert registry.env_fields(SOIL) == ["moisture"]
    assert registry.env_fields(TPMS) == ["temperature_C"]           # by key; the view leaves vehicles out
    assert registry.env_fields(SCMPLUS) == [] and registry.env_fields(FAN) == []
    assert registry.env_fields({"humidity": True, "temperature_C": "warm"}) == []
    assert registry.field_info("humidity_2")["unit"] == "%"


def test_environment_cards_latest_reading_battery_signal_and_staleness(st):
    for i in range(5):                                               # every 31 s, like id 23 on 12-05
        feed(st, ACURITE, at(seconds=31 * i), temperature_C=17.0 + i / 10)
    feed(st, WEATHER, at(1))
    feed(st, SOIL, at(1))
    feed(st, TPMS, at(1))                                            # a car: never a sensor card
    feed(st, FAN, at(1))                                             # no environmental readings
    e = views.environment(st, {}, at(3))
    cards = {c["model"]: c for c in e["sensors"]}
    assert set(cards) == {"Acurite-606TX", "Fineoffset-WH24", "Fineoffset-WH51"}
    a = cards["Acurite-606TX"]
    assert a["channel"] == "1" and a["battery"] == "ok" and a["readings"][0]["key"] == "temperature_C"
    assert a["readings"][0]["value"] == 17.4 and a["readings"][0]["unit"] == "°C" and a["rssi_last"] == -6.95
    assert a["interval_s"] == 31.0 and a["stale_after_s"] == 900.0 and a["current"] is True
    assert "history" not in a                                        # not yours: the latest reading only
    w = cards["Fineoffset-WH24"]
    assert w["battery"] == "low" and [r["kind_env"] for r in w["readings"]][:3] == ["temperature", "humidity", "rain"]
    assert w["stale_after_s"] == 3600.0                              # interval unknown yet
    assert cards["Fineoffset-WH51"]["readings"][0]["unit"] == "%"
    assert views.environment(st, {}, at(2 + 16))["sensors"][0]["current"] is False    # 15 min floor passed
    assert next(c for c in views.environment(st, {}, at(50))["sensors"] if c["model"] == "Fineoffset-WH24")["current"]
    assert not next(c for c in views.environment(st, {}, at(62))["sensors"] if c["model"] == "Fineoffset-WH24")["current"]


def test_environment_history_only_for_yours_daily_in_local_days(st):
    feed(st, ACURITE, at(-60 * 24 * 3))
    dev = st.one("SELECT id FROM devices")["id"]
    st.update_device(dev, ownership="owned")
    # three days of readings every 2 h: a 10-degree daily swing
    for h in range(0, 72, 2):
        feed(st, ACURITE, at(-60 * 24 * 3 + 60 * h + 1), temperature_C=10.0 + (h % 24) / 2.3)
    feed(st, ACURITE, at(-30), temperature_C=21.0)
    e = views.environment(st, {"tz": ["-300"]}, at())                # EST
    card = e["sensors"][0]
    assert card["ownership"] == "owned" and e["tz_minutes"] == -300
    h = card["history"]["temperature_C"]
    assert h["counter"] is False and h["last24h"] and all(p[0] >= "2026-12-05T12:00" for p in h["last24h"])
    days = {d["day"]: d for d in h["daily"]}
    assert set(days) <= {"2026-12-02", "2026-12-03", "2026-12-04", "2026-12-05", "2026-12-06"}
    assert all(d["min"] <= d["avg"] <= d["max"] for d in h["daily"])
    # local days (EST): 12-05 05:00Z up to 12-06 05:00Z is 12-05
    rows = st.q("SELECT value FROM telemetry WHERE field='temperature_C' AND at>='2026-12-05T05' AND at<'2026-12-06T05'")
    vals = [r["value"] for r in rows]
    assert days["2026-12-05"]["n"] == len(vals) and days["2026-12-05"]["min"] == min(vals)
    assert days["2026-12-05"]["max"] == max(vals) and days["2026-12-05"]["avg"] == round(sum(vals) / len(vals), 3)
    st.update_device(dev, ownership="")                              # no longer yours: no history
    assert "history" not in views.environment(st, {}, at())["sensors"][0]


def test_environment_rain_total_gives_the_daily_increase(st):
    feed(st, WEATHER, at(-60 * 20))
    dev = st.one("SELECT id FROM devices")["id"]
    st.update_device(dev, ownership="authorized")
    for i, mm in enumerate((120.6, 121.0, 123.5, 124.1, 0.0, 0.8)):   # the gauge resets (battery change)
        feed(st, WEATHER, at(-60 * 10 + 60 * i), rain_mm=mm)
    h = views.environment(st, {}, at())["sensors"][0]["history"]
    assert h["rain_mm"]["counter"] is True and h["rain_mm"]["daily"][-1]["increase"] == 4.3
    assert {"temperature_C", "humidity", "wind_dir_deg", "uv"} <= set(h) and h["humidity"]["counter"] is False


def test_environment_view_settings(tmp_path):
    with pytest.raises(ValueError):
        config.Settings(env_stale_factor=0).validate()
    s = config.Settings(data_dir=str(tmp_path), env_stale_factor=2, env_stale_min_s=60)
    x = store.Store(s.db_path, s)
    try:
        for i in range(4):
            x.ingest({**ACURITE}, "OBS-R09", at(seconds=31 * i))
        c = views.environment(x, {}, at(seconds=31 * 3 + 61))["sensors"][0]
        assert c["stale_after_s"] == 62.0 and c["current"] is True
        assert views.environment(x, {}, at(seconds=31 * 3 + 63))["sensors"][0]["current"] is False
    finally:
        x.close()
