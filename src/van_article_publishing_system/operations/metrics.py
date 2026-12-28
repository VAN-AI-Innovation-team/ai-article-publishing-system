"""Issue #15: internal workflow metrics and separately observed CMS traffic."""
from __future__ import annotations

import json
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime
from typing import Mapping

from van_article_publishing_system.editorial.review_query import EditorialError, timestamp
from van_article_publishing_system.editorial.workspace import Workspace


@dataclass(frozen=True)
class TrafficSnapshot:
    observed_at: str
    views: int | None = None
    referrals: Mapping[str, int] | None = None
    published: bool | None = None

    def __post_init__(self):
        if not timestamp(self.observed_at):
            raise EditorialError("Observation requires a timezone-aware timestamp")
        if self.views is not None and (type(self.views) is not int or self.views < 0):
            raise EditorialError("Invalid view count")
        if self.published is not None and type(self.published) is not bool:
            raise EditorialError("Invalid publication status")
        if self.referrals is not None and any(
            not isinstance(k, str) or not k.strip() or type(v) is not int or v < 0
            for k, v in self.referrals.items()
        ):
            raise EditorialError("Invalid referral counts")


class Metrics:
    def __init__(self, workspace: Workspace):
        self.workspace = workspace
        with closing(workspace.connect()) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS cms_traffic (
                cms_article_id TEXT NOT NULL, observed_at TEXT NOT NULL,
                data TEXT NOT NULL, PRIMARY KEY(cms_article_id, observed_at)
            )""")

    def record_traffic(self, cms_article_id: str, snapshot: TrafficSnapshot):
        """Only an authorized caller may supply a real observation. No fetching."""
        ws = self.workspace
        with ws.lock, closing(ws.connect()) as db, db:
            if not self._has_receipts(db) or not db.execute(
                """SELECT 1 FROM draft_receipts WHERE cms_article_id=?
                   AND state='succeeded' AND simulated=0""", (cms_article_id,)
            ).fetchone():
                raise EditorialError("No real CMS receipt for traffic observation")
            db.execute("INSERT INTO cms_traffic VALUES (?, ?, ?)", (
                cms_article_id, snapshot.observed_at, json.dumps({
                    "views": snapshot.views, "referrals": snapshot.referrals,
                    "published": snapshot.published,
                })))

    @staticmethod
    def _has_receipts(db):
        return bool(db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='draft_receipts'"
        ).fetchone())

    def checks(self, article_id: str) -> list[dict]:
        """Every completed check, with how the number of wrong items moved since the one before.

        Numbers, not sentences, are compared: a reworded sentence that is still wrong is
        not counted as fixed. One fix and one new mistake in the same save cancel out.
        """
        result, before = [], None
        for check in self.workspace.checks(article_id):
            facts = check["evidence"].facts
            errors = sum(f.effective_status == "error" for f in facts)
            result.append({
                "revision": check["revision"], "checked_at": check["checked_at"], "errors": errors,
                "needs_review": sum(f.effective_status == "needs_review" for f in facts),
                "fixed": max(0, before - errors) if before is not None else 0,
                "added": max(0, errors - before) if before is not None else errors,
                "problems": [{"claim": f.claim, "evidence": f.evidence, "status": f.effective_status}
                             for f in facts if f.effective_status != "normal"],
            })
            before = errors
        return result

    def article(self, article_id: str) -> dict:
        ws = self.workspace
        with ws.lock, closing(ws.connect()) as db:
            intake = db.execute("SELECT created_at FROM editorial_intake WHERE article_id=?",
                                (article_id,)).fetchone()
            if intake is None:
                raise EditorialError("Unknown article")
            history = ws.audit.history(article_id)
            decisions = [e for e in history if e["event_type"] in ("approved", "rejected")]
            edits = sum(e["event_type"] == "edited" for e in history)
            detail = ws.detail(article_id)
            receipts = []
            if self._has_receipts(db):
                receipts = [dict(r) for r in db.execute("""
                    SELECT revision, state, cms_article_id, simulated, attempted_at, finished_at,
                           error_type FROM draft_receipts WHERE article_id=? ORDER BY revision
                """, (article_id,))]
            for receipt in receipts:
                receipt["uploaded_at"] = receipt["finished_at"] if receipt["state"] == "succeeded" else None
                if receipt["simulated"] is not None:
                    receipt["simulated"] = bool(receipt["simulated"])
                # Missing or simulated metrics are deliberately not counted as zero.
                receipt.update(views=None, referrals=None, published=None, observed_at=None)
                if receipt["state"] == "succeeded" and not receipt["simulated"]:
                    rows = db.execute("SELECT observed_at, data FROM cms_traffic WHERE cms_article_id=?",
                                      (receipt["cms_article_id"],)).fetchall()
                    if rows:
                        row = max(rows, key=lambda r: datetime.fromisoformat(r[0]))
                        receipt.update(json.loads(row[1]), observed_at=row[0])
            current_decisions = [e for e in decisions if
                                 e["evidence_ref"] == f"revision:{detail['article'].revision}"]
            checks = self.checks(article_id)
            for check in checks:
                del check["problems"]  # metrics carry numbers only
            return {
                "article_id": article_id, "created_at": intake[0],
                "status": detail["article"].status,
                "revision": detail["article"].revision,
                "review_completed_at": current_decisions[-1]["occurred_at"] if current_decisions else None,
                "approvals": sum(e["event_type"] == "approved" for e in decisions),
                "rejections": sum(e["event_type"] == "rejected" for e in decisions),
                "edits": edits,
                "verification_errors": sum(s == "error" for s in detail["fact_statuses"]),
                # These stay None when nothing was checked: unknown is not zero.
                "first_draft_errors": checks[0]["errors"] if checks and checks[0]["revision"] == 1 else None,
                "errors_found": sum(c["added"] for c in checks) if checks else None,
                "errors_fixed": sum(c["fixed"] for c in checks) if checks else None,
                "errors_remaining": (sum(s == "error" for s in detail["fact_statuses"])
                                     if detail["facts"] else None),
                "checks": checks,
                "verification_needs_review": detail["verification_status"] != "normal",
                "receipts": receipts,
            }

    def aggregate(self) -> dict:
        with self.workspace.lock:
            articles = [self.article(a) for a in self.workspace.ids()]
            n = len(articles)
            approvals = sum(a["approvals"] for a in articles)
            rejections = sum(a["rejections"] for a in articles)
            receipts = [r for a in articles for r in a["receipts"]]

            def known(values):
                """Sum of what was observed, or None when nothing was."""
                values = [v for v in values if v is not None]
                return sum(values) if values else None
            first = [a["first_draft_errors"] for a in articles if a["first_draft_errors"] is not None]
            # Decision-event ratios, not current-state ratios; edits are per article.
            return {
                "articles": n,
                "edited_articles": sum(a["edits"] > 0 for a in articles),
                "edit_rate": sum(a["edits"] > 0 for a in articles) / n if n else None,
                "approval_rate": approvals / (approvals + rejections) if approvals + rejections else None,
                "rejection_rate": rejections / (approvals + rejections) if approvals + rejections else None,
                "verification_errors": sum(a["verification_errors"] for a in articles),
                "first_drafts_checked": len(first),
                "first_drafts_wrong": sum(n > 0 for n in first) if first else None,
                "errors_found": known(a["errors_found"] for a in articles),
                "errors_fixed": known(a["errors_fixed"] for a in articles),
                "errors_remaining": known(a["errors_remaining"] for a in articles),
                "unchecked_articles": sum(a["errors_remaining"] is None for a in articles),
                "verification_pending_articles": sum(a["verification_needs_review"] for a in articles),
                "real_drafts_uploaded": sum(r["state"] == "succeeded" and r["simulated"] is False for r in receipts),
                "mock_drafts_uploaded": sum(r["state"] == "succeeded" and r["simulated"] is True for r in receipts),
                "confirmed_publications": known(r["published"] for r in receipts),
                "views": known(r["views"] for r in receipts),
            }
