"""Render the dashboard model to an 8-bit greyscale PNG at the Kindle's native resolution.

Two layouts for the Kindle Paperwhite 4 (300 dpi):
  portrait  1072x1448 - sections stacked: clock, weather, news, aircraft
  landscape 1448x1072 - left column clock/weather/news, right column aircraft with a large map;
            rotated 90 degrees for the (portrait) framebuffer, see render_png().
Each section draws into a Frame (left/right x); all vertical positions derive from the
section boxes in LAYOUT / LAYOUT_LANDSCAPE. Text is measured and wrapped / ellipsised so
nothing can overflow its box.
"""

from __future__ import annotations

import io
import math
import time
from dataclasses import dataclass
from datetime import datetime
from functools import lru_cache

from PIL import Image, ImageDraw, ImageFont, ImageFilter, ImageOps

from .config import FONT_DIR
from .geo import compass16
from .icons import darken_paste, plane_icon, weather_icon
from .model import AircraftView, DashboardModel, NewsView, SectionError, WeatherView

# Greys (the panel shows 16 levels; final image is quantised to multiples of 17)
BLACK, INK2, GREY, RULE, LIGHT, WHITE = 0, 51, 102, 170, 221, 255

W, H = 1072, 1448            # portrait page
M = 72                       # outer margin (portrait)
CW = W - 2 * M               # content width (portrait)
LW, LH, LM = 1448, 1072, 56  # landscape page and margin
ORIENTATIONS = ("portrait", "landscape")


@dataclass(frozen=True)
class Frame:
    """Horizontal extent of a column: sections draw between l and r."""
    l: int
    r: int

    @property
    def w(self) -> int:
        return self.r - self.l


FULL = Frame(M, W - M)

ELLIPSIS = "…"
MINUS = "−"


@lru_cache(maxsize=64)
def font(name: str, size: int) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(str(FONT_DIR / f"{name}.ttf"), size)


# Font roles
SANS = "Inter-Regular"
SANS_MED = "Inter-Medium"
SANS_SEMI = "Inter-SemiBold"
SANS_BOLD = "Inter-Bold"
DISPLAY = "InterDisplay-Regular"
DISPLAY_LIGHT = "InterDisplay-Light"
DISPLAY_MED = "InterDisplay-Medium"
SERIF = "SourceSerif4-Regular"
SERIF_HEAD = "SourceSerif4Subhead-Semibold"
SERIF_DISPLAY = "SourceSerif4Display-Regular"
SERIF_DISPLAY_SEMI = "SourceSerif4Display-Semibold"


# ----------------------------------------------------------------------------- text utils
def text_w(f: ImageFont.FreeTypeFont, s: str) -> float:
    return f.getlength(s)


def wrap(s: str, f: ImageFont.FreeTypeFont, width: float) -> list[str]:
    words = s.split()
    lines: list[str] = []
    cur = ""
    for w in words:
        trial = f"{cur} {w}" if cur else w
        if text_w(f, trial) <= width:
            cur = trial
            continue
        if cur:
            lines.append(cur)
        # word longer than the line: hard-break it
        while text_w(f, w) > width:
            cut = len(w)
            while cut > 1 and text_w(f, w[:cut] + "-") > width:
                cut -= 1
            lines.append(w[:cut] + "-")
            w = w[cut:]
        cur = w
    if cur:
        lines.append(cur)
    return lines


def ellipsize(s: str, f: ImageFont.FreeTypeFont, width: float) -> str:
    """Shorten to fit `width`, preferring to cut at a word boundary."""
    if text_w(f, s) <= width:
        return s
    t = s
    while " " in t and text_w(f, t.rstrip(" ,.;:-") + ELLIPSIS) > width:
        t = t.rsplit(" ", 1)[0]
    if text_w(f, t.rstrip(" ,.;:-") + ELLIPSIS) <= width and len(t) >= len(s) * 0.5:
        return t.rstrip(" ,.;:-") + ELLIPSIS
    t = s  # single long word (or cutting words loses too much): cut characters
    while t and text_w(f, t.rstrip(" ,.;:-") + ELLIPSIS) > width:
        t = t[:-1]
    return t.rstrip(" ,.;:-") + ELLIPSIS


def fit_lines(s: str, f: ImageFont.FreeTypeFont, width: float, max_lines: int) -> tuple[list[str], bool]:
    """Wrap to at most max_lines; returns (lines, truncated)."""
    lines = wrap(s, f, width)
    if len(lines) <= max_lines:
        return lines, False
    kept = lines[:max_lines]
    rest = " ".join([kept[-1]] + lines[max_lines:])
    kept[-1] = ellipsize(rest, f, width)
    return kept, True


def spaced_width(s: str, f, tracking: float) -> float:
    em = f.size
    return sum(text_w(f, ch) + em * tracking for ch in s) - (em * tracking if s else 0)


def spaced(draw: ImageDraw.ImageDraw, xy, s: str, f, fill, tracking: float = 0.08, anchor_right=False,
           max_width: float | None = None) -> float:
    """Letter-spaced small caps-style label, ellipsised to max_width. Returns drawn width."""
    x, y = xy
    em = f.size
    if max_width is not None and spaced_width(s, f, tracking) > max_width:
        while s and spaced_width(s.rstrip(" ·") + ELLIPSIS, f, tracking) > max_width:
            s = s[:-1]
        s = s.rstrip(" ·") + ELLIPSIS
    widths = [text_w(f, ch) + em * tracking for ch in s]
    total = sum(widths) - (em * tracking if s else 0)
    if anchor_right:
        x -= total
    for ch, cw in zip(s, widths):
        draw.text((x, y), ch, font=f, fill=fill, anchor="ls")
        x += cw
    return total


# ----------------------------------------------------------------------------- formatting
def fmt_temp(c: float | None) -> str:
    if c is None:
        return "–"
    v = int(round(c))
    if v == 0:
        v = 0  # avoid "-0"
    return f"{MINUS if v < 0 else ''}{abs(v)}°"


def fmt_hm(ts: float | None, tz) -> str:
    if ts is None:
        return "–"
    return datetime.fromtimestamp(ts, tz).strftime("%H:%M")


def fmt_age(seconds: float) -> str:
    seconds = max(0, seconds)
    if seconds < 90:
        return f"{int(seconds)} s"
    if seconds < 90 * 60:
        return f"{int(round(seconds / 60))} min"
    if seconds < 36 * 3600:
        return f"{seconds / 3600:.1f} h".replace(".0 h", " h")
    return f"{int(seconds // 86400)} d"


def fmt_published(ts: float | None, now: datetime) -> str:
    if ts is None:
        return ""
    dt = datetime.fromtimestamp(ts, now.tzinfo)
    if dt.date() == now.date():
        return f"Published {dt:%H:%M}"
    return f"Published {dt.day} {dt:%b} {dt:%H:%M}"


def group(n: float) -> str:
    v = int(round(n))
    return f"{MINUS if v < 0 else ''}{abs(v):,}"


def fmt_signed(n: float) -> str:
    v = int(round(n))
    return f"{MINUS if v < 0 else ''}{abs(v):,}"


# ----------------------------------------------------------------------------- drawing blocks
def rule(draw: ImageDraw.ImageDraw, y: int, fill=RULE, width=2, fr: Frame = FULL) -> None:
    draw.line([(fr.l, y), (fr.r, y)], fill=fill, width=width)


def pill(draw: ImageDraw.ImageDraw, x: float, baseline: float, s: str, inverted=True) -> float:
    """Small rounded tag (used for STALE / SAMPLE). Returns its width."""
    f = font(SANS_BOLD, 21)
    tw = text_w(f, s)
    pad = 10
    top, bottom = baseline - 22, baseline + 7
    if inverted:
        draw.rounded_rectangle([x, top, x + tw + 2 * pad, bottom], radius=6, fill=BLACK)
        draw.text((x + pad, baseline), s, font=f, fill=WHITE, anchor="ls")
    else:
        draw.rounded_rectangle([x, top, x + tw + 2 * pad, bottom], radius=6, outline=BLACK, width=2)
        draw.text((x + pad, baseline), s, font=f, fill=BLACK, anchor="ls")
    return tw + 2 * pad


def section_header(draw, y: int, label: str, right: str = "", stale_age: float | None = None,
                   fr: Frame = FULL) -> None:
    """Kicker line: letter-spaced label left, attribution/time right (baseline y)."""
    f = font(SANS_SEMI, 24)
    frt = font(SANS, 24)
    stale_s = f"STALE · {fmt_age(stale_age)}" if stale_age is not None else ""
    stale_w = text_w(font(SANS_BOLD, 21), stale_s) + 20 + 16 if stale_s else 0
    label_w = spaced_width(label.upper(), f, 0.12)
    # The section label wins; the right-hand attribution gives way first.
    right_room = max(0, fr.w - label_w - stale_w - 28)
    right = ellipsize(right, frt, right_room) if right and right_room > 60 else ""
    right_w = text_w(frt, right) + 28 if right else 0
    lw = spaced(draw, (fr.l, y), label.upper(), f, INK2, tracking=0.12, max_width=fr.w - right_w - stale_w)
    if stale_s:
        pill(draw, fr.l + lw + 16, y, stale_s)
    if right:
        draw.text((fr.r, y), right, font=frt, fill=GREY, anchor="rs")


def missing(draw, top: int, height: int, message: str, fr: Frame = FULL) -> None:
    f = font(SANS_MED, 34)
    draw.text((fr.l, top + height // 2), ellipsize(message, f, fr.w), font=f, fill=GREY, anchor="lm")


# ----------------------------------------------------------------------------- sections
def draw_clock(draw, model: DashboardModel, top: int, fr: Frame = FULL, max_size: int = 246,
               date_size: int | tuple[int, ...] = 52, date_gap: int = 68, date_font: str = "") -> int:
    now = model.now
    hhmm = now.strftime("%H:%M")
    # Largest size that fits the content width (digits are wide at this scale)
    size = max_size
    while size > 150 and text_w(font(DISPLAY, size), hhmm) > fr.w:
        size -= 6
    f = font(DISPLAY, size)
    cap_top = f.getbbox("0", anchor="ls")[1]   # negative: digit top relative to baseline
    baseline = top - cap_top
    draw.text((fr.l - int(size * 0.035), baseline), hhmm, font=f, fill=BLACK, anchor="ls")
    date_s = f"{now:%A} {now.day} {now:%B %Y}"
    sizes = date_size if isinstance(date_size, tuple) else (date_size,)
    for ds in sizes:                     # largest size that fits (else the smallest, ellipsised)
        fd = font(date_font or SERIF_DISPLAY, ds)
        if text_w(fd, date_s) <= fr.w:
            break
    date_base = baseline + date_gap
    draw.text((fr.l, date_base), ellipsize(date_s, fd, fr.w), font=fd, fill=BLACK, anchor="ls")
    return date_base


def draw_weather(page: Image.Image, draw, model: DashboardModel, top: int, height: int, tz,
                 fr: Frame = FULL, compact: bool = False) -> None:
    w = model.weather
    kicker_y = top + 30
    if isinstance(w, SectionError):
        section_header(draw, kicker_y, "Weather", "Open-Meteo", fr=fr)
        missing(draw, kicker_y + 20, height - 50, w.message, fr)
        return
    now_ts = model.now.timestamp()
    stale_age = (now_ts - w.fetched_at) if w.stale else None
    section_header(draw, kicker_y, "Weather", f"Open-Meteo · as of {fmt_hm(w.observed_at, tz)}", stale_age, fr)
    if compact:
        _weather_compact(page, draw, w, kicker_y, top, height, tz, fr)
        return
    M, W, CW = fr.l, fr.r + fr.l, fr.w     # local names: same arithmetic as the portrait original

    body = kicker_y + 18
    icon_sz = 150
    icon = weather_icon(w.icon, w.is_day, icon_sz)
    darken_paste(page, icon, (M - 6, body + 4))

    ft = font(DISPLAY, 140)
    temp_s = fmt_temp(w.temp_c)
    tx = M + icon_sz + 22
    temp_base = body + 136
    draw.text((tx, temp_base), temp_s, font=ft, fill=BLACK, anchor="ls")

    # Right column
    rx = M + 538
    rw = W - M - rx
    fs = font(SANS, 32)
    y = body + 44
    fl = font(SANS_SEMI, 40)
    if text_w(fl, w.label) <= rw:
        draw.text((rx, y), w.label, font=fl, fill=BLACK, anchor="ls")
        y += 48
    else:  # long condition: two smaller lines, pulled up a little
        fl = font(SANS_SEMI, 32)
        lines, _ = fit_lines(w.label, fl, rw, 2)
        y -= 8
        for ln in lines:
            draw.text((rx, y), ln, font=fl, fill=BLACK, anchor="ls")
            y += 38
        y += 4
    draw.text((rx, y), f"Feels like {fmt_temp(w.feels_c)}", font=fs, fill=INK2, anchor="ls")
    y += 44
    draw.text((rx, y), f"High {fmt_temp(w.high_c)}  ·  Low {fmt_temp(w.low_c)}", font=fs, fill=INK2, anchor="ls")

    # Rain outlook line + 12 h precipitation-probability bars
    rain_y = body + 188
    frain = font(SANS_MED, 32)
    fcap = font(SANS, 22)
    cap = "chance of rain, next 12 h" if w.hours else ""
    cap_w = text_w(fcap, cap) + 24 if cap else 0
    draw.text((M, rain_y), ellipsize(w.rain_text, frain, CW - cap_w), font=frain, fill=BLACK, anchor="ls")
    if cap:
        draw.text((W - M, rain_y), cap, font=fcap, fill=GREY, anchor="rs")
    draw_rain_bars(draw, w.hours, rain_y + 16, top + height - 12, tz, fr)


def _weather_compact(page, draw, w: WeatherView, kicker_y: int, top: int, height: int, tz, fr: Frame) -> None:
    """Weather block above the aircraft (landscape): large icon + temperature with the condition
    beside them; feels-like/high/low on one full-width line; rain outlook and 12 h bars below.
    Text is black or near-black for legibility at arm's length."""
    body = kicker_y + 16
    icon_sz = 136
    darken_paste(page, weather_icon(w.icon, w.is_day, icon_sz), (fr.l - 6, body))
    ft = font(DISPLAY, 124)
    temp_s = fmt_temp(w.temp_c)
    tx = fr.l + icon_sz + 10
    temp_base = body + 114
    draw.text((tx, temp_base), temp_s, font=ft, fill=BLACK, anchor="ls")
    rx = tx + int(text_w(ft, temp_s)) + 34
    rw = fr.r - rx
    lines = None
    for size in (38, 34, 30):          # one line if it fits ...
        fl = font(SANS_SEMI, size)
        if text_w(fl, w.label) <= rw:
            lines = [w.label]
            break
    if lines is None:                  # ... else two lines, broken between words only
        for size in (32, 30, 28, 26, 24):
            fl = font(SANS_SEMI, size)
            if all(text_w(fl, wd) <= rw for wd in w.label.split()):
                lines, _ = fit_lines(w.label, fl, rw, 2)
                if len(wrap(w.label, fl, rw)) <= 2:
                    break
    lh = int(fl.size * 1.12)
    y = temp_base - 40 - (len(lines) - 1) * lh // 2      # centred on the digits
    for ln in lines:
        draw.text((rx, y), ln, font=fl, fill=BLACK, anchor="ls")
        y += lh
    fs = font(SANS_MED, 30)
    line = f"Feels like {fmt_temp(w.feels_c)}  ·  High {fmt_temp(w.high_c)}  ·  Low {fmt_temp(w.low_c)}"
    draw.text((fr.l, body + 166), ellipsize(line, fs, fr.w), font=fs, fill=INK2, anchor="ls")
    rain_y = body + 212
    fcap = font(SANS, 21)
    cap = "next 12 h" if w.hours else ""
    cap_w = text_w(fcap, cap) + 20 if cap else 0
    frain = font(SANS_SEMI, 28)
    draw.text((fr.l, rain_y), ellipsize(w.rain_text, frain, fr.w - cap_w), font=frain, fill=BLACK, anchor="ls")
    if cap:
        draw.text((fr.r, rain_y), cap, font=fcap, fill=INK2, anchor="rs")
    draw_rain_bars(draw, w.hours, rain_y + 14, top + height - 8, tz, fr, label_size=24, label_fill=INK2)


def draw_rain_bars(draw, hours, top: int, bottom: int, tz, fr: Frame = FULL,
                   label_size: int = 22, label_fill: int = GREY) -> None:
    if not hours:
        return
    flab = font(SANS, label_size)
    label_h = label_size + 6
    chart_bottom = bottom - label_h
    chart_h = max(20, chart_bottom - top)
    n = len(hours)
    gap = 8
    bw = (fr.w - gap * (n - 1)) / n
    for i, h in enumerate(hours):
        x0 = fr.l + i * (bw + gap)
        x1 = x0 + bw
        pop = h.get("pop")
        # track
        draw.rectangle([x0, chart_bottom - 3, x1, chart_bottom], fill=RULE)
        if pop is None:
            draw.text(((x0 + x1) / 2, chart_bottom - 8), "?", font=flab, fill=label_fill, anchor="ms")
        elif pop > 0:
            bh = max(4, chart_h * pop / 100)
            draw.rectangle([x0, chart_bottom - bh, x1, chart_bottom], fill=INK2 if pop < 50 else BLACK)
        if i % 3 == 0:
            draw.text((x0, bottom), fmt_hm(h["t"], tz), font=flab, fill=label_fill, anchor="ls")


def draw_news(draw, model: DashboardModel, top: int, height: int, fr: Frame = FULL,
              sizes: tuple[int, ...] = (54, 50, 46, 42), desc: tuple[int, int] = (32, 42),
              max_lines: int = 3, desc_fill: int = INK2) -> None:
    n = model.news
    kicker_y = top + 30
    if isinstance(n, SectionError):
        section_header(draw, kicker_y, "News", fr=fr)
        missing(draw, kicker_y + 20, height - 50, n.message, fr)
        return
    now_ts = model.now.timestamp()
    stale_age = (now_ts - n.fetched_at) if n.stale else None
    label = f"{n.publisher} · {n.section}" if n.section else n.publisher
    section_header(draw, kicker_y, label, fmt_published(n.published, model.now), stale_age, fr)

    avail_top = kicker_y + 24
    avail_bottom = top + height - 12
    # Headline: try progressively smaller sizes to keep within max_lines.
    for size in sizes:
        fh = font(SERIF_HEAD, size)
        lines, trunc = fit_lines(n.title, fh, fr.w, max_lines)
        if not trunc:
            break
    lh = int(size * 1.16)
    y = avail_top + int(size * 0.95)
    for ln in lines:
        draw.text((fr.l, y), ln, font=fh, fill=BLACK, anchor="ls")
        y += lh
    y -= lh
    # Description (feed-supplied) in the remaining space.
    if n.description:
        dsize, dlh = desc
        fdsc = font(SERIF, dsize)
        y += 18 + dlh
        max_lines = max(0, (avail_bottom - (y - dsize)) // dlh)
        if max_lines:
            dl, _ = fit_lines(n.description, fdsc, fr.w, int(max_lines))
            for ln in dl:
                draw.text((fr.l, y), ln, font=fdsc, fill=desc_fill, anchor="ls")
                y += dlh


def draw_radar(page, draw, cx: int, cy: int, r: int, a: AircraftView) -> None:
    draw.ellipse([cx - r, cy - r, cx + r, cy + r], outline=RULE, width=2)
    draw.ellipse([cx - r / 2, cy - r / 2, cx + r / 2, cy + r / 2], outline=LIGHT, width=2)
    draw.line([cx, cy - r + 6, cx, cy + r - 6], fill=LIGHT, width=1)
    draw.line([cx - r + 6, cy, cx + r - 6, cy], fill=LIGHT, width=1)
    fn = font(SANS_SEMI, 22)
    draw.text((cx, cy - r - 8), "N", font=fn, fill=GREY, anchor="ms")
    # home marker
    draw.ellipse([cx - 7, cy - 7, cx + 7, cy + 7], fill=BLACK)
    fr = font(SANS, 20)
    draw.text((cx, cy + r + 8), f"radius {a.radius_km:g} km", font=fr, fill=GREY, anchor="mt")
    ac = a.nearest
    if not ac:
        return
    frac = min(1.0, ac["distance_km"] / a.radius_km)
    ang = math.radians(ac["bearing_from_home_deg"])
    px = cx + frac * (r - 4) * math.sin(ang)
    py = cy - frac * (r - 4) * math.cos(ang)
    draw.line([cx, cy, px, py], fill=GREY, width=2)
    size = 46
    icon = plane_icon(size, ac.get("track_deg"))
    if ac.get("track_deg") is None:
        draw.ellipse([px - 9, py - 9, px + 9, py + 9], fill=BLACK)
    else:
        darken_paste(page, icon, (int(px - size / 2), int(py - size / 2)))


MAP_W, MAP_H = 432, 288       # portrait: 3:2 box for the map (or radar fallback)
MAP_W_L, MAP_H_L = 624, 204   # landscape: full width of the right column, under the weather
PHOTO_W, PHOTO_H = MAP_W, MAP_H


def map_size(orientation: str = "portrait") -> tuple[int, int]:
    return (MAP_W_L, MAP_H_L) if orientation == "landscape" else (MAP_W, MAP_H)


@lru_cache(maxsize=8)
def _eink_photo(path: str, mtime: float, w: int, h: int) -> Image.Image:
    """Fit a photo into w x h (letterboxed, nothing cropped), boost contrast and
    Floyd-Steinberg dither it to the panel's 16 grey levels."""
    im = Image.open(path).convert("L")
    im = ImageOps.contain(im, (w, h), Image.Resampling.LANCZOS)
    im = ImageOps.autocontrast(im, cutoff=1)
    im = im.filter(ImageFilter.UnsharpMask(radius=1.2, percent=60, threshold=2))
    pal = Image.new("P", (1, 1))
    pal.putpalette([v for i in range(16) for v in (i * 17,) * 3] + [0] * (768 - 48))
    im = im.convert("RGB").quantize(palette=pal, dither=Image.Dither.FLOYDSTEINBERG).convert("L")
    box = Image.new("L", (w, h), WHITE)
    box.paste(im, ((w - im.width) // 2, (h - im.height) // 2))
    return box


def load_photo(path: str | None, w: int, h: int) -> Image.Image | None:
    if not path:
        return None
    try:
        from pathlib import Path as _P

        return _eink_photo(path, _P(path).stat().st_mtime, w, h)
    except Exception:  # noqa: BLE001 - a broken cache file must never break the page
        return None


def _nice_km(max_km: float) -> float:
    for v in (0.5, 1, 2, 5, 10, 20, 50):
        if v >= max_km * 0.45:
            return v
    return 50


def draw_map(page, draw, bx: int, by: int, a: AircraftView, MAP_W: int = MAP_W, MAP_H: int = MAP_H) -> None:
    view = a.map_view
    # Lighten the map so the markers stand out; panel shows 16 greys.
    base = a.map_image.point(lambda v: 255 - int((255 - v) * 0.88))
    page.paste(base, (bx, by))
    clip = (bx, by, bx + MAP_W - 1, by + MAP_H - 1)

    def inside(px, py, pad=0):
        return bx + pad <= px <= bx + MAP_W - 1 - pad and by + pad <= py <= by + MAP_H - 1 - pad

    hx, hy = view.project(*a.home)
    hx, hy = bx + hx, by + hy
    ac = a.nearest
    px = py = None
    if ac and ac.get("lat") is not None:
        px, py = view.project(ac["lat"], ac["lon"])
        px, py = bx + px, by + py
        # line home -> aircraft
        draw.line([(hx, hy), (px, py)], fill=WHITE, width=6)
        draw.line([(hx, hy), (px, py)], fill=INK2, width=2)

    # Home marker + label (label on the side away from the aircraft)
    draw.ellipse([hx - 11, hy - 11, hx + 11, hy + 11], fill=WHITE)
    draw.ellipse([hx - 8, hy - 8, hx + 8, hy + 8], fill=BLACK)
    draw.ellipse([hx - 3, hy - 3, hx + 3, hy + 3], fill=WHITE)
    fl = font(SANS_SEMI, 22)
    right = px is None or px < hx
    lx = hx + 16 if right else hx - 16
    if not inside(lx + (text_w(fl, "Home") if right else -text_w(fl, "Home")), hy, 4):
        right, lx = not right, (hx - 16 if right else hx + 16)
    draw.text((lx, hy), "Home", font=fl, fill=BLACK, anchor="lm" if right else "rm",
              stroke_width=4, stroke_fill=WHITE)

    # Aircraft, nose along its track, with a white halo
    if px is not None:
        size = 46
        icon = plane_icon(size, ac.get("track_deg"))
        ix, iy = int(px - size / 2), int(py - size / 2)
        grown = icon.filter(ImageFilter.MinFilter(7))
        page.paste(WHITE, (ix, iy, ix + size, iy + size), grown.point(lambda v: 255 if v < 128 else 0))
        darken_paste(page, icon, (ix, iy))

    # Scale bar (bottom left) and north arrow (top right)
    mpp = view.metres_per_px(a.home[0])
    km = _nice_km(MAP_W * 0.3 * mpp / 1000)
    L = int(km * 1000 / mpp)
    sx, sy = bx + 12, by + MAP_H - 14
    fs = font(SANS_SEMI, 18)
    lab = f"{km:g} km"
    draw.rectangle([sx - 6, sy - 26, sx + L + 6, sy + 7], fill=WHITE)
    draw.line([(sx, sy), (sx + L, sy)], fill=BLACK, width=3)
    for t in (sx, sx + L):
        draw.line([(t, sy - 7), (t, sy)], fill=BLACK, width=2)
    draw.text((sx + L / 2, sy - 9), lab, font=fs, fill=BLACK, anchor="ms")
    nx, ny = bx + MAP_W - 22, by + 14
    draw.rectangle([nx - 13, ny - 6, nx + 13, ny + 34], fill=WHITE)
    draw.polygon([(nx, ny - 2), (nx - 7, ny + 12), (nx + 7, ny + 12)], fill=BLACK)
    draw.text((nx, ny + 31), "N", font=fs, fill=BLACK, anchor="ms")

    if px is not None and not inside(px, py):
        draw.text((bx + MAP_W // 2, by + 18), "aircraft outside map", font=fs, fill=BLACK, anchor="mt",
                  stroke_width=3, stroke_fill=WHITE)
    draw.rectangle(clip, outline=INK2, width=1)
    # anything drawn past the box edge (halo, label) is cleaned up by re-whitening the margins
    page.paste(WHITE, (bx - 40, by - 6, bx, by + MAP_H + 6))


def draw_aircraft(page, draw, model: DashboardModel, top: int, height: int, tz, fr: Frame = FULL,
                  map_wh: tuple[int, int] = (MAP_W, MAP_H), stacked: bool = False) -> None:
    """Map (or radar) with the details beside it (portrait) or below it (stacked, landscape)."""
    MAP_W, MAP_H = map_wh
    M, W = fr.l, fr.r + fr.l           # local names: same arithmetic as the portrait original
    a = model.aircraft
    kicker_y = top + 30
    if isinstance(a, SectionError):
        section_header(draw, kicker_y, "Nearest tracked aircraft", "OpenSky Network", fr=fr)
        missing(draw, kicker_y + 20, height - 50, a.message, fr)
        return
    now_ts = model.now.timestamp()
    stale_age = (now_ts - a.fetched_at) if a.stale else None
    ac = a.nearest
    if ac:
        pos_age = now_ts - ac["time_position"]
        seen = f"seen {fmt_hm(ac['time_position'], tz)}, {fmt_age(pos_age)} ago"
    else:
        seen = f"checked {fmt_hm(a.data_time, tz)}, {fmt_age(now_ts - a.data_time)} ago"
    # Narrow (stacked) column: the time moves to the line under the map so the label fits.
    section_header(draw, kicker_y, "Nearest tracked aircraft", "" if stacked else f"OpenSky · {seen}", stale_age, fr)

    # Left: real map with home and the aircraft (radar drawing if the map isn't available)
    bx, by = M, kicker_y + 20
    info = a.info or {}
    has_map = (a.map_image is not None and a.map_view is not None and a.home is not None
               and a.map_image.size == (MAP_W, MAP_H))
    if has_map:
        draw_map(page, draw, bx, by, a, MAP_W, MAP_H)
    else:
        draw_radar(page, draw, bx + MAP_W // 2, by + MAP_H // 2 - 6, min(MAP_W, MAP_H) // 2 - 36, a)

    # Credits under the box
    fcred = font(SANS, 20)
    cy = by + MAP_H + 26
    first_w = MAP_W                   # stacked: the first credit line shares its row with "seen …"
    if stacked:
        fseen = font(SANS_MED, 20)
        draw.text((bx + MAP_W, cy), seen[0].upper() + seen[1:], font=fseen, fill=INK2, anchor="rs")
        first_w = MAP_W - int(text_w(fseen, seen)) - 24
    cred_w = first_w
    if has_map and stacked:
        # Narrow column: the map credit goes inside the map's bottom-right corner (as on web maps)
        from .basemap import ATTRIBUTION

        fa_ = font(SANS, 17)
        tw_ = text_w(fa_, ATTRIBUTION)
        ax, ay = bx + MAP_W - 4, by + MAP_H - 6
        draw.rectangle([ax - tw_ - 8, ay - 19, ax, ay + 4], fill=WHITE)
        draw.text((ax - 4, ay), ATTRIBUTION, font=fa_, fill=INK2, anchor="rs")
    elif has_map:
        from .basemap import ATTRIBUTION

        draw.text((bx, cy), ellipsize(ATTRIBUTION, fcred, first_w), font=fcred, fill=GREY, anchor="ls")
        cy += 24
        cred_w = MAP_W
    if ac and info.get("found"):
        rt = info.get("route") or {}
        srcs = [info.get("details_source"), "adsbdb.com" if info.get("airline_source") else None,
                "OpenSky" if rt.get("origin") else None,
                rt.get("destination_source") if rt.get("destination") else None]
        srcs = list(dict.fromkeys(x for x in srcs if x))
        draw.text((bx, cy), ellipsize(f"Data: {' · '.join(srcs)}", fcred, cred_w), font=fcred, fill=GREY,
                  anchor="ls")

    # Details: right of the map (portrait) or below it (stacked)
    if stacked:
        x, wcol = fr.l, fr.w
        y0 = by + MAP_H + 26 + 52        # first text baseline below the credit line
    else:
        x = bx + MAP_W + 32
        wcol = W - M - x
        y0 = by + 44
    if not ac:
        f1 = font(SANS_SEMI, 38)
        f2 = font(SANS, 28)
        draw.text((x, y0 + 16), "No aircraft nearby", font=f1, fill=BLACK, anchor="ls")
        for i, ln in enumerate(fit_lines(f"No tracked airborne aircraft within {a.radius_km:g} km", f2, wcol, 2)[0]):
            draw.text((x, y0 + 60 + i * 36), ln, font=f2, fill=INK2, anchor="ls")
        return

    # Callsign, with registration / ICAO24 right-aligned on the same line
    fg = font(SANS, 22)
    reg = info.get("registration")
    ident = reg or f"ICAO {ac['icao24'].upper()}"
    ident_w = text_w(fg, ident)
    name = ac.get("callsign") or f"ICAO {ac['icao24'].upper()}"
    if not ac.get("callsign") and not reg:
        ident, ident_w = "", 0
    fc = font(DISPLAY_MED, 50 if stacked else 56)
    y = y0
    draw.text((x, y), ellipsize(name, fc, wcol - ident_w - 12), font=fc, fill=BLACK, anchor="ls")
    if ident:
        draw.text((W - M, y), ident, font=fg, fill=GREY, anchor="rs")

    airline = info.get("airline") or info.get("operator")
    model_s = info.get("model")
    fa = font(SANS_SEMI, 28)
    fm = font(SANS, 26)
    y += 38
    if info.get("found") or info.get("airline"):
        if airline:
            draw.text((x, y), ellipsize(airline, fa, wcol), font=fa, fill=BLACK, anchor="ls")
            y += 32
        draw.text((x, y), ellipsize(model_s or "Type not in database", fm, wcol), font=fm,
                  fill=INK2 if model_s else GREY, anchor="ls")
    elif a.details_enabled and not info:
        draw.text((x, y), "Looking up aircraft details…", font=fm, fill=GREY, anchor="ls")
    elif a.details_enabled:
        draw.text((x, y), "Type not in database", font=fm, fill=GREY, anchor="ls")
    else:
        draw.text((x, y), f"ICAO {ac['icao24'].upper()}", font=fm, fill=GREY, anchor="ls")

    # Route + live state, as key/value rows
    fk = font(SANS_SEMI, 24)
    fv = font(SANS, 24)
    fvg = font(SANS, 22)
    lh = 34
    after_model = y
    rows: list[tuple[str, str, bool]] = []      # (key, value, greyed)
    route = info.get("route")
    if route and route.get("origin"):
        # origin = observed take-off airport; destination only if a database agrees with it
        rows.append(("From", airport_label(route["origin"]), False))
        dest = route.get("destination")
        rows.append(("To", airport_label(dest), False) if dest else ("To", "not known", True))
    elif not a.details_enabled or not info or not ac.get("callsign"):
        pass
    elif info.get("route_note") == "looking up":
        rows.append(("Route", "looking up…", True))
    else:
        rows.append(("Route", "not known (take-off not seen)", True))
    dist = f"{ac['distance_km']:.1f} km {compass16(ac['bearing_from_home_deg'])}"
    trk = ac.get("track_deg")
    rows.append(("Position", f"{dist}, heading {compass16(trk)}" if trk is not None else dist, False))
    alt = ac.get("altitude_m")
    if alt is None:
        alt_s = "not reported"
    elif alt < 60:
        kind = "baro" if ac.get("altitude_kind") == "barometric" else "GPS"
        alt_s = f"near ground ({kind} {fmt_signed(round(alt))} m)"
    else:
        alt_s = f"{group(round(alt, -1))} m ({group(round(alt * 3.28084, -2))} ft)"
        vr = ac.get("vertical_rate_ms")
        if vr is not None and abs(vr) >= 1.0:
            alt_s += " ↑" if vr > 0 else " ↓"
    rows.append(("Altitude", alt_s, False))
    v = ac.get("velocity_ms")
    rows.append(("Speed", f"{group(v * 3.6)} km/h ({group(v * 1.943844)} kt)" if v is not None else "not reported",
                 False))
    key_w = max(text_w(fk, k) for k, _, _ in rows) + 14
    if stacked:
        y = after_model + 42
    else:
        y = by + MAP_H + 50 - (len(rows) - 1) * lh   # bottom row aligns with the last credit line
    for k, val, grey in rows:
        draw.text((x, y), k, font=fk, fill=BLACK, anchor="ls")
        f = fvg if grey else fv
        draw.text((x + key_w, y), ellipsize(val, f, wcol - key_w), font=f, fill=GREY if grey else INK2, anchor="ls")
        y += lh


def airport_label(ap: dict) -> str:
    """'Amsterdam (AMS)'; falls back to the airport name or ICAO code."""
    code = ap.get("iata") or ap.get("icao") or "?"
    place = (ap.get("city") or ap.get("name") or "").split(",")[-1].strip()   # "Ingliston, Edinburgh"
    return f"{place} ({code})" if place else code


def draw_footer(draw, model: DashboardModel, y: int, fr: Frame = FULL) -> None:
    f = font(SANS, 24)
    left = f"Updated {model.now:%H:%M}"
    if model.location_note:
        left += f" · {model.location_note}"
    draw.text((fr.l, y), ellipsize(left, f, fr.w * 0.6), font=f, fill=GREY, anchor="ls")
    right_parts = []
    hint = model.extras.get("exit_hint")
    if hint:
        right_parts.append(hint)
    if model.battery is not None:
        b = f"Battery {model.battery}%"
        if model.charging:
            b += " (charging)"
        right_parts.append(b)
    if right_parts:
        fb = font(SANS_SEMI, 24) if (model.battery is not None and model.battery <= 15 and not model.charging) else f
        draw.text((fr.r, y), "  ·  ".join(right_parts), font=fb, fill=GREY if fb is f else BLACK, anchor="rs")


def draw_mock_banner(draw, width: int = W) -> None:
    draw.rectangle([0, 0, width, 64], fill=BLACK)
    f = font(SANS_BOLD, 30)
    draw.text((width / 2, 32), "PREVIEW  ·  SAMPLE DATA  ·  NOT LIVE", font=f, fill=WHITE, anchor="mm")


# ----------------------------------------------------------------------------- page
# Section boxes: (top, height)
LAYOUT = {
    "header": 56,
    "clock_top": 96,
    "rule1": 370,
    "weather": (370, 312),
    "rule2": 682,
    "news": (682, 300),
    "rule3": 982,
    "aircraft": (982, 410),
    "footer_rule": 1392,
    "footer": 1426,
}


# Landscape: left column (clock, news) | right column (weather, then aircraft with its map)
LEFT = Frame(LM, 712)
RIGHT = Frame(768, LW - LM)
LAYOUT_LANDSCAPE = {
    "header": 52,
    "clock_top": 80,
    "rule1": 338,
    "news": (338, 668),
    "weather": (60, 340),        # starts below the 64 px SAMPLE DATA banner of previews
    "rule_r": 400,
    "aircraft": (400, 606),
    "divider_x": 740,
    "footer_rule": 1016,
    "footer": 1050,
}


def render_landscape(model: DashboardModel) -> Image.Image:
    tz = model.now.tzinfo
    L = LAYOUT_LANDSCAPE
    page = Image.new("L", (LW, LH), WHITE)
    draw = ImageDraw.Draw(page)
    if model.mock:
        draw_mock_banner(draw, LW)
    else:
        spaced(draw, (LEFT.l, L["header"]), model.location_name.upper(), font(SANS_SEMI, 24), GREY,
               tracking=0.12, max_width=LEFT.w)
    # left: time, then the news story large
    draw_clock(draw, model, L["clock_top"], LEFT, max_size=220, date_size=(56, 52, 48, 44), date_gap=70,
               date_font=SERIF_DISPLAY_SEMI)
    rule(draw, L["rule1"], fill=BLACK, width=3, fr=LEFT)
    draw_news(draw, model, *L["news"], fr=LEFT, sizes=(64, 58, 54, 50, 46), desc=(38, 50), max_lines=5,
              desc_fill=BLACK)
    # right: weather above the aircraft
    draw_weather(page, draw, model, *L["weather"], tz, fr=RIGHT, compact=True)
    rule(draw, L["rule_r"], fr=RIGHT)
    draw_aircraft(page, draw, model, *L["aircraft"], tz, fr=RIGHT, map_wh=(MAP_W_L, MAP_H_L), stacked=True)
    dx = L["divider_x"]
    draw.line([(dx, L["weather"][0] + 16), (dx, L["footer_rule"] - 24)], fill=RULE, width=1)
    full = Frame(LM, LW - LM)
    rule(draw, L["footer_rule"], fill=RULE, width=1, fr=full)
    draw_footer(draw, model, L["footer"], full)
    if model.mock:
        draw.text((LW / 2, L["footer"]), "SAMPLE DATA", font=font(SANS_BOLD, 24), fill=BLACK, anchor="ms")
    return quantize16(page)


def render(model: DashboardModel, orientation: str = "portrait") -> Image.Image:
    """Upright page: 1072x1448 (portrait) or 1448x1072 (landscape)."""
    if orientation == "landscape":
        return render_landscape(model)
    tz = model.now.tzinfo
    page = Image.new("L", (W, H), WHITE)
    draw = ImageDraw.Draw(page)

    if model.mock:
        draw_mock_banner(draw)
    else:
        f = font(SANS_SEMI, 24)
        spaced(draw, (M, LAYOUT["header"]), model.location_name.upper(), f, GREY, tracking=0.12)

    draw_clock(draw, model, LAYOUT["clock_top"])
    rule(draw, LAYOUT["rule1"], fill=BLACK, width=3)
    draw_weather(page, draw, model, *LAYOUT["weather"], tz)
    rule(draw, LAYOUT["rule2"])
    draw_news(draw, model, *LAYOUT["news"])
    rule(draw, LAYOUT["rule3"])
    draw_aircraft(page, draw, model, *LAYOUT["aircraft"], tz)
    rule(draw, LAYOUT["footer_rule"], fill=RULE, width=1)
    draw_footer(draw, model, LAYOUT["footer"])
    if model.mock:
        f = font(SANS_BOLD, 24)
        draw.text((W / 2, LAYOUT["footer"]), "SAMPLE DATA", font=f, fill=BLACK, anchor="ms")
    return quantize16(page)


def quantize16(im: Image.Image) -> Image.Image:
    """Snap to the 16 grey levels the E Ink panel can show (0, 17, ..., 255)."""
    lut = [min(255, int(round(v / 17.0)) * 17) for v in range(256)]
    return im.point(lut)


def to_png(im: Image.Image) -> bytes:
    buf = io.BytesIO()
    im.save(buf, format="PNG", optimize=False, compress_level=6)
    return buf.getvalue()


# ----------------------------------------------------------------------------- device output
# How the device is turned for landscape use -> how the upright landscape page is rotated into a
# portrait framebuffer. Turned left (counter-clockwise): the viewer's "up" is the panel's right
# edge, so the page is rotated 90 degrees clockwise.
LANDSCAPE_TURNS = {"left": Image.Transpose.ROTATE_270, "right": Image.Transpose.ROTATE_90}


def for_device(im: Image.Image, turn: str | None) -> Image.Image:
    """Rotate a landscape page into the portrait framebuffer; portrait pages pass through."""
    if im.width > im.height:
        return im.transpose(LANDSCAPE_TURNS[turn or "left"])
    return im


# ----------------------------------------------------------------------------- screen sizes
# The layouts are designed at 1072x1448 / 1448x1072 (Kindle Paperwhite 3/4, 300 ppi). Kindles of this
# shape are all about 3.6" wide, so scaling the finished page to another resolution keeps text at the
# same *physical* size. Supported range for requested sizes:
MIN_SIDE, MAX_SIDE = 300, 4096
COMPACT_SCALE = 0.7      # below this (e.g. 600x800, 758x1024) the map is replaced by the radar


def parse_size(w: int | None, h: int | None, allow_landscape: bool = False) -> tuple[int, int]:
    """Validated target size; (W, H) when not given. Device framebuffers are portrait; a wider
    size is only accepted for upright landscape pages (browsers held sideways)."""
    if w is None and h is None:
        return W, H
    if w is None or h is None:
        raise ValueError("give both w and h")
    w, h = int(w), int(h)
    if not (MIN_SIDE <= w <= MAX_SIDE and MIN_SIDE <= h <= MAX_SIDE):
        raise ValueError(f"size must be within {MIN_SIDE}..{MAX_SIDE} px")
    if w > h and not allow_landscape:
        raise ValueError("only portrait screens are supported (w <= h)")
    return w, h


def scale_for(size: tuple[int, int], design: tuple[int, int] = (W, H)) -> float:
    return min(size[0] / design[0], size[1] / design[1])


def fit_to_screen(im: Image.Image, size: tuple[int, int]) -> Image.Image:
    """Scale a finished page to `size`, keeping its aspect ratio (white letterbox), and snap to 16
    greys. Upscaling gets a light sharpen."""
    if im.size == size:
        return im
    s = scale_for(size, im.size)
    nw, nh = max(1, round(im.width * s)), max(1, round(im.height * s))
    out = im.resize((nw, nh), Image.Resampling.LANCZOS)
    if s > 1.0:
        out = out.filter(ImageFilter.UnsharpMask(radius=1.0 * s, percent=80, threshold=1))
    canvas = Image.new("L", size, WHITE)
    canvas.paste(out, ((size[0] - nw) // 2, (size[1] - nh) // 2))
    return quantize16(canvas)


def render_png(model: DashboardModel, size: tuple[int, int] | None = None, orientation: str = "portrait",
               turn: str | None = None, upright: bool = False) -> tuple[bytes, float]:
    """PNG of `size` (default: the design size). Landscape pages are rotated into the portrait
    framebuffer for devices, or left `upright` for browsers."""
    t0 = time.perf_counter()
    page = (LW, LH) if orientation == "landscape" else (W, H)
    out = page if upright else (W, H)            # size of the image before scaling
    size = size or out
    if scale_for(size, out) < COMPACT_SCALE and isinstance(model.aircraft, AircraftView) and model.aircraft.map_image:
        import dataclasses

        model = dataclasses.replace(model, aircraft=dataclasses.replace(model.aircraft, map_image=None))
    im = render(model, orientation)
    if not upright:
        im = for_device(im, turn)
    png = to_png(fit_to_screen(im, size))
    return png, time.perf_counter() - t0
