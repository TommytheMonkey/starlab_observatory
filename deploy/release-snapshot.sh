#!/usr/bin/env bash
# Keep the installed Starlab release so an upgrade can be undone with one command. install.sh --upgrade installs over
# /opt/starlab/venv and backs up only the database; this keeps the code.
#
#   sudo deploy/release-snapshot.sh save                 copy /opt/starlab/venv + VERSION to /opt/starlab/releases/<VERSION>/
#   sudo deploy/release-snapshot.sh list
#   sudo deploy/release-snapshot.sh restore <VERSION>    put that release back and restart what runs from it
#
# restore: the current release is first saved too (so a restore can itself be undone), then the saved venv is copied
# back to the same path (its scripts carry that path), VERSION restored, and every unit whose ExecStart runs
# /opt/starlab/venv is restarted, or, if its module doesn't exist in the restored release (aobs.adsb, aobs.worldwatch
# before they existed), stopped. The database is not touched: restore it separately (docs/backup-and-restore.md) only
# if a migration ran, which none between 0.1.0+e456e3b and the World Watch S3 commits does.
set -euo pipefail
PREFIX=${PREFIX:-/opt/starlab}
RELEASES=$PREFIX/releases
UNITS_DIR=${UNITS_DIR:-/etc/systemd/system}
SYSTEMCTL=${SYSTEMCTL:-systemctl}
say() { printf '%s  %s\n' "$(date '+%H:%M:%S')" "$*"; }
die() { say "STOPPED: $*"; exit 1; }
[ "$(id -u)" = 0 ] || [ -n "${RELEASE_SNAPSHOT_TEST:-}" ] || die "run it with sudo"
[ -x "$PREFIX/venv/bin/python3" ] || die "no Starlab venv in $PREFIX"

save() {   # save [NAME]: copy the installed venv and VERSION
  local v; v=${1:-$(cat "$PREFIX/VERSION")}
  [ -n "$v" ] || die "no VERSION in $PREFIX"
  if [ -d "$RELEASES/$v" ]; then say "release $v already saved ($RELEASES/$v)"; return; fi
  install -d -m 755 "$RELEASES"
  cp -a "$PREFIX/venv" "$RELEASES/$v.tmp-venv"
  install -d -m 755 "$RELEASES/$v.tmp"
  mv "$RELEASES/$v.tmp-venv" "$RELEASES/$v.tmp/venv"
  cp -p "$PREFIX/VERSION" "$RELEASES/$v.tmp/VERSION"
  mv "$RELEASES/$v.tmp" "$RELEASES/$v"
  say "saved $v in $RELEASES/$v ($(du -sh "$RELEASES/$v" | cut -f1)). Undo an upgrade with:"
  say "  sudo $(readlink -f "$0") restore $v"
}

units_on_venv() {   # the units whose ExecStart runs this venv: "unit module" (module empty for starlab itself)
  grep -l "^ExecStart=$PREFIX/venv/bin/" "$UNITS_DIR"/*.service 2>/dev/null | while read -r f; do
    m=$(sed -n "s|^ExecStart=$PREFIX/venv/bin/python3\{0,1\} -m \([a-z0-9_.]*\).*|\1|p" "$f" | head -1)
    echo "$(basename "$f") ${m:-}"
  done
}

restore() {
  local v=${1:?restore needs a VERSION (see: list)}
  [ -x "$RELEASES/$v/venv/bin/python3" ] || die "no saved release $v (see: list)"
  local cur; cur=$(cat "$PREFIX/VERSION")
  [ "$cur" = "$v" ] && die "$v is already installed"
  save "$cur"                                            # the release being replaced can be put back too
  say "restoring $v (replacing $cur)"
  "$SYSTEMCTL" stop starlab.service || true
  rm -rf "$PREFIX/venv.rollback-old"
  mv "$PREFIX/venv" "$PREFIX/venv.rollback-old"
  cp -a "$RELEASES/$v/venv" "$PREFIX/venv"
  cp -p "$RELEASES/$v/VERSION" "$PREFIX/VERSION"
  rm -rf "$PREFIX/venv.rollback-old"
  units_on_venv | while read -r unit mod; do
    if [ -n "$mod" ] && ! "$PREFIX/venv/bin/python3" -c "import importlib.util, sys; sys.exit(importlib.util.find_spec('$mod') is None)" 2>/dev/null; then
      "$SYSTEMCTL" disable --now "$unit" >/dev/null 2>&1 || true
      say "  $unit stopped and disabled: $mod is not in $v"
    elif "$SYSTEMCTL" is-enabled -q "$unit" 2>/dev/null || [ "$unit" = starlab.service ]; then
      "$SYSTEMCTL" restart "$unit" && say "  $unit restarted"
    fi
  done
  say "Starlab $(cat "$PREFIX/VERSION") restored. Check: deploy/rflog/check-rfobs.sh --wait 30 (as tommy)"
}

case "${1:-}" in
  save) save ;;
  list) ls -1 "$RELEASES" 2>/dev/null | grep -v '\.tmp' || echo "(none saved)" ;;
  restore) restore "${2:-}" ;;
  *) echo "usage: sudo $0 save | list | restore <VERSION>"; exit 2 ;;
esac
