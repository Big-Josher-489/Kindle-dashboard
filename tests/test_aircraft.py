import math

from dashboard.geo import bounding_box, compass16, haversine_km, initial_bearing_deg
from dashboard.sources.aircraft import select_nearest

HOME = (52.0, 5.0)
T = 1_800_000_000.0


def sv(icao="abc123", callsign="KLM123  ", lat=52.047, lon=5.0, on_ground=False, tpos=T - 5,
       baro=3000.0, vel=150.0, track=90.0, vr=0.0, geo=3100.0):
    return [icao, callsign, "Netherlands", tpos, tpos, lon, lat, baro, on_ground, vel, track, vr,
            None, geo, "1000", False, 0]


def pick(states, radius=25, max_age=60):
    return select_nearest(states, *HOME, radius, T, max_age)


def test_geo_basics():
    # 1 degree of latitude ~ 111.2 km
    assert abs(haversine_km(52, 5, 53, 5) - 111.2) < 0.3
    assert abs(initial_bearing_deg(52, 5, 53, 5) - 0) < 1e-6
    assert abs(initial_bearing_deg(52, 5, 52, 6) - 89.6) < 0.5      # east (great circle ~ 89.6)
    assert abs(initial_bearing_deg(52, 5, 51, 5) - 180) < 1e-6
    assert abs(initial_bearing_deg(52, 5, 52, 4) - 270.4) < 0.5
    assert compass16(0) == "N" and compass16(359) == "N" and compass16(247) == "WSW" and compass16(45) == "NE"


def test_bbox_contains_circle():
    lamin, lomin, lamax, lomax = bounding_box(*HOME, 25)
    for brg in range(0, 360, 15):
        # point 25 km away on each bearing
        d = 25 / 6371.0088
        la1, lo1, b = map(math.radians, (HOME[0], HOME[1], brg))
        la2 = math.asin(math.sin(la1) * math.cos(d) + math.cos(la1) * math.sin(d) * math.cos(b))
        lo2 = lo1 + math.atan2(math.sin(b) * math.sin(d) * math.cos(la1), math.cos(d) - math.sin(la1) * math.sin(la2))
        assert lamin <= math.degrees(la2) <= lamax and lomin <= math.degrees(lo2) <= lomax
    # well under 25 square degrees -> 1 OpenSky credit
    assert (lamax - lamin) * (lomax - lomin) < 25


def test_picks_nearest_and_filters():
    states = [
        sv("far001", lat=52.197),                        # ~22 km N
        sv("near01", "  ", lat=52.017, lon=5.012),       # ~2 km: nearest, blank callsign
        sv("ground", lat=52.0, lon=5.0, on_ground=True),
        sv("nullpos", lat=None, lon=None),
        sv("zero00", lat=0.0, lon=0.0),
        sv("badlat", lat=95.0),
        sv("stale0", lat=52.001, lon=5.001, tpos=T - 600),
        sv("nopos0", lat=52.001, lon=5.001, tpos=None),
        sv("outsid", lat=53.15),
        ["short"],
    ]
    best, counts = pick(states)
    assert best["icao24"] == "near01"
    assert best["callsign"] is None                     # blank callsign -> ICAO fallback in renderer
    assert 1.5 < best["distance_km"] < 2.5
    assert counts == {"total": 10, "grounded": 1, "bad_position": 4, "stale": 2, "outside_radius": 1, "candidates": 2}


def test_bearing_vs_heading_are_independent():
    # Aircraft due north of home, flying due south (towards home)
    best, _ = pick([sv(lat=52.1, lon=HOME[1], track=180.0)])
    assert abs(best["bearing_from_home_deg"] - 0) < 0.5
    assert best["track_deg"] == 180.0


def test_missing_fields_and_geo_fallback():
    best, _ = pick([sv(baro=None, geo=None, vel=None, track=None, vr=None, callsign=None)])
    assert best["altitude_m"] is None and best["altitude_kind"] is None
    assert best["velocity_ms"] is None and best["track_deg"] is None
    best, _ = pick([sv(baro=None, geo=1234.0)])
    assert best["altitude_m"] == 1234.0 and best["altitude_kind"] == "geometric"
    best, _ = pick([sv(vel=float("nan"))])
    assert best["velocity_ms"] is None


def test_none_nearby_and_null_states():
    assert pick([sv(lat=53.0)])[0] is None
    best, counts = pick(None)
    assert best is None and counts["total"] == 0


def test_future_positions_rejected():
    assert pick([sv(tpos=T + 120)])[0] is None
