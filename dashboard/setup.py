"""`python -m dashboard setup`: write config.toml from a few answers.

* The address is geocoded with OpenStreetMap Nominatim (only after you agree: it is sent to
  nominatim.openstreetmap.org), or give --lat/--lon yourself and nothing is sent.
* The timezone comes from Open-Meteo (`timezone=auto` for those coordinates).
* Everything else is copied from config.example.toml.
Prints the client settings (SERVER_URL) and the firewall command afterwards.
"""

from __future__ import annotations

import argparse
import re
from pathlib import Path
from typing import Any, Callable

import httpx

from .client_files import lan_ip
from .config import PROJECT_ROOT, ConfigError, load_config
from .sources.base import USER_AGENT

NOMINATIM = "https://nominatim.openstreetmap.org/search"
OPEN_METEO = "https://api.open-meteo.com/v1/forecast"
# Rough bounding box of the Netherlands (the PDOK map tiles only cover NL).
NL_BBOX = (50.70, 3.25, 53.60, 7.25)


def geocode(client: httpx.Client, address: str) -> dict[str, Any] | None:
    r = client.get(NOMINATIM, params={"q": address, "format": "jsonv2", "limit": 1, "addressdetails": 1},
                   headers={"User-Agent": USER_AGENT + " setup", "Accept-Language": "en"})
    r.raise_for_status()
    hits = r.json()
    if not hits:
        return None
    h = hits[0]
    a = h.get("address") or {}
    city = a.get("city") or a.get("town") or a.get("village") or a.get("municipality") or ""
    part = a.get("suburb") or a.get("neighbourhood") or a.get("city_district") or ""
    name = " ".join(x for x in (city, part) if x) or h.get("name") or address
    return {"lat": round(float(h["lat"]), 5), "lon": round(float(h["lon"]), 5), "name": name,
            "display": h.get("display_name", "")}


def timezone_for(client: httpx.Client, lat: float, lon: float) -> str | None:
    r = client.get(OPEN_METEO, params={"latitude": lat, "longitude": lon, "timezone": "auto",
                                       "current": "temperature_2m"},
                   headers={"User-Agent": USER_AGENT + " setup"})
    r.raise_for_status()
    return r.json().get("timezone")


def in_nl(lat: float, lon: float) -> bool:
    return NL_BBOX[0] <= lat <= NL_BBOX[2] and NL_BBOX[1] <= lon <= NL_BBOX[3]


def _toml_str(s: str) -> str:
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


def render_config(example: str, values: dict[str, dict[str, Any]]) -> str:
    """Replace `key = ...` lines inside [section]s of config.example.toml."""
    out, section = [], None
    for line in example.splitlines():
        m = re.match(r"^\[(\w+)\]\s*$", line)
        if m:
            section = m.group(1)
        else:
            km = re.match(r"^(\w+)\s*=", line)
            if km and section in values and km.group(1) in values[section]:
                v = values[section][km.group(1)]
                if isinstance(v, bool):
                    v = "true" if v else "false"
                elif isinstance(v, str):
                    v = _toml_str(v)
                line = f"{km.group(1)} = {v}"
        out.append(line)
    return "\n".join(out) + "\n"


def main(argv: list[str] | None = None, ask: Callable[[str], str] = input,
         client: httpx.Client | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m dashboard setup", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--address", help="street address or place to geocode (sent to OSM Nominatim)")
    p.add_argument("--lat", type=float)
    p.add_argument("--lon", type=float)
    p.add_argument("--name", help="place name shown on the dashboard")
    p.add_argument("--timezone", help="IANA timezone (default: looked up)")
    p.add_argument("--feed-url")
    p.add_argument("--publisher")
    p.add_argument("--section", default=None)
    p.add_argument("--config", type=Path, default=PROJECT_ROOT / "config.toml")
    p.add_argument("--yes", action="store_true", help="no questions; overwrite config.toml")
    a = p.parse_args(argv)

    def q(prompt: str, default: str | None = None) -> str:
        if a.yes:
            if default is None:
                raise SystemExit(f"missing value for: {prompt} (pass it as an option)")
            return default
        v = ask(f"{prompt}{f' [{default}]' if default else ''}: ").strip()
        return v or (default or "")

    own_client = client is None
    client = client or httpx.Client(timeout=20.0)
    try:
        lat, lon, name = a.lat, a.lon, a.name
        if lat is None or lon is None:
            address = a.address or q("Address or place (e.g. '10 Downing Street, London')")
            if not a.yes:
                ok = q("This sends the address to nominatim.openstreetmap.org to find its coordinates. OK? (y/n)", "y")
                if not ok.lower().startswith("y"):
                    print("Then pass --lat and --lon yourself (right-click a map to copy them).")
                    return 1
            hit = geocode(client, address)
            if not hit:
                print("Address not found; try a simpler form, or pass --lat/--lon.")
                return 1
            print(f"Found: {hit['display']}  ({hit['lat']}, {hit['lon']})")
            lat, lon = hit["lat"], hit["lon"]
            name = name or q("Name shown on the dashboard", hit["name"])
        name = name or q("Name shown on the dashboard", "Home")
        tz = a.timezone or timezone_for(client, lat, lon) or q("Timezone (IANA, e.g. Europe/London)")
        feed = a.feed_url or q("News RSS/Atom feed URL", "https://feeds.bbci.co.uk/news/world/rss.xml")
        publisher = a.publisher or q("Publisher name", "BBC News" if "bbci.co.uk" in feed else "News")
        section = a.section if a.section is not None else q("Section (may be empty)", "World" if "world" in feed else "")
    finally:
        if own_client:
            client.close()

    if a.config.exists() and not a.yes:
        if not q(f"{a.config} exists. Overwrite? (y/n)", "n").lower().startswith("y"):
            return 1
    example = (PROJECT_ROOT / "config.example.toml").read_text(encoding="utf-8")
    text = render_config(example, {
        "location": {"name": name, "latitude": lat, "longitude": lon, "timezone": tz},
        "news": {"publisher": publisher, "section": section or "", "feed_url": feed},
        # PDOK map tiles cover the Netherlands only (see HANDOFF.md); elsewhere the radar is used.
        "aircraft": {"map": in_nl(lat, lon)},
    })
    a.config.write_text(text, encoding="utf-8")
    try:
        cfg = load_config(a.config)
    except ConfigError as exc:
        print(f"config written but not valid yet: {exc}")
        return 1
    ip = lan_ip() or "<SERVER_LAN_IP>"
    print(f"\nWrote {a.config} for {cfg.location.name} ({lat}, {lon}, {tz}).")
    print("Next:")
    print("  ./deploy/install-service.sh                     # start the server (systemd user service)")
    print(f"  device setting:  SERVER_URL=\"http://{ip}:{cfg.port}/dashboard.png\"")
    print(f"  USB packages:    http://{ip}:{cfg.port}/  ->  'Set up a device'")
    print(f"  firewall:        sudo ufw allow from <DEVICE_IP> to any port {cfg.port} proto tcp")
    return 0
