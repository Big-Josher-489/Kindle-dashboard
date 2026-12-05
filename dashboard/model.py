"""View model: everything the renderer needs, already derived from source data.

Built either from live source states (`build_live_model`) or from mock.py.
`mock=True` makes the renderer print an unmistakable SAMPLE DATA banner.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from .config import Config
from .sources.aircraft_info import route_check
from .sources.weather import describe, rain_outlook


@dataclass
class WeatherView:
    temp_c: float | None
    feels_c: float | None
    label: str
    icon: str
    is_day: bool
    high_c: float | None
    low_c: float | None
    rain_text: str
    hours: list[dict[str, Any]]          # next 12 h: {"t": epoch, "pop": int|None, "mm": float|None}
    observed_at: float                   # model interval start (epoch)
    fetched_at: float
    stale: bool = False


@dataclass
class NewsView:
    publisher: str
    section: str
    title: str
    description: str
    published: float | None
    fetched_at: float
    stale: bool = False


@dataclass
class AircraftView:
    nearest: dict[str, Any] | None       # see sources.aircraft.select_nearest
    radius_km: float
    data_time: float                     # OpenSky response time (epoch)
    fetched_at: float
    authenticated: bool
    interval_s: float
    stale: bool = False
    # Looked-up details for `nearest` (see sources.aircraft_info): model, registration,
    # airline/operator, photo_path, photo_credit ... or None if not (yet) known.
    info: dict[str, Any] | None = None
    details_enabled: bool = True
    # Map background (see basemap): composed greyscale image + its View, or None -> radar.
    home: tuple[float, float] | None = None
    map_image: Any = None
    map_view: Any = None


@dataclass
class SectionError:
    """A section with no usable data at all (never fetched successfully)."""

    message: str


@dataclass
class DashboardModel:
    now: datetime                        # tz-aware local time
    location_name: str
    weather: WeatherView | SectionError
    news: NewsView | SectionError
    aircraft: AircraftView | SectionError
    mock: bool = False
    battery: int | None = None
    charging: bool | None = None
    location_note: str | None = None
    extras: dict[str, Any] = field(default_factory=dict)


def _weather_view(data: dict[str, Any], fetched_at: float, now_ts: float, cfg: Config, stale: bool) -> WeatherView:
    tz = cfg.location.tz
    label, icon = describe(data.get("code"))
    today = datetime.fromtimestamp(now_ts, tz).date()
    high = low = None
    for d in data.get("days", []):
        if datetime.fromtimestamp(d["t"], tz).date() == today:
            high, low = d.get("max"), d.get("min")
            break
    hours = [h for h in data.get("hours", []) if h["t"] + 3600 > now_ts][:12]
    return WeatherView(
        temp_c=data.get("temp_c"),
        feels_c=data.get("feels_c"),
        label=label,
        icon=icon,
        is_day=bool(data.get("is_day", True)),
        high_c=high,
        low_c=low,
        rain_text=rain_outlook(data.get("hours", []), now_ts, tz),
        hours=hours,
        observed_at=float(data.get("observed_at") or fetched_at),
        fetched_at=fetched_at,
        stale=stale,
    )


def build_live_model(cfg: Config, sources: dict[str, Any], now: datetime, battery=None, charging=None,
                     info=None, tiles=None, orientation: str | None = None) -> DashboardModel:
    """`orientation` (default: config) only decides the size of the map image."""
    now_ts = now.timestamp()

    def stale(src, limit: int) -> bool:
        age = src.state.age(now_ts)
        return age is not None and age > limit

    w = sources["weather"]
    if w.state.data:
        weather: WeatherView | SectionError = _weather_view(
            w.state.data, w.state.fetched_at, now_ts, cfg, stale(w, cfg.weather.stale_after_seconds)
        )
    else:
        weather = SectionError("Weather unavailable — retrying")

    n = sources["news"]
    if n.state.data:
        st = n.state.data["story"]
        news: NewsView | SectionError = NewsView(
            publisher=n.state.data.get("publisher", cfg.news.publisher),
            section=n.state.data.get("section", cfg.news.section),
            title=st["title"],
            description=st.get("description", ""),
            published=st.get("published"),
            fetched_at=n.state.fetched_at,
            stale=stale(n, cfg.news.stale_after_seconds),
        )
    else:
        news = SectionError("News unavailable — retrying")

    a = sources["aircraft"]
    if a.state.data:
        d = a.state.data
        aircraft: AircraftView | SectionError = AircraftView(
            nearest=d.get("nearest"),
            radius_km=float(d.get("radius_km", cfg.aircraft.radius_km)),
            data_time=float(d.get("response_time") or a.state.fetched_at),
            fetched_at=a.state.fetched_at,
            authenticated=bool(d.get("authenticated")),
            interval_s=a.interval,
            stale=stale(a, cfg.aircraft.stale_after_seconds),
            details_enabled=cfg.aircraft.details_lookup,
        )
        near = d.get("nearest") or {}
        if info is not None and near:
            aircraft.info = info.get(near.get("icao24"), near.get("callsign"))
            if aircraft.info is not None:
                rt = aircraft.info.get("route")
                if rt and rt.get("destination"):
                    ok, why = route_check(rt, near.get("lat"), near.get("lon"), near.get("track_deg"),
                                          near.get("vertical_rate_ms"), near.get("altitude_m"))
                    if not ok:   # database destination contradicts the live track: don't show it
                        aircraft.info["route"] = dict(rt, destination=None, destination_note=why)
        aircraft.home = (cfg.location.latitude, cfg.location.longitude)
        if tiles is not None:
            from .basemap import plan_view
            from .render import map_size

            plane = (near["lat"], near["lon"]) if near.get("lat") is not None else None
            view = plan_view(aircraft.home, plane, *map_size(orientation or cfg.display.orientation))
            aircraft.map_view, aircraft.map_image = view, tiles.compose(view)
    else:
        aircraft = SectionError("Aircraft data unavailable — retrying")

    return DashboardModel(
        now=now,
        location_name=cfg.location.name,
        weather=weather,
        news=news,
        aircraft=aircraft,
        mock=False,
        battery=battery,
        charging=charging,
    )
