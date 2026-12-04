# BlueWatch fork (Starlab patches)

The fork is the local repo `~tommy/forks/bluewatch.git` (working clone `~tommy/bluewatch-fork`), branch `starlab`. It's based on upstream PolarPatch/BlueWatch **v2.1.0 = `dfb225d1f1fbdea60ddfb5bada862e2a95c84c64`**, audited in [B0-audit.md](B0-audit.md). Each patch is one small commit with its own `tests/test_starlab_*.py`.

| Commit | Patch | Test file |
|---|---|---|
| `39c43f7` | listen on 127.0.0.1 by default (`BLUEWATCH_HOST`) for web, HTTPS site and metrics | test_starlab_bind.py |
| `8bc250c` | vendor names from the local IEEE registry files only (no macvendors.com, maclookup.app or mac_vendor_lookup download) | test_starlab_offline_vendor.py |
| `f55a87e` | WiGLE disabled; the settings endpoint refuses credentials | test_starlab_no_wigle.py |
| `f2cc5ff` | mDNS LAN discovery disabled (no multicast) | test_starlab_no_mdns.py |
| `c8c1334` | never touch SDRs: no discovery, rtl_433 or EEPROM serial writes; setting defaults off | test_starlab_no_sdr.py |
| `8af4666` | no classic inquiry (`hcitool inq`) or remote-name request (`hcitool name`); BLE is never paused for one | test_starlab_no_classic.py |
| `d37189f` | never connect: Scan Unit, batch scan, SDP browse, Fast Pair read/verify and ESP32 connect removed; endpoints answer 403; `BleakClient` no longer imported | test_starlab_no_connect.py |
| `a2a2094` | no ntfy sends, heartbeat POSTs or other-site polls (Starlab alerts, B3) | test_starlab_no_outbound.py |
| `86ddcfe` | passive BLE only: AdvertisementMonitor or-patterns, never active (pattern sets replaced by `a738603`) | test_starlab_passive.py |
| `03dc04c` | readings age limit `BLUEWATCH_SIGHTINGS_KEEP_DAYS` (default 30). Kept longer: only devices you watched or put in a category yourself; BlueWatch's automatic classification keeps nothing | test_starlab_sightings_age.py |
| `a738603` | passive monitors of **at most 7 patterns** each: 11 monitors, 74 patterns (Flags 0x00-0x1F, manufacturer and 16-bit service data low bytes, 16-bit UUID lists); `flags` set = the 5 Flags monitors. All or none; the fallback is never active | test_starlab_passive.py, test_scanner_freshness.py |
| `30a0a84` | never power-cycle the controller (`hciconfig down/up`) or toggle rfkill; a zero-sightings streak only re-registers the monitors | test_starlab_no_power_cycle.py |
| `63e94b5` | know which passive monitors bluetoothd runs: records its Activate/Release answers (`monitor_state.py`), logs an error naming refused monitors, keeps the rest running, exports `bluewatch_passive_monitors_{expected,active}` | test_starlab_passive.py |
| `6221c0c` | rotating addresses from BlueZ's address type (`addresses.py`, `devices.address_kind`), not the locally administered bit; linking, IRK resolution and vendor lookup follow; device records and the hourly rollup forgotten after `BLUEWATCH_FORGET_DAYS` (30) unless a person marked them (own name, notes, watch, category, IRK or manual link) | test_starlab_addresses.py, test_retention.py |

Six upstream tests cover behaviour the fork removed. They're skipped, with the reason in the decorator: two SDR tests, two shared-serial tests, ntfy bearer token, and one upstream skip.

Suite at `6221c0c`: **377 passed, 6 skipped** (`BLUEWATCH_DATA_DIR=… python -m pytest`).

`setup-bluewatch.sh` refuses any commit that isn't `dfb225d` plus `Starlab:` commits only, so an upstream change can only come in through a deliberate rebase and re-audit.

## Why at most 7 patterns per monitor

bluetoothd 5.85 builds MGMT_OP_ADD_ADV_PATTERNS_MONITOR with `uint8_t cp_len = sizeof(*cp) + pattern_count * 34`
(`src/adv_monitor.c`, `merged_pattern_send_add_pattern` and the `_rssi` variant). From the 8th pattern the length
wraps past 255, the buffer is allocated too small, and fortify aborts bluetoothd ("buffer overflow detected").
The first install (`86ddcfe`, one monitor of 1280 patterns) crashed bluetoothd on every registration, 6 times on
2026-12-03 06:33-06:44, until BlueWatch was stopped. The kernel advertises 32 monitors x 16 patterns; bluetoothd's
bug makes 7 the real limit. Fixed upstream in BlueZ 5.88 (5cf94acaea71, 14347c86fb99); Ubuntu's 5.85-4ubuntu0.4 doesn't have it. Write-up: [bluez-adv-monitor-overflow.md](bluez-adv-monitor-overflow.md). Measured on observatory with the 11-monitor set: 45-54 devices a minute, no errors.
