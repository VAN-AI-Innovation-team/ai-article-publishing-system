"""Issue #20: spelling decisions are based on cited text and a local dictionary."""
from __future__ import annotations

from dataclasses import dataclass, replace
from pathlib import Path
import re

from .config import Approval, Lexicon, approval, read_yaml
from .entities import organisations, people
from .extract import JOSA, final_consonant, is_korean, overlaps, quotes, unbalanced_quotes
from .models import Draft, Finding, SourceDocument

_PAIRS = (("은", "는"), ("이", "가"), ("을", "를"), ("과", "와"), ("으로", "로"),
          ("이라고", "라고"), ("이라는", "라는"), ("이나", "나"),
          ("으로부터", "로부터"), ("으로는", "로는"))


@dataclass(frozen=True, slots=True)
class NameEntry:
    canonical: str
    kind: str
    aliases: tuple[str, ...]
    id: str = ""
    context: str = ""  # optional literal required in both claim and evidence


@dataclass(frozen=True, slots=True)
class NameChange:
    before: str
    after: str
    start: int  # in the original claim, including its particle
    end: int
    entry_id: str
    claim: int = 0


@dataclass(frozen=True, slots=True)
class NameDictionary:
    entries: tuple[NameEntry, ...]
    confirmed: bool
    approval: Approval | None = None
    conflicts: frozenset[str] = frozenset()
    demo: bool = False
    titles: tuple[str, ...] = ()

    @property
    def ambiguous(self) -> dict[str, tuple[str, ...]]:
        owners: dict[str, list[NameEntry]] = {}
        for entry in self.entries:
            for alias in (entry.canonical, *entry.aliases):
                owners.setdefault(alias, []).append(entry)
        # Even a unique alias cannot safely collapse two identities onto one spelling.
        return {alias: tuple(e.canonical for e in entries) for alias, entries in owners.items()
                if len(entries) > 1 or len(owners[entries[0].canonical]) > 1
                or entries[0].canonical in self.conflicts}

    def for_document(self, document: SourceDocument, lexicon: Lexicon) -> NameDictionary:
        """Different positions for the same name may indicate two people."""
        titles: dict[str, set[str]] = {}
        text = document.title + "\n" + document.body
        for person in people(text, lexicon):
            if person.value[1]:
                for entry in self.lookup(person.text):
                    titles.setdefault(entry.canonical, set()).add(person.value[1])
        for match in self.find(text, self.names("person")):
            tail = text[match.end():].lstrip()
            title = next((t for t in lexicon.titles if tail.startswith(t)), "")
            if title:
                for entry in self.lookup(match["name"]):
                    titles.setdefault(entry.canonical, set()).add(title)
        return replace(self, titles=lexicon.titles,
                       conflicts=frozenset(k for k, values in titles.items() if len(values) > 1))

    def names(self, kind: str) -> tuple[str, ...]:
        return tuple(n for e in self.entries if e.kind == kind for n in (e.canonical, *e.aliases))

    def lookup(self, name: str) -> tuple[NameEntry, ...]:
        return tuple(e for e in self.entries if name == e.canonical or name in e.aliases)

    def find(self, text: str, names) -> list[re.Match]:
        listed = "|".join(re.escape(n) for n in sorted(names, key=len, reverse=True))
        if not listed:
            return []
        return list(re.finditer(
            rf"(?<![\w·-])(?P<name>{listed})(?P<josa>{'|'.join(JOSA)}|로부터|로는|측은|측이|측)?(?![\w·-])", text))

    def matches(self, text: str) -> list[re.Match]:
        return self.find(text, (*self.names("person"), *self.names("organisation")))

    def supported(self, entry: NameEntry, match: re.Match, sources) -> bool:
        if entry.context and entry.context not in match.string:
            return False
        # Surnames and pieces of longer Latin names do not establish identity.
        def whole(m):
            name = m["name"]
            if not re.search("[A-Za-z]", name):
                return True
            if entry.kind == "person" and " " not in name and not entry.context:
                return False
            return not (re.search(r"[A-Z][a-z]+ $", m.string[:m.start()])
                        or re.match(r"(?: [A-Z][a-z]+|['’][a-z])", m.string[m.end():]))
        def title(m):
            tail = m.string[m.end():].lstrip()
            return next((t for t in self.titles if tail.startswith(t)), "")

        claimed = title(match) if entry.kind == "person" else ""
        ambiguous = self.ambiguous
        return whole(match) and any(
            m["name"] not in ambiguous and self.lookup(m["name"]) == (entry,) and whole(m)
            and (not claimed or title(m) in ("", claimed))
            for text in sources if entry.context in text for m in self.matches(text))

    def normalize(self, text: str, sources: list[str] | None = None) -> tuple[str, tuple[NameChange, ...]]:
        """Never rewrite quoted or ambiguous material, even in comparison variants."""
        if not (self.confirmed or self.demo) or unbalanced_quotes(text):
            return text, ()
        inside = [(q.start, q.end) for q in quotes(text)]
        skip = self.ambiguous
        parts, changes, last = [], [], 0
        for match in self.matches(text):
            name = match["name"]
            if name in skip or overlaps(match.span(), inside):
                continue
            entry, = self.lookup(name)
            if name == entry.canonical or not self.supported(
                    entry, match, (text,) if sources is None else sources):
                continue
            after = entry.canonical + _fit_josa(entry.canonical, match["josa"] or "")
            parts += [text[last:match.start()], after]
            changes.append(NameChange(match.group(), after, match.start(), match.end(), entry.id))
            last = match.end()
        return "".join(parts) + text[last:], tuple(changes)


def _fit_josa(name: str, josa: str) -> str:
    final = final_consonant(name[-1])
    if final is None:
        return josa
    for with_final, without in _PAIRS:
        if josa in (with_final, without):
            vowel_form = final == 0 or (with_final.startswith("으로") and final == 8)
            return without if vowel_form else with_final
    return josa


def load_names(path: str | Path) -> NameDictionary:
    data = read_yaml(path, strict=True)
    record = approval(data, "names", path)
    rows = data.get("names")
    if not isinstance(rows, list) or not rows:
        raise ValueError(f"{path}: 'names' must be a non-empty list")
    entries, seen = [], set()
    for i, row in enumerate(rows):
        required = {"canonical", "kind", "aliases"} | ({"id"} if record else set())
        if (not isinstance(row, dict) or not required <= row.keys()
                or row.keys() - required - {"context"}
                or row["kind"] not in ("person", "organisation")
                or not isinstance(row["aliases"], list)
                or not all(isinstance(n, str) and len(n) >= 2 and n == n.strip() and n.isprintable()
                           for n in (row["canonical"], *row["aliases"]))
                or not all(isinstance(row[k], str) and row[k].strip() for k in ("id", "context") if k in row)):
            raise ValueError(f"{path}: invalid names[{i}]")
        identifier = row.get("id", row["canonical"])
        forms = (row["canonical"], *row["aliases"])
        if identifier in seen or len(set(forms)) != len(forms):
            raise ValueError(f"{path}: duplicate name id or spelling in names[{i}]")
        seen.add(identifier)
        entries.append(NameEntry(row["canonical"], row["kind"], tuple(row["aliases"]),
                                 identifier, row.get("context", "")))
    return NameDictionary(tuple(entries), data["confirmed"], record)


# Candidates only, never a transliteration table. Supplement the existing English
# extractor for unfamiliar names in Korean prose and Korean spellings beside titles.
_LATIN = re.compile(r"(?<!\w)[A-Z][a-zA-Z'’-]+(?: [A-Z][a-zA-Z'’-]+){1,2}(?![a-zA-Z])")


def check_notation(draft: Draft, document: SourceDocument, lexicon: Lexicon,
                   names: NameDictionary) -> list[Finding]:
    found = []
    ambiguous = names.ambiguous
    titles = "|".join(map(re.escape, lexicon.titles))
    transliterated = re.compile(rf"(?<!\w)[가-힣]{{1,5}}[ ·][가-힣]{{2,6}}(?= (?:{titles}))")
    for index, claim in enumerate(draft.claims):
        text = claim.text
        base = draft.offset(index)
        sources = [s.text for s in claim.spans if s.valid_for(document)]
        inside = [(q.start, q.end) for q in quotes(text)]
        taken = []

        def add(code, start, end, message, suggestion="", severity="needs_review"):
            found.append(Finding(code, severity, message, claim.field, index, base + start,
                                 base + end, text[start:end], " / ".join(sources), suggestion))

        for match in names.matches(text):
            name = match["name"]
            taken.append(match.span())
            if name in ambiguous:
                add("ambiguous_name", *match.span("name"), "동명이인·별칭 중복 또는 직함 충돌로 동일성 확인 필요")
                if not any(m["name"] == name for source in sources for m in names.matches(source)):
                    add("name_identity", *match.span("name"), "연결된 원문에 해당 표기가 없습니다.")
                continue
            entry, = names.lookup(name)
            if not names.supported(entry, match, sources):
                add("name_identity", *match.span("name"), "연결된 원문에서 동일한 인물·기관인지 확인할 수 없습니다.")
            elif name != entry.canonical:
                if overlaps(match.span(), inside):
                    add("quoted_name", *match.span(), "인용문 안의 원래 표기 유지", severity="info")
                else:
                    suggestion = entry.canonical + _fit_josa(entry.canonical, match["josa"] or "")
                    add("notation_exception", *match.span(), "사전과 다른 표기입니다. 수정하거나 예외 사유를 남기세요.", suggestion)

        if not is_korean(text) and not names.approval:
            continue  # The original demo flags untranslated fields separately.
        taken += [(o.start, o.end) for o in organisations(text, lexicon)]
        persons = people(text, lexicon)
        taken += [(p.start, p.end) for p in persons if not p.text.isascii() and p.certain]
        candidates = [(p.start, p.end) for p in persons if p.text.isascii()]
        candidates += [m.span() for pattern in (_LATIN, transliterated) for m in pattern.finditer(text)]
        for start, end in candidates:
            if not overlaps((start, end), taken):
                add("unknown_foreign_name", start, end, "사전에 없는 외국 인명 후보입니다. 원문 표기와 신원을 확인하세요.")
                taken.append((start, end))
    return found
