"""CLI: python -m dashboard {serve|render|fetch}

  serve                         run the HTTP server (what systemd runs)
  render --mock SCENARIO -o F   render a SAMPLE-data preview PNG
  render --live -o F            fetch all feeds once, then render a live PNG
  fetch                         fetch all feeds once and print the parsed data
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
from datetime import datetime
from pathlib import Path

import httpx

from .app import main as serve_main
from .config import CACHE_DIR, load_config
from .mock import SCENARIOS, build_mock_model
from .model import build_live_model
from .render import render_png
from .sources.aircraft import AircraftSource
from .sources.news import NewsSource
from .sources.weather import WeatherSource


async def _fetch_all(cfg, use_cache: bool):
    cache = CACHE_DIR if use_cache else None
    sources = {"weather": WeatherSource(cfg, cache), "news": NewsSource(cfg, cache), "aircraft": AircraftSource(cfg, cache)}
    async with httpx.AsyncClient(timeout=httpx.Timeout(20.0, connect=8.0)) as client:
        await asyncio.gather(*(s.refresh(client) for s in sources.values()))
    return sources


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m dashboard")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("serve")
    r = sub.add_parser("render")
    g = r.add_mutually_exclusive_group(required=True)
    g.add_argument("--mock", choices=SCENARIOS)
    g.add_argument("--live", action="store_true")
    r.add_argument("-o", "--output", type=Path, required=True)
    sub.add_parser("fetch")
    args = p.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    if args.cmd == "serve":
        serve_main()
        return 0
    cfg = load_config()
    now = datetime.now(cfg.location.tz)
    if args.cmd == "render":
        if args.mock:
            model = build_mock_model(now, cfg.location.latitude, cfg.location.longitude, cfg.location.name, args.mock)
        else:
            # Do not write var/cache from the CLI: the running service owns it.
            sources = asyncio.run(_fetch_all(cfg, use_cache=False))
            model = build_live_model(cfg, sources, datetime.now(cfg.location.tz))
        png, secs = render_png(model)
        args.output.write_bytes(png)
        print(f"wrote {args.output} ({len(png)} bytes, {secs*1000:.0f} ms, {'MOCK' if model.mock else 'LIVE'})")
        return 0
    if args.cmd == "fetch":
        sources = asyncio.run(_fetch_all(cfg, use_cache=False))
        out = {n: {"status": s.status(), "data": s.state.data} for n, s in sources.items()}
        json.dump(out, sys.stdout, indent=2, default=str)
        print()
        return 0 if all(s.state.data is not None for s in sources.values()) else 1
    return 2


if __name__ == "__main__":
    sys.exit(main())
