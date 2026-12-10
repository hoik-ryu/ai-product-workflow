#!/usr/bin/env python3
"""산출물 생명주기 테스트(자체 완결형, docs/policies/artifact-retention.md v2).

확인하는 것
- TEMP: 사용 완료 즉시 삭제(--release), 보관 기한이 지난 고아 폴더만 자동 정리, 보관 표시·사용 중·참조 폴더 보존, 설정으로 끄기
- 안전 삭제: Git 추적·staged 파일 보존, 심볼릭 링크를 따라가지 않음, 허용 루트 밖·상위 경로 이탈 거부, 실패 격리, 반복 실행 안전
- CR 화면 검증 실행: 캡처가 Git 변경 목록에 쌓이지 않음, 대체된 실행만 정리, 승인 대기·승인·현재 검증 실행 보존,
  최근 실패 2개 보존, 측정 중 실행 보존, 중단된 실행은 영구 보존하지 않음, 열린 Build 배치 중 기록 파일 삭제 보류, 반복 검증 시 용량 상한
- Build 증거: 대체된 실행 정리, 승인·현재 검증·E3·실행 중 보존, 최근 실패 2개 보존, 배치 범위 정리, 정리 전후 상태·digest 불변
- product-build 변경 검사: 자동 생성 이미지·TEMP 폴백만 제외(리포트·계약은 그대로 대상)
- 패키지 사전 백업: 끝난 패키지만, 내용이 같은 보관본은 바로, 다른 보관본은 보관 기한 뒤
- 임의 캡처 폴더 경고(감지만)

실행: python3 tests/artifact_lifecycle_test.py
"""
from __future__ import annotations

import copy
import json
import os
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ENGINE = HERE.parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(ENGINE / "skills/product-design/scripts"))
sys.path.insert(0, str(ENGINE / "skills/product-build/scripts"))
sys.path.insert(0, str(ENGINE / "skills/product-change/scripts"))
sys.dont_write_bytecode = True
import _tmpdirs as TMP  # noqa: E402

PD = ENGINE / "skills/product-design/scripts/product_design.py"
PB = ENGINE / "skills/product-build/scripts/product_build.py"
results: list[tuple[str, bool, str]] = []
OLD = time.time() - 30 * 86400  # 보관 기한(14일)보다 오래된 마지막 활동


def check(name, cond, detail=None):
    results.append((name, bool(cond), "" if cond else str(detail)[:700]))
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else f"  -- {str(detail)[:700]}"))


def git(repo: Path, *args) -> str:
    return subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, check=True).stdout


def mkrepo(prefix: str) -> Path:
    p = TMP.mkdtemp(prefix)
    git(p, "init", "-q")
    git(p, "config", "user.email", "t@example.com"); git(p, "config", "user.name", "t")
    (p / "README.md").write_text("x\n", encoding="utf-8")
    git(p, "add", "-A"); git(p, "commit", "-qm", "init")
    return p


def age(path: Path, ts: float = OLD) -> None:
    for dp, dn, fn in os.walk(path):
        for f in fn + dn:
            os.utime(os.path.join(dp, f), (ts, ts), follow_symlinks=False)
    os.utime(path, (ts, ts))


def cli(script: Path, project: Path, *args, env_extra: dict | None = None) -> tuple[int, dict]:
    env = dict(os.environ) | (env_extra or {})
    p = subprocess.run([sys.executable, "-I", str(script), *args, "--project", str(project)], capture_output=True, text=True, env=env)
    try:
        return p.returncode, json.loads(p.stdout)
    except json.JSONDecodeError:
        return p.returncode, {"raw": p.stdout + p.stderr}


def dead_pid() -> int:
    p = subprocess.Popen([sys.executable, "-c", "pass"])
    p.wait()
    return p.pid


# ================================================================ TEMP
def t_temp(root: Path) -> None:
    import pd_temp as TP
    proj = mkrepo("al-temp-")
    os.environ["AI_WORKFLOW_TEMP_ROOT"] = str(root)
    code, o = cli(PD, proj, "temp-dir", "--purpose", "preview-review")
    d = Path(o["temp_dir"])
    (d / "shot.png").write_bytes(b"\x89PNG self-check")
    code, r = cli(PD, proj, "temp-clean", "--release", str(d))
    check("T1 사용 완료 즉시 삭제(temp-clean --release): 폴더가 실제로 사라짐", code == 0 and r.get("ok") and not d.exists(), r)
    code, r2 = cli(PB, proj, "temp-clean", "--release", str(d))
    check("T1b 같은 폴더를 다시 release → 차단(이미 없음, 아무것도 지우지 않음)", code == 2 and r2.get("error") == "not_temp_run", r2)

    code, o = cli(PB, proj, "temp-dir", "--purpose", "debug", "--keep", "--note", "재현 자료")
    kd = Path(o["temp_dir"])
    code, r = cli(PB, proj, "temp-clean", "--release", str(kd))
    check("T2 보관 표시 폴더(kept/)는 release 거부", code == 2 and kd.exists(), r)
    code, r = cli(PB, proj, "temp-clean", "--release", str(proj))
    check("T2b 저장소·임의 경로 release 거부(이 프로젝트 TEMP 실행 폴더만)", code == 2 and (proj / "README.md").exists(), r)
    outside = root / "elsewhere"
    outside.mkdir()
    (outside / "RUN.json").write_text(json.dumps({"format": TP.TEMP_FORMAT, "project": str(proj)}), encoding="utf-8")
    code, r = cli(PB, proj, "temp-clean", "--release", str(outside))
    check("T2c RUN.json을 흉내 낸 runs/ 밖 폴더 release 거부(상위 경로 이탈 방지)", code == 2 and outside.exists(), r)

    # 고아 폴더: 오래된 것만, 보관 표시·사용 중·참조 제외
    mk = lambda p: Path(cli(PD, proj, "temp-dir", "--purpose", p, env_extra={"AI_WORKFLOW_AUTO_CLEAN": "0"})[1]["temp_dir"])
    old, recent, keep, active, dead, ref = mk("e2e"), mk("e2e"), mk("e2e"), mk("e2e"), mk("e2e"), mk("e2e")
    for x in (old, recent, keep, active, dead, ref):
        (x / "a.png").write_bytes(b"x" * 100)
    (keep / "KEEP.json").write_text("{}", encoding="utf-8")
    (active / "ACTIVE.json").write_text(json.dumps({"pid": os.getpid()}), encoding="utf-8")
    (dead / "ACTIVE.json").write_text(json.dumps({"pid": dead_pid()}), encoding="utf-8")
    (proj / ".ai-workflow").mkdir(exist_ok=True)
    (proj / ".ai-workflow/build.json").write_text(json.dumps({"note": f"see {ref}"}), encoding="utf-8")
    for x in (old, keep, active, dead, ref):
        age(x)
    code, dry = cli(PD, proj, "temp-clean")
    check("T3 temp-clean 기본은 목록만(아무것도 지우지 않음)", code == 0 and not dry["applied"] and dry["expired_count"] == 2 and old.exists(), dry)
    code, ap = cli(PD, proj, "temp-clean", "--apply")
    check("T3b 적용: 보관 기한 지난 고아 폴더(죽은 프로세스의 사용 중 표시 포함)만 삭제",
          not old.exists() and not dead.exists() and recent.exists() and keep.exists() and active.exists() and ref.exists(), ap)
    check("T3c 보관 표시·사용 중(살아 있는 pid)·상태 파일 참조 폴더는 보존", ap.get("kept_marked", 0) >= 1 and ap["active"] == 1 and ap["referenced"] == 1, ap)
    code, ap2 = cli(PD, proj, "temp-clean", "--apply")
    check("T3d 반복 실행 안전(두 번째는 지울 것 없음, 오류 없음)", code == 0 and ap2["removed"] == 0 and not ap2["failed"], ap2)

    # 자동 정리: temp-dir 생성 시 만료된 고아 폴더 정리 / 설정으로 끄기
    o2 = mk("visual")
    age(o2)
    code, o = cli(PD, proj, "temp-dir", "--purpose", "visual", env_extra={"AI_WORKFLOW_AUTO_CLEAN": "0"})
    check("T4 자동 정리 끄기(AI_WORKFLOW_AUTO_CLEAN=0): 만료 폴더 유지", o2.exists() and "auto_clean" not in o, o)
    (proj / "docs/build").mkdir(parents=True)
    (proj / "docs/build/runtime.toml").write_text("[retention]\nauto = false\n", encoding="utf-8")
    code, o = cli(PD, proj, "temp-dir", "--purpose", "visual")
    check("T4b runtime.toml [retention] auto=false: 만료 폴더 유지", o2.exists(), o)
    (proj / "docs/build/runtime.toml").write_text("[retention]\nauto = 'yes'\n", encoding="utf-8")
    check("T4c 설정 형식 오류 → 자동 정리 꺼짐(잘못된 설정으로 지우지 않음)", TP.retention_settings(proj)["auto"] is False, TP.retention_settings(proj))
    (proj / "docs/build/runtime.toml").unlink()
    code, o = cli(PD, proj, "temp-dir", "--purpose", "visual")
    check("T4d 기본(자동 정리 켜짐): 새 TEMP 폴더를 만들 때 만료된 고아 폴더 정리", not o2.exists() and (o.get("auto_clean") or {}).get("removed") == 1, o)
    meta = json.loads((Path(o["temp_dir"]) / "RUN.json").read_text(encoding="utf-8"))
    check("T4e RUN.json 보관 기한 = 14일(기본)", meta.get("retention_days") == 14, meta)
    os.environ.pop("AI_WORKFLOW_TEMP_ROOT", None)


# ================================================================ 안전 삭제
def t_safe_remove() -> None:
    import pd_temp as TP
    proj = mkrepo("al-safe-")
    base = proj / ".ai-workflow/changes/CR-001/runs/R1"
    base.mkdir(parents=True)
    (base / "tracked.json").write_text("{}", encoding="utf-8")
    (base / "staged.json").write_text("{}", encoding="utf-8")
    (base / "free.png").write_bytes(b"x" * 10)
    git(proj, "add", str(base / "tracked.json")); git(proj, "commit", "-qm", "t")
    git(proj, "add", str(base / "staged.json"))
    target_outside = proj / "precious.txt"
    target_outside.write_text("keep me", encoding="utf-8")
    os.symlink(target_outside, base / "link.txt")
    linked_dir = proj / "src"
    linked_dir.mkdir()
    (linked_dir / "app.py").write_text("print(1)\n", encoding="utf-8")
    os.symlink(linked_dir, base / "srclink")
    root = proj / ".ai-workflow/changes"
    r = TP.safe_remove(proj, base, root)
    check("S1 Git 추적·staged 파일은 지우지 않음(추적 안 된 파일만 삭제)",
          (base / "tracked.json").exists() and (base / "staged.json").exists() and not (base / "free.png").exists() and r["skipped_tracked"] == 2, r)
    check("S2 심볼릭 링크는 링크만 지우고 대상(파일·폴더)은 그대로",
          target_outside.read_text() == "keep me" and (linked_dir / "app.py").exists() and not os.path.lexists(base / "link.txt"), r)
    r2 = TP.safe_remove(proj, proj / "README.md", root)
    check("S3 허용 루트 밖 경로 거부", (proj / "README.md").exists() and r2["failed"], r2)
    r3 = TP.safe_remove(proj, root / "CR-001/../../../README.md", root)
    check("S3b 상위 경로 이탈(..) 거부", (proj / "README.md").exists() and r3["failed"], r3)
    sl = proj / ".ai-workflow/changes/CR-002"
    os.symlink(linked_dir, sl)
    r4 = TP.safe_remove(proj, sl / "app.py", root)
    check("S3c 중간 경로가 심볼릭 링크면 거부(링크 너머 삭제 금지)", (linked_dir / "app.py").exists() and r4["failed"], r4)
    lock = proj / ".ai-workflow/changes/CR-003"
    lock.mkdir()
    (lock / "x.png").write_bytes(b"x")
    os.chmod(lock, 0o500)
    try:
        r5 = TP.safe_remove(proj, lock / "x.png", root)
    finally:
        os.chmod(lock, 0o700)
    check("S4 삭제 실패는 예외 없이 failed로 기록", r5["failed"] and (lock / "x.png").exists(), r5)
    r6 = TP.safe_remove(proj, lock / "x.png", root)
    check("S4b 다시 실행하면 재시도로 삭제(반복 실행 안전)", not r6["failed"] and not (lock / "x.png").exists(), r6)


# ================================================================ CR 화면 검증 실행
def mk_run(proj: Path, cr: str, rid: str, report=True, shots=3, marker_pid=None, old=True) -> Path:
    import pd_screens as SCR
    d = proj / SCR.CHANGES_REL / cr / "runs" / rid
    d.mkdir(parents=True)
    SCR._mark_shots(d, {"pid": marker_pid} if marker_pid else None)
    for i in range(shots):
        (d / "shots" / f"s{i}.png").write_bytes(b"\x89PNG" + b"x" * 1000)
    (d / "measure-spec.json").write_text("{}", encoding="utf-8")
    if report:
        (d / "report.json").write_text('{"ok": 1}', encoding="utf-8")
    if old:
        age(d)
    return d


def cr_state(cr: str, status: str, ver=None, sub=None, amend=None, failed=()) -> dict:
    sv = lambda r: {"screen_verification": {"run_id": r}} if r else None
    return {"changes": {"items": {cr: {"id": cr, "status": status, "verification": sv(ver), "submitted": sv(sub),
                                       "history": [{"event": "verify_failed", "run": r} for r in failed]}},
                        "chain": [{"id": "AMD-001", "screen_verification": {"run_id": amend}}] if amend else []}}


def t_change_runs() -> None:
    import pd_screens as SCR
    import pd_change as CH
    import pb_exec as EX
    proj = mkrepo("al-cr-")
    R = lambda n: f"CV20260101-{n:06d}-abc"
    runs = {n: mk_run(proj, "CR-001", R(n), report=(n != 1)) for n in range(1, 6)}
    st = cr_state("CR-001", "in_progress", ver=R(5), failed=[R(2), R(3)])
    pending = mk_run(proj, "CR-001", R(9), report=False, old=False)  # 기록 전(방금 끝난/진행 중) 실행
    st_before = copy.deepcopy(st)
    status = git(proj, "status", "--porcelain", "--untracked-files=all")
    check("C1 화면 검증 캡처(shots/*.png)는 Git 변경 목록에 나타나지 않음(리포트·명세는 그대로 보임)",
          ".png" not in status and "report.json" in status, status)
    dry = SCR.prune_change_runs(proj, st, apply=False, auto=False)
    check("C2 dry-run은 아무것도 지우지 않음", all(d.exists() for d in runs.values()) and dry["plan"], dry)
    r = SCR.prune_change_runs(proj, st)
    kept = r["kept"]["CR-001"]
    check("C3 현재 검증이 가리키는 실행은 원본(이미지 포함) 보존", (runs[5] / "shots/s0.png").exists() and kept.get(R(5)) == "referenced", r)
    check("C4 대체된 통과 실행은 폴더째 삭제", not runs[4].exists(), r)
    check("C5 실패 실행은 최근 2개만 보존(오래된 실패 삭제)", runs[3].exists() and runs[2].exists() and not runs[1].exists()
          and kept.get(R(3)) == kept.get(R(2)) == "recent_failure", r)
    check("C6 가장 최근 기록보다 새 실행(기록 전·진행 중)은 보존", pending.exists() and kept.get(R(9)) == "pending_record", r)
    check("C7 정리는 상태(design.json 기록)를 바꾸지 않음(승인·검증 digest 불변)", st == st_before)

    # 승인 대기: 제출 실행 보존, 승인 후: 패치가 가리키는 실행 보존(사용자 확인 근거 원본)
    proj2 = mkrepo("al-cr2-")
    a1, a2, a3 = (mk_run(proj2, "CR-002", R(n)) for n in (1, 2, 3))
    st2 = cr_state("CR-002", "awaiting_confirmation", ver=R(2), sub=R(2))
    SCR.prune_change_runs(proj2, st2)
    check("C8 승인 대기(awaiting_confirmation) 제출 실행은 이미지까지 보존, 이전 실행만 삭제",
          (a2 / "shots/s0.png").exists() and not a1.exists() and a3.exists(), [p.exists() for p in (a1, a2, a3)])
    st2 = cr_state("CR-002", "approved", ver=R(2), sub=R(2), amend=R(2))
    SCR.prune_change_runs(proj2, st2)
    check("C9 승인 후: 승인 패치가 가리키는 실행 원본 보존, 나머지 삭제", (a2 / "shots/s0.png").exists() and not a3.exists(), a3.exists())
    st2c = cr_state("CR-002", "cancelled", ver=R(2), sub=R(2), amend=R(2))
    st2c["changes"]["items"]["CR-003"] = {"id": "CR-003", "status": "cancelled", "verification": {"screen_verification": {"run_id": R(7)}}, "history": []}
    c7 = mk_run(proj2, "CR-003", R(7))
    SCR.prune_change_runs(proj2, st2c)
    check("C10 취소된 CR의 검증 실행은 근거가 아님 → 삭제(다른 CR 승인 실행은 보존)", not c7.exists() and a2.exists(), c7.exists())

    # 측정 중·중단된 실행
    proj3 = mkrepo("al-cr3-")
    live = mk_run(proj3, "CR-004", R(1), report=False, marker_pid=os.getpid())
    dead = [mk_run(proj3, "CR-004", R(n), report=True, marker_pid=dead_pid()) for n in (2, 3, 4)]
    ref = mk_run(proj3, "CR-004", R(5))
    SCR.prune_change_runs(proj3, cr_state("CR-004", "in_progress", ver=R(5)))
    check("C11 측정 중(살아 있는 pid) 실행은 오래돼도 보존", live.exists())
    check("C12 중단된 실행(죽은 pid 표시)은 실패로 보고 최근 2개만 보존(영구 보존 안 함)",
          not dead[0].exists() and dead[1].exists() and dead[2].exists(), [d.exists() for d in dead])
    orphan = mk_run(proj3, "CR-004", R(8), report=False)  # 가장 최근 기록보다 새 실행인데 보관 기한이 지난 고아
    r = SCR.prune_change_runs(proj3, cr_state("CR-004", "in_progress", ver=R(5)))
    check("C13 기록되지 않은 채 보관 기한이 지난 고아 실행은 실패 보존 규칙으로 정리 대상",
          r["kept"]["CR-004"].get(R(8)) == "recent_failure" and not dead[1].exists(), r["kept"])

    # Git 추적·staged 실행(기존 프로젝트) / 열린 Build 배치
    proj4 = mkrepo("al-cr4-")
    t1 = mk_run(proj4, "CR-005", R(1))
    git(proj4, "add", "-A")  # 기존 프로젝트처럼 캡처까지 staged(.gitignore 이전 엔진)
    git(proj4, "add", "-f", str(t1 / "shots"))
    t2 = mk_run(proj4, "CR-005", R(2))
    t3 = mk_run(proj4, "CR-005", R(3))
    (proj4 / ".ai-workflow/build").mkdir(parents=True)
    (proj4 / ".ai-workflow/build/lock.json").write_text("{}", encoding="utf-8")
    staged_before = git(proj4, "diff", "--cached", "--name-only")
    r = SCR.prune_change_runs(proj4, cr_state("CR-005", "in_progress", ver=R(3)))
    check("C14 staged·추적 파일은 그대로(Git index 불변)", git(proj4, "diff", "--cached", "--name-only") == staged_before
          and (t1 / "shots/s0.png").exists() and (t1 / "report.json").exists(), r)
    check("C15 열린 Build 배치(잠금) 중에는 이미지(shots/)만 지우고 report·spec 삭제 보류",
          (t2 / "report.json").exists() and not (t2 / "shots/s0.png").exists(), r)
    (proj4 / ".ai-workflow/build/lock.json").unlink()
    SCR.prune_change_runs(proj4, cr_state("CR-005", "in_progress", ver=R(3)))
    check("C15b 배치가 끝난 뒤 다음 정리에서 보류된 기록 파일 삭제", not t2.exists())

    # 반복 검증 시 용량 상한(CR-013처럼 6회 이상 재검증)
    proj5 = mkrepo("al-cr5-")
    counts = []
    for n in range(1, 11):
        mk_run(proj5, "CR-006", R(n), report=(n % 3 != 0))
        failed = [R(k) for k in range(1, n + 1) if k % 3 == 0]
        SCR.prune_change_runs(proj5, cr_state("CR-006", "in_progress", ver=R(n), failed=failed))
        counts.append(sum(1 for _ in (proj5 / ".ai-workflow/changes/CR-006/runs").iterdir()))
    check("C16 반복 검증 10회: 실행 폴더 수가 상한(현재 1 + 실패 2) 이하로 유지", max(counts) <= 3, counts)

    # 정리 실패 격리(pd_change 래퍼)
    orig = SCR.prune_change_runs
    SCR.prune_change_runs = lambda *a, **k: (_ for _ in ()).throw(OSError("disk busy"))
    try:
        w = CH._artifact_cleanup(proj5, {}, ["CR-006"])
    finally:
        SCR.prune_change_runs = orig
    check("C17 정리 예외는 경고로만 반환(검증·승인 결과에 영향 없음)", (w or {}).get("warning") == "artifact_cleanup_failed", w)

    # product-build 변경 검사 제외 범위(정확히 자동 생성 이미지·TEMP 폴백만)
    ig = lambda rel: EX._ignored(rel, [])
    check("C18 변경 검사: shots/·.ai-workflow/tmp/만 제외, report·spec·계약·다른 runs 파일은 검사 대상",
          ig(".ai-workflow/changes/CR-1/runs/CV1/shots/a.png") and ig(".ai-workflow/tmp/x/y.png")
          and not ig(".ai-workflow/changes/CR-1/runs/CV1/report.json") and not ig(".ai-workflow/changes/CR-1/runs/CV1/measure-spec.json")
          and not ig("docs/changes/CP-001.json") and not ig(".ai-workflow/changes/CR-1/runs/CV1/notes/shots.png")
          and not ig("design-explore/V01/shots/a.png"))


# ================================================================ Build 증거
def t_build_evidence() -> None:
    import product_build as PBm
    import pb_verify as PV
    proj = mkrepo("al-ev-")
    ev = proj / PV.EVIDENCE_REL
    R = lambda n: f"20260101-{n:06d}-abc"

    def run(b, n, ok=True, old=True, running_pid=None, blob=None):
        d = ev / b / "runs" / R(n)
        (d / "reports").mkdir(parents=True)
        (d / "reports/shot.png").write_bytes(b"x" * 500)
        steps = [{"name": "unit", "status": "passed" if ok else "failed", "cases": [{"test_copy": blob}] if blob else []}]
        (d / "run.json").write_text(json.dumps({"run_id": R(n), "valid": True, "steps": steps}), encoding="utf-8")
        if running_pid:
            (d / "RUNNING.json").write_text(json.dumps({"pid": running_pid, "batch": b}), encoding="utf-8")
        if old:
            age(d)
        return d

    (ev / "blobs").mkdir(parents=True)
    (ev / "blobs/keep").write_text("k"); (ev / "blobs/orphan").write_text("o")
    b1 = {n: run("B1", n, ok=(n not in (2, 3, 4))) for n in range(1, 8)}
    b1[10] = run("B1", 10, ok=True, old=False)  # 기록 직전 실행(유예)
    live = run("B1", 11, running_pid=os.getpid())
    e3 = run("B1", 0, ok=False, blob=f"{PV.BLOBS_REL}/keep")
    b2 = {n: run("B2", 100 + n) for n in (1, 2)}  # 실행 ID는 배치와 무관하게 고유
    probe = run("B2", 103)
    em = proj / "docs/qa/em.png"
    em.parent.mkdir(parents=True)
    em.write_bytes(b"manual evidence")
    st = {"batches": {"B1": {"status": "approved", "verification": {"run_id": R(7)}, "approvals": [{"run_id": R(6)}], "run": {}},
                      "B2": {"status": "in_progress", "verification": {"run_id": R(102)}, "run": {"probes": [{"run_id": R(103)}]},
                             "manual_evidence": [{"files": [{"path": "docs/qa/em.png"}]}]}},
          "case_history": {"AC-1": {"records": [{"run": R(0), "test_copy": f"{PV.BLOBS_REL}/keep"}]}}}
    st0 = copy.deepcopy(st)
    dry = PBm.prune_evidence(proj, st, False, ["B1"])
    check("E1 dry-run은 아무것도 지우지 않음", all(d.exists() for d in b1.values()) and dry["remove"]["runs_count"] == 3, dry)
    r = PBm.prune_evidence(proj, st, True, ["B1"])
    check("E2 현재 검증·승인·E3 이력·실행 중 실행 보존", b1[7].exists() and b1[6].exists() and e3.exists() and live.exists(), r)
    check("E3 실패 실행은 최근 2개만 보존(오래된 실패 삭제), 대체된 통과 실행 삭제",
          b1[4].exists() and b1[3].exists() and not b1[2].exists() and not b1[1].exists() and not b1[5].exists(), r)
    check("E4 기록 직전(유예 시간 안) 실행 보존", b1[10].exists(), r)
    check("E5 배치 범위 정리: 다른 배치(B2) 실행·사본(blob)은 건드리지 않음",
          all(d.exists() for d in b2.values()) and (ev / "blobs/orphan").exists(), r)
    check("E6 수동 증거(EM) 파일은 정리 대상이 아님", em.read_bytes() == b"manual evidence")
    check("E7 정리 전후 build.json 상태 불변(승인·검증 digest 그대로)", st == st0)
    check("E7b 현재 검증 실행 원본(run.json) 유지 → 증거 유효성(freshness)에 영향 없음", (b1[7] / "run.json").is_file())
    r = PBm.prune_evidence(proj, st, True, None)
    check("E8 전체 정리: 진행 중 배치의 확인 실행(probe) 보존, 대체된 실행 삭제", probe.exists() and not b2[1].exists() and b2[2].exists(), r)
    check("E8b 실행 중인 검증이 있으면 사본·공유 결과는 정리하지 않음(다른 세션 보호)", (ev / "blobs/orphan").exists() and (ev / "blobs/keep").exists(), r)
    (live / "RUNNING.json").write_text(json.dumps({"pid": dead_pid()}), encoding="utf-8")
    age(live)
    r = PBm.prune_evidence(proj, st, True, None)
    check("E9 실행이 끝나면(중단 표시만 남음) 사본 정리 진행, E3 사본은 보존",
          not (ev / "blobs/orphan").exists() and (ev / "blobs/keep").exists(), r)
    st["batches"]["B2"]["status"] = "verified"
    st["batches"]["B2"]["verification"] = {"run_id": R(102)}
    PBm.prune_evidence(proj, st, True, ["B2"])
    check("E10 배치 검증 완료 뒤 E3·현재 검증이 아닌 확인 실행(probe)은 중간 산출물 → 정리", not probe.exists() and b2[2].exists())
    counts = []
    for n in range(20, 32):
        run("B3", n, ok=(n % 4 != 0))
        st["batches"]["B3"] = {"status": "verified", "verification": {"run_id": R(n)}, "run": {}}
        PBm.prune_evidence(proj, st, True, ["B3"])
        counts.append(len(list((ev / "B3/runs").iterdir())))
    check("E11 반복 검증 12회: 배치 실행 폴더 수 상한(현재 1 + 실패 2) 유지", max(counts) <= 3, counts)
    orig = PBm.prune_evidence
    PBm.prune_evidence = lambda *a, **k: (_ for _ in ()).throw(OSError("boom"))
    try:
        w = PBm.auto_prune(proj, st, ["B3"])
    finally:
        PBm.prune_evidence = orig
    check("E12 자동 정리 예외는 경고로만 반환(verify·approve 결과 유지)", (w or {}).get("warning") == "artifact_cleanup_failed", w)
    os.environ["AI_WORKFLOW_AUTO_CLEAN"] = "0"
    try:
        check("E13 자동 정리 끄기 설정이면 auto_prune 없음", PBm.auto_prune(proj, st, ["B3"]) is None)
    finally:
        os.environ.pop("AI_WORKFLOW_AUTO_CLEAN")


# ================================================================ 패키지 사전 백업
def t_package_backup() -> None:
    import product_change as PC
    proj = mkrepo("al-pkg-")
    (proj / "a.txt").write_text("same", encoding="utf-8")
    (proj / "b.txt").write_text("user edited later", encoding="utf-8")

    def mk(pid):
        w = proj / PC.WORK_DIR / pid / "pre"
        w.mkdir(parents=True)
        (proj / PC.WORK_DIR / pid / ".gitignore").write_text("*\n")
        (w / "a.txt").write_text("same", encoding="utf-8")
        (w / "b.txt").write_text("original", encoding="utf-8")
        return w
    w1, w2, w3, w4 = mk("CP-001"), mk("CP-002"), mk("CP-003"), mk("CP-004")
    recent = PC.now()
    st = {"packages": {"CP-001": {"status": "approved", "history": [{"at": recent, "event": "finalized"}]},
                       "CP-002": {"status": "abandoned", "history": [{"at": "2020-01-01T00:00:00Z", "event": "abandoned"}]},
                       "CP-003": {"status": "finalizing", "history": []},
                       "CP-004": {"status": "executing", "history": []}}}
    r = PC.cleanup_package_backups(proj, st)
    check("P1 끝난 패키지: 작업 트리와 같은 보관본은 바로 삭제, 다른 보관본(사용자 작업 원본 가능)은 보관 기한 동안 유지",
          not (w1 / "a.txt").exists() and (w1 / "b.txt").exists() and "CP-001:b.txt" in (r or {}).get("kept_changed", []), r)
    check("P2 끝난 지 보관 기한이 지난 패키지는 보관본 전부 삭제(폴더 포함)", not (proj / PC.WORK_DIR / "CP-002").exists(), r)
    check("P3 finalize 중·실행 중(재개 가능) 패키지 보관본은 그대로", all((w / f).exists() for w in (w3, w4) for f in ("a.txt", "b.txt")))
    check("P4 원본 작업 파일은 건드리지 않음", (proj / "a.txt").read_text() == "same" and (proj / "b.txt").read_text() == "user edited later")
    os.environ["AI_WORKFLOW_AUTO_CLEAN"] = "0"
    try:
        st["packages"]["CP-004"]["status"] = "abandoned"
        st["packages"]["CP-004"]["history"] = [{"at": "2020-01-01T00:00:00Z", "event": "abandoned"}]
        PC.cleanup_package_backups(proj, st)
        check("P5 자동 정리 끄기 설정이면 보관본 유지", (w4 / "b.txt").exists())
    finally:
        os.environ.pop("AI_WORKFLOW_AUTO_CLEAN")


# ================================================================ 임의 캡처 폴더 경고
def t_adhoc() -> None:
    import product_design as PDm
    proj = mkrepo("al-adhoc-")
    for rel in ("experiments/layout/results/a.png", "design-explore/review/b.png", "design-explore/V01/shots/c.png",
                "design-explore/references/R01/original.png", "src/assets/logo.png"):
        (proj / rel).parent.mkdir(parents=True, exist_ok=True)
        (proj / rel).write_bytes(b"x")
    found = {x["path"] for x in PDm.adhoc_artifact_dirs(proj)}
    check("A1 임의 캡처 폴더 감지(experiments/·design-explore/review/), 라운드·레퍼런스·제품 자산은 제외",
          found == {"experiments", "design-explore/review"}, found)
    check("A2 감지는 읽기 전용(파일 그대로)", (proj / "experiments/layout/results/a.png").exists())


def main() -> int:
    root = TMP.mkdtemp("al-temp-root-")
    for fn in (t_temp, t_safe_remove, t_change_runs, t_build_evidence, t_package_backup, t_adhoc):
        try:
            fn(root) if fn is t_temp else fn()
        except Exception as e:  # noqa: BLE001
            import traceback
            check(f"{fn.__name__} 예외 없이 완료", False, traceback.format_exc()[-1500:])
    bad = [r for r in results if not r[1]]
    print(f"\n{len(results) - len(bad)}/{len(results)} passed")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(TMP.run(main))
