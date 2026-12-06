"""ADS-B watch settings: [adsb] in ~/.config/starlab/adsb.toml (ADSB_CONFIG), every key optional except lat/lon.

    [adsb]
    receiver = "OBS-R01"          # by serial; readsb never opens a device by index
    gain = "49.6"                 # dB (an R820T step), or "auto" (readsb's adaptive gain)
    lat = 0.0                     # the observatory's position: written by deploy/adsb/setup-adsb.sh, never committed
    lon = 0.0

readsb runs with no --net, so it opens no network port at all; --net-bind-address 127.0.0.1 is passed anyway, so a
later --net can only ever listen on loopback. It never gets --net-connector: nothing is fed to anyone.
"""
from __future__ import annotations

import dataclasses
import os
import pathlib
import tomllib
from typing import Any

DEFAULT_CONFIG = "~/.config/starlab/adsb.toml"
# readsb's rtl-sdr gain steps (R820T); "auto" is readsb's own adaptive gain, which moves while it runs
GAINS = ["0.0", "0.9", "1.4", "2.7", "3.7", "7.7", "8.7", "12.5", "14.4", "15.7", "16.6", "19.7", "20.7", "22.9",
         "25.4", "28.0", "29.7", "32.8", "33.8", "36.4", "37.2", "38.6", "40.2", "42.1", "43.4", "43.9", "44.5",
         "48.0", "49.6"]
FORBIDDEN_ARGS = ("--net-connector", "--net-ingest", "--forward-mlat", "--uuid-file")


def parse_gain(v: Any) -> str:
    if isinstance(v, str) and v.strip().lower() == "auto":
        return "auto"
    try:
        g = f"{float(v):.1f}"
    except (TypeError, ValueError):
        raise ValueError(f"gain must be \"auto\" or one of {', '.join(GAINS)} dB") from None
    if isinstance(v, bool) or g not in GAINS:
        raise ValueError(f"gain must be \"auto\" or one of {', '.join(GAINS)} dB")
    return g


@dataclasses.dataclass
class Settings:
    receiver: str = "OBS-R01"
    gain: str = "49.6"
    lat: float | None = None
    lon: float | None = None
    max_range_nm: float = 300.0             # readsb --max-range: positions further away are discarded
    readsb: str = "/usr/bin/readsb"
    json_dir: str = "/run/starlab-adsb"     # readsb --write-json (tmpfs, the unit's RuntimeDirectory)
    data_dir: str = "/data/archive/adsb"    # status.json and the 24 h statistics history
    control_port: int = 8762                # 127.0.0.1 only: /v1/adsb (broker token)
    broker_url: str = "http://127.0.0.1:8751"
    broker_token_file: str = "~/.config/observatory/broker.env"
    lease_owner: str = "adsb"
    lease_ttl_s: int = 120
    renew_every_s: float = 5.0
    retry_lease_s: float = 60.0
    sample_every_s: float = 10.0            # how often aircraft.json is read for the statistics
    stall_s: float = 120.0                  # readsb running but its message count not moving this long -> restart it

    def path(self, name: str) -> pathlib.Path:
        return pathlib.Path(self.data_dir).expanduser() / name

    def validate(self) -> "Settings":
        self.gain = parse_gain(self.gain)
        if self.lat is None or self.lon is None or not (-90 <= float(self.lat) <= 90 and -180 <= float(self.lon) <= 180):
            raise ValueError("lat and lon (the observatory's position) are required: deploy/adsb/setup-adsb.sh writes them")
        if not self.receiver or self.receiver.isdigit():
            raise ValueError("receiver must be a serial (OBS-R01), never a device index")
        if not 1024 < int(self.control_port) < 65536:
            raise ValueError("control_port out of range")
        if not 0 < float(self.max_range_nm) <= 450:
            raise ValueError("max_range_nm must be 1-450")
        return self


def load(path: str | None = None) -> Settings:
    p = pathlib.Path(path or os.environ.get("ADSB_CONFIG") or DEFAULT_CONFIG).expanduser()
    data: dict[str, Any] = tomllib.loads(p.read_text()).get("adsb", {}) if p.exists() else {}
    known = {f.name for f in dataclasses.fields(Settings)}
    unknown = sorted(set(data) - known)
    if unknown:
        raise ValueError(f"{p}: unknown [adsb] key(s): {', '.join(unknown)}")
    return Settings(**data).validate()
