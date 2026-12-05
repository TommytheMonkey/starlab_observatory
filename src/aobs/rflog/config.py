"""RF log watch settings: [rflog] in ~/.config/starlab/rflog.toml (RFLOG_CONFIG), every key optional."""
from __future__ import annotations

import dataclasses
import os
import pathlib
import tomllib
from typing import Any

DEFAULT_CONFIG = "~/.config/starlab/rflog.toml"
# US: TPMS and many fobs on 315, sensors/weather/doorbells on 433.92, US meters and some sensors near 915.
# 433.92 is listed twice so it gets half the time (it carries most of what rtl_433 decodes); see docs/rflog.md.
US_PLAN = ["433.92M", "315M", "433.92M", "915M"]


@dataclasses.dataclass
class Settings:
    receiver: str = "OBS-R09"
    antenna_port: int = 2                   # ANTSW-01: 1 = M2 Eggbeater (135-150 MHz), 2 = discone (via LaNA)
    frequencies: list[str] = dataclasses.field(default_factory=lambda: list(US_PLAN))
    hop_s: int = 15                         # rtl_433 -H: seconds on each frequency before retuning
    sample_rate: str = "1000k"
    noise_interval_s: int = 5               # rtl_433 -M noise:N, BlueWatch's band monitor reads these lines
    data_dir: str = "/data/archive/rf-log"
    feed_port: int = 5051                   # 127.0.0.1 only: BlueWatch's BLUEWATCH_RTL433_FEED
    control_port: int = 8757                # 127.0.0.1 only: /v1/rflog (broker token)
    broker_url: str = "http://127.0.0.1:8751"
    broker_token_file: str = "~/.config/observatory/broker.env"
    lease_owner: str = "rf-log"
    lease_ttl_s: int = 120
    renew_every_s: float = 5.0
    retry_lease_s: float = 60.0
    piratewatch_url: str = "http://127.0.0.1:8752"
    piratewatch_receiver: str = "OBS-R09"   # the handover only applies while the pirate watch uses this receiver
    rtl_433: str = "rtl_433"

    def path(self, name: str) -> pathlib.Path:
        return pathlib.Path(self.data_dir).expanduser() / name

    def validate(self) -> "Settings":
        if self.antenna_port not in (1, 2):
            raise ValueError("antenna_port must be 1 (M2 Eggbeater) or 2 (discone)")
        if not 1 <= len(self.frequencies) <= 16:
            raise ValueError("frequencies: 1-16 entries")
        for f in self.frequencies:
            if not isinstance(f, str) or not f[:-1].replace(".", "", 1).isdigit() or f[-1] not in "MkG":
                raise ValueError(f"frequency {f!r}: write it like 433.92M")
        if not 5 <= int(self.hop_s) <= 600:
            raise ValueError("hop_s must be 5-600")
        for p in (self.feed_port, self.control_port):
            if not 1024 < int(p) < 65536:
                raise ValueError(f"port {p} out of range")
        return self


def load(path: str | None = None) -> Settings:
    p = pathlib.Path(path or os.environ.get("RFLOG_CONFIG") or DEFAULT_CONFIG).expanduser()
    data: dict[str, Any] = {}
    if p.exists():
        data = tomllib.loads(p.read_text()).get("rflog", {})
    known = {f.name for f in dataclasses.fields(Settings)}
    unknown = sorted(set(data) - known)
    if unknown:
        raise ValueError(f"{p}: unknown [rflog] key(s): {', '.join(unknown)}")
    return Settings(**data).validate()
