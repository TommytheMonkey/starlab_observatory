# Starlab access lockdown

Gives Starlab (port 8751) the Bluetooth watch's treatment: only the tailnet logins you list get an answer, checked
the way the gate checks them, and 8751 stops answering on the LAN and the docker bridge.

This is a generic example. Addresses below are placeholders (`192.0.2.x` LAN, `100.100.100.x` tailnet,
`example-tailnet.ts.net`); keep your station's real firewall rules, SSH hops and tailnet policy in private notes
outside the repo, and its addresses in `/etc/starlab/access.env` (`deploy/access/access.example.env`).

## Before

| Way in | Who can reach it | Identity check |
|---|---|---|
| `0.0.0.0:8751` on the LAN (e.g. `192.0.2.66`) | whatever the host firewall allows | session cookie or broker token |
| `0.0.0.0:8751` on `docker0` (`172.17.0.1`) | any local container | cookie or token |
| `0.0.0.0:8751` on `tailscale0` (e.g. `100.100.100.3`) | every tailnet device the tailnet policy allows | cookie or token. A `Tailscale-User-Login` header sent here is forgeable (Starlab ignores it) |
| Serve `https://observatory.example-tailnet.ts.net` → `127.0.0.1:8751` | same | cookie or token. Serve's login header is ignored |
| `<tailnet address>:8752` (pirate watch control, if `control_host` is the tailnet address) | every allowed tailnet device | broker token |

Find out who uses 8751 directly before you start (the brain's `BROKER_URL`, its heartbeat, alerts); local processes
(CLI, deploy scripts, the watches) use 127.0.0.1 and are not affected.

## After

- `[broker] host = "127.0.0.1"`: 8751 serves only this computer's own processes, with the cookie or token as before.
  A login header there counts for nothing.
- `[broker] serve_socket = "/run/starlab/serve.sock"` (0600, starlab; `/run/starlab` 0700): Serve's only way in,
  `tailscale serve --bg --https=443 unix:/run/starlab/serve.sock`. Every request on it needs Serve's
  `Tailscale-User-Login` in `[web] allowed_logins` (e.g. `operator@example.com`), and then the usual sign-in. Other
  logins and tagged devices get 403 with the reason, logged as `aobs.broker refused ...`. No path is exempt:
  field-station enrollment (`/node/install.sh`, `/node/enroll`, `/node/enrolled`) needs the tailnet login too and
  skips only the Starlab sign-in (its one-time code is the credential).
- Links Starlab builds behind Serve (sign-in, downloads, station install command) use Serve's `X-Forwarded-Host` and
  https.
- Upgrades keep it: `install.sh --upgrade` keeps whatever `host` the config has.

## What it breaks, and the fix

| What | Effect | Fix |
|---|---|---|
| Brain API, heartbeat, alerts on another computer | `http://<tailnet address>:8751` stops answering | first: `BROKER_URL=https://observatory.example-tailnet.ts.net`. The brain's computer must belong to an allowed login (not tagged), so Serve sends a login |
| `starlab web-link` | prints only the HTTPS link and "this computer only" | none needed |
| Old LAN/tailnet-IP bookmarks | no answer | use the `https://….ts.net` address (its session cookie stays valid) |
| LAN access when Tailscale is down | no Starlab API | `ssh -L 8751:127.0.0.1:8751 <observatory>` gives a local way in |
| Docker containers | no 8751 | a container that needs Starlab would need host networking |
| Field stations | enrollment works through Serve from a device of an allowed login; a tagged station gets 403 | enroll stations logged in as an allowed user |
| Other tailnet users | 403 at Starlab even with a sign-in link or cookie | intended |
| BlueWatch gate (:8445) | unchanged (already this design) | none |

## Steps (in a quiet window)

1. **Brain to HTTPS:** on the brain's computer set `BROKER_URL=https://observatory.example-tailnet.ts.net` and rerun
   its setup. Check its heartbeat reports the broker ok on the https address.
2. **Starlab lockdown** (restarts Starlab; refuses while something records within 15 min):
   `sudo deploy/access/lockdown-starlab.sh --dry-run`, then without `--dry-run`. The logins come from `--login EMAIL`
   (repeatable), else the `[web] allowed_logins` already in `/etc/starlab/starlab.toml`, else the BlueWatch gate's
   `/etc/starlab/bluewatch-gate.toml`; with none it stops. It rolls back by itself if its checks fail; otherwise
   `--rollback`. Until step 3 the HTTPS address still works through `127.0.0.1:8751`, without the login check.
3. **Serve to the socket:** `sudo tailscale serve --bg --https=443 unix:/run/starlab/serve.sock`, then
   `sudo deploy/access/lockdown-starlab.sh --check` ("LOCKED DOWN"). Roll back:
   `sudo tailscale serve --bg --https=443 http://127.0.0.1:8751`.
4. **Pirate watch control off the tailnet:** `control_host = "127.0.0.1"` in `~/.config/starlab/piratewatch.toml`,
   then `sudo deploy/restart-piratewatch.sh`. Check `ss -ltn sport = :8752` shows only 127.0.0.1.
5. **SSH: keys only** (nothing restarts):
   - `ssh-copy-id` from each device you use, then one login from each without a password;
   - set up an emergency hop (another computer whose key reaches this one over the LAN, with a `Host observatory-lan`
     entry) and put it, the brain's address and the addresses to check in `/etc/starlab/access.env`;
   - `sudo deploy/access/ssh-keys-only.sh --dry-run`, then without; open a **new** session from each device, then
     `--confirm`. The rollback timer is armed before sshd reloads and passwords come back by themselves after 10 min
     without `--confirm`; open sessions survive the reload; the console login and `sudo` keep using your password.

## Tailnet policy (optional)

Starlab, the gate and the brain refuse other logins themselves. A tailnet policy can also close SSH and the other
services to other users. A policy can only allow, so any rule that lets members reach `*` has to become explicit
destinations. Example, to adapt:

```jsonc
{
  "hosts": {
    "observatory": "100.100.100.3",
    "brain": "100.100.100.2",
  },
  "grants": [
    {"src": ["operator@example.com"], "dst": ["*"], "ip": ["*"]},
    {"src": ["autogroup:member"], "dst": ["autogroup:self"], "ip": ["*"]},
    {"src": ["autogroup:member"], "dst": ["autogroup:internet"], "ip": ["*"]},
  ],
  "tests": [
    {"src": "operator@example.com", "accept": ["observatory:443", "observatory:8445", "observatory:22", "brain:443"]},
    {"src": "someone-else@example.com", "deny": ["observatory:443", "observatory:8445", "observatory:8751", "observatory:22", "brain:443"]},
  ],
}
```

- **Don't tag the observatory or the brain's computer.** A tagged device has no login, so Serve would send no
  `Tailscale-User-Login` for the brain's requests and Starlab would refuse them.
- When the allowed login changes, change `[web] allowed_logins` (`lockdown-starlab.sh --login NEW`), the gates'
  `/etc/starlab/*-gate.toml`, the brain's `web.allowed_logins` and the policy together.
