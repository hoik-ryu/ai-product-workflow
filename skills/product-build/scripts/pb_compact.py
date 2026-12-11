"""/product-build 상태 경량화 공식 이관(state-compact): 이전 엔진이 남긴 build.json 기록을 현재 형식으로 줄입니다.

대상(docs/policies/artifact-retention.md v4 §6·§8)
- schema_version 1 → 2: 사례 이력(case_history)의 실행 공통 정보를 case_runs로 정규화(읽을 때 원래 기록으로 펼침 — 판정 입력이 같음)
- 검증 범위 고정(scope_basis, pb-scope/v2): 범위가 고정되지 않은 verified·approved 배치 중 **기존 방식(legacy freshness)으로 지금 유효함이
  증명된 배치만** 제품 범위를 고정합니다. 기존 scope_tree(승인·EM·UI 연결 키)는 그대로 둡니다. 무효·stale 배치는 고정하지 않습니다.
- 생성 산출물 경로(pb_temp.GENERATED_PATTERNS) 항목 정리: 범위가 고정됐거나 검증 기록이 없는 끝난 배치의 실행 기록에서만
  (기준선 base.dirty·작업 파일 tasks.files·제출 파일 submitted.files·범위 밖 목록). 고정되지 않은 검증의 제출 기록은 범위 계산에
  쓰이므로 건드리지 않습니다(ISSUE-05).
- 보관된 이전 실행(run_history)의 기준선 목록 → 개수·digest(dirty_summary)

원칙: 기본 dry-run(판정 변화 예측 포함 — 예측 차이가 있으면 적용 거부), --apply --note(사용자 승인 후).
적용은 pb_temp.guarded_apply: 세 엔진 판정 스냅샷 전후 비교(양방향), 하나라도 다르면 자동 원상 복구 + 복구 후 재확인.
잠금·진행 중 배치·진행 중 패키지·사용 중 TEMP·중단된 이관이 있으면 거부. --restore <보관소>는 이관 직후 상태 그대로이거나
중단된 이관(적용 중 표시)일 때만 되돌립니다. 이미 줄이거나 고정한 항목은 건너뜁니다(반복 실행 안전).
"""
from __future__ import annotations

import copy
import json
import subprocess
from pathlib import Path

from pb_core import STATE_REL, add_history, block, compact_case_history, emit, load_state, now, save_state, sha_file
import pb_scope as SC
import pb_temp as TP
import pb_verify as PV

ACTIVE_BATCH = ("in_progress", "paused", "failed", "reopened", "verifying")
ACTIVE_PKG = ("draft", "awaiting_contract_approval", "executing", "escalated", "awaiting_final_approval", "finalizing")
DONE = ("verified", "approved")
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
    except FileNotFoundError:
        pass
    except (OSError, ValueError):
        probs.append(".ai-workflow/change.json을 읽을 수 없습니다(진행 중 패키지 여부를 확인할 수 없음)")
    for base in TP._project_bases(project):
        for d in (base / "runs").glob("*/*") if (base / "runs").is_dir() else []:
            try:
                a = json.loads((d / TP.ACTIVE_META).read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if isinstance(a, dict) and TP.pid_alive(a.get("pid")):
                probs.append(f"사용 중인 TEMP 실행이 있습니다(다른 세션): {d}")
    for loc in TP.interrupted_archives(project):
        probs.append(f"중단된 이관이 있습니다(적용 중 표시가 남음): {loc} — 해당 엔진의 --restore로 먼저 복구합니다")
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


# ---------------------------------------------------------------- 범위 고정(증명 조건)
def freeze_plan(project: Path, st: dict) -> dict:
    """범위가 고정되지 않은 verified·approved 배치의 고정안. 증명: 기존 방식 freshness가 지금 유효(None)일 때만.
    고정안을 모의 적용해 새 방식 freshness도 유효하고 현재 범위 키가 기존 scope_tree와 같을 때만 채택합니다. → {freeze, skipped}"""
    import product_build as PB
    prof, _ = PB.load_profile(project)
    pbs = PB._plan_batches(project)
    out = {"freeze": {}, "skipped": {}}
    for bid, b in (st.get("batches") or {}).items():
        v = b.get("verification") or {}
        if not v.get("scope_tree") or SC.basis(v):
            continue
        if b.get("status") not in DONE:
            out["skipped"][bid] = f"검증 유효 상태가 아님({b.get('status')}) — 고정하지 않음(재검증 때 새 형식으로 기록)"
            continue
        why = PB.freshness(project, prof, bid, b, pbs.get(bid))
        if why:
            out["skipped"][bid] = f"지금 무효: {why} — 고정하지 않음"
            continue
        sb, _tree, _deps = SC.make_basis(project, prof, pbs.get(bid), b, v.get("case_files", []), "migrated")
        sb["legacy_scope_tree"] = v["scope_tree"]
        sb["legacy_em_scope"] = PV.tree_hash(project, PV.batch_scope_files(project, prof, pbs.get(bid) or {}, b, []))
        sb["proof"] = {"method": "legacy_freshness", "at": now(), "scope_tree": v["scope_tree"], "deps_digest": SC.digest(v.get("deps") or {})}
        sim = copy.deepcopy(b)
        sim["verification"]["scope_basis"] = sb
        why2 = PB.freshness(project, prof, bid, sim, pbs.get(bid))
        key = SC.scope_key(project, prof, pbs.get(bid), sim)
        if why2 or key != v["scope_tree"]:
            out["skipped"][bid] = f"고정하면 판정이 달라져 고정하지 않음: {why2 or '범위 키 불일치'}"
            continue
        out["freeze"][bid] = sb
    return out


def apply_freeze(st: dict, freeze: dict) -> list[str]:
    done = []
    for bid, sb in freeze.items():
        v = (st["batches"].get(bid) or {}).get("verification")
        if isinstance(v, dict) and not SC.basis(v):
            v["scope_basis"] = copy.deepcopy(sb)
            done.append(bid)
    return done


# ---------------------------------------------------------------- 변환(제자리)
def _strippable(b: dict) -> bool:
    """생성 경로 항목을 정리해도 판정이 바뀌지 않는 배치: 끝난 배치 중 범위가 고정됐거나 검증 범위 기록이 없는 것."""
    if b.get("status") in ACTIVE_BATCH:
        return False
    v = b.get("verification") or {}
    return not v.get("scope_tree") or SC.basis(v) is not None


def strip_generated(st: dict) -> dict:
    """정리 가능한 배치 실행 기록의 생성 산출물 경로 항목을 뺍니다. → 항목별 제거 수(+ 고정되지 않아 건너뛴 배치)."""
    n = {"base.dirty": 0, "tasks.files": 0, "submitted.files": 0, "out_of_scope": 0, "run_history.base.dirty": 0}
    held = []
    for bid, b in (st.get("batches") or {}).items():
        if not isinstance(b, dict):
            continue
        run = b.get("run") if isinstance(b.get("run"), dict) else None
        if run and not _strippable(b):
            sub = (run.get("submitted") or {}).get("files") or {}
            if any(TP.is_generated(k) for k in sub) and b.get("status") not in ACTIVE_BATCH:
                held.append(bid)
        if run and _strippable(b):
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
    return n | {"held_unfixed": sorted(held)} if held else n


def _counts(gen: dict) -> int:
    return sum(v for k, v in gen.items() if isinstance(v, int))


def _size(st: dict) -> int:
    return len((json.dumps(compact_case_history(st), ensure_ascii=False, indent=2) + "\n").encode())


def transform(project: Path, st: dict, freeze: dict) -> tuple[dict, list[str], dict]:
    """st에 이관을 적용(제자리): 범위 고정 → 생성 경로 정리 → schema 2. → (st, 고정한 배치, 정리 수)."""
    fixed = apply_freeze(st, freeze)
    gen = strip_generated(st)
    st["schema_version"] = 2
    return st, fixed, gen


def plan(project: Path, st: dict, predict: bool = True) -> dict:
    """계획(읽기 전용): 범위 고정안·정리 수·크기 + 판정 변화 예측(모의 상태로 Build 판정 스냅샷을 다시 계산해 비교)."""
    import product_build as PB
    fz = freeze_plan(project, st)
    sim = copy.deepcopy(st)
    sim, fixed, gen = transform(project, sim, fz["freeze"])
    schema = st.get("schema_version")
    out = {"schema": {"from": schema, "to": 2, "change": schema != 2}, "generated_removed": gen,
           "scope_fixed": fixed, "scope_skipped": fz["skipped"], "_freeze": fz["freeze"],
           "state_bytes": {"before": len((project / STATE_REL).read_bytes()), "after_estimate": _size(sim)}}
    if predict and (fixed or _counts(gen) or out["schema"]["change"]):
        out["predicted_judgment_changes"] = TP.judgment_diff(PB.judgment_snapshot(project, st), PB.judgment_snapshot(project, sim))
    else:
        out["predicted_judgment_changes"] = []
    return out


def apply(project: Path, st: dict, p: dict, note: str) -> dict:
    sha_before = sha_file(project / STATE_REL)
    holder = {}

    def do(archive: dict) -> list[str]:
        cur = load_state(project)
        _, fixed, gen = transform(project, cur, p["_freeze"])
        schema_from = st.get("schema_version")
        cur.setdefault("migrations", []).append({"format": COMPACTION_FORMAT, "event": "compacted", "at": now(), "note": note, "schema": [schema_from, 2],
                                                 "state_sha256_before": sha_before, "generated_removed": gen, "scope_fixed": fixed,
                                                 "archive": archive})
        add_history(cur, "state", "state_compacted", None,
                    f"schema {schema_from}→2, 검증 범위 고정 {len(fixed)}개, 생성 경로 항목 {_counts(gen)}개 정리: {note[:120]}")
        save_state(project, cur)
        import os
        if os.environ.get("AIW_SIMULATE_COMPACT_FAIL") == "after_save":  # 테스트 전용: 자동 복구 확인
            raise RuntimeError("(시뮬레이션) after_save 실패")
        if os.environ.get("AIW_SIMULATE_COMPACT_FAIL") == "crash_after_save":  # 테스트 전용: 중단(적용 중 표시 남음)
            os._exit(3)
        holder.update(fixed=fixed, gen=gen, schema=[schema_from, 2])
        return []
    try:
        r = TP.guarded_apply(project, "product-build", [STATE_REL], note, {"engine": "product-build", "state_sha256_before": sha_before}, do)
    except TP.TempPathError as e:
        block(e.code, e.message)
    if not r["ok"]:
        return r
    return {"ok": True, "archive": r["archive"], "after": r["after"], "generated_removed": holder.get("gen"), "scope_fixed": holder.get("fixed"),
            "schema": holder.get("schema"), "state_bytes": {"before": p["state_bytes"]["before"], "after": (project / STATE_REL).stat().st_size}}


def restore(project: Path, location: str, note: str) -> dict:
    chk = TP.archive_read(project, location)
    if not chk["ok"]:
        block("archive_invalid", "보관소를 확인할 수 없습니다.", problems=chk["problems"])
    if (chk["manifest"] or {}).get("engine") != "product-build":
        block("archive_engine_mismatch", "/product-build 이관 보관소가 아닙니다.")
    interrupted = (Path(location) / TP.APPLYING_MARK).is_file()
    if not interrupted:
        try:
            after = json.loads((Path(location) / "AFTER.json").read_text(encoding="utf-8"))["files"]
        except (OSError, ValueError, KeyError):
            block("archive_incomplete", "이관 완료 기록(AFTER.json)이 없습니다(이관이 끝나지 않았거나 이미 복구됨).")
        changed = [rel for rel, h in after.items() if not (project / rel).is_file() or sha_file(project / rel) != h]
        if changed:
            block("changed_since_compaction", "이관 뒤 파일이 바뀌어 되돌리면 이후 변경이 사라집니다. 되돌리지 않습니다.", files=changed)
    restored = TP.archive_restore_files(project, location)
    st = load_state(project)
    st.setdefault("migrations", []).append({"format": COMPACTION_FORMAT, "event": "restored", "at": now(), "note": note, "interrupted": interrupted,
                                            "archive": {"location": location, "manifest_sha256": chk["manifest_sha256"]}})
    add_history(st, "state", "state_compaction_restored", None, f"이관 이전 원본으로 복구{'(중단된 이관)' if interrupted else ''}: {location}")
    save_state(project, st)
    src = Path(location) / (TP.APPLYING_MARK if interrupted else "AFTER.json")
    src.rename(Path(location) / "RESTORED.json")
    return {"ok": True, "restored": restored, "interrupted": interrupted}


def cmd_state_compact(project: Path, a, refs_fn=None) -> None:
    st = load_state(project)
    if st is None:
        block("no_build_state", f"{STATE_REL}이 없습니다.")
    if getattr(a, "release_archive", None):
        try:
            emit(TP.archive_release(project, a.release_archive, bool(getattr(a, "accept_local_history", False)), a.note or ""))
        except TP.TempPathError as e:
            block(e.code, e.message)
    if getattr(a, "restore", None):
        if not (a.note or "").strip():
            block("note_required", "복구에는 사용자 확인 문장(--note)이 필요합니다.")
        emit(restore(project, a.restore, a.note.strip()))
    pre = preconditions(project, st)
    p = plan(project, st, predict=not pre)
    dirty = [STATE_REL] if index_differs(project, STATE_REL) else []
    nothing = not p["schema"]["change"] and not _counts(p["generated_removed"]) and not p["scope_fixed"]
    pub = {k: v for k, v in p.items() if not k.startswith("_")}
    out = {"ok": True, "applied": False, "engine": "product-build", **pub, "saving_bytes": p["state_bytes"]["before"] - p["state_bytes"]["after_estimate"],
           "preconditions": pre, "unstaged_changes": dirty, "archives": TP.archives(project)}
    if not a.apply:
        out["next"] = ("이관할 항목이 없습니다." if nothing else
                       "판정 변화가 예측되어 적용할 수 없습니다(predicted_judgment_changes)." if p["predicted_judgment_changes"] else
                       "계획(대상·예상 절감·범위 고정)을 사용자에게 보여 주고 승인 문장을 받아 state-compact --apply --note \"<사용자 문장>\"")
        emit(out)
    if not (a.note or "").strip():
        block("note_required", "이관 적용에는 사용자 승인 문장(--note)이 필요합니다.")
    if pre:
        block("compaction_preconditions", "지금은 이관할 수 없습니다.", problems=pre)
    if p["predicted_judgment_changes"]:
        block("judgment_change_predicted", "이관하면 판정이 달라지는 것으로 예측되어 적용하지 않습니다(아무것도 쓰지 않음).",
              changes=p["predicted_judgment_changes"])
    if nothing:
        emit(out | {"next": "이관할 항목이 없습니다(반복 실행 안전)."})
    if dirty and not getattr(a, "accept_unstaged", False):
        block("unstaged_changes", "작업 트리 파일이 스테이징본과 다릅니다. 확인 후 --accept-unstaged로 다시 실행합니다.", files=dirty)
    r = apply(project, st, p, a.note.strip())
    emit(out | {"applied": r["ok"], "result": r}, 0 if r["ok"] else 2)
