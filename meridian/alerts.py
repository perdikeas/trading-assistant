"""Phone alerts through a free Telegram bot. The token and chat ID come only
from .env; they are never logged, shown or put in an error message."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, time

import httpx

from .timeutil import ZURICH

MAX_MESSAGE = 4000  # Telegram allows 4096 characters
API = "https://api.telegram.org/bot{token}/sendMessage"
_TOKEN = re.compile(r"^\d{5,16}:[A-Za-z0-9_-]{30,}$")
_CHAT = re.compile(r"^-?\d{1,20}$")


class AlertError(Exception):
    def __init__(self, message: str, retry: bool = False):
        super().__init__(message)
        self.retry = retry  # True only when the message certainly was not delivered


@dataclass(frozen=True)
class TelegramCreds:
    token: str = field(repr=False)
    chat_id: str = field(repr=False)

    @classmethod
    def from_values(cls, token: str, chat_id: str) -> TelegramCreds | None:
        """Both set and well-formed, else None (alerts off)."""
        if not _TOKEN.fullmatch(token or "") or not _CHAT.fullmatch(chat_id or ""):
            return None
        return cls(token, chat_id)


def _hhmm(s: str) -> time:
    h, m = s.split(":")
    return time(int(h), int(m))


def in_quiet_hours(now: datetime, start: str, end: str) -> bool:
    """True from `start` up to (not including) `end`, Zurich time; the window
    may wrap past midnight. start == end: never quiet."""
    t = now.astimezone(ZURICH).time()
    a, b = _hhmm(start), _hhmm(end)
    if a == b:
        return False
    if a < b:
        return a <= t < b
    return t >= a or t < b


def format_message(score: int, tags: list[str], title: str, url: str, why: str | None,
                   textbook: bool = False) -> str:
    """Plain text (no parse mode), so nothing in a headline is interpreted.
    textbook: the line carries directions (the textbook first reaction to a
    surprise stated in the headline, not yet checked against the market)."""
    head = f"MERIDIAN {score} · {' '.join(tags)}"
    label = "Interpretation (textbook reaction)" if textbook else "Interpretation"
    tail = ([f"{label}: {why}"] if why else []) + [url]
    room = MAX_MESSAGE - len(head) - sum(len(x) + 1 for x in tail) - 1
    if len(title) > room:
        title = title[:max(room - 1, 0)] + "…"
    text = "\n".join([head, title] + tail)
    return text if len(text) <= MAX_MESSAGE else text[:MAX_MESSAGE - 1] + "…"


def _redact(text: str, creds: TelegramCreds) -> str:
    text = text.replace(creds.token, "[token]")
    if len(creds.chat_id.lstrip("-")) >= 5:  # personal data; short ones would hit other numbers
        text = text.replace(creds.chat_id, "[chat]")
    return text


async def send_telegram(client: httpx.AsyncClient, creds: TelegramCreds, text: str) -> None:
    """Send one message. Raises AlertError with a short reason, token removed."""
    body = {"chat_id": creds.chat_id, "text": text, "disable_web_page_preview": True}
    try:
        resp = await client.post(API.format(token=creds.token), json=body, timeout=20.0)
    except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
        # no connection was made, so nothing was delivered: safe to try again
        raise AlertError(f"Telegram: {type(exc).__name__}", retry=True) from None
    except Exception as exc:  # noqa: BLE001 - httpx.InvalidURL etc. are not HTTPError
        # str(exc) can contain the request URL, and so the token: name the type only
        raise AlertError(f"Telegram: {type(exc).__name__}") from None
    try:
        data = resp.json()
    except ValueError:
        raise AlertError(f"Telegram HTTP {resp.status_code}, reply not JSON") from None
    if resp.status_code != 200 or not (isinstance(data, dict) and data.get("ok")):
        desc = str(data.get("description", "")) if isinstance(data, dict) else ""
        raise AlertError(_redact(f"Telegram HTTP {resp.status_code}: {desc[:150]}", creds))
