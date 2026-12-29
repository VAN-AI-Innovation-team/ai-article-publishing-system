"""Issue #12: guarded draft handoff. No network client or public publish method."""
from __future__ import annotations

import hashlib
import json
from contextlib import closing
from dataclasses import asdict, dataclass
from typing import Mapping, Protocol

from van_article_publishing_system.editorial.review_query import EditorialError, utc_now
from van_article_publishing_system.editorial.workspace import Workspace
from van_article_publishing_system.publishing.metadata import section_for


class UploadError(RuntimeError):
    pass


class TransportError(Exception):
    """A trusted adapter may classify a known failure without logging secrets."""
    def __init__(self, code: str, *, rejected: bool = False):
        super().__init__("Draft transport error")
        self.code = code
        self.rejected = rejected


@dataclass(frozen=True)
class DraftReceipt:
    cms_article_id: str
    status: str = "draft"
    simulated: bool = True


class DraftTransport(Protocol):
    def create_draft(self, payload: dict, *, idempotency_key: str) -> DraftReceipt: ...


class MockDraftTransport:
    """Deterministic local fake, with no network access."""
    def __init__(self, failure: TransportError | None = None):
        self.failure = failure
        self.calls = 0

    def create_draft(self, payload: dict, *, idempotency_key: str) -> DraftReceipt:
        self.calls += 1
        if payload["status"] != "draft":
            raise TransportError("request", rejected=True)
        if self.failure:
            raise self.failure
        return DraftReceipt(f"mock-{idempotency_key[:24]}")


class DraftUploader:
    def __init__(self, workspace: Workspace, transport: DraftTransport,
                 category_mapping: Mapping[str, int]):
        self.workspace = workspace
        self.transport = transport
        self.mapping = dict(category_mapping)
        with closing(workspace.connect()) as db, db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS draft_receipts (
                    article_id TEXT NOT NULL, revision INTEGER NOT NULL,
                    idempotency_key TEXT NOT NULL UNIQUE, payload_hash TEXT NOT NULL,
                    state TEXT NOT NULL, cms_article_id TEXT, simulated INTEGER,
                    attempted_at TEXT NOT NULL, finished_at TEXT, error_type TEXT,
                    PRIMARY KEY(article_id, revision)
                )
            """)

    def upload(self, article_id: str, expected_revision: int, *, actor: str, role: str):
        ws = self.workspace
        with ws.lock:
            if not actor or role != "approver":
                raise UploadError("Approver permission required")
            article = ws.review.get(article_id)
            if (article.revision != expected_revision or article.status != "approved"
                    or article.approved_revision != expected_revision):
                raise UploadError("Current revision must be approved")
            try:
                evidence = ws.reviewed_evidence(article)
            except EditorialError as exc:
                raise UploadError("Current revision requires editorial review") from exc
            if evidence.status != "normal":
                raise UploadError("Current revision requires complete, normal verification")
            metadata = ws.metadata(article_id, expected_revision)
            if metadata is None:
                raise UploadError("Current revision requires editorial metadata")
            try:
                section = section_for(metadata, self.mapping)
            except EditorialError as exc:
                raise UploadError("Category mapping required") from exc
            if not all(isinstance(v, str) and v.strip() for v in
                       (article.title, article.lead, article.body, article.summary)):
                raise UploadError("All draft text fields are required")
            # Internal contract only. An authorized CMS adapter must map these fields
            # (and safely render plain text to HTML) using an agreed external schema.
            # The lead is not assumed to be the CMS subtitle.
            payload = {
                "title": article.title, "lead": article.lead, "body": article.body,
                "summary": article.summary, "sectionId": section,
                "tags": list(metadata.tags), "status": "draft", "origin": "auto",
                "thumbnail": metadata.thumbnail.url if metadata.thumbnail else None,
                # Internal traceability, not confirmed external CMS fields.
                "sources": [asdict(source) for source in evidence.sources],
                "thumbnail_evidence": asdict(metadata.thumbnail) if metadata.thumbnail else None,
            }
            key = hashlib.sha256(json.dumps([article_id, expected_revision]).encode()).hexdigest()
            digest = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
            # Reserve before calling the transport. A crash/ambiguous response leaves
            # the reservation blocked; it must be reconciled, never blindly resent.
            with closing(ws.connect()) as db, db:
                db.execute("BEGIN IMMEDIATE")
                previous = db.execute(
                    "SELECT * FROM draft_receipts WHERE article_id=? AND revision=?",
                    (article_id, expected_revision)).fetchone()
                if previous:
                    if previous["payload_hash"] != digest:
                        raise UploadError("Approved payload differs from recorded attempt")
                    if previous["state"] == "succeeded":
                        return DraftReceipt(previous["cms_article_id"], simulated=bool(previous["simulated"]))
                    if previous["state"] != "released":
                        raise UploadError("Prior attempt requires reconciliation; no automatic retry")
                    # A person confirmed nothing was created: retry with the same key.
                    db.execute("""UPDATE draft_receipts SET state='reserved', attempted_at=?,
                        finished_at=NULL, error_type=NULL WHERE article_id=? AND revision=?""",
                        (utc_now(), article_id, expected_revision))
                else:
                    db.execute("""INSERT INTO draft_receipts
                        (article_id, revision, idempotency_key, payload_hash, state, attempted_at)
                        VALUES (?, ?, ?, ?, 'reserved', ?)""",
                        (article_id, expected_revision, key, digest, utc_now()))
            ref = f"revision:{expected_revision}"
            ws.audit.record(article_id, "upload_attempt", actor_id=actor, outcome="pending", evidence_ref=ref)
            try:
                reply = self.transport.create_draft(payload, idempotency_key=key)
                if (not isinstance(reply, DraftReceipt) or reply.status != "draft"
                        or not isinstance(reply.cms_article_id, str)
                        or not reply.cms_article_id.strip() or len(reply.cms_article_id) > 200
                        or type(reply.simulated) is not bool):
                    raise TransportError("response")
            except Exception as exc:
                code = exc.code if isinstance(exc, TransportError) else "unknown"
                if code not in ("authentication", "request", "response", "unknown"):
                    code = "unknown"
                definite = isinstance(exc, TransportError) and exc.rejected is True
                state = "failed" if definite and code in ("authentication", "request") else "uncertain"
                with closing(ws.connect()) as db, db:
                    db.execute("""UPDATE draft_receipts SET state=?, finished_at=?, error_type=?
                        WHERE article_id=? AND revision=?""",
                        (state, utc_now(), code, article_id, expected_revision))
                ws.audit.record(article_id, "upload_failed", actor_id=actor, outcome="failure",
                                error_type=code, error_message="Draft handoff failed",
                                evidence_ref=ref)
                raise UploadError(f"Draft handoff failed ({code}); reconciliation required") from None
            with closing(ws.connect()) as db, db:
                db.execute("""UPDATE draft_receipts SET state='succeeded', cms_article_id=?,
                    simulated=?, finished_at=? WHERE article_id=? AND revision=?""",
                    (reply.cms_article_id, int(reply.simulated), utc_now(), article_id, expected_revision))
            ws.audit.record(article_id, "upload_succeeded", actor_id=actor, evidence_ref=ref)
            return reply


    def receipt(self, article_id: str) -> dict | None:
        """Latest recorded attempt for an article, in any state."""
        with closing(self.workspace.connect()) as db:
            row = db.execute("""SELECT * FROM draft_receipts WHERE article_id=?
                ORDER BY revision DESC LIMIT 1""", (article_id,)).fetchone()
        return dict(row) if row else None

    def reconcile(self, article_id: str, revision: int, *, actor: str, role: str,
                  existing: DraftReceipt | None):
        """Record what a person found in the CMS after an unsuccessful attempt.

        ``existing`` is the draft they found, or None when they confirmed that no
        draft was created; only then may the same revision be sent again.
        """
        ws = self.workspace
        with ws.lock:
            if not actor or role != "approver":
                raise UploadError("Approver permission required")
            if existing is not None and (
                    not isinstance(existing.cms_article_id, str)
                    or not existing.cms_article_id.strip() or len(existing.cms_article_id) > 200
                    or existing.status != "draft"):
                raise UploadError("CMS draft identifier required")
            with closing(ws.connect()) as db, db:
                db.execute("BEGIN IMMEDIATE")
                row = db.execute("SELECT state FROM draft_receipts WHERE article_id=? AND revision=?",
                                 (article_id, revision)).fetchone()
                if row is None or row["state"] not in ("failed", "uncertain", "reserved"):
                    raise UploadError("No unresolved attempt to reconcile")
                if existing is None:
                    db.execute("""UPDATE draft_receipts SET state='released', finished_at=?
                        WHERE article_id=? AND revision=?""", (utc_now(), article_id, revision))
                else:
                    db.execute("""UPDATE draft_receipts SET state='succeeded', cms_article_id=?,
                        simulated=?, finished_at=?, error_type=NULL
                        WHERE article_id=? AND revision=?""",
                        (existing.cms_article_id.strip(), int(existing.simulated), utc_now(),
                         article_id, revision))
            ws.audit.record(article_id, "upload_reconciled", actor_id=actor,
                            evidence_ref=f"revision:{revision}")
