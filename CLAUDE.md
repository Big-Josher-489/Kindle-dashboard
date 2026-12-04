# Kindle Dashboard — project notes

**New agent? Read HANDOFF.md first** (goal: make this work for any city with anonymous OpenSky).

Self-hosted e-ink dashboard. A **Linux server on the LAN renders** a finished 1072×1448 greyscale PNG
(FastAPI + Pillow); the **Kindle Paperwhite 4** (developed on FW 5.18.1.1.1 with the SpiderCat
jailbreak, KMC/hdnext, KPM and Jobman) downloads it every minute over the LAN and shows it with FBInk.

## Layout
- `dashboard/` – backend. `app.py` (FastAPI + background scheduler), `sources/` (weather =
  Open-Meteo, news = RSS, aircraft = OpenSky, `aircraft_info.py` = type/airline/photo lookup by
  ICAO24 via adsbdb/hexdb/airport-data, cached in var/cache/aircraft-info), `model.py` (view model), `render.py` (layout),
  `icons.py` (drawn monochrome icons), `basemap.py`
  (PDOK grey map tiles → aircraft map, cached in var/cache/tiles), `mock.py` (SAMPLE data only), `geo.py`, `config.py`.
- `config.example.toml` → copy to `config.toml` (gitignored): location, feed, intervals. `"<...>"`
  placeholders are refused by `load_config`. `.env` (gitignored, optional): `OPENSKY_CLIENT_ID/SECRET`,
  `KD_CONTACT`. Tests use `tests/test-config.toml` (never the user's config).
- `kindle/` – everything deployed to `/mnt/us/kindle-dashboard` (+ `kindle/documents/*.sh`
  Library scriptlets → `/mnt/us/documents`).
- `deploy/` – `kindle-deploy.sh`, `kindle-uninstall.sh`, systemd user unit + installer.
- `fonts/` – Inter + Source Serif 4 (SIL OFL 1.1, licences alongside).
- `preview/` – rendered previews (mock-*.png are SAMPLE data and say so on the image).

## Commands
```sh
.venv/bin/pytest                                   # tests (geo, selection, backoff, DST, layout, API)
.venv/bin/python -m dashboard render --mock long -o preview/mock-long.png   # SAMPLE preview
.venv/bin/python -m dashboard render --live -o /tmp/live.png                # one-off live render
.venv/bin/python -m dashboard fetch                # fetch feeds once, print parsed data
systemctl --user restart kindle-dashboard          # after editing code/config
journalctl --user -u kindle-dashboard -f           # server logs
curl -s localhost:8765/status | jq                 # feed freshness / errors / quota
./deploy/kindle-deploy.sh                          # push client + scriptlets to the Kindle
ssh kindle /mnt/us/kindle-dashboard/bin/dashctl {start|stop|status|logs|restore|env}
```
Desktop preview: http://localhost:8765/ (live) and `/?mock=long|empty|missing|stale|night`.

## Kindle facts (verified on the device)
- SSH: Jobman's dropbear on port 22, root. Keys go in
  `/mnt/us/jobman/ssh/etc/dropbear/authorized_keys` (use your own key; the deploy
  scripts expect an ssh alias `kindle` in `~/.ssh/config`, override with `KINDLE=`). scp/SFTP work; deploy uses tar-over-ssh anyway.
- Framebuffer 1072×1448 visible, 1088 stride, 8 bpp grey, rotate=3. Capture:
  `ssh kindle 'dd if=/dev/fb0 bs=1088 count=1448' > fb.raw` → crop width to 1072.
- FBInk 1.25.0 (armhf) at `/var/local/kmc/kindlehf/bin/fbink`. `fbink -e` segfaults on this
  build — don't use it.
- `/tmp` → `/var/tmp` is tmpfs (RAM): runtime files live in `/tmp/kindle-dashboard`.
- Screen takeover has two modes (`SCREEN_MODE` in kindle/etc/client.conf):
  - **overlay** (default): `stop statusbar` + `appmgrd start app://com.lab126.webview/?url=x`
    (inert blank page, as Jobman does) + `preventScreenSaver 1`. Exit: `start statusbar`, open
    Home, `DISPLAY=:0 xrefresh`. ~10 s.
  - **exclusive**: `stop framework` then `stop pillow`. Exit: `start pillow`, `start framework`,
    wait for appmgrd to auto-launch KPPMainApp (~60 s), only open Home if another app is in front,
    then `xrefresh`. ~75 s.
  - Gotchas found on FW 5.18.1: stopping the framework makes appmgrd queue an "Application
    Error" alert in pillow (hence the pillow restart); sending "go home" before KPPMainApp is up
    also raises that alert; the UI only repaints damaged regions after a restart (hence xrefresh);
    `com.lab126.booklet.home` only registers once Home is opened, so don't wait for it.
- Scriptlets run via KMC `sh_integration_launcher` (`sh -l script`) as root; `# DontUseFBInk`
  stops it piping our output onto the screen. Detach with `setsid` (as Jobman does).
- Touchscreen `/dev/input/event2` (goodix-ts) can be read while X runs → tap-to-exit.
- Root fs is 94 % full; avoid writing there (only the optional boot job does).

## Rules for changes
- Never show mock data on `/dashboard.png`; mock models set `mock=True` → banner; the client
  also rejects `X-Dashboard-Mock: 1`.
- Routes: "From" must be the take-off airport observed in the OpenSky track; "To" only from a route
  database whose origin matches that airport (see `aircraft_info.py`). Never show a database route
  on its own: they list usual routes, not today's (EWG5N was listed PMI→BER while flying EDI→DUS).
- Keep OpenSky anonymous polling ≥ 300 s (400 credits/day; bbox < 25 sq° = 1 credit).
- After any layout change: render all mock scenarios and look at them; `pytest` checks the
  side margins stay blank and only 16 grey levels are used.
- Kindle scripts are BusyBox `sh`: no bash-isms; `sh -n` them before deploying.
