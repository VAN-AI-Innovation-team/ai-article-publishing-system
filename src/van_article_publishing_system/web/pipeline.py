"""The real chain behind the editor screen, and the one place to change it.

fixture outlets -> collection and storage -> candidate rules -> story suggestions ->
fact cards, category, draft, check. ``EditorDesk`` only uses the methods of
``NewsPipeline``, so tests can pass any object with the same methods.
"""
from __future__ import annotations

import difflib
import json
import sqlite3
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Mapping
from urllib.parse import urlsplit

import yaml

from van_article_publishing_system.collection.config import load_collection_config
from van_article_publishing_system.collection.handoff import CollectedItem
from van_article_publishing_system.collection.pipeline import ineligible_reasons, run_cycle
from van_article_publishing_system.collection.storage import CollectionStore, StorageError, canonical_url
from van_article_publishing_system.editorial.review_query import Evidence
from van_article_publishing_system.generation import adapter
from van_article_publishing_system.generation.classify import Classification, classify
from van_article_publishing_system.generation.facts import split_document
from van_article_publishing_system.generation.pipeline import (
    MAX_SENTENCE_CHARS, MAX_SENTENCES, Settings, load_settings, process,
)
from van_article_publishing_system.generation.providers import (
    DraftProvider, DraftRequest, ExtractiveProvider, OllamaProvider,
)
from van_article_publishing_system.generation.store import ResultStore
from van_article_publishing_system.generation.style import Style, check_style, lengths
from van_article_publishing_system.processing.candidates import NewsEvidence, evaluate_candidate, load_rules
from van_article_publishing_system.processing.normalization import NormalizedFeedItem
from van_article_publishing_system.verification.checks import verify_draft
from van_article_publishing_system.verification.expressions import check_expressions
from van_article_publishing_system.verification.extract import sentences, squash, words
from van_article_publishing_system.verification.models import FIELDS, Claim, Draft, Report, SourceDocument, Span

ROOT = Path(__file__).resolve().parents[3]
DEMO = ROOT / "examples" / "editor_demo"


class ProcessingError(Exception):
    """A known processing failure. ``code`` is a short, non-secret identifier."""
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


class Excluded(Exception):
    """The candidate rules (#7) decided against this item. Not a failure."""


@dataclass(frozen=True)
class Checked:
    """One checker run. ``evidence`` decides what may be sent; ``report`` explains it."""
    evidence: Evidence
    report: dict = field(default_factory=dict)


@dataclass(frozen=True)
class DraftPackage:
    fields: dict[str, str]  # title, lead, body, summary
    checked: Checked  # for revision 1
    notes: dict = field(default_factory=dict)  # facts, category and candidate decision for display


@dataclass(frozen=True)
class Collected:
    items: tuple[CollectedItem, ...]
    new: int = 0
    updated: int = 0
    duplicate: int = 0
    skipped: int = 0  # outlets checked moments ago
    failed_sources: tuple[str, ...] = ()
    error: str | None = None  # the whole run could not finish


class PlantedErrors(ExtractiveProvider):
    """Demo only: copies source sentences, then plants listed mistakes to show the checker."""
    def __init__(self, changes: Mapping[str, list[list[str]]]):
        self.changes = changes

    def generate(self, request: DraftRequest) -> str:
        data = json.loads(super().generate(request))
        for before, after in self.changes.get(canonical_url(request.sheet.source_url), ()):
            for rows in data.values():
                for row in rows:
                    row["text"] = row["text"].replace(before, after)
        return json.dumps(data, ensure_ascii=False)


class NewsPipeline:
    def __init__(self, *, collection_config: Path, data: Path, provider: DraftProvider,
                 label: str, notice: str, news_evidence: Mapping[str, dict] | None = None,
                 settings: Settings | None = None):
        self.label, self.notice, self.provider = label, notice, provider
        self.config = replace(load_collection_config(collection_config),
                              database=data / "collection.sqlite")
        self.settings = settings or load_settings(ROOT / "config" / "ai_processing")
        self.rules = load_rules(ROOT / "config" / "editorial_rules.yaml")
        self.news_evidence = {url: NewsEvidence(**values) for url, values in (news_evidence or {}).items()}
        self.results = ResultStore(data / "ai-results.sqlite")

    # --- collection ---

    def collect(self) -> Collected:
        """Run one collection cycle. A failed run still returns what was stored before."""
        try:
            report, error = run_cycle(self.config), None
        except (StorageError, sqlite3.Error, OSError) as exc:
            report, error = None, type(exc).__name__
        try:
            with CollectionStore(self.config.database) as store:
                items = store.collected_items()
        except (StorageError, sqlite3.Error):
            return Collected((), error=error or "StorageError")
        if report is None:
            return Collected(items, error=error)
        names = {s.source_id: s.name for s in self.config.registry.sources}
        counts = [o.counts for o in report.outcomes]
        return Collected(items, sum(c.new for c in counts), sum(c.updated for c in counts),
                         sum(c.duplicate for c in counts), len(report.not_due),
                         tuple(names[s] for s in report.failed_sources))

    def sources(self) -> list[dict]:
        """Latest state of every outlet that may be collected."""
        with CollectionStore(self.config.database) as store:
            return [{"name": s.name, **(store.source_state(s.source_id) or {"last_status": None})}
                    for s in self.config.registry.sources if not ineligible_reasons(s)]

    def related(self, item_id: str) -> list[dict]:
        """Same-story and follow-up suggestions. Never a confirmed link."""
        with CollectionStore(self.config.database) as store:
            found = []
            for group in store.story_groups():
                if any(i["item_id"] == item_id for i in group["items"]):
                    basis = {b["compared_with"]: b for i in group["items"] for b in i["basis"]
                             if i["item_id"] == item_id}
                    basis |= {i["item_id"]: b for i in group["items"] for b in i["basis"]
                              if b["compared_with"] == item_id}
                    found += [("same", i["item_id"], basis.get(i["item_id"], {}))
                              for i in group["items"] if i["item_id"] != item_id]
            for row in store.follow_ups():
                if row["item_id"] == item_id:
                    found.append(("earlier", row["earlier_item_id"], row["basis"]))
                elif row["earlier_item_id"] == item_id:
                    found.append(("later", row["item_id"], row["basis"]))
            result = []
            for kind, other_id, basis in found:
                other = store.item(other_id)
                result.append({"kind": kind, "item_id": other_id, "title": other["title"],
                               "source_name": other["source_name"], "published_at": other["published_at"],
                               "shared_words": basis.get("shared_words", [])})
            return result

    # --- drafting ---

    def process(self, item: CollectedItem) -> DraftPackage:
        decision = self.candidate(item, self.selection_facts(item))
        if decision.decision == "excluded":
            raise Excluded(decision.reason)
        if not item.full_text_collected:
            raise ProcessingError("no_full_text")  # a partial body cannot be checked against
        document = adapter.document_from_item(item)
        result = process(document, self.settings, self.provider)
        self.results.save(result)
        if result.draft is None:
            raise ProcessingError("generation_failed")
        kind = result.classification
        notes = {
            "candidate": {"decision": decision.decision, "reason": decision.reason,
                          "values": asdict(self.selection_facts(item))},
            "category": {"label": kind.category_label, "reason": kind.category_reason},
            "generation": {"provider": result.provider, "style": result.style.to_dict(),
                           "review": result.review, "classification": kind.to_dict()},
            "facts": [{"kind": f.kind, "text": f.text, "sentence": next(
                s.span.text for s in result.facts.sentences if s.id == f.sentence_id)}
                for f in result.facts.facts if f.kind != "event"],
            "unconfirmed": list(result.unconfirmed_config),
            "planted": (isinstance(self.provider, PlantedErrors) and not kind.restrictions()
                        and canonical_url(item.original_url) in self.provider.changes),
        }
        checked = _checked(document, result.draft, result.report, 1, kind, result.style, result.review_policy)
        changes = [{"field": field, **asdict(c), "spans": checked.report["claims"][c.claim]["spans"]}
                   for field, c in result.name_changes]
        checked.report["name_changes"] = changes
        # Keep the initial changes even if a later check replaces the report for revision 1.
        notes["generation"].update(name_changes=changes, review_policy=result.review_policy)
        return DraftPackage(result.article_fields(), checked, notes)

    def selection_facts(self, item: CollectedItem) -> NewsEvidence:
        known = self.news_evidence.get(canonical_url(item.original_url), NewsEvidence())
        return replace(known, source_type=item.source_type or None)

    def candidate(self, item: CollectedItem, known: NewsEvidence):
        feed_item = NormalizedFeedItem(
            item.source_id, item.title, item.original_url, item.published_at or "", item.author,
            item.summary, item.body_text, "", item.full_text_collected)
        return evaluate_candidate(feed_item, self.rules,
                                  evidence=replace(known, source_type=item.source_type or None))

    def verify(self, item: CollectedItem, fields: Mapping[str, str], revision: int,
               *, prior: dict | None = None) -> Checked:
        """Recheck all claims. Keep valid citations for unchanged fields."""
        if not item.full_text_collected:
            raise ProcessingError("no_full_text")
        document = adapter.document_from_item(item)
        settings, unavailable = self.settings.for_source(document)
        draft = draft_from_text(fields, document, settings)
        if prior:
            draft = retain_citations(draft, fields, document, prior)
        report = verify_draft(draft, document, settings.lexicon, settings.names)
        kind = classify(document, self.settings.categories)
        style = settings.styles.select(kind.category, kind.article_type)
        report = Report((*kind.restrictions(), *unavailable, *check_expressions(draft, settings.expressions),
                         *check_style(draft, style), *report.findings), report.checked_claims)
        return _checked(document, draft, report, revision, kind, style, self.settings.review_policy())


def retain_citations(draft: Draft, fields, document, prior) -> Draft:
    """A lexical match can lose citations across languages or repeated passages.

    Reuse only unchanged text from the same source. Within an edited field,
    require a unique sentence at the same position to avoid guessing between repeats.
    Never carry forward a confirmation or replace unknown source IDs.
    """
    claims = []
    for field in FIELDS:
        rows = [c for c in prior.get("claims", []) if c["field"] == field]
        original = [Claim(field, c["text"], tuple(Span(**s) for s in c.get("spans", [])),
                          tuple(c.get("unknown_sources", []))) for c in rows]
        previous = [c.text for c in original]
        if original and "\n".join(previous) == fields[field]:
            if all(c.spans and all(s.valid_for(document) for s in c.spans) for c in original):
                claims.extend(original)
                continue
        edited = draft.of(field)
        current = [c.text for c in edited]
        for i, claim in enumerate(edited):
            if (i < len(original) and previous[i] == claim.text
                    and previous.count(claim.text) == current.count(claim.text) == 1
                    and original[i].spans and all(s.valid_for(document) for s in original[i].spans)):
                claim = original[i]
            claims.append(claim)
    return Draft(tuple(claims))


def draft_from_text(fields: Mapping[str, str], document: SourceDocument, settings: Settings) -> Draft:
    """Split edited text into sentences and cite the closest source sentence for each.

    A wrong pairing can only make the checker stricter: it compares wording, figures and
    names with the paired sentence. No shared word means no citation, which is blocked.
    """
    spans = [s.span for s in split_document(document, settings.lexicon)]
    names = settings.names.for_document(document, settings.lexicon)
    normalized = [names.normalize(s.text)[0] for s in spans]
    stems = [{w[0].casefold() for w in words(s.text)} for s in spans]
    claims = []
    for name in FIELDS:
        for start, end in sentences(fields[name]):
            text = fields[name][start:end]
            exact = [s for s in spans if squash(s.text) == squash(text)]
            if not exact:
                exact = [s for s, variant in zip(spans, normalized) if squash(variant) == squash(text)]
            if exact:
                best = exact[:1]
            else:
                own = {w[0].casefold() for w in words(text)}
                ranked = sorted(range(len(spans)), key=lambda i: -len(own & stems[i]))[:5]
                ranked = [i for i in ranked if own & stems[i]]
                best = [spans[max(ranked, key=lambda i: (len(own & stems[i]), difflib.SequenceMatcher(
                    None, spans[i].text, text, autojunk=False).ratio()))]] if ranked else []
            claims.append(Claim(name, text, tuple(best)))
            if len(claims) > MAX_SENTENCES or len(text) > MAX_SENTENCE_CHARS:
                raise ProcessingError("too_long_to_check")
    return Draft(tuple(claims))


def _checked(document: SourceDocument, draft: Draft, report: Report, revision: int,
             kind: Classification, style: Style, policy: dict) -> Checked:
    evidence = adapter.evidence(document, draft, report, revision=revision)
    if evidence.status == "normal" and report.status != "normal":
        raise ProcessingError("verification")  # the gate must never be looser than the checker
    claims = [{
        "field": claim.field, "text": claim.text, "status": report.claim_status(index),
        "sources": [s.text for s in claim.spans], "spans": [asdict(s) for s in claim.spans],
        "unknown_sources": list(claim.unknown_sources),
        "copied": any(squash(s.text) == squash(claim.text) for s in claim.spans),
        "problems": [_problem(f) for f in report.findings if f.claim == index and f.severity != "info"],
    } for index, claim in enumerate(draft.claims)]
    general = [_problem(f) for f in report.findings if f.claim is None and f.severity != "info"]
    protected = [_problem(f) | {"field": f.field, "claim": f.claim}
                 for f in report.findings if f.code == "quoted_name"]
    # A recheck selects the current guide but never sends reference material to a model.
    guidance = {key: value for key, value in style.to_dict().items()
                if key not in ("reference_weights", "references")}
    guidance["lengths"] = lengths(draft)
    guidance["advice"] = [f.field for f in report.findings if f.code.startswith("style:")]
    return Checked(evidence, {"claims": claims, "general": general, "classification": kind.to_dict(),
                              "guidance": guidance,
                              "review_policy": policy, "protected_names": protected})


def _problem(finding) -> dict:
    return {"code": finding.code, "severity": finding.severity, "message": finding.message, "draft": finding.text,
            "evidence": finding.evidence, "suggestion": finding.suggestion,
            "start": finding.start, "end": finding.end}


def is_fictional(url: str) -> bool:
    """Reserved domains that can never be a real site."""
    try:
        return (urlsplit(url).hostname or "").endswith((".test", ".invalid"))
    except ValueError:
        return False


# --- Change outlets or the draft provider here -------------------------------

def build_pipeline(data: str | Path, *, review_rules: Path | None = None,
                   references_path: Path | None = None,
                   ollama_model: str | None = None) -> NewsPipeline:
    """Only an explicit startup option enables local AI. Ignore provider environment variables."""
    def read(name):
        return yaml.safe_load((DEMO / name).read_text(encoding="utf-8")) or {}
    if ollama_model is None:
        provider = PlantedErrors(read("planted_errors.yaml"))
        label = "원문 발췌 (AI 연결 없음)"
        notice = "기사와 매체는 모두 지어낸 예시입니다. AI가 연결되어 있지 않아 새 초안은 원문 문장을 골라 옮깁니다."
    else:
        provider = OllamaProvider(ollama_model)
        label = f"로컬 AI · Ollama {ollama_model}"
        notice = f"가상 매체의 새 초안에 {label} 사용을 요청합니다. 기사별 작성 방식과 근거를 확인하세요."
    return NewsPipeline(
        collection_config=DEMO / "collection.yaml", data=Path(data), provider=provider,
        settings=load_settings(ROOT / "config" / "ai_processing", review_rules=review_rules,
                               references_path=references_path),
        label=label, notice=notice,
        news_evidence=read("news_evidence.yaml"))
