"""Fictional sample articles. No real outlet, place, person or event is described."""
from __future__ import annotations

from van_article_publishing_system.web.pipeline import (
    CollectedItem, DraftPackage, Pipeline, ProcessingError, literal_check,
)

BASE = "https://sample.invalid/"  # .invalid never resolves

ITEMS = (
    CollectedItem(
        "sample-library", "sample-city", "가상 보도자료 · 해오름시", BASE + "library",
        "2026-12-28T09:00:00+09:00", "해오름시립도서관, 새해부터 밤 10시까지 연다",
        "가상의 도시 해오름시는 2027년 1월 4일부터 시립도서관 운영 시간을 평일 밤 10시까지 늘린다고 밝혔다.\n\n"
        "지금은 평일 저녁 7시에 문을 닫는다. 늘어난 시간에는 1층 열람실과 어린이 자료실을 이용할 수 있다.\n\n"
        "시가 지난가을 주민 1,240명에게 물은 결과 68%가 야간 개방을 원한다고 답했다.\n\n"
        "도서관 관계자는 \"퇴근한 뒤에도 책을 빌릴 수 있게 해 달라는 요청이 가장 많았다\"고 말했다.", True),
    CollectedItem(
        "sample-bus", "sample-transit", "가상 보도자료 · 물결교통", BASE + "bus",
        "2026-12-28T11:30:00+09:00", "물결교통, 전기버스 36대 새로 들인다",
        "가상의 운수회사 물결교통은 2027년 3월까지 전기버스 36대를 새로 들인다고 밝혔다.\n\n"
        "새 버스는 7개 노선에 나눠 투입한다. 한 번 충전하면 310km를 달릴 수 있다.\n\n"
        "회사 측은 \"낡은 경유 버스부터 순서대로 바꾸겠다\"고 설명했다.", True),
    CollectedItem(
        "sample-seaweed", "sample-wire", "Sample Wire (fictional)", BASE + "seaweed",
        "2026-12-27T22:15:00+00:00", "Fictional island turns seaweed into packaging",
        "The fictional island of Norvale said a pilot plant has started turning seaweed into food packaging.\n\n"
        "The plant can make 5,000 boxes a day and employs 42 people. The boxes break down in about 90 days.\n\n"
        "The island plans to review the pilot in June 2027 before deciding whether to expand it.", True),
    CollectedItem(
        "sample-festival", "sample-council", "가상 보도자료 · 달빛마을", BASE + "festival",
        None, "달빛마을 등불 축제 2월에 열린다",
        "가상의 마을 달빛마을은 2월 12일부터 사흘 동안 등불 축제를 연다고 밝혔다.\n\n"
        "축제장에는 주민이 만든 등불 800개를 전시한다. 입장료는 없다.", True),
    CollectedItem(
        "sample-empty", "sample-city", "가상 보도자료 · 해오름시", BASE + "empty",
        "2026-12-28T13:00:00+09:00", "본문이 비어 있는 예시 자료", "", True),
)

# item id -> (title, lead, body, summary), ((claim, supporting source sentence), ...)
DRAFTS = {
    "sample-library": ((
        "해오름시립도서관, 1월 4일부터 밤 10시까지",
        "해오름시가 새해부터 시립도서관 문을 평일 밤 10시까지 연다.",
        "해오름시는 2027년 1월 4일부터 시립도서관의 평일 운영 시간을 저녁 7시에서 밤 10시로 늘린다. "
        "늘어난 시간에는 1층 열람실과 어린이 자료실을 쓸 수 있다.\n\n"
        "시가 주민 1,240명에게 물은 결과 68%가 야간 개방을 원했다.\n\n"
        "도서관 관계자는 \"퇴근한 뒤에도 책을 빌릴 수 있게 해 달라는 요청이 가장 많았다\"고 말했다.",
        "해오름시립도서관이 1월 4일부터 평일 밤 10시까지 문을 연다. 1층 열람실과 어린이 자료실이 대상이다."),
        (("1월 4일부터 평일 밤 10시까지 연장", "2027년 1월 4일부터 시립도서관 운영 시간을 평일 밤 10시까지 늘린다"),
         ("주민 1,240명 중 68%가 찬성", "주민 1,240명에게 물은 결과 68%가 야간 개방을 원한다고 답했다"))),
    # Deliberately wrong: 63 buses instead of 36, and an altered quotation.
    "sample-bus": ((
        "물결교통, 전기버스 63대 도입",
        "물결교통이 2027년 3월까지 전기버스 63대를 새로 들인다.",
        "물결교통은 새 전기버스를 7개 노선에 나눠 투입한다. 한 번 충전하면 310km를 달릴 수 있다.\n\n"
        "회사 측은 \"경유 버스를 모두 없애겠다\"고 설명했다.",
        "물결교통이 2027년 3월까지 전기버스를 새로 들여 7개 노선에 투입한다."),
        (("전기버스 36대를 새로 들임", "2027년 3월까지 전기버스 36대를 새로 들인다"),
         ("7개 노선에 투입", "새 버스는 7개 노선에 나눠 투입한다"))),
    "sample-seaweed": ((
        "가상의 섬 노르베일, 해초로 식품 상자 만든다",
        "가상의 섬 노르베일이 해초로 식품 포장 상자를 만드는 시험 공장을 돌리기 시작했다.",
        "이 공장은 하루에 상자 5,000개를 만들 수 있고 42명이 일한다. 상자는 약 90일이면 분해된다.\n\n"
        "섬 측은 2027년 6월에 시험 결과를 살펴본 뒤 공장을 늘릴지 정한다.",
        "노르베일이 해초 상자 시험 공장을 열었다. 확대 여부는 2027년 6월 검토 뒤 정한다."),
        (("하루 5,000개 생산, 42명 근무", "The plant can make 5,000 boxes a day and employs 42 people."),
         ("약 90일이면 분해", "The boxes break down in about 90 days."))),
    "sample-festival": ((
        "달빛마을 등불 축제, 2월 12일 개막",
        "달빛마을이 2월 12일부터 사흘 동안 등불 축제를 연다.",
        "축제장에는 주민이 만든 등불 800개가 걸린다. 입장료는 없다.",
        "달빛마을 등불 축제가 2월 12일 시작한다. 입장은 무료다."),
        (("등불 800개 전시", "주민이 만든 등불 800개를 전시한다"),)),
}


def _verify(item, fields, revision):
    facts = DRAFTS[item.item_id][1] if item.item_id in DRAFTS else ()
    return literal_check(item, fields, revision, facts)


def _process(item):
    if not item.text.strip():
        raise ProcessingError("empty_source_text")
    title, lead, body, summary = DRAFTS[item.item_id][0]
    fields = {"title": title, "lead": lead, "body": body, "summary": summary}
    return DraftPackage(**fields, evidence=_verify(item, fields, 1))


def sample_pipeline() -> Pipeline:
    return Pipeline("미리 써 둔 예시 초안 (AI 호출 없음)", "기사는 모두 지어낸 예시입니다.",
                    lambda: ITEMS, _process, _verify)
