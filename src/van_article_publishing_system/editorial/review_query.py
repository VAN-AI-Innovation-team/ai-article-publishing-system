"""Issue #10: revision-bound source and verification queries."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from urllib.parse import urlsplit


class EditorialError(ValueError):
    pass


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def web_url(value: str) -> bool:
    if not isinstance(value, str) or any(c.isspace() for c in value):
        return False
    try:
        parsed = urlsplit(value)
        return (
            parsed.scheme in ("http", "https")
            and bool(parsed.hostname)
            and parsed.username is None
            and parsed.password is None
        )
    except ValueError:
        return False


def timestamp(value: str | None) -> bool:
    try:
        return datetime.fromisoformat(value).utcoffset() is not None
    except (TypeError, ValueError):
        return False


@dataclass(frozen=True)
class Source:
    name: str
    url: str
    published_at: str | None

    @property
    def complete(self) -> bool:
        return (isinstance(self.name, str) and bool(self.name.strip())
                and web_url(self.url) and timestamp(self.published_at))


@dataclass(frozen=True)
class FactCard:
    claim: str
    source_url: str
    evidence: str
    status: str  # normal, error, needs_review

    def __post_init__(self):
        if self.status not in ("normal", "error", "needs_review"):
            raise EditorialError("Unknown verification status")

    @property
    def effective_status(self) -> str:
        if self.status == "error":
            return "error"
        if (not isinstance(self.claim, str) or not self.claim.strip()
                or not isinstance(self.evidence, str) or not self.evidence.strip()
                or not web_url(self.source_url)):
            return "needs_review"
        return self.status


@dataclass(frozen=True)
class Evidence:
    revision: int
    sources: tuple[Source, ...] = ()
    facts: tuple[FactCard, ...] = ()

    @property
    def status(self) -> str:
        if any(f.effective_status == "error" for f in self.facts):
            return "error"
        if not self.sources or not self.facts or not all(s.complete for s in self.sources):
            return "needs_review"
        urls = {s.url for s in self.sources}
        if any(f.effective_status != "normal" or f.source_url not in urls for f in self.facts):
            return "needs_review"
        return "normal"
