"""Polls each source on its own schedule. A failing source never affects the
others: every error is caught, recorded and shown in the status footer."""

from __future__ import annotations

import asyncio
import logging
from datetime import timedelta

import httpx
from apscheduler.schedulers.asyncio import AsyncIOScheduler

from .broadcast import Broadcaster
from .config import Settings, SourceConfig
from .db import Database, StoredHeadline
from .sources import fetch_source
from .sources.base import SourceError, describe_error
from .timeutil import fmt_zurich, to_iso, utcnow

log = logging.getLogger("meridian.poller")

MAX_CACHE_WAIT = 600  # never let a long max-age silence a feed for more than 10 min
MAX_BACKOFF = 1800  # a failing source is retried at least every 30 min
STOP_TIMEOUT = 5.0  # seconds to wait for running polls at shutdown


def backoff_seconds(interval: int, failures: int, retry_after: int | None) -> int:
    """Wait after a failure: the server's Retry-After if given, otherwise
    exponential (2x, 4x, 8x ... the interval from the 2nd failure in a row)."""
    if retry_after is not None:
        wait = retry_after
    elif failures >= 2:
        wait = interval * 2 ** min(failures - 1, 16)
    else:
        wait = 0
    return min(wait, MAX_BACKOFF)


def headline_event(h: StoredHeadline) -> dict:
    return {
        "type": "headline", "id": h.id, "outlet": h.outlet, "title": h.title,
        "url": h.url, "time": fmt_zurich(h.seen), "time_utc": to_iso(h.seen),
    }


def status_event(db: Database) -> dict:
    return {"type": "status", "sources": [
        {"id": s.id, "outlet": s.outlet, "ok": s.ok, "error": s.last_error,
         "last_success": fmt_zurich(s.last_success), "failures": s.consecutive_failures}
        for s in db.source_statuses()
    ]}


class Poller:
    def __init__(self, settings: Settings, db: Database, bus: Broadcaster):
        self.settings = settings
        self.db = db
        self.bus = bus
        self.scheduler = AsyncIOScheduler(timezone="UTC")
        self.client: httpx.AsyncClient | None = None
        self._running: set[asyncio.Task] = set()

    async def poll(self, cfg: SourceConfig) -> None:
        task = asyncio.current_task()
        assert task is not None
        self._running.add(task)
        try:
            await self._poll(cfg)
        finally:
            self._running.discard(task)

    async def _poll(self, cfg: SourceConfig) -> None:
        now = utcnow()
        etag, last_mod, next_allowed = self.db.get_cache_headers(cfg.id)
        if next_allowed and now < next_allowed:
            return  # respecting Cache-Control max-age, Retry-After or backoff
        try:
            assert self.client is not None
            result = await fetch_source(
                self.client, cfg, etag, last_mod, now,
                {"finnhub": self.settings.finnhub_api_key},
            )
        except Exception as exc:  # noqa: BLE001 - isolate every source
            msg = describe_error(exc)
            log.warning("source %s failed: %s", cfg.id, msg)
            failures = self.db.record_failure(cfg.id, now, msg)
            retry_after = exc.retry_after if isinstance(exc, SourceError) else None
            wait = backoff_seconds(cfg.interval, failures, retry_after)
            self.db.set_next_allowed(cfg.id, now + timedelta(seconds=wait) if wait else None)
            self.bus.publish(status_event(self.db))
            return

        wait = min(result.max_age or 0, MAX_CACHE_WAIT)
        next_ok = now + timedelta(seconds=wait) if wait > cfg.interval else None
        new = [] if result.not_modified else self.db.insert_headlines(cfg.outlet, result.items)
        self.db.record_success(
            cfg.id, now, None if result.not_modified else len(result.items),
            result.etag, result.last_modified, next_ok,
        )
        if new:
            log.info("source %s: %d new", cfg.id, len(new))
            for h in sorted(new, key=lambda h: h.seen):
                self.bus.publish(headline_event(h))
        self.bus.publish(status_event(self.db))

    async def start(self) -> None:
        self.client = httpx.AsyncClient(
            timeout=httpx.Timeout(20.0),
            follow_redirects=True,
            headers={"User-Agent": self.settings.user_agent},
        )
        start = utcnow()
        for i, cfg in enumerate(self.settings.sources):
            self.scheduler.add_job(
                self.poll, "interval", args=[cfg], seconds=cfg.interval,
                id=cfg.id, max_instances=1, coalesce=True,
                next_run_time=start + timedelta(seconds=1 + i),  # stagger
            )
        self.scheduler.start()

    async def stop(self) -> None:
        if self.scheduler.running:
            self.scheduler.shutdown(wait=False)
        # Let running polls finish before the client and database close;
        # cancel any that take too long (nothing is written after a cancel).
        running = set(self._running)
        if running:
            _, pending = await asyncio.wait(running, timeout=STOP_TIMEOUT)
            for t in pending:
                t.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
        if self.client:
            await self.client.aclose()
