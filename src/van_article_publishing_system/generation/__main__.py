"""Process local JSON articles: python -m van_article_publishing_system.generation FILE"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

from .adapter import document_from_item
from .pipeline import load_settings, process
from .providers import ProviderError, provider_from_env
from .store import ResultStore


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="사실 카드·초안·검증 결과를 만듭니다 (기본: 오프라인).")
    parser.add_argument("file", type=Path, help="기사 객체 또는 배열이 든 JSON 파일")
    parser.add_argument("--config", type=Path, default=Path("config/ai_processing"))
    parser.add_argument("--references", type=Path, help="선택한 생성기에 전달할 수 있는 승인 문체 메모 YAML")
    parser.add_argument("--db", type=Path, help="결과를 저장할 SQLite 파일")
    parser.add_argument("--json", action="store_true", help="전체 결과를 JSON으로 출력")
    parser.add_argument("--review-rules", type=Path, help="승인된 로컬 names.yaml 및 expressions.yaml 폴더")
    args = parser.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):  # Korean output on Windows consoles
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    try:
        items = json.loads(args.file.read_text(encoding="utf-8"))
        settings = load_settings(args.config, review_rules=args.review_rules, references_path=args.references)
        provider = provider_from_env()
    except (OSError, ValueError, ProviderError) as exc:
        print(f"오류: {exc}", file=sys.stderr)
        return 2
    results = [process(document_from_item(i), settings, provider)
               for i in (items if isinstance(items, list) else [items])]
    if args.db:
        store = ResultStore(args.db)
        for result in results:
            store.save(result)
    if args.json:
        print(json.dumps([r.to_dict() for r in results], ensure_ascii=False, indent=2))
        return 0
    for r in results:
        print(f"[{r.status}] {r.document.item_id} · 분야 {r.classification.category or '미정'}"
              f" · 유형 {r.classification.article_type or '미정'} · 작성 {r.provider}")
        print(f"  분류 [{r.classification.status}] {r.classification.reason}")
        print(f"  사실 {len(r.facts.facts)}건, 샘플 설정: {', '.join(r.unconfirmed_config) or '없음'}")
        for name, text in r.article_fields().items():
            print(f"  {name}: {text}")
        for key, rows in r.review.items():
            for row in rows:
                print(f"  [내부 검수] {key}: {row}")
        for f in r.report.findings:
            print(f"  - {f.severity} {f.code}: {f.message}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
