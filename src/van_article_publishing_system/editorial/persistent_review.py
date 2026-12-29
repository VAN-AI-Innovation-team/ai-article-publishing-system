"""Keep the Issue #11 review state across restarts in the local SQLite file.

The rules stay in the existing service; this only saves and reloads its articles
and events. It is a single-process local store, not production persistence.
The Issue #11 module lives at the repository root, so run from a checkout.
"""
from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from dataclasses import asdict, replace
from pathlib import Path

from issue11_editorial_review.editorial_review.service import Article, ReviewError, ReviewEvent, ReviewService


class SQLiteReviewService(ReviewService):
    def __init__(self, db_path: str | Path):
        super().__init__()
        self._db_path = str(db_path)
        with closing(self._connect()) as db, db:
            db.executescript("""
            CREATE TABLE IF NOT EXISTS review_articles (
                article_id TEXT PRIMARY KEY, data TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS review_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT, data TEXT NOT NULL
            );
            """)
            for (data,) in db.execute("SELECT data FROM review_articles"):
                article = Article(**json.loads(data))
                self._articles[article.id] = article
            for (data,) in db.execute("SELECT data FROM review_events ORDER BY id"):
                event = json.loads(data)
                event["before"] = Article(**event["before"])
                event["after"] = Article(**event["after"])
                self._events.append(ReviewEvent(**event))

    def _connect(self):
        return sqlite3.connect(self._db_path, timeout=10)

    @staticmethod
    def _save(db, article: Article):
        db.execute("INSERT OR REPLACE INTO review_articles VALUES (?, ?)",
                   (article.id, json.dumps(asdict(article))))

    def add(self, article: Article):
        with self._lock:
            super().add(article)
            try:
                with closing(self._connect()) as db, db:
                    self._save(db, article)
            except sqlite3.Error:
                del self._articles[article.id]
                raise

    def drop_unregistered(self, registered):
        """Remove articles whose intake stopped halfway, so that they can be submitted again."""
        with self._lock:
            for article_id in set(self._articles) - set(registered):
                with closing(self._connect()) as db, db:
                    db.execute("DELETE FROM review_articles WHERE article_id=?", (article_id,))
                del self._articles[article_id]

    def reopen(self, article_id: str, actor: str, reason: str) -> Article:
        """Reopen a decision without changing the text, e.g. after a metadata edit.

        The new revision has no evidence, so it cannot be sent until it is checked again.
        """
        with self._lock:
            before = self.get(article_id)
            if before.status not in ("approved", "rejected"):
                raise ReviewError("Only a decided article can be reopened")
            after = replace(before, status="editing", revision=before.revision + 1, approved_revision=None)
            return self._record(before, after, "reopen", actor, reason)

    def _record(self, before, after, action, actor, reason=None):
        super()._record(before, after, action, actor, reason)
        try:
            with closing(self._connect()) as db, db:
                self._save(db, after)
                db.execute("INSERT INTO review_events(data) VALUES (?)",
                           (json.dumps(asdict(self._events[-1])),))
        except sqlite3.Error:
            # Memory must not claim a decision that was not saved.
            self._articles[before.id] = before
            self._events.pop()
            raise
        return after
