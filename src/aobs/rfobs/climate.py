"""The long-term RF record: daily (and band-level hourly) statistics with no device identities, kept for years
independently of the device inventory, raw packets and their retention.

What is kept, per receiver:
  climate_activity   day x band x category x protocol x modulation: packets, transmissions, how many distinct
                     devices (only when at least `climate_k`), weakest and median levels
  climate_diversity  day x band: how many protocols and categories were heard
  climate_hourly     hour x band: packets and transmissions, without the categories that describe what people do
                     (`climate_hourly_exclude`: vehicles, remotes, security sensors)
  climate_noise      day x frequency x gain: the measured noise floor (mean, percentiles, min/max)
  climate_receiver   day: minutes with samples, decodes, transmissions, SNR and the weakest decoded level
                     (a sensitivity trend), the protocols heard
The protocol catalog (`protocols`: first and last heard per protocol) is also never pruned.

How third-party activity stays out of it:
  - No device id, key, channel or reading is copied, only counts and levels.
  - A protocol heard from fewer than `climate_k` third-party devices that day is not kept under its name: it is
    folded into "(rare)" in its band and category, and its device count is left empty. Your and authorized
    devices are counted but never make a rare protocol look common.
  - Vehicles, remotes and security sensors are left out of the hourly series (no "when was a car / door / remote
    used" pattern at hourly resolution); they stay in the daily totals.
  - A day is rolled up once, after it ends (UTC), from the hourly tables and `day_seen`; `day_seen` (device ids
    for the distinct counts) is then cleared for that day.
"""

from __future__ import annotations

import datetime as dt
import statistics
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .store import Store

UTC = dt.timezone.utc
RARE = "(rare)"
SCHEMA = """
CREATE TABLE IF NOT EXISTS climate_days (day TEXT PRIMARY KEY, rolled_at TEXT NOT NULL, complete INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS climate_activity (
  day TEXT NOT NULL, receiver TEXT NOT NULL, band TEXT NOT NULL, category TEXT NOT NULL, model TEXT NOT NULL,
  modulation TEXT NOT NULL, packets INTEGER NOT NULL, transmissions INTEGER NOT NULL, devices INTEGER,
  rssi_avg REAL, rssi_max REAL,
  PRIMARY KEY (day, receiver, band, category, model, modulation)
);
CREATE TABLE IF NOT EXISTS climate_diversity (
  day TEXT NOT NULL, receiver TEXT NOT NULL, band TEXT NOT NULL, protocols INTEGER NOT NULL,
  categories INTEGER NOT NULL, PRIMARY KEY (day, receiver, band)
);
CREATE TABLE IF NOT EXISTS climate_hourly (
  hour TEXT NOT NULL, receiver TEXT NOT NULL, band TEXT NOT NULL, packets INTEGER NOT NULL,
  transmissions INTEGER NOT NULL, PRIMARY KEY (hour, receiver, band)
);
CREATE TABLE IF NOT EXISTS climate_noise (
  day TEXT NOT NULL, receiver TEXT NOT NULL, freq_mhz REAL NOT NULL, gain TEXT NOT NULL, buckets INTEGER NOT NULL,
  mean REAL, p10 REAL, p50 REAL, p90 REAL, level_min REAL, level_max REAL,
  PRIMARY KEY (day, receiver, freq_mhz, gain)
);
CREATE TABLE IF NOT EXISTS climate_receiver (
  day TEXT NOT NULL, receiver TEXT NOT NULL, sample_minutes INTEGER NOT NULL, packets INTEGER NOT NULL,
  transmissions INTEGER NOT NULL, protocols INTEGER NOT NULL, snr_p50 REAL, rssi_p05 REAL, rssi_p50 REAL,
  PRIMARY KEY (day, receiver)
);
"""
TABLES = ("climate_activity", "climate_diversity", "climate_hourly", "climate_noise", "climate_receiver")


def _pct(values: list[float], q: float) -> float | None:
    if not values:
        return None
    v = sorted(values)
    i = min(len(v) - 1, max(0, round(q * (len(v) - 1))))
    return round(v[i], 2)


def roll_day(st: "Store", day: str, now: dt.datetime) -> dict[str, int]:
    """(Re)compute one UTC day (YYYY-MM-DD) from the hourly tables, day_seen, the noise table and the packets still
    kept. Idempotent: the day's rows are replaced."""
    s = st.s
    k = max(1, int(s.climate_k))
    exclude = set(s.climate_hourly_exclude)
    nxt = (dt.date.fromisoformat(day) + dt.timedelta(days=1)).isoformat()
    with st.lock, st.db:
        db = st.db
        for t in TABLES:
            col = "hour" if t == "climate_hourly" else "day"
            if col == "hour":
                db.execute(f"DELETE FROM {t} WHERE hour>=? AND hour<?", (day, nxt))
            else:
                db.execute(f"DELETE FROM {t} WHERE day=?", (day,))
        hourly = [dict(r) for r in db.execute(
            "SELECT hour, receiver, band, model, modulation, category, SUM(packets) AS packets,"
            " SUM(transmissions) AS transmissions, SUM(rssi_sum) AS rssi_sum, SUM(rssi_n) AS rssi_n,"
            " MAX(rssi_max) AS rssi_max FROM hourly WHERE hour>=? AND hour<? "
            "GROUP BY hour, receiver, band, model, modulation, category", (day, nxt))]
        # distinct devices that day per (band, category, model): third-party and yours separately
        seen: dict[tuple[str, str, str], list[int]] = {}
        # (ownership as it is now: a device marked yours during the day counts as yours)
        for r in db.execute("SELECT s.band, s.category, s.model, "
                            "SUM(COALESCE(d.ownership, '') NOT IN ('owned', 'authorized')) AS other, "
                            "SUM(COALESCE(d.ownership, '') IN ('owned', 'authorized')) AS mine "
                            "FROM day_seen s LEFT JOIN devices d ON d.id=s.device_id WHERE s.day=? "
                            "GROUP BY s.band, s.category, s.model", (day,)):
            seen[(r["band"], r["category"], r["model"])] = [r["other"], r["mine"]]
        # receivers x band x category x model x modulation -> sums; rare protocols folded
        act: dict[tuple, dict[str, Any]] = {}
        protocols: dict[tuple[str, str], set[str]] = {}
        categories: dict[tuple[str, str], set[str]] = {}
        by_rx_protocols: dict[str, set[str]] = {}
        for r in hourly:
            other, mine = seen.get((r["band"], r["category"], r["model"]), [0, 0])
            common = other >= k
            model = r["model"] if common or other == 0 and mine > 0 else RARE
            key = (r["receiver"], r["band"], r["category"], model, r["modulation"] if model != RARE else "")
            a = act.setdefault(key, {"packets": 0, "transmissions": 0, "rssi_sum": 0.0, "rssi_n": 0,
                                     "rssi_max": None, "devices": (other + mine) if model != RARE else None})
            a["packets"] += r["packets"]
            a["transmissions"] += r["transmissions"]
            a["rssi_sum"] += r["rssi_sum"] or 0
            a["rssi_n"] += r["rssi_n"] or 0
            if r["rssi_max"] is not None:
                a["rssi_max"] = r["rssi_max"] if a["rssi_max"] is None else max(a["rssi_max"], r["rssi_max"])
            protocols.setdefault((r["receiver"], r["band"]), set()).add(r["model"])
            categories.setdefault((r["receiver"], r["band"]), set()).add(r["category"])
            by_rx_protocols.setdefault(r["receiver"], set()).add(r["model"])
        db.executemany(
            "INSERT INTO climate_activity (day, receiver, band, category, model, modulation, packets, transmissions,"
            " devices, rssi_avg, rssi_max) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            [(day, *key, a["packets"], a["transmissions"], a["devices"],
              round(a["rssi_sum"] / a["rssi_n"], 2) if a["rssi_n"] else None, a["rssi_max"]) for key, a in act.items()])
        db.executemany("INSERT INTO climate_diversity (day, receiver, band, protocols, categories) VALUES (?,?,?,?,?)",
                       [(day, rx, band, len(p), len(categories[(rx, band)])) for (rx, band), p in protocols.items()])
        hours: dict[tuple[str, str, str], list[int]] = {}
        for r in hourly:
            if r["category"] in exclude:
                continue
            h = hours.setdefault((r["hour"], r["receiver"], r["band"]), [0, 0])
            h[0] += r["packets"]
            h[1] += r["transmissions"]
        db.executemany("INSERT INTO climate_hourly (hour, receiver, band, packets, transmissions) VALUES (?,?,?,?,?)",
                       [(*key, v[0], v[1]) for key, v in hours.items()])
        # the measured noise floor: per 5-minute bucket means -> daily distribution, per frequency and gain
        nz: dict[tuple[str, float, str], list[tuple[float, float | None, float | None]]] = {}
        minutes: dict[str, set[str]] = {}
        for r in db.execute("SELECT t, receiver, freq_mhz, gain, level_sum, n, level_min, level_max FROM noise "
                            "WHERE t>=? AND t<?", (day, nxt)):
            if not r["n"]:
                continue
            nz.setdefault((r["receiver"], r["freq_mhz"], r["gain"] or ""), []).append(
                (r["level_sum"] / r["n"], r["level_min"], r["level_max"]))
            minutes.setdefault(r["receiver"], set()).add(r["t"])
        db.executemany(
            "INSERT INTO climate_noise (day, receiver, freq_mhz, gain, buckets, mean, p10, p50, p90, level_min,"
            " level_max) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            [(day, rx, f, g, len(v), round(statistics.fmean(x[0] for x in v), 2), _pct([x[0] for x in v], 0.1),
              _pct([x[0] for x in v], 0.5), _pct([x[0] for x in v], 0.9),
              min((x[1] for x in v if x[1] is not None), default=None),
              max((x[2] for x in v if x[2] is not None), default=None)) for (rx, f, g), v in nz.items()])
        # receiver performance: decoded levels of the day's packets still kept (they are kept 2 days or more)
        rows = []
        for rx in set(minutes) | set(by_rx_protocols):
            lv = [dict(r) for r in db.execute("SELECT rssi, snr FROM packets WHERE receiver=? AND at>=? AND at<? "
                                              "AND repeat=0", (rx, day, nxt))]
            tot = db.execute("SELECT COALESCE(SUM(packets),0), COALESCE(SUM(transmissions),0) FROM hourly "
                             "WHERE receiver=? AND hour>=? AND hour<?", (rx, day, nxt)).fetchone()
            rows.append((day, rx, 5 * len(minutes.get(rx, ())), tot[0], tot[1], len(by_rx_protocols.get(rx, ())),
                         _pct([x["snr"] for x in lv if x["snr"] is not None], 0.5),
                         _pct([x["rssi"] for x in lv if x["rssi"] is not None], 0.05),
                         _pct([x["rssi"] for x in lv if x["rssi"] is not None], 0.5)))
        db.executemany("INSERT INTO climate_receiver (day, receiver, sample_minutes, packets, transmissions, protocols,"
                       " snr_p50, rssi_p05, rssi_p50) VALUES (?,?,?,?,?,?,?,?,?)", rows)
        complete = day < now.astimezone(UTC).strftime("%Y-%m-%d")             # the day has ended
        db.execute("INSERT INTO climate_days (day, rolled_at, complete) VALUES (?,?,?) ON CONFLICT DO UPDATE SET "
                   "rolled_at=excluded.rolled_at, complete=excluded.complete",
                   (day, now.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"), 1 if complete else 0))
        if complete:
            db.execute("DELETE FROM day_seen WHERE day<=?", (day,))
    return {"activity": len(act), "noise": len(nz), "receivers": len(rows)}


def roll_up(st: "Store", now: dt.datetime) -> list[str]:
    """Roll up every finished day that has data and isn't done yet (oldest first). Runs from housekeeping before
    the retention prune, so the day's packets and day_seen rows are still there."""
    today = now.astimezone(UTC).strftime("%Y-%m-%d")
    done = {r["day"] for r in st.q("SELECT day FROM climate_days WHERE complete=1")}
    days = {r["d"] for r in st.q("SELECT DISTINCT substr(hour, 1, 10) AS d FROM hourly WHERE hour<?", (today,))}
    days |= {r["d"] for r in st.q("SELECT DISTINCT substr(t, 1, 10) AS d FROM noise WHERE t<?", (today,))}
    days |= {r["day"] for r in st.q("SELECT DISTINCT day FROM day_seen WHERE day<?", (today,))}
    out = []
    for day in sorted(days - done):
        roll_day(st, day, now)
        out.append(day)
    return out


def prune(st: "Store", now: dt.datetime) -> int:
    """climate_days = 0 keeps the record forever (the default)."""
    days = float(st.s.climate_days)
    if days <= 0:
        return 0
    cut = (now - dt.timedelta(days=days)).strftime("%Y-%m-%d")
    n = 0
    with st.lock, st.db:
        for t in TABLES:
            col = "hour" if t == "climate_hourly" else "day"
            n += st.db.execute(f"DELETE FROM {t} WHERE {col}<?", (cut,)).rowcount
        st.db.execute("DELETE FROM climate_days WHERE day<?", (cut,))
    return n


def view(st: "Store", start: dt.datetime | None, end: dt.datetime, receiver: str | None = None) -> dict[str, Any]:
    """The long-term record between start and end (days), for the Spectrum tab's "Long-term record"."""
    lo = start.strftime("%Y-%m-%d") if start else "0000"
    hi = end.strftime("%Y-%m-%d")
    rx_sql, rx_args = (" AND receiver=?", [receiver]) if receiver else ("", [])
    a = [lo, hi, *rx_args]
    by_band = st.q("SELECT day, band, SUM(packets) AS packets, SUM(transmissions) AS transmissions FROM "
                   f"climate_activity WHERE day>=? AND day<=?{rx_sql} GROUP BY day, band ORDER BY day", a)
    by_mod = st.q("SELECT modulation, SUM(transmissions) AS transmissions FROM climate_activity WHERE day>=? AND "
                  f"day<=?{rx_sql} GROUP BY modulation ORDER BY transmissions DESC", a)
    by_cat = st.q("SELECT category, SUM(transmissions) AS transmissions FROM climate_activity WHERE day>=? AND "
                  f"day<=?{rx_sql} GROUP BY category ORDER BY transmissions DESC", a)
    diversity = st.q("SELECT day, SUM(protocols) AS protocols, MAX(categories) AS categories FROM climate_diversity "
                     f"WHERE day>=? AND day<=?{rx_sql} GROUP BY day ORDER BY day", a)
    noise = st.q("SELECT day, receiver, freq_mhz, gain, p10, p50, p90, buckets FROM climate_noise WHERE day>=? AND "
                 f"day<=?{rx_sql} ORDER BY day", a)
    perf = st.q("SELECT * FROM climate_receiver WHERE day>=? AND day<=?" + rx_sql + " ORDER BY day", a)
    hod = st.q("SELECT CAST(substr(hour, 12, 2) AS INTEGER) AS h, band, SUM(transmissions) AS transmissions FROM "
               f"climate_hourly WHERE hour>=? AND hour<=?{rx_sql} GROUP BY h, band ORDER BY h", [lo, hi + "T99", *rx_args])
    months = st.q("SELECT substr(day, 1, 7) AS month, band, SUM(transmissions) AS transmissions FROM climate_activity "
                  f"WHERE day>=? AND day<=?{rx_sql} GROUP BY month, band ORDER BY month", a)
    span = st.one("SELECT MIN(day) AS first, MAX(day) AS last, COUNT(*) AS days FROM climate_days")
    return {"by_band": by_band, "by_modulation": by_mod, "by_category": by_cat, "diversity": diversity,
            "noise": noise, "receivers": perf, "hour_of_day_utc": hod, "by_month": months,
            "protocols_ever": st.q("SELECT model, category, first_seen, last_seen FROM protocols ORDER BY first_seen"),
            "span": span, "k": st.s.climate_k, "hourly_excludes": list(st.s.climate_hourly_exclude)}
