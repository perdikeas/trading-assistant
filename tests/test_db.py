from datetime import datetime, timedelta, timezone

from meridian.config import SourceConfig
from meridian.db import Database
from meridian.models import RawHeadline

NOW = datetime(2026, 12, 12, 12, 0, tzinfo=timezone.utc)


def make_db():
    db = Database(":memory:")
    db.sync_sources([SourceConfig(id="a", outlet="A", kind="rss"),
                     SourceConfig(id="b", outlet="B", kind="rss")])
    return db


def h(src, title, url, minutes=0):
    return RawHeadline(source=src, title=title, url=url,
                       published=NOW - timedelta(minutes=minutes), fetched=NOW)


def test_exact_duplicates_skipped():
    db = make_db()
    first = db.insert_headlines("A", [h("a", "Fed holds", "https://x/1")])
    assert len(first) == 1
    # same URL -> skipped
    assert db.insert_headlines("A", [h("a", "Other title", "https://x/1")]) == []
    # same outlet, same title (different case/spacing), new URL -> skipped
    assert db.insert_headlines("A", [h("a", "fed  HOLDS", "https://x/2")]) == []
    # same title from another outlet is kept (story merging is step 2)
    assert len(db.insert_headlines("B", [h("b", "Fed holds", "https://y/1")])) == 1


def test_same_url_across_feeds_of_one_outlet():
    db = make_db()
    db.insert_headlines("A", [h("a", "One", "https://x/1")])
    assert db.insert_headlines("A", [h("a", "One", "https://x/1")]) == []


def test_recent_is_newest_first():
    db = make_db()
    db.insert_headlines("A", [h("a", "old", "https://x/1", minutes=30),
                              h("a", "new", "https://x/2", minutes=1)])
    titles = [r.title for r in db.recent_headlines()]
    assert titles == ["new", "old"]


def test_future_published_time_falls_back_to_fetched():
    db = make_db()
    future = RawHeadline(source="a", title="t", url="https://x/f",
                         published=NOW + timedelta(hours=3), fetched=NOW)
    [stored] = db.insert_headlines("A", [future])
    assert stored.seen == NOW


def test_failure_then_success_resets_status():
    db = make_db()
    db.record_failure("a", NOW, "HTTP 403")
    s = {x.id: x for x in db.source_statuses()}["a"]
    assert not s.ok and s.consecutive_failures == 1 and s.last_error == "HTTP 403"
    db.record_success("a", NOW, 3, None, None, None)
    s = {x.id: x for x in db.source_statuses()}["a"]
    assert s.ok and s.last_error is None
