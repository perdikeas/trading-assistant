"""Tests for the fixes from the step 1 pre-push review (written before the fixes)."""

from __future__ import annotations

import asyncio
import os
import sqlite3
from datetime import timedelta

import httpx
import pytest
from fastapi.testclient import TestClient

from meridian import config
from meridian.broadcast import Broadcaster
from meridian.clean import clean_text
from meridian.config import SourceConfig, load_dotenv, load_settings
from meridian.db import Database
from meridian.models import RawHeadline
from meridian.poller import MAX_BACKOFF, Poller
from meridian.sources import SourceError
from meridian.sources import finnhub, rss
from meridian.sources.base import parse_retry_after
from meridian.web import create_app

from .conftest import DUMMY_KEY, NOW, make_settings, mock_client, rss_body


def raw(title, url, fetched=NOW, src="a"):
    return RawHeadline(source=src, title=title, url=url, published=fetched, fetched=fetched)


def make_db():
    db = Database(":memory:")
    db.sync_sources([SourceConfig(id="a", outlet="A", kind="rss")])
    return db


# --- 2. recurring titles ----------------------------------------------------

def test_same_title_reappears_after_window():
    """Central banks reuse titles ("Federal Reserve issues FOMC statement")."""
    db = make_db()
    t = "Federal Reserve issues FOMC statement"
    assert len(db.insert_headlines("A", [raw(t, "https://fed/1", NOW)])) == 1
    later = NOW + timedelta(days=30)
    assert len(db.insert_headlines("A", [raw(t, "https://fed/2", later)])) == 1


def test_same_title_within_window_still_skipped():
    db = make_db()
    db.insert_headlines("A", [raw("Oil jumps", "https://x/1", NOW)])
    soon = NOW + timedelta(hours=47)
    assert db.insert_headlines("A", [raw("oil  JUMPS", "https://x/2", soon)]) == []


def test_same_title_twice_in_one_batch_skipped():
    db = make_db()
    new = db.insert_headlines("A", [raw("Dup", "https://x/1"), raw("Dup", "https://x/2")])
    assert len(new) == 1


def test_old_schema_is_migrated(tmp_path):
    path = tmp_path / "old.db"
    con = sqlite3.connect(path)
    con.executescript("""
        CREATE TABLE sources (id TEXT PRIMARY KEY, outlet TEXT NOT NULL, kind TEXT NOT NULL,
          tier TEXT NOT NULL, url TEXT, last_attempt TEXT, last_success TEXT, last_error TEXT,
          consecutive_failures INTEGER NOT NULL DEFAULT 0, items_last_fetch INTEGER,
          etag TEXT, last_modified TEXT, next_allowed TEXT);
        CREATE TABLE headlines (id INTEGER PRIMARY KEY AUTOINCREMENT, source_id TEXT NOT NULL,
          outlet TEXT NOT NULL, title TEXT NOT NULL, title_norm TEXT NOT NULL,
          url TEXT NOT NULL UNIQUE, summary TEXT NOT NULL DEFAULT '', published TEXT,
          fetched TEXT NOT NULL, UNIQUE (outlet, title_norm));
        INSERT INTO sources (id, outlet, kind, tier) VALUES ('a', 'A', 'rss', 'major');
        INSERT INTO headlines (source_id, outlet, title, title_norm, url, fetched)
          VALUES ('a', 'A', 'T', 't', 'https://x/1', '2026-11-01T00:00:00+00:00');
    """)
    con.commit()
    con.close()
    db = Database(path)
    db.sync_sources([SourceConfig(id="a", outlet="A", kind="rss")])
    assert [h.title for h in db.recent_headlines()] == ["T"]  # data kept
    assert len(db.insert_headlines("A", [raw("T", "https://x/2", NOW)])) == 1  # constraint gone
    db.close()


# --- 13. removed sources disappear from the footer -------------------------

def test_removed_source_hidden_from_status():
    db = make_db()
    db.sync_sources([SourceConfig(id="b", outlet="B", kind="rss")])
    assert [s.id for s in db.source_statuses()] == ["b"]


# --- 9. SSE replay ------------------------------------------------------------

def test_headlines_after():
    db = make_db()
    stored = db.insert_headlines("A", [raw("one", "https://x/1"), raw("two", "https://x/2")])
    assert [h.title for h in db.headlines_after(stored[0].id)] == ["two"]
    assert db.headlines_after(stored[-1].id) == []


def _stream_chunks(app, headers=None, query=""):
    """Run /stream until it has replayed, then disconnect."""
    route = next(r for r in app.routes if getattr(r, "path", None) == "/stream")

    class FakeRequest:
        def __init__(self):
            self.headers = headers or {}
            self.query_params = dict(p.split("=", 1) for p in query.split("&") if p)
            self.calls = 0

        async def is_disconnected(self):
            self.calls += 1
            return self.calls > 1

    async def run():
        resp = await route.endpoint(FakeRequest())
        chunks = []
        async for c in resp.body_iterator:
            chunks.append(c)
            if c.startswith(":"):
                break
        return resp, chunks

    return asyncio.run(run())


@pytest.fixture
def app(tmp_path):
    return create_app(make_settings(tmp_path), start_polling=False)


def test_stream_replays_missed_headlines_from_last_event_id(app, monkeypatch):
    stored = app.state.db.insert_headlines("Alpha", [
        raw("first", "https://x/1", src="rss_a"), raw("second", "https://x/2", src="rss_a")])

    async def instant_timeout(aw, timeout):
        aw.close()
        raise asyncio.TimeoutError
    monkeypatch.setattr(asyncio, "wait_for", instant_timeout)
    _, chunks = _stream_chunks(app, headers={"last-event-id": str(stored[0].id)})
    text = "".join(chunks)
    assert f"id: {stored[1].id}\n" in text and '"second"' in text
    assert '"first"' not in text


def test_stream_replays_from_after_query(app, monkeypatch):
    stored = app.state.db.insert_headlines("Alpha", [raw("first", "https://x/1", src="rss_a")])

    async def instant_timeout(aw, timeout):
        aw.close()
        raise asyncio.TimeoutError
    monkeypatch.setattr(asyncio, "wait_for", instant_timeout)
    _, chunks = _stream_chunks(app, query=f"after={stored[0].id - 1}")
    assert '"first"' in "".join(chunks)


@pytest.mark.parametrize("bad", ["abc", "-5", "", "1e9"])
def test_stream_ignores_bad_last_event_id(app, monkeypatch, bad):
    app.state.db.insert_headlines("Alpha", [raw("first", "https://x/1", src="rss_a")])

    async def instant_timeout(aw, timeout):
        aw.close()
        raise asyncio.TimeoutError
    monkeypatch.setattr(asyncio, "wait_for", instant_timeout)
    _, chunks = _stream_chunks(app, headers={"last-event-id": bad})
    assert '"first"' not in "".join(chunks)  # no replay without a valid id


def test_stream_subscriber_cap(app):
    from meridian import web
    for _ in range(web.MAX_SUBSCRIBERS):
        app.state.bus.subscribe()
    route = next(r for r in app.routes if getattr(r, "path", None) == "/stream")

    class Req:
        headers: dict = {}
        query_params: dict = {}
    resp = asyncio.run(route.endpoint(Req()))
    assert resp.status_code == 503
    assert app.state.bus.count == web.MAX_SUBSCRIBERS  # no extra subscriber added


def test_index_exposes_last_id_for_stream(app):
    stored = app.state.db.insert_headlines("Alpha", [raw("first", "https://x/1", src="rss_a")])
    with TestClient(app) as c:
        body = c.get("/").text
    assert f'data-last-id="{stored[0].id}"' in body


# --- 7. Host header check ---------------------------------------------------

def test_unknown_host_rejected(app):
    with TestClient(app) as c:
        assert c.get("/", headers={"host": "evil.example"}).status_code == 400
        assert c.get("/api/status", headers={"host": "evil.example:8000"}).status_code == 400
        assert c.get("/", headers={"host": "localhost:8000"}).status_code == 200
        assert c.get("/", headers={"host": "127.0.0.1:8000"}).status_code == 200


def test_allowed_hosts_from_env(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "load_dotenv", lambda path: None)
    monkeypatch.setenv("MERIDIAN_HOST", "192.168.1.20")
    monkeypatch.setenv("MERIDIAN_ALLOWED_HOSTS", " meridian.lan , ")
    s = load_settings()
    assert {"localhost", "127.0.0.1", "192.168.1.20", "meridian.lan"} <= set(s.allowed_hosts)
    assert "" not in s.allowed_hosts


def test_wildcard_bind_not_added_to_allowed_hosts(monkeypatch):
    monkeypatch.setattr(config, "load_dotenv", lambda path: None)
    monkeypatch.setenv("MERIDIAN_HOST", "0.0.0.0")
    monkeypatch.delenv("MERIDIAN_ALLOWED_HOSTS", raising=False)
    s = load_settings()
    assert "0.0.0.0" not in s.allowed_hosts and "*" not in s.allowed_hosts


# --- 8. warning when bound to all interfaces ----------------------------------

def test_main_warns_on_wildcard_bind(tmp_path, monkeypatch, caplog):
    from meridian import __main__ as entry
    settings = make_settings(tmp_path)
    object.__setattr__(settings, "host", "0.0.0.0")
    monkeypatch.setattr(entry, "setup_logging", lambda: None)
    monkeypatch.setattr(entry, "load_settings", lambda: settings)
    monkeypatch.setattr(entry, "create_app", lambda s, **k: object())
    monkeypatch.setattr(entry.uvicorn, "run", lambda *a, **k: None)
    with caplog.at_level("WARNING"):
        entry.main()
    assert any("every network" in r.getMessage() for r in caplog.records)


# --- 6. Finnhub never follows redirects ---------------------------------------

def test_finnhub_redirect_not_followed():
    hosts = []

    def handler(req):
        hosts.append(req.url.host)
        if req.url.host == "finnhub.io":
            return httpx.Response(302, headers={"location": "https://evil.example/x"})
        return httpx.Response(200, json=[])

    cfg = SourceConfig(id="f", outlet="Finnhub", kind="finnhub")

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler),
                                     follow_redirects=True) as c:
            await finnhub.fetch(c, cfg, NOW, DUMMY_KEY)
    with pytest.raises(SourceError, match="redirect"):
        asyncio.run(go())
    assert hosts == ["finnhub.io"]


# --- 10. robustness ----------------------------------------------------------

def test_finnhub_bad_rows_skipped_not_fatal():
    data = [
        {"headline": 123, "url": "https://e/1"},
        {"headline": "ok", "url": ["https://e/2"]},
        {"headline": "huge date", "url": "https://e/3", "datetime": 10**20},
        {"headline": "neg date", "url": "https://e/4", "datetime": -10**20},
        {"headline": "string date", "url": "https://e/5", "datetime": "yesterday"},
        {"headline": "good", "url": "https://e/6", "datetime": 1765533600, "summary": None},
    ]
    items = finnhub.parse_news("f", data, NOW)
    titles = {i.title: i for i in items}
    assert set(titles) == {"huge date", "neg date", "string date", "good"}
    assert titles["huge date"].published is None
    assert titles["string date"].published is None
    assert titles["good"].published is not None


def test_rss_html_page_is_an_error():
    page = b"<!DOCTYPE html><html><head><title>Just a moment</title></head><body>x</body></html>"
    with pytest.raises(SourceError, match="not an RSS"):
        rss.parse_feed("s", page, NOW)


def test_plain_text_angle_brackets_kept():
    assert clean_text("EUR/USD < 1.10 while yields > 4%", html=False) == \
        "EUR/USD < 1.10 while yields > 4%"
    # even in HTML mode, only real-looking tags are removed
    assert clean_text("EUR/USD < 1.10 while yields > 4%") == "EUR/USD < 1.10 while yields > 4%"
    assert clean_text("<p>Fed <b class='x'>holds</b></p><br/>") == "Fed holds"


def test_rss_plain_text_title_keeps_brackets():
    body = (b'<?xml version="1.0"?><rss version="2.0"><channel><title>T</title>'
            b"<item><title>S&amp;P &lt; 5000 as yields &gt; 4%</title>"
            b"<link>https://e/1</link></item></channel></rss>")
    [item] = rss.parse_feed("s", body, NOW)
    assert item.title == "S&P < 5000 as yields > 4%"


def test_rss_content_length_too_large_rejected_without_reading(monkeypatch):
    monkeypatch.setattr(rss, "MAX_BYTES", 100)
    cfg = SourceConfig(id="r", outlet="R", kind="rss", url="https://r.example/feed")

    async def go():
        async with mock_client(lambda r: httpx.Response(
                200, headers={"content-length": "5000"}, content=b"x" * 5000)) as c:
            await rss.fetch(c, cfg, None, None, NOW)
    with pytest.raises(SourceError, match="too large"):
        asyncio.run(go())


# --- 12. backoff and Retry-After ---------------------------------------------

@pytest.mark.parametrize("value,expected", [
    ("120", 120), (" 30 ", 30), (None, None), ("", None), ("soon", None), ("-5", None),
    ("Sat, 12 Dec 2026 12:05:00 GMT", 300), ("Sat, 12 Dec 2026 11:00:00 GMT", 0),
    ("Sat, 12 Dec 2026 12:05:00 -0000", None),  # "unknown zone": not trusted
])
def test_parse_retry_after(value, expected):
    assert parse_retry_after(value, NOW) == expected


@pytest.mark.parametrize("status", [429, 503])
def test_rss_retry_after_carried_on_error(status):
    cfg = SourceConfig(id="r", outlet="R", kind="rss", url="https://r.example/feed")

    async def go():
        async with mock_client(lambda r: httpx.Response(status, headers={"retry-after": "900"})) as c:
            await rss.fetch(c, cfg, None, None, NOW)
    with pytest.raises(SourceError) as exc:
        asyncio.run(go())
    assert exc.value.retry_after == 900
    assert str(exc.value) == f"HTTP {status}"


def test_finnhub_retry_after_carried():
    cfg = SourceConfig(id="f", outlet="Finnhub", kind="finnhub")

    async def go():
        async with mock_client(lambda r: httpx.Response(429, headers={"retry-after": "60"})) as c:
            await finnhub.fetch(c, cfg, NOW, DUMMY_KEY)
    with pytest.raises(SourceError) as exc:
        asyncio.run(go())
    assert exc.value.retry_after == 60


def _poller(tmp_path, handler):
    src = SourceConfig(id="rss_a", outlet="Alpha", kind="rss", url="https://a.example/rss")
    s = make_settings(tmp_path, sources=[src])
    db = Database(s.db_path)
    db.sync_sources(s.sources)
    p = Poller(s, db, Broadcaster())
    p.client = mock_client(handler)
    return p, db, src


def test_backoff_grows_and_resets(tmp_path, monkeypatch):
    calls = []
    status = {"code": 500}

    def handler(req):
        calls.append(1)
        if status["code"] == 200:
            return httpx.Response(200, content=rss_body(("t", "https://e/1", "")))
        return httpx.Response(status["code"])
    p, db, src = _poller(tmp_path, handler)
    clock = {"now": NOW}
    monkeypatch.setattr("meridian.poller.utcnow", lambda: clock["now"])

    async def go():
        await p.poll(src)  # failure 1: no extra wait
        assert db.get_cache_headers("rss_a")[2] is None
        await p.poll(src)  # failure 2: wait 2 x interval
        assert db.get_cache_headers("rss_a")[2] == NOW + timedelta(seconds=120)
        await p.poll(src)  # still backing off: no request
        assert len(calls) == 2
        clock["now"] = NOW + timedelta(seconds=121)
        await p.poll(src)  # failure 3: wait 4 x interval
        assert db.get_cache_headers("rss_a")[2] == clock["now"] + timedelta(seconds=240)
        for _ in range(20):  # many failures: capped
            clock["now"] += timedelta(seconds=MAX_BACKOFF + 1)
            await p.poll(src)
        assert db.get_cache_headers("rss_a")[2] == clock["now"] + timedelta(seconds=MAX_BACKOFF)
        status["code"] = 200
        clock["now"] += timedelta(seconds=MAX_BACKOFF + 1)
        await p.poll(src)  # success resets
        assert db.get_cache_headers("rss_a")[2] is None
        assert db.source_statuses()[0].ok
        await p.client.aclose()
    asyncio.run(go())


def test_retry_after_honoured_on_first_failure(tmp_path, monkeypatch):
    p, db, src = _poller(tmp_path, lambda r: httpx.Response(429, headers={"retry-after": "900"}))
    monkeypatch.setattr("meridian.poller.utcnow", lambda: NOW)

    async def go():
        await p.poll(src)
        await p.client.aclose()
    asyncio.run(go())
    assert db.get_cache_headers("rss_a")[2] == NOW + timedelta(seconds=900)


def test_retry_after_capped(tmp_path, monkeypatch):
    p, db, src = _poller(tmp_path, lambda r: httpx.Response(503, headers={"retry-after": "999999"}))
    monkeypatch.setattr("meridian.poller.utcnow", lambda: NOW)

    async def go():
        await p.poll(src)
        await p.client.aclose()
    asyncio.run(go())
    assert db.get_cache_headers("rss_a")[2] == NOW + timedelta(seconds=MAX_BACKOFF)


# --- 14. shutdown waits for a running poll ------------------------------------

def test_stop_waits_for_inflight_poll(tmp_path):
    started, release = asyncio.Event(), None
    order = []

    async def go():
        nonlocal release
        release = asyncio.Event()

        async def slow_handler(req):
            started.set()
            await release.wait()
            return httpx.Response(200, content=rss_body(("t", "https://e/1", "")))
        p, db, src = _poller(tmp_path, lambda r: None)
        p.client = httpx.AsyncClient(transport=httpx.MockTransport(slow_handler))
        p.scheduler.start(paused=True)
        task = asyncio.create_task(p.poll(src))
        await started.wait()
        stopper = asyncio.create_task(p.stop())
        await asyncio.sleep(0.1)
        order.append("stop-pending" if not stopper.done() else "stop-done-early")
        release.set()
        await task
        await asyncio.wait_for(stopper, 2)
        order.append("stopped")
        db.close()
    asyncio.run(go())
    assert order == ["stop-pending", "stopped"]


# --- 14. .env loader ----------------------------------------------------------

def test_dotenv_inline_comment_and_export(tmp_path, monkeypatch):
    for k in ("MT_IC", "MT_EXP", "MT_HASH_Q", "MT_HASH_NOSPACE"):
        monkeypatch.delenv(k, raising=False)
    env = tmp_path / "t.env"
    env.write_text(
        "MT_IC=value # a note\n"
        "export MT_EXP=exported\n"
        'MT_HASH_Q="has # inside" # note\n'
        "MT_HASH_NOSPACE=abc#def\n", encoding="utf-8")
    load_dotenv(env)
    assert os.environ["MT_IC"] == "value"
    assert os.environ["MT_EXP"] == "exported"
    assert os.environ["MT_HASH_Q"] == "has # inside"
    assert os.environ["MT_HASH_NOSPACE"] == "abc#def"
    for k in ("MT_IC", "MT_EXP", "MT_HASH_Q", "MT_HASH_NOSPACE"):
        monkeypatch.delenv(k, raising=False)


def test_dotenv_unterminated_quote(tmp_path, monkeypatch):
    monkeypatch.delenv("MT_UNTERM", raising=False)
    env = tmp_path / "t.env"
    env.write_text('MT_UNTERM="abc\n', encoding="utf-8")
    load_dotenv(env)
    assert os.environ["MT_UNTERM"] == "abc"
    monkeypatch.delenv("MT_UNTERM", raising=False)


def test_stop_without_start(tmp_path):
    """Stopping a poller that never started must not raise."""
    p, db, _ = _poller(tmp_path, lambda r: httpx.Response(200))

    async def go():
        await p.stop()
    asyncio.run(go())
    db.close()


# --- second review -------------------------------------------------------------

def test_replay_sends_newest_when_gap_is_long():
    db = make_db()
    stored = db.insert_headlines("A", [raw(f"h{i}", f"https://x/{i}") for i in range(10)])
    got = db.headlines_after(stored[0].id, limit=3)
    assert [h.title for h in got] == ["h7", "h8", "h9"]  # newest 3, oldest first


def test_title_window_counts_from_last_seen():
    """An item that stays in a feed with a changing URL must never come back as new."""
    db = make_db()
    t = "Gold hits record"
    assert len(db.insert_headlines("A", [raw(t, "https://x/1?utm=a", NOW)])) == 1
    for day in range(1, 6):  # seen again every day with a new tracking URL
        later = NOW + timedelta(days=day)
        assert db.insert_headlines("A", [raw(t, f"https://x/1?utm={day}", later)]) == []
    # gone from the feed for more than 48 h, then a genuinely new item with that title
    back = NOW + timedelta(days=5, hours=49)
    assert len(db.insert_headlines("A", [raw(t, "https://x/2", back)])) == 1


def test_url_repeat_keeps_title_alive():
    db = make_db()
    db.insert_headlines("A", [raw("Steady", "https://x/1", NOW)])
    for day in range(1, 4):  # same URL stays in the feed
        db.insert_headlines("A", [raw("Steady", "https://x/1", NOW + timedelta(days=day))])
    assert db.insert_headlines("A", [raw("Steady", "https://x/9", NOW + timedelta(days=4))]) == []


def test_migration_is_idempotent(tmp_path):
    path = tmp_path / "m.db"
    db = Database(path)
    db.sync_sources([SourceConfig(id="a", outlet="A", kind="rss")])
    db.insert_headlines("A", [raw("T", "https://x/1")])
    db.close()
    for _ in range(2):
        db = Database(path)
        assert [h.title for h in db.recent_headlines()] == ["T"]
        db.close()


@pytest.mark.parametrize("value", ["²", "１２", "٣"])
def test_non_ascii_digits_rejected(app, value, monkeypatch):
    from meridian.sources.base import parse_retry_after as pra
    assert pra(value, NOW) is None
    app.state.db.insert_headlines("Alpha", [raw("first", "https://x/1", src="rss_a")])

    async def instant_timeout(aw, timeout):
        aw.close()
        raise asyncio.TimeoutError
    monkeypatch.setattr(asyncio, "wait_for", instant_timeout)
    resp, chunks = _stream_chunks(app, headers={"last-event-id": value})
    assert resp.status_code == 200 and '"first"' not in "".join(chunks)



def test_no_subscriber_until_stream_starts(app):
    """The slot is taken inside the generator, so a stream cancelled before it
    starts can't leak it."""
    route = next(r for r in app.routes if getattr(r, "path", None) == "/stream")

    class Req:
        headers: dict = {}
        query_params: dict = {}

    async def go():
        resp = await route.endpoint(Req())
        assert app.state.bus.count == 0
        await resp.body_iterator.aclose()
        assert app.state.bus.count == 0
    asyncio.run(go())


def test_stop_cancels_polls_that_outlive_timeout(tmp_path, monkeypatch):
    import meridian.poller as poller_mod
    monkeypatch.setattr(poller_mod, "STOP_TIMEOUT", 0.2)

    async def go():
        hang = asyncio.Event()

        async def handler(req):
            await hang.wait()  # never released
            return httpx.Response(200)
        p, db, src = _poller(tmp_path, lambda r: None)
        p.client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        task = asyncio.create_task(p.poll(src))
        await asyncio.sleep(0.05)
        await asyncio.wait_for(p.stop(), 2)
        assert task.done() and task.cancelled()
        st = {s.id: s for s in db.source_statuses()}["rss_a"]
        assert st.consecutive_failures == 0  # nothing written after cancellation
        db.close()
    asyncio.run(go())


def test_migration_from_intermediate_schema_adds_last_seen(tmp_path):
    """Databases created between the two fixes have no UNIQUE constraint but
    also no last_seen column (this was the owner's local database)."""
    path = tmp_path / "mid.db"
    con = sqlite3.connect(path)
    con.executescript("""
        CREATE TABLE headlines (id INTEGER PRIMARY KEY AUTOINCREMENT, source_id TEXT NOT NULL,
          outlet TEXT NOT NULL, title TEXT NOT NULL, title_norm TEXT NOT NULL,
          url TEXT NOT NULL UNIQUE, summary TEXT NOT NULL DEFAULT '', published TEXT,
          fetched TEXT NOT NULL);
        INSERT INTO headlines (source_id, outlet, title, title_norm, url, fetched)
          VALUES ('a', 'A', 'T', 't', 'https://x/1', '2026-12-12T11:00:00+00:00');
    """)
    con.commit()
    con.close()
    db = Database(path)
    db.sync_sources([SourceConfig(id="a", outlet="A", kind="rss")])
    # fetched is used when last_seen is empty: same title 1 h later is a repeat
    assert db.insert_headlines("A", [raw("T", "https://x/2", NOW)]) == []
    db.close()


def test_failed_migration_rolls_back(tmp_path, monkeypatch):
    path = tmp_path / "old.db"
    con = sqlite3.connect(path)
    con.executescript("""
        CREATE TABLE headlines (id INTEGER PRIMARY KEY AUTOINCREMENT, source_id TEXT NOT NULL,
          outlet TEXT NOT NULL, title TEXT NOT NULL, title_norm TEXT NOT NULL,
          url TEXT NOT NULL UNIQUE, summary TEXT NOT NULL DEFAULT '', published TEXT,
          fetched TEXT NOT NULL, UNIQUE (outlet, title_norm));
        INSERT INTO headlines (source_id, outlet, title, title_norm, url, fetched)
          VALUES ('a', 'A', 'T', 't', 'https://x/1', '2026-11-01T00:00:00+00:00');
    """)
    con.commit()
    con.close()

    def boom(self):
        self._conn.execute("BEGIN")
        self._conn.execute("ALTER TABLE headlines RENAME TO headlines_old")
        raise sqlite3.OperationalError("simulated failure")
    monkeypatch.setattr(Database, "_rebuild_headlines", boom)
    with pytest.raises(sqlite3.OperationalError):
        Database(path)
    con = sqlite3.connect(path)
    names = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert "headlines" in names and "headlines_old" not in names  # rolled back
    assert con.execute("SELECT count(*) FROM headlines").fetchone()[0] == 1
    con.close()
