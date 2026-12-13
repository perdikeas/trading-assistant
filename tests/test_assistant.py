"""The worker: why line once per signal story, at most one alert per story,
only focus instruments, quiet hours, stale news, failures shown. Mocked HTTP
only; headlines are invented."""

from __future__ import annotations

import asyncio
import json
from datetime import timedelta

import httpx
import pytest
from fastapi.testclient import TestClient

from meridian import alerts, assistant, web, why
from meridian.alerts import TelegramCreds
from meridian.assistant import Assistant, TELEGRAM_SOURCE, ollama_source
from meridian.config import CONFIG_DIR, SourceConfig
from meridian.db import Database
from meridian.embed import HashingEmbedder
from meridian.models import RawHeadline
from meridian.pipeline import Pipeline
from meridian.scoring import load_scoring
from meridian.stories import MatchConfig
from meridian.tagging import Instrument
from meridian.web import create_app

from .conftest import FAKE_CHANNEL, FAKE_LINE, REAL_GENERATE, REAL_SEND, model_reply  # noqa: F401
from .conftest import NOW, make_settings

TOKEN = "123456:dummy-not-a-real-telegram-token-abcdefghij"
CREDS = TelegramCreds.from_values(TOKEN, "4242")
INSTRUMENTS = [
    Instrument(id="us10y", name="US 10Y yield", group="yields", tier="focus",
               description="treasury yields", keywords=("Fed", "CPI")),
    Instrument(id="eu50", name="Euro Stoxx 50", group="indices", tier="context",
               description="european stocks", keywords=("Zembla",)),
]
SOURCES = [SourceConfig(id="fed", outlet="Fed", kind="rss", tier="official"),
           SourceConfig(id="blog", outlet="Blog", kind="rss", tier="other")]
SCORING = load_scoring(CONFIG_DIR / "scoring.yaml")
# Close to "now": +5 min, outside quiet hours (13:05 Zurich)
LATER = NOW + timedelta(minutes=5)


@pytest.fixture(autouse=True)
def real_http_functions(monkeypatch):
    monkeypatch.setattr(why, "generate", REAL_GENERATE)
    monkeypatch.setattr(assistant, "send_telegram", REAL_SEND)


@pytest.fixture
def db():
    d = Database(":memory:")
    d.sync_sources(SOURCES + [ollama_source(why.WhyConfig()), TELEGRAM_SOURCE])
    yield d
    d.close()


def story(db, title, src="fed"):
    p = Pipeline(db, HashingEmbedder(), INSTRUMENTS, MatchConfig(), SCORING)
    p.warm()
    h = RawHeadline(source=src, title=title, url=f"https://{src}.example/{abs(hash(title))}",
                    published=NOW, fetched=NOW)
    p.process(db.insert_headlines(src, [h]))
    return db.recent_stories()[0].id


class Fake:
    """Mock Ollama and Telegram; records what was asked and sent."""

    def __init__(self, line=FAKE_CHANNEL, moves=None, model_status=200,
                 tg_status=200):
        self.line, self.model_status, self.tg_status = line, model_status, tg_status
        self.prompts, self.sent = [], []
        self.moves = moves  # the model's form; None: the default (no surprise)

    def __call__(self, req):
        if req.url.host == "127.0.0.1":
            self.prompts.append(json.loads(req.content)["prompt"])
            if self.model_status != 200:
                return httpx.Response(self.model_status, json={"error": "model not found"})
            return httpx.Response(200, json={"response": model_reply(self.prompts[-1], self.line, self.moves)})
        assert req.url.host == "api.telegram.org"
        self.sent.append(json.loads(req.content)["text"])
        if self.tg_status != 200:
            return httpx.Response(self.tg_status, json={"ok": False, "description": "Forbidden"})
        return httpx.Response(200, json={"ok": True, "result": {}})


def worker(db, creds=CREDS, alert_cfg=None, published=None):
    return Assistant(db, SCORING, why.WhyConfig(), alert_cfg or why.AlertConfig(), creds,
                     INSTRUMENTS, (published if published is not None else []).append)


def handle(a, fake, sid, now=LATER):
    a.clock = lambda: now

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(fake)) as c:
            await a.handle(c, sid, now)
    asyncio.run(go())


def score(db, sid, value):
    v = db.get_story(sid)
    db.set_score(sid, value, v.topic, v.parts or {})


def status(db, sid):
    return {s.id: s for s in db.source_statuses()}[sid]


# --- why line -------------------------------------------------------------------------

def test_signal_story_gets_a_line_once_and_is_published(db):
    sid = story(db, "Fed raises interest rates; Zembla CPI hotter")
    published, fake = [], Fake()
    a = worker(db, creds=None, published=published)
    handle(a, fake, sid)
    v = db.get_story(sid)
    assert v.why == FAKE_LINE and v.why_status == "ok: no direction (several events)"
    assert published == [sid] and status(db, "ollama").ok
    assert "News: Fed raises interest rates; Zembla CPI hotter" in fake.prompts[0]
    handle(a, fake, sid)
    assert len(fake.prompts) == 2  # one line = two questions, never asked again


def test_story_below_threshold_or_too_old_is_ignored(db):
    sid = story(db, "Zembla bakery wins award", src="blog")
    fake = Fake()
    handle(worker(db), fake, sid)
    sid2 = story(db, "Fed raises interest rates")
    handle(worker(db), fake, sid2, now=NOW + timedelta(hours=30))
    handle(worker(db), fake, 9999)
    assert fake.prompts == [] and fake.sent == []


def test_invented_number_is_rejected_and_not_shown(db):
    sid = story(db, "Fed raises interest rates")
    published = []
    handle(worker(db, creds=None, published=published), Fake(line="Rates to 5.5% → higher US10Y."), sid)
    v = db.get_story(sid)
    assert v.why is None and v.why_status == "rejected: number 5.5 not in the headline"
    assert published == []


def test_untagged_signal_story_gets_no_line(db):
    sid = story(db, "Federal Reserve raises interest rates")
    v = db.get_story(sid)
    with db._conn:
        db._conn.execute("DELETE FROM story_instruments WHERE story_id=?", (sid,))
    fake = Fake()
    handle(worker(db, creds=None), fake, sid)
    assert fake.prompts == [] and db.get_story(sid).why_status == "skipped: no tagged instruments"
    assert v.score >= SCORING.threshold


def test_ollama_down_is_shown_retried_later_and_alert_still_goes(db):
    sid = story(db, "Fed raises interest rates")
    score(db, sid, 85)
    a, fake = worker(db), Fake(model_status=404)
    handle(a, fake, sid)
    st = status(db, "ollama")
    assert not st.ok and "HTTP 404: model not found" in st.last_error
    v = db.get_story(sid)
    assert v.why_status is None  # tried again later
    assert v.alert_status == "sent" and "Interpretation" not in fake.sent[0]
    handle(a, fake, sid + 0, now=LATER + timedelta(seconds=30))
    assert len(fake.prompts) == 1  # failed on the first question; waits WHY_RETRY before asking again
    assert a.sweep(LATER) == 1


# --- alerts ---------------------------------------------------------------------------

def test_alert_sent_once_with_the_line(db):
    sid = story(db, "Fed raises interest rates")
    score(db, sid, 85)
    a, fake = worker(db), Fake()
    handle(a, fake, sid)
    handle(a, fake, sid)
    assert len(fake.sent) == 1
    text = fake.sent[0]
    assert text.startswith("MERIDIAN 85 · us10y") and "Interpretation: " + FAKE_LINE in text
    assert db.get_story(sid).alert_status == "sent" and status(db, "telegram").ok


def test_no_alert_below_alert_score_or_without_settings_or_focus(db):
    sid = story(db, "Fed raises interest rates")
    fake = Fake()
    handle(worker(db), fake, sid)  # signal but below 80
    score(db, sid, 85)
    handle(worker(db, creds=None), fake, sid)
    handle(worker(db, alert_cfg=why.AlertConfig(enabled=False)), fake, sid)
    assert fake.sent == [] and db.get_story(sid).alert_status is None
    sid2 = story(db, "Zembla bourse extends trading hours")  # context instrument only
    score(db, sid2, 90)
    handle(worker(db), fake, sid2)
    assert fake.sent == [] and db.get_story(sid2).alert_status is None


def test_quiet_hours_and_stale_news_are_never_sent_later(db):
    sid = story(db, "Fed raises interest rates")
    score(db, sid, 85)
    a, fake = worker(db, alert_cfg=why.AlertConfig(quiet_start="12:00", quiet_end="14:00")), Fake()
    handle(a, fake, sid)
    assert db.get_story(sid).alert_status == "quiet" and fake.sent == []
    handle(worker(db), fake, sid)
    assert fake.sent == []  # not sent after quiet hours either
    sid2 = story(db, "CPI jumps in Ruritania")
    score(db, sid2, 85)
    handle(worker(db), fake, sid2, now=NOW + timedelta(minutes=61))
    assert db.get_story(sid2).alert_status == "stale" and fake.sent == []


def test_failed_alert_is_recorded_without_the_token(db):
    sid = story(db, "Fed raises interest rates")
    score(db, sid, 85)
    handle(worker(db), Fake(tg_status=403), sid)
    v = db.get_story(sid)
    assert v.alert_status.startswith("failed: Telegram HTTP 403")
    st = status(db, "telegram")
    assert not st.ok and TOKEN not in (st.last_error or "")


# --- worker loop and app --------------------------------------------------------------

def test_run_loop_handles_queue_survives_errors_and_sweeps(db, monkeypatch):
    sid = story(db, "Fed raises interest rates")
    a = worker(db, creds=None)
    seen = []

    async def fake_handle(client, s, now):
        seen.append(s)
        if len(seen) == 1:
            raise RuntimeError("boom")

    monkeypatch.setattr(a, "handle", fake_handle)
    monkeypatch.setattr(assistant, "SWEEP_SECONDS", 0.01)
    a.clock = lambda: LATER

    async def go():
        a.enqueue(sid)
        a.enqueue(sid)  # queued once
        task = asyncio.create_task(a.run(None))
        for _ in range(100):
            await asyncio.sleep(0.01)
            if len(seen) >= 2:
                break
        task.cancel()
    asyncio.run(go())
    assert seen[:2] == [sid, sid]  # second one came from the sweep (no line yet)


def factory(db):
    return Pipeline(db, HashingEmbedder(), INSTRUMENTS, MatchConfig(), SCORING)


def test_app_footer_and_line_on_the_page(tmp_path, monkeypatch):
    monkeypatch.setattr(web, "utcnow", lambda: LATER)
    s = make_settings(tmp_path, sources=SOURCES)
    app = create_app(s, start_polling=False, pipeline_factory=factory)
    with TestClient(app) as c:
        sid = story(app.state.db, "Fed raises interest rates")
        app.state.db.set_why(sid, "Rate <b>hike</b> → higher US10Y.", "ok")
        html = c.get("/").text
    assert "interpretation:" in html and "Rate &lt;b&gt;hike&lt;/b&gt; → higher US10Y." in html
    assert "ollama" in html and "telegram" not in html  # no Telegram settings: not listed
    assert app.state.assistant is not None and not app.state.assistant.alerts_on


def test_app_with_telegram_settings_lists_it_and_bad_ones_are_ignored(tmp_path, caplog):
    import dataclasses
    s = dataclasses.replace(make_settings(tmp_path, sources=SOURCES),
                            telegram_bot_token=TOKEN, telegram_chat_id="4242")
    app = create_app(s, start_polling=False, pipeline_factory=factory)
    assert app.state.assistant.alerts_on
    assert "telegram" in {x.id for x in app.state.db.source_statuses()}
    bad = dataclasses.replace(s, telegram_chat_id="not-a-number", db_path=tmp_path / "b.db")
    app2 = create_app(bad, start_polling=False, pipeline_factory=factory)
    assert not app2.state.assistant.alerts_on
    assert "Telegram alerts off" in caplog.text and TOKEN not in caplog.text


def test_poller_queues_changed_stories(tmp_path):
    app = create_app(make_settings(tmp_path, sources=SOURCES), start_polling=False,
                     pipeline_factory=factory)
    queued = []
    app.state.poller.on_story = queued.append
    with TestClient(app):
        h = RawHeadline(source="fed", title="Fed raises interest rates", url="https://fed.example/1",
                        published=NOW, fetched=NOW)
        new = app.state.db.insert_headlines("Fed", [h])
        asyncio.run(app.state.poller.publish_new(new))
    assert len(queued) == 1
