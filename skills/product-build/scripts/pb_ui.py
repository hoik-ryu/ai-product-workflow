"""/product-build M3.1·M3.2: UI 대응표(CMP ↔ 코드 부품), 토큰 대응 검사, UI Brief 생성, UI Plan 검증.

- 엔진은 프레임워크·UI 라이브러리를 모릅니다. 파일 경로, 내보낸 이름(문자열), ID, CSS 변수, 프로젝트 명령의 JSON 출력만 다룹니다.
- 대응표 `docs/build/ui-map.json`은 프로젝트 소유 기록입니다. 이 Skill의 명령(`ui-map ...`)으로만 바꿉니다.
- UI Brief(`.ai-workflow/build/ui/<배치>/brief.json`)는 엔진이 승인 문서에서 파생합니다. 직접 고치지 않습니다.
- UI Plan(`.ai-workflow/build/ui/<배치>/plan.json`)은 Claude가 작성하고 `ui-plan-validate`가 검사합니다.
- 디자인 프리뷰(`design-preview/`)는 시각 참고만 합니다. 제품 코드·대응표·토큰 출력·UI Plan이 프리뷰 경로를 쓰면 거부합니다.
"""
from __future__ import annotations

import fnmatch
import json
import re
import subprocess
from pathlib import Path

from pb_core import (
    DD_FILE, DESIGN_STATE_REL, PLAN_JSON_REL, SCREENS_FILE, TRACE_FILE, UISYS_FILE, blocks_by_heading, block, digest, field_line,
    is_protected, now, read_design_state, read_text, screen_info, sha_file, strip_comments, strip_fences, write_owned,
)
from pb_exec import in_patterns
from pb_scan import DEFAULT_EXCLUDE, MAX_FILE_BYTES, NON_SOURCE_TOP, TEXT_EXT, cmp_markers, import_re, is_test_path

# /product-design의 읽기 전용 함수(토큰 표·CSS 변수·테마 계약 해석). 상태를 쓰는 함수는 가져오지 않습니다(tests가 검사).
from pd_theme import css_var_name, parse_css_vars, parse_tokens, read_theme, theme_check  # noqa: E402

PD_THEME_IMPORTS = ("css_var_name", "parse_css_vars", "parse_tokens", "read_theme", "theme_check")
# EX6: 디자인 탐색 격리·공식 디자인 근거(읽기 전용 모듈, product-design preview-check와 같은 규칙)
import pd_guard as GD  # noqa: E402
PD_GUARD_IMPORTS = ("findings", "symlink_findings", "message", "brief_sources", "official_design")

UI_MAP_REL = "docs/build/ui-map.json"
UI_MAP_FORMAT = "pb-ui-map/v1"
UI_DIR_REL = ".ai-workflow/build/ui"
BRIEF_FORMAT = "pb-ui-brief/v1"
PLAN_FORMAT = "pb-ui-plan/v1"
PREVIEW_DIR = "design-preview"
EXPLORE_DIR = "design-explore"  # /product-design 디자인 탐색 시안(승인 대상 아님). 프리뷰처럼 시각 참고만, 제품 코드에 쓰지 않음
DESIGN_REF_DIRS = (PREVIEW_DIR, EXPLORE_DIR)
SOURCES = ("existing", "library", "built")
STATE_HOW = ("route", "query", "prop", "story", "test", "other")
DATA_SOURCES = ("api", "mock", "local", "props")
TOKEN_FORMATS = ("css-vars", "command")
AUDIT_KINDS = ("color", "length")
STARTED = ("in_progress", "paused", "failed", "implemented", "verifying", "verified", "verify_failed", "stale", "awaiting_approval",
           "approved", "imported")
DONE = ("implemented", "verified", "verify_failed", "stale", "approved", "imported")

# 프로필 [ui] 기본값(엔진 기본값은 형식만 정합니다. 프레임워크·값 기준 없음)
UI_PROFILE_DEFAULT = {
    "framework": "",            # 자유 텍스트(기록용). 엔진은 해석하지 않습니다.
    "component_roots": [],      # 비어 있으면 paths.components
    "api_contract": "",         # 선택: 계약 파일 경로(OpenAPI·타입 파일 등). 있으면 UI Plan의 contract 문자열을 이 파일에서 찾습니다.
    "audit": {"mode": "warn", "kinds": ["color"],
              "extensions": [".css", ".scss", ".sass", ".less", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".vue", ".svelte", ".html"]},
}

COLOR_RE = re.compile(r"(#[0-9a-fA-F]{8}\b|#[0-9a-fA-F]{6}\b|#[0-9a-fA-F]{3,4}\b|\b(?:rgb|rgba|hsl|hsla)\([^)]*\))")
LENGTH_RE = re.compile(r"(?<![\w.-])(\d+(?:\.\d+)?px)\b")


# ---------------------------------------------------------------- 공통
def walk(project: Path, roots: list[str] | None, exclude: list[str] | None, exts) -> list[str]:
    """소스 파일 목록. 확장자는 호출자가 정합니다(프로필 [ui.audit].extensions ∪ scan 기본). 문서·상태·프리뷰 최상위는 제외."""
    ex = DEFAULT_EXCLUDE | set(exclude or [])
    exts = {str(x).lower() for x in exts}  # 확장자는 대소문자를 구분하지 않음(.CSS·.View도 검사 대상, P1-2)
    out, seen = [], set()
    for start in ([project / r for r in roots] if roots else [project]):
        if not start.exists():
            continue
        stack = [start]
        while stack:
            d = stack.pop()
            try:
                entries = sorted(d.iterdir())
            except OSError:
                continue
            for e in entries:
                rel = str(e.relative_to(project))
                if e.name in ex or e.is_symlink() or rel.split("/")[0] in NON_SOURCE_TOP:
                    continue
                if e.is_dir():
                    stack.append(e)
                elif e.suffix.lower() in exts and rel not in seen:
                    try:
                        if e.stat().st_size <= MAX_FILE_BYTES:
                            out.append(rel)
                            seen.add(rel)
                    except OSError:
                        pass
    return sorted(out)


def code_exts(uprof: dict) -> set[str]:
    return set(TEXT_EXT) | set(uprof["audit"].get("extensions") or [])


def ui_profile(prof: dict) -> tuple[dict, list[str]]:
    raw = prof.get("ui") or {}
    out = json.loads(json.dumps(UI_PROFILE_DEFAULT))
    errs = []
    if not isinstance(raw, dict):
        return out, ["ui는 표(table)여야 합니다"]
    for k, v in raw.items():
        if k == "audit" and isinstance(v, dict):
            out["audit"].update(v)
        else:
            out[k] = v
    if not isinstance(out["component_roots"], list):
        errs.append("ui.component_roots는 목록이어야 합니다")
    if not isinstance(out["api_contract"], str):
        errs.append("ui.api_contract는 문자열(경로)이어야 합니다")
    au = out["audit"]
    if au.get("mode") not in ("warn", "block"):
        errs.append("ui.audit.mode는 warn 또는 block이어야 합니다")
    if not isinstance(au.get("kinds"), list) or any(k not in AUDIT_KINDS for k in au.get("kinds", [])):
        errs.append(f"ui.audit.kinds는 {'/'.join(AUDIT_KINDS)}의 목록이어야 합니다")
    if not isinstance(au.get("extensions"), list):
        errs.append("ui.audit.extensions는 목록이어야 합니다")
    return out, errs


def norm(v: str) -> str:
    v = re.sub(r"\s+", " ", str(v).strip()).lower()
    m = re.fullmatch(r"#([0-9a-f])([0-9a-f])([0-9a-f])", v)
    return f"#{m.group(1) * 2}{m.group(2) * 2}{m.group(3) * 2}" if m else v


def bad_path(rel: str) -> bool:
    return not isinstance(rel, str) or not rel or rel.startswith("/") or ".." in Path(rel).parts


def is_design_explore(rel: str) -> bool:
    return rel == EXPLORE_DIR or rel.startswith(EXPLORE_DIR + "/")


def explore_findings(project: Path, files: list[str]) -> list[dict]:
    """배치 범위 파일에 디자인 탐색 산출물·미승인 디자인이 들어왔는지(설계 D4·EX6). 판정은 /product-design과 같은 pd_guard 규칙:
    동일·주석/공백만 다른 복사(explore_copy), 시안 CSS 부분 복사(explore_copy_partial), 경로 참조·심볼릭 링크(explore_reuse),
    탐색 후보 토큰(explore_token), 레퍼런스 원본(reference_asset_embedded), 미승인 자산(asset_unapproved). 시각적 유사성은 판정하지 않습니다."""
    if not (project / EXPLORE_DIR).is_dir() and not any(f.lower().endswith(GD.IMAGE_EXTS) for f in files):
        return []
    return GD.findings(project, files)


def is_preview(rel: str) -> bool:
    rel = (rel or "").replace("\\", "/").lstrip("./")
    return rel == PREVIEW_DIR or rel.startswith(PREVIEW_DIR + "/")


def export_found(project: Path, rel: str, name: str) -> bool:
    p = project / rel
    if not p.is_file():
        return False
    try:
        return re.search(rf"(?<![\w$]){re.escape(name)}(?![\w$])", p.read_text(encoding="utf-8", errors="replace")) is not None
    except OSError:
        return False


def uisys_cmps(project: Path) -> dict[str, dict]:
    text = strip_fences(read_text(project, UISYS_FILE))
    out = {}
    for k, b in blocks_by_heading(text, 3, "CMP").items():
        out[k] = {"name": re.sub(r"^###\s+CMP-\d{3}\s*:?\s*", "", b.splitlines()[0]).strip(),
                  **{key: field_line(b, label) for key, label in (("purpose", "용도"), ("variants", "변형"), ("states", "상태"),
                                                                 ("used_in", "사용 화면"), ("a11y", "접근성"))}}
    return out


# ---------------------------------------------------------------- 대응표(M3.1)
def empty_map() -> dict:
    return {"format": UI_MAP_FORMAT, "components": {}, "tokens": None, "exceptions": {"tokens": [], "audit": [], "log": []}, "history": []}


def load_map(project: Path) -> dict | None:
    p = project / UI_MAP_REL
    if not p.exists():
        return None
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        block("ui_map_invalid", f"{UI_MAP_REL}을 JSON으로 읽을 수 없습니다: {e}. 자동으로 고치지 않습니다.")
    if not isinstance(d, dict) or d.get("format") != UI_MAP_FORMAT:
        block("ui_map_invalid", f"{UI_MAP_REL}의 format이 {UI_MAP_FORMAT}가 아닙니다. 자동으로 고치지 않습니다.")
    d.setdefault("components", {}); d.setdefault("tokens", None); d.setdefault("history", [])
    ex = d.setdefault("exceptions", {}); ex.setdefault("tokens", []); ex.setdefault("audit", []); ex.setdefault("log", [])
    return d


def save_map(project: Path, d: dict, event: str, note: str = "") -> None:
    d["history"].append({"at": now(), "event": event, "note": note[:300]})
    write_owned(project, UI_MAP_REL, json.dumps(d, ensure_ascii=False, indent=2) + "\n")


def batches_by_id(plan: dict | None) -> dict:
    return {b["id"]: b for b in (plan or {}).get("batches", []) if isinstance(b, dict) and b.get("id")}


def dep_closure(plan: dict, bid: str) -> list[str]:
    bs, seen, stack = batches_by_id(plan), [], list(batches_by_id(plan).get(bid, {}).get("depends_on") or [])
    while stack:
        x = stack.pop()
        if x in seen or x not in bs:
            continue
        seen.append(x)
        stack += bs[x].get("depends_on") or []
    return seen


def comp_list(b: dict, key: str) -> list[str]:
    return [c for c in ((b.get("components") or {}).get(key) or []) if isinstance(c, str)]


def plan_conflicts(umap: dict | None, plan: dict | None) -> list[str]:
    """계획 검증에 더하는 대응표 대조 오류(대응표가 있을 때만). 이미 대응된 부품을 다시 새로 만드는 계획을 막습니다."""
    if not umap or not plan:
        return []
    errs = []
    comps = umap.get("components") or {}
    for b in batches_by_id(plan).values():
        for c in comp_list(b, "new"):
            m = comps.get(c)
            if not m:
                continue
            if m.get("source") in ("existing", "library"):
                errs.append(f"[cmp_already_mapped] {b['id']}이 {c}를 새로 만들려 하지만 대응표에 기존 부품({m.get('path') or m.get('package')} · {m.get('export')})이 있습니다. components.reuse로 옮기세요")
            elif m.get("source") == "built" and m.get("built_by") != b["id"]:
                errs.append(f"[cmp_already_mapped] {c}는 {m.get('built_by')}가 이미 만들었습니다({m.get('path')}). {b['id']}는 재사용해야 합니다")
    return errs


NEW_REASON_TYPES = ("policy", "deviation")
NEW_REASON_STATUSES = ("decided", "closed")


def candidate_conflicts(project: Path, plan: dict | None, prof: dict, uprof: dict, umap: dict | None, ledger_items,
                        started: set[str] | frozenset = frozenset()) -> tuple[list[str], list[str]]:
    """계획이 새로 만든다고 한 CMP(components.new)에 대응표에 없는 기존 후보 파일(CMP 표지·이름 일치)이 있으면 차단합니다.
    후보는 같은 부품이라는 확정이 아닙니다. 사용자가 같다고 확인하면 ui-map register → reuse, 다르다고 결정하면
    결정된 원장 항목(policy·deviation)을 components.new_reasons에 적습니다(새 승인 게이트 없이 계획 승인에 포함).
    started: 이미 시작·완료된 배치(계획 최초 승인 때 검사됨). 그 배치의 신규 CMP 파일은 그 배치가 만든 것이라 다시 검사하지 않습니다."""
    news = [(b, c) for b in batches_by_id(plan).values() if b["id"] not in started for c in comp_list(b, "new")]
    roots = uprof.get("component_roots") or prof["paths"].get("components") or []
    if not news or not roots:
        return [], []
    found = {x["cmp"]: x["candidates"] for x in candidates(project, prof, uprof, umap)["unmapped"] if x["candidates"]}
    if not found:
        return [], []
    items = {i["id"]: i for i in (ledger_items() if callable(ledger_items) else ledger_items or [])} \
        if any(((b.get("components") or {}).get("new_reasons") or {}).get(c) for b, c in news if c in found) else {}
    E, W = [], []
    for b, c in news:
        files = found.get(c)
        if not files:
            continue
        desc = ", ".join(f"{f['path']}({f['why']})" for f in files)
        reasons = (b.get("components") or {}).get("new_reasons")
        reason = reasons.get(c) if isinstance(reasons, dict) else None
        it = items.get(reason) if isinstance(reason, str) else None
        if it and it.get("type") in NEW_REASON_TYPES and it.get("status") in NEW_REASON_STATUSES:
            W.append(f"[new_despite_candidate] {b['id']}: {c}에 기존 후보({desc})가 있지만 원장 {reason}의 결정에 따라 새로 만듭니다")
            continue
        bad = (f" (components.new_reasons.{c} = {reason}: 결정된 policy·deviation 원장 항목이 아닙니다)" if reason else "")
        E.append(f"[unmapped_candidate_exists] {b['id']}: {c}를 새로 만들려 하지만 대응표에 없는 기존 후보 파일이 있습니다: {desc}.{bad} "
                 f"후보는 표지·이름으로 찾은 것이라 같은 부품인지는 사용자가 확인합니다. 같으면 사용자 확인 후 "
                 f"ui-map register --cmp {c} --path <파일> --export <이름> --note '<사용자 문장>'으로 등록하고 components.reuse로 옮깁니다. "
                 f"다른 부품이면 ledger add --type policy로 근거를 남기고 decide로 사용자 결정을 받은 뒤 components.new_reasons.{c}에 그 ID를 적습니다")
    return E, W


def map_problems(project: Path, umap: dict, plan: dict | None, st: dict | None, batch: str | None = None, exts=None) -> dict:
    """대응표 자체 검사 + 계획·배치 상태 대조 + (배치 지정 시) 코드 중복 탐지."""
    E, W = [], []
    cmps04 = uisys_cmps(project)
    comps = umap.get("components") or {}
    by_part: dict[tuple, list[str]] = {}
    for c, m in sorted(comps.items()):
        if c not in cmps04:
            E.append(f"[unknown_cmp] {c}: 승인된 04 문서에 없는 컴포넌트입니다(폐기되었거나 오타)")
        src = m.get("source")
        if src not in SOURCES:
            E.append(f"[map_format] {c}: source는 {'/'.join(SOURCES)} 중 하나여야 합니다")
            continue
        if not m.get("export"):
            E.append(f"[map_format] {c}: export(코드에서 쓰는 이름)가 필요합니다")
        path = m.get("path")
        if src == "library":
            if not m.get("package"):
                E.append(f"[map_format] {c}: library 부품은 package가 필요합니다")
        elif bad_path(path):
            E.append(f"[map_format] {c}: path는 저장소 안 상대 경로여야 합니다")
            continue
        if path:
            if is_preview(path):
                E.append(f"[preview_reuse] {c}: {path}는 디자인 프리뷰입니다. 프리뷰 코드는 제품 코드로 재사용하지 않습니다(시각 참고만)")
            elif is_protected(path):
                E.append(f"[protected_path] {c}: {path}는 다른 Skill의 보호 경로입니다")
            elif not (project / path).is_file():
                E.append(f"[path_missing] {c}: {path}가 없습니다")
            elif m.get("export") and not export_found(project, path, m["export"]):
                E.append(f"[export_not_found] {c}: {path}에서 {m['export']}를 찾을 수 없습니다")
            by_part.setdefault((path, m.get("export")), []).append(c)
        if src == "built" and not m.get("built_by"):
            E.append(f"[map_format] {c}: built 부품은 built_by(만든 배치)가 필요합니다")
    for (path, exp), cs in by_part.items():
        if len(cs) > 1:
            W.append(f"[shared_part] {', '.join(cs)}가 같은 부품({path} · {exp})에 대응됩니다(의도한 것이면 무시)")
    E += plan_conflicts(umap, plan)
    bs = batches_by_id(plan)
    stb = (st or {}).get("batches") or {}
    new_anywhere = {c for b in bs.values() for c in comp_list(b, "new")}
    for b in bs.values():
        if stb.get(b["id"], {}).get("status") in DONE:
            for c in comp_list(b, "new"):
                if c not in comps:
                    E.append(f"[new_not_registered] {b['id']}가 끝났는데 새로 만든 {c}가 대응표에 없습니다(ui-map register --source built)")
        for c in comp_list(b, "reuse"):
            if c not in comps and c not in new_anywhere:
                W.append(f"[reuse_unmapped] {b['id']}가 재사용하는 {c}가 대응표에도 다른 배치의 신규 목록에도 없습니다")
    dup = []
    if batch:
        b = bs.get(batch)
        if not b:
            block("unknown_batch", f"계획에 {batch} 배치가 없습니다.")
        allow = (b.get("paths") or {}).get("allow") or []
        files = [rel for rel in walk(project, None, ["node_modules", "dist", ".git", PREVIEW_DIR], exts or TEXT_EXT)
                 if in_patterns(rel, allow) and not is_test_path(rel)]
        dup, de, dw = duplicate_findings(project, files, comps)
        E += de
        W += dw
    return {"ok": not E, "errors": E, "warnings": W, "duplicates": dup,
            "counts": {"mapped": len(comps), "cmp_04": len(cmps04), "unmapped": sorted(c for c in cmps04 if c not in comps)}}


def duplicate_findings(project: Path, files: list[str], comps: dict, texts: dict[str, str] | None = None) -> tuple[list[dict], list[str], list[str]]:
    """대응되지 않은 파일이 이미 대응된 CMP의 **구현 표지**를 갖거나(중복 구현), 대응된 부품과 이름이 같은지(중복 의심).
    구현 표지는 pb_scan.cmp_markers 기준입니다(머리 선언 주석, data-cmp 렌더). 주석·문장 속 참조는 소유권 근거가 아닙니다.
    data-cmp는 그 파일이 대응 부품을 import하지 않고 직접 렌더할 때만 중복입니다(감싸는 사용처 제외).
    texts가 있으면 그 내용(ui-guard의 스냅샷)을 쓰고, 없으면 파일을 읽습니다."""
    mapped_paths = {m.get("path"): c for c, m in comps.items() if m.get("path")}
    exports = {m.get("export"): c for c, m in comps.items() if m.get("export")}
    dup, E, W = [], [], []
    for rel in files:
        if rel in mapped_paths:
            continue
        if texts is not None and rel in texts:
            txt = texts[rel] or ""
        else:
            try:
                txt = (project / rel).read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
        mk = cmp_markers(txt)
        impl = set(mk["declared"]) | {c for c in mk["rendered"] if c in comps and not imports_mapped(txt, comps[c])}
        for c in sorted(impl):
            if c in comps and comps[c].get("path") != rel:
                dup.append({"file": rel, "cmp": c, "mapped": comps[c].get("path") or comps[c].get("package")})
                E.append(f"[duplicate_component] {rel}가 {c} 표지를 갖고 있지만 {c}는 이미 {comps[c].get('path') or comps[c].get('package')}에 대응됩니다")
        stem = Path(rel).stem
        if stem in exports and comps[exports[stem]].get("path") != rel:
            W.append(f"[possible_duplicate] {rel}의 이름이 대응된 부품 {exports[stem]}({comps[exports[stem]].get('path')})과 같습니다")
    return dup, E, W


def imports_mapped(text: str, entry: dict) -> bool:
    """파일이 대응된 부품(경로 파일 이름·라이브러리 패키지·export 이름)을 import하는지(정적 근사)."""
    if entry.get("path") and import_re(Path(entry["path"]).stem).search(text):
        return True
    pkg = re.sub(r"(?<=.)@[^/@]*$", "", entry.get("package") or "")  # 'lib@1.2'·'@scope/lib@1.2' → 이름만
    if pkg and re.search(rf"""from\s+['"]{re.escape(pkg)}(?:/[^'"]*)?['"]""", text):
        return True
    exp = entry.get("export")
    return bool(exp and re.search(rf"\bimport\b[^;]*?(?<![\w$]){re.escape(exp)}(?![\w$])[^;]*?\bfrom\b", text, re.S))


def candidates(project: Path, prof: dict, uprof: dict, umap: dict | None) -> dict:
    """기존 부품 → CMP 대응 후보(읽기 전용). 파일의 'CMP-xxx' 표지 또는 파일 이름과 CMP 이름 일치. 프리뷰는 제외."""
    from pb_scan import component_inventory  # 지역 import(순환 방지)
    roots = uprof.get("component_roots") or prof["paths"].get("components") or []
    src = [f for f in walk(project, prof["paths"].get("source") or None, (prof["paths"].get("exclude") or []) + [PREVIEW_DIR], code_exts(uprof))
           if not is_preview(f)]
    cmps04 = uisys_cmps(project)
    inv = component_inventory(project, roots, src, {k: v["name"] for k, v in cmps04.items()})
    mapped = (umap or {}).get("components") or {}
    out = []
    for c in sorted(cmps04):
        if c in mapped:
            continue
        files = [f for f in inv["cmp_candidates"].get(c, []) if not is_preview(f)]
        out.append({"cmp": c, "name": cmps04[c]["name"], "candidates": [
            {"path": f, "export_guess": Path(f).stem,
             "why": "CMP 표지" if c in next((x["cmp_markers"] for x in inv["files"] if x["file"] == f), []) else "이름 일치"} for f in files]})
    return {"roots": roots, "unmapped": out, "files_scanned": len(inv["files"]),
            "note": "후보일 뿐입니다. 사용자 확인을 받은 뒤 ui-map register --source existing --note로 등록합니다."}


# ---------------------------------------------------------------- 토큰(M3.1)
def approved_tokens(project: Path) -> tuple[dict[str, str], str]:
    """승인된 토큰 이름·값. v2 테마 계약이 있으면 테마 적용값(+테마에 없는 04 값), 아니면 04 표."""
    p = project / DESIGN_STATE_REL
    if p.exists():
        dst = read_design_state(project)
        rel = (dst.get("config") or {}).get("theme_file")
        if rel and (dst.get("config") or {}).get("workflow") == "v2" and read_theme(project, rel)["contract"]:
            tc = theme_check(project, dst)
            if tc.get("effective_tokens") is not None:
                return dict(tc["effective_tokens"]), f"theme:{rel}"
    return parse_tokens(read_text(project, UISYS_FILE)), UISYS_FILE


def theme_approval(project: Path) -> dict:
    """승인 당시 테마와 현재 테마 비교(EX8). 승인 기록(게이트 켜짐: Design Direction, 아니면 프리뷰)의 theme_hash와 현재 파일 해시.
    status: approved(같음) | changed_since_approval(다름 — 현재 값은 승인값이 아님) | not_approved(승인 기록 없음) | no_theme."""
    p = project / DESIGN_STATE_REL
    try:
        dst = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
    except (json.JSONDecodeError, UnicodeDecodeError):
        dst = None
    if not isinstance(dst, dict) or not isinstance(dst.get("config") or {}, dict) or not isinstance(dst.get("stages") or {}, dict):
        return {"status": "design_state_invalid", "theme_file": None}
    rel = (dst.get("config") or {}).get("theme_file")
    if not rel or (dst.get("config") or {}).get("workflow") != "v2":
        return {"status": "no_theme", "theme_file": rel}
    cur = sha_file(project / rel) if (project / rel).is_file() else "missing"
    stages = dst.get("stages") or {}
    gate = bool(((dst.get("config") or {}).get("gates") or {}).get("design_direction"))
    order = ("design_direction", "preview") if gate else ("preview", "design_direction")
    for stg in order:
        s = stages.get(stg) or {}
        rec = s.get("approved") if s.get("status") == "approved" else None
        h = (rec or {}).get("theme_hash")
        if h:
            return {"status": "approved" if h == cur else "changed_since_approval", "theme_file": rel, "stage": stg,
                    "approved_revision": rec.get("revision"), "approved_hash": h, "current_hash": cur}
    return {"status": "not_approved", "theme_file": rel, "current_hash": cur}


def resolve_vars(vars_: dict[str, str]) -> dict[str, str]:
    """같은 파일 안의 var(--x) 참조를 풉니다(최대 5단계). 외부 참조는 그대로 둡니다."""
    out = {}
    for k, v in vars_.items():
        cur = v
        for _ in range(5):
            m = re.fullmatch(r"var\(\s*(--[A-Za-z0-9_-]+)\s*(?:,[^)]*)?\)", cur.strip())
            if not m or m.group(1) not in vars_:
                break
            cur = vars_[m.group(1)]
        out[k] = cur
    return out


def token_check(project: Path, umap: dict) -> dict:
    cfg = umap.get("tokens")
    if not cfg:
        block("tokens_not_configured", "대응표에 토큰 출력이 설정되지 않았습니다. ui-map tokens --file <CSS 파일> --note로 설정하세요.")
    approved, source = approved_tokens(project)
    if not approved:
        block("no_approved_tokens", f"승인된 토큰이 없습니다({UISYS_FILE}의 토큰 표 또는 v2 테마 계약).")
    fmt = cfg.get("format", "css-vars")
    exc = {e["token"]: e for e in umap["exceptions"]["tokens"]}
    res = {"source": source, "format": fmt, "file": cfg.get("file"), "missing": [], "mismatch": [], "excepted": [], "extra": [],
           "stale_exceptions": sorted(t for t in exc if t not in approved)}
    pattern = cfg.get("var_pattern") or "--{dashed}"
    aliases = cfg.get("aliases") or {}
    if fmt == "css-vars":
        rel = cfg.get("file")
        if bad_path(rel) or is_preview(rel) or is_protected(rel):
            block("token_output_invalid", f"토큰 출력 파일 {rel}은 제품 코드 안 상대 경로여야 합니다(프리뷰·보호 경로 불가).")
        f = project / rel
        cur = resolve_vars(parse_css_vars(f.read_text(encoding="utf-8"))) if f.is_file() else {}
        res["file_exists"] = f.is_file()
        name_of = {t: aliases.get(t) or css_var_name(t, pattern) for t in approved}
        got = {t: cur.get(name_of[t]) for t in approved}
        res["extra"] = sorted(set(cur) - set(name_of.values()))
        res["expected_css"] = ":root {\n" + "".join(f"  {name_of[t]}: {approved[t]};\n" for t in sorted(approved)) + "}\n"
    elif fmt == "command":
        cmd = cfg.get("export")
        if not cmd:
            block("token_output_invalid", "format=command에는 export(토큰 이름→값 JSON을 출력하는 프로젝트 명령)가 필요합니다.")
        try:
            p = subprocess.run(cmd, shell=True, cwd=project, capture_output=True, text=True, timeout=int(cfg.get("timeout", 120)))
        except subprocess.TimeoutExpired:
            block("token_export_failed", "토큰 내보내기 명령이 시간 안에 끝나지 않았습니다.", command=cmd)
        try:
            data = json.loads(p.stdout)
            assert isinstance(data, dict)
        except (json.JSONDecodeError, AssertionError):
            block("token_export_failed", "토큰 내보내기 명령의 출력이 {토큰 이름: 값} JSON이 아닙니다.", command=cmd, exit=p.returncode,
                  tail=(p.stdout + p.stderr)[-600:])
        got = {t: (str(data[aliases.get(t, t)]) if aliases.get(t, t) in data else None) for t in approved}
        res["extra"] = sorted(set(data) - {aliases.get(t, t) for t in approved})
    else:
        block("token_output_invalid", f"tokens.format은 {'/'.join(TOKEN_FORMATS)} 중 하나여야 합니다.")
    for t in sorted(approved):
        v = got.get(t)
        prob = None
        if v is None:
            prob = {"token": t, "kind": "missing", "expected": approved[t]}
        elif norm(v) != norm(approved[t]):
            prob = {"token": t, "kind": "mismatch", "expected": approved[t], "actual": v}
        if prob and t in exc:
            res["excepted"].append({**prob, "reason": exc[t]["reason"]})
        elif prob:
            res["missing" if prob["kind"] == "missing" else "mismatch"].append(prob)
    res["counts"] = {"approved": len(approved), "matched": len(approved) - len(res["missing"]) - len(res["mismatch"]) - len(res["excepted"]),
                     "missing": len(res["missing"]), "mismatch": len(res["mismatch"]), "excepted": len(res["excepted"])}
    res["ok"] = not res["missing"] and not res["mismatch"]
    ta = theme_approval(project) if source.startswith("theme:") else {"status": "no_theme"}
    res["theme_approval"] = ta
    res["expected_basis"] = "approved"
    if ta["status"] == "changed_since_approval":
        # 승인 당시 테마 내용은 해시만 남아 있어 복원할 수 없습니다. 현재 테마 값을 '승인값'으로 표시하지 않고 검사를 실패시킵니다(EX8 수정).
        res["expected_basis"] = "current_theme_unapproved"
        for x in res["missing"] + res["mismatch"] + res["excepted"]:
            x["expected_basis"] = "current_theme_unapproved"
        res["ok"] = False
        res["theme_changed_since_approval"] = True
    elif ta["status"] == "design_state_invalid":
        res["expected_basis"] = "unknown"
        res["ok"] = False
        res.setdefault("errors", []).append("디자인 상태 파일(.ai-workflow/design.json)의 형식이 올바르지 않아 승인 테마를 확인할 수 없습니다(design_state_invalid)")
    return res


def audit_files(project: Path, prof: dict, uprof: dict, plan: dict | None, batch: str | None, umap: dict) -> list[str]:
    exts = tuple(uprof["audit"]["extensions"])
    tok_file = (umap.get("tokens") or {}).get("file")
    exclude = (prof["paths"].get("exclude") or []) + ["node_modules", "dist", ".git", PREVIEW_DIR]
    if batch:
        b = batches_by_id(plan).get(batch)
        if not b:
            block("unknown_batch", f"계획에 {batch} 배치가 없습니다.")
        pats = ((b.get("paths") or {}).get("allow") or []) + ((b.get("paths") or {}).get("shared") or [])
        files = [f for f in walk(project, None, exclude, exts) if in_patterns(f, pats)]
    else:
        files = walk(project, prof["paths"].get("source") or None, exclude, exts)
    return [f for f in files if f.endswith(exts) and not is_test_path(f) and f != tok_file and not is_preview(f) and not is_protected(f)]


def audit_text(rel: str, text: str, kinds: list[str], exc: list[dict]) -> tuple[list[dict], list[dict]]:
    """한 파일 내용의 직접 값(color·length) 판정. 주석 줄은 건너뜁니다. (findings, excepted)"""
    findings, excepted = [], []
    for n, line in enumerate(text.splitlines(), 1):
        s = line.strip()
        if s.startswith(("//", "/*", "*", "<!--")):
            continue
        hits = []
        if "color" in kinds:
            hits += [("color", m.group(1)) for m in COLOR_RE.finditer(line)]
        if "length" in kinds:
            hits += [("length", m.group(1)) for m in LENGTH_RE.finditer(line)]
        for kind, val in hits:
            rec = {"file": rel, "line": n, "kind": kind, "value": val}
            hit = next((e for e in exc if fnmatch.fnmatch(rel, e["path"]) and (not e.get("value") or norm(e["value"]) == norm(val))), None)
            (excepted if hit else findings).append({**rec, **({"reason": hit["reason"]} if hit else {})})
    return findings, excepted


def token_audit(project: Path, prof: dict, uprof: dict, plan: dict | None, batch: str | None, umap: dict) -> dict:
    kinds = uprof["audit"]["kinds"]
    exc = umap["exceptions"]["audit"]
    findings, excepted = [], []
    for rel in audit_files(project, prof, uprof, plan, batch, umap):
        try:
            text = (project / rel).read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        f, x = audit_text(rel, text, kinds, exc)
        findings += f
        excepted += x
    mode = uprof["audit"]["mode"]
    return {"ok": mode == "warn" or not findings, "mode": mode, "kinds": kinds, "findings": findings, "excepted": excepted,
            "counts": {"findings": len(findings), "excepted": len(excepted)},
            "note": "직접 값은 승인된 토큰(CSS 변수 등)으로 바꾸거나, 프로젝트가 허용한 예외로 등록합니다(ui-map except --audit-path)."}


# ---------------------------------------------------------------- UI Brief(M3.2)
def section_table(block_text: str, keyword: str) -> list[list[str]]:
    """`### <keyword>…` 아래 첫 표의 데이터 행(머리·구분선 제외)."""
    lines = block_text.splitlines()
    rows, in_sec, seen_head = [], False, False
    for line in lines:
        if re.match(r"^#{3,4}\s", line):
            if in_sec and (rows or seen_head):
                break
            in_sec = keyword in line
            seen_head = False
            continue
        if not in_sec or not line.lstrip().startswith("|"):
            if in_sec and rows and not line.strip():
                break
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if re.match(r"^:?-{2,}", cells[0] or ""):
            continue
        if not seen_head:
            seen_head = True
            continue
        rows.append(cells)
    return rows


def dd_vd_blocks(project: Path) -> dict[str, dict]:
    text = strip_fences(re.sub(r"<!--.*?-->", "", read_text(project, DD_FILE), flags=re.S))
    out = {}
    for k, b in blocks_by_heading(text, 3, "VD").items():
        out[k] = {"title": re.sub(r"^###\s+VD-\d{3}\s*:?\s*", "", b.splitlines()[0]).strip(), "decision": field_line(b, "결정"),
                  "status": (field_line(b, "상태").split() or [""])[0], "related": field_line(b, "관련")}
    return out


def ac_states(project: Path) -> dict[str, list[str]]:
    from pb_core import table_rows  # 지역 import(이름 충돌 방지)
    doc = strip_fences(read_text(project, TRACE_FILE))
    return {a: sorted(set(re.findall(r"SCR-\d{3}-ST\d+", cells[0] if cells else ""))) for a, cells in table_rows(doc, r"AC-\d{3}").items()}


def screen_brief(sid: str, info: dict, acs_here: list[dict], prio: str | None) -> dict:
    b = info["block"]
    states = []
    for cells in section_table(b, "상태"):
        sid_cell = cells[0] if cells else ""
        label = cells[1] if len(cells) > 1 else ""
        behavior = cells[2] if len(cells) > 2 else ""
        defined = bool(re.fullmatch(rf"{sid}-ST\d+", sid_cell)) and "해당 없음" not in behavior
        states.append({"id": sid_cell if defined else None, "label": label, "behavior": behavior, "defined": defined,
                       "required": defined and prio == "Must"})
    actions = [{"action": c[0], "result": c[1] if len(c) > 1 else "", "refs": sorted(set(re.findall(r"(?:AC|SCR|UXD|FR)-\d{3}(?:-ST\d+)?", " ".join(c))))}
               for c in section_table(b, "행동") if c and c[0] and c[0] not in ("...", "…")]
    inputs = [{"input": c[0], "rule": c[1] if len(c) > 1 else "", "error": c[2] if len(c) > 2 else ""}
              for c in section_table(b, "입력") if c and c[0] and c[0] not in ("...", "…")]
    info_rows = [{"order": c[0], "info": c[1] if len(c) > 1 else "", "source": c[2] if len(c) > 2 else "", "visibility": c[3] if len(c) > 3 else ""}
                 for c in section_table(b, "정보") if len(c) > 1 and c[1] not in ("...", "…")]
    return {
        "name": re.sub(r"^##\s+SCR-\d{3}\s*:?\s*", "", b.splitlines()[0]).strip(),
        "purpose": field_line(b, "목적"), "role": field_line(b, "역할"), "platform": info["platform"], "route": field_line(b, "경로"),
        "trace": sorted(info["trace"]), "uxd": sorted(info["uxd"]), "entry_exit": field_line(b, "진입 / 이탈"), "priority": prio,
        "states": states, "actions": actions, "inputs": inputs, "info": info_rows, "components": sorted(info["cmp"]), "acs": acs_here,
    }


SOURCES_SCOPE = "screen-v1"


def stored_brief_legacy(project: Path, bid: str) -> bool:
    """저장된 Brief가 이전 형식(원천 문서 전체 해시)인지. 이전 형식이면 같은 방식으로 계산해 기존 Brief·UI Plan 검증을 낡게 하지 않습니다."""
    stored = read_json(project, ui_rel(bid, "brief.json"))
    return bool(stored) and "sources_scope" not in stored


def scoped_sources(project: Path, plan: dict, bid: str, screens: list[str], sinfo: dict) -> dict:
    """화면·실제 의존 범위 단위 원천 해시: 02는 이 배치 화면(소유·touches) 블록만, 05는 이 화면·이 배치 AC를 적은 줄만,
    구현 계획은 이 배치와 선행 배치 정의만. 다른 화면·배치만 바뀌면 이 배치의 Brief가 낡지 않습니다(04·07·대응표·테마는 전체 해시 그대로)."""
    bs = batches_by_id(plan)
    b = bs[bid]
    keys = set(screens) | set(b.get("acs") or [])
    trace = (project / TRACE_FILE).read_text(encoding="utf-8") if (project / TRACE_FILE).is_file() else ""
    out = {f"{SCREENS_FILE}#screens": digest({x: (sinfo.get(x) or {}).get("block") for x in sorted(screens)}),
           f"{TRACE_FILE}#rows": digest([ln for ln in trace.splitlines() if any(re.search(rf"(?<![\w-]){re.escape(k)}(?![\d])", ln) for k in keys)]),
           f"{PLAN_JSON_REL}#batches": digest({x: bs.get(x) for x in [bid] + dep_closure(plan, bid)})}
    for rel in (UISYS_FILE, DD_FILE, UI_MAP_REL):
        out[rel] = sha_file(project / rel)
    return out


def build_brief(project: Path, st: dict, plan: dict, bid: str, prof: dict, uprof: dict, dinfo: dict, model: dict, umap: dict | None,
                legacy_sources: bool | None = None) -> dict:
    bs = batches_by_id(plan)
    b = bs[bid]
    sinfo = screen_info(project)
    acst = ac_states(project)
    cmps04 = uisys_cmps(project)
    vds = {k: v for k, v in dd_vd_blocks(project).items() if v["status"] == "승인"}
    gsrc = GD.official_design(project)
    if gsrc["design_direction_approved"]:  # EX6: 승인 기록의 VD만(승인 이후 07에서 '승인'으로 바꾼 후보는 쓰지 않음)
        dropped = sorted(k for k in vds if k not in gsrc["approved_vds"])
        vds = {k: v for k, v in vds.items() if k in gsrc["approved_vds"]}
        if dropped:
            warnings_pre = [f"{', '.join(dropped)}: 07에는 '승인'이지만 Design Direction 승인 기록에 없는 VD입니다(쓰지 않음, 재승인 필요)"]
        else:
            warnings_pre = []
    else:
        warnings_pre = []
    comps_map = (umap or {}).get("components") or {}
    deps = dep_closure(plan, bid)
    warnings = list(warnings_pre)
    targets = (st.get("batches", {}).get(bid) or {}).get("ac_targets") or {}
    batch_acs = [a for a in b.get("acs") or [] if a in model["AC"]]
    screens, touches = {}, {}
    pv_manifest = {}
    mp = project / PREVIEW_DIR / "preview.manifest.json"
    if mp.is_file():
        try:
            pv_manifest = (json.loads(mp.read_text(encoding="utf-8")).get("screens") or {})
        except json.JSONDecodeError:
            pv_manifest = {}
    for s in b.get("screens") or []:
        if s not in sinfo:
            warnings.append(f"{s}: {SCREENS_FILE}에 화면 블록이 없습니다")
            continue
        here = []
        for a in batch_acs:
            sts = [x for x in acst.get(a, []) if x.startswith(s + "-")]
            if sts or s in model["ac_screens"].get(a, []):
                here.append({"id": a, "title": model["AC"][a]["title"], "priority": model["AC"][a]["priority"], "states": sts,
                             "target_level": targets.get(a)})
        prios = [x["priority"] for x in here] + [model["US"].get(u, {}).get("priority") for u in sinfo[s]["trace"] if u.startswith("US-")]
        prio = "Must" if "Must" in prios else ("Should" if "Should" in prios else ("Could" if "Could" in prios else None))
        sb = screen_brief(s, sinfo[s], here, prio)
        rel_cmps = set(sb["components"])
        sb["vd"] = [{"id": k, "title": v["title"], "decision": v["decision"]} for k, v in sorted(vds.items())
                    if s in v["related"] or rel_cmps & set(re.findall(r"CMP-\d{3}", v["related"]))]
        pv = pv_manifest.get(s) if isinstance(pv_manifest.get(s), dict) else None
        sb["preview_reference"] = ({"file": f"{PREVIEW_DIR}/{pv['file']}" if pv.get("file") else None, "states": pv.get("states"),
                                    "use": "visual_reference_only"} if pv and not pv.get("skip") else None)
        if not any(x["defined"] for x in sb["states"]):
            warnings.append(f"{s}: 상태 표에서 정의된 상태(ID)를 찾지 못했습니다")
        screens[s] = sb
    for s in b.get("touches") or []:
        if s in sinfo:
            touches[s] = {"name": re.sub(r"^##\s+SCR-\d{3}\s*:?\s*", "", sinfo[s]["block"].splitlines()[0]).strip(),
                          "states": sorted(sinfo[s]["states"])}
    cmp_ids = sorted(set(comp_list(b, "reuse")) | set(comp_list(b, "new")) | {c for sb in screens.values() for c in sb["components"]})
    components = {}
    for c in cmp_ids:
        if c in comps_map:
            role = "reuse_mapped"
        elif c in comp_list(b, "new"):
            role = "new_here"
        else:
            owner = next((d for d in deps if c in comp_list(bs[d], "new")), None)
            role = f"new_in:{owner}" if owner else "unplanned"
        if role == "unplanned":
            warnings.append(f"{c}: 대응표에도 이 배치·선행 배치의 신규 목록에도 없습니다(계획 보완 필요)")
        components[c] = {**(cmps04.get(c) or {"name": "", "missing_in_04": True}), "role": role, "mapping": comps_map.get(c)}
    approved, tsource = approved_tokens(project)
    gvds = [{"id": k, "title": v["title"], "decision": v["decision"]} for k, v in sorted(vds.items())
            if not re.search(r"(?:SCR|CMP)-\d{3}", v["related"])]
    data_tasks = [t for t in b.get("tasks") or [] if t.get("layer") in ("api", "be", "db")]
    providers = [{"batch": d, "tasks": [t for t in bs[d].get("tasks") or [] if t.get("layer") in ("api", "be")]} for d in deps]
    contract = uprof.get("api_contract") or ""
    legacy = stored_brief_legacy(project, bid) if legacy_sources is None else legacy_sources
    if legacy:
        sources = {rel: sha_file(project / rel) for rel in (SCREENS_FILE, UISYS_FILE, TRACE_FILE, DD_FILE, PLAN_JSON_REL, UI_MAP_REL)}
    else:
        sources = scoped_sources(project, plan, bid, list(screens) + [x for x in (b.get("touches") or []) if x in sinfo], sinfo)
    if tsource.startswith("theme:"):
        sources[tsource[6:]] = sha_file(project / tsource[6:])
    brief = {
        "format": BRIEF_FORMAT, "batch": bid, "title": b.get("title"), "kind": b.get("kind"), "goal": b.get("goal"),
        "plan_revision": st["plan"].get("revision"),
        "design": {"level": dinfo.get("level"), "workflow": dinfo.get("workflow"), "basis": dinfo.get("basis"),
                   "waiver": (st.get("batches", {}).get(bid) or {}).get("waiver")},
        "screens": screens, "touches": touches, "components": components,
        "tokens": {"source": tsource, "approved": approved, "output": (umap or {}).get("tokens"),
                   "theme_approval": theme_approval(project) if tsource.startswith("theme:") else {"status": "no_theme"}},
        "visual_decisions_global": gvds,
        "data": {"tasks": data_tasks, "providers": providers, "api_contract": {"path": contract, "exists": bool(contract) and (project / contract).is_file()}},
        "acs": batch_acs, "test_plan": b.get("test_plan") or [], "paths": b.get("paths") or {}, "depends_on": b.get("depends_on") or [],
        "rules": [
            "승인된 UX Spec·Design Direction·토큰만 따릅니다. 명세에 없는 정보·행동·정책은 구현하지 않고 원장(ledger)에 올립니다.",
            "대응표에 있는 컴포넌트는 반드시 재사용합니다. 같은 컴포넌트를 새로 만들지 않습니다.",
            "색·간격 등은 승인된 토큰(토큰 출력 파일의 변수)으로 씁니다. 직접 값은 프로젝트가 허용한 예외만.",
            "design-preview/는 시각 참고만 합니다. import·복사하지 않습니다.",
            "design-explore/(디자인 탐색 시안·후보 테마·후보 VD·탐색 자산)는 승인 전 실험 자료입니다. 복사·import·참조하지 않고, 승인된 VD·테마·권리 확인 자산(design_sources)만 씁니다.",
            "UI Plan(.ai-workflow/build/ui/<배치>/plan.json)을 쓰고 ui-plan-validate가 통과한 뒤 구현합니다.",
        ],
        "sources": sources, "warnings": warnings,
    }
    if not legacy:
        brief["sources_scope"] = SOURCES_SCOPE
    brief["layout"] = layout_info(project, list(screens), approved)
    brief["design_sources"] = GD.brief_sources(project, list(screens))  # EX6: 공식 근거(승인 VD·권리 확인 자산), 탐색 선택은 출처로만
    if b.get("touches"):  # touches가 있는 배치만(소유 화면만 있는 배치의 Brief는 이전과 같음)
        brief["touched"] = touched_info(project, plan, b, sinfo, acst, model, batch_acs, vds, targets, warnings)
    vb = visual_basis_info(project, list(screens) + list(touches))
    if vb:  # 시각 기준이 제품 구현인 화면이 있을 때만(없으면 Brief는 이전과 같음)
        brief["visual_basis"] = vb
    brief["digest"] = brief_digest(brief)
    return brief


def visual_basis_info(project: Path, screens: list[str]) -> dict | None:
    """화면별 현재 시각 기준(읽기 전용). Direct 변경으로 시각 기준이 '승인 문서 + 검증된 제품 구현'으로 옮겨진 화면(source: product)과
    진행 중 Direct 변경 패키지의 화면(source: product_pending)은 design-preview가 낡은 참고입니다 — 프리뷰를 시각 기준(visual_ref)으로 쓰지 않습니다.
    Brief digest에서 뺍니다(공식화로 기준이 옮겨져도 이미 검증된 Brief·UI Plan이 낡지 않게). UI Plan 검증은 매번 지금 값으로 다시 계산합니다."""
    try:
        import pd_change as PCH  # noqa: PLC0415
        from pd_core import active_package, contract_design_path  # noqa: PLC0415
        st = json.loads((project / ".ai-workflow/design.json").read_text(encoding="utf-8"))
        vb = PCH.visual_basis(st)
    except (OSError, ValueError, ImportError):
        return None
    pk = active_package(project) or {}
    c = ((pk.get("contract") or {}).get("scope")) or {}
    pending = {str(x).split("-ST")[0] for x in ((c.get("design") or {}).get("screens") or [])} \
        if not pk.get("invalid") and contract_design_path(c) == "direct" else set()
    out = {}
    for sid in screens:
        hits = PCH.basis_for_screen(vb, sid)
        if hits:
            out[sid] = {"source": "product", "entries": [{k: h.get(k) for k in ("target", "package", "amendment", "batch", "run_id", "states")} for h in hits]}
        elif sid in pending:
            out[sid] = {"source": "product_pending", "package": pk.get("id")}
    if not out:
        return None
    return {"screens": out, "note": "이 화면들의 시각 기준은 승인 디자인 문서(02·04·07)와 디자인 시스템(토큰·공통 컴포넌트), 검증된 제품 구현입니다. "
                                    "design-preview의 해당 화면은 낡은 참고이며 시각 기준(visual_ref)으로 쓸 수 없습니다(preview_superseded)."}


# ---------------------------------------------------------------- touches 화면(M3 P1): 소유하지 않지만 이 배치가 바꾸는 화면
TOUCHED_RULES = "touched-v1"
TOUCHED_VIA_FIXED = ("layout", "screen")  # 배치 CMP 외의 변경 경로: 공통 레이아웃·패턴, 그 화면 고유 코드
TOUCHED_NOTE = ("이 배치가 소유하지 않지만 바꾸는 화면입니다. 화면마다 증거를 내지 않고, 변경 경로(via)마다 대표 화면의 상태에서 증거를 냅니다. "
                "affected_via = 이 배치가 다루는 CMP 중 그 화면에 있는 것(수정 영향 후보), referenced = 화면에 있지만 이 배치가 다루지 않는 CMP(참조).")


def touched_info(project: Path, plan: dict, b: dict, sinfo: dict, acst: dict, model: dict, batch_acs: list[str], vds: dict,
                 targets: dict, warnings: list[str]) -> dict:
    """touches 화면 명세: 상태·CMP(영향/참조 구분)·이 배치 AC·VD(화면·부품 경유 구분)·레이아웃 원문. Brief digest에서는 제외하고
    자체 digest로 무결성을 확인합니다(원천 문서 해시는 Brief sources에 있어 명세가 바뀌면 Brief digest도 바뀜)."""
    owners = {s: x.get("id") for x in plan.get("batches") or [] for s in x.get("screens") or []}
    batch_cmps = set(comp_list(b, "reuse")) | set(comp_list(b, "new"))
    lay = screen_layouts(project)
    screens = {}
    for s in b.get("touches") or []:
        if s not in sinfo:
            warnings.append(f"{s}(touches): {SCREENS_FILE}에 화면 블록이 없습니다")
            continue
        here = []
        for a in batch_acs:
            sts = [x for x in acst.get(a, []) if x.startswith(s + "-")]
            if sts:
                here.append({"id": a, "title": model["AC"][a]["title"], "priority": model["AC"][a]["priority"], "states": sts,
                             "target_level": targets.get(a)})
        prios = [model["US"].get(u, {}).get("priority") for u in sinfo[s]["trace"] if u.startswith("US-")]
        prio = "Must" if "Must" in prios else ("Should" if "Should" in prios else ("Could" if "Could" in prios else None))
        sb = screen_brief(s, sinfo[s], here, prio)
        comps = set(sb["components"])
        vd = []
        for k, v in sorted(vds.items()):
            rel_c = sorted(comps & set(re.findall(r"CMP-\d{3}", v["related"])))
            if s in v["related"] or rel_c:
                vd.append({"id": k, "title": v["title"], "decision": v["decision"], "via": "screen" if s in v["related"] else rel_c[0]})
        screens[s] = {"name": sb["name"], "route": sb["route"], "owner": owners.get(s), "priority": prio,
                      "states": [{k: x[k] for k in ("id", "label", "behavior", "defined")} for x in sb["states"]],
                      "components": sb["components"], "affected_via": sorted(comps & batch_cmps), "referenced": sorted(comps - batch_cmps),
                      "acs": here, "vd": vd, "layout": lay.get(s)}
        if not any(x["defined"] for x in sb["states"]):
            warnings.append(f"{s}(touches): 상태 표에서 정의된 상태(ID)를 찾지 못했습니다")
    component_vd = []
    for k, v in sorted(vds.items()):
        cs = sorted(batch_cmps & set(re.findall(r"CMP-\d{3}", v["related"])))
        if cs:
            component_vd.append({"id": k, "title": v["title"], "decision": v["decision"], "cmps": cs})
    out = {"note": TOUCHED_NOTE, "rules": TOUCHED_RULES, "screens": screens, "component_vd": component_vd}
    out["digest"] = digest(out)
    return out


# ---------------------------------------------------------------- 레이아웃·공통 패턴 전달(승인 문서 원문, 엔진은 해석·보완하지 않음)
LAYOUT_TOKEN_GROUPS = {
    "spacing": ("space", "spacing", "gap", "padding", "margin", "inset", "layout", "container", "grid", "gutter"),
    "typography": ("font", "typography", "type", "line", "lineheight", "leading", "letter", "tracking"),
    "breakpoint": ("breakpoint", "bp", "screen", "viewport", "media"),
}
LAYOUT_NOTE = ("승인된 02 '레이아웃'·04 '공통 패턴' 원문과 승인 토큰 중 간격·글자·브레이크포인트 토큰입니다. "
               "엔진은 해석·보완하지 않습니다. 원문에 없는 레이아웃 규칙은 만들지 않고, 필요하면 원장(ledger)에 올립니다.")


def brief_digest(brief: dict) -> str:
    """Brief 내용 digest. layout(원문 전달)은 제외합니다: 원문 파일(02·04)의 해시가 sources에 있어 바뀌면 digest가 바뀌고,
    기존 Brief·UI Plan 검증 기록의 digest도 그대로 유지됩니다. layout 자체의 무결성은 layout.digest로 확인합니다."""
    return digest({k: v for k, v in brief.items() if k not in ("digest", "layout", "touched", "visual_basis")})


def brief_intact(brief: dict) -> bool:
    """저장된 Brief가 엔진이 만든 그대로인지(digest·layout.digest·touched.digest). layout·touched가 없는 이전 Brief도 인정합니다.
    touched(touches 화면 명세)도 layout처럼 Brief digest에서 빼고 자체 digest로 확인합니다: 기존 Brief·UI Plan 검증 기록을 낡게 하지 않기 위해서입니다."""
    if brief.get("digest") != brief_digest(brief):
        return False
    for key in ("layout", "touched"):
        sub = brief.get(key)
        if sub is not None and not (isinstance(sub, dict) and sub.get("digest") == digest({k: v for k, v in sub.items() if k != "digest"})):
            return False
    return True


def _drop_comments(text: str) -> str:
    """HTML 주석 제거. 주석만 있던 줄은 줄째 지웁니다(원문 내용은 그대로)."""
    return strip_comments(re.sub(r"^[ \t]*<!--.*?-->[ \t]*\n", "", text, flags=re.M | re.S))


def screen_layouts(project: Path) -> dict[str, str]:
    """02 문서 각 화면의 `### 레이아웃…` 절 원문(코드 펜스 포함, HTML 주석 제외). 비었거나 없는 화면은 넣지 않습니다."""
    text = _drop_comments(read_text(project, SCREENS_FILE))
    out: dict[str, str] = {}
    cur, in_layout, fence, buf = None, False, False, []

    def flush():
        body = "\n".join(buf).strip("\n")
        if cur and in_layout and body.strip():
            out[cur] = body
        buf.clear()
    for line in text.splitlines():
        is_fence = line.lstrip().startswith("```")
        if not fence and not is_fence and re.match(r"^#{1,4}\s", line):
            flush()
            if re.match(r"^#{1,2}\s", line):
                m = re.match(r"^##\s+(SCR-\d{3})\b", line)
                cur, in_layout = (m.group(1) if m else None), False
            else:
                in_layout = cur is not None and "레이아웃" in line
            continue
        if is_fence:
            fence = not fence
        if in_layout:
            buf.append(line)
    flush()
    return out


def common_patterns(project: Path) -> str:
    """04 문서 `## …공통 패턴` 절 원문(HTML 주석 제외). 없으면 빈 문자열."""
    text = _drop_comments(read_text(project, UISYS_FILE))
    m = re.search(r"^##\s+(?:\d+\.\s*)?공통 패턴[^\n]*\n", text, re.M)
    if not m:
        return ""
    nxt = re.compile(r"^##\s", re.M).search(text, m.end())
    return text[m.end(): nxt.start() if nxt else len(text)].strip()


def layout_tokens(approved: dict[str, str]) -> dict[str, dict[str, str]]:
    """승인 토큰 중 이름의 첫 부분으로 간격·글자·브레이크포인트를 고릅니다(값은 승인값 그대로)."""
    out = {g: {} for g in LAYOUT_TOKEN_GROUPS}
    for name, val in sorted(approved.items()):
        head = re.split(r"[.\-_/]", name.lower(), maxsplit=1)[0]
        for g, keys in LAYOUT_TOKEN_GROUPS.items():
            if head in keys:
                out[g][name] = val
                break
    return out


def layout_info(project: Path, screens: list[str], approved: dict[str, str]) -> dict:
    lay = screen_layouts(project)
    out = {"note": LAYOUT_NOTE, "screens": {s: lay[s] for s in screens if s in lay},
           "missing": [s for s in screens if s not in lay],
           "patterns": {"source": UISYS_FILE, "text": common_patterns(project)},
           "tokens": layout_tokens(approved)}
    out["digest"] = digest(out)
    return out


def plan_skeleton(brief: dict) -> dict:
    return {
        "format": PLAN_FORMAT, "batch": brief["batch"], "brief_digest": brief["digest"],
        "screens": {s: {"tree": [], "states": {x["id"]: {"how": "", "ref": ""} for x in sb["states"] if x["defined"]},
                        "interactions": [{"action": a["action"], "trigger": "", "result": a["result"], "to_state": "", "acs": [r for r in a["refs"] if r.startswith("AC-")]}
                                         for a in sb["actions"]],
                        "data": [], "acs": {x["id"]: {"states": x["states"], "tests": []} for x in sb["acs"]}}
                    for s, sb in brief["screens"].items()},
        "components": {c: {"action": "reuse" if v["role"] == "reuse_mapped" or v["role"].startswith("new_in:") else ("new" if v["role"] == "new_here" else ""),
                           "part": (v.get("mapping") or {}).get("export", ""), "file": (v.get("mapping") or {}).get("path", "")}
                       for c, v in brief["components"].items()},
        "notes": [],
        **({"touched": {s: {"changes": "", "via": t["affected_via"], "states": {},
                            "acs": {a["id"]: {"states": a["states"]} for a in t["acs"]}}
                        for s, t in brief["touched"]["screens"].items()}} if brief.get("touched") else {}),
    }


def ui_rel(bid: str, name: str) -> str:
    return f"{UI_DIR_REL}/{bid}/{name}"


def write_json(project: Path, rel: str, obj: dict) -> None:
    write_owned(project, rel, json.dumps(obj, ensure_ascii=False, indent=2) + "\n")


def read_json(project: Path, rel: str) -> dict | None:
    p = project / rel
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return {"_invalid": True}


# ---------------------------------------------------------------- UI Plan 검증(M3.2)
def _walk(nodes, path="tree"):
    for i, n in enumerate(nodes or []):
        yield f"{path}[{i}]", n
        if isinstance(n, dict):
            yield from _walk(n.get("children"), f"{path}[{i}].children")


# UI Plan의 자유 서술 필드(설명·근거). 여기서 프리뷰 경로가 "언급"만 되면 경고, 재사용 "지시"면 오류입니다.
# 그 밖의 모든 필드(경로·참조·알 수 없는 키)는 종전대로 프리뷰 경로가 있으면 오류입니다(안전한 기본값).
PREVIEW_TEXT_KEYS = {"notes", "note", "description", "summary", "reason", "rationale", "comment", "comments", "memo", "why", "changes",
                     "intent", "trigger", "result", "action"}
PREVIEW_EXEMPT_KEYS = {"visual_ref"}  # 시각 참고 표시(프리뷰 화면 위치)
# 재사용 지시: 코드 수준(import·require·동적 import·CSS @import·셸 복사)과 문장 수준(복사·이식·그대로 가져옴 등). 부정문은 언급으로 봄.
_REUSE_CODE_RE = re.compile(r"""\bimport\b[^\n]*?\bfrom\s*['"][^'"]*design-(?:preview|explore)|\bimport\s*\(\s*['"][^'"]*design-(?:preview|explore)"""
                            r"""|\brequire\s*\(\s*['"][^'"]*design-(?:preview|explore)|@import\s+(?:url\()?['"]?[^'"\s]*design-(?:preview|explore)"""
                            r"""|(?:^|[\s;&|`])(?:cp|mv|rsync|git\s+mv|xcopy)\s+(?:-\S+\s+)*\S*design-(?:preview|explore)""", re.I)
_REUSE_VERB_RE = re.compile(r"복사|복제|붙여\s*넣|옮겨|이식|그대로\s*(?:가져|써|사용|쓰)|재사용|가져와|\b(?:copy|copies|copied|paste|port|ported|reuse|reused|move|import|lift)\b", re.I)
_NEGATION_RE = re.compile(r"않|말고|말 것|금지|없이|안\s*(?:함|합니다|한다|됨)|하지\s*마|\b(?:not|never|don't|do not|no|without|avoid)\b", re.I)


def _reuse_directive(text: str) -> bool:
    if _REUSE_CODE_RE.search(text):
        return True
    for sent in re.split(r"(?<=[.!?。])\s+|\n+|;\s*", text):
        if any(d in sent for d in DESIGN_REF_DIRS) and _REUSE_VERB_RE.search(sent) and not _NEGATION_RE.search(sent):
            return True
    return False


def preview_findings(obj, where: str = "", key: str | None = None, in_text: bool = False) -> tuple[list[str], list[str]]:
    """UI Plan 안 프리뷰 경로 → (오류 위치, 경고 위치). 자유 서술 필드의 단순 언급·참고 설명은 경고(preview_mentioned),
    재사용 지시는 오류. 경로·참조 필드와 알 수 없는 필드는 오류(preview_reuse)."""
    errs: list[str] = []
    warns: list[str] = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k in PREVIEW_EXEMPT_KEYS:
                continue
            e, w = preview_findings(v, f"{where}.{k}" if where else k, k, in_text or k in PREVIEW_TEXT_KEYS)
            errs += e
            warns += w
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            e, w = preview_findings(v, f"{where}[{i}]", key, in_text)
            errs += e
            warns += w
    elif isinstance(obj, str) and any(d in obj for d in DESIGN_REF_DIRS):  # 프리뷰·디자인 탐색 시안(설계 D4)
        (warns if in_text and not _reuse_directive(obj) else errs).append(where)
    return errs, warns


def planned_reuse_refs(project: Path, uplan: dict | None, umap: dict | None, files: list[str]) -> dict:
    """UI Plan 트리에서 대응표 부품(cmp, local 아님)으로 재사용하기로 한 CMP가 배치 범위 코드에서 참조되는지(정적).
    참조 = 대응 파일 경로를 import(`import_re`, component_inventory와 같은 규칙) 또는 내보낸 이름을 식별자로 사용(주석 줄 제외).
    참조는 렌더링의 증거가 아닙니다(조건부 렌더·다른 컴포넌트 경유 여부는 알 수 없음). 화면 상태·브라우저 증거가 렌더링을 다룹니다."""
    from pb_scan import import_re  # 지역 import(순환 방지)
    comps = (umap or {}).get("components") or {}
    planned: dict[str, list[str]] = {}
    for s, sp in ((uplan or {}).get("screens") or {}).items():
        if not isinstance(sp, dict):
            continue
        for _w, n in _walk(sp.get("tree") if isinstance(sp.get("tree"), list) else []):
            if isinstance(n, dict) and n.get("cmp") in comps and not n.get("local"):
                planned.setdefault(n["cmp"], []).append(s)
    texts = {}
    for rel in files:
        try:
            texts[rel] = "\n".join(x for x in (project / rel).read_text(encoding="utf-8", errors="replace").splitlines()
                                   if not x.strip().startswith(("//", "/*", "*", "#", "<!--")))
        except OSError:
            continue
    out = {"checked": sorted(planned), "used": {}, "unused": [], "files": len(texts),
           "note": "정적 참조(import·식별자)만 봅니다. 실제로 렌더링되는지는 화면 상태 테스트·브라우저 증거로 확인합니다."}
    for c in sorted(planned):
        m = comps[c]
        exp, path = m.get("export") or "", m.get("path") or ""
        rx_imp = import_re(Path(path).stem) if path else (re.compile(rf"""from\s+['"]{re.escape(m.get('package', '').split('@')[0])}""") if m.get("package") else None)
        rx_id = re.compile(rf"(?<![\w$]){re.escape(exp)}(?![\w$])") if exp else None
        hits = []
        for rel, t in texts.items():
            if rel == path:
                continue
            how = "import" if rx_imp and rx_imp.search(t) else "identifier" if rx_id and rx_id.search(t) else None
            if how:
                hits.append({"file": rel, "how": how})
        if hits:
            out["used"][c] = hits
        else:
            out["unused"].append({"cmp": c, "screens": sorted(set(planned[c])), "path": path or m.get("package"), "export": exp})
    return out


def similar_mapped(part: str, mapped_exports: dict) -> list[str]:
    """로컬 부품 이름 안에 대응된 부품 이름이 단어 단위(대문자 경계)로 들어 있는지. 예: ReservationCard ⊃ Card. 판정이 아니라 경고 후보입니다."""
    return sorted(e for e in mapped_exports if isinstance(e, str) and len(e) >= 3 and e != part and e[:1].isupper()
                  and re.search(rf"{re.escape(e)}(?![a-z0-9])", part or ""))


def superseded_preview_refs(brief: dict) -> dict[str, list[str]]:
    """시각 기준이 제품 구현인 화면 → 그 화면의 프리뷰 파일(visual_ref로 쓰면 안 됨)."""
    out = {}
    for sid in (((brief.get("visual_basis") or {}).get("screens")) or {}):
        pr = ((brief.get("screens") or {}).get(sid) or {}).get("preview_reference") or {}
        out[sid] = [pr.get("file")] if pr.get("file") else []
    return out


def _visual_refs(obj, where: str = ""):
    if isinstance(obj, dict):
        for k, v in obj.items():
            w = f"{where}.{k}" if where else k
            if k == "visual_ref":
                for x in (v if isinstance(v, list) else [v]):
                    if isinstance(x, str) and PREVIEW_DIR in x:
                        yield w, x
            else:
                yield from _visual_refs(v, w)
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            yield from _visual_refs(v, f"{where}[{i}]")


def validate_ui_plan(project: Path, uplan: dict, brief_now: dict, plan: dict, bid: str, umap: dict | None, uprof: dict,
                     ledger_ids: set[str] | dict, legacy: bool = False) -> dict:
    """ledger_ids: 원장 ID 집합 또는 {ID: 항목}. cmp_exclusions·touched exempt의 결정 상태 확인에는 항목이 필요합니다.
    legacy: 이미 시작된 배치(이전 엔진으로 계획)면 True. UI Plan에 touched가 없을 때 touches 규칙을 경고로만 보고합니다."""
    E, W = [], []

    def err(code, msg):
        E.append(f"[{code}] {msg}")

    def warn(code, msg):
        W.append(f"[{code}] {msg}")

    if not isinstance(uplan, dict) or uplan.get("_invalid"):
        return {"ok": False, "errors": ["[ui_plan_format] UI Plan이 JSON 객체가 아닙니다"], "warnings": []}
    if uplan.get("format") != PLAN_FORMAT:
        err("ui_plan_format", f"format은 {PLAN_FORMAT}이어야 합니다")
    if uplan.get("batch") != bid:
        err("ui_plan_format", f"batch가 {bid}가 아닙니다")
    if uplan.get("brief_digest") != brief_now["digest"]:
        err("brief_stale", "UI Plan이 현재 UI Brief(승인 문서·계획·대응표 기준)와 다른 Brief를 기준으로 합니다. ui-brief를 다시 받고 계획을 확인하세요")
    superseded = superseded_preview_refs(brief_now)
    for where, ref in _visual_refs(uplan):
        hit = sorted(sid for sid, files in superseded.items() if sid in ref or any(f and f in ref for f in files))
        if hit:
            err("preview_superseded", f"{where}: {', '.join(hit)}의 시각 기준은 제품 구현(Direct 변경)입니다. 낡은 design-preview를 시각 기준으로 쓸 수 없습니다"
                                      "(승인 문서·디자인 시스템·현재 제품 화면 기준)")
    pv_err, pv_warn = preview_findings(uplan)
    for where in pv_err:
        err("preview_reuse", f"{where}: design-preview/ 경로를 제품 코드 입력으로 쓰거나 재사용하도록 지시할 수 없습니다(시각 참고는 visual_ref에만)")
    for where in pv_warn:
        warn("preview_mentioned", f"{where}: 설명에 design-preview/ 경로가 있습니다. 시각 참고만 하고 프리뷰 코드는 재사용하지 않습니다")
    b = batches_by_id(plan)[bid]
    allow = ((b.get("paths") or {}).get("allow") or []) + ((b.get("paths") or {}).get("shared") or [])
    comps_map = (umap or {}).get("components") or {}
    mapped_exports = {m.get("export"): c for c, m in comps_map.items() if m.get("export")}
    bcomps = brief_now["components"]
    cmps04 = set(uisys_cmps(project))
    scr_plan = uplan.get("screens") if isinstance(uplan.get("screens"), dict) else {}
    if not isinstance(uplan.get("screens"), dict):
        err("ui_plan_format", "screens는 {화면 ID: {...}} 객체여야 합니다")
    for s in brief_now["screens"]:
        if s not in scr_plan:
            err("screen_missing", f"{s}: 배치가 소유한 화면의 계획이 없습니다")
    for s in scr_plan:
        if s not in brief_now["screens"]:
            err("screen_unknown", f"{s}: 이 배치가 소유한 화면이 아닙니다")
    used_cmps = set()
    contract_text = None
    if uprof.get("api_contract") and (project / uprof["api_contract"]).is_file():
        contract_text = (project / uprof["api_contract"]).read_text(encoding="utf-8", errors="replace")
    elif uprof.get("api_contract"):
        warn("contract_file_missing", f"ui.api_contract 파일 {uprof['api_contract']}이 없습니다")
    for s, sp in scr_plan.items():
        sb = brief_now["screens"].get(s)
        if not sb or not isinstance(sp, dict):
            continue
        # 상태
        defined = {x["id"] for x in sb["states"] if x["defined"]}
        sts = sp.get("states") if isinstance(sp.get("states"), dict) else {}
        for x in sorted(defined - set(sts)):
            err("state_missing", f"{s}: 정의된 상태 {x}의 렌더 경로가 없습니다")
        for x, v in sts.items():
            if x not in defined:
                err("state_unknown", f"{s}: {x}는 02 문서에 정의된 상태가 아닙니다")
            elif not isinstance(v, dict) or v.get("how") not in STATE_HOW or not str(v.get("ref", "")).strip():
                err("state_how", f"{s}/{x}: how({'/'.join(STATE_HOW)})와 ref(재현 방법)가 필요합니다")
        # 컴포넌트 트리
        tree = sp.get("tree")
        if not isinstance(tree, list) or not tree:
            err("tree_missing", f"{s}: 컴포넌트 트리(tree)가 비어 있습니다")
            tree = []
        screen_cmps: set[str] = set()
        for where, n in _walk(tree, f"{s}.tree"):
            if not isinstance(n, dict) or not n.get("part"):
                err("tree_format", f"{where}: 각 노드에는 part(코드 부품 이름)가 필요합니다")
                continue
            c = n.get("cmp")
            if c:
                used_cmps.add(c)
                screen_cmps.add(c)
                if c not in cmps04:
                    err("unknown_cmp", f"{where}: {c}는 승인된 04 문서에 없습니다")
                elif c in comps_map:
                    m = comps_map[c]
                    if n.get("local"):
                        err("cmp_mapped_rebuilt", f"{where}: {c}는 대응표의 기존 부품({m.get('path') or m.get('package')} · {m.get('export')})이 있어 새로 만들 수 없습니다")
                    elif n["part"] != m.get("export"):
                        err("cmp_part_mismatch", f"{where}: {c}의 부품은 대응표대로 {m.get('export')}이어야 합니다(현재 {n['part']})")
                elif bcomps.get(c, {}).get("role") not in ("new_here",) and not str(bcomps.get(c, {}).get("role", "")).startswith("new_in:"):
                    err("cmp_unplanned", f"{where}: {c}는 대응표에 없고 이 배치·선행 배치의 신규 목록(components.new)에도 없습니다(계획 수정 필요)")
            elif n["part"] in mapped_exports:
                err("duplicate_of_mapped", f"{where}: 로컬 부품 {n['part']}이 대응된 {mapped_exports[n['part']]}과 이름이 같습니다(재사용하거나 이름을 구분하세요)")
            else:
                sim = similar_mapped(n["part"], mapped_exports)
                if sim:
                    warn("similar_to_mapped", f"{where}: 로컬 부품 {n['part']}의 이름에 대응된 부품 이름이 들어 있습니다({', '.join(f'{x} {mapped_exports[x]}' for x in sim)}). "
                                              "같은 부품이라는 뜻은 아닙니다. 대응된 부품을 재사용(cmp 지정)할 수 있는지 확인하세요")
            f = n.get("file")
            if f and (n.get("local") or (c and bcomps.get(c, {}).get("role") == "new_here")):
                if bad_path(f) or not in_patterns(f, allow):
                    err("out_of_scope_file", f"{where}: {f}는 배치 paths.allow/shared 밖입니다")
        # 02가 이 화면에 지정한 CMP는 트리에 있어야 합니다. 의도적 제외는 결정된 원장 항목(cmp_exclusions)으로만.
        excl = sp.get("cmp_exclusions") if isinstance(sp.get("cmp_exclusions"), dict) else {}
        for c in sorted(set(sb.get("components") or []) - screen_cmps):
            lid = excl.get(c)
            it = ledger_ids.get(lid) if isinstance(ledger_ids, dict) and isinstance(lid, str) else None
            if it and it.get("type") in NEW_REASON_TYPES and it.get("status") in NEW_REASON_STATUSES:
                warn("screen_cmp_excluded", f"{s}: 02가 지정한 {c}를 원장 {lid}의 결정에 따라 트리에서 뺐습니다")
            else:
                bad = f" (cmp_exclusions.{c} = {lid}: 결정된 policy·deviation 원장 항목이 아닙니다)" if lid else ""
                err("screen_cmp_unused", f"{s}: 02 명세가 이 화면에 지정한 {c}가 컴포넌트 트리(tree)에 없습니다{bad}. "
                                         f"트리 노드에 cmp: {c}로 넣거나, 의도적으로 빼려면 원장 결정(ledger add → decide) ID를 screens.{s}.cmp_exclusions.{c}에 적으세요")
        # 상호작용
        ints = sp.get("interactions") if isinstance(sp.get("interactions"), list) else []
        spec_actions = [a["action"] for a in sb["actions"]]
        got_actions = {i.get("action") for i in ints if isinstance(i, dict)}
        for a in spec_actions:
            if a not in got_actions:
                err("action_missing", f"{s}: 02 행동 '{a}'의 구현 계획이 없습니다")
        all_states = {x for sbb in brief_now["screens"].values() for x in (y["id"] for y in sbb["states"] if y["defined"])}
        for i in ints:
            if not isinstance(i, dict):
                err("interaction_format", f"{s}: interactions 항목은 객체여야 합니다")
                continue
            if i.get("action") not in spec_actions:
                if not i.get("ledger"):
                    err("action_unspecified", f"{s}: '{i.get('action')}'는 02에 없는 행동입니다. 명세에 없는 행동은 원장에 등록하고 ledger에 ID를 적으세요")
                elif i["ledger"] not in ledger_ids:
                    err("action_unspecified", f"{s}: '{i.get('action')}'의 원장 항목 {i['ledger']}이 없습니다")
            ts = i.get("to_state")
            if ts and ts not in all_states and not re.fullmatch(r"SCR-\d{3}", str(ts)):
                err("interaction_state", f"{s}: '{i.get('action')}'의 to_state {ts}가 정의된 상태(또는 이동할 화면 ID)가 아닙니다")
        # 데이터·API 계약
        for j, dsrc in enumerate(sp.get("data") or []):
            if not isinstance(dsrc, dict) or dsrc.get("source") not in DATA_SOURCES:
                err("data_format", f"{s}.data[{j}]: source는 {'/'.join(DATA_SOURCES)} 중 하나여야 합니다")
                continue
            if dsrc["source"] in ("api", "mock") and not str(dsrc.get("contract", "")).strip():
                err("data_contract_missing", f"{s}.data[{j}]({dsrc.get('name')}): API·Mock 데이터는 contract(계약 식별자)가 필요합니다")
            elif contract_text is not None and dsrc["source"] in ("api", "mock") and dsrc["contract"] not in contract_text:
                warn("contract_not_found", f"{s}.data[{j}]: contract '{dsrc['contract']}'를 {uprof['api_contract']}에서 찾지 못했습니다")
            if dsrc["source"] == "mock":
                mf = dsrc.get("mock_file")
                if not mf or bad_path(mf) or not in_patterns(mf, allow):
                    err("mock_out_of_scope", f"{s}.data[{j}]: Mock 파일(mock_file)은 배치 paths.allow/shared 안의 제품 코드여야 합니다")
            if dsrc.get("task") and dsrc["task"] not in {t.get("id") for t in brief_now["data"]["tasks"]} | {
                    t.get("id") for p in brief_now["data"]["providers"] for t in p["tasks"]}:
                err("data_task_unknown", f"{s}.data[{j}]: task {dsrc['task']}는 이 배치나 선행 배치의 api·be·db 작업이 아닙니다")
        # AC 연결
        acp = sp.get("acs") if isinstance(sp.get("acs"), dict) else {}
        for x in sb["acs"]:
            if x["id"] not in acp:
                err("ac_unlinked", f"{s}: {x['id']}가 이 화면에 연결되어 있는데 UI Plan의 acs에 없습니다")
        tp = {t.get("ac") for t in brief_now["test_plan"] if isinstance(t, dict)}
        for a, v in acp.items():
            if a not in brief_now["acs"]:
                err("ac_not_in_batch", f"{s}: {a}는 이 배치의 AC가 아닙니다")
                continue
            for x in (v or {}).get("states", []) if isinstance(v, dict) else []:
                if x not in defined:
                    err("ac_state_unknown", f"{s}/{a}: {x}는 이 화면의 정의된 상태가 아닙니다")
            if a not in tp:
                warn("ac_no_test_plan", f"{s}/{a}: 구현 계획 test_plan에 없습니다")
    # 배치 컴포넌트 목록과의 정합
    cdecl = uplan.get("components") if isinstance(uplan.get("components"), dict) else {}
    for c, v in cdecl.items():
        role = bcomps.get(c, {}).get("role")
        act = (v or {}).get("action") if isinstance(v, dict) else None
        if act == "new" and role != "new_here":
            err("cmp_new_not_planned", f"components.{c}: 이 배치의 components.new가 아닌데 새로 만든다고 적었습니다({role})")
        if act == "reuse" and role in ("unplanned", None):
            err("cmp_unplanned", f"components.{c}: 대응표나 선행 배치의 신규 목록에 없는데 재사용한다고 적었습니다")
        if isinstance(v, dict) and v.get("file") and is_preview(v["file"]):
            err("preview_reuse", f"components.{c}: 프리뷰 파일은 제품 부품이 될 수 없습니다")
    for c in comp_list(b, "new"):
        if c not in used_cmps and c not in cdecl:
            warn("new_unused", f"{c}: 이 배치가 새로 만드는 컴포넌트가 UI Plan 어디에도 없습니다")
    # touches 화면(M3 P1). 기존(시작된) 배치의 touched 없는 UI Plan은 경고로만 보고(legacy)
    tres = validate_touched(uplan, brief_now, ledger_ids)
    if legacy and "touched" not in uplan:
        for code, msg in tres["errors"]:
            warn("touched_plan_legacy", f"({code}) {msg} — 이미 시작된 배치의 이전 UI Plan이라 경고만 합니다(다시 계획하면 적용)")
    else:
        for code, msg in tres["errors"]:
            err(code, msg)
    for code, msg in tres["warnings"]:
        warn(code, msg)
    if brief_now.get("kind") == "ui" and not brief_now["screens"] and not ((brief_now.get("touched") or {}).get("screens")):
        warn("no_screen_plan", "UI 배치인데 소유 화면도 touches 화면도 없습니다(검증할 화면 계획이 없음). 계획의 screens·touches를 확인하세요")
    return {"ok": not E, "errors": E, "warnings": W,
            "counts": {"screens": len(scr_plan), "states": sum(len((v or {}).get("states") or {}) for v in scr_plan.values() if isinstance(v, dict)),
                       "cmps_used": len(used_cmps), "touched": tres["counts"]}}


def validate_touched(uplan: dict, brief_now: dict, ledger_ids) -> dict:
    """UI Plan `touched` 섹션 검사(대표 화면 규칙, docs/roadmap/m3-p1-touched-screens-design.md §4). (오류 [(코드, 문장)], 경고, 집계)."""
    E: list[tuple[str, str]] = []
    W: list[tuple[str, str]] = []
    tb = (brief_now.get("touched") or {}).get("screens") or {}
    raw = uplan.get("touched")
    counts = {"screens": len(tb), "representative": 0, "covered": 0, "exempt": 0}
    if raw is not None and not isinstance(raw, dict):
        E.append(("ui_plan_format", "touched는 {화면 ID: {...}} 객체여야 합니다"))
        raw = {}
    tplan = raw or {}
    if not tb and not tplan:
        return {"errors": E, "warnings": W, "counts": counts}
    owned = brief_now["screens"]
    allowed_via = set(brief_now["components"]) | set(TOUCHED_VIA_FIXED)
    batch_acs = set(brief_now["acs"])
    for s in tb:
        if s not in tplan:
            E.append(("touched_missing", f"{s}: 이 배치가 바꾸는 화면(touches)의 계획이 없습니다. touched.{s}에 changes·via와 대표 상태(states)·위임(covered_by)·예외(exempt) 중 하나를 적으세요"))
    for s in tplan:
        if s not in tb:
            E.append(("touched_unknown", f"touched.{s}: " + ("소유 화면은 screens에 계획합니다" if s in owned else "이 배치의 touches 화면이 아닙니다")))
    reps: dict[str, set[str]] = {}
    pending_cover = []
    for s, tp in tplan.items():
        if s not in tb:
            continue
        where = f"touched.{s}"
        if not isinstance(tp, dict):
            E.append(("ui_plan_format", f"{where}: 객체여야 합니다"))
            continue
        if not str(tp.get("changes") or "").strip():
            E.append(("touched_changes", f"{where}: 무엇이 바뀌는지(changes)가 필요합니다"))
        via = tp.get("via") if isinstance(tp.get("via"), list) else []
        bad_via = [x for x in via if x not in allowed_via]
        if not via or bad_via:
            E.append(("touched_via", f"{where}: via(변경 경로)는 이 배치의 CMP({', '.join(sorted(brief_now['components'])) or '없음'}) 또는 "
                                     f"{'/'.join(TOUCHED_VIA_FIXED)} 중 하나 이상이어야 합니다" + (f"(알 수 없음: {', '.join(map(str, bad_via))})" if bad_via else "")))
        defined = {x["id"] for x in tb[s]["states"] if x["defined"]}
        sts = tp.get("states") if isinstance(tp.get("states"), dict) else {}
        good_states = set()
        for x, v in sts.items():
            if x not in defined:
                E.append(("touched_state_unknown", f"{where}: {x}는 02 문서에 정의된 {s}의 상태가 아닙니다"))
            elif not isinstance(v, dict) or v.get("how") not in STATE_HOW or not str(v.get("ref", "")).strip():
                E.append(("touched_state_how", f"{where}/{x}: how({'/'.join(STATE_HOW)})와 ref(재현 방법)가 필요합니다"))
            else:
                good_states.add(x)
        must = (["via에 screen(이 화면 고유 변경)"] if "screen" in via else []) + (
            [f"이 배치 AC({', '.join(a['id'] for a in tb[s]['acs'])})가 이 화면 상태를 가리킴"] if tb[s]["acs"] else [])
        exempt = tp.get("exempt")
        if exempt:
            it = ledger_ids.get(exempt) if isinstance(ledger_ids, dict) and isinstance(exempt, str) else None
            if not (it and it.get("type") in NEW_REASON_TYPES and it.get("status") in NEW_REASON_STATUSES):
                E.append(("touched_exempt_invalid", f"{where}: exempt {exempt}는 결정된 policy·deviation 원장 항목이 아닙니다(ledger add → decide)"))
            elif must:
                E.append(("touched_must_represent", f"{where}: 예외로 뺄 수 없습니다({'; '.join(must)}). 대표 상태(states)를 계획하세요"))
            else:
                counts["exempt"] += 1
                W.append(("touched_exempted", f"{where}: 원장 {exempt}의 결정에 따라 이 화면의 증거를 요구하지 않습니다"))
            continue
        if good_states:
            reps[s] = set(via)
            counts["representative"] += 1
            if tp.get("covered_by"):
                W.append(("touched_cover_ignored", f"{where}: 대표 상태(states)가 있어 covered_by는 쓰지 않습니다"))
        elif must:
            E.append(("touched_must_represent", f"{where}: 이 화면은 대표 상태(states)가 필요합니다({'; '.join(must)})"))
        elif tp.get("covered_by"):
            pending_cover.append((s, set(via), tp["covered_by"]))
        elif not sts:
            E.append(("touched_states", f"{where}: 대표 상태(states), 다른 대표 화면 위임(covered_by), 원장 예외(exempt) 중 하나가 필요합니다"))
        acp = tp.get("acs") if isinstance(tp.get("acs"), dict) else {}
        for a in tb[s]["acs"]:
            if a["id"] not in acp:
                E.append(("touched_ac_unlinked", f"{where}: {a['id']}가 이 화면 상태({', '.join(a['states'])})를 가리키는데 acs에 없습니다"))
        for a, v in acp.items():
            if a not in batch_acs:
                E.append(("ac_not_in_batch", f"{where}: {a}는 이 배치의 AC가 아닙니다"))
                continue
            for x in (v or {}).get("states", []) if isinstance(v, dict) else []:
                if x not in good_states:
                    E.append(("touched_ac_state", f"{where}/{a}: {x}는 이 화면의 대표 상태(states)가 아닙니다(증거 대상에 넣으세요)"))
    for s, via, t in pending_cover:
        where = f"touched.{s}.covered_by"
        if t in reps:
            target_via, kind = reps[t], "대표 touches 화면"
        elif t in owned:
            target_via, kind = set(owned[t].get("components") or []) | {"layout"}, "소유 화면"
        else:
            E.append(("touched_covered_by", f"{where}: {t}는 이 배치의 대표 touches 화면(states 있음)이나 소유 화면이 아닙니다"))
            continue
        if not (via & target_via):
            E.append(("touched_covered_by", f"{where}: {t}({kind})와 겹치는 변경 경로(via)가 없습니다(이 화면 {', '.join(sorted(via)) or '없음'})"))
        else:
            counts["covered"] += 1
    if tb and not owned and not reps and counts["exempt"] == len(tb):
        W.append(("no_representative", "소유 화면이 없고 touches 화면이 모두 예외입니다. 이 배치의 화면 변경 증거가 없습니다"))
    return {"errors": E, "warnings": W, "counts": counts}
