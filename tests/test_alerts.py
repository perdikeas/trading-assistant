"""Phone alerts: quiet hours, the message, Telegram sending (mocked), and
that the bot token never appears in errors or logs."""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime, timezone

import httpx
import pytest

from meridian import alerts

TOKEN = "123456:dummy-not-a-real-telegram-token-abcdefghij"
CHAT = "4242"


def utc(h, m=0, month=12):
    return datetime(2026, month, 14, h, m, tzinfo=timezone.utc)


# --- quiet hours (Zurich is UTC+1 in December, UTC+2 in July) ----------------------

@pytest.mark.parametrize("when,quiet", [
    (utc(21, 59), False),  # 22:59 Zurich
    (utc(22, 0), True),    # 23:00
    (utc(2, 0), True),     # 03:00
    (utc(5, 59), True),    # 06:59
    (utc(6, 0), False),    # 07:00
    (utc(12, 0), False),
    (utc(21, 0, month=7), True),  # 23:00 summer time
])
def test_quiet_hours_wrap_midnight(when, quiet):
    assert alerts.in_quiet_hours(when, "23:00", "07:00") is quiet


def test_quiet_hours_same_day_and_off():
    assert alerts.in_quiet_hours(utc(11, 59), "13:00", "14:00") is False  # 12:59 Zurich
    assert alerts.in_quiet_hours(utc(12, 30), "13:00", "14:00") is True   # 13:30
    assert alerts.in_quiet_hours(utc(13, 0), "13:00", "14:00") is False   # 14:00: end excluded
    assert alerts.in_quiet_hours(utc(12, 0), "00:00", "00:00") is False   # equal: never quiet


# --- credentials ------------------------------------------------------------------

def test_credentials_need_both_and_a_sane_format():
    assert alerts.TelegramCreds.from_values(TOKEN, CHAT) is not None
    assert alerts.TelegramCreds.from_values(TOKEN, "-1001234567890") is not None
    for tok, chat in (("", CHAT), (TOKEN, ""), ("nonsense", CHAT), (TOKEN, "abc"),
                      (TOKEN + "\n", CHAT), ("1:short", CHAT)):
        assert alerts.TelegramCreds.from_values(tok, chat) is None, (tok, chat)


def test_credentials_never_in_repr():
    c = alerts.TelegramCreds.from_values(TOKEN, CHAT)
    assert TOKEN not in repr(c) and CHAT not in repr(c)


# --- message ----------------------------------------------------------------------

def test_message_has_headline_tags_why_and_link():
    text = alerts.format_message(85, ["us100", "us10y"], "Zembla CPI rises 3.1%",
                                 "https://a.example/x", "Hotter CPI → higher yields.")
    lines = text.split("\n")
    assert lines[0] == "MERIDIAN 85 · us100 us10y"
    assert lines[1] == "Zembla CPI rises 3.1%"
    assert lines[2] == "Interpretation: Hotter CPI → higher yields."
    assert lines[3] == "https://a.example/x"


def test_message_without_why_and_with_long_title():
    text = alerts.format_message(80, ["gold"], "Z" * 5000, "https://a.example/x", None)
    assert "Interpretation" not in text and len(text) <= alerts.MAX_MESSAGE


# --- sending ----------------------------------------------------------------------

def run(coro):
    return asyncio.run(coro)


async def send(handler, text="hello"):
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as c:
        await alerts.send_telegram(c, alerts.TelegramCreds.from_values(TOKEN, CHAT), text)


def test_send_posts_plain_text_without_preview():
    seen = []

    def handler(req):
        seen.append(req)
        return httpx.Response(200, json={"ok": True, "result": {}})
    run(send(handler, "Zembla <b>news</b>"))
    body = json.loads(seen[0].content)
    assert seen[0].url.path == f"/bot{TOKEN}/sendMessage"
    assert body == {"chat_id": CHAT, "text": "Zembla <b>news</b>", "disable_web_page_preview": True}
    assert "parse_mode" not in body  # plain text: nothing in a headline is interpreted


@pytest.mark.parametrize("handler,msg", [
    (lambda r: httpx.Response(401, json={"ok": False, "description": "Unauthorized"}), "HTTP 401"),
    (lambda r: httpx.Response(200, json={"ok": False, "description": "chat not found"}), "chat not found"),
    (lambda r: httpx.Response(200, content=b"<html>"), "not JSON"),
])
def test_send_failures(handler, msg):
    with pytest.raises(alerts.AlertError, match=msg):
        run(send(handler))


def test_token_never_leaks_in_errors_or_logs(caplog):
    caplog.set_level(logging.DEBUG)

    def handler(req):
        raise httpx.ConnectError(f"cannot reach {req.url}")  # httpx errors can carry the URL
    with pytest.raises(alerts.AlertError) as exc:
        run(send(handler))
    assert TOKEN not in str(exc.value)
    assert TOKEN not in caplog.text

    def echo(req):
        return httpx.Response(400, json={"ok": False, "description": f"bad {req.url}"})
    with pytest.raises(alerts.AlertError) as exc:
        run(send(echo))
    assert TOKEN not in str(exc.value) and "[token]" in str(exc.value)
