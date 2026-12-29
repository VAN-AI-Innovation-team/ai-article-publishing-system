# 개발 역할과 이슈 분담

현재 담당은 GitHub 마일스톤에 배치된 이슈를 기준으로 정리합니다. 이슈 작성자나 기존 문서의 이름은 담당 판정 기준으로 사용하지 않습니다.

## 남유리 (Yuri)

- 마일스톤 [yuri](https://github.com/VAN-AI-Innovation-team/ai-article-publishing-system/milestone/1)
- 담당 이슈 #1~#6, #17, #31, #32
- 출처 등록, RSS 및 허용된 기사 목록·원문 수집, 내용 정리, 저장·중복 방지, 수집 주기·오류 처리, 기사 분야·유형 분류를 담당합니다.

## 강지수 (Jisu)

- 마일스톤 [jisu](https://github.com/VAN-AI-Innovation-team/ai-article-publishing-system/milestone/4)
- 담당 이슈 #7~#9, #22
- 기사 후보 판정, 동일 사안과 후속 보도 연결, 금칙·미확인 표현 탐지를 담당합니다. 자동 판정 결과는 편집자가 확인할 수 있도록 근거와 함께 전달합니다.

## 한민석 (Minseok)

- 마일스톤 [minseok](https://github.com/VAN-AI-Innovation-team/ai-article-publishing-system/milestone/5)
- 담당 이슈 #19~#21
- 기사 초안 생성, 인명·기관명 표기 통일, 원문 대조 검증을 담당합니다.

## 백락원 (Rakwon)

- 마일스톤 [Rakwon](https://github.com/VAN-AI-Innovation-team/ai-article-publishing-system/milestone/2)
- 담당 이슈 #10~#16
- 사실 카드 생성, 편집 검수 조회·수정·승인·반려, The Sheerit 초안 전달, 메타데이터, 운영 기록·알림과 성과 지표를 담당합니다.

## 담당 확인이 필요한 항목

- #18 작성 가이드 및 레퍼런스 적용은 현재 마일스톤이 없어 담당 배정을 확인해야 합니다.
- #27 The Sheerit 연동은 마일스톤이 없는 통합 이슈입니다. 실제 API 규격과 권한을 확인한 뒤 관련 담당자가 연동 범위를 협의합니다.

## 협업과 연결

수집한 원문과 출처는 후보 판정과 사실 카드 생성에 전달합니다. 초안은 원문 대조와 표현 검사를 거쳐 편집 검수로 넘어갑니다. 승인된 버전만 CMS 초안 전달 대상으로 삼습니다. 자세한 단계별 입력·출력과 현재 한계는 [워크플로우](docs/workflow.md)를 참고하세요.

## 공통 원칙

- 승인된 출처와 허용된 수집 방식만 사용합니다.
- 원문 출처와 검증 근거, 수정·승인 이력을 보존합니다.
- 최종 판단은 편집자가 하며 승인 후 내용이 바뀌면 다시 검수합니다.
- API 키, 비밀번호, 개인정보와 원문 전문을 저장소에 올리지 않습니다.
- 기능 간 데이터 형식과 운영 기준은 담당자 및 편집 측과 확인합니다.
