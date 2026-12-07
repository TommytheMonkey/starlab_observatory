#!/usr/bin/env bash
# Lock Starlab (port 8751) down to Tommy's tailnet login, the way the Bluetooth watch's gate is (2026-12-04).
#
#   sudo deploy/access/lockdown-starlab.sh [--login EMAIL]... [--dry-run]    apply (quiet window only)
#   sudo deploy/access/lockdown-starlab.sh --check                          after Tommy switched Serve
#   sudo deploy/access/lockdown-starlab.sh --rollback                       back to how it was
#
# Apply:
#   1. /etc/starlab/starlab.toml: [broker] host = "127.0.0.1" (no more LAN, docker bridge or tailnet-IP answers),
#      [broker] serve_socket = "/run/starlab/serve.sock", [web] allowed_logins = the --login list (default: the
#      logins already there, else the BlueWatch gate's; it stops if there are none).
#      Backed up first; the installed Starlab must load the result.
#   2. starlab.service drop-in serve-socket.conf (RuntimeDirectory /run/starlab, 0700).
#   3. Before restarting: watches 8751 for ~70 s and stops if another computer still uses it directly (the brain
#      and its heartbeat must be on https://observatory.<tailnet>.ts.net first, see docs/bluewatch/ACCESS.md).
#   4. Restarts starlab.service in a quiet window (nothing recording now or in the next 15 min), then checks: 8751
#      on loopback only, the socket 0600 starlab, a request on it without a login refused, with Tommy's let through.
#   5. Prints the one Serve command for Tommy (this script never changes Tailscale config).
# Until Serve is switched, https://observatory.<tailnet>.ts.net keeps working through 127.0.0.1:8751 (no login check).
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
. "$HERE/../bluewatch/lib.sh"

CONF=/etc/starlab/starlab.toml
SOCK=/run/starlab/serve.sock
DROPIN=/etc/systemd/system/starlab.service.d/serve-socket.conf
PY=/opt/starlab/venv/bin/python3
BACKUPS=/var/lib/starlab-lockdown
SERVE_ON="tailscale serve --bg --https=443 unix:$SOCK"
SERVE_OFF="tailscale serve --bg --https=443 http://127.0.0.1:8751"

MODE=apply DRY_RUN=0 LOGINS=()
while [ $# -gt 0 ]; do
  case "$1" in
    --login) LOGINS+=("${2:?--login needs an email}"); shift 2 ;;
    --dry-run|-n) DRY_RUN=1; shift ;;
    --check) MODE=check; shift ;;
    --rollback) MODE=rollback; shift ;;
    -h|--help) sed -n '2,/^set -e/p' "$0" | sed '$d; s/^# \{0,1\}//'; exit 0 ;;
    *) die "unknown argument $1 (--help)" ;;
  esac
done
[ "$(id -u)" = 0 ] || die "run it with sudo (it reads $CONF, which only root and starlab can)"
[ ${#LOGINS[@]} -gt 0 ] || mapfile -t LOGINS < <("$PY" -I -c 'import sys, tomllib
print("\n".join(tomllib.load(open(sys.argv[1], "rb")).get("web", {}).get("allowed_logins", [])))' "$CONF" 2>/dev/null || true)
[ ${#LOGINS[@]} -gt 0 ] || mapfile -t LOGINS < <(gate_logins "$GATE_LOGINS")
[ ${#LOGINS[@]} -gt 0 ] || die "no tailnet login: $CONF has no [web] allowed_logins and $GATE_LOGINS lists none.
    Run it again with --login you@example.com (repeatable)."
export DRY_RUN

listeners_8751() { ss -Hltn 'sport = :8751' | awk '{print $4}' | sort -u; }
on_socket() {   # on_socket PATH [LOGIN]: HTTP status of GET PATH on the Serve socket
  local h=(); [ -n "${2:-}" ] && h=(-H "Tailscale-User-Login: $2")
  curl -s -o /dev/null -m 5 -w '%{http_code}' --unix-socket "$SOCK" "${h[@]}" "http://localhost$1" || true
}

verify_local() {
  local bad=0 l
  for l in $(listeners_8751); do
    case "$l" in 127.0.0.1:8751|\[::1\]:8751) ok "8751 listens on $l" ;; *) warn "8751 still listens on $l"; bad=1 ;; esac
  done
  if [ -S "$SOCK" ] && [ "$(stat -c '%a %U' "$SOCK")" = "600 starlab" ]; then ok "$SOCK (600 starlab)"
  else warn "$SOCK missing or not 600 starlab: $(stat -c '%a %U' "$SOCK" 2>&1)"; bad=1; fi
  [ "$(on_socket /v1/rf)" = 403 ] && ok "no tailnet login on the socket: 403" || { warn "no-login request on the socket: $(on_socket /v1/rf), expected 403"; bad=1; }
  [ "$(on_socket /v1/rf konur@example.com)" = 403 ] && ok "another login: 403" || { warn "another login: not refused"; bad=1; }
  [ "$(on_socket /v1/rf "${LOGINS[0]}")" = 401 ] && ok "${LOGINS[0]}: let through to sign-in (401 without a session)" \
    || { warn "${LOGINS[0]} on the socket: $(on_socket /v1/rf "${LOGINS[0]}"), expected 401"; bad=1; }
  [ "$(curl -s -o /dev/null -m 5 -w '%{http_code}' -H "Tailscale-User-Login: ${LOGINS[0]}" http://127.0.0.1:8751/v1/rf)" = 401 ] \
    && ok "127.0.0.1:8751: a login header alone gets nothing (401)" || { warn "127.0.0.1:8751 answered a header-only request"; bad=1; }
  return $bad
}

serve_target() {
  tailscale serve status --json 2>/dev/null | python3 -I -c '
import json, sys
d = json.load(sys.stdin)
for host, w in (d.get("Web") or {}).items():
    if host.endswith(":443"):
        print(host.rsplit(":", 1)[0], ((w.get("Handlers") or {}).get("/") or {}).get("Proxy", ""))' 2>/dev/null || true
}

# ----------------------------------------------------------------------------------------------------- --check
if [ "$MODE" = check ]; then
  fail=0
  verify_local || fail=1
  read -r name target <<<"$(serve_target)"
  if [ "$target" = "unix:$SOCK" ]; then ok "Serve: https://$name/ -> $target"
  else warn "Serve: https://${name:-?}/ -> ${target:-nothing}; run: sudo $SERVE_ON"; fail=1; fi
  if [ -n "${name:-}" ]; then
    code=$(curl -s -o /dev/null -m 10 -w '%{http_code}' "https://$name/v1/rf" || true)
    [ "$code" = 401 ] && ok "https://$name/v1/rf from observatory (a tommy@ device): 401, i.e. through to sign-in" \
      || { warn "https://$name/v1/rf from observatory: $code (expected 401)"; fail=1; }
  fi
  [ $fail = 0 ] && say "LOCKED DOWN. Sign in with: starlab web-link (it prints the https link)." || die "see the warnings above"
  exit 0
fi

# ----------------------------------------------------------------------------------------------------- --rollback
if [ "$MODE" = rollback ]; then
  last=$(ls -1t "$BACKUPS"/starlab.toml.* 2>/dev/null | head -1 || true)
  [ -n "$last" ] || die "no backup in $BACKUPS"
  quiet_window 15 || die "something records now or within 15 min; re-run after it"
  say "Serve must point back at TCP first, or the tailnet address fails until it does: sudo $SERVE_OFF"
  act "restore $CONF from $last"; run install -m "$(stat -c '%a' "$CONF")" -o "$(stat -c '%U' "$CONF")" -g "$(stat -c '%G' "$CONF")" "$last" "$CONF"
  if [ -e "$DROPIN" ]; then act "remove $DROPIN"; run rm -f "$DROPIN"; run systemctl daemon-reload; fi
  act "restart starlab.service"; run systemctl restart starlab.service
  say "rolled back. 8751 listens on: $(listeners_8751 | tr '\n' ' ')"
  exit 0
fi

# ----------------------------------------------------------------------------------------------------- apply
"$PY" -c 'import aobs.web.access as a; a.ServeSocket; assert not hasattr(a, "SERVE_OPEN_PATHS")' 2>/dev/null \
  || die "the installed Starlab is older than 18afad6 (no serve_socket, or enrollment pages without the login check): deploy it first (upgrade-from-head.sh --ref feature/bluewatch)"
args=(broker.host='"127.0.0.1"' broker.serve_socket="\"$SOCK\"")
args+=(web.allowed_logins="$(python3 -I -c 'import json,sys; print(json.dumps(sys.argv[1:]))' "${LOGINS[@]}")")
new=$(mktemp); trap 'rm -f "$new"' EXIT
python3 -I "$HERE/toml_set.py" "$CONF" "${args[@]}" > "$new" || die "could not edit $CONF"
"$PY" -c 'import sys; from aobs.config import load_config; from aobs.web.access import serve_socket
s = serve_socket(load_config(sys.argv[1])); print("        serve socket", s.path, "logins", sorted(s.logins))' "$new" \
  || die "the installed Starlab does not load the edited config"
if cmp -s "$new" "$CONF"; then ok "$CONF already locked down"; changed_conf=0
else say "changes to $CONF:"; diff -u "$CONF" "$new" | sed -n '3,$p' | sed 's/^/        /' || true; changed_conf=1; fi
if [ "$DRY_RUN" = 1 ]; then
  put_file "$DROPIN" 644 root:root < "$HERE/systemd/serve-socket.conf"
  say "dry run: nothing changed"; exit 0
fi

say "watching 8751 for direct use by other computers (70 s)..."
peers=$( { for _ in $(seq 35); do ss -Htan 'sport = :8751' | awk '$1 != "LISTEN" {print $5}'; sleep 2; done; } \
         | sed -E 's/:[0-9]+$//; s/^\[|\]$//g; s/^::ffff://' | grep -vE '^(127\.|::1$|\*|0\.0\.0\.0)' | sort | uniq -c || true)
if [ -n "$peers" ]; then
  say "these computers used 8751 directly in the last 70 s:"; echo "$peers" | sed 's/^/        /'
  die "move them to https://<observatory>.ts.net first (the brain: docs/bluewatch/ACCESS.md, step 1), then re-run"
fi
ok "nothing but this computer used 8751 directly"
quiet_window 15 || die "something records now or within 15 min; re-run after it"

put_file "$DROPIN" 644 root:root < "$HERE/systemd/serve-socket.conf"
mkdir -p -m 700 "$BACKUPS"
bak="$BACKUPS/starlab.toml.$(date +%Y%m%d-%H%M%S)"; cp -a "$CONF" "$bak"; ok "backup $bak"
if [ $changed_conf = 1 ]; then
  act "write $CONF"
  install -m "$(stat -c '%a' "$CONF")" -o "$(stat -c '%U' "$CONF")" -g "$(stat -c '%G' "$CONF")" "$new" "$CONF"
fi
systemctl daemon-reload
act "restart starlab.service"; systemctl restart starlab.service
for _ in $(seq 60); do [ -S "$SOCK" ] && [ "$(listeners_8751)" ] && break; sleep 1; done
sleep 2
if ! verify_local; then
  warn "not as intended: rolling back"; "$0" --rollback; exit 1
fi
read -r name target <<<"$(serve_target)"
say "Starlab is locked down on its side. Serve still points at ${target:-?}; now run:"
say "    sudo $SERVE_ON"
say "then: sudo $0 --check"
