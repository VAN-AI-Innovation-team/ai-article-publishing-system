"""Issue #22: find banned, unverified and overconfident expressions."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re

from .config import read_yaml
from .extract import quotes
from .models import Draft, Finding

KINDS = {"banned": "금칙 표현", "unverified": "미확인 표현", "assertive": "단정적 표현"}


@dataclass(frozen=True, slots=True)
class ExpressionRule:
    id: str
    kind: str
    pattern: re.Pattern
    severity: str
    message: str
    suggestion: str
    exceptions: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class ExpressionRules:
    rules: tuple[ExpressionRule, ...]
    confirmed: bool


def load_expressions(path: str | Path) -> ExpressionRules:
    data = read_yaml(path)
    rows = data.get("expressions")
    if not isinstance(rows, list) or not rows:
        raise ValueError(f"{path}: 'expressions' must be a non-empty list")
    rules, seen = [], set()
    for i, row in enumerate(rows):
        where = f"{path}: expressions[{i}]"
        required = {"id", "kind", "severity", "message"}
        if (not isinstance(row, dict) or not required <= set(row)
                or set(row) - required - {"text", "regex", "suggestion", "exceptions"}
                or ("text" in row) == ("regex" in row)):
            raise ValueError(f"{where}: needs id, kind, severity, message and one of text/regex")
        exceptions = row.get("exceptions", [])
        values = [row[k] for k in (*required, "text" if "text" in row else "regex")]
        if (not all(isinstance(v, str) and v.strip() for v in values)
                or not isinstance(row.get("suggestion", ""), str)
                or not isinstance(exceptions, list)
                or not all(isinstance(e, str) and e for e in exceptions)):
            raise ValueError(f"{where}: values must be non-empty strings")
        if row["kind"] not in KINDS or row["severity"] not in ("info", "needs_review", "error"):
            raise ValueError(f"{where}: unknown kind or severity")
        if row["id"] in seen:
            raise ValueError(f"{where}: duplicate id {row['id']}")
        seen.add(row["id"])
        # Plain text must start a word, so "최고" is not found inside "역대최고".
        source = row["regex"] if "regex" in row else rf"(?<![가-힣A-Za-z0-9]){re.escape(row['text'])}"
        try:
            pattern = re.compile(source)
        except re.error as exc:
            raise ValueError(f"{where}: invalid regex") from exc
        if pattern.search(""):
            raise ValueError(f"{where}: pattern matches empty text")
        rules.append(ExpressionRule(row["id"], row["kind"], pattern, row["severity"],
                                    row["message"], row.get("suggestion", ""), tuple(exceptions)))
    return ExpressionRules(tuple(rules), data["confirmed"])


def check_expressions(draft: Draft, rules: ExpressionRules) -> tuple[Finding, ...]:
    """Return one finding per match, with offsets into ``Draft.text(field)``.

    Inside a direct quotation the wording cannot be changed, so ``error`` becomes
    ``needs_review`` and the editor decides.
    """
    found = []
    for index, claim in enumerate(draft.claims):
        base = draft.offset(index)
        inside = [(q.start, q.end) for q in quotes(claim.text) if q.value == ("double",)]
        for rule in rules.rules:
            for match in rule.pattern.finditer(claim.text):
                if any(e_at <= match.start() < e_at + len(e)
                       for e in rule.exceptions for e_at in _positions(claim.text, e)):
                    continue
                quoted = any(a <= match.start() < b for a, b in inside)
                severity = "needs_review" if quoted and rule.severity == "error" else rule.severity
                message = f"{KINDS[rule.kind]}: {rule.message}" + (" (직접 인용문 안)" if quoted else "")
                found.append(Finding(f"expression:{rule.kind}:{rule.id}", severity, message,
                                     claim.field, index, base + match.start(), base + match.end(),
                                     match.group(), "", rule.suggestion))
    return tuple(found)


def _positions(text: str, part: str) -> list[int]:
    return [m.start() for m in re.finditer(re.escape(part), text)]
