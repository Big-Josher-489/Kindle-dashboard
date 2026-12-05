"""FastAPI server: background feed refresh + on-demand PNG rendering.

Endpoints
  GET /dashboard.png      live image for the Kindle (never mock data)
  GET /preview/mock.png   SAMPLE-data image (?scenario=default|long|empty|missing|stale|night)
  GET /status             JSON: per-source freshness, errors, next refresh
  GET /healthz            liveness probe
  GET /                   desktop preview page
"""

from __future__ import annotations

import asyncio
import hashlib
import html
import logging
import os
import time
from contextlib import asynccontextmanager
from datetime import datetime

import httpx
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response

from .basemap import TileCache, plan_view
from . import client_files
from .config import CACHE_DIR, Config, load_config
from .mock import SCENARIOS, build_mock_model
from .model import build_live_model
from .render import ORIENTATIONS, parse_size, render_png
from .sources.aircraft import AircraftSource
from .sources.aircraft_info import AircraftInfo
from .sources.news import NewsSource
from .sources.weather import WeatherSource

log = logging.getLogger("dashboard")

SCHEDULER_TICK = 5.0  # seconds between due-checks


class Runtime:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.sources = {
            "weather": WeatherSource(cfg, CACHE_DIR),
            "news": NewsSource(cfg, CACHE_DIR),
            "aircraft": AircraftSource(cfg, CACHE_DIR),
        }
        self.info = AircraftInfo(CACHE_DIR, cfg.aircraft.details_lookup, cfg.aircraft.photos)
        self.tiles = TileCache(CACHE_DIR) if cfg.aircraft.map else None
        self.started = time.time()
        self.images_served = 0
        self.last_client: dict | None = None
        self._inflight: set[str] = set()

    async def _refresh_one(self, client: httpx.AsyncClient, name: str) -> None:
        self._inflight.add(name)
        try:
            ok = await self.sources[name].refresh(client)
            if name == "aircraft":
                near = (self.sources["aircraft"].state.data or {}).get("nearest") or {}
                if self.tiles is not None:
                    # Map tiles for the view the renderer will use (cached; 30 days).
                    for o in ORIENTATIONS:     # map tiles for both layouts' views (cached; 30 days)
                        await self.tiles.ensure(client, self.map_view(near, o))
                if ok:
                    # Details for the new nearest aircraft, fetched once and cached.
                    await self.info.ensure(client, near.get("icao24"), near.get("callsign"),
                                           token=self.sources["aircraft"]._get_token)
        finally:
            self._inflight.discard(name)

    def map_view(self, near: dict | None, orientation: str | None = None):
        from .render import map_size

        loc = self.cfg.location
        plane = (near["lat"], near["lon"]) if near and near.get("lat") is not None else None
        return plan_view((loc.latitude, loc.longitude), plane, *map_size(orientation or self.cfg.display.orientation))

    async def scheduler(self) -> None:
        timeout = httpx.Timeout(20.0, connect=8.0)
        async with httpx.AsyncClient(timeout=timeout, follow_redirects=False) as client:
            if self.tiles is not None:
                near = (self.sources["aircraft"].state.data or {}).get("nearest")
                try:
                    for o in ORIENTATIONS:
                        await self.tiles.ensure(client, self.map_view(near, o))
                        await self.tiles.ensure(client, self.map_view(None, o))
                except Exception as exc:  # noqa: BLE001
                    log.warning("map tiles at startup: %s", exc)
            while True:
                now = time.time()
                due = [n for n, s in self.sources.items() if n not in self._inflight and s.is_due(now)]
                for name in due:
                    asyncio.create_task(self._refresh_one(client, name))
                await asyncio.sleep(SCHEDULER_TICK)


def create_app(cfg: Config | None = None, start_scheduler: bool = True) -> FastAPI:
    cfg = cfg or load_config()
    rt = Runtime(cfg)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        task = asyncio.create_task(rt.scheduler()) if start_scheduler else None
        log.info(
            "kindle-dashboard up: %s (%.4f, %.4f); OpenSky %s, aircraft interval %ss",
            cfg.location.name, cfg.location.latitude, cfg.location.longitude,
            "OAuth2" if cfg.secrets.opensky_authenticated else "anonymous", cfg.aircraft_interval,
        )
        yield
        if task:
            task.cancel()

    app = FastAPI(title="Kindle Dashboard", lifespan=lifespan, docs_url=None, redoc_url=None)
    app.state.rt = rt

    def png_response(png: bytes, generated: datetime, mock: bool) -> Response:
        return Response(
            content=png,
            media_type="image/png",
            headers={
                "Cache-Control": "no-store",
                "X-Dashboard-Generated": generated.isoformat(timespec="seconds"),
                "X-Dashboard-Mock": "1" if mock else "0",
                "X-Content-SHA256": hashlib.sha256(png).hexdigest(),
            },
        )

    def size_or_400(w, h, allow_landscape=False):
        try:
            return parse_size(w, h, allow_landscape)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from None

    @app.get("/dashboard.png")
    def dashboard_png(
        battery: int | None = Query(None, ge=0, le=100),
        charging: int | None = Query(None, ge=0, le=1),
        hint: str | None = Query(None, max_length=40),
        w: int | None = Query(None, description="screen width in px (portrait)"),
        h: int | None = Query(None, description="screen height in px (portrait)"),
        orientation: str | None = Query(None, pattern="^(portrait|landscape)$",
                                        description="layout; default: config. Devices send the one they were started with"),
        upright: int = Query(0, ge=0, le=1, description="1: landscape page the right way up (browsers)"),
        preview: int = Query(0, ge=0, le=1, description="1: the server's own index page (not counted)"),
    ) -> Response:
        """Live image for a device: portrait framebuffer size, landscape pages pre-rotated
        (display.landscape_turn). With upright=1, landscape comes unrotated and w > h is allowed."""
        orientation = orientation or cfg.display.orientation
        size = size_or_400(w, h, allow_landscape=bool(upright) and orientation == "landscape")
        now = datetime.now(cfg.location.tz)
        model = build_live_model(cfg, rt.sources, now, battery=battery,
                                 charging=None if charging is None else bool(charging), info=rt.info,
                                 tiles=rt.tiles, orientation=orientation)
        if hint:
            model.extras["exit_hint"] = hint
        png, secs = render_png(model, size if (w or h) else None, orientation, cfg.display.landscape_turn,
                               upright=bool(upright))
        if not preview:
            rt.images_served += 1
            rt.last_client = {"at": time.time(), "battery": battery, "charging": charging, "size": list(size),
                              "orientation": orientation, "upright": bool(upright)}
        log.debug("rendered live image in %.0f ms", secs * 1000)
        return png_response(png, now, mock=False)

    @app.get("/preview/mock.png")
    def mock_png(scenario: str = Query("default"), w: int | None = Query(None), h: int | None = Query(None),
                 orientation: str | None = Query(None), upright: int = Query(1, ge=0, le=1)) -> Response:
        """SAMPLE image; upright by default, in the configured orientation unless overridden."""
        orientation = orientation or cfg.display.orientation
        if orientation not in ORIENTATIONS:
            raise HTTPException(400, f"orientation must be one of {', '.join(ORIENTATIONS)}")
        size = size_or_400(w, h, allow_landscape=bool(upright) and orientation == "landscape")
        if scenario not in SCENARIOS:
            raise HTTPException(404, f"unknown scenario; choose one of {', '.join(SCENARIOS)}")
        now = datetime.now(cfg.location.tz)
        model = build_mock_model(now, cfg.location.latitude, cfg.location.longitude, cfg.location.name, scenario)
        png, _ = render_png(model, size if (w or h) else None, orientation, cfg.display.landscape_turn,
                            upright=bool(upright))
        return png_response(png, now, mock=True)

    @app.get("/status")
    def status() -> JSONResponse:
        now = time.time()
        return JSONResponse(
            {
                "server_time": datetime.now(cfg.location.tz).isoformat(timespec="seconds"),
                "uptime_seconds": round(now - rt.started),
                "location": {"name": cfg.location.name, "lat": cfg.location.latitude, "lon": cfg.location.longitude},
                "opensky_auth": cfg.secrets.opensky_authenticated,
                "default_orientation": cfg.display.orientation,
                "landscape_turn": cfg.display.landscape_turn,
                "images_served": rt.images_served,
                "last_client": rt.last_client,
                "sources": {n: s.status(now) for n, s in rt.sources.items()},
                "aircraft_info_last_error": rt.info.last_error,
                "map_tiles_last_error": rt.tiles.last_error if rt.tiles else None,
            }
        )

    # ------------------------------------------------------------------ browser fallback
    @app.get("/dashboard.html", response_class=HTMLResponse)
    def dashboard_html() -> str:
        """For devices that can't be jailbroken (any e-reader/tablet browser, incl. the Kindle
        'Experimental Browser'). Lower quality than the native client: the browser's own UI stays
        visible and the device may sleep. Live data only; the image is sized for the screen, and the
        layout follows how the device is held (landscape when the window is wider than tall)."""
        return """<!doctype html><html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="refresh" content="600"><title>Dashboard</title>
<style>html,body{margin:0;padding:0;background:#fff}img{display:block;width:100%;height:auto}</style>
</head><body><img id="d" alt="dashboard" src="/dashboard.png">
<script>
(function(){
  function url(){
    var r=window.devicePixelRatio||1, a=Math.round(screen.width*r), b=Math.round(screen.height*r);
    var lo=Math.max(300,Math.min(4096,Math.min(a,b))), hi=Math.max(300,Math.min(4096,Math.max(a,b)));
    var land=(window.innerWidth||1)>(window.innerHeight||1);
    return land ? '/dashboard.png?orientation=landscape&upright=1&w='+hi+'&h='+lo
                : '/dashboard.png?orientation=portrait&w='+lo+'&h='+hi;
  }
  function tick(){document.getElementById('d').src=url()+'&t='+(new Date()).getTime();}
  tick(); setInterval(tick,60000);
  window.addEventListener('resize',function(){clearTimeout(window._t);window._t=setTimeout(tick,500);});
})();
</script></body></html>"""

    # ------------------------------------------------------------------ Kindle client updates
    @app.get("/client/version")
    def client_version() -> Response:
        return Response(client_files.version(), media_type="text/plain")

    @app.get("/client/kindle-client.tar")
    def client_tar() -> Response:
        """The client (bin/, share/, VERSION, etc/client.conf.default) for `dashctl update`.
        etc/client.conf is never included, so the device's own settings are kept."""
        data = client_files.tarball()
        return Response(data, media_type="application/x-tar", headers={
            "X-Content-SHA256": hashlib.sha256(data).hexdigest(),
            "X-Client-Version": client_files.version().strip(),
            "Cache-Control": "no-store"})

    def public_base(request: Request) -> str:
        env = os.environ.get("KD_PUBLIC_URL", "").rstrip("/")
        if env and "<" not in env:
            return env
        host, port = request.url.hostname or "", request.url.port or cfg.port
        if host in ("localhost", "127.0.0.1", "::1", "") or host.startswith("127."):
            host = client_files.lan_ip() or host
        return f"http://{host}:{port}"

    @app.get("/client/package/{platform}.zip")
    def client_package(platform: str, request: Request) -> Response:
        """USB install package with this server's address filled in."""
        if platform not in client_files.PLATFORMS:
            raise HTTPException(404, "unknown platform")
        data = client_files.package_zip(platform, f"{public_base(request)}/dashboard.png")
        return Response(data, media_type="application/zip", headers={
            "Content-Disposition": f'attachment; filename="{platform}-dashboard-{client_files.version().strip()}.zip"'})

    @app.get("/healthz")
    def healthz() -> dict:
        return {"ok": True}

    @app.get("/", response_class=HTMLResponse)
    def index(request: Request) -> str:
        base = public_base(request)
        links = " · ".join(f'<a href="?mock={s}">{s}</a>' for s in SCENARIOS)
        cur = (rt.last_client or {}).get("orientation") or cfg.display.orientation   # what the device shows
        land = cur == "landscape"
        size_css = "width:724px;height:536px" if land else "width:536px;height:724px"
        other = "portrait" if land else "landscape"
        links += f' · <a href="?mock=default&amp;o={other}">{other} sample</a>'
        return f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<title>Kindle Dashboard preview</title><meta name="viewport" content="width=device-width">
<style>
 body{{font:15px/1.4 system-ui,sans-serif;margin:24px;background:#eee;color:#222}}
 .wrap{{display:flex;gap:24px;align-items:flex-start;flex-wrap:wrap}}
 img{{{size_css};background:#fff;box-shadow:0 1px 6px #0003;image-rendering:auto}}
 pre{{background:#fff;padding:12px;max-width:560px;overflow:auto;font-size:12px}}
 a{{color:#036}}
</style></head><body>
<h1 style="font-size:20px">Kindle Dashboard — {html.escape(cfg.location.name)}</h1>
<p>Live image ({cur}, as the device last asked for; shown upright) refreshes every 60 s. Sample-data previews: {links}</p>
<details><summary><b>Set up a device</b></summary>
<ul>
<li><b>Jailbroken Kindle:</b> <a href="/client/package/kindle.zip">kindle package (.zip)</a>. Unzip it onto the Kindle over USB
 (INSTALL.txt inside), or use <code>./deploy/kindle-deploy.sh</code> over SSH.</li>
<li><b>Kobo</b> (experimental): <a href="/client/package/kobo.zip">kobo package (.zip)</a>.</li>
<li><b>Any other e-reader/tablet browser</b> (no jailbreak): open <a href="/dashboard.html">{html.escape(base)}/dashboard.html</a>.</li>
<li>Client setting: <code>SERVER_URL="{html.escape(base)}/dashboard.png"</code>. Allow each device through the firewall:
 <code>sudo ufw allow from &lt;DEVICE_IP&gt; to any port {cfg.port} proto tcp</code>.</li>
</ul></details>
<div class="wrap"><img id="img" alt="dashboard" src="/dashboard.png">
<pre id="st">loading status…</pre></div>
<script>
const P=new URLSearchParams(location.search), q=P.get('mock'), o=P.get('o');
const src=q?('/preview/mock.png?scenario='+encodeURIComponent(q)+(o?'&orientation='+encodeURIComponent(o):'')):'/dashboard.png?upright=1&preview=1&orientation={cur}';
if(o){{const i=document.getElementById('img'); if(o==='landscape'){{i.style.width='724px';i.style.height='536px'}}else{{i.style.width='536px';i.style.height='724px'}}}}
function tick(){{document.getElementById('img').src=src+(src.includes('?')?'&':'?')+'t='+Date.now();
 fetch('/status').then(r=>r.json()).then(j=>document.getElementById('st').textContent=JSON.stringify(j,null,2));}}
tick();setInterval(tick,60000);
</script></body></html>"""

    return app


def main() -> None:  # pragma: no cover - entry point
    import uvicorn

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    cfg = load_config()
    uvicorn.run(create_app(cfg), host=cfg.host, port=cfg.port, log_level="info", access_log=False)


if __name__ == "__main__":  # pragma: no cover
    main()
