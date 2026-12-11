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
- 기획 변경 없이 **디자인만** 바꿀 때(Type C: 버튼 위치·크기·스타일, 기능 유지 레이아웃, VD 변경 등). `product_design.py change plan`이 C로 판정하고 이 경로를 안내합니다(`route.owner: /product-change`). 계약의 `ids`는 비우고 `design.screens`·`design.units`·`design.path`·`build.regression`만 적습니다. 기획 단계는 건너뛰며, Design Direction·Preview 단계 재승인이나 디자인 재탐색 없이 최종 승인 후 패치로 기록됩니다.
- **작업 규모**(`scale`: light·standard·full, 변경 유형·디자인 경로·위험도와 별개 — `reference/change-package.md` 2.3절): 요청 규모에 비례해 실행합니다. 요구사항 명확성·의존성·흐름 변경·디자인 시스템 재사용·신규 화면/상호작용·API·데이터·권한·불확실성·기존 산출물 재사용으로 판단하고(화면·파일 수만으로 정하지 않음, Type E·위험만으로 Full로 올리지 않음), 근거(`scale_reason`)·생략과 재사용(`execution`)과 함께 최초 계약에 적습니다. Light는 기존 문서 부분 수정·기존 계획 재사용·새 문서·새 배치·탐색·프리뷰·이미지 생략이 기본이며, 위험이 크면 Light 그대로 위험 검증만 강화합니다. 디자인 변경이 없는 작업에는 디자인 산출물을 만들지 않습니다. 안전 하한선은 규모와 무관합니다.
- **디자인 실행 경로**(`design.path`, 변경 유형과 별개 — `reference/change-package.md` 2.2절): 기존 디자인 시스템(토큰·공통 컴포넌트·UI 패턴)으로 해결되는 변경은 **direct**(프리뷰 없이 제품 코드에 바로 반영, 제품 화면 실측), 새 화면 구성·복잡한 상호작용·구현 전 시각 확인이 필요하면 **preview**, 새 디자인 방향·시안 비교면 **exploration**. Type C도 E도 direct일 수 있습니다. 요청이 분명하면 묻지 않고 최초 계약에 적고, 사용자가 프리뷰·이미지 생성을 원하지 않으면 그 의사를 반영합니다(direct가 막히는 사실이 있으면 계약 전에 설명).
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
6. **공식 빌드·배포 전에는 `gate`를, 실제 배포 직전에는 `gate --deploy`(배포 대상의 미검증·`browser_pending`도 종료 2)를 확인합니다.** `deferred`(검증되지 않은 배치·`browser_pending`·패키지 회귀 미실행/낡음)가 있으면 통과로 보고하지 않습니다. 진행 중·finalize 중인 패키지가 있으면 종료 코드 2입니다. 계약 범위 안의 임시 빌드·테스트는 할 수 있습니다.
7. Git staging·commit·push·reset·clean·stash를 실행하지 않습니다. 비밀값과 `.env`를 읽거나 만들지 않습니다.
8. **사용자 확인이 필요 없고 후속 작업·최종 검증에 쓰지 않는 산출물은 목적을 달성한 직후 지웁니다.** 계약 초안·AI 자체 확인 캡처 같은 일회성 파일은 `temp-dir` 폴더에 쓰고, 사용이 끝나면 `temp-clean --release <폴더>`로 지웁니다. 최종 묶음에서 사용자에게 보여 줄 자료는 `approve-final` 전까지 지우지 않습니다. 패키지 사전 백업(`.ai-workflow/changes/<CP>/pre/`)은 엔진이 관리합니다. `finalize`·`abandon`이 상태 저장과 복원을 마친 뒤 정리하며, 작업 트리와 내용이 다른 보관본은 보관 기한(기본 14일) 동안 남깁니다. 직접 지우지 않습니다. 정리 경고는 패키지 결과에 영향을 주지 않습니다. 새 `change.json`은 `product-change/v2`(영향 기록을 무손실 정규화)입니다. 영향 분석을 다시 계산해 바뀌면 승인 당시 영향 기록은 `impact_archive`에 남고 `status --id`의 `impact_basis`가 현재 계산과 승인 당시를 구분해 보여 줍니다. 승인 당시 근거를 재계산 결과로 바꿔 설명하지 않습니다. 기존 기록 경량화 계획은 `state-compact --all`(세 엔진 dry-run 모음)로 보여 주고, 적용은 엔진별로 사용자 승인 문장을 받은 뒤 각 엔진 명령(`--apply --note`)으로 합니다. `status`는 읽기 전용이며 보관본을 정리하지 않습니다. 수동 정리는 `artifact-clean`(기본 목록만, `--apply`로 삭제)입니다. 이관 적용은 세 엔진 판정 스냅샷을 전후 비교해 하나라도 다르면 자동으로 되돌립니다. 중단된 이관(적용 중 표시)이 있으면 모든 이관이 막히므로 `--restore <보관소> --note`로 먼저 복구합니다. 보관소 해제는 원본이 원격에서 복구될 때(durable)만 기본 허용이며, 로컬 커밋에만 있으면 사용자가 위험을 확인한 문장과 함께 `--accept-local-history --note`로만 해제합니다. 정리·이관 명령은 Build 검증 범위(`scope-refs`)를 확인할 수 없으면 아무것도 지우거나 쓰지 않습니다(fail-closed). 기준: 엔진 저장소 `docs/policies/artifact-retention.md`(v4).
9. 사용자와의 대화와 산출물은 한국어로 씁니다. ID·파일명·상태값은 영어로 유지합니다.

## 절차

### 0. 사전 점검

`status`를 실행합니다. `change_disabled`이면 `enable`(계획만 보여 줌) → 사용자 동의 문장 → `enable --confirm --note "<원문>"`. 디자인 v2 프로젝트는 디자인 변경 요청 기능도 같은 동의로 켜집니다. **기획 문서를 고치기 전에 켭니다**(기획이 승인본과 다르면 디자인 쪽 기능을 켤 수 없음).

진행 중인 패키지가 있으면(`executing`·`escalated`·`awaiting_final_approval`·`finalizing`) 새 패키지를 열지 않고 `resume --id`로 이어 갑니다. 동시에 하나만 진행합니다.

### 1. 영향 분석(읽기 전용)

1. 사용자 요청을 ID로 옮깁니다. 기획을 이미 고쳤으면 `plan`(승인 기획 대비 현재 차이), 아니면 `plan --ids '{"remove":["AC-164"],"modify":[...]}'`.
2. 결과의 `impact`를 사용자에게 요약합니다: 직접·간접 영향(경로 `path`와 이유 `why`), 영향 화면과 검토 화면(`review_screens`), 디자인 단위, 프리뷰 파일, 배치, 코드 언급, 폐기 ID의 남은 유효 참조(`dangling_refs`)와 이력 참조(`historical_refs`), 보수적 확대(`widened`), 다시 승인할 필요가 없는 단계(`stages_inherited`).

### 2. 변경 계약 → 1차 승인

1. 계약 초안 JSON을 **프로젝트 밖**(예: `temp-dir`)에 씁니다(형식은 `reference/change-package.md` 2절). 목적·정책·바뀌는 ID·유지할 것(keep)·디자인 단위와 화면(바꿀 것)·디자인 실행 경로(`design.path`·`path_reason`, 디자인 영향이 있으면)·작업 규모(`scale`·`scale_reason`)·생략과 재사용(`execution`, 생략은 근거와 함께)·검토 범위(`review`: 영향은 있지만 바꾸지 않을 단위·파일)·재작업 배치·파일 범위·DB/API·테스트 변경(삭제·수정·추가)·위험 작업·검증 방법을 채웁니다. 1단계 `plan` 결과의 영향 단위·화면·코드 언급은 모두 바꿀 범위 또는 `review`에 들어가야 합니다.
   - 재작업 배치가 계획에서 위험 배치(`approval_reasons`의 `risk:…`)면 그 위험 태그를 `risky_ops`에 적습니다(예: `["data_loss", "permission"]`). 표기는 자유지만 엔진은 정규화한 태그로 비교합니다.
2. `open --contract <파일>` → `gaps`가 있으면 `fill_hint`대로 보강해 `amend-contract`(승인 전 보강은 사용자 개입이 아님). `execution_plan`(필수·조건부·생략·재사용·필수 검증·승인 경계)을 계약 문서와 함께 보여 줍니다. `gaps.execution`(Light와 맞지 않는 사실, 안전 하한선·필수 작업 생략, 위험 검증 기준 없음)은 `fill_hint`대로 보강합니다. `design_path.direct_blockers`가 있는데 direct로 적었으면 `gaps.design_path`로 승인할 수 없습니다 — preview(또는 exploration)로 바꾸거나 막는 사실을 해소하고, 경로를 바꾼 이유를 계약 문서와 함께 사용자에게 보여 줍니다. `risk_warnings`가 있으면 같은 방식으로 `risky_ops`를 보강합니다(그대로 두면 그 배치 시작이 막힘). `regression_scope`는 계약에 옮겨 적을 필요가 없습니다.
3. `docs/changes/CP-###.md`를 사용자에게 보여 주고 **1차 승인 문장**을 받아 `approve-contract --id CP-### --note "<원문>"`.

### 3. 실행(계약 범위 안)

1. 기획 개정: `/product-start` 규칙대로 문서를 고친 뒤(폐기 ID는 취소선·이력 표기, ID 재사용 금지, 4개 문서 revision 공유) `snapshot-planning --id`. 이후 디자인·구현은 이 제안을 임시 기준으로 진행하며 기존 승인은 무효가 되지 않습니다.
2. 디자인 영향이 있으면 `product_design.py change open --package CP-###` → 계약 범위 안에서 수정 → `change verify --id CR-###` → `change submit --id CR-###`. 디자인 CR은 따로 승인하지 않습니다(최종 통합 승인으로).
   - **direct**: 필요한 디자인 문서(SCR·VD 등)만 고칩니다. **design-preview는 고치지 않고, 프리뷰 빌드·실측·디자인 탐색·이미지 생성·시안 비교를 하지 않습니다**(문서 변경이 없어도 CR을 열어 verify·submit — 시각 기준 전환 기록용). 화면 검증은 3단계 제품 실측이 대신합니다(`screen_verification: deferred_to_product`). 다른 Skill 지침의 프리뷰 작업으로 되돌아가지 않습니다.
   - **preview·exploration**: 문서·프리뷰 수정 → `change verify`(프리뷰 빌드·화면 실측). exploration은 먼저 `/product-design` 탐색으로 방향을 고릅니다.
   - `design_path_exceeded`(direct로 할 수 없는 변경: 프리뷰 수정, 새 공통 컴포넌트·새 화면, 자산 추가·교체)나 `preview_superseded`(Direct로 시각 기준이 제품으로 옮겨진 화면의 낡은 프리뷰 수정)로 멈추면 경로 적합성을 다시 평가해 `amend-contract`합니다. 같은 의도에 프리뷰 확인만 더하는 `direct → preview`와 `preview_resync` 추가는 기술적 개정(승인 승계), 새 토큰·범위 확대·`preview → direct`는 실질 개정(추가 승인)입니다.
3. 구현 계획을 바꾸면 계획 파일 수정 → `snapshot-plan --id`. 재작업 배치는 `/product-build`의 `batch-start`·구현·`verify`로 진행합니다(검증은 패키지 표식과 함께 기록).
4. 수시로 `check --id`(계약 밖 파일·위험 작업·실행 계획). `scale_exceeded`(생략하기로 한 작업을 실제로 함 — Light의 새 문서·새 배치 등)면 실행 계획을 재평가해 `amend-contract`(규모 상향·생략 철회는 기술적 개정으로 승인 승계, 사용자에게 묻지 않음)합니다. 계약 `review`에 없는데 영향받았지만 바꾸지 않은 단위는 `review --id --unit A,B --reason`.
5. `regression --id`(통합 검증 — 기본 증분: 이 패키지 기준으로 이미 검증됐고 지금도 유효한 배치는 재사용하고, 바뀐(stale)·미검증 배치와 실행 중 회귀로 무효가 된 배치만 실행. `--force`면 전체. 같은 회귀 실행 안에서 `runtime.toml [share]` 단계는 한 번만 실행해 배치에 공유하고 AC·E3 판정은 배치마다 따로). 같은 패키지의 디자인 변경은 계약 밖 화면 배치의 검증을 막지 않습니다. 승인 문서가 바뀌어 UI Brief가 달라진 UI 배치는 `ui-brief` → UI Plan 확인 → `ui-plan-validate` 뒤 회귀합니다. **direct는 제품 화면 실측이 완료 조건**이므로 재작업 배치 `verify`와 `regression`을 브라우저 환경과 함께(`--available browser`) 실행합니다. 브라우저를 실행할 수 없으면 성공으로 보지 않고(`direct_product_unverified`) 사용자에게 보고합니다.
6. 제출한 패키지 디자인 변경 뒤에 디자인 파일을 또 고쳤다면(예: 구현 편의로 프리뷰 파일 이동) `change verify` → `change submit`을 다시 합니다. `submit-final`이 미리 알려 줍니다.

**연속 변경과 검증 시점**: 사용자가 같은 목적의 관련 변경을 이어서 요청하면 계약 범위 안이면 같은 패키지에서 이어 작업합니다(새 패키지·새 문서를 만들지 않고 기존 문서의 필요한 부분만 수정). 변경마다 빌드·브라우저 실측·회귀를 반복하지 않고 `check`(빠른 확인)만 합니다. 통합 검증(재작업 배치 `verify`, `regression`)은 사용자가 검증을 요청할 때, 커밋·배포를 준비할 때, 패키지를 마칠 때(`submit-final` 전) 합니다. `environment_failed`(필수 서비스 미실행 등)는 제품 실패가 아니며 기존 검증·승인을 바꾸지 않습니다 — 환경을 복구해 다시 실행합니다. 미실행·유예 검증은 통과가 아닙니다(`gate`의 `deferred`). 중간 커밋은 막지 않지만 최종 승인·배포 전에 해소합니다. 중간 작업 보고서를 따로 파일로 만들지 않습니다.

### 4. 최종 통합 승인 → finalize

1. `submit-final --id` → 묶음(전후 차이·산출물·화면 검증·배치 검증·회귀·바꾸지 않은 영향 단위와 이유) 요약을 사용자에게 보여 줍니다. direct면 `design.path`와 화면별 제품 실측(`design.visual_basis`: 배치·실행·상태·뷰포트)과 "최종 승인 후 이 화면의 시각 기준은 승인 문서 + 검증된 제품 구현이 되고, 기존 프리뷰는 낡은 참고로 남음"을 함께 보여 줍니다.
2. **2차 승인 문장**을 받아 `approve-final --id --note "<원문>"`. 묶음 digest가 제출 이후 바뀌었으면 거부됩니다(`changed_since_final_submit`). 변경을 되돌려 다시 승인받거나, `resume --id --reopen --reason`으로 실행 상태로 돌아가 필요한 검증 후 `submit-final`부터 다시 합니다(상태 파일을 직접 고치지 않음).
3. 승인 직후 finalize가 자동 실행됩니다(기획 → 디자인 범위 rebase·승인 패치 → 구현 계획·배치 승인 승계). 계획 파일을 바꾸지 않은 패키지는 계획 입력 기준을 새 기획으로 승계합니다(계획 재승인 없음). 중간에 멈추면 `resume --id`(멱등). 끝나기 전에는 `gate`가 공식 빌드·배포를 막습니다.
4. 끝나면 `product_design.py check`·`product_build.py check`·`gate`가 모두 통과하는지 확인합니다(outdated·stale이 남으면 원인을 보고하고 숨기지 않음).

### 취소

`abandon --id --reason`(파일은 그대로) 또는 `abandon --id --reason --restore`(계약 범위 파일만, 안전할 때만 복원; 패키지 전 미커밋 작업과 범위 밖 파일은 보존). 기존 승인 기록은 바뀐 적이 없으므로 그대로입니다.
