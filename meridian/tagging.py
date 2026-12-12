"""Instrument universe (config/instruments.yaml) and tagging of headlines."""

from __future__ import annotations

import re
from dataclasses import dataclass, fields
from pathlib import Path
from typing import Protocol

import numpy as np
import yaml

TIERS = ("focus", "context", "linked")
GROUPS = ("indices", "commodities", "fx_crypto", "yields", "gauges", "linked")


@dataclass(frozen=True)
class Instrument:
    id: str
    name: str
    group: str
    tier: str
    description: str
    tickers: tuple[str, ...] = ()
    keywords: tuple[str, ...] = ()
    keywords_cs: tuple[str, ...] = ()
    parents: tuple[str, ...] = ()


def load_instruments(path: Path) -> list[Instrument]:
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    allowed = {f.name for f in fields(Instrument)}
    out: list[Instrument] = []
    for raw in data.get("instruments", []) or []:
        extra = set(raw) - allowed
        if extra:
            raise ValueError(f"unknown field(s) {', '.join(sorted(extra))} in {raw.get('id')}")
        if not raw.get("description"):
            raise ValueError(f"instrument {raw.get('id')} needs a description")
        for k in ("tickers", "keywords", "keywords_cs", "parents"):
            raw[k] = tuple(str(x) for x in (raw.get(k) or ()))
        out.append(Instrument(**raw))
    ids = [i.id for i in out]
    if len(ids) != len(set(ids)):
        raise ValueError("duplicate instrument id")
    known = set(ids)
    for i in out:
        if i.tier not in TIERS:
            raise ValueError(f"{i.id}: tier must be one of {TIERS}")
        if i.group not in GROUPS:
            raise ValueError(f"{i.id}: group must be one of {GROUPS}")
        if i.tier == "linked" and not i.parents:
            raise ValueError(f"{i.id}: linked instruments need parents")
        for p in i.parents:
            if p not in known:
                raise ValueError(f"{i.id}: unknown parent {p}")
    return out


class Embedder(Protocol):
    def encode(self, texts: list[str]) -> np.ndarray: ...


def _pattern(words: tuple[str, ...], flags: int) -> re.Pattern | None:
    if not words:
        return None
    alts = "|".join(re.escape(w) for w in sorted(set(words), key=len, reverse=True))
    return re.compile(r"(?<!\w)(?:" + alts + r")(?!\w)", flags)


class Tagger:
    """Keyword rules first; if nothing matches and a vector is given, the
    closest instrument descriptions (focus/context only) above a threshold."""

    def __init__(self, instruments: list[Instrument], embedder: Embedder | None = None,
                 embed_threshold: float = 0.45, embed_max: int = 2):
        self.instruments = instruments
        self._rules = [(i.id, _pattern(i.keywords, re.I), _pattern(i.keywords_cs, 0))
                       for i in instruments]
        self.embed_threshold = embed_threshold
        self.embed_max = embed_max
        self._desc_ids: list[str] = []
        self._desc_vecs: np.ndarray | None = None
        if embedder is not None:
            eligible = [i for i in instruments if i.tier != "linked"]
            self._desc_ids = [i.id for i in eligible]
            self._desc_vecs = embedder.encode([i.description for i in eligible])

    def tag(self, title: str, vector: np.ndarray | None = None) -> dict[str, str]:
        tags = {}
        for iid, ci, cs in self._rules:
            if (ci and ci.search(title)) or (cs and cs.search(title)):
                tags[iid] = "keyword"
        if tags or vector is None or self._desc_vecs is None:
            return tags
        sims = self._desc_vecs @ vector
        order = np.argsort(-sims)[: self.embed_max]
        return {self._desc_ids[k]: "embedding" for k in order
                if sims[k] >= self.embed_threshold}
