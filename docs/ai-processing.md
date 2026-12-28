# AI 처리: 사실 카드·분류·초안·검증 (#16~#22)

> 상태: 담당자가 재사용하거나 버릴 수 있는 **초안**. 설정값은 모두 샘플이며 편집부가 확정한 기준이 아니다.

## 흐름

```mermaid
flowchart LR
    A[수집 항목] --> B[사실 카드 #16] --> D[초안 생성 #19]
    A --> C[분류 #17] --> S[작성 가이드 #18] --> D
    D --> N[표기 통일 #20] --> V[원문 대조 #21] --> E[편집 검수]
    N --> X[표현 탐지 #22] --> E
```

| 이슈 | 코드 | 설정 (`config/ai_processing/`) |
| --- | --- | --- |
| #16 | `generation/facts.py`, `verification/extract.py`, `verification/entities.py` | `lexicon.yaml` |
| #17 | `generation/classify.py` | `categories.yaml` |
| #18 | `generation/style.py` | `styles.yaml` |
| #19 | `generation/providers.py`, `pipeline.py`, `store.py` | 없음 |
| #20 | `verification/names.py` | `names.yaml` |
| #21 | `verification/checks.py` | `lexicon.yaml` |
| #22 | `verification/expressions.py` | `expressions.yaml` |

`verification`은 `generation`을 import하지 않는다. 다만 숫자·이름 추출 코드(`extract.py`, `entities.py`)는 사실 카드와 검증이 함께 쓰므로, 추출 버그는 양쪽에 영향을 준다. 검증은 사실 카드가 아니라 원문과 직접 비교한다.

## 실행

macOS

```sh
uv venv -p 3.11 && uv pip install -e '.[dev]'
.venv/bin/python -m van_article_publishing_system.generation tests/fixtures/ai_processing/articles.json
.venv/bin/python -m pytest -q
```

Windows (PowerShell)

```powershell
uv venv -p 3.11; uv pip install -e '.[dev]'
.venv\Scripts\python -m van_article_publishing_system.generation tests\fixtures\ai_processing\articles.json
.venv\Scripts\python -m pytest -q
```

`--json`은 전체 결과를, `--db 파일`은 SQLite 저장을 켠다. 저장 결과에 원문 전체는 넣지 않지만 근거 문장은 들어가므로 커밋하지 않는다.

```python
from van_article_publishing_system.generation.adapter import document_from_item
from van_article_publishing_system.generation.pipeline import load_settings, process

result = process(document_from_item(item, source_name="출처 이름", full_text=text), load_settings())
result.status                 # normal / needs_review / error
result.article_fields()       # title, lead, body, summary
result.evidence()             # editorial.review_query.Evidence (PR #30 필요)
result.to_dict()              # 화면·저장용 JSON (경고 위치 포함)
```

`item`은 `NormalizedFeedItem`이나 같은 이름의 키를 가진 dict다. 게재 시각에 시간대가 없으면 추측하지 않고 확인 필요로 처리한다.

## 초안 생성기

- **기본값 `extractive-offline`**: 원문 문장을 골라 그대로 옮긴다. AI가 쓴 기사가 아니며, 새 문장을 만들거나 번역하지 않는다. 외신은 영어 그대로 남아 확인 필요가 된다. 원문을 그대로 옮기므로 결과물의 이용 권한은 따로 확인해야 한다.
- **선택 `anthropic`**: `pip install anthropic` 후 `VAN_DRAFT_PROVIDER=anthropic`, `ANTHROPIC_API_KEY`를 설정한다. 모델은 `VAN_DRAFT_MODEL`로 바꾼다(기본 `claude-opus-5-6`, 30일 데이터 보관 조건 있음). **유료이고 원문을 외부 회사로 보낸다.** 실제 호출은 한 번도 하지 않았고 가짜 클라이언트로만 시험했다.
- 다른 모델은 `name`과 `generate(request) -> JSON 문자열`만 구현하면 된다.

생성기는 문장마다 근거 문장 번호를 적어야 한다. 위치 정보는 코드가 붙인다. JSON 오류, 빠진 항목, 호출 실패, 응답 거절은 모두 초안 없음 + `needs_review`가 된다.

## 인물·기관 추출

한국어와 영어 모두 단어 목록과 패턴만 쓴다. 외부 접속이나 추가 패키지는 없다. 각 항목의 `detail.certain`은 다음 뜻이다.

- `true`: 글 안에 근거가 있다. 직함("Mayor John Carter", "김가나 대표"), 역할("배우 정하늘", "씨"), 기관 접미사("Acme Corporation", "예시은행"), 흔한 영어 이름, 또는 같은 글의 다른 곳에서 확인된 이름.
- `false`: 이름처럼 생겼을 뿐이다("박하늘은 웃었다", "Zorin Quell said"). 검증에서도 이것만으로는 `error`를 내지 않고 확인 필요로 둔다.

직함·역할·지명·제품 낱말은 `lexicon.yaml`에서 고친다. 편집 화면의 사실 카드는 아직 `certain`을 표시하지 않는다.

지어낸 문장으로 잰 결과다(종류·글자·위치가 모두 맞아야 정답). 다시 재려면 `python tests/unit/entity_eval.py`를 실행한다.

| 문장 묶음 | 이전 정밀도 / 재현율 | 이후 전체 | 이후 `certain`만 |
| --- | --- | --- | --- |
| 규칙 조정용 한국어 24문장 | 0.82 / 0.47 | 1.00 / 1.00 | 1.00 / 0.84 |
| 규칙 조정용 영어 21문장 | 0.00 / 0.00 | 1.00 / 1.00 | 1.00 / 1.00 |
| 확인용 한국어 26문장 | 0.69 / 0.47 | 0.86 / 1.00 | 0.94 / 0.89 |
| 확인용 영어 22문장 | 0.00 / 0.00 | 0.93 / 0.88 | 0.93 / 0.81 |

확인용 문장의 점수를 보고 규칙을 고치지는 않았다. 그러나 문장과 규칙을 같은 작성자가 만들었고 수가 적으므로 **실제 기사의 성능으로 볼 수 없다.** 실제 기사에서는 더 낮을 것으로 예상해야 한다.

## 판정 기준

- `normal`: 근거 문장을 그대로 옮겼거나 모든 검사를 통과했다. **"불일치를 찾지 못함"이지 "사실"이라는 뜻이 아니다.**
- `needs_review`: 확인할 수 없다. 근거 없음, 새로운 표현, 유보 표현 누락, 여러 문장 결합, 주체·대상 변경, 날짜 보충, 외국어 원문, 지시문 의심 등.
- `error`: 원문과 어긋난다. 없는 수치·날짜·인명·기관명, 바뀐 단위·직함·인용문·발언자, 반대 표현, 금칙 표현.

분류 결과의 상태는 `result.classification.status`에 따로 있고 전체 상태에는 넣지 않는다. 문체 길이 경고는 `info`라 발행을 막지 않는다. 기존 검수 계약에는 경고 항목이 없어서 경고 문구를 `FactCard.evidence` 뒤에 붙인다.

표기 통일은 큰따옴표 안을 바꾸지 않으며, 조사(은/는, 이/가 등)를 새 이름에 맞춘다. 한 별칭이 둘 이상을 가리키면 바꾸지 않고 알린다.

검증기가 읽지 못하는 문자(한자, ①, ▲, 물음표, 이모지 등)가 근거 문장에 없이 초안에만 있거나 수치 앞 부호가 달라지면 확인 필요로 처리한다. `평일`, `일부`, `영하`처럼 빠지면 뜻이 넓어지는 말은 `lexicon.yaml`의 `hedges`에서 관리한다.

## 원문 속 지시문(프롬프트 인젝션)

원문은 프롬프트의 규칙 부분에 넣지 않고 JSON 데이터로만 보낸다. 의심 문장은 생성기에 보내지 않고 기사 전체를 확인 필요로 둔다. 패턴 목록은 쉽게 우회되므로 실제 방어선은 출력 검증과 편집자 승인이다.

## 확인된 오탐 (맞는 문장인데 멈춤)

| 예 | 원인 |
| --- | --- |
| "12.5% 증가" → "12.5% 늘어난" | 동의어 사전이 없음 |
| "완공될 예정이며 1500명을 고용한다" → "1500명을 고용한다" | 다른 절의 '예정'까지 요구 |
| "가결됐다" → "통과했다", "열고" → "열었다" | 짧은 어간·동의어 비교 불가 |
| "개정안이 가결됐다" → "국회는 개정안을 가결했다" | 피동·능동 전환을 역할 변경으로 판단 |
| 수치 순서를 바꾼 문장 | 기준값·결과값 뒤바뀜과 구분 불가 |
| 공정거래위원회 → 공정위 | 약칭이 표기 사전에 없으면 확인되지 않는 표현 |
| "20곳" → "20개" | 단위 변경(`error`) |

LLM이 자유롭게 고쳐 쓴 문장은 상당수가 확인 필요로 나올 것이다. 실제 기사로 오탐률을 재지 않았다.

## 놓칠 수 있는 것

- 한 문장 안에서 단어를 모두 재사용하면서 뜻만 바꾼 경우의 일부
- 원문 자체의 오류, 동명이인, 원문에 있지만 기사에서 빠진 중요한 사실
- 직함·역할이 없고 '이지원', '서진기'처럼 일반 명사와 끝 글자가 같은 인명, 두 글자 이름은 사람으로 표시되지 않을 수 있다(원문에 없는 이름이면 '확인되지 않는 표현'으로 잡힘)
- 한글로 옮긴 외국 이름("존 카터 시장")은 표기 사전에 없으면 인물로 잡지 못하고 영어 원문과 대조하지도 못한다. 이런 초안은 '원문과 언어가 다름'으로 항상 확인 필요가 된다
- "지난달", "오늘" 같은 상대 날짜가 발행 시점에 맞는지
- 외국어 원문의 문장 의미. 숫자·날짜·사전에 있는 이름만 비교한다

## 편집부·팀이 정할 것

모든 설정 파일은 `confirmed: false`이고, 이 상태에서도 샘플 규칙은 **적용된다**. 결과의 `unconfirmed_config`에 미확정 파일이 나온다. 확정하면 값을 바꾸고 `confirmed: true`로 고친다.

1. 분야 목록과 핵심어, 분량·문체 가이드, 참고 기사
2. 인명·기관명 표기 사전 (현재는 가상의 이름만 있음)
3. 금칙·미확인·단정 표현과 심각도
4. 미확정 설정으로 만든 초안의 업로드를 막을지
5. 유료 모델 사용 여부, 비용, 원문을 외부로 보내도 되는지
