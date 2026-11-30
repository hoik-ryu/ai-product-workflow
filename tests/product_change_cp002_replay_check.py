#!/usr/bin/env python3
"""실제 변경 패키지 CP-002(배드민턴 SMAPSH: 청백전 정책 5건 + SCR-112 대시보드형)를 **복제본**에서 개선 전·후 엔진으로 재현해 비교합니다.

- 원본 저장소는 읽기만 합니다(`git clone`으로 복제, 원본 경로에서는 실행 거부). 복제본·엔진 사본은 --workdir 아래에 만들고 호출자가 정리합니다.
- 개선 전 엔진: 엔진 저장소의 커밋(기본 HEAD)을 `git archive`로 풀어 씁니다. 개선 후 엔진: 현재 작업 트리.
- 두 엔진에 같은 'AI 행동 규칙'을 적용합니다: 엔진이 알려 준 공백·경고는 승인 요청 전에 계약에 반영(사용자 개입 아님),
  승인 뒤 엔진이 멈추거나(escalated) 실행이 막히면 계약을 개정해 사용자 재승인(사용자 개입 1회).
- 재현 단계: 계약 열기·승인 → 기획 r16 적용·snapshot-planning → 디자인 CR 범위·영향 화면 → 계약 밖 회귀 배치 차단 여부 → 재작업 위험 배치 시작 조건
  → (실제 finalize 직전 상태를 커밋 c0ca6f0과 r13 계획 승인으로 재구성) build finalize → 계획 check.
- 재현할 수 없는 단계(실제 배치 구현·검증, 프리뷰 빌드·화면 실측, 배치 시작 때 미커밋 파일 확인)는 '미재현'으로 기록합니다.

실행: python3 tests/product_change_cp002_replay_check.py --workdir <빈 임시 디렉터리> [--original <원본 경로>] [--old-rev HEAD] [--json <결과 파일>]
"""
from __future__ import annotations

import argparse
import copy
import json
import os
import subprocess
import sys
from pathlib import Path

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
ENGINE = HERE.parent
BASE, RESULT = "b5e5925", "c0ca6f0"   # CP-002 시작 커밋, CP-002 반영 커밋(원본 저장소 이력)
R5_REGRESSION = ["B0", "B7", "B12", "B13", "B14", "B18"]  # 원래 r5에서 엔진 규칙 때문에 추가한 회귀 배치
results: list[tuple[str, bool, str]] = []


def check(name, cond, detail=None):
    results.append((name, bool(cond), "" if cond else str(detail)[:600]))
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else f"  -- {str(detail)[:600]}"))


def sh(*a, cwd=None, check_=True) -> str:
    p = subprocess.run(list(map(str, a)), cwd=cwd, capture_output=True, text=True)
    if check_ and p.returncode != 0:
        raise RuntimeError(f"{a}: {p.stderr[-400:]}")
    return p.stdout


def show(repo: Path, rev: str, rel: str) -> bytes | None:
    p = subprocess.run(["git", "show", f"{rev}:{rel}"], cwd=repo, capture_output=True)
    return p.stdout if p.returncode == 0 else None


class Engine:
    def __init__(self, name: str, root: Path):
        self.name, self.root = name, root
        self.sk = root / "skills"

    def run(self, skill: str, script: str, *args, project: Path):
        env = {k: v for k, v in os.environ.items() if k in ("PATH", "HOME")}
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        p = subprocess.run([sys.executable, "-I", str(self.sk / skill / "scripts" / script), *map(str, args), "--project", str(project)],
                           capture_output=True, text=True, env=env)
        try:
            return p.returncode, json.loads(p.stdout)
        except json.JSONDecodeError:
            return p.returncode, {"raw": (p.stdout + p.stderr)[-1500:]}

    def pc(self, d, *a):
        return self.run("product-change", "product_change.py", *a, project=d)

    def pd(self, d, *a):
        return self.run("product-design", "product_design.py", *a, project=d)

    def pb(self, d, *a):
        return self.run("product-build", "product_build.py", *a, project=d)

    def py(self, code: str, *args) -> dict:
        """엔진 판정 함수를 그 엔진 경로로 불러 계산(읽기 전용)."""
        env = {k: v for k, v in os.environ.items() if k in ("PATH", "HOME")}
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        paths = [str(self.sk / s / "scripts") for s in ("product-build", "product-design", "product-change")]
        pre = f"import sys, json\nsys.dont_write_bytecode=True\nsys.path[:0]={paths!r}\nARGS={list(args)!r}\n"
        p = subprocess.run([sys.executable, "-I", "-c", pre + code], capture_output=True, text=True, env=env)
        try:
            return json.loads(p.stdout.strip().splitlines()[-1])
        except (json.JSONDecodeError, IndexError):
            return {"error": (p.stdout + p.stderr)[-1500:]}


def clone(original: Path, dst: Path, rev: str) -> Path:
    sh("git", "clone", "-q", "--no-local", str(original), str(dst))
    sh("git", "checkout", "-q", rev, cwd=dst)
    sh("git", "config", "user.email", "replay@example.invalid", cwd=dst)
    sh("git", "config", "user.name", "replay", cwd=dst)
    return dst


def apply_rev(d: Path, rev: str, rels: list[str]) -> None:
    for rel in rels:
        b = show(d, rev, rel)
        p = d / rel
        if b is None:
            p.unlink(missing_ok=True)
        else:
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(b)


def changed_files(d: Path, prefix: list[str]) -> list[str]:
    return [x for x in sh("git", "diff", "--name-only", "--no-renames", BASE, RESULT, "--", *prefix, cwd=d).splitlines() if x]


# ---------------------------------------------------------------- 계약 초안(두 엔진 공통 출발점)
def first_draft(d: Path, new: Engine) -> dict:
    r7 = json.loads(show(d, RESULT, "docs/changes/CP-002.json"))
    c = copy.deepcopy(r7)
    # 기획 실제 차이(개선 후 규칙) — 원래 r1도 US-014·US-015 없이 시작했고 r4에서 엔진 판정 때문에 추가함
    diff = new.py("import pc_graph as G, subprocess\n"
                  "def at(rev): return {f: subprocess.run(['git','show',f'{rev}:{f}'],cwd=ARGS[0],capture_output=True,text=True).stdout for f in G.PLANNING_FILES}\n"
                  "print(json.dumps(G.planning_diff(at(ARGS[1]), at(ARGS[2]))))", str(d), BASE, RESULT)
    c["ids"]["modify"] = sorted(diff["modified"])
    # 실제로 바뀐 디자인 단위(문서 차이) = 바꿀 범위. 나머지 r7 단위(영향 분석 결과)는 각 엔진의 공백 처리 규칙으로 다룸
    units = new.py("import pd_change as CH, subprocess, re\nfrom pd_core import strip_fences, blocks_by_heading\nout=set()\n"
                   "for rel in ARGS[3:]:\n"
                   "  o=subprocess.run(['git','show',f'{ARGS[1]}:{rel}'],cwd=ARGS[0],capture_output=True,text=True).stdout\n"
                   "  n=subprocess.run(['git','show',f'{ARGS[2]}:{rel}'],cwd=ARGS[0],capture_output=True,text=True).stdout\n"
                   "  o,n=strip_fences(o),strip_fences(n)\n"
                   "  out|=set(CH.package_changed_ids(o,n))\n"
                   "  ov,nv=blocks_by_heading(o,3,'VD'),blocks_by_heading(n,3,'VD'); out|={k for k in set(ov)|set(nv) if ov.get(k)!=nv.get(k)}\n"
                   "print(json.dumps(sorted(x for x in out if re.match(r'(UXD|SCR|CMP|VD)-',x))))",
                   str(d), BASE, RESULT, *changed_files(d, ["docs/design"]))
    c["design"]["units"] = sorted({u.split("-ST")[0] for u in units})
    c["build"]["regression"] = [b for b in r7["build"]["regression"] if b not in R5_REGRESSION + ["B5"]]
    c["risky_ops"] = []          # 원래 r1–r5에는 없었고 batch-start 차단 뒤 r6·r7에서 추가함
    c.pop("review", None)
    return c


def amend(eng: Engine, d: Path, work: Path, pid: str, c: dict, tag: str, reason: str):
    f = work / f"{eng.name}-{tag}.json"
    f.write_text(json.dumps(c, ensure_ascii=False, indent=2))
    return eng.pc(d, "amend-contract", "--id", pid, "--contract", f, "--reason", reason)


def apply_gaps(eng: Engine, c: dict, out: dict) -> bool:
    """엔진이 알려 준 공백·경고를 계약에 반영(AI 규칙). 바꾼 것이 있으면 True."""
    g = out.get("gaps") or {}
    hint = out.get("fill_hint") or {}
    before = json.dumps(c, sort_keys=True)
    if eng.name == "new":
        if hint.get("review"):
            c["review"] = sorted(set(c.get("review") or []) | set(hint["review"]))
        if hint.get("risky_ops"):
            c["risky_ops"] = sorted(set(c.get("risky_ops") or []) | set(hint["risky_ops"]))
        if g.get("planning_ids"):
            c["ids"]["modify"] = sorted(set(c["ids"]["modify"]) | set(g["planning_ids"]))
    else:  # 개선 전 Skill 지침: 영향 단위·배치·코드 파일을 모두 계약 범위에 넣음
        c["design"]["units"] = sorted(set(c["design"]["units"]) | set(g.get("design_units") or []))
        c["build"]["regression"] = sorted(set(c["build"]["regression"]) | set(g.get("batches") or []))
        c["files"] = sorted(set(c["files"]) | set(g.get("code_files") or []))
        if g.get("planning_ids"):
            c["ids"]["modify"] = sorted(set(c["ids"]["modify"]) | set(g["planning_ids"]))
    return json.dumps(c, sort_keys=True) != before


def replay(eng: Engine, original: Path, work: Path) -> dict:
    m = {"engine": eng.name, "asks": [], "revisions": 1, "escalations": [], "scope_expansions": [], "notes": []}
    d = clone(original, work / f"clone-{eng.name}", BASE)
    c = first_draft(d, NEW)
    f = work / f"{eng.name}-draft.json"
    f.write_text(json.dumps(c, ensure_ascii=False, indent=2))
    code, out = eng.pc(d, "open", "--contract", f)
    if code != 0:
        m["error"] = out
        return m
    pid = out["id"]
    m["open"] = {"gaps": {k: len(v) for k, v in (out.get("gaps") or {}).items()}, "risk_warnings": out.get("risk_warnings"),
                 "regression_scope": out.get("regression_scope")}
    for i in range(4):  # 승인 전 보완(사용자 개입 아님)
        if not (any((out.get("gaps") or {}).values()) or out.get("risk_warnings")):
            break
        if not apply_gaps(eng, c, out):
            break
        code, out = amend(eng, d, work, pid, c, f"pre{i}", "승인 전 공백 보완")
        m["revisions"] += 1
    code, out = eng.pc(d, "approve-contract", "--id", pid, "--note", "CP-002 변경 계약을 승인합니다.(재현)")
    m["asks"].append("1차 계약 승인")
    m["contract_ok"] = code == 0
    # ---- 기획 r16 적용 → snapshot-planning
    apply_rev(d, RESULT, changed_files(d, ["docs/planning"]))
    code, out = eng.pc(d, "snapshot-planning", "--id", pid)
    if code != 0 and out.get("error") == "contract_scope_exceeded":
        m["escalations"].append({"step": "snapshot-planning", "items": {k: len(v) for k, v in (out.get("items") or {}).items()}})
        m["scope_expansions"].append("기획 스냅샷: " + ", ".join(f"{k} {len(v)}" for k, v in (out.get("items") or {}).items() if v))
        apply_gaps(eng, c, {"gaps": out.get("items") or {}, "fill_hint": {"review": sorted(set((out.get("items") or {}).get("design_units") or []))}})
        code, out = amend(eng, d, work, pid, c, "snap", "기획 스냅샷 범위 초과")
        m["revisions"] += 1
        if out.get("status") == "awaiting_contract_approval":
            eng.pc(d, "approve-contract", "--id", pid, "--note", f"CP-002 개정 계약 승인 r{m['revisions']}(재현)")
            m["asks"].append("계약 재승인(기획 스냅샷 범위 초과)")
        code, out = eng.pc(d, "snapshot-planning", "--id", pid)
    m["snapshot_planning_ok"] = code == 0
    m["impact_expanded"] = (out.get("impact_expanded_review_only") or {}) if code == 0 else out
    # ---- 디자인: 패키지 CR 열고 실제 CR-002 결과 파일 적용 → 범위·영향 화면
    code, out = eng.pd(d, "change", "open", "--package", pid)
    cid = out.get("id")
    apply_rev(d, RESULT, changed_files(d, ["docs/design", "design-preview"]))
    code, out = eng.pd(d, "change", "scope", "--id", cid)
    dj = json.loads((d / ".ai-workflow/design.json").read_text())
    cr = dj["changes"]["items"][cid]
    m["design_scope"] = {"escalated": bool(out.get("escalated")), "screens": cr["scope"].get("screens"),
                         "violations": (out.get("package_violations") or [])[:5]}
    if out.get("escalated"):
        m["escalations"].append({"step": "design change scope", "violations": (out.get("package_violations") or [])[:5]})
    # ---- 계약 밖 회귀 배치(공용 파일 변경) 검증 차단 여부(엔진 판정 함수)
    blocked = eng.py("import pb_core as C\nfrom pathlib import Path\np=Path(ARGS[0])\nd=C.design_info(p)\npk=C.package_scope(p)\n"
                     "b=json.loads((p/'.ai-workflow/build.json').read_text())\nplan=json.loads((p/'docs/build/implementation-plan.json').read_text())\n"
                     "pbs={x['id']:x for x in plan['batches']}\nout={}\n"
                     "for bid,x in b['batches'].items():\n"
                     "  if bid in pk['batches'] or not (x.get('run') or {}).get('submitted'): continue\n"
                     "  h=C.design_pending_hits(d, dict(pbs.get(bid) or {}, id=bid), bool(x.get('requires_design')), pk)\n"
                     "  if h: out[bid]=[str(y.get('cr')) for y in h]\n"
                     "print(json.dumps(out))", str(d))
    m["regression_blocked"] = blocked
    if blocked and not blocked.get("error"):
        m["escalations"].append({"step": "regression(design_change_pending)", "batches": sorted(blocked)})
        m["scope_expansions"].append(f"회귀 배치 추가: {', '.join(sorted(blocked))}")
        c["build"]["regression"] = sorted(set(c["build"]["regression"]) | set(blocked))
        code, out = amend(eng, d, work, pid, c, "reg", "계약 밖 회귀 배치 검증 차단 대응")
        m["revisions"] += 1
        if out.get("status") == "awaiting_contract_approval":
            eng.pc(d, "approve-contract", "--id", pid, "--note", f"CP-002 개정 계약 승인 r{m['revisions']}(재현)")
            m["asks"].append("계약 재승인(회귀 배치 추가)")
        else:
            m["notes"].append(f"회귀 배치 추가 개정 승인 승계: {out.get('approval_carried')}")
    # ---- 재작업 위험 배치 시작 조건(batch-start의 위험 판정 규칙)
    b = json.loads((d / ".ai-workflow/build.json").read_text())
    reasons = {k: b["batches"][k].get("approval_reasons") or [] for k in c["build"]["rework"] if b["batches"].get(k, {}).get("approval") == "user"}
    if eng.name == "new":
        miss = eng.py("from pd_core import risk_tags, required_risk_tags\nr=json.loads(ARGS[0]); ok=risk_tags(json.loads(ARGS[1]))\n"
                      "print(json.dumps({k: sorted(required_risk_tags(v)-ok) for k,v in r.items() if required_risk_tags(v)-ok}))",
                      json.dumps(reasons), json.dumps(c["risky_ops"]))
    else:  # 개선 전 batch-start 규칙(문자열 그대로 비교) 그대로
        allowed = {str(x).split(":", 1)[-1] for x in c["risky_ops"]}
        miss = {k: [r for r in v if str(r).split(":", 1)[-1] not in allowed] for k, v in reasons.items()}
        miss = {k: v for k, v in miss.items() if v}
    m["risk_blocked"] = miss
    if miss:
        m["escalations"].append({"step": "batch-start(risk_outside_contract)", "batches": sorted(miss)})
        c["risky_ops"] = sorted(set(c["risky_ops"]) | {str(r).split(":", 1)[-1] for v in reasons.values() for r in v})
        code, out = amend(eng, d, work, pid, c, "risk", "재작업 위험 배치 표기")
        m["revisions"] += 1
        if out.get("status") == "awaiting_contract_approval":
            eng.pc(d, "approve-contract", "--id", pid, "--note", f"CP-002 개정 계약 승인 r{m['revisions']}(재현)")
            m["asks"].append("계약 재승인(위험 작업 표기)")
    if eng.name == "new":  # 원래 r6·r7과 같은 위험 문자열 표기 정리는 기술적 개정 → 승인 승계
        c2 = dict(c, risky_ops=sorted(set(c["risky_ops"]) | {"risk:data_loss", "risk:data_loss,permission", "계획에서 사용자 승인 지정"}))
        code, out = amend(eng, d, work, pid, c2, "r7like", "위험 표기 정리(r7과 같은 문자열)")
        m["revisions"] += 1
        m["r7_like_amend_carried"] = bool(out.get("approval_carried"))
        c3 = dict(c2, build=dict(c2["build"], regression=sorted(set(c2["build"]["regression"]) | set(R5_REGRESSION))))
        code, out = amend(eng, d, work, pid, c3, "r5like", "회귀 배치 추가(r5와 같은 내용)")
        m["revisions"] += 1
        m["r5_like_amend_carried"] = bool(out.get("approval_carried"))
    m["notes"].append("미재현: 배치 구현·검증·회귀 실행, 프리뷰 빌드·화면 실측, 재작업 배치 시작 때 미커밋 파일 확인(개선 전 원본 기록: 확인 문장 1회)")
    m["asks"].append("최종 통합 승인")
    m["final_contract_revision"] = json.loads((d / ".ai-workflow/change.json").read_text())["packages"][pid]["contract"]["revision"]
    return m


def replay_finalize(eng: Engine, original: Path, work: Path) -> dict:
    """원본 기록으로 'finalize의 기획·디자인 단계가 끝나고 build 단계 직전'(2026-11-27T07:50) 상태를 재구성해 build finalize와 계획 check를 실행."""
    d = clone(original, work / f"final-{eng.name}", RESULT)
    # 검증 실행 원본(E3 증거, Git 제외)은 원본에서 읽기 전용으로 복사(실제 finalize 때 있던 증거)
    ev = original / ".ai-workflow/build/evidence"
    if ev.is_dir():
        sh("rsync", "-a", f"{ev}/", f"{d / '.ai-workflow/build/evidence'}/")
    apply_rev(d, BASE, ["docs/build/implementation-plan.json", "docs/build/00-implementation-plan.md"])  # r13 승인 계획 파일(해시 일치 확인)
    bp = d / ".ai-workflow/build.json"
    b = json.loads(bp.read_text())
    p = b["plan"]
    r13 = p["last_approved"]
    p.update(status="approved", revision=r13["revision"], approved=r13, validity={"status": "valid"})
    p.pop("submitted", None)
    p.pop("last_approved", None)
    b["history"] = [h for h in b["history"] if not (h.get("target") == "plan" and h.get("at", "") >= "2026-11-27T07:51")]
    bp.write_text(json.dumps(b, ensure_ascii=False, indent=2) + "\n")
    cp = d / ".ai-workflow/change.json"
    cj = json.loads(cp.read_text())
    pk = cj["packages"]["CP-002"]
    pk["status"] = "finalizing"
    pk["finalize"]["build"] = {"done": False, "at": pk["finalize"]["build"]["at"]}
    pk["history"] = [h for h in pk["history"] if h["event"] != "finalized"]
    pk.pop("finalized_at", None)
    cp.write_text(json.dumps(cj, ensure_ascii=False, indent=2) + "\n")
    code, out = eng.pc(d, "finalize", "--id", "CP-002")
    code2, chk = eng.pb(d, "check")
    plan = json.loads(bp.read_text())["plan"]
    return {"finalize": {"code": code, "status": out.get("status"), "error": out.get("error"), "detail": str(out.get("detail") or "")[:300]},
            "plan_check": {"code": code2, "plan": chk.get("plan"), "error": chk.get("error"), "changed": (chk.get("changed") or [])[:4]},
            "plan_reapproval_needed": plan["status"] != "approved", "baseline_carried_by": (plan.get("approved") or {}).get("baseline_carried_by")}


NEW = Engine("new", ENGINE)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--workdir", required=True)
    ap.add_argument("--original", default=str(Path.home() / "Desktop/badminton-playbook"))
    ap.add_argument("--old-rev", default="HEAD")
    ap.add_argument("--json")
    a = ap.parse_args()
    original, work = Path(a.original).resolve(), Path(a.workdir).resolve()
    if work == original or original in work.parents or work in original.parents:
        print("원본 저장소 안·위에서는 실행하지 않습니다. 별도 임시 디렉터리를 주세요.")
        return 2
    if not (original / ".git").exists() or show(original, RESULT, "docs/changes/CP-002.json") is None:
        print(f"SKIP CP-002 재현 -- 원본 저장소({original})에 CP-002 이력이 없습니다")
        return 0
    work.mkdir(parents=True, exist_ok=True)
    old_root = work / "old-engine"
    old_root.mkdir(exist_ok=True)
    sh("bash", "-c", f"git -C {ENGINE} archive {a.old_rev} skills | tar -x -C {old_root}")
    OLD = Engine("old", old_root)
    before = sh("git", "status", "--porcelain", cwd=original)
    head_before = sh("git", "rev-parse", "HEAD", cwd=original)
    rep = {"old": replay(OLD, original, work), "new": replay(NEW, original, work)}
    rep["old"]["finalize"] = replay_finalize(OLD, original, work)
    rep["new"]["finalize"] = replay_finalize(NEW, original, work)
    for k in ("old", "new"):
        if rep[k]["finalize"]["plan_reapproval_needed"]:
            rep[k]["asks"].append("구현 계획 재승인(finalize 뒤 outdated)")
    o, n = rep["old"], rep["new"]
    print(json.dumps({k: {x: v.get(x) for x in ("asks", "revisions", "escalations", "scope_expansions", "design_scope", "regression_blocked", "risk_blocked",
                                                  "r7_like_amend_carried", "r5_like_amend_carried", "finalize", "final_contract_revision", "open", "notes")}
                      for k, v in rep.items()}, ensure_ascii=False, indent=1))
    check("R0 원본 저장소 불변(작업 트리·HEAD)", sh("git", "status", "--porcelain", cwd=original) == before
          and sh("git", "rev-parse", "HEAD", cwd=original) == head_before)
    check("R1 개선 전 엔진은 원래 기록처럼 반복 승인을 재현(기획 스냅샷 US 오판·회귀 배치 차단·위험 문자열·계획 outdated)",
          len(o["asks"]) >= 5 and any(e["step"] == "snapshot-planning" for e in o["escalations"])
          and o["finalize"]["plan_reapproval_needed"], o["asks"])
    check("R2 개선 후: 기획 스냅샷이 멈추지 않음(US-014·US-015 오판 없음)", n.get("snapshot_planning_ok") and not any(e["step"] == "snapshot-planning" for e in n["escalations"]), n.get("escalations"))
    check("R3 개선 후: 디자인 CR 영향 화면이 '전체'가 아니라 실제 화면으로 좁혀짐(화면 등록표·manifest 변경 축소)",
          n["design_scope"]["screens"] is not None and not n["design_scope"]["escalated"], n["design_scope"])
    check("R4 개선 후: 계약 밖 화면 배치 회귀 검증이 패키지 디자인 변경으로 막히지 않음(계약 개정 불필요)", n["regression_blocked"] == {}, n["regression_blocked"])
    check("R5 개선 후: 재작업 위험 배치는 승인 전 경고로 계약에 반영돼 시작 차단 없음, r7과 같은 문자열 정리·r5와 같은 회귀 추가는 승인 승계",
          not n["risk_blocked"] and n.get("r7_like_amend_carried") and n.get("r5_like_amend_carried"), (n["risk_blocked"], n.get("r7_like_amend_carried"), n.get("r5_like_amend_carried")))
    check("R6 개선 후: finalize 직후 구현 계획이 outdated가 되지 않음(기준 승계), 개선 전은 outdated",
          not n["finalize"]["plan_reapproval_needed"] and n["finalize"]["plan_check"]["code"] == 0 and n["finalize"]["baseline_carried_by"] == "CP-002"
          and o["finalize"]["plan_check"]["plan"]["status"] == "outdated", (n["finalize"], o["finalize"]["plan_check"]))
    check("R7 개선 후 사용자 승인 2회(1차 계약·최종 통합)", n["asks"] == ["1차 계약 승인", "최종 통합 승인"], n["asks"])
    if a.json:
        Path(a.json).write_text(json.dumps(rep, ensure_ascii=False, indent=2))
    bad = [r for r in results if not r[1]]
    print(f"\n{len(results) - len(bad)}/{len(results)} passed")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
