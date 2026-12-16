"""Is a target worth recording? SatNOGS DB (the satellite's status and its transmitter's) and AMSAT's status reports,
fetched once a day (GET only: nothing about the station is sent) and cached in <data_dir>/status.json.

A target is skipped when SatNOGS DB says the satellite is dead / re-entered, or that the transmitter on its downlink
is not alive; or when AMSAT has at least AMSAT_MIN_REPORTS reports for it in 30 days and none says heard. When the
lookups fail the last good verdict stands; with none at all the target is recorded (better a silent recording than a
missed pass).

SatNOGS Network (network.satnogs.org, GET only) says whether anyone actually heard the target on our downlink:
  - the gate (targets.gate "evidence"): an observation in the last evidence_hours that is vetted good, has a
    with-signal waterfall, or decoded data, on a transmitter within 10 kHz of one of our downlinks (inside a
    transponder's range). Fetched with the daily refresh into status.json[key]["evidence"].
  - the outcome of each of our passes (harvest): the same, within outcome_window_h of the pass, cached per target per
    UTC day in satnogs-passes.json.
Its filter is norad_cat_id (satellite__norad_cat_id is ignored), pages come through the Link header, and the API
throttles after ~18 pages an hour: every lookup reads at most satnogs_pages pages.
"""
from __future__ import annotations

import datetime as dt
import json
import logging
import pathlib
import re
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
PageFetch = Callable[[str], tuple[Any, "str | None"]]          # url -> (JSON, the Link header's rel="next" or None)
NEXT = re.compile(r'<([^>]+)>\s*;\s*rel="?next"?')


def http_json(url: str) -> Any:
    req = urllib.request.Request(url, headers={"User-Agent": "starlab-2m-sats (receive-only)",
                                               "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read())


def http_page(url: str) -> tuple[Any, str | None]:
    req = urllib.request.Request(url, headers={"User-Agent": "starlab-2m-sats (receive-only)",
                                               "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        m = NEXT.search(r.headers.get("Link") or "")
        return json.loads(r.read()), (m[1] if m else None)


def _t(v: Any) -> dt.datetime | None:
    if not v:
        return None
    t = dt.datetime.fromisoformat(str(v).replace("Z", "+00:00"))
    return t if t.tzinfo else t.replace(tzinfo=UTC)


def _z(t: dt.datetime) -> str:
    return t.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def observations(base: str, norad: int, start: dt.datetime, end: dt.datetime, fetch: PageFetch,
                 pages: int) -> tuple[list[dict[str, Any]], bool]:
    """SatNOGS Network observations of one satellite between start and end: (observations, complete?)."""
    url: str | None = f"{base}/observations/?" + urllib.parse.urlencode(
        {"format": "json", "norad_cat_id": int(norad), "start": _z(start), "end": _z(end)})
    out: list[dict[str, Any]] = []
    for _ in range(pages):
        if not url:
            return out, True
        doc, url = fetch(url)
        out += [o for o in (doc if isinstance(doc, list) else doc.get("results") or []) if isinstance(o, dict)]
        if url and not url.startswith(base):
            return out, False                               # only ever follow SatNOGS's own paging links
    return out, not url


def on_our_downlink(t: Target, o: dict[str, Any]) -> bool:
    lo = o.get("transmitter_downlink_low")
    if not lo:
        return False
    lo, hi = int(lo), int(o.get("transmitter_downlink_high") or lo)
    return any((lo <= d["hz"] <= hi) or min(abs(d["hz"] - lo), abs(d["hz"] - hi)) <= 10_000 for d in t.dls())


def heard(o: dict[str, Any]) -> bool:
    return (str(o.get("status") or "").lower() == "good" or str(o.get("waterfall_status") or "").lower() == "with-signal"
            or bool(o.get("demoddata")))


def summarize(t: Target, obs: list[dict[str, Any]], start: dt.datetime, end: dt.datetime) -> dict[str, Any]:
    """Observations -> {observations (on our downlink, in the span), heard, last_heard, ids (a few heard ones)}."""
    mine = [o for o in obs if on_our_downlink(t, o) and (e := _t(o.get("end") or o.get("start"))) is not None
            and start <= e and (_t(o.get("start")) or e) <= end]
    yes = sorted((o for o in mine if heard(o)), key=lambda o: str(o.get("start")), reverse=True)
    return {"observations": len(mine), "heard": len(yes), "last_heard": yes[0].get("start") if yes else None,
            "ids": [o.get("id") for o in yes[:5]]}


def evidence(s: Any, t: Target, fetch: PageFetch, now: dt.datetime) -> dict[str, Any]:
    start = now - dt.timedelta(hours=float(s.evidence_hours))
    obs, complete = observations(s.satnogs_network_url, t.norad, start, now, fetch, int(s.satnogs_pages))
    return {**summarize(t, obs, start, now), "hours": float(s.evidence_hours), "complete": complete,
            "checked_at": now.isoformat()}


def evidence_ok(t: Target, ev: dict[str, Any] | None) -> bool | None:
    """True: heard lately. False: looked, nobody heard it. None: never looked (lookups failed)."""
    if not ev or ev.get("heard") is None:
        return None
    return ev["heard"] > 0


def pass_evidence(s: Any, t: Target, aos: dt.datetime, los: dt.datetime, fetch: PageFetch,
                  now: dt.datetime) -> dict[str, Any] | None:
    """Did anyone on SatNOGS hear the target within outcome_window_h of our pass? Cached per target per UTC day of the
    pass (re-read when the day's cached lookup ends before the window does). None when the lookup failed."""
    w = dt.timedelta(hours=float(s.outcome_window_h))
    a, b = aos - w, min(los + w, now)
    path = pathlib.Path(s.path("satnogs-passes.json"))
    try:
        cache = json.loads(path.read_text())
    except (OSError, ValueError):
        cache = {}
    key = f"{t.key}:{aos.astimezone(UTC):%Y-%m-%d}"
    ent = cache.get(key)
    if not ent or (_t(ent.get("start")) or now) > a or (_t(ent.get("end")) or a) < b:
        day = aos.astimezone(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
        start, end = min(a, day - w), min(now, day + dt.timedelta(days=1) + w)
        try:
            obs, complete = observations(s.satnogs_network_url, t.norad, start, end, fetch, int(s.satnogs_pages))
        except Exception as exc:                                    # noqa: BLE001
            LOG.warning("%s: SatNOGS Network lookup for %s failed: %s", t.key, key, exc)
            return None
        keep = ("id", "start", "end", "status", "waterfall_status", "transmitter_downlink_low",
                "transmitter_downlink_high")
        ent = {"start": start.isoformat(), "end": end.isoformat(), "complete": complete,
               "obs": [{**{k: o.get(k) for k in keep}, "demoddata": bool(o.get("demoddata"))} for o in obs]}
        cache = {k: v for k, v in cache.items() if k.split(":")[-1] >= f"{now - dt.timedelta(days=14):%Y-%m-%d}"}
        cache[key] = ent
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(cache))
        tmp.replace(path)
    return {**summarize(t, ent["obs"], a, b), "complete": ent.get("complete", True)}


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
            now: Callable[[], dt.datetime] = lambda: dt.datetime.now(UTC),
            page_fetch: PageFetch | None = None) -> dict[str, Any]:
    """Fetch, decide, write status.json; returns {key: {ok, why, satnogs, amsat, evidence, checked_at, error?}}.
    evidence (SatNOGS Network) only for the targets whose gate needs it, and only with page_fetch."""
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
        ev = prev.get("evidence")
        if page_fetch is not None and "evidence" in t.gate:
            try:
                ev = evidence(s, t, page_fetch, now())
            except Exception as exc:                            # noqa: BLE001
                err = "; ".join(x for x in (err, f"SatNOGS Network: {exc}") if x)
        v = verdict(t, sn, am)
        out[t.key] = {**v, "satnogs": sn, "amsat": am, "evidence": ev, "checked_at": now().isoformat(),
                      "error": err or None}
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
