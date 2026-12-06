#!/usr/bin/env bash
# World Watch S3: readsb on OBS-R01 under the ADS-B watch (aobs.adsb). After s3-retire-and-enroll-r01.sh and the
# wiring check, with a Starlab that contains aobs.adsb installed (upgrade-from-head.sh --ref feature/shadowbroker):
#
#   sudo /home/tommy/starlab-shadowbroker/deploy/adsb/setup-adsb.sh [--gain 49.6|auto]
#
#   1. readsb.service is MASKED before the package goes in: its default would open device index 0 (OBS-R07 today, a
#      satellite receiver) and listen on 30001-30005 on every address. readsb only ever runs as the watch's child.
#   2. apt-get install readsb (no recommends, never autoremove).
#   3. ~tommy/.config/starlab/adsb.toml (mode 600) with the observatory's position from
#      /etc/observatory-sdr/config.json's "site", if the file doesn't exist yet. The position is never committed.
#   4. starlab-adsb.service installed and started; it leases R01 from the broker and runs readsb by serial.
#   5. Checks: the watch holds R01's lease and readsb runs; readsb listens on nothing and has no connection to
#      anything; no readsb.service; aircraft.json appears.
set -euo pipefail
GAIN=49.6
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
pgrep -x readsb >/dev/null && die "a readsb is already running outside the watch: $(pgrep -ax readsb)"

if [ ! -e "$CFG" ]; then
  say "writing $CFG (position from /etc/observatory-sdr/config.json; edit it if that is not the antenna's place)"
  "$PY" - "$CFG" "$GAIN" <<'PY'
import json, os, pwd, sys
site = json.load(open("/etc/observatory-sdr/config.json"))["site"]
lat, lon = float(site["latitude_degrees"]), float(site["longitude_degrees"])
gain = sys.argv[2]
text = (f'[adsb]\nreceiver = "OBS-R01"\ngain = "{gain}"          # dB, or "auto" (readsb\'s adaptive gain)\n'
        f"lat = {lat:.4f}\nlon = {lon:.4f}\n")
os.makedirs(os.path.dirname(sys.argv[1]), exist_ok=True)
fd = os.open(sys.argv[1], os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
with os.fdopen(fd, "w") as fh:
    fh.write(text)
os.chown(sys.argv[1], pwd.getpwnam("tommy").pw_uid, pwd.getpwnam("tommy").pw_gid)
PY
else
  say "$CFG exists: kept (gain there: $(grep -E '^gain' "$CFG" || echo default))"
fi
install -d -o tommy -g tommy -m 755 /data/archive/adsb
install -m 644 "$HERE/deploy/systemd/starlab-adsb.service" /etc/systemd/system/starlab-adsb.service
systemctl daemon-reload
systemctl enable --now starlab-adsb.service
say "waiting for the watch to lease R01 and start readsb"
for _ in $(seq 45); do
  pid=$("$PY" -c 'import json; print(json.load(open("/data/archive/adsb/status.json")).get("readsb_pid") or "")' 2>/dev/null || true)
  [ -n "$pid" ] && break; sleep 2
done
fail=0
check() { if eval "$2"; then say "ok    $1"; else say "FAIL  $1"; fail=1; fi; }
check "the watch runs readsb under R01's lease" "[ -n \"$pid\" ] && [ \"\$($PY -c 'import json; print(json.load(open(\"/data/archive/adsb/status.json\"))[\"lease_held\"])')\" = True ]"
check "readsb is on OBS-R01 by serial, no --net, no --net-connector" "tr '\\0' ' ' < /proc/$pid/cmdline | grep -q -- '--device OBS-R01' && ! tr '\\0' '\\n' < /proc/$pid/cmdline | grep -qxE -- '--net|--net-connector.*'"
check "readsb listens on nothing" "! ss -ltnupH | grep -q 'pid=$pid,'"
check "readsb has no network connection" "! ss -tnpH | grep -q 'pid=$pid,'"
check "readsb.service masked and stopped" "[ \"\$(systemctl is-enabled readsb.service 2>/dev/null)\" = masked ] && ! systemctl is-active -q readsb.service"
sleep 5
check "aircraft.json is being written" "[ -s /run/starlab-adsb/aircraft.json ]"
if [ "$fail" = 0 ]; then
  say "done. In 30 min: /opt/starlab/venv/bin/python -m aobs.adsb report 30   (as tommy)"
else
  say "some checks FAILED (above): journalctl -u starlab-adsb -n 50"; exit 1
fi
