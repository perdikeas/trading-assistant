"""Strict mode end to end: code-decided directions stored apart from the
text, the alert labels them "textbook reaction", the market check removes a
direction the market contradicted, and lines from before strict mode are
written again. Mocked HTTP only; headlines are invented."""

from __future__ import annotations

import asyncio
import json
import sqlite3

import httpx
import pytest
from fastapi.testclient import TestClient

from meridian import alerts, assistant, web, why
from meridian.db import Database, Reaction, StoryView
from meridian.poller import story_event
from meridian.web import create_app

from .conftest import NOW, REAL_GENERATE, REAL_SEND, make_settings
from .test_assistant import LATER, SOURCES, factory, handle, score, story, worker

HOT_FORM = {"event": "inflation", "economy": "US", "surprise": "above"}


@pytest.fixture(autouse=True)
def real_http_functions(monkeypatch):
    monkeypatch.setattr(why, "generate", REAL_GENERATE)
    monkeypatch.setattr(assistant, "send_telegram", REAL_SEND)


@pytest.fixture
def db():
    from .test_assistant import TELEGRAM_SOURCE, ollama_source
    d = Database(":memory:")
    d.sync_sources(SOURCES + [ollama_source(why.WhyConfig()), TELEGRAM_SOURCE])
    yield d
    d.close()


class Model:
    def __init__(self, form):
        self.form, self.sent = form, []

    def __call__(self, req):
        if req.url.host == "127.0.0.1":
            prompt = json.loads(req.content)["prompt"]
            reply = self.form if prompt.startswith("Three questions") else dict(self.form, channel="x")
            return httpx.Response(200, json={"response": json.dumps(reply)})
        self.sent.append(json.loads(req.content)["text"])
        return httpx.Response(200, json={"ok": True, "result": {}})


def test_directed_line_is_stored_apart_and_alert_says_textbook(db):
    sid = story(db, "US CPI hotter than expected")
    score(db, sid, 85)
    fake = Model(HOT_FORM)
    handle(worker(db), fake, sid)
    v = db.get_story(sid)
    assert v.why == "US inflation above expectations" and v.why_moves == {"us10y": "up"}
    assert v.why_status == "ok" and v.why_line == "US inflation above expectations → us10y up."
    assert len(fake.sent) == 1
    assert "Interpretation (textbook reaction): US inflation above expectations → us10y up." in fake.sent[0]


def test_model_disagreeing_means_no_direction_and_plain_label(db):
    sid = story(db, "US CPI hotter than expected")
    score(db, sid, 85)
    fake = Model(dict(HOT_FORM, surprise="none"))
    handle(worker(db), fake, sid)
    v = db.get_story(sid)
    assert v.why == "x" and v.why_moves == {}
    assert "Interpretation: x" in fake.sent[0] and "textbook" not in fake.sent[0]


def view(moves, reactions):
    return StoryView(id=1, first_seen=NOW, title="t", url="u", headline_count=1, source_count=1,
                     headlines=[], tags=[], max_headline_id=1, why="US inflation above expectations",
                     why_moves=moves, all_reactions=reactions)


def rx(iid, base, after, ratio, minutes=5, group="yields"):
    return Reaction(iid, group, minutes, base, after, ratio)


def test_market_check_removes_only_contradicted_directions():
    moves = {"us10y": "up", "eurusd": "down"}
    assert view(moves, []).why_line == "US inflation above expectations → us10y up, eurusd down."
    # with the move, or against it but within the usual move: kept
    ok = [rx("us10y", 4.0, 4.1, 3.0), rx("eurusd", 1.10, 1.101, 0.5, group="fx_crypto")]
    assert view(moves, ok).market_disagreed() == []
    # against it by more than the usual move, in any window: removed
    bad = [rx("us10y", 4.0, 4.1, 3.0), rx("eurusd", 1.10, 1.11, 1.0, minutes=30, group="fx_crypto")]
    v = view(moves, bad)
    assert v.market_disagreed() == ["eurusd"]
    assert v.why_line == "US inflation above expectations → us10y up."
    both = [rx("us10y", 4.0, 3.9, 2.0), rx("eurusd", 1.10, 1.11, 2.0, group="fx_crypto")]
    assert view(moves, both).why_line == "US inflation above expectations"
    assert view({}, both).market_disagreed() == []
    assert view(moves, []).why_line and StoryView(
        id=1, first_seen=NOW, title="t", url="u", headline_count=1, source_count=1, headlines=[],
        tags=[], max_headline_id=1).why_line is None


def test_market_check_reaches_page_and_live_event(tmp_path, monkeypatch):
    monkeypatch.setattr(web, "utcnow", lambda: LATER)
    app = create_app(make_settings(tmp_path, sources=SOURCES), start_polling=False,
                     pipeline_factory=factory)
    with TestClient(app) as c:
        d = app.state.db
        sid = story(d, "US CPI hotter than expected")
        d.set_why(sid, "US inflation above expectations", "ok", {"us10y": "up"})
        page = c.get("/").text
        assert "US inflation above expectations" in page and "us10y ▲" in page and "dir gone" not in page
        d.add_reaction(sid, "us10y", 5, 4.0, 3.9, 2.0)
        html = c.get("/").text
        ev = story_event(d.get_story(sid))
    assert '<span class="dir gone"' in html and "(market disagreed: us10y)" in html
    assert ev["why"] == "US inflation above expectations" and ev["why_note"] == "market disagreed: us10y"
    assert ev["why_text"] == "US inflation above expectations"
    assert ev["why_moves"] == [{"id": "us10y", "dir": "up", "gone": True}] and ev["alerted"] is False


def test_stored_moves_that_are_malformed_count_as_none(db):
    sid = story(db, "US CPI hotter than expected")
    for raw in ("not json", '["up"]', '{"us10y": "sideways", "x": "down"}'):
        db._conn.execute("UPDATE stories SET why='t', why_moves=? WHERE id=?", (raw, sid))
        assert db.get_story(sid).why_moves == ({"x": "down"} if "sideways" in raw else {})


def test_lines_from_before_strict_mode_are_cleared(tmp_path):
    path = tmp_path / "old.db"
    Database(path).close()
    con = sqlite3.connect(path)
    con.execute("ALTER TABLE stories DROP COLUMN why_moves")
    con.execute("INSERT INTO stories (id, first_seen, lead_headline_id, why, why_status) VALUES (7, '2026-01-01T00:00:00+00:00', 1, "
                "'RBA hike → audusd down.', 'ok')")
    con.commit()
    con.close()
    d = Database(path)
    row = d._conn.execute("SELECT why, why_status, why_moves FROM stories WHERE id=7").fetchone()
    assert tuple(row) == (None, None, None)
    d.close()
    # a database already in strict mode keeps its lines
    d = Database(path)
    d._conn.execute("UPDATE stories SET why='kept', why_status='ok' WHERE id=7")
    d._conn.commit()
    d.close()
    d = Database(path)
    assert d._conn.execute("SELECT why FROM stories WHERE id=7").fetchone()[0] == "kept"
    d.close()


def test_alert_label():
    text = alerts.format_message(85, ["us10y"], "t", "https://x.example", "a → us10y up.", textbook=True)
    assert "Interpretation (textbook reaction): a → us10y up." in text
    assert "Interpretation: a" in alerts.format_message(85, ["us10y"], "t", "https://x.example", "a")


def test_the_worker_runs_the_real_reading_on_story_headlines(db):
    # two outlets, same story: both headlines are read and must agree
    sid = story(db, "US CPI hotter than expected")
    a = worker(db, creds=None)
    handle(a, Model(HOT_FORM), sid)
    assert db.get_story(sid).why_moves == {"us10y": "up"}
    assert asyncio.iscoroutinefunction(why.write_line)
