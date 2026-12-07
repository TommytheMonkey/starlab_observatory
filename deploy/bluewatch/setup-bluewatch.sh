#!/usr/bin/env bash
# Install or upgrade BlueWatch on observatory as a locked-down, receive-only service (spec B1).
#
#   sudo deploy/bluewatch/setup-bluewatch.sh [--dry-run] [--commit SHA] [--force-bt-restart]
#   sudo deploy/bluewatch/setup-bluewatch.sh --remove [--purge]
#
# What it does (idempotent; re-running changes only what differs):
#   1. checks the fork commit: it must sit on the audited upstream pin (v2.1.0, dfb225d) with only
#      "Starlab:" commits on top, so an unreviewed upstream change can't slip in
#   2. system user/group bluewatch (no login, no home of its own)
#   3. /opt/bluewatch/venv-<commit>: hash-locked wheels (requirements.lock) + the fork, then the
#      /opt/bluewatch/venv symlink is switched to it (the previous venv stays for rollback)
#   4. bluetoothd -E drop-in (passive scanning needs AdvertisementMonitor). bluetooth.service is restarted
#      only when Starlab's schedule is quiet for 15 min (or with --force-bt-restart), and the paired devices
#      and desktop audio sinks are compared before and after
#   5. bluewatch.service (see systemd/bluewatch.service for the sandbox), bound to bluetooth.service, enabled
#      and (re)started; bluetooth.service drop-in starlab-bluewatch-monitors.conf + adv_monitors.py, which
#      clear the advertisement monitors an earlier bluetoothd left in the kernel (they fill the controller and
#      it refuses BlueWatch's). BlueWatch is (re)started as stop -> clear -> start: no bluetooth restart
#   6. checks: listening on 127.0.0.1:8755/9199 only, passive scan started, every passive monitor running
#   7. Starlab access (B2), once Starlab's code has aobs.bluetoothwatch: starlab.service drop-in adding the bluewatch
#      group (read-only database access; takes effect at the next starlab.service restart, which this never does),
#      /etc/starlab/bluewatch-gate.toml (the tailnet logins allowed through the gate), and
#      starlab-bluewatch-gate.service (login gate on a Unix socket, published by Serve as https:8445)
#   4b. the Meshtastic node (Tommy's W10, USB serial 44BD8DEBE7D0): udev rule 61-starlab-meshnode.rules
#      (/dev/starlab-meshnode, ModemManager ignores it, dialout) and the replug helper; bluewatch.service binds in
#      that one node (BindPaths/DeviceAllow). /etc/bluewatch/gate.secret (root 0600, made once in step 3): the
#      transmit key that both bluewatch.service and the gate get, so sending works only through the gate
#   8. Node connection > Meshtastic = /dev/starlab-meshnode (through BlueWatch's API with the key)
#
# --allow-login L  tailnet login allowed through the :8445 gate (repeatable; default: the logins already in
#                  /etc/starlab/bluewatch-gate.toml; the first install needs it, there is no default)
# Then run check-bluewatch.sh for the full proof (sandbox, reachability, btmon).
#
# --commit SHA     fork commit to install (default: branch starlab of ~tommy/forks/bluewatch.git)
# --force-bt-restart  restart bluetooth.service even if a recording is due (it doesn't touch SDRs; the
#                  quiet check is there because you asked for restarts outside passes)
# --remove         stop and remove the service, the login gate, Starlab's group drop-in and the bluetoothd drop-in
#                  (bluetooth restart is quiet-gated);
#                  keeps /var/lib/bluewatch and /opt/bluewatch unless --purge
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
. "$HERE/lib.sh"

DRY_RUN=0; MODE=install; COMMIT=; FORCE_BT=0; PURGE=0; LOGINS=()
while [ $# -gt 0 ]; do
  parse_common_flag "$1" && { shift; continue; }
  case "$1" in
    --commit) COMMIT=${2:?}; shift 2 ;;
    --force-bt-restart) FORCE_BT=1; shift ;;
    --remove) MODE=remove; shift ;;
    --purge) PURGE=1; shift ;;
    --allow-login) [[ "${2:-}" =~ ^[^[:space:]\"]+@[^[:space:]\"]+$ ]] || die "--allow-login needs a login like you@example.com"
                   LOGINS+=("$2"); shift 2 ;;
    *) die "unknown argument $1 (see --help)" ;;
  esac
done
[ "$DRY_RUN" = 1 ] || [ "$(id -u)" = 0 ] || die "run it with sudo (or --dry-run)"
# The gate's logins: --allow-login, else the ones already installed. Checked before anything changes.
if [ "$MODE" = install ] && [ ${#LOGINS[@]} = 0 ]; then
  mapfile -t LOGINS < <(gate_logins "$GATE_LOGINS")
  if [ ${#LOGINS[@]} = 0 ] && [ "$DRY_RUN" = 1 ] && [ "$(id -u)" != 0 ]; then
    warn "dry run as $(id -un): cannot read $GATE_LOGINS; without sudo the gate's logins are not checked"
  else
    [ ${#LOGINS[@]} -gt 0 ] || die "no tailnet login for the :8445 gate: $GATE_LOGINS is missing or lists none.
    Run it again with --allow-login you@example.com (repeatable); later runs reuse $GATE_LOGINS."
  fi
fi

restart_bluetooth() {   # restart_bluetooth REASON: quiet-gated, with a before/after snapshot
  if [ "$FORCE_BT" != 1 ] && ! quiet_window 15 >/dev/null; then
    quiet_window 15 || true
    die "bluetooth.service needs a restart ($1), but a recording is due. Re-run after it, or add --force-bt-restart."
  fi
  local before after
  before=$(bt_audio_snapshot)
  say "before restart:"; printf '%s\n' "$before" | sed 's/^/            /'
  act "restart bluetooth.service ($1)"
  run systemctl restart bluetooth.service
  [ "$DRY_RUN" = 1 ] && return 0
  for _ in $(seq 30); do busctl --system status org.bluez >/dev/null 2>&1 && break; sleep 1; done
  sleep 3
  after=$(bt_audio_snapshot)
  if [ "$before" = "$after" ]; then ok "paired devices and audio sinks unchanged after the restart"
  else
    warn "paired devices or audio sinks changed after the restart:"
    diff <(printf '%s\n' "$before") <(printf '%s\n' "$after") | sed 's/^/            /' || true
  fi
}

# ---------------------------------------------------------------- remove
if [ "$MODE" = remove ]; then
  if systemctl list-unit-files bluewatch.service >/dev/null 2>&1 && [ -f "$UNIT" ]; then
    act "stop and disable bluewatch.service"; run systemctl disable --now bluewatch.service
    act "remove $UNIT"; run rm -f "$UNIT"
  else ok "bluewatch.service not installed"; fi
  if [ -f "$GATE_UNIT" ]; then
    act "stop and remove starlab-bluewatch-gate.service"; run systemctl disable --now starlab-bluewatch-gate.service
    run rm -f "$GATE_UNIT" "$GATE_LOGINS"
    say "also remove the Serve route: sudo tailscale serve --https=8445 off"
  fi
  if [ -f "$MESHNODE_RULES" ] || [ -f "$MESHNODE_REPLUG_UNIT" ]; then
    act "remove the Meshtastic node's udev rule and replug unit"
    run rm -f "$MESHNODE_RULES" "$MESHNODE_REPLUG" "$MESHNODE_REPLUG_UNIT"; run udevadm control --reload
  fi
  if [ -f "$GROUP_DROPIN" ]; then
    act "remove $GROUP_DROPIN (starlab.service keeps the group until its next restart)"; run rm -f "$GROUP_DROPIN"
  fi
  if [ -f "$MONITORS_DROPIN" ] || [ -f "$MONITORS_TOOL" ]; then
    act "remove $MONITORS_DROPIN and $MONITORS_TOOL"; run rm -f "$MONITORS_DROPIN" "$MONITORS_TOOL"
  fi
  if [ -f "$DROPIN" ]; then
    act "remove $DROPIN"; run rm -f "$DROPIN"; run systemctl daemon-reload
    restart_bluetooth "back to the stock bluetoothd"
  else ok "no bluetoothd drop-in"; fi
  run systemctl daemon-reload
  if [ "$PURGE" = 1 ]; then
    act "remove /opt/bluewatch and /var/lib/bluewatch and user bluewatch"
    run rm -rf --one-file-system /opt/bluewatch /var/lib/bluewatch /etc/bluewatch
    getent passwd bluewatch >/dev/null && run userdel bluewatch
  else say "kept /opt/bluewatch, /var/lib/bluewatch and user bluewatch (--purge removes them)"; fi
  exit 0
fi

# ---------------------------------------------------------------- 1. preflight
[ -d "$FORK" ] || die "fork not found at $FORK"
WANT=$(forkgit rev-parse --verify "${COMMIT:-starlab}^{commit}") || die "commit ${COMMIT:-starlab} not in $FORK"
forkgit merge-base --is-ancestor "$PIN_UPSTREAM" "$WANT" || die "$WANT is not based on the audited pin $PIN_UPSTREAM"
BAD=$(forkgit log --format='%h %s' "$PIN_UPSTREAM..$WANT" | grep -v '^[0-9a-f]* Starlab: ' || true)
[ -z "$BAD" ] || die "commits on top of the pin that aren't Starlab patches (re-audit first):
$BAD"
SHORT=${WANT:0:12}
ok "fork commit $SHORT ($(forkgit log --oneline "$PIN_UPSTREAM..$WANT" | wc -l) Starlab patches on v2.1.0)"
PY=/usr/bin/python3
"$PY" -c 'import sys, venv; assert sys.version_info >= (3, 11)' || die "python3 >= 3.11 with venv needed"
[ -f /usr/share/ieee-data/oui.csv ] || die "ieee-data is missing (apt install ieee-data); vendor names come from it"
[ -e /sys/class/bluetooth/hci0 ] || die "no hci0"
ok "python $("$PY" -V | cut -d' ' -f2), ieee-data, hci0"

# ---------------------------------------------------------------- 2. user
if getent passwd bluewatch >/dev/null; then ok "user bluewatch"
else act "create system user bluewatch"
  run useradd --system --no-create-home --home-dir /var/lib/bluewatch --shell /usr/sbin/nologin \
    --comment "BlueWatch passive Bluetooth scanner" --user-group bluewatch
fi

# ---------------------------------------------------------------- 3. code
ensure_dir /opt/bluewatch 755 root:root
ensure_dir /etc/bluewatch 750 root:bluewatch
VENV=/opt/bluewatch/venv-$SHORT
LOCK_SHA=$(sha256sum "$HERE/requirements.lock" | cut -c1-16)
STAMP="$WANT lock:$LOCK_SHA"
if [ -f "$VENV/STARLAB-VERSION" ] && [ "$(cat "$VENV/STARLAB-VERSION")" = "$STAMP" ]; then ok "$VENV"
else
  act "build $VENV"
  if [ "$DRY_RUN" != 1 ]; then
    rm -rf --one-file-system "$VENV" "$VENV.src"
    mkdir -p "$VENV.src"
    forkgit archive "$WANT" | tar -x -C "$VENV.src"
    "$PY" -m venv "$VENV"
    "$VENV/bin/pip" install -q --disable-pip-version-check --require-hashes --only-binary=:all: \
      -r "$HERE/requirements.lock"
    "$VENV/bin/pip" install -q --disable-pip-version-check --no-deps --no-build-isolation "$VENV.src"
    rm -rf --one-file-system "$VENV.src"
    "$VENV/bin/python" -I -c 'import bluewatch.daemon, bluewatch.passive, meshtastic.serial_interface' || die "the new venv does not import"
    printf '%s\n' "$STAMP" > "$VENV/STARLAB-VERSION"
  fi
fi
if [ -s "$GATE_SECRET" ]; then ok "$GATE_SECRET (the gate's transmit key)"
else act "create $GATE_SECRET (the gate's transmit key, root only)"
  [ "$DRY_RUN" = 1 ] || { umask 077; head -c 32 /dev/urandom | od -An -tx1 | tr -d ' \n' > "$GATE_SECRET"; chmod 600 "$GATE_SECRET"; chown root:root "$GATE_SECRET"; }
fi
CUR=$(readlink /opt/bluewatch/venv 2>/dev/null || true)
CHANGED=0
if [ "$CUR" = "$VENV" ]; then ok "/opt/bluewatch/venv -> $VENV"
else act "/opt/bluewatch/venv -> $VENV (was ${CUR:-none})"; CHANGED=1
  run ln -sfn "$VENV" /opt/bluewatch/venv.new; run mv -Tf /opt/bluewatch/venv.new /opt/bluewatch/venv
fi
if [ "$CHANGED" = 1 ] || [ ! -f /opt/bluewatch/VERSION ]; then
  printf '%s\ninstalled %s\nupstream %s (v2.1.0)\n' "$STAMP" "$(date -u +%FT%TZ)" "$PIN_UPSTREAM" \
    | put_file /opt/bluewatch/VERSION 644 root:root
else ok "/opt/bluewatch/VERSION"; fi

# ---------------------------------------------------------------- 4. bluetoothd -E
ensure_dir "$(dirname "$DROPIN")" 755 root:root
put_file "$DROPIN" 644 root:root < "$HERE/systemd/bluetooth-experimental.conf"
if bluetoothd_experimental && monitor_api; then ok "bluetoothd runs with -E (AdvertisementMonitor available)"
else
  run systemctl daemon-reload
  restart_bluetooth "load the -E drop-in"
  if [ "$DRY_RUN" != 1 ]; then
    for _ in $(seq 15); do monitor_api && break; sleep 1; done
    monitor_api || die "bluetoothd restarted but AdvertisementMonitorManager1 is still missing"
    ok "AdvertisementMonitorManager1 available"
  fi
fi

# ---------------------------------------------------------------- 4b. the Meshtastic node (W10) on USB
put_file "$MESHNODE_RULES" 644 root:root < "$HERE/udev/61-starlab-meshnode.rules"
ensure_dir "$(dirname "$MESHNODE_REPLUG")" 755 root:root
put_file "$MESHNODE_REPLUG" 755 root:root < "$HERE/meshnode_replug.sh"
put_file "$MESHNODE_REPLUG_UNIT" 644 root:root < "$HERE/systemd/starlab-meshnode-replug.service"
if [ "$DRY_RUN" != 1 ]; then
  udevadm control --reload
  for t in /sys/class/tty/ttyACM*; do
    [ -e "$t" ] && udevadm trigger --action=change "$t" 2>/dev/null || true     # change: no replug unit runs
  done
  udevadm settle -t 10 || true
  if [ -e "$MESHNODE" ]; then
    ok "$MESHNODE -> $(readlink -f "$MESHNODE") ($(udevadm info -q property -n "$MESHNODE" | grep -c '^ID_MM_DEVICE_IGNORE=1') ModemManager-ignore flag)"
    holders=$(fuser "$(readlink -f "$MESHNODE")" 2>/dev/null | xargs -r ps -o pid=,user=,comm= -p 2>/dev/null || true)
    [ -z "$holders" ] || warn "something else has the node open: $holders"
  else warn "$MESHNODE missing: is the W10 plugged in (USB serial 44BD8DEBE7D0)? BlueWatch starts without it"; fi
fi

# ---------------------------------------------------------------- 5. service
before=$(sha256sum "$UNIT" 2>/dev/null || true)
put_file "$UNIT" 644 root:root < "$HERE/systemd/bluewatch.service"
[ "$before" = "$(sha256sum "$UNIT" 2>/dev/null || true)" ] || CHANGED=1
ensure_dir "$(dirname "$MONITORS_TOOL")" 755 root:root
put_file "$MONITORS_TOOL" 755 root:root < "$HERE/adv_monitors.py"
put_file "$MONITORS_DROPIN" 644 root:root < "$HERE/systemd/bluetooth-clear-monitors.conf"
run systemctl daemon-reload
if systemctl is-enabled -q bluewatch.service 2>/dev/null && [ -L "$WANTS_LINK" ]; then ok "bluewatch.service enabled (with bluetooth.service)"
else act "enable bluewatch.service (multi-user.target and bluetooth.service)"; run systemctl enable -q bluewatch.service; fi
BT_NRESTARTS0=$(systemctl show -p NRestarts --value bluetooth.service 2>/dev/null || echo 0)
counts=$(monitor_counts)
if [ "$CHANGED" = 1 ] || ! systemctl is-active -q bluewatch.service || [ -z "$counts" ] \
   || [ "${counts% *}" != "${counts#* }" ]; then
  [ -n "$counts" ] && [ "${counts% *}" != "${counts#* }" ] && say "passive monitors running: ${counts% *} of ${counts#* }"
  act "restart bluewatch.service as stop -> clear leftover advertisement monitors -> start"
  run systemctl stop bluewatch.service
  if [ "$DRY_RUN" != 1 ]; then "$MONITORS_TOOL" clear-when-powered --wait 5 | sed 's/^/            /'; fi
  run systemctl start bluewatch.service
else ok "bluewatch.service running the current version, ${counts% *} of ${counts#* } passive monitors running"; fi
if [ "$DRY_RUN" = 1 ]; then
  if /opt/starlab/venv/bin/python -c 'import aobs.bluetoothwatch.gate' 2>/dev/null; then
    act "would install $GROUP_DROPIN and $GATE_UNIT and start the gate (B2)"
  else say "B2 would be skipped: production Starlab has no aobs.bluetoothwatch yet"; fi
  say "dry run: nothing changed"; exit 0
fi

# ---------------------------------------------------------------- 6. quick checks
for _ in $(seq 30); do curl -s -o /dev/null -m 2 http://127.0.0.1:8755/ && break; sleep 1; done
curl -s -o /dev/null -m 2 -w '%{http_code}' http://127.0.0.1:8755/ | grep -q '^[23]' \
  && ok "web answers on 127.0.0.1:8755" || warn "web on 127.0.0.1:8755 does not answer"
L=$(ss -Hltn '( sport = :8755 or sport = :9199 )' | awk '{print $4}' | sort | tr '\n' ' ')
[ "$L" = "127.0.0.1:8755 127.0.0.1:9199 " ] && ok "listening on $L" || warn "listeners: '$L' (want 127.0.0.1:8755 127.0.0.1:9199 only)"
sleep 5
if [ "$(systemctl show -p NRestarts --value bluetooth.service)" != "$BT_NRESTARTS0" ]; then
  systemctl disable --now bluewatch.service
  die "bluetoothd crashed after bluewatch started; stopped and disabled bluewatch. journalctl -u bluetooth -n 30"
fi
ok "bluetoothd still running (no automatic restarts)"
# the scan-start line of the running BlueWatch (this start, or an earlier one when it wasn't restarted)
started=""
for _ in $(seq 30); do
  inv=$(systemctl show -p InvocationID --value bluewatch.service)
  started=$(journalctl -o cat --no-pager "_SYSTEMD_INVOCATION_ID=$inv" 2>/dev/null \
            | { grep "Continuous passive BLE scan started" || true; } | tail -1)
  [ -n "$started" ] && break
  sleep 1
done
if [ -n "$started" ]; then ok "$started (since $(systemctl show -p ActiveEnterTimestamp --value bluewatch.service))"
else warn "the running BlueWatch has not started its passive scan: journalctl -u bluewatch -n 50"; fi
counts=""
for _ in $(seq 20); do counts=$(monitor_counts); [ -n "$counts" ] && [ "${counts% *}" != 0 ] && break; sleep 1; done
if [ -n "$counts" ] && [ "${counts% *}" = "${counts#* }" ]; then ok "passive monitors: all ${counts#* } running"
elif [ -n "$counts" ]; then
  warn "passive monitors: only ${counts% *} of ${counts#* } running. Devices that match only the others are missed.
            journalctl -u bluetooth -n 40 (\"Failed to Add Adv Patterns Monitor\"); sudo $MONITORS_TOOL features"
else warn "BlueWatch's metrics don't report passive monitors (127.0.0.1:9199): is the fork older than 63e94b5?"; fi

# ---------------------------------------------------------------- 7. Starlab access (B2)
if /opt/starlab/venv/bin/python -c 'import aobs.bluetoothwatch.gate, aobs.web.bluetoothwatch_api' 2>/dev/null; then
  ensure_dir "$(dirname "$GROUP_DROPIN")" 755 root:root
  put_file "$GROUP_DROPIN" 644 root:root < "$HERE/systemd/starlab-bluewatch-group.conf"
  if [ ${#LOGINS[@]} = 0 ]; then act "(dry run) keep $GATE_LOGINS as it is"   # only a dry run without sudo gets here
  else { echo "# Tailnet logins (Tailscale-User-Login) allowed through the Bluetooth watch gate, https:8445."
    echo "# Written by deploy/bluewatch/setup-bluewatch.sh; change it with --allow-login."
    printf 'allowed_logins = [%s]\n' "$(printf '"%s", ' "${LOGINS[@]}" | sed 's/, $//')"; } \
    | put_file "$GATE_LOGINS" 640 root:starlab; fi
  gbefore=$(sha256sum "$GATE_UNIT" 2>/dev/null; sha256sum "$GATE_LOGINS")
  put_file "$GATE_UNIT" 644 root:root < "$HERE/systemd/starlab-bluewatch-gate.service"
  systemctl daemon-reload
  systemctl enable -q starlab-bluewatch-gate.service
  if [ "$gbefore" != "$(sha256sum "$GATE_UNIT"; sha256sum "$GATE_LOGINS")" ] || ! systemctl is-active -q starlab-bluewatch-gate.service; then
    act "(re)start starlab-bluewatch-gate.service"; systemctl restart starlab-bluewatch-gate.service
  else ok "starlab-bluewatch-gate.service running"; fi
  sleep 2
  code=$(curl -s -o /dev/null -m 3 -w '%{http_code}' --unix-socket "$GATE_SOCK" http://gate/ || true)
  [ "$code" = 403 ] && ok "gate answers 403 to a request without a tailnet login ($GATE_SOCK)" \
                    || warn "gate on $GATE_SOCK gave '$code' (want 403): journalctl -u starlab-bluewatch-gate -n 30"
  ok "gate allows: ${LOGINS[*]}"
  if starlab_has_group; then ok "starlab.service can read BlueWatch's database (group bluewatch)"
  else say "starlab.service gets the bluewatch group at its next restart (with the Starlab deploy, outside a pass);"
       say "until then the Bluetooth page says it can't read the database"; fi
  say "Tailscale Serve (once): sudo tailscale serve --bg --https=8445 unix:$GATE_SOCK"
else
  say "B2 skipped: production Starlab has no aobs.bluetoothwatch yet (deploy Starlab with it, then re-run this)"
fi

# ---------------------------------------------------------------- 8. Meshtastic node -> Mesh page (Node connection)
if [ "$DRY_RUN" = 1 ]; then say "dry run: would set Node connection > Meshtastic to $MESHNODE"
elif [ -e "$MESHNODE" ]; then
  python3 -I "$HERE/mesh_settings.py" --gate-secret "$GATE_SECRET" --meshtastic "$MESHNODE" | sed 's/^/        /' \
    || warn "could not set BlueWatch's Meshtastic node (is bluewatch.service up?)"
  for _ in $(seq 30); do
    st=$(curl -s -m 3 http://127.0.0.1:8755/api/lora-feed | python3 -I -c 'import json,sys; print(json.load(sys.stdin)["status"].get("meshtastic",""))' 2>/dev/null || true)
    case "$st" in off|""|*retrying*|connecting*) sleep 2 ;; *) break ;; esac
  done
  say "BlueWatch Mesh, Meshtastic node: ${st:-no answer}"
else say "Meshtastic node skipped: $MESHNODE not there (plug the W10 in and re-run)"; fi
say "done. Next: sudo $HERE/check-bluewatch.sh"
