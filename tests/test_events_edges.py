"""Edge cases of the events loader and auto-fill. No network: MockTransport only,
and every file goes to tmp_path (never the repo's data/ folder)."""

from __future__ import annotations

from datetime import date, datetime, timezone

import httpx
import pytest
import yaml

from meridian import events as ev
from meridian.events import update_auto as real_update_auto  # conftest stubs ev.update_auto

from .conftest import NOW

BASE = """
economies:
  US: {name: United States, instruments: [us10y]}
  EZ: {name: Eurozone, instruments: [eurusd]}
  DE: {name: Germany, part_of: EZ, instruments: [ger40]}
events:
"""


def write(tmp_path, body, name="e.yaml"):
    p = tmp_path / name
    p.write_text(body, encoding="utf-8")
    return p


def ev_line(**kw):
    base = {"name": "A", "economy": "US", "type": "cpi", "when": "2026-12-14",
            "source": "https://x.example/", "origin": "manual"}
    base.update(kw)
    return "  - " + yaml.safe_dump(base, default_flow_style=True, sort_keys=False).strip() + "\n"


def test_economy_without_details(tmp_path):
    p = write(tmp_path, "economies:\n  CA:\nevents:\n" + ev_line(economy="CA"))
    [e] = ev.load_calendar(p, auto_path=None).events
    assert e.economy == "CA" and e.region == "CA" and e.instruments == ()


@pytest.mark.parametrize("body,err", [
    (BASE + "  - {economy: US, type: cpi, when: '2026-12-14', source: 'https://x/', origin: manual}\n", "name"),
    (BASE + "  - {name: '  ', economy: US, type: cpi, when: '2026-12-14', source: 'https://x/', origin: manual}\n", "name"),
    (BASE + "  - just text\n", "mapping"),
    ("economies:\n  US: {name: U}\nevents: {a: 1}\n", "mapping"),
    (BASE + "  - {name: A, economy: US, type: cpi, source: 'https://x/', origin: manual}\n", "when"),
    (BASE + "  - {name: A, economy: US, type: cpi, when: '2026-02-30', source: 'https://x/', origin: manual}\n", "day is out of range"),
])
def test_malformed_events_raise_value_error(tmp_path, body, err):
    with pytest.raises(ValueError, match=err):
        ev.load_calendar(write(tmp_path, body), auto_path=None)


def test_unquoted_yaml_date_is_accepted(tmp_path):
    body = BASE + "  - {name: A, economy: US, type: cpi, when: 2026-12-14, source: 'https://x/', origin: manual}\n"
    [e] = ev.load_calendar(write(tmp_path, body), auto_path=None).events
    assert e.when == date(2026, 12, 14) and not e.time_known


def test_unquoted_yaml_datetime_is_rejected_loudly(tmp_path):
    """YAML turns an unquoted timestamp into a datetime; it must fail clearly,
    never be stored at a wrong time or dropped silently."""
    body = BASE + "  - {name: A, economy: US, type: cpi, when: 2026-12-14T13:30:00Z, source: 'https://x/', origin: manual}\n"
    with pytest.raises(ValueError, match="when"):
        ev.load_calendar(write(tmp_path, body), auto_path=None)


def test_same_name_on_different_days_is_fine(tmp_path):
    p = write(tmp_path, BASE + ev_line(when="2026-12-14") + ev_line(when="2026-12-15"))
    assert len(ev.load_calendar(p, auto_path=None).events) == 2


def test_two_events_same_day_different_names_kept(tmp_path):
    p = write(tmp_path, BASE + ev_line(name="Core CPI") + ev_line(name="Headline CPI"))
    assert [e.name for e in ev.load_calendar(p, auto_path=None).events] == ["Core CPI", "Headline CPI"]


def test_duplicate_auto_entries_kept_once(tmp_path):
    p = write(tmp_path, BASE)
    auto = write(tmp_path, "events:\n" + ev_line(name="Auto PCE", type="pce", origin="auto")
                 + ev_line(name="Auto PCE again", type="pce", origin="auto"), "auto.yaml")
    assert [e.name for e in ev.load_calendar(p, auto_path=auto).events] == ["Auto PCE"]


def test_manual_wins_across_zurich_midnight(tmp_path):
    """A manual event at 23:30 UTC is the next day in Zurich; an auto entry
    for that Zurich day is the same release and is dropped."""
    p = write(tmp_path, BASE + ev_line(name="Manual", when="2026-12-14T23:30:00Z"))
    auto = write(tmp_path, "events:\n" + ev_line(name="Auto same day", when="2026-12-15", origin="auto")
                 + ev_line(name="Auto day before", when="2026-12-14", origin="auto"), "auto.yaml")
    names = [e.name for e in ev.load_calendar(p, auto_path=auto).events]
    assert names == ["Auto day before", "Manual"]


def test_auto_does_not_replace_other_economy_or_type(tmp_path):
    p = write(tmp_path, BASE + ev_line(name="US CPI"))
    auto = write(tmp_path, "events:\n" + ev_line(name="EZ CPI", economy="EZ", origin="auto")
                 + ev_line(name="US PPI", type="ppi", origin="auto"), "auto.yaml")
    assert len(ev.load_calendar(p, auto_path=auto).events) == 3


def test_empty_auto_file(tmp_path):
    p = write(tmp_path, BASE + ev_line())
    auto = write(tmp_path, "", "auto.yaml")
    assert len(ev.load_calendar(p, auto_path=auto).events) == 1


def test_auto_event_with_unknown_instrument_skipped(tmp_path, caplog):
    p = write(tmp_path, BASE)
    auto = write(tmp_path, "events:\n" + ev_line(origin="auto"), "auto.yaml")
    assert ev.load_calendar(p, auto_path=auto, instrument_ids={"gold"}).events == []
    assert "unknown instrument" in caplog.text


def test_part_of_region_and_sorting_within_day(tmp_path):
    p = write(tmp_path, BASE
              + ev_line(name="Late", economy="DE", when="2026-12-14T15:00:00Z")
              + ev_line(name="Early", economy="DE", when="2026-12-14T07:00:00Z")
              + ev_line(name="Dated", economy="DE", when="2026-12-14"))
    evs = ev.load_calendar(p, auto_path=None).events
    assert [e.name for e in evs] == ["Dated", "Early", "Late"]  # date-only first, then by time
    assert all(e.region == "EZ" for e in evs)


def test_upcoming_excludes_timed_events_already_past_today():
    def mk(name, when):
        return ev.Event(name=name, economy="US", region="US", type="cpi", when=when,
                        time_known=isinstance(when, datetime), source="https://x/",
                        origin="manual", instruments=())
    events = [mk("Past today", datetime(2026, 12, 12, 9, tzinfo=timezone.utc)),
              mk("Later today", datetime(2026, 12, 12, 15, tzinfo=timezone.utc)),
              mk("Dated today", date(2026, 12, 12)),
              mk("Dated yesterday", date(2026, 12, 11)),
              mk("Edge of week", date(2026, 12, 19)),
              mk("Past the week", date(2026, 12, 20))]
    names = [e.name for e in ev.upcoming(events, NOW, days=7)]
    assert names == ["Dated today", "Later today", "Edge of week"]
    assert ev.next_event(events, NOW).name == "Later today"
    assert ev.next_event([e for e in events if not e.time_known], NOW) is None


def test_to_dict_date_only():
    e = ev.Event(name="X", economy="US", region="US", type="cpi", when=date(2026, 12, 14),
                 time_known=False, source="https://x/", origin="manual", instruments=("a",))
    d = ev.to_dict(e)
    assert d["when"] == "2026-12-14" and d["zurich"] == "time not confirmed" and d["instruments"] == ["a"]


# --- ICS / Treasury parsing -----------------------------------------------------

def test_parse_ics_crlf_and_params():
    text = ("BEGIN:VCALENDAR\r\nBEGIN:VEVENT\r\nDTSTART;VALUE=DATE:20261215\r\n"
            "SUMMARY;LANGUAGE=en:Flash estimate inflation\\, November\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n")
    assert ev.parse_ics(text) == [("2026-12-15", "Flash estimate inflation, November")]


def test_parse_ics_local_time_with_tzid_is_not_treated_as_utc():
    """A local time with TZID can't be read as UTC; it is skipped, never shifted."""
    text = ("BEGIN:VEVENT\nDTSTART;TZID=Europe/Brussels:20261215T110000\n"
            "SUMMARY:Flash estimate inflation\nEND:VEVENT\n")
    assert ev.parse_ics(text) == []


def test_parse_ics_garbage():
    assert ev.parse_ics("") == []
    assert ev.parse_ics("not a calendar at all") == []


def test_rules_ignore_unrelated_summaries():
    ics = "BEGIN:VEVENT\nDTSTART:20261215\nSUMMARY:Trade in Goods\nEND:VEVENT\n"
    assert ev.bea_events(ics) == [] and ev.eurostat_events(ics) == []


def test_treasury_skips_items_without_term_or_date():
    got = ev.treasury_events([
        {"competitiveAuctionCloseDate": "2027-01-12T00:00:00"},  # no term
        {"securityTerm": "10-Year", "competitiveAuctionCloseDate": ""},  # no date
        {"securityTerm": "10-Year", "competitiveAuctionCloseDate": "2027-01-12",
         "competitiveAuctionCloseTime": None},  # no time: date only
    ])
    assert got == [{"name": "US 10-year note auction", "economy": "US", "type": "auction",
                    "when": "2027-01-12", "source": "https://www.treasurydirect.gov/auctions/upcoming/",
                    "origin": "auto"}]


def test_treasury_non_dict_item_reported_as_failure(tmp_path):
    def handler(req):
        if "treasurydirect" in req.url.host:
            return httpx.Response(200, json=["oops"])
        return httpx.Response(404)
    report = real_update_auto(tmp_path / "auto.yaml",
                              client=httpx.Client(transport=httpx.MockTransport(handler)))
    assert report["treasury_note"] == "failed: AttributeError"
    assert report["bea"] == "failed: HTTP 404"
    assert not (tmp_path / "auto.yaml").exists()


def test_update_auto_output_round_trips_through_loader(tmp_path):
    ics = "BEGIN:VEVENT\nDTSTART:20261223T133000Z\nSUMMARY:Personal Income and Outlays\\, November\nEND:VEVENT\n"

    def handler(req):
        if "bea.gov" in req.url.host:
            return httpx.Response(200, text=ics)
        if "treasurydirect" in req.url.host:
            return httpx.Response(200, json=[{"securityTerm": "10-Year",
                                              "competitiveAuctionCloseDate": "2027-01-12T00:00:00",
                                              "competitiveAuctionCloseTime": "01:00 PM"}])
        return httpx.Response(500)

    auto = tmp_path / "auto.yaml"
    real_update_auto(auto, client=httpx.Client(transport=httpx.MockTransport(handler)))
    assert auto.read_text(encoding="utf-8").startswith("# Fetched ")
    cal = ev.load_calendar(write(tmp_path, BASE), auto_path=auto)
    assert {(e.type, e.time_known) for e in cal.events} == {("pce", True), ("auction", True)}
    assert all(e.origin == "auto" for e in cal.events)


def test_update_auto_creates_and_closes_its_own_client(tmp_path, monkeypatch):
    made = []
    real_client = httpx.Client

    def fake_client(*args, **kwargs):
        assert kwargs.get("follow_redirects") is False
        assert kwargs["headers"]["User-Agent"] == ev.UA
        c = real_client(transport=httpx.MockTransport(lambda r: httpx.Response(503)))
        made.append(c)
        return c

    monkeypatch.setattr(httpx, "Client", fake_client)
    report = real_update_auto(tmp_path / "sub" / "auto.yaml")
    assert len(made) == 1 and made[0].is_closed
    assert set(report.values()) == {"failed: HTTP 503"}
    assert not (tmp_path / "sub").exists()


def test_update_auto_with_nothing_new_leaves_previous_file(tmp_path):
    auto = tmp_path / "auto.yaml"
    auto.write_text("events:\n  - stale\n", encoding="utf-8")
    client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, json=[])
                                                         if "treasurydirect" in r.url.host
                                                         else httpx.Response(503)))
    report = real_update_auto(auto, client=client)
    assert report["treasury_note"] == 0
    assert auto.read_text(encoding="utf-8") == "events:\n  - stale\n"
