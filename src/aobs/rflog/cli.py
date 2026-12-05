"""python -m aobs.rflog run | status | owner rflog|piratewatch|none | antenna 1|2   (RFLOG_CONFIG for the settings)"""
from __future__ import annotations

import argparse
import json
import logging
import sys
import urllib.error
import urllib.request

from ..piratewatch.lease import read_token
from .config import load


def _api(s, method: str, path: str, body: dict | None = None) -> dict:
    req = urllib.request.Request(f"http://127.0.0.1:{s.control_port}{path}", method=method,
                                 data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Authorization": f"Bearer {read_token(s.broker_token_file)}",
                                          "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as exc:
        return {"error": exc.code, **json.loads(exc.read() or b"{}")}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m aobs.rflog", description=__doc__)
    ap.add_argument("--config")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("run")
    sub.add_parser("status")
    o = sub.add_parser("owner")
    o.add_argument("owner", choices=["rflog", "piratewatch", "none"])
    a = sub.add_parser("antenna")
    a.add_argument("port", type=int, choices=[1, 2])
    g = sub.add_parser("gain", help='"auto" or tuner gain in dB (0-49.6)')
    g.add_argument("gain")
    args = ap.parse_args(argv)
    s = load(args.config)
    if args.cmd == "run":
        from .daemon import main as run
        logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
        return run(s)
    if args.cmd == "status":
        out = _api(s, "GET", "/v1/rflog")
    elif args.cmd == "owner":
        out = _api(s, "POST", "/v1/rflog/owner", {"owner": args.owner})
    elif args.cmd == "gain":
        out = _api(s, "POST", "/v1/rflog/gain", {"gain": args.gain})
    else:
        out = _api(s, "POST", "/v1/rflog/antenna", {"port": args.port})
    print(json.dumps(out, indent=2))
    return 1 if "error" in out else 0


if __name__ == "__main__":
    sys.exit(main())
