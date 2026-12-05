# Handoff: make the Kindle dashboard work for any city

Repository: https://github.com/Big-Josher-489/Kindle-dashboard

You are picking up a working project. Read this file, then `CLAUDE.md` (device facts and rules), then
`README.md` (setup and behaviour). Run the tests before changing anything:

```sh
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt -r requirements-dev.txt
.venv/bin/pytest          # 77 tests; they use tests/test-config.toml, not config.toml (busybox needed for the shell tests)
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

**Device portability (done; see "Device portability" below):**

* images rendered for any screen size;
* device detection (`dashctl doctor`);
* a Kindle/Kobo platform layer;
* USB install packages, the KUAL menu and `dashctl update`;
* a browser page;
* Docker;
* the `setup` wizard.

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

### 2. Address → coordinates (mostly done)

**Done:** `python -m dashboard setup` (`dashboard/setup.py`):

* It geocodes with Nominatim after asking, since the address leaves the machine, and gets the timezone from
  Open-Meteo `timezone=auto`.
* It writes `config.toml` from `config.example.toml`, setting `map = true` only inside the Netherlands.
* `--lat/--lon/--timezone/--yes` make it non-interactive and send nothing.
* Tests mock both services.

**Still to do:**

* Pick the most specific place name more cleverly: the name is "<city> <suburb>" and may be long.
* When task 1 adds `[map] provider`, set it in `setup` instead of the NL check.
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

### 5. Screen sizes: a real compact layout (optional)

Any portrait size from 300 to 4096 px is now served: the 1072×1448 design is scaled to fit, letterboxed in
white, sharpened when enlarged, and snapped to 16 greys. Below `COMPACT_SCALE` (0.7) the radar replaces the
map. On 600×800 (Kindle 4, Basic 2014) everything fits, but small text is about 9–10 px high.

Better: a second `LAYOUT` for screens below about 800 px wide, with fewer rows in the aircraft section and
one news line, rendered natively instead of scaled. `[display] width/height` in `config.toml` are still
unused: the device sends its size with each request.

### 6. Landscape layout (implemented December 2026)

* `render.render(model, "landscape")` draws a 1448×1072 page: clock, date and an enlarged news story on the
  left; compact weather above the aircraft (stacked: map, then details) on the right. Sections draw into a
  `Frame(l, r)`, so portrait and landscape share the same section code.
* Devices always get a portrait framebuffer image: `for_device` rotates the page by
  `[display] landscape_turn` ("left" = device turned counter-clockwise). `?upright=1` returns it unrotated
  (browsers, the index page). The browser page picks landscape when its window is wider than tall.
* The client sends `&orientation=` from `etc/orientation`, which `dashctl start portrait|landscape` writes
  (KUAL, Library and NickelMenu items). If the dashboard is running, it switches layout within seconds (USR1).
* **Tested on a PW4** (personal copy): both layouts, and switching between them, verified by framebuffer
  captures. **Not tested:** `landscape_turn = "right"`, the KUAL/NickelMenu items, other screen sizes on a
  device (pytest covers 600×800 to 1860×2480).
* Known limitation: the client's own FBInk messages ("OFFLINE since…", "Returning to Kindle…") are drawn in
  portrait, so they appear sideways in landscape. Fix: pass FBInk's rotation option when
  `etc/orientation` is landscape.

### 7. Repository hygiene

* Code licence: **MIT** (`LICENSE`). The fonts are SIL OFL 1.1, with their licences in `fonts/`.
* CI: `.github/workflows/tests.yml` runs BusyBox `sh -n` on the client scripts and `pytest` on every push
  and pull request.
* Keep `preview/mock-*.png` as screenshots (sample data). `.gitignore` excludes `preview/live*` and
  `preview/kindle-*` because those can show a real location.

## Device portability (implemented December 2026)

Goal: the same client on every jailbroken Kindle (and, experimentally, Kobo), installable without SSH, plus a
browser page for everything else.

| Piece | Where | Tested how |
|---|---|---|
| Size-aware rendering (`?w=&h=`), 400 on bad sizes | `render.parse_size/fit_to_screen/render_png`, `app.py` | pytest: 7 real screen sizes, 16 greys, white margins, map → radar below 0.7 |
| Browser page that sizes itself | `/dashboard.html` | pytest; desktop browser |
| Client update | `/client/version`, `/client/kindle-client.tar` (SHA-256 header; never contains `client.conf`), `dashctl update` | pytest; **on the PW4**: up to date, `--force`, local edit replaced, `client.conf` kept, backup written |
| USB packages with the server address filled in | `/client/package/{kindle,kobo}.zip`, `python -m dashboard package`, `client_files.package_zip` | pytest (contents, URL injection refused, `KD_PUBLIC_URL`) |
| Detection → `etc/device.conf` | `common.sh: kd_detect` (screen via `eips -i`, then `fbink -e`, then `/sys/.../modes`; touch or key input from `/proc/bus/input/devices`; downloader curl or BusyBox wget; mode; boot) | busybox pytest with stubs (PW4 and K4 input lists, landscape → portrait); **on the PW4**: correct values |
| Platform layer | `bin/platform-kindle.sh` (verified Kindle behaviour moved unchanged, plus an overlay → exclusive fallback and a `legacy` branch for FW < 5), `platform-kobo.sh`, `platform-unknown.sh` | **On the PW4**: start (overlay), framebuffer capture showed the live dashboard, `dashctl stop` returned Home in 6 s (screen captured). Not tested: the fallback, legacy, Kobo. |
| `dashctl doctor` / auto-detection on the first start after install or update | `bin/dashctl` | on the PW4 |
| KUAL menu, launcher, NickelMenu entries | `kindle/extensions/kindle-dashboard/`, `bin/kual.sh`, `kindle/kobo/nm/` | **not tested on a device** (the test PW4 has no KUAL) |
| Docker | `Dockerfile`, `docker-compose.yml`, `KD_PUBLIC_URL` | image built and run: health check, sized render, package URL, runs as uid 10001 |
| Setup wizard | `python -m dashboard setup` | pytest with mocked HTTP |
| Device report template | `.github/ISSUE_TEMPLATE/device_report.md` | n/a |

Open items, by value:

1. **Kindle models other than the PW4:**
   * Get `dashctl doctor` output from real devices: PW2/3/5, Oasis, Basic, Scribe, K4.
   * The parts most likely to differ: the touch device name regex (`touch_device`), the `eips -i` output
     format, whether `com.lab126.webview` exists (otherwise the fallback should switch to exclusive), FBInk's
     path, and on old firmware the absence of `lipc-wait-event` and `setsid`.
   * Scribe (1860×2480) has a pen digitiser as a second input device: check which one `touch_device` picks.
2. **KUAL:** check `menu.json` on a device with KUAL. Item `params` use the fixed path `/mnt/us/kindle-dashboard`.
3. **Kobo:** completely untested.
   * After SIGCONT, Nickel may need a repaint (a page turn).
   * The Wi-Fi power-down after idle is not prevented.
   * Kobos need an FBInk binary (KOReader/KFMon ship one).
   * Rotation: some Kobos report landscape framebuffers. `detect_screen` swaps to portrait, but FBInk may need
     `-r` or `--rotate`. Check a capture.
4. **Non-touch Kindles:**
   * The page-turn key device is detected from `/proc/bus/input/devices`; power keys are excluded.
   * The footer hint becomes "Press a button to exit".
   * `legacy` mode (`/etc/init.d/framework`) is a best guess from community notes: verify it, or say clearly
     that FW < 5 is unsupported.
5. **PocketBook / reMarkable:** browser page only. A native client would need its own `platform-*.sh`
   (PocketBook has no FBInk build by default; reMarkable needs rm2fb on the rM2). Out of scope unless someone
   with the device helps.

Rules that still apply: device features are detected, never assumed. A detected value goes to `device.conf`
and can be overridden in `client.conf`. Untested paths must say so in comments, docs and logs.

## Placeholders to fill in (by the person deploying)

| Where | Placeholder |
|---|---|
| `config.toml` (copied from `config.example.toml`) | `location.name/latitude/longitude/timezone`, `news.publisher/section/feed_url` |
| `kindle/etc/client.conf` | `SERVER_URL="http://<SERVER_LAN_IP>:8765/dashboard.png"` (the USB packages from the server fill it in) |
| `docker-compose.yml` | `KD_PUBLIC_URL: "http://<SERVER_LAN_IP>:8765"` |
| `~/.ssh/config` | `Host kindle` → `HostName <KINDLE_LAN_IP>`, `User root`, `IdentityFile <YOUR_KEY>` |
| firewall | `sudo ufw allow from <DEVICE_IP> to any port 8765 proto tcp` (each e-reader) |
| `.env` (optional) | `OPENSKY_CLIENT_ID`, `OPENSKY_CLIENT_SECRET`, `KD_CONTACT` |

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
6. Client changes: `busybox sh -n kindle/bin/*.sh kindle/bin/dashctl`. Bump `kindle/VERSION` so devices
   re-run detection and `dashctl update` notices. On a device, test from a temporary folder (`KD_HOME` comes
   from the script's location; set `KD_RUN=/tmp/<other>` so it doesn't collide with a running install).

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
