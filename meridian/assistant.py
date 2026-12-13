"""Background worker for signal stories: writes the "why it matters" line
(local Ollama) and sends at most one phone alert per story (Telegram).

One story at a time: a small model on a CPU can only do one line at a time.
Stories that may alert go first, so an alert never waits behind a queue of
lines. Neither part is required: if Ollama is down the alert goes without a
line; without Telegram settings only the line is written. Every failure is
logged and shown in the footer, and the worker itself never stops.
"""

from __future__ import annotations

import asyncio
import itertools
import logging
from datetime import datetime, timedelta

import httpx

from .alerts import AlertError, TelegramCreds, format_message, in_quiet_hours, send_telegram
from .config import SourceConfig
from .db import Database, StoryView
from .scoring import ScoringConfig
from .timeutil import utcnow
from .why import AlertConfig, WhyConfig, WhyError, write_line

log = logging.getLogger("meridian.assistant")

TELEGRAM_SOURCE = SourceConfig(id="telegram", outlet="Telegram", kind="alerts", tier="other",
                               url="https://api.telegram.org")
WHY_RETRY = timedelta(minutes=2)  # after Ollama failed, don't ask again sooner
SWEEP_SECONDS = 300  # look for stories still missing a line or an alert this often
ALERT_FIRST, LINE_ONLY = 0, 1  # queue priorities


def ollama_source(cfg: WhyConfig) -> SourceConfig:
    return SourceConfig(id="ollama", outlet="Ollama", kind="llm", tier="other", url=cfg.url)


class Assistant:
    def __init__(self, db: Database, scoring: ScoringConfig, why_cfg: WhyConfig,
                 alert_cfg: AlertConfig, creds: TelegramCreds | None, instruments, publish,
                 publish_status=None):
        self.db = db
        self.scoring = scoring
        self.why_cfg = why_cfg
        self.alert_cfg = alert_cfg
        self.creds = creds
        instruments = list(instruments)
        self.names = {i.id: i.name for i in instruments}
        self.publish = publish  # story id -> None: send the updated row to the page
        self.publish_status = publish_status or (lambda: None)  # refresh the footer
        self.queue: asyncio.PriorityQueue[tuple[int, int, int]] = asyncio.PriorityQueue()
        self._order = itertools.count()
        self._pending: set[int] = set()
        self._why_retry_at: datetime | None = None
        self._last_sweep: datetime | None = None
        self.clock = utcnow  # replaceable in tests

    @property
    def alerts_on(self) -> bool:
        return self.creds is not None and self.alert_cfg.enabled

    def enqueue(self, story_id: int) -> None:
        if story_id in self._pending:
            return
        score = self.db.story_score(story_id)
        prio = ALERT_FIRST if self.alerts_on and score is not None and score >= self.scoring.alert else LINE_ONLY
        self._pending.add(story_id)
        self.queue.put_nowait((prio, next(self._order), story_id))

    def is_signal(self, v: StoryView, now: datetime) -> bool:
        return (v.score is not None and v.score >= self.scoring.threshold
                and v.first_seen >= now - timedelta(hours=self.scoring.feed_hours))

    def sweep(self, now: datetime) -> int:
        """Queue signal stories still without a line (e.g. Ollama was down) and
        fresh alert-level stories not alerted yet (e.g. after a network drop)."""
        self._last_sweep = now
        since = now - timedelta(hours=self.scoring.feed_hours)
        fresh = now - timedelta(minutes=self.alert_cfg.max_age_minutes)
        n = 0
        for v in self.db.recent_stories(min_score=self.scoring.threshold, since=since):
            wants_alert = (self.alerts_on and v.alert_status is None
                           and v.score >= self.scoring.alert and v.first_seen >= fresh)
            if v.why_status is None or wants_alert:
                self.enqueue(v.id)
                n += 1
        return n

    def _safe_sweep(self, now: datetime) -> None:
        try:
            self.sweep(now)
        except Exception:  # noqa: BLE001 - the worker must keep running
            log.exception("assistant sweep failed")

    async def run(self, client: httpx.AsyncClient) -> None:
        self._safe_sweep(self.clock())  # at start: stories left from before a restart
        while True:
            try:
                _, _, sid = await asyncio.wait_for(self.queue.get(), timeout=SWEEP_SECONDS)
            except asyncio.TimeoutError:
                self._safe_sweep(self.clock())
                continue
            self._pending.discard(sid)
            try:
                await self.handle(client, sid, self.clock())
            except Exception:  # noqa: BLE001 - one bad story must not stop the worker
                log.exception("assistant failed on story %s", sid)
            now = self.clock()
            if self._last_sweep is None or now - self._last_sweep >= timedelta(seconds=SWEEP_SECONDS):
                self._safe_sweep(now)  # also on busy days, when the queue is never idle

    async def handle(self, client: httpx.AsyncClient, sid: int, now: datetime) -> None:
        v = self.db.get_story(sid)
        if v is None or not self.is_signal(v, now):
            return
        if v.why_status is None:
            await self._write_why(client, v, now)
            v = self.db.get_story(sid) or v
            now = max(now, self.clock())  # the model may have taken a while: use the time now
        if self.alerts_on and v.alert_status is None and v.score >= self.scoring.alert:
            await self._alert(client, v, now)

    async def _write_why(self, client: httpx.AsyncClient, v: StoryView, now: datetime) -> None:
        if self._why_retry_at is not None and now < self._why_retry_at:
            return  # Ollama failed a moment ago; the sweep tries again later
        tags = [(t.id, self.names.get(t.id, t.id)) for t in v.tags]
        if not tags:
            self.db.set_why(v.id, None, "skipped: no tagged instruments")
            return
        titles = [v.title] + [h.title for h in v.headlines if h.title != v.title]
        try:
            result = await write_line(client, self.why_cfg, titles, tags)
        except WhyError as exc:
            log.warning("why line unavailable: %s", exc)
            self.db.record_failure("ollama", now, str(exc))
            self._why_retry_at = now + WHY_RETRY
            self.publish_status()
            return
        self._why_retry_at = None
        self.db.record_success("ollama", now, None, None, None, None)
        self.db.set_why(v.id, result.text, result.status, result.moves)
        if result.text is None:
            log.info("why line for story %s %s", v.id, result.status)
            self.publish_status()
            return
        self.publish(v.id)

    async def _alert(self, client: httpx.AsyncClient, v: StoryView, now: datetime) -> None:
        if not any(t.tier == "focus" for t in v.tags):
            return  # only focus instruments alert (a focus tag may still come later)
        if now - v.first_seen > timedelta(minutes=self.alert_cfg.max_age_minutes):
            self.db.claim_alert(v.id, "stale")
            return
        if in_quiet_hours(now, self.alert_cfg.quiet_start, self.alert_cfg.quiet_end):
            self.db.claim_alert(v.id, "quiet")
            return
        if not self.db.claim_alert(v.id, "sending"):
            return
        assert self.creds is not None
        # sent before the market check: directions are labelled as the textbook reaction
        text = format_message(v.score, [t.id for t in v.tags], v.title, v.url, v.why_line,
                              textbook=bool(v.why_moves))
        try:
            await send_telegram(client, self.creds, text)
        except AlertError as exc:
            if exc.retry:  # certainly not delivered: the next sweep tries again
                log.warning("alert for story %s not sent, will retry: %s", v.id, exc)
                self.db.release_alert(v.id)
            else:  # may or may not have arrived: never risk sending it twice
                log.warning("alert for story %s not sent: %s", v.id, exc)
                self.db.set_alert_status(v.id, f"failed: {exc}")
            self.db.record_failure(TELEGRAM_SOURCE.id, now, str(exc))
            self.publish_status()
            return
        log.info("alert sent for story %s", v.id)
        self.db.set_alert_status(v.id, "sent")
        self.db.record_success(TELEGRAM_SOURCE.id, now, 1, None, None, None)
        self.publish_status()
