# AI 처리: 사실 카드·분류·초안·검증 (#16~#22)

> 자동 테스트는 합성 예시와 대역 모델로 실행한다. 설치된 로컬 모델 실습은 별도 선택 사항이다. 분류 규칙과 작성 기준은 편집 검토 전이며, 실제 참고 자료는 포함하지 않는다.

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
| #18 | `generation/style.py`, `generation/providers.py` | `styles.yaml`, `editorial.yaml` |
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

## 분야와 유형 판정 (#17)

`classification`은 제목과 본문에서 찾은 핵심어를 `category_evidence`에, 등록된 출처 유형과 형식 표지를 `type_evidence`에 기록한다. 두 판정을 각각 `category_reason`과 `type_reason`으로 설명한다. 외신에서 가져온 경제 기사는 분야가 경제이고 유형이 외신 번안이다.

- 분야는 정치·국제·경제·인문학·문학/책·나머지 중에서 고른다. 각 핵심어는 제목에서 3점, 본문에서 1점으로 각각 한 번만 센다. 1위가 3점 미만이거나 2위와 2점 미만 차이면 `category=null`로 검토를 요청한다. 나머지(`other`)도 과학·사회·문화 등 구체적인 단서가 있어야 한다.
- 유형은 `foreign_media`이면 외신 번안, `domestic_press_release`이면 보도자료 전환을 기본으로 한다. 제목이나 본문 첫머리의 명시적인 속보·단신 또는 데이터 기사 표지를 우선한다. 숫자 개수나 외국어만으로 유형을 추측하지 않는다.
- `type_status`가 `unsupported`(속보·단신, 데이터 기사) 또는 `ambiguous`(형식 표지 충돌)이면 지정 생성기를 건너뛰고 검수용 원문 발췌만 만든다. 재대조 때도 경고가 유지되어 승인·전송할 수 없다. 등록 유형과 형식 표지가 모두 없으면 `unknown`으로 기록한다. 이 경우 기존 생성기에 유형 지침을 붙이지 않으며, 편집 화면의 출처·선별 확인은 그대로 필요하다.
- 현재 판정은 규칙 기반이라 복합어·중의어와 표지가 없는 형식을 놓칠 수 있다. 원문 수정 후 재대조하면 새 분류와 최초 생성 기준을 따로 표시한다. CMS 분류는 편집자가 직접 고른다. 기존 모의 분류와 번호도 유지한다.

## 작성 지침과 참고 자료 (#18)

`editorial.yaml`의 `category_mix`는 정치 30%, 국제 20%, 경제 30%, 인문학 5%, 문학/책 5%, 나머지 10%의 편집 참고 비중이다. 분류 점수, 후보 선정, 생성량과 무관하다. `reference_weights`는 분야 안에서 익명 ID별 문체 메모를 참고할 비중이다. 각 합계는 100이어야 한다.

`styles.yaml`의 공통·유형·분야 지침을 차례로 합친다. 모델 요청의 시스템 메시지에는 직접인용과 요약 구분, 가상 취재 금지, 추정·계획 보존과 분야·유형 지침을 넣는다. 원문과 분류 근거, 승인된 문체 메모는 JSON 데이터로만 보낸다. 문체 메모는 사실 근거로 쓸 수 없다. 기본 발췌기는 분량 규칙만 사용하며 번안이나 문체 적용을 수행하지 않는다.

기본 참고 자료는 비어 있다. 사용 권한과 모델 전달 범위를 확인한 편집자가 저장소 밖에서 별도로 관리하는 짧은 메모만 `load_settings(references_path=path)` 또는 생성 CLI와 웹 데모의 `--references 파일`로 명시해 읽는다. 파일 형식 예시는 합성 값이다.

```yaml
confirmed: true
references:
  R9: {approved: true, note: "합성 예시 · 비교 기간을 먼저 쓴다."}
  R4: {approved: false, note: "합성 예시 · 검토 중"}
```

파일의 `confirmed`와 개별 `approved`가 모두 참이고 선택 분야의 가중치가 있는 항목만 사용한다. 위 예시의 경제 기사는 R9의 70%만 전달하고 남은 비중을 재배분하지 않는다. 결과의 `style.references`에는 선택된 ID와 비중만 남긴다. 이 설정은 사용 권한 자체를 검증하지 않는다. 원자료·실명·공유 링크는 파일에 넣지 않는다.

### 승인 자료를 받기 전후의 오프라인 점검

의존성을 설치한 뒤 저장소 루트에서 실행한다. 아래 첫 명령은 생성기 환경 설정과 관계없이 발췌만 사용한다. 두 번째 명령은 웹 편집 서버와 생성기 대역으로 요청과 편집 후 결과를 대조한다.

```sh
VAN_DRAFT_PROVIDER=extractive .venv/bin/python -m van_article_publishing_system.generation tests/fixtures/ai_processing/articles.json --references examples/editor_demo/style_references.yaml --json
VAN_DRAFT_PROVIDER=extractive .venv/bin/python -m pytest -q tests/unit/test_editorial_guidance.py tests/unit/test_draft_evidence.py tests/e2e/test_editor_demo.py::test_guide_request_and_edited_evidence_through_desk
```

1. 합성 기사의 첫째·셋째 결과에서 `style.applied`의 유형이 각각 보도자료 전환과 외신 번안인지 본다. 두 기사 모두 경제 지침으로 제목 상한은 35자다. `style.references`에는 R9 70%만 남는다. 이는 선택 결과이며 발췌기에는 메모를 전달하지 않는다.
2. 실제로 승인된 파일을 받으면 첫 명령의 `--references` 경로만 바꾼다. 분야별로 `editorial.yaml`과 ID·비중을 대조한다. 미지정 또는 파일 승인값이 거짓이면 메모가 선택되지 않는다. 없는 파일, 중복 키, 미등록 ID, 잘못된 승인 형식, 공백뿐이거나 500자를 넘는 메모는 생성을 시작하기 전에 거부한다.
3. 모델을 사용하는 환경에서는 선택한 메모도 모델에 전달된다. 승인 범위를 먼저 확인한다. 모델이 선택된 메모 전문을 기사나 검수 메모에 그대로 돌려주거나 메모 ID를 문장 근거로 쓰면 초안을 등록하지 않는다. 일부만 인용하거나 바꿔 쓴 표현은 사람이 확인해야 한다.

### 검수용 정보와 전송 범위

- 모든 주장에 `sources`로 원문 문장 번호를 붙인다. 검증기는 이를 원문 구간으로 연결해 `claims`에 저장한다. 근거가 없는 문장과 수치·인용 오류는 기존 대조 절차에서 차단한다.
- 모델은 공개 문장 밖의 `review.unverified`에 미확인 사항을, `review.notation_exceptions`에 표기 예외와 사유를 반환한다. 편집 화면에서 최초 초안의 검수 메모로 표시하며 기존 대조 결과나 승인을 변경하지 않는다. 네 기사 필드만 반환하는 기존 생성기도 읽는다. 메모가 있으면 두 문자열 배열의 형식을 검사한다.
- 로컬 결과 DB와 검수 기록에만 분류·작성 기준·메모를 보관한다. 모의 CMS에 넘기는 기사 텍스트는 제목·리드·본문·요약뿐이다. 기존 승인 메타데이터와 출처, 편집자가 선택하고 검증한 본문 병기 처리는 유지한다. 새 필드가 없는 과거 기록은 이전 표시 방식을 사용한다.

오프라인 검증은 `python -m pytest -q tests/unit/test_editorial_guidance.py`로 실행한다. 대역 클라이언트에서 모델 요청과 응답 형식, 원문 근거, 재시작 뒤 검수, 승인 전 차단과 승인 후 모의 CMS 전달까지 확인한다. 실제 모델의 지침 준수율이나 실제 기사 분류 정확도를 측정하지 않았다.

## 초안 생성기

- **기본값 `extractive-offline`**: 원문 문장을 골라 그대로 옮긴다. AI가 쓴 기사가 아니며, 새 문장을 만들거나 번역하지 않는다. 외신은 영어 그대로 남아 확인 필요가 된다. 원문을 그대로 옮기므로 결과물의 이용 권한은 따로 확인해야 한다.
- **로컬 Ollama**는 [웹 데모 실행 옵션](editor-demo.md#설치된-로컬-모델로-초안-만들기)으로 선택한다. 별도 JSON 처리 CLI에서는 `VAN_DRAFT_PROVIDER=ollama`와 `VAN_DRAFT_MODEL=gemma4:12b`처럼 두 값을 모두 지정한다. 모델 이름은 로컬의 소문자 `이름:태그` 형식만 지원한다. 기본 모델 선택이나 다운로드는 없다.
- **선택 `anthropic`**: `pip install anthropic` 후 `VAN_DRAFT_PROVIDER=anthropic`, `ANTHROPIC_API_KEY`를 설정한다. 모델은 `VAN_DRAFT_MODEL`로 바꾼다(기본 `claude-opus-5-6`, 30일 데이터 보관 조건 있음). **유료이고 원문을 외부 회사로 보낸다.** 실제 호출은 한 번도 하지 않았고 가짜 클라이언트로만 시험했다.
- 다른 모델은 `name`과 `generate(request) -> JSON 문자열`만 구현하면 된다.

생성기는 문장마다 근거 문장 번호를 적어야 한다. 위치 정보는 코드가 붙인다. JSON 오류, 빠진 항목, 호출 실패, 응답 거절은 모두 초안 없음 + `needs_review`가 된다.

### 로컬 요청과 저장

- 신뢰하는 로컬 Ollama가 필요하다. HTTP 연결은 `127.0.0.1:11434`로 고정하고 프록시나 리디렉션을 사용하지 않는다. 매 요청 전에 `/api/show`에 모델 이름만 보내 GGUF 형식과 모델 구조를 확인한다. 원격 모델 표시가 있거나 가중치 정보를 확인하지 못하면 기사 데이터를 보내지 않는다. 로컬 서버 자체의 동작을 격리하는 기능은 없다.
- `/api/chat`에 작성 지침과 JSON 데이터(출처명, 분류, 번호를 붙인 원문 문장, 사실 카드)를 구분해 보낸다. 의심 지시문을 제외한 문장 ID만 근거로 허용한다. 모델 응답에 네 기사 항목과 검수용 두 배열이 있어야 한다. 완료되지 않은 응답, 잘못된 JSON, 문장별 근거 누락·미등록 ID 등은 발췌로 대체하지 않는다.
- `published_at`은 출처 기록과 검수 화면에 보존하고 모델 요청에서는 제외한다. 기사 날짜의 근거는 인용한 제목·본문 문장이다. 게시일과 일치하더라도 원문에 없는 날짜는 오류, 일부 날짜를 보충하거나 다른 문장에만 있는 날짜는 확인 필요로 둔다. 한국어 날짜 바로 뒤에 붙은 일부 표현으로 일정과 발언·발표의 역할이 서로 바뀌면 `date_role_changed`를 표시한다. 문맥이나 상대 날짜까지 판정할 수는 없다.
- 생산 가능량을 실적으로 단정하면 `capacity_as_output`, 명시된 실적을 생산 능력으로 바꾸면 `output_as_capacity`, 인식한 기준 기간이 달라지면 `capacity_period_changed`로 표시한다. 영어 box·boxes와 한국어 상자·박스, up to와 최대를 대응시킨다. 퍼센트와 퍼센트포인트도 구별한다. 사람 수처럼 다른 수치까지 생산량으로 읽지 않도록 다음 수치 앞에서 서술어 대조를 끊는다.
- 영문 발언·보도를 한국어로 옮길 때 전달 표현이 보이지 않으면 `attribution_unclear`로 표시한다. 단위가 일치하거나 한국어 근거를 같이 인용해도 번안의 의미는 별도 검토한다. 지시어의 문맥은 문구가 반복될 때도 원문의 실제 구간 순서로 대조한다.
- 날짜·시각의 ‘부터’와 ‘까지’(영문 from, by, until, through 포함), 시각 앞뒤의 지원 도시·UTC 표기, 병기 기능에서 인식하는 외화·거리 단위의 누락을 살핀다. ‘일부터’의 첫 두 글자는 범위를 제한하는 ‘일부’로 세지 않는다. 게시 시각이 불완전하면 출처란에 원본 표기가 있을 때 함께 보여 준다. 원본 표기로 시각을 추정하지 않는다.
- 이 검사는 수량과 서술어가 멀리 떨어져 있거나 여러 절에 걸친 경우, 기간당 수량, 생략된 주체, 말바꿈의 의미를 확정할 수 없다. 경고 수를 승인 기준으로 사용하지 않는다.
- 원문의 미확정·표기 관련 단어를 찾아 `review_candidates`에 문장 번호와 분류 후보를 넣는다. 의심 지시문은 제외한다. 후보를 모델 답변에 합치지 않고 화면에서 별도 대조한다. 번호만 있는 메모, 잘못된 번호, 분류가 달라 보이는 메모는 편집자가 원문과 함께 검토한다.
- 로컬 모델 검수 메모에 원문 문장 ID를 요청한다. 메모의 번호는 모델 제안으로만 표시하고, 문장 번호가 없는 기존 기록도 열 수 있다. 정정할 때는 편집자가 선택한 번호로 서버가 현재 원문 구간을 다시 조회한다. 최초 메모와 기계 대조 결과는 보존하고 별도 `review_decisions` 기록에 버전·역할·시각·근거·사유를 남긴다.
- `ai-results.sqlite`에 성공·실패 결과를 추가한다. `ResultStore(path).latest(item_id)`로 생성기, 출처, 사실과 원문 구간, 최초 기사, 검수 메모, 판정과 경고를 조회한다. 편집·승인 이력은 `news-demo.sqlite`에 별도 보관한다. 같은 원문과 바뀌지 않은 필드는 재대조할 때 최초 근거 구간을 유지한다. 모델 이름과 내부 검수 메모는 CMS로 보내지 않는다.
- `PYTHONPATH=src .venv/bin/python -m pytest -q tests/unit/test_ollama.py tests/e2e/test_editor_demo.py -k 'ollama or local_model'`로 HTTP 대역과 로컬 웹 화면, 실패 뒤 재시도, 재시작 및 승인 전후를 확인한다. 실제 모델 검증은 위의 웹 데모에서 합성 자료로 따로 실행한다. 문장 ID가 유효해도 번역과 사실의 정확성은 별도 검수 대상이다.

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

분류 결과의 상태는 `result.classification.status`에 따로 있다. 미지원 유형과 형식 충돌은 전체 대조에도 확인 필요로 기록한다. 문체 길이 경고는 `info`라 발행을 막지 않는다. 기존 검수 계약에는 경고 항목이 없어서 경고 문구를 `FactCard.evidence` 뒤에 붙인다.

## 표기 사전과 표현 규칙 (#20, #22)

정식 사전과 금칙 목록은 아직 제공되지 않았다. 기본 `config/ai_processing/{names,expressions}.yaml`은 미승인 시연용이다. [합성 시험 자료](../tests/fixtures/ai_processing/review_rules/)에는 형식 검증용 가상 승인 기록이 있다. 두 종류 모두 `.test`와 `.invalid` 원문에서만 시연한다. 그 밖의 주소에 승인된 운영 설정이 없으면 예제 치환을 적용하지 않고 `review_rules_missing`으로 차단한다.

편집부가 별도 승인한 두 파일은 저장소 밖의 같은 로컬 폴더에 둔다. 생성 CLI와 편집 데모의 `--review-rules 폴더`, Python의 `load_settings(review_rules=폴더)`로 명시한다. 이 폴더의 두 파일이 예제를 통째로 대체한다. 파일 누락, 잘못된 형식, 중복 키·ID, 미승인, 서로 다른 모드는 시작 오류다. 변경한 뒤에는 다시 시작해 새 규칙으로 재검수한다.

- 두 파일 모두 `confirmed: true`와 파일 전체의 `approval` 기록을 요구한다. 필드는 `mode`(`synthetic` 합성, `editorial` 편집부 승인), `version`, `source`(내부 자료 ID), `approved_by`(확인자 ID), `approved_at`(시간대 포함 ISO 8601)이다. 날짜와 버전은 따옴표로 감싼다. 근거 자료 자체나 링크는 넣지 않는다. 기록의 형식만 검사하므로 실제 승인 및 파일 관리는 별도로 필요하다.
- `names.yaml`의 각 `names` 행에는 고유 `id`, `kind`(`person` 또는 `organisation`), `canonical`, `aliases` 배열을 둔다. 모든 표기는 두 글자 이상이다. 선택값 `context`는 초안과 이름을 뒷받침하는 원문 문장 모두에 있어야 하는 문자열이다. 소속 등 식별 단서가 필요한 경우에 사용한다.
- 생성 시 한국어 초안의 네 필드와 연결된 원문에서 동일한 한 항목으로 확인되는 별칭만 표준형으로 바꾸고 조사를 맞춘다. 원문과 인용문은 그대로 둔다. 같은 표준형을 공유하는 인물, 중복 별칭, 직함 충돌, 근거 없는 표기, 미등록 외국 인명 후보는 추측해서 바꾸지 않는다. 이름 변경은 `name_changes`의 필드·문장 번호·변경 전 문장 내 구간·변경 전후·항목 ID로, 대조 근거는 문장의 `spans`로 추적한다.
- `expressions.yaml`의 `expressions` 행은 `id`, `kind`, `severity`, `message`와 `text` 또는 `regex` 중 하나를 요구한다. `text`는 단어 시작에서 일치하며, 문맥 조건은 검토한 정규식이나 해당 일치를 온전히 포함하는 `exceptions` 문자열 목록으로 제한한다. 수정 제안은 `suggestion`에 넣는다. 신뢰하는 로컬 규칙만 사용하고 정규식 비용을 검토한다.
- 승인 규칙의 `banned`는 인용 안에서도 항상 `error`다. 인용문을 고쳐 쓰지 말고 해당 인용의 사용 여부를 재검토한다. `unverified`(출처 확인)와 `assertive`(단정·과장)는 `needs_review` 또는 `error`다. 예전 미승인 시연 목록만 인용 안에서 금칙 심각도를 낮추며, 이 경우에도 금칙을 수동 해제할 수 없다. [편집 화면 절차](editor-demo.md#표기와-표현-검수)를 참고한다.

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
- 외국 인명 후보는 영문 대문자 배열과 직함 주변의 한글 표기 등으로 추정한다. 일반 명사를 잘못 표시하거나 드문 문자·직함 없는 음역·미등록 동명이인을 놓칠 수 있다. 한영 음역과 인물 동일성을 자동으로 증명하지 않는다.
- "지난달", "오늘" 같은 상대 날짜가 발행 시점에 맞는지
- 외국어 원문의 문장 의미. 숫자·날짜·사전에 있는 이름만 비교한다

## 편집부·팀이 정할 것

기본 AI 처리 설정은 `confirmed: false`다. 표기와 표현 예제에는 위의 시연 범위가 적용된다. 결과의 `unconfirmed_config`에서 `styles`는 작성 지침과 편집 비중 두 파일의 확정 여부를 함께 나타낸다. 외부 참고 메모에는 별도 승인 조건이 적용된다.

1. 분야별 핵심어와 형식 표지, 분량·문체 가이드, 승인된 참고 메모
2. 인명·기관명 표기 사전 (현재는 가상의 이름만 있음)
3. 금칙·미확인·단정 표현과 심각도
4. 미확정 설정으로 만든 초안의 업로드를 막을지
5. 유료 모델 사용 여부, 비용, 원문을 외부로 보내도 되는지
