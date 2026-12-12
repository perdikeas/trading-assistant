"""Sanitising untrusted feed content."""

from __future__ import annotations

import html
import re
from urllib.parse import urlsplit

_TAG = re.compile(r"<[^>]+>")
_WS = re.compile(r"\s+")


def clean_text(value: str | None, limit: int = 1000) -> str:
    """Strip HTML tags and entities, collapse whitespace."""
    if not value:
        return ""
    text = html.unescape(_TAG.sub(" ", value))
    return _WS.sub(" ", text).strip()[:limit]


def safe_url(value: str | None) -> str | None:
    """Only http(s) links are allowed (blocks javascript:, data:, etc.)."""
    if not value:
        return None
    value = value.strip()
    parts = urlsplit(value)
    if parts.scheme not in ("http", "https") or not parts.netloc:
        return None
    return value


def normalise_title(title: str) -> str:
    """Key for the exact-duplicate check: case and whitespace insensitive."""
    return _WS.sub(" ", title).strip().casefold()
