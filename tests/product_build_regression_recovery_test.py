#!/usr/bin/env python3
"""변경 패키지 회귀 검증 실패 복구 경로(자체 완결형): resume --retry-failed --reverify의 제한적 package_active 예외.

배경: 패키지 계약 밖 배치도 영향 범위 회귀(regression)에서 패키지 기준으로 검증됩니다. 그 최종 검증만 한도까지 연속 실패해 failed가 되면,
기존에는 복구(--reverify)도 package_active로 막히고, 최종 제출은 그 배치가 패키지 기준으로 검증되지 않아 막혀 교착 상태였습니다.

- RR1 계약 밖 배치가 패키지 기준 회귀 검증에서 연속 실패 → failed(패키지 표식)
- RR2 일반 resume(--retry-failed, 구현 재개)·재작업(batch-start)·결정 문장 없는 reverify는 기존처럼 package_active
- RR3 failed 상태로는 최종 제출 불가
- RR4 사용자 결정(--retry-failed --reverify --note)으로 '검증 필요'로만 복구, 실패 이력 보존, 복구 근거 기록
- RR5 복구만으로는(다시 검증하지 않으면) 최종 제출 불가 — 통과 처리 없음
- RR6 실제 재검증 통과 뒤에만 회귀·최종 제출·최종 승인
- RU 판정 함수 단위: 재작업 배치·다른 패키지·표식 없음·구현 단계 실패·실행 ID 불일치·failed 아님은 예외 대상이 아님

픽스처: 디자인 실행 경로 테스트의 픽스처(UI 배치 3개 + 브라우저 대역)를 재사용합니다. 모든 승인 문장은 테스트 시뮬레이션입니다.
실행: python3 tests/product_build_regression_recovery_test.py
"""
from __future__ import annotations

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
import product_build as PBM  # noqa: E402

P = X.P
pb, pc = X.pb, X.pc
results: list[tuple[str, bool, str]] = []
DOC = "docs/design/02-screens.md"


def check(name, cond, detail=None):
    results.append((name, bool(cond), "" if cond else str(detail)[:1200]))
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else f"  -- {str(detail)[:1200]}"))


def skip(name, why):
    results.append((name, True, "SKIP"))
    print(f"SKIP {name}  -- {why}")


def unit_cases():
    pkg = {"id": "CP-1", "rework": {"B3"}, "regression": set(), "batches": {"B3"}}

    def b(status="failed", step="verify", fail_run="r9", ver_run="r9", package="CP-1", submitted=True):
        return {"status": status, "run": {"submitted": submitted, "failure": {"step": step, "run_id": fail_run}},
                "verification": {"run_id": ver_run, **({"package": package} if package else {})}}

    f = PBM.package_regression_failure
    check("RU1 패키지 기준 회귀 검증에서만 연속 실패한 계약 밖 배치 → 복구 예외 대상", f(b(), "B2", pkg))
    check("RU2 재작업(rework) 배치는 예외 대상 아님(기존 경로 그대로)", not f(b(), "B3", pkg))
    check("RU3 다른 패키지 기준 검증 실패는 예외 대상 아님", not f(b(package="CP-0"), "B2", pkg))
    check("RU4 패키지 표식 없는 검증 실패는 예외 대상 아님", not f(b(package=None), "B2", pkg))
    check("RU5 구현 단계 실패(step ≠ verify)는 예외 대상 아님", not f(b(step="check-run"), "B2", pkg))
    check("RU6 실패 실행 ID와 마지막 검증 기록이 다르면 예외 대상 아님", not f(b(ver_run="r8"), "B2", pkg))
    check("RU7 failed가 아니면(verify_failed·verified) 예외 대상 아님", not f(b(status="verify_failed"), "B2", pkg) and not f(b(status="verified"), "B2", pkg))
    check("RU8 구현을 제출하지 않은 배치는 예외 대상 아님", not f(b(submitted=False), "B2", pkg))
    check("RU9 활성 패키지가 없으면 예외 없음", not f(b(), "B2", None))


def fail_regression(d, bid, screen):
    """계약 밖 배치를 패키지 기준으로 다시 검증하며 브라우저 콘솔 오류로 연속 실패시켜 failed(step verify)로 만듭니다."""
    assert X.ui_plan(d, bid)[0] == 0
    for _ in range(6):
        X.UE.scenario(d, "ok", [X.UE.res(s, vp, **({"console_errors": 3} if s.startswith(screen) else {}))
                                for s in X.ALL_STATES for vp in ("mobile", "desktop")])
        pb(d, "verify", "--batch", bid, "--available", "browser")
        x = X.bstate(d)["batches"][bid]
        if x["status"] == "failed":
            return x
    raise AssertionError(X.bstate(d)["batches"][bid]["status"])


def scenario(d, root):
    asks = P.Asks()
    pid, _ = X.open_pkg(d, root, "rr1", "마이페이지(SCR-003) 헤더 정리(Direct)",
                        design={"units": [], "screens": ["SCR-003"], "files": [], "path": "direct",
                                "path_reason": "기존 디자인 시스템만 사용, 시안 불필요"},
                        build={"rework": ["B3"], "regression": []}, files=["src/me/**", "tests/test_me.py"])
    X.approve_contract(d, pid, asks)
    X.design_cr(d, pid, {DOC: lambda t: X.insert_in_block(t, X.S03, "- 헤더: 공통 페이지 헤더 패턴")})
    code, vb = X.rework(d, "B3", {"src/me/page.py": X.ME_HEADER})
    assert code == 0, vb

    x = fail_regression(d, "B2", "SCR-002")
    fail = x["run"]["failure"]
    check("RR1 계약 밖 배치 B2가 패키지 기준 회귀 검증에서 연속 실패 → failed(step verify, 패키지 표식, 실패 기록 = 마지막 검증)",
          fail["step"] == "verify" and x["verification"].get("package") == pid and x["verification"]["run_id"] == fail["run_id"]
          and "B2" not in X.cstate(d)["packages"][pid]["contract"]["scope"]["build"]["rework"], (fail, x.get("verification", {}).get("package")))

    n = pb(d, "resume", "--batch", "B2", "--retry-failed", "--note", "사용자 결정: 다시 시도(시뮬레이션)")
    s = pb(d, "batch-start", "--batch", "B2", "--owner", "t")
    r0 = pb(d, "resume", "--batch", "B2", "--retry-failed", "--reverify")
    check("RR2 일반 resume(구현 재개)·재작업(batch-start)·결정 문장 없는 reverify는 기존처럼 package_active(코드 재개·범위 확장 없음)",
          all(c == 2 and o.get("error") == "package_active" for c, o in (n, s, r0)) and X.bstate(d)["batches"]["B2"]["status"] == "failed",
          (n, s, r0))

    code, sf = pc(d, "submit-final", "--id", pid)
    check("RR3 failed 배치가 있으면 최종 제출 불가", code == 2 and "B2" in str(sf), sf)

    code, out = pb(d, "resume", "--batch", "B2", "--retry-failed", "--reverify", "--note", "사용자 결정: 회귀 검증 다시(시뮬레이션)")
    x = X.bstate(d)["batches"]["B2"]
    conf = x["run"]["confirmations"][-1] if x["run"].get("confirmations") else {}
    hist = X.bstate(d)["history"][-1]
    check("RR4 사용자 결정으로 '검증 필요(verify_failed)'로만 복구 — 실패 이력 보존·연속 실패 0·복구 근거(패키지 회귀 복구) 기록, 검증 기록은 실패 그대로",
          code == 0 and out.get("status") == "verify_failed" and x["status"] == "verify_failed"
          and (x["run"].get("failure_history") or [{}])[-1].get("run_id") == fail["run_id"]
          and x["run"]["attempts"]["verify"]["consecutive_failures"] == 0 and x["run"].get("failure") is None
          and conf.get("kind") == "retry_failed_verify" and conf.get("package_regression_recovery") is True and conf.get("package") == pid
          and x["verification"]["run_id"] == fail["run_id"] and "회귀 실패 복구" in hist.get("note", ""), (out, conf, hist))

    code, sf = pc(d, "submit-final", "--id", pid)
    check("RR5 복구만으로는(재검증 없이) 최종 제출 불가 — B2가 패키지 기준으로 검증되지 않음",
          code == 2 and "B2" in str(sf) and X.cstate(d)["packages"][pid]["status"] == "executing", sf)

    X.browser(d, X.ALL_STATES)
    code, vb = pb(d, "verify", "--batch", "B2", "--available", "browser")
    check("RR6a 실제 재검증 통과 → verified(패키지 표식)",
          code == 0 and X.bstate(d)["batches"]["B2"]["status"] == "verified" and X.bstate(d)["batches"]["B2"]["verification"]["package"] == pid,
          {k: vb.get(k) for k in ("ok", "status", "reasons", "error")})
    code, out, sf = X.finish(d, pid, asks)
    check("RR6b 재검증 뒤 회귀·최종 제출·최종 승인 정상(B2는 엔진 회귀 범위로 묶음에 표시)",
          code == 0 and out.get("status") == "approved" and (sf["show_user"]["batches"].get("B2") or {}).get("status") in ("verified", "approved"),
          (out, sf.get("show_user", {}).get("batches")))


def main() -> int:
    unit_cases()
    root = TMP.mkdtemp("product-build-regression-recovery-")
    if shutil.which("pnpm") is None or not any(Path(x).exists() for x in ("/Applications/Google Chrome.app", "/usr/bin/google-chrome", "/usr/bin/chromium")):
        skip("회귀 실패 복구 픽스처 흐름", "pnpm 또는 Chrome이 없어 픽스처를 만들 수 없습니다")
    else:
        d, ok = X.setup(root)
        if not ok:
            skip("회귀 실패 복구 픽스처 흐름", "프리뷰 빌드 실패(환경)")
        else:
            P.ok(pc, d, "enable", "--confirm", "--note", "변경 패키지 기능을 켭니다(시뮬레이션)")
            P.BCcommit(d, "enable change packages (user)")
            scenario(d, root)
    bad = [r for r in results if not r[1]]
    print(f"\n{len(results) - len(bad)}/{len(results)} passed")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(TMP.run(main))
