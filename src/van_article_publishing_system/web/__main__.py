"""Start the demo: ``uv run demo.py`` or ``python -m van_article_publishing_system.web``."""
from __future__ import annotations

import argparse
import sys
import webbrowser
from pathlib import Path


def main(argv=None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    parser = argparse.ArgumentParser(description="기사 검수 데모")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--data", type=Path, default=Path(".demo-data"), help="데모 기록을 둘 폴더")
    parser.add_argument("--reset", action="store_true", help="데모 기록을 지우고 처음부터 시작")
    parser.add_argument("--no-open", action="store_true", help="브라우저를 자동으로 열지 않음")
    parser.add_argument("--ollama-model", help="새 초안에 설치된 로컬 Ollama 모델 사용 (이름:태그)")
    parser.add_argument("--references", type=Path, help="새 초안 생성용 승인 문체 메모 YAML")
    parser.add_argument("--review-rules", type=Path, help="승인된 로컬 names.yaml 및 expressions.yaml 폴더")
    args = parser.parse_args(argv)
    try:
        from van_article_publishing_system.operations.alerts import (
            AlertConfigError, AlertWatcher, load_alert_settings,
        )
        from van_article_publishing_system.web import desk as desk_module
        from van_article_publishing_system.web.pipeline import build_pipeline
        from van_article_publishing_system.web.server import DemoServer
    except ModuleNotFoundError as exc:
        if exc.name and exc.name.startswith("issue11"):
            print("저장소 폴더 안에서 실행해 주세요: uv run demo.py")
            return 1
        raise

    try:
        alerts = load_alert_settings(desk_module.ALERTS)
    except AlertConfigError as exc:
        print(f"알림 설정을 고친 뒤 다시 켜 주세요. {exc}")
        return 1
    args.data.mkdir(parents=True, exist_ok=True)
    database = args.data / "news-demo.sqlite"
    if args.reset:
        try:
            for name in ("news-demo.sqlite", "collection.sqlite", "collection.sqlite.lock", "ai-results.sqlite"):
                (args.data / name).unlink(missing_ok=True)
        except PermissionError:
            print("데모가 이미 켜져 있습니다. 먼저 끄고 다시 해 주세요.")
            return 1
    try:
        pipeline = build_pipeline(args.data, review_rules=args.review_rules, ollama_model=args.ollama_model,
                                  references_path=args.references)
    except (ValueError, OSError) as exc:
        print(f"검수 설정을 확인하세요. {exc}")
        return 1
    desk = desk_module.EditorDesk(database, pipeline, alerts)
    print(f"새 초안 설정 · {pipeline.label}", flush=True)
    result = desk.run_intake()
    server = None
    for port in ([args.port] if args.port == 0 else range(args.port, args.port + 10)):
        try:
            server = DemoServer(port, desk)
            break
        except OSError:
            continue
    if server is None:
        print("쓸 수 있는 포트가 없습니다. --port 로 다른 번호를 지정해 주세요.")
        return 1
    print(f"수집 결과: 새 초안 {result['drafted']}건, 초안 실패 {result['failed']}건, 이미 받은 기사 {result['known']}건, "
          f"실패한 수집처 {', '.join(result['failed_sources']) or '없음'}")
    print(f"기사 검수 데모: {server.url}\n끄려면 이 창에서 Ctrl+C를 누르세요.", flush=True)
    if not args.no_open:
        webbrowser.open(server.url)
    watcher = AlertWatcher(desk.check_alerts, alerts.check_every_minutes)
    watcher.start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n데모를 껐습니다.")
    finally:
        watcher.stop()
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
