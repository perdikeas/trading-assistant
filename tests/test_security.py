"""The Finnhub key must never surface in stored errors, logs, the status API or
the page, whatever the (mocked) server does."""

from __future__ import annotations

import asyncio
import logging

import httpx
import pytest
from fastapi.testclient import TestClient

from meridian import poller as poller_mod
from meridian.config import SourceConfig
from meridian.sources import rss
from meridian.web import create_app

from .conftest import DUMMY_KEY, NOW, make_settings, mock_client

FH = SourceConfig(id="fh", outlet="Finnhub", kind="finnhub", category="general")


def leaky_handler(mode):
    """Mock server/transport failures that try hard to echo the key back."""
    def handler(r: httpx.Request):
        token = r.headers.get("x-finnhub-token", "")
        echo = f"bad token {token} at {r.url}"
        if mode == "raise_connect":
            raise httpx.ConnectError(echo, request=r)
        if mode == "raise_timeout":
            raise httpx.ReadTimeout(echo, request=r)
        if mode == "raise_other":
            raise RuntimeError(echo)
        if mode == "invalid_json":
            return httpx.Response(200, content=echo.encode())
        if mode == "dict":
            return httpx.Response(200, json={"error": echo})
        status = int(mode)
        return httpx.Response(status, json={"error": echo},
                              headers={"x-echo": token})
    return handler


@pytest.mark.parametrize("mode", ["401", "403", "429", "500", "502", "raise_connect",
                                  "raise_timeout", "raise_other", "invalid_json", "dict"])
def test_key_never_leaks(tmp_path, monkeypatch, caplog, mode):
    monkeypatch.setattr(poller_mod, "utcnow", lambda: NOW)
    settings = make_settings(tmp_path, [FH], key=DUMMY_KEY)
    app = create_app(settings, start_polling=False)
    p = app.state.poller
    q = app.state.bus.subscribe()
    caplog.set_level(logging.DEBUG)

    async def go():
        p.client = mock_client(leaky_handler(mode))
        try:
            await p.poll(FH)
        finally:
            await p.client.aclose()

    with TestClient(app) as c:
        asyncio.run(go())
        status = c.get("/api/status").text
        page = c.get("/").text

    events = []
    while not q.empty():
        events.append(q.get_nowait())

    assert DUMMY_KEY not in status
    assert DUMMY_KEY not in page
    assert DUMMY_KEY not in caplog.text
    assert DUMMY_KEY not in repr(events)
    # httpx itself logs request URLs at INFO (the app raises it to WARNING in
    # setup_logging); MERIDIAN's own log lines must never contain the URL.
    own_logs = " ".join(r.getMessage() for r in caplog.records if r.name.startswith("meridian"))
    assert "finnhub.io" not in status and "finnhub.io" not in own_logs
    assert '"ok":false' in status.replace(" ", "")
    assert repr(settings).count(DUMMY_KEY) == 0


@pytest.mark.parametrize("mode", ["401", "500", "raise_connect", "raise_other", "invalid_json"])
def test_key_not_in_stored_last_error(tmp_path, monkeypatch, mode):
    monkeypatch.setattr(poller_mod, "utcnow", lambda: NOW)
    settings = make_settings(tmp_path, [FH], key=DUMMY_KEY)
    app = create_app(settings, start_polling=False)
    p, db = app.state.poller, app.state.db

    async def go():
        p.client = mock_client(leaky_handler(mode))
        try:
            await p.poll(FH)
        finally:
            await p.client.aclose()

    asyncio.run(go())
    [st] = [x for x in db.source_statuses() if x.id == FH.id]
    assert st.last_error
    assert DUMMY_KEY not in st.last_error
    assert "http" not in st.last_error.lower().replace("http ", "")  # no URLs
    db.close()


def test_missing_key_message_is_safe(tmp_path, monkeypatch):
    monkeypatch.setattr(poller_mod, "utcnow", lambda: NOW)
    settings = make_settings(tmp_path, [FH], key="")
    app = create_app(settings, start_polling=False)
    p, db = app.state.poller, app.state.db
    calls = []

    async def go():
        p.client = mock_client(lambda r: calls.append(r) or httpx.Response(200, json=[]))
        await p.poll(FH)
        await p.client.aclose()

    asyncio.run(go())
    assert calls == []  # no request is made without a key
    assert {x.id: x for x in db.source_statuses()}[FH.id].last_error == "FINNHUB_API_KEY not set in .env"
    db.close()


def test_rss_stops_reading_oversized_body_early(monkeypatch):
    monkeypatch.setattr(rss, "MAX_BYTES", 1_000)
    served = []

    class Endless(httpx.AsyncByteStream):
        async def __aiter__(self):
            for _ in range(200):
                served.append(1)
                yield b"x" * 1_000

    cfg = SourceConfig(id="r", outlet="R", kind="rss", url="https://r.example/feed")

    async def go():
        async with mock_client(lambda r: httpx.Response(200, stream=Endless())) as c:
            with pytest.raises(rss.SourceError):
                await rss.fetch(c, cfg, None, None, NOW)

    asyncio.run(go())
    assert len(served) <= 3  # should stop soon after the limit
