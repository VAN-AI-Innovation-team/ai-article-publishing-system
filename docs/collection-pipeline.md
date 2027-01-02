# 수집 파이프라인

이슈 #4, #5, #6, #31, #32, #8, #9의 구현과 사용법입니다. 기존 출처 등록부(#1), RSS 수집기(#2), 정규화(#3)를 그대로 불러 씁니다.

한 번의 수집 주기는 다음 순서로 진행합니다.

1. 등록부에서 활성·승인·이용조건 확인이 모두 끝난 출처 중 확인 주기가 된 곳을 고릅니다.
2. RSS 또는 기사 목록 페이지에서 항목을 찾아 저장합니다.
3. 피드 본문이 부족하고 원문 수집이 허용된 출처만 기사 페이지를 요청합니다.
4. 새 항목에 동일 사안 그룹 후보와 후속 보도 후보를 연결합니다.

등록부의 실제 출처는 모두 비활성 상태입니다. 이 작업에서 켠 출처는 없습니다.

## 실행

아래 예시는 인터넷에 접속하지 않습니다. `examples/collection/`의 가상 매체를 내 컴퓨터의 임시 서버로 읽습니다.

macOS:

```bash
uv venv --python 3.11
uv pip install -e ".[dev]"
.venv/bin/python -m van_article_publishing_system.collection run --config examples/collection/collection.yaml
```

Windows PowerShell:

```powershell
uv venv --python 3.11
uv pip install -e ".[dev]"
.venv\Scripts\python -m van_article_publishing_system.collection run --config examples/collection/collection.yaml
```

예시에는 일부러 실패하는 출처(`EX-BROKEN`)와 삭제된 기사 한 건이 있습니다. 나머지는 정상 처리됩니다. 같은 명령을 1분 안에 다시 실행하면 "주기 전"으로 표시되고 요청하지 않습니다. 처음 상태로 돌아가려면 `var/collection-example.sqlite3`을 지우면 됩니다.

| 명령 | 하는 일 |
| --- | --- |
| `run` | 수집 주기를 한 번 실행. `--strict`를 붙이면 실패한 출처가 있을 때 종료 코드 1 |
| `watch --tick 30` | 30초마다 주기가 된 출처를 확인. `--cycles 3`으로 횟수 제한 |
| `status` | 출처별 마지막 확인·성공·실패 시각, 최근 오류, 중복 항목 |
| `items` | 다음 단계로 넘길 항목을 한 줄에 하나씩 JSON으로 출력. `--full-text-only` 가능 |
| `stories` | 동일 사안 그룹 후보와 후속 보도 후보, 취소된 이전 제안 |
| `requeue --source ID` | 추출 규칙을 고친 뒤 실패한 원문을 다시 대기시킴 |

모든 명령에 `--config`가 필요하고, `--db`로 저장 파일을 바꿀 수 있습니다. 종료 코드 2는 설정 또는 저장소 오류, 3은 다른 수집이 실행 중이라는 뜻입니다.

## 출처를 켤 때

`config/sources.yaml`에서 승인과 이용 조건을 확인한 뒤 `approved`, `collection_method`, `priority`, `poll_interval_seconds`, `active`, `usage_terms_confirmed`를 채웁니다. 수집 방법의 세부 설정은 `config/collection.yaml`의 `sources`에 출처 ID로 추가합니다. 아래 수치는 설정 형식을 보여 주는 예입니다. 실제 대상과 본문 충분 기준은 편집·운영 담당자가 출처별로 확정합니다.

```yaml
sources:
  SOURCE-ID:
    allowed_hosts: ["news.example.com"]  # 기사나 피드가 다른 호스트에 있을 때
    min_interval_seconds: 10             # 이 출처의 요청 간격을 더 늘릴 때
    naive_utc_offset: "+09:00"           # 시간대 없는 시각의 기준을 확인한 경우
    fulltext:
      allowed: true                      # 기본값은 false
      min_feed_body_chars: 300           # 피드 본문이 이보다 짧으면 원문 요청
      min_page_body_chars: 100
      container: "div.article-body"
      exclude: "div.copyright, p.byline"
```

- 등록부의 `url`과 `feed_url`, 목록 주소의 호스트는 자동으로 허용됩니다. 그 밖의 호스트는 `allowed_hosts`에 정확한 이름으로 적어야 합니다.
- `container`가 없으면 `itemprop="articleBody"`, 하나뿐인 `<article>`, JSON-LD `articleBody` 순으로 찾습니다. 본문 위치가 분명하지 않으면 추측하지 않고 `extraction_failed`로 남깁니다.
- RSS의 `min_feed_body_chars`를 생략하거나 `null`로 두면 본문과 요약을 보관하되 피드 본문을 전문으로 표시하지 않습니다. `allowed: true`여도 원문 요청과 대기 중인 재시도를 보류합니다. 종전의 자동 기본값은 없어졌습니다. 가상 출처의 예시값을 운영 설정에 그대로 옮기지 마세요.
- 기준을 명시하면 같은 항목을 다시 발견해도 현재 기준으로 판정합니다. 요약을 반복하는 내용은 길이와 무관하게 불충분합니다. 본문이 부족하고 원문 수집을 허용한 경우에만 요청합니다. 원문도 요약이나 짧은 피드 본문만 반복하면 `extraction_failed`로 기록합니다.
- RSS/목록에 있는 제목·작성자·게시 시각이 우선입니다. 빈 값만 원문의 JSON-LD와 메타 태그로 보완합니다. 단일 기사에서 명확한 `h1`과 `time[itemprop=datePublished]`의 `datetime`도 사용합니다. 보완 필드는 `items.filled_from_page`에 기록합니다. 제목 없는 RSS는 본문 수집이 필요한 경우에만 제목 보완을 시도하며 제목이 확인되기 전에는 다음 단계에 전달하지 않습니다. 독립 RSS 정규화의 필수 필드는 그대로입니다.
- 제목·게시 시각·원문 주소나 피드 본문이 정정되면 이전 본문을 이력에 보존합니다. 정정된 기사의 원문 요청이 실패해도 이전 전문을 새 전문으로 표시하지 않습니다. 중복 횟수와 변경 이력은 `duplicates()`, `revisions(item_id)`에서 확인할 수 있습니다.
- 모르는 설정 이름이나 범위를 벗어난 값은 오류로 처리합니다.

### RSS가 없는 출처

RSS/API 제공 여부와 허용 범위를 먼저 확인합니다. 목록 수집이 승인된 경우에만 등록부의 `collection_method`를 `listing`으로 두고 목록 규칙을 적습니다. 목록에는 피드 본문이 없으므로 `min_feed_body_chars`가 필요하지 않습니다. 기사 페이지는 별도로 `fulltext.allowed`가 켜져 있어야 요청하며, 재시도할 때도 현재 링크 규칙을 다시 확인합니다.

```yaml
    listing:
      urls: ["https://www.example.com/press/"]
      item: "table.board tr"             # 기사 한 건에 해당하는 행
      link: "a.subject"                  # 행 안의 링크. 기본값 "a"
      title: "span.title"                # 생략하면 링크 글자
      published: "td.date"
      published_format: "%Y.%m.%d %H:%M"
      link_pattern: "/press/\\d+$"       # 이 형식의 주소만 기사로 인정
      next_page: "a.next"
      max_pages: 2                       # 모든 목록 주소를 합친 최대 페이지 수
```

선택자는 `태그`, `.class`, `#id`, `[속성]`, `[속성=값]`, 공백(하위 요소), 쉼표(또는)를 지원합니다. 자바스크립트로 그려지는 목록은 읽지 못합니다. 행이 하나도 맞지 않거나 쓸 수 있는 링크가 없으면 `structure_changed`로 기록합니다.

날짜나 시각 일부만 있거나 시간대를 알 수 없으면 `published_at`은 비워 두고 글자나 `datetime` 속성값을 `published_raw`에 남깁니다. `structure_changed`가 반복되면 승인된 예시 HTML로 행·제목·링크 선택자와 주소 패턴을 확인하세요. `timeout`과 `access_denied`는 요청 실패이므로 아래 오류 기록과 이용 조건을 확인하세요.

## 요청 전 확인

모든 요청은 `collection/http_client.py`를 거칩니다. 이동할 때마다 같은 확인을 다시 합니다.

- 출처의 활성·승인·이용조건 확인 여부
- HTTP(S) 여부와 허용된 호스트 여부. HTTPS에서 HTTP로 내려가는 이동은 거부
- robots.txt 규칙. 파일이 없으면 제한이 없는 것으로 보고, 읽을 수 없으면 요청하지 않음
- 호스트별 요청 간격. `Crawl-delay`가 더 길면 그 값을 따르고, `max_crawl_delay_seconds`보다 길면 요청하지 않음
- 호스트의 모든 주소가 공개 주소인지 확인하고, 확인한 그 주소로만 연결
- 응답 크기, 전체 시간, 이동 횟수 제한

로그인, 유료벽, 접근 제한은 우회하지 않습니다. 페이지가 유료라고 표시하면 `paywalled`로 남깁니다.

요청 간격은 한 번의 실행 안에서 지킵니다. 프로세스를 새로 시작하면 이전 실행의 마지막 요청 시각은 이어받지 않습니다. 출처별 확인 주기는 이어집니다.

## 저장과 재시작

SQLite 파일 하나에 저장합니다. 원문이 들어 있으므로 커밋하면 안 됩니다. 기본 위치인 `var/`는 Git에서 제외되어 있습니다.

- 중복 판정은 출처 안에서만 합니다. 출처 고유 ID가 있으면 그것을, 없으면 정규화한 URL을 씁니다. 정규화는 `utm_*` 같은 추적 값과 `#` 뒤를 제거하며 원래 URL은 따로 보존합니다.
- 내용이 바뀐 항목은 갱신하고 이전 내용은 `item_revisions`에 남깁니다.
- 한 출처의 항목과 확인 시각은 함께 저장됩니다. 도중에 멈추면 둘 다 저장되지 않고 다음 실행에서 다시 수집합니다. 받지 못한 원문은 대기 상태로 남아 이어서 처리합니다.
- 같은 저장 파일로 두 수집이 동시에 실행되지 않습니다.
- 오류 기록과 실행 기록을 지우는 기능은 없습니다. 보관 기간을 정한 뒤 추가해야 합니다.

## 오류와 재시도

| 구분 | 오류 유형 | 처리 |
| --- | --- | --- |
| 일시적 | `timeout`, `dns`, `connection`, `server_error`, `rate_limited`, `robots_unavailable` | `retry.max_attempts`번까지 시도. 간격은 매번 두 배 |
| 거절·없음 | `access_denied`, `not_found`, `http_error`, `tls`, `paywalled` | 바로 실패로 기록 |
| 규칙 위반 | `not_eligible`, `blocked_address`, `host_not_allowed`, `unsafe_redirect`, `too_many_redirects`, `too_large`, `robots_disallowed` | 바로 실패로 기록 |
| 내용 문제 | `unsupported_content`, `invalid_format`, `structure_changed`, `extraction_failed`, `invalid_item` | 바로 실패로 기록. 설정이나 페이지 확인 필요 |
| 설정·내부 | `unsupported_method`, `invalid_config`, `internal` | 바로 실패로 기록 |

- 실패한 출처는 다음 주기에 다시 확인합니다. 서버가 `Retry-After`로 더 긴 시간을 요청하면 그때까지 기다립니다.
- 원문의 일시적 실패는 `retry.fulltext_max_cycles`번의 주기까지만 다시 시도합니다.
- `status`의 `last_error_type`은 성공한 뒤에도 마지막 오류로 남습니다. 현재 상태는 `last_status`로 확인합니다.
- 오류 기록의 URL에서는 계정 정보와 `?` 뒤를 제거합니다.

## 동일 사안과 후속 보도 후보

결과는 편집자가 확인할 후보입니다. 항목을 합치거나 고치지 않으며 상태는 항상 `candidate`입니다. 편집자의 확정·해제를 저장하는 기능은 아직 없습니다.

`stories` 설정이 없으면 후보를 만들지 않습니다. 기준값에는 기본값을 두지 않았습니다. `examples/collection/collection.yaml`의 값은 동작 확인용이며 편집 측이 확정한 기준이 아닙니다.

| 설정 | 의미 |
| --- | --- |
| `group_window_hours` | 같은 사안으로 볼 수 있는 게시 시각 차이 |
| `group_min_similarity` | 제목 단어의 겹침 정도(0 초과 1 이하) |
| `group_min_shared_words` | 최소로 겹쳐야 하는 단어 수 |
| `follow_up_min_gap_hours`, `follow_up_max_days` | 후속 보도로 볼 수 있는 시간 범위 |
| `follow_up_min_similarity`, `follow_up_min_shared_words` | 후속 보도의 제목 조건 |
| `require_different_sources` | 서로 다른 출처끼리만 묶음. 기본값 `true` |
| `ignore_bracketed_text` | `[단독]`, `(종합)` 같은 괄호 안 글자 무시. 기본값 `true` |
| `reject_number_mismatch` | "2분기"와 "3분기"처럼 숫자가 모두 다르면 묶지 않음. 기본값 `true` |
| `ignored_words` | 비교에서 뺄 단어 |

- `reject_number_mismatch`가 켜져 있으면 동일 사안 그룹을 만들 때 정규화된 제목에서 연도(`2026년`처럼 네 자리)와 분기(`1분기`~`4분기`)를 각각 비교합니다. 예를 들어 `2026년 2분기`와 `2026년 3분기`는 연도가 같아도 묶지 않습니다.
- 두 제목에 모두 있는 유형에서 공통 값이 하나도 없으면 그룹에서 제외합니다. 한쪽에만 있는 유형은 추가 검사에서 건너뜁니다. 기존 숫자 비교는 그대로 적용하며 후속 보도 후보에는 이 추가 검사를 적용하지 않습니다.
- 기존 그룹에 들어가려면 그룹의 모든 항목과 조건이 맞아야 합니다.
- 결과는 수집 순서와 관계없이 같습니다. 새 항목이 들어오거나 제목·게시 시각이 바뀌면 관련 항목을 다시 판정하고, 더 이상 맞지 않는 제안은 `withdrawn_suggestions`에 남깁니다.
- 이전 버전의 저장 파일은 처음 열 때 자동으로 바뀌고, 다음 수집에서 모든 항목을 한 번 다시 판정합니다. 이전 버전 프로그램으로는 다시 열 수 없습니다.
- 게시 시각이 없거나 제목 단어가 부족한 항목은 묶지 않고 이유를 `items.story_note`에 남깁니다.
- 제목 단어만 비교하므로 한국어와 외국어 기사는 서로 묶이지 않습니다. 표현이 많이 다른 같은 사안도 놓칠 수 있습니다.

## 다음 단계로 넘기는 형식

`CollectionStore.collected_items()`가 `CollectedItem`을 돌려줍니다. `items` 명령의 JSON도 같은 형식입니다.

```python
from van_article_publishing_system.collection.storage import CollectionStore

with CollectionStore("var/collection-example.sqlite3") as store:
    for item in store.collected_items(full_text_only=True):
        print(item.item_id, item.source_name, item.published_at, item.title)
```

| 필드 | 내용 |
| --- | --- |
| `item_id` | 저장 항목 ID. 다시 수집해도 바뀌지 않음 |
| `source_id`, `source_name`, `original_url` | 출처와 원문 주소 |
| `published_at` | 시간대가 있는 ISO 8601 시각. 확인할 수 없으면 `null` |
| `title`, `body_text` | 제목과 본문. 문단은 빈 줄로 구분(피드 본문은 한 줄) |
| `full_text_collected` | `true`일 때만 `body_text`를 전문으로 볼 수 있음 |
| `body_origin` | `feed`, `page` 또는 빈 값 |
| `source_type` | 등록부의 출처 유형. `foreign_media` 또는 `domestic_press_release` |
| `summary`, `author`, `published_raw`, `collected_at` | 피드 요약, 작성자, 원래 시각 표기, 수집 시각 |

본문은 외부 사이트가 쓴 글입니다. AI 단계에서는 지시문이 아니라 자료로만 다뤄야 합니다.
