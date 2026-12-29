"""What the editor screen can do, independent of HTTP and HTML."""
from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from dataclasses import asdict, replace
from pathlib import Path
from threading import Lock

from issue11_editorial_review.editorial_review.service import Article, ReviewError
from van_article_publishing_system.collection.handoff import CollectedItem
from van_article_publishing_system.collection.storage import StorageError
from van_article_publishing_system.editorial.persistent_review import SQLiteReviewService
from van_article_publishing_system.editorial.review_query import EditorialError, Evidence, utc_now
from van_article_publishing_system.editorial.workspace import OPEN, Workspace
from van_article_publishing_system.generation.adapter import document_from_item
from van_article_publishing_system.operations.alerts import (
    CHANNELS, AlertSettings, dispatch_alerts, flag_overdue_reviews, load_alert_settings, recent_alerts,
)
from van_article_publishing_system.operations.metrics import Metrics
from van_article_publishing_system.publishing.draft_upload import (
    DraftReceipt, DraftUploader, TransportError, UploadError,
)
from van_article_publishing_system.publishing.metadata import Metadata, Thumbnail
from van_article_publishing_system.publishing.mock_metadata import DEMO_SECTIONS, MockMetadataMap
from van_article_publishing_system.verification import conversions
from van_article_publishing_system.verification.models import FIELDS
from van_article_publishing_system.web.reviews import (
    NOTE_LABELS, ReviewLog, check_rendered_expressions, checked_report, note_context, parse_selection,
    selection_key, source_key,
)
from van_article_publishing_system.web.pipeline import ROOT, Checked, Excluded, NewsPipeline, ProcessingError

IMAGE_FIELDS = {"url": "이미지 URL", "caption": "설명", "credit": "크레디트", "alt": "대체 문구",
                "source": "이미지 출처 (내부용)", "license_note": "사용 근거 (내부용)"}
ROLES = {"editor": "데모 편집자", "approver": "데모 승인자"}
CMS_MODES = ("ok", "authentication", "no_response")
ALERTS = ROOT / "config" / "alerts.yaml"


class DeskError(Exception):
    """A refusal explained to the user in Korean."""


class Conflict(DeskError):
    """Someone saved a newer version first."""


class StoredMockCms:
    """Local fake CMS that keeps received drafts so people can look at them."""
    def __init__(self, workspace: Workspace):
        self.workspace = workspace
        self.mode = "ok"
        with closing(workspace.connect()) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS mock_cms_drafts (
                idempotency_key TEXT PRIMARY KEY, cms_article_id TEXT NOT NULL,
                received_at TEXT NOT NULL, payload TEXT NOT NULL)""")

    def create_draft(self, payload: dict, *, idempotency_key: str) -> DraftReceipt:
        if payload["status"] != "draft":
            raise TransportError("request", rejected=True)
        if self.mode == "authentication":
            raise TransportError("authentication", rejected=True)
        cms_id = f"MOCK-{idempotency_key[:10]}"
        with closing(self.workspace.connect()) as db, db:
            db.execute("INSERT OR IGNORE INTO mock_cms_drafts VALUES (?, ?, ?, ?)",
                       (idempotency_key, cms_id, utc_now(), json.dumps(payload)))
        if self.mode == "no_response":  # the draft arrived, but the reply was lost
            raise TransportError("response")
        return DraftReceipt(cms_id)

    def drafts(self) -> list[dict]:
        with closing(self.workspace.connect()) as db:
            rows = db.execute("SELECT * FROM mock_cms_drafts ORDER BY received_at DESC").fetchall()
        drafts = []
        for row in rows:
            payload = json.loads(row["payload"])
            # Legacy local receipts included private notes and an unverified URL.
            if "thumbnail_evidence" in payload:
                payload.pop("thumbnail_evidence")
                payload.pop("thumbnail", None)
            drafts.append({**dict(row), "payload": payload})
        return drafts


class EditorDesk:
    def __init__(self, db_path: str | Path, pipeline: NewsPipeline,
                 alerts: AlertSettings | None = None):
        self.pipeline = pipeline
        self.alerts = alerts or load_alert_settings(ALERTS)
        self.ws = Workspace(SQLiteReviewService(db_path), db_path, review_policy=self._review_state)
        self.reviews = ReviewLog(self.ws)
        self.cms = StoredMockCms(self.ws)
        self.uploader = DraftUploader(self.ws, self.cms,
                                      MockMetadataMap(dict(DEMO_SECTIONS), tags=True, thumbnail=True))
        self.metrics = Metrics(self.ws)
        self.notifier = CHANNELS[self.alerts.channel]()
        self.alerts_checked_at: str | None = None
        self.intake_lock = Lock()
        self.last_intake: dict | None = None
        with closing(self.ws.connect()) as db, db:
            db.executescript("""
            CREATE TABLE IF NOT EXISTS source_items (
                article_id TEXT PRIMARY KEY, data TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS source_updates (
                article_id TEXT PRIMARY KEY, data TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS desk_notes (
                article_id TEXT NOT NULL, revision INTEGER NOT NULL, data TEXT NOT NULL,
                PRIMARY KEY(article_id, revision));
            """)

    # --- intake ---

    def run_intake(self) -> dict:
        """Collect once and turn new items into drafts. One bad item never stops the others."""
        if not self.intake_lock.acquire(blocking=False):
            raise DeskError("지금 새 기사를 확인하는 중입니다. 잠시 뒤 목록을 새로 열어 주세요.")
        try:
            self.ws.review.drop_unregistered(self.ws.ids())  # left by a crash during intake
            collected = self.pipeline.collect()
            drafted = failed = excluded = changed = 0
            for item in collected.items:
                try:
                    if self.exists(item.item_id):
                        changed += self._source_changed(item)
                    else:
                        outcome = self._draft(item)
                        drafted += outcome == "drafted"
                        excluded += outcome == "excluded"
                        failed += outcome == "failed"
                except Exception as exc:
                    failed += 1
                    self._processing_failed(item.item_id, exc)
            if collected.error:
                print(f"[수집 오류] {collected.error}")
            self.last_intake = {
                "at": utc_now(), "drafted": drafted, "failed": failed, "excluded": excluded,
                "changed": changed, "known": collected.duplicate, "skipped": collected.skipped, "error": bool(collected.error),
                "failed_sources": collected.failed_sources}
            self._deliver_alerts()
            return self.last_intake
        finally:
            self.intake_lock.release()

    def _draft(self, item: CollectedItem) -> str:
        try:
            draft = self.pipeline.process(item)
        except Excluded as exc:
            self._save_item(item)
            self._save_notes(item.item_id, 0, {"excluded": str(exc)})
            past = self.ws.audit.history(item.item_id)
            if past and past[-1]["event_type"] == "item_excluded":
                return "excluded before"
            self.ws.audit.record(item.item_id, "item_excluded")
            return "excluded"
        except Exception as exc:
            self._save_item(item)
            self._processing_failed(item.item_id, exc)
            return "failed"
        with self.ws.lock:
            self._save_item(item)
            if not all(draft.fields[name].strip() for name in FIELDS):
                self._processing_failed(item.item_id, ProcessingError("incomplete_draft"))
                return "failed"
            notes = dict(draft.notes)
            if hasattr(self.pipeline, "selection_facts"):
                notes["selection_key"] = selection_key(self.pipeline, item)
            self._save_notes(item.item_id, 0, notes)
            self._save_notes(item.item_id, 1, checked_report(item, draft.checked, draft.fields))
            self.ws.submit(Article(item.item_id, *(draft.fields[n] for n in FIELDS)),
                           evidence=draft.checked.evidence)
        return "drafted"

    def _processing_failed(self, item_id: str, exc: Exception):
        code = exc.code if isinstance(exc, ProcessingError) else "unexpected"
        past = self.ws.audit.history(item_id)
        if not past or past[-1]["error_type"] != code:
            self.ws.audit.record(item_id, "processing_failed", outcome="failure",
                                 error_type=code, error_message="Draft was not created")

    # --- source changed after the draft was made ---

    def _source_changed(self, item: CollectedItem) -> bool:
        """An outlet corrected its article: earlier checks and approvals no longer count."""
        with self.ws.lock:
            waiting = self.pending_source(item.item_id)
            old = waiting or self.item(item.item_id)
            is_new = not old or source_key(old) != source_key(item)
            if not is_new and waiting is None:
                return False
            if is_new:
                with closing(self.ws.connect()) as db, db:
                    db.execute("INSERT OR REPLACE INTO source_updates VALUES (?, ?)",
                               (item.item_id, json.dumps(asdict(item))))
                article = self.ws.review.get(item.item_id)
                self.ws.audit.record(item.item_id, "source_changed",
                                     evidence_ref=f"revision:{article.revision}")
            receipt = self.uploader.receipt(item.item_id)
            if receipt and receipt["state"] in ("succeeded", "failed", "uncertain", "reserved"):
                return is_new  # shown to the editor; the text already left or may have left
            self._apply_source(item)
            return True

    def _apply_source(self, item: CollectedItem):
        """Every step leaves the article blocked if the program stops in between."""
        article = self.ws.review.get(item.item_id)
        report = self.notes(article.id, article.revision)
        if report.get("conversion") and (article.status in OPEN or article.status == "approved"):
            # Keep the former version and its grounds together. Never reapply to a new source.
            conversions.validate(document_from_item(self.item(article.id)), article.body, article.revision, report)
            article = self._withdraw_conversions(article, "자동", "editor")
        elif article.status == "approved":
            metadata = self._saved_metadata(article.id, article.revision)
            article = self.ws.review.reopen(article.id, "자동", "원문이 바뀜")
            if metadata:
                self.ws.set_metadata(article.id, article.revision, metadata.for_new_revision(),
                                     actor="자동", role="editor")
        elif article.status in OPEN:
            self.ws.set_evidence(article.id, Evidence(article.revision), actor="자동", role="editor")
        self._save_item(item)
        with closing(self.ws.connect()) as db, db:
            db.execute("DELETE FROM source_updates WHERE article_id=?", (item.item_id,))
        if article.status in OPEN:
            try:
                self.recheck(article.id, article.revision, "editor")
            except DeskError:
                pass  # recorded as a failure; the article stays blocked

    def pending_source(self, article_id: str) -> CollectedItem | None:
        return self._stored_item("source_updates", article_id)

    def item(self, article_id: str) -> CollectedItem | None:
        return self._stored_item("source_items", article_id)

    def _stored_item(self, table: str, article_id: str) -> CollectedItem | None:
        with closing(self.ws.connect()) as db:
            row = db.execute(f"SELECT data FROM {table} WHERE article_id=?", (article_id,)).fetchone()
        return CollectedItem(**json.loads(row[0])) if row else None

    def _save_item(self, item: CollectedItem):
        with closing(self.ws.connect()) as db, db:
            db.execute("INSERT OR REPLACE INTO source_items VALUES (?, ?)",
                       (item.item_id, json.dumps(asdict(item))))

    def _save_notes(self, article_id: str, revision: int, data: dict):
        with closing(self.ws.connect()) as db, db:
            db.execute("INSERT OR REPLACE INTO desk_notes VALUES (?, ?, ?)",
                       (article_id, revision, json.dumps(data)))

    def notes(self, article_id: str, revision: int = 0) -> dict:
        """Display data only: ``revision`` 0 is about the item, others explain that check."""
        with closing(self.ws.connect()) as db:
            row = db.execute("SELECT data FROM desk_notes WHERE article_id=? AND revision=?",
                             (article_id, revision)).fetchone()
        return json.loads(row[0]) if row else {}

    # --- alerts ---

    def _deliver_alerts(self):
        with self.ws.lock:  # two deliveries at once would hand over the same alert twice
            dispatch_alerts(self.ws.audit, self.notifier)

    def check_alerts(self) -> int:
        """Called by the timer in ``__main__``, never by a page."""
        with self.ws.lock:
            flagged = flag_overdue_reviews(self.ws, self.alerts.review_wait_hours)
            self._deliver_alerts()
            self.alerts_checked_at = utc_now()
            return flagged

    def recent_alerts(self) -> tuple[list[dict], int]:
        """Alerts for the operations screen, each with its revision and the article's state now."""
        with self.ws.lock:
            rows, total = recent_alerts(self.ws)
            for row in rows:
                kind, _, number = (row["evidence_ref"] or "").partition(":")
                known = self.exists(row["article_id"])
                row["revision"] = int(number) if known and kind == "revision" and number.isdecimal() else None
                row["state"] = self.view(row["article_id"])["state"] if known else None
            return rows, total

    def evidence_view(self, article_id: str, revision: int) -> dict | None:
        """One version with its check results, also after newer versions exist."""
        with self.ws.lock:
            current = self.ws.review.get(article_id)
            versions = {a.revision: a for h in self.ws.review.history(article_id) for a in (h.before, h.after)}
            article = versions.get(revision, current)
            if article.revision != revision:
                return None
            checks = [c for c in self.ws.checks(article_id) if c["revision"] == revision]
            # A result can be cleared later, for example when the source changed.
            facts = checks[-1]["evidence"].facts if checks else ()
            return {
                "article": article, "current": current.revision, "item": self.item(article_id),
                "metadata": self._saved_metadata(article_id, revision),
                "decisions": [h for h in self.reviews.history(article_id) if h["revision"] == revision],
                "facts": facts, "fact_statuses": tuple(f.effective_status for f in facts),
                "report": self.notes(article_id, revision) if facts else {},
                "checks": [c for c in self.metrics.checks(article_id) if c["revision"] == revision],
                "source_changed": any(x["event_type"] == "source_changed"
                                      for x in self.ws.audit.history(article_id)),
            }

    # --- reading ---

    def exists(self, article_id: str) -> bool:
        return article_id in self.ws.ids()

    def _saved_metadata(self, article_id, revision):
        try:
            return self.ws.metadata(article_id, revision)
        except EditorialError:
            return None  # The review gate separately reports and blocks malformed rows.

    def _review_state(self, article, evidence):
        return self.reviews.state(article, evidence, self.item(article.id), self.notes(article.id),
                                  self.notes(article.id, article.revision), self.pipeline,
                                  self.pending_source(article.id) is not None, self.uploader.mapping)

    def view(self, article_id: str) -> dict:
        with self.ws.lock:
            detail = self.ws.detail(article_id)
            article = detail["article"]
            review = detail["review_state"]
            receipt = self.uploader.receipt(article_id)
            current = receipt if receipt and receipt["revision"] == article.revision else None
            detail.update(
                mapping=self.uploader.mapping,
                item=self.item(article_id), receipt=receipt,
                state=self._state(article, receipt),
                source_changed=self.pending_source(article_id) is not None,
                notes={**self.notes(article_id), "candidate": review.candidate},
                review_token=review.token, report=review.report if detail["sources"] else {},
                waiting_since=self.ws.waiting_since(article_id),
                checks=self.metrics.checks(article_id),
                events=self.ws.audit.history(article_id),
                unresolved=bool(receipt and receipt["state"] in ("failed", "uncertain", "reserved")),
                sent=bool(receipt and receipt["state"] == "succeeded"),
                can_send=article.status == "approved" and (current is None or current["state"] == "released"),
            )
            detail["problems"] = self._problems(detail)
            detail["choices"] = self._choices(article, review, detail["item"])
            if review.current:
                detail["note_context"] = note_context(detail["item"], detail["notes"], self.pipeline)
            if detail["problems"]:
                detail["can_send"] = False
            if review.candidate["decision"] == "excluded" and article.status in OPEN:
                detail["state"] = "excluded"
            return detail

    @staticmethod
    def _choices(article, review, item):
        if not review.current or review.conversion_problem:
            return []
        base = review.report.get("conversion", {}).get("base", article.body)
        try:
            return conversions.choices(document_from_item(item), base, review.report.get("claims", []))
        except conversions.ConversionError:
            return []

    def sources(self) -> list[dict] | None:
        try:
            return self.pipeline.sources()
        except (StorageError, sqlite3.Error, OSError):
            return None  # review must keep working without the collection store

    def related(self, article_id: str) -> list[dict] | None:
        """Suggestions from collection, with our own state where we have that article."""
        try:
            found = self.pipeline.related(article_id)
        except (StorageError, sqlite3.Error, OSError):
            return None
        for other in found:
            other["state"] = (self.view(other["item_id"])["state"]
                              if self.exists(other["item_id"]) else None)
        return found

    @staticmethod
    def _state(article, receipt) -> str:
        if receipt and receipt["state"] == "succeeded":
            return "sent"
        if receipt and receipt["state"] in ("failed", "uncertain", "reserved"):
            return "send_failed"
        return "waiting" if article.status in OPEN else article.status

    @staticmethod
    def _problems(detail) -> list[str]:
        """Every reason this version cannot be approved or sent, in plain words."""
        found = []
        if detail["source_changed"]:
            found.append("초안을 만든 뒤 원문이 바뀌었습니다. ‘새 기사 확인’을 눌러 새 원문과 다시 대조하세요.")
        errors = sum(s == "error" for s in detail["fact_statuses"])
        checks = sum(s == "needs_review" for s in detail["fact_statuses"])
        if errors:
            found.append(f"원문과 다른 문장이 {errors}개 있습니다. 초안을 고치고 저장하세요.")
        if checks:
            found.append(f"자동으로 확인하지 못한 문장이나 항목이 {checks}개 있습니다. 원문 표현에 맞게 고치면 풀릴 수 있습니다.")
        if not detail["sources"]:
            found.append("이 버전은 아직 원문과 대조하지 않았습니다.")
        elif not detail["facts"]:
            found.append("사실 카드가 없습니다.")
        for source in detail["sources"]:
            if not source.complete:
                found.append("원문의 매체 이름, 주소, 게시 시각 가운데 빠진 정보가 있습니다. "
                             "이 화면에서는 채울 수 없으니 수집 담당자에게 알려 주세요.")
        if not found and detail["verification_status"] != "normal":
            found.append("사실 카드와 원문 출처가 연결되지 않았습니다.")
        review = detail["review_state"]
        if review.metadata_problem:
            found.append(review.metadata_problem)
        if review.conversion_problem:
            found.append(review.conversion_problem)
        if not review.current:
            found.append("이 버전의 원문과 대조 기록을 다시 확인하세요.")
        if review.candidate["decision"] != "candidate":
            found.append("기사 선별이 끝나지 않았거나 제외된 기사입니다. 선별 근거를 확인하세요.")
        return found

    def views(self) -> list[dict]:
        with self.ws.lock:
            return [self.view(article_id) for article_id in self.ws.ids()]

    # --- changing ---

    def check_revision(self, article_id: str, revision: int):
        article = self.ws.review.get(article_id)
        if article.revision != revision:
            raise Conflict("그사이 다른 사람이 새 버전을 저장했습니다. 최신 내용을 확인해 주세요.")
        return article

    def has_unsaved(self, article_id: str, fields: dict, category: str, tags: str,
                    image_fields: dict) -> bool:
        article = self.ws.review.get(article_id)
        saved = self._saved_metadata(article_id, article.revision)
        image = saved.thumbnail if saved else None
        return (any(getattr(article, n) != fields[n] for n in FIELDS)
                or category != (saved.category if saved else "")
                or self._tags(tags) != (saved.tags if saved else ())
                or any(image_fields.get(k, "").strip(" ") != getattr(image, k, "") for k in IMAGE_FIELDS))

    @staticmethod
    def _tags(value: str) -> tuple[str, ...]:
        parts = tuple(value.split(",")) if value.strip() else ()
        try:
            return Metadata("-", parts).tags
        except EditorialError:
            raise DeskError("태그는 쉼표로 나누고, 20개까지, 한 개에 80자까지 쓸 수 있습니다.") from None

    @staticmethod
    def _thumbnail(values, saved):
        if values is None:
            return saved  # Existing Python callers edit text without a thumbnail form.
        if saved and not IMAGE_FIELDS.keys() <= values.keys():
            raise DeskError("썸네일 입력란이 누락되었습니다. 최신 화면을 열어 주세요.")
        data = {k: values.get(k, "").strip(" ") for k in IMAGE_FIELDS}
        if not any(data.values()):
            return None
        if not data["source"]:
            raise DeskError("기사 원문과 별도로 썸네일 이미지 출처를 적어 주세요.")
        try:
            image = Thumbnail(**data)
        except EditorialError as exc:
            raise DeskError(str(exc)) from None
        return saved if saved and saved.unconfirmed() == image else image

    def thumbnail_rights(self, article_id, revision, role, token, action):
        with self.ws.lock:
            article = self.check_revision(article_id, revision)
            view = self.view(article_id)
            if token != view["review_token"]:
                raise Conflict("저장된 정보가 바뀌었습니다. 최신 내용을 확인하세요.")
            metadata = view["metadata"]
            image = metadata.thumbnail if metadata else None
            if (role not in ROLES or article.status not in OPEN or view["sent"] or view["unresolved"]
                    or view["source_changed"] or not image or not image.source):
                raise DeskError("검수 중인 기사에서 이미지 출처와 사용 근거를 먼저 저장하세요.")
            if action == "confirm" and not image.confirmed_by:
                image = replace(image, confirmed_by=ROLES[role], confirmed_at=utc_now())
            elif action == "withdraw" and image.confirmed_by:
                image = image.unconfirmed()
            else:
                raise DeskError("썸네일 사용 권리 확인 상태를 확인하세요.")
            self.ws.set_metadata(article_id, revision, replace(metadata, thumbnail=image),
                                 actor=ROLES[role], role=role)

    def save(self, article_id: str, revision: int, role: str, fields: dict, category: str, tags: str,
             token: str | None = None, *, image_fields: dict | None = None):
        with self.ws.lock:
            self.check_revision(article_id, revision)
            before = self.view(article_id)
            if before["sent"]:
                raise DeskError("이미 CMS에 보낸 기사입니다. 보낸 뒤에 고치는 방법은 아직 정해지지 않아 막아 두었습니다.")
            if before["unresolved"]:
                raise DeskError("지난 전달 결과를 먼저 확인해 주세요. 그대로 고치면 같은 기사가 두 번 갈 수 있습니다.")
            if not all(fields[n].strip() for n in FIELDS):
                raise DeskError("제목, 리드, 본문, 요약을 모두 채워 주세요.")
            if role not in ROLES:
                raise DeskError("편집 권한이 필요합니다.")
            if token is not None and token != before["review_token"]:
                raise Conflict("저장된 정보나 대조 근거가 바뀌었습니다. 최신 내용을 확인해 주세요.")
            if category and category not in self.uploader.mapping.sections:
                raise DeskError("목록에 있는 분류를 골라 주세요.")
            tag_values = self._tags(tags)
            old = before["metadata"]
            image = self._thumbnail(image_fields, old.thumbnail if old else None)
            if not category and (old or tag_values or image):
                raise DeskError("분류를 골라야 태그와 썸네일을 저장할 수 있습니다.")
            metadata = Metadata(category, tag_values, image) if category else None
            actor = ROLES[role]
            article = before["article"]
            text_changed = any(getattr(article, n) != fields[n] for n in FIELDS)
            conversion = None
            if not text_changed and article.status not in OPEN:
                if metadata == old:
                    raise DeskError("바뀐 내용이 없습니다.")
                article = self.ws.review.reopen(article_id, actor, "분류·태그·썸네일 변경")
                self.ws.audit.record(article_id, "edited", actor_id=actor, evidence_ref=f"revision:{article.revision}")
                if before["review_state"].current and before["report"].get("conversion"):
                    conversion = {**before["report"]["conversion"], "revision": article.revision}
            else:
                article = self.ws.edit(article_id, actor, role, revision, **fields)
            if metadata:
                if article.revision != revision:
                    metadata = metadata.for_new_revision()
                self.ws.set_metadata(article_id, article.revision, metadata, actor=actor, role=role)
            if article.revision != revision:
                self.recheck(article_id, article.revision, role,
                             conversion=conversion,
                             prior=before["report"] if before["review_state"].current else None)

    def recheck(self, article_id: str, revision: int, role: str, token: str | None = None, *,
                prior: dict | None = None, conversion: dict | None = None):
        """If checking fails, the version keeps no result and stays blocked."""
        with self.ws.lock:
            article = self.check_revision(article_id, revision)
            if token is not None and token != self.view(article_id)["review_token"]:
                raise Conflict("선별 또는 대조 근거가 바뀌었습니다. 최신 내용을 확인하세요.")
            if article.status not in OPEN or role not in ROLES:
                raise DeskError("검수 중인 버전만 다시 대조할 수 있습니다.")
            item = self.item(article_id)
            if item is None:
                raise DeskError("원문이 없어 대조할 수 없습니다.")
            try:
                fields = {n: getattr(article, n) for n in FIELDS}
                if prior is None:
                    review = self._review_state(article, self.ws.evidence(article_id, revision))
                    prior = review.report if review.current else None
                    if prior and not review.conversion_problem:
                        conversion = prior.get("conversion")
                base_fields = {**fields, "body": conversion["base"]} if conversion else fields
                if prior:
                    checked = self.pipeline.verify(item, base_fields, revision, prior=prior)
                else:
                    checked = self.pipeline.verify(item, base_fields, revision)
                if not isinstance(checked, Checked) or checked.evidence.revision != revision:
                    raise ProcessingError("verification")
                if conversion:
                    checked.report["conversion"] = conversion
                    conversions.validate(document_from_item(item), article.body, revision, checked.report)
            except Exception as exc:
                code = exc.code if isinstance(exc, ProcessingError) else "verification"
                self.ws.set_evidence(article_id, Evidence(revision), actor=ROLES[role], role=role)
                self.ws.audit.record(article_id, "processing_failed", outcome="failure", error_type=code,
                                     error_message="Verification did not finish",
                                     evidence_ref=f"revision:{revision}")
                self._deliver_alerts()
                raise DeskError("내용은 저장했지만 원문 대조에 실패했습니다. ‘다시 대조’를 눌러 주세요.") from None
            self._save_notes(article_id, revision, checked_report(item, checked, fields))
            self.ws.set_evidence(article_id, checked.evidence, actor=ROLES[role], role=role)

    def _edit_body(self, article, body, actor, role):
        metadata = self._saved_metadata(article.id, article.revision)
        updated = self.ws.edit(article.id, actor, role, article.revision, body=body)
        if metadata:
            self.ws.set_metadata(article.id, updated.revision, metadata.for_new_revision(), actor=actor, role=role)
        return updated

    def _withdraw_conversions(self, article, actor, role):
        data = self.notes(article.id, article.revision)["conversion"]
        return self._edit_body(article, data["base"], actor, role)

    def convert(self, article_id, revision, role, token, form):
        """Change only an anchored annotation. A new revision always needs fresh review."""
        with self.ws.lock:
            reason = form.get("reason", "")
            article, review, item = self._decision_context(
                article_id, revision, role, token, reason)
            options = self._choices(article, review, item)
            option = next((o for o in options if str(o.start) == form.get("start")), None)
            if not option:
                raise DeskError("현재 본문과 원문에서 같은 수치 구간을 확인하세요.")
            previous = review.report.get("conversion", {"base": article.body, "rows": []})
            rows = [r for r in previous["rows"] if r["start"] != option.start]
            actor = ROLES[role]
            try:
                if form.get("action") == "add" and len(rows) == len(previous["rows"]):
                    keys = {"money": ("rate", "date", "provider", "rounding"),
                            "time": ("purpose",), "unit": ()}[option.kind]
                    inputs = {key: form.get(key, "").strip() for key in keys}
                    result = conversions.calculate(option, inputs)
                    rows.append({"source": asdict(option.source), "start": option.start, "kind": option.kind,
                                 "inputs": inputs, "result": result, "reason": reason.strip(),
                                 "actor": actor, "at": utc_now()})
                elif form.get("action") != "remove" or len(rows) == len(previous["rows"]):
                    raise DeskError("병기할 구간이나 취소할 병기를 다시 선택하세요.")
                body = conversions.render(previous["base"], options, rows)
                check_rendered_expressions(previous["base"], body, self.pipeline.settings)
            except conversions.ConversionError as exc:
                raise DeskError(str(exc)) from None
            updated = self._edit_body(article, body, actor, role)
            conversion = {"base": previous["base"], "rows": rows, "revision": updated.revision}
            self.recheck(article_id, updated.revision, role, prior=review.report,
                         conversion=conversion if rows else None)
            if form["action"] == "remove":
                state = self._review_state(updated, self.ws.evidence(article_id, updated.revision))
                self.reviews.record(updated, state, "remove_conversion", actor, reason, {
                    "previous_revision": revision, "source": asdict(option.source),
                })

    def _decision_context(self, article_id, revision, role, token, reason):
        article = self.check_revision(article_id, revision)
        view = self.view(article_id)
        if token != view["review_token"]:
            raise Conflict("선별 또는 대조 근거가 바뀌었습니다. 최신 내용을 확인하세요.")
        if (role not in ROLES or article.status not in OPEN or view["sent"] or view["unresolved"]
                or view["source_changed"] or not view["review_state"].current):
            raise DeskError("검수 중인 최신 원문과 대조 기록이 필요합니다.")
        if not reason.strip() or len(reason) > 1000:
            raise DeskError("판단 근거와 사유를 1,000자 이내로 적어 주세요.")
        return article, view["review_state"], view["item"]

    def correct_note(self, article_id, revision, role, token, reason, form):
        """Append an editorial correction. No change to claims, checks or confirmations."""
        with self.ws.lock:
            article, state, item = self._decision_context(article_id, revision, role, token, reason)
            context = note_context(item, self.notes(article_id), self.pipeline)
            if not context:
                raise DeskError("최초 생성 때의 원문과 선별 기준이 유지된 로컬 초안만 정정할 수 있습니다.")
            ref, kind, sid = form.get("target"), form.get("kind"), form.get("sentence")
            span = context["sources"].get(sid)
            if (kind not in NOTE_LABELS or not span or not span.valid_for(document_from_item(item))
                    or ref != "new" and ref not in context["notes"]):
                raise DeskError("정정할 메모, 분류와 원문 문장을 선택하세요.")
            self.reviews.record(article, state, "note", ROLES[role], reason, {
                "target": ref, "original": context["notes"].get(ref), "kind": kind,
                "sentence": sid, "span": asdict(span), "source": item.original_url,
                "source_key": source_key(item),
            })

    def select(self, article_id, revision, role, token, reason, form):
        with self.ws.lock:
            article, state, item = self._decision_context(article_id, revision, role, token, reason)
            if form.get("action") not in ("evaluate", "exclude"):
                raise DeskError("선별 방법을 선택하세요.")
            try:
                facts = replace(parse_selection(form), source_type=item.source_type)
            except (ValueError, KeyError):
                raise DeskError("선별 값을 확인하세요. 매체 수와 순위는 양의 정수로 적어 주세요.") from None
            evaluated = self.pipeline.candidate(item, facts)
            result = {"decision": evaluated.decision, "reason": evaluated.reason, "values": asdict(facts)}
            if form["action"] == "exclude":
                result.update(decision="excluded", reason="편집자 제외")
            self.reviews.record(article, state, "selection", ROLES[role], reason, {
                "previous": state.candidate, "result": result, "automatic": evaluated.decision,
                "basis": evaluated.reason, "source": item.original_url, "title": item.title,
            })

    def confirm_warning(self, article_id, revision, role, token, index, problem_index, reason):
        with self.ws.lock:
            article, state, item = self._decision_context(article_id, revision, role, token, reason)
            claims = state.report.get("claims", [])
            if (type(index) is not int or type(problem_index) is not int or not 0 <= index < len(claims)
                    or not 0 <= problem_index < len(claims[index]["problems"])):
                raise DeskError("확인할 문장과 경고를 선택하세요.")
            claim = claims[index]
            problem = claim["problems"][problem_index]
            if problem.get("review_index") != (index, problem_index):
                raise DeskError("원문과 대조해 예외로 처리할 수 있는 경고만 선택하세요.")
            self.reviews.record(article, state, "warning", ROLES[role], reason, {
                "index": index, "problem_index": problem_index, "field": claim["field"],
                "text": claim["text"], "source": item.original_url, "spans": claim["spans"],
                "problem": {k: v for k, v in problem.items() if k != "review_index"},
                "policy": state.report["review_policy"],
            })

    def confirm_translation(self, article_id, revision, role, token, index, reason):
        with self.ws.lock:
            article, state, item = self._decision_context(article_id, revision, role, token, reason)
            claims = state.report.get("claims", [])
            if (type(index) is not int or not 0 <= index < len(claims)
                    or claims[index].get("translation_index") != index or claims[index].get("confirmed")):
                raise DeskError("연결된 원문과 번안 확인 경고만 있는 문장을 선택하세요.")
            claim = claims[index]
            self.reviews.record(article, state, "translation", ROLES[role], reason, {
                "index": index, "field": claim["field"], "text": claim["text"],
                "source": item.original_url, "spans": claim["spans"],
            })

    def reopen(self, article_id, revision, role):
        """An approval predating the policy must be withdrawn before correcting evidence."""
        with self.ws.lock:
            article = self.check_revision(article_id, revision)
            view = self.view(article_id)
            if (article.status != "approved" or role not in ROLES or view["sent"]
                    or view["unresolved"] or view["source_changed"]):
                raise DeskError("이 버전을 다시 검수할 수 없습니다.")
            if (view["review_state"].current and view["report"].get("conversion")
                    and not view["review_state"].conversion_problem):
                article = self._withdraw_conversions(article, ROLES[role], role)
            else:
                article = self.ws.review.reopen(article_id, ROLES[role], "근거 재검수")
            if view["metadata"]:
                self.ws.set_metadata(article_id, article.revision, view["metadata"].for_new_revision(),
                                     actor=ROLES[role], role=role)
            self.recheck(article_id, article.revision, role,
                         prior=view["report"] if view["review_state"].current else None)

    def approve(self, article_id: str, revision: int, role: str, token: str | None = None):
        with self.ws.lock:
            self.check_revision(article_id, revision)
            if role != "approver":
                raise DeskError("승인은 승인자만 할 수 있습니다.")
            view = self.view(article_id)
            if token is not None and token != view["review_token"]:
                raise Conflict("선별 또는 대조 근거가 바뀌었습니다. 최신 내용을 확인하세요.")
            problems = view["problems"]
            if problems:
                raise DeskError("아직 승인할 수 없습니다. " + problems[0])
            self._decide(article_id, revision, role, "approve")
            self.reviews.bind_approval(view["article"], view["review_token"])

    def reject(self, article_id: str, revision: int, role: str, reason: str):
        with self.ws.lock:
            self.check_revision(article_id, revision)
            if role != "approver":
                raise DeskError("반려는 승인자만 할 수 있습니다.")
            if not reason.strip():
                raise DeskError("반려하는 이유를 적어 주세요.")
            self._decide(article_id, revision, role, "reject", reason.strip())

    def _decide(self, article_id, revision, role, decision, reason=None):
        try:
            self.ws.decide(article_id, ROLES[role], role, revision, decision, reason)
        except ReviewError:
            raise DeskError("이미 결정이 끝난 기사입니다. 최신 상태를 확인해 주세요.") from None

    def send(self, article_id: str, revision: int, role: str) -> DraftReceipt:
        with self.ws.lock:
            self.check_revision(article_id, revision)
            if role != "approver":
                raise DeskError("CMS로 보내기는 승인자만 할 수 있습니다.")
            view = self.view(article_id)
            if view["article"].status != "approved":
                raise DeskError("승인된 기사만 보낼 수 있습니다.")
            if view["problems"]:
                raise DeskError("보낼 수 없습니다. " + view["problems"][0])
            if view["unresolved"]:
                raise DeskError("지난 전달 결과를 먼저 확인해 주세요.")
            try:
                return self.uploader.upload(article_id, revision, actor=ROLES[role], role=role)
            except UploadError:
                raise DeskError("모의 CMS로 보내지 못했습니다. 아래에서 원인을 확인해 주세요.") from None
            finally:
                self._deliver_alerts()

    def reconcile(self, article_id: str, revision: int, role: str, found: bool, cms_id: str):
        with self.ws.lock:
            self.check_revision(article_id, revision)
            if role != "approver":
                raise DeskError("전달 결과 확인은 승인자만 할 수 있습니다.")
            receipt = self.uploader.receipt(article_id)
            key = receipt["idempotency_key"] if receipt else None
            ids = {d["cms_article_id"] for d in self.cms.drafts() if d["idempotency_key"] == key}
            if found and cms_id.strip() not in ids:
                raise DeskError("모의 CMS에 그 번호로 들어온 이 기사가 없습니다. ‘모의 CMS’ 화면에서 번호를 확인해 주세요.")
            if not found and ids:
                raise DeskError("모의 CMS에 이 기사가 이미 있습니다. ‘모의 CMS’ 화면에서 번호를 확인해 적어 주세요.")
            try:
                self.uploader.reconcile(article_id, revision, actor=ROLES[role], role=role,
                                        existing=DraftReceipt(cms_id.strip()) if found else None)
            except UploadError:
                raise DeskError("확인할 전달 기록이 없습니다.") from None

    def flag(self, article_id: str, role: str):
        with self.ws.lock:
            ref = f"revision:{self.ws.review.get(article_id).revision}"
            if any(x["event_type"] == "sensitive_flagged" and x["evidence_ref"] == ref
                   for x in self.ws.audit.history(article_id)):
                return  # a second click must not raise a second alert
            self.ws.flag_sensitive(article_id, actor=ROLES[role], role=role)
            self._deliver_alerts()
