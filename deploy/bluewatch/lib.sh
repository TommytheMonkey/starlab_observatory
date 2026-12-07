# Shared helpers for deploy/bluewatch/*.sh (sourced, not run). Same conventions as deploy/brain/lib.sh:
# DRY_RUN=1 prints what would change and changes nothing; every helper is idempotent.

say()  { printf '%s  %s\n' "$(date '+%H:%M:%S')" "$*"; }
ok()   { say "ok      $*"; }
act()  { say "CHANGE  $*"; }
warn() { say "WARNING $*"; }
die()  { say "STOPPED: $*"; exit 1; }

# run CMD...: run it, or show it in a dry run
run() {
  if [ "${DRY_RUN:-0}" = 1 ]; then say "dry-run   would run: $*"; else "$@"; fi
}

# put_file PATH MODE OWNER:GROUP  (content on stdin): write atomically when content, mode or owner differ
put_file() {
  local path=$1 mode=$2 owner=$3 tmp
  tmp=$(mktemp); cat > "$tmp"
  if [ -f "$path" ] && cmp -s "$tmp" "$path" \
     && [ "$(stat -c '%a %U:%G' "$path")" = "$(printf '%o' "0$mode") $owner" ]; then
    ok "$path"; rm -f "$tmp"; return 0
  fi
  if [ "${DRY_RUN:-0}" = 1 ]; then
    act "would write $path ($mode $owner)"
    if [ -r "$path" ]; then diff -u "$path" "$tmp" | sed 's/^/            /' || true
    else sed 's/^/            + /' "$tmp"; fi
    rm -f "$tmp"; return 0
  fi
  act "write $path ($mode $owner)"
  install -m "$mode" -o "${owner%%:*}" -g "${owner##*:}" "$tmp" "$path.new.$$"
  mv -f "$path.new.$$" "$path"; rm -f "$tmp"
}

# ensure_dir PATH MODE OWNER:GROUP
ensure_dir() {
  local path=$1 mode=$2 owner=$3
  if [ -d "$path" ] && [ "$(stat -c '%a %U:%G' "$path")" = "$(printf '%o' "0$mode") $owner" ]; then ok "$path/"; return 0; fi
  act "directory $path ($mode $owner)"
  run install -d -m "$mode" -o "${owner%%:*}" -g "${owner##*:}" "$path"
}

parse_common_flag() {
  case "$1" in
    --dry-run|-n) DRY_RUN=1; return 0 ;;
    -h|--help) sed -n '2,/^set -/p' "$0" | sed 's/^# \{0,1\}//; /^set -/d'; exit 0 ;;
  esac
  return 1
}

# ---- BlueWatch-specific

PIN_UPSTREAM=dfb225d1f1fbdea60ddfb5bada862e2a95c84c64   # PolarPatch/BlueWatch v2.1.0, audited in docs/bluewatch/B0-audit.md
FORK=${BLUEWATCH_FORK:-/home/tommy/forks/bluewatch.git}
DROPIN=/etc/systemd/system/bluetooth.service.d/starlab-experimental.conf
UNIT=/etc/systemd/system/bluewatch.service
UPCOMING=/usr/local/bin/starlab-upcoming
GATE_UNIT=/etc/systemd/system/starlab-bluewatch-gate.service
GROUP_DROPIN=/etc/systemd/system/starlab.service.d/bluewatch-group.conf
MONITORS_DROPIN=/etc/systemd/system/bluetooth.service.d/starlab-bluewatch-monitors.conf
MONITORS_TOOL=/usr/local/libexec/starlab-bluewatch-adv-monitors
WANTS_LINK=/etc/systemd/system/bluetooth.service.wants/bluewatch.service
# "active expected" passive monitor counts from BlueWatch's metrics (empty if it doesn't answer)
monitor_counts() {
  { curl -s -m 3 http://127.0.0.1:9199/metrics 2>/dev/null || true; } | awk '
    $1 == "bluewatch_passive_monitors_active" {a = $2} $1 == "bluewatch_passive_monitors_expected" {e = $2}
    END {if (e != "") printf "%d %d\n", a, e}'
}
# Tommy's Meshnology W10 (Meshtastic node !8debe7d0) on USB, the one device bluewatch.service may open
MESHNODE=/dev/starlab-meshnode
MESHNODE_ID="303a:1001 44BD8DEBE7D0"     # vid:pid serial
MESHNODE_RULES=/etc/udev/rules.d/61-starlab-meshnode.rules
MESHNODE_REPLUG=/usr/local/libexec/starlab-meshnode-replug
MESHNODE_REPLUG_UNIT=/etc/systemd/system/starlab-meshnode-replug.service
GATE_SECRET=/etc/bluewatch/gate.secret  # the login gate's transmit key (root 0600; both units get it as a credential)
GATE_LOGINS=/etc/starlab/bluewatch-gate.toml
GATE_SOCK=/run/starlab-bluewatch-gate/gate.sock
# This station's own addresses (emergency hop, brain, LAN), kept out of the repo: see deploy/access/access.example.env
SITE_ENV=/etc/starlab/access.env
load_site_env() { if [ -r "$SITE_ENV" ]; then . "$SITE_ENV"; fi; }
# Tailnet logins for the gates come from --allow-login/--login or the gate TOML already installed: no built-in default.
# gate_logins FILE: the logins listed in FILE, one per line (nothing if it is missing or unreadable)
gate_logins() { [ -r "$1" ] && { grep -oE '"[^"]+@[^"]+"' "$1" || true; } | tr -d '"' || true; }

forkgit() { git -c safe.directory="$FORK" -C "$FORK" "$@"; }

bluetoothd_experimental() { pgrep -a -x bluetoothd | grep -q -- ' -E\b\| --experimental'; }
monitor_api() { busctl --system introspect org.bluez /org/bluez/hci0 2>/dev/null | grep -q AdvertisementMonitorManager1; }

# starlab_has_group: 0 when the running broker already has the bluewatch group
starlab_has_group() {
  local pid gid; pid=$(systemctl show -p MainPID --value starlab.service); gid=$(getent group bluewatch | cut -d: -f3)
  [ -n "$gid" ] && [ "${pid:-0}" != 0 ] && awk '/^Groups:/{for(i=2;i<=NF;i++) print $i}' "/proc/$pid/status" | grep -qx "$gid"
}

# quiet_window MIN: 0 when nothing records now or within MIN minutes (Starlab's schedule reader)
quiet_window() {
  [ -x "$UPCOMING" ] || { warn "$UPCOMING missing; cannot read the schedule"; return 1; }
  if [ "$(id -u)" = 0 ]; then runuser -u starlab -- "$UPCOMING" --quiet "$1"
  else sudo -n -u starlab "$UPCOMING" --quiet "$1"; fi   # dry runs as tommy (sudoers allows just this)
}

# bt_audio_snapshot: what a bluetooth.service restart must not change. Paired devices with their
# Paired/Bonded/Trusted/Blocked state, and the audio sinks of every logged-in desktop session.
bt_audio_snapshot() {
  local mac uid user
  for mac in $(timeout 10 bluetoothctl devices Paired 2>/dev/null | awk '{print $2}'); do
    printf 'paired %s %s\n' "$mac" "$(timeout 10 bluetoothctl info "$mac" 2>/dev/null \
      | awk -F': ' '/^[ \t]*(Name|Paired|Bonded|Trusted|Blocked):/{gsub(/^[ \t]+/,"",$1); printf "%s=%s ", $1, $2}')"
  done
  for d in /run/user/*; do
    uid=${d##*/}; user=$(getent passwd "$uid" | cut -d: -f1); [ -S "$d/pipewire-0" ] || continue
    { runuser -u "$user" -- env XDG_RUNTIME_DIR="$d" timeout 10 wpctl status 2>/dev/null || true; } \
      | sed -n '/^Audio/,/^Video/p' | sed -n '/Sinks:/,/Sources:/p' | grep -E '[0-9]+\.' \
      | sed -E 's/^[^0-9]*[0-9]+\. +//; s/ +\[vol:.*//; s/^/sink '"$user"' /' || true
  done
  return 0
}
