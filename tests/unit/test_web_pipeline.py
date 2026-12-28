"""Re-checking edited text: the pairing with the source and wrong edits that must not pass."""
import pytest

from van_article_publishing_system.collection.handoff import CollectedItem
from van_article_publishing_system.web.pipeline import ProcessingError, build_pipeline, is_fictional

BODY = """해오름시는 2026년 12월 21일부터 시립도서관을 평일 밤 10시까지 연다고 18일 밝혔다.

시가 주민 1240명에게 물은 결과 68%가 야간 개방을 원한다고 답했다.

이하늘 국장은 "요청이 가장 많았다"고 말했다.

박바다 팀장은 예산 3억원을 쓴다고 설명했다. 이용자는 지난해보다 5% 늘었다. 기온은 영하 3도였다."""
TITLE = "해오름시립도서관, 밤 10시까지 연다"
ITEM = CollectedItem("i", "s", "가상", "http://x.test/1", "2026-12-18T09:00:00+09:00", TITLE, BODY, True)


@pytest.fixture(scope="module")
def pipeline(tmp_path_factory):
    return build_pipeline(tmp_path_factory.mktemp("data"))


def status(pipeline, body, item=ITEM):
    lead = "이용자는 지난해보다 5% 늘었다."
    return pipeline.verify(item, {"title": TITLE, "lead": lead, "body": body, "summary": lead}, 3).evidence.status


@pytest.mark.parametrize("body", [
    "시가 주민 1240명에게 물은 결과 68%가 야간 개방을 원한다고 답했다.",
    "주민 1240명에게 물은 결과 68%가 야간 개방을 원한다고 답했다.",
    "박바다 팀장은 예산 3억원을 쓴다고 설명했다. 기온은 영하 3도였다.",
])
def test_faithful_text_passes(pipeline, body):
    assert status(pipeline, body) == "normal"


@pytest.mark.parametrize("body", [
    "시가 주민 2140명에게 물은 결과 68%가 야간 개방을 원한다고 답했다.",
    "시가 주민 68%에게 물은 결과 1240명이 야간 개방을 원한다고 답했다.",
    "시가 주민 1240명에게 물은 결과 68%가 야간 개방을 원하지 않는다고 답했다.",
    "박바다 팀장은 \"요청이 가장 많았다\"고 말했다.",
    "이하늘 팀장은 \"요청이 가장 많았다\"고 말했다.",
    "이하늘 국장은 \"요청이 없었다\"고 말했다.",
    "박바다 팀장은 예산 3억달러를 쓴다고 설명했다.",
    "이용자는 지난해보다 5% 줄었다.",
    "이용자는 지난해보다 -5% 늘었다.",
    "이용자는 지난해보다 ▲5% 늘었다.",
    "이용자는 지난해보다 5% 늘었다?",
    "이용자는 지난해보다 5% 늘었다(中止).",
    "① 이용자는 지난해보다 5% 늘었다.",
    "기온은 3도였다.",
    "해오름시는 2026년 12월 21일부터 시립도서관을 밤 10시까지 연다고 18일 밝혔다.",
    "전혀 다른 이야기다.",
    "<b>이용자</b>는 지난해보다 5% 늘었다.",
    "",
])
def test_wrong_or_unconfirmed_text_does_not_pass(pipeline, body):
    assert status(pipeline, body) != "normal"


def test_dropped_sign_is_noticed(pipeline):
    from dataclasses import replace
    item = replace(ITEM, body_text=BODY + " 수출은 ▲5.2% 변했다.")
    assert status(pipeline, "수출은 ▲5.2% 변했다.", item) == "normal"
    assert status(pipeline, "수출은 5.2% 변했다.", item) != "normal"


def test_partial_source_and_very_long_text_are_not_checked(pipeline):
    from dataclasses import replace
    with pytest.raises(ProcessingError):
        status(pipeline, BODY, replace(ITEM, full_text_collected=False))
    with pytest.raises(ProcessingError):
        status(pipeline, "이용자는 늘었다.\n" * 200)


def test_fictional_addresses():
    assert is_fictional("http://city.test/a") and not is_fictional("https://example.com/.test")
