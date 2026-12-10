#!/usr/bin/env bash
# Let the broker lend the pirate watch's receiver (the `receiver` in ~/.config/starlab/piratewatch.toml): add it to
# [broker] receivers in /etc/starlab/starlab.toml and restart Starlab, the way setup-sonde.sh step 3 does for R07.
#
#   sudo deploy/piratewatch/make-lendable.sh [--dry-run]
#
# Restarts starlab.service only when nothing records and nothing is reserved within GUARD_MIN minutes (default 20) on
# any receiver (the restart drops every lease; the RF log, ADS-B, SSTV and Sonde watches re-lease within ~60 s).
# Waits up to 45 min for such a moment, else changes nothing. Backup: /etc/starlab/starlab.toml.bak-piratewatch.
set -euo pipefail
STARLAB_TOML=/etc/starlab/starlab.toml
PW_TOML=/home/tommy/.config/starlab/piratewatch.toml
PY=/opt/starlab/venv/bin/python
GUARD_MIN=${GUARD_MIN:-20}
DRY_RUN=0
[ "${1:-}" = "--dry-run" ] && DRY_RUN=1
say() { printf '%s  %s\n' "$(date '+%H:%M:%S')" "$*"; }
die() { say "STOPPED: $*"; exit 1; }
[ "$(id -u)" = 0 ] || die "run it with sudo"

RX=$("$PY" -c 'import sys, tomllib; print(tomllib.load(open(sys.argv[1], "rb"))["piratewatch"]["receiver"])' "$PW_TOML") \
  || die "no [piratewatch] receiver in $PW_TOML"
lendable() { "$PY" -c 'import sys,tomllib; sys.exit(0 if sys.argv[2] in tomllib.load(open(sys.argv[1],"rb")).get("broker",{}).get("receivers",[]) else 1)' "$STARLAB_TOML" "$RX"; }
if lendable; then say "$RX is already lendable (broker.receivers): nothing to do"; exit 0; fi
say "$RX is not in [broker] receivers of $STARLAB_TOML"

TOKEN_FILE=$("$PY" -c 'from aobs.config import load_config; print(load_config("/etc/starlab/starlab.toml").section("broker")["token_file"])')
busy() {
  "$PY" - "$TOKEN_FILE" "$GUARD_MIN" <<'PY'
import datetime as dt, json, sys, urllib.parse, urllib.request
now = dt.datetime.now(dt.timezone.utc)
tok = open(sys.argv[1]).read().strip()
q = urllib.parse.urlencode({"status": "scheduled,preparing,recording", "hours_back": 1, "hours_ahead": 2})
try:
    req = urllib.request.Request(f"http://127.0.0.1:8751/v1/jobs?{q}", headers={"Authorization": f"Bearer {tok}"})
    jobs = json.load(urllib.request.urlopen(req, timeout=10)).get("jobs", [])
except Exception as exc:  # noqa: BLE001 - cannot see the schedule: not quiet
    print(f"cannot read the schedule ({exc})"); sys.exit()
for j in jobs:
    a = dt.datetime.fromisoformat(str(j["reservation_start"]).replace("Z", "+00:00"))
    b = dt.datetime.fromisoformat(str(j["reservation_end"]).replace("Z", "+00:00"))
    a, b = (x if x.tzinfo else x.replace(tzinfo=dt.timezone.utc) for x in (a, b))
    if a - dt.timedelta(minutes=float(sys.argv[2])) < now < b + dt.timedelta(minutes=10):
        print(f"{j.get('job_name')} on {j.get('receiver_id')} is reserved {a:%H:%M}-{b:%H:%M} UTC"); break
PY
}
deadline=$(( $(date +%s) + 45 * 60 )); last=""
while why=$(busy) && [ -n "$why" ]; do
  [ "$why" != "$last" ] && say "waiting before restarting Starlab: $why"; last=$why
  [ "$(date +%s)" -lt "$deadline" ] || die "no quiet moment in 45 min; $STARLAB_TOML not changed"
  sleep 15
done
if [ "$DRY_RUN" = 1 ]; then say "dry run: quiet now; would add $RX to [broker] receivers and restart starlab.service"; exit 0; fi

cp -p "$STARLAB_TOML" "$STARLAB_TOML.bak-piratewatch"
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
lendable || die "$RX still not lendable after the edit (restore: cp $STARLAB_TOML.bak-piratewatch $STARLAB_TOML)"
say "added $RX; restarting starlab.service so the broker lends it"
systemctl restart starlab.service
for _ in $(seq 60); do curl -s -o /dev/null -m 3 http://127.0.0.1:8751/ && break; sleep 2; done
say "done: the pirate watch retries its lease within retry_lease_s (60 s); journalctl -u starlab-pirate-watch -f"
