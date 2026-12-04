#!/bin/sh
# Remove every advertisement monitor the kernel holds for hci0 (MGMT Remove Adv Monitor, handle 0 = all).
# Installed as /usr/local/libexec/starlab-bluewatch-clear-monitors by setup-bluewatch.sh.
#
# Why: bluetoothd 5.85 exits without removing its monitors, and the next bluetoothd's own "remove all" runs before
# the adapter is powered and fails ("Failed to reset Adv Monitors: Failed (0x03)"). The kernel keeps the old
# monitors, owned by nobody, and puts them back into the controller at power-on. The controller then refuses new
# ones (0x12, "Failed to Add Adv Patterns Monitor"): on 2026-12-03 10:05 it refused 10 of BlueWatch's 11.
#
# Runs as ExecStartPost of bluetooth.service (drop-in starlab-bluewatch-monitors.conf), so it is done before
# bluewatch.service (After=bluetooth.service) registers. setup-bluewatch.sh also runs it with BlueWatch stopped.
# It only removes monitors: no power cycle, no reset, no rfkill. Never fails the bluetooth.service start.
#
#   clear-adv-monitors.sh [--wait SECONDS]   (default 20: how long to wait for the adapter to be powered)
set -u
WAIT=20
[ "${1:-}" = "--wait" ] && WAIT=${2:-20}
powered() { busctl --system get-property org.bluez /org/bluez/hci0 org.bluez.Adapter1 Powered 2>/dev/null | grep -q true; }
i=0
until powered; do
  i=$((i + 1))
  if [ "$i" -gt $((WAIT * 2)) ]; then
    echo "starlab-bluewatch: hci0 not powered after ${WAIT}s; advertisement monitors not cleared"
    exit 0
  fi
  sleep 0.5
done
out=$(btmgmt --timeout 5 --index 0 monitor.remove 0 2>&1)
rc=$?
echo "starlab-bluewatch: cleared advertisement monitors left by earlier bluetoothd runs (btmgmt rc=$rc): $(printf '%s' "$out" | tr -s '\r\n' ' ' | sed 's/\x1b\[[0-9;]*[A-Za-z]//g')"
exit 0
