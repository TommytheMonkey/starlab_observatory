#!/usr/bin/env bash
# Sonde Watch (aobs.sonde, Watches › Sonde Watch): radiosonde_auto_rx on OBS-R07, borrowed through the broker only
# when R07 is free, given back 3 min before any booking on it (the ISS SSTV passes always win). Needs a Starlab with
# aobs.sonde installed first (upgrade-from-head.sh). Run again after an upgrade: it reinstalls the unit and restarts.
#
#   sudo deploy/sonde/setup-sonde.sh
#
#   1. radiosonde_auto_rx 1.9.0 from the pinned GitHub release (sha256 checked) built into
#      /opt/starlab/sonde/auto_rx-1.9.0 (root-owned, read-only to the watch; /opt/starlab/sonde/auto_rx links to it),
#      with its own Python in /opt/starlab/sonde/venv from deploy/sonde/autorx-requirements.lock (hashes required).
#      The older /opt/radiosonde_auto_rx is left exactly as it is; nothing starts it.
#   2. ~tommy/.config/starlab/sonde.toml (mode 600) with the observatory's position from
#      /etc/observatory-sdr/config.json's "site", if it doesn't exist yet. The position is never committed.
#   3. R07 lendable: the broker only leases receivers listed in [broker] receivers of /etc/starlab/starlab.toml.
#      If OBS-R07 isn't there it is added (copy: starlab.toml.bak-sonde) and Starlab restarted, but only once no
#      booking on R07 is under way or due within 10 minutes.
#   4. /data/archive/sonde-watch, the outline map (built as tommy from the Aircraft Tracker's cached map data), and
#      starlab-sonde.service installed and (re)started. Outside a launch window it holds nothing.
#   5. Checks. The scan itself is checked as tommy with deploy/sonde/check-sonde.sh.
set -euo pipefail
VERSION=1.9.0
SHA256=5d5e7ccc7a3a243dfa721b4e04b7d34855d36e82f5b19ca9524021d0fd1e1443
URL=https://github.com/projecthorus/radiosonde_auto_rx/archive/refs/tags/v$VERSION.tar.gz
HERE=$(cd "$(dirname "$0")/../.." && pwd)
PY=/opt/starlab/venv/bin/python3
BASE=/opt/starlab/sonde
DEST=$BASE/auto_rx-$VERSION
CFG=/home/tommy/.config/starlab/sonde.toml
STARLAB_TOML=/etc/starlab/starlab.toml
RX=OBS-R07
say() { printf '%s  %s\n' "$(date '+%H:%M:%S')" "$*"; }
die() { say "STOPPED: $*"; exit 1; }
[ "$(id -u)" = 0 ] || die "run it with sudo"
"$PY" -c 'import aobs.sonde.daemon' 2>/dev/null || die "the installed Starlab has no aobs.sonde yet: upgrade it first"
for b in gcc make python3 /usr/local/bin/rtl_power /usr/local/bin/rtl_fm; do
  command -v "$b" >/dev/null || die "$b is missing"
done

# ---- 1. auto_rx
if [ -f "$DEST/.starlab-built" ]; then
  say "auto_rx $VERSION already built in $DEST"
else
  WORK=$(mktemp -d /tmp/starlab-autorx-XXXXXX)
  trap 'rm -rf "$WORK"' EXIT
  chmod 755 "$WORK"
  say "downloading radiosonde_auto_rx v$VERSION"
  curl -fsSL --max-time 300 -o "$WORK/src.tar.gz" "$URL"
  echo "$SHA256  $WORK/src.tar.gz" | sha256sum -c --quiet - || die "the download's sha256 does not match the pinned one"
  mkdir "$WORK/src" && tar -xzf "$WORK/src.tar.gz" -C "$WORK/src" --strip-components=1 --no-same-owner
  chown -R nobody:nogroup "$WORK/src"
  say "building the decoders (as nobody)"
  (cd "$WORK/src/auto_rx" && setpriv --reuid=nobody --regid=nogroup --clear-groups bash ./build.sh >"$WORK/build.log" 2>&1) \
    || { tail -20 "$WORK/build.log"; die "auto_rx build failed"; }
  [ -x "$WORK/src/auto_rx/dft_detect" ] && [ -x "$WORK/src/auto_rx/fsk_demod" ] || die "the build made no decoders"
  rm -rf "$DEST.new" && mkdir -p "$BASE" && cp -a "$WORK/src/auto_rx" "$DEST.new"
  chown -R root:root "$DEST.new" && chmod -R go-w "$DEST.new"
  date -u +%FT%TZ > "$DEST.new/.starlab-built"
  rm -rf "$DEST" && mv "$DEST.new" "$DEST"
fi
ln -sfn "auto_rx-$VERSION" "$BASE/auto_rx"
if [ ! -x "$BASE/venv/bin/python" ] || ! cmp -s "$HERE/deploy/sonde/autorx-requirements.lock" "$BASE/venv/.starlab-lock"; then
  say "auto_rx's Python in $BASE/venv (hash-locked)"
  systemctl stop starlab-sonde.service 2>/dev/null || true       # its auto_rx runs from this venv
  rm -rf "$BASE/venv"
  python3 -m venv "$BASE/venv"
  "$BASE/venv/bin/pip" install --quiet --disable-pip-version-check --no-cache-dir --require-hashes \
    --only-binary :all: -r "$HERE/deploy/sonde/autorx-requirements.lock" || { rm -rf "$BASE/venv"; die "pip failed"; }
  cp "$HERE/deploy/sonde/autorx-requirements.lock" "$BASE/venv/.starlab-lock"
fi
(cd "$BASE/auto_rx" && "$BASE/venv/bin/python" -c 'import autorx, autorx.web, autorx.scan, autorx.sondehub; assert autorx.__version__ == "'$VERSION'"') \
  || die "auto_rx does not import in its venv"

# ---- 2. settings
if [ ! -e "$CFG" ]; then
  say "writing $CFG (position from /etc/observatory-sdr/config.json)"
  "$PY" - "$CFG" <<'PY'
import json, os, pwd, sys
site = json.load(open("/etc/observatory-sdr/config.json"))["site"]
lat, lon = float(site["latitude_degrees"]), float(site["longitude_degrees"])
alt = float(site.get("elevation_m") or 0)
text = ('[sonde]\nreceiver = "OBS-R07"            # eggbeater › FM bandstop › LaNA WB\n'
        f"lat = {lat:.4f}\nlon = {lon:.4f}\nalt_m = {alt:.0f}\n"
        "bias_tee = true                 # the LaNA: on while Sonde Watch holds R07\n")
os.makedirs(os.path.dirname(sys.argv[1]), exist_ok=True)
fd = os.open(sys.argv[1], os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
with os.fdopen(fd, "w") as fh:
    fh.write(text)
os.chown(sys.argv[1], pwd.getpwnam("tommy").pw_uid, pwd.getpwnam("tommy").pw_gid)
PY
else
  say "$CFG exists: kept"
fi
SONDE_CONFIG="$CFG" sudo -u tommy -E "$PY" -c 'from aobs.sonde.config import load; s = load(); print("config ok:", s.receiver, f"{s.min_freq_mhz}-{s.max_freq_mhz} MHz", "bias tee", s.bias_tee)' \
  || die "$CFG does not load"

# ---- 3. R07 lendable
lendable() { "$PY" -c 'import sys,tomllib; sys.exit(0 if sys.argv[2] in tomllib.load(open(sys.argv[1],"rb")).get("broker",{}).get("receivers",[]) else 1)' "$STARLAB_TOML" "$RX"; }
if lendable; then
  say "$RX is already lendable (broker.receivers)"
else
  say "$RX is not in [broker] receivers: adding it (copy: $STARLAB_TOML.bak-sonde)"
  TOKEN_FILE=$("$PY" -c 'from aobs.config import load_config; print(load_config("/etc/starlab/starlab.toml").section("broker")["token_file"])')
  r07_busy() {
    "$PY" - "$TOKEN_FILE" "$RX" <<'PY'
import datetime as dt, json, sys, urllib.parse, urllib.request
now = dt.datetime.now(dt.timezone.utc)
tok = open(sys.argv[1]).read().strip()
q = urllib.parse.urlencode({"receiver": sys.argv[2], "status": "scheduled,preparing,recording", "hours_back": 1, "hours_ahead": 1})
try:
    req = urllib.request.Request(f"http://127.0.0.1:8751/v1/jobs?{q}", headers={"Authorization": f"Bearer {tok}"})
    jobs = json.load(urllib.request.urlopen(req, timeout=10)).get("jobs", [])
except Exception as exc:  # noqa: BLE001 - cannot see the schedule: not quiet
    print(f"cannot read the schedule ({exc})"); sys.exit()
for j in jobs:
    a = dt.datetime.fromisoformat(str(j["reservation_start"]).replace("Z", "+00:00"))
    b = dt.datetime.fromisoformat(str(j["reservation_end"]).replace("Z", "+00:00"))
    a, b = (x if x.tzinfo else x.replace(tzinfo=dt.timezone.utc) for x in (a, b))
    if a - dt.timedelta(minutes=10) < now < b:
        print(f"{j.get('job_name')} on {sys.argv[2]} is reserved {a:%H:%M}-{b:%H:%M} UTC"); break
PY
  }
  deadline=$(( $(date +%s) + 45 * 60 )); last=""
  while why=$(r07_busy) && [ -n "$why" ]; do
    [ "$why" != "$last" ] && say "waiting before restarting Starlab: $why"; last=$why
    [ "$(date +%s)" -lt "$deadline" ] || die "no quiet moment on $RX in 45 min; $STARLAB_TOML not changed"
    sleep 15
  done
  cp -p "$STARLAB_TOML" "$STARLAB_TOML.bak-sonde"
  "$PY" - "$STARLAB_TOML" "$RX" <<'PY'
import re, sys, tomllib
p, rx = sys.argv[1], sys.argv[2]
t = open(p).read()
m = re.search(r'(?ms)^\[broker\][^\[]*?^receivers *= *\[([^\]]*)\]', t)
if not m:
    sys.exit("no receivers = [...] under [broker]: add it by hand")
items = [x.strip() for x in m.group(1).split(",") if x.strip()]
items.append(f'"{rx}"')
t = t[:m.start(1)] + ", ".join(items) + t[m.end(1):]
assert rx in tomllib.loads(t)["broker"]["receivers"]
open(p, "w").write(t)
PY
  lendable || die "$RX still not lendable after the edit (restore: cp $STARLAB_TOML.bak-sonde $STARLAB_TOML)"
  say "restarting Starlab so the broker lends $RX"
  systemctl restart starlab.service
  for _ in $(seq 60); do curl -s -o /dev/null -m 3 http://127.0.0.1:8751/ && break; sleep 2; done
fi

# ---- 4. data, map, service
install -d -o tommy -g tommy -m 755 /data/archive/sonde-watch
if [ ! -s /data/archive/sonde-watch/basemap.json ]; then
  say "building the outline map (350 nm; reuses the Aircraft Tracker's downloaded map data)"
  sudo -u tommy SONDE_CONFIG="$CFG" "$PY" -m aobs.sonde basemap --radius-nm 350 | tail -1 || say "map not built (the page works without it)"
fi
install -m 644 "$HERE/deploy/systemd/starlab-sonde.service" /etc/systemd/system/starlab-sonde.service
systemctl daemon-reload
systemctl enable starlab-sonde.service >/dev/null
systemctl restart starlab-sonde.service
say "waiting for the watch to come up"
state=""
for _ in $(seq 30); do
  state=$("$PY" -c 'import json; print(json.load(open("/data/archive/sonde-watch/status.json")).get("state") or "")' 2>/dev/null || true)
  case "$state" in waiting|scanning|live|yielding|off) break ;; esac; sleep 1
done
fail=0
check() { if eval "$2"; then say "ok    $1"; else say "FAIL  $1"; fail=1; fi; }
check "the watch is up ($state)" "case \"$state\" in waiting|scanning|live|yielding|off) true;; *) false;; esac"
check "$RX is lendable" "lendable"
check "auto_rx's page and the watch's API listen on 127.0.0.1 only" "! ss -ltnpH | grep -E ':(8764|5010) ' | grep -vq '127.0.0.1:'"
old_running() { for p in $(pgrep -f auto_rx.py); do readlink "/proc/$p/cwd" | grep -q '^/opt/radiosonde_auto_rx' && return 0; done; return 1; }
check "nothing runs the old /opt/radiosonde_auto_rx (left in place)" "! old_running"
check "no unit, timer or cron entry starts it" "! grep -rlsq /opt/radiosonde_auto_rx /etc/systemd/system /lib/systemd/system /etc/cron* /var/spool/cron 2>/dev/null"
if [ "$fail" = 0 ]; then
  say "done. Now, as tommy: deploy/sonde/check-sonde.sh (a short scan on $RX, then gives it back)"
else
  say "some checks FAILED (above): journalctl -u starlab-sonde -n 50"; exit 1
fi
