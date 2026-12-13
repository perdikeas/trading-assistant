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


@pytest.fixture(autouse=True)
def no_events_network(monkeypatch):
    """The app's lifespan refreshes the events calendar from the internet and
    writes data/events_auto.yaml; tests must do neither."""
    calls = []

    def fake_update(*args, **kwargs):
        calls.append(1)
        return {"stub": 0}

    monkeypatch.setattr("meridian.events.update_auto", fake_update)
    return calls


@pytest.fixture(autouse=True)
def no_model_download(monkeypatch):
    """Never load or download the real embedding model in tests."""
    from meridian.embed import HashingEmbedder

    monkeypatch.setattr("meridian.embed.make_embedder", lambda *a, **k: HashingEmbedder())


@pytest.fixture(autouse=True)
def no_ollama_or_telegram(monkeypatch):
    """Never call a local model or Telegram from tests. Tests that need the
    real functions (with a mocked HTTP transport) put REAL_GENERATE /
    REAL_SEND back."""
    from meridian import assistant, why
    from meridian.alerts import AlertError
    from meridian.why import WhyError

    async def no_model(*a, **k):
        raise WhyError("disabled in tests")

    async def no_send(*a, **k):
        raise AlertError("disabled in tests")

    monkeypatch.setattr(why, "generate", no_model)
    monkeypatch.setattr(assistant, "send_telegram", no_send)


@pytest.fixture(autouse=True)
def no_market_network(monkeypatch):
    """The app's market refresh would call Yahoo and the official yield
    sources; tests must not. Tests of the board call it with a mock client."""
    from meridian.market import MarketBoard

    calls = []

    async def no_fetch(self, client, db, now):
        calls.append(now)

    monkeypatch.setattr(MarketBoard, "refresh_quotes", no_fetch)
    monkeypatch.setattr(MarketBoard, "refresh_yields", no_fetch)
    return calls


from meridian.alerts import send_telegram as REAL_SEND  # noqa: E402
from meridian.why import generate as REAL_GENERATE  # noqa: E402


NO_SURPRISE = {"event": "rate_decision", "economy": "US", "surprise": "none"}


def model_reply(prompt: str, channel: str, form: dict | None = None) -> str:
    """What a well-behaved local model answers to each of the two prompts:
    the form (event, economy, surprise), plus the channel text in the first."""
    import json
    form = NO_SURPRISE if form is None else form
    if prompt.startswith("Three questions about the news"):
        return json.dumps(form)
    return json.dumps(dict(form, channel=channel))


FAKE_CHANNEL = "Hotter inflation → more Fed tightening priced"
FAKE_LINE = FAKE_CHANNEL  # no surprise stated in the test headlines: no direction
