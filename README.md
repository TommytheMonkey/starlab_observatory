<p align="center"><img src="docs/starlab_observatory_logo.png" alt="Starlab Observatory" width="420"></p>

**An autonomous, receive-only home radio observatory.** Starlab schedules and records satellite passes, shares a fleet of SDR receivers between automatic and manual work without collisions, decodes and analyzes what it captures, and keeps watch on everything from HF SSTV, 2 m amateur satellites and UHF satcom to weather balloons, the sub-GHz bands, Bluetooth, LoRa mesh and the aircraft overhead. A local AI agent, the **Starlab Brain**, lets you run it in plain English from a chat panel inside the web UI.

It runs on a single Linux box with RTL-SDR, SDRplay and Airspy receivers, a few purpose-built attic antennas, and a network-controlled antenna switch, with an optional GPU machine for the AI agent.

> **Status:** beta (recommended version 0.9.0b1). Installable on Ubuntu, Debian and Raspberry Pi OS with one installer, a first-run setup wizard, and a simulation mode for trying it without any receiver. What is and isn't tested: **[release readiness](docs/release-readiness.md)**.
>
> Featured on [Hackaday](https://hackaday.com/2026/11/18/remarkable-observatory-receives-orbital-radio/) and [Hackster](https://www.hackster.io/tommy-lather/starlab-observatory-6b2d6f) (Nov 2026).

---

## 🛰️ What's new — December 2026

- **🧠 Starlab Brain.** A local AI agent running on a GPU machine (an NVIDIA DGX Spark here) with a permanent, Tailscale-only link to the observatory. You chat with it in a drawer on every page of the web UI. It knows what page or receiver you're looking at, can answer questions about receivers, passes, recordings and logs, change settings, and look at decoded images with its vision model. Risky actions (restarting services near a pass, enabling a bias tee, writing an SDR EEPROM, deploying code) wait for an **Approve** button. Everything it runs is audit-logged, and a kill switch stops it instantly. Decoded radio content is always treated as untrusted data, never as instructions. Urgent alerts go to your phone through a self-hosted ntfy server. → [docs](docs/brain/README.md)
- **🔵 Bluetooth Watch (BlueWatch).** The full [BlueWatch](https://github.com/PolarPatch/BlueWatch) app (Dashboard, Radar, Crowd, Mesh, RF log) runs inside Starlab as a locked-down sidecar: **passive BLE scanning only**, no Classic inquiry, no connecting to anyone's devices, no network access. Starlab adds a summary page that groups rotating addresses, a **Mesh** page fed by a Meshtastic node, and an **RF log** fed by a Starlab receiver running rtl_433 across 315/433/915 MHz through the broker. An Ubertooth One is being added as a second Bluetooth receiver. → [docs](docs/bluewatch/)
- **🌍 World Watch (ShadowBroker) and ADS-B.** A self-hosted [ShadowBroker](https://github.com/BigBodyCobain/Shadowbroker) OSINT map (flights, satellites, earthquakes, GPS jamming, weather alerts, KiwiSDR nodes), pinned and hardened: Tor removed, every port on loopback, and view-only access from Starlab. A dedicated receiver now runs readsb as Starlab's own **ADS-B watch**, replacing the old standalone dump1090 setup and never feeding outside aggregators. Coming next: a local-vs-public "what's overhead" cross-check. → [docs](docs/shadowbroker/)
- **📻 2m Sats.** A watch for the 2 m amateur satellites (ISS, AO-73, SONATE-2, NO-44 and AO-7 in sunlight) on a 2 m eggbeater. It books each good pass through Starlab's scheduler as an ordinary recording, so passes get the usual SSTV and APRS decoding plus Doppler-corrected FM audio. Afterwards it runs [gr-satellites](https://github.com/daniestevez/gr-satellites) on AO-73's FUNcube telemetry. Between passes the same receiver listens to APRS on 144.390 MHz through Direwolf. Your own bookings always win. → [docs](docs/2m-sats.md)
- **🌦️ Sonde Watch.** NWS weather balloons (radiosondes) on 400–406 MHz, decoded by [radiosonde_auto_rx](https://github.com/projecthorus/radiosonde_auto_rx). It borrows the 70 cm receiver around the twice-daily launch windows, and the ISS passes on that receiver always come first: the watch hands it back 3 minutes before any booking. The page shows each flight live on a map with its predicted path and landing, plus telemetry, an archive with CSV/GeoJSON/KML export, and a chart of how far the antenna hears. Uploading to SondeHub is off unless you turn it on. → [docs](docs/sonde-watch.md)
- **📶 Sub-GHz watch (YARD Stick One).** A [YARD Stick One](https://greatscottgadgets.com/yardstickone/) as a **receive-only** band monitor and burst logger across 300–348, 391–464 and 782–928 MHz. It shows a live sweep and a 7-day waterfall, labels peaks with what the frequency is used for in the US (and flags likely spurs), and logs bursts with their pulse timing explained in plain English. The client can't send transmit commands, and the dongle's transmit power table is zeroed every time it opens. → [docs](docs/subghz.md)
- **📟 RF Devices.** The rtl_433 feed from the RF log becomes a persistent inventory of the sensors, meters and remotes heard nearby. Every device gets a classification, a protocol library entry, telemetry charts and spectrum statistics, and new devices show up under Discoveries. Utility meters stay private by default: consumption is removed unless you mark a meter as your own. → [docs](docs/rf-observatory.md)
- **✈️ Aircraft Tracker.** ADS-B from readsb in its own Watches page: a radar scope centred on the station with range rings and short trails, an offline outline map (no tile servers), and a table of every aircraft heard in the last minute. It runs around the clock on its own receiver, or on demand by borrowing a shared receiver only while the page is open. Nothing is ever fed to outside aggregators. → [docs](docs/aircraft-tracker.md)
- **🛰️ Field stations.** Other machines with receivers (Raspberry Pis, Macs) can join Starlab. Enroll one by its Tailscale name with a one-time install command; its `starlab-node` agent reports health every 30 s and syncs products back. They appear under **Hardware › Stations**. Sessions for hydrogen line, GOES, Inmarsat and S-band hunts come next.
- **🖥️ New web UI.** A left sidebar (**Observe / Hardware / Watches / System**), tabs with their own URLs, a signal-path landing page whose warning strip groups receivers by problem, a **notification feed** (decoded output, upcoming passes, receiver changes, stranded jobs, low storage), and a read-only **System › Logs** viewer for Starlab and brain services.
- **⏪ One-command rollback.** `deploy/release-snapshot.sh` saves the installed release next to its version, so an upgrade that goes wrong can be undone with `restore`, and a restore can itself be undone.
- **📡 ISS SSTV on 70 cm.** ISS passes on 437.550 MHz now get SSTV decoding after recording. The first decoded image earned the station an ARISS SSTV Award (Series 35).
- **Slack removed.** The Slack bot, its endpoints and its setup cards are gone; the brain's chat and ntfy push alerts replace them.

### November 2026

- **🏴 Pirate Watch.** Around-the-clock monitoring of the UHF military satcom downlink band (243–270 MHz). It learns the noise floor and steady carriers, catches intermittent voice bursts, records each one as audio, and transcribes it with Whisper on the local GPU. Includes a live waterfall, heat map and clip library, plus alerts if the receiver drops off USB. → [docs](docs/pirate-watch.md)
- **🖼️ SSTV Watch.** Listens on the HF SSTV calling frequencies (20/15/10 m by day, 40/80 m at night) with an Airspy HF+. It detects transmissions, decodes and quality-scores each image, keeps the audio and IQ, and posts good images to a gallery. ISS SSTV images join the same gallery. → [docs](docs/sstv-watch.md)
- **🎧 ISS audio and APRS.** ISS passes produce Doppler-corrected, listenable FM audio for every channel, playable from the Recordings page. APRS packets are decoded into a packet viewer with parsed fields, a map of reported positions, and click-to-play audio for each packet. → [docs](docs/ARCHIVE.md)
- **🎈 Stratolink balloon tracking.** Tracks high-altitude balloons carrying Meshtastic LoRa trackers through SenseCAP M2 gateways running custom receive-only firmware. Mission Control has a live map, altitude and signal charts, a packet console, multi-station reception, ground-station status, flight recording with CSV/GeoJSON/KML export, and tracker and ground-station provisioning. In testing: a full mission lifecycle with automatic launch, burst and landing detection, a T+ mission clock and optional wind-forecast landing predictions. → [docs](docs/stratolink/README.md)

Every watch runs alongside the satellite scheduler without getting in its way: receivers are borrowed through the broker, and scheduled recordings always come first. Starlab remains **receive-only**.

## What it does

- **Satellite operations.** Builds a rolling 72-hour forecast of weather-satellite and ISS passes, checks each pass against ten readiness checks (receiver present, antenna covers the band, enough disk, no conflicting process holding the dongle, fresh orbital data, and more), and tracks every pass through a state machine: `SCHEDULED → READY → RECORDING → RECORDED → DECODED`, or `FAILED` / `MISSED` with a recorded reason.
- **One scheduler for every receiver.** A broker service is the single reservation authority for all SDRs. Automatic passes, manual jobs, long-running watches and windows from older recorders live in one table, locked per physical device serial. Booking is transactional, so two requests can never double-book a receiver.
- **Sensible priorities.** Satellite passes beat manual use, which beats watches and background work. A manual job can preempt an automatic pass (and the pass is restored if the job is cancelled), but nothing ever interrupts a recording that's already running.
- **Watches.** Long-running listeners that hold a receiver through the broker: 2m Sats, Sonde Watch, Pirate Watch, SSTV Watch, the Aircraft Tracker and the Bluetooth RF log (with its RF Devices inventory). The Sub-GHz watch runs alongside them on its own non-IQ dongle. Each one can be paused and handed back from its receiver card.
- **Decoding and analysis.** Recordings go through SatDump and Starlab's own decoders (SSTV, APRS, FM audio), with a DSP stage that shifts and decimates off-center signals first. Analysis tools produce waterfalls, noise-floor and clipping reports, and side-by-side comparisons of the same pass captured on different receivers.
- **An AI operator.** The Starlab Brain (optional) reads Starlab's live state, runs tools through the same broker API and rules as everything else, and can hand code changes to Claude Code in a separate git worktree, deploying only when you approve.
- **Google Calendar sync.** Every planned recording appears on a shared calendar, set up from the web page. Event IDs are deterministic, so a lost database never creates duplicate events, and passes that drop out of the forecast are flagged rather than left looking healthy.
- **Notifications.** An in-app notification feed, plus phone push alerts through a self-hosted ntfy server.
- **Use it from any browser.** Starlab runs on the box next to the radios; you use it from your laptop or phone, at home or, with Tailscale, from anywhere over HTTPS.
- **RF signal-path editor.** A drag-and-drop page models how antennas, filters, amplifiers, the antenna switch and receivers are actually wired. The scheduler validates jobs against that layout, and every save is versioned.

## Design principles

1. **Fail closed.** If schedule data is missing or stale, background work releases the receivers and readiness reports a warning instead of "ready."
2. **Never claim what wasn't verified.** A pass is only `RECORDED` with full-size files and ≥ 90% window coverage, and only `DECODED` when a decoder produces real image content. Every state change is logged with its reason, so any missed recording can be explained after the fact.
3. **Local first.** Everything works with no internet connection. SQLite on local NVMe is the operational store, and the AI agent runs on your own hardware.
4. **Hands off what already works.** Existing recorder services are integrated read-only and migrated receiver by receiver (`legacy → shadow → broker`), with a side-by-side shadow comparison before anything is switched over.
5. **Receive only.** There is no transmit path anywhere in the system. Third-party tools that can transmit (BlueWatch's active scans, Ubertooth modes) are patched or configured out.
6. **Radio content is untrusted.** Anyone with a transmitter can put text on the air. Decoded APRS, SSTV, mesh messages, Bluetooth names, transcripts and OSINT feeds are always handled as data, and any turn with that content in it makes every agent action require approval.
7. **Sidecars stay in a box.** Third-party apps run pinned to audited versions, on loopback only, with no network or USB access beyond what they need, behind the same sign-in as Starlab.

## Architecture

```mermaid
flowchart LR
    subgraph RF["RF hardware"]
        ANT[Attic antennas<br/>QFH · V-dipole · eggbeaters · discone · ADS-B] --> SW[ESP32 antenna switch]
        ANT --> RX[SDR receivers<br/>RTL-SDR · SDRplay · Airspy]
        SW --> RX
        BT[Bluetooth adapter<br/>+ Ubertooth]
        YS[YARD Stick One]
        MESH[Meshtastic node]
    end

    subgraph OBS["observatory host"]
        B[Broker API<br/>scheduler + leases]
        S[Satops<br/>forecast · readiness · outcomes]
        P[Processing<br/>DSP · SatDump · SSTV · APRS]
        W[Watches<br/>2m sats · sonde · pirate · SSTV<br/>ADS-B · RF log · sub-GHz]
        DB[(SQLite)]
        UI[Web UI<br/>+ brain chat drawer]
        BW[BlueWatch<br/>sandboxed sidecar]
        SB[ShadowBroker<br/>loopback containers]
    end

    subgraph GPU["GPU host"]
        BR[Starlab Brain<br/>local LLM · tools · audit log]
        NT[ntfy]
    end

    RX --> B
    S & W --> B
    B --> P
    B & S & P & W --> DB
    UI --> B
    BT & MESH --> BW
    YS --> W
    W -- RF log --> BW
    UI --> BW & SB
    BR <-- Tailscale --> B
    UI <--> BR
    BR --> NT
    B --> CAL[Google Calendar]
```

| Package | Role |
|---|---|
| `src/aobs/satellites` | Pass forecasting, readiness checks, outcome tracking |
| `src/aobs/scheduling` | Unified scheduler, capture, DSP, IQ health checks, SatDump processing, analysis, RF layout editor |
| `src/aobs/coordination` | Broker API, receiver leases, and the guard that clears receivers before passes |
| `src/aobs/calendar` | Idempotent Google Calendar rendering and sync |
| `src/aobs/hardware` | Receiver inventory (by serial, never by USB index) and antenna-switch access |
| `src/aobs/db` | SQLAlchemy Core schema (portable SQLite → PostgreSQL) |
| `src/aobs/web` | Web UI pages and the proxies to each watch's loopback API |
| `src/aobs/sats2m` · `sonde` · `piratewatch` · `sstvwatch` · `adsb` | The receiver watches |
| `src/aobs/rflog` · `rfobs` | RF log (rtl_433 through the broker) and the RF Devices inventory |
| `src/aobs/subghz` | Sub-GHz watch: receive-only YARD Stick One client, band monitor, burst log |
| `src/aobs/bluetoothwatch` · `worldwatch` · `stratolink` | Bluetooth Watch, World Watch gate, balloon tracking |
| `src/aobs/stations` · `node` | Field station enrollment and the `starlab-node` agent |
| `deploy/bluewatch` | BlueWatch sidecar: systemd sandbox, access gate, health checks |
| `deploy/shadowbroker` | ShadowBroker containers: pinned images, hardening, `check-world.sh` |
| `docs/brain` | Starlab Brain design, units, rollback and kill switch |

## Hardware

The original station, as of mid-December 2026:

| Receiver | Hardware | Antenna chain | Use |
|---|---|---|---|
| OBS-R01 | RTL-SDR | 1090 MHz ADS-B antenna | Aircraft Tracker (readsb), around the clock |
| OBS-R02 | RTL-SDR | Trivec Avant AV2055-3 → 230–297 MHz bandpass | Pirate Watch (UHF satcom) |
| OBS-R05 | Nooelec NESDR SMArt v5 | M2 2 m eggbeater → Nooelec LaNA | 2m Sats: passes plus APRS on 144.390 |
| OBS-R07 | RTL-SDR Blog V4 | M2 70 cm eggbeater → FM bandstop → Nooelec LaNA WB | ISS on 70 cm with SSTV; Sonde Watch between passes |
| OBS-R09 | RTL-SDR Blog V3 | Discone → Nooelec LaNA | RF log (rtl_433) feeding Bluetooth Watch and RF Devices |
| OBS-R10 | Airspy HF+ Discovery | HF antenna | SSTV Watch on HF |
| RX-01 | SDRplay RSP1B | Copper V-dipole → Uputronics 137.5 MHz preamp | Weather satellites (METEOR-M) |
| YARD Stick One | TI CC1111 (rfcat firmware) | — | Sub-GHz watch (not an IQ receiver) |
| hci0 / Ubertooth | Onboard Intel Bluetooth 5.3, Ubertooth One | — | Passive Bluetooth Watch |
| Mesh node | ESP32-S3 Meshtastic board | — | Bluetooth Watch Mesh page |

Receivers are identified by EEPROM serial, never by USB index. An externally powered hub with per-port power switching (uhubctl) lets Starlab and the brain power-cycle a receiver that drops off USB. Not every receiver needs to be plugged in at once; the broker validates every job against each receiver type's real limits (frequency range, legal sample rates, gain steps, bias tee) and rejects anything it can't honor instead of silently adjusting it.

## Getting started

**Requirements:** Ubuntu 24.04+, Debian 13 or 64-bit Raspberry Pi OS 13; Python 3.12+ with `python3-venv`. Receivers are optional (simulation mode works without any); install `rtl-sdr`, SoapySDR modules or SatDump for the hardware and decoding you want. The Starlab Brain, BlueWatch and World Watch are optional add-ons.

1. **Recommended: install [Tailscale](https://tailscale.com)** on the Starlab computer and on your laptop or phone (free for personal use). It gives Starlab a private HTTPS address you can open from anywhere, with no router changes:

   ```bash
   curl -fsSL https://tailscale.com/install.sh | sh && sudo tailscale up
   ```

2. **Install Starlab** on the computer the receivers are plugged into:

   ```bash
   git clone https://github.com/TommytheMonkey/starlab_observatory.git starlab && cd starlab
   sudo ./install.sh --udev
   ```

   It asks how you'll open the web page (from other computers on your network or over Tailscale, or only on this computer). If Tailscale is running, it also offers the HTTPS address.

3. **Open a sign-in link on your laptop.** The installer ends with one link per address, for example:

   ```
     Tailscale, HTTPS (recommended)  https://starlab.tail1234.ts.net/rf/login/…
     home network                    http://starlab.local:8751/rf/login/…
   ```

   The setup wizard opens: name and location, receivers, satellites, scheduling, and optional Google Calendar. Starlab answers only your private networks and Tailscale, and nothing records until you book a recording or enable a rule. For a new link later, run `starlab web-link` on that computer (or over SSH).

Full guides:

| Guide | |
|---|---|
| [Installation](docs/installation.md) | requirements, installer options, upgrading, uninstalling |
| [Opening Starlab from another computer](docs/remote-access.md) | Tailscale (recommended), home network, signing in, setting up SSH |
| [First-run setup](docs/first-run-setup.md) | the setup wizard step by step, simulation mode |
| [Receiver configuration](docs/receiver-configuration.md) | adding, identifying and verifying receivers |
| [Remote receivers](docs/remote-receivers.md) | receivers on other Linux computers over SSH |
| [Satellite scheduling](docs/satellite-scheduling.md) | passes, manual bookings, automatic rules |
| [Recordings and archive](docs/ARCHIVE.md) | outcomes, decoding, storage, retention |
| [Starlab Brain](docs/brain/README.md) | the AI agent: setup, approvals, kill switch, rollback |
| [Bluetooth Watch](docs/bluewatch/) | BlueWatch sidecar, passive scanning, mesh and RF log |
| [World Watch](docs/shadowbroker/) | ShadowBroker install, hardening and access |
| [2m Sats](docs/2m-sats.md) · [Sonde Watch](docs/sonde-watch.md) | 2 m amateur satellites; weather balloons |
| [Sub-GHz watch](docs/subghz.md) | YARD Stick One band monitor and burst log |
| [RF Devices](docs/rf-observatory.md) · [RF log](docs/rflog.md) | rtl_433 device inventory, privacy defaults, the RF log watch |
| [Aircraft Tracker](docs/aircraft-tracker.md) | ADS-B scope, always-on or on-demand receiver |
| [Stratolink balloon tracking](docs/stratolink/README.md) | Meshtastic trackers, SenseCAP M2 ground stations, Mission Control |
| [Google Calendar](docs/google-calendar.md) | publishing recordings to a calendar from the web page |
| [Backup and restore](docs/backup-and-restore.md) | backups, export/import, rolling back an upgrade (`deploy/release-snapshot.sh save · list · restore`) |
| [Troubleshooting](docs/troubleshooting.md) | error messages and what to do |

### The original station (developer setup)

This repository grew out of one station, which runs as `starlab.service` from a virtualenv built from a git checkout, with `config/observatory.toml` and the `aobs` command (see [OPERATIONS](docs/OPERATIONS.md), [RUNBOOK](docs/RUNBOOK.md) and the [release checklist](docs/release-checklist.md)):

```bash
python3 -m venv --system-site-packages .venv && .venv/bin/pip install -e .
aobs inventory                   # receivers, USB holders, antenna switch, leases (read-only)
aobs forecast                    # 72 h pass forecast with readiness
aobs broker                      # run the broker API
aobs schedule validate job.json  # dry-run a recording request
```

The original Slack bot has been retired in favor of the Starlab Brain's web chat.

## Documentation

| Doc | What's in it |
|---|---|
| [ARCHITECTURE](docs/ARCHITECTURE.md) | Principles, components, pass state machine, readiness checks |
| [SCHEDULER](docs/SCHEDULER.md) | Booking rules, priorities, hardware limits, job states, recorder migration |
| [ARCHIVE](docs/ARCHIVE.md) | Recordings page: outcomes, decoder profiles, storage, transfer and retention |
| [2m Sats](docs/2m-sats.md) · [Sonde Watch](docs/sonde-watch.md) · [Pirate Watch](docs/pirate-watch.md) · [SSTV Watch](docs/sstv-watch.md) · [Aircraft Tracker](docs/aircraft-tracker.md) | The receiver watches |
| [Sub-GHz watch](docs/subghz.md) · [RF Devices](docs/rf-observatory.md) | YARD Stick One monitor; the rtl_433 device inventory |
| [Starlab Brain](docs/brain/README.md) | Agent architecture, tools, approval gate, untrusted-RF rule |
| [RF_PATHS](docs/RF_PATHS.md) | The signal-path editor and what a save changes |
| [DISCOVERY_ENGINE](docs/DISCOVERY_ENGINE.md) | Design for background RF scanning and signal discovery |
| [OPERATIONS](docs/OPERATIONS.md) · [RUNBOOK](docs/RUNBOOK.md) | Install, recovery, and day-to-day operation |
| [RTL_SDR](docs/RTL_SDR.md) | Notes on RTL-SDR software and receiver health |

## Roadmap

- [x] Environment inventory and satellite operations (forecast, readiness, outcomes, calendar)
- [x] Unified scheduler and broker API
- [x] SatDump decoding, IQ health checks, and RF analysis
- [x] RF signal-path editor
- [x] Installer, first-run setup wizard, simulation mode, remote receiver hosts
- [x] Opening Starlab from any browser: home network, Tailscale HTTPS, sign-in links
- [x] Pirate Watch, SSTV Watch, ISS audio/APRS/SSTV, Stratolink balloon tracking
- [x] Starlab Brain: local model, web chat, approval gate, audit log, ntfy alerts
- [x] Bluetooth Watch (BlueWatch) with mesh and RF log
- [x] Sidebar UI, notification feed, logs viewer, release snapshots
- [x] Local ADS-B watch (readsb) and the Aircraft Tracker page
- [x] 2m Sats, Sonde Watch, Sub-GHz watch (YARD Stick One) and the RF Devices inventory
- [x] Field stations: enrollment, `starlab-node` agent, health and product sync
- [ ] World Watch: Starlab page, local-vs-public ADS-B cross-check, health alerts
- [ ] Brain: Claude Code jobs, add-a-receiver and diagnose-a-receiver skills
- [ ] Field station sessions (hydrogen line, GOES, Inmarsat, S-band hunts) and a NAS-backed capture archive
- [ ] GhostNet (HF JS8Call) reception
- [ ] Background RF discovery: scan profiles, adaptive noise floor, signal clustering, novelty scoring
- [ ] Rotator control (hamlib) with hard limits and manual arming

## Tests

```bash
.venv/bin/pip install pytest
.venv/bin/pytest
```

Over 1,200 tests cover the scheduler, broker, forecasting, readiness, DSP, IQ health, calendar sync, the setup wizard, the watches, integrations, web access and agent safety (including malicious-RF-content tests). `tests/install/container-test.sh` runs the installer end to end in a clean container.

## Third-party components

Starlab integrates, but does not include, these projects. Each keeps its own license:

- [BlueWatch](https://github.com/PolarPatch/BlueWatch) (MIT): run from a pinned, patched fork
- [ShadowBroker](https://github.com/BigBodyCobain/Shadowbroker) (AGPL-3.0): run as pinned container images with a hardened derived backend
- [SatDump](https://github.com/SatDump/SatDump), [radiosonde_auto_rx](https://github.com/projecthorus/radiosonde_auto_rx), [gr-satellites](https://github.com/daniestevez/gr-satellites), [readsb](https://github.com/wiedehopf/readsb), [Direwolf](https://github.com/wb2osz/direwolf), [rfcat](https://github.com/atlas0fd00m/rfcat), [rtl_433](https://github.com/merbanan/rtl_433), [Meshtastic](https://meshtastic.org), [Whisper](https://github.com/openai/whisper), [ntfy](https://ntfy.sh)

## License

Starlab Observatory is released under the [MIT License](LICENSE).
