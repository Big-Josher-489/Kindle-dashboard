"""Real map background for the aircraft section.

Tiles: PDOK BRT-Achtergrondkaart, grey variant (Kadaster, CC BY 4.0, no API key), Web
Mercator 256 px tiles. Tiles are fetched in the background (scheduler) into
var/cache/tiles/{z}/{x}/{y}.png and kept for 30 days; the render path only reads the cache, and
falls back to the radar drawing if a tile is missing.

The view is centred between home and the aircraft at the highest zoom (MIN_ZOOM..MAX_ZOOM) at
which both fit inside the box with a margin, so a close aircraft gets a detailed street map
and a distant one a regional map. North is up.
"""

from __future__ import annotations

import asyncio
import io
import logging
import math
import time
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import httpx
from PIL import Image

from .sources.base import USER_AGENT

log = logging.getLogger(__name__)

TILE_URL = "https://service.pdok.nl/brt/achtergrondkaart/wmts/v2_0/grijs/EPSG:3857/{z}/{x}/{y}.png"
ATTRIBUTION = "Map © Kadaster / PDOK (CC BY 4.0)"
TILE = 256
MIN_ZOOM, MAX_ZOOM = 9, 13
TILE_TTL = 30 * 86400
MARGIN = 34          # px kept clear around home and aircraft markers


def world_px(lat: float, lon: float, z: int) -> tuple[float, float]:
    n = TILE * 2 ** z
    lat = max(-85.0511, min(85.0511, lat))
    x = (lon + 180.0) / 360.0 * n
    s = math.sin(math.radians(lat))
    y = (0.5 - math.log((1 + s) / (1 - s)) / (4 * math.pi)) * n
    return x, y


def metres_per_px(lat: float, z: int) -> float:
    return 156543.03392 * math.cos(math.radians(lat)) / 2 ** z


@dataclass(frozen=True)
class View:
    """Box of w x h px showing tiles of zoom z drawn at scale k (0.5 < k <= 1).
    x0/y0: top-left corner in *scaled* world pixels (world_px(z) * k)."""

    z: int
    k: float
    x0: int
    y0: int
    w: int
    h: int

    def project(self, lat: float, lon: float) -> tuple[float, float]:
        x, y = world_px(lat, lon, self.z)
        return x * self.k - self.x0, y * self.k - self.y0

    def metres_per_px(self, lat: float) -> float:
        return metres_per_px(lat, self.z) / self.k

    def native_box(self) -> tuple[int, int, int, int]:
        """The view's area in native (unscaled) world pixels of zoom z."""
        return (int(math.floor(self.x0 / self.k)), int(math.floor(self.y0 / self.k)),
                int(math.ceil((self.x0 + self.w) / self.k)), int(math.ceil((self.y0 + self.h) / self.k)))

    def tiles(self) -> list[tuple[int, int, int]]:
        X0, Y0, X1, Y1 = self.native_box()
        return [(self.z, tx, ty)
                for tx in range(X0 // TILE, (X1 - 1) // TILE + 1)
                for ty in range(Y0 // TILE, (Y1 - 1) // TILE + 1)]


def plan_view(home: tuple[float, float], plane: tuple[float, float] | None, w: int, h: int,
              home_only_zoom: int = 11) -> View:
    """Closest zoom (tiles of zoom z scaled by k in (0.5, 1]) at which home and plane both fit
    with MARGIN, centred between them. k is rounded to 1/16 so similar positions share a view."""
    pts = [home] + ([plane] if plane else [])
    z_best, k_best = (home_only_zoom, 1.0) if plane is None else (MIN_ZOOM, 0.5)
    if plane is not None:
        for z in range(MAX_ZOOM, MIN_ZOOM - 1, -1):
            xs, ys = zip(*(world_px(la, lo, z) for la, lo in pts))
            dx, dy = max(xs) - min(xs), max(ys) - min(ys)
            k = min(1.0, (w - 2 * MARGIN) / max(dx, 1e-6), (h - 2 * MARGIN) / max(dy, 1e-6))
            k = math.floor(k * 16) / 16
            if k > 0.5 or z == MIN_ZOOM:
                z_best, k_best = z, max(k, 0.5)
                break
    xs, ys = zip(*(world_px(la, lo, z_best) for la, lo in pts))
    cx, cy = (max(xs) + min(xs)) / 2 * k_best, (max(ys) + min(ys)) / 2 * k_best
    return View(z_best, k_best, int(round(cx - w / 2)), int(round(cy - h / 2)), w, h)


class TileCache:
    def __init__(self, cache_dir: Path | None, url: str = TILE_URL):
        self.dir = cache_dir / "tiles" if cache_dir else None
        self.url = url
        self.last_error: str | None = None
        self._sem = asyncio.Semaphore(4)

    def path(self, z: int, x: int, y: int) -> Path | None:
        return self.dir / str(z) / str(x) / f"{y}.png" if self.dir else None

    def have(self, z: int, x: int, y: int, now: float | None = None) -> bool:
        p = self.path(z, x, y)
        if not (p and p.is_file()):
            return False
        return now is None or now - p.stat().st_mtime < TILE_TTL

    async def ensure(self, client: httpx.AsyncClient, view: View) -> bool:
        """Download missing/expired tiles for `view`. True if all are present afterwards."""
        if not self.dir:
            return False
        now = time.time()
        todo = [t for t in view.tiles() if not self.have(*t, now=now)]

        async def one(z, x, y):
            async with self._sem:
                r = await client.get(self.url.format(z=z, x=x, y=y),
                                     headers={"User-Agent": USER_AGENT}, timeout=20.0)
                if r.status_code != 200 or not r.headers.get("content-type", "").startswith("image/"):
                    raise RuntimeError(f"tile {z}/{x}/{y}: HTTP {r.status_code}")
                Image.open(io.BytesIO(r.content)).verify()
                p = self.path(z, x, y)
                p.parent.mkdir(parents=True, exist_ok=True)
                tmp = p.with_suffix(".tmp")
                tmp.write_bytes(r.content)
                tmp.replace(p)

        if todo:
            results = await asyncio.gather(*(one(*t) for t in todo), return_exceptions=True)
            errs = [r for r in results if isinstance(r, Exception)]
            if errs:
                self.last_error = f"{type(errs[0]).__name__}: {errs[0]}"[:200]
                log.warning("map tiles: %d of %d failed (%s)", len(errs), len(todo), self.last_error)
            else:
                self.last_error = None
                log.info("map tiles: fetched %d (z%d)", len(todo), view.z)
        return all(self.have(*t) for t in view.tiles())

    def compose(self, view: View) -> Image.Image | None:
        """Greyscale map image for `view` from cache only; None if any tile is missing."""
        if not all(self.have(*t) for t in view.tiles()):
            return None
        return _compose(str(self.dir), view)


@lru_cache(maxsize=16)
def _compose(root: str, view: View) -> Image.Image:
    X0, Y0, X1, Y1 = view.native_box()
    im = Image.new("L", (X1 - X0, Y1 - Y0), 255)
    for z, tx, ty in view.tiles():
        tile = Image.open(Path(root) / str(z) / str(tx) / f"{ty}.png").convert("L")
        im.paste(tile, (tx * TILE - X0, ty * TILE - Y0))
    if view.k != 1.0:
        im = im.resize((round(im.width * view.k), round(im.height * view.k)), Image.Resampling.LANCZOS)
    ox, oy = view.x0 - round(X0 * view.k), view.y0 - round(Y0 * view.k)
    return im.crop((ox, oy, ox + view.w, oy + view.h))
