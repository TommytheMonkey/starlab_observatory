"""The Bluetooth watch summary card, built by Starlab from BlueWatch's own database, read-only.

BlueWatch (bluewatch.service, user bluewatch) owns /var/lib/bluewatch/bluewatch.db. Starlab opens it with
`mode=ro`, so it can never write, lock out the scanner, or corrupt it; the broker's account only needs to be in
the bluewatch group (the files are 0640). BlueWatch keeps the database in WAL mode: while it runs, a read-only
reader works without write access to the -shm file. When it is stopped there is no -wal/-shm and a plain
read-only open fails, so then (and only then) the file is opened `immutable=1`: nothing is writing it.

Timestamps in the database are naive local ISO strings ("2026-12-03T06:50:12.123"), so every cutoff here is too.
Device names and other advertised fields are chosen by whoever owns the device: they're returned as data, the
page shows them with textContent, and nothing here interprets them.

Scanner health comes from BlueWatch's Prometheus endpoint (127.0.0.1:9199): scans so far and the scan rate since
the scanner started. The newest sighting in the database gives "last heard".
"""

from __future__ import annotations

import os
import pathlib
import re
import sqlite3
import urllib.request
from datetime import datetime, timedelta
from typing import Any, Callable

DEFAULT_DB = pathlib.Path("/var/lib/bluewatch/bluewatch.db")
DEFAULT_METRICS = "http://127.0.0.1:9199/metrics"
PRESENT_MINUTES = 5            # BlueWatch's own "active" window (bluewatch_devices_active)
STRIP_HOURS = 24
WATCHED_LIMIT = 50


class Unavailable(Exception):
    """The database can't be read (BlueWatch not installed yet, or Starlab not in the bluewatch group)."""


def installed(path: pathlib.Path) -> bool:
    """BlueWatch's data directory exists (even when this account may not look inside it)."""
    return path.parent.is_dir()


def connect_ro(path: pathlib.Path) -> sqlite3.Connection:
    if not os.access(path.parent, os.R_OK | os.X_OK):
        if not path.parent.exists():
            raise Unavailable(f"{path} does not exist (BlueWatch not installed?)")
        raise Unavailable(f"no permission to read {path.parent}")
    if not path.exists():
        raise Unavailable(f"{path} does not exist yet (BlueWatch not started?)")
    uri = f"file:{path}?mode=ro"
    try:
        con = sqlite3.connect(uri, uri=True, timeout=2)
        con.execute("SELECT 1 FROM devices LIMIT 1").fetchall()
    except sqlite3.OperationalError as exc:
        if pathlib.Path(f"{path}-wal").exists():
            raise Unavailable(f"cannot read {path}: {exc}") from exc
        try:            # writer stopped and checkpointed: no WAL to miss
            con = sqlite3.connect(f"{uri}&immutable=1", uri=True, timeout=2)
            con.execute("SELECT 1 FROM devices LIMIT 1").fetchall()
        except sqlite3.Error as exc2:
            raise Unavailable(f"cannot read {path}: {exc2}") from exc2
    except sqlite3.Error as exc:
        raise Unavailable(f"cannot read {path}: {exc}") from exc
    con.row_factory = sqlite3.Row
    return con


def _iso(t: datetime) -> str:
    return t.isoformat(timespec="seconds")


def _columns(con: sqlite3.Connection, table: str) -> set[str]:
    return {r[1] for r in con.execute(f"PRAGMA table_info({table})")}


def read_summary(path: pathlib.Path = DEFAULT_DB, now: datetime | None = None) -> dict[str, Any]:
    now = now or datetime.now()
    present_cut = _iso(now - timedelta(minutes=PRESENT_MINUTES))
    day_cut = _iso(now - timedelta(hours=24))
    con = connect_ro(path)
    try:
        cols = _columns(con, "devices")
        not_ignored = "COALESCE(ignored, 0) = 0"
        now_count = con.execute(f"SELECT COUNT(*) FROM devices WHERE last_seen >= ? AND {not_ignored}",
                                (present_cut,)).fetchone()[0]
        new_24h = con.execute(f"SELECT COUNT(*) FROM devices WHERE first_seen >= ? AND {not_ignored}",
                              (day_cut,)).fetchone()[0]
        total = con.execute("SELECT COUNT(*) FROM devices").fetchone()[0]
        watched: list[dict[str, Any]] = []
        if "watched" in cols:
            type_col = "COALESCE(device_type, auto_type)" if "auto_type" in cols else "device_type"
            for r in con.execute(f"SELECT mac, friendly_name, vendor, {type_col} AS type, last_seen FROM devices "
                                 "WHERE watched = 1 ORDER BY last_seen DESC LIMIT ?", (WATCHED_LIMIT,)):
                watched.append({"mac": r["mac"], "name": r["friendly_name"], "vendor": r["vendor"],
                                "type": r["type"], "last_seen": r["last_seen"],
                                "present": bool(r["last_seen"] and r["last_seen"] >= present_cut)})
        last_heard = con.execute("SELECT MAX(last_seen) FROM devices").fetchone()[0]
        strip = _presence_strip(con, now)
    finally:
        con.close()
    return {"now": now_count, "new_24h": new_24h, "known": total, "watched": watched,
            "watched_present": sum(w["present"] for w in watched),
            "watched_gone": sum(not w["present"] for w in watched),
            "strip": strip, "last_heard": last_heard, "present_minutes": PRESENT_MINUTES,
            "generated": _iso(now)}


def _presence_strip(con: sqlite3.Connection, now: datetime) -> list[dict[str, Any]]:
    """Distinct devices heard in each of the last 24 local hours, oldest first (BlueWatch's hourly_seen)."""
    hours = [(now - timedelta(hours=h)).strftime("%Y-%m-%dT%H") for h in range(STRIP_HOURS - 1, -1, -1)]
    counts: dict[str, int] = {}
    try:
        for hour, n in con.execute("SELECT hour, COUNT(*) FROM hourly_seen WHERE hour >= ? GROUP BY hour",
                                   (hours[0],)):
            counts[hour] = n
    except sqlite3.OperationalError:       # an older BlueWatch without hourly_seen
        pass
    return [{"hour": h, "devices": counts.get(h, 0)} for h in hours]


METRIC = re.compile(r"^(bluewatch_[a-z_]+)(\{[^}]*\})?\s+([-+0-9.eE]+)$")


def parse_metrics(text: str) -> dict[str, float]:
    out: dict[str, float] = {}
    for line in text.splitlines():
        m = METRIC.match(line.strip())
        if m:
            out[m.group(1) + (m.group(2) or "")] = float(m.group(3))
    return out


def read_health(url: str = DEFAULT_METRICS, now: float | None = None,
                opener: Callable[..., Any] = urllib.request.urlopen) -> dict[str, Any]:
    import time
    now = time.time() if now is None else now
    try:
        with opener(url, timeout=3) as r:
            m = parse_metrics(r.read().decode("utf-8", "replace"))
    except Exception as exc:  # noqa: BLE001 - any failure means "not answering"
        return {"up": False, "error": f"metrics not answering at {url}: {exc.__class__.__name__}"}
    scans = m.get("bluewatch_scans_total")
    started = m.get("bluewatch_scans_created")
    errors = m.get("bluewatch_scan_errors_total", 0.0)
    up_s = (now - started) if started else None
    rate = (scans / up_s * 60.0) if (scans is not None and up_s and up_s > 0) else None
    return {"up": True, "scans": scans, "scan_errors": errors, "uptime_s": up_s,
            "scans_per_min": round(rate, 2) if rate is not None else None,
            "active": m.get("bluewatch_devices_active"),
            "last_scan_devices": m.get('bluewatch_last_scan_devices{scan_type="ble"}'),
            # passive monitors bluetoothd is running vs. the set's size (fork 63e94b5+; None on older forks)
            "monitors_active": _int(m.get("bluewatch_passive_monitors_active")),
            "monitors_expected": _int(m.get("bluewatch_passive_monitors_expected"))}


def _int(v: float | None) -> int | None:
    return None if v is None else int(v)
