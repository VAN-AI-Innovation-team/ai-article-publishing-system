"""Same-story and follow-up suggestions."""

from __future__ import annotations

import tempfile
import unittest
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from itertools import permutations
from pathlib import Path
import sqlite3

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

    def test_group_compares_years_and_quarters_independently(self) -> None:
        first = story("a", "예시전자 2026년 2분기 영업이익 발표")
        for period in ("2026년 3분기", "2027년 2분기"):
            with self.subTest(period=period):
                other = story("b", f"예시전자 {period} 영업이익 발표", 2)
                self.assertIsNone(suggest_group(other, {}, [first], RULES))
                disabled = replace(RULES, reject_number_mismatch=False)
                self.assertIsNotNone(suggest_group(other, {}, [first], disabled))

    def test_group_allows_missing_or_overlapping_periods(self) -> None:
        first = story("a", "예시전자 2026년 2분기 영업이익 발표")
        for period in ("2026년 2분기", "2026년", "2분기", "2025년 2026년 2분기", "2026년 1분기 2분기"):
            with self.subTest(period=period):
                other = story("b", f"예시전자 {period} 영업이익 발표", 2)
                self.assertIsNotNone(suggest_group(other, {}, [first], RULES))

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

    def test_follow_up_keeps_existing_number_comparison(self) -> None:
        first = story("a", "예시전자 2026년 2분기 영업이익 발표")
        later = story("b", "예시전자 2026년 3분기 영업이익 발표", 48)
        found, = suggest_follow_ups(later, [(first, "g")], RULES)
        self.assertEqual(found.earlier_item_id, first.item_id)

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


class RecheckTests(unittest.TestCase):
    """Suggestions follow the stored titles and times, not the order of collection."""

    BUS = ("a", 0, "한강시 전기버스 40대 도입 발표")
    SAME = ("b", 1, "한강시, 전기버스 40대 도입")
    LATER = ("c", 72, "한강시 전기버스 40대 운행 시작")

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)

    def collect(self, name: str, *articles: tuple[str, float, str]):  # noqa: ANN201
        """Store articles as (source, hours, title) and run one cycle in a new process state."""

        database = self.folder / name
        config = CollectionConfig(SourceRegistry((), ()), database, http=HttpSettings(), stories=RULES)
        if not database.exists():
            run_cycle(config)
        with CollectionStore(database) as store, store.transaction():
            for source_id, hours, title in articles:
                store.save_item(
                    store.runs(1)[0]["run_id"], make_source(source_id),
                    NormalizedFeedItem(source_id, title, f"http://site.test/{source_id}", "", "", "",
                                       "원문", "", True),
                    published=START + timedelta(hours=hours), body_is_full=True, fetch_page=False, now=START)
        return run_cycle(config)

    def suggested(self, name: str) -> tuple:
        with CollectionStore(self.folder / name) as store:
            groups = [{i["source_id"]: i["basis"] for i in g["items"]} for g in store.story_groups()]
            links = [(f["earlier_source_id"], f["source_id"], f["basis"]) for f in store.follow_ups()]
        return sorted(groups, key=sorted), links

    def pairs(self, name: str) -> tuple:
        groups, links = self.suggested(name)
        return [sorted(g) for g in groups], [link[:2] for link in links]

    def withdrawn(self, name: str) -> list[dict]:
        with CollectionStore(self.folder / name) as store:
            return store.withdrawn_suggestions()

    def test_changed_title_is_checked_again_and_the_old_suggestion_is_kept_as_history(self) -> None:
        self.collect("x", self.BUS, self.SAME, self.LATER)
        self.assertEqual(self.pairs("x"), ([["a", "b"]], [("b", "c")]))
        self.collect("x", ("b", 1, "프로야구 결승전 우승팀 결정"))
        self.assertEqual(self.pairs("x"), ([], [("a", "c")]))
        history = self.withdrawn("x")
        self.assertEqual(sum(row["earlier_item_id"] is None for row in history), 2)
        self.assertEqual(sum(row["earlier_item_id"] is not None for row in history), 1)
        self.collect("x", self.SAME)
        self.assertEqual(self.pairs("x"), ([["a", "b"]], [("b", "c")]))

    def test_member_left_behind_can_join_another_report(self) -> None:
        self.collect("x", ("a", 0, "예시시 버스 요금 인상 확정"), ("b", 20, "예시시 버스 요금 인상 확정"))
        self.collect("x", ("c", 40, "예시시 버스 요금 인상 확정"))
        self.assertEqual(self.pairs("x")[0], [["a", "b"]])
        self.collect("x", ("a", 0, "프로야구 결승전 우승팀 결정"))
        self.assertEqual(self.pairs("x")[0], [["b", "c"]])

    def test_result_does_not_depend_on_the_order_of_collection(self) -> None:
        articles = [self.BUS, self.SAME, self.LATER, ("d", 74, "한강시 전기버스 40대 운행 시작"),
                    ("e", 24, "한강시 전기버스 40대 도입 확정")]
        self.collect("together", *articles)
        expected = self.suggested("together")
        self.assertTrue(expected[0] and expected[1])
        for number, order in enumerate(permutations(articles)):
            for item in order:
                self.collect(str(number), item)
            with self.subTest([item[0] for item in order]):
                self.assertEqual(self.suggested(str(number)), expected)

    def test_repeat_cycles_and_restarts_change_nothing(self) -> None:
        self.collect("x", self.LATER)
        self.collect("x", self.SAME, self.BUS)
        with CollectionStore(self.folder / "x") as store:
            before = store.story_groups(), store.follow_ups(), store.withdrawn_suggestions()
        for _ in range(3):
            report = self.collect("x", self.BUS, self.SAME, self.LATER)
            self.assertEqual((report.grouped_items, report.follow_ups), (0, 0))
        with CollectionStore(self.folder / "x") as store:
            self.assertEqual(
                (store.story_groups(), store.follow_ups(), store.withdrawn_suggestions()), before)

    def test_database_from_the_previous_version_is_upgraded_and_rechecked(self) -> None:
        self.collect("x", self.BUS, self.SAME, self.LATER)
        db = sqlite3.connect(self.folder / "x")
        db.executescript("DELETE FROM follow_ups; DROP TABLE withdrawn_suggestions; PRAGMA user_version = 1;")
        db.close()
        self.collect("x")
        self.assertEqual(self.pairs("x"), ([["a", "b"]], [("b", "c")]))


if __name__ == "__main__":
    unittest.main()
