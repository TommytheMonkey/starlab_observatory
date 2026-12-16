"""2m Sats after the R05 "no signal" investigation (2026-12-16): the ISS only for announced events, SONATE-2 and NO-44
only when SatNOGS Network heard them lately, a Doppler-tracked signal test on every recording, and an outcome per pass
that tells "the satellite was off" from "this station missed it"."""
from __future__ import annotations

import dataclasses
import datetime as dt
import json
import pathlib
import sqlite3
from typing import Any

import numpy as np
import pytest

from aobs.sats2m import harvest, planner, status, tracked
from aobs.sats2m.config import Settings, check_live, load
from aobs.sats2m.store import Store
from aobs.sats2m.targets import BY_KEY, TARGETS, with_live

ROOT = pathlib.Path(__file__).resolve().parents[1]
UTC = dt.timezone.utc
NOW = dt.datetime(2026, 12, 16, 15, 0, tzinfo=UTC)
RATE = 288_000


@pytest.fixture
def s(tmp_path: pathlib.Path) -> Settings:
    st = load(str(ROOT / "deploy" / "sats2m.example.toml"))
    st.data_dir = str(tmp_path / "d")
    return st


def p(norad: int, aos: dt.datetime, minutes: float = 10, el: float = 40.0) -> dict[str, Any]:
    return {"norad": norad, "aos": aos.isoformat(), "los": (aos + dt.timedelta(minutes=minutes)).isoformat(),
            "max_elevation_deg": el}


def plan(passes: list[dict[str, Any]], live: dict[str, Any] | None = None,
         st: dict[str, Any] | None = None) -> dict[str, dict[str, Any]]:
    targets = [(with_live(t, check_live(live or {})), True) for t in TARGETS]
    rows = planner.plan(targets, passes, st or {}, {}, [], {}, NOW, 12.0, 60, 60)
    return {r["target"]: r for r in rows}


def ev(heard: int, obs: int = 3) -> dict[str, Any]:
    return {"evidence": {"observations": obs, "heard": heard, "hours": 48.0,
                         "last_heard": "2026-12-16T11:00:00Z" if heard else None}}


# ------------------------------------------------------------------ settings
def test_windows_and_events_only_are_validated() -> None:
    out = check_live({"targets": {"iss": {"events_only": True, "windows": [
        {"start": "2026-12-20T12:00Z", "end": "2026-12-20T13:00Z", "note": "SSTV"},
        {"start": "2026-12-20T10:00:00+00:00", "end": "2026-12-20T10:30:00+00:00"}]}}})
    assert [w["start"] for w in out["targets"]["iss"]["windows"]] == ["2026-12-20T10:00:00Z", "2026-12-20T12:00:00Z"]
    for bad, why in (({"iss": {"windows": [{"start": "2026-12-20T10:00", "end": "2026-12-20T11:00Z"}]}}, "time zone"),
                     ({"iss": {"windows": [{"start": "2026-12-20T11:00Z", "end": "2026-12-20T10:00Z"}]}}, "end after"),
                     ({"iss": {"windows": [{"start": "2026-12-01T00:00Z", "end": "2026-12-30T00:00Z"}]}}, "14 days"),
                     ({"iss": {"windows": [{"start": "x", "end": "y"}]}}, "not a date"),
                     ({"no44": {"windows": []}}, "windows only for"),
                     ({"sonate2": {"events_only": False}}, "ISS only"),
                     ({"iss": {"events_only": "no"}}, "true/false")):
        with pytest.raises(ValueError, match=why):
            check_live({"targets": bad})


def test_satnogs_network_settings_are_https_and_capped(s: Settings) -> None:
    s.satnogs_pages = 10
    with pytest.raises(ValueError, match="throttles"):
        s.validate()
    s.satnogs_pages, s.satnogs_network_url = 3, "http://network.satnogs.org/api"
    with pytest.raises(ValueError, match="https"):
        s.validate()


# ------------------------------------------------------------------ the gates
def test_iss_books_only_inside_an_announced_window_by_default() -> None:
    aos = NOW + dt.timedelta(hours=2)
    r = plan([p(25544, aos)])["iss"]
    assert r["decision"] == "skip" and "announced events" in r["why"] and "Settings" in r["why"]
    win = {"targets": {"iss": {"windows": [{"start": (aos - dt.timedelta(hours=1)).isoformat(),
                                            "end": (aos + dt.timedelta(minutes=5)).isoformat(), "note": "ARISS contact"}]}}}
    r = plan([p(25544, aos)], win)["iss"]
    assert r["decision"] == "book" and r["gate"] == "window: ARISS contact"
    assert plan([p(25544, aos)], {"targets": {"iss": {"events_only": False}}})["iss"]["decision"] == "book"


def test_sonate2_and_no44_need_satnogs_evidence() -> None:
    aos = NOW + dt.timedelta(hours=2)
    passes = [p(59112, aos), p(26931, aos + dt.timedelta(hours=2))]
    rows = plan(passes, st={"sonate2": ev(0), "no44": ev(0, obs=0)})
    assert rows["sonate2"]["decision"] == "skip" and "nobody heard SONATE-2 on 145.825 MHz in 48 h" in rows["sonate2"]["why"]
    assert "activation window" in rows["sonate2"]["why"]
    assert rows["no44"]["decision"] == "skip" and "NO-44" in rows["no44"]["why"]
    rows = plan(passes, st={"sonate2": ev(2), "no44": ev(1)})
    assert rows["sonate2"]["decision"] == "book" and rows["sonate2"]["gate"].startswith("SatNOGS: heard 2026-12-16T11:00")
    assert rows["no44"]["decision"] == "book"
    act = {"targets": {"sonate2": {"windows": [{"start": aos.isoformat(), "end": (aos + dt.timedelta(hours=3)).isoformat(),
                                                "note": "activation"}]}}}
    assert plan(passes, act, st={"sonate2": ev(0), "no44": ev(0)})["sonate2"]["decision"] == "book"
    # never looked (SatNOGS unreachable since the start): recorded, and the page says why
    r = plan(passes)["sonate2"]
    assert r["decision"] == "book" and "not checked" in r["gate"]


def test_ao73_and_ao7_keep_their_old_gates() -> None:
    assert not BY_KEY["ao73"].gate and not BY_KEY["ao7"].gate and BY_KEY["ao7"].mode_unknown
    assert BY_KEY["iss"].downlink_key == "voice-145"                       # 145.825 stays dropped


# ------------------------------------------------------------------ SatNOGS Network
def obs(i: int, start: dt.datetime, hz: int = 145_825_000, st: str = "unknown", wf: str | None = None,
        demod: bool = False) -> dict[str, Any]:
    return {"id": i, "start": start.isoformat(), "end": (start + dt.timedelta(minutes=10)).isoformat(), "status": st,
            "waterfall_status": wf, "demoddata": [{"x": 1}] if demod else [], "transmitter_downlink_low": hz}


class Pages:
    def __init__(self, pages: list[list[dict[str, Any]]], next_base: str = "https://network.satnogs.org/api"):
        self.pages, self.urls, self.base = pages, [], next_base

    def __call__(self, url: str) -> tuple[Any, str | None]:
        self.urls.append(url)
        i = len(self.urls) - 1
        nxt = f"{self.base}/observations/?cursor={i + 1}" if i + 1 < len(self.pages) else None
        return self.pages[i], nxt


def test_observations_page_through_satnogs_only_and_stop_at_the_cap(s: Settings) -> None:
    t0 = NOW - dt.timedelta(hours=5)
    pg = Pages([[obs(1, t0)], [obs(2, t0)], [obs(3, t0)], [obs(4, t0)]])
    got, complete = status.observations(s.satnogs_network_url, 59112, t0, NOW, pg, 3)
    assert [o["id"] for o in got] == [1, 2, 3] and not complete and len(pg.urls) == 3
    assert "norad_cat_id=59112" in pg.urls[0] and "satellite__norad_cat_id" not in pg.urls[0]
    assert all(u.startswith("https://network.satnogs.org/api/observations/") for u in pg.urls)
    assert not any(k in u for u in pg.urls for k in ("lat", "lon", "callsign", "station"))
    evil = Pages([[obs(1, t0)], [obs(2, t0)]], next_base="https://evil.example/api")
    got, complete = status.observations(s.satnogs_network_url, 59112, t0, NOW, evil, 3)
    assert [o["id"] for o in got] == [1] and len(evil.urls) == 1


def test_evidence_counts_only_heard_observations_on_our_downlink(s: Settings) -> None:
    t0 = NOW - dt.timedelta(hours=10)
    pages = Pages([[obs(1, t0, st="good"), obs(2, t0, wf="with-signal"), obs(3, t0, demod=True),
                    obs(4, t0, st="bad", wf="without-signal"), obs(5, t0, hz=145_840_000, st="good"),   # the CW beacon
                    obs(6, NOW - dt.timedelta(hours=60), st="good")]])                                # too old
    e = status.evidence(s, BY_KEY["sonate2"], pages, NOW)
    assert (e["observations"], e["heard"], e["ids"]) == (4, 3, [1, 2, 3]) and e["complete"]
    # AO-7's mode B transponder: an observation tuned anywhere inside it counts
    ao7 = {**obs(7, t0, hz=145_925_000, st="good"), "transmitter_downlink_high": 145_975_000}
    assert status.summarize(BY_KEY["ao7"], [ao7], t0 - dt.timedelta(hours=1), NOW)["heard"] == 1


class OnePage(Pages):
    """Every lookup: one page, no next link."""
    def __call__(self, url: str) -> tuple[Any, str | None]:
        self.urls.append(url)
        return self.pages[0], None


def test_refresh_stores_evidence_for_the_gated_targets_only(s: Settings) -> None:
    from test_sats2m import Net
    pages = OnePage([[obs(1, NOW - dt.timedelta(hours=3), st="good")]])
    v = status.refresh(s, TARGETS, Net(), lambda: NOW, pages)
    assert v["sonate2"]["evidence"]["heard"] == 1 and v["no44"]["evidence"]["heard"] == 1   # both on 145.825
    assert any("norad_cat_id=26931" in u for u in pages.urls) and any("norad_cat_id=59112" in u for u in pages.urls)
    assert v["iss"]["evidence"] is None and v["ao73"]["evidence"] is None
    assert len(pages.urls) == 2                                            # one page each: complete
    assert json.loads(s.path("status.json").read_text())["sonate2"]["evidence"]["heard"] == 1


def test_pass_evidence_is_cached_per_target_per_day_and_failures_say_so(s: Settings) -> None:
    aos = NOW - dt.timedelta(hours=1)
    pages = OnePage([[obs(1, aos - dt.timedelta(hours=2), st="good"), obs(2, aos - dt.timedelta(hours=8), st="good")]])
    e = status.pass_evidence(s, BY_KEY["no44"], aos, aos + dt.timedelta(minutes=10), pages, NOW)
    assert e["heard"] == 1                                                  # the 8 h old one is outside ±3 h
    status.pass_evidence(s, BY_KEY["no44"], aos - dt.timedelta(hours=2), aos - dt.timedelta(hours=1, minutes=50), pages, NOW)
    assert len(pages.urls) == 1                                             # same day, already covered

    def down(url: str) -> Any:
        raise OSError("HTTP 429")
    assert status.pass_evidence(s, BY_KEY["ao73"], aos, aos + dt.timedelta(minutes=10), down, NOW) is None


# ------------------------------------------------------------------ the Doppler-tracked signal test
DUR_S = 40.0
CENTER = 145_764_000
LINK = 145_800_000


def doppler(norad: int, start: dt.datetime, duration_s: float, hz: float) -> Any:
    t = np.arange(0, duration_s + 1, 1.0)
    return t, (3000.0 - 6000.0 * t / duration_s) * hz / LINK            # +3 kHz -> -3 kHz over the recording


def cu8(path: pathlib.Path, amp: float, seed: int = 1) -> pathlib.Path:
    """Noise (8 LSB) plus a carrier on LINK following doppler(), on from 5 s to 35 s."""
    rng = np.random.default_rng(seed)
    n = int(RATE * DUR_S)
    t = np.arange(n) / RATE
    tc, sh = doppler(0, NOW, DUR_S, LINK)
    f = (LINK - CENTER) + np.interp(t, tc, sh)
    ph = 2 * np.pi * np.cumsum(f) / RATE
    z = 8.0 * (rng.standard_normal(n) + 1j * rng.standard_normal(n))
    z += amp * ((t > 5) & (t < 35)) * np.exp(1j * ph)
    iq = np.empty(2 * n, np.uint8)
    iq[0::2] = np.clip(np.round(127.4 + z.real), 0, 255)
    iq[1::2] = np.clip(np.round(127.4 + z.imag), 0, 255)
    iq.tofile(path)
    path.with_name(path.name + ".json").write_text(json.dumps({"center_frequency_hz": CENTER,
                                                               "capture": {"actual_start": NOW.isoformat()}}))
    return path


@pytest.fixture(scope="module")
def files(tmp_path_factory: pytest.TempPathFactory) -> dict[str, pathlib.Path]:
    d = tmp_path_factory.mktemp("iq")
    return {"carrier": cu8(d / f"ISS_OBS-R05_carrier_{CENTER}_{RATE}.cu8", 1.2),
            "noise": cu8(d / f"ISS_OBS-R05_noise_{CENTER}_{RATE}.cu8", 0.0, seed=2)}


def test_row_time_is_17_ffts_not_a_quarter_second(files: dict[str, pathlib.Path], tmp_path: pathlib.Path) -> None:
    r = tracked.measure(files["noise"], RATE, CENTER, [LINK], NOW, NOW + dt.timedelta(seconds=2),
                        NOW + dt.timedelta(seconds=38), doppler, 25544)
    assert r["row_s"] == round(17 * 4096 / RATE, 4) == 0.2418


def test_a_weak_carrier_on_the_doppler_track_is_heard_and_noise_is_not(files: dict[str, pathlib.Path],
                                                                       tmp_path: pathlib.Path) -> None:
    aos, los = NOW + dt.timedelta(seconds=2), NOW + dt.timedelta(seconds=38)
    yes = tracked.measure(files["carrier"], RATE, CENTER, [LINK], NOW, aos, los, doppler, 25544, tmp_path / "w.png")
    lk = yes["links"][0]
    assert yes["heard"] and lk["peak_bin_db"] >= lk["ctl_peak_bin_max_db"] + 3 and lk["rows_over_ctl_max"] >= 3
    assert lk["n_ctl"] >= 6 and 3 <= lk["peak_s_after_aos"] <= 33 and (tmp_path / "w.png").stat().st_size > 1000
    no = tracked.measure(files["noise"], RATE, CENTER, [LINK], NOW, aos, los, doppler, 25544)
    assert not no["heard"] and no["links"][0]["peak_bin_db"] < 10
    # without Doppler the same carrier wanders 6 kHz off a fixed +-1.5 kHz window: mostly missed, which is the point
    flat = tracked.measure(files["carrier"], RATE, CENTER, [LINK], NOW, aos, los, None, 25544)
    assert flat["links"][0]["rows_over_ctl_max"] < lk["rows_over_ctl_max"]


# ------------------------------------------------------------------ outcomes
def booking(st: Store, target: str, norad: int, job_id: str) -> dict[str, Any]:
    row = {"pass_id": f"{norad}@20261216T1500Z", "target": target, "name": BY_KEY[target].name, "norad": norad,
           "aos": (NOW + dt.timedelta(seconds=2)).isoformat(), "los": (NOW + dt.timedelta(seconds=38)).isoformat(),
           "max_elevation_deg": 50.0}
    st.add_booking(row, job_id, "x")
    return st.unharvested("2026-12-17T00:00:00Z")[-1]


def job(raw: pathlib.Path, status_: str = "completed") -> dict[str, Any]:
    return {"status": status_, "status_reason": "rtl_sdr exited 5", "paths": {"raw": str(raw), "directory": "/none"}}


def heard_by(n: int, observations: int = 2) -> Any:
    return lambda t, aos, los: {"observations": observations, "heard": n, "last_heard": "2026-12-16T13:00:00Z" if n else None}


def run(s: Settings, target: str, norad: int, raw: pathlib.Path, evidence: Any, status_: str = "completed",
        doppler_: Any = doppler) -> tuple[dict[str, Any], dict[str, Any]]:
    st = Store(s.path(f"{target}-{status_}.sqlite3"))
    b = booking(st, target, norad, "mJob")
    out = harvest.harvest(s, st, b, job(raw, status_), doppler_, NOW + dt.timedelta(hours=1), evidence)
    return out, st.bookings("2026-12-01")[0]


@pytest.mark.parametrize("target, norad, which, evidence, want", [
    ("iss", 25544, "carrier", heard_by(0), "heard_not_decoded"),
    ("no44", 26931, "noise", heard_by(3), "missed"),
    ("no44", 26931, "noise", heard_by(0), "probably_off"),
    ("no44", 26931, "noise", heard_by(0, observations=0), "probably_off"),
    ("ao7", 7530, "noise", heard_by(0), "mode_unknown"),
    ("ao7", 7530, "noise", heard_by(2), "missed"),
    ("no44", 26931, "noise", lambda t, a, b: None, "no_signal"),
])
def test_outcomes(s: Settings, files: dict[str, pathlib.Path], target: str, norad: int, which: str, evidence: Any,
                  want: str) -> None:
    out, row = run(s, target, norad, files[which], evidence)
    assert out["outcome"] == row["outcome"] == want, row["outcome_why"]
    assert row["outcome_why"] and want in harvest.OUTCOMES
    if want == "missed":
        assert "SatNOGS stations heard it 3" in row["outcome_why"] or "heard it 2" in row["outcome_why"]
    if want == "mode_unknown":
        assert "mode A" in row["outcome_why"]


def test_decoded_and_capture_failed(s: Settings, files: dict[str, pathlib.Path], tmp_path: pathlib.Path) -> None:
    called = []
    out, row = run(s, "no44", 26931, files["noise"], lambda *a: called.append(a), status_="failed")
    assert row["outcome"] == "capture_failed" and "failed" in row["outcome_why"] and not called
    short = tmp_path / f"short_{CENTER}_{RATE}.cu8"
    short.write_bytes(files["noise"].read_bytes()[: RATE * 2 * 5])          # 5 s of a 36 s pass
    out, row = run(s, "sonate2", 59112, short, heard_by(5), status_="completed")
    assert row["outcome"] == "capture_failed" and "5 s" in row["outcome_why"]
    summary = {"aprs_packets": 2, "signal": {"ok": True, "heard": True, "links": []}}
    assert harvest.outcome(BY_KEY["no44"], {}, "completed", summary, None) == ("decoded", "2 aprs packets")


def test_store_adds_the_outcome_columns_to_an_old_archive(tmp_path: pathlib.Path) -> None:
    db = tmp_path / "old.sqlite3"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE bookings (pass_id TEXT PRIMARY KEY, target TEXT NOT NULL, name TEXT NOT NULL,"
                " norad INTEGER NOT NULL, job_id TEXT NOT NULL, aos TEXT NOT NULL, los TEXT NOT NULL,"
                " max_elevation_deg REAL, sunlit REAL, booked_at TEXT NOT NULL, job_status TEXT, harvested_at TEXT,"
                " summary TEXT, error TEXT)")
    con.execute("INSERT INTO bookings(pass_id, target, name, norad, job_id, aos, los, booked_at)"
                " VALUES ('a','iss','ISS',25544,'j','2026-12-11T00:00Z','2026-12-11T00:10Z','x')")
    con.commit()
    con.close()
    st = Store(db)
    row = st.bookings("2026-12-01")[0]
    assert row["pass_id"] == "a" and row["outcome"] is None
    st.set_booking("a", outcome="probably_off", outcome_why="nobody")
    assert Store(db).bookings("2026-12-01")[0]["outcome"] == "probably_off"


def test_page_shows_outcomes_gates_and_windows() -> None:
    page = (ROOT / "src/aobs/web/sats2m.html").read_text()
    for k in harvest.OUTCOMES:
        assert f"{k}:" in page
    assert "data-k=\"windows\"" in page and "events_only" in page and "r.gate" in page and "x.outcome_why" in page


def test_targets_view_carries_gate_windows_and_evidence(s: Settings) -> None:
    from aobs.sats2m.control import targets_view
    from aobs.sats2m.config import write_live

    class W:
        pass
    w = W()
    w.s, w.tstatus = s, {"sonate2": {"ok": True, **ev(1)}}
    write_live(s, {"targets": {"iss": {"windows": [{"start": "2026-12-20T10:00Z", "end": "2026-12-20T11:00Z"}]}}})
    v = {x["key"]: x for x in targets_view(w)}
    assert v["iss"]["gate"] == "events" and v["iss"]["events_only"] and v["iss"]["windows"][0]["start"] == "2026-12-20T10:00:00Z"
    assert v["sonate2"]["status"]["evidence"]["heard"] == 1 and v["ao7"]["mode_unknown"]
    assert dataclasses.is_dataclass(BY_KEY["iss"])
