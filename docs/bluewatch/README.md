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
| Ports | web `127.0.0.1:8755`, metrics `127.0.0.1:9199`, Starlab login gate `127.0.0.1:8756` (B2), Serve `https:8445` (B2) |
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

## Tailscale Serve (for B2, Tommy runs it)

```
sudo tailscale serve --bg --https=8445 http://127.0.0.1:8756
```

8756 is the Starlab login gate that B2 builds (only `web.allowed_logins`, Origin check on writes, `/api/site/v1/` and `/api/ears/v1/` blocked). Until B2 is deployed this route answers 502, which is harmless. **Never point Serve at 8755 directly:** BlueWatch's own login is off, so that would give everyone on the tailnet the full UI and its settings.

## Notes

- Observatory is online over the AX211's Wi-Fi (wlp128s20f3), which shares the radio with Bluetooth. Passive scanning is light, but watch Wi-Fi throughput after install; a USB BT dongle on the Plugable hub is the fallback.
- btmon sees the whole adapter. Opening GNOME's Bluetooth panel, or the C7 headset reconnecting, shows up as inquiry or connection in a trace, and check-bluewatch.sh reports that as a failure with time and target. Re-run the check if it coincides.
- DNS still resolves inside the unit (systemd-resolved is on loopback). BlueWatch has nothing left that looks a name up.
- Passive scanning is 11 AdvertisementMonitors of at most 7 patterns each. **Never more than 7 in one monitor:** bluetoothd 5.85 aborts (see [FORK.md](FORK.md#why-at-most-7-patterns-per-monitor)); the first install crashed it 6 times on 2026-12-03. If registering a monitor fails, BlueWatch drops to the 5 Flags monitors and logs it (fewer flagless beacons such as AirTags). A refusal that comes later, from the kernel, doesn't reach bleak: only bluetoothd's journal shows it (`Failed to Add Adv Patterns Monitor`), which is why the check reads it; `BLUEWATCH_PASSIVE_PATTERNS=flags` in `/etc/bluewatch/bluewatch.env` forces that. `check-bluewatch.sh` fails if bluetoothd crashed or refused a monitor during the check, and `setup-bluewatch.sh` stops and disables bluewatch if bluetoothd restarts right after it starts.
- Retention: readings older than 30 days are deleted, except for devices you watched or put in a category yourself. BlueWatch's automatic device types never keep anything.
