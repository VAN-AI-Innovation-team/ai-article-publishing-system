"""Gaps filled for #12 and #14: reconciliation, failure list, alerts, saved review state."""
from datetime import datetime, timedelta, timezone

import pytest

from issue11_editorial_review.editorial_review.service import Article
from van_article_publishing_system.editorial.persistent_review import SQLiteReviewService
from van_article_publishing_system.editorial.review_query import EditorialError, Evidence, FactCard, Source
from van_article_publishing_system.editorial.workspace import Workspace
from van_article_publishing_system.operations.alerts import MockNotifier, dispatch_alerts, flag_overdue_reviews
from van_article_publishing_system.publishing.draft_upload import (
    DraftReceipt, DraftUploader, MockDraftTransport, TransportError, UploadError,
)
from van_article_publishing_system.publishing.metadata import Metadata

URL = "https://example.invalid/a"
WHO = {"actor": "chief", "role": "approver"}


@pytest.fixture
def ws(tmp_path):
    path = tmp_path / "w.sqlite"
    ws = Workspace(SQLiteReviewService(path), path)
    ws.submit(Article("a", "T", "L", "B", "S"), evidence=Evidence(
        1, (Source("S", URL, "2026-01-01T00:00:00+00:00"),), (FactCard("c", URL, "e", "normal"),)))
    ws.set_metadata("a", 1, Metadata("test"), **WHO)
    return ws


def failed_upload(ws):
    ws.decide("a", "chief", "approver", 1, "approve")
    transport = MockDraftTransport(TransportError("response"))
    uploader = DraftUploader(ws, transport, {"test": 99})
    with pytest.raises(UploadError):
        uploader.upload("a", 1, **WHO)
    return uploader, transport


def test_retry_only_after_a_person_confirms_nothing_was_created(ws):
    uploader, transport = failed_upload(ws)
    key = uploader.receipt("a")["idempotency_key"]
    with pytest.raises(UploadError):
        uploader.upload("a", 1, **WHO)
    with pytest.raises(UploadError):
        uploader.reconcile("a", 1, actor="e", role="editor", existing=None)
    uploader.reconcile("a", 1, **WHO, existing=None)
    transport.failure = None
    assert uploader.upload("a", 1, **WHO).status == "draft"
    assert uploader.receipt("a")["idempotency_key"] == key
    with pytest.raises(UploadError):  # a finished upload cannot be reopened
        uploader.reconcile("a", 1, **WHO, existing=None)


def test_reconcile_with_existing_draft_never_sends_again(ws):
    uploader, transport = failed_upload(ws)
    uploader.reconcile("a", 1, **WHO, existing=DraftReceipt("found-1"))
    assert uploader.upload("a", 1, **WHO).cms_article_id == "found-1"
    assert transport.calls == 1


def test_review_state_and_reason_survive_restart(ws):
    ws.edit("a", "e", "editor", 1, title="새 제목")
    ws.decide("a", "chief", "approver", 2, "reject", "이유")
    again = SQLiteReviewService(ws.db_path)
    assert again.get("a") == ws.review.get("a")
    assert again.history("a") == ws.review.history("a")


def test_failures_and_alert_delivery(ws):
    failed_upload(ws)
    assert [f["article_id"] for f in ws.audit.failures()] == ["a"]
    ws.flag_sensitive("a", actor="e", role="editor")
    with pytest.raises(EditorialError):
        ws.flag_sensitive("a", actor="e", role="viewer")

    class Down:
        def notify(self, alert):
            raise OSError
    assert dispatch_alerts(ws.audit, Down()) == 0
    notifier = MockNotifier()
    assert dispatch_alerts(ws.audit, notifier) == 2
    assert notifier.delivered[1]["evidence_ref"] == "revision:1"
    assert dispatch_alerts(ws.audit, notifier) == 0


def test_overdue_review_alerts_once_per_revision(ws):
    later = datetime.now(timezone.utc) + timedelta(hours=5)
    assert flag_overdue_reviews(ws, 6, now=later) == 0
    assert flag_overdue_reviews(ws, 4, now=later) == 1
    assert flag_overdue_reviews(ws, 4, now=later) == 0
