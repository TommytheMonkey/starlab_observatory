#!/usr/bin/env bash
# Observatory SSH: keys only, no passwords (2026-12-04), without locking Tommy out.
#
#   sudo deploy/access/ssh-keys-only.sh [--dry-run] [--window MIN] [--force]   apply, with automatic rollback armed
#   sudo deploy/access/ssh-keys-only.sh --confirm      keep it (cancels the rollback)
#   sudo deploy/access/ssh-keys-only.sh --rollback     passwords back on, now
#   sudo deploy/access/ssh-keys-only.sh --status
#
# Refuses to start unless:
#   - tommy has at least one key in ~tommy/.ssh/authorized_keys;
#   - /etc/starlab/access.env names the emergency hop, the brain's address and the addresses to check
#     (deploy/access/access.example.env);
#   - the emergency hop works with keys alone: EMERGENCY_HOP -> observatory-lan (this computer's LAN address), BatchMode;
#   - every address tommy logged in from with a password in the last 30 days has logged in with a key since
#     (otherwise that device would be locked out; --force skips only this check);
#   - the brain's account (starlab-agent) is already key-only.
# Then: writes /etc/ssh/sshd_config.d/01-starlab-keys-only.conf (sshd takes the first value it reads, so 01 wins over
# anything later), checks it with sshd -t, arms a timer that removes it again after --window minutes (default 10),
# reloads sshd (open sessions stay), and checks: password and keyboard-interactive no longer offered, the hop still
# works. Any failure rolls back at once. Then open a NEW session from each device and run --confirm.
# Not affected: the console login on observatory itself, sudo (still asks your password), Tailscale (SSH off).
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
. "$HERE/../bluewatch/lib.sh"

DROPIN=/etc/ssh/sshd_config.d/01-starlab-keys-only.conf
TIMER=starlab-ssh-keys-rollback
load_site_env
MB=${EMERGENCY_HOP:-}
MB_KEY=${EMERGENCY_HOP_KEY:-/home/tommy/.ssh/id_ed25519_monkeybrain}
WINDOW=10 MODE=apply DRY_RUN=0 FORCE=0
while [ $# -gt 0 ]; do
  case "$1" in
    --dry-run|-n) DRY_RUN=1; shift ;;
    --window) WINDOW=${2:?}; shift 2 ;;
    --force) FORCE=1; shift ;;
    --confirm) MODE=confirm; shift ;;
    --rollback) MODE=rollback; shift ;;
    --status) MODE=status; shift ;;
    -h|--help) sed -n '2,/^set -e/p' "$0" | sed '$d; s/^# \{0,1\}//'; exit 0 ;;
    *) die "unknown argument $1 (--help)" ;;
  esac
done
[ "$(id -u)" = 0 ] || die "run it with sudo"

offered() {   # the auth methods sshd offers tommy now, e.g. "publickey,password"
  ssh -o BatchMode=yes -o PubkeyAuthentication=no -o IdentitiesOnly=yes -o StrictHostKeyChecking=no \
      -o UserKnownHostsFile=/dev/null -o ConnectTimeout=5 tommy@127.0.0.1 true 2>&1 \
    | sed -nE 's/.*Permission denied \(([^)]*)\).*/\1/p' | head -1
}
hop() {       # the emergency hop with keys only, as tommy: observatory -> monkeybrain -> observatory-lan
  runuser -u tommy -- ssh -o BatchMode=yes -o ConnectTimeout=8 -i "$MB_KEY" "$MB" \
    'ssh -o BatchMode=yes -o PreferredAuthentications=publickey -o ConnectTimeout=8 observatory-lan true' >/dev/null 2>&1
}
rollback_now() {
  rm -f "$DROPIN"; systemctl reload ssh
  systemctl stop "$TIMER.timer" 2>/dev/null || true
  say "rolled back: sshd offers $(offered)"
}

case "$MODE" in
  status) say "drop-in: $([ -f "$DROPIN" ] && echo present || echo absent); offered to tommy: $(offered); rollback timer: $(systemctl is-active "$TIMER.timer" 2>/dev/null || true)"; exit 0 ;;
  confirm) systemctl stop "$TIMER.timer" 2>/dev/null || true; [ -f "$DROPIN" ] || die "$DROPIN is not there (rolled back already?)"
           say "kept: keys only (offered: $(offered))"; exit 0 ;;
  rollback) rollback_now; exit 0 ;;
esac

# ------------------------------------------------------------------ checks before anything changes
[ -n "$MB" ] && [ -n "${BRAIN_ADDR:-}" ] && [ -n "${PASSWORD_CHECK_ADDRS:-}" ] \
  || die "set EMERGENCY_HOP, BRAIN_ADDR and PASSWORD_CHECK_ADDRS in $SITE_ENV first (example: $HERE/access.example.env)"
fail=0
n=$(grep -cE '^[^#]*(ssh-|ecdsa-|sk-)' /home/tommy/.ssh/authorized_keys 2>/dev/null || true)
[ "${n:-0}" -gt 0 ] && ok "tommy has $n key(s) in authorized_keys" || { warn "tommy has no key in authorized_keys"; fail=1; }
awk '!/^#/ && NF {print "        " $NF}' /home/tommy/.ssh/authorized_keys
hop && ok "emergency hop works with keys only ($MB -> observatory-lan)" || { warn "emergency hop failed ($MB -> observatory-lan, BatchMode)"; fail=1; }

# password logins in the last 30 days, per address, and whether a key login from there came after the last one
mapfile -t locked < <(journalctl -q -u ssh --since "-30 days" -o short-unix --no-pager 2>/dev/null | awk '
  / Accepted password for tommy from / {for (i=1;i<=NF;i++) if ($i=="from") pw[$(i+1)]=$1}
  / Accepted publickey for tommy from / {for (i=1;i<=NF;i++) if ($i=="from") pk[$(i+1)]=$1}
  END {for (a in pw) if (!(a in pk) || pk[a] < pw[a]) print a}')
for a in "${locked[@]}"; do
  name=$(tailscale status 2>/dev/null | awk -v a="$a" '$1==a {print $2}')
  warn "$a${name:+ ($name)} logged in with a password and not with a key since: it would be locked out (ssh-copy-id from it first)"
done
[ ${#locked[@]} = 0 ] && ok "every device that used a password in 30 days has used a key since"
[ ${#locked[@]} -gt 0 ] && [ "$FORCE" = 0 ] && fail=1

sshd -T -C user=starlab-agent,host=brain,addr=$BRAIN_ADDR 2>/dev/null | grep -qx 'authenticationmethods publickey' \
  && ok "the brain's account (starlab-agent) is already key-only" || { warn "starlab-agent is not key-only"; fail=1; }
say "sshd offers tommy now: $(offered)"
[ $fail = 0 ] || die "not turning passwords off (see above)"

CONTENT='# Starlab (deploy/access/ssh-keys-only.sh, 2026-12-04): keys only for everyone. 01 = read first, so it wins.
PasswordAuthentication no
KbdInteractiveAuthentication no
PermitEmptyPasswords no'
if [ "$DRY_RUN" = 1 ]; then say "dry run: would write $DROPIN:"; echo "$CONTENT" | sed 's/^/        /'; exit 0; fi

# ------------------------------------------------------------------ apply, with the rollback armed first
echo "$CONTENT" > "$DROPIN"; chmod 644 "$DROPIN"
sshd -t || { rm -f "$DROPIN"; die "sshd -t refused the config; removed it, nothing reloaded"; }
systemctl stop "$TIMER.timer" 2>/dev/null || true; systemctl reset-failed "$TIMER.service" 2>/dev/null || true
systemd-run -q --unit "$TIMER" --on-active="${WINDOW}m" /bin/sh -c "rm -f $DROPIN && systemctl reload ssh"
ok "rollback armed: passwords come back in $WINDOW min unless --confirm"
act "reload sshd (open sessions stay)"; systemctl reload ssh; sleep 1

bad=0
[ "$(offered)" = publickey ] && ok "sshd now offers tommy: publickey only" || { warn "sshd still offers: $(offered)"; bad=1; }
for addr in $PASSWORD_CHECK_ADDRS; do
  sshd -T -C "user=tommy,host=x,addr=$addr" | grep -qx 'passwordauthentication no' || { warn "sshd -T: passwords still on for $addr"; bad=1; }
done
hop && ok "emergency hop still works" || { warn "emergency hop failed after the change"; bad=1; }
[ $bad = 0 ] || { warn "rolling back now"; rollback_now; exit 1; }
say "Now open a NEW ssh session to observatory from each of your devices (keep this one open)."
say "All fine: sudo $0 --confirm   (otherwise passwords come back by themselves in $WINDOW min)"
