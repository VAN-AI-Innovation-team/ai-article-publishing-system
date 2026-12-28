"""People and organisations in Korean and English (#16). All names are invented."""
import json
import unittest

import yaml

from entity_eval import ROOT, parse, predict, score
from van_article_publishing_system.generation.adapter import document_from_item
from van_article_publishing_system.generation.facts import extract_facts
from van_article_publishing_system.generation.pipeline import load_settings, process

SETTINGS = load_settings(ROOT / "config" / "ai_processing")
DATA = yaml.safe_load((ROOT / "tests/fixtures/ai_processing/entities.yaml").read_text(encoding="utf-8"))
ENGLISH = ("Mayor John Carter sued Director Jane Doe on Monday. "
           "Acme Corporation will buy Bluefin Bank. \"We are ready,\" Carter said.")
KOREAN = ("Acme Corporation은 Bluefin Bank를 인수한다고 밝혔다. 배우 정하늘은 “영화가 좋다”고 말했다. "
          "가수 윤슬기는 “노래가 좋다”고 말했다. 정하늘은 윤슬기를 초대했다.")


def document(body, title="Title"):
    return document_from_item({
        "item_id": "x", "source_id": "FIXTURE", "source_name": "가상 출처", "title": title,
        "original_url": "https://example.invalid/1", "published_at": "2026-12-15T09:00:00+09:00", "body": body})


def check(body, text, *ids):
    doc = document(body)
    first = {"text": extract_facts(doc, SETTINGS.lexicon, SETTINGS.names).sentences[1].span.text, "sources": ["s1"]}
    raw = json.dumps({"title": [{"text": "Title", "sources": ["t0"]}], "body": [first], "summary": [first],
                      "lead": [{"text": text, "sources": list(ids)}]})

    class Fixed:
        name = "fixed"

        def generate(self, request):
            return raw
    report = process(doc, SETTINGS, Fixed()).report
    return report.claim_status(1), {f.code for f in report.findings if f.claim == 1}


class ExtractionScoreTests(unittest.TestCase):
    def test_labelled_sentences_do_not_get_worse(self):
        """Floors just under the measured scores in docs/ai-processing.md."""
        for split, language, precision, recall in (("tune", "ko", 0.95, 0.95), ("tune", "en", 0.95, 0.95),
                                                   ("holdout", "ko", 0.85, 0.95), ("holdout", "en", 0.85, 0.85)):
            with self.subTest(f"{split} {language}"):
                tp, fp, fn, errors = score(DATA[split][language], SETTINGS)
                self.assertGreaterEqual(tp / (tp + fp), precision, errors)
                self.assertGreaterEqual(tp / (tp + fn), recall, errors)

    def test_spans_are_exact(self):
        for body in (ENGLISH, KOREAN):
            doc = document(body)
            facts = extract_facts(doc, SETTINGS.lexicon, SETTINGS.names).facts
            self.assertTrue(facts)
            for fact in facts:
                self.assertTrue(fact.span.valid_for(doc) and fact.text == fact.span.text, fact)

    def test_uncertain_names_are_marked(self):
        def certain(text):
            sheet = extract_facts(document(text), SETTINGS.lexicon, SETTINGS.names)
            return {f.text: f.detail["certain"] for f in sheet.of("person")}
        self.assertEqual(certain("박하늘은 최바다를 비판했다."), {"박하늘": False, "최바다": False})
        self.assertEqual(certain("박하늘은 웃었다. 배우 박하늘은 떠났다."), {"박하늘": True})
        self.assertEqual(certain("Zorin Quell said it was late."), {"Zorin Quell": False})
        self.assertEqual(certain("Mayor Zorin Quell said it was late."), {"Zorin Quell": True})

    def test_traps_give_nothing(self):
        for text in ("성장하는 도시다.", "In May, Victoria Station closed.",
                     "The Jordan River Bridge opened."):
            with self.subTest(text):
                self.assertEqual(predict(text, SETTINGS), set())

    def test_surname_with_market_word_is_only_certain_after_the_full_name(self):
        self.assertEqual(predict("이 시장은 크다.", SETTINGS, certain_only=True), set())
        text = "이다라 시장이 왔다. 이 시장은 웃었다."
        self.assertIn(("person", 12, "이"), predict(text, SETTINGS, certain_only=True))

    def test_label_format(self):
        self.assertEqual(parse("배우 [정하늘|P]은"), ("배우 정하늘은", {("person", 3, "정하늘")}))


class VerificationTests(unittest.TestCase):
    def test_correct_sentences_pass(self):
        for text, source in (
            ("Acme Corporation은 Bluefin Bank를 인수한다.", "s1"),
            ("Acme Corp.은 Bluefin Bank를 인수한다.", "s1"),
            ("정하늘은 “영화가 좋다”고 했다.", "s2"),
            ("배우 정하늘 씨는 “영화가 좋다”고 말했다.", "s2"),
            ("정하늘이 윤슬기를 초대했다.", "s4"),
        ):
            with self.subTest(text):
                self.assertEqual(check(KOREAN, text, source), ("normal", set()))

    def test_correct_english_sentences_only_ask_for_translation(self):
        for text, source in (("Mayor Carter sued Jane Doe on Monday.", "s1"),
                             ("Acme Corp. will buy Bluefin Bank.", "s2")):
            with self.subTest(text):
                self.assertEqual(check(ENGLISH, text, source), ("needs_review", {"not_korean"}))

    def test_swapped_names_are_blocked(self):
        for body, text, ids, status, code in (
            (ENGLISH, "Mayor John Porter sued Director Jane Doe.", ["s1"], "error", "person_not_in_source"),
            (ENGLISH, "Governor John Carter sued Director Jane Doe.", ["s1"], "error", "title_mismatch"),
            (ENGLISH, "Globex Corporation will buy Bluefin Bank.", ["s2"], "error", "org_not_in_source"),
            (ENGLISH, "Acme Bank will buy Bluefin Bank.", ["s2"], "error", "org_not_in_source"),
            (ENGLISH, "\"We are ready,\" Jane Doe said.", ["s3"], "error", "speaker_mismatch"),
            (ENGLISH, "Director Jane Doe sued Mayor John Carter.", ["s1"], "needs_review", "name_order_changed"),
            (ENGLISH, "Bluefin Bank will buy Acme Corporation.", ["s2"], "needs_review", "name_order_changed"),
            # Korean draft of an English source: compared by dictionary or Latin spelling only
            (ENGLISH, "Globex Corporation이 Bluefin Bank를 인수한다.", ["s2"], "needs_review", "org_not_in_source"),
            (ENGLISH, "존 샘플은 Bluefin Bank를 인수한다.", ["s2"], "needs_review", "person_not_in_source"),
            (KOREAN, "Apex Corporation은 Bluefin Bank를 인수한다.", ["s1"], "error", "org_not_in_source"),
            (KOREAN, "가수 정하늘은 “영화가 좋다”고 말했다.", ["s2"], "error", "title_mismatch"),
            (KOREAN, "윤슬기는 “영화가 좋다”고 말했다.", ["s2", "s3"], "needs_review", "speaker_mismatch"),
            (KOREAN, "윤슬기는 정하늘을 초대했다.", ["s4"], "needs_review", "role_changed"),
        ):
            with self.subTest(text):
                result, codes = check(body, text, *ids)
                self.assertEqual(result, status)
                self.assertIn(code, codes)


if __name__ == "__main__":
    unittest.main()
