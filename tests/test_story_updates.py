"""A story moves back to the top when a joining headline adds news (a new
figure, or several new distinctive words in a clearly different sentence);
rewordings and repeats leave it where it is. Headlines are invented."""

from datetime import timedelta

import numpy as np
import pytest

from meridian.db import Database
from meridian.poller import story_event
from meridian.stories import Candidate, IdfStats, MatchConfig, adds_news, load_match_config

from .conftest import NOW
from .test_pipeline import SOURCES, add, db, make_pipeline  # noqa: F401 (db is a fixture)


def unit(*xs):
    v = np.array(xs, dtype=np.float32)
    return v / np.linalg.norm(v)


def idf_with(common=(), n=200):
    """IDF stats where the words in `common` are frequent, everything else rare."""
    s = IdfStats()
    for _ in range(n):
        s.add(set(common))
    return s


BASE = unit(1, 0, 0)
NEAR = unit(0.95, 0.31, 0)  # cosine ~0.95: a rewording
FAR = unit(0.6, 0.8, 0)  # cosine 0.6: a different sentence


def member(title, vec=BASE):
    return Candidate(1, title, vec, NOW)


def test_new_figure_is_news():
    members = [member("Explosion at Zembla arms plant")]
    assert adds_news("Zembla arms plant blast: 7 killed", NEAR, members, idf_with(), MatchConfig())


def test_figures_already_reported_are_not_news():
    members = [member("Zembla arms plant blast: 7 killed")]
    assert not adds_news("Seven? No: 7 killed in Zembla arms plant blast", NEAR, members,
                         idf_with(), MatchConfig())


def test_years_do_not_count_as_new_figures():
    members = [member("Zembla parliament passes budget")]
    assert not adds_news("Zembla parliament passes 2027 budget", NEAR, members, idf_with(), MatchConfig())


def test_several_new_words_in_a_different_sentence_is_news():
    members = [member("Zembla parliament debates stopgap budget")]
    assert adds_news("Zembla senate passes funding bill, averting shutdown", FAR, members,
                     idf_with(), MatchConfig())


def test_new_words_in_a_near_identical_sentence_are_a_rewording():
    members = [member("Zembla parliament debates stopgap budget")]
    assert not adds_news("Zembla lawmakers weigh stopgap spending plan", NEAR, members,
                         idf_with(), MatchConfig())


def test_one_new_word_is_not_enough():
    members = [member("Zorn CFTC positions week of December 8th")]
    assert not adds_news("Zorn gold CFTC positions week of December 8th", FAR, members,
                         idf_with(), MatchConfig())


def test_common_words_do_not_count():
    members = [member("Zembla parliament debates budget")]
    assert not adds_news("Zembla parliament says the market will rally today", FAR, members,
                         idf_with(common={"says", "marke", "will", "rally", "today"}), MatchConfig())


def test_compared_with_every_earlier_headline():
    members = [member("Zembla parliament debates stopgap budget"),
               member("Zembla senate passes funding bill, averting shutdown", FAR)]
    assert not adds_news("Zembla senate passes funding bill, averting a shutdown", FAR, members,
                         idf_with(), MatchConfig())


def test_no_earlier_headlines_means_no_update():
    assert not adds_news("Zembla senate passes funding bill", FAR, [], idf_with(), MatchConfig())


def test_thresholds_load_from_config(tmp_path):
    p = tmp_path / "matching.yaml"
    p.write_text("news_min_rare: 3\nnews_max_cosine: 0.7\n", encoding="utf-8")
    cfg = load_match_config(p)
    assert cfg.news_min_rare == 3 and cfg.news_max_cosine == 0.7
    members = [member("Zembla parliament debates stopgap budget")]
    assert not adds_news("Zembla senate passes budget", FAR, members, idf_with(), cfg)  # 2 new < 3


# --- storage and ordering ------------------------------------------------------------

def story_of(db, title, minutes=0):
    [h] = add(db, "FT", "ft", title, minutes)
    return db.create_story(h, unit(1, 0, 0).tobytes())


def test_new_story_is_updated_when_first_seen():
    db = Database(":memory:")
    db.sync_sources(SOURCES)
    sid = story_of(db, "Zembla parliament debates budget")
    [v] = db.recent_stories()
    assert v.id == sid and v.updated == v.first_seen == NOW and not v.was_updated


def test_bump_moves_story_to_the_top_and_only_forward():
    db = Database(":memory:")
    db.sync_sources(SOURCES)
    old = story_of(db, "Zembla parliament debates budget")
    new = story_of(db, "Zorn wins chess title", 30)
    assert [v.id for v in db.recent_stories()] == [new, old]
    db.bump_story(old, NOW + timedelta(minutes=45))
    assert [v.id for v in db.recent_stories()] == [old, new]
    db.bump_story(old, NOW + timedelta(minutes=40))  # never backwards
    v = db.recent_stories()[0]
    assert v.updated == NOW + timedelta(minutes=45) and v.first_seen == NOW and v.was_updated


def test_feed_window_follows_the_update_time():
    db = Database(":memory:")
    db.sync_sources(SOURCES)
    sid = story_of(db, "Zembla parliament debates budget")
    since = NOW + timedelta(hours=1)
    assert db.recent_stories(since=since) == []
    db.bump_story(sid, NOW + timedelta(hours=2))
    assert [v.id for v in db.recent_stories(since=since)] == [sid]
    db.set_score(sid, 70, None, {})
    assert db.recent_stories(not_signal=(60, since)) == []


def test_old_database_gets_update_time_from_first_seen(tmp_path):
    path = tmp_path / "old.db"
    db = Database(path)
    db.sync_sources(SOURCES)
    story_of(db, "Zembla parliament debates budget")
    db._conn.execute("DROP INDEX idx_stories_updated")
    db._conn.execute("ALTER TABLE stories DROP COLUMN updated")
    db._conn.commit()
    db.close()
    db = Database(path)
    [v] = db.recent_stories()
    assert v.updated == NOW
    db.close()


# --- pipeline and page ----------------------------------------------------------------

def test_pipeline_bumps_on_a_new_figure_but_not_on_a_repeat(db):
    p = make_pipeline(db)
    p.process(add(db, "FT", "ft", "Explosion at Zembla arms plant near capital"))
    p.process(add(db, "CNBC", "cnbc", "Zorn wins chess title", 20))
    p.process(add(db, "FinancialJuice", "fj", "Explosion at Zembla arms plant near capital - FJ", 30))
    assert db.recent_stories()[0].title == "Zorn wins chess title"  # a repeat stays put
    p.process(add(db, "FinancialJuice", "fj", "Explosion at Zembla arms plant near capital: 7 killed", 40))
    top = db.recent_stories()[0]
    assert top.title.startswith("Explosion at Zembla") and top.headline_count == 3
    assert top.updated == NOW + timedelta(minutes=40) and top.first_seen == NOW


def test_story_event_carries_update_time(db):
    p = make_pipeline(db)
    p.process(add(db, "FT", "ft", "Explosion at Zembla arms plant near capital"))
    p.process(add(db, "FinancialJuice", "fj", "Explosion at Zembla arms plant near capital: 7 killed", 40))
    [v] = db.recent_stories()
    ev = story_event(v, threshold=0, since=NOW + timedelta(minutes=30))
    assert ev["time_utc"] == "2026-12-12T12:40:00+00:00" and ev["time"].endswith("13:40")
    assert ev["first_time"].endswith("13:00") and ev["updated"] is True
    assert ev["signal"] is True  # inside the feed window through its update


def test_news_check_uses_every_stored_headline_not_only_memory(db):
    p = make_pipeline(db)
    p.process(add(db, "FT", "ft", "Explosion at Zembla arms plant near capital: 7 killed"))
    p.process(add(db, "CNBC", "cnbc", "Explosion at Zembla arms plant near capital", 20))
    p.candidates = [c for c in p.candidates if "7 killed" not in c.title]  # dropped from memory
    p.process(add(db, "FinancialJuice", "fj", "Explosion at Zembla arms plant near capital: 7 killed - FJ", 40))
    [v] = db.recent_stories()
    assert v.headline_count == 3 and not v.was_updated  # the figure was already in the story


def test_story_members_skips_headlines_without_vectors(db):
    p = make_pipeline(db)
    p.process(add(db, "FT", "ft", "Explosion at Zembla arms plant near capital"))
    [v] = db.recent_stories()
    assert [t for t, _, _ in db.story_members(v.id)] == ["Explosion at Zembla arms plant near capital"]
    assert db.story_members(9999) == []


# --- numbers that name things are not new figures (review fix) -----------------------------

@pytest.mark.parametrize("before,after", [
    ("Zembla bond yields jump after jobs data", "Zembla 10-year bond yield jumps after jobs data"),
    ("Zembla bond yields jump after jobs data", "Zembla 10Y bond yield jumps after jobs data"),
    ("Zembla growth beats forecasts", "Zembla Q3 growth beats forecasts"),
    ("Zembla leaders meet on tariffs", "G7 leaders meet on Zembla tariffs"),
    ("Zembla shares drag stocks lower", "Zembla shares drag S&P 500 lower"),
    ("Zembla curve steepens", "Zembla 2s10s curve steepens"),
    ("Zembla central bank meets next week", "Zembla central bank meets on Dec 17"),
    ("Zembla central bank meets next week", "Zembla central bank meets on 17 December"),
    ("Zembla central bank meets next week", "Zembla central bank meets on the 17th"),
    ("Zembla extends lockdown", "Zembla extends Covid-19 lockdown"),
])
def test_numbers_that_name_things_are_not_new_figures(before, after):
    assert not adds_news(after, NEAR, [member(before)], idf_with(), MatchConfig()), (before, after)


@pytest.mark.parametrize("after", [
    "Zembla raises $5bn in bond sale",
    "Zembla bond sale: 25bp over swaps",
    "Zembla bond sale raises 1,700 million",
    "Zembla bond sale 3.5% yield",
])
def test_figures_with_glued_units_still_count(after):
    assert adds_news(after, NEAR, [member("Zembla holds bond sale")], idf_with(), MatchConfig()), after


def test_index_and_month_names_match_whole_words_only():
    # "shadow" ends in "dow", "remay" in "may": the figure after them still counts
    assert adds_news("Zembla shadow 5 cuts", NEAR, [member("Zembla shadow cuts")], idf_with(), MatchConfig())
    assert adds_news("Zembla remay 5 cuts", NEAR, [member("Zembla remay cuts")], idf_with(), MatchConfig())
