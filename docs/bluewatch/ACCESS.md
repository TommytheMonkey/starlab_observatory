# Starlab access lockdown (2026-12-04)

Tommy asked for Starlab (port 8751) to get the Bluetooth watch's treatment: only the tailnet login
`tommy@takeoffmonkey.com` gets an answer, checked the way the gate checks it, and 8751 stops answering on the LAN
and the docker bridge.

## Today (checked 2026-12-04)

| Way in | Who can reach it | Identity check |
|---|---|---|
| `0.0.0.0:8751` on the LAN (`192.168.4.66`) | only monkeybrain's LAN address (ufw, since 2026-11-30) | session cookie or broker token |
| `0.0.0.0:8751` on `docker0` (`172.17.0.1`) | any local container (none run now; ufw allows docker0) | cookie or token |
| `0.0.0.0:8751` on `tailscale0` (`100.64.49.37`) | every tailnet device the tailnet policy allows | cookie or token. A `Tailscale-User-Login` header sent here is forgeable (Starlab ignores it) |
| Serve `https://observatory.tail3eac32.ts.net` → `127.0.0.1:8751` | same | cookie or token. Serve's login header is ignored |
| `100.64.49.37:8752` (pirate watch control) | every allowed tailnet device | broker token |

Who uses 8751 directly: the brain on monkeybrain (`BROKER_URL=http://100.64.49.37:8751`: brain API, heartbeat,
starlab-alerts), and local processes on observatory (CLI, deploy scripts, the watches) on 127.0.0.1. HTTPS through
Serve already works from monkeybrain with the broker token (200, 0.2 s, checked 2026-12-04).

## After

- `[broker] host = "127.0.0.1"`: 8751 serves only this computer's own processes, with the cookie or token as before.
  A login header there counts for nothing.
- `[broker] serve_socket = "/run/starlab/serve.sock"` (0600, starlab; `/run/starlab` 0700): Serve's only way in,
  `tailscale serve --bg --https=443 unix:/run/starlab/serve.sock`. Every request on it needs Serve's
  `Tailscale-User-Login` in `[web] allowed_logins` (`tommy@takeoffmonkey.com`), and then the usual sign-in. Other
  logins and tagged devices get 403 with the reason, logged as `aobs.broker refused ...`. Exception:
  `/node/install.sh`, `/node/enroll`, `/node/enrolled`, field-station enrollment, whose one-time code is the
  credential (a station may be a tagged device).
- Links Starlab builds behind Serve (sign-in, downloads, station install command) use Serve's `X-Forwarded-Host` and
  https.
- Upgrades keep it: `install.sh --upgrade` keeps whatever `host` the config has.

## What it breaks, and the fix

| What | Effect | Fix (in the steps) |
|---|---|---|
| Brain API, heartbeat, starlab-alerts (monkeybrain) | `http://100.64.49.37:8751` stops answering: the heartbeat alerts within 3 min | step 1: `BROKER_URL=https://observatory.tail3eac32.ts.net`. monkeybrain is a tommy@ device, so Serve sends Tommy's login |
| Brain's `pirate_watch` tool | derived `https://…:8752` from an HTTPS broker URL | brain `6448327`: goes through Starlab's own `/v1/piratewatch` proxy (same three calls, same token) |
| `starlab web-link` | prints only the HTTPS link and "this computer only" (no LAN or tailnet-IP links) | none needed. `access.serve_proxies_to` now recognises the socket |
| Old LAN/tailnet-IP bookmarks and sessions (`http://observatory:8751`, `http://192.168.4.66:8751`) | no answer | use `https://observatory.tail3eac32.ts.net` (its session cookie stays valid) |
| Monkeybrain over the LAN when Tailscale is down | no Starlab API (SSH over the LAN still works) | none; `ssh -L 8751:127.0.0.1:8751 observatory` gives a local way in. The ufw rule for monkeybrain → 8751 becomes dead (harmless; drop it some day) |
| Docker containers | no 8751 (none run today) | a container that needs Starlab would need host networking |
| Field stations | enrollment works through Serve, tagged or not; after that Starlab polls the station (outbound), unchanged | none |
| Other tailnet users (konur@, staff@, …) | 403 at Starlab even with a sign-in link or cookie | intended |
| BlueWatch gate (:8445) | unchanged (already this design) | none |
| Pirate watch control on `100.64.49.37:8752` | still open to the tailnet until step 6 | step 6 |

## Steps (Tommy; quiet window for the Starlab restart)

0. Deploy Starlab `feature/bluewatch` (it has `serve_socket`): `sudo ~/starlab-bluewatch/deploy/upgrade-from-head.sh --ref feature/bluewatch`.
1. **Brain to HTTPS** (before step 2). Installs brain `6448327`, which also carries the pushed-but-not-installed
   `a1be516` and `03ed853` (live is `68765d5`):
   - observatory: `~/starlab-brain/deploy/brain/push-to-monkeybrain.sh` (copies it as `~/starlab-brain-src/<version>/`).
   - monkeybrain: `sed -i.bak-lockdown 's#^BROKER_URL=.*#BROKER_URL=https://observatory.tail3eac32.ts.net#' ~/.config/observatory/broker.env`
   - monkeybrain: `sudo ~/starlab-brain-src/<version>/deploy/brain/setup-monkeybrain.sh` (copies the URL into the
     brain's `broker.env`; the new code restarts link, heartbeat and alerts), then
     `sudo ~/starlab-brain-src/<version>/deploy/brain/setup-brain.sh` (restarts brain-api). Watch
     `journalctl -fu starlab-heartbeat` for a round or two.
2. `sudo ~/starlab-bluewatch/deploy/access/lockdown-starlab.sh --dry-run`, then without `--dry-run`. Before restarting
   it watches 8751 for 70 s and stops if any other computer still uses it directly. After the restart it checks
   8751 is loopback-only, the socket is 0600, and that a request without the right login is refused while Tommy's
   gets through. It rolls back by itself if any of that fails.
3. `sudo tailscale serve --bg --https=443 unix:/run/starlab/serve.sock`
4. `sudo ~/starlab-bluewatch/deploy/access/lockdown-starlab.sh --check` (Serve target, and a request through Serve from
   observatory, a tommy@ device: 401 = through to sign-in).
5. Sign in again only if needed: the HTTPS session cookie is unchanged.
6. Pirate watch: in `~/.config/starlab/piratewatch.toml` set `control_host = "127.0.0.1"`, then
   `~/starlab-bluewatch/deploy/restart-piratewatch.sh` in a quiet window. Starlab's proxy already uses 127.0.0.1.
7. Tailnet policy below (admin console).

Rollback: `sudo tailscale serve --bg --https=443 http://127.0.0.1:8751`, then
`sudo ~/starlab-bluewatch/deploy/access/lockdown-starlab.sh --rollback` (restores the config backed up in
`/var/lib/starlab-lockdown/`, removes the drop-in, restarts Starlab). The brain keeps working on HTTPS either way.

## Tailnet policy: observatory and monkeybrain for Tommy's login only

Starlab and the gate already refuse other logins. The policy also closes SSH, the pirate watch until step 6, and
monkeybrain. A policy can only allow, not "everything except", so any rule that lets members reach `*` has to become
explicit destinations. I can't read the current policy; adapt this to it:

```jsonc
{
  "hosts": {
    "observatory": "100.64.49.37",
    "monkeybrain": "100.100.105.88",
  },
  "grants": [
    // Tommy's devices: everything, including observatory <-> monkeybrain and the field stations.
    {"src": ["tommy@takeoffmonkey.com"], "dst": ["*"], "ip": ["*"]},
    // Everyone else: their own devices and exit nodes / the internet...
    {"src": ["autogroup:member"], "dst": ["autogroup:self"], "ip": ["*"]},
    {"src": ["autogroup:member"], "dst": ["autogroup:internet"], "ip": ["*"]},
    // ...plus one grant per device or tag they really use today. Never "*", and never observatory or monkeybrain.
  ],
  "tests": [
    {"src": "tommy@takeoffmonkey.com", "accept": ["observatory:443", "observatory:8445", "observatory:22", "monkeybrain:443"]},
    // replace with a real login of each other user (konur@..., staff@..., ...); a failing test stops the save
    {"src": "konur@REPLACE-WITH-DOMAIN", "deny": ["observatory:443", "observatory:8445", "observatory:8751", "observatory:8752", "observatory:22", "monkeybrain:443", "monkeybrain:22"]},
  ],
}
```

- **Don't tag observatory or monkeybrain.** A tagged device has no login, so Serve would send no
  `Tailscale-User-Login` for monkeybrain's requests and Starlab would refuse the brain.
- **monkeybrain's LiteLLM** (`https://monkeybrain…/`, port 443 → 127.0.0.1:4000) is reachable by every tailnet user
  today. The policy cuts that off, so check first whether anyone else uses it.
- If the policy has an `"ssh"` section, keep observatory and monkeybrain out of other users' rules there too.
- The tailnet is moving to Tommy's personal Gmail login (TAILNET-MOVE.md). When it does, change `[web] allowed_logins`
  (rerun `lockdown-starlab.sh --login NEW`), the gate's `/etc/starlab/bluewatch-gate.toml`, the brain's
  `web.allowed_logins`, and this policy, together.
