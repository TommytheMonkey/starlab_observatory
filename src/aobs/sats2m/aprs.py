"""The idle job: rtl_fm on 144.390 MHz into Direwolf, receive only.

Direwolf's configuration has no MYCALL, no PTT, no beacons, no digipeating, no IGSERVER (APRS-IS) and its network
ports off (AGWPORT 0, KISSPORT 0): it can neither transmit nor send anything anywhere. Decoded packets go to its daily
CSV log (-l), which the watch reads into its store. rtl_fm opens R05 by serial, never with -T (bias tee stays off).
"""
from __future__ import annotations

import csv
import io
import pathlib
from typing import Any

FORBIDDEN = ("MYCALL", "PTT", "PBEACON", "OBEACON", "TBEACON", "CBEACON", "IBEACON", "DIGIPEAT", "IGSERVER",
             "IGLOGIN", "IGTXVIA", "IGFILTER", "SATGATE", "FILTER", "CDIGIPEAT", "TTPOINT", "TTVIA")
CONF = """\
# 2m Sats watch: receive only (written at every start; see aobs.sats2m.aprs)
ADEVICE stdin null
ACHANNELS 1
CHANNEL 0
MODEM 1200
AGWPORT 0
KISSPORT 0
"""


def conf_text() -> str:
    return CONF


def rtl_fm_argv(s: Any) -> list[str]:
    return [s.rtl_fm, "-d", s.receiver, "-f", str(int(s.aprs_hz)), "-M", "fm", "-s", str(int(s.aprs_audio_rate)),
            "-g", f"{float(s.gain_db):g}", "-p", str(int(s.ppm)), "-"]


def direwolf_argv(s: Any, conf: pathlib.Path, logdir: pathlib.Path) -> list[str]:
    return [s.direwolf, "-c", str(conf), "-r", str(int(s.aprs_audio_rate)), "-t", "0", "-q", "hd", "-l", str(logdir), "-"]


COLUMNS = ("chan", "utime", "isotime", "source", "heard", "level", "error", "dti", "name", "symbol", "latitude",
           "longitude", "speed", "course", "altitude", "frequency", "offset", "tone", "system", "status", "telemetry",
           "comment")


def _f(v: str) -> float | None:
    try:
        return float(v) if v not in ("", None) else None
    except ValueError:
        return None


def parse_log(text: str) -> list[dict[str, Any]]:
    """Direwolf -l CSV rows -> packets (the header line is skipped wherever it appears)."""
    out = []
    for row in csv.reader(io.StringIO(text)):
        if len(row) < len(COLUMNS) or row[0] == "chan":
            continue
        r = dict(zip(COLUMNS, row[:len(COLUMNS)]))
        out.append({"t": r["isotime"], "source": r["source"][:16], "heard": r["heard"][:16], "dti": r["dti"][:1],
                    "name": r["name"], "symbol": r["symbol"][:2], "lat": _f(r["latitude"]), "lon": _f(r["longitude"]),
                    "comment": r["comment"], "status": r["status"], "telemetry": r["telemetry"],
                    "level": r["level"][:24]})
    return out


class LogTail:
    """Reads new rows from Direwolf's daily log files (YYYY-MM-DD.log) since the last call."""

    def __init__(self, logdir: pathlib.Path, from_end: bool = True):
        """from_end: rows already in the logs were stored before a restart (Direwolf only runs under the watch)."""
        self.dir = logdir
        self.pos: dict[str, int] = {}
        if from_end:
            for p in self.dir.glob("????-??-??.log"):
                try:
                    self.pos[p.name] = p.stat().st_size
                except OSError:
                    pass

    def read(self) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for p in sorted(self.dir.glob("????-??-??.log"))[-2:]:
            start = self.pos.get(p.name, 0)
            try:
                with p.open("rb") as fh:
                    fh.seek(start)
                    data = fh.read()
            except OSError:
                continue
            end = data.rfind(b"\n") + 1                       # only whole lines; the rest is read next time
            if end:
                self.pos[p.name] = start + end
                out += parse_log(data[:end].decode(errors="replace"))
        return out
