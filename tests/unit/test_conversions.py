"""Synthetic source spans, decimal boundaries, civil-time transitions and review gates."""
from contextlib import closing
from dataclasses import asdict, replace
from decimal import localcontext

import pytest

from van_article_publishing_system.collection.handoff import CollectedItem
from van_article_publishing_system.editorial.review_query import EditorialError
from van_article_publishing_system.generation.adapter import document_from_item
from van_article_publishing_system.processing.candidates import NewsEvidence
from van_article_publishing_system.publishing.draft_upload import UploadError
from van_article_publishing_system.verification.conversions import (
    ConversionError, calculate, choices, unverified_annotation,
)
from van_article_publishing_system.verification.models import FIELDS, Span
from van_article_publishing_system.web.desk import Conflict, DeskError, EditorDesk
from van_article_publishing_system.web.pipeline import build_pipeline

ITEM = CollectedItem("story", "s", "가상", "http://example.test/abc", "2026-10-01T00:00:00Z",
                     "한국 도서관 개관", "한국 도서관이 문을 열었다. 코스는 10.0마일이다. 예산은 1.25 USD다.",
                     True, source_type="foreign_media")
RATE = {"rate": "2.00", "date": "2024-02-29", "provider": "가상 자료", "rounding": "1"}


def options(text, draft=None):
    document = document_from_item(replace(ITEM, body_text=text))
    span = Span("body", 0, len(text), text)
    draft = draft or text
    return choices(document, draft, [{"text": draft, "field": "body", "spans": [asdict(span)],
                                      "unknown_sources": []}])


def compute(text, **inputs):
    choice, = options(text)
    return calculate(choice, inputs)


@pytest.mark.parametrize(("text", "kst"), [
    ("2026-12-31 뉴욕 23:40", "2027년 1월 1일 13:40"),
    ("2026년 7월 1일 뉴욕 23:40", "2026년 7월 2일 12:40"),
    ("2024-02-29 UTC 15:00", "2024년 3월 1일 00:00"),
    ("2027-01-01 UTC+14:00 00:15", "2026년 12월 31일 19:15"),
    ("2026-05-31 23:30 UTC-03:30", "2026년 6월 1일 12:00"),
    ("2026년 4월 1일 런던 오전 12시", "2026년 4월 1일 08:00"),
    ("2026년 4월 1일 런던 오후 12시 15분", "2026년 4월 1일 20:15"),
])
def test_time(text, kst):
    result = compute(text, purpose="마감")
    assert result["display"] == "한국시간 " + kst
    assert result["zone"] and result["local"] and result["kst"].endswith("+09:00")


@pytest.mark.parametrize("text", [
    "2026-03-08 뉴욕 02:15", "2026-11-01 뉴욕 01:30", "2026-02-29 UTC 15:20",
    "2026-12-31 25:00 뉴욕", "2026년 12월 31일 런던 22:60", "2026-01-01 13:05",
    "2026-01-01 13:05 CST", "2026-01-01 13:05 뉴욕 런던", "뉴욕 15:00",
    "2026-01-01 UTC+14:01 15:00", "2026-01-01 UTC-00:00 15:00",
    "2026-01-01 UTC+00:60 15:00", "2026-01-01 UTC+1 15:00",
    "2026-01-01 뉴욕 오후 15시", "2026-01-01 뉴욕 10:00 PM", "9999-12-31 UTC 23:59",
])
def test_date_zone_and_wall_time_must_be_unambiguous(text):
    assert options(text)[0].problem
    with pytest.raises(ConversionError):
        compute(text, purpose="마감")


def test_relevance_and_date_are_required():
    with pytest.raises(ConversionError):
        compute("2026-10-01 파리 21:00", purpose="모든 시각")
    assert options("2026-10-01 파리 21:00", "2026-10-02 파리 21:00")[0].problem


def test_money_uses_decimal_once_and_keeps_scale_and_units():
    assert compute("1.25 USD", **RATE)["display"] == "약 3원"
    with pytest.raises(ConversionError):
        compute("2.4999 EUR", **{**RATE, "rounding": "10"})
    with localcontext() as context:
        context.prec = 5
        v = compute("USD 1.23456789 million", **{**RATE, "rate": "1.00000001", "rounding": "100"})
        assert v["exact"] == "1234567.9023456789000000"
        assert v["display"] == "약 1,234,600원"
    v = compute("1.2억 미 달러", **RATE)
    assert (v["currency"], v["amount"], v["scale"], v["display"]) == ("USD", "1.2", 10**8, "약 240,000,000원")
    assert compute("10,000 JPY", **RATE)["display"] == "약 20,000원"
    assert compute("US$2.5 billion", **RATE)["display"] == "약 5,000,000,000원"


@pytest.mark.parametrize("bad", [
    {"rate": "0"}, {"rate": "-1"}, {"rate": "1e8"}, {"rate": "NaN"}, {"rate": "Infinity"},
    {"rate": "0.0001"}, {"rate": "9" * 5000}, {"rate": ""}, {"rounding": ""}, {"rounding": "7"},
    {"date": "2026-02-29"}, {"date": ""}, {"provider": "   "},
])
def test_invalid_rate_information(bad):
    with pytest.raises(ConversionError):
        compute("1.25 USD", **{**RATE, **bad})


@pytest.mark.parametrize(("text", "expected"), [
    ("1.20~2.50마일", "약 1.93~4.02km"), ("12.0 ft", "약 3.66m"),
    ("2.00 lb", "약 0.907kg"), ("1.000 ft²", "약 0.09290㎡"),
    ("10.0에이커", "약 40,500㎡"), ("0.00100 ha", "약 10.0㎡"),
])
def test_unit_significance_and_ranges(text, expected):
    assert compute(text)["display"] == expected


@pytest.mark.parametrize("text", [
    "3~1마일", "2~2마일", "8~9마일", "시속 20마일", "2마일/시간", "거리 3 ft³",
    "100마일리지", "10마일부터 20마일", "1 million USD to 2 million USD",
    "가격은 10달러다.", "$150", "10파운드", "USD 3,12.5", "USD 2.5M", "1억 2000만 USD",
    "-30 USD", "10~20 USD", "1.5 USD(약 15원)", "1 USD 이상", "‘10마일’", '그는 "10마일"이라고 말했다.',
])
def test_do_not_convert_a_partial_or_ambiguous_expression(text):
    assert all(o.problem for o in options(text))


def test_existing_amount_and_altered_source():
    assert "원문 제공" in options("40 USD(약 80원)")[0].problem
    assert not options("가격은 10 USD다.", "가격은 20 USD다.")


def test_manual_numeric_suffix_or_a_different_dimension_stays_blocked():
    assert unverified_annotation("10 USD(약 10원)", ["10 USD"])
    assert unverified_annotation("10 EUR", ["10 USD"])
    assert unverified_annotation("10 lb", ["10 mi"])
    assert unverified_annotation("10 mi와 10 mi", ["10 mi"])
    assert not unverified_annotation("12억 달러", ["$1.2 billion"])
    assert not unverified_annotation("10 USD(약 10원)", ["10 USD(약 10원)"])


def test_ambiguous_city_or_repeated_source_does_not_get_a_calculation():
    assert options("2026-01-01 뉴욕 소식을 14:30에 전한다.")[0].problem
    assert options("2026-01-01 뉴욕 14:30 한국 시간")[0].problem
    assert all(option.problem for option in options("10마일 또는 10마일이다."))


def restart(desk):
    return EditorDesk(desk.ws.db_path, desk.pipeline)


@pytest.fixture
def desk(tmp_path):
    pipeline = build_pipeline(tmp_path)
    pipeline.news_evidence[ITEM.original_url] = NewsEvidence(
        mentions_korea=True, simultaneous_media_count=2, is_core_media=True, daily_view_rank=1,
        is_advertising=False)
    d = EditorDesk(tmp_path / "desk.sqlite", pipeline)
    assert d._draft(ITEM) == "drafted"
    d.save("story", 1, "editor", fields(d), "사회", "")
    return d


def fields(d):
    return {name: getattr(d.ws.review.get("story"), name) for name in FIELDS}


def convert(desk, kind="unit", action="add", **changes):
    view = desk.view("story")
    start = next(o.start for o in view["choices"] if o.kind == kind)
    desk.convert("story", view["article"].revision, "editor", view["review_token"],
                 {**RATE, "reason": "산출 근거 확인", "action": action, "start": str(start), **changes})


def test_recalculate_and_bind_final_approval_after_restart(desk):
    initial = fields(desk)["body"]
    convert(desk, "money", display="약 99원", amount="1000000")
    convert(desk)
    assert "1.25 USD(약 3원)" in fields(desk)["body"]
    assert "10.0마일(약 16.1km)" in fields(desk)["body"]
    assert desk.item("story") == ITEM
    assert desk.notes("story", 3)["conversion"]["base"] == initial
    desk = restart(desk)
    token = desk.view("story")["review_token"]
    desk.recheck("story", 3, "editor", token)
    with pytest.raises(Conflict):
        desk.approve("story", 3, "approver", token)
    with pytest.raises(DeskError):
        desk.approve("story", 3, "editor")
    with pytest.raises(DeskError):
        desk.send("story", 3, "approver")
    desk.approve("story", 3, "approver")
    with pytest.raises(DeskError):
        convert(desk, action="remove")
    desk = restart(desk)
    assert desk.send("story", 3, "approver").simulated
    payload = desk.cms.drafts()[0]["payload"]
    assert payload["body"] == fields(desk)["body"] and "provider" not in str(payload)
    assert "가상 자료" not in str(payload) and "산출 근거 확인" not in str(payload)


def test_remove_and_replace_requires_new_revision(desk):
    original = fields(desk)["body"]
    convert(desk, "money")
    convert(desk, "money", "remove", reason="새 환율 근거 확인 필요")
    removed = restart(desk).evidence_view("story", 3)["decisions"][-1]
    assert removed["action"] == "remove_conversion" and removed["reason"] == "새 환율 근거 확인 필요"
    assert removed["data"]["previous_revision"] == 2
    assert fields(desk)["body"] == original
    assert not desk.notes("story", 3).get("conversion")
    convert(desk, "money", rate="3")
    assert "약 4원" in fields(desk)["body"]
    with pytest.raises(Conflict):
        desk.approve("story", 2, "approver")
    desk.approve("story", 4, "approver")
    desk.reopen("story", 4, "editor")
    assert desk.view("story")["article"].revision == 5
    assert fields(desk)["body"] == original
    assert desk.evidence_view("story", 4)["report"]["conversion"]["rows"][0]["inputs"]["rate"] == "3"


def test_underlying_service_cannot_bypass_annotation_approval(desk):
    convert(desk)
    desk.ws.review.decide("story", "chief", "approver", 2, "approve")
    with pytest.raises(UploadError):
        restart(desk).uploader.upload("story", 2, actor="chief", role="approver")


def test_metadata_only_revision_rechecks_existing_annotations(desk):
    convert(desk)
    desk.approve("story", 2, "approver")
    before = fields(desk)
    desk.save("story", 2, "editor", before, "경제", "#지역")
    assert desk.notes("story", 3)["conversion"]["revision"] == 3
    assert fields(desk) == before and desk.ws.metadata("story", 2).category == "사회"
    with pytest.raises(DeskError):
        desk.send("story", 3, "approver")
    desk.approve("story", 3, "approver")
    assert restart(desk).send("story", 3, "approver").simulated
    assert desk.cms.drafts()[0]["payload"]["body"] == before["body"]


def test_recalculation_failure_blocks_workspace_and_upload(desk, monkeypatch):
    from van_article_publishing_system.verification import conversions
    convert(desk)
    monkeypatch.setitem(conversions.UNITS, "마일", ("km", "1.00"))
    assert desk.view("story")["review_state"].conversion_problem
    with pytest.raises(EditorialError):
        desk.ws.decide("story", "chief", "approver", 2, "approve")
    desk.ws.review.decide("story", "chief", "approver", 2, "approve")
    with pytest.raises(UploadError):
        desk.uploader.upload("story", 2, actor="chief", role="approver")


@pytest.mark.parametrize("mutation", ["source", "rate", "provider", "display", "revision"])
def test_modified_basis_blocks_already_approved_upload(desk, mutation):
    convert(desk, "money")
    desk.approve("story", 2, "approver")
    report = desk.notes("story", 2)
    row = report["conversion"]["rows"][0]
    if mutation == "source":
        row["source"]["end"] += 1
    elif mutation == "revision":
        report["conversion"]["revision"] = 1
    elif mutation == "display":
        row["result"]["display"] = "약 7원"
    else:
        row["inputs"][mutation] = "9"
    desk._save_notes("story", 2, report)
    with pytest.raises(UploadError):
        restart(desk).uploader.upload("story", 2, actor="chief", role="approver")


def test_draft_edit_cannot_inherit_a_conversion_or_hide_a_number_error(desk):
    convert(desk)
    desk.approve("story", 2, "approver")
    changed = fields(desk)
    changed["body"] = changed["body"].replace("16.1km", "10.0마일").replace("1.25", "22")
    desk.save("story", 2, "editor", changed, "사회", "")
    codes = {p["code"] for row in desk.notes("story", 3)["claims"] for p in row["problems"]}
    assert "unverified_annotation" in codes and "number_not_in_source" in codes
    assert "conversion" not in desk.notes("story", 3)
    assert desk.view("story")["article"].approved_revision is None
    with pytest.raises(DeskError):
        desk.approve("story", 3, "approver")


@pytest.mark.parametrize("approved", [True, False])
def test_source_update_and_older_database(desk, approved):
    with closing(desk.ws.connect()) as db, db:
        db.execute("ALTER TABLE conversion_approvals RENAME TO old_unused_table")
    desk = restart(desk)
    assert not desk.view("story")["problems"]
    convert(desk)
    if approved:
        desk.approve("story", 2, "approver")
    desk._source_changed(replace(ITEM, body_text=ITEM.body_text.replace("10.0", "11.0")))
    assert desk.view("story")["article"].approved_revision is None
    assert "conversion" not in desk.notes("story", 3)
    assert "약" not in fields(desk)["body"]
    with pytest.raises(DeskError):
        desk.approve("story", 3, "approver")
