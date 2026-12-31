"""HTML for the editor screen. Every value from outside goes through ``e``."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from html import escape
from urllib.parse import quote

from van_article_publishing_system.editorial.review_query import web_url
from van_article_publishing_system.verification.conversions import PURPOSES, ROUNDINGS
from van_article_publishing_system.web.desk import IMAGE_FIELDS, OPEN, ROLES
from van_article_publishing_system.web.pipeline import is_fictional
from van_article_publishing_system.web.reviews import NOTE_LABELS

KST = timezone(timedelta(hours=9), "KST")

STATES = {  # state -> (label, colour class)
    "excluded": ("선별 제외", "off"),
    "waiting": ("검수 대기", "wait"), "approved": ("승인됨", "ok"), "rejected": ("반려됨", "off"),
    "sent": ("모의 CMS에 보냄", "ok"), "send_failed": ("전달 확인 필요", "bad"),
}
CHECKS = {"normal": ("대조 이상 없음", "ok"), "error": ("원문과 다름", "bad"),
          "needs_review": ("확인 필요", "wait")}
FACTS = {"normal": ("이상 없음", "ok"), "error": ("원문과 다름", "bad"), "needs_review": ("확인 필요", "wait")}
EVENTS = {
    "review_requested": "검수 목록에 들어옴", "edited": "초안 수정", "approved": "승인", "rejected": "반려",
    "upload_attempt": "모의 CMS로 보내기 시작", "upload_succeeded": "모의 CMS에 초안으로 들어감",
    "upload_failed": "모의 CMS로 보내지 못함", "upload_reconciled": "전달 결과를 사람이 확인함",
    "sensitive_flagged": "민감 사안으로 표시", "processing_failed": "자동 처리 실패",
    "review_overdue": "검수 대기 시간 초과",
    "source_changed": "원문이 바뀌어 다시 대조 필요", "item_excluded": "기사 후보에서 제외",
}
ERRORS = {
    "authentication": "CMS가 인증을 거절했습니다. 글은 들어가지 않았습니다.",
    "request": "CMS가 요청 내용을 거절했습니다. 글은 들어가지 않았습니다.",
    "response": "보냈지만 답을 받지 못했습니다. 글이 들어갔을 수도 있습니다.",
    "unknown": "알 수 없는 오류입니다. 글이 들어갔는지 확인해야 합니다.",
    "empty_source_text": "원문 본문이 비어 있어 초안을 만들지 않았습니다.",
    "no_full_text": "원문 전문을 받지 못해 초안을 만들지 않았습니다. 다음 수집 때 다시 시도합니다.",
    "generation_failed": "초안을 만들지 못했습니다. 생성기 설정과 응답 형식·문장별 근거를 확인하세요. 다음 수집 때 다시 시도합니다.",
    "too_long_to_check": "문장이 너무 많거나 길어 대조하지 못했습니다.",
    "incomplete_draft": "초안에 빠진 항목이 있습니다.",
    "verification": "원문 대조를 끝내지 못했습니다.", "unexpected": "예상하지 못한 오류입니다.",
}
NOTICES = {
    "note": "원문과 함께 내부 검수 메모를 기록했습니다. 기사와 대조 판정은 그대로입니다.",
    "warning": "이 경고의 원문과 예외 사유를 기록했습니다. 남은 검수 항목을 확인하세요.",
    "converted": "병기를 변경하고 새 버전을 대조했습니다. 선별과 번안 확인 후 승인하세요.",
    "selected": "선별 결과를 기록했습니다. 현재 판정과 남은 확인 사항을 살펴보세요.",
    "translated": "이 문장의 번안 확인을 기록했습니다. 최종 승인은 별도입니다.",
    "reopened": "승인을 취소하고 새 버전의 검수를 시작했습니다.",
    "rights": "썸네일 사용 권리 확인 상태를 변경했습니다. 최종 승인은 별도입니다.",
    "saved": "저장했습니다. 이 버전의 검수 항목을 확인하세요.", "checked": "원문과 다시 대조했습니다.",
    "approved": "승인했습니다. 이제 모의 CMS로 보낼 수 있습니다.", "rejected": "반려했습니다.",
    "sent": "모의 CMS에 초안으로 보냈습니다. 실제 사이트에는 올라가지 않았습니다.",
    "flagged": "민감 사안으로 표시하고 모의 알림을 남겼습니다. 실제 알림은 나가지 않습니다.",
    "reconciled": "전달 결과를 기록했습니다.", "role": "데모 역할을 바꿨습니다.",
    "mode": "모의 CMS 상태를 바꿨습니다.", "intake": "새 기사를 확인했습니다.",
}
SOURCE_ERRORS = {  # collection error type -> plain words; others show the generic text
    "timeout": "시간 안에 답하지 않았습니다.", "dns": "주소를 찾지 못했습니다.",
    "connection": "연결하지 못했습니다.", "server_error": "상대 서버에 오류가 났습니다.",
    "rate_limited": "요청이 많다고 거절했습니다.", "not_found": "피드나 목록 주소가 없습니다.",
    "access_denied": "접근을 거절했습니다.", "robots_disallowed": "수집을 허용하지 않는 곳입니다.",
    "structure_changed": "목록 화면의 구조가 바뀌었습니다.", "invalid_format": "피드 형식이 맞지 않습니다.",
}
FACT_KINDS = {"person": "인물", "organisation": "기관", "date": "날짜", "time": "시각",
              "number": "수치", "quote": "인용"}
RELATED = {"same": "같은 사안일 수 있음", "earlier": "이 기사보다 먼저 나온 관련 보도일 수 있음",
           "later": "이 기사의 후속 보도일 수 있음"}
RULE_FACTS = {"is_advertising": "광고 여부", "is_core_media": "핵심 매체 여부", "mentions_korea": "한국 관련 여부",
              "simultaneous_media_count": "동시 보도 매체 수", "daily_view_rank": "당일 조회수 순위",
              "source_type": "출처 유형", "필수 메타데이터 누락": "아직 모르는 정보"}
DECISIONS = {"excluded": "선별 제외", "candidate": "기사 후보", "needs_review": "추가 확인 필요"}
FIELD_NAMES = {"title": "제목", "lead": "리드", "body": "본문", "summary": "요약"}
MODES = {"ok": "정상으로 받기", "authentication": "인증 오류 내기", "no_response": "받고 나서 응답 끊기"}


def e(value) -> str:
    return escape("" if value is None else str(value), quote=True)


def when(value: str | None) -> str:
    if not value:
        return "알 수 없음"
    try:
        moment = datetime.fromisoformat(value).astimezone(KST)
    except ValueError:
        return "알 수 없음"
    return f'<time datetime="{e(value)}">{moment:%Y.%m.%d %H:%M}</time>'


def span(seconds: float) -> str:
    minutes = int(seconds // 60)
    if minutes < 1:
        return "1분 미만"
    if minutes < 60:
        return f"{minutes}분"
    hours, minutes = divmod(minutes, 60)
    return f"{hours // 24}일 {hours % 24}시간" if hours >= 24 else f"{hours}시간 {minutes}분"


def chip(pair) -> str:
    return f'<span class="chip {pair[1]}">{e(pair[0])}</span>'


def link(article_id: str) -> str:
    return "/article?id=" + quote(article_id, safe="")


def evidence_link(article_id: str, revision: int) -> str:
    return f"/evidence?id={quote(article_id, safe='')}&revision={revision}"


def paragraphs(text: str) -> str:
    return "".join(f"<p>{e(p)}</p>" for p in text.split("\n") if p.strip())


class Page:
    """Request-specific values every screen needs."""
    def __init__(self, role: str, token: str, path: str, pipeline, article_id: str = ""):
        self.role, self.token, self.path, self.pipeline = role, token, path, pipeline
        self.article_id = article_id

    def hidden(self, **values) -> str:
        return "".join(f'<input type="hidden" name="{e(k)}" value="{e(v)}">'
                       for k, v in {"csrf": self.token, **values}.items())

    def render(self, title: str, content: str, *, notice: str = "", error: str = "") -> str:
        nav = "".join(
            '<a href="{0}"{1}>{2}</a>'.format(href, ' aria-current="page"' if self.path == href else "", name)
            for href, name in (("/", "검수 목록"), ("/cms", "모의 CMS"), ("/history", "기록·실패"), ("/metrics", "지표")))
        roles = "".join(
            f'<button name="role" value="{key}" aria-pressed="{"true" if key == self.role else "false"}">{e(name)}</button>'
            for key, name in ROLES.items())
        flash = f'<p class="flash" role="status">{e(notice)}</p>' if notice else ""
        flash += f'<p class="flash bad" role="alert">{e(error)}</p>' if error else ""
        return f"""<!doctype html>
<html lang="ko"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{e(title)} · 기사 검수 데모</title><link rel="stylesheet" href="/style.css"></head>
<body><a class="skip" href="#main">본문으로 건너뛰기</a>
<header class="top"><div class="wrap bar"><a class="brand" href="/">기사 검수 <span>데모</span></a>
<nav aria-label="주 메뉴">{nav}</nav>
<form class="roles" method="post" action="/role">{self.hidden(back=self.path, id=self.article_id)}{roles}</form></div></header>
<div class="demo"><div class="wrap">연습용 화면입니다. {e(self.pipeline.notice)} 실제 CMS와 연결되어 있지 않습니다.
역할 버튼은 화면을 시험하기 위한 것이며 <strong>실제 로그인이나 권한 확인이 아닙니다.</strong></div></div>
<main id="main" class="wrap">{flash}{content}</main>
<footer class="wrap">새 초안 설정 · {e(self.pipeline.label)}</footer></body></html>"""


# --- list ---

TABS = (("waiting", "검수 대기"), ("approved", "승인됨"), ("send_failed", "전달 확인 필요"),
        ("sent", "보냄"), ("rejected", "반려됨"), ("excluded", "선별 제외"), ("all", "전체"))


def _last_intake(last: dict | None) -> str:
    if not last:
        return ""
    parts = [f'마지막 확인 {when(last["at"])}', f'새 초안 {last["drafted"]}건', f'이미 받은 기사 {last["known"]}건']
    for key, name in (("changed", "바뀐 원문"), ("excluded", "후보에서 제외"), ("failed", "초안을 못 만든 기사")):
        if last[key]:
            parts.append(f"{name} {last[key]}건")
    if last["skipped"]:
        parts.append(f"방금 확인해 건너뛴 곳 {last['skipped']}곳")
    if last["failed_sources"]:
        parts.append("수집 실패: " + e(", ".join(last["failed_sources"])))
    if last["error"]:
        parts.append("수집을 끝내지 못했습니다")
    return '<p class="meta intake">' + "".join(f"<span>{p}</span>" for p in parts) + '<a href="/history">자세히</a></p>'


def _origin(notes: dict) -> str:
    """Use the saved provider even if the desk has restarted in a different mode."""
    provider = notes.get("generation", {}).get("provider")
    if provider == "extractive-offline":
        return "원문 발췌 · 예시 오류 포함" if notes.get("planted") else "원문 발췌"
    if provider and provider.startswith("ollama:"):
        return f'로컬 AI · Ollama {provider.removeprefix("ollama:")}'
    return provider or "작성 방식 기록 없음"


def listing(page: Page, views: list[dict], tab: str, last: dict | None) -> str:
    counts = {key: sum(v["state"] == key for v in views) for key, _ in TABS}
    counts["all"] = len(views)
    tabs = "".join('<a href="/?tab={0}"{1}>{2} <b>{3}</b></a>'.format(
        key, ' aria-current="true"' if key == tab else "", name, counts[key]) for key, name in TABS)
    rows = ""
    now = datetime.now(timezone.utc)
    for v in views:
        if tab != "all" and v["state"] != tab:
            continue
        article, item = v["article"], v["item"]
        since = datetime.fromisoformat(v["waiting_since"])
        waited = f'<span>대기 {span((now - since).total_seconds())}</span>' if article.status in OPEN else ""
        rows += f"""<li><a href="{e(link(article.id))}"><span class="row-main"><strong>{e(article.title)}</strong>
<span class="meta"><span>{e(item.source_name if item else "출처 없음")}</span><span>최초 초안 · {e(_origin(v["notes"]))}</span><span>버전 {article.revision}</span>{waited}</span></span>
<span class="row-side">{chip(STATES[v["state"]])}{chip(CHECKS[v["verification_status"]])}</span></a></li>"""
    body = f'<ul class="rows">{rows}</ul>' if rows else '<p class="empty">이 목록에는 기사가 없습니다.</p>'
    return f"""<div class="head"><h1>검수 목록</h1>
<form method="post" action="/intake">{page.hidden()}<button class="plain">새 기사 확인</button></form></div>{_last_intake(last)}
<nav class="tabs" aria-label="상태별 보기">{tabs}</nav>{body}"""


# --- article ---

def _policy(policy) -> str:
    lines = []
    for key, label in (("names", "표기 사전"), ("expressions", "표현 규칙")):
        record = policy[key]
        if record["mode"] == "sample":
            lines.append(f"{label} · 미승인 예제")
        else:
            mode = "합성 시험" if record["mode"] == "synthetic" else "로컬 승인"
            lines.append(f'{label} · {mode} · {e(record["version"])} · 출처 {e(record["source"])}'
                         f' · 승인 {e(record["approved_by"])} {when(record["approved_at"])}')
    return '<p class="hint">' + "<br>".join(lines) + "</p>"


def _name_changes(changes):
    rows = ""
    for c in changes:
        source = " / ".join(s["text"] for s in c["spans"])
        rows += (f'<li>{FIELD_NAMES[c["field"]]} · {e(c["before"])} → {e(c["after"])}'
                 f' · {e(c["entry_id"])}<p class="cite">{e(source)}</p></li>')
    return f'<details><summary>표기 변경 전후 {len(changes)}건</summary><ul>{rows}</ul></details>' if rows else ""


def _problems(items: list[dict], page=None, view=None) -> str:
    out = ""
    for p in items:
        prefix = "대조한 원문" if p.get("review_index") else "원문에서 비슷한 부분"
        found = f'<p class="cite">{prefix}: {e(p["evidence"])}</p>' if p["evidence"] else ""
        hint = f'<p>제안: {e(p["suggestion"])}</p>' if p["suggestion"] else ""
        label = e(p["message"])
        if p.get("draft") and p.get("start") is not None:
            label += f' · {e(p["draft"])} ({p["start"] + 1}번째 글자)'
        action = ""
        if p.get("resolved"):
            action = '<p class="ok">원문 대조 후 예외 확인</p>'
        elif page and "review_index" in p and view["article"].status in OPEN:
            index, problem = p["review_index"]
            a = view["article"]
            action = f"""<form method="post" action="/warning">
{page.hidden(id=a.id, revision=a.revision, review_token=view["review_token"], index=index, problem=problem)}
<label>위 원문에 비춰 이 표기·표현을 유지할 사유<textarea name="reason" rows="2" maxlength="1000" required></textarea></label>
<button class="plain">이 경고만 예외 확인</button></form>"""
        elif p["severity"] == "error":
            label += " · 승인 및 전송 차단"
        out += f'<li class="{FACTS[p["severity"]][1]}">{label}{found}{hint}{action}</li>'
    return f'<ul class="why">{out}</ul>' if out else ""


def _checks(v: dict, page: Page | None = None) -> str:
    """Problems first, each beside its source sentence; clean sentences are folded."""
    report = v["report"]
    if not v["facts"]:
        return '<p class="empty">이 버전의 대조 결과가 없습니다.</p>'
    if not report.get("claims"):  # no stored explanation: show what the gate itself uses
        return '<ul class="facts">' + "".join(
            f'<li class="{FACTS[s][1]}"><div><strong>{e(f.claim)}</strong>{chip(FACTS[s])}</div><p>{e(f.evidence)}</p></li>'
            for f, s in zip(v["facts"], v["fact_statuses"])) + "</ul>"

    def row(c):
        source = " / ".join(c["sources"])
        control = ""
        label = FACTS[c["status"]]
        if c.get("confirmed"):
            label = ("편집자 번안 확인", "ok")
        elif c.get("resolved"):
            label = ("표기·표현 확인", "ok")
        elif page and "translation_index" in c and v["article"].status in OPEN:
            a = v["article"]
            control = f"""<form method="post" action="/translation">
{page.hidden(id=a.id, revision=a.revision, review_token=v["review_token"], index=c["translation_index"])}
<label>원문과 대조한 내용과 판단 사유<textarea name="reason" rows="2" maxlength="1000" required></textarea></label>
<button class="plain">이 문장 번안 확인</button></form>"""
        return f"""<li class="{label[1]}"><div><strong>{e(c["text"])}</strong>{chip(label)}</div>
<p class="where">{FIELD_NAMES[c["field"]]}</p>{_problems(c["problems"], page, v)}
<p class="cite">대조한 원문: {e(source) or "해당하는 문장을 찾지 못했습니다."}</p>{control}</li>"""
    order = {"error": 0, "needs_review": 1}
    bad = sorted((c for c in report["claims"] if c["status"] != "normal"), key=lambda c: order[c["status"]])
    good = [c for c in report["claims"] if c["status"] == "normal"]
    reworded = [c for c in good if not c["copied"]]
    good = [c for c in good if c["copied"]]
    out = _policy(report["review_policy"]) if report.get("review_policy") else ""
    if not page:
        out += _name_changes(report.get("name_changes", []))
    for p in report.get("protected_names", []):
        out += f'<p>{FIELD_NAMES[p["field"]]} · {e(p["message"])} · {e(p["draft"])}</p>'
    out += _problems(report["general"])
    if bad:
        out += '<ul class="facts">' + "".join(map(row, bad)) + "</ul>"
    if reworded:
        out += ('<h3>고쳐 쓴 문장</h3><p class="hint">다른 점을 찾지 못했지만 원문을 그대로 옮긴 문장은 아닙니다. '
                '빠진 말 때문에 뜻이 달라지지 않았는지 직접 비교하세요.</p>'
                f'<ul class="facts">{"".join(map(row, reworded))}</ul>')
    if good:
        out += f'<details><summary>원문을 그대로 옮긴 문장 {len(good)}개 보기</summary><ul class="facts">{"".join(map(row, good))}</ul></details>'
    return out


def _check_history(checks: list[dict]) -> str:
    """What each version got wrong, kept after the text was fixed."""
    if not checks:
        return '<p class="empty">끝난 대조가 없습니다.</p>'
    rows = ""
    for c in checks:
        chips = "".join(chip((f"{FACTS[key][0]} {c[name]}", FACTS[key][1])) for key, name in
                        (("error", "errors"), ("needs_review", "needs_review")) if c[name]) or chip(FACTS["normal"])
        moved = f'<p>앞선 대조보다 원문과 다른 문장이 {c["fixed"]}개 줄었습니다.</p>' if c["fixed"] else ""
        listed = "".join(
            f'<li class="{FACTS[p["status"]][1]}"><div><strong>{e(p["claim"])}</strong>{chip(FACTS[p["status"]])}</div>'
            f'<p class="cite">{e(p["evidence"])}</p></li>' for p in c["problems"])
        listed = f'<details><summary>문제였던 문장 {len(c["problems"])}개 보기</summary><ul class="facts">{listed}</ul></details>' if listed else ""
        at = when(c["checked_at"]) if c["checked_at"] else "대조 시각 기록 없음"
        rows += f'<li><div><strong>버전 {c["revision"]}</strong><span class="chips">{chips}</span></div><p class="where">{at}</p>{moved}{listed}</li>'
    return f'<ul class="facts">{rows}</ul>'


def _fact_cards(notes: dict) -> str:
    facts = notes.get("facts")
    if not facts:
        return '<p class="empty">원문에서 뽑은 사실이 없습니다.</p>'
    return '<ul class="facts">' + "".join(
        f'<li><div><strong>{e(f["text"])}</strong><span class="where">{e(FACT_KINDS.get(f["kind"], f["kind"]))}</span></div>'
        f'<p class="cite">{e(f["sentence"])}</p></li>' for f in facts) + "</ul>"


def _related(related: list[dict] | None) -> str:
    if related is None:
        return '<p class="empty">수집 기록을 읽지 못해 제안을 보여 줄 수 없습니다.</p>'
    if not related:
        return '<p class="empty">비슷한 기사를 찾지 못했습니다.</p>'
    rows = ""
    for r in related:
        title = e(r["title"])
        if r["state"]:
            title = f'<a href="{e(link(r["item_id"]))}">{title}</a>'
        state = chip(STATES[r["state"]]) if r["state"] else ""
        rows += f"""<li><div><strong>{title}</strong>{state}</div><p>{RELATED[r["kind"]]}</p>
<p class="meta"><span>{e(r["source_name"])}</span><span>{when(r["published_at"])}</span><span>겹친 제목 단어: {e(", ".join(r["shared_words"]))}</span></p></li>"""
    return f'<ul class="facts">{rows}</ul>'


def _source(v: dict) -> str:
    item = v["item"]
    if item is None:
        return '<p class="empty">저장된 원문이 없습니다.</p>'
    # Only http(s) addresses that passed validation become links.
    if is_fictional(item.original_url):
        address = f"{e(item.original_url)} (가상 주소라 열리지 않습니다)"
    elif web_url(item.original_url):
        address = f'<a href="{e(item.original_url)}" target="_blank" rel="noopener noreferrer">{e(item.original_url)}</a>'
    else:
        address = e(item.original_url) or "알 수 없음"
    posted = (f'{e(item.published_at)}<br>한국시간 {when(item.published_at)}' if item.published_at
              else "알 수 없음")
    if not item.published_at and item.published_raw:
        posted += f'<br>원문 표기 {e(item.published_raw)} · 게시 시각과 시간대를 확인하세요.'
    return f"""<dl class="source"><dt>출처</dt><dd>{e(item.source_name) or "알 수 없음"}</dd>
<dt>게시</dt><dd>{posted}<br>사건일과 발언일은 원문에서 확인하세요.</dd><dt>주소</dt><dd class="url">{address}</dd></dl>
<h3>{e(item.title)}</h3><div class="text">{paragraphs(item.body_text)}</div>"""


def _note_editor(page: Page, v: dict) -> str:
    context = v.get("note_context")
    if not context:
        return ""
    article, state = v["article"], v["review_state"]
    notes, sources = context["notes"], context["sources"]
    parts = ['<h3>원문 단서와 메모 정정</h3><p class="hint">단어로 찾은 검토 후보입니다. 모델 메모의 문장 번호와 '
             '분류는 틀릴 수 있습니다. 빈 항목도 원문과 비교하세요.</p>']
    for ref, ids in context["links"].items():
        key, text = notes[ref]
        if ref in context["misplaced"]:
            parts.append(f'<p class="bad">내용·분류 재확인 · {e(text)}</p>')
        if not ids or any(sid not in sources for sid in ids):
            parts.append(f'<p class="bad">근거 번호 누락 또는 불일치 · {e(text)}</p>')
        for sid in ids:
            if sid in sources:
                parts.append(f'<p class="cite">모델이 지목한 {NOTE_LABELS[key]} 근거 · {sid} · {e(sources[sid].text)}</p>')
    for key, sid in context["cues"]:
        if not any(notes[ref][0] == key and sid in ids for ref, ids in context["links"].items()):
            parts.append(f'<p>{NOTE_LABELS[key]} 후보 · 연결된 모델 메모 없음</p>'
                         f'<p class="cite">{sid} · {e(sources[sid].text)}</p>')
    current = [row for row in state.history if row["action"] == "note"
               and row["revision"] == article.revision and row["data"]["source_key"] == state.report["source_key"]]
    if current:
        parts.append("<h3>이 버전의 편집자 메모 · 최신순</h3>" + _review_history(current))
    if article.status in OPEN and sources:
        targets = "".join(f'<option value="{ref}">{NOTE_LABELS[key]} · {e(text)}</option>'
                          for ref, (key, text) in notes.items())
        kinds = "".join(f'<option value="{key}">{label}</option>' for key, label in NOTE_LABELS.items())
        choices = "".join(f'<option value="{sid}">{sid} · {e(span.text)}</option>'
                          for sid, span in sources.items())
        parts.append(f"""<details><summary>누락된 메모 추가 또는 분류 정정</summary>
<form method="post" action="/review-note">
{page.hidden(id=article.id, revision=article.revision, review_token=state.token)}
<label>대상<select name="target"><option value="new">누락된 메모 추가</option>{targets}</select></label>
<label>검수 분류<select name="kind" required><option value="">선택</option>{kinds}</select></label>
<label>근거로 확인한 원문<select name="sentence" required><option value="">문장 선택</option>{choices}</select></label>
<label>정정 내용과 판단 근거<textarea name="reason" rows="3" maxlength="1000" required></textarea></label>
<p class="hint">저장된 버전에만 기록합니다. 기사 수정은 먼저 저장하세요. 이 기록으로 경고가 해제되지 않습니다.</p>
<button class="plain">내부 메모 기록</button></form></details>""")
    return "".join(parts)


def _guide_limits(style: dict) -> str:
    fields = {"title": "title_max_chars", "lead": "lead_sentences",
              "body": "body_max_sentences", "summary": "summary_sentences"}
    rows = []
    for field, key in fields.items():
        count = f'{e(style["lengths"][field])}/' if "lengths" in style else ""
        unit = "자" if field == "title" else "문장"
        row = f'{FIELD_NAMES[field]} {count}{e(style[key])}{unit}'
        rows.append(f"<strong>{row} 초과</strong>" if field in style.get("advice", []) else row)
    return " · ".join(rows)


def _guide_rules(style: dict) -> str:
    return '<ul class="problems">' + "".join(f"<li>{e(line)}</li>" for line in style["instructions"]) + "</ul>"


def _guidance(page: Page, v: dict) -> str:
    kind = v["report"].get("classification")
    generated = v["notes"].get("generation")
    if not kind and not generated:
        return ""  # Older drafts have only the category hint.
    result = '<section class="panel"><h2>자동 분류와 작성 지침</h2>'
    if kind:
        signals = []
        for key, parts in kind["category_evidence"].items():
            terms = " · ".join(f'{FIELD_NAMES[p]} {e(", ".join(words))}'
                               for p, words in parts.items() if words)
            signals.append(f'{e(key)} {e(kind["scores"][key])}점 · {terms}')
        evidence = kind["type_evidence"]
        for parts in evidence["markers"].values():
            signals.extend(f'{FIELD_NAMES[p]} 표지 {e(marker)}' for p, marker in parts.items())
        result += f"""<p>분야 <strong>{e(kind["category_label"] or "미분류")}</strong> · {e(kind["category_reason"])}</p>
<p>유형 <strong>{e(kind["type_label"] or "미정")}</strong> · {e(kind["type_reason"])}</p>
<details><summary>분류 근거</summary><p>출처 유형 {e(evidence["source_type"] or "미상")}</p>
<p>{"<br>".join(signals)}</p></details>"""
    current = v["report"].get("guidance")
    if current:
        sample = "" if current["confirmed"] else " · 예시 지침"
        result += f"""<h3>저장본 분량 / 권장 상한{sample}</h3><p>{_guide_limits(current)}</p>
<p class="hint">분량은 참고용입니다. 문체와 사실관계는 원문 및 작성 지침과 직접 대조하세요.</p>"""
        if not generated or current["instructions"] != generated["style"]["instructions"]:
            result += f"""<details><summary>이번 대조의 작성 지침 · 재생성 없음</summary>
{_guide_rules(current)}</details>"""
    if generated:
        initial, style = generated["classification"], generated["style"]
        refs = ", ".join(f'{r["id"]} {r["weight"]}%' for r in style["references"])
        if generated["provider"] == "extractive-offline":
            refs = "원문 발췌 방식으로 문체 참고 없음"
        result += f"""<details><summary>최초 초안 작성 기준 · {e(initial["category_label"] or "미분류")} · {e(initial["type_label"] or "미정")}</summary>
<p>생성기 {e(generated["provider"])} · 참고 자료 {e(refs or "승인 자료 없음")}</p>
<p>{_guide_limits(style)}</p>{_guide_rules(style)}</details>
<h3>최초 초안 검수 메모</h3><p class="hint">공개 본문에서 제외됩니다. 핵심 주장 근거는 원문 대조 결과에서 문장별로 확인하세요.</p>"""
        if generated.get("name_changes"):
            result += _policy(generated["review_policy"]) + _name_changes(generated["name_changes"])
        for key, label in NOTE_LABELS.items():
            values = generated["review"].get(key, [])
            result += f'<p>{label} · {e(" / ".join(values) or "기록 없음")}</p>'
        result += _note_editor(page, v)
    return result + "</section>"


def _rights(image):
    if not image:
        return chip(("썸네일 없음", "off"))
    if not image.confirmed_by:
        return chip(("사용 권리 미확인", "wait"))
    return f'{chip(("사용 권리 확인", "ok"))} {e(image.confirmed_by)} · {when(image.confirmed_at)}'


def _metadata_details(metadata):
    if not metadata:
        return "<dt>분류</dt><dd>미확인</dd>"
    image = metadata.thumbnail
    rows = (f'<dt>분류</dt><dd>{e(metadata.category)}</dd>'
            f'<dt>태그</dt><dd>{e(", ".join(metadata.tags)) or "없음"}</dd>'
            f'<dt>썸네일</dt><dd>{_rights(image)}</dd>')
    if image:
        rows += "".join(f'<dt>{label}</dt><dd>{e(getattr(image, k)) or "누락"}</dd>'
                        for k, label in IMAGE_FIELDS.items())
    return rows


def _mapping_status(v):
    review, mapping = v["review_state"], v["mapping"]
    section = mapping.sections.get(review.metadata.category) if review.metadata else None
    category = "분류 누락"
    if review.metadata:
        category = (f"분류 {section}" if type(section) is int and section > 0
                    else f"미지원 분류 {e(review.metadata.category)}")
    issue = f'<p class="stop">{e(review.metadata_problem)}</p>' if review.metadata_problem else ""
    return f"""<p class="hint">모의 CMS · 저장본 기준 {category} · 태그 {"지원" if mapping.tags is True else "미지원"}
· 썸네일 {"URL 지원" if mapping.thumbnail is True else "미지원"}<br>실제 CMS의 분류 번호·허용 필드·이미지 규격은 미확정입니다.</p>{issue}"""


def _image_inputs(image, typed):
    values = {k: getattr(image, k, "") for k in IMAGE_FIELDS}
    if typed:
        values.update(typed["image"])
    inputs = "".join(f'<label for="thumbnail_{k}">{label}</label>'
                     f'<input id="thumbnail_{k}" name="thumbnail_{k}" value="{e(values.get(k))}">'
                     for k, label in IMAGE_FIELDS.items())
    return f"""<details class="image-fields"{" open" if image or any(values.values()) else ""}>
<summary>썸네일 정보 (선택) · {_rights(image)}</summary>
<p class="hint">이미지는 불러오지 않습니다. 사용하려면 모두 입력하고 저장한 뒤 권리를 확인하세요.
기사 원문과 이미지 출처는 별도입니다. 내부용 두 항목은 전송하지 않습니다.
사용하지 않으려면 여섯 칸을 모두 비우고 저장하세요.</p>{inputs}</details>"""


def _draft(page: Page, v: dict, typed: dict | None, editing: bool) -> str:
    article, metadata = v["article"], v["metadata"]
    values = typed or {
        "title": article.title, "lead": article.lead, "body": article.body, "summary": article.summary,
        "category": metadata.category if metadata else "", "tags": ", ".join(metadata.tags) if metadata else ""}
    if not editing:
        reopen = ""
        if not v["sent"] and not v["unresolved"]:
            note = "고치면 승인이 풀립니다." if article.status == "approved" else "고치면 다시 검수 대기가 됩니다."
            reopen = f'<p class="actions"><a class="button plain" href="{e(link(article.id))}&amp;edit=1">초안 고치기</a> <span>{note}</span></p>'
        return f"""<dl class="read"><dt>제목</dt><dd class="big">{e(article.title)}</dd><dt>리드</dt><dd>{e(article.lead)}</dd>
<dt>본문</dt><dd>{paragraphs(article.body)}</dd><dt>요약</dt><dd>{e(article.summary)}</dd>
{_metadata_details(metadata)}</dl>{_mapping_status(v)}{reopen}"""
    image = metadata.thumbnail if metadata else None
    rights = ""
    if image and image.source and article.status in OPEN:
        action, label = (("withdraw", "권리 확인 취소") if image.confirmed_by else
                         ("confirm", "저장한 썸네일 사용 권리 확인"))
        rights = f'<button class="plain" formaction="/thumbnail-rights" name="action" value="{action}">{label}</button>'
    options = '<option value="">고르세요</option>' + "".join(
        f'<option{" selected" if name == values["category"] else ""}>{e(name)}</option>' for name in v["mapping"].sections)
    kind = v["report"].get("classification")
    suggested = {}
    if kind:
        suggested = {"label": kind["category_label"], "reason": kind["category_reason"]}
    elif "generation" not in v["notes"]:
        suggested = v["notes"].get("category", {})
    hint = (f'자동 분류 제안: {e(suggested["label"])}. ' if suggested.get("label")
            else f'자동 분류 제안 없음({e(suggested["reason"])}). ' if suggested.get("reason") else "")
    return f"""<form id="draft" method="post" action="/save">{page.hidden(id=article.id, revision=article.revision, review_token=v["review_token"])}
<label for="title">제목</label><input id="title" name="title" value="{e(values["title"])}" required>
<label for="lead">리드</label><textarea id="lead" name="lead" rows="3" required>
{e(values["lead"])}</textarea>
<label for="body">본문</label><textarea id="body" name="body" rows="13" required>
{e(values["body"])}</textarea>
<label for="summary">요약</label><textarea id="summary" name="summary" rows="4" required>
{e(values["summary"])}</textarea>
<div class="pair"><div><label for="category">분류</label><select id="category" name="category">{options}</select></div>
<div><label for="tags">태그 <small>쉼표로 구분</small></label><input id="tags" name="tags" value="{e(values["tags"])}"></div></div>
<p class="hint">{hint}모의 CMS 분류를 바꿔도 원문 기준 작성 지침은 유지됩니다. 태그는 원문과 대조하지 않습니다.</p>
{_image_inputs(image, typed)}{_mapping_status(v)}
<p class="actions"><button>저장하고 원문과 대조</button>{rights}</p></form>"""


def _conversion_records(report):
    data = report.get("conversion")
    if not isinstance(data, dict) or not isinstance(data.get("rows"), list):
        return ""
    out = ""
    for row in data["rows"]:
        if not isinstance(row, dict):
            continue
        source, result, inputs = (row.get(k) for k in ("source", "result", "inputs"))
        if not all(isinstance(d, dict) for d in (source, result, inputs)):
            continue
        if row.get("kind") == "money":
            basis = (f'편집 환산 · {result.get("amount")} × {result.get("scale")} {result.get("currency")} · '
                     f'1단위당 {inputs.get("rate")}원 · {inputs.get("date")} · {inputs.get("provider")} · '
                     f'{result.get("exact")}원 → {inputs.get("rounding")}원 단위 반올림')
        elif row.get("kind") == "time":
            basis = f'{inputs.get("purpose")} · {result.get("zone")} · {result.get("local")} → {result.get("kst")}'
        else:
            basis = (f'{result.get("unit")} × {result.get("factor")} → {result.get("target")} · '
                     '원문 유효숫자에 맞춰 반올림')
        where = f'{FIELD_NAMES.get(source.get("part"), "")} {source.get("start")}–{source.get("end")}'
        out += f"""<li><strong>원문 {e(source.get("text"))} → 병기 {e(result.get("display"))}</strong>
<p>원문 위치 {e(where)} · {e(basis)}</p><p>{e(row.get("reason"))}</p>
<p>{e(row.get("actor"))} · {e(row.get("at"))}</p></li>"""
    return f'<h3>저장한 병기와 산출 근거</h3><ul class="facts">{out}</ul>' if out else ""


def _conversion_panel(page, v):
    a, review = v["article"], v["review_state"]
    saved = _conversion_records(v["report"])
    if a.status not in OPEN or not v["choices"]:
        return saved or '<p class="hint">현재 대조한 본문에서 원문과 같은 통화·단위·시각 구간을 찾지 못했습니다.</p>'
    active = {row["start"] for row in review.report.get("conversion", {}).get("rows", [])}
    rounds = "".join(f'<option value="{n}">{int(n):,}원</option>' for n in ROUNDINGS)
    purposes = "".join(f'<option>{p}</option>' for p in PURPOSES)
    controls = {
        "unit": '<p class="hint">범위 양끝의 유효숫자에 맞춰 미터법으로 환산합니다.</p>',
        "time": f'<label>한국시각이 필요한 이유<select name="purpose" required><option value="">선택</option>{purposes}</select></label>',
        "money": f"""<div class="pair"><label>외화 1단위당 원화 환율<input name="rate" inputmode="decimal" required></label>
<label>기준일<input type="date" name="date" required></label></div>
<div class="pair"><label>환율 출처<input name="provider" maxlength="200" required></label>
<label>반올림 단위<select name="rounding" required><option value="">선택</option>{rounds}</select></label></div>""",
    }
    out = ""
    for choice in v["choices"]:
        label = e(choice.source.text)
        if choice.problem:
            out += f'<p class="hint"><strong>{label}</strong> · {e(choice.problem)}</p>'
            continue
        remove = choice.start in active
        action, button = ("remove", "병기 빼기") if remove else ("add", "계산해 병기")
        out += f"""<details><summary>{label} · {button}</summary>
<p class="cite">원문 {e(choice.sentence)}</p><form method="post" action="/conversion">
{page.hidden(id=a.id, revision=a.revision, review_token=review.token, start=choice.start, action=action)}
{"" if remove else controls[choice.kind]}
<label>원문 확인 내용과 판단 사유<input name="reason" maxlength="1000" required></label>
<p class="actions"><button class="plain">{button} 후 새 버전 저장</button></p></form></details>"""
    return saved + """<p class="hint">필요한 값만 선택하세요. 초안 수정은 먼저 저장하세요.
본문이나 원문이 바뀌면 기존 병기는 다시 확인해야 합니다. 근거를 바꾸려면 병기를 빼고 다시 추가하세요.</p>""" + out


def _decision(page: Page, v: dict, editing: bool, reason: str) -> str:
    article, receipt = v["article"], v["receipt"]
    ids = page.hidden(id=article.id, revision=article.revision)
    approver = page.role == "approver"
    lock = "" if approver else '<p class="hint">이 단계는 승인자 역할에서 할 수 있습니다. 화면 위에서 데모 역할을 바꾸세요.</p>'
    off = "" if approver else " disabled"
    if v["sent"]:
        return f'<p>모의 CMS에 <strong>초안</strong>으로 들어갔습니다. 공개된 글이 아닙니다.</p><p>모의 CMS 번호: <a href="/cms">{e(receipt["cms_article_id"])}</a></p>'
    if v["unresolved"]:
        cause = ERRORS.get(receipt["error_type"], "보내는 도중에 멈췄습니다. 글이 들어갔는지 확인해야 합니다.")
        return f"""<p class="stop">{e(cause)}</p><p><a href="/cms">모의 CMS</a>에서 이 기사가 들어갔는지 본 뒤 결과를 남겨 주세요. 확인 전에는 다시 보낼 수 없습니다.</p>{lock}
<form method="post" action="/reconcile" class="inline">{ids}<button name="found" value="no" class="plain"{off}>들어가지 않았음</button></form>
<form method="post" action="/reconcile" class="inline">{ids}<label for="cms_id">들어갔다면 모의 CMS 번호</label>
<input id="cms_id" name="cms_id" required{off}><button name="found" value="yes" class="plain"{off}>번호 기록</button></form>"""
    if article.status == "rejected":
        why = next((h.reason for h in reversed(v["history"]) if h.action == "reject"), "")
        return f'<p>반려된 기사입니다. 초안을 고치면 다시 검수할 수 있습니다.</p><blockquote>{e(why)}</blockquote>'
    if article.status == "approved" and not editing:
        reopen = f'<form method="post" action="/reopen">{ids}<button class="plain">승인 취소 후 근거 재검수</button></form>'
        if v["problems"]:
            return ('<p class="stop">전송 전 재검수가 필요합니다.</p><ul class="problems">'
                    + "".join(f"<li>{e(p)}</li>" for p in v["problems"]) + "</ul>" + reopen)
        return f"""<p>승인이 끝났습니다. 모의 CMS에는 초안 상태로만 들어갑니다.</p>{lock}
<form method="post" action="/send">{ids}<button{off}>모의 CMS에 초안으로 보내기</button></form>{reopen}"""
    if article.status == "approved":
        return "<p>수정하는 중입니다. 저장하면 승인이 풀리고 새 버전을 다시 검수합니다.</p>"
    blocked = bool(v["problems"])
    listed = '<p class="stop">아직 승인할 수 없습니다.</p><ul class="problems">' + "".join(
        f"<li>{e(p)}</li>" for p in v["problems"]) + "</ul>" if blocked else ""
    # Both buttons also submit the draft form, so unsaved typing is noticed, not lost.
    return f"""{listed}{lock}<p class="actions"><button form="draft" formaction="/approve"{" disabled" if blocked or not approver else ""}>이 버전 승인</button></p>
<label for="reason">반려하는 이유</label><textarea id="reason" name="reason" form="draft" rows="2"{off}>
{e(reason)}</textarea><p class="actions"><button class="danger" form="draft" formaction="/reject"{off}>반려</button></p>"""


def _rule_reason(reason):
    for name, label in RULE_FACTS.items():
        reason = reason.replace(name, label)
    return reason


def _selection(page: Page, v: dict) -> str:
    a, review = v["article"], v["review_state"]
    if a.status not in OPEN or not review.current:
        return '<p class="hint">현재 검수 중인 버전의 원문 대조를 마친 뒤 선별할 수 있습니다.</p>'
    values = review.candidate["values"]

    def flag(key):
        options = "".join(f'<option value="{value}"{" selected" if values.get(key) is choice else ""}>{label}</option>'
                          for value, choice, label in (("", None, "미확인"), ("yes", True, "예"), ("no", False, "아니요")))
        return f'<label>{RULE_FACTS[key]}<select name="{key}">{options}</select></label>'

    def count(key):
        return f'<label>{RULE_FACTS[key]}<input type="number" name="{key}" min="1" max="999999999" value="{e(values.get(key))}"></label>'

    ad = (flag("is_advertising") if v["item"].source_type != "domestic_press_release"
          else '<p class="hint">국내 보도자료는 광고 여부로 제외하지 않습니다.</p>')
    return f"""<form method="post" action="/selection">
{page.hidden(id=a.id, revision=a.revision, review_token=review.token)}
<p class="hint">원문과 근거를 확인하고 모르는 값은 비워 두세요. 선별을 바꾸면 번안 확인도 다시 해야 합니다.</p>
<div class="pair">{flag("mentions_korea")}{count("simultaneous_media_count")}</div>
<div class="pair">{flag("is_core_media")}{count("daily_view_rank")}</div>{ad}
<label>선별 근거와 판단 사유<textarea name="reason" rows="2" maxlength="1000" required></textarea></label>
<p class="actions"><button name="action" value="evaluate">선별 다시 판정</button>
<button name="action" value="exclude" class="danger">기사 후보에서 제외</button></p></form>"""


def _review_history(history) -> str:
    rows = ""
    for event in reversed(history):
        data = event["data"]
        if event["action"] == "selection":
            result = data["result"]
            label = DECISIONS[result["decision"]]
            values = ", ".join(f"{RULE_FACTS[k]} {('예' if v else '아니요') if type(v) is bool else v}"
                               for k, v in result["values"].items()
                               if k in RULE_FACTS and k != "source_type" and v is not None)
            basis = " · ".join(filter(None, (data["title"], values, _rule_reason(data["basis"]))))
        elif event["action"] == "note":
            original = data["original"]
            label = ("메모 정정 · " if original else "메모 추가 · ") + NOTE_LABELS[data["kind"]]
            basis = (f'{NOTE_LABELS[original[0]]} · {original[1]} → ' if original else "")
            basis += f'{data["sentence"]} · {data["span"]["text"]}'
        elif event["action"] == "warning":
            p = data["problem"]
            label = f'{FIELD_NAMES[data["field"]]} 표기·표현 예외 · {p["draft"]} · {p["code"]}'
            basis = data["text"] + " ← " + " / ".join(s["text"] for s in data["spans"])
        elif event["action"] == "remove_conversion":
            label = "본문 병기 취소"
            basis = f'버전 {data["previous_revision"]} · {data["source"]["text"]}'
        else:
            label = f'{FIELD_NAMES[data["field"]]} 번안 확인'
            basis = data["text"] + " ← " + " / ".join(s["text"] for s in data["spans"])
        rows += f"""<li><strong>버전 {event["revision"]} · {e(label)}</strong>
<p class="meta">{e(event["actor"])} {when(event["decided_at"])}</p>
<p>{e(basis)}</p><p>{e(event["reason"])}</p>{_policy(data["policy"]) if "policy" in data else ""}</li>"""
    return f'<ol class="facts">{rows}</ol>' if rows else '<p class="hint">아직 기록한 판단이 없습니다.</p>'


def _timeline(v: dict) -> str:
    reasons = [h.reason for h in v["history"] if h.action == "reject"]
    rows = ""
    for event in v["events"]:
        extra = ""
        if event["event_type"] == "rejected" and reasons:
            extra = f"<p>{e(reasons.pop(0))}</p>"
        elif event["event_type"] == "source_changed":
            extra = "<p>그전의 대조 결과와 승인은 더 이상 쓰지 않습니다.</p>"
        elif event["error_type"]:
            extra = f"<p>{e(ERRORS.get(event['error_type'], event['error_type']))}</p>"
        rows += f'<li>{when(event["occurred_at"])}<div><strong>{e(EVENTS[event["event_type"]])}</strong> <span>{e(event["actor_id"] or "자동")}</span>{extra}</div></li>'
    return f'<ol class="timeline">{rows}</ol>'


def article(page: Page, v: dict, *, typed: dict | None = None, mine: dict | None = None,
            edit: bool = False, reason: str = "", related: list[dict] | None = ()) -> str:
    a, notes = v["article"], v["notes"]
    editing = a.status in OPEN or ((edit or typed is not None) and not v["sent"] and not v["unresolved"])
    kept = ""
    if mine:
        kept = '<section class="panel kept"><h2>저장하지 못한 내 입력</h2><p>필요한 부분을 아래 최신 초안에 옮겨 적으세요.</p><dl class="read">' + "".join(
            f"<dt>{name}</dt><dd>{paragraphs(mine[key])}</dd>" for key, name in
            (*FIELD_NAMES.items(), ("category", "분류"), ("tags", "태그"))) + "".join(
            f"<dt>{label}</dt><dd>{e(mine['image'][k])}</dd>" for k, label in IMAGE_FIELDS.items()
            if mine["image"].get(k)) + "</dl></section>"
    flagged = any(x["event_type"] == "sensitive_flagged" and x["evidence_ref"] == f"revision:{a.revision}" for x in v["events"])
    alert = ""
    if notes.get("planted") and a.revision == 1:
        alert += '<p class="flash warn">대조 기능을 보여 주려고 수치와 이름을 일부러 틀리게 바꾼 초안입니다.</p>'
    if v["source_changed"]:
        alert += '<p class="flash bad">초안을 만든 뒤 원문이 바뀌었습니다.' + (" 이미 보낸 글이니 CMS 담당자에게 알려 주세요." if v["sent"] else " 새 원문과 다시 대조하기 전에는 보낼 수 없습니다.") + "</p>"
    candidate = notes.get("candidate", {})
    why = _rule_reason(candidate.get("reason", ""))
    news = f'<p class="meta">기사 후보 판단: {e(DECISIONS.get(candidate["decision"], "알 수 없음"))} ({e(why)})</p>' if candidate else ""
    sample = "일부 설정은 편집팀이 확정하기 전의 예시값입니다. " if notes.get("unconfirmed") else ""
    recheck = f'<form method="post" action="/recheck">{page.hidden(id=a.id, revision=a.revision, review_token=v["review_token"])}<button class="plain">다시 대조</button></form>' if a.status in OPEN else ""
    flag = '<p class="hint">이 버전은 민감 사안으로 표시되어 있습니다.</p>' if flagged else f"""<form method="post" action="/flag">{page.hidden(id=a.id)}<button class="plain">민감 사안으로 표시</button></form>
<p class="hint">무엇이 민감 사안인지는 편집팀 기준이 아직 없어 사람이 직접 표시합니다.</p>"""
    return f"""<p class="back"><a href="/">← 검수 목록</a></p>
<div class="head"><div><h1>{e(a.title)}</h1><p class="meta">{chip(STATES[v["state"]])}{chip(CHECKS[v["verification_status"]])}<span>버전 {a.revision}</span><span>최초 초안 · {e(_origin(notes))}</span></p>{news}</div>
<p class="jump"><a href="#h-source">원문 ↓</a> <a href="#h-facts">대조 결과 ↓</a> <a href="#decision">결정 ↓</a></p></div>{alert}{kept}
<div class="cols"><div class="stack"><section class="panel" aria-labelledby="h-draft"><h2 id="h-draft">기사 초안</h2>{_draft(page, v, typed, editing)}</section>
{_guidance(page, v)}
<section class="panel" id="conversion"><h2>본문 수치·한국시각 병기</h2>{_conversion_panel(page, v)}</section></div>
<div class="stack"><section class="panel" aria-labelledby="h-source"><h2 id="h-source">원문</h2>{_source(v)}</section>
<section class="panel" id="selection"><h2>기사 선별</h2>{news}{_selection(page, v)}</section>
<section class="panel" aria-labelledby="h-facts"><div class="head"><h2 id="h-facts">원문 대조 결과</h2>{recheck}</div>
<p class="hint">{sample}‘이상 없음’은 원문과 다른 점을 찾지 못했다는 뜻이지 사실이라는 뜻이 아닙니다.</p><p class="hint">먼저 초안을 저장하세요. 다시 대조하면 이전 검수 결과를 재확인해야 합니다.</p>{_checks(v, page)}
<h3>버전별 대조 이력</h3>{_check_history(v["checks"])}</section></div></div>
<div class="cols"><section class="panel" aria-labelledby="h-rel"><h2 id="h-rel">관련 기사 제안</h2>
<p class="hint">제목 단어가 겹쳐 자동으로 찾은 제안입니다. 같은 사안인지는 사람이 판단하세요.</p>{_related(related)}</section>
<section class="panel" aria-labelledby="h-cards"><h2 id="h-cards">사실 카드</h2><details><summary>원문에서 뽑은 사실 {len(notes.get("facts", []))}개 보기</summary>{_fact_cards(notes)}</details></section></div>
<div class="cols"><section class="panel" id="decision" aria-labelledby="h-dec"><h2 id="h-dec">결정</h2>{_decision(page, v, editing, reason)}</section>
<section class="panel" aria-labelledby="h-log"><h2 id="h-log">처리 기록</h2><h3>선별·번안·표기·표현 확인과 병기 취소</h3>{_review_history(v["review_state"].history)}{_timeline(v)}{flag}</section></div>"""


# --- other screens ---

def evidence(v: dict) -> str:
    a = v["article"]
    now = "지금 버전입니다." if a.revision == v["current"] else f"그 뒤 고쳐서 지금은 버전 {v['current']}입니다."
    changed = '<p class="hint">이 기사는 원문이 바뀐 적이 있습니다. 오른쪽 원문은 지금 저장된 것이라 이 버전을 대조할 때와 다를 수 있습니다.</p>' if v["source_changed"] else ""
    return f"""<p class="back"><a href="/history">← 기록·실패</a></p>
<div class="head"><div><h1>버전 {a.revision}의 검증 근거</h1><p class="meta">{now}</p></div>
<p class="jump"><a href="{e(link(a.id))}">기사 화면으로 가기</a></p></div>
<div class="cols"><section class="panel"><h2>버전 {a.revision} 초안</h2><dl class="read"><dt>제목</dt><dd class="big">{e(a.title)}</dd>
<dt>리드</dt><dd>{e(a.lead)}</dd><dt>본문</dt><dd>{paragraphs(a.body)}</dd><dt>요약</dt><dd>{e(a.summary)}</dd>
{_metadata_details(v["metadata"])}</dl></section>
<div class="stack"><section class="panel"><h2>원문</h2>{_source(v)}{changed}{_conversion_records(v["report"])}</section>
<section class="panel"><h2>원문 대조 결과</h2>{_checks(v)}<h3>이 버전의 대조 이력</h3>{_check_history(v["checks"])}<h3>이 버전의 선별·번안·표기·표현 확인</h3>{_review_history(v["decisions"])}</section></div></div>"""


def _alerts(alerts: tuple[list[dict], int], settings, checked_at: str | None, title_of) -> str:
    shown, total = alerts
    rows = ""
    for x in shown:
        name, more = e(title_of(x["article_id"])), ""
        if x["state"]:
            name = f'<a href="{e(link(x["article_id"]))}">{name}</a>'
        if x["revision"]:
            more = f'<p><a href="{e(evidence_link(x["article_id"], x["revision"]))}">버전 {x["revision"]}의 검증 근거 보기</a></p>'
        cause = f'<p>{e(ERRORS.get(x["error_type"], x["error_type"]))}</p>' if x["error_type"] else ""
        state = f'<span>지금 상태: {STATES[x["state"]][0]}</span>' if x["state"] else ""
        sent = "모의 알림으로 전달함" if x["delivery"] == "delivered" else "아직 전달하지 못함"
        rows += f"""<li>{when(x["occurred_at"])}<div><strong>{e(EVENTS.get(x["event_type"], x["event_type"]))}</strong><p>{name}</p>{cause}{more}
<p class="meta"><span>{sent}</span>{state}</p></div></li>"""
    body = f'<ol class="timeline">{rows}</ol>' if rows else '<p class="empty">알림이 없습니다.</p>'
    older = f"최근 {len(shown)}건만 보여 줍니다. " if total > len(shown) else ""
    sample = "" if settings.confirmed else "운영 담당자가 확정하기 전의 <strong>예시값</strong>입니다. "
    checked = f"마지막 확인 {when(checked_at)}." if checked_at else "아직 확인하지 않았습니다."
    return f"""<section class="panel"><h2>운영 알림 {total}건</h2>{body}
<p class="hint">{older}이 컴퓨터 안의 모의 알림이며 메신저나 이메일로 보내지 않습니다.</p>
<p class="hint">검수 대기 기준 {settings.review_wait_hours:g}시간, 확인 간격 {settings.check_every_minutes:g}분. {sample}<code>config/alerts.yaml</code>에서 바꿉니다. {checked}</p></section>"""


def _received_image(image):
    if not isinstance(image, dict):
        return "<dt>썸네일</dt><dd>표시할 정보 없음</dd>"
    return "".join(f"<dt>{IMAGE_FIELDS[k]}</dt><dd>{e(image.get(k))}</dd>"
                   for k in ("url", "caption", "credit", "alt"))


def cms(page: Page, drafts: list[dict], mode: str) -> str:
    buttons = "".join(f'<button name="mode" value="{k}" class="plain" aria-pressed="{"true" if k == mode else "false"}">{e(n)}</button>'
                      for k, n in MODES.items())
    rows = "".join(f"""<li class="panel"><div class="head"><h2>{e(d["payload"]["title"])}</h2>{chip(("초안", "wait"))}</div>
<p class="meta"><span>{e(d["cms_article_id"])}</span><span>{when(d["received_at"])}</span></p><p>{e(d["payload"]["lead"])}</p>
<details><summary>받은 내용 모두 보기</summary><dl class="read"><dt>본문</dt><dd>{paragraphs(d["payload"]["body"])}</dd>
<dt>요약</dt><dd>{e(d["payload"]["summary"])}</dd><dt>분류 번호</dt><dd>{e(d["payload"]["sectionId"])} (연습용)</dd>
<dt>태그</dt><dd>{e(", ".join(d["payload"].get("tags", ()))) or "없음"}</dd>
<dt>원문 출처</dt><dd>{e(", ".join(s["name"] for s in d["payload"]["sources"]))}</dd>
{_received_image(d["payload"].get("thumbnail"))}</dl></details></li>""" for d in drafts)
    return f"""<h1>모의 CMS</h1><p class="lede">보낸 기사가 초안으로 쌓이는 가짜 CMS입니다. 이 컴퓨터 안에만 저장됩니다.</p>
<section class="panel"><h2>전달 실패 연습</h2><form class="choices" method="post" action="/cms-mode">{page.hidden()}{buttons}</form>
<p class="hint">다음에 보내는 기사부터 적용됩니다. 데모를 다시 켜면 정상으로 돌아갑니다.</p></section>
<h2 class="section">받은 초안 {len(drafts)}건</h2>{f'<ul class="cards">{rows}</ul>' if rows else '<p class="empty">아직 받은 초안이 없습니다.</p>'}"""


def history(page: Page, failures: list[dict], events: list[dict], alerts, alert_settings,
            alerts_checked_at: str | None, title_of, known, sources: list[dict] | None) -> str:
    def rows(items):
        out = ""
        for x in items:
            name = e(title_of(x["article_id"]))
            if known(x["article_id"]):
                name = f'<a href="{e(link(x["article_id"]))}">{name}</a>'
            cause = f'<p>{e(ERRORS.get(x["error_type"], x["error_type"]))}</p>' if x["error_type"] else ""
            out += f'<li>{when(x["occurred_at"])}<div><strong>{e(EVENTS[x["event_type"]])}</strong> <span>{e(x["actor_id"] or "자동")}</span><p>{name}</p>{cause}</div></li>'
        return f'<ol class="timeline">{out}</ol>' if out else '<p class="empty">기록이 없습니다.</p>'
    outlets = ""
    if sources is None:
        outlets = "<li>수집 기록을 읽지 못했습니다. 이미 만든 초안은 그대로 있습니다.</li>"
    for x in sources or ():
        failed = x["last_status"] in ("failed", "partial")
        state = ("실패", "bad") if failed else ("정상", "ok") if x["last_status"] else ("아직 확인 안 함", "off")
        cause = f'<p>{e(SOURCE_ERRORS.get(x["last_error_type"], "수집하지 못했습니다."))} 연속 실패 {e(x["consecutive_failures"])}회</p>' if failed else ""
        outlets += f"""<li><div><strong>{e(x["name"])}</strong>{chip(state)}</div>{cause}
<p class="meta"><span>확인 {when(x.get("last_checked_at"))}</span><span>성공 {when(x.get("last_success_at")) if x.get("last_success_at") else "없음"}</span></p></li>"""
    return f"""<h1>기록·실패</h1><div class="cols"><div class="stack">{_alerts(alerts, alert_settings, alerts_checked_at, title_of)}<section class="panel"><h2>수집처 상태</h2>
<ul class="facts">{outlets}</ul><p class="hint">실패한 곳은 다음에 다시 확인합니다. 이미 받은 기사는 그대로 남아 있습니다.</p></section>
<section class="panel"><h2>처리 실패 {len(failures)}건</h2>{rows(failures)}</section></div>
<section class="panel"><h2>최근 처리 기록</h2>{rows(events)}</section></div>"""


def metrics(page: Page, total: dict, articles: list[tuple[str, dict]]) -> str:
    def pct(value):
        return "자료 없음" if value is None else f"{value * 100:.0f}%"
    def count(value, unit="건"):
        return "자료 없음" if value is None else f"{value}{unit}"
    durations = []
    rows = ""
    for title, m in articles:
        took = None
        if m["review_completed_at"]:
            took = (datetime.fromisoformat(m["review_completed_at"]) - datetime.fromisoformat(m["created_at"])).total_seconds()
            durations.append(took)
        sent = any(r["state"] == "succeeded" for r in m["receipts"])
        if m["errors_found"] is None:
            errors = "대조 안 됨"
        else:
            left = "모름" if m["errors_remaining"] is None else m["errors_remaining"]
            errors = f'{m["errors_found"]} · {m["errors_fixed"]} · {left}'
        views = [r["views"] for r in m["receipts"] if r["views"] is not None]
        rows += f"""<tr><th scope="row"><a href="{e(link(m["article_id"]))}">{e(title)}</a></th><td data-label="검수 시간">{span(took) if took is not None else "진행 중"}</td>
<td data-label="수정">{m["edits"]}회</td><td data-label="틀린 문장 발견·고침·남음">{errors}</td><td data-label="모의 전달">{"보냄" if sent else "안 보냄"}</td><td data-label="조회수">{count(sum(views) if views else None, "회")}</td></tr>"""
    average = span(sum(durations) / len(durations)) if durations else "자료 없음"
    tiles = "".join(f"<div><dt>{name}</dt><dd>{value}</dd></div>" for name, value in (
        ("들어온 기사", f'{total["articles"]}건'), ("평균 검수 시간", average), ("고친 기사 비율", pct(total["edit_rate"])),
        ("승인 비율", pct(total["approval_rate"])), ("반려 비율", pct(total["rejection_rate"])),
        ("처음부터 틀린 초안", "자료 없음" if total["first_drafts_wrong"] is None
         else f'{total["first_drafts_wrong"]}건 / {total["first_drafts_checked"]}건'),
        ("발견한 틀린 문장", count(total["errors_found"], "개")), ("고친 틀린 문장", count(total["errors_fixed"], "개")),
        ("남은 틀린 문장", count(total["errors_remaining"], "개")
         + (f' (대조 안 된 기사 {total["unchecked_articles"]}건 제외)' if total["unchecked_articles"] else "")),
        ("모의 CMS에 보냄", f'{total["mock_drafts_uploaded"]}건'),
        ("실제 공개", "연결 안 됨" if total["confirmed_publications"] is None else f'{total["confirmed_publications"]}건'),
        ("실제 조회수", "연결 안 됨" if total["views"] is None else f'{total["views"]}회')))
    return f"""<h1>지표</h1><p class="lede">이 데모에서 한 일만 셉니다. 승인·반려 비율은 결정 횟수로 계산합니다. 틀린 문장은 원문과 다르다고 나온 문장이며, 고친 뒤에도 기록이 남습니다.</p><dl class="tiles">{tiles}</dl>
<table><thead><tr><th>기사</th><th>검수 시간</th><th>수정</th><th>틀린 문장<br>발견 · 고침 · 남음</th><th>모의 전달</th><th>조회수</th></tr></thead><tbody>{rows}</tbody></table>"""


def message(title: str, text: str) -> str:
    return f'<h1>{e(title)}</h1><p class="lede">{e(text)}</p><p><a href="/">검수 목록으로 가기</a></p>'
