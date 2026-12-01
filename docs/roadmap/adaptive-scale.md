# 작업 규모(Light · Standard · Full)와 적응형 실행 계획

- 상태: **구현됨(2026-11-30)**, 사용자 최종 승인 대기
- 범위: 기존 프로젝트 변경 워크플로(`/product-change` 변경 패키지, `/product-design change plan` 추천)만 다룹니다. 신규 프로젝트의 단계별 워크플로는 바꾸지 않습니다.
- 정본 규칙: `skills/product-change/reference/change-package.md` 2.3절
- 선행 작업: `docs/roadmap/design-execution-path.md`(디자인 실행 경로)

## 1. 목적

요청 규모에 비례해 워크플로를 실행합니다. 간단한 변경이 불필요한 기획 문서, 디자인 탐색, Preview, 이미지, 구현 계획, 중복 검증을 만들지 않게 합니다. 분류 자체가 새 절차가 되지 않도록, 엔진은 사실 대조만 하고 분류는 AI가 최초 계약에 한 번 적습니다.

## 2. 판단 축(서로 독립)

| 축 | 어디에 | 정하는 것 |
|---|---|---|
| 변경 유형 A–E | `change plan` 판정 | 승인·범위·회귀의 엄격도 |
| 작업 규모 light·standard·full | 계약 `scale`·`scale_reason`(없으면 standard) | 무엇을 새로 만들고 무엇을 재사용·생략할지 |
| 디자인 실행 경로 direct·preview·exploration | 계약 `design.path` | 디자인을 어디서 만들고 무엇으로 검증할지 |
| 위험도 | 계약 `risky_ops`(정규화 위험 태그)·계획 위험 배치 정책 | 추가로 필요한 검증 |

## 3. 엔진 구현 위치

- `skills/product-design/scripts/pd_core.py`: `SCALES`, `contract_scale`, `scale_of`, `EXEC_SKIPPABLE`(생략 가능 항목), `EXEC_FLOOR`(안전 하한선 — 생략 불가)
- `skills/product-change/scripts/product_change.py`
  - `scale_assessment`: Light와 맞지 않는 결정적 사실(데이터 모델·API 계약, 전역 토큰, 새 화면, exploration) — 수량·위험·Type E는 막지 않음
  - `execution_plan`: 필수·조건부·생략(근거)·재사용·필수 검증·승인 경계 — `open`·`amend-contract` 결과와 계약 문서
  - `execution_gaps`: 계약 공백 `gaps.execution`(Light 모순, 하한선·필수 작업 생략, 근거 없는 생략, 위험 검증 기준 없음)
  - `execution_actuals`·`execution_violations`: 실제 작업과 생략 선언 대조 → `scale_exceeded`(`check`·`snapshot-plan`·최종 묶음)
  - `classify_amendment`: 규모·근거·실행 계획 조정은 기술적 개정(기존 `technical_carry`로 승인 승계). 검증 축소·범위 확대는 기존 규칙대로 실질적 개정
  - `final_bundle`: `execution`(규모·필수·생략·재사용·실제로 한 작업)
  - `design_path_assessment`: Direct 사용 불가 안내 `direct_unavailable`(원인·설정·공식 승인 절차·설정 후 가능 여부·대체 경로)
- `skills/product-design/scripts/pd_change.py`: `recommend_scale` → `change plan`의 `route.scale`
- Skill·reference: `skills/product-change/SKILL.md`·`reference/change-package.md` 2.3절, `skills/product-design/SKILL.md`·`reference/change-request.md` 10절, `README.md`

## 4. 검증

`tests/product_change_scale_test.py` 36건. 디자인 실행 경로 테스트의 픽스처를 재사용합니다.

전체 회귀(Docker + PD_FULL=1, 최종 고정 코드 1회, 2026-11-30): 스위트 39개 · PASS 1935 · FAIL 0 · SKIP 0.

| 시나리오 | 결과 |
|---|---|
| L1 단순 구현 오류 | Type A·light 추천, /product-build 회귀만, 승인 0 |
| L2 카드 여백·아이콘(Light·Direct) | 산출물 = 계약 2개 + 제품 코드 1개, 승인 2 |
| L3 단일 화면 개선(Light) | 02 한 줄 부분 수정 + 제품 코드, 승인 2 |
| L4 기존 API·UI 패턴 기능 추가(Type E·Standard) | 기획·디자인 문서 부분 개정·계획 개정(기존 배치), 새 문서·배치·프리뷰 없음, 승인 2 |
| L5 Light + 데이터 손실 위험 | Light 유지 + 위험 검증 필수, 검증 기준 없으면 승인 불가 |
| L6 공용 컴포넌트 다중 화면(Standard) | 영향 배치는 회귀(재사용), 두 화면 제품 실측, 승인 2 |
| L7 대규모 기능·데이터 모델 | Light 승인 불가, Full 가능(direct라 프리뷰 요구 없음) |
| L8 디자인 없는 백엔드(Light) | 디자인 산출물·디자인 변경 요청 없음, 승인 2 |
| L9 Full인데 Preview·이미지 불필요 | 승인 가능, 프리뷰 생략·이미지 조건부 |
| L10 작업 중 규모 상향 | `scale_exceeded`(실행 상태 유지) → 상향 개정 승인 승계 → 승인 2 |
| L11 규모 하향 | 검증 그대로면 승계, 검증 축소면 재승인, 하한선 생략은 승인 불가 |
| L12 기존 계약 | scale 없음 = standard, 모순 검사·묶음 형식 불변 |
| L13 Direct 사용 불가 | 원인·설정·계획 재승인 절차·대체 경로 안내 |

## 5. 남은 제약

- 규모 판단(명확성·불확실성 등)은 AI의 판단입니다. 엔진은 Light와 맞지 않는 결정적 사실과 실행 계획의 모순·실제 작업 일치만 검사하고, Standard·Full의 문서 깊이(분석 충분성)는 판정하지 않습니다.
- 실제 작업 감지는 파일 경로 기준입니다: 기획 문서, `docs/design/`, `design-preview/`, `design-explore/`, 계획 파일, `docs/` 아래 새 문서, 계획의 새 배치 ID, 디자인·문서 경로의 이미지. 문서 안 변경의 양은 보지 않습니다.
- Type A·B는 변경 패키지가 아니므로 `route.scale` 추천만 있고, 실행 계획 대조는 하지 않습니다(기존 경로 그대로).
