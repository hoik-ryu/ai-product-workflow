#!/usr/bin/env python3
"""/product-build 결정적 보조 스크립트(CLI 진입점). Python 3.11+, 표준 라이브러리만.

모든 출력은 JSON입니다. 종료 코드: 0 성공 / 2 차단(사용자 조치 필요, 상태 변경 없음) / 1 내부 오류(상태 변경 없음).
상태 파일(.ai-workflow/build.json)과 docs/build/만 씁니다. 다른 Skill의 상태·승인 문서는 읽기만 합니다.

M2.1 범위: init, check, scan, scope, plan-validate, submit plan, approve plan, reopen plan, waiver, status, adopt, execute-gate, guard.
배치 실행(M2.2)·자동 검증(M2.3)·정책 원장(M2.4)은 아직 없습니다.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path

# python3 -I(격리 모드)는 스크립트 폴더를 import 경로에 넣지 않으므로 이 폴더만 명시적으로 추가합니다. 바이트코드도 만들지 않습니다.
sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))

from pb_core import (  # noqa: E402
    BOILERPLATE_REL, BUILD_DIR_REL, DESIGN_STATE_REL, GENERATED_MARK, PLAN_FILES, PLAN_JSON_REL, PLAN_MD_REL, PROFILE_REL,
    STATE_REL, Blocked, add_history, baseline_changes, block, design_info, emit, engine_ref, git_lines, input_baseline,
    is_protected, load_profile, load_state, new_state, now, planning_gate, preflight, require_planning, require_state,
    save_state, sha_file, write_owned, design_pending_hits, amendment_stale_reason, design_chain_raw,
    package_scope, package_status, plan_files_ok, risk_tags, required_risk_tags,
)
from pb_inputs import compute_scope, load_model  # noqa: E402
from pb_plan import draft, render_md, suggest_groups, validate, waiver_valid  # noqa: E402
from pb_scan import (  # noqa: E402
    component_inventory, detect_commands, detect_stack, guess_paths, id_mentions, is_test_path, iter_source,
)
from pb_adopt import analyze  # noqa: E402
import pb_ledger as L  # noqa: E402
import pb_ui as U  # noqa: E402
import pb_uiev as UV  # noqa: E402
import pb_uireview as UR  # noqa: E402
import pb_uiguard as UG  # noqa: E402
import pb_temp as TP  # noqa: E402  (TEMP 산출물 저장소 밖 실행 폴더: docs/policies/artifact-retention.md)
from pb_exec import (  # noqa: E402
    DEP_LEVELS, EVIDENCE_REL, LOCK_REL, acquire_lock, changed_vs, classify, diff_states, ensure_gitignore, head_sha, heartbeat,
    in_patterns, load_checkpoint, lock_age_minutes, next_task, read_lock, release_lock, require_lock, save_base_tests, states_now, task_order,
    write_checkpoint,
)
from pb_verify import (  # noqa: E402
    batch_scope_files, batch_verdict, code_files, deps_affecting, deps_tree, evaluate, load_run, mentions_in_tests, run_steps, step_summary,
    tracked_files, tree_hash, update_history, pin_evidence,
)
import pb_verify as PV  # noqa: E402
import pb_scope as SC  # noqa: E402

SKILL_DIR = Path(__file__).resolve().parent.parent


# ---------------------------------------------------------------- 공통
def project_of(a) -> Path:
    p = Path(a.project).resolve()
    pf = preflight(p)
    if not pf["ok"]:
        block(pf["error"], pf["message"])
    return p


def read_plan(project: Path, required: bool = True) -> dict | None:
    p = project / PLAN_JSON_REL
    if not p.exists():
        if required:
            block("no_plan", f"{PLAN_JSON_REL}이 없습니다. scope --draft로 골격을 받아 계획을 작성하세요.")
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        block("plan_json_invalid", f"{PLAN_JSON_REL}을 JSON으로 읽을 수 없습니다: {e}")


def plan_hashes(project: Path) -> dict:
    return {rel: sha_file(project / rel) for rel in PLAN_FILES}


def profile_or_block(project: Path, required: bool = True) -> dict:
    prof, probs = load_profile(project, required=required)
    if probs:
        block("profile_invalid", f"{PROFILE_REL}에 문제가 있습니다.", problems=probs)
    return prof


def run_validate(project: Path, st: dict | None, plan: dict, profile: dict, dinfo: dict) -> dict:
    model = load_model(project)
    v = validate(plan, model, profile, dinfo, (st or {}).get("waivers", [])) | {"_model": model}
    umap = U.load_map(project)
    ui_errs = U.plan_conflicts(umap, plan)  # M3.1: 대응표가 있을 때만(없으면 기존 동작 그대로)
    # 신규 CMP에 대응표 밖 기존 후보 파일이 있으면 차단(부품 경로가 있을 때만). 원장은 new_reasons가 있을 때만 읽습니다.
    started = {k for k, x in ((st or {}).get("batches") or {}).items() if x.get("status") in U.STARTED}
    cand_errs, cand_warns = (U.candidate_conflicts(project, plan, profile, U.ui_profile(profile)[0], umap, lambda: L.load(project)["items"], started)
                             if isinstance(plan, dict) and v.get("derived") else ([], []))
    ui_errs += cand_errs
    v["warnings"] = v.get("warnings", []) + cand_warns
    if ui_errs:
        v["errors"] = v["errors"] + ui_errs
        v["ok"] = False
    return v


def waiver_status(st: dict, dinfo: dict) -> list[dict]:
    return [{"id": w["id"], "status": w["status"], "valid": waiver_valid(w, dinfo), "scope": w["scope"], "reason": w["reason"]}
            for w in st.get("waivers", [])]


def next_action(st: dict | None, project: Path) -> str:
    if st is None:
        return "init으로 상태 파일과 프로필을 만듭니다."
    s = st["plan"]["status"]
    if s == "drafting":
        if not (project / PLAN_JSON_REL).exists():
            return "scope --draft로 골격을 받아 Claude가 implementation-plan.json을 작성 → plan-validate"
        return "plan-validate로 검사 → (프리뷰 미승인 + 화면 배치면 사용자 승인 후 waiver add) → submit plan"
    if s == "awaiting_approval":
        return f"00-implementation-plan.md를 사용자에게 보여 주고 명시적 승인을 받으면 approve plan --revision {st['plan']['revision']} --note '<사용자 승인 문장>'"
    if s == "approved":
        act = [k for k, b in st["batches"].items() if b["status"] in ("in_progress", "paused", "failed")]
        if act:
            return f"{act[0]}가 {st['batches'][act[0]]['status']} 상태입니다. resume으로 이어서 합니다(새 배치를 시작하지 않음)."
        unv = [k for k, b in st["batches"].items() if b["status"] in ("implemented", "verify_failed", "stale", "imported")]
        if unv:
            return f"검증이 필요한 배치가 있습니다: {', '.join(unv)} → verify --batch <ID>(실패하면 resume --batch로 고친 뒤 다시 검증)."
        nxt = [k for k, b in st["batches"].items() if b["status"] == "planned"]
        if not nxt:
            pend = [k for k, b in st["batches"].items() if b["status"] == "verified" and (b.get("approval") == "user" or (b.get("verification") or {}).get("ui"))]
            return ("모든 배치가 검증되었습니다. 사용자 최종 승인이 필요한 배치: " + ", ".join(pend) + " → approve batch --batch <ID> --note") if pend \
                else "모든 배치가 검증되었습니다(최종 승인은 approve batch로 선택적으로 기록)."
        return f"다음 배치를 batch-start로 시작합니다(후보: {', '.join(nxt[:3])}). 선행 배치 조건은 execute-gate로 확인합니다."
    return "입력 문서가 바뀌어 계획이 outdated입니다. 영향(changed)을 사용자에게 설명하고 reopen plan --reason → 계획 수정 → submit plan"


# ---------------------------------------------------------------- 명령
def cmd_init(a) -> None:
    project = project_of(a)
    gate = require_planning(project)
    st = load_state(project)
    if st is not None:
        emit({"ok": True, "status": "already_initialized", "plan": {"status": st["plan"]["status"], "revision": st["plan"]["revision"]},
              "next": next_action(st, project)})
    created = []
    if not (project / PROFILE_REL).exists():
        write_owned(project, PROFILE_REL, render_profile(project))
        created.append(PROFILE_REL)
    # 실행(batch-start·verify)이 쓰는 것과 같은 목록(GITIGNORE_LINES)을 처음부터 씁니다. 기존 파일은 사용자 규칙을 그대로 두고 빠진 줄만 덧붙입니다.
    gi = project / BUILD_DIR_REL / ".gitignore"
    gi_before = gi.read_bytes() if gi.exists() else None
    if gi_before is None:
        write_owned(project, f"{BUILD_DIR_REL}/.gitignore", "# /product-build 실행 산출물(증거 원본 로그·스크린샷·실행 기록·잠금)은 Git에서 제외합니다(요약은 build.json에 기록).\n")
    ensure_gitignore(project)
    updated = []
    if gi_before is None:
        created.append(f"{BUILD_DIR_REL}/.gitignore")
    elif gi.read_bytes() != gi_before:
        updated.append(f"{BUILD_DIR_REL}/.gitignore")
    st = new_state(engine_ref())
    add_history(st, "plan", "initialized", 0, f"planning r{gate.get('planning_approved_revision')}")
    save_state(project, st)
    created.insert(0, STATE_REL)
    emit({"ok": True, "status": "initialized", "created": created, "updated": updated,
          "next": "프로필(docs/build/build-profile.toml)의 경로·검증 명령을 확인한 뒤 scope --draft"})


def render_profile(project: Path) -> str:
    gp = guess_paths(project)
    steps = []
    chosen = set()
    cmds = detect_commands(project)
    for c in cmds:
        if c["source"] == "Makefile" and c["stage"] in ("lint", "typecheck", "test", "build", "db", "e2e") and c["stage"] + c["run"] not in chosen:
            chosen.add(c["stage"] + c["run"])
            steps.append(c)
    if not steps:
        steps = [c for c in cmds if c["source"].startswith(BOILERPLATE_REL)]
    lines = []
    for c in steps:
        lines += ["[[verify.steps]]", f'name = "{c["name"]}"', f'stage = "{c["stage"]}"', f'run = "{c["run"]}"', f'cwd = "{c["cwd"]}"',
                  "requires = [" + ", ".join(f'"{r}"' for r in c.get("requires", [])) + "]", f"# 출처: {c['source']}" + (f" — {c['note']}" if c.get("note") else ""), ""]
    for c in cmds:
        if c not in steps and c["source"].endswith("package.json"):
            lines.append(f"# 후보(패키지 스크립트): {c['cwd']} {c['name'].split(':')[-1]} → {c.get('note', '')}")
    if not lines:
        lines = ["# 검증 명령을 찾지 못했습니다. 예:", "# [[verify.steps]]", '# name = "test"', '# stage = "test"', '# run = "make test"', '# cwd = "."', "# requires = []"]
    tpl = (SKILL_DIR / "templates/build-profile.toml").read_text(encoding="utf-8")
    js = lambda xs: json.dumps(xs, ensure_ascii=False)  # noqa: E731
    return (tpl.replace("{source}", js(gp["source"])).replace("{tests}", js(gp["tests"]))
            .replace("{components}", js(gp["components"])).replace("{steps}", "\n".join(lines)))


def cmd_check(a) -> None:
    project = project_of(a)
    gate = planning_gate(project)
    st = load_state(project)
    if not gate["ok"]:
        block(gate["error"], gate["message"], hint="기획 문서와 state.yaml은 수정하지 않았습니다. /product-start로 기획 승인 상태를 먼저 정리하세요.",
              build_state=bool(st))
    dinfo = design_info(project)
    prof, prof_probs = load_profile(project)
    out = {"ok": True, "design": {k: dinfo.get(k) for k in ("level", "reason", "workflow", "basis")}, "profile_problems": prof_probs}
    if st is None:
        emit(out | {"status": "not_initialized", "next": next_action(None, project)})
    plan = st["plan"]
    out["plan"] = {"status": plan["status"], "revision": plan["revision"]}
    base = input_baseline(project, gate, dinfo)
    cur = plan_hashes(project)
    if plan["status"] == "approved":
        changes = baseline_changes(plan["approved"]["inputs"], base)
        if changes:
            plan["status"] = "outdated"
            plan["validity"] = {"status": "outdated", "reason": "입력 문서(기획·디자인 승인)가 계획 승인 이후 바뀌었습니다", "changed": changes, "detected_at": now()}
            add_history(st, "plan", "outdated", plan["revision"], "; ".join(changes)[:500])
            save_state(project, st)
            emit(out | {"ok": False, "error": "plan_outdated", "message": "계획 승인 이후 입력 문서가 바뀌어 계획이 무효(outdated)가 되었습니다. 실행할 수 없습니다.",
                        "changed": changes, "plan": {"status": "outdated", "revision": plan["revision"]}, "next": next_action(st, project)}, 2)
        modified = [] if plan_files_ok(project, plan["approved"]["hashes"], cur) else [k for k, v in plan["approved"]["hashes"].items() if cur.get(k) != v]
        if modified:
            emit(out | {"ok": False, "error": "plan_modified", "message": "승인된 계획 파일이 승인 이후 바뀌었습니다. 승인으로 인정하지 않습니다(자동으로 다시 승인하지 않음).",
                        "paths": modified, "next": "변경이 의도한 것이면 reopen plan → submit plan → 사용자 승인. 아니면 파일을 승인 때 내용으로 되돌리세요."}, 2)
    elif plan["status"] == "outdated":
        out.update(ok=False, error="plan_outdated", changed=plan.get("validity", {}).get("changed", []))
    elif plan["status"] == "awaiting_approval":
        modified = [k for k, v in plan["submitted"]["hashes"].items() if cur.get(k) != v]
        changes = baseline_changes(plan["submitted"]["inputs"], base)
        if modified or changes:
            out["warnings"] = ([f"제출 이후 계획 파일 변경: {', '.join(modified)}"] if modified else []) + \
                              ([f"제출 이후 입력 변경: {'; '.join(changes)}"] if changes else [])
            out["next"] = "제출한 내용과 다릅니다. 다시 submit plan 한 뒤 사용자 승인을 받습니다."
    if plan["status"] == "approved":
        changed = mark_stale(project, st, prof)
        if changed:
            save_state(project, st)
            out.setdefault("warnings", []).append("검증 이후 코드가 바뀌어 재검증이 필요한 배치: " + ", ".join(f"{k}({v})" for k, v in changed.items()))
    out["waivers"] = waiver_status(st, dinfo)
    out["batches"] = {k: {"status": v["status"], "approval": v.get("approval")} for k, v in st["batches"].items()}
    out.setdefault("next", next_action(st, project))
    emit(out, 0 if out["ok"] else 2)


def cmd_scan(a) -> None:
    project = project_of(a)
    prof = profile_or_block(project, required=False)
    paths = prof["paths"]
    roots = sorted(set((paths.get("source") or []) + (paths.get("tests") or []))) or None
    files = iter_source(project, roots, paths.get("exclude"))
    mentions = id_mentions(project, files)
    kinds: dict[str, dict] = {}
    for i, m in mentions.items():
        k = i.split("-")[0]
        kinds.setdefault(k, {"ids": 0, "in_tests": 0, "in_code": 0})
        kinds[k]["ids"] += 1
        kinds[k]["in_tests"] += bool(m["test"])
        kinds[k]["in_code"] += bool(m["code"])
    out = {"ok": True, "stack": detect_stack(project), "commands": detect_commands(project),
           "paths_used": roots or "(프로필 없음: 저장소 전체에서 docs·.ai-workflow·design-preview 제외)", "path_suggestions": guess_paths(project),
           "files": {"source": len(files), "tests": sum(1 for f in files if is_test_path(f))},
           "id_mentions": kinds, "note": "ID 언급은 구현·검증 근거가 아닙니다(adopt에서 후보로만 씀)."}
    if paths.get("components"):
        model = load_model(project)
        inv = component_inventory(project, paths["components"], files, model["CMP"])
        out["components"] = {"files": len(inv["files"]), "cmp_mapped": sum(1 for v in inv["cmp_candidates"].values() if v),
                             "cmp_total": len(model["CMP"]), "unmapped_cmp": inv["unmapped_cmp"],
                             "most_used": sorted(({"file": x["file"], "used_by": x["used_by_count"]} for x in inv["files"]), key=lambda x: -x["used_by"])[:10]}
    emit(out)


def cmd_scope(a) -> None:
    project = project_of(a)
    require_planning(project)
    prof = profile_or_block(project, required=False)
    model = load_model(project)
    plan = read_plan(project, required=False)
    sc = (plan or {}).get("scope") or {}
    prios = a.priorities.split(",") if a.priorities else (sc.get("priorities") or prof["scope"]["priorities"])
    include = sc.get("include") if plan else []
    scope = compute_scope(model, prios, include, (plan or {}).get("deferred"))
    out = {"ok": True, "has_design": model["has_design"],
           "counts": {"FR": len(model["FR"]), "US": len(model["US"]), "AC": len(model["AC"]), "SCR": len(model["SCR"]), "CMP": len(model["CMP"]),
                      "deleted": len(model["deleted"]), "US_in_scope": len(scope["US"]), "AC_in_scope": len(scope["AC"]),
                      "AC_active": len(scope["AC_active"]), "AC_non_ui": len(scope["AC_non_ui"]), "AC_unmapped": len(scope["AC_unmapped"]),
                      "SCR_required": len(scope["SCR_required"]), "SCR_related_optional": len(scope["SCR_related_optional"])},
           "scope": scope, "deleted": model["deleted"],
           "priorities": {p: sorted(u for u, s in model["US"].items() if s["priority"] == p) for p in ("Must", "Should", "Could")}}
    dlevel = design_info(project)["level"]
    out["design_level"] = dlevel
    ui_allowed = dlevel in ("L2", "L3")
    if not model["has_design"]:
        out["note"] = "UX Spec 문서가 없어 화면 범위를 계산하지 않았습니다. 화면 없는 DB/API 배치만 계획할 수 있습니다."
    elif not ui_allowed:
        out["note"] = "UX Spec이 승인되지 않아 화면 범위는 참고용입니다. 화면 없는 DB/API 배치만 계획할 수 있습니다(초안도 화면 없이 만듦)."
    if a.suggest or a.draft:
        b = prof["batching"]
        scr = sorted(set(scope["SCR_required"]) | set(scope["SCR_related_optional"]))
        out["groups"] = [{"key": g["key"], "screens": g["screens"]} for g in suggest_groups(model, scr, int(b["max_screens"]), int(b["min_screens"]))] if scr else []
    if a.draft:
        umap = U.load_map(project)
        mapped = set((umap or {}).get("components") or {})
        out["draft"] = draft(model, scope, prof, ui_allowed, mapped)
        if mapped:
            out["reused_from_ui_map"] = sorted(c for bt in out["draft"]["batches"] for c in (bt.get("components") or {}).get("reuse", []) if c in mapped)
        news = {c for bt in out["draft"]["batches"] for c in (bt.get("components") or {}).get("new", [])}
        uprof = U.ui_profile(prof)[0]
        if news and (uprof.get("component_roots") or prof["paths"].get("components")):
            found = [x for x in U.candidates(project, prof, uprof, umap)["unmapped"] if x["cmp"] in news and x["candidates"]]
            if found:
                out["component_candidates"] = {
                    "items": found,
                    "note": "초안이 새로 만든다고 제안한 CMP에 대응표 밖 기존 후보 파일이 있습니다. 후보일 뿐 같은 부품이라는 확정이 아닙니다. "
                            "같은 부품이면 사용자 확인 후 ui-map register --cmp --path --export --note로 등록하고 scope --draft를 다시 받습니다. "
                            "그대로 두면 plan-validate가 unmapped_candidate_exists로 막습니다(다른 부품이면 원장 결정 ID를 components.new_reasons에)."}
        out["next"] = f"draft를 {PLAN_JSON_REL}로 저장해 제목·목표·작업·의존성·위험 태그를 다듬고 plan-validate"
    emit(out)


def cmd_plan_validate(a) -> None:
    project = project_of(a)
    require_planning(project)
    st = load_state(project)
    prof = profile_or_block(project, required=False)
    plan = read_plan(project)
    dinfo = design_info(project)
    v = run_validate(project, st, plan, prof, dinfo)
    v.pop("_model")
    v["design"] = {k: dinfo.get(k) for k in ("level", "reason", "basis")}
    emit(v, 0 if v["ok"] else 2)


def cmd_submit(a) -> None:
    project = project_of(a)
    gate = require_planning(project)
    st = require_state(project)
    plan_st = st["plan"]
    if plan_st["status"] in ("approved", "outdated"):
        block("plan_not_editable", f"계획이 {plan_st['status']} 상태입니다. 바꾸려면 먼저 reopen plan --reason으로 다시 엽니다.")
    prof = profile_or_block(project, required=True)
    plan = read_plan(project)
    dinfo = design_info(project)
    v = run_validate(project, st, plan, prof, dinfo)
    model = v.pop("_model")
    if not v["ok"]:
        block("plan_invalid", "계획 검증에 실패했습니다. 제출하지 않았습니다.", errors=v["errors"], warnings=v["warnings"])
    md = project / PLAN_MD_REL
    if md.exists() and GENERATED_MARK not in md.read_text(encoding="utf-8"):
        block("plan_md_conflict", f"{PLAN_MD_REL}이 이미 있고 이 Skill이 만든 파일이 아닙니다. 덮어쓰지 않았습니다.")
    base = input_baseline(project, gate, dinfo)
    before = {PLAN_JSON_REL: sha_file(project / PLAN_JSON_REL), PROFILE_REL: sha_file(project / PROFILE_REL)}
    if plan_st["status"] == "awaiting_approval":
        sub = plan_st["submitted"]
        if {k: sub["hashes"].get(k) for k in before} == before and not baseline_changes(sub["inputs"], base):
            emit({"ok": True, "status": "already_submitted", "revision": plan_st["revision"], "next": next_action(st, project)})
    revision = plan_st["revision"] + 1
    write_owned(project, PLAN_MD_REL, render_md(plan, v, model, revision, base, st["waivers"], prof))
    hashes = plan_hashes(project)
    plan_st.update(status="awaiting_approval", revision=revision)
    plan_st["submitted"] = {"revision": revision, "at": now(), "hashes": hashes, "inputs": base,
                            "summary": v["derived"]["counts"], "warnings": v["warnings"]}
    add_history(st, "plan", "submitted", revision, f"배치 {v['derived']['counts']['batches']}개(자동 {v['derived']['counts']['auto']}, 사용자 {v['derived']['counts']['user']})")
    save_state(project, st)
    emit({"ok": True, "status": "awaiting_approval", "revision": revision, "document": PLAN_MD_REL, "summary": v["derived"]["counts"],
          "user_approval_batches": {k: x["approval_reasons"] for k, x in v["derived"]["batches"].items() if x["approval"] == "user"},
          "warnings": v["warnings"], "next": next_action(st, project)})


def cmd_approve(a) -> None:
    project = project_of(a)
    gate = require_planning(project)
    st = require_state(project)
    if a.target == "batch":
        return cmd_approve_batch(a, project, st)
    if a.revision is None:
        block("invalid_arguments", "approve plan에는 --revision이 필요합니다.")
    p = st["plan"]
    if p["status"] != "awaiting_approval":
        block("not_awaiting_approval", f"계획 상태가 {p['status']}입니다. 제출(submit plan)된 revision만 승인할 수 있습니다.")
    if a.revision != p["revision"]:
        block("revision_mismatch", f"승인 대상 revision은 r{p['revision']}입니다(요청: r{a.revision}).")
    if not (a.note or "").strip():
        block("approval_statement_required", "사용자의 명시적 승인 문장을 --note로 기록해야 합니다(애매한 응답은 승인이 아님).")
    cur = plan_hashes(project)
    changed = [k for k, v in p["submitted"]["hashes"].items() if cur.get(k) != v]
    if changed:
        block("changed_since_submit", "제출한 뒤 계획 파일이 바뀌었습니다. 다시 submit plan 한 뒤 승인받으세요.", paths=changed)
    dinfo = design_info(project)
    base = input_baseline(project, gate, dinfo)
    changes = baseline_changes(p["submitted"]["inputs"], base)
    if changes:
        block("inputs_changed_since_submit", "제출 이후 입력 문서(기획·디자인 승인)가 바뀌었습니다. 다시 제출해야 합니다.", changed=changes)
    prof = profile_or_block(project)
    plan = read_plan(project)
    v = run_validate(project, st, plan, prof, dinfo)
    v.pop("_model")
    if not v["ok"]:
        block("plan_invalid", "승인 시점 검증에 실패했습니다(waiver 철회 등). 승인하지 않았습니다.", errors=v["errors"])
    old = st["batches"]
    new_ids = [b["id"] for b in plan["batches"]]
    progressed = [k for k, b in old.items() if k not in new_ids and b["status"] != "planned"]
    if progressed:
        block("batch_removed_with_progress", "진행 기록이 있는 배치가 새 계획에서 빠졌습니다.", batches=progressed)
    batches = {}
    for bid in new_ids:
        x = v["derived"]["batches"][bid]
        prev = old.get(bid, {})
        # 기존 배치의 실행·검증·승인·목표 변경 기록은 보존하고, 계획에서 오는 항목만 갱신(계획 재승인으로 이력을 잃지 않음)
        batches[bid] = {**prev, "status": prev.get("status", "planned"),
                        "approval": x["approval"], "approval_reasons": x["approval_reasons"], "requires_design": x["requires_design"],
                        "design_path": x["design_path"], "waiver": x["waiver"], "depends_on": x["depends_on"],
                        "ac_targets": x["ac_targets"], "plan_revision": p["revision"]}
        if prev and prev.get("ac_targets") not in (None, x["ac_targets"]):
            batches[bid].setdefault("target_history", []).append({"at": now(), "plan_revision": p["revision"], "previous": prev["ac_targets"]})
    if p.get("approved"):
        p["last_approved"] = p["approved"]
    p["approved"] = {"revision": p["revision"], "at": now(), "hashes": cur, "inputs": base, "statement": a.note.strip(),
                     "summary": v["derived"]["counts"]}
    p["status"] = "approved"
    p["validity"] = {"status": "valid"}
    st["batches"] = batches
    add_history(st, "plan", "approved", p["revision"], a.note.strip()[:200])
    save_state(project, st)
    emit({"ok": True, "status": "approved", "revision": p["revision"], "batches": {k: {"approval": b["approval"]} for k, b in batches.items()},
          "next": next_action(st, project)})


def cmd_reopen(a) -> None:
    project = project_of(a)
    st = require_state(project)
    p = st["plan"]
    if p["status"] not in ("approved", "outdated", "awaiting_approval"):
        block("not_reopenable", f"계획 상태가 {p['status']}입니다.")
    if not a.reason.strip():
        block("reason_required", "다시 여는 사유가 필요합니다.")
    active = [k for k, b in st["batches"].items() if b["status"] in ("in_progress", "paused", "failed")]  # 실제로 진행 중인 배치만
    if active:
        block("batch_in_progress", "진행 중인 배치가 있어 계획을 다시 열 수 없습니다.", batches=active)
    prev = p["status"]
    if p.get("approved"):
        p["last_approved"] = p["approved"]
    p["approved"] = None
    p["status"] = "drafting"
    add_history(st, "plan", "reopened", p["revision"], f"{prev} → drafting: {a.reason.strip()[:200]}")
    save_state(project, st)
    emit({"ok": True, "status": "drafting", "from": prev, "next": next_action(st, project)})


def cmd_waiver(a) -> None:
    project = project_of(a)
    require_planning(project)
    st = require_state(project)
    dinfo = design_info(project)
    if a.action == "revoke":
        w = next((w for w in st["waivers"] if w["id"] == a.id), None)
        if not w:
            block("unknown_waiver", f"{a.id} waiver가 없습니다.")
        if w["status"] != "active":
            emit({"ok": True, "status": "already_revoked", "id": a.id})
        if not (a.reason or "").strip():
            block("reason_required", "철회 사유가 필요합니다.")
        w["status"] = "revoked"
        w["revoked"] = {"at": now(), "reason": a.reason.strip()}
        add_history(st, "waiver", "revoked", None, f"{a.id}: {a.reason.strip()[:200]}")
        save_state(project, st)
        emit({"ok": True, "status": "revoked", "id": a.id,
              "note": "이 waiver로 계획된 화면 배치는 execute-gate에서 차단됩니다. 계획을 다시 제출·승인해야 합니다."})
    if a.kind != "preview":
        block("unsupported_waiver", "M2.1에서 지원하는 예외는 preview(프리뷰 미승인 구현 진입)뿐입니다.")
    if dinfo["level"] == "L3":
        block("waiver_not_needed", "프리뷰가 이미 승인되어 waiver가 필요하지 않습니다.")
    if dinfo["level"] != "L2":
        block("waiver_not_allowed", f"preview waiver는 프리뷰 승인만 대신합니다. UX Spec(게이트가 켜졌으면 Design Direction 포함)이 승인되어야 합니다: {dinfo.get('reason')}",
              hint="화면 없는 DB/API 배치(non_ui)는 기획 승인만으로 계획할 수 있습니다.")
    if not (a.reason or "").strip():
        block("reason_required", "waiver 사유가 필요합니다.")
    batches = [b.strip() for b in (a.batches or "").split(",") if b.strip()]
    if not a.all_ui and not batches:
        block("scope_required", "적용 범위가 필요합니다: --batches B1,B2 또는 --all-ui")
    warnings = []
    plan = read_plan(project, required=False)
    if plan and batches:
        ids = {b.get("id") for b in plan.get("batches", []) if isinstance(b, dict)}
        unknown = [b for b in batches if b not in ids]
        if unknown:
            block("unknown_batch", f"계획에 없는 배치: {', '.join(unknown)}")
    if st["plan"]["status"] == "approved":
        warnings.append("계획이 이미 승인되었습니다. 이 waiver를 계획에 반영하려면 reopen plan → submit plan → 승인이 필요합니다.")
    record = {"id": f"WVR-{len(st['waivers']) + 1:03d}", "kind": "preview", "status": "active", "reason": a.reason.strip(),
              "statement": (a.note or "").strip(), "scope": {"all_ui": bool(a.all_ui), "batches": batches},
              "basis": {"level": dinfo["level"], **dinfo.get("basis", {})}, "approved_at": now()}
    if not a.confirm or not record["statement"]:
        emit({"ok": True, "status": "confirmation_required", "would_record": record,
              "message": "사용자에게 사유·범위·영향(시각 확인을 배치 검토로 대신, design.json의 프리뷰 상태는 그대로)을 설명하고 명시적 승인을 받은 뒤 "
                         "--note '<사용자 승인 문장>' --confirm으로 다시 실행하세요."})
    st["waivers"].append(record)
    add_history(st, "waiver", "approved", None, f"{record['id']} preview: {record['reason'][:120]} / 범위: {'모든 화면 배치' if a.all_ui else ', '.join(batches)}")
    save_state(project, st)
    emit({"ok": True, "status": "recorded", "waiver": record, "warnings": warnings,
          "note": "design.json의 프리뷰 상태는 바꾸지 않았습니다(in_progress 그대로)."})


def cmd_status(a) -> None:
    project = Path(a.project).resolve()
    st = load_state(project)
    gate = planning_gate(project)
    dinfo = design_info(project) if gate["ok"] or (project / DESIGN_STATE_REL).exists() else {"level": "L0"}
    out = {"ok": True, "build": None, "design_level": dinfo.get("level"), "design_reason": dinfo.get("reason")}
    if st:
        p = st["plan"]
        prof_ro, _ = load_profile(project)
        pbs = _plan_batches(project)
        out["needs_reverify"] = {k: w for k, b in st["batches"].items() if (w := freshness(project, prof_ro, k, b, pbs.get(k)))}
        sw = {}
        for k, b in st["batches"].items():
            try:
                if (ws := SC.warnings(project, prof_ro, pbs.get(k), b.get("verification") or {})):
                    sw[k] = ws
            except Exception:  # noqa: BLE001 — 경고는 판정이 아님(실패해도 조회를 막지 않음)
                pass
        if sw:
            out["scope_warnings"] = sw
        led = L.load(project)
        out["ledger"] = {"open": {t: sum(1 for i in led["items"] if i["type"] == t and i["status"] == "open") for t in L.TYPES},
                         "blocking_open": {i["id"]: L.affected_batches(i, pbs) for i in led["items"] if i["blocking"] and i["status"] == "open"},
                         "proposals_pending": [p["id"] for p in led["proposals"] if p["status"] in ("proposed", "approved")]}
        out["build"] = {"plan": {"status": p["status"], "revision": p["revision"],
                                 "approved_revision": (p.get("approved") or {}).get("revision"),
                                 "validity": p.get("validity")},
                        "batches": {k: {"status": b["status"], "approval": b.get("approval"), "design_path": b.get("design_path"),
                                        **({"tasks_done": f"{sum(1 for x in b['run']['tasks'].values() if x['status'] == 'done')}/{len(b['run']['tasks'])}",
                                            "checkpoint": b["run"].get("checkpoint"), "failure": b["run"].get("failure"),
                                            "findings": b["run"].get("findings")} if b.get("run") else {}),
                                        **({"verification": {"run_id": b["verification"]["run_id"], "counts": b["verification"]["counts"],
                                                             "stale_reason": b["verification"].get("stale_reason")}} if b.get("verification") else {})}
                                    for k, b in st["batches"].items()},
                        "lock": read_lock(project),
                        "waivers": waiver_status(st, dinfo), "history_count": len(st["history"])}
    out["next"] = next_action(st, project)
    if a.all:
        out["planning"] = {"ok": gate["ok"], "discovery_status": gate.get("discovery_status"), "planning_status": gate.get("planning_status"),
                           "planning_approved_revision": gate.get("planning_approved_revision"), "message": gate.get("message")}
        out["design"] = {"stages": dinfo.get("stages"), "workflow": dinfo.get("workflow"), "problems": dinfo.get("problems", [])}
        bp = project / BOILERPLATE_REL
        if bp.exists():
            try:
                d = json.loads(bp.read_text(encoding="utf-8"))
                out["init"] = {"status": d.get("status"), "source": {k: (d.get("source") or {}).get(k) for k in ("ref", "commit")},
                               "verification": {k: v.get("result") for k, v in (d.get("verification") or {}).items()
                                                if isinstance(v, dict) and "result" in v}}  # product-init이 기록한 단계 결과 그대로
            except (json.JSONDecodeError, OSError):
                out["init"] = {"status": "unreadable"}
        else:
            out["init"] = None
        notes = []
        if gate.get("state_yaml_design_status") == "not_started" and any(v.get("status") == "approved" for v in (dinfo.get("stages") or {}).values()):
            notes.append("state.yaml의 design: not_started는 '기획 승인으로 디자인 단계가 열림' 표시입니다. 디자인 진행 상태는 design.json 기준입니다(이 Skill은 고치지 않음).")
        out["notes"] = notes
    emit(out)


def cmd_adopt(a) -> None:
    project = project_of(a)
    require_planning(project)
    prof = profile_or_block(project, required=False)
    model = load_model(project)
    plan = read_plan(project, required=False)
    sc = (plan or {}).get("scope") or {}
    scope = compute_scope(model, sc.get("priorities") or prof["scope"]["priorities"], sc.get("include"), (plan or {}).get("deferred"))
    out = analyze(project, model, scope, prof, plan)
    if a.save:
        write_owned(project, f"{BUILD_DIR_REL}/adopt-analysis.json", json.dumps(out | {"at": now()}, ensure_ascii=False, indent=2) + "\n")
        out["saved"] = f"{BUILD_DIR_REL}/adopt-analysis.json"
    if not a.full:
        out["screens"] = {k: {"signal": v["signal"], "candidate": v["candidate"]} for k, v in out["screens"].items()}
        out["acs"] = {k: v["evidence_level"] for k, v in out["acs"].items()}
        if out.get("components"):
            out["components"] = {"unmapped_cmp": out["components"]["unmapped_cmp"], "files": len(out["components"]["files"])}
    emit(out)


def package_state_files(project: Path) -> set[str]:
    """진행 중(executing) 변경 패키지의 상태·계약 파일: 소유 Skill CLI(/product-change·/product-design)만 쓰는 파일.
    배치 실행 중 계약 개정(amend-contract·approve-contract)이나 디자인 변경 제출로 바뀌어도 배치 작업과 무관하므로
    실행 기준 충돌(base_conflict)로 세지 않습니다. 제품 코드·테스트·문서는 포함하지 않습니다(CP-003 제약 C)."""
    pkg = package_scope(project)
    if not pkg or pkg["status"] != "executing":
        return set()
    return {".ai-workflow/design.json", ".ai-workflow/change.json", f"docs/changes/{pkg['id']}.json", f"docs/changes/{pkg['id']}.md"}


def package_authorized_paths(project: Path) -> set[str]:
    """진행 중(executing) 변경 패키지가 승인 범위로 바꾼 보호 경로(읽기 전용 판정):
    기획·계획 제안(snapshot-planning·snapshot-plan)의 해시와 지금 내용이 같은 파일, 제출된 패키지 디자인 변경(awaiting_confirmation)의
    결과 해시와 지금 내용이 같은 파일, 패키지 진행 중 소유 Skill CLI가 쓰는 상태·계약 파일. 내용이 제안·제출과 다르면 포함하지 않습니다."""
    pkg = package_scope(project)
    if not pkg or pkg["status"] != "executing":
        return set()
    ok: set[str] = set()
    for prop in (pkg.get("planning_proposal") or {}, pkg.get("plan_proposal") or {}):
        for rel, h in (prop.get("hashes") or {}).items():
            if h and sha_file(project / rel) == h:
                ok.add(rel)
    try:
        dst = json.loads((project / ".ai-workflow/design.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        dst = {}
    for cr in (((dst.get("changes") or {}).get("items")) or {}).values():
        if not isinstance(cr, dict) or cr.get("package") != pkg["id"] or cr.get("status") != "awaiting_confirmation":
            continue
        for rel, pair in ((cr.get("submitted") or {}).get("file_transitions") or {}).items():
            if isinstance(pair, list) and len(pair) == 2 and pair[1] and sha_file(project / rel) == pair[1]:
                ok.add(rel)
    ok |= package_state_files(project)
    return ok


def officially_approved_paths(project: Path, paths: list[str]) -> set[str]:
    """보호 경로 중 지금 내용이 소유 Skill의 공식 승인 기록과 일치하는 것(읽기 전용 판정, 커밋 여부와 무관):
    - docs/planning/*: 기획 게이트 통과(승인본 또는 진행 중 패키지 기획 제안)이고 그 해시와 같음
    - docs/design/*: 단계 승인 기록의 해시(승인 패치 체인 적용 후)와 같음
    - design-preview/*: 프리뷰 단계가 승인 상태이고 product-design 교차 검증에 프리뷰 문제가 없음(트리 해시 = 승인 해시)
    - state.yaml·design.json: 소유 Skill의 판정(기획 게이트·디자인 교차 검증)이 승인 기록과 일치한다고 보고함
    그 밖(디자인 탐색·백업·메모 등 승인 대상이 아닌 보호 경로)은 포함하지 않습니다."""
    from pb_core import WORKFLOW_STATE_REL, _approved_record, read_design_state, read_gate
    paths = [p for p in paths if p]
    if not paths:
        return set()
    gate = read_gate(project)
    dinfo = design_info(project) if (project / DESIGN_STATE_REL).exists() else {"present": False}
    bad = {x.get("stage") for x in (dinfo.get("problems") or []) if x.get("kind") != "pending_change"}
    approved: dict[str, str] = {}
    if dinfo.get("present"):
        raw = read_design_state(project)
        for stg in ("ux_planning", "ux_spec", "design_direction", "preview"):
            approved.update({k: v for k, v in ((_approved_record(raw, stg) or {}).get("hashes") or {}).items() if isinstance(v, str)})
        for amd in design_chain_raw(project):
            for rel, pair in (amd.get("file_transitions") or {}).items():
                if isinstance(pair, list) and len(pair) == 2:
                    approved[rel] = pair[1]
    preview_ok = (dinfo.get("stages") or {}).get("preview", {}).get("status") == "approved" and "preview" not in bad
    out = set()
    for rel in paths:
        if rel.startswith("docs/planning/"):
            if gate.get("ok") and (gate.get("planning_hashes") or {}).get(rel) == sha_file(project / rel):
                out.add(rel)
        elif rel.startswith("docs/design/"):
            if rel in approved and approved[rel] == sha_file(project / rel):
                out.add(rel)
        elif rel.startswith("design-preview/"):
            if preview_ok:
                out.add(rel)
        elif rel == WORKFLOW_STATE_REL:
            if gate.get("ok"):
                out.add(rel)
        elif rel == DESIGN_STATE_REL:
            if dinfo.get("present") and not bad and dinfo.get("stages"):
                out.add(rel)
    return out


def package_owned_dirty(project: Path, st: dict, pkg: dict, dirty: dict) -> set[str]:
    """(변경 패키지) 지금 미커밋인 파일 중 이 패키지가 만든 것으로 증명되는 파일(읽기 전용 판정):
    이 패키지 진행 중 시작한 다른 배치 실행이 제출(batch-submit)한 내용과 지금 해시가 같은 파일, 또는 패키지 제안·제출된 디자인 변경과 같은 파일.
    해시가 다르면(제출 이후 누가 또 바꿈) 포함하지 않아 기존처럼 사용자 확인을 요구합니다."""
    if not pkg or pkg.get("status") != "executing":
        return set()
    out = set(package_authorized_paths(project)) & set(dirty)
    for bid, x in (st.get("batches") or {}).items():
        if bid not in pkg["batches"]:
            continue
        run = x.get("run") or {}
        if not (pkg.get("opened_at") and str(run.get("started_at") or "") >= pkg["opened_at"]):
            continue  # 이 패키지가 열린 뒤 시작한 실행만
        for rel, h in ((run.get("submitted") or {}).get("files") or {}).items():
            if rel in dirty and dirty[rel] == h:
                out.add(rel)
    return out


def ensure_package_batch(project: Path, st: dict, bid: str) -> bool:
    """(변경 패키지) 승인된 패키지의 계획 제안(snapshot-plan 해시와 같은 계획 파일)에 새로 생긴 재작업 배치를 상태에 등록합니다.
    새 배치는 원래 계획 승인 때만 상태에 생기는데, 패키지에서는 계획 승인이 최종 통합 승인 뒤 finalize에서 일어나므로
    그 전에 재작업 배치를 실행·검증할 수 없었습니다. 등록 값은 계획 승인과 같은 계산(run_validate)이고 finalize의 계획 승인은
    기존 배치 기록을 보존하므로 그대로 이어집니다. 패키지가 아니거나 계약 범위(rework) 밖이면 아무것도 하지 않습니다."""
    if bid in st["batches"]:
        return False
    pkg = package_scope(project)
    if not pkg or pkg["status"] != "executing" or bid not in pkg["rework"]:
        return False
    prop = pkg.get("plan_proposal") or {}
    cur = plan_hashes(project)
    if not prop or any(cur.get(k) != v for k, v in (prop.get("hashes") or {}).items()):
        block("plan_proposal_mismatch", f"계획 파일이 변경 패키지 {pkg['id']}의 계획 제안(snapshot-plan)과 다릅니다. snapshot-plan을 다시 한 뒤 시작합니다.")
    plan = read_plan(project)
    v = run_validate(project, st, plan, profile_or_block(project), design_info(project))
    v.pop("_model", None)
    if not v["ok"] or bid not in v["derived"]["batches"]:
        block("plan_invalid", f"계획 제안 검증에 실패해 {bid}를 등록하지 않았습니다.", errors=v.get("errors"))
    x = v["derived"]["batches"][bid]
    st["batches"][bid] = {"status": "planned", "approval": x["approval"], "approval_reasons": x["approval_reasons"],
                          "requires_design": x["requires_design"], "design_path": x["design_path"], "waiver": x["waiver"],
                          "depends_on": x["depends_on"], "ac_targets": x["ac_targets"], "plan_revision": st["plan"]["revision"],
                          "package": pkg["id"]}
    add_history(st, "batch", "package_batch_registered", None, f"{bid}: 변경 패키지 {pkg['id']} 계획 제안의 새 재작업 배치")
    save_state(project, st)
    return True


def package_regression_failure(b: dict | None, batch_id: str, pkg: dict | None) -> bool:
    """활성 변경 패키지의 회귀 검증만 연속 실패해 멈춘 배치인가(재작업·구현 재개가 아님).
    조건(모두): 구현 제출 뒤 최종 검증(step verify)만 한도까지 실패한 failed 배치 · 그 실패한 검증 기록에 이 패키지 표식이 붙음
    (패키지 기준 회귀 검증에서 실패) · 패키지 재작업(rework) 배치가 아님. 계약 회귀(regression) 배치와 엔진이 영향 범위로 회귀한 배치 모두 해당."""
    if not (b and pkg):
        return False
    run = b.get("run") or {}
    fail = run.get("failure") or {}
    v = b.get("verification") or {}
    return (b.get("status") == "failed" and bool(run.get("submitted")) and fail.get("step") == "verify"
            and bool(fail.get("run_id")) and v.get("run_id") == fail.get("run_id")
            and v.get("package") == pkg["id"] and batch_id not in pkg["rework"])


def entry_checks(project: Path, st: dict, batch_id: str, prof: dict, regression_recovery: bool = False) -> tuple[dict, dict, dict]:
    """실행 진입 공통 검사: 계획 승인·계획 파일 해시·입력 기준선·배치 존재·선행 배치·디자인 기준(waiver). (배치 상태, 계획 배치, dinfo)
    regression_recovery: resume --retry-failed --reverify(사용자 결정)로 패키지 회귀 실패를 '검증 필요'로만 되돌릴 때. 이때에 한해
    package_regression_failure()인 배치는 패키지 범위 밖이어도 package_active로 막지 않습니다(코드 재개·범위 확장 아님, 나머지 검사는 그대로)."""
    gate = require_planning(project)
    p = st["plan"]
    if p["status"] != "approved":
        block("plan_not_approved", f"계획이 승인되지 않았습니다(현재: {p['status']}). 승인되지 않은 계획으로는 실행 단계에 들어갈 수 없습니다.")
    cur = plan_hashes(project)
    modified = [] if plan_files_ok(project, p["approved"]["hashes"], cur) else [k for k, v in p["approved"]["hashes"].items() if cur.get(k) != v]
    if modified:
        block("plan_modified", "승인된 계획 파일이 바뀌었습니다.", paths=modified)
    pkg = package_scope(project)
    if pkg and batch_id not in pkg["batches"] and not (regression_recovery and package_regression_failure(st["batches"].get(batch_id), batch_id, pkg)):
        block("package_active", f"변경 패키지 {pkg['id']}가 진행 중입니다. 패키지 범위 밖 배치({batch_id})는 패키지가 끝난 뒤 진행합니다(기획·디자인 기준이 임시 상태).")
    if pkg and pkg["status"] != "executing":
        block("package_not_executing", f"변경 패키지 {pkg['id']}가 {pkg['status']} 상태라 구현을 진행하지 않습니다.")
    dinfo = design_info(project)
    changes = baseline_changes(p["approved"]["inputs"], input_baseline(project, gate, dinfo))
    if changes:
        block("inputs_changed", "계획 승인 이후 입력 문서가 바뀌었습니다. check로 outdated를 기록한 뒤 계획을 갱신하세요.", changed=changes)
    ensure_package_batch(project, st, batch_id)
    b = st["batches"].get(batch_id)
    if not b:
        block("unknown_batch", f"승인된 계획에 {batch_id} 배치가 없습니다.")
    need = DEP_LEVELS[prof["execution"]["dependency_min"]]
    pending = [d for d in b.get("depends_on", []) if st["batches"].get(d, {}).get("status") not in need]
    if not pending:
        up = upstream_problems(project, st, prof, batch_id)  # 직접·간접 선행 배치 모두(재검증 전에는 후속 배치 차단)
        if up:
            block("dependencies_not_ready", f"{batch_id}의 선행 배치 검증이 유효하지 않습니다(재검증 필요): {', '.join(up)}", pending=up)
    if not pending:
        policy_block(project, batch_id, "시작")
    if pending:
        block("dependencies_not_ready", f"{batch_id}의 선행 배치가 아직 끝나지 않았습니다({prof['execution']['dependency_min']} 이상 필요): {', '.join(pending)}",
              pending={d: st["batches"].get(d, {}).get("status") for d in pending})
    _pending_block(dinfo, b, read_plan_batch_safe(project, batch_id), batch_id, "시작·재개", project)
    if b.get("requires_design"):
        if b.get("design_path") == "preview_approved" and dinfo["level"] != "L3":
            block("design_not_ready", "계획은 승인된 프리뷰를 기준으로 했지만 지금은 프리뷰 승인이 유효하지 않습니다.")
        if b.get("design_path") == "preview_waiver":
            w = next((w for w in st["waivers"] if w["id"] == b.get("waiver")), None)
            if not w or not waiver_valid(w, dinfo):
                block("waiver_invalid", f"{batch_id}가 기대는 preview waiver({b.get('waiver')})가 철회됐거나 기준(UX Spec·DD revision)이 바뀌었습니다.")
    plan = read_plan(project)
    pb_ = next((x for x in plan["batches"] if x.get("id") == batch_id), None)
    return b, pb_, dinfo


def read_plan_batch_safe(project: Path, batch_id: str) -> dict | None:
    return _plan_batches(project).get(batch_id)


def _pending_block(dinfo: dict, b: dict, plan_batch: dict | None, batch_id: str, action: str, project: Path | None = None) -> None:
    """진행 중인 디자인 변경 요청(CR)이 이 배치 화면에 영향을 주면 차단합니다. 승인 전 변경은 승인된 디자인이 아닙니다."""
    if b.get("requires_design") and (dinfo.get("changes") or {}).get("chain_ok") is False:
        block("design_amendment_chain_broken", f"/product-design 승인 패치 체인에 문제가 있어 {batch_id}를 {action}할 수 없습니다(유효 디자인 기준을 확정할 수 없음).")
    hits = design_pending_hits(dinfo, dict(plan_batch or {}, id=batch_id), bool(b.get("requires_design")), package_scope(project) if project else None)
    if hits:
        block("design_change_pending", f"{batch_id}의 화면에 영향을 주는 디자인 변경 요청이 진행 중입니다({', '.join(str(h['cr']) for h in hits)}). "
              f"승인 전 변경은 승인된 디자인이 아니므로 {action}할 수 없습니다. 변경 요청이 승인(또는 취소)된 뒤 진행합니다.",
              changes=hits, batch_screens=(plan_batch or {}).get("screens"))


def waiting_policy(b: dict) -> bool:
    """차단 정책 때문에 체크포인트에서 멈춘 배치(사용자 결정 대기). 활성 배치로 세지 않아 관련 없는 독립 배치는 진행할 수 있음."""
    return b["status"] == "paused" and bool((b.get("run") or {}).get("paused_by_policy"))


def cmd_execute_gate(a) -> None:
    project = project_of(a)
    st = require_state(project)
    prof = profile_or_block(project)
    b, _, _ = entry_checks(project, st, a.batch, prof)
    active = [k for k, x in st["batches"].items() if x["status"] in ("in_progress", "paused", "failed") and k != a.batch and not waiting_policy(x)]
    if active:
        block("active_batch_exists", f"끝나지 않은 배치가 있습니다(활성 배치는 하나): {', '.join(active)}")
    emit({"ok": True, "batch": a.batch, "status": b["status"], "approval": b["approval"], "approval_reasons": b.get("approval_reasons"),
          "design_path": b.get("design_path"), "ac_targets": b.get("ac_targets"), "dependency_min": prof["execution"]["dependency_min"]})


def _exclude(prof: dict) -> list[str]:
    return list(prof["paths"].get("exclude") or [])


def _scope_of(pb_: dict) -> tuple[list[str], list[str]]:
    paths = pb_.get("paths") or {}
    return list(paths.get("allow") or []), list(paths.get("shared") or [])


def _require_running(project: Path, st: dict, batch: str, lock_id: str | None) -> tuple[dict, dict]:
    b = st["batches"].get(batch)
    if not b or not b.get("run"):
        block("not_running", f"{batch}는 실행 중이 아닙니다. batch-start 또는 resume을 먼저 실행하세요.")
    if b["status"] != "in_progress":
        block("not_running", f"{batch} 상태가 {b['status']}입니다. resume으로 다시 시작하세요.")
    lock = require_lock(project, batch, lock_id)
    return b, lock


def _guard_now(project: Path, st: dict, b: dict, pb_: dict, prof: dict, since: dict | None = None) -> dict:
    """시작 이후 변경과 마지막 체크포인트 이후 변경을 분류합니다."""
    run = b["run"]
    allow, shared = _scope_of(pb_)
    states = states_now(project, run, _exclude(prof))
    # 실행 중 계약 개정 등으로 바뀐 패키지 상태·계약 파일은 배치 변경이 아님: 충돌 판정·제출 파일 목록·체크포인트에서 모두 제외(CP-003 제약 C)
    owned = package_authorized_paths(project)  # 패키지 상태 파일 + 패키지가 승인 범위로 만든 보호 경로(해시 일치만, 재개와 같은 근거)
    states = {k: v for k, v in states.items() if k not in owned}
    base_cls = classify(project, run, sorted(states), allow, shared)
    cp, prob = load_checkpoint(project, run)
    last = (cp or {}).get("states", {}) if since is None else since
    delta = diff_states(last, states)
    return {"states": states, "since_base": base_cls, "delta": delta, "checkpoint_problem": prob}


def _block_on_hard(g: dict, acted: str) -> None:
    c = g["since_base"]
    if c["protected"]:
        block("protected_path_changed", f"보호 경로(다른 Skill의 상태·승인 문서·프리뷰)가 바뀌어 {acted}하지 않았습니다. 그 변경을 되돌려야 합니다(자동으로 되돌리지 않음).",
              paths=c["protected"])
    if c["base_conflict"]:
        block("base_conflict", f"배치 시작 때 이미 미커밋 상태였던 파일(사용자·다른 세션의 작업)이 바뀌어 {acted}하지 않았습니다. 사용자 확인이 필요합니다.",
              paths=c["base_conflict"], hint="의도한 변경이면 사용자 확인 후 resume --accept-changes --note로 기록하세요. 아니면 사용자가 원래대로 되돌립니다.")


def archived_run(run: dict | None) -> dict | None:
    """보관하는 이전 실행(run_history): 시작 기준선의 미커밋 경로 목록(base.dirty)은 개수·digest로 줄입니다.
    기준선 목록은 진행 중 실행의 변경 판정에만 쓰이고(pb_exec), 보관본을 다시 읽는 곳은 없습니다. 나머지 기록은 그대로 둡니다."""
    if not isinstance(run, dict) or not isinstance((run.get("base") or {}).get("dirty"), dict):
        return run
    from pb_core import digest as _digest
    base = dict(run["base"])
    dirty = base.pop("dirty")
    base["dirty_summary"] = {"count": len(dirty), "digest": _digest(dirty),
                             "generated_excluded": sum(1 for k in dirty if TP.is_generated(k))}
    return dict(run, base=base)


def _findings(g: dict) -> dict:
    c = g["since_base"]
    return {"out_of_scope": c["out_of_scope"], "test_changes": c["test_changes"], "files_changed": len(g["states"])}


def cmd_batch_start(a) -> None:
    project = project_of(a)
    st = require_state(project)
    prof = profile_or_block(project)
    b, pb_, _ = entry_checks(project, st, a.batch, prof)
    if b["status"] in ("in_progress", "paused", "failed"):
        block("already_started", f"{a.batch}는 이미 시작됐습니다({b['status']}). resume으로 이어서 합니다(작업 중복 방지).")
    pkg0 = package_scope(project)
    if b["status"] in ("verified", "approved", "stale", "verify_failed") and pkg0 and pkg0["status"] == "executing" and a.batch in pkg0["rework"]:
        # 변경 패키지 계약의 재작업 배치: 새 실행으로 시작(기준 = 패키지가 바꾼 기획·디자인이 반영된 현재 작업 트리).
        # 이전 실행·검증·승인 기록은 보존하고(run_history), 최종 승인은 패키지 finalize가 다시 기록합니다.
        b.setdefault("run_history", []).append({"archived_at": now(), "package": pkg0["id"], "status": b["status"], "run": archived_run(b.get("run")),
                                                "verification": b.get("verification")})
        b["status"] = "planned"
    elif b["status"] != "planned":
        block("not_startable", f"{a.batch} 상태가 {b['status']}입니다. planned 배치만 시작할 수 있습니다.")
    active = [k for k, x in st["batches"].items() if x["status"] in ("in_progress", "paused", "failed") and not waiting_policy(x)]
    if active:
        block("active_batch_exists", f"끝나지 않은 배치가 있습니다(저장소당 활성 배치 1개): {', '.join(active)}. resume으로 마무리하세요.")
    allow, shared = _scope_of(pb_)
    if not allow:
        block("batch_paths_missing", f"{a.batch}에 수정 가능 경로(paths.allow)가 없습니다. reopen plan으로 계획에 추가하고 다시 승인받으세요.")
    if UR.ui_required(prof, pb_):
        probs = _ui_plan_problems(project, st, prof, a.batch)
        if probs:
            block("ui_plan_required", f"{a.batch}는 UI 배치입니다. 구현 전에 UI Brief와 검증된 UI Plan이 필요합니다(reference/ui.md §4).", problems=probs)
    pkg = package_scope(project)
    risk_by_contract = None
    if b.get("approval") == "user" and pkg and a.batch in pkg["batches"]:
        # 위험은 자유 문자열이 아니라 정규화된 위험 태그로 비교합니다(P3). 계획·프로필 지정 같은 '승인 방식' 사유는 위험이 아니며,
        # 사용자가 승인한 계약이 이 배치를 재작업 대상으로 적은 것이 시작 확인을 대신합니다(최종 승인은 패키지 최종 통합 승인).
        need = list(b.get("approval_reasons") or [])
        req = required_risk_tags(need)
        allowed = risk_tags(pkg["risky_ops"])
        outside = sorted(req - allowed)
        if outside:
            block("risk_outside_contract", f"{a.batch}의 위험 태그({', '.join(outside)})가 변경 패키지 {pkg['id']} 계약의 허용 위험 작업에 없습니다. 계약 개정·승인이 필요합니다.",
                  reasons=need, missing_tags=outside, allowed_tags=sorted(allowed))
        risk_by_contract = {"kind": "risk", "by": "package_contract", "package": pkg["id"], "reasons": need, "risk_tags": sorted(req),
                            "covered_by": {"risk_tags": sorted(req), "other_reasons": [r for r in need if not str(r).strip().lower().startswith("risk:")],
                                           "basis": "승인된 변경 계약(재작업 배치·허용 위험 태그)"}, "at": now()}
    elif b.get("approval") == "user" and not (a.confirm_risk and (a.note or "").strip()):
        block("risk_confirmation_required", f"{a.batch}는 사용자 확인이 필요한 배치입니다. 시작 전에 범위와 위험을 설명하고 명시적 확인을 받으세요.",
              reasons=b.get("approval_reasons"), hint="확인을 받으면 batch-start --confirm-risk --note '<사용자 확인 문장>'")
    if read_lock(project) is not None:
        block("lock_held", "다른 실행의 잠금이 있습니다. 덮어쓰지 않았습니다.", lock=read_lock(project))
    head = head_sha(project)
    exclude = _exclude(prof)
    run = {"batch": a.batch, "started_at": now(), "owner": a.owner or "", "plan_revision": st["plan"]["revision"],
           "base": {"head": head, "branch": (git_lines(project, "branch", "--show-current") or [""])[0],
                    "dirty": changed_vs(project, head, exclude)},
           "tasks": {t["id"]: {"status": "pending", "files": [], "at": None, "note": ""} for t in task_order(pb_)},
           "attempts": {}, "failure": None, "confirmations": [], "findings": {}, "checkpoint": None, "submitted": None}
    if risk_by_contract:
        run["confirmations"].append(risk_by_contract)
    elif b.get("approval") == "user":
        run["confirmations"].append({"kind": "risk", "note": a.note.strip(), "at": now(), "reasons": b.get("approval_reasons")})
    overlap = sorted(x for x in run["base"]["dirty"] if in_patterns(x, allow) or in_patterns(x, shared))
    pre_dirty = (pkg or {}).get("base_dirty") or {}
    if overlap and pkg and a.batch in pkg["batches"]:
        # 변경 패키지가 구분할 수 있는 미커밋 파일은 별도 확인 없이 기준으로 받아들임(P4):
        # (1) 패키지 시작 때 기록·보관한 사용자 작업과 같은 파일·같은 내용
        # (2) 패키지 시작 이후 이 패키지의 재작업 배치·디자인·기획 단계가 계약 범위 안에서 바꾼 파일(다른 재작업 배치가 바꾼 공용 파일 등)
        #     — 패키지 시작 이후 바뀌었고 계약 범위(scope_violations 기준) 안이며 지금 내용이 기록된 배치 제출 내용 또는 패키지 제안과 같을 때
        mine = package_owned_dirty(project, st, pkg, run["base"]["dirty"])
        acc = [x for x in overlap if (x in pre_dirty and run["base"]["dirty"].get(x) == pre_dirty[x]) or x in mine]
        if acc:
            run["base"]["dirty_in_scope_accepted"] = acc
            run["confirmations"].append({"kind": "dirty_in_scope", "by": "package_contract", "package": pkg["id"], "paths": acc,
                                         "package_made": sorted(x for x in acc if x in mine), "at": now()})
            overlap = [x for x in overlap if x not in acc]
    if overlap:
        if not (a.allow_dirty_in_scope and (a.note or "").strip()):
            block("uncommitted_in_scope", f"배치 수정 범위 안에 커밋되지 않은 파일이 {len(overlap)}개 있습니다. 이 파일들을 고치면 사용자·다른 세션의 작업과 구분할 수 없습니다.",
                  paths=overlap[:50], hint="먼저 커밋하는 것을 권장합니다. 사용자가 이 파일들을 배치 작업 대상으로 확인하면 batch-start --allow-dirty-in-scope --note '<사용자 확인 문장>'")
        run["base"]["dirty_in_scope_accepted"] = sorted(set(run["base"].get("dirty_in_scope_accepted") or []) | set(overlap))
        run["confirmations"].append({"kind": "dirty_in_scope", "note": a.note.strip(), "at": now(), "count": len(overlap)})
    lock = acquire_lock(project, a.batch, a.owner or "")
    try:
        ensure_gitignore(project)
        save_base_tests(project, run)
        write_checkpoint(project, run, run["tasks"], {}, "시작")
        b["status"] = "in_progress"
        b["run"] = run
        add_history(st, "batch", "started", st["plan"]["revision"], f"{a.batch} (잠금 {lock['lock_id']}, base {head[:7]}, 미커밋 {len(run['base']['dirty'])}개)")
        save_state(project, st)
    except Exception:
        release_lock(project, lock["lock_id"])
        raise
    branch = run["base"]["branch"]
    out = {"ok": True, "status": "in_progress", "batch": a.batch, "lock_id": lock["lock_id"], "base_head": head[:7],
           "preserved_uncommitted": sorted(run["base"]["dirty"]), "allowed_paths": {"allow": allow, "shared": shared},
           "tasks": [{"id": t["id"], "layer": t.get("layer"), "title": t.get("title"), "refs": t.get("refs", []), "depends_on": t.get("depends_on", [])} for t in task_order(pb_)],
           "next_task": next_task(run["tasks"], task_order(pb_)), "components": pb_.get("components"), "acs": pb_.get("acs"),
           "note": "구현 완료는 검증·승인 완료가 아닙니다(M2.3·M2.4). git add/commit/push는 하지 않습니다."}
    if branch in ("main", "master", "develop", ""):
        out["branch_recommendation"] = f"현재 브랜치({branch or '분리된 HEAD'})에서 작업합니다. 배치별 브랜치를 권장합니다(예: git switch -c build/{a.batch.lower()}) — 자동으로 만들지 않습니다."
    emit(out)


def _complete_step(project: Path, st: dict, b: dict, pb_: dict, prof: dict, lock: dict, note: str, task: str | None) -> dict:
    run = b["run"]
    g = _guard_now(project, st, b, pb_, prof)
    if g["checkpoint_problem"]:
        block("checkpoint_corrupt", f"체크포인트를 믿을 수 없습니다({g['checkpoint_problem']}). 진행을 기록하지 않았습니다. resume --restore-checkpoint로 복구하세요.")
    _block_on_hard(g, "기록")
    if task:
        run["tasks"][task].update(status="done", files=g["delta"], at=now(), note=note)
    run["findings"] = _findings(g)
    write_checkpoint(project, run, run["tasks"], g["states"], note or (f"{task} 완료" if task else "체크포인트"))
    items = L.blocking_for(L.load(project), b["run"]["batch"], _plan_batches(project))
    if items:  # 실행 중에 새 차단 정책이 생기면, 방금 남긴 체크포인트에서 안전하게 멈춤
        b["status"] = "paused"
        run["paused_by_policy"] = [i["id"] for i in items]
        release_lock(project, lock["lock_id"])
        add_history(st, "batch", "paused_by_policy", None, f"{run['batch']}: {', '.join(run['paused_by_policy'])}")
        g["paused_by_policy"] = run["paused_by_policy"]
        return g
    heartbeat(project, lock)
    return g


def cmd_task_done(a) -> None:
    project = project_of(a)
    st = require_state(project)
    prof = profile_or_block(project)
    b, lock = _require_running(project, st, a.batch, a.lock)
    pb_ = next(x for x in read_plan(project)["batches"] if x.get("id") == a.batch)
    run = b["run"]
    t = run["tasks"].get(a.task)
    if t is None:
        block("unknown_task", f"{a.batch}에 {a.task} 작업이 없습니다.")
    if t["status"] == "done":
        emit({"ok": True, "status": "already_done", "task": a.task, "next_task": next_task(run["tasks"], task_order(pb_)),
              "note": "이미 완료로 기록된 작업입니다(다시 하지 않음)."})
    deps = [d for d in next(x for x in task_order(pb_) if x["id"] == a.task).get("depends_on") or [] if d in run["tasks"] and run["tasks"][d]["status"] != "done"]
    if deps:
        block("task_deps_pending", f"{a.task}의 선행 작업이 끝나지 않았습니다: {', '.join(deps)}")
    g = _complete_step(project, st, b, pb_, prof, lock, a.note or "", a.task)
    add_history(st, "batch", "task_done", None, f"{a.batch}/{a.task}: 파일 {len(g['delta'])}개")
    save_state(project, st)
    f = run["findings"]
    if g.get("paused_by_policy"):
        emit({"ok": True, "task": a.task, "status": "paused", "paused_by_policy": g["paused_by_policy"],
              "message": "작업은 기록했고, 이 배치에 영향을 주는 차단 정책이 생겨 체크포인트에서 멈췄습니다(잠금 해제). 사용자 결정(decide) 후 resume합니다."})
    emit({"ok": True, "task": a.task, "files": g["delta"], "out_of_scope": f["out_of_scope"],
          "test_changes_need_confirmation": [x for x in f["test_changes"] if x["needs_confirmation"]],
          "done": sum(1 for x in run["tasks"].values() if x["status"] == "done"), "total": len(run["tasks"]),
          "next_task": next_task(run["tasks"], task_order(pb_))})


def cmd_checkpoint(a) -> None:
    project = project_of(a)
    st = require_state(project)
    prof = profile_or_block(project)
    b, lock = _require_running(project, st, a.batch, a.lock)
    pb_ = next(x for x in read_plan(project)["batches"] if x.get("id") == a.batch)
    g = _complete_step(project, st, b, pb_, prof, lock, a.note or "", None)
    save_state(project, st)
    emit({"ok": True, "checkpoint": b["run"]["checkpoint"], "files_since_previous": g["delta"], "findings": b["run"]["findings"]}
         | ({"status": "paused", "paused_by_policy": g["paused_by_policy"]} if g.get("paused_by_policy") else {}))


def cmd_check_run(a) -> None:
    """프로필의 검증 단계를 실행해 재시도 횟수만 셉니다(같은 단계 연속 실패 max_retries회면 중단). 검증 증거(M2.3)로 쓰지 않습니다."""
    project = project_of(a)
    st = require_state(project)
    prof = profile_or_block(project)
    b, lock = _require_running(project, st, a.batch, a.lock)
    cur = plan_hashes(project)
    if any(cur.get(k) != v for k, v in st["plan"]["approved"]["hashes"].items()):
        block("plan_modified", "승인된 계획·프로필이 바뀌었습니다. 승인된 프로필의 명령만 실행합니다.")
    step = next((s for s in prof["verify"]["steps"] if s.get("name") == a.step), None)
    if not step:
        block("unknown_step", f"프로필 verify.steps에 {a.step}이 없습니다(임의 명령은 실행하지 않음).")
    avail = {x.strip() for x in (a.available or "").split(",") if x.strip()}
    missing = [r for r in step.get("requires", []) if r not in avail]
    run = b["run"]
    if missing:
        emit({"ok": True, "status": "not_run", "step": a.step, "missing_environment": missing,
              "note": "필요한 환경이 없어 실행하지 않았습니다(통과로 세지 않음, 재시도 횟수에도 넣지 않음)."})
    rec = run["attempts"].setdefault(a.step, {"consecutive_failures": 0, "total": 0, "last": None})
    n = rec["total"] + 1
    log_rel = f"{EVIDENCE_REL}/{a.batch}/attempts/{a.step}-{n:02d}.log"
    timeout = int(step.get("timeout") or prof["execution"]["step_timeout_seconds"])
    rep_dir = project / EVIDENCE_REL / a.batch / "attempts" / f"{a.step}-{n:02d}-reports"
    rep_dir.mkdir(parents=True, exist_ok=True)  # 리포트를 쓰는 단계가 저장소에 파일을 남기지 않도록(Git 제외 경로)
    env = dict(__import__("os").environ, PB_REPORT_DIR=str(rep_dir), PB_RUN_ID=f"attempt-{a.step}-{n:02d}", PB_BATCH=a.batch)
    try:
        p = subprocess.run(step["run"], shell=True, cwd=project / step.get("cwd", "."), capture_output=True, text=True, timeout=timeout, env=env)
        code, text = p.returncode, (p.stdout + p.stderr)
    except subprocess.TimeoutExpired as e:
        code, text = 124, f"timeout {timeout}s\n{(e.stdout or '')}{(e.stderr or '')}"
    write_owned(project, log_rel, text if isinstance(text, str) else str(text))
    tail = "\n".join(str(text).splitlines()[-40:])
    rec["total"] = n
    rec["last"] = {"at": now(), "exit": code, "log": log_rel, "task": a.task}
    out = {"ok": True, "step": a.step, "exit": code, "log": log_rel, "tail": tail,
           "note": "재시도 계산용 실행입니다. 검증 완료 기록이 아닙니다(M2.3)."}
    if code == 0:
        rec["consecutive_failures"] = 0
        out["status"] = "passed"
    else:
        rec["consecutive_failures"] += 1
        limit = prof["execution"]["max_retries"]
        out.update(status="failed", consecutive_failures=rec["consecutive_failures"], limit=limit)
        if rec["consecutive_failures"] >= limit:
            g = _guard_now(project, st, b, read_plan_batch(project, a.batch), prof)
            run["failure"] = {"at": now(), "step": a.step, "task": a.task, "attempts": rec["consecutive_failures"], "exit": code,
                              "log": log_rel, "tail": tail[-2000:], "reason": a.reason or "같은 검증 단계 연속 실패 한도 초과"}
            write_checkpoint(project, run, run["tasks"], g["states"], f"실패 한도 초과: {a.step}")
            b["status"] = "failed"
            release_lock(project, lock["lock_id"])
            add_history(st, "batch", "failed", None, f"{a.batch}: {a.step} 연속 {rec['consecutive_failures']}회 실패")
            save_state(project, st)
            emit(out | {"ok": False, "error": "retry_limit_exceeded", "status": "failed",
                        "message": f"{a.step}이 연속 {rec['consecutive_failures']}회 실패해 배치를 멈췄습니다. 원인과 마지막 상태를 기록했습니다. 더 고치지 말고 사용자에게 보고하세요.",
                        "next": "사용자 결정 후 resume --retry-failed --note '<사용자 결정>'"}, 2)
    heartbeat(project, lock)
    save_state(project, st)
    emit(out)


def read_plan_batch(project: Path, batch: str) -> dict:
    return next(x for x in read_plan(project)["batches"] if x.get("id") == batch)


def cmd_batch_submit(a) -> None:
    project = project_of(a)
    st = require_state(project)
    prof = profile_or_block(project)
    b, lock = _require_running(project, st, a.batch, a.lock)
    pb_ = read_plan_batch(project, a.batch)
    run = b["run"]
    pend = [k for k, v in run["tasks"].items() if v["status"] != "done"]
    if pend:
        block("tasks_pending", f"끝나지 않은 작업이 있습니다: {', '.join(pend)}")
    g = _guard_now(project, st, b, pb_, prof)
    if g["checkpoint_problem"]:
        block("checkpoint_corrupt", f"체크포인트를 믿을 수 없습니다({g['checkpoint_problem']}). resume --restore-checkpoint로 복구하세요.")
    _block_on_hard(g, "제출")
    tests = [x for x in g["since_base"]["test_changes"] if x["needs_confirmation"]]
    pkg = package_scope(project)
    if tests and pkg and a.batch in pkg["batches"]:
        covered, outside = contract_test_changes(pkg, tests, project, run)
        if outside:
            block("test_changes_outside_contract", f"변경 패키지 {pkg['id']} 계약에 없는 테스트 삭제·약화·수정입니다. 계약을 개정해 사용자 승인을 받은 뒤 진행합니다(약화·무력화는 계속 차단).",
                  outside=outside, covered=[x["path"] for x in covered])
        run["confirmations"].append({"kind": "test_changes", "by": "package_contract", "package": pkg["id"], "contract_approval_digest": pkg["approval_digest"],
                                     "at": now(), "paths": [x["path"] for x in covered]})
        tests = []
    if tests and not (a.confirm_test_changes and (a.note or "").strip()):
        block("test_changes_need_confirmation", "기존 테스트가 삭제·약화·수정되었습니다. 사용자 확인 없이 제출하지 않습니다.", test_changes=tests,
              hint="변경 이유를 사용자에게 설명하고 확인을 받으면 batch-submit --confirm-test-changes --note '<사용자 확인 문장>'")
    if tests:
        run["confirmations"].append({"kind": "test_changes", "note": a.note.strip(), "at": now(), "paths": [x["path"] for x in tests]})
    run["findings"] = _findings(g)
    write_checkpoint(project, run, run["tasks"], g["states"], "구현 완료 제출")
    run["submitted"] = {"at": now(), "files": g["states"], "out_of_scope": g["since_base"]["out_of_scope"], "test_changes": g["since_base"]["test_changes"],
                        "meaning": "구현 완료(implemented). 검증 완료·승인 완료가 아닙니다."}
    b["status"] = "implemented"
    release_lock(project, lock["lock_id"])
    add_history(st, "batch", "implemented", None, f"{a.batch}: 파일 {len(g['states'])}개, 범위 밖 {len(g['since_base']['out_of_scope'])}개")
    save_state(project, st)
    need = DEP_LEVELS[prof["execution"]["dependency_min"]]
    ready = [k for k, x in st["batches"].items() if x["status"] == "planned" and all(st["batches"].get(d, {}).get("status") in need for d in x.get("depends_on", []))]
    emit({"ok": True, "status": "implemented", "batch": a.batch, "files_changed": len(g["states"]), "out_of_scope": g["since_base"]["out_of_scope"],
          "next_batches": [{"batch": k, "needs_user_confirmation": st["batches"][k]["approval"] == "user", "reasons": st["batches"][k].get("approval_reasons")} for k in ready],
          "next": f"verify --batch {a.batch}로 AC 검증(선행 조건이 verified면 검증 뒤에 의존 배치를 시작할 수 있음)",
          "note": "구현 완료로만 기록했습니다(검증·승인 아님). 커밋은 사용자가 합니다."})


def cmd_pause(a) -> None:
    project = project_of(a)
    st = require_state(project)
    prof = profile_or_block(project)
    b, lock = _require_running(project, st, a.batch, a.lock)
    pb_ = read_plan_batch(project, a.batch)
    g = _guard_now(project, st, b, pb_, prof)
    b["run"]["findings"] = _findings(g)
    write_checkpoint(project, b["run"], b["run"]["tasks"], g["states"], a.note or "일시 중지")
    b["status"] = "paused"
    release_lock(project, lock["lock_id"])
    add_history(st, "batch", "paused", None, f"{a.batch}: {a.note or ''}")
    save_state(project, st)
    emit({"ok": True, "status": "paused", "batch": a.batch, "protected_changed": g["since_base"]["protected"],
          "next_task": next_task(b["run"]["tasks"], task_order(pb_)), "next": "/product-build resume"})


def cmd_resume(a) -> None:
    project = project_of(a)
    st = require_state(project)
    prof = profile_or_block(project)
    cands = [k for k, x in st["batches"].items() if x["status"] in ("in_progress", "paused", "failed")]
    if a.batch and not cands and st["batches"].get(a.batch, {}).get("status") in ("verify_failed", "stale"):
        cands = [a.batch]  # 검증 실패·재검증 필요 배치를 고치러 다시 엶(배치를 지정할 때만)
    if a.batch and not cands and st["batches"].get(a.batch, {}).get("status") in ("verified", "approved") and any(
            f["route"] == "code_fix" and f["status"] == "open" for f in st["batches"][a.batch].get("ui_feedback") or []):
        cands = [a.batch]  # M3.5: UI 검토의 코드 수정 요청(code_fix)을 반영하러 다시 엶
    if a.batch:
        cands = [k for k in cands if k == a.batch]
    if not cands:
        block("nothing_to_resume", "이어서 할 배치가 없습니다(in_progress·paused·failed 없음). 다음 배치는 batch-start로 시작합니다.")
    bid = cands[0]
    b = st["batches"][bid]
    run = b["run"]
    pb_ = read_plan_batch(project, bid)
    note = (a.note or "").strip()
    # 패키지 회귀 실패 복구: 사용자 결정(--retry-failed --reverify --note)이 있고 활성 패키지의 회귀 검증에서만 실패한 배치일 때에 한해
    # 패키지 범위 밖이어도 아래 0)의 '검증 필요로 되돌리기'만 허용합니다(코드 재개·재작업·범위 확장은 기존처럼 package_active).
    pkg_r = package_scope(project)
    regression_recovery = bool(getattr(a, "reverify", False) and a.retry_failed and note and pkg_r and bid not in pkg_r["batches"]
                               and package_regression_failure(b, bid, pkg_r))
    entry_checks(project, st, bid, prof, regression_recovery=regression_recovery)  # 계획·입력 기준선이 그대로인지(바뀌었으면 재개하지 않음), 차단 정책 포함
    if regression_recovery:
        lk = read_lock(project)  # 다른 배치가 실행 중이면 그 배치의 잠금을 존중(복구도 하지 않음)
        if isinstance(lk, dict) and lk.get("batch") != bid and st["batches"].get(lk.get("batch"), {}).get("status") == "in_progress":
            block("active_batch_exists", f"다른 배치({lk.get('batch')})가 실행 중입니다. 그 배치를 끝내거나 멈춘 뒤 복구하세요(동시 실행은 한 배치).", lock=lk)
    # 0) 구현을 제출한 뒤 '최종 검증'만 연속 실패해 failed가 된 배치(예: 회귀 재검증): 코드 작업을 다시 열지 않을 때는
    #    사용자 결정(--retry-failed --reverify --note)으로 '검증 필요(verify_failed)'로만 되돌립니다. --reverify가 없으면 기존처럼 구현을 다시 엽니다. 실패 횟수 한도 정책은 그대로이고,
    #    실패 기록은 failure_history에 보존하며, verified·approved로는 절대 바꾸지 않습니다(다시 verify 필수).
    #    마지막 체크포인트 이후 보호 경로 변경 중 진행 중인 변경 패키지가 승인 범위로 만든 것(기획·계획 제안 해시, 제출된 패키지 디자인 변경의
    #    결과 해시, 소유 Skill CLI가 쓰는 상태 파일)만 구분해 허용하고, 그 밖의 보호 경로 변경은 기존처럼 차단합니다.
    fail = run.get("failure") or {}
    if getattr(a, "reverify", False) and not (b["status"] == "failed" and run.get("submitted") and fail.get("step") == "verify"):
        block("reverify_not_applicable", "--reverify는 구현을 제출한 뒤 최종 검증만 연속 실패해 멈춘(failed) 배치에만 씁니다.")
    if getattr(a, "reverify", False):
        if not (a.retry_failed and note):
            block("failed_needs_decision", "재시도 한도를 넘어 멈춘 배치입니다. 사용자 결정 없이 다시 시도하지 않습니다.", failure=fail,
                  hint="사용자가 원인과 방향을 정하면 resume --retry-failed --note '<사용자 결정>'")
        cp, prob = load_checkpoint(project, run)
        if prob:
            block("checkpoint_corrupt", f"체크포인트를 믿을 수 없습니다({prob}). 자동으로 고치지 않았습니다.")
        delta = diff_states(cp.get("states", {}), states_now(project, run, _exclude(prof)))
        protected = classify(project, run, delta, *_scope_of(pb_))["protected"]
        allowed = package_authorized_paths(project)
        unauthorized = [p for p in protected if p not in allowed]
        # 오래된 체크포인트(구현 제출 시점) 이후의 보호 경로 변경에는 이 배치와 무관한 승인 작업도 섞입니다.
        # 실패한 마지막 검증 기록의 배치 범위 트리(코드·테스트)가 지금과 같고(배치 코드 불변) 그 변경이 소유 Skill의
        # 공식 승인 기록과 일치하면 차단 대신 기록만 합니다(상태는 '검증 필요'로만 바뀌고 다시 전체 검증 필수).
        # 승인 근거가 없는 보호 경로 변경(승인 없는 문서 수정·탐색 메모 등)은 커밋 여부·범위와 관계없이 기존처럼 차단합니다.
        v_last = b.get("verification") or {}
        scope_same = bool(v_last.get("scope_tree")) and v_last.get("run_id") == fail.get("run_id") and \
            SC.scope_key(project, prof, pb_, b) == v_last["scope_tree"]
        official = officially_approved_paths(project, unauthorized) if scope_same else set()
        if any(p not in official for p in unauthorized):
            block("protected_path_changed", "마지막 체크포인트 이후 보호 경로가 승인된 변경 패키지 범위 밖에서 바뀌었습니다. 되돌린 뒤 재개하세요.",
                  paths=[p for p in unauthorized if p not in official])
        run.setdefault("failure_history", []).append(fail)
        run["attempts"].setdefault("verify", {"consecutive_failures": 0, "total": 0, "last": None})["consecutive_failures"] = 0
        run["confirmations"].append({"kind": "retry_failed_verify", "note": note, "at": now(), "failure": fail,
                                     "package_authorized_protected": sorted(p for p in protected if p in allowed),
                                     **({"protected_since_checkpoint_scope_unchanged": sorted(unauthorized)} if unauthorized else {}),
                                     **({"package_regression_recovery": True} if regression_recovery else {}),
                                     "package": (package_scope(project) or {}).get("id")})
        run["failure"] = None
        b["status"] = "verify_failed"
        add_history(st, "batch", "retry_verify", None, f"{bid}: 제출 이후 검증 실패 → 검증 필요로 복구(코드 재개 없음)"
                    + (f"(패키지 {pkg_r['id']} 회귀 실패 복구)" if regression_recovery else "") + f" — {note[:120]}")
        save_state(project, st)
        emit({"ok": True, "status": "verify_failed", "batch": bid, "next": f"verify --batch {bid}(필수 검증 다시 실행)"})
    # 1) 잠금
    lock = read_lock(project)
    takeover = None
    if isinstance(lock, dict) and lock.get("batch") != bid and st["batches"].get(lock.get("batch"), {}).get("status") == "in_progress":
        block("active_batch_exists", f"다른 배치({lock.get('batch')})가 실행 중입니다. 그 배치를 끝내거나 멈춘 뒤 재개하세요(동시 실행은 한 배치).", lock=lock)
    if lock is not None:
        if True:  # 남은 잠금은 상태와 관계없이 넘겨받기 절차로만 처리(자동 삭제 없음)
            age = lock_age_minutes(lock) if isinstance(lock, dict) else float("inf")
            info = lock if isinstance(lock, dict) else {"corrupt": True}
            if not a.take_over:
                block("lock_active" if age < prof["execution"]["lock_ttl_minutes"] else "lock_stale",
                      "잠금이 남아 있습니다. 다른 세션이 실행 중일 수 있어 자동으로 지우지 않았습니다.", lock=info, age_minutes=round(age, 1),
                      ttl_minutes=prof["execution"]["lock_ttl_minutes"],
                      hint="다른 세션이 없음을 확인하면 resume --take-over. 갱신이 최근(TTL 이내)이면 사용자 확인 문장(--note)도 필요합니다.")
            if age < prof["execution"]["lock_ttl_minutes"] and not note:
                block("lock_active_confirmation_required", "최근에 갱신된 잠금입니다. 다른 세션이 실행 중이 아님을 사용자가 확인해야 넘겨받을 수 있습니다.", lock=info)
            takeover = {"from": info, "age_minutes": round(age, 1), "note": note, "at": now()}
            # 잠금은 아래 검사(체크포인트·외부 변경)를 모두 통과한 뒤에만 넘겨받습니다(검사에서 멈추면 잠금은 그대로)
    # 2) 체크포인트
    cp, prob = load_checkpoint(project, run)
    if prob:
        if a.restore_checkpoint == "prev":
            cp, p2 = load_checkpoint(project, run, "prev")
            if p2:
                block("checkpoint_unrecoverable", f"이전 체크포인트도 쓸 수 없습니다({p2}). --restore-checkpoint rebuild로 복구하세요.")
        elif a.restore_checkpoint == "rebuild":
            if not note:
                block("confirmation_required", "체크포인트 재구성은 시작 이후 모든 변경을 배치 작업으로 받아들입니다. 사용자 확인 문장(--note)이 필요합니다.")
            cp = {"states": states_now(project, run, _exclude(prof)), "tasks": {k: v["status"] for k, v in run["tasks"].items()}}
            run["confirmations"].append({"kind": "checkpoint_rebuild", "note": note, "at": now(), "problem": prob})
        else:
            _, p2 = load_checkpoint(project, run, "prev")
            block("checkpoint_corrupt", f"체크포인트를 믿을 수 없습니다({prob}). 자동으로 고치지 않았습니다.",
                  options=(["--restore-checkpoint prev(직전 체크포인트, 그 이후 변경은 외부 변경으로 보고)"] if not p2 else [])
                  + ["--restore-checkpoint rebuild --note '<사용자 확인>'(현재 파일을 기준으로 다시 만듦)"])
        # 작업 상태는 build.json이 기준. 체크포인트와 다르면 보고
        mism = {k: (v, run["tasks"].get(k, {}).get("status")) for k, v in (cp.get("tasks") or {}).items() if run["tasks"].get(k, {}).get("status") != v}
        if mism and a.restore_checkpoint == "prev":
            run.setdefault("notes", []).append(f"이전 체크포인트와 작업 상태 차이(상태 파일 기준 유지): {mism}")
    # 3) 실패 배치
    if b["status"] == "failed":
        if not (a.retry_failed and note):
            block("failed_needs_decision", "재시도 한도를 넘어 멈춘 배치입니다. 사용자 결정 없이 다시 시도하지 않습니다.", failure=run.get("failure"),
                  hint="사용자가 원인과 방향을 정하면 resume --retry-failed --note '<사용자 결정>'")
        step = (run.get("failure") or {}).get("step")
        if step and step in run["attempts"]:
            run["attempts"][step]["consecutive_failures"] = 0
        run["confirmations"].append({"kind": "retry_failed", "note": note, "at": now(), "failure": run.get("failure")})
        run["failure"] = None
    # 4) 마지막 체크포인트 이후 변경(외부 변경) 확인
    states = states_now(project, run, _exclude(prof))
    # 진행 중 변경 패키지가 승인 범위로 만든 보호 경로(기획·계획 제안 해시, 제출된 패키지 디자인 변경 결과 해시, 패키지 상태 파일)는
    # 배치 변경이 아님: --reverify·_guard_now와 같은 근거로 제외하고 허용 경로·근거 패키지를 기록합니다. 커밋 여부는 근거가 아닙니다.
    authorized = package_authorized_paths(project)
    auth_seen = sorted(p for p in diff_states(cp.get("states", {}), states) if p in authorized)
    states = {k: v for k, v in states.items() if k not in authorized}
    delta = diff_states({k: v for k, v in cp.get("states", {}).items() if k not in authorized}, states)
    cls = classify(project, run, delta, *_scope_of(pb_))
    if auth_seen:
        run["confirmations"].append({"kind": "package_authorized_protected", "at": now(), "paths": auth_seen,
                                     "package": (package_scope(project) or {}).get("id")})
    if cls["protected"]:
        block("protected_path_changed", "마지막 체크포인트 이후 보호 경로가 바뀌었습니다. 되돌린 뒤 재개하세요(받아들일 수 없음).", paths=cls["protected"])
    if delta and a.restore_checkpoint != "rebuild":
        if not (a.accept_changes and note):
            block("external_changes", "마지막 체크포인트 이후 파일이 바뀌었습니다(다른 세션·사용자·중단 직전 작업). 덮어쓰지 않았습니다.",
                  changed=delta, classification={k: v for k, v in cls.items() if v},
                  hint="내용을 확인해 이 배치 작업으로 받아들이려면 사용자 확인 후 resume --accept-changes --note '<확인 문장>'. 아니면 사용자가 정리합니다.")
        run["confirmations"].append({"kind": "accepted_changes", "note": note, "at": now(), "paths": delta})
    # 5) 잠금 다시 잡기·재개
    if takeover:
        cur = read_lock(project)
        if cur != takeover["from"] and not (isinstance(cur, dict) and isinstance(takeover["from"], dict) and cur.get("lock_id") == takeover["from"].get("lock_id")):
            block("lock_changed", "확인하는 동안 잠금이 바뀌었습니다(다른 세션이 움직이는 중). 넘겨받지 않았습니다.", lock=cur)
        (project / LOCK_REL).unlink()
    new_lock = acquire_lock(project, bid, a.owner or "")
    try:
        if takeover:
            run.setdefault("takeovers", []).append(takeover)
        b["status"] = "in_progress"
        if run.get("paused_by_policy"):
            run.setdefault("policy_pauses", []).append({"items": run.pop("paused_by_policy"), "resumed_at": now()})
        write_checkpoint(project, run, run["tasks"], states, "재개")
        add_history(st, "batch", "resumed", None, f"{bid}" + (" (잠금 넘겨받음)" if takeover else ""))
        save_state(project, st)
    except Exception:
        release_lock(project, new_lock["lock_id"])
        raise
    emit({"ok": True, "status": "in_progress", "batch": bid, "lock_id": new_lock["lock_id"],
          "done": [k for k, v in run["tasks"].items() if v["status"] == "done"],
          "next_task": next_task(run["tasks"], task_order(pb_)), "took_over": bool(takeover),
          "allowed_paths": dict(zip(("allow", "shared"), _scope_of(pb_)))})


def cmd_guard(a) -> None:
    project = project_of(a)
    if a.batch:
        st = require_state(project)
        prof = profile_or_block(project)
        b = st["batches"].get(a.batch)
        if not b or not b.get("run"):
            block("not_running", f"{a.batch}는 시작된 적이 없습니다.")
        g = _guard_now(project, st, b, read_plan_batch(project, a.batch), prof)
        c = g["since_base"]
        ok = not c["protected"] and not c["base_conflict"]
        emit({"ok": ok, "batch": a.batch, "since_base": c, "since_checkpoint": g["delta"], "checkpoint_problem": g["checkpoint_problem"],
              **({} if ok else {"error": "guard_violation"})}, 0 if ok else 2)
    paths = list(a.path or [])
    if a.base:
        paths += git_lines(project, "diff", "--name-only", a.base)
        paths += git_lines(project, "ls-files", "--others", "--exclude-standard")
    violations = sorted({x for x in paths if is_protected(x)})
    out = {"ok": not violations, "checked": len(set(paths)), "protected_changed": violations}
    if violations:
        out.update(error="protected_path_changed", message="다른 Skill 소유의 상태·승인 문서·프리뷰가 바뀌었습니다. 구현 배치에서 이 경로를 바꾸면 안 됩니다.")
    emit(out, 0 if out["ok"] else 2)


DONE_STATES = ("verified", "approved")


def targets_for(project: Path, st: dict, prof: dict, b: dict, bid: str, pkg: dict | None) -> dict:
    """검증 목표. 변경 패키지 배치는 패키지 계획 제안에서 계획 승인과 같은 규칙으로 목표를 다시 계산하고(새 AC의 위험 목표 포함),
    사용자 승인된 목표 변경(target_overrides)을 그 위에 적용합니다. 패키지가 아니면 기존 값(effective_targets)."""
    if not pkg or bid not in pkg["batches"]:
        return effective_targets(b)
    v = run_validate(project, st, read_plan(project), prof, design_info(project))
    derived = (((v.get("derived") or {}).get("batches") or {}).get(bid) or {}).get("ac_targets")
    if not derived:
        return effective_targets(b)
    t = dict(derived)
    for o in b.get("target_overrides", []):
        if o["ac"] in t:
            t[o["ac"]] = o["to"]
    return t


TEST_UNIT_RE = re.compile(r"^(\s*)(?:async\s+)?(?:def\s+test\w*|(?:it|test)(?:\.\w+)?\s*\()")


def _test_units(text: str) -> list[tuple[int, int, str]]:
    """테스트 단위(파이썬 def test…, JS it(·test()의 줄 범위와 본문. 다음 같은·바깥 들여쓰기 단위 또는 바깥 블록까지."""
    lines = text.splitlines()
    starts = [(i, len(m.group(1))) for i, l in enumerate(lines) if (m := TEST_UNIT_RE.match(l))]
    out = []
    for k, (i, ind) in enumerate(starts):
        j = i + 1
        while j < len(lines):
            l = lines[j]
            if l.strip() and (len(l) - len(l.lstrip())) <= ind and not l.lstrip().startswith((")", "}", "]")):
                break
            j += 1
        out.append((i, j, "\n".join(lines[i:j])))
    return out


def _only_retired_units_removed(old: str, new: str, retired: set[str]) -> tuple[bool, str]:
    """바뀐 줄이 모두 '통째로 지운 테스트 단위'에 속하고, 그 단위마다 폐기 AC가 적혀 있어야 합니다(같은 파일의 다른 AC 테스트 변경·약화 차단)."""
    import difflib
    sm = difflib.SequenceMatcher(a=old.splitlines(), b=new.splitlines(), autojunk=False)
    removed_idx, added = set(), []
    for op, i1, i2, j1, j2 in sm.get_opcodes():
        if op in ("delete", "replace"):
            removed_idx |= set(range(i1, i2))
        if op in ("insert", "replace"):
            added += [x for x in new.splitlines()[j1:j2] if x.strip()]
    if added:
        return False, f"지운 것 외에 바뀌거나 추가된 줄이 있습니다: {added[:2]}"
    units = _test_units(old)
    covered = set()
    for i, j, body in units:
        span = set(range(i, j))
        nonblank = {k for k in span if old.splitlines()[k].strip()}
        if nonblank and nonblank <= removed_idx:
            if not any(re.search(re.escape(a) + r"\b", body) for a in retired):
                return False, f"폐기 AC가 적히지 않은 테스트를 지웠습니다: {body.splitlines()[0].strip()[:80]}"
            covered |= span
    stray = [k for k in removed_idx if k not in covered and old.splitlines()[k].strip()]
    if stray:
        return False, f"테스트 단위 일부만 지웠거나 단위 밖 줄을 지웠습니다: {[old.splitlines()[k].strip()[:60] for k in stray[:2]]}"
    return True, ""


def contract_test_changes(pkg: dict, tests: list[dict], project: Path | None = None, run: dict | None = None) -> tuple[list[dict], list[dict]]:
    """패키지 계약으로 확인된 테스트 변경(covered)과 계약 밖 변경(outside).
    - 파일 삭제: 계약 tests.remove의 경로
    - 파일 안 일부 삭제(modified): 계약 tests.remove 경로이고, 지운 것이 '폐기 AC가 적힌 테스트 단위 통째'뿐일 때만
    - 약화·그 밖 수정: 계약 tests.modify에 경로가 명시됐을 때만
    계약에 없는 삭제·약화·수정은 계속 차단합니다(E3 등 증거 기준은 바꾸지 않음)."""
    rm = {p_: {t.get("ac")} | set(t.get("acs") or []) for t in pkg["tests"].get("remove") or [] for p_ in (t.get("paths") or [])}
    md = {p_ for t in pkg["tests"].get("modify") or [] if isinstance(t, dict) for p_ in (t.get("paths") or [])}
    covered, outside = [], []
    from pb_exec import _base_content
    for x in tests:
        ok, why = False, "계약에 없는 테스트 변경"
        if x["path"] in md:
            ok = True
        elif x["kind"] == "deleted" and x["path"] in rm:
            ok = True
        elif x["kind"] == "modified" and x["path"] in rm and project is not None and run is not None:
            old = _base_content(project, run, x["path"]) or ""
            new = (project / x["path"]).read_text(encoding="utf-8", errors="replace") if (project / x["path"]).is_file() else ""
            ok, why = _only_retired_units_removed(old, new, {a for a in rm[x["path"]] if a})
        elif x["kind"] == "weakened":
            why = "검증 조건 완화(skip·assert 완화)는 계약 tests.modify에 명시돼야 합니다"
        (covered if ok else outside).append(x if ok else dict(x, why=why))
    return covered, outside


def cmd_package_finalize(a) -> None:
    """/product-change 최종 통합 승인 후: 구현 계획 재승인(제안이 있으면)과 패키지 범위 배치의 최종 승인 기록.
    승인 문장은 패키지 최종 승인 원문을 참조로 남깁니다(새로 만들지 않음). 다시 실행해도 같은 결과(멱등)."""
    project = project_of(a)
    gate = require_planning(project)
    if gate.get("package_basis"):
        block("planning_not_official", "기획이 아직 공식 승인되지 않았습니다(패키지 finalize의 기획 단계를 먼저 마칩니다).")
    pkg = package_scope(project)
    if not pkg or pkg["id"] != a.package or pkg["status"] != "finalizing":
        block("package_not_final", f"{a.package}가 최종 통합 승인 후 finalize 중이 아닙니다.")
    fin = pkg["final"] or {}
    note = f"[{a.package} 최종 통합 승인 {fin.get('at')} · 묶음 {str(fin.get('digest'))[:12]}] {fin.get('statement')}"
    bundle = fin.get("bundle") or {}
    steps = []
    st = require_state(project)
    prop = bundle.get("plan")
    appr = st["plan"].get("approved") or {}
    # 다시 실행(멱등): 이 패키지 최종 승인 문장으로 이미 계획을 승인했고 계획 JSON이 제안과 같으면 반영 끝
    # (submit plan이 사람용 문서 00-implementation-plan.md를 다시 만들어 그 해시만 제안과 달라질 수 있음)
    already = (st["plan"]["status"] == "approved" and str(appr.get("statement") or "").startswith(f"[{a.package} 최종 통합 승인")
               and prop and (appr.get("hashes") or {}).get(PLAN_JSON_REL) == (prop.get("hashes") or {}).get(PLAN_JSON_REL)
               and plan_hashes(project).get(PLAN_JSON_REL) == (prop.get("hashes") or {}).get(PLAN_JSON_REL))
    if prop and not already and appr.get("hashes") != prop["hashes"]:
        if plan_hashes(project) != prop["hashes"]:
            block("plan_changed_since_final", "최종 승인 이후 구현 계획 파일이 바뀌었습니다. 공식화하지 않았습니다.")
        me = Path(__file__).resolve()
        seq = []
        if st["plan"]["status"] in ("approved", "outdated"):
            seq.append(["reopen", "plan", "--reason", f"{a.package} 최종 통합 승인 범위의 계획 개정 반영"])
        if st["plan"]["status"] in ("approved", "outdated", "drafting"):
            seq.append(["submit", "plan"])
        for args in seq:
            pr = subprocess.run([sys.executable, "-I", str(me), *args, "--project", str(project)], capture_output=True, text=True)
            steps.append({"cmd": " ".join(args[:2]), "code": pr.returncode})
            if pr.returncode != 0:
                block("package_finalize_failed", f"{' '.join(args[:2])} 단계에서 멈췄습니다. 원인을 고친 뒤 다시 finalize 합니다.", detail=pr.stdout[-800:])
        st = require_state(project)
        if st["plan"]["status"] == "awaiting_approval":
            pr = subprocess.run([sys.executable, "-I", str(me), "approve", "plan", "--revision", str(st["plan"]["revision"]), "--note", note,
                                 "--project", str(project)], capture_output=True, text=True)
            steps.append({"cmd": "approve plan", "code": pr.returncode})
            if pr.returncode != 0:
                block("package_finalize_failed", "approve plan 단계에서 멈췄습니다.", detail=pr.stdout[-800:])
        st = require_state(project)
    plan_carry = None
    if not prop:
        plan_carry = carry_plan_baseline(project, st, a.package, note, bundle)
        st = require_state(project)
    prof = profile_or_block(project)
    pbs = _plan_batches(project)
    recorded, carried, skipped = [], [], []
    for bid, want in sorted((bundle.get("batches") or {}).items()):
        b = st["batches"].get(bid)
        if not b:
            block("package_batch_missing", f"{bid}가 구현 상태에 없습니다.")
        if any(x.get("package") == a.package and x.get("valid") for x in b.get("approvals") or []):
            continue
        if want.get("not_implemented"):
            # 묶음에 '미구현(review 근거)'으로 기록된 배치: 지금도 구현 기록이 없을 때만 승인 없이 넘어감(승인할 구현이 없음)
            if b["status"] != "planned" or (b.get("run") or {}).get("submitted"):
                block("package_batch_changed", f"{bid}가 최종 승인 묶음 이후 구현 상태가 바뀌었습니다(상태 {b['status']}).")
            continue
        v = b.get("verification") or {}
        if b["status"] not in ("verified", "approved") or v.get("package") != a.package or v.get("run_id") != want.get("run_id"):
            block("package_batch_changed", f"{bid}의 검증 기록이 최종 승인 묶음과 다릅니다(상태 {b['status']}, 실행 {v.get('run_id')}).")
        w = freshness(project, prof, bid, b, pbs.get(bid))
        if w:
            block("verification_stale", f"{bid}: 최종 승인 이후 검증이 무효가 됐습니다({w}). 공식화하지 않았습니다.")
        ui_rec = None
        if v.get("ui") or UR.ui_required(prof, pbs.get(bid)):  # UI 배치: 일반 최종 승인과 같은 검토 차단 조건(약화 없음)
            rv = _ui_review_now(project, st, prof, bid)
            if rv["blockers"]:
                if bid in pkg["rework"]:
                    block("ui_approval_blocked", f"{bid} UI 최종 승인을 막는 항목이 있습니다(패키지에서도 같음).", blockers=rv["blockers"])
                # 회귀만 한 배치의 기존 차단 항목(예: 열린 UI 수정 요청)은 패키지가 풀 수 없음: 승인하지 않고(상태 그대로) 기록만 남김
                skipped.append({"batch": bid, "blockers": rv["blockers"][:10]})
                continue
            if (v.get("ui") or {}).get("evidence_digest") != want.get("ui_evidence"):
                block("package_batch_changed", f"{bid}의 UI 검증 증거가 최종 승인 묶음과 다릅니다.")
            ui_rec = {"review_id": rv["review_id"], "by": "user(변경 패키지 최종 통합 승인)", "evidence_digest": (v.get("ui") or {}).get("evidence_digest"),
                      **({"evidence_digest_scoped": v["ui"]["evidence_digest_scoped"]} if (v.get("ui") or {}).get("evidence_digest_scoped") else {})}
        prev = next((x for x in reversed(b.get("approvals") or []) if x.get("valid")), None)
        if want.get("scope") == "regression_engine" and not prev:
            # 계약 밖 회귀 배치(엔진 영향·공용 파일 재검증)는 기존 승인을 승계만 합니다. 패키지 전 승인 기록이 없던 배치의 첫 승인을 대신하지 않음
            skipped.append({"batch": bid, "blockers": ["패키지 전 승인 기록 없음 — 회귀 검증만 기록(별도 배치 승인 경로)"]})
            continue
        rec = {"at": now(), "statement": note, "run_id": v["run_id"], "scope_tree": v.get("scope_tree"), "targets": v.get("targets"), "valid": True,
               "package": a.package, "kind": "package_final", **({"ui": ui_rec} if ui_rec else {})}
        if prev:
            rec["carried_from"] = {"at": prev.get("at"), "run_id": prev.get("run_id")}
            carried.append(bid)
        else:
            recorded.append(bid)
        b.setdefault("approvals", []).append(rec)
        b["status"] = "approved"
        add_history(st, "batch", "approved", None, f"{bid}: {a.package} 최종 통합 승인으로 기록")
    save_state(project, st)
    if skipped:
        add_history(st, "batch", "package_approval_skipped", None, f"{a.package}: 기존 승인 차단 항목으로 승인하지 않은 회귀 배치 {', '.join(x['batch'] for x in skipped)}")
        save_state(project, st)
    cleanup = auto_prune(project, st, None)  # 패키지 마무리: 전체 범위(사본·공유 결과 포함, 실행 중인 검증이 없을 때만)
    emit({"ok": True, "status": "finalized", "package": a.package, "plan_steps": steps, "approved": recorded, "approval_carried": carried,
          "approval_skipped": skipped, "plan_baseline": plan_carry, **({"artifact_cleanup": cleanup} if cleanup else {})})


def carry_plan_baseline(project: Path, st: dict, pid: str, note: str, bundle: dict) -> dict | None:
    """(P5) 변경 패키지가 구현 계획 파일을 바꾸지 않았을 때: 계획 승인의 입력 기준(기획 revision·해시, 디자인 패치)을 패키지가 공식화한
    새 기준으로 승계합니다. 실행 중에는 패키지 표식이 기획 차이를 설명하지만 패키지가 approved가 되면 표식이 사라져 계획이 outdated가 되던 문제.
    조건(하나라도 어긋나면 승계하지 않고 멈춤 — 실제 계획 무효는 숨기지 않음):
    - 계획 파일이 승인본과 같음(계획 내용 불변)
    - 입력 변화가 모두 이 패키지로 설명됨: 기획 = 최종 승인 묶음의 기획 제안, 디자인 = 승인 패치 체인(baseline_changes의 패치 설명)
    - 새 기준에서 계획 검증(run_validate) 통과(폐기된 AC를 계획이 계속 참조하면 실패 → 계약에 계획 변경이 필요했음)
    다시 실행해도 같은 결과(이미 이 패키지로 승계했으면 건너뜀)."""
    p = st["plan"]
    appr = p.get("approved") or {}
    if p["status"] not in ("approved", "outdated") or not appr:
        return None
    if appr.get("baseline_carried_by") == pid:
        return {"status": "already_carried"}
    gate = require_planning(project)
    dinfo = design_info(project)
    base = input_baseline(project, gate, dinfo)
    base["planning"].pop("package", None)  # finalize 이후 기준(패키지 표식 없음)으로 판정
    changes = baseline_changes(appr["inputs"], base)
    if not changes:
        return None
    pl = (bundle or {}).get("planning") or {}
    expected = json.loads(json.dumps(appr["inputs"]))
    if pl.get("hashes") and all(gate.get("planning_hashes", {}).get(f) == h for f, h in pl["hashes"].items()):
        ep = expected.setdefault("planning", {})
        ep["planning_revision"] = base["planning"].get("planning_revision")
        ep["hashes"] = dict(ep.get("hashes") or {}, **pl["hashes"])
    rest = baseline_changes(expected, base)
    if rest:
        block("plan_baseline_not_explained", f"{pid} 이후 계획 입력 변화 중 패키지로 설명되지 않는 것이 있어 계획 기준을 승계하지 않았습니다(계획은 그대로 outdated 판정 대상).",
              changed=rest)
    cur = plan_hashes(project)
    if any(cur.get(k) != v for k, v in (appr.get("hashes") or {}).items()):
        block("plan_changed_since_approval", "계획 파일이 승인본과 달라 기준만 승계할 수 없습니다(계획 변경은 계약에 계획 제안(snapshot-plan)이 있어야 함).")
    prof = profile_or_block(project)
    v = run_validate(project, st, read_plan(project), prof, dinfo)
    v.pop("_model", None)
    if not v["ok"]:
        block("plan_invalid_after_package", f"{pid}가 바꾼 기획·디자인 기준에서 계획 검증이 실패했습니다. 계획 변경이 필요한 패키지였습니다(계약 개정).", errors=v.get("errors"))
    p["last_approved"] = appr
    p["approved"] = dict(appr, inputs=base, at=now(), statement=note, kind="package_baseline_carry", baseline_carried_by=pid,
                         carried_from={"revision": appr.get("revision"), "at": appr.get("at"), "statement": str(appr.get("statement") or "")[:200]})
    p["status"] = "approved"
    p["validity"] = {"status": "valid"}
    add_history(st, "plan", "baseline_carried", p["revision"],
                f"{pid}: 계획 내용 불변 — 입력 기준 승계(planning r{(appr['inputs'].get('planning') or {}).get('planning_revision')} → r{base['planning'].get('planning_revision')}; "
                + "; ".join(changes)[:300] + ")")
    save_state(project, st)
    return {"status": "carried", "revision": p["revision"], "explained": changes}


def effective_targets(b: dict) -> dict:
    """계획 승인 때의 AC 목표(ac_targets)에 사용자 승인된 변경(target_overrides)을 순서대로 적용한 값. 원래 기록은 바꾸지 않습니다."""
    t = dict(b.get("ac_targets") or {})
    for o in b.get("target_overrides", []):
        t[o["ac"]] = o["to"]
    return t


def freshness(project: Path, prof: dict, bid: str, b: dict, plan_batch: dict | None) -> str | None:
    """verified·approved 배치의 증거가 아직 유효한지. 무효화 사유를 돌려줍니다(None이면 유효)."""
    v = b.get("verification") or {}
    if b["status"] not in DONE_STATES:
        return None
    if load_run(project, v) is None:
        return "검증 실행 원본(run.json)이 없거나 digest가 맞지 않습니다(증거 유실·조작 의심)"
    if plan_batch is None:
        return "계획에서 배치를 찾을 수 없습니다"
    if v.get("package") and package_status(project, v["package"]) not in ("executing", "escalated", "awaiting_final_approval", "finalizing", "approved"):
        return f"변경 패키지 {v['package']} 기준의 검증인데 그 패키지가 승인되지 않았습니다({package_status(project, v['package'])}) — 재검증 필요"
    amd = amendment_stale_reason(project, b, plan_batch)  # 승인된 디자인 패치(Type B) 영향 화면 → 이 배치만 재검증
    if amd:
        return amd
    case_files = v.get("case_files", [])
    sb = SC.basis(v)
    if sb is None:  # 범위가 고정되지 않은 기존 검증: 기존 계산 그대로
        scope = batch_scope_files(project, prof, plan_batch, b, case_files)
        if tree_hash(project, scope) != v.get("scope_tree"):
            return "검증 이후 배치 범위의 코드·테스트가 바뀌었습니다"
        if "deps" in v and deps_affecting(deps_tree(project, prof), scope) != v["deps"]:
            return "검증 이후 이 배치에 영향을 주는 의존성 파일(lockfile 등)이 바뀌었습니다"
    else:  # 고정 범위(pb-scope/v2): 제품 범위의 내용·삭제·새 파일·이동·숨김 + 그 범위의 의존성
        why = SC.scope_problem(project, prof, plan_batch, v)
        if why:
            return why
        if SC.deps_now(project, prof, plan_batch, sb) != sb.get("deps", {}):
            return "검증 이후 이 배치에 영향을 주는 의존성 파일(lockfile 등)이 바뀌었습니다"
    ui = v.get("ui") or {}
    if ui.get("active") and ui.get("basis"):  # M3.3: UI Plan·승인 디자인 입력·토큰 기준(예외 포함)이 바뀌면 무효
        try:
            uplan, umap = _ui_inputs(project, bid)
            return UV.describe_changes(UV.basis_changes(ui["basis"], UV.current_basis(project, list(ui["basis"]["screens"]), uplan, umap,
                                                                                      UV.basis_touched(ui["basis"]))))
        except Blocked as e:
            return f"UI 입력을 읽을 수 없습니다: {e.payload.get('message')}"
    return None


def ancestors(st: dict, bid: str) -> list[str]:
    seen, stack = [], list(st["batches"].get(bid, {}).get("depends_on", []))
    while stack:
        x = stack.pop()
        if x not in seen and x in st["batches"]:
            seen.append(x)
            stack.extend(st["batches"][x].get("depends_on", []))
    return seen


def upstream_problems(project: Path, st: dict, prof: dict, bid: str, pbs: dict | None = None) -> dict:
    """선행(전이) 배치 중 검증이 유효하지 않은 것 → 사유."""
    pbs = pbs if pbs is not None else _plan_batches(project)
    need = DEP_LEVELS[prof["execution"]["dependency_min"]]
    out = {}
    for d in ancestors(st, bid):
        x = st["batches"][d]
        if x["status"] not in need:
            out[d] = f"상태 {x['status']}"
        elif prof["execution"]["dependency_min"] != "implemented":
            w = freshness(project, prof, d, x, pbs.get(d))
            if w:
                out[d] = w
    return out


def judgment_snapshot(project: Path, st: dict, prof: dict | None = None, pbs: dict | None = None) -> dict:
    """이관·정리 전후 비교용 판정 스냅샷(읽기 전용, 상태 파일을 쓰지 않음). 저장된 해시가 아니라 **계산한 판정**을 모읍니다:
    배치별 상태·검증 기록·지금 freshness 사유(needs_reverify)·선행 배치 문제·승인 유효성·EM 상태·UI 증거 연결·현재 범위 키,
    사례별 E3 판정·고정 증거, 증거 보존 집합, 계획 승인·잠금·차단 원장. st는 모의 상태(dry-run 예측)일 수 있습니다."""
    if prof is None:
        prof, _ = load_profile(project)
    pbs = pbs if pbs is not None else _plan_batches(project)
    fresh = {bid: freshness(project, prof, bid, b, pbs.get(bid)) for bid, b in st["batches"].items()}
    need = DEP_LEVELS[prof["execution"]["dependency_min"]]
    batches = {}
    for bid, b in st["batches"].items():
        v = b.get("verification") or {}
        up = {}
        for d in ancestors(st, bid):
            x = st["batches"][d]
            if x["status"] not in need:
                up[d] = f"상태 {x['status']}"
            elif prof["execution"]["dependency_min"] != "implemented" and fresh.get(d):
                up[d] = fresh[d]
        ui = v.get("ui") or {}
        batches[bid] = {
            "status": b.get("status"), "approval": b.get("approval"),
            "verification": {k: v.get(k) for k in ("run_id", "digest", "counts", "valid", "scope_tree", "code_tree", "package")},
            "needs_reverify": fresh[bid], "upstream": up,
            "approvals": [[x.get("valid"), x.get("run_id"), x.get("scope_tree")] for x in b.get("approvals") or []],
            "manual_evidence": [[m.get("id") or i, m.get("status_now"), m.get("status_reason")] for i, m in enumerate(_em_now(project, prof, bid, b))],
            "ui": {k: ui.get(k) for k in ("active", "evidence_digest", "evidence_digest_scoped", "brief_digest")},
            "scope": SC.scope_judgment(project, prof, pbs.get(bid), b) if v.get("scope_tree") else None}
    e3, pinned = {}, {}
    for cid, h in (st.get("case_history") or {}).items():
        recs = PV.case_records(h) if isinstance(h, dict) else []
        cur = next((r for r in reversed(recs) if r.get("status") == "passed"), None)
        if cur:
            kind, why, red = PV.classify_e3_record([r for r in recs if r is not cur], dict(cur, file=h.get("file")), cur.get("batch"), project)
            e3[cid] = [kind, (red or {}).get("run")]
        if isinstance(h, dict) and h.get("pinned"):
            pinned[cid] = SC.digest(h["pinned"])
    keep_runs, keep_blobs = _evidence_refs(project, st)
    p = st.get("plan") or {}
    led = L.load(project)
    return {"batches": batches, "e3": e3, "pinned": pinned, "case_history": SC.digest(st.get("case_history") or {}),
            "keep_runs": sorted(keep_runs), "keep_blobs": sorted(keep_blobs),
            "plan": {"status": p.get("status"), "revision": p.get("revision"), "approved_revision": (p.get("approved") or {}).get("revision"),
                     "validity": p.get("validity"), "digest": SC.digest(p)},
            "lock": bool(read_lock(project)),
            "ledger_blocking_open": sorted(i["id"] for i in led["items"] if i.get("blocking") and i.get("status") == "open")}


def scope_refs(project: Path, st: dict, prof: dict | None = None, prefix: str = ".ai-workflow/") -> dict:
    """검증이 유효한 배치(verified·approved)의 freshness가 지금 읽는 경로 중 prefix 아래 것(읽기 전용). 다른 엔진의 정리·이관이
    이 경로를 바꾸면 그 배치 검증이 무효가 되므로 건드리지 않아야 합니다. 범위가 고정되지 않은 배치는 기존 범위 전체(생성 산출물·
    다른 엔진 기록 포함), 고정된 배치는 제품 범위만 돌려줍니다. → {배치: {"paths": [...], "fixed": bool}}"""
    if prof is None:
        prof, _ = load_profile(project)
    pbs = _plan_batches(project)
    out = {}
    for bid, b in (st.get("batches") or {}).items():
        v = b.get("verification") or {}
        if b.get("status") not in DONE_STATES or not v.get("scope_tree"):
            continue
        sb = SC.basis(v)
        files = SC.product_now(project, prof, pbs.get(bid), sb) if sb else batch_scope_files(project, prof, pbs.get(bid) or {}, b, v.get("case_files", []))
        hit = sorted(f for f in files if f.startswith(prefix))
        if hit:
            out[bid] = {"paths": hit, "fixed": bool(sb)}
    return out


def cmd_scope_refs(a) -> None:
    """다른 엔진 정리·이관용 조회(읽기 전용): 검증이 유효한 배치가 읽는 .ai-workflow/ 아래 경로."""
    project = Path(a.project).resolve()
    st = load_state(project)
    emit({"ok": True, "refs": {} if st is None else scope_refs(project, st)})


def cmd_judgment_snapshot(a) -> None:
    """판정 스냅샷(읽기 전용 — 상태 파일·증거를 쓰거나 지우지 않음). 이관·정리 명령이 엔진 간 전후 비교에 씁니다."""
    project = Path(a.project).resolve()
    st = load_state(project)
    emit({"ok": True, "snapshot": {"absent": True} if st is None else judgment_snapshot(project, st)})


def _plan_batches(project: Path) -> dict:
    plan = read_plan(project, required=False) or {}
    return {x.get("id"): x for x in plan.get("batches", []) if isinstance(x, dict)}


def _invalidate_approval(b: dict, why: str) -> None:
    for ap in b.get("approvals", []):
        if ap.get("valid"):
            ap["valid"] = False
            ap.setdefault("invalidations", []).append({"at": now(), "reason": why})  # 이력은 지우지 않고 무효 표시만 덧붙임


def mark_stale(project: Path, st: dict, prof: dict) -> dict:
    """verified·approved 배치 중 증거가 무효가 된 것을 stale로 기록합니다(이 Skill의 상태 파일만 씀). 승인 기록은 무효 표시만."""
    pbs = _plan_batches(project)
    changed = {}
    for bid, b in st["batches"].items():
        why = freshness(project, prof, bid, b, pbs.get(bid))
        if why:
            if b["status"] == "approved":
                _invalidate_approval(b, why)
            b["status"] = "stale"
            b["verification"]["stale_reason"] = why
            b["verification"]["stale_at"] = now()
            add_history(st, "batch", "stale", None, f"{bid}: {why}")
            changed[bid] = why
    return changed


def cmd_impact(a) -> None:
    """변경 영향(읽기 전용): 증거가 무효가 된 배치(직접 영향)와, 그 배치에 기대는 후속 배치(차단)."""
    project = project_of(a)
    st = require_state(project)
    prof = profile_or_block(project)
    pbs = _plan_batches(project)
    direct = {}
    for bid, b in st["batches"].items():
        w = freshness(project, prof, bid, b, pbs.get(bid))
        if w:
            direct[bid] = w
        elif b["status"] == "stale":
            direct[bid] = (b.get("verification") or {}).get("stale_reason", "재검증 필요")
    blocked = {}
    for bid in st["batches"]:
        up = [x for x in ancestors(st, bid) if x in direct]
        if up and bid not in direct:
            blocked[bid] = up
    unaffected = [k for k, b in st["batches"].items() if b["status"] in DONE_STATES and k not in direct and k not in blocked]
    emit({"ok": True, "reverify": direct, "downstream_blocked": blocked, "unaffected_verified": unaffected,
          "next": ("verify --batch로 직접 영향 배치만 다시 검증합니다(후속 배치는 그 뒤 진행). 영향 없는 배치는 다시 검증하지 않습니다."
                   if direct else "재검증이 필요한 배치가 없습니다.")})


def cmd_approve_batch(a, project: Path, st: dict) -> None:
    prof = profile_or_block(project)
    b = st["batches"].get(a.batch or "")
    if not b:
        block("unknown_batch", "승인할 배치(--batch)가 없습니다.")
    if not (a.note or "").strip():
        block("approval_statement_required", "사용자의 명시적 승인 문장을 --note로 기록해야 합니다.")
    if b["status"] == "approved":
        emit({"ok": True, "status": "already_approved", "batch": a.batch})
    if b["status"] != "verified":
        block("not_verified", f"{a.batch} 상태가 {b['status']}입니다. 자동 검증(verified)을 통과한 배치만 최종 승인할 수 있습니다(검증과 승인은 별개).")
    pbs = _plan_batches(project)
    w = freshness(project, prof, a.batch, b, pbs.get(a.batch))
    if w:
        block("verification_stale", f"검증 이후 바뀐 것이 있어 승인할 수 없습니다: {w}. 다시 검증하세요.")
    policy_block(project, a.batch, "최종 승인")
    pkg = package_scope(project)
    if pkg:
        block("package_pending", f"변경 패키지 {pkg['id']}가 진행 중입니다. 배치 최종 승인은 패키지 최종 통합 승인 → finalize가 함께 기록합니다(별도 승인 없음)."
              if a.batch in pkg["batches"] else f"변경 패키지 {pkg['id']}가 진행 중이라 다른 배치의 최종 승인을 미룹니다(기준이 임시 상태).")
    _pending_block(design_info(project), b, pbs.get(a.batch), a.batch, "최종 승인", project)
    up = upstream_problems(project, st, prof, a.batch, pbs)
    if up:
        block("upstream_not_verified", "선행 배치의 검증이 유효하지 않아 승인할 수 없습니다.", upstream=up)
    v = b["verification"]
    ui_rec = None
    if v.get("ui") or UR.ui_required(prof, pbs.get(a.batch)):  # M3.5: UI 배치는 사용자 직접 승인 + 현재 검토 묶음
        rv = _ui_review_now(project, st, prof, a.batch)
        if not (a.by or "").strip():
            block("approver_required", "UI 최종 승인에는 승인 주체(--by)가 필요합니다.")
        if rv["blockers"]:
            block("ui_approval_blocked", "UI 최종 승인을 막는 항목이 있습니다.", blockers=rv["blockers"], review_id=rv["review_id"])
        if a.review != rv["review_id"]:
            block("review_mismatch", "사용자가 본 검토 묶음이 현재 상태와 다릅니다(또는 --review 없음). ui-review로 지금 묶음을 다시 보여 주고 승인받으세요.",
                  current_review=rv["review_id"], given=a.review)
        ui_rec = {"review_id": rv["review_id"], "by": a.by.strip(), "evidence_digest": v["ui"].get("evidence_digest"),
                  **({"evidence_digest_scoped": v["ui"]["evidence_digest_scoped"]} if v["ui"].get("evidence_digest_scoped") else {}),
                  "code": v["ui"].get("code"), "scope_tree": v["scope_tree"], "brief_digest": v["ui"].get("brief_digest"),
                  "ui_plan_sha": v["ui"].get("ui_plan_sha"), "tokens_basis": (v["ui"].get("basis") or {}).get("tokens")}
    b.setdefault("approvals", []).append({"at": now(), "statement": a.note.strip(), "run_id": v["run_id"], "scope_tree": v["scope_tree"],
                                         "targets": effective_targets(b), "valid": True,
                                         **({"by": a.by.strip()} if (a.by or "").strip() else {}), **({"ui": ui_rec} if ui_rec else {})})
    b["status"] = "approved"
    add_history(st, "batch", "approved", None, f"{a.batch}: {a.note.strip()[:200]}")
    save_state(project, st)
    cleanup = auto_prune(project, st, [a.batch])
    emit({"ok": True, "status": "approved", "batch": a.batch, "run_id": v["run_id"], **({"artifact_cleanup": cleanup} if cleanup else {}),
          "note": "최종 사용자 승인으로 기록했습니다(자동 검증과 별개). 이후 범위 코드가 바뀌면 승인 기록은 남기고 무효로 표시합니다."})


def cmd_adopt_register(a) -> None:
    """기존 구현을 배치 결과로 등록(imported). 구현 이력이 아니라 '이미 있는 코드'로 기록하고, 그 뒤 E2부터 검증합니다."""
    project = project_of(a)
    st = require_state(project)
    prof = profile_or_block(project)
    if st["plan"]["status"] != "approved":
        block("plan_not_approved", "승인된 계획이 필요합니다.")
    b = st["batches"].get(a.batch)
    if not b:
        block("unknown_batch", f"{a.batch}가 없습니다.")
    if b["status"] != "planned":
        block("not_registerable", f"{a.batch} 상태가 {b['status']}입니다. 시작하지 않은 배치만 기존 구현으로 등록합니다.")
    if not (a.note or "").strip():
        block("confirmation_required", "기존 구현이 이 배치를 충족한다는 사용자 확인 문장(--note)이 필요합니다.")
    if read_lock(project) is not None:
        block("active_batch_exists", "실행 중인 배치가 있어 등록하지 않았습니다.", lock=read_lock(project))
    pb_ = read_plan_batch(project, a.batch)
    pats = list((pb_.get("paths") or {}).get("allow") or []) + list((pb_.get("paths") or {}).get("shared") or [])
    if not pats:
        block("batch_paths_missing", "계획에 이 배치의 수정 범위(paths)가 없습니다.")
    files = {f: sha_file(project / f) for f in tracked_files(project, list(prof["paths"].get("exclude") or [])) if in_patterns(f, pats)}
    if not files:
        block("no_existing_code", "배치 범위에 기존 파일이 없습니다. 기존 구현이 아니면 batch-start로 구현합니다.")
    head = head_sha(project)
    dirty = changed_vs(project, head, list(prof["paths"].get("exclude") or []))
    run = {"batch": a.batch, "started_at": now(), "owner": a.owner or "", "plan_revision": st["plan"]["revision"],
           "base": {"head": head, "branch": (git_lines(project, "branch", "--show-current") or [""])[0], "dirty": dirty,
                    "dirty_in_scope_accepted": sorted(x for x in dirty if in_patterns(x, pats))},  # 등록 확인 문장으로 기존 파일을 배치 대상에 포함
           "tasks": {}, "attempts": {}, "failure": None,
           "confirmations": [{"kind": "adopt", "note": a.note.strip(), "at": now(), "files": len(files)}], "findings": {}, "checkpoint": None,
           "submitted": {"at": now(), "files": files, "kind": "adopt", "meaning": "기존 구현 등록(구현 이력·검증·승인 아님)"}}
    ensure_gitignore(project)
    save_base_tests(project, run)
    write_checkpoint(project, run, run["tasks"], {}, "기존 구현 등록")
    b["run"] = run
    b["status"] = "imported"
    add_history(st, "batch", "imported", None, f"{a.batch}: 기존 파일 {len(files)}개 등록 — {a.note.strip()[:120]}")
    save_state(project, st)
    emit({"ok": True, "status": "imported", "batch": a.batch, "files": len(files),
          "next": f"verify --batch {a.batch}로 E2 증거부터 확보합니다. 목표 E3 AC는 실제 결함 수정 이력이 없으면 insufficient로 남습니다."})


def _targets_for_cmd(project: Path, st: dict, b: dict | None, bid: str) -> dict:
    """target·accept-fault-injection이 보는 목표 = verify가 쓰는 목표(targets_for). 배치가 없으면 빈 값."""
    if not b:
        return {}
    return targets_for(project, st, profile_or_block(project), b, bid, package_scope(project))


def cmd_target(a) -> None:
    """AC 목표 증거 수준 변경(사용자 승인 필수). 자동으로 낮추지 않습니다. 원래 목표와 변경 이력은 남습니다."""
    project = project_of(a)
    st = require_state(project)
    b = st["batches"].get(a.batch)
    # 변경 패키지 배치는 검증과 같은 기준(패키지 계획 제안에서 다시 계산한 목표)을 씀 — 새 AC·위험 목표도 변경 대상
    tg = _targets_for_cmd(project, st, b, a.batch)
    if not b or a.ac not in tg:
        block("unknown_ac", f"{a.batch}의 AC 목표에 {a.ac}가 없습니다.")
    if a.level not in ("E1", "E2", "E3"):
        block("invalid_level", "목표는 E1·E2·E3 중 하나입니다.")
    if not (a.note or "").strip() or not (a.reason or "").strip():
        block("approval_statement_required", "목표 변경은 사유(--reason)와 사용자 승인 문장(--note)이 필요합니다(자동 변경 없음).")
    cur = tg[a.ac]
    if cur == a.level:
        emit({"ok": True, "status": "unchanged", "ac": a.ac, "target": cur})
    b.setdefault("target_overrides", []).append({"ac": a.ac, "from": cur, "to": a.level, "reason": a.reason.strip(), "statement": a.note.strip(), "at": now()})
    if b["status"] in DONE_STATES:
        if b["status"] == "approved":
            _invalidate_approval(b, f"{a.ac} 목표 변경 {cur}→{a.level}")
        b["status"] = "stale"
        b["verification"].update(stale_reason=f"{a.ac} 목표 변경({cur}→{a.level})", stale_at=now())
    add_history(st, "batch", "target_changed", None, f"{a.batch}/{a.ac}: {cur}→{a.level} — {a.reason.strip()[:120]}")
    save_state(project, st)
    emit({"ok": True, "ac": a.ac, "from": cur, "to": a.level, "status": b["status"], "next": f"verify --batch {a.batch}"})


def cmd_accept_fi(a) -> None:
    """특정 AC에 한해 결함 주입 증거를 목표 E3 충족으로 인정(사용자 승인 필수). 실제 결함 수정 이력과는 계속 구분해 기록합니다."""
    project = project_of(a)
    st = require_state(project)
    b = st["batches"].get(a.batch)
    if not b or a.ac not in _targets_for_cmd(project, st, b, a.batch):
        block("unknown_ac", f"{a.batch}의 AC 목표에 {a.ac}가 없습니다.")
    if not (a.note or "").strip():
        block("approval_statement_required", "결함 주입 증거 인정은 사용자 승인 문장(--note)이 필요합니다.")
    b.setdefault("fi_accepted", {})[a.ac] = {"statement": a.note.strip(), "at": now()}
    if b["status"] in DONE_STATES:
        if b["status"] == "approved":
            _invalidate_approval(b, f"{a.ac} 증거 기준 변경")
        b["status"] = "stale"
        b["verification"].update(stale_reason=f"{a.ac} 증거 기준 변경(결함 주입 인정)", stale_at=now())
    add_history(st, "batch", "fault_injection_accepted", None, f"{a.batch}/{a.ac}: {a.note.strip()[:120]}")
    save_state(project, st)
    emit({"ok": True, "ac": a.ac, "status": b["status"], "next": f"verify --batch {a.batch}",
          "note": "결함 주입 증거는 '실제 결함 수정'과 별도 유형으로 계속 기록됩니다."})


def cmd_verify(a) -> None:
    project = project_of(a)
    st = require_state(project)
    prof = profile_or_block(project)
    p = st["plan"]
    if p["status"] != "approved":
        block("plan_not_approved", "승인된 계획이 없습니다.")
    cur = plan_hashes(project)
    if not plan_files_ok(project, p["approved"]["hashes"], cur):
        block("plan_modified", "승인된 계획·프로필이 바뀌었습니다. 승인된 프로필의 명령만 실행합니다.")
    pkg = package_scope(project)  # 검증은 증거 수집(승인 아님): 패키지 진행 중에는 모든 배치 검증을 패키지 기준으로 표시(전체 회귀). 취소되면 stale
    b = st["batches"].get(a.batch)
    if not b:
        block("unknown_batch", f"승인된 계획에 {a.batch}가 없습니다.")
    plan_batch = read_plan_batch(project, a.batch)
    _pending_block(design_info(project), b, plan_batch, a.batch, "검증", project)
    probe = b["status"] == "in_progress"
    lock = None
    if probe:
        lock = require_lock(project, a.batch, a.lock)
    elif b["status"] in ("implemented", "verify_failed", "stale", "verified", "approved", "imported"):
        if not (b.get("run") or {}).get("submitted"):
            block("not_implemented", f"{a.batch}에 구현 제출 기록이 없습니다. 구현 없이 검증 상태를 만들 수 없습니다.")
        held = read_lock(project)
        if held is not None:
            block("active_batch_exists", "다른 배치가 실행 중(잠금)입니다. 작업 중인 파일이 섞이지 않도록 끝난 뒤 검증합니다.", lock=held)
    else:
        block("not_verifiable", f"{a.batch} 상태가 {b['status']}입니다. 구현 중(in_progress)이거나 구현 완료 이후만 검증합니다.")
    steps = prof["verify"]["steps"]
    if a.steps:
        names = [x.strip() for x in a.steps.split(",") if x.strip()]
        unknown = [n for n in names if n not in {s["name"] for s in steps}]
        if unknown:
            block("unknown_step", f"프로필에 없는 단계: {', '.join(unknown)}")
        steps = [s for s in steps if s["name"] in names]
        if not probe:
            block("partial_final_verify", "최종 검증은 프로필의 모든 단계를 실행합니다(--steps는 구현 중 확인용).")
    if not steps:
        block("no_steps", "프로필에 검증 단계(verify.steps)가 없습니다.")
    avail = {x.strip() for x in (a.available or "").split(",") if x.strip()}
    rt = PV.runtime_config(project)
    if rt["errors"]:
        block("runtime_config_invalid", f"{PV.RUNTIME_REL} 형식 오류(실행 환경 설정 — 계획 승인과 무관)", errors=rt["errors"])
    interrupted = PV.mark_interrupted(project, a.batch)  # 이전 실행이 중단됐으면 표시만(상태·증거·승인은 그대로, 자동 재실행 없음)
    share = getattr(a, "share", "") or ""
    if share and not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", share):
        block("invalid_share", "--share는 회귀 실행 ID(영문·숫자·._-)입니다.")
    try:
        run = run_steps(project, prof, a.batch, steps, avail, int(prof["execution"]["step_timeout_seconds"]),
                        share_dir=f"{PV.SHARE_REL}/{share}" if share else None)
    except TimeoutError as e:
        emit({"ok": False, "error": "environment_busy", "message": f"{e}. 상태는 바뀌지 않았습니다.", "batch": a.batch}, 2)
    env_failed = [x for x in run["steps"] if x.get("status") == "env_failed"]
    if env_failed:
        # 실행 환경 실패(명령 없음·필수 서비스 사전 확인 실패)는 제품 검증 실패가 아님: 배치 상태·검증·승인·재시도 횟수·E3 이력을 바꾸지 않음
        emit({"ok": False, "error": "environment_failed", "batch": a.batch, "status": b["status"], "run_id": run["run_id"],
              "steps": {x["name"]: x.get("reason") for x in env_failed},
              "message": "검증 실행 환경이 준비되지 않았습니다. 기존 검증·승인 상태는 그대로입니다(재시도 횟수에도 넣지 않음). 환경을 복구한 뒤 다시 verify합니다."}, 2)
    hist = st.setdefault("case_history", {})
    update_history(hist, run, run["tree_after"], "probe" if probe else "final")
    mentioned = mentions_in_tests(project, prof)
    acs = list(plan_batch.get("acs") or [])
    legacy = ((b.get("run") or {}).get("submitted") or {}).get("kind") == "adopt"
    tgt = targets_for(project, st, prof, b, a.batch, pkg)
    ev = evaluate(acs, tgt, run, hist, mentioned, run["tree_after"], set(b.get("fi_accepted", {})), legacy, project)
    ok, reasons = batch_verdict(run, ev)
    # M3.5 정책: UI 흐름 배치에서만, 필수 브라우저 단계(pb-ui)가 not_run이면 그 사유로는 verify를 실패시키지 않고 browser_pending으로 남깁니다
    # (최종 UI 승인 차단). 비UI 배치의 필수 브라우저 단계 미실행은 M2 규칙대로 verify 실패, 선택 단계 미실행은 기록만.
    ui_on = _ui_active(project, a.batch, prof, plan_batch)
    ui_steps = {s["name"] for s in prof["verify"]["steps"] if UV.is_ui_step(s)}
    pending = [s["name"] for s in run["steps"] if s["name"] in ui_steps and s["status"] == "not_run" and not s.get("optional")] if ui_on else []
    if pending:
        reasons = [r for r in reasons if not any(r.startswith(f"검증 단계 {n}: not_run") for n in pending)]
        ok = not reasons
    ui = _ui_evaluate(project, st, prof, a.batch, b, run, ev) if ui_on else None
    if ui:  # M3.3·M3.4: 필수 상태 E2·브라우저 차단 항목·토큰 검사·UI Plan 검증
        reasons += ui["reasons"]
        ok = not reasons
    # 디자인 탐색 시안(design-explore/)은 제품 코드에 섞이지 않음: 배치 범위 파일의 명시적 참조·동일 파일 복사 차단(설계 D4, UI 여부와 무관)
    xf = batch_exploration_findings(project, plan_batch, prof)
    if xf:
        reasons += [f"[{x['kind']}] " + U.GD.message(x) for x in xf]
        ok = False
    summary = {"run_id": run["run_id"], "dir": run["dir"], "digest": run["digest"], "at": run["at"], "valid": run["valid"],
               **({"browser_pending": pending} if pending else {}),
               "steps": step_summary(run), "counts": {k: sum(1 for e in ev.values() if e["status"] == k) for k in
                                                     ("verified", "insufficient", "failing", "not_run", "untested", "invalid_run")}}
    # 다른 검증된 배치의 태그 테스트가 이번 실행에서 실패하면 회귀로 표시
    regressed = {}
    if run["valid"]:
        failed_acs = {x for s in run["steps"] for c in s.get("cases", []) if c["status"] in ("failed", "error") for x in c["acs"]}
        for oid, ob in st["batches"].items():
            if oid != a.batch and ob["status"] in DONE_STATES:
                hit = sorted(failed_acs & set(_plan_batches(project).get(oid, {}).get("acs") or []))
                if hit:
                    if ob["status"] == "approved":
                        _invalidate_approval(ob, f"회귀: {a.batch} 실행에서 {', '.join(hit)} 실패")
                    ob["status"] = "stale"
                    ob["verification"].update(stale_reason=f"회귀: {a.batch} 검증 실행에서 {', '.join(hit)} 테스트 실패", stale_at=now())
                    add_history(st, "batch", "regressed", None, f"{oid}: {', '.join(hit)}")
                    regressed[oid] = hit
    out = {"ok": True, "batch": a.batch, "mode": "probe" if probe else "final", "run": {k: summary[k] for k in ("run_id", "valid", "steps")},
           "acs": ev, "counts": summary["counts"], "regressed_batches": regressed,
           **({"shared_steps": {x["name"]: x["shared_from"] for x in run["steps"] if x.get("shared_from")}}
              if any(x.get("shared_from") for x in run["steps"]) else {}),
           **({"interrupted_runs": interrupted} if interrupted else {})}
    if ui:
        out["ui"] = _ui_compact(ui)
    if pending:
        out["browser"] = "browser_pending"
        out["browser_pending"] = {"steps": pending, "note": "필수 브라우저 검증이 실행되지 않았습니다. 다른 검증이 통과하면 verify는 끝나지만 최종 UI 승인은 막힙니다."}
    limit = prof["execution"]["max_retries"]
    # 구현 중 확인 실행(probe, 의도적인 실패 우선 테스트 포함)은 최종 검증 재시도 횟수와 따로 셉니다(probe 실패로 배치가 failed가 되지 않음)
    att = b["run"]["attempts"].setdefault("probe" if probe else "verify", {"consecutive_failures": 0, "total": 0, "last": None})
    att["total"] += 1
    att["last"] = {"at": now(), "run_id": run["run_id"], "ok": ok}
    att["consecutive_failures"] = 0 if ok else att["consecutive_failures"] + 1
    if probe:
        b["run"].setdefault("probes", []).append({k: summary[k] for k in ("run_id", "dir", "digest", "at", "valid", "counts")} | {"ok": ok})
        out["note"] = "구현 중 확인 실행입니다(배치 상태는 바뀌지 않음, 최종 검증 재시도 횟수에 넣지 않음). 결과는 실패→통과(E3) 이력에 쓰입니다."
        heartbeat(project, lock)
    else:
        pbm = plan_batch
        case_files = sorted({c.get("file") for s in run["steps"] for c in s.get("cases", []) if c.get("file") and set(c["acs"]) & set(acs)
                             and (project / c["file"]).is_file()})
        # 검증 범위 고정(pb-scope/v2): 제품 범위만 해시(생성 산출물·다른 엔진 기록·ignore 규칙 파일은 각 책임 영역이 판정)
        sbasis, sc_tree, sc_deps = SC.make_basis(project, prof, pbm, b, case_files, "native", run["deps_tree"])
        prev_status, prev_scope = b["status"], SC.identity(b.get("verification") or {})
        b["verification"] = summary | {"evaluation": ev, "reasons": reasons, "code_tree": run["tree_after"], "case_files": case_files,
                                       "scope_tree": sc_tree, "scope_basis": sbasis, "deps": sc_deps,
                                       "targets": tgt, "design_amendments": len(design_chain_raw(project)),
                                       **({"package": pkg["id"]} if pkg else {})}
        if ui:
            ui["evidence_digest_scoped"] = UV.scoped_evidence_digest(ui, b["verification"]["scope_tree"])
            b["verification"]["ui"] = ui
        prev_ui = next((x.get("ui") for x in reversed(b.get("approvals") or []) if x.get("valid")), None)
        # 같은 UI 증거: 전체 digest가 같거나, 승인 기록에 배치 범위 digest가 있고 그것이 같음(다른 배치 코드만 바뀐 재검증은 승인 유지)
        same_ui = not ui or (prev_ui is not None and (prev_ui.get("evidence_digest") == ui.get("evidence_digest")
                                                      or (prev_ui.get("evidence_digest_scoped") is not None
                                                          and prev_ui.get("evidence_digest_scoped") == ui.get("evidence_digest_scoped")))
                             and not (ui.get("browser") or {}).get("status") == "browser_pending")
        if ok:  # 승인 근거 증거(실패·통과 쌍)를 일반 이력과 따로 고정(HISTORY_KEEP로 잘려도 유지, 무효화 규칙은 그대로)
            pinned = pin_evidence(hist, ev, run, now())
            if pinned:
                b["verification"]["pinned_evidence"] = pinned
        if ok and prev_status == "approved" and prev_scope == SC.identity(b["verification"]) and same_ui:
            b["status"] = "approved"  # 같은 코드·같은 UI 증거로 다시 검증: 최종 승인 유지
        elif ok:
            if prev_status == "approved":
                _invalidate_approval(b, "재검증 결과 기준이 바뀜(다시 승인 필요)")
            b["status"] = "verified"
        elif att["consecutive_failures"] >= limit:
            b["status"] = "failed"
            b["run"]["failure"] = {"at": now(), "step": "verify", "attempts": att["consecutive_failures"], "reason": "최종 검증 연속 실패 한도 초과",
                                   "reasons": reasons[:10], "run_id": run["run_id"]}
        else:
            if prev_status == "approved":
                _invalidate_approval(b, "재검증 실패")
            b["status"] = "verify_failed"
        add_history(st, "batch", "verified" if ok else "verify_failed", None, f"{a.batch}: " + ("필수 AC 검증 완료" if ok else "; ".join(reasons)[:300]))
        out.update(status=b["status"], reasons=reasons)
        if not ok:
            out["next"] = ("재시도 한도 초과: 사용자 결정 후 resume --retry-failed --note" if b["status"] == "failed"
                           else "원인을 고치려면 resume --batch로 다시 열어 수정 → batch-submit → verify")
    save_state(project, st)
    cleanup = auto_prune(project, st, [a.batch])
    if cleanup:
        out["artifact_cleanup"] = cleanup
    emit(out, 0 if (ok or probe) else 2)


def cmd_progress(a) -> None:
    """검증 진행 확인(읽기 전용): 실행 중인 검증(배치·단계 n/전체·경과 시간)과 중단된 실행. 상태를 바꾸지 않습니다."""
    project = project_of(a)
    runs = PV.running_runs(project)
    emit({"ok": True, "running": [r for r in runs if r["state"] == "running"], "interrupted": [r for r in runs if r["state"] == "interrupted"],
          "note": "중단된 실행은 증거로 쓰이지 않았고 배치 상태·승인도 바뀌지 않았습니다. 다음 verify가 INTERRUPTED로 표시합니다(자동 재실행 없음)."})


def _evidence_refs(project: Path, st: dict) -> tuple[set[str], set[str]]:
    """보존해야 할 실행 ID와 내용 주소 사본(blob): 현재 검증·승인·재시도 기록·실패 기록·E3 이력과 고정 증거(pinned).
    구현 중 확인 실행(probe)은 배치가 검증 완료(verified·approved) 전일 때만 보존합니다 — 그 뒤에는 E3 이력·고정 증거가 가리키는
    실행만 근거이고, 나머지 확인 실행은 중간 산출물입니다(실패한 것은 최근 keep_failed개를 디버깅용으로 남김)."""
    runs: set[str] = set()
    blobs: set[str] = set()
    for b in (st.get("batches") or {}).values():
        v = b.get("verification") or {}
        runs.add(v.get("run_id"))
        runs |= {x.get("run_id") for x in b.get("approvals") or []}
        r = b.get("run") or {}
        if b.get("status") not in DONE_STATES:
            runs |= {x.get("run_id") for x in r.get("probes") or []}
        runs |= {((x or {}).get("last") or {}).get("run_id") for x in (r.get("attempts") or {}).values()}
        runs.add((r.get("failure") or {}).get("run_id"))
    for h in (st.get("case_history") or {}).values():
        recs = list(h.get("records") or []) + [x for pn in h.get("pinned") or [] for x in (pn.get("red"), pn.get("green")) if x]
        for x in recs:
            runs.add(x.get("run"))
            if x.get("test_copy"):
                blobs.add(x["test_copy"])
    runs.discard(None)
    return runs, blobs


def _run_failed(d: Path) -> bool:
    """디버깅 보존 규칙을 적용할 실패 실행: run.json 없음(중단·기록 전 종료)·무효 실행·통과하지 않은 단계가 있음·중단 표시."""
    if (d / "INTERRUPTED.json").exists() or (d / "RUNNING.json").exists():
        return True
    try:
        body = json.loads((d / "run.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return True
    return not body.get("valid", False) or any((x or {}).get("status") not in ("passed", "skipped", "not_applicable") for x in body.get("steps") or [])


def prune_evidence(project: Path, st: dict, apply: bool, batches: list[str] | None = None, auto: bool = False) -> dict:
    """대체된 검증 실행 증거 정리(evidence-prune과 자동 정리가 함께 씀). 지우지 않는 것:
    - 현재 검증·승인·확인 실행·재시도 기록·실패 기록이 가리키는 실행, E3 이력과 고정 증거(pinned)의 실행·테스트 사본,
      그 실행이 공유 결과로 가리키는 다른 실행, 실행 중인 실행(프로세스 확인)
    - 배치별 가장 최근 실패 실행 keep_failed개(디버깅 자료, [retention] keep_failed, 기본 2) — 중단된 실행도 실패로 셉니다
    - 그 배치의 가장 최근 기록보다 새 실행 중 마지막 활동이 유예 시간(10분) 안인 것(기록 직전 실행)
    batches를 주면 그 배치 폴더의 실행만 지웁니다(사본·공유 결과는 전체 정리 때만, 실행 중인 실행이 없을 때만).
    삭제는 증거 폴더 안·Git 인덱스에 없는 파일만, 실패는 예외 대신 결과(failed)로 돌려줍니다(다시 실행하면 재시도)."""
    import time as _t
    sett = TP.retention_settings(project)
    keep_runs, keep_blobs = _evidence_refs(project, st)
    ev_root = project / PV.EVIDENCE_REL
    run_dirs = {p.name: p for p in ev_root.glob("*/runs/*") if p.is_dir() and not p.is_symlink()}
    keep_dirs = {run_dirs[r] for r in keep_runs if r in run_dirs}
    recorded = set(keep_dirs)  # 상태 파일에 기록된 실행(가장 최근 기록 판단 기준 — 실행 중 실행은 제외)
    live = PV.running_runs(project)
    keep_dirs |= {project / r["run_dir"] for r in live if r["state"] == "running"}
    reasons: dict[str, str] = {}
    now_ts = _t.time()
    by_batch: dict[str, list[Path]] = {}
    for d in run_dirs.values():
        by_batch.setdefault(d.parent.parent.name, []).append(d)
    for bid, ds in by_batch.items():
        newest_ref = max((d.name for d in ds if d in recorded), default=None)
        failed = []
        for d in sorted(ds, key=lambda x: x.name, reverse=True):
            if d in keep_dirs:
                continue
            if (newest_ref is None or d.name > newest_ref) and now_ts - TP.last_activity(d) < TP.GRACE_SECONDS:
                keep_dirs.add(d)
                reasons[d.name] = "pending_record"
            elif _run_failed(d):
                failed.append(d)
        for d in failed[:sett["keep_failed"]]:
            keep_dirs.add(d)
            reasons[d.name] = "recent_failure"
    changed = True
    while changed:  # 보존 실행이 공유 결과(다른 실행의 리포트·로그)나 사본을 가리키면 그것도 보존
        changed = False
        for d in list(keep_dirs):
            try:
                body = json.loads((d / "run.json").read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            for stp in body.get("steps") or []:
                for ref in [stp.get("log"), (stp.get("report") or {}).get("path")] + [c.get("test_copy") for c in stp.get("cases") or []]:
                    if not ref:
                        continue
                    if ref.startswith(PV.BLOBS_REL + "/"):
                        keep_blobs.add(ref)
                    m = re.match(rf"{re.escape(PV.EVIDENCE_REL)}/[^/]+/runs/([^/]+)/", ref)
                    if m and m.group(1) in run_dirs and run_dirs[m.group(1)] not in keep_dirs:
                        keep_dirs.add(run_dirs[m.group(1)])
                        changed = True
    try:  # 검증이 유효한 배치의 범위가 읽는 경로가 있는 실행은 보존(지우면 그 배치 검증이 무효). 확인 실패 = 아무것도 지우지 않음
        srefs = {f for x in scope_refs(project, st, prefix=PV.EVIDENCE_REL + "/").values() for f in x["paths"]}
    except Exception as e:  # noqa: BLE001 — fail-closed
        return {"ok": False, "applied": False, "error": "scope_refs_unavailable", "message": f"Build 검증 범위를 확인할 수 없어 정리하지 않습니다: {type(e).__name__}",
                "remove": {"runs": [], "runs_count": 0, "blobs": 0, "shared_sets": 0}, "bytes": {"remove": 0, "keep_runs": 0}, "kept_runs": len(keep_dirs),
                "kept_reasons": {}, "keep_failed": sett["keep_failed"], "failed": []}
    for d in run_dirs.values():
        rel = str(d.relative_to(project)) + "/"
        if d not in keep_dirs and any(r.startswith(rel) for r in srefs):
            keep_dirs.add(d)
            reasons[d.name] = "build_scope"
    scoped = batches is not None
    drop = sorted(d for d in run_dirs.values() if d not in keep_dirs and (not scoped or d.parent.parent.name in batches))
    full_ok = not scoped and not any(r["state"] == "running" for r in live)
    blob_drop = sorted(p for p in (project / PV.BLOBS_REL).glob("*") if str(p.relative_to(project)) not in keep_blobs
                       and not any(r == str(p.relative_to(project)) or r.startswith(str(p.relative_to(project)) + "/") for r in srefs)) if full_ok else []
    shared_drop = sorted(p for p in (project / PV.SHARE_REL).glob("*") if p.is_dir()
                         and not any(r.startswith(str(p.relative_to(project)) + "/") for r in srefs)) if full_ok else []
    total = sum(TP.tree_size(x) for x in drop + blob_drop + shared_drop)
    kept = sum(TP.tree_size(x) for x in keep_dirs if not scoped or x.parent.parent.name in batches)
    out = {"ok": True, "applied": bool(apply), "scope": batches or "all",
           "remove": {"runs": [str(x.relative_to(project)) for x in drop][:200], "runs_count": len(drop), "blobs": len(blob_drop), "shared_sets": len(shared_drop)},
           "bytes": {"remove": total, "keep_runs": kept}, "kept_runs": len(keep_dirs),
           "kept_reasons": {k: v for k, v in reasons.items() if not scoped or run_dirs[k].parent.parent.name in batches},
           "keep_failed": sett["keep_failed"]}
    if apply and (drop or blob_drop or shared_drop):
        res = TP.merge_results([TP.safe_remove(project, x, ev_root) for x in drop + blob_drop + shared_drop])
        out.update(bytes_removed=res["bytes"], failed=res["failed"][:50], skipped_tracked=res["skipped_tracked"])
        TP.log_cleanup(project, {"kind": "build_evidence", "auto": auto, "scope": batches or "all", "runs": len(drop), "blobs": len(blob_drop),
                                 "shared": len(shared_drop), "bytes": res["bytes"], "failed": res["failed"][:20]})
    return out


def auto_prune(project: Path, st: dict, batches: list[str] | None) -> dict | None:
    """상태 저장 뒤 자동 정리([retention] auto, 기본 켜짐). 정리 실패는 경고로만 돌려주고 이미 저장된 검증·승인 결과를 바꾸지 않습니다.
    build.json은 쓰지 않습니다(정리 기록은 저장소 밖 CLEANUP.jsonl). 정리할 것이 없으면 None."""
    try:
        if not TP.retention_settings(project)["auto"]:
            return None
        r = prune_evidence(project, st, True, batches, auto=True)
    except Exception as e:  # noqa: BLE001 — 정리 실패 격리
        return {"warning": "artifact_cleanup_failed", "error": f"{type(e).__name__}: {e}"[:200], "retry": "다음 verify·approve 또는 evidence-prune --apply"}
    if not (r["remove"]["runs_count"] or r["remove"]["blobs"] or r["remove"]["shared_sets"] or r.get("failed")):
        return None
    out = {"removed_runs": r["remove"]["runs_count"], "blobs": r["remove"]["blobs"], "bytes_removed": r.get("bytes_removed", 0)}
    if r.get("failed"):
        out |= {"warning": "artifact_cleanup_partial", "failed": r["failed"][:5], "retry": "다음 정리 때 다시 시도합니다"}
    return out


def cmd_evidence_prune(a) -> None:
    """대체된 검증 실행 증거 정리(기본: 계획만 보여 줌, --apply일 때만 지움). 보존 규칙은 prune_evidence를 봅니다.
    verify·approve·package-finalize 뒤에는 같은 규칙의 자동 정리가 실행됩니다([retention] auto=false면 끔)."""
    project = project_of(a)
    st = require_state(project)
    out = prune_evidence(project, st, bool(a.apply), [a.batch] if getattr(a, "batch", None) else None)
    if not out.get("ok", True):
        emit(out, 2)
    if a.apply:
        add_history(st, "build", "evidence_pruned", None, f"대체된 실행 {out['remove']['runs_count']}개·사본 {out['remove']['blobs']}개 정리"
                                                           f"({out.get('bytes_removed', 0)} bytes), 보존 {out['kept_runs']}개")
        save_state(project, st)
    else:
        out["next"] = "목록을 확인한 뒤 evidence-prune --apply로 정리합니다(승인·E3 근거 실행·최근 실패 실행은 대상이 아님)"
    emit(out, 0 if not out.get("failed") else 2)


def cmd_ac_report(a) -> None:
    """검증 결과를 AC별로 보고(읽기 전용). 증거가 무효가 되었으면 함께 표시합니다."""
    project = project_of(a)
    st = require_state(project)
    prof = profile_or_block(project)
    pbs = _plan_batches(project)
    targets = [a.batch] if a.batch else list(st["batches"])
    out = {"ok": True, "batches": {}}
    for bid in targets:
        b = st["batches"].get(bid)
        if not b:
            block("unknown_batch", f"{bid}가 없습니다.")
        v = b.get("verification")
        rec = {"status": b["status"], "freshness_problem": freshness(project, prof, bid, b, pbs.get(bid))}
        if v:
            rec.update(run_id=v["run_id"], at=v["at"], valid=v["valid"], counts=v["counts"], reasons=v.get("reasons"),
                       stale_reason=v.get("stale_reason"),
                       acs={k: {x: e.get(x) for x in ("status", "level", "target", "reason", "evidence")} for k, e in v["evaluation"].items()})
        else:
            rec["acs"] = {k: {"status": "not_verified", "target": t, "reason": "검증 실행 없음"} for k, t in effective_targets(b).items()}
        if b.get("target_overrides"):
            rec["target_overrides"] = b["target_overrides"]
        if b.get("approvals"):
            rec["approvals"] = [{k: x.get(k) for k in ("at", "statement", "run_id", "valid")} for x in b["approvals"]]
        if v and v.get("ui"):  # M3.3·M3.4 요약(AC 판정은 위 그대로)
            ui = v["ui"]
            rec["ui"] = {"states": ui.get("counts"), "browser": (ui.get("browser") or {}).get("status"),
                         "final_approval_blockers": ui.get("final_approval_blockers"), "ac_links": ui.get("ac_links")}
        ems = [m for m in b.get("manual_evidence") or [] if m["targets"]["acs"]]
        if ems:
            rec["manual"] = [{"id": m["id"], "acs": m["targets"]["acs"], "result": m["result"], "revoked": bool(m.get("revoked")),
                              "note": "수동 증거(EM) — AC 판정에는 반영하지 않음"} for m in ems]
        out["batches"][bid] = rec
    emit(out)


def _csv(s: str | None) -> list[str]:
    return [x.strip() for x in (s or "").split(",") if x.strip()]


def policy_block(project: Path, bid: str, action: str) -> None:
    items = L.blocking_for(L.load(project), bid, _plan_batches(project))
    if items:
        block("blocked_by_policy", f"{bid}에 영향을 주는 미해결 차단 정책이 있어 {action}할 수 없습니다. 사용자 결정(decide) 후 진행합니다.",
              items=[{"id": i["id"], "type": i["type"], "title": i["title"]} for i in items])


def cmd_ledger(a) -> None:
    project = project_of(a)
    st = require_state(project)
    d = L.load(project)
    pbs = _plan_batches(project)
    if a.action == "add":
        if not a.title:
            block("invalid_arguments", "--title이 필요합니다.")
        docs = _csv(a.docs)
        for doc in docs:
            if not (project / doc).exists():
                block("invalid_doc", f"관련 문서가 없습니다: {doc}")
        unknown = [b for b in _csv(a.batches) if b not in st["batches"]]
        if unknown:
            block("unknown_batch", f"승인된 계획에 없는 배치: {', '.join(unknown)}")
        it = L.add_item(d, a.type, a.title, a.desc or "", blocking=a.blocking, batches=_csv(a.batches), acs=_csv(a.acs), docs=docs,
                        category=a.category or None, provisional=a.provisional or None, rationale=a.rationale or "", classified_by=a.by or "claude",
                        source={"kind": "manual"})
        L.save(project, d)
        emit({"ok": True, "item": it, "affected_batches": L.affected_batches(it, pbs),
              "note": "차단 정책이면 영향 배치의 시작·최종 승인이 막히고, 실행 중 배치는 다음 체크포인트에서 멈춥니다." if it["blocking"] else "차단 정책이 아닙니다(기록·추적용)."})
    if a.action == "dismiss":
        it = L.find(d, a.id)
        if not (a.note or "").strip() or not (a.reason or "").strip():
            block("approval_statement_required", "항목 기각은 사유(--reason)와 사용자 확인 문장(--note)이 필요합니다.")
        it["history"].append({"at": now(), "event": "dismissed", "from": it["status"], "reason": a.reason.strip(), "statement": a.note.strip()})
        it["status"] = "dismissed"
        L.save(project, d)
        emit({"ok": True, "id": it["id"], "status": "dismissed"})
    if a.action == "sync":
        emit(ledger_sync(project, st, d, pbs))
    items = d["items"]
    if a.type:
        items = [i for i in items if i["type"] == a.type]
    if a.status:
        items = [i for i in items if i["status"] == a.status]
    if a.batch:
        items = [i for i in items if a.batch in L.affected_batches(i, pbs)]
    emit({"ok": True, "counts": {t: sum(1 for i in d["items"] if i["type"] == t and i["status"] == "open") for t in L.TYPES},
          "blocking_open": [i["id"] for i in d["items"] if i["blocking"] and i["status"] == "open"],
          "items": [{k: i.get(k) for k in ("id", "type", "status", "blocking", "title", "related", "provisional")}
                    | {"affected_batches": L.affected_batches(i, pbs), "decisions": len(i["decisions"])} for i in items],
          "proposals": [{k: p[k] for k in ("id", "item", "doc", "status")} for p in d["proposals"]]})


def ledger_sync(project: Path, st: dict, d: dict, pbs: dict) -> dict:
    """검증 결과의 증거 부족(evidence_gap), 사용자 승인된 목표 변경·결함 주입 인정(target_change), 코드의 TODO(POL)을 원장으로 가져옵니다.
    이미 있는 항목은 다시 만들지 않고, 증거가 채워진 evidence_gap은 닫습니다(이력 남김)."""
    added, closed = [], []
    prof, _ = load_profile(project)
    for bid, b in st["batches"].items():
        ev = (b.get("verification") or {}).get("evaluation") or {}
        for ac, e in ev.items():
            key = {"kind": "verification", "batch": bid, "ac": ac}
            existing = next((i for i in d["items"] if i["type"] == "evidence_gap" and i["source"] == key and i["status"] == "open"), None)
            if e["status"] == "verified":
                if existing:
                    existing["history"].append({"at": now(), "event": "closed", "reason": f"검증 충족({e.get('level')}) — run {b['verification']['run_id']}"})
                    existing["status"] = "closed"
                    closed.append(existing["id"])
                continue
            if existing:
                continue
            it = L.add_item(d, "evidence_gap", f"{ac} 검증 증거 부족({e['status']}, {e.get('level')}/{e.get('target')})", e.get("reason") or "",
                            batches=[bid], acs=[ac], source=key, classified_by="product-build verify",
                            rationale="검증 상태(verify_failed 등)가 이미 진행을 막으므로 차단 정책이 아님")
            added.append(it["id"])
        for i, o in enumerate(b.get("target_overrides", [])):
            key = {"kind": "target_override", "batch": bid, "index": i}
            if not any(x["source"] == key for x in d["items"]):
                it = L.add_item(d, "target_change", f"{o['ac']} 목표 변경 {o['from']}→{o['to']}", o["reason"], batches=[bid], acs=[o["ac"]], source=key,
                                status="decided", classified_by="product-build target",
                                decided={"seq": 1, "decision": f"목표 {o['from']}→{o['to']}", "statement": o["statement"], "decided_by": "user", "at": o["at"]})
                added.append(it["id"])
        for ac, f in (b.get("fi_accepted") or {}).items():
            key = {"kind": "fault_injection_accepted", "batch": bid, "ac": ac}
            if not any(x["source"] == key for x in d["items"]):
                it = L.add_item(d, "target_change", f"{ac} 결함 주입 증거 인정", "실제 결함 수정 이력이 아닌 결함 주입 증거로 목표 E3 충족을 인정",
                                batches=[bid], acs=[ac], source=key, status="decided", classified_by="product-build accept-fault-injection",
                                decided={"seq": 1, "decision": "결함 주입 증거 인정", "statement": f["statement"], "decided_by": "user", "at": f["at"]})
                added.append(it["id"])
    roots = sorted(set((prof["paths"].get("source") or []) + (prof["paths"].get("tests") or [])))
    files = iter_source(project, roots or None, prof["paths"].get("exclude"))
    for m in L.scan_todo_pol(project, files):
        if m["ref"]:
            it = next((x for x in d["items"] if x["id"] == m["ref"]), None)
            if it and not any(h.get("event") == "code_marker" and h.get("file") == m["file"] for h in it["history"]):
                it["history"].append({"at": now(), "event": "code_marker", "file": m["file"], "line": m["line"]})
            continue
        key = {"kind": "todo_pol", "file": m["file"], "text": m["text"]}
        if not any(x["source"] == key for x in d["items"]):
            owner = [bid for bid, pb in pbs.items() if in_patterns(m["file"], list((pb.get("paths") or {}).get("allow") or []))]
            it = L.add_item(d, "policy", f"코드 임시값: {m['text'][:60] or m['file']}", f"{m['file']}:{m['line']} TODO(POL)", batches=owner,
                            provisional=m["text"], source=key, classified_by="product-build sync",
                            rationale="구현 중 남긴 임시값 표시(되돌리기 쉬운 값) → 기본은 비차단, 사용자 결정 대상")
            added.append(it["id"])
    L.save(project, d)
    return {"ok": True, "added": added, "closed": closed, "open": {t: sum(1 for i in d["items"] if i["type"] == t and i["status"] == "open") for t in L.TYPES}}


def decision_preview(project: Path, st: dict, it: dict, pbs: dict) -> dict:
    bs = L.affected_batches(it, pbs)
    return {"id": it["id"], "type": it["type"], "title": it["title"], "description": it["description"], "blocking": it["blocking"],
            "provisional": it.get("provisional"), "previous_decisions": it["decisions"],
            "affected_batches": {x: {"status": st["batches"].get(x, {}).get("status"),
                                     "after_decision": ("재검증 필요(stale)·최종 승인 무효 표시" if st["batches"].get(x, {}).get("status") in DONE_STATES
                                                        else "변화 없음(검증 때 반영)")} for x in bs},
            "acs": it["related"]["acs"], "docs": it["related"]["docs"],
            "doc_proposal_hint": "결정이 기획·UX Spec·AC·구현 계획을 바꿔야 하면 --propose '<문서경로>::<변경 내용>'으로 변경 제안을 만듭니다(원본은 바로 고치지 않음)."}


def cmd_decide(a) -> None:
    """미결정 항목 조회·영향 미리보기·사용자 결정 기록. 결정은 사용자 원문(--note)과 --confirm이 있어야 기록합니다(추측 승인 없음)."""
    project = project_of(a)
    st = require_state(project)
    d = L.load(project)
    pbs = _plan_batches(project)
    if not a.id:
        need = [i for i in d["items"] if i["type"] in ("policy", "deviation") and i["status"] == "open"]
        emit({"ok": True, "open": [decision_preview(project, st, i, pbs) for i in need],
              "note": "결정이 필요한 항목입니다(정책 미결정·구현 편차). 검증 증거 부족은 결정 대상이 아니라 테스트·구현으로 해결합니다."})
    it = L.find(d, a.id)
    if it["type"] not in ("policy", "deviation"):
        block("not_decidable", f"{it['id']}는 {it['type']} 항목입니다. 사용자 결정 대상은 정책 미결정·구현 편차입니다"
              + ("(검증 증거 부족은 테스트·구현으로 해결)" if it["type"] == "evidence_gap" else ""))
    preview = decision_preview(project, st, it, pbs)
    if not (a.decision and (a.note or "").strip() and a.confirm):
        emit({"ok": True, "status": "preview", "item": preview,
              "message": "영향을 사용자에게 보여 주고 명시적 결정을 받은 뒤 --decision '<결정 내용>' --note '<사용자 원문>' --confirm으로 기록합니다."})
    if it["status"] == "dismissed":
        block("dismissed", f"{it['id']}는 기각된 항목입니다.")
    seq = len(it["decisions"]) + 1
    effects = {"stale": [], "proposals": []}
    for x in L.affected_batches(it, pbs):
        b = st["batches"].get(x)
        if b and b["status"] in DONE_STATES:
            if b["status"] == "approved":
                _invalidate_approval(b, f"{it['id']} 결정 반영")
            b["status"] = "stale"
            b["verification"].update(stale_reason=f"{it['id']} 결정 반영 — 관련 AC 재검증 필요", stale_at=now())
            effects["stale"].append(x)
    for spec in a.propose or []:
        doc, sep, change = spec.partition("::")
        if not sep or not change.strip():
            block("invalid_arguments", "--propose는 '<문서경로>::<변경 내용>' 형식입니다.")
        pr = L.add_proposal(d, project, it["id"], doc.strip(), change, {"plan_revision": st["plan"]["revision"]})
        effects["proposals"].append(pr["id"])
    rec = {"seq": seq, "decision": a.decision.strip(), "statement": a.note.strip(), "decided_by": "user", "at": now(), "effects": effects}
    if it["decisions"]:
        rec["supersedes"] = it["decisions"][-1]["seq"]
    it["decisions"].append(rec)
    it["history"].append({"at": now(), "event": "decided" if seq == 1 else "decision_changed", "seq": seq})
    it["status"] = "decided"
    d["history"].append({"at": now(), "event": "decided", "id": it["id"], "note": a.decision.strip()[:120]})
    for x in effects["stale"]:
        add_history(st, "batch", "stale", None, f"{x}: {it['id']} 결정 반영")
    L.save(project, d)
    save_state(project, st)
    emit({"ok": True, "id": it["id"], "status": "decided", "decision": rec, "reverify": effects["stale"], "proposals": effects["proposals"],
          "note": "결정으로 차단이 풀려도 영향 배치의 재검증·최종 승인은 다시 거칩니다. 문서 변경은 제안으로만 만들었습니다(원본 미수정)."})


def cmd_doc_proposal(a) -> None:
    project = project_of(a)
    st = require_state(project)
    d = L.load(project)
    if a.action == "list":
        emit({"ok": True, "proposals": d["proposals"]})
    pr = next((p for p in d["proposals"] if p["id"] == a.id), None)
    if not pr:
        block("unknown_proposal", f"{a.id} 문서 변경 제안이 없습니다.")
    if a.action in ("approve", "reject"):
        if not (a.note or "").strip():
            block("approval_statement_required", "문서 변경 승인·거절은 사용자 문장(--note)이 필요합니다.")
        if pr["status"] != "proposed":
            block("invalid_state", f"{pr['id']} 상태가 {pr['status']}입니다.")
        pr["approvals"].append({"at": now(), "statement": a.note.strip(), "action": a.action})
        pr["status"] = "approved" if a.action == "approve" else "rejected"
        pr["history"].append({"at": now(), "event": pr["status"]})
        L.save(project, d)
        how = {"planning": "/product-start 재검토(T9)로 기획 문서를 개정·재승인", "ux_spec": "/product-design reopen --stage ux_spec으로 개정·재승인",
               "build_plan": "reopen plan → 계획 수정 → submit plan → 사용자 승인"}[pr["kind"]]
        emit({"ok": True, "id": pr["id"], "status": pr["status"],
              "next": (f"승인된 변경은 소유 Skill이 적용합니다: {how}. 적용 뒤 doc-proposal apply-check --id {pr['id']}") if pr["status"] == "approved" else "거절 기록"})
    if a.action == "apply-check":
        if pr["status"] != "approved":
            block("not_approved", f"{pr['id']}는 사용자 승인된 제안이 아닙니다(현재: {pr['status']}). 승인과 적용은 별개입니다.")
        cur = sha_file(project / pr["doc"])
        if cur == pr["base"]["sha256"]:
            block("not_applied", f"{pr['doc']}가 아직 바뀌지 않았습니다.")
        if pr["kind"] == "planning":
            g = planning_gate(project)
            ok, why = g["ok"], g.get("message")
        elif pr["kind"] == "ux_spec":
            di = design_info(project)
            ok, why = di["level"] in ("L2", "L3"), di.get("reason")
        else:
            ok = st["plan"]["status"] == "approved" and st["plan"]["revision"] > pr["base"].get("plan_revision", 0)
            why = "계획이 다시 제출·승인되지 않았습니다"
        if not ok:
            block("not_reapproved", f"{pr['doc']}가 바뀌었지만 소유 Skill의 재승인이 확인되지 않았습니다: {why}")
        pr["status"] = "applied"
        pr["applied"] = {"at": now(), "sha256": cur}
        pr["history"].append({"at": now(), "event": "applied"})
        L.save(project, d)
        emit({"ok": True, "id": pr["id"], "status": "applied",
              "note": "적용 확인. 기획·UX Spec이 바뀌었으면 check가 구현 계획을 outdated로 표시하고, 관련 배치는 재검증·재승인을 거칩니다."})


# ---------------------------------------------------------------- M3.1 UI 대응표·토큰 / M3.2 UI Brief·UI Plan
def _ui_ctx(project: Path, plan_required: bool = False):
    prof = profile_or_block(project, required=False)
    uprof, probs = U.ui_profile(prof)
    if probs:
        block("profile_invalid", f"{PROFILE_REL}의 [ui]에 문제가 있습니다.", problems=probs)
    return prof, uprof, read_plan(project, required=plan_required)


def cmd_ui_map(a) -> None:
    project = project_of(a)
    require_planning(project)
    st = load_state(project)
    prof, uprof, plan = _ui_ctx(project)
    umap = U.load_map(project)
    if a.action == "candidates":
        emit({"ok": True, **U.candidates(project, prof, uprof, umap)})
    if a.action in ("show", "check"):
        if umap is None:
            emit({"ok": True, "exists": False, "path": U.UI_MAP_REL,
                  "note": "대응표가 없습니다. 기존 부품이 있으면 ui-map candidates → 사용자 확인 → ui-map register, 새 프로젝트는 B0 배치가 만든 뒤 register --source built"})
        r = U.map_problems(project, umap, plan, st, a.batch, U.code_exts(uprof))
        emit({"ok": r["ok"], "path": U.UI_MAP_REL, **r, **({"map": umap} if a.action == "show" else {})}, 0 if r["ok"] else 2)
    umap = umap or U.empty_map()
    cmps04 = U.uisys_cmps(project)
    note = (a.note or "").strip()
    if a.action == "register":
        if not a.cmp or a.cmp not in cmps04:
            block("unknown_cmp", f"{a.cmp}는 승인된 04 문서의 컴포넌트가 아닙니다.")
        if a.source not in U.SOURCES:
            block("invalid_arguments", f"--source는 {'/'.join(U.SOURCES)} 중 하나입니다.")
        if not a.export:
            block("invalid_arguments", "--export(코드에서 쓰는 이름)가 필요합니다.")
        if a.cmp in umap["components"] and not a.replace:
            block("already_mapped", f"{a.cmp}는 이미 대응되어 있습니다. 바꾸려면 --replace --note(사용자 문장)를 씁니다.", current=umap["components"][a.cmp])
        if a.replace and not note:
            block("approval_statement_required", "기존 대응을 바꾸려면 사용자 문장(--note)이 필요합니다.")
        entry = {"source": a.source, "export": a.export, "registered_at": now()}
        if a.source == "library":
            if not a.package:
                block("invalid_arguments", "library 부품은 --package(라이브러리 이름)가 필요합니다.")
            entry["package"] = a.package
            if a.path:
                entry["path"] = a.path
        else:
            if not a.path or U.bad_path(a.path):
                block("invalid_arguments", "--path(저장소 안 상대 경로)가 필요합니다.")
            entry["path"] = a.path
        if a.path and U.is_preview(a.path):
            block("preview_reuse", "디자인 프리뷰 코드는 제품 부품으로 등록할 수 없습니다(시각 참고만).")
        if a.path and is_protected(a.path):
            block("protected_path", f"{a.path}는 다른 Skill의 보호 경로입니다.")
        if a.path and not (project / a.path).is_file():
            block("path_missing", f"{a.path}가 없습니다. 부품을 만든 뒤 등록합니다.")
        if a.path and not U.export_found(project, a.path, a.export):
            block("export_not_found", f"{a.path}에서 {a.export}를 찾을 수 없습니다.")
        if a.source in ("existing", "library"):
            if not note:
                block("approval_statement_required", "기존·라이브러리 부품 재사용 등록은 사용자 확인 문장(--note)이 필요합니다(scan 후보는 후보일 뿐).")
        else:
            if not plan or not (st and st["plan"]["status"] == "approved"):
                block("plan_not_approved", "built 등록은 승인된 계획의 배치가 만든 부품만 할 수 있습니다.")
            b = U.batches_by_id(plan).get(a.batch or "")
            if not b:
                block("invalid_arguments", "--batch(부품을 만든 배치)가 필요합니다.")
            if a.cmp not in U.comp_list(b, "new"):
                block("not_planned_new", f"{a.cmp}는 {b['id']}의 components.new가 아닙니다. 계획에 없는 부품은 등록하지 않습니다.")
            if st["batches"].get(b["id"], {}).get("status") not in U.STARTED:
                block("batch_not_started", f"{b['id']}가 시작되지 않았습니다.")
            pats = ((b.get("paths") or {}).get("allow") or []) + ((b.get("paths") or {}).get("shared") or [])
            if not U.in_patterns(a.path, pats):
                block("out_of_scope", f"{a.path}는 {b['id']}의 paths.allow/shared 밖입니다.")
            entry["built_by"] = b["id"]
        if note:
            entry["note"] = note
        prev = umap["components"].get(a.cmp)
        umap["components"][a.cmp] = entry
        U.save_map(project, umap, f"register {a.cmp} ({a.source})" + (" replace" if prev else ""), note)
        r = U.map_problems(project, umap, plan, st)
        emit({"ok": True, "cmp": a.cmp, "entry": entry, "replaced": prev, "map_check": {"ok": r["ok"], "errors": r["errors"], "warnings": r["warnings"]}})
    if a.action == "remove":
        if a.cmp not in umap["components"]:
            block("not_mapped", f"{a.cmp}는 대응표에 없습니다.")
        if not note:
            block("approval_statement_required", "대응 삭제는 사용자 문장(--note)이 필요합니다.")
        prev = umap["components"].pop(a.cmp)
        U.save_map(project, umap, f"remove {a.cmp}", note)
        emit({"ok": True, "removed": a.cmp, "previous": prev})
    if a.action == "tokens":
        fmt = a.format or "css-vars"
        if fmt not in U.TOKEN_FORMATS:
            block("invalid_arguments", f"--format은 {'/'.join(U.TOKEN_FORMATS)} 중 하나입니다.")
        if not note:
            block("approval_statement_required", "토큰 출력 설정은 사용자 확인 문장(--note)이 필요합니다.")
        cfg = {"format": fmt}
        if fmt == "css-vars":
            if not a.file or U.bad_path(a.file) or U.is_preview(a.file) or is_protected(a.file):
                block("token_output_invalid", "--file은 제품 코드 안 상대 경로여야 합니다(프리뷰·보호 경로 불가).")
            cfg.update(file=a.file, var_pattern=a.var_pattern or "--{dashed}")
            if "{dashed}" not in cfg["var_pattern"] and "{name}" not in cfg["var_pattern"]:
                block("invalid_arguments", "--var-pattern에는 {dashed} 또는 {name}이 있어야 합니다.")
        else:
            if not a.export_cmd:
                block("invalid_arguments", "--export-cmd(토큰 이름→값 JSON을 출력하는 프로젝트 명령)가 필요합니다.")
            cfg.update(export=a.export_cmd, file=a.file)
        aliases = {}
        for x in a.alias or []:
            if "=" not in x:
                block("invalid_arguments", f"--alias는 토큰=이름 형식입니다: {x}")
            k, v = x.split("=", 1)
            aliases[k.strip()] = v.strip()
        approved, _src = U.approved_tokens(project)
        unknown = sorted(k for k in aliases if k not in approved)
        if unknown:
            block("unknown_token", "승인된 토큰이 아닌 이름에 별칭을 걸 수 없습니다.", tokens=unknown)
        if aliases:
            cfg["aliases"] = aliases
        umap["tokens"] = cfg
        U.save_map(project, umap, f"tokens {fmt}", note)
        emit({"ok": True, "tokens": cfg})
    if a.action in ("except", "unexcept"):
        # 예외는 사유 + 사용자 문장이 있어야 하고, 추가·변경·삭제 모두 이력(exceptions.log)에 원래 기록과 함께 남깁니다.
        # 토큰 기준(예외 포함)이 바뀌면 그 기준으로 검증된 UI 배치는 무효(stale)가 되어 다시 검사합니다(freshness).
        if not (a.reason or "").strip() or not note:
            block("approval_statement_required", "예외 추가·변경·삭제는 사유(--reason)와 사용자 승인 문장(--note)이 모두 필요합니다.")
        ex = umap["exceptions"]
        if a.token:
            kind, key = "token", lambda e: e["token"] == a.token
            if a.action == "except":
                approved, _src = U.approved_tokens(project)
                if a.token not in approved:
                    block("unknown_token", f"{a.token}는 승인된 토큰이 아닙니다.")
                entry = {"token": a.token, "reason": a.reason.strip(), "note": note, "at": now()}
        elif a.audit_path:
            if U.bad_path(a.audit_path.replace("*", "x")):
                block("invalid_arguments", "--audit-path는 저장소 안 경로 패턴이어야 합니다.")
            kind, key = "audit", lambda e: e["path"] == a.audit_path and (e.get("value") or "") == (a.value or "")
            entry = {"path": a.audit_path, "value": a.value or "", "reason": a.reason.strip(), "note": note, "at": now()}
        else:
            block("invalid_arguments", "--token 또는 --audit-path가 필요합니다.")
        lst = ex["tokens" if kind == "token" else "audit"]
        prev = next((e for e in lst if key(e)), None)
        if a.action == "unexcept":
            if not prev:
                block("not_excepted", "그런 예외가 없습니다.")
            lst.remove(prev)
            op, entry = "remove", None
        else:
            if prev:
                lst.remove(prev)
            lst.append(entry)
            op = "replace" if prev else "add"
        ex["log"].append({"op": op, "kind": kind, "entry": entry, "previous": prev, "reason": a.reason.strip(), "note": note, "at": now()})
        U.save_map(project, umap, f"{op} {kind} exception {a.token or a.audit_path} {a.value or ''}".strip(), note)
        new_basis = UV.tokens_basis(project, umap)
        affected = sorted(bid for bid, x in ((st or {}).get("batches") or {}).items()
                          if ((x.get("verification") or {}).get("ui") or {}).get("basis", {}).get("tokens") not in (None, new_basis))
        emit({"ok": True, "op": op, "kind": kind, "exception": entry, "previous": prev, "invalidated_batches": affected,
              "note": ("토큰 기준이 바뀌어 위 배치의 UI 검증 결과는 무효입니다. check로 stale 기록 후 verify --batch로 다시 검사합니다."
                       if affected else "이 기준으로 검증된 UI 배치가 아직 없습니다. 다음 verify부터 반영됩니다.")})
    block("invalid_arguments", f"알 수 없는 동작: {a.action}")


def cmd_token_check(a) -> None:
    project = project_of(a)
    require_planning(project)
    umap = U.load_map(project)
    if umap is None:
        block("no_ui_map", f"{U.UI_MAP_REL}이 없습니다. ui-map tokens --file <CSS 파일> --note로 토큰 출력을 먼저 설정하세요.")
    r = U.token_check(project, umap)
    emit({"ok": r["ok"], **r}, 0 if r["ok"] else 2)


def cmd_token_audit(a) -> None:
    project = project_of(a)
    require_planning(project)
    prof, uprof, plan = _ui_ctx(project, plan_required=bool(a.batch))
    umap = U.load_map(project) or U.empty_map()
    r = U.token_audit(project, prof, uprof, plan, a.batch, umap)
    emit({**r, "batch": a.batch}, 0 if r["ok"] else 2)


def _ui_batch(project: Path, bid: str):
    require_planning(project)
    st = require_state(project)
    if st["plan"]["status"] != "approved":
        block("plan_not_approved", "UI Brief는 승인된 구현 계획의 배치에만 만듭니다.")
    prof, uprof, plan = _ui_ctx(project, plan_required=True)
    b = U.batches_by_id(plan).get(bid)
    ensure_package_batch(project, st, bid)
    if not b or bid not in st["batches"]:
        block("unknown_batch", f"승인된 계획에 {bid} 배치가 없습니다.")
    if b.get("kind") == "non_ui" or not (b.get("screens") or U.comp_list(b, "new") or U.comp_list(b, "reuse")):
        block("not_ui_batch", f"{bid}는 화면·컴포넌트가 없는 배치입니다(UI Brief 대상 아님).")
    if not plan_files_ok(project, st["plan"]["approved"]["hashes"], plan_hashes(project)):  # 승인본 또는 진행 중 변경 패키지의 계획 제안
        block("plan_modified", "승인 이후 계획 파일이 바뀌었습니다. UI Brief를 만들지 않았습니다.")
    dinfo = design_info(project)
    if dinfo["level"] not in ("L2", "L3"):
        block("design_not_ready", f"디자인 준비 수준이 {dinfo['level']}입니다({dinfo.get('reason')}). UI Brief에는 승인된 UX Spec이 필요합니다.")
    changes = baseline_changes(st["plan"]["approved"]["inputs"], input_baseline(project, planning_gate(project), dinfo))
    if changes:
        block("plan_outdated", "계획 승인 이후 입력 문서가 바뀌었습니다. check로 상태를 확인하세요.", changed=changes)
    return st, prof, uprof, plan, dinfo


def cmd_ui_brief(a) -> None:
    project = project_of(a)
    st, prof, uprof, plan, dinfo = _ui_batch(project, a.batch)
    umap = U.load_map(project)
    rel = U.ui_rel(a.batch, "brief.json")
    old = U.read_json(project, rel)
    model = load_model(project)
    brief = U.build_brief(project, st, plan, a.batch, prof, uprof, dinfo, model, umap, legacy_sources=False)
    if U.stored_brief_legacy(project, a.batch):
        # 이전 형식 Brief: 내용이 그대로면 이전 형식을 유지(UI Plan 재검증을 만들지 않음), 바뀌었으면 화면 단위 원천 해시로 새로 만듦
        lb = U.build_brief(project, st, plan, a.batch, prof, uprof, dinfo, model, umap, legacy_sources=True)
        if (old or {}).get("digest") == lb["digest"]:
            brief = lb
    U.write_json(project, rel, brief)
    skel = U.plan_skeleton(brief)
    out = {"ok": True, "brief": rel, "digest": brief["digest"], "changed": (old or {}).get("digest") != brief["digest"],
           "summary": {"screens": {s: {"states_defined": sum(1 for x in v["states"] if x["defined"]), "actions": len(v["actions"]),
                                       "acs": [x["id"] for x in v["acs"]], "vd": [x["id"] for x in v["vd"]]} for s, v in brief["screens"].items()},
                       "components": {c: v["role"] for c, v in brief["components"].items()}, "token_source": brief["tokens"]["source"],
                       "layout": {"screens": sorted(brief["layout"]["screens"]), "missing": brief["layout"]["missing"],
                                  "patterns": bool(brief["layout"]["patterns"]["text"]),
                                  "tokens": {g: len(v) for g, v in brief["layout"]["tokens"].items()}},
                       **({"touched": {s: {"affected_via": v["affected_via"], "acs": [x["id"] for x in v["acs"]], "vd": [x["id"] for x in v["vd"]],
                                           "states_defined": sum(1 for x in v["states"] if x["defined"]), "owner": v["owner"]}
                                       for s, v in brief["touched"]["screens"].items()},
                           "component_vd": [x["id"] for x in brief["touched"]["component_vd"]]} if brief.get("touched") else {})},
           "warnings": brief["warnings"], "ui_plan": U.ui_rel(a.batch, "plan.json"),
           "next": f"Claude가 {U.ui_rel(a.batch, 'plan.json')}을 작성(아래 skeleton에서 시작)한 뒤 ui-plan-validate --batch {a.batch}"}
    if a.full:
        out["brief_data"] = brief
    if not (project / U.ui_rel(a.batch, "plan.json")).exists():
        out["skeleton"] = skel
    emit(out)


def cmd_ui_plan_validate(a) -> None:
    project = project_of(a)
    st, prof, uprof, plan, dinfo = _ui_batch(project, a.batch)
    umap = U.load_map(project)
    stored = U.read_json(project, U.ui_rel(a.batch, "brief.json"))
    if not stored or stored.get("_invalid"):
        block("no_ui_brief", f"UI Brief가 없습니다. ui-brief --batch {a.batch}을 먼저 실행하세요.")
    if not U.brief_intact(stored):
        block("brief_modified", "UI Brief 파일이 엔진 밖에서 바뀌었습니다. 직접 고치지 않습니다. ui-brief로 다시 만드세요.")
    now_brief = U.build_brief(project, st, plan, a.batch, prof, uprof, dinfo, load_model(project), umap)
    uplan = U.read_json(project, U.ui_rel(a.batch, "plan.json"))
    if uplan is None:
        block("no_ui_plan", f"UI Plan이 없습니다. {U.ui_rel(a.batch, 'plan.json')}을 작성하세요(ui-brief의 skeleton에서 시작).")
    ledger_items = {i["id"]: i for i in L.load(project)["items"]}
    legacy = (st.get("batches", {}).get(a.batch) or {}).get("status") in U.STARTED  # 이미 시작된 배치(이전 엔진으로 계획)
    r = U.validate_ui_plan(project, uplan, now_brief, plan, a.batch, umap, uprof, ledger_items, legacy=legacy)
    if stored.get("digest") != now_brief["digest"]:
        r["errors"].insert(0, "[brief_stale] 저장된 UI Brief가 현재 승인 문서·계획·대응표와 다릅니다. ui-brief를 다시 실행하세요")
        r["ok"] = False
    rec = {"at": now(), "ok": r["ok"], "brief_digest": now_brief["digest"], "plan_sha256": sha_file(project / U.ui_rel(a.batch, "plan.json")),
           "errors": r["errors"], "warnings": r["warnings"], "counts": r["counts"], "rules": U.TOUCHED_RULES}
    U.write_json(project, U.ui_rel(a.batch, "validation.json"), rec)
    emit({"batch": a.batch, **r, "record": U.ui_rel(a.batch, "validation.json")}, 0 if r["ok"] else 2)


# ---------------------------------------------------------------- M3.3·M3.4: 화면 상태 증거·수동 증거·브라우저 검증
def _ui_active(project: Path, bid: str, prof: dict | None = None, plan_batch: dict | None = None) -> bool:
    """이 배치가 M3 UI 흐름을 쓰는지: UI Brief가 있거나, [ui] 프로젝트의 kind=ui 배치(M3.5: 필수). 그 밖은 M2 판정 그대로입니다."""
    d = U.read_json(project, U.ui_rel(bid, "brief.json"))
    return (bool(d) and not d.get("_invalid")) or (prof is not None and UR.ui_required(prof, plan_batch))


def _ui_plan_problems(project: Path, st: dict, prof: dict, bid: str) -> list[str]:
    """UI 배치 시작 조건: 현재 입력 기준 UI Brief와, 그 Brief로 검증(ui-plan-validate 통과)된 UI Plan."""
    try:
        _st, _prof, uprof, plan, dinfo = _ui_batch(project, bid)
        umap = U.load_map(project)
    except Blocked as e:
        return [f"[ui_inputs] {e.payload.get('message')}"]
    now_brief = U.build_brief(project, st, plan, bid, prof, uprof, dinfo, load_model(project), umap)
    stored = U.read_json(project, U.ui_rel(bid, "brief.json"))
    val = U.read_json(project, U.ui_rel(bid, "validation.json")) or {}
    probs = []
    if not stored or stored.get("_invalid"):
        probs.append(f"[ui_brief_missing] UI Brief가 없습니다(ui-brief --batch {bid})")
    elif stored.get("digest") != now_brief["digest"]:
        probs.append(f"[brief_stale] UI Brief가 현재 입력과 다릅니다(ui-brief --batch {bid})")
    plan_sha = sha_file(project / U.ui_rel(bid, "plan.json"))
    if plan_sha is None:
        probs.append(f"[ui_plan_missing] UI Plan이 없습니다({U.ui_rel(bid, 'plan.json')})")
    elif not (val.get("ok") and val.get("brief_digest") == now_brief["digest"] and val.get("plan_sha256") == plan_sha):
        probs.append(f"[ui_plan_not_validated] UI Plan이 현재 Brief 기준으로 검증되지 않았습니다(ui-plan-validate --batch {bid})")
    elif now_brief.get("touched") and val.get("rules") != U.TOUCHED_RULES:
        probs.append(f"[ui_plan_revalidate] touches 화면 계획 규칙({U.TOUCHED_RULES}) 이전에 검증된 UI Plan입니다. "
                     f"UI Plan에 touched 섹션을 쓰고 ui-plan-validate --batch {bid}를 다시 실행하세요")
    return probs


def _ui_inputs(project: Path, bid: str):
    uplan = U.read_json(project, U.ui_rel(bid, "plan.json"))
    if uplan is not None and (uplan.get("_invalid") or not isinstance(uplan, dict)):
        uplan = None
    return uplan, U.load_map(project)


def _em_scope(project: Path, prof: dict, bid: str, b: dict) -> str:
    return SC.em_scope(project, prof, _plan_batches(project).get(bid), b)


def _em_now(project: Path, prof: dict, bid: str, b: dict) -> list[dict]:
    recs = b.get("manual_evidence") or []
    if not recs:
        return []
    scope = _em_scope(project, prof, bid, b)
    uplan, umap = _ui_inputs(project, bid)
    basis = {s: UV.screen_basis(project, s, uplan, umap) for m in recs for s in (m.get("basis") or {})}
    out = []
    for m in recs:
        status, why = UV.em_status(project, m, scope, basis)
        out.append({**m, "status_now": status, "status_reason": why})
    return out


def batch_exploration_findings(project: Path, plan_batch: dict, prof: dict) -> list[dict]:
    """verify의 디자인 탐색 격리 판정(P1-2): 배치 paths.allow·shared 안 파일(프로필 UI 확장자 포함, 확장자 대소문자 무시)과
    그 범위 안 심볼릭 링크. 판정 규칙은 ui-guard와 같은 pd_guard입니다(ui-guard는 변경·지정 파일 또는 소스 범위 전체가 대상)."""
    files = _batch_text_files(project, plan_batch, U.ui_profile(prof)[0]["audit"]["extensions"])
    pats = ((plan_batch.get("paths") or {}).get("allow") or []) + ((plan_batch.get("paths") or {}).get("shared") or [])
    roots = sorted({re.split(r"[*?\[]", p, maxsplit=1)[0].rstrip("/") or "." for p in pats})
    links = [x for x in U.GD.symlink_findings(project, roots) if in_patterns(x["file"], pats)]
    return U.explore_findings(project, files) + links


def _batch_text_files(project: Path, plan_batch: dict, extra_exts=()) -> list[str]:
    """배치 paths.allow·shared 안의 텍스트·이미지 파일(테스트 포함)과 프로필 UI 확장자([ui.audit].extensions). 디자인 탐색 시안 섞임 검사용."""
    pats = ((plan_batch.get("paths") or {}).get("allow") or []) + ((plan_batch.get("paths") or {}).get("shared") or [])
    if not pats:
        return []
    return [f for f in U.walk(project, None, ["node_modules", "dist", ".git", U.PREVIEW_DIR, U.EXPLORE_DIR],
                             set(U.TEXT_EXT) | {".css", ".scss", ".html", ".svg", ".json", ".md"} | set(U.GD.IMAGE_EXTS)
                             | {str(e).lower() for e in extra_exts}) if in_patterns(f, pats)]


def _ui_component_checks(project: Path, st: dict, plan: dict, bid: str, uprof: dict, uplan: dict | None, umap: dict | None, brief: dict,
                         R: list[str], W: list[str]) -> dict:
    """verify의 부품 검사(정적): 대응표·배치 범위 중복(map_problems --batch)과 UI Plan의 재사용 부품이 코드에서 참조되는지.
    대응표가 없으면 하지 않습니다(기존 동작). 이 배치와 관계없는 대응표 문제는 경고로만 보고합니다.
    차단(reasons): 배치 범위 중복 부품, 이 배치가 쓰는 CMP의 대응표 오류. 보고(warnings): planned_reuse_not_used, 그 밖의 대응표 문제."""
    if not umap:
        return {"status": "no_ui_map"}
    mine = set(brief.get("components") or {})
    mp = U.map_problems(project, umap, plan, st, bid, U.code_exts(uprof))
    blocking = [m for m in mp["errors"] if m.startswith("[duplicate_component]") or any(c in m for c in mine)]
    R += [f"[ui_map] {m}" for m in blocking]
    W += [m for m in mp["errors"] if m not in blocking]
    W += [m for m in mp["warnings"] if m.startswith("[possible_duplicate]") or any(c in m for c in mine)]
    pb_ = U.batches_by_id(plan).get(bid) or {}
    pats = ((pb_.get("paths") or {}).get("allow") or []) + ((pb_.get("paths") or {}).get("shared") or [])
    files = [f for f in U.walk(project, None, ["node_modules", "dist", ".git", U.PREVIEW_DIR], U.code_exts(uprof))
             if in_patterns(f, pats) and not is_test_path(f)]
    refs = U.planned_reuse_refs(project, uplan, umap, files)
    for x in refs["unused"]:  # 보고(경고): 정적 참조는 렌더링의 증거가 아니고, 없음도 확정 근거가 약해 verify를 막지 않습니다
        W.append(f"[planned_reuse_not_used] {x['cmp']}({x['export']} · {x['path']}): UI Plan에서 재사용하기로 했지만({', '.join(x['screens'])}) "
                 f"배치 범위 코드에서 import·사용을 찾지 못했습니다. 대응 부품을 쓰거나 UI Plan을 고친 뒤 다시 검증합니다")
    return {"map": {"ok": not blocking, "errors": blocking, "duplicates": mp["duplicates"]}, "reuse": refs}


def _ui_evaluate(project: Path, st: dict, prof: dict, bid: str, b: dict, run: dict, ev: dict) -> dict:
    res = {"format": UV.UI_EVIDENCE_FORMAT, "active": True, "reasons": [], "warnings": []}
    R, W = res["reasons"], res["warnings"]
    try:
        _st, _prof, uprof, plan, dinfo = _ui_batch(project, bid)
        uplan, umap = _ui_inputs(project, bid)
    except Blocked as e:
        R.append(f"[ui_inputs] UI 입력을 확인할 수 없습니다: {e.payload.get('message')}")
        return res
    now_brief = U.build_brief(project, st, plan, bid, prof, uprof, dinfo, load_model(project), umap)
    stored = U.read_json(project, U.ui_rel(bid, "brief.json")) or {}
    val = U.read_json(project, U.ui_rel(bid, "validation.json")) or {}
    plan_sha = sha_file(project / U.ui_rel(bid, "plan.json"))
    validated = bool(uplan and val.get("ok") and val.get("brief_digest") == now_brief["digest"] and val.get("plan_sha256") == plan_sha)
    if not stored:
        R.append(f"[ui_brief_missing] UI 배치에는 UI Brief가 필요합니다(ui-brief --batch {bid})")
    elif stored.get("digest") != now_brief["digest"]:
        R.append("[brief_stale] UI Brief가 현재 승인 문서·계획·대응표와 다릅니다(ui-brief → UI Plan 확인 → ui-plan-validate)")
    if not uplan:
        R.append(f"[ui_plan_missing] UI Plan({U.ui_rel(bid, 'plan.json')})이 없거나 JSON이 아닙니다")
    elif not validated:
        R.append("[ui_plan_not_validated] UI Plan이 현재 UI Brief 기준으로 검증(ui-plan-validate 통과)되지 않았습니다")
    tests = [f for f in code_files(project, prof) if is_test_path(f)]
    ems = [m for m in _em_now(project, prof, bid, b) if m["status_now"] == "active"]
    tt = UV.touched_targets(now_brief, uplan) if now_brief.get("touched") else None
    states = UV.evaluate_states(now_brief, run, UV.state_mentions(project, tests), ems, tt)
    browser = UV.browser_summary(run, prof["verify"]["steps"], now_brief, (prof.get("browser") or {}).get("viewports") or [])
    links = UV.ac_links(now_brief, uplan, ev, states)
    tokens = {}
    if umap and umap.get("tokens"):
        try:
            tc = U.token_check(project, umap)
            tokens["check"] = {k: tc.get(k) for k in ("ok", "source", "format", "counts", "missing", "mismatch", "excepted", "stale_exceptions",
                                                      "theme_approval", "expected_basis")}
            if not tc["ok"]:
                if tc.get("theme_changed_since_approval"):
                    R.append("[theme_changed] 승인 당시 테마와 현재 테마 파일이 다릅니다(현재 값은 승인값이 아님)")
                if tc["missing"] or tc["mismatch"]:
                    R.append("[token_mismatch] 승인 토큰과 다르거나 없는 값: " + ", ".join(x["token"] for x in tc["missing"] + tc["mismatch"]))
        except Blocked as e:
            tokens["check"] = {"ok": False, "error": e.payload.get("error"), "message": e.payload.get("message")}
            R.append(f"[token_check_failed] {e.payload.get('message')}")
    else:
        tokens["check"] = {"status": "not_configured"}
        W.append("토큰 출력이 설정되지 않아 토큰 비교를 하지 않았습니다(ui-map tokens)")
    ta = U.token_audit(project, prof, uprof, plan, bid, umap or U.empty_map())
    tokens["audit"] = {"ok": ta["ok"], "mode": ta["mode"], "counts": ta["counts"], "findings": ta["findings"][:20]}
    if not ta["ok"]:
        R.append(f"[token_audit] 직접 값 {ta['counts']['findings']}건(프로필 ui.audit.mode = block)")
    elif ta["findings"]:
        W.append(f"직접 값 {ta['counts']['findings']}건(감사 mode=warn, 차단 아님)")
    components = _ui_component_checks(project, st, plan, bid, uprof, uplan, umap, now_brief, R, W)
    for sid, r in states.items():
        if r.get("scope") == "touched":
            continue  # touches 대표 상태는 아래(최종 UI 승인 조건)
        if r["required"] and r["status"] != "verified":
            R.append(f"[state_evidence] {sid}(필수 상태, 목표 E2): {r['status']} — {r['reason']}")
        elif not r["required"] and r["status"] != "verified":
            W.append(f"{sid}(필수 아님): {r['status']}")
    touched = _touched_summary(now_brief, uplan, tt, states, W) if tt is not None else None
    R += [f"[browser] {x}" for x in browser["blocking"]]
    W += browser["warnings"]
    for ac, l in links.items():
        if l["mismatch"]:
            W.append(f"{ac}: AC는 verified인데 연결된 상태 {', '.join(l['gaps'])}의 증거가 부족합니다")
    blockers = list(browser["final_approval_blockers"]) + [f"{sid}: 필수 상태 {r['status']}" for sid, r in states.items()
                                                           if r["required"] and r["status"] != "verified"]
    if touched is not None:
        blockers += touched["blockers"]
        res["touched"] = touched
    res.update(brief_digest=now_brief["digest"], ui_plan_sha=plan_sha, ui_plan_validated=validated,
               basis=UV.current_basis(project, list(now_brief["screens"]), uplan, umap,
                                      sorted(now_brief["touched"]["screens"]) if now_brief.get("touched") else None),
               code={"run_id": run["run_id"], "at": run["at"], "valid": run["valid"], "code_tree": run["tree_after"],
                     "code_only_tree": run.get("code_only_tree"), "head": head_sha(project)},
               states=states, ac_links=links, browser=browser, tokens=tokens, components=components,
               manual=[{"id": m["id"], "result": m["result"], "targets": m["targets"], "method": m["method"]} for m in ems],
               counts={k: sum(1 for r in states.values() if r["status"] == k) for k in
                       ("verified", "insufficient", "failing", "not_run", "untested", "manual_only", "invalid_run")},
               final_approval_blockers=blockers)
    res["evidence_digest"] = UV.evidence_digest(res)
    return res


def _touched_summary(brief: dict, uplan: dict | None, tt: dict, states: dict, W: list[str]) -> dict:
    """touches 화면 증거 요약과 최종 UI 승인 차단(대표 상태 증거 없음·계획 없음). verify 자체는 실패시키지 않습니다(설계 §4)."""
    blockers, screens = [], {}
    for s, info in tt["screens"].items():
        rec = {k: info.get(k) for k in ("mode", "via", "covered_by", "exempt", "changes") if info.get(k) is not None}
        if info["mode"] == "representative":
            rec["states"] = {x: {"status": states[x]["status"], "level": states[x]["level"]} for x in info["states"]}
            for x in info["states"]:
                if states[x]["status"] != "verified":
                    msg = f"{x}(touches 대표 상태, 목표 E2 또는 EM): {states[x]['status']} — {states[x]['reason']}"
                    W.append(f"[touched_evidence] {msg}")
                    blockers.append(f"[touched_evidence] {msg}")
        elif info["mode"] == "unplanned":
            msg = f"{s}: touches 화면의 계획(UI Plan touched)이 없어 증거 대상을 정할 수 없습니다"
            W.append(f"[touched_unplanned] {msg}")
            blockers.append(f"[touched_unplanned] {msg}")
        screens[s] = rec
    return {"rules": U.TOUCHED_RULES, "screens": screens, "blockers": blockers,
            "counts": {m: sum(1 for x in tt["screens"].values() if x["mode"] == m) for m in ("representative", "covered", "exempt", "unplanned")}}


def _ui_compact(ui: dict) -> dict:
    return {"states": {k: {x: v.get(x) for x in ("status", "level", "required", "target")} for k, v in (ui.get("states") or {}).items()},
            "browser": {k: (ui.get("browser") or {}).get(k) for k in ("status", "steps", "blocking", "final_approval_blockers", "coverage")},
            "tokens": {k: {x: v.get(x) for x in ("ok", "status", "counts", "mode", "error")} for k, v in (ui.get("tokens") or {}).items()},
            "ac_links": ui.get("ac_links"), "reasons": ui.get("reasons"), "warnings": ui.get("warnings"),
            "final_approval_blockers": ui.get("final_approval_blockers"), **({"touched": ui["touched"]} if ui.get("touched") else {})}


def cmd_evidence_manual(a) -> None:
    """수동 증거(EM) 기록·조회·철회. 테스트 실행 증거와 구분되며, 필수 상태의 E2를 대신하지 않습니다."""
    project = project_of(a)
    st = require_state(project)
    prof = profile_or_block(project)
    if a.action == "list":
        out = {}
        for bid, b in st["batches"].items():
            if a.batch and bid != a.batch:
                continue
            recs = _em_now(project, prof, bid, b)
            if recs:
                out[bid] = [{k: m.get(k) for k in ("id", "targets", "check", "method", "result", "statement", "by", "at", "files", "status_now",
                                                   "status_reason")} for m in recs]
        emit({"ok": True, "manual_evidence": out, "note": "EM은 사람이 확인한 기록입니다. 실행 증거(E2·E3)와 따로 표시하며 필수 상태의 E2를 대신하지 않습니다."})
    b = st["batches"].get(a.batch or "")
    if not b:
        block("unknown_batch", "배치(--batch)가 없습니다.")
    note = (a.note or "").strip()
    if a.action == "add":
        if not note:
            block("approval_statement_required", "수동 확인은 사용자 확인 문장(--note)이 필요합니다(Claude가 대신 확인했다고 기록하지 않음).")
        if not (a.check or "").strip():
            block("invalid_arguments", "--check(무엇을 어떻게 확인했는지)가 필요합니다.")
        if a.method not in UV.EM_METHODS:
            block("invalid_arguments", f"--method는 {'/'.join(UV.EM_METHODS)} 중 하나입니다.")
        if a.result not in UV.EM_RESULTS:
            block("invalid_arguments", "--result는 passed 또는 failed입니다.")
        states, acs = sorted(set(a.state or [])), sorted(set(a.ac or []))
        if not states and not acs:
            block("invalid_arguments", "--state(화면 상태 ID) 또는 --ac 중 하나 이상이 필요합니다.")
        if b["status"] not in ("implemented", "verify_failed", "verified", "approved", "stale", "imported") or not (b.get("run") or {}).get("submitted"):
            block("not_implemented", f"{a.batch} 상태가 {b['status']}입니다. 구현 제출 이후의 코드에만 수동 증거를 기록합니다.")
        if read_lock(project) is not None:
            block("active_batch_exists", "실행 중인 배치가 있어 기록하지 않았습니다(코드가 바뀌는 중).", lock=read_lock(project))
        bad_ac = [x for x in acs if x not in (read_plan_batch(project, a.batch).get("acs") or [])]
        if bad_ac:
            block("unknown_ac", "이 배치의 AC가 아닙니다.", acs=bad_ac)
        if states:
            brief = U.read_json(project, U.ui_rel(a.batch, "brief.json"))
            if not brief or brief.get("_invalid") or not U.brief_intact(brief):
                block("no_ui_brief", f"상태 증거는 UI Brief의 정의된 상태에만 기록합니다(ui-brief --batch {a.batch}).")
            touched_scr = ((brief.get("touched") or {}).get("screens")) or {}
            defined = {x["id"] for sb in list(brief["screens"].values()) + list(touched_scr.values()) for x in sb["states"] if x["defined"]}
            unknown = [x for x in states if x not in defined]
            if unknown:
                block("unknown_state", "이 배치 화면(소유·touches)의 정의된 상태가 아닙니다(02 문서).", states=unknown)
        files = []
        for f in a.file or []:
            if U.bad_path(f) or not (project / f).is_file():
                block("invalid_arguments", f"근거 파일 {f}은 저장소 안의 있는 파일이어야 합니다.")
            if U.is_preview(f) or is_protected(f):
                block("protected_path", f"{f}는 디자인 프리뷰·보호 경로입니다(구현 결과의 근거가 아님).")
            nf = os.path.normpath(f)
            if nf.startswith((TP.REPO_FALLBACK_REL + os.sep, PV.BLOBS_REL + os.sep, PV.SHARE_REL + os.sep)) \
                    or re.match(rf"{re.escape(PV.EVIDENCE_REL)}/[^/]+/runs/", nf):  # 자동 정리 대상 경로만(evidence/manual 등은 허용)
                block("temp_path_evidence", f"{f}는 자동 정리되는 TEMP·실행 증거 경로입니다. 수동 증거(EM)는 승인 근거로 보존돼야 하므로 "
                      "Git이 추적하는 저장소 안 위치로 복사한 뒤 등록합니다.")
            files.append(UV.em_file_record(project, f))
        uplan, umap = _ui_inputs(project, a.batch)
        screens = sorted({x.rsplit("-", 1)[0] for x in states})
        rec = {"id": UV.next_em_id(st), "kind": "manual", "batch": a.batch, "targets": {"states": states, "acs": acs},
               "check": a.check.strip(), "method": a.method, "result": a.result, "files": files, "statement": note, "by": (a.by or "").strip(),
               "at": now(), "code": {"scope_tree": _em_scope(project, prof, a.batch, b), "head": head_sha(project)},
               "basis": {s: UV.screen_basis(project, s, uplan, umap) for s in screens},
               "grants": "EM — 실행 증거(E2)와 별개. 필수 상태의 E2를 대신하지 않음"}
        b.setdefault("manual_evidence", []).append(rec)
        why = f"수동 증거 추가({rec['id']})"
    elif a.action == "revoke":
        if not note or not (a.reason or "").strip():
            block("approval_statement_required", "철회는 사유(--reason)와 사용자 문장(--note)이 필요합니다.")
        rec = next((m for m in b.get("manual_evidence") or [] if m["id"] == a.id), None)
        if not rec:
            block("unknown_evidence", f"{a.batch}에 {a.id} 기록이 없습니다.")
        if rec.get("revoked"):
            emit({"ok": True, "status": "already_revoked", "id": a.id})
        rec["revoked"] = {"at": now(), "reason": a.reason.strip(), "statement": note}
        why = f"수동 증거 철회({a.id})"
    else:
        block("invalid_arguments", f"알 수 없는 동작: {a.action}")
    if b["status"] in DONE_STATES:  # 판정 입력이 바뀜 → 재검증
        if b["status"] == "approved":
            _invalidate_approval(b, why)
        b["status"] = "stale"
        b["verification"].update(stale_reason=why, stale_at=now())
    add_history(st, "batch", "manual_evidence", None, f"{a.batch}: {why} — {note[:120]}")
    save_state(project, st)
    shots = [f["path"] for f in rec.get("files") or [] if f["kind"] == "screenshot"]
    emit({"ok": True, "evidence": {k: rec.get(k) for k in ("id", "targets", "method", "result", "files", "at", "revoked")}, "status": b["status"],
          "note": "수동 증거(EM)로 기록했습니다. 실행 증거와 따로 표시하고, 필수 상태의 E2를 대신하지 않습니다."
                  + (" 스크린샷은 첨부일 뿐 E2 근거가 아닙니다." if shots else ""),
          "next": f"verify --batch {a.batch}" if b["status"] == "stale" else None})


def cmd_ui_evidence(a) -> None:
    """UI 증거 요약(읽기 전용): 상태별 증거·AC 연결·브라우저 판정·토큰 검사·수동 증거, 지금 기준으로 영향받은 화면."""
    project = project_of(a)
    st = require_state(project)
    prof = profile_or_block(project)
    b = st["batches"].get(a.batch or "")
    if not b:
        block("unknown_batch", f"{a.batch}가 없습니다.")
    v = b.get("verification") or {}
    ui = v.get("ui")
    out = {"ok": True, "batch": a.batch, "status": b["status"], "ui_flow": _ui_active(project, a.batch)}
    if ui and ui.get("basis"):
        uplan, umap = _ui_inputs(project, a.batch)
        ch = UV.basis_changes(ui["basis"], UV.current_basis(project, list(ui["basis"]["screens"]), uplan, umap, UV.basis_touched(ui["basis"])))
        out["verification"] = {"run_id": v.get("run_id"), "at": v.get("at"), "code": ui.get("code"), **_ui_compact(ui),
                               "evidence": {k: {x: r.get(x) for x in ("status", "level", "required", "evidence", "manual", "reason")}
                                            for k, r in (ui.get("states") or {}).items()}}
        out["affected_now"] = {"screens": ch["screens"] + ch["touched"],
                               "states": sorted(k for k, r in (ui.get("states") or {}).items() if r["screen"] in ch["screens"] + ch["touched"]),
                               "tokens": ch["tokens"], "ui_plan_components": ch["ui_plan_components"]}
        out["freshness_problem"] = freshness(project, prof, a.batch, b, _plan_batches(project).get(a.batch))
    else:
        out["verification"] = None
        out["note"] = ("UI 흐름을 쓰는 배치지만 UI 증거가 있는 최종 검증이 아직 없습니다(verify --batch)." if out["ui_flow"]
                       else "이 배치는 UI Brief를 만들지 않아 M2 판정(AC 증거)만 씁니다.")
    out["manual"] = [{k: m.get(k) for k in ("id", "targets", "method", "result", "at", "status_now", "status_reason")}
                     for m in _em_now(project, prof, a.batch, b)]
    emit(out)


# ---------------------------------------------------------------- M3.5: UI 검토·수정 요청·승인
def _ui_review_now(project: Path, st: dict, prof: dict, bid: str) -> dict:
    b = st["batches"][bid]
    pbs = _plan_batches(project)
    umap = U.load_map(project)
    token_now = None
    if umap and umap.get("tokens"):
        try:
            tc = U.token_check(project, umap)
            token_now = {k: tc.get(k) for k in ("ok", "counts", "missing", "mismatch", "excepted")}
        except Blocked as e:
            token_now = {"ok": False, "error": e.payload.get("error"), "message": e.payload.get("message")}
    fresh = freshness(project, prof, bid, b, pbs.get(bid)) if b["status"] in DONE_STATES else None
    return UR.build_review(bid, b, pbs.get(bid) or {}, fresh, token_now, _em_now(project, prof, bid, b), umap)


def cmd_ui_review(a) -> None:
    """UI 배치의 사용자 검토 묶음: 화면별 상태 증거·브라우저 결과·AC·토큰·컴포넌트 대응·수동 증거·수정 요청·승인 차단 항목."""
    project = project_of(a)
    st = require_state(project)
    prof = profile_or_block(project)
    b = st["batches"].get(a.batch or "")
    if not b:
        block("unknown_batch", f"{a.batch}가 없습니다.")
    rv = _ui_review_now(project, st, prof, a.batch)
    U.write_json(project, U.ui_rel(a.batch, "review.json"), {**rv, "at": now()})
    ap = next((x for x in reversed(b.get("approvals") or []) if x.get("ui")), None)
    emit({"ok": True, **rv, "record": U.ui_rel(a.batch, "review.json"),
          "approval": ({k: ap.get(k) for k in ("at", "by", "statement", "valid", "invalidations")} | {"review_id": ap["ui"]["review_id"]}) if ap else None,
          "next": (f"사용자에게 이 묶음을 보여 주고 직접 확인을 받습니다. 승인: approve batch --batch {a.batch} --review {rv['review_id']} --by <승인자> --note '<승인 문장>'"
                   f" / 수정 요청: ui-feedback add --batch {a.batch} --summary ... --fact '<JSON>' --note '<사용자 원문>'")
                  if rv["ready"] else "승인 차단 항목(blockers)을 먼저 해결합니다. 검토는 계속할 수 있고, 수정 요청은 ui-feedback add로 기록합니다."})


def cmd_ui_feedback(a) -> None:
    """UI 수정 요청 기록·분류(①–⑤)·결정·해결. 분류는 /product-design impact --design(읽기 전용)을 그대로 씁니다."""
    project = project_of(a)
    st = require_state(project)
    prof = profile_or_block(project)
    if a.action == "list":
        out = {k: x.get("ui_feedback") for k, x in st["batches"].items() if x.get("ui_feedback") and (not a.batch or k == a.batch)}
        emit({"ok": True, "feedback": out})
    b = st["batches"].get(a.batch or "")
    if not b:
        block("unknown_batch", "배치(--batch)가 없습니다.")
    note = (a.note or "").strip()
    fbs = b.setdefault("ui_feedback", [])
    if a.action == "add":
        if not note:
            block("approval_statement_required", "수정 요청은 사용자 원문(--note)이 필요합니다.")
        if not (a.summary or "").strip():
            block("invalid_arguments", "--summary(요청 요약)가 필요합니다.")
        if b["status"] not in ("verified", "approved", "verify_failed", "stale", "implemented", "imported"):
            block("not_reviewable", f"{a.batch} 상태가 {b['status']}입니다. 구현 제출 이후 화면을 검토할 때 기록합니다.")
        try:
            facts = [json.loads(x) for x in a.fact or []]
        except json.JSONDecodeError as e:
            block("invalid_arguments", f"--fact는 JSON 객체입니다: {e}")
        if not facts or not all(isinstance(f, dict) for f in facts):
            block("invalid_arguments", "--fact(변경 사실, design-change-request/v1의 facts 항목)가 하나 이상 필요합니다. 결함이면 {\"kind\": \"defect\"}.")
        fid = f"FB-{1 + max([int(f['id'].split('-')[1]) for x in st['batches'].values() for f in x.get('ui_feedback') or []] or [0]):03d}"
        item = UR.classify(project, fid, a.summary.strip(), facts)
        route, why = UR.route_of(item)
        rec = {"id": fid, "batch": a.batch, "summary": a.summary.strip(), "targets": {"screens": a.screen or [], "states": a.state or []},
               "facts": facts, "classification": {k: item.get(k) for k in ("status", "categories", "primary", "flags", "reapproval_required",
                                                                          "reapproval_stages", "notes", "impact")},
               "category": ", ".join(c["no"] for c in item.get("categories") or []) or ("결함" if item["status"] == "excluded" else "미확정"),
               "route": route, "route_reason": why, "status": "needs_decision" if route == "needs_decision" else "open",
               "statement": note, "by": (a.by or "").strip(), "at": now(), "review_id": a.review,
               "code": {"scope_tree": (b.get("verification") or {}).get("scope_tree"), "head": head_sha(project)},
               "design_revisions": UR.design_revisions(project)}
        fbs.append(rec)
        if b["status"] == "approved":  # 승인 뒤 수정 요청: 승인은 무효 표시(기록은 남김), 배치는 검증 상태로
            _invalidate_approval(b, f"수정 요청 {fid}")
            b["status"] = "verified"
        add_history(st, "batch", "ui_feedback", None, f"{a.batch}: {fid} {route} — {a.summary.strip()[:120]}")
        save_state(project, st)
        emit({"ok": True, "feedback": {k: rec[k] for k in ("id", "category", "route", "route_reason", "status")},
              "classification": rec["classification"], "status": b["status"], "next": UR.next_for(route, a.batch, item),
              "note": "분류 결과로 디자인·기획 승인 상태를 바꾸지 않았습니다." + (" 코드 수정만 필요하므로 기획·디자인 승인은 그대로입니다." if route == "code_fix" else "")})
    rec = next((f for f in fbs if f["id"] == a.id), None)
    if not rec:
        block("unknown_feedback", f"{a.batch}에 {a.id} 수정 요청이 없습니다.")
    if a.action == "decide":
        if rec["status"] != "needs_decision":
            block("not_needs_decision", f"{a.id}는 분류가 확정된 요청입니다({rec['route']}). 확정된 디자인 변경을 코드 수정으로 바꿀 수 없습니다.")
        if a.route not in ("code_fix", "design_change") or not note:
            block("approval_statement_required", "--route code_fix|design_change와 사용자 결정 문장(--note)이 필요합니다.")
        rec.update(route=a.route, status="open", decision={"route": a.route, "statement": note, "at": now()})
        add_history(st, "batch", "ui_feedback_decided", None, f"{a.batch}: {a.id} → {a.route}")
        save_state(project, st)
        emit({"ok": True, "id": a.id, "route": a.route, "next": UR.next_for(a.route, a.batch, rec["classification"])})
    if a.action == "resolve":
        if rec["status"] not in UR.FB_OPEN:
            emit({"ok": True, "status": "already_" + rec["status"], "id": a.id})
        if not note:
            block("approval_statement_required", "해결·철회는 사용자 확인 문장(--note)이 필요합니다.")
        v = b.get("verification") or {}
        if a.withdraw:
            rec.update(status="withdrawn", resolution={"kind": "withdrawn", "statement": note, "reason": (a.reason or "").strip(), "at": now()})
        elif rec["status"] == "needs_decision":
            block("needs_decision", f"{a.id}는 경로가 정해지지 않았습니다(ui-feedback decide).")
        elif rec["route"] == "code_fix":
            fresh = freshness(project, prof, a.batch, b, _plan_batches(project).get(a.batch))
            if b["status"] not in DONE_STATES or fresh or not v.get("at") or v["at"] < rec["at"]:
                block("not_reverified", f"수정 후 다시 검증(verify)되어야 해결할 수 있습니다(현재 {b['status']}" + (f", {fresh}" if fresh else "") + ").")
            if v.get("scope_tree") == rec["code"]["scope_tree"]:
                block("code_unchanged", "요청 이후 배치 코드가 바뀌지 않았습니다. 코드 수정 없이 해결로 기록하지 않습니다(철회는 --withdraw).")
            rec.update(status="resolved", resolution={"kind": "code_fixed", "statement": note, "at": now(), "run_id": v.get("run_id"),
                                                      "scope_tree": v.get("scope_tree")})
        else:
            cur = UR.design_revisions(project)
            stages = rec["classification"].get("reapproval_stages") or []
            changed = [s for s in stages if cur.get(s) != rec["design_revisions"].get(s)]
            if not changed:
                block("design_not_reapproved", "디자인 변경 요청은 소유 Skill에서 재승인된 뒤 해결합니다(재승인된 단계 없음). 요청을 거두려면 --withdraw.",
                      stages=stages)
            rec.update(status="resolved", resolution={"kind": "design_reapproved", "stages": changed, "statement": note, "at": now()})
        add_history(st, "batch", "ui_feedback_resolved", None, f"{a.batch}: {a.id} {rec['status']}")
        save_state(project, st)
        emit({"ok": True, "id": a.id, "status": rec["status"], "resolution": rec["resolution"], "next": f"ui-review --batch {a.batch}"})
    block("invalid_arguments", f"알 수 없는 동작: {a.action}")


def cmd_temp_dir(a) -> None:
    """TEMP 산출물 실행 폴더(저장소 밖). build.json·증거 경로는 읽지도 쓰지도 않습니다(docs/policies/artifact-retention.md)."""
    try:
        emit(TP.cli(Path(a.project), a.purpose, a.keep, a.note, a.location, a.mark_keep))
    except TP.TempPathError as e:
        block(e.code, e.message)


def cmd_state_compact(a) -> None:
    """build.json 경량화 공식 이관(기본 dry-run). pb_compact.py와 docs/policies/artifact-retention.md v3 §6."""
    import pb_compact as PCX
    PCX.cmd_state_compact(project_of(a), a, _evidence_refs)


def cmd_temp_clean(a) -> None:
    """TEMP 실행 폴더 정리: --release <폴더>(사용 완료 즉시 삭제) 또는 보관 기한이 지난 고아 폴더(기본 목록만, --apply로 삭제).
    보관 표시·사용 중·상태 파일이 참조하는 폴더는 지우지 않습니다. build.json·증거 경로는 쓰지 않습니다(docs/policies/artifact-retention.md)."""
    try:
        emit(TP.clean_cli(Path(a.project), a.apply, a.days, a.release))
    except TP.TempPathError as e:
        block(e.code, e.message)


def cmd_ui_guard(a) -> None:
    """일상 개발(T0~T2)의 읽기 전용 UI 경량 검사. 배치·계획·커밋 없이 실행하고 아무것도 쓰지 않습니다(reference/ui.md §9)."""
    os.environ["GIT_OPTIONAL_LOCKS"] = "0"  # git status·diff가 index를 갱신하지 않도록(하위 프로세스에도 적용)
    if sum(bool(x) for x in (a.path, a.all, a.base)) > 1:
        block("invalid_arguments", "--base, --path, --all은 함께 쓰지 않습니다(변경 파일 / 지정 파일 / 전체 감사 중 하나).")
    project = project_of(a)
    gate = require_planning(project)
    prof, uprof, _plan = _ui_ctx(project)
    umap = U.load_map(project)
    if umap is None:
        block("no_ui_map", f"{U.UI_MAP_REL}이 없습니다. ui-map candidates·register(사용자 확인)와 ui-map tokens --file로 기준을 먼저 등록하세요.")
    if not umap.get("tokens"):
        block("tokens_not_configured", "대응표에 토큰 출력이 설정되지 않았습니다. ui-map tokens --file <CSS 파일> --note로 설정하세요.")
    mode = "path" if a.path else "all" if a.all else "changed"
    out, code = UG.run_guard(project, mode, a.base or "HEAD", a.path, a.strict, prof, uprof, umap, gate)
    if not (project / PROFILE_REL).exists():
        out["warnings"].append(f"[profile_default] {PROFILE_REL}이 없어 기본 프로필로 검사했습니다(경로·확장자 기본값)")
    elif "ui" not in prof:
        out["warnings"].append("[ui_profile_default] 프로필에 [ui]가 없어 UI 기본값(audit warn·color, component_roots = paths.components)으로 검사했습니다")
    out["counts"]["warnings"] = len(out["warnings"])
    if out["ok"] and a.strict and out["warnings"]:
        out.update(ok=False, error="guard_failed")
        code = 2
    emit(out, code)


# ---------------------------------------------------------------- 진입점
class JsonArgParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        emit({"ok": False, "error": "invalid_arguments", "message": message}, 2)


def main() -> None:
    ap = JsonArgParser(description="/product-build helper")
    sub = ap.add_subparsers(dest="cmd", required=True)

    def add(name, fn):
        s = sub.add_parser(name)
        s.add_argument("--project", required=True)
        s.set_defaults(fn=fn)
        return s

    add("init", cmd_init)
    add("check", cmd_check)
    add("scan", cmd_scan)
    s = add("scope", cmd_scope); s.add_argument("--suggest", action="store_true"); s.add_argument("--draft", action="store_true")
    s.add_argument("--priorities")
    add("plan-validate", cmd_plan_validate)
    s = add("submit", cmd_submit); s.add_argument("target", choices=("plan",))
    s = add("approve", cmd_approve); s.add_argument("target", choices=("plan", "batch")); s.add_argument("--revision", type=int); s.add_argument("--batch")
    s.add_argument("--note", default=""); s.add_argument("--review"); s.add_argument("--by", default="")
    s = add("reopen", cmd_reopen); s.add_argument("target", choices=("plan",)); s.add_argument("--reason", required=True)
    s = add("waiver", cmd_waiver); s.add_argument("action", choices=("add", "revoke")); s.add_argument("--kind", default="preview")
    s.add_argument("--reason", default=""); s.add_argument("--batches", default=""); s.add_argument("--all-ui", action="store_true")
    s.add_argument("--note", default=""); s.add_argument("--confirm", action="store_true"); s.add_argument("--id")
    s = add("status", cmd_status); s.add_argument("--all", action="store_true")
    add("judgment-snapshot", cmd_judgment_snapshot)
    add("scope-refs", cmd_scope_refs)
    s = add("adopt", cmd_adopt); s.add_argument("--save", action="store_true"); s.add_argument("--full", action="store_true")
    s = add("execute-gate", cmd_execute_gate); s.add_argument("--batch", required=True)
    s = add("batch-start", cmd_batch_start); s.add_argument("--batch", required=True); s.add_argument("--owner", default="")
    s.add_argument("--confirm-risk", action="store_true"); s.add_argument("--allow-dirty-in-scope", action="store_true"); s.add_argument("--note", default="")
    s = add("task-done", cmd_task_done); s.add_argument("--batch", required=True); s.add_argument("--task", required=True)
    s.add_argument("--lock", required=True); s.add_argument("--note", default="")
    s = add("checkpoint", cmd_checkpoint); s.add_argument("--batch", required=True); s.add_argument("--lock", required=True); s.add_argument("--note", default="")
    s = add("check-run", cmd_check_run); s.add_argument("--batch", required=True); s.add_argument("--lock", required=True)
    s.add_argument("--step", required=True); s.add_argument("--task"); s.add_argument("--available", default=""); s.add_argument("--reason", default="")
    s = add("batch-submit", cmd_batch_submit); s.add_argument("--batch", required=True); s.add_argument("--lock", required=True)
    s.add_argument("--confirm-test-changes", action="store_true"); s.add_argument("--note", default="")
    s = add("pause", cmd_pause); s.add_argument("--batch", required=True); s.add_argument("--lock", required=True); s.add_argument("--note", default="")
    s = add("resume", cmd_resume); s.add_argument("--batch"); s.add_argument("--owner", default=""); s.add_argument("--take-over", action="store_true")
    s.add_argument("--accept-changes", action="store_true"); s.add_argument("--retry-failed", action="store_true")
    s.add_argument("--reverify", action="store_true", help="--retry-failed와 함께: 제출 후 검증만 실패한 배치를 코드 재개 없이 '검증 필요'로 되돌림")
    s.add_argument("--restore-checkpoint", choices=("prev", "rebuild")); s.add_argument("--note", default="")
    s = add("package-finalize", cmd_package_finalize); s.add_argument("--package", required=True)
    s = add("verify", cmd_verify); s.add_argument("--batch", required=True); s.add_argument("--lock"); s.add_argument("--available", default="")
    s.add_argument("--steps", default="")
    s.add_argument("--share", default="")  # 같은 회귀 실행 ID(/product-change regression이 넘김): runtime.toml [share] 단계 결과 공유
    s = add("ac-report", cmd_ac_report); s.add_argument("--batch")
    add("progress", cmd_progress)
    s = add("evidence-prune", cmd_evidence_prune); s.add_argument("--apply", action="store_true"); s.add_argument("--batch")
    add("impact", cmd_impact)
    s = add("ledger", cmd_ledger); s.add_argument("action", choices=("list", "add", "sync", "dismiss")); s.add_argument("--type", choices=tuple(L.TYPES))
    s.add_argument("--status"); s.add_argument("--batch"); s.add_argument("--title", default=""); s.add_argument("--desc", default="")
    s.add_argument("--blocking", action="store_true"); s.add_argument("--batches", default=""); s.add_argument("--acs", default=""); s.add_argument("--docs", default="")
    s.add_argument("--category"); s.add_argument("--provisional"); s.add_argument("--rationale", default=""); s.add_argument("--by", default="")
    s.add_argument("--id"); s.add_argument("--reason", default=""); s.add_argument("--note", default="")
    s = add("decide", cmd_decide); s.add_argument("--id"); s.add_argument("--decision", default=""); s.add_argument("--note", default="")
    s.add_argument("--confirm", action="store_true"); s.add_argument("--propose", action="append")
    s = add("doc-proposal", cmd_doc_proposal); s.add_argument("action", choices=("list", "approve", "reject", "apply-check")); s.add_argument("--id")
    s.add_argument("--note", default="")
    s = add("adopt-register", cmd_adopt_register); s.add_argument("--batch", required=True); s.add_argument("--note", default=""); s.add_argument("--owner", default="")
    s = add("target", cmd_target); s.add_argument("--batch", required=True); s.add_argument("--ac", required=True); s.add_argument("--level", required=True)
    s.add_argument("--reason", default=""); s.add_argument("--note", default="")
    s = add("accept-fault-injection", cmd_accept_fi); s.add_argument("--batch", required=True); s.add_argument("--ac", required=True); s.add_argument("--note", default="")
    s = add("guard", cmd_guard); s.add_argument("--path", action="append"); s.add_argument("--base"); s.add_argument("--batch")
    s = add("ui-map", cmd_ui_map); s.add_argument("action", choices=("show", "check", "candidates", "register", "remove", "tokens", "except", "unexcept"))
    s.add_argument("--batch"); s.add_argument("--cmp"); s.add_argument("--source", default="existing"); s.add_argument("--path"); s.add_argument("--export")
    s.add_argument("--package"); s.add_argument("--replace", action="store_true"); s.add_argument("--note", default="")
    s.add_argument("--file"); s.add_argument("--format"); s.add_argument("--var-pattern"); s.add_argument("--export-cmd"); s.add_argument("--alias", action="append")
    s.add_argument("--token"); s.add_argument("--audit-path"); s.add_argument("--value"); s.add_argument("--reason", default="")
    add("token-check", cmd_token_check)
    s = add("token-audit", cmd_token_audit); s.add_argument("--batch")
    s = add("ui-brief", cmd_ui_brief); s.add_argument("--batch", required=True); s.add_argument("--full", action="store_true")
    s = add("ui-plan-validate", cmd_ui_plan_validate); s.add_argument("--batch", required=True)
    s = add("evidence-manual", cmd_evidence_manual); s.add_argument("action", choices=("add", "list", "revoke")); s.add_argument("--batch")
    s.add_argument("--state", action="append"); s.add_argument("--ac", action="append"); s.add_argument("--check", default="")
    s.add_argument("--method", default="other"); s.add_argument("--result", default=""); s.add_argument("--file", action="append")
    s.add_argument("--by", default=""); s.add_argument("--note", default=""); s.add_argument("--id"); s.add_argument("--reason", default="")
    s = add("ui-evidence", cmd_ui_evidence); s.add_argument("--batch", required=True)
    s = add("ui-review", cmd_ui_review); s.add_argument("--batch", required=True)
    s = add("ui-feedback", cmd_ui_feedback); s.add_argument("action", choices=("add", "list", "decide", "resolve")); s.add_argument("--batch")
    s.add_argument("--summary", default=""); s.add_argument("--fact", action="append"); s.add_argument("--screen", action="append")
    s.add_argument("--state", action="append"); s.add_argument("--note", default=""); s.add_argument("--by", default=""); s.add_argument("--review")
    s.add_argument("--id"); s.add_argument("--route"); s.add_argument("--withdraw", action="store_true"); s.add_argument("--reason", default="")
    s = add("ui-guard", cmd_ui_guard); s.add_argument("--base"); s.add_argument("--path", action="append"); s.add_argument("--all", action="store_true")
    s.add_argument("--strict", action="store_true")
    s = add("temp-dir", cmd_temp_dir)
    s.add_argument("--purpose"); s.add_argument("--keep", action="store_true"); s.add_argument("--note", default="")
    s.add_argument("--location", choices=("auto", "outside", "repo"), default="auto"); s.add_argument("--mark-keep")
    s = add("state-compact", cmd_state_compact)
    s.add_argument("--apply", action="store_true"); s.add_argument("--note", default=""); s.add_argument("--restore")
    s.add_argument("--release-archive"); s.add_argument("--accept-unstaged", action="store_true"); s.add_argument("--accept-local-history", action="store_true")
    s = add("temp-clean", cmd_temp_clean)
    s.add_argument("--apply", action="store_true"); s.add_argument("--days", type=int); s.add_argument("--release")
    a = ap.parse_args()
    try:
        a.fn(a)
    except Blocked as e:
        emit(e.payload, 2)
    except SystemExit:
        raise
    except Exception as e:  # 예상하지 못한 오류도 JSON으로(상태 파일은 원자적으로만 쓰므로 부분 기록 없음)
        emit({"ok": False, "error": "internal_error", "message": f"{type(e).__name__}: {e}"}, 1)


if __name__ == "__main__":
    main()
