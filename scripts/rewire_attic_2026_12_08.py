"""Rewire the attic in Starlab's RF layout (2026-12-08): OBS-R09 straight to the discone, ANTSW-01 and the 2 m M2
Eggbeater to the parts bin.

Run as the starlab user, reading this file from stdin (starlab can't read /home/tommy):

  plan (read-only, Starlab may keep running):
    sudo -u starlab env STARLAB_CONFIG=/etc/starlab/starlab.toml /opt/starlab/venv/bin/python - \\
        < scripts/rewire_attic_2026_12_08.py
  apply (Starlab stopped; the broker reads the switch setting and the layout only at start):
    ... python - --apply --fm-bandstop no --lana-supply connected < scripts/rewire_attic_2026_12_08.py

What --apply changes, each as a new version (both are append-only, so the old ones stay restorable):
  Settings > Integrations: "Receiver the antenna switch feeds" and "Antenna switch board address" cleared, so the
    broker drives no switch and never calls antswitch.local (--keep-switch-url keeps the address).
  RF layout:
    - OBS-R09's chain: discone > LaNA [> FM bandstop with --fm-bandstop yes];
    - ANTSW-01: in no chain, every port emptied (parts bin), a dated note;
    - the M2 Eggbeater 135-150: off the switch, in no chain (parts bin), a dated note;
    - the LaNA: power "external" (its own supply; the RF log turns R09's bias tee off before every start), supply
      as --lana-supply says;
    - OBS-R09's lane notes and its inventory notes: lines about the dongle-swap test dropped, the permanent role added.
It refuses to take a part out of another receiver's chain (say R07's LaNA) unless that part is named with --discone /
--lana / --fm and --take is given.
"""
from __future__ import annotations

import argparse
import copy
import json
import re
import sys

from sqlalchemy import select

from aobs.config import load_config
from aobs.db import make_engine
from aobs.db.schema import inv_receivers, rf_layouts, sched_jobs
from aobs.scheduling.rflayout import SWITCH_ID

R09 = "OBS-R09"
AUTHOR = "rewire_attic_2026_12_08.py (owner)"
R09_NOTE = ("Permanent rtl_433 receiver of the Starlab RF log (starlab-rf-log.service, BlueWatch's RF log): discone > "
            "Nooelec LaNA > R09, wired directly since 2026-12-08 (ANTSW-01 bypassed). The RF log keeps R09's bias tee "
            "off; the LaNA has its own power.")
STALE = re.compile(r"swap|5\s*[-–]\s*7 days", re.I)


def where(layout: dict, cid: str) -> str:
    for rid, r in layout["receivers"].items():
        if cid in (r.get("chain") or []):
            return f"chain of {rid}"
    for sid, c in layout["components"].items():
        if c.get("kind") == "switch":
            for port, aid in (c.get("ports") or {}).items():
                if aid == cid:
                    return f"{sid} port {port}"
    return "parts bin"


def owners(layout: dict, cid: str) -> list[str]:
    return [rid for rid, r in layout["receivers"].items() if cid in (r.get("chain") or [])]


def find(layout: dict, kind: str, pattern: str, given: str | None, label: str) -> tuple[str | None, str]:
    comps = layout["components"]
    if given:
        return (given, "named on the command line") if given in comps else (None, f"no part {given!r}")
    rx = re.compile(pattern, re.I)
    hits = [cid for cid, c in comps.items() if c.get("kind") == kind and
            rx.search(" ".join(str(c.get(k) or "") for k in ("id", "name", "model", "description")))]
    on_r09 = [h for h in hits if R09 in owners(layout, h)]
    if len(on_r09) == 1:
        return on_r09[0], "in R09's chain now"
    if len(hits) == 1:
        return hits[0], "the only match"
    return None, (f"no {label} part found" if not hits else f"{len(hits)} {label} parts match ({', '.join(hits)}): "
                  f"name one with --{label.split()[0].lower()}")


def clean_notes(old: str) -> str:
    kept = [ln for ln in (old or "").splitlines() if ln.strip() and not STALE.search(ln)]
    return "\n".join([R09_NOTE, *kept])[:2000]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--fm-bandstop", choices=("yes", "no"))
    ap.add_argument("--lana-supply", choices=("connected", "missing", "unknown"))
    ap.add_argument("--discone"), ap.add_argument("--lana"), ap.add_argument("--fm"), ap.add_argument("--eggbeater")
    ap.add_argument("--take", action="store_true", help="allow taking a named part out of another receiver's chain")
    ap.add_argument("--keep-switch-url", action="store_true")
    a = ap.parse_args()
    config = load_config(None)
    engine = make_engine(config.database_url)
    with engine.connect() as conn:
        row = conn.execute(select(rf_layouts).order_by(rf_layouts.c.version.desc()).limit(1)).mappings().first()
        inv = conn.execute(select(inv_receivers)).mappings().all()
        jobs = conn.execute(select(sched_jobs.c.job_id, sched_jobs.c.status, sched_jobs.c.record_start,
                                   sched_jobs.c.spec).where(sched_jobs.c.receiver_id == R09)
                            .where(sched_jobs.c.status.in_(("scheduled", "preparing", "recording")))).all()
    layout = row["layout"]
    comps, lanes = layout["components"], layout["receivers"]
    print(f"RF layout version {row['version']} ({row['created_at']}, {row['author']}): {len(comps)} parts, "
          f"{len(lanes)} receivers\n")
    print("Parts:")
    for cid, c in sorted(comps.items(), key=lambda kv: (kv[1].get("kind", ""), kv[0])):
        pw = c.get("power", "none") + (f"/{c.get('supply')}" if c.get("power") == "external" else "")
        extra = f" ports={c.get('ports')}" if c.get("kind") == "switch" else ""
        print(f"  {cid:28} {c.get('kind', ''):10} {c.get('name', '')[:40]:40} power={pw:18} {where(layout, cid)}{extra}")
    print("\nReceiver chains:")
    for rid, r in sorted(lanes.items()):
        print(f"  {rid:10} {' > '.join(r.get('chain') or []) or '(empty)'}"
              + (f"   feed={r['feed']}" if r.get("feed") else ""))
    print(f"\n{R09} lane notes: {json.dumps(lanes.get(R09, {}).get('notes', ''))}")
    for gp in lanes.get(R09, {}).get("gain_profiles") or []:
        print(f"{R09} gain profile {gp.get('name')!r}: antenna={gp.get('antenna')!r} mode={gp.get('gain_mode')} "
              f"gain_db={gp.get('gain_db')} default={bool(gp.get('default'))}")
    for r in inv:
        notes = (r["config"] or {}).get("notes", "")
        if r["id"] == R09 or STALE.search(notes or "") or STALE.search(r["name"] or ""):
            print(f"inventory {r['id']} ({r['origin']}, rev {r['revision']}) name={r['name']!r} notes={json.dumps(notes)}")

    sw_toml = config.raw.get("antenna_switch") or {}
    raw_rx = (config.raw.get("scheduler") or {}).get("receivers") or {}
    toml_switched = [rid for rid, v in raw_rx.items() if (v or {}).get("antenna") == SWITCH_ID]
    from aobs.settings.store import SettingsStore
    ss = SettingsStore(engine)
    integ = ss.current("integrations")
    print(f"\nSwitch receiver: Settings={(integ or {}).get('data', {}).get('antenna_switch_receiver')!r} "
          f"url={(integ or {}).get('data', {}).get('antenna_switch_url')!r}; starlab.toml [antenna_switch]={sw_toml}; "
          f"toml receivers with antenna=ANTSW-01: {toml_switched or 'none'}")
    if jobs:
        print(f"\nActive/future jobs on {R09}:")
        for j in jobs:
            print(f"  {j.job_id} {j.status} {j.record_start} antenna={(j.spec or {}).get('antenna')!r}")

    disc, why_d = find(layout, "antenna", r"discone", a.discone, "discone antenna")
    lana, why_l = find(layout, "amplifier", r"lana", a.lana, "lana amplifier")
    fm, why_f = find(layout, "filter", r"fm.*(band.?stop|notch)|bandstop", a.fm, "fm bandstop filter")
    egg, why_e = find(layout, "antenna", r"eggbeater.*(135|144)|EB144", a.eggbeater, "eggbeater antenna")
    print(f"\nResolved: discone={disc} ({why_d}); LaNA={lana} ({why_l}); FM bandstop={fm} ({why_f}); "
          f"M2 Eggbeater 2 m={egg} ({why_e}); switch={SWITCH_ID if SWITCH_ID in comps else 'MISSING'}")
    problems = []
    for cid, label in ((disc, "discone"), (lana, "LaNA"), (egg, "M2 Eggbeater")):
        if cid is None:
            problems.append(f"could not tell which part is the {label}")
    use_fm = a.fm_bandstop == "yes"
    if use_fm and fm is None:
        problems.append("could not tell which part is the FM bandstop")
    for cid in filter(None, (disc, lana, fm if use_fm else None)):
        others = [r for r in owners(layout, cid) if r != R09]
        if others:
            msg = f"{cid} is in the chain of {', '.join(others)}"
            if a.take:
                print(f"note: {msg}; --take moves it to {R09}")
            else:
                problems.append(msg + ": if that is a different physical part, add it as its own part on the RF "
                                "page first; if it really moved, name it and add --take")
    if toml_switched:
        problems.append(f"starlab.toml declares {toml_switched} with antenna = \"ANTSW-01\"; remove that line first "
                        "(the Settings value can't override it)")
    new_chain = [c for c in (disc, lana, fm if use_fm else None) if c]
    print(f"\nPlanned {R09} chain: {' > '.join(new_chain)}  (FM bandstop: "
          f"{'in' if use_fm else 'out' if a.fm_bandstop == 'no' else 'NOT DECIDED: pass --fm-bandstop yes|no'})")
    for p in problems:
        print(f"PROBLEM: {p}")
    if not a.apply:
        print("\nplan only: nothing changed")
        return 1 if problems else 0
    if problems or a.fm_bandstop is None or a.lana_supply is None:
        print("not applied: fix the problems above; --fm-bandstop and --lana-supply are required", file=sys.stderr)
        return 1
    from aobs.cli import _broker_running
    if _broker_running():
        print("the broker is running; stop Starlab first (sudo systemctl stop starlab)", file=sys.stderr)
        return 1

    # 1. Settings: the switch feeds nobody (and, unless kept, Starlab forgets its address)
    data = dict(integ["data"]) if integ else {}
    data["antenna_switch_receiver"] = None
    if not a.keep_switch_url:
        data["antenna_switch_url"] = None
    out = ss.save("integrations", data, integ["version"] if integ else None, AUTHOR,
                  "ANTSW-01 out of service: R09 wired directly to the discone", config=config)
    print(f"settings integrations: {out}")

    # 2. The layout, validated against a scheduler that now sees no switch receiver
    from aobs.scheduling.rflayout import RfLayout, validate
    from aobs.scheduling.store import Scheduler
    s = Scheduler(config, engine)
    rf = RfLayout(s)
    cur = rf.load()
    lay = copy.deepcopy(cur["layout"])
    cs, rs = lay["components"], lay["receivers"]
    # the FM bandstop moves only when it goes into R09's chain or comes out of it (R07 has one of its own)
    moved = {SWITCH_ID, egg, disc, lana} | ({fm} if fm and (use_fm or R09 in owners(lay, fm)) else set())
    for rid, r in rs.items():
        r["chain"] = [c for c in r.get("chain") or [] if c not in moved]
    rs[R09]["chain"] = new_chain
    if SWITCH_ID in cs:
        cs[SWITCH_ID]["ports"] = {n: None for n in (cs[SWITCH_ID].get("ports") or {})}
        cs[SWITCH_ID]["notes"] = (cs[SWITCH_ID].get("notes", "") + "\n2026-12-08: out of service, in the parts bin "
                                  "(R09 wired directly to the discone; the M2 Eggbeater 135-150 came off port 1).").strip()
    cs[egg]["notes"] = (cs[egg].get("notes", "") + "\n2026-12-08: off ANTSW-01, in the parts bin; next: the NESDR "
                        "SMArTee XTR (OBS-R11) through the 2 m bandpass, for ISS SSTV 145.800 and APRS 144.390.").strip()
    cs[lana]["power"], cs[lana]["supply"] = "external", a.lana_supply
    rs[R09]["notes"] = clean_notes(rs[R09].get("notes", ""))
    # Gain profiles: with no switch, a profile can't name a switch-port antenna. The discone's profiles become R09's
    # own (no antenna, same gain); profiles for any other antenna (the 2 m Eggbeater) go with it.
    profiles = []
    for gp in rs[R09].get("gain_profiles") or []:
        if gp.get("antenna") in (None, "", disc):
            gp = {k: v for k, v in gp.items() if k != "antenna"}
            profiles.append(gp)
            print(f"gain profile {gp.get('name')!r}: kept as R09's own (gain {gp.get('gain_db')} dB, {gp.get('gain_mode')})")
        else:
            print(f"gain profile {gp.get('name')!r} dropped (it was for {gp.get('antenna')})")
    if sum(1 for gp in profiles if gp.get("default")) > 1:          # one default per receiver without a switch
        first = True
        for gp in profiles:
            if gp.get("default"):
                gp["default"], first = first, False
    rs[R09]["gain_profiles"] = profiles
    norm, errors, warns = validate(lay, s)
    print(json.dumps({"layout_version": cur["version"], "errors": errors, "warnings": warns}, indent=2))
    if errors:
        print("layout NOT saved (the settings change above stays; restore it on the Settings page if needed)",
              file=sys.stderr)
        return 1
    new = rf._insert(norm, AUTHOR, f"{R09}: {' > '.join(new_chain)}; ANTSW-01 and {egg} to the parts bin")
    print(f"saved layout version {new['version']}")
    check = RfLayout(Scheduler(config, engine)).load()          # what the broker will load at start
    _, cerr, _ = validate(check["layout"], s)
    print(f"check: the latest layout is v{check['version']} and "
          + ("validates" if not cerr else f"does NOT validate: {cerr}"))

    # 3. R09's inventory notes (a web-added receiver; a toml one keeps its notes in the file)
    row = next((r for r in inv if r["id"] == R09), None)
    if row is not None and row["origin"] == "ui":
        old = (row["config"] or {}).get("notes", "")
        if STALE.search(old or "") or not old:
            s.inventory.update(R09, {"notes": clean_notes(old)}, row["revision"], AUTHOR)
            print(f"inventory {R09} notes updated")
    elif row is not None:
        print(f"inventory {R09} comes from starlab.toml; its notes there are unchanged")
    return 0


if __name__ == "__main__":
    sys.exit(main())
