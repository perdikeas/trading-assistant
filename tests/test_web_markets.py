"""Step 5 page: the top bar's focus strip, the markets panel and spreads,
/api/markets, the background refresh, the new story-row fields, and that
nothing from a quote or headline can inject markup. HTTP is mocked."""

from __future__ import annotations

import asyncio
from datetime import date, timedelta, timezone

from fastapi.testclient import TestClient

from meridian import quotes, web
from meridian.market import MarketBoard
from meridian.poller import story_event
from meridian.tagging import Instrument
from meridian.web import create_app

from .conftest import NOW, make_settings
from .test_assistant import SOURCES, factory, story

UTC = timezone.utc
INS = [
    Instrument(id="us100", name="US100", group="indices", tier="focus", description="", tickers=("NQ=F",)),
    Instrument(id="us2y", name="US 2Y yield", group="yields", tier="context", description=""),
    Instrument(id="us10y", name="US 10Y <b>yield</b>", group="yields", tier="focus", description="",
               tickers=("^TNX",)),
    Instrument(id="ch10y", name="Swiss 10Y", group="yields", tier="context", description=""),
]


def loaded_board(board: MarketBoard) -> None:
    board.quotes = {"NQ=F": quotes.Quote(last=21412.4, prev=21000.0, points=(1.0, 2.0, 3.0),
                                         as_of=NOW - timedelta(minutes=5)),
                    "^TNX": quotes.Quote(last=4.39, prev=4.33, points=(4.3, 4.39), as_of=NOW)}
    d = date(2026, 12, 11)
    board.series = {"us10y": [(d - timedelta(days=1), 4.93), (d, 4.88)],
                    "us2y": [(d - timedelta(days=1), 4.78), (d, 4.74)]}
    board.yield_sources = {"us10y": ("US Treasury", "eod"), "us2y": ("US Treasury", "eod")}


def app_with_board(tmp_path, monkeypatch, pipeline=True):
    monkeypatch.setattr(web, "utcnow", lambda: NOW)
    app = create_app(make_settings(tmp_path, sources=SOURCES), start_polling=False,
                     pipeline_factory=factory if pipeline else None, instruments_loader=lambda: INS)
    loaded_board(app.state.board)
    return app


def test_page_shows_focus_strip_markets_and_spreads(tmp_path, monkeypatch):
    app = app_with_board(tmp_path, monkeypatch)
    with TestClient(app) as c:
        html = c.get("/").text
    strip = html[html.index('id="strip"'):html.index('class="cell live-cell"')]
    assert 'data-q="us100"' in strip and "21,412" in strip and "+1.96%" in strip
    assert 'data-q="us10y"' in strip and "+6.0bp" in strip and 'data-q="us2y"' not in strip
    panel = html[html.index('id="markets"'):html.index('id="tab-signals"')]
    assert "US 2Y yield" in panel and "-4.0bp" in panel and "US Treasury · end of day 11 Dec" in panel
    assert "US 10Y &lt;b&gt;yield&lt;/b&gt;" in panel and "<b>yield</b>" not in html  # names escaped
    assert "unavailable: SNB data portal not updated since 2025" in panel
    assert "US 2s10s" in panel and "+14.0bp" in panel
    assert '<polyline points="0.0,18.0 50.0,10.0 100.0,2.0"/>' in strip
    assert 'data-alert-score="80"' in html and "score ≥ 60" in html


def test_page_without_pipeline_still_has_markets(tmp_path, monkeypatch):
    app = app_with_board(tmp_path, monkeypatch, pipeline=False)
    with TestClient(app) as c:
        html = c.get("/").text
    assert 'data-q="us100"' in html and 'id="feed" class="tape"' in html


def test_api_markets(tmp_path, monkeypatch):
    app = app_with_board(tmp_path, monkeypatch)
    with TestClient(app) as c:
        data = c.get("/api/markets").json()
    assert [r["id"] for r in data["focus"]] == ["us100", "us10y"]
    assert {g["id"] for g in data["groups"]} == {"indices", "yields"}
    assert data["spreads"][0]["id"] == "us2s10s"


def test_story_row_shows_direction_chips_and_alert_mark(tmp_path, monkeypatch):
    app = app_with_board(tmp_path, monkeypatch)
    with TestClient(app) as c:
        d = app.state.db
        sid = story(d, "US CPI hotter than expected")
        v = d.get_story(sid)
        d.set_score(sid, 85, v.topic, v.parts or {})
        d.set_why(sid, "US inflation above expectations", "ok", {"us10y": "up"})
        d.claim_alert(sid, "sent")
        html = c.get("/").text
        ev = story_event(d.get_story(sid))
    row = html[html.index(f'data-story="{sid}"'):]
    row = row[:row.index("</li>\n", row.index('class="side"'))]
    assert "story alerted" in html and "alert sent" in row and "us10y ▲" in row
    assert 'class="meter alert"' in row and row.count('<i class="on">') == 9
    assert ev["alerted"] is True and ev["why_moves"] == [{"id": "us10y", "dir": "up", "gone": False}]


def test_refresh_loop_runs_quotes_then_yields_and_publishes_status(tmp_path, monkeypatch, no_market_network):
    async def no_start(self):
        return None
    monkeypatch.setattr(web.Poller, "start", no_start)
    monkeypatch.setattr(web, "QUOTES_EVERY", 3600)
    app = create_app(make_settings(tmp_path, sources=SOURCES), start_polling=True, instruments_loader=lambda: INS)
    with TestClient(app) as c:
        for _ in range(200):
            if len(no_market_network) >= 2:  # quotes, then yields (first run)
                break
            c.get("/api/status")
            asyncio.run(asyncio.sleep(0.005))
    assert len(no_market_network) == 2


def test_refresh_loop_survives_an_error(tmp_path, monkeypatch, caplog):
    async def no_start(self):
        return None

    async def boom(self, client, db, now):
        raise RuntimeError("unexpected")
    monkeypatch.setattr(web.Poller, "start", no_start)
    monkeypatch.setattr(web, "QUOTES_EVERY", 3600)
    monkeypatch.setattr(MarketBoard, "refresh_quotes", boom)
    app = create_app(make_settings(tmp_path, sources=SOURCES), start_polling=True, instruments_loader=lambda: INS)
    with TestClient(app) as c:
        for _ in range(200):
            if "market refresh failed" in caplog.text:
                break
            c.get("/api/status")
            asyncio.run(asyncio.sleep(0.005))
    assert "market refresh failed" in caplog.text


def test_static_script_sets_only_text_and_validates_sparklines():
    from pathlib import Path
    js = (Path(web.HERE) / "static" / "app.js").read_text(encoding="utf-8")
    assert "innerHTML" not in js and "insertAdjacentHTML" not in js and "outerHTML" not in js
    assert "SPARK_OK.test(r.spark)" in js and "CSS.escape" in js


def test_default_instruments_load_from_config():
    ids = {i.id for i in web.default_instruments()}
    assert {"us100", "us10y", "eurusd"} <= ids


def test_view_time_is_utc_aware():
    b = MarketBoard(INS)
    loaded_board(b)
    v = b.view(NOW + timedelta(hours=2))
    assert v["focus"][0]["fresh"] == "closed"
