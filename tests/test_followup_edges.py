"""Edge cases for the follow-up change: story updates (adds_news, bump_story,
ordering, poller event, assistant sweep, page), OECD monthly yields and the
RBNZ admin/research topic rules. Headlines and names are invented."""

from __future__ import annotations

import asyncio
from datetime import date, timedelta

import httpx
import numpy as np
import pytest
from fastapi.testclient import TestClient

from meridian import market, scoring as sc, yields
from meridian.assistant import Assistant, TELEGRAM_SOURCE, ollama_source
from meridian.config import CONFIG_DIR
from meridian.db import Database, StoryView
from meridian.embed import HashingEmbedder
from meridian.models import RawHeadline
from meridian.pipeline import Pipeline
from meridian.poller import story_event
from meridian.stories import Candidate, IdfStats, MatchConfig, adds_news
from meridian.tagging import Instrument

from . import test_assistant as ta
from .conftest import NOW
from .test_pipeline import SOURCES, add, make_pipeline


def unit(*xs):
    v = np.array(xs, dtype=np.float32)
    return v / np.linalg.norm(v)


BASE = unit(1, 0, 0)
NEAR = unit(0.95, 0.31, 0)
FAR = unit(0.6, 0.8, 0)


def member(title, vec=BASE, toks=None):
    return Candidate(1, title, vec, NOW, toks or set())


def news(title, members, vec=NEAR, idf=None, cfg=None):
    if isinstance(members, str):
        members = [member(members)]
    return adds_news(title, vec, members, idf or IdfStats(), cfg or MatchConfig())


# --- adds_news: figures --------------------------------------------------------------------------

@pytest.mark.parametrize("before,after", [
    ("Zembla CPI rises 3% in November", "Zembla CPI rises 3 percent in November"),
    ("Zembla CPI rises 3% in November", "Zembla CPI rises 3 pct in November"),
    ("Zembla CPI at 2.90% in November", "Zembla CPI at 2.9% in November"),
    ("Zembla factory cuts 1,700 jobs", "Zembla factory cuts 1700 jobs"),
    ("Zembla factory cuts 1,700 jobs", "Zembla factory cuts 1.700 jobs"),
    ("Zorn positions week of December 8th", "Zorn positions week of 8 December"),
    ("Zembla rate at 4.50%", "Zembla rate at 4.5%"),
])
def test_same_figure_in_another_format_is_a_rewording(before, after):
    assert not news(after, before), (before, after)


@pytest.mark.parametrize("before,after", [
    ("Zembla CPI rises in November", "Zembla CPI rises 3.1% in November"),
    ("Zembla CPI rises 3.1% in November", "Zembla CPI rises 3.2% in November"),
    ("Zembla factory cuts 1,700 jobs", "Zembla factory cuts 1,800 jobs"),
    ("Zembla blast at arms plant", "Zembla blast at arms plant, 1899 homes damaged"),
    ("Zembla blast at arms plant", "Zembla blast at arms plant: 0 injured"),
])
def test_a_different_figure_is_news(before, after):
    assert news(after, before), (before, after)


@pytest.mark.parametrize("year", ["1999", "2030", "1900", "2099"])
def test_years_at_the_edges_are_not_figures(year):
    assert not news(f"Zembla budget for {year} passes", "Zembla budget passes")


def test_figure_already_in_any_member_is_not_news():
    members = [member("Zembla blast at arms plant"), member("Zembla blast: 7 killed")]
    assert not news("Seven killed (7) in Zembla arms plant blast", members)


def test_member_with_no_tokens_counts_nothing_as_seen():
    m = member("the of and", toks=set())  # only stop words: empty token set
    assert m.toks == set()
    assert news("Zembla blast: 7 killed", [m])  # the figure is new
    assert not news("the and of", [m])  # no tokens at all: nothing new


# --- adds_news: rare words and cosine boundaries -------------------------------------------------

def idf_where(token_df: dict[str, int], n: int):
    s = IdfStats()
    for i in range(n):
        s.add({t for t, df in token_df.items() if i < df})
    return s


def all_rare():
    s = IdfStats()
    for _ in range(200):
        s.add(set())
    return s


def test_cosine_exactly_at_the_threshold_is_not_news():
    v = unit(0.8, 0.6, 0)
    cos = float(np.dot(v, BASE))
    members = [member("Zembla parliament debates budget")]
    at = MatchConfig(news_max_cosine=cos)
    assert not adds_news("Zembla senate passes funding bill", v, members, all_rare(), at)
    above = MatchConfig(news_max_cosine=np.nextafter(cos, 2.0))
    assert adds_news("Zembla senate passes funding bill", v, members, all_rare(), above)


def test_rare_word_exactly_at_the_idf_boundary_counts():
    stats = idf_where({"senat": 10, "fundi": 10}, 100)
    cut = stats.idf("senat")
    members = [member("Zembla parliament debates budget")]
    at = MatchConfig(rare_idf=cut, news_min_rare=2)
    above = MatchConfig(rare_idf=cut + 1e-9, news_min_rare=2)
    assert adds_news("Zembla senate funding", FAR, members, stats, at)
    assert not adds_news("Zembla senate funding", FAR, members, stats, above)


def test_numbers_never_count_as_rare_words():
    members = [member("Zembla parliament debates budget")]
    cfg = MatchConfig(news_min_rare=1)
    # a year is not a figure and not a rare word either
    assert not adds_news("Zembla parliament debates 2027 budget", FAR, members, IdfStats(), cfg)


def test_cosine_is_the_closest_member():
    members = [member("Zembla parliament debates budget", FAR),
               member("Zembla lawmakers argue spending", BASE)]
    assert not adds_news("Zembla senate passes funding bill", BASE, members, all_rare(), MatchConfig())
    assert adds_news("Zembla senate passes funding bill", BASE, members[:1], all_rare(), MatchConfig())


# --- bump_story and ordering ---------------------------------------------------------------------

@pytest.fixture
def sdb():
    d = Database(":memory:")
    d.sync_sources(SOURCES)
    yield d
    d.close()


def story_of(db, title, minutes=0):
    [h] = add(db, "FT", "ft", title, minutes)
    return db.create_story(h, BASE.tobytes())


def test_bump_missing_story_does_nothing(sdb):
    sid = story_of(sdb, "Zembla parliament debates budget")
    sdb.bump_story(9999, NOW + timedelta(hours=1))
    assert sdb.get_story(9999) is None
    [v] = sdb.recent_stories()
    assert v.id == sid and not v.was_updated


def test_bump_to_the_same_time_is_not_an_update(sdb):
    sid = story_of(sdb, "Zembla parliament debates budget")
    sdb.bump_story(sid, NOW)
    assert not sdb.get_story(sid).was_updated


def test_earlier_headline_arriving_later_is_not_an_update(sdb):
    sid = story_of(sdb, "Zembla parliament debates budget", 10)
    [h] = add(sdb, "CNBC", "cnbc", "Zembla parliament weighs budget", 0)
    sdb.assign(h.id, sid, h.seen, BASE.tobytes())
    v = sdb.get_story(sid)
    assert v.first_seen == NOW and v.title == "Zembla parliament weighs budget"
    assert v.updated >= v.first_seen
    assert not v.was_updated  # only a new lead: no news was added
    assert v.updated == NOW


def test_lead_change_after_a_real_update_keeps_the_update(sdb):
    sid = story_of(sdb, "Zembla parliament debates budget", 10)
    sdb.bump_story(sid, NOW + timedelta(minutes=40))
    [h] = add(sdb, "CNBC", "cnbc", "Zembla parliament weighs budget", 0)
    sdb.assign(h.id, sid, h.seen, BASE.tobytes())
    v = sdb.get_story(sid)
    assert v.first_seen == NOW and v.updated == NOW + timedelta(minutes=40) and v.was_updated


def test_storyview_updated_never_before_first_seen():
    kw = dict(id=1, first_seen=NOW, title="t", url="u", headline_count=1, source_count=1,
              headlines=[], tags=[], max_headline_id=1)
    v = StoryView(**kw, updated_at=NOW - timedelta(hours=1))
    assert v.updated == NOW and not v.was_updated
    assert StoryView(**kw).updated == NOW


def test_min_score_and_below_with_bumped_stories(sdb):
    old_hi = story_of(sdb, "Zembla central bank raises rates", 0)
    old_lo = story_of(sdb, "Zorn bakery wins award", 5)
    fresh = story_of(sdb, "Zembla port reopens", 30)
    sdb.set_score(old_hi, 80, None, {})
    sdb.set_score(old_lo, 20, None, {})
    sdb.set_score(fresh, 70, None, {})
    sdb.bump_story(old_hi, NOW + timedelta(hours=2))
    sdb.bump_story(old_lo, NOW + timedelta(hours=3))
    assert [v.id for v in sdb.recent_stories()] == [old_lo, old_hi, fresh]
    assert [v.id for v in sdb.recent_stories(min_score=60)] == [old_hi, fresh]
    assert [v.id for v in sdb.recent_stories(below=60)] == [old_lo]
    since = NOW + timedelta(hours=1)
    assert [v.id for v in sdb.recent_stories(min_score=60, since=since)] == [old_hi]
    assert [v.id for v in sdb.recent_stories(not_signal=(60, since))] == [old_lo, fresh]
    assert [v.id for v in sdb.recent_stories(limit=1)] == [old_lo]


def test_stories_since_and_get_story_carry_the_update(sdb):
    sid = story_of(sdb, "Zembla parliament debates budget")
    sdb.bump_story(sid, NOW + timedelta(minutes=5))
    assert sdb.get_story(sid).updated == NOW + timedelta(minutes=5)


# --- pipeline -----------------------------------------------------------------------------------

def test_pipeline_does_not_bump_a_reworded_figure(sdb):
    p = make_pipeline(sdb)
    p.process(add(sdb, "FT", "ft", "Zembla CPI rises 3% in November, core steady"))
    p.process(add(sdb, "CNBC", "cnbc", "Zorn wins chess title", 10))
    p.process(add(sdb, "FinancialJuice", "fj", "Zembla CPI rises 3 percent in November, core steady", 20))
    top = sdb.recent_stories()[0]
    assert top.title == "Zorn wins chess title"


def test_pipeline_backlog_headline_older_than_the_story(sdb):
    p = make_pipeline(sdb)
    p.process(add(sdb, "FT", "ft", "Explosion at Zembla arms plant near capital", 10))
    p.process(add(sdb, "CNBC", "cnbc", "Explosion at Zembla arms plant near capital", 0))
    [v] = sdb.recent_stories()
    assert v.first_seen == NOW and v.updated >= v.first_seen and not v.was_updated


# --- poller event --------------------------------------------------------------------------------

def test_story_event_for_a_story_never_updated(sdb):
    sid = story_of(sdb, "Zembla parliament debates budget")
    sdb.set_score(sid, 70, None, {})
    v = sdb.get_story(sid)
    ev = story_event(v, threshold=60, since=NOW)
    assert ev["updated"] is False and ev["time"] == ev["first_time"]
    assert ev["time_utc"] == "2026-12-12T12:00:00+00:00" and ev["signal"] is True
    assert story_event(v, threshold=60, since=NOW + timedelta(minutes=1))["signal"] is False


def test_story_event_bumped_back_into_the_window(sdb):
    sid = story_of(sdb, "Zembla parliament debates budget")
    sdb.set_score(sid, 70, None, {})
    sdb.bump_story(sid, NOW + timedelta(hours=25))
    v = sdb.get_story(sid)
    ev = story_event(v, threshold=60, since=NOW + timedelta(hours=1))
    assert ev["signal"] is True and ev["updated"] is True
    assert ev["first_time"] == "12 Dec 13:00" and ev["time"] == "13 Dec 14:00"
    low = story_event(v, threshold=80, since=NOW + timedelta(hours=1))
    assert low["signal"] is False
    assert story_event(v)["signal"] is True  # no threshold: every row


# --- assistant sweep ------------------------------------------------------------------------------

@pytest.fixture
def adb():
    d = Database(":memory:")
    from meridian import why
    d.sync_sources(ta.SOURCES + [ollama_source(why.WhyConfig()), TELEGRAM_SOURCE])
    yield d
    d.close()


def old_story(db, title, hours_ago):
    p = Pipeline(db, HashingEmbedder(), ta.INSTRUMENTS, MatchConfig(), ta.SCORING)
    p.warm()
    t = NOW - timedelta(hours=hours_ago)
    h = RawHeadline(source="fed", title=title, url=f"https://fed.example/{abs(hash(title))}",
                    published=t, fetched=t)
    p.process(db.insert_headlines("fed", [h]))
    return db.recent_stories()[0].id


def test_sweep_picks_up_a_story_back_in_the_window_through_an_update(adb, monkeypatch):
    monkeypatch.setattr(ta.why, "generate", ta.REAL_GENERATE)
    monkeypatch.setattr(ta.assistant, "send_telegram", ta.REAL_SEND)
    sid = old_story(adb, "Fed raises interest rates", hours_ago=30)
    ta.score(adb, sid, 90)
    a = ta.worker(adb)
    assert a.sweep(NOW) == 0  # 30 h old: outside the feed
    adb.bump_story(sid, NOW - timedelta(minutes=2))
    assert a.is_signal(adb.get_story(sid), NOW)
    assert a.sweep(NOW) == 1  # back in the feed: it gets a why line
    fake = ta.Fake()
    ta.handle(a, fake, sid, now=NOW)
    v = adb.get_story(sid)
    assert v.why_status is not None and fake.prompts
    # alerts still go by when the story broke: 30 h old is stale, never sent
    assert fake.sent == [] and v.alert_status == "stale"
    assert a.sweep(NOW) == 0  # line written, alert decided: nothing more to do


def test_sweep_does_not_want_alert_for_an_old_story_bumped_recently(adb, monkeypatch):
    monkeypatch.setattr(ta.why, "generate", ta.REAL_GENERATE)
    sid = old_story(adb, "Fed raises interest rates", hours_ago=3)
    ta.score(adb, sid, 90)
    adb.set_why(sid, "line", "ok", {})
    adb.bump_story(sid, NOW)
    assert ta.worker(adb).sweep(NOW) == 0  # line done; first seen 3 h ago: too old to alert


# --- page -----------------------------------------------------------------------------------------

def test_page_marks_updated_rows_and_escapes_the_title_attribute(tmp_path, monkeypatch):
    from meridian import web
    from meridian.web import create_app
    from .conftest import make_settings
    from .test_web_stories import factory
    monkeypatch.setattr(web, "utcnow", lambda: NOW + timedelta(hours=1))
    app = create_app(make_settings(tmp_path), start_polling=False, pipeline_factory=factory)
    db = app.state.db
    with TestClient(app) as c:
        def raw(title, minutes):
            t = NOW + timedelta(minutes=minutes)
            return RawHeadline(source="rss_a", title=title, url=f"https://a.example/{minutes}",
                               published=t, fetched=t)
        [h1] = db.insert_headlines("Alpha", [raw('Zembla "gold" <b>blast</b> & more', 0)])
        s1 = db.create_story(h1, BASE.tobytes())
        [h2] = db.insert_headlines("Alpha", [raw("Zorn wins chess title", 10)])
        db.create_story(h2, BASE.tobytes())
        db.bump_story(s1, NOW + timedelta(minutes=30))
        html = c.get("/").text
    i1 = html.index(f'data-story="{s1}"')
    row = html[i1:html.index("</li>", i1)]
    assert 'title="first seen 12 Dec 13:00"' in row and '<span class="upd">updated</span>' in row
    assert 'datetime="2026-12-12T12:30:00+00:00"' in row and "13:30" in row
    assert "<b>blast</b>" not in html and "&lt;b&gt;blast&lt;/b&gt;" in row
    other = html[html.index("Zorn wins chess title") - 600:html.index("Zorn wins chess title")]
    assert "first seen" not in other.split("<li")[-1] and 'class="upd"' not in other.split("<li")[-1]
    assert html.index(f'data-story="{s1}"') < html.index("Zorn wins chess title")  # bumped first


# --- OECD -----------------------------------------------------------------------------------------

HEAD = "STRUCTURE,STRUCTURE_ID,ACTION,REF_AREA,FREQ,MEASURE,TIME_PERIOD,OBS_VALUE\n"


def row(area="CHE", measure="IRLT", period="2026-11", value="0.58"):
    return f"DATAFLOW,X,I,{area},M,{measure},{period},{value}\n"


@pytest.mark.parametrize("text", [
    "garbage", "\x00\x01\x02", "{\"json\": true}", HEAD, "a,b\n1,2\n",
    "REF_AREA,TIME_PERIOD\nCHE,2026-11\n",  # no OBS_VALUE column
    '"unterminated,' + "x" * 10,
])
def test_parse_oecd_garbage_gives_nothing(text):
    assert yields.parse_oecd(text) == {}


def test_parse_oecd_with_bom():
    assert yields.parse_oecd("﻿" + HEAD + row()) == {"ch10y": [(date(2026, 11, 1), 0.58)]}


@pytest.mark.parametrize("period", ["2026-00", "2026-13", "2026-1x", "26-11", "2026/11", "", "2026-11-05"])
def test_parse_oecd_bad_months_dropped(period):
    assert yields.parse_oecd(HEAD + row(period=period)) == {}


@pytest.mark.parametrize("value", ["30", "-5", "45.1", "-7", "NaN", "abc", "", "1e9"])
def test_parse_oecd_out_of_range_or_bad_values_dropped(value):
    assert yields.parse_oecd(HEAD + row(value=value)) == {}


def test_parse_oecd_decimal_comma_and_edges_inside_range():
    got = yields.parse_oecd(HEAD + row(value="-4.99") + row(area="AUS", value="29.9"))
    assert got == {"ch10y": [(date(2026, 11, 1), -4.99)], "au10y": [(date(2026, 11, 1), 29.9)]}


@pytest.mark.parametrize("measure", ["IRSTCI", "IR3TIB", "irlt", "IRLT2"])
def test_parse_oecd_other_measures_dropped(measure):
    assert yields.parse_oecd(HEAD + row(measure=measure)) == {}


def test_parse_oecd_without_measure_column_or_empty_measure_is_accepted():
    text = "REF_AREA,TIME_PERIOD,OBS_VALUE\nNZL,2026-10,4.7\n"
    assert yields.parse_oecd(text) == {"nz10y": [(date(2026, 10, 1), 4.7)]}
    assert yields.parse_oecd(HEAD + row(measure="")) == {"ch10y": [(date(2026, 11, 1), 0.58)]}


def test_parse_oecd_duplicate_month_last_wins_and_sorted():
    got = yields.parse_oecd(HEAD + row(period="2026-11", value="0.6") + row(period="2026-09", value="0.4")
                            + row(period="2026-11", value="0.7"))
    assert got == {"ch10y": [(date(2026, 9, 1), 0.4), (date(2026, 11, 1), 0.7)]}


def test_parse_oecd_short_rows_and_extra_columns():
    text = HEAD + "DATAFLOW,X,I,CHE\n" + "DATAFLOW,X,I,AUS,M,IRLT,2026-11,4.9,extra,cols\n"
    assert yields.parse_oecd(text) == {"au10y": [(date(2026, 11, 1), 4.9)]}


def test_parse_oecd_huge_field_does_not_raise():
    text = HEAD + 'DATAFLOW,X,I,CHE,M,IRLT,2026-11,"' + "9" * 200_000 + '"\n'
    assert yields.parse_oecd(text) == {}


@pytest.mark.parametrize("d,n,want", [
    (date(2026, 1, 15), 1, "2025-12"),
    (date(2026, 1, 1), 12, "2025-01"),
    (date(2026, 12, 31), 12, "2025-12"),
    (date(2026, 1, 31), 0, "2026-01"),
    (date(2026, 12, 13), 8, "2026-04"),
    (date(2026, 3, 1), 3, "2025-12"),
    (date(2026, 1, 1), 25, "2023-12"),
])
def test_months_back(d, n, want):
    assert yields._months_back(d, n) == want


def test_oecd_url_in_january_asks_for_last_year():
    [src] = [s for s in yields.SOURCES if s.id == "oecd"]
    assert "startPeriod=2025-05" in src.url(date(2026, 1, 3))


# --- "waiting for" labels ------------------------------------------------------------------------

def test_every_yield_source_names_itself_while_waiting():
    for src in yields.SOURCES:
        for iid in src.provides:
            assert market.MarketBoard._missing(iid) == f"waiting for {src.outlet}"
    assert market.MarketBoard._missing("nope") == "no price yet"


def test_waiting_label_goes_once_data_arrives():
    i = Instrument(id="nz10y", name="NZ 10Y", description="", group="yields", tier="context")
    b = market.MarketBoard([i])
    assert b.row(i, NOW)["fresh_label"] == "unavailable: waiting for OECD"
    b.series = {"nz10y": [(date(2026, 10, 1), 4.7), (date(2026, 11, 1), 4.78)]}
    b.yield_sources = {"nz10y": ("OECD", "monthly")}
    r = b.row(i, NOW)
    assert r["fresh"] == "monthly" and "waiting" not in r["fresh_label"]


# --- RBNZ patterns must not hide real news ---------------------------------------------------------

@pytest.fixture(scope="module")
def scfg():
    return sc.load_scoring(CONFIG_DIR / "scoring.yaml")


@pytest.mark.parametrize("title", [
    "How the Fed's surprise cut moved markets",  # no question mark
    "How much will the ECB cut? Traders now price 50bp",
    "Fed's Williams: how far rates fall depends on inflation",
    "ECB's Lane: transmission of rate cuts is slower than expected",
    "Policy transmission working, says BoE's Bailey; rates to stay high",
    "Lagarde: monetary policy affects inflation with a lag, more cuts possible",
    "Fed's Williams: finding neutral rate is hard, gradual cuts appropriate",
    "BoC: estimates of neutral rate raised to 2.75%-3.75%",
    "Powell: committee members see two cuts in 2027",
    "FOMC committee members split on December rate cut",
    "BoE MPC members vote 5-4 to cut Bank Rate to 3.75%",
    "BLS jobs report: payrolls rise 150k, unemployment 4.2%",
    "US CPI report: inflation 2.9% y/y, dates of next releases unchanged",
    "Fed: financial markets react to rate decision",
    "ECB raises rates by 25bp, sees inflation at 2.1% in 2027",
    "SNB cuts policy rate to 0%",
    "RBA holds cash rate at 3.60%",
    "BoJ raises rates to 0.75%, highest in 30 years",
    "Canada CPI rises 2.4% in November",
    "China CPI falls 0.2% y/y, PPI down 2.1%",
    "Fed: updates to the balance sheet runoff plan",
])
def test_real_central_bank_news_and_releases_are_not_low(scfg, title):
    assert sc.topic(scfg, title)[1] != "low", title
