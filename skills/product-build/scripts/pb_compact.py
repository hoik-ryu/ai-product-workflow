"""/product-build 상태 경량화 공식 이관(state-compact): 이전 엔진이 남긴 build.json 기록을 현재 형식으로 줄입니다.

대상(docs/policies/artifact-retention.md v3 §6)
- schema_version 1 → 2: 사례 이력(case_history)의 실행 공통 정보를 case_runs로 정규화(읽을 때 원래 기록으로 펼침 — 판정 입력이 같음)
- 끝난 배치(진행·일시 정지·실패·재개 상태가 아닌 배치)의 실행 기록에서 생성 산출물 경로(pb_temp.GENERATED_PATTERNS) 항목:
  기준선(base.dirty)·작업 파일(tasks.files)·제출 파일(submitted.files)·범위 밖 목록(findings·submitted.out_of_scope).
  현재 엔진은 이 경로를 변경 판정에 쓰지 않습니다(이전 엔진이 기록한 Git 제외 이미지 경로).
- 보관된 이전 실행(run_history)의 기준선 목록 → 개수·digest(dirty_summary)

원칙: 기본 dry-run, --apply --note(사용자 승인 후). 잠금·진행 중 배치·진행 중 패키지·사용 중 TEMP가 있으면 거부.
원본은 TEMP 보관소(KEEP, MANIFEST.json)에 먼저 복사하고, 적용 뒤 판정(배치 상태·검증·승인·E3 이력·고정 증거·증거 보존 집합)이 하나라도
다르면 자동으로 원상 복구합니다. --restore <보관소>는 이관 직후 상태 그대로일 때만 되돌립니다. 이미 줄인 항목은 건너뜁니다(반복 실행 안전).
"""
from __future__ import annotations

import copy
import json
import subprocess
from pathlib import Path

from pb_core import STATE_REL, add_history, block, compact_case_history, digest, emit, load_state, now, save_state, sha_file
import pb_temp as TP
import pb_verify as PV

ACTIVE_BATCH = ("in_progress", "paused", "failed", "reopened", "verifying")
ACTIVE_PKG = ("draft", "awaiting_contract_approval", "executing", "escalated", "awaiting_final_approval", "finalizing")
COMPACTION_FORMAT = "build-state-compaction/v1"


def preconditions(project: Path, st: dict) -> list[str]:
    probs = []
    if (project / ".ai-workflow/build/lock.json").exists():
        probs.append("/product-build 잠금(.ai-workflow/build/lock.json)이 있습니다(작업 중)")
    act = sorted(k for k, b in (st.get("batches") or {}).items() if isinstance(b, dict) and b.get("status") in ("in_progress", "paused", "reopened"))
    if act:
        probs.append(f"진행 중·일시 정지 배치가 있습니다: {', '.join(act)}")
    try:
        cst = json.loads((project / ".ai-workflow/change.json").read_text(encoding="utf-8"))
        pk = sorted(k for k, v in (cst.get("packages") or {}).items() if isinstance(v, dict) and v.get("status") in ACTIVE_PKG)
        if pk:
            probs.append(f"진행 중인 변경 패키지가 있습니다: {', '.join(pk)}")
    except (OSError, ValueError):
        pass
    for base in TP._project_bases(project):
        for d in (base / "runs").glob("*/*") if (base / "runs").is_dir() else []:
            try:
                a = json.loads((d / TP.ACTIVE_META).read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if isinstance(a, dict) and TP.pid_alive(a.get("pid")):
                probs.append(f"사용 중인 TEMP 실행이 있습니다(다른 세션): {d}")
    return probs


def index_differs(project: Path, rel: str) -> bool:
    try:
        p = subprocess.run(["git", "-C", str(project), "show", f":{rel}"], capture_output=True, timeout=120)
    except (OSError, subprocess.SubprocessError):
        return False
    if p.returncode != 0:
        return False
    import hashlib
    f = project / rel
    return not f.is_file() or hashlib.sha256(p.stdout).hexdigest() != sha_file(f)


# ---------------------------------------------------------------- 변환(제자리)
def strip_generated(st: dict) -> dict:
    """끝난 배치 실행 기록의 생성 산출물 경로 항목을 뺍니다. → 항목별 제거 수."""
    n = {"base.dirty": 0, "tasks.files": 0, "submitted.files": 0, "out_of_scope": 0, "run_history.base.dirty": 0}
    for b in (st.get("batches") or {}).values():
        if not isinstance(b, dict):
            continue
        run = b.get("run") if isinstance(b.get("run"), dict) else None
        if run and b.get("status") not in ACTIVE_BATCH:
            dirty = (run.get("base") or {}).get("dirty")
            if isinstance(dirty, dict):
                for k in [k for k in dirty if TP.is_generated(k)]:
                    dirty.pop(k)
                    n["base.dirty"] += 1
            for t in (run.get("tasks") or {}).values():
                if isinstance(t, dict) and isinstance(t.get("files"), list):
                    keep = [f for f in t["files"] if not (isinstance(f, str) and TP.is_generated(f))]
                    n["tasks.files"] += len(t["files"]) - len(keep)
                    t["files"] = keep
            sub = run.get("submitted") if isinstance(run.get("submitted"), dict) else None
            if sub and isinstance(sub.get("files"), dict):
                for k in [k for k in sub["files"] if TP.is_generated(k)]:
                    sub["files"].pop(k)
                    n["submitted.files"] += 1
            for holder in (sub, run.get("findings")):
                if isinstance(holder, dict) and isinstance(holder.get("out_of_scope"), list):
                    keep = [f for f in holder["out_of_scope"] if not (isinstance(f, str) and TP.is_generated(f))]
                    n["out_of_scope"] += len(holder["out_of_scope"]) - len(keep)
                    holder["out_of_scope"] = keep
        for h in b.get("run_history") or []:
            r = (h or {}).get("run")
            if isinstance(r, dict) and isinstance((r.get("base") or {}).get("dirty"), dict):
                import product_build as PBm
                n["run_history.base.dirty"] += len(r["base"]["dirty"])
                h["run"] = PBm.archived_run(r)
    return n


def _size(st: dict) -> int:
    return len((json.dumps(compact_case_history(st), ensure_ascii=False, indent=2) + "\n").encode())


# ---------------------------------------------------------------- 판정 비교
def snapshot(project: Path, st: dict, refs_fn) -> dict:
    """이관 전후가 같아야 하는 판정 입력·결과: 배치 상태·검증(digest·실행·개수)·승인 유효성, 사례 이력 전체(펼친 모양),
    사례별 E3 판정(마지막 통과 기록 기준), 증거 보존 집합(_evidence_refs: 실행·테스트 사본)."""
    batches = {}
    for bid, b in (st.get("batches") or {}).items():
        v = b.get("verification") or {}
        batches[bid] = {"status": b.get("status"), "verification": {k: v.get(k) for k in ("run_id", "digest", "counts", "scope_tree", "code_tree")},
                        "approvals": [(x.get("valid"), x.get("run_id")) for x in b.get("approvals") or []],
                        "ui_evidence": (v.get("ui") or {}).get("evidence_digest")}
    e3 = {}
    for cid, h in (st.get("case_history") or {}).items():
        recs = PV.case_records(h) if isinstance(h, dict) else []
        cur = next((r for r in reversed(recs) if r.get("status") == "passed"), None)
        if cur:
            kind, why, red = PV.classify_e3_record([r for r in recs if r is not cur], dict(cur, file=h.get("file")), cur.get("batch"), project)
            e3[cid] = [kind, (red or {}).get("run")]
    keep_runs, keep_blobs = refs_fn(project, st)
    return {"batches": batches, "case_history": digest(st.get("case_history") or {}), "e3": e3,
            "keep_runs": sorted(keep_runs), "keep_blobs": sorted(keep_blobs), "plan": digest(st.get("plan"))}


def plan(project: Path, st: dict) -> dict:
    sim = copy.deepcopy(st)
    gen = strip_generated(sim)
    schema = st.get("schema_version")
    sim["schema_version"] = 2
    return {"schema": {"from": schema, "to": 2, "change": schema != 2}, "generated_removed": gen,
            "state_bytes": {"before": len((project / STATE_REL).read_bytes()), "after_estimate": _size(sim)}}


def apply(project: Path, st: dict, note: str, refs_fn) -> dict:
    before = snapshot(project, copy.deepcopy(st), refs_fn)
    sha_before = sha_file(project / STATE_REL)
    arc = TP.archive_create(project, [STATE_REL], f"state-compact: {note}"[:300], {"engine": "product-build", "state_sha256_before": sha_before})
    archive = {"location": arc["location"], "manifest_sha256": arc["manifest_sha256"]}
    gen = strip_generated(st)
    schema_from = st.get("schema_version")
    st["schema_version"] = 2
    st.setdefault("migrations", []).append({"format": COMPACTION_FORMAT, "event": "compacted", "at": now(), "note": note, "schema": [schema_from, 2],
                                            "state_sha256_before": sha_before, "generated_removed": gen, "archive": archive})
    add_history(st, "state", "state_compacted", None, f"schema {schema_from}→2, 생성 경로 항목 {sum(gen.values())}개 정리: {note[:120]}")
    problems = []
    try:
        save_state(project, st)
        import os
        if os.environ.get("AIW_SIMULATE_COMPACT_FAIL") == "after_save":  # 테스트 전용: 자동 복구 확인
            raise RuntimeError("(시뮬레이션) after_save 실패")
        st2 = load_state(project)
        after = snapshot(project, st2, refs_fn)
        problems = [f"{k}: 이관 전후가 다릅니다" for k in before if before[k] != after[k]]
    except SystemExit:
        raise
    except Exception as e:  # noqa: BLE001 — 어떤 실패든 원상 복구
        problems.append(f"{type(e).__name__}: {e}"[:300])
    if problems:
        restored = TP.archive_restore_files(project, arc["location"])
        return {"ok": False, "rolled_back": True, "restored": restored, "problems": problems, "archive": archive}
    after_sha = {STATE_REL: sha_file(project / STATE_REL)}
    TP.atomic_write_bytes(Path(arc["location"]) / "AFTER.json", (json.dumps({"files": after_sha, "at": now()}, indent=2) + "\n").encode())
    return {"ok": True, "archive": archive, "after": after_sha, "generated_removed": gen, "schema": [schema_from, 2],
            "state_bytes": {"before": arc["files"][STATE_REL]["bytes"], "after": (project / STATE_REL).stat().st_size}}


def restore(project: Path, location: str, note: str) -> dict:
    chk = TP.archive_read(project, location)
    if not chk["ok"]:
        block("archive_invalid", "보관소를 확인할 수 없습니다.", problems=chk["problems"])
    if (chk["manifest"] or {}).get("engine") != "product-build":
        block("archive_engine_mismatch", "/product-build 이관 보관소가 아닙니다.")
    try:
        after = json.loads((Path(location) / "AFTER.json").read_text(encoding="utf-8"))["files"]
    except (OSError, ValueError, KeyError):
        block("archive_incomplete", "이관 완료 기록(AFTER.json)이 없습니다(이관이 끝나지 않았거나 이미 복구됨).")
    changed = [rel for rel, h in after.items() if not (project / rel).is_file() or sha_file(project / rel) != h]
    if changed:
        block("changed_since_compaction", "이관 뒤 파일이 바뀌어 되돌리면 이후 변경이 사라집니다. 되돌리지 않습니다.", files=changed)
    restored = TP.archive_restore_files(project, location)
    st = load_state(project)
    st.setdefault("migrations", []).append({"format": COMPACTION_FORMAT, "event": "restored", "at": now(), "note": note,
                                            "archive": {"location": location, "manifest_sha256": chk["manifest_sha256"]}})
    add_history(st, "state", "state_compaction_restored", None, f"이관 이전 원본으로 복구: {location}")
    save_state(project, st)
    (Path(location) / "AFTER.json").rename(Path(location) / "RESTORED.json")
    return {"ok": True, "restored": restored}


def cmd_state_compact(project: Path, a, refs_fn) -> None:
    st = load_state(project)
    if st is None:
        block("no_build_state", f"{STATE_REL}이 없습니다.")
    if getattr(a, "release_archive", None):
        try:
            emit(TP.archive_release(project, a.release_archive))
        except TP.TempPathError as e:
            block(e.code, e.message)
    if getattr(a, "restore", None):
        if not (a.note or "").strip():
            block("note_required", "복구에는 사용자 확인 문장(--note)이 필요합니다.")
        emit(restore(project, a.restore, a.note.strip()))
    pre = preconditions(project, st)
    p = plan(project, st)
    dirty = [STATE_REL] if index_differs(project, STATE_REL) else []
    nothing = not p["schema"]["change"] and not sum(p["generated_removed"].values())
    out = {"ok": True, "applied": False, "engine": "product-build", **p, "saving_bytes": p["state_bytes"]["before"] - p["state_bytes"]["after_estimate"],
           "preconditions": pre, "unstaged_changes": dirty, "archives": TP.archives(project)}
    if not a.apply:
        out["next"] = ("이관할 항목이 없습니다." if nothing else
                       "계획(대상·예상 절감)을 사용자에게 보여 주고 승인 문장을 받아 state-compact --apply --note \"<사용자 문장>\"")
        emit(out)
    if not (a.note or "").strip():
        block("note_required", "이관 적용에는 사용자 승인 문장(--note)이 필요합니다.")
    if pre:
        block("compaction_preconditions", "지금은 이관할 수 없습니다.", problems=pre)
    if dirty and not getattr(a, "accept_unstaged", False):
        block("unstaged_changes", "작업 트리 파일이 스테이징본과 다릅니다. 확인 후 --accept-unstaged로 다시 실행합니다.", files=dirty)
    if nothing:
        emit(out | {"next": "이관할 항목이 없습니다(반복 실행 안전)."})
    r = apply(project, st, a.note.strip(), refs_fn)
    emit(out | {"applied": r["ok"], "result": r}, 0 if r["ok"] else 2)
