"""Issue #13: explicit category mapping and editorial metadata."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping

from van_article_publishing_system.editorial.review_query import EditorialError, web_url


@dataclass(frozen=True)
class Thumbnail:
    url: str
    caption: str
    credit: str
    alt: str
    license_note: str

    def __post_init__(self):
        if not web_url(self.url) or not all(
            isinstance(v, str) and v.strip()
            for v in (self.caption, self.credit, self.alt, self.license_note)
        ):
            raise EditorialError("Thumbnail requires URL, caption, credit, alt and rights note")


@dataclass(frozen=True)
class Metadata:
    category: str
    tags: tuple[str, ...] = ()
    thumbnail: Thumbnail | None = None

    def __post_init__(self):
        if not isinstance(self.category, str) or not self.category.strip():
            raise EditorialError("Category is required")
        if isinstance(self.tags, str):
            raise EditorialError("Tags must be a sequence, not a string")
        result = []
        seen = set()
        for value in self.tags:
            if not isinstance(value, str):
                raise EditorialError("Invalid tag")
            tag = value.strip().removeprefix("#").strip()
            if not tag or len(tag) > 80 or any(c in tag for c in "#,\r\n\t"):
                raise EditorialError("Invalid tag")
            if tag.casefold() not in seen:
                seen.add(tag.casefold())
                result.append(tag)
        if len(result) > 20:
            raise EditorialError("Maximum 20 unique tags")
        object.__setattr__(self, "tags", tuple(result))


def section_for(metadata: Metadata, mapping: Mapping[str, int]) -> int:
    """The mapping must be supplied by the CMS owner; no guessed section IDs."""
    value = mapping.get(metadata.category)
    if type(value) is not int or value < 1:
        raise EditorialError("Category has no approved CMS section mapping")
    return value
