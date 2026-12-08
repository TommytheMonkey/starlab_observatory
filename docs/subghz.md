# Sub-GHz watch (YARD Stick One)

Watches › Sub-GHz uses the **YARD Stick One** (Great Scott Gadgets, TI CC1111, rfcat firmware, USB 1d50:605b) as a
**receive-only** sub-GHz band monitor and burst logger. It runs as `starlab-subghz.service` (code `aobs.subghz`), the
same pattern as the RF log watch: its own service, an API on 127.0.0.1, and a page in Starlab behind the usual sign-in.

The YS1 is not an IQ receiver, so it is still not a Starlab *receiver* (no recordings, no tests, no broker lease).
Nothing else in Starlab opens it.

## What it does

| Mode | What the dongle does |
|---|---|
| **Monitor + listen** (default) | 20 s of band monitor, then 40 s listening, repeated (`sweep_s`, `listen_s`) |
| **Band monitor** | Only the RSSI sweeps |
| **Listen** | Only the listen preset |
| **Off** | The dongle is released (IDLE, interface freed), so you can use `rfcat` by hand |

**Band monitor.** The firmware's own RSSI sweep (rfcat's specan) steps through channels and reports the level of each.
Six segments cover the CC1111's three tuning ranges: 300–348, 391–464 and 782–928 MHz, 1,300 bins in all. A full pass
takes about 9 s. Every minute the peak and mean of each bin are saved (one byte per bin, about 2.3 MB a day, kept
`spectrum_days`). The page shows:
- the latest sweep, plus the last hour's peak and typical floor;
- a waterfall over 1 h, 6 h, 24 h or 7 d.

**Listen.** The radio is tuned to one preset with no sync word, CRC or preamble check (rfcat's "lowball" level 0), so it
hands up a continuous raw bit stream (OOK presets: 48-byte hand-ups, 80 ms each at 4.8 kBd). RSSI is read about 25
times a second. A **burst** is level `squelch_db` (default 8 dB) above the running floor for at least two hand-ups in a
row. For each burst the database keeps:
- the time, length and peak level;
- for OOK, the demodulated bits and the pulse and gap widths;
- on the page, what rtl_433 on OBS-R09 decoded within 3 s near the same frequency (from the RF observatory).

The YS1 does not decode protocols; R09/rtl_433 does that.

| Preset | Frequency | Typical devices |
|---|---|---|
| 433-ook | 433.92 MHz OOK | weather sensors, remotes, doorbells |
| 315-ook | 315.00 MHz OOK | key fobs, TPMS, garage openers |
| 345-ook | 345.00 MHz OOK | Honeywell security sensors (R09 doesn't cover these) |
| 319-ook | 319.50 MHz OOK | GE/Interlogix security sensors (R09 doesn't cover these) |
| 908-zwave | 908.42 MHz FSK | Z-Wave (US) |
| 915-fsk | 915.00 MHz FSK | ISM meters and sensors |
| Custom | any in-range frequency | OOK/2-FSK/GFSK/MSK, 0.6–100 kBd, 58–812 kHz filter |

## Receive only

There is no transmit path anywhere in it:
- **The client (`src/aobs/subghz/cc1111.py`).** It speaks only the firmware's receive commands: peek, ping, part
  number, build, RX/IDLE mode, register writes and the RSSI sweep. The NIC transmit commands are not defined, so they
  can't be sent.
- **Strobes.** The only strobes allowed are RX, IDLE and calibrate.
- **Register writes.** Writes outside the receive registers (0xDF00–0xDF25) are refused. That covers the PA table, the
  GPIO config and the RF data register.
- **PA table.** It is zeroed every time the dongle is opened.
- **API and proxy.** Neither has a transmit endpoint.
- **Tests.** `tests/test_subghz.py` checks all of the above.

## Measured on this YS1 (2026-12-07)

- **Firmware.** `YARDSTICKONE r0606`, serial 009a, on the motherboard USB (bus 3).
- **Floors.** About −100 dBm listening at 433.92. Sweeps read about −96 dBm at 391–464 and 782–928, and −84 to −87 dBm
  at 300–348; that range is busier here, and R09 sees a carrier near 315.
- **Two firmware quirks, both handled in the client:**
  1. Starting a sweep sets AGCCTRL2 to 0xC3 (top gain steps off) and never restores it. Every reading after that is a
     flat −81 to −85 dBm. The client sets full gain after starting and after stopping, and drops the first sweep frame.
  2. rfcat 3's FREND1 = 0xB6 above 102 kHz bandwidth lifted the RSSI floor about 18 dB. The client uses TI's values
     (0x56 up to 325 kHz).
- **OOK demodulator at full gain.** On pure noise it outputs a constant run of ones (or zeros), so detection uses only
  the level, never the bits.
- **Verification.** Listening on 906.875 MHz picked up the W10 mesh node's LongFast frames (0.7–0.9 s, up to
  −37 dBm), and the sweep shows its carrier at −27 dBm.
- **Self-spurs.** Peaks that are always present (e.g. 440.003 MHz) are probably the dongle's own.

## What the page explains (2026-12-08)

- **"What am I looking at?"** at the top of the Live and Bursts tabs explains monitor vs listen, bursts, squelch, reads
  (the code's "hand-ups") and pulse lengths. It stays open or closed per browser.
- **Band labels** (`aobs/subghz/bands.py`): `ALLOCATIONS` lists what each tunable frequency is used for in the US. The
  graphs draw wide bands as a strip under the axis and single frequencies (315, 433.92, Z-Wave 908.42, ...) as shaded
  columns. `/v1/subghz/peaks` finds the peaks of the last 24 h from the per-minute spectrum. A bin is busy in a minute
  when its peak is 10 dB over the segment's typical floor. Each peak gets a label:
  - **likely spur:** narrow, and on a multiple of 12 MHz (24 MHz crystal and USB clock harmonics: 312, 336, 396, 420
    and 444 MHz on 2026-12-08).
  - **always on:** busy in at least 95 % of minutes. Narrow peaks are a spur or a constant carrier; wide ones are
    broadband noise.
  - **probably ...:** the narrowest allocation the peak falls in.
  - **unidentified:** none of the above.
- **Bursts in plain English** (`aobs/subghz/explain.py`): "Unknown, N pulses", the usual users of the frequency, the
  most common on-times and gaps in µs/ms, and notes when the capture is too coarse:
  - the output was on for at least 80 % of the burst;
  - one sample every 209 µs at 4.8 kBd;
  - the gaps between the ~48 ms reads are not recorded.
- **Click a burst:** an on/off plot over time, with dashed lines at the read boundaries, zoom ×4/×16 and pulse lengths
  on hover. It also shows `/v1/subghz/bursts/<id>/decode`, which writes the burst as rtl_433 pulse data and runs
  `rtl_433 -F json -r FILE`. That is a file input, so no SDR is opened. Results are cached per burst.
- **Why nothing decodes:** on 2026-12-08 all 5,194 stored 433-ook bursts gave 0 rtl_433 decodes. Inverted polarity gave
  85, all false: Secplus-v1, which isn't a 433 MHz protocol, plus single checksum hits on noise. A synthetic EV1527 burst
  decodes through the same pulse-data path.
- **Devices heard:** a placeholder panel for now. A decode carries the RF observatory's device key
  (`model:id[:channel]`), so a later list can merge YS1 and OBS-R09 sightings of the same device.

## Install

```
sudo ~/starlab-dev/deploy/upgrade-from-head.sh --ref feature/yardstick    # Starlab with aobs.subghz + pyusb
sudo ~/starlab-yardstick/deploy/subghz/setup-subghz.sh                    # config, unit, start
```

- **Config:** `~/.config/starlab/subghz.toml` (from `deploy/subghz/subghz.toml`; never overwritten).
- **What the page changes** (mode, preset, squelch) lives in `/data/archive/subghz/control.json`.
- **Data:** `/data/archive/subghz/subghz.sqlite3`.
- **Remove:** `setup-subghz.sh --remove` keeps the config and data.

The unit runs as tommy with only USB device nodes (`DevicePolicy=closed`, `DeviceAllow=char-usb_device rw`),
loopback-only networking and a read-only home.

## Commands

```
python -m aobs.subghz status                 # what the page shows, as JSON
python -m aobs.subghz mode off               # release the dongle for rfcat (mode both to take it back)
python -m aobs.subghz listen 345-ook --squelch 10
python -m aobs.subghz probe                  # talk to the dongle directly (only while the service is off/stopped)
```

Unplugged is a normal state: the page says so quietly, and the watch checks again every 30 s. It never raises an alert.
