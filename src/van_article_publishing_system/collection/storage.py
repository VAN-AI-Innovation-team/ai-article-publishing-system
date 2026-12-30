"""SQLite storage for collected items, checkpoints, errors and candidates.

A local reference store. It holds article text, so the database file must stay
out of version control.
"""

from __future__ import annotations

from collections import Counter
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterable, Iterator
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
import hashlib
import json
import re
import sqlite3

from ..processing.normalization import NormalizedFeedItem
from ..processing.story_candidates import (
    FollowUpSuggestion, Match, StoryItem,
)
from ..sources.registry import Source
from .errors import CollectionError, loggable_url
from .fulltext import FullTextRules
from .handoff import CollectedItem

SCHEMA_VERSION = 2
_TRACKING = re.compile(r"^(utm_\w+|fbclid|gclid|igshid|mc_cid|mc_eid)$", re.I)

# Added in version 2: suggestions that were replaced or no longer hold.
_WITHDRAWN = """
CREATE TABLE IF NOT EXISTS withdrawn_suggestions (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  item_id TEXT NOT NULL REFERENCES items(item_id),
  earlier_item_id TEXT REFERENCES items(item_id),
  group_id TEXT REFERENCES story_groups(group_id),
  basis TEXT NOT NULL, suggested_at TEXT NOT NULL, withdrawn_at TEXT NOT NULL
);
"""
_SCHEMA = """
CREATE TABLE source_state (
  source_id TEXT PRIMARY KEY,
  last_checked_at TEXT, last_success_at TEXT, last_failure_at TEXT,
  last_status TEXT, last_error_type TEXT, last_error_message TEXT,
  consecutive_failures INTEGER NOT NULL DEFAULT 0,
  not_before TEXT
);
CREATE TABLE runs (
  run_id INTEGER PRIMARY KEY AUTOINCREMENT,
  started_at TEXT NOT NULL, finished_at TEXT, status TEXT NOT NULL
);
CREATE TABLE source_runs (
  run_id INTEGER NOT NULL REFERENCES runs(run_id), source_id TEXT NOT NULL,
  started_at TEXT NOT NULL, finished_at TEXT NOT NULL, status TEXT NOT NULL,
  attempts INTEGER NOT NULL, new_items INTEGER NOT NULL, updated_items INTEGER NOT NULL,
  duplicate_items INTEGER NOT NULL, invalid_items INTEGER NOT NULL,
  error_type TEXT, error_message TEXT,
  PRIMARY KEY (run_id, source_id)
);
CREATE TABLE errors (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  run_id INTEGER NOT NULL REFERENCES runs(run_id), source_id TEXT NOT NULL,
  stage TEXT NOT NULL, item_id TEXT, url TEXT, attempt INTEGER NOT NULL,
  error_type TEXT NOT NULL, message TEXT NOT NULL, will_retry INTEGER NOT NULL,
  occurred_at TEXT NOT NULL
);
CREATE INDEX errors_by_source ON errors(source_id, id);
CREATE TABLE items (
  item_id TEXT PRIMARY KEY, source_id TEXT NOT NULL, source_name TEXT NOT NULL,
  source_type TEXT NOT NULL, dedup_key TEXT NOT NULL, canonical_url TEXT NOT NULL, guid TEXT NOT NULL,
  title TEXT NOT NULL, original_url TEXT NOT NULL,
  published_at TEXT, published_utc TEXT, published_raw TEXT NOT NULL,
  author TEXT NOT NULL, summary TEXT NOT NULL,
  body TEXT NOT NULL, body_origin TEXT NOT NULL, full_text_collected INTEGER NOT NULL,
  filled_from_page TEXT NOT NULL DEFAULT '[]',
  incoming_hash TEXT NOT NULL,
  first_seen_at TEXT NOT NULL, last_seen_at TEXT NOT NULL, last_seen_run INTEGER NOT NULL,
  duplicate_count INTEGER NOT NULL DEFAULT 0,
  fulltext_status TEXT NOT NULL, fulltext_cycles INTEGER NOT NULL DEFAULT 0,
  fulltext_error TEXT, fulltext_message TEXT, fulltext_fetched_at TEXT, fulltext_not_before TEXT,
  story_checked_at TEXT, story_note TEXT,
  UNIQUE (source_id, dedup_key)
);
CREATE INDEX items_by_url ON items(source_id, canonical_url);
CREATE INDEX items_by_time ON items(published_utc);
CREATE TABLE item_revisions (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  item_id TEXT NOT NULL REFERENCES items(item_id), replaced_at TEXT NOT NULL,
  title TEXT NOT NULL, original_url TEXT NOT NULL, published_at TEXT, author TEXT NOT NULL,
  summary TEXT NOT NULL, body TEXT NOT NULL, body_origin TEXT NOT NULL,
  full_text_collected INTEGER NOT NULL
);
CREATE TABLE story_groups (
  group_id TEXT PRIMARY KEY, status TEXT NOT NULL CHECK (status = 'candidate'),
  created_at TEXT NOT NULL
);
CREATE TABLE story_group_items (
  item_id TEXT PRIMARY KEY REFERENCES items(item_id),
  group_id TEXT NOT NULL REFERENCES story_groups(group_id),
  basis TEXT NOT NULL, added_at TEXT NOT NULL
);
CREATE INDEX group_items ON story_group_items(group_id);
CREATE TABLE follow_ups (
  item_id TEXT NOT NULL REFERENCES items(item_id),
  earlier_item_id TEXT NOT NULL REFERENCES items(item_id),
  group_id TEXT REFERENCES story_groups(group_id),
  status TEXT NOT NULL CHECK (status = 'candidate'),
  basis TEXT NOT NULL, created_at TEXT NOT NULL,
  PRIMARY KEY (item_id, earlier_item_id)
);
CREATE INDEX follow_ups_by_earlier ON follow_ups(earlier_item_id);
""" + _WITHDRAWN


class StorageError(RuntimeError):
    """The database cannot be used."""


class AlreadyRunningError(StorageError):
    """Another collection cycle is using the same database."""


@dataclass(slots=True)
class ItemCounts:
    new: int = 0
    updated: int = 0
    duplicate: int = 0
    invalid: int = 0


def canonical_url(url: str) -> str:
    """Normalize a URL for duplicate checks. The original is stored separately."""

    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    if parts.port and parts.port != {"http": 80, "https": 443}.get(parts.scheme):
        host += f":{parts.port}"
    query = parts.query
    pairs = parse_qsl(query, keep_blank_values=True)
    if any(_TRACKING.match(name) for name, _ in pairs):
        query = urlencode([(n, v) for n, v in pairs if not _TRACKING.match(n)])
    return urlunsplit((parts.scheme.lower(), host, parts.path or "/", query, ""))


@contextmanager
def cycle_lock(database: str | Path) -> Iterator[None]:
    """Allow one cycle per database. The lock ends with the process, even on a crash."""

    path = Path(f"{database}.lock")
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path, timeout=0, isolation_level=None)
    try:
        try:
            connection.execute("BEGIN EXCLUSIVE")
        except sqlite3.OperationalError as exc:
            raise AlreadyRunningError("Another collection cycle is running.") from exc
        yield
    finally:
        connection.close()


class CollectionStore:
    def __init__(self, path: str | Path) -> None:
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(str(path), timeout=10)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA foreign_keys = ON")
        version = self._db.execute("PRAGMA user_version").fetchone()[0]
        if version == 0:
            self._db.executescript(f"BEGIN; {_SCHEMA} PRAGMA user_version = {SCHEMA_VERSION}; COMMIT;")
        elif version == 1:  # its suggestions depended on collection order: check all again
            self._db.executescript(
                f"""BEGIN IMMEDIATE; {_WITHDRAWN}
                CREATE INDEX IF NOT EXISTS follow_ups_by_earlier ON follow_ups(earlier_item_id);
                UPDATE items SET story_checked_at=NULL; PRAGMA user_version = {SCHEMA_VERSION}; COMMIT;"""
            )
        elif version != SCHEMA_VERSION:
            self._db.close()
            raise StorageError(f"Database schema version {version} is not supported.")

    def __enter__(self) -> CollectionStore:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def close(self) -> None:
        self._db.close()

    def transaction(self) -> sqlite3.Connection:
        """Commit everything inside the ``with`` block together, or nothing."""

        return self._db

    # -- runs and checkpoints ---------------------------------------------

    def start_run(self, now: datetime) -> int:
        """Open a run. A run left open by a crash is marked as interrupted."""

        with self._db:
            self._db.execute("UPDATE runs SET status='interrupted' WHERE status='running'")
            return self._db.execute(
                "INSERT INTO runs(started_at, status) VALUES (?, 'running')", (_utc(now),)
            ).lastrowid

    def finish_run(self, run_id: int, now: datetime, status: str) -> None:
        with self._db:
            self._db.execute(
                "UPDATE runs SET finished_at=?, status=? WHERE run_id=?", (_utc(now), status, run_id)
            )

    def next_check_at(self, source: Source) -> datetime | None:
        """When the source is next due, or None when it was never checked."""

        row = self.source_state(source.source_id)
        if row is None or row["last_checked_at"] is None:
            return None
        due = datetime.fromisoformat(row["last_checked_at"]) + timedelta(
            seconds=source.poll_interval_seconds or 0
        )
        if row["not_before"]:
            due = max(due, datetime.fromisoformat(row["not_before"]))
        return due

    def finish_source(
        self, run_id: int, source_id: str, *, started: datetime, now: datetime, status: str,
        attempts: int, counts: ItemCounts, error: CollectionError | None = None,
    ) -> None:
        """Move the checkpoint. Call inside ``transaction()`` with the item writes."""

        kind, message = (error.kind.value, error.message[:500]) if error else (None, None)
        failed = status == "failed"
        not_before = None
        if error and error.retry_after:
            not_before = _utc(now + timedelta(seconds=error.retry_after))
        self._db.execute(
            """INSERT INTO source_runs VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
            (run_id, source_id, _utc(started), _utc(now), status, attempts, counts.new,
             counts.updated, counts.duplicate, counts.invalid, kind, message),
        )
        self._db.execute("INSERT OR IGNORE INTO source_state(source_id) VALUES (?)", (source_id,))
        self._db.execute(
            """UPDATE source_state SET last_checked_at=:started, last_status=:status,
                 not_before=:not_before,
                 last_success_at=CASE WHEN :failed THEN last_success_at ELSE :now END,
                 last_failure_at=CASE WHEN :failed THEN :now ELSE last_failure_at END,
                 last_error_type=COALESCE(:kind, last_error_type),
                 last_error_message=COALESCE(:message, last_error_message),
                 consecutive_failures=CASE WHEN :failed THEN consecutive_failures + 1 ELSE 0 END
               WHERE source_id=:source_id""",
            {"started": _utc(started), "now": _utc(now), "status": status, "failed": failed,
             "kind": kind, "message": message, "not_before": not_before, "source_id": source_id},
        )

    def postpone_source(self, source_id: str, until: datetime) -> None:
        """Respect a server's Retry-After that arrived during full-text requests."""

        with self._db:
            self._db.execute(
                "UPDATE source_state SET not_before=? WHERE source_id=?", (_utc(until), source_id)
            )

    def source_state(self, source_id: str) -> dict | None:
        row = self._db.execute(
            "SELECT * FROM source_state WHERE source_id=?", (source_id,)
        ).fetchone()
        return dict(row) if row else None

    def source_states(self) -> list[dict]:
        return self._rows("SELECT * FROM source_state ORDER BY source_id")

    def runs(self, limit: int = 20) -> list[dict]:
        return self._rows("SELECT * FROM runs ORDER BY run_id DESC LIMIT ?", limit)

    def source_runs(self, run_id: int) -> list[dict]:
        return self._rows("SELECT * FROM source_runs WHERE run_id=? ORDER BY rowid", run_id)

    def log_error(
        self, run_id: int, source_id: str, stage: str, error: CollectionError, *,
        now: datetime, attempt: int = 1, will_retry: bool = False,
        url: str | None = None, item_id: str | None = None,
    ) -> None:
        """Record a failure. URLs are stored without credentials or query strings."""

        with self._db:
            self._db.execute(
                """INSERT INTO errors(run_id, source_id, stage, item_id, url, attempt, error_type,
                     message, will_retry, occurred_at) VALUES (?,?,?,?,?,?,?,?,?,?)""",
                (run_id, source_id, stage, item_id, loggable_url(url), attempt, error.kind.value,
                 error.message[:500], will_retry, _utc(now)),
            )

    def errors(self, source_id: str | None = None, limit: int = 50) -> list[dict]:
        return self._rows(
            "SELECT * FROM errors WHERE ? IS NULL OR source_id=? ORDER BY id DESC LIMIT ?",
            source_id, source_id, limit,
        )

    # -- items ------------------------------------------------------------

    def save_item(
        self, run_id: int, source: Source, item: NormalizedFeedItem, *,
        published: datetime | None, body_is_full: bool, fetch_page: bool, now: datetime,
        feed_rules: FullTextRules | None = None,
    ) -> str:
        """Store one item and return ``new``, ``updated`` or ``duplicate``.

        The source's own ID is the duplicate key when present, otherwise the
        normalized URL. Call inside ``transaction()``.
        """

        url = canonical_url(item.original_url)
        key = f"guid:{item.guid}" if item.guid else f"url:{url}"
        incoming_hash = _digest(
            item.title, item.original_url, _iso(published) or item.published_at,
            item.author, item.summary, item.body
        )
        existing = self._find(item, key, url)
        if existing is None:
            self._db.execute(
                """INSERT INTO items(item_id, source_id, source_name, source_type, dedup_key,
                     canonical_url, guid,
                     title, original_url, published_at, published_utc, published_raw, author, summary,
                     body, body_origin, full_text_collected, incoming_hash, first_seen_at,
                     last_seen_at, last_seen_run, fulltext_status)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (_digest(source.source_id, key)[:24], source.source_id, source.name,
                 source.source_type, key, url,
                 item.guid, item.title, item.original_url, _iso(published), _utc_or_none(published),
                 item.published_at, item.author, item.summary, item.body,
                 "feed" if item.body else "", body_is_full, incoming_hash, _utc(now), _utc(now),
                 run_id, _initial_status(body_is_full, fetch_page)),
            )
            return "new"

        item_id = existing["item_id"]
        duplicate = existing["incoming_hash"] == incoming_hash
        status = existing["fulltext_status"]
        title = item.title or existing["title"]
        changed_article = (
            existing["title"] != title or url != existing["canonical_url"]
            or (published is not None and _iso(published) != existing["published_at"])
        )
        feed_body = item.body
        if not feed_body and not changed_article and existing["body_origin"] == "feed":
            # Some feeds stop providing content after the first appearance.
            feed_body = existing["body"]
            body_is_full = (
                feed_rules.sufficient_feed_body(feed_body, item.summary) if feed_rules
                else bool(existing["full_text_collected"])
            )
        # Even identical input may need reclassification after a settings change.
        target = _initial_status(body_is_full, fetch_page)
        reclassify = (
            (status in {"not_needed", "not_allowed"} and status != target)
            or (body_is_full and status != "not_needed")
        )
        if duplicate and not reclassify:
            self._db.execute(
                """UPDATE items SET last_seen_at=?, last_seen_run=?, dedup_key=?, guid=?,
                     duplicate_count=duplicate_count+1 WHERE item_id=?""",
                (_utc(now), run_id, *_identity(existing, item, key), item_id),
            )
            return "duplicate"

        if not duplicate or existing["body_origin"] == "page":
            self._keep_revision(item_id, now)
        if item.body and not body_is_full and existing["body_origin"] == "page":
            # The current body is the page. Compare with the excerpt it replaced.
            previous = self._db.execute(
                """SELECT body FROM item_revisions WHERE item_id=? AND body_origin='feed'
                   ORDER BY id DESC LIMIT 1""", (item_id,),
            ).fetchone()
            changed_article |= previous is None or previous["body"] != item.body
        keep_page = existing["body_origin"] == "page" and not changed_article and not body_is_full
        if not keep_page and (changed_article or reclassify or body_is_full):
            status = target
            self._db.execute(
                """UPDATE items SET fulltext_cycles=0, fulltext_not_before=NULL,
                     fulltext_error=NULL, fulltext_message=NULL, fulltext_fetched_at=NULL
                   WHERE item_id=?""", (item_id,),
            )
        filled = set(json.loads(existing["filled_from_page"]))
        if item.title:
            filled.discard("title")
        if item.author:
            filled.discard("author")
        if published is not None:
            filled.discard("published_at")
        self._db.execute(
            """UPDATE items SET source_name=?, source_type=?, title=?, original_url=?, canonical_url=?, dedup_key=?,
                 guid=?, published_at=COALESCE(?, published_at), published_utc=COALESCE(?, published_utc),
                 published_raw=COALESCE(NULLIF(?, ''), published_raw),
                 author=COALESCE(NULLIF(?, ''), author), summary=COALESCE(NULLIF(?, ''), summary),
                 body=?, body_origin=?, full_text_collected=?, incoming_hash=?,
                 last_seen_at=?, last_seen_run=?, duplicate_count=duplicate_count+1,
                 fulltext_status=?, filled_from_page=?,
                 story_checked_at=CASE WHEN ? THEN NULL ELSE story_checked_at END
               WHERE item_id=?""",
            (source.name, source.source_type, title, item.original_url, url, *_identity(existing, item, key),
             _iso(published), _utc_or_none(published), item.published_at, item.author, item.summary,
             existing["body"] if keep_page else feed_body,
             "page" if keep_page else ("feed" if feed_body else ""),
             keep_page or body_is_full, incoming_hash, _utc(now), run_id, status,
             json.dumps(sorted(filled)), changed_article, item_id),
        )
        return "duplicate" if duplicate else "updated"

    def _find(self, item: NormalizedFeedItem, key: str, url: str) -> sqlite3.Row | None:
        row = self._db.execute(
            "SELECT * FROM items WHERE source_id=? AND dedup_key=?", (item.source_id, key)
        ).fetchone()
        if row is None:
            # The same article may arrive once with and once without its ID.
            condition = "AND guid=''" if item.guid else ""
            row = self._db.execute(
                f"SELECT * FROM items WHERE source_id=? AND canonical_url=? {condition} "
                "ORDER BY first_seen_at, item_id", (item.source_id, url),
            ).fetchone()
        return row

    def _keep_revision(self, item_id: str, now: datetime) -> None:
        self._db.execute(
            """INSERT INTO item_revisions(item_id, replaced_at, title, original_url, published_at,
                 author, summary, body, body_origin, full_text_collected)
               SELECT item_id, ?, title, original_url, published_at, author, summary, body,
                 body_origin, full_text_collected FROM items WHERE item_id=?""",
            (_utc(now), item_id),
        )

    def item(self, item_id: str) -> dict | None:
        row = self._db.execute("SELECT * FROM items WHERE item_id=?", (item_id,)).fetchone()
        return dict(row) if row else None

    def revisions(self, item_id: str) -> list[dict]:
        return self._rows("SELECT * FROM item_revisions WHERE item_id=? ORDER BY id", item_id)

    def duplicates(self) -> list[dict]:
        """Items that arrived again after they were stored, with how often."""

        return self._rows(
            """SELECT item_id, source_id, title, original_url, duplicate_count, last_seen_at,
                 last_seen_run FROM items WHERE duplicate_count > 0 ORDER BY source_id, item_id"""
        )

    def collected_items(self, *, full_text_only: bool = False) -> tuple[CollectedItem, ...]:
        """Return items in the format shared with the drafting lane."""

        rows = self._db.execute(
            """SELECT * FROM items WHERE title!='' AND (full_text_collected OR NOT ?)
               ORDER BY published_utc IS NULL, published_utc, item_id""", (full_text_only,)
        )
        return tuple(
            CollectedItem(
                item_id=row["item_id"], source_id=row["source_id"], source_name=row["source_name"],
                original_url=row["original_url"], published_at=row["published_at"],
                title=row["title"], body_text=row["body"],
                full_text_collected=bool(row["full_text_collected"]),
                body_origin=row["body_origin"], summary=row["summary"], author=row["author"],
                published_raw=row["published_raw"], source_type=row["source_type"],
                collected_at=row["fulltext_fetched_at"] or row["first_seen_at"],
            )
            for row in rows
        )

    # -- full text --------------------------------------------------------

    def accept_feed_body(self, item_id: str) -> None:
        """A pending excerpt now meets the current feed rule without a page request."""

        with self._db:
            self._db.execute(
                """UPDATE items SET full_text_collected=1, fulltext_status='not_needed',
                     fulltext_cycles=0, fulltext_not_before=NULL, fulltext_error=NULL,
                     fulltext_message=NULL, fulltext_fetched_at=NULL
                   WHERE item_id=? AND body_origin='feed' AND fulltext_status='pending'""",
                (item_id,),
            )

    def pending_fulltext(self, source_id: str, now: datetime, limit: int) -> list[dict]:
        return self._rows(
            """SELECT * FROM items WHERE source_id=? AND fulltext_status='pending'
                 AND (fulltext_not_before IS NULL OR fulltext_not_before <= ?)
               ORDER BY fulltext_cycles, published_utc DESC, item_id LIMIT ?""",
            source_id, _utc(now), limit,
        )

    def save_fulltext(
        self, item_id: str, body: str, *, published: datetime | None, published_raw: str,
        author: str, now: datetime, title: str = "",
    ) -> None:
        """Store page text. Page metadata only fills values the feed did not give."""

        with self._db:
            row = self.item(item_id)
            if row is None:
                raise StorageError(f"Unknown item {item_id}")
            filled = set(json.loads(row["filled_from_page"]))
            if not row["title"] and title:
                filled.add("title")
            if row["published_at"] is None and published is not None:
                filled.add("published_at")
            else:
                published = None
            if not row["author"] and author:
                filled.add("author")
            if row["body"] and row["body"] != body:
                self._keep_revision(item_id, now)
            self._db.execute(
                """UPDATE items SET body=?, body_origin='page', full_text_collected=1,
                     title=CASE WHEN title='' THEN ? ELSE title END,
                     published_at=COALESCE(published_at, ?), published_utc=COALESCE(published_utc, ?),
                     published_raw=CASE WHEN published_raw='' THEN ? ELSE published_raw END,
                     author=CASE WHEN author='' THEN ? ELSE author END, filled_from_page=?,
                     fulltext_status='collected', fulltext_error=NULL, fulltext_message=NULL,
                     fulltext_cycles=fulltext_cycles+1, fulltext_fetched_at=?,
                     story_checked_at=CASE WHEN ? THEN NULL ELSE story_checked_at END
                   WHERE item_id=?""",
                (body, title, _iso(published), _utc_or_none(published), published_raw,
                 author, json.dumps(sorted(filled)), _utc(now),
                 published is not None or not row["title"], item_id),
            )

    def fail_fulltext(
        self, item_id: str, error: CollectionError, *, retry_at: datetime | None, now: datetime
    ) -> None:
        """Keep the feed data and record why the page text is missing."""

        with self._db:
            self._db.execute(
                """UPDATE items SET fulltext_status=?, fulltext_error=?, fulltext_message=?,
                     fulltext_cycles=fulltext_cycles+1, fulltext_not_before=? WHERE item_id=?""",
                ("pending" if retry_at else "failed", error.kind.value, error.message[:500],
                 _utc_or_none(retry_at), item_id),
            )

    def requeue_failed_fulltext(self, source_id: str) -> int:
        """Try failed pages again, for example after correcting an extraction rule."""

        with self._db:
            return self._db.execute(
                """UPDATE items SET fulltext_status='pending', fulltext_cycles=0,
                     fulltext_not_before=NULL WHERE source_id=? AND fulltext_status='failed'""",
                (source_id,),
            ).rowcount

    # -- story candidates -------------------------------------------------

    def items_awaiting_story_check(self) -> list[StoryItem]:
        return [_story_item(row) for row in self._db.execute(
            """SELECT * FROM items WHERE title!='' AND story_checked_at IS NULL
               ORDER BY published_utc IS NULL, published_utc, item_id"""
        )]

    def story_neighbours(
        self, around: datetime, *, before: timedelta, after: timedelta
    ) -> list[tuple[StoryItem, str | None]]:
        """Items published near a time, each with its group ID."""

        rows = self._db.execute(
            """SELECT items.*, story_group_items.group_id AS group_id
               FROM items LEFT JOIN story_group_items USING (item_id)
               WHERE published_utc BETWEEN ? AND ? ORDER BY published_utc, item_id""",
            (_utc(around - before), _utc(around + after)),
        )
        return [(_story_item(row), row["group_id"]) for row in rows]

    def group_of(self, item_id: str) -> str | None:
        row = self._db.execute(
            "SELECT group_id FROM story_group_items WHERE item_id=?", (item_id,)
        ).fetchone()
        return row["group_id"] if row else None

    def group_members(self, group_id: str) -> list[StoryItem]:
        return [_story_item(row) for row in self._db.execute(
            """SELECT items.* FROM items JOIN story_group_items USING (item_id)
               WHERE group_id=? ORDER BY published_utc, item_id""", (group_id,)
        )]

    def items_following(self, item_id: str) -> list[StoryItem]:
        """Items currently suggested as a follow-up of this one."""

        return [_story_item(row) for row in self._db.execute(
            """SELECT items.* FROM items JOIN follow_ups USING (item_id)
               WHERE earlier_item_id=? ORDER BY item_id""", (item_id,)
        )]

    def save_groups(
        self, item_ids: Iterable[str], groups: list[dict[str, tuple[Match, ...]]], now: datetime
    ) -> tuple[set[str], int]:
        """Make ``groups`` the current groups of these items. Unchanged rows stay as they are.

        A group keeps its ID while it shares members with the stored one. Returns the
        items whose group changed and how many of them now have one.
        """

        before = {}
        for item_id in item_ids:
            before[item_id] = self._db.execute(
                "SELECT * FROM story_group_items WHERE item_id=?", (item_id,)
            ).fetchone()
        shared = Counter(
            (index, before[item_id]["group_id"])
            for index, group in enumerate(groups) for item_id in group if before[item_id]
        )
        names: dict[int, str] = {}
        for (index, group_id), _ in sorted(shared.items(), key=lambda e: (-e[1], e[0][1], e[0][0])):
            if index not in names and group_id not in names.values():
                names[index] = group_id
        after: dict[str, tuple[str, str]] = {}
        for index, group in enumerate(groups):
            if index not in names:
                names[index] = self._new_group(list(group)[:2], now)
            for item_id, matches in group.items():
                after[item_id] = (names[index], _basis_json(matches))

        moved: set[str] = set()
        for item_id, old in before.items():
            new = after.get(item_id)
            if new == (old and (old["group_id"], old["basis"])):
                continue
            if old:
                self._withdraw(item_id, None, old["group_id"], old["basis"], old["added_at"], now)
                self._db.execute("DELETE FROM story_group_items WHERE item_id=?", (item_id,))
            if new:
                self._db.execute(
                    "INSERT INTO story_group_items VALUES (?,?,?,?)", (item_id, *new, _utc(now))
                )
            if (new and new[0]) != (old and old["group_id"]):
                moved.add(item_id)
        return moved, len(moved & after.keys())

    def _new_group(self, founders: list[str], now: datetime) -> str:
        group_id = "story-" + _digest(*sorted(founders))[:16]
        while self._db.execute(
            "SELECT 1 FROM story_groups WHERE group_id=?", (group_id,)
        ).fetchone():  # an earlier group of the same items, kept as history
            group_id = "story-" + _digest(group_id)[:16]
        self._db.execute("INSERT INTO story_groups VALUES (?, 'candidate', ?)", (group_id, _utc(now)))
        return group_id

    def save_follow_ups(
        self, item_id: str, suggestions: Iterable[FollowUpSuggestion], now: datetime
    ) -> int:
        """Make these the current follow-up links of one item. Returns how many are new."""

        after = {s.earlier_item_id: (s.group_id, _basis_json(s.match)) for s in suggestions}
        before = {row["earlier_item_id"]: row for row in self._db.execute(
            "SELECT * FROM follow_ups WHERE item_id=?", (item_id,)
        )}
        for earlier_id, old in before.items():
            if after.get(earlier_id) != (old["group_id"], old["basis"]):
                self._withdraw(
                    item_id, earlier_id, old["group_id"], old["basis"], old["created_at"], now)
                self._db.execute(
                    "DELETE FROM follow_ups WHERE item_id=? AND earlier_item_id=?", (item_id, earlier_id)
                )
        for earlier_id, new in after.items():
            self._db.execute(
                "INSERT OR IGNORE INTO follow_ups VALUES (?,?,?,'candidate',?,?)",
                (item_id, earlier_id, *new, _utc(now)),
            )
        return len(after.keys() - before.keys())

    def _withdraw(
        self, item_id: str, earlier_id: str | None, group_id: str | None, basis: str,
        suggested_at: str, now: datetime,
    ) -> None:
        self._db.execute(
            """INSERT INTO withdrawn_suggestions(item_id, earlier_item_id, group_id, basis,
                 suggested_at, withdrawn_at) VALUES (?,?,?,?,?,?)""",
            (item_id, earlier_id, group_id, basis, suggested_at, _utc(now)),
        )

    def withdrawn_suggestions(self) -> list[dict]:
        """Suggestions that no longer hold. ``earlier_item_id`` is None for group membership."""

        rows = self._rows("SELECT * FROM withdrawn_suggestions ORDER BY id")
        return [{**row, "basis": json.loads(row["basis"])} for row in rows]

    def finish_story_check(self, item_id: str, note: str | None, now: datetime) -> None:
        self._db.execute(
            "UPDATE items SET story_checked_at=?, story_note=? WHERE item_id=?",
            (_utc(now), note, item_id),
        )

    def story_groups(self) -> list[dict]:
        """Candidate groups with each member's source, URL, time and matching basis."""

        groups: dict[str, dict] = {}
        for row in self._db.execute(
            """SELECT g.group_id, g.status, g.created_at, m.basis, i.item_id, i.source_id,
                 i.source_name, i.title, i.original_url, i.published_at
               FROM story_groups g JOIN story_group_items m USING (group_id)
               JOIN items i USING (item_id)
               ORDER BY g.created_at, g.group_id, i.published_utc, i.item_id"""
        ):
            group = groups.setdefault(row["group_id"], {
                "group_id": row["group_id"], "status": row["status"],
                "created_at": row["created_at"], "items": [],
            })
            group["items"].append({
                **{name: row[name] for name in (
                    "item_id", "source_id", "source_name", "title", "original_url", "published_at")},
                "basis": json.loads(row["basis"]),
            })
        return list(groups.values())

    def follow_ups(self) -> list[dict]:
        """Follow-up candidates, earlier and later report side by side in time order."""

        rows = self._rows(
            """SELECT f.status, f.group_id, f.basis,
                 e.item_id AS earlier_item_id, e.title AS earlier_title, e.source_id AS earlier_source_id,
                 e.original_url AS earlier_url, e.published_at AS earlier_published_at,
                 i.item_id, i.title, i.source_id, i.original_url, i.published_at
               FROM follow_ups f JOIN items i ON i.item_id=f.item_id
               JOIN items e ON e.item_id=f.earlier_item_id
               ORDER BY i.published_utc, i.item_id, e.published_utc"""
        )
        return [{**row, "basis": json.loads(row["basis"])} for row in rows]

    def _rows(self, query: str, *values: object) -> list[dict]:
        return [dict(row) for row in self._db.execute(query, values)]


def _initial_status(body_is_full: bool, fetch_page: bool) -> str:
    if body_is_full:
        return "not_needed"
    return "pending" if fetch_page else "not_allowed"


def _identity(existing: sqlite3.Row, item: NormalizedFeedItem, key: str) -> tuple[str, str]:
    """Keep a source ID once it is known."""

    return (key, item.guid) if item.guid else (existing["dedup_key"], existing["guid"])


def _story_item(row: sqlite3.Row) -> StoryItem:
    published = datetime.fromisoformat(row["published_at"]) if row["published_at"] else None
    return StoryItem(row["item_id"], row["source_id"], row["title"], published)


def _basis_json(matches: Match | tuple[Match, ...]) -> str:
    value = [_basis(m) for m in matches] if isinstance(matches, tuple) else _basis(matches)
    return json.dumps(value, ensure_ascii=False)


def _basis(match: Match) -> dict:
    return {
        "compared_with": match.item_id, "title_similarity": match.similarity,
        "shared_words": list(match.shared_words), "hours_apart": match.hours_apart,
    }


def _digest(*values: str) -> str:
    return hashlib.sha256("\0".join(values).encode("utf-8", "surrogatepass")).hexdigest()


def _utc(value: datetime) -> str:
    # Fixed width, so text comparison in SQL follows time order.
    return value.astimezone(timezone.utc).isoformat(timespec="microseconds")


def _utc_or_none(value: datetime | None) -> str | None:
    return _utc(value) if value else None


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None
