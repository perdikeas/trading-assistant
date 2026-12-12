"""Events on the page: top-bar countdown and the "This week" list."""

from __future__ import annotations

from datetime import date, datetime, timezone

import pytest
from fastapi.testclient import TestClient

from meridian import events as ev
from meridian import web
from meridian.web import create_app

from .conftest import NOW


def mk(name, when, econ="CA", source="https://www150.statcan.gc.ca/"):
    return ev.Event(name=name, economy=econ, region=econ, type="cpi", when=when,
                    time_known=isinstance(when, datetime), source=source, origin="manual",
                    instruments=("usdcad", "ca10y"))


CAL = ev.Calendar(economies={}, cpi_months={}, events=[
    mk("Canada CPI (Nov)", datetime(2026, 12, 14, 13, 30, tzinfo=timezone.utc)),
    mk("ECB rate decision <b>", date(2026, 12, 17), econ="EZ"),
    mk("Past", datetime(2026, 12, 1, 9, tzinfo=timezone.utc)),
    mk("Far away", datetime(2027, 3, 1, 9, tzinfo=timezone.utc)),
])


@pytest.fixture
def client(settings, monkeypatch):
    monkeypatch.setattr(web, "utcnow", lambda: NOW)
    app = create_app(settings, start_polling=False, calendar_loader=lambda: CAL)
    with TestClient(app) as c:
        yield c


def test_countdown_targets_next_timed_event(client):
    html = client.get("/").text
    assert 'id="countdown"' in html
    assert 'data-when="2026-12-14T13:30:00Z"' in html
    assert "Canada CPI (Nov)" in html and "Mon 14 Dec 14:30" in html


def test_week_list_in_zurich_time_with_sources(client):
    html = client.get("/").text
    week = html[html.index('id="week"'):]
    assert "14:30" in week and "Canada CPI (Nov)" in week
    assert "time not confirmed" in week
    assert "ECB rate decision &lt;b&gt;" in week  # escaped
    assert "Past" not in week and "Far away" not in week
    assert 'href="https://www150.statcan.gc.ca/"' in week
    assert "usdcad" in week


def test_api_events(client):
    data = client.get("/api/events").json()
    assert data["next"]["name"] == "Canada CPI (Nov)"
    assert data["next"]["zurich"] == "14:30"
    assert [e["name"] for e in data["week"]] == ["Canada CPI (Nov)", "ECB rate decision <b>"]
    assert data["error"] is None


def test_calendar_failure_is_shown_not_hidden(settings, monkeypatch, caplog):
    def broken():
        raise ValueError("events.yaml: bad entry")

    monkeypatch.setattr(web, "utcnow", lambda: NOW)
    app = create_app(settings, start_polling=False, calendar_loader=broken)
    with TestClient(app) as c:
        html = c.get("/").text
        assert "Events calendar unavailable" in html
        data = c.get("/api/events").json()
    assert data["next"] is None and data["week"] == []
    assert data["error"] and "bad entry" not in data["error"]  # details only in the log
    assert "bad entry" in caplog.text


def test_no_upcoming_events(settings, monkeypatch):
    monkeypatch.setattr(web, "utcnow", lambda: NOW)
    empty = ev.Calendar(economies={}, cpi_months={}, events=[])
    app = create_app(settings, start_polling=False, calendar_loader=lambda: empty)
    with TestClient(app) as c:
        html = c.get("/").text
    assert "No scheduled high-impact events" in html
    assert 'data-when=""' in html


def test_default_loader_uses_repo_calendar(settings):
    app = create_app(settings, start_polling=False)
    with TestClient(app) as c:
        assert c.get("/api/events").json()["error"] is None


def test_lifespan_refreshes_auto_events(settings, no_events_network):
    app = create_app(settings, calendar_loader=lambda: CAL)

    async def noop():
        pass

    app.state.poller.start = app.state.poller.stop = noop
    with TestClient(app) as c:
        for _ in range(50):
            if no_events_network:
                break
            c.get("/api/status")
    assert no_events_network  # the daily refresh ran once at startup (stubbed)


def test_warm_failure_falls_back_to_headlines(settings, monkeypatch, caplog):
    from meridian.embed import HashingEmbedder
    from meridian.pipeline import Pipeline
    from meridian.stories import MatchConfig

    class Broken(Pipeline):
        def warm(self):
            raise RuntimeError("model file corrupt")

    monkeypatch.setattr(web, "utcnow", lambda: NOW)
    app = create_app(settings, start_polling=False, calendar_loader=lambda: CAL,
                     pipeline_factory=lambda db: Broken(db, HashingEmbedder(), [], MatchConfig()))
    with TestClient(app) as c:
        assert c.get("/").status_code == 200
        assert app.state.pipeline is None and app.state.poller.pipeline is None
    assert "failed to start" in caplog.text
