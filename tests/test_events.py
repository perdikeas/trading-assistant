"""Events calendar (config/events.yaml): loading, validation, display, auto-fill."""

from datetime import date, datetime, timedelta, timezone

import pytest

from meridian import events as ev
from meridian.config import CONFIG_DIR
from meridian.events import update_auto as real_update_auto  # conftest stubs ev.update_auto

from .conftest import NOW

REPO_EVENTS = CONFIG_DIR / "events.yaml"
MAJOR = ("US", "CA", "UK", "EZ", "CH", "JP", "AU", "NZ", "CN")


@pytest.fixture(scope="module")
def cal():
    return ev.load_calendar(REPO_EVENTS, auto_path=None)


# --- the repo calendar ----------------------------------------------------------

def test_repo_calendar_valid(cal):
    from meridian.tagging import load_instruments
    ids = {i.id for i in load_instruments(CONFIG_DIR / "instruments.yaml")}
    assert cal.events
    for e in cal.events:
        assert e.impact == "high"
        assert e.source.startswith("https://")
        assert e.instruments and set(e.instruments) <= ids, e.name
    assert set(MAJOR) <= set(cal.economies)


def test_every_major_economy_covered_when_cpi_due(cal):
    """Core rule: for the next 14 days, every major economy whose CPI is due
    in that month must have at least one HIGH event in that month."""
    today = datetime.now(timezone.utc).astimezone(ev.ZURICH).date()
    months = {(d.year, d.month) for d in (today + timedelta(days=i) for i in range(15))}
    missing = []
    for year, month in sorted(months):
        for econ in MAJOR:
            if month not in cal.cpi_months.get(econ, ()):
                continue
            if not any(e.region == econ and e.local_day.year == year and e.local_day.month == month
                       for e in cal.events):
                missing.append(f"{econ} {year}-{month:02d}")
    assert not missing, ("No HIGH events for economies whose CPI is due: " + ", ".join(missing)
                         + ". Add the official dates to config/events.yaml.")


def test_print_next_week(cal, capsys):
    """Not a check: prints next week's HIGH events by day (run with -s) so they
    can be compared with a public calendar."""
    today = datetime.now(timezone.utc).astimezone(ev.ZURICH).date()
    monday = today + timedelta(days=(7 - today.weekday()) % 7 or 7)
    text = ev.format_by_day(cal.events, monday, monday + timedelta(days=4))
    with capsys.disabled():
        print("\n" + text)
    assert monday.strftime("%d %b") in text


# --- loading and validation --------------------------------------------------------

BASE = """
economies:
  US: {name: United States, instruments: [us10y]}
  DE: {name: Germany, part_of: US, instruments: [ger40]}
cpi_months: {US: [12]}
events:
"""


def write(tmp_path, events_yaml, base=BASE):
    p = tmp_path / "e.yaml"
    p.write_text(base + events_yaml, encoding="utf-8")
    return p


def test_load_timed_and_dated(tmp_path):
    p = write(tmp_path, """
  - {name: A, economy: US, type: cpi, when: "2026-12-14T13:30:00Z", source: "https://x.example/", origin: manual}
  - {name: B, economy: DE, type: cpi, when: "2026-12-17", source: "https://x.example/", origin: manual, instruments: [gold]}
""")
    c = ev.load_calendar(p, auto_path=None)
    a, b = c.events
    assert a.time_known and a.when == datetime(2026, 12, 14, 13, 30, tzinfo=timezone.utc)
    assert not b.time_known and b.local_day == date(2026, 12, 17)
    assert a.instruments == ("us10y",)
    assert b.instruments == ("ger40", "gold")  # economy defaults + extras
    assert b.region == "US"  # part_of


@pytest.mark.parametrize("line,err", [
    ('{name: A, economy: XX, type: cpi, when: "2026-12-14", source: "https://x/", origin: manual}', "economy"),
    ('{name: A, economy: US, type: gossip, when: "2026-12-14", source: "https://x/", origin: manual}', "type"),
    ('{name: A, economy: US, type: cpi, when: "14/12/2026", source: "https://x/", origin: manual}', "when"),
    ('{name: A, economy: US, type: cpi, when: "2026-12-14T13:30:00", source: "https://x/", origin: manual}', "UTC"),
    ('{name: A, economy: US, type: cpi, when: "2026-12-14", source: "ftp://x/", origin: manual}', "source"),
    ('{name: A, economy: US, type: cpi, when: "2026-12-14", origin: manual}', "source"),
    ('{name: A, economy: US, type: cpi, when: "2026-12-14", source: "https://x/", origin: guess}', "origin"),
    ('{name: A, economy: US, type: cpi, when: "2026-12-14", source: "https://x/", origin: manual, colour: red}', "colour"),
])
def test_invalid_events_rejected(tmp_path, line, err):
    with pytest.raises(ValueError, match=err):
        ev.load_calendar(write(tmp_path, "  - " + line + "\n"), auto_path=None)


def test_unknown_instrument_rejected(tmp_path):
    p = write(tmp_path, '  - {name: A, economy: US, type: cpi, when: "2026-12-14", source: "https://x/", origin: manual}\n')
    with pytest.raises(ValueError, match="unknown instrument"):
        ev.load_calendar(p, auto_path=None, instrument_ids={"gold"})


def test_duplicate_rejected(tmp_path):
    line = '  - {name: A, economy: US, type: cpi, when: "2026-12-14", source: "https://x/", origin: manual}\n'
    with pytest.raises(ValueError, match="duplicate"):
        ev.load_calendar(write(tmp_path, line + line), auto_path=None)


def test_bad_part_of_rejected(tmp_path):
    base = "economies:\n  DE: {name: G, part_of: ZZ, instruments: []}\nevents: []\n"
    with pytest.raises(ValueError, match="part_of"):
        ev.load_calendar(write(tmp_path, "", base=base), auto_path=None)


def test_empty_calendar(tmp_path):
    p = tmp_path / "e.yaml"
    p.write_text("", encoding="utf-8")
    c = ev.load_calendar(p, auto_path=None)
    assert c.events == [] and c.economies == {}


# --- auto events merge ------------------------------------------------------------

def test_auto_events_merged_without_duplicates(tmp_path):
    p = write(tmp_path, '  - {name: Manual CPI, economy: US, type: cpi, when: "2026-12-14T13:30:00Z", source: "https://x/", origin: manual}\n')
    auto = tmp_path / "auto.yaml"
    auto.write_text("""events:
  - {name: Auto CPI, economy: US, type: cpi, when: "2026-12-14", source: "https://y/", origin: auto}
  - {name: Auto PCE, economy: US, type: pce, when: "2026-12-23T13:30:00Z", source: "https://y/", origin: auto}
""", encoding="utf-8")
    c = ev.load_calendar(p, auto_path=auto)
    assert [e.name for e in c.events] == ["Manual CPI", "Auto PCE"]  # manual wins on the same day


def test_missing_auto_file_is_fine(tmp_path):
    p = write(tmp_path, "")
    assert ev.load_calendar(p, auto_path=tmp_path / "nope.yaml").events == []


# --- time helpers -------------------------------------------------------------------

def mk(name, when, econ="US"):
    timed = isinstance(when, datetime)
    return ev.Event(name=name, economy=econ, region=econ, type="cpi",
                    when=when, time_known=timed, source="https://x/", origin="manual",
                    instruments=("us10y",))


def test_sort_and_next_event():
    timed = mk("timed", datetime(2026, 12, 14, 13, 30, tzinfo=timezone.utc))
    dated = mk("dated", date(2026, 12, 14))
    later = mk("later", datetime(2026, 12, 15, 7, 0, tzinfo=timezone.utc))
    evs = ev.sort_events([later, timed, dated])
    assert [e.name for e in evs] == ["dated", "timed", "later"]  # date-only first in its day
    now = datetime(2026, 12, 14, 12, 0, tzinfo=timezone.utc)
    assert ev.next_event(evs, now).name == "timed"  # dated has no time: not a countdown target
    assert ev.next_event(evs, datetime(2026, 12, 14, 14, 0, tzinfo=timezone.utc)).name == "later"
    assert ev.next_event(evs, datetime(2027, 1, 1, tzinfo=timezone.utc)) is None


def test_upcoming_window_includes_today_dated_events():
    evs = [mk("today-dated", date(2026, 12, 12)), mk("past", datetime(2026, 12, 11, 9, tzinfo=timezone.utc)),
           mk("in", datetime(2026, 12, 18, 9, tzinfo=timezone.utc)),
           mk("out", datetime(2026, 12, 20, 9, tzinfo=timezone.utc))]
    got = ev.upcoming(evs, NOW, days=7)  # NOW = 12 Dec 2026 12:00 UTC
    assert [e.name for e in got] == ["today-dated", "in"]


def test_display_in_zurich():
    e = mk("x", datetime(2026, 12, 14, 13, 30, tzinfo=timezone.utc))
    assert ev.display_time(e) == "14:30"
    assert ev.display_time(mk("y", date(2026, 12, 17))) == "time not confirmed"
    # a UTC evening event can fall on the next Zurich day
    late = mk("z", datetime(2026, 12, 22, 23, 50, tzinfo=timezone.utc))
    assert late.local_day == date(2026, 12, 23)


def test_format_by_day():
    evs = [mk("A", datetime(2026, 12, 14, 13, 30, tzinfo=timezone.utc)),
           mk("B", date(2026, 12, 15), econ="CA")]
    text = ev.format_by_day(evs, date(2026, 12, 14), date(2026, 12, 16))
    assert "Mon 14 Dec" in text and "14:30  US  A" in text
    assert "Tue 15 Dec" in text and "time not confirmed" in text
    assert "Wed 16 Dec" in text and "(none)" in text
    assert "https://x/" in text


# --- auto-fill parsers --------------------------------------------------------------

BEA_ICS = """BEGIN:VCALENDAR
BEGIN:VEVENT
DTSTART:20261223T133000Z
SUMMARY:Personal Income and Outlays\\, November 2026
END:VEVENT
BEGIN:VEVENT
DTSTART:20270128T133000Z
SUMMARY:GDP (Advance Estimate)\\, 4th Quarter and Year
  2026
END:VEVENT
BEGIN:VEVENT
DTSTART:20261218T150000Z
SUMMARY:Experimental Quarterly Consumer Spending by State
END:VEVENT
END:VCALENDAR
"""

EUROSTAT_ICS = """BEGIN:VCALENDAR
BEGIN:VEVENT
DTSTART;VALUE=DATE:20261217
SUMMARY:Inflation (HICP)
END:VEVENT
BEGIN:VEVENT
DTSTART;VALUE=DATE:20270106
SUMMARY:Flash estimate inflation euro area
END:VEVENT
BEGIN:VEVENT
DTSTART;VALUE=DATE:20270129
SUMMARY:Preliminary flash estimate GDP - EU and euro area
END:VEVENT
BEGIN:VEVENT
DTSTART;VALUE=DATE:20270107
SUMMARY:Industrial producer prices\\, domestic market
END:VEVENT
BEGIN:VEVENT
DTSTART;VALUE=DATE:20261218
SUMMARY:Production in construction
END:VEVENT
END:VCALENDAR
"""


def test_parse_ics_unfolds_and_unescapes():
    items = ev.parse_ics(BEA_ICS)
    assert ("2027-01-28T13:30:00Z", "GDP (Advance Estimate), 4th Quarter and Year 2026") in items
    assert ev.parse_ics("garbage") == []


def test_bea_auto_events():
    got = ev.bea_events(BEA_ICS)
    assert [(e["name"], e["type"], e["when"]) for e in got] == [
        ("US PCE / personal income and outlays (BEA)", "pce", "2026-12-23T13:30:00Z"),
        ("US GDP advance estimate (BEA)", "gdp", "2027-01-28T13:30:00Z"),
    ]
    assert all(e["origin"] == "auto" and e["economy"] == "US" for e in got)


def test_eurostat_auto_events():
    got = {(e["type"], e["when"]) for e in ev.eurostat_events(EUROSTAT_ICS)}
    assert got == {("cpi", "2026-12-17"), ("cpi", "2027-01-06"), ("gdp", "2027-01-29"), ("ppi", "2027-01-07")}


def test_treasury_auto_events():
    data = [
        {"securityTerm": "10-Year", "competitiveAuctionCloseDate": "2027-01-12T00:00:00",
         "competitiveAuctionCloseTime": "01:00 PM"},
        {"securityTerm": "29-Year 11-Month", "competitiveAuctionCloseDate": "2027-01-14T00:00:00",
         "competitiveAuctionCloseTime": "01:00 PM"},
        {"securityTerm": "2-Year", "competitiveAuctionCloseDate": "2027-01-26T00:00:00",
         "competitiveAuctionCloseTime": "01:00 PM"},
        {"securityTerm": "10-Year", "competitiveAuctionCloseDate": None},
        {"securityTerm": "30-Year", "competitiveAuctionCloseDate": "2027-07-14T00:00:00",
         "competitiveAuctionCloseTime": "01:00 PM"},  # summer: EDT
    ]
    got = [(e["name"], e["when"]) for e in ev.treasury_events(data)]
    assert got == [("US 10-year note auction", "2027-01-12T18:00:00Z"),
                   ("US 30-year bond auction", "2027-01-14T18:00:00Z"),
                   ("US 30-year bond auction", "2027-07-14T17:00:00Z")]
    assert ev.treasury_events({"not": "a list"}) == []


def test_update_writes_auto_file(tmp_path, monkeypatch):
    import httpx

    def handler(req):
        if "bea.gov" in req.url.host:
            return httpx.Response(200, text=BEA_ICS)
        if "europa.eu" in req.url.host:
            return httpx.Response(200, text=EUROSTAT_ICS)
        if "treasurydirect" in req.url.host:
            return httpx.Response(200, json=[])
        return httpx.Response(404)

    out = tmp_path / "auto.yaml"
    client = httpx.Client(transport=httpx.MockTransport(handler))
    report = real_update_auto(out, client=client)
    assert report == {"bea": 2, "eurostat": 4, "treasury_note": 0, "treasury_bond": 0}
    import yaml
    data = yaml.safe_load(out.read_text(encoding="utf-8"))
    assert len(data["events"]) == 6


def test_update_keeps_going_when_a_source_fails(tmp_path):
    import httpx
    client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(503)))
    report = real_update_auto(tmp_path / "auto.yaml", client=client)
    assert all(v == "failed: HTTP 503" for v in report.values())
    assert not (tmp_path / "auto.yaml").exists()  # nothing fetched: old file untouched


def test_update_reports_parse_errors_and_partial_success(tmp_path):
    import httpx

    def handler(req):
        if "treasurydirect" in req.url.host:
            return httpx.Response(200, text="not json")
        if "bea.gov" in req.url.host:
            raise httpx.ConnectError("down")
        return httpx.Response(200, text=EUROSTAT_ICS)

    out = tmp_path / "auto.yaml"
    report = real_update_auto(out, client=httpx.Client(transport=httpx.MockTransport(handler)))
    assert report["bea"] == "failed: ConnectError"
    assert report["treasury_note"] == "failed: JSONDecodeError"
    assert report["eurostat"] == 4 and out.exists()


def test_auto_file_entries_validated(tmp_path):
    p = write(tmp_path, "")
    auto = tmp_path / "auto.yaml"
    auto.write_text('events:\n  - {name: X, economy: US, type: cpi, when: "soon", source: "https://y/", origin: auto}\n',
                    encoding="utf-8")
    assert ev.load_calendar(p, auto_path=auto).events == []  # bad fetched row skipped


def test_top_level_must_be_mapping(tmp_path):
    p = tmp_path / "e.yaml"
    p.write_text("- just a list\n", encoding="utf-8")
    with pytest.raises(ValueError, match="mapping"):
        ev.load_calendar(p, auto_path=None)


def test_treasury_time_unparseable_kept_as_date():
    got = ev.treasury_events([{"securityTerm": "30-Year", "competitiveAuctionCloseDate": "2027-02-11T00:00:00",
                               "competitiveAuctionCloseTime": ""}])
    assert got[0]["when"] == "2027-02-11"


def test_parse_ics_skips_events_without_summary():
    assert ev.parse_ics("BEGIN:VEVENT\nDTSTART:20270101T000000Z\nEND:VEVENT\n") == []


def test_extra_instrument_already_in_defaults(tmp_path):
    p = write(tmp_path, '  - {name: A, economy: US, type: cpi, when: "2026-12-14", source: "https://x/", origin: manual, instruments: [us10y]}\n')
    assert ev.load_calendar(p, auto_path=None).events[0].instruments == ("us10y",)


def test_failed_source_keeps_its_previous_events(tmp_path):
    import httpx
    out = tmp_path / "auto.yaml"
    ok = httpx.Client(transport=httpx.MockTransport(
        lambda r: httpx.Response(200, text=BEA_ICS) if "bea.gov" in r.url.host
        else httpx.Response(200, text=EUROSTAT_ICS) if "europa.eu" in r.url.host
        else httpx.Response(200, json=[])))
    real_update_auto(out, client=ok)
    # next day Eurostat is down and BEA answers with an empty calendar
    bad = httpx.Client(transport=httpx.MockTransport(
        lambda r: httpx.Response(503) if "europa.eu" in r.url.host
        else httpx.Response(200, text="BEGIN:VCALENDAR\nEND:VCALENDAR\n") if "bea.gov" in r.url.host
        else httpx.Response(200, json=[{"securityTerm": "9-Year 10-Month",
                                        "competitiveAuctionCloseDate": "2027-01-12T00:00:00",
                                        "competitiveAuctionCloseTime": "01:00 PM"}])))
    report = real_update_auto(out, client=bad)
    assert report["eurostat"] == "failed: HTTP 503 (kept 4 from last fetch)"
    assert report["bea"] == "warning: 0 events (kept 2 from last fetch)"
    import yaml
    feeds = [e["feed"] for e in yaml.safe_load(out.read_text(encoding="utf-8"))["events"]]
    assert feeds.count("eurostat") == 4 and feeds.count("bea") == 2 and feeds.count("treasury_note") == 1


def test_reopenings_count_as_10y_and_30y():
    items = [{"securityTerm": t, "competitiveAuctionCloseDate": "2027-01-12T00:00:00",
              "competitiveAuctionCloseTime": "01:00 PM"}
             for t in ("9-Year 10-Month", "9-Year 11-Month", "29-Year 10-Month", "3-Year", "19-Year 10-Month")]
    assert [e["name"] for e in ev.treasury_events(items)] == [
        "US 10-year note auction", "US 10-year note auction", "US 30-year bond auction"]


def test_auctions_on_one_day_are_not_merged(tmp_path):
    p = write(tmp_path, '  - {name: US 10-year note auction, economy: US, type: auction, when: "2027-01-12T18:00:00Z", source: "https://x/", origin: manual}\n')
    auto = tmp_path / "auto.yaml"
    auto.write_text('events:\n  - {name: US 30-year bond auction, economy: US, type: auction, when: "2027-01-12T18:00:00Z", source: "https://y/", origin: auto, feed: treasury_bond}\n'
                    '  - {name: US 10-year note auction, economy: US, type: auction, when: "2027-01-12T18:00:00Z", source: "https://y/", origin: auto, feed: treasury_note}\n',
                    encoding="utf-8")
    names = [e.name for e in ev.load_calendar(p, auto_path=auto).events]
    assert sorted(names) == ["US 10-year note auction", "US 30-year bond auction"]


def test_oversized_response_rejected(tmp_path):
    import httpx
    big = "x" * (ev.MAX_BODY + 1)
    client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, text=big)))
    report = real_update_auto(tmp_path / "a.yaml", client=client)
    assert set(report.values()) == {"failed: response too large"}


def test_unreadable_previous_auto_file_is_replaced(tmp_path):
    import httpx
    out = tmp_path / "auto.yaml"
    out.write_text("events: [unclosed\n", encoding="utf-8")
    client = httpx.Client(transport=httpx.MockTransport(
        lambda r: httpx.Response(200, text=BEA_ICS) if "bea.gov" in r.url.host else httpx.Response(503)))
    assert real_update_auto(out, client=client)["bea"] == 2
    import yaml
    assert len(yaml.safe_load(out.read_text(encoding="utf-8"))["events"]) == 2
