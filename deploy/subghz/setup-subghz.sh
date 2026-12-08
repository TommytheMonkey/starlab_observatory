#!/usr/bin/env bash
# The Sub-GHz watch (aobs.subghz): the YARD Stick One as a receive-only band monitor (RSSI sweeps of 300-348, 391-464
# and 782-928 MHz) and burst logger, on Starlab's Watches › Sub-GHz page.
#
#   sudo deploy/subghz/setup-subghz.sh [--dry-run]     install and start (config kept if present)
#   sudo deploy/subghz/setup-subghz.sh --remove        stop and remove the unit (keeps config and data)
#
# Needs the installed Starlab to have aobs.subghz and pyusb (upgrade-from-head.sh --ref feature/yardstick first).
# Changes nothing on the scheduler, receivers or other watches. Nothing else in Starlab uses the YARD Stick One; to
# use it with rfcat by hand, set the mode to Off on the page (or `python -m aobs.subghz mode off`) first.
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
. "$HERE/../bluewatch/lib.sh"

UNIT=/etc/systemd/system/starlab-subghz.service
CONF=/home/tommy/.config/starlab/subghz.toml
DATA=/data/archive/subghz
PY=/opt/starlab/venv/bin/python
MODE=install DRY_RUN=0
while [ $# -gt 0 ]; do
  case "$1" in
    --dry-run|-n) DRY_RUN=1; shift ;;
    --remove) MODE=remove; shift ;;
    -h|--help) sed -n '2,/^set -e/p' "$0" | sed '$d; s/^# \{0,1\}//'; exit 0 ;;
    *) die "unknown argument $1 (--help)" ;;
  esac
done
[ "$(id -u)" = 0 ] || die "run it with sudo"
export DRY_RUN

subghz() { runuser -u tommy -- env SUBGHZ_CONFIG="$CONF" "$PY" -m aobs.subghz "$@"; }
field() { python3 -I -c 'import json, sys
d = json.load(sys.stdin); v = d
for k in sys.argv[1].split("."):
    v = v.get(k) if isinstance(v, dict) else None
print("" if v is None else v)' "$1"; }

if [ "$MODE" = remove ]; then
  if [ -f "$UNIT" ]; then
    act "stop and remove starlab-subghz.service (keeping $CONF and $DATA)"
    run systemctl disable --now starlab-subghz.service; run rm -f "$UNIT"; run systemctl daemon-reload
  else ok "not installed"; fi
  exit 0
fi

# ---------------------------------------------------------------- install
"$PY" -c 'import aobs.subghz.daemon, aobs.web.subghz_proxy, usb.core' 2>/dev/null \
  || die "the installed Starlab has no Sub-GHz watch (or no pyusb) yet: sudo $HERE/../upgrade-from-head.sh --ref feature/yardstick"
if lsusb -d 1d50:605b >/dev/null 2>&1; then ok "YARD Stick One on USB ($(lsusb -d 1d50:605b | head -1 | cut -d' ' -f1-4))"
else warn "no YARD Stick One on USB right now: the watch starts anyway and picks it up when it is plugged in"; fi
if pgrep -u tommy -f 'rfcat|rflib' >/dev/null 2>&1; then
  warn "an rfcat session seems to be running ($(pgrep -u tommy -af 'rfcat|rflib' | head -1 | cut -c1-60)): it holds the dongle until it exits"
fi
if [ -f "$CONF" ]; then ok "$CONF (kept)"
else act "write $CONF"; [ "$DRY_RUN" = 1 ] || install -o tommy -g tommy -m 644 "$HERE/subghz.toml" "$CONF"; fi
[ "$DRY_RUN" = 1 ] || install -d -o tommy -g tommy -m 755 "$DATA"
before=$(sha256sum "$UNIT" 2>/dev/null || true)
put_file "$UNIT" 644 root:root < "$HERE/../systemd/starlab-subghz.service"
if [ "$DRY_RUN" = 1 ]; then say "dry run: would start starlab-subghz.service"; exit 0; fi
systemctl daemon-reload
systemctl enable -q starlab-subghz.service
if [ "$before" != "$(sha256sum "$UNIT")" ] || ! systemctl is-active -q starlab-subghz.service; then
  act "(re)start starlab-subghz.service"; systemctl restart starlab-subghz.service
else ok "starlab-subghz.service running"; fi
for _ in $(seq 30); do subghz status >/dev/null 2>&1 && break; sleep 1; done
snap=$(subghz status) || die "the Sub-GHz watch doesn't answer on its control port: journalctl -u starlab-subghz -n 30"
for _ in $(seq 20); do
  st=$(field status.state <<<"$snap"); [ "$st" != starting ] && break; sleep 1; snap=$(subghz status)
done
say "Sub-GHz watch: $st · $(field status.detail <<<"$snap")"
case "$st" in
  running) ok "the YARD Stick One is running ($(field status.dongle.firmware <<<"$snap")); open Starlab › Watches › Sub-GHz" ;;
  unplugged) ok "running; the YARD Stick One is not on USB, so it waits for it (checked every 30 s)" ;;
  *) warn "not running: journalctl -u starlab-subghz -n 40" ;;
esac
