"""Issue #17: classify the category (keywords) and article type (source type)."""
from __future__ import annotations

from dataclasses import asdict, dataclass
from pathlib import Path
import re

from ..verification.config import read_yaml, strings
from ..verification.models import SourceDocument


@dataclass(frozen=True, slots=True)
class CategoryRules:
    categories: tuple[tuple[str, str, tuple[str, ...]], ...]  # id, label, keywords
    types: tuple[tuple[str, str, str], ...]  # source_type, id, label
    title_weight: int
    min_score: int
    min_margin: int
    confirmed: bool


@dataclass(frozen=True, slots=True)
class Classification:
    category: str | None
    article_type: str | None
    status: str  # normal or needs_review
    reason: str
    scores: dict
    matched: dict  # category -> keywords found, the basis of the score

    def to_dict(self) -> dict:
        return asdict(self)


def load_categories(path: str | Path) -> CategoryRules:
    data = read_yaml(path)
    for key in ("categories", "types"):
        if not isinstance(data.get(key), list) or not data[key]:
            raise ValueError(f"{path}: '{key}' must be a non-empty list")
    for key in ("title_weight", "min_score", "min_margin"):
        if type(data.get(key)) is not int or data[key] < 1:
            raise ValueError(f"{path}: '{key}' must be a positive integer")
    categories, types = [], []
    for row in data["categories"]:
        if not isinstance(row, dict) or set(row) != {"id", "label", "keywords"}:
            raise ValueError(f"{path}: a category needs id, label and keywords")
        categories.append((str(row["id"]), str(row["label"]), strings(row, "keywords", path)))
    for row in data["types"]:
        if not isinstance(row, dict) or set(row) != {"source_type", "id", "label"}:
            raise ValueError(f"{path}: a type needs source_type, id and label")
        types.append((str(row["source_type"]), str(row["id"]), str(row["label"])))
    for rows, column in ((categories, 0), (types, 0)):
        if len({r[column] for r in rows}) != len(rows):
            raise ValueError(f"{path}: duplicate category or type")
    return CategoryRules(tuple(categories), tuple(types), data["title_weight"],
                         data["min_score"], data["min_margin"], data["confirmed"])


def classify(document: SourceDocument, rules: CategoryRules) -> Classification:
    """Return the best category, or None with the reason when it is not clear."""
    scores, matched = {}, {}
    for key, _, keywords in rules.categories:
        hits = {}
        for word in keywords:
            pattern = rf"(?<![가-힣A-Za-z0-9]){re.escape(word)}"  # must start a word
            count = (len(re.findall(pattern, document.body, re.I))
                     + rules.title_weight * len(re.findall(pattern, document.title, re.I)))
            if count:
                hits[word] = count
        if hits:
            scores[key], matched[key] = sum(hits.values()), sorted(hits)
    article_type = next((i for s, i, _ in rules.types if s == document.source_type), None)
    ranked = sorted(scores.values(), reverse=True) + [0, 0]
    reasons = []
    category = max(scores, key=scores.get) if scores else None
    if ranked[0] < rules.min_score:
        reasons.append("분야 핵심어 부족")
    elif ranked[0] - ranked[1] < rules.min_margin:
        reasons.append("둘 이상의 분야가 비슷한 점수")
    if reasons:
        category = None
    if article_type is None:
        reasons.append("출처 유형을 알 수 없어 기사 유형 미정")
    return Classification(category, article_type, "needs_review" if reasons else "normal",
                          " / ".join(reasons) or "핵심어와 출처 유형 일치", scores, matched)
