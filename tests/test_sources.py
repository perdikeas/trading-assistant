import asyncio
from datetime import datetime, timezone

import httpx
import pytest

from meridian.broadcast import Broadcaster
from meridian.config import Settings, SourceConfig
from meridian.db import Database
from meridian.poller import Poller
from meridian.sources import SourceError
from meridian.sources.base import describe_error, parse_max_age
from meridian.sources.finnhub import fetch as finnhub_fetch
from meridian.sources.finnhub import parse_news
from meridian.sources.rss import parse_feed

NOW = datetime(2026, 12, 12, 12, 0, tzinfo=timezone.utc)

RSS = b"""<?xml version="1.0"?><rss version="2.0"><channel><title>T</title>
<item><title>Fed holds rates &amp; signals patience</title><link>https://example.com/a</link>
<pubDate>Sat, 12 Dec 2026 10:00:00 GMT</pubDate><description>&lt;p&gt;Summary&lt;/p&gt;</description></item>
<item><title>Bad link</title><link>javascript:alert(1)</link></item>
<item><title></title><link>https://example.com/empty</link></item>
</channel></rss>"""


def test_parse_rss():
    items = parse_feed("s", RSS, NOW)
    assert len(items) == 1
    it = items[0]
    assert it.title == "Fed holds rates & signals patience"
    assert it.published == datetime(2026, 12, 12, 10, tzinfo=timezone.utc)
    assert it.summary == "Summary"


def test_parse_garbage_raises():
    with pytest.raises(SourceError):
        parse_feed("s", b"<html>not a feed", NOW)


def test_parse_finnhub():
    data = [{"headline": "Oil jumps", "url": "https://e.com/1", "datetime": 1765533600, "summary": ""},
            {"headline": "x", "url": "ftp://nope"}, "junk"]
    items = parse_news("f", data, NOW)
    assert [i.title for i in items] == ["Oil jumps"]
    assert items[0].published.tzinfo is not None


def test_finnhub_without_key_fails_cleanly():
    cfg = SourceConfig(id="f", outlet="Finnhub", kind="finnhub", category="general")
    async def run():
        async with httpx.AsyncClient() as c:
            await finnhub_fetch(c, cfg, NOW, "")
    with pytest.raises(SourceError, match="not set"):
        asyncio.run(run())


def test_finnhub_key_sent_as_header_not_in_url():
    seen = {}
    def handler(req: httpx.Request):
        seen["url"] = str(req.url)
        seen["hdr"] = req.headers.get("X-Finnhub-Token")
        return httpx.Response(200, json=[])
    cfg = SourceConfig(id="f", outlet="Finnhub", kind="finnhub", category="forex")
    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as c:
            await finnhub_fetch(c, cfg, NOW, "dummy-test-value")
    asyncio.run(run())
    assert "dummy-test-value" not in seen["url"]
    assert seen["hdr"] == "dummy-test-value"


def test_error_messages_never_contain_url():
    req = httpx.Request("GET", "https://api.example.com/x?token=SECRETVALUE")
    exc = httpx.HTTPStatusError("boom https://api.example.com/x?token=SECRETVALUE",
                                request=req, response=httpx.Response(403, request=req))
    assert describe_error(exc) == "HTTP 403"
    assert "SECRET" not in describe_error(httpx.ConnectError("x?token=SECRETVALUE"))


def test_max_age():
    assert parse_max_age("public, max-age=300") == 300
    assert parse_max_age("no-cache, max-age=300") is None
    assert parse_max_age(None) is None


def test_failing_source_does_not_break_others(tmp_path):
    def handler(req: httpx.Request):
        if "bad" in req.url.host:
            return httpx.Response(500)
        return httpx.Response(200, content=RSS)
    sources = [SourceConfig(id="good", outlet="Good", kind="rss", url="https://good.example/rss"),
               SourceConfig(id="bad", outlet="Bad", kind="rss", url="https://bad.example/rss")]
    settings = Settings(host="127.0.0.1", port=0, db_path=tmp_path / "t.db",
                        finnhub_api_key="", user_agent="test", sources=sources)
    db = Database(settings.db_path)
    db.sync_sources(sources)
    bus = Broadcaster()
    q = bus.subscribe()
    p = Poller(settings, db, bus)
    async def run():
        p.client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        for s in sources:
            await p.poll(s)
        await p.client.aclose()
    asyncio.run(run())
    st = {s.id: s for s in db.source_statuses()}
    assert st["good"].ok and not st["bad"].ok
    assert st["bad"].last_error == "HTTP 500"
    assert len(db.recent_headlines()) == 1
    events = []
    while not q.empty():
        events.append(q.get_nowait())
    assert any(e["type"] == "headline" for e in events)
