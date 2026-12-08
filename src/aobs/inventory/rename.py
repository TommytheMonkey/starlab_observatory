"""Renaming a web-added receiver's ID everywhere Starlab names it (starlab receiver-rename).

A receiver added in the web UI keeps the ID it was given there. When that ID and the name the rest of the station uses
drift apart (OBS-R08 was added for the dongle whose EEPROM serial, broker name and SSTV watcher all say OBS-R05), the
pages show both. This moves every reference to the new ID in one transaction, with Starlab stopped:

  * the inventory row (readiness evidence is bound to the hardware, not the ID, so it carries over) and its events;
  * receiver columns of bookings, recordings, tests, presets, sessions, scans and passes, and receiver IDs inside
    their JSON (job specs, test requests and paths, automation rules);
  * the RF layout: a new version with the receiver's lane under the new ID (older versions stay as they were);
  * settings documents that name it: a new version of each.

Job names and files on disk keep the name they were made with. History tables (rule versions, layout versions,
settings versions) are not rewritten. Nothing is written unless `apply`.
"""

from __future__ import annotations

from typing import Any, Callable

from sqlalchemy import Engine, func, select

from ..db.schema import (inv_events, inv_receivers, metadata, rf_layouts, rf_test_presets, rf_tests, rx_sessions,
                         sched_jobs, sched_reservations, sched_rules, settings_docs)
from ..timeutil import utc_now
from .store import ID_RE, InventoryError

RECEIVER_COLUMNS = ("receiver", "receiver_id", "hardwired_receiver")
# JSON columns that hold receiver IDs (current state, not history)
JSON_COLUMNS = ((sched_jobs, "spec"), (sched_jobs, "execution"), (rf_tests, "request"), (rf_tests, "rf_path"),
                (rf_tests, "result"), (rf_test_presets, "params"), (sched_rules, "data"))


def replace_id(doc: Any, old: str, new: str) -> Any:
    """`doc` with every string (and dict key) exactly equal to `old` replaced by `new`."""
    if isinstance(doc, dict):
        return {(new if k == old else k): replace_id(v, old, new) for k, v in doc.items()}
    if isinstance(doc, list):
        return [replace_id(v, old, new) for v in doc]
    return new if doc == old else doc


def _pk(t: Any) -> list[Any]:
    return list(t.primary_key.columns)


def rename_receiver(engine: Engine, old: str, new: str, actor: str, *, apply: bool, merge: bool = False,
                    clock: Callable[[], Any] = utc_now) -> dict[str, Any]:
    if not ID_RE.match(new):
        raise InventoryError("receiver ID: 2-32 letters, digits, - or _, starting with a letter or digit", 400)
    if old == new:
        raise InventoryError(f"{old} is already called {new}", 400)
    now = clock()
    with engine.begin() as conn:
        row = conn.execute(select(inv_receivers).where(inv_receivers.c.id == old)).mappings().first()
        if row is None:
            raise InventoryError(f"no receiver {old}", 404)
        row = dict(row)
        if row["origin"] == "toml":
            raise InventoryError(f"{old} is configured in observatory.toml; rename it there")
        if conn.execute(select(inv_receivers.c.id).where(inv_receivers.c.id == new)).first():
            raise InventoryError(f"there is already a receiver {new}")
        busy = [r.job_id for r in conn.execute(select(sched_jobs.c.job_id).where(
            sched_jobs.c.receiver_id == old, sched_jobs.c.status.in_(("preparing", "recording"))))]
        busy += [r.session_id for r in conn.execute(select(rx_sessions.c.session_id).where(
            rx_sessions.c.receiver_id == old, rx_sessions.c.status.in_(("starting", "running", "ending"))))]
        busy += [r.job_id for r in conn.execute(select(sched_reservations.c.job_id).where(
            sched_reservations.c.receiver_id == old))]
        if busy:
            raise InventoryError(f"{old} is in use ({', '.join(busy)}); wait until it is idle")

        # every receiver column of every table: rows naming the old ID, and any already naming the new one
        rows: dict[str, int] = {}
        taken: dict[str, int] = {}
        for t in metadata.sorted_tables:
            if t is inv_receivers:
                continue
            for col in (c for c in t.columns if c.name in RECEIVER_COLUMNS):
                key = f"{t.name}.{col.name}"
                n = conn.execute(select(func.count()).select_from(t).where(col == old)).scalar() or 0
                if n:
                    rows[key] = n
                m = conn.execute(select(func.count()).select_from(t).where(col == new)).scalar() or 0
                if m and t is not inv_events:
                    taken[key] = m
        # records left by a deleted receiver that had the new ID would join this one's
        if taken and apply and not merge:
            raise InventoryError(f"{new} already names other records ({taken}); if they are this same device's "
                                 "(merge them into its history), run again with --merge")

        json_rows: dict[str, list[tuple[Any, Any]]] = {}
        for t, name in JSON_COLUMNS:
            col = t.c[name]
            hits = []
            for r in conn.execute(select(*_pk(t), col).where(col.is_not(None))):
                doc = r[-1]
                fixed = replace_id(doc, old, new)
                if fixed != doc:
                    hits.append((tuple(r[:-1]), fixed))
            if hits:
                json_rows[f"{t.name}.{name}"] = hits

        layout = conn.execute(select(rf_layouts.c.version, rf_layouts.c.layout)
                              .order_by(rf_layouts.c.version.desc()).limit(1)).first()
        new_layout = replace_id(layout.layout, old, new) if layout is not None else None
        layout_changes = layout is not None and new_layout != layout.layout

        docs = []
        latest = select(settings_docs.c.doc, func.max(settings_docs.c.version).label("v")).group_by(settings_docs.c.doc)
        for d in conn.execute(latest).all():
            data = conn.execute(select(settings_docs.c.data).where(
                settings_docs.c.doc == d.doc, settings_docs.c.version == d.v)).scalar()
            fixed = replace_id(data, old, new)
            if fixed != data:
                docs.append((d.doc, d.v, fixed))

        name = new if row["name"] == old else row["name"]
        out = {"receiver": old, "new_id": new, "name": name, "serial": row["serial"], "rows": rows,
               "json": {k: len(v) for k, v in json_rows.items()},
               "rf_layout": {"version": layout.version, "changes": layout_changes} if layout is not None else None,
               "settings_docs": [d for d, _, _ in docs], "merged_with_existing": taken, "applied": apply}
        if not apply:
            return out

        cfg = dict(row["config"] or {})
        cfg["former_ids"] = sorted({*cfg.get("former_ids", []), old})
        conn.execute(inv_receivers.update().where(inv_receivers.c.id == old).values(
            id=new, name=name, config=cfg, revision=row["revision"] + 1, updated_by=actor, updated_at=now))
        for t in metadata.sorted_tables:
            if t is inv_receivers:
                continue
            for col in (c for c in t.columns if c.name in RECEIVER_COLUMNS):
                conn.execute(t.update().where(col == old).values({col.name: new}))
        for key, hits in json_rows.items():
            tname, cname = key.split(".")
            t = metadata.tables[tname]
            for pk, fixed in hits:
                conn.execute(t.update().where(*[c == v for c, v in zip(_pk(t), pk)]).values({cname: fixed}))
        if layout_changes:
            conn.execute(rf_layouts.insert().values(version=layout.version + 1, layout=new_layout, author=actor,
                                                    note=f"receiver {old} renamed {new}", created_at=now))
            out["rf_layout"]["new_version"] = layout.version + 1
        for doc, v, fixed in docs:
            conn.execute(settings_docs.insert().values(doc=doc, version=v + 1, data=fixed, author=actor,
                                                       note=f"receiver {old} renamed {new}", created_at=now))
        conn.execute(inv_events.insert().values(receiver_id=new, at=now, actor=actor[:128], action="renamed",
                                                detail={"from": old, "to": new, "rows": rows,
                                                        "json": out["json"]}))
    return out
