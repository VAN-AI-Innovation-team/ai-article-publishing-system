"""Command line: ``python -m van_article_publishing_system.collection run --config FILE``."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
import argparse
import json
import logging
import sqlite3
import sys
import time

from ..sources.registry import SourceRegistryLoadError
from .config import CollectionConfig, CollectionConfigError, load_collection_config
from .pipeline import CycleReport, ineligible_reasons, run_cycle
from .storage import AlreadyRunningError, CollectionStore, StorageError


def main(argv: list[str] | None = None) -> int:
    """Return 0 when done, 1 for failures with ``--strict``, 2 for bad setup, 3 when busy."""

    for stream in (sys.stdout, sys.stderr):  # Korean text on Windows consoles and pipes
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(message)s")

    args = _parser().parse_args(argv)
    try:
        config = load_collection_config(args.config)
        if args.db:
            config = replace(config, database=Path(args.db))
        return args.handler(config, args)
    except AlreadyRunningError as exc:
        print(f"실행 중: {exc}", file=sys.stderr)
        return 3
    except (CollectionConfigError, SourceRegistryLoadError, StorageError, sqlite3.Error) as exc:
        print(f"설정 또는 저장소 오류: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("중단했습니다. 다음 실행에서 이어집니다.", file=sys.stderr)
        return 130


def _parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--config", required=True, help="수집 설정 YAML")
    common.add_argument("--db", help="설정의 database 대신 사용할 SQLite 파일")
    parser = argparse.ArgumentParser(prog="python -m van_article_publishing_system.collection")
    commands = parser.add_subparsers(required=True)

    run = commands.add_parser("run", parents=[common], help="수집 주기를 한 번 실행")
    run.add_argument("--strict", action="store_true", help="실패한 출처가 있으면 종료 코드 1")
    run.set_defaults(handler=_run)

    watch = commands.add_parser("watch", parents=[common], help="주기가 된 출처를 계속 확인")
    watch.add_argument("--tick", type=float, default=30.0, help="확인 간격(초)")
    watch.add_argument("--cycles", type=int, help="지정한 횟수만 실행")
    watch.set_defaults(handler=_watch)

    status = commands.add_parser("status", parents=[common], help="출처별 상태와 최근 오류(JSON)")
    status.set_defaults(handler=_status)

    items = commands.add_parser("items", parents=[common], help="다음 단계로 넘길 항목(JSON Lines)")
    items.add_argument("--full-text-only", action="store_true")
    items.set_defaults(handler=_items)

    stories = commands.add_parser("stories", parents=[common], help="동일 사안·후속 보도 후보(JSON)")
    stories.set_defaults(handler=_stories)

    requeue = commands.add_parser("requeue", parents=[common], help="실패한 원문 수집을 다시 대기시킴")
    requeue.add_argument("--source", required=True)
    requeue.set_defaults(handler=_requeue)
    return parser


def _run(config: CollectionConfig, args: argparse.Namespace) -> int:
    report = run_cycle(config)
    _print_report(config, report)
    return 1 if args.strict and report.failed_sources else 0


def _watch(config: CollectionConfig, args: argparse.Namespace) -> int:
    remaining = args.cycles
    while remaining is None or remaining > 0:
        _print_report(config, run_cycle(config))
        sys.stdout.flush()
        if remaining is not None:
            remaining -= 1
            if remaining == 0:
                break
        time.sleep(max(args.tick, 1.0))
    return 0


def _print_report(config: CollectionConfig, report: CycleReport) -> None:
    mode = " (예시 데이터, 오프라인)" if config.fixture_site else ""
    print(f"수집 #{report.run_id}{mode}")
    for issue in config.registry.issues:
        print(f"  [설정 오류] {issue.source_id}: {issue.message}")
    for outcome in report.outcomes:
        counts = outcome.counts
        line = (
            f"  [{outcome.status}] {outcome.source_id}: 신규 {counts.new}, 갱신 {counts.updated}, "
            f"중복 {counts.duplicate}, 제외 {counts.invalid}, 요청 {outcome.attempts}회"
        )
        if outcome.error:
            line += f" - {outcome.error.kind.value}: {outcome.error.message}"
        print(line)
    print(
        f"  주기 전 {len(report.not_due)}곳, 수집 대상 아님 {len(report.skipped)}곳 / "
        f"원문 확보 {report.fulltext_collected}, 원문 실패 {report.fulltext_failed} / "
        f"그룹 후보에 추가 {report.grouped_items}, 후속 보도 후보 {report.follow_ups}"
    )


def _status(config: CollectionConfig, args: argparse.Namespace) -> int:
    with CollectionStore(config.database) as store:
        sources = []
        for source in config.registry.sources:
            state = store.source_state(source.source_id)
            reasons = ineligible_reasons(source)
            if state is None and reasons:
                continue
            due = store.next_check_at(source)
            sources.append({
                "source_id": source.source_id, "name": source.name, "skipped_because": reasons,
                "due_now": not reasons and (due is None or due <= datetime.now(timezone.utc)),
                "next_check_at": due.isoformat() if due and not reasons else None,
                **{k: v for k, v in (state or {}).items() if k != "source_id"},
            })
        _print_json({
            "sources": sources, "recent_runs": store.runs(5), "recent_errors": store.errors(limit=20),
            "duplicates": store.duplicates(),
        })
    return 0


def _items(config: CollectionConfig, args: argparse.Namespace) -> int:
    with CollectionStore(config.database) as store:
        for item in store.collected_items(full_text_only=args.full_text_only):
            print(json.dumps(item.to_dict(), ensure_ascii=False))
    return 0


def _stories(config: CollectionConfig, args: argparse.Namespace) -> int:
    with CollectionStore(config.database) as store:
        _print_json({
            "note": "편집자 확인용 후보이며 확정된 중복이나 후속 보도가 아닙니다.",
            "groups": store.story_groups(), "follow_ups": store.follow_ups(),
            "withdrawn": store.withdrawn_suggestions(),
        })
    return 0


def _requeue(config: CollectionConfig, args: argparse.Namespace) -> int:
    with CollectionStore(config.database) as store:
        print(f"{store.requeue_failed_fulltext(args.source)}건을 다시 대기시켰습니다.")
    return 0


def _print_json(value: object) -> None:
    print(json.dumps(value, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    raise SystemExit(main())
