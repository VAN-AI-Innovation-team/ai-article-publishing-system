"""Regression cases using synthetic source material and a local draft provider."""
from dataclasses import replace
import json

import pytest

from van_article_publishing_system.collection.handoff import CollectedItem
from van_article_publishing_system.editorial.review_query import EditorialError
from van_article_publishing_system.publishing.draft_upload import UploadError
from van_article_publishing_system.processing.candidates import NewsEvidence
from van_article_publishing_system.verification.models import FIELDS
from van_article_publishing_system.web.desk import Conflict, DeskError, EditorDesk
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


def choose(desk, reason="두 매체에서 보도한 원문을 확인", **changes):
    view = desk.view("i")
    form = {"action": "evaluate", "mentions_korea": "no", "simultaneous_media_count": "2",
            "is_core_media": "no", "is_advertising": "no", **changes}
    desk.select("i", view["article"].revision, "editor", view["review_token"], reason, form)


def confirm(desk, index, reason="원문과 주체·시점을 대조함"):
    view = desk.view("i")
    desk.confirm_translation("i", view["article"].revision, "editor", view["review_token"], index, reason)


def restart(desk):
    return EditorDesk(desk.ws.db_path, desk.pipeline)


def test_missing_evidence_blocks_workspace_and_upload_even_with_old_approval(tmp_path):
    desk = setup_desk(tmp_path, known=NewsEvidence())
    with pytest.raises(EditorialError):
        desk.ws.decide("i", "chief", "approver", 1, "approve")
    # Simulate an already approved row written by the pre-policy service.
    desk.ws.review.decide("i", "chief", "approver", 1, "approve")
    desk = restart(desk)
    with pytest.raises(DeskError):
        desk.send("i", 1, "approver")
    with pytest.raises(UploadError):
        desk.uploader.upload("i", 1, role="approver", actor="chief")
    assert not desk.cms.drafts()


def test_selection_is_recomputed_with_the_stored_type_and_logged(tmp_path):
    desk = setup_desk(tmp_path, known=replace(KNOWN, is_advertising=True))
    for invalid in ({"reason": "  "}, {"simultaneous_media_count": "-1"}, {"is_core_media": "true"}):
        with pytest.raises(DeskError):
            choose(desk, **invalid)
    assert not desk.reviews.history("i")
    first = desk.view("i")["review_token"]
    choose(desk, is_advertising="yes", source_type="domestic_press_release")
    with pytest.raises(DeskError):
        desk.approve("i", 1, "approver")
    with pytest.raises(Conflict):
        desk.select("i", 1, "editor", first, "이전 화면", {"action": "exclude"})
    choose(desk, action="exclude", reason="홍보 기사로 확인")
    assert restart(desk).view("i")["state"] == "excluded"
    with pytest.raises(DeskError):
        desk.approve("i", 1, "approver")
    choose(desk, is_core_media="yes", daily_view_rank="")
    assert "daily_view_rank" in desk.view("i")["notes"]["candidate"]["reason"]
    choose(desk, reason="원문 재검토 결과 광고가 아니고 별도 두 매체가 보도")
    desk = restart(desk)
    events = desk.reviews.history("i")
    assert len(events) == 4
    assert all(e["actor"] and e["decided_at"] and e["revision"] == 1 and e["reason"] for e in events)
    assert events[0]["data"]["result"]["values"]["source_type"] == "foreign_media"
    assert events[-1]["data"]["result"]["decision"] == "candidate"
    desk.approve("i", 1, "approver")
    assert desk.send("i", 1, "approver").status == "draft"


def test_domestic_ad_is_not_a_foreign_ad(tmp_path):
    desk = setup_desk(tmp_path, replace(ITEM, source_type="domestic_press_release"), NewsEvidence())
    choose(desk, is_advertising="yes", source_type="foreign_media")
    desk.approve("i", 1, "approver")
    assert desk.send("i", 1, "approver").simulated


@pytest.mark.parametrize(("text", "citations", "code"), [
    ("도서관 개관", [], "no_citation"),
    ("도서관 개관", ["t0", "unknown"], "invalid_citation"),
    ("도서관 999곳 개관", ["t0"], "number_not_in_source"),
    ("김나루 시장은 도서관을 열었다.", ["t0"], "person"),
    ('시가 "개관한다"고 밝혔다.', ["t0"], "quote_altered"),
    ("도서관 개관 충격", ["t0"], "expression"),
])
def test_other_findings_can_never_be_confirmed(tmp_path, text, citations, code):
    class Problem(Translation):
        def generate(self, request):
            result = json.loads(super().generate(request))
            result["title"] = [{"text": text, "sources": citations}]
            return json.dumps(result)
    desk = setup_desk(tmp_path, ENGLISH, provider=Problem())
    row = desk.view("i")["report"]["claims"][0]
    assert any(code in p["code"] for p in row["problems"]), row
    assert "translation_index" not in row
    with pytest.raises(DeskError):
        confirm(desk, 0)
    for i in (1, 2, 3):
        confirm(desk, i)
    with pytest.raises(DeskError):
        desk.approve("i", 1, "approver")


def test_confirmation_survives_restart_but_not_a_new_selection_or_check(tmp_path):
    desk = setup_desk(tmp_path, ENGLISH, provider=Translation())
    stale = desk.view("i")["review_token"]
    for bad in (-1, 99, True):
        with pytest.raises(DeskError):
            confirm(desk, bad)
    with pytest.raises(DeskError):
        confirm(desk, 1, " ")
    confirm(desk, 1)
    with pytest.raises(DeskError):
        confirm(desk, 1)
    desk = restart(desk)
    with pytest.raises(Conflict):
        desk.confirm_translation("i", 1, "approver", stale, 0, "오래된 화면")
    assert desk.view("i")["fact_statuses"] == ("needs_review", "normal", "needs_review", "needs_review")
    assert desk.ws.evidence("i", 1).status == "needs_review"  # unmodified machine result
    row = desk.reviews.history("i")[0]
    assert row["data"]["spans"][0]["text"] == "The library opened today."
    assert row["actor"] and row["decided_at"] and row["revision"] == 1 and row["reason"]
    choose(desk)
    assert "normal" not in desk.view("i")["fact_statuses"]
    for i in range(4):
        confirm(desk, i)
    assert desk.view("i")["verification_status"] == "normal"
    desk.recheck("i", 1, "editor")
    assert desk.view("i")["verification_status"] != "normal"
    assert not desk.view("i")["review_state"].eligible
    assert len(desk.reviews.history("i")) == 6


def test_source_or_evidence_change_blocks_stale_approvals(tmp_path):
    desk = setup_desk(tmp_path, ENGLISH, provider=Translation())
    for i in range(4):
        confirm(desk, i)
    desk.approve("i", 1, "approver")
    desk.pipeline.news_evidence[URL] = replace(KNOWN, is_advertising=True)
    with pytest.raises(UploadError):
        desk.uploader.upload("i", 1, actor="chief", role="approver")
    desk._source_changed(replace(ENGLISH, body_text="The library closed today."))
    assert desk.ws.review.get("i").revision == 2
    assert desk.view("i")["verification_status"] != "normal"
    assert not desk.view("i")["can_send"]
    with pytest.raises(DeskError):
        desk.send("i", 2, "approver")


def test_changed_citation_and_empty_machine_evidence_fail_closed(tmp_path):
    desk = setup_desk(tmp_path, ENGLISH, provider=Translation())
    confirm(desk, 0)
    report = desk.notes("i", 1)
    report["claims"][0]["spans"][0]["end"] = 9999
    desk._save_notes("i", 1, report)
    assert not desk.view("i")["review_state"].current
    with pytest.raises(DeskError):
        confirm(desk, 0)
    raw = desk.ws.evidence("i", 1)
    desk.ws.set_evidence("i", replace(raw, facts=()), actor="e", role="editor")
    assert not restart(desk).view("i")["review_state"].current


def test_reopen_preserves_valid_ranges_but_requires_fresh_confirmations(tmp_path):
    desk = setup_desk(tmp_path, ENGLISH, provider=Translation())
    for i in range(4):
        confirm(desk, i)
    desk.approve("i", 1, "approver")
    desk.reopen("i", 1, "editor")
    assert desk.ws.review.get("i").approved_revision is None
    assert desk.view("i")["fact_statuses"] == ("needs_review",) * 4
    for i in range(4):
        confirm(desk, i)
    with pytest.raises(DeskError):
        desk.send("i", 2, "approver")
    desk.approve("i", 2, "approver")
    assert restart(desk).send("i", 2, "approver").simulated


def test_edit_requires_new_checks_and_never_attaches_an_old_span_to_new_text(tmp_path):
    desk = setup_desk(tmp_path, ENGLISH, provider=Translation())
    for i in range(4):
        confirm(desk, i)
    old = desk.view("i")
    fields = {name: getattr(old["article"], name) for name in FIELDS}
    desk.save("i", 1, "editor", {**fields, "body": "시는 도서관을 매각했다."}, "사회", "")
    assert desk.view("i")["fact_statuses"] == ("needs_review",) * 4
    with pytest.raises(Conflict):
        desk.confirm_translation("i", 1, "editor", old["review_token"], 0, "이전 문장")
    with pytest.raises(DeskError):
        confirm(desk, 2)
    assert not desk.notes("i", 2)["claims"][2]["spans"]
    assert len(desk.evidence_view("i", 1)["decisions"]) == 4
    assert not desk.evidence_view("i", 2)["decisions"]
