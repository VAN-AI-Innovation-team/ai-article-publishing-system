"""Synthetic contracts only. Exercise the HTTP parser and serializer without a socket."""
from contextlib import closing
from dataclasses import replace
from http.client import HTTPConnection
from io import BytesIO
import json
from types import SimpleNamespace

import pytest

from issue11_editorial_review.editorial_review.service import Article
from van_article_publishing_system.editorial.persistent_review import SQLiteReviewService
from van_article_publishing_system.editorial.review_query import Evidence, FactCard, Source
from van_article_publishing_system.editorial.workspace import Workspace
from van_article_publishing_system.publishing import http_draft
from van_article_publishing_system.publishing.draft_contract import ContractError, DraftContract
from van_article_publishing_system.publishing.draft_upload import (
    DraftReceipt, DraftUploader, MockDraftTransport, UploadError,
)
from van_article_publishing_system.publishing.http_draft import HttpDraftUploader
from van_article_publishing_system.publishing.metadata import Metadata, Thumbnail
from van_article_publishing_system.web.desk import EditorDesk, StoredMockCms
from van_article_publishing_system.web.pipeline import build_pipeline

WHO = dict(actor="chief", role="approver")
AT = "2026-01-01T00:00:00+00:00"
URL = "https://fixture.invalid/source?private=1"
IMAGE = Thumbnail("https://fixture.invalid/p.png", "caption", "credit", "alt",
                  "internal license", "private origin", "reviewer", AT)
FIELDS = {"title": "headline", "body": "story", "category": "area", "status": "stage",
          "tags": "labels", "thumbnail.url": "photo", "thumbnail.caption": "caption",
          "thumbnail.credit": "credit", "thumbnail.alt": "alt"}
CONTRACT = DraftContract(
    confirmed_draft_only=True, endpoint="https://fixture.invalid:4443/receive",
    auth_header="Fixture-Auth", key_header="Fixture-Key", timeout=4,
    fields=FIELDS, required=frozenset({"tags"}), categories={"사회": "fixture-area"},
    tag_limits=(2, 6), response_id="ref", response_status="state",
    rejected_statuses=frozenset({401, 422}),
)
SECRET = "synthetic-credential"
OK = b'{"state":"draft","ref":"item-1"}'


@pytest.fixture
def cms(monkeypatch):
    server = SimpleNamespace(requests=[], connections=[], status=201, raw=OK, credentials=[])

    class Socket:
        def __init__(self):
            self.data = bytearray()
            server.requests.append(self.data)

        def sendall(self, data):
            self.data.extend(data)

        def makefile(self, *args):
            if isinstance(server.raw, Exception):
                raise server.raw
            return BytesIO(f"HTTP/1.1 {server.status} Fixture\r\nContent-Length: {len(server.raw)}\r\n"
                           "Content-Type: application/json\r\n\r\n".encode() + server.raw)

        def close(self):
            pass

    class Connection(HTTPConnection):
        def connect(self):
            server.connections.append((self.host, self.port, self.timeout))
            self.sock = Socket()

    def credential():
        server.credentials.append(1)
        return "Fixture " + SECRET

    monkeypatch.setattr(http_draft, "HTTPSConnection", Connection)
    server.credential = credential
    return server


def workspace(path):
    return Workspace(SQLiteReviewService(path), path)


@pytest.fixture
def ws(tmp_path):
    space = workspace(tmp_path / "draft.sqlite")
    space.submit(Article("a", "제목", "omitted lead", "본문\n둘", "omitted summary"),
                 evidence=Evidence(1, (Source("private source", URL, AT),),
                                   (FactCard("claim", URL, "private full text", "normal"),)))
    space.set_metadata("a", 1, Metadata("사회", ("#Tag", "tag"), IMAGE), **WHO)
    return space


def approve(space):
    space.decide("a", "chief", "approver", 1, "approve")


@pytest.mark.parametrize("change", [
    {"confirmed_draft_only": False}, {"confirmed_draft_only": 1},
    {"endpoint": "http://fixture.invalid/in"}, {"endpoint": "https://user:pass@fixture.invalid/in"},
    {"endpoint": "https://fixture.invalid/publish"},
    {"endpoint": "https://fixture.invalid/in?key=bad"}, {"timeout": float("nan")},
    {"auth_header": "Host"}, {"auth_header": "X\r\nAuth"}, {"key_header": "fixture-auth"},
    {"fields": {**FIELDS, "license_note": "note"}}, {"fields": {**FIELDS, "body": "Stage"}},
    {"fields": {**FIELDS, "status": "publish"}}, {"fields": {**FIELDS, "sources": "raw"}},
    {"fields": {**FIELDS, "sources": "refs"}, "source_fields": {"body": "original"}},
    {"fields": {k: v for k, v in FIELDS.items() if k != "thumbnail.credit"}},
    {"required": frozenset({"lead"})}, {"categories": {"사회": True}},
    {"tag_limits": None}, {"response_id": "state"}, {"rejected_statuses": frozenset({500})},
])
def test_unconfirmed_or_invalid_contract_is_inert(change, cms):
    with pytest.raises(ContractError):
        replace(CONTRACT, **change)
    assert not cms.connections


def test_projection_is_independent_and_allowlisted():
    article = dict(status="draft", body="body", title="title", note="private", sources=[URL],
                   origin="auto", sectionId=9003, thumbnail={"license_note": "private"})
    fields = {k: v for k, v in FIELDS.items() if k in ("title", "body", "category", "status")}
    contract = replace(CONTRACT, fields=fields, tag_limits=None, required=frozenset())
    fields["body"] = "mutated"
    assert contract.project(article, Metadata("사회")) == {
        "story": "body", "headline": "title", "area": "fixture-area", "stage": "draft"}
    for meta in (Metadata("사회", ("x",)), Metadata("사회", thumbnail=IMAGE)):
        with pytest.raises(ContractError):
            contract.project(article, meta)
    with pytest.raises(ContractError):
        contract.project({**article, "status": "published"}, Metadata("사회"))


def test_attribution_requires_an_explicit_nested_allowlist():
    contract = replace(CONTRACT, fields={**FIELDS, "sources": "refs"},
                       source_fields={"name": "outlet", "published_at": "published_at"})
    article = dict(status="draft", body="body", title="title", sources=[
        dict(name="synthetic", url=URL, published_at=AT, text="private", memo="private")])
    metadata = Metadata("사회", ("x",))
    assert contract.project(article, metadata)["refs"] == [{"outlet": "synthetic", "published_at": AT}]
    links = replace(contract, source_fields={"url": "link"})
    with pytest.raises(ContractError):
        links.project(article, metadata)
    article["sources"][0]["url"] = "https://fixture.invalid/source"
    assert links.project(article, metadata)["refs"] == [{"link": "https://fixture.invalid/source"}]


@pytest.mark.parametrize("meta", [
    None, Metadata("unmapped", ("tag",)), Metadata("사회"), Metadata("사회", ("too-long",)),
    Metadata("사회", ("1", "2", "3")), Metadata("사회", ("tag",), IMAGE.unconfirmed()),
    Metadata("사회", ("tag",), replace(IMAGE, url=IMAGE.url + "?signed=private")),
])
def test_metadata_preflight_before_reservation_or_credential(ws, cms, meta):
    if meta is None:
        # An older article with no metadata.
        ws.submit(Article("b", "t", "l", "b", "s"), evidence=ws.evidence("a", 1))
        ws.decide("b", "chief", "approver", 1, "approve")
        key = "b"
    else:
        ws.set_metadata("a", 1, meta, **WHO)
        approve(ws)
        key = "a"
    uploader = HttpDraftUploader(ws, CONTRACT, cms.credential)
    with pytest.raises(UploadError):
        uploader.upload(key, 1, **WHO)
    assert uploader.receipt(key) is None and not cms.credentials and not cms.connections


def test_gate_and_exact_http_request_once_across_restart(ws, cms):
    uploader = HttpDraftUploader(ws, CONTRACT, cms.credential)
    with pytest.raises(UploadError):
        uploader.upload("a", 1, **WHO)
    approve(ws)
    for revision, role in ((1, "editor"), (2, "approver"), (True, "approver")):
        with pytest.raises(UploadError):
            uploader.upload("a", revision, actor="chief", role=role)
    for change in (dict(allowed_tags=frozenset({"other"})), dict(categories={"other": 1})):
        with pytest.raises(UploadError):
            HttpDraftUploader(ws, replace(CONTRACT, **change), cms.credential).upload("a", 1, **WHO)
    assert not cms.credentials
    receipt = uploader.upload("a", 1, **WHO)
    assert receipt == DraftReceipt("item-1", simulated=False)
    again = HttpDraftUploader(workspace(ws.db_path), CONTRACT, cms.credential)
    assert again.upload("a", 1, **WHO) == receipt
    assert not hasattr(again, "publish")
    assert cms.connections == [("fixture.invalid", 4443, 4)] and cms.credentials == [1]
    headers, body = cms.requests[0].split(b"\r\n\r\n")
    assert headers.startswith(b"POST /receive HTTP/1.1\r\n")
    assert b"Fixture-Auth: Fixture synthetic-credential" in headers
    assert b"Fixture-Key: " + uploader.receipt("a")["idempotency_key"].encode() in headers
    assert json.loads(body) == {"headline": "제목", "story": "본문\n둘", "area": "fixture-area",
                                "stage": "draft", "labels": ["Tag"], "photo": IMAGE.url,
                                "caption": "caption", "credit": "credit", "alt": "alt"}
    assert SECRET not in str([ws.audit.history("a"), uploader.receipt("a"), uploader])
    with pytest.raises(UploadError):
        DraftUploader(ws, MockDraftTransport(), {"사회": 23}).upload("a", 1, **WHO)


@pytest.mark.parametrize("status,raw,code,state", [
    (401, SECRET.encode(), "authentication", "failed"), (422, SECRET.encode(), "request", "failed"),
    (403, OK, "response", "uncertain"), (307, OK, "response", "uncertain"),
    (409, OK, "response", "uncertain"), (503, OK, "response", "uncertain"),
    (200, b'{"state":"published","ref":"x"}', "response", "uncertain"),
    (200, b'{"state":"published","state":"draft","ref":"x"}', "response", "uncertain"),
    (200, b'{"state":"draft","ref":"synthetic-credential"}', "response", "uncertain"),
    (200, b'{"ref":"item-1"}', "response", "uncertain"), (200, b"{", "response", "uncertain"),
    (200, OK + b" " * 65536, "response", "uncertain"), (200, ConnectionResetError(SECRET), "response", "uncertain"),
])
def test_classified_failure_no_resend_or_leak(ws, cms, status, raw, code, state, capsys):
    approve(ws)
    cms.status, cms.raw = status, raw
    uploader = HttpDraftUploader(ws, CONTRACT, cms.credential)
    with pytest.raises(UploadError, match=code) as failure:
        uploader.upload("a", 1, **WHO)
    with pytest.raises(UploadError, match="reconciliation"):
        uploader.upload("a", 1, **WHO)
    row = uploader.receipt("a")
    assert row["state"] == state and row["error_type"] == code and not row["cms_article_id"]
    assert SECRET not in str([failure.value, row, ws.audit.history("a"), ws.audit.pending_alerts(),
                              capsys.readouterr()])
    assert len(cms.requests) == 1


def test_missing_auth_does_not_connect(ws, cms):
    approve(ws)

    def broken():
        raise RuntimeError(SECRET)

    with pytest.raises(UploadError, match="authentication") as failure:
        HttpDraftUploader(ws, CONTRACT, broken).upload("a", 1, **WHO)
    assert SECRET not in str([failure.value, ws.audit.history("a")])
    assert not cms.connections


def test_prior_external_attempt_blocks_new_revision(ws, cms):
    approve(ws)
    uploader = HttpDraftUploader(ws, CONTRACT, cms.credential)
    cms.raw = TimeoutError()
    with pytest.raises(UploadError):
        uploader.upload("a", 1, **WHO)
    ws.edit("a", "editor", "editor", 1, title="수정")
    ws.set_evidence("a", replace(ws.evidence("a", 1), revision=2), **WHO)
    ws.set_metadata("a", 2, Metadata("사회", ("tag",)), **WHO)
    ws.decide("a", "chief", "approver", 2, "approve")
    with pytest.raises(UploadError, match="Prior revision"):
        uploader.upload("a", 2, **WHO)
    assert len(cms.requests) == 1


def test_legacy_mock_receipt_is_preserved_and_never_reused_as_external(ws, cms):
    approve(ws)
    with closing(ws.connect()) as db, db:
        db.execute("""CREATE TABLE draft_receipts (
            article_id TEXT, revision INTEGER, idempotency_key TEXT UNIQUE, payload_hash TEXT,
            state TEXT, cms_article_id TEXT, simulated INTEGER, attempted_at TEXT,
            finished_at TEXT, error_type TEXT, PRIMARY KEY(article_id,revision))""")
        db.execute("""INSERT INTO draft_receipts VALUES (
            'a',1,'key','digest','succeeded','old',1,'then','then',NULL)""")
    uploader = HttpDraftUploader(ws, CONTRACT, cms.credential)
    assert uploader.receipt("a")["cms_article_id"] == "old"
    with pytest.raises(UploadError):
        uploader.upload("a", 1, **WHO)
    assert not cms.credentials


@pytest.mark.parametrize("found", [True, False])
def test_lost_reply_requires_confirmation_at_original_destination(ws, cms, found):
    approve(ws)
    cms.raw = TimeoutError(SECRET)
    with pytest.raises(UploadError):
        HttpDraftUploader(ws, CONTRACT, cms.credential).upload("a", 1, **WHO)
    again = workspace(ws.db_path)
    uploader = HttpDraftUploader(again, CONTRACT, cms.credential)
    assert uploader.receipt("a")["state"] == "uncertain"
    cms.raw = OK
    with pytest.raises(UploadError):
        uploader.upload("a", 1, **WHO)
    for other in (DraftUploader(again, MockDraftTransport(), {"사회": 99}),
                  HttpDraftUploader(again, replace(CONTRACT, endpoint="https://other.invalid/in"),
                                    cms.credential)):
        with pytest.raises(UploadError):
            other.reconcile("a", 1, existing=None, **WHO)
    with pytest.raises(UploadError):
        uploader.reconcile("a", 1, existing=DraftReceipt("mock"), **WHO)
    existing = DraftReceipt("found", simulated=False) if found else None
    uploader.reconcile("a", 1, existing=existing, **WHO)
    if found:
        assert uploader.upload("a", 1, **WHO) == existing and len(cms.requests) == 1
    else:
        changed = replace(CONTRACT, categories={"사회": 28})
        with pytest.raises(UploadError):
            HttpDraftUploader(again, changed, cms.credential).upload("a", 1, **WHO)
        assert uploader.upload("a", 1, **WHO).cms_article_id == "item-1"
        assert len(cms.requests) == 2 and cms.requests[0] == cms.requests[1]


@pytest.mark.parametrize("stale", [False, True])
def test_desk_default_and_approval_binding(tmp_path, cms, stale):
    desk = EditorDesk(tmp_path / "desk.sqlite", build_pipeline(tmp_path))
    assert isinstance(desk.cms, StoredMockCms)
    desk.run_intake()  # bundled, fictional outlets
    article = next(v["article"] for v in desk.views() if v["article"].title.startswith("해오름시립도서관,"))
    key = article.id
    fields = {name: getattr(article, name) for name in ("title", "lead", "body", "summary")}
    desk.save(key, 1, "editor", fields, "사회", "생활")
    desk.select(key, 1, "editor", desk.view(key)["review_token"], "private selection reason",
                dict(action="evaluate", mentions_korea="yes", simultaneous_media_count="1",
                     is_core_media="no", is_advertising="no"))
    desk.approve(key, 1, "approver")
    assert not cms.credentials and not desk.cms.drafts()
    uploader = HttpDraftUploader(desk.ws, CONTRACT, cms.credential)
    if stale:
        with closing(desk.ws.connect()) as db, db:
            db.execute("UPDATE conversion_approvals SET token='stale' WHERE article_id=?", (key,))
        with pytest.raises(UploadError):
            uploader.upload(key, 1, **WHO)
        assert not cms.credentials
    else:
        assert uploader.upload(key, 1, **WHO).cms_article_id == "item-1"
        assert b"private selection reason" not in cms.requests[0]
        assert not desk.cms.drafts()
