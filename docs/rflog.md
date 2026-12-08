# RF log watch: rtl_433 on OBS-R09 for BlueWatch (2026-12-04)

BlueWatch's RF log (tyre sensors, weather stations, remotes, doorbells, meters) needs a receiver. Starlab keeps
owning every SDR, so Starlab runs the radio and BlueWatch only reads the result:

    discone -> Nooelec LaNA (own power) -> OBS-R09 (RTL-SDR Blog V3)   (ANTSW-01 until 2026-12-08)
      -> starlab-rf-log.service: broker lease on R09, rtl_433 -d :OBS-R09 ...
      -> 127.0.0.1:5051 (rtl_433's own output lines)
      -> BlueWatch (fork 0e3a7e3, BLUEWATCH_RTL433_FEED): its RF log, day ring, weather stations, band monitor

BlueWatch has no USB device but the W10 Meshtastic node (bluewatch.service `DeviceAllow`), and it starts no process.
The fork's change is one class (`rtl433.Rtl433Feed`) that reads the same lines from loopback that it used to read
from its own rtl_433 child, with the same parser.

## Who has R09

One setting, `owner` in `/data/archive/rf-log/control.json`: `rflog`, `piratewatch` or `none`. The toggles on R09's
receiver card, on the Bluetooth page and on the Pirate Watch page change it through `/v1/rflog/owner`, and the
handover goes in a safe order:

- **RF log on**: the pirate watch is released *until it is turned back on* (its own release, `minutes: 0`; its
  config, baseline and history are kept). Only after it confirms does the RF log lease R09. A timed release is made
  permanent first, so it can't hand R09 back on its own.
- **Pirate watch on**: the RF log stops rtl_433 and gives the lease back first; only then is the pirate watch resumed.
- **Off**: the side that was on stops; the other stays off.

Both watches keep their state on disk and both units are enabled, so it survives reboots. The pirate watch's unit
keeps running while released (idle, no lease), which is what lets the web page turn it back on without sudo.

## Scheduled recordings always win

The RF log holds R09 only through the broker's ad-hoc lease (the pirate watch's `LeaseKeeper`): the broker ends it 30 s
before any booked job on R09 and a starting job takes R09 from the lease. The watch stops rtl_433 at once when its
lease runs short or ends, and asks again a minute later; a refused lease is a wait, never a fight. Booking never looks
at leases, so nothing about the RF log changes what can be scheduled on R09.

Before each start: the bias tee off (and a refusal if the EEPROM forces it on), and no start while another program
(SDR++ server) has the dongle open.

## Antenna

Since 2026-12-08 R09 is wired straight to the discone through the LaNA (discone -> LaNA -> R09); ANTSW-01 is in the
parts bin. `antenna_port = "direct"` in rflog.toml: the lease asks the broker for no switch port, and the R09 card
shows the antenna instead of a port picker (`antenna` names it). The LaNA has its own power: the RF log turns R09's
bias tee off before every start, so the bias tee never powers it.

With R09 behind ANTSW-01 again, set `antenna_port = 2` (discone) or `1` (M2 Eggbeater, 135-150 MHz; the picker allows
it but says it hears little at 315/433/915), and make R09 the switch's receiver ("Receiver the antenna switch feeds" on
the Settings page). The port is then part of the lease: the broker selects it and keeps it selected (and puts back
the previous port when the lease ends).

## Gain

rtl_433 runs on the tuner's AGC (`auto`, no `-g`) unless a gain is set. With an LNA in front of R09 (discone ->
FM bandstop -> LNA), AGC sits too high: the noise floor reads well above normal and strong bursts clip. Pick a
fixed gain in the R09 card's Gain picker (R820T steps 0.9-49.6 dB), `python -m aobs.rflog gain 20.7`, or
`POST /v1/rflog/gain {"gain": "20.7"}`. rtl_433 reads `-g` only at start, so a change restarts it under the same
lease (about 2 s off the air). The setting lives in control.json and survives restarts; `gain` in rflog.toml is
only the value before anything is picked. Aim: the noise floor (rtl_433's `Auto Level ... estimated noise`) a few
dB above where it sits with nothing connected, and strong local senders not near 0 dBFS.

## Frequencies and hop timing (US)

`433.92M, 315M, 433.92M, 915M`, 15 s each (`-H 15`), sample rate 1000k (each stop hears +-500 kHz):

| Band | Share of time | Longest gap | What's there |
|---|---|---|---|
| 433.92 MHz | 50 % | 15 s | weather stations, sensors, doorbells, many remotes |
| 315 MHz | 25 % | 45 s | US TPMS, car and garage remotes |
| 915 MHz | 25 % | 45 s | some sensors; meters (see below) |

The tradeoff: **one dongle hears one band at a time.** A device that repeats (weather station every 16-60 s, a TPMS
sensor every minute while driving) is caught within a cycle or two whatever the hop is. A one-off burst (a key fob
press, a doorbell) is caught only if it happens while that band is tuned: 50 % chance on 433.92, 25 % on 315 and 915.
A shorter hop doesn't change those odds; it only shortens the longest gap, and each retune costs about a second of
deafness, so very short hops (under ~10 s) waste a growing share of the time. Longer hops make the band monitor's
noise-floor buckets steadier but leave a band silent for minutes. 15 s (60 s cycle) keeps every band visited every
minute. To catch every fob press on one band, give that band the dongle alone (one frequency, no hop).

915 MHz caveat: 1000k covers 914.5-915.5 MHz only. US meters hop across 902-928 MHz (Itron ERT around 912.6, Badger
ORION 916.45), so few meter packets land in that window. For meters, BlueWatch's US meter region or a second stop
at 912.6M would do better; left as is because you asked for 915.

## Install and operate

    sudo deploy/upgrade-from-head.sh --ref feature/bluewatch [--leave 2cb054e]
    sudo deploy/bluewatch/setup-bluewatch.sh        # BlueWatch with the feed (fork 0e3a7e3)
    sudo deploy/rflog/setup-rflog.sh                # the watch, then R09 -> RF log, pirate watch off

`python -m aobs.rflog status | owner rflog|piratewatch|none | antenna 1|2 | gain auto|dB` (as tommy) does what the page does.
`sudo deploy/rflog/setup-rflog.sh --give-back` hands R09 back to the pirate watch; `--remove` also removes the unit.

## R09's history

R09 is the permanent RF log receiver. From 2026-11-15 it stood in R05's place behind ANTSW-01 for the pirate watch to
answer "does R05's USB dropout follow the dongle?". Its data says R09 never dropped off USB (0 kernel disconnects, 0
`-71` errors on 3-11; 12 brief data stalls in 20 days, each fixed by one USB reset in ~2 s), where R05 vanished for
hours on Nov 13-14: that points at R05 itself. On 2026-12-05 it became the RF log's; on 2026-12-08 the switch came
out of its path and R05 became an HF SSTV receiver (MLA-30 + Ham It Up). The pirate watch is disabled.
