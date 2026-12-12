"""One-page interface: server-rendered HTML plus live updates over SSE."""

from __future__ import annotations

import asyncio
import json
import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, PlainTextResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.middleware.trustedhost import TrustedHostMiddleware

from . import events as ev
from .broadcast import Broadcaster
from .config import CONFIG_DIR, Settings
from .db import Database
from .poller import Poller, headline_event, status_event, story_event
from .timeutil import ZURICH, fmt_zurich, to_iso, utcnow

HERE = Path(__file__).resolve().parent

MAX_SUBSCRIBERS = 20  # live connections; more than enough for one person's devices
PAGE_ROWS = 300

CSP = ("default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self'; "
       "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")


EVENTS_REFRESH = 24 * 3600  # seconds between auto-fills
WEEK_DAYS = 7  # "This week" list: today plus the next 7 days

log = logging.getLogger(__name__)


def default_calendar() -> ev.Calendar:
    from .tagging import load_instruments
    ids = {i.id for i in load_instruments(CONFIG_DIR / "instruments.yaml")}
    return ev.load_calendar(instrument_ids=ids)


def events_view(loader) -> dict:
    """Next timed event and this week's events. A broken calendar is reported, not hidden."""
    now = utcnow()
    try:
        cal = loader()
    except Exception as exc:
        log.error("events calendar unavailable: %s", exc)
        # details go to the log only (an error text can hold a local path)
        return {"next": None, "week": [], "error": "check config/events.yaml and the log"}
    nxt = ev.next_event(cal.events, now)
    week = ev.upcoming(cal.events, now, days=WEEK_DAYS)
    return {
        "next": ev.to_dict(nxt) if nxt else None,
        "next_label": nxt.when.astimezone(ZURICH).strftime("%a %d %b %H:%M") if nxt else "",
        "week": [dict(ev.to_dict(e), day_label=e.local_day.strftime("%a %d %b")) for e in week],
        "error": None,
    }


def create_app(settings: Settings, start_polling: bool = True,
               calendar_loader=default_calendar, pipeline_factory=None) -> FastAPI:
    db = Database(settings.db_path)
    db.sync_sources(settings.sources)
    bus = Broadcaster()
    poller = Poller(settings, db, bus)
    pipeline = pipeline_factory(db) if pipeline_factory else None
    poller.pipeline = pipeline

    async def refresh_events():
        # Machine-readable official calendars (BEA, Eurostat, TreasuryDirect), daily.
        while True:
            try:
                report = await asyncio.to_thread(ev.update_auto)
                log.info("events auto-fill: %s", report)
            except Exception as exc:  # pragma: no cover - update_auto reports its own errors
                log.error("events auto-fill failed: %s", exc)
            await asyncio.sleep(EVENTS_REFRESH)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        refresher = None
        if app.state.pipeline is not None:
            # match against stored stories and file any backlog before polling
            try:
                await asyncio.to_thread(app.state.pipeline.warm)
            except Exception:  # noqa: BLE001 - keep serving raw headlines
                log.exception("story pipeline failed to start; showing raw headlines")
                app.state.pipeline = poller.pipeline = None
        if start_polling:
            await poller.start()
            refresher = asyncio.create_task(refresh_events())
        yield
        if refresher is not None:
            refresher.cancel()
        if start_polling:
            await poller.stop()
        db.close()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.db, app.state.bus, app.state.poller = db, bus, poller
    app.state.pipeline = pipeline
    # Reject requests whose Host header isn't ours (DNS rebinding).
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=list(settings.allowed_hosts))
    app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
    templates = Jinja2Templates(directory=HERE / "templates")  # autoescape on
    templates.env.filters["zurich"] = fmt_zurich
    templates.env.filters["iso"] = to_iso

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        resp = await call_next(request)
        resp.headers["Content-Security-Policy"] = CSP
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["Referrer-Policy"] = "no-referrer"
        return resp

    @app.get("/", response_class=HTMLResponse)
    async def index(request: Request):
        if app.state.pipeline is not None:
            stories = db.recent_stories(PAGE_ROWS)
            headlines = []
            last_id = max((s.max_headline_id for s in stories), default=0)
        else:
            stories = None
            headlines = db.recent_headlines(PAGE_ROWS)
            last_id = max((h.id for h in headlines), default=0)
        return templates.TemplateResponse(request, "index.html", {
            "headlines": headlines,
            "stories": stories,
            "last_id": last_id,
            "sources": db.source_statuses(),
            "events": events_view(calendar_loader),
        })

    @app.get("/api/events")
    async def events_api():
        view = events_view(calendar_loader)
        view.pop("next_label", None)
        return view

    @app.get("/api/status")
    async def status():
        return status_event(db)

    def frame(event: dict) -> str:
        prefix = f"id: {int(event['id'])}\n" if event.get("type") in ("headline", "story") else ""
        return f"{prefix}data: {json.dumps(event)}\n\n"

    def replay_from(request: Request) -> int | None:
        """Last headline id the browser has: Last-Event-ID on reconnect, or
        ?after= on first connect (the newest id on the rendered page)."""
        raw = request.headers.get("last-event-id") or request.query_params.get("after") or ""
        raw = raw.strip()
        if not (raw.isascii() and raw.isdigit()) or len(raw) > 12:
            return None
        return int(raw)

    @app.get("/stream")
    async def stream(request: Request):
        if bus.count >= MAX_SUBSCRIBERS:
            return PlainTextResponse("too many live connections", status_code=503)
        after = replay_from(request)

        async def gen():
            # Subscribe inside the generator (so a stream cancelled before it
            # starts can't leak a slot) and before the replay (so nothing
            # stored in between is missed; the page drops duplicate ids).
            q = bus.subscribe()
            try:
                yield "retry: 5000\n\n"
                if after is not None and app.state.pipeline is not None:
                    views = [db.get_story(sid) for sid in db.stories_touched_after(after)[-PAGE_ROWS:]]
                    views = sorted((v for v in views if v), key=lambda v: v.max_headline_id)
                    for v in views:
                        # new to this browser only if it saw none of the story's headlines
                        yield frame(story_event(v, new=all(h.id > after for h in v.headlines)))
                elif after is not None:
                    for h in db.headlines_after(after, PAGE_ROWS):
                        yield frame(headline_event(h))
                while not await request.is_disconnected():
                    try:
                        event = await asyncio.wait_for(q.get(), timeout=15)
                        yield frame(event)
                    except asyncio.TimeoutError:
                        yield ": keep-alive\n\n"
            finally:
                bus.unsubscribe(q)

        return StreamingResponse(gen(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache"})

    return app
