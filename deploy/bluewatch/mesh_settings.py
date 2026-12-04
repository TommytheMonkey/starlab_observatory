#!/usr/bin/python3 -I
"""Point BlueWatch's Mesh page at the Meshtastic node (Node connection), through BlueWatch's own API.

    mesh_settings.py --meshtastic /dev/starlab-meshnode --gate-secret /etc/bluewatch/gate.secret
                     [--bluewatch http://127.0.0.1:8755]

Sets Node connection > Meshtastic when it differs, keeping the other mesh settings (MeshCore node, LoRa listeners,
keep days, hashtags) as they are. BlueWatch takes mesh settings only with the login gate's transmit key (Starlab
fork, starlab_gate.py), so this sends it as X-Starlab-Gate; it is read from the root-only file and never printed.
Prints what it did; exit 1 if BlueWatch refuses.
"""

from __future__ import annotations

import argparse
import json
import sys
import urllib.request

GATE_KEY = ""


def node_plan(settings: dict, node: str) -> dict | None:
    """New /api/mesh/settings body that sets the Meshtastic node, or None when it is already that."""
    if (settings.get("meshtastic") or "") == node:
        return None
    body = {"meshtastic": node, "meshcore": settings.get("meshcore") or "",
            "sniffers": [s for s in (settings.get("sniffers") or []) if str(s).strip()],
            "hashtags": settings.get("hashtags") or []}
    if settings.get("keep_days") is not None:
        body["keep_days"] = settings["keep_days"]
    return body


def _call(url: str, body: dict | None = None) -> dict:
    data = None if body is None else json.dumps(body).encode()
    headers = {"Content-Type": "application/json"}
    if body is not None and GATE_KEY:
        headers["X-Starlab-Gate"] = GATE_KEY
    req = urllib.request.Request(url, data=data, headers=headers)
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.loads(r.read() or b"{}")


def main(argv: list[str]) -> int:
    global GATE_KEY
    p = argparse.ArgumentParser()
    p.add_argument("--bluewatch", default="http://127.0.0.1:8755")
    p.add_argument("--meshtastic", required=True, help="serial path of the Meshtastic node (Node connection)")
    p.add_argument("--gate-secret", required=True, help="file with the login gate's transmit key")
    a = p.parse_args(argv)
    with open(a.gate_secret, encoding="ascii") as f:
        GATE_KEY = f.read().strip()
    body = node_plan(_call(a.bluewatch + "/api/mesh/settings"), a.meshtastic)
    if body is None:
        print(f"BlueWatch's Meshtastic node is already {a.meshtastic}")
        return 0
    if (r := _call(a.bluewatch + "/api/mesh/settings", body)).get("status") != "ok":
        print(f"BlueWatch refused the node setting: {r}", file=sys.stderr)
        return 1
    print(f"BlueWatch's Meshtastic node: {a.meshtastic}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
