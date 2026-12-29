"""Regression cases using synthetic source material and a local draft provider."""
import json

import pytest

from van_article_publishing_system.collection.handoff import CollectedItem
from van_article_publishing_system.processing.candidates import NewsEvidence
from van_article_publishing_system.verification.models import FIELDS
from van_article_publishing_system.web.desk import DeskError, EditorDesk
from van_article_publishing_system.web.pipeline import build_pipeline

URL = "http://example.test/a"
ITEM = CollectedItem("i", "s", "가상", URL, "2026-12-18T09:00:00+09:00",
                     "한국 도서관 문 열었다", "한국 도서관이 문을 열었다. 시장이 참석했다.",
                     True, source_type="foreign_media")
ENGLISH = CollectedItem("i", "s", "가상", URL, ITEM.published_at, "Library opening",
                        "The library opened today. The city opened the library today.",
                        True, source_type="foreign_media")
KNOWN = NewsEvidence(mentions_korea=True, simultaneous_media_count=2, is_core_media=True,
                     daily_view_rank=50, is_advertising=False)


class Translation:
    name = "synthetic"

    def generate(self, request):
        return json.dumps({k: [{"text": v, "sources": [s]}] for k, v, s in (
            ("title", "도서관 개관", "t0"), ("lead", "도서관이 오늘 문을 열었다.", "s1"),
            ("body", "시가 오늘 도서관을 개방했다.", "s2"), ("summary", "도서관이 오늘 문을 열었다.", "s1"))})


def setup_desk(tmp_path, item=ITEM, known=KNOWN, provider=None):
    pipeline = build_pipeline(tmp_path)
    pipeline.news_evidence[URL] = known
    if provider:
        pipeline.provider = provider
    desk = EditorDesk(tmp_path / "review.sqlite", pipeline)
    assert desk._draft(item) == "drafted"
    article = desk.ws.review.get("i")
    desk.save("i", 1, "editor", {n: getattr(article, n) for n in FIELDS}, "사회", "")
    return desk


def test_conflicting_foreign_ad_cannot_be_approved_or_sent(tmp_path):
    from dataclasses import replace
    desk = setup_desk(tmp_path, known=replace(KNOWN, is_advertising=True))
    assert desk.view("i")["notes"]["candidate"]["decision"] == "needs_review"
    with pytest.raises(DeskError):
        desk.approve("i", 1, "approver")
    with pytest.raises(DeskError):
        desk.send("i", 1, "approver")
    assert not desk.cms.drafts()


def test_translation_needs_each_citation_then_a_personal_approval(tmp_path):
    desk = setup_desk(tmp_path, ENGLISH, provider=Translation())
    assert desk.view("i")["verification_status"] == "needs_review"
    for index in range(4):
        with pytest.raises(DeskError):
            desk.approve("i", 1, "approver")
        desk.confirm_translation("i", 1, "editor", desk.view("i")["review_token"], index,
                                 "원문의 개관 시점과 주체를 대조했습니다.")
    with pytest.raises(DeskError):
        desk.send("i", 1, "approver")
    desk.approve("i", 1, "approver")
    assert desk.send("i", 1, "approver").simulated
