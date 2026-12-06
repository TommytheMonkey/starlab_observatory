"""The RF observatory's database (SQLite, <data_dir>/observatory.sqlite3, WAL; schema version in PRAGMA user_version).

  devices      one row per identity (normalize.identity): counts, RSSI min/avg/max, frequency range, interval,
               latest telemetry, and what the user says about it (name, notes, ownership, monitoring)
  packets      every decode, the cleaned JSON included. Kept packets_days_owned for devices marked owned or
               authorized, packets_days_other for the rest (the live view and the inspector)
  telemetry    numeric fields over time, only for owned / authorized devices (the charts)
  hourly       anonymous aggregates per UTC hour, receiver, band, protocol, modulation and 100 kHz bin: what the
               long-range analytics read. No device identities in it.
  hour_devices distinct devices per hour and band (counts only); hour_seen holds the identities for the current
               and previous hour only, to count them
  rssi_hist    received-level histogram per hour and receiver (2 dB buckets)
  noise        rtl_433's own noise-floor estimates (5 min, per receiver and tuned frequency): the only *measured*
               RF levels here; everything else is derived from decoded packets
  protocols    per model: first/last heard, packets, devices
  seen         first time a band / frequency (1 MHz) / modulation / protocol was heard (discovery state)
  discoveries  the discovery timeline (see discovery.py)
  receivers    per feed: hardware, tuning, health

Privacy (docs/rf-observatory.md): readings that say when a home is in use (meter consumption) are removed from
packets of meters that aren't marked owned/authorized; third-party vehicles (TPMS, key fobs) are forgotten
ephemeral_hours after they were last heard; per-device history beyond the short packet window exists only for
devices the user marked as theirs or authorized.
"""

from __future__ import annotations

import datetime as dt
import json
import pathlib
import sqlite3
import statistics
import threading
from typing import Any, Iterable

from . import climate, normalize, registry
from .config import Settings

UTC = dt.timezone.utc
SCHEMA_VERSION = 2
SCHEMA = """
CREATE TABLE IF NOT EXISTS devices (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  key TEXT NOT NULL UNIQUE,
  model TEXT NOT NULL,
  native_id TEXT, channel TEXT, confidence TEXT NOT NULL,
  category TEXT NOT NULL, protocol TEXT, manufacturer TEXT,
  first_seen TEXT NOT NULL, last_seen TEXT NOT NULL, last_packet_at TEXT,
  packets INTEGER NOT NULL DEFAULT 0, transmissions INTEGER NOT NULL DEFAULT 0,
  rssi_sum REAL NOT NULL DEFAULT 0, rssi_n INTEGER NOT NULL DEFAULT 0, rssi_min REAL, rssi_max REAL, rssi_last REAL,
  snr_last REAL,
  freq_mhz REAL, freq_min REAL, freq_max REAL, modulation TEXT, modulations TEXT, band TEXT,
  receiver TEXT, antenna TEXT,
  interval_s REAL, gaps TEXT, last_tx_at TEXT,
  last_telemetry TEXT, last_raw TEXT, battery_low INTEGER NOT NULL DEFAULT 0, collisions INTEGER NOT NULL DEFAULT 0,
  name TEXT, notes TEXT, ownership TEXT NOT NULL DEFAULT '', category_override TEXT,
  monitor INTEGER NOT NULL DEFAULT 0, max_silence_s REAL
);
CREATE INDEX IF NOT EXISTS devices_last ON devices(last_seen);
CREATE INDEX IF NOT EXISTS devices_model ON devices(model);
CREATE TABLE IF NOT EXISTS packets (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  at TEXT NOT NULL, device_id INTEGER, model TEXT NOT NULL, category TEXT, receiver TEXT, band TEXT,
  freq_mhz REAL, modulation TEXT, rssi REAL, snr REAL, noise REAL, repeat INTEGER NOT NULL DEFAULT 0,
  owned INTEGER NOT NULL DEFAULT 0, raw TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS packets_at ON packets(at);
CREATE INDEX IF NOT EXISTS packets_device ON packets(device_id, id);
CREATE INDEX IF NOT EXISTS packets_model ON packets(model, id);
CREATE TABLE IF NOT EXISTS telemetry (
  device_id INTEGER NOT NULL, at TEXT NOT NULL, field TEXT NOT NULL, value REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS telemetry_dev ON telemetry(device_id, field, at);
CREATE TABLE IF NOT EXISTS hourly (
  hour TEXT NOT NULL, receiver TEXT NOT NULL, band TEXT NOT NULL, model TEXT NOT NULL, modulation TEXT NOT NULL,
  category TEXT NOT NULL, freq_bin INTEGER NOT NULL,
  packets INTEGER NOT NULL DEFAULT 0, transmissions INTEGER NOT NULL DEFAULT 0,
  rssi_sum REAL NOT NULL DEFAULT 0, rssi_n INTEGER NOT NULL DEFAULT 0, rssi_max REAL,
  PRIMARY KEY (hour, receiver, band, model, modulation, category, freq_bin)
);
CREATE INDEX IF NOT EXISTS hourly_hour ON hourly(hour);
CREATE TABLE IF NOT EXISTS hour_devices (
  hour TEXT NOT NULL, band TEXT NOT NULL, devices INTEGER NOT NULL DEFAULT 0, new_devices INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (hour, band)
);
CREATE TABLE IF NOT EXISTS hour_seen (hour TEXT NOT NULL, band TEXT NOT NULL, device_id INTEGER NOT NULL,
  PRIMARY KEY (hour, band, device_id));
CREATE TABLE IF NOT EXISTS rssi_hist (hour TEXT NOT NULL, receiver TEXT NOT NULL, bucket INTEGER NOT NULL,
  n INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (hour, receiver, bucket));
CREATE TABLE IF NOT EXISTS noise (t TEXT NOT NULL, receiver TEXT NOT NULL, freq_mhz REAL NOT NULL,
  level_sum REAL NOT NULL DEFAULT 0, n INTEGER NOT NULL DEFAULT 0, level_min REAL, level_max REAL,
  PRIMARY KEY (t, receiver, freq_mhz));
CREATE TABLE IF NOT EXISTS protocols (model TEXT PRIMARY KEY, first_seen TEXT NOT NULL, last_seen TEXT NOT NULL,
  packets INTEGER NOT NULL DEFAULT 0, transmissions INTEGER NOT NULL DEFAULT 0, category TEXT);
CREATE TABLE IF NOT EXISTS seen (kind TEXT NOT NULL, value TEXT NOT NULL, first_seen TEXT NOT NULL,
  PRIMARY KEY (kind, value));
CREATE TABLE IF NOT EXISTS discoveries (
  id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT NOT NULL, kind TEXT NOT NULL, severity TEXT NOT NULL,
  category TEXT NOT NULL, title TEXT NOT NULL, detail TEXT, subject TEXT, device_id INTEGER,
  dedupe TEXT NOT NULL UNIQUE, state TEXT NOT NULL DEFAULT 'new', state_at TEXT, resolved_at TEXT
);
CREATE INDEX IF NOT EXISTS discoveries_at ON discoveries(at);
CREATE TABLE IF NOT EXISTS receivers (
  name TEXT PRIMARY KEY, target TEXT, model TEXT, hostname TEXT, antenna TEXT, sample_rate TEXT, gain TEXT,
  plan TEXT, hop_s REAL, decoder TEXT, connected INTEGER NOT NULL DEFAULT 0, connected_at TEXT, disconnected_at TEXT,
  last_decode TEXT, last_line_at TEXT, packets INTEGER NOT NULL DEFAULT 0, errors INTEGER NOT NULL DEFAULT 0,
  last_error TEXT, tuned_mhz REAL, noise_db REAL, watch_state TEXT, watch_detail TEXT, lease_held INTEGER
);
CREATE TABLE IF NOT EXISTS day_seen (day TEXT NOT NULL, band TEXT NOT NULL, category TEXT NOT NULL, model TEXT NOT NULL,
  device_id INTEGER NOT NULL, owned INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (day, band, category, model, device_id));
""" + climate.SCHEMA
# Columns added after version 1 (ALTER TABLE ADD COLUMN: existing rows keep NULL).
MIGRATE_COLUMNS: dict[str, list[tuple[str, str]]] = {
    "receivers": [("status_at", "TEXT"), ("rtl433_pid", "INTEGER"), ("rtl433_cpu_pct", "REAL"),
                  ("last_level_at", "TEXT"), ("last_tuned_at", "TEXT"), ("usb_errors", "INTEGER NOT NULL DEFAULT 0"),
                  ("last_usb_error", "TEXT"), ("last_usb_error_at", "TEXT"), ("lease_expires", "TEXT"),
                  ("lines", "INTEGER NOT NULL DEFAULT 0")],
    "noise": [("gain", "TEXT")],
}
OWNERSHIP = ("", "owned", "authorized")
# Meter readings that say when a home is in use: kept only for meters marked owned/authorized.
REDACT_UTILITY = frozenset({"consumption", "consumption_data", "LastConsumptionCount", "DifferentialConsumptionIntervals",
                            "ConsumptionIntervalCount", "power_W", "energy_kWh", "current_A", "volume_gal",
                            "volume_m3", "TransmitTimeOffset", "PowerOutageFlags", "LastGeneration",
                            "DifferentialGenerationIntervals", "consumption_kWh", "reading"})
DEVICE_COLS = ("id", "key", "model", "native_id", "channel", "confidence", "category", "protocol", "manufacturer",
               "first_seen", "last_seen", "packets", "transmissions", "rssi_min", "rssi_max", "rssi_last", "snr_last",
               "freq_mhz", "freq_min", "freq_max", "modulation", "band", "receiver", "antenna", "interval_s",
               "battery_low", "collisions", "name", "notes", "ownership", "category_override", "monitor",
               "max_silence_s")


def iso(t: dt.datetime) -> str:
    return t.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def parse(s: str | None) -> dt.datetime | None:
    if not s:
        return None
    try:
        t = dt.datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None
    return t if t.tzinfo else t.replace(tzinfo=UTC)


def hour_key(t: dt.datetime) -> str:
    return t.astimezone(UTC).strftime("%Y-%m-%dT%H")


def five_min(t: dt.datetime) -> str:
    t = t.astimezone(UTC)
    return t.replace(minute=t.minute - t.minute % 5, second=0, microsecond=0).strftime("%Y-%m-%dT%H:%M")


def authorized(ownership: str | None) -> bool:
    return ownership in ("owned", "authorized")


def redact(obs_raw: dict[str, Any], category: str, owned: bool) -> dict[str, Any]:
    if owned or category != "utility":
        return obs_raw
    gone = sorted(k for k in obs_raw if k in REDACT_UTILITY)
    if not gone:
        return obs_raw
    out = {k: v for k, v in obs_raw.items() if k not in REDACT_UTILITY}
    out["_redacted"] = gone
    return out


class Store:
    def __init__(self, path: pathlib.Path | str, s: Settings):
        self.s = s
        path = pathlib.Path(path)
        if str(path) != ":memory:":
            path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(path), check_same_thread=False, timeout=30)
        self.db.row_factory = sqlite3.Row
        self.lock = threading.RLock()
        with self.lock:
            self.db.execute("PRAGMA journal_mode=WAL")
            self.db.execute("PRAGMA synchronous=NORMAL")
            self.db.executescript(SCHEMA)
            self.migrate()

    def migrate(self) -> None:
        version = int(self.db.execute("PRAGMA user_version").fetchone()[0])
        if version > SCHEMA_VERSION:
            raise RuntimeError(f"database schema {version} is newer than this code ({SCHEMA_VERSION})")
        # version 0 -> 1: the tables above (CREATE IF NOT EXISTS). Later steps go here, one per version.
        # 1 -> 2: receiver health columns, the noise floor's gain, day_seen and the climate tables (in SCHEMA).
        if version < 2:
            for table, cols in MIGRATE_COLUMNS.items():
                have = {r[1] for r in self.db.execute(f"PRAGMA table_info({table})")}
                for col, decl in cols:
                    if col not in have:
                        self.db.execute(f"ALTER TABLE {table} ADD COLUMN {col} {decl}")
        if version < SCHEMA_VERSION:
            self.db.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
            self.db.commit()

    def close(self) -> None:
        with self.lock:
            self.db.close()

    def q(self, sql: str, args: Iterable[Any] = ()) -> list[dict[str, Any]]:
        with self.lock:
            return [dict(r) for r in self.db.execute(sql, tuple(args)).fetchall()]

    def execute(self, sql: str, args: Iterable[Any] = ()) -> int:
        with self.lock, self.db:
            return self.db.execute(sql, tuple(args)).rowcount

    def one(self, sql: str, args: Iterable[Any] = ()) -> dict[str, Any] | None:
        rows = self.q(sql, args)
        return rows[0] if rows else None

    # ------------------------------------------------------------ ingest
    def ingest(self, data: dict[str, Any], receiver: str, at: dt.datetime, antenna: str | None = None,
               events: Any = None) -> dict[str, Any] | None:
        """Store one decode. Returns {device, packet_id, repeat, new_device, ...} for the discovery engine."""
        obs = normalize.observe(data)
        if obs is None:
            return None
        now = iso(at)
        band = normalize.band_for(obs.freq_mhz, self.s.bands) or ""
        with self.lock, self.db:
            row = self.db.execute("SELECT * FROM devices WHERE key=?", (obs.key,)).fetchone()
            dev = dict(row) if row else None
            new_device = dev is None
            category = (dev or {}).get("category_override") or obs.category
            owned = authorized((dev or {}).get("ownership"))
            raw = redact(obs.raw, category, owned)
            tel = redact(obs.telemetry, category, owned)
            tel.pop("_redacted", None)
            repeat, collision = False, False
            if dev and dev.get("last_packet_at"):
                last = parse(dev["last_packet_at"])
                if last and 0 <= (at - last).total_seconds() <= self.s.repeat_window_s:
                    repeat = True
                    collision = _conflicts(json.loads(dev["last_telemetry"] or "{}"), tel)
            if new_device:
                cur = self.db.execute(
                    "INSERT INTO devices (key, model, native_id, channel, confidence, category, protocol, manufacturer,"
                    " first_seen, last_seen) VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (obs.key, obs.model, obs.native_id, obs.channel, obs.confidence, obs.category,
                     obs.classification["protocol"], obs.classification["manufacturer"], now, now))
                dev = dict(self.db.execute("SELECT * FROM devices WHERE id=?", (cur.lastrowid,)).fetchone())
            gaps = json.loads(dev.get("gaps") or "[]")
            prev_tx = parse(dev.get("last_tx_at"))
            if not repeat and prev_tx:
                gap = (at - prev_tx).total_seconds()
                if gap > self.s.repeat_window_s:
                    gaps = (gaps + [round(gap, 1)])[-30:]
            interval = round(statistics.median(gaps), 1) if len(gaps) >= 3 else dev.get("interval_s")
            mods = set(filter(None, (dev.get("modulations") or "").split(","))) | ({obs.modulation} if obs.modulation else set())
            rs = obs.rssi
            self.db.execute(
                "UPDATE devices SET last_seen=?, last_packet_at=?, packets=packets+1, transmissions=transmissions+?,"
                " rssi_sum=rssi_sum+?, rssi_n=rssi_n+?, rssi_min=MIN(COALESCE(rssi_min, ?), ?),"
                " rssi_max=MAX(COALESCE(rssi_max, ?), ?), rssi_last=COALESCE(?, rssi_last), snr_last=COALESCE(?, snr_last),"
                " freq_mhz=COALESCE(?, freq_mhz), freq_min=MIN(COALESCE(freq_min, ?), ?), freq_max=MAX(COALESCE(freq_max, ?), ?),"
                " modulation=COALESCE(?, modulation), modulations=?, band=CASE WHEN ?='' THEN band ELSE ? END,"
                " receiver=?, antenna=COALESCE(?, antenna), interval_s=?, gaps=?, last_tx_at=?,"
                " last_telemetry=?, last_raw=?, battery_low=?, collisions=collisions+?, protocol=?, manufacturer=?,"
                " category=COALESCE(NULLIF(category_override, ''), ?) WHERE id=?",
                (now, now, 0 if repeat else 1, rs or 0, 1 if rs is not None else 0, rs, rs, rs, rs, rs, obs.snr,
                 obs.freq_mhz, obs.freq_mhz, obs.freq_mhz, obs.freq_mhz, obs.freq_mhz, obs.modulation,
                 ",".join(sorted(mods)), band, band, receiver, antenna, interval, json.dumps(gaps),
                 dev.get("last_tx_at") if repeat else now, json.dumps(tel), json.dumps(raw),
                 1 if obs.battery_low else 0, 1 if collision else 0, obs.classification["protocol"],
                 obs.classification["manufacturer"], obs.category, dev["id"]))
            pid = self.db.execute(
                "INSERT INTO packets (at, device_id, model, category, receiver, band, freq_mhz, modulation, rssi, snr,"
                " noise, repeat, owned, raw) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (now, dev["id"], obs.model, category, receiver, band, obs.freq_mhz, obs.modulation, obs.rssi, obs.snr,
                 obs.noise, 1 if repeat else 0, 1 if owned else 0, json.dumps(raw))).lastrowid
            if owned and not repeat:
                self.db.executemany("INSERT INTO telemetry (device_id, at, field, value) VALUES (?,?,?,?)",
                                    [(dev["id"], now, k, v) for k, v in normalize.numeric_fields(tel).items()])
            hk = hour_key(at)
            fbin = int(round(obs.freq_mhz * 10)) if obs.freq_mhz is not None else -1
            self.db.execute(
                "INSERT INTO hourly (hour, receiver, band, model, modulation, category, freq_bin, packets, transmissions,"
                " rssi_sum, rssi_n, rssi_max) VALUES (?,?,?,?,?,?,?,1,?,?,?,?) ON CONFLICT DO UPDATE SET"
                " packets=packets+1, transmissions=transmissions+excluded.transmissions,"
                " rssi_sum=rssi_sum+excluded.rssi_sum, rssi_n=rssi_n+excluded.rssi_n,"
                " rssi_max=MAX(COALESCE(rssi_max, excluded.rssi_max), COALESCE(excluded.rssi_max, rssi_max))",
                (hk, receiver, band, obs.model, obs.modulation or "", category, fbin, 0 if repeat else 1, rs or 0,
                 1 if rs is not None else 0, rs))
            if self.db.execute("INSERT OR IGNORE INTO hour_seen (hour, band, device_id) VALUES (?,?,?)",
                               (hk, band, dev["id"])).rowcount:
                self.db.execute("INSERT INTO hour_devices (hour, band, devices, new_devices) VALUES (?,?,1,?) "
                                "ON CONFLICT DO UPDATE SET devices=devices+1, new_devices=new_devices+excluded.new_devices",
                                (hk, band, 1 if new_device else 0))
            # for the long-term record's distinct-device counts (climate.py); cleared once the day is rolled up
            self.db.execute("INSERT OR IGNORE INTO day_seen (day, band, category, model, device_id, owned) "
                            "VALUES (?,?,?,?,?,?)", (hk[:10], band, category, obs.model, dev["id"], 1 if owned else 0))
            if rs is not None:
                self.db.execute("INSERT INTO rssi_hist (hour, receiver, bucket, n) VALUES (?,?,?,1) "
                                "ON CONFLICT DO UPDATE SET n=n+1", (hk, receiver, int(rs // 2 * 2)))
            new_protocol = self.db.execute(
                "INSERT OR IGNORE INTO protocols (model, first_seen, last_seen, category) VALUES (?,?,?,?)",
                (obs.model, now, now, obs.category)).rowcount > 0
            self.db.execute("UPDATE protocols SET last_seen=?, packets=packets+1, transmissions=transmissions+? "
                            "WHERE model=?", (now, 0 if repeat else 1, obs.model))
            firsts = {}
            for kind, value in (("band", band), ("freq", f"{round(obs.freq_mhz)}" if obs.freq_mhz else ""),
                                ("modulation", obs.modulation or "")):
                if value:
                    firsts[kind] = self.db.execute("INSERT OR IGNORE INTO seen (kind, value, first_seen) VALUES (?,?,?)",
                                                   (kind, value, now)).rowcount > 0
            self.db.execute("UPDATE receivers SET last_decode=?, packets=packets+1 WHERE name=?", (now, receiver))
            fresh = dict(self.db.execute("SELECT * FROM devices WHERE id=?", (dev["id"],)).fetchone())
        return {"device": fresh, "before": dev, "packet_id": pid, "repeat": repeat, "new_device": new_device,
                "new_protocol": new_protocol, "firsts": firsts, "collision": collision, "obs": obs, "band": band}

    def add_noise(self, receiver: str, freq_mhz: float, level_db: float, at: dt.datetime,
                  gain: str | None = None) -> None:
        """One noise-floor estimate. `gain` is the tuner gain it was measured at ("auto" or dB): baselines only
        compare like with like (health.py)."""
        with self.lock, self.db:
            self.db.execute(
                "INSERT INTO noise (t, receiver, freq_mhz, level_sum, n, level_min, level_max, gain)"
                " VALUES (?,?,?,?,1,?,?,?) "
                "ON CONFLICT DO UPDATE SET level_sum=level_sum+excluded.level_sum, n=n+1,"
                " level_min=MIN(level_min, excluded.level_min), level_max=MAX(level_max, excluded.level_max),"
                " gain=excluded.gain",
                (five_min(at), receiver, round(freq_mhz, 3), level_db, level_db, level_db, gain))
            self.db.execute("UPDATE receivers SET noise_db=?, tuned_mhz=? WHERE name=?", (level_db, freq_mhz, receiver))

    def receiver_update(self, name: str, **fields: Any) -> None:
        cols = [k for k in fields if k in ("target", "model", "hostname", "antenna", "sample_rate", "gain", "plan",
                                           "hop_s", "decoder", "connected", "connected_at", "disconnected_at",
                                           "last_line_at", "last_error", "tuned_mhz", "watch_state", "watch_detail",
                                           "lease_held", "status_at", "rtl433_pid", "rtl433_cpu_pct", "last_level_at",
                                           "last_tuned_at", "lease_expires", "lines")]
        with self.lock, self.db:
            self.db.execute("INSERT OR IGNORE INTO receivers (name) VALUES (?)", (name,))
            if cols:
                self.db.execute(f"UPDATE receivers SET {', '.join(c + '=?' for c in cols)} WHERE name=?",
                                [fields[c] for c in cols] + [name])

    def receiver_usb_error(self, name: str, line: str, at: dt.datetime) -> None:
        with self.lock, self.db:
            self.db.execute("INSERT OR IGNORE INTO receivers (name) VALUES (?)", (name,))
            self.db.execute("UPDATE receivers SET usb_errors=usb_errors+1, last_usb_error=?, last_usb_error_at=? "
                            "WHERE name=?", (line[:300], iso(at), name))

    def receiver_error(self, name: str, error: str) -> None:
        with self.lock, self.db:
            self.db.execute("INSERT OR IGNORE INTO receivers (name) VALUES (?)", (name,))
            self.db.execute("UPDATE receivers SET errors=errors+1, last_error=? WHERE name=?", (error[:300], name))

    # ------------------------------------------------------------ discoveries
    def discover(self, kind: str, severity: str, category: str, title: str, detail: str, dedupe: str,
                 at: dt.datetime, subject: str | None = None, device_id: int | None = None) -> int | None:
        with self.lock, self.db:
            cur = self.db.execute(
                "INSERT OR IGNORE INTO discoveries (at, kind, severity, category, title, detail, subject, device_id,"
                " dedupe) VALUES (?,?,?,?,?,?,?,?,?)",
                (iso(at), kind, severity, category, title[:200], (detail or "")[:1000], subject, device_id, dedupe))
            return int(cur.lastrowid) if cur.rowcount else None

    def resolve(self, dedupe: str, at: dt.datetime) -> bool:
        """Close an open condition (silent device, feed down): its dedupe key gets the time, so a later recurrence is
        a new event."""
        stamp = iso(at)
        with self.lock, self.db:
            return self.db.execute("UPDATE discoveries SET resolved_at=?, dedupe=dedupe || '@' || ? WHERE dedupe=?",
                                   (stamp, stamp, dedupe)).rowcount > 0

    def is_open(self, dedupe: str) -> bool:
        return self.one("SELECT 1 AS x FROM discoveries WHERE dedupe=?", (dedupe,)) is not None

    def set_discovery_state(self, ids: list[int] | None, state: str, at: dt.datetime) -> int:
        if state not in ("new", "ack", "dismissed"):
            raise ValueError("state must be new, ack or dismissed")
        with self.lock, self.db:
            if ids is None:
                return self.db.execute("UPDATE discoveries SET state=?, state_at=? WHERE state='new'",
                                       (state, iso(at))).rowcount
            marks = ",".join("?" * len(ids))
            return self.db.execute(f"UPDATE discoveries SET state=?, state_at=? WHERE id IN ({marks})",
                                   [state, iso(at), *ids]).rowcount

    # ------------------------------------------------------------ user edits and deletion
    def update_device(self, device_id: int, **fields: Any) -> dict[str, Any] | None:
        allowed = {"name", "notes", "ownership", "monitor", "max_silence_s", "category_override"}
        cols = {k: v for k, v in fields.items() if k in allowed}
        if "ownership" in cols and cols["ownership"] not in OWNERSHIP:
            raise ValueError("ownership must be '', 'owned' or 'authorized'")
        if "category_override" in cols and cols["category_override"] not in (None, "", *registry.CATEGORIES):
            raise ValueError("unknown category")
        if "monitor" in cols:
            cols["monitor"] = 1 if cols["monitor"] else 0
        for k in ("name", "notes"):
            if k in cols:
                cols[k] = (normalize.printable(cols[k], 80 if k == "name" else 2000) or None) if k == "name" else \
                    (str(cols[k])[:2000] if cols[k] else None)
        if "max_silence_s" in cols and cols["max_silence_s"] is not None:
            cols["max_silence_s"] = max(60.0, min(float(cols["max_silence_s"]), 30 * 86400.0))
        with self.lock, self.db:
            if cols:
                self.db.execute(f"UPDATE devices SET {', '.join(k + '=?' for k in cols)} WHERE id=?",
                                [*cols.values(), device_id])
            if "ownership" in cols:
                self.db.execute("UPDATE packets SET owned=? WHERE device_id=?",
                                (1 if authorized(cols["ownership"]) else 0, device_id))
                if not authorized(cols["ownership"]):             # no longer theirs: its history goes
                    self.db.execute("DELETE FROM telemetry WHERE device_id=?", (device_id,))
                elif not self.db.execute("SELECT 1 FROM telemetry WHERE device_id=? LIMIT 1", (device_id,)).fetchone():
                    # newly theirs: chart what the packet window still holds (meter readings were removed from those)
                    for p in self.db.execute("SELECT at, raw FROM packets WHERE device_id=? AND repeat=0 ORDER BY id",
                                             (device_id,)).fetchall():
                        tel = normalize.telemetry(json.loads(p["raw"]))
                        self.db.executemany("INSERT INTO telemetry (device_id, at, field, value) VALUES (?,?,?,?)",
                                            [(device_id, p["at"], k, v) for k, v in normalize.numeric_fields(tel).items()])
            if "category_override" in cols:
                self.db.execute("UPDATE devices SET category=COALESCE(NULLIF(?, ''), category) WHERE id=?",
                                (cols["category_override"], device_id))
        return self.device(device_id)

    def forget_device(self, device_id: int) -> dict[str, int]:
        with self.lock, self.db:
            n = {"packets": self.db.execute("DELETE FROM packets WHERE device_id=?", (device_id,)).rowcount,
                 "telemetry": self.db.execute("DELETE FROM telemetry WHERE device_id=?", (device_id,)).rowcount,
                 "discoveries": self.db.execute("DELETE FROM discoveries WHERE device_id=?", (device_id,)).rowcount,
                 "devices": self.db.execute("DELETE FROM devices WHERE id=?", (device_id,)).rowcount}
            self.db.execute("DELETE FROM hour_seen WHERE device_id=?", (device_id,))
            self.db.execute("DELETE FROM day_seen WHERE device_id=?", (device_id,))
        return n

    def purge_packets(self, before: dt.datetime | None = None, owned: bool | None = None) -> int:
        q, args = "DELETE FROM packets WHERE 1=1", []
        if before:
            q += " AND at<?"
            args.append(iso(before))
        if owned is not None:
            q += " AND owned=?"
            args.append(1 if owned else 0)
        with self.lock, self.db:
            return self.db.execute(q, args).rowcount

    # ------------------------------------------------------------ retention
    def prune(self, now: dt.datetime) -> dict[str, int]:
        s, out = self.s, {}
        cut = lambda days: iso(now - dt.timedelta(days=days))  # noqa: E731
        eph = ",".join("?" * len(s.ephemeral_categories)) or "''"
        with self.lock, self.db:
            out["packets_other"] = self.db.execute("DELETE FROM packets WHERE owned=0 AND at<?",
                                                   (cut(s.packets_days_other),)).rowcount
            out["packets_owned"] = self.db.execute("DELETE FROM packets WHERE owned=1 AND at<?",
                                                   (cut(s.packets_days_owned),)).rowcount
            out["telemetry"] = self.db.execute("DELETE FROM telemetry WHERE at<?", (cut(s.telemetry_days),)).rowcount
            # third-party vehicles: no record past ephemeral_hours (no "when was that car here" history)
            gone = [r[0] for r in self.db.execute(
                f"SELECT id FROM devices WHERE ownership='' AND monitor=0 AND category IN ({eph}) AND last_seen<?",
                [*s.ephemeral_categories, iso(now - dt.timedelta(hours=s.ephemeral_hours))])]
            gone += [r[0] for r in self.db.execute(
                "SELECT id FROM devices WHERE ownership='' AND monitor=0 AND name IS NULL AND notes IS NULL "
                "AND last_seen<?", (cut(s.forget_days_other),))]
            for chunk in range(0, len(gone), 500):
                ids = gone[chunk:chunk + 500]
                marks = ",".join("?" * len(ids))
                self.db.execute(f"DELETE FROM packets WHERE device_id IN ({marks})", ids)
                self.db.execute(f"DELETE FROM discoveries WHERE device_id IN ({marks})", ids)
                self.db.execute(f"DELETE FROM day_seen WHERE device_id IN ({marks})", ids)
                self.db.execute(f"DELETE FROM devices WHERE id IN ({marks})", ids)
            out["devices_forgotten"] = len(gone)
            # ephemeral protocols' "new device" discoveries carry no device_id: none are made (discovery.py)
            h = (now - dt.timedelta(days=s.hourly_days)).strftime("%Y-%m-%dT%H")
            out["hourly"] = self.db.execute("DELETE FROM hourly WHERE hour<?", (h,)).rowcount
            self.db.execute("DELETE FROM hour_devices WHERE hour<?", (h,))
            self.db.execute("DELETE FROM rssi_hist WHERE hour<?", (h,))
            self.db.execute("DELETE FROM noise WHERE t<?", (h,))
            self.db.execute("DELETE FROM hour_seen WHERE hour<?", (hour_key(now - dt.timedelta(hours=1)),))
            out["discoveries"] = self.db.execute("DELETE FROM discoveries WHERE at<? AND state!='new'",
                                                 (cut(s.discoveries_days),)).rowcount
        return out

    def size(self) -> dict[str, Any]:
        with self.lock:
            pages = self.db.execute("PRAGMA page_count").fetchone()[0]
            psize = self.db.execute("PRAGMA page_size").fetchone()[0]
            counts = {t: self.db.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
                      for t in ("devices", "packets", "telemetry", "hourly", "discoveries")}
        return {"bytes": pages * psize, **counts}

    # ------------------------------------------------------------ reads used by several views
    def device(self, device_id: int) -> dict[str, Any] | None:
        row = self.one("SELECT * FROM devices WHERE id=?", (device_id,))
        return device_view(row) if row else None


def device_view(r: dict[str, Any]) -> dict[str, Any]:
    out = {k: r.get(k) for k in DEVICE_COLS}
    out["rssi_avg"] = round(r["rssi_sum"] / r["rssi_n"], 1) if r.get("rssi_n") else None
    out["telemetry"] = json.loads(r.get("last_telemetry") or "{}")
    out["category_label"] = registry.category_label(r.get("category") or "unknown")
    out["modulations"] = [m for m in (r.get("modulations") or "").split(",") if m]
    out["authorized"] = authorized(r.get("ownership"))
    return out


def _conflicts(a: dict[str, Any], b: dict[str, Any]) -> bool:
    """Two decodes of one identity within the repeat window that disagree on a slow-moving reading: two transmitters
    sharing the identity (an id collision), not one sensor repeating itself."""
    for k, tol in (("temperature_C", 1.5), ("temperature_F", 3.0), ("humidity", 4.0), ("pressure_kPa", 10.0)):
        x, y = a.get(k), b.get(k)
        if isinstance(x, (int, float)) and isinstance(y, (int, float)) and abs(x - y) > tol:
            return True
    return False
