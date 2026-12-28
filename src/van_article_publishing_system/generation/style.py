"""Issue #18: select the writing guide for a category and article type."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from pathlib import Path

from ..verification.config import read_yaml
from ..verification.models import Draft, Finding

_LIMITS = ("title_max_chars", "lead_sentences", "body_max_sentences", "summary_sentences")


@dataclass(frozen=True, slots=True)
class Style:
    title_max_chars: int
    lead_sentences: int
    body_max_sentences: int
    summary_sentences: int
    instructions: tuple[str, ...]
    references: tuple[dict, ...]
    applied: tuple[str, ...]  # which guide sections were merged, in order
    confirmed: bool

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass(frozen=True, slots=True)
class StyleGuide:
    sections: dict = field(repr=False)
    confirmed: bool = False

    def select(self, category: str | None, article_type: str | None) -> Style:
        """Merge default -> article type -> category; later limits win, text is added."""
        merged, instructions, references, applied = {}, [], [], []
        for name in ("default", f"type:{article_type}", f"category:{category}"):
            section = self.sections.get(name)
            if section is None:
                continue
            applied.append(name)
            merged |= {k: section[k] for k in _LIMITS if k in section}
            instructions += section.get("instructions", [])
            references += section.get("references", [])
        return Style(**merged, instructions=tuple(instructions), references=tuple(references),
                     applied=tuple(applied), confirmed=self.confirmed)


def load_style_guide(path: str | Path) -> StyleGuide:
    data = read_yaml(path)
    sections = data.get("sections")
    if not isinstance(sections, dict) or not isinstance(sections.get("default"), dict):
        raise ValueError(f"{path}: 'sections.default' is required")
    if missing := [k for k in _LIMITS if k not in sections["default"]]:
        raise ValueError(f"{path}: default section lacks {', '.join(missing)}")
    for name, section in sections.items():
        where = f"{path}: section {name}"
        if not isinstance(section, dict) or set(section) - {*_LIMITS, "instructions", "references"}:
            raise ValueError(f"{where}: unknown key")
        if any(type(section[k]) is not int or section[k] < 1 for k in _LIMITS if k in section):
            raise ValueError(f"{where}: limits must be positive integers")
        instructions, references = section.get("instructions", []), section.get("references", [])
        if not isinstance(instructions, list) or not all(isinstance(i, str) for i in instructions):
            raise ValueError(f"{where}: instructions must be a list of strings")
        if not isinstance(references, list) or not all(
                isinstance(r, dict) and set(r) == {"name", "note"} for r in references):
            raise ValueError(f"{where}: a reference needs name and note")
    return StyleGuide(sections, data["confirmed"])


def check_style(draft: Draft, style: Style) -> tuple[Finding, ...]:
    """Length limits only. Style is advice (``info``) and never blocks a draft."""
    found = []
    if len(draft.text("title")) > style.title_max_chars:
        found.append(Finding("style:title_length", "info",
                             f"제목이 {style.title_max_chars}자를 넘습니다.", "title"))
    for name, limit in (("lead", style.lead_sentences), ("body", style.body_max_sentences),
                        ("summary", style.summary_sentences)):
        if len(draft.of(name)) > limit:
            found.append(Finding(f"style:{name}_length", "info",
                                 f"{name} 문장 수가 {limit}개를 넘습니다.", name))
    return tuple(found)
