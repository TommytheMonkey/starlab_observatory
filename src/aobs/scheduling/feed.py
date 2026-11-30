"""The notifications that only the Slack integration used to send, now written to the notification feed
(sched_notifications, GET /v1/notifications) like every other notification:

  decoded    a decode attempt that produced output (data: recording, attempt, the image files, for the Archive)
  upcoming   a booked recording starting within upcoming_notice_minutes (default 15), said once per recording
  receiver   a receiver that stops being seen on USB, then again when it is back (data.connected)
  stranded   recordings booked on a removed or disabled receiver, said once per recording
  storage    a storage disk below 1.5 x the reserve kept free, at most every 6 h

Which of these become phone alerts is the Starlab Brain's choice (it forwards receiver, stranded and storage);
Settings → Notifications can switch any of them off. Quiet jobs (signal-path tests) are never announced, except an
ISS SSTV decode. Cursors live in <data>/run/feed-state.json; on the first start they are set to "now", so no history
is replayed.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import os
import pathlib
import threading
import time
from typing import Any

from sqlalchemy import and_, select

from ..db.schema import artifacts, proc_attempts, sched_jobs

LOG = logging.getLogger("aobs.feed")
STORAGE_REPEAT_S = 6 * 3600
# what the removed Slack integration left on disk; deleted once on start
SLACK_LEFTOVERS = (("secrets", "slack.json"), ("data", "run/slack-state.json"))


def _quiet(spec: Any) -> bool:
    return bool(((spec or {}).get("metadata") or {}).get("quiet"))


def remove_slack_leftovers(config: Any) -> list[str]:
    removed = []
    for base, rel in SLACK_LEFTOVERS:
        try:
            root = config.secrets_dir if base == "secrets" else config.data_root
            path = pathlib.Path(root) / rel
            path.unlink()
            removed.append(str(path))
        except FileNotFoundError:
            continue
        except (OSError, KeyError, TypeError) as exc:
            LOG.warning("could not remove the old Slack file %s/%s: %s", base, rel, exc)
    if removed:
        LOG.warning("removed what the old Slack integration left behind: %s", ", ".join(removed))
    return removed


class FeedWatch:
    def __init__(self, s: Any):
        self.s = s
        self.state_path = s.config.data_root / "run" / "feed-state.json"
        self._present: dict[str, bool] = {}
        self._storage_warned_at = 0.0
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    # ------------------------------------------------------------ lifecycle
    def start(self, interval_s: float = 20) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._init_state()

        def loop() -> None:
            while not self._stop.wait(interval_s):
                self.tick()
        self._thread = threading.Thread(target=loop, name="feed-watch", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _init_state(self) -> None:
        st = self._state()
        if st.get("decode_at") is None:
            st.update(decode_at=self.s.clock().isoformat(), announced=[])
            self._save(st)

    def _state(self) -> dict[str, Any]:
        try:
            return json.loads(self.state_path.read_text())
        except (OSError, ValueError):
            return {}

    def _save(self, st: dict[str, Any]) -> None:
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.state_path.with_name(".feed-state.json.tmp")
        tmp.write_text(json.dumps(st))
        os.replace(tmp, self.state_path)

    def tick(self) -> list[str]:
        """One pass over every source. Returns the texts written to the feed (for tests)."""
        out: list[str] = []
        st = self._state()
        for fn in (self._decoded, self._upcoming, self._receivers, self._stranded, self._storage):
            try:
                out += fn(st)
            except Exception:  # noqa: BLE001 - one source failing must not stop the others
                LOG.exception("notification feed: %s failed", fn.__name__)
        self._save(st)
        return out

    def _notify(self, kind: str, job_id: str | None, text: str, data: dict[str, Any]) -> None:
        with self.s.engine.begin() as conn:
            self.s.notify(conn, kind, job_id, text, data)

    # ------------------------------------------------------------ sources
    def _decoded(self, st: dict[str, Any]) -> list[str]:
        since = dt.datetime.fromisoformat(st.get("decode_at") or self.s.clock().isoformat())
        with self.s.engine.connect() as conn:
            rows = conn.execute(select(proc_attempts, sched_jobs.c.target, sched_jobs.c.receiver_id, sched_jobs.c.spec)
                                .select_from(proc_attempts.join(sched_jobs, sched_jobs.c.job_id == proc_attempts.c.recording_id))
                                .where(and_(proc_attempts.c.kind == "decode", proc_attempts.c.status == "completed",
                                            proc_attempts.c.finished_at > since))
                                .order_by(proc_attempts.c.finished_at).limit(20)).mappings().all()
        out = []
        for r in rows:
            st["decode_at"] = r["finished_at"].isoformat()
            ins = (r["result"] or {}).get("inputs") or []
            if not any(i.get("decoded") for i in ins):
                continue
            sstv = any(i.get("decoder") == "sstv" for i in ins)
            aprs = any(i.get("decoder") == "aprs" for i in ins)
            iss_sstv = sstv and str(r["target"] or "").upper().startswith("ISS")   # always said, even from a quiet job
            if _quiet(r["spec"]) and not iss_sstv:
                continue
            frames = sum(int(i.get("cadu_frames") or 0) for i in ins)
            what = (f"{sum(int(i.get('images') or 0) for i in ins)} SSTV image(s)" if sstv else
                    f"{sum(int(i.get('packets') or 0) for i in ins)} APRS packet(s) from "
                    f"{len({s for i in ins for s in i.get('stations') or []})} station(s)" if aprs else f"{frames} frames")
            with self.s.engine.connect() as conn:
                imgs = conn.execute(select(artifacts.c.artifact_id, artifacts.c.path, artifacts.c.label).where(and_(
                    artifacts.c.attempt_id == r["attempt_id"], artifacts.c.kind == "image",
                    artifacts.c.deleted_at.is_(None)))).all()
            images = [{"artifact_id": i.artifact_id, "path": i.path, "label": i.label or ""} for i in imgs
                      if "(blank)" not in (i.label or "")]
            text = f"{r['target'] or r['recording_id']} decoded on {r['receiver_id']}: {what} ({r['recording_id']})"
            self._notify("decoded", None if iss_sstv else r["recording_id"], text,
                         {"recording_id": r["recording_id"], "attempt_id": r["attempt_id"],
                          "receiver_id": r["receiver_id"], "target": r["target"],
                          "decoder": "sstv" if sstv else "aprs" if aprs else "satdump",
                          "frames": frames, "images": images})
            out.append(text)
        return out

    def _upcoming(self, st: dict[str, Any]) -> list[str]:
        now = self.s.clock()
        lead = dt.timedelta(minutes=float(self.s.settings.get("upcoming_notice_minutes", 15)))
        done = set(st.get("announced") or [])
        out = []
        for j in self.s.jobs(status=["scheduled"], start=now, end=now + lead, limit=50):
            if j["job_id"] in done or _quiet(j.get("spec")) or not j.get("executes", True):
                continue
            start = dt.datetime.fromisoformat(j["record_start"])
            if start < now:
                continue
            mins = max(0, round((start - now).total_seconds() / 60))
            meta = (j.get("spec") or {}).get("metadata") or {}
            el = f", max {meta['max_elevation_deg']:.0f}°" if meta.get("max_elevation_deg") is not None else ""
            text = f"{j['target'] or j['job_name']} in {mins} min on {j['receiver_id']}{el} ({j['job_id']})"
            self._notify("upcoming", j["job_id"], text, {"record_start": j["record_start"],
                                                         "receiver_id": j["receiver_id"], "source": j.get("source")})
            out.append(text)
            done.add(j["job_id"])
        st["announced"] = sorted(done)[-500:]
        return out

    def _receivers(self, st: dict[str, Any]) -> list[str]:
        out = []
        for rx in list(self.s.receivers.values()):
            if getattr(rx, "simulated", False):
                continue
            try:
                here = self.s.presence(rx).connected
            except Exception:  # noqa: BLE001
                continue
            if here is None:                    # can't tell right now (remote host, SDRplay mid-recording): no change
                continue
            before = self._present.get(rx.id)
            self._present[rx.id] = here
            if before is None or before == here:
                continue                        # the first look only learns the state
            text = (f"{rx.id} is plugged in again." if here else       # unplugged is normal; the brain alerts
                    f"{rx.id} is unplugged (no longer seen on {rx.host or 'local'}).")   # only if a recording needs it
            self._notify("receiver", None, text, {"receiver_id": rx.id, "connected": here})
            out.append(text)
        return out

    def _stranded(self, st: dict[str, Any]) -> list[str]:
        """Recordings left on a removed or disabled receiver: said once per recording, with what to do."""
        from .reassign import WAITING
        now = self.s.clock()
        jobs = [j for j in self.s.jobs(status=list(WAITING), start=now, limit=1000)
                if j["receiver_id"] not in self.s.receivers and j["source"] != "legacy" and not _quiet(j["spec"])]
        told = set(st.get("stranded") or [])
        new = [j for j in jobs if j["job_id"] not in told]
        st["stranded"] = sorted({j["job_id"] for j in jobs})      # forget recordings that were dealt with
        if not new:
            return []
        by: dict[str, list[str]] = {}
        for j in new:
            by.setdefault(j["receiver_id"], []).append(j["target"] or j["job_name"])
        text = ("; ".join(f"{rid} was removed but has {len(n)} recording(s) booked ({', '.join(n[:5])}"
                          f"{', …' if len(n) > 5 else ''})" for rid, n in sorted(by.items()))
                + ". They won't record until they're moved: open the station page and press Choose a receiver.")
        self._notify("stranded", None, text[:2000], {"receivers": sorted(by), "job_ids": [j["job_id"] for j in new]})
        return [text]

    def _storage(self, st: dict[str, Any]) -> list[str]:
        if self._storage_warned_at and time.monotonic() - self._storage_warned_at < STORAGE_REPEAT_S:
            return []
        from .archive import storage_usage
        reserve = float(self.s.settings.get("reserve_free_gib", 64)) * 1024**3
        low = [d for d in storage_usage(self.s)["disks"] if d["free_bytes"] < 1.5 * reserve]
        if not low:
            return []
        d = low[0]
        text = (f"Storage low: {d['free_bytes'] / 1e9:.0f} GB free on the disk holding {', '.join(d['folders'])} "
                f"(Starlab keeps {reserve / 1024**3:.0f} GiB free and refuses recordings below that). "
                "Review Recordings → Storage & retention.")
        self._notify("storage", None, text, {"free_bytes": d["free_bytes"], "folders": d["folders"],
                                             "reserve_bytes": reserve})
        self._storage_warned_at = time.monotonic()
        return [text]
