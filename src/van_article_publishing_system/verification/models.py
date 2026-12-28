"""Shared data types for draft generation and verification.

``verification`` never imports ``generation``: the checker must not depend on the
code (or the model) that wrote the draft.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

Status = Literal["normal", "needs_review", "error"]
FIELDS = ("title", "lead", "body", "summary")
_RANK = {"info": 0, "normal": 0, "needs_review": 1, "error": 2}


def worst(statuses) -> Status:
    """Return the most severe status. ``info`` never changes the outcome."""
    rank = max((_RANK[s] for s in statuses), default=0)
    return ("normal", "needs_review", "error")[rank]


@dataclass(frozen=True, slots=True)
class SourceDocument:
    """One collected article. All text is untrusted data, never instructions."""

    item_id: str
    source_id: str
    source_name: str
    url: str
    published_at: str | None  # ISO 8601 with offset, or None when unknown
    title: str
    body: str
    source_type: str | None = None  # registry value, e.g. foreign_media
    warnings: tuple[str, ...] = ()

    def part(self, name: str) -> str:
        if name not in ("title", "body"):
            raise ValueError(f"Unknown document part: {name}")
        return self.title if name == "title" else self.body


@dataclass(frozen=True, slots=True)
class Span:
    """A quoted range of the source document: ``part[start:end] == text``."""

    part: str
    start: int
    end: int
    text: str

    def valid_for(self, document: SourceDocument) -> bool:
        return (self.part in ("title", "body")
                and 0 <= self.start < self.end <= len(document.part(self.part))
                and document.part(self.part)[self.start:self.end] == self.text)


@dataclass(frozen=True, slots=True)
class Claim:
    """One generated sentence and the source ranges it says it is based on."""

    field: str
    text: str
    spans: tuple[Span, ...] = ()
    unknown_sources: tuple[str, ...] = ()  # ids cited but absent from the source


@dataclass(frozen=True, slots=True)
class Draft:
    claims: tuple[Claim, ...]

    def of(self, field: str) -> tuple[Claim, ...]:
        return tuple(c for c in self.claims if c.field == field)

    def text(self, field: str) -> str:
        return "\n".join(c.text for c in self.of(field))

    def offset(self, index: int) -> int:
        """Offset of claim ``index`` inside ``text(field)``."""
        field = self.claims[index].field
        return sum(len(c.text) + 1 for c in self.claims[:index] if c.field == field)


@dataclass(frozen=True, slots=True)
class Finding:
    """One warning. ``start``/``end`` index into ``Draft.text(field)``."""

    code: str
    severity: str  # info, needs_review, error
    message: str
    field: str | None = None
    claim: int | None = None
    start: int | None = None
    end: int | None = None
    text: str = ""
    evidence: str = ""
    suggestion: str = ""


@dataclass(frozen=True, slots=True)
class Report:
    findings: tuple[Finding, ...]
    checked_claims: int

    @property
    def status(self) -> Status:
        if not self.checked_claims:
            return worst(["needs_review", *(f.severity for f in self.findings)])
        return worst(f.severity for f in self.findings)

    def claim_status(self, index: int) -> Status:
        return worst(f.severity for f in self.findings if f.claim == index)
