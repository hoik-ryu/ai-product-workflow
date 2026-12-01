# 디자인 실행 경로(Direct · Preview · Exploration) 분리

- 상태: **구현됨(2026-11-30)**. 사용자 최종 승인 대기
- 기록일: 2026-11-30(과제 기록) → 같은 날 구현
- 발견 경위: badminton 제품의 CP-004(예정) 검토 중. 기존 PageHeader 적용·기존 카드 스타일 재사용·아이콘 교체처럼 기존 디자인 시스템만 쓰는 단순 디자인 수정에도 별도 Preview 구현·실측이 필요했음
- 규칙 문서: `skills/product-change/reference/change-package.md` 2.2절(정본), `skills/product-design/reference/change-request.md` 10절, `skills/product-build/reference/ui.md` 7절

## 1. 문제(구현 전 동작)

엔진은 변경 유형(A–E) 하나로 경로를 정했고, 디자인을 어디서 만들고 검증할지는 따로 판단하지 않았습니다.
- Type A만 Preview 없이 진행할 수 있었고, 승인 디자인 산출물이 바뀌지 않아야 했습니다.
- 화면 명세(SCR·VD)가 바뀌면 C(또는 E)가 되었고, 디자인 검증은 항상 프리뷰 기준이었습니다(`change verify`의 화면 실측 대상은 프리뷰).
- 문서만 고치고 프리뷰를 두면, 낡은 프리뷰가 구현의 시각 기준으로 남았습니다(우회).

## 2. 구현 요약

**두 축 분리**: 변경 유형(A–E: 승인·범위·회귀의 엄격도)은 그대로 둡니다. 계약 `design.path`(`direct`·`preview`·`exploration`)가 디자인을 어디서 만들고 무엇으로 검증할지 정합니다. 적지 않으면 `preview`(하위 호환)입니다.

| 경로 | 적용 | 생략 | 유지되는 검증 |
|---|---|---|---|
| direct | 승인 토큰·공통 컴포넌트·UI 패턴으로 해결되는 변경(헤더 통일, 카드 스타일 재사용, 아이콘 교체, 기존 토큰으로 색·여백·글자, 방향이 분명한 기능 추가 — Type C·E 모두) | design-preview 수정·빌드·실측, 탐색·이미지 생성·시안 비교 | 필요한 문서 수정·정합성, 제품 화면 실측(브라우저 E2·뷰포트·접근성·콘솔·핵심 상호작용), 토큰·직접 값·공통 컴포넌트 검사, 계약 범위, 영향 배치 회귀, 승인·해시 무결성 |
| preview | 새 화면 구성, 복잡한 상호작용, 구현 전 시각 확인 | 없음 | 기존 그대로 |
| exploration | 새 디자인 방향·브랜드 콘셉트·시각 대안 | 없음 | 탐색 후 preview 그대로 |

**선택과 적합성**
- 경로는 AI가 요청·기존 디자인 계약·범위·시각적 불확실성으로 판단해 최초 계약에 적습니다. 분명하면 묻지 않고, 사용자가 프리뷰·이미지 생성을 원하지 않으면 반영합니다.
- 엔진은 결정적 사실로 direct 적합성을 검사합니다(`open`·`amend-contract`의 `design_path`). 막는 사실(`direct_blockers`)이 있으면 direct 계약은 `gaps.design_path`로 승인할 수 없습니다.
  - 막는 사실: 전역 토큰(`tokens`), 바꿀 화면 없음, 새 화면, 구현 프로필의 브라우저 검증 단계(pb-ui) 없음, 구현 배치 없는 화면
- `product_design.py change plan`의 `route.design_path`는 추천과 막는 사실을 보여 줍니다. `required.by_design_path`는 경로별 생략·유지 검증을 보여 줍니다.

**Direct 실행**: 계약 승인(1) → 필요한 기획·문서 수정(문서 변경이 없어도 됨) → 패키지 디자인 변경 verify·submit(화면 실측은 `deferred_to_product`) → 계획 수정(필요 시) → 제품 코드 직접 구현 → `verify --available browser` → `regression --available browser` → 최종 묶음(계약 화면마다 이 패키지 기준 브라우저 E2 필수, `direct_product_unverified`) → 최종 승인(2) → finalize.

**경로 초과**: direct 진행 중 다음 변경은 `design_path_exceeded`로 멈춥니다. `check`도 design-preview 변경을 계약 밖으로 잡습니다.
- design-preview 수정
- 02·04의 새 화면·공통 컴포넌트
- 자산 추가·교체

전역 토큰·계약 밖 화면은 기존 `contract_scope_exceeded`로 멈춥니다.

계약 개정 분류:
- **기술적(승인 승계)**: `direct → preview`(검증 강화), `preview_resync` 추가
- **실질적(추가 승인)**: `preview → direct`, `→ exploration`, `exploration →`, 검증 완화

**공식 디자인 기준(시각 기준)**: 기존 effective baseline(디자인 패치 체인)을 그대로 씁니다.
- Direct 패키지 finalize 때 패치에 `design_path`와 `visual_basis`를 기록합니다. `visual_basis`는 화면·상태 → `source: product`와 패키지·배치·실행·상태·뷰포트·UI 증거 digest입니다. digest 체인으로 보호되며, 기존 프리뷰·승인 기록은 바꾸거나 지우지 않습니다.
- `product_design.py status`의 `changes.visual_basis`가 현재 기준을 보여 줍니다. 바뀌지 않은 화면은 기존 Preview 승인이 기준입니다.
- 낡은 프리뷰 보호:
  - UI Brief의 `visual_basis` 표시(digest 제외 — 기존 검증 기록 유지)
  - UI Plan `visual_ref`가 그 프리뷰를 가리키면 `preview_superseded`
  - 이후 패키지가 그 화면 프리뷰를 고치면 `preview_superseded`. `design.preview_resync`로 최신 기준에 맞춘다고 밝혀야 하며, 그 패키지가 finalize되면 기준이 preview로 돌아갑니다(이력 보존).

## 3. 검증

- 새 스위트 `tests/product_change_design_path_test.py`(44 검사, 독립 픽스처): 변경 패키지 픽스처에 UI 배치 3개(B1 로그인·B2 대진·B3 마이페이지, CMP-001 공통 버튼 재사용)와 브라우저 대역을 더했습니다.
  - 정상(사용자 승인 2회)
    - D1: Type C 단일 화면 헤더·카드 Direct
    - D2: 아이콘·여백, 문서 변경 없음 + 같은 화면 후속 패키지
    - D3: Type E 기능 추가 Direct(기획·계획 개정 포함)
    - D4: 낡은 프리뷰 표시·차단
    - D6: 공용 컴포넌트 → 두 화면 실측·회귀
    - D7: Preview 경로 + preview_resync
    - D8: Exploration
    - D9: finalize 중단·재실행
    - D10: 경로 미기재 기존 계약 하위 호환
  - 차단
    - X1: 제품 화면 검증 없이 최종 묶음
    - X2: 계약 밖 화면
    - X3: 승인되지 않은 전역 토큰(계약·실행 중)
    - X4: 제출 후 제품 코드 변조
    - X5: 검증 완화
    - X6: 낡은 프리뷰로 덮어쓰기
    - X7: 경로 초과·무단 경로 변경
    - X8: 새 공통 컴포넌트
- 작업량 비교(같은 픽스처, 마이페이지 SCR-003 수준 변경의 디자인 단계)

| 항목 | Direct | Preview |
|---|---|---|
| design-preview 파일 수정 | 0개 | 1개 이상 |
| 디자인 변경 verify | 0.2초 | 34.9초 |
| verify 검사 | 자산 권리·픽셀 | 자산 권리·픽셀 + 프리뷰 검사·빌드·Chrome 화면 실측 |
| 화면 실측 | 제품 화면(구현 배치 verify — 어느 경로든 필요) | 프리뷰 화면 + 제품 화면 |

- 전체 회귀(Docker + PD_FULL=1, 2026-11-30): 스위트 38개 · PASS 1899 · FAIL 0 · SKIP 0. 직전 승인 기준은 37개·1845였습니다. 늘어난 54건은 새 스위트 44건과, 별도로 진행된 미커밋 엔진 변경의 테스트 10건입니다.

## 4. 남은 제약

- 엔진은 브라우저를 직접 실행하지 않습니다. Direct 제품 실측은 프로젝트 브라우저 어댑터의 `pb-ui-report/v1` 결과를 믿습니다. 시각 '정답 이미지'와의 픽셀 비교는 하지 않습니다.
- 브라우저 검증 단계가 없는 프로젝트는 direct를 쓸 수 없습니다(`direct_blockers`). badminton은 현재 `build-profile.toml`의 pb-ui 단계가 주석 처리돼 있어 이 조건에 해당합니다. 켜려면 프로필 변경(계획 입력 → 계획 재승인)이 필요하고, 이는 사용자 결정입니다.
- 비패키지 경로(Preview 단계 reopen 전체 재승인, Type B CR)는 `visual_basis`를 바꾸지 않습니다. preview로 되돌리는 공식 경로는 `preview_resync` 패키지뿐입니다.
- exploration은 패키지 안에서 preview와 같은 검증으로 다룹니다. 탐색 수행 여부(design-explore 기록)는 엔진이 강제하지 않습니다.
- 기존 동작(이번 변경과 무관): UI 배치 증거 digest에는 코드 트리가 들어 있습니다. 그래서 패키지 회귀가 다른 UI 배치의 기존 승인을 무효로 만들고, 계약 밖 엔진 회귀 배치(`regression_engine`)는 finalize가 승인을 승계하지 못해 verified로 남습니다. 공용 컴포넌트 영향 배치는 계약 `build.regression`에 적으면 최종 승인으로 기록됩니다.
