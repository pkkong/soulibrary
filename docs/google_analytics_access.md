# Google Search Console·GA4 키 없는 접근

마지막 설정·검증일: **2026-12-04(KST)**. 서비스 계정 JSON 키는 조직 정책(`iam.disableServiceAccountKeyCreation`)으로 생성할 수 없으므로 **키를 만들거나 secret에 저장하지 않는다.** 모든 접근은 짧은 수명의 토큰으로만 한다.

## 구성

| 항목 | 값 |
|---|---|
| Google Cloud 프로젝트 | `project-49fcfd63-fb99-4416-94f` (번호 `8174482050`) |
| 서비스 계정 | `soulib-analytics@project-49fcfd63-fb99-4416-94f.iam.gserviceaccount.com` |
| Workload Identity 풀/공급업체 | `github` / `github-pkkong` (issuer `https://token.actions.githubusercontent.com`, 조건 `assertion.repository_owner == 'pkkong'`) |
| GitHub 측 권한 | `principalSet://…/workloadIdentityPools/github/attribute.repository_owner/pkkong` → `roles/iam.workloadIdentityUser` (pkkong의 모든 저장소) |
| 로컬(맥) 측 권한 | 소유자 Google 계정 → `roles/iam.serviceAccountTokenCreator` |
| 사용 API | Search Console, Analytics Data, Analytics Admin, IAM Credentials, STS |
| Search Console | URL-prefix 속성 `https://www.soulib.kr/`(HTML 메타태그로 소유 확인, 템플릿에서 삭제 금지)에 서비스 계정 **전체** 권한 |
| GA4 | 속성 `soulib`(속성 ID `520644239`)에 서비스 계정 **뷰어** |

## GitHub Actions에서 쓰기 (pkkong의 어떤 저장소든)

```yaml
permissions:
  contents: read
  id-token: write
steps:
  - uses: google-github-actions/auth@v2
    with:
      workload_identity_provider: projects/8174482050/locations/global/workloadIdentityPools/github/providers/github-pkkong
      service_account: soulib-analytics@project-49fcfd63-fb99-4416-94f.iam.gserviceaccount.com
```

이후 Google 클라이언트 라이브러리는 `GOOGLE_APPLICATION_CREDENTIALS`(external_account)를 자동으로 사용한다. Soulib의 `scripts/seo_growth_audit.py`는 이 파일을 `google.auth`로 읽는다.

## 맥 로컬에서 쓰기 (모든 프로젝트 공통, 1회 설정)

```bash
gcloud auth application-default login \
  --impersonate-service-account=soulib-analytics@project-49fcfd63-fb99-4416-94f.iam.gserviceaccount.com \
  --scopes=https://www.googleapis.com/auth/cloud-platform,https://www.googleapis.com/auth/webmasters.readonly,https://www.googleapis.com/auth/analytics.readonly
```

한 번 로그인하면 `~/.config/gcloud/application_default_credentials.json`(impersonated, 키 아님)이 생겨 맥의 모든 프로젝트에서 `google.auth.default()`가 같은 권한으로 동작한다.

맥 mini 설정 기록(2026-12-04): Homebrew가 없고 기본 Python이 3.9라 공식 설치 스크립트가 `TypeError: unsupported operand type(s) for |`로 실패했다. `uv`로 Python 3.12를 설치하고 `CLOUDSDK_PYTHON`(`~/.zshrc`)을 지정한 뒤 `~/google-cloud-sdk/install.sh`로 설치했다. 위 로그인 후 `searchconsole.googleapis.com/webmasters/v3/sites`에서 `https://www.soulib.kr/`·`siteFullUser`를 확인했다.

## 검증 방법과 결과

- `gh workflow run seo-growth.yml -f mode=audit -f auth_failure_mode=fail` — 인증·속성 권한이 없으면 실패한다.
- 2026-12-04 실행: 인증 단계 성공, dry-run fallback 경고 0건(실제 수집). 이전 예약 실행은 10-26~12-01 표본 모두 fallback이었다.
- 공개 저장소이므로 artifact·issue에는 `seo_opportunity_planner.py`가 걸러낸 공개 요약만 올린다. 실제 수치·검색어는 로그/문서/PR에 남기지 않는다.

## Naver

네이버 서치어드바이저는 소유 확인 메타태그(`naver-site-verification`)만 템플릿에 있고, 공식 통계 조회 API가 없어 자동 수집 대상이 아니다.
