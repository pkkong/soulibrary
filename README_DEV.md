# Soulib Development Guide

이 저장소의 기준 원본은 GitHub `pkkong/soulibrary`입니다. 기본 개발환경은 GitHub Codespaces입니다. 로컬 PC는 프로젝트 파일을 보관하는 장소가 아니라, GitHub/Codex/Codespaces에 접속하는 단말로 봅니다.

## 기본 원칙

- 작업은 GitHub Codespaces에서 합니다.
- 회사 컴퓨터, 집 컴퓨터, 핸드폰에는 프로젝트 파일을 둘 필요가 없습니다.
- 로컬 clone은 긴급 복구나 특수 테스트가 필요할 때만 사용합니다.
- 코드, 템플릿, 설정, 문서는 GitHub에 커밋합니다.
- 로컬 DB, 크롤링 산출 CSV, 캐시, 로그, 개인 토큰은 GitHub에 올리지 않습니다.
- DB 없는 실시간 검색을 기본 개발 모드로 봅니다.
- PostgreSQL은 공유 서재 영속 저장 같은 현재 운영 기능, 관리자/데이터 품질/로컬 DB 작업 같은 선택 기능, 과거 검색/SQLite rebuild 같은 레거시 후보를 구분해서 다룹니다.

## 에이전트 운영 방식

Codex 메인 채팅방은 기획, 계획, 감시, 리뷰, 검증, 운영 지침 변경 필요성 기록을 맡고, 실제 구현과 지시서 수정은 기본적으로 역할별 서브에이전트에게 위임합니다.

자세한 팀 구조와 위임 규칙은 [AGENTS.md](AGENTS.md)를 기준으로 합니다.

작업 시작 전에는 반드시 아래 중 하나로 분류합니다.

```text
Direct
Explorer-required
Worker-required
Instruction Steward Worker-required
QA-required
```

코드, 화면, 블로그, 자동화 변경은 기본적으로 `Worker-required` 또는 `QA-required`입니다. `AGENTS.md`, `README_DEV.md`, `docs/tasks.md` 같은 지시서/MD 운영 규칙 변경은 기본적으로 `Instruction Steward Worker-required`입니다.

메인 채팅방은 지시서를 직접 고치기보다 변경 필요성 기록, Worker 위임, 리뷰, 커밋/푸시를 맡습니다. 단순 오타 또는 깨진 링크 1줄 수정만 `Direct` 예외로 허용하고, 이 경우에도 직접 처리 사유를 남깁니다.

브라우저 세션이 만료돼도 기존 connector·CLI·CI와 승인된 접근 경로부터 확인하고 가능한 작업을 계속합니다. 로그인 요청은 실제 필요한 권한이 없다는 확인 뒤에 최소한으로 하며, 새 인프라의 추가 접근 요건과 기존 배포 장애를 구분합니다. 세부 기준은 [AGENTS.md의 배포와 운영 감시](AGENTS.md#배포와-운영-감시)를 따릅니다.

## Codespaces에서 시작

GitHub 저장소에서 아래 순서로 엽니다.

```text
Code > Codespaces > Create codespace
```

Codespaces가 열리면 `.devcontainer` 설정으로 Python 환경을 만들고 `requirements.txt`를 설치합니다.

기본 사용자-facing Flask 런타임은 `requirements.txt`만 설치합니다. Vercel production 배포와 로컬/컨테이너 실행 경로 모두 이 파일을 기준으로 하며, DB 없는 실시간 검색, 공유 서재 fallback, 오류 신고, 블로그/상태 API에 필요한 최소 패키지만 둡니다.

크롤러, CSV/PostgreSQL 적재, 데이터 품질 관리자, Search Console 분석 같은 data/admin 작업은 별도 보조 의존성이 필요합니다.

```bash
pip install -r requirements-data.txt
```

서버 실행:

```bash
python web/app_search.py
```

기본 URL:

```text
http://127.0.0.1:5001/
http://127.0.0.1:5001/search
```

Codespaces에서는 포트 `5001`이 자동 포워딩됩니다. 모바일이나 다른 컴퓨터에서는 포워딩된 브라우저 URL로 확인합니다.

## 작업 완료 기준

작업 완료는 파일 수정만을 뜻하지 않습니다. 아래까지 끝나야 완료입니다.

```text
작업 분류와 담당 역할 선언
→ 필요한 서브에이전트 위임
→ 코드 또는 문서 수정
→ Worker/Editor/QA 보고 확인
→ 메인 채팅방 리뷰
→ 반복 지적이면 사용자 지적과 반영 문서 규칙 매핑 확인
→ 검증 실행
→ Codespaces에서 실행 확인
→ python scripts/smoke_test.py 통과
→ commit/push
→ main 반영
→ GitHub Actions smoke test 통과
→ Vercel production 배포와 live smoke test 통과
```

서비스 검토, 검색 성능, 이용자 분석, 피드백과 레거시 삭제의 추가 게이트는 [docs/service_observability.md](docs/service_observability.md)를 따른다. 검색 변경은 실제 `/api/live_search` 응답과 부분 실패를 확인하고, 분석 설치 여부와 실제 데이터 수집을 구분한다. 검색어·방문자·이용 데이터 수집은 현재 사용자 승인 범위이며, 원시 운영 지표와 자세한 감사 보고서는 공개 커밋에서 제외한다.

사용자 상태 문구는 [docs/UX_UI_Guide.md](docs/UX_UI_Guide.md)에 따라 UX/UI Designer가 표시 조건과 자연스러운 표현을 먼저 검수한다. 정상 검색·필터·상세 추가 조회 중을 실제 실패와 구분하고, 타이머만으로 실패를 알리거나 경고를 중복 표시하지 않는다.

### 도서·신고 신뢰 회귀

Bookcube·강남·서울도서관·서울교육청도 요청 ID가 완전히 일치하는 책 하나의 상세/목록 상태만 읽으며, JSON/XML 응답도 ID와 명시 수량을 검증합니다. 다른 책·식별 근거 누락·중복 일치·누락/비정상 수량은 실패로 처리하고 cache하지 않으며 명시된 0은 보존합니다. 공급사별 필수 회귀는 [책 식별자·수량 검수](docs/service_observability.md#책-식별자수량저자-표시)를 따르고 오프라인 통과와 실제 production 상태 확인을 구분합니다.

YES24 상태는 요청한 책의 ID와 명시된 보유·대출·예약 숫자가 모두 확인돼야 성공으로 처리합니다. 직접 조회와 relay가 같은 parser를 사용하며, 잘못된 책·누락 숫자·중복 상태 블록은 실패로 처리하고 cache하지 않습니다. 명시된 0은 정상 값이며, 저자 이름 끝의 `저`·`글`·`역`은 이름의 일부일 수 있으므로 일괄 삭제하지 않습니다.

신고를 `해결됨`으로 표시하려면 GitHub issue가 `closed`·`state_reason=completed`이고, `OWNER`·`MEMBER`·`COLLABORATOR` 작성 댓글에 아래 섹션이 있어야 합니다. 섹션의 첫 내용 줄은 정확히 `조치 완료`이며, 댓글 작성 시각도 유효해야 합니다.

```markdown
## 처리 결과
조치 완료
```

위는 판정 계약 설명이며 댓글 발송 지시가 아닙니다. 화면에는 댓글 원문 대신 `신고하신 문제를 해결했습니다.`만 표시합니다. 근거를 확인하지 못한 종료는 `종료됨`으로 표시하며, 실제 문제가 해결되지 않았다고 역으로 단정하지 않습니다. 조회 한도와 실패 처리는 [공개 피드백 검수](docs/service_observability.md#공개-피드백)를 따릅니다.

```bash
python scripts/search_integrity_regression_test.py
python scripts/report_integrity_regression_test.py
python scripts/library_relay_regression_test.py
node scripts/frontend_regression_test.cjs
node scripts/convenience_regression_test.cjs
```

### 도서관 기억과 서재 백업·복원

도서관 필터에서 `선택한 도서관 기억하기`를 선택한 경우에만 이 브라우저에 저장하며, URL의 도서관 지정이 우선합니다. `전체 보기`는 기억한 선택을 지우지 않습니다. 내 서재의 백업은 모든 개인 서재를 JSON 파일로 내려받고, 복원은 검증·확인 후 기존 서재를 유지하며 새 서재로 추가합니다. 서버 전송·로그인은 없습니다.

백업은 `format="soulib-shelf-backup"`, 파일 `version=1`·내부 `state.version=2`, 최대 5MiB이며 서재·책의 ISO 날짜를 보존합니다. 백업·복원 전 기존 v2의 참조·메타데이터·`import_ref`도 엄격히 검증하며, 저장값이 null이거나 legacy 배열인 경우는 기존 정규화 경로를 사용합니다.

## 환경변수

필요한 값은 `.env.example`을 참고합니다. 기본 실시간 검색은 별도 DB 없이 실행됩니다.

주요 값:

```text
LIBRARY_SEARCH_PORT=5001
LIVE_SEARCH_TOTAL_TIMEOUT=5.8
LIVE_SEARCH_LIBRARY_TIMEOUT=4.5
LIVE_SEARCH_MAX_WORKERS=40
LIVE_DETAIL_TOTAL_TIMEOUT=8
STATUS_CACHE_SIZE=1024
DOBONG_STATUS_TOTAL_TIMEOUT=12
DOBONG_STATUS_ATTEMPT_TIMEOUT=4.5
```

상세의 제목 후보 조회는 `LIVE_DETAIL_TOTAL_TIMEOUT`을 공유하는 monotonic deadline으로 수행합니다. 일반 검색의 `deadline=None` 경로는 기존 전체 예산과 cache/single-flight 계약을 유지합니다. 도봉 상태 조회는 전체 예산을 확인하며 각 시도에 남은 예산과 `DOBONG_STATUS_ATTEMPT_TIMEOUT` 중 작은 값을 사용합니다.

검색/상세 cache의 기본 TTL은 `LIVE_SEARCH_TTL_SEC=600`, 일반 검색의 일부 결과 TTL은 `LIVE_SEARCH_PARTIAL_TTL_SEC=15`입니다. 호출자 deadline 때문에 불완전해진 검색 결과는 일반 검색 cache에 넣지 않습니다. 상태 API cache는 기존 `KYOBO_STATUS_TTL=120`과 새 `STATUS_CACHE_SIZE` 상한을 사용하는 TTLMemoryCache입니다. TTL은 외부 상태의 신선도를, 항목 수 상한은 warm process 메모리를 관리합니다.

이 예산은 다음 후보 시작과 대기를 제어합니다. Requests의 socket inactivity timeout은 HTTP 응답 전체의 경과 시간 상한이 아니므로, 이미 실행 중인 HTTP 요청의 강제 중단이나 정확한 8초/12초 전체 응답을 보장하지 않습니다. [Requests timeout 공식 설명](https://requests.readthedocs.io/en/latest/user/quickstart/#timeouts). 오류·부분 fallback·cache/flight 격리의 회귀 계약은 [service_observability.md](docs/service_observability.md)를 따릅니다.

PostgreSQL 환경변수는 DB 없는 실시간 검색에는 필요하지 않습니다. 현재 운영에서 필요한 경우는 공유 서재 영속 저장처럼 production 기능을 지원할 때이며, 관리자/데이터 품질/로컬 DB 작업은 선택적 작업으로 분리합니다. 과거 SQLite 검색, DB rebuild, SQLite -> PostgreSQL 마이그레이션 흐름은 기본 운영 경로가 아닌 레거시/삭제 후보입니다.

PostgreSQL이 필요한 작업에서만 아래를 설정합니다.

```text
DATABASE_URL=
DB_HOST=
DB_PORT=5432
DB_NAME=
DB_USER=
DB_PASSWORD=
DB_SSLMODE=require
```

공유 서재는 운영에서 기본값인 `SHARED_SHELVES_STORAGE=auto`를 사용합니다. `DATABASE_URL` 또는 `DB_HOST` 계열 env가 실제로 주입되면 PostgreSQL에 저장하고, 연결값이 없으면 로컬 JSON 저장으로 fallback합니다. 단, Vercel에서는 JSON 파일 fallback을 쓰지 않으므로 Supabase Postgres 연결값을 반드시 넣습니다. 로컬 smoke test나 DB 없는 개발에서는 `SHARED_SHELVES_STORAGE=json`과 `SHARED_SHELVES_FILE`을 사용할 수 있습니다.

Search Console 분석 자동화는 서비스 계정 또는 OAuth desktop client로 실행할 수 있습니다. credential과 token JSON은 `.secrets/` 또는 GitHub/운영 secret에만 보관하고 Git에는 올리지 않습니다.

서비스 계정을 쓸 때는 먼저 서비스 계정에 `soulib.kr` Search Console 속성 접근 권한을 부여합니다.

```text
GSC_SITE_URL=https://www.soulib.kr/
GSC_SERVICE_ACCOUNT_FILE=.secrets/search-console-service-account.json
GSC_SERVICE_ACCOUNT_JSON=
```

Google Cloud org policy로 서비스 계정 키 생성이 막힌 환경에서는 OAuth desktop client JSON을 내려받은 뒤 최초 1회 브라우저 인증으로 token 파일을 만듭니다. token 내용은 출력하지 않습니다.

```text
GSC_OAUTH_CLIENT_FILE=.secrets/search-console-oauth-client.json
GSC_OAUTH_TOKEN_FILE=.secrets/search-console-oauth-token.json
```

```bash
python scripts/search_console_report.py --authorize
python scripts/search_console_report.py
```

GitHub Actions용 OAuth token을 갱신할 때도 값은 출력하지 않고 파일에서 바로 secret으로 넣습니다.

```bash
gh secret set GSC_OAUTH_TOKEN_JSON --repo pkkong/soulibrary < .secrets/search-console-oauth-token.json
```

Search Console 인증값을 다룰 때는 token 원문이나 JSON 본문을 출력하지 않습니다. 실패 보고에는 secret 이름, 파일 경로, 권한 상태, 재인증 필요 여부만 남깁니다.

Search Console 스크립트의 인증 실패 처리 기준은 `--auth-failure-mode dry-run|fail`입니다. 기본값은 `dry-run`이며, token 만료나 권한 실패가 나도 빈 지표 JSON을 출력하고 exit 0으로 끝내서 GitHub Actions에 빨간 실패를 쌓지 않습니다. 실제 지표 복구 검증이나 CI에서 반드시 실패시켜야 하는 점검에는 `--auth-failure-mode fail`을 명시합니다.

exit 0 또는 workflow 성공은 실제 측정 성공을 뜻하지 않습니다. `dry_run`과 경고/step summary를 확인하고, 데이터 미수집을 이용자 0명으로 해석하지 않습니다. OAuth refresh 실패 시 사용자 재인증 또는 서비스 계정 접근 권한이 필요하며, GA4에 연결된 GSC 대시보드 조회와 API 자동화 복구는 별도로 확인합니다.

로컬 secret 상태와 tracked 파일 노출 여부는 아래 명령으로 확인합니다. 출력에는 값이 아니라 키 이름, 파일명, 패턴명만 나옵니다.

```bash
.venv/bin/python scripts/check_secret_hygiene.py --inventory
```

## SEO 자동 개선

SEO 자동화는 production 지표를 읽고 개선 후보를 만드는 보조 루프입니다.

```text
측정
-> 진단
-> 저위험 자동 수정 후보
-> 콘텐츠/UX 개선안
-> QA
-> PR 또는 초안
-> 배포 검증
```

기본 권한은 issue, Growth Queue, 자동 점검 결과와 사람 검토용 초안 작성까지입니다. 글 본문, 랜딩 문구, 이미지, 사용자-facing UI는 자동 발행하지 않습니다.

역할은 아래처럼 분리합니다.

- Growth Analyst: Search Console과 production 지표를 분석하고 우선순위를 정합니다.
- Technical SEO Worker: robots, sitemap, metadata, canonical, structured data 같은 저위험 기술 SEO 후보를 PR로 만듭니다.
- Content Writer: 콘텐츠나 랜딩 문구 초안을 작성하되 직접 발행하지 않습니다.
- Editor/Fact Checker: 문체, 사실관계, Soulib 검색 연결, 이미지 적합성을 검수합니다.
- QA/Release Worker: smoke test, live smoke, 배포 후 production 상태를 확인합니다.

운영 주기는 매일 audit, 주간 Growth Queue issue, 주간 저위험 수정 후보 정리를 기본으로 합니다. 자동화는 후보를 정리할 뿐이며, 실제 코드/콘텐츠 PR은 QA와 메인 리뷰 전에는 만들거나 병합하지 않습니다.

Search Console 검색어와 페이지 성과는 운영 데이터입니다. GitHub issue, PR 본문, Actions artifact에는 원시 query/page/CTR/position을 그대로 올리지 않고 요약된 공개용 문구만 남깁니다. 원본 JSON은 job 내부 또는 로컬 파일로만 확인합니다.

GitHub Actions에서 SEO 자동화를 실제 지표 기반으로 돌리려면 아래 값이 필요합니다. 값 원문은 로그에 출력하지 않습니다.

```text
Repository variable: GSC_SITE_URL=https://www.soulib.kr/
Repository variable: PRODUCTION_BASE_URL=https://www.soulib.kr
Repository secret: GSC_SERVICE_ACCOUNT_JSON 또는 GSC_OAUTH_TOKEN_JSON
```

OAuth token이 만료되거나 refresh에 실패하면 `SEO Growth`는 스크립트의 기본 `dry-run` fallback에 맡깁니다. 이 상태에서는 Search Console 원시 지표 기반 issue/초안 job은 건너뛰며, 실제 지표 자동화를 안정적으로 복구하려면 만료될 수 있는 `GSC_OAUTH_TOKEN_JSON`보다 `GSC_SERVICE_ACCOUNT_JSON` 전환을 우선합니다.

### 검색 유입 페이지

책 페이지(`/books`, `/books/<slug>`), 구별 전자도서관 안내(`/libraries`, `/libraries/<key>`), IndexNow 알림, 블로그 RSS(`/blog/rss.xml`)의 데이터 위치·공개 조건·자동화(`SEO Book Catalog` 워크플로, 배포 후 IndexNow 단계)는 [docs/seo_search_inflow.md](docs/seo_search_inflow.md)를 따릅니다. 책 카탈로그(`web/data/seo_books_catalog.json`)는 실검색이 필요해 GitHub Actions만 갱신하고, 사람은 후보 TSV만 고칩니다.

## 배포

`main`에 push 또는 merge되면 GitHub Actions가 먼저 smoke test를 실행합니다. smoke test가 통과하면 Vercel CLI가 production 배포를 실행하고, `https://www.soulib.kr` 기준 live smoke test를 다시 실행합니다.

현재 운영 entrypoint는 아래 경로입니다.

```text
vercel.json -> index.py -> web/app_search.py
```

`index.py`는 기존 `web/app_search.py`의 Flask `app`을 그대로 export하고, `vercel.json`은 모든 요청을 이 Flask 앱으로 보냅니다. Dockerfile은 로컬/컨테이너 실행 참고용이며 현재 자동배포 경로가 아닙니다. Cloudtype 서비스는 해지 대상이므로 `.cloudtype/` 설정은 유지하지 않습니다.

Phase 0 운영 경로 정리는 Cloudtype 시절 inventory 기록입니다. 현재 production 운영 기준은 [docs/production_operations.md](docs/production_operations.md)를 우선 확인하고, 레거시/보류 항목 분류는 [docs/phase0_operating_inventory.md](docs/phase0_operating_inventory.md)를 참고합니다.

main `iad1`과 선택적 `icn1` relay를 사용합니다. 성북·영등포·강서의 relay 검색·상태 조회 성공 기록이 있으나 2026-10-19 강서는 다시 검색·상태 조회 실패를 확인해 현재 미복구이며, 송파 소장형 YES24 `songpa_owned`도 미복구·relay 활성화 제외 상태입니다. 최신 후속 상태는 [작업 메모](docs/tasks.md), 송파의 근거와 재개·완료 기준은 [송파 연결 인수인계](docs/songpa_connectivity.md)를 확인합니다.

자동배포에는 GitHub Actions secret 세 개가 필요합니다.

```text
VERCEL_TOKEN
VERCEL_ORG_ID
VERCEL_PROJECT_ID
```

`VERCEL_TOKEN`은 `soulib-github-actions-deploy` 같은 전용 deploy token을 사용합니다. `VERCEL_ORG_ID`와 `VERCEL_PROJECT_ID`는 Vercel project link 정보와 같아야 합니다.

오류 신고는 GitHub Issues를 단일 저장소로 사용합니다. Vercel production에는 아래 런타임 secret/env가 유지되어야 합니다.

```text
PUBLIC_BASE_URL=https://www.soulib.kr
GITHUB_ISSUE_TOKEN=<Issues read/write token>
GITHUB_ISSUE_REPO=pkkong/soulibrary
DATABASE_URL=<Supabase Postgres pooler connection URL>
SHARED_SHELVES_STORAGE=auto
```

Docker 기본 실행은 DB 없는 검색 앱입니다.

```bash
docker build -t library-crawler .
docker run --rm -p 5000:5000 library-crawler
```

클라우드 플랫폼이 `PORT`만 주는 경우에도 `app_search.py`가 `PORT`를 읽습니다. `LIBRARY_SEARCH_PORT`가 있으면 그 값을 우선합니다.

Vercel은 루트 `index.py`가 기존 `web/app_search.py`의 Flask `app`을 그대로 export합니다. `vercel.json`은 모든 요청을 이 Flask 앱으로 보냅니다.

Vercel Functions 파일시스템은 배포 번들이 읽기 전용이고 `/tmp`만 임시 쓰기 공간입니다. 따라서 공유 서재 링크를 현재처럼 유지하려면 Vercel production에는 아래 값을 둡니다.

```text
PUBLIC_BASE_URL=https://www.soulib.kr
GITHUB_ISSUE_TOKEN=<Issues read/write token>
GITHUB_ISSUE_REPO=pkkong/soulibrary
DATABASE_URL=<Supabase Postgres pooler connection URL>
```

Supabase는 서버리스 환경에서 pooler connection string을 사용합니다. `DATABASE_URL`은 query option까지 그대로 `psycopg2`에 전달하므로 Supabase가 제공하는 `sslmode` 값이 보존됩니다. `DATABASE_URL` 대신 `DB_HOST`, `DB_PORT`, `DB_NAME`, `DB_USER`, `DB_PASSWORD`, `DB_SSLMODE` 조합을 쓸 수도 있지만, Vercel에서는 공유 서재를 JSON 파일 fallback으로 운영하지 않습니다.

### Vercel + Supabase 이전 기록

Cloudtype에서 Vercel + Supabase로의 이전은 완료된 운영 이력입니다. 재실행용 one-off migration script는 공개 저장소에서 제거했습니다.

복구나 재구성이 필요하면 아래 순서로 새 작업을 잡습니다.

1. Supabase `shared_shelves` schema를 `supabase/migrations/` 기준으로 확인합니다.
2. Vercel project env를 `docs/production_operations.md` 기준으로 다시 설정합니다.
3. `main` push 후 GitHub Actions와 live smoke를 확인합니다.

도메인 전환 전후에는 아래로 live check를 다시 실행합니다.

```bash
python scripts/live_smoke.py https://www.soulib.kr
```

## 커밋 기준

커밋 대상:

- `web/`, `scripts/`, `crawler/`, `pipeline/` 코드
- `templates`, `static` UI 파일
- `requirements.txt`, `Dockerfile`, `.devcontainer`, 문서

일반적으로 커밋하지 않을 것:

- `data/*.csv`, `data/*.json`
- `data/*.db`, `data/*.sqlite*`
- 로컬 캐시/상태 파일
- 크롤링 결과 CSV 변경분
- `.env`, 토큰, 개인 설정
- 로컬 백업 ZIP

`data/`에는 `README.md`만 Git에 남깁니다. 크롤링 결과, 과거 CSV DB, 임시 JSON, 로컬 SQLite/PostgreSQL 덤프는 필요할 때 각 작업 환경에서 생성하거나 별도 백업 위치에서 내려받습니다.

작업 전후 확인:

```bash
git status -sb
python scripts/smoke_test.py
```

## 로컬 clone이 필요한 예외 상황

아래 상황이 아니면 로컬 clone을 기본으로 쓰지 않습니다.

- 대용량 데이터 파일을 직접 검사해야 하는 경우
- 로컬 브라우저/OS 의존 버그를 재현해야 하는 경우
- Codespaces 네트워크에서 접근이 막힌 외부 서비스를 테스트해야 하는 경우

그 외에는 Codespaces에서 작업합니다.

## Mac mini로 이전

개인 Mac mini에서 이어서 작업하려면 회사 노트북의 프로젝트 폴더를 복사하지 말고 GitHub에서 새로 clone합니다.

자세한 절차는 [docs/MAC_MINI_MIGRATION.md](docs/MAC_MINI_MIGRATION.md)를 봅니다.

Mac mini에서 프로젝트를 내려받은 뒤 아래를 실행하면 기본 개발환경을 자동으로 만듭니다.

```bash
bash scripts/setup_mac.sh
```
