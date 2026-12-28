# Issue #14 — durable operations log (reference implementation)

SQLite-backed event history, upload error classification, and a mock notification outbox. No external dependencies.

Run: `python -m pytest tests/unit/test_operations.py -v` from the repository root.

## Integration notes
- This module is integrated into the operations package. It does not yet hook into Issue #11's `ReviewService` or The Sheerit CMS.
- The Issue #11 service still uses in-memory state and caller-supplied roles; a trusted authentication layer and transactional persistence are prerequisites to production deployment.
- Never log raw HTTP headers, request bodies, access tokens, or unsanitized exception strings. Use controlled error codes and safe messages. The basic secret-string filter is defense in depth, not a comprehensive secret detector.
- Use a production outbox dispatcher for real notifications; this prototype only creates pending events and supports acknowledging delivery.
- `operations/alerts.py` reads `config/alerts.yaml` (sample values), and `AlertWatcher` checks long waits at start-up and at each interval. Only the local mock channel exists. Alerts hold an article ID and `revision:N`, never article text; the demo resolves that reference to an evidence page.
- Alert thresholds and channels, CMS API fields, and sensitive-article classification criteria require stakeholder confirmation.
- The dev branch provides RSS normalization in `processing/normalization.py`.
