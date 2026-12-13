"""Strict mode: code reads (event, economy, surprise) from headlines and a
fixed rule table decides directions. Every case in why_cases must be exact:
a missing direction is acceptable in the evaluation, a wrong one never."""

import pytest

from meridian import surprise as sp
from tests.why_cases import CASES


@pytest.mark.parametrize("head,tags,expected", CASES, ids=[c[0][:60] for c in CASES])
def test_case_set(head, tags, expected):
    reading, _ = sp.read_story([head])
    got = sp.moves(reading, tags) if reading else {}
    assert got == expected


def test_case_set_is_large_and_balanced():
    with_dir = [c for c in CASES if c[2]]
    assert len(CASES) >= 150
    assert len(with_dir) >= 70 and len(CASES) - len(with_dir) >= 50


@pytest.mark.parametrize("head,event,economy,surprise,basis", [
    ("US CPI YY Actual 3.1% (Forecast 2.9%, Previous 3.0%)", "inflation", "US", "above", "numbers"),
    ("US jobless claims fall unexpectedly", "unemployment", "US", "below", "words"),
    ("German inflation higher than expected", "inflation", "EZ", "above", "words"),
    ("RBNZ delivers bigger-than-expected rate cut", "rate_decision", "NZ", "below", "words"),
    ("US EIA Crude Oil Stocks Change Actual 5.2M (Forecast -1.5M)", "oil_inventories", "US", "above",
     "numbers"),
    ("OPEC+ unexpectedly agrees to cut oil output", "oil_output", None, "below", "words"),
])
def test_reading_fields(head, event, economy, surprise, basis):
    r, reason = sp.read_story([head])
    assert reason == "ok"
    assert (r.event, r.economy, r.surprise, r.basis) == (event, economy, surprise, basis)


@pytest.mark.parametrize("head,reason", [
    ("RBA raises cash rate", "no stated surprise"),
    ("US CPI in line with expectations", "in line with expectations"),
    ("Fed's Zorn says inflation could come in higher than expected", "speculation or comment"),
    ("Will US payrolls beat expectations?", "speculation or comment"),
    ("Gold hits record high", "no covered event"),
    ("US and Canada inflation both above forecast", "several economies"),
    ("US jobs beat expectations, unemployment rate rises", "several events"),
    ("US inflation higher than expected", "ok"),
    ("Stocks up on CPI beat", "no economy"),
    ("US CPI 3.1% vs 2.9% expected; core 3.1% vs 3.2% expected", "conflicting surprises"),
    ("Euro jumps after ECB unexpectedly cuts rates", "headline states the opposite move"),
    ("US Unemployment Rate Actual 4.1% (Forecast 4.1K)", "no stated surprise"),
])
def test_reasons(head, reason):
    assert sp.read_story([head])[1] == reason


def test_story_headlines_must_agree():
    a = "US CPI hotter than expected"
    b = "US CPI YY Actual 3.1% (Forecast 2.9%)"
    c = "US CPI cooler than expected"
    assert sp.read_story([a, b])[0].surprise == "above"
    assert sp.read_story([a, "Wall Street awaits the Fed"])[0].surprise == "above"
    assert sp.read_story([a, c]) == (None, "headlines disagree")
    assert sp.read_story([]) == (None, "no stated surprise")
    # a headline that is itself ambiguous blocks the story
    assert sp.read_story([a, "US inflation may run hotter than expected"])[1] == "speculation or comment"


def test_numbers_units_and_signs():
    assert sp.compare("Actual -0.5% (Forecast 0.3%)") == "below"
    assert sp.compare("Actual −1.0M (Forecast -2.0M)") == "above"
    assert sp.compare("Actual 1.2M (Forecast 900K)") == "above"
    assert sp.compare("Actual 1.2B (Forecast 1,100M)") == "above"
    assert sp.compare("Actual 3.0% (Forecast 3.0%)") == "inline"
    assert sp.compare("Actual 3% (Forecast 2.9K)") is None  # units differ
    assert sp.compare("3.1% vs 2.9% prior") is None  # not a forecast
    assert sp.compare("Q3 GDP Actual 2.8% (Forecast 3.0%)") == "below"
    assert sp.compare("rises 0.4% m/m vs 0.3% expected") == "above"
    assert sp.compare("a 0.4% gain vs expected 0.3%") == "above"
    assert sp.compare("no numbers here") is None


def test_rate_numbers_need_a_level_or_a_verb():
    assert sp.read_story(["Fed raises rates by 50bp vs 25bp expected"])[0].surprise == "above"
    assert sp.read_story(["Fed cuts rates by 50bp vs 25bp expected"])[0].surprise == "below"
    # a size in basis points without hike or cut says nothing about the level
    assert sp.read_story(["Fed moves rates by 50bp vs 25bp expected"]) == (None, "no stated surprise")


def test_moves_only_for_tagged_and_mapped_instruments():
    r, _ = sp.read_story(["US CPI hotter than expected"])
    assert sp.moves(r, ["gold", "btc", "fr10y", "us2y", "usdcad", "rty"]) == {
        "us2y": "up", "usdcad": "up", "rty": "down"}
    assert sp.moves(None, ["us10y"]) == {}
    oil, _ = sp.read_story(["US crude stocks fall more than expected"])
    assert sp.moves(oil, ["us10y", "eurusd", "wti"]) == {"wti": "up"}  # no dollar move from oil data


def test_economies_without_a_mapping_give_nothing():
    r, reason = sp.read_story(["China GDP beats expectations"])
    assert reason == "ok" and r.economy == "CN"
    assert sp.moves(r, ["audusd", "copper", "csi300"]) == {}


def test_describe():
    r, _ = sp.read_story(["US CPI hotter than expected"])
    assert sp.describe(r) == "US inflation above expectations"
    r, _ = sp.read_story(["ECB unexpectedly cuts rates"])
    assert sp.describe(r) == "Eurozone rate decision more dovish than expected"
    r, _ = sp.read_story(["Fed unexpectedly raises rates"])
    assert sp.describe(r) == "US rate decision more hawkish than expected"
    r, _ = sp.read_story(["Crude inventories unexpectedly build"])
    assert sp.describe(r) == "Crude inventories above expectations"
    r, _ = sp.read_story(["OPEC+ unexpectedly agrees to cut oil output"])
    assert sp.describe(r) == "Oil output below expectations"
    r, _ = sp.read_story(["US unemployment rate better than expected"])
    assert sp.describe(r) == "US unemployment below expectations"
