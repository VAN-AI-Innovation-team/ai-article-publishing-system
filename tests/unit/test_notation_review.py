"""Offline #20/#22 regressions. Every identity and approval here is fictional."""
from dataclasses import replace
import json
from pathlib import Path

import pytest
import yaml

from van_article_publishing_system.collection.handoff import CollectedItem
from van_article_publishing_system.editorial.review_query import EditorialError
from van_article_publishing_system.generation.adapter import document_from_item
from van_article_publishing_system.generation.pipeline import load_settings, process
from van_article_publishing_system.processing.candidates import NewsEvidence
from van_article_publishing_system.publishing.draft_upload import UploadError
from van_article_publishing_system.verification.models import FIELDS
from van_article_publishing_system.web.desk import Conflict, DeskError, EditorDesk
from van_article_publishing_system.web.pipeline import build_pipeline

RULES = Path(__file__).parents[1] / "fixtures/ai_processing/review_rules"
SETTINGS = load_settings(review_rules=RULES)
ITEM = CollectedItem("i", "s", "가상", "https://original.test/story", "2026-01-01T09:00:00+09:00",
                     "가상단의 발표", "가상단은 행사를 연다. 가상시 최초 행사로 알려졌다.",
                     True, source_type="domestic_press_release")


@pytest.mark.parametrize("key,value", [
    ("source", ""), ("version", " "), ("approved_by", True), ("approved_at", "2026-01-01"),
    ("mode", "sample"), ("mode", "editorial"),
])
def test_invalid_or_mixed_approval_is_rejected(tmp_path, key, value):
    for file in RULES.glob("*.yaml"):
        data = yaml.safe_load(file.read_text(encoding="utf-8"))
        if file.stem == "names":
            data["approval"][key] = value
        (tmp_path / file.name).write_text(yaml.safe_dump(data), encoding="utf-8")
    with pytest.raises(ValueError):
        load_settings(review_rules=tmp_path)


def test_no_sample_rule_or_identity_leaks_outside_fixture_domains():
    for settings in (load_settings(), SETTINGS):
        doc = document_from_item(replace(ITEM, original_url="https://example.org/story",
                                         body_text="예시 전자와 가상단은 행사를 연다."))
        result = process(doc, settings)
        assert not result.name_changes and result.status == "error"
        assert any(f.code == "review_rules_missing" for f in result.report.findings)


def test_identity_changes_require_evidence_and_never_edit_a_quote():
    source = 'Riley Vale 대표는 “가상단은 가상단”이라고 말했다. 가상단은 라일리베일을 초대했다.'
    document = document_from_item(replace(ITEM, body_text=source))
    result = process(document, SETTINGS)
    assert result.status == "normal", result.report
    assert result.article_fields()["title"] == "가상센터의 발표"
    assert result.article_fields()["lead"] == '라일리 베일 대표는 “가상단은 가상단”이라고 말했다.'
    assert result.article_fields()["body"] == "가상센터는 라일리 베일을 초대했다."
    assert result.document.body == source
    assert all(span.valid_for(document) for claim in result.draft.claims for span in claim.spans)
    assert any(f.code == "quoted_name" for f in result.report.findings)
    assert {c.entry_id for _, c in result.name_changes} == {"N1", "N2"}
    assert SETTINGS.names.normalize("가상단은 발표했다.", ["다른 기관이 발표했다."])[1] == ()
    for untouched in ("‘가상단’", "「가상단」", "“가상단", "가상단체", "Terry 대표", "Riley Vale Jr"):
        assert SETTINGS.names.normalize(untouched)[0] == untouched


@pytest.mark.parametrize("source,code", [
    ("가상원은 행사를 연다.", "ambiguous_name"),
    ("가을씨는 행사를 연다.", "ambiguous_name"),
    ("박가을은 행사를 연다.", "ambiguous_name"),
    ("라일리베일 대표는 발표했다. 라일리베일 시장은 반대했다.", "ambiguous_name"),
    ("Zorin Quell 대표는 행사를 연다.", "unknown_foreign_name"),
    ("존 카터 시장은 행사를 연다.", "unknown_foreign_name"),
    ("Terry 대표는 행사를 연다.", "name_identity"),
])
def test_ambiguous_or_unregistered_person_is_not_invented(source, code):
    result = process(document_from_item(replace(ITEM, body_text=source)), SETTINGS)
    claim = result.draft.of("lead")[0]
    assert source.startswith(claim.text)
    assert any(f.code == code and f.field == "lead" and f.evidence == claim.text
               for f in result.report.findings), result.report


def start(tmp_path, item=ITEM, rules=RULES):
    pipeline = build_pipeline(tmp_path, review_rules=rules)
    pipeline.news_evidence[ITEM.original_url] = NewsEvidence(
        mentions_korea=True, simultaneous_media_count=2, is_core_media=False, is_advertising=False)
    desk = EditorDesk(tmp_path / "review.sqlite", pipeline)
    if not desk.exists("i"):
        assert desk._draft(item) == "drafted"
        desk.save("i", 1, "editor", fields(desk), "사회", "")
    return desk


def fields(desk):
    return {key: getattr(desk.ws.review.get("i"), key) for key in FIELDS}


def warnings(desk):
    return [p["review_index"] for c in desk.view("i")["report"]["claims"] for p in c["problems"]
            if "review_index" in p]


def confirm(desk, index, problem, reason="합성 내부 판단", token=None):
    v = desk.view("i")
    desk.confirm_warning("i", v["article"].revision, "editor", token or v["review_token"],
                         index, problem, reason)


def test_each_warning_has_its_own_decision_and_no_private_text_in_cms(tmp_path):
    desk = start(tmp_path)
    stale = desk.view("i")["review_token"]
    assert len(warnings(desk)) == 4
    with pytest.raises(DeskError):
        confirm(desk, 2, 0, " ")
    for index, problem in warnings(desk):
        with pytest.raises(DeskError):
            desk.approve("i", 1, "approver")
        confirm(desk, index, problem)
        with pytest.raises(DeskError):
            confirm(desk, index, problem)
    with pytest.raises(Conflict):
        confirm(desk, 2, 0, token=stale)
    assert desk.ws.evidence("i", 1).status == "needs_review"
    desk = start(tmp_path)
    assert not warnings(desk)
    for row in desk.reviews.history("i"):
        assert row["revision"] == 1 and row["actor"] and row["decided_at"] and row["reason"]
        assert row["data"]["spans"][0]["text"] == "가상시 최초 행사로 알려졌다."
        assert row["data"]["policy"]["expressions"]["source"] == "TEST-E"
    desk.approve("i", 1, "approver")
    desk = start(tmp_path)
    assert desk.send("i", 1, "approver").simulated
    payload = json.dumps(desk.cms.drafts()[0]["payload"], ensure_ascii=False)
    assert "가상센터" in payload
    assert all(private not in payload for private in ("합성 내부 판단", "TEST-", "fixture-1", "가상단"))


def test_edit_and_recheck_expire_decisions_and_show_original_form(tmp_path):
    desk = start(tmp_path)
    for args in warnings(desk):
        confirm(desk, *args)
    desk.save("i", 1, "editor", fields(desk) | {"title": ITEM.title}, "사회", "")
    assert "가상단" in fields(desk)["title"] and len(warnings(desk)) == 5
    assert desk.notes("i", 2)["claims"][0]["problems"][0]["suggestion"] == "가상센터의"
    assert desk.evidence_view("i", 1)["report"]["name_changes"][0]["before"] == "가상단의"
    for args in warnings(desk):
        confirm(desk, *args)
    desk.recheck("i", 2, "editor")
    assert len(warnings(start(tmp_path))) == 5
    with pytest.raises(DeskError):
        desk.approve("i", 2, "approver")


def test_confirmed_ban_cannot_be_cleared_even_in_a_quote(tmp_path):
    desk = start(tmp_path, replace(ITEM, body_text="가상단은 “폭탄 제거와 폭탄”이라고 발표했다."))
    problems = desk.notes("i", 1)["claims"][1]["problems"]
    assert [(p["code"], p["severity"]) for p in problems] == [("expression:banned:E1", "error")]
    assert not warnings(desk)
    with pytest.raises(DeskError):
        confirm(desk, 1, 0)
    with pytest.raises(EditorialError):
        desk.ws.decide("i", "chief", "approver", 1, "approve")
    desk.ws.review.decide("i", "chief", "approver", 1, "approve")
    with pytest.raises(UploadError):
        start(tmp_path).uploader.upload("i", 1, role="approver", actor="chief")


def test_changed_rule_even_with_same_version_invalidates_approval(tmp_path):
    desk = start(tmp_path)
    for args in warnings(desk):
        confirm(desk, *args)
    desk.approve("i", 1, "approver")
    for file in RULES.glob("*.yaml"):
        (tmp_path / file.name).write_text(file.read_text(encoding="utf-8").replace("폭탄", "발표"), encoding="utf-8")
    desk = start(tmp_path, rules=tmp_path)
    assert not desk.view("i")["can_send"]
    with pytest.raises(UploadError):
        desk.uploader.upload("i", 1, role="approver", actor="chief")
    desk.reopen("i", 1, "editor")
    assert desk.view("i")["verification_status"] == "error"


@pytest.mark.parametrize(("source", "changed", "code"), [
    ("행사를 열 계획이라고 알려졌다.", "행사를 열기로 확정됐다고 알려졌다.", "hedge_dropped"),
    ("행사를 검토 중이라고 알려졌다.", "행사가 확정됐다고 알려졌다.", "hedge_dropped"),
    ("참가 규모는 추정치로 알려졌다.", "참가 규모는 확정치로 알려졌다.", "hedge_dropped"),
    ('김가나 대표는 “반드시 간다”고 말했다.', '김가나 대표는 “반드시 온다”고 말했다.', "quote_altered"),
    ('김가나 대표는 “반드시 간다”고 말했다. 이다라 시장은 떠났다.',
     '이다라 시장은 “반드시 간다”고 말했다.', "speaker_mismatch"),
    ('행사를 반드시 연다고 밝혔다.', '“행사를 반드시 연다”고 밝혔다.', "quote_not_quoted"),
])
def test_warning_cannot_hide_other_findings(tmp_path, source, changed, code):
    desk = start(tmp_path, replace(ITEM, body_text=source))
    desk.save("i", 1, "editor", fields(desk) | {"lead": changed}, "사회", "")
    problems = desk.notes("i", 2)["claims"][1]["problems"]
    assert code in {p["code"] for p in problems}, problems
    assert any(p["code"].startswith("expression:") for p in problems)
    assert all(i != 1 for i, _ in warnings(desk))
    with pytest.raises(DeskError):
        confirm(desk, 1, 0)
    for args in warnings(desk):
        confirm(desk, *args)
    with pytest.raises(DeskError):
        desk.approve("i", 2, "approver")
    assert not desk.cms.drafts()


def test_valid_warning_and_translation_need_independent_decisions(tmp_path):
    class Translation:
        name = "synthetic"

        def generate(self, request):
            return json.dumps({
                key: [{"text": "가상시 최초 행사로 알려졌다.", "sources": ["t0" if key == "title" else "s1"]}]
                for key in FIELDS
            })

    item = replace(ITEM, source_type="foreign_media", title="Reported first event",
                   body_text="It is reportedly the first event in the city.")
    pipeline = build_pipeline(tmp_path, review_rules=RULES)
    pipeline.provider = Translation()
    desk = EditorDesk(tmp_path / "review.sqlite", pipeline)
    assert desk._draft(item) == "drafted"
    for index in range(4):
        with pytest.raises(DeskError):
            desk.confirm_translation("i", 1, "editor", desk.view("i")["review_token"], index, "번안 대조")
        confirm(desk, index, 0)
        confirm(desk, index, 1)
        assert desk.view("i")["fact_statuses"][index] == "needs_review"
        desk.confirm_translation("i", 1, "editor", desk.view("i")["review_token"], index, "번안 대조")
    assert desk.view("i")["verification_status"] == "normal"


def test_foreign_plan_cannot_be_confirmed_as_fact():
    from van_article_publishing_system.verification.checks import verify_draft
    from van_article_publishing_system.verification.models import Claim, Draft, Span

    document = document_from_item(replace(ITEM, body_text="The city may consider opening the library."))
    source = Span("body", 0, len(document.body), document.body)
    draft = Draft((Claim("body", "시가 도서관 개방을 확정했다.", (source,)),))
    report = verify_draft(draft, document, SETTINGS.lexicon, SETTINGS.names)
    assert {"cross_language", "certainty_changed"} <= {p.code for p in report.findings}


def test_local_policy_validation_and_quoted_spacing(tmp_path):
    from van_article_publishing_system.verification.expressions import load_expressions

    path = tmp_path / "expressions.yaml"
    rules = (RULES / path.name).read_text(encoding="utf-8")
    for bad in (rules.replace("severity: error", "severity: needs_review"),
                rules + "confirmed: false\n", rules.replace("id: E2", "id: E1")):
        path.write_text(bad, encoding="utf-8")
        with pytest.raises(ValueError):
            load_expressions(path)
    source = '가상단은 “가상단은   가상단”이라고 말했다.'
    result = process(document_from_item(replace(ITEM, body_text=source)), SETTINGS)
    assert result.draft.text("lead") == '가상센터는 “가상단은   가상단”이라고 말했다.'


def test_cannot_add_a_new_banned_phrase_in_a_conversion(tmp_path):
    for file in RULES.glob("*.yaml"):
        (tmp_path / file.name).write_text(file.read_text(encoding="utf-8").replace("text: 폭탄", "text: 약"), encoding="utf-8")
    desk = start(tmp_path, replace(ITEM, body_text="가상단은 경기를 연다. 코스는 10.0마일이다."), tmp_path)
    v = desk.view("i")
    choice, = v["choices"]
    with pytest.raises(DeskError, match="새 표현 경고"):
        desk.convert("i", 1, "editor", v["review_token"],
                     {"action": "add", "start": str(choice.start), "reason": "단위 환산"})
    assert desk.ws.review.get("i").revision == 1


def test_conflicting_title_is_not_normalized_or_reviewable():
    document = document_from_item(replace(ITEM, body_text="Riley Vale 대표는 참석했다."))
    names = SETTINGS.names.for_document(document, SETTINGS.lexicon)
    assert not names.normalize("Riley Vale 시장은 참석했다.", [document.body])[1]
    assert names.normalize("Riley Vale 대표는 참석했다.", [document.body])[1]