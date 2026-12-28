"""Issue #14: hand pending alerts to a configured channel.

The real channel and thresholds are undecided, so the only notifier here is a
local mock. Nothing is sent outside this computer. Alerts carry identifiers and
an evidence reference, never article text.
"""
from __future__ import annotations

import math
import threading
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Protocol

import yaml

from van_article_publishing_system.operations.audit import OperationsStore


class AlertConfigError(ValueError):
    """The alert settings cannot be used. The message is shown to the operator."""


@dataclass(frozen=True)
class AlertSettings:
    channel: str
    review_wait_hours: float
    check_every_minutes: float
    confirmed: bool


class Notifier(Protocol):
    def notify(self, alert: dict) -> None: ...


class MockNotifier:
    """Keeps alerts in memory instead of sending them."""
    def __init__(self):
        self.delivered: list[dict] = []

    def notify(self, alert: dict) -> None:
        self.delivered.append(alert)


CHANNELS: dict[str, Callable[[], Notifier]] = {"mock": MockNotifier}


def load_alert_settings(path: str | Path) -> AlertSettings:
    """Read the settings strictly: a typing mistake must not silently disable alerts."""
    name = Path(path).name
    try:
        data = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, yaml.YAMLError):
        raise AlertConfigError(f"{name}: 파일을 읽을 수 없습니다.") from None
    keys = set(AlertSettings.__dataclass_fields__)
    if not isinstance(data, dict) or set(data) != keys:
        raise AlertConfigError(f"{name}: 항목은 {', '.join(sorted(keys))} 네 개여야 합니다.")
    if not isinstance(data["channel"], str) or data["channel"] not in CHANNELS:
        raise AlertConfigError(f"{name}: channel은 지금 {', '.join(CHANNELS)}만 쓸 수 있습니다.")
    if type(data["confirmed"]) is not bool:
        raise AlertConfigError(f"{name}: confirmed는 true 또는 false여야 합니다.")
    for key in ("review_wait_hours", "check_every_minutes"):
        value = data[key]
        # The upper limit (ten years) keeps the date arithmetic valid.
        if type(value) not in (int, float) or not math.isfinite(value) or not 0 < value <= 87_600:
            raise AlertConfigError(f"{name}: {key}는 0보다 크고 87600 이하인 숫자여야 합니다.")
    return AlertSettings(**data)


def dispatch_alerts(store: OperationsStore, notifier: Notifier) -> int:
    """Deliver pending alerts. One that fails stays pending for the next call."""
    sent = 0
    for alert in store.pending_alerts():
        try:
            notifier.notify(alert)
        except Exception:
            continue
        store.mark_alert_delivered(alert["alert_id"])
        sent += 1
    return sent


def flag_overdue_reviews(workspace, wait_hours: float, *, now: datetime | None = None) -> int:
    """Record one alert per article whose review has waited longer than ``wait_hours``.

    Edits during the wait neither restart the clock nor repeat the alert. A new wait,
    after a decision was withdrawn or a rejected article was edited, can alert again.
    """
    limit = (now or datetime.now(timezone.utc)) - timedelta(hours=wait_hours)
    flagged = 0
    with workspace.lock:
        for article in workspace.pending():
            since = datetime.fromisoformat(workspace.waiting_since(article.id))
            if since >= limit:
                continue
            if any(e["event_type"] == "review_overdue"
                   and datetime.fromisoformat(e["occurred_at"]) >= since
                   for e in workspace.audit.history(article.id)):
                continue
            workspace.audit.record(article.id, "review_overdue",
                                   evidence_ref=f"revision:{article.revision}")
            flagged += 1
    return flagged


def recent_alerts(workspace, limit: int = 50) -> tuple[list[dict], int]:
    """Newest alerts with their delivery state, and how many exist in total."""
    with closing(workspace.connect()) as db:
        rows = db.execute("""SELECT alerts.id AS alert_id, alerts.status AS delivery, events.article_id,
            events.event_type, events.actor_id, events.occurred_at, events.error_type, events.evidence_ref
            FROM alerts JOIN events ON events.id=alerts.event_id
            ORDER BY alerts.id DESC LIMIT ?""", (limit,)).fetchall()
        total = db.execute("SELECT COUNT(*) FROM alerts").fetchone()[0]
    return [dict(row) for row in rows], total


class AlertWatcher:
    """Runs ``check`` at once and then at every interval, away from page requests."""
    def __init__(self, check: Callable[[], object], every_minutes: float):
        self._check, self._seconds = check, max(1.0, every_minutes * 60)
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="alert-watcher", daemon=True)

    def _run(self):
        while True:
            try:
                self._check()
            except Exception as exc:  # one failed check must not end the later ones
                print(f"[알림 확인 오류] {type(exc).__name__}")
            if self._stop.wait(self._seconds):
                return

    def start(self):
        self._thread.start()

    def stop(self):
        self._stop.set()
        self._thread.join(timeout=5)
