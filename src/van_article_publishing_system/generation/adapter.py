"""Boundary with collection (input) and editorial review (output).

Input: any object with the ``NormalizedFeedItem`` attributes, plus the source name
and full text when a collector supplies them. Output: article fields and the
``editorial.review_query.Evidence`` that ``Workspace.submit`` accepts.
"""
from __future__ import annotations

from datetime import datetime
from email.utils import parsedate_to_datetime
import hashlib
import re
import unicodedata

from ..verification.models import Claim, Draft, Report, SourceDocument

_HIDDEN = re.compile(r"[\u200b-\u200f\u202a-\u202e\u2060-\u2069\ufeff\x00-\x08\x0b-\x1f\x7f]")


def _clean(value) -> str:
    # NFC matters: macOS tools can emit decomposed Hangul, which no rule would match.
    text = unicodedata.normalize("NFC", value if isinstance(value, str) else "")
    return _HIDDEN.sub("", text.replace("\r\n", "\n").replace("\t", " ").replace("\u00a0", " ")).strip()


def parse_time(value) -> str | None:
    """ISO 8601 with offset, or None. A missing time zone is never guessed."""
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value.strip())
        except ValueError:
            try:
                value = parsedate_to_datetime(value.strip())
            except (TypeError, ValueError, IndexError):
                return None
    if isinstance(value, datetime) and value.utcoffset() is not None:
        return value.isoformat()
    return None


def document_from_item(item, *, source_name: str = "", source_type: str | None = None,
                       full_text: str | None = None) -> SourceDocument:
    """Build a document from a collected item (attributes or mapping)."""
    def get(*names):
        for name in names:
            value = item.get(name) if isinstance(item, dict) else getattr(item, name, None)
            if value:
                return value
        return ""

    title, url = _clean(get("title")), _clean(get("original_url", "url", "link"))
    body = _clean(full_text or get("full_text", "body_text", "body", "content"))
    name = _clean(source_name or get("source_name"))
    published = parse_time(get("published_at", "published"))
    warnings = []
    if not name:
        warnings.append("출처 이름이 없습니다.")
    if published is None:
        warnings.append("원문 게재 시각이 없거나 시간대가 없습니다.")
    if not body:
        warnings.append("원문 전문이 없습니다." + (" 요약문만 수집되었습니다." if get("summary") else ""))
    source_id = _clean(get("source_id"))
    item_id = _clean(get("item_id", "id")) or hashlib.sha256(
        f"{source_id}\n{_clean(get('guid')) or url}".encode()).hexdigest()[:16]
    return SourceDocument(item_id, source_id, name, url, published, title, body,
                          source_type or get("source_type") or None, tuple(warnings))


def article_fields(draft: Draft | None) -> dict[str, str]:
    """Keyword arguments for the review service's ``Article`` (besides ``id``)."""
    return {f: draft.text(f) if draft else "" for f in ("title", "lead", "body", "summary")}


def evidence(document: SourceDocument, draft: Draft | None, report: Report, *, revision: int = 1):
    """One FactCard per generated sentence, plus one per document-level warning.

    Warnings are written into the evidence text because the review contract has no
    separate field for them. Needs PR #30 (``editorial.review_query``).
    """
    from ..editorial.review_query import Evidence, FactCard, Source

    source = Source(document.source_name, document.url, document.published_at)
    cards = [FactCard(f"[검증 경고] {f.message}", document.url, f.evidence or f.message,
                      f.severity)
             for f in report.findings if f.claim is None and f.severity != "info"]
    for index, claim in enumerate(draft.claims if draft else ()):
        cards.append(FactCard(claim.text, document.url, _evidence_text(index, claim, report),
                              report.claim_status(index)))
    return Evidence(revision, (source,), tuple(cards))


def _evidence_text(index: int, claim: Claim, report: Report) -> str:
    quoted = " / ".join(s.text for s in claim.spans)
    warnings = "; ".join(f.message for f in report.findings if f.claim == index)
    return quoted + (f" [검증: {warnings}]" if warnings else "")
