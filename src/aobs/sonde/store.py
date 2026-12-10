"""Sonde Watch's archive: <data_dir>/sonde.sqlite3 (flights, every frame heard with its signal level, events, IQ checks).

A flight is one sonde serial: heard again after an ISS pass it's the same flight, with a gap. Times are ISO UTC ("…Z").
"""
from __future__ import annotations

import datetime as dt
import json
import pathlib
import sqlite3
import threading
from typing import Any, Iterable

SCHEMA = """
CREATE TABLE IF NOT EXISTS flights (
  id INTEGER PRIMARY KEY, serial TEXT NOT NULL UNIQUE, type TEXT, subtype TEXT, freq_mhz REAL,
  day TEXT NOT NULL, first_heard TEXT NOT NULL, last_heard TEXT NOT NULL, frames INTEGER NOT NULL DEFAULT 0,
  first_lat REAL, first_lon REAL, first_alt REAL,
  last_lat REAL, last_lon REAL, last_alt REAL, last_vel_v REAL,
  max_alt REAL, max_alt_lat REAL, max_alt_lon REAL, max_alt_at TEXT, burst INTEGER NOT NULL DEFAULT 0,
  best_snr REAL, min_km REAL, max_km REAL,
  site TEXT, site_source TEXT, site_checked_at TEXT,
  prediction TEXT, predicted_at TEXT);
CREATE INDEX IF NOT EXISTS flights_day ON flights(day);
CREATE TABLE IF NOT EXISTS frames (
  flight_id INTEGER NOT NULL, t TEXT NOT NULL, frame INTEGER, lat REAL, lon REAL, alt REAL, vel_v REAL, vel_h REAL,
  heading REAL, temp REAL, humidity REAL, pressure REAL, snr REAL, freq_mhz REAL, batt REAL, sats INTEGER,
  km REAL, elev REAL, az REAL);
CREATE INDEX IF NOT EXISTS frames_flight ON frames(flight_id, t);
CREATE TABLE IF NOT EXISTS events (id INTEGER PRIMARY KEY, t TEXT NOT NULL, kind TEXT NOT NULL, text TEXT NOT NULL,
  serial TEXT);
CREATE INDEX IF NOT EXISTS events_t ON events(t);
CREATE TABLE IF NOT EXISTS iq_checks (id INTEGER PRIMARY KEY, t TEXT NOT NULL, why TEXT, floor_db REAL,
  peak_db REAL, peak_mhz REAL, start_mhz REAL, step_khz REAL, bins TEXT);
"""
FRAME_KEYS = ("t", "frame", "lat", "lon", "alt", "vel_v", "vel_h", "heading", "temp", "humidity", "pressure", "snr",
              "freq_mhz", "batt", "sats", "km", "elev", "az")
BURST_DROP_M = 300.0          # this far below the highest point, and falling: it burst there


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

    def close(self) -> None:
        self.db.close()

    def _q(self, sql: str, args: Iterable[Any] = ()) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(r) for r in self.db.execute(sql, tuple(args)).fetchall()]

    # ---- writing
    def add_frame(self, serial: str, f: dict[str, Any], kind: str | None = None, subtype: str | None = None) -> dict[str, Any]:
        """One decoded frame -> stored; returns the flight row as it now is (new=True the first time)."""
        with self._lock:
            row = self.db.execute("SELECT * FROM flights WHERE serial=?", (serial,)).fetchone()
            new = row is None
            if new:
                cur = self.db.execute(
                    "INSERT INTO flights (serial, type, subtype, freq_mhz, day, first_heard, last_heard, first_lat, "
                    "first_lon, first_alt) VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (serial, kind, subtype, f.get("freq_mhz"), f["t"][:10], f["t"], f["t"], f.get("lat"), f.get("lon"),
                     f.get("alt")))
                row = self.db.execute("SELECT * FROM flights WHERE id=?", (cur.lastrowid,)).fetchone()
            r = dict(row)
            self.db.execute(f"INSERT INTO frames (flight_id, {', '.join(FRAME_KEYS)}) VALUES (?{', ?' * len(FRAME_KEYS)})",
                            (r["id"], *(f.get(k) for k in FRAME_KEYS)))
            alt = f.get("alt")
            upd: dict[str, Any] = {"last_heard": max(r["last_heard"], f["t"]), "frames": r["frames"] + 1,
                                   "last_lat": f.get("lat"), "last_lon": f.get("lon"), "last_alt": alt,
                                   "last_vel_v": f.get("vel_v"), "type": kind or r["type"],
                                   "subtype": subtype or r["subtype"], "freq_mhz": f.get("freq_mhz") or r["freq_mhz"]}
            if alt is not None and (r["max_alt"] is None or alt > r["max_alt"]):
                upd.update(max_alt=alt, max_alt_lat=f.get("lat"), max_alt_lon=f.get("lon"), max_alt_at=f["t"])
            top = upd.get("max_alt", r["max_alt"])
            if not r["burst"] and alt is not None and top is not None and alt < top - BURST_DROP_M \
                    and (f.get("vel_v") or 0) < -2:
                upd["burst"] = 1
            for k, fn, src in (("best_snr", max, "snr"), ("min_km", min, "km"), ("max_km", max, "km")):
                v = f.get(src)
                if v is not None:
                    upd[k] = v if r[k] is None else fn(r[k], v)
            self.db.execute(f"UPDATE flights SET {', '.join(k + '=?' for k in upd)} WHERE id=?", (*upd.values(), r["id"]))
            r.update(upd)
        r["new"] = new
        return r

    def set_site(self, serial: str, site: str | None, source: str | None, at: str) -> None:
        with self._lock:
            self.db.execute("UPDATE flights SET site=?, site_source=?, site_checked_at=? WHERE serial=?",
                            (site, source, at, serial))

    def set_prediction(self, serial: str, pred: dict[str, Any] | None, at: str) -> None:
        with self._lock:
            self.db.execute("UPDATE flights SET prediction=?, predicted_at=? WHERE serial=?",
                            (json.dumps(pred) if pred is not None else None, at, serial))

    def event(self, t: str, kind: str, text: str, serial: str | None = None) -> None:
        with self._lock:
            self.db.execute("INSERT INTO events (t, kind, text, serial) VALUES (?,?,?,?)", (t, kind, text, serial))

    def add_iq(self, t: str, why: str, res: dict[str, Any]) -> None:
        with self._lock:
            self.db.execute("INSERT INTO iq_checks (t, why, floor_db, peak_db, peak_mhz, start_mhz, step_khz, bins) "
                            "VALUES (?,?,?,?,?,?,?,?)", (t, why, res.get("floor_db"), res.get("peak_db"),
                                                         res.get("peak_mhz"), res.get("start_mhz"), res.get("step_khz"),
                                                         json.dumps(res.get("bins") or [])))

    # ---- reading
    @staticmethod
    def _flight(r: dict[str, Any]) -> dict[str, Any]:
        r = dict(r)
        r["prediction"] = json.loads(r["prediction"]) if r.get("prediction") else None
        r["burst"] = bool(r.get("burst"))
        return r

    def flight(self, flight_id: int) -> dict[str, Any] | None:
        rows = self._q("SELECT * FROM flights WHERE id=?", (int(flight_id),))
        return self._flight(rows[0]) if rows else None

    def by_serial(self, serial: str) -> dict[str, Any] | None:
        rows = self._q("SELECT * FROM flights WHERE serial=?", (serial,))   # DFM serials are all digits: never an id
        return self._flight(rows[0]) if rows else None

    def flights(self, day: str | None = None, since: str | None = None, limit: int = 200) -> list[dict[str, Any]]:
        if day:
            rows = self._q("SELECT * FROM flights WHERE day=? ORDER BY first_heard", (day,))
        elif since:
            rows = self._q("SELECT * FROM flights WHERE last_heard>=? ORDER BY first_heard", (since,))
        else:
            rows = self._q("SELECT * FROM flights ORDER BY first_heard DESC LIMIT ?", (limit,))
        return [self._flight(r) for r in rows]

    def days(self, limit: int = 400) -> list[dict[str, Any]]:
        return self._q("SELECT day, COUNT(*) AS flights, MAX(max_alt) AS max_alt FROM flights GROUP BY day "
                       "ORDER BY day DESC LIMIT ?", (limit,))

    def track(self, flight_id: int, every: int = 1) -> list[dict[str, Any]]:
        rows = self._q(f"SELECT {', '.join(FRAME_KEYS)} FROM frames WHERE flight_id=? ORDER BY t", (flight_id,))
        if every > 1 and len(rows) > 2:
            rows = rows[::every] + ([rows[-1]] if (len(rows) - 1) % every else [])
        return rows

    def reach(self, since: str) -> list[dict[str, Any]]:
        """Signal level against distance and elevation, for every frame heard since `since` (how far R07 hears)."""
        return self._q("SELECT f.t, f.km, f.elev, f.alt, f.snr, l.serial FROM frames f JOIN flights l ON l.id=f.flight_id "
                       "WHERE f.t>=? AND f.km IS NOT NULL AND f.snr IS NOT NULL ORDER BY f.t", (since,))

    def events(self, since: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
        if since:
            return self._q("SELECT * FROM events WHERE t>=? ORDER BY t DESC LIMIT ?", (since, limit))
        return self._q("SELECT * FROM events ORDER BY t DESC LIMIT ?", (limit,))

    def iq_checks(self, limit: int = 10) -> list[dict[str, Any]]:
        out = self._q("SELECT * FROM iq_checks ORDER BY t DESC LIMIT ?", (limit,))
        for r in out:
            r["bins"] = json.loads(r["bins"] or "[]")
        return out
