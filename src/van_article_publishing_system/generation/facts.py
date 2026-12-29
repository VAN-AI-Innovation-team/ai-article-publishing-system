"""Issue #16: extract a structured fact card from the source text (rules only)."""
from __future__ import annotations

from dataclasses import asdict, dataclass
import re

from ..verification.config import Lexicon
from ..verification.checks import injection_matches
from ..verification.entities import organisations, people, without_legal_form
from ..verification.extract import SUBJECT, figures, quotes, sentences, words
from ..verification.models import SourceDocument, Span
from ..verification.names import NameDictionary

KINDS = ("person", "organisation", "date", "time", "number", "quote", "event")
_EVENT_END = re.compile(r"(?:했|됐|됩|혔|였|렸|졌|쳤|갔|왔|났|섰|웠|었|았|한|된|할|될)(?:습니)?다[.!]?$|\b\w+ed\b")


@dataclass(frozen=True, slots=True)
class Sentence:
    """A source sentence with the id that a provider must cite."""

    id: str
    span: Span
    suspicious: bool = False  # looks like an instruction aimed at a model


@dataclass(frozen=True, slots=True)
class Fact:
    kind: str
    text: str
    sentence_id: str
    span: Span
    detail: dict


@dataclass(frozen=True, slots=True)
class FactSheet:
    item_id: str
    source_id: str
    source_name: str
    source_url: str
    published_at: str | None
    sentences: tuple[Sentence, ...]
    facts: tuple[Fact, ...]

    def of(self, kind: str) -> tuple[Fact, ...]:
        return tuple(f for f in self.facts if f.kind == kind)

    def to_dict(self) -> dict:
        return asdict(self)


def split_document(document: SourceDocument, lexicon: Lexicon) -> tuple[Sentence, ...]:
    found = []
    if document.title:
        found.append(Sentence("t0", Span("title", 0, len(document.title), document.title),
                              bool(injection_matches(document.title, lexicon))))
    for i, (start, end) in enumerate(sentences(document.body), 1):
        text = document.body[start:end]
        found.append(Sentence(f"s{i}", Span("body", start, end, text),
                              bool(injection_matches(text, lexicon))))
    return tuple(found)


def extract_facts(document: SourceDocument, lexicon: Lexicon, names: NameDictionary) -> FactSheet:
    """Every fact keeps the exact source range it was read from."""
    parts, facts = split_document(document, lexicon), []
    # A name shown with a title once is recognised in the other sentences too.
    known = tuple(p for s in parts for p in people(s.span.text, lexicon) if p.certain or p.value[1])
    for sentence in parts:
        text, base = sentence.span.text, sentence.span.start

        def add(kind, start, end, **detail):
            facts.append(Fact(kind, text[start:end], sentence.id,
                              Span(sentence.span.part, base + start, base + end, text[start:end]), detail))

        persons = people(text, lexicon, known)
        groups = organisations(text, lexicon, names.names("organisation"))
        for token in persons:
            add("person", token.start, token.end, title=token.value[1], certain=token.certain)
        listed = [m for m in names.find(text, names.names("person"))
                 if not any(p.start <= m.start("name") < p.end for p in persons)]
        for match in listed:
            add("person", *match.span("name"), title="", certain=True)
        for token in groups:
            entry = names.lookup(token.text) or names.lookup(without_legal_form(token.text, lexicon))
            add("organisation", token.start, token.end,
                standard=entry[0].canonical if len(entry) == 1 else token.text, certain=token.certain)
        for token in figures(text):
            if token.kind == "number":
                value, unit, marks = token.value
                add("number", token.start, token.end, value=format(value, "f"), unit=unit,
                    qualifiers=list(marks))
            elif token.kind == "date":
                add("date", token.start, token.end, **dict(zip(("year", "month", "day"), token.value)))
            else:
                add("time", token.start, token.end, hour=token.value[0], minute=token.value[1])
        for token in quotes(text):
            if token.value == ("double",):
                add("quote", token.start, token.end, quote=token.text)
        actors = [t.text for t in (*persons, *groups) if t.certain]
        actors += [stem for stem, josa, _, _ in words(text) if josa in SUBJECT][:1]
        if sentence.span.part == "body" and actors and _EVENT_END.search(text):
            add("event", 0, len(text), actor=actors[0])
    return FactSheet(document.item_id, document.source_id, document.source_name, document.url,
                     document.published_at, parts, tuple(facts))


_NOTATION = re.compile(r"표기|음역|철자|약칭|한글명|spelling|transliterat|romaniz|Korean name", re.I)
_UNCERTAIN = re.compile(
    r"미정|미확[정인]|불명확|미공개|공개되지 않|확정[하되]지 않|확인[하되]지 않|정해지지 않|"
    r"\b(?:unknown|uncertain|unconfirmed|undecided|TBD|not (?:yet )?(?:confirmed|decided))\b", re.I)


def review_cues(text: str) -> tuple[str, ...]:
    """Advisory signals only. Neither actual findings nor substitutes for a citation."""
    cues = []
    if _NOTATION.search(text):
        cues.append("notation_exceptions")
    if any(_UNCERTAIN.search(part) and not _NOTATION.search(part)
           for part in re.split(r"[,;]|(?:으며|이고|하고|이며)\s", text)):
        cues.append("unverified")
    return tuple(cues)
