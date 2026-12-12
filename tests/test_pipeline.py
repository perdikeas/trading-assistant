"""Stories end to end: storage, matching, tagging (step 2). Uses the
word-hashing embedder so tests need no model download. Headlines are invented."""

from datetime import timedelta

import numpy as np
import pytest

from meridian.config import SourceConfig
from meridian.db import Database
from meridian.embed import HashingEmbedder
from meridian.models import RawHeadline
from meridian.pipeline import Pipeline
from meridian.stories import MatchConfig
from meridian.tagging import Instrument

from .conftest import NOW

INSTRUMENTS = [
    Instrument(id="gold", name="Gold", group="commodities", tier="focus",
               description="gold price", keywords=("gold", "bullion")),
    Instrument(id="wti", name="WTI", group="commodities", tier="focus",
               description="oil price", keywords=("oil", "crude", "OPEC")),
    Instrument(id="us10y", name="US 10Y", group="yields", tier="focus",
               description="treasury yields", keywords=("CPI", "Treasuries"), keywords_cs=("Fed",)),
    Instrument(id="miners", name="Gold miners", group="linked", tier="linked",
               description="gold miners", keywords=("Newmont",), parents=("gold",)),
]

SOURCES = [SourceConfig(id=s, outlet=o, kind="rss") for s, o in
           (("ft", "FT"), ("cnbc", "CNBC"), ("fj", "FinancialJuice"), ("fed", "Fed"))]


@pytest.fixture
def db():
    d = Database(":memory:")
    d.sync_sources(SOURCES)
    yield d
    d.close()


def make_pipeline(db, cfg=None, embedder=None):
    p = Pipeline(db, embedder or HashingEmbedder(), INSTRUMENTS, cfg or MatchConfig())
    p.warm()
    return p


def add(db, outlet, src, title, minutes=0, url=None):
    t = NOW + timedelta(minutes=minutes)
    h = RawHeadline(source=src, title=title, url=url or f"https://{src}.example/{abs(hash(title))}",
                    published=t, fetched=t)
    return db.insert_headlines(outlet, [h])


def test_same_news_from_three_outlets_is_one_story(db):
    p = make_pipeline(db)
    changed = set()
    changed |= p.process(add(db, "FT", "ft", "Freedonia parliament passes stopgap budget, averting closure"))
    changed |= p.process(add(db, "CNBC", "cnbc", "Freedonia parliament passes budget, averting government closure", 5))
    changed |= p.process(add(db, "FinancialJuice", "fj", "FinancialJuice: Freedonia parliament passes budget averting closure - FT", 9))
    stories = db.recent_stories()
    assert len(stories) == 1
    s = stories[0]
    assert s.source_count == 3 and s.headline_count == 3
    assert s.title.startswith("Freedonia parliament passes stopgap")  # the first headline leads
    assert s.first_seen == NOW
    assert changed == {s.id}


def test_different_news_are_separate_stories(db):
    p = make_pipeline(db)
    p.process(add(db, "FT", "ft", "Freedonia parliament passes stopgap budget, averting closure"))
    p.process(add(db, "CNBC", "cnbc", "OPEC+ agrees to extend oil output cuts", 3))
    assert len(db.recent_stories()) == 2


def test_number_guard_keeps_different_values_apart(db):
    p = make_pipeline(db)
    p.process(add(db, "FT", "ft", "US CPI rises 2.9% in November"))
    p.process(add(db, "CNBC", "cnbc", "US CPI rises 3.1% in November", 1))
    assert len(db.recent_stories()) == 2


def test_repeat_after_window_starts_new_story(db):
    p = make_pipeline(db)
    p.process(add(db, "FT", "ft", "Gold hits record high on safe-haven demand"))
    p.process(add(db, "CNBC", "cnbc", "Gold hits record high on safe-haven demand", 13 * 60))
    assert len(db.recent_stories()) == 2


def test_same_outlet_follow_up_counts_one_source(db):
    p = make_pipeline(db)
    p.process(add(db, "FinancialJuice", "fj", "Gold hits record high on safe-haven demand"))
    p.process(add(db, "FinancialJuice", "fj", "Gold hits record high on safe-haven buying", 2))
    [s] = db.recent_stories()
    assert s.headline_count == 2 and s.source_count == 1


def test_tags_are_the_union_over_headlines(db):
    p = make_pipeline(db)
    p.process(add(db, "FT", "ft", "Gold hits record high as Treasuries rally"))
    p.process(add(db, "CNBC", "cnbc", "Gold hits record high as Newmont shares jump", 2))
    [s] = db.recent_stories()
    assert {t.id for t in s.tags} == {"gold", "us10y", "miners"}
    tiers = {t.id: t.tier for t in s.tags}
    assert tiers["miners"] == "linked"


def test_untagged_story_has_no_tags(db):
    p = make_pipeline(db)
    p.process(add(db, "FT", "ft", "Local bakery wins regional bread award"))
    [s] = db.recent_stories()
    assert s.tags == []


def test_embedding_tags_hidden_when_keyword_tags_exist(db):
    class OneHot:
        """Every text maps to the same vector, so the fallback always fires."""

        def encode(self, texts):
            v = np.zeros((len(texts), 4), dtype=np.float32)
            v[:, 0] = 1.0
            return v

    p = make_pipeline(db, embedder=OneHot())
    p.process(add(db, "FT", "ft", "Bakery wins award"))  # no keyword -> embedding tags
    [s] = db.recent_stories()
    assert s.tags and all(t.method == "embedding" for t in s.tags)
    p.process(add(db, "CNBC", "cnbc", "Bakery wins award as gold glitters", 1))  # same story, keyword
    [s] = db.recent_stories()
    assert {t.id for t in s.tags} == {"gold"} and s.tags[0].method == "keyword"


def test_restart_keeps_matching_against_stored_stories(db):
    p = make_pipeline(db)
    p.process(add(db, "FT", "ft", "Freedonia parliament passes stopgap budget, averting closure"))
    p2 = make_pipeline(db)  # e.g. after an app restart
    p2.process(add(db, "CNBC", "cnbc", "Freedonia parliament passes budget, averting government closure", 5))
    assert len(db.recent_stories()) == 1


def test_warm_backfills_unassigned_headlines_in_time_order(db):
    add(db, "CNBC", "cnbc", "Freedonia parliament passes budget, averting government closure", 5)
    add(db, "FT", "ft", "Freedonia parliament passes stopgap budget, averting closure", 0)
    add(db, "FT", "ft", "OPEC+ agrees to extend oil output cuts", 1)
    make_pipeline(db)  # warm() processes everything stored without a story
    stories = db.recent_stories()
    assert len(stories) == 2
    shutdown = next(s for s in stories if "Freedonia" in s.title)
    assert shutdown.title.startswith("Freedonia parliament passes stopgap")  # earliest leads
    assert db.unassigned_headlines() == []


def test_process_empty_and_already_assigned(db):
    p = make_pipeline(db)
    assert p.process([]) == set()
    new = add(db, "FT", "ft", "Gold hits record high")
    first = p.process(new)
    assert p.process(new) == set()  # already has a story: ignored
    assert len(first) == 1


def test_candidate_cache_drops_old_entries(db):
    p = make_pipeline(db)
    p.process(add(db, "FT", "ft", "Gold hits record high"))
    p.process(add(db, "FT", "ft", "OPEC+ agrees to extend oil output cuts", 25 * 60))
    assert all(c.seen >= NOW for c in p.candidates)
    assert len(p.candidates) == 1  # the 25-hour-old one was pruned


def test_story_views_and_lookups(db):
    p = make_pipeline(db)
    p.process(add(db, "FT", "ft", "Gold hits record high on safe-haven demand"))
    p.process(add(db, "CNBC", "cnbc", "Gold hits record high on safe-haven buying", 3))
    [s] = db.recent_stories()
    assert [h.outlet for h in s.headlines] == ["FT", "CNBC"]  # oldest first
    assert s.max_headline_id == max(h.id for h in s.headlines)
    assert db.get_story(s.id) == s
    assert db.get_story(999) is None
    first_id = s.headlines[0].id
    assert db.stories_touched_after(first_id) == [s.id]
    assert db.stories_touched_after(s.max_headline_id) == []


def test_recent_stories_newest_first_and_limit(db):
    p = make_pipeline(db)
    p.process(add(db, "FT", "ft", "Gold hits record high"))
    p.process(add(db, "FT", "ft", "OPEC+ agrees to extend oil output cuts", 30))
    p.process(add(db, "FT", "ft", "Fed holds rates steady", 60))
    titles = [s.title for s in db.recent_stories()]
    assert titles == ["Fed holds rates steady", "OPEC+ agrees to extend oil output cuts",
                      "Gold hits record high"]
    assert len(db.recent_stories(limit=2)) == 2


def test_hashing_embedder_properties():
    e = HashingEmbedder(dim=64)
    v = e.encode(["Gold hits record", "Gold hits record", "", "Oil slides"])
    assert v.shape == (4, 64) and v.dtype == np.float32
    assert np.allclose(np.linalg.norm(v[[0, 1, 3]], axis=1), 1.0)
    assert np.allclose(v[0], v[1])
    assert not v[2].any()  # empty text -> zero vector, never NaN
    assert float(v[0] @ v[3]) < 0.5
