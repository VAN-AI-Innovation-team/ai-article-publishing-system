"""Run the AI steps for one article: facts, class, guide, draft, names, checks."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
import hashlib
import json
import logging
from urllib.parse import urlsplit

from ..verification.checks import MAX_CITED_SPANS, verify_draft
from ..verification.config import Lexicon, load_lexicon
from ..verification.expressions import ExpressionRules, check_expressions, load_expressions
from ..verification.extract import is_korean, sentences, unbalanced_quotes
from ..verification.models import FIELDS, Claim, Draft, Finding, Report, SourceDocument
from ..verification.names import NameChange, NameDictionary, load_names
from . import adapter
from .classify import CategoryRules, Classification, classify, load_categories
from .facts import FactSheet, extract_facts
from .providers import (
    REVIEW_FIELDS, DraftProvider, DraftRequest, ExtractiveProvider, OllamaProvider, ProviderError,
    response_object,
)
from .style import Reference, Style, StyleGuide, check_style, load_style_guide

logger = logging.getLogger(__name__)
MAX_OUTPUT_CHARS = 200_000
MAX_SENTENCES = 100
MAX_SENTENCE_CHARS = 1_000


@dataclass(frozen=True, slots=True)
class Settings:
    lexicon: Lexicon
    names: NameDictionary
    expressions: ExpressionRules
    categories: CategoryRules
    styles: StyleGuide

    def review_policy(self) -> dict:
        """Bind checks to the actual rules, even when a version label is reused."""
        rules = [asdict(r) | {"pattern": r.pattern.pattern} for r in self.expressions.rules]
        digest = hashlib.sha256(json.dumps([asdict(e) for e in self.names.entries] + rules,
                                           sort_keys=True).encode()).hexdigest()
        return {"fingerprint": digest, **{
            key: asdict(table.approval) if table.approval else {"mode": "sample"}
            for key, table in (("names", self.names), ("expressions", self.expressions))}}

    def for_source(self, document: SourceDocument):
        try:
            fixture = (urlsplit(document.url).hostname or "").endswith((".test", ".invalid"))
        except ValueError:
            fixture = False
        if fixture:
            return replace(self, names=replace(self.names, demo=True)), ()
        if all(t.approval and t.approval.mode == "editorial" for t in (self.names, self.expressions)):
            return self, ()
        return (replace(self, names=NameDictionary((), False), expressions=ExpressionRules((), False)),
                (Finding("review_rules_missing", "error", "예제 밖에서는 승인된 표기 사전과 표현 규칙이 필요합니다."),))

    @property
    def unconfirmed(self) -> tuple[str, ...]:
        """Config files still holding sample values, not editorial decisions."""
        return tuple(n for n in ("lexicon", "names", "expressions", "categories", "styles")
                     if not getattr(self, n).confirmed)


def load_settings(directory: str | Path = "config/ai_processing", *,
                  references_path: str | Path | None = None,
                  review_rules: str | Path | None = None) -> Settings:
    base = Path(directory)
    categories = load_categories(base / "categories.yaml")
    styles = load_style_guide(base / "styles.yaml", references_path=references_path)
    keys = {key for key, _, _ in categories.categories}
    expected = {f"category:{key}" for key in keys} | {
        f"type:{rule.id}" for rule in categories.types if rule.source_type}
    if keys != styles.category_mix.keys() or not expected <= styles.sections.keys():
        raise ValueError(f"{base}: editorial weights and guide sections must cover classification rules")
    directory = Path(review_rules) if review_rules is not None else base
    names = load_names(directory / "names.yaml")
    expressions = load_expressions(directory / "expressions.yaml")
    if (review_rules is not None and not (names.confirmed and expressions.confirmed)
            or names.confirmed != expressions.confirmed
            or names.confirmed and names.approval.mode != expressions.approval.mode):
        raise ValueError("Both local review files must have approval records in the same mode")
    return Settings(load_lexicon(base / "lexicon.yaml"), names, expressions, categories, styles)


@dataclass(frozen=True, slots=True)
class ProcessingResult:
    document: SourceDocument
    facts: FactSheet
    classification: Classification
    style: Style
    draft: Draft | None
    name_changes: tuple[tuple[str, NameChange], ...]
    report: Report
    provider: str
    unconfirmed_config: tuple[str, ...]
    review: dict[str, list[str]] = field(default_factory=dict)
    review_policy: dict = field(default_factory=dict)

    @property
    def status(self) -> str:
        return self.report.status

    def article_fields(self) -> dict[str, str]:
        return adapter.article_fields(self.draft)

    def evidence(self, revision: int = 1):
        return adapter.evidence(self.document, self.draft, self.report, revision=revision)

    def to_dict(self) -> dict:
        """JSON-ready data for storage and the review screen."""
        document = asdict(self.document)
        document.pop("body")  # the collector owns the full text
        return {
            "status": self.status, "provider": self.provider,
            "unconfirmed_config": list(self.unconfirmed_config),
            "document": document, "article": self.article_fields(),
            "claims": [asdict(c) | {"status": self.report.claim_status(i)}
                       for i, c in enumerate(self.draft.claims if self.draft else ())],
            "findings": [asdict(f) for f in self.report.findings],
            "name_changes": [{"field": f, **asdict(c)} for f, c in self.name_changes],
            "classification": self.classification.to_dict(), "style": self.style.to_dict(),
            "review": self.review, "review_policy": self.review_policy,
            "facts": self.facts.to_dict(),
        }


def parse_output(raw: str, sheet: FactSheet) -> Draft:
    return _parse_response(raw, sheet)[0]


def _parse_response(raw: str, sheet: FactSheet, *, strict: bool = False,
                    references: tuple[Reference, ...] = ()) -> tuple[Draft, dict[str, list[str]]]:
    """Strictly validate provider JSON; anything unexpected raises ProviderError.

    Legacy providers retain unknown ids for the checker. Local models must
    return complete notes and usable citations before we register a draft.
    """
    if not isinstance(raw, str) or len(raw) > MAX_OUTPUT_CHARS:
        raise ProviderError("응답이 문자열이 아니거나 너무 깁니다.")
    try:
        data = json.loads(raw, object_pairs_hook=response_object)
        json.dumps(data, ensure_ascii=False).encode()  # reject unpaired surrogate escapes
    except (ValueError, RecursionError) as exc:
        raise ProviderError("응답이 올바른 JSON이 아닙니다.") from exc
    if not isinstance(data, dict) or set(data) not in (set(FIELDS), {*FIELDS, "review"}):
        raise ProviderError("응답의 항목이 title, lead, body, summary와 다릅니다.")
    if strict and "review" not in data:
        raise ProviderError("내부 검수 메모 항목이 빠졌습니다.")
    # Existing providers return only the article. Never flatten notes into any claim.
    review = data.get("review", {key: [] for key in REVIEW_FIELDS})
    if (not isinstance(review, dict) or set(review) != set(REVIEW_FIELDS)
            or any(not isinstance(rows, list) or len(rows) > MAX_SENTENCES
                   or not all(isinstance(s, str) and s.strip() and len(s) <= MAX_SENTENCE_CHARS for s in rows)
                   for rows in review.values())):
        raise ProviderError("검수 메모의 형식이 다릅니다.")
    spans = {s.id: s.span for s in sheet.sentences if not strict or not s.suspicious}
    claims = []
    for name in FIELDS:
        rows = data[name]
        if not isinstance(rows, list) or not rows or len(rows) > MAX_SENTENCES:
            raise ProviderError(f"{name} 항목이 비어 있거나 형식이 다릅니다.")
        if name == "title" and len(rows) != 1:
            raise ProviderError("제목은 하나여야 합니다.")
        for row in rows:
            if (not isinstance(row, dict) or set(row) != {"text", "sources"}
                    or not isinstance(row["text"], str) or not row["text"].strip()
                    or len(row["text"]) > MAX_SENTENCE_CHARS
                    or not isinstance(row["sources"], list)
                    or not all(isinstance(s, str) for s in row["sources"])):
                raise ProviderError(f"{name} 문장의 형식이 다릅니다.")
            ids = tuple(dict.fromkeys(row["sources"]))
            if strict:
                if not 1 <= len(ids) <= MAX_CITED_SPANS or not all(i in spans for i in ids):
                    raise ProviderError(f"{name} 문장의 원문 근거가 없거나 유효하지 않습니다.")
                if not row["text"].isprintable() or len(sentences(row["text"])) != 1:
                    raise ProviderError(f"{name} 문장을 하나씩 구분해야 합니다.")
            claims.append(Claim(name, row["text"].strip(),
                                tuple(spans[i] for i in ids if i in spans),
                                tuple(i for i in ids if i not in spans)))
    if references:
        # A provider can echo its input in either public or internal fields.
        # Reject the response before persisting it, without quoting the private text.
        returned = [c.text for c in claims] + [s for rows in review.values() for s in rows]
        returned += [sid for c in claims for sid in c.unknown_sources]
        for ref in references:
            if any(ref.note in text for text in returned) or any(ref.id in c.unknown_sources for c in claims):
                raise ProviderError("참고 메모를 응답에 옮기거나 원문 근거로 사용할 수 없습니다.")
    return Draft(tuple(claims)), review


def process(document: SourceDocument, settings: Settings,
            provider: DraftProvider | None = None) -> ProcessingResult:
    """Never raises for bad source text or bad provider output: it needs review."""
    policy = settings.review_policy()
    settings, unavailable = settings.for_source(document)
    names = settings.names.for_document(document, settings.lexicon)
    sheet = extract_facts(document, settings.lexicon, names)
    kind = classify(document, settings.categories)
    style = settings.styles.select(kind.category, kind.article_type)
    restrictions = (*kind.restrictions(), *unavailable)
    if provider is None or restrictions:
        provider = ExtractiveProvider()
    draft, changes, extra, review = None, [], list(restrictions), {}
    try:
        requested = replace(style, references=()) if isinstance(provider, ExtractiveProvider) else style
        raw = provider.generate(DraftRequest(sheet, requested, kind.category, kind.article_type, kind))
        draft, review = _parse_response(raw, sheet, strict=isinstance(provider, OllamaProvider),
                                        references=requested.references)
    except Exception as exc:  # any provider failure must end in review, not in a crash
        reason = str(exc) if isinstance(exc, ProviderError) else type(exc).__name__
        if any(ref.note in reason for ref in style.references):
            reason = type(exc).__name__
        logger.warning("Draft generation failed for %s: %s", document.item_id, type(exc).__name__)
        extra.append(Finding("generation_failed", "needs_review", f"초안을 만들지 못했습니다: {reason}"))
    if draft:
        claims = []
        protected = {c.field for c in draft.claims if unbalanced_quotes(c.text)}
        for index, claim in enumerate(draft.claims):
            sources = [s.text for s in claim.spans if s.valid_for(document)]
            text, changed = claim.text, ()
            if claim.field not in protected and is_korean(text) and sources and not claim.unknown_sources:
                text, changed = names.normalize(text, sources)
            claims.append(replace(claim, text=text))
            changes += [(claim.field, replace(c, claim=index)) for c in changed]
        draft = Draft(tuple(claims))
        extra += check_expressions(draft, settings.expressions)
        extra += check_style(draft, style)
    checked = verify_draft(draft or Draft(()), document, settings.lexicon, settings.names)
    findings = checked.findings if draft else tuple(
        f for f in checked.findings if f.code != "missing_field")
    return ProcessingResult(document, sheet, kind, style, draft, tuple(changes),
                            Report((*extra, *findings), checked.checked_claims),
                            provider.name, settings.unconfirmed, review, policy)
