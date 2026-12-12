"""Sanitising untrusted feed content."""

from __future__ import annotations

import html as _html
import re
from urllib.parse import urlsplit

# Only things that look like real tags: "<b>", "</p>", "<a href=...>", "<br/>".
# Plain-text comparisons such as "EUR/USD < 1.10" are left alone.
_TAG = re.compile(r"</?[A-Za-z][A-Za-z0-9-]*(?:\s[^<>]*)?/?>")
_WS = re.compile(r"\s+")


def clean_text(value: str | None, limit: int = 1000, html: bool = True) -> str:
    """Collapse whitespace; for HTML input also strip tags and decode entities."""
    if not value or not isinstance(value, str):
        return ""
    text = _html.unescape(_TAG.sub(" ", value)) if html else value
    return _WS.sub(" ", text).strip()[:limit]


def safe_url(value: str | None) -> str | None:
    """Only http(s) links are allowed (blocks javascript:, data:, etc.)."""
    if not value or not isinstance(value, str):
        return None
    value = value.strip()
    parts = urlsplit(value)
    if parts.scheme not in ("http", "https") or not parts.netloc:
        return None
    return value


def normalise_title(title: str) -> str:
    """Key for the exact-duplicate check: case and whitespace insensitive."""
    return _WS.sub(" ", title).strip().casefold()
