"""R05 changes hands (setup-sats2m.sh): text edits of two TOML files, each checked by parsing before and after so
nothing but the one intended thing changes.

  sstv FILE [RX]     drop RX's (OBS-R05) [[sstvwatch.watchers]] block from sstvwatch.toml; every other watcher (R10)
                     and setting stays exactly as it was. Prints the new text to stdout.
  adsb FILE [RX]     in starlab.toml, blank [legacy] adsb_serial if it names RX: the broker then never pauses the old
                     observatory-adsb unit for a lease on RX (that unit is masked; ADS-B runs on R01 under its own
                     lease). Prints the new text, or exits 3 when there is nothing to change.
"""
from __future__ import annotations

import re
import sys
import tomllib
from typing import Any

HEADER = re.compile(r"^\s*\[\[?\s*[A-Za-z0-9_.]+\s*\]\]?\s*(#.*)?$")


def drop_watcher(text: str, receiver: str) -> str:
    before = tomllib.loads(text)
    watchers = (before.get("sstvwatch") or {}).get("watchers") or []
    if not any(w.get("receiver") == receiver for w in watchers):
        raise ValueError(f"no [[sstvwatch.watchers]] for {receiver}")
    lines = text.splitlines(keepends=True)
    out: list[str] = []
    i = 0
    while i < len(lines):
        if lines[i].strip() == "[[sstvwatch.watchers]]":
            j = i + 1
            while j < len(lines) and not HEADER.match(lines[j]):
                j += 1
            block = "".join(lines[i:j])
            if re.search(rf'^\s*receiver\s*=\s*"{re.escape(receiver)}"', block, re.M):
                # the comment lines right above the block describe it: they go too
                while out and out[-1].lstrip().startswith("#"):
                    out.pop()
                # keep the blank line(s) and comments that start the next section
                tail = lines[i:j]
                k = len(tail)
                while k > 1 and (tail[k - 1].strip() == "" or tail[k - 1].lstrip().startswith("#")):
                    k -= 1
                out += tail[k:]
                i = j
                continue
        out.append(lines[i])
        i += 1
    new = "".join(out)
    after = tomllib.loads(new)
    _check_only_watcher_gone(before, after, receiver)
    return new


def _check_only_watcher_gone(before: dict[str, Any], after: dict[str, Any], receiver: str) -> None:
    b, a = dict(before.get("sstvwatch") or {}), dict(after.get("sstvwatch") or {})
    bw = [w for w in b.pop("watchers", []) if w.get("receiver") != receiver]
    aw = a.pop("watchers", [])
    if aw != bw or a != b or {k: v for k, v in before.items() if k != "sstvwatch"} != \
            {k: v for k, v in after.items() if k != "sstvwatch"}:
        raise ValueError("the edit would change more than the one watcher: not writing it")


def clear_adsb_serial(text: str, receiver: str) -> str | None:
    before = tomllib.loads(text)
    if (before.get("legacy") or {}).get("adsb_serial") != receiver:
        return None
    lines = text.splitlines(keepends=True)
    section = None
    for n, line in enumerate(lines):
        h = re.match(r"^\s*\[([A-Za-z0-9_.]+)\]\s*(#.*)?$", line)
        if h:
            section = h.group(1)
            continue
        if section == "legacy" and re.match(rf'^\s*adsb_serial\s*=\s*"{re.escape(receiver)}"', line):
            lines[n] = (f'adsb_serial = ""             # was "{receiver}" (2026-12-11): R05 is the 2m Sats watch\'s; '
                        "ADS-B runs on R01 under its own lease\n")
            break
    new = "".join(lines)
    after = tomllib.loads(new)
    if (after.get("legacy") or {}).get("adsb_serial") != "":
        raise ValueError("adsb_serial not found as a plain line under [legacy]: edit it by hand")
    after["legacy"]["adsb_serial"] = receiver
    if after != before:
        raise ValueError("the edit would change more than adsb_serial: not writing it")
    return new


def main(argv: list[str]) -> int:
    if len(argv) < 2 or argv[0] not in ("sstv", "adsb"):
        print(__doc__, file=sys.stderr)
        return 2
    rx = argv[2] if len(argv) > 2 else "OBS-R05"
    text = open(argv[1]).read()
    if argv[0] == "sstv":
        sys.stdout.write(drop_watcher(text, rx))
        return 0
    new = clear_adsb_serial(text, rx)
    if new is None:
        return 3
    sys.stdout.write(new)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
