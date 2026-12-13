"""SQLite storage. Times are ISO-8601 strings in UTC."""

from __future__ import annotations

import json
import sqlite3
import threading
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

from .clean import normalise_title
from .config import SourceConfig
from .models import RawHeadline
from .timeutil import from_iso, to_iso

# Same outlet + same title counts as a duplicate within this window, counted
# from the last time the title was seen (so an item that stays in a feed with a
# changing URL never comes back as new).
# Central banks reuse titles ("Federal Reserve issues FOMC statement") at every
# meeting, so a permanent block would hide the most important headlines.
TITLE_WINDOW = timedelta(hours=48)

INDEXES = """
CREATE INDEX IF NOT EXISTS idx_headlines_seen ON headlines(fetched);
CREATE INDEX IF NOT EXISTS idx_headlines_title ON headlines(outlet, title_norm);
CREATE INDEX IF NOT EXISTS idx_headlines_story ON headlines(story_id);
CREATE INDEX IF NOT EXISTS idx_stories_first ON stories(first_seen);
CREATE INDEX IF NOT EXISTS idx_feedback_at ON feedback(at);
"""

# When the headline happened (see StoredHeadline.seen), in SQL.
SEEN_SQL = "CASE WHEN published IS NOT NULL AND published <= fetched THEN published ELSE fetched END"
TIER_ORDER = {"focus": 0, "context": 1, "linked": 2}
MARKET_DISAGREES = 1.0  # a move against the direction this many times the usual move removes it

SCHEMA = """
CREATE TABLE IF NOT EXISTS sources (
    id TEXT PRIMARY KEY,
    outlet TEXT NOT NULL,
    kind TEXT NOT NULL,
    tier TEXT NOT NULL,
    url TEXT,
    last_attempt TEXT,
    last_success TEXT,
    last_error TEXT,
    consecutive_failures INTEGER NOT NULL DEFAULT 0,
    items_last_fetch INTEGER,
    etag TEXT,
    last_modified TEXT,
    next_allowed TEXT,
    active INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS headlines (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source_id TEXT NOT NULL REFERENCES sources(id),
    outlet TEXT NOT NULL,
    title TEXT NOT NULL,
    title_norm TEXT NOT NULL,
    url TEXT NOT NULL UNIQUE,
    summary TEXT NOT NULL DEFAULT '',
    published TEXT,
    fetched TEXT NOT NULL,
    last_seen TEXT,
    story_id INTEGER REFERENCES stories(id),
    embedding BLOB
);
CREATE TABLE IF NOT EXISTS stories (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    first_seen TEXT NOT NULL,
    lead_headline_id INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS story_instruments (
    story_id INTEGER NOT NULL REFERENCES stories(id),
    instrument_id TEXT NOT NULL,
    method TEXT NOT NULL,
    PRIMARY KEY (story_id, instrument_id)
);
CREATE TABLE IF NOT EXISTS price_reactions (
    story_id INTEGER NOT NULL REFERENCES stories(id),
    instrument_id TEXT NOT NULL,
    minutes INTEGER NOT NULL,
    base REAL NOT NULL,   -- close in the minute before the story
    after REAL NOT NULL,  -- close `minutes` after first seen
    ratio REAL NOT NULL,  -- |after - base| / usual move over `minutes`
    PRIMARY KEY (story_id, instrument_id, minutes)
);
CREATE TABLE IF NOT EXISTS feedback (
    story_id INTEGER PRIMARY KEY REFERENCES stories(id),
    verdict TEXT NOT NULL CHECK (verdict IN ('useful', 'noise')),
    at TEXT NOT NULL
);
"""


@dataclass
class SourceStatus:
    id: str
    outlet: str
    kind: str
    last_attempt: datetime | None
    last_success: datetime | None
    last_error: str | None
    consecutive_failures: int
    items_last_fetch: int | None

    @property
    def ok(self) -> bool:
        return self.last_success is not None and self.consecutive_failures == 0


@dataclass
class StoredHeadline:
    id: int
    source_id: str
    outlet: str
    title: str
    url: str
    published: datetime | None
    fetched: datetime

    @property
    def seen(self) -> datetime:
        """When the headline happened, as best we know: the feed's time if it
        is not in the future, else our first fetch."""
        if self.published and self.published <= self.fetched:
            return self.published
        return self.fetched


@dataclass(frozen=True)
class StoryTag:
    id: str
    tier: str
    method: str  # "keyword" or "embedding"


@dataclass(frozen=True)
class Reaction:
    instrument_id: str
    group: str
    minutes: int
    base: float
    after: float
    ratio: float

    @property
    def label(self) -> str:
        """Signed move since first seen: basis points for yields, else percent."""
        if self.group == "yields":  # quoted in percent: 0.01 = 1 bp
            return f"{(self.after - self.base) * 100:+.1f}bp"
        if self.base == 0:
            return "n/a"
        return f"{(self.after - self.base) / self.base * 100:+.2f}%"


@dataclass
class StoryView:
    id: int
    first_seen: datetime
    title: str  # the earliest headline's
    url: str  # its link
    headline_count: int
    source_count: int  # distinct outlets
    headlines: list[StoredHeadline]  # oldest first
    tags: list[StoryTag]
    max_headline_id: int
    score: int | None = None
    topic: str | None = None
    parts: dict | None = None
    novelty: float = 1.0
    reactions: list[Reaction] = field(default_factory=list)  # latest window per instrument
    feedback: str | None = None
    why: str | None = None  # the checked "why it matters" text (interpretation), without directions
    why_status: str | None = None  # None: not tried yet; "ok", "ok: no direction (...)", "rejected: ..."
    alert_status: str | None = None  # None: not alerted; "sent", "quiet", "stale", "failed: ..."
    why_moves: dict[str, str] = field(default_factory=dict)  # code-decided {instrument: up/down}
    all_reactions: list[Reaction] = field(default_factory=list)  # every measured window
    updated_at: datetime | None = None  # set when a later headline added news

    @property
    def updated(self) -> datetime:
        """When the story last brought news: first_seen unless a later headline added some."""
        return max(self.updated_at or self.first_seen, self.first_seen)

    @property
    def was_updated(self) -> bool:
        return self.updated > self.first_seen

    def market_disagreed(self) -> list[str]:
        """Instruments whose stated direction the market contradicted: a move
        the other way, larger than the usual move, in any measured window."""
        out = []
        for iid, way in self.why_moves.items():
            for r in self.all_reactions:
                if r.instrument_id != iid or r.ratio < MARKET_DISAGREES:
                    continue
                if (way == "up" and r.after < r.base) or (way == "down" and r.after > r.base):
                    out.append(iid)
                    break
        return out

    @property
    def why_line(self) -> str | None:
        """The text with the directions the market has not contradicted."""
        if not self.why:
            return None
        bad = set(self.market_disagreed())
        moves = {i: w for i, w in self.why_moves.items() if i not in bad}
        if not moves:
            return self.why
        return self.why.rstrip(" .→") + " → " + ", ".join(f"{i} {w}" for i, w in moves.items()) + "."


def _moves(raw: str | None) -> dict[str, str]:
    """Stored directions; anything malformed counts as none."""
    try:
        data = json.loads(raw) if raw else {}
    except ValueError:
        return {}
    if not isinstance(data, dict):
        return {}
    return {str(k): v for k, v in data.items() if v in ("up", "down")}


class Database:
    def __init__(self, path: Path):
        if str(path) != ":memory:":
            path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._lock = threading.Lock()
        self._tiers: dict[str, str] = {}
        self._groups: dict[str, str] = {}
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.executescript(SCHEMA)
            self._migrate()
            self._conn.executescript(INDEXES)

    def _migrate(self) -> None:
        """Upgrade databases created by earlier versions."""
        cols = {r["name"] for r in self._conn.execute("PRAGMA table_info(sources)")}
        if "active" not in cols:
            self._conn.execute("ALTER TABLE sources ADD COLUMN active INTEGER NOT NULL DEFAULT 1")
        sql = self._conn.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name='headlines'").fetchone()["sql"]
        if "UNIQUE (outlet, title_norm)" in sql:
            try:
                self._rebuild_headlines()
            except sqlite3.Error:
                self._conn.rollback()
                raise
        cols = {r["name"] for r in self._conn.execute("PRAGMA table_info(headlines)")}
        for name, kind in (("last_seen", "TEXT"), ("story_id", "INTEGER"), ("embedding", "BLOB")):
            if name not in cols:
                self._conn.execute(f"ALTER TABLE headlines ADD COLUMN {name} {kind}")
        cols = {r["name"] for r in self._conn.execute("PRAGMA table_info(stories)")}
        for name, kind in (("score", "INTEGER"), ("topic", "TEXT"), ("parts", "TEXT"),
                           ("novelty", "REAL NOT NULL DEFAULT 1.0"),
                           ("why", "TEXT"), ("why_status", "TEXT"), ("alert_status", "TEXT"),
                           ("why_moves", "TEXT"), ("updated", "TEXT")):
            if name not in cols:
                self._conn.execute(f"ALTER TABLE stories ADD COLUMN {name} {kind}")
        # when a story last brought news (a new figure or development): ordering and feed window
        self._conn.execute("UPDATE stories SET updated=first_seen WHERE updated IS NULL")
        self._conn.execute("CREATE INDEX IF NOT EXISTS idx_stories_updated ON stories(updated)")
        if "why_moves" not in cols and "why" in cols:
            # lines from before strict mode had model-chosen directions: write them again
            self._conn.execute("UPDATE stories SET why=NULL, why_status=NULL")
        self._conn.commit()

    def _rebuild_headlines(self) -> None:
        """Drop the old permanent (outlet, title) constraint."""
        self._conn.executescript("""
                BEGIN;
                ALTER TABLE headlines RENAME TO headlines_old;
                DROP INDEX IF EXISTS idx_headlines_seen;
                CREATE TABLE headlines (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    source_id TEXT NOT NULL REFERENCES sources(id),
                    outlet TEXT NOT NULL,
                    title TEXT NOT NULL,
                    title_norm TEXT NOT NULL,
                    url TEXT NOT NULL UNIQUE,
                    summary TEXT NOT NULL DEFAULT '',
                    published TEXT,
                    fetched TEXT NOT NULL,
                    last_seen TEXT,
                    story_id INTEGER REFERENCES stories(id),
                    embedding BLOB
                );
                INSERT INTO headlines (id, source_id, outlet, title, title_norm, url,
                    summary, published, fetched, last_seen)
                  SELECT id, source_id, outlet, title, title_norm, url,
                    summary, published, fetched, fetched FROM headlines_old;
                DROP TABLE headlines_old;
                COMMIT;
            """)

    def close(self) -> None:
        self._conn.close()

    # --- sources ---------------------------------------------------------
    def sync_sources(self, sources: list[SourceConfig]) -> None:
        """Upsert configured sources; hide ones no longer in the config."""
        with self._lock, self._conn:
            self._conn.execute("UPDATE sources SET active=0")
            for s in sources:
                self._conn.execute(
                    """INSERT INTO sources (id, outlet, kind, tier, url, active)
                       VALUES (?, ?, ?, ?, ?, 1)
                       ON CONFLICT(id) DO UPDATE SET outlet=excluded.outlet,
                         kind=excluded.kind, tier=excluded.tier, url=excluded.url,
                         active=1""",
                    (s.id, s.outlet, s.kind, s.tier, s.url),
                )

    def get_cache_headers(self, source_id: str) -> tuple[str | None, str | None, datetime | None]:
        with self._lock:
            row = self._conn.execute(
                "SELECT etag, last_modified, next_allowed FROM sources WHERE id=?", (source_id,)
            ).fetchone()
        if row is None:
            return None, None, None
        return row["etag"], row["last_modified"], from_iso(row["next_allowed"])

    def record_success(self, source_id: str, when: datetime, items: int | None,
                       etag: str | None, last_modified: str | None,
                       next_allowed: datetime | None) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                """UPDATE sources SET last_attempt=?, last_success=?, last_error=NULL,
                     consecutive_failures=0,
                     items_last_fetch=COALESCE(?, items_last_fetch),
                     etag=COALESCE(?, etag), last_modified=COALESCE(?, last_modified),
                     next_allowed=?
                   WHERE id=?""",
                (to_iso(when), to_iso(when), items, etag, last_modified,
                 to_iso(next_allowed), source_id),
            )

    def record_failure(self, source_id: str, when: datetime, error: str) -> int:
        """Record a failed fetch; returns the number of failures in a row."""
        with self._lock, self._conn:
            self._conn.execute(
                """UPDATE sources SET last_attempt=?, last_error=?,
                     consecutive_failures=consecutive_failures+1 WHERE id=?""",
                (to_iso(when), error[:300], source_id),
            )
            row = self._conn.execute(
                "SELECT consecutive_failures FROM sources WHERE id=?", (source_id,)).fetchone()
        return row["consecutive_failures"] if row else 0

    def set_next_allowed(self, source_id: str, when: datetime | None) -> None:
        with self._lock, self._conn:
            self._conn.execute("UPDATE sources SET next_allowed=? WHERE id=?",
                               (to_iso(when), source_id))

    def source_tiers(self) -> dict[str, str]:
        """Source id -> tier (official, major, other)."""
        with self._lock:
            return {r["id"]: r["tier"] for r in self._conn.execute("SELECT id, tier FROM sources")}

    def source_statuses(self) -> list[SourceStatus]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM sources WHERE active=1 ORDER BY id").fetchall()
        return [
            SourceStatus(
                id=r["id"], outlet=r["outlet"], kind=r["kind"],
                last_attempt=from_iso(r["last_attempt"]),
                last_success=from_iso(r["last_success"]),
                last_error=r["last_error"],
                consecutive_failures=r["consecutive_failures"],
                items_last_fetch=r["items_last_fetch"],
            )
            for r in rows
        ]

    # --- headlines -------------------------------------------------------
    def insert_headlines(self, outlet: str, items: list[RawHeadline]) -> list[StoredHeadline]:
        """Insert, skipping exact duplicates: the same URL ever, or the same
        outlet + title seen within TITLE_WINDOW. Returns only the new headlines."""
        new: list[StoredHeadline] = []
        with self._lock, self._conn:
            for h in items:
                norm = normalise_title(h.title)
                seen = to_iso(h.fetched)
                row = self._conn.execute(
                    """SELECT id FROM headlines WHERE outlet=? AND title_norm=?
                       AND COALESCE(last_seen, fetched) >= ? ORDER BY id DESC LIMIT 1""",
                    (outlet, norm, to_iso(h.fetched - TITLE_WINDOW)),
                ).fetchone()
                if row:
                    self._conn.execute(
                        "UPDATE headlines SET last_seen=MAX(COALESCE(last_seen, fetched), ?) WHERE id=?",
                        (seen, row["id"]))
                    continue
                cur = self._conn.execute(
                    """INSERT OR IGNORE INTO headlines
                       (source_id, outlet, title, title_norm, url, summary, published, fetched,
                        last_seen)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (h.source, outlet, h.title, norm, h.url,
                     h.summary, to_iso(h.published), seen, seen),
                )
                if cur.rowcount == 0:  # same URL already stored: still in the feed
                    self._conn.execute(
                        "UPDATE headlines SET last_seen=MAX(COALESCE(last_seen, fetched), ?) WHERE url=?",
                        (seen, h.url))
                else:
                    new.append(StoredHeadline(cur.lastrowid, h.source, outlet, h.title,
                                              h.url, h.published, h.fetched))
        return new

    @staticmethod
    def _row(r: sqlite3.Row) -> StoredHeadline:
        return StoredHeadline(r["id"], r["source_id"], r["outlet"], r["title"], r["url"],
                              from_iso(r["published"]), from_iso(r["fetched"]))

    def headlines_after(self, after_id: int, limit: int = 300) -> list[StoredHeadline]:
        """The newest `limit` headlines stored after the given id, oldest first
        (for SSE replay after a long gap, the newest matter most)."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM headlines WHERE id > ? ORDER BY id DESC LIMIT ?",
                (after_id, limit)).fetchall()
        return [self._row(r) for r in reversed(rows)]

    def recent_headlines(self, limit: int = 300) -> list[StoredHeadline]:
        with self._lock:
            rows = self._conn.execute(
                """SELECT * FROM headlines
                   ORDER BY COALESCE(MIN(published, fetched), fetched) DESC, id DESC
                   LIMIT ?""",
                (limit,),
            ).fetchall()
        return [self._row(r) for r in rows]

    # --- stories ---------------------------------------------------------
    def set_instruments(self, instruments) -> None:
        """Instrument tiers, for showing tags (focus / context / linked)."""
        self._tiers = {i.id: i.tier for i in instruments}
        self._groups = {i.id: i.group for i in instruments}

    def assigned_titles(self) -> list[str]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT title FROM headlines WHERE story_id IS NOT NULL").fetchall()
        return [r["title"] for r in rows]

    def latest_assigned_seen(self) -> datetime | None:
        with self._lock:
            row = self._conn.execute(
                f"SELECT MAX({SEEN_SQL}) AS t FROM headlines WHERE story_id IS NOT NULL").fetchone()
        return from_iso(row["t"])

    def story_members_since(self, since: datetime) -> list[tuple[int, str, bytes, datetime]]:
        """(story id, title, embedding, seen) of filed headlines seen since `since`."""
        with self._lock:
            rows = self._conn.execute(
                f"""SELECT story_id, title, embedding, {SEEN_SQL} AS seen FROM headlines
                    WHERE story_id IS NOT NULL AND embedding IS NOT NULL AND {SEEN_SQL} >= ?
                    ORDER BY seen, id""", (to_iso(since),)).fetchall()
        return [(r["story_id"], r["title"], bytes(r["embedding"]), from_iso(r["seen"])) for r in rows]

    def story_members(self, story_id: int) -> list[tuple[str, bytes, datetime]]:
        """(title, embedding, seen) of every filed headline of a story, oldest first."""
        with self._lock:
            rows = self._conn.execute(
                f"""SELECT title, embedding, {SEEN_SQL} AS seen FROM headlines
                    WHERE story_id=? AND embedding IS NOT NULL ORDER BY seen, id""", (story_id,)).fetchall()
        return [(r["title"], bytes(r["embedding"]), from_iso(r["seen"])) for r in rows]

    def headline_story_ids(self, ids: list[int]) -> dict[int, int | None]:
        out: dict[int, int | None] = {}
        with self._lock:
            for i in range(0, len(ids), 500):
                chunk = ids[i:i + 500]
                marks = ",".join("?" * len(chunk))
                for r in self._conn.execute(
                        f"SELECT id, story_id FROM headlines WHERE id IN ({marks})", chunk):
                    out[r["id"]] = r["story_id"]
        return out

    def unassigned_headlines(self, limit: int | None = None) -> list[StoredHeadline]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM headlines WHERE story_id IS NULL ORDER BY id LIMIT ?",
                (-1 if limit is None else limit,)).fetchall()
        return [self._row(r) for r in rows]

    def create_story(self, h: StoredHeadline, embedding: bytes, novelty: float = 1.0) -> int:
        """New story led by `h`, with `h` filed under it, in one transaction
        (a reader never sees a story without headlines)."""
        with self._lock, self._conn:
            cur = self._conn.execute(
                "INSERT INTO stories (first_seen, updated, lead_headline_id, novelty) VALUES (?, ?, ?, ?)",
                (to_iso(h.seen), to_iso(h.seen), h.id, novelty))
            self._conn.execute("UPDATE headlines SET story_id=?, embedding=? WHERE id=?",
                               (cur.lastrowid, embedding, h.id))
        return cur.lastrowid

    def drop_empty_stories(self) -> int:
        """Remove stories with no headlines (left by older versions or a crash)."""
        with self._lock, self._conn:
            empty = "SELECT id FROM stories WHERE id NOT IN (SELECT story_id FROM headlines WHERE story_id IS NOT NULL)"
            for table in ("story_instruments", "price_reactions", "feedback"):
                self._conn.execute(f"DELETE FROM {table} WHERE story_id IN ({empty})")
            cur = self._conn.execute(f"DELETE FROM stories WHERE id IN ({empty})")
        return cur.rowcount

    def assign(self, headline_id: int, story_id: int, seen: datetime, embedding: bytes) -> None:
        """File a headline under a story; an earlier headline becomes the lead."""
        with self._lock, self._conn:
            self._conn.execute("UPDATE headlines SET story_id=?, embedding=? WHERE id=?",
                               (story_id, embedding, headline_id))
            # a story never updated moves back with it: a new lead is not news
            self._conn.execute(
                "UPDATE stories SET first_seen=?, lead_headline_id=?,"
                " updated=CASE WHEN updated IS NULL OR updated <= first_seen THEN ? ELSE updated END"
                " WHERE id=? AND first_seen > ?",
                (to_iso(seen), headline_id, to_iso(seen), story_id, to_iso(seen)))

    def bump_story(self, story_id: int, when: datetime) -> None:
        """A joining headline brought news: the story moves up to `when`
        (never back in time)."""
        with self._lock, self._conn:
            self._conn.execute("UPDATE stories SET updated=? WHERE id=? AND (updated IS NULL OR updated < ?)",
                               (to_iso(when), story_id, to_iso(when)))

    def add_story_tags(self, story_id: int, tags: dict[str, str]) -> None:
        """Add tags ({instrument id: method}); a keyword tag replaces an embedding one."""
        with self._lock, self._conn:
            for iid, method in tags.items():
                self._conn.execute(
                    """INSERT INTO story_instruments (story_id, instrument_id, method)
                       VALUES (?, ?, ?)
                       ON CONFLICT(story_id, instrument_id) DO UPDATE SET method=excluded.method
                       WHERE excluded.method = 'keyword'""",
                    (story_id, iid, method))

    def _views(self, story_rows) -> list[StoryView]:
        ids = [r["id"] for r in story_rows]
        if not ids:
            return []
        marks = ",".join("?" * len(ids))
        heads: dict[int, list[StoredHeadline]] = {i: [] for i in ids}
        tags: dict[int, list[StoryTag]] = {i: [] for i in ids}
        for r in self._conn.execute(
                f"""SELECT *, {SEEN_SQL} AS seen_at FROM headlines WHERE story_id IN ({marks})
                    ORDER BY seen_at, id""", ids):
            heads[r["story_id"]].append(self._row(r))
        reacts: dict[int, dict[str, Reaction]] = {i: {} for i in ids}
        history: dict[int, list[Reaction]] = {i: [] for i in ids}
        for r in self._conn.execute(
                f"""SELECT * FROM price_reactions WHERE story_id IN ({marks})
                    ORDER BY minutes""", ids):
            group = self._groups.get(r["instrument_id"])
            if group is not None:  # the latest window wins
                reacts[r["story_id"]][r["instrument_id"]] = rx = Reaction(
                    r["instrument_id"], group, r["minutes"], r["base"], r["after"], r["ratio"])
                history[r["story_id"]].append(rx)
        verdicts = {r["story_id"]: r["verdict"] for r in self._conn.execute(
            f"SELECT story_id, verdict FROM feedback WHERE story_id IN ({marks})", ids)}
        for r in self._conn.execute(
                f"SELECT * FROM story_instruments WHERE story_id IN ({marks})", ids):
            tier = self._tiers.get(r["instrument_id"])
            if tier is not None:  # instrument removed from the config: not shown
                tags[r["story_id"]].append(StoryTag(r["instrument_id"], tier, r["method"]))
        out = []
        for r in story_rows:
            hs = heads[r["id"]]
            if not hs:  # never shown: a story is its headlines
                continue
            lead = next((h for h in hs if h.id == r["lead_headline_id"]), hs[0])
            ts = tags[r["id"]]
            if any(t.method == "keyword" for t in ts):
                ts = [t for t in ts if t.method == "keyword"]
            ts.sort(key=lambda t: (TIER_ORDER.get(t.tier, 9), t.id))
            order = {t.id: n for n, t in enumerate(ts)}
            rs = sorted(reacts[r["id"]].values(), key=lambda x: (order.get(x.instrument_id, 99), x.instrument_id))
            out.append(StoryView(
                id=r["id"], first_seen=from_iso(r["first_seen"]),
                updated_at=from_iso(r["updated"]) if r["updated"] else None,
                title=lead.title, url=lead.url,
                headline_count=len(hs), source_count=len({h.outlet for h in hs}),
                headlines=hs, tags=ts, max_headline_id=max(h.id for h in hs),
                score=r["score"], topic=r["topic"],
                parts=json.loads(r["parts"]) if r["parts"] else None,
                novelty=r["novelty"], reactions=rs, feedback=verdicts.get(r["id"]),
                why=r["why"], why_status=r["why_status"], alert_status=r["alert_status"],
                why_moves=_moves(r["why_moves"]), all_reactions=history[r["id"]]))
        return out

    def recent_stories(self, limit: int = 300, min_score: int | None = None,
                       below: int | None = None, since: datetime | None = None,
                       not_signal: tuple[int, datetime] | None = None) -> list[StoryView]:
        """Newest first, by when the story last brought news (it broke, or a
        joining headline added a figure or development). `min_score`: only
        stories scored at least that; `below`: only stories scored under it
        or not scored yet; `since`: updated at or after; `not_signal`
        (threshold, since): everything not in the signal feed (below the
        threshold, not scored, or last updated before `since`)."""
        where, args = [], []
        if not_signal is not None:
            where.append("(score IS NULL OR score < ? OR updated < ?)")
            args += [not_signal[0], to_iso(not_signal[1])]
        if min_score is not None:
            where.append("score >= ?")
            args.append(min_score)
        if below is not None:
            where.append("(score IS NULL OR score < ?)")
            args.append(below)
        if since is not None:
            where.append("updated >= ?")
            args.append(to_iso(since))
        sql = "SELECT * FROM stories" + (" WHERE " + " AND ".join(where) if where else "")
        with self._lock:
            rows = self._conn.execute(sql + " ORDER BY updated DESC, id DESC LIMIT ?",
                                      (*args, limit)).fetchall()
            return self._views(rows)

    # --- scores, price reactions, feedback ---------------------------------
    def unscored_story_ids(self) -> list[int]:
        with self._lock:
            return [r["id"] for r in self._conn.execute(
                "SELECT id FROM stories WHERE score IS NULL ORDER BY id")]

    def set_score(self, story_id: int, score: int, topic: str | None, parts: dict) -> None:
        with self._lock, self._conn:
            self._conn.execute("UPDATE stories SET score=?, topic=?, parts=? WHERE id=?",
                               (score, topic, json.dumps(parts, sort_keys=True), story_id))

    def set_why(self, story_id: int, text: str | None, status: str,
                moves: dict[str, str] | None = None) -> None:
        with self._lock, self._conn:
            self._conn.execute("UPDATE stories SET why=?, why_status=?, why_moves=? WHERE id=?",
                               (text, status[:200], json.dumps(moves or {}), story_id))

    def claim_alert(self, story_id: int, status: str) -> bool:
        """Set the alert status only if none is set yet: True for exactly one
        caller, so a story is never alerted twice."""
        with self._lock, self._conn:
            cur = self._conn.execute(
                "UPDATE stories SET alert_status=? WHERE id=? AND alert_status IS NULL",
                (status[:200], story_id))
        return cur.rowcount == 1

    def release_alert(self, story_id: int) -> None:
        """Undo a claim whose message certainly was not delivered (retry later)."""
        with self._lock, self._conn:
            self._conn.execute(
                "UPDATE stories SET alert_status=NULL WHERE id=? AND alert_status='sending'", (story_id,))

    def story_score(self, story_id: int) -> int | None:
        with self._lock:
            row = self._conn.execute("SELECT score FROM stories WHERE id=?", (story_id,)).fetchone()
        return row["score"] if row else None

    def set_alert_status(self, story_id: int, status: str) -> None:
        with self._lock, self._conn:
            self._conn.execute("UPDATE stories SET alert_status=? WHERE id=?", (status[:200], story_id))

    def story_reactions(self, story_id: int) -> dict[str, dict[int, float]]:
        """{instrument id: {minutes: ratio}} for scoring."""
        out: dict[str, dict[int, float]] = {}
        with self._lock:
            for r in self._conn.execute(
                    "SELECT instrument_id, minutes, ratio FROM price_reactions WHERE story_id=?",
                    (story_id,)):
                out.setdefault(r["instrument_id"], {})[r["minutes"]] = r["ratio"]
        return out

    def add_reaction(self, story_id: int, instrument_id: str, minutes: int,
                     base: float, after: float, ratio: float) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                """INSERT OR REPLACE INTO price_reactions
                   (story_id, instrument_id, minutes, base, after, ratio) VALUES (?, ?, ?, ?, ?, ?)""",
                (story_id, instrument_id, minutes, base, after, ratio))

    def stories_since(self, since: datetime) -> list[StoryView]:
        """Stories first seen at or after `since`, oldest first."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM stories WHERE first_seen >= ? ORDER BY first_seen, id",
                (to_iso(since),)).fetchall()
            return self._views(rows)

    def set_feedback(self, story_id: int, verdict: str | None, when: datetime) -> bool:
        """Store "useful" or "noise" for a story (None clears it). False if
        there is no such story."""
        if verdict not in ("useful", "noise", None):
            raise ValueError("verdict must be useful, noise or None")
        with self._lock, self._conn:
            if self._conn.execute("SELECT 1 FROM stories WHERE id=?", (story_id,)).fetchone() is None:
                return False
            if verdict is None:
                self._conn.execute("DELETE FROM feedback WHERE story_id=?", (story_id,))
            else:
                self._conn.execute(
                    """INSERT INTO feedback (story_id, verdict, at) VALUES (?, ?, ?)
                       ON CONFLICT(story_id) DO UPDATE SET verdict=excluded.verdict, at=excluded.at""",
                    (story_id, verdict, to_iso(when)))
        return True

    def feedback_summary(self, since: datetime) -> dict:
        """Clicks since `since`, counted per outlet (each outlet in the story)
        and per topic: {"outlets": {name: {"useful": n, "noise": n}}, "topics": {...}}."""
        with self._lock:
            rows = self._conn.execute(
                """SELECT f.story_id, f.verdict, COALESCE(s.topic, 'none') AS topic FROM feedback f
                   JOIN stories s ON s.id = f.story_id WHERE f.at >= ?""",
                (to_iso(since),)).fetchall()
            ids = [r["story_id"] for r in rows]
            outlets: dict[int, set[str]] = {i: set() for i in ids}
            if ids:
                marks = ",".join("?" * len(ids))
                for r in self._conn.execute(
                        f"SELECT story_id, outlet FROM headlines WHERE story_id IN ({marks})", ids):
                    outlets[r["story_id"]].add(r["outlet"])
        out: dict[str, dict[str, dict[str, int]]] = {"outlets": {}, "topics": {}}
        for r in rows:
            v = r["verdict"]
            for name in outlets[r["story_id"]]:
                out["outlets"].setdefault(name, {"useful": 0, "noise": 0})[v] += 1
            out["topics"].setdefault(r["topic"], {"useful": 0, "noise": 0})[v] += 1
        return out

    def get_story(self, story_id: int) -> StoryView | None:
        with self._lock:
            rows = self._conn.execute("SELECT * FROM stories WHERE id=?", (story_id,)).fetchall()
            views = self._views(rows)
        return views[0] if views else None

    def stories_touched_after(self, headline_id: int) -> list[int]:
        """Stories that gained a headline with an id above `headline_id`."""
        with self._lock:
            rows = self._conn.execute(
                """SELECT DISTINCT story_id FROM headlines
                   WHERE id > ? AND story_id IS NOT NULL ORDER BY story_id""",
                (headline_id,)).fetchall()
        return [r["story_id"] for r in rows]
