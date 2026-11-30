---
name: product-change
description: 이미 승인된 제품(기획·디자인·구현 계획·배치)의 변경을 하나의 변경 패키지(Change Package)로 묶어, 사용자 승인 2회(변경 계약 → 최종 통합)로 기획·디자인·구현에 반영합니다. ID 단위 영향 분석(간접 전파 포함), 계약 범위 안 승인 승계, 최종 통합 승인 후 finalize·재개, 공식 빌드·배포 게이트를 제공합니다. 사용자가 /product-change를 실행하거나 승인된 제품의 요구사항 변경(AC 폐기·수정 등)을 요청할 때 사용합니다.
argument-hint: "(변경 요청 설명 — 예: AC-164 취소 복원 기능을 폐기)"
disable-model-invocation: true
---

# /product-change — 승인된 제품의 변경 패키지

사용자의 **제품 저장소**(현재 작업 디렉터리)에서 실행합니다. 이 Skill의 기본 디렉터리를 `$SKILL`로 표기합니다.

- `reference/change-package.md`: 상태·계약 형식·영향 분석 규칙·승인 결합·finalize·복구·한계 (**먼저 읽기**)
- `scripts/product_change.py`: 모든 판정·상태 기록(JSON 출력, 차단 시 종료 코드 2). `pc_graph.py`(ID 그래프·영향 분석)를 불러옵니다.

호출 형식: `python3 $SKILL/scripts/product_change.py <명령> --project "$PWD" ...`

이번 실행의 사용자 입력: `$ARGUMENTS`

## 언제 쓰는가

- 기획·디자인·구현 계획이 **이미 승인된** 제품에서 요구사항을 바꿀 때(AC 폐기·수정·추가, 정책 변경).
- 기획 변경 없이 **디자인만** 바꿀 때(Type C: 버튼 위치·크기·스타일, 기능 유지 레이아웃, VD 변경 등). `product_design.py change plan`이 C로 판정하고 이 경로를 안내합니다(`route.owner: /product-change`). 계약의 `ids`는 비우고 `design.screens`·`design.units`·`build.regression`만 적습니다. 기획 단계는 건너뛰며, Design Direction·Preview 단계 재승인이나 디자인 재탐색 없이 최종 승인 후 패치로 기록됩니다.
- **전역 디자인 계약(Type D: 토큰·테마·공통 컴포넌트 계약·전역 시각 정책)**도 기능이 켜져 있으면 이 경로가 우선입니다. 계약 `design.units`에 `"tokens"`를 넣으면 영향은 모든 화면·전체 배치 회귀로 엄격하게 잡힙니다.
- **요구사항·흐름·권한 변경(Type E)**도 기능이 켜져 있으면 이 경로가 우선입니다(`product_design.py change plan`의 `route.via`). 켤 수 없을 때만 `route.fallback`(기존 재검토)을 씁니다.
- 구현만 고치는 Type A는 `/product-build`(회귀 검증), 경미한 디자인 패치 Type B는 `/product-design` 변경 요청(확인 1회)을 그대로 씁니다.
- 신규 제품의 첫 기획·디자인·구현은 기존 Skill(`/product-start`·`/product-design`·`/product-build`)의 단계별 승인 경로를 그대로 씁니다. 이 Skill은 그 경로를 바꾸지 않습니다.
- 기능을 켜지 않은 프로젝트(`enable` 전)는 기존 재개정 경로 그대로입니다.

## 반드시 지킬 규칙

1. **상태 판정과 기록은 스크립트로만 합니다.** `.ai-workflow/change.json`·`state.yaml`·`design.json`·`build.json`을 직접 편집하지 않습니다. 차단(`"ok": false`, 종료 코드 2)을 우회하지 않습니다.
2. **사용자 승인은 두 번입니다: 변경 계약(`approve-contract`)과 최종 통합(`approve-final`).** 두 경우 모두 사용자가 이번 대화에서 한 승인 문장을 **그대로** `--note`로 전달합니다. 단계별 승인 문장을 만들어 내거나, 한 번의 승인 문장을 여러 단계 승인으로 나눠 쓰지 않습니다(각 Skill의 공식 기록은 finalize가 최종 승인 원문과 묶음 digest를 붙여 남깁니다).
3. **계약 승인 뒤에는 범위 안 작업을 멈추지 않고 이어서 합니다.** 기획 개정 → 디자인 → 계획 → 구현 → 검증 → 회귀 → 최종 묶음까지 연속으로 진행하고, 사용자에게는 **실제 승인 경계에서만** 묻습니다. 실제 승인 경계는 다음뿐입니다:
   - 엔진이 `escalated`/`contract_scope_exceeded`를 냄(계약에 없는 요구사항 ID, 계약 밖 파일·화면·디자인 단위, 허용하지 않은 위험 작업, 테스트 삭제·완화)
   - `amend-contract` 결과가 `approval_carried: false`(실질적 계약 변경: 새 요구사항·정책 의미·권한/데이터 접근·디자인 범위 확대·위험 증가·검증 완화·회귀 축소)
   - 최종 통합 승인(`approve-final`)
   다음은 승인 경계가 **아닙니다**(사용자에게 묻지 말고 진행): 영향 배치 회귀 검증(계약 밖 배치 포함), 공용 파일 변경으로 넓어진 회귀, 바꾸지 않는 영향 단위의 근거 기록, 기술적 계약 개정(`approval_carried: true` — 회귀·검증·유지 항목 추가, ID 표기 정리, 같은 위험 태그의 다른 표기, 범위 축소), 같은 패키지 배치가 만든 미커밋 파일, 제출 뒤 수정한 패키지 디자인 변경의 재검증·재제출, finalize의 계획 기준 승계.
   계약을 벗어나면 변경을 사용자에게 설명하고 `amend-contract` → `approve-contract`(새 승인 문장)를 받습니다. 실질적으로 바뀐 계약에 이전 승인을 재사용하지 않습니다(엔진이 거부).
4. **영향 분석을 줄이지 않되, 범위를 나눠 적습니다.** `plan`·`open`이 보고한 간접 영향(직접 참조가 없어도 화면·결정·프리뷰 파일을 통해 이어지는 것)과 보수적 확대(`widened`)는 계약에서 다음 중 하나로 다룹니다. "직접 참조 없음"은 "영향 없음"이 아닙니다.
   - **실제 변경 범위**: 바꿀 디자인 단위·화면(`design.units`·`design.screens`), 코드·문서 파일(`files`), 재작업 배치(`build.rework`)
   - **검토 범위**(`review`): 영향은 있지만 바꾸지 않을 디자인 단위·화면·파일. 승인된 '바꾸지 않음'으로 최종 묶음에 표시되고, 바꾸면 계약 밖 변경으로 멈춥니다(단위별 `review` 명령이 필요 없음)
   - **회귀 검증 범위**: 영향 배치는 계약에 적지 않아도 엔진이 회귀 범위로 잡습니다(`regression_scope`). 재검증만 필요한 배치를 `build.rework`·`build.regression`에 넣으려고 계약을 개정하지 않습니다
   - 승인 뒤 영향이 넓어지면(`impact_expanded`) 새 단위는 검토만 할 수 있고 바꿀 수 없습니다. 바꾸지 않는 근거는 `review --unit A,B,C --reason`(쉼표로 여러 단위)으로 남깁니다
5. **기존 미커밋 작업을 보호합니다.** `open`은 열 때의 작업 트리(패키지 전 미커밋 변경)를 스냅샷·백업합니다. `git reset --hard`, `git clean`, 조건 없는 `git restore`·`checkout`으로 되돌리지 않습니다. 되돌릴 때는 `abandon --restore`만 쓰고, 엔진이 안전하지 않다고 하면 멈추고 보고합니다.
6. **공식 빌드·배포 전에는 `gate`를 확인합니다.** 진행 중·finalize 중인 패키지가 있으면 종료 코드 2입니다. 계약 범위 안의 임시 빌드·테스트는 할 수 있습니다.
7. Git staging·commit·push·reset·clean·stash를 실행하지 않습니다. 비밀값과 `.env`를 읽거나 만들지 않습니다.
8. 사용자와의 대화와 산출물은 한국어로 씁니다. ID·파일명·상태값은 영어로 유지합니다.

## 절차

### 0. 사전 점검

`status`를 실행합니다. `change_disabled`이면 `enable`(계획만 보여 줌) → 사용자 동의 문장 → `enable --confirm --note "<원문>"`. 디자인 v2 프로젝트는 디자인 변경 요청 기능도 같은 동의로 켜집니다. **기획 문서를 고치기 전에 켭니다**(기획이 승인본과 다르면 디자인 쪽 기능을 켤 수 없음).

진행 중인 패키지가 있으면(`executing`·`escalated`·`awaiting_final_approval`·`finalizing`) 새 패키지를 열지 않고 `resume --id`로 이어 갑니다. 동시에 하나만 진행합니다.

### 1. 영향 분석(읽기 전용)

1. 사용자 요청을 ID로 옮깁니다. 기획을 이미 고쳤으면 `plan`(승인 기획 대비 현재 차이), 아니면 `plan --ids '{"remove":["AC-164"],"modify":[...]}'`.
2. 결과의 `impact`를 사용자에게 요약합니다: 직접·간접 영향(경로 `path`와 이유 `why`), 영향 화면과 검토 화면(`review_screens`), 디자인 단위, 프리뷰 파일, 배치, 코드 언급, 폐기 ID의 남은 유효 참조(`dangling_refs`)와 이력 참조(`historical_refs`), 보수적 확대(`widened`), 다시 승인할 필요가 없는 단계(`stages_inherited`).

### 2. 변경 계약 → 1차 승인

1. 계약 초안 JSON을 **프로젝트 밖**(예: `temp-dir`)에 씁니다(형식은 `reference/change-package.md` 2절). 목적·정책·바뀌는 ID·유지할 것(keep)·디자인 단위와 화면(바꿀 것)·검토 범위(`review`: 영향은 있지만 바꾸지 않을 단위·파일)·재작업 배치·파일 범위·DB/API·테스트 변경(삭제·수정·추가)·위험 작업·검증 방법을 채웁니다. 1단계 `plan` 결과의 영향 단위·화면·코드 언급은 모두 바꿀 범위 또는 `review`에 들어가야 합니다.
   - 재작업 배치가 계획에서 위험 배치(`approval_reasons`의 `risk:…`)면 그 위험 태그를 `risky_ops`에 적습니다(예: `["data_loss", "permission"]`). 표기는 자유지만 엔진은 정규화한 태그로 비교합니다.
2. `open --contract <파일>` → `gaps`가 있으면 `fill_hint`대로 보강해 `amend-contract`(승인 전 보강은 사용자 개입이 아님). `risk_warnings`가 있으면 같은 방식으로 `risky_ops`를 보강합니다(그대로 두면 그 배치 시작이 막힘). `regression_scope`는 계약에 옮겨 적을 필요가 없습니다.
3. `docs/changes/CP-###.md`를 사용자에게 보여 주고 **1차 승인 문장**을 받아 `approve-contract --id CP-### --note "<원문>"`.

### 3. 실행(계약 범위 안)

1. 기획 개정: `/product-start` 규칙대로 문서를 고친 뒤(폐기 ID는 취소선·이력 표기, ID 재사용 금지, 4개 문서 revision 공유) `snapshot-planning --id`. 이후 디자인·구현은 이 제안을 임시 기준으로 진행하며 기존 승인은 무효가 되지 않습니다.
2. 디자인 영향이 있으면 `product_design.py change open --package CP-###` → 계약 범위 안에서 문서·프리뷰 수정 → `change verify --id CR-###`(화면 실측 포함) → `change submit --id CR-###`. 디자인 CR은 따로 승인하지 않습니다(최종 통합 승인으로).
3. 구현 계획을 바꾸면 계획 파일 수정 → `snapshot-plan --id`. 재작업 배치는 `/product-build`의 `batch-start`·구현·`verify`로 진행합니다(검증은 패키지 표식과 함께 기록).
4. 수시로 `check --id`(계약 밖 파일·위험 작업). 계약 `review`에 없는데 영향받았지만 바꾸지 않은 단위는 `review --id --unit A,B --reason`.
5. `regression --id`(구현이 있는 모든 배치 verify). 같은 패키지의 디자인 변경은 계약 밖 화면 배치의 검증을 막지 않습니다.
6. 제출한 패키지 디자인 변경 뒤에 디자인 파일을 또 고쳤다면(예: 구현 편의로 프리뷰 파일 이동) `change verify` → `change submit`을 다시 합니다. `submit-final`이 미리 알려 줍니다.

### 4. 최종 통합 승인 → finalize

1. `submit-final --id` → 묶음(전후 차이·산출물·화면 검증·배치 검증·회귀·바꾸지 않은 영향 단위와 이유) 요약을 사용자에게 보여 줍니다.
2. **2차 승인 문장**을 받아 `approve-final --id --note "<원문>"`. 묶음 digest가 승인 이후 바뀌었으면 거부되고 다시 `submit-final`부터 합니다.
3. 승인 직후 finalize가 자동 실행됩니다(기획 → 디자인 범위 rebase·승인 패치 → 구현 계획·배치 승인 승계). 계획 파일을 바꾸지 않은 패키지는 계획 입력 기준을 새 기획으로 승계합니다(계획 재승인 없음). 중간에 멈추면 `resume --id`(멱등). 끝나기 전에는 `gate`가 공식 빌드·배포를 막습니다.
4. 끝나면 `product_design.py check`·`product_build.py check`·`gate`가 모두 통과하는지 확인합니다(outdated·stale이 남으면 원인을 보고하고 숨기지 않음).

### 취소

`abandon --id --reason`(파일은 그대로) 또는 `abandon --id --reason --restore`(계약 범위 파일만, 안전할 때만 복원; 패키지 전 미커밋 작업과 범위 밖 파일은 보존). 기존 승인 기록은 바뀐 적이 없으므로 그대로입니다.
