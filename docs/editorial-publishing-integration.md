# Editorial review and draft handoff — local reference integration

Scope: #10, #12, #13, #14, #15; existing #11 is injected without changing its
implementation. This is Python integration logic, not a deployed CMS integration or
editorial UI. The mock example below sends no network requests. The separate
[opt-in HTTPS draft client](thesheerit-integration.md) has no production configuration.

| Issue | Reference implementation |
| --- | --- |
| #10 | `editorial/review_query.py`, `editorial/workspace.py`: review queue, detail, evidence, source identity and revision-bound verification |
| #12 | `publishing/draft_upload.py`: approved current revision only; local mock, durable attempt/receipt, draft status, classified failures, duplicate guard |
| #13 | `publishing/metadata.py`, workspace: revision-bound metadata, explicit section map, normalized tags, thumbnail provenance |
| #14 | Existing `operations/audit.py`: reused for review actions and upload outcomes; existing sensitive-alert and pending outbox support remains available |
| #15 | `operations/metrics.py`: review and edit history, verification errors, revision-linked draft receipts, separate observed publication/traffic |

## Running locally

From the repository root after installing the existing project and dev dependencies:

```powershell
python -m pytest tests/unit/test_editorial_publishing.py -v
python -m pytest -q
```

The new tests use unittest and run under pytest. No new dependencies are required.
Only use a temporary database file for this example. Do not commit runtime databases.

```python
from tempfile import TemporaryDirectory
from pathlib import Path

from issue11_editorial_review.editorial_review.service import Article, ReviewService
from van_article_publishing_system.editorial.review_query import Evidence, FactCard, Source
from van_article_publishing_system.editorial.workspace import Workspace
from van_article_publishing_system.publishing.metadata import Metadata
from van_article_publishing_system.publishing.draft_upload import DraftUploader, MockDraftTransport
from van_article_publishing_system.operations.metrics import Metrics

with TemporaryDirectory() as directory:
    ws = Workspace(ReviewService(), Path(directory) / "demo.sqlite")
    url = "https://example.invalid/source"
    report = Evidence(
        1,
        (Source("Example", url, "2026-01-01T00:00:00+00:00"),),
        (FactCard("Example claim", url, "Example evidence", "normal"),),
    )
    ws.submit(Article("demo", "Title", "Lead", "Body", "Summary"), evidence=report)
    ws.set_metadata("demo", 1, Metadata("fixture", ("example",)),
                    actor="demo-editor", role="editor")
    assert ws.pending()
    assert ws.detail("demo")["verification_status"] == "normal"
    ws.decide("demo", "demo-approver", "approver", 1, "approve")
    # 99 is a synthetic test section, NOT an actual CMS section ID.
    uploader = DraftUploader(ws, MockDraftTransport(), {"fixture": 99})
    receipt = uploader.upload("demo", 1, actor="demo-approver", role="approver")
    assert receipt.simulated and receipt.status == "draft"
    print(Metrics(ws).article("demo"))
```

## Internal data contract and safety decisions

- Upstream generator/verification adapter still requires team agreement. It must
  supply real source name, URL, timezone-aware original publication time and fact
  cards with source-linked evidence. Missing or unmatched evidence is not normal.
  These checks validate structure and reported statuses, not the truth of claims.
- Evidence and metadata are bound to one article revision. Editing article text
  invalidates the approval and requires evidence/metadata for the new revision.
  Set them before approval. The local editor desk starts a new revision for a
  metadata-only edit after approval. Its approval token also covers the normalized
  metadata, rights confirmation and projected mock fields.
- For safety the draft gate also requires complete normal verification. A human
  approval with unresolved verification does not override this gate. Any override
  and sensitive-article rules need explicit policy agreement with editorial staff.
- Only synthetic category mappings are available. Tags strip one leading hash, de-duplicate case-insensitively, enforce a
  provisional max of 20 and reject invalid separators. Thumbnail URL, caption,
  credit, alt, image source and rights note are separate. An image needs explicit
  rights confirmation in the desk. A URL alone never confirms usage rights.
- The draft payload is internal: title, lead, body, summary, sectionId, tags,
  origin, draft status, optional thumbnail (URL, caption, credit, alt) and article
  sources. Image provenance and review notes stay local. It is NOT an
  external CMS API schema. Do not assume lead equals subtitle or that a CMS
  accepts a summary or source field. An agreed adapter must safely render body
  text as HTML, map only supported fields and retain unmapped evidence locally.
- One reservation per article ID and approved revision is persisted before the
  transport call. Repeated successful requests return the stored receipt; changed
  payloads or previous unsuccessful/uncertain attempts are blocked. No automatic
  retry, public publish, direct database modification, auth bypass or guessed
  endpoint. Reconciliation and whether newer revisions update an existing CMS draft
  or create a new one require stakeholder agreement.
- Audit logs contain controlled error classes rather than raw exception text,
  credentials or article text. Outbox events are local; no notifications are sent.
  Intake evidence and metadata are separate local records and may be sensitive.
- Metrics use locally recorded intake/review/attempt/receipt times, current
  verification errors, every completed check per revision (`verification_history`), and revision-linked CMS identifiers. Edit rate = articles
  edited at least once / registered articles. Approval/rejection rates use decision
  events (including repeated reviews). A missing denominator yields null. Traffic
  snapshots are explicitly supplied by an authorized adapter, never estimated.
  Missing data is null, not zero; mock receipts cannot receive real traffic.
  A successful draft receipt is not proof of public publication.

## Remaining production integration requirements

- The existing #11 review service is an in-memory reference with caller-supplied
  roles; this patch does not migrate or replace it. The Workspace serializes
  operations only in one process through one instance. All callers must use that
  instance rather than directly mutate the injected service. Do not deploy with
  this approval/auth model. A restart loses article/review state even though
  metadata, receipts and audit logs persist.
- Team-approved persistent article repository, trusted authentication/roles and
  transactional state, evidence, audit and reservation writes are required.
  SQLite persistence of individual records is not a distributed transaction.
  Multi-process review/approval, crash reconciliation, idempotency across the
  actual CMS and exact delivery guarantees require production design.
- The CMS owner must agree on a machine-to-machine authenticated draft endpoint,
  field/section mapping, image handling, idempotency and read-only analytics
  access. Existing web editor actions are not assumed to be public integration
  APIs. No private CMS implementation is included.
- The optional HTTPS client is tested with synthetic fixtures. The actual CMS
  contract, test server, Newsdesk changes and live traffic integration remain open.
