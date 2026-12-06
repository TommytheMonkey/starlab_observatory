#!/usr/bin/env bash
# Read-only check of the RF observatory after an install or restart. Run as tommy (no sudo); changes nothing.
#
#   deploy/rflog/check-rfobs.sh [--since 2026-12-06T18:00Z] [--wait 90]
#
#   - the units are active (Starlab, the RF log, BlueWatch, the observatory) and what Starlab version is installed
#   - the database: schema version, devices/packets/noise rows
#   - live ingestion: lines and noise readings grow over --wait seconds
#   - every API behind the dashboard tabs answers (127.0.0.1:8760, the broker token, never printed)
#   - receiver health, link by link
#   - BlueWatch still reads the feed (feed clients >= 2, its RF log answers)
#   - scheduled recordings since --since: none failed or was cancelled by anything but a person
set -euo pipefail
SINCE="" WAIT=90
while [ $# -gt 0 ]; do
  case "$1" in
    --since) SINCE=${2:?}; shift 2 ;;
    --wait) WAIT=${2:?}; shift 2 ;;
    *) echo "usage: $0 [--since ISO-TIME] [--wait SECONDS]"; exit 2 ;;
  esac
done
fail=0
ok() { printf '  ok    %s\n' "$*"; }
bad() { printf '  FAIL  %s\n' "$*"; fail=1; }
echo "Units"
for u in starlab starlab-rf-log bluewatch starlab-rf-observatory; do
  if systemctl is-active -q "$u"; then ok "$u active (since $(systemctl show -p ActiveEnterTimestamp --value "$u"))"
  else bad "$u is $(systemctl is-active "$u" || true)"; fi
done
echo "  Starlab $(cat /opt/starlab/VERSION)"
PY=${PY:-/opt/starlab/venv/bin/python3}
[ -x "$PY" ] || PY=python3
"$PY" - "$WAIT" "$SINCE" <<'EOF' || fail=1
import datetime as dt, json, os, sqlite3, sys, time, tomllib, urllib.request
wait, since = float(sys.argv[1]), sys.argv[2]
from aobs.rfobs.config import load
from aobs.piratewatch.lease import read_token
s = load()
tok = read_token(s.broker_token_file)
failed = False
def say(ok, msg):
    global failed
    print(f"  {'ok  ' if ok else 'FAIL'}  {msg}")
    failed |= not ok
from aobs.rfobs.config import Settings
starlab_tok = read_token(Settings().broker_token_file)        # Starlab's own API always uses the broker token
def api(path, port=s.control_port):
    t = starlab_tok if port == 8751 else tok
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", headers={"Authorization": f"Bearer {t}"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.status, json.loads(r.read() or b"{}")
print("Database")
db = sqlite3.connect(f"file:{s.db_path}?mode=ro", uri=True)
q = lambda sql: db.execute(sql).fetchone()[0]
say(q("PRAGMA user_version") == 2, f"{s.db_path}: schema {q('PRAGMA user_version')}, {q('SELECT COUNT(*) FROM devices')} devices, "
    f"{q('SELECT COUNT(*) FROM packets')} packets, {q('SELECT COUNT(*) FROM noise')} noise rows, "
    f"{q('SELECT COUNT(*) FROM climate_days')} days in the long-term record")
print(f"Live ingestion (waiting {wait:.0f} s)")
l0, n0 = q("SELECT COALESCE(SUM(lines),0) FROM receivers"), q("SELECT COALESCE(SUM(n),0) FROM noise")
time.sleep(wait)
l1, n1 = q("SELECT COALESCE(SUM(lines),0) FROM receivers"), q("SELECT COALESCE(SUM(n),0) FROM noise")
if l1 < l0:         # the observatory counts lines per run: it restarted during the wait, so measure again from here
    print(f"  (feed lines {l0} -> {l1}: the observatory restarted during the wait; measuring again)")
    l0 = l1
    time.sleep(wait)
    l1, n1 = q("SELECT COALESCE(SUM(lines),0) FROM receivers"), q("SELECT COALESCE(SUM(n),0) FROM noise")
say(l1 > l0, f"feed lines {l0} -> {l1}")
say(n1 > n0, f"noise readings {n0} -> {n1}")
print("Dashboard APIs")
for p in ("overview", "devices", "packets?limit=5", "spectrum?range=24h", "analytics?range=7d", "climate?range=all",
          "protocols", "discoveries?state=all", "receivers", "export?format=json"):
    try:
        code, _ = api(f"/v1/rfobs/{p}") if not p.startswith("export") else (200, None)
        if p.startswith("export"):
            req = urllib.request.Request(f"http://127.0.0.1:{s.control_port}/v1/rfobs/{p}",
                                         headers={"Authorization": f"Bearer {tok}"})
            code = urllib.request.urlopen(req, timeout=30).status
        say(code == 200, f"/v1/rfobs/{p}")
    except Exception as exc:  # noqa: BLE001
        say(False, f"/v1/rfobs/{p}: {exc}")
print("Receiver health")
_, d = api("/v1/rfobs/receivers")
for r in d["receivers"]:
    print(f"  {r['name']}: {r['health']}")
    for c in r["checks"]:
        print(f"    {c['state']:<8}{c['label']:<15}{c['detail']}")
print("BlueWatch")
st = json.load(open("/data/archive/rf-log/status.json"))
say((st.get("feed_clients") or 0) >= 2, f"RF log feed clients: {st.get('feed_clients')} (BlueWatch + the observatory)")
try:
    with urllib.request.urlopen("http://127.0.0.1:8755/api/rf-log?limit=1", timeout=10) as r:
        say(r.status == 200, "BlueWatch /api/rf-log answers")
except Exception as exc:  # noqa: BLE001
    say(False, f"BlueWatch /api/rf-log: {exc}")
if since:
    print(f"Scheduled recordings since {since}")
    t0 = dt.datetime.fromisoformat(since.replace("Z", "+00:00"))
    hours = max(1.0, (dt.datetime.now(dt.timezone.utc) - t0).total_seconds() / 3600 + 0.5)
    _, j = api(f"/v1/jobs?hours_back={hours:.1f}&hours_ahead=0", port=8751)
    rows = [x for x in j["jobs"] if dt.datetime.fromisoformat(x["record_start"]) >= t0]
    for x in rows:
        good = x["status"] in ("completed", "scheduled", "preparing", "recording")
        say(good, f"{x['record_start'][:16]} {x['receiver_id']} {x['target']}: {x['status']}"
                  + (f" ({x['status_reason']})" if not good else ""))
    if not rows:
        print("  (none started since then)")
sys.exit(1 if failed else 0)
EOF
[ "$fail" = 0 ] && echo "All checks passed." || { echo "Some checks FAILED (above)."; exit 1; }
