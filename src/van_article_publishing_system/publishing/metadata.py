"""Issue #13: explicit category mapping and editorial metadata."""
from __future__ import annotations

import re
from dataclasses import dataclass, replace
from typing import Mapping
from urllib.parse import urlsplit

from van_article_publishing_system.editorial.review_query import EditorialError, timestamp, web_url


def _text(value, limit):
    return (isinstance(value, str) and bool(value.strip()) and len(value) <= limit
            and not re.search(r"[\x00-\x1f\x7f-\x9f]", value))


def _image_url(value):
    if not _text(value, 2048) or not web_url(value) or re.search(r'[\\<>"#]|%(?![a-fA-F0-9]{2})', value):
        return False
    parsed = urlsplit(value)
    try:
        return (parsed.port != 0 and not parsed.netloc.endswith(":")
                and all(re.fullmatch(r"[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?", label)
                        for label in parsed.hostname.encode("idna").decode().split(".")))
    except ValueError:
        return False


@dataclass(frozen=True)
class Thumbnail:
    url: str
    caption: str
    credit: str
    alt: str
    license_note: str
    source: str = ""  # Old records have no separate image provenance or confirmation.
    confirmed_by: str | None = None
    confirmed_at: str | None = None

    def __post_init__(self):
        if not _image_url(self.url):
            raise EditorialError("썸네일 주소는 계정 정보와 공백이 없는 HTTP(S) URL로 입력하세요.")
        for label, value in (("설명", self.caption), ("크레디트", self.credit),
                             ("대체 문구", self.alt), ("사용 근거", self.license_note)):
            if not _text(value, 1000):
                raise EditorialError(f"썸네일 {label} 항목을 한 줄로 1,000자 이내로 적어 주세요.")
        if self.source != "" and not _text(self.source, 1000):
            raise EditorialError("이미지 출처를 한 줄로 1,000자 이내로 적어 주세요.")
        if self.confirmed_by is not None or self.confirmed_at is not None:
            if not self.source or not _text(self.confirmed_by, 100) or not timestamp(self.confirmed_at):
                raise EditorialError("썸네일 사용 권리 확인 기록이 올바르지 않습니다.")

    def unconfirmed(self):
        return replace(self, confirmed_by=None, confirmed_at=None)


@dataclass(frozen=True)
class Metadata:
    category: str
    tags: tuple[str, ...] = ()
    thumbnail: Thumbnail | None = None

    def __post_init__(self):
        if not _text(self.category, 100):
            raise EditorialError("Category is required")
        if self.thumbnail is not None and not isinstance(self.thumbnail, Thumbnail):
            raise EditorialError("Invalid thumbnail")
        if not isinstance(self.tags, (list, tuple)):
            raise EditorialError("Tags must be a sequence, not a string")
        result = []
        seen = set()
        for value in self.tags:
            if not isinstance(value, str) or re.search(r"[\x00-\x1f\x7f-\x9f]", value):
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

    def for_new_revision(self):
        return replace(self, thumbnail=self.thumbnail.unconfirmed()) if self.thumbnail else self


def section_for(metadata: Metadata, mapping: Mapping[str, int]) -> int:
    """The mapping must be supplied by the CMS owner; no guessed section IDs."""
    value = mapping.get(metadata.category)
    if type(value) is not int or value < 1:
        raise EditorialError("모의 CMS에서 지원하는 분류 번호가 없습니다. 목록에서 다른 분류를 골라 주세요.")
    return value
