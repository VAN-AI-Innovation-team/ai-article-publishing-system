"""Revision-bound editorial decisions. Machine results are never overwritten by a confirmation."""
from __future__ import annotations

from collections import Counter
from contextlib import closing
from dataclasses import asdict, dataclass, replace
import hashlib
import json
import re
from secrets import token_hex

from van_article_publishing_system.editorial.review_query import EditorialError, Evidence, utc_now
from van_article_publishing_system.generation.adapter import document_from_item
from van_article_publishing_system.generation.facts import review_cues, split_document
from van_article_publishing_system.processing.candidates import NewsEvidence
from van_article_publishing_system.publishing.metadata import Metadata
from van_article_publishing_system.verification import conversions
from van_article_publishing_system.verification.expressions import check_expressions
from van_article_publishing_system.verification.models import FIELDS, Claim, Draft, Span

NOTE_LABELS = {"unverified": "미확인 사항", "notation_exceptions": "표기 예외"}
_NOTE_ID = re.compile(r"(?<![A-Za-z0-9])[st][0-9]+(?![A-Za-z0-9])")


def note_context(item, initial, pipeline):
    """Separate model assertions from independent, non-authoritative cues in the source."""
    generated = initial.get("generation", {})
    if not item or not generated.get("provider", "").startswith("ollama:"):
        return None
    # A replacement source can reuse sentence IDs. Never associate it with old notes.
    if initial.get("selection_key") != selection_key(pipeline, item):
        return None
    notes = {f"{key}:{index}": (key, text) for key in NOTE_LABELS
             for index, text in enumerate(generated["review"].get(key, []))}
    sources, cues = {}, []
    for sentence in split_document(document_from_item(item), pipeline.settings.lexicon):
        if sentence.suspicious:
            continue
        sources[sentence.id] = sentence.span
        cues.extend((kind, sentence.id) for kind in review_cues(sentence.span.text))
    links, misplaced = {}, []
    for ref, (key, text) in notes.items():
        ids = list(dict.fromkeys(_NOTE_ID.findall(text)))
        links[ref] = ids
        if (any(kind != key for kind in review_cues(text))
                or any(kind != key and sid in ids for kind, sid in cues)
                or not re.search(r"[가-힣A-Za-z]", _NOTE_ID.sub("", text))):
            misplaced.append(ref)
    return {"notes": notes, "sources": sources, "cues": cues, "misplaced": misplaced, "links": links}


def digest(*values) -> str:
    return hashlib.sha256(json.dumps(values, sort_keys=True).encode()).hexdigest()


def source_key(item) -> str:
    # Poll timestamps can change without altering the material under review.
    return digest(item.source_id, item.source_type, item.original_url, item.source_name,
                  item.published_at, item.author, item.title, item.body_text, item.full_text_collected)


def selection_key(pipeline, item) -> str:
    return digest(source_key(item), asdict(pipeline.selection_facts(item)),
                  [asdict(rule) for rule in pipeline.rules])


def checked_report(item, checked, fields) -> dict:
    return {**checked.report, "check_id": token_hex(16), "source_key": source_key(item),
            "evidence_key": digest(asdict(checked.evidence), fields, checked.report)}


@dataclass
class ReviewState:
    evidence: Evidence
    candidate: dict
    report: dict
    history: list[dict]
    token: str
    scope: str
    current: bool
    metadata: Metadata | None
    mapped: dict
    metadata_problem: str
    conversion_problem: str = ""

    @property
    def eligible(self):
        return (self.current and not self.conversion_problem and not self.metadata_problem
                and self.candidate["decision"] == "candidate")


class ReviewLog:
    def __init__(self, workspace):
        self.ws = workspace
        with closing(self.ws.connect()) as db, db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS review_decisions (
                    id INTEGER PRIMARY KEY, article_id TEXT NOT NULL, revision INTEGER NOT NULL,
                    scope TEXT NOT NULL, action TEXT NOT NULL, actor TEXT NOT NULL,
                    decided_at TEXT NOT NULL, reason TEXT NOT NULL, data TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS review_decisions_by_article
                    ON review_decisions(article_id, id);
                -- Keep the original table name for existing desks. Bind every approval now.
                CREATE TABLE IF NOT EXISTS conversion_approvals (
                    article_id TEXT NOT NULL, revision INTEGER NOT NULL, token TEXT NOT NULL,
                    PRIMARY KEY(article_id, revision)
                );
            """)

    def bind_approval(self, article, token):
        # A crash before this write (or a lower-level status change) must block upload.
        with closing(self.ws.connect()) as db, db:
            db.execute("INSERT INTO conversion_approvals VALUES (?, ?, ?)",
                       (article.id, article.revision, token))

    def history(self, article_id):
        with closing(self.ws.connect()) as db:
            rows = db.execute("SELECT * FROM review_decisions WHERE article_id=? ORDER BY id",
                              (article_id,)).fetchall()
        return [{**dict(row), "data": json.loads(row["data"])} for row in rows]

    def record(self, article, state, action, actor, reason, data):
        with closing(self.ws.connect()) as db, db:
            db.execute("""INSERT INTO review_decisions
                (article_id, revision, scope, action, actor, decided_at, reason, data)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                       (article.id, article.revision, state.scope, action, actor, utc_now(),
                        reason.strip(), json.dumps(data)))

    def state(self, article, evidence, item, notes, report, pipeline, pending, mapping) -> ReviewState:
        history = self.history(article.id)
        key = selection_key(pipeline, item) if item and hasattr(pipeline, "selection_facts") else None
        fields = {f: getattr(article, f) for f in FIELDS}
        raw = {k: v for k, v in report.items() if k not in ("source_key", "check_id", "evidence_key")}
        evidence_key = digest(asdict(evidence), fields, raw)
        scope = digest(article.id, article.revision, key, report.get("check_id"), evidence_key)
        policy = pipeline.settings.review_policy() if hasattr(pipeline, "settings") else None
        metadata, mapped, metadata_problem = None, {}, ""
        try:
            metadata = self.ws.metadata(article.id, article.revision)
            mapped = mapping.project(metadata)
        except EditorialError as exc:
            metadata_problem = str(exc)
        # A same-revision edit invalidates stale forms, but not the text's source spans.
        token = digest(scope, pending, policy, history, asdict(metadata) if metadata else None,
                       mapped, metadata_problem)
        current = bool(key and not pending and item.full_text_collected and report.get("check_id")
                       and policy and report.get("review_policy") == policy
                       and report.get("source_key") == source_key(item)
                       and report.get("evidence_key") == evidence_key)
        initial = notes.get("candidate", {})
        selection = next((h for h in reversed(history) if h["action"] == "selection"), None)
        candidate = {"decision": "needs_review", "reason": "원문과 선별 근거를 다시 확인하세요.",
                     "values": initial.get("values", {})}
        if key and not pending:
            if selection and selection["scope"] == scope:
                candidate = selection["data"]["result"]
            elif not selection and key == notes.get("selection_key"):
                result = pipeline.candidate(item, pipeline.selection_facts(item))
                candidate = {"decision": result.decision, "reason": result.reason,
                             "values": asdict(pipeline.selection_facts(item))}

        problem = ""
        # Also check older saved reports which predate the annotation finding.
        if current and any(conversions.unverified_annotation(c["text"], c["sources"])
                           for c in report.get("claims", [])):
            problem = "대조 문장에 원문에서 확인되지 않는 수치·병기가 있습니다."
        if current and "conversion" in report:
            try:
                conversions.validate(document_from_item(item), article.body, article.revision, report)
                check_rendered_expressions(report["conversion"]["base"], article.body, pipeline.settings)
            except (ValueError, KeyError, TypeError, AttributeError, ArithmeticError):
                problem = "병기의 원문 구간·산출 근거·계산 결과를 다시 확인하세요."
        if current and article.status == "approved":
            with closing(self.ws.connect()) as db:
                bound = db.execute("SELECT token FROM conversion_approvals WHERE article_id=? AND revision=?",
                                   (article.id, article.revision)).fetchone()
            if not bound or bound[0] != token:
                problem = "현재 대조 근거와 메타데이터에 대한 최종 승인이 없습니다. 승인을 취소하고 다시 검수하세요."
        if current and not problem:
            # Selection changes start a fresh round of checks for each occurrence.
            confirmed = {(h["data"]["index"], h["data"].get("problem_index")) for h in history
                         if h["action"] in ("translation", "warning") and h["actor"] and h["reason"].strip()
                         and h["scope"] == scope and (not selection or h["id"] > selection["id"])}
            evidence = apply_confirmations(item, report, evidence, confirmed)
        return ReviewState(evidence, candidate, report, history, token, scope, current,
                           metadata, mapped, metadata_problem, problem)


def check_rendered_expressions(base, rendered, settings):
    """The fact checker reads the base. Also guard text introduced by an annotation."""
    def matches(text):
        draft = Draft((Claim("body", text),))
        return Counter((f.code, f.text) for f in check_expressions(draft, settings.expressions)
                       if f.severity != "info")

    if matches(rendered) - matches(base):
        raise conversions.ConversionError("병기로 인해 새 표현 경고가 발생합니다. 원문 표기를 유지하세요.")


def reviewable(problem, claim):
    code = problem["code"]
    if code.startswith(("expression:unverified:", "expression:assertive:")):
        return True
    if code in ("notation_exception", "ambiguous_name", "unknown_foreign_name"):
        return any(problem["draft"] in source for source in claim["sources"])
    return False


def apply_confirmations(item, report, evidence, confirmed):
    """A decision clears exactly one warning and never changes machine evidence."""
    document = document_from_item(item)
    claims = report.get("claims", [])
    cards = list(evidence.facts)
    offset = len(report.get("general", []))
    if len(cards) != offset + len(claims):
        return evidence
    for i, claim in enumerate(claims):
        card = cards[offset + i]
        problems = claim["problems"]
        if not (card.status == claim["status"] == "needs_review" and card.claim == claim["text"]
                and card.source_url == item.original_url and claim.get("spans")
                and not claim.get("unknown_sources") and problems
                and all(p["severity"] == "needs_review" for p in problems)):
            continue
        spans = [Span(**span) for span in claim["spans"]]
        if not all(s.valid_for(document) and s.text.strip() for s in spans):
            continue
        if [s.text for s in spans] != claim["sources"]:
            continue
        translation = item.source_type == "foreign_media" and any(
            p["code"] == "cross_language" for p in problems)
        if not all(reviewable(p, claim) or (translation and p["code"] == "cross_language")
                   for p in problems):
            continue
        pending = False
        for j, problem in enumerate(problems):
            if problem["code"] == "cross_language":
                continue
            if (i, j) in confirmed:
                problem["resolved"] = True
            else:
                problem["review_index"] = (i, j)
                pending = True
        if pending:
            continue
        if translation:
            claim["translation_index"] = i
            if (i, None) not in confirmed:
                continue
            claim["confirmed"] = True
        cards[offset + i] = replace(card, status="normal")
        claim["resolved"] = True
    return replace(evidence, facts=tuple(cards))


def parse_selection(form) -> NewsEvidence:
    """Source type is assigned from the stored item, never a form input."""
    def flag(name):
        return {"yes": True, "no": False, "": None}[form.get(name, "")]

    def count(name):
        raw = form.get(name, "").strip()
        if not raw:
            return None
        if not raw.isdecimal() or len(raw) > 9 or int(raw) < 1:
            raise ValueError(name)
        return int(raw)

    return NewsEvidence(mentions_korea=flag("mentions_korea"),
                        simultaneous_media_count=count("simultaneous_media_count"),
                        is_core_media=flag("is_core_media"), daily_view_rank=count("daily_view_rank"),
                        is_advertising=flag("is_advertising"))
