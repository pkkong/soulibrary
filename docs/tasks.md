# 작업 메모

현재 기준 작업 메모입니다. 오래된 PostgreSQL/큐레이션/전수 크롤링 운영 메모는 기본 운영 기준이 아니므로 이 문서에서 제거했습니다.

## 현재 목표

- 모든 작업은 GitHub `pkkong/soulibrary`를 기준으로 이어갑니다.
- 집 PC, 회사 PC, 모바일은 GitHub/Codex/Codespaces에 접속하는 단말로 사용합니다.
- 로컬 PC에 프로젝트 원본이나 대용량 데이터 산출물을 계속 보관하지 않습니다.

## 현재 운영 구조

- 기본 검색: DB 없는 실시간 검색
- 운영 entrypoint: `vercel.json -> index.py -> web/app_search.py`
- 신고 접수: GitHub Issues
- 배포: GitHub Actions smoke test 통과 후 Vercel production deploy, 이후 `https://www.soulib.kr` live smoke test
- 데이터 산출물: Git 미포함, 필요 시 별도 백업/작업 환경에서 생성
- Phase 0 운영 경로 정리: 문서와 inventory만 갱신한 이전 단계. 현재 production은 Vercel + Supabase 기준
- 운영 inventory: `docs/phase0_operating_inventory.md`
- 연결 상태(2026-12-02 검증): main `iad1` + 선택적 `icn1` relay 유지. 강서는 검색·상태 조회 복구 확인. 송파 소장형 `songpa_owned`는 미복구·relay 제외, 성동 북큐브 검색은 미복구(가짜 0건은 실패로 표시). 송파 근거는 [송파 연결 인수인계](songpa_connectivity.md) 참고

## PostgreSQL/DB 코드 분류

- 현재 운영 필요: 공유 서재 영속 저장처럼 production 기능을 지원하는 코드. 검색 자체는 DB 없는 실시간 검색을 유지한다.
- 선택적 필요: 관리자, 데이터 품질, 로컬 DB 점검, CSV/PostgreSQL 적재 작업.
- 완전 레거시/삭제 후보: 미사용 entrypoint, 과거 SQLite 검색, 과거 DB rebuild 또는 SQLite -> PostgreSQL 마이그레이션 흐름.

## 표준 작업 흐름

```text
작업 분류: Direct / Explorer-required / Worker-required / Instruction Steward Worker-required / QA-required
-> 역할 배정: Explorer / Worker / UX/UI Designer / Editor / QA / Instruction Steward Worker
-> 파일 소유권 지정
-> 조사 또는 구현
-> 메인 리뷰
-> 반복 지적이면 사용자 지적과 반영 문서 규칙 매핑 확인
-> python scripts/smoke_test.py
-> git diff --check
-> commit/push
-> PR
-> main merge
-> GitHub Actions 성공 확인
-> Vercel production 배포와 `https://www.soulib.kr` live smoke test 확인
```

## 작업 유형별 운영 메모

- 블로그 글은 Writer가 초안을 쓰고 Editor/Fact Checker가 반려 권한을 가진다. 추천글은 `scripts/blog_live_search_audit.py`를 통과해야 한다.
- UI/UX 변경은 UX/UI Designer가 방향을 잡고 Frontend Worker가 구현한다. 심미 리스크가 있으면 모바일/데스크톱 스크린샷을 남긴다.
- 개발자스럽거나 AI스러운 상태 문구 지적은 [UX_UI_Guide.md](UX_UI_Guide.md)의 문구·표시 조건 검수로 돌아간다. 필터·넓은 검색·상세 조회 중과 실제 실패를 구분하고, 정상/실패/0건의 모바일·데스크톱 회귀를 확인한다. 단어 교체나 경고 일괄 삭제만으로 완료하지 않는다.
- 원인 불명 버그는 Explorer가 먼저 재현과 영향 범위를 찾고, 구현 Worker는 별도로 둔다.
- 배포 감시는 성공하면 자동화를 멈추고, 평시 Ops Watcher는 과도하게 자주 돌리지 않는다.
- 로그인 요청 전 기존 connector·CLI·CI의 승인된 접근 경로를 확인하고 가능한 작업을 계속한다. 브라우저 세션 만료나 새 인프라의 추가 권한 요건을 기존 배포 전체의 차단으로 단정하지 않는다. 실제 접근 불가 판단과 최소 사용자 조치 기준은 [AGENTS.md](../AGENTS.md#배포와-운영-감시)를 따른다.
- SEO 자동 개선은 `측정 -> 진단 -> 저위험 자동 수정 후보 -> 콘텐츠/UX 개선안 -> QA -> 배포 검증` 루프로 운영한다.
- SEO 자동화의 기본 권한은 GitHub issue, Growth Queue, 자동 점검 결과와 사람 검토용 초안까지이며 글/랜딩 문구/이미지/UI 자동 발행은 금지한다.
- SEO 작업은 Growth Analyst, Technical SEO Worker, Content Writer, Editor/Fact Checker, QA/Release Worker 역할을 분리한다.
- Search Console credential과 token은 `.secrets/`, GitHub Actions secrets, 운영 secret에만 두고 로그/문서/issue/PR에 원문을 출력하지 않는다.
- Search Console API 인증 만료/권한 실패는 기본 `--auth-failure-mode dry-run`으로 처리해 SEO Growth workflow가 빨간 실패로 쌓이지 않게 한다. 실제 지표 자동화 복구는 `GSC_SERVICE_ACCOUNT_JSON`을 우선하고, 강제로 실패를 드러내야 하는 점검에만 `--auth-failure-mode fail`을 쓴다.
- 메인 채팅방은 최종 판단과 커밋/배포를 맡되, 혼자 구현부터 검수까지 끝내지 않는다.
- `AGENTS.md`, `README_DEV.md`, `docs/tasks.md` 같은 지시서/MD 운영 규칙 변경은 기본적으로 Instruction Steward Worker가 맡는다.
- 반복 지적이 나오면 Instruction Update Loop로 지적 내용을 관련 문서 규칙에 반영하고, 최종 보고에 `사용자 지적 -> 반영 문서/규칙` 매핑을 남긴다.
- 블로그, 디자인, 버그, 운영 자동화에서 새 문제가 나오면 해당 가이드 문서 갱신 필요성도 함께 검토한다.
- 서비스 검토·관측성·검색 신뢰·레거시 삭제의 근거와 게이트는 [service_observability.md](service_observability.md)를 따른다. 현재 승인된 검색어·방문자·이용 데이터를 측정하되 실제 traffic/개별 query/account 식별자는 공개 문서에 넣지 않는다.
- GSC workflow 성공과 실제 수집 여부를 별도로 표시한다. `dry-run` fallback은 측정 장애이며, 내부 트래픽 필터가 Testing 상태이면 실제 제외된 것으로 보고하지 않는다.

## SEO/Growth 운영 큐

- 매일 audit: Search Console 성과, 색인/크롤링 이상, 주요 landing page 상태, production smoke 신호를 확인한다.
- 주간 Growth Queue issue: 기회와 위험을 우선순위, 예상 영향, 담당 역할, QA 필요 여부로 정리한다.
- 주간 저위험 수정 후보: technical SEO 수정이나 문서성 개선안을 queue로 정리하되 자동 PR/merge는 하지 않는다.

## 커밋 금지

- `data/*.csv`
- `data/*.json`
- `data/*.db`
- `data/*.sqlite*`
- `.env`
- 토큰/비밀번호
- 로컬 백업 파일
- 캐시/로그

## 다음 우선순위

송파 소장형 미복구 후속 작업은 [송파 연결 인수인계](songpa_connectivity.md)의 검증 날짜·cloud TCP 미완료 증거와 완료 기준을 확인한 뒤 이어간다.

1. Codespaces/Codex Cloud에서 새 작업이 바로 가능한지 확인
2. 모바일에서 브랜치/PR/배포 상태를 확인하는 운영 흐름 고정
3. 검색 상세 오류 신고가 들어오면 GitHub Issue 기준으로 재현, 수정, 고객용 처리 로그 작성
4. 남은 레거시 DB·data/admin 코드는 실제 필요성과 참조/route 근거를 확인한 뒤 별도 정리. 미등록 큐레이션 묶음의 삭제 기록은 [public_repository_inventory.md](public_repository_inventory.md) 참고
5. Cloudtype은 해지 대상이므로 rollback 경로가 아니라 과거 운영 기록으로만 취급

## 서비스 감사 후속 큐

### 서비스 신뢰·편의 기능 진행 상태(2026-10-19)

| 작업 | 현재 상태 |
|---|---|
| YES24 요청 도서·수량 검증 | 직접/relay 공통 parser와 실패 cache 방지 구현·독립 오프라인 QA 완료 |
| 저자명 보존·기관 registry | 이름 끝의 `저`·`글`·`역` 보존과 code/name 분리 구현·독립 오프라인 QA 완료 |
| 신고 해결 근거·목록 신뢰 | 상태/댓글 근거·최대 500개 조회·부분 목록 보존·실제 저장 성공 판정 구현·독립 오프라인 QA 완료 |
| 선택 도서관 기억·상세 우선 정렬 | 구현·독립 회귀·360px/430px/desktop CUA 검수 완료 |
| 개인 서재 JSON 백업·복원 | 구현·최종 파일 계약 확인·독립 회귀·CUA 취소/성공/중복/실패·포커스 검수 완료 |

다섯 작업의 구현·독립 오프라인 회귀·main CUA 통합 검수는 완료했다. 릴리스 상태는 [PR #62](https://github.com/pkkong/soulibrary/pull/62)의 CI와 해당 merge commit의 production 배포·live smoke 결과에서 확인하고, 상세 근거는 ignored `artifacts/qa/20261019-service-integrity-report.md`에 기록한다. 계약은 [서비스 관측성](service_observability.md)과 [UX/UI 가이드](UX_UI_Guide.md)를 따른다. 당시 완료 범위 밖이던 Bookcube·강남·서울도서관·서울교육청 상태 정확성은 아래 후속 작업으로 이어가며, [송파 미복구](songpa_connectivity.md)도 별도 유지한다.

신고 목록 후속(2026-10-19): 배포 후 최근 목록 HTTP 503을 확인했고, 이전 저장소 이름의 GitHub API 301과 redirect 거절을 재현했다. 실제 production의 이전 이름 설정 여부는 미확인이다. 알려진 이전 이름만 canonical 저장소로 매핑하는 코드 수정과 독립 신고·smoke 회귀는 통과했다. [PR #63](https://github.com/pkkong/soulibrary/pull/63)의 `bf4caf0` [production 재실행](https://github.com/pkkong/soulibrary/actions/runs/39256713238)은 배포·live smoke를 통과했으며, 실제 최근 목록 HTTP 200·`unavailable=false`와 CUA 목록 화면 확인을 완료했다.

강서 연결 후속(2026-10-19): 현재 검색의 relay 예산 소진과 상태 조회 HTTP 502로 미복구다. PR #62 이전 고정 배포에서도 같은 실패를 재현했으므로 새 parser 회귀로 단정하지 않으며, 연결 원인은 미확정으로 남긴다.

### 상태 정확성·연결 후속(2026-10-20)

- Bookcube·강남·서울도서관·서울교육청: [공통 상태 검수 계약](service_observability.md#책-식별자수량저자-표시)의 구현·오프라인 QA와 [PR #64](https://github.com/pkkong/soulibrary/pull/64) merge `037b7f8`의 [CI](https://github.com/pkkong/soulibrary/actions/runs/39440728669)·[production 배포/inspect/live smoke](https://github.com/pkkong/soulibrary/actions/runs/39440926850)를 통과했다. 실제 상태 조회는 금천·강남·서울도서관·서울교육청과 기존 관악·동작·도봉에서 정상 확인했다. 성동의 상태 조회는 HTTP 502로 운영 검증에 실패했으나 이전 고정 배포에서도 같은 실패가 재현돼 새 parser 회귀로 단정할 근거는 없다.
- 강서·송파: [새 `icn1` 비교 진단](https://github.com/pkkong/soulibrary/actions/runs/39440448290)에서 강서는 TLS 뒤 운영 예산을 넘는 HTTP 응답 지연, 송파는 DNS 성공 뒤 TCP 미완료를 확인했다. 진단 성공은 복구가 아니며 두 기관 모두 현재 운영 미복구다. 기존 4.5초 기관/relay·5.8초 검색 예산과 TLS·공개 카탈로그 접근 범위를 유지하고 회원용 API·임의 proxy·새 유료 서비스·TLS 검증 완화를 도입하지 않으며, 실제 cache miss 검색의 책 일치·같은 책 상태·타기관 회귀를 통과한 뒤에만 복구로 기록한다.

### 검색 속도·상세·서재 개선(2026-12-08)

- 점검 근거: production 전체 검색 cache miss 8건 4.8~5.4초·전부 partial(송파 소장 connect timeout 4.5초가 fan-out을 붙잡음, 성동 실패). 두 기관 제외 시 서버 2.7~3.2초. partial은 15초만 cache돼 재검색도 느렸다. 교보·북큐브는 제목 0건이면 저자 검색을 순차로 한 번 더 보냈다.
- 변경: 검색 connector의 connect 단계 상한 `LIVE_SEARCH_CONNECT_TIMEOUT`(기본 3.5초, read는 기존 예산), 기관별 circuit breaker(일반 검색의 기관 전체 실패만 연속 `LIVE_SEARCH_BREAKER_THRESHOLD`=2회 집계 시 `LIVE_SEARCH_BREAKER_COOLDOWN_SEC`=300초 건너뜀, 이후 1회 재시도. 세부 계약은 [service_observability.md](service_observability.md)). 건너뛴 기관도 `failed_libraries`에 남기고 `unavailable_libraries`·이름을 함께 보내며, 건너뛴 기관만 빠진 응답은 남은 cooldown 이내로 cache한다. 이런 경우 provenance는 `upstream_failure` 대신 `library_unavailable`이고, 화면은 "현재 연결되지 않는 도서관(…)은 확인하지 못했습니다."를 재시도 버튼 없이 표시한다. 실제 실패가 섞이면 기존 실패 문구·재시도를 유지한다.
- 교보·북큐브 직접 조회의 제목/저자 요청을 동시에 시작한다(결과 규칙 동일: 제목 결과가 있으면 제목, 없으면 저자). relay 경로는 예산 공유 때문에 순차 유지.
- 배포 후 production(순차 cache miss, 소표본): 일반 검색 서버 2.8~3.5초(이전 4.8~5.4초), 실제 실패 0, 송파 소장·성동은 매 요청 `library_unavailable`로 건너뜀, 같은 검색 재요청 0.23초(cache). 가장 느린 기관은 강남(약 2.9초)·중랑(가끔 4~5초). 상세 상태 요청 중복 0(19곳 각 1회), 건너뛴 기관만 빠진 상세는 "현재 연결되지 않는 도서관(성동·송파)…" 표시. 관련 PR #75~#80. 남은 과제: 강남·중랑 응답 시간, breaker 상태의 인스턴스 간 공유(현재 `LIVE_SEARCH_KNOWN_UNAVAILABLE` 시드로 보완), 결과 점진 표시·목록 대출 가능 표시·대출 가능 필터.
- 상세: 상태 요청을 URL별로 재사용해 초기·완성 목록 두 번 렌더링에도 기관별 요청은 한 번만 보낸다. 내 서재: 마지막으로 담은 서재(없으면 책이 있는 최근 서재)를 먼저 연다. `/search?query=`도 `q`처럼 받는다.

### 소장 수·상태 문구·내 서재 대출 확인(2026-12-08)

- 속도 영향 없는 기능만 추가했다(검색 요청·응답 형식 변경 없음).
- 검색 결과 카드: 출판사 옆에 "도서관 N곳"(소장 기관 고유 코드 수, 없으면 `counts.total`)을 표시한다.
- 상세 상태 문구: "대출 가능 1/2권", "대출 중 · 대기 19명", "대출 중 · 대기 없음", 일부 대출 가능하지만 예약이 걸린 경우 "예약 대기 N명"으로 바꿨다.
- 내 서재: 담을 때 기관별 상태 조회 식별자(`library_status.js`의 `compact`: 코드·플랫폼·약칭·상태 조회 ID만, 최대 40곳)를 이 기기에만 저장한다. 서재 상단 "대출 가능 확인" 버튼을 누를 때만 상세와 같은 플랫폼별 `/api/*_status` URL로 확인한다(최대 60권, 동시 3권, 한 번 누를 때 기관 요청 최대 150건, 책마다 기관을 순서대로 보고 대출 가능한 곳을 찾으면 중단, 누를 때마다 새로 조회). 구독형은 조회 없이 "구독형으로 바로 읽기"로 표시한다. "모두 대출 중"은 소장 기관이 모두 응답했을 때만 쓰고, 일부만 응답하면 "확인한 곳은 대출 중"으로 표시한다. 이전에 담은 책은 식별자가 없어 "상세에서 확인해 주세요"로 안내하고, 전부 그런 경우 요약도 "예전에 담은 책은 여기서 바로 확인할 수 없어요"로 말한다. 공유 서재와 백업에는 식별자를 넣지 않고, 백업 크기 검사에서도 제외한다.
- production 확인([PR #82](https://github.com/pkkong/soulibrary/pull/82), 배포 [run](https://github.com/pkkong/soulibrary/actions/runs/48028271497)): 검색 카드 "나무옆의자 · 도서관 31곳" 등 표시·넘침 없음, 상세 "대출 가능 2/4권" 형식, 상세에서 담은 책에 31곳 식별자 저장, 서재 확인은 구독형 즉시 표시(0.3초)·구독형 제외 시 기관 2곳 요청 후 "대출 가능 · 강서"(2.4초). 확인용으로 담은 책은 원래 서재 상태로 되돌렸다. 독립 QA의 must-fix 3건(과장된 요약, 재조회 안 됨, 대형 서재 백업 실패)은 merge 전 반영했다.
- 남은 개선 후보: 이전에 담은 책은 상세에서 다시 담아야 식별자가 생긴다(자동 갱신 없음). 선호 도서관 우선 확인은 미구현.
- 회귀: `frontend_regression_test.cjs`(상세 `statusUrl`과 서재 helper URL 동일성 8개 플랫폼, 문구, 소장 수), `convenience_regression_test.cjs`(식별자 저장·재담기 보존·백업 제외).

### 강서 복구·성동 가짜 0건·송파 재확인(2026-12-02)

- 강서: **production 복구 확인.** 원인은 연결이 아니라 강서 skin이 비로그인 상세의 `return_url`·`goods_id` 입력값을 빈 값으로 출력해 책 식별 검사가 상세를 거부하고, 느린 목록 fallback이 relay 4.5초 예산을 소진한 것이었다(배포 전 같은 책 상태 HTTP 502 반복). [PR #66](https://github.com/pkkong/soulibrary/pull/66)은 `return_url`이 모두 빈 값일 때만 책 영역의 표지 `image.yes24.com/goods/<id>/`와 관심도서 `action_go(...,'zzim','<id>')`가 모두 요청 ID와 일치하고 명시된 `goods_id` 입력과 충돌하지 않을 때 상세 수량을 인정한다. 독립 QA 승인 후 배포했고, 배포 뒤 cache miss 검색 2권과 같은 책 상태 조회(HTTP 200·명시 수량), 관악·영등포·강동 상태, 금천·전체 검색 회귀를 확인했다.
- 성동(북큐브) 검색: production에서 여러 유명 도서가 HTTP 200·0건·실패 기관 없음으로 반환되고 cache되던 **가짜 0건**을 확인했다. 같은 URL은 국내 브라우저에서 결과 목록을 반환했고, 해외 cloud fetch는 검색 목록·0건 안내가 없는 이미지 전용 문서였다. [PR #67](https://github.com/pkkong/soulibrary/pull/67)은 `div.book_list`와(0건이면) "검색결과가 없습니다" 안내가 있는 문서만 정상으로 인정하고 나머지는 실패로 처리한다. 배포 후 성동은 `failed_libraries`로 표시되고 cache되지 않으며 금천 결과·정상 0건은 유지된다. **성동 검색 자체는 미복구**이고 상태 조회 HTTP 502도 같은 해외 경로 문제로 추정하나 미확정이다.
- 송파 소장형: production 단독 cache miss 검색은 여전히 `ConnectTimeout`(connect 4.5초)이다. 해외 cloud fetch에서는 `ebook.splib.or.kr`과 본 사이트 `www.splib.or.kr` 모두 응답이 없었고 같은 조건의 강서는 응답했다. 도메인 단위 접속 정책일 가능성을 시사하지만 원인은 미확정이며 승인된 우회 경로는 아직 없다.

전체 검색의 QA 책 일치·실패 범위·cache miss/hit, 신고 목록 HTTP 200·`unavailable=false`, sitemap XML도 재검수했다. 각 조건의 단일 표본이며 속도·가용률로 일반화하지 않는다. 정확성 안전장치의 구현·검증 완료와 성동의 상태 조회 실패·강서/송파 연결 미복구는 구분한다.

### 나머지 감사 항목

1. (2026-12-04 복구) Search Console 실수집을 키 없는 Workload Identity로 복구했다([설정 기록](google_analytics_access.md), PR #71·#72). 이전 상태: SEO Growth 예약 실행은 2026-10-26 이후 확인한 표본 10건 모두 `Search Console credentials unavailable` → dry-run fallback이었다(워크플로는 성공 표시, 실제 수집 0). `GSC_OAUTH_TOKEN_JSON`은 무효, `GSC_SERVICE_ACCOUNT_JSON`은 비어 있다. 복구 경로: 서비스 계정 생성·JSON 키 → Search Console 속성 사용자 추가 → 저장소 secret 등록(키 원문은 사람이 직접 입력) → `gh workflow run seo-growth.yml -f mode=audit -f auth_failure_mode=fail`(PR #69)로 실제 수집 확인. 현재 SEO Growth는 GA4 Data API를 사용하지 않으므로 GA4 뷰어 권한은 향후 사용자 지표 자동화용이다. 운영 페이지의 GA4 `g/collect` 전송은 확인했으나 속성 수집은 미확인.
   GSC 인증 유지·재만료·실수집 검증, GA 내부 방문/QA 실제 제외, 맞춤항목 처리와 미완성 기간 이후 집계 확인. 이벤트 실수집은 원시 수치를 공개하지 않고 ignored 보고서에 근거를 남긴다
2. 검색 cache/동시 요청/partial 신뢰는 앞선 QA·배포를 확인했다. 후속 deadline/cache 변경도 회귀를 통과했다. 릴리즈는 CI·배포·live smoke까지 확인한다.
3. 상세 후보 공통 deadline, 도봉 fallback 협력형 시간 예산, 상태 TTL cache 상한은 구현·QA 완료. 실행 중 HTTP 강제 중단/전체 hard wall과 공급사별 TLS 예외 범위는 남은 한계이며 별도 조사한다
4. 신고 목록의 후속 production 읽기 검증은 완료했으며 과거 공개 신고의 개인정보는 별도 점검. 이번 코드가 과거 개인정보를 자동 제거하지는 않음
5. 기능별 회귀가 확보된 뒤 `app_search.py`와 공통 CSS를 점진적으로 분리. 대규모 구조 변경과 디자인 변경을 한 번에 섞지 않는다
