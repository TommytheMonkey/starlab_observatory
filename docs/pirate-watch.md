# Satcom pirate watch

Watches the UHF military satcom downlink band (243–270 MHz) for intermittent voice channels,
records each burst as NFM audio, and transcribes it with Whisper on the local GPU.

Code: `src/aobs/piratewatch/`. Run: `python -m aobs.piratewatch <command>` from the installed Starlab venv
(`/opt/starlab/venv`). The receiver is `receiver` in `~/.config/starlab/piratewatch.toml` (required, by serial).

Receivers: OBS-R05 (discone) until 2026-11-15, OBS-R09 until 2026-12-05 (then the RF log's), **OBS-R02 since
2026-12-10**: Trivec Avant AV2055-3 (RHCP UHF satcom, attic, south ~45°) > 230-297 MHz bandpass > OBS-R02, no LNA,
bias tee off, 44.5 dB (signal path test t20261210184631842a8b: -26 dBFS, no clipping), data in
`/data/archive/pirate-watch-r02`. On / off: R02's receiver card and the Pirate Watch page. The R05-era notes below
are kept as measured.

## How it works

1. **Receiver.** The watch borrows its receiver through the Starlab broker's ad-hoc lease
   (`POST /v1/lease`, owner `pirate-watch`), the same way the SSTV watch does. Scheduled
   recordings still win: the broker caps the lease before a reservation, and a job that starts
   ends it. The watch renews every 5 s and stops its radio as soon as the lease ends or is
   about to end, then retries every 60 s. It never starts while another process (for example,
   SDR++ server, which bypasses the broker) has the dongle open.
2. **Sweep.** `rtl_power -f 243M:270M:10k -i 2 -c 20%` runs continuously. rtl_power rounds to a
   power-of-two FFT, so the bins are about 5.07 kHz (10,600 per sweep). There is one full sweep
   every 2 s. Every sweep is appended to `history/` (uint8, 0.5 dB steps).
3. **Baseline.** The first 600 sweeps (about 20 min, persisted in `baseline.npz`) set a per-bin
   noise floor: the 25th percentile, smoothed by a 300 kHz running median so carriers don't
   lift their own floor. They also give a duty cycle. Bins above the threshold in half or more
   of those sweeps are steady carriers or spurs, and are masked (±1 bin). Detection already
   runs on a provisional baseline after 20 sweeps. A clip whose carrier never drops for
   `max_clip_s` is a steady carrier too, and its channel is masked afterwards.
   `comb_masks` adds configured ranges that are always masked, learned or not: each entry is
   `[a tooth Hz, spacing Hz, half width Hz]`, and every tooth across the band is masked. R05's chain has a 750 kHz
   comb (exact harmonics of ~750.014 kHz, present at all 36 positions 243.75-269.25 MHz, often bursting 20 dB+ above
   the floor), so the station config sets `comb_masks = [[245_254_000, 750_000, 10_000]]`.
4. **Detect.** A run of unmasked bins more than 8 dB above the floor (after correcting for
   band-wide gain drift), 15–25 kHz wide, is a candidate. The strongest one wins.
5. **Record.** rtl_power stops and `rtl_fm -M fm -s 25000` tunes the run's power centroid. A
   noise squelch watches audio power above 5 kHz: an open channel measures about 6300 on R05,
   a carrier quiets it, and the reference adapts. The clip ends after 10 s without a carrier,
   the tail is trimmed to 1 s, and sweeping resumes. If rtl_fm or rtl_power stops producing data for `stall_s`
   (15 s), the receiver has gone away (R05 dropping off USB leaves rtl_fm hung rather than exiting): the clip so far
   is kept, the watch shows state `error`, hands the lease back and retries after 30 s.
6. **Transcribe.** `whisper_worker.py` runs in its own venv (`~/.local/share/starlab/whisper-venv`,
   faster-whisper large-v3, CUDA float16). It uses auto language and Silero VAD, plus a
   `translate` pass when the language is not English. A clip with no VAD speech, or with every
   segment's `no_speech_prob` above 0.6, is non-speech: the hit is marked `no_speech`, with what Whisper heard.
   Its WAV is kept for `no_speech_keep_h` (24 h), so Whisper's calls can be checked by ear, and then deleted.
7. **Log.** `piratewatch.sqlite3` holds:
   - `hits`: frequency, channel, UTC start and end, time on the air, peak dB, SNR, transcript,
     translation, audio path, status.
   - `activity`: per channel (5 kHz raster) and UTC hour, the detections, seconds on the air and
     speech clips.

   `heatmap.html` is re-rendered after every hit.

Data lives in `/data/archive/pirate-watch/` (clips under `clips/YYYY-MM-DD/`).

## Wedged receiver recovery

After `usb_reset_after` (3) rtl_power no-data failures in a row, still under its lease, the watch recovers R05:

- It looks R05 up by serial in `/sys/bus/usb/devices` at that moment (paths change when cables move). If R05 is on
  USB exactly once, on a port of a hub listed in `hub_switchable` (default `0bda:5411`, the RTS5411 USB2 hub of the
  Plugable USBC-HUB7BC), the port is not in `hub_unswitchable_ports`, and `uhubctl -l <hub>` lists that hub as
  per-port switchable (`ppps`), it runs `uhubctl -l <hub> -p <port> -a cycle -d 3`: that one port only (uhubctl
  includes the hub's USB3 twin port by itself). Root hubs, ganged hubs and other hubs (the ASM107x with RX-01/RX-02)
  are never cycled.
- Before cycling it asks the broker to keep its lease for `hub_cycle_margin_s` (120 s) plus the cycle; the broker
  caps ad-hoc leases 30 s before the receiver's next scheduled reservation, so less room means a recording is due
  and the cycle is put off (nothing counted; retried after the recording).
- Success needs the same serial to enumerate anew (a new device number) within `usb_reenumerate_s`: a stale sysfs
  entry does not count. Another serial on the port, a duplicate, or nothing is a failed recovery (stop + alert in the notification feed).
  Same device number afterwards means the port kept its power (the HUB7BC's rightmost port cannot be switched; list
  it in `hub_unswitchable_ports` as `"0bda:5411:<port>"` or `"<hub path>:<port>"`); the watch then falls back to one
  USB reset, as it does when uhubctl fails (not installed, permission denied).
- Anywhere else it does the USB reset (USBDEVFS_RESET) as before. Both methods share the budget of
  `usb_resets_per_hour` (3) in `usb-resets.jsonl` (field `method`: `uhubctl` or `usbdevfs_reset`); past it the watch
  stops (`usb_halted`) and puts an alert in the notification feed.
- uhubctl needs write access to the hub's port `disable` files: `deploy/udev/52-starlab-uhubctl.rules` (plugdev).

A receiver that drops off USB and never enumerates again gives no no-data streak (rtl_power is never started), so
the recovery above never runs: the watch waits with `not on USB`. After `usb_missing_alert_s` (300 s) it puts
an alert in the notification feed once, and again when the serial is back (it then takes the receiver as usual). It does not power-cycle or
reset a receiver that is not there; that is left to whoever answers the alert. `0` turns the alert off.

## Antenna and bias tee

OBS-R02 is wired straight to the Trivec (no antenna switch), so `antenna_port = "direct"` (the default):
the lease never selects an ANTSW-01 port. There is no amplifier in that line, so the bias tee must stay off:

- the rtl_power and rtl_fm commands never carry `-T`, and the radio layer refuses any command that does;
- under every new lease, before any radio work, the watch reads the EEPROM (`rtl_eeprom -d N`, read only). If it
  reports "Bias Tee always on: yes", librtlsdr would switch the tee on at every open whatever the command says, so
  the watch hands the lease back, shows state `blocked`, and checks again every 5 minutes;
- otherwise it switches the bias tee off by serial (librtlsdr, as the scheduler's recorder does), since the GPIO
  keeps whatever the previous user of the dongle left.

R05's EEPROM flag was cleared on 2026-11-11 (`rtl_eeprom -d 1 -b 0`, read back "Bias Tee always on: no"); it took
effect at the replug on 2026-11-12; the watch also switches the tee off by serial. The chain is Discone > Nooelec LaNA
(own USB power) > OBS-R05. Gain check 2026-11-12 with the LaNA powered (243-270 MHz, worst of three 2.4 MHz windows):

| gain dB | 7.7 | 12.5 | 16.6 | 20.7 | 25.4 | 29.7 | 38.6 | 49.6 |
|---|---|---|---|---|---|---|---|---|
| IQ RMS (LSB) | 3.0 | 5.4 | 9.5 | 15.6 | 23.7 | 38.3 | 54.9 | 58.7 |
| ADC clipping | 0 | 0 | 0 | 0 | 0.04% | 0.8% | 7% | 7% |

`gain_db` is 16.6: no clipping, about 9 dB below where it starts, and with the LaNA in front more dongle gain buys
no sensitivity. Run `relearn` after any change to the chain or the gain.

## Web page

`/piratewatch` on Starlab (same address and sign-in as `/rf`; a **Pirate Watch** button appears in the `/rf` header
while the watch answers, with **● LIVE** while it records). Works on a phone.

- Status: running / learning / recording / blocked / released, the channel being recorded, uptime, baseline progress,
  and Release (30 min to 4 h, or until resumed) / Resume.
- Hits, newest first, with UTC and local time, duration, peak and SNR, language, transcript, English translation and an
  audio player. Filters: speech only (on by default; off shows non-speech and missed bursts too), frequency (one
  channel like `260.2545`, or a range like `260.2-260.3`), and a date range. The filters live in the URL.
- Heatmap: channels with activity x UTC hour of day, by detections, seconds on the air or speech clips; tap a cell to
  list its hits.
- What the watch is ignoring (`/piratewatch#ignored` opens it): the learned steady carriers and spurs, with how often
  each sat above the floor, and channels auto-masked after a clip that never went quiet. Read-only.

Starlab never opens the watch's files: the broker forwards the page's calls to the watch's control endpoint on
127.0.0.1:8752 with its own bearer token (`[piratewatch] url` in starlab.toml overrides the address). Only the
read-only views, the clips (by hit id), and release / resume are forwarded. When the watch is stopped the page says so.

Install or update it with one command, which waits for a quiet moment (watch not recording, no scheduled capture
running or due within 10 minutes) before restarting anything, and keeps a backup of what it replaces:
`sudo /home/tommy/starlab-dev/deploy/install-piratewatch-web.sh`

## Control API

The watch serves `http://<observatory-tailscale-ip>:8752/v1/piratewatch` (Tailscale address, and 127.0.0.1 for the web page;
broker bearer token).
The retired obsagent Slack bot's `pirate_watch` tool used it: "free R05 for an hour" → release for 60 minutes (it also drops the
agent's own R05 lease), "give R05 back to the pirate watch" → resume, or status.

## Commands

| | |
|---|---|
| `run` | the daemon (the systemd unit runs this) |
| `status` | state, lease, baseline progress, hit counts |
| `release [2h]` | stop the radio and hand R05 back, so SDR++ server can use it; with a duration, resume automatically |
| `resume` | take R05 back (waits until SDR++ has let go) |
| `hits [--all]` | speech hits, or every detection with `--all` |
| `heatmap` | ASCII heatmap, and writes `heatmap.html` |
| `baseline` / `relearn` | show or relearn the masked steady carriers |
| `transcribe FILE` | run the Whisper worker on one file |

## Setup

1. Copy the production broker token, once (needs sudo, since `/data/starlab/secrets` is starlab-only). The broker
   reads it from `[broker] token_file`, which defaults to `<data_root>/secrets/api_token` (a bare token) and is
   usually not written in starlab.toml, so resolve it with Starlab's own config loader:
   `sudo install -m 600 -o tommy -g tommy "$(sudo /opt/starlab/venv/bin/python3 -c 'from aobs.config import load_config; print(load_config("/etc/starlab/starlab.toml").section("broker")["token_file"])')" /home/tommy/.config/observatory/broker.env`
2. `cp deploy/piratewatch.example.toml ~/.config/starlab/piratewatch.toml` (`antenna_port = "direct"`).
3. `sudo install -m 644 deploy/systemd/starlab-pirate-watch.service /etc/systemd/system/ && sudo systemctl daemon-reload && sudo systemctl enable --now starlab-pirate-watch`

The unit runs from `~/starlab-dev` as tommy, so a restart picks up whatever that tree holds.

## Notes

- While the watch holds R05, other lease requests for R05 get "leased by pirate-watch".
- Audio clips and transcripts stay on this machine. Only the alerts above go into the notification feed.
