#!/usr/bin/env bash
# 2m Sats (aobs.sats2m, Watches › 2m Sats): the 2 m amateur satellites on OBS-R05, booked through Starlab's scheduler,
# Direwolf on 144.390 between passes; receive only. Needs a Starlab with aobs.sats2m installed first
# (upgrade-from-head.sh). Run again after an upgrade: it reinstalls the unit and restarts the watch.
#
#   sudo deploy/sats2m/setup-sats2m.sh [--dry-run] [--clear-legacy-adsb-serial]
#
#   1. gr-satellites (AO-73 telemetry) from Ubuntu's package, if missing (apt; it adds no GNU Radio upgrade here).
#   2. /data/archive/2m-sats (tommy, 750) and ~tommy/.config/starlab/sats2m.toml (from deploy/sats2m.example.toml)
#      if it doesn't exist yet.
#   3. R05 leaves the SSTV watch: its [[sstvwatch.watchers]] block is removed from ~tommy/.config/starlab/sstvwatch.toml
#      (copy: sstvwatch.toml.bak-2m-sats; nothing else in the file changes, checked by parsing it) and
#      starlab-sstv-watch restarted, which pauses R10's HF rotation for a few seconds. Only when no booking on R05 or
#      R10 is under way or due within GUARD_MIN minutes (waits up to 45 min for that, else stops before changing it).
#   4. [legacy] adsb_serial in /etc/starlab/starlab.toml: reported. With --clear-legacy-adsb-serial and it naming
#      OBS-R05, it is blanked (copy: starlab.toml.bak-2m-sats) and starlab.service restarted in the same quiet window
#      as step 3 (no booking on ANY receiver within GUARD_MIN minutes, none ended in the last 10).
#   5. starlab-sats2m.service installed and (re)started. R05 is already lendable ([broker] receivers).
# --dry-run: reports what it would do and changes nothing.
set -euo pipefail
HERE=$(cd "$(dirname "$0")/../.." && pwd)
PY=/opt/starlab/venv/bin/python3
CFG=/home/tommy/.config/starlab/sats2m.toml
SSTV=/home/tommy/.config/starlab/sstvwatch.toml
STARLAB_TOML=/etc/starlab/starlab.toml
DATA=/data/archive/2m-sats
UNIT=/etc/systemd/system/starlab-sats2m.service
RX=OBS-R05
HF=OBS-R10
GUARD_MIN=${GUARD_MIN:-20}
DRY=0; ADSB=0
for a in "$@"; do
  case "$a" in
    --dry-run) DRY=1 ;;
    --clear-legacy-adsb-serial) ADSB=1 ;;
    *) echo "unknown option $a"; exit 2 ;;
  esac
done
say() { printf '%s  %s\n' "$(date '+%H:%M:%S')" "$*"; }
die() { say "STOPPED: $*"; exit 1; }
run() { if [ "$DRY" = 1 ]; then say "dry run: would $*"; else "$@"; fi; }
[ "$(id -u)" = 0 ] || die "run it with sudo"
"$PY" -c 'import aobs.sats2m.daemon' 2>/dev/null || die "the installed Starlab has no aobs.sats2m yet: upgrade it first"
for b in direwolf /usr/local/bin/rtl_fm rtl_eeprom uhubctl; do command -v "$b" >/dev/null || die "$b is missing"; done
grep -qx "$RX" <("$PY" -c 'import sys,tomllib; print("\n".join(tomllib.load(open(sys.argv[1],"rb")).get("broker",{}).get("receivers",[])))' "$STARLAB_TOML") \
  || die "$RX is not in [broker] receivers of $STARLAB_TOML"

# ---- 1. gr-satellites
if [ -x /usr/bin/gr_satellites ]; then say "gr-satellites: $(dpkg-query -W -f='${Version}' gr-satellites 2>/dev/null || echo installed)"
else
  say "installing gr-satellites (Ubuntu package)"
  if [ "$DRY" = 1 ]; then apt-get install -s gr-satellites | grep -E '^(Inst|Remv)' || true
  else DEBIAN_FRONTEND=noninteractive apt-get install -y gr-satellites >/dev/null; fi
fi

# ---- 2. data dir and settings
run install -d -o tommy -g tommy -m 750 "$DATA"
if [ -f "$CFG" ]; then say "$CFG exists: kept"
else run install -o tommy -g tommy -m 640 "$HERE/deploy/sats2m.example.toml" "$CFG"; fi

# ---- quiet window (steps 3 and 4 restart services)
TOKEN_FILE=$("$PY" -c 'from aobs.config import load_config; print(load_config("/etc/starlab/starlab.toml").section("broker")["token_file"])')
busy() {   # $1: receivers to watch ("" = all)
  "$PY" - "$TOKEN_FILE" "$GUARD_MIN" "$1" <<'PY'
import datetime as dt, json, sys, urllib.parse, urllib.request
now = dt.datetime.now(dt.timezone.utc)
tok = open(sys.argv[1]).read().strip().splitlines()[0].split("=", 1)[-1].strip().strip("'\"")
only = set(filter(None, sys.argv[3].split(",")))
q = urllib.parse.urlencode({"status": "scheduled,preparing,recording", "hours_back": 1, "hours_ahead": 2})
try:
    req = urllib.request.Request(f"http://127.0.0.1:8751/v1/jobs?{q}", headers={"Authorization": f"Bearer {tok}"})
    jobs = json.load(urllib.request.urlopen(req, timeout=10)).get("jobs", [])
except Exception as exc:  # noqa: BLE001 - cannot see the schedule: not quiet
    print(f"cannot read the schedule ({exc})"); sys.exit()
for j in jobs:
    if only and j.get("receiver_id") not in only:
        continue
    a = dt.datetime.fromisoformat(str(j["reservation_start"]).replace("Z", "+00:00"))
    b = dt.datetime.fromisoformat(str(j["reservation_end"]).replace("Z", "+00:00"))
    a, b = (x if x.tzinfo else x.replace(tzinfo=dt.timezone.utc) for x in (a, b))
    if a - dt.timedelta(minutes=float(sys.argv[2])) < now < b + dt.timedelta(minutes=10):
        print(f"{j.get('job_name')} on {j.get('receiver_id')} is reserved {a:%H:%M}-{b:%H:%M} UTC"); break
PY
}
wait_quiet() {   # $1 receivers ("" = all)
  local deadline=$(( $(date +%s) + 45 * 60 )) last="" why
  while why=$(busy "$1") && [ -n "$why" ]; do
    [ "$why" != "$last" ] && say "waiting for a quiet moment: $why"; last=$why
    [ "$(date +%s)" -lt "$deadline" ] || die "no quiet moment in 45 min; nothing changed in steps 3-5"
    sleep 15
  done
}

# ---- 3. R05 leaves the SSTV watch
SSTV_CHANGE=0
if "$PY" -c 'import sys,tomllib; sys.exit(0 if any(w.get("receiver")==sys.argv[2] for w in tomllib.load(open(sys.argv[1],"rb")).get("sstvwatch",{}).get("watchers",[])) else 1)' "$SSTV" "$RX"; then
  SSTV_CHANGE=1
  NEW=$(mktemp); trap 'rm -f "$NEW"' EXIT
  "$PY" -m aobs.sats2m.handover sstv "$SSTV" "$RX" > "$NEW" || die "could not make the sstvwatch.toml edit"
  say "sstvwatch.toml: removing the $RX watcher (diff below; $HF stays)"
  diff -u "$SSTV" "$NEW" || true
else say "sstvwatch.toml has no $RX watcher: nothing to hand over"; fi

# ---- 4. [legacy] adsb_serial
ADSB_CHANGE=0
LEG=$("$PY" -c 'import sys,tomllib; print(tomllib.load(open(sys.argv[1],"rb")).get("legacy",{}).get("adsb_serial","<not set>"))' "$STARLAB_TOML")
say "[legacy] adsb_serial = \"$LEG\" (observatory-adsb.service: $(systemctl is-enabled observatory-adsb.service 2>/dev/null || echo absent))"
if [ "$LEG" = "$RX" ]; then
  if [ "$ADSB" = 1 ]; then
    ADSB_CHANGE=1
    NEWT=$(mktemp)
    "$PY" -m aobs.sats2m.handover adsb "$STARLAB_TOML" "$RX" > "$NEWT" || die "could not make the starlab.toml edit"
    diff -u "$STARLAB_TOML" "$NEWT" || true
  else
    say "proposal: blank it (re-run with --clear-legacy-adsb-serial); until then a lease on $RX would stop observatory-adsb.service if it ever ran again"
  fi
fi

if [ "$DRY" = 1 ]; then say "dry run: would now wait for a quiet moment, apply the edits above, restart, install $UNIT"; exit 0; fi
if [ "$ADSB_CHANGE" = 1 ]; then wait_quiet ""; elif [ "$SSTV_CHANGE" = 1 ]; then wait_quiet "$RX,$HF"; fi
if [ "$SSTV_CHANGE" = 1 ]; then
  cp -p "$SSTV" "$SSTV.bak-2m-sats"
  cat "$NEW" > "$SSTV"
  systemctl restart starlab-sstv-watch.service
  say "starlab-sstv-watch restarted: $HF only"
fi
if [ "$ADSB_CHANGE" = 1 ]; then
  cp -p "$STARLAB_TOML" "$STARLAB_TOML.bak-2m-sats"
  cat "$NEWT" > "$STARLAB_TOML"; rm -f "$NEWT"
  systemctl restart starlab.service
  for _ in $(seq 60); do curl -s -o /dev/null -m 3 http://127.0.0.1:8751/ && break; sleep 2; done
  say "starlab.service restarted with adsb_serial blank"
fi

# ---- 5. the unit
install -m 644 "$HERE/deploy/systemd/starlab-sats2m.service" "$UNIT"
systemctl daemon-reload
systemctl enable starlab-sats2m.service >/dev/null
systemctl restart starlab-sats2m.service
sleep 8
systemctl is-active --quiet starlab-sats2m.service || { journalctl -u starlab-sats2m -n 30 --no-pager; die "starlab-sats2m is not running"; }
say "done: journalctl -u starlab-sats2m -f; then deploy/sats2m/check-sats2m.sh as tommy"
