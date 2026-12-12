"""Time helpers. Everything is stored in UTC and shown in Europe/Zurich."""

from __future__ import annotations

import calendar
import time
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

ZURICH = ZoneInfo("Europe/Zurich")


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def to_iso(dt: datetime | None) -> str | None:
    """Serialise an aware datetime as an ISO-8601 UTC string."""
    if dt is None:
        return None
    if dt.tzinfo is None:
        raise ValueError("naive datetime; store UTC only")
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds")


def from_iso(value: str | None) -> datetime | None:
    if not value:
        return None
    dt = datetime.fromisoformat(value)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def from_struct_time(st: time.struct_time | None) -> datetime | None:
    """feedparser's *_parsed fields are UTC struct_time values."""
    if st is None:
        return None
    return datetime.fromtimestamp(calendar.timegm(st), tz=timezone.utc)


def from_unix(ts: int | float | None) -> datetime | None:
    if not ts:
        return None
    return datetime.fromtimestamp(ts, tz=timezone.utc)


def to_zurich(dt: datetime) -> datetime:
    return dt.astimezone(ZURICH)


def fmt_zurich(dt: datetime | None, with_date: bool = True) -> str:
    if dt is None:
        return "—"
    local = to_zurich(dt)
    return local.strftime("%d %b %H:%M" if with_date else "%H:%M")
