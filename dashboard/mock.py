"""Clearly labelled SAMPLE data for layout previews and tests.

Every model built here has mock=True, so the renderer draws a black
"PREVIEW · SAMPLE DATA · NOT LIVE" banner. Nothing in this module is ever used
by the live /dashboard.png endpoint.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from .geo import haversine_km, initial_bearing_deg
from .model import AircraftView, DashboardModel, NewsView, SectionError, WeatherView

SCENARIOS = ("default", "long", "empty", "missing", "stale", "night")

LONG_TITLE = (
    "Extraordinarily long sample headline used to test wrapping: negotiators from forty-two "
    "countries agree provisional framework after marathon overnight talks in Brussels"
)
LONG_DESC = (
    "This is a deliberately verbose sample description. It keeps going well past the space "
    "available on the e-ink display so that the renderer has to wrap it across several lines and "
    "finally truncate it with an ellipsis rather than clipping text off the bottom of the section "
    "or overlapping the aircraft panel below it."
)


def _hours(now: datetime, pops: list[int]) -> list[dict]:
    start = now.replace(minute=0, second=0, microsecond=0)
    return [
        {"t": int((start + timedelta(hours=i)).timestamp()), "pop": p, "mm": round(p / 60, 1), "code": 61 if p >= 50 else 3}
        for i, p in enumerate(pops)
    ]


def build_mock_model(now: datetime, home_lat: float, home_lon: float, location_name: str,
                     scenario: str = "default") -> DashboardModel:
    ts = now.timestamp()
    if scenario not in SCENARIOS:
        raise ValueError(f"unknown scenario {scenario!r}; choose from {SCENARIOS}")

    pops = [10, 10, 20, 35, 60, 75, 80, 55, 30, 15, 10, 5]
    weather = WeatherView(
        temp_c=7.4, feels_c=4.6, label="Partly cloudy", icon="partly_cloudy", is_day=True,
        high_c=9.1, low_c=3.8,
        rain_text=f"Rain likely from {(now + timedelta(hours=4)).replace(minute=0):%H:%M}, 60% chance",
        hours=_hours(now, pops), observed_at=ts - 600, fetched_at=ts - 300,
    )
    news = NewsView(
        publisher="Sample Publisher", section="World",
        title="Sample headline: city council approves new cycling bridge across the river",
        description="Sample description supplied by the feed. One or two sentences giving the gist of the story.",
        published=ts - 2400, fetched_at=ts - 300,
    )
    # A sample aircraft 9 km north-east of home, flying south-west.
    ac_lat, ac_lon = home_lat + 0.058, home_lon + 0.085
    nearest = {
        "icao24": "abc123", "callsign": "SAMPLE1", "lat": ac_lat, "lon": ac_lon,
        "distance_km": haversine_km(home_lat, home_lon, ac_lat, ac_lon),
        "bearing_from_home_deg": initial_bearing_deg(home_lat, home_lon, ac_lat, ac_lon),
        "altitude_m": 1828.8, "altitude_kind": "barometric", "velocity_ms": 92.6, "track_deg": 236.0,
        "vertical_rate_ms": -4.2, "time_position": ts - 42, "last_contact": ts - 40,
    }
    aircraft = AircraftView(nearest=nearest, radius_km=25, data_time=ts - 40, fetched_at=ts - 38,
                            authenticated=False, interval_s=300)
    # SAMPLE lookup result (no photo -> radar). Invented names; the page carries the SAMPLE banner.
    sample_ap = lambda city, code: {"iata": code, "icao": "X" + code, "city": city, "name": city, "lat": 0, "lon": 0}
    aircraft.info = {
        "found": True, "airline": "Sample Airways", "model": "Sampleplane SP-100", "registration": "PH-SMP",
        "details_source": "adsbdb.com", "airline_source": "adsbdb.com (callsign)", "photo_path": None,
        "route": {"origin": sample_ap("Sampleton", "SMP"), "destination": sample_ap("Sample City", "SCY"),
                  "origin_source": "OpenSky track", "destination_source": "hexdb.io"},
    }
    model = DashboardModel(now=now, location_name=location_name, weather=weather, news=news,
                           aircraft=aircraft, mock=True, battery=82, charging=True)

    if scenario == "long":
        news.title, news.description = LONG_TITLE, LONG_DESC
        news.publisher, news.section = "Sample Publisher With A Long Name", "International Affairs"
        weather.label = "Thunderstorm with heavy hail"
        weather.icon = "thunder"
        weather.temp_c, weather.feels_c, weather.high_c, weather.low_c = -12.6, -19.2, -8.0, -14.5
        nearest.update(callsign="WWWWWWWW", altitude_m=11277.6, velocity_ms=262.4, vertical_rate_ms=0.0,
                       track_deg=358.0)
        aircraft.info.update(airline="Sample International Airline Company With A Long Name",
                             model="Sample Aerospace Widebody 999-900ER Extended Range", registration="PH-WWWW")
        aircraft.info["route"] = {"origin": sample_ap("Sample-sur-Mer-les-Longues-Pistes", "SMQ"),
                                  "destination": None, "origin_source": "OpenSky track"}
    elif scenario == "empty":
        aircraft.nearest = None
    elif scenario == "missing":
        model.weather = SectionError("Weather unavailable — retrying")
        model.news = SectionError("News unavailable — retrying")
        model.aircraft = SectionError("Aircraft data unavailable — retrying")
        model.battery, model.charging = 12, False
    elif scenario == "stale":
        weather.fetched_at = ts - 3 * 3600
        news.fetched_at = ts - 5 * 3600
        aircraft.fetched_at = ts - 1800
        weather.stale = news.stale = aircraft.stale = True
        nearest.update(time_position=ts - 1810, altitude_m=None, velocity_ms=None, track_deg=None, callsign=None)
        aircraft.info = {"found": True, "model": "Sampleplane SP-100", "registration": None,
                         "details_source": "hexdb.io", "photo_path": None}
    elif scenario == "night":
        weather.is_day, weather.icon, weather.label = False, "clear", "Clear sky"
    return model
