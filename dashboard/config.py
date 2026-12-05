"""Configuration loading: config.toml (non-secret) + .env (secrets, gitignored)."""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from zoneinfo import ZoneInfo

PROJECT_ROOT = Path(__file__).resolve().parent.parent
FONT_DIR = PROJECT_ROOT / "fonts"
VAR_DIR = Path(os.environ.get("KD_VAR_DIR", PROJECT_ROOT / "var"))
CACHE_DIR = VAR_DIR / "cache"


@dataclass(frozen=True)
class Location:
    name: str
    latitude: float
    longitude: float
    timezone: str

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.timezone)


@dataclass(frozen=True)
class Display:
    width: int = 1072
    height: int = 1448
    orientation: str = "portrait"
    landscape_turn: str = "left"   # which way devices are turned from portrait for landscape
    language: str = "en"


@dataclass(frozen=True)
class Weather:
    refresh_seconds: int = 900
    stale_after_seconds: int = 3600


@dataclass(frozen=True)
class News:
    publisher: str = ""
    section: str = ""
    feed_url: str = ""
    refresh_seconds: int = 900
    stale_after_seconds: int = 7200


@dataclass(frozen=True)
class Aircraft:
    radius_km: float = 25.0
    refresh_seconds_auth: int = 60
    refresh_seconds_anon: int = 300
    max_position_age_seconds: int = 60
    stale_after_seconds: int = 900
    details_lookup: bool = True
    photos: bool = True
    map: bool = True


@dataclass(frozen=True)
class Secrets:
    opensky_client_id: str | None = None
    opensky_client_secret: str | None = None

    @property
    def opensky_authenticated(self) -> bool:
        return bool(self.opensky_client_id and self.opensky_client_secret)


@dataclass(frozen=True)
class Config:
    location: Location
    display: Display = field(default_factory=Display)
    weather: Weather = field(default_factory=Weather)
    news: News = field(default_factory=News)
    aircraft: Aircraft = field(default_factory=Aircraft)
    secrets: Secrets = field(default_factory=Secrets)
    host: str = "0.0.0.0"
    port: int = 8765

    @property
    def aircraft_interval(self) -> int:
        if self.secrets.opensky_authenticated:
            return max(30, self.aircraft.refresh_seconds_auth)
        # Anonymous OpenSky: 400 credits/day. Never poll faster than every 5 minutes.
        return max(300, self.aircraft.refresh_seconds_anon)


def parse_env_file(path: Path) -> dict[str, str]:
    """Minimal KEY=VALUE parser (no interpolation). Missing file -> {}."""
    out: dict[str, str] = {}
    if not path.is_file():
        return out
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip().removeprefix("export ").strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        out[key] = value
    return out


class ConfigError(ValueError):
    pass


def _check_placeholders(data: dict, path: str = "") -> None:
    """Values written as "<...>" in config.example.toml must be replaced before running."""
    for k, v in data.items():
        key = f"{path}.{k}" if path else k
        if isinstance(v, dict):
            _check_placeholders(v, key)
        elif isinstance(v, str) and v.strip().startswith("<") and v.strip().endswith(">"):
            raise ConfigError(f"config.toml: '{key}' is still the placeholder {v!r}; set a real value "
                              "(see config.example.toml / README)")


def load_config(config_path: Path | None = None, env_path: Path | None = None) -> Config:
    config_path = config_path or Path(os.environ.get("KD_CONFIG", PROJECT_ROOT / "config.toml"))
    env_path = env_path or Path(os.environ.get("KD_ENV_FILE", PROJECT_ROOT / ".env"))
    if not config_path.is_file():
        raise ConfigError(f"{config_path} not found: copy config.example.toml to config.toml and edit it")
    data = tomllib.loads(config_path.read_text(encoding="utf-8"))
    _check_placeholders(data)

    env = parse_env_file(env_path)
    # Real environment variables win over the file (systemd EnvironmentFile also lands here).
    for key in ("OPENSKY_CLIENT_ID", "OPENSKY_CLIENT_SECRET"):
        if os.environ.get(key):
            env[key] = os.environ[key]

    loc = data["location"]
    disp = data.get("display", {})
    srv = data.get("server", {})
    w = data.get("weather", {})
    n = data.get("news", {})
    a = data.get("aircraft", {})

    orientation = disp.get("orientation", "portrait")
    if orientation not in ("portrait", "landscape"):
        raise ConfigError(f"display.orientation must be 'portrait' or 'landscape', got {orientation!r}")
    turn = disp.get("landscape_turn", "left")
    if turn not in ("left", "right"):
        raise ConfigError(f"display.landscape_turn must be 'left' or 'right', got {turn!r}")

    return Config(
        location=Location(
            name=str(loc["name"]),
            latitude=float(loc["latitude"]),
            longitude=float(loc["longitude"]),
            timezone=str(loc["timezone"]),
        ),
        display=Display(
            width=int(disp.get("width", 1072)),
            height=int(disp.get("height", 1448)),
            orientation=orientation,
            landscape_turn=turn,
            language=str(disp.get("language", "en")),
        ),
        weather=Weather(
            refresh_seconds=int(w.get("refresh_seconds", 900)),
            stale_after_seconds=int(w.get("stale_after_seconds", 3600)),
        ),
        news=News(
            publisher=str(n["publisher"]),
            section=str(n.get("section", "")),
            feed_url=str(n["feed_url"]),
            refresh_seconds=int(n.get("refresh_seconds", 900)),
            stale_after_seconds=int(n.get("stale_after_seconds", 7200)),
        ),
        aircraft=Aircraft(
            radius_km=float(a.get("radius_km", 25)),
            refresh_seconds_auth=int(a.get("refresh_seconds_auth", 60)),
            refresh_seconds_anon=int(a.get("refresh_seconds_anon", 300)),
            max_position_age_seconds=int(a.get("max_position_age_seconds", 60)),
            stale_after_seconds=int(a.get("stale_after_seconds", 900)),
            details_lookup=bool(a.get("details_lookup", True)),
            photos=bool(a.get("photos", True)),
            map=bool(a.get("map", True)),
        ),
        secrets=Secrets(
            opensky_client_id=env.get("OPENSKY_CLIENT_ID") or None,
            opensky_client_secret=env.get("OPENSKY_CLIENT_SECRET") or None,
        ),
        host=str(srv.get("host", "0.0.0.0")),
        port=int(srv.get("port", 8765)),
    )
