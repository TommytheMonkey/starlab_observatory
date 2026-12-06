#!/usr/bin/env bash
# World Watch (ShadowBroker) S1: install the pinned, locked-down sidecar and start it.
#
#   sudo deploy/shadowbroker/setup-world.sh            install or update to the pins in PINS, then run check-world.sh
#   sudo deploy/shadowbroker/setup-world.sh --dry-run  say what it would do
#   sudo deploy/shadowbroker/setup-world.sh --remove   stop and remove the unit and containers (keeps .env and data)
#
# Installs /opt/starlab-shadowbroker/{compose.yml,PINS,world_preflight.py,image/}, .env (root 600, generated once:
# ADMIN_KEY and two storage secrets, never printed), system user starlab-world (owns /data/shadowbroker, the
# containers run as it), the derived backend image (Tor and Wormhole removed, World layers only) and
# starlab-shadowbroker.service. Both containers publish on 127.0.0.1 only (8758 UI, 8759 API).
# Doesn't touch Tailscale (the https:8446 gate is S2), starlab.service, or the old ~/shadowbroker install's volume.
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
OPT=/opt/starlab-shadowbroker
DATA=/data/shadowbroker
UNIT=/etc/systemd/system/starlab-shadowbroker.service
USERNAME=starlab-world
MODE=install DRY_RUN=0
say() { printf '%s\n' "$*"; }
ok() { printf '  ok    %s\n' "$*"; }
act() { printf '  ->    %s\n' "$*"; }
die() { printf 'setup-world: %s\n' "$*" >&2; exit 1; }
run() { if [ "$DRY_RUN" = 1 ]; then act "(dry run) $*"; else "$@"; fi; }
while [ $# -gt 0 ]; do
  case "$1" in
    --dry-run|-n) DRY_RUN=1; shift ;;
    --remove) MODE=remove; shift ;;
    -h|--help) sed -n '2,/^set -e/p' "$0" | sed '$d; s/^# \{0,1\}//'; exit 0 ;;
    *) die "unknown argument $1 (--help)" ;;
  esac
done
[ "$(id -u)" = 0 ] || die "run it with sudo"
command -v docker >/dev/null || die "docker is not installed"
compose() { docker compose --project-directory "$OPT" -f "$OPT/compose.yml" "$@"; }

if [ "$MODE" = remove ]; then
  act "stop and remove starlab-shadowbroker.service and its containers (keeping $OPT/.env and $DATA)"
  run systemctl disable --now starlab-shadowbroker.service 2>/dev/null || true
  [ -f "$OPT/compose.yml" ] && run compose down || true
  run rm -f "$UNIT"; run systemctl daemon-reload
  exit 0
fi

# shellcheck disable=SC1091
. "$HERE/PINS"
[ -n "${BACKEND:-}" ] && [ -n "${FRONTEND:-}" ] && [ -n "${LOCAL_BACKEND:-}" ] || die "PINS is incomplete"
grep -qF "FROM $BACKEND" "$HERE/image/Dockerfile" || die "image/Dockerfile isn't built FROM the pinned backend digest"
grep -qF "image: $FRONTEND" "$HERE/compose.yml" || die "compose.yml doesn't use the pinned frontend digest"
if docker ps -q --filter label=com.docker.compose.project=shadowbroker | grep -q .; then
  die "the old ~/shadowbroker install is running: cd ~/shadowbroker/Shadowbroker && docker compose down"
fi
say "World Watch $VERSION: backend $LOCAL_BACKEND (from ${BACKEND##*@}), frontend ${FRONTEND##*@}"

# ---------------------------------------------------------------- user, dirs, files
if id -u "$USERNAME" >/dev/null 2>&1; then ok "user $USERNAME"
else act "create system user $USERNAME"; run useradd --system --user-group --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin "$USERNAME"; fi
WUID=$(id -u "$USERNAME" 2>/dev/null || echo 0); WGID=$(id -g "$USERNAME" 2>/dev/null || echo 0)
run install -d -o root -g root -m 755 "$OPT" "$OPT/image"
if [ -e "$DATA/tor_hidden_service" ]; then die "$DATA/tor_hidden_service exists: this must be a fresh data dir"; fi
run install -d -o "$USERNAME" -g "$USERNAME" -m 700 "$DATA"
for f in compose.yml PINS world_preflight.py; do run install -o root -g root -m 644 "$HERE/$f" "$OPT/$f"; done
for f in Dockerfile patch_backend.py starlab-guard.sh; do run install -o root -g root -m 644 "$HERE/image/$f" "$OPT/image/$f"; done
run chmod 755 "$OPT/image/starlab-guard.sh"

# .env: generated once, root 600, never printed. Values are added if missing; existing ones are kept.
origin=$(tailscale status --self --json 2>/dev/null | python3 -I -c 'import json,sys; print(json.load(sys.stdin)["Self"]["DNSName"].rstrip("."))' 2>/dev/null || true)
[ -n "$origin" ] || die "can't read this machine's tailnet name (tailscale status) for SHADOWBROKER_ALLOWED_ORIGINS"
rnd() { python3 -I -c 'import secrets; print(secrets.token_urlsafe(36))'; }
if [ "$DRY_RUN" = 1 ]; then act "(dry run) create or complete $OPT/.env (root 600)"
else
  ( umask 077; touch "$OPT/.env" ); chown root:root "$OPT/.env"; chmod 600 "$OPT/.env"
  setkey() { grep -q "^$1=" "$OPT/.env" || { printf '%s=%s\n' "$1" "$2" >> "$OPT/.env"; act "$OPT/.env: added $1"; }; }
  setkey ADMIN_KEY "$(rnd)"; setkey WORLD_STORAGE_SECRET "$(rnd)"; setkey WORLD_DM_PEPPER "$(rnd)"
  sed -i '/^WORLD_UID=/d; /^WORLD_GID=/d; /^WORLD_ORIGIN=/d' "$OPT/.env"
  printf 'WORLD_UID=%s\nWORLD_GID=%s\nWORLD_ORIGIN=https://%s:8446\n' "$WUID" "$WGID" "$origin" >> "$OPT/.env"
  ok "$OPT/.env (root 600; values not shown)"
fi

# ---------------------------------------------------------------- images (pinned digests only)
act "pull the pinned images"
run docker pull -q "$BACKEND" >/dev/null
run docker pull -q "$FRONTEND" >/dev/null
act "build $LOCAL_BACKEND (Tor and Wormhole removed, World layers only)"
run docker build -q --pull=false -t "$LOCAL_BACKEND" "$OPT/image" >/dev/null

# ---------------------------------------------------------------- unit
run install -o root -g root -m 644 "$HERE/../systemd/starlab-shadowbroker.service" "$UNIT"
[ "$DRY_RUN" = 1 ] && { say "dry run: would start starlab-shadowbroker.service and run check-world.sh"; exit 0; }
systemctl daemon-reload
/usr/bin/python3 -I "$OPT/world_preflight.py" || die "preflight refused (see above); nothing started"
systemctl enable -q starlab-shadowbroker.service
act "(re)start starlab-shadowbroker.service"; systemctl restart starlab-shadowbroker.service
for _ in $(seq 100); do
  st=$(docker inspect -f '{{.State.Health.Status}}' starlab-world-frontend 2>/dev/null || true)
  [ "$st" = healthy ] && break
  systemctl is-active -q starlab-shadowbroker.service || die "the unit stopped: journalctl -u starlab-shadowbroker -n 60"
  sleep 3
done
[ "${st:-}" = healthy ] || die "not healthy after 5 min: journalctl -u starlab-shadowbroker -n 60"
ok "World Watch is up: UI 127.0.0.1:8758, API 127.0.0.1:8759 (loopback only)"
exec "$HERE/check-world.sh"
