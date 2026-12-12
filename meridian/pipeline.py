"""Turns stored headlines into stories: match, store, tag."""

from __future__ import annotations

import threading
from datetime import timedelta

import numpy as np

from .db import Database, StoredHeadline
from .stories import Candidate, IdfStats, MatchConfig, StoryMatcher
from .tagging import Embedder, Instrument, Tagger
from .text import strip_attribution, tokens


BACKLOG_LIMIT = 500  # unfiled headlines picked up per run


class Pipeline:
    def __init__(self, db: Database, embedder: Embedder, instruments: list[Instrument],
                 cfg: MatchConfig):
        self.db = db
        self.embedder = embedder
        self.cfg = cfg
        self.idf = IdfStats()
        self.matcher = StoryMatcher(cfg, self.idf)
        self.tagger = Tagger(instruments, embedder, cfg.tag_embed_threshold, cfg.tag_embed_max)
        self.candidates: list[Candidate] = []
        self._lock = threading.Lock()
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
        return self.process(self.db.unassigned_headlines())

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
                    sid = self.db.create_story(h, blob)
                else:
                    self.db.assign(h.id, sid, h.seen, blob)
                self.db.add_story_tags(sid, self.tagger.tag(h.title, v))
                self.candidates.append(Candidate(sid, h.title, v, h.seen, toks))
                self.idf.add(toks)
                changed.add(sid)
            newest = max(c.seen for c in self.candidates)
            self.candidates = [c for c in self.candidates if c.seen >= newest - self._keep]
            return changed
