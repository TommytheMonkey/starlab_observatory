#!/bin/sh
# Starlab's startup guard for the World Watch backend: refuse to start unless the lockdown settings are in place.
# (The unit's preflight checks the compose config too; this is the check the container itself can't skip.)
set -eu
die() { echo "starlab-guard: refusing to start: $*" >&2; exit 78; }
[ "${SHADOWBROKER_LAN_MODE:-}" = 1 ] || die "SHADOWBROKER_LAN_MODE must be 1 (no operator token for .ts.net/LAN hosts)"
[ "${SHADOWBROKER_UNTRUSTED_LOOPBACK:-}" = true ] || die "SHADOWBROKER_UNTRUSTED_LOOPBACK must be true (no keyless loopback agent channel)"
[ "${MESH_NODE_MODE:-}" = perimeter ] || die "MESH_NODE_MODE must be perimeter (no InfoNet node runtime)"
[ "${MESH_RNS_ENABLED:-}" = false ] || die "MESH_RNS_ENABLED must be false (no Reticulum)"
[ "${MESH_INFONET_FLEET_JOIN:-}" = false ] || die "MESH_INFONET_FLEET_JOIN must be false"
[ "${OPENCLAW_ACCESS_TIER:-}" = restricted ] || die "OPENCLAW_ACCESS_TIER must be restricted"
[ "${#ADMIN_KEY}" -ge 32 ] 2>/dev/null || die "ADMIN_KEY must be set (32+ characters)"
if command -v tor >/dev/null 2>&1; then die "a tor binary is present"; fi
if [ -e /app/wormhole_server.py ]; then die "the Wormhole runtime is present"; fi
if [ -e /app/data/tor_hidden_service ]; then die "/app/data/tor_hidden_service exists (an old onion key): use a fresh data dir"; fi
exec "$@"
