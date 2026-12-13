"""Step 3 wiring: stored scores, price reactions, the price tracker, feedback,
the signal / all-headlines split. Headlines are invented; no real network."""

from __future__ import annotations

import asyncio
import json
import sqlite3
from datetime import timedelta

import httpx
import pytest
from fastapi.testclient import TestClient

from meridian import prices, reactions, web
from meridian.config import CONFIG_DIR, SourceConfig
from meridian.db import Database, Reaction
from meridian.embed import HashingEmbedder
from meridian.models import RawHeadline
from meridian.pipeline import Pipeline
from meridian.poller import story_event
from meridian.reactions import ReactionTracker
from meridian.scoring import load_scoring
from meridian.stories import MatchConfig
from meridian.tagging import Instrument
from meridian.web import create_app

from .conftest import NOW, make_settings

INSTRUMENTS = [
    Instrument(id="gold", name="Gold", group="commodities", tier="focus",
               description="gold price", tickers=("GC=F",), keywords=("gold",)),
    Instrument(id="us10y", name="US 10Y", group="yields", tier="focus",
               description="treasury yields", tickers=("^TNX",), keywords=("Treasury", "Fed")),
    Instrument(id="miners", name="Gold miners", group="linked", tier="linked",
               description="gold miners", tickers=("GDX",), keywords=("Newmont",), parents=("gold",)),
    Instrument(id="vstoxx", name="VSTOXX", group="gauges", tier="context",
               description="european volatility", keywords=("VSTOXX",)),
]
SOURCES = [
    SourceConfig(id="fed", outlet="Fed", kind="rss", tier="official"),
    SourceConfig(id="ft", outlet="FT", kind="rss", tier="major"),
    SourceConfig(id="fj", outlet="FinancialJuice", kind="rss", tier="major"),
    SourceConfig(id="blog", outlet="Blog", kind="rss", tier="other"),
]
SCORING = load_scoring(CONFIG_DIR / "scoring.yaml")


@pytest.fixture
def db():
    d = Database(":memory:")
    d.sync_sources(SOURCES)
    yield d
    d.close()


def pipeline(db, scoring=SCORING):
    p = Pipeline(db, HashingEmbedder(), INSTRUMENTS, MatchConfig(), scoring)
    p.warm()
    return p


def add(db, src, title, minutes=0):
    outlet = {s.id: s.outlet for s in SOURCES}.get(src, "A")
    t = NOW + timedelta(minutes=minutes)
    h = RawHeadline(source=src, title=title, url=f"https://{src}.example/{abs(hash(title))}",
                    published=t, fetched=t)
    return db.insert_headlines(outlet, [h])


def chart(t0, before=180, after=40, jump=0.0, step=0.01, start=100.0):
    """Yahoo-style chart JSON: 1-minute closes wiggling by `step`, then `jump` from t0."""
    stamps, closes = [], []
    for i in range(-before, after + 1):
        t = t0 + timedelta(minutes=i)
        stamps.append(int(t.timestamp()))
        closes.append(start + (step if i % 2 else 0.0) + (jump if i >= 0 else 0.0))
    return {"chart": {"result": [{"timestamp": stamps, "indicators": {"quote": [{"close": closes}]}}]}}


# --- database ---------------------------------------------------------------------

def test_old_database_gains_score_columns(tmp_path):
    path = tmp_path / "old.db"
    con = sqlite3.connect(path)
    con.executescript("""
        CREATE TABLE stories (id INTEGER PRIMARY KEY AUTOINCREMENT, first_seen TEXT NOT NULL,
                              lead_headline_id INTEGER NOT NULL);
        INSERT INTO stories (first_seen, lead_headline_id) VALUES ('2026-12-12T10:00:00+00:00', 1);
    """)
    con.commit()
    con.close()
    d = Database(path)
    cols = {r["name"] for r in d._conn.execute("PRAGMA table_info(stories)")}
    assert {"score", "topic", "parts", "novelty"} <= cols
    assert d.unscored_story_ids() == [1]
    d.close()


def test_scores_filter_the_story_lists(db):
    p = pipeline(db)
    add(db, "blog", "Zembla bakery wins award")
    add(db, "fed", "Zembla central bank raises interest rates", 5)
    p.process(db.unassigned_headlines())
    by_title = {v.title: v for v in db.recent_stories()}
    low = by_title["Zembla bakery wins award"]
    assert low.score is not None and low.score < 60 and low.parts["topic"] == 0.3
    high = by_title["Zembla central bank raises interest rates"]
    assert db.recent_stories(min_score=60)[0].id == high.id
    assert [v.id for v in db.recent_stories(below=60)] == [low.id]
    assert db.recent_stories(since=NOW + timedelta(minutes=1)) == [db.get_story(high.id)]


def test_reactions_show_the_latest_window_per_instrument(db):
    db.set_instruments(INSTRUMENTS)
    add(db, "ft", "Gold and Treasury yields jump")
    p = pipeline(db)
    sid = db.recent_stories()[0].id
    db.add_reaction(sid, "gold", 5, 100.0, 101.0, 2.0)
    db.add_reaction(sid, "gold", 30, 100.0, 99.0, 4.0)
    db.add_reaction(sid, "us10y", 5, 4.20, 4.25, 1.0)
    db.add_reaction(sid, "removed", 5, 1.0, 2.0, 1.0)  # no longer in the config
    v = db.get_story(sid)
    assert [(r.instrument_id, r.minutes) for r in v.reactions] == [("gold", 30), ("us10y", 5)]
    assert db.story_reactions(sid)["gold"] == {5: 2.0, 30: 4.0}
    assert p.rescore(sid) > SCORING.threshold - 10
    assert db.get_story(sid).parts["reaction"] == 1.0


@pytest.mark.parametrize("group,base,after,label", [
    ("commodities", 100.0, 101.5, "+1.50%"),
    ("commodities", 100.0, 99.0, "-1.00%"),
    ("yields", 4.20, 4.25, "+5.0bp"),
    ("indices", 0.0, 1.0, "n/a"),
])
def test_reaction_label(group, base, after, label):
    assert Reaction("x", group, 5, base, after, 1.0).label == label


def test_feedback_set_change_clear(db):
    add(db, "ft", "Zembla imposes tariffs on steel")
    pipeline(db)
    sid = db.recent_stories()[0].id
    assert db.set_feedback(sid, "noise", NOW)
    assert db.get_story(sid).feedback == "noise"
    assert db.set_feedback(sid, "useful", NOW)
    assert db.get_story(sid).feedback == "useful"
    assert db.set_feedback(sid, None, NOW)
    assert db.get_story(sid).feedback is None
    assert not db.set_feedback(9999, "noise", NOW)
    with pytest.raises(ValueError):
        db.set_feedback(sid, "spam", NOW)


def test_feedback_summary_counts_outlets_and_topics(db):
    p = pipeline(db)
    add(db, "ft", "Zembla imposes tariffs on steel imports")
    add(db, "fj", "Zembla imposes tariffs on steel imports from Ruritania", 2)
    add(db, "blog", "Zembla bakery wins award", 3)
    p.process(db.unassigned_headlines())
    stories = {v.title: v.id for v in db.recent_stories()}
    tariffs = next(i for t, i in stories.items() if "tariffs" in t)
    db.set_feedback(tariffs, "noise", NOW)
    db.set_feedback(stories["Zembla bakery wins award"], "useful", NOW - timedelta(days=30))  # too old
    out = db.feedback_summary(NOW - timedelta(days=7))
    assert out["topics"] == {"trade_tariffs": {"useful": 0, "noise": 1}}
    assert out["outlets"] == {"FT": {"useful": 0, "noise": 1}, "FinancialJuice": {"useful": 0, "noise": 1}}
    assert db.feedback_summary(NOW + timedelta(days=1)) == {"outlets": {}, "topics": {}}


def test_empty_story_cleanup_removes_its_reactions_and_feedback(db):
    with db._conn:
        db._conn.execute("INSERT INTO stories (id, first_seen, lead_headline_id) VALUES (7, ?, 1)",
                         (NOW.isoformat(),))
        db._conn.execute("INSERT INTO price_reactions VALUES (7, 'gold', 5, 1, 2, 3)")
        db._conn.execute("INSERT INTO feedback VALUES (7, 'noise', ?)", (NOW.isoformat(),))
    assert db.drop_empty_stories() == 1
    assert db._conn.execute("SELECT COUNT(*) FROM price_reactions").fetchone()[0] == 0
    assert db._conn.execute("SELECT COUNT(*) FROM feedback").fetchone()[0] == 0


def test_source_tiers(db):
    assert db.source_tiers()["fed"] == "official"


# --- pipeline ---------------------------------------------------------------------

def test_official_policy_decision_is_a_signal_and_a_blog_rumour_is_not(db):
    p = pipeline(db)
    add(db, "fed", "Fed raises interest rates by 25 basis points")
    add(db, "blog", "Zembla bakery wins award", 1)
    p.process(db.unassigned_headlines())
    s = {v.title: v for v in db.recent_stories()}
    assert s["Fed raises interest rates by 25 basis points"].score >= SCORING.threshold
    assert s["Zembla bakery wins award"].score < SCORING.threshold
    assert s["Fed raises interest rates by 25 basis points"].topic == "central_bank_policy"


def test_a_second_outlet_raises_velocity_and_score(db):
    p = pipeline(db)
    add(db, "ft", "Zembla imposes tariffs on steel imports")
    p.process(db.unassigned_headlines())
    sid = db.recent_stories()[0].id
    first = db.get_story(sid).score
    add(db, "fj", "Zembla imposes tariffs on steel imports from Ruritania", 2)
    p.process(db.unassigned_headlines())
    v = db.get_story(sid)
    assert v.source_count == 2 and v.score > first and v.parts["velocity"] > 0


def test_novelty_counts_only_similar_stories_already_shown(db):
    from meridian.stories import Candidate
    p = pipeline(db)
    vec = p.embedder.encode(["Zembla steel tariffs widen"])[0]
    p.candidates = [Candidate(1, "Zembla steel tariffs widen", vec, NOW)]
    assert p._novelty("Zembla steel tariffs widen again", vec, NOW) == 1.0  # story 1 not shown
    p._scores[1] = SCORING.threshold  # now it is in the signal feed
    assert p._novelty("Zembla steel tariffs widen again", vec, NOW) == 0.0
    # a different figure is new information (e.g. the release after the forecast)
    p.candidates = [Candidate(1, "Zembla CPI expected 2.9%", vec, NOW)]
    assert p._novelty("Zembla CPI 3.1%", vec, NOW) == 1.0
    # outside the matching window: not compared
    p.candidates = [Candidate(1, "Zembla steel tariffs widen", vec, NOW - timedelta(days=2))]
    assert p._novelty("Zembla steel tariffs widen", vec, NOW) == 1.0


def test_warm_scores_stories_stored_before_scoring(db):
    add(db, "ft", "Zembla imposes tariffs on steel")
    pipeline(db)
    sid = db.recent_stories()[0].id
    with db._conn:
        db._conn.execute("UPDATE stories SET score=NULL")
    assert db.unscored_story_ids() == [sid]
    pipeline(db)
    assert db.unscored_story_ids() == []


def test_warm_rescores_recent_stories_after_a_config_change(db, monkeypatch):
    monkeypatch.setattr("meridian.pipeline.utcnow", lambda: NOW + timedelta(hours=1))
    add(db, "ft", "Zembla imposes tariffs on steel")
    pipeline(db)
    sid = db.recent_stories()[0].id
    db.set_score(sid, 1, None, {})  # as if scored with an older scoring.yaml
    pipeline(db)
    assert db.get_story(sid).score > 1


def test_rescore_of_missing_story(db):
    assert pipeline(db).rescore(12345) is None


# --- fetching prices --------------------------------------------------------------

def client_for(handler):
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def run(coro):
    return asyncio.run(coro)


async def _fetch(handler, ticker="^TNX"):
    async with client_for(handler) as c:
        return await prices.fetch_bars(c, ticker)


def test_fetch_bars_encodes_the_ticker():
    seen = []

    def handler(req):
        seen.append(req.url)
        return httpx.Response(200, json=chart(NOW))
    bars = run(_fetch(handler))
    assert len(bars) == 221
    assert seen[0].raw_path.startswith(b"/v8/finance/chart/%5ETNX?")
    assert seen[0].params["interval"] == "1m"


@pytest.mark.parametrize("handler,msg", [
    (lambda r: httpx.Response(404), "HTTP 404"),
    (lambda r: httpx.Response(200, content=b"<html>"), "not JSON"),
    (lambda r: httpx.Response(200, json={"chart": {"result": None}}), "no price data"),
    (lambda r: httpx.Response(200, content=b"x" * (prices.MAX_BODY + 1)), "too large"),
])
def test_fetch_bars_failures(handler, msg):
    with pytest.raises(prices.PriceError, match=msg):
        run(_fetch(handler))


def test_fetch_bars_network_error_and_bad_ticker():
    def boom(req):
        raise httpx.ConnectError("down")
    with pytest.raises(prices.PriceError, match="ConnectError"):
        run(_fetch(boom))
    with pytest.raises(prices.PriceError, match="bad ticker"):
        run(_fetch(boom, "../etc"))


def test_reaction_detail_keeps_the_prices():
    bars = prices.parse_chart(chart(NOW, jump=1.0))
    out = prices.reaction_detail(bars, NOW, (5,))
    assert out[0].minutes == 5 and out[0].after > out[0].base and out[0].ratio == prices.MAX_RATIO


# --- price tracker ----------------------------------------------------------------

def tracked(db, title="Gold jumps as Fed raises interest rates", src="ft"):
    p = pipeline(db)
    add(db, src, title)
    p.process(db.unassigned_headlines())
    sid = db.recent_stories()[0].id
    calls = []

    def rescore(s):
        calls.append(s)
        return p.rescore(s)
    db.sync_sources(SOURCES + [reactions.SOURCE])
    return ReactionTracker(db, SCORING, INSTRUMENTS, rescore), sid, calls


def test_due_lists_elapsed_windows_of_tagged_instruments_with_tickers(db):
    tr, sid, _ = tracked(db, "Gold, Treasury yields, Newmont and VSTOXX after Fed rate hike")
    assert tr.due(NOW + timedelta(minutes=5)) == []  # bar not settled yet
    due = {(iid, m) for _, iid, m in tr.due(NOW + timedelta(minutes=6))}
    assert due == {("gold", 5), ("us10y", 5)}  # linked and ticker-less instruments are left out
    assert len(tr.due(NOW + timedelta(minutes=31))) == 4
    assert tr.due(NOW + timedelta(hours=3)) == []  # too old: given up


def test_stories_that_cannot_reach_the_threshold_are_not_fetched(db):
    tr, sid, _ = tracked(db, "Zembla gold bakery wins award", src="blog")
    v = db.get_story(sid)
    assert not tr.can_reach_threshold(v)
    assert tr.due(NOW + timedelta(minutes=40)) == []
    assert tr.can_reach_threshold(type(v)(**{**v.__dict__, "score": None}))


def test_run_once_stores_reactions_and_rescores(db):
    tr, sid, calls = tracked(db)
    fetched = []

    def handler(req):
        fetched.append(req.url.path)
        return httpx.Response(200, json=chart(NOW, jump=0.5))

    async def go():
        async with client_for(handler) as c:
            return await tr.run_once(c, NOW + timedelta(minutes=31))
    assert run(go()) == {sid}
    assert len(fetched) == 2  # one fetch per ticker, not per window
    assert calls == [sid]
    v = db.get_story(sid)
    assert {r.instrument_id for r in v.reactions} == {"gold", "us10y"}
    assert v.parts["reaction"] == 1.0
    st = {s.id: s for s in db.source_statuses()}["prices_yahoo"]
    assert st.ok and st.items_last_fetch == 2
    assert run(go()) == set()  # nothing left to do


def test_run_once_failure_is_recorded_and_nothing_guessed(db):
    tr, sid, calls = tracked(db)

    async def go():
        async with client_for(lambda r: httpx.Response(503)) as c:
            return await tr.run_once(c, NOW + timedelta(minutes=6))
    assert run(go()) == set()
    st = {s.id: s for s in db.source_statuses()}["prices_yahoo"]
    assert not st.ok and "HTTP 503" in st.last_error
    assert db.get_story(sid).reactions == [] and calls == []


def test_closed_market_is_not_asked_again_for_a_while(db):
    tr, sid, _ = tracked(db)
    fetched = []

    def handler(req):  # newest bar is two hours before the story
        fetched.append(1)
        return httpx.Response(200, json=chart(NOW - timedelta(hours=2), after=0))

    async def go(minutes):
        async with client_for(handler) as c:
            return await tr.run_once(c, NOW + timedelta(minutes=minutes))
    assert run(go(6)) == set() and len(fetched) == 2
    assert run(go(7)) == set() and len(fetched) == 2  # quiet: no new requests
    run(go(6 + 16))
    assert len(fetched) == 4


def test_ticker_limit_per_run(db, monkeypatch):
    monkeypatch.setattr(reactions, "MAX_TICKERS", 1)
    tr, sid, _ = tracked(db)
    fetched = []

    def handler(req):
        fetched.append(1)
        return httpx.Response(200, json=chart(NOW, jump=0.5))

    async def go():
        async with client_for(handler) as c:
            return await tr.run_once(c, NOW + timedelta(minutes=6))
    run(go())
    assert len(fetched) == 1


# --- page, events and feedback API --------------------------------------------------

def factory(db):
    return Pipeline(db, HashingEmbedder(), INSTRUMENTS, MatchConfig(), SCORING)


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setattr(web, "utcnow", lambda: NOW + timedelta(minutes=10))
    return create_app(make_settings(tmp_path, sources=SOURCES), start_polling=False,
                      pipeline_factory=factory)


def fill(app):
    db, p = app.state.db, app.state.pipeline
    add(db, "fed", "Fed raises interest rates by 25 basis points")
    add(db, "blog", "Zembla bakery <b>wins</b> award", 1)
    p.process(db.unassigned_headlines())
    return {v.title: v.id for v in db.recent_stories()}


def test_page_splits_signal_and_all_headlines(app):
    with TestClient(app) as c:
        fill(app)
        html = c.get("/").text
    feed, rest = html.split('id="all-section"')
    assert "Fed raises interest rates" in feed and "bakery" not in feed
    assert "Zembla bakery &lt;b&gt;wins&lt;/b&gt; award" in rest
    assert 'data-verdict="useful"' in html and "Feedback summary" in html
    assert "prices_yahoo" in html  # price check listed in the status footer


def test_empty_signal_feed_says_so(app):
    with TestClient(app) as c:
        html = c.get("/").text
    assert "Nothing important in the last 24 hours." in html


def test_story_event_carries_score_signal_and_moves(app):
    with TestClient(app):
        ids = fill(app)
        db = app.state.db
        sid = ids["Fed raises interest rates by 25 basis points"]
        db.add_reaction(sid, "us10y", 5, 4.20, 4.25, 3.0)
        v = db.get_story(sid)
    e = story_event(v, new=False, threshold=60)
    assert e["signal"] and e["score"] == v.score
    assert e["moves"] == [{"id": "us10y", "label": "+5.0bp", "up": True, "down": False, "minutes": 5}]
    assert story_event(v)["signal"]  # no scoring: everything is shown
    assert not story_event(v, threshold=101)["signal"]


def post(c, body, **headers):
    h = {"content-type": "application/json", **headers}
    return c.post("/api/feedback", content=body if isinstance(body, (bytes, str)) else json.dumps(body), headers=h)


def test_feedback_api(app):
    with TestClient(app) as c:
        sid = next(iter(fill(app).values()))
        r = post(c, {"story": sid, "verdict": "noise"})
        assert r.status_code == 200 and r.json() == {"story": sid, "verdict": "noise"}
        assert app.state.db.get_story(sid).feedback == "noise"
        assert post(c, {"story": sid, "verdict": None}).json()["verdict"] is None
        assert post(c, {"story": 999, "verdict": "noise"}).status_code == 404
        for bad in ({"story": True, "verdict": "noise"}, {"story": "1", "verdict": "noise"},
                    {"story": sid, "verdict": "spam"}, {"story": sid}, [1], "nope"):
            assert post(c, bad).status_code == 400, bad
        assert post(c, b'{"story": 1, "verdict": "' + b"x" * 300 + b'"}').status_code == 413


def test_feedback_api_refuses_cross_site_requests(app):
    with TestClient(app) as c:
        sid = next(iter(fill(app).values()))
        ok = {"story": sid, "verdict": "noise"}
        assert c.post("/api/feedback", data={"story": sid, "verdict": "noise"}).status_code == 415
        assert post(c, ok, origin="https://evil.example").status_code == 403
        assert post(c, ok, **{"sec-fetch-site": "cross-site"}).status_code == 403
        assert post(c, ok, origin="http://testserver", **{"sec-fetch-site": "same-origin"}).status_code == 200
        assert app.state.db.get_story(sid).feedback == "noise"


def test_summary_page(app):
    with TestClient(app) as c:
        ids = fill(app)
        empty = c.get("/summary").text
        assert "No clicks in the last 7 days." in empty
        post(c, {"story": ids["Zembla bakery <b>wins</b> award"], "verdict": "noise"})
        html = c.get("/summary").text
    assert "<td>Blog</td>" in html and "<td>none</td>" in html


def test_price_loop_publishes_rescored_stories(tmp_path, monkeypatch):
    monkeypatch.setattr(web, "PRICE_EVERY", 0.01)

    async def no_start(self):
        return None
    monkeypatch.setattr(web.Poller, "start", no_start)
    app = create_app(make_settings(tmp_path, sources=SOURCES), start_polling=True,
                     pipeline_factory=factory)
    sent, runs = [], []

    async def fake_run(client, now):
        runs.append(now)
        if len(runs) == 1:
            raise RuntimeError("boom")  # logged; the loop goes on
        if len(runs) == 2:
            return {sid, 424242}  # a vanished story is skipped
        return set()

    with TestClient(app) as c:
        sid = next(iter(fill(app).values()))
        app.state.bus.publish = sent.append
        app.state.tracker.run_once = fake_run
        for _ in range(200):
            if len(runs) >= 3:
                break
            c.get("/api/status")
            asyncio.run(asyncio.sleep(0.01))
    kinds = [e["type"] for e in sent]
    assert "story" in kinds and "status" in kinds
    assert all(e["new"] is False for e in sent if e["type"] == "story")


def test_failed_pipeline_start_also_stops_the_price_check(tmp_path, monkeypatch):
    def broken(db):
        p = factory(db)
        p.warm = lambda: (_ for _ in ()).throw(RuntimeError("no model"))
        return p
    app = create_app(make_settings(tmp_path, sources=SOURCES), start_polling=False, pipeline_factory=broken)
    with TestClient(app) as c:
        assert app.state.tracker is None
        assert "Nothing important" not in c.get("/").text  # plain headline mode


# --- review fixes -------------------------------------------------------------------

def test_window_is_not_measured_before_the_data_reaches_its_end():
    bars = prices.parse_chart(chart(NOW, after=3, jump=1.0))  # feed lags: last bar t0+3
    assert prices.window_prices(bars, NOW, 5) is None
    assert prices.reaction_detail(bars, NOW, (5,)) == []
    assert prices.window_prices([], NOW, 5) is None


def test_failing_ticker_backs_off_and_partial_failure_is_shown(db):
    tr, sid, _ = tracked(db)
    fetched = []

    def handler(req):
        fetched.append(req.url.path)
        if "TNX" in req.url.path:
            return httpx.Response(429)
        return httpx.Response(200, json=chart(NOW, jump=0.5))

    async def go(minutes):
        async with client_for(handler) as c:
            return await tr.run_once(c, NOW + timedelta(minutes=minutes))
    assert run(go(6)) == {sid}  # gold measured anyway
    st = {s.id: s for s in db.source_statuses()}["prices_yahoo"]
    assert not st.ok and "HTTP 429" in st.last_error and "1 other ticker(s) OK" in st.last_error
    n = len(fetched)
    run(go(7))
    assert not any("TNX" in f for f in fetched[n:])  # quiet for a while


def test_aged_out_signal_story_moves_to_all_headlines(app, monkeypatch):
    with TestClient(app) as c:
        ids = fill(app)
        sid = ids["Fed raises interest rates by 25 basis points"]
        monkeypatch.setattr(web, "utcnow", lambda: NOW + timedelta(hours=30))
        html = c.get("/").text
        v = app.state.db.get_story(sid)
    feed, rest = html.split('id="all-section"')
    assert "Fed raises interest rates" in rest and "Fed raises interest rates" not in feed
    assert not story_event(v, threshold=60, since=NOW + timedelta(hours=6))["signal"]
    assert story_event(v, threshold=60, since=NOW - timedelta(hours=1))["signal"]


def test_feedback_rejects_out_of_range_story_ids(app):
    with TestClient(app) as c:
        fill(app)
        for sid in (0, -1, 10**30):
            assert post(c, {"story": sid, "verdict": "noise"}).status_code == 400, sid
