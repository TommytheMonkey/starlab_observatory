#!/usr/bin/env bash
# The Aircraft Tracker (aobs.adsb, Watches › Aircraft Tracker): readsb on OBS-R09 and the discone, on demand: only
# while the page is open, borrowing R09 from the RF log. Needs a Starlab with the on-demand watch installed first
# (upgrade-from-head.sh). Run again after an upgrade: it reinstalls the unit and restarts the watch.
#
#   sudo deploy/adsb/setup-adsb.sh [--gain auto|49.6|...]
#
#   1. readsb.service is MASKED before the package goes in: its default would open device index 0 (OBS-R07 today, a
#      satellite receiver) and listen on 30001-30005 on every address. readsb only ever runs as the watch's child.
#   2. apt-get install readsb (no recommends, never autoremove).
#   3. ~tommy/.config/starlab/adsb.toml (mode 600) with the observatory's position from
#      /etc/observatory-sdr/config.json's "site", if the file doesn't exist yet. The position is never committed.
#      An existing file from the R01 days (receiver = "OBS-R01", around the clock) is moved to R09 on demand: a copy
#      is kept as adsb.toml.bak-r01, the position stays as it is.
#   4. starlab-adsb.service installed and (re)started. It holds nothing until the page is opened.
#   5. Checks: the watch answers and is idle on R09; readsb.service masked; no readsb running. The borrow itself is
#      checked as tommy with deploy/adsb/check-aircraft.sh (it takes R09 from the RF log for about a minute).
set -euo pipefail
GAIN=auto        # R09 has the LaNA in front: readsb's adaptive gain rather than the R01-era fixed 49.6
[ "${1:-}" = --gain ] && GAIN=${2:?}
HERE=$(cd "$(dirname "$0")/../.." && pwd)
PY=/opt/starlab/venv/bin/python3
CFG=/home/tommy/.config/starlab/adsb.toml
say() { printf '%s  %s\n' "$(date '+%H:%M:%S')" "$*"; }
die() { say "STOPPED: $*"; exit 1; }
[ "$(id -u)" = 0 ] || die "run it with sudo"
"$PY" -c 'import aobs.adsb.daemon' 2>/dev/null || die "the installed Starlab has no aobs.adsb yet: upgrade it first"
"$PY" -c "import sys; from aobs.adsb.config import parse_gain; parse_gain(sys.argv[1])" "$GAIN" \
  || die "gain $GAIN is not a readsb rtl-sdr step or auto"

say "readsb.service: masked before installing (its defaults would open device 0 and listen on every address)"
systemctl mask readsb.service >/dev/null
if ! dpkg-query -W -f='${Status}' readsb 2>/dev/null | grep -q "install ok installed"; then
  DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends readsb
fi
systemctl is-active -q readsb.service && die "readsb.service is running although masked"
if systemctl is-active -q starlab-adsb.service; then
  say "stopping the running tracker first (its readsb is its child; R01-era installs run it around the clock)"
  systemctl stop starlab-adsb.service
  for _ in $(seq 15); do pgrep -x readsb >/dev/null || break; sleep 1; done
fi
pgrep -x readsb >/dev/null && die "a readsb is already running outside the watch: $(pgrep -ax readsb)"

if [ ! -e "$CFG" ]; then
  say "writing $CFG (position from /etc/observatory-sdr/config.json; edit it if that is not the antenna's place)"
  "$PY" - "$CFG" "$GAIN" <<'PY'
import json, os, pwd, sys
site = json.load(open("/etc/observatory-sdr/config.json"))["site"]
lat, lon = float(site["latitude_degrees"]), float(site["longitude_degrees"])
gain = sys.argv[2]
text = (f'[adsb]\nreceiver = "OBS-R09"           # the discone (via the LaNA), borrowed from the RF log\n'
        f'gain = "{gain}"          # dB, or "auto" (readsb\'s adaptive gain)\n'
        f"lat = {lat:.4f}\nlon = {lon:.4f}\non_demand = true            # only while the Aircraft Tracker page is open\n")
os.makedirs(os.path.dirname(sys.argv[1]), exist_ok=True)
fd = os.open(sys.argv[1], os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
with os.fdopen(fd, "w") as fh:
    fh.write(text)
os.chown(sys.argv[1], pwd.getpwnam("tommy").pw_uid, pwd.getpwnam("tommy").pw_gid)
PY
elif grep -qE '^receiver *= *"OBS-R01"' "$CFG"; then
  say "$CFG is from the R01 days: moving it to R09 on demand, gain $GAIN (copy: $CFG.bak-r01)"
  cp -p "$CFG" "$CFG.bak-r01"
  "$PY" - "$CFG" "$GAIN" <<'PY'
import re, sys
p, gain = sys.argv[1], sys.argv[2]
t = open(p).read()
t = re.sub(r'(?m)^receiver *=.*$', 'receiver = "OBS-R09"           # the discone (via the LaNA), borrowed from the RF log', t)
t = re.sub(r'(?m)^gain *=.*$', f'gain = "{gain}"          # dB, or "auto" (readsb\'s adaptive gain)', t)
if not re.search(r'(?m)^on_demand *=', t):
    t = t.rstrip("\n") + "\non_demand = true            # only while the Aircraft Tracker page is open\n"
open(p, "w").write(t)
PY
else
  say "$CFG exists: kept ($(grep -E '^(receiver|gain|on_demand)' "$CFG" | tr '\n' ' '))"
fi
ADSB_CONFIG="$CFG" "$PY" -c 'from aobs.adsb.config import load; s = load(); print("config ok:", s.receiver, "gain", s.gain, "on demand" if s.on_demand else "around the clock")' \
  || die "$CFG does not load"
install -d -o tommy -g tommy -m 755 /data/archive/adsb
install -m 644 "$HERE/deploy/systemd/starlab-adsb.service" /etc/systemd/system/starlab-adsb.service
systemctl daemon-reload
systemctl enable starlab-adsb.service >/dev/null
systemctl restart starlab-adsb.service
say "waiting for the watch to come up"
state=""
for _ in $(seq 20); do
  state=$("$PY" -c 'import json; print(json.load(open("/data/archive/adsb/status.json")).get("state") or "")' 2>/dev/null || true)
  [ "$state" = idle ] && break; sleep 1
done
fail=0
check() { if eval "$2"; then say "ok    $1"; else say "FAIL  $1"; fail=1; fi; }
check "the watch is up and idle (holds nothing until the page is opened)" "[ \"$state\" = idle ]"
check "it is on OBS-R09, on demand" "$PY -c 'import json,sys; s=json.load(open(\"/data/archive/adsb/status.json\")); sys.exit(not (s[\"receiver\"]==\"OBS-R09\" and s[\"on_demand\"] and not s[\"lease_held\"]))'"
check "no readsb running" "! pgrep -x readsb >/dev/null"
check "readsb.service masked and stopped" "[ \"\$(systemctl is-enabled readsb.service 2>/dev/null)\" = masked ] && ! systemctl is-active -q readsb.service"
check "the RF log is on the air" "systemctl is-active -q starlab-rf-log.service"
if [ "$fail" = 0 ]; then
  say "done. Now, as tommy: deploy/adsb/check-aircraft.sh (borrows R09 for about a minute, then gives it back)"
else
  say "some checks FAILED (above): journalctl -u starlab-adsb -n 50"; exit 1
fi
