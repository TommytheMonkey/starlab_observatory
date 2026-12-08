"""The Sub-GHz watch's database (<data_dir>/subghz.sqlite3): the band monitor's per-minute spectrum and the listen
bursts. Levels are kept as one byte per bin: (dBm + 140) * 2, so -140 to -12.5 dBm in half-dB steps."""
from __future__ import annotations

import base64
import datetime as dt
import json
import pathlib
import sqlite3
import threading
from typing import Any, Iterable

UTC = dt.timezone.utc
SCHEMA = """
CREATE TABLE IF NOT EXISTS spectrum (
  minute TEXT NOT NULL, seg INTEGER NOT NULL, lo_hz REAL NOT NULL, step_hz REAL NOT NULL, n INTEGER NOT NULL,
  frames INTEGER NOT NULL, peak BLOB NOT NULL, mean BLOB NOT NULL, PRIMARY KEY (minute, seg)
);
CREATE TABLE IF NOT EXISTS bursts (
  id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT NOT NULL, freq_hz REAL NOT NULL, preset TEXT NOT NULL,
  modulation TEXT NOT NULL, baud REAL NOT NULL, duration_s REAL NOT NULL, handups INTEGER NOT NULL,
  rssi_max REAL NOT NULL, floor REAL, ones REAL NOT NULL, summary TEXT NOT NULL, shape TEXT, bits TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS bursts_at ON bursts(at);
"""


def iso(t: dt.datetime) -> str:
    return t.astimezone(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def parse(s: str) -> dt.datetime:
    return dt.datetime.fromisoformat(s.replace("Z", "+00:00")).astimezone(UTC)


def enc(levels: Iterable[float]) -> bytes:
    return bytes(max(0, min(255, round((v + 140) * 2))) for v in levels)


def dec(b: bytes) -> list[float]:
    return [x / 2 - 140 for x in b]


class Store:
    def __init__(self, path: pathlib.Path | str):
        self.path = pathlib.Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.path, check_same_thread=False, timeout=10)
        self.db.row_factory = sqlite3.Row
        self.lock = threading.Lock()
        with self.lock, self.db:
            self.db.execute("PRAGMA journal_mode=WAL")
            self.db.executescript(SCHEMA)

    def close(self) -> None:
        self.db.close()

    def q(self, sql: str, args: Iterable[Any] = ()) -> list[dict[str, Any]]:
        with self.lock:
            return [dict(r) for r in self.db.execute(sql, list(args)).fetchall()]

    # ------------------------------------------------ spectrum
    def put_spectrum(self, minute: dt.datetime, seg: int, lo_hz: float, step_hz: float, frames: int,
                     peak: list[float], mean: list[float]) -> None:
        with self.lock, self.db:
            self.db.execute("INSERT OR REPLACE INTO spectrum VALUES (?,?,?,?,?,?,?,?)",
                            (iso(minute.replace(second=0, microsecond=0)), seg, lo_hz, step_hz, len(peak), frames,
                             enc(peak), enc(mean)))

    def spectrum(self, frm: dt.datetime, to: dt.datetime, max_rows: int = 360) -> dict[str, Any]:
        """Per segment: rows of [time, peak levels as base64 bytes], at most max_rows, merged by max over time."""
        rows = self.q("SELECT * FROM spectrum WHERE minute>=? AND minute<? ORDER BY minute", [iso(frm), iso(to)])
        span_min = max(1, (to - frm).total_seconds() / 60)
        bucket = max(1, int(-(-span_min // max_rows)))                       # minutes per output row
        segs: dict[int, dict[str, Any]] = {}
        for r in rows:
            s = segs.setdefault(r["seg"], {"seg": r["seg"], "lo_hz": r["lo_hz"], "step_hz": r["step_hz"], "n": r["n"],
                                           "rows": {}})
            if r["n"] != s["n"] or r["lo_hz"] != s["lo_hz"] or r["step_hz"] != s["step_hz"]:
                continue                                                      # the plan changed: keep the first
            t = parse(r["minute"])
            k = int((t - frm).total_seconds() // 60 // bucket)
            cur = s["rows"].get(k)
            s["rows"][k] = bytes(map(max, cur, r["peak"])) if cur else bytes(r["peak"])
        out = []
        for s in sorted(segs.values(), key=lambda x: x["seg"]):
            out.append({"seg": s["seg"], "lo_hz": s["lo_hz"], "step_hz": s["step_hz"], "n": s["n"],
                        "rows": [[iso(frm + dt.timedelta(minutes=k * bucket)), base64.b64encode(v).decode()]
                                 for k, v in sorted(s["rows"].items())]})
        return {"bucket_min": bucket, "encoding": "byte/2-140 dBm", "segments": out}

    def spectrum_summary(self, frm: dt.datetime, to: dt.datetime) -> list[dict[str, Any]]:
        """Per segment over the window: peak per bin and the median of the per-minute means (the floor)."""
        rows = self.q("SELECT seg, lo_hz, step_hz, n, peak, mean FROM spectrum WHERE minute>=? AND minute<? "
                      "ORDER BY minute", [iso(frm), iso(to)])
        segs: dict[int, dict[str, Any]] = {}
        for r in rows:
            s = segs.setdefault(r["seg"], {"seg": r["seg"], "lo_hz": r["lo_hz"], "step_hz": r["step_hz"], "n": r["n"],
                                           "peak": None, "means": []})
            if r["n"] != s["n"]:
                continue
            s["peak"] = bytes(map(max, s["peak"], r["peak"])) if s["peak"] else bytes(r["peak"])
            s["means"].append(r["mean"])
        out = []
        for s in sorted(segs.values(), key=lambda x: x["seg"]):
            floor = [sorted(col)[len(col) // 2] for col in zip(*s["means"])] if s["means"] else []
            out.append({"seg": s["seg"], "lo_hz": s["lo_hz"], "step_hz": s["step_hz"], "n": s["n"],
                        "minutes": len(s["means"]), "peak": dec(s["peak"] or b""), "floor": dec(bytes(floor))})
        return out

    def spectrum_rows(self, frm: dt.datetime, to: dt.datetime) -> list[dict[str, Any]]:
        """Every stored minute in the window, levels decoded (for bands.find_peaks)."""
        rows = self.q("SELECT seg, lo_hz, step_hz, n, peak, mean FROM spectrum WHERE minute>=? AND minute<? "
                      "ORDER BY minute", [iso(frm), iso(to)])
        return [{**r, "peak": dec(r["peak"]), "mean": dec(r["mean"])} for r in rows]

    # ------------------------------------------------ bursts
    def add_burst(self, at: dt.datetime, freq_hz: float, preset: str, modulation: str, baud: float,
                  b: dict[str, Any]) -> int:
        with self.lock, self.db:
            cur = self.db.execute(
                "INSERT INTO bursts (at, freq_hz, preset, modulation, baud, duration_s, handups, rssi_max, floor, ones, "
                "summary, shape, bits) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (iso(at), freq_hz, preset, modulation, baud, b["duration_s"], b["handups"], b["rssi_max"], b["floor"],
                 b["ones"], b["summary"], json.dumps(b["shape"]) if b.get("shape") else None, b["bits"]))
            return int(cur.lastrowid)

    @staticmethod
    def _burst(r: dict[str, Any], bits: bool) -> dict[str, Any]:
        r = dict(r)
        r["shape"] = json.loads(r["shape"]) if r.get("shape") else None
        if not bits:
            r["bits_preview"] = (r.pop("bits") or "")[:64]
        return r

    def bursts(self, frm: dt.datetime | None, to: dt.datetime | None, preset: str = "", before: int = 0,
               limit: int = 100) -> list[dict[str, Any]]:
        where, args = ["1=1"], []
        if frm:
            where.append("at>=?"); args.append(iso(frm))                    # noqa: E702
        if to:
            where.append("at<?"); args.append(iso(to))                      # noqa: E702
        if preset:
            where.append("preset=?"); args.append(preset)                   # noqa: E702
        if before:
            where.append("id<?"); args.append(before)                       # noqa: E702
        rows = self.q(f"SELECT * FROM bursts WHERE {' AND '.join(where)} ORDER BY id DESC LIMIT ?", [*args, limit])
        return [self._burst(r, bits=False) for r in rows]

    def burst(self, bid: int) -> dict[str, Any] | None:
        rows = self.q("SELECT * FROM bursts WHERE id=?", [bid])
        return self._burst(rows[0], bits=True) if rows else None

    def burst_counts(self, since: dt.datetime) -> dict[str, int]:
        return {r["preset"]: r["n"] for r in
                self.q("SELECT preset, COUNT(*) AS n FROM bursts WHERE at>=? GROUP BY preset", [iso(since)])}

    def last_burst(self) -> dict[str, Any] | None:
        rows = self.q("SELECT * FROM bursts ORDER BY id DESC LIMIT 1")
        return self._burst(rows[0], bits=False) if rows else None

    # ------------------------------------------------ retention
    def prune(self, now: dt.datetime, spectrum_days: int, bursts_days: int) -> dict[str, int]:
        with self.lock, self.db:
            a = self.db.execute("DELETE FROM spectrum WHERE minute<?",
                                [iso(now - dt.timedelta(days=spectrum_days))]).rowcount
            b = self.db.execute("DELETE FROM bursts WHERE at<?", [iso(now - dt.timedelta(days=bursts_days))]).rowcount
        return {"spectrum": a, "bursts": b}
