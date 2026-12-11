#!/usr/bin/env python3
"""엔진 범위·증거 책임 분리(ISSUE-01~06) 시나리오 테스트.

S: 범위 분류·고정(pb-scope/v2) — 제품 수정·삭제·새 파일·이동, 계획 밖 제출 제품 파일, AC 테스트, 생성물 생성·삭제·이동·복원,
   엔진 기록, 의존성 변경·추가, ignore 변경·제품 파일 숨김, 기존 검증 고정(유효만)·무효 배치 유지, 생성 경로 정리
R: 이관 보관소 manifest v2·복구 등급(durable·local_only·detached·unreachable·shallow)·해제 조건·v1 호환
F: 적용 실패·판정 변화·중단·판정 확인 불가 → 자동 복구·쓰기 0
C: 정리 fail-closed(Build 범위 확인 실패 = 삭제 0, 범위가 읽는 실행 보존)
G: 권장 ignore v2(엔진 관리 블록만, 사용자 규칙 보존, 제품 숨김 거부, 판정 변화 시 되돌림)
A: 조회·dry-run 명령 읽기 전용(프로젝트·TEMP 해시 전후 동일)
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
ENGINE = HERE.parent
sys.path.insert(0, str(HERE))
for _p in ("skills/product-design/scripts", "skills/product-build/scripts", "skills/product-change/scripts"):
    sys.path.insert(1, str(ENGINE / _p))
import _tmpdirs as TMP  # noqa: E402

PD = ENGINE / "skills/product-design/scripts/product_design.py"
PB = ENGINE / "skills/product-build/scripts/product_build.py"
PC = ENGINE / "skills/product-change/scripts/product_change.py"
results: list[tuple[str, bool, str]] = []


def check(name, cond, detail=None):
    results.append((name, bool(cond), "" if cond else str(detail)[:900]))
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else f"  -- {str(detail)[:900]}"))


def sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def git(repo: Path, *args) -> str:
    return subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, check=True).stdout


def mkrepo(prefix: str) -> Path:
    p = TMP.mkdtemp(prefix)
    git(p, "init", "-q", "-b", "main")
    git(p, "config", "user.email", "t@example.com"); git(p, "config", "user.name", "t")
    (p / "README.md").write_text("x\n", encoding="utf-8")
    git(p, "add", "-A"); git(p, "commit", "-qm", "init")
    return p


def cli(script: Path, project: Path, *args, env: dict | None = None) -> tuple[int, dict]:
    e = dict(os.environ) | (env or {})
    p = subprocess.run([sys.executable, "-I", str(script), *map(str, args), "--project", str(project)], capture_output=True, text=True, env=e)
    try:
        return p.returncode, json.loads(p.stdout)
    except json.JSONDecodeError:
        return p.returncode, {"raw": (p.stdout + p.stderr)[-1500:]}


def w(repo: Path, rel: str, text: str) -> None:
    f = repo / rel
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(text, encoding="utf-8")


def tree_digest(*roots: Path) -> str:
    """폴더들의 모든 파일(경로·내용, .git 포함) 해시 — 읽기 전용 확인용."""
    h = hashlib.sha256()
    for root in roots:
        if not root.exists():
            h.update(f"{root}:absent\n".encode())
            continue
        for f in sorted(x for x in root.rglob("*") if x.is_file() and not x.is_symlink()):
            h.update(str(f).encode() + b"\0" + hashlib.sha256(f.read_bytes()).digest())
    return h.hexdigest()


# ---------------------------------------------------------------- S: 범위 분류·고정
G1 = ".ai-workflow/changes/CR-1/runs/R1/shots/a.png"
E1 = ".ai-workflow/changes/CR-1/runs/R1/report.json"
PROF = {"paths": {"exclude": [], "source": [], "tests": []}, "verify": {}, "execution": {"dependency_min": "verified"}}
PLAN = {"paths": {"allow": ["src/**"], "shared": []}}


def scope_repo() -> Path:
    r = mkrepo("scope-")
    w(r, ".gitignore", "node_modules/\n")
    w(r, "package.json", '{"name":"x"}\n')
    for f, t in (("src/a.ts", "a\n"), ("src/b.ts", "b\n"), ("docs/x.md", "x\n"), ("tests/a.test.ts", "t\n"), (E1, '{"r":1}\n')):
        w(r, f, t)
    git(r, "add", "-A"); git(r, "commit", "-qm", "base")
    w(r, G1, "png")              # 생성물(미추적·ignore 안 됨 → 기존 범위 계산에 섞임)
    w(r, "src/new.ts", "n\n")    # 검증 시점 미추적 제품 파일(범위 안)
    w(r, "docs/y.md", "y\n")     # 계획 밖 제출 제품 파일(미추적)
    return r


def batch_for(r: Path) -> dict:
    files = {f: "h" for f in (G1, E1, ".gitignore", "docs/x.md", "docs/y.md", "src/a.ts")}
    return {"status": "approved", "run": {"submitted": {"files": files}}, "verification": {"case_files": ["tests/a.test.ts"]}}


def t_scope() -> None:
    import pb_scope as SC
    import pb_verify as PV
    r = scope_repo()
    b = batch_for(r)
    sp = SC.split(r, PROF, PLAN, b, ["tests/a.test.ts"])
    check("S0 분류: 생성물·엔진 기록·ignore 규칙은 분리, 계획 밖 제출 제품 파일·AC 테스트는 product(extras)",
          sp["generated"] == [G1] and sp["engine_record"] == [E1] and sp["scope_rule"] == [".gitignore"]
          and {"src/a.ts", "src/b.ts", "src/new.ts", "docs/x.md", "docs/y.md", "tests/a.test.ts"} <= set(sp["product"])
          and set(sp["extras"]) == {"docs/x.md", "docs/y.md", "tests/a.test.ts"}, sp)
    sb, tree, deps = SC.make_basis(r, PROF, PLAN, b, ["tests/a.test.ts"], "native", PV.deps_tree(r, PROF))
    b["verification"].update(scope_tree=tree, scope_basis=sb, deps=deps)
    v = b["verification"]

    def why():
        return SC.scope_problem(r, PROF, PLAN, v) or ("deps" if SC.deps_now(r, PROF, PLAN, sb) != sb["deps"] else None)

    def back():
        git(r, "checkout", "-q", "--", ".")
        assert why() is None, why()

    check("S1 검증 직후 유효, 범위 키 = 제품 범위 해시", why() is None and SC.scope_key(r, PROF, PLAN, b) == tree and SC.identity(v) == tree, why())
    w(r, "src/a.ts", "a2\n")
    check("S2 계획 안 제품 파일 수정 → 무효", why() is not None and SC.scope_key(r, PROF, PLAN, b) != tree); back()
    (r / "src/b.ts").unlink()
    check("S3 제품 파일 삭제 → 무효", why() is not None); back()
    w(r, "src/c.ts", "c\n")
    check("S4 계획 패턴 안 새 제품 파일 → 무효(고정 목록 밖 추가도 감지)", why() is not None)
    (r / "src/c.ts").unlink()
    check("S4b 새 파일을 지우면 다시 유효", why() is None)
    git(r, "mv", "src/b.ts", "src/d.ts")
    check("S5 제품 파일 이동 → 무효", why() is not None)
    git(r, "mv", "src/d.ts", "src/b.ts"); back()
    w(r, "docs/x.md", "x2\n")
    check("S6 계획 밖 제출 제품 파일(정당한 범위 밖 변경) 수정 → 무효", why() is not None); back()
    (r / "docs/y.md").unlink()
    check("S6b 계획 밖 제출 제품 파일 삭제 → 무효", why() is not None)
    w(r, "docs/y.md", "y\n")
    w(r, "tests/a.test.ts", "t2\n")
    check("S7 AC 테스트 파일 수정 → 무효", why() is not None); back()
    legacy0 = PV.tree_hash(r, PV.batch_scope_files(r, PROF, PLAN, b, ["tests/a.test.ts"]))
    (r / G1).unlink()
    legacy1 = PV.tree_hash(r, PV.batch_scope_files(r, PROF, PLAN, b, ["tests/a.test.ts"]))
    ok_del = why() is None
    w(r, ".ai-workflow/changes/CR-1/runs/R2/shots/b.png", "png2")
    ok_new = why() is None
    w(r, ".ai-workflow/changes/CR-2/runs/R9/shots/a.png", "png")
    ok_move = why() is None
    shutil.rmtree(r / ".ai-workflow/changes/CR-2"); shutil.rmtree(r / ".ai-workflow/changes/CR-1/runs/R2"); w(r, G1, "png")
    check("S8 생성물 삭제·생성·이동·복원은 고정 범위 판정과 무관(기존 계산은 삭제만으로 범위 해시가 바뀜 — ISSUE-01 재현)",
          ok_del and ok_new and ok_move and why() is None and legacy0 != legacy1, (ok_del, ok_new, ok_move, why()))
    w(r, E1, '{"r":2}\n')
    check("S9 엔진 기록(CR report.json) 변경은 Build 범위 판정과 무관(무결성은 Design evidence_integrity가 판단)", why() is None); back()
    w(r, "package.json", '{"name":"y"}\n')
    check("S10 루트 의존성 파일 변경 → 무효", why() == "deps"); back()
    w(r, "src/package.json", '{"name":"sub"}\n')
    check("S10b 범위에 영향을 주는 새 의존성 파일 추가 → 무효", why() is not None)
    (r / "src/package.json").unlink()
    w(r, ".gitignore", "node_modules/\n*.tmp\n")
    check("S11 범위를 바꾸지 않는 ignore 규칙 변경 → 유효(경고만)", why() is None
          and any("ignore 규칙이 바뀌었" in x for x in SC.warnings(r, PROF, PLAN, v)), SC.warnings(r, PROF, PLAN, v))
    w(r, ".gitignore", "node_modules/\nsrc/a.ts\n")
    check("S11b 이미 추적 중인 제품 파일에 ignore 추가 → 범위 그대로(유효), 경고로 알림", why() is None
          and any("추적 중인 제품 파일" in x for x in SC.warnings(r, PROF, PLAN, v)), SC.warnings(r, PROF, PLAN, v))
    w(r, ".gitignore", "node_modules/\nsrc/new.ts\n")
    check("S12 미추적 제품 파일을 ignore로 범위에서 숨김 → 무효", why() is not None, why())
    w(r, ".gitignore", "node_modules/\ndocs/y.md\n")
    check("S12b 계획 밖 제출 제품 파일(미추적)을 ignore로 숨김 → 무효(Git에서 재현 불가)", why() is not None and "ignore" in (why() or ""), why())
    back()


def t_migrate() -> None:
    """기존 검증 고정: 기존 방식으로 지금 유효할 때만 고정, 무효 배치는 무효 그대로."""
    import copy
    import pb_compact as CP
    import pb_scope as SC
    import pb_verify as PV
    import product_build as PBm
    r = scope_repo()
    b1, b2 = batch_for(r), batch_for(r)
    for b in (b1, b2):
        b["verification"]["scope_tree"] = PV.tree_hash(r, PV.batch_scope_files(r, PROF, PLAN, b, ["tests/a.test.ts"]))
        b["verification"]["deps"] = PV.deps_affecting(PV.deps_tree(r, PROF), PV.batch_scope_files(r, PROF, PLAN, b, ["tests/a.test.ts"]))
    b2["verification"]["scope_tree"] = "stale-before-migration"
    st = {"batches": {"B1": b1, "B2": b2}}
    saved = {k: getattr(PBm, k) for k in ("load_run", "amendment_stale_reason", "load_profile", "_plan_batches")}
    PBm.load_run = lambda project, v: {"ok": True}
    PBm.amendment_stale_reason = lambda *a, **k: None
    PBm.load_profile = lambda project: (PROF, None)
    PBm._plan_batches = lambda project: {"B1": PLAN, "B2": PLAN}
    try:
        fz = CP.freeze_plan(r, st)
        check("S13 기존 방식으로 유효한 배치만 고정(migrated), 무효 배치는 고정하지 않음",
              set(fz["freeze"]) == {"B1"} and "B2" in fz["skipped"], fz["skipped"])
        st2 = copy.deepcopy(st)
        CP.apply_freeze(st2, fz["freeze"])
        n = CP.strip_generated(st2)
        nb1, nb2 = st2["batches"]["B1"], st2["batches"]["B2"]
        check("S14 고정 뒤 범위 키 = 기존 scope_tree(승인·EM·UI 연결 유지), 유효 그대로",
              SC.scope_key(r, PROF, PLAN, nb1) == b1["verification"]["scope_tree"] and PBm.freshness(r, PROF, "B1", nb1, PLAN) is None)
        check("S15 생성 경로 정리는 고정된 배치만(무효·미고정 배치 기록은 그대로)",
              G1 not in nb1["run"]["submitted"]["files"] and G1 in nb2["run"]["submitted"]["files"] and "B2" in (n.get("held_unfixed") or []), n)
        check("S16 무효 배치는 이관 뒤에도 무효(이관으로 유효해지지 않음)", PBm.freshness(r, PROF, "B2", nb2, PLAN) is not None)
        (r / G1).unlink()
        check("S17 고정 뒤 생성물이 정리돼도 유효(기존 방식이면 무효였을 변경)",
              PBm.freshness(r, PROF, "B1", nb1, PLAN) is None and PBm.freshness(r, PROF, "B1", copy.deepcopy(b1), PLAN) is not None)
        w(r, "src/a.ts", "changed\n")
        k = SC.scope_key(r, PROF, PLAN, nb1)
        check("S18 고정 뒤 제품 변경 → 무효, 범위 키도 기존 값과 달라짐(승인 연결 끊김)",
              PBm.freshness(r, PROF, "B1", nb1, PLAN) is not None and k.startswith("changed:") and k != b1["verification"]["scope_tree"])
        git(r, "checkout", "-q", "--", "src/a.ts")
        w(r, "src/zz.ts", "new\n")
        check("S19 고정 목록 밖 새 제품 파일도 감지", PBm.freshness(r, PROF, "B1", nb1, PLAN) is not None)
        (r / "src/zz.ts").unlink()
        fz2 = CP.freeze_plan(r, st2)
        check("S20 반복 실행 안전: 이미 고정된 배치는 다시 고정하지 않음", "B1" not in fz2["freeze"], fz2)
    finally:
        for k, x in saved.items():
            setattr(PBm, k, x)


# ---------------------------------------------------------------- R: 보관소 복구 등급·해제
def t_release() -> None:
    import pd_temp as TP
    bare = TMP.mkdtemp("scope-bare-") / "remote.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(bare)], check=True)
    r = mkrepo("scope-rel-")
    w(r, "state.json", '{"v":1}\n')
    git(r, "add", "-A"); git(r, "commit", "-qm", "s1")
    git(r, "remote", "add", "origin", str(bare)); git(r, "push", "-q", "-u", "origin", "main")
    a1 = TP.archive_create(r, ["state.json"], "t", {"engine": "product-change"})
    man = json.loads((Path(a1["location"]) / TP.ARCHIVE_MANIFEST).read_text())
    rc = TP.archive_recoverability(r, a1["location"])
    check("R1 manifest v2: 원본 커밋·브랜치·원격·파일별 blob 기록, 원격에서 도달 → durable",
          man["manifest_version"] == 2 and man["git"]["origin_commit"] and man["files"]["state.json"]["git_blob"]
          and rc["grades"] == {"state.json": "durable"} and rc["all_git_recoverable"], (man.get("git"), rc["grades"]))
    x = TP.archive_release(r, a1["location"])
    check("R2 durable이면 해제(실제 복원·SHA-256 비교 통과)", x["ok"] and not Path(a1["location"]).exists(), x)
    w(r, "state.json", '{"v":2}\n'); git(r, "commit", "-qam", "s2")  # 푸시 안 함
    a2 = TP.archive_create(r, ["state.json"], "t", {"engine": "product-change"})
    g2 = TP.archive_recoverability(r, a2["location"])["grades"]
    try:
        TP.archive_release(r, a2["location"]); e2 = None
    except TP.TempPathError as e:
        e2 = e.code
    try:
        TP.archive_release(r, a2["location"], True, ""); e2b = None
    except TP.TempPathError as e:
        e2b = e.code
    x = TP.archive_release(r, a2["location"], True, "로컬 커밋만 있음을 확인함(시험)")
    check("R3 로컬 커밋에만 있으면 local_only: 기본 거부, 위험 확인+사용자 문장이 있을 때만 해제",
          g2 == {"state.json": "local_only"} and e2 == "archive_local_history_only" and e2b is not None and x["ok"], (g2, e2, e2b, x))
    w(r, "state.json", '{"v":3}\n')  # 커밋 전 원본
    a3 = TP.archive_create(r, ["state.json"], "t", {"engine": "product-change"})
    g3 = TP.archive_recoverability(r, a3["location"])["grades"]
    try:
        TP.archive_release(r, a3["location"], True, "x"); e3 = None
    except TP.TempPathError as e:
        e3 = e.code
    check("R4 커밋되지 않은 원본은 해제 불가(위험 확인으로도 불가)", g3["state.json"] not in TP.RELEASABLE and e3 is not None
          and Path(a3["location"]).is_dir(), (g3, e3))
    git(r, "commit", "-qam", "s3"); git(r, "push", "-q")
    head = git(r, "rev-parse", "HEAD").strip()
    git(r, "checkout", "-q", "--detach", head)
    w(r, "state.json", '{"v":4}\n'); git(r, "commit", "-qam", "detached")
    a4 = TP.archive_create(r, ["state.json"], "t", {"engine": "product-change"})
    rc4 = TP.archive_recoverability(r, a4["location"])
    try:
        TP.archive_release(r, a4["location"], True, "x"); e4 = None
    except TP.TempPathError as e:
        e4 = e.code
    check("R5 분리된 HEAD에서만 도달하는 원본은 detached_only로 따로 보고·해제 불가",
          rc4["grades"]["state.json"] == "detached_only" and rc4["origin"]["detached"] and e4 is not None, (rc4["grades"], e4))
    git(r, "checkout", "-q", "main")
    a5 = TP.archive_create(r, ["state.json"], "t", {"engine": "product-change"})
    TP.archive_mark_applying(a5["location"], {"engine": "product-change"})
    try:
        TP.archive_release(r, a5["location"]); e5 = None
    except TP.TempPathError as e:
        e5 = e.code
    check("R6 적용 중(중단) 표시가 있는 보관소는 해제 불가", e5 == "archive_in_use" and Path(a5["location"]).is_dir(), e5)
    TP.archive_clear_applying(a5["location"])
    m5 = Path(a5["location"]) / TP.ARCHIVE_MANIFEST
    man5 = json.loads(m5.read_text())
    man5.pop("manifest_version", None); man5.pop("git", None)
    for f in man5["files"].values():
        f.pop("git_blob", None)
    m5.write_text(json.dumps(man5, ensure_ascii=False, indent=2) + "\n")
    rc5 = TP.archive_recoverability(r, a5["location"])
    check("R7 manifest v1(이전 엔진) 호환: 등급 계산·보고", rc5["manifest_version"] == 1 and rc5["grades"].get("state.json") in ("durable", "local_only"), rc5)
    sh = TMP.mkdtemp("scope-shallow-") / "c"
    subprocess.run(["git", "clone", "-q", "--depth", "1", f"file://{bare}", str(sh)], check=True)
    a6 = TP.archive_create(sh, ["state.json"], "t", {"engine": "product-change"})
    rc6 = TP.archive_recoverability(sh, a6["location"])
    check("R8 얕은 복제(shallow)는 원본 정보에 따로 표시", rc6["origin"]["shallow"] is True, rc6["origin"])


# ---------------------------------------------------------------- F: 자동 복구·fault injection
def change_repo() -> Path:
    import product_change as PCm
    r = mkrepo("scope-fault-")
    st = {"schema": PCm.SCHEMA_V1, "enabled": True, "seq": 1, "packages": {
        "CP-001": {"id": "CP-001", "status": "approved", "impact": {"items": [{"id": "x", "kind": "file", "path": "src/a.ts"}], "digest": "D"},
                   "contract_approvals": [{"impact_digest": "D"}], "contract": {"scope": {"purpose": "p"}}}}}
    w(r, ".ai-workflow/change.json", json.dumps(st, ensure_ascii=False, indent=2) + "\n")
    git(r, "add", "-A"); git(r, "commit", "-qm", "change")
    return r


def t_faults() -> None:
    import pd_temp as TP
    r = change_repo()
    p = r / ".ai-workflow/change.json"
    s0 = sha(p)
    code, x = cli(PC, r, "state-compact", "--apply", "--note", "시험", env={"AIW_SIMULATE_COMPACT_FAIL": "judgment_change"})
    check("F1 적용 뒤 판정 변화(시뮬레이션) → 자동 복구, 상태 파일 원본 그대로, 중단 표시 없음",
          code == 2 and (x.get("result") or {}).get("rolled_back") and sha(p) == s0 and not TP.interrupted_archives(r), x.get("result") or x)
    code, x = cli(PC, r, "state-compact", "--apply", "--note", "시험", env={"AIW_SIMULATE_COMPACT_FAIL": "after_save"})
    check("F2 적용 중 예외 → 자동 복구", code == 2 and (x.get("result") or {}).get("rolled_back") and sha(p) == s0, x.get("result") or x)
    code, x = cli(PC, r, "state-compact", "--apply", "--note", "시험", env={"AIW_SIMULATE_COMPACT_FAIL": "crash_after_save"})
    mids = TP.interrupted_archives(r)
    code2, d2 = cli(PC, r, "state-compact")
    code3, x3 = cli(PC, r, "state-compact", "--apply", "--note", "다시", "--accept-unstaged")
    check("F3 상태 기록 뒤 중단 → 적용 중 표시가 남고, 다음 이관은 막힘(자동 마무리 없음)",
          code == 3 and len(mids) == 1 and any("중단된 이관" in q for q in d2.get("preconditions") or []) and code3 == 2
          and x3.get("error") == "compaction_preconditions", (code, mids, d2.get("preconditions"), x3))
    code, x = cli(PC, r, "state-compact", "--restore", mids[0], "--note", "중단 복구")
    st = json.loads(p.read_text())
    check("F4 중단 복구: 원본으로 되돌리고 표시 정리, 복구 기록", code == 0 and x.get("interrupted") and not TP.interrupted_archives(r)
          and st["schema"] != "change/v2" and st["migrations"][-1]["event"] == "restored", x)
    git(r, "commit", "-qam", "restored")
    w(r, ".ai-workflow/build.json", "{")  # Build 판정을 확인할 수 없는 상태
    s1 = sha(p)
    n_arch = len(TP.archives(r))
    code, x = cli(PC, r, "state-compact", "--apply", "--note", "시험")
    check("F5 다른 엔진 판정을 확인할 수 없으면 적용하지 않음(쓰기 0, 보관소도 만들지 않음)",
          code == 2 and sha(p) == s1 and len(TP.archives(r)) == n_arch, x)
    (r / ".ai-workflow/build.json").unlink()
    code, x = cli(PC, r, "state-compact", "--apply", "--note", "시험")
    code2, x2 = cli(PC, r, "state-compact", "--apply", "--note", "다시")
    check("F6 정상 적용 뒤 반복 실행 안전", code == 0 and x.get("applied") and code2 == 0 and "없습니다" in x2.get("next", ""), (x, x2))


# ---------------------------------------------------------------- C: 정리 fail-closed
def t_cleanup() -> None:
    import time
    import pd_screens as SCR
    import pd_temp as TP
    import product_build as PBm
    import product_change as PCm
    r = mkrepo("scope-clean-")
    for run in ("R1", "R2"):
        w(r, f".ai-workflow/changes/CR-1/runs/{run}/report.json", "{}")
    old = time.time() - 30 * 86400
    for f in (r / ".ai-workflow/changes/CR-1/runs/R1").rglob("*"):
        os.utime(f, (old, old))
    os.utime(r / ".ai-workflow/changes/CR-1/runs/R1", (old, old))
    st = {"changes": {"items": {"CR-1": {"status": "approved", "verification": {"screen_verification": {"run_id": "R2"}}}}, "chain": []}}
    orig = TP.build_scope_refs

    def boom(project):
        raise TP.TempPathError("scope_refs_unavailable", "시뮬레이션")
    try:
        TP.build_scope_refs = boom
        x = SCR.prune_change_runs(r, st, apply=True, auto=False)
        check("C1 Build 범위 확인 실패 → CR 실행 정리 삭제 0(fail-closed)", x["ok"] is False and (r / ".ai-workflow/changes/CR-1/runs/R1").is_dir()
              and not x.get("removed_runs"), x)
        TP.build_scope_refs = lambda project: {".ai-workflow/changes/CR-1/runs/R1/report.json"}
        x = SCR.prune_change_runs(r, st, apply=True, auto=False)
        check("C2 Build 검증 범위가 읽는 실행은 보존(build_scope)", (r / ".ai-workflow/changes/CR-1/runs/R1").is_dir()
              and x["kept"]["CR-1"].get("R1") == "build_scope", x)
        TP.build_scope_refs = lambda project: set()
        x = SCR.prune_change_runs(r, st, apply=True, auto=False)
        check("C3 범위 밖 대체 실행은 정상 정리", not (r / ".ai-workflow/changes/CR-1/runs/R1").exists() and (r / ".ai-workflow/changes/CR-1/runs/R2").is_dir(), x)
        # 패키지 보관본
        pst = {"packages": {"CP-1": {"status": "approved", "history": [{"event": "finalized", "at": "2020-01-01T00:00:00Z"}]}}}
        w(r, f"{PCm.WORK_DIR}/CP-1/pre/src/a.ts", "old\n")
        TP.build_scope_refs = boom
        x = PCm.cleanup_package_backups(r, pst, apply=True, auto=False)
        check("C4 패키지 보관본: 범위 확인 실패 → 삭제 0", (x or {}).get("warning") == "artifact_cleanup_failed"
              and (r / f"{PCm.WORK_DIR}/CP-1/pre/src/a.ts").is_file(), x)
        TP.build_scope_refs = lambda project: {f"{PCm.WORK_DIR}/CP-1/pre/src/a.ts"}
        x = PCm.cleanup_package_backups(r, pst, apply=True, auto=False)
        check("C5 패키지 보관본: Build 범위가 읽는 파일은 보존", (r / f"{PCm.WORK_DIR}/CP-1/pre/src/a.ts").is_file() and x["removed_files"] == 0, x)
        # 저장소 안 TEMP 폴백
        base = r / TP.REPO_FALLBACK_REL
        d = base / "runs" / "misc" / "old-run"
        w(d, TP.RUN_META, json.dumps({"format": TP.TEMP_FORMAT, "project": str(r)}))
        w(d, "x.txt", "x")
        for f in [d / TP.RUN_META, d / "x.txt", d]:
            os.utime(f, (old, old))
        TP.build_scope_refs = boom
        x = TP.clean(r, apply=True, days=1)
        check("C6 저장소 안 TEMP 정리: 범위 확인 실패 → 삭제 0", x["ok"] is False and d.is_dir(), x)
        TP.build_scope_refs = lambda project: {os.path.relpath(d / "x.txt", r)}
        x = TP.clean(r, apply=True, days=1)
        check("C7 저장소 안 TEMP: Build 범위가 읽는 폴더는 보존", d.is_dir() and x["removed"] == 0 and x["referenced"] >= 1, x)
        TP.build_scope_refs = lambda project: set()
        x = TP.clean(r, apply=True, days=1)
        check("C7b 범위 밖 기한 지난 저장소 안 TEMP는 정상 정리", not d.exists() and x["removed"] == 1, x)
    finally:
        TP.build_scope_refs = orig
    # Build 증거 정리: 범위 확인 실패 → 삭제 0
    saved = PBm.scope_refs
    try:
        def boom2(*a, **k):
            raise RuntimeError("시뮬레이션")
        PBm.scope_refs = boom2
        ev = r / PBm.PV.EVIDENCE_REL / "B1/runs/OLD"
        w(ev, "run.json", "{}")
        x = PBm.prune_evidence(r, {"batches": {}}, True)
        check("C8 Build 증거 정리: 범위 확인 실패 → 삭제 0", x["ok"] is False and ev.is_dir(), x)
    finally:
        PBm.scope_refs = saved


# ---------------------------------------------------------------- G: 권장 ignore v2
def t_gitignore() -> None:
    import pd_gitignore as GI
    import pd_temp as TP
    ver, rec = GI.recommended()
    check("G0 권장 블록 v2: 캡처(shots/)만 제외, CR 실행 폴더 전체(runs/) 제외 규칙 없음",
          ver == "v2" and ".ai-workflow/changes/*/runs/*/shots/" in rec.splitlines() and ".ai-workflow/changes/*/runs/" not in rec.splitlines())
    r = mkrepo("scope-gi-")
    user_top, user_bottom = "node_modules/\n# 사용자 규칙\n*.local\n", "\n# 사용자 꼬리 규칙\n.cache/\n"
    v1 = rec.replace("recommended v2", "recommended v1").replace(".ai-workflow/changes/*/runs/*/shots/", ".ai-workflow/changes/*/runs/")
    w(r, ".gitignore", user_top + v1 + user_bottom)
    w(r, ".ai-workflow/changes/CR-1/runs/R1/report.json", "{}")
    git(r, "add", "-A"); git(r, "add", "-f", ".ai-workflow/changes/CR-1/runs/R1/report.json"); git(r, "commit", "-qm", "gi")
    before = tree_digest(r)
    x = GI.plan(r)
    check("G1 dry-run: v1 블록 → v2 차이 표시, 파일 무변경", x["ok"] and x["change"] and x["current_version"] == "v1" and x["diff"]
          and tree_digest(r) == before, x.get("diff"))
    orig = TP.judgment_all
    calls = {"n": 0}

    def flaky(project):
        calls["n"] += 1
        return {"x": calls["n"]}
    try:
        TP.judgment_all = flaky
        raw0 = (r / ".gitignore").read_bytes()
        y = GI.apply(r, "시험")
        check("G2 적용 뒤 판정이 달라지면 원래 .gitignore로 되돌림", not y["applied"] and y.get("rolled_back") and (r / ".gitignore").read_bytes() == raw0, y)
    finally:
        TP.judgment_all = orig
    TP.judgment_all = lambda project: {"same": True}
    try:
        y = GI.apply(r, "시험")
        txt = (r / ".gitignore").read_text()
        check("G3 적용: 표식 사이만 v2로, 블록 밖 사용자 규칙은 바이트 그대로", y["applied"] and txt.startswith(user_top) and txt.endswith(user_bottom)
              and "recommended v2" in txt and "recommended v1" not in txt, txt[-200:])
        y2 = GI.apply(r, "다시")
        check("G4 반복 실행 안전(변경 없음)", not y2["applied"] and not y2["change"], y2)
        w(r, ".gitignore", user_top)
        w(r, "test-results/keep.ts", "product?\n")
        y3 = GI.apply(r, "시험")
        check("G5 적용하면 미추적 제품 파일이 새로 제외되는 경우 거부(제품 숨김 방지)", not y3["applied"] and y3.get("error") == "would_hide_product"
              and (r / ".gitignore").read_text() == user_top, y3)
        w(r, ".gitignore", user_top + v1 + v1)
        y4 = GI.plan(r)
        check("G6 표식이 여러 개면 문제로 보고하고 바꾸지 않음", not y4["ok"] and y4["problems"], y4)
        # 근사(블록만 매칭)로는 안 보이는 숨김: 관리 블록 안의 사용자 ! 예외가 블록 교체로 사라지면 블록 밖 규칙이 다시 숨김
        neg = v1.replace(".ai-workflow/tmp/\n", ".ai-workflow/tmp/\n!src/keep.gen.ts\n", 1)
        w(r, ".gitignore", "*.gen.ts\n" + neg)
        w(r, "src/keep.gen.ts", "product\n")
        raw1 = (r / ".gitignore").read_bytes()
        p8 = GI.plan(r)
        y8 = GI.apply(r, "시험")
        check("G8 dry-run 근사가 놓친 숨김(블록 안 ! 예외 제거)도 적용 때 실제 Git 기준으로 확인해 되돌림",
              "!src/keep.gen.ts" in neg and not p8["newly_ignored_product"] and not y8["applied"] and y8.get("rolled_back")
              and any("실제 Git 기준" in q and "src/keep.gen.ts" in q for q in y8.get("problems") or []) and (r / ".gitignore").read_bytes() == raw1, y8)
        (r / "src/keep.gen.ts").unlink()
    finally:
        TP.judgment_all = orig
    import pd_screens as SCR
    r2 = mkrepo("scope-gi2-")
    w(r2, ".gitignore", ".ai-workflow/changes/*/runs/\n")
    w(r2, ".ai-workflow/changes/CR-1/runs/R1/report.json", "{}")
    st = {"changes": {"items": {"CR-1": {"status": "in_review", "verification": {"screen_verification": {"run_id": "R1", "report_sha256": "x"}}}}, "chain": []}}
    try:
        ig = SCR.evidence_integrity(r2, st)
        ok = ig.get("ignored_untracked") == [".ai-workflow/changes/CR-1/runs/R1/report.json"]
    except Exception as e:  # noqa: BLE001
        ok, ig = False, repr(e)
    check("G7 승인 근거가 ignore에 걸려 추적되지 않으면 evidence_integrity 경고(ignored_untracked)", ok, ig)


# ---------------------------------------------------------------- A: 읽기 전용 감사
def t_readonly() -> None:
    import pd_temp as TP
    r = change_repo()
    w(r, ".ai-workflow/change.json", (r / ".ai-workflow/change.json").read_text())
    bases = TP._project_bases(r)
    cmds = [(PC, "status"), (PC, "judgment-snapshot"), (PC, "state-compact"), (PC, "artifact-clean"),
            (PB, "judgment-snapshot"), (PB, "scope-refs"), (PB, "state-compact"),
            (PD, "judgment-snapshot"), (PD, "artifact-compact"), (PD, "gitignore-check"), (PD, "artifact-clean")]
    changed = []
    for script, cmd in cmds:
        before = tree_digest(r, *bases)
        cli(script, r, cmd)
        if tree_digest(r, *bases) != before:
            changed.append(f"{script.name} {cmd}")
    check("A1 조회·dry-run 명령(status·judgment-snapshot·scope-refs·state-compact·artifact-compact·artifact-clean·gitignore-check)은 프로젝트·TEMP를 바꾸지 않음",
          not changed, changed)


def main() -> int:
    t_scope()
    t_migrate()
    t_release()
    t_faults()
    t_cleanup()
    t_gitignore()
    t_readonly()
    bad = [r for r in results if not r[1]]
    print(f"\n{len(results) - len(bad)}/{len(results)} passed")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(TMP.run(main))
