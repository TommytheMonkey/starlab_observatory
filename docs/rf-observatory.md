# RF observatory: BlueWatch's RF log as a device inventory (2026-12-06)

The RF log watch (`aobs.rflog`, docs/rflog.md) runs rtl_433 on OBS-R09 and serves its output on 127.0.0.1:5051.
BlueWatch reads that feed into its chronological RF log. The RF observatory (`aobs.rfobs`) is a second reader of the
same feed. It turns the decodes into a persistent device inventory with classification, a protocol library,
telemetry charts, packet-derived spectrum analytics, discoveries and receiver health. Everything shows on Starlab's
**Watches › RF devices** page (`/watches/rf/<tab>`).

    OBS-R09 -> starlab-rf-log (lease, rtl_433) -> 127.0.0.1:5051 -+-> BlueWatch (RF log, unchanged)
                                                                 +-> starlab-rf-observatory -> observatory.sqlite3
                                                                         127.0.0.1:8760 <- Starlab /v1/rfobs/* <- page

## Audit: what existed and what was lost

- **Ingestion.** BlueWatch's fork (`bluewatch/rtl433.py`) parses each JSON line. It keys devices
  `RF:<model>:<id|ERTSerialNumber|channel>`, keeps `raw`, and stores it in its own `rf_log` table, its device table,
  its "day ring" and, for weather stations, readings. Decodes without an id or channel are dropped.
- **Why SCMplus shows frequency and modulation but no consumption.** The fields are in rtl_433's output: SCMplus
  decodes carry `consumption`, `tamper`, `endpoint_type`, `endpoint_id`, `protocol_id` and `crc`.
  - They are **removed on ingestion**: the fork's `meter_safe()` keeps only `METER_KEEP_KEYS` for every meter model
    (`scmplus`, `ert-scm`, `idm`, …).
  - It was written on purpose (consumption shows when a home is in use), not by accident.
  - The frontend shows what is stored. BlueWatch's `/api/rf-log` returns `{"model": "SCMplus", "id": …, "mod",
    "freq", "rssi", "snr", "noise"}` and nothing else.
  - The observatory keeps the same rule for other people's meters, but keeps consumption for meters you mark
    **yours** or **authorized**. It also labels the removal in the packet (`"_redacted": ["consumption"]`), so it
    is never a silent loss.
  - BlueWatch itself is unchanged.
- **Discarded by the old pipeline:** decodes without an identifier. The observatory groups them per protocol as one
  "unidentified" device.

## Identity and deduplication

`normalize.identity()` decides identity, with a confidence level:

| Confidence | Key | Meaning |
|---|---|---|
| `id` | `model:id[:channel]` | The protocol carries an id. Strong, not proof: many sensors pick a new random id when their batteries are changed, and short ids collide. |
| `channel` | `model:chN` | Every sensor of that protocol on that channel is one "device". |
| `none` | `model:?` | No identifier: one bucket per protocol. |

- **Repeats.** rtl_433 prints each copy of a burst. Decodes of one identity within `repeat_window_s` (2 s) count as
  packets but are one *transmission*.
- **Interval.** The median of the last 30 gaps between transmissions. It is as heard, so the hop plan (60 s cycle)
  can stretch it.
- **Collisions.** Two decodes of one identity within 2 s whose slow readings disagree (temperature by > 1.5 °C,
  humidity by > 4 %, pressure by > 10 kPa) count as a collision. They raise an "unusual" discovery.

## Classification and the protocol library (`registry.py`)

- **Protocol vs product.** The protocol is a fact (rtl_433's `model`). The product is not:
  - a device shows *candidate* products only;
  - it shows a manufacturer only for single-vendor protocols, labelled "from the protocol, not confirmed";
  - for example, `Abarth-124Spider` is a Schrader-family TPMS sensor and does not mean an Abarth.
- **Curated entries** (`PROTOCOLS`) cover what is heard here (Acurite-606TX, SCMplus, ERT-SCM, Abarth-124Spider,
  UniFan-24V) plus common US families: weather/thermo, TPMS, meters, security, remotes, soil, tank. Each entry has
  a description, products, frequency, modulation, fields with meanings, the rtl_433 `-R` numbers and the source
  file.
- **The authoritative list.** `data/rtl433_decoders.json` is `rtl_433 -R help` from the installed rtl_433 25.12:
  284 decoders.
  - A model with no curated entry is matched to a decoder by name and marked **uncertain**.
  - A test checks that every curated `-R` number exists in that list.
- **Categories.** Weather station, temperature/humidity, utility meter, automotive/TPMS, household appliance,
  remote control, security, environmental, irrigation/agricultural, industrial, LoRa/IoT, unknown.
  - The order is: the curated entry, then telemetry fields, then words in the name.
  - You can override it per device.

## Privacy defaults

- **Third-party devices.** The inventory keeps the device (counts, levels, latest reading) and the raw packets for
  `packets_days_other` (2 days).
  - No telemetry history and no per-device activity timeline.
  - Meter consumption is removed.
  - Devices not heard for 90 days are removed, unless named, noted, monitored or marked.
- **Third-party vehicles (TPMS, key fobs).** Forgotten 24 h after they were last heard. No "new device" discovery
  for them. This avoids a "when was that car here" history.
- **Your or authorized devices** (set on the device page) get:
  - packets kept for a year;
  - charted telemetry (backfilled from the packets still kept);
  - meter readings;
  - battery and silence alerts.

  Unmarking deletes that history.
- **Exports** (CSV/JSON) include only your or authorized devices. Text cells are protected against spreadsheet
  formulas.
- **Aggregates.** Hourly, with no identities: what analytics reads for long ranges.
- **Never done:** RSSI is never shown as distance or location. Nothing transmits, replays or decodes rolling codes.
  Nothing tries to find owners or addresses.
- **Deletion controls** (Receiver health and device pages): forget a device and everything about it; delete
  third-party packets now; delete all packets.

## Discoveries (`discovery.py`)

Each is made once:
- new protocol;
- new device (not for third-party vehicles);
- first decode in a band;
- new frequency (1 MHz, skipped for hopping meters);
- new modulation;
- unusual behaviour (off its usual frequency by > 0.25 MHz, changed modulation, sending at < 25 % of its interval,
  or a collision), once per device per day.

Conditions that end are resolved when they clear and can recur:
- low battery (yours, authorized or monitored);
- a monitored device silent longer than its limit (4× interval, at least 15 min, or set per device);
- a receiver feed down for 10 min;
- a running receiver with no decodes for 6 h.

Acknowledge or dismiss in the timeline. Dismissed and acknowledged events are pruned after 180 days.

## Spectrum: what is measured and what isn't

The Spectrum tab says it at the top:
- **Packet-derived.** Frequency histograms, heatmaps, protocol/modulation distributions, hour/day patterns and
  level histograms count *decoded packets* at the frequency rtl_433 reported. Undecoded signals, and bands the
  receiver wasn't tuned to, don't appear.
- **Measured.** The **noise floor**: rtl_433's own `-M noise` estimate at each tuned frequency, stored as 5-minute
  averages per receiver and frequency.

Bands are configurable (`[[rfobs.bands]]`); the defaults are 315, 345, 390, 433, 868 and 915 MHz.

## Receivers and scheduling

- **No radio here.** The observatory opens no radio and holds no lease. Its unit has `PrivateDevices=true` and
  loopback-only networking. The RF log watch owns R09 through the broker's ad-hoc lease, which booked passes always
  win (docs/rflog.md).
- **Hardware details.** Each observation records the receiver. Its hardware (model from config, hostname, antenna,
  gain, sample rate, hop plan, decoder flags, lease state) comes from the feed's hello line and the watch's
  `status.json`. This change adds `sample_rate` to that file.
- **More receivers.** Add another `[[rfobs.feeds]]` entry: another `aobs.rflog`-style feed on loopback.
- **Real-time.** The page polls: the Live tab every 3 s for new packets after the last id, and the other tabs every
  15-30 s. There is no push channel, matching Starlab's other pages.

## Retention and size

All settings live in `~/.config/starlab/rfobs.toml` (example: deploy/rflog/rfobs.toml).

| What | Kept |
|---|---|
| Packets of third-party devices | `packets_days_other` (2) |
| Packets of yours / authorized | `packets_days_owned` (365) |
| Telemetry | `telemetry_days` (365) |
| Hourly aggregates | `hourly_days` (400) |
| Handled discoveries | 180 days |
| Third-party vehicles | `ephemeral_hours` (24) |

- **Size cap.** Above `max_db_mb` (2 GB), third-party packets older than 6 h are removed first.
- **Speed** (60,000 synthetic decodes): ingest about 0.1 ms per decode; every view under 15 ms; prune about 80 ms;
  about 24 MB of RAM. The unit caps memory at 384 MB and CPU at 50 %.
- **Schema.** Versioned with `PRAGMA user_version` (store.py `SCHEMA_VERSION`, one step per version). The store
  refuses a newer database.

## Install

    sudo deploy/upgrade-from-head.sh --ref feature/rf-observatory     # Starlab with aobs.rfobs (restarts Starlab)
    sudo deploy/rflog/setup-rfobs.sh --backfill                       # unit + config; --backfill loads BlueWatch's last 1000 decodes once

- `python -m aobs.rfobs status | prune | backfill FILE`: run as tommy, with `RFOBS_CONFIG`.
- `--remove` stops the observatory and removes its unit, but keeps the config and database.
- The RF log watch picks up `sample_rate` in its status at its next restart (the upgrade restarts nothing but
  Starlab). Until then the page shows "–".

## Limits and what needs hardware

- **One dongle hears one band at a time** (hop plan 433.92/315/433.92/915).
  - 345 MHz (Honeywell 5800 security) and 390 MHz (garage remotes) are never tuned, so they stay empty.
  - 868 MHz is not used in the US.
  - Catching those, or every key-fob press, needs another receiver and feed.
- **915 MHz:** 1 MS/s covers 914.5-915.5 MHz only. Meters hop across 902-928 MHz, so most meter packets are missed
  (docs/rflog.md).
- **Product identification** is never confirmed automatically, only by the user naming a device.
- **Interval** is as heard, through the hop cycle.
- **Charts are drawn by the page itself** (SVG): no chart library, nothing from a CDN.
