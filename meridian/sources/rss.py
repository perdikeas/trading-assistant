"""Generic RSS/Atom adapter (FT, CNBC, FinancialJuice, central banks)."""

from __future__ import annotations

from datetime import datetime

import feedparser
import httpx

from ..clean import clean_text, safe_url
from ..config import SourceConfig
from ..models import RawHeadline
from ..timeutil import from_struct_time
from .base import FetchResult, SourceError, parse_max_age

MAX_BYTES = 5_000_000


def parse_feed(source_id: str, body: bytes, now: datetime) -> list[RawHeadline]:
    parsed = feedparser.parse(body)
    if parsed.bozo and not parsed.entries:
        raise SourceError("feed could not be parsed")
    items = []
    for e in parsed.entries:
        title = clean_text(e.get("title"), limit=400)
        url = safe_url(e.get("link"))
        if not title or not url:
            continue
        published = from_struct_time(e.get("published_parsed") or e.get("updated_parsed"))
        items.append(RawHeadline(
            source=source_id, title=title, url=url, published=published,
            fetched=now, summary=clean_text(e.get("summary"), limit=600),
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
    resp = await client.get(cfg.url, headers=headers)
    max_age = parse_max_age(resp.headers.get("cache-control"))
    if resp.status_code == 304:
        return FetchResult(not_modified=True, max_age=max_age)
    resp.raise_for_status()
    if len(resp.content) > MAX_BYTES:
        raise SourceError("response too large")
    return FetchResult(
        items=parse_feed(cfg.id, resp.content, now),
        etag=resp.headers.get("etag"),
        last_modified=resp.headers.get("last-modified"),
        max_age=max_age,
    )
