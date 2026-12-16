"""2m Sats settings: [sats2m] in ~/.config/starlab/sats2m.toml (SATS2M_CONFIG). Every key is optional.

    [sats2m]
    receiver = "OBS-R05"          # by serial, never a device index
    usb_port = "3-8.4.2"          # the one hub port the watch may power-cycle (Plugable 3-8.4 port 2); never port 4

These are fixed at start. What the page changes (watch on/off, idle APRS, booking, per-target settings) lives in
<data_dir>/control.json: see DEFAULT_LIVE.
"""
from __future__ import annotations

import dataclasses
import datetime as dt
import json
import os
import pathlib
import re
import tomllib
from typing import Any

from ..hardware.usbports import parent_of
from .targets import BY_KEY, OPTIONAL_DOWNLINKS, WINDOW_TARGETS

DEFAULT_CONFIG = "~/.config/starlab/sats2m.toml"
USB_PATH = re.compile(r"\d+-\d+(\.\d+)+")
R820T_STEPS = (0.0, 0.9, 1.4, 2.7, 3.7, 7.7, 8.7, 12.5, 14.4, 15.7, 16.6, 19.7, 20.7, 22.9, 25.4, 28.0, 29.7, 32.8,
               33.8, 36.4, 37.2, 38.6, 40.2, 42.1, 43.4, 43.9, 44.5, 48.0, 49.6)


@dataclasses.dataclass
class Settings:
    receiver: str = "OBS-R05"
    antenna: str = "M2 Eggbeater 135-150 › LaNA (own USB power)"   # shown on the page only
    # gain sweep t2026121114254353eb70 (2026-12-11): no clipping through 43.4 dB; 25.4 dB puts the antenna noise
    # 12.5 dB over the receiver's own floor with ~19 dB of headroom
    gain_db: float = 25.4
    sample_rate_hz: int = 288_000          # every target fits ±130 kHz; ~0.58 MB/s of IQ (kept for 9k6 later)
    aprs_hz: int = 144_390_000             # idle job: Direwolf on the North American APRS frequency
    aprs_audio_rate: int = 24_000
    ppm: int = 0
    data_dir: str = "/data/archive/2m-sats"
    control_port: int = 8766               # 127.0.0.1 only: /v1/sats2m (broker token)
    broker_url: str = "http://127.0.0.1:8751"
    broker_token_file: str = "~/.config/observatory/broker.env"
    starlab_data_root: str = "/data/starlab"           # Starlab's TLE cache (tle/), read only
    lease_owner: str = "2m-sats"
    lease_ttl_s: int = 120
    renew_every_s: float = 5.0
    retry_s: float = 60.0
    release_before_s: float = 120.0        # idle APRS lets R05 go this long before a booking on it
    no_start_within_s: float = 300.0       # ... and won't take it when one starts sooner than this
    bookings_every_s: float = 60.0
    plan_every_s: float = 600.0            # pass planning and booking
    book_ahead_h: float = 12.0             # book passes whose AOS is within this
    pre_aos_s: int = 60                    # recording starts this long before AOS (as Starlab's own pass bookings)
    post_los_s: int = 60
    status_every_h: float = 24.0           # SatNOGS DB / AMSAT status refresh
    satnogs_db_url: str = "https://db.satnogs.org/api"
    # SatNOGS Network observations (GET only): who heard the target lately, and around each of our passes. The API
    # throttles after ~18 pages an hour, so lookups are capped and cached (status.json daily, satnogs-passes.json
    # per target per UTC day).
    satnogs_network_url: str = "https://network.satnogs.org/api"
    satnogs_pages: int = 3                 # pages per lookup (25 observations a page)
    evidence_hours: float = 48.0           # gate: heard by someone within this
    outcome_window_h: float = 3.0          # outcome: heard by someone within this of our pass
    amsat_status_url: str = "https://status.amsat.org/api/v1/reports.php"
    rtl_fm: str = "rtl_fm"
    direwolf: str = "direwolf"
    rtl_eeprom: str = "rtl_eeprom"
    # gr-satellites (AO-73 telemetry): the Debian package (apt install gr-satellites), run as its own process with a
    # private HOME whose config says submit_tlm = no, and GR_SATELLITES_SUBMIT_TLM=0 on top: nothing is uploaded
    gr_satellites: str = "/usr/bin/gr_satellites"
    gr_satellites_python: str = "/usr/bin/python3"
    # USB recovery (R05 drops off USB): power-cycle usb_port only (uhubctl -e), never another port, never port 4
    usb_port: str = "3-8.4.2"
    usb_cycle_after: int = 3               # radio failures in a row before a cycle
    usb_cycles_per_hour: int = 3           # more than this: stop trying, say so on the page
    usb_reenumerate_s: float = 25.0
    hub_switchable: list = dataclasses.field(default_factory=lambda: ["0bda:5411"])
    hub_unswitchable_ports: list = dataclasses.field(default_factory=lambda: ["0bda:5411:4"])
    hub_cycle_delay_s: float = 3.0
    hub_cycle_margin_s: float = 120.0      # never cycle with a booking on the receiver this close
    uhubctl: str = "uhubctl"
    tool_prefix: str = ""                  # tests: mock rtl_* tools by absolute path

    def path(self, name: str) -> pathlib.Path:
        return pathlib.Path(self.data_dir).expanduser() / name

    @property
    def hub(self) -> tuple[str, int]:
        hub, port, root = parent_of(self.usb_port)
        return hub, port

    def validate(self) -> "Settings":
        if not self.receiver or self.receiver.isdigit():
            raise ValueError("receiver must be a serial (OBS-R05), never a device index")
        if float(self.gain_db) not in R820T_STEPS:
            raise ValueError(f"gain_db must be one of the R820T's steps {list(R820T_STEPS)}")
        if not (225_001 <= int(self.sample_rate_hz) <= 300_000 or 900_001 <= int(self.sample_rate_hz) <= 2_560_000):
            raise ValueError("sample_rate_hz must be 225001-300000 or 900001-2560000 (RTL-SDR)")
        if not 144_000_000 <= int(self.aprs_hz) <= 148_000_000:
            raise ValueError("aprs_hz must be in the 2 m band")
        if not 1024 < int(self.control_port) < 65536:
            raise ValueError("control_port out of range")
        if not USB_PATH.fullmatch(self.usb_port):
            raise ValueError("usb_port must be a hub port path like 3-8.4.2 (a port on a hub, not a root port)")
        hub, port = self.hub
        for entry in self.hub_unswitchable_ports:
            key, _, num = str(entry).rpartition(":")
            if num.isdigit() and int(num) == port and key in (hub, *[h.lower() for h in self.hub_switchable]):
                raise ValueError(f"usb_port {self.usb_port} is listed in hub_unswitchable_ports")
        if not 60 <= float(self.release_before_s) <= float(self.no_start_within_s) <= 3600:
            raise ValueError("need 60 <= release_before_s <= no_start_within_s <= 3600")
        if not 1 <= float(self.book_ahead_h) <= 48:
            raise ValueError("book_ahead_h must be 1-48")
        if not 1 <= int(self.satnogs_pages) <= 6:
            raise ValueError("satnogs_pages must be 1-6 (SatNOGS throttles after ~18 pages an hour)")
        for k in ("satnogs_db_url", "amsat_status_url", "satnogs_network_url"):
            if not str(getattr(self, k)).startswith("https://"):
                raise ValueError(f"{k} must be https")
        return self


def load(path: str | None = None) -> Settings:
    p = pathlib.Path(path or os.environ.get("SATS2M_CONFIG") or DEFAULT_CONFIG).expanduser()
    data: dict[str, Any] = tomllib.loads(p.read_text()).get("sats2m", {}) if p.exists() else {}
    known = {f.name for f in dataclasses.fields(Settings)}
    unknown = sorted(set(data) - known)
    if unknown:
        raise ValueError(f"{p}: unknown [sats2m] key(s): {', '.join(unknown)}")
    return Settings(**data).validate()


# ---- live settings (the page; <data_dir>/control.json)

DEFAULT_LIVE: dict[str, Any] = {
    "enabled": True,          # off: the watch lets R05 go, books nothing new (what it booked stays booked)
    "idle_aprs": True,        # Direwolf on 144.390 between passes
    "booking": True,          # book passes (off: plan and show them only)
    "targets": {},            # key -> {enabled, min_max_elevation_deg, extra_downlinks, windows, events_only}
}
TARGET_KEYS = {"enabled", "min_max_elevation_deg", "extra_downlinks", "windows", "events_only"}
MAX_WINDOWS = 50
MAX_WINDOW_DAYS = 14


def _utc(v: Any, what: str) -> dt.datetime:
    try:
        t = dt.datetime.fromisoformat(str(v).strip().replace("Z", "+00:00"))
    except ValueError:
        raise ValueError(f"{what}: {v!r} is not a date and time (2026-12-20T10:00Z)") from None
    if t.tzinfo is None:
        raise ValueError(f"{what}: {v!r} needs a time zone (Z for UTC)")
    return t.astimezone(dt.timezone.utc)


def check_windows(key: str, raw: Any) -> list[dict[str, str]]:
    """Announced windows (ARISS contact, SSTV event, an activation): [{start, end, note}], UTC, at most 14 days each."""
    if not isinstance(raw, list) or len(raw) > MAX_WINDOWS:
        raise ValueError(f"target {key}: windows must be a list of at most {MAX_WINDOWS}")
    out = []
    for w in raw:
        if not isinstance(w, dict) or set(w) - {"start", "end", "note"}:
            raise ValueError(f"target {key}: each window is {{start, end, note}}")
        a, b = _utc(w.get("start"), f"target {key} window start"), _utc(w.get("end"), f"target {key} window end")
        if not a < b <= a + dt.timedelta(days=MAX_WINDOW_DAYS):
            raise ValueError(f"target {key}: a window must end after it starts, within {MAX_WINDOW_DAYS} days")
        out.append({"start": a.isoformat().replace("+00:00", "Z"), "end": b.isoformat().replace("+00:00", "Z"),
                    "note": str(w.get("note") or "")[:120]})
    return sorted(out, key=lambda w: w["start"])


def check_live(doc: dict[str, Any]) -> dict[str, Any]:
    unknown = sorted(set(doc) - set(DEFAULT_LIVE))
    if unknown:
        raise ValueError(f"unknown setting(s): {', '.join(unknown)}")
    out = {**DEFAULT_LIVE, **doc}
    for k in ("enabled", "idle_aprs", "booking"):
        if not isinstance(out[k], bool):
            raise ValueError(f"{k} must be true or false")
    if not isinstance(out["targets"], dict):
        raise ValueError("targets must be an object")
    clean: dict[str, Any] = {}
    for key, t in out["targets"].items():
        if key not in BY_KEY:
            raise ValueError(f"unknown target {key!r} (known: {', '.join(BY_KEY)})")
        if not isinstance(t, dict) or set(t) - TARGET_KEYS:
            raise ValueError(f"target {key}: only {', '.join(sorted(TARGET_KEYS))}")
        c: dict[str, Any] = {}
        if "enabled" in t:
            if not isinstance(t["enabled"], bool):
                raise ValueError(f"target {key}: enabled must be true or false")
            c["enabled"] = t["enabled"]
        if "min_max_elevation_deg" in t:
            v = float(t["min_max_elevation_deg"])
            if not 0 <= v <= 90:
                raise ValueError(f"target {key}: min_max_elevation_deg must be 0-90")
            c["min_max_elevation_deg"] = v
        if "extra_downlinks" in t:
            extra = list(t["extra_downlinks"] or [])
            bad = [d for d in extra if d not in OPTIONAL_DOWNLINKS.get(key, ())]
            if bad:
                raise ValueError(f"target {key}: extra_downlinks may only be {list(OPTIONAL_DOWNLINKS.get(key, ()))}")
            c["extra_downlinks"] = extra
        if "windows" in t:
            if key not in WINDOW_TARGETS:
                raise ValueError(f"target {key}: windows only for {', '.join(WINDOW_TARGETS)}")
            c["windows"] = check_windows(key, t["windows"])
        if "events_only" in t:
            if BY_KEY[key].gate != "events" or not isinstance(t["events_only"], bool):
                raise ValueError(f"target {key}: events_only is true/false, for the ISS only")
            c["events_only"] = t["events_only"]
        clean[key] = c
    out["targets"] = clean
    return out


def read_live(s: Settings) -> dict[str, Any]:
    try:
        return check_live(json.loads(s.path("control.json").read_text()))
    except FileNotFoundError:
        return json.loads(json.dumps(DEFAULT_LIVE))
    except (OSError, ValueError) as exc:
        raise ValueError(f"control.json: {exc}") from exc


def write_live(s: Settings, doc: dict[str, Any]) -> dict[str, Any]:
    doc = check_live(doc)
    p = s.path("control.json")
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(doc, indent=2))
    tmp.replace(p)
    return doc
