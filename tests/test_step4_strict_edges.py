"""Strict mode, adversarial edges: headlines built to trick meridian/surprise.py
into a WRONG direction. A missing direction is acceptable; a wrong one never.

Each block below names the trap. Headlines are invented, people are made up
("Zorn"). No model or network: compose() gets canned model answers.
"""

from __future__ import annotations

import json

import pytest

from meridian import direction as d
from meridian import surprise as sp
from meridian import why
from tests.why_cases import CASES

T = ["us10y", "us2y", "eurusd", "gbpusd", "usdjpy", "usdchf", "usdcad", "audusd", "nzdusd",
     "eurchf", "dxy", "de10y", "uk10y", "jp10y", "ca10y", "au10y", "us500", "ger40", "wti", "brent"]


def got(*titles: str) -> dict[str, str]:
    r, _ = sp.read_story(list(titles))
    return sp.moves(r, T) if r else {}


def reading(head: str):
    r, reason = sp.read(head)
    return (r.event, r.economy, r.surprise) if r else reason


# --- bugs found while writing these tests: each gave a wrong direction before the fix ---

@pytest.mark.parametrize("head", [
    # "n't" glued to a word was not a negation ("\bn't" never matches after a letter)
    "US CPI isn't higher than expected",
    "US Inflation Didn't Cool As Much As Expected",
    "US CPI hardly higher than expected",
    # a decimal comma read as a thousands separator: 1,9 -> 19 > 2.1
    "German CPI 1,9% vs 2.1% expected",
    "German CPI 2,1% vs 2,05% expected",
    "US payrolls 12,50K vs 900K expected",
    # a % compared with a plain number of another size
    "US unemployment 4.2% vs 4,100 expected",
    # two releases with numbers of different kinds that happen to share a sign
    "US PCE 2.5% vs 2.7% expected; claims 220K vs 230K expected",
    # an unsigned change after a fall word: -0.5 or 0.5?
    "US retail sales fall 0.5% vs 0.3% expected",
    "UK GDP contracts 0.5% vs 0.3% expected",
    "Canada loses 10K jobs vs 20K expected",
    "US crude inventories draw 2.1M vs 1.5M expected",
    "US crude stocks fall by 2.1M vs 1.5M expected",
    "US crude stocks rise by 1.0M vs 1.5M expected draw",
    # the compared number is not the release
    "US 10-year yield 4.5% vs 4.2% expected after CPI",
    "US CPI prior revised 3.3% vs 3.0% expected",
    "US jobless claims 4-week average 225K vs 230K expected",
    # the headline states the opposite move in the same clause as the data
    "Sterling rises after UK inflation unexpectedly falls",
    "Pound falls after UK inflation unexpectedly rises",
    "Yields Fall As US CPI Unexpectedly Rises",
    "Lower-than-expected US CPI lifts dollar",
    "Stocks rally as US CPI hotter than expected",
    "Treasury yields tumble after US CPI hotter than expected",
    # a pair named with a slash, dash or run together
    "USD/JPY falls after US CPI tops forecasts",
    "EUR/USD jumps after US CPI tops forecasts",
    "EUR-USD rises as US CPI tops forecasts",
    "USDJPY drops after hotter US CPI beats forecasts",
    # another currency moving the same way: which way the pair goes is unclear
    "US CPI above expectations; yen strengthens",
    # oil price stated against the rule
    "OPEC+ unexpectedly cuts output, oil falls",
    "Oil jumps after OPEC+ unexpectedly raises output",
    "Oil prices rise as US crude stocks unexpectedly build",
    # a speaker label without an apostrophe-s
    "Fed Chair Zorn: inflation higher than expected",
    "Zorn: US inflation higher than expected",
    # a verb from another clause flipped the sign of a size ("50bp") or of "bigger than"
    "Dollar falls after Fed raises rates by 50bp vs 25bp expected",
    "Kiwi rises after RBNZ delivers bigger-than-expected rate cut",
    "Yen falls as BoJ hikes rates by 25bp vs 10bp expected",
    # a surprise word or comparison that belongs to a market, not to the release
    "Oil unexpectedly jumps as US jobless claims fall",
    "US jobless claims fall; oil unexpectedly jumps",
    "Gold rises unexpectedly as US CPI cools",
    "Gold rises more than expected after US CPI",
    "Dollar stronger than expected after US jobs data",
    "Yields higher than expected after US jobs data",
    "Oil tops forecasts as US CPI rises",
    "US retail sales rise; Fed's Zorn unexpectedly hawkish",
    # guidance or timing, not a decision: a delayed cut is hawkish, not dovish
    "ECB unexpectedly delays rate cut",
    "ECB unexpectedly signals rate cut",
    "Fed unexpectedly signals faster cuts",
    "BoE unexpectedly splits on rate cut",
    "Fed unexpectedly pauses rate hikes",
    # "beats" for inflation means a higher number, but the verb says it fell
    "US inflation falls, beating expectations",
])
def test_fixed_traps_give_no_direction(head):
    assert got(head) == {}


def test_story_headline_stating_the_opposite_blocks_the_story():
    hot = "US CPI hotter than expected"
    assert got(hot)["eurusd"] == "down"
    assert sp.read_story([hot, "Dollar slides after US data"]) == (None, "headline states the opposite move")
    assert sp.read_story([hot, "Treasury yields tumble"]) == (None, "headline states the opposite move")
    assert sp.read_story([hot, "EUR/USD jumps"]) == (None, "headline states the opposite move")
    # the same move stated elsewhere in the story is fine
    assert got(hot, "Dollar rallies after US data")["eurusd"] == "down"
    assert got(hot, "Gold falls")["eurusd"] == "down"  # gold has no rule


# --- numbers: formats that must still read right -------------------------------------------

@pytest.mark.parametrize("head,expected", [
    ("US nonfarm payrolls 1,250K vs 900K expected", ("jobs", "US", "above")),
    ("US jobless claims 230,000 vs 225K expected", ("unemployment", "US", "above")),
    ("Canada adds 1,000 jobs vs 2,500 expected", ("jobs", "CA", "below")),
    ("Canada CPI -0.2% vs -0.5% expected", ("inflation", "CA", "above")),
    ("Canada CPI −0.2% vs -0.5% expected", ("inflation", "CA", "above")),  # unicode minus
    ("UK GDP -0.1% m/m vs 0.1% expected", ("growth", "UK", "below")),
    ("UK GDP -0.1% m/m vs -0.3% expected", ("growth", "UK", "above")),
    ("Canada jobs -10.0K vs -20.0K expected", ("jobs", "CA", "above")),
    ("US retail sales -0.2% vs +0.3% expected", ("growth", "US", "below")),
    ("US crude inventories -2.1M vs -1.5M expected", ("oil_inventories", "US", "below")),
    ("US Q2 GDP 2.1% vs 2.5% expected", ("growth", "US", "below")),
    ("US GDP Q2 2.1% vs 2.5% expected", ("growth", "US", "below")),
    ("US CPI 3.1% vs 2.9% expected in Q2 2025", ("inflation", "US", "above")),
    ("US CPI 3.1% vs 2.9% expected on May 14", ("inflation", "US", "above")),
    ("US CPI for May 3.1% vs 2.9% expected", ("inflation", "US", "above")),
    ("US CPI Rises 0.4% M/M In May Vs 0.3% Expected", ("inflation", "US", "above")),
    ("US Inflation Rate YoY 3.1% vs 2.9% Exp.", ("inflation", "US", "above")),
    ("US Initial Jobless Claims 210K vs. 230K Est.", ("unemployment", "US", "below")),
    ("US NFP +250K vs +180K est.", ("jobs", "US", "above")),
    ("US CPI 3.1% (exp 2.9%)", ("inflation", "US", "above")),
    ("US CPI 3.1% (consensus 2.9%) (prior 3.3%)", ("inflation", "US", "above")),
    ("US Retail Sales 0.3% (Est -0.1%; Prev 0.5%)", ("growth", "US", "above")),
    ("US CPI 3.1% vs 2.9% fcst", ("inflation", "US", "above")),
    ("US CPI 3.1 vs 2.9 expected", ("inflation", "US", "above")),
    ("US inflation slows to 2.9% vs 2.8% expected", ("inflation", "US", "above")),
    ("US inflation slows to 2.9% vs 3.0% expected", ("inflation", "US", "below")),
    ("ECB cuts deposit rate to 2.0% vs 2.25% expected", ("rate_decision", "EZ", "below")),
    ("Fed holds rates at 4.5% vs 4.25% expected", ("rate_decision", "US", "above")),
    ("Fed cuts 25bp vs 50bp expected", ("rate_decision", "US", "above")),  # smaller cut: hawkish
    ("US 10-year Treasury yield rises after CPI 3.1% vs 2.9% expected", ("inflation", "US", "above")),
    ("US CPI 3.1% vs 2.9% expected; 10-year yield at 4.5%", ("inflation", "US", "above")),
    ("US jobless claims 210K vs 230K expected, 4-week average 225K", ("unemployment", "US", "below")),
])
def test_number_formats_read_right(head, expected):
    assert reading(head) == expected


@pytest.mark.parametrize("head", [
    "US CPI 3.1% vs 2.9% prior",
    "US CPI YY 3.1% vs prior revised 2.9%",
    "US CPI 3.1% vs 3.3% prior, 3.0% expected",  # which number is compared to which?
    "US CPI 3.1% (prior 3.3%, exp 3.0%)",
    "US CPI 3.1% (Prev 3.3%, Est 3.4%)",
    "US CPI 3.1%, prior revised to 3.3% from 2.9% expected",
    "US CPI expected 2.9%, actual 3.1%",  # order the patterns don't read: no guess
    "US CPI 3.1% from 2.9% expected",
    "US CPI tops 3%",  # a threshold, not a forecast
    "US payrolls top 200K",
    "Inflation tops 3% in Canada",
    "US CPI 3.1 percent vs 2.9 percent expected",
    "US crude stocks rise by 2.1M vs 1.5M expected draw",
    "US crude inventories build 2.1M vs draw of 1.5M expected",
    "Fed cuts 25bp; 2-year yields up 10bp vs 5bp expected",
    "US unemployment rate 4.1% vs 4.2% prior, 4.0% expected",
])
def test_numbers_that_are_unclear_give_nothing(head):
    assert got(head) == {}


def test_compare_number_helpers():
    assert sp.compare("2,1% vs 2,3% expected") is None  # decimal comma: not a thousands separator
    assert sp.compare("1,234K vs 1,200K expected") == "above"
    assert sp.compare("1,234,567 vs 1,200,000 expected") == "above"
    assert sp.compare("4.2% vs 4.1 expected") == "above"  # % with plain number of the same size
    assert sp.compare("4.2% vs 50 expected") is None  # over ten times off: not the same thing
    assert sp.compare("0.0% vs 0.3% expected") == "below"  # zero is not a size mismatch
    assert sp.compare("rises 0.5% vs 0.3% expected") == "above"
    assert sp.compare("falls 0.5% vs 0.3% expected") is None
    assert sp.compare("falls -0.5% vs 0.3% expected") == "below"  # signed: the sign is stated
    assert sp.compare("a 0.5% drop vs 0.3% expected") is None
    assert sp.compare("2.5% vs 2.7% expected; 220K vs 230K expected") is None
    assert sp.compare("2.5% vs 2.7% expected; 2.4% vs 2.6% expected") == "below"


# --- negation, speculation, speakers, case ---------------------------------------------------

@pytest.mark.parametrize("head", [
    "US CPI not higher than expected",
    "US CPI no higher than expected",
    "US CPI Doesn't Rise As Much As Expected",
    "US inflation never higher than expected this year",
    "Neither US CPI nor core above expectations",
    "US Inflation May Rise More Than Expected",
    "US Inflation Could Top Forecasts",
    "US payrolls likely to beat expectations",
    "US CPI expected to rise 0.3%, came in at 0.5%",
    "US CPI 3.1% vs 2.9% exp; Fed seen cutting",
    "Did US CPI beat expectations?",
    "US CPI hotter than expected, says Zorn",
    "ECB's Zorn says euro inflation hotter than expected",
    "Fed Governor Zorn: payrolls beat expectations",
    "Rate cut bets jump after US CPI cools more than expected",
    "Fed cut odds rise after CPI cools more than expected",
    "Markets pricing in faster ECB cuts after inflation misses",
])
def test_speculation_negation_and_speakers_give_nothing(head):
    assert got(head) == {}


def test_case_and_style_do_not_change_the_reading():
    for head in ("US INFLATION RISES MORE THAN EXPECTED", "US Inflation Rises More Than Expected",
                 "US inflation rises more-than-expected", "U.S. inflation rises more than expected"):
        assert reading(head) == ("inflation", "US", "above")
    # lower-case "us" may be the pronoun: no economy, so nothing (missed, never wrong)
    assert reading("us inflation rises more than expected") == "no economy"
    # "May" the month is not "may" the modal verb, in any case
    assert reading("US CPI For May 3.1% vs 2.9% Expected") == ("inflation", "US", "above")
    assert reading("US CPI May 3.1% vs 2.9% expected") == ("inflation", "US", "above")
    assert got("US May CPI 3.1% vs 2.9% expected") == {}  # read as "may": missed, never wrong
    # a data label before the colon is not a speaker
    assert reading("US CPI: actual 3.1% vs 2.9% forecast") == ("inflation", "US", "above")
    assert reading("ECB rate decision: deposit rate unexpectedly cut") == ("rate_decision", "EZ", "below")
    # a time with a colon is not a label
    assert got("US CPI revised higher? Data due at 14:30") == {}


# --- word surprises: signs per event ------------------------------------------------------------

@pytest.mark.parametrize("head,expected", [
    ("US inflation rises less than expected", ("inflation", "US", "below")),
    ("US inflation falls less than expected", ("inflation", "US", "above")),
    ("US inflation rises, beating expectations", ("inflation", "US", "above")),
    ("US CPI misses expectations", ("inflation", "US", "below")),
    ("US unemployment rate falls, beating expectations", ("unemployment", "US", "below")),
    ("US unemployment rate misses expectations", ("unemployment", "US", "above")),
    ("US jobless claims miss expectations", ("unemployment", "US", "above")),
    ("US jobless claims exceed expectations", ("unemployment", "US", "above")),
    ("UK unemployment rate rises less than expected", ("unemployment", "UK", "below")),
    ("Better than expected US unemployment rate", ("unemployment", "US", "below")),
    ("Worse-than-expected UK GDP", ("growth", "UK", "below")),
    ("US payrolls fall short of expectations", ("jobs", "US", "below")),
    ("Fed cuts rates by more than markets expected", ("rate_decision", "US", "below")),
    ("Fed raises rates less than many expected", ("rate_decision", "US", "below")),
    ("Bank of Japan surprises with rate hike", ("rate_decision", "JP", "above")),
    ("US crude stocks fall less than expected", ("oil_inventories", "US", "above")),
    ("US crude stocks rise less than expected", ("oil_inventories", "US", "below")),
    ("US CPI in surprise drop", ("inflation", "US", "below")),
    ("Surprise jump in US jobless claims", ("unemployment", "US", "above")),
    ("US jobless claims unexpectedly fall as layoffs ease", ("unemployment", "US", "below")),
    ("Euro jumps more than expected as ECB unexpectedly hikes", ("rate_decision", "EZ", "above")),
    ("Euro area inflation lower than forecast", ("inflation", "EZ", "below")),  # "euro" + the event
])
def test_word_signs_per_event(head, expected):
    assert reading(head) == expected


@pytest.mark.parametrize("head", [
    "US inflation disappoints",  # no expectation named, no number: which way?
    "US payrolls miss",
    "US CPI surprises to the upside",  # missed, never wrong
    "Fed unexpectedly leaves rates unchanged",
    "ECB surprises markets by holding rates",
    "BoJ unexpectedly scraps negative rates",
    "UK inflation unexpectedly holds steady",
    "US jobs beat expectations, unemployment rate rises",
    "US unemployment higher than expected but payrolls beat",
    "US NFP 250k vs 180k est; unemployment 4.0% vs 4.1% est",
    "US payrolls 250K vs 180K expected; wages 0.2% vs 0.3% expected",
    "Japan's unemployment rate unexpectedly rises, jobs-to-applicants ratio falls",
    "China CPI rises more than expected, US CPI due",
    "Eurozone inflation lower than the ECB expected",  # two "events": data and a bank
    "US wage growth beats expectations",  # no rule for wages
    "US job openings lower than expected",
    "US gasoline stocks fall more than expected",
    "US natural gas inventories rise more than expected",
    "Crude inventories fall, beating expectations",
])
def test_unclear_words_give_nothing(head):
    assert got(head) == {}


# --- the opposite move stated in the headline ----------------------------------------------------

@pytest.mark.parametrize("head", [
    "Dollar Falls As US CPI Comes In Hotter Than Expected",
    "Yen weakens after BoJ unexpectedly hikes",
    "Bond prices rise after hotter than expected US CPI",
    "Treasuries rally after hotter than expected US CPI",
    "Aussie falls after Australia CPI beats expectations",
    "Loonie weakens as Canada jobs beat expectations",
    "Kiwi slides after RBNZ unexpectedly hikes",
    "Swiss franc rises after SNB unexpectedly cuts rates",
    "US 10-year yields fall after payrolls beat forecasts",
    "US CPI tops forecasts, pushing Treasury yields lower",
    "US yields lower after CPI hotter than expected",
    "Japan inflation rises more than expected; yen weakens",
    "Euro sinks after Eurozone inflation unexpectedly accelerates",
    "Dollar slumps despite hotter-than-expected US CPI",
])
def test_headline_stating_the_opposite_blocks(head):
    assert got(head) == {}


@pytest.mark.parametrize("head,iid,way", [
    ("Higher-than-expected US CPI lifts dollar", "dxy", "up"),
    ("Dollar higher after US CPI beats expectations", "eurusd", "down"),
    ("US yields higher after CPI hotter than expected", "us10y", "up"),
    ("Euro higher after Eurozone inflation unexpectedly accelerates", "eurusd", "up"),
    ("Euro rises vs dollar after Eurozone inflation unexpectedly accelerates", "eurusd", "up"),
    ("Stocks fall as US CPI hotter than expected", "us500", "down"),
    ("Oil prices fall as US crude stocks unexpectedly build", "wti", "down"),
    ("US crude stocks fall more than expected", "wti", "up"),  # "crude stocks" is storage
    ("Crude inventories unexpectedly build", "brent", "down"),
    ("OPEC+ unexpectedly raises output", "wti", "down"),  # "output" is not the price
    ("Gold falls after hotter than expected US CPI", "us10y", "up"),
])
def test_same_way_or_unrelated_moves_keep_the_direction(head, iid, way):
    assert got(head)[iid] == way


# --- properties over the whole shared case set ---------------------------------------------------

NAMES = {"USD": "Dollar", "EUR": "Euro", "GBP": "Sterling", "JPY": "Yen", "CHF": "Swiss franc",
         "CAD": "Loonie", "AUD": "Aussie", "NZD": "Kiwi"}
DIRECTED = [c for c in CASES if c[2]]


@pytest.mark.parametrize("head,tags,expected", DIRECTED, ids=[c[0][:50] for c in DIRECTED])
def test_property_never_a_different_direction_under_noise(head, tags, expected):
    r, _ = sp.read_story([head])
    base = sp.moves(r, tags)
    assert base == expected
    ccy = sp.MARKETS.get(r.economy or "", (None,))[0]
    rule = sp._asset_moves(r)
    # speculation, a question, a speaker: nothing
    for noisy in (head + "?", "Zorn: " + head, "Fed's Zorn: " + head, "Analysts say " + head):
        assert sp.moves(sp.read_story([noisy])[0], tags) == {}, noisy
    if ccy in rule:
        name = NAMES[ccy]
        against = "falls" if rule[ccy] > 0 else "rises"
        along = "rises" if rule[ccy] > 0 else "falls"
        # the market said the opposite: nothing, in the same headline or another of the story
        assert sp.moves(sp.read_story([f"{name} {against} after {head}"])[0], tags) == {}
        assert sp.moves(sp.read_story([head, f"{name} {against} sharply"])[0], tags) == {}
        # the market agreed: the same directions, or nothing; never others
        same = sp.moves(sp.read_story([f"{name} {along} after {head}"])[0], tags)
        assert same in (expected, {})
        assert sp.moves(sp.read_story([head, f"{name} {along} sharply"])[0], tags) == expected
    # the same headline twice is the same story
    assert sp.moves(sp.read_story([head, head])[0], tags) == expected


@pytest.mark.parametrize("head,tags,expected", DIRECTED, ids=[c[0][:50] for c in DIRECTED])
def test_property_two_opposite_readings_never_pick_one(head, tags, expected):
    r, _ = sp.read_story([head])
    opposite = {"above": "lower", "below": "higher"}[r.surprise]
    if r.event.startswith("oil"):
        other = f"Crude inventories {opposite} than expected"
    elif r.event == "rate_decision":
        return  # "rate decision lower than expected" is not a headline anyone writes
    else:
        noun = {"inflation": "CPI", "jobs": "payrolls", "unemployment": "unemployment rate",
                "growth": "GDP"}[r.event]
        other = f"{sp.NAMES[r.economy]} {noun} {opposite} than expected"
    assert sp.read_story([head, other])[0] is None


# --- end to end: the model agreeing with a trap cannot bring a direction back -------------------

def _answers(form, channel="Softer UK inflation"):
    return json.dumps(dict(form, channel=channel)), json.dumps(form)


@pytest.mark.parametrize("head,form,reason", [
    ("Sterling rises after UK inflation unexpectedly falls",
     {"event": "inflation", "economy": "UK", "surprise": "below"}, "headline states the opposite move"),
    ("German CPI 1,9% vs 2.1% expected",
     {"event": "inflation", "economy": "EZ", "surprise": "above"}, "no stated surprise"),
    ("ECB unexpectedly delays rate cut",
     {"event": "rate_decision", "economy": "EZ", "surprise": "below"}, "speculation or comment"),
    ("US CPI isn't higher than expected",
     {"event": "inflation", "economy": "US", "surprise": "above"}, "speculation or comment"),
])
def test_compose_gives_no_direction_even_when_the_model_agrees(head, form, reason):
    r = why.compose(*_answers(form), [head], [("gbpusd", "GBP/USD"), ("eurusd", "EUR/USD"),
                                              ("us10y", "US 10Y")])
    assert r.moves == {}
    assert r.status == f"ok: no direction ({reason})"


def test_compose_channel_with_a_new_direction_word_is_rejected():
    form = {"event": "inflation", "economy": "UK", "surprise": "below"}
    r = why.compose(*_answers(form, "Rate cut hopes lift sterling"),
                    ["Sterling rises after UK inflation unexpectedly falls"], [("gbpusd", "GBP/USD")])
    assert r.text is None and r.status.startswith("rejected: GBP up")


# --- direction words added for the opposite-move check -------------------------------------------

@pytest.mark.parametrize("text,claim", [
    ("dollar lifts", ("USD", "up")), ("yen climbs", ("JPY", "up")), ("euro soars", ("EUR", "up")),
    ("yields spike", ("YIELDS", "up")), ("sterling advances", ("GBP", "up")),
    ("dollar sinks", ("USD", "down")), ("dollar sank", ("USD", "down")),
    ("yields tumble", ("YIELDS", "down")), ("aussie slumps", ("AUD", "down")),
    ("franc sags", ("CHF", "down")), ("loonie retreats", ("CAD", "down")), ("kiwi dips", ("NZD", "down")),
])
def test_new_direction_words(text, claim):
    assert d.claims(text) == {claim}
