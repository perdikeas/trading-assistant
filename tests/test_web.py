"""The one-page interface: rendering, escaping, security headers, SSE."""

from __future__ import annotations

import asyncio
import json
import sqlite3
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from meridian.config import SourceConfig
from meridian.models import RawHeadline
from meridian.web import create_app

from .conftest import NOW, make_settings


def headline(title, url, minutes_ago=0, source="rss_a"):
    return RawHeadline(source=source, title=title, url=url,
                       published=NOW - timedelta(minutes=minutes_ago), fetched=NOW)


@pytest.fixture
def app(settings):
    return create_app(settings, start_polling=False)


@pytest.fixture
def client(app):
    with TestClient(app) as c:
        yield c


def test_index_lists_headlines_newest_first(app, client):
    app.state.db.insert_headlines("Alpha", [
        headline("Oldest story", "https://a.example/1", minutes_ago=90),
        headline("Newest story", "https://a.example/3", minutes_ago=1),
        headline("Middle story", "https://a.example/2", minutes_ago=30),
    ])
    r = client.get("/")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/html")
    body = r.text
    i_new, i_mid, i_old = (body.index(t) for t in ("Newest story", "Middle story", "Oldest story"))
    assert i_new < i_mid < i_old
    assert 'href="https://a.example/3"' in body
    assert 'rel="noopener noreferrer"' in body
    # Times are rendered in Europe/Zurich (UTC+1 in December): 11:59 UTC -> 12:59
    assert "12 Dec 12:59" in body
    assert "No headlines yet" not in body


def test_index_empty_state(client):
    r = client.get("/")
    assert r.status_code == 200
    assert "No headlines yet. Sources are being polled" in r.text
    # the configured source shows up as pending in the footer
    assert "rss_a" in r.text and "waiting" in r.text


def test_index_escapes_script_in_title(app, client):
    app.state.db.insert_headlines("Alpha", [
        headline("<script>alert(1)</script>", "https://a.example/x"),
    ])
    body = client.get("/").text
    assert "<script>alert(1)</script>" not in body
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in body


def test_index_escapes_quotes_in_title_and_url(app, client):
    app.state.db.insert_headlines("Alpha", [
        headline('He said "cut" & \'hold\'', 'https://a.example/q"onmouseover="alert(1)'),
    ])
    body = client.get("/").text
    assert 'He said "cut"' not in body
    assert "He said &#34;cut&#34; &amp; &#39;hold&#39;" in body
    # attribute breakout is prevented
    assert 'onmouseover="alert(1)' not in body
    assert "q&#34;onmouseover=&#34;alert(1)" in body


def test_footer_escapes_outlet_and_error(tmp_path):
    sources = [SourceConfig(id="evil", outlet="<b>Evil</b>", kind="rss", url="https://e.example/")]
    app = create_app(make_settings(tmp_path, sources), start_polling=False)
    with TestClient(app) as c:
        app.state.db.record_failure("evil", NOW, '<img src=x onerror="alert(1)">')
        body = c.get("/").text
    assert "<img src=x" not in body
    assert "&lt;img src=x onerror=&#34;alert(1)&#34;&gt;" in body


@pytest.mark.parametrize("path", ["/", "/api/status", "/static/style.css", "/does-not-exist"])
def test_security_headers_on_every_response(client, path):
    r = client.get(path)
    csp = r.headers["content-security-policy"]
    assert "default-src 'self'" in csp
    assert "script-src 'self'" in csp
    assert "unsafe-inline" not in csp
    assert "frame-ancestors 'none'" in csp
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["referrer-policy"] == "no-referrer"


def test_api_status_shape(app, client):
    app.state.db.record_success("rss_a", NOW, 4, None, None, None)
    r = client.get("/api/status")
    assert r.status_code == 200
    data = r.json()
    assert data["type"] == "status"
    news = [x for x in data["sources"] if x["id"] == "rss_a"]
    assert news == [{
        "id": "rss_a", "outlet": "Alpha", "ok": True, "error": None,
        "last_success": "12 Dec 13:00", "failures": 0,
    }]
    # market data sources are listed too (waiting until their first fetch)
    assert {"quotes", "ust", "bundesbank"} <= {x["id"] for x in data["sources"]}


@pytest.mark.parametrize("path", ["/docs", "/redoc", "/openapi.json"])
def test_api_docs_are_disabled(client, path):
    assert client.get(path).status_code == 404


def test_static_files_served(client):
    css = client.get("/static/style.css")
    js = client.get("/static/app.js")
    assert css.status_code == 200 and "css" in css.headers["content-type"]
    assert js.status_code == 200 and "javascript" in js.headers["content-type"]
    # no directory traversal out of the static folder
    assert client.get("/static/%2e%2e/web.py").status_code == 404
    assert client.get("/static/..%2fweb.py").status_code == 404


def test_lifespan_closes_db(app):
    with TestClient(app):
        pass
    with pytest.raises(sqlite3.ProgrammingError):
        app.state.db.recent_headlines()


# --- SSE -----------------------------------------------------------------------
# TestClient buffers the whole response, so an endless stream cannot be read
# through it. Instead the ASGI app is driven directly on one event loop: we
# collect what it sends, publish to the bus, then simulate a client disconnect.
# Every wait has a timeout so the test can never hang.

def test_stream_sends_retry_then_published_events_and_unsubscribes(app):
    bus = app.state.bus

    async def run():
        sent: list[dict] = []
        got_body = asyncio.Event()
        disconnected = asyncio.Event()
        request_sent = False

        async def receive():
            nonlocal request_sent
            if not request_sent:
                request_sent = True
                return {"type": "http.request", "body": b"", "more_body": False}
            await disconnected.wait()
            return {"type": "http.disconnect"}

        async def send(message):
            sent.append(message)
            if message["type"] == "http.response.body":
                got_body.set()

        scope = {
            "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
            "method": "GET", "scheme": "http", "path": "/stream", "raw_path": b"/stream",
            "root_path": "", "query_string": b"", "headers": [(b"host", b"testserver")],
            "client": ("127.0.0.1", 50000), "server": ("127.0.0.1", 8000),
        }
        task = asyncio.create_task(app(scope, receive, send))

        def body_text():
            return "".join(m.get("body", b"").decode() for m in sent
                           if m["type"] == "http.response.body")

        async def wait_for_text(fragment):
            while fragment not in body_text():
                got_body.clear()
                await got_body.wait()

        await asyncio.wait_for(wait_for_text("retry: 5000"), 2)
        assert len(bus._queues) == 1
        bus.publish({"type": "headline", "id": 1, "title": "<b>hi</b>"})
        await asyncio.wait_for(wait_for_text("data: "), 2)

        disconnected.set()
        bus.publish({"type": "status", "sources": []})  # wake the generator
        await asyncio.wait_for(task, 2)
        return sent, body_text()

    sent, text = asyncio.run(run())
    start = next(m for m in sent if m["type"] == "http.response.start")
    headers = {k.decode().lower(): v.decode() for k, v in start["headers"]}
    assert start["status"] == 200
    assert headers["content-type"].startswith("text/event-stream")
    assert headers["cache-control"] == "no-cache"
    assert "content-security-policy" in headers
    assert text.startswith("retry: 5000\n\n")
    data_line = next(line for line in text.split("\n") if line.startswith("data: "))
    assert json.loads(data_line[len("data: "):]) == {"type": "headline", "id": 1, "title": "<b>hi</b>"}
    assert bus._queues == set()  # unsubscribed after disconnect
    app.state.db.close()


def test_stream_keepalive_on_idle(app, monkeypatch):
    """With no events for the timeout period the stream sends a comment line."""
    stream_route = next(r for r in app.routes if getattr(r, "path", None) == "/stream")

    class FakeRequest:
        calls = 0
        headers: dict = {}
        query_params: dict = {}

        async def is_disconnected(self):
            FakeRequest.calls += 1
            return FakeRequest.calls > 1  # one loop iteration, then disconnect

    real_wait_for = asyncio.wait_for

    async def instant_timeout(aw, timeout):
        aw.close()  # the q.get() coroutine is never awaited
        raise asyncio.TimeoutError

    async def run():
        resp = await stream_route.endpoint(FakeRequest())
        monkeypatch.setattr(asyncio, "wait_for", instant_timeout)
        try:
            chunks = [c async for c in resp.body_iterator]
        finally:
            monkeypatch.setattr(asyncio, "wait_for", real_wait_for)
        return chunks

    chunks = asyncio.run(run())
    assert chunks == ["retry: 5000\n\n", ": keep-alive\n\n"]
    assert app.state.bus._queues == set()
    app.state.db.close()


def test_lifespan_starts_and_stops_poller(settings):
    app = create_app(settings)  # start_polling defaults to True
    calls = []

    async def fake_start():
        calls.append("start")

    async def fake_stop():
        calls.append("stop")

    # the lifespan uses this same Poller object; no scheduler or network runs
    app.state.poller.start, app.state.poller.stop = fake_start, fake_stop
    with TestClient(app) as c:
        assert calls == ["start"]
        assert c.get("/api/status").status_code == 200
    assert calls == ["start", "stop"]
