"""Price data (Yahoo chart JSON) and price-reaction maths. Pure logic, no network."""

from datetime import datetime, timedelta, timezone

import pytest

from meridian import prices as pr

T0 = datetime(2026, 12, 11, 14, 0, tzinfo=timezone.utc)


def ts(minutes):
    return T0 + timedelta(minutes=minutes)


def chart(timestamps, closes, symbol="GC=F"):
    return {"chart": {"result": [{
        "meta": {"symbol": symbol, "regularMarketPrice": closes[-1] if closes else None},
        "timestamp": timestamps,
        "indicators": {"quote": [{"close": closes}]},
    }], "error": None}}


# --- parsing ----------------------------------------------------------------------

def test_parse_chart_skips_missing_closes():
    t = int(T0.timestamp())
    bars = pr.parse_chart(chart([t, t + 60, t + 120], [10.0, None, 10.5]))
    assert bars == [(T0, 10.0), (ts(2), 10.5)]


@pytest.mark.parametrize("data", [
    {}, {"chart": None}, {"chart": {"result": None}}, {"chart": {"result": []}},
    {"chart": {"result": [{"timestamp": None, "indicators": {}}]}},
    {"chart": {"result": [{"timestamp": [1, 2], "indicators": {"quote": [{"close": [1.0]}]}}]}},  # length mismatch
    "not a dict",
])
def test_parse_chart_garbage_gives_nothing(data):
    assert pr.parse_chart(data) == []


def test_parse_chart_rejects_non_numbers_and_bad_times():
    data = chart([1765461600, "x", 10**13, 1765461720], [1.0, 2.0, 3.0, "4"])
    assert pr.parse_chart(data) == [(datetime.fromtimestamp(1765461600, timezone.utc), 1.0)]


def test_parse_chart_rejects_nan_and_inf():
    t = int(T0.timestamp())
    assert pr.parse_chart(chart([t, t + 60], [float("nan"), float("inf")])) == []


# --- close at a time ----------------------------------------------------------------

BARS = [(ts(m), 100.0 + m) for m in range(0, 61)]  # one bar a minute, +1 per minute


def test_close_at_uses_last_bar_not_after_time():
    assert pr.close_at(BARS, ts(5)) == 105.0
    assert pr.close_at(BARS, ts(5) + timedelta(seconds=30)) == 105.0


def test_close_at_none_when_stale_or_before_data():
    assert pr.close_at(BARS, ts(-1)) is None
    assert pr.close_at(BARS, ts(60 + 3)) is None  # last bar 3 minutes old: market closed
    assert pr.close_at([], T0) is None


# --- move after a story -----------------------------------------------------------------

def test_move_after():
    assert pr.move_after(BARS, ts(10), 5) == pytest.approx(6.0)  # from the minute before
    assert pr.move_after(BARS, ts(58), 5) is None  # +5 not available yet
    assert pr.move_after(BARS, ts(0), 5) is None  # no price before the start


def test_typical_move_is_median_absolute_change():
    # alternating +1/-1 each minute: any 1-minute change has size 1
    bars = [(ts(m), 100.0 + (m % 2)) for m in range(0, 100)]
    assert pr.typical_move(bars, 1) == pytest.approx(1.0)
    assert pr.typical_move(bars, 2) == pytest.approx(0.0)


def test_typical_move_needs_enough_samples():
    assert pr.typical_move(BARS[:5], 5) is None
    assert pr.typical_move([], 5) is None


def test_typical_move_skips_gaps():
    # a weekend gap must not count as a 5-minute move
    bars = [(ts(m), 100.0) for m in range(0, 40)] + [(ts(m + 3000), 200.0) for m in range(0, 40)]
    assert pr.typical_move(bars, 5) == pytest.approx(0.0)


def test_reaction_ratio_uses_history_before_the_story():
    # typical 5-minute move before the story is 0.5; then it moves 2.0 in 5 minutes
    before = [(ts(m), 100.0 + 0.1 * m) for m in range(-600, 1)]
    after = [(ts(m), 100.0 + 0.4 * m) for m in range(1, 40)]
    r = pr.reaction(before + after, ts(0), (5,))
    assert r[5] == pytest.approx((102.0 - 99.9) / 0.5)


def test_reaction_measures_against_quiet_history():
    quiet = [(ts(m), 100.0 + 0.1 * (m % 2)) for m in range(-600, 0)]  # typical 5-min move small
    jump = [(ts(m), 103.0) for m in range(0, 40)]
    r = pr.reaction(quiet + jump, ts(0), (5, 30))
    assert r[5] > 10 and r[30] > 10


def test_reaction_zero_typical_move_and_missing_data():
    flat = [(ts(m), 100.0) for m in range(-600, 40)]
    assert pr.reaction(flat, ts(0), (5,)) == {5: 0.0}
    assert pr.reaction(flat[:10], ts(0), (5,)) == {}
    jump = [(ts(m), 100.0) for m in range(-600, 0)] + [(ts(m), 101.0) for m in range(0, 40)]
    assert pr.reaction(jump, ts(0), (5,)) == {5: pr.MAX_RATIO}  # moved when it never moves


# --- which tickers ------------------------------------------------------------------------

def test_reaction_ticker_is_first_ticker_of_non_linked():
    from meridian.tagging import Instrument
    gold = Instrument(id="gold", name="Gold", group="commodities", tier="focus",
                      description="g", tickers=("GC=F", "XAUUSD=X"))
    miners = Instrument(id="m", name="M", group="linked", tier="linked", description="m",
                        tickers=("NEM",), parents=("gold",))
    none = Instrument(id="v", name="V", group="gauges", tier="context", description="v")
    assert pr.reaction_ticker(gold) == "GC=F"
    assert pr.reaction_ticker(miners) is None
    assert pr.reaction_ticker(none) is None


def test_typical_move_works_with_two_minute_bars():
    t0 = datetime(2026, 12, 11, 12, 0, tzinfo=timezone.utc)
    bars = [(t0 + timedelta(minutes=2 * i), 1.0 + 0.001 * i) for i in range(60)]  # +0.001 per bar
    assert pr.typical_move(bars, 5) == pytest.approx(0.002)  # t+5 uses the bar at t+4
    # a gap longer than STALE is still skipped
    gap = [(t0 + timedelta(minutes=m), 1.0) for m in (0, 30, 60)]
    assert pr.typical_move(gap, 5) is None
