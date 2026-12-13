"""Step 5 data: delayed quotes from Yahoo's batch endpoint, official end-of-day
yields, derived spreads and the market board. Parsers get replies shaped like
the real ones (values invented); HTTP is mocked."""

from __future__ import annotations

import asyncio
import json
from datetime import date, datetime, timedelta, timezone

import httpx
import pytest

from meridian import market, quotes, yields
from meridian.quotes import Quote
from meridian.tagging import Instrument

UTC = timezone.utc
T0 = 1796976000  # 2026-12-11 08:00 UTC


def spark_reply(**series):
    """{ticker: (closes, previousClose)} -> a spark JSON reply."""
    out = {}
    for t, (closes, prev) in series.items():
        out[t] = {"symbol": t, "timestamp": [T0 + 900 * i for i in range(len(closes))], "close": closes,
                  "previousClose": prev, "chartPreviousClose": 1.0}
    return out


# --- quotes ------------------------------------------------------------------------

def test_parse_spark_takes_last_valid_close_prev_close_and_points():
    data = spark_reply(**{"NQ=F": ([100.0, None, 101.0, 102.5, None], 100.0), "^TNX": ([4.3, 4.35], 4.29)})
    q = quotes.parse_spark(data)
    assert q["NQ=F"].last == 102.5 and q["NQ=F"].prev == 100.0
    assert q["NQ=F"].points == (100.0, 101.0, 102.5)
    assert q["NQ=F"].as_of == datetime.fromtimestamp(T0 + 900 * 3, UTC)
    assert q["NQ=F"].source == "Yahoo" and q["NQ=F"].kind == "delayed"
    assert q["^TNX"].last == 4.35


@pytest.mark.parametrize("bad", [
    None, [], {"X": None}, {"X": {"timestamp": [T0], "close": [None]}},
    {"X": {"timestamp": [T0, T0 + 60], "close": [1.0]}},  # lengths differ
    {"X": {"timestamp": "no", "close": [1.0]}},
    {"X": {"timestamp": [True], "close": [1.0]}},
    {"X": {"timestamp": [T0], "close": [float("nan")]}},
    {"X": {"timestamp": [10**20], "close": [1.0]}},
])
def test_parse_spark_drops_anything_malformed(bad):
    assert quotes.parse_spark(bad) == {}


def test_prev_close_missing_or_odd_gives_no_change():
    for prev in (None, "1.0", float("inf"), True):
        q = quotes.parse_spark(spark_reply(X=([1.0, 2.0], prev)))["X"]
        assert q.prev is None and q.change_label("indices") is None and q.direction == ""


def test_points_keep_only_the_last_window():
    q = quotes.parse_spark(spark_reply(X=([float(i) for i in range(300)], 1.0)))["X"]
    assert len(q.points) == quotes.SPARK_POINTS and q.points[-1] == 299.0


@pytest.mark.parametrize("group,last,prev,label,direction", [
    ("indices", 102.5, 100.0, "+2.50%", "up"),
    ("fx_crypto", 1.0512, 1.0545, "-0.31%", "down"),
    ("yields", 4.392, 4.331, "+6.1bp", "up"),
    ("yields", 4.30, 4.30, "+0.0bp", ""),
    ("indices", 5.0, 0.0, None, "up"),  # no percent change from zero
])
def test_change_labels(group, last, prev, label, direction):
    q = Quote(last=last, prev=prev, points=(), as_of=datetime(2026, 12, 11, tzinfo=UTC))
    assert q.change_label(group) == label and q.direction == direction


@pytest.mark.parametrize("v,group,text", [
    (21412.37, "indices", "21,412"), (6048.25, "indices", "6,048.25"), (153.842, "fx_crypto", "153.84"),
    (1.05123, "fx_crypto", "1.0512"), (4.3921, "yields", "4.392%"), (68.9, "commodities", "68.90"),
    (0.89213, "fx_crypto", "0.8921"), (101240.5, "fx_crypto", "101,240"), (-0.25, "yields", "-0.250%"),
])
def test_value_format(v, group, text):
    assert quotes.fmt_value(v, group) == text


def test_spark_path_scales_into_the_box_and_flat_lines_sit_in_the_middle():
    p = quotes.spark_path((1.0, 3.0, 2.0))
    assert p == "0.0,18.0 50.0,2.0 100.0,10.0"
    assert quotes.spark_path((5.0, 5.0)) == "0.0,10.0 100.0,10.0"
    assert quotes.spark_path((1.0,)) == "" and quotes.spark_path(()) == ""


def run(coro):
    return asyncio.run(coro)


def test_fetch_quotes_batches_and_validates_tickers():
    seen = []

    def handler(req):
        syms = req.url.params["symbols"].split(",")
        seen.append(syms)
        assert req.url.params["range"] == "5d" and req.url.params["interval"] == "15m"
        return httpx.Response(200, json=spark_reply(**{s: ([1.0, 2.0], 1.0) for s in syms}))

    tickers = [f"T{i}" for i in range(45)] + ["bad ticker", "T1"]
    out = run(_with(handler, lambda c: quotes.fetch_quotes(c, tickers)))
    assert [len(b) for b in seen] == [20, 20, 5]
    assert len(out) == 45 and "bad ticker" not in out


async def _with(handler, fn):
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as c:
        return await fn(c)


@pytest.mark.parametrize("handler,msg", [
    (lambda r: httpx.Response(503), "HTTP 503"),
    (lambda r: httpx.Response(200, content=b"not json"), "reply not JSON"),
    (lambda r: httpx.Response(200, json=[]), "no quotes"),
    (lambda r: (_ for _ in ()).throw(httpx.ConnectError("x")), "ConnectError"),
    (lambda r: httpx.Response(200, content=b"x" * (quotes.MAX_BODY + 1)), "reply too large"),
])
def test_fetch_quotes_failures_are_errors_never_guesses(handler, msg):
    with pytest.raises(quotes.PriceError, match=msg):
        run(_with(handler, lambda c: quotes.fetch_quotes(c, ["NQ=F"])))


def test_one_failing_batch_keeps_the_others():
    calls = []

    def handler(req):
        calls.append(1)
        if len(calls) == 1:
            return httpx.Response(500)
        syms = req.url.params["symbols"].split(",")
        return httpx.Response(200, json=spark_reply(**{s: ([1.0, 2.0], 1.0) for s in syms}))

    out = run(_with(handler, lambda c: quotes.fetch_quotes(c, [f"T{i}" for i in range(25)])))
    assert sorted(out) == sorted(f"T{i}" for i in range(20, 25))
    assert run(_with(handler, lambda c: quotes.fetch_quotes(c, []))) == {}


# --- official yields -----------------------------------------------------------------

TREASURY = """Date,"1 Mo","1.5 Month","2 Mo","3 Mo","4 Mo","6 Mo","1 Yr","2 Yr","3 Yr","5 Yr","7 Yr","10 Yr","20 Yr","30 Yr"
12/11/2026,4.29,4.32,4.38,4.37,4.47,4.55,4.69,4.74,4.72,4.73,4.80,4.88,5.30,5.26
12/10/2026,4.29,4.32,4.38,4.36,4.47,4.54,4.70,4.78,4.75,4.78,4.84,4.93,5.35,5.30
12/09/2026,4.30,4.33,4.35,,4.46,4.54,4.71,4.80,4.77,4.80,4.86,4.95,5.36,N/A
"""

VALET = json.dumps({"observations": [
    {"d": "2026-12-10", "BD.CDN.10YR.DQ.YLD": {"v": "3.25"}},
    {"d": "2026-12-11", "BD.CDN.10YR.DQ.YLD": {"v": "3.21"}},
    {"d": "2026-12-12", "BD.CDN.10YR.DQ.YLD": {"v": ""}},
    {"d": "bad", "BD.CDN.10YR.DQ.YLD": {"v": "3.0"}},
]})

BUNDESBANK = """﻿"";BBSIS.D.I.ZAR.ZI.EUR.S1311.B.A604.R10XX.R.A.A._Z._Z.A;BBSIS..._FLAGS
"";Renditen / RLZ 10 Jahre / Tageswerte;
Einheit;PROZENT;
2026-12-09;3,22;
2026-12-10;.;Kein Wert vorhanden
2026-12-11;3,18;
"""

BOE = """DATE,IUDMNZC
09 Dec 2026,5.1156
10 Dec 2026,5.0980
11 Dec 2026,
"""

MOF = """Interest Rate (December 2026),,,,,,,,,,,,,,,(Unit : %)
Date,1Y,2Y,3Y,4Y,5Y,6Y,7Y,8Y,9Y,10Y,15Y,20Y,25Y,30Y,40Y
2026/12/9,1.687,1.822,1.877,1.993,2.088,2.161,2.268,2.41,2.552,2.694,3.277,3.623,3.94,3.951,4.006
2026/12/10,1.697,1.823,1.874,1.993,2.086,2.155,2.259,2.398,2.539,2.681,3.253,3.61,3.935,3.947,4.006
,,,,,,,,,,,,,,,
"  If you cannot download the latest csv data, please clear the browser's cache.",,,,,,,,,,,,,,,
"""

ECB = """KEY,FREQ,REF_AREA,IRS_INDICATOR,IRS_TYPE,IRS_MATURITY,IRS_VALUE_TYPE,CURRENCY,IRS_SUFFIX1,IRS_SUFFIX2,TIME_PERIOD,OBS_VALUE,OBS_STATUS
IRS.M.FR.L.L40.CI.0000.EUR.N.Z,M,FR,L,L40,CI,0000,EUR,N,Z,2026-10,4.89,A
IRS.M.FR.L.L40.CI.0000.EUR.N.Z,M,FR,L,L40,CI,0000,EUR,N,Z,2026-11,4.81,A
IRS.M.IT.L.L40.CI.0000.EUR.N.Z,M,IT,L,L40,CI,0000,EUR,N,Z,2026-11,4.497,A
IRS.M.DE.L.L40.CI.0000.EUR.N.Z,M,DE,L,L40,CI,0000,EUR,N,Z,2026-10,3.40,A
IRS.M.DE.L.L40.CI.0000.EUR.N.Z,M,DE,L,L40,CI,0000,EUR,N,Z,2026-11,3.31,A
IRS.M.ES.L.L40.CI.0000.EUR.N.Z,M,ES,L,L40,CI,0000,EUR,N,Z,2026-11,3.9,A
"""


def test_treasury_curve():
    s = yields.parse_treasury(TREASURY)
    assert s["us10y"] == [(date(2026, 12, 9), 4.95), (date(2026, 12, 10), 4.93), (date(2026, 12, 11), 4.88)]
    assert s["us3m"] == [(date(2026, 12, 10), 4.36), (date(2026, 12, 11), 4.37)]  # blank dropped
    assert s["us30y"][0] == (date(2026, 12, 10), 5.30)  # N/A dropped
    assert set(s) == {"us3m", "us2y", "us5y", "us10y", "us20y", "us30y"}


def test_valet_bundesbank_boe_mof_ecb():
    assert yields.parse_valet(VALET) == {"ca10y": [(date(2026, 12, 10), 3.25), (date(2026, 12, 11), 3.21)]}
    assert yields.parse_bundesbank(BUNDESBANK) == {"de10y": [(date(2026, 12, 9), 3.22), (date(2026, 12, 11), 3.18)]}
    assert yields.parse_boe(BOE) == {"uk10y": [(date(2026, 12, 9), 5.1156), (date(2026, 12, 10), 5.098)]}
    assert yields.parse_mof(MOF) == {"jp10y": [(date(2026, 12, 9), 2.694), (date(2026, 12, 10), 2.681)]}
    assert yields.parse_ecb_irs(ECB) == {
        "fr10y": [(date(2026, 10, 1), 4.89), (date(2026, 11, 1), 4.81)],
        "it10y": [(date(2026, 11, 1), 4.497)],
        "de10y_m": [(date(2026, 10, 1), 3.40), (date(2026, 11, 1), 3.31)],
    }


@pytest.mark.parametrize("parse", [yields.parse_treasury, yields.parse_valet, yields.parse_bundesbank,
                                   yields.parse_boe, yields.parse_mof, yields.parse_ecb_irs])
@pytest.mark.parametrize("text", ["", "garbage", "<html>Access Denied</html>", "{}", "[1, 2]",
                                  '{"observations": "x"}', '{"observations": [1, {"d": "2026-01-01"}]}',
                                  "a,b\n1,2\n", "Date,10Y\n2026/13/45,1\n", "x;9e999;\n"])
def test_parsers_never_raise_and_never_invent(parse, text):
    out = parse(text)
    assert isinstance(out, dict)
    for series in out.values():
        assert series  # no empty series
        for d, v in series:
            assert isinstance(d, date) and isinstance(v, float) and abs(v) < 100


def test_out_of_range_values_are_dropped():
    assert yields.parse_boe("DATE,IUDMNZC\n09 Dec 2026,512\n10 Dec 2026,-40\n") == {}


def test_sources_cover_the_daily_yields_and_name_the_unavailable_ones():
    covered = {iid for src in yields.SOURCES for iid in src.provides}
    assert {"us2y", "us10y", "ca10y", "de10y", "uk10y", "jp10y", "fr10y", "it10y",
            "ch10y", "au10y", "nz10y"} <= covered
    assert not covered & set(yields.UNAVAILABLE)
    for src in yields.SOURCES:
        url = src.url(date(2026, 12, 13))
        assert url.startswith("https://") and src.kind in ("eod", "monthly")
    assert "2026" in yields.SOURCES[0].url(date(2026, 12, 13))


def test_fetch_source_ok_and_failures():
    src = next(s for s in yields.SOURCES if s.id == "boe")
    ok = run(_with(lambda r: httpx.Response(200, text=BOE), lambda c: yields.fetch_source(c, src, date(2026, 12, 13))))
    assert ok["uk10y"][-1] == (date(2026, 12, 10), 5.098)
    for handler, msg in [(lambda r: httpx.Response(403, text="denied"), "HTTP 403"),
                         (lambda r: httpx.Response(200, text="<html>"), "no values"),
                         (lambda r: (_ for _ in ()).throw(httpx.ReadTimeout("x")), "ReadTimeout"),
                         (lambda r: httpx.Response(200, content=b"x" * (yields.MAX_BODY + 1)), "reply too large")]:
        with pytest.raises(yields.YieldError, match=msg):
            run(_with(handler, lambda c: yields.fetch_source(c, src, date(2026, 12, 13))))


# --- spreads and the board -------------------------------------------------------------

D = date(2026, 12, 9)


def ser(*vals, start=D):
    return [(start + timedelta(days=i), v) for i, v in enumerate(vals)]


def test_spread_uses_common_dates_only():
    a = ser(4.95, 4.93, 4.88)
    b = [(D, 3.22), (D + timedelta(days=2), 3.18)]  # no value on the 10th
    s = market.spread(a, b)
    assert s == market.Spread(value=170.0, change=-3.0, on=D + timedelta(days=2))
    assert market.spread(a, [(D, 3.22)]) == market.Spread(value=173.0, change=None, on=D)
    assert market.spread(a, []) is None and market.spread([], b) is None
    assert market.spread(ser(1.0), ser(1.0, start=D + timedelta(days=5))) is None


INS = [
    Instrument(id="us100", name="US100", description="", group="indices", tier="focus", tickers=("NQ=F",)),
    Instrument(id="us10y", name="US 10Y yield", description="", group="yields", tier="focus", tickers=("^TNX",)),
    Instrument(id="us2y", name="US 2Y yield", description="", group="yields", tier="context"),
    Instrument(id="de10y", name="Bund 10Y", description="", group="yields", tier="context"),
    Instrument(id="ch10y", name="Swiss 10Y", description="", group="yields", tier="context"),
    Instrument(id="eurusd", name="EUR/USD", description="", group="fx_crypto", tier="focus", tickers=("EURUSD=X",)),
    Instrument(id="dxy", name="US Dollar Index", description="", group="gauges", tier="context", tickers=("DX-Y.NYB",)),
    Instrument(id="oil_producers", name="Oil producers", description="", group="linked", tier="linked",
               tickers=("XOM", "CVX", "BAD"), parents=("wti",)),
    Instrument(id="nothing", name="No data", description="", group="commodities", tier="context", tickers=("ZZZ",)),
]
NOW = datetime(2026, 12, 11, 16, 0, tzinfo=UTC)


def board_with_data():
    b = market.MarketBoard(INS)
    b.quotes = quotes.parse_spark(spark_reply(**{
        "NQ=F": ([100.0, 101.0, 102.0], 100.0), "^TNX": ([4.30, 4.35], 4.29),
        "EURUSD=X": ([1.06, 1.05], 1.06), "XOM": ([105.0, 110.0], 100.0), "CVX": ([50.0, 49.0], 50.0),
        "DX-Y.NYB": ([105.0, 105.5], 105.0)}))
    b.series = {"us10y": ser(4.95, 4.93, 4.88), "us2y": ser(4.80, 4.78, 4.74), "de10y": ser(3.22, 3.21, 3.18),
                "fr10y": [(date(2026, 11, 1), 4.81)], "de10y_m": [(date(2026, 11, 1), 3.31)],
                "it10y": [(date(2026, 10, 1), 4.6)]}
    b.yield_sources = {"us10y": ("US Treasury", "eod"), "us2y": ("US Treasury", "eod"),
                       "de10y": ("Bundesbank", "eod"), "fr10y": ("ECB", "monthly"),
                       "de10y_m": ("ECB", "monthly"), "it10y": ("ECB", "monthly")}
    return b


def rows(view, group):
    return {r["id"]: r for g in view["groups"] if g["id"] == group for r in g["rows"]}


def test_board_view_rows_values_changes_and_freshness():
    v = board_with_data().view(NOW)
    idx = rows(v, "indices")["us100"]
    assert idx["value"] == "102.00" and idx["change"] == "+2.00%" and idx["dir"] == "up"
    assert idx["fresh"] == "closed" and idx["spark"]  # last bar 08:30, now 16:00
    assert "Yahoo" in idx["fresh_label"]
    y = rows(v, "yields")
    assert y["us10y"]["value"] == "4.350%" and y["us10y"]["change"] == "+6.0bp"  # delayed quote wins
    assert y["us2y"]["value"] == "4.740%" and y["us2y"]["change"] == "-4.0bp" and y["us2y"]["fresh"] == "eod"
    assert y["us2y"]["fresh_label"] == "US Treasury · end of day 11 Dec"
    assert y["ch10y"]["fresh"] == "unavailable" and y["ch10y"]["value"] == "–"
    assert y["ch10y"]["fresh_label"] == "unavailable: waiting for OECD"  # its source not loaded yet
    linked = rows(v, "linked")["oil_producers"]
    assert linked["change"] == "+4.00%" and linked["value"] == "avg of 2"  # (10% + -2%) / 2
    assert rows(v, "commodities")["nothing"]["fresh"] == "unavailable"
    assert [g["id"] for g in v["groups"]] == ["indices", "commodities", "fx_crypto", "yields", "gauges", "linked"]


def test_board_focus_strip_and_spreads():
    v = board_with_data().view(NOW)
    assert [f["id"] for f in v["focus"]] == ["us100", "us10y", "eurusd"]
    sp = {s["id"]: s for s in v["spreads"]}
    assert sp["us2s10s"]["value"] == "+14.0bp" and sp["us2s10s"]["change"] == "-1.0bp"
    assert sp["us_de10"]["value"] == "+170.0bp" and sp["us_de10"]["change"] == "-2.0bp"
    assert sp["oat_bund"]["value"] == "+150.0bp" and sp["oat_bund"]["change"] is None
    assert sp["oat_bund"]["fresh_label"] == "ECB · monthly average Nov 2026"
    assert sp["btp_bund"]["value"] == "–" and sp["btp_bund"]["fresh"] == "unavailable"  # months differ
    assert sp["us_jp10"]["fresh"] == "unavailable"


def test_fresh_quote_is_delayed_and_monthly_label():
    b = board_with_data()
    v = b.view(datetime.fromtimestamp(T0 + 900 * 2 + 600, UTC))
    assert rows(v, "indices")["us100"]["fresh"] == "delayed"
    assert rows(v, "yields")["us10y"]["fresh"] == "delayed"


@pytest.fixture
def real_refresh(monkeypatch):
    monkeypatch.setattr(market.MarketBoard, "refresh_quotes", REAL_REFRESH_QUOTES)
    monkeypatch.setattr(market.MarketBoard, "refresh_yields", REAL_REFRESH_YIELDS)


REAL_REFRESH_QUOTES = market.MarketBoard.refresh_quotes
REAL_REFRESH_YIELDS = market.MarketBoard.refresh_yields


def test_refresh_quotes_and_yields_record_status(real_refresh):
    statuses = []
    b = market.MarketBoard(INS)

    class DB:
        def record_success(self, sid, when, n, *a):
            statuses.append((sid, "ok", n))

        def record_failure(self, sid, when, err):
            statuses.append((sid, "fail", err))
            return 1

    def handler(req):
        if req.url.host == "query1.finance.yahoo.com":
            syms = req.url.params["symbols"].split(",")
            return httpx.Response(200, json=spark_reply(**{s: ([1.0, 2.0], 1.0) for s in syms}))
        if "treasury" in req.url.host:
            return httpx.Response(200, text=TREASURY)
        if "bundesbank" in req.url.host:
            return httpx.Response(200, text=BUNDESBANK)
        return httpx.Response(403, text="denied")

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as c:
            await b.refresh_quotes(c, DB(), NOW)
            await b.refresh_yields(c, DB(), NOW)
    run(go())
    assert ("quotes", "ok", 8) in statuses  # every ticker of every instrument, linked members too
    st = {s[0]: s[1] for s in statuses}
    assert st["ust"] == "ok" and st["bundesbank"] == "ok" and st["boe"] == "fail"
    assert b.series["us2y"][-1] == (date(2026, 12, 11), 4.74)


def test_refresh_quotes_failure_keeps_old_quotes(real_refresh):
    b = board_with_data()
    before = dict(b.quotes)
    recorded = []

    class DB:
        def record_failure(self, sid, when, err):
            recorded.append((sid, err))
            return 1

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(503))) as c:
            await b.refresh_quotes(c, DB(), NOW)
    run(go())
    assert b.quotes == before and recorded == [("quotes", "Yahoo quotes: HTTP 503")]


def test_status_sources_listed_for_the_footer():
    ids = [s.id for s in market.status_sources()]
    assert ids[0] == "quotes" and {"ust", "boc", "bundesbank", "boe", "mof", "ecb"} <= set(ids)


OECD_CSV = """STRUCTURE,STRUCTURE_ID,ACTION,REF_AREA,FREQ,MEASURE,UNIT_MEASURE,ACTIVITY,ADJUSTMENT,TRANSFORMATION,TIME_HORIZ,METHODOLOGY,TIME_PERIOD,OBS_VALUE,OBS_STATUS
DATAFLOW,OECD.SDD.STES:DSD_STES@DF_FINMARK(4.0),I,CHE,M,IRLT,PA,_Z,_Z,_Z,_Z,N,2026-10,0.51,A
DATAFLOW,OECD.SDD.STES:DSD_STES@DF_FINMARK(4.0),I,CHE,M,IRLT,PA,_Z,_Z,_Z,_Z,N,2026-11,0.58,A
DATAFLOW,OECD.SDD.STES:DSD_STES@DF_FINMARK(4.0),I,AUS,M,IRLT,PA,_Z,_Z,_Z,_Z,N,2026-11,4.993,A
DATAFLOW,OECD.SDD.STES:DSD_STES@DF_FINMARK(4.0),I,NZL,M,IRLT,PA,_Z,_Z,_Z,_Z,N,2026-11,4.78,A
DATAFLOW,OECD.SDD.STES:DSD_STES@DF_FINMARK(4.0),I,NZL,M,IRLT,PA,_Z,_Z,_Z,_Z,N,2026-10,,M
DATAFLOW,OECD.SDD.STES:DSD_STES@DF_FINMARK(4.0),I,USA,M,IRLT,PA,_Z,_Z,_Z,_Z,N,2026-11,4.6,A
DATAFLOW,OECD.SDD.STES:DSD_STES@DF_FINMARK(4.0),I,AUS,M,IRLT,PA,_Z,_Z,_Z,_Z,N,2026-13,4.9,A
"""


def test_parse_oecd_monthly_long_term_rates():
    got = yields.parse_oecd(OECD_CSV)
    assert got == {"ch10y": [(date(2026, 10, 1), 0.51), (date(2026, 11, 1), 0.58)],
                   "au10y": [(date(2026, 11, 1), 4.993)],
                   "nz10y": [(date(2026, 11, 1), 4.78)]}  # blank, unknown area and bad month dropped
    assert yields.parse_oecd("") == {} and yields.parse_oecd("<html>blocked</html>") == {}


def test_oecd_source_is_monthly_and_asks_for_recent_months():
    [src] = [s for s in yields.SOURCES if s.id == "oecd"]
    assert src.kind == "monthly" and set(src.provides) == {"ch10y", "au10y", "nz10y"}
    url = src.url(date(2026, 12, 13))
    assert url.startswith("https://sdmx.oecd.org/") and "CHE+AUS+NZL.M.IRLT" in url
    assert "startPeriod=2026-04" in url
    assert "startPeriod=2026-01" in src.url(date(2026, 9, 2)) and "startPeriod=2025-07" in src.url(date(2026, 3, 31))


def test_oecd_row_is_labelled_monthly():
    i = Instrument(id="ch10y", name="Swiss 10Y", description="", group="yields", tier="context")
    b = market.MarketBoard([i])
    b.series = yields.parse_oecd(OECD_CSV)
    b.yield_sources = {"ch10y": ("OECD", "monthly")}
    r = b.row(i, NOW)
    assert r["value"] == "0.580%" and r["change"] == "+7.0bp" and r["fresh"] == "monthly"
    assert r["fresh_label"] == "OECD · monthly average Nov 2026"
