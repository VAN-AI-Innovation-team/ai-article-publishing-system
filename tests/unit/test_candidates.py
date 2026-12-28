"""Tests for editorial rule loading and candidate evaluation."""

import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

import yaml

from van_article_publishing_system.processing.candidates import (
    NewsEvidence, Rule, evaluate_candidate, load_rules,
)
from van_article_publishing_system.processing.normalization import normalize_feed_item
from van_article_publishing_system.collection.feeds import FeedItem

ITEM = FeedItem(
    source_id="demo", title="Example", link=None, guid=None,
    published=None, author=" ", summary=None, content=None,
)
ENTRY = dict(
    id="test", field="source_id", equals="demo",
    decision="candidate", reason="테스트 출처",
)
RULE = Rule(**ENTRY)


class LoadRulesTests(unittest.TestCase):
    """Validate configuration before activating editorial rules."""

    def load(self, *entries, confirmed=True):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "rules.yaml"
            data = {"confirmed": confirmed, "rules": list(entries)}
            path.write_text(yaml.safe_dump(data), encoding="utf-8")
            return load_rules(path)

    def test_loads_confirmed_rules_in_order(self):
        other = replace(RULE, id="other", decision="excluded")
        loaded = self.load(ENTRY, dict(ENTRY, id="other", decision="excluded"))
        self.assertEqual(loaded, (RULE, other))

    def test_returns_no_rules_for_empty_list(self):
        self.assertEqual(self.load(), ())

    def test_skips_unconfirmed_rules(self):
        self.assertEqual(self.load(ENTRY, confirmed=False), ())

    def test_rejects_duplicate_rule_ids(self):
        with self.assertRaisesRegex(ValueError, "Duplicate editorial rule ID: test"):
            self.load(ENTRY, ENTRY)

    def test_rejects_unsupported_metadata_field(self):
        message = "Unsupported metadata field in rule test: unknown"
        with self.assertRaisesRegex(ValueError, message):
            self.load(dict(ENTRY, field="unknown"))

    def test_rejects_invalid_decision(self):
        with self.assertRaisesRegex(ValueError, "Invalid decision in rule test: typo"):
            self.load(dict(ENTRY, decision="typo"))

    def test_rejects_empty_reason(self):
        with self.assertRaises(ValueError) as error:
            self.load(dict(ENTRY, reason=""))
        self.assertIn("rules[0].reason must be a non-empty string", str(error.exception))

    def test_rejects_missing_fields(self):
        with self.assertRaises(ValueError) as error:
            self.load({})
        self.assertIn("rules[0] must contain id, field, decision and reason", str(error.exception))

    def test_rejects_string_instead_of_boolean(self):
        with self.assertRaisesRegex(ValueError, "confirmed must be a boolean"):
            self.load(ENTRY, confirmed="false")

    def test_rejects_invalid_comparison_types(self):
        base = dict(id="rank", field="core_media_daily_rank", decision="candidate", reason="rank")
        for invalid in (True, 0, -1, 1.5, "50"):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                self.load(dict(base, max=invalid))
        with self.assertRaises(ValueError):
            self.load(dict(base, max=50, min=1))
        with self.assertRaises(ValueError):
            self.load(dict(base, field="mentions_korea", equals="true"))

    def test_uses_configured_threshold(self):
        rules = self.load(dict(id="count", field="simultaneous_media_count",
                               min=3, decision="candidate", reason="test"))
        evidence = NewsEvidence(source_type="foreign_media", simultaneous_media_count=2)
        self.assertEqual(evaluate_candidate(ITEM, rules, evidence=evidence).decision, "needs_review")
        result = evaluate_candidate(ITEM, rules, evidence=replace(evidence, simultaneous_media_count=3))
        self.assertEqual(result.decision, "candidate")


class EvaluateCandidateTests(unittest.TestCase):
    """Check decisions and the evidence returned for each item."""

    def test_returns_needs_review_without_active_rules(self):
        result = evaluate_candidate(ITEM, ())
        self.assertEqual(result.decision, "needs_review")
        self.assertEqual(result.reason, "활성 편집 규칙 없음")
        self.assertEqual(result.results, ())

    def test_returns_decision_and_rule_results(self):
        other = replace(RULE, id="other", equals="x")
        for decision in ("candidate", "excluded"):
            with self.subTest(decision=decision):
                rule = replace(RULE, decision=decision)
                result = evaluate_candidate(ITEM, (rule, other))
                self.assertIs(result.item, ITEM)
                self.assertEqual(result.decision, decision)
                self.assertEqual(result.reason, rule.reason)
                self.assertEqual([r.rule for r in result.results], [rule, other])
                statuses = [r.status for r in result.results]
                self.assertEqual(statuses, ["matched", "unmatched"])

    def test_missing_metadata_overrides_exclusion(self):
        exclusion = replace(RULE, decision="excluded")
        for field in ("author", "link"):
            with self.subTest(field=field):
                other = replace(RULE, id="other", field=field)
                result = evaluate_candidate(ITEM, (exclusion, other))
                self.assertEqual(result.decision, "needs_review")
                self.assertEqual(result.reason, f"필수 메타데이터 누락: {field}")
                self.assertEqual(result.results[1].status, "missing")

    def test_returns_needs_review_for_conflicting_rules(self):
        exclusion = replace(RULE, id="other", decision="excluded")
        result = evaluate_candidate(ITEM, (RULE, exclusion))
        self.assertEqual(result.decision, "needs_review")
        self.assertEqual(result.reason, "기사화·제외 규칙 간 충돌")

    def test_returns_needs_review_when_no_rule_matches(self):
        result = evaluate_candidate(ITEM, (replace(RULE, equals="other"),))
        self.assertEqual(result.decision, "needs_review")
        self.assertEqual(result.reason, "일치하는 편집 규칙 없음")


class NewsValueTests(unittest.TestCase):
    """Exercise the shipped policy with evidence for a single report."""

    rules = load_rules(Path(__file__).resolve().parents[2] / "config/editorial_rules.yaml")
    evidence = NewsEvidence(
        source_type="foreign_media",
        mentions_korea=False,
        simultaneous_media_count=1,
        is_core_media=False,
        is_advertising=False,
    )

    def evaluate(self, **changes):
        return evaluate_candidate(ITEM, self.rules, evidence=replace(self.evidence, **changes))

    def test_korea_mention(self):
        result = self.evaluate(mentions_korea=True)
        self.assertEqual(result.decision, "candidate")
        self.assertEqual(result.reason, "한국 관련 언급")

    def test_media_count_boundary(self):
        self.assertEqual(self.evaluate(simultaneous_media_count=1).decision, "needs_review")
        result = self.evaluate(simultaneous_media_count=2)
        self.assertEqual(result.decision, "candidate")
        self.assertEqual(result.results[1].value, 2)

    def test_core_media_rank_boundary(self):
        for rank, decision in [(1, "candidate"), (50, "candidate"), (51, "needs_review")]:
            with self.subTest(rank=rank):
                result = self.evaluate(is_core_media=True, daily_view_rank=rank)
                self.assertEqual(result.decision, decision)

    def test_non_core_rank_is_ignored(self):
        result = self.evaluate(daily_view_rank=1)
        self.assertEqual(result.results[2].status, "not_applicable")
        self.assertEqual(result.decision, "needs_review")

    def test_foreign_ad_is_excluded(self):
        self.assertEqual(self.evaluate(is_advertising=True).decision, "excluded")

    def test_ad_conflicting_with_selection_requires_review(self):
        result = self.evaluate(is_advertising=True, mentions_korea=True)
        self.assertEqual(result.decision, "needs_review")
        self.assertIn("충돌", result.reason)

    def test_domestic_press_release_skips_ad_exclusion(self):
        for ad in (True, False, None):
            with self.subTest(ad=ad):
                result = self.evaluate(source_type="domestic_press_release",
                                       is_advertising=ad, mentions_korea=True)
                self.assertEqual(result.decision, "candidate")
                self.assertEqual(result.results[3].status, "not_applicable")

    def test_no_evidence_requires_review(self):
        result = evaluate_candidate(ITEM, self.rules)
        self.assertEqual(result.decision, "needs_review")
        self.assertIn("source_type", result.reason)

    def test_invalid_or_missing_evidence_overrides_matches(self):
        for field, value in [
            ("source_type", "domestic_media"), ("mentions_korea", None),
            ("is_core_media", None), ("daily_view_rank", 0), ("daily_view_rank", None),
            ("simultaneous_media_count", True), ("is_advertising", None),
        ]:
            with self.subTest(field=field, value=value):
                data = dict(mentions_korea=True, simultaneous_media_count=2,
                            is_core_media=True, daily_view_rank=1)
                data[field] = value
                result = self.evaluate(**data)
                self.assertEqual(result.decision, "needs_review")
                self.assertIn(field, result.reason)

    def test_normalized_item_preserves_metadata_and_all_reasons(self):
        raw = replace(ITEM, link="https://example.org/news", published="today")
        item = normalize_feed_item(raw).item
        self.assertIsNotNone(item)
        rules = self.rules + (
            replace(RULE, id="url", field="link", equals=raw.link),
            replace(RULE, id="date", field="published", equals=raw.published),
        )
        evidence = replace(self.evidence, mentions_korea=True, simultaneous_media_count=2)
        result = evaluate_candidate(item, rules, evidence=evidence)
        self.assertIs(result.item, item)
        self.assertEqual(result.decision, "candidate")
        self.assertIn("한국 관련 언급", result.reason)
        self.assertIn("복수 매체 동시 보도", result.reason)
        self.assertEqual([r.status for r in result.results[-2:]], ["matched", "matched"])
