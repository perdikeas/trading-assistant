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
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np
import yaml

from .text import numbers_conflict, strip_attribution, tokens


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
    news_min_rare: int = 2  # a joining headline adds news with this many new rare words ...
    news_max_cosine: float = 0.80  # ... and at most this similar to every earlier headline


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


_YEAR = re.compile(r"(19|20)\d\d")
_THOUSANDS = re.compile(r"\d{1,3}(?:\.\d{3})+")
_NUMBER = re.compile(r"\d+(?:[.,]\d+)?%?")
# units that may be glued to a figure ("$5bn", "25bp"); any other letters make
# the number part of a name or date ("10Y", "2s10s", "17th")
_UNITS = frozenset("k m mn bn b tn t bp bps pct x".split())
_MONTHS = ("jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec|january|february|march|"
           "april|june|july|august|september|october|november|december")
_NAMES_BEFORE = re.compile(r"\b(?:(?:" + _MONTHS + r")\.?|s&p|ftse|stoxx|nikkei|russell|asx|nasdaq|"
                           r"cac|dax|smi|tsx|topix|kospi|sensex|dow|hang seng)\s*$")
_MONTH_AFTER = re.compile(r"\s*(?:" + _MONTHS + r")\b")


def _figures(title: str) -> set[str]:
    """Number tokens (as `tokens` spells them) that state a figure: not part
    of a name, tenor or date ("G7", "Q3", "10-year", "10Y", "S&P 500",
    "Dec 17", "Covid-19")."""
    text = strip_attribution(title).lower()
    out = set()
    for m in _NUMBER.finditer(text):
        s, e = m.start(), m.end()
        before, after = text[:s], text[e:]
        if before[-1:].isalpha() or (before[-1:] == "-" and before[-2:-1].isalpha()):
            continue  # G7, Q3, 2s10s, Covid-19
        glued = re.match(r"[a-z]+", after)
        if glued and glued.group() not in _UNITS:
            continue  # 10Y, 17th
        if re.match(r"-[a-z]", after) or _NAMES_BEFORE.search(before) or _MONTH_AFTER.match(after):
            continue  # 10-year, S&P 500, Dec 17, 17 December
        out.add(m.group().replace(",", "."))
    return out


def _figure_keys(tok: str) -> set[str]:
    """Spellings of one number token that state the same figure: "3%" and
    "3" (3 percent), "2.90" and "2.9", "1.700" (from "1,700") and "1700"."""
    t = tok.rstrip("%")
    keys = {t}
    if "." in t:
        keys.add(t.rstrip("0").rstrip("."))
    if _THOUSANDS.fullmatch(t):
        keys.add(t.replace(".", ""))
    return keys


def adds_news(title: str, vector: np.ndarray, members: list[Candidate], idf: IdfStats,
              cfg: MatchConfig) -> bool:
    """Whether a headline joining a story brings something its earlier
    headlines did not: a new figure (years, names, tenors and dates
    aside), or at least `news_min_rare` new distinctive words in a sentence
    clearly different from each earlier one. Rewordings and repeats are not news."""
    if not members:
        return False
    toks = tokens(title)
    seen: set[str] = set().union(*(m.toks for m in members))
    new = toks - seen
    seen_figures = {k for t in seen if t[0].isdigit() for k in _figure_keys(t)}
    if any(not _YEAR.fullmatch(t) and not _figure_keys(t) & seen_figures
           for t in _figures(title) - seen):
        return True
    rare = [t for t in new if not t[0].isdigit() and idf.idf(t) >= cfg.rare_idf]
    if len(rare) < cfg.news_min_rare:
        return False
    return max(float(np.dot(vector, m.vector)) for m in members) < cfg.news_max_cosine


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
