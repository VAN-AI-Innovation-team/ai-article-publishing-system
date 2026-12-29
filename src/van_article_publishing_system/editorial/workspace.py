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
from typing import Callable, Protocol

from van_article_publishing_system.editorial.review_query import (
    EditorialError, Evidence, FactCard, Source, utc_now,
)
from van_article_publishing_system.operations.audit import OperationsStore
from van_article_publishing_system.publishing.metadata import Metadata, Thumbnail


OPEN = ("pending_review", "editing")


def _evidence(revision: int, data: str) -> Evidence:
    values = json.loads(data)
    return Evidence(revision, tuple(Source(**s) for s in values["sources"]),
                    tuple(FactCard(**f) for f in values["facts"]))


class ReviewService(Protocol):
    def add(self, article): ...
    def get(self, article_id: str): ...
    def history(self, article_id: str): ...
    def edit(self, article_id: str, actor: str, role: str, expected_revision: int, **changes): ...
    def decide(self, article_id: str, actor: str, role: str, expected_revision: int,
               decision: str, reason: str | None = None): ...


class Workspace:
    def __init__(self, review: ReviewService, db_path: str | Path, *,
                 review_policy: Callable | None = None):
        if str(db_path) == ":memory:":
            raise EditorialError("Use a local database file")
        self.review = review
        self.review_policy = review_policy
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
            CREATE TABLE IF NOT EXISTS verification_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                article_id TEXT NOT NULL, revision INTEGER NOT NULL,
                checked_at TEXT, data TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_verification_history
                ON verification_history(article_id, revision, id);
            """)
            self._import_older_checks(db)
            # Reopening a desk database via the standalone API must not skip its checks.
            self.requires_policy = db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='desk_notes'"
            ).fetchone() is not None

    @staticmethod
    def _import_older_checks(db):
        """Databases made before the history table keep one result per revision; copy those.

        Only adds rows, so it is safe to repeat. The time of such a check is unknown.
        """
        rows = db.execute("""SELECT article_id, revision, data FROM editorial_evidence e
            WHERE NOT EXISTS (SELECT 1 FROM verification_history h
                              WHERE h.article_id=e.article_id AND h.revision=e.revision)""").fetchall()
        for row in rows:
            try:
                checked = _evidence(row["revision"], row["data"]).facts
            except (ValueError, KeyError, TypeError):
                continue  # an unreadable old row must not stop the program from starting
            if checked:
                db.execute("""INSERT INTO verification_history(article_id, revision, checked_at, data)
                    VALUES (?, ?, NULL, ?)""", tuple(row))

    @staticmethod
    def _save_evidence(db, article_id: str, evidence: Evidence):
        """Replace the current result and keep every different completed check."""
        data = json.dumps(asdict(evidence))
        db.execute("INSERT OR REPLACE INTO editorial_evidence VALUES (?, ?, ?)",
                   (article_id, evidence.revision, data))
        if not evidence.facts:  # cleared or not checked: that is not a result
            return
        last = db.execute("""SELECT data FROM verification_history WHERE article_id=? AND revision=?
            ORDER BY id DESC LIMIT 1""", (article_id, evidence.revision)).fetchone()
        if last is None or last[0] != data:
            db.execute("""INSERT INTO verification_history(article_id, revision, checked_at, data)
                VALUES (?, ?, ?, ?)""", (article_id, evidence.revision, utc_now(), data))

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
                    self._save_evidence(db, article.id, evidence)
            self.audit.record(article.id, "review_requested", evidence_ref="revision:1")

    def _check_editor(self, article_id, actor, role, revision):
        article = self.review.get(article_id)
        if not actor or role not in ("editor", "approver"):
            raise EditorialError("Editor permission required")
        if article.revision != revision:
            raise EditorialError("Revision conflict")
        if article.status not in OPEN:
            raise EditorialError("Metadata and evidence are frozen outside active review")
        return article

    def set_evidence(self, article_id: str, evidence: Evidence, *, actor: str, role: str):
        with self.lock:
            self._check_editor(article_id, actor, role, evidence.revision)
            with closing(self.connect()) as db, db:
                self._save_evidence(db, article_id, evidence)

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
        return _evidence(revision, row[0])

    def checks(self, article_id: str) -> list[dict]:
        """Every completed check of every revision, oldest first."""
        with closing(self.connect()) as db:
            rows = db.execute("""SELECT revision, checked_at, data FROM verification_history
                WHERE article_id=? ORDER BY revision, id""", (article_id,)).fetchall()
        return [{"revision": r["revision"], "checked_at": r["checked_at"],
                 "evidence": _evidence(r["revision"], r["data"])} for r in rows]

    def waiting_since(self, article_id: str) -> str:
        """When the article last entered review. Edits during review do not restart it."""
        for event in reversed(self.review.history(article_id)):
            if event.before.status not in OPEN and event.after.status in OPEN:
                return event.at
        with closing(self.connect()) as db:
            row = db.execute("SELECT created_at FROM editorial_intake WHERE article_id=?",
                             (article_id,)).fetchone()
        if row is None:
            raise EditorialError("Unknown article")
        return row[0]

    def metadata(self, article_id: str, revision: int) -> Metadata | None:
        with closing(self.connect()) as db:
            row = db.execute("SELECT data FROM editorial_metadata WHERE article_id=? AND revision=?",
                             (article_id, revision)).fetchone()
        if row is None:
            return None
        try:
            data = json.loads(row[0])
            if data.get("thumbnail") is not None:
                data["thumbnail"] = Thumbnail(**data["thumbnail"])
            return Metadata(**data)
        except (ValueError, TypeError, AttributeError) as exc:
            raise EditorialError("저장된 분류·태그·썸네일 형식을 확인할 수 없습니다. 다시 입력하세요.") from exc

    def pending(self) -> tuple:
        with self.lock:
            articles = (self.review.get(article_id) for article_id in self.ids())
            return tuple(a for a in articles if a.status in OPEN)

    def reviewed_evidence(self, article, *, mapped: dict | None = None) -> Evidence:
        """Apply the same decision policy to approval and the last step before transport."""
        evidence = self.evidence(article.id, article.revision)
        if self.review_policy:
            state = self.review_policy(article, evidence)
            if not state.eligible or state.evidence.status != "normal":
                raise EditorialError("Unresolved selection or verification")
            if mapped is not None and mapped != state.mapped:
                raise EditorialError("Unapproved metadata mapping")
            return state.evidence
        if self.requires_policy:
            raise EditorialError("Open this database through the editor desk")
        return evidence

    def detail(self, article_id: str) -> dict:
        with self.lock:
            article = self.review.get(article_id)
            evidence = self.evidence(article_id, article.revision)
            state = self.review_policy(article, evidence) if self.review_policy else None
            if state:
                evidence = state.evidence
            return {
                "review_state": state,
                "article": article, "sources": evidence.sources,
                "facts": evidence.facts, "verification_status": evidence.status,
                "fact_statuses": tuple(f.effective_status for f in evidence.facts),
                "metadata": state.metadata if state else self.metadata(article_id, article.revision),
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
            if decision == "approve":
                self.reviewed_evidence(self.review.get(article_id))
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
