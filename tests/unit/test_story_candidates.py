"""Same-story and follow-up suggestions."""

from __future__ import annotations

import tempfile
import unittest
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

from van_article_publishing_system.collection.config import CollectionConfig
from van_article_publishing_system.collection.http_client import HttpSettings
from van_article_publishing_system.collection.pipeline import run_cycle
from van_article_publishing_system.collection.storage import CollectionStore
from van_article_publishing_system.processing.normalization import NormalizedFeedItem
from van_article_publishing_system.processing.story_candidates import (
    StoryItem, StoryRules, missing_reason, suggest_follow_ups, suggest_group, title_words,
)
from van_article_publishing_system.sources.registry import SourceRegistry

from test_collection_http import make_source

START = datetime(2026, 12, 21, tzinfo=timezone.utc)
RULES = StoryRules(
    group_window_hours=24, group_min_similarity=0.6, group_min_shared_words=3,
    follow_up_min_gap_hours=24, follow_up_max_days=14, follow_up_min_similarity=0.4,
    follow_up_min_shared_words=3, ignored_words=("속보",))


def story(item_id: str, title: str, hours: float | None = 0, source: str | None = None) -> StoryItem:
    published = None if hours is None else START + timedelta(hours=hours)
    return StoryItem(item_id, source or f"source-{item_id}", title, published)


BASE = story("a", "[단독] 예시전자가 가상시에 배터리 공장 신설")


class GroupTests(unittest.TestCase):
    def grouped(self, item: StoryItem, rules: StoryRules = RULES) -> bool:
        return suggest_group(item, {}, [BASE], rules) is not None

    def test_titles_are_normalized(self) -> None:
        self.assertEqual(
            title_words("【속보】 ＡＢＣ, 배터리를 1,200대 공급 속보", RULES), ("abc", "배터리", "1,200대", "공급"))

    def test_same_story_with_basis(self) -> None:
        found = suggest_group(story("b", "예시전자, 가상시 배터리 공장 신설 발표", 3), {}, [BASE], RULES)
        self.assertEqual((found.group_id, found.partner_id), (None, "a"))
        self.assertEqual(found.matches[0].shared_words, ("예시전자", "가상시", "배터리", "공장", "신설"))
        self.assertEqual(found.matches[0].hours_apart, 3)

    def test_conditions_are_required_and_configurable(self) -> None:
        same = "예시전자 가상시 배터리 공장 신설"
        self.assertTrue(self.grouped(story("b", same, 24)))
        self.assertFalse(self.grouped(story("b", same, 25)))
        self.assertTrue(self.grouped(story("b", same, 25), replace(RULES, group_window_hours=30)))
        self.assertFalse(self.grouped(story("b", same, None)))
        self.assertFalse(self.grouped(story("b", "예시전자 신설")))
        self.assertFalse(self.grouped(story("b", same, 1, BASE.source_id)))
        self.assertTrue(self.grouped(
            story("b", same, 1, BASE.source_id), replace(RULES, require_different_sources=False)))

    def test_different_numbers_are_different_stories(self) -> None:
        second = story("a", "예시전자 2분기 영업이익 발표")
        third = story("b", "예시전자 3분기 영업이익 발표", 1)
        self.assertIsNone(suggest_group(third, {}, [second], RULES))
        self.assertIsNotNone(suggest_group(third, {}, [second], replace(RULES, reject_number_mismatch=False)))

    def test_joining_requires_a_match_with_every_member(self) -> None:
        near = story("b", "예시전자 가상시 배터리 공장 신설 확정", 1)
        far = story("c", "예시전자 배터리 공장 화재 원인 조사", 1)
        item = story("d", "예시전자 가상시 배터리 공장 신설", 2)
        self.assertEqual(suggest_group(item, {"g": [BASE, near]}, [], RULES).group_id, "g")
        self.assertIsNone(suggest_group(item, {"g": [BASE, far]}, [], RULES))

    def test_reasons_for_leaving_an_item_alone(self) -> None:
        self.assertEqual(missing_reason(story("b", "가 나", 0), RULES), "title_too_short")
        self.assertEqual(missing_reason(story("b", BASE.title, None), RULES), "missing_published_at")

    def test_invalid_rules(self) -> None:
        for change in ({"group_min_similarity": 0}, {"group_min_similarity": 1.1},
                       {"group_window_hours": -1}, {"group_min_shared_words": 0},
                       {"ignored_words": "속보"}, {"reject_number_mismatch": "no"}):
            with self.subTest(change), self.assertRaises(ValueError):
                replace(RULES, **change)


class FollowUpTests(unittest.TestCase):
    def test_later_report_is_suggested_with_time_order(self) -> None:
        found, = suggest_follow_ups(story("n", "예시전자 배터리 공장 착공", 72), [(BASE, "g")], RULES)
        self.assertEqual((found.earlier_item_id, found.group_id, found.match.hours_apart), ("a", "g", 72))

    def test_outside_the_conditions(self) -> None:
        title = "예시전자 배터리 공장 착공"
        for item in (story("n", title, 23), story("n", title, -72), story("n", title, 24 * 15),
                     story("n", "예시전자 신제품 공개", 72), story("n", title, None)):
            with self.subTest(item):
                self.assertEqual(suggest_follow_ups(item, [(BASE, None)], RULES), ())
        self.assertEqual(
            suggest_follow_ups(story("n", title, 72), [(BASE, "g")], RULES, own_group_id="g"), ())


class StoredCandidateTests(unittest.TestCase):
    """The stored form keeps every article and only adds candidate relations."""

    def test_groups_and_follow_ups_across_cycles(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            database = Path(folder) / "x.sqlite3"
            config = CollectionConfig(
                SourceRegistry((), ()), database, http=HttpSettings(), stories=RULES)

            def add(source_id: str, title: str, hours: float | None) -> None:
                published = None if hours is None else START + timedelta(hours=hours)
                with CollectionStore(database) as store, store.transaction():
                    run = store.runs(1)[0]["run_id"]
                    store.save_item(
                        run, make_source(source_id),
                        NormalizedFeedItem(source_id, title, f"http://site.test/{source_id}/{hours}",
                                           "", "", "", "원문 " + title, "", True),
                        published=published, body_is_full=True, fetch_page=False, now=START)

            run_cycle(config)
            add("a", "예시전자 가상시 배터리 공장 신설", 0)
            run_cycle(config)
            add("b", "예시전자, 가상시에 배터리 공장 신설 발표", 2)
            add("c", "예시전자 가상시 배터리 공장 신설", None)
            self.assertEqual(run_cycle(config).grouped_items, 2)
            add("a", "예시전자 배터리 공장 착공", 72)
            add("b", "예시전자 배터리 공장 착공 행사", 73)
            report = run_cycle(config)
            self.assertEqual((report.grouped_items, report.follow_ups), (2, 2))
            self.assertEqual(run_cycle(config).follow_ups, 0)

            with CollectionStore(database) as store:
                first, second = store.story_groups()
                self.assertEqual({first["status"], second["status"]}, {"candidate"})
                self.assertEqual([i["source_id"] for i in first["items"]], ["a", "b"])
                self.assertTrue(all(i["original_url"] and i["published_at"] for i in first["items"]))
                for link in store.follow_ups():
                    self.assertEqual((link["status"], link["group_id"]), ("candidate", first["group_id"]))
                    self.assertLess(link["earlier_published_at"], link["published_at"])
                    self.assertIn("배터리", link["basis"]["shared_words"])
                items = store.collected_items()
                self.assertEqual(len(items), 5)
                self.assertTrue(all(item.body_text == "원문 " + item.title for item in items))
                undated = next(item for item in items if item.source_id == "c")
                self.assertEqual(store.item(undated.item_id)["story_note"], "missing_published_at")


if __name__ == "__main__":
    unittest.main()
