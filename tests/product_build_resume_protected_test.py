#!/usr/bin/env python3
"""재개(resume) 보호 경로 검사의 승인 근거(자체 완결형): 커밋 여부가 아니라 공식 승인 기록·승인 산출물 해시로 판단합니다.

- 진행 중 변경 패키지가 승인 범위로 만든 보호 경로(제출된 패키지 디자인 변경의 결과 해시 등)는 커밋 여부와 관계없이 재개를 막지 않고, 허용 경로를 기록
- 미승인 보호 경로 변경(디자인 문서 직접 수정, 탐색 메모)은 커밋해도 차단 — 일반 resume과 retry-failed --reverify 모두
- 변경 패키지는 구현 배치가 중간 상태(in_progress·paused·failed)일 때 시작할 수 없음(다른 패키지 승인 결과가 끼어들 수 없음)

픽스처: 디자인 실행 경로 테스트의 픽스처(UI 배치 3개 + 브라우저 대역)를 재사용합니다. 모든 승인 문장은 테스트 시뮬레이션입니다.
실행: python3 tests/product_build_resume_protected_test.py
"""
from __future__ import annotations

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
import product_change_design_path_test as X  # noqa: E402

P = X.P
pb, pc, pd = X.pb, X.pc, X.pd
results: list[tuple[str, bool, str]] = []
DOC = "docs/design/02-screens.md"


def check(name, cond, detail=None):
    results.append((name, bool(cond), "" if cond else str(detail)[:1200]))
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else f"  -- {str(detail)[:1200]}"))


def skip(name, why):
    results.append((name, True, "SKIP"))
    print(f"SKIP {name}  -- {why}")


def git(d, *args):
    return subprocess.run(["git", *args], cwd=d, capture_output=True, text=True, check=True).stdout


def commit(d, msg):
    git(d, "add", "-A")
    git(d, "commit", "-qm", msg)


def fail_b3(d):
    """B3 최종 검증을 한도까지 연속 실패시켜 failed(step verify)로 만듭니다(SCR-003 브라우저 콘솔 오류)."""
    for _ in range(6):
        X.UE.scenario(d, "ok", [X.UE.res(s, vp, **({"console_errors": 3} if s.startswith("SCR-003") else {}))
                                 for s in X.ALL_STATES for vp in ("mobile", "desktop")])
        pb(d, "verify", "--batch", "B3", "--available", "browser")
        b = X.bstate(d)["batches"]["B3"]
        if b["status"] == "failed":
            return b
    raise AssertionError(X.bstate(d)["batches"]["B3"]["status"])


def resume_both(d):
    n = pb(d, "resume", "--batch", "B3", "--retry-failed", "--note", "사용자 결정: 다시 시도(시뮬레이션)")
    r = pb(d, "resume", "--batch", "B3", "--retry-failed", "--reverify", "--note", "사용자 결정: 다시 검증(시뮬레이션)")
    return n, r


def blocked(res, path):
    code, out = res
    return code == 2 and out.get("error") == "protected_path_changed" and path in out.get("paths", [])


def scenario(d, root):
    asks = P.Asks()
    pid, _ = X.open_pkg(d, root, "r1", "마이페이지 머리글 정리(Direct)", design={"units": [], "screens": ["SCR-003"], "files": [], "path": "direct"},
                        build={"rework": ["B3"], "regression": []}, files=["src/me/**"], verification=["SCR-003 제품 실측"])
    X.approve_contract(d, pid, asks)
    cid, *_ = X.design_cr(d, pid, {DOC: lambda t: X.insert_in_block(t, X.S03, "- 머리글: 여백 넓게")})
    lock = X.start_ui_batch(d, "B3")
    X.finish_ui_batch(d, "B3", lock, {"src/me/page.py": (d / "src/me/page.py").read_text() + "\n# 머리글 정리\n"}, [], avail=False)
    commit(d, "B3 작업 중간 커밋 (user)")
    b = fail_b3(d)
    check("R0 (준비) 재작업 배치 B3 최종 검증 연속 실패 → failed(step verify)", b["run"]["failure"]["step"] == "verify", b["run"].get("failure"))
    code, out = pc(d, "open", "--contract", X.contract(root, "r-other", "다른 패키지", build={"rework": ["B2"], "regression": []}, files=["src/round/**"]))
    check("R1 구현 배치가 중간 상태(failed)면 다른 변경 패키지를 시작할 수 없음(다른 패키지 승인 결과가 재개 사이에 끼어들 수 없음)",
          code == 2 and out.get("error") in ("package_active", "transition_in_progress"), out)

    # 미승인 변경 1: 승인 절차 없이 디자인 문서 직접 수정 — 미커밋·커밋 모두 차단(일반 resume·reverify 동일)
    orig = (d / DOC).read_text()
    (d / DOC).write_text(X.insert_in_block(orig, X.S03, "- 승인 없이 넣은 문구"))
    n, r = resume_both(d)
    check("R2 미승인 보호 경로 변경(미커밋) → 일반 resume·reverify 모두 protected_path_changed", blocked(n, DOC) and blocked(r, DOC), (n, r))
    commit(d, "승인 없이 디자인 문서 수정 (user)")
    n, r = resume_both(d)
    check("R3 같은 미승인 변경을 커밋해도 차단(커밋 여부는 승인 근거가 아님) — 일반 resume·reverify 모두",
          blocked(n, DOC) and blocked(r, DOC) and X.bstate(d)["batches"]["B3"]["status"] == "failed", (n, r))
    (d / DOC).write_text(orig)
    commit(d, "미승인 수정 되돌림 (user)")

    # 미승인 변경 2: 탐색 메모(승인 대상 아님) 커밋 — 차단
    (d / "design-explore/V9").mkdir(parents=True, exist_ok=True)
    (d / "design-explore/V9/note.md").write_text("탐색 메모\n")
    commit(d, "탐색 메모 (user)")
    n, r = resume_both(d)
    note = "design-explore/V9/note.md"
    check("R4 승인 기록이 없는 보호 경로(디자인 탐색 메모)는 커밋돼도 차단 — 일반 resume·reverify 모두", blocked(n, note) and blocked(r, note), (n, r))
    git(d, "rm", "-q", note)
    git(d, "commit", "-qm", "탐색 메모 삭제 (user)")

    # 승인된 변경: 패키지 디자인 변경을 공식 절차(verify → submit)로 다시 제출 → 결과 해시가 승인 근거. 커밋해도 그대로 허용
    (d / DOC).write_text(X.insert_in_block((d / DOC).read_text(), X.S03, "- 머리글 아이콘 정렬"))
    P.ok(pd, d, "change", "verify", "--id", cid)
    P.ok(pd, d, "change", "submit", "--id", cid)
    commit(d, "패키지 디자인 변경 재제출 (user)")
    code, out = pb(d, "resume", "--batch", "B3", "--retry-failed", "--reverify", "--note", "사용자 결정: 다시 검증(시뮬레이션)")
    conf = X.bstate(d)["batches"]["B3"]["run"]["confirmations"][-1] if code == 0 else {}
    check("R5 진행 중 패키지가 공식 제출한 디자인 변경(결과 해시 일치)은 커밋 후에도 reverify 재개를 막지 않고, 허용 경로·근거 패키지를 기록",
          code == 0 and out.get("status") == "verify_failed" and DOC in conf.get("package_authorized_protected", []) and conf.get("package") == pid,
          (out, conf))
    fail_b3(d)
    code, out = pb(d, "resume", "--batch", "B3", "--retry-failed", "--note", "사용자 결정: 다시 시도(시뮬레이션)")
    run = X.bstate(d)["batches"]["B3"]["run"]
    conf = [c for c in run["confirmations"] if c.get("kind") == "package_authorized_protected"]
    check("R6 일반 resume도 같은 승인 근거: 패키지 승인 범위 변경(문서·패키지 상태 파일)은 막지 않고 허용 경로·근거 패키지를 기록",
          code == 0 and conf and DOC in conf[-1]["paths"] and ".ai-workflow/design.json" in conf[-1]["paths"] and conf[-1]["package"] == pid,
          (out, conf[-1:] if conf else None))
    lock = out.get("lock_id")
    code_s, sb = pb(d, "batch-submit", "--batch", "B3", "--lock", lock)
    assert X.ui_plan(d, "B3")[0] == 0  # 승인 문서가 바뀌었으므로 UI Brief·UI Plan을 공식 절차로 다시 맞춤
    X.browser(d, X.ALL_STATES)
    code_v, vb = pb(d, "verify", "--batch", "B3", "--available", "browser")
    check("R7 재개 후 실행 검사(batch-submit)도 같은 기준(패키지 승인 범위 경로는 배치 변경·충돌이 아님) → 다시 검증 통과",
          code_s == 0 and DOC not in (sb.get("files") or []) and code_v == 0 and X.bstate(d)["batches"]["B3"]["status"] == "verified", (sb, X.bstate(d)["batches"]["B3"]["status"], {k: vb.get(k) for k in ("ok", "reasons", "verdict", "failure", "browser")}, vb.get("counts")))
    return pid


def main() -> int:
    root = TMP.mkdtemp("product-build-resume-protected-")
    if shutil.which("pnpm") is None or not any(Path(x).exists() for x in ("/Applications/Google Chrome.app", "/usr/bin/google-chrome", "/usr/bin/chromium")):
        skip("재개 보호 경로 픽스처 흐름", "pnpm 또는 Chrome이 없어 픽스처를 만들 수 없습니다")
    else:
        d, ok = X.setup(root)
        if not ok:
            skip("재개 보호 경로 픽스처 흐름", "프리뷰 빌드 실패(환경)")
        else:
            P.ok(pc, d, "enable", "--confirm", "--note", "변경 패키지 기능을 켭니다(시뮬레이션)")
            P.BCcommit(d, "enable change packages (user)")
            scenario(d, root)
    bad = [r for r in results if not r[1]]
    print(f"\n{len(results) - len(bad)}/{len(results)} passed")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(TMP.run(main))
