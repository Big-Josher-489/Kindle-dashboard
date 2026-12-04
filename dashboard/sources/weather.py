"""Open-Meteo weather (no API key; free for non-commercial use).

All times are requested as unix epoch seconds (`timeformat=unixtime`) and converted
locally with zoneinfo, so DST transitions are handled by the tz database, not by
string parsing. `timezone=` is still passed so that *daily* aggregates (high/low)
follow local calendar days.
"""

from __future__ import annotations

from typing import Any

import httpx

from ..config import Config
from .base import RateLimited, Source, USER_AGENT, parse_retry_after

API_URL = "https://api.open-meteo.com/v1/forecast"

# WMO weather interpretation codes -> (label, icon key)
WMO: dict[int, tuple[str, str]] = {
    0: ("Clear sky", "clear"),
    1: ("Mainly clear", "mostly_clear"),
    2: ("Partly cloudy", "partly_cloudy"),
    3: ("Overcast", "overcast"),
    45: ("Fog", "fog"),
    48: ("Freezing fog", "fog"),
    51: ("Light drizzle", "drizzle"),
    53: ("Drizzle", "drizzle"),
    55: ("Heavy drizzle", "drizzle"),
    56: ("Freezing drizzle", "drizzle"),
    57: ("Heavy freezing drizzle", "drizzle"),
    61: ("Light rain", "rain"),
    63: ("Rain", "rain"),
    65: ("Heavy rain", "heavy_rain"),
    66: ("Freezing rain", "rain"),
    67: ("Heavy freezing rain", "heavy_rain"),
    71: ("Light snow", "snow"),
    73: ("Snow", "snow"),
    75: ("Heavy snow", "snow"),
    77: ("Snow grains", "snow"),
    80: ("Light showers", "showers"),
    81: ("Showers", "showers"),
    82: ("Violent showers", "heavy_rain"),
    85: ("Snow showers", "snow"),
    86: ("Heavy snow showers", "snow"),
    95: ("Thunderstorm", "thunder"),
    96: ("Thunderstorm, hail", "thunder"),
    99: ("Thunderstorm, heavy hail", "thunder"),
}


def describe(code: int | None) -> tuple[str, str]:
    if code is None:
        return ("Unknown", "unknown")
    return WMO.get(int(code), (f"Weather code {code}", "unknown"))


class WeatherSource(Source):
    name = "weather"
    min_retry_seconds = 60.0

    def __init__(self, cfg: Config, cache_dir=None):
        self.cfg = cfg
        super().__init__(cache_dir)

    @property
    def interval(self) -> float:
        return float(self.cfg.weather.refresh_seconds)

    def params(self) -> dict[str, Any]:
        loc = self.cfg.location
        return {
            "latitude": loc.latitude,
            "longitude": loc.longitude,
            "current": "temperature_2m,apparent_temperature,weather_code,is_day,precipitation,wind_speed_10m",
            "hourly": "precipitation_probability,precipitation,weather_code,temperature_2m",
            "daily": "temperature_2m_max,temperature_2m_min,precipitation_sum,precipitation_probability_max,sunrise,sunset",
            "timezone": loc.timezone,
            "timeformat": "unixtime",
            "forecast_days": 2,
            "temperature_unit": "celsius",
            "wind_speed_unit": "kmh",
            "precipitation_unit": "mm",
        }

    async def _fetch(self, client: httpx.AsyncClient) -> dict[str, Any]:
        r = await client.get(API_URL, params=self.params(), headers={"User-Agent": USER_AGENT})
        if r.status_code == 429:
            raise RateLimited(parse_retry_after(r.headers))
        r.raise_for_status()
        return parse_open_meteo(r.json())


def parse_open_meteo(j: dict[str, Any]) -> dict[str, Any]:
    """Normalise the Open-Meteo response; validates units so a config change can't silently
    switch the display to Fahrenheit or mph."""
    cu = j.get("current_units", {})
    if cu.get("temperature_2m") not in ("°C", None):
        raise ValueError(f"unexpected temperature unit {cu.get('temperature_2m')!r}")
    cur = j["current"]
    hourly = j.get("hourly", {})
    daily = j.get("daily", {})
    hours = [
        {
            "t": int(t),
            "pop": _get(hourly, "precipitation_probability", i),
            "mm": _get(hourly, "precipitation", i),
            "code": _get(hourly, "weather_code", i),
            "temp": _get(hourly, "temperature_2m", i),
        }
        for i, t in enumerate(hourly.get("time", []))
    ]
    days = [
        {
            "t": int(t),
            "max": _get(daily, "temperature_2m_max", i),
            "min": _get(daily, "temperature_2m_min", i),
            "mm": _get(daily, "precipitation_sum", i),
            "pop": _get(daily, "precipitation_probability_max", i),
            "sunrise": _get(daily, "sunrise", i),
            "sunset": _get(daily, "sunset", i),
        }
        for i, t in enumerate(daily.get("time", []))
    ]
    return {
        "observed_at": int(cur["time"]),           # epoch; start of the 15-min model interval
        "temp_c": cur.get("temperature_2m"),
        "feels_c": cur.get("apparent_temperature"),
        "code": cur.get("weather_code"),
        "is_day": bool(cur.get("is_day", 1)),
        "precip_mm": cur.get("precipitation"),
        "wind_kmh": cur.get("wind_speed_10m"),
        "hours": hours,
        "days": days,
        "utc_offset_seconds": j.get("utc_offset_seconds"),
    }


def _get(block: dict[str, list], key: str, i: int):
    seq = block.get(key)
    if not seq or i >= len(seq):
        return None
    return seq[i]


def rain_outlook(hours: list[dict[str, Any]], now_ts: float, tz, horizon_h: int = 12) -> str:
    """Plain-language rain forecast for the next `horizon_h` hours, from hourly data only."""
    upcoming = [h for h in hours if h["t"] + 3600 > now_ts][:horizon_h]
    if not upcoming:
        return "Rain forecast unavailable"

    def wet(h: dict[str, Any]) -> bool:
        return (h.get("mm") or 0) >= 0.2 or (h.get("pop") or 0) >= 50

    def hhmm(ts: int) -> str:
        from datetime import datetime

        return datetime.fromtimestamp(ts, tz).strftime("%H:%M")

    if wet(upcoming[0]):
        for h in upcoming[1:]:
            if not wet(h):
                return f"Rain now, easing by {hhmm(h['t'])}"
        total = sum((h.get("mm") or 0) for h in upcoming)
        return f"Rain for the next {len(upcoming)} hours ({total:.1f} mm)"
    for h in upcoming[1:]:
        if wet(h):
            pop = h.get("pop")
            chance = f", {pop}% chance" if pop is not None else ""
            return f"Rain likely from {hhmm(h['t'])}{chance}"
    peak = max((h.get("pop") or 0) for h in upcoming)
    if peak >= 25:
        return f"Mostly dry next {len(upcoming)} h, up to {peak}% chance"
    return f"Dry for the next {len(upcoming)} hours"
