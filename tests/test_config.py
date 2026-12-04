from pathlib import Path

import pytest

from dashboard.config import ConfigError, load_config

ROOT = Path(__file__).resolve().parent.parent


def test_example_config_placeholders_are_refused(tmp_path):
    with pytest.raises(ConfigError, match="placeholder"):
        load_config(ROOT / "config.example.toml", tmp_path / "none.env")


def test_example_config_works_once_filled_in(tmp_path):
    text = (ROOT / "config.example.toml").read_text(encoding="utf-8")
    import re
    text = re.sub(r'^latitude = ".*"', "latitude = 51.5386", text, flags=re.M)
    text = re.sub(r'^longitude = ".*"', "longitude = -0.1029", text, flags=re.M)
    text = re.sub(r'^timezone = ".*"', 'timezone = "Europe/London"', text, flags=re.M)
    text = re.sub(r'"<[^"]*>"', '"Filled In"', text)
    p = tmp_path / "config.toml"
    p.write_text(text, encoding="utf-8")
    cfg = load_config(p, tmp_path / "none.env")
    assert cfg.location.timezone == "Europe/London" and cfg.aircraft_interval >= 300


def test_missing_config_explains_what_to_do(tmp_path):
    with pytest.raises(ConfigError, match="config.example.toml"):
        load_config(tmp_path / "config.toml", tmp_path / "none.env")
