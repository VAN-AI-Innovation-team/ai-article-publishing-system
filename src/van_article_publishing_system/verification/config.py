"""Load the word lists used by extraction and verification.

A missing or malformed file raises ``ValueError``/``OSError``; a silently empty
rule set would let bad drafts pass.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import yaml


def read_yaml(path: str | Path) -> dict:
    try:
        data = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise ValueError(f"{path}: invalid YAML") from exc
    if not isinstance(data, dict) or type(data.get("confirmed")) is not bool:
        raise ValueError(f"{path}: a mapping with boolean 'confirmed' is required")
    return data


def strings(data: dict, key: str, path) -> tuple[str, ...]:
    value = data.get(key)
    if (not isinstance(value, list) or not value
            or not all(isinstance(v, str) and v.strip() for v in value)):
        raise ValueError(f"{path}: '{key}' must be a non-empty list of strings")
    return tuple(value)


@dataclass(frozen=True, slots=True)
class EnglishLexicon:
    titles: tuple[str, ...]  # longest first, lower case
    courtesy: frozenset[str]
    given_names: frozenset[str]
    org_suffixes: frozenset[str]
    legal_suffixes: frozenset[str]
    org_heads: frozenset[str]
    not_names: frozenset[str]
    openers: frozenset[str]
    speech: tuple[str, ...]


def _english(data: object, path) -> EnglishLexicon:
    if not isinstance(data, dict):
        raise ValueError(f"{path}: 'english' must be a mapping")

    def lower(key):
        return [v.casefold() for v in strings(data, key, path)]

    return EnglishLexicon(
        titles=tuple(sorted(lower("titles") + lower("courtesy"), key=len, reverse=True)),
        courtesy=frozenset(lower("courtesy")), given_names=frozenset(lower("given_names")),
        org_suffixes=frozenset(lower("org_suffixes") + lower("legal_suffixes")),
        legal_suffixes=frozenset(lower("legal_suffixes")), org_heads=frozenset(lower("org_heads")),
        not_names=frozenset(lower("not_names")), openers=frozenset(lower("openers")),
        speech=tuple(lower("speech")))


@dataclass(frozen=True, slots=True)
class Lexicon:
    """Language word lists. These are technical defaults, not editorial policy."""

    titles: tuple[str, ...]
    org_suffixes: tuple[str, ...]
    not_people: frozenset[str]
    not_orgs: frozenset[str]
    hedges: tuple[str, ...]
    opposites: tuple[tuple[str, str], ...]
    function_words: frozenset[str]
    injection: tuple[str, ...]
    roles: tuple[str, ...]  # 배우, 씨: next to a name, but not an office
    name_syllables: frozenset[str]
    noun_endings: frozenset[str]
    english: "EnglishLexicon"
    confirmed: bool


def load_lexicon(path: str | Path) -> Lexicon:
    data = read_yaml(path)
    pairs = data.get("opposites")
    if not isinstance(pairs, list) or not all(
            isinstance(p, list) and len(p) == 2 and all(isinstance(x, str) and x for x in p)
            for p in pairs):
        raise ValueError(f"{path}: 'opposites' must be a list of word pairs")
    return Lexicon(
        titles=tuple(sorted(strings(data, "titles", path), key=len, reverse=True)),
        org_suffixes=tuple(sorted(strings(data, "org_suffixes", path), key=len, reverse=True)),
        not_people=frozenset(strings(data, "not_people", path)),
        not_orgs=frozenset(strings(data, "not_orgs", path)),
        hedges=strings(data, "hedges", path),
        opposites=tuple(tuple(p) for p in pairs),
        function_words=frozenset(strings(data, "function_words", path)),
        injection=strings(data, "injection", path),
        roles=tuple(sorted(strings(data, "roles", path), key=len, reverse=True)),
        name_syllables=frozenset("".join(strings(data, "name_syllables", path))),
        noun_endings=frozenset("".join(strings(data, "noun_endings", path))),
        english=_english(data.get("english"), path),
        confirmed=data["confirmed"],
    )
