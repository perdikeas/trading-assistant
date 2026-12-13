"""Step 5 edge cases and failure paths: quotes, official yields, spreads, the
market board, /api/markets and the page. Values and names are invented; all
HTTP is mocked with httpx.MockTransport."""

from __future__ import annotations

import asyncio
import json
import math
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from meridian import market, quotes, web, yields
from meridian.market import MarketBoard
from meridian.quotes import Quote
from meridian.tagging import Instrument
from meridian.web import create_app

from .conftest import NOW, make_settings
from .test_assistant import SOURCES, factory
from .test_markets_data import BOE, BUNDESBANK, T0, TREASURY, real_refresh, spark_reply  # noqa: F401

UTC = timezone.utc
D = date(2026, 12, 9)


def run(coro):
    return asyncio.run(coro)


async def _with(handler, fn):
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as c:
        return await fn(c)


def ser(*vals, start=D):
    return [(start + timedelta(days=i), v) for i, v in enumerate(vals)]


class FakeDB:
    def __init__(self):
        self.ok, self.fail = {}, {}

    def record_success(self, sid, when, n, *a):
        self.ok[sid] = n

    def record_failure(self, sid, when, err):
        self.fail[sid] = err
        return 1


# --- parse_spark --------------------------------------------------------------------------

def test_parse_spark_unsorted_timestamps_take_the_newest_bar():
    data = {"X": {"timestamp": [T0 + 1800, T0, T0 + 900], "close": [3.0, 1.0, 2.0], "previousClose": 1.0}}
    q = quotes.parse_spark(data)["X"]
    assert q.last == 3.0 and q.points == (1.0, 2.0, 3.0)
    assert q.as_of == datetime.fromtimestamp(T0 + 1800, UTC)


@pytest.mark.parametrize("stamp", [1.5, "1796976000", None, [T0], -(10**20), 10**20])
def test_parse_spark_drops_bars_with_odd_timestamps_and_keeps_good_ones(stamp):
    data = {"X": {"timestamp": [stamp, T0], "close": [9.0, 1.0], "previousClose": 1.0}}
    q = quotes.parse_spark(data)["X"]
    assert q.last == 1.0 and q.points == (1.0,)


@pytest.mark.parametrize("close", ["1.0", True, None, float("inf"), float("-inf"), [1.0], {"v": 1}])
def test_parse_spark_drops_bars_with_odd_closes(close):
    data = {"X": {"timestamp": [T0, T0 + 900], "close": [2.0, close]}}
    q = quotes.parse_spark(data)["X"]
    assert q.last == 2.0 and q.prev is None


def test_parse_spark_mixed_entries_keep_only_the_good_tickers():
    data = {"GOOD": {"timestamp": [T0], "close": [5]},  # int close is a number
            "SHORT": {"timestamp": [T0, T0 + 1], "close": [1.0]},
            "NOCLOSE": {"timestamp": [T0]},
            "LIST": [1, 2, 3], "STR": "error"}
    out = quotes.parse_spark(data)
    assert list(out) == ["GOOD"] and out["GOOD"].last == 5.0 and isinstance(out["GOOD"].last, float)


def test_parse_spark_empty_lists_and_top_level_garbage():
    assert quotes.parse_spark({"X": {"timestamp": [], "close": []}}) == {}
    for bad in ("text", 1, 1.0, True, b"bytes"):
        assert quotes.parse_spark(bad) == {}


def test_parse_spark_negative_prev_close_gives_a_signed_change():
    q = quotes.parse_spark({"X": {"timestamp": [T0], "close": [-1.0], "previousClose": -2.0}})["X"]
    assert q.change_label("commodities") == "+50.00%" and q.direction == "up"


# --- spark_path / fmt_value ------------------------------------------------------------------

def test_spark_path_with_absurd_range_draws_nothing_instead_of_nan():
    assert quotes.spark_path((-1e308, 1e308)) == ""


def test_spark_path_custom_box_and_only_safe_characters():
    p = quotes.spark_path([3.0, 1.0], width=10.0, height=10.0, pad=0.0)
    assert p == "0.0,0.0 10.0,10.0"
    for pts in ([1.0, 2.0, 3.0], [-5.0, 5.0, -5.0], [1e-9, 2e-9], [1e9, 1e9 + 1]):
        path = quotes.spark_path(pts)
        assert path and set(path) <= set("0123456789., "), path


def test_spark_path_accepts_a_generator():
    assert quotes.spark_path(float(i) for i in range(3)) == "0.0,18.0 50.0,10.0 100.0,2.0"


@pytest.mark.parametrize("v,group,text", [
    (10000.0, "indices", "10,000"), (9999.99, "indices", "9,999.99"), (10.0, "fx_crypto", "10.00"),
    (9.99999, "fx_crypto", "10.0000"), (-12345.6, "indices", "-12,346"), (0.0, "yields", "0.000%"),
    (0.0, "indices", "0.0000"),
])
def test_value_format_at_the_thresholds(v, group, text):
    assert quotes.fmt_value(v, group) == text


def test_yield_change_label_ignores_a_zero_prev_since_it_is_basis_points():
    q = Quote(last=0.05, prev=0.0)
    assert q.change_label("yields") == "+5.0bp" and q.change_label("indices") is None


# --- fetch_quotes ------------------------------------------------------------------------------

def test_fetch_quotes_all_batches_failing_raises_the_last_error():
    calls = []

    def handler(req):
        calls.append(1)
        return httpx.Response(502 if len(calls) == 1 else 429)

    with pytest.raises(quotes.PriceError, match="HTTP 429"):
        run(_with(handler, lambda c: quotes.fetch_quotes(c, [f"T{i}" for i in range(30)])))
    assert len(calls) == 2


def test_fetch_quotes_keeps_partial_replies_and_ignores_tickers_not_asked_for():
    def handler(req):
        syms = req.url.params["symbols"].split(",")
        return httpx.Response(200, json=spark_reply(**{syms[0]: ([1.0, 2.0], 1.0), "EVIL": ([9.0], 1.0)}))

    out = run(_with(handler, lambda c: quotes.fetch_quotes(c, ["A", "B", "C"])))
    assert list(out) == ["A"]


def test_fetch_quotes_only_invalid_tickers_makes_no_request():
    def handler(req):  # pragma: no cover - must not be called
        raise AssertionError("no request expected")

    bad = ["", "a b", "x" * 21, "<script>", "A;B", "../etc"]
    assert run(_with(handler, lambda c: quotes.fetch_quotes(c, bad))) == {}


def test_fetch_quotes_exactly_one_batch_and_order_preserved():
    seen = []

    def handler(req):
        syms = req.url.params["symbols"].split(",")
        seen.append(syms)
        return httpx.Response(200, json=spark_reply(**{s: ([1.0], None) for s in syms}))

    tickers = [f"T{i}" for i in range(quotes.BATCH)]
    run(_with(handler, lambda c: quotes.fetch_quotes(c, tickers + tickers)))  # duplicates removed
    assert seen == [tickers]


def test_fetch_quotes_reply_with_only_malformed_entries_is_no_quotes():
    handler = lambda r: httpx.Response(200, json={"A": {"timestamp": "x"}})  # noqa: E731
    with pytest.raises(quotes.PriceError, match="no quotes"):
        run(_with(handler, lambda c: quotes.fetch_quotes(c, ["A"])))


def test_fetch_quotes_deeply_nested_json_is_an_error_not_a_crash():
    handler = lambda r: httpx.Response(200, content=b"[" * 100_000)  # noqa: E731
    with pytest.raises(quotes.PriceError, match="not JSON"):
        run(_with(handler, lambda c: quotes.fetch_quotes(c, ["A"])))


@pytest.mark.parametrize("status", [301, 204, 404, 500])
def test_fetch_quotes_non_200_is_an_error(status):
    with pytest.raises(quotes.PriceError, match=f"HTTP {status}"):
        run(_with(lambda r: httpx.Response(status), lambda c: quotes.fetch_quotes(c, ["A"])))


# --- official yield parsers -------------------------------------------------------------------

PARSERS = [yields.parse_treasury, yields.parse_valet, yields.parse_bundesbank,
           yields.parse_boe, yields.parse_mof, yields.parse_ecb_irs]


@pytest.mark.parametrize("parse", PARSERS)
@pytest.mark.parametrize("text", [
    '"' + "x" * 200_000,  # over-long field: csv.Error
    "Date,10Y\n" + '"' + "x" * 200_000,
    "[" * 100_000,  # absurdly nested JSON: RecursionError
    "﻿", "\x00\x00\x00", "a\x00b,1\n", "\n\n\n", ";;;;\n,,,,\n", "\r\n\r",
    "Date\n", "Date,3 Mo\n12/11/2026\n", "DATE,IUDMNZC\n09 Dec 2026\n",
    '{"observations": [{"d": 20261211, "BD.CDN.10YR.DQ.YLD": {"v": 3.2}}]}',
    '{"observations": [{"d": "2026-12-11", "BD.CDN.10YR.DQ.YLD": "3.2"}]}',
    "REF_AREA,TIME_PERIOD,OBS_VALUE\nFR,2026-11\n", "REF_AREA,TIME_PERIOD,OBS_VALUE\nFR,2026-11,1,extra,more\n",
])
def test_parsers_never_raise_on_broken_replies(parse, text):
    out = parse(text)
    assert isinstance(out, dict)
    for series in out.values():
        assert series
        for d, v in series:
            assert isinstance(d, date) and isinstance(v, float) and math.isfinite(v)


def test_csv_break_keeps_the_rows_read_before_it():
    text = BOE + '12 Dec 2026,"' + "x" * 200_000
    assert yields.parse_boe(text)["uk10y"][-1] == (date(2026, 12, 10), 5.098)


def test_bom_before_treasury_header_still_finds_the_columns():
    s = yields.parse_treasury("﻿" + TREASURY)
    assert s["us10y"][-1] == (date(2026, 12, 11), 4.88)


@pytest.mark.parametrize("parse,text", [
    (yields.parse_treasury, "Date,10 Yr\n2026-12-11,4.1\n11/12/2026x,4.1\n"),
    (yields.parse_bundesbank, "11.12.2026;3,1\n2026/12/11;3,1\n"),
    (yields.parse_boe, "2026-12-11,4.1\n11/Dec/2026,4.1\n11 December 2026,4.1\n"),
    (yields.parse_mof, "Date,10Y\n2026-12-11,1.0\nR8.12.11,1.0\n"),
    (yields.parse_ecb_irs, "REF_AREA,TIME_PERIOD,OBS_VALUE\nFR,2026-11-01,3.1\nFR,11/2026,3.1\nFR,2026-M11,3.1\n"),
    (yields.parse_valet, json.dumps({"observations": [{"d": "12/11/2026", "BD.CDN.10YR.DQ.YLD": {"v": "3.2"}}]})),
])
def test_dates_in_the_wrong_format_are_dropped(parse, text):
    assert parse(text) == {}


def test_duplicate_dates_keep_one_value_and_stay_sorted():
    s = yields.parse_boe("DATE,IUDMNZC\n10 Dec 2026,4.10\n09 Dec 2026,4.00\n10 Dec 2026,4.20\n")
    assert s == {"uk10y": [(date(2026, 12, 9), 4.0), (date(2026, 12, 10), 4.2)]}


@pytest.mark.parametrize("raw,ok", [
    ("-5", False), ("30", False), ("-4.99", True), ("29.99", True), ("nan", False), ("inf", False),
    ("-inf", False), ("1e1", True), ("", False), (" 3,25 ", True), ("1,000.5", False), ("0", True),
])
def test_yield_value_range_limits(raw, ok):
    assert (yields._value(raw) is not None) is ok


def test_treasury_rows_before_the_header_and_short_rows_are_ignored():
    text = "junk,1,2\nDate,10 Yr,30 Yr\n12/11/2026,4.1\n12/10/2026\n"
    assert yields.parse_treasury(text) == {"us10y": [(date(2026, 12, 11), 4.1)]}


def test_mof_header_without_10y_reads_nothing():
    assert yields.parse_mof("Date,1Y,2Y\n2026/12/9,1.0,1.1\n") == {}


def test_ecb_unknown_areas_and_missing_columns_are_ignored():
    text = "REF_AREA,TIME_PERIOD,OBS_VALUE\nES,2026-11,3.9\n,2026-11,3.9\nFR,,3.9\nIT,2026-11,\n"
    assert yields.parse_ecb_irs(text) == {}


def test_valet_non_dict_cell_or_missing_value_is_dropped():
    text = json.dumps({"observations": [{"d": "2026-12-11", "BD.CDN.10YR.DQ.YLD": None},
                                        {"d": "2026-12-12", "BD.CDN.10YR.DQ.YLD": {}},
                                        {"d": "2026-12-13", "OTHER": {"v": "3.0"}}]})
    assert yields.parse_valet(text) == {}


# --- fetch_source / refresh_yields --------------------------------------------------------------

@pytest.mark.parametrize("src", yields.SOURCES, ids=lambda s: s.id)
def test_every_source_turns_garbage_into_a_yield_error(src):
    for body in (b"", b"<html><body>Maintenance</body></html>", b'"' + b"x" * 200_000, b"[" * 100_000):
        handler = lambda r, b=body: httpx.Response(200, content=b)  # noqa: E731
        with pytest.raises(yields.YieldError, match=src.outlet):
            run(_with(handler, lambda c: yields.fetch_source(c, src, date(2026, 12, 13))))


def test_boe_url_window_and_treasury_year_follow_the_date():
    boe = next(s for s in yields.SOURCES if s.id == "boe")
    assert "Datefrom=01/Jan/2027" in boe.url(date(2027, 2, 15))
    assert "/2027/all" in yields.SOURCES[0].url(date(2027, 1, 2))


def test_refresh_yields_one_broken_source_does_not_stop_the_others(real_refresh):  # noqa: F811
    def handler(req):
        if "treasury" in req.url.host:
            return httpx.Response(200, text='"' + "x" * 200_000)  # used to raise csv.Error
        if "bundesbank" in req.url.host:
            return httpx.Response(200, text=BUNDESBANK)
        if "bankofcanada" in req.url.host:
            return httpx.Response(200, content=b"[" * 100_000)  # used to raise RecursionError
        raise httpx.ConnectError("offline")

    b, db = MarketBoard([]), FakeDB()
    run(_with(handler, lambda c: b.refresh_yields(c, db, NOW)))
    assert db.ok == {"bundesbank": 2}
    assert set(db.fail) == {"ust", "boc", "boe", "mof", "ecb", "oecd"}
    assert "no values" in db.fail["ust"] and "ConnectError" in db.fail["boe"]
    assert b.series["de10y"][-1] == (date(2026, 12, 11), 3.18)
    assert b.yield_sources["de10y"] == ("Bundesbank", "eod")


def test_refresh_yields_failure_keeps_old_series(real_refresh):  # noqa: F811
    b = MarketBoard([])
    b.series = {"uk10y": ser(4.0)}
    run(_with(lambda r: httpx.Response(500), lambda c: b.refresh_yields(c, FakeDB(), NOW)))
    assert b.series == {"uk10y": ser(4.0)}


def test_refresh_quotes_merges_with_old_quotes(real_refresh):  # noqa: F811
    ins = [Instrument(id="a", name="A", description="", group="indices", tier="focus", tickers=("A",)),
           Instrument(id="b", name="B", description="", group="indices", tier="focus", tickers=("B",))]
    b, db = MarketBoard(ins), FakeDB()
    old_b = Quote(last=7.0, prev=6.0)
    b.quotes = {"B": old_b}
    handler = lambda r: httpx.Response(200, json=spark_reply(A=([1.0, 2.0], 1.0)))  # noqa: E731
    run(_with(handler, lambda c: b.refresh_quotes(c, db, NOW)))
    assert b.quotes["B"] is old_b and b.quotes["A"].last == 2.0 and db.ok == {"quotes": 1}


# --- spread ---------------------------------------------------------------------------------------

def test_spread_one_common_date_has_no_change():
    s = market.spread(ser(4.0, 4.1), [(D + timedelta(days=1), 3.0)])
    assert s == market.Spread(value=110.0, change=None, on=D + timedelta(days=1))


def test_spread_negative_and_unsorted_input():
    a = [(D + timedelta(days=1), 3.0), (D, 3.5)]
    b = [(D, 4.0), (D + timedelta(days=1), 4.0)]
    assert market.spread(a, b) == market.Spread(value=-100.0, change=-50.0, on=D + timedelta(days=1))


def test_spread_change_uses_previous_common_date_not_previous_day():
    a = ser(1.0, 1.5, 2.0)
    b = [(D, 0.0), (D + timedelta(days=2), 0.0)]
    assert market.spread(a, b).change == 100.0


# --- MarketBoard ----------------------------------------------------------------------------------

def inst(iid, group="indices", tier="context", tickers=(), name=None):
    return Instrument(id=iid, name=name or iid, description="", group=group, tier=tier, tickers=tickers)


def test_tickers_first_only_except_linked_baskets_and_deduplicated():
    b = MarketBoard([inst("a", tickers=("A", "A2")), inst("l", "linked", "linked", ("X", "Y", "A")),
                     inst("none")])
    assert b.tickers() == ["A", "X", "Y"]


def test_stale_quote_shows_closed_with_weekday():
    b = MarketBoard([inst("a", tickers=("A",))])
    b.quotes = {"A": Quote(last=10.0, prev=10.0, as_of=datetime(2026, 12, 11, 21, 0, tzinfo=UTC))}
    r = b.row(b.instruments[0], datetime(2026, 12, 14, 8, 0, tzinfo=UTC))
    assert r["fresh"] == "closed" and r["fresh_label"] == "Yahoo · last Fri 22:00"  # Zurich time
    assert r["dir"] == "" and r["change"] == "+0.00%" and r["spark"] == ""


def test_quote_exactly_at_the_delay_limit_counts_as_current():
    b = MarketBoard([inst("a", tickers=("A",))])
    b.quotes = {"A": Quote(last=1.0, prev=None, as_of=NOW - market.DELAYED_FOR)}
    r = b.row(b.instruments[0], NOW)
    assert r["fresh"] == "delayed" and r["change"] is None and r["fresh_label"] == "Yahoo · delayed 12:30"


def test_linked_basket_with_missing_or_zero_prev_and_missing_tickers():
    i = inst("lk", "linked", "linked", ("A", "B", "C", "D"))
    b = MarketBoard([i])
    b.quotes = {"A": Quote(last=11.0, prev=10.0, as_of=NOW), "B": Quote(last=5.0, prev=None, as_of=NOW),
                "C": Quote(last=5.0, prev=0.0, as_of=NOW)}
    r = b.row(i, NOW)
    assert r["value"] == "avg of 1" and r["change"] == "+10.00%" and r["dir"] == "up"
    assert r["fresh"] == "delayed"
    b.quotes = {"B": Quote(last=5.0, prev=None, as_of=NOW), "C": Quote(last=5.0, prev=0.0, as_of=NOW)}
    r = b.row(i, NOW)
    assert r["value"] == "–" and r["fresh"] == "unavailable" and r["fresh_label"] == "unavailable: no price yet"


def test_linked_basket_flat_and_stale():
    i = inst("lk", "linked", "linked", ("A", "B"))
    b = MarketBoard([i])
    old = NOW - timedelta(days=2)
    b.quotes = {"A": Quote(last=11.0, prev=10.0, as_of=old), "B": Quote(last=9.0, prev=10.0, as_of=old)}
    r = b.row(i, NOW)
    assert r["change"] == "+0.00%" and r["dir"] == "" and r["fresh"] == "closed"
    b.quotes["B"] = Quote(last=8.0, prev=10.0, as_of=NOW)  # newest member decides freshness
    r = b.row(i, NOW)
    assert r["dir"] == "down" and r["fresh"] == "delayed"


def test_official_row_with_a_single_value_has_no_change_and_no_spark():
    i = inst("uk10y", "yields")
    b = MarketBoard([i])
    b.series = {"uk10y": [(D, 4.5)]}
    b.yield_sources = {"uk10y": ("Bank of England", "eod")}
    r = b.row(i, NOW)
    assert r["value"] == "4.500%" and r["change"] is None and r["dir"] == "" and r["spark"] == ""
    assert r["fresh"] == "eod" and r["fresh_label"] == "Bank of England · end of day 09 Dec"


def test_official_row_from_monthly_source_and_unknown_source():
    i = inst("fr10y", "yields")
    b = MarketBoard([i])
    b.series = {"fr10y": [(date(2026, 10, 1), 3.2), (date(2026, 11, 1), 3.1)]}
    b.yield_sources = {"fr10y": ("ECB", "monthly")}
    r = b.row(i, NOW)
    assert r["fresh"] == "monthly" and r["fresh_label"] == "ECB · monthly average Nov 2026"
    assert r["change"] == "-10.0bp" and r["dir"] == "down"
    b.yield_sources = {}
    assert b.row(i, NOW)["fresh_label"] == "official · end of day 01 Nov"


def test_official_spark_uses_only_the_last_points():
    i = inst("us2y", "yields")
    b = MarketBoard([i])
    b.series = {"us2y": ser(*[float(x % 7) for x in range(50)])}
    r = b.row(i, NOW)
    assert len(r["spark"].split()) == market.OFFICIAL_POINTS


def test_quote_beats_official_value_and_ticker_without_quote_falls_back():
    i = inst("us10y", "yields", tickers=("^TNX",))
    b = MarketBoard([i])
    b.series = {"us10y": ser(4.0, 4.1)}
    assert b.row(i, NOW)["fresh"] == "eod"
    b.quotes = {"^TNX": Quote(last=4.2, prev=4.1, as_of=NOW)}
    assert b.row(i, NOW)["fresh"] == "delayed"


@pytest.mark.parametrize("iid,outlet", sorted((i, s.outlet) for s in yields.SOURCES for i in s.provides))
def test_yields_without_data_name_the_source_they_wait_for(iid, outlet):
    b = MarketBoard([inst(iid, "yields")])
    assert b.row(b.instruments[0], NOW)["fresh_label"] == "unavailable: waiting for " + outlet


def test_unavailable_reason_wins(monkeypatch):
    monkeypatch.setitem(yields.UNAVAILABLE, "zz10y", "no free source")
    b = MarketBoard([inst("zz10y", "yields")])
    assert b.row(b.instruments[0], NOW)["fresh_label"] == "unavailable: no free source"


def test_empty_board_view():
    v = MarketBoard([]).view(NOW)
    assert v["focus"] == [] and v["groups"] == []
    assert len(v["spreads"]) == len(market.SPREADS)
    assert all(s["value"] == "–" and s["fresh"] == "unavailable" for s in v["spreads"])


def test_spread_mixing_outlets_lists_both_and_flat_change_has_no_direction():
    b = MarketBoard([])
    b.series = {"us10y": ser(4.0, 4.0), "de10y": ser(3.0, 3.0)}
    b.yield_sources = {"us10y": ("US Treasury", "eod"), "de10y": ("Bundesbank", "eod")}
    sp = {s["id"]: s for s in b.spreads()}["us_de10"]
    assert sp["fresh_label"] == "US Treasury, Bundesbank · end of day 10 Dec"
    assert sp["change"] == "+0.0bp" and sp["dir"] == "" and sp["fresh"] == "eod"


def test_spread_direction_down():
    b = MarketBoard([])
    b.series = {"us10y": ser(4.0, 3.9), "us2y": ser(3.0, 3.0)}
    sp = {s["id"]: s for s in b.spreads()}["us2s10s"]
    assert sp["dir"] == "down" and sp["value"] == "+90.0bp" and sp["fresh_label"].startswith("official")


def test_view_groups_keep_fixed_order_and_skip_unknown_groups():
    b = MarketBoard([inst("z", "gauges"), inst("y", "indices"), inst("odd", "nonsense", tier="focus")])
    v = b.view(NOW)
    assert [g["id"] for g in v["groups"]] == ["indices", "gauges"]
    assert [f["id"] for f in v["focus"]] == ["odd"]


# --- web: page and /api/markets -------------------------------------------------------------------

EVIL = '<img src=x onerror="alert(1)">'
INS = [
    inst("us100", "indices", "focus", ("NQ=F",), name="Zorn " + EVIL),
    inst("uk10y", "yields", "context", name="Zembla 10Y"),
    inst("ch10y", "yields", "context", name="Swiss 10Y"),
    inst("dead", "commodities", "focus", ("ZZZ",), name="Dead feed"),
]


def make_app(tmp_path, monkeypatch, instruments=INS, pipeline=True):
    monkeypatch.setattr(web, "utcnow", lambda: NOW)
    return create_app(make_settings(tmp_path, sources=SOURCES), start_polling=False,
                      pipeline_factory=factory if pipeline else None, instruments_loader=lambda: instruments)


def test_page_escapes_names_labels_and_outlets(tmp_path, monkeypatch):
    app = make_app(tmp_path, monkeypatch)
    board = app.state.board
    board.quotes = {"NQ=F": Quote(last=1.0, prev=1.0, as_of=NOW)}
    board.series = {"uk10y": ser(4.0, 4.1), "us10y": ser(4.0, 4.1), "us2y": ser(3.0, 3.1)}
    board.yield_sources = {"uk10y": (EVIL, "eod"), "us10y": ('"><script>x()</script>', "eod")}
    with TestClient(app) as c:
        html = c.get("/").text
    assert EVIL not in html and "<script>x()" not in html
    assert "Zorn &lt;img src=x onerror=&#34;alert(1)&#34;&gt;" in html
    assert "&lt;img src=x onerror=&#34;alert(1)&#34;&gt; · end of day 10 Dec" in html
    assert "&#34;&gt;&lt;script&gt;x()&lt;/script&gt;" in html


def test_page_with_empty_board_shows_dashes_and_unavailable(tmp_path, monkeypatch):
    app = make_app(tmp_path, monkeypatch, pipeline=False)
    with TestClient(app) as c:
        r = c.get("/")
    assert r.status_code == 200
    html = r.text
    strip = html[html.index('id="strip"'):html.index('class="cell live-cell"')]
    assert 'data-q="us100"' in strip and 'data-q="dead"' in strip
    assert strip.count(">–<") == 2 and strip.count('<span class="f">unavailable</span>') == 2
    assert 'title="unavailable: no price yet"' in strip
    panel = html[html.index('id="markets"'):html.index('id="tab-signals"')]
    assert panel.count(">–<") == len(INS) + len(market.SPREADS)
    assert "unavailable: waiting for OECD" in panel
    assert "unavailable: no common date" in panel
    assert '<polyline points=""/>' in panel  # empty sparkline, nothing invented


def test_page_with_no_instruments_at_all(tmp_path, monkeypatch):
    app = make_app(tmp_path, monkeypatch, instruments=[], pipeline=False)
    with TestClient(app) as c:
        html = c.get("/").text
        data = c.get("/api/markets").json()
    assert 'id="markets"' in html and "US 2s10s" in html
    assert data["focus"] == [] and data["groups"] == []


ROW_KEYS = {"id", "name", "group", "value", "change", "dir", "spark", "fresh", "fresh_label"}
SPREAD_KEYS = {"id", "name", "value", "change", "dir", "fresh", "fresh_label"}


def test_api_markets_json_shape(tmp_path, monkeypatch):
    app = make_app(tmp_path, monkeypatch)
    app.state.board.quotes = {"NQ=F": Quote(last=2.0, prev=1.0, points=(1.0, 2.0), as_of=NOW)}
    with TestClient(app) as c:
        r = c.get("/api/markets")
    assert r.status_code == 200 and r.headers["content-type"].startswith("application/json")
    data = r.json()
    assert set(data) == {"focus", "groups", "spreads"}
    for row in data["focus"] + [x for g in data["groups"] for x in g["rows"]]:
        assert set(row) == ROW_KEYS
        assert row["dir"] in ("", "up", "down")
        assert row["fresh"] in ("delayed", "closed", "eod", "monthly", "unavailable")
        assert set(row["spark"]) <= set("0123456789., ")
    for g in data["groups"]:
        assert set(g) == {"id", "name", "rows"}
    for s in data["spreads"]:
        assert set(s) == SPREAD_KEYS
    us100 = data["focus"][0]
    assert us100["value"] == "2.0000" and us100["change"] == "+100.00%" and us100["dir"] == "up"
    assert data["focus"][1] == dict(data["focus"][1], value="–", change=None, fresh="unavailable")


def test_api_markets_only_answers_get(tmp_path, monkeypatch):
    app = make_app(tmp_path, monkeypatch)
    with TestClient(app) as c:
        assert c.post("/api/markets").status_code == 405


def test_status_footer_lists_market_sources(tmp_path, monkeypatch):
    app = make_app(tmp_path, monkeypatch)
    with TestClient(app) as c:
        ids = {s["id"] for s in c.get("/api/status").json()["sources"]}
    assert {"quotes", "ust", "boc", "bundesbank", "boe", "mof", "ecb", "oecd"} <= ids


# --- static script --------------------------------------------------------------------------------

JS = (Path(web.HERE) / "static" / "app.js").read_text(encoding="utf-8")


def test_app_js_never_writes_html():
    for bad in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval(", "new Function"):
        assert bad not in JS, bad


def test_app_js_spark_guard_rejects_anything_but_numbers():
    import re
    pattern = re.search(r"const SPARK_OK = /(.+?)/;", JS).group(1)
    ok = re.compile(pattern)
    assert ok.fullmatch("0.0,18.0 50.0,2.0")
    for bad in ('0" onload="x', "nan,1", "<", "1;2", "-1,2"):
        assert not ok.fullmatch(bad), bad


def test_refresh_loop_fetches_yields_once_then_only_quotes(tmp_path, monkeypatch):
    calls = []

    async def no_start(self):
        return None

    async def q(self, client, db, now):
        calls.append("quotes")

    async def y(self, client, db, now):
        calls.append("yields")
    monkeypatch.setattr(web.Poller, "start", no_start)
    monkeypatch.setattr(web, "QUOTES_EVERY", 0.001)
    monkeypatch.setattr(MarketBoard, "refresh_quotes", q)
    monkeypatch.setattr(MarketBoard, "refresh_yields", y)
    app = create_app(make_settings(tmp_path, sources=SOURCES), start_polling=True, instruments_loader=lambda: INS)
    with TestClient(app) as c:
        for _ in range(400):
            if calls.count("quotes") >= 3:
                break
            c.get("/api/status")
            asyncio.run(asyncio.sleep(0.005))
    assert calls[:2] == ["quotes", "yields"] and calls.count("yields") == 1 and calls.count("quotes") >= 3


# --- review fixes ---------------------------------------------------------------------------

def test_refresh_yields_unexpected_parser_error_is_recorded_and_others_continue(real_refresh, monkeypatch):  # noqa: F811
    def broken(text):
        raise KeyError("odd reply")
    src = yields.SOURCES[0]
    monkeypatch.setattr(yields, "SOURCES", [yields.YieldSource(
        src.id, src.outlet, src.kind, src.provides, src.url, broken, src.home)] + yields.SOURCES[1:])
    monkeypatch.setattr(market, "SOURCES", yields.SOURCES)

    def handler(req):
        if "bundesbank" in req.url.host:
            return httpx.Response(200, text=BUNDESBANK)
        if "treasury" in req.url.host:
            return httpx.Response(200, text="anything")
        raise httpx.ConnectError("offline")

    b, db = MarketBoard([]), FakeDB()
    run(_with(handler, lambda c: b.refresh_yields(c, db, NOW)))
    assert db.fail["ust"] == "US Treasury: KeyError"  # type only, no reply text
    assert db.ok == {"bundesbank": 2}


def test_refresh_loop_unexpected_yield_error_does_not_refetch_every_cycle(tmp_path, monkeypatch, caplog):
    calls = []

    async def no_start(self):
        return None

    async def q(self, client, db, now):
        calls.append("quotes")

    async def y(self, client, db, now):
        calls.append("yields")
        raise RuntimeError("unexpected")
    monkeypatch.setattr(web.Poller, "start", no_start)
    monkeypatch.setattr(web, "QUOTES_EVERY", 0.001)
    monkeypatch.setattr(MarketBoard, "refresh_quotes", q)
    monkeypatch.setattr(MarketBoard, "refresh_yields", y)
    app = create_app(make_settings(tmp_path, sources=SOURCES), start_polling=True, instruments_loader=lambda: [])
    with TestClient(app) as c:
        for _ in range(400):
            if calls.count("quotes") >= 3:
                break
            c.get("/api/status")
            asyncio.run(asyncio.sleep(0.005))
    assert calls.count("yields") == 1 and calls.count("quotes") >= 3
    assert "market refresh failed" in caplog.text


def test_refresh_loop_quote_error_does_not_skip_the_first_yields(tmp_path, monkeypatch):
    calls = []

    async def no_start(self):
        return None

    async def q(self, client, db, now):
        calls.append("quotes")
        raise RuntimeError("unexpected")

    async def y(self, client, db, now):
        calls.append("yields")
    monkeypatch.setattr(web.Poller, "start", no_start)
    monkeypatch.setattr(web, "QUOTES_EVERY", 3600)
    monkeypatch.setattr(MarketBoard, "refresh_quotes", q)
    monkeypatch.setattr(MarketBoard, "refresh_yields", y)
    app = create_app(make_settings(tmp_path, sources=SOURCES), start_polling=True, instruments_loader=lambda: [])
    with TestClient(app) as c:
        for _ in range(200):
            if "yields" in calls:
                break
            c.get("/api/status")
            asyncio.run(asyncio.sleep(0.005))
    assert calls == ["quotes", "yields"]


@pytest.mark.parametrize("last, prev, group", [(1e308, -1e308, "indices"), (1e308, 1e-300, "indices"),
                                               (1e308, -1e308, "yields")])
def test_change_label_absurd_values_give_no_change_not_inf(last, prev, group):
    assert Quote(last=last, prev=prev).change_label(group) is None


def test_linked_basket_ignores_absurd_moves():
    ins = Instrument(id="grp", name="Group", description="", group="linked", tier="linked", tickers=("A", "B"))
    b = MarketBoard([ins])
    b.quotes = {"A": Quote(last=1e308, prev=1e-300, as_of=NOW), "B": Quote(last=102.0, prev=100.0, as_of=NOW)}
    r = b.row(ins, NOW)
    assert r["change"] == "+2.00%" and r["value"] == "avg of 1"


def test_refresh_loop_survives_a_failing_status_publish(tmp_path, monkeypatch, caplog):
    calls = []

    async def no_start(self):
        return None

    async def q(self, client, db, now):
        calls.append("quotes")

    def bad_publish(self, event):
        raise RuntimeError("bus down")
    monkeypatch.setattr(web.Poller, "start", no_start)
    monkeypatch.setattr(web, "QUOTES_EVERY", 0.001)
    monkeypatch.setattr(MarketBoard, "refresh_quotes", q)
    monkeypatch.setattr(web.Broadcaster, "publish", bad_publish)
    app = create_app(make_settings(tmp_path, sources=SOURCES), start_polling=True, instruments_loader=lambda: [])
    with TestClient(app) as c:
        for _ in range(400):
            if calls.count("quotes") >= 2:
                break
            c.get("/")
            asyncio.run(asyncio.sleep(0.005))
    assert calls.count("quotes") >= 2 and "market refresh failed" in caplog.text
