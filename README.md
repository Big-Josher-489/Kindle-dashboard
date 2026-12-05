# Kindle e-ink dashboard

[![tests](https://github.com/Big-Josher-489/Kindle-dashboard/actions/workflows/tests.yml/badge.svg)](https://github.com/Big-Josher-489/Kindle-dashboard/actions/workflows/tests.yml)

A black-on-white e-ink dashboard for old e-readers. A small server on any always-on machine on your LAN
fetches the data and renders the whole page as a greyscale PNG **sized for each screen**. The e-reader runs
a small POSIX-sh loop that downloads the image once a minute and draws it with FBInk. Devices that can't be
jailbroken can open a web page instead.

The page shows a large clock, the date, local weather (Open-Meteo), one headline from an RSS feed of
your choice, and the **nearest tracked aircraft** (OpenSky): callsign, airline, type, observed take-off
airport and destination, distance, altitude and speed, drawn on a map (Netherlands) or a radar.

No accounts are needed: OpenSky is polled anonymously every 5 minutes. With a free OpenSky API
client in `.env` it switches to every 60 s.

Two layouts, chosen on the device when you start it:

| Portrait | Landscape |
|---|---|
| ![portrait sample](preview/mock-default.png) | ![landscape sample](preview/mock-landscape.png) |

*(Sample data. Every preview is bannered "SAMPLE DATA"; the live image never uses mock data.)*

> **Status / handoff:** this works end to end on one Kindle Paperwhite 4 in one city. Other devices are
> supported by detection but untested (see the table below). Work still open, such as map tiles outside the
> Netherlands, is described in **[HANDOFF.md](HANDOFF.md)**.

```
Server (systemd service or Docker, :8765)                 E-reader (/mnt/us/kindle-dashboard on Kindle)
  scheduler ── Open-Meteo   every 15 min  ┐                  dashboard-loop.sh (every minute)
            ── RSS feed     every 15 min  ├─ var/cache  ◄──  GET /dashboard.png?w=..&h=.. → validate → fbink
            ── OpenSky      5 min anon / 60 s OAuth2 ┘
  GET /dashboard.png?w=&h=  → renders for that screen (≈50–250 ms)
  GET /dashboard.html       → self-refreshing page for any browser
  GET /client/package/kindle.zip | kobo.zip  → USB install, server address filled in
```

## Device compatibility

| Device | How | Status |
|---|---|---|
| Kindle Paperwhite 4 (10th gen), FW 5.18.1 | jailbreak + KUAL/KMC + FBInk | **Tested**: start/stop, tap to exit, power button, boot start, update |
| Other jailbroken Kindles, FW 5.x (PW2/3/5, Voyage, Oasis, Basic, Scribe) | same | **Untested.** Screen size, touch and mode are detected; the image is rendered for the detected size. Run `dashctl doctor` and please report. |
| Kindles without touch (K4, Kindle Keyboard), FW < 5 | same; `SCREEN_MODE=legacy` | **Untested.** Exit with a page-turn button. |
| Kobo (with NickelMenu + FBInk) | `kobo.zip` package | **Experimental, untested** |
| Anything with a browser (unjailbroken Kindle, PocketBook, reMarkable, tablets) | `http://<SERVER_LAN_IP>:8765/dashboard.html` | Works in desktop browsers; e-reader browsers untested. The device sleeps as it normally would. |

Supported screen sizes: 300–4096 px, portrait. Below 70 % of the 1072×1448 design (for example 600×800),
the radar replaces the map and small text gets tight.

Please report devices with [the device report template](.github/ISSUE_TEMPLATE/device_report.md): paste
the output of `dashctl doctor`.

## Requirements

* **E-reader:** a jailbroken Kindle with KUAL or KMC and **FBInk**, or a Kobo with NickelMenu and FBInk.
  SSH is optional: you can install over USB.
* **Server:** Python 3.11+ (Linux with systemd user services), or Docker on anything (Raspberry Pi, NAS,
  macOS, Windows). It must be on the same LAN, awake, and on mains power.

## Server setup

```sh
git clone https://github.com/Big-Josher-489/Kindle-dashboard.git && cd Kindle-dashboard
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt -r requirements-dev.txt
.venv/bin/python -m dashboard setup        # asks for an address → writes config.toml (see below)
cp .env.example .env && chmod 600 .env     # optional: OpenSky credentials, contact
.venv/bin/pytest                           # tests use tests/test-config.toml
./deploy/install-service.sh                # systemd user service + lingering
```

`setup` geocodes your address with OpenStreetMap Nominatim (it asks first, because the address is sent to
nominatim.openstreetmap.org) and looks up the timezone. If you'd rather send nothing, run
`setup --lat <LAT> --lon <LON> --name "<NAME>" --timezone <TZ>`, or copy `config.example.toml` to
`config.toml` and replace every `"<...>"` placeholder yourself.

**Docker** instead of systemd:
```sh
.venv/bin/python -m dashboard setup         # or fill in config.toml by hand
$EDITOR docker-compose.yml                  # KD_PUBLIC_URL: http://<SERVER_LAN_IP>:8765
docker compose up -d
```

**Firewall** the port to your e-readers only (no router port forwarding is needed or wanted):
```sh
sudo ufw allow from <DEVICE_IP> to any port 8765 proto tcp
```

Open `http://<SERVER_LAN_IP>:8765/` on your computer: it shows the live image, sample previews and a
**Set up a device** section with the download links.

## Device setup

**Kindle over USB (no SSH needed):**
1. Download `http://<SERVER_LAN_IP>:8765/client/package/kindle.zip`. It already contains your server's address.
2. Connect the Kindle by USB and copy everything in the zip to the top level of the Kindle drive.
3. On the Kindle, open KUAL → **Dashboard** → **Check this device (doctor)**, then **Start dashboard
   (portrait)** or **Start dashboard (landscape)**. Without KUAL, use the Library items "Dashboard - Portrait",
   "Dashboard - Landscape" and "Dashboard - Stop" (they need KMC's SH_Integration).
4. Test the exit path first: tap the screen (non-touch models: press a page-turn button). The Kindle UI
   returns in about 10 s.

**Kindle over SSH:** set up key-based SSH with a `Host kindle` entry in `~/.ssh/config`
(`HostName <KINDLE_LAN_IP>`, `User root`, `IdentityFile <YOUR_KEY>`), then run:
```sh
SERVER_URL=http://<SERVER_LAN_IP>:8765/dashboard.png ./deploy/kindle-deploy.sh
```
This keeps an existing `etc/client.conf`, installs the KUAL menu and the Library scriptlets, and runs `doctor`.

**Kobo (experimental):** download `kobo.zip` and copy its `.adds` folder to the Kobo. NickelMenu then
shows "Dashboard - Portrait/Landscape/Stop/Doctor". Read `INSTALL.txt` inside the zip.

**Any browser:** open `http://<SERVER_LAN_IP>:8765/dashboard.html`. It requests an image for the
browser's own screen size and refreshes every minute. Hold the device sideways (window wider than tall) for
the landscape layout.

## Daily use

| What | How |
|---|---|
| Start | KUAL → Dashboard → **Start dashboard (portrait / landscape)**, Library → **Dashboard - Portrait** / **Dashboard - Landscape**, or `ssh kindle sh /mnt/us/kindle-dashboard/bin/dashctl start [portrait\|landscape]` |
| Stop / back to the Kindle | **Tap the screen**, KUAL → **Stop**, or `dashctl stop`. Home returns in about 10 s (overlay mode, the default). In exclusive mode it takes about 75 s. |
| Check the device | KUAL → **Check this device**, or `dashctl doctor` |
| Status / logs | `dashctl status` · `dashctl logs 50` |
| Update the client | KUAL → **Update client from server**, or `dashctl update` (checks the SHA-256, keeps your `client.conf`, makes a backup) |
| Emergency UI restore | KUAL → **Restore Kindle UI**, or `dashctl restore`. As a last resort, hold the power button for about 40 s to reboot; the dashboard does not autostart unless boot start is enabled. |
| Desktop preview | `http://<SERVER_LAN_IP>:8765/` (live), `/?mock=long\|empty\|missing\|stale\|night` (SAMPLE data) |
| Server status | `curl -s localhost:8765/status \| python3 -m json.tool` (shows each device's last request and size) |
| Server logs | `journalctl --user -u kindle-dashboard -f` (or `docker compose logs -f`) |
| Restart server | `systemctl --user restart kindle-dashboard` (after editing code or config) |

**The server must stay awake and on the LAN.** If it sleeps, the e-reader keeps the last good image with an
**OFFLINE since HH:MM** bar and recovers by itself. On a laptop, disable idle suspend on AC and set
`HandleLidSwitch=ignore` (logind) if the lid will be closed.

**Power button (Kindle):** in overlay mode the power button works normally. Drawing pauses on the sleep
screen, and waking triggers a full redraw. The dashboard keeps the Kindle awake by resetting powerd's idle
timer each minute. In exclusive mode `preventScreenSaver=1` is used, and powerd ignores the button.

**Power:** this is a plugged-in mode. Wi-Fi stays on and the screen updates every minute, so on battery the
device lasts days, not weeks. The footer shows the battery level.

## Configuration

* **`config.toml`** (server, gitignored; written by `setup` or copied from `config.example.toml`): location
  name, coordinates and timezone, RSS feed, intervals, aircraft radius, map on/off. Placeholders (`"<...>"`)
  are refused at startup.
  * **Layouts** (`[display]`):
    * Portrait (1072×1448 design) stacks the clock, weather, news and aircraft.
    * Landscape (1448×1072 design) puts the clock and an enlarged news story on the left, and the weather
      above the aircraft and its map on the right.
    * The device picks the layout with the launcher item it was started from. It remembers the choice in
      `etc/orientation`, and boot start uses it. `orientation` here is only the default for clients that
      don't say.
    * The server rotates landscape pages into the device's portrait framebuffer, so the client needs no
      rotation support. `landscape_turn = "left"` means the device is turned counter-clockwise; use
      `"right"` if landscape appears upside down.
    * Known limitation: the client's own text messages ("OFFLINE since…", "Returning to Kindle…") are drawn
      in portrait, so they appear sideways in landscape.
* **`.env`** (server, gitignored, mode 600), all optional:
  * `OPENSKY_CLIENT_ID` / `OPENSKY_CLIENT_SECRET`: create an API client at opensky-network.org → Account →
    API Client. Polling then switches from 300 s to 60 s (about 1,440 of 4,000 daily credits).
  * `KD_CONTACT`: a URL or e-mail added to the HTTP User-Agent (Nominatim and some map services require one).
  * `KD_PUBLIC_URL`: the address devices use for this server, if it can't be detected (Docker, reverse proxy).
* **`etc/client.conf`** (on the device; editable over USB). Most values are `auto`, filled in from what
  `dashctl doctor` detects and writes to `etc/device.conf`:
  * `SERVER_URL`, the full-refresh cadence (default every 30 updates) and the offline-banner threshold.
  * `SCREEN_W` / `SCREEN_H`: auto-detected.
  * `EXIT_ON_INPUT`: tap, or a page-turn button on models without touch.
  * `SCREEN_MODE`:
    * `overlay` (Kindle FW 5.x default): the Kindle UI keeps running underneath, parked on a blank webview as
      Jobman does. Only the status bar is paused. Exit takes about 10 s. If the blank page doesn't come up,
      the client falls back to `exclusive`.
    * `exclusive`: the Kindle UI (`framework`) and `pillow` are stopped, so nothing can draw over the
      dashboard. Exit takes about 75 s.
    * `legacy` (FW < 5, untested) or `pause` (Kobo, experimental).
  Give the server a DHCP reservation so `SERVER_URL` keeps working.

## Update / uninstall

```sh
git pull && systemctl --user restart kindle-dashboard        # server
ssh kindle sh /mnt/us/kindle-dashboard/bin/dashctl update      # Kindle: or KUAL → Update, or ./deploy/kindle-deploy.sh

./deploy/kindle-uninstall.sh                                  # Kindle: stop, restore UI, remove files, scriptlets, KUAL menu
systemctl --user disable --now kindle-dashboard && rm ~/.config/systemd/user/kindle-dashboard.service
systemctl --user daemon-reload
sudo ufw delete allow from <DEVICE_IP> to any port 8765 proto tcp
```

## Optional: start on boot

Enable this only after manual start and stop work reliably:
```sh
ssh kindle /mnt/us/kindle-dashboard/bin/dashctl boot enable      # status | disable
```
This installs one upstart file, `/etc/upstart/kindle-dashboard.conf`. It is the only change to the root
filesystem, and `boot disable` and uninstall remove it. The job starts the dashboard 60 s after the Kindle UI
is ready, so the normal UI always comes up first. To skip one boot without SSH, create the file
`kindle-dashboard/DISABLE_AUTOSTART` over USB.

## Backup and rollback

* **Kindle:** every deploy and `dashctl update` saves the previous client as `/mnt/us/kindle-dashboard-backup.tar`. To roll back:
  ```sh
  ssh kindle 'sh /mnt/us/kindle-dashboard/bin/dashctl stop; cd /mnt/us && rm -rf kindle-dashboard && tar -xf kindle-dashboard-backup.tar'
  ```
* **Server:** `git checkout <rev> && systemctl --user restart kindle-dashboard`. Keep copies of `config.toml` and
  `.env`; they are not in git.
* **Caches:** `var/cache/` holds the last good feed data (with its real fetch time), aircraft lookups and
  map tiles. It is safe to delete.

## Behaviour and data notes

* **Clock:** the server renders the current minute (in the configured `location.timezone` via the tz
  database, so DST is handled). The Kindle requests a new image 2 s after each minute boundary.
* **Refresh:** non-flashing GL16 updates every minute, plus a full GC16 flash on start, every
  30 updates, after a wake-up, and after an outage, to control ghosting.
* **Weather (Open-Meteo):** current temperature, condition, feels-like, today's high and low, and a
  12-hour precipitation-probability chart with a plain rain outlook. The "as of" time is the model's
  15-minute interval.
* **News:** title and description come verbatim from the feed (HTML tags stripped), with the
  publisher and the feed's publication time.
* **Aircraft (OpenSky `/states/all`):**
  * The query uses a bounding box just around the search circle (about 0.5 × 0.8 degrees for 25 km at
    52° N), which costs 1 credit. Anonymous polling every 300 s = 288 of the 400 daily anonymous credits.
  * Aircraft are dropped if they report `on_ground`, have missing or invalid coordinates, or
    have a position older than 60 s at response time.
  * The nearest remaining aircraft within 25 km is chosen by great-circle distance.
  * **Position** is the distance and compass direction *from home*. **Heading** is the aircraft's
    own track. The radar shows both: the dot or line for where it is, the plane's nose for where it is going.
  * The ICAO24 hex code is shown when there is no callsign.
  * **Details and photo** (`details_lookup`, `photos` in `config.toml`): once per new aircraft, the server
    looks up its transponder address in public databases:
    * **adsbdb.com** (fallback **hexdb.io**) gives type, registration and registered operator.
    * The **adsbdb.com callsign** lookup gives the airline and the route that callsign is listed for.
    * **airport-data.com** can supply a photo of that specific airframe (`photos = true`); it is not rendered
      at the moment (the map/radar took its place).
    Results are cached in `var/cache/aircraft-info/` (30 days; failed lookups retried after a day), so the
    render path never waits on the network. Until a lookup completes the section says "Looking up aircraft
    details…".
  * **Map** (`map = true`; **Netherlands only for now**, see HANDOFF.md): a real map of the area (PDOK
    BRT-Achtergrondkaart, grey version; © Kadaster, CC BY 4.0, no API key),
    with home, the aircraft (nose along its track) and a line between them, plus a scale bar and north arrow.
    The view is centred between home and the aircraft, zoomed as close as fits both. Tiles are cached in
    `var/cache/tiles/` for 30 days, and are fetched at startup and after each aircraft update, never while
    rendering. If a tile is missing, the radar drawing is shown instead. Turn it off with `map = false`.
  * **From / To:** callsign route databases list the route a flight number is *usually* flown, and can be
    wrong for today's flight. For example, EWG5N was listed as Palma → Berlin while it was flying
    Edinburgh → Düsseldorf. So:
    * **From** is *observed*: OpenSky's track for the current flight (`/tracks/all`, once per flight) shows
      where it took off. If the track starts on or near the ground (≤ 1,500 m), the nearest airport within
      10 km is the departure. Airport positions come from OurAirports (public domain, cached and refreshed
      every 90 days).
    * **To** comes from a route database (hexdb.io, then adsbdb.com) **only if that database's origin is the
      observed departure** (multi-leg routes are matched leg by leg), and only if the live position and
      heading fit. Otherwise it reads "To: not known".
    * If the take-off wasn't seen (the track starts in the air), the row reads "Route: not known (take-off
      not seen)". No route is guessed.
  * To fit all of this, Position and Heading share one row; the registration sits beside the callsign.
  * A negative barometric altitude, which happens near the ground when pressure is high, is shown as
    "near ground level (baro −206 m)".
* **Failures:** each source keeps its last valid data. Sources retry with exponential backoff and
  honour `Retry-After`, `X-Rate-Limit-Retry-After-Seconds` and `X-RateLimit-Reset`.
  Data older than the configured limit gets a **STALE · age** tag; data that was never fetched
  shows "… unavailable — retrying". Mock data exists only at `/preview/mock.png` and is
  bannered "PREVIEW · SAMPLE DATA · NOT LIVE".
* **Kindle client:**
  * Downloads go to RAM (`/tmp`), are validated (PNG signature, 1072×1448 IHDR, SHA-256 from the
    server header, not mock), then atomically replace `current.png`.
  * A `flock` prevents a second instance. Logs rotate at 256 KB in RAM; a small persistent event log
    is kept at `/mnt/us/kindle-dashboard/logs/events.log`.
  * When Wi-Fi drops, the client asks the connection manager to reconnect.
  * Pressing the power button (screensaver) pauses drawing. Waking the Kindle triggers an immediate full redraw.
  * On exit, the status bar or UI, the screensaver setting and the Home screen are restored, followed by a full
    X redraw (`xrefresh`). This also works after a crash: `dashctl stop` restores leftover state.

Code: [MIT](LICENSE). Fonts: Inter and Source Serif 4, both under the SIL Open Font License 1.1 (see `fonts/`).
Data: © Open-Meteo.com (CC BY 4.0), your chosen news feed (its own terms), OpenSky Network, adsbdb.com,
hexdb.io, OurAirports (public domain), PDOK/Kadaster maps (CC BY 4.0). Aircraft photos (optional) © their
photographers via airport-data.com. Respect each provider's terms; this is meant for a private display.
