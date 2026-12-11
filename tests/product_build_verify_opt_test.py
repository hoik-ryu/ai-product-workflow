#!/usr/bin/env python3
"""검증 실행·개발 생산성 최적화 검증(자체 완결형): 검증 기준은 그대로 두고 중복 실행·불필요한 무효화·중단·산출물을 줄였는지 확인합니다.

- 같은 회귀 실행 안 공유(runtime.toml [share]): 같은 코드·테스트·설정·의존성·환경이면 단계 한 번 실행, 배치별 AC·E3·UI 판정은 따로
- 증분 회귀: 유효한 패키지 기준 검증은 재사용, 바뀐 배치만 실행(--force는 전체)
- 배치 범위 UI 증거 digest: 다른 배치 코드만 바뀐 재검증은 기존 승인 유지
- 화면 단위 UI Brief 원천 해시: 다른 화면 문서만 바뀌면 이 배치 Brief·UI Plan 검증 유지(이전 형식 Brief는 이전 방식 그대로)
- 실행 환경 실패(사전 서비스 확인 실패) 분리: 상태·승인·재시도 횟수 불변 / 중단된 실행 감지(자동 재실행 없음) / 진행 표시
- 실행 환경 설정(워커 수 등)은 runtime.toml — 계획 승인과 분리 / 확인 실행(probe) 실패는 최종 재시도 한도와 분리
- 유예 검증(browser_pending)은 통과가 아님: gate 표시, 최종 UI 승인 차단 / 증거 정리(dry-run 기본, 승인·E3 근거 보존)

픽스처: 디자인 실행 경로 테스트의 픽스처(디자인 v2·프리뷰 승인 + UI 배치 3개 + 브라우저 대역)를 재사용합니다. 모든 승인 문장은 테스트 시뮬레이션입니다.
실행: python3 tests/product_build_verify_opt_test.py
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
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
EVIDENCE: dict = {}


def check(name, cond, detail=None):
    results.append((name, bool(cond), "" if cond else str(detail)[:1200]))
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else f"  -- {str(detail)[:1200]}"))


def skip(name, why):
    results.append((name, True, "SKIP"))
    print(f"SKIP {name}  -- {why}")


def runtime(d, text):
    (d / "docs/build/runtime.toml").write_text(text)


def ev_stats(d) -> dict:
    root = d / ".ai-workflow/build/evidence"
    files = [f for f in root.rglob("*") if f.is_file()]
    runs = [p for p in root.glob("*/runs/*") if p.is_dir()]
    return {"runs": len(runs), "bytes": sum(f.stat().st_size for f in files), "png": sum(1 for f in files if f.suffix == ".png"),
            "logs": sum(1 for f in files if f.suffix == ".log")}


def steps_exec(d, since_runs: set) -> dict:
    """새 실행들의 단계 실행 수(공유로 재사용한 단계 제외)."""
    out = {"unit": 0, "browser": 0, "shared": 0, "runs": 0}
    for p in (d / ".ai-workflow/build/evidence").glob("*/runs/*/run.json"):
        if p.parent.name in since_runs:
            continue
        out["runs"] += 1
        for s in json.loads(p.read_text())["steps"]:
            if s.get("shared_from"):
                out["shared"] += 1
            elif s.get("status") not in ("not_run", "env_failed"):
                out[s["name"]] = out.get(s["name"], 0) + 1
    return out


def run_ids(d) -> set:
    return {p.name for p in (d / ".ai-workflow/build/evidence").glob("*/runs/*")}


def regress(d, pid, *extra):
    for bid in X.UI_BATCHES:
        if X.bstate(d)["batches"][bid]["status"] not in ("in_progress", "paused", "failed"):
            assert X.ui_plan(d, bid)[0] == 0
    X.browser(d, X.ALL_STATES)
    return pc(d, "regression", "--id", pid, "--available", "browser", *extra)


# ================================================================ 시나리오
def s1_continuous(d, root):
    """연속 4건(카드 스타일·아이콘·헤더 여백·버튼 위치)을 한 계약에서 이어 작업 → 한 번 구현 검증 + 증분 회귀로 통합 검증. 이전 방식(--force 전체)과 비교."""
    asks = P.Asks()
    pid, op = X.open_pkg(d, root, "s1", "마이페이지 카드·아이콘·헤더 여백·버튼 위치 연속 정리", scale="light", scale_reason="기존 시스템 안 연속 소규모 변경",
                         design={"units": [], "screens": ["SCR-003"], "files": [], "path": "direct"},
                         build={"rework": ["B3"], "regression": []}, files=["src/me/**"], verification=["SCR-003 제품 실측"])
    X.approve_contract(d, pid, asks)
    b1_brief = json.loads((d / ".ai-workflow/build/ui/B1/brief.json").read_text())["digest"]
    X.design_cr(d, pid, {"docs/design/02-screens.md": lambda t: X.insert_in_block(t, X.S03, "- 헤더: 여백 넓게, 버튼 오른쪽")})
    code1, o1 = pb(d, "ui-brief", "--batch", "B1")
    code3, o3 = pb(d, "ui-brief", "--batch", "B3")
    check("V4 다른 화면(SCR-003) 문서만 바뀌면 B1 Brief·UI Plan 검증은 그대로(화면 단위 원천 해시), 바뀐 화면 배치(B3) Brief만 갱신",
          code1 == 0 and not o1["changed"] and o1["digest"] == b1_brief and code3 == 0 and o3["changed"], (o1.get("changed"), o3.get("changed")))
    lock = X.start_ui_batch(d, "B3")
    page = d / "src/me/page.py"
    quick = []
    for old, new in (("class=\"card gap-md\"", "class=\"card gap-md elevated\""), ("⎋ 로그아웃", "↪ 로그아웃"),
                     ("page-header", "page-header pad-lg"), ("button('↪ 로그아웃', 'icon')", "button('↪ 로그아웃', 'icon-end')")):
        t = page.read_text()
        page.write_text(t.replace(old, new) if old in t else t + f"# {new}\n")
        t0 = time.time()
        quick.append((pc(d, "check", "--id", pid)[0], round(time.time() - t0, 2)))  # 작은 변경 직후: 범위 검사만(빌드·브라우저·회귀 없음)
    before = run_ids(d)
    t0 = time.time()
    code, vb = X.finish_ui_batch(d, "B3", lock, {}, X.SCREEN_STATES["SCR-003"])
    assert code == 0, vb
    code, reg = regress(d, pid)
    new_sec = round(time.time() - t0, 1)
    new_cnt = steps_exec(d, before)
    check("V1a 연속 4건: 변경마다 범위 검사만(빠른 확인), 구현 검증 1회 + 증분 회귀(B3는 방금 검증 재사용, 영향 없는 B1·B2 실행 여부는 무효화 기준대로)",
          all(c == 0 for c, _ in quick) and code == 0 and "B3" in reg.get("reused", []), (quick, reg))
    before2 = run_ids(d)
    t0 = time.time()
    code2, reg2 = regress(d, pid, "--force")
    old_sec = round(time.time() - t0, 1)
    old_cnt = steps_exec(d, before2)
    check("V1b 이전 방식(전체 재실행 --force)은 모든 배치 실행 — 증분 회귀가 실행 수를 줄임", code2 == 0 and len(reg2["executed"]) == 3
          and len(reg["executed"]) < len(reg2["executed"]), (reg["executed"], reg2["executed"]))
    code, sf = pc(d, "submit-final", "--id", pid)
    code, out = pc(d, "approve-final", "--id", pid, "--note", asks.user("final", f"{pid} 최종 승인(시뮬레이션)"))
    check("V1c 연속 변경 패키지: 사용자 승인 2회로 finalize", code == 0 and asks.n == 2, out)
    EVIDENCE["continuous"] = {"incremental": {"seconds": new_sec, "steps": new_cnt, "executed_batches": reg["executed"], "reused": reg["reused"]},
                              "force_all": {"seconds": old_sec, "steps": old_cnt, "executed_batches": reg2["executed"]},
                              "quick_checks_seconds": [s for _, s in quick]}
    P.BCcommit(d, f"{pid} (user)")


def s2_shared(d, root):
    """여러 배치가 같은 전체 단위 테스트 명령을 쓰는 경우: 같은 회귀 실행 안에서 한 번만 실행, 배치별 AC 판정은 따로."""
    asks = P.Asks()
    runtime(d, '[share]\nsteps = ["unit"]\n')
    pid, _ = X.open_pkg(d, root, "s2", "대진 정렬 내부 정리", scale="light", build={"rework": ["B2"], "regression": []}, files=["src/round/**"],
                        verification=["B2 회귀"])
    X.approve_contract(d, pid, asks)
    code, vb = X.rework(d, "B2", {"src/round/round.py": X.BC.ROUND.replace("return sorted(players)", "return sorted(players, key=lambda p: p)")})
    assert code == 0, vb
    before = run_ids(d)
    code, reg = regress(d, pid, "--force")
    cnt = steps_exec(d, before)
    b = X.bstate(d)["batches"]
    check("V2a 같은 회귀 실행에서 전체 단위 테스트(unit) 1회 실행, 나머지 배치는 공유(shared_from) — 브라우저 단계는 배치별 실행",
          code == 0 and cnt["unit"] == 1 and cnt["shared"] == 2 and cnt["browser"] == 3, (cnt, reg))
    check("V2b 공유 결과로도 배치별 AC 판정은 독립(B1: AC-001·AC-002, B2: AC-003·AC-004 각각 verified)",
          all(b["B1"]["verification"]["evaluation"][x]["status"] == "verified" for x in ("AC-001", "AC-002"))
          and all(b["B2"]["verification"]["evaluation"][x]["status"] == "verified" for x in ("AC-003", "AC-004")), {k: b[k]["verification"]["evaluation"] for k in ("B1", "B2")})
    code, sf = pc(d, "submit-final", "--id", pid)
    code, out = pc(d, "approve-final", "--id", pid, "--note", asks.user("final", f"{pid} 최종 승인(시뮬레이션)"))
    b = X.bstate(d)["batches"]
    check("V3 일부 배치(B2)만 바꾼 패키지: 다시 검증된 다른 UI 배치(B1·B3)의 기존 승인 유지(배치 범위 증거 digest), 승인 2회",
          code == 0 and b["B1"]["status"] == "approved" and b["B3"]["status"] == "approved" and asks.n == 2,
          (out, {k: b[k]["status"] for k in b}))
    EVIDENCE["shared"] = cnt
    (d / "docs/build/runtime.toml").unlink()
    P.BCcommit(d, f"{pid} (user)")


def s4_env_failure(d):
    """DB 등 필수 서비스 미실행: 환경 실패로 분리(상태·승인·재시도 불변) → 복구 후 정상."""
    b0 = X.bstate(d)["batches"]["B3"]
    runtime(d, '[services.browser]\ncheck = "echo 브라우저 서버 없음 >&2; exit 3"\n')
    X.browser(d, X.ALL_STATES)
    code, out = pb(d, "verify", "--batch", "B3", "--available", "browser")
    b1 = X.bstate(d)["batches"]["B3"]
    check("V5a 필수 서비스 사전 확인 실패 → environment_failed(제품 실패 아님), 배치 상태·승인·검증 기록·재시도 횟수 그대로",
          code == 2 and out.get("error") == "environment_failed" and b1["status"] == b0["status"] == "approved"
          and b1["verification"]["run_id"] == b0["verification"]["run_id"] and b1["run"]["attempts"] == b0["run"]["attempts"]
          and len(b1.get("approvals") or []) == len(b0.get("approvals") or []), (out, b1["status"]))
    runtime(d, '[services.browser]\ncheck = "true"\n')
    code, out = pb(d, "verify", "--batch", "B3", "--available", "browser")
    check("V5b 환경 복구 뒤 같은 명령으로 정상 검증(같은 코드·증거면 승인 유지)", code == 0 and X.bstate(d)["batches"]["B3"]["status"] == "approved", out)
    (d / "docs/build/runtime.toml").unlink()


def s5_interrupted(d):
    """검증 도중 프로세스 종료 → 상태 불변, 중단 감지, 다음 실행이 표시만 하고 정상 진행(자동 재실행 없음)."""
    b0 = X.bstate(d)["batches"]["B3"]
    X.browser(d, X.ALL_STATES, mode="sleep")
    env = {k: v for k, v in os.environ.items() if k in ("PATH", "HOME")}
    proc = subprocess.Popen([sys.executable, "-I", str(F.PB), "verify", "--project", str(d), "--batch", "B3", "--available", "browser"],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=env)
    seen = None
    for _ in range(100):
        code, pr = pb(d, "progress")
        if pr.get("running"):
            seen = pr["running"][0]
            if seen.get("step") == "browser":
                break
        time.sleep(0.2)
    proc.kill()
    proc.wait()
    subprocess.run(["pkill", "-f", "tools/fake_browser.py"], capture_output=True)
    time.sleep(0.5)
    code, pr = pb(d, "progress")
    b1 = X.bstate(d)["batches"]["B3"]
    check("V6a 진행 표시(배치·단계 n/전체·경과) → 강제 종료 후 interrupted로 감지, 배치 상태·검증·승인 그대로",
          seen is not None and seen.get("total") and pr.get("interrupted") and b1["status"] == b0["status"]
          and b1["verification"]["run_id"] == b0["verification"]["run_id"], (seen, pr))
    X.browser(d, X.ALL_STATES)
    code, out = pb(d, "verify", "--batch", "B3", "--available", "browser")
    code2, pr2 = pb(d, "progress")
    check("V6b 다음 verify가 중단 실행을 표시(INTERRUPTED)만 하고 정상 검증, 더는 중단으로 남지 않음",
          code == 0 and out.get("interrupted_runs") and not pr2.get("interrupted") and not pr2.get("running"), (out.get("interrupted_runs"), pr2))


def s6_runtime_env(d):
    """워커 수·병렬도 변경: runtime.toml(계획 승인 입력 아님) → 계획 승인 유지, 실행 기록에 남음. 프로필 변경은 여전히 계획 변경."""
    runtime(d, '[env]\nPYTEST_WORKERS = "4"\nTEST_PARALLEL = 2\n')
    code, ck = pb(d, "check")
    X.browser(d, X.ALL_STATES)
    code2, out = pb(d, "verify", "--batch", "B3", "--available", "browser")
    run = json.loads(next((d / ".ai-workflow/build/evidence/B3/runs").glob(f"{X.bstate(d)['batches']['B3']['verification']['run_id']}/run.json")).read_text())
    check("V7 워커 수·병렬도는 runtime.toml: 계획 승인 유지(outdated 아님)·재승인 없음, 검증 명령에 전달·실행 기록(runtime_env)",
          code == 0 and ck["plan"]["status"] == "approved" and code2 == 0 and run.get("runtime_env", {}).get("PYTEST_WORKERS") == "4", (ck.get("plan"), out))
    runtime(d, '[env]\nPB_RUN_ID = "x"\n')
    code3, out3 = pb(d, "verify", "--batch", "B3", "--available", "browser")
    check("V7b runtime.toml로 엔진 변수(PB_*)는 바꿀 수 없음(형식 오류로 막고 상태 불변)", code3 == 2 and out3.get("error") == "runtime_config_invalid", out3)
    (d / "docs/build/runtime.toml").unlink()
    X.browser(d, X.ALL_STATES)
    pb(d, "verify", "--batch", "B3", "--available", "browser")


def s7_deferred(d, root):
    """검증 유예(브라우저 미실행): 통과로 기록하지 않음 — gate 표시, 중간 커밋 허용, 최종 UI 승인·패키지 최종 묶음 차단."""
    X.browser(d, X.ALL_STATES)
    code, out = pb(d, "verify", "--batch", "B3")  # 브라우저 환경 없이
    b = X.bstate(d)["batches"]["B3"]
    code_g, g = pc(d, "gate")
    check("V8a 브라우저 미실행 → browser_pending(유예), gate는 진행 중 패키지가 없으면 통과(중간 커밋 가능)하되 유예 항목을 표시",
          b["verification"].get("browser_pending") and code_g == 0 and "B3" in (g.get("deferred") or {}).get("browser_pending", []), (b["status"], g))
    rv = pb(d, "ui-review", "--batch", "B3")[1]
    code_a, a = pb(d, "approve", "batch", "--batch", "B3", "--review", rv.get("review_id"), "--by", "x", "--note", "승인 시도(시뮬레이션)")
    check("V8b 유예 상태에서 최종 UI 승인 시도 → 차단(유예는 통과가 아님)", code_a == 2 and a.get("error") == "ui_approval_blocked", a)
    X.browser(d, X.ALL_STATES)
    code, out = pb(d, "verify", "--batch", "B3", "--available", "browser")
    approve = X.approve_ui(d, "B3", "B3 화면 재확인 승인(시뮬레이션)")
    check("V8c 유예 검증을 실제로 실행하면 해소(승인 가능)", code == 0 and approve.get("status") == "approved", out)
    P.BCcommit(d, "B3 re-approved (user)")


def s8_probe(d, root):
    """구현 중 확인 실행(의도적인 실패 우선 테스트 포함)은 최종 재시도 한도에 넣지 않음."""
    asks = P.Asks()
    pid, _ = X.open_pkg(d, root, "s8", "마이페이지 테스트 보강", scale="light", design={"units": [], "screens": ["SCR-003"], "files": [], "path": "direct"},
                        build={"rework": ["B3"], "regression": []}, files=["src/me/**", "tests/test_me.py"], verification=["SCR-003 제품 실측"])
    X.approve_contract(d, pid, asks)
    X.design_cr(d, pid, {})
    lock = X.start_ui_batch(d, "B3")
    t = d / "tests/test_me.py"
    orig = t.read_text()
    t.write_text(orig + '\n    def test_title(self):\n        """[SCR-003-ST1] 제목 강조"""\n        self.assertIn("<h1 class=title>", page("u"))\n')
    X.browser(d, X.ALL_STATES)
    outs = [pb(d, "verify", "--batch", "B3", "--lock", lock, "--available", "browser") for _ in range(4)]
    b = X.bstate(d)["batches"]["B3"]
    check("V9 실패 우선 테스트를 확인 실행으로 4회(한도 3 초과) 돌려도 배치는 in_progress(최종 재시도 한도와 분리, probe 횟수는 따로 기록)",
          all(c == 0 for c, _ in outs) and b["status"] == "in_progress" and b["run"]["attempts"]["probe"]["consecutive_failures"] == 4
          and (b["run"]["attempts"].get("verify") or {}).get("consecutive_failures", 0) == 0, (b["status"], b["run"]["attempts"]))
    page = d / "src/me/page.py"
    page.write_text(page.read_text().replace("<h1>마이페이지</h1>", "<h1 class=title>마이페이지</h1>"))
    code, vb = X.finish_ui_batch(d, "B3", lock, {}, X.SCREEN_STATES["SCR-003"])
    code, reg = regress(d, pid)
    code, sf = pc(d, "submit-final", "--id", pid)
    code, out = pc(d, "approve-final", "--id", pid, "--note", asks.user("final", f"{pid} 최종 승인(시뮬레이션)"))
    check("V9b 고친 뒤 최종 검증·패키지 완료(승인 2회)", code == 0 and asks.n == 2, out)
    P.BCcommit(d, f"{pid} (user)")


def s9_prune(d):
    """증거 정리: 기본은 계획만, 승인·현재 검증·E3 이력(고정 포함) 실행과 사본은 보존. 정리 뒤에도 모든 배치 증거 유효.
    (최근 실패 실행 보존 수는 0으로 둡니다 — 기본 2개 보존은 artifact_lifecycle_test.py가 검증)"""
    rt = d / "docs/build/runtime.toml"
    rt.parent.mkdir(parents=True, exist_ok=True)
    rt.write_text((rt.read_text(encoding="utf-8") if rt.is_file() else "") + "\n[retention]\nkeep_failed = 0\n", encoding="utf-8")
    st0 = ev_stats(d)
    code, dry = pb(d, "evidence-prune")
    st1 = ev_stats(d)
    code2, ap = pb(d, "evidence-prune", "--apply")
    st2 = ev_stats(d)
    code3, ck = pb(d, "check")
    stale = {k: v["status"] for k, v in (ck.get("batches") or {}).items() if v["status"] in ("stale", "outdated")}
    import pb_core as PCm  # schema 2(사례 이력 정규화) 파일도 원래 기록 모양으로 펼쳐 모든 테스트 사본 경로를 확인
    hist = PCm.expand_case_history(X.bstate(d)).get("case_history") or {}
    copies = [r.get("test_copy") for h in hist.values() for r in (h.get("records") or []) + [x for pn in h.get("pinned") or [] for x in (pn.get("red"), pn.get("green")) if x]
              if r.get("test_copy")]
    check("V10a 증거 정리 dry-run은 아무것도 지우지 않음(대상·용량만 표시)", code == 0 and not dry["applied"] and st1 == st0 and dry["remove"]["runs_count"] > 0, dry)
    check("V10b 정리 적용 뒤: 대체된 실행만 삭제, 모든 배치 증거 유효(stale 없음), E3 이력·고정 증거의 테스트 사본 모두 존재",
          code2 == 0 and ap["applied"] and code3 == 0 and not stale and all((d / c).is_file() for c in copies) and st2["bytes"] < st0["bytes"], (ap, stale))
    EVIDENCE["prune"] = {"before": st0, "after": st2}


def s10_legacy_brief(d):
    """하위 호환: 이전 엔진이 만든 Brief(원천 문서 전체 해시)는 같은 방식으로 계산 — 낡지 않음, 내용이 그대로면 ui-brief도 이전 형식 유지."""
    import product_build as PBm
    import pb_ui as U
    st, prof, uprof, plan, dinfo = PBm._ui_batch(d, "B1")
    lb = U.build_brief(d, st, plan, "B1", prof, uprof, dinfo, PBm.load_model(d), U.load_map(d), legacy_sources=True)
    U.write_json(d, U.ui_rel("B1", "brief.json"), lb)  # 이전 엔진이 저장한 Brief(sources_scope 없음)
    up = json.loads((d / ".ai-workflow/build/ui/B1/plan.json").read_text())
    up["brief_digest"] = lb["digest"]
    (d / ".ai-workflow/build/ui/B1/plan.json").write_text(json.dumps(up, ensure_ascii=False, indent=2))
    code_v, v = pb(d, "ui-plan-validate", "--batch", "B1")
    X.browser(d, X.ALL_STATES)
    code, out = pb(d, "verify", "--batch", "B1", "--available", "browser")
    code_b, ob = pb(d, "ui-brief", "--batch", "B1")
    stored = json.loads((d / ".ai-workflow/build/ui/B1/brief.json").read_text())
    check("V11 이전 형식 Brief: 이전 방식으로 계산해 낡지 않음(brief_stale 없음), 내용이 그대로면 ui-brief도 이전 형식 유지(UI Plan 재검증 불필요)",
          code_v == 0 and code == 0 and not any("brief_stale" in r for r in out.get("reasons") or []) and code_b == 0 and not ob["changed"]
          and "sources_scope" not in stored, (v, out.get("reasons"), ob.get("changed")))


def main() -> int:
    root = TMP.mkdtemp("product-build-verify-opt-")
    if shutil.which("pnpm") is None or not any(Path(x).exists() for x in ("/Applications/Google Chrome.app", "/usr/bin/google-chrome", "/usr/bin/chromium")):
        skip("검증 최적화 픽스처 흐름", "pnpm 또는 Chrome이 없어 픽스처를 만들 수 없습니다")
        return 0
    d, ok = X.setup(root)
    if not ok:
        skip("검증 최적화 픽스처 흐름", "프리뷰 빌드 실패(환경)")
        return 0
    P.ok(pc, d, "enable", "--confirm", "--note", "변경 패키지 기능을 켭니다(시뮬레이션)")
    P.BCcommit(d, "enable change packages (user)")
    EVIDENCE["setup"] = ev_stats(d)
    s1_continuous(d, root)
    s2_shared(d, root)
    s4_env_failure(d)
    s5_interrupted(d)
    s6_runtime_env(d)
    s7_deferred(d, root)
    s8_probe(d, root)
    s9_prune(d)
    s10_legacy_brief(d)
    out = os.environ.get("PW_VERIFY_OPT_EVIDENCE")
    if out:
        Path(out).write_text(json.dumps(EVIDENCE, ensure_ascii=False, indent=2))
    print("EVIDENCE", json.dumps(EVIDENCE, ensure_ascii=False))
    bad = [r for r in results if not r[1]]
    print(f"\n{len(results) - len(bad)}/{len(results)} passed")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(TMP.run(main))
