"""Poller: cache handling, scheduling and published events. No real network."""

from __future__ import annotations

import asyncio
from datetime import timedelta

import httpx
import pytest

from meridian import poller as poller_mod
from meridian.broadcast import Broadcaster
from meridian.config import SourceConfig
from meridian.db import Database
from meridian.poller import MAX_CACHE_WAIT, Poller, headline_event, status_event

from .conftest import NOW, make_settings, mock_client, rss_body

SRC = SourceConfig(id="rss_a", outlet="Alpha", kind="rss", url="https://a.example/rss")

FEED = rss_body(
    ("Newest", "https://a.example/3", "Sat, 12 Dec 2026 11:50:00 GMT"),
    ("Oldest", "https://a.example/1", "Sat, 12 Dec 2026 09:00:00 GMT"),
    ("Middle", "https://a.example/2", "Sat, 12 Dec 2026 10:30:00 GMT"),
)


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setattr(poller_mod, "utcnow", lambda: NOW)
    settings = make_settings(tmp_path, [SRC])
    db = Database(settings.db_path)
    db.sync_sources(settings.sources)
    bus = Broadcaster()
    q = bus.subscribe()
    yield settings, db, bus, q
    db.close()


def drain(q):
    out = []
    while not q.empty():
        out.append(q.get_nowait())
    return out


def run_polls(p: Poller, handler, times=1):
    async def go():
        p.client = mock_client(handler)
        try:
            for _ in range(times):
                await p.poll(SRC)
        finally:
            await p.client.aclose()
    asyncio.run(go())


def test_headline_events_are_published_oldest_first(setup):
    settings, db, bus, q = setup
    run_polls(Poller(settings, db, bus), lambda r: httpx.Response(200, content=FEED))
    events = drain(q)
    titles = [e["title"] for e in events if e["type"] == "headline"]
    assert titles == ["Oldest", "Middle", "Newest"]
    assert events[-1]["type"] == "status"  # status always comes last
    ev = events[0]
    assert set(ev) == {"type", "id", "outlet", "title", "url", "time", "time_utc"}
    assert ev["outlet"] == "Alpha" and ev["url"] == "https://a.example/1"
    assert ev["time_utc"] == "2026-12-12T09:00:00+00:00"
    assert ev["time"] == "12 Dec 10:00"  # Zurich


def test_second_poll_only_publishes_new_headlines(setup):
    settings, db, bus, q = setup
    run_polls(Poller(settings, db, bus), lambda r: httpx.Response(200, content=FEED), times=2)
    headlines = [e for e in drain(q) if e["type"] == "headline"]
    assert len(headlines) == 3
    assert len(db.recent_headlines()) == 3


def test_next_allowed_in_future_skips_request(setup):
    settings, db, bus, q = setup
    db.record_success("rss_a", NOW, 5, None, None, NOW + timedelta(seconds=30))
    calls = []

    def handler(r):
        calls.append(r)
        return httpx.Response(200, content=FEED)

    run_polls(Poller(settings, db, bus), handler)
    assert calls == []
    assert drain(q) == []  # nothing published either


def test_next_allowed_in_past_does_request(setup):
    settings, db, bus, q = setup
    db.record_success("rss_a", NOW, 5, None, None, NOW - timedelta(seconds=1))
    calls = []

    def handler(r):
        calls.append(r)
        return httpx.Response(200, content=FEED)

    run_polls(Poller(settings, db, bus), handler)
    assert len(calls) == 1


@pytest.mark.parametrize("cache_control, expected_wait", [
    ("max-age=300", 300),               # longer than interval: respected
    ("max-age=86400", MAX_CACHE_WAIT),  # capped at 10 minutes
    ("max-age=30", None),               # shorter than interval: ignored
    ("max-age=60", None),               # equal to interval: ignored
    ("no-cache", None),
    (None, None),
])
def test_max_age_sets_next_allowed(setup, cache_control, expected_wait):
    settings, db, bus, q = setup
    headers = {"cache-control": cache_control} if cache_control else {}
    run_polls(Poller(settings, db, bus), lambda r: httpx.Response(200, content=FEED, headers=headers))
    _, _, next_allowed = db.get_cache_headers("rss_a")
    if expected_wait is None:
        assert next_allowed is None
    else:
        assert next_allowed == NOW + timedelta(seconds=expected_wait)


def test_not_modified_path(setup):
    settings, db, bus, q = setup
    seen_headers = []

    def handler(r):
        seen_headers.append(dict(r.headers))
        if len(seen_headers) == 1:
            return httpx.Response(200, content=FEED, headers={
                "etag": '"v1"', "last-modified": "Sat, 12 Dec 2026 11:00:00 GMT"})
        return httpx.Response(304)

    run_polls(Poller(settings, db, bus), handler, times=2)
    assert "if-none-match" not in seen_headers[0]
    assert seen_headers[1]["if-none-match"] == '"v1"'
    assert seen_headers[1]["if-modified-since"] == "Sat, 12 Dec 2026 11:00:00 GMT"
    events = drain(q)
    assert [e["type"] for e in events] == ["headline"] * 3 + ["status", "status"]
    st = db.source_statuses()[0]
    assert st.ok and st.items_last_fetch == 3  # a 304 keeps the previous count
    assert db.get_cache_headers("rss_a")[0] == '"v1"'  # etag kept


def test_failure_is_recorded_and_status_published(setup, caplog):
    settings, db, bus, q = setup
    run_polls(Poller(settings, db, bus), lambda r: httpx.Response(503))
    events = drain(q)
    assert events == [status_event(db)]
    s = events[0]["sources"][0]
    assert s == {"id": "rss_a", "outlet": "Alpha", "ok": False, "error": "HTTP 503",
                 "last_success": "—", "failures": 1}
    assert "source rss_a failed: HTTP 503" in caplog.text


def test_poll_without_client_fails_cleanly(setup):
    settings, db, bus, q = setup
    asyncio.run(Poller(settings, db, bus).poll(SRC))
    st = db.source_statuses()[0]
    assert not st.ok and st.consecutive_failures == 1


def test_status_event_contents(setup):
    settings, db, bus, q = setup
    db.sync_sources(settings.sources + [SourceConfig(id="b_fail", outlet="Beta", kind="rss"),
                     SourceConfig(id="c_new", outlet="Gamma", kind="rss")])
    db.record_success("rss_a", NOW, 2, None, None, None)
    db.record_failure("b_fail", NOW, "timeout")
    db.record_failure("b_fail", NOW, "connection failed")
    ev = status_event(db)
    assert ev["type"] == "status"
    by_id = {s["id"]: s for s in ev["sources"]}
    assert by_id["rss_a"] == {"id": "rss_a", "outlet": "Alpha", "ok": True, "error": None,
                              "last_success": "12 Dec 13:00", "failures": 0}
    assert by_id["b_fail"]["ok"] is False
    assert by_id["b_fail"]["error"] == "connection failed"
    assert by_id["b_fail"]["failures"] == 2
    assert by_id["c_new"] == {"id": "c_new", "outlet": "Gamma", "ok": False, "error": None,
                              "last_success": "—", "failures": 0}


def test_headline_event_uses_fetched_time_for_future_published(setup):
    from meridian.db import StoredHeadline
    h = StoredHeadline(1, "rss_a", "Alpha", "t", "https://a.example/",
                       published=NOW + timedelta(hours=2), fetched=NOW)
    assert headline_event(h)["time_utc"] == "2026-12-12T12:00:00+00:00"


def test_start_schedules_one_staggered_job_per_source_and_stop(tmp_path, monkeypatch):
    sources = [SourceConfig(id=f"s{i}", outlet="O", kind="rss",
                            url=f"https://s{i}.example/", interval=60 + i) for i in range(3)]
    settings = make_settings(tmp_path, sources)
    db = Database(settings.db_path)
    p = Poller(settings, db, Broadcaster())
    fired = []

    async def never_network(cfg):  # guard: a job firing must not hit the network
        fired.append(cfg.id)

    p.poll = never_network  # jobs bind to this before they could ever run
    monkeypatch.setattr(poller_mod, "utcnow", lambda: NOW + timedelta(days=3650))

    async def go():
        await p.start()
        try:
            jobs = sorted(p.scheduler.get_jobs(), key=lambda j: j.id)
            assert p.scheduler.running
            assert p.client is not None and not p.client.is_closed
            assert p.client.headers["user-agent"] == "test-agent"
            return [(j.id, j.args[0].id, j.trigger.interval.total_seconds(),
                     j.next_run_time, j.max_instances, j.coalesce) for j in jobs]
        finally:
            await p.stop()

    jobs = asyncio.run(go())
    base = NOW + timedelta(days=3650)
    assert jobs == [
        (f"s{i}", f"s{i}", 60 + i, base + timedelta(seconds=1 + i), 1, True) for i in range(3)
    ]
    assert fired == []  # first run is far in the future: nothing fired
    assert not p.scheduler.running
    assert p.client.is_closed
    db.close()


def test_stop_without_client(tmp_path):
    settings = make_settings(tmp_path, [])
    db = Database(settings.db_path)
    p = Poller(settings, db, Broadcaster())

    async def go():
        p.scheduler.start()
        await p.stop()

    asyncio.run(go())
    assert p.client is None
    db.close()


def test_cache_headers_for_unknown_source(setup):
    _, db, _, _ = setup
    assert db.get_cache_headers("nope") == (None, None, None)
