import asyncio
import json
from datetime import datetime
from zoneinfo import ZoneInfo

import httpx
from PIL import Image

from dashboard.mock import build_mock_model
from dashboard.render import render_png
from dashboard.sources.aircraft_info import AircraftInfo, format_model, full_size_photo_url, route_check


AMS_AP = {"iata_code": "AMS", "icao_code": "EHAM", "name": "Amsterdam Airport Schiphol",
          "municipality": "Amsterdam", "latitude": 52.3086, "longitude": 4.76389}
LGW_AP = {"iata_code": "LGW", "icao_code": "EGKK", "name": "London Gatwick Airport",
          "municipality": "London", "latitude": 51.1481, "longitude": -0.19028}
ROUTE = {"origin": {"lat": 52.3086, "lon": 4.76389}, "destination": {"lat": 51.1481, "lon": -0.19028}}


def test_route_check():
    # just departed Schiphol, climbing out east before turning west (real case, AMS->LBA): allowed
    assert route_check(ROUTE, 52.2548, 4.8458, 93.0, 17.2, 853)[0]
    # same spot but descending: it is arriving at the listed *origin*, so the route is wrong
    assert not route_check(ROUTE, 52.2548, 4.8458, 93.0, -5.0, 853)[0]
    # near the destination but climbing away from it
    assert not route_check(ROUTE, 51.2, 0.0, 90.0, 10.0, 900)[0]
    assert route_check(ROUTE, 51.2, 0.0, 250.0, -4.0, 900)[0]
    # over the North Sea, flying towards Gatwick
    assert route_check(ROUTE, 51.9, 2.5, 245.0)[0]
    # same spot but flying back east: listed route does not match
    assert not route_check(ROUTE, 51.9, 2.5, 70.0)[0]
    # far off the AMS-LGW line (over Germany)
    assert not route_check(ROUTE, 52.4, 9.7, 250.0)[0]
    # far from origin, heading away from LGW at a mid-route spot
    assert not route_check(ROUTE, 51.7, 1.5, 90.0)[0]
    assert not route_check(None, 52.4, 4.9, 0.0)[0]


def test_format_model():
    assert format_model("Airbus", "A319 111") == "Airbus A319-111"
    assert format_model("Boeing", "737 8K2") == "Boeing 737-8K2"
    assert format_model("Boeing", "Boeing 787-9") == "Boeing 787-9"
    assert format_model(None, None) is None


def test_full_size_photo_url():
    t = "https://airport-data.com/images/aircraft/thumbnails/001/804/001804103.jpg"
    assert full_size_photo_url(t) == "https://image.airport-data.com/aircraft/001804103.jpg"
    assert full_size_photo_url("https://x/y.png") is None


AIRPORTS_CSV = """id,ident,type,name,latitude_deg,longitude_deg,elevation_ft,continent,iso_country,iso_region,municipality,scheduled_service,icao_code,iata_code,gps_code,local_code,home_link,wikipedia_link,keywords
1,EHAM,large_airport,Amsterdam Airport Schiphol,52.308601,4.76389,-11,EU,NL,NL-NH,Amsterdam,yes,EHAM,AMS,EHAM,,,,
2,EGPH,large_airport,Edinburgh Airport,55.950145,-3.372288,135,EU,GB,GB-SCT,Edinburgh,yes,EGPH,EDI,EGPH,,,,
3,EDDL,large_airport,Dusseldorf Airport,51.289501,6.76678,147,EU,DE,DE-NW,Düsseldorf,yes,EDDL,DUS,EDDL,,,,
4,LEPA,large_airport,Palma de Mallorca Airport,39.551701,2.73881,27,EU,ES,ES-PM,Palma De Mallorca,yes,LEPA,PMI,LEPA,,,,
5,EDDB,large_airport,Berlin Brandenburg Airport,52.351389,13.493889,157,EU,DE,DE-BR,Berlin,yes,EDDB,BER,EDDB,,,,
6,EGKK,large_airport,London Gatwick Airport,51.148102,-0.190278,202,EU,GB,GB-ENG,London,yes,EGKK,LGW,EGKK,,,,
"""
# Real case (4 Dec 2026): EWG5N took off from Edinburgh, flying to Dusseldorf; adsbdb listed PMI-BER.
EWG5N_TRACK = {"icao24": "4d2415", "callsign": "EWG5N   ", "startTime": 1796412928,
               "path": [[1796412928, 55.9519, -3.367, -304, 239, False], [1796412990, 55.9295, -3.4327, 304, 239, False]]}


def _jpeg() -> bytes:
    import io
    b = io.BytesIO()
    Image.new("RGB", (1200, 800), (200, 80, 20)).save(b, "JPEG")
    return b.getvalue()


def _handler(req: httpx.Request, track=EWG5N_TRACK, hexdb_route="EGPH-EDDL") -> httpx.Response:
    u = str(req.url)
    if "ourairports" in u:
        return httpx.Response(200, text=AIRPORTS_CSV * 1)
    if "adsbdb.com/v0/aircraft" in u:
        return httpx.Response(200, json={"response": {"aircraft": {
            "type": "A320 214", "manufacturer": "Airbus", "icao_type": "A320",
            "registration": "9H-EWC", "registered_owner": "Eurowings Europe"}}})
    if "adsbdb.com/v0/callsign" in u:
        return httpx.Response(200, json={"response": {"flightroute": {
            "airline": {"name": "Eurowings"}, "origin": {"icao_code": "LEPA"}, "destination": {"icao_code": "EDDB"}}}})
    if "hexdb.io/api/v1/route" in u:
        return httpx.Response(200, json={"flight": "EWG5N", "route": hexdb_route}) if hexdb_route \
            else httpx.Response(404, json={})
    if "tracks/all" in u:
        return httpx.Response(200, json=track) if track else httpx.Response(404)
    if "ac_thumb.json" in u:
        return httpx.Response(200, json={"status": 200, "data": [{
            "image": "https://airport-data.com/images/aircraft/thumbnails/001/804/001804103.jpg",
            "photographer": "Someone", "link": "https://airport-data.com/aircraft/photo/001804103"}]})
    if "image.airport-data.com" in u:
        return httpx.Response(200, content=_jpeg(), headers={"content-type": "image/jpeg"})
    return httpx.Response(404, json={})


def _lookup(tmp_path, monkeypatch, **kw):
    import dashboard.sources.aircraft_info as m
    monkeypatch.setattr(m.Airports, "refresh", _fake_refresh)
    info = AircraftInfo(tmp_path)
    calls = []

    def h(req):
        calls.append(str(req.url))
        return _handler(req, **kw)

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(h)) as c:
            await info.ensure(c, "4D2415", "ewg5n")
            await info.ensure(c, "4d2415", "EWG5N")   # all cached: no new requests
    asyncio.run(run())
    return info, calls


async def _fake_refresh(self, client):
    self._index(self.parse_csv(AIRPORTS_CSV))


def test_route_uses_observed_departure_not_wrong_database(tmp_path, monkeypatch):
    info, calls = _lookup(tmp_path, monkeypatch)
    assert len(calls) == 6        # aircraft, photo json, photo, hexdb route, adsbdb callsign, track
    d = info.get("4d2415", "EWG5N")
    assert d["model"] == "Airbus A320-214" and d["airline"] == "Eurowings"
    assert d["route"]["origin"]["iata"] == "EDI"                     # from the track, not "PMI"
    assert d["route"]["destination"]["iata"] == "DUS"                # hexdb agrees with EDI
    assert d["route"]["destination_source"] == "hexdb.io"


def test_destination_unknown_when_no_database_matches(tmp_path, monkeypatch):
    info, _ = _lookup(tmp_path, monkeypatch, hexdb_route=None)       # only adsbdb's PMI-BER
    d = info.get("4d2415", "EWG5N")
    assert d["route"]["origin"]["iata"] == "EDI" and d["route"]["destination"] is None


def test_no_route_when_takeoff_not_observed(tmp_path, monkeypatch):
    airborne = dict(EWG5N_TRACK, path=[[1796412928, 54.0, 1.0, 9000, 120, False]])
    info, _ = _lookup(tmp_path, monkeypatch, track=airborne)
    d = info.get("4d2415", "EWG5N")
    assert d["route"] is None and d["route_note"] == "departure not observed"


def test_multi_leg_route_matched_by_leg():
    from dashboard.sources.aircraft_info import destination_for
    cands = [{"source": "hexdb.io", "legs": ["LEPA", "EHAM", "EGPH"]}]
    assert destination_for("EHAM", cands) == ("EGPH", "hexdb.io")
    assert destination_for("EGPH", cands) == (None, None)


def test_model_drops_destination_the_track_contradicts(tmp_path, monkeypatch):
    from dashboard.config import load_config
    from dashboard.model import build_live_model
    from dashboard.sources.aircraft import AircraftSource
    from dashboard.sources.news import NewsSource
    from dashboard.sources.weather import WeatherSource
    info, _ = _lookup(tmp_path, monkeypatch)
    from pathlib import Path
    cfg = load_config(Path(__file__).parent / "test-config.toml", Path("/nonexistent.env"))
    src = AircraftSource(cfg)
    now = datetime(2026, 12, 4, 21, 40, tzinfo=ZoneInfo("Europe/Amsterdam"))
    near = {"icao24": "4d2415", "callsign": "EWG5N", "lat": 52.4086, "lon": 5.0553, "distance_km": 9.8,
            "bearing_from_home_deg": 60.0, "altitude_m": 9662, "altitude_kind": "barometric",
            "velocity_ms": 205, "track_deg": 131.0, "vertical_rate_ms": -9.1, "time_position": now.timestamp()}
    src.state.data = {"nearest": near, "radius_km": 25, "response_time": now.timestamp()}
    src.state.fetched_at = now.timestamp()
    srcs = {"weather": WeatherSource(cfg), "news": NewsSource(cfg), "aircraft": src}
    m = build_live_model(cfg, srcs, now, info=info)
    assert m.aircraft.info["route"]["destination"]["iata"] == "DUS"   # heading SE towards DUS: kept
    near["track_deg"] = 300.0                                          # heading NW, away from DUS
    m = build_live_model(cfg, srcs, now, info=info)
    assert m.aircraft.info["route"]["destination"] is None


def test_lookup_failure_is_not_fatal(tmp_path):
    info = AircraftInfo(tmp_path)

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(503))) as c:
            await info.ensure(c, "400db2", "EZY39FK")
    asyncio.run(run())
    assert info.last_error and info.get("400db2", "EZY39FK") is None


def test_render_with_details_keeps_margins_and_16_levels(tmp_path, monkeypatch):
    info, _ = _lookup(tmp_path, monkeypatch)
    m = build_mock_model(datetime(2026, 12, 4, 21, 0, tzinfo=ZoneInfo("Europe/Amsterdam")),
                         52.0, 5.0, "Test", "default")
    m.aircraft.info = info.get("4d2415", "EWG5N")
    png, _ = render_png(m)
    import io
    im = Image.open(io.BytesIO(png))
    assert {v for v, n in enumerate(im.histogram()) if n} <= {17 * i for i in range(16)}
    assert im.crop((0, 70, 40, im.height)).getextrema() == (255, 255)
    assert im.crop((im.width - 40, 70, im.width, im.height)).getextrema() == (255, 255)


def test_map_view_fits_home_and_plane():
    from dashboard.basemap import MARGIN, plan_view
    home = (52.0, 5.0)
    for plane in [(51.9, 5.0), (52.01, 5.0), (52.2, 5.3), (51.8, 4.65)]:
        v = plan_view(home, plane, 432, 288)
        assert 0.5 <= v.k <= 1
        for p in (home, plane):
            x, y = v.project(*p)
            assert MARGIN - 2 <= x <= 432 - MARGIN + 2 and MARGIN - 2 <= y <= 288 - MARGIN + 2
    # closer aircraft -> closer zoom
    assert plan_view(home, (52.01, 5.0), 432, 288).z > plan_view(home, (51.8, 4.65), 432, 288).z


def test_map_compose_from_cached_tiles(tmp_path):
    from dashboard.basemap import TileCache, plan_view
    tc = TileCache(tmp_path)
    v = plan_view((52.0, 5.0), (51.9, 5.0), 432, 288)
    assert tc.compose(v) is None                          # nothing cached -> radar fallback
    for z, x, y in v.tiles():
        p = tc.path(z, x, y); p.parent.mkdir(parents=True, exist_ok=True)
        Image.new("L", (256, 256), 200).save(p)
    im = tc.compose(v)
    assert im.size == (432, 288) and im.mode == "L"
