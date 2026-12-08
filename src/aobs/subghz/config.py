"""Sub-GHz watch settings: [subghz] in ~/.config/starlab/subghz.toml (SUBGHZ_CONFIG), every key optional.

The mode, listen preset and squelch the page sets live in <data_dir>/control.json and win over these starting values."""
from __future__ import annotations

import dataclasses
import json
import os
import pathlib
import tomllib
from typing import Any

from .cc1111 import MODULATIONS, ListenConfig, chanbw_regs, chanspc_regs, deviation_regs, drate_regs, in_band

DEFAULT_CONFIG = "~/.config/starlab/subghz.toml"
MODES = ("both", "monitor", "listen", "off")

# Band-monitor segments [lo MHz, hi MHz, step kHz]: the CC1111's three ranges, split at rflib's VCO midpoints (one VCO
# setting per sweep) and kept ~0.5 MHz off the range edges, where the synthesizer reads a constant level.
SEGMENTS = [[300.5, 318.0, 100], [318.0, 347.5, 150], [391.5, 424.0, 150], [424.0, 463.0, 160],
            [782.5, 848.0, 300], [848.0, 927.5, 320]]

# Listen presets: raw receive (no sync word), bursts found by level above the running floor.
PRESETS: dict[str, dict[str, Any]] = {
    "433-ook": {"label": "433.92 MHz OOK (sensors, remotes, doorbells)", "freq_mhz": 433.92, "modulation": "ook",
                "baud": 4800, "bandwidth_khz": 203},
    "315-ook": {"label": "315.00 MHz OOK (key fobs, TPMS, garage)", "freq_mhz": 315.0, "modulation": "ook",
                "baud": 4800, "bandwidth_khz": 203},
    "345-ook": {"label": "345.00 MHz OOK (Honeywell security sensors)", "freq_mhz": 345.0, "modulation": "ook",
                "baud": 4800, "bandwidth_khz": 203},
    "319-ook": {"label": "319.50 MHz OOK (GE/Interlogix security sensors)", "freq_mhz": 319.5, "modulation": "ook",
                "baud": 4800, "bandwidth_khz": 203},
    "908-zwave": {"label": "908.42 MHz FSK (Z-Wave, US)", "freq_mhz": 908.42, "modulation": "2fsk", "baud": 40000,
                  "bandwidth_khz": 203, "deviation_khz": 20},
    "915-fsk": {"label": "915.00 MHz FSK (ISM: meters, sensors)", "freq_mhz": 915.0, "modulation": "2fsk",
                "baud": 38400, "bandwidth_khz": 270, "deviation_khz": 20},
}
PACKET_SECONDS = 0.05                       # aim for ~50 ms of samples per hand-up (one RSSI read each)


def listen_config(p: dict[str, Any]) -> ListenConfig:
    """A preset or custom setting as a ListenConfig, validated against what the CC1111 can do."""
    try:
        freq = float(p["freq_mhz"]) * 1e6
        mod = str(p.get("modulation", "ook")).lower()
        baud = float(p.get("baud", 4800))
        bw = float(p.get("bandwidth_khz", 203)) * 1e3
        dev = float(p.get("deviation_khz", 20)) * 1e3
    except (KeyError, TypeError, ValueError):
        raise ValueError("freq_mhz, baud, bandwidth_khz and deviation_khz must be numbers") from None
    if not in_band(freq):
        raise ValueError("frequency must be within 300-348, 391-464 or 782-928 MHz")
    if mod not in MODULATIONS:
        raise ValueError(f"modulation must be one of {', '.join(MODULATIONS)}")
    if not 600 <= baud <= 100_000:
        raise ValueError("baud must be 600-100000")
    chanbw_regs(bw), drate_regs(baud)                      # raise ValueError when out of range
    if mod != "ook":
        deviation_regs(dev)
    plen = int(min(240, max(16, baud * PACKET_SECONDS / 8)))
    return ListenConfig(freq_hz=freq, modulation=mod, baud=baud, bandwidth_hz=bw, deviation_hz=dev, packet_len=plen)


def segment_plan(seg: list[float]) -> tuple[float, float, int]:
    """(lo Hz, step Hz, channel count) for one segment; the count stays within the firmware's 255."""
    lo, hi, step_khz = float(seg[0]) * 1e6, float(seg[1]) * 1e6, float(seg[2]) * 1e3
    step = chanspc_regs(step_khz)[2]
    count = int((hi - lo) / step) + 1
    if not 2 <= count <= 255:
        raise ValueError(f"segment {seg}: {count} channels (2-255 allowed); use a larger step")
    if not (in_band(lo) and in_band(lo + step * (count - 1))):
        raise ValueError(f"segment {seg} leaves the CC1111's ranges")
    return lo, step, count


@dataclasses.dataclass
class Settings:
    serial: str = ""                        # the YS1's USB serial ("009a"); empty = the first one found
    mode: str = "both"                      # starting mode: both | monitor | listen | off
    sweep_s: int = 20                       # "both": seconds of band monitor, then listen_s of listening
    listen_s: int = 40
    frames_per_segment: int = 2             # sweep frames per segment per pass (one frame ~0.5 s)
    segments: list[list[float]] = dataclasses.field(default_factory=lambda: [list(s) for s in SEGMENTS])
    preset: str = "433-ook"
    squelch_db: float = 8.0                 # a burst: level this far above the running floor
    data_dir: str = "/data/archive/subghz"
    control_port: int = 8763                # 127.0.0.1 only: /v1/subghz (broker token)
    broker_token_file: str = "~/.config/observatory/broker.env"
    spectrum_days: int = 7
    bursts_days: int = 30
    retry_s: float = 30.0                   # unplugged or busy: try again this often

    def path(self, name: str) -> pathlib.Path:
        return pathlib.Path(self.data_dir).expanduser() / name

    def validate(self) -> "Settings":
        if self.mode not in MODES:
            raise ValueError(f"mode must be one of {', '.join(MODES)}")
        if self.preset not in PRESETS:
            raise ValueError(f"preset must be one of {', '.join(PRESETS)}")
        if not 5 <= int(self.sweep_s) <= 3600 or not 5 <= int(self.listen_s) <= 3600:
            raise ValueError("sweep_s and listen_s must be 5-3600")
        if not 1 <= int(self.frames_per_segment) <= 20:
            raise ValueError("frames_per_segment must be 1-20")
        if not 1 <= len(self.segments) <= 12:
            raise ValueError("segments: 1-12 entries")
        for seg in self.segments:
            if not (isinstance(seg, list) and len(seg) == 3):
                raise ValueError("each segment is [lo MHz, hi MHz, step kHz]")
            segment_plan(seg)
        if not 2 <= float(self.squelch_db) <= 40:
            raise ValueError("squelch_db must be 2-40")
        if not 1024 < int(self.control_port) < 65536:
            raise ValueError("control_port out of range")
        if not 1 <= int(self.spectrum_days) <= 365 or not 1 <= int(self.bursts_days) <= 3650:
            raise ValueError("spectrum_days 1-365, bursts_days 1-3650")
        return self


def load(path: str | None = None) -> Settings:
    p = pathlib.Path(path or os.environ.get("SUBGHZ_CONFIG") or DEFAULT_CONFIG).expanduser()
    data: dict[str, Any] = {}
    if p.exists():
        data = tomllib.loads(p.read_text()).get("subghz", {})
    known = {f.name for f in dataclasses.fields(Settings)}
    unknown = sorted(set(data) - known)
    if unknown:
        raise ValueError(f"{p}: unknown [subghz] key(s): {', '.join(unknown)}")
    return Settings(**data).validate()


# ------------------------------------------------------------------ control.json: what the page has chosen
def read_control(s: Settings) -> dict[str, Any]:
    out: dict[str, Any] = {"mode": s.mode, "preset": s.preset, "custom": None, "squelch_db": float(s.squelch_db)}
    try:
        saved = json.loads(s.path("control.json").read_text())
    except (OSError, ValueError):
        return out
    if saved.get("mode") in MODES:
        out["mode"] = saved["mode"]
    if saved.get("preset") in PRESETS or saved.get("preset") == "custom":
        out["preset"] = saved["preset"]
    if isinstance(saved.get("custom"), dict):
        out["custom"] = saved["custom"]
    if isinstance(saved.get("squelch_db"), (int, float)) and 2 <= saved["squelch_db"] <= 40:
        out["squelch_db"] = float(saved["squelch_db"])
    if out["preset"] == "custom" and not out["custom"]:
        out["preset"] = s.preset
    return out


def write_control(s: Settings, **changes: Any) -> dict[str, Any]:
    cur = read_control(s)
    cur.update(changes)
    p = s.path("control.json")
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(cur, indent=1))
    tmp.replace(p)
    return cur


def active_listen(s: Settings, ctl: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    """(preset key or "custom", its parameters) for the current control state."""
    if ctl["preset"] == "custom" and ctl.get("custom"):
        return "custom", {"label": "Custom", **ctl["custom"]}
    return ctl["preset"], PRESETS[ctl["preset"]]
