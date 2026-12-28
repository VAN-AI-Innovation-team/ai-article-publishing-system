## 기사 후보 판정

> 작성 근거 · `PLAN.md`의 F-03 뉴스 가치 선별, 2차 기획안 6-1-1·6-2-1 및 [이슈 #7](https://github.com/VAN-AI-Innovation-team/ai-article-publishing-system/issues/7)<br>
> 편집 운영 참고 · 「THE SHEERIT 취재 인계」

### 01. 개요

수집한 RSS 항목에 편집 규칙을 적용해 기사 후보 여부와 판정 근거를 반환한다.

관련 파일 · [`candidates.py`](../src/van_article_publishing_system/processing/candidates.py) · [`editorial_rules.yaml`](../config/editorial_rules.yaml) · [`test_candidates.py`](../tests/unit/test_candidates.py)

#### 판정 유형

| 판정 | 반환값 | 조건 |
| --- | --- | --- |
| 후보 | `candidate` | 기사화 규칙만 일치 |
| 제외 | `excluded` | 제외 규칙만 일치 |
| 추가 확인 | `needs_review` | 활성 규칙 없음, 필수 메타데이터 누락, 일치 규칙 없음 또는 규칙 충돌 |

> 적용 범위 · 외신과 국내 보도자료. 판정에 필요한 정보가 없으면 자동으로 제외하지 않고 추가 확인으로 처리한다.

### 02. 처리 흐름

```mermaid
flowchart LR
    A[RSS 수집 항목] --> B[편집 규칙 평가] --> C{기사화 여부 판정}
    C --> D[기사화 후보]
    C --> E[기사화 제외]
    C --> F[추가 확인]
```

모든 규칙을 평가한 뒤 필수 정보가 누락되거나 규칙이 충돌하면 추가 확인을 우선한다.

> 예시 · 한국을 언급한 외신이 광고성 기사에도 해당하면 두 규칙의 일치 기록을 남기고 추가 확인으로 처리

### 03. 입출력 명세

`evaluate_candidate(item, rules, evidence=...)`

- `item` — [RSS 수집 항목](../src/van_article_publishing_system/collection/feeds.py)(`FeedItem`) 또는 [정규화된 기사](../src/van_article_publishing_system/processing/normalization.py)(`NormalizedFeedItem`)
- `rules` — `load_rules`가 설정 순서대로 반환한 편집 규칙
- `evidence` — 해당 기사에 대해 확인한 정보(`NewsEvidence`). 미확인 값은 `None`으로 전달

#### 판정에 필요한 정보

- `source_type` — 출처 등록부의 외신(`foreign_media`) 또는 국내 보도자료(`domestic_press_release`). 그 밖의 출처는 추가 확인
- `mentions_korea` — 한국 관련 언급 여부
- `simultaneous_media_count` — 해당 매체를 포함해 같은 사안을 동시에 보도한 서로 다른 매체 수
- `is_core_media` — 핵심 매체 여부. 핵심 매체일 때만 `daily_view_rank`에 해당 매체의 당일 기사 조회수 순위 전달
- `is_advertising` — 외신의 광고성 여부. 국내 보도자료에는 초기 단계에서 제외 규칙 미적용

#### 반환값

반환 타입 — `Evaluation`

| 필드 | 내용 |
| --- | --- |
| `item` | 원본 수집 항목 |
| `decision` | 후보 `candidate`, 제외 `excluded`, 추가 확인 `needs_review` 중 하나 |
| `reason` | 일치한 규칙의 판정 근거 또는 추가 확인 사유 |
| `results` | 규칙별 조건(`rule`), 평가 상태(`status`), 비교값(`value`), 누락 필드(`missing_field`) |

#### 규칙별 평가 상태

- `matched` — 규칙 일치
- `unmatched` — 규칙 불일치
- `missing` — 필수 정보 누락 또는 유효하지 않은 값
- `not_applicable` — 해당 기사에 적용되지 않아 최종 판정에서 제외

> 참고 · 활성 규칙이 없으면 `results`는 빈 튜플이다. 판정 함수는 원본을 변경하거나 결과를 별도로 저장하지 않는다.

### 04. 편집 규칙 설정

기본 설정에서는 2차 기획안의 기사화 조건을 하나 이상 충족하면 후보로 판정하되, 필수 정보가 누락되거나 제외 규칙과 충돌하면 추가 확인을 우선한다.

- 한국 관련 언급 — `mentions_korea`가 참인 경우
- 동시 보도 — `simultaneous_media_count`가 2개 매체 이상
- 핵심 매체 순위 — `core_media_daily_rank`가 당일 1~50위
- 외신 제외 — `foreign_advertising`이 참인 경우. 국내 보도자료는 광고성만으로 제외하거나 선정하지 않음

#### 설정 예시

```yaml
confirmed: true
rules:
  - id: simultaneous
    field: simultaneous_media_count
    min: 2
    decision: candidate
    reason: 복수 매체 동시 보도
```

각 규칙에 고유한 `id`, 대상 필드(`field`), 판정(`candidate` 또는 `excluded`), 근거(`reason`)와 비교 조건 하나를 지정한다.

- `min` / `max` — 매체 수 하한과 순위 상한. 모두 양의 정수이며 경계값 포함
- `equals` — 한국 관련 언급과 외신 광고성은 참·거짓으로 비교. 기존 RSS 필드(`source_id`, `title`, `link`, `guid`, `published`, `author`)는 문자열 완전 일치로 비교
- 정규화된 항목 — `link`와 `published`는 각각 `original_url`과 `published_at`에 대응

#### 규칙 활성화 절차

1. 편집부가 승인한 규칙 등록
2. `confirmed` 값을 `true`로 변경
3. `load_rules` 재호출

- `confirmed: false` — 개별 규칙 검증 없이 빈 튜플 반환
- `confirmed: true` — 규칙 검증 후 반환. 필드 누락이나 ID 중복 시 `ValueError` 발생

> 참고 · `load_rules` 오류 메시지의 `rules[0]`은 첫 번째 규칙을 의미한다.

### 05. 실행 및 테스트

#### 실행 예시

- 사전 준비 — [README의 설치 안내](../README.md) 참고
- 실행 위치 — 프로젝트 루트

```python
from van_article_publishing_system.collection.feeds import FeedItem
from van_article_publishing_system.processing.candidates import (
    NewsEvidence, evaluate_candidate, load_rules,
)

rules = load_rules("config/editorial_rules.yaml")
item = FeedItem(
    source_id="demo-source", title="예시 기사", link=None, guid=None,
    published=None, author=None, summary=None, content=None,
)
evidence = NewsEvidence(
    source_type="foreign_media", mentions_korea=False,
    simultaneous_media_count=2, is_core_media=False, is_advertising=False,
)
result = evaluate_candidate(item, rules, evidence=evidence)
print(result.decision, result.reason)
# 출력: candidate 복수 매체 동시 보도
```

#### 단위 테스트

```sh
python -m unittest discover -s tests/unit -p 'test_candidates.py'
```

- 정상 판정 — 후보·제외 판정 및 근거 보존
- 추가 확인 — 활성 규칙 없음, 필수 메타데이터 누락, 규칙 충돌, 일치 규칙 없음
- 설정 검증 — 규칙 비활성화, 필수 필드 누락, 중복 ID, 잘못된 설정값

### 06. 제약 사항 및 후속 작업

- 입력 연동 — 출처 유형과 기사별 확인 정보는 호출자가 전달. RSS 항목만 전달하면 기본 규칙에서 추가 확인으로 판정
- 동시 보도 — 동일 사안과 시간 범위는 별도 합의 후 그룹화 단계와 연동
- 외부 데이터 — 핵심 매체 목록과 당일 조회수 순위의 제공 경로 확인
- 편집 판단 — 한국 관련 언급 및 광고성 여부의 판별 방식 확정 필요
