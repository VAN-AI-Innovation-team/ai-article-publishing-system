"""Offline claim checks, including rewrites which keep the original digits."""
from dataclasses import replace

import pytest

from van_article_publishing_system.collection.handoff import CollectedItem
from van_article_publishing_system.generation.adapter import document_from_item
from van_article_publishing_system.generation.facts import split_document
from van_article_publishing_system.generation.pipeline import load_settings
from van_article_publishing_system.verification.checks import verify_draft
from van_article_publishing_system.verification.models import Claim, Draft
from van_article_publishing_system.web.pages import _source
from van_article_publishing_system.web.pipeline import build_pipeline

SETTINGS = load_settings()


def findings(body, *edits):
    doc = document_from_item(dict(body=body, source_name="시험", published_at="2025-05-07T12:00:00Z"))
    spans = {s.id: s.span for s in split_document(doc, SETTINGS.lexicon)}
    draft = Draft(tuple(Claim("body", text, (spans[sid],)) for sid, text in edits))
    report = verify_draft(draft, doc, SETTINGS.lexicon, SETTINGS.names)
    return {f.code for f in report.findings if f.claim == len(edits) - 1}


CAPACITY = "A workshop can produce up to 1,200 boxes a week and employs 13 workers."


@pytest.mark.parametrize("phrase", ["최대 1,200상자", "최대 1200개의 상자", "최대 1천200박스"])
def test_translated_capacity_preserves_unit_and_review(phrase):
    assert findings(CAPACITY, ("s1", f"작업장은 주당 {phrase}를 생산할 수 있다.")) == {"cross_language"}


@pytest.mark.parametrize(("text", "code"), [
    ("작업장은 주당 1,200상자를 생산할 수 있다.", "qualifier_changed"),
    ("작업장은 주당 최대 1,200대를 생산할 수 있다.", "unit_changed"),
    ("작업장은 최대 1200명을 고용한다.", "unit_changed"),
    ("작업장은 주당 최대 13상자를 생산할 수 있다.", "unit_changed"),
    ("작업장은 주당 최대 1200을 생산할 수 있다.", "unit_unclear"),
    ("작업장은 주당 최대 1201상자를 생산할 수 있다.", "number_not_in_source"),
    ("작업장은 주당 1천200상자를 만들었다.", "capacity_as_output"),
    ("작업장은 주당 1200개의 상자를 생산하며 13명을 고용한다.", "capacity_as_output"),
    ("주당 생산량은 1200상자다.", "capacity_as_output"),
])
def test_translation_keeps_specific_diagnostics(text, code):
    assert {"cross_language", code} <= findings(CAPACITY, ("s1", text))


@pytest.mark.parametrize("text", [
    "작업장은 주당 최대 1200상자를 생산해 낼 수 있다.",
    "작업장은 최대 1200상자를 생산할 수 있고 13명이 완구를 생산한다.",
    "작업장은 13명을 고용한다.",
])
def test_capacity_does_not_leak_into_other_predicates(text):
    assert "capacity_as_output" not in findings(CAPACITY, ("s1", text))


def test_translated_speaker_is_not_automatically_the_actor():
    source = "The council said a hospital has opened."
    assert findings(source, ("s1", "의회는 병원이 문을 열었다고 밝혔다.")) == {"cross_language"}
    assert findings(source, ("s1", "의회가 병원을 열었다.")) == {"cross_language", "attribution_unclear"}


def test_mixed_citations_do_not_clear_translation_or_wording_review():
    doc = document_from_item(dict(body="Local teams arrived. 지역 행사가 끝났다."))
    spans = tuple(s.span for s in split_document(doc, SETTINGS.lexicon))
    draft = Draft((Claim("lead", "외국 팀이 우승했다.", spans),))
    report = verify_draft(draft, doc, SETTINGS.lexicon, SETTINGS.names)
    assert {"cross_language", "unsupported_content"} <= {f.code for f in report.findings}


@pytest.mark.parametrize(("source", "text", "code"), [
    ("설비는 하루 2.5톤을 생산할 수 있다.", "설비는 하루 2.5톤을 생산한다.", "capacity_as_output"),
    ("장비를 5월까지 교체한다.", "장비를 5월부터 교체한다.", "schedule_bound_changed"),
    ("장비를 5월까지 교체한다.", "장비를 5월에 교체한다.", "schedule_bound_changed"),
    ("접수는 오후 4시까지 받는다.", "접수는 오후 4시부터 받는다.", "schedule_bound_changed"),
    ("신청은 런던 13:20에 마감한다.", "신청은 13:20에 마감한다.", "time_zone_changed"),
    ("신청은 런던 13:20에 마감한다.", "신청은 도쿄 13:20에 마감한다.", "time_zone_changed"),
    ("신청은 런던 13:20에 마감한다.", "신청은 런던 14:20에 마감한다.", "time_not_in_source"),
    ("트럭 17대를 배치한다.", "트럭 17개를 배치한다.", "unit_changed"),
    ("길이는 4.5~6.8마일이다.", "길이는 4.5~6.8이다.", "unit_unclear"),
    ("운임은 9.80 EUR다.", "운임은 9.80이다.", "unit_unclear"),
    ("후원금은 USD 150이다.", "후원금은 150이다.", "unit_unclear"),
    ("대표는 교체하겠다고 말했다.", "대표는 교체했다고 말했다.", "hedge_dropped"),
    ("관객이 공연을 봤다.", "관객이 공연을 호평했다.", "unsupported_content"),
])
def test_rewrites_are_not_assumed_equivalent(source, text, code):
    assert code in findings(source, ("s1", text))


def test_paraphrase_retaining_distance_and_fee_does_not_lose_units():
    source = "길이는 3.4~6.7마일이며 비용은 9.50 EUR다."
    assert not findings(source, ("s1", "비용은 9.50 EUR다."))
    assert "unit_unclear" not in findings(source, ("s1", "길이는 3.4~6.7마일이다."))


def test_date_suffix_neither_triggers_nor_satisfies_a_scope_hedge():
    source = "주민은 9일부터 신청한다."
    assert not findings(source, ("s1", "주민은 신청한다."))
    assert "hedge_dropped" in findings("일부 " + source, ("s1", source))
    assert "hedge_dropped" in findings("주민 일부는 9일부터 신청한다.", ("s1", source))


def test_repeated_pronoun_requires_the_actual_preceding_span():
    body = "이승희가 도착했다. 그는 상을 받았다. 김유진이 도착했다. 그는 상을 받았다."
    last = ("s4", "그는 상을 받았다.")
    assert not findings(body, ("s3", "김유진이 도착했다."), last)
    assert "context_lost" in findings(body, ("s1", "이승희가 도착했다."), last)
    assert "context_lost" in findings(body, last)


def test_incomplete_publication_keeps_raw_value_separate_and_escaped(tmp_path):
    text = "전시는 4월 8일부터 시작한다."
    item = CollectedItem("i", "s", "시험", "https://paper.test/a", None, "전시", text,
                         True, published_raw="2025.03.07")
    html = _source({"item": item})
    assert "2025.03.07" in html and "알 수 없음" in html and "한국시간" not in html
    assert "<script>" not in _source({"item": replace(item, published_raw="<script>")})
    fields = dict(title=item.title, lead=text, body=text, summary=text)
    checked = build_pipeline(tmp_path).verify(item, fields, 2)
    assert checked.evidence.status == "needs_review"
    assert checked.evidence.sources[0].published_at is None
    assert [p["code"] for p in checked.report["general"]] == ["source_incomplete"]


@pytest.mark.parametrize(("source", "faithful", "altered", "code"), [
    ("The council said a hospital has opened.", "의회는 병원이 문을 열었다고 알렸다.",
     "의회가 병원을 열었다.", "attribution_unclear"),
    ("Production capacity is 8,400 boxes a day.", "하루 상자 8400개를 생산할 수 있다.",
     "하루 8400상자를 생산했다.", "capacity_as_output"),
    ("The factory produced 30 boxes.", "공장은 30상자를 생산했다.",
     "공장은 30상자를 생산할 수 있다.", "output_as_capacity"),
    ("The factory can produce 30 boxes an hour.", "공장은 30상자를 시간당 생산할 수 있다.",
     "공장은 시간당 30상자를 생산하는 중이다.", "capacity_as_output"),
    (CAPACITY, "작업장은 매주 최대 상자 1200개를 생산할 수 있다.",
     "작업장은 매일 최대 1200상자를 생산할 수 있다.", "capacity_period_changed"),
    ("The plant can make 5,000 boxes a day and employs 42 people.",
     "공장은 하루 5천상자를 생산할 수 있고 42명을 고용한다.",
     "공장은 5000상자를 생산할 수 있다.", "capacity_period_changed"),
    ("Exports rose 2.5 percentage points.", "수출은 2.5%포인트 올랐다.",
     "수출은 2.5% 올랐다.", "unit_changed"),
    ("Apply by May 3.", "신청은 5월 3일까지다.", "신청은 5월 3일부터다.", "schedule_bound_changed"),
    ("Apply from June 8.", "신청은 6월 8일부터다.", "신청은 6월 8일이다.", "schedule_bound_changed"),
    ("Apply by 13:20 London time.", "신청은 런던 시간 13:20까지다.",
     "신청은 13:20까지다.", "time_zone_changed"),
    ("Apply by 13:20 (London time).", "신청은 런던 시간 13:20까지다.",
     "신청은 런던 시간 13:20부터다.", "schedule_bound_changed"),
    ("Doors open at 15:30 New York time.", "뉴욕 현지 시각 15:30에 개장한다.",
     "도쿄 15:30에 개장한다.", "time_zone_changed"),
])
def test_adaptation_distinguishes_preserved_and_changed_evidence(source, faithful, altered, code):
    assert findings(source, ("s1", faithful)) == {"cross_language"}
    assert {"cross_language", code} <= findings(source, ("s1", altered))


def test_metric_unit_before_korean_particle_is_part_of_the_figure():
    source = "화물의 무게는 30kg이다."
    assert not findings(source, ("s1", "무게는 30킬로그램이다."))
    assert "unit_unclear" in findings(source, ("s1", "무게는 30이다."))
    assert "unit_changed" in findings(source, ("s1", "무게는 30g이다."))
