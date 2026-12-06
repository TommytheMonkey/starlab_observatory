# World Watch (ShadowBroker): S0 audit (2026-12-05)

This audit is read-only. The source is the clone in `~/shadowbroker/Shadowbroker`
(`v0.9.85-4-g0d31333`), checked with the files and the live system.
File references (`file:line`) are to that clone. Nothing in the repo was run except the published images, in the
existing install described below.

## 0. The install that was already running

The spec said "nothing installed yet". In fact `docker compose up` had been run in `~/shadowbroker/Shadowbroker`
at **10:26 on 2026-12-05**, with the repo's defaults.

**How it was set up**
- **Images:** `:latest`, digests `backend 8ab34b89…` and `frontend ae39823f…`. These are newer than the `0.9.85` tag.
- **Network:** ports 3000/8000 published on 127.0.0.1 only.
- **Keys:** `ADMIN_KEY` set (64 characters) in a mode-664 `.env`. No other keys.
- **Limits and hardening:** memory caps 4 GB / 512 MB; no cap_drop, read-only filesystem or security_opt.

**What it did by default**
- **Tor onion service for the backend API.** `HiddenServicePort 8000 127.0.0.1:8000`, no client authorisation.
- **Joined the public InfoNet fleet.** Shared testnet HMAC secret, a hard-coded seed onion, Reticulum "hub over Tor".
- **Feeds on:** Telegram OSINT with Google Translate, news, LiveUAMap scraper, CCTV indexing (53,862 cameras).
- **Traffic:** about 2.5 GB in and 10 GB written to disk in 8 h. Backend RSS 2.3 GB.

It was stopped at 18:12 local (Tommy's go). `.env` was set to 600. No tor process remained, and nothing was listening
on 3000/8000/9050. Per Tommy, it is taken down (`docker compose down`, volume kept) once this audit is written.

### What the fleet knows about this node

This comes from the container logs, plus the stopped volume mounted read-only in a no-network container.

- **Our onion address was published fleet-wide.**
  - Tor created the hidden service at 10:26 (`tor_hidden_service.py:83-95`, started by
    `main.py:2140-2144 → 1358`; `MESH_ARTI_ENABLED=false` doesn't stop it, `tor_hidden_service.py:469`).
  - The node announced the address to the seed (`mesh_swarm_runtime.py:343-410`).
  - From **13:20:30** the seed-signed swarm manifest (`signer_id: shadowbroker-seed`) listed
    `http://<our onion>:8000` as a *participant* in both the push and sync buckets (`peer_store.json`).
  - Every fleet node pulls that manifest every 300 s, so the address was in roughly 2,100 nodes' peer lists for
    about 5 hours.
- **Other nodes did connect to us** over Tor. Those requests arrive as 127.0.0.1. The backend's access log shows:
  - gate pushes in: 125 accepted, 84 refused (403);
  - gate pulls: 24 served (the private gate event surface, `main.py:3175-3208`), 92 refused;
  - 19 DM prekey lookups answered;
  - nothing else. No `/api/ai/*`, agent shell, wormhole, admin, settings, OSINT or WebSocket requests.
- **What we sent was other people's events.**
  - 150 gate-push rounds relayed cached community chat: "general-talk" 24 events, "prediction-m", "meet-chat" and
    "iran-front" 1 each.
  - Our own InfoNet chain is empty (`infonet.json`: `events: []`, no sequences).
  - The dashboard was never used: no frontend-proxied requests at all. So no posts, votes or personas were created
    by hand.
  - A DM identity and gate personas were generated automatically. They are encrypted at rest. Whether our own DM
    prekey bundle went out is not visible in the logs, so treat it as possibly published.
  - Reticulum rotated its session identity 15 times over the hub link. Those identities are ephemeral and carry no
    address.
- **Identifying data:** all fleet traffic went over Tor, so the fleet saw no clearnet IP. The public feeds were
  fetched from observatory's own IP. Most of them carried the per-install User-Agent handle (`operator-` plus 6 hex)
  (`network_utils.py:113-191`), which links those requests to each other but not to the fleet identity.
  Amtraker, Google Translate and the APRS login string say "Shadowbroker". No location was sent: APRS was off, and
  there is no home location setting.
- **Cached community data in the old volume:** `gates/` (4 gates, encrypted), `peer_store.json` (2,103 peers),
  `dm_relay.json`, `reticulum/storage`. Deletion is in the S1 plan, together with the volume, once Tommy says.

## 1. Resources and host

| | Now | Notes |
|---|---|---|
| RAM | 30 GiB total, 23 GiB available with ShadowBroker stopped | Peaks: starlab.service 13.0 GB (includes page cache), pirate watch 6.5 GB (now idle), BlueWatch 0.16 GB, RF log 0.05 GB. PSI memory/cpu pressure is 0. |
| CPU | 20 threads, load 0.4–0.6 | The old install used 2 CPUs at most (compose cap). It sat around 4.5 % at rest. |
| Disk | `/` 760 GB free, `/data` 840 GB free | The volume grew to 50 MB in 8 h, but the container wrote **10 GB** (block I/O) in that time. That needs a budget (S1). |
| Docker | Installed and running; tommy is in the `docker` group | ufw is active; Docker's published ports bypass ufw. Bind to 127.0.0.1 only, and test that from the tailnet and the LAN. |

Recommendation: **observatory**. With every default feed on, the backend's working set was 2.3 GB. With the S1 feed
set it should be less. A hard 3 GB cap (plus 512 MB for the frontend) leaves more than 15 GB of headroom over
Starlab's worst observed peaks. monkeybrain isn't needed.

The `docker` group is root-equivalent. A "dedicated system user" therefore only changes the UID inside the
containers (they already run as uid 1001, `backend/Dockerfile:92-98`). The unit itself runs compose as root.

## 2. Ports

- 3000 and 8000 were held by the old install. They are free once it's down.
- 8446 is free. Serve currently has `/` → 8751 and `:8445` → the BlueWatch gate.
- **Proposed:** frontend `127.0.0.1:8758`, backend `127.0.0.1:8759`. The gate goes on a Unix socket,
  `/run/starlab-world-gate/gate.sock`, and Serve publishes it as `https:8446`.
- Existing ports, all clear of these: lighttpd 8080, broker 8751, pirate watch 8752, BlueWatch 8755/8756/9199,
  RF log 8757/5051.

## 3. Pin and compose files

**Current release: `0.9.85`** (git tags go up to v0.9.85). Multi-arch digests on GHCR for tag `0.9.85`:
- backend `ghcr.io/bigbodycobain/shadowbroker-backend@sha256:375f100b9ea3a665911b01ff89696ce9ca4e734162bccd51c924cd18c007fe4c`
- frontend `ghcr.io/bigbodycobain/shadowbroker-frontend@sha256:5d0d7a0613d25470177369e98cc7bba2e8a866021592499f5bf4ef74963a68f1`

The repo records no image digests: the "release-digests-0.9.85" commit only covers the desktop/ZIP files. CI tags
`{version}`, `{major}.{minor}` and `latest`, with no signing or SBOM (`.github/workflows/docker-publish.yml:99-102`).
Every digest therefore comes from the registry, and Tommy approves it.

**Compose files**
- `docker-compose.yml`: the standard backend and frontend, as described in §0.
  - `ADMIN_KEY` is required by `:?`. `BACKEND_URL` is hard-coded to `http://backend:8000` (:158).
  - `SHADOWBROKER_STRICT_CSP` is **not passed** to the frontend, so setting it in `.env` does nothing.
  - No `env_file`: a variable only reaches the container through an `environment:` override.
- `docker-compose.build.yml`: builds both images from source. Nothing else.
- `docker-compose.relay.yml`: a headless relay that forces Tor (`MESH_ARTI_ENABLED=true`) and auto-Wormhole.
  **Never use.**
- `docker-compose.participant.yml`: an overlay that forces the participant node, Tor and fleet join on.
  **Never use.**
- `docker-compose.e2e.yml` / `docker-compose.fleet-dev.yml`: test and maintainer overlays. They turn off
  privacy-core attestation, and fleet-dev hard-codes a fleet HMAC secret. **Never use.**
- `docker-compose.gitlab.yml`: the same images from the GitLab registry.
- `compose.sh`: a docker/podman wrapper.
- `helm/`: has no `ADMIN_KEY` and no limits. Not relevant.

## 4. Outbound hosts

Fast fetches run every 60 s and slow ones every 5 min (`data_fetcher.py:805-822`). "Layer" means the fetch only runs
while that backend layer is on (`fetchers/_store.py:459-509`). Layer state lives in memory and **resets to these
defaults on every restart**, so a backend with no browser open polls every default-on layer.

**On by default, with no key needed:**
- **Aircraft:** `api.adsb.lol` (flights, military, GPS jamming; 6 fixed regional circles, *not* centred on us).
  Also `api.airplanes.live` and `opendata.adsb.fi` (gap fill every 30 min).
- **Satellites:** `celestrak.org`, falling back to `tle.ivanstanojevic.me` (once every 24 h).
- **Natural hazards:** `earthquake.usgs.gov`, `api.weather.gov`, `services.swpc.noaa.gov`, `volcano.si.edu`,
  `api.rainviewer.com`.
- **Events and news:** `data/api.gdeltproject.org`; `liveuamap.com` (Playwright scraper); 22 RSS hosts (news).
- **Telegram:** `t.me/s/<channel>` and telesco.pe media, with post text sent to `translate.googleapis.com`.
- **CCTV:** about 80 traffic-agency hosts. On in the backend even though the frontend default is off.
- **Trains:** `api.amtraker.com` and `rata.digitraffic.fi` every 60 s. There is **no toggle at all**, and the
  User-Agent says "Shadowbroker".
- **Radio and amateur:** `rx.linkfanel.net` (KiwiSDR list), SatNOGS, TinyGS, `meshtastic.liamcottle.net`.
- **Other:** IODA, RIPE Atlas, OpenMHz, Broadcastify, NUFORC, the SAR catalog (`asf.alaska.edu`), wastewater.
- **Fleet:** the seed onion and the Tor network (§5).

**Only with a key or an opt-in:**
- **Keys:** OpenSky (OAuth), aisstream.io (global bounding box), AISHub, GFW, FIRMS per-country, OpenAQ, Windy, LTA,
  alerts.in.ua, Airframes (ACARS), Finnhub, Xquik, TomTom, Sentinel/Copernicus/Earthdata, Shodan.
- **Opt-in flags:** APRS-IS, Meshtastic MQTT (public broker), prediction markets, FIMI, CrowdThreat, LLM/voice
  providers.

**What can identify Tommy or his location:**
- **APRS-IS** (off by default) sends the configured lat/lon to 5 decimal places, plus the callsign, to
  `rotate.aprs2.net`.
- **Map clicks** send the clicked coordinates. Region dossiers go to Nominatim, Wikidata and Wikipedia (backend) and
  to Esri (browser).
- **Route Report** sends start and destination to Photon, Valhalla, OSRM and TomTom.
- **The browser itself** loads basemap tiles from `tiles.openfreemap.org` (always) and from Esri, NASA GIBS or CARTO
  when those styles are chosen. These reveal the viewer's IP and the area being viewed.
- **Other direct browser loads:** Wikimedia images, Telegram `t.me` embeds, the IBM ISS stream, the GitHub releases
  check (manual button only), Infonet peers from MeshTerminal, and a **direct CCTV fallback** when the proxy fails.
- **The `CARTO_API_KEY`** is handed to the browser unauthenticated (`/api/basemap-config`).

There is no telemetry, analytics, crash reporting, Google Fonts or automatic update check. `docs/OUTBOUND_DATA.md`
leaves out Tor and the fleet, APRS-IS, Google Translate, trains, the Route Report hosts, the browser loads above and
the CCTV fallback, and it still lists `demotiles.maplibre.org`, which no code uses.

## 5. InfoNet, mesh and Tor

**What the default backend starts**
- **The participant node runtime** (`main.py:2905`, `2125-2151`), which turns itself back on at every start
  (`main.py:2137-2139`).
- **Tor** with the hidden service and SOCKS 9050 (`main.py:1327-1366`). Tor restarts at boot whenever
  `data/tor_hidden_service/hidden_service/hostname` exists (`main.py:2956-2966`).
- **Announce, manifest pull, sync and gate push/pull** to the seed onion, using the shared HMAC secret
  (`mesh_fleet_defaults.py:10-27`).
- **The Reticulum bridge** (`MESH_RNS_ENABLED` defaults to true, `config.py:36`; `.env.example` wrongly says false).
  It dials the fleet hub over Tor. There is no LAN discovery.
- **Not on by default:** the Wormhole child (127.0.0.1:8787) and Meshtastic MQTT.
- **Listeners:** backend 0.0.0.0:8000 inside the container, Tor SOCKS on loopback, the onion service, and the RNS
  tunnel on loopback. No UDP, DHT or libp2p.

**`MESH_INFONET_FLEET_JOIN=false` is not enough.** It only changes the fallback seed list, the shared secret, the RNS
hub and the signer key. Tor, the onion service and participant auto-enable all still run. Compose also re-supplies
the seed onion through `MESH_BOOTSTRAP_SEED_PEERS=${…:-<onion>}`, so an empty value still gets the default.

**Off by settings, unverified until S1 tests it:**
```
MESH_NODE_MODE=perimeter          # _node_runtime_supported() false: no node runtime, no startup Tor (main.py:2136)
MESH_RNS_ENABLED=false
MESH_INFONET_FLEET_JOIN=false
MESH_BOOTSTRAP_SEED_PEERS=none    # invalid value parses to an empty list (mesh_router.py:73-88)
SHADOWBROKER_UNTRUSTED_LOOPBACK=true
```
These need a fresh volume, because an existing onion hostname file restarts Tor regardless.

Tor can still be started at runtime by authenticated actions:
- the routes `PUT /api/settings/node`, `/api/mesh/infonet/swarm/join`, `/api/wormhole/join`,
  `/api/settings/tor/start`;
- the full-tier agent command `ensure_infonet_ready`.

The settings alone are therefore not a hard off switch. **Hard off (S1):** a local image built on the pinned digest
that removes the `tor` binary (Reticulum's hub link only runs over Tor, and RNS is off too). Then no
setting, route or agent can start Tor, and a test checks for no tor process and no `tor` binary.

## 6. Recon tools, agent channel and "injection"

**Recon tools**
- `/api/osint/*` and Shodan need the admin key (`routers/osint.py:11`, `auth.py:406-416`).
- Most of them are passive third-party lookups: dns.google, crt.sh, OTX, bgpview, MITRE/circl, macvendors,
  api.github.com, leakcheck.io, Shodan. `ip` and `sanctions` use offline data.
- **whois also sends an HTTPS GET to the target domain itself** to grade its headers (`osint/lookups.py:155-188`).
- The "sweep" sends up to 256 queries to `internetdb.shodan.io`. That is a lookup, not a port scan.
- There is no nmap, traceroute or screenshotting. CCTV media is proxied from an allowlist of agency hosts. The DGT
  ingestor probes camera URLs.
- **There is no env switch for any of this.** Off in S1 means:
  - no `SHODAN_API_KEY`;
  - the gate refuses `/api/osint/`, `/api/tools/shodan`, `/api/agent-shell`, `/api/voice`, `/api/wormhole`,
    `/api/settings/tor`, `/api/settings/node`, `/api/mesh/` and `/api/ai/connect-info/access-tier`.

  That uses the same blocked-prefix pattern as the BlueWatch gate.

**Agent channel (OpenClaw)**
- HMAC uses `X-SB-Timestamp`/`Nonce`/`Signature`, signed over `METHOD|path|ts|nonce|sha256(body)`. The timestamp
  window is ±60 s, and the nonces are kept in memory (`auth.py:494-596`).
- The secret is `OPENCLAW_HMAC_SECRET`. It is never generated automatically, and without it HMAC always fails.
- There is one **global** tier, `OPENCLAW_ACCESS_TIER` (default `restricted`), not one per key. It can be changed at
  runtime through `PUT /api/ai/connect-info/access-tier` until the next restart.
- **Restricted is not purely read-only.**
  - `read_gate_messages` with `decrypt=true` returns plaintext.
  - `poll_dms` signs with the operator's DM key.
  - The OSINT lookups make outbound calls.

  None of those matter once the mesh is off, but the S5 brain tools still use an allowlist of commands, not "the
  whole restricted tier".
- **"Injection" means full-tier data injection into native map layers** (`_injected` items in cctv, ships, sigint
  and so on). It is not prompt injection.
- Full tier also allows:
  - pins and layers with any `feed_url`, fetched server-side with **no SSRF guard** (`feed_ingester.py:~157`);
  - `osint_sweep`;
  - posting to gates, voting and sending DMs as the operator;
  - starting Tor.

  It stays off: pin `OPENCLAW_ACCESS_TIER=restricted` in the env and block the access-tier route at the gate.
- **Loopback bypass:** `/api/ai/channel/ws` skips HMAC for 127.0.0.1 callers (`routers/ai_intel.py:3478`). Over the
  onion service that meant *any* Tor user who had our address. The logs show no use of it.
  - S1: `SHADOWBROKER_UNTRUSTED_LOOPBACK=true`, no Tor, and a test that the WebSocket refuses without HMAC from
    inside the container.

**Operator-client token**
- The frontend proxy adds an HMAC of `ADMIN_KEY` (`X-SB-Operator-Client`) to every request whose Host looks local:
  IP literals, `localhost`, single-label names, `.ts.net`, `.lan`, `.local`, and any `SHADOWBROKER_ALLOWED_ORIGINS`
  host (`route.ts:113-167`).
- That token unlocks about 67 routes: Wormhole identity, sign/sign-raw, gate keys and decrypt, DM invites, and so on.
- Our Serve host (a `.ts.net` name) qualifies. **`SHADOWBROKER_LAN_MODE=1` is mandatory** (both services;
  compose already passes it).

## 7. Embedding and base path

- No sub-path support: no `basePath`/`assetPrefix`, hard-coded `/api/...`, and the worker at the root.
- The frontend sends `X-Frame-Options: DENY` and `frame-ancestors 'none'` (`next.config.ts:31-44`, `proxy.ts:12-38`).
  The backend sets the same.
- `Referrer-Policy` is already `no-referrer`.

**Decision: its own Serve port, https:8446, through a login gate like BlueWatch's, with a link-out from Starlab.**
An iframe would need the gate to strip two security headers. Not worth it.

**Behind one https origin:**
- The REST API goes through the Next proxy, so the backend is never exposed to the browser.
- Two WebSockets bypass that proxy and simply won't work: the agent shell (direct `:8000`) and voice. Both are
  unwanted anyway, and the gate blocks them.
- Set `SHADOWBROKER_ALLOWED_ORIGINS=https://<tailnet host>:8446` (TLS is terminated by Serve, so the
  origin check needs it). The admin cookie is `secure` + `sameSite=strict`, which works under https.

**CSP:** `SHADOWBROKER_STRICT_CSP=1` must be added to the frontend's `environment:` in our compose file. Production
already sends it as report-only, so breakage can be checked in the browser console before enforcing.

## 8. Local feeds

- **ADS-B: no local ingest.** There is no readsb, dump1090, Beast, SBS or tar1090 support; sources are fixed to
  adsb.lol, airplanes.live, adsb.fi and OpenSky, and `flights` can't be injected. S3's "cross-check with Tommy's own
  ADS-B" therefore happens in Starlab: Starlab reads observatory's readsb JSON *and* ShadowBroker's `/api`, and shows
  the differences. Showing Tommy's own coverage on the ShadowBroker map would need a patch, and it isn't recommended.
- **AIS:** AIS-catcher's HTTP JSON can be POSTed to `/api/ais/feed` with `X-Admin-Key`. It merges with AISStream.
  There's no AIS receiver on observatory today.
- **APRS:** APRS-IS client only. `APRS_IS_PRIVATE_SERVER=true` allows a local aprsc. There is no KISS/AGW. Starlab's
  APRS work could feed it through a local aprsc later. Off for now, because the public servers need our coordinates.
- **KiwiSDR list:** `rx.linkfanel.net`, refreshed every 24 h, falling back to the bundled list.
- **TLEs:** CelesTrak groups (military, radar, resource, weather, gnss, science) at most every 24 h. These differ
  from Starlab's own TLE cache, and S3's TLE-age check compares the two.

## 9. Keys

**What works with no keys:** aircraft (adsb.lol), military aircraft, GPS jamming (computed from ADS-B NIC/NAC values),
satellites, earthquakes, weather alerts, space weather, volcanoes, global FIRMS, KiwiSDR, SatNOGS and the Meshtastic
map. That covers everything the spec cares about.

**Recommended start: none besides `ADMIN_KEY`.**
- **Optional:** a free **OpenSky OAuth client**, for wider aircraft coverage.
- **Later, only if wanted:** NASA FIRMS MAP_KEY (per-country fires), aisstream.io (ships).
- **Skip:** Shodan (paid recon), GFW, Copernicus/Earthdata (SAR), Windy/LTA (CCTV), CARTO (the key leaks to the
  browser), Xquik, Airframes, and LLM keys.
- **Telegram** needs no key; it scrapes `t.me/s/`.

## Plan for S1

**Fork or not: no source fork.**
- S1 uses the pinned upstream images, plus a small local image *derived from the pinned backend digest*, built from
  a Dockerfile in Starlab's repo. That image:
  - removes the `tor` binary;
  - sets the backend layer defaults to the World set below, including CCTV off, which has no env switch
    (`fetchers/_store.py:459-509`);
  - gates the train fetcher;
  - is checked by a test against the patched lines.
- If any of those edits stops applying cleanly on a new digest, the build fails and the update waits. Move to a
  `~/forks/shadowbroker.git` fork only if the patches grow beyond that.

**Install** (`/opt/starlab-shadowbroker/`, unit `starlab-shadowbroker.service` wrapping compose,
`Restart=on-failure`):
1. **Fresh start.** Use a new project name (`starlab-world`) and a new volume on `/data/shadowbroker`. Don't reuse
   `shadowbroker_backend_data`, its onion key or its identities.
2. **Admin key.** Generate a **new `ADMIN_KEY`** into `/opt/starlab-shadowbroker/.env` (root, 600). Tommy enters any
   API keys himself, and none are echoed, committed or logged.
3. **No Tor at all.**
   - Settings: `MESH_NODE_MODE=perimeter`, `MESH_RNS_ENABLED=false`, `MESH_INFONET_FLEET_JOIN=false`,
     `MESH_BOOTSTRAP_SEED_PEERS=none`, `MESH_ARTI_ENABLED=false`, `SHADOWBROKER_UNTRUSTED_LOOPBACK=true`.
   - Image: no tor binary, so no onion service and no Reticulum-over-Tor.
   - Tests:
     - no `tor` process in either container;
     - no `tor` binary in the backend image;
     - nothing listening on 9050;
     - no `tor_hidden_service/` directory in the volume;
     - the backend's established connections include no Tor relay ports;
     - `/api/ai/channel/ws` from inside the container is refused without HMAC.
     - The admin routes and the agent command that could start Tor (`/api/settings/tor/start`,
       `/api/wormhole/join`, `PUT /api/settings/node`, `/api/mesh/infonet/swarm/join`, agent `ensure_infonet_ready`)
       fail cleanly in the derived image, and still no tor process runs afterwards.
   - **Startup guard.** `SHADOWBROKER_LAN_MODE=1` and `SHADOWBROKER_UNTRUSTED_LOOPBACK=true` are checked at startup,
     both by the unit's preflight (against the compose config) and by the derived image's entrypoint. The service
     refuses to start without them, and a test proves it.
4. **Feeds.**
   - Off: `TELEGRAM_OSINT_ENABLED=false`, `TELEGRAM_OSINT_TRANSLATE=false`, `NEWS_ENABLED=false`,
     `SHADOWBROKER_ENABLE_LIVEUAMAP_SCRAPER=false`, CCTV layer off (patched default), trains off (patched).
   - On: flights, military, GPS jamming, satellites, earthquakes, weather and space weather, volcanoes, KiwiSDR.
   - Everything else is off until Tommy turns it on.
5. **Lockdown.**
   - `SHADOWBROKER_LAN_MODE=1` and `SHADOWBROKER_STRICT_CSP=1` in both services' env.
   - `SHADOWBROKER_ALLOWED_ORIGINS=https://<tailnet host>:8446`.
   - `OPENCLAW_ACCESS_TIER=restricted`, no `SHODAN_API_KEY`, no voice opt-in.
6. **Containers.**
   - Ports: `127.0.0.1:8758` (frontend) and `127.0.0.1:8759` (backend) only.
   - Hardening: `cap_drop: [ALL]`, `security_opt: no-new-privileges`, `pids_limit`.
   - Limits: backend `mem_limit 3g`, `cpus 2`, `cpu_shares 256`, `oom_score_adj 500`; frontend `512m`, `cpus 1`.
     Starlab always wins.
   - Logging: `json-file` with `max-size 10m`, `max-file 3`.
   - A test checks from the tailnet and from the LAN that 8758/8759 and 3000/8000 are refused.
7. **Disk budget: 2 GB** for the data dir.
   - Starlab's health check warns at 1.5 GB and the unit refuses to start above 2 GB.
   - First investigate the 10 GB of writes in 8 h (likely `cctv.db` churn). It should be gone with CCTV off.
     Re-measure over 24 h.
8. **Gate (view-only).** A Unix-socket gate (the BlueWatch pattern: Tommy's tailnet login plus a Starlab session),
   published by Serve as https:8446 (S2). Tommy runs the Serve command.
   - Layer toggles are *not* client-side only: they `POST /api/layers` (`require_local_operator`,
     `routers/data.py:581`), which needs the admin key and changes what the backend fetches.
   - So the gate passes `GET`/`HEAD` only. It refuses every other method, including `/api/layers`, the admin session
     login and all admin routes, and it refuses the blocked prefixes in §6 even for `GET`.
   - The frontend container never receives `ADMIN_KEY`, so it can't inject it.
   - The admin key is used only from observatory's shell (for example `world layers`), never in a browser.
9. **Old install.** Once S1 is verified, delete `shadowbroker_backend_data` with **no backup** (Tommy, 2026-12-05).
   That removes the cached community chat (`gates/`, `dm_relay.json`, `peer_store.json`, `reticulum/storage`), the
   old onion key and the DM identity. Remove the old `:latest` images too, and report when done.
10. **Updates are manual.** Tommy reads the changelog, approves the new digest, the derived image is rebuilt, and the
    tests run again.

**Decisions (Tommy, 2026-12-05):**
- **OpenSky:** none for now. If it's wanted later, Tommy creates the account himself.
- **Telegram:** stays off. Revisit after S5's injection tests.
- **UI:** view-only through the gate (step 8). `ADMIN_KEY` never goes in the browser.
- **Old volume:** no backup. Delete it once S1 is verified.
