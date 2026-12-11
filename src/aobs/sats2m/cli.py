"""python -m aobs.sats2m run | status | passes | packets [HOURS] | on | off | status-check
(SATS2M_CONFIG for the settings)"""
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


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m aobs.sats2m", description=__doc__)
    ap.add_argument("--config")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("run")
    sub.add_parser("status")
    sub.add_parser("passes")
    p = sub.add_parser("packets")
    p.add_argument("hours", nargs="?", type=float, default=24)
    sub.add_parser("on")
    sub.add_parser("off")
    sub.add_parser("status-check", help="fetch SatNOGS DB / AMSAT status now and print each target's verdict")
    args = ap.parse_args(argv)
    s = load(args.config)
    if args.cmd == "run":
        from .daemon import main as run
        logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
        return run(s)
    if args.cmd == "status-check":
        from . import status
        from .targets import TARGETS
        out = {k: {x: v.get(x) for x in ("ok", "why", "amsat", "error")} for k, v in status.refresh(s, TARGETS).items()}
    elif args.cmd == "status":
        out = _api(s, "/v1/sats2m")
    elif args.cmd == "passes":
        out = _api(s, "/v1/sats2m/passes")
    elif args.cmd == "packets":
        out = _api(s, f"/v1/sats2m/packets?hours={args.hours:g}")
    else:
        out = _api(s, f"/v1/sats2m/{args.cmd}", {})
    print(json.dumps(out, indent=2))
    return 1 if isinstance(out.get("error"), int) else 0          # an HTTP error from the watch


if __name__ == "__main__":
    sys.exit(main())
