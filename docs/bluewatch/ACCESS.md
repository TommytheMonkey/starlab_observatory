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
  logins and tagged devices get 403 with the reason, logged as `aobs.broker refused ...`. No path is exempt:
  field-station enrollment (`/node/install.sh`, `/node/enroll`, `/node/enrolled`) needs the tailnet login too and
  skips only the Starlab sign-in (its one-time code is the credential).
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
| Field stations | enrollment works through Serve from a station that is one of Tommy's devices; a tagged station gets 403. After that Starlab polls the station (outbound), unchanged | enroll stations logged in as Tommy, not tagged |
| Other tailnet users (konur@, staff@, …) | 403 at Starlab even with a sign-in link or cookie | intended |
| BlueWatch gate (:8445) | unchanged (already this design) | none |
| Pirate watch control on `100.64.49.37:8752` | still open to the tailnet until step 6 | step 6 |

## Steps 2-5 in one quiet window (Tommy)

Step 1 (Starlab `feature/bluewatch` + setup-bluewatch) comes first and separately. Brain version below = the
directory `push-to-monkeybrain.sh` prints (`~/starlab-brain-src/<version>`). Each step: do, check, and the way back.

**2. Brain to HTTPS** (no Starlab restart; the brain keeps working on the old address until 2c)

| | Do | Check | Roll back |
|---|---|---|---|
| 2a | observatory: `~/starlab-brain/deploy/brain/push-to-monkeybrain.sh` | prints the version directory | nothing (a copy) |
| 2b | monkeybrain: `sed -i.bak-lockdown 's#^BROKER_URL=.*#BROKER_URL=https://observatory.tail3eac32.ts.net#' ~/.config/observatory/broker.env` | `grep BROKER_URL ~/.config/observatory/broker.env` | `mv ~/.config/observatory/broker.env.bak-lockdown ~/.config/observatory/broker.env` |
| 2c | monkeybrain: `sudo ~/starlab-brain-src/<version>/deploy/brain/setup-monkeybrain.sh`, then `sudo ~/starlab-brain-src/<version>/deploy/brain/setup-brain.sh` | `journalctl -u starlab-heartbeat -n 5`: broker ok on the https address; chat opens | 2b's `mv`, then the same two commands again (the new code works with the old URL; don't rerun the old release's `setup-brain.sh`: it writes `listen` twice, which a1be516 fixed) |

**3. Starlab lockdown** (restarts Starlab; refuses while something records within 15 min)

| | Do | Check | Roll back |
|---|---|---|---|
| 3a | `sudo ~/starlab-bluewatch/deploy/access/lockdown-starlab.sh --dry-run` | the config diff: host, serve_socket, allowed_logins | nothing changed |
| 3b | `sudo ~/starlab-bluewatch/deploy/access/lockdown-starlab.sh` | ends with "locked down on its side"; it stops first if anything else still uses 8751 directly (the brain after 2c shouldn't) | rolls back by itself if its checks fail; otherwise `sudo ~/starlab-bluewatch/deploy/access/lockdown-starlab.sh --rollback` |

Between 3b and 4 the HTTPS address still works, through `127.0.0.1:8751`, without the login check.

**4. Serve to the socket**

| | Do | Check | Roll back |
|---|---|---|---|
| 4a | `sudo tailscale serve --bg --https=443 unix:/run/starlab/serve.sock` | | `sudo tailscale serve --bg --https=443 http://127.0.0.1:8751` (works: Starlab still listens there) |
| 4b | `sudo ~/starlab-bluewatch/deploy/access/lockdown-starlab.sh --check` | "LOCKED DOWN"; reload Starlab in the browser (same session); the heartbeat stays ok | 4a's roll back, then 3b's |

**5. Pirate watch control off the tailnet**

| | Do | Check | Roll back |
|---|---|---|---|
| 5 | in `~/.config/starlab/piratewatch.toml` `control_host = "127.0.0.1"`, then `sudo ~/starlab-dev/deploy/restart-piratewatch.sh` (waits for a gap between recordings) | `ss -ltn sport = :8752` shows only 127.0.0.1; Watches › Pirate watch loads; the brain's pirate_watch status works | `control_host = "100.64.49.37"` and the same restart |

**6. SSH: keys only** (no quiet window needed; nothing restarts)

Today `~tommy/.ssh/authorized_keys` on observatory is empty: every tommy login in the last 30 days was a password,
from tommys-mac-studio (100.116.17.105), macbook2026 (100.101.39.18) and pop-os-1 (100.114.198.87). The brain's
account is key-only already.

| | Do | Check | Roll back |
|---|---|---|---|
| 6a | on **each** device you use: `ssh-copy-id tommy@observatory` (passwords still work), then `ssh tommy@observatory true` once (no password asked) | the script's device check passes | delete that line from `~tommy/.ssh/authorized_keys` |
| 6b | done 2026-12-04: tommy@monkeybrain key `~/.ssh/id_ed25519_observatory` and `Host observatory-lan` on monkeybrain; on observatory its line in `authorized_keys`, limited to `from="192.168.4.49,100.100.105.88"` | tested: `ssh observatory-lan` from monkeybrain, publickey, BatchMode | delete the line marked `(2026-12-04)` |
| 6c | `sudo ~/starlab-bluewatch/deploy/access/ssh-keys-only.sh --dry-run`, then without | refuses unless: a key exists, the hop works with keys, every password device has used a key since, the brain is key-only. After the reload it checks sshd offers `publickey` only and the hop still works, or it rolls back at once | automatic after 10 min unless 6d; any time `sudo …/ssh-keys-only.sh --rollback` |
| 6d | from each device, a **new** session; then `sudo …/ssh-keys-only.sh --confirm` (keep your current session open until then) | `sudo …/ssh-keys-only.sh --status` | `sudo …/ssh-keys-only.sh --rollback` |

Can't lock you out: the rollback timer is armed before sshd reloads; open sessions survive a reload; the monkeybrain
hop is tested with keys before and after; observatory's own console login and `sudo` still use your password.

**Emergency access** (Tailscale down):
- From monkeybrain (once you're on it): `ssh -L 8751:127.0.0.1:8751 observatory-lan` (key, no password).
- From a laptop on the home Wi-Fi, two hops: `ssh -L 8751:127.0.0.1:8751 tommy@192.168.4.49`, and in that shell
  `ssh -L 8751:127.0.0.1:8751 observatory-lan`; the laptop's `127.0.0.1:8751` then reaches Starlab. Or one
  command, `ssh -J tommy@192.168.4.49 -L 8751:127.0.0.1:8751 tommy@192.168.4.66`, but with `-J` it is the
  *laptop's* key that observatory checks (6a), and the connection arrives from 192.168.4.49, which the firewall
  allows. Both need the laptop to reach monkeybrain's SSH over the LAN.
- Then on observatory `starlab web-link` and open its "this computer only" link, `http://127.0.0.1:8751/rf/login/…`.
  Tested 2026-12-04 over the LAN (monkeybrain <-> observatory, no Tailscale): link -> 303 -> API and pages 200 with
  the cookie; and in `tests/test_serve_socket.py` with the lockdown configured.

## Tailnet policy: observatory and monkeybrain for Tommy's login only

**Skipped (Tommy, 2026-12-04): shared tailnet.** Starlab, the gate and the brain refuse other logins themselves.
What stays reachable for other tailnet users without the policy: observatory's SSH (22; it takes passwords) and
monkeybrain's LiteLLM and ntfy routes. The pirate watch's 8752 closes in step 5. For the personal tailnet, see
`~/starlab-brain/docs/brain/TAILNET-MOVE.md`. The snippet stays here for later.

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
