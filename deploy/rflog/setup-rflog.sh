#!/usr/bin/env bash
# The RF log watch (aobs.rflog): rtl_433 on OBS-R09 under a broker lease, decodes to BlueWatch on 127.0.0.1:5051.
#
#   sudo deploy/rflog/setup-rflog.sh [--dry-run]     install, then hand R09 to the RF log (pirate watch released until
#                                                    turned back on), ANTSW-01 port 2 (discone)
#   sudo deploy/rflog/setup-rflog.sh --give-back     R09 back to the pirate watch (the RF log stops first)
#   sudo deploy/rflog/setup-rflog.sh --remove        --give-back, then stop and remove the unit (keeps config and data)
#
# Needs the installed Starlab to have aobs.rflog (upgrade-from-head.sh --ref feature/bluewatch first) and BlueWatch
# from setup-bluewatch.sh with BLUEWATCH_RTL433_FEED (fork 0e3a7e3 or later). Changes nothing on the scheduler:
# the RF log holds R09 only through the broker's lease, which ends 30 s before any booked recording on R09.
# Survives reboots: the unit is enabled, and both watches keep their on/off in their control.json.
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
. "$HERE/../bluewatch/lib.sh"

UNIT=/etc/systemd/system/starlab-rf-log.service
CONF=/home/tommy/.config/starlab/rflog.toml
DATA=/data/archive/rf-log
PY=/opt/starlab/venv/bin/python
MODE=install DRY_RUN=0
while [ $# -gt 0 ]; do
  case "$1" in
    --dry-run|-n) DRY_RUN=1; shift ;;
    --give-back) MODE=give-back; shift ;;
    --remove) MODE=remove; shift ;;
    -h|--help) sed -n '2,/^set -e/p' "$0" | sed '$d; s/^# \{0,1\}//'; exit 0 ;;
    *) die "unknown argument $1 (--help)" ;;
  esac
done
[ "$(id -u)" = 0 ] || die "run it with sudo"
export DRY_RUN

rflog() { runuser -u tommy -- env RFLOG_CONFIG="$CONF" "$PY" -m aobs.rflog "$@"; }
field() { python3 -I -c 'import json, sys
d = json.load(sys.stdin); v = d
for k in sys.argv[1].split("."):
    v = v.get(k) if isinstance(v, dict) else None
print("" if v is None else v)' "$1"; }

if [ "$MODE" != install ]; then
  if systemctl is-active -q starlab-rf-log.service; then
    act "hand OBS-R09 back to the pirate watch (the RF log lets go first)"
    [ "$DRY_RUN" = 1 ] || rflog owner piratewatch | sed 's/^/        /'
  else warn "starlab-rf-log.service is not running: resume the pirate watch on its page (or python -m aobs.piratewatch resume)"; fi
  if [ "$MODE" = remove ] && [ -f "$UNIT" ]; then
    act "stop and remove starlab-rf-log.service (keeping $CONF and $DATA)"
    run systemctl disable --now starlab-rf-log.service; run rm -f "$UNIT"; run systemctl daemon-reload
  fi
  exit 0
fi

# ---------------------------------------------------------------- install
"$PY" -c 'import aobs.rflog.daemon, aobs.web.rflog_proxy' 2>/dev/null \
  || die "the installed Starlab has no RF log watch yet: sudo $HERE/../upgrade-from-head.sh --ref feature/bluewatch"
command -v rtl_433 >/dev/null || die "rtl_433 is not installed (apt install rtl-433)"
if [ -f "$CONF" ]; then ok "$CONF (kept)"
else act "write $CONF"; [ "$DRY_RUN" = 1 ] || install -o tommy -g tommy -m 644 "$HERE/rflog.toml" "$CONF"; fi
[ "$DRY_RUN" = 1 ] || install -d -o tommy -g tommy -m 755 "$DATA"
before=$(sha256sum "$UNIT" 2>/dev/null || true)
put_file "$UNIT" 644 root:root < "$HERE/../systemd/starlab-rf-log.service"
if [ "$DRY_RUN" = 1 ]; then say "dry run: would start starlab-rf-log.service and hand OBS-R09 to it (pirate watch off)"; exit 0; fi
systemctl daemon-reload
systemctl enable -q starlab-rf-log.service
if [ "$before" != "$(sha256sum "$UNIT")" ] || ! systemctl is-active -q starlab-rf-log.service; then
  act "(re)start starlab-rf-log.service"; systemctl restart starlab-rf-log.service
else ok "starlab-rf-log.service running"; fi
for _ in $(seq 30); do rflog status >/dev/null 2>&1 && break; sleep 1; done
snap=$(rflog status) || die "the RF log watch doesn't answer on its control port: journalctl -u starlab-rf-log -n 30"

# ---------------------------------------------------------------- the first handover
if [ "$(field owner <<<"$snap")" = rflog ]; then ok "OBS-R09 is already the RF log's"
else
  act "hand OBS-R09 to the RF log: release the pirate watch until it is turned back on, then lease R09 on port 2"
  out=$(rflog owner rflog) || die "handover refused, nothing changed: $(field detail <<<"$out")"
  say "        $(field who_has <<<"$out")"
fi
for _ in $(seq 45); do
  snap=$(rflog status); st=$(field status.state <<<"$snap")
  case "$st" in running|blocked|error) break ;; esac
  sleep 2
done
say "RF log: $st · $(field status.detail <<<"$snap")"
say "pirate watch: $(field pirate.state <<<"$snap") (released: $(field pirate.released <<<"$snap"))"
case "$st" in
  running) ok "rtl_433 is running on OBS-R09; BlueWatch reads it once setup-bluewatch.sh has given it the feed" ;;
  waiting) warn "waiting: $(field status.detail <<<"$snap") (a booked recording on R09 comes first; it retries every minute)" ;;
  *) warn "not running: journalctl -u starlab-rf-log -n 40" ;;
esac
