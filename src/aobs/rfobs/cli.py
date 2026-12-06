"""python -m aobs.rfobs run | status | backfill FILE | prune   (RFOBS_CONFIG for the settings)

  backfill FILE   load decodes into the database: rtl_433 JSON lines (a capture: rtl_433 -F json ... > FILE), or
                  BlueWatch's RF log export (GET 127.0.0.1:8755/api/rf-log?limit=1000 > FILE). Each decode keeps
                  its own time. Note BlueWatch's export has meter readings already removed.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import logging
import pathlib
import sys
import urllib.error
import urllib.request

from .config import load

UTC = dt.timezone.utc


def _api(s, path: str) -> dict:
    from ..piratewatch.lease import read_token
    req = urllib.request.Request(f"http://127.0.0.1:{s.control_port}{path}",
                                 headers={"Authorization": f"Bearer {read_token(s.broker_token_file)}"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as exc:
        return {"error": exc.code, **json.loads(exc.read() or b"{}")}
    except OSError as exc:
        return {"error": str(exc)}


def records(path: pathlib.Path) -> list[tuple[dict, dt.datetime | None, str | None]]:
    """(decode, time, receiver) from a JSON-lines capture or a BlueWatch /api/rf-log export, oldest first."""
    text = path.read_text()
    out = []
    if text.lstrip().startswith("["):
        for e in json.loads(text):
            raw = e.get("raw") if isinstance(e, dict) else None
            if isinstance(raw, dict) and raw.get("model"):
                out.append((raw, _t(e.get("timestamp") or raw.get("time")), None))
    else:
        for line in text.splitlines():
            try:
                d = json.loads(line)
            except ValueError:
                continue
            if isinstance(d, dict) and d.get("model"):
                out.append((d, _t(d.get("time")), None))
    out.sort(key=lambda x: x[1] or dt.datetime.min.replace(tzinfo=UTC))
    return out


def _t(v) -> dt.datetime | None:
    if not v:
        return None
    try:
        t = dt.datetime.fromisoformat(str(v).replace("Z", "+00:00").replace(" ", "T"))
    except ValueError:
        return None
    return t if t.tzinfo else t.replace(tzinfo=UTC)


def backfill(s, path: pathlib.Path, receiver: str) -> dict:
    from . import discovery
    from .store import Store
    st = Store(s.db_path, s)
    st.receiver_update(receiver)
    n = skipped = 0
    for data, at, _ in records(path):
        at = at or dt.datetime.now(UTC)
        r = st.ingest(data, receiver, at)
        if r:
            discovery.on_ingest(st, r, at)
            n += 1
        else:
            skipped += 1
    st.close()
    return {"stored": n, "skipped": skipped, "database": str(s.db_path)}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m aobs.rfobs", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("run")
    sub.add_parser("status")
    sub.add_parser("prune")
    b = sub.add_parser("backfill")
    b.add_argument("file", type=pathlib.Path)
    b.add_argument("--receiver", default="OBS-R09")
    args = ap.parse_args(argv)
    s = load(args.config)
    if args.cmd == "run":
        from .daemon import main as run
        logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
        return run(s)
    if args.cmd == "backfill":
        out = backfill(s, args.file, args.receiver)
    elif args.cmd == "prune":
        from .daemon import housekeeping
        from .store import Store
        st = Store(s.db_path, s)
        out = housekeeping(st, dt.datetime.now(UTC))
        st.close()
    else:
        out = _api(s, "/v1/rfobs/receivers")
    print(json.dumps(out, indent=2, default=str))
    return 1 if "error" in out else 0


if __name__ == "__main__":
    sys.exit(main())
