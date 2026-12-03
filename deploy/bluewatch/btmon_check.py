#!/usr/bin/env python3
"""Prove from an HCI trace that the Bluetooth adapter only listened.

    btmon_check.py [--summary] TRACE.txt     (text from `btmon -r capture.btsnoop`)

Reads btmon's text output and fails on anything that makes this adapter transmit
towards other devices:

  active scanning      LE Set (Extended) Scan Parameters with Type: Active
  scan responses       an advertising report carrying a SCAN_RSP, which a controller only
                       reports in answer to its own SCAN_REQ
  inquiry              Inquiry / Periodic Inquiry Mode (classic discovery)
  connections          Create Connection, Remote Name Request (pages the device),
                       LE Create Connection, LE Extended Create Connection

Commands are matched by opcode: btmon shortens long names ("LE Set Extended Adv..") to fit 80 columns.

A trace without a passive scan being set up proves nothing, so that is INCONCLUSIVE, not a pass:
start btmon first, then (re)start the scanner. btmon sees the whole adapter, not one process, so a
violation names the command and its target; whether BlueWatch or something else (GNOME's Bluetooth
panel, a paired headset reconnecting) issued it has to be read from the time and target.

Exit status: 0 PASS, 1 FAIL, 2 INCONCLUSIVE. Stdlib only; runs with any python3.
"""
from __future__ import annotations

import json
import re
import sys
from dataclasses import dataclass, field

HEADER = re.compile(r"^\s*([<>@=])\s+(.*)$")
# btmon cuts long command names to fit 80 columns ("LE Set Extended Adv.."), so commands are
# recognised by opcode (OGF|OCF), which it always prints in full.
OPCODE = re.compile(r"HCI Command:\s+(.+?)\s+\((0x[0-9a-f]{2})\|(0x[0-9a-f]{4})\)", re.I)
STAMP = re.compile(r"#(\d+)\s+\[(hci\d+)\]\s+([\d:.\- ]+?)\s*$")

TRANSMIT_COMMANDS = {            # (OGF, OCF): name
    (0x01, 0x0001): "Inquiry",
    (0x01, 0x0003): "Periodic Inquiry Mode",
    (0x01, 0x0005): "Create Connection",
    (0x01, 0x0019): "Remote Name Request",
    (0x08, 0x000D): "LE Create Connection",
    (0x08, 0x0043): "LE Extended Create Connection",
    (0x08, 0x0085): "LE Extended Create Connection v2",
}
SCAN_PARAMS = {(0x08, 0x000B): "LE Set Scan Parameters", (0x08, 0x0041): "LE Set Extended Scan Parameters"}
SCAN_ENABLE = {(0x08, 0x000C): "LE Set Scan Enable", (0x08, 0x0042): "LE Set Extended Scan Enable"}
ADV_ENABLE = {(0x08, 0x000A): "LE Set Advertising Enable", (0x08, 0x0039): "LE Set Extended Advertising Enable"}
ADV_REPORT = re.compile(r"LE (Extended )?Advertising Report", re.I)
SCAN_RSP = re.compile(r"SCAN_RSP|^\s*Scan response\s*$", re.I | re.M)
ENABLED = re.compile(r"(Scanning|Extended scan|Advertising|Extended advertising):\s*Enabled", re.I)
ADDRESS = re.compile(r"(?:Peer address|Address):\s*([0-9A-F:]{17})", re.I)


@dataclass
class Block:
    kind: str            # "<" command, ">" event, "@"/"=" management/notes
    title: str
    body: list[str] = field(default_factory=list)

    @property
    def opcode(self) -> tuple[int, int] | None:
        m = OPCODE.search(self.title) if self.kind == "<" else None
        return (int(m.group(2), 16), int(m.group(3), 16)) if m else None

    @property
    def where(self) -> str:
        m = STAMP.search(self.title)
        return f"#{m.group(1)} {m.group(3).strip()}" if m else ""

    @property
    def text(self) -> str:
        return "\n".join(self.body)


def blocks(lines) -> list[Block]:
    out: list[Block] = []
    for raw in lines:
        line = raw.rstrip("\n")
        m = HEADER.match(line)
        if m and (m.group(2).startswith(("HCI ", "MGMT ", "RAW ", "Open", "Close", "New Index", "Index Info",
                                         "Note", "bluetoothd", "kernel"))
                  or m.group(1) in "<>"):
            out.append(Block(m.group(1), m.group(2)))
        elif out:
            out[-1].body.append(line)
    return out


def check(lines) -> dict:
    violations: list[dict] = []
    notes: list[str] = []
    passive_params = enable_on = adv_reports = adv_enables = 0
    for b in blocks(lines):
        op = b.opcode
        if op:
            if op in TRANSMIT_COMMANDS:
                addr = ADDRESS.search(b.text)
                violations.append({"what": TRANSMIT_COMMANDS[op], "where": b.where,
                                   "target": addr.group(1) if addr else None})
            elif op in SCAN_PARAMS:
                types = re.findall(r"Type:\s*(Active|Passive)", b.text, re.I)
                if any(t.lower() == "active" for t in types):
                    violations.append({"what": f"{SCAN_PARAMS[op]} (Type: Active)", "where": b.where, "target": None})
                elif types:
                    passive_params += 1
            elif op in SCAN_ENABLE and ENABLED.search(b.text):
                enable_on += 1
            elif op in ADV_ENABLE and ENABLED.search(b.text):
                adv_enables += 1
        elif b.kind == ">" and ADV_REPORT.search(b.text):
            adv_reports += 1
            if SCAN_RSP.search(b.text):
                addr = ADDRESS.search(b.text)
                violations.append({"what": "scan response received (answer to an active SCAN_REQ)",
                                   "where": b.where, "target": addr.group(1) if addr else None})
    if adv_enables:
        notes.append(f"this adapter enabled advertising {adv_enables} time(s); BlueWatch never advertises, "
                     "so look for another BlueZ client")
    if violations:
        verdict = "FAIL"
    elif passive_params and enable_on:
        verdict = "PASS"
    else:
        verdict = "INCONCLUSIVE"
        notes.append("no passive scan was set up in this trace; start btmon before (re)starting bluewatch")
    return {"verdict": verdict, "passive_scan_setups": passive_params, "scan_enables": enable_on,
            "advertising_reports": adv_reports, "violations": violations, "notes": notes}


def summary(result: dict) -> str:
    if result["verdict"] == "FAIL":
        return "; ".join(" ".join(x for x in (v["what"], v["where"], v["target"]) if x) for v in result["violations"])
    if result["verdict"] == "PASS":
        return (f"passive scan only ({result['passive_scan_setups']} passive setups, "
                f"{result['advertising_reports']} advertising reports), no active scan, inquiry or connection")
    return "; ".join(result["notes"])


def main(argv: list[str]) -> int:
    args = [a for a in argv[1:] if a != "--summary"]
    if len(args) != 1 or args[0] in ("-h", "--help"):
        print(__doc__.strip())
        return 2
    with open(args[0], encoding="utf-8", errors="replace") as f:
        result = check(f)
    print(summary(result) if "--summary" in argv else json.dumps(result, indent=2))
    return {"PASS": 0, "FAIL": 1}.get(result["verdict"], 2)


if __name__ == "__main__":
    sys.exit(main(sys.argv))
