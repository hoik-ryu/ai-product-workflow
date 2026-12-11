---
name: product-design
description: 승인된 기획(PRD, User Stories, User Flows, AC)을 바탕으로 대화형 UX Planning(화면 상세 기획) → UX 설계(IA, 화면 명세, 흐름, 컴포넌트, 추적성) → (워크플로 v2) Design Direction(시각 방향, 디자인 탐색) → 정적 UI 프리뷰 → UX·시각 디자인 승인까지 진행합니다. 사용자가 /product-design을 실행하거나 진행 중인 디자인 단계를 재개할 때 사용합니다.
argument-hint: "(인자 없음 — 상태에 따라 시작하거나 재개)"
disable-model-invocation: true
---

# /product-design — 승인된 기획 → UX Planning → UX 설계 → UI 프리뷰 → 승인

사용자의 **제품 저장소**(현재 작업 디렉터리)에서 실행합니다. 이 Skill의 기본 디렉터리를 `$SKILL`로 표기합니다.

- `reference/design-state.md`: 상태·전이·승인·무효화·표시 정책 (**먼저 읽기**)
- `reference/ux-planning.md`: UX Planning 인터뷰 방법
- `reference/ux-spec.md`: UX 설계 문서 순서·ID·추적성 규칙
- `reference/review-checklist.md`: UX·접근성 검토 체크리스트
- `reference/preview.md`: 프리뷰 경계·위치·실행·피드백
- `reference/change-impact.md`: 디자인 변경 영향 분류(`impact --design`, 다섯 유형·입력 형식·영향 계산)
- `reference/change-request.md`: 승인 후 변경의 유형(A–E)·변경 요청(CR)·승인 패치(Amendment)·유효 승인 기준(M1: Type B 실행), 10절 변경 패키지(`/product-change`) 연동(`change open --package`, 최종 통합 승인으로만 공식화)
- `reference/exploration.md`: 디자인 탐색(1차 구조 시안 비교·선택 → UXD, 2차 시각 시안·레퍼런스·자산·측정·품질 평가·렌더러 → 후보 VD·테마, 15절 승인 무결성), frontend-design 절차
- `templates/00`–`07`: 문서 템플릿(07 Design Direction은 v2), `templates/theme.example.json`: v2 테마 계약 예시, `templates/design-notes.md`: 인터뷰 기록 형식, `templates/preview/`: 프리뷰 앱 템플릿
- `scripts/product_design.py`: 모든 판정·상태 기록 (JSON 출력, 차단 시 종료 코드 2). 같은 폴더의 `pd_core.py`·`pd_theme.py`·`pd_impact.py`와 디자인 탐색 모듈(`pd_explore.py`·`pd_reference.py`·`pd_measure.py`·`pd_visual.py`·`pd_assets.py`·`pd_quality.py`·`pd_guard.py`·`pd_render.py`), 변경 요청 모듈(`pd_change.py`·`pd_pixel.py`·`pd_screens.py`)을 불러옵니다(직접 실행하지 않음)

호출 형식: `python3 $SKILL/scripts/product_design.py <명령> --project "$PWD" ...`

이번 실행의 사용자 입력: `$ARGUMENTS`

## 반드시 지킬 규칙

1. **상태 판정과 기록은 스크립트로만 합니다.** `.ai-workflow/design.json`을 직접 편집하지 않고, 스크립트의 차단(`"ok": false`)을 우회하지 않습니다.
   - 승인(`approve`)은 사용자가 이번 대화에서 명시적으로 승인했을 때만, 그 승인 문장을 그대로 `--note "<사용자 문장>"`으로 전달합니다. `--note`가 없거나 비어 있으면 스크립트가 거부합니다(`approval_statement_required`). 승인 문장을 지어내거나 다른 발언을 승인으로 바꿔 쓰지 않습니다.
2. **`state.yaml`과 `docs/planning/`은 읽기만 합니다.** 기획 범위를 바꿔야 하는 내용은 `PF`(기획 재검토 대상)로 기록하고 `/product-start` 재검토를 안내합니다.
3. **planning 게이트가 막히면 실행하지 않습니다.** 차단 사유와 해결 방법만 안내합니다.
4. **명시적 승인만 인정합니다**(`design-state.md`의 승인 규칙). UX 결정 확정, 구조 확인, UX 설계 승인, 시각 디자인 승인은 **각각** 받습니다. "좋네요" 같은 응답은 다시 묻습니다.
5. 승인된 파일이 바뀌었거나 상태와 파일이 다르면 **보고하고 멈춥니다.** 다시 승인하거나 해시를 다시 기록하지 않습니다.
6. 기존 디자인 파일을 고치기 전에 무엇을 왜 바꾸는지 설명하고 확인을 받습니다. 고치기 전에 `backup --path <파일>`을 실행합니다.
7. 이미 기획에서 확정된 사항은 다시 묻지 않습니다.
8. 프리뷰는 `design-preview/`에만 만들고 `frontend/`를 수정하거나 import하지 않습니다. 변경 패키지(Direct)로 시각 기준이 제품 구현으로 옮겨진 화면(`status`의 `changes.visual_basis`)의 프리뷰는 낡은 참고입니다. 그 화면의 프리뷰를 고치려면 변경 패키지 계약 `design.preview_resync`로 최신 기준에 맞춘다는 것을 밝혀야 합니다(아니면 `preview_superseded`). 실제 API·인증·비즈니스 로직을 만들지 않습니다. 디자인 탐색 시안은 `design-explore/`에만 만들고, 승인 대상이 아니므로 프리뷰·제품 코드로 복사하거나 참조하지 않습니다.
9. Git commit, push, reset, checkout, clean, stash를 실행하지 않습니다. 비밀값과 `.env`를 읽거나 만들지 않습니다.
10. 사용자와의 대화와 산출물은 한국어로 씁니다. ID, 파일명, 상태값은 영어로 유지합니다.
11. **엔진 명령이 아닌 일회성 결과는 저장소 밖에 씁니다.** 검토용 캡처, 프레임·보드, 임시 측정 JSON, 로그, 중간 렌더가 해당합니다. 먼저 `temp-dir --purpose <용도>`(예: `preview-review`, `explore-review`, `debug`)로 실행 폴더를 받아 그 경로에 씁니다. `design-preview/`(트리 해시가 바뀜)·`design-explore/`(오염 검사 색인)·`docs/` 안에 `review/` 같은 임의 폴더를 만들지 않습니다. 승인 근거로 남길 캡처만 엔진 명령으로 등록합니다. `explore-choose --evidence`는 저장소 밖 파일을 거부하므로, 증거 후보는 `temp-dir --location repo`로 받은 폴더(`.ai-workflow/tmp/`, Git 제외)에 두거나 그곳으로 복사해 등록합니다. 엔진이 `selection/evidence/`로 복사·해시합니다. 오류 재현 자료는 `temp-dir --mark-keep <폴더> --note "<이유>"`로 보관 표시합니다. 분류·보관 기준은 엔진 저장소 `docs/policies/artifact-retention.md`(v3)입니다.
12. **사용자 확인이 필요 없고 후속 작업·최종 검증에 쓰지 않는 산출물은 목적을 달성한 직후 지웁니다.** AI 자체 확인용 Preview 캡처·브라우저 스크린샷·중간 측정 이미지는 영구 보존하지 않습니다. 확인이 끝나면 `temp-clean --release <실행 폴더>`로 바로 지웁니다(보관 표시·상태 파일이 참조하는 폴더는 엔진이 거부). 사용자에게 보여 주고 확인을 기다리는 캡처, 다음 라운드·최종 검증이 쓰는 자료는 확인·검증이 끝날 때까지 지우지 않습니다. 변경 요청의 화면 검증 실행(`.ai-workflow/changes/<CR>/runs/`)은 엔진이 관리합니다. 캡처(`shots/`)는 Git에서 제외되고, 대체된 실행은 `change verify`·`approve`·`cancel` 뒤 자동 정리됩니다(결과의 `artifact_cleanup`). 현재·제출·승인 실행과 최근 실패 2개는 보존됩니다. 이 폴더를 직접 지우거나 옮기지 않으며, 수동 확인은 `artifact-clean`(기본 목록만)으로 합니다. `check`의 `artifact_warnings`(엔진 밖 캡처 폴더)는 경고일 뿐 승인·검증 상태와 무관합니다. 사용자에게 알리고, 지울지는 사용자가 정합니다. 화면 검증의 원시 측정 리포트는 엔진이 요약 리포트(`report.json`, v2)로 바꾼 뒤 판정이 같을 때만 `shots/report.raw.json`으로 옮기고, 통과 실행이면 바로 지웁니다. 실패 분석이 필요하면 엔진이 남깁니다. 사용자가 원시 리포트 보존을 요청하면 `change verify --keep-raw-report "<이유>"`를 씁니다. 리포트·명세가 기록 해시와 다르거나 없으면 `change submit`·`approve`가 `evidence_integrity`로 막힙니다. 파일을 고쳐 맞추지 말고 사용자에게 보고한 뒤 다시 검증합니다. 과거 승인 증거 경고는 `check`의 `evidence_integrity`로만 보고합니다(소급 실패 아님). 기존 기록 경량화는 `artifact-compact`(기본 dry-run)로 계획을 보여 주고, 사용자 승인 문장을 받은 뒤에만 `--apply --note`로 적용합니다. 보관소는 `--release-archive`가 Git 복구 가능을 확인할 때만 지워지며, 기간으로 지우지 않습니다. `artifact-clean`은 패키지 보관본(`/product-change` pre/) 정리도 함께 다룹니다. 권장 ignore 블록은 `gitignore-check`(기본 dry-run)로 차이를 보여 주고, 사용자 승인 문장을 받은 뒤에만 `--apply --note`로 엔진 관리 블록만 바꿉니다(사용자 규칙 유지, 기존 프로젝트 자동 적용 없음). 이관 적용은 세 엔진 판정 스냅샷을 전후 비교해 하나라도 다르면 자동으로 되돌립니다. 중단된 이관(적용 중 표시)이 있으면 모든 이관이 막히므로 `--restore <보관소> --note`로 먼저 복구합니다. 보관소 해제는 원본이 원격에서 복구될 때(durable)만 기본 허용이며, 로컬 커밋에만 있으면 사용자가 위험을 확인한 문장과 함께 `--accept-local-history --note`로만 해제합니다. 정리·이관 명령은 Build 검증 범위(`scope-refs`)를 확인할 수 없으면 아무것도 지우거나 쓰지 않습니다(fail-closed). 기준: `docs/policies/artifact-retention.md` v4 §8.

## 0단계 — 사전 점검(매 실행)

`check`를 실행하고 결과로 분기합니다.

| 결과 | 행동 |
|---|---|
| `engine_repo`, `not_git_repo`, `no_commits`, `planning_not_approved`, `no_workflow_state` | 사유와 해결 방법을 보고하고 멈춤 |
| `status: not_started`, `existing_paths` 있음 | 기존 파일 목록을 보고하고 멈춤(덮어쓰지 않음) |
| `status: not_started` | 1단계 |
| `design_outdated` | 7단계(기획 변경 대응) |
| `state_mismatch` | `cross_verify.problems`를 그대로 보고(승인 후 변경, 제시 후 변경, 누락 등)하고 선택지(재검토 `reopen` / 사용자 복원)를 제시하고 멈춤 |
| 정상 | `next`와 단계 상태에 따라 2–6단계로 이동 |

**재개할 때(새 세션)는 질문이나 작업 전에 먼저 3–5줄로 진행 요약을 보여 줍니다**: 현재 단계와 revision, 끝난 주제·결정 수, 미결 DQ·PF, 이번에 이어서 할 일.

상태를 보고할 때는 `design.json` 기준으로 말하고, `display_note`의 의미를 한 줄로 덧붙입니다.

## 1단계 — 시작

1. `start`를 실행합니다(미커밋 변경이 있으면 거부됨 → 커밋을 안내).
2. 사용자에게 기준(planning revision, 시작 커밋)과 4단계 진행 순서를 짧게 알립니다.

## 2단계 — UX Planning (화면 상세 기획)

`reference/ux-planning.md`를 따릅니다.

1. 처음이면 분석을 `.ai-workflow/design-notes.md`의 `## 분석`에 쓰고, `templates/00-ux-decisions.md`로 `docs/design/00-ux-decisions.md`를 만듭니다(front matter `revision`은 준비 중 revision). 주제 진행 현황 표를 채웁니다.
2. 우선순위가 가장 높은 미완료 주제로 질문 2–4개를 만들고, **제시하기 전에** `design-notes.md`에 라운드(상태 `답변 대기`, 질문 ID `R0N-Q#`, 선택지, 권장안과 근거, 관련 기획 ID)를 저장한 뒤 `pending`으로 확인합니다. 저장한 내용 그대로 제시하고 멈춥니다(`templates/design-notes.md` 형식).
3. 답을 받으면 라운드를 `답변 완료`로 바꾸고 원문을 적은 뒤, 00 문서를 갱신하고 `done --path docs/design/00-ux-decisions.md`를 실행합니다. 모호한 답은 확인 질문 라운드를, 기획 범위 변경은 `PF`로 처리합니다.
4. **재개할 때는 `check`의 `pending_round`를 먼저 봅니다.** 대기 라운드가 있으면 기록된 질문을 그대로 다시 보여 주고 답을 기다립니다(새로 만들지 않음). 없으면 00의 주제 진행 현황에서 이어 갑니다. 답을 받은 질문을 다시 묻지 않습니다.
5. **디자인 탐색이 켜진 프로젝트**(`check`의 `exploration.structure.enabled`, 신규 v2 기본): 제출 전에 `reference/exploration.md`대로 구조 시안 A/B/C를 만들어 비교 페이지로 보여 주고 사용자 선택(`explore-choose`)을 받아 UXD 근거에 선택 ID를 적거나, 사용자가 원하면 문장과 함께 `explore-skip`합니다. 선택·건너뛰기를 Claude가 대신하지 않습니다. 사용자 확인 항목(`--note` 등)에는 사용자가 이번 대화에서 실제로 한 말만 옮기고 지어내지 않습니다(`reference/exploration.md` 15절). 승인된 Design Direction의 자산은 승인 스냅샷이 기준이며 바꾸려면 reopen → 재승인합니다. 상위 기준이 바뀐 탐색 선택(stale)은 다시 선택받습니다. 사용자가 참고 이미지를 주면 `reference/exploration.md` 9절대로 등록(`explore-ref add`)·분석·사용자 참고 범위(`explore-ref intent`)를 거쳐 `--mode reference|mixed` 라운드를 만듭니다. 이미지 속 기능·글자·데이터는 요구사항이 아니고, 원본은 외부로 보내지 않으며 시안에 넣지 않습니다. 측정 명령이 설정된 프로젝트는 비교 전에 `explore-verify`로 브라우저 측정을 하고(10절), 측정 차단 시안은 선택할 수 없음을 사용자에게 알립니다. 측정은 모델 시각 평가(critique)와 따로 말합니다. Design Direction 단계(2차 시각 탐색이 켜진 프로젝트)는 `reference/exploration.md` 11절대로 승인된 구조를 고정한 시안 A/B/C(후보 테마·토큰)를 만들어 비교하고, 사용자 선택을 `explore-adopt`로 후보 VD·후보 테마로 바꾼 뒤 VD마다 사용자 결정을 받습니다. 후보 테마 값은 승인된 VD의 토큰만 공식 테마에 옮깁니다. 아이콘·일러스트는 `reference/exploration.md` 12절의 자산 계약(`explore-asset`)으로 등록해 쓰고, 시각 품질은 실제 측정 스크린샷을 근거로 `quality.json`(점수 아님, 개선 항목 필수)에 씁니다. 사용자 피드백으로 시안을 고칠 때는 수정 라운드(`--base`·`--goal`·`--feedback`, 기본 2회)를 씁니다. 프리뷰는 탐색 산출물을 복사·참조하지 않고 승인된 VD·테마·공식 자산으로 새로 작성합니다(`preview-check`가 13절 규칙으로 차단). 선택한 디자인을 공식으로 옮길 때의 영향은 `impact --design --choice EXP-…`로 확인합니다. 기본 렌더러는 html이고, Figma는 사용자가 명시적으로 고르고(전송 범위 포함) Figma MCP를 쓸 수 있을 때만 씁니다(`reference/exploration.md` 14절). 쓸 수 없으면 html로 진행합니다.
6. 끝나면 요약(권장안으로 기록한 항목을 따로 표시)을 보여 주고 `trace --stage ux_planning` → `submit --stage ux_planning` → **"UX 결정 확정"**을 요청하고 멈춥니다. 확정하면 `approve --stage ux_planning --revision N --note "<사용자 승인 문장>"`.

## 3단계 — UX Specification (화면 설계)

`reference/ux-spec.md`를 따릅니다.

1. `begin --stage ux_spec`.
2. 01(IA)과 02(화면 목록 + 최소 필드)를 쓰고 각각 `done`. `trace --stage structure`가 통과하면 IA·라우트 표·화면 목록을 제시하고 **"구조 확인"**을 요청하고 멈춥니다. 확인하면 `checkpoint`.
3. 03 → 02 상세 → 04 → 05 순서로 쓰고 각각 `done`. 화면에는 UX 결정(UXD)을 반영하고 참조합니다.
4. `trace --stage ux_spec`의 오류를 모두 고칩니다. `review-checklist.md`로 자체 점검하고 05에 적습니다.
5. `submit --stage ux_spec` → 요약(화면 수, 커버리지, 주요 결정, 체크리스트 이슈, 기획 피드백)과 함께 **"UX 설계 승인"**을 요청하고 멈춥니다. 승인하면 `approve --stage ux_spec --revision N --note "<사용자 승인 문장>"`.

## 4단계 — UI Preview (시각 디자인 검토)

`reference/preview.md`를 따릅니다.

1. `begin --stage preview` → `design-preview/`가 없으면 `preview-scaffold`.
2. 토큰, mock 데이터, 화면 컴포넌트, registry, manifest를 작성합니다. `templates/06-preview-review.md`로 06 문서를 만들고 `done`.
3. `preview-verify`가 통과할 때까지 고칩니다. 실패를 성공으로 보고하지 않습니다.
4. 실행 명령과 주소(화면·상태별 링크 예시)를 안내하고 **화면별 피드백**을 요청하고 멈춥니다.
5. 피드백은 06의 `FB` 표와 `design-notes.md`에 기록합니다. 반영 전에 피드백을 사실 목록으로 정리해 `impact --design --request <프로젝트 밖 파일>`로 유형과 영향을 확인합니다(`reference/change-impact.md`). 시각 표현은 프리뷰에서 고치고(`preview-verify`, `done` 다시 실행), UX 설계 변경이 필요한 피드백은 영향(프리뷰 승인 무효화)을 설명하고 확인을 받은 뒤 `reopen --stage ux_spec`으로 처리합니다.
6. 피드백이 정리되면 `submit --stage preview` → **"시각 디자인 승인"**을 요청하고 멈춥니다. 승인하면 `approve --stage preview --revision N --note "<사용자 승인 문장>"`.

## 5단계 — 수정 요청과 재검토

- 제출 후 수정 요청: `reopen --stage <s> --reason "<요청 요약>"` → 수정할 파일을 고치고, 그 단계의 **모든 산출물** front matter `revision`을 준비 중 revision으로 올린 뒤 각각 `done` → 다시 제출. UX 설계에서 화면 구성(IA 라우트 표와 화면 ID)이 바뀌지 않았다면 구조 확인을 다시 받지 않아도 됩니다(스크립트가 판단).
- 승인 후 변경: 변경 요청 기능을 켠 v2 프로젝트는 먼저 5-1단계(`change plan`)로 유형을 봅니다. B는 CR, C는 `/product-change` 변경 패키지로 처리해 단계 재승인을 피합니다. D(전역 토큰·공통 계약)·E(요구사항·흐름·권한)도 변경 패키지를 쓸 수 있으면 `/product-change`가 우선입니다(`route.via`; D는 계약에 `tokens` 명시, 엄격한 전체 영향). 변경 패키지를 쓸 수 없을 때(기능을 켜지 않은 프로젝트·v1 등)만 `route.fallback`대로 영향(하위 단계 승인 무효화)을 먼저 설명하고 확인을 받은 뒤 `reopen`.
- 이전 UX 결정 변경: `refs --id UXD-###`로 영향 화면을 보고합니다.
- 디자인 변경 요청은 먼저 `impact --design`으로 분류합니다(① 정보·행동, ② 토큰 의미·이름, ③ 테마 값, ④ 시각 표현, ⑤ 구현 메모). 결과의 `effective_stage`·`reapproval_stages`를 사용자에게 보여 주고, `needs_review`·`conditional` 항목은 사용자 판단을 받습니다. 목표 단계가 아직 없는 유형(`target_available: false`)은 없다고 설명하고, 지금 적용되는 단계로 처리합니다. 분류 결과만으로 `reopen`하지 않습니다(사용자 확인 필요).
- 작업 트리의 디자인 파일 변경은 `impact --design`(기본 기준 `HEAD`)으로 파일·토큰 이름 기준 분류를 볼 수 있습니다.

## 5-1단계 — 승인 후 변경 요청(CR, v2 + `change enable`한 프로젝트, `reference/change-request.md`)

승인된 디자인을 바꾸는 자연어 요청은 이 순서로 처리합니다. 사용자에게 A–E를 매번 고르게 하지 않습니다.

1. 요청을 사실 목록으로 정리해 **프로젝트 밖** 임시 파일에 쓰고 `change plan --request <파일>`(읽기 전용)을 실행합니다. 이미 파일을 고쳤다면 `--base HEAD`로 실제 차이도 판정됩니다.
2. 결과의 유형(`type.recommended`·`minimum`), 영향 범위(`scope`: 화면·상태·컴포넌트·자산·토큰·AC), 필요한 승인·검증(`required`), 경로(`route`)를 짧게 알립니다.
3. 유형별 진행
   - **A**: 디자인 승인 유지. 승인 산출물(docs/design·design-preview·자산·테마·기획)은 건드리지 않고 /product-build(guard·verify)로 진행합니다.
   - **B**: `pre_confirmation_required`가 false이고 요청이 구체적이면 **사용자의 요청 원문**을 `--scope-note`로 넘겨 `change open` 하고 바로 작업합니다(추가 질문 없음). 오탈자는 `{"kind":"typo","doc","from","to"}`, 프리뷰 렌더링 보정은 `{"kind":"render_fix","target":"preview","screen" 또는 "files"}`처럼 대상을 구체적으로 적으면 실제 차이로 판정합니다. true이면 그 이유를 보여 주고 확인 문장을 받아 `--pre-confirm`으로 넘깁니다.
   - **C**: `change open`(M1 CR)으로 실행하지 않고 **`/product-change` 변경 패키지**로 진행합니다(`route.steps`). 계약은 기획 ID를 비우고 디자인 범위(영향 화면·바뀌는 VD·CMP 등)와 회귀 배치만 적습니다. 사용자 승인은 계약(1차)·최종 통합(2차) 2회이고, Design Direction·Preview 단계 재승인과 디자인 재탐색은 요구하지 않습니다(최종 승인 후 패치로 기록). 영향 화면과 함께 이 경로를 설명합니다. 디자인 실행 경로는 변경 유형과 따로 정합니다(`route.design_path` 추천): 기존 디자인 시스템(승인 토큰·공통 컴포넌트·UI 패턴)으로 해결되면 **direct** — 프리뷰를 고치지 않고 필요한 문서만 고친 뒤 제품 코드에 바로 반영해 제품 화면을 실측합니다. 새 화면 구성·복잡한 상호작용·구현 전 시각 확인이 필요하면 preview, 새 디자인 방향·시안 비교면 exploration(`/product-change` reference 2.2절). D(전역 토큰)는 direct가 아닙니다. 작업 규모(`route.scale`: light·standard·full)도 따로 추천되며, 규모는 새로 만들 산출물만 줄이고 안전 검증은 줄이지 않습니다(`/product-change` reference 2.3절). 변경 패키지를 쓸 수 없는 경우(디자인 변경 요청·패키지 기능을 켜지 않음 등)에만 `route.fallback`(reopen 정식 경로)을 안내하고 확인을 받습니다.
   - **D·E**: 변경 요청(`change open`)으로 실행하지 않습니다. 변경 패키지 기능을 쓸 수 있으면 **`/product-change`**로 안내합니다(`route.via`·`route.steps`: D는 계약 `design.units`에 `tokens` 명시 → 전체 화면·전체 배치 회귀, E는 기획 ID 계약). 사용자 승인은 계약·최종 2회입니다. 변경 패키지를 쓸 수 없을 때만 `route.fallback`(기존 `reopen`·`/product-start` 재검토)을 안내하고 확인을 받습니다.
   - 사용자가 더 엄격한 유형을 원하면 그대로 따릅니다. 더 낮은 유형은 엔진이 거부합니다(`change_type_insufficient`).
4. Type B 작업: 범위 안의 파일만 고칩니다. 자산 보정은 새 자산을 `explore-asset add --derived-from <승인 자산>`으로 등록하고 07 VD 관련의 ID와 프리뷰 사본을 바꾸거나(후속 자산), 선언한 자산을 `explore-asset replace`합니다(제자리). 결과의 `rights.status`가 `inherited`면 권리 확인을 따로 묻지 않습니다(최종 확인 때 함께 보여 줌). `confirmation_required`면 사유를 보여 주고 `explore-asset confirm`(사용자 문장)이 필요합니다. 사용자 문장을 지어내거나 다른 확인을 권리 확인으로 넓혀 쓰지 않습니다.
5. `change verify --id` → 전체 앱 빌드와 영향 화면 실제 브라우저 검증(측정 명령이 확인돼 있어야 함)을 따로 봅니다. 측정이 실제로 끝나지 않으면 통과가 아니며, 측정 환경이 없을 때만 사용자 문장으로 `--screen-waiver`(면제로 따로 기록)를 씁니다. 실제 차이를 자동 판정할 수 없다는 `pre_confirmation_required`가 나오면 그 차이를 보여 주고 확인 문장을 받아 `change scope --accept --note`로 기록합니다. 실패 항목을 고칩니다. `scope_expanded`·`change_escalated`가 나오면 바뀐 범위·유형을 사용자에게 보여 주고, 재확인 문장을 받아 `change scope --accept --note` 하거나, 되돌린 뒤 `change cancel` 후 정식 경로로 갑니다.
6. `change submit --id` → 전후 비교(자산 픽셀 비교 결과·바뀐 파일·영향 화면, 필요하면 프리뷰 실행 안내)를 보여 주고 **최종 확인을 한 번** 받습니다. 그 문장을 `change approve --note`로 넘깁니다. 작업 전 요청 원문을 최종 확인으로 재사용하지 않습니다(엔진이 거부).
7. 완료 보고: 기존 승인 revision이 그대로이고 패치(AMD-n)가 추가됐다는 것, /product-build에서는 영향 화면 배치만 재검증 대상이라는 것을 알립니다. 커밋은 사용자가 합니다.
- 진행 중 CR이 있으면 영향 화면의 구현 배치 검증·승인이 막히고, 단계 `reopen`도 막힙니다. 체인 문제(`amendment_chain_broken`)는 자동으로 고치지 않고 보고합니다.
- 기능 켜기는 사용자 동의 후 `change enable`(계획) → `--confirm --note "<사용자 문장>"`입니다. 켜지 않은 프로젝트는 기존 5단계 흐름 그대로입니다.

## 6단계 — 완료 보고

적용 중인 단계(v1: UX Planning·UX 설계·프리뷰, v2: 여기에 Design Direction — `check`의 단계 목록 기준)가 모두 승인되면 보고합니다: 기준 planning revision, 단계별 승인 revision, 화면 수·컴포넌트 수·커버리지, 미결 DQ·PF, 프리뷰 실행 방법, 다음 단계. 다음 단계는 `/product-build`(승인된 planning·design을 확인하고 구현 계획 → 계획 승인 → 배치 구현 → 검증)입니다. 실행은 사용자가 결정합니다.

커밋은 사용자가 합니다. 디자인 단계가 만든 백업(`.ai-workflow/backup/design/`)도 함께 커밋해야 커밋 후 미추적 파일이 남지 않습니다(남아 있으면 `/product-init` 사전 점검이 미커밋 변경으로 멈춤). 예:
`git add docs/design design-preview .ai-workflow/design.json .ai-workflow/design-notes.md .ai-workflow/backup/design && git commit -m "docs(design): UX 설계와 UI 프리뷰 승인"` (백업 폴더가 없으면 그 경로는 빼기)

## 7단계 — 기획 변경 대응

1. `impact`로 바뀐 기획 ID와 이를 참조하는 UXD·SCR·CMP를 보고합니다. 디자인 승인이 모두 무효가 되었음을 알립니다.
2. 기획이 재승인·커밋되어 있으면, 사용자 확인 후 `rebase --confirm` → UX Planning부터 바뀐 항목 중심으로 재검토합니다(바뀌지 않은 결정은 다시 묻지 않음).

## 워크플로 v2 전환(WF-D05)

- `config.workflow`가 없으면 v1이며 위 절차가 그대로입니다. v2 전환은 **사용자가 요청하고 명시적으로 승인한 경우에만** 합니다("v2 전환 승인" 같은 명시적 표현).
- 새 프로젝트를 v2로 시작하려면 사용자 확인 후 `start --workflow v2 [--theme-file <경로>]`. Design Direction 게이트와 디자인 탐색(구조·시각)이 기본으로 켜집니다. 기존 프로젝트(전환 포함)에는 탐색이 자동으로 켜지지 않으며, 켜거나 끄는 것은 사용자 문장으로 `explore-config --enable|--disable structure|visual|all --note --confirm`입니다(시각 탐색은 게이트가 켜져 있어야 함).
- 순서: `migrate --to v2 [--theme-file <경로>]`로 계획을 보여 줌 → 기존 승인·해시·revision이 그대로라는 점, design_direction은 승인 없이 추가된다는 점, 테마 파일 효과를 설명 → 승인 → `--confirm`.
- **Design Direction(07, v2만)**: UX 설계 승인 뒤 `begin --stage design_direction` → `templates/07-design-direction.md`로 작성 → `trace --stage design_direction` → `done` → `submit` → **"디자인 방향 승인"** → `approve`. 시각 결정(VD)은 사용자에게 하나씩 결정을 받아 '승인'·'제외'로 정합니다(후보·미결정이 남으면 제출 불가). UX 설계를 바꿔야 하는 요청(①·②)은 07에서 결정하지 않고 CR로 남겨 `reopen --stage ux_spec`을 안내합니다. 승인되지 않은 VD는 프리뷰에 쓰지 않습니다.
- **테마(v2, `design-theme/v1`)**: 렌더링 값은 테마 파일, 토큰 이름·의미는 04입니다. 04 문서를 고쳐 값을 맞추지 않습니다. 테마를 바꾸면 `theme-check`로 확인하고, 프리뷰 `tokens.css`는 `theme-check --print-css`의 기대 CSS로 맞춥니다. 테마에 새 토큰 이름이 필요하면 ②로 UX Spec 개정을 안내합니다. 테마 경로 변경은 사용자 확인 후 `migrate --replace-theme-file`.
- **렌더러(07의 code·figma·both)**: 엔진은 Figma를 호출하지 않습니다. Figma를 쓸 수 없으면 사용자 확인 후 06의 '사용 렌더러'를 code로 바꾸고 사유를 적어 Code-first로 진행합니다. 어느 경로든 최종 승인은 프리뷰입니다.
- **design_direction 게이트**: 이미 v2인 프로젝트는 꺼져 있고(선택 단계), 프리뷰 진행·승인에 영향이 없습니다. 켜기는 사용자 동의 후 `migrate --to v2 --enable-gate design_direction`(계획) → `--confirm`. 켜면 다음 프리뷰 시작·제출·승인부터 Design Direction 승인이 필요하고, 이미 승인된 프리뷰는 그대로 유지된다는 점을 먼저 설명합니다.
- v2 `check`에서 `theme_changed`(테마 값만 바뀜)가 나오면 UX Spec 승인은 유지된다고 설명하고, 확인을 받아 `reopen --stage preview` → `preview-verify` → 재승인합니다.
- `check`의 문제에 `requires_user_decision: true`가 있으면 분류를 사용자에게 보여 주고 판단을 받습니다. 분류만으로 `reopen`하거나 승인하지 않습니다.
- 자세한 규칙: `reference/design-state.md`의 "워크플로 v2", `reference/change-impact.md` §5.

