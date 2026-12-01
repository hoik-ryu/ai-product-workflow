#!/usr/bin/env python3
"""디자인 실행 경로(Direct · Preview · Exploration) 분리 검증(자체 완결형).

변경 유형(A–E)과 별개로 계약 `design.path`가 디자인을 어디서 만들고 검증할지 정합니다.
- direct: 기존 디자인 시스템으로 제품 코드에 바로 반영, 제품 화면 실측(브라우저 E2)으로 검증 — design-preview 수정·빌드·실측 없음
- preview / exploration: 기존 프리뷰 경로 그대로
- Direct 공식화 후 화면 시각 기준은 '승인 문서 + 검증된 제품 구현'(디자인 패치 체인의 visual_basis)으로 옮겨지고,
  낡은 프리뷰는 시각 기준으로 쓸 수 없습니다(UI Plan visual_ref·이후 Preview 패키지 차단, preview_resync로만 되돌림).

픽스처: 변경 패키지 픽스처(디자인 v2·DD·프리뷰 승인)에 UI 프로필·브라우저 대역(tools/fake_browser.py)·마이페이지(SCR-003) UI 배치(B3)를 더합니다.
정상 시나리오(D*)는 사용자 개입 2회(1차 계약·2차 최종)로 끝나야 합니다. 차단 시나리오(X*)는 기존·새 안전장치가 동작해야 합니다.
모든 승인 문장은 임시 프로젝트 안의 테스트 시뮬레이션입니다. pnpm·Chrome이 없으면 픽스처 흐름은 SKIP, 단위 검사(U*)는 항상 실행합니다.

실행: python3 tests/product_change_design_path_test.py
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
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
import product_build_change_test as BC  # noqa: E402
import product_build_uiev_test as UE  # noqa: E402
import product_build_verify_test as VT  # noqa: E402
import product_design_change_test as DC  # noqa: E402

results: list[tuple[str, bool, str]] = []
pd, pb, pc = F.pd, F.pb, P.pc
EVIDENCE: dict = {"asks": {}, "work": {}}


def check(name, cond, detail=None):
    results.append((name, bool(cond), "" if cond else str(detail)[:1200]))
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else f"  -- {str(detail)[:1200]}"))


def skip(name, why):
    results.append((name, True, "SKIP"))
    print(f"SKIP {name}  -- {why}")


def bstate(d):
    return json.loads((d / ".ai-workflow/build.json").read_text())


def cstate(d):
    return json.loads((d / ".ai-workflow/change.json").read_text())


def dstate(d):
    return json.loads((d / ".ai-workflow/design.json").read_text())


# ================================================================ 단위 검사(환경 무관)
BASE_C = {"schema": "change-contract/v1", "purpose": "마이페이지 헤더 정리", "policy": "기능 유지", "ids": {"add": [], "modify": [], "remove": []},
          "keep": ["k"], "design": {"units": [], "screens": ["SCR-003"], "files": [], "path": "direct"},
          "build": {"rework": ["B3"], "regression": []}, "files": ["src/me/**"], "db_api": {"migrations": [], "api": {}},
          "tests": {"remove": [], "modify": [], "add": []}, "risky_ops": [], "verification": ["v"]}


def units(root: Path) -> None:
    import product_change as PC
    import pd_change as CH
    from pd_core import design_path_of

    def with_path(p, **kw):
        c = json.loads(json.dumps(BASE_C))
        if p is None:
            c["design"].pop("path")
        else:
            c["design"]["path"] = p
        c["design"].update(kw)
        return c
    a = PC.classify_amendment(with_path("direct"), with_path("preview"))
    check("U1 경로 direct → preview는 검증 강화(기술적 개정: 이전 승인 승계)", not a["substantive"] and any("direct → preview" in x for x in a["technical"]), a)
    subst = {k: PC.classify_amendment(with_path(o), with_path(n)) for k, (o, n) in
             {"preview→direct(프리뷰 검증 생략)": ("preview", "direct"), "direct→exploration(새 디자인 방향)": ("direct", "exploration"),
              "exploration→preview(탐색 생략)": ("exploration", "preview"), "기존(미기재)→direct": (None, "direct")}.items()}
    check("U2 검증 축소·새 디자인 방향 등 그 밖의 경로 변경은 실질적 개정(사용자 재승인)", all(v["substantive"] for v in subst.values()),
          {k: v for k, v in subst.items() if not v["substantive"]})
    t = PC.classify_amendment(with_path(None), with_path("preview"))
    check("U3 경로를 적지 않은 기존 계약에 preview를 명시(실제 경로 동일) → 기술적", not t["substantive"] and t["technical"], t)
    r = PC.classify_amendment(with_path("preview"), with_path("preview", preview_resync=["SCR-003"]))
    check("U4 preview_resync 추가(낡은 프리뷰를 최신 기준으로 맞추는 보호 조치) → 기술적, 제거는 실질적",
          not r["substantive"] and PC.classify_amendment(with_path("preview", preview_resync=["SCR-003"]), with_path("preview"))["substantive"], r)
    check("U5 계약 경로 기본값: 적지 않으면 preview(하위 호환)", design_path_of({"design": {}}) == "preview" and design_path_of(with_path("direct")) == "direct")
    rec = CH.recommend_design_path("C", {"tokens": [], "assets": []})
    rec_t = CH.recommend_design_path("D", {"tokens": ["color.primary"], "assets": []})
    check("U6 change plan 추천: 기존 시스템 안 Type C → direct, 토큰 변경(Type D) → preview(direct 막는 사실 표시), A·B는 해당 없음",
          rec["recommended"] == "direct" and rec_t["recommended"] == "preview" and rec_t["direct_blockers"]
          and CH.recommend_design_path("A", {}) is None and CH.recommend_design_path("B", {}) is None, (rec, rec_t))
    # 결정적 적합성 검사(프로젝트 사실): 브라우저 단계 없음·구현 배치 없음·새 화면·토큰
    p = root / "unit-proj"
    (p / "docs/design").mkdir(parents=True)
    (p / "docs/build").mkdir(parents=True)
    (p / "docs/design/02-screens.md").write_text("## SCR-003: 마이페이지\n- x\n")
    (p / "docs/build/implementation-plan.json").write_text(json.dumps({"batches": [{"id": "B3", "screens": ["SCR-003"]}]}))
    imp = {"stages_affected": ["ux_spec"], "screens": ["SCR-003"], "design_units": []}
    a1 = PC.design_path_assessment(p, with_path("direct"), imp)
    (p / "docs/build/build-profile.toml").write_text('[[verify.steps]]\nname = "b"\nrun = "x"\nstage = "browser"\nreport = { format = "pb-ui", file = "u.json" }\n')
    a2 = PC.design_path_assessment(p, with_path("direct"), imp)
    a3 = PC.design_path_assessment(p, with_path("direct", screens=["SCR-003", "SCR-009"]), imp)
    a4 = PC.design_path_assessment(p, with_path("direct", units=["tokens"]), imp)
    a5 = PC.design_path_assessment(p, with_path("direct", preview_resync=["SCR-003"]), imp)
    check("U7 direct 적합성: 브라우저 검증 단계가 없으면 제품 화면 실측 불가(막음)", not a1["direct_eligible"] and any("브라우저" in x for x in a1["direct_blockers"]), a1)
    check("U8 direct 적합성: 실측 수단·구현 배치가 있는 기존 화면은 가능", a2["direct_eligible"] and a2["recommended"] == "direct", a2)
    check("U9 direct 적합성: 새 화면(SCR-009)·전역 토큰(tokens)은 막음, direct에 preview_resync는 계약 문제",
          not a3["direct_eligible"] and any("SCR-009" in x for x in a3["direct_blockers"]) and not a4["direct_eligible"]
          and a5["contract_problems"], (a3, a4, a5))
    gaps = PC.coverage(with_path("direct"), {"design_units": [], "screens": ["SCR-003"], "code_mentions": {}, "stages_affected": ["ux_spec"]}, None, root / "nope")
    check("U10 direct를 막는 사실이 있으면 계약 공백(gaps.design_path) — 승인 불가. 막는 사실이 없으면 공백 키 자체가 없음(기존 형식 유지)",
          bool(gaps.get("design_path")) and "design_path" not in PC.coverage(with_path("direct"), {"design_units": [], "screens": ["SCR-003"], "code_mentions": {},
                                                                                                  "stages_affected": ["ux_spec"]}, None, p), gaps)
    try:
        bad = root / "bad.json"
        bad.write_text(json.dumps(with_path("sketch")))
        PC.load_contract(bad)
        check("U11 알 수 없는 design.path는 계약 거부", False, "accepted")
    except PC.Blocked as e:
        check("U11 알 수 없는 design.path는 계약 거부", e.payload["error"] == "invalid_contract", e.payload)


# ================================================================ 픽스처: UI 프로필·브라우저 대역·마이페이지 UI 배치
PROFILE = VT.PROFILE.split('[[verify.steps]]\nname = "browser"')[0] + '''[[verify.steps]]
name = "browser"
stage = "browser"
run = "python3 -B tools/fake_browser.py"
requires = ["browser"]
timeout = 6
report = { format = "pb-ui", file = "ui.json" }
[verify]
tag_style = "bracket"
[ui]
framework = "fixture(엔진은 해석하지 않음)"
[browser]
enabled = true
viewports = ["mobile", "desktop"]
[evidence]
risk = "E2"
'''
BUTTON = "# CMP-001 버튼(공통 컴포넌트)\ndef button(label, tone='primary'):\n    return f'<button class={tone}>{label}</button>'\n"
COURT = "# CMP-002 코트 카드\ndef court_card(name):\n    return f'<div class=court>{name}</div>'\n"
ME_PAGE = "from common.button import button\n\n\ndef page(user):\n    return '<h1>마이페이지</h1>' + f'<p>{user}</p>' + button('로그아웃', 'ghost')\n"
T_ME = """import unittest
from me.page import page


class Me(unittest.TestCase):
    def test_page(self):
        \"\"\"[SCR-003-ST1] 마이페이지가 보인다\"\"\"
        self.assertIn("마이페이지", page("u"))
"""
SCREEN_STATES = {s: [f"{s}-ST{i}" for i in (1, 2, 3)] for s in ("SCR-001", "SCR-002", "SCR-003")}


def plan_doc() -> dict:
    """B1 로그인(SCR-001, 공통 버튼 CMP-001 생성)·B2 대진(SCR-002, CMP-002)·B3 마이페이지(SCR-003, CMP-001 재사용) — 모두 UI 배치."""
    plan = json.loads(json.dumps(BC.PLAN))
    b1, b2 = plan["batches"]
    b1["paths"] = {"allow": ["src/login/", "src/common/", "tests/test_login.py"], "shared": []}
    b2["paths"] = {"allow": ["src/round/", "tests/test_round.py"], "shared": []}
    plan["batches"].append({"id": "B3", "title": "마이페이지", "kind": "ui", "screens": ["SCR-003"], "acs": [], "depends_on": ["B1"],
                            "components": {"reuse": ["CMP-001"], "new": []}, "paths": {"allow": ["src/me/", "tests/test_me.py"], "shared": ["src/common/"]},
                            "tasks": [{"id": "B3-T1", "layer": "fe", "title": "마이페이지 화면", "refs": ["SCR-003"]}]})
    return plan


def browser(d, states, mode="ok"):
    UE.scenario(d, mode, [UE.res(s, vp) for s in states for vp in ("mobile", "desktop")])


CMP_FILES = {"CMP-001": ("src/common/button.py", "button"), "CMP-002": ("src/round/court_card.py", "court_card")}


def ui_plan(d, bid, visual_ref=None) -> tuple[int, dict]:
    """UI Brief를 다시 받고 UI Plan을 그 digest로 맞춘 뒤 검증합니다(Brief가 승인 문서 변경으로 바뀌면 다시)."""
    code, out = pb(d, "ui-brief", "--batch", bid)
    assert code == 0, out
    brief = json.loads((d / f".ai-workflow/build/ui/{bid}/brief.json").read_text())
    screens = {}
    for sid, sb in brief["screens"].items():
        page = {"SCR-001": "src/login/page.py", "SCR-002": "src/round/page.py", "SCR-003": "src/me/page.py"}[sid]
        kids = [{"part": CMP_FILES[c][1], "cmp": c} for c in sb["components"]]
        screens[sid] = {"tree": [{"part": "Page", "local": True, "file": page, "children": kids}],
                        "states": {x["id"]: {"how": "route", "ref": f"/{sid.lower()}"} for x in sb["states"] if x["defined"]},
                        "interactions": [{"action": a["action"], "trigger": "누름", "result": "이동", "acs": a.get("acs") or []} for a in sb.get("actions") or []],
                        "data": [], "acs": {a["id"]: {"states": a.get("states") or [f"{sid}-ST1"], "tests": ["unit"]} for a in sb.get("acs") or []}}
        if visual_ref:
            screens[sid]["visual_ref"] = visual_ref
    comps = {c: {"action": "reuse" if v["role"] == "reuse_mapped" or v["role"].startswith("new_in:") else "new", "part": CMP_FILES[c][1],
                 "file": CMP_FILES[c][0]} for c, v in brief["components"].items()}
    up = {"format": "pb-ui-plan/v1", "batch": bid, "brief_digest": brief["digest"], "screens": screens, "components": comps, "notes": []}
    (d / f".ai-workflow/build/ui/{bid}/plan.json").write_text(json.dumps(up, ensure_ascii=False, indent=2))
    return pb(d, "ui-plan-validate", "--batch", bid)


def start_ui_batch(d, bid) -> str:
    code, v = ui_plan(d, bid)
    assert code == 0, v
    code, out = pb(d, "batch-start", "--batch", bid, "--owner", "t")
    if out.get("error") == "risk_confirmation_required":
        code, out = pb(d, "batch-start", "--batch", bid, "--owner", "t", "--confirm-risk", "--note", "위험 범위 확인(시뮬레이션)")
    assert code == 0, out
    return out["lock_id"]


def finish_ui_batch(d, bid, lock, files: dict, states, avail=True) -> tuple[int, dict]:
    for rel, text in files.items():
        BC.w(d, rel, text)
    for t in [x for x, s in bstate(d)["batches"][bid]["run"]["tasks"].items() if s["status"] != "done"]:
        P.ok(pb, d, "task-done", "--batch", bid, "--task", t, "--lock", lock)
    P.ok(pb, d, "batch-submit", "--batch", bid, "--lock", lock)
    browser(d, states)
    return pb(d, "verify", "--batch", bid, *(("--available", "browser") if avail else ()))


def run_ui_batch(d, bid, files: dict, avail=True) -> tuple[int, dict]:
    lock = start_ui_batch(d, bid)
    states = [s for sid in plan_screens(d, bid) for s in SCREEN_STATES[sid]]
    return finish_ui_batch(d, bid, lock, files, states, avail)


def plan_screens(d, bid) -> list[str]:
    return {b["id"]: b for b in json.loads((d / "docs/build/implementation-plan.json").read_text())["batches"]}[bid].get("screens") or []


def approve_ui(d, bid, note):
    rv = P.ok(pb, d, "ui-review", "--batch", bid)
    return P.ok(pb, d, "approve", "batch", "--batch", bid, "--review", rv["review_id"], "--by", "운영 담당(시뮬레이션)", "--note", note)


def setup(root: Path) -> tuple[Path | None, bool]:
    d, ok_ = F.approved_project(root, "club-direct")
    if not ok_:
        return d, False
    F.ok(d, "change", "enable", "--confirm", "--note", "변경 요청 기능 켜기(시뮬레이션)")
    for pkg in ("src/common/__init__.py", "src/login/__init__.py", "src/round/__init__.py", "src/me/__init__.py", "tests/__init__.py"):
        BC.w(d, pkg, "")
    BC.w(d, "tools/run_tests.py", VT.RUNNER)
    BC.w(d, "tools/fake_browser.py", UE.FAKE_BROWSER)
    gi = d / ".gitignore"
    gi.write_text((gi.read_text() if gi.is_file() else "") + "tools/browser-scenario.json\n")
    DC.commit(d, "code + enable (user)")
    P.ok(pb, d, "init")
    (d / "docs/build/build-profile.toml").write_text(PROFILE)
    (d / "docs/build/implementation-plan.json").write_text(json.dumps(plan_doc(), ensure_ascii=False, indent=2) + "\n")
    P.ok(pb, d, "submit", "plan")
    P.ok(pb, d, "approve", "plan", "--revision", "1", "--note", "구현 계획 승인(시뮬레이션)")
    DC.commit(d, "plan (user)")
    code, out = run_ui_batch(d, "B1", {"src/login/login.py": BC.LOGIN, "src/common/button.py": BUTTON, "tests/test_login.py": BC.T_LOGIN})
    assert code == 0, out
    P.BCcommit(d, "B1 (user)")
    code, out = run_ui_batch(d, "B2", {"src/round/round.py": BC.ROUND, "src/round/court_card.py": COURT, "tests/test_round.py": BC.T_ROUND})
    assert code == 0, out
    for c, (path, export) in CMP_FILES.items():
        P.ok(pb, d, "ui-map", "register", "--cmp", c, "--source", "built", "--batch", {"CMP-001": "B1", "CMP-002": "B2"}[c], "--path", path, "--export", export)
    for bid in ("B1", "B2"):  # 대응표 등록은 화면 입력(컴포넌트 대응)이 바뀐 것 → 다시 검증
        assert ui_plan(d, bid)[0] == 0
        browser(d, [s for sid in plan_screens(d, bid) for s in SCREEN_STATES[sid]])
        code, out = pb(d, "verify", "--batch", bid, "--available", "browser")
        assert code == 0, out
    P.BCcommit(d, "B1 B2 (user)")
    code, out = run_ui_batch(d, "B3", {"src/me/page.py": ME_PAGE, "tests/test_me.py": T_ME})
    assert code == 0, out
    for bid in ("B1", "B2", "B3"):
        approve_ui(d, bid, f"{bid} 화면 최종 승인(픽스처 시뮬레이션)")
    P.BCcommit(d, "batches approved (user)")
    return d, True


# ================================================================ 공통 흐름 도우미
ALL_STATES = [s for v in SCREEN_STATES.values() for s in v]
UI_BATCHES = ("B1", "B2", "B3")


def contract(root, name, purpose, **over):
    c = {"purpose": purpose, "policy": over.pop("policy", "기능·정보·흐름 유지"), "ids": {"add": [], "modify": [], "remove": []}, "keep": ["기존 승인 동작"],
         "design": {"units": [], "screens": [], "files": []}, "build": {"rework": [], "regression": []}, "files": [],
         "tests": {"remove": [], "modify": [], "add": []}, "risky_ops": [], "verification": ["엔진 기본 검증"]}
    c.update(over)
    return P.contract(root, name, **c)


def open_pkg(d, root, name, purpose, **over) -> tuple[str, dict]:
    """계약 초안 → open → 승인 전 보강(fill_hint의 review·risky_ops — 사용자 개입 아님) → 승인 가능한 계약."""
    code, out = pc(d, "open", "--contract", contract(root, name, purpose, **over))
    assert code == 0, out
    pid = out["id"]
    hint = out.get("fill_hint") or {}
    if not out["approvable"] or out.get("risk_warnings"):
        if hint.get("review"):
            over = dict(over, review=sorted(set(over.get("review") or []) | set(hint["review"])))
        if hint.get("risky_ops"):
            over = dict(over, risky_ops=sorted(set(over.get("risky_ops") or []) | set(hint["risky_ops"])))
        code, out = pc(d, "amend-contract", "--id", pid, "--contract", contract(root, name + "-r2", purpose, **over), "--reason", "승인 전 보강")
        assert code == 0, out
    return pid, out


def approve_contract(d, pid, asks):
    return P.ok(pc, d, "approve-contract", "--id", pid, "--note", asks.user("contract", f"{pid} 변경 계약 승인(시뮬레이션)"))


def edit(d, rel, fn):
    p = d / rel
    p.write_text(fn(p.read_text()))


def insert_in_block(text: str, heading: str, line: str) -> str:
    i = text.index(heading)
    j = text.index("\n", i) + 1
    return text[:j] + line + "\n" + text[j:]


def design_cr(d, pid, edits: dict) -> tuple[str, dict, dict, float]:
    import time
    o = P.ok(pd, d, "change", "open", "--package", pid)
    cid = o["id"]
    for rel, fn in edits.items():
        edit(d, rel, fn)
    t0 = time.time()
    code, v = pd(d, "change", "verify", "--id", cid)
    dt = time.time() - t0
    assert code == 0, v
    P.ok(pd, d, "change", "submit", "--id", cid)
    return cid, o, v, dt


def rework(d, bid, files: dict, avail=True) -> tuple[int, dict]:
    lock = start_ui_batch(d, bid)
    return finish_ui_batch(d, bid, lock, files, [s for sid in plan_screens(d, bid) for s in SCREEN_STATES[sid]], avail)


def regress(d, pid, avail=True) -> tuple[int, dict]:
    """영향 배치 회귀: 승인 문서가 바뀌어 UI Brief가 달라진 배치는 UI Plan을 다시 맞추고(엔진 안내 그대로), 브라우저 환경과 함께 전체 회귀."""
    for bid in UI_BATCHES:
        if bstate(d)["batches"][bid]["status"] not in ("in_progress", "paused", "failed"):
            assert ui_plan(d, bid)[0] == 0
    browser(d, ALL_STATES)
    return pc(d, "regression", "--id", pid, *(("--available", "browser") if avail else ()))


def finish(d, pid, asks, avail=True):
    code, reg = regress(d, pid, avail)
    assert code == 0, reg
    code, sf = pc(d, "submit-final", "--id", pid)
    assert code == 0, sf
    code, out = pc(d, "approve-final", "--id", pid, "--note", asks.user("final", f"{pid} 결과 확인, 최종 통합 승인(시뮬레이션)"))
    return code, out, sf


def post_ok(d) -> tuple[bool, dict]:
    c1, o1 = pd(d, "check")
    c2, o2 = pb(d, "check")
    c3, _ = pc(d, "gate")
    stale = {k: v["status"] for k, v in (o2.get("batches") or {}).items() if v["status"] in ("stale", "outdated")}
    return (c1 == 0 and c2 == 0 and o2["plan"]["status"] == "approved" and c3 == 0 and not stale,
            {"design": o1.get("cross_verify"), "plan": o2.get("plan"), "error": o2.get("error"), "stale": stale})


def preview_diff(d, since: str) -> list[str]:
    return [x for x in subprocess.run(["git", "diff", "--name-only", since, "--", "design-preview"], cwd=d, capture_output=True, text=True).stdout.splitlines() if x] + \
        [x for x in subprocess.run(["git", "status", "--porcelain", "--", "design-preview"], cwd=d, capture_output=True, text=True).stdout.splitlines() if x]


def head(d) -> str:
    return subprocess.run(["git", "rev-parse", "HEAD"], cwd=d, capture_output=True, text=True).stdout.strip()


def vbasis(d) -> dict:
    import pd_change as CH
    return CH.visual_basis(dstate(d))


def last_amd(d) -> dict:
    return dstate(d)["changes"]["chain"][-1]


def checks_of(v) -> set[str]:
    return {c["name"] for c in v.get("checks", [])}


S03 = "## SCR-003: 마이페이지"
ME_HEADER = ("from common.button import button\n\n\ndef page(user):\n"
             "    return '<header class=page-header><h1>마이페이지</h1></header>' + f'<section class=card><p>{user}</p></section>' + button('로그아웃', 'ghost')\n")
ME_ICON = ME_HEADER.replace("button('로그아웃', 'ghost')", "button('⎋ 로그아웃', 'icon')").replace("class=card", "class=\"card gap-md\"")


# ================================================================ 정상 시나리오(승인 2회)
def d1_direct_header(d, root):
    """Type C 단일 화면: 마이페이지 헤더를 공통 헤더 패턴·기존 카드 스타일로 통일(Direct)."""
    asks = P.Asks()
    h0 = head(d)
    pid, op = open_pkg(d, root, "d1", "마이페이지(SCR-003) 헤더를 공통 페이지 헤더 패턴으로, 정보 묶음을 기존 카드 스타일로 통일",
                       design={"units": [], "screens": ["SCR-003"], "files": [], "path": "direct",
                               "path_reason": "기존 디자인 시스템(헤더 패턴·카드 스타일·CMP-001 버튼)만 사용, 시안 불필요"},
                       build={"rework": ["B3"], "regression": []}, files=["src/me/**", "tests/test_me.py"])
    dp = op.get("design_path") or {}
    check("D1a 계약: 디자인 실행 경로 direct(적합 — 막는 사실 없음), 계약 문서에 생략·유지 검증 표시",
          dp.get("effective") == "direct" and dp.get("direct_eligible") and op["approvable"]
          and "Direct" in (d / f"docs/changes/{pid}.md").read_text() and "생략: design-preview" in (d / f"docs/changes/{pid}.md").read_text(), op)
    approve_contract(d, pid, asks)
    cid, o, v, dt_direct = design_cr(d, pid, {"docs/design/02-screens.md": lambda t: insert_in_block(t, S03, "- 헤더: 공통 페이지 헤더 패턴, 정보는 기존 카드 스타일")})
    check("D1b 패키지 디자인 변경(direct): 문서만 수정, 프리뷰 검사·빌드·실측 없음(화면 실측은 제품으로 미룸)",
          o.get("design_path") == "direct" and not ({"preview_check", "preview_build", "screen_verification"} & checks_of(v))
          and F.state(d)["changes"]["items"][cid]["verification"]["screen_verification"]["status"] == "deferred_to_product", (o.get("next"), v))
    code, vb = rework(d, "B3", {"src/me/page.py": ME_HEADER})
    check("D1c 제품 코드 직접 구현 → 제품 화면 실측(브라우저 E2: 모바일·데스크톱)", code == 0 and bstate(d)["batches"]["B3"]["verification"]["ui"]["browser"]["status"] == "passed", vb)
    code, out, sf = finish(d, pid, asks)
    ok_, why = post_ok(d)
    vbs = vbasis(d)
    amd = last_amd(d)
    check("D1d 최종 묶음: 경로 direct, SCR-003 시각 기준 = 제품(배치 B3·실행 ID·상태·뷰포트), 사용자 승인 2회로 finalize",
          code == 0 and out["status"] == "approved" and sf["show_user"]["design"].get("path") == "direct"
          and (sf["show_user"]["design"].get("visual_basis") or {}).get("SCR-003", {}).get("batch") == "B3"
          and set(sf["show_user"]["design"]["visual_basis"]["SCR-003"]["viewports"]) == {"mobile", "desktop"} and asks.n == 2, (out, sf.get("show_user", {}).get("design"), asks.log))
    check("D1e 공식 디자인 기준: 패치(digest 체인)에 design_path·visual_basis 기록, SCR-003 시각 기준 product, 프리뷰 파일 변경 0개, 완료 후 디자인·계획·배치 정상",
          amd.get("design_path") == "direct" and amd.get("package") == pid and vbs.get("SCR-003", {}).get("source") == "product"
          and not preview_diff(d, h0) and ok_, (amd.get("visual_basis"), vbs, preview_diff(d, h0), why))
    EVIDENCE["asks"]["D1"] = asks.n
    EVIDENCE["work"]["direct"] = {"preview_files_changed": len(preview_diff(d, h0)), "design_verify_seconds": round(dt_direct, 2),
                                  "design_verify_checks": sorted(checks_of(v)), "changed": sf["show_user"]["changed_artifacts"]}
    P.BCcommit(d, f"{pid} (user)")
    return pid


def d4_stale_preview_guard(d):
    """Direct 공식화 이후: 낡은 프리뷰가 최신 기준으로 쓰이지 않음(Brief 표시·UI Plan visual_ref 차단)."""
    code, st = pd(d, "status")
    vb_status = ((st.get("changes") or {}).get("visual_basis")) or {}
    code, br = pb(d, "ui-brief", "--batch", "B3")
    brief = json.loads((d / ".ai-workflow/build/ui/B3/brief.json").read_text())
    check("D4a 디자인 상태·UI Brief가 SCR-003 시각 기준을 제품으로 표시(Brief digest는 그대로 — 검증 기록 유지)",
          vb_status.get("SCR-003", {}).get("source") == "product"
          and (brief.get("visual_basis") or {}).get("screens", {}).get("SCR-003", {}).get("source") == "product"
          and bstate(d)["batches"]["B3"]["status"] == "approved", (vb_status, brief.get("visual_basis")))
    code, v = ui_plan(d, "B3", visual_ref="design-preview/src/screens/SCR-003.tsx")
    check("D4b 낡은 프리뷰를 시각 기준(visual_ref)으로 쓰는 UI Plan은 거부(preview_superseded)", code == 2 and any("preview_superseded" in e for e in v["errors"]), v)
    code, v = ui_plan(d, "B3")
    check("D4c 시각 기준을 바로잡으면 UI Plan 검증 통과", code == 0, v)


def d2_followup_icon(d, root):
    """같은 화면 후속 패키지: 기존 토큰·컴포넌트로 아이콘·여백 변경(문서 변경 없음) + finalize 중단·재실행."""
    asks = P.Asks()
    prev = vbasis(d)["SCR-003"]["package"]
    pid, op = open_pkg(d, root, "d2", "마이페이지 로그아웃 아이콘 교체·카드 여백을 기존 간격 토큰으로 정리",
                       design={"units": [], "screens": ["SCR-003"], "files": [], "path": "direct"},
                       build={"rework": ["B3"], "regression": []}, files=["src/me/**"])
    approve_contract(d, pid, asks)
    cid, o, v, _ = design_cr(d, pid, {})
    check("D2a 문서 변경이 없는 Direct 디자인 변경도 검증·제출(no_changes로 막지 않음 — 시각 기준 전환만 기록)",
          F.state(d)["changes"]["items"][cid]["status"] == "awaiting_confirmation", v)
    code, vb = rework(d, "B3", {"src/me/page.py": ME_ICON})
    assert code == 0, vb
    os.environ["PC_SIMULATE_FAIL_AT"] = "design"
    code, out, sf = finish(d, pid, asks)
    os.environ.pop("PC_SIMULATE_FAIL_AT")
    stopped = code == 2 and cstate(d)["packages"][pid]["status"] == "finalizing" and pc(d, "gate")[0] == 2
    n_before = len(dstate(d)["changes"]["chain"])
    code, out = pc(d, "resume", "--id", pid)
    code2, out2 = pc(d, "finalize", "--id", pid)
    chain = dstate(d)["changes"]["chain"]
    ok_, why = post_ok(d)
    check("D9 finalize 중단(design 직전) → 공식 게이트 차단 → resume으로 마무리, 재실행해도 패치 1개(멱등)",
          stopped and code == 0 and out["status"] == "approved" and code2 == 0 and len(chain) == n_before + 1
          and sum(1 for a in chain if a.get("package") == pid) == 1, (out, out2))
    vbs = vbasis(d)
    check("D2b 후속 Direct 패키지: SCR-003 시각 기준이 최신 패키지로 갱신(이전 전환 이력은 체인에 보존), 사용자 승인 2회, 완료 후 정상",
          vbs["SCR-003"]["package"] == pid and prev != pid and any((a.get("visual_basis") or {}).get("SCR-003", {}).get("package") == prev for a in chain)
          and asks.n == 2 and ok_, (vbs, why, asks.log))
    EVIDENCE["asks"]["D2"] = asks.n
    P.BCcommit(d, f"{pid} (user)")


BUTTON2 = BUTTON.replace("<button class={tone}>", "<button class=\"{tone} radius-md\">")


def d6_shared_component(d, root):
    """공용 컴포넌트(CMP-001 버튼) 스타일 변경 → 그 컴포넌트를 쓰는 화면(SCR-001·SCR-003) 제품 실측·영향 배치 회귀."""
    asks = P.Asks()
    b3_appr = len(bstate(d)["batches"]["B3"].get("approvals") or [])
    pid, op = open_pkg(d, root, "d6", "공통 버튼(CMP-001) 모서리를 기존 radius.md 토큰으로 통일",
                       design={"units": [], "screens": ["SCR-001", "SCR-003"], "files": [], "path": "direct"},
                       build={"rework": ["B1"], "regression": ["B3"]}, files=["src/common/**"])
    approve_contract(d, pid, asks)
    design_cr(d, pid, {})
    code, vb = rework(d, "B1", {"src/common/button.py": BUTTON2})
    assert code == 0, vb
    code, out, sf = finish(d, pid, asks)
    ok_, why = post_ok(d)
    vbs = vbasis(d)
    b3 = bstate(d)["batches"]["B3"]
    check("D6 공용 컴포넌트(CMP-001) 변경: 그 컴포넌트를 쓰는 화면 배치(B3)는 회귀 범위로 제품 실측(재작업 없음), 두 화면 시각 기준 product(B1·B3), "
          "B3는 패키지 최종 승인으로 기록, 승인 2회",
          code == 0 and sf["show_user"]["batches"].get("B3", {}).get("scope") == "regression"
          and vbs.get("SCR-001", {}).get("batch") == "B1" and vbs.get("SCR-003", {}).get("batch") == "B3"
          and b3["status"] == "approved" and len(b3["approvals"]) == b3_appr + 1 and b3["approvals"][-1].get("package") == pid
          and asks.n == 2 and ok_,
          (out, sf.get("show_user", {}).get("batches"), vbs, why, asks.log))
    EVIDENCE["asks"]["D6"] = asks.n
    P.BCcommit(d, f"{pid} (user)")


def bump_planning(d, rev, edit05=None):
    for f in P.PLANNING:
        p = d / f
        t = re.sub(r"^revision: \d+$", f"revision: {rev}", p.read_text(), count=1, flags=re.M)
        if edit05 and f.endswith("05-acceptance-criteria.md"):
            t = edit05(t)
        p.write_text(t)


def planning_rev(d) -> int:
    ys = (d / ".ai-workflow/state.yaml").read_text()
    return int(re.search(r"^  planning:\n(?:.*\n)*?    revision: (\d+)", ys, re.M).group(1))


T_ME_SUMMARY = T_ME + '''
    def test_summary(self):
        """[AC-005] [SCR-003-ST1] 마이페이지에 최근 활동 요약이 보인다"""
        self.assertIn("최근 활동", page("u"))
'''


def d3_feature_direct(d, root):
    """Type E 기능 추가(AC-005 마이페이지 최근 활동 요약)를 기존 카드·버튼 패턴으로 Direct 구현."""
    asks = P.Asks()
    h0 = head(d)
    rev = planning_rev(d) + 1
    pid, op = open_pkg(d, root, "d3", "마이페이지에 최근 활동 요약 표시(AC-005) — 기존 카드 스타일로", policy="회원은 마이페이지에서 최근 활동 요약을 본다",
                       ids={"add": ["AC-005"], "modify": [], "remove": []},
                       design={"units": [], "screens": ["SCR-003"], "files": ["docs/design/05-design-traceability.md"], "path": "direct"},
                       build={"rework": ["B3"], "regression": []}, files=["src/me/**", "tests/test_me.py"],
                       tests={"remove": [], "modify": [], "add": [{"ac": "AC-005", "paths": ["tests/test_me.py"]}]})
    check("D3a Type E 기능 추가도 기존 디자인 시스템으로 구현 가능하면 direct 적합", (op.get("design_path") or {}).get("direct_eligible") and op["approvable"], op)
    approve_contract(d, pid, asks)
    bump_planning(d, rev, edit05=lambda t: t + "### AC-005: 마이페이지에 최근 활동 요약을 보여 준다\n- **추적 대상**: US-003\n")
    P.ok(pc, d, "snapshot-planning", "--id", pid)
    tr = "docs/design/05-design-traceability.md"
    design_cr(d, pid, {"docs/design/02-screens.md": lambda t: insert_in_block(t, S03, "- 정보: 최근 활동 요약(기존 카드 스타일)"),
                       tr: lambda t: t.replace("| AC-004 |", "| AC-005 | SCR-003-ST1 | 최근 활동 요약 |\n| AC-004 |", 1)})
    plan = json.loads((d / "docs/build/implementation-plan.json").read_text())
    plan["scope"]["include"] = sorted(set(plan["scope"].get("include") or []) | {"US-003"})  # 마이페이지(Should) 스토리의 새 AC를 이번 범위에
    b3 = next(b for b in plan["batches"] if b["id"] == "B3")
    b3["acs"] = ["AC-005"]
    b3["test_plan"] = [{"ac": "AC-005", "kind": "unit"}]
    b3["tasks"][0]["refs"] = ["SCR-003", "AC-005"]
    (d / "docs/build/implementation-plan.json").write_text(json.dumps(plan, ensure_ascii=False, indent=2) + "\n")
    P.ok(pc, d, "snapshot-plan", "--id", pid)
    code, vb = rework(d, "B3", {"src/me/page.py": ME_ICON.replace("+ button(", "+ '<section class=card>최근 활동 3건</section>' + button("),
                                "tests/test_me.py": T_ME_SUMMARY})
    assert code == 0, vb
    code, out, sf = finish(d, pid, asks)
    ok_, why = post_ok(d)
    b = bstate(d)
    check("D3b Type E Direct: 기획 개정·디자인 문서·계획 개정·제품 구현·실측·회귀 → finalize(기획·계획 공식 승인, B3 승인), 프리뷰 변경 없음, 승인 2회",
          code == 0 and out["status"] == "approved" and b["plan"]["status"] == "approved" and b["batches"]["B3"]["status"] == "approved"
          and vbasis(d).get("SCR-003", {}).get("package") == pid and not preview_diff(d, h0) and asks.n == 2 and ok_, (out, why, asks.log))
    EVIDENCE["asks"]["D3"] = asks.n
    P.BCcommit(d, f"{pid} (user)")


SCR3_TSX = "design-preview/src/screens/SCR-003.tsx"


def d7_preview_resync(d, root):
    """기존 Preview 경로 + 낡은 프리뷰 덮어쓰기 차단(preview_superseded) → preview_resync(기술적 개정, 승인 승계) → 시각 기준 preview 복귀."""
    import time
    asks = P.Asks()
    pid, op = open_pkg(d, root, "d7", "마이페이지 새 레이아웃을 프리뷰로 먼저 확인(복잡한 정보 배치)",
                       design={"units": [], "screens": ["SCR-003"], "files": [], "path": "preview"},
                       build={"rework": [], "regression": ["B3"]}, files=[])
    approve_contract(d, pid, asks)
    cid = P.ok(pd, d, "change", "open", "--package", pid)["id"]
    edit(d, SCR3_TSX, lambda t: t.replace("<h1>", "<h1 data-layout=\"v2\">", 1) if "<h1>" in t else t + "\n// layout v2\n")
    code, v = pd(d, "change", "verify", "--id", cid)
    check("X6a Direct로 기준이 옮겨진 화면(SCR-003)의 낡은 프리뷰 수정 → preview_superseded로 멈춤(최신 승인 디자인 덮어쓰기 방지)",
          code == 2 and v.get("error") == "preview_superseded", v)
    c2 = contract(root, "d7-r2", "마이페이지 새 레이아웃을 프리뷰로 먼저 확인(복잡한 정보 배치)",
                  design={"units": [], "screens": ["SCR-003"], "files": [], "path": "preview", "preview_resync": ["SCR-003"]},
                  build={"rework": [], "regression": ["B3"]}, files=[], review=(op.get("fill_hint") or {}).get("review") or [])
    cur = cstate(d)["packages"][pid]["contract"]["scope"]
    if cur.get("review"):
        j = json.loads(c2.read_text())
        j["review"] = cur["review"]
        c2.write_text(json.dumps(j, ensure_ascii=False))
    code, am = pc(d, "amend-contract", "--id", pid, "--contract", c2, "--reason", "프리뷰를 최신 제품 기준으로 다시 맞춤(preview_resync)")
    check("X6b 프리뷰를 최신 기준으로 다시 맞춘다는 선언(preview_resync)은 기술적 개정 — 이전 승인 승계(사용자 재승인 없음)",
          code == 0 and am.get("approval_carried") is True, am)
    t0 = time.time()
    code, v = pd(d, "change", "verify", "--id", cid)
    dt = time.time() - t0
    check("D7a Preview 경로: 프리뷰 검사·빌드·영향 화면 실측 그대로", code == 0 and {"preview_check", "preview_build", "screen_verification"} <= checks_of(v), v)
    P.ok(pd, d, "change", "submit", "--id", cid)
    code, out, sf = finish(d, pid, asks)
    ok_, why = post_ok(d)
    check("D7b preview_resync 공식화 → SCR-003 시각 기준이 다시 preview(전환 이력 보존), 사용자 승인 2회, 완료 후 정상",
          code == 0 and "SCR-003" not in vbasis(d) and (last_amd(d).get("visual_basis") or {}).get("SCR-003", {}).get("source") == "preview"
          and asks.n == 2 and ok_, (out, vbasis(d), why, asks.log))
    EVIDENCE["asks"]["D7"] = asks.n
    EVIDENCE["work"]["preview"] = {"preview_files_changed": 1, "design_verify_seconds": round(dt, 2), "design_verify_checks": sorted(checks_of(v))}
    P.BCcommit(d, f"{pid} (user)")


SCR2_TSX = "design-preview/src/screens/SCR-002.tsx"


def d8_exploration_and_legacy(d, root):
    """Exploration 경로(명시)와 경로를 적지 않은 기존 계약(하위 호환)이 기존 Preview 흐름 그대로 끝남."""
    for name, path in (("d8", "exploration"), ("d10", None)):
        asks = P.Asks()
        des = {"units": [], "screens": ["SCR-002"], "files": []}
        if path:
            des["path"] = path
        pid, op = open_pkg(d, root, name, f"대진 화면 제목 표현 정리({path or '경로 미기재'})", design=des, build={"rework": [], "regression": ["B2"]}, files=[])
        approve_contract(d, pid, asks)
        cid, o, v, _ = design_cr(d, pid, {SCR2_TSX: lambda t: t + f"\n// {name}\n"})
        code, out, sf = finish(d, pid, asks)
        ok_, why = post_ok(d)
        amd = last_amd(d)
        if path:
            check("D8 Exploration 경로: 프리뷰 검증 그대로(direct 제약 없음), 묶음·패치에 경로 기록, 시각 기준 전환 없음, 승인 2회",
                  code == 0 and {"preview_build", "screen_verification"} <= checks_of(v) and sf["show_user"]["design"].get("path") == "exploration"
                  and amd.get("design_path") == "exploration" and not amd.get("visual_basis") and asks.n == 2 and ok_, (out, sf.get("show_user", {}).get("design"), why))
        else:
            check("D10 경로를 적지 않은 기존 계약: 기존 동작(preview) 그대로, 묶음·패치·CR 형식 불변(design_path·visual_basis 키 없음), 승인 2회",
                  code == 0 and "path" not in sf["show_user"]["design"] and "design_path" not in amd and "visual_basis" not in amd
                  and "design_path" not in F.state(d)["changes"]["items"][cid] and asks.n == 2 and ok_, (out, amd.keys(), why))
        EVIDENCE["asks"][name.upper()] = asks.n
        P.BCcommit(d, f"{pid} (user)")


# ================================================================ 차단 시나리오
def blocked(d, root):
    asks = P.Asks()
    # X3a 승인되지 않은 전역 토큰 변경을 direct로: 계약 단계에서 승인 불가
    code, out = pc(d, "open", "--contract", contract(root, "x3", "브랜드 색 변경", design={"units": ["tokens"], "screens": ["SCR-003"], "files": [], "path": "direct"},
                                                       build={"rework": ["B3"], "regression": []}, files=["src/me/**"]))
    check("X3a 전역 토큰 변경을 direct로 계약 → 승인 불가(gaps.design_path), 보강 안내는 preview",
          code == 0 and not out["approvable"] and out["gaps"].get("design_path") and out["fill_hint"].get("design.path") == "preview", out)
    P.ok(pc, d, "abandon", "--id", out["id"], "--reason", "테스트 종료")
    pid, op = open_pkg(d, root, "x1", "마이페이지 헤더 색 조정(Direct)", design={"units": [], "screens": ["SCR-003"], "files": [], "path": "direct"},
                       build={"rework": ["B3"], "regression": []}, files=["src/me/**"])
    approve_contract(d, pid, asks)
    cid = P.ok(pd, d, "change", "open", "--package", pid)["id"]
    # X7 Direct 경로 초과: 프리뷰 수정
    orig = (d / SCR3_TSX).read_text()
    edit(d, SCR3_TSX, lambda t: t + "\n// direct에서 프리뷰 수정\n")
    code, v = pd(d, "change", "verify", "--id", cid)
    code2, ck = pc(d, "check", "--id", pid)
    check("X7a Direct 진행 중 프리뷰 수정 → design_path_exceeded로 멈춤, 패키지 범위 검사도 계약 밖(escalated)",
          code == 2 and v.get("error") == "design_path_exceeded" and code2 == 2 and SCR3_TSX in (ck.get("items") or {}).get("out_of_scope", []), (v, ck))
    (d / SCR3_TSX).write_text(orig)
    c_pre = contract(root, "x1-pre", "마이페이지 헤더 색 조정(Direct)", design={"units": [], "screens": ["SCR-003"], "files": [], "path": "preview"},
                     build={"rework": ["B3"], "regression": []}, files=["src/me/**"], review=cstate(d)["packages"][pid]["contract"]["scope"].get("review") or [])
    code, am = pc(d, "amend-contract", "--id", pid, "--contract", c_pre, "--reason", "경로 재평가: 프리뷰 확인 필요")
    check("X7b 경로 재평가 direct → preview(검증 강화)는 기술적 개정 — 승인 승계", code == 0 and am.get("approval_carried") is True, am)
    c_dir = contract(root, "x1-dir", "마이페이지 헤더 색 조정(Direct)", design={"units": [], "screens": ["SCR-003"], "files": [], "path": "direct"},
                     build={"rework": ["B3"], "regression": []}, files=["src/me/**"], review=cstate(d)["packages"][pid]["contract"]["scope"].get("review") or [])
    code, am = pc(d, "amend-contract", "--id", pid, "--contract", c_dir, "--reason", "다시 direct")
    check("X7c 승인 없이 preview → direct로 바꾸기(프리뷰 검증 생략)는 실질적 개정 — 승인 승계 거부, 새 사용자 승인 필요",
          code == 0 and am.get("approval_carried") is False and am["status"] == "awaiting_contract_approval"
          and any("preview → direct" in x for x in am.get("substantive_changes") or []), am)
    P.ok(pc, d, "approve-contract", "--id", pid, "--note", asks.user("contract", f"{pid} 개정 계약(direct 복귀) 승인(시뮬레이션)"))
    # X2 계약 밖 화면 변경 / X3b 승인되지 않은 토큰 표 변경
    for name, rel, fn, want in (("X2 계약 밖 화면(SCR-002) 문서 변경 → contract_scope_exceeded", "docs/design/02-screens.md",
                                 lambda t: insert_in_block(t, "## SCR-002: 대진", "- 계약 밖 변경"), "contract_scope_exceeded"),
                                ("X3b direct 진행 중 승인되지 않은 전역 토큰(04 토큰 표) 추가·변경 → 계약 밖(tokens 없음)으로 멈춤", "docs/design/04-ui-system.md",
                                 lambda t: t + "\n## 디자인 토큰\n| 토큰 | 값 | 용도 |\n|---|---|---|\n| color.accent | #123456 | 강조 |\n", "contract_scope_exceeded"),
                                ("X8 direct 진행 중 새 공통 컴포넌트(04 CMP-003) 추가 → design_path_exceeded(기존 디자인 시스템 밖 — preview로 재평가)",
                                 "docs/design/04-ui-system.md", lambda t: t + "### CMP-003: 페이지 헤더\n- **용도**: 화면 머리글\n", "design_path_exceeded")):
        orig = (d / rel).read_text()
        edit(d, rel, fn)
        changed = (d / rel).read_text() != orig
        code, v = pd(d, "change", "verify", "--id", cid)
        check(name, changed and code == 2 and v.get("error") == want, (changed, v))
        (d / rel).write_text(orig)
    # X1 제품 화면 실측 없이 최종 승인 시도
    P.ok(pd, d, "change", "verify", "--id", cid)
    P.ok(pd, d, "change", "submit", "--id", cid)
    code, vb = rework(d, "B3", {"src/me/page.py": (d / "src/me/page.py").read_text().replace("page-header", "page-header tone-strong")}, avail=False)
    code_r, reg = regress(d, pid, avail=False)
    code, sf = pc(d, "submit-final", "--id", pid)
    check("X1 브라우저 미실행(browser_pending)으로 제품 화면 실측 없이 Direct 최종 묶음 시도 → final_not_ready(direct_product_unverified)",
          code == 2 and any("direct_product_unverified" in p and "SCR-003" in p for p in sf.get("problems", [])), sf)
    code_r, reg = regress(d, pid, avail=True)
    code, sf = pc(d, "submit-final", "--id", pid)
    check("X1b 제품 화면을 실제로 실측하면(verify --available browser) 같은 패키지가 최종 묶음 제출 가능", code == 0, sf)
    # X4 제출 이후 제품 코드 변조
    edit(d, "src/me/page.py", lambda t: t.replace("tone-strong", "tone-weak"))
    code, out = pc(d, "approve-final", "--id", pid, "--note", "최종 승인(시뮬레이션)")
    check("X4 최종 묶음 제출 이후 제품 코드 변조 → approve-final 거부(changed_since_final_submit)", code == 2 and out["error"] == "changed_since_final_submit", out)
    # X5 검증 기준 완화
    c_weak = contract(root, "x1-weak", "마이페이지 헤더 색 조정(Direct)", design={"units": [], "screens": ["SCR-003"], "files": [], "path": "direct"},
                      build={"rework": ["B3"], "regression": []}, files=["src/me/**"], verification=[],
                      review=cstate(d)["packages"][pid]["contract"]["scope"].get("review") or [])
    st_ = cstate(d)["packages"][pid]["status"]
    if st_ == "awaiting_final_approval":
        check("X5 (준비) 최종 승인 대기 패키지는 계약 개정 불가 — 실행 상태 복귀 후 검사", pc(d, "amend-contract", "--id", pid, "--contract", c_weak)[0] == 2)
    P.ok(pc, d, "abandon", "--id", pid, "--reason", "차단 시나리오 종료", "--restore")
    pid2, _ = open_pkg(d, root, "x5", "마이페이지 헤더 색 조정(Direct)", design={"units": [], "screens": ["SCR-003"], "files": [], "path": "direct"},
                       build={"rework": ["B3"], "regression": []}, files=["src/me/**"])
    approve_contract(d, pid2, asks)
    code, am = pc(d, "amend-contract", "--id", pid2, "--contract", c_weak, "--reason", "검증 줄이기")
    check("X5 Direct 계약의 검증 기준 완화 → 실질적 개정(승인 승계 거부)", code == 0 and am.get("approval_carried") is False, am)
    P.ok(pc, d, "abandon", "--id", pid2, "--reason", "차단 시나리오 종료", "--restore")
    for rel in ("src/me/page.py",):
        subprocess.run(["git", "checkout", "--", rel], cwd=d)
    code, out = pb(d, "check")
    check("X9 차단 시나리오 정리 후 공식 게이트·계획 정상(기존 승인 기록 불변)", pc(d, "gate")[0] == 0 and out["plan"]["status"] == "approved", out.get("plan"))
    P.BCcommit(d, "blocked scenarios cleanup (user)")


def main() -> int:
    root = TMP.mkdtemp("product-change-dpath-")
    units(root)
    if shutil.which("pnpm") is None or not any(Path(x).exists() for x in ("/Applications/Google Chrome.app", "/usr/bin/google-chrome", "/usr/bin/chromium")):
        skip("디자인 실행 경로 픽스처 흐름", "pnpm 또는 Chrome이 없어 프리뷰 빌드·화면 실측을 할 수 없습니다")
        return 0
    d, ok = setup(root)
    if not ok:
        skip("디자인 실행 경로 픽스처 흐름", "프리뷰 빌드 실패(환경)")
        return 0
    P.ok(pc, d, "enable", "--confirm", "--note", "변경 패키지 기능을 켭니다(시뮬레이션)")
    P.BCcommit(d, "enable change packages (user)")
    d1_direct_header(d, root)
    d4_stale_preview_guard(d)
    d2_followup_icon(d, root)
    d6_shared_component(d, root)
    d3_feature_direct(d, root)
    d7_preview_resync(d, root)
    d8_exploration_and_legacy(d, root)
    blocked(d, root)
    out = os.environ.get("PW_DESIGN_PATH_EVIDENCE")
    if out:
        Path(out).write_text(json.dumps(EVIDENCE, ensure_ascii=False, indent=2))
    print("EVIDENCE", json.dumps(EVIDENCE, ensure_ascii=False))
    bad = [r for r in results if not r[1]]
    print(f"\n{len(results) - len(bad)}/{len(results)} passed")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(TMP.run(main))
