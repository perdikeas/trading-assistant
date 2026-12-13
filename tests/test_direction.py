"""Direction conventions: what an instrument's move implies (currency pairs,
yields, oil, gold, stocks) and which moves a text states."""

import pytest

from meridian import direction as d

GROUPS = {"eurusd": "fx_crypto", "usdjpy": "fx_crypto", "usdcad": "fx_crypto", "usdchf": "fx_crypto",
          "audusd": "fx_crypto", "eurchf": "gauges", "dxy": "gauges", "us10y": "yields",
          "wti": "commodities", "brent": "commodities", "gold": "commodities",
          "us100": "indices", "ger40": "indices"}


@pytest.mark.parametrize("iid,move,implied", [
    ("eurusd", "up", {("EUR", "up"), ("USD", "down")}),
    ("usdjpy", "up", {("USD", "up"), ("JPY", "down")}),
    ("usdcad", "down", {("USD", "down"), ("CAD", "up")}),
    ("eurchf", "down", {("EUR", "down"), ("CHF", "up")}),
    ("dxy", "up", {("USD", "up")}),
    ("us10y", "up", {("YIELDS", "up"), ("BONDS", "down")}),
    ("wti", "down", {("OIL", "down")}),
    ("gold", "up", {("GOLD", "up")}),
    ("us100", "down", {("STOCKS", "down")}),
])
def test_implications(iid, move, implied):
    assert d.implied(iid, GROUPS[iid], move) >= implied


@pytest.mark.parametrize("text,claims", [
    ("CAD stronger", {("CAD", "up")}),
    ("stronger Canadian dollar", {("CAD", "up")}),
    ("weaker dollar", {("USD", "down")}),
    ("support for USD", {("USD", "up")}),
    ("higher yields", {("YIELDS", "up")}),
    ("Treasury yields jump", {("YIELDS", "up")}),
    ("bond prices fall", {("BONDS", "down")}),
    ("higher oil prices", {("OIL", "up")}),
    ("pressure on stocks", {("STOCKS", "down")}),
    ("yen weakens", {("JPY", "down")}),
    ("Hotter inflation", set()),
    ("more Fed tightening priced", set()),
    ("Less oil supply", set()),  # "less supply" is not "oil down"
    ("Swiss franc rallies", {("CHF", "up")}),
    ("us100 down", {("us100", "down")}),
])
def test_claims(text, claims):
    assert d.claims(text, ids={"us100", "usdcad"}) == claims


@pytest.mark.parametrize("text,stated", [
    ("Trade pact → CAD stronger", {("CAD", "up")}),
    ("Hawkish Fed → higher yields → stronger dollar", {("YIELDS", "up"), ("USD", "up")}),
    ("Supply threat → higher oil", {("OIL", "up")}),
    ("Risk-off → pressure on stocks", {("STOCKS", "down")}),
    ("Bond buying → bond prices up", {("BONDS", "up")}),
    ("Euro jumps after ECB cuts rates", {("EUR", "up")}),
    ("Yen firmer against the dollar", set()),  # two assets in one clause: unclear
    ("Hotter inflation → more tightening priced", set()),
])
def test_claims_per_clause(text, stated):
    assert d.claims(text) == stated


@pytest.mark.parametrize("channel,moves,bad", [
    ("Stronger jobs → higher US yields", {"eurusd": "down"}, "YIELDS up not backed by a checked direction"),
    ("Stocks plunge → bond yields up, gold up", {"us500": "down", "gold": "up"},
     "YIELDS up not backed by a checked direction"),
    ("Hawkish Fed → higher yields → stronger dollar", {"us10y": "up", "eurusd": "down"}, None),
    ("Trade deal → CAD stronger", {"usdcad": "down"}, None),
    ("Hotter inflation → more tightening priced", {"us10y": "up"}, None),
    ("Supply disruption → oil up", {"wti": "up"}, None),
])
def test_unsupported(channel, moves, bad):
    groups = dict(GROUPS, us500="indices")
    assert d.unsupported(channel, moves, groups) == bad
