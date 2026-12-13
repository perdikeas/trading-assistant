"""Prices: 1-minute bars from Yahoo's public chart data, and how much an
instrument moved after a story compared with its usual move.

Free and unofficial: Yahoo's chart endpoint (what the yfinance library wraps),
called directly with our own honest User-Agent. Data is delayed (minutes for
futures and FX, more for some indices) and labelled as such.
"""

from __future__ import annotations

import bisect
import math
import re
import statistics
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from urllib.parse import quote

import httpx

STALE = timedelta(minutes=2)  # a bar older than this at time t means no price at t
MIN_SAMPLES = 20  # fewer windows than this: no typical move
MAX_RATIO = 20.0  # cap on "times the usual move"
CHART_URL = "https://query1.finance.yahoo.com/v8/finance/chart/{ticker}"
CHART_PARAMS = {"interval": "1m", "range": "5d"}  # 1-minute bars go back about a week
TICKER_RE = re.compile(r"^[A-Za-z0-9^=.\-]{1,20}$")
MAX_BODY = 5_000_000  # bytes; a 5-day 1-minute reply is far smaller

Bars = list[tuple[datetime, float]]


def _number(x) -> float | None:
    if isinstance(x, bool) or not isinstance(x, (int, float)):
        return None
    x = float(x)
    return x if math.isfinite(x) else None


def parse_chart(data: object) -> Bars:
    """[(time UTC, close)] from a Yahoo chart JSON reply, oldest first.
    Anything malformed is dropped, never guessed."""
    try:
        res = data["chart"]["result"][0]  # type: ignore[index]
        stamps = res["timestamp"]
        closes = res["indicators"]["quote"][0]["close"]
    except (KeyError, IndexError, TypeError):
        return []
    if not isinstance(stamps, list) or not isinstance(closes, list) or len(stamps) != len(closes):
        return []
    out: Bars = []
    for t, c in zip(stamps, closes):
        c = _number(c)
        if c is None or isinstance(t, bool) or not isinstance(t, int):
            continue
        try:
            when = datetime.fromtimestamp(t, timezone.utc)
        except (OverflowError, OSError, ValueError):
            continue
        out.append((when, c))
    out.sort(key=lambda b: b[0])
    return out


def close_at(bars: Bars, t: datetime) -> float | None:
    """The close of the last bar at or before t, if that bar is recent enough."""
    i = bisect.bisect_right(bars, t, key=lambda b: b[0]) - 1
    if i < 0 or t - bars[i][0] > STALE:
        return None
    return bars[i][1]


def window_prices(bars: Bars, t0: datetime, minutes: int) -> tuple[float, float] | None:
    """(close just before t0, close at t0 + minutes). The baseline is the
    minute before the story: the bar stamped with the story's own minute may
    already contain the move. None until the data reaches t0 + minutes (a
    delayed feed must not freeze an earlier price as the window's end)."""
    end = t0 + timedelta(minutes=minutes)
    if not bars or bars[-1][0] < end:
        return None
    a = close_at(bars, t0 - timedelta(minutes=1))
    b = close_at(bars, end)
    if a is None or b is None:
        return None
    return a, b


def move_after(bars: Bars, t0: datetime, minutes: int) -> float | None:
    """Absolute change from just before t0 to t0 + minutes (price units)."""
    w = window_prices(bars, t0, minutes)
    return None if w is None else abs(w[1] - w[0])


def typical_move(bars: Bars, minutes: int, before: datetime | None = None) -> float | None:
    """Median absolute change over `minutes`, from bars up to `before`.
    The later price is taken the same way as for a story (the last bar at most
    STALE old), so 2-minute bars work and overnight and weekend gaps are skipped."""
    if before is not None:
        bars = bars[:bisect.bisect_right(bars, before, key=lambda b: b[0])]
    step = timedelta(minutes=minutes)
    changes = []
    for t, c in bars:
        if before is not None and t + step > before:
            break  # only whole windows
        later = close_at(bars, t + step)
        if later is not None:
            changes.append(abs(later - c))
    if len(changes) < MIN_SAMPLES:
        return None
    return statistics.median(changes)


@dataclass(frozen=True)
class WindowMove:
    minutes: int
    base: float
    after: float
    ratio: float  # |after - base| / typical move, capped at MAX_RATIO


def reaction_detail(bars: Bars, t0: datetime, windows: tuple[int, ...] = (5, 30)) -> list[WindowMove]:
    """One WindowMove per window that has data (none while a market is closed)."""
    out: list[WindowMove] = []
    for m in windows:
        w = window_prices(bars, t0, m)
        typ = typical_move(bars, m, before=t0)
        if w is None or typ is None:
            continue
        mv = abs(w[1] - w[0])
        if typ == 0:
            ratio = 0.0 if mv == 0 else MAX_RATIO
        else:
            ratio = min(mv / typ, MAX_RATIO)
        out.append(WindowMove(m, w[0], w[1], ratio))
    return out


def reaction(bars: Bars, t0: datetime, windows: tuple[int, ...] = (5, 30)) -> dict[int, float]:
    """{minutes: move after t0 / typical move} for each window with data."""
    return {w.minutes: w.ratio for w in reaction_detail(bars, t0, windows)}


class PriceError(Exception):
    pass


async def fetch_bars(client: httpx.AsyncClient, ticker: str) -> Bars:
    """1-minute bars for the last few days. Raises PriceError with a short
    reason (shown in the status footer) when the data is unavailable."""
    if not TICKER_RE.match(ticker):
        raise PriceError(f"bad ticker {ticker!r}")
    url = CHART_URL.format(ticker=quote(ticker, safe=""))
    try:
        resp = await client.get(url, params=CHART_PARAMS)
    except httpx.HTTPError as exc:
        raise PriceError(f"{ticker}: {type(exc).__name__}") from None
    if resp.status_code != 200:
        raise PriceError(f"{ticker}: HTTP {resp.status_code}")
    if len(resp.content) > MAX_BODY:
        raise PriceError(f"{ticker}: reply too large")
    try:
        data = resp.json()
    except ValueError:
        raise PriceError(f"{ticker}: not JSON") from None
    bars = parse_chart(data)
    if not bars:
        raise PriceError(f"{ticker}: no price data")
    return bars


def reaction_ticker(instrument) -> str | None:
    """The ticker used for price reaction: the first one of a focus or context
    instrument. Linked groups (baskets of stocks) are not used."""
    if instrument.tier == "linked" or not instrument.tickers:
        return None
    return instrument.tickers[0]
