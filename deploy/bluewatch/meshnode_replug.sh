#!/bin/sh
# Starlab BlueWatch: after the W10 (/dev/starlab-meshnode) is plugged in again, restart bluewatch.service only if
# the node's device number changed: its sandbox bound the old node and allowed only the old number. Same restart as
# setup-bluewatch.sh: stop -> clear leftover advertisement monitors -> start. Run by starlab-meshnode-replug.service
# (udev SYSTEMD_WANTS); installed as /usr/local/libexec/starlab-meshnode-replug.
set -u
NODE=/dev/starlab-meshnode
pid=$(systemctl show -p MainPID --value bluewatch.service)
[ -n "$pid" ] && [ "$pid" -gt 0 ] || { echo "bluewatch not running: nothing to do"; exit 0; }
want=$(stat -L -c '%t:%T' "$NODE" 2>/dev/null) || { echo "$NODE gone again"; exit 0; }
have=$(nsenter -t "$pid" -m -- stat -c '%t:%T' "$NODE" 2>/dev/null || echo none)
if [ "$want" = "$have" ]; then echo "bluewatch already has the node ($want)"; exit 0; fi
echo "node is $want, bluewatch has $have: restarting bluewatch"
systemctl stop bluewatch.service
/usr/local/libexec/starlab-bluewatch-adv-monitors clear-when-powered --wait 5 || true
systemctl start bluewatch.service
