"""Score people/organisation extraction: python tests/unit/entity_eval.py

A prediction counts only if kind, text and position all match the label.
"""
from pathlib import Path
import re
import sys

import yaml

from van_article_publishing_system.generation.adapter import document_from_item
from van_article_publishing_system.generation.facts import extract_facts
from van_article_publishing_system.generation.pipeline import load_settings

ROOT = Path(__file__).resolve().parents[2]
LABELS = {"P": "person", "O": "organisation"}


def parse(marked):
    text, gold = "", set()
    for i, part in enumerate(re.split(r"\[([^\[\]|]+\|[PO])\]", marked)):
        if i % 2:
            name, label = part.rsplit("|", 1)
            gold.add((LABELS[label], len(text), name))
            part = name
        text += part
    return text, gold


def predict(text, settings, *, certain_only=False):
    sheet = extract_facts(document_from_item({"title": "", "body": text}), settings.lexicon, settings.names)
    return {(f.kind, f.span.start, f.text) for f in sheet.facts if f.kind in LABELS.values()
            and (f.detail.get("certain", True) or not certain_only)}


def score(sentences, settings, *, certain_only=False):
    """Return true positives, false positives, false negatives and the mistakes."""
    tp = fp = fn = 0
    errors = []
    for marked in sentences:
        text, gold = parse(marked)
        found = predict(text, settings, certain_only=certain_only)
        tp, fp, fn = tp + len(gold & found), fp + len(found - gold), fn + len(gold - found)
        if found != gold:
            errors.append((text, sorted(n for *_, n in gold - found), sorted(n for *_, n in found - gold)))
    return tp, fp, fn, errors


def main():
    settings = load_settings(ROOT / "config" / "ai_processing")
    data = yaml.safe_load((ROOT / "tests/fixtures/ai_processing/entities.yaml").read_text(encoding="utf-8"))
    for split, languages in data.items():
        for language, sentences in languages.items():
            for certain in (False, True):
                tp, fp, fn, errors = score(sentences, settings, certain_only=certain)
                precision, recall = tp / (tp + fp) if tp + fp else 0, tp / (tp + fn)
                print(f"{split:8}{language} {'certain' if certain else 'all':8} "
                      f"P={precision:.2f} R={recall:.2f} (tp={tp} fp={fp} fn={fn})")
                if "-v" in sys.argv and not certain and (split == "tune" or "--holdout" in sys.argv):
                    for text, missed, wrong in errors:
                        print("   ", text, "| missed", missed, "| wrong", wrong)


if __name__ == "__main__":
    main()
