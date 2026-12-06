#!/usr/bin/env bash
# World Watch S3, step 1: retire the old ADS-B stack and make OBS-R01 lendable by the broker.
#
#   sudo /home/tommy/starlab-shadowbroker/deploy/adsb/s3-retire-and-enroll-r01.sh
#
#   1. Refuses unless quiet: no recording running, nothing booked within GUARD_MIN (20) minutes (Starlab restarts).
#   2. Old ADS-B: observatory-adsb.service disabled, stopped and masked; its hand-written unit file (which blocks
#      the mask), its drop-in and the broker's sudo rule for it (/etc/sudoers.d/aobs-adsb) go to the root-only
#      /var/backups/starlab-s3-<time>/ and are removed. dump1090-mutability purged (no autoremove: rtl_433 needs
#      librtlsdr).
#      lighttpd stopped, disabled and masked (it served only an empty :80 and the dead :8080 dump1090 map).
#   3. /etc/observatory-sdr/config.json: OBS-R01's two METEOR jobs get "enabled": false (backup next to it).
#   4. /etc/starlab/starlab.toml: OBS-R01 added to [broker] receivers (backup next to it, mode 600).
#   5. Restarts Starlab (R09's RF log is off for about 75 s) and checks: R01 lendable, ports 80/8080 closed,
#      both units masked, dump1090 gone, the sudo rule gone.
# Nothing is installed here; readsb comes after the wiring check (s3-wiring-check.sh).
set -euo pipefail
GUARD_MIN=${GUARD_MIN:-20}
PY=/opt/starlab/venv/bin/python3
TOML=/etc/starlab/starlab.toml
SDRCONF=/etc/observatory-sdr/config.json
STAMP=$(date +%Y%m%d-%H%M%S)
say() { printf '%s  %s\n' "$(date '+%H:%M:%S')" "$*"; }
die() { say "STOPPED: $*"; exit 1; }
[ "$(id -u)" = 0 ] || die "run it with sudo"
hdr=$(mktemp /root/s3.XXXXXX); trap 'rm -f "$hdr"' EXIT
"$PY" -c 'from aobs.piratewatch.lease import read_token; print("Authorization: Bearer " + read_token("/home/tommy/.config/observatory/broker.env"))' > "$hdr"

# 1. quiet?
"$PY" - "$hdr" "$GUARD_MIN" <<'PY' || exit 1
import datetime as dt, json, sys, urllib.request
h = open(sys.argv[1]).read().strip().split(": ", 1)
guard, now = dt.timedelta(minutes=float(sys.argv[2])), dt.datetime.now(dt.timezone.utc)
jobs = json.load(urllib.request.urlopen(urllib.request.Request(
    "http://127.0.0.1:8751/v1/jobs?hours_back=2&hours_ahead=2", headers={h[0]: h[1]}), timeout=30))["jobs"]
busy = [f"{j['receiver_id']} {j['target']} {j['reservation_start'][11:16]}Z ({j['status']})" for j in jobs
        if j["status"] in ("preparing", "recording") or (j["status"] == "scheduled" and
        dt.datetime.fromisoformat(j["reservation_start"]) - guard <= now < dt.datetime.fromisoformat(j["reservation_end"]))]
if busy:
    sys.exit(print("STOPPED: not quiet: " + "; ".join(busy)) or 1)
print("quiet: no recording, nothing booked within the guard")
PY

# 2. the old ADS-B stack
BACKUP=/var/backups/starlab-s3-$STAMP                  # root-only: what this step moves out of /etc
install -d -m 700 "$BACKUP"
mask_unit() {   # mask_unit UNIT: a unit written by hand into /etc/systemd/system blocks `systemctl mask` (the mask is a
                # symlink at that path), so it is moved into $BACKUP first
  local f=/etc/systemd/system/$1
  if [ -f "$f" ] && [ ! -L "$f" ]; then mv "$f" "$BACKUP/"; systemctl daemon-reload; say "  moved $f to $BACKUP/"; fi
  systemctl mask "$1"
}
say "observatory-adsb: disable, stop, mask; remove its drop-in and sudo rule (copies in $BACKUP)"
systemctl disable --now observatory-adsb.service 2>/dev/null || true
mask_unit observatory-adsb.service
[ -d /etc/systemd/system/observatory-adsb.service.d ] && cp -a /etc/systemd/system/observatory-adsb.service.d "$BACKUP/"
[ -e /etc/sudoers.d/aobs-adsb ] && cp -p /etc/sudoers.d/aobs-adsb "$BACKUP/"
rm -rf /etc/systemd/system/observatory-adsb.service.d
if [ -e /etc/sudoers.d/aobs-adsb ]; then rm -f /etc/sudoers.d/aobs-adsb; visudo -c >/dev/null || die "sudoers check failed"; fi
systemctl daemon-reload
if dpkg-query -W -f='${Status}' dump1090-mutability 2>/dev/null | grep -q "install ok installed"; then
  say "purging dump1090-mutability (while lighttpd still runs, so its package scripts can unhook their page)"
  DEBIAN_FRONTEND=noninteractive apt-get purge -y dump1090-mutability
fi
say "lighttpd: disable, stop, mask"
systemctl disable --now lighttpd.service 2>/dev/null || true
mask_unit lighttpd.service

# 3. the old scheduler's R01 jobs
say "config.json: OBS-R01 METEOR jobs disabled (backup $SDRCONF.bak-S3-$STAMP)"
cp -p "$SDRCONF" "$SDRCONF.bak-S3-$STAMP"
"$PY" - "$SDRCONF" <<'PY'
import json, os, sys
p = sys.argv[1]
d = json.load(open(p))
n = 0
for j in d.get("jobs", []):
    if j.get("receiver") == "OBS-R01" and j.get("enabled"):
        j["enabled"] = False; n += 1
tmp = p + ".tmp"
with open(tmp, "w") as fh:
    json.dump(d, fh, indent=2); fh.write("\n")
st = os.stat(p); os.chmod(tmp, st.st_mode & 0o777); os.chown(tmp, st.st_uid, st.st_gid); os.replace(tmp, p)
print(f"  {n} job(s) disabled; OBS-R01 jobs now: " +
      ", ".join(f"{j['id']}={j['enabled']}" for j in d["jobs"] if j.get("receiver") == "OBS-R01"))
PY

# 4. R01 in the broker's receivers
say "starlab.toml: OBS-R01 added to [broker] receivers (backup $TOML.bak-S3-$STAMP, mode 600)"
install -m 600 "$TOML" "$TOML.bak-S3-$STAMP"
"$PY" - "$TOML" <<'PY'
import os, re, sys, tomllib
p = sys.argv[1]
text = open(p).read()
cur = tomllib.loads(text)["broker"]["receivers"]
if "OBS-R01" in cur:
    print("  already there"); sys.exit(0)
pat = re.compile(r'^(receivers\s*=\s*)\[[^\]\n]*\]', re.M)
sec = re.search(r'^\[broker\]\s*$(.*?)(?=^\[|\Z)', text, re.M | re.S)
m = pat.search(text, sec.start(1), sec.end(1)) if sec else None
if not m:
    sys.exit("  STOPPED: no one-line receivers = [...] under [broker]; add OBS-R01 by hand")
new = text[:m.start()] + m.group(1) + "[" + ", ".join(f'"{r}"' for r in sorted(cur + ["OBS-R01"])) + "]" + text[m.end():]
assert "OBS-R01" in tomllib.loads(new)["broker"]["receivers"]
st = os.stat(p); tmp = p + ".tmp"
open(tmp, "w").write(new); os.chmod(tmp, st.st_mode & 0o777); os.chown(tmp, st.st_uid, st.st_gid); os.replace(tmp, p)
print("  [broker] receivers =", tomllib.loads(new)["broker"]["receivers"])
PY

# 5. restart Starlab and check
say "restarting Starlab (R09's RF log re-leases in about 75 s)"
systemctl restart starlab
for _ in $(seq 60); do
  [ "$(curl -s -o /dev/null -w '%{http_code}' -H @"$hdr" http://127.0.0.1:8751/v1/state)" = 200 ] && break; sleep 2
done
fail=0
check() { if eval "$2"; then say "ok    $1"; else say "FAIL  $1"; fail=1; fi; }
check "OBS-R01 is lendable" "curl -s -H @$hdr http://127.0.0.1:8751/v1/state | $PY -c 'import json,sys; sys.exit(\"OBS-R01\" not in json.load(sys.stdin).get(\"lendable\", []))'"
check "observatory-adsb masked" "[ \"\$(systemctl is-enabled observatory-adsb.service 2>/dev/null)\" = masked ]"
check "lighttpd masked and stopped" "[ \"\$(systemctl is-enabled lighttpd.service 2>/dev/null)\" = masked ] && ! systemctl is-active -q lighttpd.service"
check "nothing listens on 80 or 8080" "! ss -ltnH | awk '{print \$4}' | grep -qE ':(80|8080)\$'"
check "dump1090-mutability removed" "! dpkg-query -W -f='\${Status}' dump1090-mutability 2>/dev/null | grep -q 'install ok installed'"
check "the old ADS-B sudo rule is gone" "[ ! -e /etc/sudoers.d/aobs-adsb ]"
# rtl_433 runs on the source-built /usr/local/lib/librtlsdr.so.0, not the librtlsdr0 package: check what it links
RTL433=$(command -v rtl_433 || echo /usr/bin/rtl_433)
check "rtl_433's librtlsdr resolves ($(ldd "$RTL433" 2>/dev/null | awk '/librtlsdr/{print $3}'))" \
  "ldd '$RTL433' | grep -qE 'librtlsdr\.so\.[0-9]+ => /' && ! ldd '$RTL433' | grep -q 'not found'"
[ "$fail" = 0 ] && say "step 1 done. Next (as tommy): deploy/adsb/s3-wiring-check.sh" || { say "some checks FAILED (above)"; exit 1; }
