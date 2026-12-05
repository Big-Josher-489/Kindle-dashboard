"""Screen sizes, browser fallback, client update/package endpoints, setup wizard, client shell."""

import hashlib
import io
import os
import shutil
import subprocess
import tarfile
import zipfile
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from dashboard import client_files
from dashboard.app import create_app
from dashboard.config import load_config
from dashboard.mock import build_mock_model
from dashboard.render import COMPACT_SCALE, parse_size, render_png, scale_for

ROOT = Path(__file__).resolve().parent.parent
TZ = ZoneInfo("Europe/Amsterdam")
# Screen sizes of e-readers this should cover (portrait px)
SIZES = [(600, 800), (758, 1024), (1072, 1448), (1236, 1648), (1264, 1680), (1860, 2480), (1404, 1872)]


@pytest.fixture
def cfg(tmp_path):
    return load_config(ROOT / "tests" / "test-config.toml", tmp_path / "none.env")


@pytest.fixture
def client(cfg):
    with TestClient(create_app(cfg, start_scheduler=False)) as c:
        yield c


def _levels(im):
    return {v for v, n in enumerate(im.histogram()) if n}


@pytest.mark.parametrize("size", SIZES)
def test_render_every_screen_size(size):
    m = build_mock_model(datetime(2026, 12, 4, 17, 43, tzinfo=TZ), 52.0, 5.0, "Sample Town", "long")
    png, _ = render_png(m, size)
    im = Image.open(io.BytesIO(png))
    assert im.size == size and im.mode == "L"
    assert _levels(im) <= {17 * i for i in range(16)}
    # the scaled page is centred: thin side margins stay white
    assert im.crop((0, 80, 8, size[1])).getextrema() == (255, 255)


def test_small_screens_use_radar_not_map():
    m = build_mock_model(datetime(2026, 12, 4, 17, 43, tzinfo=TZ), 52.0, 5.0, "T", "default")
    m.aircraft.map_image = Image.new("L", (432, 288), 0)          # a black "map" is easy to spot
    from dashboard.basemap import plan_view
    m.aircraft.map_view = plan_view((52.0, 5.0), (52.05, 5.08), 432, 288)
    m.aircraft.home = (52.0, 5.0)
    assert scale_for((600, 800)) < COMPACT_SCALE <= scale_for((1072, 1448))
    big = Image.open(io.BytesIO(render_png(m, (1072, 1448))[0]))
    small = Image.open(io.BytesIO(render_png(m, (600, 800))[0]))
    black = lambda im, box: sum(1 for v in im.crop(box).getdata() if v < 64)   # map is lightened
    assert black(big, (72, 1032, 504, 1320)) > 50_000                   # map drawn
    assert black(small, (40, 570, 280, 730)) < 5_000                    # radar instead
    assert m.aircraft.map_image is not None                              # model not mutated


@pytest.mark.parametrize("w,h", [(1448, 1072), (100, 200), (5000, 6000)])
def test_bad_sizes_rejected(w, h):
    with pytest.raises(ValueError):
        parse_size(w, h)


def test_size_parameter_on_endpoints(client):
    r = client.get("/preview/mock.png?w=758&h=1024")
    assert r.status_code == 200 and Image.open(io.BytesIO(r.content)).size == (758, 1024)
    assert client.get("/dashboard.png?w=1448&h=1072").status_code == 400
    r = client.get("/dashboard.png?w=600&h=800")
    assert r.status_code == 200 and r.headers["x-dashboard-mock"] == "0"
    assert hashlib.sha256(r.content).hexdigest() == r.headers["x-content-sha256"]


def test_browser_fallback_page(client):
    r = client.get("/dashboard.html")
    assert r.status_code == 200 and "/dashboard.png?w=" in r.text and "mock" not in r.text


def test_client_update_tar(client):
    v = client.get("/client/version")
    assert v.status_code == 200 and v.text.strip() == (ROOT / "kindle" / "VERSION").read_text().strip()
    r = client.get("/client/kindle-client.tar")
    assert hashlib.sha256(r.content).hexdigest() == r.headers["x-content-sha256"]
    names = tarfile.open(fileobj=io.BytesIO(r.content)).getnames()
    assert "bin/dashctl" in names and "bin/platform-kindle.sh" in names and "VERSION" in names
    assert "etc/client.conf.default" in names and "etc/client.conf" not in names      # device keeps its settings
    assert all(n.split("/")[0] in ("bin", "share", "VERSION", "etc") and ".." not in n for n in names)


@pytest.mark.parametrize("platform,root,extra", [
    ("kindle", "kindle-dashboard", "extensions/kindle-dashboard/menu.json"),
    ("kobo", ".adds/kindle-dashboard", ".adds/nm/kindle-dashboard"),
])
def test_usb_packages(client, platform, root, extra):
    r = client.get(f"/client/package/{platform}.zip")
    assert r.status_code == 200
    z = zipfile.ZipFile(io.BytesIO(r.content))
    names = z.namelist()
    assert f"{root}/bin/dashctl" in names and extra in names and "INSTALL.txt" in names
    conf = z.read(f"{root}/etc/client.conf").decode()
    line = [ln for ln in conf.splitlines() if ln.startswith("SERVER_URL=")]
    assert line == ['SERVER_URL="http://testserver:8765/dashboard.png"']
    assert client.get("/client/package/pocketbook.zip").status_code == 404


def test_public_url_override(client, monkeypatch):
    monkeypatch.setenv("KD_PUBLIC_URL", "http://10.1.2.3:8765")
    z = zipfile.ZipFile(io.BytesIO(client.get("/client/package/kindle.zip").content))
    assert 'SERVER_URL="http://10.1.2.3:8765/dashboard.png"' in z.read("kindle-dashboard/etc/client.conf").decode()


def test_package_rejects_odd_urls():
    with pytest.raises(ValueError):
        client_files.package_zip("kindle", 'http://x/dashboard.png"; rm -rf /')


# ------------------------------------------------------------------ setup wizard
def _fake_services(req: httpx.Request) -> httpx.Response:
    if "nominatim" in req.url.host:
        return httpx.Response(200, json=[{"lat": "51.50101", "lon": "-0.14159", "display_name": "Sample Rd, London",
                                          "address": {"city": "London", "suburb": "Westminster"}}])
    if "open-meteo" in req.url.host:
        return httpx.Response(200, json={"timezone": "Europe/London"})
    return httpx.Response(404)


def test_setup_writes_valid_config(tmp_path):
    from dashboard.setup import main
    out = tmp_path / "config.toml"
    with httpx.Client(transport=httpx.MockTransport(_fake_services)) as c:
        rc = main(["--address", "Sample Rd, London", "--feed-url", "https://example.org/rss", "--publisher", "Ex",
                   "--section", "", "--config", str(out), "--yes"], client=c)
    assert rc == 0
    cfg = load_config(out, tmp_path / "none.env")
    assert (cfg.location.latitude, cfg.location.longitude, cfg.location.timezone) == (51.50101, -0.14159, "Europe/London")
    assert cfg.location.name == "London Westminster" and cfg.aircraft.map is False   # PDOK covers NL only


def test_setup_without_geocoding(tmp_path):
    from dashboard.setup import main
    out = tmp_path / "config.toml"
    seen = []
    with httpx.Client(transport=httpx.MockTransport(lambda r: (seen.append(r.url.host), _fake_services(r))[1])) as c:
        rc = main(["--lat", "52.37", "--lon", "4.89", "--name", "Town", "--timezone", "Europe/Amsterdam",
                   "--feed-url", "https://example.org/rss", "--publisher", "Ex", "--section", "",
                   "--config", str(out), "--yes"], client=c)
    assert rc == 0 and seen == []                       # nothing sent anywhere
    assert load_config(out, tmp_path / "none.env").aircraft.map is True    # inside NL


# ------------------------------------------------------------------ client shell (BusyBox)
BUSYBOX = shutil.which("busybox")
PW4_INPUT = """I: Bus=0019 Vendor=0000 Product=0000 Version=0000
N: Name="20cc000.snvs:snvs-powerkey"
H: Handlers=kbd event0

N: Name="bd71827-power"
H: Handlers=kbd event1

N: Name="goodix-ts"
H: Handlers=event2
"""
K4_INPUT = """N: Name="mxckpd"
H: Handlers=kbd event0

N: Name="max77696-onkey"
H: Handlers=kbd event1
"""


def _sh(tmp_path, script, input_devices=PW4_INPUT, extra_path=None):
    home = tmp_path / "kd"
    shutil.copytree(ROOT / "kindle", home, dirs_exist_ok=True)
    (home / "etc" / "client.conf").write_text('SERVER_URL="http://192.0.2.10:8765/dashboard.png"\n')
    devs = tmp_path / "devices"
    devs.write_text(input_devices)
    env = {"PATH": f"{extra_path}:/usr/bin:/bin" if extra_path else "/usr/bin:/bin", "KD_HOME": str(home),
           "KD_RUN": str(tmp_path / "run"), "KD_INPUT_DEVICES": str(devs), "KD_PLATFORM": "kindle"}
    return subprocess.run([BUSYBOX, "sh", "-c", f'. "$KD_HOME/bin/common.sh"; {script}'], env=env,
                          capture_output=True, text=True, timeout=20)


@pytest.mark.skipif(not BUSYBOX, reason="busybox not installed")
def test_shell_scripts_parse_with_busybox():
    for f in list((ROOT / "kindle" / "bin").glob("*.sh")) + [ROOT / "kindle" / "bin" / "dashctl"]:
        r = subprocess.run([BUSYBOX, "sh", "-n", str(f)], capture_output=True, text=True)
        assert r.returncode == 0, (f, r.stderr)


@pytest.mark.skipif(not BUSYBOX, reason="busybox not installed")
def test_shell_detects_touch_and_keys(tmp_path):
    r = _sh(tmp_path, 'echo "T=$(touch_device) K=$(key_device)"')
    assert r.stdout.strip() == "T=/dev/input/event2 K=", r.stderr       # power keys are never exit keys
    r = _sh(tmp_path, 'echo "T=$(touch_device) K=$(key_device)"', input_devices=K4_INPUT)
    assert r.stdout.strip() == "T= K=/dev/input/event0"


@pytest.mark.skipif(not BUSYBOX, reason="busybox not installed")
def test_shell_detects_screen_from_eips(tmp_path):
    stub = tmp_path / "stubs"
    stub.mkdir()
    (stub / "eips").write_text("#!/bin/sh\necho 'Variable framebuffer info'\necho '    xres:  758    yres:  1024'\n")
    (stub / "eips").chmod(0o755)
    r = _sh(tmp_path, "detect_screen", extra_path=str(stub))
    assert r.stdout.strip() == "758 1024", r.stderr
    # landscape-reporting framebuffer is turned to portrait
    (stub / "eips").write_text("#!/bin/sh\necho '    xres:  1448    yres:  1072'\n")
    assert _sh(tmp_path, "detect_screen", extra_path=str(stub)).stdout.strip() == "1072 1448"


@pytest.mark.skipif(not BUSYBOX, reason="busybox not installed")
def test_shell_auto_settings_and_placeholder(tmp_path):
    home = tmp_path / "kd"
    r = _sh(tmp_path, 'printf "DET_W=600\\nDET_H=800\\nDET_SCALE=2\\nDET_EXIT_KIND=keys\\n" > "$KD_HOME/etc/device.conf"')
    assert r.returncode == 0
    r = _sh(tmp_path, 'echo "$SCREEN_W $SCREEN_H $FB_SCALE $EXIT_HINT"')
    assert r.stdout.strip() == "600 800 2 Press a button to exit", r.stderr
    (home / "etc" / "client.conf").write_text('SERVER_URL="http://<SERVER_LAN_IP>:8765/dashboard.png"\n')
    env = {"PATH": "/usr/bin:/bin", "KD_HOME": str(home), "KD_RUN": str(tmp_path / "run"), "KD_PLATFORM": "kindle"}
    r = subprocess.run([BUSYBOX, "sh", "-c", '. "$KD_HOME/bin/common.sh"; need_server'], env=env,
                       capture_output=True, text=True)
    assert r.returncode == 2 and "placeholder" in r.stderr
