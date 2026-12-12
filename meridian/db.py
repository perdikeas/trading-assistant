"""SQLite storage. Times are ISO-8601 strings in UTC."""

from __future__ import annotations

import sqlite3
import threading
from dataclasses import dataclass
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
"""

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
    last_seen TEXT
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


class Database:
    def __init__(self, path: Path):
        if str(path) != ":memory:":
            path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._lock = threading.Lock()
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
        if "last_seen" not in cols:
            self._conn.execute("ALTER TABLE headlines ADD COLUMN last_seen TEXT")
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
                    last_seen TEXT
                );
                INSERT INTO headlines SELECT id, source_id, outlet, title, title_norm, url,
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
