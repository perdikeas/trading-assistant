"""Importance score of a story (0-100): weighted parts from config/scoring.yaml."""

from __future__ import annotations

import dataclasses
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

import yaml

PARTS = ("source", "topic", "novelty", "velocity", "reaction")
LEVELS = ("high", "medium", "none", "low")
LEVEL_RANK = {"high": 3, "medium": 2, "none": 1, "low": 0}


@dataclass(frozen=True)
class Topic:
    name: str
    level: str
    regex: re.Pattern


@dataclass(frozen=True)
class ScoringConfig:
    weights: dict = field(default_factory=lambda: {
        "source": 0.20, "topic": 0.35, "novelty": 0.10, "velocity": 0.15, "reaction": 0.20})
    threshold: int = 60
    alert: int = 80
    feed_hours: int = 24  # the signal feed shows stories first seen in this many hours
    source_tiers: dict = field(default_factory=lambda: {"official": 1.0, "major": 0.7, "other": 0.5})
    velocity_minutes: int = 15
    velocity_full: int = 4
    reaction_full: float = 3.0
    reaction_windows: tuple = (5, 30)
    novelty_similar: float = 0.85
    novelty_distinct: float = 0.50
    topic_levels: dict = field(default_factory=lambda: {"high": 1.0, "medium": 0.6, "none": 0.3, "low": 0.0})
    topics: tuple = ()


def _compile_topics(raw) -> tuple[Topic, ...]:
    out = []
    for t in raw or []:
        name, level = t.get("name"), t.get("level")
        if level not in LEVELS or level == "none":
            raise ValueError(f"topic {name!r}: level must be high, medium or low")
        if not t.get("patterns"):
            raise ValueError(f"topic {name!r}: needs at least one pattern")
        try:
            rx = re.compile(r"(?<!\w)(?:" + "|".join(t.get("patterns") or []) + r")(?!\w)", re.I)
        except re.error as exc:
            raise ValueError(f"topic {name!r}: bad pattern ({exc})") from None
        out.append(Topic(str(name), level, rx))
    return tuple(out)


def load_scoring(path: Path) -> ScoringConfig:
    if not path.is_file():
        return ScoringConfig()
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    known = {f.name for f in dataclasses.fields(ScoringConfig)}
    unknown = set(data) - known
    if unknown:
        raise ValueError(f"scoring.yaml: unknown keys {sorted(unknown)}")
    kwargs = dict(data)
    if "weights" in kwargs:
        w = kwargs["weights"] or {}
        bad = set(w) - set(PARTS)
        if bad:
            raise ValueError(f"scoring.yaml: unknown weight {sorted(bad)}")
        w = {p: float(w.get(p, 0.0)) for p in PARTS}
        if any(v < 0 for v in w.values()):
            raise ValueError("scoring.yaml: weights must not be negative")
        if abs(sum(w.values()) - 1.0) > 1e-6:
            raise ValueError(f"scoring.yaml: weights must add up to 1 (got {sum(w.values()):.3f})")
        kwargs["weights"] = w
    kwargs["topics"] = _compile_topics(kwargs.get("topics"))
    if "reaction_windows" in kwargs:
        kwargs["reaction_windows"] = tuple(int(m) for m in kwargs["reaction_windows"])
    cfg = ScoringConfig(**kwargs)
    if not (0 <= cfg.threshold <= 100 and 0 <= cfg.alert <= 100):
        raise ValueError("scoring.yaml: threshold and alert must be 0-100")
    if not cfg.novelty_distinct < cfg.novelty_similar:
        raise ValueError("scoring.yaml: novelty_distinct must be below novelty_similar")
    return cfg


# --- parts -----------------------------------------------------------------------------

def topic(cfg: ScoringConfig, title: str) -> tuple[str | None, str]:
    """(topic name, level) of one headline; the first matching topic wins."""
    for t in cfg.topics:
        if t.regex.search(title):
            return t.name, t.level
    return None, "none"


def story_topic(cfg: ScoringConfig, titles) -> tuple[str | None, str]:
    """The highest-level topic over a story's headlines (a story made only of
    previews is "low"; one unmatched headline lifts it to "none")."""
    best: tuple[str | None, str] | None = None
    for title in titles:
        t = topic(cfg, title)
        if best is None or LEVEL_RANK[t[1]] > LEVEL_RANK[best[1]]:
            best = t
    return best or (None, "none")


def source_part(cfg: ScoringConfig, tiers) -> float:
    default = cfg.source_tiers.get("other", 0.5)
    return max((cfg.source_tiers.get(t, default) for t in tiers), default=default)


def velocity_part(cfg: ScoringConfig, first_seen: datetime, outlet_times) -> float:
    """Distinct outlets within velocity_minutes of first seen: 1 -> 0, velocity_full -> 1."""
    end = first_seen + timedelta(minutes=cfg.velocity_minutes)
    n = len({o for o, t in outlet_times if t <= end})
    if cfg.velocity_full <= 1:
        return 1.0 if n >= 1 else 0.0
    return max(0.0, min(1.0, (n - 1) / (cfg.velocity_full - 1)))


def reaction_part(cfg: ScoringConfig, reactions: dict) -> float:
    """The biggest move of any tagged instrument, in units of its usual move."""
    best = max((r for per in reactions.values() for r in per.values()), default=0.0)
    return max(0.0, min(1.0, best / cfg.reaction_full))


def novelty_from_similarity(cfg: ScoringConfig, similarity: float | None) -> float:
    """1 = new information; 0 = close to a recent story (that it didn't merge with)."""
    if similarity is None:
        return 1.0
    lo, hi = cfg.novelty_distinct, cfg.novelty_similar
    return max(0.0, min(1.0, (hi - similarity) / (hi - lo)))


# --- total ------------------------------------------------------------------------------

@dataclass(frozen=True)
class StoryFacts:
    titles: tuple[str, ...]
    source_tiers: tuple[str, ...]
    first_seen: datetime
    outlet_times: tuple[tuple[str, datetime], ...]
    novelty: float
    reactions: dict  # instrument id -> {minutes: ratio}


@dataclass(frozen=True)
class Score:
    total: int
    parts: dict
    topic: str | None


def score(cfg: ScoringConfig, f: StoryFacts) -> Score:
    name, level = story_topic(cfg, f.titles)
    parts = {
        "source": source_part(cfg, f.source_tiers),
        "topic": cfg.topic_levels.get(level, 0.0),
        "novelty": max(0.0, min(1.0, f.novelty)),
        "velocity": velocity_part(cfg, f.first_seen, f.outlet_times),
        "reaction": reaction_part(cfg, f.reactions),
    }
    total = sum(cfg.weights[p] * v for p, v in parts.items())
    return Score(total=int(round(max(0.0, min(1.0, total)) * 100)),
                 parts={p: round(v, 3) for p, v in parts.items()}, topic=name)
