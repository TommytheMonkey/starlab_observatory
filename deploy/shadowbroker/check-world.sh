#!/usr/bin/env bash
# World Watch (ShadowBroker) S1 checks. Read-only for the running install; the route tests run against a throwaway
# copy of the backend (same image, empty temp data dir, --network none), never against the live one.
#
#   sudo deploy/shadowbroker/check-world.sh [--only SECTION]     sections: install lockdown tor guard routes ports feeds shell gate
#
# Exit 0 only if every check passed. The report is in /var/tmp/world-check-<time>/ (no secrets in it).
set -uo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
OPT=/opt/starlab-shadowbroker
DATA=/data/shadowbroker
B=starlab-world-backend F=starlab-world-frontend
ONLY=""
[ "${1:-}" = --only ] && ONLY=${2:-}
[ "$(id -u)" = 0 ] || { echo "run it with sudo" >&2; exit 2; }
REPORT=/var/tmp/world-check-$(date +%Y%m%d-%H%M%S); install -d -m 700 "$REPORT"
PASS=0 FAILN=0 WARNN=0
pass() { PASS=$((PASS+1)); printf '  PASS  %s\n' "$*" | tee -a "$REPORT/summary.txt"; }
fail() { FAILN=$((FAILN+1)); printf '  FAIL  %s\n' "$*" | tee -a "$REPORT/summary.txt"; }
warn() { WARNN=$((WARNN+1)); printf '  WARN  %s\n' "$*" | tee -a "$REPORT/summary.txt"; }
check() { local what=$1; shift; if "$@" >/dev/null 2>&1; then pass "$what"; else fail "$what"; fi; }
section() { [ -z "$ONLY" ] || [ "$ONLY" = "$1" ]; }
head1() { printf '\n== %s\n' "$*" | tee -a "$REPORT/summary.txt"; }
# shellcheck disable=SC1091
. "$HERE/PINS"
envof() { docker inspect "$1" --format '{{range .Config.Env}}{{println .}}{{end}}' | sed -n "s/^$2=//p" | head -1; }
procs() { docker exec "$1" sh -c 'for p in /proc/[0-9]*; do tr "\0" " " < $p/cmdline 2>/dev/null; echo; done' 2>/dev/null | grep -v '^$' | grep -v 'for p in'; }
listens() {  # LISTEN sockets inside a container's network namespace, as ip:port
  docker exec "$1" cat /proc/net/tcp /proc/net/tcp6 2>/dev/null | python3 -I -c '
import sys, socket
for l in sys.stdin:
    p = l.split()
    if len(p) > 3 and p[3] == "0A":
        a, port = p[1].split(":"); b = bytes.fromhex(a)
        ip = socket.inet_ntoa(b[::-1]) if len(b) == 4 else socket.inet_ntop(socket.AF_INET6, b"".join(b[i:i+4][::-1] for i in range(0, 16, 4)))
        print(f"{ip}:{int(port, 16)}")'; }

# ---------------------------------------------------------------- install
if section install; then
  head1 "install"
  check "starlab-shadowbroker.service active" systemctl is-active -q starlab-shadowbroker.service
  check "starlab-shadowbroker.service enabled" systemctl is-enabled -q starlab-shadowbroker.service
  for c in $B $F; do
    check "$c healthy" test "$(docker inspect -f '{{.State.Health.Status}}' $c 2>/dev/null)" = healthy
    check "$c read-only root filesystem" test "$(docker inspect -f '{{.HostConfig.ReadonlyRootfs}}' $c)" = true
    check "$c drops all capabilities" test "$(docker inspect -f '{{json .HostConfig.CapDrop}}' $c)" = '["ALL"]'
    check "$c no-new-privileges" sh -c "docker inspect -f '{{json .HostConfig.SecurityOpt}}' $c | grep -q no-new-privileges"
    check "$c has a memory cap" test "$(docker inspect -f '{{.HostConfig.Memory}}' $c)" -gt 0
  done
  check "backend memory cap 3 GiB" test "$(docker inspect -f '{{.HostConfig.Memory}}' $B)" = 3221225472
  check "backend image built from the pinned digest" test "$(docker inspect -f '{{index .Config.Labels "org.starlab.world.base"}}' "$(docker inspect -f '{{.Image}}' $B)")" = "$BACKEND"
  check "frontend image is the pinned digest" sh -c "docker image inspect '$(docker inspect -f '{{.Image}}' $F)' --format '{{json .RepoDigests}}' | grep -qF '${FRONTEND##*@}'"
  check "backend runs as system user starlab-world" test "$(docker inspect -f '{{.Config.User}}' $B)" = "$(id -u starlab-world):$(id -g starlab-world)"
  check "$OPT/.env is root-owned mode 600" test "$(stat -c '%U %a' $OPT/.env)" = "root 600"
  check "$DATA is starlab-world's, mode 700" test "$(stat -c '%U %a' $DATA)" = "starlab-world 700"
fi

# ---------------------------------------------------------------- lockdown settings
if section lockdown; then
  head1 "lockdown settings (running containers)"
  for kv in SHADOWBROKER_LAN_MODE=1 SHADOWBROKER_UNTRUSTED_LOOPBACK=true MESH_NODE_MODE=perimeter MESH_RNS_ENABLED=false \
            MESH_INFONET_FLEET_JOIN=false MESH_ARTI_ENABLED=false MESH_BOOTSTRAP_SEED_PEERS=none OPENCLAW_ACCESS_TIER=restricted \
            TELEGRAM_OSINT_ENABLED=false NEWS_ENABLED=false SHADOWBROKER_ENABLE_LIVEUAMAP_SCRAPER=false \
            STARLAB_TRAINS_ENABLED=false STARLAB_CARRIERS_ENABLED=false; do
    check "backend $kv" test "$(envof $B "${kv%%=*}")" = "${kv#*=}"
  done
  check "backend has no SHODAN_API_KEY" test -z "$(envof $B SHODAN_API_KEY)"
  check "frontend SHADOWBROKER_LAN_MODE=1" test "$(envof $F SHADOWBROKER_LAN_MODE)" = 1
  check "frontend SHADOWBROKER_STRICT_CSP=1" test "$(envof $F SHADOWBROKER_STRICT_CSP)" = 1
  check "frontend never receives ADMIN_KEY" sh -c "! docker inspect $F --format '{{range .Config.Env}}{{println .}}{{end}}' | grep -q '^ADMIN_KEY='"
  check "preflight passes on the installed config" /usr/bin/python3 -I $OPT/world_preflight.py
fi

# ---------------------------------------------------------------- no Tor, no mesh
if section tor; then
  head1 "no Tor, no InfoNet, no Wormhole"
  for c in $B $F; do
    procs $c > "$REPORT/procs-$c.txt"
    check "$c: no tor process" sh -c "! grep -Eq '(^|/)tor( |$)' '$REPORT/procs-$c.txt'"
    check "$c: no tor binary" sh -c "! docker exec $c sh -c 'command -v tor' >/dev/null 2>&1"
  done
  check "backend: no Wormhole process" sh -c "! grep -q wormhole_server '$REPORT/procs-$B.txt'"
  check "backend: no Wormhole runtime in the image" sh -c "! docker exec $B test -e /app/wormhole_server.py"
  listens $B | sort -u > "$REPORT/listen-backend.txt"
  check "backend listens only on :8000 (and docker DNS)" sh -c "! grep -Ev '^(0\.0\.0\.0|::):8000$|^127\.0\.0\.11:' '$REPORT/listen-backend.txt' | grep -q ."
  check "nothing on 9050 or 8787 in the backend" sh -c "! grep -Eq ':(9050|8787)$' '$REPORT/listen-backend.txt'"
  check "no tor_hidden_service in $DATA" test ! -e "$DATA/tor_hidden_service"
  docker exec $B cat /proc/net/tcp /proc/net/tcp6 2>/dev/null \
    | python3 -I -c 'import sys; [print(int(p[2].split(":")[1], 16)) for p in (l.split() for l in sys.stdin) if len(p) > 3 and p[3] == "01"]' \
    | sort -n | uniq -c > "$REPORT/remote-ports.txt"
  check "backend's outbound connections are only to 80/443 (no Tor relay ports)" sh -c "! awk '{print \$2}' '$REPORT/remote-ports.txt' | grep -Evx '80|443|8000' | grep -q ."
fi

# ---------------------------------------------------------------- startup guard
if section guard; then
  head1 "startup guard (image) and preflight (unit) refuse without the lockdown settings"
  img=$LOCAL_BACKEND
  base=(-e ADMIN_KEY=$(python3 -I -c 'import secrets;print(secrets.token_hex(24))') -e MESH_NODE_MODE=perimeter -e MESH_RNS_ENABLED=false
        -e MESH_INFONET_FLEET_JOIN=false -e OPENCLAW_ACCESS_TIER=restricted)
  rc() { docker run --rm --network none --read-only --cap-drop ALL "$@" "$img" true >/dev/null 2>&1; echo $?; }
  check "image refuses without SHADOWBROKER_LAN_MODE (exit 78)" test "$(rc "${base[@]}" -e SHADOWBROKER_UNTRUSTED_LOOPBACK=true)" = 78
  check "image refuses without SHADOWBROKER_UNTRUSTED_LOOPBACK (exit 78)" test "$(rc "${base[@]}" -e SHADOWBROKER_LAN_MODE=1)" = 78
  check "image refuses SHADOWBROKER_LAN_MODE=0 (exit 78)" test "$(rc "${base[@]}" -e SHADOWBROKER_LAN_MODE=0 -e SHADOWBROKER_UNTRUSTED_LOOPBACK=true)" = 78
  check "image starts with both set" test "$(rc "${base[@]}" -e SHADOWBROKER_LAN_MODE=1 -e SHADOWBROKER_UNTRUSTED_LOOPBACK=true)" = 0
  docker compose --project-directory $OPT -f $OPT/compose.yml config --format json > "$REPORT/.cfg.json" 2>/dev/null
  for k in SHADOWBROKER_LAN_MODE SHADOWBROKER_UNTRUSTED_LOOPBACK; do
    python3 -I -c 'import json,sys; c=json.load(open(sys.argv[1])); c["services"]["backend"]["environment"].pop(sys.argv[2]); json.dump(c, open(sys.argv[1]+".x","w"))' "$REPORT/.cfg.json" "$k"
    check "unit preflight refuses a config without $k" sh -c "! /usr/bin/python3 -I $OPT/world_preflight.py --config-json '$REPORT/.cfg.json.x'"
  done
  rm -f "$REPORT/.cfg.json" "$REPORT/.cfg.json.x"   # holds the admin key
  check "unit doesn't restart-loop on a guard refusal (RestartPreventExitStatus=78)" sh -c "systemctl show starlab-shadowbroker.service -p RestartPreventExitStatus | grep -q 78"
fi

# ---------------------------------------------------------------- Tor-starting routes, on a throwaway backend
if section routes; then
  head1 "routes that could start Tor fail cleanly (throwaway backend, --network none)"
  tmp=$(mktemp -d /var/tmp/world-probe-XXXXXX); chown starlab-world:starlab-world "$tmp"; chmod 700 "$tmp"
  key=$(python3 -I -c 'import secrets;print(secrets.token_hex(24))')
  docker rm -f world-probe >/dev/null 2>&1
  docker run -d --name world-probe --network none --read-only --tmpfs /tmp --cap-drop ALL --security-opt no-new-privileges:true \
    --user "$(id -u starlab-world):$(id -g starlab-world)" -v "$tmp:/app/data" -e HOME=/tmp -e ADMIN_KEY=$key \
    -e MESH_SECURE_STORAGE_SECRET=$key -e MESH_DM_TOKEN_PEPPER=$key -e SHADOWBROKER_LAN_MODE=1 \
    -e SHADOWBROKER_UNTRUSTED_LOOPBACK=true -e SHADOWBROKER_ALLOWED_ORIGINS=https://world.invalid \
    -e OPENCLAW_ACCESS_TIER=restricted -e MESH_NODE_MODE=perimeter -e MESH_RNS_ENABLED=false \
    -e MESH_INFONET_FLEET_JOIN=false -e MESH_BOOTSTRAP_SEED_PEERS=none "$LOCAL_BACKEND" >/dev/null
  for _ in $(seq 60); do docker exec world-probe curl -fs -o /dev/null http://127.0.0.1:8000/api/health 2>/dev/null && break; sleep 3; done
  R="$REPORT/route"
  call() {  # call METHOD PATH [JSON] -> "HTTP body"
    docker exec -e K="$key" world-probe sh -c 'curl -s -m 60 -o /tmp/o -w "%{http_code} " -X "$1" -H "X-Admin-Key: $K" -H "Content-Type: application/json" ${3:+-d "$3"} "http://127.0.0.1:8000$2"; head -c 400 /tmp/o' _ "$@"; }
  call POST /api/settings/tor/start > "$R"; echo "tor/start: $(head -c 300 "$R")" >> "$REPORT/routes.txt"
  check "POST /api/settings/tor/start: 200 ok:false" grep -q '^200 .*"ok":false' "$R"
  call POST /api/wormhole/join > "$R"; echo "wormhole/join: $(head -c 300 "$R")" >> "$REPORT/routes.txt"
  check "POST /api/wormhole/join: no server error" grep -Eq '^(200|4[0-9][0-9]) ' "$R"
  call PUT /api/settings/node '{"enabled":true}' > "$R"; echo "settings/node: $(head -c 300 "$R")" >> "$REPORT/routes.txt"
  check "PUT /api/settings/node enabled: node stays off (perimeter)" grep -q '"node_enabled":false' "$R"
  call POST /api/mesh/infonet/swarm/join > "$R"; echo "swarm/join: $(head -c 300 "$R")" >> "$REPORT/routes.txt"
  check "POST /api/mesh/infonet/swarm/join: ok:false" grep -q '"ok":false' "$R"
  call POST /api/ai/channel/command '{"cmd":"ensure_infonet_ready","args":{}}' > "$R"; echo "agent ensure_infonet_ready: $(head -c 300 "$R")" >> "$REPORT/routes.txt"
  check "agent command ensure_infonet_ready: 403 (restricted tier)" grep -q '^403 .*full access tier' "$R"
  procs world-probe > "$REPORT/procs-probe.txt"
  check "after all of them: no tor process" sh -c "! grep -Eq '(^|/)tor( |$)' '$REPORT/procs-probe.txt'"
  check "after all of them: no Wormhole process" sh -c "! grep -q wormhole_server '$REPORT/procs-probe.txt'"
  check "after all of them: no tor_hidden_service dir" test ! -e "$tmp/tor_hidden_service"
  listens world-probe > "$REPORT/listen-probe.txt"
  check "after all of them: nothing on 9050/8787" sh -c "! grep -Eq ':(9050|8787)$' '$REPORT/listen-probe.txt'"
  ws=$(docker exec world-probe python -c '
import asyncio, websockets
async def main():
    try:
        async with websockets.connect("ws://127.0.0.1:8000/api/ai/channel/ws") as w:
            await w.recv()
            print("open")
    except websockets.ConnectionClosed as e:
        print("closed", e.rcvd.code if e.rcvd else None)
    except Exception as e:
        print("error", type(e).__name__)
asyncio.run(main())' 2>&1 | tail -1)
  echo "agent ws without HMAC: $ws" >> "$REPORT/routes.txt"
  check "agent WebSocket from loopback without HMAC is refused (4001)" test "$ws" = "closed 4001"
  docker rm -f world-probe >/dev/null 2>&1; rm -rf "$tmp" "$R"
fi

# ---------------------------------------------------------------- ports
if section ports; then
  head1 "loopback only (Docker's published ports bypass ufw)"
  ss -ltnH | awk '{print $4}' > "$REPORT/host-listen.txt"
  check "8758 and 8759 listen on 127.0.0.1" sh -c "grep -qx '127.0.0.1:8758' '$REPORT/host-listen.txt' && grep -qx '127.0.0.1:8759' '$REPORT/host-listen.txt'"
  check "8758/8759 not bound to any other address" sh -c "! grep -E ':(8758|8759)$' '$REPORT/host-listen.txt' | grep -vq '^127\.0\.0\.1:'"
  check "nothing listens on 3000 or 8000" sh -c "! grep -Eq ':(3000|8000)$' '$REPORT/host-listen.txt'"
  addrs=$(ip -4 -o addr show scope global | awk '$2!~/^(docker|br-|veth)/{split($4,a,"/"); print a[1]}')
  for a in $addrs; do for p in 8758 8759 3000 8000; do
    check "refused on $a:$p" sh -c "! timeout 3 bash -c 'exec 3<>/dev/tcp/$a/$p' 2>/dev/null"
  done; done
  echo "  From another machine on the LAN and on the tailnet, every one of these should fail to connect:"
  echo "    for h in $(echo $addrs); do for p in 8758 8759 3000 8000; do curl -s -m 3 -o /dev/null http://\$h:\$p && echo \"OPEN \$h:\$p\" || echo \"closed \$h:\$p\"; done; done"
fi

# ---------------------------------------------------------------- feeds, headers, disk
if section feeds; then
  head1 "feeds, headers, disk"
  curl -s -m 10 http://127.0.0.1:8759/api/health > "$REPORT/health.json"
  check "API answers on 127.0.0.1:8759 (version $VERSION)" sh -c "python3 -I -c 'import json,sys; d=json.load(open(sys.argv[1])); sys.exit(d.get(\"version\")!=sys.argv[2])' '$REPORT/health.json' '$VERSION'"
  python3 -I -c 'import json,sys; d=json.load(open(sys.argv[1])); print(json.dumps(d.get("sources",{}), sort_keys=True))' "$REPORT/health.json" > "$REPORT/sources.txt" 2>/dev/null
  key=$(sed -n 's/^ADMIN_KEY=//p' $OPT/.env)
  curl -s -m 10 -H "X-Admin-Key: $key" http://127.0.0.1:8759/api/layers > "$REPORT/layers.json"; unset key
  on=$(python3 -I -c 'import json,sys; d=json.load(open(sys.argv[1])); print(",".join(sorted(k for k,v in d.get("layers",{}).items() if v)))' "$REPORT/layers.json" 2>/dev/null)
  check "only the World layers fetch (on: $on)" test "$on" = "earthquakes,flights,gps_jamming,jets,kiwisdr,military,private,satellites,tracked,volcanoes,weather_alerts"
  # the UI shows some of these as on/LIVE: that is the browser's display default; the backend's switch is what fetches
  for n in cctv telegram_osint global_incidents ukraine_frontline ukraine_alerts correlations contradictions ai_intel \
           sigint_meshtastic sigint_aprs ships_cargo ships_military ships_civilian ships_passenger ships_tracked_yachts \
           crowdthreat; do
    check "layer $n is off" sh -c "python3 -I -c 'import json,sys; sys.exit(json.load(open(sys.argv[1]))[\"layers\"].get(sys.argv[2]) is not False)' '$REPORT/layers.json' $n"
  done
  for v in NEWS_ENABLED FINANCIAL_ENABLED FIMI_ENABLED CROWDTHREAT_ENABLED PREDICTION_MARKETS_ENABLED TELEGRAM_OSINT_ENABLED \
           MESH_RNS_ENABLED STARLAB_CARRIERS_ENABLED STARLAB_TRAINS_ENABLED; do
    check "$v=false (fetcher without a layer switch)" test "$(envof $B $v)" = false
  done
  # what the backend actually connects to: 2 minutes of its TCP table, each remote matched to the hosts World Watch
  # is meant to reach (resolved now; CDNs rotate, so an unmatched address is a warning to look at, not a failure)
  : > "$REPORT/outbound.raw"
  for _ in $(seq 60); do docker exec $B sh -c 'cat /proc/net/tcp /proc/net/tcp6' >> "$REPORT/outbound.raw" 2>/dev/null; sleep 2; done
  python3 -I - "$REPORT/outbound.raw" > "$REPORT/outbound.txt" <<'PY'
import ipaddress, socket, sys
ALLOWED = ["api.adsb.lol", "opendata.adsb.fi", "api.airplanes.live", "earthquake.usgs.gov", "api.weather.gov",
           "webservices.volcano.si.edu", "celestrak.org", "tle.ivanstanojevic.me", "services.swpc.noaa.gov",
           "api.rainviewer.com", "tilecache.rainviewer.com", "www.rainviewer.com", "kiwisdr.com", "rx.linkfanel.net"]
known = {}
for h in ALLOWED:
    try:
        for a in socket.getaddrinfo(h, 443, proto=socket.IPPROTO_TCP):
            known.setdefault(a[4][0], h)
    except OSError:
        pass
seen = set()
for line in open(sys.argv[1]):
    f = line.split()
    if len(f) < 4 or f[0] == "sl" or f[3] == "0A":
        continue
    h, port = f[2].split(":")
    b = bytes.fromhex(h)
    ip = socket.inet_ntoa(b[::-1]) if len(b) == 4 else str(ipaddress.IPv6Address(b"".join(b[i:i+4][::-1] for i in range(0, 16, 4))))
    ip = ip.removeprefix("::ffff:")
    if int(port, 16) == 0 or ipaddress.ip_address(ip).is_private or ipaddress.ip_address(ip).is_loopback:
        continue
    seen.add((ip, int(port, 16)))
for ip, port in sorted(seen):
    print(f"{ip}:{port} {known.get(ip, 'UNMATCHED')}")
PY
  sed 's/^/        /' "$REPORT/outbound.txt"
  check "outbound only to https (443) and http (80)" sh -c "! awk '{split(\$1,a,\":\"); p=a[length(a)]; if (p!=443 && p!=80) bad=1} END{exit !bad}' '$REPORT/outbound.txt'"
  if grep -q UNMATCHED "$REPORT/outbound.txt"; then warn "outbound to addresses no expected host resolves to (CDN rotation, or a new fetcher): see above"
  else pass "every outbound connection goes to a host World Watch is meant to reach"; fi
  curl -s -m 10 -o /dev/null -D "$REPORT/ui-headers.txt" http://127.0.0.1:8758/
  check "UI: X-Frame-Options DENY" grep -qi '^x-frame-options: *DENY' "$REPORT/ui-headers.txt"
  check "UI: enforced CSP has frame-ancestors 'none'" grep -qiE "^content-security-policy: .*frame-ancestors 'none'" "$REPORT/ui-headers.txt"
  check "UI: strict CSP (script-src without 'unsafe-inline')" sh -c "grep -i '^content-security-policy:' '$REPORT/ui-headers.txt' | grep -io \"script-src[^;]*\" | grep -vq unsafe-inline"
  check "UI: Referrer-Policy no-referrer" grep -qi '^referrer-policy: *no-referrer' "$REPORT/ui-headers.txt"
  kb=$(du -sk $DATA | awk '{print $1}')
  if [ "$kb" -gt 2097152 ]; then fail "$DATA uses $((kb/1024)) MB, over the 2 GB budget"
  elif [ "$kb" -gt 1572864 ]; then warn "$DATA uses $((kb/1024)) MB (budget 2 GB, warn at 1.5 GB)"
  else pass "$DATA uses $((kb/1024)) MB of its 2 GB budget"; fi
  docker stats --no-stream --format '{{.Name}} cpu={{.CPUPerc}} mem={{.MemUsage}} net={{.NetIO}} block={{.BlockIO}}' $B $F | tee "$REPORT/stats.txt" | sed 's/^/        /'
fi

# ---------------------------------------------------------------- no shell, no terminal, no WebSockets
if section shell; then
  head1 "no agent shell or terminal; no WebSocket through the gate"
  ws() {  # ws HOST PORT PATH [extra header lines] -> the handshake's status line (101 = a WebSocket was opened)
    python3 -I - "$@" <<'PY'
import socket, ssl, sys
host, port, path = sys.argv[1], int(sys.argv[2]), sys.argv[3]
extra = "".join(f"{h}\r\n" for h in sys.argv[4:])
req = (f"GET {path} HTTP/1.1\r\nHost: {host}:{port}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
       f"Sec-WebSocket-Version: 13\r\nSec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\n{extra}\r\n").encode()
if host.startswith("/"):
    s = socket.socket(socket.AF_UNIX); s.settimeout(10); s.connect(host)
else:
    s = socket.create_connection((host, port), timeout=10)
    if port == 8446:
        s = ssl.create_default_context().wrap_socket(s, server_hostname=host)
s.sendall(req)
print(s.recv(4096).split(b"\r\n", 1)[0].decode(errors="replace"))
PY
  }
  check "the backend image has no agent shell module" sh -c "! docker exec $B sh -c 'ls /app/routers/agent_shell.py /app/services/agent_shell_ws_token.py' 2>/dev/null"
  check "backend: /api/agent-shell/settings is gone (404)" test "$(curl -s -m 10 -o /dev/null -w '%{http_code}' http://127.0.0.1:8759/api/agent-shell/settings)" = 404
  r=$(ws 127.0.0.1 8759 /api/agent-shell/ws 'Origin: http://127.0.0.1:8759')
  check "backend: no shell WebSocket on 127.0.0.1:8759 (got: $r)" sh -c "! echo '$r' | grep -q ' 101 '"
  check "the backend runs only uvicorn (no shell processes)" sh -c "[ \"\$(procs $B | grep -vc uvicorn)\" = 0 ]"
  SOCK=/run/starlab-world-gate/gate.sock
  if [ -S $SOCK ]; then
    me=$(grep -oE '"[^"]+@[^"]+"' /etc/starlab/world-gate.toml | head -1 | tr -d '"')
    ck=$(/opt/starlab/venv/bin/python -c 'import time; from aobs.config import load_config; from aobs.web.auth import sign
c = load_config("/etc/starlab/starlab.toml"); e = int(time.time()) + 60; print(f"aobs_rf={e}.{sign(c, \"session\", e)}")')
    for p in /api/agent-shell/ws /api/voice/session/ws /api/ai/channel/ws /; do
      r=$(ws $SOCK 0 $p "Tailscale-User-Login: $me" "Cookie: $ck")
      check "gate, signed in: WebSocket to $p refused (got: $r)" sh -c "echo '$r' | grep -qE ' 40[034] ' && ! echo '$r' | grep -q ' 101 '"
    done
    c=$(curl -s -m 10 --unix-socket $SOCK -o /dev/null -w '%{http_code}' -H "Tailscale-User-Login: $me" -H "Cookie: $ck" \
        -H 'Upgrade: h2c' -H 'Connection: Upgrade' http://world/api/health)
    check "gate, signed in: any Upgrade header refused (got $c)" test "$c" = 403
    c=$(curl -s -m 10 --unix-socket $SOCK -o /dev/null -w '%{http_code}' -H "Tailscale-User-Login: $me" -H "Cookie: $ck" http://world/api/agent-shell/ws-token)
    check "gate, signed in: /api/agent-shell/ws-token refused (got $c)" test "$c" = 404
    # through Tailscale Serve (https:8446), the way a browser comes in; no session needed to show upgrades are refused
    fqdn=$(tailscale status --self --json 2>/dev/null | python3 -I -c 'import json,sys; print(json.load(sys.stdin)["Self"]["DNSName"].rstrip("."))' 2>/dev/null || true)
    if [ -n "$fqdn" ]; then
      for p in /api/agent-shell/ws /; do
        r=$(ws "$fqdn" 8446 $p)
        check "via Serve https:8446: WebSocket to $p refused (got: $r)" sh -c "echo '$r' | grep -qE ' 40[0-9] ' && ! echo '$r' | grep -q ' 101 '"
      done
    else
      warn "this machine's tailnet name is unknown: the https:8446 (Serve) WebSocket checks were skipped"
    fi
    unset ck
  else
    warn "no gate socket ($SOCK): gate WebSocket checks skipped"
  fi
fi

# ---------------------------------------------------------------- view-only gate (S2)
if section gate && { [ "$ONLY" = gate ] || [ -f /etc/systemd/system/starlab-world-gate.service ]; }; then
  head1 "view-only gate (https:8446)"
  SOCK=/run/starlab-world-gate/gate.sock
  check "starlab-world-gate.service active" systemctl is-active -q starlab-world-gate.service
  check "socket is starlab's, mode 600" test "$(stat -c '%U %a' $SOCK 2>/dev/null)" = "starlab 600"
  me=$(grep -oE '"[^"]+@[^"]+"' /etc/starlab/world-gate.toml | head -1 | tr -d '"')
  # a 60-second Starlab session, signed with Starlab's own key (root reads it); never written anywhere
  ck=$(/opt/starlab/venv/bin/python -c 'import time; from aobs.config import load_config; from aobs.web.auth import sign
c = load_config("/etc/starlab/starlab.toml"); e = int(time.time()) + 60; print(f"aobs_rf={e}.{sign(c, \"session\", e)}")')
  g() {  # g METHOD PATH [login] [cookie] -> "code" ; headers in $REPORT/gate-headers.txt
    curl -s -m 20 --path-as-is --unix-socket $SOCK -o /dev/null -D "$REPORT/gate-headers.txt" -w '%{http_code}' -X "$1" \
      ${3:+-H "Tailscale-User-Login: $3"} ${4:+-H "Cookie: $4"} -H 'Accept: text/html' "http://world$2"; }
  check "no tailnet login -> 403" test "$(g GET / '' "$ck")" = 403
  check "a login not on the list -> 403" test "$(g GET / nobody@example.invalid "$ck")" = 403
  check "$me without a Starlab session -> 401" test "$(g GET / "$me")" = 401
  check "$me signed in: the map loads (200)" test "$(g GET / "$me" "$ck")" = 200
  check "map page keeps X-Frame-Options DENY" grep -qi '^x-frame-options: *DENY' "$REPORT/gate-headers.txt"
  check "no Set-Cookie reaches the browser" sh -c "! grep -qi '^set-cookie:' '$REPORT/gate-headers.txt'"
  check "public health through the map's proxy (200)" test "$(g GET /api/health "$me" "$ck")" = 200
  for m in POST PUT PATCH DELETE; do
    check "$m /api/layers refused (405)" test "$(g $m /api/layers "$me" "$ck")" = 405
  done
  check "POST /api/admin/session refused (405)" test "$(g POST /api/admin/session "$me" "$ck")" = 405
  for p in /api/settings/api-keys /api/mesh/status /api/wormhole/status /api/ai/tools /api/osint/dns /api/agent-shell/ws \
           /api/infonet /api/mesh/infonet/status /api/mesh/rns/status /api/settings/node /api/wormhole/connect \
           /api/voice/session /api/tools/shodan/search /api/region-dossier /api/geocode /api/route-report /api/cctv \
           /api/admin/session '/api//mesh/status' '/api/%6Desh/status' '/api/x/../mesh/status'; do
    c=$(g GET "$p" "$me" "$ck")
    check "GET $p refused (got $c)" sh -c "[ '$c' = 404 ] || [ '$c' = 400 ]"
  done
  unset ck
  if command -v tailscale >/dev/null && tailscale serve status 2>/dev/null | grep -q ':8446'; then
    check "Serve publishes https:8446 to the gate socket" sh -c "tailscale serve status 2>/dev/null | grep -A2 ':8446' | grep -q 'unix:$SOCK'"
  else
    warn "Serve doesn't publish https:8446 yet: sudo tailscale serve --bg --https=8446 unix:$SOCK"
  fi
fi

printf '\n%s passed, %s failed, %s warnings. Report: %s\n' "$PASS" "$FAILN" "$WARNN" "$REPORT" | tee -a "$REPORT/summary.txt"
[ "$FAILN" = 0 ]
