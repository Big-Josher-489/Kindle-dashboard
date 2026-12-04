"""Aircraft details, route and (optional) photo for the nearest aircraft.

Everything here runs in the background scheduler and is cached on disk; the render path only
reads the cache (`get`). Sources:

* Type / registration / operator: adsbdb.com /v0/aircraft/{icao24} (fallback hexdb.io).
* Airline: adsbdb.com /v0/callsign/{callsign}.
* **Route.** Callsign route databases list the route a flight number is *usually* flown, which
  can be wrong for today's flight (seen live: EWG5N listed PMI->BER while flying EDI->DUS). So:
    1. The **departure airport is observed**: OpenSky /tracks/all?icao24=..&time=0 gives the
       current flight's track; if it starts on/near the ground, the nearest airport (OurAirports
       list) within DEP_MAX_KM of that first point is the departure.
    2. The **destination** comes from a route database (hexdb.io, adsbdb.com) **only if that
       database's origin equals the observed departure**. Multi-leg entries are matched leg by
       leg. Otherwise the destination is shown as unknown.
    3. `route_check()` additionally drops a destination the live track isn't heading for.
  No observed departure -> no route is shown at all.
* Photo (off by default): airport-data.com.
"""

from __future__ import annotations

import asyncio
import csv
import io
import json
import logging
import math
import re
import time
from pathlib import Path
from typing import Any, Awaitable, Callable

import httpx
from PIL import Image

from ..geo import haversine_km, initial_bearing_deg
from .base import USER_AGENT

log = logging.getLogger(__name__)

ADSBDB_AIRCRAFT = "https://api.adsbdb.com/v0/aircraft/{hex}"
ADSBDB_CALLSIGN = "https://api.adsbdb.com/v0/callsign/{cs}"
HEXDB_AIRCRAFT = "https://hexdb.io/api/v1/aircraft/{hex}"
HEXDB_ROUTE = "https://hexdb.io/api/v1/route/icao/{cs}"
OPENSKY_TRACK = "https://opensky-network.org/api/tracks/all"
AIRPORT_DATA_THUMB = "https://www.airport-data.com/api/ac_thumb.json"
AIRPORTS_CSV = "https://davidmegginson.github.io/ourairports-data/airports.csv"

HIT_TTL = 30 * 86400
MISS_TTL = 86400
CALLSIGN_TTL = 6 * 3600
CALLSIGN_SCHEMA = 3
TRACK_TTL = 6 * 3600          # a new flight of the same airframe gets a new track
AIRPORTS_TTL = 90 * 86400
DEP_MAX_ALT_M = 1500          # first track point must be this low to count as a take-off
DEP_MAX_KM = 10               # ... and this close to an airport
PHOTO_MAX_W = 900
_HEX = re.compile(r"^[0-9a-f]{6}$")
_CALLSIGN = re.compile(r"^[A-Z0-9]{2,8}$")

TokenFn = Callable[[httpx.AsyncClient], Awaitable[str | None]]


def format_model(manufacturer: str | None, type_: str | None) -> str | None:
    """'Airbus' + 'A319 111' -> 'Airbus A319-111'; 'Boeing' + '737 8K2' -> 'Boeing 737-8K2'."""
    if not type_:
        return manufacturer or None
    t = type_.strip()
    t = re.sub(r"^([A-Z]*\d{2,4}[A-Z]?)\s+(\S+)$", r"\1-\2", t)
    m = (manufacturer or "").strip()
    if m and not t.lower().startswith(m.lower().split()[0]):
        return f"{m} {t}"
    return t


def full_size_photo_url(thumb_url: str) -> str | None:
    m = re.search(r"/(\d{9})\.jpg", thumb_url or "")
    return f"https://image.airport-data.com/aircraft/{m.group(1)}.jpg" if m else None


# ---------------------------------------------------------------------------- airports
class Airports:
    """OurAirports (public domain): airports with an ICAO code that are large/medium or have
    scheduled service. Kept as compact JSON in the cache dir."""

    def __init__(self, cache_dir: Path | None):
        self.path = cache_dir / "airports.json" if cache_dir else None
        self.by_icao: dict[str, dict[str, Any]] = {}
        self._cells: dict[tuple[int, int], list[dict[str, Any]]] = {}
        if self.path and self.path.is_file():
            try:
                self._index(json.loads(self.path.read_text(encoding="utf-8")))
            except Exception:  # noqa: BLE001
                pass

    def _index(self, rows: list[dict[str, Any]]) -> None:
        self.by_icao = {r["icao"]: r for r in rows}
        self._cells = {}
        for r in rows:
            self._cells.setdefault((math.floor(r["lat"]), math.floor(r["lon"])), []).append(r)

    @staticmethod
    def parse_csv(text: str) -> list[dict[str, Any]]:
        rows = []
        for r in csv.DictReader(io.StringIO(text)):
            icao = (r.get("icao_code") or r.get("gps_code") or "").strip().upper()
            if not re.fullmatch(r"[A-Z]{4}", icao):
                continue
            if r.get("type") not in ("large_airport", "medium_airport") and r.get("scheduled_service") != "yes":
                continue
            try:
                lat, lon = float(r["latitude_deg"]), float(r["longitude_deg"])
            except (TypeError, ValueError):
                continue
            rows.append({"icao": icao, "iata": (r.get("iata_code") or "").strip() or None,
                         "name": r.get("name"), "city": (r.get("municipality") or "").strip() or None,
                         "lat": lat, "lon": lon})
        return rows

    def stale(self, now: float) -> bool:
        return not self.by_icao or not self.path or not self.path.is_file() \
            or now - self.path.stat().st_mtime > AIRPORTS_TTL

    async def refresh(self, client: httpx.AsyncClient) -> None:
        r = await client.get(AIRPORTS_CSV, headers={"User-Agent": USER_AGENT}, timeout=60.0,
                             follow_redirects=True)
        r.raise_for_status()
        rows = self.parse_csv(r.text)
        if len(rows) < 1000:
            raise RuntimeError(f"airport list looks wrong ({len(rows)} rows)")
        self._index(rows)
        if self.path:
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(rows), encoding="utf-8")
            tmp.replace(self.path)
        log.info("airports: %d loaded", len(rows))

    def get(self, icao: str | None) -> dict[str, Any] | None:
        return self.by_icao.get((icao or "").upper())

    def nearest(self, lat: float, lon: float, max_km: float) -> dict[str, Any] | None:
        best, best_d = None, max_km
        for dl in (-1, 0, 1):
            for dn in (-1, 0, 1):
                for a in self._cells.get((math.floor(lat) + dl, math.floor(lon) + dn), []):
                    d = haversine_km(lat, lon, a["lat"], a["lon"])
                    if d <= best_d:
                        best, best_d = a, d
        return best


# ---------------------------------------------------------------------------- route logic
def departure_from_track(track: dict[str, Any] | None, airports: Airports) -> dict[str, Any] | None:
    """Observed departure airport: first point of the flight's track, if it is (near) the ground."""
    path = (track or {}).get("path") or []
    if not path:
        return None
    p = path[0]
    try:
        lat, lon = float(p[1]), float(p[2])
    except (TypeError, ValueError, IndexError):
        return None
    alt = p[3] if len(p) > 3 else None
    on_ground = bool(p[5]) if len(p) > 5 else False
    if not on_ground and (alt is None or alt > DEP_MAX_ALT_M):
        return None                       # track starts in the air: departure not observed
    return airports.nearest(lat, lon, DEP_MAX_KM)


def destination_for(departure_icao: str, candidates: list[dict[str, Any]]) -> tuple[str | None, str | None]:
    """First database route whose leg starts at the observed departure -> (dest ICAO, source)."""
    for c in candidates:
        legs = c.get("legs") or []
        for a, b in zip(legs, legs[1:]):
            if a == departure_icao and b != a:
                return b, c.get("source")
    return None, None


def _angle(a: float, b: float) -> float:
    return abs((a - b + 180) % 360 - 180)


NEAR_AIRPORT_KM = 60
DETOUR_FACTOR = 1.25
DETOUR_SLACK_KM = 60
MAX_HEADING_OFF = 75
LOW_ALT_M = 3000
VRATE_MS = 2.5


def route_check(route: dict[str, Any] | None, lat: float | None, lon: float | None,
                track: float | None, vrate: float | None = None, alt: float | None = None) -> tuple[bool, str]:
    """Is origin->destination consistent with the live position and track? (Used to drop a
    destination the aircraft is clearly not flying to.)"""
    if not route or not route.get("destination"):
        return False, "no destination"
    if lat is None or lon is None:
        return False, "no position"
    o, d = route["origin"], route["destination"]
    d_od = haversine_km(o["lat"], o["lon"], d["lat"], d["lon"])
    d_op = haversine_km(o["lat"], o["lon"], lat, lon)
    d_pd = haversine_km(lat, lon, d["lat"], d["lon"])
    if d_op + d_pd > d_od * DETOUR_FACTOR + DETOUR_SLACK_KM:
        return False, "position is off the route"
    if track is not None and d_pd > NEAR_AIRPORT_KM and d_op > NEAR_AIRPORT_KM:
        if _angle(track, initial_bearing_deg(lat, lon, d["lat"], d["lon"])) > MAX_HEADING_OFF:
            return False, "not heading towards the destination"
    low = alt is not None and alt < LOW_ALT_M and vrate is not None
    if low and d_op <= NEAR_AIRPORT_KM < d_pd and vrate < -VRATE_MS:
        return False, "descending near the origin"
    if low and d_pd <= NEAR_AIRPORT_KM < d_op and vrate > VRATE_MS:
        return False, "climbing near the destination"
    return True, "consistent with live position and heading"


# ---------------------------------------------------------------------------- lookups
class AircraftInfo:
    def __init__(self, cache_dir: Path | None, enabled: bool = True, photos: bool = True):
        self.enabled = enabled
        self.photos = photos
        self.dir = cache_dir / "aircraft-info" if cache_dir else None
        if self.dir:
            self.dir.mkdir(parents=True, exist_ok=True)
        self.airports = Airports(cache_dir)
        self._mem: dict[str, dict[str, Any]] = {}
        self._lock = asyncio.Lock()
        self.last_error: str | None = None

    # -- cache
    def _path(self, key: str, ext: str = "json") -> Path | None:
        return (self.dir / f"{key}.{ext}") if self.dir else None

    def _load(self, key: str) -> dict[str, Any] | None:
        if key in self._mem:
            return self._mem[key]
        p = self._path(key)
        if p and p.is_file():
            try:
                d = json.loads(p.read_text(encoding="utf-8"))
                self._mem[key] = d
                return d
            except Exception:  # noqa: BLE001
                return None
        return None

    def _save(self, key: str, data: dict[str, Any]) -> None:
        self._mem[key] = data
        p = self._path(key)
        if p:
            tmp = p.with_suffix(".tmp")
            tmp.write_text(json.dumps(data), encoding="utf-8")
            tmp.replace(p)

    @staticmethod
    def _fresh(d: dict[str, Any] | None, now: float) -> bool:
        if not d:
            return False
        if "callsign_checked" in d:
            return d.get("v") == CALLSIGN_SCHEMA and now - d.get("checked", 0) < CALLSIGN_TTL
        ttl = HIT_TTL if d.get("found") else MISS_TTL
        return now - d.get("checked", 0) < ttl

    def _track_fresh(self, icao24: str, callsign: str, now: float) -> bool:
        t = self._load(f"tr-{icao24}")
        return bool(t) and t.get("callsign") == callsign and now - t.get("checked", 0) < TRACK_TTL

    # -- public
    def get(self, icao24: str | None, callsign: str | None) -> dict[str, Any] | None:
        """Cached details for rendering (no network). None if never looked up."""
        if not self.enabled or not icao24:
            return None
        icao24 = icao24.lower()
        ac = self._load(f"ac-{icao24}")
        if ac is None:
            return None
        out = dict(ac)
        cs_name = (callsign or "").strip().upper()
        cs = self._load(f"cs-{cs_name}") if cs_name else None
        if cs and cs.get("airline"):
            out["airline"] = cs["airline"]
            out["airline_source"] = "adsbdb.com"
        out["route"] = None
        tr = self._load(f"tr-{icao24}")
        if tr and tr.get("callsign") == cs_name:
            dep = self.airports.get(tr.get("departure"))
            if dep:
                dest_icao, src = destination_for(dep["icao"], (cs or {}).get("candidates") or [])
                out["route"] = {"origin": dep, "destination": self.airports.get(dest_icao),
                                "origin_source": "OpenSky track", "destination_source": src}
            else:
                out["route_note"] = tr.get("note") or "departure not observed"
        elif cs_name:
            out["route_note"] = "looking up"
        photo = self._path(f"ph-{icao24}", "jpg")
        out["photo_path"] = str(photo) if (photo and photo.is_file() and ac.get("photo")) else None
        return out

    async def ensure(self, client: httpx.AsyncClient, icao24: str | None, callsign: str | None,
                     token: TokenFn | None = None) -> None:
        """Look up anything not cached yet. Errors are logged, never raised."""
        if not self.enabled or not icao24 or not _HEX.match(icao24.lower()):
            return
        icao24 = icao24.lower()
        cs = (callsign or "").strip().upper()
        now = time.time()
        async with self._lock:
            try:
                if self.airports.stale(now):
                    try:
                        await self.airports.refresh(client)
                    except Exception as exc:  # noqa: BLE001 - keep the old list if any
                        if not self.airports.by_icao:
                            raise
                        log.warning("airports refresh failed, keeping old list: %s", exc)
                if not self._fresh(self._load(f"ac-{icao24}"), now):
                    await self._lookup_aircraft(client, icao24, now)
                if cs and _CALLSIGN.match(cs):
                    if not self._fresh(self._load(f"cs-{cs}"), now):
                        await self._lookup_callsign(client, cs, now)
                    if not self._track_fresh(icao24, cs, now):
                        await self._lookup_track(client, icao24, cs, now, token)
                self.last_error = None
            except Exception as exc:  # noqa: BLE001
                self.last_error = f"{type(exc).__name__}: {exc}"[:200]
                log.warning("aircraft info lookup for %s failed: %s", icao24, self.last_error)

    async def _get_json(self, client: httpx.AsyncClient, url: str, headers: dict | None = None,
                        **kw) -> tuple[int, Any]:
        h = {"User-Agent": USER_AGENT, "Accept": "application/json", **(headers or {})}
        r = await client.get(url, headers=h, follow_redirects=True, timeout=20.0, **kw)
        if r.status_code == 429:
            raise RuntimeError(f"rate limited by {httpx.URL(url).host}")
        if r.status_code >= 500:
            raise RuntimeError(f"HTTP {r.status_code} from {httpx.URL(url).host}")
        try:
            return r.status_code, r.json()
        except ValueError:
            return r.status_code, None

    async def _lookup_aircraft(self, client: httpx.AsyncClient, icao24: str, now: float) -> None:
        rec: dict[str, Any] = {"icao24": icao24, "checked": now, "found": False}
        status, j = await self._get_json(client, ADSBDB_AIRCRAFT.format(hex=icao24.upper()))
        ac = (j or {}).get("response", {}) if isinstance(j, dict) else {}
        ac = ac.get("aircraft") if isinstance(ac, dict) else None
        photo_fallback = None
        if status == 200 and isinstance(ac, dict):
            rec.update(found=True, model=format_model(ac.get("manufacturer"), ac.get("type")),
                       icao_type=ac.get("icao_type"), registration=ac.get("registration"),
                       operator=ac.get("registered_owner"), details_source="adsbdb.com")
            photo_fallback = ac.get("url_photo")
        else:
            status, h = await self._get_json(client, HEXDB_AIRCRAFT.format(hex=icao24.upper()))
            if status == 200 and isinstance(h, dict) and h.get("Registration"):
                rec.update(found=True, model=format_model(h.get("Manufacturer"), h.get("Type")),
                           icao_type=h.get("ICAOTypeCode"), registration=h.get("Registration"),
                           operator=h.get("RegisteredOwners"), details_source="hexdb.io")
        if self.photos:
            await self._lookup_photo(client, icao24, rec, photo_fallback)
        self._save(f"ac-{icao24}", rec)
        log.info("aircraft info %s: %s / %s", icao24, rec.get("model"), rec.get("registration"))

    async def _lookup_callsign(self, client: httpx.AsyncClient, cs: str, now: float) -> None:
        """Airline + candidate routes from two databases (used only to find a destination for
        an *observed* departure)."""
        rec: dict[str, Any] = {"callsign": cs, "checked": now, "callsign_checked": True, "found": False,
                               "v": CALLSIGN_SCHEMA, "candidates": []}
        status, j = await self._get_json(client, HEXDB_ROUTE.format(cs=cs))
        if status == 200 and isinstance(j, dict) and isinstance(j.get("route"), str):
            legs = [x for x in j["route"].strip().upper().split("-") if re.fullmatch(r"[A-Z0-9]{4}", x)]
            if len(legs) >= 2:
                rec["candidates"].append({"source": "hexdb.io", "legs": legs})
        status, j = await self._get_json(client, ADSBDB_CALLSIGN.format(cs=cs))
        fr = (j or {}).get("response", {}) if isinstance(j, dict) else {}
        fr = fr.get("flightroute") if isinstance(fr, dict) else None
        if status == 200 and isinstance(fr, dict):
            if isinstance(fr.get("airline"), dict) and fr["airline"].get("name"):
                rec.update(found=True, airline=fr["airline"]["name"])
            o, d = (fr.get("origin") or {}).get("icao_code"), (fr.get("destination") or {}).get("icao_code")
            if o and d:
                rec["candidates"].append({"source": "adsbdb.com", "legs": [o.upper(), d.upper()]})
        self._save(f"cs-{cs}", rec)

    async def _lookup_track(self, client: httpx.AsyncClient, icao24: str, cs: str, now: float,
                            token: TokenFn | None) -> None:
        headers = {}
        if token is not None:
            tok = await token(client)
            if tok:
                headers["Authorization"] = f"Bearer {tok}"
        status, j = await self._get_json(client, OPENSKY_TRACK, headers=headers,
                                         params={"icao24": icao24, "time": 0})
        rec: dict[str, Any] = {"icao24": icao24, "callsign": cs, "checked": now, "departure": None}
        if status == 200 and isinstance(j, dict):
            track_cs = (j.get("callsign") or "").strip().upper()
            if track_cs and track_cs != cs:
                rec["note"] = "track is from another flight"
            else:
                dep = departure_from_track(j, self.airports)
                rec["start_time"] = j.get("startTime")
                if dep:
                    rec["departure"] = dep["icao"]
                else:
                    rec["note"] = "departure not observed"
        elif status == 404:
            rec["note"] = "no track available"
        else:
            raise RuntimeError(f"OpenSky track: HTTP {status}")
        self._save(f"tr-{icao24}", rec)
        log.info("track %s %s: departure %s (%s)", icao24, cs, rec["departure"], rec.get("note", "observed"))

    async def _lookup_photo(self, client, icao24: str, rec: dict[str, Any], fallback_url: str | None) -> None:
        url = credit = link = None
        status, j = await self._get_json(client, AIRPORT_DATA_THUMB, params={"m": icao24.upper(), "n": 1})
        if status == 200 and isinstance(j, dict) and j.get("data"):
            first = j["data"][0]
            url = full_size_photo_url(first.get("image", "")) or first.get("image")
            credit = first.get("photographer")
            link = first.get("link")
        if not url and fallback_url:
            url = fallback_url
        if not url:
            return
        r = await client.get(url, headers={"User-Agent": USER_AGENT}, follow_redirects=True, timeout=25.0)
        if r.status_code != 200 or not r.headers.get("content-type", "").startswith("image/"):
            return
        if len(r.content) > 8 * 1024 * 1024:
            return
        im = Image.open(io.BytesIO(r.content))
        im.load()
        im = im.convert("L")
        if im.width > PHOTO_MAX_W:
            im = im.resize((PHOTO_MAX_W, round(im.height * PHOTO_MAX_W / im.width)), Image.Resampling.LANCZOS)
        p = self._path(f"ph-{icao24}", "jpg")
        if p:
            tmp = p.with_suffix(".tmpjpg")
            im.save(tmp, "JPEG", quality=88)
            tmp.replace(p)
        rec.update(photo=True, photo_credit=credit, photo_site="airport-data.com", photo_link=link)
