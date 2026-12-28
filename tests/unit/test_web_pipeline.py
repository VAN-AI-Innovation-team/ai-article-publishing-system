"""Boundary with lanes A and B."""
from van_article_publishing_system.collection.feeds import FeedItem
from van_article_publishing_system.processing.normalization import normalize_feed_item
from van_article_publishing_system.web.pipeline import CollectedItem, aware_time, from_normalized, literal_check


def test_normalized_feed_item_becomes_contract_item():
    raw = FeedItem("src", "제목", "https://example.invalid/1", "g1", "Mon, 28 Dec 2026 09:00:00 +0900",
                   None, "요약", "<p>본문 10명</p>")
    item = from_normalized(normalize_feed_item(raw).item, "가상 매체")
    assert (item.source_id, item.source_name, item.text) == ("src", "가상 매체", "본문 10명")
    assert item.published_at == "2026-12-28T09:00:00+09:00"
    assert item.item_id == from_normalized(normalize_feed_item(raw).item, "가상 매체").item_id
    assert not item.synthetic


def test_time_without_offset_stays_unknown():
    assert aware_time("2026-12-28T09:00:00") is None
    assert aware_time("어제") is None
    assert aware_time("") is None


def check(text, body, url="https://example.invalid/1", facts=()):
    item = CollectedItem("i", "s", "가상", url, "2026-01-01T00:00:00+00:00", "제목", text)
    return literal_check(item, {"title": "제목", "lead": "리드", "body": body, "summary": "요약"}, 3, facts)


def test_literal_check_numbers_and_quotes():
    fact = (("c", "1,200명이 왔다"),)
    assert check("1,200명이 왔다", "1200명", facts=fact).status == "normal"
    assert check("1,200명이 왔다", "1,500명", facts=fact).status == "error"
    assert check("그는 \"좋다\"고 했다", "그는 “좋다”고 했다", facts=(("c", "그는"),)).status == "normal"
    assert check("그는 \"좋다\"고 했다", "그는 “나쁘다”고 했다").status == "error"
    assert check("Opens in June.", "6월에 연다", facts=(("c", "Opens"),)).status == "normal"
    assert check("글", "글", facts=(("c", "없는 근거"),)).status == "error"
    assert check("글", "글").status == "needs_review"  # no fact cards is not a pass
    assert check("글", "글", url="javascript:alert(1)", facts=(("c", "글"),)).status == "needs_review"
