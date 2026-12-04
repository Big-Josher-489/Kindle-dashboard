"""Generic cached, rate-limit-aware data source.

Each source is fetched on its own schedule, independently of image requests.
The last *valid* result is kept in memory and persisted to var/cache/<name>.json
together with its original fetch time, so a server restart never makes old data
look fresh and never shows mock data.
"""

from __future__ import annotations

import email.utils
import json
import logging
import random
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

log = logging.getLogger(__name__)

# Some providers (OSM tiles, Nominatim, planespotters) require a contact URL/e-mail in the
# User-Agent. Set KD_CONTACT in the environment (.env) - see HANDOFF.md.
import os as _os

USER_AGENT = "kindle-dashboard/1.1 (self-hosted e-ink dashboard" + (
    f"; +{_os.environ['KD_CONTACT']}" if _os.environ.get("KD_CONTACT") else "") + ")"


class RateLimited(Exception):
    """Raised by a source when the upstream signalled a rate limit."""

    def __init__(self, retry_after: float | None, message: str = "rate limited"):
        super().__init__(message)
        self.retry_after = retry_after


def parse_retry_after(headers: httpx.Headers, now: float | None = None) -> float | None:
    """Seconds to wait according to Retry-After / OpenSky / RateLimit-Reset headers."""
    now = time.time() if now is None else now
    for key in ("X-Rate-Limit-Retry-After-Seconds", "Retry-After"):
        value = headers.get(key)
        if not value:
            continue
        value = value.strip()
        try:
            return max(0.0, float(value))
        except ValueError:
            pass
        try:  # HTTP-date form of Retry-After
            dt = email.utils.parsedate_to_datetime(value)
            return max(0.0, dt.timestamp() - now)
        except (TypeError, ValueError):
            continue
    reset = headers.get("X-RateLimit-Reset")  # Open-Meteo: epoch seconds
    if reset:
        try:
            return max(0.0, float(reset) - now)
        except ValueError:
            pass
    return None


@dataclass
class SourceState:
    data: dict[str, Any] | None = None
    fetched_at: float | None = None       # epoch seconds of the last successful fetch
    last_attempt: float | None = None
    last_error: str | None = None
    consecutive_failures: int = 0
    next_due: float = 0.0
    extra: dict[str, Any] = field(default_factory=dict)

    def age(self, now: float | None = None) -> float | None:
        if self.fetched_at is None:
            return None
        return (time.time() if now is None else now) - self.fetched_at


class Source:
    """Subclasses implement `async _fetch(client) -> dict` and set name/interval."""

    name: str = "source"
    #: Lower bound for any retry delay (protects quotas).
    min_retry_seconds: float = 30.0

    def __init__(self, cache_dir: Path | None = None):
        self.state = SourceState()
        self.cache_path = (cache_dir / f"{self.name}.json") if cache_dir else None
        self._load_cache()

    # --- to override -----------------------------------------------------------------
    @property
    def interval(self) -> float:
        raise NotImplementedError

    async def _fetch(self, client: httpx.AsyncClient) -> dict[str, Any]:
        raise NotImplementedError

    # --- scheduling ------------------------------------------------------------------
    def is_due(self, now: float | None = None) -> bool:
        return (time.time() if now is None else now) >= self.state.next_due

    def backoff_delay(self, failures: int) -> float:
        """Exponential backoff with jitter, capped at the normal interval."""
        base = self.min_retry_seconds * (2 ** max(0, failures - 1))
        delay = min(max(self.interval, self.min_retry_seconds), base)
        return delay * random.uniform(0.9, 1.1)

    async def refresh(self, client: httpx.AsyncClient, now: float | None = None) -> bool:
        now = time.time() if now is None else now
        self.state.last_attempt = now
        try:
            data = await self._fetch(client)
        except RateLimited as exc:
            self.state.consecutive_failures += 1
            wait = exc.retry_after if exc.retry_after is not None else self.backoff_delay(
                self.state.consecutive_failures
            )
            wait = max(wait, self.min_retry_seconds)
            self.state.last_error = f"rate limited; retry in {int(wait)} s"
            self.state.next_due = now + wait
            log.warning("%s: %s", self.name, self.state.last_error)
            return False
        except Exception as exc:  # noqa: BLE001 - any upstream failure keeps last good data
            self.state.consecutive_failures += 1
            delay = self.backoff_delay(self.state.consecutive_failures)
            self.state.last_error = f"{type(exc).__name__}: {exc}"[:300]
            self.state.next_due = now + delay
            log.warning("%s: fetch failed (%s); retry in %.0f s", self.name, self.state.last_error, delay)
            return False

        self.state.data = data
        self.state.fetched_at = now
        self.state.last_error = None
        self.state.consecutive_failures = 0
        self.state.next_due = now + self.interval
        self._save_cache()
        log.info("%s: refreshed", self.name)
        return True

    # --- persistence ----------------------------------------------------------------
    def _load_cache(self) -> None:
        if not self.cache_path or not self.cache_path.is_file():
            return
        try:
            blob = json.loads(self.cache_path.read_text(encoding="utf-8"))
            if blob.get("schema") != 1 or blob.get("mock"):
                return
            self.state.data = blob["data"]
            self.state.fetched_at = float(blob["fetched_at"])
            # Due immediately if the cached copy is older than one interval.
            self.state.next_due = self.state.fetched_at + self.interval
        except Exception as exc:  # noqa: BLE001
            log.warning("%s: ignoring unreadable cache (%s)", self.name, exc)

    def _save_cache(self) -> None:
        if not self.cache_path:
            return
        self.cache_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.cache_path.with_suffix(".json.tmp")
        tmp.write_text(
            json.dumps({"schema": 1, "fetched_at": self.state.fetched_at, "data": self.state.data}),
            encoding="utf-8",
        )
        tmp.replace(self.cache_path)

    def status(self, now: float | None = None) -> dict[str, Any]:
        now = time.time() if now is None else now
        s = self.state
        return {
            "has_data": s.data is not None,
            "fetched_at": s.fetched_at,
            "age_seconds": None if s.fetched_at is None else round(now - s.fetched_at, 1),
            "last_attempt": s.last_attempt,
            "last_error": s.last_error,
            "consecutive_failures": s.consecutive_failures,
            "next_due_in_seconds": round(s.next_due - now, 1),
            "interval_seconds": self.interval,
            **s.extra,
        }
