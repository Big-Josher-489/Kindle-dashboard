import asyncio
import json
import time
from pathlib import Path

import httpx
import pytest

from dashboard.config import load_config
from dashboard.sources.aircraft import AircraftSource
from dashboard.sources.base import RateLimited, Source, parse_retry_after
from dashboard.sources.news import NewsSource, parse_rss
from dashboard.sources.weather import WeatherSource, parse_open_meteo, rain_outlook

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def cfg(tmp_path):
    env = tmp_path / "empty.env"
    env.write_text("")
    return load_config(ROOT / "tests" / "test-config.toml", env)


@pytest.fixture
def cfg_auth(tmp_path):
    env = tmp_path / "auth.env"
    env.write_text("OPENSKY_CLIENT_ID=abc\nOPENSKY_CLIENT_SECRET='s3cret'\n")
    return load_config(ROOT / "tests" / "test-config.toml", env)


def run(coro):
    return asyncio.run(coro)


def client_with(handler):
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


# ------------------------------------------------------------------ retry / backoff
def test_parse_retry_after_variants():
    assert parse_retry_after(httpx.Headers({"X-Rate-Limit-Retry-After-Seconds": "120"})) == 120
    assert parse_retry_after(httpx.Headers({"Retry-After": "30"})) == 30
    now = 1_800_000_000
    hdr = httpx.Headers({"Retry-After": "Fri, 15 Jan 2027 09:00:00 GMT"})   # now == 08:00:00 UTC
    assert parse_retry_after(hdr, now=now) == 3600
    assert parse_retry_after(httpx.Headers({"X-RateLimit-Reset": str(now + 45)}), now=now) == 45
    assert parse_retry_after(httpx.Headers({})) is None


class Flaky(Source):
    name = "flaky"
    min_retry_seconds = 30

    def __init__(self, outcomes):
        super().__init__(None)
        self.outcomes = list(outcomes)

    @property
    def interval(self):
        return 900

    async def _fetch(self, client):
        o = self.outcomes.pop(0)
        if isinstance(o, Exception):
            raise o
        return o


def test_exponential_backoff_capped_and_keeps_last_good():
    src = Flaky([{"v": 1}] + [httpx.ConnectError("down")] * 8)
    t = 1000.0
    assert run(src.refresh(None, now=t))
    delays = []
    for i in range(8):
        t += 1
        assert not run(src.refresh(None, now=t))
        delays.append(src.state.next_due - t)
        assert src.state.data == {"v": 1}               # last valid data retained
        assert src.state.fetched_at == 1000.0           # age is not reset by failures
    # 30, 60, 120, 240, 480, 900(cap)... with +-10 % jitter
    assert 27 <= delays[0] <= 33 and 54 <= delays[1] <= 66 and 108 <= delays[2] <= 132
    assert all(d <= 990 for d in delays) and delays[-1] >= 810
    assert src.state.consecutive_failures == 8


def test_rate_limit_honours_retry_after():
    src = Flaky([RateLimited(1234.0)])
    assert not run(src.refresh(None, now=0))
    assert src.state.next_due == 1234.0
    src = Flaky([RateLimited(5.0)])                     # never below min_retry_seconds
    run(src.refresh(None, now=0))
    assert src.state.next_due == 30


def test_opensky_429_anonymous(cfg):
    def handler(req):
        return httpx.Response(429, headers={"X-Rate-Limit-Retry-After-Seconds": "3600", "X-Rate-Limit-Remaining": "0"})

    src = AircraftSource(cfg)
    assert src.interval == 300 and src.min_retry_seconds == 300
    assert not run(src.refresh(client_with(handler), now=0))
    assert src.state.next_due == 3600
    assert src.state.extra["rate_limit_remaining"] == "0"
    assert "rate limited" in src.state.last_error


def test_opensky_anon_interval_floor(tmp_path):
    toml = (ROOT / "tests" / "test-config.toml").read_text().replace("refresh_seconds_anon = 300", "refresh_seconds_anon = 10")
    p = tmp_path / "c.toml"
    p.write_text(toml)
    (tmp_path / "e.env").write_text("")
    assert load_config(p, tmp_path / "e.env").aircraft_interval == 300


def test_opensky_oauth_flow(cfg_auth):
    seen = []

    def handler(req: httpx.Request):
        seen.append((req.method, req.url.host, req.headers.get("authorization")))
        if req.url.host == "auth.opensky-network.org":
            body = req.content.decode()
            assert "grant_type=client_credentials" in body and "client_id=abc" in body
            return httpx.Response(200, json={"access_token": "tok", "expires_in": 1800})
        return httpx.Response(200, json={"time": time.time(), "states": []}, headers={"X-Rate-Limit-Remaining": "3999"})

    src = AircraftSource(cfg_auth)
    assert src.interval == 60
    c = client_with(handler)
    assert run(src.refresh(c))
    assert run(src.refresh(c))
    # token fetched once, reused; bearer header sent
    assert [s[1] for s in seen].count("auth.opensky-network.org") == 1
    assert seen[1][2] == "Bearer tok"
    assert src.state.data["nearest"] is None and src.state.data["authenticated"] is True


# ------------------------------------------------------------------ cache persistence
def test_cache_roundtrip_keeps_original_age_and_ignores_mock(cfg, tmp_path):
    body = {"time": 1_800_000_000, "states": []}
    src = AircraftSource(cfg, tmp_path)
    run(src.refresh(client_with(lambda r: httpx.Response(200, json=body)), now=1_800_000_000))
    again = AircraftSource(cfg, tmp_path)
    assert again.state.fetched_at == 1_800_000_000          # not "fresh" after restart
    assert again.state.data["counts"]["total"] == 0
    # A cache blob flagged as mock must never be loaded
    (tmp_path / "aircraft.json").write_text(json.dumps({"schema": 1, "mock": True, "fetched_at": 1, "data": {}}))
    assert AircraftSource(cfg, tmp_path).state.data is None


# ------------------------------------------------------------------ news
RSS = b"""<?xml version="1.0"?><rss version="2.0"><channel><title>T</title>
<item><title><![CDATA[Top &amp; story]]></title><description><![CDATA[<p>Desc <b>bold</b>  text</p>]]></description>
<link>https://example.org/a</link><guid>a</guid><pubDate>Fri, 04 Dec 2026 15:41:38 GMT</pubDate></item>
<item><title>Second</title><description>d2</description><guid>b</guid></item></channel></rss>"""


def test_parse_rss():
    items = parse_rss(RSS)
    assert items[0]["title"] == "Top & story"
    assert items[0]["description"] == "Desc bold text"
    assert items[0]["published"] == 1796398898.0
    assert items[1]["published"] is None


def test_news_conditional_get_keeps_story(cfg):
    calls = []

    def handler(req):
        calls.append(dict(req.headers))
        if len(calls) == 1:
            return httpx.Response(200, content=RSS, headers={"ETag": '"v1"'})
        assert req.headers.get("if-none-match") == '"v1"'
        return httpx.Response(304)

    src = NewsSource(cfg)
    c = client_with(handler)
    assert run(src.refresh(c, now=100))
    assert run(src.refresh(c, now=1100))
    assert src.state.data["story"]["title"] == "Top & story"
    assert src.state.fetched_at == 1100


def test_news_rejects_xml_bombs():
    bomb = b'<?xml version="1.0"?><!DOCTYPE r [<!ENTITY a "aaaa"><!ENTITY b "&a;&a;&a;">]><rss><channel><item><title>&b;</title></item></channel></rss>'
    with pytest.raises(Exception):
        parse_rss(bomb)


# ------------------------------------------------------------------ weather
def om_payload(**over):
    j = {
        "utc_offset_seconds": 3600,
        "current_units": {"temperature_2m": "°C"},
        "current": {"time": 1796402700, "temperature_2m": 6.9, "apparent_temperature": 4.5, "weather_code": 3, "is_day": 0},
        "hourly": {"time": [1796400000 + 3600 * i for i in range(24)],
                   "precipitation_probability": [0] * 24, "precipitation": [0.0] * 24,
                   "weather_code": [3] * 24, "temperature_2m": [7.0] * 24},
        "daily": {"time": [1796338800], "temperature_2m_max": [8.2], "temperature_2m_min": [5.7]},
    }
    j.update(over)
    return j


def test_weather_unit_guard():
    with pytest.raises(ValueError):
        parse_open_meteo(om_payload(current_units={"temperature_2m": "°F"}))
    d = parse_open_meteo(om_payload())
    assert d["temp_c"] == 6.9 and d["hours"][0]["t"] == 1796400000 and d["days"][0]["max"] == 8.2


def test_weather_request_uses_unixtime(cfg):
    p = WeatherSource(cfg).params()
    assert p["timeformat"] == "unixtime" and p["timezone"] == "Europe/Amsterdam"
    assert p["temperature_unit"] == "celsius" and p["wind_speed_unit"] == "kmh"


def test_rain_outlook(cfg):
    tz = cfg.location.tz
    base = 1796400000  # 2026-12-04 17:00 CET
    def hours(pops, mm=None):
        return [{"t": base + 3600 * i, "pop": p, "mm": (mm or [0] * len(pops))[i]} for i, p in enumerate(pops)]
    now = base + 600
    assert rain_outlook(hours([0] * 12), now, tz) == "Dry for the next 12 hours"
    assert rain_outlook(hours([0, 10, 20, 70] + [0] * 8), now, tz) == "Rain likely from 20:00, 70% chance"
    assert rain_outlook(hours([80, 80, 10] + [0] * 9), now, tz) == "Rain now, easing by 19:00"
    assert rain_outlook(hours([0, 30] + [0] * 10), now, tz) == "Mostly dry next 12 h, up to 30% chance"
    assert rain_outlook([], now, tz) == "Rain forecast unavailable"
