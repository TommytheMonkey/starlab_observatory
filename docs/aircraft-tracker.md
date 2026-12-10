# Aircraft Tracker (Watches › Aircraft Tracker)

ADS-B on 1090 MHz with readsb on **OBS-R09 and the discone** (discone › LaNA › R09). It runs **on demand**: only while
someone has the page open. R09 belongs to the RF log (rtl_433 for BlueWatch) the rest of the time.

Receive only. readsb gets no `--net` (no listening port at all), `--net-bind-address 127.0.0.1` in case one is ever
added, and never `--net-connector`. Nothing is fed to ADSBexchange, OpenSky, FlightAware or anyone.

## How R09 changes hands

1. Opening the page (clicking **Aircraft Tracker** in the sidebar) posts `/v1/adsb/want`. The page repeats it every
   30 s while it is visible.
2. The watch (`starlab-adsb`, `aobs.adsb`) asks the RF log for a **timed lend**:
   `POST 127.0.0.1:8757/v1/rflog/lend {"to": "adsb", "seconds": 240}`, renewed every 30 s. The RF log stops rtl_433
   and releases its broker lease at once, without changing its owner setting.
3. The watch leases R09 from the broker (a yielding ad-hoc lease) and starts readsb by serial.
4. When nobody is watching any more (the tab is closed or hidden, with no heartbeat for `hold_s` = 120 s), or someone
   presses **Give R09 back now**, readsb stops, the lease is released and the lend ends. The RF log is back on the air
   within a couple of seconds.

If the watch dies while it has R09 borrowed, the RF log takes R09 back by itself when the lend runs out (at most
240 s). Booked jobs on R09 still win, as they do for every watch: the broker ends the lease 30 s before them.

The sidebar's probe (`GET /v1/adsb`) never borrows anything. Only the open page does.

## The page

- **Live**: a scope centred on the observatory with north up and range rings that scale to the furthest aircraft,
  short trails, and a table of every aircraft heard in the last minute (callsign, ICAO, altitude, speed, track,
  distance, bearing, squawk, RSSI). Distance and bearing are computed by the watch, so the page never needs the
  observatory's position. There are no map tiles: Starlab's CSP allows no outside images.
- **Map**: an outline map under the scope (coast and lakes, state and county lines, major roads, towns, airports and
  runways), detail chosen by the range (Auto or 20-320 nm). Built once, offline afterwards:
  `/opt/starlab/venv/bin/python -m aobs.adsb basemap [--radius-nm 320]` as tommy downloads Natural Earth and
  OurAirports data (public domain, ~115 MB into ~/.cache/starlab/basemap-src) and writes
  /data/archive/adsb/basemap.json (~0.6 MB, points relative to the observatory). The page never fetches map data
  from outside.
- **Stats**: messages/s, aircraft and furthest position over 30 min and 24 h, counting only the time the tracker ran.

## Settings

`~/.config/starlab/adsb.toml` (`[adsb]`; lat/lon come from the station file and are never committed):

| key | default | |
|---|---|---|
| `receiver` | `OBS-R09` | by serial; readsb never opens a device by index |
| `gain` | `49.6` in code, `auto` as written by setup | R09 has the LaNA in front: readsb's adaptive gain |
| `on_demand` | `true` | `false` = around the clock (how it ran on R01) |
| `hold_s` | `120` | how long it keeps tracking after the last heartbeat |
| `rflog_url` | `http://127.0.0.1:8757` | the RF log to borrow from (`""` = don't ask) |
| `lend_s` / `lend_every_s` | `240` / `30` | the lend asked of the RF log and how often it is renewed |

## Deploying

1. Upgrade Starlab to a commit that contains this (it restarts only `starlab.service`).
2. `sudo systemctl restart starlab-rf-log` so the RF log knows about lends. This is about 2 s off the air.
3. `sudo deploy/adsb/setup-adsb.sh`. It moves an R01-era `adsb.toml` to R09 on demand (keeping a copy as
   `adsb.toml.bak-r01`), reinstalls the unit, restarts the watch and checks that it comes up idle.
4. As tommy: `deploy/adsb/check-aircraft.sh` borrows R09 for about a minute, checks readsb (by serial, no network),
   gives R09 back and checks that the RF log is running again.

History: until 2026-12-09 this watch ran around the clock on OBS-R01 with a small 1090 MHz antenna (World Watch S3,
`docs/shadowbroker/S3-adsb-notes.md`). R01 is spare again.
