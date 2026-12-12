"""Generic RSS/Atom adapter (FT, CNBC, FinancialJuice, central banks)."""

from __future__ import annotations

import asyncio
from datetime import datetime

import feedparser
import httpx

from ..clean import clean_text, safe_url
from ..config import SourceConfig
from ..models import RawHeadline
from ..timeutil import from_struct_time
from .base import FetchResult, SourceError, http_error, parse_max_age

MAX_BYTES = 5_000_000
_HTML_TYPES = ("text/html", "application/xhtml+xml")


def _is_html(entry, field: str) -> bool:
    detail = entry.get(f"{field}_detail") or {}
    return detail.get("type", "text/html") in _HTML_TYPES


def parse_feed(source_id: str, body: bytes, now: datetime) -> list[RawHeadline]:
    parsed = feedparser.parse(body)
    if not parsed.get("version"):
        # e.g. an HTML challenge or login page served with status 200
        raise SourceError("not an RSS/Atom feed")
    if parsed.bozo and not parsed.entries:
        raise SourceError("feed could not be parsed")
    items = []
    for e in parsed.entries:
        title = clean_text(e.get("title"), limit=400, html=_is_html(e, "title"))
        url = safe_url(e.get("link"))
        if not title or not url:
            continue
        published = from_struct_time(e.get("published_parsed") or e.get("updated_parsed"))
        items.append(RawHeadline(
            source=source_id, title=title, url=url, published=published, fetched=now,
            summary=clean_text(e.get("summary"), limit=600, html=_is_html(e, "summary")),
        ))
    return items


async def fetch(client: httpx.AsyncClient, cfg: SourceConfig, etag: str | None,
                last_modified: str | None, now: datetime) -> FetchResult:
    if not cfg.url:
        raise SourceError("no url configured")
    headers = {}
    if etag:
        headers["If-None-Match"] = etag
    if last_modified:
        headers["If-Modified-Since"] = last_modified
    async with client.stream("GET", cfg.url, headers=headers) as resp:
        max_age = parse_max_age(resp.headers.get("cache-control"))
        if resp.status_code == 304:
            return FetchResult(not_modified=True, max_age=max_age)
        if resp.status_code >= 400:
            raise http_error(resp, now)
        resp.raise_for_status()  # anything else unexpected (e.g. an unfollowed 3xx)
        declared = resp.headers.get("content-length", "")
        if declared.isascii() and declared.isdigit() and int(declared) > MAX_BYTES:
            raise SourceError("response too large")
        body = bytearray()
        async for chunk in resp.aiter_bytes():
            body += chunk
            if len(body) > MAX_BYTES:
                raise SourceError("response too large")
        etag_out = resp.headers.get("etag")
        last_mod_out = resp.headers.get("last-modified")
    # feedparser is CPU-bound; keep it off the event loop.
    items = await asyncio.to_thread(parse_feed, cfg.id, bytes(body), now)
    return FetchResult(items=items, etag=etag_out, last_modified=last_mod_out, max_age=max_age)
