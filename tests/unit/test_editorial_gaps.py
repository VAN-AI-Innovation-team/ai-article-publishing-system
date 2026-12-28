"""Gaps filled for #12 and #14: reconciliation, failure list, alerts, saved review state."""
import threading
from contextlib import closing
from datetime import datetime, timedelta, timezone

import pytest
import yaml

from issue11_editorial_review.editorial_review.service import Article
from van_article_publishing_system.editorial.persistent_review import SQLiteReviewService
from van_article_publishing_system.editorial.review_query import EditorialError, Evidence, FactCard, Source
from van_article_publishing_system.editorial.workspace import Workspace
from van_article_publishing_system.operations.alerts import (
    AlertConfigError, AlertWatcher, MockNotifier, dispatch_alerts, flag_overdue_reviews,
    load_alert_settings, recent_alerts,
)
from van_article_publishing_system.operations.metrics import Metrics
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


def test_overdue_review_alerts_once_per_wait(ws):
    def at(hours):
        return datetime.now(timezone.utc) + timedelta(hours=hours)
    assert flag_overdue_reviews(ws, 6, now=at(5)) == 0
    assert flag_overdue_reviews(ws, 4, now=at(5)) == 1
    ws.edit("a", "e", "editor", 1, title="고친 제목")  # still the same wait
    assert flag_overdue_reviews(ws, 4, now=at(50)) == 0
    again = Workspace(SQLiteReviewService(ws.db_path), ws.db_path)
    assert flag_overdue_reviews(again, 4, now=at(50)) == 0  # also after a restart
    again.decide("a", "chief", "approver", 2, "reject", "이유")
    assert flag_overdue_reviews(again, 4, now=at(50)) == 0  # nothing is waiting
    again.edit("a", "e", "editor", 2, title="다시 고친 제목")
    assert flag_overdue_reviews(again, 4, now=at(3)) == 0
    assert flag_overdue_reviews(again, 4, now=at(5)) == 1  # a new wait
    alerts, total = recent_alerts(again)
    assert total == 2 and [a["evidence_ref"] for a in alerts] == ["revision:3", "revision:1"]
    assert "제목" not in str(alerts)


def result(revision, *statuses):
    return Evidence(revision, (Source("S", URL, "2026-01-01T00:00:00+00:00"),),
                    tuple(FactCard(f"문장 {i}", URL, "근거", s) for i, s in enumerate(statuses)))


def test_error_history_survives_edits_clearing_and_restart(ws):
    ws.submit(Article("b", "T", "L", "B", "S"), evidence=result(1, "error", "error", "needs_review"))
    ws.submit(Article("c", "T", "L", "B", "S"))  # never checked
    ws.edit("b", "e", "editor", 1, title="v2")
    ws.set_evidence("b", result(2, "error", "normal"), **WHO)
    ws.set_evidence("b", result(2, "error", "normal"), **WHO)  # checked again, same result
    ws.set_evidence("b", Evidence(2), **WHO)  # cleared: not a result of zero errors
    metrics = Metrics(Workspace(SQLiteReviewService(ws.db_path), ws.db_path))
    b = metrics.article("b")
    assert [(c["revision"], c["errors"], c["needs_review"]) for c in b["checks"]] == [(1, 2, 1), (2, 1, 0)]
    assert (b["first_draft_errors"], b["errors_found"], b["errors_fixed"], b["errors_remaining"]) == (2, 2, 1, None)
    assert "문장" not in str(b)
    ws.set_evidence("b", result(2, "normal"), **WHO)
    b, c = metrics.article("b"), metrics.article("c")
    assert (b["errors_found"], b["errors_fixed"], b["errors_remaining"]) == (2, 2, 0)
    assert c["first_draft_errors"] is c["errors_found"] is c["errors_remaining"] is None
    total = metrics.aggregate()
    assert (total["first_drafts_wrong"], total["first_drafts_checked"], total["unchecked_articles"]) == (1, 2, 1)
    assert (total["errors_found"], total["errors_fixed"], total["errors_remaining"]) == (2, 2, 0)
    assert total["confirmed_publications"] is None and total["views"] is None


def test_older_database_gains_history_without_losing_anything(ws):
    ws.submit(Article("b", "T", "L", "B", "S"), evidence=result(1, "error"))
    ws.edit("b", "e", "editor", 1, title="v2")
    ws.set_evidence("b", result(2, "normal"), **WHO)
    with closing(ws.connect()) as db, db:  # what the previous program version left behind
        db.execute("DROP TABLE verification_history")
        db.execute("INSERT INTO editorial_evidence VALUES ('b', 9, 'broken')")
        before = [tuple(r) for r in db.execute("SELECT * FROM editorial_evidence ORDER BY 1, 2")]
    for _ in range(2):  # opening twice adds nothing twice
        ws = Workspace(SQLiteReviewService(ws.db_path), ws.db_path)
    assert [(c["revision"], c["checked_at"], c["evidence"].status) for c in ws.checks("b")] == [
        (1, None, "error"), (2, None, "normal")]
    assert Metrics(ws).article("b")["errors_fixed"] == 1
    with closing(ws.connect()) as db:
        assert before == [tuple(r) for r in db.execute("SELECT * FROM editorial_evidence ORDER BY 1, 2")]


GOOD = {"channel": "mock", "review_wait_hours": 24, "check_every_minutes": 5, "confirmed": False}


def test_shipped_alert_settings_are_marked_as_samples():
    settings = load_alert_settings("config/alerts.yaml")
    assert settings.channel == "mock" and settings.confirmed is False


@pytest.mark.parametrize("change", [
    {"channel": "slack"}, {"channel": None}, {"channel": ["mock"]}, {"review_wait_hours": 0},
    {"review_wait_hours": True}, {"review_wait_hours": "24"}, {"review_wait_hours": float("nan")},
    {"review_wait_hours": float("inf")}, {"review_wait_hours": 10**9}, {"check_every_minutes": -1},
    {"confirmed": "false"}, {"review_wait_hour": 3},
])
def test_wrong_alert_settings_are_refused(tmp_path, change):
    path = tmp_path / "alerts.yaml"
    path.write_text(yaml.safe_dump(GOOD | change), encoding="utf-8")
    with pytest.raises(AlertConfigError):
        load_alert_settings(path)


@pytest.mark.parametrize("text", ["", "[", "channel: mock"])
def test_incomplete_alert_settings_are_refused(tmp_path, text):
    path = tmp_path / "alerts.yaml"
    with pytest.raises(AlertConfigError):
        load_alert_settings(path)
    path.write_text(text, encoding="utf-8")
    with pytest.raises(AlertConfigError):
        load_alert_settings(path)


def test_watcher_continues_after_a_failed_check(capsys):
    done, calls = threading.Event(), []

    def check():
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("민감한 내용")
        done.set()
    watcher = AlertWatcher(check, 0.0001)
    watcher.start()
    assert done.wait(5)
    watcher.stop()
    assert not watcher._thread.is_alive()
    assert "RuntimeError" in (out := capsys.readouterr().out) and "민감한 내용" not in out
