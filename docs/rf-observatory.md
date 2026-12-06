# RF observatory: BlueWatch's RF log as a device inventory (2026-12-06)

See also docs/r09-investigation-2026-12-06.md (why R09 decodes so little) and docs/rf-coverage-plan.md (more
bands, more receivers).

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

## Receiver health (`health.py`)

A running process is not a healthy receiver. The Receiver health tab checks each link on its own:

| Check | OK when | Source |
|---|---|---|
| Service | the RF log watch is running rtl_433 and its status.json is under `status_stale_s` (120 s) old | status.json `state`, `at` |
| SDR | rtl_433 is running and no USB error was seen in the last 10 min | status.json `rtl433_pid`; librtlsdr/libusb lines in the feed |
| Receiver lease | the watch holds the broker lease and it hasn't expired | status.json `lease_held`, `lease_expires` |
| Samples | rtl_433's "Auto Level" lines arrive (under `samples_stale_s`, 90 s) | feed |
| Hopping | a "Tuned to" line at least every 3 hops (or 60 s) | feed |
| Decoder | rtl_433 uses at least `decoder_min_cpu_pct` (0.2 %) CPU | /proc/PID/stat |
| Decodes | silence is shorter than `quiet_factor` (5) expected gaps at this receiver's own 7-day rate, overall and per band | hourly table, noise buckets as receiving time |
| Noise floor | within `noise_rise_db`/`noise_fall_db` (6 dB) of its 7-day median at the same frequency **and gain**; under `noise_overload_db` (-12 dBFS) | noise table |
| Ingestion | the observatory's feed connection delivers lines | feed |

- **Quiet bands.** The decode baseline is the receiver's own rate, so R09's few meters a day don't alarm. A band
  is watched on its own only if it usually decodes `band_min_per_day` (4) a day. Without 24 h of receiving
  history the fixed `quiet_alert_h` (6 h) applies.
- **Gain.** Each noise reading is stored with the tuner gain it was taken at, and the baseline uses only readings
  at the current gain. A gain change starts a new baseline (3 h of readings, `noise_min_buckets`), so it never
  raises an alarm.
- **Alerts.** A check at warn or bad opens one discovery and resolves it when the check is OK again. Kinds:
  `quiet`, `noise_floor`, `samples_stalled`, `decoder_stalled`, `usb_error`, `not_hopping`, `lease_lost`,
  `watch_error`, `feed_stalled`. Nothing is checked or alerted while the watch is off (an idle or unplugged
  receiver is normal).
- **USB errors.** The RF log now sends rtl_433's stderr into the feed as well, which is where librtlsdr prints
  them. BlueWatch ignores non-JSON lines.

## Environmental sensors (Telemetry tab, `GET /v1/rfobs/environment`)

- **A card per sensor, from its fields, not its model.** Any device whose last decode has a numeric environmental key
  (`registry.ENV_PATTERNS`: temperature, humidity, dew point, soil moisture, rain total and rate, wind speed and
  direction, barometric pressure, light, UV, PM2.5/PM10, CO₂, lightning, depth) gets one. A new protocol with these
  keys appears with no code change. Vehicles (`ephemeral_categories`) never get a card, even with a temperature.
- **Every card:** the latest readings (the first one large), battery (`battery_ok`, or `battery_V`), name and
  channel, last received, RSSI/SNR, usual interval, and **current** or **stale**. Stale = no transmission for
  `env_stale_factor` (3) × its usual interval, at least `env_stale_min_s` (15 min); `env_stale_default_s` (1 h)
  while the interval is unknown.
- **Only sensors marked yours or authorized** also get history: the last 24 h, today's min/max/average and 7- or
  30-day daily min/average/max (rain totals: each day's increase), in the browser's local days. It is computed
  from the `telemetry` table, which holds owned/authorized devices only (`telemetry_days`). Nothing new is stored,
  and other people's sensors show only what the device page already showed: the latest decode.
- **Units:** storage keeps rtl_433's units; the page converts. **Imperial is the default.** The Metric/Imperial
  choice is saved in the browser (`starlab.rf.units`) only when clicked. The old key `starlab.units` is ignored: the
  old page wrote "metric" to it on every load, so it never recorded a choice. Export files keep rtl_433's units.

## Long-term record (`climate.py`)

Daily statistics with no device identities. They are kept for years (`climate_days = 0`, the default, means
forever), independently of the inventory, packet retention, purges and "Forget".

- **`climate_activity`.** Day × band × category × protocol × modulation: packets, transmissions, distinct
  devices, mean and peak level.
- **`climate_diversity`.** Protocols and categories per band per day.
- **`climate_hourly`.** Band-level hour series.
- **`climate_noise`.** The daily noise floor per frequency and gain: mean, p10/p50/p90, min/max.
- **`climate_receiver`.** Per day: minutes receiving, decodes, protocols, median SNR, and the 5th-percentile
  decoded level (a sensitivity trend).
- **`protocols`.** The catalog of every protocol ever heard, with first and last time heard (protocol-level,
  never pruned).

How third-party activity stays out:
- **No identifiers.** No id, key, channel or reading is copied.
- **Rare protocols.** A protocol heard from fewer than `climate_k` (3) third-party devices in a day is folded
  into "(rare)" in its band and category, and its device count is left empty. One neighbour's car or meter can't
  be followed day by day.
- **Hourly series.** Vehicles, remotes and security sensors (`climate_hourly_exclude`) are left out of it.
- **Roll-up timing.** A day is rolled up once, after it ends (UTC), before that night's retention prune. The
  per-day device ids it counts (`day_seen`) are then deleted.
- **Days before schema 2** have no distinct-device counts, so they are recorded entirely as "(rare)".

The Spectrum tab's **Long-term record** panel charts it: transmissions per band, protocol diversity, daily noise
floor, weakest decoded level, median SNR, hours receiving, modulation and category, hour of day, by month.
API: `GET /v1/rfobs/climate?range=`.

## Retention and size

All settings live in `~/.config/starlab/rfobs.toml` (example: deploy/rflog/rfobs.toml).

| What | Kept |
|---|---|
| Packets of third-party devices | `packets_days_other` (2) |
| Packets of yours / authorized | `packets_days_owned` (365) |
| Telemetry | `telemetry_days` (365) |
| Hourly aggregates | `hourly_days` (400) |
| Long-term record (no identities) | `climate_days` (0 = forever) |
| Handled discoveries | 180 days |
| Third-party vehicles | `ephemeral_hours` (24) |

- **Size cap.** Above `max_db_mb` (2 GB), third-party packets older than 6 h are removed first.
- **Speed** (60,000 synthetic decodes): ingest about 0.1 ms per decode; every view under 15 ms; prune about 80 ms;
  about 24 MB of RAM. The unit caps memory at 384 MB and CPU at 50 %.
- **Schema.** Versioned with `PRAGMA user_version` (store.py `SCHEMA_VERSION`, one step per version). The store
  refuses a newer database.
  - 1 → 2 only adds tables, and nullable or defaulted columns (`ALTER TABLE ADD COLUMN`). It changes no existing
    rows, so schema-1 code can still read the file.
  - It was tested on this morning's real schema-1 scratch database: 40 packets and 12 noise rows kept.

## Install

    sudo deploy/upgrade-from-head.sh --ref feature/rf-observatory     # Starlab with aobs.rfobs (restarts Starlab)
    sudo deploy/rflog/setup-rfobs.sh --backfill                       # unit + config; --backfill loads BlueWatch's last 1000 decodes once

- `python -m aobs.rfobs status | prune | backfill FILE`: run as tommy, with `RFOBS_CONFIG`.
- `deploy/rflog/check-rfobs.sh [--since ISO] [--wait 90]` (as tommy, read-only) checks:
  - units and the installed Starlab version;
  - the database schema and rows, and that lines and noise readings keep growing;
  - every dashboard API, and receiver health link by link;
  - that BlueWatch still reads the feed;
  - that no scheduled recording since `--since` failed.

### Deploying (2026-12-06 runbook)

1. **Pick a window.** No reservation may start within 20 minutes. `upgrade-from-head.sh` waits for, and
   enforces, a quiet moment itself, and refuses while a capture runs.
2. **Back up** what tommy can't read:
   `sudo tar czf ~/starlab-backups/2026-12-06-rf-observatory/root.tgz /etc/starlab /var/lib/bluewatch`.
   - `install.sh --upgrade` makes its own `starlab db backup` first.
   - tommy's config, the RF log's control and status files, and BlueWatch's RF log export are already in
     `~/starlab-backups/2026-12-06-rf-observatory/`.
3. `sudo ~/starlab-rfobs/deploy/upgrade-from-head.sh --ref feature/rf-observatory` restarts Starlab only. Starlab's
   database schema is unchanged by these commits.
   - **R09 is off the air for about 75 s.** Restarting Starlab drops the broker's leases; the RF log's next renewal
     gets 404, it gives R09 up and takes a new lease after `retry_lease_s` (60 s). Seen 2026-12-06: Starlab up
     19:51:39Z, R09 given up 19:51:44, decoding again 19:52:56. Nothing to do; `check-rfobs.sh` run inside that
     minute shows the watch "waiting".
4. `sudo ~/starlab-rfobs/deploy/rflog/setup-rfobs.sh --backfill` installs the unit and config, loads BlueWatch's
   last 1000 decodes once, and starts the observatory.
5. `sudo systemctl restart starlab-rf-log` restarts only the RF log (R09). R09 has no scheduled jobs, and the
   RF log re-leases it. This picks up rtl_433's stderr in the feed, `sample_rate` in its status and 5b71ccf's gain
   rule. BlueWatch reconnects to the feed on its own.
6. Verify:
   - `deploy/rflog/check-rfobs.sh --since <the time of step 3>`;
   - `sudo systemctl restart starlab-rf-observatory`, then check again (the database persists);
   - open each tab of `/watches/rf`.

### Rollback

- **The observatory alone:**
  - `sudo deploy/rflog/setup-rfobs.sh --remove` stops it and removes its unit. The config and
    `/data/archive/rf-log/observatory.sqlite3` stay.
  - Nothing else depends on it; the sidebar entry hides itself when the unit is gone (`/v1/rfobs` answers 404).
- **Starlab back to 0.1.0+a33226e:** `upgrade-from-head.sh` only moves forward, so install the old commit
  directly from a clean checkout:
  `git -C ~/starlab-dev worktree add --detach /tmp/sl-a33226e a33226e && sudo bash /tmp/sl-a33226e/install.sh --upgrade --yes`,
  then `sudo systemctl restart starlab-rf-log` (not rehearsed; install.sh has no downgrade guard).
  - No Starlab data migrates either way.
  - The observatory's database is its own file, and schema-1 code refuses only a *newer* schema. So after a
    rollback, remove the observatory too (above).
- **BlueWatch** is not changed by any of this.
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
