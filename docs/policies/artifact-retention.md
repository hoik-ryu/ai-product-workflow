# 산출물 분류·보관 정책 (v4)

> 적용 범위: AI Product Workflow를 쓰는 모든 제품 저장소. 이 정책은 **앞으로 생기는 산출물**에 적용합니다.
> 기존 프로젝트의 파일·승인 기록·`state.yaml`·`design.json`·`build.json`·`change.json`은 자동으로 옮기거나 다시 쓰지 않습니다.
> 기존 기록을 새 형식으로 줄이는 일은 사용자가 승인한 공식 이관 명령(§7)으로만 합니다.
> v2(2026-12): 생명주기 4유형(§1.1)과 자동 정리(§5)를 구현했습니다. 이미 Git에 추적·staged된 파일은 자동 정리가 지우지 않습니다.
> v3(2026-12-10): 엔진 기록 경량화. 원시 측정 리포트 생명주기(§5.5), 증거 무결성 확인(§5.6), 상태 파일 정규화와 공식 이관·보관소(Archive, §7)를 추가했습니다.
> v4(2026-12-11): 엔진 책임 분리(§8). Build 검증 범위 분류·고정(pb-scope/v2), 세 엔진 판정 스냅샷과 공통 보호 적용(자동 복구·중단 표시),
> 보관소 manifest v2와 복구 등급(§7.3), 정리 fail-closed(Build 범위 보호), 조회 명령 읽기 전용, 권장 ignore v2와 `gitignore-check`(§4)를 추가했습니다.
> 원본 보관 기간을 일괄로 정하지 않습니다(예: 30일 뒤 삭제 없음). 보관소는 Git에서 같은 SHA-256 원본을 복구할 수 있을 때만 지울 수 있습니다.

**핵심 원칙**: 사용자 확인이 필요 없고 후속 작업·최종 검증에 필요하지 않은 산출물은 **생성 목적을 달성한 직후 삭제**합니다.
AI 자체 확인용 Preview 캡처, 브라우저 스크린샷, 중간 측정 이미지, 반복 검증 산출물은 영구 보존하지 않습니다.
보관 기한(기본 14일)은 정상 산출물을 14일 두라는 뜻이 아닙니다. 비정상 종료 등으로 **남은** 산출물에만 적용합니다.

배경: SMAPSH 튜토리얼(SCR-101~103) 개발 중 Git 변경 파일이 1,460개까지 늘었습니다(정리 후 873개). 대부분은 엔진 명령이 만든 파일이 아니었습니다.
에이전트가 검토용으로 직접 만든 캡처·프레임·보드·측정 JSON(`design-explore/review/**` 약 400개, PNG 484개)이 원인이었습니다.
엔진에는 이런 일회성 결과를 둘 **정해진 저장소 밖 위치**가 없었습니다. 그래서 저장소 안에 임의 폴더가 생겼습니다.
그중 일부를 승인 문서(06·07)가 인용하면서, 임시 파일과 승인 근거가 한 폴더에 섞였습니다.

## 1. 분류 기준

| 분류 | 정의 | 판정 질문 | Git |
|---|---|---|---|
| **A. PRODUCT** | 실제 서비스가 쓰는 자산 | 제품 빌드·런타임이 이 파일을 읽는가? | 추적 |
| **B. APPROVAL** | 승인·재현에 꼭 필요한 자료 | 승인 해시·선택 기록·보존 집합에 들어 있거나 승인 문서가 경로로 인용하는가? | 추적 |
| **C. TEMP** | 일회성 탐색·검증·디버깅 결과 | 같은 명령을 다시 실행하면 만들 수 있고, 어떤 승인 기록도 이 파일을 가리키지 않는가? | 제외(가능하면 저장소 밖) |

애매하면 **B로 봅니다**. 승인 기록이 가리키는 파일을 TEMP로 잘못 분류하면 재현이 깨집니다. TEMP를 B로 잘못 분류하면 파일 수만 늘어납니다.

### 1.1 생명주기 유형(4유형 + 이관 보관소)

| 유형 | 예 | 생성 위치 | 보존 조건 | 삭제 시점 | Git |
|---|---|---|---|---|---|
| **Permanent** | 제품 코드·자산, 기획·디자인 문서, 상태 파일, 계약 | 저장소 | 항상 | 없음(엔진은 지우지 않음) | 추적 |
| **Approval** | 프리뷰 트리, 탐색 보존 집합·`selection/evidence`, UI 검토 묶음, 수동 증거(EM) 파일, 승인 패치·제출이 가리키는 화면 검증 실행(이미지 포함 원본) | 저장소 | 승인 기록이 경로·해시로 가리키는 동안, 승인 대기 중에는 무조건 | 엔진은 지우지 않음(승인 기록이 대체돼 참조가 사라진 실행만 Evidence 규칙으로) | 추적(화면 검증 이미지는 Git 제외·디스크 보존) |
| **Evidence** | build 실행 요약·리포트·로그, CR `report.json`·`measure-spec.json` | 저장소 안 엔진 폴더 | 현재 검증·승인·E3·고정 증거·미해결 실패가 참조하는 동안 + 해결된 실패 최근 2개 | 대체되면 자동 정리 | build: 제외 / CR 리포트·명세: 추적 |
| **Temporary** | AI 자체 확인 캡처, 대체된 실행의 스크린샷, 중간 측정, 테스트 출력, 원시 측정 리포트(`shots/report.raw.json`, §5.5) | 저장소 밖 TEMP 루트(또는 Git 제외 엔진 폴더) | 사용 중·보관 표시(KEEP)·상태 파일 참조가 있을 때 | 사용 완료 즉시. 남은 것은 마지막 활동 후 보관 기한(14일) | 제외 |
| **Archive**(v3) | 공식 이관 직전 원본(상태 파일·리포트) | 저장소 밖 TEMP 루트 `kept/state-compaction/<시각>/`(MANIFEST.json·원본·AFTER.json) | 이관 원본을 Git에서 같은 SHA-256으로 복구할 수 없는 동안 | 기간으로 지우지 않음. `--release-archive`가 Git 복구 가능을 확인한 뒤에만 | 제외 |

## 2. 현재 엔진 산출물 지도

| 단계 | 경로(생성 주체) | 분류 | 현재 Git 처리 |
|---|---|---|---|
| 기획·디자인 문서 | `docs/planning/*`, `docs/design/00–07` (Claude 작성, 엔진 해시) | B | 추적 |
| 상태·승인 | `.ai-workflow/state.yaml`, `design.json`, `build.json`, `build/ledger.json` (엔진) | B | 추적 |
| 백업 | `.ai-workflow/backup/**` (엔진, 단일 슬롯) | B(복구용) | 추적(프로젝트 선택) |
| Design Exploration 라운드 | `design-explore/<R>/brief.md`, 선택 시안 `plan.md`·렌더·`critique.md`, `selection/selection.json`, `selection/evidence/*`, `_assets/`(등록 자산 라운드 사본) (Claude 작성 + 엔진 복사) | B(보존 집합·파일별 해시) | 추적 |
| 미선택 시안 | `design-explore/<R>/<미선택>/` | TEMP(해시는 선택 기록에 남음) | `design-explore/.gitignore`(엔진 생성) |
| 탐색 측정 | `design-explore/<R>/shots/<run>/` (report.json·measure-spec.json·스크린샷, `explore-verify`) | TEMP(단, `design.json`이 report 경로·sha256을 기록) | `design-explore/.gitignore`의 `*/shots/` |
| 비교 페이지 | `design-explore/<R>/compare.html`, `compare/` (`explore-compare`) | TEMP(재생성 가능) | `design-explore/.gitignore` |
| 레퍼런스 원본 | `design-explore/references/*/original.*` | TEMP·개인정보(사용자가 `track`한 것만 B) | `design-explore/.gitignore` |
| Design Direction | `docs/design/07-design-direction.md`, `design-profile/theme.json`, 후보 테마(`<R>/<시안>/theme.json`·`tokens.css`), `selection/adoption/*` | B | 추적 |
| 시각 자산 | `design-profile/assets/**` (`explore-asset`) | A·B | 추적 |
| Design Preview | `design-preview/**` (트리 해시 = 프리뷰 승인 해시. `node_modules`·`dist`·`.vite` 제외) | B | 추적(`design-preview/.gitignore`는 빌드 결과만 제외) |
| Preview Review | `docs/design/06-preview-review.md` | B | 추적 |
| Preview Review 캡처 | 엔진 등록 경로 없음 → `temp-dir`(저장소 밖)에 쓰고 사용 후 `temp-clean --release` | TEMP(06이 인용한 파일만 B) | 저장소 밖. 저장소 안 임의 폴더는 `check`가 경고(v2) |
| 브라우저 검증(build) | `.ai-workflow/build/evidence/<B>/runs/<run>/reports/` (`PB_REPORT_DIR`), `attempts/*.log` | Evidence(요약·해시는 build.json에 기록) | `.ai-workflow/build/.gitignore`(엔진 생성). 대체된 실행 자동 정리(§5) |
| UI 검토 묶음 | `.ai-workflow/build/ui/<B>/brief.json`·`plan.json`·`review.json` | B | 추적 |
| 화면 검증(변경 요청 M1) | `.ai-workflow/changes/<CR>/runs/<run>/`(report.json·measure-spec.json·shots/) | Evidence(리포트·명세) + 이미지(`shots/`). 현재·제출·승인 실행은 Approval | `shots/.gitignore`(`*`, 엔진 생성 — v2). 리포트·명세는 추적. 대체된 실행 자동 정리(§5) |
| 패키지 사전 백업 | `.ai-workflow/changes/<CP>/pre/`(product-change, `abandon --restore` 기준) | TEMP(패키지가 끝나면 불필요) | 자체 `.gitignore`(`*`). 패키지 종료 후 자동 정리(§5) |
| E2E·시각 회귀 도구 기본 출력 | `test-results/`, `playwright-report/` 등 (프로젝트 도구) | TEMP | 프로젝트마다 다름 |
| 시각 회귀 기준 스냅샷 | `*-snapshots/` 등 (프로젝트 테스트) | B(테스트 기준) | 추적 |
| 엔진 내부 임시 | `tempfile.mkdtemp`(UI 피드백 요청 등) | TEMP | 저장소 밖(실행 후 삭제) |

**주의(프리뷰 해시)**: `design-preview/` 안에 캡처를 저장하면 `.gitignore`로 제외해도 프리뷰 트리 해시가 바뀝니다. 그 결과 프리뷰 승인이 무효가 됩니다.
**주의(탐색 오염 검사)**: `design-explore/` 안의 모든 파일은 제품 코드 복사 검사(`pd_guard`)의 색인에 들어갑니다.
→ TEMP는 두 폴더 **밖**에 둡니다.

## 3. TEMP 경로 정책 (구현됨)

엔진 명령이 아닌 작업에서 만드는 일회성 결과는 엔진이 정한 실행 폴더에 씁니다. 검토 캡처, 프레임·보드, 임시 측정 JSON, 테스트 로그, 중간 렌더가 여기에 해당합니다.

```bash
# product-design·product-build 어느 쪽이든 같은 규칙(같은 경로)
python3 -I <engine>/skills/product-design/scripts/product_design.py temp-dir --project . --purpose preview-review
python3 -I <engine>/skills/product-build/scripts/product_build.py   temp-dir --project . --purpose e2e
```

- 루트: `$AI_WORKFLOW_TEMP_ROOT` → `$XDG_CACHE_HOME/ai-product-workflow/temp` → `~/.cache/ai-product-workflow/temp`
- 구조: `<루트>/<프로젝트 키>/runs/<용도>/<실행 ID>/`
  - 프로젝트 키 = `<폴더 이름>-<절대 경로 sha256 앞 10자>` (같은 이름의 다른 저장소와 섞이지 않음)
  - 실행 ID = `YYYYmmdd-HHMMSS-<6자>` (UTC)
  - 각 실행 폴더에 `RUN.json`(형식 `ai-workflow-temp-run/v1`, 용도·시각·`retention_days`: 보관 기한 일수, 보관 표시 폴더는 `null`)이 있습니다. `<프로젝트 키>/PROJECT.json`은 원래 저장소 경로를 기록합니다.
- 저장소 밖에 쓸 수 없으면(샌드박스 등) `.ai-workflow/tmp/`로 대체합니다(출력의 `location: repo_fallback`, `fallback_reason`).
  이 폴더는 스스로를 무시하는 `.gitignore`(`*`)를 만듭니다. 그래서 프로젝트 `.gitignore`를 고치지 않아도 Git 변경 파일이 늘지 않습니다.
  `--location outside|repo`로 강제할 수 있습니다. 루트가 제품 저장소 안이면 거부합니다(`temp_root_inside_project`).
- 오류 재현 자료 보관: 새로 만들 때 `--keep --note "<이유>"`를 주면 `kept/` 아래에 만들고 `KEEP.json`을 남깁니다. 이미 만든 폴더는 `--mark-keep <폴더> --note "<이유>"`로 표시만 합니다(이동 없음).
- 승인 근거 승격: 두 등록 명령 모두 **저장소 밖 파일을 거부**합니다. 그래서 남길 파일만 골라 저장소 안에 둔 뒤 등록합니다. 승인 문서가 TEMP 경로를 직접 인용하지 않습니다.
  - 디자인 탐색 증거(`explore-choose --evidence`, png·jpg·webp만): 엔진이 `selection/evidence/`(추적)로 **복사**해 해시합니다. 원본은 Git 제외 위치여도 됩니다. 증거가 될 캡처는 `temp-dir --location repo`로 받은 폴더(`.ai-workflow/tmp/`)에 두거나 그곳으로 복사해 등록합니다.
  - 수동 증거(`evidence-manual add --file`, 파일 종류 제한 없음): 엔진이 **그 경로를 그대로** 해시로 기록합니다(복사 없음). 그래서 Git이 **추적하는** 위치에 둡니다. `.ai-workflow/tmp/`나 `.gitignore`로 제외된 위치(예: `.ai-workflow/build/` 아래 `*.log`)에 두면 다른 환경에서 파일이 없어 증거가 `stale`이 됩니다. 등록 전에 `git check-ignore -v <파일>`로 확인합니다.
- **사용이 끝나면 바로 지웁니다**: `temp-clean --project . --release <실행 폴더>`. 이 프로젝트의 `runs/` 아래 실행 폴더만 지우며, 보관 표시·상태 파일 참조가 있으면 거부합니다.
- `temp-dir`은 상태 파일·승인 해시·기존 산출물 경로를 바꾸지 않습니다. 새 폴더를 만들 때 보관 기한이 지난 고아 폴더를 함께 정리합니다(자동 정리 설정이 켜져 있을 때).
- 엔진 측정 번들(`pd_screens` 등)은 시스템 임시 폴더에 만들고 명령이 끝나면 지웁니다.

**바꾸지 않은 것(호환성)**: `explore-verify`의 `shots/`, `PB_REPORT_DIR`(`.ai-workflow/build/evidence`), `design-explore/.gitignore`·`.ai-workflow/build/.gitignore` 생성 규칙은 그대로입니다.
이 경로들은 `design.json`·`build.json`에 경로·해시로 기록되고 어댑터 계약(`PD_REPORT_DIR`·`PB_REPORT_DIR`)에 묶여 있습니다. 그래서 이번에는 옮기지 않았습니다(§6 후속).

## 4. Git 추적 정책

- 권장 규칙: [`gitignore.recommended`](gitignore.recommended). 프로젝트 `.gitignore` **끝에 블록째 덧붙입니다**. 기존 규칙을 덮어쓰지 않습니다. 시작·끝 표식으로 중복 추가를 막습니다.
- 원칙
  - 제품 이미지·아이콘·JSON(`design-profile/assets`, `frontend/public` 등)은 추적합니다. **이미지 확장자 전체를 무시하지 않습니다.**
  - 승인된 Preview(`design-preview/`), 보존 집합(`design-explore/**` 중 엔진 `.gitignore` 밖), 승인 문서가 인용한 근거는 추적합니다.
  - 임시 스크린샷·테스트 로그·중간 렌더는 저장소 밖 TEMP에 씁니다. 저장소 안에 생기는 도구 기본 출력만 권장 규칙으로 제외합니다.
  - `*.log` 전체는 무시하지 않습니다. 수동 증거로 등록한 로그는 경로·해시로 기록되므로 Git에서 빠지면 안 됩니다. 프로젝트가 이미 `*.log`를 무시하고 있다면 로그 증거는 `.log`가 아닌 이름(예: `.txt`)으로 두거나 `!` 예외 규칙을 둡니다.
  - `.gitignore`는 이미 추적 중인 파일에 영향이 없습니다. 엔진은 `git rm --cached`를 실행하지 않습니다(자동 추적 해제 금지).
- 기존 프로젝트: 권장 블록을 적용할지는 프로젝트 담당자가 정합니다. 적용 전에 `git status --ignored`로 승인 근거가 제외되지 않는지 확인합니다.

## 5. 정리(삭제) 정책 — 구현됨(v2)

### 5.1 자동 정리 시점

| 대상 | 시점(상태 저장이 끝난 뒤) | 지우는 것 | 지우지 않는 것 |
|---|---|---|---|
| CR 화면 검증 실행 `.ai-workflow/changes/<CR>/runs/` | `change verify`·`approve`·`cancel`, 디자인 `package-finalize` | 그 CR에서 현재 기록보다 오래된 대체 실행(폴더째), 오래된 실패 실행 | 현재 검증·제출(승인 대기)·승인 패치가 가리키는 실행(이미지 포함), 측정 중 실행, 최근 기록보다 새 실행(기록 전), 최근 실패 2개 |
| build 증거 `.ai-workflow/build/evidence/<B>/runs/` | `verify`(최종·확인 실행)·`approve batch` → 그 배치만 / build `package-finalize` → 전체 | 대체된 실행, 배치 검증 완료 뒤 E3에 쓰이지 않은 확인 실행(probe), 참조 없는 사본(blob)·공유 결과(전체 정리 때만) | 현재 검증·승인·재시도·실패 기록·E3 이력·고정 증거(pinned)가 가리키는 실행과 그 공유 결과·사본, 실행 중 실행, 기록 직전 실행(10분 유예), 배치별 최근 실패 2개 |
| 패키지 사전 백업 `.ai-workflow/changes/<CP>/pre/` | product-change `finalize`(approved 저장 후)·`abandon`(복원·상태 저장 후), `status` | 작업 트리와 내용이 같은 보관본(바로), 끝난 지 보관 기한이 지난 보관본 | 진행·재개 가능 패키지(`executing`·`finalizing` 등)의 보관본, 내용이 다른 보관본(보관 기한 전) |
| TEMP 루트 `runs/` | `temp-dir` 실행 시(만료분), `temp-clean --release`(즉시) | 마지막 활동 후 보관 기한이 지난 고아 폴더, release한 폴더 | `KEEP.json`·`kept/`, 사용 중 표시(`ACTIVE.json`)의 프로세스가 살아 있는 폴더, 상태 파일이 경로로 가리키는 폴더 |

수동 명령: `product_design.py artifact-clean [--id CR] [--apply]`, `product_build.py evidence-prune [--batch B] [--apply]`, `temp-clean [--days N] [--apply]`.
수동 명령은 기본이 목록만(dry-run)이며 자동 정리 설정이 꺼져 있어도 동작합니다.

### 5.2 설정

```toml
# docs/build/runtime.toml (실행 환경 설정 — 계획·디자인 승인 해시 대상 아님, 바꿔도 승인이 무효가 되지 않음)
[retention]
auto = true          # 자동 정리(기본 켜짐). false면 끔 — 수동 명령은 동작
keep_failed = 2      # 해결된 실패 디버깅 실행을 배치·CR별 최근 몇 개 남길지
temp_days = 14       # 남은 TEMP 폴더·기록 전 고아 실행·내용이 다른 패키지 보관본의 보관 기한(마지막 활동 기준)
```

환경 변수 `AI_WORKFLOW_AUTO_CLEAN=0`이면 자동 정리를 끕니다. 설정 형식이 잘못되면 자동 정리를 끕니다(잘못된 설정으로 지우지 않음).

### 5.3 안전장치

- **삭제 범위**: 엔진 소유 폴더(위 표의 경로·TEMP 루트) 안에서만 지웁니다. 경로를 정규화하고, 상위 경로 이탈·중간 심볼릭 링크를 거부합니다. 심볼릭 링크는 링크만 지우고 대상은 따라가지 않습니다.
- **Git**: Git 인덱스에 있는 파일(추적·staged)은 지우지 않습니다. `git rm`·`git add`·index 변경을 하지 않습니다. 인덱스를 확인할 수 없으면 지우지 않습니다.
- **참조·승인 확인**: 위 표의 보존 대상은 상태 파일(`design.json`·`build.json`·`change.json`)의 기록에서 매번 다시 계산합니다. 정리는 상태 파일·승인 기록·digest를 쓰지 않습니다(manual `evidence-prune --apply`의 이력 1줄 제외). 그래서 정리 때문에 승인이 무효가 되거나 재검증이 생기지 않습니다.
- **활동 확인**: 실행 중 표시만 믿지 않습니다. 표시의 pid가 살아 있는지 확인하고, 죽은 실행은 실패 실행으로 보아 최근 N개만 남깁니다(영구 보존하지 않음). 기록되지 않은 새 실행은 마지막 활동 시각으로 판단합니다.
- **다른 세션**: 실행 중인 build 검증이 있으면 사본·공유 결과를 정리하지 않습니다. 열린 build 배치(잠금·`in_progress`·`paused`·`reopened`)가 있으면 CR 실행의 추적 대상 파일(report·spec) 삭제를 미루고 이미지만 지웁니다.
- **변경 검사**: product-build 배치 변경 판정은 엔진 생성 경로만 제외합니다. 정의는 한 곳(`pd_temp`·`pb_temp`의 `GENERATED_PATTERNS`, 두 파일 동일)에 있습니다:
  `.ai-workflow/changes/*/runs/*/shots/`(캡처·원시 리포트), `.ai-workflow/tmp/`(TEMP 폴백) — v2와 같은 범위입니다(경량화로 넓히지 않음).
  리포트·명세·계약·상태 파일·탐색 시안·탐색 측정 캡처·패키지 사전 백업·승인 증거는 계속 판정 대상입니다. 이전 엔진이 배치 기준선에 적은 생성 경로는 정리돼 없어져도 변경으로 보지 않습니다.
- **실패 격리**: 삭제 실패는 명령 결과의 `artifact_cleanup.warning`과 정리 기록(`<TEMP 루트>/<프로젝트 키>/CLEANUP.jsonl`)에 남깁니다. 검증·승인 결과와 종료 코드는 바뀌지 않습니다. 다음 정리 때 같은 규칙으로 다시 시도합니다(반복 실행 안전).
- **수동 증거**: `evidence-manual add`는 자동 정리 경로(`.ai-workflow/tmp/`, `evidence/<B>/runs/`, `blobs/`, `shared/`)의 파일을 거부합니다.

### 5.4 기존 프로젝트

- 이미 커밋·staged된 산출물(예: 이전 엔진에서 추적된 CR 캡처)은 지우지도, 추적 해제하지도 않습니다. 정리는 사용자가 Git으로 직접 합니다.
- 기존 `design.json`·`build.json`·`change.json` 형식은 그대로 읽고 그대로 씁니다(이전 schema 유지). 새 형식(§7.1)은 새 상태 파일이나 공식 이관(§7) 뒤에만 씁니다.
- 이전 엔진의 화면 검증 기록(원시 v1 리포트·결과별 상태 기록)도 그대로 판정·확인합니다.
- 이전 엔진이 만든 실행 폴더(`shots/.gitignore` 없음)도 같은 보존 규칙을 적용합니다. 추적 안 된 파일만 정리됩니다.

### 5.5 원시 측정 리포트 생명주기(v3)

CR 화면 검증(`change verify`)은 측정 어댑터가 쓴 원시 리포트(`design-explore-report/v1`)를 다음 순서로 처리합니다. 측정 어댑터는 바꾸지 않습니다(프로젝트별 승인된 어댑터 그대로).

1. 기존 어댑터로 원시 측정 → 2. 판정(`parse`) → 3. 요약 리포트(`design-change-report/v2`) 작성 → 4. 요약본만으로 다시 판정 → 5. 두 판정이 완전히 같은지 확인
→ 6. `report.json` 자리에 요약본, 원시 파일은 `shots/report.raw.json`(Git 제외)으로 옮기고 원시 해시·크기와 판정 digest(`results_digest`)를 상태에 기록
→ 7. 원시 리포트가 계속 필요한지 확인 → 8. 필요 없으면 즉시 삭제(상태 저장 뒤 자동 정리, §5.1과 같은 정리 단계).

- 요약본에는 판정에 쓰는 필드만 남깁니다(렌더링·콘솔 오류 수와 앞부분 표본·접근성·상호작용·가로 넘침·잘림·터치·뷰포트·이미지 판정 입력). 스크린샷은 경로·SHA-256·크기로 기록합니다.
  결과당 한 줄로 써서 검토 도구에서 diff를 볼 수 있습니다. 4·5에서 다르면 요약하지 않고 원시 리포트를 그대로 둡니다(`raw_report.compaction_skipped`).
- 원시 리포트를 남기는 경우: 실패 분석(측정이 실패·무효인 실행), 사용자 명시 보존(`change verify --keep-raw-report "<이유>"`). 남긴 이유는 상태(`raw_report.keep`)와 정리 결과(`raw_kept`)에 남습니다.
- 크기 목표: 525개 결과 기준 500KB 이하(CR-013 실제 리포트 14.71MB → 252KB, 판정 동일). 목표를 맞추려고 판정 근거를 빼지 않습니다.
- 상태(`design.json`)의 화면 검증 기록은 결과별 목록 대신 개수(`counts`)·차단 목록 전체·경고(앞 40개 + 전체 수)를 둡니다. 결과별 상세는 요약 리포트에 있습니다.

### 5.6 증거 무결성 확인(v3)

상태가 가리키는 화면 검증 리포트·측정 명세를 기록된 해시와 비교합니다(`pd_screens.evidence_integrity`).

| 결과 | 뜻 |
|---|---|
| `ok` | 파일이 있고 기록 해시와 같음 |
| `compacted_ok` | 공식 이관(§7)으로 요약됨 — 원래 해시는 승인 기록 그대로, 지금 파일은 이관 기록(`evidence_compaction`)의 새 해시와 같음 |
| `modified` / `missing` | 기록과 다름 / 파일 없음 |
| `raw_cleaned` / `raw_present` / `raw_missing` | 원시 리포트를 의도적으로 정리함(정상) / 남아 있음 / 보존 요청했는데 없음(경고만 — 필수 증거 아님) |

- 진행 중 CR(검증·제출 단계): `modified`·`missing`이면 `change submit`·`approve`를 막습니다(`evidence_integrity`).
- 과거 승인(체인)·대체된 기록: `check`·`change status --id` 경고만. 소급해 승인을 무효로 하거나 실패시키지 않습니다.

## 6. 후속 개선안 (이번 범위 밖)

| 항목 | 내용 | 영향 |
|---|---|---|
| Preview Review 캡처 등록 | 06이 인용할 캡처를 `docs/design/preview-evidence/`로 복사·해시하는 명령(`explore-choose --evidence`와 같은 방식) | 06 형식·프리뷰 승인 기록 확장 → 승인 계약 변경 |
| `explore-verify` 산출물 이동 | `shots/<run>`을 TEMP 루트로 옮기고 선택 시 필요한 증거만 `selection/evidence`로 복사 | `design.json` 측정 기록의 `report` 경로 의미 변경, critique의 `shots/` 참조 규칙 변경 |
| 라운드 자산 사본 중복 | `explore-asset sync`가 등록 자산 전체를 라운드마다 복사(SMAPSH V06–V08 각 78–79개·14–16MB, 실제 참조는 13개). 권장: 실제 참조 자산만 복사. 과제 문서 `docs/roadmap/explore-asset-copy-dedup.md` | 참조만 복사하면 계약 변경 없음. 내용 주소 저장소로 바꾸려면 선택 기록 형식 변경 |
| 수동 증거 보관 위치 | `evidence-manual add`가 TEMP 파일을 받아 `docs/build/manual-evidence/`(추적)로 복사·해시하고, Git 제외 경로의 근거 파일은 경고(`.ai-workflow/build/.gitignore`의 `*.log` 등) | EM 기록 형식 확장 |
| product-init 연동 | 신규 프로젝트 초기화 때 권장 `.gitignore` 블록을 확인 후 추가(표식으로 멱등) | product-init apply 정책 |
| 탐색 측정 실행 정리 | `design-explore/<R>/shots/<run>/`(Git 제외)의 대체된 측정 실행 정리. 후속 라운드 before 참조·critique 인용 확인 필요 | 디스크만 차지(Git 영향 없음) |

## 7. 상태 파일 정규화와 공식 이관(v3)

### 7.1 새 형식(무손실)

| 파일 | 새 형식 | 줄이는 것 | 그대로 두는 것 |
|---|---|---|---|
| `build.json` | `schema_version: 2` | 사례 이력(`case_history`)의 실행 정보(tree·code·시각·배치·모드·사본 경로 규칙)를 `case_runs`에 한 번만. 보관 실행(`run_history`)의 기준선 파일 목록 → 개수·digest | 사례별 결과·테스트 해시·E3 판정 입력·고정 증거(pinned)·승인·검증 기록. 읽으면 원래 모양으로 펼침(왕복 확인) |
| `change.json` | `schema: product-change/v2` | 영향 기록(`impact.items`·`direct`·`indirect`)을 문자열 사전 + 열 배열(`graph`, SHA-256 포함) | 노드·위치·종류·단계·수준·경로·근거 전부, digest. 재계산으로 바뀌면 승인 당시 영향 기록은 `impact_archive[digest]`에 보관하고 `status --id`의 `impact_basis`로 구분 표시 |
| `design.json` | (schema 변화 없음) | 탐색 측정 결과의 컴포넌트 스타일 복사 → 변형별 `component_styles`(채택 근거 동일), 끝난 CR 화면 검증의 결과별 기록 → 개수 | 판정 필드(상태·통과·차단·경고·측정 수·리포트 해시) |

새 상태 파일은 새 형식으로 시작합니다. 기존 상태 파일은 이전 형식으로 계속 읽고 씁니다.

### 7.2 공식 이관 명령

```
product_design.py artifact-compact   [--apply --note "<사용자 승인 문장>"] [--restore <보관소>] [--release-archive <보관소> [--accept-local-history --note "<위험 확인 문장>"]] [--accept-unstaged]
product_build.py  state-compact      (같은 인자)
product_change.py state-compact      (같은 인자) | --all(세 엔진 계획을 모아 보기, 적용 불가)
```

- **기본 dry-run**: 대상(파일·CR·배치·영향 기록)·원본 해시·예상 절감·사전 조건·보관소 목록만 보여 줍니다. 파일을 바꾸지 않습니다.
- **적용**: 사용자 승인 문장(`--note`)이 필요합니다. 엔진별로 각각 승인합니다.
- **사전 조건(거부)**: Build 잠금·진행 중(일시 정지·재개 포함) 배치·진행 중 변경 패키지·다른 프로세스의 상태 파일 쓰기·사용 중인 TEMP 실행(다른 세션)이 있으면 적용하지 않습니다. 진행 중 CR은 이관 대상에서 빠집니다. 작업 트리 상태 파일이 스테이징본과 다르면 `--accept-unstaged` 확인 없이는 적용하지 않습니다.
- **판정 예측(dry-run, v4)**: `predicted_judgment_changes` — 이관이 쓸 파일이 Build 검증 범위(`product_build.py scope-refs`)의 입력이면, 또는 모의 변환 결과의 판정 스냅샷이 다르면 표시하고 적용을 거부합니다. 범위를 확인할 수 없으면 거부합니다(fail-closed).
- **순서(v4 공통 보호 적용 `guarded_apply`)**: 세 엔진 판정 스냅샷(`judgment-snapshot`, 읽기 전용) → 보관소에 원본 저장(manifest v2) + 적용 중 표시(`APPLYING.json`) → 변환·상태 저장 → 엔진별 판정·무결성 확인 → 세 엔진 판정 스냅샷 다시 비교(양방향, 기대된 표기 변화 `ok→compacted_ok`는 같은 의미로 비교) → 하나라도 다르거나 예외면 자동 원상 복구 후 복구된 판정이 이관 전과 같은지 다시 확인(`ROLLED_BACK.json`) → 성공하면 `AFTER.json`. 판정 스냅샷을 만들 수 없으면 아무것도 쓰지 않습니다. 해시를 다시 계산해 유효로 만들지 않습니다.
- **승인 해시**: 기존 승인 기록·체인의 해시(예: `report_sha256`, `verification_digest`)는 바꾸지 않습니다. 새 해시와 이관 이력은 따로 기록합니다
  (`evidence_compaction`·`state_compaction`(design), `migrations`(build·change)).
- **판정 동일성**: 이관 전후 판정 필드·E3 판정·영향 digest·사례 이력을 비교합니다. 이관 대상은 승인·종료된 기록만입니다(진행 중 CR은 건드리지 않음).
- **중단·반복(v4)**: 적용 중 표시가 남은 보관소(중단된 이관)가 있으면 세 엔진의 다음 이관을 모두 막습니다. 자동으로 마무리하지 않고 `--restore <보관소> --note`로 이관 직전 원본으로 되돌린 뒤 다시 실행합니다(v3의 `pending_write` 자동 마무리보다 엄격). 다시 실행해도 이관할 항목이 없으면 아무것도 바꾸지 않습니다.
- **복구**: `--restore <보관소> --note "<문장>"`이 이관 직전 원본으로 되돌리고 복구 사실을 기록합니다. 이관 뒤 파일이 바뀌었으면 되돌리지 않습니다(이후 변경 보호). 이미 복구한 보관소는 다시 쓰지 않습니다.

### 7.3 보관소(Archive) 정리 규칙(v4: manifest v2·복구 등급)

- 기간으로 지우지 않습니다. 적용 중(중단) 표시가 있는 보관소는 지우지 않습니다(`archive_in_use`).
- manifest v2: 원본 커밋(`git.origin_commit`)·브랜치·분리된 HEAD 여부·upstream·얕은 복제 여부와 파일별 `git_blob`을 기록합니다. v1 manifest도 그대로 읽습니다.
- 해제 전 원본마다 Git에서 실제로 꺼내 SHA-256을 비교하고 복구 등급을 매깁니다(원본 커밋 → HEAD 최근 50개 커밋 순으로 찾음).

| 등급 | 뜻 | 해제 |
|---|---|---|
| `durable` | 원격 추적 참조(refs/remotes)에서 도달 | 기본 허용 |
| `local_only` | 로컬 브랜치·태그에서만 도달(브랜치 삭제·reset·gc 뒤 복구 불가) | `--accept-local-history --note "<위험 확인 문장>"`이 있을 때만 |
| `detached_only` · `unreachable` · `lfs` · `not_in_git` · `unknown` | 분리된 HEAD에서만·어디서도 도달 안 함·LFS 포인터·커밋된 적 없음·확인 실패 | 해제 불가 |

- 검사 뒤 등급이 바뀌면 지우지 않고 중단합니다. 해제 기록(CLEANUP.jsonl)에 등급·원본 커밋을 남깁니다.
- 목록(`archives`)은 등급·manifest 버전·중단·복구 여부를 함께 보여 줍니다. 복구할 수 없는 승인 원본은 사용자가 따로 결정하기 전까지 지우지 않습니다.

## 8. 엔진 책임 분리(v4)

| 책임 | 판단하는 것 | 판단하지 않는 것 | 구현 |
|---|---|---|---|
| **freshness**(Build) | 배치 제품 범위의 내용·삭제·새 파일·이동, Git에서 숨겨진 제품 파일, 범위의 의존성, 계획·UI 입력 | 생성 산출물·다른 엔진 기록·ignore 규칙 내용 자체 | `pb_scope.py`, `product_build.freshness` |
| **evidence integrity**(Design·체인) | 승인·제출 근거 파일(`report.json`·`measure-spec.json`)의 해시·역할, ignore로 빠진 근거(`ignored_untracked` 경고) | 제품 코드 | `pd_screens.evidence_integrity`, 각 엔진 승인 체인 |
| **artifact retention**(공통) | 생성 산출물·보관소의 생성·정리·복구 | 검증 유효성(정리 전에 Build 범위를 묻고 따름) | `pb_temp`/`pd_temp`, 정리·이관 명령 |

### 8.1 범위 항목 분류(경로의 역할·소비 관계 기준, 프로젝트·배치별 예외 없음)

| 분류 | 대상 | freshness |
|---|---|---|
| `generated` | 엔진 생성 산출물(`GENERATED_PATTERNS`: CR 실행 `shots/`, 저장소 안 TEMP) | 무관(생성·삭제·이동·복원) |
| `product` | 계획 `paths.allow`·`shared`, AC 테스트, **그 밖의 분류되지 않은 모든 경로**(보수적 기본값 — 계약·UI Plan·테스트 설정·계획 밖 제출 제품 파일 포함) | 내용·존재·구성원 비교 |
| `scope_rule` | `.gitignore`(계획에 명시되지 않은 경우) | 내용이 아니라 효과(제품 구성원 변화·제품 숨김)로 판단, 내용만 바뀌면 경고 |
| `engine_record` | 다른 엔진이 소유하고 독립 무결성 검사로 보호되는 기록(명시 목록 `ENGINE_RECORDS`: CR 실행 `report.json`·`measure-spec.json`) | 무관(무결성은 evidence integrity) |

계획이나 AC가 명시한 경로는 분류와 관계없이 product입니다. 엔진 기록이라는 이유만으로 계약·UI Plan·테스트 설정·필수 검증 입력·증거를 빼지 않습니다.

### 8.2 범위 고정(`scope_basis`, `pb-scope/v2`)

- 새 검증: 검증 시점 product 범위의 해시(`product_tree`)·계획 밖 제품 경로(`extras`)·AC 테스트·계획 패턴 digest·의존성·ignore 규칙 해시·분리한 항목 수를 기록하고, `scope_tree` = `product_tree`(native).
- 기존 검증(`state-compact`): **기존 방식 freshness로 지금 유효함이 증명된 배치만** 고정합니다(migrated). 기존 `scope_tree` 값(승인·EM·UI 연결 키)은 바꾸지 않고, product 범위가 고정 시점과 같을 때만 그 값을 현재 범위 키로 돌려줍니다. 지금 무효인 배치는 고정하지 않습니다(이관으로 유효해지지 않음). 고정을 모의 적용해 판정이 달라지면 고정하지 않습니다.
- 고정 뒤에도 계획 패턴 안 새 파일·이동·삭제·내용·의존성 추가·변경·숨김을 모두 감지합니다(현재 패턴 후보 ∪ 고정된 extras를 다시 계산).
- 생성 경로 기록 정리(`submitted.files` 등)는 범위가 고정됐거나 검증 범위 기록이 없는 끝난 배치만 합니다(`held_unfixed`).
- `product_build.py scope-refs`(읽기 전용): 검증이 유효한 배치가 지금 읽는 `.ai-workflow/` 아래 경로. 다른 엔진의 정리·이관은 이 경로를 건드리지 않습니다.

### 8.3 정리 fail-closed

- 공식 정리(`artifact-clean`·`evidence-prune`·`temp-clean`·자동 정리·패키지 보관본)는 경로·참조·무결성·진행 중 작업·Build 검증 범위·Git 추적을 먼저 확인합니다. 하나라도 확인할 수 없거나 예외가 나면 **아무것도 지우지 않습니다**. 삭제 직전 대상이 검사 때와 다르면 그 대상은 지우지 않습니다.
- Build 검증 범위가 읽는 실행·보관본·저장소 안 TEMP 폴더는 보존합니다(`build_scope`).
- `/product-design artifact-clean`은 `/product-change` 패키지 보관본(`pre/`) 정리도 함께 다룹니다(먼저 계획을 받아 실패하면 전체 중단).

### 8.4 조회 명령은 읽기 전용

`status`·`gate`·`judgment-snapshot`·`scope-refs`·모든 dry-run은 상태·증거·TEMP를 쓰거나 지우지 않습니다. `/product-change status`가 하던 보관본 정리는 `artifact-clean`으로 옮겼습니다(tests/scope_integrity_test.py A1).

### 8.5 권장 ignore v2(`gitignore-check`)

- v2는 CR 실행 폴더 전체(`.ai-workflow/changes/*/runs/`) 대신 캡처(`.ai-workflow/changes/*/runs/*/shots/`)만 제외합니다. 승인 근거 `report.json`·`measure-spec.json`은 추적합니다.
- `product_design.py gitignore-check`(기본 dry-run): 엔진 관리 블록과 권장 블록의 차이, 새로 제외되는 미추적 파일(제품 파일 구분), 다시 보일 수 있는 파일, 승인 근거의 추적 상태를 보여 줍니다.
- `--apply --note`: 시작·끝 표식 사이만 바꿉니다(블록 밖 사용자 규칙은 바이트 그대로). 미추적 제품 파일이 새로 제외되면 거부하고, 적용 전후 세 엔진 판정이 다르거나 승인 근거가 제외되면 원래 파일로 되돌립니다. dry-run의 제외 예측은 근사(블록 규칙만 매칭)이므로, 적용 때는 실제 Git 기준(적용 전후 `git ls-files -o --exclude-standard`)으로 새로 숨겨진 미추적 파일을 다시 확인해 생성 경로가 아닌 파일이 있으면 되돌립니다(사용자 `!` 예외·하위 `.gitignore` 포함). 기존 프로젝트에 자동 적용하지 않습니다.
- ignore 규칙 내용이 바뀌었다는 이유만으로 검증을 무효로 하지 않습니다. 제품 파일이 범위에서 빠지거나 숨겨지면 무효입니다(§8.1).
