"""Common adapter plumbing: conditional GET, cache headers, safe errors."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime
from email.utils import parsedate_to_datetime

import httpx

from ..config import SourceConfig
from ..models import RawHeadline


class SourceError(Exception):
    """A failure with a message that is safe to store and show (no secrets).
    retry_after: seconds the server asked us to wait, if it said so."""

    def __init__(self, message: str, retry_after: int | None = None):
        super().__init__(message)
        self.retry_after = retry_after


@dataclass
class FetchResult:
    items: list[RawHeadline] = field(default_factory=list)
    not_modified: bool = False
    etag: str | None = None
    last_modified: str | None = None
    max_age: int | None = None  # seconds, from Cache-Control


_MAX_AGE = re.compile(r"max-age=(\d+)")


def parse_max_age(cache_control: str | None) -> int | None:
    if not cache_control:
        return None
    if "no-store" in cache_control or "no-cache" in cache_control:
        return None
    m = _MAX_AGE.search(cache_control)
    return int(m.group(1)) if m else None


def parse_retry_after(value: str | None, now: datetime) -> int | None:
    """Retry-After is either a number of seconds or an HTTP date."""
    if not value or not value.strip():
        return None
    value = value.strip()
    if value.isascii() and value.isdigit():
        return int(value)
    if not value.isascii():
        return None
    try:
        when = parsedate_to_datetime(value)
    except (TypeError, ValueError, IndexError):
        return None
    if when.tzinfo is None:
        return None
    return max(0, int((when - now).total_seconds()))


def http_error(resp: httpx.Response, now: datetime) -> SourceError:
    return SourceError(f"HTTP {resp.status_code}",
                       retry_after=parse_retry_after(resp.headers.get("retry-after"), now))


def describe_error(exc: Exception) -> str:
    """Turn an exception into a short message that never contains URLs,
    query strings or headers (where keys could hide)."""
    if isinstance(exc, SourceError):
        return str(exc)
    if isinstance(exc, httpx.HTTPStatusError):
        return f"HTTP {exc.response.status_code}"
    if isinstance(exc, httpx.TimeoutException):
        return "timeout"
    if isinstance(exc, httpx.ConnectError):
        return "connection failed"
    return type(exc).__name__


async def fetch_source(client: httpx.AsyncClient, cfg: SourceConfig,
                       etag: str | None, last_modified: str | None,
                       now: datetime, secrets: dict[str, str]) -> FetchResult:
    from . import finnhub, rss  # local import avoids cycles

    if cfg.kind == "rss":
        return await rss.fetch(client, cfg, etag, last_modified, now)
    if cfg.kind == "finnhub":
        return await finnhub.fetch(client, cfg, now, secrets.get("finnhub", ""))
    raise SourceError(f"unknown source kind '{cfg.kind}'")
