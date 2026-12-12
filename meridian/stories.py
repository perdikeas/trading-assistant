"""Decides whether a new headline belongs to an existing story.

Embedding similarity alone does not separate "same news, other wording" from
"related news" well for short headlines (see DECISIONS.md), so three signals
are combined: cosine similarity, word overlap weighted by rarity (IDF), and
shared rare "anchor" words. A number guard always wins: headlines that state
different values ("CPI 2.9%" vs "CPI 3.1%") are never merged.
"""

from __future__ import annotations

import dataclasses
import math
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np
import yaml

from .text import numbers_conflict, tokens


@dataclass(frozen=True)
class MatchConfig:
    window_hours: float = 12
    strong_cosine: float = 0.85
    combined_threshold: float = 0.55
    cos_weight: float = 0.5
    rare_idf: float = 5.0
    rare_min_shared: int = 2
    rare_min_cosine: float = 0.5
    model: str = "sentence-transformers/all-MiniLM-L6-v2"
    tag_embed_threshold: float = 0.45
    tag_embed_max: int = 2


def load_match_config(path: Path) -> MatchConfig:
    if not path.is_file():
        return MatchConfig()
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    known = {f.name for f in dataclasses.fields(MatchConfig)}
    unknown = set(data) - known
    if unknown:
        raise ValueError(f"unknown keys in {path.name}: {', '.join(sorted(unknown))}")
    return MatchConfig(**data)


class IdfStats:
    """Document frequencies of title tokens; rarer words weigh more."""

    def __init__(self) -> None:
        self.n = 0
        self.df: dict[str, int] = {}

    def add(self, toks: set[str]) -> None:
        self.n += 1
        for t in toks:
            self.df[t] = self.df.get(t, 0) + 1

    def idf(self, token: str) -> float:
        return math.log((self.n + 1) / (self.df.get(token, 0) + 1)) + 1


@dataclass
class Candidate:
    """A headline already in a story, as seen by the matcher."""
    story_id: int
    title: str
    vector: np.ndarray
    seen: datetime
    toks: set[str] = field(default_factory=set)

    def __post_init__(self) -> None:
        if not self.toks:
            self.toks = tokens(self.title)


@dataclass(frozen=True)
class MatchScore:
    cosine: float
    overlap: float
    rare_shared: int
    conflict: bool
    merge: bool

    @property
    def rank(self) -> float:
        return max(self.cosine, 0.5 * self.cosine + 0.5 * self.overlap)


class StoryMatcher:
    def __init__(self, cfg: MatchConfig, idf: IdfStats):
        self.cfg = cfg
        self.idf = idf

    def _overlap(self, a: set[str], b: set[str]) -> tuple[float, int]:
        if not a or not b:
            return 0.0, 0
        shared = a & b
        weight = sum(self.idf.idf(t) for t in shared)
        denom = min(sum(self.idf.idf(t) for t in a), sum(self.idf.idf(t) for t in b))
        rare = sum(1 for t in shared if self.idf.idf(t) >= self.cfg.rare_idf)
        return weight / denom, rare

    def score(self, a_title: str, a_vec: np.ndarray, b_title: str, b_vec: np.ndarray,
              a_toks: set[str] | None = None, b_toks: set[str] | None = None) -> MatchScore:
        cfg = self.cfg
        cos = float(np.dot(a_vec, b_vec))
        overlap, rare = self._overlap(a_toks if a_toks is not None else tokens(a_title),
                                      b_toks if b_toks is not None else tokens(b_title))
        conflict = numbers_conflict(a_title, b_title)
        combined = cfg.cos_weight * cos + (1 - cfg.cos_weight) * overlap
        merge = not conflict and (
            cos >= cfg.strong_cosine
            or combined >= cfg.combined_threshold
            or (rare >= cfg.rare_min_shared and cos >= cfg.rare_min_cosine))
        return MatchScore(cos, overlap, rare, conflict, merge)

    def best_match(self, title: str, vector: np.ndarray, seen: datetime,
                   candidates: list[Candidate]) -> int | None:
        """Story id of the best matching candidate within the window, or None."""
        window = timedelta(hours=self.cfg.window_hours)
        toks = tokens(title)
        best: tuple[float, int] | None = None
        for c in candidates:
            if abs(seen - c.seen) > window:
                continue
            s = self.score(title, vector, c.title, c.vector, toks, c.toks)
            if s.merge and (best is None or s.rank > best[0]):
                best = (s.rank, c.story_id)
        return best[1] if best else None
