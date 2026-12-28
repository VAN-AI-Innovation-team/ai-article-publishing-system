"""Keep every processing result in a local SQLite file (append only)."""
from __future__ import annotations

from contextlib import closing
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3

from .pipeline import ProcessingResult


class ResultStore:
    def __init__(self, path: str | Path):
        self.path = str(path)
        with closing(self._connect()) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS ai_results (
                id INTEGER PRIMARY KEY AUTOINCREMENT, item_id TEXT NOT NULL,
                created_at TEXT NOT NULL, status TEXT NOT NULL, data TEXT NOT NULL)""")

    def _connect(self):
        return sqlite3.connect(self.path, timeout=10)

    def save(self, result: ProcessingResult) -> int:
        with closing(self._connect()) as db, db:
            return db.execute(
                "INSERT INTO ai_results (item_id, created_at, status, data) VALUES (?, ?, ?, ?)",
                (result.document.item_id, datetime.now(timezone.utc).isoformat(), result.status,
                 json.dumps(result.to_dict(), ensure_ascii=False))).lastrowid

    def latest(self, item_id: str) -> dict | None:
        with closing(self._connect()) as db:
            row = db.execute("SELECT data FROM ai_results WHERE item_id=? ORDER BY id DESC LIMIT 1",
                             (item_id,)).fetchone()
        return json.loads(row[0]) if row else None
