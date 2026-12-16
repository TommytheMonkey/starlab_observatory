# Sonde Watch (Watches › Sonde Watch)

NWS weather balloons (radiosondes) on 400–406 MHz, decoded by
[radiosonde_auto_rx](https://github.com/projecthorus/radiosonde_auto_rx) 1.9.0 on **OBS-R07**:
M2 Eggbeater 400–470 › Nooelec FM bandstop › Nooelec LaNA WB (powered by the V4's bias tee) › RTL-SDR Blog V4.

Nearby launch sites (upper-air codes, from SondeHub's site list): Greensboro NC (GSO), Blacksburg VA (RNK),
Newport/Morehead City NC (MHX), Charleston SC (CHS) and Peachtree City GA (FFC) fly GRAW DFM-17; Sterling VA (IAD, Dulles) flies Vaisala RS41-NG
and DFM-17. Launches are around 11:00Z and 23:00Z, and flights last about 2 hours. Most of what R07 hears is Charleston
(403.61 MHz, 250-370 km away) and Greensboro (403.40 MHz in December 2026).

## R07 is shared, and the ISS always wins

R07's own job is the ISS 437.550 MHz SSTV passes. Sonde Watch only borrows R07 through a broker lease that yields,
and only when R07 is free:

- **When it scans:** inside the launch windows, by default 10:45–13:30Z and 22:45–01:30Z (Settings). It also scans
  outside them if **Always scan when R07 is idle** is on (off by default), or after **Scan now** on the page.
- **Before taking R07:** it asks the scheduler for R07's bookings
  (`GET /v1/jobs?receiver=OBS-R07&status=scheduled,preparing,recording`). It won't start within **10 min** of one.
- **Giving R07 back:** **3 min** before a booking starts, the watch stops auto_rx, switches the bias tee off and
  releases the lease. It logs the release, with any sonde still in flight, then comes back after the booking.
  - The ISS job switches the bias tee itself from Antennas & chains when it starts.
  - If the schedule can't be read, the watch doesn't start. The broker's own cap still applies: ad-hoc leases end
    30 s before a reservation, and the watch lets go as soon as a renewal is refused.
- **Taking R07:** the steps run in this order:
  1. lease;
  2. check nothing else holds the device;
  3. IQ check;
  4. bias tee on;
  5. auto_rx.

  auto_rx's `rtl_fm` and `rtl_power` run with `-T` too, because rtl tools set the tee each time they open the dongle.
- **Letting go:** auto_rx's process group is stopped, then the bias tee goes off, then the lease is released.

## What runs where

| | |
|---|---|
| `starlab-sonde.service` | `python -m aobs.sonde run` as tommy (`SONDE_CONFIG=~/.config/starlab/sonde.toml`) |
| auto_rx | the watch's child, from `/opt/starlab/sonde/auto_rx` (→ `auto_rx-1.9.0`) with `/opt/starlab/sonde/venv` |
| station.cfg | written fresh for each start to `/run/starlab-sonde/station.cfg` (mode 600: it holds the position) |
| auto_rx's web page | `127.0.0.1:5010` only (web_control off) |
| decodes | auto_rx's payload summaries, UDP to `127.0.0.1:55690` only |
| the watch's API | `127.0.0.1:8764` (broker token), reached through Starlab at `/v1/sonde` |
| archive | `/data/archive/sonde-watch/`: `sonde.sqlite3` (flights, every frame with its SNR, events, IQ checks), `autorx-log/` (auto_rx's per-sonde CSV logs), `basemap.json` |

The older `/opt/radiosonde_auto_rx` (root, 2026-10-05) is left in place. Nothing starts it, and setup checks that.

## Outbound

- **Always:** SondeHub's Tawhiri predictor, once a minute per sonde in flight. It gets the sonde's position, never the
  station's.
- **Always:** SondeHub's per-site lists, for the launch-site match (read-only GETs; nothing of the station's goes).
- **Only with upload on and a callsign:** auto_rx's own telemetry upload to SondeHub: each decode, the callsign, the
  antenna text and auto_rx's version.
- The station's position goes to SondeHub only if **Show the station on SondeHub's map** is also on.
- APRS, email and the rotator stay off.

## Launch site

While a sonde flies, the launch site is SondeHub's own match (`/sondes/site/<station>`, which lists each site's latest
sondes by bare serial: `26055582` for our `DFM-26055582`). Until SondeHub knows it, it's a guess: the nearest of the six
sites to where the sonde was first heard, made only if the sonde was below 12 km and within 120 km of a site. The page
marks guesses with `?`.

Older flights: `python -m aobs.sonde rematch [SERIAL ...] [--dry-run]` reads SondeHub's archive of each sonde
(`/sonde/<serial>`, up to a few MB) and takes its `launch_site`, else the nearest site to the first fix other stations
sent (source `sondehub_track`; R07 often first hears a sonde above 12 km, they hear the climb). With no serials it
does every flight SondeHub hasn't named. It writes only the site columns, so the watch can keep running.

## The page

- **Live:** the outline map with the track, burst, predicted path and landing; telemetry (altitude, ascent/descent rate,
  temperature, humidity, distance, elevation and bearing from the station, SNR); recent events.
  - The map reuses the Aircraft Tracker's, built to 350 nm: `python -m aobs.sonde basemap`.
  - Positions are sent relative to the station, so the page never knows where it is.
- **Today:** the UTC day's sondes.
- **Archive:** sondes by date, each flight with its map, altitude and signal charts, and CSV, GeoJSON and KML.
- **Reach:** every frame's SNR against distance, coloured by elevation. This shows how far the eggbeater hears.
- **Settings:** on/off, windows, always-when-idle, SondeHub callsign and upload, sharing the station's position;
  the last 7 days of events.
- **Logs:** auto_rx's own log, plus starlab-sonde in the log viewer.

The sidebar badge shows LIVE n (decoding), SCAN (holding R07), WAIT (outside the windows), ISS (R07 with a booking)
or OFF.

**R07's receiver card** shows the last IQ check of 400–406 MHz: the floor (median bin), the strongest bin and a
sweep. A check runs each time the watch takes R07. **Run IQ check now** works only while R07 is free; it leases R07
for the 10 s sweep.

## Brain

The `sonde_watch` tool (starlab-brain, `feature/brain-sonde-watch`) has these actions:
- `status`;
- `flights` (by day, optionally by site);
- `flight`;
- `events`;
- `start`, `stop`, `resume`;
- `windows`.

Its results count as decoded RF (the gate asks before later actions). Its reads never wait at the gate.

## Deploying

1. Upgrade Starlab to a commit that contains this.
2. `sudo deploy/sonde/setup-sonde.sh` does the following:
   - builds auto_rx 1.9.0 from the pinned release (sha256 checked; built as nobody) and its hash-locked venv;
   - writes `sonde.toml` from `/etc/observatory-sdr/config.json` if it is missing;
   - makes R07 lendable if it isn't. It adds R07 to `[broker] receivers` and restarts Starlab, but only when no R07
     booking is under way or due within 10 min;
   - builds the map, then installs and starts the unit.
3. As tommy, run `deploy/sonde/check-sonde.sh` to scan for 6 min, check R07, `-T`, loopback-only and the release,
   and see what auto_rx's scanner finds.

Commands: `python -m aobs.sonde status | flights [DAY] | start [MIN] | stop | basemap`.
