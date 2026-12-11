---
name: product-build
description: 승인된 기획(PRD·US·AC)과 UX 설계·디자인 방향을 바탕으로 구현 계획(배치·작업·순서·승인 정책)을 만들어 승인받고, 승인된 계획의 배치를 Claude가 실제 코드로 구현합니다(잠금·체크포인트·중단 복구·범위 검사). 사용자가 /product-build를 실행하거나 진행 중인 구현을 재개·일시 중지할 때 사용합니다.
argument-hint: "[plan | execute [Bxx] | resume | pause | decide | status | adopt]  (생략하면 상태에 따라 재개)"
disable-model-invocation: true
---

# /product-build — 승인된 기획·디자인 → 구현 계획 → 계획 승인 → 배치 구현 → AC 검증 → 최종 승인, 정책·편차 원장 (M2)

사용자의 **제품 저장소**(현재 작업 디렉터리)에서 실행합니다. 이 Skill의 기본 디렉터리를 `$SKILL`로 표기합니다.

- `reference/build-state.md`: 상태·승인·입력 기준선·preview waiver·배치 승인 정책 (**먼저 읽기**)
  - 변경 패키지(`/product-change`)가 진행 중이면 10절을 따릅니다: 배치 승인은 `package_pending`, 계약 밖 파일·테스트 변경 차단, 계약 밖 영향 배치는 재작업 없이 회귀 검증만(패키지 디자인 변경이 막지 않음), 위험은 정규화 태그로 비교, `package-finalize`는 패키지 finalize만 호출(계획 불변이면 계획 입력 기준 승계)
- `reference/planning.md`: 범위 추출·초안 골격·계획 JSON 형식·검증 규칙
- `reference/execution.md`: 배치 실행·잠금·체크포인트·중단 복구·범위·테스트 약화·재시도 (**실행 전에 읽기**)
- `reference/verification.md`: AC 태그·테스트 리포트·증거 수준(E0–E3)·검증 판정·무효화 (**검증 전에 읽기**)
- `reference/ledger.md`: 정책·편차 원장, 차단 정책, decide, 문서 반영 대기열 (**정책을 만나거나 결정할 때 읽기**)
- `reference/adopt.md`: 기존 구현 분석과 증거 수준(E0–E3·EM)
- `reference/ui.md`: UI 대응표·토큰 대응·UI Brief·UI Plan·화면 상태 증거·수동 증거·브라우저 검증 (**화면·공통 컴포넌트 배치를 구현하기 전에 읽기**, M3)
- `templates/build-profile.toml`: 프로젝트 프로필(init이 탐지 결과로 채움), `templates/implementation-plan.example.json`: 계획 형식 예
- `scripts/product_build.py`: 모든 판정·상태 기록(JSON 출력, 차단 시 종료 코드 2, 내부 오류 1). 같은 폴더의 `pb_*.py`를 불러옵니다(직접 실행하지 않음)

호출 형식: `python3 $SKILL/scripts/product_build.py <명령> --project "$PWD" ...`

이번 실행의 사용자 입력: `$ARGUMENTS`

> **현재 범위(M2)**: 계획 생성·검증·승인, 배치 실행, AC 기반 자동 검증, E3 증거 유형 구분, 기존 구현 등록, 목표 변경 승인, 최종 사용자 승인, 영향 분석, 정책·편차 원장·decide·문서 반영 대기열. **M3.1·M3.2**: UI 대응표(CMP ↔ 코드 부품)·토큰 대응 검사·UI Brief(엔진)·UI Plan(Claude) 검증. **M3.3·M3.4**: 화면 상태 증거(필수 상태 E2)·수동 증거(EM)·브라우저 검증 리포트(`pb-ui-report/v1`) 판정. **M3.5**: UI 배치 필수 조건, `browser_pending`, UI 검토 묶음·수정 요청(①–⑤)·사용자 직접 UI 승인. 계획 승인 / 구현 완료(`implemented`·`imported`) / AC 검증(`verified`, 자동) / 최종 사용자 승인(`approved`)을 구분해 말합니다.

## 반드시 지킬 규칙

1. **상태 판정과 기록은 스크립트로만 합니다.** `.ai-workflow/build.json`을 직접 편집하지 않고, 차단(`"ok": false`)을 우회하지 않습니다.
2. **다른 Skill의 상태와 승인 문서는 읽기만 합니다**: `.ai-workflow/state.yaml`·`design.json`·`boilerplate.json`, `docs/planning/`, `docs/design/`, `design-preview/`. 기획·디자인을 바꿔야 하면 `/product-start`·`/product-design`의 재검토를 안내합니다.
3. 이 Skill이 쓰는 파일은 `.ai-workflow/build.json`, `.ai-workflow/build/`, `docs/build/`뿐입니다. `00-implementation-plan.md`는 스크립트가 생성하므로 직접 고치지 않습니다.
4. **명시적 승인만 인정합니다.** "좋네요"·"괜찮은 것 같아요"는 다시 묻습니다. 승인 문장은 `--note`에 사용자 원문 그대로 기록합니다.
5. **사용자 개입은 꼭 필요한 곳만**: 계획 승인 1회, preview waiver(필요할 때 1회), 그리고 아래 경우만 묻습니다. 작업·화면·일반 배치마다 승인을 받지 않고 다음 배치로 이어 갑니다.
   - 위험 배치 시작(보안·권한·개인정보·되돌리기 어려운 스키마·데이터 삭제 등, 스크립트의 `risk_confirmation_required`)
   - 기존 테스트의 삭제·약화·기대값 변경(`test_changes_need_confirmation`)
   - 승인된 기획·UX 내용을 바꿔야 할 때(코드로 바꾸지 않고 멈춤)
   - 다른 세션·사용자의 변경과 충돌(`base_conflict`, `external_changes`, `lock_active`, `uncommitted_in_scope`)
   - 재시도 한도 초과(`retry_limit_exceeded`) 뒤 재개
6. 계획이나 입력이 승인 이후 바뀌었으면 **보고하고 멈춥니다.** 자동으로 다시 승인하지 않습니다.
7. ID가 코드에 언급됐다는 이유로 구현 완료·검증 통과라고 말하지 않습니다(adopt 결과는 후보).
8. Git commit, push, reset, checkout, clean, stash를 실행하지 않습니다. 커밋은 사용자가 합니다. 비밀값과 `.env`를 읽거나 만들지 않습니다.
9. Docker 등 특정 실행 환경을 전제하지 않습니다. 검증 명령과 필요한 환경은 프로필에 적습니다. 실행할 수 없는 단계는 `not_run`이며 통과로 말하지 않습니다.
10. 대화와 산출물은 한국어로 씁니다. ID, 파일명, 상태값은 영어로 유지합니다.
11. **코드는 배치의 `paths.allow`·`paths.shared` 안에서만 씁니다.** 다른 Skill의 상태·승인 문서·`design-preview/`·`.env`를 고치지 않습니다. 기존 테스트를 지우거나 약하게 만들어 통과시키지 않습니다.
12. **검증 명령 밖의 일회성 결과는 저장소 밖에 씁니다.** 수동 브라우저 캡처, 디버깅 로그, 임시 측정이 해당합니다. `temp-dir --purpose <용도>`(예: `e2e`, `visual`, `debug`)로 실행 폴더를 받아 씁니다. 프로필 검증 단계의 리포트는 지금처럼 `PB_REPORT_DIR`(`.ai-workflow/build/evidence/`, Git 제외)에 씁니다. 저장소 안에 임의 캡처·로그 폴더를 만들지 않습니다. 수동 증거(`evidence-manual add --file`)는 복사 없이 그 경로·해시로 기록됩니다. 그래서 남길 파일만 골라 Git이 추적하는 저장소 안 위치로 복사한 뒤 등록합니다. `.ai-workflow/tmp/`나 `.gitignore`로 제외된 경로는 쓰지 않으며, `git check-ignore -v <파일>`로 먼저 확인합니다. 오류 재현 자료는 `temp-dir --mark-keep <폴더> --note "<이유>"`로 보관 표시합니다. 기준은 엔진 저장소 `docs/policies/artifact-retention.md`(v3)입니다.
13. **사용자 확인이 필요 없고 후속 작업·최종 검증에 쓰지 않는 산출물은 목적을 달성한 직후 지웁니다.** AI 자체 확인용 브라우저 캡처·디버깅 로그는 확인이 끝나면 `temp-clean --release <실행 폴더>`로 바로 지웁니다. 검증 실행 증거(`.ai-workflow/build/evidence/`)는 엔진이 관리합니다. `verify`·`approve batch`·`package-finalize` 뒤 대체된 실행이 자동 정리됩니다(결과의 `artifact_cleanup`). 현재 검증·승인·E3·고정 증거·실행 중 실행과 배치별 최근 실패 2개는 보존됩니다. 증거 폴더를 직접 지우지 않으며, 수동 확인은 `evidence-prune [--batch]`(기본 목록만)로 합니다. 정리 경고(`artifact_cleanup.warning`)는 검증·승인 결과에 영향을 주지 않습니다. 보고만 하고 다시 검증하지 않습니다. 자동 정리 설정은 `docs/build/runtime.toml [retention]`(`auto`·`keep_failed`·`temp_days`)이며, 바꿀지는 사용자가 정합니다. 새 `build.json`은 schema 2(사례 이력의 실행 정보를 `case_runs`에 한 번만 저장, 읽을 때 원래 모양으로 펼침)입니다. 기존 schema 1 파일은 그대로 읽고 씁니다. 상태 파일을 직접 고치거나 형식을 바꾸지 않습니다. 기존 기록 경량화는 `state-compact`(기본 dry-run)로 계획을 보여 주고, 사용자 승인 문장을 받은 뒤에만 `--apply --note`로 적용합니다. 진행 중 배치·잠금이 있으면 엔진이 거부합니다. 되돌리기는 `--restore <보관소> --note`, 보관소 정리는 `--release-archive`(Git 복구 가능할 때만)입니다. 새 검증은 제품 범위를 고정 기록(`scope_basis`, pb-scope/v2)합니다. 생성 산출물·다른 엔진 기록·ignore 규칙 내용은 freshness와 무관하고, 제품 파일 추가·이동·삭제·내용·의존성·Git에서 숨김은 무효입니다. 기존 검증은 `state-compact`가 기존 방식으로 지금 유효함을 확인한 배치만 고정합니다(무효 배치는 그대로). `status`의 `scope_warnings`는 경고일 뿐입니다. 이관 적용은 세 엔진 판정 스냅샷을 전후 비교해 하나라도 다르면 자동으로 되돌립니다. 중단된 이관(적용 중 표시)이 있으면 모든 이관이 막히므로 `--restore <보관소> --note`로 먼저 복구합니다. 보관소 해제는 원본이 원격에서 복구될 때(durable)만 기본 허용이며, 로컬 커밋에만 있으면 사용자가 위험을 확인한 문장과 함께 `--accept-local-history --note`로만 해제합니다. 정리·이관 명령은 Build 검증 범위(`scope-refs`)를 확인할 수 없으면 아무것도 지우거나 쓰지 않습니다(fail-closed). 기준: `docs/policies/artifact-retention.md` v4 §8.

## 0단계 — 사전 점검(매 실행)

`check`를 실행하고 결과로 분기합니다.

| 결과 | 행동 |
|---|---|
| `engine_repo`, `not_git_repo`, `not_repo_root`, `no_commits`, `planning_not_approved`, `no_workflow_state` | 사유와 해결 방법을 보고하고 멈춤 |
| `invalid_state` | 문제 목록을 보고하고 멈춤(자동으로 고치지 않음) |
| `status: not_initialized` | 1단계 |
| `plan_outdated` | `changed`(바뀐 입력)를 보고하고, 확인을 받으면 `reopen plan --reason` → 2단계 |
| `plan_modified` | 승인 이후 바뀐 계획 파일을 보고하고 선택지(다시 제출 / 사용자가 되돌림)를 제시하고 멈춤 |
| 정상 | `plan.status`와 `next`에 따라 2–4단계 |

재개할 때는 먼저 2–4줄로 요약합니다: 계획 상태·revision, 디자인 준비 수준(`design.level`), 배치 수(자동/사용자 승인), 다음 할 일.

인자가 `status`면 `status --all` 결과만 요약하고 멈춥니다(원장 요약 `ledger` 포함). `decide`면 9단계입니다. 인자가 `adopt`면 5단계만 합니다. `execute [Bxx]`면 6단계, `resume`이면 7단계, `pause`면 8단계입니다. 인자가 `plan`이거나 없으면 상태에 따라 진행합니다(계획이 승인돼 있고 진행 중 배치가 있으면 7단계, 없으면 6단계).

## 1단계 — 초기화

1. `init`: `build.json`, `docs/build/build-profile.toml`(탐지한 경로·검증 명령), `.ai-workflow/build/.gitignore`(실행 산출물 제외: `evidence/`·`*.log`·`runs/`·`lock.json`, 실행 시와 같은 목록)를 만듭니다. 기존 파일은 덮어쓰지 않습니다(`.gitignore`가 이미 있으면 사용자 규칙을 그대로 두고 빠진 줄만 덧붙임).
2. `scan` 결과(스택, 검증 명령 후보, 컴포넌트, ID 언급 수)를 짧게 보여 주고, 프로필의 경로·검증 명령·`order_strategy`가 맞는지 확인을 받습니다. 사용자가 고치라고 하면 프로필만 고칩니다.
3. 화면이 있는 프로젝트면 `reference/ui.md` §2를 따릅니다.
   - 기존 부품이 있으면 `ui-map candidates`의 후보를 보여 주고, 사용자가 확인한 것만 `ui-map register --note`로 등록합니다. 기존 토큰 파일이 있으면 `ui-map tokens --file --note`.
   - 새 프로젝트면 대응표는 비워 두고, 공통 부품은 계획의 B0 `components.new`로 만듭니다.

## 2단계 — 계획 작성(Claude) · 검증(스크립트)

`reference/planning.md`를 따릅니다.

1. `scope`로 범위를 확인합니다(기본 Must). Should/Could를 넣을지 한 번만 묻습니다(권장: Must만).
2. `scope --draft`의 골격을 `docs/build/implementation-plan.json`으로 저장한 뒤 다듬습니다: 배치 제목·목표, 작업 분해(fe/be/db/api/test), 의존성, 공통 컴포넌트(신규/재사용), 위험 태그, 완료 기준, 테스트 계획. `scan`의 컴포넌트·기존 코드 정보를 반영해 재사용을 우선합니다. 골격은 출발점일 뿐 정답이 아닙니다.
   - 초안은 대응표에 있는 CMP를 재사용으로 제안합니다. `component_candidates`가 있으면 후보를 사용자에게 보여 주고(후보일 뿐 같은 부품이라고 단정하지 않음), 같은 부품이면 `ui-map register --note`, 다른 부품이면 원장 결정 ID를 `components.new_reasons`에 적습니다(`unmapped_candidate_exists`, `reference/planning.md`).
3. `plan-validate`의 오류를 모두 고칩니다(AC·화면 중복·누락, 순환 의존, 순서, 참조). 경고는 판단해 고치거나 이유를 보고에 적습니다.
4. 디자인 준비 수준이 **L2**(UX Spec 승인, 프리뷰 미승인)이고 화면 배치가 있으면 `design_not_ready` 오류가 납니다. 3단계의 waiver가 필요합니다. **L0/L1**이면 화면 배치는 계획할 수 없고, 화면 없는 DB/API 배치(`kind: non_ui`)만 가능하다고 설명합니다.

## 3단계 — preview waiver(필요할 때만, 1회)

1. `waiver add --reason "<사유>" --all-ui`(또는 `--batches B1,B2`)를 확인 없이 실행해 기록될 내용을 받습니다.
2. 사용자에게 설명합니다: 프리뷰 승인 없이 UX Spec(+Design Direction) 기준으로 구현한다는 것, 시각 확인은 배치 검증(브라우저 검사·스크린샷)으로 대신한다는 것, `design.json`의 프리뷰 상태는 바뀌지 않는다는 것, UX Spec·DD가 다시 승인되면 waiver가 무효가 된다는 것.
3. 명시적 승인을 받으면 `--note "<사용자 승인 문장>" --confirm`으로 기록합니다.

## 4단계 — 계획 제출과 승인

1. `submit plan`이 `docs/build/00-implementation-plan.md`를 생성합니다. 요약을 보여 줍니다: 범위(US·AC·화면 수), 배치 목록과 순서, **자동 진행 배치와 사용자 승인 필요 배치(이유)**, 미룬 항목, waiver, 경고.
2. **"구현 계획 승인"**을 요청하고 멈춥니다. 승인하면 `approve plan --revision N --note "<사용자 승인 문장>"`.
3. 수정 요청이면 계획 JSON을 고쳐 다시 `submit plan`(revision이 오름). 승인 후 바꾸려면 `reopen plan --reason` → 수정 → 제출 → 승인.
4. 승인되면 짧게 보고(계획 revision, 배치 순서, 사용자 확인이 필요한 배치)하고 6단계로 이어 갑니다. 사용자가 계획만 원했으면 멈춥니다. 각 배치의 `paths.allow`가 비어 있으면 실행할 수 없으니 계획 단계에서 채웁니다.

## 5단계 — 기존 구현 adopt 분석(읽기 전용)

1. `adopt`(필요하면 `--full`, 기록하려면 `--save`)로 화면별 신호(라우트·ID 언급), AC 증거 수준(E0/E1), 배치별 후보를 받습니다.
2. 보고할 때 반드시 구분합니다: **후보**(라우트·ID가 코드에 있음)와 **확인된 구현**(아직 없음). E1은 '테스트에 ID가 언급됨'일 뿐 검증이 아닙니다. 실제 등록(`imported`)과 검증은 M2.2·M2.3에서 합니다.

## 6단계 — 배치 실행(`execute`) — `reference/execution.md`

1. 대상 배치: 인자로 받은 배치, 없으면 `status`의 `next`·`execute-gate`로 시작 가능한 첫 배치. 진행 중(`in_progress`·`paused`·`failed`) 배치가 있으면 새로 시작하지 않고 7단계로 갑니다.
2. `batch-start --batch Bxx --owner <이 대화를 구분하는 짧은 이름>`. 결과의 `lock_id`를 이 대화 끝까지 씁니다.
   - `risk_confirmation_required`: 이유(`reasons`)와 구현 범위를 설명하고 확인을 받은 뒤 `--confirm-risk --note "<사용자 확인 문장>"`. 확인 없이 시작하지 않습니다.
   - `uncommitted_in_scope`: 범위 안 미커밋 파일을 보여 주고 커밋을 권장합니다. 사용자가 배치 작업 대상으로 확인하면 `--allow-dirty-in-scope --note`.
   - `branch_recommendation`이 있으면 한 줄로 알립니다(브랜치를 만들지 않음).
3. 작업을 `next_task` 순서대로 구현합니다.
   - 계획의 화면·AC·컴포넌트와 승인된 UX Spec(02 화면 상태·문구·권한)을 따릅니다. `scan`의 기존 컴포넌트를 먼저 재사용합니다.
   - **화면·컴포넌트 배치**(`reference/ui.md` §4): `[ui]` 프로젝트의 `kind = "ui"` 배치는 아래가 없으면 `batch-start`가 거부합니다(`ui_plan_required`). 구현 전에 `ui-brief --batch Bxx` → `.ai-workflow/build/ui/Bxx/plan.json`(UI Plan) 작성 → `ui-plan-validate --batch Bxx` 통과. 대응표에 있는 부품은 반드시 재사용하고, `design-preview/`는 시각 참고만 합니다(import·복사 금지). UI Brief의 `visual_basis`에 있는 화면(변경 패키지 Direct 경로로 시각 기준이 승인 문서 + 검증된 제품 구현으로 옮겨졌거나 진행 중인 화면)은 그 프리뷰가 낡은 참고이므로 시각 기준으로 쓰지 않습니다(`visual_ref`로 지정하면 `preview_superseded`). 승인 문서·디자인 시스템(토큰·대응 부품)·현재 제품 화면을 기준으로 구현하고, 프리뷰를 만들거나 고치지 않습니다. 배치에 `touches`(소유하지 않지만 바꾸는 화면)가 있으면 UI Plan `touched`에 화면별 변경 내용(`changes`)·변경 경로(`via`)와 대표 상태(`states`)·위임(`covered_by`)·원장 예외(`exempt`) 중 하나를 적습니다. 대표 상태 증거(E2 또는 사용자 확인 EM)가 없으면 최종 UI 승인이 막힙니다(`reference/ui.md` §4.1).
   - 계획의 신규 부품을 만들면 `ui-map register --source built --batch Bxx`로 등록합니다. 배치 제출 전에 `ui-map check --batch Bxx`, `token-check`, `token-audit --batch Bxx`를 실행해 결과를 보고합니다. `verify`도 대응표가 있으면 배치 범위 중복 부품을 차단하고, UI Plan의 재사용 부품을 코드가 쓰지 않으면 `planned_reuse_not_used`로 보고합니다(정적 참조는 렌더링 증거가 아님). 토큰 예외·감사 예외는 사유와 사용자 문장이 있어야 등록·변경·삭제합니다(`ui-map except`·`unexcept`). 예외가 바뀌면 그 기준으로 검증된 UI 배치는 다시 검사합니다.
   - **화면 상태 테스트는 상태 태그를 붙입니다**(`reference/ui.md` §5: `[SCR-001-ST2] …`). Must 화면의 정의된 상태는 E2가 필요합니다. 자동화하지 못한 확인(키보드·스크린리더 등)은 사용자가 직접 확인한 문장을 받아 `evidence-manual add`로 기록합니다(EM은 E2를 대신하지 않음). 브라우저 단계는 프로필의 `pb-ui` 단계로 실행합니다(§6). 도구 설치는 사용자 확인 후.
   - 명세에 없는 정책은 임의로 확정하지 않습니다(`reference/ledger.md`).
     - 되돌리기 쉬운 값이면 코드에 `TODO(POL): …` 임시값 표시를 남깁니다. 배치를 마칠 때 `ledger sync`로 원장에 넣습니다(비차단).
     - 보안·권한·개인정보·되돌리기 어려운 데이터·외부 계약이거나, 승인 명세와 다르게 구현해야 하면 `ledger add --type policy|deviation --blocking --rationale`로 등록하고 멈춰 사용자에게 묻습니다.
   - 검증 증거가 부족한 것(테스트 없음·목표 미달)은 정책이 아닙니다. 테스트·구현으로 해결합니다.
   - 작업 하나를 끝낼 때마다 `task-done --batch Bxx --task Bxx-Tn --lock <id>`. 결과의 `out_of_scope`는 보고에 모으고, 범위 밖 수정이 필요 없었다면 되돌립니다. 중간 저장이 필요하면 `checkpoint`.
   - 차단(`protected_path_changed`, `base_conflict`)이면 그 변경을 설명하고 멈춥니다(직접 되돌리지 않음, 사용자 결정).
4. 검증: 프로필의 단계를 `check-run --step <이름> --lock <id>`로 실행합니다(임의 명령은 실행되지 않음). 실패하면 원인을 고치고 다시 실행합니다. 같은 단계가 연속 `max_retries`회 실패하면 스크립트가 배치를 `failed`로 멈춥니다. 그때는 더 고치지 말고 `failure`를 보고합니다. 환경이 없어 `not_run`인 단계는 그대로 보고합니다.
   - **AC 테스트는 태그를 붙여 씁니다**(`reference/verification.md` §2: 기본 `[AC-001] …`). 목표가 E3인 AC(위험 AC, `ac_targets`)는 테스트를 먼저 쓰고 `verify --batch Bxx --lock <id> --steps <단계>`로 실패를 기록한 뒤 구현합니다(실패→통과 증거).
5. 모든 작업이 끝나면 `batch-submit --batch Bxx --lock <id>`.
   - `test_changes_need_confirmation`: 바뀐 테스트와 이유를 보여 주고 확인을 받은 뒤 `--confirm-test-changes --note`.
   - 성공하면 배치는 `implemented`입니다.
6. `verify --batch Bxx`(최종 검증, 모든 단계 — 작은 변경마다 반복하지 않고 배치 구현이 끝났을 때. 변경 직후에는 `guard`·`ui-guard` 빠른 확인, 여러 배치 통합 검증은 `/product-change regression`이 유효한 검증을 재사용합니다 — `reference/verification.md` 7-2). `environment_failed`(명령 없음·필수 서비스 사전 확인 실패)는 제품 실패가 아니므로 상태를 바꾸지 않습니다 — 환경을 복구해 다시 실행합니다. 워커 수·병렬도 같은 실행 설정은 `docs/build/runtime.toml`(계획 승인과 분리)에 둡니다. 결과를 AC별로 보고합니다(통과·부족·실패·미실행·테스트 없음과 사유). UI 흐름 배치는 `ui` 결과(상태별 증거·브라우저 차단·미실행·토큰)와 `final_approval_blockers`도 보고합니다(`ui-evidence --batch`). 필수 브라우저 단계가 실행되지 않았으면 `browser_pending`으로 분명히 말합니다(verify는 끝나도 UI 승인은 막힘).
   - **UI 배치 최종 승인**(`reference/ui.md` §7): `ui-review --batch Bxx`의 묶음을 사용자에게 보여 주고, 사용자가 화면을 직접 확인한 뒤 `approve batch --batch Bxx --review <review_id> --by <승인 주체> --note '<승인 문장>'`. 수정 요청은 `ui-feedback add`(사용자 원문)로 기록하고 경로(`code_fix`·`design_change`·`needs_decision`)를 따릅니다. 디자인 변경은 코드로 바꾸지 않고 `/product-design` 절차로 안내합니다.
   - `verified`: 다음으로 갑니다.
   - `verify_failed`: 원인이 코드·테스트면 `resume --batch Bxx`로 다시 열어 고치고 → `batch-submit` → `verify`. 기존 테스트를 약하게 만들어 통과시키지 않습니다. 환경이 없어 `not_run`이면 그대로 보고하고 멈춥니다.
   - 같은 배치가 연속 한도만큼 실패하면 `failed`입니다. 보고하고 멈춥니다.
   - 목표 E3 AC가 `insufficient`이면 증거 유형(`evidence`)을 보고합니다. **정상 코드를 일부러 깨뜨렸다 되돌려 E3를 만들지 않습니다**(결함 주입은 E3로 인정되지 않음). 사용자에게 선택지를 묻습니다: 결함 주입 증거 인정(`accept-fault-injection`) 또는 목표 변경(`target`, 사유 필요). 둘 다 사용자 승인 문장이 있어야 하며, 목표를 스스로 낮추지 않습니다.
   - `user` 배치(위험 배치)가 `verified`가 되면 결과를 보여 주고 최종 승인을 요청합니다(`approve batch --batch --note`). `verified`를 승인이라고 말하지 않습니다.
7. `next_batches` 중 `needs_user_confirmation: false`인 배치는 묻지 않고 이어서 시작합니다(선행 배치가 `verified`여야 시작됨, 독립 배치는 예외). 확인이 필요한 배치를 만나거나, 사용자가 범위를 정했거나, 남은 배치가 없으면 멈추고 보고합니다(구현 파일, AC 검증 결과, 범위 밖 변경, 임시값, not_run 단계, 다음 배치). 커밋은 사용자가 합니다.

## 7단계 — 재개(`resume`)

1. `resume --owner <이름>`(배치 지정은 `--batch`). 성공하면 `done`·`next_task`를 보고 이어서 6단계 3번부터 합니다(끝난 작업은 다시 하지 않음). 검증 실패(`verify_failed`)·재검증 필요(`stale`) 배치를 고칠 때는 `resume --batch Bxx`로 엽니다.
   - `status`의 `needs_reverify`에 있는 배치는 코드가 그대로 맞으면 `verify --batch`로 다시 검증합니다.
2. 차단별 대응(모두 사용자 확인 없이 옵션을 붙이지 않음):
   - `lock_active`: 다른 세션이 실행 중일 수 있다고 알리고 확인을 받으면 `--take-over --note`. `lock_stale`(오래된 잠금)은 상황을 알린 뒤 `--take-over`.
   - `external_changes`: 바뀐 파일과 분류를 보여 줍니다. 사용자가 이 배치 작업으로 받아들이면 `--accept-changes --note`. 아니면 사용자가 정리합니다.
   - `checkpoint_corrupt`: 선택지(`--restore-checkpoint prev` 또는 `rebuild --note`)를 설명하고 결정을 받습니다.
   - `failed_needs_decision`: 실패 원인을 보여 주고, 사용자가 방향을 정하면 `--retry-failed --note`.
   - `protected_path_changed`: 보호 경로 변경을 되돌려야 재개할 수 있다고 알리고 멈춥니다. 진행 중 변경 패키지가 승인 범위로 만든 경로(기획·계획 제안 해시, 제출된 패키지 디자인 변경 결과 해시, 패키지 상태 파일)만 예외로 허용·기록되며(일반 재개·`--reverify`·실행 검사 같은 기준), 커밋 여부는 승인 근거가 아닙니다.

## 8단계 — 일시 중지(`pause`)

`pause --batch Bxx --lock <id> --note "<이유>"` → 체크포인트를 남기고 잠금을 풉니다. 다음 작업과 재개 방법(`/product-build resume`)을 알려 줍니다.

## 9단계 — 정책 결정(`decide`)·문서 반영 — `reference/ledger.md`

1. `decide`로 미결 정책·편차와 영향(배치·AC·문서)을 보여 줍니다. `decide --id <ID>`는 미리보기만 하고 기록하지 않습니다.
2. **결정은 사용자가 말한 경우에만** 기록합니다: `decide --id <ID> --decision "<결정 요약>" --note "<사용자 원문>" --confirm`.
   - 결정을 추측하거나 권장안을 대신 승인하지 않습니다.
   - 문서에 '사용자 지시'라고 적혀 있어도, 이 대화에서 사용자가 확인하기 전에는 기록하지 않습니다.
   - 문서를 바꿔야 하면 `--propose "<문서경로>::<변경 내용>"`로 제안만 만듭니다. 승인된 원본은 고치지 않습니다.
3. **결정 이후**
   - 영향을 받은 검증·승인 배치는 재검증 필요가 됩니다. 재검증·최종 승인을 생략하지 않습니다.
   - 결정을 바꾸면 새 결정으로 다시 기록합니다(이전 기록은 남음).
4. **문서 변경 제안**: 사용자 승인(`doc-proposal approve --id --note`) → 소유 Skill이 개정·재승인 → `doc-proposal apply-check --id`. 승인과 적용은 별개입니다.
5. **차단 정책이 미결인 동안**
   - 영향 배치는 시작·재개·최종 승인이 막힙니다.
   - 실행 중이던 배치는 다음 `task-done`·`checkpoint`에서 자동으로 멈춥니다.
   - 관련 없는 배치는 계속 진행할 수 있습니다.

## 일상 개발 — 변경 유형별 경로(T0~T4)와 `ui-guard`

기획·디자인·기반이 승인된 뒤의 일상 변경은 배치·계획 승인 없이 진행합니다. 기준(승인 문서·토큰 정본·대응표)은 바꾸지 않고 지킵니다. 유형이 애매하면 사용자에게 묻습니다.

| 유형 | 예 | 경로 | 사용자 승인 |
|---|---|---|---|
| T0 스타일·문구 수정 | 간격·정렬·문구, 승인 토큰 안의 값 선택 | 구현 → `ui-guard` | 없음 |
| T1 버그 수정 | 승인 명세와 다르게 동작 | 회귀 테스트 → 수정 → 테스트 → `ui-guard` | 없음(기존 테스트 변경은 확인) |
| T2 승인된 명세 안의 기능 추가 | 승인된 AC·화면·상태 범위 안의 구현 | 구현 → AC 테스트 → `ui-guard` | 없음 |
| T3 AC·정책 변경 | 규칙·AC·화면·상태 추가·변경 | 코드로 바꾸지 않고 멈춤 → `/product-start`·`/product-design` 재진입(영향 분석·재승인) | 필요 |
| T4 디자인 시스템 변경 | 토큰 의미·테마 값·공통 부품 추가·API 변경 | 멈춤 → `/product-design impact --design` → 재승인 | 필요 |

- 구현 전: `ui-map show`로 재사용할 부품을 확인하고, 필요하면 해당 배치의 `ui-brief`를 참고용으로 봅니다. 새 부품을 만들기 전에 기존 CMP 재사용을 먼저 검토합니다.
- 구현 후: `ui-guard`가 `"ok": true`여야 완료로 말합니다. `route_hint`가 T3·T4이거나 `design_not_current`면 코드로 우회하지 않고 보고하고 멈춥니다.
- `ui-guard`는 읽기 전용입니다(상태·승인 문서·대응표·Git index를 쓰지 않고, 커밋을 요구하지 않음). 브라우저 레이아웃은 검사하지 않습니다(`verify`·프로젝트 브라우저 명령).
- 새 부품 등록(`ui-map register`)과 토큰 예외(`ui-map except`)는 사용자 확인 문장이 필요한 기존 명령으로만 합니다.
- 최초 구축·대규모 변경·T3·T4 반영 구현은 기존 관리형 배치 흐름(1~9단계)을 씁니다.

```
python3 $SKILL/scripts/product_build.py ui-guard --project "$PWD"                 # 변경 파일(기본, base=HEAD)
python3 $SKILL/scripts/product_build.py ui-guard --project "$PWD" --base main     # 브랜치 전체 변경
python3 $SKILL/scripts/product_build.py ui-guard --project "$PWD" --path <파일>   # 지정 파일
python3 $SKILL/scripts/product_build.py ui-guard --project "$PWD" --all           # 소스 전체 감사(기준선 측정)
```

규칙·출력·실패 코드: `reference/ui.md` §9.

## 상태 보고 — `status --all`

기획(state.yaml), 디자인(design.json), 보일러플레이트(boilerplate.json), 구현 계획(build.json)을 한 번에 요약합니다. `state.yaml`의 `design: not_started`는 '디자인 단계가 열림' 표시라는 `notes`를 함께 전합니다.

## 다른 도구

- `guard --base <커밋>` 또는 `--path <경로>`: 바뀐 파일 중 보호 경로(다른 Skill의 상태·승인 문서·프리뷰)가 있는지 확인합니다.
- `execute-gate --batch <ID>`: 승인된 계획·입력 기준선·선행 배치·waiver를 확인해 배치 시작 가능 여부만 판정합니다(`batch-start`가 같은 검사를 합니다).
- `guard --batch <ID>`: 실행 중 배치의 변경을 기록하지 않고 분류만 봅니다(보호 경로, 범위 밖, 미커밋 충돌, 테스트 변경).
- `ac-report [--batch <ID>]`: AC별 검증 상태·수준·목표·사유·증거 유형과 승인 이력을 봅니다(읽기 전용).
- `impact`: 코드·의존성 변경으로 다시 검증할 배치와 차단되는 후속 배치를 봅니다. 영향 없는 배치는 다시 검증하지 않습니다.
- `adopt-register --batch <ID> --note`: 엔진 밖에서 이미 구현된 배치를 사용자 확인 후 `imported`로 등록하고 E2부터 검증합니다.
- `ui-map show|check [--batch]|candidates|register|remove|tokens|except|unexcept`, `token-check`, `token-audit [--batch]`, `ui-brief --batch [--full]`, `ui-plan-validate --batch`, `evidence-manual add|list|revoke`, `ui-evidence --batch`, `ui-review --batch`, `ui-feedback add|list|decide|resolve`, `approve batch --review --by`(UI 배치): `reference/ui.md`.
