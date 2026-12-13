"""Price-reaction check: once a minute, for recent stories that could still
reach the signal threshold, fetch 1-minute bars for their tagged instruments
and store how much each moved after the story, compared with its usual move.

Only what is needed is fetched: stories that can't reach the threshold even
with the biggest possible reaction are skipped, and each ticker is fetched at
most once per run. A failed fetch is logged and shown in the status footer;
no price is ever guessed.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta

import httpx

from .config import SourceConfig
from .db import Database, StoryView
from .prices import Bars, PriceError, fetch_bars, reaction_detail, reaction_ticker
from .scoring import ScoringConfig

log = logging.getLogger("meridian.reactions")

SOURCE = SourceConfig(id="prices_yahoo", outlet="Yahoo", kind="prices", tier="other",
                      url="https://query1.finance.yahoo.com/v8/finance/chart/")
SETTLE = timedelta(minutes=1)  # wait for the bar at t0 + window to close
LOOKBACK = timedelta(minutes=30)  # after the last window: give up (market closed, no data)
MAX_TICKERS = 12  # fetched per run, at most
QUIET = timedelta(minutes=15)  # newest bar older than this: market closed, ask again later


class ReactionTracker:
    def __init__(self, db: Database, scoring: ScoringConfig, instruments, rescore):
        self.db = db
        self.cfg = scoring
        self.rescore = rescore  # story id -> new score (the pipeline's rescore)
        self.tickers = {i.id: t for i in instruments if (t := reaction_ticker(i))}
        self._quiet_until: dict[str, datetime] = {}

    def can_reach_threshold(self, v: StoryView) -> bool:
        if v.score is None:
            return True
        now_reaction = (v.parts or {}).get("reaction", 0.0)
        headroom = self.cfg.weights["reaction"] * (1.0 - now_reaction) * 100
        return v.score + headroom >= self.cfg.threshold

    def due(self, now: datetime) -> list[tuple[StoryView, str, int]]:
        """(story, instrument id, minutes) still to measure, oldest story first."""
        last = max(self.cfg.reaction_windows)
        out = []
        for v in self.db.stories_since(now - timedelta(minutes=last) - SETTLE - LOOKBACK):
            if not self.can_reach_threshold(v):
                continue
            have = self.db.story_reactions(v.id)
            for t in v.tags:
                if t.id not in self.tickers:
                    continue
                for m in self.cfg.reaction_windows:
                    if m not in have.get(t.id, {}) and v.first_seen + timedelta(minutes=m) + SETTLE <= now:
                        out.append((v, t.id, m))
        return out

    async def run_once(self, client: httpx.AsyncClient, now: datetime) -> set[int]:
        """Measure what is due; returns the ids of stories re-scored."""
        todo = self.due(now)
        if not todo:
            return set()
        wanted: list[str] = []
        for _, iid, _ in todo:
            tk = self.tickers[iid]
            if tk not in wanted:
                wanted.append(tk)
        bars: dict[str, Bars] = {}
        errors: list[str] = []
        wanted = [tk for tk in wanted if self._quiet_until.get(tk, now) <= now]
        for tk in wanted[:MAX_TICKERS]:
            try:
                bars[tk] = await fetch_bars(client, tk)
            except PriceError as exc:
                errors.append(str(exc))
                log.warning("prices unavailable: %s", exc)
                self._quiet_until[tk] = now + QUIET  # don't hammer a failing ticker
                continue
            if now - bars[tk][-1][0] > QUIET:
                self._quiet_until[tk] = now + QUIET
        if not bars and not errors:
            return set()
        if errors:  # shown in the footer, even if other tickers worked
            ok = f" ({len(bars)} other ticker(s) OK)" if bars else ""
            self.db.record_failure(SOURCE.id, now, "; ".join(errors) + ok)
        else:
            self.db.record_success(SOURCE.id, now, len(bars), None, None, None)

        def measure():  # medians over thousands of bars: keep it off the event loop
            out = []
            for v, iid, m in todo:
                b = bars.get(self.tickers[iid])
                if b:
                    out += [(v.id, iid, w) for w in reaction_detail(b, v.first_seen, (m,))]
            return out
        changed: set[int] = set()
        for sid, iid, w in await asyncio.to_thread(measure):
            self.db.add_reaction(sid, iid, w.minutes, w.base, w.after, w.ratio)
            changed.add(sid)
        for sid in changed:  # in a thread: the pipeline may be busy filing headlines
            await asyncio.to_thread(self.rescore, sid)
        return changed
