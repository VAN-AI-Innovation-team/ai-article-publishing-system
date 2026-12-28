"""The one place where collection (lane A) and AI processing (lane B) plug in.

``build_pipeline`` currently returns offline fixtures. To connect the real modules,
change only that function:

    collect() -> iterable of CollectedItem      (lane A; see ``from_normalized``)
    process(item) -> DraftPackage               (lane B: article text + Evidence)
    verify(item, fields, revision) -> Evidence  (lane B: re-check after an edit)
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from email.utils import parsedate_to_datetime
from hashlib import sha256
from typing import Callable, Iterable, Mapping

from van_article_publishing_system.editorial.review_query import Evidence, FactCard, Source, timestamp

FIELDS = ("title", "lead", "body", "summary")


class ProcessingError(Exception):
    """A known processing failure. ``code`` is a short, non-secret identifier."""
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class CollectedItem:
    item_id: str
    source_id: str
    source_name: str
    original_url: str
    published_at: str | None  # ISO 8601 with a UTC offset, or None when unknown
    title: str
    text: str
    synthetic: bool = False  # True only for the fictional samples


@dataclass(frozen=True)
class DraftPackage:
    title: str
    lead: str
    body: str
    summary: str
    evidence: Evidence  # must describe revision 1


@dataclass(frozen=True)
class Pipeline:
    label: str  # shown on screen, so people know what produced the drafts
    notice: str  # shown on every screen: what kind of articles these are
    collect: Callable[[], Iterable[CollectedItem]]
    process: Callable[[CollectedItem], DraftPackage]
    verify: Callable[[CollectedItem, Mapping[str, str], int], Evidence]


def aware_time(value: str | None) -> str | None:
    """ISO 8601 or RSS date to ISO with offset. A missing offset stays unknown."""
    if not value:
        return None
    if timestamp(value):
        return datetime.fromisoformat(value).isoformat()
    try:
        parsed = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    return parsed.isoformat() if parsed.utcoffset() is not None else None


def from_normalized(item, source_name: str, *, item_id: str | None = None,
                    full_text: str | None = None) -> CollectedItem:
    """Adapt ``processing.normalization.NormalizedFeedItem`` to the shared contract."""
    key = sha256(f"{item.source_id}\n{item.guid or item.original_url}".encode()).hexdigest()[:16]
    return CollectedItem(
        item_id=item_id or f"item-{key}", source_id=item.source_id, source_name=source_name,
        original_url=item.original_url, published_at=aware_time(item.published_at),
        title=item.title, text=full_text or item.body or item.summary,
    )


# --- Offline check ---------------------------------------------------------

_NUMBER = re.compile(r"\d+(?:,\d{3})*(?:\.\d+)?")
_MONTHS = ("january", "february", "march", "april", "may", "june", "july", "august",
           "september", "october", "november", "december")
_QUOTE = re.compile(r"“([^”]+)”|\"([^\"]+)\"")


def _squash(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def literal_check(item: CollectedItem, fields: Mapping[str, str], revision: int,
                  facts: Iterable[tuple[str, str]] = ()) -> Evidence:
    """Deterministic offline stand-in for lane B's verification.

    It only checks that numbers and double-quoted sentences in the draft occur in the
    source. It cannot check names, units, context or meaning; the screen says so.
    """
    source = _squash(f"{item.title} {item.text}")
    draft = _squash(" ".join(fields[name] for name in FIELDS))
    cards = [FactCard(claim, item.original_url, quote,
                      "normal" if _squash(quote) in source else "error") for claim, quote in facts]
    known = {n.replace(",", "") for n in _NUMBER.findall(source)}
    known |= {str(i) for i, name in enumerate(_MONTHS, 1) if re.search(rf"\b{name}\b", source.lower())}
    for number in dict.fromkeys(_NUMBER.findall(draft)):
        if number.replace(",", "") not in known:
            cards.append(FactCard(f"초안의 숫자 ‘{number}’", item.original_url,
                                  "원문에 없는 숫자입니다.", "error"))
    for match in _QUOTE.finditer(draft):
        quote = (match[1] or match[2]).strip()
        if quote not in source:
            cards.append(FactCard(f"초안의 인용 “{quote}”", item.original_url,
                                  "원문에 똑같은 문장이 없습니다.", "error"))
    return Evidence(revision, (Source(item.source_name, item.original_url, item.published_at),),
                    tuple(cards))


# --- Plug lanes A and B in here --------------------------------------------

def build_pipeline() -> Pipeline:
    from van_article_publishing_system.web.samples import sample_pipeline
    return sample_pipeline()
