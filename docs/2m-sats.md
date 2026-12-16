# 2m Sats (Watches › 2m Sats)

The 2 m amateur satellites on **OBS-R05**: M2 eggbeater 135-150 MHz (attic) › Nooelec LaNA (own USB power) › NESDR
SMArt v5, hub 3-8.4 port 2. Bias tee **off**, always. Receive only. Code: `src/aobs/sats2m/`; unit
`starlab-sats2m.service` (as tommy); API `127.0.0.1:8766/v1/sats2m` (broker token), and in Starlab's UI through
`web/sats2m_proxy.py`.

## What it does

* **Passes, through Starlab's scheduler.** Every 10 min the watch predicts each target's passes from Starlab's own
  orbital elements and books the wanted ones that start within 12 h as ordinary R05 recordings
  (`POST /v1/scheduler/manual`): 25.4 dB, 288 kS/s cu8, IQ kept, the target's catalog downlinks. Starlab then does
  what it does for any recording: SSTV and APRS decoding for downlinks with those pipelines, FM audio per channel
  **with the Doppler curve** (`fmaudio`), waterfall and spectrum. The watch never tunes during a pass: Doppler is
  corrected afterwards from the predicted curve (the scheduler has no live tracking).
* **After each pass** it reads Starlab's results into its own archive (APRS packets, SSTV images, audio tracks) and,
  for AO-73, shifts the IQ along the Doppler curve to 48 kS/s baseband and runs **gr-satellites** on it (FUNcube
  telemetry). SSTV images also land in the SSTV gallery (its `iss_import`, now labelled by satellite).
* **Between passes** it leases R05 (yielding) for `rtl_fm 144.390 MHz | direwolf`: APRS heard locally. It won't take
  R05 within 5 min of a booking and lets it go 2 min before one; your own bookings on R05 always win.

| Target | Downlinks (MHz) | Books | Then |
|---|---|---|---|
| ISS | 145.800 FM voice/SSTV | max ≥ 15°, **inside an announced window** | SSTV decode, FM audio |
| AO-73 | 145.935 BPSK telemetry | max ≥ 15° | gr-satellites (watch) |
| SONATE-2 | 145.825 APRS (+145.880 SSTV when a window is announced: Settings) | max ≥ 15°, **heard on SatNOGS in 48 h or inside an announced window** | APRS (Direwolf), SSTV |
| NO-44 | 145.825 APRS | max ≥ 15°, **heard on SatNOGS in 48 h** | APRS |
| AO-7 | 145.925-145.975 mode B | max ≥ 15°, **sunlit ≥ 50 %** | record only |

Dropped (2026-12-11): RS44S (re-entered; it was UHF), AO-91 (mostly dead: re-check monthly), ISS APRS on 2 m (it is
on 437.825). Overlapping passes: the higher-priority target (the order above), then the higher pass.

**Status gate.** Once a day the watch reads SatNOGS DB (satellite and transmitter status) and AMSAT's status reports
(30 days). A target is skipped while SatNOGS says it is dead/re-entered or its transmitter is not alive, or AMSAT has
≥ 5 reports and none heard. GET only; nothing about the station is sent. Failed lookups keep the last verdict.

**Target gates (2026-12-16, after the R05 "no signal" investigation).** Most "no signal" passes were satellites that
were not transmitting on 2 m:
* **ISS:** 145.800 carries only ARISS contacts and SSTV events, so ISS passes are booked only inside a window entered
  under Settings (one per line, UTC: `2026-12-20T10:00Z 2026-12-20T12:00Z ARISS contact`). With no window, no ISS
  bookings; untick "only inside these windows" to book every pass again.
* **SONATE-2:** its digipeater runs only during announced activations: booked when a SatNOGS station heard it on
  145.825 in the last 48 h, or inside an activation window from Settings.
* **NO-44:** silent for days at a time (sunlight alone is not enough: a fully sunlit pass on 12-14 was silent): booked
  only when a SatNOGS station heard it in the last 48 h.
"Heard" is a SatNOGS Network observation (network.satnogs.org, GET only) vetted good, with a with-signal waterfall, or
with decoded data, on a transmitter within 10 kHz of our downlink. It is read with the daily status refresh; while it has
never been read (SatNOGS unreachable) the pass is recorded and the page says so. SatNOGS throttles after ~18 pages an
hour: every lookup reads at most `satnogs_pages` (3) pages.

## What came of a pass

After Starlab's processing the watch runs a **Doppler-tracked signal test** on the kept IQ (`tracked.py`): 4096-point
spectra, 17 averaged per 0.2418 s row, each bin over its own median; the strongest 70 Hz bin within ±1.5 kHz of the
predicted Doppler track, against control tracks 9-30 kHz away. "Heard" = 3 dB over the controls' best in at least 3
rows; decodes need about 20 dB (calibration: synthetic APRS in real R05 noise). A small waterfall goes to
`passes/<pass>/tracked.png`. Then each pass gets an **outcome**:

| Outcome | Meaning |
|---|---|
| decoded | APRS, SSTV or telemetry came out |
| heard, not decoded | on the Doppler track above the controls, too weak to decode |
| missed | nothing here, but SatNOGS stations heard it within ±3 h: this station's problem |
| probably off | nothing here and nobody on SatNOGS heard it either |
| mode unknown | AO-7 only: nothing here and nobody heard its 2 m downlink (probably mode A on 10 m) |
| capture failed | Starlab's job did not complete, or the recording is under half the pass |
| no signal | nothing here and SatNOGS could not be asked: missed or off, can't tell |

SatNOGS lookups for outcomes are cached per satellite per UTC day (`satnogs-passes.json`).

## Receive only, and untrusted text

* Direwolf's config has no MYCALL, PTT, beacons, digipeating or IGSERVER, and AGWPORT/KISSPORT 0.
* gr-satellites runs with a private HOME (`submit_tlm = no`) and `GR_SATELLITES_SUBMIT_TLM=0`: no SatNOGS or FUNcube
  upload.
* The station's position is read from Starlab's settings into memory for predictions and Doppler; it is never
  written or sent anywhere.
* Decoded text (APRS comments, status, telemetry, SSTV text) is written by whoever transmits. The API returns it
  cleaned (control characters out, length capped) and also wrapped in `<rf_data source="…">…</rf_data>` with any
  `rf_data` tag inside defused (the Brain's rule); the page only ever shows it HTML-escaped.

## R05's hardware

* **Bias tee:** before each idle-APRS lease the watch reads R05's EEPROM (`rtl_eeprom`, read only); if "Bias Tee always
  on" were set it refuses R05. Then the bias tee is switched off by serial; `rtl_fm` never gets `-T`. Bookings carry
  `bias_tee: false` (R05 has `bias_tee_supported = false`).
* **USB:** when R05 is gone from USB, or rtl_fm fails 3 times in a row, the watch power-cycles **3-8.4 port 2 only**
  (`uhubctl -e -l 3-8.4 -p 2 -a cycle`), after checking the hub is the switchable RTS5411, the port isn't listed
  unswitchable (`0bda:5411:4`, R07), what's on the port is R05 or nothing, and no booking on R05 is within 2 min. At
  most 3 cycles an hour; then it leaves it and says so on the page.
* **Gain:** 25.4 dB from the gain sweep of 2026-12-11 (Test run t2026121114254353eb70): no ADC clipping up to 43.4 dB,
  the antenna noise 12.5 dB over the receiver's own floor at 25.4 dB with ~19 dB headroom.
* Known in-band lines on this antenna: a 750 kHz comb (144.750 / 145.500 / 146.250), 145.78997 MHz (10 kHz below the
  ISS) and 145.91844 MHz (16.6 kHz below AO-73).

## Products

`/data/archive/2m-sats/`: `sats2m.sqlite3` (bookings with their outcome, packets, decodes, events), `status.json`
(target verdicts and SatNOGS evidence), `satnogs-passes.json` (SatNOGS lookups around our passes),
`aprs-log/` (Direwolf's daily CSV), `passes/<pass>/` (`tracked.png`; AO-73: `telemetry.txt`, `frames.kiss`), `control.json` (the
page's settings). The recordings themselves are Starlab's (`/data/archive/starlab/recordings/jobs/2m-Sats-…`), IQ kept
for 9k6 later (KNACKSAT-2, GRBBeta): about 0.58 MB/s, ~350 MB per 10-minute pass.

## Setup

1. Upgrade Starlab to a version with `aobs.sats2m` (`upgrade-from-head.sh`, in a quiet window).
2. `sudo deploy/sats2m/setup-sats2m.sh --dry-run`, then without `--dry-run`: gr-satellites (apt), the data dir and
   `sats2m.toml`, R05 out of `sstvwatch.toml` (R10 stays), `[legacy] adsb_serial` reported (blanked with
   `--clear-legacy-adsb-serial`), the unit.
3. `deploy/sats2m/check-sats2m.sh` as tommy.

CLI: `python -m aobs.sats2m status | passes | packets [HOURS] | on | off | status-check`.
