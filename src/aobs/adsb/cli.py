"""python -m aobs.adsb run | status | report [MINUTES] | basemap [--radius-nm N]   (ADSB_CONFIG for the settings)"""
from __future__ import annotations

import argparse
import json
import logging
import sys
import urllib.error
import urllib.request

from ..piratewatch.lease import read_token
from .config import load


def _api(s, path: str) -> dict:
    req = urllib.request.Request(f"http://127.0.0.1:{s.control_port}{path}",
                                 headers={"Authorization": f"Bearer {read_token(s.broker_token_file)}"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as exc:
        return {"error": exc.code, **json.loads(exc.read() or b"{}")}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m aobs.adsb", description=__doc__)
    ap.add_argument("--config")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("run")
    sub.add_parser("status")
    r = sub.add_parser("report", help="messages/s, aircraft and max range over the last MINUTES (default 30)")
    r.add_argument("minutes", nargs="?", type=float, default=30)
    b = sub.add_parser("basemap", help="build the Aircraft Tracker's outline map once (downloads public-domain data)")
    b.add_argument("--radius-nm", type=float, default=320)
    b.add_argument("--cache", default="~/.cache/starlab/basemap-src")
    args = ap.parse_args(argv)
    s = load(args.config)
    if args.cmd == "basemap":
        if not 10 <= args.radius_nm <= 500:
            ap.error("--radius-nm must be 10-500")
        from .basemap import main as build
        return build(s, args.radius_nm, args.cache)
    if args.cmd == "run":
        from .daemon import main as run
        logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
        return run(s)
    out = _api(s, "/v1/adsb" if args.cmd == "status" else f"/v1/adsb/report?minutes={args.minutes:g}")
    print(json.dumps(out, indent=2))
    return 1 if "error" in out else 0


if __name__ == "__main__":
    sys.exit(main())
