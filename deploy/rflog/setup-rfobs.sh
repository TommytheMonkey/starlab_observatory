#!/usr/bin/env bash
# The RF observatory (aobs.rfobs): reads the RF log watch's rtl_433 feed (127.0.0.1:5051) into a device inventory with
# analytics and discoveries, shown on Starlab's Watches › RF devices page. Opens no radio, holds no lease.
#
#   sudo deploy/rflog/setup-rfobs.sh [--dry-run]       install and start (config kept if present)
#   sudo deploy/rflog/setup-rfobs.sh --backfill        also load BlueWatch's RF log (its last 1000 decodes) once
#   sudo deploy/rflog/setup-rfobs.sh --remove          stop and remove the unit (keeps config and the database)
#
# Needs the installed Starlab to have aobs.rfobs (upgrade-from-head.sh --ref feature/rf-observatory first) and the RF
# log watch (setup-rflog.sh). Changes nothing on the scheduler, the RF log watch or BlueWatch.
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
. "$HERE/../bluewatch/lib.sh"

UNIT=/etc/systemd/system/starlab-rf-observatory.service
CONF=/home/tommy/.config/starlab/rfobs.toml
DATA=/data/archive/rf-log
PY=/opt/starlab/venv/bin/python
MODE=install DRY_RUN=0 BACKFILL=0
while [ $# -gt 0 ]; do
  case "$1" in
    --dry-run|-n) DRY_RUN=1; shift ;;
    --backfill) BACKFILL=1; shift ;;
    --remove) MODE=remove; shift ;;
    -h|--help) sed -n '2,/^set -e/p' "$0" | sed '$d; s/^# \{0,1\}//'; exit 0 ;;
    *) die "unknown argument $1 (--help)" ;;
  esac
done
[ "$(id -u)" = 0 ] || die "run it with sudo"
export DRY_RUN

rfobs() { runuser -u tommy -- env RFOBS_CONFIG="$CONF" "$PY" -m aobs.rfobs "$@"; }

if [ "$MODE" = remove ]; then
  if [ -f "$UNIT" ]; then
    act "stop and remove starlab-rf-observatory.service (keeping $CONF and $DATA/observatory.sqlite3)"
    run systemctl disable --now starlab-rf-observatory.service; run rm -f "$UNIT"; run systemctl daemon-reload
  else ok "not installed"; fi
  exit 0
fi

"$PY" -c 'import aobs.rfobs.daemon, aobs.web.rfobs_proxy' 2>/dev/null \
  || die "the installed Starlab has no RF observatory yet: sudo $HERE/../upgrade-from-head.sh --ref feature/rf-observatory"
[ -f /etc/systemd/system/starlab-rf-log.service ] || warn "the RF log watch isn't installed (setup-rflog.sh): nothing to read yet"
if [ -f "$CONF" ]; then ok "$CONF (kept)"
else act "write $CONF"; [ "$DRY_RUN" = 1 ] || install -o tommy -g tommy -m 644 "$HERE/rfobs.toml" "$CONF"; fi
[ "$DRY_RUN" = 1 ] || install -d -o tommy -g tommy -m 755 "$DATA"
before=$(sha256sum "$UNIT" 2>/dev/null || true)
put_file "$UNIT" 644 root:root < "$HERE/../systemd/starlab-rf-observatory.service"
if [ "$DRY_RUN" = 1 ]; then say "dry run: would start starlab-rf-observatory.service"; exit 0; fi
if [ "$BACKFILL" = 1 ] && [ ! -f "$DATA/observatory.sqlite3" ]; then
  act "load BlueWatch's RF log (meter readings were already removed there)"
  # curl runs as tommy too: with fs.protected_regular=2, root may not open tommy's file in sticky /tmp (curl exit 23)
  tmp=$(runuser -u tommy -- mktemp)
  if runuser -u tommy -- curl -fsS -m 10 "http://127.0.0.1:8755/api/rf-log?limit=1000" -o "$tmp"; then
    rfobs backfill "$tmp" | sed 's/^/        /'
  else warn "BlueWatch's RF log not reachable on 127.0.0.1:8755: skipped"; fi
  rm -f "$tmp"
elif [ "$BACKFILL" = 1 ]; then ok "database exists: no backfill (it would count those decodes twice)"; fi
systemctl daemon-reload
systemctl enable -q starlab-rf-observatory.service
if [ "$before" != "$(sha256sum "$UNIT")" ] || ! systemctl is-active -q starlab-rf-observatory.service; then
  act "(re)start starlab-rf-observatory.service"; systemctl restart starlab-rf-observatory.service
else ok "starlab-rf-observatory.service running"; fi
for _ in $(seq 20); do rfobs status >/dev/null 2>&1 && break; sleep 1; done
snap=$(rfobs status) || die "the RF observatory doesn't answer: journalctl -u starlab-rf-observatory -n 30"
summary() { python3 -I -c '
import json, sys
d = json.load(sys.stdin)
for r in d.get("receivers", []):
    state = "connected" if r["connected"] else "feed down"
    print("        %s: %s, %s, %s packets" % (r["name"], state, r["health"], r["packets"]))
print("        database: %s devices, %s packets" % (d["store"]["devices"], d["store"]["packets"]))'; }
summary <<<"$snap"
ok "open Starlab › Watches › RF devices"
