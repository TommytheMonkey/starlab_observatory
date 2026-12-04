# Bluetooth Watch (BlueWatch)

BlueWatch is a passive Bluetooth scanner, run on observatory as a pinned, locked-down sidecar and wrapped as Starlab's Bluetooth watch. Milestones B0–B4 are gated: each one stops for a "go".

| | |
|---|---|
| Spec | B0 audit → B1 locked-down service → B2 Starlab UI → B3 alerts/health → B4 brain tools |
| B0 | done 2026-12-02, [B0-audit.md](B0-audit.md) |
| B1 | built 2026-12-02. First install 2026-12-03 06:33: sandbox, network and audio checks passed, but the 1280-pattern monitor crashed bluetoothd (fixed in fork `a738603`, reinstall pending) |
| Fork | `~tommy/forks/bluewatch.git`, branch `starlab` = upstream v2.1.0 (`dfb225d`) + 12 `Starlab:` patches ([FORK.md](FORK.md)). Local only (no GitHub until `gh auth` on another machine). |
| Code | `/opt/bluewatch/venv-<commit>`, `/opt/bluewatch/venv` symlink, `/opt/bluewatch/VERSION` |
| Data | `/var/lib/bluewatch/bluewatch.db` (0750 bluewatch). Local disk only, never the NAS. |
| Ports | web `127.0.0.1:8755`, metrics `127.0.0.1:9199`, Starlab login gate on the Unix socket `/run/starlab-bluewatch-gate/gate.sock` (B2), Serve `https:8445` (B2) |
| B2 | built 2026-12-03 on this branch, not deployed (see below) |
| Adapter | hci0, onboard Intel AX211 (BT 5.3), passive scanning via `bluetoothd -E` |

## B1 decisions (Tommy, 2026-12-02)

1. **Passive BLE only.** bluetoothd gets `-E` through the drop-in `/etc/systemd/system/bluetooth.service.d/starlab-experimental.conf`. bluetooth.service is restarted only in a quiet window, and paired devices and audio sinks are compared before and after.
2. **Classic discovery off.**
3. **Pin v2.1.0 (`dfb225d`).**
4. **The fork stays a local repo.** No `gh auth login` on observatory.
5. **No connecting to other devices.** Scan Unit, batch scan, SDP browse, Fast Pair checks and ESP32 connects are removed in the fork, not just hidden.
6. **Off in the fork:** rtl_433/SDR, online vendor lookup, WiGLE, mDNS. Each is its own commit.
7. **The kernel enforces it too:** `PrivateDevices`/`DevicePolicy=closed` (no USB), `IPAddressDeny=any` + `IPAddressAllow=localhost`.
8. **Alerts go through Starlab (B3).** The full UI goes on `https:8445` behind a Starlab login check (B2). Readings age limit: 30 days.

## What keeps it receive-only

| Risk (from B0) | Fork patch | Kernel/systemd backstop |
|---|---|---|
| Active BLE scan (SCAN_REQ) | every scan passive (or-patterns); never falls back to active | `btmon` proof in check-bluewatch.sh |
| Classic inquiry, remote-name requests | removed | no capabilities, no `AF_BLUETOOTH` raw sockets |
| GATT/SDP connects (Scan Unit, Fast Pair, ESP32) | removed, endpoints answer 403 | `btmon` proof |
| rtl_433 on Starlab's RTL-SDRs, EEPROM serial writes | removed | `PrivateDevices=yes`, `DevicePolicy=closed` |
| macvendors.com / maclookup.app / IEEE download / WiGLE / ntfy.sh / heartbeat / sites / mDNS | removed | `IPAddressDeny=any`, loopback only |
| Web UI and metrics on 0.0.0.0, auth off | bind `127.0.0.1` | `IPAddressDeny=any` (nothing but loopback in either direction) |
| Mesh transmit through the W10 (Send, Trace/Position/Telemetry; 2026-12-04, Tommy's choice) | refused without the login gate's key (`starlab_gate.py`) | only `/dev/starlab-meshnode` bound in (`DeviceAllow`), key root-only via `LoadCredential` |

Bluetooth stays receive only. The one exception is the Mesh page's Meshtastic node, below: Tommy wants its send buttons.

Vendor names come from `/usr/share/ieee-data` (the `ieee-data` package: MA-L, MA-M, MA-S, IAB). Refresh it with apt, never from BlueWatch.

## Install / upgrade (Tommy)

```
sudo ~/starlab-bluewatch/deploy/bluewatch/setup-bluewatch.sh --dry-run   # shows every change
sudo ~/starlab-bluewatch/deploy/bluewatch/setup-bluewatch.sh
sudo ~/starlab-bluewatch/deploy/bluewatch/check-bluewatch.sh             # ~11 min: sandbox, network, btmon proof
```

`setup-bluewatch.sh` is idempotent. It refuses a fork commit that isn't the pin plus `Starlab:` commits only. It restarts bluetooth.service only when `starlab-upcoming --quiet 15` says nothing records in the next 15 minutes (`--force-bt-restart` overrides). It never restarts starlab.service.

`check-bluewatch.sh` restarts bluewatch, and bluetooth.service once (quiet-gated), while btmon records. It writes its report and the HCI trace to `/var/tmp/bluewatch-check-<time>/`.

**Upgrading BlueWatch** happens on purpose only:
1. `git -C ~/bluewatch-fork fetch upstream`
2. Read the diff `v2.1.0..<new tag>` with the same B0 questions: binds, outbound calls, new radios, connects.
3. Rebase the `starlab` branch, run its tests, update `PIN_UPSTREAM` in `deploy/bluewatch/lib.sh` and the audit note, then run setup.

## Rollback and removal

- Previous version: `sudo ln -sfn /opt/bluewatch/venv-<old commit> /opt/bluewatch/venv && sudo systemctl restart bluewatch`
- Stop it: `sudo systemctl disable --now bluewatch`
- Remove the service and the `-E` drop-in, keeping data: `sudo deploy/bluewatch/setup-bluewatch.sh --remove`. Add `--purge` to also delete `/opt/bluewatch`, `/var/lib/bluewatch` and the user.

## B2: Bluetooth watch in Starlab (built 2026-12-03, not deployed)

| Piece | What |
|---|---|
| Page | `/watches/bluetooth/status`, under **Watches** in the sidebar (shown once `/v1/bluetooth` answers, i.e. BlueWatch is installed). `src/aobs/web/bluetooth.html`, `bluetoothwatch_api.py` |
| Summary | built by Starlab from BlueWatch's database opened **read-only** (`mode=ro`; `immutable=1` only when BlueWatch is stopped and left no WAL): here now (last 5 min), new in 24 h, watched here / gone, known devices, devices per hour for 24 h, scanner health (`127.0.0.1:9199` metrics: running, scans a minute, errors) and last heard. `src/aobs/bluetoothwatch/summary.py` |
| Full UI | **Open BlueWatch** → `https://<host>:8445/` → Tailscale Serve → login gate (Unix socket) → BlueWatch `127.0.0.1:8755`. `src/aobs/bluetoothwatch/gate.py`, unit `starlab-bluewatch-gate.service` (user starlab, loopback only) |
| Hardware | Receivers page: a **Bluetooth, listen only** section with the adapter card (hci0, Intel AX211, USB port 3-14, btusb, rfkill state). Read from sysfs; never scheduled or opened. `src/aobs/bluetoothwatch/adapter.py` |
| Access | starlab.service drop-in `bluewatch-group.conf` (`SupplementaryGroups=bluewatch`); `/var/lib/bluewatch` is 0750 and the files 0640 |

**Who gets through the gate** (Tommy, 2026-12-03: "only my tailnet login, checked with Tailscale identity, the same rule as the brain chat; a Starlab session alone isn't enough"). Both are required:
1. **Tailnet identity:** Serve's `Tailscale-User-Login` must be in `/etc/starlab/bluewatch-gate.toml` (`allowed_logins = ["tommy@takeoffmonkey.com"]`, written by setup; `--allow-login` changes it). Serve sets that header from the tailnet identity and drops any copy a client sends; tagged devices get none. As with the brain, the header can be trusted only because nothing but Serve can reach the gate: it listens on a **Unix socket**, 0600 starlab in a 0700 directory, so only starlab and root (tailscaled) can open it. On a TCP port any local process could forge the header, so the gate refuses to listen on TCP.
2. **Starlab session:** the signed cookie `aobs_rf` from a `starlab web-link` link. It is host-only and cookies ignore the port, so the session from `https://<host>/` reaches `:8445` too. (Starlab itself has no per-person login list; `allowed_logins` is the brain's setting, and the B1 note that Starlab had one was wrong.)

Then: writes (POST, PUT, DELETE…) need `Sec-Fetch-Site: same-origin` or an `Origin` equal to Host or Serve's `X-Forwarded-Host` (the brain's rule; Host isn't the public name behind Serve's `unix:` proxy). `/api/site/v1/`, `/api/ears/v1/` and `/api/auth/` are never forwarded. Starlab's cookie, `Authorization` and the `Tailscale-*` headers are stripped before BlueWatch sees the request. The live-events feed streams.

**Deploy order** (all outside a pass):
1. Deploy Starlab with this branch (it changes `coordination/api.py`, `inventory/service.py`, `scheduling/rf_ui.html`, `web/shell.js`, and adds `aobs.bluetoothwatch` and `web/bluetooth*`). That deploy's starlab.service restart also picks up the group in step 2 if it runs first.
2. `sudo ~/starlab-bluewatch/deploy/bluewatch/setup-bluewatch.sh`: installs the group drop-in and the gate when it finds the new code in `/opt/starlab/venv`. It never restarts starlab.service; it says whether the running broker already has the group.
3. Once: `sudo tailscale serve --bg --https=8445 unix:/run/starlab-bluewatch-gate/gate.sock`. **Never point Serve at 8755**: BlueWatch's own login is off.
4. `sudo ~/starlab-bluewatch/deploy/bluewatch/check-bluewatch.sh` also checks the gate: no TCP listener, socket 0600 in a 0700 directory, another local account can't open it, no login or another login → 403, your login without a session → 401.

## Leftover advertisement monitors (found 2026-12-04, check of 2026-12-03 10:05)

bluetoothd 5.85 exits without removing its advertisement monitors, and the next bluetoothd's own "remove all" runs
before the adapter is powered and fails (`Failed to reset Adv Monitors: Failed (0x03)`). The kernel keeps the old
monitors, owned by nobody, and loads them into the controller again at power-on. Two effects:

- BlueWatch's own monitors die with the bluetoothd they were registered with; bleak never registers them again.
  BlueWatch kept seeing devices only through the leftovers.
- The leftovers fill the controller (AX211, MSFT extension), and it refuses new monitors with 0x12: on 2026-12-03
  10:05 it took 1 of BlueWatch's 11. After the 10:06 bluetoothd restart the kernel loaded 10 leftovers, the 10 that
  are running since: everything except `flags1` (Flags 0x06, 0x02, 0x1A, 0x1E, 0x18, 0x1B, 0x04).

Fix: `bluewatch.service` is `BindsTo=bluetooth.service` (and wanted by it), so it restarts with every bluetoothd
start or crash; a `bluetooth.service` drop-in (`starlab-bluewatch-monitors.conf`) runs `adv_monitors.py
clear-when-powered` first (once the adapter is powered: the management socket's Remove Adv
Monitor, handle 0; monitors only, no power cycle. btmgmt's one-line mode can't send monitor commands); the fork reports
monitors bluetoothd didn't start (`63e94b5`), shown on the Bluetooth page and checked by setup and the check.

## Rotating addresses and database growth (2026-12-04)

The summary said "New in 24 h 5,777, Known 7,852" with 64 here. Most of those were rotating addresses: phones,
earbuds and trackers use resolvable private addresses (RPAs) that change about every 15 minutes, and each one is a
new BlueWatch record. Two things made it worse:

- **BlueWatch's "randomized" test is the Wi-Fi rule** (locally administered bit). For BLE it doesn't say whether an
  address rotates. In the 10-minute trace of the 2026-12-04 11:05 check (96 addresses: 16 public, 29 static random,
  47 RPA, 4 non-resolvable), it missed 22 of the 47 RPAs and hid 17 of the 29 static ones, which never change. The
  missed RPAs were counted as devices, shown in BlueWatch's list, and never linked to their previous address.
- Fork `6221c0c` records BlueZ's address type (`devices.address_kind`: public / static / rpa / nrpa) and marks
  only rpa/nrpa as randomized; linking and IRK resolution follow. Older rows get the kind their address proves, plus
  one guess (top bits 01 with the bit clear: `rpa-guessed`, 22 RPAs to 4 public in that trace, and public devices
  around are re-heard and corrected within seconds).

The Bluetooth page now counts a device as one stable address or one linked group (BlueWatch's IRK, name or
fingerprint links, or your merges) and shows unlinked rotating addresses as a separate small number.

**Growth**, measured on the running BlueWatch (57 min after the 11:06 setup) and with the fork's schema and indexes:

| | rate | bytes/row | before `6221c0c` | after |
|---|---|---|---|---|
| sightings | ~197/min, ~284,000/day | 185 | 30 days (already): ~8.5 M rows, ~1.6 GB | same |
| device records | ~3.4 new/min, ~4,900/day | 513 | never deleted (`PRUNE_MIN_SIGHTINGS=3` only drops records seen < 3 times): +1.8 M rows, +0.9 GB a year | ~150,000 rows, ~75 MB |
| hourly rollup | ~9,000/day | 40 | never deleted | ~270,000 rows, ~11 MB |

The 30-day limit already bounded the sightings, the bulk of the file (about 1.6 GB at steady state, 765 GB free).
It never deleted device records or the hourly rollup. Upstream's "forget devices" setting would have kept anything
with an advertised name or an automatic link, which covers most rotating Apple and Fast Pair addresses. The summary
reads 160,000 records in about 64 ms.

## Mesh page: the W10 Meshtastic node on USB (2026-12-04)

Tommy's Meshnology W10 (ESP32-S3 + SX1262), Meshtastic 2.7.15, node `!8debe7d0`, named "Starlab Mesh" / SLM1 (renamed 2026-12-04 from a name that identified Tommy's house), US LongFast
on the default public channel, client role (relays everything, `rebroadcast_mode ALL`). On observatory it is USB
serial `44BD8DEBE7D0` (303a:1001), found on 2026-12-04 at `/dev/serial/by-id/usb-Espressif_Systems_MESHNOLOGY_W10_...
_44BD8DEBE7D0-if00`, hub path `pci-0000:83:00.0-usb-0:3:1.0` (the Renesas PCIe USB card, port 3, not the Plugable hub;
the by-id name and the udev rule follow it to any port).

- `udev/61-starlab-meshnode.rules`: `/dev/starlab-meshnode`, `ID_MM_DEVICE_IGNORE=1` (ModemManager never probes it),
  dialout 0660, and `starlab-meshnode-replug.service` after a replug (restarts BlueWatch, stop -> clear monitors ->
  start, only if the device number changed).
- `bluewatch.service`: still `PrivateDevices=yes` and `DevicePolicy=closed`; `BindPaths=-/dev/starlab-meshnode` and
  `DeviceAllow=/dev/starlab-meshnode rw` are the only additions, plus `SupplementaryGroups=dialout`. Network unchanged
  (loopback only): the node is on USB. No Starlab process opens serial ports (Pirate-watch power-cycles only its own
  SDR's Plugable port, looked up by serial).
- `meshtastic` 2.7.11 (GPL-3.0) and its wheels are in `requirements.lock`, hash-checked against PyPI.
- Node connection > Meshtastic = `/dev/starlab-meshnode` (setup step 8, through BlueWatch's API with the key).

**What the buttons send** (Meshtastic node; each is one packet from `!8debe7d0`, and the node's own firmware also sends
its NodeInfo every 3 h and its position every 15 min, and relays others' packets, whatever BlueWatch does):

| Button | On air |
|---|---|
| Send | your text on the public LongFast channel (default key, readable by anyone), hop limit 3 |
| Trace | a traceroute request to the chosen node (want-response); each relay adds itself and its SNR |
| Position | a request for the chosen node's position; it answers with its own |
| Telemetry | a request for the chosen node's device metrics (battery, voltage, channel use) |
| Send advert, Who hears me | MeshCore only: nothing to send with a Meshtastic node (the page says there's no MeshCore node) |

**Only through Tommy's login.** BlueWatch (fork `starlab_gate.py`) refuses POST `/api/mesh/send`, `/api/mesh/advert`,
`/api/mesh2/ask`, `/api/mesh2/discover`, `/api/mesh/settings` and `/api/mesh/config` with 403 unless `X-Starlab-Gate`
carries the key in `/etc/bluewatch/gate.secret` (root 0600, made by setup). Both bluewatch.service and the gate get
it with `LoadCredential`. The gate adds it only after its own checks (allowed tailnet login, Starlab session,
same-origin write) and strips any copy a client sent. So a local process on 127.0.0.1:8755 can't transmit or repoint
the node, and nobody but Tommy's login through https:8445 can. check-bluewatch.sh sections 3 and 9 prove it.

## Notes

- Observatory is online over the AX211's Wi-Fi (wlp128s20f3), which shares the radio with Bluetooth. Passive scanning is light, but watch Wi-Fi throughput after install; a USB BT dongle on the Plugable hub is the fallback.
- btmon sees the whole adapter. Opening GNOME's Bluetooth panel, or the C7 headset reconnecting, shows up as inquiry or connection in a trace, and check-bluewatch.sh reports that as a failure with time and target. Re-run the check if it coincides.
- DNS still resolves inside the unit (systemd-resolved is on loopback). BlueWatch has nothing left that looks a name up.
- Passive scanning is 11 AdvertisementMonitors of at most 7 patterns each. **Never more than 7 in one monitor:** bluetoothd 5.85 aborts (see [FORK.md](FORK.md#why-at-most-7-patterns-per-monitor)); the first install crashed it 6 times on 2026-12-03. If registering a monitor fails, BlueWatch drops to the 5 Flags monitors and logs it (fewer flagless beacons such as AirTags). A refusal that comes later, from the kernel, doesn't reach bleak: only bluetoothd's journal shows it (`Failed to Add Adv Patterns Monitor`), which is why the check reads it; `BLUEWATCH_PASSIVE_PATTERNS=flags` in `/etc/bluewatch/bluewatch.env` forces that. `check-bluewatch.sh` fails if bluetoothd crashed or refused a monitor during the check, and `setup-bluewatch.sh` stops and disables bluewatch if bluetoothd restarts right after it starts.
- Retention: readings older than 30 days are deleted, except for devices you watched or put in a category yourself. BlueWatch's automatic device types never keep anything. Since fork `6221c0c` the same goes for device records (`BLUEWATCH_FORGET_DAYS=30`) and the hourly rollup: a record is kept past 30 days only if watched, in a category, named or annotated by you, or linked by IRK or by your own merge.
