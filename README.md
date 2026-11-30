<p align="center"><img src="docs/starlab_observatory_logo.png" alt="Starlab Observatory" width="420"></p>

**An autonomous, receive-only home radio observatory.** Starlab schedules and records weather-satellite passes, shares a handful of SDR receivers between automatic and manual work without collisions, decodes and analyzes what it captures.

It runs on a single Linux box with a small fleet of RTL-SDR and SDRplay receivers, a few purpose-built antennas, and a network-controlled antenna switch.

> **Status:** beta (recommended version 0.9.0b1). Installable on Ubuntu, Debian and Raspberry Pi OS with one installer, a first-run setup wizard, and a simulation mode for trying it without any receiver. What is and isn't tested: **[release readiness](docs/release-readiness.md)**.

---

 ## 🛰️  Update — November 2026
  >
  > Starlab now listens for much more than weather satellites:
  >
  > - **🏴 Pirate Watch:** Around-the-clock monitoring of the UHF military satcom downlink band (243–270 MHz). It learns the noise floor and steady carriers, catches intermittent voice bursts, records
  each one as audio, and transcribes it with Whisper on the local GPU. Includes a live waterfall, heat map and clip library, plus an alert in the notification feed if the receiver drops off USB. →
  [docs](docs/pirate-watch.md)
  > - **🖼️  SSTV Watch:** Listens on the HF SSTV calling frequencies (20/15/10 m by day, 40/80 m at night) with an Airspy HF+. It detects transmissions, decodes and quality-scores each image, keeps the
  audio and IQ, and posts good images to a gallery and to the notification feed. ISS SSTV images join the same gallery. → [docs](docs/sstv-watch.md)
  > - **🎧 ISS audio and APRS:** ISS passes now produce Doppler-corrected, listenable FM audio for every channel, playable right from the Recordings page. APRS packets are decoded into a packet viewer
  with parsed fields, a map of reported positions, and click-to-play audio for each packet. → [docs](docs/ARCHIVE.md)
  > - **🎈 Stratolink balloon tracking (new):** Tracks high-altitude balloons carrying Meshtastic LoRa trackers through SenseCAP M2 gateways running custom receive-only firmware. Mission Control has a
  live map (street, terrain and satellite), altitude and signal charts, a live packet console, multi-station reception, ground-station status, flight recording with CSV/GeoJSON/KML export, and tools for
  provisioning new trackers and ground stations. Coming next, now in testing: a full mission lifecycle with automatic launch, burst and landing detection, a T+ mission clock, an event timeline, and
  optional wind-forecast landing predictions. → [docs](docs/stratolink/README.md)
  >
  > Every one of these runs alongside the satellite scheduler without getting in its way: receivers are borrowed through the broker, and scheduled recordings always come first. Starlab remains
  **receive-only**.



## What it does

- **Satellite operations.** Builds a rolling 72-hour forecast of METEOR-M weather-satellite passes, checks each pass against ten readiness checks (receiver present, antenna covers the band, enough disk, no conflicting process holding the dongle, fresh orbital data, and more), and tracks every pass through a state machine: `SCHEDULED → READY → RECORDING → RECORDED → DECODED`, or `FAILED` / `MISSED` with a recorded reason.
- **One scheduler for every receiver.** A broker service is the single reservation authority for all SDRs. Automatic passes, manual jobs, and windows from older recorders live in one table, locked per physical device serial. Booking is transactional, so two requests can never double-book a receiver.
- **Sensible priorities.** Satellite passes beat manual use, which beats background discovery. A manual job can preempt an automatic pass (and the pass is restored if the job is cancelled), but nothing ever interrupts a recording that's already running.
- **Decoding and analysis.** Recordings can be sent through SatDump, with the broker's own DSP stage shifting and decimating off-center signals first. Analysis tools produce waterfalls, noise-floor and clipping reports, and side-by-side comparisons of the same pass captured on different receivers.
- **Google Calendar sync.** Every planned recording appears on a shared calendar, set up from the web page (upload a key, test, turn on). Event IDs are deterministic, so a lost database never creates duplicate events, and passes that drop out of the forecast are flagged rather than left looking healthy.
- **Notifications.** Bookings, recordings, failures and health changes go into a notification feed (`GET /v1/notifications`). On the original station a separate system, the Starlab Brain, sends urgent ones to a phone and adds a chat drawer to the web page.
- **Use it from any browser.** Starlab runs on the box next to the radios; you use it from your laptop or phone, at home or, with Tailscale, from anywhere over HTTPS.
- **RF signal-path editor.** A drag-and-drop web page models how antennas, filters, amplifiers, the antenna switch, and receivers are actually wired. The scheduler validates jobs against that layout, and every save is versioned.

## The web page

A sidebar on the left groups the pages: **Observe** (Recordings, Scheduler, Archive (soon)), **Hardware** (Receivers, Antennas & chains, Stations (soon)), **Watches** (Pirate Watch, SSTV, Stratolink) and **System** (Settings, Logs). Each tab has its own address, such as `/observe/scheduler/calendar` or `/system/settings/storage`, so you can bookmark it. The page opens on `/hardware/antennas/signal-paths`; old `/rf` links still work.

**System › Logs** shows service logs: Starlab's `starlab*.service` units from the journal, plus the Starlab Brain's units on monkeybrain. It is read-only, with filters, live follow and an **Ask the brain** button on each line.

## Design principles

1. **Fail closed.** If schedule data is missing or stale, background work releases the receivers and readiness reports a warning instead of "ready."
2. **Never claim what wasn't verified.** A pass is only `RECORDED` with full-size files and ≥ 90% window coverage, and only `DECODED` when a decoder produces real image content. Every state change is logged with its reason, so any missed recording can be explained after the fact.
3. **Local first.** Everything works with no internet connection. SQLite on local NVMe is the operational store.
4. **Hands off what already works.** Existing recorder services are integrated read-only and migrated receiver by receiver (`legacy → shadow → broker`), with a side-by-side shadow comparison before anything is switched over.
5. **Receive only.** There is no transmit path anywhere in the system.

## Architecture

```mermaid
flowchart LR
    subgraph RF["RF hardware"]
        A1[QFH / V-dipole<br/>137 MHz] --> R1[RTL-SDR R01]
        A1b[QFH] --> R4[SDRplay RSP1B]
        A2[Discone + LNA] --> R2[RTL-SDR R02]
        SW[8-port antenna switch] --> R5[RTL-SDR R05<br/>+ ADS-B]
    end

    subgraph OBS["observatory host"]
        B[Broker API<br/>scheduler + leases]
        S[Satops<br/>forecast · readiness · outcomes]
        P[Processing<br/>DSP · SatDump · analysis]
        DB[(SQLite)]
        UI[RF path editor]
    end

    R1 & R2 & R4 & R5 --> B
    S --> B
    B --> P
    B & S & P --> DB
    UI --> B
    B --> CAL[Google Calendar]
    BRAIN[Starlab Brain<br/>phone alerts · chat] <--> B
```

| Package | Role |
|---|---|
| `src/aobs/satellites` | Pass forecasting, readiness checks, outcome tracking |
| `src/aobs/scheduling` | Unified scheduler, capture, DSP, IQ health checks, SatDump processing, analysis, RF layout editor |
| `src/aobs/coordination` | Broker API, receiver leases, and the guard that clears receivers before passes |
| `src/aobs/calendar` | Idempotent Google Calendar rendering and sync |
| `src/aobs/hardware` | RTL-SDR inventory (by serial, never by USB index) and antenna-switch access |
| `src/aobs/db` | SQLAlchemy Core schema (portable SQLite → PostgreSQL) |
| `agent/obsagent` | Retired Slack bot (the Starlab Brain chat replaced it); kept for reference |

## Hardware

| Receiver | Hardware | Typical use |
|---|---|---|
| OBS-R01 | RTL-SDR (R820T) | METEOR passes on a 137 MHz V-dipole with a SAW-filtered LNA |
| OBS-R02 | RTL-SDR (R820T) | Wideband work on a discone with an external LNA |
| OBS-R05 | Nooelec NESDR SMArt v5 | ADS-B aircraft tracking, plus on-demand use through the antenna switch |
| RSP1B | SDRplay RSP1B | METEOR passes on a Diamond QFH antenna |

The broker validates every job against each receiver type's real limits (frequency range, legal sample rates, gain steps, bias tee) and rejects anything it can't honor instead of silently adjusting it.

## Getting started

**Requirements:** Ubuntu 24.04+, Debian 13 or 64-bit Raspberry Pi OS 13; Python 3.12+ with `python3-venv`. Receivers
are optional (simulation mode works without any); install `rtl-sdr`, SoapySDR modules or SatDump for the hardware and
decoding you want.

1. **Recommended: install [Tailscale](https://tailscale.com)** on the Starlab computer and on your laptop or phone
   (free for personal use). It gives Starlab a private HTTPS address you can open from anywhere, with no router
   changes:

   ```bash
   curl -fsSL https://tailscale.com/install.sh | sh && sudo tailscale up
   ```

2. **Install Starlab** on the computer the receivers are plugged into:

   ```bash
   git clone https://github.com/TommytheMonkey/starlab_observatory.git starlab && cd starlab
   sudo ./install.sh --udev
   ```

   It asks how you'll open the web page (from other computers on your network or over Tailscale, or only on this
   computer). If Tailscale is running, it also offers the HTTPS address.

3. **Open a sign-in link on your laptop.** The installer ends with one link per address, for example:

   ```
     Tailscale, HTTPS (recommended)  https://starlab.tail1234.ts.net/rf/login/…
     home network                    http://starlab.local:8751/rf/login/…
   ```

   The setup wizard opens: name and location, receivers, satellites, scheduling, and optional Google
   Calendar. Starlab answers only your private networks and Tailscale, and nothing records until you book a
   recording or enable a rule. For a new link later, run `starlab web-link` on that computer (or over SSH).

Full guides:

| Guide | |
|---|---|
| [Installation](docs/installation.md) | requirements, installer options, upgrading, uninstalling |
| [Opening Starlab from another computer](docs/remote-access.md) | Tailscale (recommended), home network, signing in, setting up SSH |
| [Stratolink balloon tracking](docs/stratolink/README.md) | Meshtastic trackers, SenseCAP M2 ground stations, Mission Control |
| [First-run setup](docs/first-run-setup.md) | the setup wizard step by step, simulation mode |
| [Receiver configuration](docs/receiver-configuration.md) | adding, identifying and verifying receivers |
| [Remote receivers](docs/remote-receivers.md) | receivers on other Linux computers over SSH |
| [Satellite scheduling](docs/satellite-scheduling.md) | passes, manual bookings, automatic rules |
| [Recordings and archive](docs/ARCHIVE.md) | outcomes, decoding, storage, retention |
| [Google Calendar](docs/google-calendar.md) | publishing recordings to a calendar from the web page |
| [Backup and restore](docs/backup-and-restore.md) | backups, export/import, rolling back an upgrade |
| [Troubleshooting](docs/troubleshooting.md) | error messages and what to do |

### The original station (developer setup)

This repository grew out of one station, which still runs from a git checkout with `config/observatory.toml` and the
`aobs` command (see [OPERATIONS](docs/OPERATIONS.md), [RUNBOOK](docs/RUNBOOK.md) and the
[release checklist](docs/release-checklist.md)):

```bash
python3 -m venv --system-site-packages .venv && .venv/bin/pip install -e .
aobs inventory                   # receivers, USB holders, antenna switch, leases (read-only)
aobs forecast                    # 72 h pass forecast with readiness
aobs broker                      # run the broker API
aobs schedule validate job.json  # dry-run a recording request
```

**Retired:** its Slack bot (`agent/`) offered `/radio-*` commands and plain-English questions. The Starlab Brain chat
replaced it; [COMMANDS](docs/COMMANDS.md) is kept for reference.

## Documentation

| Doc | What's in it |
|---|---|
| [ARCHITECTURE](docs/ARCHITECTURE.md) | Principles, components, pass state machine, readiness checks |
| [SCHEDULER](docs/SCHEDULER.md) | Booking rules, priorities, hardware limits, job states, recorder migration |
| [COMMANDS](docs/COMMANDS.md) | Retired Slack bot command reference (historical) and decoding details |
| [ARCHIVE](docs/ARCHIVE.md) | Recordings page: outcomes, decoder profiles, storage, transfer and retention |
| [RF_PATHS](docs/RF_PATHS.md) | The signal-path editor and what a save changes |
| [DISCOVERY_ENGINE](docs/DISCOVERY_ENGINE.md) | Design for background RF scanning and signal discovery |
| [OPERATIONS](docs/OPERATIONS.md) · [RUNBOOK](docs/RUNBOOK.md) | Install, recovery, and day-to-day operation |
| [RTL_SDR](docs/RTL_SDR.md) | Notes on RTL-SDR software and receiver health |

## Roadmap

- [x] Environment inventory and satellite operations (forecast, readiness, outcomes, calendar)
- [x] Unified scheduler and broker API (the Slack agent that came with it is retired)
- [x] SatDump decoding, IQ health checks, and RF analysis
- [x] RF signal-path editor
- [x] Installer, first-run setup wizard, simulation mode, remote receiver hosts
- [x] Opening Starlab from any browser: home network, Tailscale HTTPS, sign-in links
- [ ] Background RF discovery: scan profiles, adaptive noise floor, signal clustering, novelty scoring
- [ ] Offloading classification and decoding to a GPU machine over Tailscale
- [ ] Rotator control and automatic recording for SoapySDR receivers

## Tests

```bash
.venv/bin/pip install pytest
.venv/bin/pytest
```

About 530 tests cover the scheduler, broker, forecasting, readiness, DSP, IQ health, calendar sync, the setup wizard,
integrations and web access. `tests/install/container-test.sh` runs the installer end to end
in a clean container.

## License

Starlab Observatory is released under the [MIT License](LICENSE).
