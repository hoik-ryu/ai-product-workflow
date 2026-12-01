#!/usr/bin/env python3
"""최종 승인·배포 게이트의 필수 검증 누락 차단(자체 완결형).

정책: 개발 중 미검증·유예 허용, 중간 커밋 허용, 최종 패키지 승인(submit-final)에서 계약 배치의 필수 브라우저 검증 유예(browser_pending) 차단
(디자인 경로와 무관), 실제 배포 직전 `gate --deploy`에서 배포 대상 배치의 미검증·유예 차단. 일반 `gate`의 동작·종료 코드는 그대로.
계약 밖 배치·미구현 배치·선택(optional) 검증 때문에 막지 않습니다.

픽스처: 디자인 실행 경로 테스트의 픽스처(UI 배치 3개 + 브라우저 대역)를 재사용합니다. 모든 승인 문장은 테스트 시뮬레이션입니다.
실행: python3 tests/product_change_deploy_gate_test.py
"""
from __future__ import annotations

import json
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
import product_change as PC  # noqa: E402

P = X.P
pb, pc = X.pb, X.pc
results: list[tuple[str, bool, str]] = []


def check(name, cond, detail=None):
    results.append((name, bool(cond), "" if cond else str(detail)[:1200]))
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else f"  -- {str(detail)[:1200]}"))


def skip(name, why):
    results.append((name, True, "SKIP"))
    print(f"SKIP {name}  -- {why}")


def pending_problems(sf) -> list[str]:
    return [p for p in sf.get("problems", []) if p.startswith("[browser_pending]")]


def set_pending(d, bids, on=True):
    """엔진 M3.5 상태 재현: UI 배치의 필수 상태 증거는 충족했고 필수 브라우저 단계(pb-ui)만 실행되지 않아 verify가 verified + browser_pending으로 끝난 상태.
    이 픽스처는 필수 상태가 브라우저 E2를 요구해 브라우저 없이 verify하면 verify_failed가 되므로(기존 규칙), 같은 상태를 상태 파일로 만듭니다."""
    p = d / ".ai-workflow/build.json"
    st = json.loads(p.read_text())
    for bid in bids:
        v = st["batches"][bid]["verification"]
        if on:
            v["browser_pending"] = ["browser"]
        else:
            v.pop("browser_pending", None)
    p.write_text(json.dumps(st, ensure_ascii=False, indent=2))


def g1_package(d, root):
    """경로 미지정(기존 형식) 계약: 개발 중 유예·중간 커밋 허용 → 계약 배치 유예 시 최종 묶음 차단 → 해소 후 허용. 계약 밖 배치 유예는 막지 않음."""
    asks = P.Asks()
    pid, _ = X.open_pkg(d, root, "g1", "대진 카드 문구 정리", build={"rework": ["B2"], "regression": []}, files=["src/round/**"],
                        verification=["B2 화면 확인"])
    X.approve_contract(d, pid, asks)
    code, vb = X.rework(d, "B2", {"src/round/round.py": X.BC.ROUND.replace("return sorted(players)", "return sorted(players, key=str)")}, avail=False)
    b2 = X.bstate(d)["batches"]["B2"]
    code_c, chk = pc(d, "check", "--id", pid)
    check("G1 개발 중 브라우저 검증 유예(browser_pending)·부분 검증 허용: 범위 검사는 통과, 유예는 verified로 기록되지 않음",
          b2["verification"].get("browser_pending") and b2["status"] != "verified" and code_c == 0, (b2["status"], chk))
    P.BCcommit(d, f"{pid} 중간 커밋 (user)")
    code_g, g = pc(d, "gate")
    check("G2 중간 커밋 허용, 일반 gate는 기존 그대로(진행 중 패키지 → 종료 2, package_pending, deferred 표시)",
          code_g == 2 and g.get("error") == "package_pending" and "B2" in (g.get("deferred") or {}).get("browser_pending", []), g)
    code_r, reg = X.regress(d, pid, avail=True)
    assert code_r == 0, reg
    set_pending(d, ["B2", "B1"])
    X.cstate(d)  # 상태 파일 읽기 확인
    code, sf = pc(d, "submit-final", "--id", pid)
    pend = pending_problems(sf)
    check("G3 계약 배치(B2)가 verified + browser_pending → submit-final 차단(경로 미지정 계약도), 계약 밖 배치(B1) 유예로는 막지 않음",
          code == 2 and sf.get("error") == "final_not_ready" and len(pend) == 1 and pend[0].startswith("[browser_pending] B2"), sf)
    check("G4 차단돼도 유예는 통과로 바뀌지 않음(B2 browser_pending 유지, 패키지 executing 유지)",
          X.bstate(d)["batches"]["B2"]["verification"].get("browser_pending") and X.cstate(d)["packages"][pid]["status"] == "executing",
          X.cstate(d)["packages"][pid]["status"])
    set_pending(d, ["B2"], on=False)  # 계약 배치의 필수 브라우저 검증 완료(regression --available browser 결과 그대로)
    code, sf = pc(d, "submit-final", "--id", pid)
    check("G5 계약 배치 필수 검증 완료 후 최종 묶음 허용, 계약 밖 배치(B1) 유예는 막지 않고 묶음에 browser_pending으로 표시",
          code == 0 and sf["show_user"]["batches"]["B1"].get("browser_pending") is True and "browser_pending" not in sf["show_user"]["batches"]["B2"], sf)
    code, out = pc(d, "approve-final", "--id", pid, "--note", asks.user("final", f"{pid} 최종 승인(시뮬레이션)"))
    check("G6 사용자 승인 2회로 finalize(최종 승인 경계 그대로)", code == 0 and asks.n == 2, out)
    P.BCcommit(d, f"{pid} (user)")
    return pid


def g2_deploy(d):
    """패키지가 끝난 뒤: 일반 gate는 기존 그대로(종료 0 + deferred), gate --deploy는 배포 대상의 유예·미검증을 막고 실측 후 통과."""
    set_pending(d, ["B1"], on=False)  # 재현 상태 해제(모두 검증된 상태)
    code_d0, dp0 = pc(d, "gate", "--deploy")
    set_pending(d, ["B1"])
    code_g, g = pc(d, "gate")
    code_d, dp = pc(d, "gate", "--deploy")
    check("G7 일반 gate 기존 동작 유지: 진행 중 패키지가 없으면 종료 0, 유예 항목은 deferred·deploy_note로만 표시",
          code_g == 0 and g.get("ok") and "B1" in (g.get("deferred") or {}).get("browser_pending", []) and g.get("deploy_note"), g)
    check("G8 배포 준비 검사(gate --deploy): 모두 검증되면 통과, 배포 대상 배치(B1)의 필수 브라우저 검증 유예 → 종료 2(deploy_not_ready)",
          code_d0 == 0 and code_d == 2 and dp.get("error") == "deploy_not_ready" and any(x.startswith("B1:") for x in dp.get("blockers", []))
          and not any(x.startswith(("B2:", "B3:")) for x in dp.get("blockers", [])), (dp0, dp))
    X.browser(d, X.ALL_STATES)
    code_v, v = pb(d, "verify", "--batch", "B1")  # 브라우저 없이 → 기존 규칙대로 미검증(verify_failed)
    code_d, dp = pc(d, "gate", "--deploy")
    check("G9 배포 대상의 미검증(verify_failed)도 배포 준비 검사 차단", code_d == 2 and any(x.startswith("B1:") for x in dp.get("blockers", [])), dp)
    X.browser(d, X.ALL_STATES)
    code_v, v = pb(d, "verify", "--batch", "B1", "--available", "browser")
    code_d, dp = pc(d, "gate", "--deploy")
    check("G9b 필수 검증을 실제로 실행하면 배포 준비 검사 통과(종료 0)", code_v == 0 and code_d == 0 and dp.get("deploy") is True, (v.get("ok"), dp))


def g3_scope(root):
    """배포 대상 판정 범위(상태 파일만으로): 미구현 배치·선택 검증 미실행은 막지 않고, 제출된 배치의 검증 실패는 막음."""
    d = root / "synthetic"
    (d / ".ai-workflow").mkdir(parents=True)
    build = {"batches": {
        "B1": {"status": "planned"},  # 미구현(배포 대상 아님)
        "B2": {"status": "verified", "run": {"submitted": True},  # 선택(optional) 단계 not_run은 유예를 만들지 않음
               "verification": {"steps": [{"name": "lint", "optional": True, "status": "not_run"}]}},
        "B3": {"status": "verify_failed", "run": {"submitted": True}, "verification": {}},
        "B4": {"status": "approved", "run": {"submitted": True}, "verification": {}},
    }}
    (d / ".ai-workflow/build.json").write_text(json.dumps(build))
    why = PC.deploy_blockers(PC.deferred_checks(d, {}))
    code_g, g = pc(d, "gate")
    code_d, dp = pc(d, "gate", "--deploy")
    check("G10 미구현 배치(B1)·선택 검증 미실행(B2)·승인 배치(B4)는 배포를 막지 않고, 제출된 배치의 검증 실패(B3)만 막음",
          len(why) == 1 and why[0].startswith("B3:") and code_d == 2 and dp.get("blockers") == why, (why, dp))
    check("G11 같은 상태에서 일반 gate는 기존 그대로 종료 0(변경 패키지 상태 파일 없음 — 하위 호환)", code_g == 0 and g.get("ok"), g)
    (d / ".ai-workflow/build.json").unlink()
    code_g, g = pc(d, "gate")
    code_d, dp = pc(d, "gate", "--deploy")
    check("G12 구현 상태 파일이 없는 프로젝트: gate·gate --deploy 모두 종료 0", code_g == 0 and code_d == 0, (g, dp))


def main() -> int:
    root = TMP.mkdtemp("product-change-deploy-gate-")
    g3_scope(root)
    if shutil.which("pnpm") is None or not any(Path(x).exists() for x in ("/Applications/Google Chrome.app", "/usr/bin/google-chrome", "/usr/bin/chromium")):
        skip("배포 게이트 픽스처 흐름", "pnpm 또는 Chrome이 없어 픽스처를 만들 수 없습니다")
    else:
        d, ok = X.setup(root)
        if not ok:
            skip("배포 게이트 픽스처 흐름", "프리뷰 빌드 실패(환경)")
        else:
            P.ok(pc, d, "enable", "--confirm", "--note", "변경 패키지 기능을 켭니다(시뮬레이션)")
            P.BCcommit(d, "enable change packages (user)")
            g1_package(d, root)
            g2_deploy(d)
    bad = [r for r in results if not r[1]]
    print(f"\n{len(results) - len(bad)}/{len(results)} passed")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(TMP.run(main))
