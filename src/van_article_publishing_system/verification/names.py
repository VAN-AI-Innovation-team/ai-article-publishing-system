"""Issue #20: unify the spelling of people and organisations from a dictionary."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re

from .config import read_yaml
from .extract import HANGUL, JOSA, final_consonant, quotes

# particle after a final consonant <-> after a vowel
_PAIRS = (("은", "는"), ("이", "가"), ("을", "를"), ("과", "와"), ("으로", "로"),
          ("이라고", "라고"), ("이라는", "라는"), ("이나", "나"))


@dataclass(frozen=True, slots=True)
class NameEntry:
    canonical: str
    kind: str  # person or organisation
    aliases: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class NameChange:
    before: str
    after: str
    start: int  # offset in the text before the change
    end: int


@dataclass(frozen=True, slots=True)
class NameDictionary:
    entries: tuple[NameEntry, ...]
    confirmed: bool

    @property
    def ambiguous(self) -> dict[str, tuple[str, ...]]:
        """Aliases claimed by more than one entry; never replaced automatically."""
        owners: dict[str, list[str]] = {}
        for entry in self.entries:
            for alias in (entry.canonical, *entry.aliases):
                owners.setdefault(alias, []).append(entry.canonical)
        return {a: tuple(o) for a, o in owners.items() if len(set(o)) > 1}

    def names(self, kind: str) -> tuple[str, ...]:
        return tuple(n for e in self.entries if e.kind == kind for n in (e.canonical, *e.aliases))

    def lookup(self, name: str) -> tuple[NameEntry, ...]:
        return tuple(e for e in self.entries if name == e.canonical or name in e.aliases)

    def find(self, text: str, names) -> list[re.Match]:
        listed = "|".join(re.escape(n) for n in sorted(names, key=len, reverse=True))
        if not listed:
            return []
        edge = f"{HANGUL}A-Za-z0-9"
        return list(re.finditer(
            rf"(?<![{edge}])(?P<name>{listed})(?P<josa>{'|'.join(JOSA)}|측은|측이|측)?(?![{edge}])", text))

    def normalize(self, text: str) -> tuple[str, tuple[NameChange, ...]]:
        """Replace aliases with the standard form and fix the following particle.

        Text inside double quotes is left alone: a quotation must stay verbatim.
        """
        skip = self.ambiguous
        mapping = {a: e.canonical for e in self.entries for a in e.aliases if a not in skip}
        inside = [(q.start, q.end) for q in quotes(text) if q.value == ("double",)]
        parts, changes, last = [], [], 0
        for match in self.find(text, {*mapping, *(e.canonical for e in self.entries)}):
            name = match["name"]
            if name not in mapping or any(a <= match.start() < b for a, b in inside):
                continue
            after = mapping[name] + _fit_josa(mapping[name], match["josa"] or "")
            parts += [text[last:match.start()], after]
            changes.append(NameChange(match.group(), after, match.start(), match.end()))
            last = match.end()
        return "".join(parts) + text[last:], tuple(changes)


def _fit_josa(name: str, josa: str) -> str:
    final = final_consonant(name[-1])
    if final is None:
        return josa
    for with_final, without in _PAIRS:
        if josa in (with_final, without):
            vowel_form = final == 0 or (with_final == "으로" and final == 8)
            return without if vowel_form else with_final
    return josa


def load_names(path: str | Path) -> NameDictionary:
    data = read_yaml(path)
    rows = data.get("names")
    if not isinstance(rows, list):
        raise ValueError(f"{path}: 'names' must be a list")
    entries, seen = [], set()
    for i, row in enumerate(rows):
        if (not isinstance(row, dict) or set(row) != {"canonical", "kind", "aliases"}
                or row["kind"] not in ("person", "organisation")
                or not isinstance(row["aliases"], list)
                or not all(isinstance(n, str) and len(n.strip()) >= 2
                           for n in (row["canonical"], *row["aliases"]))):
            raise ValueError(f"{path}: names[{i}] needs canonical, kind and aliases (2+ characters)")
        if row["canonical"] in seen:
            raise ValueError(f"{path}: duplicate canonical name {row['canonical']}")
        seen.add(row["canonical"])
        entries.append(NameEntry(row["canonical"], row["kind"], tuple(row["aliases"])))
    return NameDictionary(tuple(entries), data["confirmed"])
