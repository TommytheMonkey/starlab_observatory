#!/usr/bin/env bash
# World Watch S2: the view-only login gate in front of the map, for Tailscale Serve https:8446.
#
#   sudo deploy/shadowbroker/setup-world-gate.sh [--allow-login L]... [--dry-run]   install or update the gate
#   sudo deploy/shadowbroker/setup-world-gate.sh --remove      stop and remove the gate (Serve: tailscale serve --https=8446 off)
#
# Needs the installed Starlab to have aobs.worldwatch (upgrade-from-head.sh --ref feature/shadowbroker) and World
# Watch running (setup-world.sh). Installs /etc/starlab/world-gate.toml (root:starlab 640; the logins come from
# --allow-login, else the installed world-gate.toml, else the BlueWatch gate's list; with none of those it stops)
# and starlab-world-gate.service.
# Never touches Tailscale: it prints the Serve command for Tommy to run.
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
UNIT=/etc/systemd/system/starlab-world-gate.service
LOGINS=/etc/starlab/world-gate.toml
BW_LOGINS=/etc/starlab/bluewatch-gate.toml
SOCK=/run/starlab-world-gate/gate.sock
PY=/opt/starlab/venv/bin/python
MODE=install DRY_RUN=0 logins=()
say() { printf '%s\n' "$*"; }
ok() { printf '  ok    %s\n' "$*"; }
act() { printf '  ->    %s\n' "$*"; }
die() { printf 'setup-world-gate: %s\n' "$*" >&2; exit 1; }
run() { if [ "$DRY_RUN" = 1 ]; then act "(dry run) $*"; else "$@"; fi; }
while [ $# -gt 0 ]; do
  case "$1" in
    --dry-run|-n) DRY_RUN=1; shift ;;
    --remove) MODE=remove; shift ;;
    --allow-login) [[ "${2:-}" =~ ^[^[:space:]\"]+@[^[:space:]\"]+$ ]] || die "--allow-login needs a login like you@example.com"
                   logins+=("$2"); shift 2 ;;
    -h|--help) sed -n '2,/^set -e/p' "$0" | sed '$d; s/^# \{0,1\}//'; exit 0 ;;
    *) die "unknown argument $1 (--help)" ;;
  esac
done
[ "$(id -u)" = 0 ] || die "run it with sudo"
if [ "$MODE" = remove ]; then
  act "stop and remove starlab-world-gate.service and $LOGINS"
  run systemctl disable --now starlab-world-gate.service 2>/dev/null || true
  run rm -f "$UNIT" "$LOGINS"; run systemctl daemon-reload
  say "Serve still points at the socket until: sudo tailscale serve --https=8446 off"
  exit 0
fi
"$PY" -c 'import aobs.worldwatch.gate, aobs.web.worldwatch_api' 2>/dev/null \
  || die "the installed Starlab has no World Watch gate yet: sudo $HERE/../upgrade-from-head.sh --ref feature/shadowbroker"
systemctl is-active -q starlab-shadowbroker.service || die "World Watch isn't running: sudo $HERE/setup-world.sh"

from() { [ -r "$1" ] && { grep -oE '"[^"]+@[^"]+"' "$1" || true; } | tr -d '"' || true; }
[ "${#logins[@]}" -gt 0 ] || mapfile -t logins < <(from "$LOGINS")
[ "${#logins[@]}" -gt 0 ] || mapfile -t logins < <(from "$BW_LOGINS")
[ "${#logins[@]}" -gt 0 ] || die "no tailnet login for the gate: neither $LOGINS nor $BW_LOGINS lists one.
    Run it again with --allow-login you@example.com (repeatable); later runs reuse $LOGINS."
content="# Tailnet logins allowed through World Watch's view-only gate (https:8446). Installed by setup-world-gate.sh.
allowed_logins = [$(printf '"%s", ' "${logins[@]}" | sed 's/, $//')]"
if [ "$DRY_RUN" = 1 ]; then act "(dry run) write $LOGINS: ${logins[*]}"
else
  before=$(sha256sum "$UNIT" "$LOGINS" 2>/dev/null || true)
  printf '%s\n' "$content" > "$LOGINS.new"; chown root:starlab "$LOGINS.new"; chmod 640 "$LOGINS.new"; mv "$LOGINS.new" "$LOGINS"
  ok "$LOGINS: ${logins[*]}"
fi
run install -o root -g root -m 644 "$HERE/../systemd/starlab-world-gate.service" "$UNIT"
[ "$DRY_RUN" = 1 ] && { say "dry run: would (re)start starlab-world-gate.service"; exit 0; }
systemctl daemon-reload
systemctl enable -q starlab-world-gate.service
if [ "$before" != "$(sha256sum "$UNIT" "$LOGINS")" ] || ! systemctl is-active -q starlab-world-gate.service; then
  act "(re)start starlab-world-gate.service"; systemctl restart starlab-world-gate.service
else ok "starlab-world-gate.service running"; fi
for _ in $(seq 20); do [ -S "$SOCK" ] && break; sleep 0.5; done
[ -S "$SOCK" ] || die "the gate didn't create $SOCK: journalctl -u starlab-world-gate -n 30"
ok "gate listening on $SOCK ($(stat -c '%U %a' "$SOCK"))"
say ""
say "Publish it on the tailnet (Tommy runs this; it doesn't change anything else in Serve):"
say "  sudo tailscale serve --bg --https=8446 unix:$SOCK"
say "Then: sudo $HERE/check-world.sh --only gate"
