"""Synthetic draft fields for local tests only. No external CMS schema is known."""
from dataclasses import dataclass
from typing import Mapping

from van_article_publishing_system.editorial.review_query import EditorialError
from van_article_publishing_system.publishing.metadata import Metadata, section_for


@dataclass(frozen=True)
class MockMetadataMap:
    sections: Mapping[str, int]
    tags: bool
    thumbnail: bool

    def project(self, metadata: Metadata | None) -> dict:
        if metadata is None:
            raise EditorialError("분류를 아직 고르지 않았습니다. 초안에서 분류를 고르고 저장하세요.")
        result = {"sectionId": section_for(metadata, self.sections)}
        if self.tags is True:
            result["tags"] = list(metadata.tags)
        elif metadata.tags:
            raise EditorialError("모의 CMS에서 태그를 지원하지 않습니다.")
        image = metadata.thumbnail
        if image:
            if self.thumbnail is not True:
                raise EditorialError("모의 CMS에서 썸네일을 지원하지 않습니다.")
            if not image.source or not image.confirmed_by:
                raise EditorialError("썸네일 출처와 사용 근거를 저장하고 사용 권리를 확인하거나 썸네일을 비우세요.")
            result["thumbnail"] = {"url": image.url, "caption": image.caption,
                                   "credit": image.credit, "alt": image.alt}
        return result


# Keep the historical demo choices for saved articles. Never use these in a real adapter.
DEMO_SECTIONS = {"경제": 9001, "정치": 9002, "국제": 9006, "인문학": 9007, "문학/책": 9008, "나머지": 9009,
                 "경제·산업": 9001, "정치·정책": 9002, "사회": 9003, "과학·기술": 9004, "문화·스포츠": 9005}
