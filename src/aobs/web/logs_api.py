"""Service logs (System › Logs): Starlab's own units on this computer, read from the systemd journal. Read-only.

    GET /v1/logs/units             the Starlab units this page can show, and the brain's address (its units' logs
                                   come from the brain API on monkeybrain, which the page asks directly)
    GET /v1/logs?unit=starlab&unit=...&level=warning&since=2026-11-30T10:00&until=...&grep=text&limit=300
                                   the newest matching lines (oldest first) and a cursor
    GET /v1/logs?...&after=<cursor>  lines after that cursor (live tail)

Only units named starlab*.service can be asked for: journalctl gets one -u per allowed unit and never anything
from the request as a raw argument. The service reads the journal through the systemd-journal group (install.sh adds
it), so this needs no root and no sudo.
"""

from __future__ import annotations

import datetime as dt
import json
import pathlib
import re
import subprocess
from typing import Any, Callable

from fastapi import Depends, FastAPI, Query
from fastapi.responses import Response

from ..coordination.broker import BrokerError

UNIT_RE = re.compile(r"^starlab[A-Za-z0-9@._-]{0,60}\.service$")
CURSOR_RE = re.compile(r"^s=[0-9a-f]{32};i=[0-9a-f]+(;[a-z]=[0-9a-f]+){0,6}$")   # journald cursor
# journald priorities: 0 emerg .. 7 debug. Starlab logs JSON lines with their own level, which wins.
LEVELS = {"critical": 2, "fatal": 2, "error": 3, "warning": 4, "warn": 4, "notice": 5, "info": 6, "debug": 7}
SCRIPT = pathlib.Path(__file__).resolve().parent / "logs.js"
TEXT_LEVEL = re.compile(r"^(?:\S+ \S+ )?(CRITICAL|FATAL|ERROR|WARNING|WARN|NOTICE|INFO|DEBUG)\b")
SCAN = 5000                       # lines read from the journal per request, before the level/text filter


def units(run: Callable[..., Any] | None = None) -> list[str]:
    run = run or subprocess.run
    r = run(["systemctl", "list-unit-files", "--type=service", "--no-legend", "--no-pager", "starlab*"],
            capture_output=True, text=True, timeout=15)
    found = {line.split()[0] for line in r.stdout.splitlines() if line.strip()}
    return sorted(u for u in found if UNIT_RE.match(u)) or ["starlab.service"]


def _when(v: str | None) -> str | None:
    if not v:
        return None
    try:
        t = dt.datetime.fromisoformat(v.replace("Z", "+00:00"))
    except ValueError:
        raise BrokerError(f"bad time {v!r} (use ISO 8601, e.g. 2026-11-30T10:00)", 400) from None
    if t.tzinfo is None:                                   # a local time from the page's time inputs
        t = t.astimezone()
    return t.astimezone(dt.timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


def entry(raw: dict[str, Any]) -> dict[str, Any]:
    msg = raw.get("MESSAGE", "")
    if isinstance(msg, list):                              # journald sends non-UTF-8 messages as byte arrays
        msg = bytes(msg).decode(errors="replace")
    prio = int(raw.get("PRIORITY", 6))
    text, level = str(msg), None
    if text.startswith("{"):
        try:
            j = json.loads(text)
            level = str(j.get("level", "")).lower() or None
            extra = {k: v for k, v in j.items() if k not in ("ts", "level", "logger", "msg")}
            text = " ".join(filter(None, [j.get("logger"), str(j.get("msg", "")),
                                          " ".join(f"{k}={json.dumps(v)}" for k, v in extra.items())]))
        except (ValueError, AttributeError):
            pass
    else:                                                  # Python logging text: "2026-11-30 12:14:09,954 WARNING ..."
        m = TEXT_LEVEL.match(text)
        level = m.group(1).lower() if m else None
    if level in LEVELS:
        prio = min(prio, LEVELS[level])
    unit = raw.get("_SYSTEMD_UNIT") or raw.get("SYSLOG_IDENTIFIER") or ""
    return {"t": int(raw.get("__REALTIME_TIMESTAMP", 0)) / 1e6, "unit": unit, "prio": prio, "msg": text,
            "cursor": raw.get("__CURSOR", "")}


def read(allowed: list[str], want: list[str], level: int, since: str | None, until: str | None, grep: str,
         after: str | None, limit: int, run: Callable[..., Any] | None = None) -> dict[str, Any]:
    run = run or subprocess.run
    chosen = [u for u in (want or allowed) if u in allowed]
    if not chosen:
        raise BrokerError("no such unit", 400)
    cmd = ["journalctl", "--no-pager", "-o", "json", "--output-fields=MESSAGE,PRIORITY,_SYSTEMD_UNIT,SYSLOG_IDENTIFIER"]
    for u in chosen:
        cmd += ["-u", u]
    if after:
        if not CURSOR_RE.match(after):
            raise BrokerError("bad cursor", 400)
        cmd += ["--after-cursor", after]
    else:
        cmd += ["-n", str(SCAN)]
        if since:
            cmd += ["--since", since]
        if until:
            cmd += ["--until", until]
    r = run(cmd, capture_output=True, text=True, timeout=30)
    if r.returncode not in (0, 1) and not r.stdout:
        raise BrokerError(f"journalctl: {r.stderr.strip()[:300] or r.returncode}", 502)
    rows, last = [], after
    needle = grep.lower()
    for line in r.stdout.splitlines():
        try:
            e = entry(json.loads(line))
        except ValueError:
            continue
        last = e["cursor"] or last
        if e["prio"] <= level and (not needle or needle in e["msg"].lower() or needle in e["unit"].lower()):
            rows.append(e)
    note = None
    if "No journal files were opened due to insufficient permissions" in r.stderr or ("ermission" in r.stderr and not rows):
        note = "Starlab can't read the journal yet: it needs the systemd-journal group (install.sh --upgrade adds it)."
    return {"entries": rows[-limit:], "cursor": last, "units": chosen, "truncated": len(rows) > limit, "note": note}


def register(app: FastAPI, ui_auth: Callable[..., str], brain_url: Callable[[], str]) -> None:
    @app.get("/ui/logs.js")
    def logs_script() -> Response:                   # read per request, like the pages
        return Response(SCRIPT.read_text(), media_type="text/javascript", headers={"Cache-Control": "no-store"})

    @app.get("/v1/logs/units")
    def log_units(who: str = Depends(ui_auth)) -> dict[str, Any]:
        return {"units": units(), "brain_url": brain_url() or None}

    @app.get("/v1/logs")
    def logs(unit: list[str] = Query(default=[]), level: str = "info", since: str | None = None,
             until: str | None = None, grep: str = "", after: str | None = None, limit: int = 300,
             who: str = Depends(ui_auth)) -> dict[str, Any]:
        lv = LEVELS.get(level.lower(), 7) if not level.isdigit() else max(0, min(int(level), 7))
        return read(units(), unit, lv, _when(since), _when(until), grep[:200], after, max(1, min(limit, 2000)))
