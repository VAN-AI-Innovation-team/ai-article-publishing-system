"""Reference orchestration of the existing Issue #11 service and #14 audit.

All mutations and uploads in one process must go through one Workspace instance.
The injected review service remains responsible for editorial role/state checks.
This is not a production authentication or transactional approval implementation.
"""
from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from dataclasses import asdict
from pathlib import Path
from threading import RLock
from typing import Protocol

from van_article_publishing_system.editorial.review_query import (
    EditorialError, Evidence, FactCard, Source, utc_now,
)
from van_article_publishing_system.operations.audit import OperationsStore
from van_article_publishing_system.publishing.metadata import Metadata, Thumbnail


class ReviewService(Protocol):
    def add(self, article): ...
    def get(self, article_id: str): ...
    def history(self, article_id: str): ...
    def edit(self, article_id: str, actor: str, role: str, expected_revision: int, **changes): ...
    def decide(self, article_id: str, actor: str, role: str, expected_revision: int,
               decision: str, reason: str | None = None): ...


class Workspace:
    def __init__(self, review: ReviewService, db_path: str | Path):
        if str(db_path) == ":memory:":
            raise EditorialError("Use a local database file")
        self.review = review
        self.db_path = str(db_path)
        self.audit = OperationsStore(db_path)
        self.lock = RLock()
        with closing(self.connect()) as db, db:
            db.executescript("""
            CREATE TABLE IF NOT EXISTS editorial_intake (
                article_id TEXT PRIMARY KEY, created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS editorial_evidence (
                article_id TEXT NOT NULL, revision INTEGER NOT NULL,
                data TEXT NOT NULL, PRIMARY KEY(article_id, revision)
            );
            CREATE TABLE IF NOT EXISTS editorial_metadata (
                article_id TEXT NOT NULL, revision INTEGER NOT NULL,
                data TEXT NOT NULL, PRIMARY KEY(article_id, revision)
            );
            """)

    def connect(self):
        db = sqlite3.connect(self.db_path, timeout=10)
        db.row_factory = sqlite3.Row
        return db

    def ids(self) -> tuple[str, ...]:
        with closing(self.connect()) as db:
            return tuple(row[0] for row in db.execute(
                "SELECT article_id FROM editorial_intake ORDER BY created_at, article_id"
            ))

    def submit(self, article, *, evidence: Evidence | None = None):
        with self.lock:
            if evidence is not None and evidence.revision != article.revision:
                raise EditorialError("Evidence revision mismatch")
            if article.id in self.ids():
                raise EditorialError("Article already registered")
            self.review.add(article)
            with closing(self.connect()) as db, db:
                db.execute("INSERT INTO editorial_intake VALUES (?, ?)", (article.id, utc_now()))
                if evidence is not None:
                    db.execute("INSERT INTO editorial_evidence VALUES (?, ?, ?)",
                               (article.id, evidence.revision, json.dumps(asdict(evidence))))
            self.audit.record(article.id, "review_requested", evidence_ref="revision:1")

    def _check_editor(self, article_id, actor, role, revision):
        article = self.review.get(article_id)
        if not actor or role not in ("editor", "approver"):
            raise EditorialError("Editor permission required")
        if article.revision != revision:
            raise EditorialError("Revision conflict")
        if article.status not in ("pending_review", "editing"):
            raise EditorialError("Metadata and evidence are frozen outside active review")
        return article

    def set_evidence(self, article_id: str, evidence: Evidence, *, actor: str, role: str):
        with self.lock:
            self._check_editor(article_id, actor, role, evidence.revision)
            with closing(self.connect()) as db, db:
                db.execute("INSERT OR REPLACE INTO editorial_evidence VALUES (?, ?, ?)",
                           (article_id, evidence.revision, json.dumps(asdict(evidence))))

    def set_metadata(self, article_id: str, revision: int, metadata: Metadata, *,
                     actor: str, role: str):
        with self.lock:
            self._check_editor(article_id, actor, role, revision)
            with closing(self.connect()) as db, db:
                db.execute("INSERT OR REPLACE INTO editorial_metadata VALUES (?, ?, ?)",
                           (article_id, revision, json.dumps(asdict(metadata))))

    def evidence(self, article_id: str, revision: int) -> Evidence:
        with closing(self.connect()) as db:
            row = db.execute("SELECT data FROM editorial_evidence WHERE article_id=? AND revision=?",
                             (article_id, revision)).fetchone()
        if row is None:
            return Evidence(revision)
        data = json.loads(row[0])
        return Evidence(revision, tuple(Source(**s) for s in data["sources"]),
                        tuple(FactCard(**f) for f in data["facts"]))

    def metadata(self, article_id: str, revision: int) -> Metadata | None:
        with closing(self.connect()) as db:
            row = db.execute("SELECT data FROM editorial_metadata WHERE article_id=? AND revision=?",
                             (article_id, revision)).fetchone()
        if row is None:
            return None
        data = json.loads(row[0])
        thumbnail = Thumbnail(**data["thumbnail"]) if data["thumbnail"] else None
        return Metadata(data["category"], tuple(data["tags"]), thumbnail)

    def pending(self) -> tuple:
        with self.lock:
            articles = (self.review.get(article_id) for article_id in self.ids())
            return tuple(a for a in articles if a.status in ("pending_review", "editing"))

    def detail(self, article_id: str) -> dict:
        with self.lock:
            article = self.review.get(article_id)
            evidence = self.evidence(article_id, article.revision)
            return {
                "article": article, "sources": evidence.sources,
                "facts": evidence.facts, "verification_status": evidence.status,
                "fact_statuses": tuple(f.effective_status for f in evidence.facts),
                "metadata": self.metadata(article_id, article.revision),
                "history": self.review.history(article_id),
            }

    def edit(self, article_id, actor, role, expected_revision, **changes):
        with self.lock:
            article = self.review.edit(article_id, actor, role, expected_revision, **changes)
            if article.revision != expected_revision:
                self.audit.record(article_id, "edited", actor_id=actor,
                                  evidence_ref=f"revision:{article.revision}")
            return article

    def decide(self, article_id, actor, role, expected_revision, decision, reason=None):
        with self.lock:
            article = self.review.decide(article_id, actor, role, expected_revision, decision, reason)
            self.audit.record(article_id, "approved" if decision == "approve" else "rejected",
                              actor_id=actor, evidence_ref=f"revision:{article.revision}")
            return article

    def flag_sensitive(self, article_id: str, *, actor: str, role: str):
        """An editor marks the current revision as sensitive; this raises an alert.

        No automatic classification: the criteria are an editorial decision.
        """
        with self.lock:
            article = self.review.get(article_id)
            if not actor or role not in ("editor", "approver"):
                raise EditorialError("Editor permission required")
            self.audit.record(article_id, "sensitive_flagged", actor_id=actor,
                              evidence_ref=f"revision:{article.revision}")
