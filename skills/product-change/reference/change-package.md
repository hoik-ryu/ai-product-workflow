# 변경 패키지(Change Package) 레퍼런스

승인된 제품의 변경을 **사용자 승인 2회**(변경 계약 → 최종 통합)로 처리합니다. 각 단계의 엔진 검증(추적성·프리뷰 검사·빌드·화면 실측·배치 검증·회귀)은 생략하지 않고, 사용자에게 다시 묻는 횟수만 줄입니다.

## 1. 상태와 소유권

| 파일 | 소유(쓰기) | 내용 |
|---|---|---|
| `.ai-workflow/change.json` | `/product-change` | 기능 켜짐·패키지 목록·각 패키지 상태·기준 스냅샷·영향·승인·finalize 진행 |
| `docs/changes/CP-###.json`·`.md` | `/product-change` | 계약 원본(revision별)과 사람이 읽는 렌더링 |
| `.ai-workflow/changes/CP-###/pre/` | `/product-change` | 패키지를 열 때의 미커밋 파일 백업(Git 제외) |
| `state.yaml`·`design.json`·`build.json` | 각 Skill | 패키지는 각 Skill CLI의 `--package` 옵션으로만 바꿈 |

상태 저장은 `.ai-workflow/.change.lock`(O_EXCL) 잠금 아래에서 하며, 읽은 뒤 다른 프로세스가 바꿨으면 거부합니다. 같은 패키지 키가 두 번 있는 `change.json`(병합 흔적)은 `state_duplicate_keys`로 멈추고 자동으로 고르지 않습니다.

패키지 상태: `awaiting_contract_approval` → `executing` ⇄ `escalated` → `awaiting_final_approval` → `finalizing` → `approved` / 언제든 `abandoned`.
진행 중(앞의 다섯 개)인 패키지는 하나만 둘 수 있습니다. 진행 중인 디자인 변경 요청(M1 CR)이 있으면 패키지를 열지 않습니다(반대도 같음).

## 2. 변경 계약 형식(`change-contract/v1`)

```json
{
  "schema": "change-contract/v1",
  "purpose": "주문 취소 복원(AC-164)을 폐기한다",
  "policy": "취소된 주문은 되돌리지 않는다",
  "ids": {"add": [], "modify": ["AC-160"], "remove": ["AC-164", "FLOW-005-S7d"]},
  "keep": ["주문 취소 자체(AC-159)", "주문 상세 화면 레이아웃"],
  "design": {"units": ["VD-084", "VD-085", "UXD-112"], "screens": ["SCR-112", "SCR-226"], "files": [],
             "path": "direct", "path_reason": "기존 카드 스타일·공통 헤더 패턴만 사용, 시안 불필요"},
  "build": {"rework": ["B11"], "regression": ["B2", "B6"]},
  "review": ["SCR-226", "UXD-112", "backend/app/modules/orders/notes.md"],
  "files": ["frontend/src/features/orders/**", "backend/app/modules/orders/**"],
  "db_api": {"migrations": [], "api": {"add": [], "modify": [], "remove": []}},
  "tests": {"remove": [{"ac": "AC-164", "paths": ["backend/tests/modules/test_order_restore.py"]}], "modify": [], "add": []},
  "risky_ops": [],
  "verification": ["B11 재작업, B2·B6 회귀", "SCR-112·SCR-226 화면 실측"],
  "scale": "standard", "scale_reason": "요구사항 하나 폐기, 기존 화면·컴포넌트 재사용, 흐름 일부 변경",
  "execution": {"skip": [{"item": "build_plan", "reason": "배치 정의 불변(계획 기준 승계)"}], "reuse": ["주문 조회 API(변경 없음)"]}
}
```

- 계약은 **프로젝트 밖** 파일로 만들어 `open --contract`로 등록합니다. 엔진이 `docs/changes/`에 복사·렌더링합니다.
- `design.units`에 `"tokens"`를 넣어야 디자인 토큰·테마 변경이 허용됩니다.
- `design.path`(선택): **디자인 실행 경로** `direct`·`preview`·`exploration`(§2.2). 적지 않으면 `preview`(기존 동작). `path_reason`은 판단 근거 문장, `preview_resync`는 시각 기준이 제품 구현으로 옮겨진 화면의 프리뷰를 이 패키지에서 최신 기준으로 다시 맞출 때 그 화면 목록(preview·exploration 경로만, `design.screens` 안).
- `scale`·`scale_reason`·`execution`(선택): **작업 규모와 실행 계획**(§2.3). 적지 않으면 `standard`(기존 동작, 실행 계획 모순 검사 없음).
- `review`(선택): **검토 범위** — 영향 분석이 찾았지만 이 계약이 바꾸지 않을 디자인 단위·화면·파일. 영향을 계약이 인지했다는 근거(공백 해소)이고, 최종 묶음에 승인된 '바꾸지 않음'으로 표시됩니다. 바꿀 권한은 아닙니다(바뀌면 계약 밖 변경).
- 범위 구분(P1): **실제 변경 범위**(`ids`·`design.units/screens/files`·`files`·`build.rework`·`tests`) / **영향 분석 범위**(엔진 `impact`) / **검토 범위**(`review`) / **회귀 검증 범위**(`build.regression` + 엔진이 찾은 영향 배치 `regression_scope`) / **정책·요구사항 범위**(`purpose`·`policy`·`ids`·`keep`).
- `risky_ops`: 위험 태그(`security`·`permission`·`data_loss`·`schema_migration`·`external_contract`·`privacy`·`spec_change`). 표기는 자유지만(`risk:data_loss,permission`, `data-loss`, `migration` 등) 엔진은 **정규화한 태그 집합**으로 비교합니다. 재작업 배치가 계획에서 받은 위험 태그가 빠졌으면 `open`이 `risk_warnings`로 알려 주고, 그대로 승인하면 그 배치 시작이 `risk_outside_contract`로 막힙니다. 계약에 없는 위험 경로(`**/migrations/**`, `*.sql` 등) 변경은 `check`가 막습니다.
- `tests.remove`는 **AC 단위**입니다. 같은 파일이라도 폐기 AC가 아닌 테스트 단위 삭제·assert 완화는 계약 밖으로 막습니다.

계약 승인 digest = 계약 sha256 + 기준 digest(승인 기획 해시·디자인 유효 기준·구현 계획 승인) + 영향 digest + 승인 시점 영향 범위(`impact_scope`). 계약을 개정(`amend-contract`)하면 새 revision이 됩니다.

### 2.1 계약 개정 분류(P3)

`amend-contract`는 이전 계약과의 차이를 결정적 규칙으로 나눕니다(문자열 유사도·AI 판단 없음).

| 기술적 개정 → 이전 승인 승계(`technical_carry`) | 실질적 개정 → 사용자 재승인 |
|---|---|
| `build.regression`·`verification`·`keep`·`tests.add`·`review` 항목 추가 | `ids` 변경(새 요구사항·폐기), `purpose`·`policy` 의미 변경(공백 정리 제외) |
| 같은 의미의 ID 표기 정리(대소문자·공백·중복) | `design.units/screens/files`·`files`·`build.rework` 추가(디자인·권한 범위 확대) |
| 같은 위험 태그의 다른 표기, 위험 태그 축소 | 위험 태그 추가(실질적 위험 증가), `db_api` 변경 |
| 권한 목록(`files`·`design.*`·`build.rework`·`tests.remove/modify`) 축소 | `verification`·`build.regression`·`keep`·`tests.add`·`review` 제거(검증 완화·약속 철회), `tests.remove/modify` 추가 |
| 작업 규모 상향·하향(`scale`), `scale_reason`, 실행 계획(`execution` 생략·재사용) 조정 — 검증 기준·회귀·범위는 각 항목 규칙 그대로 |  |
| 디자인 실행 경로 `direct → preview`(같은 의도에 프리뷰 검증 추가), 경로 표기 명시(실제 경로 동일), `preview_resync` 추가, `path_reason` 문구 | 그 밖의 경로 변경(`preview → direct` 등 프리뷰 검증 생략, `→ exploration` 새 디자인 방향, `exploration →` 탐색 생략), `preview_resync` 제거 |

승계 조건: 직전 revision이 사용자 승인된 상태(`executing`·`escalated`)이고, 실질 변경이 없고, 공백이 없고, 계약이 바꾸지 않는 영향 단위가 승인 때보다 넓어지지 않음. 승계 기록은 `contract_approvals[]`에 `kind: technical_carry`, `carried_from`, `changes`로 남고 사용자 문장은 없습니다. 계획 배치 정의를 바꿀 수 있는 범위(`snapshot-plan`)는 사용자 문장으로 승인한 재작업·회귀 배치(`user_scope`)로 고정돼, 승계로 늘어난 회귀 배치가 계획 변경 권한이 되지 않습니다. 실질적으로 바뀐 계약에는 이전 승인을 재사용할 수 없습니다(`approval_reused`).

### 2.2 디자인 실행 경로(변경 유형과 별개)

변경 유형(A–E)은 승인·범위·회귀의 엄격도이고, 디자인 실행 경로는 **디자인을 어디서 만들고 무엇으로 검증할지**입니다. 둘은 따로 판단합니다(Type C·E도 direct 가능).

| 경로 | 적용 | 생략 | 유지·추가되는 검증 |
|---|---|---|---|
| `direct` | 승인된 디자인 시스템(토큰·공통 컴포넌트·UI 패턴)으로 해결되는 변경: 헤더 스타일 통일, 기존 카드 스타일 재사용, 아이콘 교체, 기존 토큰으로 색·여백·글자 조정, 기존 컴포넌트로 화면 구성 개선, 방향이 분명한 기능 추가 | design-preview 수정·빌드·실측, 디자인 탐색·이미지 생성·시안 비교 | 필요한 디자인 문서(SCR·VD) 수정과 정합성, **제품 화면 실측**(이 패키지 기준 `verify --available browser`의 브라우저 E2 — 영향 화면·상태, 뷰포트·접근성·콘솔·핵심 상호작용), 토큰 일치·직접 값 감사·공통 컴포넌트 재사용(Build UI 검증), 계약 범위, 영향 배치 회귀, 승인·해시 무결성 |
| `preview` | 새 화면 구성, 복잡한 상호작용, 구현 전 시각 확인이 필요한 변경 | 없음 | 기존 경로 그대로(프리뷰 검사·빌드·영향 화면 실측) |
| `exploration` | 새 디자인 방향·브랜드 콘셉트·시각 대안 탐색 | 없음 | `/product-design explore`로 탐색 후 preview 경로 그대로 |

**선택**: AI가 사용자 요청·기존 디자인 계약·변경 범위·시각적 불확실성으로 경로를 정해 **최초 계약**에 적습니다(분명하면 따로 묻지 않음). 사용자가 프리뷰·이미지 생성을 원하지 않는다는 의사도 반영합니다. `open`·`amend-contract` 결과의 `design_path`가 결정적 사실로 적합성을 다시 검사합니다:
- `direct_blockers`(있으면 direct 계약은 `gaps.design_path`로 승인 불가): 전역 토큰 변경(`design.units: tokens`), 바꿀 화면(`design.screens`) 없음, 새 화면(02에 없는 SCR·`ids.add`의 SCR), 구현 프로필에 브라우저 검증 단계(`report.format = "pb-ui"`)가 없음, 그 화면을 구현한 배치가 없음.
- 검증할 수 없는 변경을 direct로 강제하지 않습니다. 막히면 `fill_hint`대로 preview(새 방향이면 exploration)로 바꾸거나 막는 사실을 해소합니다.

**Direct 실행**: 계약 승인 → (기획 변경 시) 기획 개정·`snapshot-planning` → `product_design.py change open --package` → **필요한 문서만** 수정(문서 변경이 없어도 됨, design-preview는 고치지 않음) → `change verify`(화면 실측은 `deferred_to_product`) → `change submit` → (계획 변경 시) `snapshot-plan` → 재작업 배치로 제품 코드 직접 구현 → `verify --available browser` → `regression --available browser` → `submit-final` → `approve-final`.

**경로 초과**(`design_path_exceeded`, Direct 진행 중): design-preview 수정, 04·02에 새 공통 컴포넌트·새 화면, 자산 추가·교체. 전역 토큰·테마·계약 밖 화면은 기존 `contract_scope_exceeded`. `check`도 Direct 패키지의 design-preview 변경을 계약 밖으로 잡습니다. 경로만 바꾸면 되는 경우(같은 의도에 프리뷰 확인 추가) `direct → preview` 개정은 승인이 승계되고, 새 토큰·범위 확대는 실질 개정(추가 승인)입니다.

**공식 디자인 기준(시각 기준)**: 화면·상태 단위의 현재 시각 기준을 디자인 패치 체인으로 관리합니다(`product_design.py status`의 `changes.visual_basis`).
- 기본은 승인된 Preview입니다. Direct 패키지가 finalize되면 그 패치(Amendment)에 `design_path`와 `visual_basis`(`{"SCR-003": {"source": "product", "package", "batch", "run_id", "states", "viewports", "ui_evidence"}}`)가 기록되고, 그 화면의 시각 기준은 **승인 디자인 문서 + 검증된 제품 구현**이 됩니다. 패치 digest·체인으로 보호되며 기존 승인 기록·프리뷰 파일은 바꾸거나 지우지 않습니다.
- 바뀌지 않은 화면은 기존 Preview 승인이 그대로 기준입니다.
- 낡은 프리뷰 보호: UI Brief가 그 화면을 `visual_basis: product`(진행 중 Direct 패키지 화면은 `product_pending`)로 표시하고, UI Plan이 그 화면의 프리뷰를 `visual_ref`로 쓰면 `preview_superseded`로 거부합니다. 이후 Preview·Exploration 패키지가 그 화면의 프리뷰를 고치면 `preview_superseded`로 멈추며, 프리뷰를 최신 기준으로 다시 맞춘다는 것을 `design.preview_resync`에 적어야 합니다(기술적 개정). 그 패키지가 finalize되면 시각 기준이 다시 preview로 돌아갑니다(전환 이력은 체인에 남음).

### 2.3 작업 규모(Light·Standard·Full)와 실행 계획

판단 축은 넷이고 서로 독립입니다: **변경 유형**(A–E: 승인·범위·회귀의 엄격도) · **작업 규모**(`scale`: 무엇을 새로 만들고 무엇을 재사용·생략할지) · **디자인 실행 경로**(`design.path`, §2.2) · **위험도**(`risky_ops` 위험 태그와 기존 검증 정책). 별도 워크플로 엔진은 없고, 계약·영향 분석·최종 묶음·계약 개정 분류를 그대로 씁니다.

**AI와 엔진**: AI가 자연어 요청과 프로젝트 상태로 유형·규모·경로·위험·필요/생략 작업·재사용 범위를 판단해 **최초 계약**에 근거(`scale_reason`, `execution`)와 함께 적습니다(분류 선택을 사용자에게 따로 묻지 않음). 엔진은 자연어를 해석하지 않고, 계약의 결정적 사실과 실행 계획의 일관성·실제 작업과의 일치만 검증합니다.

**규모 판단 기준**(AI): 요구사항 명확성, 변경 범위·기능 간 의존성, 사용자 흐름 변경, 디자인 시스템·컴포넌트 재사용 가능성, 신규 화면·상호작용, API·데이터 모델 변경, 권한·정책 변경, 구현·디자인 불확실성, 기존 승인 산출물 재사용 가능성. 화면·파일·배치·코드 줄 수만으로 정하지 않고, Type E나 위험 작업이라는 이유만으로 Full로 올리지 않습니다. 작고 위험한 변경은 Light 그대로 두고 위험 검증을 강화합니다.

| 규모 | 기본 실행 수준(고정 체크리스트 아님) |
|---|---|
| Light | 필요한 부분만 분석, 기존 문서 부분 수정, 기존 승인 산출물·구현 계획 최대 재사용, 새 문서·새 배치 없음, 디자인 탐색·Preview·이미지 기본 생략(Direct 우선), 간략한 계획 개정만, 변경·영향 범위 검증 |
| Standard | 관련 요구사항·영향 분석, 필요한 기획·UX·디자인 문서 수정, 적절한 계획·배치 구성, Direct 또는 Preview, 영향 범위 회귀 |
| Full | 충분한 요구사항 분석, 필요한 설계, 상세 계획·배치, 복잡도·불확실성에 따른 경로 선택, 광범위한 영향 검증. 탐색·Preview·이미지를 자동으로 요구하지 않음 |

**실행 계획**(`open`·`amend-contract` 결과의 `execution_plan`, 계약 문서에 표시): `required`(필수 작업) · `conditional`(조건부: 문서 수정·계획 개정·이미지 — 필요할 때만) · `skipped`(생략과 근거: 요구사항 변경이 없으면 기획, 디자인 변경이 없으면 디자인 산출물 전부, direct면 프리뷰, 탐색 경로가 아니면 탐색, Light면 새 문서·새 배치·탐색·이미지, 계약 `execution.skip`) · `reuse`(재사용 산출물: 승인 기획·디자인, 회귀만 하는 배치, 영향 없는 단계, 계약 `execution.reuse`) · `verification`(필수 검증) · `approval_boundaries`(승인 경계). `product_design.py change plan`의 `route.scale`은 유형별 기본 추천과 Light와 맞지 않는 사실을 보여 줍니다.

**엔진 검증**(규모를 적은 계약만, 기존 안전장치와 중복 없이):
- 계약 공백 `gaps.execution`(승인 불가): Light와 맞지 않는 사실(데이터 모델·API 계약 변경, 전역 토큰, 새 화면, exploration 경로), 안전 하한선 생략 선언, 근거 없는·알 수 없는 생략, 필수 작업 생략(요구사항 변경의 기획 개정, preview·exploration 경로의 프리뷰·탐색), 위험 태그가 있는데 검증 기준(`verification`) 없음.
- `scale_exceeded`(실행 계획 재평가): 생략하기로 한 작업을 실제로 함(Light의 새 문서·새 배치·탐색·이미지, 계약 `execution.skip`). `check`·`snapshot-plan`·최종 묶음에서 막고, 패키지를 멈춤 상태로 바꾸지 않습니다. 규모 상향·생략 철회 개정은 기술적(승인 승계)이므로 작업량 증가만으로 사용자 개입이 생기지 않습니다.
- 최종 묶음 `execution`: 규모·필수·생략(근거)·재사용·실제로 한 작업(`performed`)을 사용자에게 보여 줍니다.

**재평가와 승인 승계**(기존 `technical_carry` 재사용): 규모 상향·하향 자체, 근거 문구, 생략·재사용 조정은 기술적 개정입니다. 하향과 함께 검증 기준을 줄이거나 회귀를 축소하면 그 항목 규칙으로 실질적 개정(재승인)이 되고, 하한선 생략은 공백으로 막힙니다. 요구사항·정책·디자인 의도·권한·위험 범위 확대는 기존 재승인 정책 그대로입니다.

**안전 하한선**(규모와 무관, `execution.skip` 불가): 계약 범위 검사, 승인·해시 무결성, 영향 배치 회귀, 실제 위험에 필요한 검증(권한·데이터 무결성·동시성 등 — 계획 위험 배치 정책·계약 검증 기준), Direct 디자인 변경의 제품 화면 실측, 기존 테스트 보호, finalize 정합성, 사용자 승인 정책. Light는 검증을 약화하는 경로가 아닙니다.

**Direct를 쓸 수 없을 때**: `design_path.direct_unavailable`이 원인(브라우저 검증 단계 없음), 필요한 설정(`[[verify.steps]]` pb-ui 단계·어댑터), 공식 승인 절차(구현 계획 입력이므로 `/product-build` plan-validate → submit plan → 사용자 approve plan — 패키지 시작 전, 승인 상태 우회 없음), 설정 후 가능 여부, 대체 경로(preview, 또는 승인 명세 그대로의 수정이면 Type A)를 안내합니다.

## 3. 영향 분석(P1)

`pc_graph.py`가 기획·디자인·프리뷰·계획·코드를 ID 그래프로 만들고, 바뀐 ID(씨앗)에서 전파합니다.

1. **기획 차이**: 승인본(작업 트리·Git 이력에서 해시로 찾음)과 현재 문서를 ID 블록 단위로 비교합니다. 헤딩 블록(US·AC·FLOW)과 표·목록 행(FR·NFR·C·FLOW 단계). 헤딩 블록은 그 ID 자신의 본문만 비교합니다: `## US-014` 그룹 제목 아래 묶인 `### AC-134` 같은 하위 ID 헤딩 블록은 그 ID로 따로 세고, 상위 그룹의 변경으로 세지 않습니다. 같은 ID가 여러 문서에 있으면(03 스토리 정의 + 05 그룹 제목) 문서별 본문을 모두 비교합니다. 폐기는 ID 취소선(`~~AC-164~~`) 또는 제목·첫 칸의 폐기 표기(`(r14에서 폐기)`)로만 판정합니다. 긴 본문 속 '폐기' 언급은 폐기가 아닙니다. 따로 추적하는 하위 행(FLOW-001 안의 FLOW-001-S1a)은 상위 블록 변경으로 세지 않습니다.
2. **직접 영향**: 씨앗 ID를 적은 디자인 블록(UXD·SCR·CMP·VD)·추적 행·흐름 행·배치.
3. **간접 영향(화면 경유)**: 영향 행·블록이 가리키는 화면(SCR)은 영향 화면이 됩니다. 영향 화면을 가리키는 VD·UXD·CMP 블록, 그 화면의 프리뷰 파일 묶음(manifest 기준 closure), 그 화면을 다루는 배치로 이어집니다.
   예(AC-164): `AC-164 → 05 추적 행 → SCR-112·SCR-226 → VD-084·VD-085 → design-preview/src/screens/SCR-226.tsx·공용 컴포넌트(OrderCard.tsx 등)`.
   화면 블록(SCR-###) 자체가 직접 영향이면 그 화면만 씨앗이 됩니다(블록 안 다른 화면 링크로 연쇄 확대하지 않음).
4. **보수적 확대(`widened`, 이유 기록)**: 여러 화면에 적용되는 VD는 다른 화면을 '검토 화면'(`review_screens`, 한 단계만)으로 넣습니다. 토큰 변경은 토큰을 쓰는 모든 화면, 새 ID는 증명할 수 없으므로 넓게 잡습니다.
5. **코드 언급**: Git 추적 파일과 미추적 파일에서 ID를 단어 단위로 찾습니다. `docs/` 아래 메모·제안 문서(`.md`)는 `doc_mentions`로 참고만 보여 주고 계약 공백으로 세지 않습니다.
6. **폐기 ID의 남은 참조**: 이력 표기(취소선·이력 절)는 `historical_refs`, 그 밖의 유효 참조는 `dangling_refs`. 유효 참조가 남으면 최종 묶음을 만들 수 없습니다.
7. **단계 판정**: 영향 단위가 없는 디자인 단계는 `stages_inherited`(다시 승인할 필요 없음), 있으면 `stages_affected`.

`open`은 영향 중 계약이 덮지 못한 것(`gaps`)이 있으면 승인할 수 없다고 표시합니다(`approvable: false`)와 보완 제안(`fill_hint`)을 줍니다.
- `design_units`·`code_files`: 바꿀 범위(`design.units/screens`·`files`)나 검토 범위(`review`) 어디에도 없는 영향
- `planning_ids`: 실제 기획 차이가 계약 ID를 넘음(요구사항 변경)
- `batches`는 공백이 아닙니다: 계약이 적지 않은 영향 배치는 회귀 검증 범위(`regression_scope`)가 됩니다.

## 4. 실행 중 기준(P2·P3)

- `snapshot-planning`: 기획 front matter revision = 승인 revision + 1, 차이 ID ⊆ 계약 ID여야 합니다. 벗어나면 `escalated`(실질적 변경). 영향 분석만 넓어진 경우(새 디자인 단위·코드 언급)는 멈추지 않고 `impact_expanded`로 기록합니다: 새 단위는 승인 범위가 아니므로 바꿀 수 없고(바꾸면 `contract_scope_exceeded`), 최종 묶음 전에 `review` 근거가 필요합니다. 영향 배치는 회귀 범위로 들어갑니다.
- 스냅샷과 계약 승인이 유효한 동안 `pd_core.read_gate`는 패키지 제안을 **임시 기준**(`package_basis`, `provisional`)으로 보고, 디자인은 outdated가 되지 않습니다. 구현 쪽도 같은 기준을 씁니다(`pb_core.input_baseline`의 `planning.package`).
- 디자인: `product_design.py change open --package`로 연 CR은 계약 디자인 단위·화면과 엔진 영향 범위 안에서만 바꿀 수 있습니다(`contract_scope_exceeded`). 바뀐 줄이 모두 계약이 허용한 하위 ID 행(예: FLOW-005-S7d)이면 상위 블록(FLOW-005) 변경으로 보지 않습니다. 같은 블록의 다른 줄을 고치면 위반입니다. 프리뷰 파일은 허용 화면의 closure 안에서만, 토큰·테마는 `tokens` 계약에서만 바꿀 수 있습니다. 패키지 CR은 개별 승인할 수 없고(`package_cr_final_only`) 최종 통합 승인으로만 반영됩니다.
- 구현: 재작업 배치는 새 실행(run)으로 시작합니다(이전 run 기록 보관). 검증은 패키지 표식과 함께 기록되며, 계약 밖 테스트 변경·위험 작업은 막습니다. 계약이 승인한 AC 테스트 단위 삭제는 다시 묻지 않습니다.
- 패키지가 진행 중이면 `build approve batch`는 `package_pending`으로 막습니다(배치 승인은 finalize가 승계).
- 회귀 검증 범위: 같은 패키지의 디자인 변경은 어떤 배치의 `verify`도 막지 않습니다(`design_change_pending` 예외). 계약 밖 배치는 재작업(`batch-start`)이 막히고 검증만 할 수 있습니다. 공용 CSS·컴포넌트 변경으로 회귀가 넓어져도 계약 개정이 필요 없습니다.
- 위험 배치 시작: 재작업 배치의 `risk:` 사유를 정규화한 태그 ⊆ 계약 `risky_ops` 태그면 시작합니다. '계획에서 사용자 승인 지정'·'프로필 기본값 user'는 위험이 아니며, 승인된 계약이 그 배치를 재작업으로 적은 것이 시작 확인을 대신합니다.
- 미커밋 파일: 패키지 시작 전 사용자 작업(같은 내용)과, 이 패키지가 열린 뒤 다른 배치 실행이 제출한 파일·패키지 제안·제출된 패키지 디자인 변경과 같은 내용의 파일은 재작업 배치 시작 때 다시 묻지 않습니다. 제출 이후 또 바뀐 파일은 기존처럼 확인이 필요합니다.
- 패키지 디자인 변경의 영향 화면(P2): manifest는 바뀐 화면 항목만, 화면 closure 밖 코드(화면 등록표 등)는 바뀐 줄이 모두 한 화면 ID만 적으면 그 화면만, 여러 화면이 쓰는 CSS는 바뀐 선택자의 클래스를 쓰는 화면만 영향으로 봅니다. 근거를 확정할 수 없으면(CSS 변수 정의·요소/`:root` 선택자·at-rule·클래스 사용처 없음) 기존처럼 파일 단위(전체)로 넓게 잡습니다. 토큰·전역 계약 변경은 여전히 전체 영향입니다.
- 패키지 진행 중 새로 만든 프리뷰 파일은 패키지 디자인 변경의 범위입니다(승인 프리뷰 무효로 보지 않음). 제출한 패키지 디자인 변경은 최종 승인 전이면 다시 `verify`·`submit`할 수 있습니다(제출 이력 보관).

### 4.1 통합 회귀(regression)와 검증 시점

- **증분**(기본): `product_build.py check`로 무효화를 반영한 뒤, 이 패키지 기준(`verification.package`)으로 검증됐고 지금도 유효한 배치는 재사용(`reused`)하고 나머지만 실행(`executed`)합니다. 실행 중 다른 배치가 회귀(테스트 실패)로 무효가 되면 그 배치도 이어서 실행합니다. 브라우저 검증이 미뤄진(`browser_pending`) 배치는 이번에 `--available browser`면 다시 실행합니다. `--force`는 전체 재실행입니다.
- **공유**: 같은 회귀 실행 ID(`--share`)로 `runtime.toml [share]` 단계 결과를 배치 간에 공유합니다(조건·무효화: `/product-build` reference/verification.md 7-1). AC·E3·UI 판정·위험 검증은 배치마다 따로입니다.
- **환경 실패**: 배치 verify가 `environment_failed`면 회귀는 `error: environment_failed`로 실패하지만 그 배치의 기존 검증·승인은 그대로입니다.
- **시점**: 작은 변경 직후에는 `check`만, 통합 검증은 검증 요청·커밋/배포 준비·패키지 완료 때. 모든 커밋에 강제하지 않습니다. `gate`의 `deferred`가 미실행·유예 항목(검증되지 않은 배치·`browser_pending`·패키지 회귀 `not_run`/`failed`/`stale`)을 보여 주고, 최종 묶음·finalize·공식 게이트 조건은 그대로입니다.
- **최종 묶음의 유예 검증**: 계약 배치(재작업·회귀)의 필수 브라우저 검증이 `browser_pending`이면 디자인 경로(direct·preview·exploration·미지정)와 관계없이 `submit-final`이 `[browser_pending]`으로 막습니다. 계약 밖 엔진 회귀 배치는 막지 않고 묶음 `batches`에 `browser_pending: true`로 표시합니다. 선택(`optional`) 검증 단계는 유예가 생기지 않습니다.
- **배포 준비 검사**: 실제 배포(배포 스크립트·CI 배포 작업) 직전에는 `gate --deploy`를 실행합니다. 일반 `gate` 조건에 더해 배포 대상 배치(구현을 제출한 배치)의 미검증·`browser_pending`이 있으면 종료 코드 2(`deploy_not_ready`, `blockers`)입니다. 미구현 배치와 선택 검증은 대상이 아닙니다. 일반 `gate`의 동작·종료 코드는 그대로이며, 커밋 검사에는 `gate --deploy`를 쓰지 않습니다(중간 커밋 허용).

## 5. 최종 통합 승인과 finalize(P4)

`submit-final`은 다음을 확인한 뒤 묶음 digest를 만듭니다(디자인 실행 경로를 적은 계약은 추가로 §2.2: direct면 경로 적합성, 시각 기준 전환을 기록할 패키지 디자인 변경, 계약 `design.screens`마다 이 패키지 기준 검증의 브라우저 실측 통과(`direct_product_unverified` — browser_pending·미설정·실패는 통과 아님), preview_resync면 프리뷰 수정·실측 통과): 스냅샷 이후 기획 변경 없음, 범위 밖 변경 없음, 디자인 CR이 제출 상태(화면 실측 포함)이고 제출 이후 디자인 파일이 바뀌지 않음, 영향 단위가 바뀌었거나 바꾸지 않은 근거(계약 `review` 또는 `review` 명령)가 있음, 폐기 ID 유효 참조 없음, 재작업·회귀 배치와 엔진 회귀 범위 배치(`regression_engine`: 영향 배치와 이 패키지 기준으로 다시 검증된 계약 밖 배치)가 패키지 표식으로 검증됨, 회귀 산출물 digest. 영향 단위가 모두 '바꾸지 않음'이면 빈 디자인 변경을 열 필요가 없습니다. `approve-final`은 digest를 다시 계산해 같을 때만 받습니다. 다르면(`changed_since_final_submit`) 제출 이후 변경을 되돌려 같은 묶음으로 다시 승인하거나, `resume --id <ID> --reopen --reason '<사유>'`로 실행 상태로 돌아가(제출 묶음은 `final_history`에 보존, 승인 아님, 검증 결과 유지) 필요한 검증 후 다시 `submit-final`합니다.

finalize 순서(각 단계 완료를 `change.json`에 기록, 다시 실행하면 끝난 단계는 건너뜀):

1. **기획**: `ps_state.py reopen → submit → approve --package CP-###`(adopt 모드는 approve만). `ps_state.py`는 `change.json`이 finalizing이고 기획 해시가 패키지 제안과 같을 때만 받으며, 승인 기록에는 `[CP-### 최종 통합 승인 <시각> · 묶음 <digest 앞 12자>] <사용자 원문>`을 남깁니다.
2. **디자인**: `product_design.py change package-finalize --package` — 영향 단계만 범위 rebase, 승인 패치(Amendment, kind `package`) 추가(경로를 적은 계약은 `design_path`·`visual_basis` 포함), 영향 없는 단계 승인은 그대로.
3. **구현**: `product_build.py package-finalize --package` — 계획 제안이 있으면 계획 reopen·submit·approve, 없으면 **계획 입력 기준 승계**(계획 파일 불변, 입력 변화가 모두 이 패키지로 설명되고 새 기준에서 계획 검증 통과할 때만; 아니면 멈춤). 패키지 기준으로 검증된 배치 승인 승계(`regression_engine` 배치는 기존 승인이 있던 것만).

finalize 직후 기획 승인 revision·디자인 유효 기준(based_on·패치)·계획 승인 입력 기준·배치 검증이 서로 일치해야 하며, 패키지 자체 변경 때문에 outdated·stale이 생기지 않습니다. 기존 미해결 피드백·실제 검증 실패는 그대로 드러납니다.

finalize가 끝나기 전에는 `gate`가 종료 코드 2를 내고, 부분 finalize 상태에서도 공식 빌드·배포·활성화는 막힙니다. 테스트에서는 `PC_SIMULATE_FAIL_AT=planning:reopen|planning:submit|planning:approve|design|build`로 각 지점의 강제 중단을 재현합니다.

## 6. 무결성 규칙 요약

- 계약 승인·최종 승인은 각각 산출물 digest에 결합합니다. 승인 이후 바뀌면 거부합니다.
- 기존 승인 기록·해시는 바꾸지 않고, 새 승인 기록과 Amendment만 덧붙입니다.
- 계약 확장(개정)은 이전 승인을 재사용할 수 없습니다.
- 사용자 승인 문장은 두 번의 원문만 쓰고, 단계별 문장을 만들지 않습니다. state 파일을 직접 조작하는 경로는 없습니다.
- 진행 중 패키지는 하나, 다른 진행 중 변경(M1 CR, 다른 패키지)과 동시에 열 수 없습니다.

## 7. 미커밋 작업 보호와 취소

`open`은 세 가지를 구분합니다: 승인 기준(Git·승인 해시), 패키지 전 작업 트리(열 때의 미커밋 변경 — 스냅샷·백업), 패키지 변경(그 이후).
이름 변경은 옛 경로 삭제 + 새 경로 추가로 봅니다(`git diff --no-renames`, 스테이징된 `old -> new`는 두 경로 모두 기록). 범위 안 이동은 통과하고, 범위 밖 파일을 옮기면 옛 경로가 범위 밖 변경으로 잡힙니다. 이동된 산출물의 승인 근거는 해시 검증을 생략하지 않고 새 검증(배치 재검증·디자인 재제출) 결과에 연결합니다.
`abandon --restore`는 다음만 되돌립니다: 계약 범위 안이면서 패키지가 바꾼 파일 → 열 때 내용(Git 기준 또는 백업). 새로 생긴 파일은 지우지 않고, 범위 밖 파일은 건드리지 않으며(`skipped`), 열 때 미커밋이던 파일은 그 내용 그대로 둡니다(`kept_preexisting_uncommitted`). 복원 대상이 열 때 이후 다른 사람이 바꾼 것으로 보이면 멈춥니다. `git reset --hard`·`git clean`·조건 없는 `git restore`는 쓰지 않습니다.

## 8. 기존 프로젝트 적용(전환)

1. 진행 중인 단계(제출·승인 대기, 진행 중 CR·배치)가 없을 때 `enable`합니다(`transition_problems`가 있으면 거부).
2. 기획을 고치기 **전에** 켭니다. 이미 고쳤다면 `/product-start`로 제출(awaiting_approval)한 뒤 패키지를 `adopt` 모드로 열 수 있습니다(제출본을 받아들임).
3. 디자인 영향이 있는 패키지는 디자인 v2 + 변경 요청 기능이 켜져 있어야 합니다. 아니면 `design_package_unsupported`로 열지 않습니다(기존 재개정 경로 사용).
4. 켜기 전 프로젝트, 켜지 않은 프로젝트는 동작이 바뀌지 않습니다.

## 9. 한계

- 영향 분석은 ID 텍스트 그래프 기반입니다. ID를 적지 않은 코드의 의미적 의존은 찾지 못하므로 화면·배치 단위 회귀(regression)로 보완합니다.
- 화면을 많이 공유하는 결정(VD)·컴포넌트가 많은 제품에서는 검토 범위가 넓게 나옵니다(이유는 `widened`에 남음). 계약 `review`에 한 번에 적어 다룹니다.
- 공용 컴포넌트(TSX) 변경은 파일 단위로 그 컴포넌트를 import하는 모든 화면을 영향으로 봅니다(내보내기 단위로 좁히지 않음). CSS 선택자 축소는 정적 클래스 문자열·`접두사-${…}` 동적 클래스만 인식합니다.
- 동시에 여러 패키지를 병렬로 진행하는 기능(worktree 병합, M3)은 범위 밖입니다. 동시 진행은 감지해 막기만 합니다.
- Direct 제품 화면 실측은 프로젝트 브라우저 어댑터가 낸 `pb-ui-report/v1` 결과를 믿습니다(엔진은 브라우저를 직접 실행하지 않음). 시각적 '정답 이미지'와의 픽셀 비교는 하지 않고, 승인 문서·디자인 시스템 준수는 Build UI 검증(토큰·직접 값·공통 컴포넌트)과 상태 증거로 판정합니다.
- 비패키지 경로(단계 reopen으로 Preview 전체 재승인, Type B 변경 요청)는 `visual_basis`를 바꾸지 않습니다. 시각 기준을 preview로 되돌리는 공식 경로는 `design.preview_resync` 패키지뿐입니다.
- UI 배치의 증거 digest에는 코드 트리가 들어 있어, 다른 배치의 코드가 바뀐 패키지의 회귀 검증은 기존 UI 배치 승인을 무효로 만듭니다(같은 증거가 아님). 계약 `build.regression`에 적은 배치는 최종 승인으로 다시 기록되지만, 계약 밖 엔진 회귀 배치(`regression_engine`)는 이전 승인이 무효면 승계하지 못해 verified로 남습니다(별도 배치 승인). 디자인 실행 경로와 무관한 기존 동작입니다.
- 실제 대규모 프로젝트의 전체 finalize(재작업 배치 구현 포함)는 픽스처에서만 끝까지 검증했습니다. 실제 프로젝트 사본 리허설(엔진 저장소 docs/roadmap/change-package-adoption.md)은 영향 분석·계약 승인·기획 스냅샷·디자인 범위 판정·안전 취소까지 확인했습니다.
