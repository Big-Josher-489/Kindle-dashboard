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
import time
from contextlib import asynccontextmanager
from datetime import datetime

import httpx
from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import HTMLResponse, JSONResponse, Response

from .basemap import TileCache, plan_view
from .config import CACHE_DIR, Config, load_config
from .mock import SCENARIOS, build_mock_model
from .model import build_live_model
from .render import render_png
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
                    await self.tiles.ensure(client, self.map_view(near))
                if ok:
                    # Details for the new nearest aircraft, fetched once and cached.
                    await self.info.ensure(client, near.get("icao24"), near.get("callsign"),
                                           token=self.sources["aircraft"]._get_token)
        finally:
            self._inflight.discard(name)

    def map_view(self, near: dict | None):
        from .render import MAP_H, MAP_W

        loc = self.cfg.location
        plane = (near["lat"], near["lon"]) if near and near.get("lat") is not None else None
        return plan_view((loc.latitude, loc.longitude), plane, MAP_W, MAP_H)

    async def scheduler(self) -> None:
        timeout = httpx.Timeout(20.0, connect=8.0)
        async with httpx.AsyncClient(timeout=timeout, follow_redirects=False) as client:
            if self.tiles is not None:
                near = (self.sources["aircraft"].state.data or {}).get("nearest")
                try:
                    await self.tiles.ensure(client, self.map_view(near))
                    await self.tiles.ensure(client, self.map_view(None))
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

    @app.get("/dashboard.png")
    def dashboard_png(
        battery: int | None = Query(None, ge=0, le=100),
        charging: int | None = Query(None, ge=0, le=1),
        hint: str | None = Query(None, max_length=40),
    ) -> Response:
        now = datetime.now(cfg.location.tz)
        model = build_live_model(cfg, rt.sources, now, battery=battery,
                                 charging=None if charging is None else bool(charging), info=rt.info,
                                 tiles=rt.tiles)
        if hint:
            model.extras["exit_hint"] = hint
        png, secs = render_png(model)
        rt.images_served += 1
        rt.last_client = {"at": time.time(), "battery": battery, "charging": charging}
        log.debug("rendered live image in %.0f ms", secs * 1000)
        return png_response(png, now, mock=False)

    @app.get("/preview/mock.png")
    def mock_png(scenario: str = Query("default")) -> Response:
        if scenario not in SCENARIOS:
            raise HTTPException(404, f"unknown scenario; choose one of {', '.join(SCENARIOS)}")
        now = datetime.now(cfg.location.tz)
        model = build_mock_model(now, cfg.location.latitude, cfg.location.longitude, cfg.location.name, scenario)
        png, _ = render_png(model)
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
                "images_served": rt.images_served,
                "last_client": rt.last_client,
                "sources": {n: s.status(now) for n, s in rt.sources.items()},
                "aircraft_info_last_error": rt.info.last_error,
                "map_tiles_last_error": rt.tiles.last_error if rt.tiles else None,
            }
        )

    @app.get("/healthz")
    def healthz() -> dict:
        return {"ok": True}

    @app.get("/", response_class=HTMLResponse)
    def index() -> str:
        links = " · ".join(f'<a href="?mock={s}">{s}</a>' for s in SCENARIOS)
        return f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<title>Kindle Dashboard preview</title><meta name="viewport" content="width=device-width">
<style>
 body{{font:15px/1.4 system-ui,sans-serif;margin:24px;background:#eee;color:#222}}
 .wrap{{display:flex;gap:24px;align-items:flex-start;flex-wrap:wrap}}
 img{{width:536px;height:724px;background:#fff;box-shadow:0 1px 6px #0003;image-rendering:auto}}
 pre{{background:#fff;padding:12px;max-width:560px;overflow:auto;font-size:12px}}
 a{{color:#036}}
</style></head><body>
<h1 style="font-size:20px">Kindle Dashboard — {html.escape(cfg.location.name)}</h1>
<p>Live image (what the Kindle downloads) refreshes every 60 s. Sample-data previews: {links}</p>
<div class="wrap"><img id="img" alt="dashboard" src="/dashboard.png">
<pre id="st">loading status…</pre></div>
<script>
const q=new URLSearchParams(location.search).get('mock');
const src=q?('/preview/mock.png?scenario='+encodeURIComponent(q)):'/dashboard.png';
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
