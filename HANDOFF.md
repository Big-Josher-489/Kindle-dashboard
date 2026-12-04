# Handoff: make the Kindle dashboard work for any city

You are picking up a working project. Read this file, then `CLAUDE.md` (device facts and rules), then
`README.md` (setup and behaviour). Run the tests before changing anything:

```sh
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt -r requirements-dev.txt
.venv/bin/pytest          # 53 tests; they use tests/test-config.toml, not config.toml
```

## Goal

Anyone should be able to clone this repository, enter **their own city** (or address) and get a correct
dashboard **without any accounts**. In particular, OpenSky is polled **anonymously every 300 s**
(`refresh_seconds_anon = 300`, which is 288 of the 400 daily anonymous credits). OAuth credentials stay an
optional extra, never a requirement.

## Current state

**Proven in real use.** This ran end to end on a Kindle Paperwhite 4 (FW 5.18.1.1.1) in one Dutch city, and the
screen was checked by capturing the framebuffer and by a person looking at it. The following were tested on the
device:

* the exit path (tap to Home in about 10 s);
* the offline banner and automatic recovery;
* crash and restart, and refusal of a duplicate start;
* the power button (sleep and wake);
* start on boot (upstart);
* a deploy that reloads a running client in place.

**Generic already:**

* clock and DST, via the IANA timezone in config;
* weather (Open-Meteo, worldwide);
* any RSS/Atom feed;
* OpenSky positions, which work worldwide with a bounding box around home;
* aircraft type, airline and route lookups (adsbdb.com, hexdb.io);
* the observed departure from the OpenSky track, and airport lookup (OurAirports, worldwide);
* the radar fallback.

**Not generic yet:** the tasks below.

**Personal data was removed for publication:**

* `config.toml` is now `config.example.toml` with `"<...>"` placeholders, which `load_config` refuses at startup.
* LAN IPs became `<SERVER_LAN_IP>` and `<KINDLE_LAN_IP>`.
* The systemd unit uses `@PROJECT_DIR@`, which `deploy/install-service.sh` fills in.
* Test coordinates were moved to a neutral point (52.0, 5.0).

Keep it that way: never commit a real home location, IP address, key name or credentials.

## Rules (from the original specification; do not break them)

* Never show mock data as live. Mock models set `mock=True`, which draws a banner, and the Kindle rejects
  `X-Dashboard-Mock: 1`.
* Don't invent airline, aircraft type, origin or destination. **From** must be the take-off airport *observed*
  in the OpenSky track. **To** may come only from a route database whose origin matches that airport. Route
  databases list *usual* routes: EWG5N was listed as PMI→BER while it was flying EDI→DUS.
* News shows only the feed's own title and description. Never fetch or summarise article pages.
* Credentials go only in `.env` (gitignored). LAN only; no port forwarding.
* Anonymous OpenSky polling must stay at 300 s or more. Respect `Retry-After` and
  `X-Rate-Limit-Retry-After-Seconds`.
* Kindle scripts are BusyBox `sh`: run `sh -n` on them. Don't alter the firmware, the jailbreak or update blocking.
* Don't claim the display was verified because an SSH command succeeded. Look at a framebuffer capture, or ask
  the person.
* After any layout change, render every mock scenario and look at the results (`/?mock=...` or
  `python -m dashboard render --mock <s> -o file.png`).
* Ask the person only for credentials, physical actions (for example "tap the screen") and consequential
  decisions.

## Tasks (in priority order)

### 1. Map tiles for any city (main blocker)

`dashboard/basemap.py` hard-codes the PDOK BRT-Achtergrondkaart grey tiles (Dutch government, CC BY 4.0, no
key). **They cover the Netherlands only.** Outside it, PDOK returns HTTP 200 with a *blank white* tile (checked
over Paris), so `compose()` succeeds and the renderer draws an empty map instead of falling back to the radar.
For that reason `map = false` in `config.example.toml`.

Do:

* Add a `[map]` config section, for example:
  * `provider = "auto" | "pdok" | "osm" | "custom"`
  * `tile_url`, `attribution`, `max_zoom`
  * `auto`: PDOK if home is inside the Netherlands, otherwise OSM.
  Put `ATTRIBUTION` in the view model instead of importing it from `basemap.py`.
* Detect blank or uniform tiles: if a composed view is (nearly) all one value, treat it as missing so the
  radar is drawn.
* Provider notes (checked in December 2026):
  * **OpenStreetMap standard** (`https://tile.openstreetmap.org/{z}/{x}/{y}.png`): no key, but its usage policy
    requires a meaningful User-Agent with contact details (set `KD_CONTACT`; `sources/base.py` appends it),
    caching (already 30 days on disk), modest volume (about 4–12 tiles per new view; fine) and attribution
    "© OpenStreetMap contributors". It is colourful, so check legibility once converted to grey. Tune the
    lightening in `render.draw_map` (currently `0.88`) per provider.
  * **CARTO basemaps** (Positron) now return an "API KEY REQUIRED" image without a key. Don't use them
    without a key.
  * Stadia (Stamen Toner, ideal on e-ink) and Thunderforest need a key. Allow a key placeholder in `.env`
    if you support them.
* Tests: a provider chosen by location, blank-tile detection triggering the radar fallback, and the
  attribution rendered.

### 2. Address → coordinates (convenience; not at runtime)

Add a one-off CLI: `python -m dashboard geocode "<address>"`. It prints latitude, longitude and a suggested
IANA timezone, and writes `config.toml` only with `--write`.

* Nominatim works worldwide. Its policy: at most 1 request per second, a User-Agent with contact, no bulk use.
  PDOK Locatieserver is best for Dutch addresses.
* For the timezone, use an offline library such as `timezonefinder`, or ask the user.
* Never geocode automatically at runtime, and never commit the result.

### 3. Anonymous OpenSky budget (verify, then harden)

* `/states/all` with a bounding box under 25 square degrees costs 1 credit. At 300 s that is 288 of 400 per day.
* The route feature also calls `/tracks/all?icao24=…&time=0` once per new aircraft (`sources/aircraft_info.py`,
  `_lookup_track`). It is **not yet verified** whether tracks share the 400-credit bucket. One observation:
  `X-Rate-Limit-Remaining` read 396 after a tracks call while `/states` showed about 364, which suggests a
  separate bucket.
  * Verify this from the response headers.
  * Add a guard: at most one track lookup per aircraft refresh, and skip when the remaining credits are low.
  * Record `X-Rate-Limit-Remaining` from tracks in `/status`.
* A 429 on tracks currently only sets `last_error` and retries at the next refresh. Make it honour
  `X-Rate-Limit-Retry-After-Seconds`, as `sources/base.py` does for states.
* Check the bounding box near the poles and across the antimeridian (Fiji, Auckland, Alaska): `geo.bounding_box`
  must split or clamp, because OpenSky does not accept a box with lomin > lomax. Check the area stays under
  25 square degrees.

### 4. Locale and units

* `display.language` exists in config but is unused: all text is English. At minimum, document this. Better,
  move the strings and date formats into one place.
* Units are fixed: °C, km, km/h, plus ft and kt for aircraft. Add `units = "metric" | "imperial"`. Open-Meteo
  can return °F, but the unit guard in `sources/weather.py` currently expects °C. Optionally add a 12- or
  24-hour clock setting.
* Test southern and western hemisphere coordinates: compass directions, map projection, the bounding box and
  the radar.

### 5. Other screen sizes (optional, larger)

`render.py` hard-codes `W, H = 1072, 1448` and pixel values in `LAYOUT`; `[display] width/height` do nothing.
Supporting other Kindles means scaling the layout, and changing `EXPECT_W/H` in `kindle/etc/client.conf`.
The tests check blank side margins and 16 grey levels; keep those passing.

### 6. Repository hygiene

* Choose a code **LICENSE** (placeholder: `<LICENSE>`; not decided). The fonts are SIL OFL 1.1, with their
  licences in `fonts/`.
* Optionally add CI (`pytest` on push).
* Keep `preview/mock-*.png` as screenshots (sample data). `.gitignore` excludes `preview/live*` and
  `preview/kindle-*` because those can show a real location.

## Placeholders to fill in (by the person deploying)

| Where | Placeholder |
|---|---|
| `config.toml` (copied from `config.example.toml`) | `location.name/latitude/longitude/timezone`, `news.publisher/section/feed_url` |
| `kindle/etc/client.conf` | `SERVER_URL="http://<SERVER_LAN_IP>:8765/dashboard.png"` |
| `~/.ssh/config` | `Host kindle` → `HostName <KINDLE_LAN_IP>`, `User root`, `IdentityFile <YOUR_KEY>` |
| firewall | `sudo ufw allow from <KINDLE_LAN_IP> to any port 8765 proto tcp` |
| `.env` (optional) | `OPENSKY_CLIENT_ID`, `OPENSKY_CLIENT_SECRET`, `KD_CONTACT` |
| README | `<REPO_URL>`; LICENSE `<LICENSE>` |

## How to verify your work

1. `.venv/bin/pytest`: everything passes.
2. Render every mock scenario and look at them.
3. Live renders for at least three very different places. Use a temporary `config.toml`, never committed;
   `KD_CONFIG=/path/to/config.toml` selects it. For example:
   * London (51.5072, −0.1276, Europe/London)
   * New York (40.7128, −74.0060, America/New_York)
   * Sydney (−33.8688, 151.2093, Australia/Sydney)
   Check for each:
   * the map is real or the radar is shown, never blank;
   * the clock is local;
   * weather units are right;
   * `/status` shows sensible quotas and no errors.
4. Run `grep -rnE '192\.168|/home/|@gmail' .` and check for home coordinates before every commit.
5. Device changes only if the person has a Kindle. Ask them for the physical checks.

## Useful facts already established

* `adsb.lol` has a keyless positions API: `https://api.adsb.lol/v2/point/<lat>/<lon>/<radius_nm>`. It
  returned 32 aircraft in a test, with ODbL data. It's a possible alternative or fallback to OpenSky; not used.
  `api.airplanes.live` returned nothing in the same test.
* hexdb.io `GET /api/v1/route/icao/<CALLSIGN>` returns `{"route": "EGPH-EDDL"}`, which can be multi-leg
  (`A-B-C`). adsbdb.com `GET /v0/callsign/<CALLSIGN>` returns the airline and a route.
* The OurAirports CSV (`davidmegginson.github.io/ourairports-data/airports.csv`, public domain) is filtered to
  about 5.9k airports and cached at `var/cache/airports.json` for 90 days.
* The Kindle gotchas (overlay vs exclusive mode, the "Application Error" dialog, `xrefresh`, `fbink -e`
  segfaulting, powerd and the power button) are documented in `CLAUDE.md`. Don't rediscover them.
