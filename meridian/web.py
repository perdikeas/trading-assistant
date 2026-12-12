"""One-page interface: server-rendered HTML plus live updates over SSE."""

from __future__ import annotations

import asyncio
import json
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, PlainTextResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .broadcast import Broadcaster
from .config import Settings
from .db import Database
from .poller import Poller, headline_event, status_event
from .timeutil import fmt_zurich, to_iso

HERE = Path(__file__).resolve().parent

MAX_SUBSCRIBERS = 20  # live connections; more than enough for one person's devices
PAGE_ROWS = 300

CSP = ("default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self'; "
       "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")


def create_app(settings: Settings, start_polling: bool = True) -> FastAPI:
    db = Database(settings.db_path)
    db.sync_sources(settings.sources)
    bus = Broadcaster()
    poller = Poller(settings, db, bus)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        if start_polling:
            await poller.start()
        yield
        if start_polling:
            await poller.stop()
        db.close()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.db, app.state.bus, app.state.poller = db, bus, poller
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
        headlines = db.recent_headlines(PAGE_ROWS)
        return templates.TemplateResponse(request, "index.html", {
            "headlines": headlines,
            "last_id": max((h.id for h in headlines), default=0),
            "sources": db.source_statuses(),
        })

    @app.get("/api/status")
    async def status():
        return status_event(db)

    def frame(event: dict) -> str:
        prefix = f"id: {int(event['id'])}\n" if event.get("type") == "headline" else ""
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
                if after is not None:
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
