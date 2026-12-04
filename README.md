# Kindle e-ink dashboard

A black-on-white e-ink dashboard for a jailbroken **Kindle Paperwhite 4** (1072×1448). A small
server on any always-on Linux machine on your LAN fetches the data and renders the whole page as a
greyscale PNG. The Kindle runs a small POSIX-sh loop that downloads the image once a minute and draws
it with FBInk.

The page shows a large clock, the date, local weather (Open-Meteo), one headline from an RSS feed of
your choice, and the **nearest tracked aircraft** (OpenSky): callsign, airline, type, observed take-off
airport and destination, distance, altitude and speed, drawn on a map (Netherlands) or a radar.

No accounts are needed: OpenSky is polled anonymously every 5 minutes. With a free OpenSky API
client in `.env` it switches to every 60 s.

![sample](preview/mock-default.png)
*(Sample data. Every preview is bannered "SAMPLE DATA"; the live image never uses mock data.)*

> **Status / handoff:** this works end to end on one Kindle in one city. Making it work cleanly for any
> city (map tiles outside the Netherlands, address lookup, and so on) is described in **[HANDOFF.md](HANDOFF.md)**.

```
Server (systemd user service, :8765)                      Kindle (root, /mnt/us/kindle-dashboard)
  scheduler ── Open-Meteo   every 15 min  ┐                  dashboard-loop.sh (every minute)
            ── RSS feed     every 15 min  ├─ var/cache  ◄──  curl /dashboard.png → validate → fbink
            ── OpenSky      5 min anon / 60 s OAuth2 ┘
  GET /dashboard.png  → renders now (≈50 ms)
```

## Requirements

* **Kindle:** Paperwhite 4 (other models need layout work), jailbroken, with KUAL/KMC, **FBInk**, and an SSH
  server (for example Jobman's Wi-Fi SSH) so you can deploy over the LAN. The client was developed on
  firmware 5.18.1; see CLAUDE.md for the device facts it relies on.
* **Server:** Linux with Python 3.11+ and systemd (user services), on the same LAN, awake and on mains power.

## Setup

```sh
git clone <REPO_URL> kindle-eink-dashboard && cd kindle-eink-dashboard
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt -r requirements-dev.txt
cp config.example.toml config.toml && $EDITOR config.toml     # replace every "<...>" placeholder
cp .env.example .env && chmod 600 .env                         # optional: OpenSky credentials, contact
.venv/bin/pytest                                               # tests use tests/test-config.toml
.venv/bin/python -m dashboard render --mock default -o /tmp/mock.png   # SAMPLE preview
.venv/bin/python -m dashboard render --live -o /tmp/live.png           # one-off live render
./deploy/install-service.sh                                    # systemd user service + lingering
```

Firewall the port to the Kindle only (no router port forwarding is needed or wanted):
```sh
sudo ufw allow from <KINDLE_LAN_IP> to any port 8765 proto tcp
```

Kindle side:
1. Set up key-based SSH to the Kindle and add a `Host kindle` entry for it in `~/.ssh/config`
   (`HostName <KINDLE_LAN_IP>`, `User root`, `IdentityFile <YOUR_KEY>`). The deploy scripts use the alias
   `kindle`; override it with `KINDLE=<alias>`.
2. In `kindle/etc/client.conf` set `SERVER_URL="http://<SERVER_LAN_IP>:8765/dashboard.png"`. The client
   refuses to start while the placeholder is still there.
3. Run `./deploy/kindle-deploy.sh`. This copies the client to `/mnt/us/kindle-dashboard` and installs the Library
   scriptlets "Dashboard - Start" and "Dashboard - Stop".
4. Test the exit path first: start from the Library, then tap the screen. Home should return in about 10 s.

## Daily use

| What | How |
|---|---|
| Start on the Kindle | Library → **Dashboard - Start**, or `ssh kindle /mnt/us/kindle-dashboard/bin/dashctl start` |
| Stop / back to Kindle | **Tap the screen**, or `ssh kindle /mnt/us/kindle-dashboard/bin/dashctl stop`. Home returns in about 10 s (overlay mode, the default). In exclusive mode it takes about 75 s. |
| Status / logs | `ssh kindle /mnt/us/kindle-dashboard/bin/dashctl status` · `… dashctl logs 50` |
| Emergency UI restore | `ssh kindle /mnt/us/kindle-dashboard/bin/dashctl restore`. As a last resort, hold the power button for about 40 s to reboot; the dashboard does not autostart unless boot start is enabled. |
| Desktop preview | `http://<SERVER_LAN_IP>:8765/` (live), `/?mock=long\|empty\|missing\|stale\|night` (SAMPLE data) |
| Server status | `curl -s localhost:8765/status \| python3 -m json.tool` |
| Server logs | `journalctl --user -u kindle-dashboard -f` |
| Restart server | `systemctl --user restart kindle-dashboard` (after editing code or config) |

**The server must stay awake and on the LAN.** If it sleeps, the Kindle keeps the last good image with an
**OFFLINE since HH:MM** bar and recovers by itself. On a laptop, disable idle suspend on AC and set
`HandleLidSwitch=ignore` (logind) if the lid will be closed.

**Power button:** in overlay mode the power button works normally. Drawing pauses on the sleep screen, and
waking triggers a full redraw. The dashboard keeps the Kindle awake by resetting powerd's idle timer each minute.
In exclusive mode `preventScreenSaver=1` is used, and powerd ignores the button.

**Power:** this is a plugged-in mode. Wi-Fi stays on and the screen updates every minute, so on battery the
Kindle lasts days, not weeks. The footer shows the battery level.

## Configuration

* **`config.toml`** (server, gitignored; copied from `config.example.toml`): location name, coordinates and
  timezone, RSS feed, intervals, aircraft radius, map on/off. Placeholders (`"<...>"`) are refused at startup.
  Get coordinates from any map (right-click → coordinates), or see HANDOFF.md for planned address lookup.
* **`.env`** (server, gitignored, mode 600), all optional:
  * `OPENSKY_CLIENT_ID` / `OPENSKY_CLIENT_SECRET`: create an API client at opensky-network.org → Account →
    API Client. Polling then switches from 300 s to 60 s (about 1,440 of 4,000 daily credits).
  * `KD_CONTACT`: a URL or e-mail added to the HTTP User-Agent (some map and geocoding services require one).
* **`kindle/etc/client.conf`** (Kindle): `SERVER_URL`, full-refresh cadence (default every 30 updates),
  tap-to-exit, offline-banner threshold, and `SCREEN_MODE`:
  * `overlay` (default): the Kindle UI keeps running underneath, parked on a blank webview as Jobman does.
    Only the status bar is paused. Exit takes about 10 s.
  * `exclusive`: the Kindle UI (`framework`) and `pillow` are stopped, so nothing can draw over the dashboard.
    Exit takes about 75 s. After editing, run `./deploy/kindle-deploy.sh`.
  Give the server a DHCP reservation so `SERVER_URL` keeps working.

## Update / uninstall

```sh
git pull && systemctl --user restart kindle-dashboard        # server
./deploy/kindle-deploy.sh                                     # Kindle (backs up first; reloads if running)

./deploy/kindle-uninstall.sh                                  # Kindle: stop, restore UI, remove files + scriptlets
systemctl --user disable --now kindle-dashboard && rm ~/.config/systemd/user/kindle-dashboard.service
systemctl --user daemon-reload
sudo ufw delete allow from <KINDLE_LAN_IP> to any port 8765 proto tcp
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

* **Kindle:** every deploy saves the previous client as `/mnt/us/kindle-dashboard-backup.tar`. To roll back:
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

Fonts: Inter and Source Serif 4, both under the SIL Open Font License 1.1 (see `fonts/`).
Data: © Open-Meteo.com (CC BY 4.0), your chosen news feed (its own terms), OpenSky Network, adsbdb.com,
hexdb.io, OurAirports (public domain), PDOK/Kadaster maps (CC BY 4.0). Aircraft photos (optional) © their
photographers via airport-data.com. Respect each provider's terms; this is meant for a private display.
