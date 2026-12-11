"""/product-design 기록 경량화 공식 이관(artifact-compact): 이전 엔진이 남긴 기록을 현재 형식으로 줄입니다.

대상(docs/policies/artifact-retention.md v3 §6)
- 승인·제출 기록이 가리키는 CR 화면 검증 리포트(design-explore-report/v1 → design-change-report/v2 요약본)
- design.json 디자인 탐색 측정 결과의 결과별 components 복사 → 시안별 component_styles(같은 선택 규칙)
- design.json 끝난 CR(approved·cancelled) 검증 기록의 결과별 screen_verification.results → 개수 요약(판정 목록·리포트 참조는 그대로)

원칙
- 기본은 계획만(dry-run). --apply --note "<사용자 문장>"으로 적용합니다(사용자 승인 후).
- 진행 중 CR·패키지·배치가 있으면 해당 기록을 건드리지 않거나(진행 중 CR) 적용을 거부합니다(잠금·진행 중 패키지·배치·사용 중 TEMP).
- 승인·제출 기록의 report_sha256·verification_digest는 덮어쓰지 않습니다. 새 해시와 이관 이력은 evidence_compaction·state_compaction에 따로 둡니다.
- 원본은 TEMP 보관소(KEEP, MANIFEST.json)에 먼저 복사합니다. 적용 뒤 판정·무결성 비교가 하나라도 다르면 자동으로 원상 복구합니다.
- --restore <보관소>: 이관 직후 상태 그대로일 때만 원본을 되돌리고 그 사실을 기록합니다.
- 반복 실행 안전: 이미 줄인 항목은 건너뜁니다. 상태 기록 뒤 리포트 쓰기 전에 멈춘 경우 같은 요약본(해시 일치)을 다시 씁니다.
"""
from __future__ import annotations

import copy
import json
import subprocess
from pathlib import Path

from pd_core import STATE_REL, add_history, block, emit, load_state, now, save_state, sha256_bytes, sha256_file
import pd_change as CH
import pd_measure as MS
import pd_screens as SCR
import pd_temp as TP

COMPACTION_FORMAT = "design-state-compaction/v1"
ACTIVE_PKG = ("draft", "awaiting_contract_approval", "executing", "escalated", "awaiting_final_approval", "finalizing")


def _simulate(point: str) -> None:
    """테스트 전용 실패 주입(AIW_SIMULATE_COMPACT_FAIL): after_save = 예외(자동 복구 확인), crash_after_save = 프로세스 중단(재실행 마무리 확인)."""
    import os
    v = os.environ.get("AIW_SIMULATE_COMPACT_FAIL")
    if v == point:
        raise RuntimeError(f"(시뮬레이션) {point} 실패")
    if v == "crash_" + point:
        os._exit(3)


# ---------------------------------------------------------------- 사전 조건
def preconditions(project: Path) -> list[str]:
    probs = []
    if (project / ".ai-workflow/build/lock.json").exists():
        probs.append("/product-build 잠금(.ai-workflow/build/lock.json)이 있습니다(작업 중)")
    if SCR._build_busy(project):
        probs.append("/product-build 배치가 진행 중·일시 정지·재개 상태입니다")
    try:
        cst = json.loads((project / ".ai-workflow/change.json").read_text(encoding="utf-8"))
        act = sorted(k for k, v in (cst.get("packages") or {}).items() if isinstance(v, dict) and v.get("status") in ACTIVE_PKG)
        if act:
            probs.append(f"진행 중인 변경 패키지가 있습니다: {', '.join(act)}")
    except FileNotFoundError:
        pass
    except (OSError, ValueError):
        probs.append(".ai-workflow/change.json을 읽을 수 없습니다(진행 중 패키지 여부를 확인할 수 없음)")
    lock = project / ".ai-workflow/.design.lock"
    if lock.exists():
        try:
            if TP.pid_alive(int(lock.read_text().strip() or "0")):
                probs.append("다른 프로세스가 design.json을 쓰는 중입니다")
        except (OSError, ValueError):
            pass
    for base in TP._project_bases(project):
        for d in (base / "runs").glob("*/*") if (base / "runs").is_dir() else []:
            try:
                act = json.loads((d / TP.ACTIVE_META).read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if isinstance(act, dict) and TP.pid_alive(act.get("pid")):
                probs.append(f"사용 중인 TEMP 실행이 있습니다(다른 세션): {d}")
    for loc in TP.interrupted_archives(project):
        probs.append(f"중단된 이관이 있습니다(적용 중 표시가 남음): {loc} — 해당 엔진의 --restore로 먼저 복구합니다")
    return probs


def index_differs(project: Path, rel: str) -> bool:
    """작업 트리 파일이 Git 인덱스(스테이징본)와 다른지. 인덱스에 없으면 False."""
    try:
        p = subprocess.run(["git", "-C", str(project), "show", f":{rel}"], capture_output=True, timeout=120)
    except (OSError, subprocess.SubprocessError):
        return False
    if p.returncode != 0:
        return False
    f = project / rel
    return not f.is_file() or sha256_bytes(p.stdout) != sha256_file(f)


# ---------------------------------------------------------------- 판정 비교용 요약
def _rules_of(run: dict, lb: str) -> dict:
    import pd_visual as VS
    return VS._component_rules(Path("."), {"measurements": [dict(run, status="completed")]}, {"variants": [lb]})


def _round_rules(st: dict) -> dict:
    """선택된 탐색 라운드의 채택 근거(component_rules) — 이관 전후가 같아야 합니다."""
    import pd_visual as VS
    out = {}
    for ph, ex in ((st.get("exploration") or {}).items()):
        for r in (ex or {}).get("rounds") or [] if isinstance(ex, dict) else []:
            if isinstance(r, dict) and r.get("choice"):
                out[f"{ph}/{r.get('id')}"] = VS._component_rules(Path("."), r, r["choice"])
    return out


def _quality_inputs(st: dict) -> dict:
    """품질 평가·선택 게이트가 읽는 측정 결과 필드(경고·채움·뷰포트·스크린샷) — 이관 전후가 같아야 합니다."""
    out = {}
    for ph, ex in ((st.get("exploration") or {}).items()):
        for r in (ex or {}).get("rounds") or [] if isinstance(ex, dict) else []:
            for m in (r or {}).get("measurements") or []:
                for lb, v in ((m or {}).get("variants") or {}).items():
                    out[f"{ph}/{r.get('id')}/{m.get('run_id')}/{lb}"] = [
                        {k: x.get(k) for k in ("target", "viewport", "warnings", "blocking", "fill", "screenshot")} for x in v.get("results") or []]
    return out


def _verdicts(st: dict) -> dict:
    """CR 검증·제출 판정 필드(상태·통과·차단·경고·측정 수·실행) — 이관 전후가 같아야 합니다."""
    out = {}
    for cid, cr in (((st.get("changes") or {}).get("items")) or {}).items():
        sv = SCR._sv_rec(cr.get("verification"))
        out[cid] = {"status": cr.get("status"), "result": (cr.get("verification") or {}).get("result"),
                    "sv": {k: sv.get(k) for k in ("status", "passed", "blocking", "warnings", "measured", "run_id", "report_sha256", "spec_sha256")},
                    "submitted": SCR._sv_rec(cr.get("submitted"))}
    return out


# ---------------------------------------------------------------- 계획
def _report_candidates(project: Path, st: dict) -> tuple[list[dict], list[dict]]:
    """줄일 리포트와 건너뛴 리포트. 대상: 승인·끝난 CR이 가리키고 무결성 ok인 v1 리포트, 또는 기록은 있는데 쓰기 전에 멈춘 리포트."""
    items = ((st.get("changes") or {}).get("items") or {})
    ig = SCR.evidence_integrity(project, st)
    todo, skipped = [], []
    for e in ig["entries"]:
        cid, run = e["cr"], e["run_id"]
        cr = items.get(cid) or {}
        rdir = project / SCR.CHANGES_REL / cid / "runs" / run
        rp = rdir / MS.REPORT_NAME
        comp = (cr.get("evidence_compaction") or {}).get(run)
        rel = str(rp.relative_to(project))
        if e["role"] == "required":
            skipped.append({"report": rel, "why": "진행 중 CR(제출·승인 전) — 이관하지 않음"})
            continue
        if e["role"] == "superseded":
            continue
        if e["report"] == "compacted_ok":
            continue
        if e["report"] != "ok":
            skipped.append({"report": rel, "why": f"무결성 {e['report']} — 이관하지 않음(먼저 원인 확인)"})
            continue
        try:
            head = json.loads(rp.read_text(encoding="utf-8"))
        except (OSError, ValueError) as ex:
            skipped.append({"report": rel, "why": f"읽을 수 없음: {ex}"})
            continue
        if head.get("format") == SCR.REPORT_V2:
            continue
        sha = sha256_file(rp)
        todo.append({"cr": cid, "run_id": run, "report": rel, "original_sha256": sha, "original_bytes": rp.stat().st_size,
                     "pending_write": bool(comp and comp.get("original_sha256") == sha),
                     **({"recorded_compact_sha256": comp.get("compact_sha256")} if comp and comp.get("original_sha256") == sha else {})})
    return todo, skipped


def _summarize_v1(project: Path, c: dict) -> dict:
    """v1 리포트 → 요약본 바이트 + 판정 비교(같은 환경에서 원시 판정 = 요약본 판정)."""
    rdir = project / SCR.CHANGES_REL / c["cr"] / "runs" / c["run_id"]
    rp = rdir / MS.REPORT_NAME
    spec_p = rdir / MS.SPEC_NAME
    spec = json.loads(spec_p.read_text(encoding="utf-8"))
    raw_b = rp.read_bytes()
    raw = json.loads(raw_b.decode("utf-8"))
    parsed = SCR.parse(rp, c["run_id"], rdir, spec, {})
    summ = SCR.summarize(raw, parsed, sha256_file(spec_p), sha256_bytes(raw_b), len(raw_b))
    summ["source"] |= {"raw_path": None, "via": "artifact-compact"}  # 원본은 이관 보관소(상태의 evidence_compaction.archive)
    text = SCR.dump_report(summ)
    import tempfile
    with tempfile.TemporaryDirectory(prefix="pd-compact-") as td:  # 저장소 밖(계획 단계는 프로젝트에 아무것도 쓰지 않음)
        tmp = Path(td) / MS.REPORT_NAME
        tmp.write_text(text, encoding="utf-8")
        again = SCR.parse(tmp, c["run_id"], rdir, spec, {})
    data = text.encode("utf-8")
    return {"data": data, "sha256": sha256_bytes(data), "bytes": len(data), "same_judgement": again == parsed,
            "parsed": parsed, "results_digest": summ["results_digest"]}


def _stored_vs_reparse(st: dict, c: dict, parsed: dict) -> str | None:
    """기록된 차단 목록과 지금 다시 판정한 차단 목록 비교(정보). 스크린샷이 정리된 뒤에는 경고가 달라질 수 있어 차단만 봅니다."""
    cr = (((st.get("changes") or {}).get("items")) or {}).get(c["cr"]) or {}
    sv = SCR._sv_rec(cr.get("verification"))
    if sv.get("run_id") != c["run_id"] or sv.get("blocking") is None:
        return None
    now_b = sorted({f"{x['screen']}/{x['state']}@{x['viewport']}: {b}" for x in parsed["results"] for b in x["blocking"]})
    return "same" if now_b == sorted(sv["blocking"]) else "different(기록 당시와 측정 환경·파일이 다름 — 이관 전후는 같음)"


def compact_explore(st: dict) -> int:
    """탐색 측정 결과의 components → component_styles(제자리 변경). 바꾼 결과 수."""
    n = 0
    for ex in (st.get("exploration") or {}).values():
        for r in (ex or {}).get("rounds") or [] if isinstance(ex, dict) else []:
            for m in (r or {}).get("measurements") or []:
                for v in ((m or {}).get("variants") or {}).values():
                    res = v.get("results") or []
                    if not any(isinstance(x, dict) and "components" in x for x in res):
                        continue
                    if "component_styles" not in v:
                        v["component_styles"] = MS.component_styles(res)
                    for x in res:
                        if isinstance(x, dict) and x.pop("components", None) is not None:
                            n += 1
    return n


def compact_verifications(st: dict, at: str, note: str) -> list[str]:
    """끝난 CR(approved·cancelled) 검증 기록의 screen_verification.results → counts. 진행 중 CR은 건드리지 않습니다(제출 digest 보호)."""
    out = []
    for cid, cr in (((st.get("changes") or {}).get("items")) or {}).items():
        if not isinstance(cr, dict) or cr.get("status") not in SCR.TERMINAL:
            continue
        ver = cr.get("verification") or {}
        sv = ver.get("screen_verification") if isinstance(ver.get("screen_verification"), dict) else None
        if not sv or not isinstance(sv.get("results"), list):
            continue
        before = CH.digest(ver)
        res = sv.pop("results")
        sv.setdefault("counts", {"results": len(res), "with_blocking": sum(1 for x in res if isinstance(x, dict) and x.get("blocking")),
                                 "with_warnings": sum(1 for x in res if isinstance(x, dict) and x.get("warnings"))})
        cr.setdefault("state_compaction", {})["verification"] = {
            "original_digest": before, "compact_digest": CH.digest(ver), "removed": ["screen_verification.results"],
            "results": len(res), "at": at, "note": note,
            "detail_source": "리포트(report.json)의 결과별 판정 + 이관 보관소의 원래 design.json"}
        out.append(cid)
    return out


def plan(project: Path, st: dict) -> dict:
    todo, skipped = _report_candidates(project, st)
    reports = []
    for c in todo:
        try:
            s = _summarize_v1(project, c)
        except (OSError, ValueError, MS.ReportError) as e:
            skipped.append({"report": c["report"], "why": f"요약본을 만들 수 없음: {e}"[:200]})
            continue
        if not s["same_judgement"]:
            skipped.append({"report": c["report"], "why": "요약본 판정이 원시 판정과 다름 — 이관하지 않음"})
            continue
        if c.get("recorded_compact_sha256") and c["recorded_compact_sha256"] != s["sha256"]:
            skipped.append({"report": c["report"], "why": "이전 이관 기록의 요약본 해시와 지금 만든 요약본이 다름 — 자동으로 마무리하지 않음"})
            continue
        reports.append(c | {"compact_sha256": s["sha256"], "compact_bytes": s["bytes"], "results": len(s["parsed"]["results"]),
                            "results_digest": s["results_digest"], "stored_vs_reparse": _stored_vs_reparse(st, c, s["parsed"]), "_s": s})
    sim = copy.deepcopy(st)
    n_ex = compact_explore(sim)
    vers = compact_verifications(sim, now(), "")
    state_before = len((json.dumps(st, ensure_ascii=False, indent=2) + "\n").encode())
    state_after = len((json.dumps(sim, ensure_ascii=False, indent=2) + "\n").encode())
    return {"reports": reports, "skipped": skipped, "explore_results": n_ex, "verification_results": vers,
            "state_bytes": {"before": state_before, "after_estimate": state_after},
            "report_bytes": {"before": sum(r["original_bytes"] for r in reports), "after": sum(r["compact_bytes"] for r in reports)}}


def _public(p: dict) -> dict:
    return {**{k: v for k, v in p.items() if k != "reports"},
            "reports": [{k: v for k, v in r.items() if k != "_s"} for r in p["reports"]],
            "saving_bytes": (p["report_bytes"]["before"] - p["report_bytes"]["after"]) + (p["state_bytes"]["before"] - p["state_bytes"]["after_estimate"])}


# ---------------------------------------------------------------- 적용·검증·복구
def _snapshot(project: Path, st: dict) -> dict:
    ig = SCR.evidence_integrity(project, st)
    return {"chain_errors": CH.chain_errors(st), "verdicts": _verdicts(st), "rules": _round_rules(st), "quality": _quality_inputs(st),
            "integrity_bad": sorted(f"{e['cr']}/{e['run_id']}:{k}" for e in ig["entries"] for k in ("report", "spec")
                                    if e.get(k) and e[k] not in SCR.INTEGRITY_OK and e["role"] != "superseded")}


def _compare(before: dict, after: dict) -> list[str]:
    out = []
    for k in ("chain_errors", "verdicts", "rules", "quality", "integrity_bad"):
        if before[k] != after[k]:
            out.append(f"{k}: 이관 전후가 다릅니다")
    return out


def apply(project: Path, st: dict, p: dict, note: str) -> dict:
    """적용(pd_temp.guarded_apply): 세 엔진 판정 스냅샷 전후 비교 + 이 엔진의 요약본 해시·재판정 확인. 하나라도 다르면 자동 원상 복구."""
    at = now()
    state_sha_before = sha256_file(project / STATE_REL)
    rels = [STATE_REL] + [r["report"] for r in p["reports"]]
    holder = {}

    def do(archive: dict) -> list[str]:
        cur = load_state(project)
        before = _snapshot(project, cur)
        items = cur["changes"]["items"] if cur.get("changes") else {}
        for r in p["reports"]:
            items[r["cr"]].setdefault("evidence_compaction", {})[r["run_id"]] = {
                "format": SCR.REPORT_V2, "original_sha256": r["original_sha256"], "original_bytes": r["original_bytes"],
                "compact_sha256": r["compact_sha256"], "compact_bytes": r["compact_bytes"], "results": r["results"],
                "results_digest": r["results_digest"], "at": at, "note": note, "archive": archive}
        n_ex = compact_explore(cur)
        vers = compact_verifications(cur, at, note)
        for cid in vers:
            items[cid]["state_compaction"]["verification"]["archive"] = archive
        rec = {"format": COMPACTION_FORMAT, "event": "compacted", "at": at, "note": note, "state_sha256_before": state_sha_before,
               "archive": archive, "reports": [f"{r['cr']}/{r['run_id']}" for r in p["reports"]], "explore_results": n_ex, "verification_results": vers}
        cur.setdefault("state_compaction", []).append(rec)
        add_history(cur, "design", "state_compacted", None, f"리포트 {len(p['reports'])}개·탐색 결과 {n_ex}개·검증 기록 {len(vers)}개 경량화: {note[:120]}")
        save_state(project, cur)
        _simulate("after_save")
        for r in p["reports"]:
            TP.atomic_write_bytes(project / r["report"], r["_s"]["data"])
        problems = _compare(before, _snapshot(project, load_state(project)))
        for r in p["reports"]:
            f = project / r["report"]
            if sha256_file(f) != r["compact_sha256"]:
                problems.append(f"{r['report']}: 쓴 요약본 해시가 계획과 다릅니다")
            rdir = f.parent
            if SCR.parse(f, r["run_id"], rdir, json.loads((rdir / MS.SPEC_NAME).read_text(encoding="utf-8")), {}) != r["_s"]["parsed"]:
                problems.append(f"{r['report']}: 요약본 판정이 원시 판정과 다릅니다")
        holder.update(n_ex=n_ex, vers=vers, reports=rec["reports"])
        return problems
    try:
        r = TP.guarded_apply(project, "product-design", rels, note, {"engine": "product-design", "state_sha256_before": state_sha_before}, do)
    except TP.TempPathError as e:
        block(e.code, e.message)
    if not r["ok"]:
        return r
    return {"ok": True, "archive": r["archive"], "after": r["after"], "explore_results": holder.get("n_ex"),
            "verification_results": holder.get("vers"), "reports": holder.get("reports")}


def restore(project: Path, location: str, note: str) -> dict:
    chk = TP.archive_read(project, location)
    if not chk["ok"]:
        block("archive_invalid", "보관소를 확인할 수 없습니다.", problems=chk["problems"])
    if (chk["manifest"] or {}).get("engine") != "product-design":
        block("archive_engine_mismatch", "/product-design 이관 보관소가 아닙니다.")
    interrupted = (Path(location) / TP.APPLYING_MARK).is_file()
    if not interrupted:
        try:
            after = json.loads((Path(location) / "AFTER.json").read_text(encoding="utf-8"))["files"]
        except (OSError, ValueError, KeyError):
            block("archive_incomplete", "이관 완료 기록(AFTER.json)이 없습니다(이관이 끝나지 않았거나 이미 복구됨).")
        changed = [rel for rel, h in after.items() if not (project / rel).is_file() or sha256_file(project / rel) != h]
        if changed:
            block("changed_since_compaction", "이관 뒤 파일이 바뀌어 되돌리면 이후 변경이 사라집니다. 되돌리지 않습니다.", files=changed[:20])
    restored = TP.archive_restore_files(project, location)
    st = load_state(project)
    st.setdefault("state_compaction", []).append({"format": COMPACTION_FORMAT, "event": "restored", "at": now(), "note": note, "interrupted": interrupted,
                                                   "archive": {"location": location, "manifest_sha256": chk["manifest_sha256"]}})
    add_history(st, "design", "state_compaction_restored", None, f"이관 이전 원본으로 복구{'(중단된 이관)' if interrupted else ''}: {location}")
    save_state(project, st)
    src = Path(location) / (TP.APPLYING_MARK if interrupted else "AFTER.json")
    src.rename(Path(location) / "RESTORED.json")
    return {"ok": True, "restored": restored, "interrupted": interrupted}


def cmd_artifact_compact(a) -> None:
    project = Path(a.project).resolve()
    st = load_state(project)
    if st is None:
        block("not_started", f"{STATE_REL}이 없습니다.")
    if getattr(a, "release_archive", None):
        try:
            emit(TP.archive_release(project, a.release_archive, bool(getattr(a, "accept_local_history", False)), a.note or ""))
        except TP.TempPathError as e:
            block(e.code, e.message)
    if getattr(a, "restore", None):
        if not (a.note or "").strip():
            block("note_required", "복구에는 사용자 확인 문장(--note)이 필요합니다.")
        emit(restore(project, a.restore, a.note.strip()))
    pre = preconditions(project)
    p = plan(project, st)
    rels = [STATE_REL] + [r["report"] for r in p["reports"]]
    dirty = [rel for rel in rels if index_differs(project, rel)]
    nothing = not (p["reports"] or p["explore_results"] or p["verification_results"])
    pred = []
    if not nothing:  # 다른 엔진 판정 예측: 쓸 파일이 Build 검증 범위(freshness 입력)에 있으면 그 검증이 무효가 됨
        try:
            refs = TP.build_scope_refs(project)
            pred = [f"{rel}: Build 검증 범위가 읽는 파일입니다(이관하면 그 배치 검증이 무효가 됨 — 먼저 /product-build state-compact로 범위를 고정)"
                    for rel in rels if rel in refs]
        except TP.TempPathError as e:
            pred = [f"Build 검증 범위를 확인할 수 없습니다(fail-closed): {e.message}"]
    out = {"ok": True, "applied": False, "engine": "product-design", **_public(p), "preconditions": pre,
           "predicted_judgment_changes": pred, "unstaged_changes": dirty, "archives": TP.archives(project)}
    if not a.apply:
        out["next"] = ("이관할 항목이 없습니다." if nothing else
                       "판정 변화가 예측되어 적용할 수 없습니다(predicted_judgment_changes)." if pred else
                       "계획(대상·예상 절감)을 사용자에게 보여 주고 승인 문장을 받아 artifact-compact --apply --note \"<사용자 문장>\"")
        emit(out)
    if not (a.note or "").strip():
        block("note_required", "이관 적용에는 사용자 승인 문장(--note)이 필요합니다.")
    if pre:
        block("compaction_preconditions", "지금은 이관할 수 없습니다.", problems=pre)
    if pred:
        block("judgment_change_predicted", "이관하면 판정이 달라지는 것으로 예측되어 적용하지 않습니다(아무것도 쓰지 않음).", changes=pred)
    if nothing:
        emit(out | {"next": "이관할 항목이 없습니다(반복 실행 안전)."})
    if dirty and not getattr(a, "accept_unstaged", False):
        block("unstaged_changes", "작업 트리 파일이 스테이징본과 다릅니다. 확인 후 --accept-unstaged로 다시 실행합니다.", files=dirty)
    r = apply(project, st, p, a.note.strip())
    emit(out | {"applied": r["ok"], "result": r}, 0 if r["ok"] else 2)
