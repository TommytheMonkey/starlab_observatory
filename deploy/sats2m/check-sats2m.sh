#!/usr/bin/env bash
# 2m Sats after setup, as tommy (no sudo): the watch's status, R05's lease and bias tee, the planned passes, the
# Direwolf config (receive only) and that nothing listens beyond 127.0.0.1.
set -uo pipefail
PY=/opt/starlab/venv/bin/python3
ok() { printf '  ok    %s\n' "$*"; }
bad() { printf '  FAIL  %s\n' "$*"; FAILED=1; }
FAILED=0
systemctl is-active --quiet starlab-sats2m && ok "starlab-sats2m running" || bad "starlab-sats2m not running"
"$PY" - <<'PY' || FAILED=1
import json, sys
from aobs.sats2m.config import load
from aobs.sats2m.cli import _api
s = load()
st = _api(s, "/v1/sats2m")
if "state" not in st:
    print("  FAIL  no status:", st); sys.exit(1)
print(f"  ok    state {st['state']}: {st['detail']}")
print(f"  {'ok  ' if st['bias_tee'] in ('off', 'unknown') else 'FAIL'}  bias tee {st['bias_tee']}")
p = _api(s, "/v1/sats2m/passes")
rows = p.get("passes") or []
print(f"  ok    {len(rows)} passes planned ({sum(r['decision'] == 'booked' for r in rows)} booked)"
      + (f"; error: {p['error']}" if p.get("error") else ""))
for r in rows[:8]:
    print(f"        {r['aos'][5:16]}Z {r['name']:9} {r['max_elevation_deg']:5.1f}°  {r['decision']:7} {r['why']}")
conf = (s.path("direwolf.conf")).read_text() if s.path("direwolf.conf").exists() else ""
from aobs.sats2m.aprs import FORBIDDEN
words = {l.split()[0].upper() for l in conf.splitlines() if l.strip() and not l.startswith("#")}
print(f"  {'FAIL' if words & set(FORBIDDEN) else 'ok  '}  direwolf.conf receive only ({', '.join(sorted(words)) or 'not written yet'})")
PY
if ss -ltnp 2>/dev/null | grep -E ':8766\b' | grep -vq '127.0.0.1:8766'; then bad "control port 8766 listens beyond 127.0.0.1"; else ok "control port on 127.0.0.1 only"; fi
if pgrep -u tommy -a direwolf | grep -q direwolf; then ok "direwolf: $(pgrep -u tommy -a direwolf | head -1 | cut -c1-120)"; fi
exit $FAILED
