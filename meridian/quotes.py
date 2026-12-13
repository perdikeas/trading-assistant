"""Delayed quotes for the top bar and the markets panel: last price, change
since the previous close and a small sparkline, from Yahoo's public batch
"spark" endpoint (free, unofficial, delayed; the same data yfinance wraps).

Anything malformed is dropped, never guessed; a failed fetch keeps the
previous quotes and is shown in the status footer.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import datetime, timezone

import httpx

from .prices import TICKER_RE, PriceError

SPARK_URL = "https://query1.finance.yahoo.com/v8/finance/spark"
BATCH = 20  # symbols per request (the endpoint's limit)
SPARK_POINTS = 96  # 15-minute bars: about one trading day
MAX_BODY = 2_000_000  # bytes; a 20-symbol 5-day reply is far smaller


def _num(x) -> float | None:
    if isinstance(x, bool) or not isinstance(x, (int, float)):
        return None
    x = float(x)
    return x if math.isfinite(x) else None


@dataclass(frozen=True)
class Quote:
    last: float
    prev: float | None  # previous close (Yahoo) or previous official value
    points: tuple[float, ...] = field(default=())
    as_of: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    source: str = "Yahoo"
    kind: str = "delayed"  # delayed | eod | monthly

    @property
    def direction(self) -> str:
        if self.prev is None or self.last == self.prev:
            return ""
        return "up" if self.last > self.prev else "down"

    def change_label(self, group: str) -> str | None:
        """Change since the previous close: basis points for yields, else percent."""
        if self.prev is None:
            return None
        if group == "yields":  # quoted in percent: 0.01 = 1 bp
            bp = (self.last - self.prev) * 100
            return f"{bp:+.1f}bp" if math.isfinite(bp) else None
        if self.prev == 0:
            return None
        pct = (self.last - self.prev) / abs(self.prev) * 100
        return f"{pct:+.2f}%" if math.isfinite(pct) else None  # absurd values: no change, not "inf"


def fmt_value(v: float, group: str) -> str:
    if group == "yields":
        return f"{v:.3f}%"
    a = abs(v)
    if a >= 10000:
        return f"{v:,.0f}"
    if a >= 10:
        return f"{v:,.2f}"
    return f"{v:.4f}"


def spark_path(points, width: float = 100.0, height: float = 20.0, pad: float = 2.0) -> str:
    """SVG polyline points for a sparkline in a width x height box."""
    pts = list(points)
    if len(pts) < 2:
        return ""
    lo, hi = min(pts), max(pts)
    if not math.isfinite(hi - lo):  # absurd range: no line rather than "nan" points
        return ""
    out = []
    for i, p in enumerate(pts):
        x = i / (len(pts) - 1) * width
        y = height / 2 if hi == lo else height - pad - (p - lo) / (hi - lo) * (height - 2 * pad)
        out.append(f"{x:.1f},{y:.1f}")
    return " ".join(out)


def parse_spark(data: object) -> dict[str, Quote]:
    """{ticker: Quote} from a spark reply; malformed entries are left out."""
    if not isinstance(data, dict):
        return {}
    out: dict[str, Quote] = {}
    for ticker, entry in data.items():
        if not isinstance(entry, dict):
            continue
        stamps, closes = entry.get("timestamp"), entry.get("close")
        if not isinstance(stamps, list) or not isinstance(closes, list) or len(stamps) != len(closes):
            continue
        bars = []
        for t, c in zip(stamps, closes):
            c = _num(c)
            if c is None or isinstance(t, bool) or not isinstance(t, int):
                continue
            try:
                when = datetime.fromtimestamp(t, timezone.utc)
            except (OverflowError, OSError, ValueError):
                continue
            bars.append((when, c))
        if not bars:
            continue
        bars.sort(key=lambda b: b[0])
        out[str(ticker)] = Quote(last=bars[-1][1], prev=_num(entry.get("previousClose")),
                                 points=tuple(c for _, c in bars[-SPARK_POINTS:]), as_of=bars[-1][0])
    return out


async def _batch(client: httpx.AsyncClient, symbols: list[str]) -> dict[str, Quote]:
    params = {"symbols": ",".join(symbols), "range": "5d", "interval": "15m"}
    try:
        resp = await client.get(SPARK_URL, params=params, timeout=20.0)
    except httpx.HTTPError as exc:
        raise PriceError(f"Yahoo quotes: {type(exc).__name__}") from None
    if resp.status_code != 200:
        raise PriceError(f"Yahoo quotes: HTTP {resp.status_code}")
    if len(resp.content) > MAX_BODY:
        raise PriceError("Yahoo quotes: reply too large")
    try:
        data = resp.json()
    except (ValueError, RecursionError):  # RecursionError: absurdly nested reply
        raise PriceError("Yahoo quotes: reply not JSON") from None
    return parse_spark(data)


async def fetch_quotes(client: httpx.AsyncClient, tickers) -> dict[str, Quote]:
    """Quotes for the tickers, 20 per request. A failing batch is skipped;
    PriceError only when nothing at all came back."""
    wanted = list(dict.fromkeys(t for t in tickers if TICKER_RE.fullmatch(t)))
    if not wanted:
        return {}
    out: dict[str, Quote] = {}
    error = None
    for i in range(0, len(wanted), BATCH):
        chunk = wanted[i:i + BATCH]
        try:
            got = await _batch(client, chunk)
        except PriceError as exc:
            error = exc
            continue
        out.update({t: q for t, q in got.items() if t in chunk})
    if not out:
        raise error or PriceError("Yahoo quotes: no quotes")
    return out
