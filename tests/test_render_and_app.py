import io
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from dashboard.app import create_app
from dashboard.config import load_config
from dashboard.mock import SCENARIOS, build_mock_model
from dashboard.model import build_live_model
from dashboard.render import H, M, W, fmt_age, fmt_temp, render
from dashboard.sources.aircraft import AircraftSource
from dashboard.sources.news import NewsSource
from dashboard.sources.weather import WeatherSource

ROOT = Path(__file__).resolve().parent.parent
AMS = ZoneInfo("Europe/Amsterdam")


@pytest.fixture
def cfg(tmp_path):
    (tmp_path / "e.env").write_text("")
    return load_config(ROOT / "tests" / "test-config.toml", tmp_path / "e.env")


# ------------------------------------------------------------------ timezone / DST
@pytest.mark.parametrize(
    "utc, local",
    [
        ("2026-03-29T00:59:00", "01:59 CET"),   # last minute before spring-forward
        ("2026-03-29T01:00:00", "03:00 CEST"),  # 02:00 local never exists
        ("2026-10-25T00:59:00", "02:59 CEST"),  # first pass through 02:xx
        ("2026-10-25T01:00:00", "02:00 CET"),   # 02:xx repeats in CET
        ("2026-12-04T16:30:00", "17:30 CET"),
        ("2026-07-01T10:00:00", "12:00 CEST"),
    ],
)
def test_amsterdam_dst(utc, local):
    t = datetime.fromisoformat(utc).replace(tzinfo=timezone.utc).astimezone(AMS)
    assert t.strftime("%H:%M %Z") == local


def test_clock_renders_local_time_across_dst():
    a = datetime(2026, 3, 29, 1, 0, tzinfo=timezone.utc).astimezone(AMS)
    m = build_mock_model(a, 52.0, 5.0, "X")
    assert m.now.strftime("%H:%M") == "03:00"
    render(m)  # must not raise


def test_daily_high_low_uses_local_day(cfg):
    # 2026-10-25 is a 25-hour day in Amsterdam; daily 'time' is local midnight as epoch.
    w = WeatherSource(cfg)
    day1 = int(datetime(2026, 10, 25, tzinfo=AMS).timestamp())
    day2 = int(datetime(2026, 10, 26, tzinfo=AMS).timestamp())
    assert day2 - day1 == 25 * 3600
    w.state.data = {"observed_at": day1 + 23 * 3600, "temp_c": 1, "feels_c": 0, "code": 0, "is_day": False,
                    "hours": [], "days": [{"t": day1, "max": 11, "min": 1}, {"t": day2, "max": 22, "min": 2}]}
    now = datetime(2026, 10, 25, 23, 30, tzinfo=AMS)   # still the 25th locally (22:30 UTC)
    w.state.fetched_at = now.timestamp()
    srcs = {"weather": w, "news": NewsSource(cfg), "aircraft": AircraftSource(cfg)}
    m = build_live_model(cfg, srcs, now)
    assert (m.weather.high_c, m.weather.low_c) == (11, 1)


# ------------------------------------------------------------------ rendering
def _margin_is_blank(im: Image.Image, top: int = 0) -> bool:
    px = im.load()
    for y in range(top, H):
        for x in list(range(0, M - 16)) + list(range(W - M + 16, W)):
            if px[x, y] < 250:
                return False
    return True


@pytest.mark.parametrize("scenario", SCENARIOS)
def test_mock_scenarios_render_within_bounds(scenario):
    now = datetime(2026, 12, 4, 23, 58, tzinfo=AMS)
    im = render(build_mock_model(now, 52.0, 5.0, "Sample Town With A Rather Long Name", scenario))
    assert im.size == (1072, 1448) and im.mode == "L"
    assert {v for v, n in enumerate(im.histogram()) if n} <= {17 * i for i in range(16)}         # 16 grey levels only
    assert _margin_is_blank(im, top=70)                                # nothing spills into the side margins
    assert im.getpixel((W // 2, 30)) == 0                              # mock banner present


def test_live_model_with_no_data_shows_missing_states(cfg):
    srcs = {"weather": WeatherSource(cfg), "news": NewsSource(cfg), "aircraft": AircraftSource(cfg)}
    m = build_live_model(cfg, srcs, datetime.now(AMS))
    assert not m.mock
    assert "unavailable" in m.weather.message and "unavailable" in m.news.message
    im = render(m)
    assert im.getpixel((W // 2, 30)) == 255                            # no mock banner on live images


def test_staleness_flag(cfg):
    now = datetime(2026, 12, 4, 18, 0, tzinfo=AMS)
    n = NewsSource(cfg)
    n.state.data = {"publisher": "Sample Publisher", "section": "World",
                    "story": {"title": "t", "description": "d", "published": None}}
    n.state.fetched_at = now.timestamp() - cfg.news.stale_after_seconds - 1
    srcs = {"weather": WeatherSource(cfg), "news": n, "aircraft": AircraftSource(cfg)}
    assert build_live_model(cfg, srcs, now).news.stale
    n.state.fetched_at = now.timestamp() - 60
    assert not build_live_model(cfg, srcs, now).news.stale


def test_formatters():
    assert fmt_temp(-0.4) == "0°" and fmt_temp(-3.6) == "−4°" and fmt_temp(None) == "–"
    assert fmt_age(42) == "42 s" and fmt_age(600) == "10 min" and fmt_age(3 * 3600) == "3 h"


# ------------------------------------------------------------------ HTTP API
def test_api_endpoints(cfg):
    app = create_app(cfg, start_scheduler=False)
    with TestClient(app) as c:
        r = c.get("/dashboard.png?battery=55&charging=1")
        assert r.status_code == 200 and r.headers["content-type"] == "image/png"
        assert r.headers["x-dashboard-mock"] == "0" and r.headers["cache-control"] == "no-store"
        im = Image.open(io.BytesIO(r.content))
        assert im.size == (1072, 1448)
        import hashlib
        assert hashlib.sha256(r.content).hexdigest() == r.headers["x-content-sha256"]

        r = c.get("/preview/mock.png?scenario=long")
        assert r.status_code == 200 and r.headers["x-dashboard-mock"] == "1"
        assert c.get("/preview/mock.png?scenario=nope").status_code == 404
        assert c.get("/dashboard.png?battery=500").status_code == 422

        st = c.get("/status").json()
        assert set(st["sources"]) == {"weather", "news", "aircraft"}
        assert st["last_client"]["battery"] == 55
        assert c.get("/healthz").json() == {"ok": True}
        assert "Kindle Dashboard" in c.get("/").text
