#!/usr/bin/env python3
"""/product-change 실사용 안정화(P1–P6) 검증: 사용자 승인 2회 목표와 기존 안전장치 유지(자체 완결형).

배경: 실제 제품(CP-002)에서 계약 승인 4회 + 배치 시작 확인 1회 + 최종 승인 1회 + 계획 재승인 1회가 필요했습니다.
원인(엔진 판정): ① 05 문서의 `## US` 그룹 제목 아래 AC 변경을 US 변경으로 셈 ② 공용 프리뷰 파일(화면 등록표·manifest·공용 CSS) 변경 = 전체 화면
→ 계약 밖 회귀 배치 검증 차단 ③ 위험 사유를 문자열 그대로 비교 ④ 같은 패키지 배치가 만든 미커밋 파일에 확인 요구
⑤ 계획 변경이 없는 패키지의 finalize가 계획 입력 기준을 승계하지 않아 outdated.

정상 시나리오(N*)는 모두 사용자 개입 2회(1차 계약·2차 최종)로 끝나야 합니다. 차단 시나리오(X*)는 기존 안전장치가 그대로 동작해야 합니다.
사용자 개입(Asks)은 엔진이 사용자 문장을 요구한 지점만 셉니다. 모든 승인 문장은 임시 프로젝트 안의 테스트 시뮬레이션입니다.
pnpm·Chrome이 없으면 픽스처 흐름은 SKIP(run_all이 INCOMPLETE로 표시), 단위 검사(U*)는 항상 실행합니다.

실행: python3 tests/product_change_stabilization_test.py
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
import change_fixture as F  # noqa: E402
import change_package_fixture as P  # noqa: E402
import product_design_test as T  # noqa: E402

results: list[tuple[str, bool, str]] = []
pd, pb, pc = F.pd, F.pb, P.pc
EVIDENCE: dict = {"asks": {}}


def check(name, cond, detail=None):
    results.append((name, bool(cond), "" if cond else str(detail)[:900]))
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else f"  -- {str(detail)[:900]}"))


def skip(name, why):
    results.append((name, True, "SKIP"))
    print(f"SKIP {name}  -- {why}")


def bstate(d):
    return json.loads((d / ".ai-workflow/build.json").read_text())


def cstate(d):
    return json.loads((d / ".ai-workflow/change.json").read_text())


# ================================================================ 단위 검사(환경 무관)
def units() -> None:
    import pc_graph as G
    import product_change as PC
    import pd_change as CH
    from pd_core import required_risk_tags, risk_tags

    # P3: 05 문서가 AC를 `## US` 그룹 제목 아래 묶는 구조(CP-002 실제 구조)
    old = {"docs/planning/03-user-stories.md": "### US-014: 청백전 만들기\n- 스토리 본문\n",
           "docs/planning/05-acceptance-criteria.md": "## US-014: 청백전 만들기\n### AC-134: 삭제\n- 준비 중만\n### AC-166: 진행 예정 삭제\n- 이력 없음\n"}
    new = {"docs/planning/03-user-stories.md": "### US-014: 청백전 만들기\n- 스토리 본문\n",
           "docs/planning/05-acceptance-criteria.md": "## US-014: 청백전 만들기\n### AC-134: 삭제\n- 준비 중·진행 예정\n### AC-166: 진행 예정 삭제\n- 이력 없음\n"}
    # (CP-003) 최종 묶음: Design Direction의 VD 블록 변경·추가는 바뀐 단위(디자인 ID 규칙은 VD를 세지 않음), 다른 VD는 그대로
    dd07_old = "## 3. 시각 결정\n### VD-054: 점수판\n- 결정: a\n### VD-058: 월계수\n- 관련: SCR-111\n## 4. 정책 값\n- x\n"
    dd07_new = ("## 3. 시각 결정\n### VD-054: 점수판\n- 결정: a\n- (CP) 상세 조정\n### VD-058: 월계수\n- 관련: SCR-111\n"
                "### VD-087: 마이페이지\n- 결정: 카드형\n## 4. 정책 값\n- x 바뀜\n")
    check("U13 VD 블록 변경·추가만 바뀐 단위로 셈(내용 같은 VD·VD 밖 절 변경은 제외)",
          PC.vd_changed(dd07_old, dd07_new) == {"VD-054", "VD-087"}, PC.vd_changed(dd07_old, dd07_new))
    dd = G.planning_diff(old, new)
    check("U1 하위 AC만 바뀌면 상위 `## US` 그룹 제목은 바뀐 것으로 세지 않음(CP-002 r4 재승인 원인)", dd["modified"] == ["AC-134"], dd)
    new2 = dict(new, **{"docs/planning/03-user-stories.md": "### US-014: 청백전 만들기\n- 스토리 본문(수정)\n"})
    dd2 = G.planning_diff(old, new2)
    check("U2 같은 US가 03(정의)·05(그룹 제목)에 모두 있어도 03 본문 변경을 놓치지 않음(뒤 문서가 덮어쓰지 않음)",
          dd2["modified"] == ["AC-134", "US-014"], dd2)
    new3 = dict(new, **{"docs/planning/05-acceptance-criteria.md": new["docs/planning/05-acceptance-criteria.md"].replace(
        "## US-014: 청백전 만들기\n", "## US-014: 청백전 만들기\n그룹 설명 추가\n")})
    check("U3 그룹 제목 자체 본문이 바뀌면 US 변경으로 셈(보수성 유지)", "US-014" in G.planning_diff(old, new3)["modified"])

    # P3: 위험 표기 정규화
    check("U4 위험 표기 정규화: 'risk:data_loss,permission'·'data-loss'·'DB migration'·'계획에서 사용자 승인 지정'",
          risk_tags(["risk:data_loss,permission"]) == {"data_loss", "permission"} and risk_tags(["data-loss", "DB migration"]) == {"data_loss", "schema_migration"}
          and risk_tags(["계획에서 사용자 승인 지정"]) == set()
          and required_risk_tags(["risk:data_loss,permission", "계획에서 사용자 승인 지정", "프로필 기본값 user"]) == {"data_loss", "permission"})

    # P3: 계약 개정 분류(결정적 규칙)
    base = {"schema": "change-contract/v1", "purpose": "A", "policy": "B", "ids": {"add": [], "modify": ["AC-003"], "remove": []}, "keep": ["k"],
            "design": {"units": ["VD-001"], "screens": ["SCR-002"], "files": []}, "build": {"rework": ["B11"], "regression": ["B2"]},
            "files": ["src/a/**"], "db_api": {"migrations": [], "api": {}}, "tests": {"remove": [], "modify": [], "add": []},
            "risky_ops": ["data_loss", "permission"], "verification": ["v"]}

    def amend(**kw):
        c = json.loads(json.dumps(base))
        for k, v in kw.items():
            cur = c
            ks = k.split("__")
            for x in ks[:-1]:
                cur = cur[x]
            cur[ks[-1]] = v
        return PC.classify_amendment(base, c)
    t1 = amend(risky_ops=["risk:data_loss", "risk:data_loss,permission", "계획에서 사용자 승인 지정"], build__regression=["B2", "B0", "B7"],
               verification=["v", "회귀 추가"], design__units=["vd-001"], keep=["k", "추가 유지"])
    check("U5 기술적 개정: 위험 표기 정리(같은 태그)·회귀 배치 추가·검증 추가·같은 ID 표기 정리·유지 항목 추가 → 실질 변경 없음(CP-002 r5·r7)",
          not t1["substantive"] and t1["technical"], t1)
    subst = {"새 요구사항": amend(ids__add=["AC-009"]), "정책 의미": amend(policy="B 변경"), "위험 증가": amend(risky_ops=["data_loss", "permission", "security"]),
             "디자인 범위 확대": amend(design__screens=["SCR-002", "SCR-003"]), "파일 권한 확대": amend(files=["src/a/**", "src/b/**"]),
             "검증 완화": amend(verification=[]), "회귀 축소": amend(build__regression=[]), "테스트 삭제 추가": amend(tests__remove=[{"ac": "AC-003", "paths": ["t.py"]}]),
             "DB 변경": amend(db_api={"migrations": ["m1"], "api": {}}), "유지 약속 제거": amend(keep=[])}
    check("U6 실질적 개정(새 요구사항·정책·위험 증가·디자인/파일 범위 확대·검증 완화·회귀 축소·테스트 삭제·DB·유지 제거)은 모두 사용자 재승인 대상",
          all(v["substantive"] for v in subst.values()), {k: v for k, v in subst.items() if not v["substantive"]})

    # P3: 바뀐 줄 안의 다른 ID(그대로인 것)는 바뀐 단위가 아님
    o = "## SCR-112: 상세\n- 목적\n\n| 흐름 | 화면 | 비고 |\n|---|---|---|\n| FLOW-005-S8 | SCR-112-ST3 | 결과 기록, 관련 C-18 |\n"
    n = o.replace("결과 기록, 관련 C-18", "결과 기록(대시보드), 관련 C-18")
    ids = CH.package_changed_ids(o, n)
    check("U7 고친 행의 주인 ID만 바뀐 단위(같은 줄의 C-18·SCR-112-ST3는 그대로)", "C-18" not in ids and "SCR-112-ST3" not in ids and "FLOW-005-S8" in ids, ids)
    n2 = o.replace("관련 C-18", "관련 C-18, C-19")
    check("U8 줄에 새로 들어간 ID는 바뀐 단위로 셈", "C-19" in CH.package_changed_ids(o, n2))

    # P2: CSS 선택자 단위 영향
    css_o = ".card { display: flex; }\n.badge { padding: 2px; }\n@media (min-width: 600px) { .card { gap: 8px; } }\n"
    check("U9 바뀐 CSS 선택자만 추출(@media 안 포함)", PC is not None and CH.css_changed_selectors(css_o, css_o.replace("padding: 2px", "padding: 4px")) == [".badge"]
          and CH.css_changed_selectors(css_o, css_o.replace("gap: 8px", "gap: 6px")) == ["@media (min-width: 600px) .card"])
    check("U10 CSS 변수(토큰 성격) 정의 변경·:root·요소 선택자·@keyframes는 판정 불가(None → 보수적 전체)",
          CH.css_changed_selectors(":root { --x: 1px; }\n", ":root { --x: 2px; }\n") is None
          and CH.css_changed_selectors(".a { --gap: 1px; }\n", ".a { --gap: 2px; }\n") is None
          and CH.css_changed_selectors("@keyframes f { from { opacity: 0 } }\n", "@keyframes f { from { opacity: 1 } }\n") is None)


# ================================================================ 픽스처(공용 프리뷰 컴포넌트·CSS)
CARD = """import type { ReactNode } from "react"
import "../shared.css"

export function Card({ children }: { children: ReactNode }) {
  return <div className="card">{children}</div>
}
"""
BADGE = """import "../shared.css"

export function Badge({ text }: { text: string }) {
  return <span className="badge">{text}</span>
}
"""
SHARED_CSS = """.card {
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.badge {
  padding: 2px 6px;
  border-radius: 4px;
}
"""
SCR2 = """import { Card } from "../components/Card"
import { Badge } from "../components/Badge"

export function Screen2({ state }: { state: string }) {
  return <section><Card><h1>대진</h1><Badge text="새 대진" /><p>상태: {state}</p></Card></section>
}
"""


def patch_fixture() -> None:
    """승인 전 프리뷰에 공용 컴포넌트(Card: SCR-001·SCR-002)·전용 컴포넌트(Badge: SCR-002)·공용 CSS를 넣습니다(픽스처 생성 시점)."""
    orig_fill = T.fill_preview

    def fill(d, rev):
        orig_fill(d, rev)
        root = d / "design-preview/src"
        (root / "components").mkdir(parents=True, exist_ok=True)
        (root / "components/Card.tsx").write_text(CARD)
        (root / "components/Badge.tsx").write_text(BADGE)
        (root / "shared.css").write_text(SHARED_CSS)
        (root / "screens/SCR-002.tsx").write_text(SCR2)
    T.fill_preview = fill
    F.SCR1_TSX = F.SCR1_TSX.replace('import "./SCR-001.css"', 'import "./SCR-001.css"\nimport { Card } from "../components/Card"').replace(
        '<section className="scr1">', '<section className="scr1"><Card><span>카드</span></Card>')


def contract(root, name, purpose, **over):
    c = {"purpose": purpose, "policy": over.pop("policy", "기능·정보·흐름 유지"), "ids": {"add": [], "modify": [], "remove": []}, "keep": ["기존 승인 동작"],
         "design": {"units": [], "screens": [], "files": []}, "build": {"rework": [], "regression": []}, "files": [],
         "tests": {"remove": [], "modify": [], "add": []}, "risky_ops": [], "verification": ["엔진 기본 검증"]}
    c.update(over)
    return P.contract(root, name, **c)


def open_approve(d, root, asks, name, purpose, **over):
    """Skill 절차대로: plan(읽기 전용 영향 분석) → 계약 초안에 바꿀 것(design.units·files)과 바꾸지 않을 영향(review)을 나눠 적음 → open → 1차 승인."""
    ids = over.get("ids") or {}
    if any(ids.get(k) for k in ("add", "modify", "remove")):
        f = root / f"{name}-ids.json"
        f.write_text(json.dumps(ids))
        imp = P.ok(pc, d, "plan", "--ids", f)["impact"]
        des = over.get("design") or {"units": [], "screens": [], "files": []}
        covered = set(des.get("units") or []) | set(des.get("screens") or [])
        files = over.get("files") or []
        review = sorted({u for u in set(imp["design_units"]) | set(imp["screens"]) if u not in covered}
                        | {f_ for f_ in imp["code_mentions"] if not __import__("product_change").match(f_, files)})
        if review:
            over = dict(over, review=sorted(set(over.get("review") or []) | set(review)))
    code, out = pc(d, "open", "--contract", contract(root, name, purpose, **over))
    assert code == 0 and out["approvable"], out
    pid = out["id"]
    P.ok(pc, d, "approve-contract", "--id", pid, "--note", asks.user("contract", f"{pid} 변경 계약 승인(시뮬레이션)"))
    return pid, out


def design_edit(d, pid, edits) -> tuple[str, dict]:
    cid = P.ok(pd, d, "change", "open", "--package", pid)["id"]
    for rel, fn in edits.items():
        p = d / rel
        p.write_text(fn(p.read_text()))
    code, v = pd(d, "change", "verify", "--id", cid)
    assert code == 0, v
    P.ok(pd, d, "change", "submit", "--id", cid)
    return cid, v


def finish(d, pid, asks):
    code, reg = pc(d, "regression", "--id", pid)
    assert code == 0, reg
    code, sf = pc(d, "submit-final", "--id", pid)
    assert code == 0, sf
    code, out = pc(d, "approve-final", "--id", pid, "--note", asks.user("final", f"{pid} 결과 확인, 최종 통합 승인(시뮬레이션)"))
    return code, out, sf, reg


def post_ok(d) -> tuple[bool, dict]:
    c1, o1 = pd(d, "check")
    c2, o2 = pb(d, "check")
    c3, o3 = pc(d, "gate")
    stale = {k: v["status"] for k, v in (o2.get("batches") or {}).items() if v["status"] in ("stale", "outdated")}
    return (c1 == 0 and c2 == 0 and o2["plan"]["status"] == "approved" and c3 == 0 and not stale,
            {"design": o1.get("cross_verify"), "plan": o2.get("plan"), "error": o2.get("error"), "stale": stale})


def sv_screens(v) -> list:
    return next((c for c in v.get("checks", []) if c["name"] == "screen_verification"), {}).get("screens")


# ================================================================ 정상 시나리오(승인 2회)
def n1_single(d, root):
    asks = P.Asks()
    pid, _ = open_approve(d, root, asks, "n1", "마이페이지(SCR-003) 제목 표현 정리", design={"units": [], "screens": ["SCR-003"], "files": []})
    cid, v = design_edit(d, pid, {"design-preview/src/screens/SCR-003.tsx": lambda t: t.replace("<h1>마이페이지</h1>", "<h1 style={{ letterSpacing: 0 }}>마이페이지</h1>")})
    code, out, sf, reg = finish(d, pid, asks)
    ok_, why = post_ok(d)
    check("N1 Type C 단일 화면: 그 화면만 실측, 최종 승인·finalize 완료, 사용자 승인 2회, 완료 후 디자인·계획·배치 정상",
          code == 0 and out["status"] == "approved" and sv_screens(v) == ["SCR-003"] and asks.n == 2 and ok_, (out, sv_screens(v), why))
    EVIDENCE["asks"]["N1"] = asks.n
    P.BCcommit(d, f"{pid} (user)")


def n2_shared_css(d, root):
    asks = P.Asks()
    pid, _ = open_approve(d, root, asks, "n2", "새 대진 배지(.badge) 여백 정리", design={"units": [], "screens": ["SCR-002"], "files": []})
    cid, v = design_edit(d, pid, {"design-preview/src/shared.css": lambda t: t.replace("padding: 2px 6px;", "padding: 3px 8px;")})
    cr = F.state(d)["changes"]["items"][cid]
    code, out, sf, reg = finish(d, pid, asks)
    ok_, why = post_ok(d)
    check("N2a 공용 CSS(.badge만 변경): Card·Badge가 함께 쓰는 공용 파일이어도 그 클래스를 쓰는 화면(SCR-002)만 영향·실측(전체 화면 확대 없음)",
          cr["scope"]["screens"] == ["SCR-002"] and sv_screens(v) == ["SCR-002"], (cr["scope"]["screens"], sv_screens(v)))
    check("N2b 공용 CSS 일부 변경 패키지: 계약 재승인 없이 사용자 승인 2회로 완료, 완료 후 정상", code == 0 and out["status"] == "approved" and asks.n == 2 and ok_,
          (out, asks.log, why))
    EVIDENCE["asks"]["N2"] = asks.n
    P.BCcommit(d, f"{pid} (user)")


def n3_shared_component(d, root):
    asks = P.Asks()
    b1_appr = len(bstate(d)["batches"]["B1"].get("approvals") or [])
    pid, op = open_approve(d, root, asks, "n3", "대진 카드(Card) 간격 정리", design={"units": [], "screens": ["SCR-002"], "files": []},
                           build={"rework": [], "regression": ["B2"]})
    cid, v = design_edit(d, pid, {"design-preview/src/components/Card.tsx": lambda t: t.replace('className="card"', 'className="card" data-density="compact"')})
    cr = F.state(d)["changes"]["items"][cid]
    code_v, vb1 = pb(d, "verify", "--batch", "B1")
    check("N3a 공용 컴포넌트 변경 → 간접 영향 화면(SCR-001) 포함·실측, 계약 밖 화면 배치(B1)도 패키지 기준 회귀 검증 가능(design_change_pending 없음)",
          set(cr["scope"]["screens"]) == {"SCR-001", "SCR-002"} and set(sv_screens(v)) == {"SCR-001", "SCR-002"} and code_v == 0
          and bstate(d)["batches"]["B1"]["verification"].get("package") == pid, (cr["scope"]["screens"], vb1.get("error")))
    code, out, sf, reg = finish(d, pid, asks)
    b = bstate(d)["batches"]["B1"]
    ok_, why = post_ok(d)
    check("N3b 최종 묶음 회귀 범위에 계약 밖 영향 배치(B1, regression_engine) 포함 → finalize가 기존 승인 승계(계약 개정·재승인 없음)",
          sf["show_user"]["batches"].get("B1", {}).get("scope") == "regression_engine" and b["status"] == "approved"
          and b["approvals"][-1].get("package") == pid and b["approvals"][-1].get("carried_from") and len(b["approvals"]) == b1_appr + 1,
          (sf["show_user"]["batches"].get("B1"), b.get("status")))
    check("N3c 공용 컴포넌트 패키지 사용자 승인 2회, 계약 revision 1, 완료 후 정상", code == 0 and asks.n == 2 and cstate(d)["packages"][pid]["contract"]["revision"] == 1 and ok_,
          (asks.log, why))
    EVIDENCE["asks"]["N3"] = asks.n
    P.BCcommit(d, f"{pid} (user)")


def bump_planning(d, rev, edit05=None, edit03=None):
    for f in P.PLANNING:
        p = d / f
        t = __import__("re").sub(r"^revision: \d+$", f"revision: {rev}", p.read_text(), count=1, flags=__import__("re").M)
        if edit05 and f.endswith("05-acceptance-criteria.md"):
            t = edit05(t)
        if edit03 and f.endswith("03-user-stories.md"):
            t = edit03(t)
        p.write_text(t)


def planning_rev(d) -> int:
    import re
    ys = (d / ".ai-workflow/state.yaml").read_text()
    m = re.search(r"^  planning:\n(?:.*\n)*?    revision: (\d+)", ys, re.M)
    return int(m.group(1))


def n4_policy(d, root):
    """Type E 정책 일부 변경(AC-004 문구) — 계획 파일 변경 없음 → finalize가 계획 기준 승계(P5), finalize 중단·재실행(N9)."""
    asks = P.Asks()
    plan0 = bstate(d)["plan"]
    rev = planning_rev(d) + 1
    pid, op = open_approve(d, root, asks, "n4", "같은 입력 결정성 정책을 '같은 입력·같은 시드'로 명확화", policy="AC-004: 같은 입력·같은 시드면 같은 결과",
                           ids={"add": [], "modify": ["AC-004"], "remove": []}, files=["tests/test_round.py"])
    check("N4a 영향 배치(B2)는 계약에 적지 않아도 공백이 아니라 엔진 회귀 검증 범위(P1)", op["gaps"]["batches"] == [] and "B2" in op["regression_scope"], op)
    bump_planning(d, rev, edit05=lambda t: t.replace("### AC-004: 같은 입력이면 같은 결과", "### AC-004: 같은 입력·같은 시드면 같은 결과"))
    code, sp = pc(d, "snapshot-planning", "--id", pid)
    check("N4b 기획 스냅샷: 계약 ID와 일치 → 진행(멈춤 없음), 디자인 승인 유지", code == 0 and pd(d, "check")[0] == 0, sp)
    os.environ["PC_SIMULATE_FAIL_AT"] = "build"
    code, out, sf, reg = finish(d, pid, asks)
    os.environ.pop("PC_SIMULATE_FAIL_AT")
    check("N9a finalize를 build 단계 직전에 중단 → 패키지 finalizing 유지, 공식 게이트 차단", code == 2 and out.get("step") == "build"
          and cstate(d)["packages"][pid]["status"] == "finalizing" and pc(d, "gate")[0] == 2, out)
    code, out = pc(d, "resume", "--id", pid)
    code2, out2 = pc(d, "finalize", "--id", pid)
    p = bstate(d)["plan"]
    ok_, why = post_ok(d)
    check("N9b resume으로 마무리, 다시 실행해도 같은 결과(멱등)", code == 0 and out["status"] == "approved" and code2 == 0, (out, out2))
    check("N8a 계획 파일 불변 패키지: finalize가 계획 입력 기준을 새 기획 r으로 승계(계획 revision·파일 그대로, outdated 아님, 승계 이력)",
          p["status"] == "approved" and p["revision"] == plan0["revision"] and p["approved"].get("baseline_carried_by") == pid
          and p["approved"]["inputs"]["planning"]["planning_revision"] == str(rev) and p["approved"]["hashes"] == plan0["approved"]["hashes"]
          and any(h["event"] == "baseline_carried" for h in bstate(d)["history"]), p.get("approved", {}).get("inputs", {}).get("planning"))
    check("N8b finalize 직후 check: 기획 승인·디자인 기준·계획 승인·배치 검증이 모두 일치(outdated·stale 없음), 승인 2회", ok_ and asks.n == 2, (why, asks.log))
    check("N8c 승계 기록은 기존 승인 근거를 보존(last_approved·carried_from)하고 패키지 최종 승인 원문을 참조",
          p.get("last_approved", {}).get("statement") == plan0["approved"]["statement"] and str(p["approved"]["statement"]).startswith(f"[{pid} 최종 통합 승인"))
    EVIDENCE["asks"]["N4"] = asks.n
    P.BCcommit(d, f"{pid} (user)")


def n5_feature(d, root):
    """Type E 기능 추가(AC-005) + 신규 배치(B3) — 계획 제안 경로(snapshot-plan → finalize 계획 재승인)."""
    asks = P.Asks()
    rev = planning_rev(d) + 1
    pid, op = open_approve(d, root, asks, "n5", "대진 결과 공유 기능 추가(AC-005, 비UI)", policy="대진 결과를 텍스트로 공유할 수 있다",
                           ids={"add": ["AC-005"], "modify": [], "remove": []}, build={"rework": ["B3"], "regression": []},
                           design={"units": [], "screens": [], "files": ["docs/design/05-design-traceability.md"]},
                           files=["src/share/**", "tests/test_share.py"], tests={"remove": [], "modify": [], "add": [{"ac": "AC-005", "paths": ["tests/test_share.py"]}]})
    bump_planning(d, rev, edit05=lambda t: t + "### AC-005: 대진 결과를 텍스트로 공유한다\n- **추적 대상**: US-002, FR-002\n")
    P.ok(pc, d, "snapshot-planning", "--id", pid)
    cid = P.ok(pd, d, "change", "open", "--package", pid)["id"]
    tr = d / "docs/design/05-design-traceability.md"
    tr.write_text(tr.read_text().replace("| AC-004 |", "| AC-005 | 비UI: 공유 텍스트 생성 | 백엔드 테스트 |\n| AC-004 |", 1))
    code, v = pd(d, "change", "verify", "--id", cid)
    assert code == 0, v
    P.ok(pd, d, "change", "submit", "--id", cid)
    plan = json.loads((d / "docs/build/implementation-plan.json").read_text())
    plan["batches"].append({"id": "B3", "title": "대진 공유", "kind": "non_ui", "acs": ["AC-005"], "depends_on": ["B2"],
                            "paths": {"allow": ["src/share/", "tests/test_share.py"], "shared": []},
                            "tasks": [{"id": "B3-T1", "layer": "be", "title": "공유 텍스트", "refs": ["AC-005"]}]})
    (d / "docs/build/implementation-plan.json").write_text(json.dumps(plan, ensure_ascii=False, indent=2) + "\n")
    P.ok(pc, d, "snapshot-plan", "--id", pid)
    code, out = pb(d, "batch-start", "--batch", "B3", "--owner", "t")
    assert code == 0, out
    lock = out["lock_id"]
    (d / "src/share").mkdir(parents=True, exist_ok=True)
    (d / "src/share/__init__.py").write_text("")
    (d / "src/share/share.py").write_text("def share(players):\n    return ', '.join(sorted(players))\n")
    (d / "tests/test_share.py").write_text('import unittest\nfrom share.share import share\nclass S(unittest.TestCase):\n'
                                          '    def test_share(self):\n        """[AC-005] 대진 결과를 텍스트로 공유한다"""\n'
                                          '        self.assertEqual(share(["b", "a"]), "a, b")\n')
    for t in [x for x, s in bstate(d)["batches"]["B3"]["run"]["tasks"].items() if s["status"] != "done"]:
        P.ok(pb, d, "task-done", "--batch", "B3", "--task", t, "--lock", lock)
    P.ok(pb, d, "batch-submit", "--batch", "B3", "--lock", lock)
    P.ok(pb, d, "verify", "--batch", "B3")
    code, out, sf, reg = finish(d, pid, asks)
    b = bstate(d)
    ok_, why = post_ok(d)
    check("N5 기능 추가 + 신규 배치(B3): 계획 제안 → 신규 배치 등록·구현·검증 → finalize가 계획 재승인·B3 승인, 사용자 승인 2회, 완료 후 정상",
          code == 0 and out["status"] == "approved" and b["batches"]["B3"]["status"] == "approved" and b["batches"]["B3"]["approvals"][-1]["package"] == pid
          and b["plan"]["status"] == "approved" and asks.n == 2 and ok_, (out, b["batches"]["B3"].get("status"), why, asks.log))
    EVIDENCE["asks"]["N5"] = asks.n
    P.BCcommit(d, f"{pid} (user)")


def n6_uncommitted(d, root):
    """패키지 시작 전 사용자 미커밋 작업 + 같은 패키지가 만든 미커밋 파일(재작업 반복)."""
    asks = P.Asks()
    rnd = d / "src/round/round.py"
    user_wip = rnd.read_text() + "# 사용자 미커밋 메모(패키지 시작 전)\n"
    rnd.write_text(user_wip)
    (d / "notes").mkdir(exist_ok=True)
    (d / "notes/wip.md").write_text("사용자 메모(미추적)\n")
    pid, op = open_approve(d, root, asks, "n6", "대진 정렬 함수 정리(동작 불변)", build={"rework": ["B2"], "regression": []},
                           files=["src/round/**", "tests/test_round.py"])
    check("N6a 시작 전 미커밋 작업(수정·미추적)을 패키지 변경과 구분해 기록", {"src/round/round.py", "notes/wip.md"} <= set(op["preexisting_uncommitted"]), op)
    code, out = pb(d, "batch-start", "--batch", "B2", "--owner", "t")
    c1 = (bstate(d)["batches"]["B2"].get("run") or {}).get("confirmations") or []
    check("N6b 배치 범위 안 시작 전 미커밋 파일(같은 내용)은 확인 문장 없이 기준으로 받아들임", code == 0
          and any(c.get("kind") == "dirty_in_scope" and c.get("by") == "package_contract" for c in c1), out)
    lock = out.get("lock_id")
    rnd.write_text(user_wip + "def make2(players):\n    return make(players)\n")
    for t in [x for x, s in bstate(d)["batches"]["B2"]["run"]["tasks"].items() if s["status"] != "done"]:
        P.ok(pb, d, "task-done", "--batch", "B2", "--task", t, "--lock", lock)
    P.ok(pb, d, "batch-submit", "--batch", "B2", "--lock", lock)
    P.ok(pb, d, "verify", "--batch", "B2")
    code, out = pb(d, "batch-start", "--batch", "B2", "--owner", "t")
    c2 = (bstate(d)["batches"]["B2"].get("run") or {}).get("confirmations") or []
    check("N6c 같은 패키지 이전 실행이 만든 미커밋 파일(제출 해시 동일)은 다시 묻지 않음(CP-002 배치 시작 확인 1회 원인)", code == 0
          and any(c.get("kind") == "dirty_in_scope" and "src/round/round.py" in (c.get("package_made") or []) for c in c2), (out, c2))
    lock = out.get("lock_id")
    for t in [x for x, s in bstate(d)["batches"]["B2"]["run"]["tasks"].items() if s["status"] != "done"]:
        P.ok(pb, d, "task-done", "--batch", "B2", "--task", t, "--lock", lock)
    P.ok(pb, d, "batch-submit", "--batch", "B2", "--lock", lock)
    P.ok(pb, d, "verify", "--batch", "B2")
    code, out, sf, reg = finish(d, pid, asks)
    ok_, why = post_ok(d)
    check("N6d 미커밋 작업이 있는 프로젝트에서 사용자 승인 2회로 완료, 사용자 메모(미추적)는 그대로, 완료 후 정상",
          code == 0 and asks.n == 2 and (d / "notes/wip.md").read_text() == "사용자 메모(미추적)\n" and ok_, (out, asks.log, why))
    EVIDENCE["asks"]["N6"] = asks.n
    shutil.rmtree(d / "notes")
    P.BCcommit(d, f"{pid} (user)")


def n7_move_and_tech_amend(d, root):
    """계약 범위 안 파일 이동 + 기술적 계약 개정(참조 ID 표기 정리·회귀 추가·위험 표기 정리)은 이전 승인 승계."""
    asks = P.Asks()
    pid, op = open_approve(d, root, asks, "n7", "대진 보조 함수 위치 정리", build={"rework": ["B2"], "regression": []},
                           files=["src/round/**", "tests/test_round.py"], design={"units": [], "screens": [], "files": []})
    (d / "src/round/util.py").write_text("X = 1\n")
    T.G(d, "add", "src/round/util.py")  # 픽스처 안 시뮬레이션: 사용자가 추적 대상으로 올려 둔 새 파일
    T.G(d, "mv", "src/round/util.py", "src/round/helpers.py")
    code, out = pc(d, "check", "--id", pid)
    check("N7a 계약 범위 안 파일 이동(이름 변경)은 범위 검사 통과", code == 0, out)
    c2 = contract(root, "n7b", "대진 보조 함수 위치 정리", build={"rework": ["B2"], "regression": ["B1"]},
                  files=["src/round/**", "tests/test_round.py"], verification=["엔진 기본 검증", "B1 회귀 추가"], keep=["기존 승인 동작", "로그인 화면"])
    code, out = pc(d, "amend-contract", "--id", pid, "--contract", c2, "--reason", "회귀 대상 추가·표기 정리")
    st = cstate(d)["packages"][pid]
    check("N7b 기술적 계약 개정(회귀 배치 추가·검증 추가·유지 항목 추가) → 엔진이 검증해 이전 승인 승계(재승인 없음), 승계 기록에 변경 목록",
          code == 0 and out.get("approval_carried") and st["status"] == "executing" and st["contract_approvals"][-1]["kind"] == "technical_carry"
          and st["contract_approvals"][-1]["changes"], out)
    code, out, sf, reg = finish(d, pid, asks)
    ok_, why = post_ok(d)
    check("N7c 파일 이동·기술적 개정 포함 패키지 사용자 승인 2회로 완료, 완료 후 정상", code == 0 and asks.n == 2 and ok_, (out, asks.log, why))
    EVIDENCE["asks"]["N7"] = asks.n
    P.BCcommit(d, f"{pid} (user)")


def n8_amend_during_run(d, root):
    """(CP-003 제약 C) 배치 실행 중 계약 개정 → 엔진이 갱신한 패키지 상태·계약 파일은 task-done·batch-submit을 막지 않음.
    예외는 그 파일들뿐: 시작 때 미커밋이던 범위 밖 사용자 파일이 실행 중 바뀌면 여전히 base_conflict."""
    asks = P.Asks()
    (d / "notes").mkdir(exist_ok=True)
    memo = d / "notes/n8.md"
    memo.write_text("사용자 메모(배치 시작 전)\n")
    kw = dict(build={"rework": ["B2"], "regression": []}, files=["src/round/**", "tests/test_round.py"])
    pid, op = open_approve(d, root, asks, "n8", "대진 보조 함수 주석 정리(동작 불변)", **kw)
    code, out = pb(d, "batch-start", "--batch", "B2", "--owner", "t")
    assert code == 0, out
    lock = out["lock_id"]
    rnd = d / "src/round/round.py"
    rnd.write_text(rnd.read_text() + "# 주석 정리\n")
    c2 = contract(root, "n8b", "대진 보조 함수 주석 정리(동작 불변)", verification=["엔진 기본 검증", "실행 중 개정 확인"], **kw)
    code, am = pc(d, "amend-contract", "--id", pid, "--contract", c2, "--reason", "검증 항목 추가")
    # 범위 밖 사용자 파일이 실행 중 바뀌면 계속 막힘(예외 범위가 넓지 않음)
    memo.write_text("사용자 메모(실행 중 수정)\n")
    tasks = [x for x, s in bstate(d)["batches"]["B2"]["run"]["tasks"].items() if s["status"] != "done"]
    c_user, o_user = pb(d, "task-done", "--batch", "B2", "--task", tasks[0], "--lock", lock)
    memo.write_text("사용자 메모(배치 시작 전)\n")
    codes = [pb(d, "task-done", "--batch", "B2", "--task", x, "--lock", lock) for x in tasks]
    check("N11a 실행 중 기술적 계약 개정(승계) 뒤 패키지 상태·계약 파일 변경은 task-done을 막지 않음(확인 문장 없음)",
          code == 0 and am.get("approval_carried") and all(c == 0 for c, _ in codes), (am, codes))
    check("N11b 시작 때 미커밋이던 범위 밖 사용자 파일이 실행 중 바뀌면 여전히 base_conflict(예외는 패키지 상태·계약 파일만)",
          c_user != 0 and o_user.get("error") == "base_conflict" and o_user.get("paths") == ["notes/n8.md"], o_user)
    P.ok(pb, d, "batch-submit", "--batch", "B2", "--lock", lock)
    P.ok(pb, d, "verify", "--batch", "B2")
    code, out, sf, reg = finish(d, pid, asks)
    ok_, why = post_ok(d)
    check("N11c 실행 중 개정이 있어도 사용자 승인 2회로 완료, 사용자 메모 보존, 완료 후 정상",
          code == 0 and asks.n == 2 and memo.read_text() == "사용자 메모(배치 시작 전)\n" and ok_, (out, asks.log, why))
    EVIDENCE["asks"]["N11"] = asks.n
    shutil.rmtree(d / "notes")
    P.BCcommit(d, f"{pid} (user)")


def n10_evidence(d):
    b = bstate(d)
    code, out = pb(d, "check")
    b2 = b["batches"]["B2"]
    check("N10 기존 승인·검증 증거 보존: 재작업 이전 실행은 run_history로 보관, 승인 기록은 덧붙이기만(이전 승인 유지), 모든 배치 검증 유효",
          code == 0 and len(b2.get("run_history") or []) >= 1 and len(b2.get("approvals") or []) >= 3
          and all(x["status"] in ("approved", "verified") for x in out["batches"].values()), out.get("batches"))


# ================================================================ 차단 시나리오(기존 안전장치)
def blocked(d, root):
    asks = P.Asks()
    rev = planning_rev(d) + 1
    # X1 계약 밖 기능·정책 변경
    pid, _ = open_approve(d, root, asks, "x1", "AC-003 문구 정리", ids={"add": [], "modify": ["AC-003"], "remove": []})
    bump_planning(d, rev, edit05=lambda t: t.replace("### AC-003: 버튼 한 번으로 대진 생성", "### AC-003: 버튼 한 번으로 대진 생성(문구)")
                  .replace("### AC-004: 같은 입력·같은 시드면 같은 결과", "### AC-004: 같은 입력이면 항상 같은 결과(정책 변경)"))
    code, out = pc(d, "snapshot-planning", "--id", pid)
    check("X1 계약 밖 정책 변경(AC-004) → snapshot-planning이 contract_scope_exceeded로 멈춤(실질 변경)", code == 2 and out["error"] == "contract_scope_exceeded"
          and "AC-004" in out["items"].get("planning_ids", []), out)
    c2 = contract(root, "x1b", "AC-003 문구 정리 + AC-004 정책 변경", ids={"add": [], "modify": ["AC-003", "AC-004"], "remove": []})
    code, out = pc(d, "amend-contract", "--id", pid, "--contract", c2, "--reason", "AC-004 포함")
    check("X1b 요구사항 ID가 늘어난 개정은 승인 승계 불가 → awaiting_contract_approval(사용자 재승인)", code == 0 and not out["approval_carried"]
          and out["status"] == "awaiting_contract_approval" and out["substantive_changes"], out)
    P.ok(pc, d, "abandon", "--id", pid, "--reason", "테스트 종료", "--restore")
    # X7 위험 증가 / X6 승인 증거 무효화
    pid, _ = open_approve(d, root, asks, "x7", "대진 정리", build={"rework": ["B2"], "regression": []}, files=["src/round/**"])
    c2 = contract(root, "x7b", "대진 정리", build={"rework": ["B2"], "regression": []}, files=["src/round/**"], risky_ops=["security"])
    code, out = pc(d, "amend-contract", "--id", pid, "--contract", c2, "--reason", "보안 작업 추가")
    check("X7 위험 작업 추가(security) 개정 → 승인 승계 불가(실질적 위험 증가)", code == 0 and not out["approval_carried"]
          and out["status"] == "awaiting_contract_approval", out)
    P.ok(pc, d, "approve-contract", "--id", pid, "--note", "위험 추가 계약 승인(시뮬레이션)")
    cj = d / f"docs/changes/{pid}.json"
    cj.write_text(cj.read_text().replace('"security"', '"security", "data_loss"'))
    code, out = pc(d, "check", "--id", pid)
    check("X6 승인 이후 계약 파일 직접 수정(승인 근거 위조) → contract_modified로 거부", code == 2 and out["error"] == "contract_modified", out)
    P.ok(pc, d, "abandon", "--id", pid, "--reason", "테스트 종료")
    # X2 전역 토큰 / X4 보호 경로·승인되지 않은 화면 / X5 제출 산출물 변조 / X8 동시 변경
    pid, _ = open_approve(d, root, asks, "x2", "대진 화면 표현", design={"units": [], "screens": ["SCR-002"], "files": []})
    code, out = pc(d, "open", "--contract", contract(root, "x8", "동시 패키지"))
    check("X8 패키지 진행 중 다른 패키지 시작(동시 변경) → package_active", code == 2 and out["error"] == "package_active", out)
    cid = P.ok(pd, d, "change", "open", "--package", pid)["id"]
    tok = next((p for p in (d / "design-preview").rglob("tokens.css") if "node_modules" not in str(p)), None)
    if tok:
        orig = tok.read_text()
        tok.write_text(orig.replace("}", "  --x-new: 1px;\n}", 1))
        code, out = pd(d, "change", "verify", "--id", cid)
        check("X2 승인되지 않은 전역 디자인 토큰 변경(tokens.css) → contract_scope_exceeded", code == 2 and out["error"] == "contract_scope_exceeded", out)
        tok.write_text(orig)
    else:
        skip("X2", "픽스처에 tokens.css가 없음")
    s3 = d / "design-preview/src/screens/SCR-003.tsx"
    o3 = s3.read_text()
    s3.write_text(o3.replace("마이페이지</h1>", "마이페이지(무단)</h1>"))
    assert s3.read_text() != o3
    code, out = pd(d, "change", "verify", "--id", cid)
    check("X4a 계약 화면 밖(SCR-003) 프리뷰 변경 → contract_scope_exceeded", code == 2 and out["error"] == "contract_scope_exceeded", out)
    s3.write_text(o3)
    pc(d, "resume", "--id", pid)
    st = cstate(d)["packages"][pid]
    if st["status"] == "escalated":  # 범위 밖 시도 뒤 같은 계약으로 재개하려면 사용자 결정 필요 → 이 시나리오는 여기서 기술적 개정 없이 취소 후 다시 시작
        P.ok(pc, d, "abandon", "--id", pid, "--reason", "범위 밖 시도 후 정리", "--restore")
        pid, _ = open_approve(d, root, asks, "x5", "대진 화면 표현", design={"units": [], "screens": ["SCR-002"], "files": []})
        cid = P.ok(pd, d, "change", "open", "--package", pid)["id"]
    s2 = d / "design-preview/src/screens/SCR-002.tsx"
    s2.write_text(s2.read_text().replace("<h1>대진</h1>", "<h1 style={{ margin: 0 }}>대진</h1>"))
    P.ok(pd, d, "change", "verify", "--id", cid)
    P.ok(pd, d, "change", "submit", "--id", cid)
    P.ok(pc, d, "regression", "--id", pid)
    s2.write_text(s2.read_text().replace("margin: 0", "margin: 1"))
    code, out = pc(d, "submit-final", "--id", pid)
    check("X5a 제출된 디자인 산출물 변조(제출 후 프리뷰 수정) → submit-final이 미리 막음(finalize 단계 changed_since_submit 예방)",
          code == 2 and any("제출한 뒤 디자인 파일이 바뀌었습니다" in p for p in out.get("problems", [])), out)
    code, v = pd(d, "change", "verify", "--id", cid)
    code2, s = pd(d, "change", "submit", "--id", cid)
    P.ok(pc, d, "regression", "--id", pid)
    code3, sf = pc(d, "submit-final", "--id", pid)
    check("X5b 최종 승인 전이면 패키지 디자인 변경을 다시 검증·제출해 최신 내용으로 묶음 생성(제출 이력 보관)", code == 0 and code2 == 0 and code3 == 0
          and F.state(d)["changes"]["items"][cid].get("submission_history"), (v.get("error"), s.get("error"), sf.get("problems")))
    s2.write_text(s2.read_text().replace("margin: 1", "margin: 2"))
    code, out = pc(d, "approve-final", "--id", pid, "--note", "최종 승인(시뮬레이션)")
    check("X5c 최종 묶음 제출 이후 산출물 변경 → approve-final 거부(changed_since_final_submit)", code == 2 and out["error"] == "changed_since_final_submit", out)
    P.ok(pc, d, "abandon", "--id", pid, "--reason", "테스트 종료", "--restore")
    # X4b 보호 경로 이름 변경(계약 밖) — 스테이징된 이름 변경도 옛 경로를 범위 검사
    pid, _ = open_approve(d, root, asks, "x4", "대진 정리", build={"rework": ["B2"], "regression": []}, files=["src/round/**"])
    T.G(d, "mv", "README.md", "src/round/README.md")
    code, out = pc(d, "check", "--id", pid)
    check("X4b 계약 밖 파일(README.md)을 범위 안으로 이동 → 옛 경로 삭제를 범위 밖 변경으로 잡아 escalated", code == 2
          and "README.md" in out["items"]["out_of_scope"], out)
    T.G(d, "mv", "src/round/README.md", "README.md")
    P.ok(pc, d, "abandon", "--id", pid, "--reason", "테스트 종료")
    code, out = pb(d, "check")
    check("X9 차단 시나리오 정리 후 공식 게이트·계획 정상(기존 승인 기록 불변)", pc(d, "gate")[0] == 0 and out["plan"]["status"] == "approved", out.get("plan"))
    P.BCcommit(d, "blocked scenarios cleanup (user)")


def main() -> int:
    units()
    if shutil.which("pnpm") is None or not any(Path(x).exists() for x in ("/Applications/Google Chrome.app", "/usr/bin/google-chrome", "/usr/bin/chromium")):
        skip("product-change 안정화 픽스처 흐름", "pnpm 또는 Chrome이 없어 프리뷰 빌드·화면 실측을 할 수 없습니다")
        return 0
    patch_fixture()
    root = TMP.mkdtemp("product-change-stab-")
    d, ok = P.setup(root)
    if not ok:
        skip("product-change 안정화 픽스처 흐름", "프리뷰 빌드 실패(환경)")
        return 0
    P.ok(pc, d, "enable", "--confirm", "--note", "변경 패키지 기능을 켭니다(시뮬레이션)")
    P.BCcommit(d, "enable change packages (user)")
    for fn in (n1_single, n2_shared_css, n3_shared_component, n4_policy, n5_feature, n6_uncommitted, n7_move_and_tech_amend,
               n8_amend_during_run):
        fn(d, root)
    n10_evidence(d)
    blocked(d, root)
    out = os.environ.get("PW_CHANGE_STAB_EVIDENCE")
    if out:
        Path(out).write_text(json.dumps(EVIDENCE, ensure_ascii=False, indent=2))
    bad = [r for r in results if not r[1]]
    print(f"\n{len(results) - len(bad)}/{len(results)} passed")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(TMP.run(main))
