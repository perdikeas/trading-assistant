"""Text helpers for story matching (step 2). Headlines here are invented."""

import pytest

from meridian.text import numbers_conflict, strip_attribution, tokens, value_numbers


@pytest.mark.parametrize("raw,expected", [
    ("FinancialJuice: Freedonia passes stopgap bill", "Freedonia passes stopgap bill"),
    ("FinancialJuice:Freedonia passes stopgap bill", "Freedonia passes stopgap bill"),
    ("Freedonia passes stopgap bill - FT", "Freedonia passes stopgap bill"),
    ("Freedonia passes stopgap bill – Reuters", "Freedonia passes stopgap bill"),
    ("Chipmaker gives staff extra stock - Business Insider. $NVDA", "Chipmaker gives staff extra stock"),
    ("Freedonia passes stopgap bill", "Freedonia passes stopgap bill"),
    ("Pre-market: stocks rise", "Pre-market: stocks rise"),  # a hyphen is not an attribution
    ("", ""),
])
def test_strip_attribution(raw, expected):
    assert strip_attribution(raw) == expected


def test_tokens_stem_and_drop_stopwords():
    t = tokens("FinancialJuice: The Zemblan fireworks factory explosions kill 11")
    assert "zembl" in t and "explo" in t and "11" in t
    assert "the" not in t and "financialjuice" not in t and "finan" not in t
    # same stem for related forms
    assert tokens("Freedonian government collapses") & tokens("Freedonia's government collapsed") >= {"freed", "gover", "colla"}


def test_tokens_keep_percentages_and_apostrophes():
    t = tokens("Fed’s Cook sees CPI at 3.7%")
    assert "3.7%" in t and "cook" in t and "fed" in t


@pytest.mark.parametrize("title,expected", [
    ("CPI rises 2.9% y/y", {"2.9%"}),
    ("CPI rises 2.9 % y/y", {"2.9%"}),
    ("ECB cuts by 25bp to 2.00%", {"25bp", "2%"}),
    ("ECB cuts by 25 bps", {"25bp"}),
    ("EUR/USD falls below 1.10", {"1.1"}),
    ("Payrolls up 150k, unemployment 4.1%", {"150k", "4.1%"}),
    ("Oil at $82.50 a barrel", {"82.5"}),
    ("Company raises $1.2bn", {"1.2bn"}),
    ("11 dead in blast, 2026 budget, G20 summit", set()),  # plain counts, years, names
    ("No numbers here", set()),
])
def test_value_numbers(title, expected):
    assert value_numbers(title) == expected


@pytest.mark.parametrize("a,b,conflict", [
    ("CPI rises 2.9% y/y in November", "CPI rises 3.1% y/y in November", True),
    ("CPI rises 2.9% y/y", "US inflation at 2.9% as prices climb", False),
    ("CPI rises 2.9% y/y, core 3.1%", "Core CPI 3.1%", False),        # one shared value
    ("CPI rises 2.9% y/y", "Inflation report shows prices rising", False),  # one side has none
    ("11 dead in factory blast", "Seven killed in factory blast", False),  # counts don't block
])
def test_numbers_conflict(a, b, conflict):
    assert numbers_conflict(a, b) is conflict
