#!/usr/bin/env bash
# On monkeybrain, after deploy/rotate-all-observatory.sh on observatory: give obsagent and the Starlab Brain the new
# broker token. Run as tommy (it uses sudo for the Brain's copy):
#
#   bash monkeybrain-update-token.sh --from-file ~/.broker-token.tmp
#   bash monkeybrain-update-token.sh            (fetch over SSH from OBS_HOST, default tommy@observatory)
#
#   1. Takes the token from PATH (sent from observatory, see below), or fetches it over SSH from observatory's
#      ~/.config/observatory/broker.env (the bare token, one line). With --from-file, PATH is shredded at exit
#      whatever happens, even on an error.
#   2. Refuses to write anything if it is empty, isn't a plain token (contains BROKER_TOKEN= or anything but
#      letters, digits, - and _), or equals the token already in a file (that file: "unchanged").
#   3. Updates the BROKER_TOKEN= line in /var/lib/brain/.config/starlab-brain/broker.env (brain-api, starlab-alerts,
#      starlab-heartbeat) and in tommy's ~/.config/observatory/broker.env (obsagent), keeping each file's owner and
#      mode, then restarts only the services whose copy changed. obsagent was retired in brain M0: when its user unit
#      is neither active nor enabled, its copy is skipped (left as it is, for you to delete) and nothing restarts it.
#   4. Waits 30 s and checks each restarted service is active with no 401 in its log since the restart.
#
# Sending the token without SSH from monkeybrain to observatory, on observatory:
#   ssh tommy@monkeybrain 'umask 077; cat > ~/.broker-token.tmp' < ~/.config/observatory/broker.env
#
# Prints only updated / unchanged / error per copy and ok / error per service; never the token. The token goes from
# SSH to the helper's stdin, never onto a command line.
set -uo pipefail
OBS_HOST=${OBS_HOST:-tommy@observatory}
AGENT_FILE=$HOME/.config/observatory/broker.env
BRAIN_FILE=${BRAIN_FILE:-/var/lib/brain/.config/starlab-brain/broker.env}
BRAIN_UNITS=(brain-api starlab-alerts starlab-heartbeat)
err() { echo "error: $*"; exit 1; }
FROM=""
case "${1:-}" in
  --from-file) FROM=${2:?--from-file needs a path} ;;
  "") ;;
  *) echo "usage: $0 [--from-file PATH]"; exit 2 ;;
esac
cleanup() { rm -f "${HELPER:-}"; [ -n "$FROM" ] && [ -e "$FROM" ] && { shred -u "$FROM" 2>/dev/null || rm -f "$FROM"; }; }
trap cleanup EXIT
[ "$(id -un)" = tommy ] || err "run it as tommy, not with sudo (it asks for sudo itself)"
# obsagent (the old Slack bot) was retired in brain M0: skip its copy unless its unit is still running or enabled
AGENT=1
if ! systemctl --user is-active --quiet obsagent 2>/dev/null && ! systemctl --user is-enabled --quiet obsagent 2>/dev/null; then
  AGENT=0
else
  [ -f "$AGENT_FILE" ] || err "$AGENT_FILE missing, but obsagent is active or enabled"
fi

HELPER=$(mktemp)
cat > "$HELPER" <<'PY'
# stdin: the new token. argv[1]: the env file. Prints updated / unchanged / error.
import os, re, sys, tempfile
path, new = sys.argv[1], sys.stdin.read().strip()
def out(word, why=""):
    print(word + (f" ({why})" if why else "")); sys.exit(0 if word != "error" else 1)
if not new or "BROKER_TOKEN=" in new or not re.fullmatch(r"[A-Za-z0-9_-]{20,200}", new):
    out("error", "the fetched token is empty or not a plain token; nothing written")
try:
    lines, st = open(path).read().splitlines(), os.stat(path)
except OSError as exc:
    out("error", f"cannot read {path}: {exc.strerror}")
idx = [i for i, l in enumerate(lines) if l.startswith("BROKER_TOKEN=")]
if len(idx) != 1:
    out("error", f"{path} has {len(idx)} BROKER_TOKEN= lines, expected 1; nothing written")
if lines[idx[0]].split("=", 1)[1].strip().strip("'\"") == new:
    out("unchanged")
lines[idx[0]] = "BROKER_TOKEN=" + new
fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".broker.env.")
with os.fdopen(fd, "w") as fh:
    fh.write("\n".join(lines) + "\n")
os.chmod(tmp, st.st_mode & 0o777)
if os.geteuid() == 0:
    os.chown(tmp, st.st_uid, st.st_gid)
os.replace(tmp, path)
out("updated")
PY

if [ -n "$FROM" ]; then
  [ -f "$FROM" ] && [ ! -L "$FROM" ] || err "$FROM is not a regular file"
  [ "$(grep -c '' "$FROM")" -le 1 ] || err "$FROM has more than one line; nothing written"
  TOKEN=$(head -1 "$FROM")
else
  TOKEN=$(ssh -o BatchMode=yes -o ConnectTimeout=10 "$OBS_HOST" 'head -1 ~/.config/observatory/broker.env' 2>/dev/null) \
    || err "could not fetch the token from $OBS_HOST over SSH"
fi

if [ "$AGENT" = 1 ]; then
  printf 'agent copy (%s): ' "$AGENT_FILE"
  agent=$(printf '%s' "$TOKEN" | python3 "$HELPER" "$AGENT_FILE"); echo "$agent"
else
  agent=skipped
  echo "agent copy: skipped (obsagent is stopped and disabled; $AGENT_FILE left as it is, delete it yourself)"
fi
printf 'brain copy (%s): ' "$BRAIN_FILE"
brain=$(printf '%s' "$TOKEN" | sudo python3 "$HELPER" "$BRAIN_FILE"); echo "$brain"
unset TOKEN

start=$(date '+%Y-%m-%d %H:%M:%S')
restarted=()
if [ "$agent" = updated ]; then systemctl --user restart obsagent && restarted+=(user:obsagent) || echo "obsagent: error (restart failed)"; fi
if [ "$brain" = updated ]; then sudo systemctl restart "${BRAIN_UNITS[@]}" && restarted+=("${BRAIN_UNITS[@]}") || echo "brain services: error (restart failed)"; fi
[ ${#restarted[@]} -eq 0 ] && { echo "nothing restarted"; case "$agent$brain" in *error*) exit 1;; esac; exit 0; }
sleep 30
fail=0
for u in "${restarted[@]}"; do
  if [ "${u#user:}" != "$u" ]; then n=${u#user:}; active=$(systemctl --user is-active "$n"); hits=$(journalctl --user -u "$n" --since "$start" | grep -ciE ' 401|unauthori')
  else n=$u; active=$(systemctl is-active "$n"); hits=$(sudo journalctl -u "$n" --since "$start" | grep -ciE ' 401|unauthori'); fi
  if [ "$active" = active ] && [ "$hits" = 0 ]; then echo "$n: ok"; else echo "$n: error ($active, $hits auth failures in its log)"; fail=1; fi
done
case "$agent$brain" in *error*) fail=1;; esac
exit $fail
