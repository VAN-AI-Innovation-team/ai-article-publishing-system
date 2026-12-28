"""What the editor screen can do, independent of HTTP and HTML."""
from __future__ import annotations

import json
from contextlib import closing
from dataclasses import asdict
from pathlib import Path

from issue11_editorial_review.editorial_review.service import Article, ReviewError
from van_article_publishing_system.editorial.persistent_review import SQLiteReviewService
from van_article_publishing_system.editorial.review_query import EditorialError, utc_now
from van_article_publishing_system.editorial.workspace import Workspace
from van_article_publishing_system.operations.alerts import MockNotifier, dispatch_alerts
from van_article_publishing_system.operations.metrics import Metrics
from van_article_publishing_system.publishing.draft_upload import (
    DraftReceipt, DraftUploader, TransportError, UploadError,
)
from van_article_publishing_system.publishing.metadata import Metadata
from van_article_publishing_system.web.pipeline import FIELDS, CollectedItem, Pipeline, ProcessingError

# Demo placeholders, NOT real CMS sections. The CMS owner must supply the real mapping.
DEMO_SECTIONS = {"예시-사회": 9001, "예시-경제": 9002, "예시-국제": 9003, "예시-문화": 9004}
ROLES = {"editor": "데모 편집자", "approver": "데모 승인자"}
CMS_MODES = ("ok", "authentication", "no_response")
OPEN = ("pending_review", "editing")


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
        return [{**dict(r), "payload": json.loads(r["payload"])} for r in rows]


class EditorDesk:
    def __init__(self, db_path: str | Path, pipeline: Pipeline):
        self.pipeline = pipeline
        self.ws = Workspace(SQLiteReviewService(db_path), db_path)
        self.cms = StoredMockCms(self.ws)
        self.uploader = DraftUploader(self.ws, self.cms, DEMO_SECTIONS)
        self.metrics = Metrics(self.ws)
        self.notifier = MockNotifier()
        with closing(self.ws.connect()) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS source_items (
                article_id TEXT PRIMARY KEY, data TEXT NOT NULL)""")

    # --- intake ---

    def run_intake(self) -> tuple[int, int]:
        """Turn new items into drafts. One bad item never stops the others."""
        added = failed = 0
        with self.ws.lock:
            known = set(self.ws.ids())
            for item in self.pipeline.collect():
                if item.item_id in known:
                    continue
                self._save_item(item)
                try:
                    draft = self.pipeline.process(item)
                    if not all(getattr(draft, name).strip() for name in FIELDS):
                        raise ProcessingError("incomplete_draft")
                    self.ws.submit(Article(item.item_id, *(getattr(draft, n) for n in FIELDS)),
                                   evidence=draft.evidence)
                    added += 1
                except Exception as exc:
                    failed += 1
                    code = exc.code if isinstance(exc, ProcessingError) else "unexpected"
                    past = self.ws.audit.history(item.item_id)
                    if not past or past[-1]["error_type"] != code:
                        self.ws.audit.record(item.item_id, "processing_failed", outcome="failure",
                                             error_type=code, error_message="Draft was not created")
            self._deliver_alerts()
        return added, failed

    def _save_item(self, item: CollectedItem):
        with closing(self.ws.connect()) as db, db:
            db.execute("INSERT OR REPLACE INTO source_items VALUES (?, ?)",
                       (item.item_id, json.dumps(asdict(item))))

    def item(self, article_id: str) -> CollectedItem | None:
        with closing(self.ws.connect()) as db:
            row = db.execute("SELECT data FROM source_items WHERE article_id=?", (article_id,)).fetchone()
        return CollectedItem(**json.loads(row[0])) if row else None

    def _deliver_alerts(self):
        dispatch_alerts(self.ws.audit, self.notifier)

    # --- reading ---

    def exists(self, article_id: str) -> bool:
        return article_id in self.ws.ids()

    def view(self, article_id: str) -> dict:
        with self.ws.lock:
            detail = self.ws.detail(article_id)
            article = detail["article"]
            receipt = self.uploader.receipt(article_id)
            current = receipt if receipt and receipt["revision"] == article.revision else None
            detail.update(
                item=self.item(article_id), receipt=receipt,
                state=self._state(article, receipt),
                problems=self._problems(detail),
                events=self.ws.audit.history(article_id),
                unresolved=bool(receipt and receipt["state"] in ("failed", "uncertain", "reserved")),
                sent=bool(receipt and receipt["state"] == "succeeded"),
                can_send=article.status == "approved" and (current is None or current["state"] == "released"),
            )
            return detail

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
        errors = sum(s == "error" for s in detail["fact_statuses"])
        checks = sum(s == "needs_review" for s in detail["fact_statuses"])
        if errors:
            found.append(f"원문과 맞지 않는 항목이 {errors}건 있습니다. 초안을 고치고 저장하세요.")
        if checks:
            found.append(f"근거가 부족해 확인이 필요한 항목이 {checks}건 있습니다.")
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
        if detail["metadata"] is None:
            found.append("분류를 아직 고르지 않았습니다. 초안에서 분류를 고르고 저장하세요.")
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

    def has_unsaved(self, article_id: str, fields: dict, category: str, tags: str) -> bool:
        article = self.ws.review.get(article_id)
        saved = self.ws.metadata(article_id, article.revision)
        return (any(getattr(article, n) != fields[n] for n in FIELDS)
                or category != (saved.category if saved else "")
                or self._tags(tags) != (saved.tags if saved else ()))

    @staticmethod
    def _tags(value: str) -> tuple[str, ...]:
        parts = tuple(t.strip() for t in value.split(",") if t.strip())
        try:
            return Metadata("-", parts).tags
        except EditorialError:
            raise DeskError("태그는 쉼표로 나누고, 20개까지, 한 개에 80자까지 쓸 수 있습니다.") from None

    def save(self, article_id: str, revision: int, role: str, fields: dict, category: str, tags: str):
        with self.ws.lock:
            self.check_revision(article_id, revision)
            before = self.view(article_id)
            if before["sent"]:
                raise DeskError("이미 CMS에 보낸 기사입니다. 보낸 뒤에 고치는 방법은 아직 정해지지 않아 막아 두었습니다.")
            if before["unresolved"]:
                raise DeskError("지난 전달 결과를 먼저 확인해 주세요. 그대로 고치면 같은 기사가 두 번 갈 수 있습니다.")
            if not all(fields[n].strip() for n in FIELDS):
                raise DeskError("제목, 리드, 본문, 요약을 모두 채워 주세요.")
            if category and category not in DEMO_SECTIONS:
                raise DeskError("목록에 있는 분류를 골라 주세요.")
            tag_values = self._tags(tags)
            if tag_values and not category:
                raise DeskError("태그를 저장하려면 분류도 골라 주세요.")
            text_changed = any(getattr(before["article"], n) != fields[n] for n in FIELDS)
            if not text_changed and before["article"].status not in OPEN:
                raise DeskError("바뀐 내용이 없습니다. 분류나 태그만 바꾸려면 글도 고쳐야 새 버전이 됩니다.")
            old = before["metadata"]
            if old and not category and not text_changed:
                raise DeskError("분류를 비울 수 없습니다. 다른 분류를 골라 주세요.")
            actor = ROLES[role]
            article = self.ws.edit(article_id, actor, role, revision, **fields)
            if category:
                self.ws.set_metadata(article_id, article.revision,
                                     Metadata(category, tag_values, old.thumbnail if old else None),
                                     actor=actor, role=role)
            if text_changed:
                self.recheck(article_id, article.revision, role)

    def recheck(self, article_id: str, revision: int, role: str):
        """If checking fails, the version keeps no result and stays blocked."""
        with self.ws.lock:
            article = self.check_revision(article_id, revision)
            item = self.item(article_id)
            if item is None:
                raise DeskError("원문이 없어 대조할 수 없습니다.")
            try:
                evidence = self.pipeline.verify(item, {n: getattr(article, n) for n in FIELDS}, revision)
            except Exception as exc:
                code = exc.code if isinstance(exc, ProcessingError) else "verification"
                self.ws.audit.record(article_id, "processing_failed", outcome="failure", error_type=code,
                                     error_message="Verification did not finish",
                                     evidence_ref=f"revision:{revision}")
                self._deliver_alerts()
                raise DeskError("내용은 저장했지만 원문 대조에 실패했습니다. ‘다시 대조’를 눌러 주세요.") from None
            self.ws.set_evidence(article_id, evidence, actor=ROLES[role], role=role)

    def approve(self, article_id: str, revision: int, role: str):
        with self.ws.lock:
            self.check_revision(article_id, revision)
            if role != "approver":
                raise DeskError("승인은 승인자만 할 수 있습니다.")
            problems = self.view(article_id)["problems"]
            if problems:
                raise DeskError("아직 승인할 수 없습니다. " + problems[0])
            self._decide(article_id, revision, role, "approve")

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
        self.ws.flag_sensitive(article_id, actor=ROLES[role], role=role)
        self._deliver_alerts()
