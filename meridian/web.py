"""One-page interface: server-rendered HTML plus live updates over SSE."""

from __future__ import annotations

import asyncio
import json
import logging
from contextlib import asynccontextmanager
from datetime import timedelta
from pathlib import Path

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.middleware.trustedhost import TrustedHostMiddleware

from . import events as ev
from .alerts import TelegramCreds
from .assistant import TELEGRAM_SOURCE, Assistant, ollama_source
from .broadcast import Broadcaster
from .config import CONFIG_DIR, Settings
from .db import Database
from .market import MarketBoard, status_sources
from .poller import Poller, headline_event, status_event, story_event
from .reactions import SOURCE as PRICE_SOURCE
from .reactions import ReactionTracker
from .timeutil import ZURICH, fmt_zurich, to_iso, utcnow
from .why import load_assistant_config

HERE = Path(__file__).resolve().parent

MAX_SUBSCRIBERS = 20  # live connections; more than enough for one person's devices
PAGE_ROWS = 300

CSP = ("default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self'; "
       "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")


EVENTS_REFRESH = 24 * 3600  # seconds between auto-fills
PRICE_EVERY = 60  # seconds between price-reaction checks
QUOTES_EVERY = 120  # seconds between market quote refreshes (top bar, markets panel)
YIELDS_EVERY = 6 * 3600  # seconds between official end-of-day yield fetches
SUMMARY_DAYS = 7
MAX_FEEDBACK_BODY = 256  # bytes
WEEK_DAYS = 7  # "This week" list: today plus the next 7 days

log = logging.getLogger(__name__)


def default_instruments():
    from .tagging import load_instruments
    return load_instruments(CONFIG_DIR / "instruments.yaml")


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
               calendar_loader=default_calendar, pipeline_factory=None,
               assistant_config=None, instruments_loader=default_instruments) -> FastAPI:
    db = Database(settings.db_path)
    board = MarketBoard(instruments_loader())
    bus = Broadcaster()
    poller = Poller(settings, db, bus)
    pipeline = pipeline_factory(db) if pipeline_factory else None
    poller.pipeline = pipeline
    tracker = assistant = None
    extra_sources = []
    if pipeline is not None:
        poller.threshold = pipeline.scoring.threshold
        poller.feed_hours = pipeline.scoring.feed_hours
        tracker = ReactionTracker(db, pipeline.scoring, pipeline.instruments.values(), pipeline.rescore)
        why_cfg, alert_cfg = assistant_config or load_assistant_config(CONFIG_DIR / "assistant.yaml")
        creds = TelegramCreds.from_values(settings.telegram_bot_token, settings.telegram_chat_id)
        if creds is None and (settings.telegram_bot_token or settings.telegram_chat_id):
            log.warning("Telegram alerts off: TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_ID in .env "
                        "is missing or not in the expected format")
        assistant = Assistant(db, pipeline.scoring, why_cfg, alert_cfg, creds,
                              pipeline.instruments.values(), lambda sid: publish_story(sid),
                              lambda: bus.publish(status_event(db)))
        poller.on_story = assistant.enqueue
        extra_sources = [PRICE_SOURCE, ollama_source(why_cfg)]
        if assistant.alerts_on:
            extra_sources.append(TELEGRAM_SOURCE)
    # price check, local model, alerts and market data show in the status footer like news sources
    db.sync_sources(settings.sources + extra_sources + status_sources())

    def publish_story(sid: int) -> None:
        v = db.get_story(sid)
        if v is not None:
            bus.publish(story_event(v, new=False, **signal_args()))
            bus.publish(status_event(db))

    def signal_args() -> dict:
        """threshold and since for story_event (only called with a pipeline)."""
        p = app.state.pipeline
        return {"threshold": p.scoring.threshold,
                "since": utcnow() - timedelta(hours=p.scoring.feed_hours)}

    async def run_assistant():
        """Why-it-matters lines and phone alerts for signal stories."""
        # trust_env off: a proxy setting must never route the prompts off this computer
        async with httpx.AsyncClient(follow_redirects=False, trust_env=False,
                                     headers={"User-Agent": settings.user_agent}) as client:
            await app.state.assistant.run(client)

    async def refresh_markets():
        """Quotes every two minutes, official yields every six hours; the page
        asks for them once a minute. A failure keeps the last values."""
        async with httpx.AsyncClient(timeout=httpx.Timeout(30.0), follow_redirects=True,
                                     headers={"User-Agent": settings.user_agent}) as client:
            last_yields = None
            while True:
                now = utcnow()
                try:
                    await board.refresh_quotes(client, db, now)
                except Exception:  # noqa: BLE001 - keep refreshing
                    log.exception("market refresh failed")
                if last_yields is None or (now - last_yields).total_seconds() >= YIELDS_EVERY:
                    # set first: an unexpected error must not make us ask the
                    # official sources every two minutes
                    last_yields = now
                    try:
                        await board.refresh_yields(client, db, now)
                    except Exception:  # noqa: BLE001 - keep refreshing
                        log.exception("market refresh failed")
                try:
                    bus.publish(status_event(db))
                except Exception:  # noqa: BLE001 - keep refreshing
                    log.exception("market refresh failed")
                await asyncio.sleep(QUOTES_EVERY)

    async def check_prices():
        """Price reactions of recent stories, once a minute; changed rows are
        sent to the page (never as new)."""
        async with httpx.AsyncClient(timeout=httpx.Timeout(15.0), follow_redirects=True,
                                     headers={"User-Agent": settings.user_agent}) as client:
            while True:
                try:
                    changed = await app.state.tracker.run_once(client, utcnow())
                    for sid in sorted(changed):
                        v = db.get_story(sid)
                        if v is not None:
                            bus.publish(story_event(v, new=False, **signal_args()))
                            if app.state.assistant is not None:
                                app.state.assistant.enqueue(sid)
                    if changed:
                        bus.publish(status_event(db))
                except Exception:  # noqa: BLE001 - keep checking
                    log.exception("price-reaction check failed")
                await asyncio.sleep(PRICE_EVERY)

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
        refresher = pricer = helper = marketer = None
        if app.state.pipeline is not None:
            # match against stored stories and file any backlog before polling
            try:
                await asyncio.to_thread(app.state.pipeline.warm)
            except Exception:  # noqa: BLE001 - keep serving raw headlines
                log.exception("story pipeline failed to start; showing raw headlines")
                app.state.pipeline = poller.pipeline = app.state.tracker = None
                app.state.assistant = poller.on_story = None
        if start_polling:
            await poller.start()
            refresher = asyncio.create_task(refresh_events())
            marketer = asyncio.create_task(refresh_markets())
            if app.state.tracker is not None:
                pricer = asyncio.create_task(check_prices())
            if app.state.assistant is not None:
                helper = asyncio.create_task(run_assistant())
        yield
        tasks = [t for t in (refresher, pricer, helper, marketer) if t is not None]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        if start_polling:
            await poller.stop()
        db.close()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.db, app.state.bus, app.state.poller = db, bus, poller
    app.state.pipeline = pipeline
    app.state.tracker = tracker
    app.state.assistant = assistant
    app.state.board = board
    # Reject requests whose Host header isn't ours (DNS rebinding).
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=list(settings.allowed_hosts))
    app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
    templates = Jinja2Templates(directory=HERE / "templates")  # autoescape on
    templates.env.filters["zurich"] = fmt_zurich
    templates.env.filters["iso"] = to_iso
    templates.env.filters["plural"] = lambda n, word: f"{n} {word}{'' if n == 1 else 's'}"

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        resp = await call_next(request)
        resp.headers["Content-Security-Policy"] = CSP
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["Referrer-Policy"] = "no-referrer"
        return resp

    @app.get("/", response_class=HTMLResponse)
    async def index(request: Request):
        signal = rest = None
        feed_hours = threshold = alert_score = 0
        if app.state.pipeline is not None:
            cfg = app.state.pipeline.scoring
            feed_hours, threshold, alert_score = cfg.feed_hours, cfg.threshold, cfg.alert
            since = utcnow() - timedelta(hours=feed_hours)
            signal = db.recent_stories(PAGE_ROWS, min_score=cfg.threshold, since=since)
            rest = db.recent_stories(PAGE_ROWS, not_signal=(cfg.threshold, since))
            headlines = []
            last_id = max((s.max_headline_id for s in signal + rest), default=0)
        else:
            headlines = db.recent_headlines(PAGE_ROWS)
            last_id = max((h.id for h in headlines), default=0)
        return templates.TemplateResponse(request, "index.html", {
            "headlines": headlines,
            "stories": signal,
            "rest": rest,
            "feed_hours": feed_hours,
            "threshold": threshold,
            "alert_score": alert_score,
            "markets": board.view(utcnow()),
            "now_zurich": utcnow().astimezone(ZURICH).strftime("%H:%M:%S"),
            "last_id": last_id,
            "sources": db.source_statuses(),
            "events": events_view(calendar_loader),
        })

    @app.get("/api/events")
    async def events_api():
        view = events_view(calendar_loader)
        view.pop("next_label", None)
        return view

    @app.get("/api/markets")
    async def markets_api():
        return board.view(utcnow())

    @app.get("/api/status")
    async def status():
        return status_event(db)

    def same_origin(request: Request) -> bool:
        """Block cross-site requests: another web page open in the same
        browser must not be able to click the buttons for me."""
        site = request.headers.get("sec-fetch-site")
        if site is not None and site not in ("same-origin", "none"):
            return False
        origin = request.headers.get("origin")
        host = request.headers.get("host", "")
        return origin is None or origin in (f"http://{host}", f"https://{host}")

    @app.post("/api/feedback")
    async def feedback(request: Request):
        # JSON only: a plain cross-site form cannot send it without a CORS
        # preflight, which this app never answers.
        if request.headers.get("content-type", "").split(";")[0].strip() != "application/json":
            return JSONResponse({"error": "JSON only"}, status_code=415)
        if not same_origin(request):
            return JSONResponse({"error": "forbidden"}, status_code=403)
        body = await request.body()
        if len(body) > MAX_FEEDBACK_BODY:
            return JSONResponse({"error": "too large"}, status_code=413)
        try:
            data = json.loads(body)
            story = data["story"]
            verdict = data["verdict"]
        except (ValueError, KeyError, TypeError):
            return JSONResponse({"error": "expected {story, verdict}"}, status_code=400)
        if (isinstance(story, bool) or not isinstance(story, int) or not 0 < story < 2**63
                or verdict not in ("useful", "noise", None)):
            return JSONResponse({"error": "expected {story, verdict}"}, status_code=400)
        if not db.set_feedback(story, verdict, utcnow()):
            return JSONResponse({"error": "no such story"}, status_code=404)
        return {"story": story, "verdict": verdict}

    @app.get("/summary", response_class=HTMLResponse)
    async def summary(request: Request):
        since = utcnow() - timedelta(days=SUMMARY_DAYS)
        data = db.feedback_summary(since)

        def rows(d):
            return sorted(d.items(), key=lambda kv: (-kv[1]["noise"], kv[0]))
        return templates.TemplateResponse(request, "summary.html", {
            "days": SUMMARY_DAYS, "since": since,
            "outlets": rows(data["outlets"]), "topics": rows(data["topics"]),
        })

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
                        yield frame(story_event(v, new=all(h.id > after for h in v.headlines),
                                                **signal_args()))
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
