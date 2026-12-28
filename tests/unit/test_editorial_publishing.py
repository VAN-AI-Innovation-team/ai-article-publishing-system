"""Reference integration tests use the existing standalone Issue #11 service."""
import tempfile
import unittest
from pathlib import Path

from issue11_editorial_review.editorial_review.service import Article, ReviewService, ReviewError
from van_article_publishing_system.editorial.review_query import (
    EditorialError, Evidence, FactCard, Source,
)
from van_article_publishing_system.editorial.workspace import Workspace
from van_article_publishing_system.operations.metrics import Metrics, TrafficSnapshot
from van_article_publishing_system.publishing.draft_upload import (
    DraftReceipt, DraftUploader, MockDraftTransport, TransportError, UploadError,
)
from van_article_publishing_system.publishing.metadata import Metadata, Thumbnail

URL = "https://example.invalid/source"
AT = "2026-01-01T10:00:00+00:00"


def evidence(revision=1, status="normal"):
    return Evidence(revision, (Source("Source", URL, AT),),
                    (FactCard("Claim", URL, "Evidence", status),))


class IntegrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "workflow.sqlite"
        self.review = ReviewService()
        self.ws = Workspace(self.review, self.path)
        self.transport = MockDraftTransport()
        self.uploader = DraftUploader(self.ws, self.transport, {"test": 99})
        self.metrics = Metrics(self.ws)

    def tearDown(self):
        self.tmp.cleanup()

    def submit(self, article_id="a", report=None):
        self.ws.submit(Article(article_id, "Title", "Lead", "Body", "Summary"),
                       evidence=report)

    def ready(self, article_id="a"):
        self.submit(article_id, evidence())
        self.ws.set_metadata(article_id, 1, Metadata("test", ("#Tag", "tag")),
                             actor="editor", role="editor")
        self.ws.decide(article_id, "chief", "approver", 1, "approve")

    def upload(self, article_id="a", revision=1):
        return self.uploader.upload(article_id, revision, actor="chief", role="approver")

    def test_pending_detail_and_missing_evidence(self):
        self.submit("a")
        self.submit("b", evidence())
        self.assertEqual([a.id for a in self.ws.pending()], ["a", "b"])
        self.assertEqual(self.ws.detail("a")["verification_status"], "needs_review")
        self.assertEqual(self.ws.detail("b")["sources"][0].url, URL)
        self.assertEqual(self.ws.detail("b")["verification_status"], "normal")
        self.ws.decide("b", "chief", "approver", 1, "reject", "Reason")
        self.assertEqual([a.id for a in self.ws.pending()], ["a"])

    def test_fact_status_incomplete_source_unmatched_evidence(self):
        source = Source("Source", URL, None)
        self.assertEqual(Evidence(1, (source,), evidence().facts).status, "needs_review")
        self.assertEqual(evidence(status="error").status, "error")
        wrong = FactCard("claim", "https://other.invalid", "evidence", "normal")
        self.assertEqual(Evidence(1, evidence().sources, (wrong,)).status, "needs_review")
        self.assertEqual(FactCard("claim", URL, "", "normal").effective_status, "needs_review")
        with self.assertRaises(EditorialError):
            FactCard("claim", URL, "", "made-up")

    def test_permissions_and_metadata_freeze(self):
        self.submit("a", evidence())
        with self.assertRaises(EditorialError):
            self.ws.set_metadata("a", 1, Metadata("test"), actor="x", role="viewer")
        with self.assertRaises(ReviewError):
            self.ws.decide("a", "editor", "editor", 1, "approve")
        self.ws.set_metadata("a", 1, Metadata("test", ("#News", "news", "Other")),
                             actor="editor", role="editor")
        self.assertEqual(self.ws.metadata("a", 1).tags, ("News", "Other"))
        self.ws.decide("a", "chief", "approver", 1, "approve")
        with self.assertRaises(EditorialError):
            self.ws.set_metadata("a", 1, Metadata("other"), actor="chief", role="approver")
        with self.assertRaises(EditorialError):
            self.ws.set_evidence("a", evidence(), actor="chief", role="approver")
        with self.assertRaises(UploadError):
            self.uploader.upload("a", 1, actor="editor", role="editor")

    def test_invalid_metadata_and_unmapped_category(self):
        with self.assertRaises(EditorialError):
            Metadata("test", ("bad,tag",))
        with self.assertRaises(EditorialError):
            Metadata("test", tuple(str(i) for i in range(21)))
        with self.assertRaises(EditorialError):
            Thumbnail(URL, "", "credit", "alt", "rights")
        self.submit("a", evidence())
        self.ws.set_metadata("a", 1, Metadata("unmapped"), actor="e", role="editor")
        self.ws.decide("a", "chief", "approver", 1, "approve")
        with self.assertRaises(UploadError):
            self.upload()
        self.assertEqual(self.transport.calls, 0)

    def test_success_duplicate_and_audit(self):
        self.ready()
        result = self.upload()
        restarted = DraftUploader(self.ws, self.transport, {"test": 99})
        self.assertEqual(result, restarted.upload("a", 1, actor="chief", role="approver"))
        self.assertEqual(result.status, "draft")
        self.assertTrue(result.simulated)
        self.assertEqual(self.transport.calls, 1)
        self.assertEqual([e["event_type"] for e in self.ws.audit.history("a")],
                         ["review_requested", "approved", "upload_attempt", "upload_succeeded"])
        row = self.metrics.article("a")["receipts"][0]
        self.assertIsNone(row["published"])
        self.assertIsNone(row["views"])
        self.assertIsNotNone(row["uploaded_at"])
        self.assertEqual(self.metrics.aggregate()["mock_drafts_uploaded"], 1)

    def test_revision_invalidates_metadata_and_evidence(self):
        self.ready()
        self.ws.edit("a", "editor", "editor", 1, title="New")
        self.assertIsNone(self.ws.metadata("a", 2))
        self.assertEqual(self.ws.detail("a")["verification_status"], "needs_review")
        self.assertIsNone(self.metrics.article("a")["review_completed_at"])
        with self.assertRaises(UploadError):
            self.upload()
        with self.assertRaises(EditorialError):
            self.ws.set_evidence("a", evidence(1), actor="e", role="editor")
        self.ws.set_evidence("a", evidence(2), actor="e", role="editor")
        self.ws.set_metadata("a", 2, Metadata("test"), actor="e", role="editor")
        self.ws.decide("a", "chief", "approver", 2, "approve")
        self.assertTrue(self.upload(revision=2).simulated)

    def test_unapproved_and_unverified_are_blocked(self):
        self.submit("a", evidence(status="error"))
        self.ws.set_metadata("a", 1, Metadata("test"), actor="e", role="editor")
        with self.assertRaises(UploadError):
            self.upload()
        self.ws.decide("a", "chief", "approver", 1, "approve")
        with self.assertRaises(UploadError):
            self.upload()
        self.assertEqual(self.transport.calls, 0)
        self.assertEqual(self.metrics.article("a")["verification_errors"], 1)

    def test_definite_failure_logs_alert_and_no_retry(self):
        self.ready()
        transport = MockDraftTransport(TransportError("authentication", rejected=True))
        self.uploader = DraftUploader(self.ws, transport, {"test": 99})
        with self.assertRaises(UploadError):
            self.upload()
        with self.assertRaises(UploadError):
            self.upload()
        self.assertEqual(transport.calls, 1)
        self.assertEqual(self.ws.audit.pending_alerts()[0]["error_type"], "authentication")
        self.assertEqual(self.metrics.article("a")["receipts"][0]["state"], "failed")

    def test_unknown_error_does_not_leak_and_is_uncertain(self):
        class Broken:
            def create_draft(self, payload, *, idempotency_key):
                raise RuntimeError("secret credential must not appear")
        self.ready()
        self.uploader = DraftUploader(self.ws, Broken(), {"test": 99})
        with self.assertRaisesRegex(UploadError, "unknown"):
            self.upload()
        self.assertNotIn("secret credential", str(self.ws.audit.history("a")))
        self.assertEqual(self.metrics.article("a")["receipts"][0]["state"], "uncertain")

    def test_invalid_response_is_uncertain(self):
        class Broken:
            def create_draft(self, payload, *, idempotency_key):
                return DraftReceipt("bad", status="published")
        self.ready()
        self.uploader = DraftUploader(self.ws, Broken(), {"test": 99})
        with self.assertRaisesRegex(UploadError, "response"):
            self.upload()
        self.assertEqual(self.metrics.article("a")["receipts"][0]["state"], "uncertain")

    def test_metrics_rates_and_mock_traffic_rejected(self):
        self.assertIsNone(self.metrics.aggregate()["edit_rate"])
        self.ready()
        receipt = self.upload()
        self.submit("b")
        self.ws.edit("b", "e", "editor", 1, title="Changed")
        self.ws.decide("b", "chief", "approver", 2, "reject", "Reason")
        totals = self.metrics.aggregate()
        self.assertEqual(totals["edit_rate"], 0.5)
        self.assertEqual(totals["approval_rate"], 0.5)
        self.assertEqual(totals["rejection_rate"], 0.5)
        with self.assertRaises(EditorialError):
            self.metrics.record_traffic(receipt.cms_article_id, TrafficSnapshot(AT, views=0))

    def test_authorized_adapter_contract_and_traffic(self):
        # Synthetic fixture exercising the future authorized adapter contract.
        # This does not access a real CMS.
        class Fixture:
            def create_draft(self, payload, *, idempotency_key):
                assert payload["status"] == "draft"
                assert payload["sectionId"] == 99
                assert payload["sources"][0]["url"] == URL
                return DraftReceipt("fixture-123", simulated=False)
        self.ready()
        self.uploader = DraftUploader(self.ws, Fixture(), {"test": 99})
        receipt = self.upload()
        self.metrics.record_traffic(receipt.cms_article_id,
                                    TrafficSnapshot(AT, views=0, referrals={"direct": 0}, published=False))
        row = self.metrics.article("a")["receipts"][0]
        self.assertEqual(row["views"], 0)
        self.assertFalse(row["published"])
        self.metrics.record_traffic(receipt.cms_article_id,
                                    TrafficSnapshot("2026-01-02T10:00:00+00:00", views=12, published=True))
        self.assertEqual(self.metrics.article("a")["receipts"][0]["views"], 12)
        self.assertEqual(self.metrics.aggregate()["confirmed_publications"], 1)


if __name__ == "__main__":
    unittest.main()
