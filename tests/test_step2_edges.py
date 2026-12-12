"""Edge cases for step 2 (stories): database migration, pipeline warm-up,
lead changes, tag storage, live/replayed story events. Headlines are invented."""

from __future__ import annotations

import asyncio
import json
import sqlite3
from datetime import timedelta

import numpy as np
import pytest
from fastapi.testclient import TestClient

from meridian.config import SourceConfig
from meridian.db import Database
from meridian.embed import HashingEmbedder
from meridian.models import RawHeadline
from meridian.pipeline import Pipeline
from meridian.stories import MatchConfig
from meridian.tagging import Instrument
from meridian.text import numbers_conflict, value_numbers
from meridian.web import create_app

from .conftest import NOW, make_settings

GOLD = Instrument(id="gold", name="Gold", group="commodities", tier="focus",
                  description="gold price", keywords=("gold",))
OIL = Instrument(id="wti", name="WTI", group="commodities", tier="focus",
                 description="oil price", keywords=("oil",))
INSTRUMENTS = [GOLD, OIL]
SOURCES = [SourceConfig(id=s, outlet=o, kind="rss") for s, o in (("a", "A"), ("b", "B"))]

STORY_1 = "Freedonia parliament passes stopgap budget, averting closure"
STORY_1B = "Freedonia parliament passes budget, averting government closure"


def raw(src, title, minutes=0, fetched_minutes=None, url=None):
    t = NOW + timedelta(minutes=minutes)
    f = NOW + timedelta(minutes=fetched_minutes if fetched_minutes is not None else minutes)
    return RawHeadline(source=src, title=title, url=url or f"https://{src}.example/{abs(hash(title))}",
                       published=t, fetched=f)


@pytest.fixture
def db():
    d = Database(":memory:")
    d.sync_sources(SOURCES)
    yield d
    d.close()


def pipeline(db, embedder=None, instruments=INSTRUMENTS):
    p = Pipeline(db, embedder or HashingEmbedder(), instruments, MatchConfig())
    p.warm()
    return p


def columns(path, table):
    con = sqlite3.connect(path)
    try:
        return {r[1] for r in con.execute(f"PRAGMA table_info({table})")}
    finally:
        con.close()


# --- migration of step-1 databases ------------------------------------------------

STEP1_SOURCES = """
CREATE TABLE sources (id TEXT PRIMARY KEY, outlet TEXT NOT NULL, kind TEXT NOT NULL,
  tier TEXT NOT NULL, url TEXT, last_attempt TEXT, last_success TEXT, last_error TEXT,
  consecutive_failures INTEGER NOT NULL DEFAULT 0, items_last_fetch INTEGER,
  etag TEXT, last_modified TEXT, next_allowed TEXT);
INSERT INTO sources (id, outlet, kind, tier) VALUES ('a', 'A', 'rss', 'major');
"""
ROWS = """
INSERT INTO headlines (id, source_id, outlet, title, title_norm, url, published, fetched)
  VALUES (7, 'a', 'A', 'Gold hits record high', 'gold hits record high', 'https://a.example/1',
          '2026-12-12T10:00:00+00:00', '2026-12-12T10:01:00+00:00');
INSERT INTO headlines (id, source_id, outlet, title, title_norm, url, published, fetched)
  VALUES (9, 'a', 'A', 'Oil slides on demand worries', 'oil slides on demand worries',
          'https://a.example/2', NULL, '2026-12-12T11:00:00+00:00');
"""

OLD_UNIQUE = """
CREATE TABLE headlines (id INTEGER PRIMARY KEY AUTOINCREMENT, source_id TEXT NOT NULL REFERENCES sources(id),
  outlet TEXT NOT NULL, title TEXT NOT NULL, title_norm TEXT NOT NULL,
  url TEXT NOT NULL UNIQUE, summary TEXT NOT NULL DEFAULT '', published TEXT,
  fetched TEXT NOT NULL, UNIQUE (outlet, title_norm));
CREATE INDEX idx_headlines_seen ON headlines(fetched);
"""
INTERMEDIATE = """
CREATE TABLE headlines (id INTEGER PRIMARY KEY AUTOINCREMENT, source_id TEXT NOT NULL REFERENCES sources(id),
  outlet TEXT NOT NULL, title TEXT NOT NULL, title_norm TEXT NOT NULL,
  url TEXT NOT NULL UNIQUE, summary TEXT NOT NULL DEFAULT '', published TEXT,
  fetched TEXT NOT NULL, last_seen TEXT);
CREATE INDEX idx_headlines_seen ON headlines(fetched);
CREATE INDEX idx_headlines_title ON headlines(outlet, title_norm);
"""


@pytest.mark.parametrize("schema", [OLD_UNIQUE, INTERMEDIATE], ids=["unique", "last_seen"])
def test_step1_database_migrates_keeping_rows(tmp_path, schema):
    path = tmp_path / "step1.db"
    con = sqlite3.connect(path)
    con.executescript(STEP1_SOURCES + schema + ROWS)
    con.commit()
    con.close()

    d = Database(path)
    d.sync_sources([SourceConfig(id="a", outlet="A", kind="rss")])
    cols = columns(path, "headlines")
    assert {"last_seen", "story_id", "embedding"} <= cols
    assert "active" in columns(path, "sources")
    titles = {h.id: h.title for h in d.recent_headlines()}
    assert titles == {7: "Gold hits record high", 9: "Oil slides on demand worries"}  # ids kept
    assert [h.id for h in d.unassigned_headlines()] == [7, 9]

    # the old rows get filed into stories on first start
    p = Pipeline(d, HashingEmbedder(), INSTRUMENTS, MatchConfig())
    changed = p.warm()
    assert len(changed) == 2 and d.unassigned_headlines() == []
    tags = {s.title: [t.id for t in s.tags] for s in d.recent_stories()}
    assert tags == {"Gold hits record high": ["gold"], "Oil slides on demand worries": ["wti"]}
    d.close()

    con = sqlite3.connect(path)
    idx = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='index'")}
    sql = con.execute("SELECT sql FROM sqlite_master WHERE name='headlines'").fetchone()[0]
    con.close()
    assert {"idx_headlines_seen", "idx_headlines_title", "idx_headlines_story"} <= idx
    assert "UNIQUE (outlet, title_norm)" not in sql

    d = Database(path)  # reopening a migrated database changes nothing
    assert len(d.recent_stories()) == 2 and d.unassigned_headlines() == []
    d.close()


def test_migrated_last_seen_starts_at_fetched(tmp_path):
    path = tmp_path / "step1.db"
    con = sqlite3.connect(path)
    con.executescript(STEP1_SOURCES + OLD_UNIQUE + ROWS)
    con.commit()
    con.close()
    Database(path).close()
    con = sqlite3.connect(path)
    rows = con.execute("SELECT fetched, last_seen, story_id, embedding FROM headlines").fetchall()
    con.close()
    assert all(f == ls and sid is None and emb is None for f, ls, sid, emb in rows)


# --- pipeline warm-up --------------------------------------------------------------

def test_warm_skips_embeddings_of_another_dimension(db):
    p = pipeline(db, embedder=HashingEmbedder(dim=64))
    p.process(db.insert_headlines("A", [raw("a", STORY_1)]))
    assert len(p.candidates) == 1

    p2 = pipeline(db, embedder=HashingEmbedder(dim=128))  # e.g. real model replaced the fallback
    assert p2.candidates == []  # 64-d vectors can't be compared with 128-d ones
    # word statistics are still loaded from the stored titles
    assert p2.idf.n == 1
    # matching keeps working (no crash on shape mismatch)
    p2.process(db.insert_headlines("B", [raw("b", "Oil slides on demand worries", 5)]))
    assert len(db.recent_stories()) == 2


def test_warm_loads_only_stories_inside_the_window(db):
    p = pipeline(db)
    p.process(db.insert_headlines("A", [raw("a", "Gold hits record high")]))
    p.process(db.insert_headlines("A", [raw("a", "Oil slides on demand worries", 30 * 60)]))
    p2 = pipeline(db)
    # keep = 2 x window (24 h) before the newest: the 30-hour-old one is left out
    assert [c.title for c in p2.candidates] == ["Oil slides on demand worries"]


def test_warm_on_empty_database(db):
    p = Pipeline(db, HashingEmbedder(), INSTRUMENTS, MatchConfig())
    assert p.warm() == set() and p.candidates == []


# --- lead headline ----------------------------------------------------------------

def test_earlier_headline_arriving_later_becomes_the_lead(db):
    p = pipeline(db)
    [sid] = p.process(db.insert_headlines("B", [raw("b", STORY_1B, 5)]))
    late = db.insert_headlines("A", [raw("a", STORY_1, 0, fetched_minutes=20)])  # published earlier
    assert p.process(late) == {sid}
    s = db.get_story(sid)
    assert s.title == STORY_1 and s.first_seen == NOW
    assert [h.outlet for h in s.headlines] == ["A", "B"]  # ordered by when it happened


def test_later_headline_never_takes_the_lead(db):
    p = pipeline(db)
    [sid] = p.process(db.insert_headlines("A", [raw("a", STORY_1)]))
    p.process(db.insert_headlines("B", [raw("b", STORY_1B, 5)]))
    s = db.get_story(sid)
    assert s.title == STORY_1 and s.first_seen == NOW


def test_assign_moves_lead_only_for_earlier_time(db):
    [h1, h2] = db.insert_headlines("A", [raw("a", "first", 10), raw("a", "second", 0)])
    sid = db.create_story(h1, b"")
    db.assign(h2.id, sid, h2.seen + timedelta(minutes=30), b"")  # later: lead unchanged
    assert db.get_story(sid).title == "first"
    db.assign(h2.id, sid, h2.seen, b"")  # earlier: becomes the lead
    s = db.get_story(sid)
    assert s.title == "second" and s.first_seen == NOW


def test_assign_same_time_keeps_first_lead(db):
    [h1, h2] = db.insert_headlines("A", [raw("a", "first"), raw("a", "second")])
    sid = db.create_story(h1, b"")
    db.assign(h2.id, sid, h2.seen, b"")
    assert db.get_story(sid).title == "first"


# --- tags --------------------------------------------------------------------------

def _story(db):
    [h] = db.insert_headlines("A", [raw("a", "Something happened")])
    return db.create_story(h, b"")


def test_keyword_tag_replaces_embedding_never_the_reverse(db):
    db.set_instruments(INSTRUMENTS)
    sid = _story(db)
    db.add_story_tags(sid, {"gold": "embedding"})
    assert [(t.id, t.method) for t in db.get_story(sid).tags] == [("gold", "embedding")]
    db.add_story_tags(sid, {"gold": "keyword"})
    assert [(t.id, t.method) for t in db.get_story(sid).tags] == [("gold", "keyword")]
    db.add_story_tags(sid, {"gold": "embedding"})  # must not downgrade
    assert [(t.id, t.method) for t in db.get_story(sid).tags] == [("gold", "keyword")]


def test_add_story_tags_empty_and_repeat(db):
    db.set_instruments(INSTRUMENTS)
    sid = _story(db)
    db.add_story_tags(sid, {})
    assert db.get_story(sid).tags == []
    db.add_story_tags(sid, {"gold": "keyword"})
    db.add_story_tags(sid, {"gold": "keyword"})  # no duplicate row
    assert len(db.get_story(sid).tags) == 1


def test_tags_for_removed_instruments_are_hidden(db):
    db.set_instruments(INSTRUMENTS)
    sid = _story(db)
    db.add_story_tags(sid, {"gold": "keyword", "wti": "keyword", "ghost": "keyword"})
    assert [t.id for t in db.get_story(sid).tags] == ["gold", "wti"]  # unknown id hidden
    db.set_instruments([GOLD])  # oil removed from the config
    assert [t.id for t in db.get_story(sid).tags] == ["gold"]
    db.set_instruments([OIL, GOLD])  # put back: shown again (rows were never deleted)
    assert [t.id for t in db.get_story(sid).tags] == ["gold", "wti"]


def test_removed_keyword_instrument_does_not_hide_embedding_tags(db):
    """If the only keyword tag belongs to a removed instrument, the remaining
    embedding tags are what the story has, so they are shown."""
    db.set_instruments([GOLD])
    sid = _story(db)
    db.add_story_tags(sid, {"ghost": "keyword", "gold": "embedding"})
    assert [(t.id, t.method) for t in db.get_story(sid).tags] == [("gold", "embedding")]


def test_tags_sorted_by_tier_then_id(db):
    insts = [Instrument(id="zz", name="Z", group="indices", tier="focus", description="z"),
             Instrument(id="aa", name="A", group="indices", tier="context", description="a"),
             Instrument(id="mm", name="M", group="linked", tier="linked", description="m",
                        parents=("zz",))]
    db.set_instruments(insts)
    sid = _story(db)
    db.add_story_tags(sid, {"mm": "keyword", "aa": "keyword", "zz": "keyword"})
    assert [t.id for t in db.get_story(sid).tags] == ["zz", "aa", "mm"]


def test_lead_falls_back_to_first_member_if_lead_row_missing(db):
    sid = _story(db)
    [h2] = db.insert_headlines("A", [raw("a", "Second thing", 3)])
    db.assign(h2.id, sid, h2.seen, b"")
    db._conn.execute("UPDATE stories SET lead_headline_id=999 WHERE id=?", (sid,))
    assert db.get_story(sid).title == "Something happened"


# --- text --------------------------------------------------------------------------

@pytest.mark.parametrize("title,expected", [
    ("Inflation 2,5% in November", {"2.5%"}),  # decimal comma
    ("Spending rises by 2,500 bn", {"2500bn"}),  # thousands separator
    ("Rate at 2.50%", {"2.5%"}),
    ("Rate at 3.00%", {"3%"}),
])
def test_value_number_normalisation(title, expected):
    assert value_numbers(title) == expected


def test_decimal_comma_and_point_agree():
    assert not numbers_conflict("Inflation 2,5% in November", "Inflation 2.5% in November")


# --- live and replayed story events -------------------------------------------------

def factory(db):
    return Pipeline(db, HashingEmbedder(), INSTRUMENTS, MatchConfig())


@pytest.fixture
def app(tmp_path):
    srcs = [SourceConfig(id="a", outlet="A", kind="rss", url="https://a.example/rss"),
            SourceConfig(id="b", outlet="B", kind="rss", url="https://b.example/rss")]
    return create_app(make_settings(tmp_path, sources=srcs), start_polling=False,
                      pipeline_factory=factory)


def drain(q):
    return [q.get_nowait() for _ in range(q.qsize())]


def test_two_headlines_of_one_new_story_in_one_batch(app):
    db, bus, poller = app.state.db, app.state.bus, app.state.poller
    with TestClient(app):
        q = bus.subscribe()
        new = db.insert_headlines("A", [raw("a", STORY_1)]) + \
            db.insert_headlines("B", [raw("b", STORY_1B, 2)])
        asyncio.run(poller.publish_new(new))
        events = drain(q)
    assert len(events) == 1  # one story, one row
    e = events[0]
    assert e["type"] == "story" and e["new"] is True and e["count"] == 2 and e["sources"] == 2
    assert e["id"] == max(h.id for h in new)


def test_batch_with_repeat_and_fresh_story(app):
    db, bus, poller = app.state.db, app.state.bus, app.state.poller
    with TestClient(app):
        asyncio.run(poller.publish_new(db.insert_headlines("A", [raw("a", STORY_1)])))
        q = bus.subscribe()
        new = db.insert_headlines("B", [raw("b", STORY_1B, 2),
                                        raw("b", "Gold hits record high on safe-haven demand", 3)])
        asyncio.run(poller.publish_new(new))
        events = drain(q)
    by_title = {e["title"]: e for e in events}
    assert by_title[STORY_1]["new"] is False  # repeat: updates the existing row
    assert by_title["Gold hits record high on safe-haven demand"]["new"] is True
    assert [e["id"] for e in events] == sorted(e["id"] for e in events)  # SSE ids increase


def test_publish_without_pipeline_sends_headlines(tmp_path):
    app = create_app(make_settings(tmp_path), start_polling=False)
    db, bus, poller = app.state.db, app.state.bus, app.state.poller
    with TestClient(app):
        q = bus.subscribe()
        new = db.insert_headlines("Alpha", [raw("rss_a", "later", 5), raw("rss_a", "earlier", 0)])
        asyncio.run(poller.publish_new(new))
        events = drain(q)
    assert [e["title"] for e in events] == ["earlier", "later"]  # oldest first
    assert all(e["type"] == "headline" for e in events)


def _replay(app, headers=None, query=None):
    route = next(r for r in app.routes if getattr(r, "path", None) == "/stream")

    class FakeRequest:
        def __init__(self):
            self.headers = headers or {}
            self.query_params = query or {}

        async def is_disconnected(self):
            return True

    async def run():
        resp = await route.endpoint(FakeRequest())
        return [c async for c in resp.body_iterator]

    chunks = asyncio.run(run())
    return [json.loads(c.split("data: ", 1)[1]) for c in chunks if c.startswith("id: ")], chunks


def test_replay_with_last_event_id_in_stories_mode(app):
    db, p = app.state.db, app.state.pipeline
    with TestClient(app):
        p.process(db.insert_headlines("A", [raw("a", STORY_1)]))
        p.process(db.insert_headlines("A", [raw("a", "Oil slides on demand worries", 1)]))
        seen_id = max(h.id for s in db.recent_stories() for h in s.headlines)
        # while the browser was away: a repeat of story 1 and a brand new story (two outlets)
        p.process(db.insert_headlines("B", [raw("b", STORY_1B, 5)]))
        p.process(db.insert_headlines("A", [raw("a", "Gold hits record high on safe-haven demand", 6)]))
        p.process(db.insert_headlines("B", [raw("b", "Gold hits record high on safe-haven buying", 7)]))
        events, chunks = _replay(app, headers={"last-event-id": str(seen_id)})
    assert chunks[0] == "retry: 5000\n\n"
    titles = [e["title"] for e in events]
    assert titles == [STORY_1, "Gold hits record high on safe-haven demand"]  # by newest headline id
    assert "Oil slides on demand worries" not in titles  # nothing new there
    assert events[0]["new"] is False and events[0]["count"] == 2  # repeat: update in place
    assert events[1]["new"] is True and events[1]["count"] == 2  # missed while away: new
    ids = [int(c.split("\n", 1)[0][4:]) for c in chunks if c.startswith("id: ")]
    assert ids == [e["id"] for e in events] and ids == sorted(ids)


def test_replay_header_wins_over_query(app):
    db, p = app.state.db, app.state.pipeline
    with TestClient(app):
        p.process(db.insert_headlines("A", [raw("a", STORY_1)]))
        last = db.recent_stories()[0].max_headline_id
        events, _ = _replay(app, headers={"last-event-id": str(last)}, query={"after": "0"})
    assert events == []


def test_replay_ignores_bad_last_event_id_in_stories_mode(app):
    db, p = app.state.db, app.state.pipeline
    with TestClient(app):
        p.process(db.insert_headlines("A", [raw("a", STORY_1)]))
        events, _ = _replay(app, headers={"last-event-id": "-1"})
    assert events == []  # invalid id: no replay, never an error


def test_page_last_id_is_newest_headline_in_stories(app):
    db, p = app.state.db, app.state.pipeline
    with TestClient(app) as c:
        p.process(db.insert_headlines("A", [raw("a", STORY_1)]))
        p.process(db.insert_headlines("B", [raw("b", STORY_1B, 5)]))
        newest = db.recent_stories()[0].max_headline_id
        html = c.get("/").text
    assert newest == 2 and f'data-last-id="{newest}"' in html


def test_empty_stories_page(app):
    with TestClient(app) as c:
        html = c.get("/").text
    assert 'data-last-id="0"' in html


def test_embedding_round_trip_is_float32(db):
    p = pipeline(db)
    p.process(db.insert_headlines("A", [raw("a", STORY_1)]))
    [(sid, title, blob, seen)] = db.story_members_since(NOW - timedelta(hours=1))
    vec = np.frombuffer(blob, dtype=np.float32)
    assert vec.shape == (512,) and title == STORY_1 and seen == NOW
    assert np.isclose(np.linalg.norm(vec), 1.0)


# --- review fixes: no empty stories, backlog refiled -------------------------------

def test_story_without_headlines_is_never_shown_and_is_cleaned(db):
    [h] = db.insert_headlines("A", [raw("a", "Lonely headline")])
    with db._lock, db._conn:  # an orphan as an older version or a crash could leave it
        db._conn.execute("INSERT INTO stories (first_seen, lead_headline_id) VALUES (?, ?)",
                         ("2026-12-12T12:00:00+00:00", h.id))
    assert db.recent_stories() == []
    assert db.drop_empty_stories() == 1
    assert db.drop_empty_stories() == 0


def test_create_story_files_the_headline_atomically(db):
    [h] = db.insert_headlines("A", [raw("a", "Lonely headline")])
    sid = db.create_story(h, b"x")
    assert db.headline_story_ids([h.id]) == {h.id: sid}
    assert db.get_story(sid).headline_count == 1


def test_headlines_missed_by_a_failed_run_are_filed_next_time(db):
    p = pipeline(db)
    missed = db.insert_headlines("A", [raw("a", "Gold glitters in Freedonia")])  # process() failed
    p.process(db.insert_headlines("B", [raw("b", "Zembla opens new harbour", 5)]))
    assert db.unassigned_headlines() == []
    assert len(db.recent_stories()) == 2 and missed
