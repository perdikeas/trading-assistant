"""Shared test helpers. No test may touch the real network, read .env or write
to the repository's data/ folder: everything goes through tmp_path and
httpx.MockTransport."""

from __future__ import annotations

from datetime import datetime, timezone

import httpx
import pytest

from meridian.config import Settings, SourceConfig

NOW = datetime(2026, 12, 12, 12, 0, tzinfo=timezone.utc)

# Obviously fake value; used to prove the key never leaks anywhere.
DUMMY_KEY = "dummy-not-a-real-key"


def rss_body(*items: tuple[str, str, str]) -> bytes:
    """Build a tiny RSS 2.0 document from (title, link, pubDate) tuples."""
    parts = []
    for title, link, pub in items:
        parts.append(f"<item><title>{title}</title><link>{link}</link>"
                     f"<pubDate>{pub}</pubDate></item>")
    return ('<?xml version="1.0"?><rss version="2.0"><channel><title>T</title>'
            + "".join(parts) + "</channel></rss>").encode()


def make_settings(tmp_path, sources=None, key: str = "") -> Settings:
    return Settings(
        host="127.0.0.1", port=0, db_path=tmp_path / "test.db",
        finnhub_api_key=key, user_agent="test-agent",
        sources=sources if sources is not None else [
            SourceConfig(id="rss_a", outlet="Alpha", kind="rss", url="https://a.example/rss"),
        ],
        # "testserver" is the Host that Starlette's TestClient sends.
        allowed_hosts=("localhost", "127.0.0.1", "testserver"),
    )


def mock_client(handler) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


@pytest.fixture
def settings(tmp_path):
    return make_settings(tmp_path)
