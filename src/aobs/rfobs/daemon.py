"""The RF observatory: reads the receiver feeds into its database, runs the periodic discovery checks and retention,
and answers its API. It opens no radio and holds no lease (see ingest.py)."""

from __future__ import annotations

import datetime as dt
import logging
import signal
import threading
from typing import Any

from . import climate, discovery
from .config import Settings
from .control import ControlServer
from .ingest import FeedReader
from .store import Store

LOG = logging.getLogger("aobs.rfobs")
UTC = dt.timezone.utc


def housekeeping(st: Store, now: dt.datetime) -> dict[str, Any]:
    made = discovery.check(st, now)
    try:
        rolled = climate.roll_up(st, now)                  # before the prune: it reads the day's packets
        if rolled:
            LOG.info("long-term record: rolled up %s", ", ".join(rolled))
    except Exception:  # noqa: BLE001 - the record can catch up next time; retention must still run
        LOG.exception("long-term roll-up failed")
    pruned = st.prune(now)
    pruned["climate"] = climate.prune(st, now)
    size = st.size()
    if size["bytes"] > st.s.max_db_mb * 1e6:                 # over budget: third-party packets go first
        keep = now - dt.timedelta(hours=6)
        pruned["over_budget"] = st.purge_packets(keep, owned=False)
        LOG.warning("database %.0f MB over max_db_mb %.0f: third-party packets older than 6 h removed (%s)",
                    size["bytes"] / 1e6, st.s.max_db_mb, pruned["over_budget"])
    if any(pruned.values()):
        LOG.info("retention: %s", {k: v for k, v in pruned.items() if v})
    return {"discoveries": made, "pruned": pruned}


def main(s: Settings) -> int:
    from ..piratewatch.lease import read_token
    st = Store(s.db_path, s)
    token = read_token(s.broker_token_file)
    readers = [FeedReader(st, f) for f in s.feeds]
    for r in readers:
        r.start()
    control = ControlServer(st, token, s.control_port)
    control.start()
    stopping = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stopping.set())
    signal.signal(signal.SIGINT, lambda *_: stopping.set())
    LOG.info("RF observatory: %s feed(s), API 127.0.0.1:%s, database %s", len(readers), control.port, s.db_path)
    tick = 0
    while not stopping.wait(60):
        tick += 1
        try:
            now = dt.datetime.now(UTC)
            if tick % 10 == 1:
                housekeeping(st, now)
            else:
                discovery.check(st, now)
        except Exception:  # noqa: BLE001 - keep running; the next minute tries again
            LOG.exception("housekeeping failed")
    for r in readers:
        r.stop()
    control.stop()
    st.close()
    return 0
