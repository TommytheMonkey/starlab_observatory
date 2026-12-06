# OBS-R09: why it decodes so little (2026-12-06)

Read-only investigation: the RF log feed (127.0.0.1:5051), status.json, BlueWatch's stored decodes, `ps`, and
Starlab's job list and RF layout. Nothing was restarted, retuned or re-leased.

## What is running

| Link | Finding |
|---|---|
| Service | `starlab-rf-log` active since 2026-12-05 23:46Z, 0 restarts, 55 MB RSS. status.json fresh (`state: running`). |
| rtl_433 | pid 4032327 since ~00:00Z: `-d :OBS-R09 -F json -F log -v -M level -M noise:5 -s 1000k -f 433.92M -f 315M -f 433.92M -f 915M -H 15`, no `-g` (auto gain). 1.4 % CPU (1.66 % measured from /proc). |
| Lease | held, renewed every ~2 min. |
| Samples and hopping | normal: a "Tuned to" line every 15 s in plan order, level and noise lines every 5 s. |
| USB | `lsusb` shows R09 (3-11, motherboard root hub). Kernel log not readable without sudo, and the RF log sent rtl_433's stderr to /dev/null until this change, so USB errors were invisible. No sign of a stall: samples never stopped. |
| CPU and memory | load 0.1-0.2; 19 GB available. |
| Decodes | 19 since the 00:00Z restart. The last one was SCMplus at 12:13Z. |

**Conclusion:** the receiver, process, lease and sample flow are all working. "No decodes since 12:13" is not a
stall. R09 hears very little.

## R09 has always heard little, except for half an hour

BlueWatch's stored decodes, from the RF log's start on 2026-12-05 to now:

| Time (UTC) | What | Level / noise |
|---|---|---|
| 12-05 15:22 | 1 SCMplus | -12 / -34 dB |
| 12-05 18:32 | 6 copies of one TPMS | -12 / -29…-36 |
| **12-05 23:34 → 12-06 00:05** | **Acurite-606TX id 23 every ~31 s (23 decodes), 7 meters** | **-6 / -15…-23** |
| 12-06 01:29 | 1 UniFan-24V | -12 / -29 |
| 12-06 04:18, 12:13 | 1 SCMplus each | -12 / -33 |

- **Outside that half hour:** about 1 decode per 3-4 hours.
- **The Acurite window** is exactly when the overloaded chain was in place: FM bandstop in the discone line, gain
  sweep. It ends at 00:05Z. The FM bandstop came out at 00:06Z (19:06 EST); see the 12-05 handoff note.
  - A sensor at -6 dBFS with 12 dB SNR does not vanish because a filter was removed.
  - So either that sensor was only on or near the antenna during the test, or the signal path changed at 00:05Z
    and R09 has heard almost nothing since.
- **Many meter levels are exactly -12.144 dBFS.** That number recurs too often to be a measured level. It looks
  like rtl_433's level clamping, and one decode reads 0.001 dBFS (full scale).

## Noise floor (rtl_433's estimate, auto gain)

27 min logged 17:21-17:48Z (no decodes in that time):

| MHz | Median | Range | Notes |
|---|---|---|---|
| 433.92 | -41.8 dB | -42.0 … -40.5 | flat (161 readings) |
| 915 | -42.1 dB | -42.1 … -41.6 | flat to 0.5 dB (81 readings) |
| 315 | -25.4 dB | -31.4 … -23.9 | 27 of 81 readings report a *signal* level, i.e. a continuous carrier in the passband |

Earlier references:
- **12-05 18:32 (before the LNA work):** the TPMS decodes' own noise field read -29…-36 at 315.
- **12-05 evening (overloaded):** -20 at 433.92, -13 at 315.
- **After the filter came out (12-05 19:06 EST):** 433.92 -41.6, 915 -42.0, 315 -29.5.

## Is the 315 MHz floor software, hardware or environment?

- **Not the software configuration.** The settings are identical for every frequency (one rtl_433, auto gain,
  same sample rate), yet only 315 is high. 433.92 and 915 are flat and normal. The recent gain commits (a33226e,
  5b71ccf) only add a gain setting; gain is on `auto`, as it was before them.
- **Not overload.** That raises every band; this is one band.
- **So it is a real signal at 315 MHz**, either inside R09 or on the antenna side. These tests would tell which.
  They need hands on the hardware, so they are for Tommy, outside a pass on R09 (R09 has no scheduled jobs).
  1. **Terminate R09's input** (50 Ω load, or just disconnect the SMA at the dongle) for 2 minutes and watch the
     Receiver health noise table, or `python -m aobs.rflog` status. If 315 stays at about -26 dB, it is in the
     dongle: an internal spur or a USB/PC-noise path. Then swap the dongle, or try `-f 315.2M` to move the spur
     out of the passband. If it drops to about -42, it comes from the antenna side.
  2. **Unpower the LaNA**, with its input and output still connected. If 315 drops, the LaNA is oscillating or
     unstable. The 12-05 note already suspected LaNA instability: "broadband +8-10 dB at 300-1000 MHz" with the
     filter in.
  3. **If it is external:** walk-test with the LaNA powered. Unplug nearby LED drivers, switch-mode supplies and
     PoE injectors one by one.
- **Also check the 433/915 path.** Their floor is the same -42 dB and almost perfectly flat, and a strong local
  sensor disappeared at 00:05Z. That is consistent with the antenna path contributing little; for example, the
  LaNA unpowered, ANTSW-01 on the wrong port, or a loose connector. Test 1 answers this as well: if
  terminating the input doesn't change 433.92/915 at all, the antenna isn't reaching the dongle.
- **The RF layout still lists the FM bandstop in R09's chain** (`ANTSW-01, NOOELEC-LA, NOOELEC-FM-BANDST`),
  although it was removed at 19:06 EST. Updating the chain keeps the RF dashboard's history honest.

## What changed in software because of this

- The RF log now sends rtl_433's stderr into the feed, so librtlsdr USB errors become visible: the "SDR" health
  check. This takes effect at the next `starlab-rf-log` restart.
- Receiver health shows each link (service, SDR, lease, samples, hopping, decoder CPU, decodes against R09's own
  rate, noise against its own baseline at the same gain). A future repeat of 12-05 (overload) or of 00:05Z (a busy
  band going silent) is flagged within the hour instead of being found by eye.
