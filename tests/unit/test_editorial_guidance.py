"""Synthetic originals, anonymous notes, an injected client and a local CMS only."""
from dataclasses import replace
import json
from pathlib import Path
import shutil
from types import SimpleNamespace

import pytest
import yaml

from van_article_publishing_system.collection.handoff import CollectedItem
from van_article_publishing_system.generation.adapter import document_from_item
from van_article_publishing_system.generation.classify import classify
from van_article_publishing_system.generation.pipeline import load_settings, process
from van_article_publishing_system.generation.providers import AnthropicProvider
from van_article_publishing_system.processing.candidates import NewsEvidence
from van_article_publishing_system.verification.models import FIELDS
from van_article_publishing_system.web import pages
from van_article_publishing_system.web.desk import DeskError, EditorDesk
from van_article_publishing_system.web.pipeline import build_pipeline

CONFIG = Path(__file__).resolve().parents[2] / "config" / "ai_processing"
SETTINGS = load_settings(CONFIG)
ITEM = CollectedItem("story", "fixture", "합성 기관", "https://unit.test/story",
                     "2026-01-01T09:00:00+09:00", "수출 실적 발표",
                     "수출은 5% 증가했다. 매출은 3% 늘었다.", True, source_type="domestic_press_release")
REVIEW = {"unverified": ["<추가 확인> 전망치는 제외"], "notation_exceptions": ["약칭 표기 보류"]}
NOTES = {
    "R9": {"approved": True, "note": "합성 기준 가 · 증감을 먼저 쓴다."},
    "R4": {"approved": True, "note": "합성 기준 나 · 비교 기간을 짧게 쓴다."},
    "R6": {"approved": True, "note": "다른 분야 전용"},
    "R2": {"approved": False, "note": "미승인 메모"},
}


def settings_with_notes(tmp_path, confirmed=True, notes=NOTES):
    path = tmp_path / "private.yaml"
    path.write_text(yaml.safe_dump({"confirmed": confirmed, "references": notes}), encoding="utf-8")
    return load_settings(CONFIG, references_path=path)


def classify_item(**kwargs):
    return classify(document_from_item(replace(ITEM, **kwargs)), SETTINGS.categories)


@pytest.mark.parametrize(("title", "category"), [
    ("국회 법안 발의", "politics"), ("유엔 정상회담", "international"),
    ("Interest rates rise", "economy"), ("고고학과 역사", "humanities"),
    ("신간 소설 출간", "literature"), ("스포츠 축제", "other"),
    ("책임 소재 논의", None), ("Air travel", None), ("국회 금리", None),
])
def test_topics_independent_of_origin_and_type(title, category):
    local = classify_item(title=title, body_text="오늘 소식이다.")
    foreign = classify_item(title=title, body_text="오늘 소식이다.", source_type="foreign_media")
    assert local.category == foreign.category == category
    assert local.article_type == "press_release" and foreign.article_type == "foreign_adaptation"
    assert local.scores == foreign.scores
    assert local.status == ("normal" if category else "needs_review")
    if category:
        assert f"category:{category}" in SETTINGS.styles.select(category, local.article_type).applied


def test_distinct_body_terms_and_unknowns_are_explainable():
    result = classify_item(title="오늘 소식", body_text="국회에서 법안과 개정안을 다뤘다.", source_type="")
    assert result.category == "politics" and result.scores == {"politics": 3}
    assert result.article_type is None and result.type_status == "unknown"
    assert result.category_evidence["politics"] == {"title": [], "body": ["개정안", "국회", "법안"]}
    assert classify_item(title="오늘 소식", body_text="영화 영화 영화").category is None
    assert classify_item(title="데이터 센터 매출", body_text="수치는 10%, 20%, 30%.").type_status == "supported"


@pytest.mark.parametrize(("title", "body", "expected"), [
    ("[속보] 금리 인상", "원문이다.", "breaking"),
    ("오늘 소식", "단신: 금리가 올랐다.", "breaking"),
    ("Breaking news: rates", "원문이다.", "breaking"),
    ("[데이터] 연도별 수출", "원문이다.", "data"),
    ("수출 추이", "데이터로 본 수출 실적이다.", "data"),
    ("[데이터] 실적", "[단신] 수출 증가.", None),
])
def test_unavailable_formats_skip_model_and_remain_blocked(title, body, expected):
    provider, calls = fake_provider()
    doc = document_from_item(replace(ITEM, title=title, body_text=body, source_type="foreign_media"))
    result = process(doc, SETTINGS, provider)
    kind = result.classification
    assert kind.article_type == expected and kind.status == "needs_review"
    assert kind.type_status == ("unsupported" if expected else "ambiguous")
    assert kind.type_evidence["markers"] and "미지원" in kind.reason
    assert not calls and result.provider == "extractive-offline"
    assert result.evidence().status != "normal"
    assert all(not key.startswith("type:") for key in result.style.applied)


def test_mix_and_reference_weights_are_separate_from_scores(tmp_path):
    settings = settings_with_notes(tmp_path)
    assert settings.styles.category_mix == dict(politics=30, international=20, economy=30,
                                                 humanities=5, literature=5, other=10)
    assert settings.styles.reference_weights == {
        "politics": dict(R1=20, R2=50, R3=10, R4=10, R5=10),
        "international": dict(R2=40, R8=60), "economy": dict(R4=30, R9=70),
        "humanities": dict(R6=70, R7=30), "literature": dict(R6=30, R7=70),
        "other": dict(R1=40, R2=40, R9=20),
    }
    doc = document_from_item(ITEM)
    before = process(doc, settings).classification
    settings.styles.category_mix.update(economy=5, humanities=30)
    assert process(doc, settings).classification == before
    assert before.scores == {"economy": 8}
    assert not SETTINGS.styles.select("economy", "press_release").references
    assert not settings.styles.select(None, "press_release").references
    assert not settings_with_notes(tmp_path, False).styles.select("economy", "press_release").references
    partial = settings.styles.select("politics", "press_release")
    assert [(ref.id, ref.weight) for ref in partial.references] == [("R4", 10)]


@pytest.mark.parametrize("notes", [
    {"R4": {"approved": "false", "note": "잘못된 자료"}},
    {"R4": {"note": "승인 정보 누락"}}, {"R10": NOTES["R4"]}, {"이름": NOTES["R4"]},
])
def test_approval_cannot_be_guessed(tmp_path, notes):
    with pytest.raises(ValueError):
        settings_with_notes(tmp_path, notes=notes)


@pytest.mark.parametrize("bad", [
    "confirmed: false\nconfirmed: true\nreferences: {}",
    "confirmed: true\nreferences:\n  R9: {approved: false, approved: true, note: private-sample-note}",
    "confirmed: true\nreferences:\n  R9: {approved: false, note: private-sample-note}\n  R9: {approved: true, note: private-sample-note}",
    "confirmed: true\nreferences: {}\nextra: private-sample-note",
    "confirmed: true\nreferences: [private-sample-note",
])
def test_invalid_reference_file_stops_before_generation(tmp_path, bad, capsys):
    from van_article_publishing_system.generation.__main__ import main
    from van_article_publishing_system.web.__main__ import main as demo

    path = tmp_path / "notes.yaml"
    path.write_text(bad, encoding="utf-8")
    with pytest.raises(ValueError):
        build_pipeline(tmp_path, references_path=path)
    assert main(["tests/fixtures/ai_processing/articles.json", "--references", str(path)]) == 2
    assert demo(["--data", str(tmp_path), "--no-open", "--references", str(path)]) == 1
    logs = capsys.readouterr()
    assert "private-sample-note" not in logs.out + logs.err
    assert not list(tmp_path.glob("*.sqlite"))


def test_offline_reference_preview_is_opt_in(monkeypatch, capsys, tmp_path):
    from van_article_publishing_system.generation.__main__ import main

    monkeypatch.setenv("VAN_DRAFT_PROVIDER", "extractive")
    args = ["tests/fixtures/ai_processing/articles.json", "--json"]
    assert main(args) == 0
    assert all(not r["style"]["references"] for r in json.loads(capsys.readouterr().out))
    assert main([*args, "--references", "examples/editor_demo/style_references.yaml"]) == 0
    output = capsys.readouterr().out
    press, other, wire = json.loads(output)
    for row in (press, wire):
        assert row["style"]["references"] == [{"id": "R9", "weight": 70}]
        assert row["provider"] == "extractive-offline"
    assert not other["style"]["references"]
    assert "증감 수치 뒤에" not in output
    assert main([*args, "--references", str(tmp_path / "absent.yaml")]) == 2


@pytest.mark.parametrize("location", ["article", "review", "citation", "error"])
def test_provider_cannot_return_private_material_or_cite_it(tmp_path, location):
    from van_article_publishing_system.generation.providers import ProviderError

    note = NOTES["R9"]["note"]
    data = {field: [{"text": "수출은 5% 증가했다.", "sources": ["s1"]}] for field in FIELDS}
    if location == "article":
        data["title"][0]["text"] = note
    elif location == "review":
        data["review"] = {**REVIEW, "unverified": ["s1 " + note]}
    elif location == "citation":
        data["body"][0]["sources"].append("R9")

    def generate(request):
        if location == "error":
            raise ProviderError(note)
        return json.dumps(data)

    provider = SimpleNamespace(name="stub", generate=generate)
    result = process(document_from_item(ITEM), settings_with_notes(tmp_path), provider)
    assert not result.draft and not result.review
    assert note not in str(result.to_dict())
    assert "generation_failed" in {f.code for f in result.report.findings}


@pytest.mark.parametrize("change", ["invalid_total", "bool_weight", "missing_category", "unknown_id"])
def test_invalid_policy_stops_loading(tmp_path, change):
    config = tmp_path / "config"
    shutil.copytree(CONFIG, config)
    path = config / "editorial.yaml"
    policy = yaml.safe_load(path.read_text(encoding="utf-8"))
    if change == "invalid_total":
        policy["category_mix"]["economy"] = 99
    elif change == "bool_weight":
        policy["reference_weights"]["other"] = {"R1": True, "R2": 99}
    elif change == "missing_category":
        policy["reference_weights"].pop("politics")
    else:
        policy["reference_weights"]["other"] = {"outside": 100}
    path.write_text(yaml.safe_dump(policy), encoding="utf-8")
    with pytest.raises(ValueError):
        load_settings(config)


def fake_provider(review=REVIEW):
    calls = []

    def create(**request):
        calls.append(request)
        sentences = json.loads(request["messages"][0]["content"])["source_sentences"]
        # Each claim has a real, checkable citation. The client never opens a socket.
        data = {field: [{"text": s["text"], "sources": [s["id"]]}]
                for field, s in zip(FIELDS, [sentences[0], sentences[1], sentences[-1], sentences[1]])}
        data["review"] = review
        return SimpleNamespace(stop_reason="end_turn", content=[
            SimpleNamespace(type="text", text=json.dumps(data))])

    return AnthropicProvider(client=SimpleNamespace(messages=SimpleNamespace(create=create))), calls


def test_unclassified_legacy_input_still_checks_injected_output_without_references():
    item = replace(ITEM, title="오늘 소식", source_type="")
    provider, calls = fake_provider()
    result = process(document_from_item(item), SETTINGS, provider)
    assert result.classification.status == "needs_review"
    assert result.style.applied == ("default",) and result.report.checked_claims == 4
    request, = calls
    assert "style_references" not in json.loads(request["messages"][0]["content"])
    assert "자리표시" not in request["system"]


def test_foreign_guidance_and_partial_approval_reach_injected_client(tmp_path):
    item = replace(ITEM, title="국회 법안", source_type="foreign_media")
    provider, calls = fake_provider()
    result = process(document_from_item(item), settings_with_notes(tmp_path), provider)
    request, = calls
    system = request["system"]
    for term in ("직접인용", "요약·의역", "가상 취재", "추정·계획", "원 매체", "한국 독자", "발의", "병기"):
        assert term in system
    assert "발표 기관" not in system and item.title not in system
    data = json.loads(request["messages"][0]["content"])
    assert data["classification"] == result.classification.to_dict()
    assert data["classification"]["type_evidence"]["source_type"] == "foreign_media"
    assert data["style_references"] == [{"id": "R4", "weight": 10, "note": NOTES["R4"]["note"]}]
    assert NOTES["R4"]["note"] not in system
    assert "미승인 메모" not in str(data) and "다른 분야 전용" not in str(data)
    assert "category_mix" not in data and "reference_weights" not in data
    assert result.review == REVIEW


@pytest.mark.parametrize("review", [None, {}, {**REVIEW, "body": []},
                                     {**REVIEW, "unverified": "문장"}, {**REVIEW, "notation_exceptions": [1]}])
def test_invalid_notes_fail_closed(review):
    result = process(document_from_item(ITEM), SETTINGS, fake_provider(review)[0])
    assert result.draft is None and result.status == "needs_review"


def make_desk(tmp_path, item):
    pipeline = build_pipeline(tmp_path)
    pipeline.settings = settings_with_notes(tmp_path)
    pipeline.news_evidence[item.original_url] = NewsEvidence(
        mentions_korea=True, simultaneous_media_count=2, is_core_media=False, is_advertising=False)
    pipeline.provider, calls = fake_provider()
    desk = EditorDesk(tmp_path / "review.sqlite", pipeline)
    assert desk._draft(item) == "drafted"
    return desk, calls


def test_guidance_to_checked_article_and_only_public_text_to_mock_cms(tmp_path):
    desk, calls = make_desk(tmp_path, ITEM)
    request, = calls
    assert "기관의 주장" in request["system"] and "비교 기간" in request["system"]
    assert "재인용" not in request["system"]
    assert "review" in request["output_config"]["format"]["schema"]["required"]
    data = json.loads(request["messages"][0]["content"])
    assert [(r["id"], r["weight"]) for r in data["style_references"]] == [("R9", 70), ("R4", 30)]
    saved = desk.pipeline.results.latest("story")
    assert saved["review"] == REVIEW and set(saved["article"]) == set(FIELDS)
    assert saved["classification"] == data["classification"]
    assert saved["classification"]["category_evidence"]["economy"]["body"] == ["매출", "수출"]
    assert all(c["spans"] and c["status"] == "normal" for c in saved["claims"])
    assert "합성 기준" not in str(saved)
    desk = EditorDesk(desk.ws.db_path, desk.pipeline)
    view = desk.view("story")
    assert view["report"]["classification"] == saved["classification"]
    assert view["notes"]["generation"]["review"] == REVIEW
    assert "합성 기준" not in str(view["notes"])
    page = pages.article(pages.Page("editor", "", "/", desk.pipeline), view)
    for text in ("보도자료 전환", "수출", "R9 70%", "약칭 표기 보류", "&lt;추가 확인&gt;", "핵심 주장 근거"):
        assert text in page
    assert "<추가 확인>" not in page
    desk.save("story", 1, "editor", saved["article"], "경제", "")
    with pytest.raises(DeskError):
        desk.send("story", 1, "approver")
    desk.approve("story", 1, "approver")
    assert desk.send("story", 1, "approver").simulated
    payload = desk.cms.drafts()[0]["payload"]
    assert payload["sectionId"] == 9001 and payload["status"] == "draft"
    assert {key: payload[key] for key in FIELDS} == saved["article"]
    for private in ("추가 확인", "약칭 표기", "합성 기준", "R9", "review", "classification", "claims"):
        assert private not in str(payload)


def test_unavailable_format_survives_recheck_and_source_revision(tmp_path):
    desk, calls = make_desk(tmp_path, replace(ITEM, title="[단신] 수출 실적"))
    assert not calls
    desk.save("story", 1, "editor", desk.pipeline.results.latest("story")["article"], "경제", "")
    desk.recheck("story", 1, "editor")
    view = desk.view("story")
    assert view["notes"]["candidate"]["decision"] == "candidate"
    assert view["report"]["general"][0]["code"] == "unsupported_type"
    with pytest.raises(DeskError):
        desk.approve("story", 1, "approver")
    assert not desk.cms.drafts()
    assert desk._source_changed(replace(ITEM, title="국회 법안 발의"))
    view = desk.view("story")
    assert view["report"]["classification"]["category"] == "politics"
    assert view["notes"]["generation"]["classification"]["category"] == "economy"
    assert view["report"]["guidance"]["title_max_chars"] == 40
    assert view["notes"]["generation"]["style"]["title_max_chars"] == 35
    page = pages.article(pages.Page("editor", "", "/", desk.pipeline), view)
    assert "이번 대조의 작성 지침" in page and "발의·의결" in page and "퍼센트포인트" in page
    assert not calls and not view["can_send"]
