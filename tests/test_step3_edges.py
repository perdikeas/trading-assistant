"""Step 3 edge cases and failure paths: topic regexes, scoring config, parts,
prices, the reaction tracker, the feedback API, the summary page, the signal
feed boundary and DB re-opening. Headlines are invented; no real network."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from fastapi.testclient import TestClient

from meridian import prices as pr
from meridian import scoring as sc
from meridian import web
from meridian.config import CONFIG_DIR
from meridian.db import Database, Reaction
from meridian.models import RawHeadline
from meridian.poller import story_event
from meridian.reactions import ReactionTracker
from meridian.tagging import Instrument
from meridian.web import create_app

from .conftest import NOW, make_settings
from .test_step3 import (INSTRUMENTS, SCORING, SOURCES, add, chart, client_for, factory,
                         pipeline, run, tracked)

T0 = datetime(2026, 12, 11, 14, 0, tzinfo=timezone.utc)
CFG = sc.load_scoring(CONFIG_DIR / "scoring.yaml")


def one(title, tier="official", outlets=None, novelty=1.0, reactions=None):
    return sc.score(CFG, sc.StoryFacts((title,), (tier,), T0, tuple(outlets or [("A", T0)]),
                                       novelty, reactions or {}))


@pytest.fixture
def db():
    d = Database(":memory:")
    d.sync_sources(SOURCES)
    yield d
    d.close()


# --- topic regexes ------------------------------------------------------------------

@pytest.mark.parametrize("title", [
    "Minutes of the Federal Open Market Committee, December 8-9",
    "Bank of Canada raises the policy rate to 3%",
    "ECB monetary policy decisions",
    "US CPI rises 0.3% in November",
    "Canada CPI rises 2.1% in November",
    "Federal Reserve issues FOMC statement",
    "Swiss National Bank lowers policy rate",
    "RBNZ Monetary Policy Statement",
    "Bank of Japan Statement on Monetary Policy",
    "Minutes of the Monetary Policy Meeting",
    "Monetary Policy Summary, December 2026",
    "Eurozone flash inflation rises",
    "UK unemployment rate falls",
    "US nonfarm payrolls rise 150,000",
    "US PCE price index rises",
    "OPEC+ agrees to extend output cuts",
])
def test_rule6_high_impact_titles_are_high_and_pass_from_an_official_source(title):
    assert sc.topic(CFG, title)[1] == "high"
    assert one(title).total >= CFG.threshold


@pytest.mark.parametrize("title", [
    "WHAT TO WATCH IN ZEMBLA CPI",
    "what to watch in zembla cpi",
    "Why Zembla bonds fell",
    "WHY Zembla bonds fell",
    "Here's what Zembla's budget means",
    "Analysis: Zembla tariffs",
])
def test_low_patterns_ignore_case(title):
    assert sc.topic(CFG, title)[1] == "low"


@pytest.mark.parametrize("title,level", [
    ("Zembla bonds fell: why", "none"),  # ^why only at the start
    ("Zembla asks why bonds fell", "none"),
    ("Whyte Zembla resigns", "none"),  # word boundary after 'why'
    ("Fedora sales soar in Zembla", "none"),  # 'fed' inside a word
    ("Cpis of Zembla", "none"),  # 'cpi' inside a word
    ("Steelwar Zembla", "none"),
    ("Zembla customs duties rise", "high"),
    ("Fed’s Zorn: rates on hold", "high"),  # curly apostrophe in the bank pattern
    ("Fed's Zorn: rates on hold", "high"),
    ("Zembla CPI-linked bonds", "high"),  # hyphen is a boundary
    ("", "none"),
])
def test_topic_boundaries(title, level):
    assert sc.topic(CFG, title)[1] == level


def test_curly_apostrophe_opinion_is_low():
    assert sc.topic(CFG, "Here’s why Zembla bonds fell")[1] == "low"


def test_low_topic_story_gets_the_low_level():
    s = one("What to watch in this week's Zembla CPI", tier="major")
    assert s.topic == "preview_or_opinion"
    assert s.parts["topic"] == CFG.topic_levels["low"]


@pytest.mark.parametrize("title", [
    "Reserve Bank of Australia holds cash rate at 3.60%",
    "RBA cash rate target unchanged",
    "Bank of England maintains Bank Rate at 4%",
    "Bank of Canada holds rates; press conference at 10:30",
    "Zembla central bank press conference: interest rates on hold",
    "Labour Force Survey, November 2026",
    "Australia employment change beats estimates",
    "Tankan survey improves",
])
def test_rule6_releases_reach_the_signal_feed(title):
    assert sc.topic(CFG, title)[1] == "high"
    assert one(title).total >= CFG.threshold


@pytest.mark.parametrize("title", [
    "Canada employment rises by 30,000 in November",
    "Canada adds 30,000 jobs in November",
])
def test_rule6_canadian_jobs_headlines(title):
    assert one(title).total >= CFG.threshold


def test_story_topic_high_beats_low_and_medium():
    titles = ["What to watch in Zembla CPI", "Federal Reserve opens visitor centre",
              "Zembla CPI rises 2.9%"]
    assert sc.story_topic(CFG, titles) == ("data_release", "high")


def test_first_topic_wins_inside_one_headline():
    # a preview is low even though it names CPI (data_release, high)
    assert sc.topic(CFG, "CPI preview: Zembla")[0] == "preview_or_opinion"


# --- scoring config ------------------------------------------------------------------

def write(tmp_path, text):
    p = tmp_path / "s.yaml"
    p.write_text(text, encoding="utf-8")
    return p


@pytest.mark.parametrize("text,err", [
    ("weights:\n", "add up"),  # null weights = all zero
    ("weights: {source: 1.0, topic: 0.5}\n", "add up"),
    ("alert: -1\n", "threshold"),
    ("threshold: 101\n", "threshold"),
    ("topics:\n  - {name: x, level: none, patterns: [a]}\n", "level"),
    ("topics:\n  - {name: x, patterns: [a]}\n", "level"),
])
def test_more_bad_configs(tmp_path, text, err):
    with pytest.raises(ValueError, match=err):
        sc.load_scoring(write(tmp_path, text))


def test_partial_weights_fill_missing_parts_with_zero(tmp_path):
    c = sc.load_scoring(write(tmp_path, "weights: {topic: 0.6, reaction: 0.4}\n"))
    assert c.weights == {"source": 0.0, "topic": 0.6, "novelty": 0.0, "velocity": 0.0, "reaction": 0.4}


def test_empty_file_and_windows_as_ints(tmp_path):
    assert sc.load_scoring(write(tmp_path, "")).threshold == 60
    c = sc.load_scoring(write(tmp_path, "reaction_windows: ['5', 15.0]\n"))
    assert c.reaction_windows == (5, 15)


def test_boundary_thresholds_are_allowed(tmp_path):
    c = sc.load_scoring(write(tmp_path, "threshold: 0\nalert: 100\n"))
    assert (c.threshold, c.alert) == (0, 100)


@pytest.mark.parametrize("text", [
    "novelty_similar: 0.5\nnovelty_distinct: 0.5\n",  # novelty_from_similarity divides by zero
    "weights: {source: 1.5, topic: -0.5}\n",  # adds up to 1 but negative
    "topics:\n  - {name: x, level: high, patterns: []}\n",  # empty regex matches 'A: b'
])
def test_configs_that_should_be_rejected(tmp_path, text):
    with pytest.raises(ValueError):
        sc.load_scoring(write(tmp_path, text))


# --- parts -----------------------------------------------------------------------------

def test_velocity_same_outlet_twice_counts_once():
    outs = [("A", T0), ("A", T0 + timedelta(minutes=1)), ("A", T0 + timedelta(minutes=2))]
    assert sc.velocity_part(CFG, T0, outs) == 0.0


def test_velocity_window_edge_is_inclusive_and_later_outlets_ignored():
    edge = T0 + timedelta(minutes=CFG.velocity_minutes)
    outs = [("A", T0), ("B", edge), ("C", edge + timedelta(seconds=1))]
    assert sc.velocity_part(CFG, T0, outs) == pytest.approx(1 / 3)


def test_velocity_no_outlets_is_zero():
    assert sc.velocity_part(CFG, T0, []) == 0.0


@pytest.mark.parametrize("full", [1, 0])
def test_velocity_full_of_one_or_less(full):
    c = sc.ScoringConfig(velocity_full=full)
    assert sc.velocity_part(c, T0, [("A", T0)]) == 1.0
    assert sc.velocity_part(c, T0, []) == 0.0


@pytest.mark.parametrize("sim,expected", [(1.5, 0.0), (-1.0, 1.0), (0.85, 0.0), (0.50, 1.0)])
def test_novelty_bounds(sim, expected):
    assert sc.novelty_from_similarity(CFG, sim) == pytest.approx(expected)


def test_score_clamps_novelty_and_negative_reactions():
    hi = one("Zembla bakery", novelty=5.0)
    lo = one("Zembla bakery", novelty=-5.0, reactions={"gold": {5: -3.0}})
    assert hi.parts["novelty"] == 1.0 and lo.parts["novelty"] == 0.0
    assert lo.parts["reaction"] == 0.0
    assert 0 <= lo.total <= hi.total <= 100


def test_reaction_part_with_empty_inner_dict():
    assert sc.reaction_part(CFG, {"gold": {}}) == 0.0


# --- prices ------------------------------------------------------------------------------

def yahoo(stamps, closes):
    return {"chart": {"result": [{"timestamp": stamps, "indicators": {"quote": [{"close": closes}]}}]}}


def test_parse_chart_sorts_unsorted_and_skips_none_nan_bool():
    t = int(T0.timestamp())
    data = yahoo([t + 120, t, True, t + 60, t + 180], [3.0, 1.0, 9.0, float("nan"), None])
    assert pr.parse_chart(data) == [(T0, 1.0), (T0 + timedelta(minutes=2), 3.0)]


def test_parse_chart_bool_close_and_int_close():
    t = int(T0.timestamp())
    assert pr.parse_chart(yahoo([t, t + 60], [True, 7])) == [(T0 + timedelta(minutes=1), 7.0)]


def test_parse_chart_missing_quote_list():
    assert pr.parse_chart({"chart": {"result": [{"timestamp": [1], "indicators": {"quote": []}}]}}) == []


def test_close_at_stale_boundary():
    bars = [(T0, 1.0)]
    assert pr.close_at(bars, T0 + pr.STALE) == 1.0
    assert pr.close_at(bars, T0 + pr.STALE + timedelta(seconds=1)) is None


def test_bars_ending_before_the_window_give_no_reaction():
    bars = [(T0 + timedelta(minutes=m), 100.0 + (m % 2)) for m in range(-300, 3)]
    assert pr.window_prices(bars, T0, 5) is None
    assert pr.reaction(bars, T0, (5, 30)) == {}
    assert pr.reaction_detail(bars, T0, (5,)) == []


def test_all_bars_before_the_story_market_closed():
    bars = [(T0 - timedelta(hours=3) + timedelta(minutes=m), 100.0) for m in range(120)]
    assert pr.reaction(bars, T0, (5, 30)) == {}


def test_typical_move_ignores_bars_after_before():
    quiet = [(T0 + timedelta(minutes=m), 100.0) for m in range(-100, 0)]
    wild = [(T0 + timedelta(minutes=m), 100.0 + 10 * (m % 2)) for m in range(0, 300)]
    assert pr.typical_move(quiet + wild, 5, before=T0) == 0.0
    assert pr.typical_move(quiet + wild, 1) > 0


def test_zero_typical_move_with_no_move_is_zero_and_ratio_is_capped():
    flat = [(T0 + timedelta(minutes=m), 100.0) for m in range(-100, 40)]
    w = pr.reaction_detail(flat, T0, (5, 30))
    assert [x.ratio for x in w] == [0.0, 0.0]
    small = [(T0 + timedelta(minutes=m), 100.0 + 0.01 * (m % 2)) for m in range(-100, 0)]
    huge = small + [(T0 + timedelta(minutes=m), 500.0) for m in range(0, 40)]
    assert pr.reaction(huge, T0, (5,)) == {5: pr.MAX_RATIO}


@pytest.mark.parametrize("ticker", ["", "A" * 21, "GC F", "GC=F/../x", "é"])
def test_bad_tickers_are_refused_without_a_request(ticker):
    calls = []

    async def go():
        async with client_for(lambda r: calls.append(r) or httpx.Response(200)) as c:
            return await pr.fetch_bars(c, ticker)
    with pytest.raises(pr.PriceError, match="bad ticker"):
        run(go())
    assert calls == []


def test_fetch_bars_timeout_is_a_price_error():
    def slow(req):
        raise httpx.ReadTimeout("slow")

    async def go():
        async with client_for(slow) as c:
            return await pr.fetch_bars(c, "GC=F")
    with pytest.raises(pr.PriceError, match="ReadTimeout"):
        run(go())


def test_fetch_bars_json_but_all_closes_null():
    t = int(T0.timestamp())

    async def go():
        async with client_for(lambda r: httpx.Response(200, json=yahoo([t], [None]))) as c:
            return await pr.fetch_bars(c, "GC=F")
    with pytest.raises(pr.PriceError, match="no price data"):
        run(go())


@pytest.mark.parametrize("group,base,after,label,up,down", [
    ("yields", 4.25, 4.20, "-5.0bp", False, True),
    ("fx", 1.10, 1.10, "+0.00%", False, False),
])
def test_reaction_labels_and_direction(db, group, base, after, label, up, down):
    r = Reaction("x", group, 5, base, after, 1.0)
    assert r.label == label
    assert (r.after > r.base, r.after < r.base) == (up, down)


# --- reaction tracker ---------------------------------------------------------------------

def test_untagged_story_is_never_fetched(db):
    tr, sid, calls = tracked(db, "Zembla minister resigns over bakery row", src="fed")
    assert db.get_story(sid).tags == []
    fetched = []

    async def go():
        async with client_for(lambda r: fetched.append(1) or httpx.Response(200)) as c:
            return await tr.run_once(c, NOW + timedelta(minutes=40))
    assert run(go()) == set() and fetched == [] and calls == []


def test_tracker_without_any_tickers_does_nothing(db):
    no_ticker = [Instrument(id="gold", name="Gold", group="commodities", tier="focus",
                            description="g", keywords=("gold",))]
    tr = ReactionTracker(db, SCORING, no_ticker, lambda s: None)
    assert tr.tickers == {}
    p = pipeline(db)
    add(db, "fed", "Gold jumps as Zembla central bank raises interest rates")
    p.process(db.unassigned_headlines())
    assert tr.due(NOW + timedelta(minutes=40)) == []


def test_story_with_no_score_is_still_checked(db):
    tr, sid, _ = tracked(db)
    with db._conn:
        db._conn.execute("UPDATE stories SET score=NULL, parts=NULL")
    v = db.get_story(sid)
    assert v.score is None and tr.can_reach_threshold(v)
    assert {iid for _, iid, _ in tr.due(NOW + timedelta(minutes=6))} == {"gold", "us10y"}


def test_can_reach_threshold_counts_reaction_headroom(db):
    tr, sid, _ = tracked(db)
    v = db.get_story(sid)
    need = SCORING.threshold - SCORING.weights["reaction"] * 100
    at = type(v)(**{**v.__dict__, "score": int(need), "parts": {"reaction": 0.0}})
    below = type(v)(**{**v.__dict__, "score": int(need) - 1, "parts": {"reaction": 0.0}})
    full = type(v)(**{**v.__dict__, "score": SCORING.threshold - 1, "parts": {"reaction": 1.0}})
    assert tr.can_reach_threshold(at)
    assert not tr.can_reach_threshold(below)
    assert not tr.can_reach_threshold(full)  # already at full reaction: no headroom


def _partial_handler(fetched):
    def handler(req):
        fetched.append(req.url.raw_path.split(b"?")[0])
        if b"%5ETNX" in req.url.raw_path:
            return httpx.Response(503)
        return httpx.Response(200, json=chart(NOW, jump=0.5))
    return handler


def test_partial_fetch_failure_keeps_the_good_ticker(db):
    tr, sid, calls = tracked(db)
    fetched = []

    async def go(minutes):
        async with client_for(_partial_handler(fetched)) as c:
            return await tr.run_once(c, NOW + timedelta(minutes=minutes))
    assert run(go(31)) == {sid}
    assert {r.instrument_id for r in db.get_story(sid).reactions} == {"gold"}
    assert calls == [sid]
    assert len(fetched) == 2
    fetched.clear()
    assert run(go(32)) == set()  # gold is done; the failing ticker waits QUIET
    assert fetched == []
    assert run(go(31 + 16)) == set()  # after QUIET it is asked again, alone
    assert fetched == [b"/v8/finance/chart/%5ETNX"]


def test_partial_fetch_failure_is_shown_in_the_status(db):
    tr, sid, _ = tracked(db)

    async def go():
        async with client_for(_partial_handler([])) as c:
            return await tr.run_once(c, NOW + timedelta(minutes=31))
    run(go())
    st = {s.id: s for s in db.source_statuses()}["prices_yahoo"]
    assert not st.ok and "^TNX" in st.last_error and "1 other ticker(s) OK" in st.last_error


def test_rescore_failure_for_a_vanished_story_is_harmless(db):
    tr, sid, _ = tracked(db)
    tr.rescore = lambda s: None  # as the pipeline does for a missing story

    async def go():
        async with client_for(lambda r: httpx.Response(200, json=chart(NOW, jump=0.5))) as c:
            return await tr.run_once(c, NOW + timedelta(minutes=6))
    assert run(go()) == {sid}


# --- story events -------------------------------------------------------------------

def test_story_event_unscored_story_is_not_a_signal(db):
    p = pipeline(db)
    add(db, "ft", "Zembla imposes tariffs on steel")
    p.process(db.unassigned_headlines())
    v = db.get_story(db.recent_stories()[0].id)
    unscored = type(v)(**{**v.__dict__, "score": None})
    assert story_event(unscored, threshold=60)["signal"] is False
    assert story_event(unscored)["signal"] is True
    at = type(v)(**{**v.__dict__, "score": 60})
    assert story_event(at, threshold=60)["signal"] is True


# --- web: feedback API, summary, signal boundary -----------------------------------------

@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setattr(web, "utcnow", lambda: NOW + timedelta(minutes=10))
    return create_app(make_settings(tmp_path, sources=SOURCES), start_polling=False,
                      pipeline_factory=factory)


def first_story(app):
    db, p = app.state.db, app.state.pipeline
    add(db, "fed", "Zembla central bank raises interest rates")
    p.process(db.unassigned_headlines())
    return db.recent_stories()[0].id


def post(c, body, **headers):
    h = {"content-type": "application/json", **headers}
    raw = body if isinstance(body, (bytes, str)) else json.dumps(body)
    return c.post("/api/feedback", content=raw, headers=h)


@pytest.mark.parametrize("headers,status", [
    ({"content-type": "application/json; charset=utf-8"}, 200),
    ({"content-type": "application/json ; charset=UTF-8"}, 200),
    ({"content-type": "text/plain"}, 415),
    ({"content-type": "application/jsonx"}, 415),
    ({"content-type": ""}, 415),
    ({"sec-fetch-site": "none"}, 200),  # typed in the address bar / bookmark
    ({"sec-fetch-site": "same-origin"}, 200),
    ({"sec-fetch-site": "same-site"}, 403),  # another port or subdomain
    ({"origin": "null"}, 403),
    ({"origin": "http://testserver:9999"}, 403),
    ({"origin": "https://testserver"}, 200),
    ({"origin": "http://testserver.evil.example"}, 403),
])
def test_feedback_headers(app, headers, status):
    with TestClient(app) as c:
        sid = first_story(app)
        assert post(c, {"story": sid, "verdict": "useful"}, **headers).status_code == status


def test_feedback_without_origin_or_fetch_metadata_is_allowed(app):
    # older browsers and curl send neither; the JSON content type still blocks plain forms
    with TestClient(app) as c:
        sid = first_story(app)
        r = c.post("/api/feedback", content=json.dumps({"story": sid, "verdict": "noise"}),
                   headers={"content-type": "application/json"})
        assert r.status_code == 200
        assert "origin" not in {k.lower() for k in r.request.headers}


@pytest.mark.parametrize("body", [
    b"", b"null", b"{", b'{"story": 1.0, "verdict": "noise"}', b'{"story": NaN, "verdict": "noise"}',
    b'{"story": null, "verdict": "noise"}', b'{"verdict": "noise"}', b'{"story": 1, "verdict": "NOISE"}',
    b'{"story": 1, "verdict": ""}', b'{"story": 1, "verdict": 0}',
])
def test_feedback_bad_bodies(app, body):
    with TestClient(app) as c:
        first_story(app)
        assert post(c, body).status_code == 400


def test_feedback_size_limit_boundary(app):
    with TestClient(app) as c:
        sid = first_story(app)
        base = json.dumps({"story": sid, "verdict": "noise"})
        exact = base[:-1] + " " * (web.MAX_FEEDBACK_BODY - len(base)) + "}"
        assert len(exact) == web.MAX_FEEDBACK_BODY
        assert post(c, exact).status_code == 200
        assert post(c, exact[:-1] + " }").status_code == 413


@pytest.mark.parametrize("story", [-1, 0, 2 ** 63, 2 ** 70])
def test_feedback_out_of_range_story_ids_are_refused(app, story):
    with TestClient(app, raise_server_exceptions=False) as c:
        first_story(app)
        assert post(c, {"story": story, "verdict": "noise"}).status_code == 400


def test_feedback_largest_story_id_is_not_found(app):
    with TestClient(app) as c:
        first_story(app)
        assert post(c, {"story": 2 ** 63 - 1, "verdict": "noise"}).status_code == 404


def test_feedback_get_is_not_allowed(app):
    with TestClient(app) as c:
        assert c.get("/api/feedback").status_code == 405


def test_summary_escapes_outlet_and_topic_names(app):
    with TestClient(app) as c:
        db = app.state.db
        h = RawHeadline(source="blog", title="Zembla bakery wins award",
                        url="https://blog.example/z1", published=NOW, fetched=NOW)
        db.insert_headlines("<script>alert(1)</script>", [h])
        app.state.pipeline.process(db.unassigned_headlines())
        sid = db.recent_stories()[0].id
        db.set_score(sid, 10, '<img src=x onerror="y">', {})
        assert post(c, {"story": sid, "verdict": "noise"}).status_code == 200
        html = c.get("/summary").text
    assert "<script>alert" not in html and "&lt;script&gt;alert(1)&lt;/script&gt;" in html
    assert "<img src=x" not in html and "&lt;img src=x" in html


def test_summary_sorts_by_noise_then_name(app):
    with TestClient(app) as c:
        db, p = app.state.db, app.state.pipeline
        add(db, "ft", "Zembla imposes tariffs on steel")
        add(db, "blog", "Ruritania bakery wins award", 60)
        add(db, "fj", "Ruritania opens a new tram line", 120)
        p.process(db.unassigned_headlines())
        ids = {v.title: v.id for v in db.recent_stories()}
        post(c, {"story": ids["Zembla imposes tariffs on steel"], "verdict": "useful"})
        post(c, {"story": ids["Ruritania bakery wins award"], "verdict": "noise"})
        post(c, {"story": ids["Ruritania opens a new tram line"], "verdict": "noise"})
        html = c.get("/summary").text
    sources = html.split("<h2>Topics</h2>")[0]
    assert sources.index("<td>Blog</td>") < sources.index("<td>FinancialJuice</td>") < sources.index("<td>FT</td>")


def _headline(db, src, title, when):
    outlet = {s.id: s.outlet for s in SOURCES}[src]
    h = RawHeadline(source=src, title=title, url=f"https://{src}.example/{abs(hash(title))}",
                    published=when, fetched=when)
    db.insert_headlines(outlet, [h])


def test_signal_feed_since_boundary(app):
    since = NOW + timedelta(minutes=10) - timedelta(hours=SCORING.feed_hours)
    with TestClient(app) as c:
        db, p = app.state.db, app.state.pipeline
        _headline(db, "fed", "Zembla central bank raises interest rates", since)
        _headline(db, "fed", "Ruritania imposes tariffs on steel imports", since - timedelta(seconds=1))
        p.process(db.unassigned_headlines())
        scores = {v.title: v.score for v in db.recent_stories()}
        assert all(s >= SCORING.threshold for s in scores.values()), scores
        html = c.get("/").text
    feed = html.split('id="all-section"')[0]
    assert "Zembla central bank raises interest rates" in feed
    assert "Ruritania imposes tariffs" not in feed  # one second too old for the signal feed


def test_recent_stories_since_is_inclusive(db):
    p = pipeline(db)
    _headline(db, "fed", "Zembla central bank raises interest rates", NOW)
    p.process(db.unassigned_headlines())
    assert len(db.recent_stories(since=NOW)) == 1
    assert db.recent_stories(since=NOW + timedelta(seconds=1)) == []
    assert len(db.recent_stories(since=NOW + timedelta(microseconds=500))) == 1  # stored to the second


def test_below_includes_unscored_stories(db):
    pipeline(db)
    add(db, "ft", "Zembla imposes tariffs on steel")
    pipeline(db)
    sid = db.recent_stories()[0].id
    with db._conn:
        db._conn.execute("UPDATE stories SET score=NULL")
    assert [v.id for v in db.recent_stories(below=60)] == [sid]
    assert db.recent_stories(min_score=0) == []


# --- database re-opening -----------------------------------------------------------------

def test_opening_the_same_database_twice_keeps_everything(tmp_path):
    path = tmp_path / "m.db"
    d = Database(path)
    d.sync_sources(SOURCES)
    p = pipeline(d)
    add(d, "fed", "Zembla central bank raises interest rates")
    p.process(d.unassigned_headlines())
    sid = d.recent_stories()[0].id
    d.add_reaction(sid, "gold", 5, 1.0, 2.0, 3.0)
    d.set_feedback(sid, "useful", NOW)
    score = d.get_story(sid).score
    d.close()
    for _ in range(2):
        d = Database(path)
        cols = [r["name"] for r in d._conn.execute("PRAGMA table_info(stories)")]
        assert len(cols) == len(set(cols))
        assert {"score", "topic", "parts", "novelty"} <= set(cols)
        d.set_instruments(INSTRUMENTS)
        v = d.get_story(sid)
        assert v.score == score and v.feedback == "useful"
        assert d.story_reactions(sid) == {"gold": {5: 3.0}}
        d.close()


def test_two_open_handles_on_one_file(tmp_path):
    path = tmp_path / "m.db"
    a, b = Database(path), Database(path)
    try:
        a.sync_sources(SOURCES)
        assert b.source_tiers()["fed"] == "official"
    finally:
        a.close()
        b.close()


def test_add_reaction_replaces_the_same_window(db):
    pipeline(db)
    add(db, "ft", "Gold jumps")
    pipeline(db)
    sid = db.recent_stories()[0].id
    db.add_reaction(sid, "gold", 5, 1.0, 2.0, 3.0)
    db.add_reaction(sid, "gold", 5, 1.0, 1.5, 1.0)
    assert db.story_reactions(sid) == {"gold": {5: 1.0}}
