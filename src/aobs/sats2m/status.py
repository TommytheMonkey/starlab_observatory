"""Is a target worth recording? SatNOGS DB (the satellite's status and its transmitter's) and AMSAT's status reports,
fetched once a day (GET only: nothing about the station is sent) and cached in <data_dir>/status.json.

A target is skipped when SatNOGS DB says the satellite is dead / re-entered, or that the transmitter on its downlink
is not alive; or when AMSAT has at least AMSAT_MIN_REPORTS reports for it in 30 days and none says heard. When the
lookups fail the last good verdict stands; with none at all the target is recorded (better a silent recording than a
missed pass).
"""
from __future__ import annotations

import datetime as dt
import json
import logging
import pathlib
import urllib.parse
import urllib.request
from typing import Any, Callable

from .targets import Target

LOG = logging.getLogger("aobs.sats2m.status")
UTC = dt.timezone.utc
AMSAT_MIN_REPORTS = 5
AMSAT_PAGES = 30                  # 100 reports a page; 30 days of all satellites is ~15 pages
HEARD = {"heard", "telemetry only", "crew active"}
Fetch = Callable[[str], Any]


def http_json(url: str) -> Any:
    req = urllib.request.Request(url, headers={"User-Agent": "starlab-2m-sats (receive-only)",
                                               "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read())


def satnogs(base: str, t: Target, fetch: Fetch) -> dict[str, Any]:
    sat = fetch(f"{base}/satellites/?" + urllib.parse.urlencode({"norad_cat_id": t.norad, "format": "json"}))
    txs = fetch(f"{base}/transmitters/?" + urllib.parse.urlencode({"satellite__norad_cat_id": t.norad, "format": "json"}))
    state = str((sat[0] if sat else {}).get("status") or "unknown").lower()
    hz = t.primary_hz

    def off(x: dict[str, Any]) -> int:                     # 0 inside a transponder's range (AO-7 B: 145.925-975)
        lo = int(x["downlink_low"])
        hi = int(x.get("downlink_high") or lo)
        return 0 if lo <= hz <= hi else min(abs(hz - lo), abs(hz - hi))
    near = [x for x in txs or [] if x.get("downlink_low") and off(x) <= 10_000]
    tx = min(near, key=off) if near else None
    return {"satellite": state, "transmitter": (None if tx is None else
                                                {"description": str(tx.get("description") or "")[:120],
                                                 "alive": bool(tx.get("alive")), "status": tx.get("status"),
                                                 "downlink_hz": tx.get("downlink_low")})}


def amsat_reports(url: str, fetch: Fetch, hours: int = 720) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    nxt: str | None = f"{url}?" + urllib.parse.urlencode({"hours": hours, "limit": 100})
    for _ in range(AMSAT_PAGES):
        if not nxt:
            break
        doc = fetch(nxt)
        out += [r for r in doc.get("data") or [] if isinstance(r, dict)]
        nxt = (doc.get("links") or {}).get("next")
        if nxt and not str(nxt).startswith(url):
            break                                    # only ever follow AMSAT's own paging links
    return out


def amsat_summary(t: Target, reports: list[dict[str, Any]]) -> dict[str, Any]:
    mine = [r for r in reports if r.get("name") in t.amsat]
    heard = [r for r in mine if str(r.get("report") or "").lower() in HEARD]
    last = max((str(r.get("reported_time") or "") for r in heard), default=None)
    return {"reports": len(mine), "heard": len(heard), "last_heard": last}


def verdict(t: Target, sn: dict[str, Any] | None, am: dict[str, Any] | None) -> dict[str, Any]:
    if sn:
        if sn["satellite"] in ("dead", "re-entered", "decayed"):
            return {"ok": False, "why": f"SatNOGS DB: {t.name} is {sn['satellite']}"}
        tx = sn.get("transmitter")
        if tx is not None and not tx["alive"]:
            return {"ok": False, "why": f"SatNOGS DB: the {t.primary_hz / 1e6:.3f} MHz transmitter is not alive"}
    if am and am["reports"] >= AMSAT_MIN_REPORTS and am["heard"] == 0:
        return {"ok": False, "why": f"AMSAT: {am['reports']} reports in 30 days, none heard"}
    return {"ok": True, "why": ""}


def refresh(s: Any, targets: tuple[Target, ...], fetch: Fetch = http_json,
            now: Callable[[], dt.datetime] = lambda: dt.datetime.now(UTC)) -> dict[str, Any]:
    """Fetch, decide, write status.json; returns {key: {ok, why, satnogs, amsat, checked_at, error?}}."""
    path = pathlib.Path(s.path("status.json"))
    try:
        old = json.loads(path.read_text())
    except (OSError, ValueError):
        old = {}
    try:
        reports: list[dict[str, Any]] | None = amsat_reports(s.amsat_status_url, fetch)
        am_err = ""
    except Exception as exc:                                    # noqa: BLE001
        reports, am_err = None, f"AMSAT status: {exc}"
    out: dict[str, Any] = {}
    for t in targets:
        prev = old.get(t.key) or {}
        try:
            sn = satnogs(s.satnogs_db_url, t, fetch)
            err = am_err
        except Exception as exc:                                # noqa: BLE001
            sn, err = prev.get("satnogs"), f"SatNOGS DB: {exc}"
        am = amsat_summary(t, reports) if reports is not None else prev.get("amsat")
        v = verdict(t, sn, am)
        out[t.key] = {**v, "satnogs": sn, "amsat": am, "checked_at": now().isoformat(), "error": err or None}
        if err:
            LOG.warning("%s: %s", t.key, err)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(out, indent=2))
    tmp.replace(path)
    return out


def cached(s: Any) -> dict[str, Any]:
    try:
        return json.loads(pathlib.Path(s.path("status.json")).read_text())
    except (OSError, ValueError):
        return {}
