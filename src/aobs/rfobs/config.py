"""RF observatory settings: [rfobs] in ~/.config/starlab/rfobs.toml (RFOBS_CONFIG), every key optional.

    [rfobs]
    control_port = 8760
    packets_days_other = 2          # raw packets of devices that aren't yours: the live view and inspector only
    packets_days_owned = 365        # raw packets and telemetry of devices marked owned / authorized
    ephemeral_hours = 24            # third-party vehicles (TPMS, key fobs): forgotten this long after last heard

    [[rfobs.feeds]]                 # one per receiver feed (aobs.rflog's 127.0.0.1:5051 by default)
    target = "tcp:127.0.0.1:5051"
    status_file = "/data/archive/rf-log/status.json"
    receiver_model = "RTL-SDR Blog V3"

    [[rfobs.bands]]                 # the monitoring bands (packet activity is grouped by these)
    name = "433 MHz"
    lo = 433.05
    hi = 434.79
"""
from __future__ import annotations

import dataclasses
import os
import pathlib
import tomllib
from typing import Any

DEFAULT_CONFIG = "~/.config/starlab/rfobs.toml"
# US/EU short-range device bands. Edges are the allocations (wide enough for the drift of cheap transmitters), not
# what any one receiver can hear: a band with no receiver tuned to it just stays empty.
DEFAULT_BANDS: list[dict[str, Any]] = [
    {"name": "315 MHz", "lo": 310.0, "hi": 320.0},
    {"name": "345 MHz", "lo": 340.0, "hi": 350.0},
    {"name": "390 MHz", "lo": 385.0, "hi": 395.0},
    {"name": "433 MHz", "lo": 433.05, "hi": 434.79},
    {"name": "868 MHz", "lo": 863.0, "hi": 870.0},
    {"name": "915 MHz", "lo": 902.0, "hi": 928.0},
]
DEFAULT_FEEDS: list[dict[str, Any]] = [
    {"target": "tcp:127.0.0.1:5051", "status_file": "/data/archive/rf-log/status.json",
     "receiver_model": "RTL-SDR Blog V3"},
]


@dataclasses.dataclass
class Settings:
    data_dir: str = "/data/archive/rf-log"
    db_name: str = "observatory.sqlite3"
    control_port: int = 8760                 # 127.0.0.1 only; the broker token
    broker_token_file: str = "~/.config/observatory/broker.env"
    feeds: list[dict[str, Any]] = dataclasses.field(default_factory=lambda: [dict(f) for f in DEFAULT_FEEDS])
    bands: list[dict[str, Any]] = dataclasses.field(default_factory=lambda: [dict(b) for b in DEFAULT_BANDS])
    packets_days_other: float = 2.0
    packets_days_owned: float = 365.0
    telemetry_days: float = 365.0
    hourly_days: float = 400.0
    discoveries_days: float = 180.0
    ephemeral_hours: float = 24.0
    ephemeral_categories: list[str] = dataclasses.field(default_factory=lambda: ["automotive"])
    forget_days_other: float = 90.0          # third-party devices not heard for this long are removed
    repeat_window_s: float = 2.0             # decodes of one device this close together are one transmission
    feed_down_alert_s: float = 600.0         # a feed down this long -> one "receiver" discovery
    quiet_alert_h: float = 6.0               # a connected feed with no decode for this long -> one discovery
    max_db_mb: float = 2048.0                # packets of third-party devices are pruned harder above this

    def path(self, name: str) -> pathlib.Path:
        return pathlib.Path(self.data_dir).expanduser() / name

    @property
    def db_path(self) -> pathlib.Path:
        return self.path(self.db_name)

    def validate(self) -> "Settings":
        if not 1024 < int(self.control_port) < 65536:
            raise ValueError("control_port out of range")
        if not self.feeds:
            raise ValueError("feeds: at least one")
        for f in self.feeds:
            t = str(f.get("target", ""))
            host, _, port = t[4:].rpartition(":") if t.startswith("tcp:") else ("", "", "")
            if host not in ("127.0.0.1", "localhost", "::1") or not port.isdigit():
                raise ValueError(f"feed {t!r}: must be tcp:127.0.0.1:PORT (loopback only)")
        names = set()
        for b in self.bands:
            if not {"name", "lo", "hi"} <= set(b) or not float(b["lo"]) < float(b["hi"]):
                raise ValueError(f"band {b!r}: needs name, lo < hi (MHz)")
            if b["name"] in names:
                raise ValueError(f"band {b['name']!r} twice")
            names.add(b["name"])
            b["lo"], b["hi"] = float(b["lo"]), float(b["hi"])
        for k in ("packets_days_other", "packets_days_owned", "telemetry_days", "hourly_days", "discoveries_days",
                  "ephemeral_hours", "forget_days_other"):
            if float(getattr(self, k)) <= 0:
                raise ValueError(f"{k} must be above 0")
        return self


def load(path: str | None = None) -> Settings:
    p = pathlib.Path(path or os.environ.get("RFOBS_CONFIG") or DEFAULT_CONFIG).expanduser()
    data: dict[str, Any] = {}
    if p.exists():
        data = tomllib.loads(p.read_text()).get("rfobs", {})
    known = {f.name for f in dataclasses.fields(Settings)}
    unknown = sorted(set(data) - known)
    if unknown:
        raise ValueError(f"{p}: unknown [rfobs] key(s): {', '.join(unknown)}")
    return Settings(**data).validate()
