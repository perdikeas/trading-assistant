"""Turns stored headlines into stories: match, store, tag, score."""

from __future__ import annotations

import threading
from datetime import timedelta

import numpy as np

from .db import Database, StoredHeadline
from .scoring import ScoringConfig, StoryFacts, novelty_from_similarity, score
from .stories import Candidate, IdfStats, MatchConfig, StoryMatcher, adds_news
from .tagging import Embedder, Instrument, Tagger
from .timeutil import utcnow
from .text import numbers_conflict, strip_attribution, tokens


BACKLOG_LIMIT = 500  # unfiled headlines picked up per run
RESCORE_AT_START = timedelta(days=7)  # so edits to scoring.yaml apply to recent stories


class Pipeline:
    def __init__(self, db: Database, embedder: Embedder, instruments: list[Instrument],
                 cfg: MatchConfig, scoring: ScoringConfig | None = None):
        self.db = db
        self.scoring = scoring or ScoringConfig()
        self.embedder = embedder
        self.cfg = cfg
        self.idf = IdfStats()
        self.matcher = StoryMatcher(cfg, self.idf)
        self.tagger = Tagger(instruments, embedder, cfg.tag_embed_threshold, cfg.tag_embed_max)
        self.candidates: list[Candidate] = []
        self._lock = threading.Lock()
        self.instruments = {i.id: i for i in instruments}
        self._scores: dict[int, int] = {}  # latest score per story, for novelty
        db.set_instruments(instruments)

    @property
    def _keep(self) -> timedelta:
        return timedelta(hours=2 * self.cfg.window_hours)

    def warm(self) -> set[int]:
        """Load word statistics and recent stories, then file any headlines
        stored without a story (first run, or after a crash)."""
        self.db.drop_empty_stories()
        with self._lock:
            for title in self.db.assigned_titles():
                self.idf.add(tokens(title))
            latest = self.db.latest_assigned_seen()
            if latest is not None:
                # vectors from a different model (e.g. the fallback embedder) can't be compared
                dim = self.embedder.encode(["dimension probe"]).shape[1]
                for sid, title, blob, seen in self.db.story_members_since(latest - self._keep):
                    vec = np.frombuffer(blob, dtype=np.float32)
                    if vec.shape[0] == dim:
                        self.candidates.append(Candidate(sid, title, vec, seen))
        changed = self.process(self.db.unassigned_headlines())
        with self._lock:
            # stored before scoring existed, or recent ones (scoring.yaml may have changed)
            recent = [v.id for v in self.db.stories_since(utcnow() - RESCORE_AT_START)]
            for sid in sorted(set(self.db.unscored_story_ids()) | set(recent)):
                self._rescore(sid)
        return changed

    def _novelty(self, title: str, vector: np.ndarray, seen) -> float:
        """How new a story is: low when it is close to a recent story already
        shown in the signal feed that it did not merge with (a rehash), 1 when
        nothing shown is similar. Previews and other unshown stories don't
        count, and neither does a story stating a different figure (that is
        new information, e.g. the release after the forecast)."""
        window = timedelta(hours=self.cfg.window_hours)
        sims = [float(np.dot(vector, c.vector)) for c in self.candidates
                if abs(seen - c.seen) <= window
                and self._scores.get(c.story_id, 0) >= self.scoring.threshold
                and not numbers_conflict(title, c.title)]
        return novelty_from_similarity(self.scoring, max(sims) if sims else None)

    def rescore(self, story_id: int) -> int | None:
        """Recompute and store a story's score (e.g. after a price reaction)."""
        with self._lock:
            return self._rescore(story_id)

    def _rescore(self, story_id: int) -> int | None:
        v = self.db.get_story(story_id)
        if v is None:
            return None
        tiers = self.db.source_tiers()
        facts = StoryFacts(
            titles=tuple(h.title for h in v.headlines),
            source_tiers=tuple(tiers.get(h.source_id, "other") for h in v.headlines),
            first_seen=v.first_seen,
            outlet_times=tuple((h.outlet, h.seen) for h in v.headlines),
            novelty=v.novelty,
            reactions=self.db.story_reactions(story_id),
        )
        s = score(self.scoring, facts)
        self.db.set_score(story_id, s.total, s.topic, s.parts)
        self._scores[story_id] = s.total
        return s.total

    def process(self, headlines: list[StoredHeadline]) -> set[int]:
        """Assign each headline to a story; returns the ids of stories changed.
        Headlines left without a story by an earlier failure are filed too."""
        with self._lock:
            known = {h.id for h in headlines}
            headlines = list(headlines) + [h for h in self.db.unassigned_headlines(BACKLOG_LIMIT)
                                           if h.id not in known]
            assigned = self.db.headline_story_ids([h.id for h in headlines])
            todo = sorted((h for h in headlines if assigned.get(h.id) is None),
                          key=lambda h: (h.seen, h.id))
            if not todo:
                return set()
            vectors = self.embedder.encode([strip_attribution(h.title) for h in todo])
            changed: set[int] = set()
            for h, v in zip(todo, vectors):
                toks = tokens(h.title)
                sid = self.matcher.best_match(h.title, v, h.seen, self.candidates)
                blob = v.astype(np.float32).tobytes()
                if sid is None:
                    sid = self.db.create_story(h, blob, self._novelty(h.title, v, h.seen))
                else:
                    # every headline the story already has, not only those still in memory
                    members = [Candidate(sid, t, vec, seen) for t, raw, seen in self.db.story_members(sid)
                               if (vec := np.frombuffer(raw, dtype=np.float32)).shape == v.shape]
                    self.db.assign(h.id, sid, h.seen, blob)
                    if adds_news(h.title, v, members, self.idf, self.cfg):
                        self.db.bump_story(sid, h.seen)  # new figure or development: back to the top
                self.db.add_story_tags(sid, self.tagger.tag(h.title, v))
                self.candidates.append(Candidate(sid, h.title, v, h.seen, toks))
                self.idf.add(toks)
                changed.add(sid)
            newest = max(c.seen for c in self.candidates)
            self.candidates = [c for c in self.candidates if c.seen >= newest - self._keep]
            for sid in changed:
                self._rescore(sid)
            return changed
