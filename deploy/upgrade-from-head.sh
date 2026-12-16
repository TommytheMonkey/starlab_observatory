#!/usr/bin/env bash
# Upgrade the installed Starlab to this checkout's committed HEAD, the way rotate-broker-token.sh does it (a clean
# worktree of HEAD, install.sh --upgrade, database backup first), without rotating the broker token.
#
#   sudo /home/tommy/starlab-dev/deploy/upgrade-from-head.sh [--ref BRANCH-OR-COMMIT] [--force]
#
# --ref deploys that commit instead of ~/starlab-dev's HEAD (any branch of the same repository, e.g.
# --ref feature/bluewatch). It must contain what is installed now. ~/starlab-dev's files are never touched.
#
# --leave INSTALLED  deploy --ref although it doesn't contain the installed commit, which must be exactly INSTALLED
#   (typed out, so it is never accidental). Lists what is left behind, and refuses if those commits changed anything
#   under src/ other than adding files that nothing else imports, or touched the database (no way back for data).
#   2026-12-04: production had the LoRa hub's 2cb054e (one unused module, aobs/lorahub.py) from the other branch.
#
# Refuses to start while a scheduled capture runs, while the pirate watch is recording, or when a booked recording's
# reservation starts within GUARD_MIN minutes (default 20). Also waits while a recording of the last hours is still
# being processed, for SETTLE_MIN minutes (default 2) after any recording ends, and while a Sonde Watch launch window
# is open or starts within GUARD_MIN (a restart drops its R07 lease mid-flight); --force skips only these last three.
# Waits up to MAX_WAIT_MIN (default 30) for a quiet moment. The checks: deploy/upgrade_quiet.py.
# Never installs uncommitted edits. The pirate watch, RF log and other watches run from /opt/starlab/venv and are not
# restarted: each keeps the code it started with until its own restart.
set -euo pipefail
DEV=/home/tommy/starlab-dev
# the watch writes status.json in its data_dir (piratewatch.toml), which can move (swap test 2026-11-15)
STATUS=$(python3 -c 'import tomllib, os; c = tomllib.load(open("/home/tommy/.config/starlab/piratewatch.toml", "rb"))
print(os.path.join(c.get("piratewatch", {}).get("data_dir", "/data/archive/pirate-watch"), "status.json"))' 2>/dev/null \
  || echo /data/archive/pirate-watch/status.json)
MAX_WAIT_MIN=${MAX_WAIT_MIN:-30}
GUARD_MIN=${GUARD_MIN:-20}
SETTLE_MIN=${SETTLE_MIN:-2}
SONDE_CONFIG=${SONDE_CONFIG:-/home/tommy/.config/starlab/sonde.toml}
HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
say() { printf '%s  %s\n' "$(date '+%H:%M:%S')" "$*"; }
die() { say "STOPPED: $*"; exit 1; }
REF=HEAD LEAVE= FORCE=0
while [ $# -gt 0 ]; do
  case "$1" in
    --ref) REF=${2:?--ref needs a branch or commit}; shift 2 ;;
    --leave) LEAVE=${2:?--leave needs the installed commit}; shift 2 ;;
    --force) FORCE=1; shift ;;
    *) die "unknown argument $1 (usage: upgrade-from-head.sh [--ref BRANCH-OR-COMMIT] [--force])" ;;
  esac
done
[ "$(id -u)" = 0 ] || die "run it with sudo"

TOKEN_FILE=$(/opt/starlab/venv/bin/python3 -c 'from aobs.config import load_config; print(load_config("/etc/starlab/starlab.toml").section("broker")["token_file"])')
installed=$(sed -E 's/^.*\+([0-9a-f]+).*$/\1/' /opt/starlab/VERSION)
head=$(git -C "$DEV" rev-parse --short --verify "$REF^{commit}") || die "$REF is not a commit in $DEV"
[ "$installed" != "$head" ] || die "Starlab $installed is already installed; nothing to do"
if ! git -C "$DEV" merge-base --is-ancestor "$installed" "$head" 2>/dev/null; then
  [ -n "$LEAVE" ] || die "installed $installed is not an ancestor of HEAD $head; refusing (see --leave)"
  [ "$(git -C "$DEV" rev-parse --short --verify "$LEAVE^{commit}" 2>/dev/null)" = "$installed" ] \
    || die "--leave $LEAVE is not the installed commit $installed; refusing"
  base=$(git -C "$DEV" merge-base "$installed" "$head")
  say "leaving behind what $installed has and $head doesn't:"
  git -C "$DEV" log --oneline "$head..$installed" | sed 's/^/      /'
  left=$(git -C "$DEV" diff --name-status "$base" "$installed" -- src)
  echo "$left" | sed 's/^/      /'
  # only new modules may be left behind, nothing that changes code still installed or the database
  echo "$left" | grep -qvE '^A[[:space:]]src/' && [ -n "$left" ] \
    && die "the left-behind commits change existing code under src/; merge instead"
  for f in $(echo "$left" | awk '{print $2}'); do
    m=$(basename "$f" .py)
    git -C "$DEV" grep -qE "(import|from) .*\b$m\b" "$installed" -- src ':!'"$f" \
      && die "$f is imported elsewhere in $installed; merge instead"
    grep -qiE 'CREATE TABLE|ALTER TABLE|migrat' <(git -C "$DEV" show "$installed:$f") \
      && die "$f touches the database; merge instead"
  done
  say "nothing left behind is imported or touches the database"
fi
say "will upgrade $installed -> $head:"
git -C "$DEV" log --oneline "$installed..$head" | sed 's/^/      /'

quiet() {
  /opt/starlab/venv/bin/python3 -I "$HERE/upgrade_quiet.py" "$STATUS" "$TOKEN_FILE" "$GUARD_MIN" "$SETTLE_MIN" "$FORCE" \
    "$SONDE_CONFIG"
}
deadline=$(( $(date +%s) + MAX_WAIT_MIN * 60 )); last=""
while why=$(quiet) && [ -n "$why" ]; do
  [ "$why" != "$last" ] && say "waiting: $why"; last=$why
  [ "$(date +%s)" -lt "$deadline" ] || die "no quiet moment in $MAX_WAIT_MIN min; nothing changed"
  sleep 5
done

CLEAN=$(mktemp -d /tmp/starlab-deploy-XXXXXX); chown tommy:tommy "$CLEAN"; rmdir "$CLEAN"
sudo -u tommy git -C "$DEV" worktree add --quiet --detach "$CLEAN" "$head"
trap 'sudo -u tommy git -C "$DEV" worktree remove --force "$CLEAN" 2>/dev/null || true' EXIT
say "upgrading Starlab $installed -> $head ($(git -C "$DEV" log --oneline -1 "$head")), from a clean checkout"
bash "$CLEAN/install.sh" --upgrade --yes

for _ in $(seq 60); do
  code=$(curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:8751/v1/rf || true)
  [ "$code" = 401 ] || [ "$code" = 200 ] && break
  sleep 2
done
systemctl is-active --quiet starlab || die "Starlab did not come back: journalctl -u starlab -n 80"
code=$(curl -s -o /dev/null -w '%{http_code}' -H "Authorization: Bearer $(tr -d '[:space:]' < "$TOKEN_FILE")" http://127.0.0.1:8751/v1/state)
[ "$code" = 200 ] || die "Starlab is up but refuses its own token (HTTP $code): journalctl -u starlab -n 80"
say "Starlab $(cat /opt/starlab/VERSION) is running; the broker token is unchanged"
