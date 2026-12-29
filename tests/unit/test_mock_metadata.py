"""Local synthetic mappings only. No images are loaded."""
from dataclasses import replace

import pytest

from van_article_publishing_system.editorial.review_query import EditorialError
from van_article_publishing_system.publishing.metadata import Metadata, Thumbnail
from van_article_publishing_system.publishing.mock_metadata import MockMetadataMap


IMAGE = Thumbnail("https://image.invalid/test", "설명", "사진부", "대체 문구", "사용 허가 기록", "내부 자료실",
                  "편집자", "2026-01-01T00:00:00Z")
MAPPING = MockMetadataMap({"합성": 42}, tags=True, thumbnail=True)


@pytest.mark.parametrize("bad", [
    {"url": url} for url in ("file:///test", "data:,test", "javascript:alert(1)", "https://",
                             "https://a:b@host.test/", "https://a.test:wrong/", "https://a.test:65536/",
                             "https://a.test/a b", "https://a.test/\n", "https://a.test/%Q1",
                             "https://.test", "https://x.test/" + "a" * 2048)
] + [{"caption": ""}, {"credit": " "}, {"alt": None}, {"source": ""}, {"license_note": "x" * 1001},
     {"confirmed_by": True}, {"confirmed_at": "2026-01-01"}, {"confirmed_at": None}])
def test_invalid_images(bad):
    with pytest.raises(EditorialError):
        replace(IMAGE, **bad)


@pytest.mark.parametrize("bad", [
    None, "태그", 2, {}, [False], ["#"], ["##news"], ["one,two"], ["a\x00b"], ["a\n"],
    ["x" * 81], [str(i) for i in range(21)],
])
def test_invalid_tags(bad):
    with pytest.raises(EditorialError):
        Metadata("합성", bad)


@pytest.mark.parametrize("code", [True, 0, -1, "7", None, 1.5])
def test_no_default_or_coercion_for_sections(code):
    with pytest.raises(EditorialError):
        replace(MAPPING, sections={"합성": code}).project(Metadata("합성"))


def test_explicit_support_and_no_fallback_fields():
    metadata = Metadata("합성", ["#News", "news", " 태그 "], IMAGE)
    assert MAPPING.project(metadata) == {
        "sectionId": 42, "tags": ["News", "태그"],
        "thumbnail": {"url": IMAGE.url, "caption": "설명", "credit": "사진부", "alt": "대체 문구"}}
    for unsupported in (replace(MAPPING, tags=False), replace(MAPPING, thumbnail=False),
                        replace(MAPPING, sections={})):
        with pytest.raises(EditorialError):
            unsupported.project(metadata)
    for pending in (metadata.for_new_revision(), None, Metadata("다른 분류")):
        with pytest.raises(EditorialError):
            MAPPING.project(pending)
    assert replace(MAPPING, tags=False, thumbnail=False).project(Metadata("합성")) == {"sectionId": 42}
