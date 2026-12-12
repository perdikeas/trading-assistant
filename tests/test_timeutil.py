import time
from datetime import datetime, timezone

import pytest

from meridian.timeutil import fmt_zurich, from_iso, from_struct_time, to_iso, to_zurich


def test_winter_is_utc_plus_1():
    dt = datetime(2026, 1, 15, 12, 0, tzinfo=timezone.utc)
    assert to_zurich(dt).hour == 13
    assert fmt_zurich(dt, with_date=False) == "13:00"


def test_summer_is_utc_plus_2():
    dt = datetime(2026, 7, 15, 12, 0, tzinfo=timezone.utc)
    assert to_zurich(dt).hour == 14


def test_dst_change_day():
    # 2026-03-29 01:00 UTC: clocks in Zurich jump from 02:00 to 03:00.
    before = datetime(2026, 3, 29, 0, 59, tzinfo=timezone.utc)
    after = datetime(2026, 3, 29, 1, 0, tzinfo=timezone.utc)
    assert fmt_zurich(before, with_date=False) == "01:59"
    assert fmt_zurich(after, with_date=False) == "03:00"


def test_iso_roundtrip_is_utc():
    dt = datetime(2026, 12, 12, 21, 30, tzinfo=timezone.utc)
    s = to_iso(dt)
    assert s == "2026-12-12T21:30:00+00:00"
    assert from_iso(s) == dt


def test_naive_datetime_rejected():
    with pytest.raises(ValueError):
        to_iso(datetime(2026, 1, 1))


def test_struct_time_is_treated_as_utc():
    st = time.strptime("2026-12-12 10:00:00", "%Y-%m-%d %H:%M:%S")
    assert from_struct_time(st) == datetime(2026, 12, 12, 10, tzinfo=timezone.utc)
    assert from_struct_time(None) is None


def test_none_display():
    assert fmt_zurich(None) == "—"


def test_from_iso_naive_is_utc_and_from_unix_empty():
    from meridian.timeutil import from_unix
    assert from_iso("2026-12-12T12:00:00") == datetime(2026, 12, 12, 12, tzinfo=timezone.utc)
    assert from_iso(None) is None
    assert from_unix(None) is None and from_unix(0) is None
