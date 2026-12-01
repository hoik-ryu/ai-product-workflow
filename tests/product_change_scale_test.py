#!/usr/bin/env python3
"""작업 규모(Light · Standard · Full)와 적응형 실행 계획 검증(자체 완결형).

네 판단 축을 따로 둡니다: 변경 유형(A–E) · 작업 규모(scale) · 디자인 실행 경로(design.path) · 위험도(risky_ops 위험 태그).
규모는 기본 실행 수준(무엇을 새로 만들고 무엇을 재사용·생략할지)만 정하고, 안전 하한선(계약 범위·무결성·회귀·위험 검증·Direct 제품 실측·
테스트 보호·finalize·승인 정책)은 규모와 무관합니다. 자연어 해석은 AI가 하고, 엔진은 계약에 적힌 결정적 사실과 실행 계획의 일관성을 검증합니다.

픽스처: 디자인 실행 경로 테스트(product_change_design_path_test)의 픽스처(디자인 v2·프리뷰 승인 + UI 배치 3개 + 브라우저 대역)를 재사용합니다.
정상 시나리오(L*)의 패키지는 사용자 개입 2회(1차 계약·2차 최종)로 끝나야 합니다. 모든 승인 문장은 임시 프로젝트 안의 테스트 시뮬레이션입니다.
pnpm·Chrome이 없으면 픽스처 흐름은 SKIP, 단위 검사(U*)는 항상 실행합니다.

실행: python3 tests/product_change_scale_test.py
"""
from __future__ import annotations

import json
import os
import shutil
import sys
from pathlib import Path

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
ENGINE = HERE.parent
sys.path.insert(0, str(HERE))
for _p in ("skills/product-change/scripts", "skills/product-design/scripts", "skills/product-build/scripts"):
    sys.path.insert(1, str(ENGINE / _p))
import _tmpdirs as TMP  # noqa: E402
import product_change_design_path_test as X  # noqa: E402

P, F = X.P, X.F
pd, pb, pc = X.pd, X.pb, X.pc
results: list[tuple[str, bool, str]] = []
EVIDENCE: dict = {"asks": {}, "plans": {}}


def check(name, cond, detail=None):
    results.append((name, bool(cond), "" if cond else str(detail)[:1200]))
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else f"  -- {str(detail)[:1200]}"))


def skip(name, why):
    results.append((name, True, "SKIP"))
    print(f"SKIP {name}  -- {why}")


def items(plan, key) -> set[str]:
    return {x["item"] for x in plan.get(key) or []}


# ================================================================ 단위 검사(환경 무관)
BASE = {"schema": "change-contract/v1", "purpose": "p", "policy": "", "ids": {"add": [], "modify": [], "remove": []}, "keep": [],
        "design": {"units": [], "screens": ["SCR-003"], "files": [], "path": "direct"}, "build": {"rework": ["B3"], "regression": []},
        "files": ["src/me/**"], "db_api": {"migrations": [], "api": {"add": [], "modify": [], "remove": []}},
        "tests": {"remove": [], "modify": [], "add": []}, "risky_ops": [], "verification": ["SCR-003 제품 실측"], "scale": "light"}


def mk(**kw) -> dict:
    c = json.loads(json.dumps(BASE))
    for k, v in kw.items():
        cur = c
        ks = k.split("__")
        for x in ks[:-1]:
            cur = cur[x]
        if v is None:
            cur.pop(ks[-1], None)
        else:
            cur[ks[-1]] = v
    return c


def units(root: Path) -> None:
    import product_change as PC
    imp = {"stages_affected": ["ux_spec"], "screens": ["SCR-003"], "design_units": [], "batches": [], "stages_inherited": ["design_direction"]}
    cls = PC.classify_amendment
    up = cls(mk(scale="light"), mk(scale="full"))
    down = cls(mk(scale="full"), mk(scale="light"))
    check("U1 규모 상향·하향 자체는 기술적 개정(실행 수준만 바뀜 — 승인 승계)", not up["substantive"] and not down["substantive"]
          and any("상향" in x for x in up["technical"]) and any("하향" in x for x in down["technical"]), (up, down))
    weak = cls(mk(scale="full"), mk(scale="light", verification=[]))
    check("U2 규모 하향으로 검증 기준을 줄이면 실질적 개정(하향이 검증 약화를 숨기지 못함)", bool(weak["substantive"]), weak)
    ex = cls(mk(), mk(execution={"skip": [{"item": "build_plan", "reason": "배치 정의 불변"}], "reuse": ["B3 UI Plan"]}))
    check("U3 실행 계획(생략·재사용) 조정·규모 근거 문구는 기술적, 기존 계약(scale 없음) → standard 명시는 기술적",
          not ex["substantive"] and not cls(mk(scale=None), mk(scale="standard"))["substantive"]
          and not cls(mk(), mk(scale_reason="근거 보강"))["substantive"], ex)
    a = PC.scale_assessment(None, mk(design__screens=["SCR-001", "SCR-002", "SCR-003"], risky_ops=["data_loss"],
                                    ids={"add": ["AC-009"], "modify": [], "remove": []}), imp)
    check("U4 화면 수·위험 태그·Type E(요구사항 추가)만으로는 Light를 막지 않음(수량 기반 판단 아님)", a["light_eligible"] and a["recommended"] == "light", a)
    b = PC.scale_assessment(None, mk(db_api={"migrations": ["m/0002.sql"], "api": {}}, design__units=["tokens"]), imp)
    check("U5 Light와 맞지 않는 사실: 데이터 모델·API 계약 변경, 전역 토큰, exploration 경로", not b["light_eligible"] and len(b["light_blockers"]) == 2
          and not PC.scale_assessment(None, mk(design__path="exploration"), imp)["light_eligible"], b)
    g = PC.execution_gaps(None, mk(execution={"skip": [{"item": "regression", "reason": "작아서"}, {"item": "preview", "reason": ""},
                                                       {"item": "whatever", "reason": "x"}]}), imp)
    check("U6 안전 하한선(regression) 생략·근거 없는 생략·알 수 없는 항목은 계약 공백", len(g) == 3 and any("안전 하한선" in x for x in g), g)
    g2 = PC.execution_gaps(None, mk(design__path="preview", execution={"skip": [{"item": "preview", "reason": "생략"}]}), imp)
    g3 = PC.execution_gaps(None, mk(ids={"add": [], "modify": ["AC-001"], "remove": []}, execution={"skip": [{"item": "planning_docs", "reason": "x"}]}), imp)
    check("U7 필수 작업(경로 preview의 프리뷰, 요구사항 변경의 기획 개정)은 생략 불가", g2 and g3, (g2, g3))
    g4 = PC.execution_gaps(None, mk(risky_ops=["data_loss"], verification=[]), imp)
    check("U8 위험 태그가 있으면 규모와 무관하게 계약 검증 기준 필요(Light도 위험 검증 강화)", any("위험 태그" in x for x in g4), g4)
    check("U9 scale 없는 기존 계약: 실행 계획 모순 검사 없음(기존 결과 형식 그대로)", PC.execution_gaps(None, mk(scale=None, risky_ops=["data_loss"], verification=[]), imp) == [])
    pl = PC.execution_plan(None, mk(), imp)
    check("U10 Light Direct 실행 계획: 기획·프리뷰·탐색·이미지·새 문서·새 배치 생략(근거), 디자인 변경·재작업 필수, 계획 개정은 조건부, "
          "제품 실측·회귀 등 안전 하한선은 필수 검증",
          {"planning_docs", "preview", "exploration", "images", "new_documents", "new_batches"} <= items(pl, "skipped")
          and {"design_change", "rework"} <= items(pl, "required") and "build_plan" in items(pl, "conditional")
          and {"product_screen_verification", "regression", "scope_check"} <= items(pl, "verification")
          and all(x.get("reason") for x in pl["skipped"]), pl)
    be = PC.execution_plan(None, mk(design={"units": [], "screens": [], "files": []}, scale="standard"), {"stages_affected": [], "screens": [], "design_units": []})
    check("U11 디자인 변경 없는 백엔드: 디자인 산출물(문서·프리뷰·탐색·이미지)은 생략(근거: 디자인 변경 없음), 경로 없음",
          {"design_docs", "preview", "exploration", "images"} <= items(be, "skipped") and "design_change" not in items(be, "required") and be["design_path"] is None, be)
    full = PC.execution_plan(None, mk(scale="full"), imp)
    check("U12 Full이어도 direct면 프리뷰·탐색을 요구하지 않음(규모가 산출물을 강제하지 않음)", {"preview", "exploration"} <= items(full, "skipped")
          and "preview" not in items(full, "required"), full)
    import pd_change as CH
    check("U13 change plan 규모 추천: A·B·C(시스템 안) → light, D(토큰) → standard, E → standard 기본(AI가 판단으로 조정)",
          CH.recommend_scale("A", {})["recommended"] == "light" and CH.recommend_scale("C", {})["recommended"] == "light"
          and CH.recommend_scale("D", {"tokens": ["x"]})["recommended"] == "standard" and CH.recommend_scale("E", {})["recommended"] == "standard")


# ================================================================ 시나리오
def l1_bugfix(d, root):
    req = root / "l1-req.json"
    req.write_text(json.dumps({"schema": "design-change-request/v1", "items": [{"id": "R1", "summary": "마이페이지 로그아웃 버튼이 동작하지 않음(구현 오류)",
                                                                                 "facts": [{"kind": "defect", "screen": "SCR-003"}]}]}, ensure_ascii=False))
    code, out = pd(d, "change", "plan", "--request", req)
    r = out.get("route") or {}
    check("L1 단순 구현 오류: Type A·Light 추천, /product-build 회귀만(승인 산출물 불변·디자인 산출물·변경 패키지 불필요, 사용자 승인 없음)",
          code == 0 and out["type"]["minimum"] == "A" and r.get("owner") == "/product-build" and r.get("scale", {}).get("recommended") == "light"
          and out["required"]["approvals"] == [], out)


def l2_light_icon(d, root):
    """Type C Light Direct: 카드 여백·아이콘(문서 변경 없음)."""
    asks = P.Asks()
    pid, op = X.open_pkg(d, root, "l2", "마이페이지 카드 여백·로그아웃 아이콘을 기존 토큰·아이콘으로 정리", scale="light",
                         scale_reason="요구가 분명하고 기존 카드·버튼·간격 토큰만 사용, 흐름·데이터 불변",
                         design={"units": [], "screens": ["SCR-003"], "files": [], "path": "direct"},
                         build={"rework": ["B3"], "regression": []}, files=["src/me/**"], verification=["SCR-003 제품 화면 실측"])
    pl = op["execution_plan"]
    md = (d / f"docs/changes/{pid}.md").read_text()
    check("L2a Light 계약: 실행 계획(필수·조건부·생략 근거·재사용·필수 검증·승인 경계)이 계약 결과와 문서에 반영", op["approvable"]
          and {"planning_docs", "preview", "new_documents", "new_batches"} <= items(pl, "skipped") and pl["approval_boundaries"]
          and "작업 규모: light" in md and "규모 판단 근거" in md, (op.get("gaps"), pl))
    X.approve_contract(d, pid, asks)
    X.design_cr(d, pid, {})
    code, vb = X.rework(d, "B3", {"src/me/page.py": X.ME_ICON})
    assert code == 0, vb
    code, out, sf = X.finish(d, pid, asks)
    ok_, why = X.post_ok(d)
    ex = sf["show_user"].get("execution") or {}
    check("L2b Light 카드·아이콘 변경: 기획·프리뷰·새 문서·계획 개정 없이 제품 코드만, 사용자 승인 2회로 finalize(최종 묶음에 실행 결과 표시)",
          code == 0 and out["status"] == "approved" and set(ex.get("performed") or {}) <= {"design_docs"} and asks.n == 2 and ok_
          and sorted(sf["show_user"]["changed_artifacts"]) == [f"docs/changes/{pid}.json", f"docs/changes/{pid}.md", "src/me/page.py"],
          (out, ex, sf["show_user"]["changed_artifacts"], why))
    EVIDENCE["asks"]["L2"] = asks.n
    EVIDENCE["plans"]["light_direct"] = {"skipped": sorted(items(pl, "skipped")), "required": sorted(items(pl, "required")),
                                         "artifacts": sf["show_user"]["changed_artifacts"]}
    P.BCcommit(d, f"{pid} (user)")


def l3_single_screen(d, root):
    """기존 디자인 시스템 기반 단일 화면 개선(Light, 문서 부분 수정 + 제품 반영)."""
    asks = P.Asks()
    pid, op = X.open_pkg(d, root, "l3", "마이페이지 헤더를 공통 헤더 패턴으로 통일", scale="light", scale_reason="기존 헤더 패턴 재사용, 화면 하나",
                         design={"units": [], "screens": ["SCR-003"], "files": [], "path": "direct"},
                         build={"rework": ["B3"], "regression": []}, files=["src/me/**"], verification=["SCR-003 제품 화면 실측"])
    X.approve_contract(d, pid, asks)
    X.design_cr(d, pid, {"docs/design/02-screens.md": lambda t: X.insert_in_block(t, X.S03, "- 헤더: 공통 페이지 헤더 패턴")})
    code, vb = X.rework(d, "B3", {"src/me/page.py": X.ME_ICON.replace("page-header", "page-header sticky")})
    assert code == 0, vb
    code, out, sf = X.finish(d, pid, asks)
    ok_, why = X.post_ok(d)
    ex = sf["show_user"].get("execution") or {}
    check("L3 단일 화면 개선(Light): 기존 문서 부분 수정(02 한 줄)만, 새 문서·프리뷰·기획 개정 없음, 승인 2회",
          code == 0 and set(ex.get("performed") or {}) == {"design_docs"} and asks.n == 2 and ok_, (out, ex, why))
    EVIDENCE["asks"]["L3"] = asks.n
    P.BCcommit(d, f"{pid} (user)")


def l4_feature(d, root):
    """기존 API·UI 패턴을 쓰는 기능 추가(Type E, Standard, Direct)."""
    asks = P.Asks()
    rev = X.planning_rev(d) + 1
    pid, op = X.open_pkg(d, root, "l4", "마이페이지에 최근 활동 요약(AC-005) — 기존 조회 API·카드 패턴", policy="회원은 마이페이지에서 최근 활동 요약을 본다",
                         scale="standard", scale_reason="요구사항 하나 추가, 기존 API·카드·버튼 재사용, 흐름 불변",
                         ids={"add": ["AC-005"], "modify": [], "remove": []},
                         design={"units": [], "screens": ["SCR-003"], "files": ["docs/design/05-design-traceability.md"], "path": "direct"},
                         build={"rework": ["B3"], "regression": []}, files=["src/me/**", "tests/test_me.py"],
                         tests={"remove": [], "modify": [], "add": [{"ac": "AC-005", "paths": ["tests/test_me.py"]}]},
                         verification=["AC-005 테스트", "SCR-003 제품 화면 실측"], execution={"skip": [], "reuse": ["기존 조회 API(변경 없음)"]})
    pl = op["execution_plan"]
    check("L4a Type E Standard: 기획 개정·디자인 변경·재작업 필수, 프리뷰·탐색 생략(Direct), Full을 강제하지 않음",
          op["approvable"] and {"planning_docs", "design_change", "rework"} <= items(pl, "required") and "preview" in items(pl, "skipped"), pl)
    X.approve_contract(d, pid, asks)
    X.bump_planning(d, rev, edit05=lambda t: t + "### AC-005: 마이페이지에 최근 활동 요약을 보여 준다\n- **추적 대상**: US-003\n")
    P.ok(pc, d, "snapshot-planning", "--id", pid)
    X.design_cr(d, pid, {"docs/design/02-screens.md": lambda t: X.insert_in_block(t, X.S03, "- 정보: 최근 활동 요약(기존 카드)"),
                         "docs/design/05-design-traceability.md": lambda t: t.replace("| AC-004 |", "| AC-005 | SCR-003-ST1 | 최근 활동 요약 |\n| AC-004 |", 1)})
    plan = json.loads((d / "docs/build/implementation-plan.json").read_text())
    plan["scope"]["include"] = sorted(set(plan["scope"].get("include") or []) | {"US-003"})
    b3 = next(b for b in plan["batches"] if b["id"] == "B3")
    b3.update(acs=["AC-005"], test_plan=[{"ac": "AC-005", "kind": "unit"}])
    b3["tasks"][0]["refs"] = ["SCR-003", "AC-005"]
    (d / "docs/build/implementation-plan.json").write_text(json.dumps(plan, ensure_ascii=False, indent=2) + "\n")
    P.ok(pc, d, "snapshot-plan", "--id", pid)
    page = (d / "src/me/page.py").read_text().replace("+ button(", "+ '<section class=card>최근 활동 3건</section>' + button(")
    code, vb = X.rework(d, "B3", {"src/me/page.py": page, "tests/test_me.py": X.T_ME_SUMMARY})
    assert code == 0, vb
    code, out, sf = X.finish(d, pid, asks)
    ok_, why = X.post_ok(d)
    ex = sf["show_user"].get("execution") or {}
    check("L4b 기능 추가(Standard): 기획·디자인 문서 부분 개정·계획 개정(기존 배치)·구현 → 새 문서·새 배치·프리뷰 없이 승인 2회로 finalize",
          code == 0 and out["status"] == "approved" and not ex.get("performed", {}).get("new_documents") and not ex.get("performed", {}).get("preview")
          and not ex.get("performed", {}).get("new_batches") and asks.n == 2 and ok_, (out, ex, why))
    EVIDENCE["asks"]["L4"] = asks.n
    P.BCcommit(d, f"{pid} (user)")


def l5_light_risky(d, root):
    """Light이지만 데이터 손실 위험: 규모는 Light 그대로, 위험 검증은 필수로 강화."""
    pid, op = X.open_pkg(d, root, "l5", "마이페이지 오래된 알림 기록 정리(기존 화면·API)", scale="light", scale_reason="화면·흐름 불변, 정리 규칙 하나",
                         build={"rework": ["B3"], "regression": []}, files=["src/me/**"], risky_ops=["data_loss"],
                         verification=["정리 대상(90일 초과)만 지워지고 나머지 기록 보존 확인", "B3 회귀"])
    pl = op["execution_plan"]
    check("L5a Light + 데이터 손실 위험: 규모는 Light 유지(위험은 막는 사실 아님), 필수 검증에 위험 검증 추가, 승인 가능",
          op["approvable"] and op["scale"]["light_eligible"] and pl["scale"] == "light" and "risk_verification" in items(pl, "verification")
          and pl["risk_tags"] == ["data_loss"], (op.get("gaps"), pl))
    P.ok(pc, d, "abandon", "--id", pid, "--reason", "시나리오 확인 종료")
    code, op2 = pc(d, "open", "--contract", X.contract(root, "l5b", "알림 기록 정리", scale="light", build={"rework": ["B3"], "regression": []},
                                                      files=["src/me/**"], risky_ops=["data_loss"], verification=[]))
    check("L5b 같은 Light 위험 변경에 검증 기준이 없으면 승인 불가(위험 검증은 규모로 줄일 수 없음)",
          code == 0 and not op2["approvable"] and any("위험 태그" in x for x in op2["gaps"].get("execution", [])), op2)
    P.ok(pc, d, "abandon", "--id", op2["id"], "--reason", "시나리오 확인 종료")


def l6_shared(d, root):
    """여러 화면에 영향을 주는 공용 컴포넌트 변경(Standard, Direct): 회귀 범위는 재사용·회귀만, 두 화면 제품 실측."""
    asks = P.Asks()
    pid, op = X.open_pkg(d, root, "l6", "공통 버튼(CMP-001) 모서리 통일", scale="standard", scale_reason="공용 컴포넌트 하나, 두 화면 영향",
                         design={"units": [], "screens": ["SCR-001", "SCR-003"], "files": [], "path": "direct"},
                         build={"rework": ["B1"], "regression": ["B3"]}, files=["src/common/**"], verification=["SCR-001·SCR-003 제품 실측", "B3 회귀"])
    pl = op["execution_plan"]
    check("L6a 공용 컴포넌트: 영향 배치 B3는 재작업 없이 회귀(재사용 범위에 표시), 두 화면 제품 실측이 필수 검증",
          any("B3" in r for r in pl["reuse"]) and "product_screen_verification" in items(pl, "verification"), pl)
    X.approve_contract(d, pid, asks)
    X.design_cr(d, pid, {})
    code, vb = X.rework(d, "B1", {"src/common/button.py": X.BUTTON2.replace("radius-md", "radius-lg")})
    assert code == 0, vb
    code, out, sf = X.finish(d, pid, asks)
    ok_, why = X.post_ok(d)
    vbs = X.vbasis(d)
    check("L6b 공용 컴포넌트 Standard Direct: 두 화면 시각 기준 product, 승인 2회, 완료 후 정상",
          code == 0 and vbs.get("SCR-001", {}).get("package") == pid and vbs.get("SCR-003", {}).get("package") == pid and asks.n == 2 and ok_,
          (out, vbs, why))
    EVIDENCE["asks"]["L6"] = asks.n
    P.BCcommit(d, f"{pid} (user)")


def l7_large(d, root):
    """대규모 기능·데이터 모델 변경: Light로는 승인 불가(막는 사실), Full은 가능 — Full이어도 프리뷰는 경로 판단대로."""
    big = dict(ids={"add": ["AC-009"], "modify": [], "remove": []}, design={"units": [], "screens": ["SCR-003"], "files": [], "path": "direct"},
               build={"rework": ["B3"], "regression": ["B1", "B2"]}, files=["src/me/**", "backend/**"],
               db_api={"migrations": ["backend/migrations/0002_activity.sql"], "api": {"add": ["GET /api/me/activity"], "modify": [], "remove": []}},
               risky_ops=["schema_migration"], verification=["마이그레이션 전후 데이터 보존", "API 계약 테스트", "SCR-003 제품 실측"])
    code, o1 = pc(d, "open", "--contract", X.contract(root, "l7a", "활동 기록 기능(데이터 모델·API 추가)", scale="light", **big))
    check("L7a 데이터 모델·API 변경을 Light로 계약 → 승인 불가(gaps.execution, 보강 안내 standard)",
          code == 0 and not o1["approvable"] and any("데이터 모델" in x for x in o1["gaps"].get("execution", [])) and o1["fill_hint"].get("scale") == "standard", o1)
    P.ok(pc, d, "abandon", "--id", o1["id"], "--reason", "시나리오 확인 종료")
    code, o2 = pc(d, "open", "--contract", X.contract(root, "l7b", "활동 기록 기능(데이터 모델·API 추가)", scale="full",
                                                     scale_reason="새 데이터 모델·API·요구사항, 의존 배치 여럿", **big))
    pl = o2.get("execution_plan") or {}
    check("L7b Full: 실행 계획 모순 없음, 기획 개정·디자인 변경·재작업 필수, 위험(schema_migration) 검증 필수, direct라 프리뷰·탐색은 요구하지 않음",
          code == 0 and "execution" not in o2["gaps"] and {"planning_docs", "design_change", "rework"} <= items(pl, "required")
          and "risk_verification" in items(pl, "verification") and {"preview", "exploration"} <= items(pl, "skipped"), o2)
    EVIDENCE["plans"]["full_direct"] = {"required": sorted(items(pl, "required")), "skipped": sorted(items(pl, "skipped"))}
    P.ok(pc, d, "abandon", "--id", o2["id"], "--reason", "시나리오 확인 종료")


T_ROUND2 = X.BC.T_ROUND


def l8_backend(d, root):
    """디자인 변경 없는 백엔드 작업(Light): 디자인 산출물을 요구하지 않음."""
    asks = P.Asks()
    pid, op = X.open_pkg(d, root, "l8", "대진 생성 정렬 규칙 내부 정리(동작 불변)", scale="light", scale_reason="내부 구현 정리, 화면·API·데이터 불변",
                         build={"rework": ["B2"], "regression": []}, files=["src/round/**"], verification=["AC-003·AC-004 테스트", "B2 회귀"])
    pl = op["execution_plan"]
    check("L8a 백엔드 작업: 디자인 산출물·경로 없음(생략 근거: 디자인 변경 없음), 기획 재사용", pl["design_path"] is None
          and {"design_docs", "preview", "exploration", "images", "planning_docs"} <= items(pl, "skipped") and "design_change" not in items(pl, "required"), pl)
    X.approve_contract(d, pid, asks)
    code, vb = X.rework(d, "B2", {"src/round/round.py": X.BC.ROUND.replace("return sorted(players)", "return sorted(players, key=str)")})
    assert code == 0, vb
    code, out, sf = X.finish(d, pid, asks)
    ok_, why = X.post_ok(d)
    check("L8b 백엔드 Light: 디자인 변경 요청 없이 구현·회귀만, 승인 2회로 finalize", code == 0 and sf["show_user"]["design"].get("cr") is None
          and asks.n == 2 and ok_, (out, why))
    EVIDENCE["asks"]["L8"] = asks.n
    P.BCcommit(d, f"{pid} (user)")


NOTE_DOC = "docs/design/08-mypage-notes.md"


def l10_scale_up(d, root):
    """작업 중 규모 상향: Light 진행 중 새 문서가 필요해짐 → scale_exceeded(멈춤 상태 아님) → 규모 상향 개정(기술적 — 승인 승계) → 완료."""
    asks = P.Asks()
    kw = dict(design={"units": [], "screens": ["SCR-003"], "files": [], "path": "direct"}, build={"rework": ["B3"], "regression": []},
              files=["src/me/**"], verification=["SCR-003 제품 화면 실측"])
    pid, op = X.open_pkg(d, root, "l10", "마이페이지 정보 묶음 정리", scale="light", scale_reason="기존 카드 재사용", **kw)
    X.approve_contract(d, pid, asks)
    cid = P.ok(pd, d, "change", "open", "--package", pid)["id"]
    (d / NOTE_DOC).write_text("# 마이페이지 정보 묶음 메모\n\n- 정리 기준과 순서를 따로 기록합니다.\n")
    code, ck = pc(d, "check", "--id", pid)
    st1 = X.cstate(d)["packages"][pid]["status"]
    check("L10a Light에서 새 문서 생성 → scale_exceeded(실행 계획 재평가), 패키지는 실행 상태 유지(사용자 개입 강제 아님)",
          code == 2 and ck.get("error") == "scale_exceeded" and st1 == "executing", (ck, st1))
    rv = X.cstate(d)["packages"][pid]["contract"]["scope"].get("review") or []
    code, am = pc(d, "amend-contract", "--id", pid, "--contract", X.contract(root, "l10-r2", "마이페이지 정보 묶음 정리", scale="standard",
                                                                              scale_reason="정리 기준 문서가 필요해 Standard로 상향", review=rv, **kw),
                  "--reason", "작업 중 규모 재평가")
    check("L10b 규모 상향(실질 변경 없음) → 기술적 개정, 이전 계약 승인 승계(사용자 재승인 없음), check 통과",
          code == 0 and am.get("approval_carried") is True and pc(d, "check", "--id", pid)[0] == 0, am)
    code, v = pd(d, "change", "verify", "--id", cid)
    assert code == 0, v
    P.ok(pd, d, "change", "submit", "--id", cid)
    code, vb = X.rework(d, "B3", {"src/me/page.py": (d / "src/me/page.py").read_text().replace("sticky", "sticky compact")})
    assert code == 0, vb
    code, out, sf = X.finish(d, pid, asks)
    ok_, why = X.post_ok(d)
    check("L10c 규모 상향 패키지: 승인 2회로 finalize(계약 revision 2, 승인 기록 technical_carry)", code == 0 and asks.n == 2 and ok_
          and X.cstate(d)["packages"][pid]["contract_approvals"][-1].get("kind") == "technical_carry", (out, why))
    EVIDENCE["asks"]["L10"] = asks.n
    P.BCcommit(d, f"{pid} (user)")


def l11_scale_down(d, root):
    """규모 하향: 검증 조건이 그대로면 승계, 필수 검증을 약화하면 재승인, Light와 맞지 않으면 승인 불가."""
    asks = P.Asks()
    kw = dict(design={"units": [], "screens": ["SCR-003"], "files": [], "path": "direct"}, build={"rework": ["B3"], "regression": []}, files=["src/me/**"])
    pid, op = X.open_pkg(d, root, "l11", "마이페이지 문구 간격 정리", scale="full", scale_reason="처음엔 범위가 불명확", verification=["SCR-003 제품 실측", "B3 회귀"], **kw)
    X.approve_contract(d, pid, asks)
    rv = X.cstate(d)["packages"][pid]["contract"]["scope"].get("review") or []
    code, a1 = pc(d, "amend-contract", "--id", pid, "--contract", X.contract(root, "l11-down", "마이페이지 문구 간격 정리", scale="light",
                                                                              scale_reason="분석 결과 기존 패턴 안", review=rv,
                                                                              verification=["SCR-003 제품 실측", "B3 회귀"], **kw))
    check("L11a 규모 하향(full → light)이지만 검증 조건 그대로 → 기술적 개정(승인 승계)", code == 0 and a1.get("approval_carried") is True, a1)
    code, a2 = pc(d, "amend-contract", "--id", pid, "--contract", X.contract(root, "l11-weak", "마이페이지 문구 간격 정리", scale="light", review=rv,
                                                                              verification=["SCR-003 제품 실측"], **kw))
    check("L11b 규모 하향과 함께 검증 기준을 줄이면 실질적 개정 — 승인 승계 거부(재승인 필요)",
          code == 0 and a2.get("approval_carried") is False and a2["status"] == "awaiting_contract_approval", a2)
    code, a3 = pc(d, "amend-contract", "--id", pid, "--contract", X.contract(root, "l11-floor", "마이페이지 문구 간격 정리", scale="light", review=rv,
                                                                              verification=["SCR-003 제품 실측", "B3 회귀"],
                                                                              execution={"skip": [{"item": "regression", "reason": "Light라 생략"}]}, **kw))
    check("L11c Light라는 이유로 안전 하한선(회귀) 생략 선언 → 승인 불가(gaps.execution)", code == 0 and not a3.get("approvable")
          and any("안전 하한선" in x for x in (a3.get("gaps") or {}).get("execution", [])), a3)
    P.ok(pc, d, "abandon", "--id", pid, "--reason", "시나리오 확인 종료")


def l9_full_no_preview(d, root):
    """Full이지만 Preview·이미지가 불필요한 작업: 계약 승인 가능, 프리뷰·이미지를 요구하지 않음."""
    code, o = pc(d, "open", "--contract", X.contract(root, "l9", "마이페이지 정보 구조 전면 정리(기존 컴포넌트만)", scale="full",
                                                    scale_reason="여러 정보 묶음 재배치·불확실성 큼, 단 시각 요소는 기존 시스템",
                                                    design={"units": [], "screens": ["SCR-003"], "files": [], "path": "direct"},
                                                    build={"rework": ["B3"], "regression": []}, files=["src/me/**"], verification=["SCR-003 제품 실측"]))
    pl = o.get("execution_plan") or {}
    check("L9 Full + Direct: 승인 가능, 프리뷰·탐색 생략, 이미지는 조건부(필요할 때만) — Full이 산출물을 강제하지 않음",
          code == 0 and o["approvable"] and {"preview", "exploration"} <= items(pl, "skipped") and "images" in items(pl, "conditional"), o)
    P.ok(pc, d, "abandon", "--id", o["id"], "--reason", "시나리오 확인 종료")


def l12_legacy(d, root):
    """기존 계약 하위 호환: scale 없음 → standard, 실행 계획은 표시만(모순 검사·묶음 형식 불변)."""
    code, o = pc(d, "open", "--contract", X.contract(root, "l12", "기존 계약(규모 미기재)", design={"units": [], "screens": ["SCR-003"], "files": []},
                                                    build={"rework": [], "regression": ["B3"]}, files=[], risky_ops=["data_loss"], verification=[]))
    check("L12 scale 없는 기존 계약: 규모 standard로 취급, 실행 계획 모순 검사 없음(gaps 형식 그대로 — execution 키 없음)",
          code == 0 and o["scale"]["effective"] == "standard" and o["scale"]["declared"] is None and "execution" not in o["gaps"], o)
    P.ok(pc, d, "abandon", "--id", o["id"], "--reason", "시나리오 확인 종료")


def l13_direct_guide(root):
    """브라우저 검증 단계가 없는 프로젝트의 Direct 안내(원인·설정·공식 승인 절차·설정 후 가능 여부·대체 경로)."""
    import product_change as PC
    p = root / "no-browser"
    (p / "docs/design").mkdir(parents=True)
    (p / "docs/build").mkdir(parents=True)
    (p / "docs/design/02-screens.md").write_text("## SCR-003: 마이페이지\n")
    (p / "docs/build/implementation-plan.json").write_text(json.dumps({"batches": [{"id": "B3", "screens": ["SCR-003"]}]}))
    a = PC.design_path_assessment(p, mk(), {"stages_affected": ["ux_spec"], "screens": ["SCR-003"], "design_units": []})
    g = a.get("direct_unavailable") or {}
    check("L13 Direct 사용 불가 안내: 원인·필요한 설정·공식 승인 절차(계획 재승인)·설정 후 가능 여부·대체 경로",
          not a["direct_eligible"] and all(g.get(k) for k in ("cause", "required_change", "approval", "after_setup", "fallback"))
          and "approve plan" in g["approval"], a)


def main() -> int:
    root = TMP.mkdtemp("product-change-scale-")
    units(root)
    l13_direct_guide(root)
    if shutil.which("pnpm") is None or not any(Path(x).exists() for x in ("/Applications/Google Chrome.app", "/usr/bin/google-chrome", "/usr/bin/chromium")):
        skip("작업 규모 픽스처 흐름", "pnpm 또는 Chrome이 없어 픽스처를 만들 수 없습니다")
        return 0
    d, ok = X.setup(root)
    if not ok:
        skip("작업 규모 픽스처 흐름", "프리뷰 빌드 실패(환경)")
        return 0
    P.ok(pc, d, "enable", "--confirm", "--note", "변경 패키지 기능을 켭니다(시뮬레이션)")
    P.BCcommit(d, "enable change packages (user)")
    l1_bugfix(d, root)
    l2_light_icon(d, root)
    l3_single_screen(d, root)
    l5_light_risky(d, root)
    l7_large(d, root)
    l9_full_no_preview(d, root)
    l12_legacy(d, root)
    l11_scale_down(d, root)
    l10_scale_up(d, root)
    l6_shared(d, root)
    l8_backend(d, root)
    l4_feature(d, root)
    out = os.environ.get("PW_SCALE_EVIDENCE")
    if out:
        Path(out).write_text(json.dumps(EVIDENCE, ensure_ascii=False, indent=2))
    print("EVIDENCE", json.dumps(EVIDENCE, ensure_ascii=False))
    bad = [r for r in results if not r[1]]
    print(f"\n{len(results) - len(bad)}/{len(results)} passed")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(TMP.run(main))
