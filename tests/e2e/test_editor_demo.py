"""Scripted walk through the running demo over real HTTP on 127.0.0.1."""
import http.client
import re
import threading
from dataclasses import replace
from urllib.parse import urlencode

import pytest

from van_article_publishing_system.web.desk import EditorDesk
from van_article_publishing_system.web.pipeline import CollectedItem, DraftPackage, Pipeline, build_pipeline, literal_check
from van_article_publishing_system.web.server import DemoServer


class Browser:
    def __init__(self, server):
        self.port, self.cookies = server.server_port, {}

    def request(self, method, path, form=None, **headers):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        headers = {k.replace("_", "-"): v for k, v in headers.items()}
        headers.setdefault("Cookie", "; ".join(f"{k}={v}" for k, v in self.cookies.items()))
        if form is not None:
            headers.setdefault("Content-Type", "application/x-www-form-urlencoded")
        c.request(method, path, urlencode(form) if form is not None else None, headers)
        r = c.getresponse()
        self.headers = r.headers
        for value in r.headers.get_all("Set-Cookie") or ():
            name, _, rest = value.partition("=")
            self.cookies[name] = rest.split(";")[0]
        text = r.read().decode()
        c.close()
        return r.status, text

    def get(self, path):
        status, text = self.request("GET", path)
        assert status == 200, path
        return text

    def token(self):
        return re.search(r'name="csrf" value="(\w+)"', self.get("/"))[1]

    def post(self, path, **form):
        return self.request("POST", path, {"csrf": self.token(), **form})

    def role(self, name):
        assert self.post("/role", role=name)[0] == 303


def start(tmp_path, pipeline=None):
    desk = EditorDesk(tmp_path / "demo.sqlite", pipeline or build_pipeline())
    desk.run_intake()
    server = DemoServer(0, desk)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


@pytest.fixture
def server(tmp_path):
    server = start(tmp_path)
    yield server
    server.shutdown()
    server.server_close()


@pytest.fixture
def web(server):
    return Browser(server)


def fields(server, article_id, **changes):
    a = server.desk.ws.review.get(article_id)
    return {"id": a.id, "revision": a.revision, "title": a.title, "lead": a.lead, "body": a.body,
            "summary": a.summary, "category": "예시-사회", "tags": "생활", **changes}


def approve(server, web, article_id="sample-library"):
    assert web.post("/save", **fields(server, article_id))[0] == 303
    web.role("approver")
    assert web.post("/approve", **fields(server, article_id))[0] == 303


def test_item_to_mock_cms_draft(server, web):
    page = web.get("/")
    assert "해오름시립도서관, 1월 4일부터" in page and "실제 로그인이나 권한 확인이 아닙니다" in page
    detail = web.get("/article?id=sample-library")
    assert "퇴근한 뒤에도" in detail and "대조 이상 없음" in detail and "주민 1,240명 중 68%가 찬성" in detail
    approve(server, web)
    assert server.desk.cms.drafts() == []  # approval alone sends nothing
    assert web.post("/send", id="sample-library", revision=1)[0] == 303
    assert web.post("/send", id="sample-library", revision=1)[0] == 303  # same receipt, not a second draft
    drafts = server.desk.cms.drafts()
    assert len(drafts) == 1 and drafts[0]["payload"]["status"] == "draft"
    assert drafts[0]["cms_article_id"] in web.get("/cms")
    assert "모의 CMS에 초안으로 들어감" in web.get("/history")
    metrics = web.get("/metrics")
    assert "연결 안 됨" in metrics and "자료 없음" in metrics
    # Editing after sending is blocked until the CMS team defines how updates work.
    assert web.post("/save", **fields(server, "sample-library", title="새 제목"))[0] == 422


def test_wrong_facts_block_until_fixed(server, web):
    web.role("approver")
    assert web.post("/save", **fields(server, "sample-bus"))[0] == 303
    status, text = web.post("/approve", **fields(server, "sample-bus"))
    assert status == 422 and "아직 승인할 수 없습니다" in text
    # Even if someone approves through the library, the upload gate still holds.
    server.desk.ws.decide("sample-bus", "x", "approver", 1, "approve")
    assert web.post("/send", id="sample-bus", revision=1)[0] == 422
    assert server.desk.cms.drafts() == []
    a = server.desk.ws.review.get("sample-bus")
    fixed = fields(server, "sample-bus", title=a.title.replace("63", "36"), lead=a.lead.replace("63", "36"),
                   body=a.body.replace("경유 버스를 모두 없애겠다", "낡은 경유 버스부터 순서대로 바꾸겠다"))
    assert web.post("/save", **fixed)[0] == 303
    assert web.post("/approve", **fields(server, "sample-bus"))[0] == 303
    assert web.post("/send", id="sample-bus", revision=2)[0] == 303
    assert "36대" in server.desk.cms.drafts()[0]["payload"]["title"]


def test_missing_source_time_and_failed_intake(server, web):
    web.role("approver")
    assert web.post("/save", **fields(server, "sample-festival"))[0] == 303
    status, text = web.post("/approve", **fields(server, "sample-festival"))
    assert status == 422 and "빠진 정보" in text
    assert "원문 본문이 비어 있어" in web.get("/history")
    web.post("/intake")
    assert len(server.desk.ws.audit.failures()) == 1  # not repeated for the same cause


def test_roles_reject_reason_and_unapproved_send(server, web):
    assert web.post("/save", **fields(server, "sample-library"))[0] == 303
    assert web.post("/approve", **fields(server, "sample-library"))[0] == 422
    assert web.post("/send", id="sample-library", revision=1)[0] == 422
    web.role("approver")
    assert web.post("/send", id="sample-library", revision=1)[0] == 422
    assert web.post("/reject", **fields(server, "sample-library"), reason=" ")[0] == 422
    assert web.post("/reject", **fields(server, "sample-library"), reason="다시 취재")[0] == 303
    assert "다시 취재" in web.get("/article?id=sample-library")


def test_unsaved_and_conflicting_edits_are_kept(server, web):
    web.role("approver")
    web.post("/save", **fields(server, "sample-library"))
    status, text = web.post("/approve", **fields(server, "sample-library", lead="저장 안 한 글"))
    assert status == 422 and "저장 안 한 글" in text and "저장하지 않은 수정" in text
    stale = fields(server, "sample-library", lead="늦은 사람의 글")
    web.post("/save", **fields(server, "sample-library", lead="먼저 저장한 글"))
    status, text = web.post("/save", **stale)
    assert status == 409 and "늦은 사람의 글" in text and "먼저 저장한 글" in text


def test_lost_reply_needs_a_person(server, web):
    approve(server, web)
    web.post("/cms-mode", mode="no_response")
    assert web.post("/send", id="sample-library", revision=1)[0] == 422
    web.post("/cms-mode", mode="ok")
    assert web.post("/send", id="sample-library", revision=1)[0] == 422
    assert web.post("/reconcile", id="sample-library", revision=1, found="no")[0] == 422  # it did arrive
    number = server.desk.cms.drafts()[0]["cms_article_id"]
    assert web.post("/reconcile", id="sample-library", revision=1, found="yes", cms_id=number)[0] == 303
    assert len(server.desk.cms.drafts()) == 1


def test_authentication_failure_can_be_retried_after_check(server, web):
    approve(server, web)
    web.post("/cms-mode", mode="authentication")
    assert web.post("/send", id="sample-library", revision=1)[0] == 422
    web.post("/cms-mode", mode="ok")
    assert web.post("/reconcile", id="sample-library", revision=1, found="no")[0] == 303
    assert web.post("/send", id="sample-library", revision=1)[0] == 303
    assert len(server.desk.cms.drafts()) == 1


def test_forged_requests_change_nothing(server, web):
    web.role("approver")
    form = fields(server, "sample-library", title="위조")
    assert web.request("POST", "/save", form)[0] == 403
    good = {**form, "csrf": web.token()}
    assert web.request("POST", "/save", good, Origin="https://evil.invalid")[0] == 403
    assert web.request("POST", "/save", good, Host="evil.invalid")[0] == 403
    assert web.request("POST", "/save", good, Cookie="")[0] == 403
    assert web.request("GET", "/", Host="evil.invalid")[0] == 403
    assert web.request("GET", "/save")[0] == 404
    assert server.desk.ws.review.get("sample-library").revision == 1
    assert server.server_address[0] == "127.0.0.1"


def test_state_survives_restart(server, web, tmp_path):
    approve(server, web)
    again = EditorDesk(tmp_path / "demo.sqlite", build_pipeline())
    assert again.run_intake()[0] == 0
    assert again.view("sample-library")["state"] == "approved"


def test_hostile_text_is_escaped_everywhere(tmp_path):
    bad = '</textarea><script>alert(1)</script>"\'><img src=x onerror=alert(1)>'
    item = CollectedItem('"><script>id', bad, bad, "javascript:alert(1)//" + bad, None, bad, bad)
    draft = {"title": bad, "lead": bad, "body": bad, "summary": bad}
    pipeline = Pipeline(bad, bad, lambda: [item, replace(item, item_id="<script>fail", text="")],
                        lambda i: DraftPackage(**draft, evidence=literal_check(i, draft, 1, ((bad, bad),)))
                        if i.text else 1 / 0,
                        lambda i, f, r: literal_check(i, f, r))
    server = start(tmp_path, pipeline)
    try:
        web = Browser(server)
        from van_article_publishing_system.web.pages import link
        web.role("approver")
        texts = [web.get(p) for p in ("/?tab=all", link(item.item_id), "/history", "/metrics", "/cms")]
        texts.append(web.post("/reject", id=item.item_id, revision=1, **draft, category="", tags="", reason=bad)[1])
        texts += [web.get(link(item.item_id)), web.get("/article?id=%22%3E%3Cscript%3Eid&edit=1")]
        texts.append(web.request("GET", "/article?id=" + "%3Cscript%3Enone")[1])
        for text in texts:
            assert "<script" not in text and "<img" not in text and 'href="javascript' not in text
        assert "script-src" not in web.headers["Content-Security-Policy"]
        assert "default-src 'none'" in web.headers["Content-Security-Policy"]
    finally:
        server.shutdown()
        server.server_close()
