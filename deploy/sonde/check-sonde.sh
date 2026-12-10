#!/usr/bin/env bash
# Sonde Watch end to end, as tommy (the broker token in ~/.config/observatory/broker.env):
#
#   deploy/sonde/check-sonde.sh [MINUTES]          (default 6 min of scanning)
#
# "Scan now" (what the page's button does) -> the watch leases OBS-R07, runs the IQ check, switches the bias tee on
# and starts auto_rx; checks auto_rx's radio processes are on OBS-R07 by serial with -T and that nothing listens beyond
# 127.0.0.1; shows what auto_rx's scanner finds; then "Stop" and checks R07 is free again with the bias tee off.
# Refuses to start if a booking on R07 (the ISS passes) is due within 15 minutes.
set -euo pipefail
MIN=${1:-6}
PY=/opt/starlab/venv/bin/python3
TOKEN=$("$PY" -c 'from aobs.piratewatch.lease import read_token; print(read_token("~/.config/observatory/broker.env"))')
[ -n "$TOKEN" ] || { echo "no broker token in ~/.config/observatory/broker.env"; exit 1; }
API=http://127.0.0.1:8764/v1/sonde
api() { curl -sS --max-time 40 -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' "$@"; }
field() { "$PY" -c "import json,sys; d=json.load(sys.stdin); print(eval(sys.argv[1], {}, {'d': d}))" "$1"; }
say() { printf '%s  %s\n' "$(date '+%H:%M:%S')" "$*"; }
fail=0
check() { if eval "$2"; then say "ok    $1"; else say "FAIL  $1"; fail=1; fi; }

st=$(api "$API")
say "before: $(echo "$st" | field 'd["state"] + " - " + d["detail"]')"
nb=$(echo "$st" | field '(d["next_booking"] or {}).get("start") or ""')
if [ -n "$nb" ]; then
  mins=$("$PY" -c "import datetime as dt,sys; print(int((dt.datetime.fromisoformat(sys.argv[1].replace('Z','+00:00'))-dt.datetime.now(dt.timezone.utc)).total_seconds()//60))" "$nb")
  say "next booking on R07: $(echo "$st" | field 'd["next_booking"]["title"]') at $nb ($mins min)"
  [ "$mins" -gt $((MIN + 15)) ] || { say "too close to a booking on R07: try after it"; exit 1; }
fi
say "Scan now for $((MIN + 1)) min (the page's button)"
api -X POST -d "{\"minutes\": $((MIN + 1 > 5 ? MIN + 1 : 5))}" "$API/start" >/dev/null
state=""
for _ in $(seq 60); do
  state=$(api "$API" | field 'd["state"]')
  case "$state" in scanning|live) break ;; esac; sleep 1
done
st=$(api "$API")
check "auto_rx is running on R07 (state: $state)" "case \"$state\" in scanning|live) true;; *) false;; esac"
check "the watch holds R07's lease" "[ \"\$(echo '$st' | field 'd[\"lease_held\"]')\" = True ]"
check "the bias tee is on (the LaNA)" "[ \"\$(echo '$st' | field 'd[\"bias_tee\"]')\" = on ]"
iq=$(api "$API/iq" | field '"floor %.1f dB, peak %.1f dB at %.3f MHz (%s)" % (d["checks"][0]["floor_db"], d["checks"][0]["peak_db"], d["checks"][0]["peak_mhz"], d["checks"][0]["t"]) if d["checks"] else "none"')
say "IQ check 400-406 MHz: $iq"
apid=$(echo "$st" | field 'd["autorx_pid"] or ""')
check "auto_rx runs from /opt/starlab/sonde" "[ -n \"$apid\" ] && readlink /proc/$apid/cwd | grep -q '^/opt/starlab/sonde/auto_rx'"
sleep 20
radios=$(pgrep -a -f 'rtl_(power|fm) ' || true)
[ -n "$radios" ] && say "radio processes: $(echo "$radios" | cut -c1-160 | tr '\n' ';')"
check "every rtl_power / rtl_fm is on OBS-R07 by serial, with -T" "[ -z \"$radios\" ] || ! echo \"$radios\" | grep -v -- '-d OBS-R07' | grep -q . && ! echo \"$radios\" | grep -v -- ' -T' | grep -q ."
check "auto_rx listens on 127.0.0.1 only" "! ss -tulnpH 2>/dev/null | grep -E 'pid=($apid|$(pgrep -d'|' -P "$apid" 2>/dev/null || echo 0)),' | grep -vq '127.0.0.1:'"
say "scanning for $MIN min; auto_rx's scanner says:"
end=$((SECONDS + MIN * 60)); seen=0
while [ $SECONDS -lt $end ]; do
  sleep 15
  api "$API/autorx-log" | field '"\n".join(d["lines"])' | grep -E 'Scanner|Detected|Decoder|peaks|Sonde|ERROR|WARNING' | tail -n +$((seen + 1)) | sed 's/^/        /' || true
  seen=$(api "$API/autorx-log" | field '"\n".join(d["lines"])' | grep -cE 'Scanner|Detected|Decoder|peaks|Sonde|ERROR|WARNING' || true)
done
api "$API/live" | field '"sondes heard: " + (", ".join("%s %s %.1f km alt, %.0f km away, SNR %s" % (s["serial"], s["type"], (s["last"]["alt"] or 0)/1000, s["last"].get("km") or 0, s["last"].get("snr")) for s in d["sondes"]) or "none")' | sed "s/^/$(date '+%H:%M:%S')  /"
say "Stop (the page's button)"
api -X POST -d '{}' "$API/stop" >/dev/null
for _ in $(seq 40); do
  st=$(api "$API"); [ "$(echo "$st" | field 'd["lease_held"]')" = False ] && [ "$(echo "$st" | field 'd["autorx_pid"]')" = None ] && break; sleep 1
done
check "R07's lease is released and auto_rx stopped" "[ \"\$(echo '$st' | field 'd[\"lease_held\"]')\" = False ] && [ \"\$(echo '$st' | field 'd[\"autorx_pid\"]')\" = None ]"
check "the bias tee is off again" "[ \"\$(echo '$st' | field 'd[\"bias_tee\"]')\" = off ]"
check "no rtl_fm / rtl_power left on OBS-R07" "! pgrep -f 'rtl_(power|fm) .*OBS-R07' >/dev/null"
say "resume the windows (undo Stop)"
api -X POST -d '{}' "$API/resume" >/dev/null
[ "$fail" = 0 ] && say "all checks passed" || { say "some checks FAILED (above): journalctl -u starlab-sonde -n 80"; exit 1; }
