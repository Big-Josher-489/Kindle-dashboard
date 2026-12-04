"""Publisher RSS feed: one headline plus the feed's own description.

Only the title/description/pubDate supplied in the official feed are used. No
article pages are fetched, nothing is summarised or rewritten (only HTML tags are
stripped and whitespace normalised).
"""

from __future__ import annotations

import email.utils
import html
import re
from typing import Any

import httpx
from defusedxml import ElementTree as ET

from ..config import Config
from .base import RateLimited, Source, USER_AGENT, parse_retry_after

_TAG = re.compile(r"<[^>]+>")
_WS = re.compile(r"\s+")


def clean_text(s: str | None) -> str:
    if not s:
        return ""
    s = _TAG.sub(" ", s)
    s = html.unescape(s)
    return _WS.sub(" ", s).strip()


def parse_rss(xml_bytes: bytes) -> list[dict[str, Any]]:
    root = ET.fromstring(xml_bytes)
    items = []
    # RSS 2.0
    for it in root.iter("item"):
        title = clean_text(it.findtext("title"))
        if not title:
            continue
        pub = it.findtext("pubDate")
        ts = None
        if pub:
            try:
                ts = email.utils.parsedate_to_datetime(pub.strip()).timestamp()
            except (TypeError, ValueError):
                ts = None
        items.append(
            {
                "title": title,
                "description": clean_text(it.findtext("description")),
                "link": (it.findtext("link") or "").strip(),
                "guid": (it.findtext("guid") or it.findtext("link") or title).strip(),
                "published": ts,
            }
        )
    if items:
        return items
    # Atom fallback
    ns = {"a": "http://www.w3.org/2005/Atom"}
    for e in root.findall("a:entry", ns):
        title = clean_text(e.findtext("a:title", namespaces=ns))
        if not title:
            continue
        upd = e.findtext("a:published", namespaces=ns) or e.findtext("a:updated", namespaces=ns)
        ts = None
        if upd:
            from datetime import datetime

            try:
                ts = datetime.fromisoformat(upd.strip().replace("Z", "+00:00")).timestamp()
            except ValueError:
                ts = None
        link_el = e.find("a:link", ns)
        items.append(
            {
                "title": title,
                "description": clean_text(e.findtext("a:summary", namespaces=ns)),
                "link": link_el.get("href", "") if link_el is not None else "",
                "guid": (e.findtext("a:id", namespaces=ns) or title).strip(),
                "published": ts,
            }
        )
    return items


class NewsSource(Source):
    name = "news"
    min_retry_seconds = 60.0

    def __init__(self, cfg: Config, cache_dir=None):
        self.cfg = cfg
        super().__init__(cache_dir)
        self._etag: str | None = None
        self._last_modified: str | None = None

    @property
    def interval(self) -> float:
        return float(self.cfg.news.refresh_seconds)

    async def _fetch(self, client: httpx.AsyncClient) -> dict[str, Any]:
        headers = {"User-Agent": USER_AGENT, "Accept": "application/rss+xml, application/xml;q=0.9, */*;q=0.5"}
        if self.state.data is not None:
            if self._etag:
                headers["If-None-Match"] = self._etag
            if self._last_modified:
                headers["If-Modified-Since"] = self._last_modified
        r = await client.get(self.cfg.news.feed_url, headers=headers, follow_redirects=True)
        if r.status_code == 429 or r.status_code == 503 and "Retry-After" in r.headers:
            raise RateLimited(parse_retry_after(r.headers))
        if r.status_code == 304 and self.state.data is not None:
            return self.state.data  # unchanged: keep current story, refresh timestamp
        r.raise_for_status()
        self._etag = r.headers.get("ETag")
        self._last_modified = r.headers.get("Last-Modified")
        items = parse_rss(r.content)
        if not items:
            raise ValueError("feed contained no items")
        # The feed's first item is the publisher's own top story. The story only
        # changes when the feed is re-fetched (every refresh_seconds), never per image.
        top = items[0]
        return {
            "publisher": self.cfg.news.publisher,
            "section": self.cfg.news.section,
            "story": top,
            "item_count": len(items),
        }
