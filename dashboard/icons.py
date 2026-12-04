"""Monochrome icons drawn with Pillow primitives at 4x and downsampled.

Every function returns an 'L' image: white (255) background, black (0) artwork,
to be combined onto the page with ImageChops.darker().
"""

from __future__ import annotations

import math
from functools import lru_cache

from PIL import Image, ImageChops, ImageDraw

SS = 4  # supersampling factor


def _canvas(size: int) -> tuple[Image.Image, ImageDraw.ImageDraw, int]:
    s = size * SS
    im = Image.new("L", (s, s), 255)
    return im, ImageDraw.Draw(im), s


def _finish(im: Image.Image, size: int) -> Image.Image:
    return im.resize((size, size), Image.Resampling.LANCZOS)


def _cloud_mask(s: int, x0: float, y0: float, w: float, grow: float = 0) -> Image.Image:
    """Filled cloud silhouette mask (255 = cloud); `grow` expands every primitive by that many px."""
    m = Image.new("L", (s, s), 0)
    d = ImageDraw.Draw(m)
    g = grow
    h = w * 0.62
    base_y = y0 + h
    r1, r2, r3 = w * 0.22, w * 0.30, w * 0.19
    d.ellipse([x0 + w * 0.06 - g, base_y - 2 * r1 - g, x0 + w * 0.06 + 2 * r1 + g, base_y + g], fill=255)
    d.ellipse([x0 + w * 0.26 - g, y0 - g, x0 + w * 0.26 + 2 * r2 + g, y0 + 2 * r2 + g], fill=255)
    d.ellipse([x0 + w * 0.60 - g, base_y - 2 * r3 - w * 0.06 - g, x0 + w * 0.60 + 2 * r3 + g, base_y - w * 0.06 + g], fill=255)
    d.rounded_rectangle([x0 - g, base_y - w * 0.30 - g, x0 + w + g, base_y + g], radius=w * 0.15 + g, fill=255)
    return m


def _stamp_outlined(im: Image.Image, shape, stroke: int) -> None:
    """White-filled shape with a black outline: `shape(grow)` returns a mask."""
    im.paste(0, (0, 0), shape(stroke))
    im.paste(255, (0, 0), shape(0))


def _sun(d: ImageDraw.ImageDraw, cx: float, cy: float, r: float, stroke: int, rays: bool = True) -> None:
    d.ellipse([cx - r, cy - r, cx + r, cy + r], outline=0, width=stroke)
    if rays:
        for i in range(8):
            a = math.radians(i * 45)
            r0, r1 = r * 1.45, r * 1.95
            d.line(
                [cx + r0 * math.cos(a), cy + r0 * math.sin(a), cx + r1 * math.cos(a), cy + r1 * math.sin(a)],
                fill=0,
                width=stroke,
            )
            # round caps
            for rr in (r0, r1):
                px, py = cx + rr * math.cos(a), cy + rr * math.sin(a)
                d.ellipse([px - stroke / 2, py - stroke / 2, px + stroke / 2, py + stroke / 2], fill=0)


def _moon(im: Image.Image, cx: float, cy: float, r: float, stroke: int) -> None:
    s = im.size[0]

    def crescent(g: float) -> Image.Image:
        m = Image.new("L", (s, s), 0)
        d = ImageDraw.Draw(m)
        d.ellipse([cx - r - g, cy - r - g, cx + r + g, cy + r + g], fill=255)
        d.ellipse([cx - r * 0.35 + g, cy - r * 1.25 + g, cx + r * 1.55 - g, cy + r * 0.55 - g], fill=0)
        return m

    _stamp_outlined(im, crescent, stroke)


def _drops(d, xs, y0, length, stroke, slant=0.35):
    for x in xs:
        d.line([x, y0, x - length * slant, y0 + length], fill=0, width=stroke)


@lru_cache(maxsize=64)
def weather_icon(key: str, is_day: bool, size: int) -> Image.Image:
    im, d, s = _canvas(size)
    st = max(SS * 2, int(s * 0.045))  # stroke width

    def celestial(cx, cy, r):
        if is_day:
            _sun(d, cx, cy, r, st)
        else:
            _moon(im, cx, cy, r, st)

    if key in ("clear",):
        celestial(s * 0.5, s * 0.5, s * 0.22)
    elif key in ("mostly_clear", "partly_cloudy"):
        celestial(s * 0.62, s * 0.36, s * 0.16 if key == "partly_cloudy" else s * 0.18)
        cw = s * (0.62 if key == "partly_cloudy" else 0.5)
        _stamp_outlined(im, lambda g: _cloud_mask(s, s * 0.10, s * 0.42, cw, g), st)
    elif key == "overcast":
        _stamp_outlined(im, lambda g: _cloud_mask(s, s * 0.30, s * 0.18, s * 0.58, g), st)
        _stamp_outlined(im, lambda g: _cloud_mask(s, s * 0.08, s * 0.34, s * 0.74, g), st)
    elif key == "fog":
        _stamp_outlined(im, lambda g: _cloud_mask(s, s * 0.14, s * 0.10, s * 0.72, g), st)
        for i, (a, b) in enumerate([(0.12, 0.78), (0.22, 0.88), (0.12, 0.70)]):
            y = s * (0.66 + i * 0.11)
            d.line([s * a, y, s * b, y], fill=0, width=st)
    elif key in ("drizzle", "rain", "heavy_rain", "showers", "snow", "thunder"):
        if key == "showers":
            celestial(s * 0.66, s * 0.28, s * 0.14)
        _stamp_outlined(im, lambda g: _cloud_mask(s, s * 0.12, s * 0.12, s * 0.74, g), st)
        y0 = s * 0.66
        if key == "drizzle":
            for x in (0.34, 0.52, 0.70):
                for dy in (0.0, 0.13):
                    cx, cy, r = s * x - dy * s * 0.3, y0 + dy * s, st * 0.8
                    d.ellipse([cx - r, cy - r, cx + r, cy + r], fill=0)
        elif key in ("rain", "showers"):
            _drops(d, [s * 0.36, s * 0.54, s * 0.72], y0, s * 0.20, st)
        elif key == "heavy_rain":
            _drops(d, [s * 0.30, s * 0.44, s * 0.58, s * 0.72], y0, s * 0.26, st)
        elif key == "snow":
            for x, y in ((0.34, 0.72), (0.54, 0.80), (0.72, 0.70), (0.44, 0.90), (0.64, 0.92)):
                cx, cy, r = s * x, s * y, s * 0.04
                for ang in (0, 60, 120):
                    a = math.radians(ang)
                    d.line([cx - r * math.cos(a), cy - r * math.sin(a), cx + r * math.cos(a), cy + r * math.sin(a)],
                           fill=0, width=max(SS, st // 2))
        elif key == "thunder":
            pts = [(0.56, 0.60), (0.40, 0.80), (0.52, 0.80), (0.44, 0.98), (0.66, 0.74), (0.54, 0.74), (0.62, 0.60)]
            d.polygon([(s * x, s * y) for x, y in pts], fill=0)
    else:  # unknown
        d.ellipse([s * 0.2, s * 0.2, s * 0.8, s * 0.8], outline=0, width=st)
        d.line([s * 0.5, s * 0.36, s * 0.5, s * 0.56], fill=0, width=st)
        d.ellipse([s * 0.5 - st, s * 0.64 - st, s * 0.5 + st, s * 0.64 + st], fill=0)
    return _finish(im, size)


@lru_cache(maxsize=8)
def _plane_up(size: int) -> Image.Image:
    """Top-down airliner silhouette pointing north (up), black on white, at SS scale."""
    im, d, s = _canvas(size)
    c = s / 2
    pts = [
        (0.50, 0.04), (0.555, 0.10), (0.565, 0.38),       # nose -> right fuselage
        (0.94, 0.58), (0.94, 0.65), (0.565, 0.54),        # right wing
        (0.555, 0.80), (0.70, 0.90), (0.70, 0.95), (0.50, 0.90),  # right tail
        (0.30, 0.95), (0.30, 0.90), (0.445, 0.80),        # left tail
        (0.435, 0.54), (0.06, 0.65), (0.06, 0.58), (0.435, 0.38),  # left wing
        (0.445, 0.10),
    ]
    d.polygon([(x * s, y * s) for x, y in pts], fill=0)
    del c
    return im


def plane_icon(size: int, track_deg: float | None) -> Image.Image:
    """Plane silhouette rotated to `track_deg` (clockwise from north)."""
    base = _plane_up(size)
    if track_deg is not None:
        base = base.rotate(-track_deg, resample=Image.Resampling.BICUBIC, fillcolor=255)
    return _finish(base, size)


def darken_paste(page: Image.Image, icon: Image.Image, xy: tuple[int, int]) -> None:
    x, y = xy
    box = (x, y, x + icon.width, y + icon.height)
    region = page.crop(box)
    page.paste(ImageChops.darker(region, icon), box)
