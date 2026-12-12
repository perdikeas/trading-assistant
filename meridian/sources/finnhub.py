"""Finnhub market news (free plan). The key is sent as a header, never in the
URL, so it cannot leak through logs or error messages."""

from __future__ import annotations

from datetime import datetime

import httpx

from ..clean import clean_text, safe_url
from ..config import SourceConfig
from ..models import RawHeadline
from ..timeutil import from_unix
from .base import FetchResult, SourceError

API = "https://finnhub.io/api/v1/news"


def parse_news(source_id: str, data: object, now: datetime) -> list[RawHeadline]:
    if not isinstance(data, list):
        raise SourceError("unexpected response shape")
    items = []
    for row in data:
        if not isinstance(row, dict):
            continue
        title = clean_text(row.get("headline"), limit=400)
        url = safe_url(row.get("url"))
        if not title or not url:
            continue
        items.append(RawHeadline(
            source=source_id, title=title, url=url,
            published=from_unix(row.get("datetime")), fetched=now,
            summary=clean_text(row.get("summary"), limit=600),
        ))
    return items


async def fetch(client: httpx.AsyncClient, cfg: SourceConfig, now: datetime,
                api_key: str) -> FetchResult:
    if not api_key:
        raise SourceError("FINNHUB_API_KEY not set in .env")
    resp = await client.get(API, params={"category": cfg.category or "general"},
                            headers={"X-Finnhub-Token": api_key})
    if resp.status_code in (401, 403):
        raise SourceError(f"HTTP {resp.status_code} (check the API key)")
    if resp.status_code == 429:
        raise SourceError("HTTP 429 rate limited")
    resp.raise_for_status()
    try:
        data = resp.json()
    except ValueError as exc:
        raise SourceError("invalid JSON") from exc
    return FetchResult(items=parse_news(cfg.id, data, now))
