"""Landscape layout: page size, grey levels, margins, rotation into the framebuffer, screen sizes,
config, API, launchers."""

import io
import json
import re
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient
from PIL import Image, ImageChops

from dashboard.app import create_app
from dashboard.config import ConfigError, load_config
from dashboard.mock import SCENARIOS, build_mock_model
from dashboard.render import LH, LM, LW, for_device, render, render_png

ROOT = Path(__file__).resolve().parent.parent
TEST_CONFIG = ROOT / "tests" / "test-config.toml"
TZ = ZoneInfo("Europe/Amsterdam")
NOW = datetime(2026, 12, 4, 23, 58, tzinfo=TZ)


def _model(scenario="default"):
    return build_mock_model(NOW, 52.0, 5.0, "Sample Town With A Rather Long Name", scenario)


def _cfg(tmp_path, **display):
    c = load_config(TEST_CONFIG, tmp_path / "none.env")
    return replace(c, display=replace(c.display, **display)) if display else c


@pytest.mark.parametrize("scenario", SCENARIOS)
def test_landscape_scenarios_within_bounds(scenario):
    im = render(_model(scenario), "landscape")
    assert im.size == (LW, LH) and im.mode == "L"
    assert {v for v, n in enumerate(im.histogram()) if n} <= {17 * i for i in range(16)}
    px = im.load()
    for y in range(70, LH):                         # side margins stay blank (below the mock banner)
        for x in list(range(0, LM - 12)) + list(range(LW - LM + 12, LW)):
            assert px[x, y] >= 250, (scenario, x, y)
    assert im.getpixel((LW // 2, 30)) == 0           # SAMPLE DATA banner
    # right column: the last aircraft row ends above the footer rule
    assert im.crop((768, 1000, LW - LM, 1015)).getextrema()[0] >= 250


def test_rotation_into_framebuffer():
    up = render(_model(), "landscape")
    left, right = for_device(up, "left"), for_device(up, "right")
    assert left.size == right.size == (1072, 1448)
    # turned left: the page's top edge (black banner) lies along the panel's right edge
    assert left.getpixel((1072 - 20, 724)) == 0 and left.getpixel((20, 724)) == 255
    assert right.getpixel((20, 724)) == 0 and right.getpixel((1072 - 20, 724)) == 255
    assert ImageChops.difference(left.transpose(Image.Transpose.ROTATE_90), up).getbbox() is None
    portrait = render(_model())
    assert for_device(portrait, "left") is portrait


@pytest.mark.parametrize("size", [(600, 800), (758, 1024), (1072, 1448), (1236, 1648), (1860, 2480)])
def test_landscape_on_every_screen_size(size):
    png, _ = render_png(_model("long"), size, "landscape", "left")
    im = Image.open(io.BytesIO(png))
    assert im.size == size
    assert {v for v, n in enumerate(im.histogram()) if n} <= {17 * i for i in range(16)}


def test_upright_landscape_for_browsers():
    png, _ = render_png(_model(), (1280, 800), "landscape", upright=True)
    assert Image.open(io.BytesIO(png)).size == (1280, 800)


def test_config_orientation_values(tmp_path):
    base = TEST_CONFIG.read_text()
    for o, turn, ok in [("landscape", "right", True), ("portrait", "left", True),
                        ("sideways", "left", False), ("landscape", "up", False)]:
        p = tmp_path / "c.toml"
        p.write_text(re.sub(r'(?m)^orientation\s*=\s*"\w+"', f'orientation = "{o}"\nlandscape_turn = "{turn}"', base))
        if ok:
            c = load_config(p, tmp_path / "none.env")
            assert (c.display.orientation, c.display.landscape_turn) == (o, turn)
        else:
            with pytest.raises(ConfigError):
                load_config(p, tmp_path / "none.env")


def test_api_orientation_per_request(tmp_path):
    with TestClient(create_app(_cfg(tmp_path), start_scheduler=False)) as c:
        land = c.get("/dashboard.png?w=758&h=1024&orientation=landscape")
        port = c.get("/dashboard.png?w=758&h=1024&orientation=portrait")
        assert land.status_code == port.status_code == 200 and land.headers["x-dashboard-mock"] == "0"
        assert Image.open(io.BytesIO(land.content)).size == (758, 1024)        # device: portrait framebuffer
        assert land.content != port.content
        st = c.get("/status").json()
        assert st["last_client"]["orientation"] == "portrait" and st["default_orientation"] == "portrait"
        up = c.get("/dashboard.png?w=1280&h=800&orientation=landscape&upright=1")
        assert Image.open(io.BytesIO(up.content)).size == (1280, 800)          # browser held sideways
        assert c.get("/dashboard.png?w=1280&h=800&orientation=landscape").status_code == 400   # device: portrait only
        assert c.get("/dashboard.png?orientation=sideways").status_code == 422
        n = c.get("/status").json()["images_served"]
        c.get("/dashboard.png?upright=1&preview=1&orientation=landscape")
        assert c.get("/status").json()["images_served"] == n                   # index preview not counted
        m = c.get("/preview/mock.png?scenario=long&orientation=landscape")
        assert Image.open(io.BytesIO(m.content)).size == (LW, LH) and m.headers["x-dashboard-mock"] == "1"
        # the index preview follows the last counted request (the browser held sideways: landscape)
        assert "724px;height:536px" in c.get("/").text


def test_default_orientation_from_config(tmp_path):
    with TestClient(create_app(_cfg(tmp_path, orientation="landscape", landscape_turn="right"),
                               start_scheduler=False)) as c:
        r = c.get("/dashboard.png")
        assert Image.open(io.BytesIO(r.content)).size == (1072, 1448)
        assert c.get("/status").json()["last_client"]["orientation"] == "landscape"


def test_browser_page_picks_layout_from_window(tmp_path):
    with TestClient(create_app(_cfg(tmp_path), start_scheduler=False)) as c:
        t = c.get("/dashboard.html").text
        assert "orientation=landscape&upright=1" in t and "orientation=portrait" in t and "innerWidth" in t


def test_launchers_offer_both_layouts():
    menu = json.loads((ROOT / "kindle/extensions/kindle-dashboard/menu.json").read_text())
    params = [i["params"] for i in menu["items"][0]["items"]]
    assert any(p.endswith("start portrait") for p in params) and any(p.endswith("start landscape") for p in params)
    docs = {p.name: p.read_text() for p in (ROOT / "kindle/documents").glob("*.sh")}
    assert "dashctl start portrait" in docs["Dashboard - Portrait.sh"]
    assert "dashctl start landscape" in docs["Dashboard - Landscape.sh"]
    assert "Dashboard - Start.sh" not in docs
    nm = (ROOT / "kindle/kobo/nm/kindle-dashboard").read_text()
    assert "start portrait" in nm and "start landscape" in nm
