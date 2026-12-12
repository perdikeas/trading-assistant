"""Source adapters over a mocked HTTP layer (httpx.MockTransport only)."""

from __future__ import annotations

import asyncio

import httpx
import pytest

from meridian.config import SourceConfig
from meridian.sources import SourceError, fetch_source, rss
from meridian.sources.base import describe_error
from meridian.sources.finnhub import fetch as finnhub_fetch

from .conftest import DUMMY_KEY, NOW, mock_client, rss_body

RSS_CFG = SourceConfig(id="r", outlet="R", kind="rss", url="https://r.example/feed")
FH_CFG = SourceConfig(id="f", outlet="Finnhub", kind="finnhub", category="general")
FEED = rss_body(("Headline one", "https://r.example/1", "Sat, 12 Dec 2026 10:00:00 GMT"))


def call(coro_factory, handler):
    async def go():
        async with mock_client(handler) as c:
            return await coro_factory(c)
    return asyncio.run(go())


def rss_fetch(handler, cfg=RSS_CFG, etag=None, last_modified=None):
    return call(lambda c: rss.fetch(c, cfg, etag, last_modified, NOW), handler)


def fh_fetch(handler, key=DUMMY_KEY, cfg=FH_CFG):
    return call(lambda c: finnhub_fetch(c, cfg, NOW, key), handler)


# --- RSS -----------------------------------------------------------------------

def test_rss_success_returns_items_and_cache_headers():
    res = rss_fetch(lambda r: httpx.Response(200, content=FEED, headers={
        "etag": '"abc"', "last-modified": "Sat, 12 Dec 2026 10:00:00 GMT",
        "cache-control": "public, max-age=120"}))
    assert [i.title for i in res.items] == ["Headline one"]
    assert res.items[0].source == "r" and res.items[0].fetched == NOW
    assert not res.not_modified
    assert res.etag == '"abc"'
    assert res.last_modified == "Sat, 12 Dec 2026 10:00:00 GMT"
    assert res.max_age == 120


def test_rss_sends_conditional_headers():
    seen = {}

    def handler(r):
        seen.update(r.headers)
        return httpx.Response(304, headers={"cache-control": "max-age=90"})

    res = rss_fetch(handler, etag='W/"e1"', last_modified="Fri, 11 Dec 2026 10:00:00 GMT")
    assert seen["if-none-match"] == 'W/"e1"'
    assert seen["if-modified-since"] == "Fri, 11 Dec 2026 10:00:00 GMT"
    assert res.not_modified and res.items == [] and res.max_age == 90
    assert res.etag is None and res.last_modified is None


def test_rss_no_conditional_headers_without_cache_state():
    seen = {}

    def handler(r):
        seen.update(r.headers)
        return httpx.Response(200, content=FEED)

    rss_fetch(handler)
    assert "if-none-match" not in seen and "if-modified-since" not in seen


def test_rss_304_handling():
    res = rss_fetch(lambda r: httpx.Response(304))
    assert res.not_modified is True and res.items == [] and res.max_age is None


def test_rss_oversized_response_rejected(monkeypatch):
    monkeypatch.setattr(rss, "MAX_BYTES", 100)
    with pytest.raises(SourceError, match="too large"):
        rss_fetch(lambda r: httpx.Response(200, content=FEED + b" " * 200))


def test_rss_exactly_max_size_accepted(monkeypatch):
    monkeypatch.setattr(rss, "MAX_BYTES", len(FEED))
    assert len(rss_fetch(lambda r: httpx.Response(200, content=FEED)).items) == 1


def test_rss_missing_url():
    cfg = SourceConfig(id="r", outlet="R", kind="rss")
    called = []
    with pytest.raises(SourceError, match="no url"):
        rss_fetch(lambda r: called.append(r) or httpx.Response(200), cfg=cfg)
    assert called == []


@pytest.mark.parametrize("status", [400, 404, 500, 503])
def test_rss_http_errors(status):
    with pytest.raises(SourceError) as ei:
        rss_fetch(lambda r: httpx.Response(status))
    assert describe_error(ei.value) == f"HTTP {status}"
    assert ei.value.retry_after is None


def test_rss_garbage_body_raises():
    with pytest.raises(SourceError, match="not an RSS/Atom feed"):
        rss_fetch(lambda r: httpx.Response(200, content=b"<html><body>not a feed"))


def test_rss_broken_feed_without_entries_raises():
    # feedparser recognises RSS 2.0 but finds no entries in the broken XML
    body = b'<?xml version="1.0"?><rss version="2.0"><channel><title>T</title><foo>'
    with pytest.raises(SourceError, match="could not be parsed"):
        rss_fetch(lambda r: httpx.Response(200, content=body))


def test_rss_unfollowed_redirect_is_an_error():
    with pytest.raises(httpx.HTTPStatusError):
        rss_fetch(lambda r: httpx.Response(301, headers={"location": "https://x.example/"}))


# --- Finnhub -------------------------------------------------------------------

@pytest.mark.parametrize("status, msg", [
    (401, "HTTP 401 (check the API key)"),
    (403, "HTTP 403 (check the API key)"),
    (429, "HTTP 429 rate limited"),
])
def test_finnhub_auth_and_rate_limit(status, msg):
    with pytest.raises(SourceError) as ei:
        fh_fetch(lambda r: httpx.Response(status, json={"error": "x"}))
    assert str(ei.value) == msg


def test_finnhub_server_error():
    with pytest.raises(httpx.HTTPStatusError) as ei:
        fh_fetch(lambda r: httpx.Response(502))
    assert describe_error(ei.value) == "HTTP 502"


def test_finnhub_invalid_json():
    with pytest.raises(SourceError, match="invalid JSON"):
        fh_fetch(lambda r: httpx.Response(200, content=b"{not json"))


@pytest.mark.parametrize("body", [b'{"error": "x"}', b'"string"', b"3", b"null"])
def test_finnhub_non_list(body):
    with pytest.raises(SourceError, match="unexpected response shape"):
        fh_fetch(lambda r: httpx.Response(200, content=body))


def test_finnhub_request_shape():
    seen = {}

    def handler(r):
        seen["url"], seen["headers"] = r.url, r.headers
        return httpx.Response(200, json=[
            {"headline": "Dollar <b>slips</b>", "url": "https://n.example/1",
             "datetime": 1765533600, "summary": "s"},
        ])

    res = fh_fetch(handler, cfg=SourceConfig(id="f", outlet="F", kind="finnhub"))
    assert seen["url"].host == "finnhub.io"
    assert seen["url"].params["category"] == "general"  # default category
    assert dict(seen["url"].params) == {"category": "general"}  # no token param
    assert seen["headers"]["x-finnhub-token"] == DUMMY_KEY
    assert [i.title for i in res.items] == ["Dollar slips"]
    assert res.etag is None and res.max_age is None


# --- describe_error / dispatch ---------------------------------------------------

def test_describe_error_kinds():
    req = httpx.Request("GET", f"https://x.example/?token={DUMMY_KEY}")
    assert describe_error(httpx.ReadTimeout("t", request=req)) == "timeout"
    assert describe_error(httpx.ConnectTimeout(f"t {req.url}", request=req)) == "timeout"
    assert describe_error(httpx.ConnectError(f"refused {req.url}", request=req)) == "connection failed"
    assert describe_error(ValueError(f"bad {DUMMY_KEY}")) == "ValueError"
    assert describe_error(SourceError("safe message")) == "safe message"


def test_fetch_source_unknown_kind():
    cfg = SourceConfig(id="x", outlet="X", kind="carrier-pigeon")
    with pytest.raises(SourceError, match="unknown source kind 'carrier-pigeon'"):
        call(lambda c: fetch_source(c, cfg, None, None, NOW, {}), lambda r: httpx.Response(200))


def test_fetch_source_dispatches():
    def handler(r):
        if r.url.host == "finnhub.io":
            assert r.headers["x-finnhub-token"] == DUMMY_KEY
            return httpx.Response(200, json=[])
        return httpx.Response(200, content=FEED)

    res_rss = call(lambda c: fetch_source(c, RSS_CFG, None, None, NOW, {}), handler)
    res_fh = call(lambda c: fetch_source(c, FH_CFG, None, None, NOW, {"finnhub": DUMMY_KEY}),
                  handler)
    assert len(res_rss.items) == 1 and res_fh.items == []


def test_fetch_source_finnhub_without_secret():
    with pytest.raises(SourceError, match="not set"):
        call(lambda c: fetch_source(c, FH_CFG, None, None, NOW, {}),
             lambda r: httpx.Response(200, json=[]))
