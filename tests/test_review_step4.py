"""Regression tests for the step 4 review: headlines that used to give a
wrong (or unclear) direction, and Telegram errors that could carry personal
data. A missing direction is acceptable; a wrong one is not."""

from __future__ import annotations

import asyncio

import httpx
import pytest

from meridian import alerts
from meridian import surprise as sp
from meridian.direction import claims

TOKEN = "123456:dummy-not-a-real-telegram-token-abcdefghij"
LONG_CHAT = "-100" + "7" * 9  # built at run time: no chat-ID-like literal in the repo


# --- surprise reading: no direction when the headline is unclear --------------------

@pytest.mark.parametrize("head", [
    # an unsigned number after a fall word: -0.5% or 0.5%? (was read "above")
    "US GDP contraction of 0.5% vs 0.2% expected",
    "Japan GDP shrinks an annualised 0.5% vs 0.2% expected",
    "US GDP down 0.5% vs 0.2% expected",
    "US retail sales negative 0.5% vs 0.2% forecast",
    # a second, unlabelled figure (core) pointing the other way (was "below")
    "UK CPI 3.4% y/y vs 3.5% expected; core 3.6% vs 3.5%",
    "US CPI 3.4% (exp. 3.5%), core 3.6% (3.5%)",
    "US CPI 2.9% y/y vs 3.0% expected, 3.1% prior; core 3.3% vs 3.2%",
    # the surprise belongs to something else in the headline (was a direction)
    "Fed cuts rates; dissent higher than expected",
    "US CPI rises 0.3%, energy prices lower than expected",
    "US GDP grows 2%, consumer spending weaker than expected",
    # a second result in a contrast clause (was "above")
    "US core PCE higher than expected but headline lower",
    "US retail sales higher than expected ex-autos, headline lower",
])
def test_unclear_headlines_give_no_direction(head):
    reading, reason = sp.read(head)
    assert reading is None, (head, reading)
    assert reason != "ok"


@pytest.mark.parametrize("head", [
    "US CPI higher than expected; S&P 500 rallies",
    "US CPI higher than expected; Nasdaq surges",
    "Wall Street rallies after US CPI higher than expected",
    "US CPI higher than expected; dollar index slips",
    "US CPI higher than expected; buck slips",
    "Canadian jobs beat expectations; loonie slips",
    "UK CPI higher than expected; cable falls",
    "UK CPI higher than expected; gilts rally",
    "Japan CPI higher than expected; Nikkei jumps",
    "US CPI higher than expected; dollar fell",
    "US CPI higher than expected; Treasuries rallied",
])
def test_headline_stating_the_opposite_market_move_gives_no_direction(head):
    assert sp.read(head) == (None, "headline states the opposite move")
    assert sp.read_story([head])[0] is None


@pytest.mark.parametrize("head,surprise", [
    # still read: the number is a level ("falls to"), or one labelled figure
    ("US unemployment rate falls to 4.1% vs 4.3% expected", "below"),
    ("US CPI: 3.1% (exp. 2.9%)", "above"),
    ("US CPI Actual 3.1% (Forecast 3.3%)", "below"),
    ("US CPI 3.1% vs forecast 2.9%", "above"),
    ("ECB cuts rates, more than expected", "below"),
    ("Payrolls surge in March, beating expectations in the US", "above"),
    ("US CPI higher than expected; dollar rallies", "above"),
])
def test_clear_headlines_still_read(head, surprise):
    reading, reason = sp.read(head)
    assert reason == "ok" and reading.surprise == surprise


def test_past_tense_and_index_names_count_as_market_claims():
    assert claims("dollar fell") == {("USD", "down")}
    assert claims("s&p 500 rallied") == {("STOCKS", "up")}
    assert claims("gilts slipped") == {("BONDS", "down")}
    assert claims("dollar index rose") == {("USD", "up")}


# --- Telegram errors never carry the chat ID -----------------------------------------

def _send(handler):
    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as c:
            await alerts.send_telegram(c, alerts.TelegramCreds.from_values(TOKEN, LONG_CHAT), "hi")
    return asyncio.run(go())


def test_chat_id_redacted_from_telegram_error():
    def echo(req):
        return httpx.Response(400, json={"ok": False, "description": f"chat {LONG_CHAT} not found"})
    with pytest.raises(alerts.AlertError) as exc:
        _send(echo)
    assert LONG_CHAT not in str(exc.value) and "[chat]" in str(exc.value)


def test_non_httpx_error_names_the_type_only():
    def boom(req):
        raise httpx.InvalidURL(f"bad url {req.url}")  # not an httpx.HTTPError
    with pytest.raises(alerts.AlertError) as exc:
        _send(boom)
    assert TOKEN not in str(exc.value) and str(exc.value) == "Telegram: InvalidURL"
    assert exc.value.retry is False


# --- the line: every headline of a story can block a direction -----------------------

def test_fourth_headline_stating_the_opposite_blocks_the_direction():
    import json

    from meridian import why
    form = {"event": "inflation", "economy": "US", "surprise": "above"}
    first = json.dumps(dict(form, channel="Hotter inflation"))
    heads = ["US CPI higher than expected"] * 3
    tags = [("eurusd", "EUR/USD")]
    assert why.compose(first, json.dumps(form), heads, tags).moves == {"eurusd": "down"}
    blocked = why.compose(first, json.dumps(form), heads + ["Dollar slides after US CPI"], tags)
    assert blocked.moves == {} and "eurusd" not in (blocked.line or "")


@pytest.mark.parametrize("head", [
    "US CPI beat expectations last month; today's data due",
    "US payrolls beat forecasts last week, CPI ahead",
])
def test_old_or_upcoming_data_gives_no_direction(head):
    from meridian import surprise as sp
    assert sp.read_story([head]) == (None, "speculation or comment")
