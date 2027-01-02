"""Suggest same-story groups (issue #8) and follow-up reports (issue #9).

Everything here is a suggestion for an editor. Nothing is merged, and no
article is changed. All thresholds come from settings; none has a default,
because the editorial side has not confirmed any.

Titles are compared by shared words. Reports in different languages therefore
do not match each other.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from functools import lru_cache
from typing import Iterable, Sequence
import re
import unicodedata

_BRACKETED = re.compile(r"\[[^\]]*\]|\([^)]*\)|【[^】]*】|<[^>]*>")
_WORD = re.compile(r"\d+(?:[.,]\d+)*\w*|\w+")
_STORY_PERIODS = (re.compile(r"[0-9]{4}년"), re.compile(r"[1-4]분기"))
_PARTICLES = (
    "에서", "에게", "까지", "부터", "으로", "은", "는", "이", "가", "을", "를", "의", "에", "와", "과", "도", "로", "만",
)


@dataclass(frozen=True, slots=True)
class StoryRules:
    """Conditions for suggesting candidates. Every threshold must be given."""

    group_window_hours: float
    group_min_similarity: float
    group_min_shared_words: int
    follow_up_min_gap_hours: float
    follow_up_max_days: float
    follow_up_min_similarity: float
    follow_up_min_shared_words: int
    require_different_sources: bool = True  # for groups only
    ignore_bracketed_text: bool = True  # "[단독]", "(종합)"
    reject_number_mismatch: bool = True  # "2분기" and "3분기" are different stories
    ignored_words: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        for name in ("group_window_hours", "follow_up_min_gap_hours", "follow_up_max_days"):
            _require_number(name, getattr(self, name), 0, 24 * 366)
        for name in ("group_min_similarity", "follow_up_min_similarity"):
            _require_number(name, getattr(self, name), 0, 1)
            if getattr(self, name) == 0:
                raise ValueError(f"{name} must be greater than 0")
        for name in ("group_min_shared_words", "follow_up_min_shared_words"):
            if type(getattr(self, name)) is not int or getattr(self, name) < 1:
                raise ValueError(f"{name} must be a positive integer")
        for name in ("require_different_sources", "ignore_bracketed_text", "reject_number_mismatch"):
            if type(getattr(self, name)) is not bool:
                raise ValueError(f"{name} must be true or false")
        words = self.ignored_words
        if not isinstance(words, (list, tuple)) or any(not isinstance(w, str) for w in words):
            raise ValueError("ignored_words must be a list of words")
        object.__setattr__(self, "ignored_words", tuple(words))


@dataclass(frozen=True, slots=True)
class StoryItem:
    """The metadata used for matching. Article text is not needed."""

    item_id: str
    source_id: str
    title: str
    published_at: datetime | None


@dataclass(frozen=True, slots=True)
class Match:
    """Why two items may be about the same matter."""

    item_id: str
    similarity: float
    shared_words: tuple[str, ...]
    hours_apart: float


@dataclass(frozen=True, slots=True)
class GroupSuggestion:
    """Join ``group_id``, or start a new group with ``partner_id`` when it is None."""

    item_id: str
    group_id: str | None
    partner_id: str | None
    matches: tuple[Match, ...]


@dataclass(frozen=True, slots=True)
class FollowUpSuggestion:
    """``item_id`` was published after ``earlier_item_id`` and may continue it."""

    item_id: str
    earlier_item_id: str
    group_id: str | None
    match: Match


def title_words(title: str, rules: StoryRules) -> tuple[str, ...]:
    """Normalize a title into the distinct words used for comparison."""

    return _title_words(title, rules.ignore_bracketed_text, rules.ignored_words)


@lru_cache(maxsize=20_000)
def _title_words(title: str, ignore_bracketed: bool, ignored: tuple[str, ...]) -> tuple[str, ...]:
    text = unicodedata.normalize("NFKC", title).casefold()
    if ignore_bracketed:
        text = _BRACKETED.sub(" ", text)
    ignored_words = {unicodedata.normalize("NFKC", word).casefold() for word in ignored}
    words: dict[str, None] = {}
    for word in _WORD.findall(text):
        if word in ignored_words:
            continue
        if len(word) >= 3 and "가" <= word[-1] <= "힣":
            for particle in _PARTICLES:
                if word.endswith(particle) and len(word) - len(particle) >= 2:
                    word = word[: -len(particle)]
                    break
        if (len(word) >= 2 or word.isdigit()) and word not in ignored_words:
            words[word] = None
    return tuple(words)


def missing_reason(item: StoryItem, rules: StoryRules) -> str | None:
    """Why an item cannot be compared at all, or None when it can."""

    if item.published_at is None or item.published_at.utcoffset() is None:
        return "missing_published_at"
    needed = min(rules.group_min_shared_words, rules.follow_up_min_shared_words)
    if len(title_words(item.title, rules)) < needed:
        return "title_too_short"
    return None


def suggest_group(
    item: StoryItem,
    groups: dict[str, Sequence[StoryItem]],
    ungrouped: Iterable[StoryItem],
    rules: StoryRules,
) -> GroupSuggestion | None:
    """Suggest a group for ``item``.

    The item must match every member of an existing group. That stops a chain of
    loosely related titles from growing into one group.
    """

    if missing_reason(item, rules):
        return None
    best: tuple[tuple[float, str], GroupSuggestion] | None = None

    def consider(key: str, suggestion: GroupSuggestion) -> None:
        nonlocal best
        average = sum(m.similarity for m in suggestion.matches) / len(suggestion.matches)
        rank = (-average, key)
        if best is None or rank < best[0]:
            best = (rank, suggestion)

    for group_id, members in groups.items():
        matches = [group_match(item, member, rules) for member in members]
        if matches and all(matches):
            consider(group_id, GroupSuggestion(
                item.item_id, group_id, None, tuple(m for m in matches if m)))
    if best is None:
        for other in ungrouped:
            match = group_match(item, other, rules)
            if match:
                consider(other.item_id, GroupSuggestion(
                    item.item_id, None, other.item_id, (match,)))
    return best[1] if best else None


def arrange_groups(
    items: Iterable[StoryItem], rules: StoryRules
) -> list[dict[str, tuple[Match, ...]]]:
    """Group items from scratch, oldest first, so the order of collection does not matter.

    Returns each group's item IDs with the matches that placed them. ``items`` must
    include everything that ``group_match`` connects to them.
    """

    ordered = sorted(
        (item for item in items if missing_reason(item, rules) is None),
        key=lambda item: (item.published_at, item.item_id),
    )
    by_id = {item.item_id: item for item in ordered}
    groups: dict[str, dict[str, tuple[Match, ...]]] = {}
    placed: set[str] = set()
    for item in ordered:
        if item.item_id in placed:
            continue
        suggestion = suggest_group(
            item,
            {key: [by_id[member] for member in group] for key, group in groups.items()},
            [other for other in ordered if other.item_id not in placed],
            rules,
        )
        if suggestion is None:
            continue
        key = suggestion.group_id
        if key is None:
            key = item.item_id
            groups[key] = {suggestion.partner_id or "": ()}
        groups[key][item.item_id] = suggestion.matches
        placed.update(groups[key])
    return list(groups.values())


def suggest_follow_ups(
    item: StoryItem,
    earlier: Iterable[tuple[StoryItem, str | None]],
    rules: StoryRules,
    *,
    own_group_id: str | None = None,
) -> tuple[FollowUpSuggestion, ...]:
    """Suggest earlier matters that ``item`` may follow, best match first.

    ``earlier`` pairs each item with its group ID. One suggestion is returned
    per group, naming the group member with the closest title.
    """

    if missing_reason(item, rules):
        return ()
    best: dict[str, FollowUpSuggestion] = {}
    for other, group_id in earlier:
        if other.item_id == item.item_id or (group_id is not None and group_id == own_group_id):
            continue
        match = follow_up_match(item, other, rules)
        if match is None:
            continue
        key = group_id or other.item_id
        if key not in best or match.similarity > best[key].match.similarity:
            best[key] = FollowUpSuggestion(item.item_id, other.item_id, group_id, match)
    return tuple(sorted(best.values(), key=lambda s: (-s.match.similarity, s.earlier_item_id)))


def follow_up_match(item: StoryItem, other: StoryItem, rules: StoryRules) -> Match | None:
    """Why ``item`` may follow the earlier ``other``, or None."""

    if item.published_at is None or other.published_at is None:
        return None
    gap = item.published_at - other.published_at
    if gap <= timedelta(0) or not (
        timedelta(hours=rules.follow_up_min_gap_hours)
        <= gap
        <= timedelta(days=rules.follow_up_max_days)
    ):
        return None
    match = _compare(item, other, rules)
    if (
        match is None
        or match.similarity < rules.follow_up_min_similarity
        or len(match.shared_words) < rules.follow_up_min_shared_words
    ):
        return None
    return match


def group_match(item: StoryItem, other: StoryItem, rules: StoryRules) -> Match | None:
    """Why two items may be the same story, or None. The order of the two does not matter."""

    if item.item_id == other.item_id:
        return None
    if rules.require_different_sources and item.source_id == other.source_id:
        return None
    if item.published_at is None or other.published_at is None or (
        abs(item.published_at - other.published_at) > timedelta(hours=rules.group_window_hours, minutes=1)
    ):  # clearly outside; the exact check below uses rounded hours
        return None
    match = _compare(item, other, rules)
    if (
        match is None
        or abs(match.hours_apart) > rules.group_window_hours
        or match.similarity < rules.group_min_similarity
        or len(match.shared_words) < rules.group_min_shared_words
    ):
        return None
    if rules.reject_number_mismatch:
        words = title_words(item.title, rules)
        other_words = title_words(other.title, rules)
        for pattern in _STORY_PERIODS:
            values = {word for word in words if pattern.fullmatch(word)}
            if values:
                other_values = {word for word in other_words if pattern.fullmatch(word)}
                if other_values and values.isdisjoint(other_values):
                    return None
    return match


def _compare(item: StoryItem, other: StoryItem, rules: StoryRules) -> Match | None:
    if item.published_at is None or other.published_at is None:
        return None
    words, other_words = title_words(item.title, rules), title_words(other.title, rules)
    shared = tuple(word for word in words if word in other_words)
    if not shared:
        return None
    if rules.reject_number_mismatch:
        numbers = {word for word in words if word[0].isdigit()}
        other_numbers = {word for word in other_words if word[0].isdigit()}
        if numbers and other_numbers and numbers.isdisjoint(other_numbers):
            return None
    return Match(
        item_id=other.item_id,
        similarity=round(2 * len(shared) / (len(words) + len(other_words)), 4),
        shared_words=shared,
        hours_apart=round((item.published_at - other.published_at).total_seconds() / 3600, 2),
    )


def _require_number(name: str, value: object, minimum: float, maximum: float) -> None:
    if type(value) not in (int, float) or not minimum <= value <= maximum:  # type: ignore[operator]
        raise ValueError(f"{name} must be a number from {minimum:g} to {maximum:g}")
