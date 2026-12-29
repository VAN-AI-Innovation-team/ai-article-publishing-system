"""Issue #17: independent topic and format decisions with auditable signals."""
from __future__ import annotations

from dataclasses import asdict, dataclass
from pathlib import Path
import re

from ..verification.config import read_yaml, strings
from ..verification.extract import JOSA
from ..verification.models import Finding, SourceDocument


@dataclass(frozen=True, slots=True)
class TypeRule:
    id: str
    label: str
    source_type: str | None = None
    markers: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class CategoryRules:
    categories: tuple[tuple[str, str, tuple[str, ...]], ...]  # id, label, keywords
    types: tuple[TypeRule, ...]
    title_weight: int
    min_score: int
    min_margin: int
    confirmed: bool


@dataclass(frozen=True, slots=True)
class Classification:
    category: str | None
    article_type: str | None
    status: str
    reason: str
    scores: dict
    matched: dict
    category_label: str | None
    type_label: str | None
    category_reason: str
    type_reason: str
    type_status: str  # supported, unsupported, ambiguous, unknown
    category_evidence: dict  # category -> part -> keywords
    type_evidence: dict  # registry type and explicit format markers by part

    def to_dict(self) -> dict:
        return asdict(self)

    def restrictions(self) -> tuple[Finding, ...]:
        if self.type_status in ("unsupported", "ambiguous"):
            return (Finding("unsupported_type", "needs_review", self.type_reason),)
        return ()


def load_categories(path: str | Path) -> CategoryRules:
    data = read_yaml(path)
    for key in ("categories", "types"):
        if not isinstance(data.get(key), list) or not data[key]:
            raise ValueError(f"{path}: '{key}' must be a non-empty list")
        for row in data[key]:
            if not isinstance(row, dict) or not all(
                    isinstance(row.get(k), str) and row[k].strip() for k in ("id", "label")):
                raise ValueError(f"{path}: invalid id or label")
        if len({row["id"] for row in data[key]}) != len(data[key]):
            raise ValueError(f"{path}: duplicate id in {key}")
    for key in ("title_weight", "min_score", "min_margin"):
        if type(data.get(key)) is not int or data[key] < 1:
            raise ValueError(f"{path}: '{key}' must be a positive integer")
    categories, types = [], []
    for row in data["categories"]:
        if set(row) != {"id", "label", "keywords"}:
            raise ValueError(f"{path}: a category needs id, label and keywords")
        categories.append((row["id"], row["label"], strings(row, "keywords", path)))
    for row in data["types"]:
        if set(row) == {"id", "label", "markers"}:
            types.append(TypeRule(row["id"], row["label"], markers=strings(row, "markers", path)))
        elif (set(row) == {"id", "label", "source_type"}
              and isinstance(row["source_type"], str) and row["source_type"].strip()):
            types.append(TypeRule(**row))
        else:
            raise ValueError(f"{path}: a type needs either source_type or markers")
    sources = [t.source_type for t in types if t.source_type]
    if len(set(sources)) != len(sources):
        raise ValueError(f"{path}: duplicate source type")
    return CategoryRules(tuple(categories), tuple(types), data["title_weight"],
                         data["min_score"], data["min_margin"], data["confirmed"])


def _keywords(text: str, keywords: tuple[str, ...]) -> list[str]:
    # Allow Korean particles and compounds, but don't match AI in 'air' or 책 in '책임'.
    hits = set()
    for word in keywords:
        end = r"(?![a-z0-9])" if word.isascii() else ""
        if len(word) == 1 and not word.isascii():
            end = rf"(?:{'|'.join(JOSA)})?(?![가-힣])"
        if re.search(rf"(?<![가-힣a-z0-9]){re.escape(word)}{end}", text, re.I):
            hits.add(word)
    return sorted(hits)


def _format(document: SourceDocument, rules: CategoryRules) -> tuple[TypeRule | None, str, str, dict]:
    source = next((t for t in rules.types if t.source_type and t.source_type == document.source_type), None)
    evidence = {"source_type": source.source_type if source else None, "markers": {}}
    # A format label at the start of a title or body is stronger than a source default.
    # Incidental numbers or a mention of data in prose are not a data story.
    formats = []
    for rule in rules.types:
        hits = {}
        for part in ("title", "body"):
            for marker in rule.markers:
                # Require a delimiter for broad labels such as [데이터] or Data:.
                end = r"(?=[\]】〉:：-]|$)" if marker in ("데이터", "data") else r"(?=[\]】〉:：\s-]|$)"
                if re.match(rf"^\s*[\[【〈]?\s*{re.escape(marker)}{end}", document.part(part), re.I):
                    hits[part] = marker
                    break
        if hits:
            formats.append(rule)
            evidence["markers"][rule.id] = hits
    if len(formats) > 1:
        return None, "ambiguous", "유형 표지 충돌 · 1단계 생성 미지원", evidence
    if formats:
        rule = formats[0]
        return rule, "unsupported", f"{rule.label} 표지 확인 · 1단계 생성 미지원", evidence
    if source:
        return source, "supported", f"등록 출처 유형 {source.source_type}에 따른 {source.label}", evidence
    return None, "unknown", "등록 출처 유형을 확인할 수 없어 유형 미정", evidence


def classify(document: SourceDocument, rules: CategoryRules) -> Classification:
    scores, matched, evidence, labels = {}, {}, {}, {}
    for key, label, keywords in rules.categories:
        title = _keywords(document.title, keywords)
        body = _keywords(document.body, keywords)
        if title or body:
            labels[key] = label
            evidence[key] = {"title": title, "body": body}
            scores[key] = rules.title_weight * len(title) + len(body)
            matched[key] = sorted(set(title + body))
    ranked = sorted(scores.values(), reverse=True) + [0, 0]
    category = None
    if ranked[0] < rules.min_score:
        reason = "분야 핵심어 부족"
    elif ranked[0] - ranked[1] < rules.min_margin:
        reason = "둘 이상의 분야가 비슷한 점수"
    else:
        category = max(scores, key=scores.get)
        reason = f"{labels[category]} 핵심어 {ranked[0]}점 · {', '.join(matched[category])}"
    rule, support, type_reason, type_evidence = _format(document, rules)
    status = "normal" if category and support == "supported" else "needs_review"
    return Classification(
        category=category, category_label=labels.get(category), category_reason=reason,
        category_evidence=evidence, scores=scores, matched=matched,
        article_type=rule.id if rule else None, type_label=rule.label if rule else None,
        type_status=support, type_reason=type_reason, type_evidence=type_evidence,
        status=status, reason=f"{reason} / {type_reason}",
    )
