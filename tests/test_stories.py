"""Story matching logic (step 2). Vectors are crafted so each rule is tested
on its own; headlines are invented."""

from datetime import timedelta

import numpy as np
import pytest

from meridian.stories import Candidate, IdfStats, MatchConfig, StoryMatcher, load_match_config
from meridian.text import tokens

from .conftest import NOW


def vec(*xs):
    v = np.array(xs, dtype=np.float32)
    return v / np.linalg.norm(v)


def unit_at_cos(c):
    """A 2-d unit vector with cosine c to (1, 0)."""
    return vec(c, float(np.sqrt(max(0.0, 1 - c * c))))


BASE = vec(1.0, 0.0)


def idf_with(common=(), rare=(), n=1000):
    stats = IdfStats()
    for _ in range(n):
        stats.add(set(common))  # common words appear everywhere
    stats.add(set(rare))  # rare words appear once
    return stats


def cand(title, v, story_id=1, minutes_ago=30):
    return Candidate(story_id=story_id, title=title, vector=v,
                     seen=NOW - timedelta(minutes=minutes_ago))


CFG = MatchConfig()


def test_idf_rare_beats_common():
    s = idf_with(common={"trump"}, rare={"serbi"})
    assert s.idf("serbi") > s.idf("trump")
    assert s.idf("never-seen") >= s.idf("serbi")


def test_strong_cosine_merges_alone():
    m = StoryMatcher(CFG, IdfStats())
    got = m.best_match("Alpha beta gamma", unit_at_cos(0.9), NOW,
                       [cand("Totally different words", BASE)])
    assert got == 1


def test_number_guard_blocks_even_identical_vectors():
    m = StoryMatcher(CFG, IdfStats())
    got = m.best_match("CPI rises 3.1% y/y in November", BASE, NOW,
                       [cand("CPI rises 2.9% y/y in November", BASE)])
    assert got is None


def test_combined_score_merges_reworded_story():
    idf = idf_with(common={"the"})
    m = StoryMatcher(CFG, idf)
    a = "Freedonia parliament passes stopgap budget averting closure"
    b = "FinancialJuice: Freedonia parliament approves budget, avoiding closure"
    assert m.best_match(b, unit_at_cos(0.7), NOW, [cand(a, BASE)]) == 1


def test_low_similarity_does_not_merge():
    idf = idf_with(common={"fed", "rate"})
    m = StoryMatcher(CFG, idf)
    a = "Fed official says policy path unclear"
    b = "Fed publishes annual report on supervision"
    assert m.best_match(b, unit_at_cos(0.57), NOW, [cand(a, BASE)]) is None


def test_rare_anchors_merge_moderate_cosine():
    idf = idf_with(common={"hurt", "injur"}, rare=set())
    m = StoryMatcher(CFG, idf)
    a = "Eleven hurt as explosions rip through Zemblan fireworks plant"
    b = "Seven injured in explosives plant blast in Zembla, mayor says"
    # cosine 0.55 and small overlap, but two rare anchors (zembl, explo) shared
    assert m.best_match(b, unit_at_cos(0.55), NOW, [cand(a, BASE)]) == 1


def test_rare_anchors_need_minimum_cosine():
    m = StoryMatcher(CFG, IdfStats())
    a = "Zemblan explosives exports rise"
    b = "Zembla bans explosives fishing"
    assert m.best_match(b, unit_at_cos(0.3), NOW, [cand(a, BASE)]) is None


def test_window_excludes_old_stories():
    m = StoryMatcher(CFG, IdfStats())
    old = cand("Gold hits record high", BASE, minutes_ago=13 * 60)
    assert m.best_match("Gold hits record high", BASE, NOW, [old]) is None


def test_window_applies_both_directions():
    """During backfill a candidate may be newer than the headline."""
    m = StoryMatcher(CFG, IdfStats())
    future = Candidate(story_id=7, title="Gold hits record high", vector=BASE,
                       seen=NOW + timedelta(hours=1))
    assert m.best_match("Gold hits record high", BASE, NOW, [future]) == 7


def test_best_of_several_candidates_wins():
    m = StoryMatcher(CFG, IdfStats())
    weak = cand("Gold edges higher", unit_at_cos(0.86), story_id=1)
    strong = cand("Gold hits record high", unit_at_cos(0.99), story_id=2)
    assert m.best_match("Gold hits record high", BASE, NOW, [weak, strong]) == 2


def test_no_candidates():
    assert StoryMatcher(CFG, IdfStats()).best_match("x", BASE, NOW, []) is None


def test_score_details():
    m = StoryMatcher(CFG, IdfStats())
    s = m.score("Gold hits record", BASE, "Gold hits record", BASE)
    assert s.cosine == pytest.approx(1.0)
    assert s.overlap == pytest.approx(1.0)
    assert s.merge
    empty = m.score("the of", BASE, "and to", unit_at_cos(0.0))
    assert empty.overlap == 0.0 and not empty.merge


def test_overlap_uses_tokens_and_idf():
    idf = idf_with(common={"gold"}, rare={"zelen"})
    m = StoryMatcher(CFG, idf)
    common_only = m.score("Gold rises", BASE, "Gold falls", unit_at_cos(0.0)).overlap
    rare_shared = m.score("Zelenskyy speaks", BASE, "Zelenskyy travels", unit_at_cos(0.0)).overlap
    assert rare_shared > common_only
    assert tokens("Zelenskyy speaks") & tokens("Zelenskyy travels") == {"zelen"}


def test_load_match_config(tmp_path):
    p = tmp_path / "m.yaml"
    p.write_text("window_hours: 6\ncombined_threshold: 0.6\nunknown_key: 1\n", encoding="utf-8")
    with pytest.raises(ValueError, match="unknown_key"):
        load_match_config(p)
    p.write_text("window_hours: 6\ncombined_threshold: 0.6\n", encoding="utf-8")
    cfg = load_match_config(p)
    assert cfg.window_hours == 6 and cfg.combined_threshold == 0.6
    assert cfg.strong_cosine == MatchConfig().strong_cosine  # defaults kept
    assert load_match_config(tmp_path / "missing.yaml") == MatchConfig()


def test_repo_match_config_loads():
    from meridian.config import CONFIG_DIR
    cfg = load_match_config(CONFIG_DIR / "matching.yaml")
    assert 0 < cfg.combined_threshold < 1 and cfg.window_hours == 12
