# BlueWatch B0 — audit (read-only)

Done 2026-12-02 on observatory. Nothing was installed, started or changed. The source was read from a clone in a scratch directory; none of it was run.

## Summary

The hardware is fine and the sidecar plan holds, but BlueWatch is not the small BLE scanner the spec describes. At the audited commit it is **~43k lines of Python** with **Wi-Fi monitor mode, rtl_433 on RTL-SDRs, mDNS LAN discovery, ESP32 radios, remote "ears", Meshtastic/MeshCore (including mesh TX), WiGLE and three online vendor sources**. Five things change the plan:

1. **It grabs an RTL-SDR by default.** `rtl433_enabled` defaults to on, and `sdr.plan()` gives the *first RTL-SDR it finds* the rtl_433 role. `rtl_433` is installed on observatory. Unchecked, it would take one of Starlab's receivers. → Use `PrivateDevices=yes` so the unit can't see `/dev/bus/usb` at all, and patch the default to off.
2. **It transmits.** BLE scanning uses bleak's default *active* mode (SCAN_REQ to every advertiser, from the adapter's public address 38:18:68:91:EE:06). Classic discovery runs `hcitool inq` (an inquiry broadcast) every ≥600 s with no off switch. "Scan Unit" and Fast Pair checks open **GATT connections** to other people's devices. None of that is receive-only. → Decision 1.
3. **It phones home with no switch.** On every vendor miss: `api.macvendors.com/<OUI>`, plus downloads from `maclookup.app` and IEEE (mac-vendor-lookup). WiGLE runs if credentials are set. ntfy defaults to `https://ntfy.sh`. → Patch them out **and** use `IPAddressDeny=any` / `IPAddressAllow=localhost`, so nothing reaches the network even if a patch misses a path.
4. **It binds 0.0.0.0 with auth off by default.** `WebServer(host="0.0.0.0")` is hardcoded, and Prometheus also uses 0.0.0.0. The firewall allows *everything* on tailscale0, so it would be reachable across the tailnet. With auth off, anyone who reaches it can change settings, add WiGLE keys or start GATT scans.
5. **The UI won't work under a sub-path.** About 250 absolute URLs (`fetch('/api/…')`, `href="/…"`, `EventSource('/api/live-events')`), and the auth redirects to `/login`. → Give it its own Serve port behind an identity gate (B2 below).

## 1. Hardware and BlueZ on observatory

| Item | Finding |
|---|---|
| Adapter | **hci0, Intel AX211 Bluetooth** (USB 8087:0033, port 3-14, btusb, fw `ibt-1040-0041`, build 202-5.26), BT 5.3, addr 38:18:68:91:EE:06 (public) |
| Roles | `central` + `peripheral`; extended advertising (1M/2M/Coded) supported |
| State | powered, not discoverable, not pairable; rfkill soft/hard unblocked |
| `bluetooth.service` | active, enabled, BlueZ **5.85**, stock `ExecStart` (no `-E`), no `main.conf` overrides |
| Other BlueZ users | pipewire/wireplumber run for gdm-greeter, **starlab** and tommy (bluez5 monitor, normal desktop audio). One paired device, **"C7"** (5F:EE:70:43:4E:70). Nothing else calls discovery. BlueZ merges discovery sessions from several clients, so a D-Bus scanner coexists with them. |
| D-Bus policy | `context="default"` may `send_destination="org.bluez"`, so a non-root user can scan through bluetoothd **with no capabilities** |
| `btmgmt info` | hangs as tommy (mgmt socket needs CAP_NET_ADMIN); `bluetoothctl show` gave the above |

The AX211 is good enough; no dongle needed for now. A USB BT 5.x dongle on the Plugable hub stays the fallback if scanning on it interferes with the onboard Wi-Fi (shared antenna/coex) or proves flaky.

## 2. Ports

| Port | Today | Plan |
|---|---|---|
| 8080 | **taken: lighttpd ADS-B map** (LAN-allowed in the firewall) | BlueWatch's default. Not usable. |
| 9199 | free | BlueWatch metrics, `127.0.0.1` only |
| 8755 | free | **BlueWatch web, `127.0.0.1:8755`** (next in Starlab's 875x series: 8751 broker/UI, 8752 pirate, 8753 SSTV, 8754 Stratolink; 8765 is the node agent) |
| 8756 | free | Starlab identity gate in front of BlueWatch (B2) |

Starlab has no central port registry; `devtools.PRODUCTION_PORTS = {8751}` is the only list. B1 adds 8755/8756/9199 to it and to ENVIRONMENT.md.

## 3. BlueWatch source at the pinned commit

**Pin: `dfb225d1f1fbdea60ddfb5bada862e2a95c84c64` = tag v2.1.0** (tagged 2026-12-02). Upstream moves fast: 390 of its 483 commits are from one "Studio" author in the last three weeks, and 6 landed today. So the pin matters and every upgrade gets a diff re-read. Licence MIT, plus an Apache-2.0 part (btrpa-scan RPA code) and optional GPL meshtastic (not installed).

### Config surface (env)
`BLUEWATCH_DATA_DIR`, `_DB_PATH`, `_ADAPTER`, `_CLASSIC_ADAPTER`, `_CLASSIC_INTERVAL` (default 600), `_PORT` (8080), `_METRICS_PORT` (0 = off), `_HEARTBEAT_URL/_INTERVAL`, `_NTFY_SERVER` (default `https://ntfy.sh`), `_PRUNE_DAYS`, `_PRUNE_MIN_SIGHTINGS`, `_DEVICE_RETENTION_DAYS`, `_WIFI_IFACE/_PCAP` (off), `_MDNS` (default **on**), `_TIMEZONE`. Several settings in the web UI's Config page **override env at runtime** (web port, ntfy server, rtl433, ESP32 host, WiGLE keys, auto-export, HTTPS). So env alone doesn't lock anything; the systemd sandbox does.

Also: `SOCKET_PATH=/tmp/bluewatch.sock` (a TUI socket, fine under `PrivateTmp`). It writes `DATA_DIR` at import time.

### Web server and auth
- `webapp/server.py` `WebServer(host="0.0.0.0")`; `daemon.py` never passes a host. **Needs a patch** (`BLUEWATCH_HOST`, default 127.0.0.1 in our fork). There's also an optional HTTPS site (`tls.py`, self-signed) on another port; leave it off.
- Auth (Config › Security): **off by default** (`auth_enabled=False`). When off, `_check_auth` returns True for everything, and `/api/auth/setup` is public, so the first visitor sets the password. Passwords are a single salted SHA-256 (no KDF), sessions live in memory for 24 h, the cookie is `SameSite=Lax`, and there's no CSRF token. `request.json()` doesn't check Content-Type, so a cross-site `text/plain` POST would be parsed.
- Always-public prefixes: `/api/site/v1/*` (site-token summary for multi-site) and `/api/ears/v1/*` (ear bearer tokens). Neither should be reachable; the gate blocks both.

### Every outbound network path

| Path | Trigger | What leaves | Switch upstream |
|---|---|---|---|
| `scanner._get_vendor_online` → `https://api.macvendors.com/<OUI>` | every MAC whose vendor isn't in the local tables | OUI + timing | **none** |
| `scanner._update_maclookup_db` → `https://maclookup.app/downloads/csv-database/get-db` | startup, then whenever the cache is stale | IP/fetch only | **none** |
| `mac_vendor_lookup.update_vendors()` → IEEE OUI list | startup if the cache is stale | IP/fetch only | **none** |
| `wigle.py` → `api.wigle.net/api/v2/bluetooth/search` | WiGLE credentials saved in the UI | **full MACs** | only by leaving creds empty |
| `notifications.py` → ntfy `POST` | alert rules | device names, types, arrivals | server URL setting (default ntfy.sh) |
| `daemon._heartbeat_loop` → `POST` heartbeat URL | URL set | hostname, uptime, device count | off unless set |
| `sites.py` | other sites configured | summaries | off unless configured |
| `esp32_scanner.py` → `ws://192.168.5.1` | ESP32 enabled | none (inbound data) | off by default |
| `mdns.py` (zeroconf) | **on by default** | multicast queries on the LAN | `BLUEWATCH_MDNS=0` |
| `meshlog/meshtx` | a mesh node configured | mesh **TX** via the node | off unless configured |

### RF behaviour
- BLE: `BleakScanner(detection_callback, adapter)`, a continuous **active** scan through bluetoothd over D-Bus. That needs no capabilities.
- Classic: `hcitool inq --length 8`, needs a raw HCI socket (CAP_NET_RAW/ADMIN), no off switch, minimum interval 600 s.
- `active_scan.py`, `fastpair.py`: `BleakClient(mac)` GATT connects, user-triggered ("Scan Unit", batch scan, Fast Pair verify).
- `sdr.py`/`rtl433.py`: rtl_433 on the first RTL-SDR, **enabled by default**. (Receive-only, but it's Starlab's hardware.)
- `wifi_sniffer.py`: monitor mode, off unless `--wifi-iface`.

### SQLite (what Starlab will read)
WAL mode. 27 tables; Starlab needs only a few:
- `devices` — `mac` PK, `vendor`, `friendly_name`, `device_type`, `ignored`, `first_seen`, `last_seen`, `total_sightings`, plus migrated columns: `watched`, `group_id`, `notes`, `randomized`, `service_data`, `appearance`, `auto_confidence`/`manual_confidence`, `identity_link_method`, several `*_state`/`*_at` decode fields.
- `sightings` — `id`, `mac`, `timestamp`, `rssi` (one row per device per 10 s snapshot).
- `identities`, `irk_keys` — rotating-MAC linking (`devices.identity_id` / `identity_link_method`).
- `hourly_seen` — feeds the presence strip.

Reading it `file:…?mode=ro` from another user needs read access to the `-wal` and `-shm` files as well: group `bluewatch` + `UMask=0027` on the unit, and `starlab` in group `bluewatch`. Without write access to `-shm`, `mode=ro` can still fail when no writer has the DB open, so B2 tests the scanner-stopped case and falls back to `immutable=1` only for that.

### Retention semantics (differs from the spec's assumption)
`PRUNE_DAYS` + `PRUNE_MIN_SIGHTINGS` delete **devices** not seen for N days *and* with fewer than M sightings (together with their sightings). Watched devices and devices in a group are never touched, which is good. But **sightings of devices that stay are never aged out**, so an always-present phone adds about 8,640 rows a day for good. B1 sets 30/3 as specified *and* adds an age limit on sightings (in the fork, e.g. `BLUEWATCH_SIGHTINGS_KEEP_DAYS=30`, never for watched devices), with a test.

## 4. Plan and decisions

### Decided here (the spec asked me to pick)

**Alerts: Starlab sends them, BlueWatch's own are off.** Reasons:
- BlueWatch then needs **no network at all**, so `IPAddressDeny=any` + `IPAddressAllow=localhost` can enforce "no MAC leaves the house" in the kernel instead of relying on patches to a fast-moving codebase. That also blocks mDNS, WiGLE, the vendor APIs and the heartbeat.
- There's one alert path: Starlab feed → brain alerts → self-hosted ntfy plus the chat banner. Dedupe, wording and the down-once/recovered-once rule come for free, and the brain chat banner (B3) needs nothing extra.
- monkeybrain's ntfy requires auth; BlueWatch has no ntfy token support, so it would need another patch.
- Watched arrive/leave is just `devices.watched=1` + `last_seen` crossing a threshold, which Starlab can compute from the read-only DB.

The same applies to **scanner health**: Starlab checks the newest `sightings.timestamp` (plus `last scan` from metrics) instead of `BLUEWATCH_HEARTBEAT_URL`. BlueWatch's heartbeat loop keeps posting while the scan loop is wedged, so it would be a weak signal. Down 10 min → one alert, then one on recovery.

**Full UI: its own Serve port behind an identity gate, not a sub-path.** Patching ~250 URLs in a fork that changes daily isn't maintainable, and an HTML-rewriting proxy is fragile, especially for SSE. Plan:
- BlueWatch `127.0.0.1:8755`.
- A small Starlab gate `127.0.0.1:8756` that accepts only `Tailscale-User-Login` ∈ `web.allowed_logins`. *(Corrected in B2: Starlab has no `allowed_logins`; the gate checks Starlab's own session cookie instead. See README, B2.)* The header can't be spoofed there, because only Serve reaches a loopback port. It refuses non-GET requests without a same-origin `Origin`, blocks `/api/site/v1/`, `/api/ears/v1/` and the GATT-scan endpoints, and streams SSE.
- Serve `https:8445 → 127.0.0.1:8756`, a route **you** add, as with 8444.
- Starlab's Bluetooth page shows the summary card and an "Open BlueWatch" link (or iframe if the frame headers allow it).
- Without the gate, everyone on the tailnet (Konur included) would see the neighbourhood's devices and could change BlueWatch's config.

### Systemd sandbox (B1), adjusted to the findings
- `User=bluewatch`, venv `/opt/bluewatch/venv`, `BLUEWATCH_DATA_DIR=/var/lib/bluewatch` (`StateDirectory=bluewatch`, mode 0750), `UMask=0027`.
- **No capabilities needed** if classic inquiry is off (BLE goes through bluetoothd over D-Bus). So `CapabilityBoundingSet=` empty and no `AmbientCapabilities`. If you want classic inquiry anyway: `AmbientCapabilities=CAP_NET_RAW CAP_NET_ADMIN`, as the spec says.
- `PrivateDevices=yes` (no `/dev/bus/usb`, so it can never touch an SDR), `IPAddressDeny=any`, `IPAddressAllow=localhost`, `RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6` (+`AF_BLUETOOTH` only with classic), `ProtectSystem=strict`, `ProtectHome=yes`, `PrivateTmp=yes`, `NoNewPrivileges=yes`, `ReadWritePaths=/var/lib/bluewatch`, `WatchdogSec=180` (upstream supports sd_notify), `Restart=on-failure`.
- Not the upstream `docker-compose.yml` (privileged, host network) and not `install.sh`/`install-linux.sh`.

### Fork patches (small, each with a test, documented in `docs/bluewatch/FORK.md`)
1. `BLUEWATCH_HOST` for web + metrics (default 127.0.0.1).
2. `BLUEWATCH_OFFLINE=1`: no macvendors/maclookup/IEEE/WiGLE calls; local OUI tables only (bundled `mac_vendor_lookup` data + a maclookup CSV we fetch once at install time and ship in the venv).
3. `rtl433_enabled` default off, plus `BLUEWATCH_SDR=0` hard off.
4. `BLUEWATCH_CLASSIC=0` (no `hcitool inq`).
5. `BLUEWATCH_GATT=0`: Scan Unit / batch / Fast Pair connect endpoints return 403.
6. `BLUEWATCH_SIGHTINGS_KEEP_DAYS` age limit on sightings (never for watched).
7. `BLUEWATCH_BLE_MODE=passive|active` (only if you choose passive; see below).

`BLUEWATCH_MDNS=0` and `--no` Wi-Fi need no patch.

### Needs your call

1. **Passive or active BLE?** Active sends a scan request to every advertiser from observatory's public BT address, but gets names from scan responses. Passive is truly receive-only and sends nothing, but you lose many device names (lots of devices put the name only in the scan response). It also needs bluez's AdvertisementMonitor, which on 5.85 means a `bluetooth.service` drop-in with `-E` (experimental). That touches a shared service, the paired "C7" and the desktop audio. **My recommendation: passive**, because Starlab is receive-only and the classification still works from service UUIDs, manufacturer data and OUI. Fall back to active if the dashboard turns out mostly nameless.
2. **Classic (BR/EDR) inquiry?** It transmits, needs capabilities and adds little (only discoverable classic devices answer). **Recommend off.**
3. **Pin v2.1.0 (`dfb225d`)** as audited? (Alternatively v2.0.0 `84e38b6`, two days older; I haven't audited it separately.)
4. **Fork location:** a GitHub fork needs your `gh auth login` (GitHub pushes are still deferred). Until then I'd keep the fork as a local bare repo `~/forks/bluewatch.git` and push it when you do the GitHub catch-up.

## 5. B1 acceptance checks (planned)
- The unit starts and the DB fills; it survives `systemctl restart bluetooth` (bleak reconnect, watchdog).
- `ss -ltnp` shows only 127.0.0.1:8755/9199. `curl` from monkeybrain to `observatory:8755/9199` fails.
- With `IPAddressDeny` active, the journal shows no vendor/WiGLE/ntfy attempts (or only blocked ones), and `systemd-cgls`/`ss -tnp` show no outbound sockets over 10 min.
- No SDR is opened: `lsusb -t` and Starlab's receiver leases are unchanged, and `PrivateDevices` is confirmed in `systemctl show`.
- With passive mode chosen: an `btmon` capture from tommy's sudo shows no `LE Set Scan Parameters` with active type during a 5 min window.
- The installed version and pin are recorded the same way as the brain's VERSION.
