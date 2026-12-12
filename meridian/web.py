"""One-page interface: server-rendered HTML plus live updates over SSE."""

from __future__ import annotations

import asyncio
import json
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from .broadcast import Broadcaster
from .config import Settings
from .db import Database
from .poller import Poller, status_event
from .timeutil import fmt_zurich, to_iso

HERE = Path(__file__).resolve().parent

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
        return templates.TemplateResponse(request, "index.html", {
            "headlines": db.recent_headlines(),
            "sources": db.source_statuses(),
        })

    @app.get("/api/status")
    async def status():
        return status_event(db)

    @app.get("/stream")
    async def stream(request: Request):
        q = bus.subscribe()

        async def gen():
            try:
                yield "retry: 5000\n\n"
                while not await request.is_disconnected():
                    try:
                        event = await asyncio.wait_for(q.get(), timeout=15)
                        yield f"data: {json.dumps(event)}\n\n"
                    except asyncio.TimeoutError:
                        yield ": keep-alive\n\n"
            finally:
                bus.unsubscribe(q)

        return StreamingResponse(gen(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache"})

    return app
