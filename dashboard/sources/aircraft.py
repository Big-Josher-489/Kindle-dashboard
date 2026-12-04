"""OpenSky Network state vectors: nearest tracked airborne aircraft.

Only fields present in the state vector are shown (callsign / ICAO24, position,
altitude, velocity, track). Airline, type, origin and destination are NOT in the
state vector and are never shown or guessed.
"""

from __future__ import annotations

import logging
import time
from typing import Any

import httpx

from ..config import Config
from ..geo import bounding_box, haversine_km, initial_bearing_deg
from .base import RateLimited, Source, USER_AGENT, parse_retry_after

log = logging.getLogger(__name__)

STATES_URL = "https://opensky-network.org/api/states/all"
TOKEN_URL = "https://auth.opensky-network.org/auth/realms/opensky-network/protocol/openid-connect/token"

# State vector indices (OpenSky REST API docs)
ICAO24, CALLSIGN, ORIGIN_COUNTRY, TIME_POSITION, LAST_CONTACT, LON, LAT, BARO_ALT, ON_GROUND, \
    VELOCITY, TRUE_TRACK, VERTICAL_RATE, SENSORS, GEO_ALT, SQUAWK, SPI, POSITION_SOURCE = range(17)


def _num(v: Any) -> float | None:
    if isinstance(v, bool) or v is None:
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if f == f and abs(f) != float("inf") else None  # reject NaN/inf


def select_nearest(
    states: list[list[Any]] | None,
    home_lat: float,
    home_lon: float,
    radius_km: float,
    response_time: float,
    max_position_age: float,
) -> tuple[dict[str, Any] | None, dict[str, int]]:
    """Return (nearest aircraft dict or None, counters explaining what was filtered)."""
    counts = {"total": 0, "grounded": 0, "bad_position": 0, "stale": 0, "outside_radius": 0, "candidates": 0}
    best: dict[str, Any] | None = None
    for sv in states or []:
        counts["total"] += 1
        if not isinstance(sv, (list, tuple)) or len(sv) < 17:
            counts["bad_position"] += 1
            continue
        if sv[ON_GROUND] is True:
            counts["grounded"] += 1
            continue
        lat, lon = _num(sv[LAT]), _num(sv[LON])
        if lat is None or lon is None or not (-90 <= lat <= 90) or not (-180 <= lon <= 180) or (lat == 0 and lon == 0):
            counts["bad_position"] += 1
            continue
        tpos = _num(sv[TIME_POSITION])
        if tpos is None or response_time - tpos > max_position_age or tpos - response_time > 30:
            counts["stale"] += 1
            continue
        dist = haversine_km(home_lat, home_lon, lat, lon)
        if dist > radius_km:
            counts["outside_radius"] += 1
            continue
        counts["candidates"] += 1
        if best is None or dist < best["distance_km"]:
            baro, geo = _num(sv[BARO_ALT]), _num(sv[GEO_ALT])
            callsign = (sv[CALLSIGN] or "").strip() if isinstance(sv[CALLSIGN], str) else ""
            best = {
                "icao24": str(sv[ICAO24] or "").strip().lower(),
                "callsign": callsign or None,
                "lat": lat,
                "lon": lon,
                "distance_km": dist,
                "bearing_from_home_deg": initial_bearing_deg(home_lat, home_lon, lat, lon),
                "altitude_m": baro if baro is not None else geo,
                "altitude_kind": "barometric" if baro is not None else ("geometric" if geo is not None else None),
                "velocity_ms": _num(sv[VELOCITY]),
                "track_deg": _num(sv[TRUE_TRACK]),
                "vertical_rate_ms": _num(sv[VERTICAL_RATE]),
                "time_position": tpos,
                "last_contact": _num(sv[LAST_CONTACT]),
            }
    return best, counts


class AircraftSource(Source):
    name = "aircraft"

    def __init__(self, cfg: Config, cache_dir=None):
        self.cfg = cfg
        super().__init__(cache_dir)
        self._token: str | None = None
        self._token_expires: float = 0.0
        self.state.extra["authenticated"] = cfg.secrets.opensky_authenticated
        self.state.extra["rate_limit_remaining"] = None

    @property
    def interval(self) -> float:
        return float(self.cfg.aircraft_interval)

    @property
    def min_retry_seconds(self) -> float:  # type: ignore[override]
        # Quota protection: never retry faster than the normal polling interval allows.
        return 60.0 if self.cfg.secrets.opensky_authenticated else 300.0

    async def _get_token(self, client: httpx.AsyncClient) -> str | None:
        s = self.cfg.secrets
        if not s.opensky_authenticated:
            return None
        if self._token and time.time() < self._token_expires - 60:
            return self._token
        r = await client.post(
            TOKEN_URL,
            data={
                "grant_type": "client_credentials",
                "client_id": s.opensky_client_id,
                "client_secret": s.opensky_client_secret,
            },
            headers={"User-Agent": USER_AGENT},
        )
        if r.status_code == 429:
            raise RateLimited(parse_retry_after(r.headers), "token endpoint rate limited")
        r.raise_for_status()
        j = r.json()
        self._token = j["access_token"]
        self._token_expires = time.time() + float(j.get("expires_in", 1800))
        return self._token

    async def _fetch(self, client: httpx.AsyncClient) -> dict[str, Any]:
        loc = self.cfg.location
        lamin, lomin, lamax, lomax = bounding_box(loc.latitude, loc.longitude, self.cfg.aircraft.radius_km)
        params = {"lamin": f"{lamin:.4f}", "lomin": f"{lomin:.4f}", "lamax": f"{lamax:.4f}", "lomax": f"{lomax:.4f}"}
        headers = {"User-Agent": USER_AGENT}
        token = await self._get_token(client)
        if token:
            headers["Authorization"] = f"Bearer {token}"
        r = await client.get(STATES_URL, params=params, headers=headers)
        if r.status_code == 401 and token:
            self._token = None  # expired/revoked: fetch a new one next attempt
        remaining = r.headers.get("X-Rate-Limit-Remaining")
        if remaining is not None:
            self.state.extra["rate_limit_remaining"] = remaining
        if r.status_code == 429:
            raise RateLimited(parse_retry_after(r.headers))
        r.raise_for_status()
        j = r.json()
        response_time = _num(j.get("time")) or time.time()
        nearest, counts = select_nearest(
            j.get("states"),
            loc.latitude,
            loc.longitude,
            self.cfg.aircraft.radius_km,
            response_time,
            self.cfg.aircraft.max_position_age_seconds,
        )
        return {
            "response_time": response_time,
            "nearest": nearest,
            "counts": counts,
            "radius_km": self.cfg.aircraft.radius_km,
            "authenticated": bool(token),
        }
