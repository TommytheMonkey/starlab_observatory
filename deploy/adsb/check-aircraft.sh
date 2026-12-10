#!/usr/bin/env bash
# The Aircraft Tracker's borrow, end to end, as tommy (the broker token in ~/.config/observatory/broker.env):
#
#   deploy/adsb/check-aircraft.sh [SECONDS]      (default 45 s of tracking)
#
# Does what opening the page does: "want" -> the RF log lends R09 and lets go, the watch leases R09 and runs readsb;
# checks readsb is on OBS-R09 by serial with no network; listens SECONDS; then "done" and checks the RF log is back
# on R09. R09 is off the RF log for about SECONDS + 15 s.
set -euo pipefail
HOLD=${1:-45}
PY=/opt/starlab/venv/bin/python3
TOKEN=$("$PY" -c 'from aobs.piratewatch.lease import read_token; print(read_token("~/.config/observatory/broker.env"))')
[ -n "$TOKEN" ] || { echo "no broker token in ~/.config/observatory/broker.env"; exit 1; }
api() { curl -sS --max-time 40 -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' "$@"; }
field() { "$PY" -c "import json,sys; d=json.load(sys.stdin); print(eval(sys.argv[1], {}, {'d': d}))" "$1"; }
say() { printf '%s  %s\n' "$(date '+%H:%M:%S')" "$*"; }
fail=0
check() { if eval "$2"; then say "ok    $1"; else say "FAIL  $1"; fail=1; fi; }

say "RF log before: $(api http://127.0.0.1:8757/v1/rflog | field 'd["status"]["state"] + " / " + d["who_has"]')"
say "asking for R09 (what the page does)"
api -X POST -d '{}' http://127.0.0.1:8762/v1/adsb/want >/dev/null
state=""
for _ in $(seq 40); do
  state=$(api http://127.0.0.1:8762/v1/adsb | field 'd["state"]')
  [ "$state" = running ] && break
  api -X POST -d '{}' http://127.0.0.1:8762/v1/adsb/want >/dev/null; sleep 1
done
check "the tracker runs readsb (state: $state)" "[ \"$state\" = running ]"
check "the RF log has lent R09 and let go" "[ \"\$(api http://127.0.0.1:8757/v1/rflog | field 'd[\"status\"][\"state\"] + \" \" + str(d[\"status\"][\"lease_held\"])')\" = 'lent False' ]"
pid=$(pgrep -x readsb || true)
check "readsb is on OBS-R09 by serial, no --net, no --net-connector" "[ -n \"$pid\" ] && tr '\\0' ' ' < /proc/$pid/cmdline | grep -q -- '--device OBS-R09' && ! tr '\\0' '\\n' < /proc/$pid/cmdline | grep -qxE -- '--net|--net-connector.*'"
check "readsb listens on nothing and connects nowhere" "[ -n \"$pid\" ] && ! ss -tunapH 2>/dev/null | grep -q \"pid=$pid,\""
say "listening for ${HOLD} s"
end=$((SECONDS + HOLD))
while [ $SECONDS -lt $end ]; do sleep 10; api -X POST -d '{}' http://127.0.0.1:8762/v1/adsb/want >/dev/null; done
api http://127.0.0.1:8762/v1/adsb/scope | field '"heard: %d aircraft, %d with a position, nearest %s nm" % (len(d["aircraft"]), sum(1 for a in d["aircraft"] if a["dist_nm"] is not None), next((a["dist_nm"] for a in d["aircraft"] if a["dist_nm"] is not None), "-"))' | sed "s/^/$(date '+%H:%M:%S')  /"
api http://127.0.0.1:8762/v1/adsb | field '"now: %s msg/s" % d["now"].get("messages_per_s")' | sed "s/^/$(date '+%H:%M:%S')  /"
say "giving R09 back (the page's button)"
api -X POST -d '{}' http://127.0.0.1:8762/v1/adsb/done >/dev/null
back=""
for _ in $(seq 30); do
  back=$(api http://127.0.0.1:8757/v1/rflog | field 'd["status"]["state"]')
  [ "$back" = running ] && break; sleep 1
done
check "the RF log is back on R09 (state: $back)" "[ \"$back\" = running ]"
check "the tracker is idle and holds nothing" "[ \"\$(api http://127.0.0.1:8762/v1/adsb | field 'd[\"state\"] + \" \" + str(d[\"lease_held\"])')\" = 'idle False' ]"
check "no readsb left running" "! pgrep -x readsb >/dev/null"
[ "$fail" = 0 ] && say "all checks passed" || { say "some checks FAILED: journalctl -u starlab-adsb -u starlab-rf-log -n 60"; exit 1; }
