"""Scripted walk through the running demo over real HTTP on 127.0.0.1."""
import http.client
import json
import re
import shutil
import threading
import time
from contextlib import closing
from dataclasses import replace
from urllib.parse import urlencode

import pytest

from van_article_publishing_system.collection.handoff import CollectedItem
from van_article_publishing_system.publishing.draft_upload import UploadError
from van_article_publishing_system.web import pipeline as chain
from van_article_publishing_system.web.desk import EditorDesk
from van_article_publishing_system.web.pipeline import Checked, Collected, DraftPackage, build_pipeline
from van_article_publishing_system.web.server import DemoServer

LIBRARY, BUS, FESTIVAL = "해오름시립도서관, 겨울방학부터", "물결교통", "달빛마을"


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


def serve(desk):
    server = DemoServer(0, desk)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def stop(server):
    server.shutdown()
    server.server_close()


def open_desk(tmp_path):
    return EditorDesk(tmp_path / "news-demo.sqlite", build_pipeline(tmp_path))


@pytest.fixture
def site(tmp_path, monkeypatch):
    """A private copy of the demo outlets, so a test can change what they publish."""
    demo = tmp_path / "examples" / "editor_demo"
    shutil.copytree(chain.DEMO, demo)
    monkeypatch.setattr(chain, "DEMO", demo)
    return demo / "site"


@pytest.fixture
def server(tmp_path, site):
    desk = open_desk(tmp_path)
    desk.run_intake()
    server = serve(desk)
    yield server
    stop(server)


@pytest.fixture
def web(server):
    return Browser(server)


def find(desk, title):
    return next(v["article"].id for v in desk.views() if v["article"].title.startswith(title))


def collect_again(desk):
    """Skip the one-second poll interval of the demo outlets."""
    import sqlite3
    with sqlite3.connect(desk.pipeline.config.database) as db:
        db.execute("UPDATE source_state SET last_checked_at='2020-01-01T00:00:00.000000+00:00'")
    db.close()
    return desk.run_intake()


def fields(server, article_id, **changes):
    a = server.desk.ws.review.get(article_id)
    return {"id": a.id, "revision": a.revision, "review_token": server.desk.view(article_id)["review_token"],
            "title": a.title, "lead": a.lead, "body": a.body,
            "summary": a.summary, "category": "사회", "tags": "생활", **changes}


def select_article(server, web, article_id, **changes):
    v = server.desk.view(article_id)
    data = {"id": article_id, "revision": v["article"].revision, "review_token": v["review_token"],
            "action": "evaluate", "mentions_korea": "yes", "simultaneous_media_count": "1",
            "is_core_media": "no", "is_advertising": "no", "reason": "원문에서 국내 사업 확인"}
    return web.post("/selection", **{**data, **changes})


def approve(server, web, article_id):
    assert web.post("/save", **fields(server, article_id))[0] == 303
    assert select_article(server, web, article_id)[0] == 303
    web.role("approver")
    assert web.post("/approve", **fields(server, article_id))[0] == 303


def send(server, web, article_id):
    return web.post("/send", id=article_id, revision=server.desk.ws.review.get(article_id).revision)[0]


# --- the real chain -------------------------------------------------------------


def test_clean_article_reaches_the_mock_cms(server, web):
    key = find(server.desk, LIBRARY)
    page = web.get("/")
    assert LIBRARY in page and "실제 로그인이나 권한 확인이 아닙니다" in page and "AI가 연결되어 있지 않아" in page
    detail = web.get(f"/article?id={key}")
    assert "지금은 평일 저녁 7시에 문을 닫는다." in detail and "대조 이상 없음" in detail
    assert "아직 모르는 정보" in detail  # the candidate rules never guess
    approve(server, web, key)
    assert server.desk.cms.drafts() == []  # approval alone sends nothing
    assert send(server, web, key) == 303
    assert send(server, web, key) == 303  # same receipt, not a second draft
    drafts = server.desk.cms.drafts()
    assert len(drafts) == 1 and drafts[0]["payload"]["status"] == "draft"
    assert drafts[0]["payload"]["sources"][0]["name"] == "가상 해오름시청"
    assert drafts[0]["cms_article_id"] in web.get("/cms")
    assert "모의 CMS에 초안으로 들어감" in web.get("/history")
    assert "연결 안 됨" in web.get("/metrics") and "자료 없음" in web.get("/metrics")
    assert web.post("/save", **fields(server, key, title="새 제목"))[0] == 422


IMAGE_FORM = {
    "thumbnail_url": "https://image.invalid/library", "thumbnail_caption": "도서관 <야경>",
    "thumbnail_credit": "가상 사진부", "thumbnail_alt": "열람실 창문",
    "thumbnail_source": "내부 사진 자료실", "thumbnail_license_note": "합성 허가서 <메모>",
}


def test_image_review_reapproval_restart_and_retry(server, web, tmp_path):
    desk = server.desk
    key = find(desk, LIBRARY)
    path = f"/article?id={key}"
    html = web.get(path)
    assert "분류 누락" in html and "미확정" in html and "썸네일 없음" in html
    for name in IMAGE_FORM:
        assert f'name="{name}"' in html
    stale = fields(server, key, **IMAGE_FORM)
    assert web.post("/save", **stale, thumbnail_confirmed_by="forged")[0] == 303
    assert web.post("/save", **stale)[0] == 409
    assert select_article(server, web, key)[0] == 303
    web.role("approver")
    data = fields(server, key, **IMAGE_FORM)
    html = web.get(path)
    assert "사용 권리 미확인" in html and "합성 허가서 &lt;메모&gt;" in html and "<img" not in html
    assert web.post("/approve", **data)[0] == 422
    assert web.request("POST", "/thumbnail-rights", {**data, "action": "confirm"})[0] == 403
    assert web.post("/thumbnail-rights", **{**data, "thumbnail_alt": "미저장"}, action="confirm")[0] == 422
    assert web.post("/thumbnail-rights", **data, action="confirm")[0] == 303
    assert web.post("/approve", **data)[0] == 409
    data = fields(server, key, **IMAGE_FORM)
    assert web.post("/approve", **{**data, "thumbnail_license_note": "미저장"})[0] == 422
    assert web.post("/approve", **data)[0] == 303
    assert "데모 승인자" in web.get(path) and "권리 확인 취소" not in web.get(path)
    assert web.post("/thumbnail-rights", **data, action="withdraw")[0] == 422

    changed = {**IMAGE_FORM, "thumbnail_alt": "가상 도서관 창문", "category": "경제",
               "tags": "#지역, NEWS, news, 지역"}
    assert web.post("/save", **fields(server, key, **changed))[0] == 303
    v = desk.view(key)
    assert v["article"].revision == 2 and v["article"].approved_revision is None
    assert v["metadata"].tags == ("지역", "NEWS") and not v["metadata"].thumbnail.confirmed_by
    assert "열람실 창문" in web.get(f"/evidence?id={key}&revision=1")
    assert web.post("/send", id=key, revision=1)[0] == 409
    assert send(server, web, key) == 422
    assert select_article(server, web, key)[0] == 303
    assert web.post("/approve", **fields(server, key, **changed))[0] == 422
    assert web.post("/thumbnail-rights", **fields(server, key, **changed), action="confirm")[0] == 303
    assert web.post("/approve", **fields(server, key, **changed))[0] == 303

    server.desk = open_desk(tmp_path)
    assert server.desk.view(key)["can_send"]
    assert web.post("/cms-mode", mode="no_response")[0] == 303
    assert send(server, web, key) == 422
    server.desk = open_desk(tmp_path)
    assert send(server, web, key) == 422
    assert web.post("/save", **fields(server, key, **changed))[0] == 422
    draft, = server.desk.cms.drafts()
    assert web.post("/reconcile", id=key, revision=2, found="yes", cms_id=draft["cms_article_id"])[0] == 303
    assert send(server, web, key) == 303 and len(server.desk.cms.drafts()) == 1
    payload = draft["payload"]
    assert payload["tags"] == ["지역", "NEWS"] and payload["sectionId"] == 9001
    assert payload["sources"][0]["name"] == "가상 해오름시청"
    assert payload["thumbnail"] == {k: changed["thumbnail_" + k] for k in ("url", "caption", "credit", "alt")}
    cms = web.get("/cms")
    assert "도서관 &lt;야경&gt;" in cms and "가상 도서관 창문" in cms and "<img" not in cms
    for private in ("내부 사진 자료실", "합성 허가서", "confirmed_by", "license_note", "thumbnail_evidence"):
        assert private not in str(payload) and private not in cms


def test_invalid_or_changed_image_never_inherits_confirmation(server, web):
    desk, key = server.desk, find(server.desk, LIBRARY)
    for bad in ({"category": "없는 분류"}, {"tags": "하나,,둘"}, {"thumbnail_url": "data:,bad"},
                {"thumbnail_source": ""}, {"thumbnail_license_note": ""}, {"thumbnail_alt": "  "}):
        data = fields(server, key, **{**IMAGE_FORM, **bad})
        status, page = web.post("/save", **data)
        assert status == 422 and "도서관 &lt;야경&gt;" in page
        assert desk.view(key)["metadata"] is None
    assert web.post("/save", **fields(server, key, **IMAGE_FORM))[0] == 303
    for action in ("confirm", "withdraw", "confirm"):
        assert web.post("/thumbnail-rights", **fields(server, key, **IMAGE_FORM), action=action)[0] == 303
        assert bool(desk.view(key)["metadata"].thumbnail.confirmed_by) == (action == "confirm")
    assert web.post("/save", **fields(server, key))[0] == 422  # incomplete form cannot silently remove it
    changed = {**IMAGE_FORM, "thumbnail_url": "https://image.invalid/other"}
    assert web.post("/save", **fields(server, key, **changed))[0] == 303
    assert not desk.view(key)["metadata"].thumbnail.confirmed_by
    assert web.post("/save", **fields(server, key, **dict.fromkeys(IMAGE_FORM, "")))[0] == 303
    assert not desk.view(key)["metadata"].thumbnail
    approve(server, web, key)
    assert send(server, web, key) == 303
    assert "thumbnail" not in desk.cms.drafts()[0]["payload"]


def test_saved_metadata_and_mapping_are_bound_to_approval(server, web):
    desk, key = server.desk, find(server.desk, LIBRARY)
    approve(server, web, key)
    original = desk.uploader.mapping
    for mapping in (replace(original, tags=False), replace(original, sections={"사회": 100}),
                    replace(original, sections={})):
        desk.uploader.mapping = mapping
        assert not desk.view(key)["can_send"]
        with pytest.raises(UploadError):
            desk.uploader.upload(key, 1, actor="chief", role="approver")
    desk.uploader.mapping = original
    old_image = {k.removeprefix("thumbnail_"): v for k, v in IMAGE_FORM.items() if k != "thumbnail_source"}
    for data in ({"category": "경제", "tags": ["생활"]}, {"category": "사회", "tags": ["지역"]},
                 {"category": "사회", "tags": "broken"}, {"category": "사회", "thumbnail": old_image}):
        with closing(desk.ws.connect()) as db, db:
            db.execute("UPDATE editorial_metadata SET data=? WHERE article_id=?", (json.dumps(data), key))
        assert send(server, web, key) == 422
        with pytest.raises(UploadError):
            desk.uploader.upload(key, 1, actor="chief", role="approver")
    assert "사용 권리 미확인" in web.get(f"/article?id={key}")
    assert not desk.cms.drafts() and desk.uploader.receipt(key) is None


def test_legacy_receipt_stays_recorded_without_showing_image_evidence(server, web, tmp_path):
    desk, key = server.desk, find(server.desk, LIBRARY)
    approve(server, web, key)
    assert send(server, web, key) == 303
    original, = desk.cms.drafts()
    legacy = {**original["payload"], "thumbnail": IMAGE_FORM["thumbnail_url"],
              "thumbnail_evidence": {"license_note": "예전 내부 기록"}}
    with closing(desk.ws.connect()) as db, db:
        db.execute("UPDATE mock_cms_drafts SET payload=?", (json.dumps(legacy),))
        db.execute("UPDATE conversion_approvals SET token='legacy'")
    server.desk = open_desk(tmp_path)
    assert server.desk.view(key)["state"] == "sent"
    assert send(server, web, key) == 422
    assert server.desk.cms.drafts() == [original]
    html = web.get("/cms")
    assert original["cms_article_id"] in html and "예전 내부 기록" not in html
    with closing(server.desk.ws.connect()) as db:
        assert json.loads(db.execute("SELECT payload FROM mock_cms_drafts").fetchone()[0]) == legacy


def test_selective_conversions_from_the_review_page_to_draft(server, web):
    desk = server.desk
    key = find(desk, "해오름시립도서관 겨울방학부터 밤")
    path = f"/article?id={key}"
    original = fields(server, key)["body"]
    assert "약 " not in original
    assert web.post("/save", **fields(server, key))[0] == 303
    assert select_article(server, web, key)[0] == 303

    def form_for(text):
        html = web.get(path)
        forms = re.findall(r'<form method="post" action="/conversion">(.*?)</form>', html, re.S)
        hidden = [dict(re.findall(r'type="hidden" name="(\w+)" value="([^"]*)"', f)) for f in forms]
        return next(f for f in hidden if f["start"] == str(original.index(text)))

    money = form_for("25.50 USD")
    data = {"reason": "내부 검수 기록", "provider": "합성 <자료>", "date": "2026-12-28", "rounding": "1"}
    assert web.request("POST", "/conversion", {**money, **data, "csrf": "wrong"})[0] == 403
    status, page = web.post("/conversion", **money, **data)
    assert status == 422 and "원화 환율" in page
    assert web.post("/conversion", **money, **data, rate="3", result="1234567")[0] == 303
    assert web.post("/conversion", **money, **data, rate="4")[0] == 409
    html = web.get(path)
    assert "25.50 USD(약 77원)" in html and "합성 &lt;자료&gt;" in html and "1234567" not in html
    assert "편집 환산" in web.get(f"/evidence?id={key}&revision=2")
    clock = form_for("18:30")
    assert web.post("/conversion", **clock, reason="불명확")[0] == 422
    assert web.post("/conversion", **clock, purpose="마감", reason="접수 마감")[0] == 303
    unit = form_for("1.20~2.50마일")
    assert web.post("/conversion", **unit, reason="독자가 코스 길이를 비교")[0] == 303
    current = fields(server, key)
    assert current["revision"] == 4
    assert web.post("/recheck", **current)[0] == 303
    web.role("approver")
    assert web.post("/approve", **fields(server, key))[0] == 422  # selection needs a fresh review
    assert select_article(server, web, key)[0] == 303
    assert send(server, web, key) == 422
    assert web.post("/approve", **fields(server, key))[0] == 303
    assert send(server, web, key) == 303
    payload = desk.cms.drafts()[0]["payload"]
    assert payload["body"] == current["body"] and payload["status"] == "draft"
    assert "1.20~2.50마일(약 1.93~4.02km)" in payload["body"]
    assert "18:30(한국시간 2027년 2월 11일 08:30)" in payload["body"]
    assert "내부 검수 기록" not in str(payload) and "합성" not in str(payload)


def test_altered_figure_and_name_block_until_fixed(server, web):
    key = find(server.desk, BUS)
    page = web.get(f"/article?id={key}")
    assert "원문에 없는 인명입니다: 김누리" in page and "초안: 63대" in page
    assert "원문에서 비슷한 부분: 김나루" in page and "일부러 틀리게 바꾼 초안" in page
    web.role("approver")
    assert web.post("/save", **fields(server, key))[0] == 303
    status, text = web.post("/approve", **fields(server, key))
    assert status == 422 and "아직 승인할 수 없습니다" in text
    # Even if someone approves through the library, the upload gate still holds.
    server.desk.ws.review.decide(key, "x", "approver", 1, "approve")
    assert send(server, web, key) == 422 and server.desk.cms.drafts() == []

    def repair(only_number=False):
        text = {n: getattr(server.desk.ws.review.get(key), n).replace("63대", "36대")
                for n in ("title", "lead", "body", "summary")}
        return text if only_number else {n: t.replace("김누리", "김나루") for n, t in text.items()}
    assert web.post("/save", **fields(server, key, **repair(only_number=True)))[0] == 303
    assert web.post("/approve", **fields(server, key))[0] == 422  # the name is still wrong
    assert web.post("/save", **fields(server, key, **repair()))[0] == 303
    assert web.post("/approve", **fields(server, key))[0] == 303
    assert send(server, web, key) == 303
    assert "36대" in server.desk.cms.drafts()[0]["payload"]["title"]


def test_collecting_again_makes_no_duplicates(server, web):
    desk = server.desk
    before = desk.ws.ids()
    assert desk.last_intake["known"] == 1  # the bus item is listed twice in one feed
    again = collect_again(desk)
    assert again["drafted"] == 0 and again["known"] >= 8
    assert web.post("/intake")[0] == 303
    assert desk.ws.ids() == before
    titles = [v["article"].title for v in desk.views()]
    assert sum(t.startswith(BUS) for t in titles) == 1
    assert f"이미 받은 기사 {desk.last_intake['known']}건" in web.get("/")


def test_same_story_and_follow_up_are_only_suggested(server, web):
    desk = server.desk
    key, other = find(desk, LIBRARY), find(desk, "해오름시립도서관 겨울방학부터 밤")
    page = web.get(f"/article?id={key}")
    assert "같은 사안일 수 있음" in page and other in page and "사람이 판단하세요" in page
    assert "후속 보도일 수 있음" in web.get(f"/article?id={other}")
    follow_up = find(desk, "해오름시립도서관 겨울방학 밤 10시 개방 첫날")
    assert "먼저 나온 관련 보도일 수 있음" in web.get(f"/article?id={follow_up}")
    approve(server, web, key)  # a suggestion never blocks or merges anything
    assert "승인됨" in web.get(f"/article?id={other}")


def test_failed_source_exclusion_and_missing_text(server, web):
    desk = server.desk
    assert desk.last_intake["failed_sources"] == ("가상 장애 매체",)
    page = web.get("/history")
    assert "가상 장애 매체" in page and "피드나 목록 주소가 없습니다" in page
    assert "원문 전문을 받지 못해" in page and "별빛항 새 등대 완공" in page
    assert "기사 후보에서 제외" in page and "가상 음료 한정 판매 안내" in page
    assert not any("음료" in v["article"].title for v in desk.views())
    collect_again(desk)
    assert len(desk.ws.audit.failures()) == 1  # not repeated for the same cause
    web.role("approver")
    key = find(desk, FESTIVAL)
    assert web.post("/save", **fields(server, key))[0] == 303
    status, text = web.post("/approve", **fields(server, key))
    assert status == 422 and "빠진 정보" in text


def test_foreign_text_is_blocked_until_translated_and_confirmed(server, web):
    web.role("approver")
    key = find(server.desk, "Fictional island")
    web.post("/save", **fields(server, key))
    assert web.post("/approve", **fields(server, key))[0] == 422


def test_edit_after_approval_removes_it_and_checks_again(server, web):
    desk, key = server.desk, find(server.desk, LIBRARY)
    approve(server, web, key)
    body = desk.ws.review.get(key).body
    wrong = fields(server, key, body=body.replace("1240명", "2140명"))
    assert web.post("/save", **wrong)[0] == 303
    view = desk.view(key)
    assert view["article"].status == "editing" and view["article"].approved_revision is None
    assert view["verification_status"] == "error"
    assert send(server, web, key) == 422 and web.post("/approve", **fields(server, key))[0] == 422
    assert web.post("/save", **fields(server, key, body=body))[0] == 303
    assert desk.view(key)["verification_status"] == "normal"
    assert send(server, web, key) == 422  # a new approval is needed
    assert web.post("/approve", **fields(server, key))[0] == 422
    assert select_article(server, web, key)[0] == 303
    assert web.post("/approve", **fields(server, key))[0] == 303
    assert send(server, web, key) == 303


def correct_source(site):
    page = site / "city.test" / "press" / "library.html"
    page.write_text(page.read_text(encoding="utf-8").replace("68%", "58%"), encoding="utf-8")
    index = site / "city.test" / "press" / "index.html"  # a changed title makes collection read the page again
    index.write_text(index.read_text(encoding="utf-8").replace("밤 10시까지 연다", "밤 10시까지 연다(정정)"),
                     encoding="utf-8")


def test_source_correction_withdraws_approval(server, web, site):
    desk, key = server.desk, find(server.desk, LIBRARY)
    approve(server, web, key)
    correct_source(site)
    assert collect_again(desk)["changed"] == 1
    view = desk.view(key)
    assert view["article"].status == "editing" and view["verification_status"] == "error"
    assert view["metadata"].category == "사회"
    assert send(server, web, key) == 422 and desk.cms.drafts() == []
    assert "원문이 바뀌어 다시 대조 필요" in web.get(f"/article?id={key}")


def test_source_correction_after_sending_or_unclear_result(server, web, site):
    desk, key = server.desk, find(server.desk, LIBRARY)
    approve(server, web, key)
    web.post("/cms-mode", mode="authentication")
    assert send(server, web, key) == 422
    web.post("/cms-mode", mode="ok")
    correct_source(site)
    collect_again(desk)
    assert web.post("/reconcile", id=key, revision=1, found="no")[0] == 303
    assert send(server, web, key) == 422 and desk.cms.drafts() == []  # old approval must not be used
    collect_again(desk)
    assert desk.view(key)["article"].status == "editing" and not desk.view(key)["source_changed"]


# --- failures and restarts ---------------------------------------------------------


class BrokenProvider:
    name = "broken"

    def __init__(self, output):
        self.output = output

    def generate(self, request):
        if isinstance(self.output, Exception):
            raise self.output
        return self.output


@pytest.mark.parametrize("output", [RuntimeError("secret-key"), "not json", "{}", '{"title": "문자열"}'])
def test_failed_or_malformed_ai_result_keeps_the_item_for_later(tmp_path, site, output):
    desk = open_desk(tmp_path)
    good, desk.pipeline.provider = desk.pipeline.provider, BrokenProvider(output)
    assert desk.run_intake()["drafted"] == 0
    assert desk.ws.ids() == ()
    assert "generation_failed" in {f["error_type"] for f in desk.ws.audit.failures()}
    assert "secret-key" not in str(desk.ws.audit.failures())
    desk.pipeline.provider = good
    assert collect_again(desk)["drafted"] == 6


@pytest.mark.parametrize("foreign", [True, False], ids=["adaptation", "release"])
def test_local_model_failure_retry_restart_and_review(tmp_path, monkeypatch, foreign):
    model = "fixture:small"
    pipeline = build_pipeline(tmp_path, ollama_model=model)
    desk = EditorDesk(tmp_path / "news-demo.sqlite", pipeline)
    item = CollectedItem("local", "fixture", "합성", "http://wire.test/bus", "2026-01-01T09:00:00+09:00",
                         "Library opening" if foreign else "버스 36대 도입",
                         "The library opened today. The city opened the library today." if foreign
                         else "버스 36대를 도입한다. 버스 36대를 도입한다.", True,
                         source_type="foreign_media" if foreign else "domestic_press_release")
    pipeline.collect = lambda: Collected((item,))
    texts = (["도서관 개관", "도서관이 오늘 문을 열었다.", "시가 오늘 도서관을 개방했다.", "오늘 도서관이 문을 열었다."]
             if foreign else [item.title, *["버스 36대를 도입한다."] * 3])
    output = {k: [{"text": text, "sources": [source]}]
              for k, text, source in zip(chain.FIELDS, texts, ["t0", "s1", "s2", "s1"])}
    output["review"] = {"unverified": ["내부 <확인>"], "notation_exceptions": ["약칭 제외"]}
    calls = []

    def respond(path, **params):
        if path == "/api/show":
            return {"details": {"format": "gguf"}, "model_info": {"general.architecture": "fixture"}}
        calls.append(params)
        return {"model": model, "done": True, "done_reason": "stop",
                "message": {"role": "assistant", "content": json.dumps(output)}}

    monkeypatch.setattr(pipeline.provider, "_post", respond)
    output["body"][0]["sources"] = []
    assert desk.run_intake()["failed"] == 1
    assert not desk.ws.ids() and not desk.cms.drafts()
    failed = pipeline.results.latest(item.item_id)
    assert not failed["claims"] and failed["status"] != "normal"
    server = serve(desk)
    try:
        web = Browser(server)
        assert "초안을 만들지 못했습니다" in web.get("/history")
        output["body"][0]["sources"] = ["s2"]
        assert web.post("/intake")[0] == 303
        assert "최초 초안 · 로컬 AI · Ollama fixture:small" in web.get("/")
        assert len(calls) == 2
        system, user = calls[-1]["messages"]
        assert ("원 매체" if foreign else "발표 기관") in system["content"]
        assert json.loads(user["content"])["source_sentences"][0]["text"] == item.title
    finally:
        stop(server)

    # Restart offline. Never relabel the original or infer a new span for an unchanged claim.
    desk = open_desk(tmp_path)
    desk.pipeline.collect = lambda: Collected((item,))
    assert desk.run_intake()["drafted"] == 0
    saved = desk.pipeline.results.latest("local")
    assert saved["provider"] == "ollama:fixture:small" and saved["review"] == output["review"]
    assert all(c["spans"] for c in saved["claims"])
    assert list(saved["article"].values()) == texts
    assert desk.view("local")["state"] == "waiting"
    server = serve(desk)
    try:
        web = Browser(server)
        page = web.get("/article?id=local")
        assert "최초 초안 · 로컬 AI · Ollama fixture:small" in page
        assert "일부러 틀리게" not in page and "내부 &lt;확인&gt;" in page and "약칭 제외" in page
        assert "대조한 원문" in page and "사실 카드" in page
        assert web.post("/recheck", **fields(server, "local"))[0] == 303
        assert desk.view("local")["report"]["claims"][2]["spans"] == saved["claims"][2]["spans"]
        assert web.post("/save", **fields(server, "local"))[0] == 303
        assert select_article(server, web, "local")[0] == 303
        if foreign:
            web.role("approver")
            assert web.post("/approve", **fields(server, "local"))[0] == 422
            web.role("editor")
            for i in range(4):
                assert web.post("/translation", id="local", revision=1, index=i, reason="합성 원문 확인",
                                review_token=desk.view("local")["review_token"])[0] == 303
        web.role("approver")
        assert send(server, web, "local") == 422
        assert web.post("/approve", **fields(server, "local"))[0] == 303
        assert not desk.cms.drafts()
        assert send(server, web, "local") == 303
        payload = desk.cms.drafts()[0]["payload"]
        assert payload["status"] == "draft" and payload["body"] == texts[2]
        assert all(note not in str(payload) for note in ("내부", "약칭 제외", "fixture:small"))
    finally:
        stop(server)


def test_guide_request_and_edited_evidence_through_desk(tmp_path, monkeypatch):
    model = "fixture:small"
    pipeline = build_pipeline(tmp_path, ollama_model=model,
                              references_path=chain.DEMO / "style_references.yaml")
    desk = EditorDesk(tmp_path / "news-demo.sqlite", pipeline)
    release = CollectedItem("release", "fixture", "합성", "http://wire.test/bus", "2026-01-01T09:00:00+09:00",
                            "가상 지역 반도체 공장 수출 실적과 올해 연간 매출 증가율 비교 결과 발표",
                            "수출은 5% 증가했다. 매출은 3% 늘었다.", True, source_type="domestic_press_release")
    wire = replace(release, item_id="wire", source_type="foreign_media", title="Treaty summit",
                   original_url="http://wire.test/summit",
                   body_text="The plant can make 5,000 boxes a day. Talks start at 13:20 London time.")
    pipeline.collect = lambda: Collected((release, wire))
    calls = []

    def respond(path, **params):
        if path == "/api/show":
            return {"details": {"format": "gguf"}, "model_info": {"general.architecture": "fixture"}}
        system, user = params["messages"]
        data = json.loads(user["content"])
        calls.append((system["content"], data))
        texts = ([release.title, "수출은 5% 증가했다.", "매출은 3% 늘었다.", "수출은 5% 증가했다."]
                 if data["category"] == "economy" else
                 ["조약 정상회담", "공장은 하루 5천상자를 생산할 수 있다.",
                  "공장(plant)은 하루 5천상자를 생산한다.", "런던 13:20에 회담을 시작한다."])
        output = {k: [{"text": text, "sources": [sid]}]
                  for k, text, sid in zip(chain.FIELDS, texts, ["t0", "s1", "s2", "s1"])}
        if data["category"] == "international":
            output["body"][0]["sources"] = ["s1"]
            output["summary"][0]["sources"] = ["s2"]
            output["body"].append(output["summary"][0])
        output["review"] = {"unverified": ["내부 합성 검수"], "notation_exceptions": []}
        return {"model": model, "done": True, "done_reason": "stop",
                "message": {"role": "assistant", "content": json.dumps(output)}}

    monkeypatch.setattr(pipeline.provider, "_post", respond)
    assert desk.run_intake()["drafted"] == 2
    server = serve(desk)
    try:
        web = Browser(server)
        for system, data in calls:
            economy = data["category"] == "economy"
            ref, = data["style_references"]
            assert (ref["id"], ref["weight"]) == (("R9", 70) if economy else ("R8", 60))
            assert ref["note"] not in system and "미승인 합성" not in str(data)
            assert ref["note"] not in str(data["source_sentences"] + data["facts"])
            key = "release" if economy else "wire"
            page = web.get("/article?id=" + key)
            assert f'{ref["id"]} {ref["weight"]}%' in page and "내부 합성 검수" in page
            assert ref["note"] not in page + str(pipeline.results.latest(key))
            for term in ("발표 기관", "퍼센트포인트", "35자"):
                assert (term in system) == (term in page) == economy
            for term in ("번안에서도", "국제기구별", "40자"):
                assert (term in system) == (term in page) == (not economy)

        page = web.get("/article?id=release")
        assert f"제목 {len(release.title)}/35자 초과" in page
        assert web.post("/recheck", **fields(server, "release"))[0] == 303
        assert "/35자 초과" in web.get("/article?id=release")
        assert web.post("/save", **fields(server, "release", title="수출은 5% 증가했다."))[0] == 303
        page = web.get("/article?id=release")
        assert "/35자 초과" not in page and "/35자" in page
        assert len(calls) == 2
        # Rechecking an edited translation must not discard its untouched neighbour's citation.
        report = desk.view("wire")["report"]
        assert "capacity_as_output" in {p["code"] for p in report["claims"][2]["problems"]}
        body = "공장(plant)은 하루 5천상자를 생산할 수 있다.\n런던 13:20에 회담을 시작한다."
        assert web.post("/save", **fields(server, "wire", body=body))[0] == 303
        current = desk.view("wire")["report"]["claims"]
        assert current[3]["spans"] == report["claims"][3]["spans"]
        assert all([p["code"] for p in c["problems"]] == ["cross_language"] for c in current)
        web.role("approver")
        assert send(server, web, "release") == 422 and not desk.cms.drafts()
        assert web.post("/approve", **fields(server, "release"))[0] == 303
        assert send(server, web, "release") == 303
        payload = desk.cms.drafts()[0]["payload"]
        assert payload["title"] == "수출은 5% 증가했다." and payload["status"] == "draft"
        assert payload["sectionId"] == 9003  # distinct from the source-based economy guide
        assert not any(term in str(payload) for term in ("내부 합성", "증감 수치 뒤에", "R9", "guidance"))
        assert len(calls) == 2
    finally:
        stop(server)


def test_model_note_corrections_use_stored_sources_without_clearing_warnings(tmp_path, monkeypatch):
    pipeline = build_pipeline(tmp_path, ollama_model="fixture:small")
    item = CollectedItem("notes", "fixture", "합성", "http://wire.test/bus", "2026-10-05T11:00:00+09:00",
                         "가상 전시", "전시 일정은 미정이다. 작가의 한글 표기는 확인되지 않았다.", True,
                         source_type="domestic_press_release")
    pipeline.collect = lambda: Collected((item,))
    raw = {"unverified": ["한글 표기 미확인", "s99 근거 오류", "s2"], "notation_exceptions": []}
    output = {field: [{"text": "전시 일정은 미정이다.", "sources": ["s1"]}] for field in chain.FIELDS}
    output["lead"][0]["text"] = "전시는 2026-10-05에 개막했다."
    monkeypatch.setattr(pipeline.provider, "generate", lambda req: json.dumps({**output, "review": raw}))
    desk = EditorDesk(tmp_path / "news-demo.sqlite", pipeline)
    assert desk.run_intake()["drafted"] == 1
    original = desk.view("notes")
    saved = pipeline.results.latest("notes")
    assert original["verification_status"] == "error"
    server = serve(desk)
    try:
        web = Browser(server)
        detail = web.get("/article?id=notes")
        assert "분류 재확인" in detail and "표기 예외 후보 · 연결된 모델 메모 없음" in detail
        assert "근거 번호 누락 또는 불일치 · s99" in detail and "모델이 지목한 미확인 사항 근거 · s2" in detail
        assert "내용·분류 재확인 · s2" in detail
        assert "s1 · 전시 일정은 미정이다." in detail and "s2 · 작가의 한글 표기는" in detail
        data = dict(id="notes", revision=1, review_token=original["review_token"], sentence="s2",
                    kind="notation_exceptions", target="unverified:0", reason="표기 예외로 분리 <내부>")
        for bad in ({"sentence": "unknown"}, {"kind": "approve"}, {"target": "unverified:7"}, {"reason": " "}):
            assert web.post("/review-note", **{**data, **bad})[0] == 422
        assert web.post("/review-note", **data, span="신뢰하지 않는 값")[0] == 303
        assert web.post("/review-note", **data)[0] == 409
        data.update(review_token=desk.view("notes")["review_token"], sentence="s1", kind="unverified",
                    target="new", reason="일정 확인 전 보류")
        assert web.post("/review-note", **data)[0] == 303
    finally:
        stop(server)
    desk = open_desk(tmp_path)
    current = desk.view("notes")
    history = current["review_state"].history
    assert history[0]["data"]["original"] == ["unverified", "한글 표기 미확인"]
    assert history[0]["data"]["span"]["text"] == "작가의 한글 표기는 확인되지 않았다."
    assert history[1]["data"]["kind"] == "unverified" and not history[1]["data"]["original"]
    assert desk.pipeline.results.latest("notes") == saved and current["notes"]["generation"]["review"] == raw
    assert current["report"] == original["report"] and current["verification_status"] == "error"
    server = serve(desk)
    try:
        web = Browser(server)
        detail = web.get("/article?id=notes")
        assert "표기 예외로 분리 &lt;내부&gt;" in detail and "일정 확인 전 보류" in detail
        assert "신뢰하지 않는 값" not in detail
        web.role("approver")
        assert web.post("/approve", **fields(server, "notes"))[0] == 422
        assert send(server, web, "notes") == 422 and not desk.cms.drafts()
        desk._source_changed(replace(item, body_text="새 발표 내용이다."))
        assert 'action="/review-note"' not in web.get("/article?id=notes")
        data.update(review_token=desk.view("notes")["review_token"])
        assert web.post("/review-note", **data)[0] == 422
    finally:
        stop(server)


def test_restart_in_the_middle_of_everything(tmp_path, site, monkeypatch):
    desk = open_desk(tmp_path)
    # 1. Stops while registering a draft: the review record exists, the intake record does not.
    real_add, calls = desk.ws.review.add, []

    def crash_after_add(article):
        real_add(article)
        calls.append(article.id)
        if len(calls) == 3:
            raise KeyboardInterrupt
    monkeypatch.setattr(desk.ws.review, "add", crash_after_add)
    with pytest.raises(KeyboardInterrupt):
        desk.run_intake()
    desk = open_desk(tmp_path)
    assert len(desk.ws.ids()) == 2
    collect_again(desk)
    assert len(desk.ws.ids()) == 6
    # 2. Stops after an edit is saved but before it is checked.
    key = find(desk, LIBRARY)
    desk.ws.edit(key, "e", "editor", 1, title="확인되지 않은 새 제목")
    desk = open_desk(tmp_path)
    assert desk.view(key)["verification_status"] == "needs_review" and desk.view(key)["problems"]
    # 3. Stops while sending: nobody knows whether the CMS received it.
    other = find(desk, "해오름시립도서관 겨울방학부터 밤")
    article = desk.ws.review.get(other)
    desk.save(other, 1, "approver", {n: getattr(article, n) for n in ("title", "lead", "body", "summary")}, "사회", "")
    desk.select(other, 1, "editor", desk.view(other)["review_token"], "국내 소식 확인",
                dict(action="evaluate", mentions_korea="yes", simultaneous_media_count="1",
                     is_core_media="no", is_advertising="no"))
    desk.approve(other, 1, "approver")

    def crash(payload, *, idempotency_key):
        raise KeyboardInterrupt
    monkeypatch.setattr(desk.cms, "create_draft", crash)
    with pytest.raises(KeyboardInterrupt):
        desk.send(other, 1, "approver")
    desk = open_desk(tmp_path)
    assert desk.view(other)["state"] == "send_failed" and desk.cms.drafts() == []
    with pytest.raises(Exception, match="지난 전달 결과"):
        desk.send(other, 1, "approver")
    server = serve(desk)
    try:
        web = Browser(server)
        assert "전달 확인 필요" in web.get("/?tab=all") and web.get(f"/article?id={other}")
    finally:
        stop(server)


def test_checker_crash_leaves_the_edit_saved_but_blocked(server, web, monkeypatch):
    desk, key = server.desk, find(server.desk, LIBRARY)

    def crash(*args):
        raise RuntimeError
    monkeypatch.setattr(desk.pipeline, "verify", crash)
    status, text = web.post("/save", **fields(server, key, lead="고친 리드"))
    assert status == 422 and "고친 리드" in text
    assert desk.ws.review.get(key).lead == "고친 리드"
    web.role("approver")
    assert web.post("/approve", **fields(server, key))[0] == 422


def test_unreadable_collection_store_keeps_existing_drafts(server, web):
    desk = server.desk
    desk.pipeline.config.database.write_bytes(b"not a database" * 100)
    assert desk.run_intake()["error"]
    assert len(desk.ws.ids()) == 6
    assert "수집을 끝내지 못했습니다" in web.get("/")
    assert web.get("/article?id=" + find(desk, LIBRARY)) and web.get("/history")


# --- editor actions ------------------------------------------------------------------


def test_roles_reject_reason_and_unapproved_send(server, web):
    key = find(server.desk, LIBRARY)
    assert web.post("/save", **fields(server, key))[0] == 303
    assert web.post("/approve", **fields(server, key))[0] == 422
    assert send(server, web, key) == 422
    web.role("approver")
    assert send(server, web, key) == 422
    assert web.post("/reject", **fields(server, key), reason=" ")[0] == 422
    assert web.post("/reject", **fields(server, key), reason="다시 취재")[0] == 303
    assert "다시 취재" in web.get(f"/article?id={key}")


def test_unsaved_and_conflicting_edits_are_kept(server, web):
    key = find(server.desk, LIBRARY)
    web.role("approver")
    web.post("/save", **fields(server, key))
    status, text = web.post("/approve", **fields(server, key, lead="저장 안 한 글"))
    assert status == 422 and "저장 안 한 글" in text and "저장하지 않은 수정" in text
    stale = fields(server, key, lead="늦은 사람의 글")
    web.post("/save", **fields(server, key, lead="먼저 저장한 글"))
    status, text = web.post("/save", **stale)
    assert status == 409 and "늦은 사람의 글" in text and "먼저 저장한 글" in text


def test_lost_reply_needs_a_person(server, web):
    key = find(server.desk, LIBRARY)
    approve(server, web, key)
    web.post("/cms-mode", mode="no_response")
    assert send(server, web, key) == 422
    web.post("/cms-mode", mode="ok")
    assert send(server, web, key) == 422
    assert web.post("/reconcile", id=key, revision=1, found="no")[0] == 422  # it did arrive
    number = server.desk.cms.drafts()[0]["cms_article_id"]
    assert web.post("/reconcile", id=key, revision=1, found="yes", cms_id=number)[0] == 303
    assert len(server.desk.cms.drafts()) == 1


def test_authentication_failure_can_be_retried_after_check(server, web):
    key = find(server.desk, LIBRARY)
    approve(server, web, key)
    web.post("/cms-mode", mode="authentication")
    assert send(server, web, key) == 422
    web.post("/cms-mode", mode="ok")
    assert web.post("/reconcile", id=key, revision=1, found="no")[0] == 303
    assert send(server, web, key) == 303
    assert len(server.desk.cms.drafts()) == 1


# --- alerts and metrics ---------------------------------------------------------------------


def test_program_itself_raises_the_long_wait_alert_once(tmp_path, site, monkeypatch, capsys):
    """Starts the real ``main``: only its timer may raise the alert, not page loads."""
    from van_article_publishing_system.web import __main__ as program, desk as desk_module
    settings = tmp_path / "alerts.yaml"
    settings.write_text("confirmed: false\nchannel: mock\nreview_wait_hours: 0.0000001\ncheck_every_minutes: 0.001\n",
                        encoding="utf-8")
    monkeypatch.setattr(desk_module, "ALERTS", settings)
    ready, finish, found = threading.Event(), threading.Event(), {}

    class Watched(DemoServer):
        def serve_forever(self, *args):
            found["server"] = self
            threading.Thread(target=super().serve_forever, daemon=True).start()
            ready.set()
            finish.wait(30)
            self.shutdown()
    monkeypatch.setattr("van_article_publishing_system.web.server.DemoServer", Watched)
    run = threading.Thread(target=program.main, args=(["--data", str(tmp_path), "--no-open", "--port", "0"],))
    run.start()
    try:
        assert ready.wait(30)
        desk = found["server"].desk

        def overdue():
            return [x for x in desk.ws.audit.recent(500) if x["event_type"] == "review_overdue"]
        deadline = time.monotonic() + 10
        while len(overdue()) < 6 and time.monotonic() < deadline:
            time.sleep(.05)
        checked = desk.alerts_checked_at
        while desk.alerts_checked_at == checked and time.monotonic() < deadline:
            time.sleep(.05)  # a second round must add nothing
        web = Browser(found["server"])
        page = [web.get("/history") for _ in range(3)][-1]
        assert len(overdue()) == 6 == len({x["article_id"] for x in overdue()})
        assert desk.ws.audit.pending_alerts() == [] and "검수 대기 시간 초과" in page
        assert "예시값" in page and "모의 알림" in page
    finally:
        finish.set()
        run.join(10)
    assert not any(t.name == "alert-watcher" for t in threading.enumerate())
    assert LIBRARY not in capsys.readouterr().out


def test_page_loads_never_raise_alerts(server, web):
    server.desk.alerts = replace(server.desk.alerts, review_wait_hours=1e-9)
    for path in ("/", "/history", "/metrics", f"/article?id={find(server.desk, BUS)}"):
        web.get(path)
    assert not any(x["event_type"] == "review_overdue" for x in server.desk.ws.audit.recent(500))
    assert server.desk.check_alerts() == 6 and server.desk.check_alerts() == 0


def test_unusable_alert_settings_stop_the_program_before_any_reset(tmp_path, monkeypatch, capsys):
    from van_article_publishing_system.web import __main__ as program, desk as desk_module
    monkeypatch.setattr(desk_module, "ALERTS", tmp_path / "missing.yaml")
    kept = tmp_path / "news-demo.sqlite"
    kept.write_bytes(b"x")
    assert program.main(["--data", str(tmp_path), "--no-open", "--reset"]) == 1
    assert kept.exists() and "missing.yaml" in capsys.readouterr().out


def test_sensitive_alert_leads_to_the_flagged_version(server, web, capsys):
    desk, key = server.desk, find(server.desk, BUS)
    old = desk.ws.review.get(key)
    assert web.post("/flag", id=key)[0] == 303 and web.post("/flag", id=key)[0] == 303
    fixed = {n: getattr(old, n).replace("63대", "36대").replace("김누리", "김나루")
             for n in ("title", "lead", "body", "summary")}
    assert web.post("/save", **fields(server, key, **fixed))[0] == 303
    page = web.get("/history")
    target = f"/evidence?id={key}&amp;revision=1"
    assert page.count(target) == 1 and "민감 사안으로 표시" in page  # one alert for two clicks
    shown = web.get(target.replace("&amp;", "&"))
    assert "김누리" in shown and "원문에 없는 인명입니다" in shown and "지금은 버전 2입니다" in shown
    assert "버전 1의 검증 근거" in shown and "김나루" in shown  # wrong text beside its source
    for bad in ("0", "3", "x", "9" * 5000, "%C2%B2"):
        assert web.request("GET", f"/evidence?id={key}&revision={bad}")[0] == 404
    assert web.request("GET", "/evidence?id=none&revision=1")[0] == 404
    stored = str(desk.ws.audit.recent(500)) + str(desk.notifier.delivered) + capsys.readouterr().out
    assert all(x not in stored for x in ("김누리", "김나루", "물결교통", "36대"))


def test_fixed_errors_stay_in_the_metrics_after_restart(server, web, tmp_path):
    desk, key = server.desk, find(server.desk, BUS)
    wrong = desk.metrics.article(key)["errors_remaining"]
    assert wrong > 0
    old = desk.ws.review.get(key)
    fixed = {n: getattr(old, n).replace("63대", "36대").replace("김누리", "김나루")
             for n in ("title", "lead", "body", "summary")}
    assert web.post("/save", **fields(server, key, **fixed))[0] == 303
    again = open_desk(tmp_path)
    row = again.metrics.article(key)
    assert (row["errors_found"], row["errors_fixed"], row["errors_remaining"]) == (wrong, wrong, 0)
    page = web.get("/metrics")
    assert f"{wrong} · {wrong} · 0" in page and "1건 / 6건" in page
    assert page.count("연결 안 됨") == 2 and page.count("자료 없음</td>") == 6
    article = web.get(f"/article?id={key}")
    assert f"원문과 다른 문장이 {wrong}개 줄었습니다" in article and "김누리" in article


# --- security ---------------------------------------------------------------------------


def test_forged_requests_change_nothing(server, web):
    key = find(server.desk, LIBRARY)
    web.role("approver")
    form = fields(server, key, title="위조")
    assert web.request("POST", "/save", form)[0] == 403
    good = {**form, "csrf": web.token()}
    assert web.request("POST", "/save", good, Origin="https://evil.invalid")[0] == 403
    assert web.request("POST", "/save", good, Host="evil.invalid")[0] == 403
    assert web.request("POST", "/save", good, Cookie="")[0] == 403
    assert web.request("GET", "/", Host="evil.invalid")[0] == 403
    assert web.request("GET", "/save")[0] == 404
    assert server.desk.ws.review.get(key).revision == 1
    assert server.server_address[0] == "127.0.0.1"


BAD = '</textarea><script>alert(1)</script>"\'><img src=x onerror=alert(1)>'


def assert_safe(web, texts):
    for text in texts:
        assert "<script" not in text and "<img" not in text and 'href="javascript' not in text
    assert "default-src 'none'" in web.headers["Content-Security-Policy"]
    assert "script-src" not in web.headers["Content-Security-Policy"]


def test_script_in_a_collected_feed_is_harmless(tmp_path, site):
    """Through the real chain: escaped markup in a feed's title and body."""
    from xml.sax.saxutils import escape
    feed = site / "wire.test" / "rss.xml"
    shown = escape(escape(BAD))  # survives RSS decoding and tag stripping as visible text
    feed.write_text(feed.read_text(encoding="utf-8")
                    .replace("물결교통, 전기버스", f"{shown} 물결교통, 전기버스")
                    .replace("새 버스는", f"{escape(shown)} 새 버스는"), encoding="utf-8")
    desk = open_desk(tmp_path)
    desk.run_intake()
    key = next(v["article"].id for v in desk.views() if BUS in v["article"].title)
    assert "<script>" in desk.view(key)["item"].title  # the attack text really is stored
    server = serve(desk)
    try:
        web = Browser(server)
        web.role("approver")
        server.desk.save(key, 1, "approver", {**{n: BAD for n in ("title", "lead", "body", "summary")}}, "사회", "")
        texts = [web.get(p) for p in ("/?tab=all", f"/article?id={key}", "/history", "/metrics", "/cms")]
        assert_safe(web, texts)
        assert desk.view(key)["problems"]
    finally:
        stop(server)


def test_hostile_values_everywhere_are_escaped(tmp_path):
    """Every text the pipeline can hand over is hostile, including labels and reasons."""
    item = CollectedItem('"><script>id', BAD, BAD, "javascript:alert(1)//" + BAD, None, BAD, BAD, True)
    draft = {n: BAD for n in ("title", "lead", "body", "summary")}

    class Hostile:
        label = notice = BAD

        def collect(self):
            return Collected((item, CollectedItem("<script>fail", "s", BAD, BAD, None, BAD, BAD)),
                             failed_sources=(BAD,))

        def process(self, i):
            if i.item_id != item.item_id:
                raise chain.ProcessingError("unexpected")
            facts = [{"kind": BAD, "text": BAD, "sentence": BAD}]
            return DraftPackage(draft, self.verify(i, draft, 1), {
                "facts": facts, "candidate": {"decision": BAD, "reason": BAD},
                "category": {"label": BAD, "reason": BAD}, "unconfirmed": [BAD]})

        def verify(self, i, fields, revision):
            from van_article_publishing_system.editorial.review_query import Evidence, FactCard, Source
            problem = {"severity": "error", "message": BAD, "draft": BAD, "evidence": BAD, "suggestion": BAD}
            return Checked(Evidence(revision, (Source(BAD, BAD, None),), (FactCard(BAD, BAD, BAD, "error"),)),
                           {"general": [problem], "claims": [
                               {"field": "body", "text": BAD, "status": s, "sources": [BAD], "copied": False,
                                "problems": [problem]} for s in ("error", "normal")]})

        def related(self, item_id):
            return [{"kind": "same", "item_id": BAD, "title": BAD, "source_name": BAD,
                     "published_at": BAD, "shared_words": [BAD]}]

        def sources(self):
            return [{"name": BAD, "last_status": "failed", "last_error_type": BAD, "consecutive_failures": BAD}]

    desk = EditorDesk(tmp_path / "x.sqlite", Hostile())
    desk.run_intake()
    server = serve(desk)
    try:
        from van_article_publishing_system.web.pages import evidence_link, link
        desk.flag(item.item_id, "editor")
        web = Browser(server)
        web.role("approver")
        texts = [web.get(p) for p in ("/?tab=all", link(item.item_id), evidence_link(item.item_id, 1), "/history", "/metrics", "/cms")]
        texts.append(web.post("/reject", id=item.item_id, revision=1, **draft, category="", tags="", reason=BAD)[1])
        texts += [web.get(link(item.item_id)), web.get(link(item.item_id) + "&edit=1")]
        texts.append(web.request("GET", "/article?id=" + "%3Cscript%3Enone")[1])
        assert_safe(web, texts)
    finally:
        stop(server)


def test_review_forms_use_current_evidence_and_never_expose_notes(server, web):
    desk = server.desk
    key = find(desk, "Fictional island")
    translated = fields(server, key, title="가상 섬, 해조류(seaweed) 포장재로 활용",
                        lead="가상 섬 노베일(Norvale)이 해조류로 식품 포장재를 만드는 시범 설비를 가동했다고 밝혔다.",
                        body="이 공장(plant)은 상자를 생산하고 직원을 고용한다.",
                        summary="해조류(seaweed)로 식품 포장재를 만든다.")
    assert web.post("/save", **translated)[0] == 303
    detail = web.get(f"/article?id={key}")
    assert 'action="/selection"' in detail and detail.count('action="/translation"') == 4
    assert select_article(server, web, key, reason=" ")[0] == 422
    assert select_article(server, web, key, is_advertising="yes")[0] == 303
    assert "기사화·제외 규칙 간 충돌" in web.get(f"/article?id={key}")
    assert select_article(server, web, key, action="exclude", reason="광고 여부 재확인")[0] == 303
    assert key in web.get("/?tab=excluded")
    assert select_article(server, web, key, mentions_korea="no", simultaneous_media_count="2",
                          reason="가상 지역지 두 곳과 원문 확인")[0] == 303
    reason = "시범 운영 여부 대조 <검수 메모>"
    stale = fields(server, key)
    for index in range(4):
        page = web.get(f"/article?id={key}")
        form = re.findall(r'<form method="post" action="/translation">(.*?)</form>', page, re.S)[0]
        data = dict(re.findall(r'name="(\w+)" value="([^"]*)"', form))
        assert int(data["index"]) == index
        assert web.post("/translation", **data, reason=" ")[0] == 422
        assert web.post("/translation", **data, reason=reason)[0] == 303
        assert web.post("/translation", **data, reason=reason)[0] == 409
    assert "편집자 번안 확인" in web.get(f"/article?id={key}")
    assert "&lt;검수 메모&gt;" in web.get(f"/evidence?id={key}&revision=2")
    assert send(server, web, key) == 422
    web.role("approver")
    assert web.post("/approve", **stale)[0] == 409
    assert web.post("/approve", **fields(server, key))[0] == 303
    assert select_article(server, web, key)[0] == 422
    assert send(server, web, key) == 303
    assert web.post("/reopen", id=key, revision=2)[0] == 422
    payload = desk.cms.drafts()[0]["payload"]
    assert payload["status"] == "draft" and payload["body"] == translated["body"]
    assert "검수 메모" not in str(payload) and "가상 지역지" not in str(payload)


def test_old_approved_draft_needs_new_review_before_sending(tmp_path, site):
    """Pre-policy desk data had display notes, no span codes or review decisions."""
    import sqlite3
    from dataclasses import asdict
    from issue11_editorial_review.editorial_review.service import Article
    from van_article_publishing_system.editorial.persistent_review import SQLiteReviewService
    from van_article_publishing_system.editorial.workspace import Workspace
    from van_article_publishing_system.publishing.metadata import Metadata
    from van_article_publishing_system.verification.models import FIELDS

    path = tmp_path / "news-demo.sqlite"
    ws = Workspace(SQLiteReviewService(path), path)
    pipeline = build_pipeline(tmp_path)
    item = next(i for i in pipeline.collect().items if i.title.startswith(LIBRARY))
    draft = pipeline.process(item)
    key = item.item_id
    ws.submit(Article(key, *(draft.fields[f] for f in FIELDS)), evidence=draft.checked.evidence)
    ws.set_metadata(key, 1, Metadata("사회"), actor="e", role="editor")
    ws.decide(key, "old chief", "approver", 1, "approve")
    with closing(sqlite3.connect(path)) as db, db:
        db.executescript("""
            CREATE TABLE source_items (article_id TEXT PRIMARY KEY, data TEXT NOT NULL);
            CREATE TABLE desk_notes (article_id TEXT, revision INTEGER, data TEXT,
                                     PRIMARY KEY(article_id, revision));
        """)
        db.execute("INSERT INTO source_items VALUES (?, ?)", (key, json.dumps(asdict(item))))
        db.execute("INSERT INTO desk_notes VALUES (?, 0, ?)",
                   (key, json.dumps({"candidate": {"decision": "candidate", "reason": "old"}})))
    desk = open_desk(tmp_path)
    assert not desk.view(key)["can_send"]
    server = serve(desk)
    try:
        web = Browser(server)
        web.role("approver")
        assert send(server, web, key) == 422
        assert "승인 취소 후 근거 재검수" in web.get(f"/article?id={key}")
        assert web.post("/reopen", id=key, revision=1)[0] == 303
        assert desk.ws.review.get(key).revision == 2
        assert select_article(server, web, key)[0] == 303
        assert send(server, web, key) == 422
        assert web.post("/approve", **fields(server, key, tags=""))[0] == 303
        assert send(server, web, key) == 303
    finally:
        stop(server)
    restored = open_desk(tmp_path)
    assert len(restored.cms.drafts()) == 1
    assert restored.ws.review.history(key)[0].actor == "old chief"
    assert restored.view(key)["state"] == "sent"


def test_review_local_rules_per_occurrence_over_http(tmp_path):
    rules = chain.ROOT / "tests/fixtures/ai_processing/review_rules"
    desk = EditorDesk(tmp_path / "review.sqlite", build_pipeline(tmp_path, review_rules=rules))
    item = CollectedItem("rules", "sample", "합성", "http://rules.test/story",
                         "2026-01-01T09:00:00+09:00", "가상단의 행사",
                         "가상단은 행사를 연다. 가상시 최초 행사로 알려졌다.",
                         True, source_type="domestic_press_release")
    assert desk._draft(item) == "drafted"
    server = serve(desk)
    try:
        web = Browser(server)
        key, path = item.item_id, "/article?id=rules"
        assert web.post("/save", **fields(server, key))[0] == 303
        assert select_article(server, web, key)[0] == 303
        detail = web.get(path)
        for label in ("가상단은 → 가상센터는", "합성 시험", "fixture-1", "TEST-DESK",
                      "출처 확인 필요", "단정·과장 경고", "가상시 최초 행사로 알려졌다."):
            assert label in detail
        web.role("approver")
        for remaining in (4, 3, 2, 1):
            assert web.post("/approve", **fields(server, key))[0] == 422
            forms = re.findall(r'<form method="post" action="/warning">(.*?)</form>', web.get(path), re.S)
            assert len(forms) == remaining
            form = dict(re.findall(r'name="(\w+)" value="([^"]*)"', forms[0]))
            assert web.post("/warning", **form, reason=" ")[0] == 422
            assert web.post("/warning", **dict(form, problem="99"), reason="잘못된 경고")[0] == 422
            assert web.post("/warning", **form, reason="원문 대조 <내부 판단>")[0] == 303
            assert web.post("/warning", **form, reason="중복 확인")[0] == 409
        assert "표기·표현 확인" in web.get(path)
        assert "&lt;내부 판단&gt;" in web.get("/evidence?id=rules&revision=1")
        assert web.post("/approve", **fields(server, key))[0] == 303
        assert send(server, web, key) == 303
        payload = str(desk.cms.drafts()[0]["payload"])
        assert "가상센터" in payload and "내부 판단" not in payload and "TEST-DESK" not in payload
    finally:
        stop(server)
