"""Issue #14: hand pending alerts to a configured channel.

The real channel and thresholds are undecided, so the only notifier here is a
local mock. Nothing is sent outside this computer.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Protocol

from van_article_publishing_system.operations.audit import OperationsStore


class Notifier(Protocol):
    def notify(self, alert: dict) -> None: ...


class MockNotifier:
    """Keeps alerts in memory instead of sending them."""
    def __init__(self):
        self.delivered: list[dict] = []

    def notify(self, alert: dict) -> None:
        self.delivered.append(alert)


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
    """Record one alert per revision whose review has waited longer than ``wait_hours``.

    The threshold has no default because operations staff have not set one.
    """
    limit = (now or datetime.now(timezone.utc)) - timedelta(hours=wait_hours)
    flagged = 0
    for article in workspace.pending():
        ref = f"revision:{article.revision}"
        events = workspace.audit.history(article.id)
        since = [e["occurred_at"] for e in events
                 if e["event_type"] in ("review_requested", "edited")]
        already = any(e["event_type"] == "review_overdue" and e["evidence_ref"] == ref for e in events)
        if since and not already and datetime.fromisoformat(since[-1]) < limit:
            workspace.audit.record(article.id, "review_overdue", evidence_ref=ref)
            flagged += 1
    return flagged
