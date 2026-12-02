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
| `86ddcfe` | passive BLE only: AdvertisementMonitor or-patterns (1280 broad, 256 Flags fallback), never active | test_starlab_passive.py |
| `9e3665e` | readings age limit `BLUEWATCH_SIGHTINGS_KEEP_DAYS` (default 30; watched and categorised devices kept) | test_starlab_sightings_age.py |

Six upstream tests cover behaviour the fork removed. They're skipped, with the reason in the decorator: two SDR tests, two shared-serial tests, ntfy bearer token, and one upstream skip.

Suite at `9e3665e`: **352 passed, 6 skipped** (`BLUEWATCH_DATA_DIR=… python -m pytest`).

`setup-bluewatch.sh` refuses any commit that isn't `dfb225d` plus `Starlab:` commits only, so an upstream change can only come in through a deliberate rebase and re-audit.
