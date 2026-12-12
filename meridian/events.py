"""Scheduled high-impact events (central banks, CPI, jobs, GDP...).

Two inputs:
- config/events.yaml: dates typed in by hand from official calendars (committed).
- data/events_auto.yaml: dates fetched from machine-readable official calendars
  (BEA ICS, Eurostat ICS, TreasuryDirect JSON) by `python -m meridian.events update`.
  Git-ignored (data/). A manual entry wins over an auto one for the same
  economy, type and day.

Times are stored in UTC. An event whose calendar gives only a date has
time_known=False: it is listed for its day but is never a countdown target.
"""

from __future__ import annotations

import logging
import re
import sys
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import yaml

from .config import CONFIG_DIR, ROOT
from .timeutil import ZURICH

EVENT_TYPES = frozenset({
    "rate_decision", "cb_minutes", "cpi", "ppi", "jobs", "gdp", "retail_sales",
    "pmi", "pce", "ism", "ifo", "zew", "auction",
})
ORIGINS = frozenset({"manual", "auto"})
EVENT_FIELDS = frozenset({"name", "economy", "type", "when", "source", "origin", "instruments", "impact", "feed"})
NEW_YORK = ZoneInfo("America/New_York")
AUTO_PATH = ROOT / "data" / "events_auto.yaml"
UA = "MERIDIAN/0.1 (personal news reader)"
MAX_BODY = 5_000_000  # bytes; official calendars are far smaller
log = logging.getLogger(__name__)

_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_DATETIME = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")


@dataclass(frozen=True)
class Event:
    name: str
    economy: str
    region: str  # economy, or the bloc it belongs to (DE -> EZ)
    type: str
    when: datetime | date
    time_known: bool
    source: str
    origin: str
    instruments: tuple[str, ...]
    impact: str = "high"

    @property
    def local_day(self) -> date:
        if self.time_known:
            return self.when.astimezone(ZURICH).date()
        return self.when

    def sort_key(self) -> tuple:
        # date-only events first within their day, then by time
        if self.time_known:
            return (self.local_day, 1, self.when, self.name)
        return (self.local_day, 0, datetime.min.replace(tzinfo=timezone.utc), self.name)


@dataclass
class Calendar:
    economies: dict[str, dict]
    cpi_months: dict[str, tuple[int, ...]]
    events: list[Event]


# --- loading ---------------------------------------------------------------------

def _read_yaml(path: Path) -> dict:
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if not isinstance(data, dict):
        raise ValueError(f"{path.name}: top level must be a mapping")
    return data


def _parse_when(raw: object, label: str) -> tuple[datetime | date, bool]:
    text = str(raw)
    if _DATETIME.match(text):
        return datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc), True
    if _DATE.match(text):
        return date.fromisoformat(text), False
    if re.match(r"^\d{4}-\d{2}-\d{2}T", text):
        raise ValueError(f"{label}: 'when' must be UTC and end with Z: {text!r}")
    raise ValueError(f"{label}: 'when' must be YYYY-MM-DD or YYYY-MM-DDTHH:MM:SSZ: {text!r}")


def _build_event(raw: dict, economies: dict, instrument_ids: set[str] | None) -> Event:
    if not isinstance(raw, dict):
        raise ValueError(f"each event must be a mapping, got {raw!r}")
    label = f"event {raw.get('name', '?')!r}"
    unknown = set(raw) - EVENT_FIELDS
    if unknown:
        raise ValueError(f"{label}: unknown fields {sorted(unknown)}")
    if not str(raw.get("name") or "").strip():
        raise ValueError(f"{label}: needs a name")
    econ = raw.get("economy")
    if econ not in economies:
        raise ValueError(f"{label}: unknown economy {econ!r}")
    if raw.get("type") not in EVENT_TYPES:
        raise ValueError(f"{label}: unknown type {raw.get('type')!r}")
    source = str(raw.get("source") or "")
    if not source.startswith("https://"):
        raise ValueError(f"{label}: source must be an https:// URL of the official calendar")
    if raw.get("origin") not in ORIGINS:
        raise ValueError(f"{label}: origin must be manual or auto")
    when, timed = _parse_when(raw.get("when"), label)
    info = economies[econ] or {}
    tags = list(info.get("instruments") or [])
    for extra in raw.get("instruments") or []:
        if extra not in tags:
            tags.append(extra)
    if instrument_ids is not None:
        bad = [t for t in tags if t not in instrument_ids]
        if bad:
            raise ValueError(f"{label}: unknown instrument {bad}")
    return Event(
        name=str(raw["name"]), economy=econ, region=info.get("part_of") or econ,
        type=raw["type"], when=when, time_known=timed, source=source,
        origin=raw["origin"], instruments=tuple(tags),
    )


def _merge_key(e: Event) -> tuple:
    """A hand entry and a fetched one are the same event when this matches.
    Auctions are told apart by name (10Y and 30Y can share a day)."""
    return (e.economy, e.type, e.local_day, e.name if e.type == "auction" else "")


def load_calendar(path: Path = CONFIG_DIR / "events.yaml", auto_path: Path | None = AUTO_PATH,
                  instrument_ids: set[str] | None = None) -> Calendar:
    data = _read_yaml(path)
    economies = data.get("economies") or {}
    for code, info in economies.items():
        parent = (info or {}).get("part_of")
        if parent is not None and parent not in economies:
            raise ValueError(f"economy {code}: part_of {parent!r} is not a listed economy")
    cpi = {k: tuple(v or ()) for k, v in (data.get("cpi_months") or {}).items()}

    manual = [_build_event(e, economies, instrument_ids) for e in data.get("events") or []]
    seen: set[tuple] = set()
    for e in manual:
        key = (e.economy, e.type, e.local_day, e.name)
        if key in seen:
            raise ValueError(f"duplicate event {e.name!r} on {e.local_day}")
        seen.add(key)

    events = list(manual)
    if auto_path is not None and auto_path.exists():
        covered = {_merge_key(e) for e in manual}
        for raw in _read_yaml(auto_path).get("events") or []:
            try:
                e = _build_event(raw, economies, instrument_ids)
            except ValueError as exc:  # one bad fetched row must not hide the hand-checked ones
                log.warning("skipping auto event: %s", exc)
                continue
            if _merge_key(e) not in covered:
                covered.add(_merge_key(e))
                events.append(e)
    return Calendar(economies=economies, cpi_months=cpi, events=sort_events(events))


# --- queries ---------------------------------------------------------------------

def sort_events(events: list[Event]) -> list[Event]:
    return sorted(events, key=Event.sort_key)


def next_event(events: list[Event], now: datetime) -> Event | None:
    """The next event with a known time (the countdown target)."""
    future = [e for e in events if e.time_known and e.when > now]
    return min(future, key=lambda e: e.when) if future else None


def upcoming(events: list[Event], now: datetime, days: int = 7) -> list[Event]:
    """Events from now to `days` ahead. Date-only events count for their whole day."""
    today = now.astimezone(ZURICH).date()
    end = today + timedelta(days=days)
    out = []
    for e in events:
        if e.time_known:
            if now <= e.when and e.local_day <= end:
                out.append(e)
        elif today <= e.when <= end:
            out.append(e)
    return sort_events(out)


def display_time(e: Event) -> str:
    return e.when.astimezone(ZURICH).strftime("%H:%M") if e.time_known else "time not confirmed"


def format_by_day(events: list[Event], start: date, end: date) -> str:
    """Plain-text list of events by Zurich day, from start to end inclusive."""
    lines = []
    day = start
    while day <= end:
        lines.append(day.strftime("%a %d %b"))
        todays = [e for e in sort_events(events) if e.local_day == day]
        if not todays:
            lines.append("  (none)")
        for e in todays:
            lines.append(f"  {display_time(e):>18}  {e.economy:<2}  {e.name}")
            lines.append(f"  {'':>18}      source: {e.source}")
        day += timedelta(days=1)
    return "\n".join(lines)


def to_dict(e: Event) -> dict:
    return {
        "name": e.name, "economy": e.economy, "type": e.type,
        "when": e.when.strftime("%Y-%m-%dT%H:%M:%SZ") if e.time_known else e.when.isoformat(),
        "time_known": e.time_known, "day": e.local_day.isoformat(),
        "zurich": display_time(e), "source": e.source, "instruments": list(e.instruments),
    }


# --- auto-fill from machine-readable official calendars ------------------------------

BEA_ICS_URL = "https://www.bea.gov/news/schedule/ics/online-calendar-subscription.ics"
EUROSTAT_ICS_URL = "https://ec.europa.eu/eurostat/o/calendars/eventsIcal?theme=0&category=2"
TREASURY_URL = "https://www.treasurydirect.gov/TA_WS/securities/upcoming?format=json&type={kind}"


def parse_ics(text: str) -> list[tuple[str, str]]:
    """(start, summary) per VEVENT. start is YYYY-MM-DDTHH:MM:SSZ or YYYY-MM-DD."""
    text = re.sub(r"\r?\n[ \t]", "", text.replace("\r\n", "\n"))  # unfold
    out = []
    for block in re.findall(r"BEGIN:VEVENT\n(.*?)END:VEVENT", text, re.S):
        start = re.search(r"^DTSTART[^:\n]*:(\d{8})(?:T(\d{6})Z)?$", block, re.M)
        summ = re.search(r"^SUMMARY[^:\n]*:(.*)$", block, re.M)
        if not (start and summ):
            continue
        d = start.group(1)
        iso = f"{d[:4]}-{d[4:6]}-{d[6:]}"
        if start.group(2):
            t = start.group(2)
            iso += f"T{t[:2]}:{t[2:4]}:{t[4:]}Z"
        summary = re.sub(r"\\([,;\\])", r"\1", summ.group(1)).replace("\\n", " ")
        out.append((iso, re.sub(r"\s+", " ", summary).strip()))
    return out


def _auto(name, economy, type_, when, source):
    return {"name": name, "economy": economy, "type": type_, "when": when,
            "source": source, "origin": "auto"}


BEA_RULES = [
    (re.compile(r"^Personal Income and Outlays", re.I), "US PCE / personal income and outlays (BEA)", "pce"),
    (re.compile(r"^GDP \(Advance Estimate\)", re.I), "US GDP advance estimate (BEA)", "gdp"),
]
EUROSTAT_RULES = [
    (re.compile(r"^Flash estimate inflation", re.I), "Eurozone flash inflation (Eurostat)", "cpi"),
    (re.compile(r"^Inflation \(HICP\)", re.I), "Eurozone HICP inflation, final (Eurostat)", "cpi"),
    (re.compile(r"flash estimate GDP", re.I), "Eurozone flash GDP (Eurostat)", "gdp"),
    (re.compile(r"^Industrial producer prices", re.I), "Eurozone industrial producer prices (Eurostat)", "ppi"),
]


def _match_rules(items, rules, economy, source):
    out = []
    for when, summary in items:
        for rx, name, type_ in rules:
            if rx.search(summary):
                out.append(_auto(name, economy, type_, when, source))
                break
    return out


def bea_events(ics: str) -> list[dict]:
    return _match_rules(parse_ics(ics), BEA_RULES, "US", "https://www.bea.gov/news/schedule")


def eurostat_events(ics: str) -> list[dict]:
    return _match_rules(parse_ics(ics), EUROSTAT_RULES, "EZ",
                        "https://ec.europa.eu/eurostat/web/main/news/release-calendar")


TEN_YEAR = re.compile(r"^(10-Year|9-Year (10|11)-Month)$")
THIRTY_YEAR = re.compile(r"^(30-Year|29-Year (10|11)-Month)$")


def treasury_events(data: object) -> list[dict]:
    """10Y and 30Y auctions from TreasuryDirect JSON (times are New York time)."""
    if not isinstance(data, list):
        return []
    out = []
    for item in data:
        term = str(item.get("securityTerm") or "")
        day = item.get("competitiveAuctionCloseDate")
        clock = item.get("competitiveAuctionCloseTime") or ""
        # reopenings carry the remaining term, e.g. "9-Year 10-Month", "29-Year 11-Month"
        if TEN_YEAR.match(term):
            name = "US 10-year note auction"
        elif THIRTY_YEAR.match(term):
            name = "US 30-year bond auction"
        else:
            continue
        if not day:
            continue
        d = datetime.strptime(str(day)[:10], "%Y-%m-%d").date()
        try:
            t = datetime.strptime(clock.strip(), "%I:%M %p").time()
        except ValueError:
            out.append(_auto(name, "US", "auction", d.isoformat(), "https://www.treasurydirect.gov/auctions/upcoming/"))
            continue
        utc = datetime.combine(d, t, NEW_YORK).astimezone(timezone.utc)
        out.append(_auto(name, "US", "auction", utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
                         "https://www.treasurydirect.gov/auctions/upcoming/"))
    return out


def update_auto(path: Path = AUTO_PATH, client=None) -> dict[str, int | str]:
    """Fetch the machine-readable official calendars and write `path`.

    A failing source is reported, never invented. If every source fails the
    previous file is left as it is."""
    import httpx

    own = client is None
    client = client or httpx.Client(timeout=20, headers={"User-Agent": UA}, follow_redirects=False)
    report: dict[str, int | str] = {}
    fresh: dict[str, list[dict]] = {}
    jobs = [
        ("bea", BEA_ICS_URL, lambda r: bea_events(r.text)),
        ("eurostat", EUROSTAT_ICS_URL, lambda r: eurostat_events(r.text)),
        ("treasury_note", TREASURY_URL.format(kind="Note"), lambda r: treasury_events(r.json())),
        ("treasury_bond", TREASURY_URL.format(kind="Bond"), lambda r: treasury_events(r.json())),
    ]
    try:
        for key, url, parse in jobs:
            try:
                resp = client.get(url)
                if resp.status_code != 200:
                    report[key] = f"failed: HTTP {resp.status_code}"
                    continue
                if len(resp.content) > MAX_BODY:
                    report[key] = "failed: response too large"
                    continue
                got = parse(resp)
            except Exception as exc:  # network or parse error: report, never guess
                report[key] = f"failed: {type(exc).__name__}"
                continue
            for g in got:
                g["feed"] = key
            fresh[key] = got
            report[key] = len(got)
    finally:
        if own:
            client.close()
    # A source that failed or returned nothing keeps its previous events, so a
    # bad day at one publisher never drops its dates from the calendar.
    previous: list[dict] = []
    if path.exists():
        try:
            previous = _read_yaml(path).get("events") or []
        except (ValueError, yaml.YAMLError):
            previous = []
    events: list[dict] = []
    for key, _url, _parse in jobs:
        if fresh.get(key):
            events.extend(fresh[key])
        else:
            kept = [e for e in previous if isinstance(e, dict) and e.get("feed") == key]
            events.extend(kept)
            if key in fresh and kept:  # answered, but nothing usable: keep what we had
                report[key] = f"warning: 0 events (kept {len(kept)} from last fetch)"
            elif key not in fresh and kept:
                report[key] = f"{report[key]} (kept {len(kept)} from last fetch)"
    if any(fresh.values()):
        path.parent.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        path.write_text(f"# Fetched {stamp}. Generated file, do not edit.\n"
                        + yaml.safe_dump({"events": events}, sort_keys=False), encoding="utf-8")
    return report


def main(argv: list[str]) -> int:  # pragma: no cover - thin CLI
    if argv[:1] == ["update"]:
        for k, v in update_auto().items():
            print(f"{k}: {v}")
        return 0
    cal = load_calendar()
    today = datetime.now(timezone.utc).astimezone(ZURICH).date()
    monday = today + timedelta(days=(7 - today.weekday()) % 7 or 7)
    print(format_by_day(cal.events, monday, monday + timedelta(days=4)))
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main(sys.argv[1:]))
