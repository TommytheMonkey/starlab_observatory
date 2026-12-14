#!/usr/bin/env bash
# Rotate the broker token and update every program on observatory that holds a copy, in one step:
#
#   sudo /home/tommy/starlab-rotate/deploy/rotate-all-observatory.sh
#
#   1. Refuses unless it is quiet: no recording running and no reservation starting within GUARD_MIN (20) minutes.
#   2. Runs rotate-broker-token.sh (next to this script) with NO_UPGRADE=1, so it restarts but never upgrades: a new
#      token in Starlab's token file and in ~tommy/.config/observatory/broker.env (the bare token, one line), restarts Starlab and the pirate watch, and
#      checks Starlab takes the new token and refuses the old one.
#   3. Restarts the others that read the token only at startup: the RF log, the RF observatory, the SSTV watch,
#      Stratolink, 2m Sats, Sonde Watch, the Aircraft Tracker (ADS-B) and the Sub-GHz watch.
#   4. Checks each control endpoint (Starlab, pirate watch, SSTV watch, Stratolink, RF log, RF observatory, 2m Sats,
#      Sonde Watch, ADS-B, Sub-GHz) accepts the new token and refuses the old one, that every lease held before is held again by the same owner, and runs
#      deploy/rflog/check-rfobs.sh.
#
# Then, on monkeybrain: deploy/monkeybrain-update-token.sh (obsagent and the Starlab Brain keep their own copies).
# Tokens are never printed or put on a command line: curl reads its header from a root-only file.
set -euo pipefail
ROTATE=$(dirname "$(readlink -f "$0")")/rotate-broker-token.sh   # the copy next to this one
COPY=/home/tommy/.config/observatory/broker.env
CHECK=/home/tommy/starlab-rfobs/deploy/rflog/check-rfobs.sh
PY=/opt/starlab/venv/bin/python3
GUARD_MIN=${GUARD_MIN:-20}
RESTART=(starlab-rf-log starlab-rf-observatory starlab-sstv-watch starlab-stratolink
         starlab-sats2m starlab-sonde starlab-adsb starlab-subghz)
say() { printf '%s  %s\n' "$(date '+%H:%M:%S')" "$*"; }
die() { say "STOPPED: $*"; exit 1; }
[ "$(id -u)" = 0 ] || die "run it with sudo"
[ -x "$ROTATE" ] || die "$ROTATE missing"

WORK=$(mktemp -d /root/rotate-all.XXXXXX)          # root-only: the header files with the tokens
trap 'rm -rf "$WORK"' EXIT
hdr() {   # hdr NAME: write "Authorization: Bearer <token from the copy>" to $WORK/NAME (never printed)
  "$PY" -c 'import sys; from aobs.piratewatch.lease import read_token
t = read_token(sys.argv[1]).strip()
assert t and "=" not in t and "\n" not in t, "unexpected token file format"
print("Authorization: Bearer " + t)' "$COPY" > "$WORK/$1"
}
hdr old

# 1. quiet?
"$PY" - "$WORK/old" "$GUARD_MIN" <<'PY' || exit 1
import datetime as dt, json, sys, urllib.request
h = open(sys.argv[1]).read().strip().split(": ", 1)
guard = dt.timedelta(minutes=float(sys.argv[2]))
now = dt.datetime.now(dt.timezone.utc)
req = urllib.request.Request("http://127.0.0.1:8751/v1/jobs?hours_back=2&hours_ahead=2", headers={h[0]: h[1]})
jobs = json.load(urllib.request.urlopen(req, timeout=30))["jobs"]
busy = []
for j in jobs:
    a, b = (dt.datetime.fromisoformat(j[k]) for k in ("reservation_start", "reservation_end"))
    if j["status"] in ("preparing", "recording") or (a - guard <= now < b and j["status"] == "scheduled"):
        busy.append(f"{j['receiver_id']} {j['target']} {a:%H:%M}-{b:%H:%M}Z ({j['status']})")
if busy:
    print(f"STOPPED: not quiet (a recording runs or starts within {sys.argv[2]} min): " + "; ".join(busy))
    sys.exit(1)
print("quiet: no recording, nothing booked within the guard")
PY

leases() {   # leases HEADERFILE: "receiver owner" per broker lease
  "$PY" - "$1" <<'PY'
import json, sys, urllib.request
h = open(sys.argv[1]).read().strip().split(": ", 1)
st = json.load(urllib.request.urlopen(urllib.request.Request("http://127.0.0.1:8751/v1/state", headers={h[0]: h[1]}), timeout=30))
for rx, l in sorted((st.get("leases") or {}).items()):
    print(rx, l.get("owner"))
PY
}
leases "$WORK/old" > "$WORK/leases-before"
say "leases before: $(tr '\n' ';' < "$WORK/leases-before")"

# 2. rotate (Starlab + pirate watch). Its monkeybrain instructions are replaced by monkeybrain-update-token.sh.
say "rotating"
NO_UPGRADE=1 "$ROTATE" | sed '/^=== monkeybrain/,$d'
hdr new
cmp -s "$WORK/old" "$WORK/new" && die "the token in $COPY did not change"

# 3. the others that read the token only at startup
say "restarting ${RESTART[*]}"
systemctl restart "${RESTART[@]}"

# 4. checks
PW_HOST=$(PIRATEWATCH_CONFIG=/home/tommy/.config/starlab/piratewatch.toml HOME=/home/tommy "$PY" -c \
  'from aobs.piratewatch.config import load; print(load().control_host)' 2>/dev/null || echo 127.0.0.1)
ENDPOINTS=("127.0.0.1:8751/v1/state" "$PW_HOST:8752/v1/piratewatch" "127.0.0.1:8753/v1/sstvwatch"
           "127.0.0.1:8754/v1/stratolink" "127.0.0.1:8757/v1/rflog" "127.0.0.1:8760/v1/rfobs/overview"
           "127.0.0.1:8766/v1/sats2m" "127.0.0.1:8764/v1/sonde" "127.0.0.1:8762/v1/adsb" "127.0.0.1:8763/v1/subghz")
NAMES=(Starlab "pirate watch" "SSTV watch" Stratolink "RF log" "RF observatory" "2m Sats" "Sonde Watch" ADS-B Sub-GHz)
fail=0
for i in "${!ENDPOINTS[@]}"; do
  u="http://${ENDPOINTS[$i]}"; n=${NAMES[$i]}; new=000
  for _ in $(seq 45); do                            # services coming back: up to 90 s
    new=$(curl -s -o /dev/null -m 5 -w '%{http_code}' -H @"$WORK/new" "$u" || true)
    [ "$new" = 200 ] && break; sleep 2
  done
  old=$(curl -s -o /dev/null -m 5 -w '%{http_code}' -H @"$WORK/old" "$u" || true)
  if [ "$new" = 200 ] && [ "$old" = 401 ]; then say "ok    $n: new token accepted, old refused"
  else say "FAIL  $n: new token HTTP $new, old token HTTP $old"; fail=1; fi
done
for _ in $(seq 40); do                              # the watches take their leases again
  leases "$WORK/new" > "$WORK/leases-after"
  [ -z "$(comm -23 <(sort "$WORK/leases-before") <(sort "$WORK/leases-after"))" ] && break
  sleep 3
done
missing=$(comm -23 <(sort "$WORK/leases-before") <(sort "$WORK/leases-after") | tr '\n' ';')
if [ -z "$missing" ]; then say "ok    leases held again: $(tr '\n' ';' < "$WORK/leases-after")"
else say "FAIL  leases not taken again: $missing"; fail=1; fi
say "check-rfobs.sh"
runuser -u tommy -- env HOME=/home/tommy "$CHECK" --wait 30 | sed 's/^/    /' || fail=1

TOKEN_FILE=$("$PY" -c 'from aobs.config import load_config; print(load_config("/etc/starlab/starlab.toml").section("broker")["token_file"])')
OLDFILE=$(ls -t "$TOKEN_FILE".old-* 2>/dev/null | head -1 || true)
echo
if [ "$fail" = 0 ]; then
  say "observatory done. Next: on monkeybrain, run monkeybrain-update-token.sh"
  say "after that works, delete the old token: sudo rm $OLDFILE"
else
  say "observatory: some checks FAILED (above). The old token is kept in $OLDFILE"
  exit 1
fi
