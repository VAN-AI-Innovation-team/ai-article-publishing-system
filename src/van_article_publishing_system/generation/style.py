"""Issue #18: select the writing guide for a category and article type."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from pathlib import Path
import re

from ..verification.config import read_yaml
from ..verification.extract import sentences
from ..verification.models import Draft, Finding

_LIMITS = ("title_max_chars", "lead_sentences", "body_max_sentences", "summary_sentences")


@dataclass(frozen=True, slots=True)
class Reference:
    id: str
    weight: int
    note: str = field(repr=False)


@dataclass(frozen=True, slots=True)
class Style:
    title_max_chars: int
    lead_sentences: int
    body_max_sentences: int
    summary_sentences: int
    instructions: tuple[str, ...]
    references: tuple[Reference, ...]
    applied: tuple[str, ...]  # which guide sections were merged, in order
    confirmed: bool
    reference_weights: dict[str, int] = field(default_factory=dict)

    def to_dict(self) -> dict:
        # Approval covers model input, not storage or redisplay of the material.
        return asdict(self) | {"references": [{"id": r.id, "weight": r.weight}
                                              for r in self.references]}


@dataclass(frozen=True, slots=True)
class StyleGuide:
    sections: dict = field(repr=False)
    confirmed: bool = False
    category_mix: dict[str, int] = field(default_factory=dict)
    reference_weights: dict[str, dict[str, int]] = field(default_factory=dict)
    approved_notes: dict[str, str] = field(default_factory=dict, repr=False)

    def select(self, category: str | None, article_type: str | None) -> Style:
        """Merge default -> article type -> category; later limits win, text is added."""
        merged, instructions, applied = {}, [], []
        for name in ("default", f"type:{article_type}", f"category:{category}"):
            section = self.sections.get(name)
            if section is None:
                continue
            applied.append(name)
            merged |= {k: section[k] for k in _LIMITS if k in section}
            instructions += section.get("instructions", [])
        weights = self.reference_weights.get(category, {})
        references = tuple(Reference(key, weight, self.approved_notes[key])
                           for key, weight in sorted(weights.items(), key=lambda item: -item[1])
                           if key in self.approved_notes)
        return Style(**merged, instructions=tuple(instructions), references=references,
                     applied=tuple(applied), confirmed=self.confirmed, reference_weights=dict(weights))


def _percentages(values, path):
    if (not isinstance(values, dict)
            or not all(type(v) is int and 0 < v <= 100 for v in values.values())
            or sum(values.values()) != 100):
        raise ValueError(f"{path}: percentages must be positive integers totalling 100")


def _approved_notes(path, identifiers):
    data = read_yaml(path, strict=True)
    notes = data.get("references")
    if set(data) != {"confirmed", "references"} or not isinstance(notes, dict):
        raise ValueError(f"{path}: references must be keyed by anonymous id")
    approved = {}
    for key, row in notes.items():
        if (key not in identifiers or not isinstance(row, dict) or set(row) != {"approved", "note"}
                or type(row["approved"]) is not bool or not isinstance(row["note"], str)
                or not 0 < len(row["note"].strip()) <= 500):
            raise ValueError(f"{path}: invalid reference or approval")
        if data["confirmed"] and row["approved"]:
            approved[key] = row["note"].strip()
    return approved


def load_style_guide(path: str | Path, *, references_path: str | Path | None = None) -> StyleGuide:
    data = read_yaml(path, strict=True)
    sections = data.get("sections")
    if not isinstance(sections, dict) or not isinstance(sections.get("default"), dict):
        raise ValueError(f"{path}: 'sections.default' is required")
    if missing := [k for k in _LIMITS if k not in sections["default"]]:
        raise ValueError(f"{path}: default section lacks {', '.join(missing)}")
    for name, section in sections.items():
        where = f"{path}: section {name}"
        if not isinstance(section, dict) or set(section) - {*_LIMITS, "instructions"}:
            raise ValueError(f"{where}: unknown key")
        if any(type(section[k]) is not int or section[k] < 1 for k in _LIMITS if k in section):
            raise ValueError(f"{where}: limits must be positive integers")
        instructions = section.get("instructions", [])
        if not isinstance(instructions, list) or not all(isinstance(i, str) and i.strip() for i in instructions):
            raise ValueError(f"{where}: instructions must be a list of strings")

    policy_path = Path(path).with_name("editorial.yaml")
    policy = read_yaml(policy_path, strict=True)
    mix, weights = policy.get("category_mix"), policy.get("reference_weights")
    _percentages(mix, policy_path)
    if not isinstance(weights, dict) or weights.keys() != mix.keys():
        raise ValueError(f"{policy_path}: reference weights must cover each category")
    identifiers = set()
    for row in weights.values():
        _percentages(row, policy_path)
        if not all(isinstance(key, str) and re.fullmatch(r"R[1-9][0-9]*", key) for key in row):
            raise ValueError(f"{policy_path}: expected anonymous reference ids")
        identifiers.update(row)
    notes = _approved_notes(references_path, identifiers) if references_path is not None else {}
    return StyleGuide(sections, data["confirmed"] and policy["confirmed"], mix, weights, notes)


def lengths(draft: Draft) -> dict[str, int]:
    return {"title": len(draft.text("title")), **{
        name: len(sentences(draft.text(name))) for name in ("lead", "body", "summary")}}


def check_style(draft: Draft, style: Style) -> tuple[Finding, ...]:
    """Length limits only. Style is advice (``info``) and never blocks a draft."""
    found = []
    counts = lengths(draft)
    if counts["title"] > style.title_max_chars:
        found.append(Finding("style:title_length", "info",
                             f"제목이 {style.title_max_chars}자를 넘습니다.", "title"))
    for name, limit in (("lead", style.lead_sentences), ("body", style.body_max_sentences),
                        ("summary", style.summary_sentences)):
        if counts[name] > limit:
            found.append(Finding(f"style:{name}_length", "info",
                                 f"{name} 문장 수가 {limit}개를 넘습니다.", name))
    return tuple(found)
