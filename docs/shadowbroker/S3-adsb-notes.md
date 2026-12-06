# World Watch S3 notes: OBS-R01 ADS-B and retiring the old ADS-B stack (2026-12-05)

This is a read-only survey; nothing was changed. S3 gives OBS-R01 (an RTL-SDR with a small 1090 MHz antenna) a
permanent broker lease for readsb on 1090 MHz, the same way OBS-R09 is leased for the RF log. Starlab reads
`aircraft.json` over loopback for the cross-check against ShadowBroker. Nothing is fed to ADSBexchange, OpenSky or
FlightAware.

## What exists today

| Piece | State | Notes |
|---|---|---|
| lighttpd `:8080` vhost (`/etc/lighttpd/conf-enabled/90-observatory-adsb.conf`) | running, **bound to all addresses** | Serves dump1090-mutability's old HTML (`/usr/share/dump1090-mutability/html`, `gmap.html`), with `/data/` aliased to `/var/lib/observatory-adsb/`. |
| `/var/lib/observatory-adsb/aircraft.json` | stale since **2026-10-26 18:05** | 71 bytes (no aircraft). The `:8080` map shows nothing live. |
| `observatory-adsb.service` | disabled, inactive | `dump1090-mutability --device-index ${ADSB_DEVICE_INDEX} --gain 40.2 --net --write-json …`. Its description says "OBS-R05". It selects the dongle by **USB index**, not serial, using `/run/observatory-sdr/adsb.env`, which is missing. With `--net` it would open ports 30001–30005 on all addresses. Last run Oct 25–26. |
| `dump1090-mutability` (SysV init) | "active (exited)" | Does nothing: `START_DUMP1090="no"` in `/etc/default/dump1090-mutability`. The package also ships `/etc/lighttpd/conf-available/89-dump1090.conf` (not enabled) and an Apache snippet. |
| Broker ADS-B hand-off (`aobs/coordination/hardware.py`, `broker.py`) | code path live; config in `[legacy]` | `adsb_serial` (the one dongle shared with dump1090) and `adsb_unit` (default `observatory-adsb.service`). A lease on that serial stops the unit and restarts it on release, using `sudo -n systemctl` (deploy/sudo). `/v1/state` currently says `adsb_active: false`. |
| `observatory-sdr-scheduler.service` (legacy scheduler) | disabled, inactive | `/etc/observatory-sdr/config.json` still describes OBS-R01 as the "Dedicated 137 MHz weather satellite receiver" (Diamond DP-KE137 QFH), with two enabled METEOR jobs (`meteor_m2_3_r01`, `meteor_m2_4_r01`). Inert while the unit is off, but misleading. `/etc/observatory-recorder/config.json` has a matching R01 entry. |
| readsb | not installed | Ubuntu has `readsb 3.16-2build1` (the adsb.fi fork), which depends on librtlsdr0 and SoapySDR. |

## OBS-R01 in Starlab

**RF layout** (v76, saved by Tommy 2026-12-05 18:37): the chain is `ADS-B-ANTENNA` (attic, vertical dipole, no power,
no frequency range set).

**History of the chain:**
- v56–v68 (Nov 12–15): `PART-3` (M2 Eggbeater 135–150) + `2M-BAND-PASS-FILTER` (127–157 MHz).
- v69–v75: empty.
- v76: the ADS-B antenna.

The 2 m bandpass filter is still a part in the layout but is in **no** receiver's chain. Starlab can't tell whether
it is physically still on R01's coax. If it is, 1090 MHz is mostly blocked, so **check the cable before S3**.

**Notes on the receiver:** "Spare / unassigned since 2026-11-14". On a Plugable hub (physical port 2, sysfs `3-8.2`,
power-switchable). The noise floor on Nov 14 (138.1 MHz) was +13 dB vs Nov 10, attributed to the ADS-B antenna.

**Broker:** R01 is **not** in `/v1/state.lendable` today (lendable: R05, R09, R10), and the inventory reports it
verified and present.

**Bias tee:** off. The antenna has `power: none` (no LNA). It stays off unless an LNA is added and the layout says so.

## S3 plan

1. **Retire the old stack.** Tommy runs the sudo steps; nothing is deleted without a look first.
   - `systemctl disable --now observatory-adsb.service`, then mask it. Remove its drop-in and the `adsb.env`
     mechanism.
   - Clear `[legacy] adsb_serial` and `adsb_unit` in `starlab.toml`, so the broker no longer stops/starts a unit
     around leases.
   - Remove the `:8080` lighttpd vhost (it serves a dead map to the LAN), or rebind it to 127.0.0.1 if anything
     still uses it.
   - Leave dump1090-mutability disabled, or purge it: Tommy's call.
   - Disable the two R01 METEOR jobs in the legacy `config.json`, or mark R01 as ADS-B there, so the file stops
     contradicting the layout.
2. **Install readsb without letting it start on its own.**
   - Mask `readsb.service` *before* `apt install readsb`, because the package ships a unit and a default that would
     open device index 0, which is another receiver.
   - Starlab then runs readsb itself, under its own unit, only while it holds the lease.
3. **The lease.** A small `aobs.adsb` watch, modelled on `aobs.rflog`:
   - It holds an ad-hoc broker lease on OBS-R01 (`LeaseKeeper`, renewed every 5 s), so booked jobs on R01 still win
     and the lease ends 30 s before them.
   - It checks before each start that the bias tee is off and that the device isn't held by anything else.
   - It runs `readsb --device OBS-R01` (by serial) at 1090 MHz with:
     - `--net-bind-address 127.0.0.1`;
     - no `--net-connector` (no feeding anyone);
     - `--write-json /run/starlab-adsb`.
   - Starlab reads `aircraft.json` over loopback (a file, or readsb's API on 127.0.0.1).
4. **Never feed.** A test checks that the unit and config contain no `--net-connector`, `adsbexchange`, `opensky`,
   `flightaware` or `piaware`, and the check script confirms no outbound connections from readsb.
5. **The cross-check** (S3 proper) compares readsb's `aircraft.json` with ShadowBroker's aircraft within 50 km.

The full S3/S4 text Tommy referred to isn't in the spec copy this session has. These notes cover what has been
surveyed so far, and S3 will follow that text once it's pasted.
