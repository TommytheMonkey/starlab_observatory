"""2m Sats archive: <data_dir>/sats2m.sqlite3. Times are ISO UTC ("…Z").

  bookings   the passes the watch booked on R05 (pass_id -> Starlab job) and what came of them (outcome: see
             harvest.OUTCOMES, with outcome_why)
  packets    APRS heard: idle 144.390 (Direwolf) and the satellite digipeaters (Starlab's decode of each pass)
  decodes    per pass: AO-73 telemetry frames, SSTV images, FM audio tracks, APRS counts
  events     bookings, yields, USB recoveries, errors
Decoded text (comments, status, telemetry) is stored as heard; the API hands it out cleaned and <rf_data>-wrapped.
"""
from __future__ import annotations

import datetime as dt
import json
import pathlib
import sqlite3
import threading
from typing import Any, Iterable

from . import rfdata

SCHEMA = """
CREATE TABLE IF NOT EXISTS bookings (
  pass_id TEXT PRIMARY KEY, target TEXT NOT NULL, name TEXT NOT NULL, norad INTEGER NOT NULL, job_id TEXT NOT NULL,
  aos TEXT NOT NULL, los TEXT NOT NULL, max_elevation_deg REAL, sunlit REAL, booked_at TEXT NOT NULL,
  job_status TEXT, harvested_at TEXT, summary TEXT, error TEXT);
CREATE INDEX IF NOT EXISTS bookings_aos ON bookings(aos);
CREATE TABLE IF NOT EXISTS packets (
  id INTEGER PRIMARY KEY, t TEXT NOT NULL, kind TEXT NOT NULL, job_id TEXT, sat TEXT, source TEXT, heard TEXT,
  dti TEXT, symbol TEXT, lat REAL, lon REAL, comment TEXT, status TEXT, telemetry TEXT, raw TEXT,
  UNIQUE(job_id, t, raw));
CREATE INDEX IF NOT EXISTS packets_t ON packets(t);
CREATE TABLE IF NOT EXISTS decodes (
  id INTEGER PRIMARY KEY, t TEXT NOT NULL, job_id TEXT NOT NULL, target TEXT NOT NULL, kind TEXT NOT NULL,
  label TEXT, path TEXT, count INTEGER, text TEXT, UNIQUE(job_id, kind, path));
CREATE INDEX IF NOT EXISTS decodes_t ON decodes(t);
CREATE TABLE IF NOT EXISTS events (id INTEGER PRIMARY KEY, t TEXT NOT NULL, kind TEXT NOT NULL, text TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS events_t ON events(t);
"""
# columns added later: ALTER TABLE ... ADD COLUMN on an older archive, nothing rewritten
ADDED = {"bookings": (("outcome", "TEXT"), ("outcome_why", "TEXT"))}
PACKET_TEXT = ("comment", "status", "telemetry", "raw")


def iso(t: dt.datetime) -> str:
    return t.astimezone(dt.timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


class Store:
    def __init__(self, path: pathlib.Path | str):
        self.path = pathlib.Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self.db = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript(SCHEMA)
        for table, cols in ADDED.items():
            have = {r[1] for r in self.db.execute(f"PRAGMA table_info({table})")}
            for name, kind in cols:
                if name not in have:
                    self.db.execute(f"ALTER TABLE {table} ADD COLUMN {name} {kind}")

    def close(self) -> None:
        self.db.close()

    def _q(self, sql: str, args: Iterable[Any] = ()) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(r) for r in self.db.execute(sql, tuple(args)).fetchall()]

    def _x(self, sql: str, args: Iterable[Any] = ()) -> int:
        with self._lock:
            return self.db.execute(sql, tuple(args)).rowcount

    # ---- events
    def event(self, t: str, kind: str, text: str) -> None:
        self._x("INSERT INTO events(t, kind, text) VALUES (?,?,?)", (t, kind, text[:1000]))

    def events(self, since: str, limit: int = 300) -> list[dict[str, Any]]:
        return self._q("SELECT t, kind, text FROM events WHERE t >= ? ORDER BY id DESC LIMIT ?", (since, limit))

    # ---- bookings
    def add_booking(self, row: dict[str, Any], job_id: str, at: str) -> None:
        self._x("INSERT OR REPLACE INTO bookings(pass_id, target, name, norad, job_id, aos, los, max_elevation_deg,"
                " sunlit, booked_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (row["pass_id"], row["target"], row["name"], row["norad"], job_id, row["aos"], row["los"],
                 row["max_elevation_deg"], row.get("sunlit"), at))

    def ours(self, since: str) -> dict[str, str]:
        return {r["pass_id"]: r["job_id"] for r in self._q("SELECT pass_id, job_id FROM bookings WHERE los >= ?", (since,))}

    def bookings(self, since: str, limit: int = 200) -> list[dict[str, Any]]:
        rows = self._q("SELECT * FROM bookings WHERE los >= ? ORDER BY aos DESC LIMIT ?", (since, limit))
        for r in rows:
            r["summary"] = json.loads(r["summary"]) if r.get("summary") else None
        return rows

    def unharvested(self, before: str) -> list[dict[str, Any]]:
        return self._q("SELECT * FROM bookings WHERE harvested_at IS NULL AND los < ? ORDER BY aos", (before,))

    def set_booking(self, pass_id: str, **kw: Any) -> None:
        if "summary" in kw and kw["summary"] is not None:
            kw["summary"] = json.dumps(kw["summary"])
        cols = ", ".join(f"{k}=?" for k in kw)
        self._x(f"UPDATE bookings SET {cols} WHERE pass_id=?", (*kw.values(), pass_id))

    # ---- packets
    def add_packets(self, kind: str, rows: list[dict[str, Any]], job_id: str | None = None,
                    sat: str | None = None) -> int:
        n = 0
        for r in rows:
            n += self._x("INSERT OR IGNORE INTO packets(t, kind, job_id, sat, source, heard, dti, symbol, lat, lon,"
                         " comment, status, telemetry, raw) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                         (r.get("t"), kind, job_id, sat, r.get("source"), r.get("heard"), r.get("dti"), r.get("symbol"),
                          r.get("lat"), r.get("lon"), r.get("comment"), r.get("status"), r.get("telemetry"),
                          r.get("raw") or f"{r.get('t')}|{r.get('source')}|{r.get('comment')}"))
        return n

    def packets(self, since: str, kind: str | None = None, limit: int = 500) -> list[dict[str, Any]]:
        sql, args = "SELECT * FROM packets WHERE t >= ?", [since]
        if kind:
            sql, args = sql + " AND kind = ?", [*args, kind]
        rows = self._q(sql + " ORDER BY t DESC, id DESC LIMIT ?", (*args, limit))
        return [rfdata.fields("aprs", r, PACKET_TEXT) for r in rows]

    def stations(self, since: str) -> list[dict[str, Any]]:
        return self._q("SELECT source, kind, COUNT(*) AS packets, MAX(t) AS last, MAX(sat) AS sat FROM packets"
                       " WHERE t >= ? GROUP BY source, kind ORDER BY last DESC LIMIT 300", (since,))

    # ---- decodes
    def add_decode(self, t: str, job_id: str, target: str, kind: str, label: str | None, path: str | None,
                   count: int | None = None, text: str | None = None) -> int:
        return self._x("INSERT OR IGNORE INTO decodes(t, job_id, target, kind, label, path, count, text)"
                       " VALUES (?,?,?,?,?,?,?,?)", (t, job_id, target, kind, label, path, count, text))

    def decodes(self, since: str, limit: int = 200) -> list[dict[str, Any]]:
        rows = self._q("SELECT * FROM decodes WHERE t >= ? ORDER BY t DESC, id DESC LIMIT ?", (since, limit))
        return [rfdata.fields(r["kind"] if r["kind"] in ("telemetry", "sstv", "aprs") else "decode", r, ("text",))
                for r in rows]
