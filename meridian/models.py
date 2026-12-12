from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime


@dataclass
class RawHeadline:
    """What every source adapter returns."""

    source: str  # source id from sources.yaml
    title: str
    url: str
    published: datetime | None  # UTC; None if the feed gave no time
    fetched: datetime  # UTC
    summary: str = ""
