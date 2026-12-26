"""Evaluate news value using editorial rules and verified reporting metadata."""

from dataclasses import dataclass, fields
from pathlib import Path
from typing import Literal, get_args

import yaml

from ..collection.feeds import FeedItem
from .normalization import NormalizedFeedItem

Article = FeedItem | NormalizedFeedItem
RuleDecision = Literal["candidate", "excluded"]
Decision = Literal[RuleDecision, "needs_review"]


@dataclass(frozen=True, slots=True)
class NewsEvidence:
    """Verified facts for one article. None means unknown, not false."""

    source_type: str | None = None
    mentions_korea: bool | None = None
    simultaneous_media_count: int | None = None
    is_core_media: bool | None = None
    daily_view_rank: int | None = None
    is_advertising: bool | None = None


@dataclass(frozen=True, slots=True)
class Rule:
    """A typed comparison and the editorial decision it supports."""

    id: str
    field: str
    decision: RuleDecision
    reason: str
    equals: str | bool | None = None
    min: int | None = None
    max: int | None = None


@dataclass(frozen=True, slots=True)
class RuleResult:
    """Keep the observed value alongside the configured comparison."""

    rule: Rule
    status: Literal["matched", "unmatched", "missing", "not_applicable"]
    value: str | int | bool | None = None
    missing_field: str | None = None


@dataclass(frozen=True, slots=True)
class Evaluation:
    """The original item, final decision, and supporting evidence."""

    item: Article
    decision: Decision
    reason: str
    results: tuple[RuleResult, ...] = ()


_TEXT_FIELDS = {f.name for f in fields(FeedItem)} - {"content", "summary"}
_COMPARISONS = {
    **{name: ("equals", str) for name in _TEXT_FIELDS},
    "mentions_korea": ("equals", bool),
    "simultaneous_media_count": ("min", int),
    "core_media_daily_rank": ("max", int),
    "foreign_advertising": ("equals", bool),
}


def _parse_rule(entry: object, index: int) -> Rule:
    keys = {"id", "field", "decision", "reason"}
    if not isinstance(entry, dict) or not keys.issubset(entry):
        raise ValueError(f"rules[{index}] must contain id, field, decision and reason")
    for key in sorted(keys):
        if not isinstance(entry[key], str) or not entry[key].strip():
            raise ValueError(f"rules[{index}].{key} must be a non-empty string")
    name, field = entry["id"], entry["field"]
    if field not in _COMPARISONS:
        raise ValueError(f"Unsupported metadata field in rule {name}: {field}")
    if entry["decision"] not in get_args(RuleDecision):
        raise ValueError(f"Invalid decision in rule {name}: {entry['decision']}")
    operator, expected = _COMPARISONS[field]
    if entry.keys() != keys | {operator}:
        raise ValueError(f"Rule {name} requires only {operator} for {field}")
    value = entry[operator]
    if type(value) is not expected or (expected is str and not value.strip()):
        raise ValueError(f"Invalid {operator} in rule {name}: expected {expected.__name__}")
    if expected is int and value < 1:
        raise ValueError(f"Rule {name} requires a positive integer")
    return Rule(**entry)


def load_rules(path: str | Path) -> tuple[Rule, ...]:
    """Load confirmed rules and validate their fields and identifiers."""
    data = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    if data is None or data == {}:
        return ()
    if not isinstance(data, dict) or type(data.get("confirmed")) is not bool:
        raise ValueError("confirmed must be a boolean")
    if not data["confirmed"]:
        return ()
    if not isinstance(data.get("rules"), list):
        raise ValueError("rules must be a list")

    rules = {}
    for index, entry in enumerate(data["rules"]):
        rule = _parse_rule(entry, index)
        if rule.id in rules:
            raise ValueError(f"Duplicate editorial rule ID: {rule.id}")
        rules[rule.id] = rule
    return tuple(rules.values())


def _check(item: Article, rule: Rule, evidence: NewsEvidence) -> RuleResult:
    field = rule.field
    if field in _TEXT_FIELDS:
        if isinstance(item, NormalizedFeedItem):
            field = {"link": "original_url", "published": "published_at"}.get(field, field)
        value = getattr(item, field)
        if not value or not value.strip():
            return RuleResult(rule, "missing", missing_field=field)
    else:
        if evidence.source_type not in ("foreign_media", "domestic_press_release"):
            return RuleResult(rule, "missing", missing_field="source_type")
        if field == "foreign_advertising":
            # The initial press-release policy explicitly suspends this exclusion.
            if evidence.source_type == "domestic_press_release":
                return RuleResult(rule, "not_applicable")
            field = "is_advertising"
            value = evidence.is_advertising
        elif field == "core_media_daily_rank":
            if evidence.is_core_media is False:
                return RuleResult(rule, "not_applicable")
            if evidence.is_core_media is not True:
                return RuleResult(rule, "missing", missing_field="is_core_media")
            field = "daily_view_rank"
            value = evidence.daily_view_rank
        elif field == "simultaneous_media_count":
            value = evidence.simultaneous_media_count
        else:
            value = evidence.mentions_korea
        expected = _COMPARISONS[rule.field][1]
        if type(value) is not expected or (expected is int and value < 1):
            return RuleResult(rule, "missing", missing_field=field)

    if rule.min is not None:
        matched = value >= rule.min
    elif rule.max is not None:
        matched = value <= rule.max
    else:
        matched = value == rule.equals
    return RuleResult(rule, "matched" if matched else "unmatched", value)


def evaluate_candidate(
    item: Article, rules: tuple[Rule, ...], *, evidence: NewsEvidence = NewsEvidence()
) -> Evaluation:
    """Evaluate all applicable rules before resolving incomplete or conflicting data."""
    if not rules:
        return Evaluation(item, "needs_review", "활성 편집 규칙 없음")

    results = tuple(_check(item, rule, evidence) for rule in rules)
    missing = sorted({r.missing_field for r in results if r.missing_field})
    matches = [r.rule for r in results if r.status == "matched"]
    if missing:
        reason = "필수 메타데이터 누락: " + ", ".join(missing)
    elif not matches:
        reason = "일치하는 편집 규칙 없음"
    elif len({rule.decision for rule in matches}) > 1:
        reason = "기사화·제외 규칙 간 충돌"
    else:
        reason = " / ".join(rule.reason for rule in matches)
        return Evaluation(item, matches[0].decision, reason, results)
    return Evaluation(item, "needs_review", reason, results)
