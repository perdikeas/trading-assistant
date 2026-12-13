"""The market board behind the top bar and the markets panel: delayed quotes
(Yahoo) for everything with a ticker, official end-of-day values for yields
without one, and derived spreads. Kept in memory and refreshed in the
background; each value carries its source and freshness.
"""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass
from datetime import date, datetime, timedelta

import httpx

from .config import SourceConfig
from .quotes import SPARK_URL, Quote, fetch_quotes, fmt_value, spark_path
from .prices import PriceError
from .timeutil import ZURICH
from .yields import SOURCES, UNAVAILABLE, Series, YieldError, fetch_source

log = logging.getLogger("meridian.market")

GROUPS = [("indices", "Indices"), ("commodities", "Commodities"), ("fx_crypto", "FX & crypto"),
          ("yields", "Yields"), ("gauges", "Gauges"), ("linked", "Linked stocks")]
DELAYED_FOR = timedelta(minutes=30)  # a quote newer than this counts as current (delayed)
OFFICIAL_POINTS = 30  # official values in a yield sparkline

# (id, name, a, b): a - b in basis points, on dates both have
SPREADS = [
    ("us2s10s", "US 2s10s", "us10y", "us2y"),
    ("us_de10", "US–Bund 10Y", "us10y", "de10y"),
    ("us_jp10", "US–JGB 10Y", "us10y", "jp10y"),
    ("oat_bund", "OAT–Bund 10Y", "fr10y", "de10y_m"),
    ("btp_bund", "BTP–Bund 10Y", "it10y", "de10y_m"),
]

QUOTES_SOURCE = SourceConfig(id="quotes", outlet="Yahoo quotes", kind="prices", tier="other", url=SPARK_URL)


def status_sources() -> list[SourceConfig]:
    """The market data sources, listed in the status footer."""
    return [QUOTES_SOURCE] + [SourceConfig(id=s.id, outlet=s.outlet, kind="yields", tier="official",
                                           url=s.home) for s in SOURCES]


@dataclass(frozen=True)
class Spread:
    value: float  # basis points
    change: float | None  # since the previous common date
    on: date


def spread(a: Series, b: Series) -> Spread | None:
    common = sorted(set(dict(a)) & set(dict(b)))
    if not common:
        return None
    da, db_ = dict(a), dict(b)

    def at(d):
        return round((da[d] - db_[d]) * 100, 1)
    last = at(common[-1])
    change = round(last - at(common[-2]), 1) if len(common) > 1 else None
    return Spread(last, change, common[-1])


def _zurich(dt: datetime, fmt: str) -> str:
    return dt.astimezone(ZURICH).strftime(fmt)


class MarketBoard:
    def __init__(self, instruments):
        self.instruments = list(instruments)
        self.quotes: dict[str, Quote] = {}  # ticker -> quote
        self.series: dict[str, Series] = {}  # instrument id -> official values
        self.yield_sources: dict[str, tuple[str, str]] = {}  # id -> (outlet, kind)

    def tickers(self) -> list[str]:
        out = []
        for i in self.instruments:
            out.extend(i.tickers if i.tier == "linked" else i.tickers[:1])
        return list(dict.fromkeys(out))

    async def refresh_quotes(self, client: httpx.AsyncClient, db, now: datetime) -> None:
        try:
            got = await fetch_quotes(client, self.tickers())
        except PriceError as exc:
            log.warning("quotes unavailable: %s", exc)
            db.record_failure(QUOTES_SOURCE.id, now, str(exc))
            return
        self.quotes.update(got)
        db.record_success(QUOTES_SOURCE.id, now, len(got), None, None, None)

    async def refresh_yields(self, client: httpx.AsyncClient, db, now: datetime) -> None:
        for src in SOURCES:
            try:
                got = await fetch_source(client, src, now.date())
            except YieldError as exc:
                log.warning("yields unavailable: %s", exc)
                db.record_failure(src.id, now, str(exc))
                continue
            except Exception as exc:  # noqa: BLE001 - one odd reply must not stop the other sources
                log.warning("yields unavailable: %s: %s", src.outlet, type(exc).__name__)
                db.record_failure(src.id, now, f"{src.outlet}: {type(exc).__name__}")
                continue
            for iid, ser in got.items():
                self.series[iid] = ser
                self.yield_sources[iid] = (src.outlet, src.kind)
            db.record_success(src.id, now, sum(len(s) for s in got.values()), None, None, None)

    # --- view ------------------------------------------------------------------------------

    def _quote_row(self, q: Quote, group: str, now: datetime) -> dict:
        current = now - q.as_of <= DELAYED_FOR
        when = _zurich(q.as_of, "%H:%M" if current else "%a %H:%M")
        return {"value": fmt_value(q.last, group), "change": q.change_label(group), "dir": q.direction,
                "spark": spark_path(q.points), "fresh": "delayed" if current else "closed",
                "fresh_label": f"Yahoo · {'delayed' if current else 'last'} {when}"}

    def _official_row(self, iid: str) -> dict:
        ser = self.series[iid]
        outlet, kind = self.yield_sources.get(iid, ("official", "eod"))
        last_d, last = ser[-1]
        q = Quote(last=last, prev=ser[-2][1] if len(ser) > 1 else None,
                  points=tuple(v for _, v in ser[-OFFICIAL_POINTS:]))
        label = (f"{outlet} · monthly average {last_d:%b %Y}" if kind == "monthly"
                 else f"{outlet} · end of day {last_d:%d %b}")
        return {"value": fmt_value(last, "yields"), "change": q.change_label("yields"), "dir": q.direction,
                "spark": spark_path(q.points), "fresh": kind, "fresh_label": label}

    def _basket_row(self, i, now: datetime) -> dict | None:
        qs = [self.quotes[t] for t in i.tickers if t in self.quotes]
        moves = [m for m in ((q.last - q.prev) / abs(q.prev) * 100 for q in qs if q.prev) if math.isfinite(m)]
        if not moves:
            return None
        avg = sum(moves) / len(moves)
        newest = max(q.as_of for q in qs)
        current = now - newest <= DELAYED_FOR
        return {"value": f"avg of {len(moves)}", "change": f"{avg:+.2f}%",
                "dir": "up" if avg > 0 else "down" if avg < 0 else "", "spark": "",
                "fresh": "delayed" if current else "closed",
                "fresh_label": f"Yahoo · average change of {len(moves)} stocks"}

    @staticmethod
    def _missing(iid: str) -> str:
        """Why an instrument has no value: no free source, or its source not loaded yet."""
        if iid in UNAVAILABLE:
            return UNAVAILABLE[iid]
        outlet = next((s.outlet for s in SOURCES if iid in s.provides), None)
        return f"waiting for {outlet}" if outlet else "no price yet"

    def row(self, i, now: datetime) -> dict:
        r = None
        if i.tier == "linked":
            r = self._basket_row(i, now)
        elif i.tickers and i.tickers[0] in self.quotes:
            r = self._quote_row(self.quotes[i.tickers[0]], i.group, now)
        elif i.id in self.series:
            r = self._official_row(i.id)
        if r is None:
            r = {"value": "–", "change": None, "dir": "", "spark": "", "fresh": "unavailable",
                 "fresh_label": "unavailable: " + self._missing(i.id)}
        return dict(r, id=i.id, name=i.name, group=i.group)

    def spreads(self) -> list[dict]:
        out = []
        for sid, name, a, b in SPREADS:
            s = spread(self.series.get(a, []), self.series.get(b, []))
            if s is None:
                out.append({"id": sid, "name": name, "value": "–", "change": None, "dir": "",
                            "fresh": "unavailable", "fresh_label": "unavailable: no common date"})
                continue
            outlets = list(dict.fromkeys(self.yield_sources.get(x, ("official", "eod"))[0] for x in (a, b)))
            monthly = any(self.yield_sources.get(x, ("", "eod"))[1] == "monthly" for x in (a, b))
            label = (f"{', '.join(outlets)} · monthly average {s.on:%b %Y}" if monthly
                     else f"{', '.join(outlets)} · end of day {s.on:%d %b}")
            change = f"{s.change:+.1f}bp" if s.change is not None else None
            out.append({"id": sid, "name": name, "value": f"{s.value:+.1f}bp", "change": change,
                        "dir": "" if not s.change else "up" if s.change > 0 else "down",
                        "fresh": "monthly" if monthly else "eod", "fresh_label": label})
        return out

    def view(self, now: datetime) -> dict:
        groups = []
        for gid, name in GROUPS:
            rows = [self.row(i, now) for i in self.instruments if i.group == gid]
            if rows:
                groups.append({"id": gid, "name": name, "rows": rows})
        return {"focus": [self.row(i, now) for i in self.instruments if i.tier == "focus"],
                "groups": groups, "spreads": self.spreads()}
