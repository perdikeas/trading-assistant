"""Stories on the page and over SSE: a repeat updates the existing story,
it never shows up as a new item."""

from __future__ import annotations

import asyncio
import json
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from meridian import web
from meridian.embed import HashingEmbedder
from meridian.models import RawHeadline
from meridian.pipeline import Pipeline
from meridian.poller import story_event
from meridian.stories import MatchConfig
from meridian.tagging import Instrument
from meridian.web import create_app

from .conftest import NOW

INSTRUMENTS = [Instrument(id="gold", name="Gold", group="commodities", tier="focus",
                          description="gold price", keywords=("gold",))]


def factory(db):
    return Pipeline(db, HashingEmbedder(), INSTRUMENTS, MatchConfig())


def raw(src, title, minutes=0, url=None):
    t = NOW + timedelta(minutes=minutes)
    return RawHeadline(source=src, title=title, url=url or f"https://{src}.example/{abs(hash(title))}",
                       published=t, fetched=t)


@pytest.fixture
def app(settings, monkeypatch):
    monkeypatch.setattr(web, "utcnow", lambda: NOW)
    return create_app(settings, start_polling=False, pipeline_factory=factory)


def test_page_shows_one_row_per_story(app):
    db = app.state.db
    with TestClient(app) as c:
        p = app.state.pipeline
        p.process(db.insert_headlines("A", [raw("rss_a", "Gold hits record high on safe-haven demand")]))
        p.process(db.insert_headlines("B", [raw("rss_b", "Gold hits record high on safe-haven buying", 3)]))
        html = c.get("/").text
    assert html.count('class="story') == 1
    assert "2 sources" in html
    assert "Gold hits record high on safe-haven demand" in html  # lead
    assert "Gold hits record high on safe-haven buying" in html  # inside the details
    assert 'data-tier="focus"' in html and ">gold<" in html


def test_page_escapes_story_titles(app):
    db = app.state.db
    with TestClient(app) as c:
        app.state.pipeline.process(db.insert_headlines("A", [raw("rss_a", "<script>alert(1)</script> gold")]))
        html = c.get("/").text
    assert "<script>alert(1)</script>" not in html
    assert "&lt;script&gt;" in html


def test_warm_runs_at_startup_and_files_backlog(app):
    db = app.state.db
    db.insert_headlines("A", [raw("rss_a", "Gold hits record high")])
    with TestClient(app):
        assert db.unassigned_headlines() == []
        assert len(db.recent_stories()) == 1


def test_story_event_marks_new_and_update(app):
    db = app.state.db
    with TestClient(app):
        p = app.state.pipeline
        [sid] = p.process(db.insert_headlines("A", [raw("rss_a", "Gold hits record high on safe-haven demand")]))
        first = story_event(db.get_story(sid))
        p.process(db.insert_headlines("B", [raw("rss_b", "Gold hits record high on safe-haven buying", 3)]))
        second = story_event(db.get_story(sid))
    assert first["type"] == "story" and first["new"] is True
    assert second["new"] is False and second["sources"] == 2 and second["story"] == sid
    assert second["id"] > first["id"]  # SSE id = newest headline id in the story
    assert [h["outlet"] for h in second["headlines"]] == ["A", "B"]
    assert second["tags"] == [{"id": "gold", "tier": "focus"}]


def test_stream_replays_stories(app):
    db = app.state.db

    class FakeRequest:
        headers = {}
        query_params = {"after": "0"}

        async def is_disconnected(self):
            return True

    with TestClient(app):
        app.state.pipeline.process(db.insert_headlines("A", [raw("rss_a", "Gold hits record high")]))
        route = next(r for r in app.routes if getattr(r, "path", "") == "/stream")

        async def run():
            resp = await route.endpoint(FakeRequest())
            return [chunk async for chunk in resp.body_iterator]

        chunks = asyncio.run(run())
    story = [c for c in chunks if '"story"' in c]
    assert story and story[0].startswith("id: ")
    payload = json.loads(story[0].split("data: ", 1)[1])
    assert payload["title"] == "Gold hits record high"


def test_poller_publishes_story_events(app):
    db = app.state.db
    bus, poller = app.state.bus, app.state.poller
    with TestClient(app):
        q = bus.subscribe()
        new = db.insert_headlines("A", [raw("rss_a", "Gold hits record high")])
        asyncio.run(poller.publish_new(new))
        events = []
        while not q.empty():
            events.append(q.get_nowait())
    assert [e["type"] for e in events] == ["story"]
    assert events[0]["new"] is True


def test_pipeline_failure_falls_back_to_headlines(app, caplog):
    db = app.state.db
    bus, poller = app.state.bus, app.state.poller
    with TestClient(app):
        def boom(_):
            raise RuntimeError("model crashed")

        app.state.pipeline.process = boom
        q = bus.subscribe()
        asyncio.run(poller.publish_new(db.insert_headlines("A", [raw("rss_a", "Gold up")])))
        events = [q.get_nowait() for _ in range(q.qsize())]
    assert [e["type"] for e in events] == ["headline"]  # never lose a headline
    assert "story pipeline failed" in caplog.text


def test_rows_carry_their_tags_for_filtering(app):
    db = app.state.db
    with TestClient(app) as c:
        app.state.pipeline.process(db.insert_headlines("A", [raw("rss_a", "Gold hits record high")]))
        html = c.get("/").text
    assert 'data-tags="gold"' in html
    assert '<button type="button" class="tag" data-tier="focus" data-tag="gold">gold</button>' in html
    assert 'id="tag-filter"' in html
