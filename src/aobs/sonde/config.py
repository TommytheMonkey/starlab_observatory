"""Sonde Watch settings: [sonde] in ~/.config/starlab/sonde.toml (SONDE_CONFIG), every key optional except lat/lon.

    [sonde]
    receiver = "OBS-R07"          # by serial; auto_rx's rtl_fm / rtl_power get -d <serial>, never an index
    lat = 0.0                     # the observatory's position: written by deploy/sonde/setup-sonde.sh, never committed
    lon = 0.0
    alt_m = 0.0
    bias_tee = true               # R07's chain: eggbeater › FM bandstop › LaNA WB, powered by the V4's bias tee

These are fixed at start. What the page changes while it runs (the scan windows, "always when idle", the SondeHub
upload and its callsign) lives in <data_dir>/control.json: see Live.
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

DEFAULT_CONFIG = "~/.config/starlab/sonde.toml"
WINDOW = re.compile(r"([01]\d|2[0-3]):([0-5]\d)-([01]\d|2[0-3]):([0-5]\d)")
CALLSIGN = re.compile(r"[A-Za-z0-9][A-Za-z0-9_/.-]{2,31}")


@dataclasses.dataclass
class Settings:
    receiver: str = "OBS-R07"
    antenna: str = "M2 Eggbeater 400-470 › FM bandstop › LaNA WB"   # shown on the page; with SondeHub upload on,
    # auto_rx sends it too, as uploader_antenna (ASCII: › becomes -)
    lat: float | None = None
    lon: float | None = None
    alt_m: float = 0.0
    bias_tee: bool = True                   # on while the watch holds the receiver, off when it lets go
    gain: float = -1.0                      # auto_rx [sdr_1] gain: -1 = the tuner's AGC, else dB
    ppm: int = 0
    min_freq_mhz: float = 400.05
    max_freq_mhz: float = 406.0
    autorx_dir: str = "/opt/starlab/sonde/auto_rx"      # radiosonde_auto_rx's auto_rx/ (setup-sonde.sh)
    autorx_python: str = "/opt/starlab/sonde/venv/bin/python"
    rtl_power: str = "/usr/local/bin/rtl_power"        # the RTL-SDR Blog build (V4 support, -T)
    run_dir: str = "/run/starlab-sonde"     # station.cfg (it holds the position: tmpfs, mode 600)
    data_dir: str = "/data/archive/sonde-watch"
    control_port: int = 8764                # 127.0.0.1 only: /v1/sonde (broker token)
    autorx_web_port: int = 5010             # auto_rx's own page, bound to 127.0.0.1
    summary_port: int = 55690               # auto_rx's payload summaries (UDP, to 127.0.0.1 only)
    broker_url: str = "http://127.0.0.1:8751"
    broker_token_file: str = "~/.config/observatory/broker.env"
    lease_owner: str = "sonde"
    lease_ttl_s: int = 120
    renew_every_s: float = 5.0
    retry_s: float = 60.0
    release_before_s: float = 180.0         # let R07 go this long before any booking on it starts (the ISS passes)
    no_start_within_s: float = 600.0        # don't take R07 when a booking starts sooner than this
    bookings_every_s: float = 60.0          # how often the schedule is asked while running
    predict_every_s: float = 60.0           # Tawhiri predictions for a sonde in flight
    predictor_url: str = "https://api.v2.sondehub.org/tawhiri"
    sondehub_url: str = "https://api.v2.sondehub.org"
    iq_check_s: float = 10.0                # the 400-406 MHz sweep each time the watch takes R07

    def path(self, name: str) -> pathlib.Path:
        return pathlib.Path(self.data_dir).expanduser() / name

    def validate(self) -> "Settings":
        if self.lat is None or self.lon is None or not (-90 <= float(self.lat) <= 90 and -180 <= float(self.lon) <= 180):
            raise ValueError("lat and lon (the observatory's position) are required: deploy/sonde/setup-sonde.sh writes them")
        if not self.receiver or self.receiver.isdigit():
            raise ValueError("receiver must be a serial (OBS-R07), never a device index")
        if not isinstance(self.bias_tee, bool):
            raise ValueError("bias_tee must be true or false")
        if not (self.gain == -1 or 0 <= float(self.gain) <= 50):
            raise ValueError("gain must be -1 (AGC) or 0-50 dB")
        if not 400.0 <= float(self.min_freq_mhz) < float(self.max_freq_mhz) <= 406.1:
            raise ValueError("the scan range must lie within 400.0-406.1 MHz")
        for k in ("control_port", "autorx_web_port", "summary_port"):
            if not 1024 < int(getattr(self, k)) < 65536:
                raise ValueError(f"{k} out of range")
        if not 60 <= float(self.release_before_s) <= 900:
            raise ValueError("release_before_s must be 60-900")
        if not float(self.release_before_s) <= float(self.no_start_within_s) <= 3600:
            raise ValueError("no_start_within_s must be at least release_before_s and at most 3600")
        for k in ("predictor_url", "sondehub_url"):
            if not str(getattr(self, k)).startswith("https://"):
                raise ValueError(f"{k} must be https")
        return self


def load(path: str | None = None) -> Settings:
    p = pathlib.Path(path or os.environ.get("SONDE_CONFIG") or DEFAULT_CONFIG).expanduser()
    data: dict[str, Any] = tomllib.loads(p.read_text()).get("sonde", {}) if p.exists() else {}
    known = {f.name for f in dataclasses.fields(Settings)}
    unknown = sorted(set(data) - known)
    if unknown:
        raise ValueError(f"{p}: unknown [sonde] key(s): {', '.join(unknown)}")
    return Settings(**data).validate()


# ---- live settings (the page's Settings tab; <data_dir>/control.json)

DEFAULT_LIVE: dict[str, Any] = {
    "enabled": True,                         # off: the watch never takes R07
    "windows": ["10:45-13:30", "22:45-01:30"],   # UTC; a window may run past midnight
    "always_when_idle": False,               # also scan outside the windows whenever R07 is free
    "upload": False,                         # SondeHub upload (auto_rx does it); needs a callsign
    "callsign": "",                          # SondeHub uploader callsign: Tommy's to set, never made up
    "share_position": False,                 # upload the station's position to SondeHub's map too
    "manual_until": None,                    # "Scan now" on the page: scan regardless of the windows until then (ISO)
    "paused_until": None,                    # "Stop" on the page: no scanning until then (ISO)
}


def parse_window(w: str) -> tuple[int, int]:
    """'22:45-01:30' -> (start, end) in minutes after midnight UTC; end < start means it runs past midnight."""
    m = WINDOW.fullmatch(str(w).strip())
    if not m:
        raise ValueError(f"window {w!r} must be HH:MM-HH:MM (UTC)")
    a, b = int(m[1]) * 60 + int(m[2]), int(m[3]) * 60 + int(m[4])
    if a == b:
        raise ValueError(f"window {w!r} is empty")
    return a, b


def _ts(v: Any) -> str | None:
    if v in (None, ""):
        return None
    t = dt.datetime.fromisoformat(str(v).replace("Z", "+00:00"))
    if t.tzinfo is None:
        raise ValueError("times must carry a zone (…Z)")
    return t.astimezone(dt.timezone.utc).isoformat().replace("+00:00", "Z")


def check_live(doc: dict[str, Any]) -> dict[str, Any]:
    """A control.json (or a change to it from the page) -> the validated whole; ValueError says what's wrong."""
    unknown = sorted(set(doc) - set(DEFAULT_LIVE))
    if unknown:
        raise ValueError(f"unknown setting(s): {', '.join(unknown)}")
    out = {**DEFAULT_LIVE, **doc}
    for k in ("enabled", "always_when_idle", "upload", "share_position"):
        if not isinstance(out[k], bool):
            raise ValueError(f"{k} must be true or false")
    if not isinstance(out["windows"], list) or len(out["windows"]) > 8:
        raise ValueError("windows must be a list of up to 8 HH:MM-HH:MM")
    out["windows"] = [str(w).strip() for w in out["windows"]]
    for w in out["windows"]:
        parse_window(w)
    cs = str(out["callsign"] or "").strip()
    if cs and not CALLSIGN.fullmatch(cs):
        raise ValueError("callsign: 3-32 letters, digits, _ / . -")
    out["callsign"] = cs
    if out["upload"] and not cs:
        raise ValueError("set the uploader callsign before turning SondeHub upload on")
    if out["share_position"] and not out["upload"]:
        out["share_position"] = False
    out["manual_until"], out["paused_until"] = _ts(out["manual_until"]), _ts(out["paused_until"])
    return out


def read_live(s: Settings) -> dict[str, Any]:
    try:
        return check_live(json.loads(s.path("control.json").read_text()))
    except FileNotFoundError:
        return dict(DEFAULT_LIVE)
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
