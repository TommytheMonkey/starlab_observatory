#!/usr/bin/env python3
"""Preflight for starlab-shadowbroker.service (ExecStartPre, as root): refuse to start World Watch unless the compose
config is locked down and the pinned images are the ones that will run.

    python3 -I world_preflight.py [--dir /opt/starlab-shadowbroker] [--config-json FILE]

Exit 0 = start; anything else = refuse, with every reason on stderr. --config-json checks a saved
`docker compose config --format json` instead of asking docker (used by the tests).
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys

DIR = "/opt/starlab-shadowbroker"
DATA = "/data/shadowbroker"
BUDGET_BYTES = 2 * 1024**3

# Values both containers must have; the startup guard in the backend image checks the backend's too.
BACKEND_ENV = {
    "SHADOWBROKER_LAN_MODE": "1",
    "SHADOWBROKER_UNTRUSTED_LOOPBACK": "true",
    "MESH_NODE_MODE": "perimeter",
    "MESH_RNS_ENABLED": "false",
    "MESH_INFONET_FLEET_JOIN": "false",
    "MESH_ARTI_ENABLED": "false",
    "MESH_BOOTSTRAP_SEED_PEERS": "none",
    "MESH_MQTT_ENABLED": "false",
    "APRS_IS_ENABLED": "false",
    "OPENCLAW_ACCESS_TIER": "restricted",
    "TELEGRAM_OSINT_ENABLED": "false",
    "NEWS_ENABLED": "false",
    "SHADOWBROKER_ENABLE_LIVEUAMAP_SCRAPER": "false",
    "VOICE_AGENT_OUTBOUND_ENABLE": "block",
    "STARLAB_TRAINS_ENABLED": "false",
    "STARLAB_CARRIERS_ENABLED": "false",
}
FRONTEND_ENV = {"SHADOWBROKER_LAN_MODE": "1", "SHADOWBROKER_STRICT_CSP": "1"}
FORBIDDEN_ENV = ("SHODAN_API_KEY", "OPENCLAW_HMAC_SECRET_FULL", "ALLOW_INSECURE_ADMIN", "MESH_DEBUG_MODE",
                 "SHADOWBROKER_MESH_NODE_RUNTIME", "MESH_ONLY", "PRIVACY_CORE_DEV_OVERRIDE")


def read_pins(path: str) -> dict[str, str]:
    pins = {}
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                pins[k.strip()] = v.strip()
    for k in ("VERSION", "BACKEND", "FRONTEND", "LOCAL_BACKEND"):
        if not pins.get(k):
            raise ValueError(f"{path}: {k} missing")
    return pins


def check_config(cfg: dict, pins: dict[str, str]) -> list[str]:
    """Every reason the compose config isn't the locked-down World Watch config ([] = fine)."""
    bad: list[str] = []
    services = cfg.get("services") or {}
    if set(services) != {"backend", "frontend"}:
        bad.append(f"services must be exactly backend+frontend, not {sorted(services)}")
    for name, svc in services.items():
        env = svc.get("environment") or {}
        want = BACKEND_ENV if name == "backend" else FRONTEND_ENV
        for k, v in want.items():
            if str(env.get(k)) != v:
                bad.append(f"{name}: {k} must be {v!r} (is {env.get(k)!r})")
        for k in FORBIDDEN_ENV:
            if env.get(k) not in (None, "", "false", "0"):
                bad.append(f"{name}: {k} must not be set")
        if name == "frontend" and env.get("ADMIN_KEY") is not None:
            bad.append("frontend: must not receive ADMIN_KEY")
        if name == "backend" and len(str(env.get("ADMIN_KEY") or "")) < 32:
            bad.append("backend: ADMIN_KEY missing or shorter than 32 characters")
        for p in svc.get("ports") or []:
            if p.get("host_ip") != "127.0.0.1":
                bad.append(f"{name}: port {p.get('published')} must bind 127.0.0.1 (is {p.get('host_ip') or 'all'})")
        if svc.get("network_mode") == "host":
            bad.append(f"{name}: network_mode host")
        if svc.get("privileged"):
            bad.append(f"{name}: privileged")
        if not svc.get("read_only"):
            bad.append(f"{name}: read_only must be true")
        if "ALL" not in (svc.get("cap_drop") or []) or svc.get("cap_add"):
            bad.append(f"{name}: cap_drop must be [ALL] and nothing added back")
        if not svc.get("mem_limit"):
            bad.append(f"{name}: needs mem_limit")
    if services:
        if (services.get("backend") or {}).get("image") != pins["LOCAL_BACKEND"]:
            bad.append(f"backend image must be {pins['LOCAL_BACKEND']}")
        if (services.get("frontend") or {}).get("image") != pins["FRONTEND"]:
            bad.append("frontend image must be the pinned digest")
        vols = (services.get("backend") or {}).get("volumes") or []
        if [(v.get("source"), v.get("target")) for v in vols] != [(DATA, "/app/data")]:
            bad.append(f"backend volumes must be exactly {DATA}:/app/data")
    return bad


def check_image(pins: dict[str, str]) -> list[str]:
    out = subprocess.run(["docker", "image", "inspect", pins["LOCAL_BACKEND"], "--format",
                          '{{index .Config.Labels "org.starlab.world.base"}}'], capture_output=True, text=True)
    if out.returncode != 0:
        return [f"backend image {pins['LOCAL_BACKEND']} is not built (setup-world.sh builds it)"]
    if out.stdout.strip() != pins["BACKEND"]:
        return [f"backend image was built from {out.stdout.strip() or 'an unknown base'}, not the pinned digest"]
    probe = subprocess.run(["docker", "run", "--rm", "--network", "none", "--entrypoint", "sh", pins["LOCAL_BACKEND"],
                            "-c", "! command -v tor >/dev/null && [ ! -e /app/wormhole_server.py ]"],
                           capture_output=True, text=True)
    return [] if probe.returncode == 0 else ["backend image contains tor or the Wormhole runtime"]


def check_host(directory: str) -> list[str]:
    bad = []
    env = os.path.join(directory, ".env")
    try:
        st = os.stat(env)
        if st.st_uid != 0 or st.st_mode & 0o077:
            bad.append(f"{env} must be root-owned mode 600")
    except FileNotFoundError:
        bad.append(f"{env} is missing (setup-world.sh creates it)")
    if os.path.lexists(os.path.join(DATA, "tor_hidden_service")):
        bad.append(f"{DATA}/tor_hidden_service exists (an old onion key)")
    used = 0
    for root, _dirs, files in os.walk(DATA):
        for f in files:
            try:
                used += os.lstat(os.path.join(root, f)).st_blocks * 512
            except OSError:
                pass
    if used > BUDGET_BYTES:
        bad.append(f"{DATA} uses {used / 1024**3:.2f} GB, over the 2 GB budget")
    return bad


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", default=DIR)
    ap.add_argument("--config-json")
    a = ap.parse_args(argv)
    pins = read_pins(os.path.join(a.dir, "PINS"))
    if a.config_json:
        with open(a.config_json, encoding="utf-8") as f:
            cfg = json.load(f)
        bad = check_config(cfg, pins)
    else:
        docker = shutil.which("docker") or "/usr/bin/docker"
        out = subprocess.run([docker, "compose", "--project-directory", a.dir, "-f", os.path.join(a.dir, "compose.yml"),
                              "config", "--format", "json"], capture_output=True, text=True)
        if out.returncode != 0:
            print(f"world-preflight: compose config failed: {out.stderr.strip()}", file=sys.stderr)
            return 1
        bad = check_config(json.loads(out.stdout), pins) + check_image(pins) + check_host(a.dir)
    for reason in bad:
        print(f"world-preflight: refusing to start: {reason}", file=sys.stderr)
    if not bad:
        print("world-preflight: ok")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
