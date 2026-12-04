#!/usr/bin/env bash
# Prove the installed BlueWatch is locked down and only listens (spec B1 tests). Changes nothing except:
# it restarts bluewatch.service, and bluetooth.service once (only in a quiet window, for the survival test).
#
#   sudo deploy/bluewatch/check-bluewatch.sh [--seconds N] [--no-bt-restart] [--force-bt-restart]
#
#  1. sandbox      systemd properties of the unit (no capabilities, PrivateDevices, IPAddressDeny, ...)
#  2. listeners    only 127.0.0.1:8755 and 127.0.0.1:9199; the LAN and tailnet addresses don't answer
#  3. devices      the unit's /dev has no USB bus, serial or hidraw nodes (so no SDR)
#  4. network      a process in the unit's cgroup, as user bluewatch, reaches 127.0.0.1:8755 but not
#                  the internet, the LAN or the tailnet (the same requests outside it work)
#  5. btmon        HCI trace for N seconds (default 600) from a fresh start of bluewatch: it must set up a
#                  passive scan and never scan actively, inquire, or connect (btmon_check.py)
#  6. scanning     new sightings in the database during the trace, and every passive monitor running
#                  (bluewatch_passive_monitors_active = _expected: bluetoothd answered Activate for each)
#  7. bt restart   inside the trace: restart bluetooth.service; the leftover-monitor cleanup must run, bluewatch
#                  must be restarted with it (BindsTo), run every monitor again and scan within 2 min;
#                  paired devices and audio sinks compared before/after
#  8. bluetoothd   did not crash during the window, and refused none of BlueWatch's monitors (a monitor
#                  over 7 patterns crashes bluetoothd 5.85: this caught it on 2026-12-03)
# Results (trace, report) go to /var/tmp/bluewatch-check-<time>/, readable by tommy.
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
. "$HERE/lib.sh"

SECONDS_WANTED=600; BT_RESTART=1; FORCE_BT=0
while [ $# -gt 0 ]; do
  parse_common_flag "$1" && { shift; continue; }
  case "$1" in
    --seconds) SECONDS_WANTED=${2:?}; shift 2 ;;
    --no-bt-restart) BT_RESTART=0; shift ;;
    --force-bt-restart) FORCE_BT=1; shift ;;
    *) die "unknown argument $1 (see --help)" ;;
  esac
done
[ "$(id -u)" = 0 ] || die "run it with sudo"
systemctl is-active -q bluewatch.service || die "bluewatch.service is not running (run setup-bluewatch.sh)"

OUT=/var/tmp/bluewatch-check-$(date +%Y%m%d-%H%M%S); mkdir -p "$OUT"
REPORT=$OUT/report.txt
PASSES=0; FAILS=0
pass() { ok "PASS  $*"; echo "PASS  $*" >> "$REPORT"; PASSES=$((PASSES+1)); }
fail() { warn "FAIL  $*"; echo "FAIL  $*" >> "$REPORT"; FAILS=$((FAILS+1)); }
summary() { chown -R tommy:tommy "$OUT" 2>/dev/null || true; say "$PASSES passed, $FAILS failed. Report and trace: $OUT"; }
# Anything that stops the script early is a FAIL with its line, followed by the summary: never a silent exit.
on_error() {
  trap - ERR
  fail "check-bluewatch.sh stopped at line $1 (exit $2): $3"
  summary
  exit 1
}
trap 'on_error $LINENO $? "$BASH_COMMAND"' ERR
DB=/var/lib/bluewatch/bluewatch.db
sightings_since() {   # sightings_since ISO-LOCAL-TIME -> count (database read-only)
  python3 -I - "$DB" "$1" <<'PY'
import sqlite3, sys
c = sqlite3.connect(f"file:{sys.argv[1]}?mode=ro", uri=True, timeout=10)
print(c.execute("SELECT COUNT(*) FROM sightings WHERE timestamp >= ?", (sys.argv[2],)).fetchone()[0])
PY
}
now_local() { date +%Y-%m-%dT%H:%M:%S; }
in_unit() {   # in_unit CMD...: run inside bluewatch.service's cgroup as user bluewatch
  local cg; cg=$(systemctl show -p ControlGroup --value bluewatch.service)
  sh -c 'echo $$ > "/sys/fs/cgroup$0/cgroup.procs" && exec setpriv --reuid=bluewatch --regid=bluewatch --clear-groups --no-new-privs "$@"' "$cg" "$@"
}

# ---------------------------------------------------------------- 1. sandbox
props=$(systemctl show bluewatch.service -p User -p CapabilityBoundingSet -p AmbientCapabilities -p NoNewPrivileges \
  -p PrivateDevices -p DevicePolicy -p PrivateTmp -p ProtectSystem -p ProtectHome -p ReadWritePaths \
  -p IPAddressDeny -p IPAddressAllow -p RestrictAddressFamilies)
echo "$props" > "$OUT/unit-properties.txt"
want() { grep -qx "$1" <<<"$props" && pass "unit: $1" || fail "unit: want $1, have $(grep "^${1%%=*}=" <<<"$props")"; }
want "User=bluewatch"; want "CapabilityBoundingSet="; want "AmbientCapabilities="; want "NoNewPrivileges=yes"
want "PrivateDevices=yes"; want "DevicePolicy=closed"; want "PrivateTmp=yes"; want "ProtectSystem=strict"
want "ProtectHome=yes"; want "ReadWritePaths=/var/lib/bluewatch"
grep -q '^IPAddressDeny=0.0.0.0/0 ::/0$' <<<"$props" && pass "unit: IPAddressDeny=any" || fail "unit: IPAddressDeny is $(grep ^IPAddressDeny <<<"$props")"
grep -q '^IPAddressAllow=.*127.0.0.0/8.*::1/128' <<<"$props" && pass "unit: IPAddressAllow=localhost" || fail "unit: IPAddressAllow is $(grep ^IPAddressAllow <<<"$props")"
systemd-analyze security bluewatch.service --no-pager > "$OUT/systemd-analyze-security.txt" 2>&1 || true
say "exposure: $(tail -1 "$OUT/systemd-analyze-security.txt")"

# ---------------------------------------------------------------- 2. listeners
PID=$(systemctl show -p MainPID --value bluewatch.service)
L=$(ss -Hltnp | { grep "pid=$PID," || true; } | awk '{print $4}' | sort | tr '\n' ' ')
[ "$L" = "127.0.0.1:8755 127.0.0.1:9199 " ] && pass "listens only on $L" || fail "listeners: '$L'"
for ip in $(ip -4 -o addr show scope global | awk '{print $4}' | cut -d/ -f1); do
  for port in 8755 9199; do
    code=$(curl -s -o /dev/null -m 3 -w '%{http_code}' "http://$ip:$port/" || true)
    [ "$code" = 000 ] && pass "$ip:$port does not answer" || fail "$ip:$port answered HTTP $code"
  done
done

if systemctl is-active -q starlab-bluewatch-gate.service; then      # B2 login gate
  GPID=$(systemctl show -p MainPID --value starlab-bluewatch-gate.service)
  GL=$(ss -Hltnp | { grep "pid=$GPID," || true; } | awk '{print $4}' | tr '\n' ' ')     # none is right
  [ -z "$GL" ] && pass "gate has no TCP listener" || fail "gate listens on TCP: '$GL'"
  m=$(stat -c '%a %U' "$GATE_SOCK" 2>/dev/null; stat -c '%a' "$(dirname "$GATE_SOCK")" 2>/dev/null || true)
  [ "$(echo $m)" = "600 starlab 700" ] && pass "gate socket 0600 starlab in a 0700 directory" || fail "gate socket/dir: $(echo $m)"
  code=$(runuser -u nobody -- curl -s -o /dev/null -m 3 -w '%{http_code}' --unix-socket "$GATE_SOCK" http://gate/ 2>/dev/null || true)
  [ "$code" = 000 ] && pass "another local account cannot open the gate socket" || fail "user nobody reached the gate ($code)"
  for who in "" "someone-else@example.com"; do
    code=$(curl -s -o /dev/null -m 3 -w '%{http_code}' --unix-socket "$GATE_SOCK" ${who:+-H "Tailscale-User-Login: $who"} http://gate/ || true)
    [ "$code" = 403 ] && pass "gate: tailnet login '${who:-none}' -> 403" || fail "gate: tailnet login '${who:-none}' gave $code"
  done
  me=$({ grep -oE '"[^"]+@[^"]+"' "$GATE_LOGINS" || true; } | head -1 | tr -d '"')
  code=$(curl -s -o /dev/null -m 3 -w '%{http_code}' --unix-socket "$GATE_SOCK" -H "Tailscale-User-Login: $me" http://gate/ || true)
  [ "$code" = 401 ] && pass "gate: $me without a Starlab session -> 401" || fail "gate: $me without a session gave $code"
else say "login gate not installed yet (B2): skipped its checks"; fi

# ---------------------------------------------------------------- 3. devices
DEVS=$({ /usr/bin/nsenter -t "$PID" -m -- ls -R /dev 2>&1 || true; } | tr '\n' ' ')
echo "$DEVS" > "$OUT/unit-dev.txt"
if /usr/bin/nsenter -t "$PID" -m -- test -e /dev/bus/usb; then fail "the unit can see /dev/bus/usb"
else pass "no /dev/bus/usb in the unit"; fi
if grep -qE 'ttyUSB|ttyACM|hidraw|swradio' <<<"$DEVS"; then fail "USB-backed nodes visible: $DEVS"
else pass "no ttyUSB/ttyACM/hidraw/swradio nodes in the unit"; fi

# ---------------------------------------------------------------- 4. network
code=$(in_unit curl -s -o /dev/null -m 5 -w '%{http_code}' http://127.0.0.1:8755/ || true)
[[ "$code" =~ ^[23] ]] && pass "inside the unit: 127.0.0.1:8755 reachable ($code)" || fail "inside the unit: 127.0.0.1:8755 gave '$code'"
for target in https://1.1.1.1/ https://ntfy.sh/ https://api.macvendors.com/ http://192.168.4.1/ http://100.100.105.88:8443/; do
  outside=$(curl -s -o /dev/null -m 5 -w '%{http_code}' -k "$target" || true)
  inside=$(in_unit curl -s -o /dev/null -m 5 -w '%{http_code}' -k "$target" 2>/dev/null || true)
  if [ "$inside" = 000 ] || [ -z "$inside" ]; then pass "inside the unit: $target blocked (outside: $outside)"
  else fail "inside the unit: $target answered $inside"; fi
done
say "note: DNS still resolves inside the unit (127.0.0.53 is loopback); BlueWatch makes no lookups to resolve"

# ---------------------------------------------------------------- 5-7. btmon window
say "btmon for ${SECONDS_WANTED}s, from a fresh start of bluewatch"
BT_NRESTARTS0=$(systemctl show -p NRestarts --value bluetooth.service)
btmon -w "$OUT/trace.btsnoop" >/dev/null 2>&1 & BTMON=$!
trap 'kill -INT $BTMON 2>/dev/null || true' EXIT
sleep 2
T0=$(now_local); START=$(date +%s)
systemctl restart bluewatch.service
sleep 60
n=$(sightings_since "$T0")
[ "$n" -ge 10 ] && pass "scanning: $n sightings in the first minute" || fail "only $n sightings in the first minute after start (expect dozens)"
check_monitors() {   # $1: when
  local c; c=$(monitor_counts)
  if [ -z "$c" ]; then fail "passive monitors $1: BlueWatch's metrics don't report them (fork older than 63e94b5?)"
  elif [ "${c% *}" = "${c#* }" ] && [ "${c#* }" != 0 ]; then pass "passive monitors $1: all ${c#* } running"
  else fail "passive monitors $1: only ${c% *} of ${c#* } running (journal-bluetooth.txt: Failed to Add Adv Patterns Monitor)"; fi
}
check_monitors "after start"

if [ "$BT_RESTART" = 1 ]; then
  if [ "$FORCE_BT" = 1 ] || quiet_window 15 >/dev/null; then
    before=$(bt_audio_snapshot)
    T1=$(now_local); say "restart bluetooth.service (survival test)"
    BW_INV0=$(systemctl show -p InvocationID --value bluewatch.service)
    systemctl restart bluetooth.service
    ok=0
    for _ in $(seq 24); do
      sleep 5
      if systemctl is-active -q bluewatch.service && [ "$(sightings_since "$T1")" -gt 0 ]; then ok=1; break; fi
    done
    [ "$ok" = 1 ] && pass "bluewatch scans again after a bluetooth.service restart ($(sightings_since "$T1") sightings)" \
                  || fail "no sightings within 2 min of the bluetooth.service restart"
    [ "$(systemctl show -p InvocationID --value bluewatch.service)" != "$BW_INV0" ] \
      && pass "bluewatch was restarted with bluetooth.service (BindsTo), so it registered with the new bluetoothd" \
      || fail "bluewatch kept running across the bluetooth.service restart: its monitors died with the old bluetoothd"
    cleared=$(journalctl -u bluetooth --since "$T1" -o cat --no-pager 2>/dev/null \
              | { grep "starlab-bluewatch: " || true; } | tail -1)
    case "$cleared" in
      *"cleared advertisement monitors"*"rc=0"*) pass "leftover advertisement monitors cleared at bluetoothd start" ;;
      "") fail "the bluetooth.service cleanup (starlab-bluewatch-monitors.conf) left no journal line" ;;
      *) fail "leftover monitor cleanup: ${cleared#starlab-bluewatch: }" ;;
    esac
    check_monitors "after the bluetooth.service restart"
    sleep 5; after=$(bt_audio_snapshot)
    if [ "$before" = "$after" ]; then pass "paired devices and audio sinks unchanged by the bluetooth restart"
    else fail "paired devices or audio sinks changed: $(diff <(echo "$before") <(echo "$after") | tr '\n' ' ')"; fi
    printf '%s\n--- after\n%s\n' "$before" "$after" > "$OUT/bt-audio-snapshot.txt"
  else
    say "a recording is due: skipped the bluetooth.service restart test (re-run later, or --force-bt-restart)"
    echo "SKIP  bluetooth.service restart (recording due)" >> "$REPORT"
  fi
fi

left=$(( SECONDS_WANTED - ($(date +%s) - START) ))
[ "$left" -gt 0 ] && { say "tracing $left s more"; sleep "$left"; }
kill -INT $BTMON; wait $BTMON 2>/dev/null || true; trap - EXIT
btmon -r "$OUT/trace.btsnoop" > "$OUT/trace.txt" 2>&1 || true
python3 -I "$HERE/btmon_check.py" "$OUT/trace.txt" > "$OUT/btmon-check.json" || true
rc=0; line=$(python3 -I "$HERE/btmon_check.py" --summary "$OUT/trace.txt") || rc=$?
case $rc in
  0) pass "btmon: $line" ;;
  1) fail "btmon: $line" ;;
  *) fail "btmon inconclusive: $line" ;;
esac
journalctl -u bluewatch --since "@$START" -o short-iso --no-pager > "$OUT/journal.txt" 2>&1 || true
journalctl -u bluetooth --since "@$START" -o short-iso --no-pager > "$OUT/journal-bluetooth.txt" 2>&1 || true
journalctl -u bluewatch --since "@$START" -o cat | grep -E "passive BLE scan|Local IEEE" | sed 's/^/            /' || true

# ---------------------------------------------------------------- 8. bluetoothd health
crashes=$(grep -cE 'buffer overflow detected|code=dumped|Failed with result' "$OUT/journal-bluetooth.txt" || true)
autorestarts=$(( $(systemctl show -p NRestarts --value bluetooth.service) - BT_NRESTARTS0 ))
if [ "$crashes" = 0 ] && [ "$autorestarts" -le 0 ]; then pass "bluetoothd did not crash during the check"
else fail "bluetoothd crashed during the check ($crashes journal lines, $autorestarts automatic restarts): see journal-bluetooth.txt"; fi
refused=$(grep -c 'Failed to Add Adv Patterns Monitor' "$OUT/journal-bluetooth.txt" || true)
[ "$refused" = 0 ] && pass "bluetoothd accepted every passive monitor" \
                   || fail "bluetoothd refused $refused passive monitor(s): see journal-bluetooth.txt"

trap - ERR
summary
[ "$FAILS" = 0 ]
