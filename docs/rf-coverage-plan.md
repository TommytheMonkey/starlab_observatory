# Terrestrial RF coverage: what R09 can hear, and a multi-receiver plan (2026-12-06)

A recommendation only. **No receiver has been reassigned, and none should be without Tommy's decision.**
Receiver facts come from Starlab's RF layout (`/v1/rf`) and job list on 2026-12-06.

## What R09 can do today

- **Hardware:** RTL-SDR Blog V3 (R820T, 8-bit ADC, about 2.4 MS/s usable) on ANTSW-01 port 2: Tram discone →
  Nooelec LaNA (own USB power).
- **Software:** one rtl_433, 1 MS/s, hop plan 433.92 / 315 / 433.92 / 915, 15 s each.
- **Duty per band:** 433.92 50 %, 315 25 %, 915 25 %, 345 0 %, 390 0 %.
- **Window per hop:** 1 MS/s hears ±0.5 MHz around the tuned frequency.

| Band | What lives there (US) | R09 window | Duty | Practical result |
|---|---|---|---|---|
| 315 MHz | TPMS, key fobs, some sensors | 314.5-315.5 | 25 % | catches about 1 in 4 transmissions; TPMS are short bursts while driving. Elevated floor today (see the R09 investigation). |
| 345 MHz | Honeywell 5800 / 2GIG security sensors | never tuned | 0 | none |
| 390 MHz | garage door remotes, some security | never tuned | 0 | none |
| 433.92 MHz | weather and temperature sensors, fans, remotes | 433.42-434.42 (most of 433.05-434.79) | 50 % | about 1 in 2 transmissions |
| 902-928 MHz | ERT meters (SCM/SCM+/IDM hop over ~50 channels), LoRa, some sensors | 914.5-915.5 | 25 % | under 1 % of the band × 25 % dwell: a meter is heard a few times a day by luck |

**Detection probability.** Hop timing is independent of the sensors, so the chance of catching any one
transmission is about the band's duty. A sensor sending every 60 s at 25 % duty is heard about 15 times an hour.
At 0 % it is never heard. Wider sample rates don't help 902-928: it is 26 MHz wide, and an RTL-SDR gives 2.4.

**Antenna.** The discone covers all of these bands with vertical polarisation, which suits ground-level
transmitters. The LaNA is broadband, so a strong out-of-band signal can overload it (the FM bandstop episode on
12-05). The QFH, copper dipoles and 137 MHz preamps on R10, RX-01 and RX-02 are filtered for 137 MHz and useless
here. The 400-470 MHz eggbeater on R07 is circularly polarised and aimed at the sky, so it is weaker than the
discone for ground-level sensors.

## Receivers on hand

| Receiver | State | Antenna / chain | Scheduled use (last 9 days) | Fit for terrestrial ISM |
|---|---|---|---|---|
| OBS-R09 | RF log | discone + LaNA via ANTSW-01 | none | in use |
| OBS-R01 | **spare, connected**, power-switchable port | ADS-B antenna | none ("spare / unassigned since 2026-11-14") | good dongle; the ADS-B antenna is wrong for 315-433, tolerable near 915 |
| OBS-R07 | connected | M2 eggbeater 400-470 + FM bandstop + LNA | 4.4 h (ISS) | 433.92 only, and the antenna is sky-pointing; **don't use**: it is a satellite receiver |
| OBS-R10, RX-01 | connected | QFH/dipole, 137 MHz preamps | 12-13 h (METEOR) | no |
| OBS-R06 | not connected | layout: discone + FM bandstop + LNA | none | a second discone chain on paper; worth checking whether it physically exists |
| R02, R03, R08, RX-02, RX-03 | not connected | – | – | spare dongles |

## Recommended architecture

Each receiver runs its own `aobs.rflog`-style watch under its own broker lease, so booked passes always win as
they do on R09 today. Each publishes its own loopback feed, and the observatory reads them all
(`[[rfobs.feeds]]`, already supported). Nothing scheduled changes.

### Stage 1: no new hardware, R09 only

- **Fix R09's signal path first** (the R09 investigation's tests 1-2). More receivers on a broken path just
  multiply the silence.
- **Make 433.92 dedicated:** plan `433.92M` only, at `-s 2048k` (433.0-434.9: the whole ISM band, 100 % duty).
  433.92 is where almost everything residential is. 315 and 915 lose their 25 % each until stage 2. Cost:
  about 2× rtl_433 CPU (about 3 % of a core).
- **Or keep hopping, add 345/390 as short slots** (for example 433.92 / 315 / 433.92 / 345 / 433.92 / 390), to
  learn whether anything is there before buying anything. Each slot dilutes the others.

### Stage 2: a second dongle on the same discone (about $40)

- **Splitter.** A 2-way splitter after the LaNA (its gain covers the 3.5 dB split loss) feeds two dongles: R09
  and R01, or a new RTL-SDR Blog V4 (better filtering, no 315 spur history).
  - Antenna and LNA stay shared.
  - R01 stays power-switchable, so the USB-reset recovery used elsewhere also works.
- **Receiver A (R09):** 433.92 dedicated at 2.048 MS/s.
- **Receiver B:** hop 315 / 345 / 390 at 1 MS/s, about 33 % each. Or 315 / 315 / 345 / 390 if TPMS and fobs
  matter more.
- **Software work:** run a second RF log instance per receiver (a unit per receiver, its own feed port such as
  5052 and its own status file), and add a second `[[rfobs.feeds]]` entry. The observatory side needs no change.

### Stage 3 (optional): 902-928 MHz properly

- **Hardware:** one wideband SDR at 10-20 MS/s (Airspy R2/Mini at 10 MS/s, HackRF at 20 MS/s), or three to four
  RTL-SDRs each on a 2.4 MHz slice. rtl_433 decodes SCM/SCM+/IDM; at 10 MS/s it needs most of a CPU core.
- **Privacy:** this band is mostly neighbours' utility meters, whose readings are already redacted. Stage 3 is
  worth it only to read Tommy's own meter (mark it **authorized**) or for band statistics. It is the lowest
  priority.

### What not to do

- **Don't take R07, R10 or RX-01.** They are the satellite receivers, and their chains are filtered for other
  bands.
- **Don't put more LNA gain ahead of the dongles.** 12-05 showed the chain overloads; a splitter is the only
  extra part between the LaNA and the dongles.

## Expected gain

| Band | Today | Stage 1 (dedicated 433) | Stage 2 |
|---|---|---|---|
| 433.92 | 50 % duty, ±0.5 MHz | 100 %, whole ISM band | 100 %, whole band |
| 315 | 25 % | 0 % | 33-50 % |
| 345 | 0 | 0 | 25-33 % |
| 390 | 0 | 0 | 25-33 % |
| 902-928 | about 25 % × 1/26 of the band | 0 | 0 (stage 3) |

Receiver health and the long-term record measure the result: decodes per band per day, protocol diversity and
the weakest decoded level. Compare a week before and after each stage.
