# 검색 유입 페이지 운영 (책 페이지 · 구별 도서관 안내 · IndexNow · RSS)

2026-12-03 도입. 검색엔진(네이버·구글·빙)에서 "책 제목 + 전자책/전자도서관", "OO구 전자도서관" 같은 검색어로 들어오는 사람을 받기 위한 공개 페이지와 그 데이터·자동화를 정리한다.

## 1. 책 페이지 `/books/<slug>`

### 무엇을 보여 주나

- 위에서부터: 표지·제목·저자·출판사 → 대출 가능 도서관(실시간, `/api/live_book_detail` 하이드레이션) → **책 소개 글**(`content/books/<slug>.md`, 있을 때만) → **이 책을 소개한 글**(이 책 카드가 들어간 블로그 글, 최대 3개) → **같은 글에서 함께 소개한 책**(그 블로그 글들의 다른 카드 책, 최대 8권; 책 페이지가 있으면 책 페이지로, 없으면 글의 해당 카드로 링크). 블로그에 안 나온 책은 같은 저자의 다른 책만 보여 주고, 그것도 없으면 칸을 숨긴다. 소장 도서관 겹침 같은 기준으로 관계없는 책을 채우지 않는다(2026-12-03 사용자 피드백).
- 블로그 ↔ 책 페이지 연결: 블로그 책 카드(`[[soulib-search:…]]`)는 제목·저자가 맞는 책 페이지가 있으면 `/books/<slug>`로, 없으면 기존처럼 검색으로 간다(`seo_books.find_seo_book`, 검색 링크는 `data-search-href`에 남김).
- 책 소개 글은 그 책을 다룬 실제 기사·서평·인터뷰를 블로그처럼 정리한 3~5문단이다. 작성 규칙과 검수는 `content/books/_README.md`, `scripts/book_story_check.py`. 글이 없는 책은 아무 문단도 보이지 않는다.
- 모든 페이지에 똑같이 들어가는 안내 문단(빌려 읽는 법), 지역 칩 버튼 묶음, 화면 위치 표시는 쓰지 않는다(2026-12-03 사용자 피드백: 불필요한 버튼·같은 내용 반복). 같은 정보는 실시간 도서관 목록과 `/libraries`가 이미 준다.
- 서버 렌더 중에 live 조회를 하지 않는다(smoke가 막는다).
- 검색엔진용: `<title>` "{제목} 전자책 무료 대출 - 서울 전자도서관 N곳 소장", 설명은 소개 글 첫 문장(없으면 기본 요약), JSON-LD `Book`+`BreadcrumbList`, `og:image`.

### 데이터

| 파일 | 내용 | 누가 바꾸나 |
|---|---|---|
| `web/seo_books.py` `_SEO_BOOK_ROWS` | 수동 지정 100권(기존). slug 고정 | 사람 |
| `web/data/seo_book_candidates.tsv` | 후보 `제목<TAB>저자` 약 2천 줄(연간 베스트셀러·스테디셀러·고전·분야별) | 사람/에이전트 |
| `web/data/seo_books_catalog.json` | 실검색으로 소장이 확인된 책 스냅샷(소장 도서관, 표지, 확인일)과 탈락 목록 | **GitHub Actions만** |

- `data/`는 `.vercelignore`로 배포에서 빠지므로 배포에 필요한 데이터는 `web/data/`에 둔다.
- 공개 조건: 제목·저자 일치 점수 70 이상(`seo_books._best_validation_match`), 또는 60 이상이면서 제목 일치/유사·저자 일치/유사 **그리고** 서로 다른 지역(구/서울도서관/교육청) 2곳 이상 소장. 조건을 못 넘으면 페이지를 만들지 않는다(얇은 페이지 방지).
- 수동 100권과 같은 책(제목+저자 키)이 카탈로그에 있으면 기존 slug를 유지한 채 스냅샷만 붙는다. 카탈로그 전용 책은 `_slugify(title)`로 한글 slug를 만들고 충돌 시 `-2`를 붙인다.

### 자동화: `.github/workflows/seo-book-catalog.yml`

- 실행: 후보 TSV나 빌더 스크립트가 main에 바뀔 때, 매주 일요일 03:13 KST, 수동 실행.
- `scripts/build_seo_book_catalog.py`가 live search로 후보를 확인한다(동시 4개, 최대 5시간, 100권마다 중간 저장). 3주 지난 책은 재확인, 탈락 책은 45일 뒤 재시도.
- smoke 통과 후 카탈로그를 main에 커밋하고, `GITHUB_TOKEN` push는 다른 워크플로를 깨우지 않으므로 `gh workflow run vercel-deploy.yml -f indexnow_before=<이전 sha>`로 배포를 직접 시작한다.
- 로컬 샌드박스는 외부 네트워크가 막혀 있어 빌더를 돌릴 수 없다. 후보만 고쳐 push하면 Actions가 처리한다.

### 후보 추가 방법

`web/data/seo_book_candidates.tsv`에 `제목<TAB>저자` 줄을 추가해 main에 push. 국내 출간 제목 그대로(부제·판본 표기 없이). 틀린 제목은 검증에서 탈락할 뿐 페이지가 생기지 않는다.

## 2. 책 목록 `/books`

카탈로그 책을 소장 지역 수 순으로 120권씩 페이지(`?page=N`) 표시. 각 책 페이지와 구별 안내로 내부 링크를 몰아준다.

## 3. 구별 전자도서관 안내 `/libraries`, `/libraries/<key>`

- 27곳: 25개 구 + `seoul`(서울도서관) + `sen`(서울시교육청). 키는 `config.LIBRARIES` 코드에서 `_owned/_subs`를 뗀 값(`sen_owned/sen_subs` → `sen`).
- 구조(소장형/구독형, 공급사, 바로가기)는 `config.LIBRARIES`에서 자동으로 나온다.
- 이용 자격·가입·대출 규칙·읽는 앱·구독형 안내는 `web/data/library_guides_research.json`(공식 사이트 확인분)에서 읽는다. 확인 못 한 항목은 비워 두고 화면에 내지 않는다(대신 공식 안내 링크 문구). 페이지에 확인 기준일과 출처 링크를 표시한다.
- 페이지 안의 검색창은 `libraries=<코드들>`을 붙여 그 지역 도서관만 검색한다.
- 그 지역이 소장한 카탈로그 책 상위 12권을 보여 준다(책 페이지 ↔ 안내 페이지 상호 링크).
- 규정은 바뀐다. 조사 JSON은 반기마다 다시 확인하고 `checked_at`을 갱신한다.

## 블로그 자동 발행과의 연계

매일 이슈 연계 블로그 예약 작업이 글을 발행할 때 같은 실행에서:
1. 글에 나온 책이 책 페이지가 있는데 소개 글이 없으면 소개 글을 쓴다(작성 → 다른 에이전트 출처 대조).
2. 책 페이지가 없는 책은 `web/data/seo_book_candidates.tsv`에 추가한다(다음 카탈로그 실행에서 검증되면 페이지가 생기고, 블로그 카드가 자동으로 그 페이지를 가리킨다).
3. 남는 여력으로 소장 도서관 많은 순서의 밀린 책 20권 안팎을 더 쓴다(작성자 2명 + 별도 검수자).
4. 월요일 실행에서는 교보·예스24·알라딘 주간 종합 베스트셀러 중 후보 TSV에 없는 책을 최대 40권 추가한다. 카탈로그 워크플로가 실검색으로 소장을 확인한 책만 페이지가 된다.
5. 예약 작업은 검색·상세·블로그 코드를 수정하지 않는다(콘텐츠·후보 파일만). 실행 끝에 실검색 API가 정상인지 확인한다.

## 서비스 안 진입점

- 홈 검색창 아래: "인기 전자책 둘러보기"(`/books`), "우리 구 전자도서관 가입 방법"(`/libraries`)
- SEO 랜딩(`/ebook-search` 등) "관련 안내" 첫 두 줄
- 구별 안내 페이지 → 그 도서관의 인기 전자책 → 책 페이지

## 4. IndexNow (네이버·빙 즉시 알림)

- 키: `web/app_search.py`의 `INDEXNOW_KEY`, 키 파일은 앱이 `/<key>.txt`로 서빙. 키는 공개값이다(프로토콜상 비밀 아님).
- `vercel-deploy.yml` 배포 후 `scripts/indexnow_submit.py`가 바뀐 공개 URL만 `searchadvisor.naver.com/indexnow`와 `api.indexnow.org/indexnow`에 POST한다.
  - 블로그 글 추가·수정 → `/blog/<slug>`, `/blog`
  - 책 소개 글 추가·수정(`content/books/<slug>.md`) → `/books/<slug>`
  - 카탈로그 변경 → 새 책 또는 소장 지역 수가 바뀐 책 `/books/<slug>`, `/books`
  - 안내 데이터 변경 → `/libraries/*`
- 전체 재제출: 배포 워크플로 수동 실행 시 `indexnow_all=true`, 또는 `web/data/indexnow_full_resubmit.txt` 내용(날짜)을 바꿔 push. 같은 URL을 이유 없이 반복 제출하지 않는다.
- 이 단계는 `continue-on-error`라 실패해도 배포는 성공으로 남는다. 응답 코드(200/202 정상, 403 키 미확인, 429 과다)만 로그에 남긴다.

## 5. RSS `/blog/rss.xml` (`/rss.xml` 동일)

최근 30개 글. 모든 페이지 `<head>`에 `rel="alternate"`로 노출. 네이버 서치어드바이저 "RSS 제출"에 이 주소를 등록하면 새 글 수집이 빨라진다(사이트맵 `https://www.soulib.kr/sitemap.xml`도 함께 제출).

## 5-1. 검색 상세 화면과 책 페이지의 관계

- 사이트 안 검색에서 들어가는 상세(`/live_book?...`)는 같은 책의 `/books/<slug>`가 있으면 `<link rel="canonical">`로 책 페이지를 가리킨다. 화면은 바뀌지 않는다.
- 책 페이지 조회(`find_seo_book`)가 실패해도 상세·블로그 카드·책 페이지는 그 부분만 빼고 정상 렌더된다(try/except). smoke가 조회를 일부러 실패시켜 이 동작을 검사한다.

## 6. 사이트맵

- `/sitemap.xml` 인덱스 → `/sitemap-static.xml`(홈·검색·블로그·`/books`·`/libraries`·27개 안내·블로그 글), `/sitemap-ebooks.xml`(책 페이지, lastmod=소장 확인일), 기존 `/sitemap-books-N.xml`.

## 7. 검증

- `python scripts/smoke_test.py`가 확인: 사이트맵 포함, 안내 27곳 링크, 안내 페이지 구조·404, `/books` 렌더, RSS, IndexNow 키 파일, 스냅샷이 있는 책 페이지(소장 지역 링크·og:image·BreadcrumbList), 카탈로그 전용 책 페이지, 안내 페이지의 소장 책 목록.
- 배포 후 확인: `https://www.soulib.kr/libraries`, `/books`, 임의의 책 페이지, `/blog/rss.xml`, 키 파일.

## 도입 때 겪은 함정 (재발 방지)

- `.vercelignore`의 `data/`가 앵커 없이 쓰여 있어 `web/data/`까지 배포에서 빠졌다 → `/data/`로 고정. `live_smoke.py`가 `/books`에 책이 0권이거나 `/libraries/jongno`에 조사 규칙이 없으면 배포를 실패 처리한다.
- Vercel Python 런타임이 한글 경로를 WSGI 규약과 다른 형태(퍼센트 인코딩 또는 유니코드)로 넘겨 한글 slug 책 페이지가 404였다 → `app_search._NormalizePathInfo` 미들웨어. smoke가 세 가지 PATH_INFO 형태를 모두 검사한다.
- 카탈로그 후보에는 출판사가 없어 "제목 유사 + 저자 일치" 실물 매칭이 60점대에 머문다 → 60점 이상이면서 제목·저자가 모두 맞으면 공개(규칙 버전 2). 규칙 버전이 바뀌면 탈락 목록을 다시 확인한다.

## 남은 일 (사람 손이 필요한 것)

- 안내 데이터 확인 현황(2026-12-03): 공식 출처로 자격·대출·앱을 모두 확인한 곳 9곳(종로·광진·동대문·도봉·은평·서대문·강남·강동·서울도서관), 일부만 확인 9곳(중구·용산·강북·노원·마포·서초·동작·강서·구로·교육청 등), 미확인(성동·중랑·성북·양천·금천·관악·영등포·송파 소장형). 교보 플랫폼 공통 안내(`/elibrary-front/helpDesk/libraryGuide.ink`)에는 권수가 없고, 수치는 각 구립도서관 홈페이지의 "전자책 이용안내"에 있다. 일부 사이트는 robots 차단·JS 렌더링이라 실제 브라우저로 확인해야 한다. 확인되면 `web/data/library_guides_research.json`의 해당 항목을 채우고 `checked: true`.
- JSON 문장 안의 "(… 미확인)" 메모는 화면에서 자동으로 지워진다(`library_guides._public_text`). 강남 이용 자격은 2019년 구청 공지 기준이라 재확인이 필요하다.

- 네이버 서치어드바이저에 사이트맵·RSS 제출, 구글 서치콘솔에 사이트맵 제출(로그인 필요).
- GA4에서 `/books/*`, `/libraries/*` 유입 추이 확인(원시 수치는 공개 저장소에 남기지 않는다).
