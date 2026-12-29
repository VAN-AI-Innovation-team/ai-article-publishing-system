"""HTTP layer: loopback only, CSRF-checked POSTs, and no scripts.

Role switching is a demo aid, not authentication. Never expose this server.
"""
from __future__ import annotations

import hashlib
import hmac
import os
import secrets
from http import HTTPStatus
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from issue11_editorial_review.editorial_review.service import ReviewError
from van_article_publishing_system.verification.models import FIELDS
from van_article_publishing_system.web import pages
from van_article_publishing_system.web.desk import CMS_MODES, IMAGE_FIELDS, ROLES, Conflict, DeskError, EditorDesk

HOST = "127.0.0.1"
MAX_BODY = 1_000_000
STYLE = Path(__file__).with_name("style.css")


class DemoServer(ThreadingHTTPServer):
    daemon_threads = True
    # On Windows this option would let two demos share one port.
    allow_reuse_address = os.name != "nt"

    def __init__(self, port: int, desk: EditorDesk):
        super().__init__((HOST, port), Handler)
        self.desk = desk
        self.secret = secrets.token_bytes(32)

    @property
    def url(self) -> str:
        return f"http://{HOST}:{self.server_port}/"


class Refused(Exception):
    def __init__(self, status: int, text: str):
        super().__init__(text)
        self.status, self.text = status, text


class Handler(BaseHTTPRequestHandler):
    server: DemoServer
    server_version = "EditorDemo"
    sys_version = ""
    timeout = 30

    def log_message(self, *args):
        pass  # article IDs and form values stay out of the terminal

    # --- plumbing ---

    def _start(self):
        # Rejecting other host names stops a remote page reaching us through DNS tricks.
        allowed = {f"{name}:{self.server.server_port}" for name in (HOST, "localhost")}
        self.session, self.role, self.fresh = "", "editor", False
        host = self.headers.get("Host", "")
        if host not in allowed:
            raise Refused(403, "이 주소로는 열 수 없습니다. 127.0.0.1 주소를 써 주세요.")
        self.origin = f"http://{host}"
        try:
            jar = SimpleCookie(self.headers.get("Cookie", ""))
        except CookieError:
            jar = SimpleCookie()
        if "demo_session" in jar and len(jar["demo_session"].value) == 43:
            self.session = jar["demo_session"].value
        else:
            self.session, self.fresh = secrets.token_urlsafe(32), True
        if "demo_role" in jar and jar["demo_role"].value in ROLES:
            self.role = jar["demo_role"].value

    def _token(self) -> str:
        return hmac.new(self.server.secret, self.session.encode(), hashlib.sha256).hexdigest()

    def _send(self, status: int, body: bytes, content_type: str, headers=()):
        self.send_response(status)
        for name, value in (
            ("Content-Type", content_type), ("Content-Length", str(len(body))),
            ("Cache-Control", "no-store"), ("X-Content-Type-Options", "nosniff"),
            ("Referrer-Policy", "same-origin"), ("X-Frame-Options", "DENY"),
            ("Content-Security-Policy", "default-src 'none'; style-src 'self'; form-action 'self'; "
                                        "base-uri 'none'; frame-ancestors 'none'"), *headers):
            self.send_header(name, value)
        if self.session and self.fresh:
            self.send_header("Set-Cookie", f"demo_session={self.session}; Path=/; HttpOnly; SameSite=Strict")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _page(self, title: str, content: str, *, status: int = 200, path: str = "", notice="", error="",
              article_id: str = ""):
        page = self._context(path, article_id)
        self._send(status, page.render(title, content, notice=notice, error=error).encode(),
                   "text/html; charset=utf-8")

    def _context(self, path: str = "", article_id: str = "") -> pages.Page:
        return pages.Page(self.role, self._token(), path, self.server.desk.pipeline, article_id)

    def _redirect(self, target: str, code: str, headers=()):
        join = "&" if "?" in target else "?"
        self._send(303, b"", "text/plain", (("Location", f"{target}{join}m={code}"), *headers))

    def _guard(self, action):
        try:
            self._start()
            action()
        except Refused as exc:
            if self.command == "POST":
                self.close_connection = True  # the body may be unread
            self._page("열 수 없음", pages.message("열 수 없습니다", exc.text), status=exc.status)
        except (BrokenPipeError, ConnectionError, TimeoutError):
            self.close_connection = True
        except Exception as exc:
            print(f"[오류] {type(exc).__name__} ({self.command} {urlsplit(self.path).path})")
            self._page("오류", pages.message("처리하지 못했습니다", "잠시 뒤 다시 해 주세요."), status=500)

    # --- GET ---

    def do_GET(self):
        self._guard(self._get)

    do_HEAD = do_GET

    def _get(self):
        parts = urlsplit(self.path)
        query = {k: v[0] for k, v in parse_qs(parts.query).items()}
        notice = pages.NOTICES.get(query.get("m", ""), "")
        desk, page = self.server.desk, self._context(parts.path)
        if parts.path == "/style.css":
            self._send(200, STYLE.read_bytes(), "text/css; charset=utf-8")
        elif parts.path == "/":
            tab = query.get("tab", "waiting")
            if tab not in dict(pages.TABS):
                tab = "waiting"
            self._page("검수 목록", pages.listing(page, desk.views(), tab, desk.last_intake), path="/", notice=notice)
        elif parts.path == "/article":
            self._article(self._known(query.get("id", "")), notice=notice, edit=query.get("edit") == "1")
        elif parts.path == "/evidence":
            number = query.get("revision", "")
            view = desk.evidence_view(self._known(query.get("id", "")),
                                      int(number) if number.isdecimal() and len(number) < 10 else 0)
            if view is None:
                raise Refused(404, "없는 버전입니다.")
            self._page("검증 근거", pages.evidence(view))
        elif parts.path == "/cms":
            self._page("모의 CMS", pages.cms(page, desk.cms.drafts(), desk.cms.mode), path="/cms", notice=notice)
        elif parts.path == "/history":
            content = pages.history(page, desk.ws.audit.failures(), desk.ws.audit.recent(50),
                                    desk.recent_alerts(), desk.alerts, desk.alerts_checked_at,
                                    self._title, desk.exists, desk.sources())
            self._page("기록·실패", content, path="/history", notice=notice)
        elif parts.path == "/metrics":
            rows = [(self._title(i), desk.metrics.article(i)) for i in desk.ws.ids()]
            self._page("지표", pages.metrics(page, desk.metrics.aggregate(), rows), path="/metrics", notice=notice)
        else:
            raise Refused(404, "없는 화면입니다.")

    def _title(self, article_id: str) -> str:
        desk = self.server.desk
        if desk.exists(article_id):
            return desk.ws.review.get(article_id).title
        item = desk.item(article_id)
        return item.title if item else article_id

    def _known(self, article_id: str) -> str:
        if not self.server.desk.exists(article_id):
            raise Refused(404, "없는 기사입니다.")
        return article_id

    def _article(self, article_id: str, *, status=200, notice="", error="", **options):
        view = self.server.desk.view(article_id)
        self._page(view["article"].title, pages.article(self._context(), view, related=self.server.desk.related(article_id), **options),
                   status=status, notice=notice, error=error, article_id=article_id)

    # --- POST ---

    def do_POST(self):
        self._guard(self._post)

    def _form(self) -> dict[str, str]:
        try:
            length = int(self.headers.get("Content-Length", ""))
        except ValueError:
            raise Refused(411, "잘못된 요청입니다.") from None
        if not 0 <= length <= MAX_BODY:
            raise Refused(413, "내용이 너무 깁니다.")
        if self.headers.get_content_type() != "application/x-www-form-urlencoded":
            raise Refused(415, "잘못된 요청입니다.")
        try:
            data = parse_qs(self.rfile.read(length).decode("ascii"), keep_blank_values=True,
                            encoding="utf-8", errors="strict", max_num_fields=50)
        except ValueError:
            raise Refused(400, "잘못된 요청입니다.") from None
        if any(len(values) != 1 for values in data.values()):
            raise Refused(400, "같은 입력란이 중복되었습니다.")
        return {k: v[0].replace("\r\n", "\n") for k, v in data.items()}

    def _post(self):
        origin = self.headers.get("Origin")
        if origin is not None and origin != self.origin:
            raise Refused(403, "다른 사이트에서 온 요청이라 막았습니다.")
        form = self._form()
        # A request without our session cookie cannot carry a valid token.
        if self.fresh or not hmac.compare_digest(form.get("csrf", "").encode(), self._token().encode()):
            raise Refused(403, "화면이 오래되었습니다. 검수 목록을 새로 열고 다시 해 주세요.")
        desk, path = self.server.desk, urlsplit(self.path).path
        if path == "/role":
            role = form.get("role", "")
            if role not in ROLES:
                raise Refused(400, "없는 역할입니다.")
            back = form.get("back", "/")
            back = back if back in ("/", "/cms", "/history", "/metrics") else "/"
            if back == "/" and form.get("id") and desk.exists(form["id"]):
                back = pages.link(form["id"])
            self._redirect(back, "role", (("Set-Cookie", f"demo_role={role}; Path=/; HttpOnly; SameSite=Strict"),))
        elif path == "/intake":
            try:
                desk.run_intake()
            except DeskError as exc:
                raise Refused(409, str(exc)) from None
            self._redirect("/", "intake")
        elif path == "/cms-mode":
            if form.get("mode") not in CMS_MODES:
                raise Refused(400, "없는 상태입니다.")
            desk.cms.mode = form["mode"]
            self._redirect("/cms", "mode")
        elif path in ("/save", "/approve", "/reject", "/send", "/recheck", "/flag", "/reconcile",
                      "/selection", "/translation", "/warning", "/reopen", "/conversion", "/thumbnail-rights",
                      "/review-note"):
            self._change(path, form)
        else:
            raise Refused(404, "없는 기능입니다.")

    def _change(self, path: str, form: dict[str, str]):
        desk = self.server.desk
        article_id = self._known(form.get("id", ""))
        number = form.get("revision", "")
        revision = int(number) if number.isdecimal() and len(number) < 10 else 0
        token = form.get("review_token", "")
        fields = {n: form[n] for n in FIELDS if n in form}
        image = {k: form[f"thumbnail_{k}"] for k in IMAGE_FIELDS if f"thumbnail_{k}" in form}
        typed = {**fields, "category": form.get("category", ""), "tags": form.get("tags", ""), "image": image}
        complete = len(fields) == len(FIELDS) and "category" in form and "tags" in form
        reason = form.get("reason", "")
        try:
            if path == "/save":
                if not complete:
                    raise Refused(400, "잘못된 요청입니다.")
                desk.save(article_id, revision, self.role, fields, typed["category"].strip(), typed["tags"],
                          token, image_fields=image)
                code = "saved"
            elif path == "/conversion":
                desk.convert(article_id, revision, self.role, token, form)
                code = "converted"
            elif path == "/review-note":
                desk.correct_note(article_id, revision, self.role, token, reason, form)
                code = "note"
            elif path == "/selection":
                desk.select(article_id, revision, self.role, token, reason, form)
                code = "selected"
            elif path == "/warning":
                index, problem = form.get("index", ""), form.get("problem", "")
                if not all(n.isdecimal() and len(n) <= 6 for n in (index, problem)):
                    raise DeskError("확인할 문장과 경고를 선택하세요.")
                desk.confirm_warning(article_id, revision, self.role, token, int(index), int(problem), reason)
                code = "warning"
            elif path == "/translation":
                index = form.get("index", "")
                if not index.isdecimal() or len(index) > 5:
                    raise DeskError("확인할 문장을 선택하세요.")
                desk.confirm_translation(article_id, revision, self.role, token, int(index), reason)
                code = "translated"
            elif path == "/reopen":
                desk.reopen(article_id, revision, self.role)
                code = "reopened"
            elif path in ("/approve", "/reject", "/thumbnail-rights"):
                if not complete:
                    raise Refused(400, "저장한 초안과 입력 내용을 확인할 수 없습니다.")
                with desk.ws.lock:
                    desk.check_revision(article_id, revision)
                    if token != desk.view(article_id)["review_token"]:
                        raise Conflict("저장된 정보나 대조 근거가 바뀌었습니다. 최신 내용을 확인하세요.")
                    if desk.has_unsaved(article_id, fields, typed["category"], typed["tags"], image):
                        raise DeskError("저장하지 않은 수정이 있습니다. 먼저 저장하고 대조 결과를 확인해 주세요.")
                    if path == "/thumbnail-rights":
                        desk.thumbnail_rights(article_id, revision, self.role, token, form.get("action"))
                    elif path == "/approve":
                        desk.approve(article_id, revision, self.role, token)
                    else:
                        desk.reject(article_id, revision, self.role, reason)
                code = {"/approve": "approved", "/reject": "rejected", "/thumbnail-rights": "rights"}[path]
            elif path == "/send":
                desk.send(article_id, revision, self.role)
                code = "sent"
            elif path == "/recheck":
                desk.recheck(article_id, revision, self.role, token)
                code = "checked"
            elif path == "/reconcile":
                desk.reconcile(article_id, revision, self.role, form.get("found") == "yes", form.get("cms_id", ""))
                code = "reconciled"
            else:
                desk.flag(article_id, self.role)
                code = "flagged"
        except Conflict as exc:
            self._article(article_id, status=409, error=str(exc), mine=typed if complete else None)
        except (DeskError, ReviewError, ValueError) as exc:
            text = str(exc) if isinstance(exc, DeskError) else "지금 상태에서는 할 수 없는 일입니다. 최신 상태를 확인해 주세요."
            # Keep typed text unless the save already happened (then a new revision exists).
            current = desk.ws.review.get(article_id)
            keep = typed if complete and current.revision == revision else None
            self._article(article_id, status=422, error=text, typed=keep,
                          reason=reason if path == "/reject" else "")
        else:
            self._redirect(pages.link(article_id), code)
