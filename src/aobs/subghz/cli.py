"""python -m aobs.subghz run | status | mode both|monitor|listen|off | listen PRESET [--squelch DB] | probe
(SUBGHZ_CONFIG for the settings)"""
from __future__ import annotations

import argparse
import json
import logging
import sys
import urllib.error
import urllib.request

from .config import MODES, PRESETS, load


def _api(s, method: str, path: str, body: dict | None = None) -> dict:
    from ..piratewatch.lease import read_token
    req = urllib.request.Request(f"http://127.0.0.1:{s.control_port}{path}", method=method,
                                 data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Authorization": f"Bearer {read_token(s.broker_token_file)}",
                                          "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as exc:
        return {"error": exc.code, **json.loads(exc.read() or b"{}")}


def probe(s) -> dict:
    """Open the dongle directly (the service must be off or stopped), read what it is, sweep 424-463 MHz once."""
    from .cc1111 import Dongle
    from .config import segment_plan
    d = Dongle(s.serial)
    d.open()
    try:
        lo, step, n = segment_plan([424.0, 463.0, 160])
        base, step = d.sweep_start(lo, step, n)
        f = d.sweep_frame(3.0) or []
        d.sweep_stop()
        srt = sorted(f)
        return {"serial": d.serial, "firmware": d.build, "part": f"0x{d.partnum:02x}", "pa_table": d.peek(0xDF27, 8).hex(),
                "sweep_424_463": {"floor_dbm": srt[len(srt) // 2] if srt else None, "max_dbm": max(f) if f else None,
                                  "max_at_mhz": round((base + f.index(max(f)) * step) / 1e6, 3) if f else None}}
    finally:
        d.close()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m aobs.subghz", description=__doc__)
    ap.add_argument("--config")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("run")
    sub.add_parser("status")
    sub.add_parser("probe", help="talk to the dongle directly (stop the service first)")
    m = sub.add_parser("mode")
    m.add_argument("mode", choices=MODES)
    li = sub.add_parser("listen")
    li.add_argument("preset", choices=sorted(PRESETS))
    li.add_argument("--squelch", type=float)
    args = ap.parse_args(argv)
    s = load(args.config)
    if args.cmd == "run":
        from .daemon import main as run
        logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
        return run(s)
    if args.cmd == "probe":
        out = probe(s)
    elif args.cmd == "status":
        out = _api(s, "GET", "/v1/subghz")
    elif args.cmd == "mode":
        out = _api(s, "POST", "/v1/subghz/mode", {"mode": args.mode})
    else:
        body: dict = {"preset": args.preset}
        if args.squelch is not None:
            body["squelch_db"] = args.squelch
        out = _api(s, "POST", "/v1/subghz/listen", body)
    print(json.dumps(out, indent=2))
    return 1 if "error" in out else 0


if __name__ == "__main__":
    sys.exit(main())
