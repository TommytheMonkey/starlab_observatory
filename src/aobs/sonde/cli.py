"""python -m aobs.sonde run | status | flights [DAY] | start [MINUTES] | stop | basemap [--radius-nm N]
| rematch [SERIAL ...] [--dry-run]   (SONDE_CONFIG for the settings)"""
from __future__ import annotations

import argparse
import json
import logging
import sys
import urllib.error
import urllib.request

from ..piratewatch.lease import read_token
from .config import load


def _api(s, path: str, body: dict | None = None) -> dict:
    req = urllib.request.Request(f"http://127.0.0.1:{s.control_port}{path}", method="POST" if body is not None else "GET",
                                 data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Authorization": f"Bearer {read_token(s.broker_token_file)}",
                                          "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as exc:
        return {"error": exc.code, **json.loads(exc.read() or b"{}")}


def rematch(s, serials: list[str], dry_run: bool, find=None) -> int:
    """Each flight's site from SondeHub's archive; only a flight SondeHub (or its track) names is changed. Safe while
    the watch runs: it writes only the site columns of flights, one row at a time."""
    from . import sites
    from .store import Store
    store = Store(s.path("sonde.sqlite3"))
    find = find or (lambda serial: sites.rematch(serial, s.sondehub_url))
    if serials:
        flights = [store.by_serial(x) or {"serial": x, "missing": True} for x in serials]
    else:
        flights = [f for f in store.flights(limit=1_000_000) if f.get("site_source") != "sondehub"]
    bad = 0
    for fl in sorted(flights, key=lambda f: f.get("first_heard") or ""):
        serial, was = fl["serial"], f"{fl.get('site') or '-'} ({fl.get('site_source') or 'none'})"
        if fl.get("missing"):
            print(f"{serial:16} not in the sonde database"); bad += 1
            continue
        try:
            site, source = find(serial)
        except Exception as exc:                                          # noqa: BLE001
            print(f"{serial:16} {was:22} -> SondeHub failed: {exc}"); bad += 1
            continue
        if not source:
            print(f"{serial:16} {was:22} -> SondeHub says nothing; kept")
            continue
        print(f"{serial:16} {was:22} -> {site['code']} ({source})" + (" [dry run]" if dry_run else ""))
        if not dry_run:
            store.set_site(serial, site["code"], source, sites.now_iso())
    return 1 if bad else 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m aobs.sonde", description=__doc__)
    ap.add_argument("--config")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("run")
    sub.add_parser("status")
    f = sub.add_parser("flights", help="the flights of a day (UTC, default today)")
    f.add_argument("day", nargs="?", default="")
    st = sub.add_parser("start", help="scan now for MINUTES (default 120), regardless of the windows")
    st.add_argument("minutes", nargs="?", type=float, default=120)
    sub.add_parser("stop", help="stop until the end of the current window")
    b = sub.add_parser("basemap", help="build the outline map once (the Aircraft Tracker's, wider)")
    b.add_argument("--radius-nm", type=float, default=350)
    b.add_argument("--cache", default="~/.cache/starlab/basemap-src")
    rm = sub.add_parser("rematch", help="name flights' launch sites from SondeHub's archive of each sonde "
                                        "(default: every flight SondeHub hasn't named yet); read-only GETs")
    rm.add_argument("serials", nargs="*")
    rm.add_argument("--dry-run", action="store_true", help="say what would change, change nothing")
    args = ap.parse_args(argv)
    s = load(args.config)
    if args.cmd == "rematch":
        return rematch(s, args.serials, args.dry_run)
    if args.cmd == "basemap":
        if not 10 <= args.radius_nm <= 500:
            ap.error("--radius-nm must be 10-500")
        from ..adsb.basemap import main as build
        return build(s, args.radius_nm, args.cache)
    if args.cmd == "run":
        from .daemon import main as run
        logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
        return run(s)
    if args.cmd == "status":
        out = _api(s, "/v1/sonde")
    elif args.cmd == "flights":
        out = _api(s, "/v1/sonde/flights" + (f"?day={args.day}" if args.day else ""))
    elif args.cmd == "start":
        out = _api(s, "/v1/sonde/start", {"minutes": args.minutes})
    else:
        out = _api(s, "/v1/sonde/stop", {})
    print(json.dumps(out, indent=2))
    return 1 if "error" in out else 0


if __name__ == "__main__":
    sys.exit(main())
