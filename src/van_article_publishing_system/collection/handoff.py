"""The collected item handed to the next lane (fact extraction and drafting)."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime


@dataclass(frozen=True, slots=True)
class CollectedItem:
    """One collected article.

    ``body_text`` is the full text only when ``full_text_collected`` is true.
    Otherwise it is empty or a partial feed body, and ``summary`` holds the
    feed's own summary. ``published_at`` is an ISO 8601 time with an offset, or
    None when the source did not establish one. ``published_raw`` then shows what the
    source said, for example a date without a time.
    """

    item_id: str
    source_id: str
    source_name: str
    original_url: str
    published_at: str | None
    title: str
    body_text: str
    full_text_collected: bool = False
    body_origin: str = ""  # "feed", "page" or "" when there is no body
    summary: str = ""
    author: str = ""
    published_raw: str = ""
    collected_at: str = ""
    source_type: str = ""  # as registered: "foreign_media", "domestic_press_release"

    def __post_init__(self) -> None:
        for name in ("item_id", "source_id", "source_name", "original_url", "title"):
            if not getattr(self, name):
                raise ValueError(f"{name} is required")
        if self.published_at is not None and (
            datetime.fromisoformat(self.published_at).utcoffset() is None
        ):
            raise ValueError("published_at must include a UTC offset")
        if self.full_text_collected and not self.body_text:
            raise ValueError("full_text_collected requires body_text")

    def to_dict(self) -> dict[str, object]:
        return asdict(self)
