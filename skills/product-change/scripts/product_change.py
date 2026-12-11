#!/usr/bin/env python3
"""/product-change 결정적 보조 스크립트 — 승인된 제품의 변경 패키지(Change Package) 조정(Python 3.11+, 표준 라이브러리만).

신규 제품의 단계별 승인 경로는 그대로 두고, 이미 승인된 제품의 변경을 사용자 승인 2회(변경 계약 → 최종 통합)로 처리합니다.
- 이 스크립트는 `.ai-workflow/change.json`과 `docs/changes/`만 씁니다. 다른 Skill의 상태(state.yaml·design.json·build.json)는
  각 Skill의 CLI(`--package` 옵션)로만 바뀝니다. 승인 문장은 사용자 원문만 기록하고, 단계별 문장을 만들지 않습니다.
- 각 단계의 엔진 검증(추적성·프리뷰 검사·빌드·화면 실측·배치 검증·회귀)은 생략하지 않습니다.

하위 명령:
  enable          기능 켜기(계획 → --confirm --note). design 변경 요청(M1)도 함께 켬(같은 동의 문장, 계획에 표시)
  plan            읽기 전용 ID 단위 영향 분석(기본: 승인 기획 대비 현재 차이, --ids: 지정 ID JSON)
  open            변경 계약 등록(--contract <프로젝트 밖 JSON>) → docs/changes/CP-###.json·.md, 기준·작업 트리 스냅샷, 영향·커버리지
  amend-contract  계약 개정(새 revision, 이전 계약 승인은 재사용하지 않음)
  approve-contract 1차 사용자 승인(--note 원문). 계약·기준·영향 digest에 결합
  snapshot-planning 개정한 기획을 패키지 제안으로 기록(계약 ID 범위·front matter 검증) — 이후 디자인·구현은 이 제안을 임시 기준으로 진행
  snapshot-plan   개정한 구현 계획을 패키지 제안으로 기록(plan-validate·계약 배치 범위)
  review          영향받았지만 바꾸지 않은 단위를 근거와 함께 기록(최종 승인 때 사용자에게 보여 줌)
  check           범위 검사(계약 밖 파일·위험 작업) — 벗어나면 escalated
  regression      전체 회귀(구현이 있는 모든 배치 verify)
  submit-final    최종 통합 승인 묶음(전후·산출물·화면·검증·영향/유지 승인) digest
  approve-final   2차 사용자 승인(--note 원문). 묶음 digest가 그대로일 때만
  finalize        각 Skill에 공식 기록(멱등, 중단 후 다시 실행 = resume)
  resume          다음 할 일 안내 또는 finalize 이어서
                  resume --reopen: 최종 승인 대기 패키지를 실행 상태로 되돌림(제출 묶음은 final_history에 보존, 승인 아님)
  abandon         패키지 취소(--restore: 안전할 때만 범위 파일 복원, 기존 미커밋 작업 보존)
  status / gate   상태 / 공식 빌드·배포 게이트(진행 중·finalize 중 패키지가 있으면 종료 2)
                  gate --deploy: 실제 배포 직전 — 배포 대상 배치의 필수 검증 누락(미검증·browser_pending)도 종료 2

모든 출력은 JSON, 차단 시 종료 코드 2.
"""
from __future__ import annotations

import argparse
import copy
import fnmatch
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import uuid
from datetime import datetime, timezone
from pathlib import Path

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import pc_graph as G  # noqa: E402
from pd_core import PLANNING_FILES, DISCOVERY_FILE, required_risk_tags, risk_tags, sha256_bytes, sha256_file, workflow_of  # noqa: E402
from pd_core import DESIGN_PATHS, SCREENS_FILE, contract_design_path, design_path_of, screen_of  # noqa: E402
from pd_core import EXEC_FLOOR, EXEC_SKIPPABLE, SCALE_RANK, SCALES, contract_scale, scale_of  # noqa: E402

ENGINE_SKILLS = HERE.parent.parent
PS = ENGINE_SKILLS / "product-start/scripts/ps_state.py"
PD = ENGINE_SKILLS / "product-design/scripts/product_design.py"
PB = ENGINE_SKILLS / "product-build/scripts/product_build.py"
STATE_REL = ".ai-workflow/change.json"
LOCK_REL = ".ai-workflow/.change.lock"
CHANGES_DIR = "docs/changes"
WORK_DIR = ".ai-workflow/changes"
PLAN_FILES = ("docs/build/implementation-plan.json", "docs/build/00-implementation-plan.md", "docs/build/build-profile.toml")
ACTIVE = ("draft", "awaiting_contract_approval", "executing", "escalated", "awaiting_final_approval", "finalizing")
RISKY_PATTERNS = ("**/migrations/**", "**/alembic/versions/**", "**/*.sql", "**/prisma/migrations/**", "**/db/migrate/**")
ALWAYS_ALLOWED = (".ai-workflow/*", ".ai-workflow/**", "docs/changes/*")
SCHEMA_V1, SCHEMA_V2 = "product-change/v1", "product-change/v2"  # v2: 영향 그래프(items·direct·indirect)를 무손실 정규화(graph)로 저장
IMPACT_GRAPH = "impact-graph/v1"
GRAPH_KEYS = ("items", "direct", "indirect")
ITEM_FIELDS = ("node", "loc", "kind", "stage", "level", "path", "why")
CONTRACT_KEYS = ("purpose", "policy", "ids", "keep", "design", "build", "files", "db_api", "tests", "risky_ops", "verification")


# ================================================================ 공통
class Blocked(Exception):
    def __init__(self, error: str, message: str, **extra):
        super().__init__(message)
        self.payload = {"ok": False, "error": error, "message": message, **extra}


def emit(obj: dict, code: int = 0) -> None:
    print(json.dumps(obj, ensure_ascii=False, indent=2))
    sys.exit(code)


def now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def digest(obj) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


def run(script: Path, *args) -> tuple[int, dict]:
    p = subprocess.run([sys.executable, "-I", str(script), *map(str, args)], capture_output=True, text=True)
    try:
        return p.returncode, json.loads(p.stdout)
    except json.JSONDecodeError:
        return p.returncode, {"raw": (p.stdout + p.stderr)[-2000:]}


def git(project: Path, *args, check: bool = True) -> str:
    p = subprocess.run(["git", *args], cwd=project, capture_output=True, text=True)
    if check and p.returncode != 0:
        raise Blocked("git_failed", f"git {' '.join(args)}: {p.stderr.strip()[:200]}")
    return p.stdout


def git_bytes(project: Path, rev: str, rel: str) -> bytes | None:
    p = subprocess.run(["git", "show", f"{rev}:{rel}"], cwd=project, capture_output=True)
    return p.stdout if p.returncode == 0 else None


def match(rel: str, pats) -> bool:
    return any(fnmatch.fnmatch(rel, pat) or fnmatch.fnmatch(rel, pat.rstrip("/") + "/**") or rel.startswith(pat.rstrip("*").rstrip("/") + "/")
               and pat.endswith(("/", "/**")) for pat in pats)


# ================================================================ 상태 파일(잠금·원자적·동시 변경 감지)
_LOADED: dict[int, str] = {}


def load(project: Path) -> dict:
    p = project / STATE_REL
    if not p.is_file():
        return {}
    raw = p.read_bytes()

    def nodup(pairs):
        out = {}
        for k, v in pairs:
            if k in out:
                raise Blocked("state_duplicate_keys", f"{STATE_REL}에 같은 키({k})가 두 번 있습니다(병합 흔적). 자동으로 고르지 않습니다.")
            out[k] = v
        return out
    try:
        st = json.loads(raw.decode("utf-8"), object_pairs_hook=nodup)
    except (ValueError, UnicodeDecodeError) as e:
        raise Blocked("state_unreadable", f"{STATE_REL}을 읽을 수 없습니다: {e}" + (" 병합 충돌 표시가 있습니다." if b"<<<<<<<" in raw else ""))
    _LOADED[id(st)] = sha256_bytes(raw)
    return expand_state(st)


# ---------------------------------------------------------------- 영향 그래프 정규화(M5): 노드·위치·경로·근거를 모두 보존(무손실)
def _graph_sha(imp: dict) -> str:
    return digest({k: imp.get(k) for k in GRAPH_KEYS})


def compact_impact(imp):
    """영향 기록의 items·direct·indirect → graph(문자열 사전 + 열 배열). 아무것도 버리지 않으며, 다시 펼친 결과가 원래와 같을 때만 바꿉니다.
    승인 당시 근거(path·why·loc)를 재계산 결과로 대신하지 않기 위해 요약(digest)만 남기는 방식은 쓰지 않습니다."""
    if not isinstance(imp, dict) or "graph" in imp or not isinstance(imp.get("items"), list):
        return imp
    idx: dict[str, int] = {}
    tab: list[str] = []

    def s(x):
        if not isinstance(x, str):
            raise TypeError
        if x not in idx:
            idx[x] = len(tab)
            tab.append(x)
        return idx[x]
    try:
        rows = []
        for it in imp["items"]:
            if not isinstance(it, dict) or set(it) != set(ITEM_FIELDS) or not isinstance(it["path"], list):
                raise TypeError
            rows.append([s(it[k]) if it[k] is not None else None for k in ITEM_FIELDS[:5]] + [[s(x) for x in it["path"]], s(it["why"])])
        lists = {k: [s(x) for x in imp[k]] for k in ("direct", "indirect") if isinstance(imp.get(k), list)}
    except (TypeError, KeyError):
        return imp  # 예상 밖 모양: 그대로 둠
    g = {"format": IMPACT_GRAPH, "fields": list(ITEM_FIELDS), "strings": tab, "items": rows, **lists, "sha256": _graph_sha(imp)}
    out = {k: v for k, v in imp.items() if k not in GRAPH_KEYS} | {"graph": g}
    return out if expand_impact(out) == imp else imp


def expand_impact(imp):
    if not isinstance(imp, dict) or not isinstance(imp.get("graph"), dict) or imp["graph"].get("format") != IMPACT_GRAPH:
        return imp
    g, tab = imp["graph"], imp["graph"]["strings"]
    t = lambda i: tab[i] if i is not None else None  # noqa: E731
    out = {k: v for k, v in imp.items() if k != "graph"}
    out["items"] = [dict(zip(ITEM_FIELDS, [t(r[0]), t(r[1]), t(r[2]), t(r[3]), t(r[4]), [tab[i] for i in r[5]], t(r[6])])) for r in g["items"]]
    for k in ("direct", "indirect"):
        if k in g:
            out[k] = [tab[i] for i in g[k]]
    return out


def impact_graph_ok(imp) -> bool | None:
    """정규화된 영향 기록이 저장 당시 내용 그대로인지(펼친 결과의 해시 = 기록된 sha256). 정규화되지 않은 기록이면 None."""
    raw = imp.get("_graph_sha256") if isinstance(imp, dict) else None
    return None if raw is None else _graph_sha(imp) == raw


def _impacts(pk: dict):
    yield pk, "impact"
    for k in list((pk.get("impact_archive") or {})):
        yield pk["impact_archive"], k


def expand_state(st: dict) -> dict:
    for pk in (st.get("packages") or {}).values():
        if isinstance(pk, dict):
            for holder, k in _impacts(pk):
                v = holder.get(k)
                if isinstance(v, dict) and isinstance(v.get("graph"), dict):
                    e = expand_impact(v)
                    e["_graph_sha256"] = v["graph"].get("sha256")  # 메모리에서만(저장 때 빠짐): 무결성 확인용
                    holder[k] = e
    return st


def compact_state(st: dict) -> dict:
    """저장용 사본: v2 상태면 영향 그래프를 정규화합니다(v1 = 이전 형식 그대로, 공식 이관 state-compact로만 v2가 됨)."""
    out = copy.deepcopy(st)
    for pk in (out.get("packages") or {}).values():
        if isinstance(pk, dict):
            for holder, k in _impacts(pk):
                v = holder.get(k)
                if isinstance(v, dict):
                    v.pop("_graph_sha256", None)
                    if out.get("schema") == SCHEMA_V2:
                        holder[k] = compact_impact(v)
    return out


def replace_impact(pk: dict, new: dict) -> None:
    """영향 분석을 다시 계산해 바꿀 때: 계약 승인이 가리키던 이전 영향 기록(승인 당시 근거)은 impact_archive[digest]에 그대로 보관합니다.
    재계산 결과가 승인 당시 결과를 대신하지 않도록(같은 digest면 보관할 필요 없음)."""
    old = pk.get("impact")
    if isinstance(old, dict) and old.get("digest") and old["digest"] != (new or {}).get("digest"):
        approved = {x.get("impact_digest") for x in pk.get("contract_approvals") or []}
        if old["digest"] in approved and old["digest"] not in (pk.get("impact_archive") or {}):
            pk.setdefault("impact_archive", {})[old["digest"]] = dict(old, archived_at=now(), archived_reason="contract_approval_basis")
    pk["impact"] = new


def impact_basis(pk: dict) -> dict:
    """현재 영향 기록과 마지막 계약 승인 당시 영향 기록의 관계(표시용): 같음 / 다름(승인 당시 기록 보관 여부)."""
    appr = (pk.get("contract_approvals") or [None])[-1] or {}
    cur = (pk.get("impact") or {}).get("digest")
    ad = appr.get("impact_digest")
    out = {"current_digest": cur, "approved_digest": ad, "same_as_approved": ad is not None and ad == cur}
    if ad and ad != cur:
        out["approved_record"] = "impact_archive" if ad in (pk.get("impact_archive") or {}) else "not_archived(이 엔진 이전 기록: 승인 기록의 impact_digest·impact_scope만 있음)"
        out["note"] = "현재 영향 기록은 승인 이후 다시 계산한 결과입니다. 승인 근거는 승인 당시 기록(impact_archive)과 승인 기록의 impact_scope입니다."
    ok = [impact_graph_ok(v) for _, v in [(None, pk.get("impact"))] + [(None, x) for x in (pk.get("impact_archive") or {}).values()]]
    if any(x is False for x in ok):
        out["graph_integrity"] = "mismatch(저장된 영향 그래프가 기록된 sha256과 다릅니다 — 수정 의심)"
    return out


def save(project: Path, st: dict) -> None:
    p = project / STATE_REL
    lock = project / LOCK_REL
    p.parent.mkdir(parents=True, exist_ok=True)
    try:
        fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        os.write(fd, str(os.getpid()).encode())
        os.close(fd)
    except FileExistsError:
        try:
            pid = int(lock.read_text().strip() or 0)
            os.kill(pid, 0)
            raise Blocked("state_locked", f"다른 프로세스(pid {pid})가 {STATE_REL}을 쓰는 중입니다.")
        except (ValueError, ProcessLookupError):
            lock.unlink(missing_ok=True)
            return save(project, st)
    try:
        seen = _LOADED.get(id(st))
        cur = sha256_bytes(p.read_bytes()) if p.exists() else None
        if seen is not None and cur != seen:
            raise Blocked("state_conflict", f"이 명령이 {STATE_REL}을 읽은 뒤 다른 명령이 바꿨습니다. 덮어쓰지 않았습니다.")
        if seen is None and cur is not None and id(st) not in _LOADED:
            raise Blocked("state_conflict", f"{STATE_REL}이 이미 있습니다(읽지 않고 쓰려 함).")
        st["updated_at"] = now()
        data = (json.dumps(compact_state(st), ensure_ascii=False, indent=2) + "\n").encode("utf-8")
        fd, tmp = tempfile.mkstemp(dir=p.parent, prefix=".change.", suffix=".tmp")
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.replace(tmp, p)
        _LOADED[id(st)] = sha256_bytes(data)
    finally:
        lock.unlink(missing_ok=True)


def require_enabled(project: Path) -> dict:
    st = load(project)
    if not st.get("enabled"):
        raise Blocked("change_disabled", "변경 패키지 기능이 꺼져 있습니다. 사용자 동의 후 enable(계획) → --confirm --note로 켭니다.")
    return st


def get_pkg(st: dict, pid: str) -> dict:
    pk = (st.get("packages") or {}).get(pid or "")
    if not pk:
        raise Blocked("unknown_package", f"{pid} 패키지가 없습니다.")
    return pk


def log(pk: dict, event: str, **kw) -> None:
    pk.setdefault("history", []).append({"at": now(), "event": event, **kw})


# ================================================================ 프로젝트 사실
def planning_state(project: Path) -> dict:
    """state.yaml의 planning 상태·revision·승인 해시·제출 스냅샷(읽기 전용)."""
    y = (project / ".ai-workflow/state.yaml").read_text(encoding="utf-8") if (project / ".ai-workflow/state.yaml").is_file() else ""
    m = re.search(r"^  planning:\n(.*?)(?=^  \w+:|^\S)", y, re.S | re.M)
    b = m.group(1) if m else ""
    status = (re.search(r"^    status:\s*(\S+)", b, re.M) or [None, None])[1]
    rev = (re.search(r"^    revision:\s*(\d+)", b, re.M) or [None, None])[1]

    def block(name):
        bm = re.search(rf"^    {name}:\n((?:^      .*\n)*)", b, re.M)
        if not bm:
            return {}
        r = (re.search(r"^      revision:\s*\"?(\w+)", bm.group(1), re.M) or [None, None])[1]
        return {"revision": r, "hashes": dict(re.findall(r"(docs/planning/[\w./-]+?)\"?\s*:\s*\"?([0-9a-f]{64})", bm.group(1)))}
    return {"status": status, "revision": int(rev) if rev else None, "approved": block("approved"), "submitted": block("submitted")}


def design_digest(project: Path) -> str | None:
    if not (project / ".ai-workflow/design.json").is_file():
        return None
    code, out = run(PD, "status", "--project", project)
    return ((out.get("changes") or {}).get("effective_digest")) or digest({k: (v or {}).get("approved_revision") for k, v in (out.get("stages") or {}).items()})


def plan_approved(project: Path) -> dict:
    p = project / ".ai-workflow/build.json"
    if not p.is_file():
        return {}
    b = json.loads(p.read_text(encoding="utf-8"))
    return {"status": b["plan"]["status"], "revision": b["plan"].get("revision"), "hashes": ((b["plan"].get("approved") or {}).get("hashes")) or {}}


def worktree_snapshot(project: Path) -> dict:
    """작업 트리의 미커밋 파일(수정·추가·삭제)과 해시. 패키지 시작 전 사용자 작업을 구분하는 기준.
    이름 변경(스테이징된 `old -> new`)은 두 경로를 모두 기록합니다(옛 경로는 없음=None) — 이동을 새 파일 하나로만 보지 않음."""
    out = {}
    for line in git(project, "status", "--porcelain", "--untracked-files=all").splitlines():
        for rel in [x.strip('"') for x in line[3:].split(" -> ")]:
            if rel.startswith((".ai-workflow/", ".claude/")):
                continue
            out[rel] = sha256_file(project / rel) if (project / rel).is_file() else None
    return out


def open_sha(project: Path, pk: dict, rel: str) -> str | None:
    """패키지 시작 시점의 파일 해시(미커밋이면 그 시점 작업 트리, 아니면 시작 커밋)."""
    dirty = pk["base"]["dirty"]
    if rel in dirty:
        return dirty[rel]
    b = git_bytes(project, pk["base"]["commit"], rel)
    return sha256_bytes(b) if b is not None else None


def changed_since_open(project: Path, pk: dict) -> dict[str, tuple]:
    # --no-renames: 이름 변경을 '옛 경로 삭제 + 새 경로 추가'로 모두 봅니다(옛 경로가 계약 밖이면 범위 검사에 잡혀야 함)
    rels = set(pk["base"]["dirty"]) | set(git(project, "diff", "--name-only", "--no-renames", pk["base"]["commit"]).splitlines()) | set(worktree_snapshot(project))
    out = {}
    for rel in sorted(rels):
        if rel.startswith((".ai-workflow/", ".claude/")):
            continue
        cur = sha256_file(project / rel) if (project / rel).is_file() else None
        o = open_sha(project, pk, rel)
        if cur != o:
            out[rel] = (o, cur)
    return out


# ================================================================ 계약
def load_contract(path: Path) -> dict:
    try:
        c = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise Blocked("invalid_contract", f"계약 JSON을 읽을 수 없습니다: {e}")
    missing = [k for k in CONTRACT_KEYS if k not in c]
    if missing or c.get("schema") != "change-contract/v1":
        raise Blocked("invalid_contract", "계약은 schema change-contract/v1과 필수 항목이 필요합니다.", missing=missing,
                      template={"schema": "change-contract/v1", "purpose": "", "policy": "", "ids": {"add": [], "modify": [], "remove": []},
                                "keep": [], "design": {"units": [], "screens": [], "files": []}, "build": {"rework": [], "regression": []},
                                "files": [], "db_api": {"migrations": [], "api": {"add": [], "modify": [], "remove": []}},
                                "tests": {"remove": [], "modify": [], "add": []}, "risky_ops": [], "verification": []})
    if not str(c.get("purpose") or "").strip():
        raise Blocked("invalid_contract", "변경 목적(purpose)이 비어 있습니다.")
    d = c.get("design") if isinstance(c.get("design"), dict) else {}
    if "path" in d and contract_design_path(c) not in DESIGN_PATHS:
        raise Blocked("invalid_contract", f"design.path는 {', '.join(DESIGN_PATHS)} 중 하나입니다(적지 않으면 preview).", value=d.get("path"))
    if "preview_resync" in d and not isinstance(d.get("preview_resync"), list):
        raise Blocked("invalid_contract", "design.preview_resync는 화면 ID 목록입니다.")
    if "scale" in c and contract_scale(c) not in SCALES:
        raise Blocked("invalid_contract", f"scale은 {', '.join(SCALES)} 중 하나입니다(적지 않으면 standard).", value=c.get("scale"))
    ex = c.get("execution")
    if ex is not None and not (isinstance(ex, dict) and isinstance(ex.get("skip", []), list) and isinstance(ex.get("reuse", []), list)
                               and all(isinstance(x, dict) and x.get("item") for x in ex.get("skip", []))):
        raise Blocked("invalid_contract", 'execution은 {"skip": [{"item": "<항목>", "reason": "<근거>"}], "reuse": ["<재사용 산출물>"]} 형식입니다.',
                      items=list(EXEC_SKIPPABLE))
    return c


def render_contract(pid: str, c: dict, rev: int, imp: dict, gaps: dict) -> str:
    ids = c["ids"]
    lines = [f"# 변경 계약 {pid} (revision {rev})", "", "> 엔진이 생성한 문서입니다. 직접 수정하지 말고 amend-contract로 개정합니다.", "",
             "## 목적", c["purpose"], "", "## 정책", c["policy"] or "-", "",
             "## 요구사항 ID", f"- 추가: {', '.join(ids.get('add') or []) or '없음'}", f"- 수정: {', '.join(ids.get('modify') or []) or '없음'}",
             f"- 폐기: {', '.join(ids.get('remove') or []) or '없음'}", "", "## 유지해야 할 기존 계약", *[f"- {x}" for x in c["keep"] or ["(명시 없음)"]], "",
             "## 영향 범위(엔진 분석)", f"- 영향 화면: {', '.join(imp['screens']) or '없음'}", f"- 영향 디자인 단위: {', '.join(imp['design_units']) or '없음'}",
             f"- 영향 단계: {', '.join(imp['stages_affected']) or '없음'} / 승계(영향 없음): {', '.join(imp['stages_inherited']) or '없음'}",
             f"- 영향 배치: {', '.join(imp['batches']) or '없음'}", f"- 프리뷰 파일: {', '.join(imp['preview_files']) or '없음'}",
             *[f"- 범위 확대: {w}" for w in imp["widened"]], "",
             "## 디자인 변경 범위", f"- 단위: {', '.join(c['design'].get('units') or []) or '없음'}", f"- 화면: {', '.join(c['design'].get('screens') or []) or '없음'}",
             *design_path_lines(c), *scale_lines(c), "",
             "## 구현 범위", f"- 재작업 배치: {', '.join(c['build'].get('rework') or []) or '없음'}", f"- 회귀만: {', '.join(c['build'].get('regression') or []) or '없음'}",
             f"- 허용 파일: {', '.join(c['files']) or '없음'}", "", "## DB·API", f"- 마이그레이션: {', '.join(c['db_api'].get('migrations') or []) or '없음'}",
             f"- API: {json.dumps(c['db_api'].get('api') or {}, ensure_ascii=False)}", "",
             "## 테스트", *[f"- 삭제: {t.get('ac')} {', '.join(t.get('paths') or [])} {', '.join(t.get('cases') or [])}" for t in c["tests"].get("remove") or []],
             *[f"- 수정: {t}" for t in c["tests"].get("modify") or []], *[f"- 추가: {t}" for t in c["tests"].get("add") or []], "",
             "## 위험 작업 허용", *[f"- {x}" for x in c["risky_ops"] or ["없음"]],
             *([f"- (정규화 위험 태그: {', '.join(sorted(risk_tags(c['risky_ops'])))})"] if risk_tags(c["risky_ops"]) else []),
             "", "## 검증 기준", *[f"- {x}" for x in c["verification"] or ["(엔진 기본 검증)"]]]
    rw = risk_gaps(project_for_render[0], c) if project_for_render else []
    if rw:
        lines += ["", "## ⚠ 재작업 배치의 계획상 위험 태그가 계약에 없음(이대로면 그 배치 시작이 막힘)", *[f"- {x}" for x in rw]]
    rv = review_scope(c)
    if rv:
        lines += ["", "## 검토 범위(영향 분석 대상 — 바꾸지 않음)", f"- {', '.join(sorted(rv))}",
                  "- 이 단위·파일은 계약이 바꾸지 않기로 한 영향 대상입니다. 바뀌면 계약 밖 변경으로 멈춥니다. 최종 묶음에 '바꾸지 않음'으로 표시됩니다."]
    reg = engine_regression(c, imp)
    if reg:
        lines += ["", "## 회귀 검증 범위(엔진: 영향 배치 — 계약 직접 변경 대상 아님)", f"- {', '.join(reg)}",
                  "- 영향 분석이 찾은 배치는 재작업 없이 회귀 검증만 합니다(계약 재승인 사유 아님). 구현되지 않은 배치는 검증할 코드가 없어 건너뜁니다."]
    if any(gaps.values()):
        lines += ["", "## ⚠ 계약이 덮지 못한 영향(승인 불가)", *[f"- {k}: {', '.join(v)}" for k, v in gaps.items() if v]]
    return "\n".join(lines) + "\n"


project_for_render: list = []  # render_contract가 위험 경고를 계산할 프로젝트(명령 진입 시 설정)


# ================================================================ 디자인 실행 경로(변경 유형과 별개)
PATH_LABEL = {"direct": "Direct — 기존 디자인 시스템으로 제품 코드에 바로 반영, 제품 화면 실측(프리뷰 수정·빌드·실측 없음)",
              "preview": "Preview — design-preview 구현 → 영향 화면 실측",
              "exploration": "Exploration — 디자인 탐색 후 Preview 경로"}


def design_path_lines(c: dict) -> list[str]:
    if not has_design_scope(c) and not contract_design_path(c):
        return []
    path = design_path_of(c)
    out = [f"- 디자인 실행 경로: {PATH_LABEL[path]}" + ("" if contract_design_path(c) else " (계약에 적지 않음 → 기존 동작)")]
    reason = str(c["design"].get("path_reason") or "").strip()
    if reason:
        out.append(f"- 경로 판단 근거: {reason}")
    if path == "direct":
        out += ["- 생략: design-preview 수정·빌드·실측, 디자인 탐색·이미지 생성·시안 비교",
                "- 유지: 필요한 디자인 문서 수정·정합성, 제품 화면 실측(영향 화면·상태 브라우저 E2), 토큰·공통 컴포넌트 검사, 계약 범위 검사, 영향 배치 회귀",
                "- 최종 승인 후 이 화면들의 시각 기준은 승인 문서 + 검증된 제품 구현으로 옮겨집니다(기존 프리뷰는 낡은 참고로 표시, 삭제하지 않음)"]
    if c["design"].get("preview_resync"):
        out.append(f"- 프리뷰 재동기화(시각 기준을 다시 프리뷰로): {', '.join(c['design']['preview_resync'])}")
    return out


def has_design_scope(c: dict) -> bool:
    d = c.get("design") or {}
    return bool(d.get("units") or d.get("screens") or d.get("files"))


def build_profile_has_browser(project: Path) -> bool:
    """구현 프로필에 브라우저 검증 단계(report.format = pb-ui)가 있는지(읽기 전용) — 제품 화면을 실측할 수단."""
    import tomllib  # noqa: PLC0415
    p = project / "docs/build/build-profile.toml"
    try:
        prof = tomllib.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return any(((s.get("report") or {}).get("format")) == "pb-ui" for s in ((prof.get("verify") or {}).get("steps") or []) if isinstance(s, dict))


def plan_screen_batches(project: Path) -> dict[str, list[str]]:
    """구현 계획의 화면 → 그 화면을 소유(screens)하거나 바꾸는(touches) 배치."""
    try:
        plan = json.loads((project / PLAN_FILES[0]).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    out: dict[str, list[str]] = {}
    for b in plan.get("batches") or []:
        for sid in list(b.get("screens") or []) + list(b.get("touches") or []):
            out.setdefault(sid, []).append(b["id"])
    return out


def existing_screens(project: Path) -> set[str]:
    p = project / SCREENS_FILE
    return set(re.findall(r"^##\s+(SCR-\d{3})\b", p.read_text(encoding="utf-8"), re.M)) if p.is_file() else set()


def design_path_assessment(project: Path | None, c: dict, imp: dict) -> dict | None:
    """디자인 실행 경로의 적합성(결정적 사실만). direct를 막는 사실(direct_blockers)이 있으면 direct 계약은 승인할 수 없습니다(gaps.design_path).
    새 디자인 방향·시안 비교가 필요한지(exploration)와 사용자 의사(프리뷰·이미지 생성 원치 않음)는 AI가 요청에서 판단해 계약에 적습니다."""
    d = c.get("design") or {}
    if not (has_design_scope(c) or imp.get("stages_affected") or contract_design_path(c)):
        return None
    blockers = []
    if "tokens" in (d.get("units") or []):
        blockers.append("전역 토큰·테마 변경(design.units: tokens)은 기존 디자인 시스템 밖입니다")
    screens = sorted({screen_of(x) for x in d.get("screens") or []})
    if not screens:
        blockers.append("바꿀 화면(design.screens)이 없습니다 — direct는 제품 화면 실측 대상이 있어야 합니다")
    if project is not None:
        known = existing_screens(project)
        new_scr = sorted({x for x in screens + [i for i in (c["ids"].get("add") or []) if str(i).startswith("SCR-")] if x not in known})
        if new_scr:
            blockers.append(f"새 화면 {new_scr} — 신규 화면 구성은 preview 경로입니다")
        if screens and not build_profile_has_browser(project):
            blockers.append("구현 프로필에 브라우저 검증 단계(report.format = \"pb-ui\")가 없어 제품 화면을 실측할 수 없습니다")
        owners = plan_screen_batches(project)
        unbuilt = [x for x in screens if x in known and not owners.get(x)]
        if unbuilt:
            blockers.append(f"구현 배치가 없는 화면 {unbuilt} — 제품 화면에서 검증할 수 없습니다")
    resync_bad = []
    rs = [screen_of(x) for x in d.get("preview_resync") or []]
    if rs and design_path_of(c) == "direct":
        resync_bad.append("design.preview_resync는 preview·exploration 경로에서만 씁니다(direct는 프리뷰를 고치지 않음)")
    elif rs and set(rs) - set(screens):
        resync_bad.append(f"design.preview_resync 화면 {sorted(set(rs) - set(screens))}이 design.screens에 없습니다")
    out = {"declared": contract_design_path(c), "effective": design_path_of(c), "recommended": "preview" if blockers else "direct",
           "direct_eligible": not blockers, "direct_blockers": blockers, "contract_problems": resync_bad}
    if any("브라우저 검증 단계" in b for b in blockers):
        out["direct_unavailable"] = DIRECT_SETUP_GUIDE | {"after_setup": "브라우저 단계만이 막는 사실이면 설정·계획 재승인 후 direct 가능"
                                                          + ("" if len(blockers) == 1 else f"(그 밖에 막는 사실: {[b for b in blockers if '브라우저 검증 단계' not in b]})")}
    return out


DIRECT_SETUP_GUIDE = {
    "cause": "구현 프로필(docs/build/build-profile.toml)에 브라우저 검증 단계(report.format = \"pb-ui\")가 없어 제품 화면을 실측할 수 없습니다",
    "required_change": "[[verify.steps]] stage = \"browser\", requires = [\"browser\"], report = { format = \"pb-ui\", file = \"ui.json\" } 단계를 추가하고 "
                       "프로젝트 브라우저 어댑터(예: 엔진 skills/product-build/templates/ui-adapters/)를 연결합니다. UI 배치는 [ui] 설정이 필요합니다",
    "approval": "build-profile.toml은 구현 계획 승인 입력입니다. /product-build에서 plan-validate → submit plan → 사용자 승인(approve plan --note)으로 "
                "계획을 다시 승인합니다(변경 패키지를 시작하기 전에, 계획 승인 상태를 우회하지 않음). 어댑터 설치는 사용자 결정입니다",
    "fallback": "설정할 수 없으면 preview 경로(프리뷰 구현·실측)를 씁니다. 승인된 화면 명세에 이미 있는 디자인으로 맞추는 수정이면 Type A(/product-build)입니다",
}


def design_path_gaps(project: Path | None, c: dict, imp: dict) -> list[str]:
    a = design_path_assessment(project, c, imp)
    if not a:
        return []
    return (a["direct_blockers"] if a["effective"] == "direct" else []) + a["contract_problems"]


# ================================================================ 작업 규모와 실행 계획(변경 유형·디자인 실행 경로·위험도와 별개)
EXEC_LABEL = {"planning_docs": "기획 문서 개정(snapshot-planning)", "design_docs": "디자인 문서(SCR·VD 등) 수정", "preview": "design-preview 구현·실측",
              "exploration": "디자인 탐색(design-explore·시안 비교)", "images": "이미지·자산 생성·교체", "build_plan": "구현 계획 개정(snapshot-plan)",
              "new_documents": "새 문서 파일 생성", "new_batches": "새 구현 배치", "design_change": "패키지 디자인 변경(change open --package → verify → submit)",
              "rework": "재작업 배치 구현·verify", "scope_check": "계약 범위 검사(check·최종 묶음)", "integrity": "승인·해시 무결성",
              "regression": "영향 배치 회귀(regression)", "risk_verification": "위험 태그 검증(계획 위험 배치 정책·계약 검증 기준)",
              "product_screen_verification": "Direct 제품 화면 실측(브라우저 E2)", "tests": "기존 테스트 보호(삭제·완화 금지)",
              "finalize": "finalize 정합성", "approvals": "사용자 승인 2회(계약·최종) + 실질 개정 재승인"}
LIGHT_IMPLIED_SKIPS = {"new_documents": "Light: 기존 문서 부분 수정만(새 문서를 만들지 않음)",
                       "new_batches": "Light: 기존 구현 계획·배치 재사용(새 배치 없음)",
                       "exploration": "Light: 디자인 탐색 생략",
                       "images": "Light: 이미지 생성 생략"}


def scale_lines(c: dict) -> list[str]:
    if not contract_scale(c):
        return []
    out = [f"- 작업 규모: {scale_of(c)}"]
    reason = str(c.get("scale_reason") or "").strip()
    if reason:
        out.append(f"- 규모 판단 근거: {reason}")
    for x in (c.get("execution") or {}).get("skip") or []:
        out.append(f"- 생략: {EXEC_LABEL.get(x.get('item'), x.get('item'))} — {x.get('reason') or '(근거 없음)'}")
    for x in (c.get("execution") or {}).get("reuse") or []:
        out.append(f"- 재사용: {x}")
    return out


def scale_assessment(project: Path | None, c: dict, imp: dict) -> dict:
    """작업 규모의 결정적 일관성(규모 자체는 AI가 요청·프로젝트 상태로 판단해 계약에 적음 — 화면·파일·배치 수로 정하지 않음).
    light_blockers: Light의 기본 실행 수준(기존 문서 부분 수정·기존 계획 재사용·탐색 생략)과 맞지 않는 사실. 위험 태그·Type E는 막는 사실이 아닙니다
    (위험은 규모와 별개로 필수 검증을 강화)."""
    d = c.get("design") or {}
    db = c.get("db_api") or {}
    blockers = []
    if "tokens" in (d.get("units") or []):
        blockers.append("전역 디자인 계약(토큰·테마) 변경")
    if db.get("migrations") or any((db.get("api") or {}).get(k) for k in ("add", "modify", "remove")):
        blockers.append("데이터 모델·API 계약 변경(db_api)")
    if design_path_of(c) == "exploration":
        blockers.append("새 디자인 방향 탐색(design.path: exploration)")
    if project is not None:
        known = existing_screens(project)
        new_scr = sorted({screen_of(x) for x in d.get("screens") or []} | {i for i in (c["ids"].get("add") or []) if str(i).startswith("SCR-")})
        new_scr = [x for x in new_scr if x not in known]
        if new_scr:
            blockers.append(f"새 화면 {new_scr}")
    return {"declared": contract_scale(c), "effective": scale_of(c), "reason": str(c.get("scale_reason") or "").strip() or None,
            "light_eligible": not blockers, "light_blockers": blockers,
            "recommended": "light" if not blockers else "standard",
            "note": "규모는 요구사항 명확성·의존성·사용자 흐름 변경·디자인 시스템 재사용·신규 화면/상호작용·API·데이터·권한·불확실성·기존 산출물 재사용으로 "
                    "AI가 판단합니다. 엔진 추천은 Light와 맞지 않는 사실이 없으면 light, 있으면 standard(규모가 크고 불확실하면 full)입니다. "
                    "위험도는 규모와 별개로 필수 검증을 강화합니다."}


def execution_skips(c: dict) -> dict[str, dict]:
    """생략 항목(계약 선언 + Light 기본 생략). {item: {reason, source}}"""
    out = {}
    if scale_of(c) == "light" and contract_scale(c):
        for k, why in LIGHT_IMPLIED_SKIPS.items():
            if k == "exploration" and design_path_of(c) == "exploration":
                continue
            out[k] = {"reason": why, "source": "scale"}
    for x in (c.get("execution") or {}).get("skip") or []:
        out[str(x.get("item"))] = {"reason": str(x.get("reason") or "").strip(), "source": "contract"}
    return out


def execution_plan(project: Path | None, c: dict, imp: dict) -> dict:
    """변경 계약에서 도출한 실행 계획(읽기 전용): 필수·조건부·생략(근거)·재사용·필수 검증·승인 경계.
    규모는 생략·재사용(무엇을 새로 만들지)만 바꾸고, 필수 검증(안전 하한선)은 규모와 무관하게 같습니다."""
    ids = c.get("ids") or {}
    d = c.get("design") or {}
    has_ids = any(ids.get(k) for k in ("add", "modify", "remove"))
    design = has_design_scope(c) or bool(imp.get("stages_affected"))
    path = design_path_of(c) if design else None
    risk = sorted(risk_tags(c.get("risky_ops") or []))
    required, conditional, reuse = [], [], []
    skipped = {}
    if has_ids:
        required.append("planning_docs")
    else:
        skipped["planning_docs"] = {"reason": "요구사항 ID 변경 없음 — 승인 기획 재사용", "source": "engine"}
        reuse.append("승인 기획 문서(변경 없음)")
    if design:
        required.append("design_change")
        conditional.append("design_docs")
        if path in ("preview", "exploration"):
            required.append("preview")
        else:
            skipped["preview"] = {"reason": "Direct: 제품 화면 실측으로 검증(프리뷰 수정·빌드·실측 없음)", "source": "design_path"}
            reuse.append("기존 프리뷰(바뀐 화면은 시각 기준을 제품 구현으로 옮기고 낡은 참고로 표시)")
        if path == "exploration":
            required.append("exploration")
        elif "exploration" not in skipped:
            skipped["exploration"] = {"reason": "새 디자인 방향 탐색 아님", "source": "design_path"}
    else:
        for k in ("design_docs", "preview", "exploration", "images"):
            skipped[k] = {"reason": "디자인 변경 없음 — 디자인 산출물 요구 안 함", "source": "engine"}
        reuse.append("승인 디자인 산출물(변경 없음)")
    if design and "images" not in skipped and not any(str(u).startswith(("AST-", "ASSET")) for u in d.get("units") or []):
        conditional.append("images")
    conditional.append("build_plan")
    if (c.get("build") or {}).get("rework"):
        required.append("rework")
    reg_only = sorted(set((c.get("build") or {}).get("regression") or []) | set(engine_regression(c, imp)))
    if reg_only:
        reuse.append(f"구현 배치 {', '.join(reg_only)}(재작업 없이 회귀 검증만)")
    reuse += [f"승인 단계 {', '.join(imp.get('stages_inherited') or [])}(영향 없음 — 재승인 없음)"] if imp.get("stages_inherited") else []
    reuse += list((c.get("execution") or {}).get("reuse") or [])
    for k, v in execution_skips(c).items():
        skipped.setdefault(k, v)
        if v["source"] == "contract":
            skipped[k] = v
    required = [x for x in required if x not in skipped]
    conditional = [x for x in conditional if x not in skipped and x not in required]
    verification = ["scope_check", "integrity", "regression", "tests", "finalize", "approvals"]
    if risk:
        verification.append("risk_verification")
    if path == "direct":
        verification.append("product_screen_verification")
    return {"scale": scale_of(c), "scale_declared": contract_scale(c), "design_path": path, "risk_tags": risk,
            "required": [{"item": x, "label": EXEC_LABEL[x]} for x in required],
            "conditional": [{"item": x, "label": EXEC_LABEL[x], "when": {"design_docs": "바꿀 문서가 있을 때만", "build_plan": "배치 정의가 바뀔 때만(아니면 계획 기준 승계)",
                                                                       "images": "자산 변경이 필요할 때만"}.get(x, "")} for x in conditional],
            "skipped": [{"item": k, "label": EXEC_LABEL.get(k, k), **v} for k, v in sorted(skipped.items())],
            "reuse": reuse,
            "verification": [{"item": x, "label": EXEC_LABEL[x]} for x in verification] + [{"item": "contract", "label": v} for v in c.get("verification") or []],
            "approval_boundaries": ["변경 계약 1차 승인", "최종 통합 2차 승인",
                                    "실질적 계약 개정(요구사항·정책·디자인 의도·권한·위험 확대·검증 완화) 재승인"]}


def execution_gaps(project: Path | None, c: dict, imp: dict) -> list[str]:
    """실행 계획의 결정적 모순(계약 승인 불가). 규모를 적은 계약만 검사합니다(기존 계약 형식 유지)."""
    if not contract_scale(c):
        return []
    out = []
    a = scale_assessment(project, c, imp)
    if a["effective"] == "light" and a["light_blockers"]:
        out.append(f"Light와 맞지 않는 사실: {'; '.join(a['light_blockers'])} — standard(또는 full)로 판단합니다")
    ids = c.get("ids") or {}
    design = has_design_scope(c) or bool(imp.get("stages_affected"))
    for x in (c.get("execution") or {}).get("skip") or []:
        item = str(x.get("item"))
        if item in EXEC_FLOOR:
            out.append(f"execution.skip {item}: 안전 하한선({EXEC_LABEL[item]})은 규모와 관계없이 생략할 수 없습니다")
        elif item not in EXEC_SKIPPABLE:
            out.append(f"execution.skip {item}: 알 수 없는 항목(생략 가능: {', '.join(EXEC_SKIPPABLE)})")
        elif not str(x.get("reason") or "").strip():
            out.append(f"execution.skip {item}: 생략 근거(reason)가 없습니다")
        elif item == "planning_docs" and any(ids.get(k) for k in ("add", "modify", "remove")):
            out.append("execution.skip planning_docs: 요구사항 ID를 바꾸는 계약은 기획 개정을 생략할 수 없습니다")
        elif item == "preview" and design and design_path_of(c) in ("preview", "exploration"):
            out.append(f"execution.skip preview: 디자인 실행 경로 {design_path_of(c)}는 프리뷰가 필수입니다(생략하려면 direct로 경로 판단)")
        elif item == "exploration" and design_path_of(c) == "exploration":
            out.append("execution.skip exploration: exploration 경로는 탐색이 필수입니다")
    if risk_tags(c.get("risky_ops") or []) and not c.get("verification"):
        out.append(f"위험 태그 {sorted(risk_tags(c.get('risky_ops') or []))}가 있는데 계약 검증 기준(verification)이 비어 있습니다 — 위험에 필요한 검증을 적습니다")
    return out


IMAGE_EXT = (".png", ".jpg", ".jpeg", ".webp", ".gif", ".svg", ".avif")


def execution_actuals(project: Path, pk: dict) -> dict[str, list[str]]:
    """패키지가 실제로 한 작업(열 때 이후 변경 기준, 읽기 전용)."""
    ch = changed_since_open(project, pk)
    act: dict[str, list[str]] = {k: [] for k in EXEC_SKIPPABLE}
    for rel, (o, n) in ch.items():
        if rel in PLANNING_FILES:
            act["planning_docs"].append(rel)
        elif rel.startswith("docs/design/"):
            act["design_docs"].append(rel)
        elif rel.startswith("design-preview/"):
            act["preview"].append(rel)
        elif rel.startswith("design-explore/"):
            act["exploration"].append(rel)
        if rel in PLAN_FILES:
            act["build_plan"].append(rel)
        if rel.lower().endswith(IMAGE_EXT) and rel.startswith(("design-", "docs/")):
            act["images"].append(rel)
        if o is None and n is not None and rel.startswith("docs/") and not rel.startswith(CHANGES_DIR + "/") and rel.endswith((".md", ".json", ".toml")):
            act["new_documents"].append(rel)
    if act["build_plan"]:
        old = git_bytes(project, pk["base"]["commit"], PLAN_FILES[0])
        pre = project / pk["base"]["backup_dir"] / PLAN_FILES[0]
        if PLAN_FILES[0] in pk["base"]["dirty"] and pre.is_file():
            old = pre.read_bytes()
        try:
            ob = {b["id"] for b in (json.loads(old.decode()) if old else {"batches": []}).get("batches") or []}
            nb = {b["id"] for b in json.loads((project / PLAN_FILES[0]).read_text(encoding="utf-8")).get("batches") or []}
            act["new_batches"] = sorted(nb - ob)
        except (ValueError, OSError):
            pass
    return act


def execution_violations(project: Path, pk: dict) -> list[str]:
    """선언한 실행 계획(생략 항목)과 실제 작업의 차이 → 실행 계획 재평가 필요(scale_exceeded). 규모를 적은 계약만."""
    c = pk["contract"]["scope"]
    if not contract_scale(c):
        return []
    act = execution_actuals(project, pk)
    out = []
    for item, v in sorted(execution_skips(c).items()):
        if act.get(item):
            out.append(f"{item}({EXEC_LABEL.get(item, item)}): 생략하기로 했지만 실제로 했습니다 {act[item][:5]} — {v['reason']}")
    return out


def raise_scale_exceeded(items: list[str]) -> None:
    raise Blocked("scale_exceeded", "실제 작업이 계약의 실행 계획(작업 규모·생략 항목)을 넘었습니다. 실행 계획을 재평가해 계약을 개정합니다 — "
                  "규모 상향·생략 철회는 기술적 개정(승인 승계)이고, 요구사항·정책·디자인 의도·권한·위험 범위가 넓어질 때만 사용자 재승인이 필요합니다.",
                  items=items, next="amend-contract(scale 상향 또는 execution.skip 철회) → 계속")


def review_scope(c: dict) -> set[str]:
    """계약의 검토 범위(review): 영향 분석이 찾았지만 이 계약이 바꾸지 않기로 한 디자인 단위·화면·파일·배치(선택 항목).
    실제 변경 범위(design.units·files·build.rework)·회귀 검증 범위(build.regression + 엔진 영향 배치)와 구분합니다(P1)."""
    return {str(x).strip() for x in (c.get("review") or []) if str(x).strip()}


def engine_regression(c: dict, imp: dict) -> list[str]:
    """영향 분석이 찾은 배치 중 계약이 재작업·회귀로 적지 않은 것 → 자동 회귀 검증 범위(계약 공백·재승인 사유가 아님)."""
    b = c.get("build") or {}
    return sorted(set(imp.get("batches") or []) - set(b.get("rework") or []) - set(b.get("regression") or []))


def plan_batch_reasons(project: Path) -> dict[str, list]:
    """구현 상태의 배치별 사용자 승인 사유(읽기 전용)."""
    return {k: list(x.get("approval_reasons") or []) for k, x in ((build_state(project).get("batches")) or {}).items() if x.get("approval") == "user"}


def risk_gaps(project: Path | None, c: dict) -> list[str]:
    """재작업 배치가 계획에서 받은 위험 태그(risk:…) 중 계약 risky_ops(정규화 태그)가 허용하지 않은 것. 계약 승인 전에 드러냅니다(P3)."""
    if project is None:
        return []
    allowed = risk_tags(c.get("risky_ops") or [])
    reasons = plan_batch_reasons(project)
    out = []
    for bid in sorted(set((c.get("build") or {}).get("rework") or [])):
        miss = sorted(required_risk_tags(reasons.get(bid)) - allowed)
        out += [f"{bid}:{t}" for t in miss]
    return out


def coverage(c: dict, imp: dict, pdiff: dict | None, project: Path | None = None) -> dict:
    """계약이 덮지 못한 영향(gaps). 실제 변경 범위·검토 범위·회귀 검증 범위를 구분합니다(P1).
    - design_units·code_files: 바꿀 범위(design.units/screens·files)나 검토 범위(review) 중 하나로 다뤄야 함(영향을 계약이 인지했는지).
    - batches: 공백이 아님. 계약이 적지 않은 영향 배치는 엔진 회귀 검증 범위가 됩니다(재검증만 필요한 배치를 직접 변경 범위·재승인 사유로 삼지 않음).
    - planning_ids: 실제 기획 차이가 계약 ID를 넘으면 요구사항 변경 → 공백(계약 개정·사용자 승인).
    재작업 배치의 위험 태그 누락은 공백이 아니라 승인 전 경고(risk_warnings)입니다. 허용하지 않은 위험 배치는 batch-start가 막습니다."""
    ids = c["ids"]
    declared = set(ids.get("add") or []) | set(ids.get("modify") or []) | set(ids.get("remove") or [])
    d_units = set(c["design"].get("units") or []) | set(c["design"].get("screens") or [])
    rv = review_scope(c)
    covered = d_units | rv
    gaps = {"design_units": sorted(u for u in set(imp["design_units"]) | set(imp["screens"]) if u not in covered and G.norm(u) not in covered),
            "batches": [],
            "code_files": sorted(f for f in imp["code_mentions"] if not match(f, c["files"]) and f not in rv
                                 and not any(f in (t.get("paths") or []) for t in c["tests"].get("remove") or [])),
            "planning_ids": []}
    if pdiff and pdiff.get("known"):
        actual = set(pdiff["added"]) | set(pdiff["modified"]) | set(pdiff["removed"])
        gaps["planning_ids"] = sorted(actual - declared)
    eg = execution_gaps(project, c, imp)
    if eg:  # 규모·실행 계획 모순(규모를 적은 계약만, 키는 있을 때만)
        gaps["execution"] = eg
    dp = design_path_gaps(project, c, imp)
    if dp:  # direct로 할 수 없는 사실(검증 불가·시스템 밖 변경)이 있는 direct 계약은 승인할 수 없음 — 키는 있을 때만(기존 결과 형식 유지)
        gaps["design_path"] = dp
    return gaps


def gap_fill_hint(gaps: dict, risk_warnings: list | None = None) -> dict:
    """공백을 메우는 계약 보완 제안(AI가 승인 요청 전에 반영 — 사용자 개입 아님). 바꾸지 않을 영향은 review, 위험은 risky_ops."""
    hint = {}
    if gaps.get("design_units") or gaps.get("code_files"):
        hint["review"] = sorted(set(gaps.get("design_units") or []) | set(gaps.get("code_files") or []))
        hint["review_note"] = "바꿀 단위는 design.units/files로, 바꾸지 않을 영향은 review로 옮깁니다"
    if risk_warnings:
        hint["risky_ops"] = sorted({x.split(":", 1)[1] for x in risk_warnings})
        hint["risky_ops_note"] = "재작업 배치가 계획에서 받은 위험 태그입니다. 이 패키지에서 그 배치를 재작업하려면 계약 risky_ops에 태그로 적어 함께 승인받습니다"
    if gaps.get("planning_ids"):
        hint["ids"] = gaps["planning_ids"]
    if gaps.get("execution"):
        hint["scale"] = "standard"
        hint["execution_note"] = "Light와 맞지 않는 사실이 있으면 standard(또는 full)로, 안전 하한선·필수 작업은 execution.skip에서 뺍니다"
    if gaps.get("design_path"):
        hint["design.path"] = "preview"
        hint["design_path_note"] = "direct로 검증·구현할 수 없는 사실이 있습니다. preview(또는 새 디자인 방향이면 exploration)로 바꾸거나 막는 사실을 해소합니다"
    return hint


# 계약 개정 분류(P3): 승인된 의도를 바꾸지 않는 기술적 개정은 엔진이 검증해 이전 승인을 승계합니다.
# 실질 변경(새 요구사항·정책·권한·디자인 범위·위험 증가·검증 완화)은 사용자 재승인이 필요합니다.
_GROW_IS_SUBSTANTIVE = {"design.units": True, "design.screens": True, "design.files": True, "files": True, "build.rework": True,
                        "tests.remove": True, "tests.modify": True, "design.preview_resync": False,
                        "keep": False, "review": False, "build.regression": False, "tests.add": False, "verification": False}


def _contract_list(c: dict, path: str) -> set[str]:
    cur = c
    for k in path.split("."):
        cur = (cur or {}).get(k) if isinstance(cur, dict) else None
    out = set()
    for x in cur or []:
        if isinstance(x, dict):
            out.add(json.dumps(x, sort_keys=True, ensure_ascii=False))
        else:
            s = re.sub(r"\s+", " ", str(x).strip())
            out.add(s.upper() if re.fullmatch(r"[A-Za-z]+-\d{2,3}(?:-[A-Za-z0-9]+)*|B\d+", s) else s)
    return {x for x in out if x}


def classify_amendment(old: dict, new: dict) -> dict:
    """계약 revision 사이의 차이를 기술적(technical)·실질적(substantive)으로 분류합니다. 결정적 규칙만 씁니다(문자열 유사도·AI 판단 없음)."""
    tech, subst = [], []
    for k in ("purpose", "policy"):
        if norm_text(str(old.get(k) or "")) != norm_text(str(new.get(k) or "")):
            subst.append(f"{k} 변경")
    for k in ("add", "modify", "remove"):
        o, n = _contract_list(old, f"ids.{k}"), _contract_list(new, f"ids.{k}")
        if o != n:
            subst.append(f"요구사항 ID {k}: {sorted(o ^ n)}")
    if json.dumps(old.get("db_api"), sort_keys=True) != json.dumps(new.get("db_api"), sort_keys=True):
        subst.append("DB·API 범위 변경")
    for path, grow_subst in _GROW_IS_SUBSTANTIVE.items():
        o, n = _contract_list(old, path), _contract_list(new, path)
        added, removed = sorted(n - o), sorted(o - n)
        if added:
            (subst if grow_subst else tech).append(f"{path} 추가: {added}")
        if removed:
            (tech if grow_subst else subst).append(f"{path} 제거: {removed}")
    os_, ns_ = scale_of(old), scale_of(new)
    if os_ != ns_:
        # 규모 변경 자체는 실행 수준(무엇을 새로 만들지)만 바꿉니다. 안전 하한선·검증 기준·범위가 그대로면 기술적(승인 승계).
        # 검증 기준 제거·회귀 축소·범위 확대는 아래 각 항목 규칙으로 실질적 개정이 됩니다(규모 하향이 검증 약화를 숨기지 못함).
        tech.append(f"작업 규모 {os_} → {ns_}" + (" (상향)" if SCALE_RANK[ns_] > SCALE_RANK[os_] else " (하향 — 검증 조건 그대로일 때만 승계)"))
    elif contract_scale(old) != contract_scale(new):
        tech.append(f"작업 규모 표기({contract_scale(old)} → {contract_scale(new)}, 실제 규모 {ns_} 동일)")
    if norm_text(str(old.get("scale_reason") or "")) != norm_text(str(new.get("scale_reason") or "")):
        tech.append("작업 규모 판단 근거 문구")
    if json.dumps(old.get("execution") or {}, sort_keys=True, ensure_ascii=False) != json.dumps(new.get("execution") or {}, sort_keys=True, ensure_ascii=False):
        tech.append("실행 계획(생략·재사용 항목) 조정 — 안전 하한선은 생략 불가(계약 공백으로 검사)")
    op, np_ = design_path_of(old), design_path_of(new)
    if op != np_:
        # direct → preview: 같은 디자인 의도에 프리뷰 검증을 더함(검증 강화) → 기술적. 그 밖(검증 축소·새 디자인 방향 탐색)은 실질적
        ((tech if (op, np_) == ("direct", "preview") else subst)
         .append(f"디자인 실행 경로 {op} → {np_}" + (" (검증 강화)" if (op, np_) == ("direct", "preview") else "")))
    elif contract_design_path(old) != contract_design_path(new):
        tech.append(f"디자인 실행 경로 표기({contract_design_path(old)} → {contract_design_path(new)}, 실제 경로 {np_} 동일)")
    if norm_text(str((old.get("design") or {}).get("path_reason") or "")) != norm_text(str((new.get("design") or {}).get("path_reason") or "")):
        tech.append("디자인 실행 경로 판단 근거 문구")
    ot, nt = risk_tags(old.get("risky_ops") or []), risk_tags(new.get("risky_ops") or [])
    if nt - ot:
        subst.append(f"위험 작업 추가: {sorted(nt - ot)}")
    elif _contract_list(old, "risky_ops") != _contract_list(new, "risky_ops"):
        tech.append(f"위험 표기 정리(정규화 태그 {sorted(nt)}{' 축소' if ot - nt else ' 동일'})")
    known = set(CONTRACT_KEYS) | {"schema", "review", "scale", "scale_reason", "execution"}
    for k in sorted((set(old) | set(new)) - known):
        if json.dumps(old.get(k), sort_keys=True) != json.dumps(new.get(k), sort_keys=True):
            subst.append(f"알 수 없는 항목 {k} 변경")
    return {"technical": tech, "substantive": subst}


def contract_impact(project: Path, c: dict, pdiff: dict | None) -> dict:
    ids = c["ids"]
    changed = {"known": True, "added": list(ids.get("add") or []), "modified": list(ids.get("modify") or []), "removed": list(ids.get("remove") or []),
               "tokens": "tokens" in (c.get("design") or {}).get("units", [])}
    if pdiff:
        if not pdiff.get("known"):
            changed["known"] = False
            changed["reason"] = pdiff.get("reason")
        for k in ("added", "modified", "removed"):
            changed[k] = sorted(set(changed[k]) | set(pdiff.get(k) or []))
    return G.impact(project, changed)


def current_planning_diff(project: Path, approved_hashes: dict) -> dict:
    old = G.approved_planning_texts(project, approved_hashes)
    return G.planning_diff(old, G.current_planning_texts(project))


# ================================================================ 명령
def transition_problems(project: Path) -> list[str]:
    """중간 상태(기획 작성 중, 디자인 불일치, 구현 배치 진행 중, 디자인 변경 요청 진행 중)에서는 켜기·패키지 시작을 막습니다."""
    out = []
    ps = planning_state(project)
    if ps["status"] not in ("approved", "awaiting_approval"):
        out.append(f"planning이 {ps['status']}입니다(승인 또는 제출 상태에서만)")
    if (project / ".ai-workflow/design.json").is_file():
        code, ds = run(PD, "status", "--project", project)
        probs = [p for p in ((ds.get("cross_verify") or {}).get("problems") or [])]
        if probs:
            out.append(f"디자인 상태가 승인 기준과 다릅니다({', '.join(sorted({p.get('kind') for p in probs}))})")
        if any(x.get("package") is None for x in ((ds.get("changes") or {}).get("pending") or [])):
            out.append("진행 중인 디자인 변경 요청(CR)이 있습니다")
        if any(v.get("status") in ("in_progress", "awaiting_approval") for v in (ds.get("stages") or {}).values()):
            out.append("디자인 단계가 작성·승인 대기 중입니다")
    b = build_state(project)
    act = [k for k, x in (b.get("batches") or {}).items() if x.get("status") in ("in_progress", "paused", "failed")]
    if act:
        out.append(f"구현 배치가 진행 중입니다({', '.join(act)})")
    if b and (b.get("plan") or {}).get("status") not in ("approved", None):
        out.append(f"구현 계획이 {(b.get('plan') or {}).get('status')}입니다")
    return out


def design_support(project: Path) -> tuple[bool, bool]:
    """(디자인 v2인가, 디자인 변경 요청이 켜졌는가) — design.json을 읽기만 합니다(쓰기는 product-design CLI만)."""
    p = project / ".ai-workflow/design.json"
    try:
        st = json.loads(p.read_text())
    except (OSError, json.JSONDecodeError):
        return False, False
    return workflow_of(st) == "v2", bool(((st.get("config") or {}).get("changes") or {}).get("enabled"))


def cmd_enable(project: Path, a) -> None:
    st = load(project)
    if st.get("enabled"):
        emit({"ok": True, "status": "already_enabled"})
    tp = transition_problems(project)
    if tp:
        raise Blocked("transition_in_progress", "작업이 중간 상태라 변경 패키지 기능을 켜지 않습니다(기존 상태 그대로).", problems=tp)
    design_v2, design_on = design_support(project)
    plan = {"add": [STATE_REL], "design_change_requests": ("이미 켜짐" if design_on else "함께 켬(product_design.py change enable, 같은 동의 문장)" if design_v2
                                                           else "디자인 v2가 아니어서 디자인 영향 패키지는 실행 불가(기획·구현 전용)"),
            "note": "기존 승인 기록·상태는 바꾸지 않습니다. 켜지 않은 프로젝트는 기존 승인 경로 그대로입니다."}
    if not (a.confirm and (a.note or "").strip()):
        emit({"ok": True, "status": "plan", "dry_run": True, "plan": plan, "next": "사용자 동의 문장을 받아 enable --confirm --note"})
    if design_v2 and not design_on:
        c, o = run(PD, "change", "enable", "--project", project, "--confirm", "--note", a.note.strip())
        if c != 0:
            hint = ("기획 문서가 승인본과 달라 디자인 쪽 기능을 켤 수 없습니다. 기획 수정 전에 켜거나, 수정본을 /product-start로 제출(awaiting_approval)한 뒤 "
                    "디자인을 쓰지 않는 패키지로 진행하세요. 기획 문서는 건드리지 않았습니다.") if o.get("error") == "planning_not_approved" else None
            raise Blocked("design_enable_failed", "디자인 변경 요청 기능을 켜지 못했습니다(아무것도 쓰지 않음).", design=o, hint=hint)
    st = {"schema": SCHEMA_V2, "enabled": True, "enabled_at": now(), "statement": a.note.strip(), "seq": 0, "packages": {}}
    _LOADED[id(st)] = None
    save(project, st)
    emit({"ok": True, "status": "enabled", "plan": plan})


def cmd_plan(project: Path, a) -> None:
    ps = planning_state(project)
    if a.ids:
        req = json.loads(Path(a.ids).read_text(encoding="utf-8"))
        changed = {"known": True, "added": req.get("add", []), "modified": req.get("modify", []), "removed": req.get("remove", []),
                   "tokens": bool(req.get("tokens"))}
    else:
        base = ps["approved"].get("hashes") or {}
        changed = current_planning_diff(project, base)
    imp = G.impact(project, changed)
    emit({"ok": True, "read_only": True, "planning": {"status": ps["status"], "revision": ps["revision"]}, "changed": changed, "impact": imp,
          "summary": {"direct": len(imp["direct"]), "indirect": len(imp["indirect"]), "stages_affected": imp["stages_affected"],
                      "stages_inherited": imp["stages_inherited"], "batches": imp["batches"], "widened": len(imp["widened"]),
                      "dangling_refs": len(imp["dangling_refs"])}})


def cmd_open(project: Path, a) -> None:
    st = require_enabled(project)
    act = [k for k, v in st["packages"].items() if v["status"] in ACTIVE]
    if act:
        raise Blocked("package_active", f"진행 중인 패키지({', '.join(act)})가 있습니다. 동시에 하나만 진행합니다.", active=act)
    c = load_contract(Path(a.contract))
    tp = [x for x in transition_problems(project) if not x.startswith("planning")]
    if tp:
        raise Blocked("transition_in_progress", "작업이 중간 상태라 변경 패키지를 시작하지 않습니다.", problems=tp)
    ps = planning_state(project)
    if ps["status"] == "approved":
        mode, base_hashes = "approved", ps["approved"]["hashes"]
    elif ps["status"] == "awaiting_approval" and ps["submitted"].get("hashes"):
        mode, base_hashes = "adopt", ps["approved"].get("hashes") or {}  # T9 후 제출된 기획을 패키지가 받아들임
    else:
        raise Blocked("planning_not_ready", f"planning 상태가 {ps['status']}입니다. 승인되었거나(approved) 제출된(awaiting_approval) 기획에서만 시작합니다.")
    approved_texts = G.approved_planning_texts(project, base_hashes) if base_hashes else None
    pdiff = G.planning_diff(approved_texts, G.current_planning_texts(project)) if approved_texts is not None else \
        {"known": False, "reason": "승인된 기획 내용을 Git·작업 트리에서 찾지 못했습니다", "added": [], "modified": [], "removed": []}
    imp = contract_impact(project, c, pdiff if (mode == "adopt" or any(pdiff.get(k) for k in ("added", "modified", "removed")) or not pdiff["known"]) else None)
    design_hit = bool(imp.get("stages_affected") or imp.get("design_units") or (c.get("design") or {}).get("units") or (c.get("design") or {}).get("screens"))
    if design_hit:
        v2, on = design_support(project)
        if not (v2 and on):
            raise Blocked("design_package_unsupported",
                          "이 변경은 디자인에 영향이 있지만 디자인이 v2 변경 요청을 쓸 수 없는 상태입니다(v1 또는 변경 요청 꺼짐). "
                          "디자인 범위 승계를 보장할 수 없어 패키지를 열지 않습니다(아무것도 쓰지 않음). 기존 재개정 경로를 쓰거나 디자인을 v2로 옮긴 뒤 다시 시도하세요.",
                          design_stages=imp.get("stages_affected"), design_v2=v2)
    gaps = coverage(c, imp, pdiff, project)
    st["seq"] = int(st.get("seq") or 0) + 1
    pid = f"CP-{st['seq']:03d}"
    if pid in st["packages"]:
        raise Blocked("package_id_conflict", f"{pid}가 이미 있습니다(다른 Worktree 병합 흔적일 수 있음).")
    cdir = project / CHANGES_DIR
    cdir.mkdir(parents=True, exist_ok=True)
    cjson = cdir / f"{pid}.json"
    cjson.write_text(json.dumps(c, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (cdir / f"{pid}.md").write_text(render_contract(pid, c, 1, imp, gaps), encoding="utf-8")
    dirty = worktree_snapshot(project)
    for rel in (f"{CHANGES_DIR}/{pid}.json", f"{CHANGES_DIR}/{pid}.md"):
        dirty.pop(rel, None)
    wdir = project / WORK_DIR / pid / "pre"
    wdir.mkdir(parents=True, exist_ok=True)
    (project / WORK_DIR / pid / ".gitignore").write_text("*\n")
    backed = []
    for rel, h in dirty.items():  # 패키지 시작 전 미커밋 작업 보관(abandon --restore 기준)
        if h and (project / rel).stat().st_size <= 5 * 1024 * 1024:
            dst = wdir / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(project / rel, dst)
            backed.append(rel)
    pk = {"id": pid, "uid": uuid.uuid4().hex, "status": "awaiting_contract_approval", "opened_at": now(),
          "base": {"commit": git(project, "rev-parse", "HEAD").strip(), "dirty": dirty, "backed_up": backed, "backup_dir": str(wdir.relative_to(project)),
                   "planning": {"mode": mode, "revision": ps["revision"], "approved_revision": ps["approved"].get("revision"), "approved_hashes": base_hashes,
                                "submitted": ps["submitted"] if mode == "adopt" else None},
                   "design_digest": design_digest(project), "plan": plan_approved(project)},
          "contract": {"revision": 1, "file": f"{CHANGES_DIR}/{pid}.json", "md": f"{CHANGES_DIR}/{pid}.md", "sha256": sha256_file(cjson), "scope": c},
          "contract_approvals": [], "impact": imp, "planning_diff": pdiff, "gaps": gaps,
          "planning": {}, "design": {"reviewed_unchanged": []}, "build": {}, "final": None, "finalize": {}, "escalations": []}
    log(pk, "opened", mode=mode)
    st["packages"][pid] = pk
    save(project, st)
    emit({"ok": True, "id": pid, "status": pk["status"], "mode": mode, "contract": pk["contract"]["md"], "impact": {k: imp[k] for k in (
        "screens", "design_units", "stages_affected", "stages_inherited", "batches", "preview_files", "widened")},
          "gaps": gaps, "approvable": not any(gaps.values()), "preexisting_uncommitted": sorted(dirty),
          "regression_scope": engine_regression(c, imp), "risk_warnings": risk_gaps(project, c), "fill_hint": gap_fill_hint(gaps, risk_gaps(project, c)),
          **({"design_path": dpa} if (dpa := design_path_assessment(project, c, imp)) else {}),
          "scale": scale_assessment(project, c, imp), "execution_plan": execution_plan(project, c, imp),
          "next": ("계약이 덮지 못한 영향이 있습니다. fill_hint대로 계약을 보완해 amend-contract 후 승인 요청(승인 전 보완은 사용자 개입이 아님)" if any(gaps.values())
                   else f"{pk['contract']['md']}를 사용자에게 보여 주고 1차 승인 문장을 받아 approve-contract --id {pid} --note")})


def cmd_amend(project: Path, a) -> None:
    st = require_enabled(project)
    pk = get_pkg(st, a.id)
    if pk["status"] not in ("awaiting_contract_approval", "executing", "escalated"):
        raise Blocked("invalid_transition", f"{pk['id']} 상태가 {pk['status']}입니다.")
    c = load_contract(Path(a.contract))
    old_c = copy.deepcopy(pk["contract"]["scope"])
    old_rev = pk["contract"]["revision"]
    rev = old_rev + 1
    pdiff = pk.get("planning_diff")
    if (pk.get("planning") or {}).get("proposal") or pk["base"]["planning"]["mode"] == "adopt":
        pdiff = current_planning_diff(project, pk["base"]["planning"]["approved_hashes"])
    imp = contract_impact(project, c, pdiff)
    gaps = coverage(c, imp, pdiff, project)
    cls = classify_amendment(old_c, c)
    last = (pk.get("contract_approvals") or [None])[-1]
    # 기술적 개정 승계: 직전 revision이 승인돼 실행 중(또는 멈춤)이고, 실질 변경이 없고, 공백이 없고, 영향 범위가 넓어지지 않을 때만
    prev_scope = set((last or {}).get("impact_scope") or (pk["impact"]["design_units"] + pk["impact"]["screens"]))
    widened = sorted((set(imp["design_units"]) | set(imp["screens"])) - prev_scope - set(c["design"].get("units") or []) - set(c["design"].get("screens") or []))
    technical = (pk["status"] in ("executing", "escalated") and last is not None and last.get("revision") == old_rev
                 and not cls["substantive"] and not any(gaps.values()) and not widened)
    cjson = project / pk["contract"]["file"]
    cjson.write_text(json.dumps(c, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (project / pk["contract"]["md"]).write_text(render_contract(pk["id"], c, rev, imp, gaps), encoding="utf-8")
    pk["contract"].update(revision=rev, sha256=sha256_file(cjson), scope=c)
    log(pk, "contract_amended", revision=rev, reason=(a.reason or "").strip()[:200], technical=cls["technical"][:20], substantive=cls["substantive"][:20])
    if technical:
        rec = {"revision": rev, "contract_sha256": pk["contract"]["sha256"], "impact_digest": imp["digest"], "base": base_digest(project, pk),
               "statement": None, "kind": "technical_carry", "carried_from": {"revision": old_rev, "digest": last["digest"]},
               "changes": cls["technical"], "impact_scope": sorted(prev_scope),
               "user_scope": last.get("user_scope") or user_scope_of(old_c), "at": now()}
        rec["digest"] = digest({k: v for k, v in rec.items() if k not in ("statement", "at")})
        pk["contract_approvals"].append(rec)
        replace_impact(pk, imp)
        pk.update(gaps=gaps, status="executing")
        log(pk, "contract_approval_carried", revision=rev, digest=rec["digest"][:12], changes=cls["technical"][:20])
        save(project, st)
        emit({"ok": True, "id": pk["id"], "status": "executing", "revision": rev, "approval_carried": True, "technical_changes": cls["technical"],
              "scale": scale_assessment(project, c, imp), "execution_plan": execution_plan(project, c, imp),
              "gaps": gaps, "next": "기술적 개정(승인된 의도·위험·검증 기준 불변)이라 이전 계약 승인을 승계했습니다. 사용자 재승인 없이 계속 진행합니다."})
    replace_impact(pk, imp)
    pk.update(gaps=gaps, status="awaiting_contract_approval")  # 실질적으로 바뀐 계약은 이전 승인을 재사용하지 않음
    save(project, st)
    emit({"ok": True, "id": pk["id"], "status": pk["status"], "revision": rev, "gaps": gaps, "approvable": not any(gaps.values()),
          "substantive_changes": cls["substantive"], "technical_changes": cls["technical"], "impact_widened": widened,
          "risk_warnings": risk_gaps(project, c), "fill_hint": gap_fill_hint(gaps, risk_gaps(project, c)), "approval_carried": False,
          **({"design_path": dpa} if (dpa := design_path_assessment(project, c, imp)) else {}),
          "scale": scale_assessment(project, c, imp), "execution_plan": execution_plan(project, c, imp),
          "next": ("공백을 fill_hint대로 보완해 다시 amend-contract" if any(gaps.values()) else
                   "실질적 계약 변경입니다. 개정된 계약(substantive_changes)을 사용자에게 보여 주고 새 승인 문장을 받아 approve-contract(이전 승인 재사용 불가)"
                   if (cls["substantive"] or widened or last is None or last.get("revision") != old_rev) else
                   "개정된 계약을 사용자에게 보여 주고 새 승인 문장을 받아 approve-contract")})


def user_scope_of(c: dict) -> dict:
    """사용자가 문장으로 승인한 계약의 실행 권한 범위(기술적 개정 승계로 넓어지지 않게 고정)."""
    b = c.get("build") or {}
    return {"rework": sorted(b.get("rework") or []), "regression": sorted(b.get("regression") or [])}


def base_digest(project: Path, pk: dict) -> dict:
    ps = planning_state(project)
    return {"planning_approved": ps["approved"].get("hashes"), "design": design_digest(project), "plan": (plan_approved(project) or {}).get("hashes")}


def cmd_approve_contract(project: Path, a) -> None:
    note = (a.note or "").strip()
    if not note:
        raise Blocked("approval_statement_required", "1차 변경 계약 승인은 사용자의 승인 문장 원문(--note)이 필요합니다.")
    st = require_enabled(project)
    pk = get_pkg(st, a.id)
    if pk["status"] != "awaiting_contract_approval":
        raise Blocked("invalid_transition", f"{pk['id']} 상태가 {pk['status']}입니다.")
    if any(pk["gaps"].values()):
        raise Blocked("contract_gaps", "계약이 덮지 못한 영향이 있어 승인할 수 없습니다.", gaps=pk["gaps"])
    cfile = project / pk["contract"]["file"]
    if not cfile.is_file() or sha256_file(cfile) != pk["contract"]["sha256"]:
        raise Blocked("contract_modified", "계약 파일이 등록 이후 바뀌었습니다. amend-contract로 다시 등록합니다.")
    if any(norm_text(note) == norm_text(x["statement"]) for x in pk["contract_approvals"]):
        raise Blocked("approval_reused", "이전 계약 승인 문장을 재사용할 수 없습니다(계약이 바뀌면 새로 승인).")
    bd = base_digest(project, pk)
    rec = {"revision": pk["contract"]["revision"], "contract_sha256": pk["contract"]["sha256"], "impact_digest": pk["impact"]["digest"],
           "base": bd, "statement": note, "kind": "user",
           # 승인 시점 영향 범위: 이후 영향이 넓어져도 새로 잡힌 단위는 승인 없이 바꿀 수 없음(검토만)
           "impact_scope": sorted(set(pk["impact"]["design_units"]) | set(pk["impact"]["screens"])),
           "user_scope": user_scope_of(pk["contract"]["scope"]), "at": now()}
    rec["digest"] = digest({k: v for k, v in rec.items() if k not in ("statement", "at")})
    pk["contract_approvals"].append(rec)
    pk["status"] = "executing"
    log(pk, "contract_approved", revision=rec["revision"], digest=rec["digest"][:12])
    save(project, st)
    emit({"ok": True, "id": pk["id"], "status": "executing", "approval": {k: rec[k] for k in ("revision", "digest", "at")},
          "next": ("기획 개정 → snapshot-planning → (디자인 영향 시) product_design.py change open --package → … → snapshot-plan → 구현·검증 → regression → submit-final"
                   + (" | Direct: 디자인 변경은 필요한 문서만(design-preview 수정·빌드·실측 없음), 제품 코드는 재작업 배치로 바로 구현, "
                      "verify --available browser로 제품 화면을 실측합니다" if design_path_of(pk["contract"]["scope"]) == "direct" else ""))})


def norm_text(s: str) -> str:
    return re.sub(r"\s+", " ", (s or "").strip())


def require_executing(project: Path, st: dict, pid: str) -> dict:
    pk = get_pkg(st, pid)
    if pk["status"] != "executing":
        raise Blocked("not_executing", f"{pk['id']} 상태가 {pk['status']}입니다(executing에서만).")
    from pd_core import package_contract_valid
    if not package_contract_valid(project, dict(pk, id=pk["id"])):
        raise Blocked("contract_modified", "계약 파일이 승인 이후 바뀌었거나 현재 계약 revision의 승인이 없습니다.")
    return pk


def escalate(project: Path, st: dict, pk: dict, kind: str, items) -> None:
    pk["status"] = "escalated"
    pk["escalations"].append({"at": now(), "kind": kind, "items": items})
    log(pk, "escalated", kind=kind)
    save(project, st)
    raise Blocked("contract_scope_exceeded", f"승인된 변경 계약 범위를 벗어났습니다({kind}). 실행을 멈췄습니다. 계약을 개정해 사용자 승인을 다시 받거나 되돌립니다.",
                  items=items, next="amend-contract --contract <개정 계약> → approve-contract(새 승인)")


def cmd_snapshot_planning(project: Path, a) -> None:
    st = require_enabled(project)
    pk = require_executing(project, st, a.id)
    ps = planning_state(project)
    base = pk["base"]["planning"]
    cur = G.file_hashes(project, PLANNING_FILES)
    if base["mode"] == "adopt":
        sub = (ps.get("submitted") or {}).get("hashes") or {}
        if ps["status"] != "awaiting_approval" or sub != cur:
            raise Blocked("planning_not_submitted", "받아들인 제출본(awaiting_approval)과 현재 기획 문서가 다릅니다.")
        rev = ps["revision"]
    else:
        if ps["status"] != "approved":
            raise Blocked("planning_state", f"planning 상태가 {ps['status']}입니다(패키지 모드에서는 승인 상태 그대로 두고 문서만 개정).")
        if cur == base["approved_hashes"]:
            raise Blocked("planning_unchanged", "기획 문서가 승인본과 같습니다(기획 변경이 없는 패키지는 이 단계를 건너뜁니다).")
        rev = int(base["revision"]) + 1
        bad = [f for f in PLANNING_FILES if G.frontmatter_revision(project / f) != str(rev)]
        if bad:
            raise Blocked("frontmatter_mismatch", f"기획 4개 문서의 front matter revision을 {rev}로 맞춥니다(단계 revision 공유).", files=bad)
    pdiff = current_planning_diff(project, base["approved_hashes"])
    c = pk["contract"]["scope"]
    imp = contract_impact(project, c, pdiff)
    gaps = coverage(c, imp, pdiff, project)
    # 실질적 계약 변경(계약에 없는 요구사항 ID·위험)만 멈춥니다. 영향 분석이 넓어진 것(디자인 단위·코드 언급·배치)은
    # 요구사항 변경이 아니므로 검토·회귀 범위로 기록하고 계속합니다. 새로 잡힌 단위는 승인 범위가 아니므로 바꿀 수 없고(바꾸면 멈춤)
    # 최종 묶음 전에 review 근거가 필요합니다(P1·P3).
    if gaps.get("planning_ids"):
        escalate(project, st, pk, "planning_or_impact", {k: v for k, v in gaps.items() if v})
    expanded = {k: gaps[k] for k in ("design_units", "code_files") if gaps.get(k)}
    if expanded:
        pk["impact_expanded"] = {"at": now(), **expanded}
        log(pk, "impact_expanded", **{k: v[:50] for k, v in expanded.items()})
    pk["planning"]["proposal"] = {"revision": rev, "hashes": cur, "mode": base["mode"], "at": now()}
    pk["planning_diff"] = pdiff
    replace_impact(pk, imp)
    log(pk, "planning_snapshot", revision=rev)
    save(project, st)
    emit({"ok": True, "id": pk["id"], "planning_proposal": pk["planning"]["proposal"], "diff": pdiff,
          "impact": {k: imp[k] for k in ("screens", "stages_affected", "stages_inherited", "batches", "dangling_refs")},
          "regression_scope": engine_regression(c, imp), "impact_expanded_review_only": expanded,
          "next": "디자인 영향이 있으면 product_design.py change open --package " + pk["id"]})


def cmd_snapshot_plan(project: Path, a) -> None:
    st = require_enabled(project)
    pk = require_executing(project, st, a.id)
    code, out = run(PB, "plan-validate", "--project", project)
    if code != 0:
        raise Blocked("plan_invalid", "개정한 구현 계획이 plan-validate를 통과하지 못했습니다.", errors=out.get("errors"))
    old = git_bytes(project, pk["base"]["commit"], PLAN_FILES[0])
    pre = project / pk["base"]["backup_dir"] / PLAN_FILES[0]
    if PLAN_FILES[0] in pk["base"]["dirty"] and pre.is_file():
        old = pre.read_bytes()
    oldp = json.loads(old.decode()) if old else {"batches": []}
    newp = json.loads((project / PLAN_FILES[0]).read_text(encoding="utf-8"))
    ob = {b["id"]: b for b in oldp.get("batches") or []}
    nb = {b["id"]: b for b in newp.get("batches") or []}
    changed = sorted(k for k in set(ob) | set(nb) if ob.get(k) != nb.get(k))
    ev = [x for x in execution_violations(project, pk) if x.startswith(("new_batches", "build_plan"))]
    if ev:  # Light(또는 생략 선언)인데 새 배치·계획 개정 → 실행 계획 재평가(규모 상향은 기술적 개정)
        raise_scale_exceeded(ev)
    # 계획 배치 정의 변경은 사용자가 문장으로 승인한 계약 범위(재작업·회귀)에서만(기술적 개정 승계로 늘어난 회귀 배치는 계획 변경 권한이 아님)
    us = ((pk.get("contract_approvals") or [{}])[-1].get("user_scope")) or user_scope_of(pk["contract"]["scope"])
    allowed = (set(pk["contract"]["scope"]["build"].get("rework") or []) & set(us.get("rework") or [])) | \
              (set(pk["contract"]["scope"]["build"].get("regression") or []) & set(us.get("regression") or []))
    out_of = [k for k in changed if k not in allowed]
    if out_of:
        escalate(project, st, pk, "plan_batches", out_of)
    pk["build"]["plan_proposal"] = {"hashes": G.file_hashes(project, PLAN_FILES), "changed_batches": changed, "at": now()}
    log(pk, "plan_snapshot", changed=changed)
    save(project, st)
    emit({"ok": True, "id": pk["id"], "plan_proposal": pk["build"]["plan_proposal"]})


def cmd_review(project: Path, a) -> None:
    st = require_enabled(project)
    pk = require_executing(project, st, a.id)
    if not (a.reason or "").strip():
        raise Blocked("reason_required", "바꾸지 않은 근거(--reason)가 필요합니다(최종 승인 때 사용자에게 보여 줌).")
    known = set(pk["impact"]["design_units"]) | set(pk["impact"]["screens"]) | set(pk["impact"]["preview_files"]) | set(pk["impact"]["batches"]) \
        | set((pk["contract"]["scope"].get("build") or {}).get("regression") or []) | set(pk["impact"].get("code_mentions") or {})
    units = [u.strip() for u in re.split(r"[,\s]+", a.unit or "") if u.strip()]  # 같은 근거의 여러 단위를 한 번에(쉼표 구분)
    bad = [u for u in units if u not in known]
    if not units or bad:
        raise Blocked("unknown_unit", f"{', '.join(bad) or '(없음)'}은 이 패키지의 영향 단위가 아닙니다.", known=sorted(known))
    ts = now()
    pk["design"]["reviewed_unchanged"] = [x for x in pk["design"]["reviewed_unchanged"] if x["unit"] not in units] + [
        {"unit": u, "reason": a.reason.strip(), "at": ts} for u in units]
    save(project, st)
    emit({"ok": True, "id": pk["id"], "reviewed_unchanged": pk["design"]["reviewed_unchanged"]})



def vd_blocks(text: str) -> dict[str, str]:
    """Design Direction의 VD 블록: '### VD-###' 헤딩부터 다음 같은 수준 이상 헤딩(#~###) 전까지의 내용."""
    out: dict[str, list[str]] = {}
    cur = None
    for line in text.splitlines():
        m = re.match(r"^(#{1,3}) ", line)
        if m:
            v = re.match(r"^### (VD-\d{3})\b", line)
            cur = v.group(1) if v else None
            if cur:
                out.setdefault(cur, [])
        if cur:
            out[cur].append(line)
    return {k: "\n".join(v) for k, v in out.items()}


def vd_changed(old: str, new: str) -> set[str]:
    """내용이 바뀌었거나 새로 생기거나 사라진 VD 블록 ID."""
    ob, nb = vd_blocks(old), vd_blocks(new)
    return {k for k in set(ob) | set(nb) if ob.get(k) != nb.get(k)}

def scope_violations(project: Path, pk: dict) -> dict:
    c = pk["contract"]["scope"]
    ch = changed_since_open(project, pk)
    allowed = list(ALWAYS_ALLOWED) + list(PLANNING_FILES) + list(PLAN_FILES) + list(c.get("files") or []) + list(c["design"].get("files") or [])
    allowed += [p for t in c["tests"].get("remove") or [] for p in t.get("paths") or []]
    allowed += [p for t in (c["tests"].get("modify") or []) + (c["tests"].get("add") or []) if isinstance(t, dict) for p in t.get("paths") or []]
    if pk["impact"]["stages_affected"] or c["design"].get("units") or c["design"].get("screens"):
        # direct 경로는 프리뷰를 고치지 않습니다(고치면 계약 밖 → 경로 재평가)
        allowed += ["docs/design/*", "design-profile/**"] + ([] if design_path_of(c) == "direct" else ["design-preview/**"])
    out = sorted(f for f in ch if not match(f, allowed))
    risky = sorted(f for f in ch if match(f, RISKY_PATTERNS) and not match(f, c["db_api"].get("migrations") or []))
    return {"out_of_scope": out, "risky": risky, "changed": sorted(ch)}


def cmd_check(project: Path, a) -> None:
    st = require_enabled(project)
    pk = require_executing(project, st, a.id)
    v = scope_violations(project, pk)
    if v["out_of_scope"] or v["risky"]:
        escalate(project, st, pk, "files", {"out_of_scope": v["out_of_scope"], "risky_not_allowed": v["risky"]})
    ev = execution_violations(project, pk)
    if ev:  # 실행 계획 재평가 필요: 패키지를 멈춤 상태로 바꾸지 않음(작업량 증가는 사용자 개입 사유가 아님 — 계약 개정으로 승계)
        raise_scale_exceeded(ev)
    emit({"ok": True, "id": pk["id"], "changed": v["changed"], "preexisting_uncommitted": sorted(pk["base"]["dirty"])})


def build_state(project: Path) -> dict:
    p = project / ".ai-workflow/build.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.is_file() else {}


def _reusable(x: dict, pid: str, avail: set[str]) -> bool:
    """이 패키지 기준으로 이미 검증됐고(check가 무효화하지 않은) 지금도 유효한 배치 검증은 다시 실행하지 않습니다.
    브라우저 검증이 미뤄진(browser_pending) 배치는 이번에 브라우저 환경이 있으면 다시 실행합니다(유예 검증을 통과로 보지 않음)."""
    v = x.get("verification") or {}
    if x["status"] not in ("verified", "approved") or v.get("package") != pid:
        return False
    if v.get("browser_pending") and "browser" in avail:
        return False
    return True


def cmd_regression(project: Path, a) -> None:
    """영향 범위 통합 회귀. 기본은 증분: 유효한 패키지 기준 검증은 재사용하고, 바뀐(stale)·미검증 배치만 실행합니다.
    실행 중 다른 배치가 회귀(테스트 실패)로 무효가 되면 그 배치도 이어서 실행합니다. --force면 모든 배치를 다시 실행합니다.
    같은 회귀 실행 안에서 runtime.toml [share] 단계는 코드·설정·환경이 같으면 한 번만 실행해 배치에 공유합니다(배치별 AC·E3 판정은 따로)."""
    import time as _t
    st = require_enabled(project)
    pk = require_executing(project, st, a.id)
    avail = {x.strip() for x in (getattr(a, "available", "") or "").split(",") if x.strip()}
    run(PB, "check", "--project", project)  # 검증 이후 바뀐 배치를 stale로(Build 소유 파일만 씀)
    rid = f"{pk['id']}-{datetime.now(timezone.utc).strftime('%Y%m%d%H%M%S')}-{uuid.uuid4().hex[:4]}"
    extra = (["--available", a.available] if getattr(a, "available", "") else []) + ["--share", rid]
    res, t0, rounds = {}, _t.time(), 0
    while rounds < 5:
        rounds += 1
        b = build_state(project)
        # 한 회귀 실행에서 배치는 한 번만 실행합니다. 예외: 통과했는데 뒤에 실행한 다른 배치의 회귀(테스트 실패)로 무효(stale)가 된 배치만 다시
        # (실패한 배치를 같은 회귀에서 반복 실행해 재시도 한도를 소모하지 않음)
        todo = [bid for bid, x in sorted((b.get("batches") or {}).items())
                if (x.get("run") or {}).get("submitted") and x["status"] not in ("in_progress", "paused", "failed")
                and (bid not in res and (getattr(a, "force", False) or not _reusable(x, pk["id"], avail))
                     or bid in res and res[bid]["status"] in ("verified", "approved") and x["status"] == "stale")]
        if not todo:
            break
        for i, bid in enumerate(todo, 1):
            print(f"[regression {pk['id']}] {i}/{len(todo)} {bid} 실행 중 · 경과 {round(_t.time() - t0)}초", file=sys.stderr, flush=True)
            code, out = run(PB, "verify", "--project", project, "--batch", bid, *extra)
            x = build_state(project)["batches"][bid]
            res[bid] = {"code": code, "status": x["status"], "run_id": ((x.get("verification")) or {}).get("run_id"), "error": out.get("error"),
                        "executed": True, **({"shared_steps": out["shared_steps"]} if out.get("shared_steps") else {}),
                        **({"env_failed": out.get("steps")} if out.get("error") == "environment_failed" else {})}
    b = build_state(project)
    for bid, x in sorted((b.get("batches") or {}).items()):  # 재사용한(다시 실행하지 않은) 유효 검증
        if bid not in res and (x.get("run") or {}).get("submitted") and x["status"] not in ("in_progress", "paused", "failed"):
            res[bid] = {"code": 0, "status": x["status"], "run_id": ((x.get("verification")) or {}).get("run_id"), "reused": True}
    env = {k: v["env_failed"] for k, v in res.items() if v.get("env_failed")}
    ok = all(v["status"] in ("verified", "approved") and v["code"] == 0 for v in res.values()) and not env
    pk["regression"] = {"at": now(), "ok": ok, "results": res, "artifacts": digest(changed_since_open(project, pk)),
                        "executed": sorted(k for k, v in res.items() if v.get("executed")), "reused": sorted(k for k, v in res.items() if v.get("reused")),
                        "seconds": round(_t.time() - t0, 1)}
    log(pk, "regression", ok=ok)
    save(project, st)
    emit({"ok": ok, "id": pk["id"], "results": res, "executed": pk["regression"]["executed"], "reused": pk["regression"]["reused"],
          "seconds": pk["regression"]["seconds"],
          **({"error": "environment_failed", "environment": env,
              "message": "검증 실행 환경 실패(제품 실패 아님). 기존 검증·승인은 그대로입니다. 환경을 복구한 뒤 regression을 다시 실행합니다."} if env else {})},
         0 if ok else 2)


def design_package_cr(project: Path, pid: str) -> dict | None:
    p = project / ".ai-workflow/design.json"
    if not p.is_file():
        return None
    d = json.loads(p.read_text(encoding="utf-8"))
    crs = [c for c in ((d.get("changes") or {}).get("items") or {}).values() if c.get("package") == pid and c["status"] not in ("cancelled",)]
    return crs[-1] if crs else None


def design_cr_diff_digest(project: Path, cr: dict) -> str | None:
    """패키지 디자인 변경의 현재 차이 digest(읽기 전용, /product-design 판정 함수 재사용). 계산할 수 없으면 None."""
    try:
        import pd_change as CH  # noqa: PLC0415
        dst = json.loads((project / ".ai-workflow/design.json").read_text(encoding="utf-8"))
        return CH.cr_diff(project, dst, cr)["digest"]
    except Exception:  # noqa: BLE001
        return None


def design_evidence_problems(project: Path, cr: dict) -> list[str]:
    """패키지 디자인 변경의 화면 검증 증거 무결성(/product-design evidence_integrity 재사용, 읽기 전용): 기록된 report·spec 해시 = 지금 파일."""
    try:
        import pd_screens as SCR  # noqa: PLC0415
        dst = json.loads((project / ".ai-workflow/design.json").read_text(encoding="utf-8"))
        ig = SCR.evidence_integrity(project, dst, [cr["id"]])
    except Exception as e:  # noqa: BLE001
        return [f"[evidence_integrity] {cr['id']}: 화면 검증 증거를 확인하지 못했습니다({type(e).__name__}: {e})"[:300]]
    return [f"[evidence_integrity] {v} — 증거를 복원하거나 change verify → change submit을 다시 합니다" for v in ig["violations"]]


def product_screen_verification(project: Path, pk: dict, targets: list[str], b: dict) -> tuple[dict, list[str]]:
    """Direct 경로의 제품 화면 실측(기존 Build UI 검증·브라우저 증거 재사용, 읽기 전용).
    화면(SCR-001)·상태(SCR-001-ST2)마다: 이 패키지 기준으로 검증된(verification.package) 배치의 UI 검증 기록에서
    브라우저 단계가 통과(passed — 미실행·미설정·browser_pending은 실패)했고, 그 화면(상태)에 브라우저 결과로 통과한 상태 증거(E2)가 있어야 합니다.
    뷰포트·접근성·콘솔 오류·핵심 상호작용·토큰·공통 컴포넌트 판정은 /product-build verify가 이미 차단 조건으로 적용합니다(여기서 약화하지 않음)."""
    out, problems = {}, []
    for t in targets:
        sid = screen_of(t)
        why = []
        for bid, x in sorted((b.get("batches") or {}).items()):
            ver = x.get("verification") or {}
            ui = ver.get("ui") or {}
            states = {k: r for k, r in (ui.get("states") or {}).items() if r.get("screen") == sid and (k == t or t == sid)}
            if not states:
                continue
            if ver.get("package") != pk["id"] or x.get("status") not in ("verified", "approved"):
                why.append(f"{bid}: 이 패키지 기준 검증 아님(상태 {x.get('status')}, 기준 {ver.get('package')})")
                continue
            bstat = (ui.get("browser") or {}).get("status")
            if bstat != "passed":
                why.append(f"{bid}: 브라우저 검증 {bstat or '없음'}(제품 화면을 실제로 실측하지 않음)")
                continue
            ok_states = sorted(k for k, r in states.items() if r.get("status") == "verified"
                               and any(e.get("source") == "browser" and e.get("status") == "passed" for e in r.get("evidence") or []))
            if not ok_states or (t != sid and t not in ok_states):
                why.append(f"{bid}: {t}의 브라우저 실측 통과 상태가 없습니다")
                continue
            results = [r for r in ((ui.get("browser") or {}).get("results") or []) if r.get("screen") == sid and not r.get("blocking")]
            out[t] = {"source": "product", "package": pk["id"], "batch": bid, "run_id": ver.get("run_id"), "states": ok_states,
                      "viewports": sorted({r.get("viewport") for r in results if r.get("viewport")}), "ui_evidence": ui.get("evidence_digest")}
            break
        if t not in out:
            problems.append(f"[direct_product_unverified] {t}: 제품 화면 실측(이 패키지 기준 verify의 브라우저 E2)이 없습니다"
                            + (f" — {'; '.join(why[:4])}" if why else " — 이 화면을 구현한 배치의 UI 검증 기록이 없습니다(재작업 배치 verify --available browser)"))
    return out, problems


def final_bundle(project: Path, pk: dict) -> dict:
    """최종 통합 승인 묶음. 산출물·검증 결과 digest에 결합합니다. 조건이 안 되면 Blocked."""
    problems = []
    c = pk["contract"]["scope"]
    prop = (pk.get("planning") or {}).get("proposal")
    cur_planning = G.file_hashes(project, PLANNING_FILES)
    if prop and cur_planning != prop["hashes"]:
        problems.append("기획 문서가 snapshot-planning 이후 바뀌었습니다(다시 snapshot-planning)")
    if not prop and cur_planning != pk["base"]["planning"]["approved_hashes"] and pk["base"]["planning"]["mode"] != "adopt":
        problems.append("기획 문서가 바뀌었는데 패키지 제안으로 기록되지 않았습니다(snapshot-planning)")
    if pk["base"]["planning"]["mode"] == "adopt" and not prop:
        problems.append("받아들인 기획 제출본을 snapshot-planning으로 기록하지 않았습니다")
    v = scope_violations(project, pk)
    if v["out_of_scope"] or v["risky"]:
        problems.append(f"범위 밖 변경: {v['out_of_scope'] + v['risky']}")
    imp = pk["impact"]
    cr = design_package_cr(project, pk["id"])
    contract_review = review_scope(c)
    reviewed = {x["unit"] for x in pk["design"]["reviewed_unchanged"]} | contract_review  # 계약 검토 범위는 승인된 '바꾸지 않음'
    design = {"cr": None}
    changed_units: set[str] = set()
    if cr:
        # finalize가 멈춰 resume --reopen으로 돌아온 패키지: 디자인 finalize가 이미 끝나 CR이 approved면 그대로 인정(같은 CR, 재공식화 없음)
        design_finalized = (bool(pk.get("final_history")) and bool(((pk.get("finalize") or {}).get("design") or {}).get("done"))
                            and cr["status"] == "approved")
        if cr["status"] != "awaiting_confirmation" and not design_finalized:
            problems.append(f"디자인 변경({cr['id']})이 검증·제출(submit) 상태가 아닙니다(현재 {cr['status']})")
        elif not design_finalized:
            cur_d = design_cr_diff_digest(project, cr)
            if cur_d is not None and cur_d != (cr.get("submitted") or {}).get("diff_digest"):
                # 제출 뒤 디자인 파일이 바뀌면(예: 프리뷰 파일 이동) finalize가 changed_since_submit으로 멈춤 → 최종 승인 전에 미리 막음
                problems.append(f"디자인 변경({cr['id']})을 제출한 뒤 디자인 파일이 바뀌었습니다. change verify → change submit을 다시 합니다")
        if not design_finalized:
            problems += design_evidence_problems(project, cr)
        design = {"cr": cr["id"], "cr_uid": cr["uid"], "submitted_digest": (cr.get("submitted") or {}).get("digest"),
                  "verification_digest": digest(cr.get("verification")) if cr.get("verification") else None,
                  "screen_verification": ((cr.get("verification") or {}).get("screen_verification") or {}).get("status")}
        for rel, (o, n) in ((cr.get("submitted") or {}).get("file_transitions") or {}).items():
            changed_units.add(rel)
            if rel.startswith("docs/design/"):
                old = git_bytes(project, pk["base"]["commit"], rel)
                pre = project / pk["base"]["backup_dir"] / rel
                if rel in pk["base"]["dirty"] and pre.is_file():
                    old = pre.read_bytes()
                from pd_impact import changed_ids
                from pd_core import strip_fences as _sf
                changed_units |= set(changed_ids(_sf(old.decode("utf-8", "replace")) if old else "", _sf((project / rel).read_text(encoding="utf-8"))))
                # (CP-003) 디자인 ID 규칙(SCR·CMP·UXD)은 VD를 세지 않으므로, VD 블록(### VD-###) 내용 변경·추가·삭제를 따로 셈
                changed_units |= vd_changed(_sf(old.decode("utf-8", "replace")) if old else "", _sf((project / rel).read_text(encoding="utf-8")))
    elif imp["stages_affected"] and any(u not in reviewed for u in set(imp["design_units"]) | set(imp["screens"])):
        # 영향 단위가 모두 '바꾸지 않음'(계약 검토 범위 또는 review 근거)이면 빈 디자인 변경을 열 필요가 없습니다(디자인 기준은 finalize가 새 기획으로 rebase)
        problems.append(f"디자인 영향({', '.join(imp['stages_affected'])})이 있는데 패키지 디자인 변경이 없습니다(product_design.py change open --package)")
    # 영향 단위는 바뀌었거나, 바꾸지 않은 근거가 기록돼야 함(직접 참조 없음 ≠ 영향 없음)
    unresolved = []
    for u in sorted(set(imp["design_units"]) | set(imp["screens"])):
        if u in reviewed or u in changed_units or any(x.startswith(u) for x in changed_units):
            continue
        unresolved.append(u)
    for f in imp["preview_files"]:
        if f not in changed_units and f not in reviewed and "design-preview/" not in changed_units:
            pass
    if unresolved:
        problems.append(f"영향 단위가 바뀌지도, 바꾸지 않은 근거(review)도 없습니다: {unresolved}")
    dangling = G.impact(project, {"known": True, "added": [], "modified": [], "removed": imp["removed"]})["dangling_refs"]
    if dangling:
        problems.append(f"폐기된 ID의 유효 참조가 남아 있습니다(이력 표기로 바꾸거나 지움): {[(d['file'], d['line'], d['ids']) for d in dangling][:8]}")
    b = build_state(project)
    batches = {}
    contract_batches = set(c["build"].get("rework") or []) | set(c["build"].get("regression") or [])
    # 회귀 검증 범위(P1): 계약 배치 + 엔진 영향 배치 + 이 패키지 기준으로 다시 검증된 배치(공용 파일 변경 등으로 재검증한 배치).
    # 계약 밖 배치는 재작업 권한이 없고(batch-start 차단) 검증만 했으므로, 최종 승인은 기존 승인을 승계할 때만 기록됩니다(package-finalize).
    engine_batches = set(engine_regression(c, imp)) | {k for k, x in (b.get("batches") or {}).items()
                                                       if ((x.get("verification") or {}).get("package") == pk["id"]) and k not in contract_batches}
    for bid in sorted(contract_batches | engine_batches):
        x = (b.get("batches") or {}).get(bid)
        scope = "rework" if bid in set(c["build"].get("rework") or []) else "regression" if bid in contract_batches else "regression_engine"
        if not x:
            if scope != "regression_engine":
                problems.append(f"계약의 배치 {bid}가 구현 상태에 없습니다")
            continue
        ver = x.get("verification") or {}
        # 한 번도 구현하지 않은(planned, 제출 기록 없음) 배치는 검증할 코드가 없음: 바꾸지 않은 근거(review)가 있을 때만 '미구현'으로 기록.
        # regression도 제출되지 않은 배치는 건너뜀(같은 기준). 근거가 없으면 기존처럼 막음. 엔진 회귀 범위의 미구현 배치는 검증 대상이 없어 그대로 표시
        if x["status"] == "planned" and not (x.get("run") or {}).get("submitted") and bid not in set(c["build"].get("rework") or []):
            if bid in reviewed or scope == "regression_engine":
                batches[bid] = {"status": "planned", "not_implemented": True, "scope": scope,
                                "review": reviewed[bid] if isinstance(reviewed, dict) else (bid in reviewed or "엔진 회귀 범위 — 구현 없음")}
                continue
            problems.append(f"{bid}는 구현되지 않은 배치입니다. 바꾸지 않는 근거를 review --unit {bid}로 남기거나 계약에서 뺍니다")
            continue
        if x["status"] not in ("verified", "approved") or ver.get("package") != pk["id"]:
            problems.append(f"{bid}가 패키지 기준으로 검증되지 않았습니다(상태 {x['status']}, 기준 {ver.get('package')})"
                            + (" — 영향 배치 회귀 검증(regression)이 필요합니다" if scope == "regression_engine" else ""))
        # 계약 배치(재작업·회귀)의 필수 브라우저 검증이 유예(browser_pending)면 디자인 경로와 관계없이 통과가 아님(검증 단계 optional은 유예가 생기지 않음).
        # 계약 밖 엔진 회귀 배치는 막지 않고 묶음에 유예로 표시합니다.
        if ver.get("browser_pending") and scope in ("rework", "regression"):
            problems.append(f"[browser_pending] {bid}: 계약 배치의 필수 브라우저 검증이 실행되지 않았습니다(유예는 통과 아님) — "
                            f"regression --available browser 또는 verify --batch {bid} --available browser")
        batches[bid] = {"status": x["status"], "run_id": ver.get("run_id"), "digest": ver.get("digest"), "package": ver.get("package"),
                        "ui_evidence": (ver.get("ui") or {}).get("evidence_digest"), "scope": scope,
                        **({"browser_pending": True} if ver.get("browser_pending") else {})}
    reg = pk.get("regression") or {}
    if not reg.get("ok"):
        problems.append("전체 회귀(regression)가 통과한 기록이 없습니다")
    elif reg.get("artifacts") != digest(changed_since_open(project, pk)):
        problems.append("회귀 이후 파일이 바뀌었습니다(regression 다시 실행)")
    plan_prop = (pk.get("build") or {}).get("plan_proposal")
    if plan_prop and G.file_hashes(project, PLAN_FILES) != plan_prop["hashes"]:
        # finalize의 build 단계가 이 패키지 최종 승인으로 계획을 이미 공식 승인하며 사람용 문서(00-implementation-plan.md)만 다시 만든 경우
        # (멈춘 finalize를 resume --reopen으로 되돌린 뒤 재제출): 계획 JSON·프로필이 제안과 같으면 바뀐 것으로 보지 않습니다
        now_h = G.file_hashes(project, PLAN_FILES)
        bpath = project / ".ai-workflow/build.json"
        bappr = ((json.loads(bpath.read_text(encoding="utf-8")) if bpath.is_file() else {}).get("plan") or {}).get("approved") or {}
        regen_only = (bool(pk.get("final_history")) and str(bappr.get("statement") or "").startswith(f"[{pk['id']} 최종 통합 승인")
                      and all(now_h.get(f) == plan_prop["hashes"].get(f) for f in PLAN_FILES if f != "docs/build/00-implementation-plan.md"))
        if not regen_only:
            problems.append("구현 계획이 snapshot-plan 이후 바뀌었습니다")
    execution = None
    if contract_scale(c):  # 작업 규모를 적은 계약만(적지 않은 기존 계약의 묶음 형식은 그대로)
        problems += [f"[execution] {g}" for g in execution_gaps(project, c, imp)]
        problems += [f"[scale_exceeded] {x}" for x in execution_violations(project, pk)]
        plan_now = execution_plan(project, c, imp)
        act = execution_actuals(project, pk)
        execution = {"scale": plan_now["scale"], "required": [x["item"] for x in plan_now["required"]],
                     "skipped": {x["item"]: x["reason"] for x in plan_now["skipped"]}, "reuse": plan_now["reuse"],
                     "performed": {k: len(v) for k, v in act.items() if v}}
    if contract_design_path(c):  # 디자인 실행 경로를 적은 계약만(적지 않은 기존 계약의 묶음 형식은 그대로)
        path = design_path_of(c)
        design["path"] = path
        targets = sorted({str(x) for x in c["design"].get("screens") or []})
        problems += design_path_gaps(project, c, imp)
        if path == "direct":
            if targets and not cr:
                problems.append("[direct_basis_unrecorded] Direct 화면의 시각 기준 전환을 기록할 패키지 디자인 변경이 없습니다"
                                "(product_design.py change open --package → verify → submit, 문서 변경이 없어도 됨)")
            if cr and (cr.get("verification") or {}).get("preview_touched"):
                problems.append("[design_path_exceeded] Direct 패키지 디자인 변경이 design-preview를 고쳤습니다")
            vb, probs = product_screen_verification(project, pk, targets, b)
            problems += probs
            design["visual_basis"] = vb
        else:
            rs = sorted({str(x) for x in c["design"].get("preview_resync") or []})
            if rs:
                ver = (cr or {}).get("verification") or {}
                if not cr or not ver.get("preview_touched") or ver.get("result") != "pass":
                    problems.append(f"[preview_resync_unverified] 프리뷰 재동기화 화면 {rs}: 프리뷰를 고치고 영향 화면을 실측한 패키지 디자인 변경이 없습니다")
                design["visual_basis"] = {t: {"source": "preview", "package": pk["id"], "resynced": True} for t in rs}
    if problems:
        raise Blocked("final_not_ready", "최종 통합 승인 조건을 충족하지 않았습니다.", problems=problems)
    artifacts = {rel: n for rel, (o, n) in changed_since_open(project, pk).items()}
    before = {rel: o for rel, (o, n) in changed_since_open(project, pk).items()}
    return {"package": pk["id"], "uid": pk["uid"], "contract": {"revision": pk["contract"]["revision"], "sha256": pk["contract"]["sha256"],
                                                                "approval_digest": pk["contract_approvals"][-1]["digest"]},
            "planning": prop, "design": design, "reviewed_unchanged": sorted(reviewed), "plan": plan_prop, "batches": batches,
            "regression": {"at": reg.get("at"), "results": {k: v["status"] for k, v in reg.get("results", {}).items()}},
            "impact_digest": imp["digest"], "stages_affected": imp["stages_affected"], "stages_inherited": imp["stages_inherited"],
            "artifacts_after": artifacts, "artifacts_before": before, "preexisting_uncommitted": sorted(pk["base"]["dirty"]),
            **({"execution": execution} if execution else {})}


def cmd_submit_final(project: Path, a) -> None:
    st = require_enabled(project)
    pk = require_executing(project, st, a.id)
    run(PB, "check", "--project", project)  # 검증 이후 변경을 stale로 반영(Build 소유 파일만 씀)
    bundle = final_bundle(project, pk)
    pk["final"] = {"bundle": bundle, "digest": digest(bundle), "submitted_at": now(), "statement": None}
    pk["status"] = "awaiting_final_approval"
    log(pk, "final_submitted", digest=pk["final"]["digest"][:12])
    save(project, st)
    emit({"ok": True, "id": pk["id"], "status": pk["status"], "digest": pk["final"]["digest"], "show_user": {
        "changed_artifacts": sorted(bundle["artifacts_after"]), "stages_affected": bundle["stages_affected"], "stages_inherited": bundle["stages_inherited"],
        "reviewed_unchanged": bundle["reviewed_unchanged"], "design": bundle["design"], "batches": bundle["batches"], "regression": bundle["regression"],
        "preexisting_uncommitted": bundle["preexisting_uncommitted"], **({"execution": bundle["execution"]} if bundle.get("execution") else {})},
          "next": "변경 전후·화면 검증·구현/회귀 결과·영향/유지 승인을 사용자에게 보여 주고 2차 승인 문장을 받아 approve-final --note"})


def cmd_approve_final(project: Path, a) -> None:
    note = (a.note or "").strip()
    if not note:
        raise Blocked("approval_statement_required", "최종 통합 승인은 사용자의 승인 문장 원문(--note)이 필요합니다.")
    st = require_enabled(project)
    pk = get_pkg(st, a.id)
    if pk["status"] != "awaiting_final_approval":
        raise Blocked("invalid_transition", f"{pk['id']} 상태가 {pk['status']}입니다.")
    if any(norm_text(note) == norm_text(x["statement"]) for x in pk["contract_approvals"]):
        raise Blocked("approval_reused", "1차 계약 승인 문장을 최종 승인으로 재사용할 수 없습니다.")
    from pd_core import package_contract_valid
    if not package_contract_valid(project, dict(pk, id=pk["id"])):
        raise Blocked("contract_modified", "계약 파일이 승인 이후 바뀌었습니다.")
    recover = (f"제출 이후 변경을 되돌린 뒤 같은 묶음으로 approve-final, 또는 resume --id {pk['id']} --reopen --reason '<사유>'로 "
               "실행 상태로 돌아가 필요한 검증(verify·regression) 후 다시 submit-final 합니다")
    try:
        fresh = final_bundle(project, dict(pk, status="executing"))
    except Blocked as e:
        raise Blocked("changed_since_final_submit", "제출 이후 조건이 바뀌었습니다.", detail=e.payload, hint=recover)
    if digest(fresh) != pk["final"]["digest"]:
        raise Blocked("changed_since_final_submit", "최종 승인 묶음을 제출한 뒤 산출물·검증 결과가 바뀌었습니다.", hint=recover)
    pk["final"].update(statement=note, at=now())
    pk["status"] = "finalizing"
    log(pk, "final_approved", digest=pk["final"]["digest"][:12])
    save(project, st)
    finalize(project, pk["id"])


def finalize(project: Path, pid: str) -> None:
    """각 Skill에 공식 기록. 모든 단계는 멱등이며 중간에 멈추면 다시 실행해 이어갑니다(finalizing 동안 공식 게이트 차단)."""
    st = require_enabled(project)
    pk = get_pkg(st, pid)
    if pk["status"] == "approved":
        emit({"ok": True, "id": pid, "status": "approved", "finalize": pk["finalize"]})
    if pk["status"] != "finalizing":
        raise Blocked("invalid_transition", f"{pid} 상태가 {pk['status']}입니다(최종 승인 후에만 finalize).")
    steps = []
    prop = (pk.get("planning") or {}).get("proposal")
    if prop and not (pk["finalize"].get("planning") or {}).get("done"):
        for _ in range(4):
            ps = planning_state(project)
            if ps["status"] == "approved" and ps["approved"].get("hashes") == prop["hashes"]:
                break
            sub_step = {"approved": "reopen", "in_progress": "submit", "awaiting_approval": "approve"}.get(ps["status"])
            if os.environ.get("PC_SIMULATE_FAIL_AT") == f"planning:{sub_step}":  # 테스트 전용: 이 하위 단계 직전에 중단된 것처럼
                save_step(project, pid, "planning", False, {"simulated_stop_before": sub_step})
                raise Blocked("finalize_failed", f"(시뮬레이션) 기획 {sub_step} 직전에 멈췄습니다. finalize를 다시 실행합니다.", step=f"planning:{sub_step}")
            if ps["status"] == "approved":
                code, out = run(PS, "reopen", "--project", project, "--stage", "planning", "--revision", ps["revision"], "--package", pid)
            elif ps["status"] == "in_progress":
                code, out = run(PS, "submit", "--project", project, "--stage", "planning", "--revision", prop["revision"], "--package", pid)
            elif ps["status"] == "awaiting_approval":
                code, out = run(PS, "approve", "--project", project, "--stage", "planning", "--revision", ps["revision"], "--package", pid)
            else:
                code, out = 2, {"error": "planning_state", "message": f"planning {ps['status']}"}
            steps.append({"planning": out.get("status") or out.get("error"), "code": code})
            if code != 0:
                save_step(project, pid, "planning", False, out)
                raise Blocked("finalize_failed", "기획 공식 기록 단계에서 멈췄습니다. 원인을 고친 뒤 finalize를 다시 실행합니다(이미 끝난 단계는 건너뜀).",
                              step="planning", detail=out)
        save_step(project, pid, "planning", True, None)
    for name, script, args in (("design", PD, ["change", "package-finalize", "--project", project, "--package", pid]),
                               ("build", PB, ["package-finalize", "--project", project, "--package", pid])):
        if (load(project)["packages"][pid]["finalize"].get(name) or {}).get("done"):
            continue
        if name == "design" and not (project / ".ai-workflow/design.json").is_file():
            save_step(project, pid, name, True, {"skipped": "design.json 없음"})
            continue
        if name == "build" and not (project / ".ai-workflow/build.json").is_file():
            save_step(project, pid, name, True, {"skipped": "build.json 없음"})
            continue
        if os.environ.get("PC_SIMULATE_FAIL_AT") == name:  # 테스트 전용 중단 주입
            save_step(project, pid, name, False, {"simulated_stop_before": name})
            raise Blocked("finalize_failed", f"(시뮬레이션) {name} 단계 직전에 멈췄습니다. finalize를 다시 실행합니다.", step=name)
        code, out = run(script, *args)
        steps.append({name: out.get("status") or out.get("error"), "code": code})
        if code != 0:
            save_step(project, pid, name, False, out)
            raise Blocked("finalize_failed", f"{name} 공식 기록 단계에서 멈췄습니다. 원인을 고친 뒤 finalize를 다시 실행합니다.", step=name, detail=out)
        save_step(project, pid, name, True, None)
    st = load(project)
    pk = st["packages"][pid]
    pk["status"] = "approved"
    pk["finalized_at"] = now()
    log(pk, "finalized")
    save(project, st)
    cleanup = cleanup_package_backups(project, st, pid)
    emit({"ok": True, "id": pid, "status": "approved", "steps": steps, "finalize": pk["finalize"], **({"artifact_cleanup": cleanup} if cleanup else {}),
          "next": "결과를 검토한 뒤 사용자가 커밋합니다(엔진은 커밋하지 않음)."})


def plan_package_backups(project: Path, st: dict, only: str | None = None, temp_days: int | None = None) -> dict:
    """끝난 패키지(approved·abandoned)의 시작 전 미커밋 작업 보관본(.ai-workflow/changes/<CP>/pre/) 정리 계획(읽기 전용).
    - 보관본과 지금 작업 트리 내용이 같은 파일(복원됐거나 바뀌지 않음): 삭제 대상(정보 손실 없음)
    - 내용이 다른 파일(패키지 이후 바뀐 사용자 작업의 원본일 수 있음): 끝난 뒤 보관 기한([retention] temp_days)이 지나면 삭제 대상
    진행 중·재개 가능 상태(finalizing·executing 등) 패키지는 대상이 아닙니다. 검사 중 예외는 호출자에게 그대로 올립니다(fail-closed)."""
    import pd_temp as TP
    import time as _t
    days = TP.retention_settings(project)["temp_days"] if temp_days is None else temp_days
    out = {"remove": [], "kept_changed": [], "dirs": []}
    for pid, pk in sorted((st.get("packages") or {}).items()):
        if (only and pid != only) or pk.get("status") not in ("approved", "abandoned"):
            continue
        pdir = project / WORK_DIR / pid
        wdir = pdir / "pre"
        if not wdir.is_dir() or wdir.is_symlink():
            continue
        ended = next((h.get("at") for h in reversed(pk.get("history") or []) if h.get("event") in ("finalized", "abandoned")), None)
        try:
            ended_ts = datetime.strptime(ended, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp() if ended else None
        except ValueError:
            ended_ts = None
        expired = ended_ts is not None and _t.time() - ended_ts > days * 86400
        out["dirs"].append([pid, str(wdir)])
        for f in sorted(x for x in wdir.rglob("*") if x.is_file() or x.is_symlink()):
            rel = str(f.relative_to(wdir))
            cur = project / rel
            same = not f.is_symlink() and cur.is_file() and not cur.is_symlink() and sha256_file(cur) == sha256_file(f)
            if same or expired:
                out["remove"].append({"package": pid, "file": str(f), "root": str(wdir), "why": "same_as_worktree" if same else "expired",
                                      "sha256": None if f.is_symlink() else sha256_file(f)})
            else:
                out["kept_changed"].append(f"{pid}:{rel}")
    return out


def cleanup_package_backups(project: Path, st: dict, only: str | None = None, apply: bool = True, auto: bool = True) -> dict | None:
    """보관본 정리(계획 → 검사 → 삭제). 계획·검사 단계에서 실패하면 아무것도 지우지 않습니다(fail-closed). 삭제 직전 파일 해시가
    계획과 다르면(검사 뒤 바뀜) 그 파일은 지우지 않습니다. auto=True면 [retention] auto=false일 때 아무것도 하지 않습니다.
    패키지 상태는 바꾸지 않고, 결과만 돌려줍니다. 조회 명령(status·gate·judgment-snapshot)은 이 함수를 부르지 않습니다."""
    import pd_temp as TP
    try:
        sett = TP.retention_settings(project)
        if auto and not sett["auto"]:
            return None
        plan = plan_package_backups(project, st, only, sett["temp_days"])
        # Build 검증 범위가 읽는 보관본은 보존(지우면 그 배치 검증이 무효). 확인 실패 = 삭제 0개
        srefs = TP.build_scope_refs(project) if plan["remove"] or plan["dirs"] else set()
    except Exception as e:  # noqa: BLE001 — 계획·검사 실패: 삭제 0개
        return {"warning": "artifact_cleanup_failed", "error": f"{type(e).__name__}: {e}"[:200], "removed_files": 0}
    in_scope = [x for x in plan["remove"] if os.path.relpath(x["file"], project) in srefs]
    plan["remove"] = [x for x in plan["remove"] if x not in in_scope]
    plan["kept_changed"] += [f"{x['package']}:{os.path.relpath(x['file'], x['root'])}(build_scope)" for x in in_scope]
    out = {"removed_files": 0, "kept_changed": plan["kept_changed"], "failed": [], "plan": [x["file"] for x in plan["remove"]][:200]}
    if not apply:
        return out | {"applied": False}
    for x in plan["remove"]:
        f = Path(x["file"])
        if x["sha256"] is not None and (not f.is_file() or f.is_symlink() or sha256_file(f) != x["sha256"]):
            out["failed"].append({"path": x["file"], "error": "changed_since_check(검사 뒤 바뀜 — 지우지 않음)"})
            continue
        r = TP.safe_remove(project, f, Path(x["root"]))
        out["removed_files"] += r["removed_files"]
        out["failed"] += r["failed"]
    for pid, wdir_s in plan["dirs"]:
        wdir, pdir = Path(wdir_s), Path(wdir_s).parent
        for d in sorted((x for x in wdir.rglob("*") if x.is_dir() and not x.is_symlink()), key=lambda x: len(x.parts), reverse=True):
            try:
                d.rmdir()
            except OSError:
                pass
        try:
            wdir.rmdir()
            if [x.name for x in pdir.iterdir()] == [".gitignore"] and os.path.relpath(pdir / ".gitignore", project) not in srefs:
                (pdir / ".gitignore").unlink()
                pdir.rmdir()
        except OSError:
            pass
    if out["removed_files"] or out["failed"]:
        TP.log_cleanup(project, {"kind": "package_backup", "removed": out["removed_files"], "kept_changed": out["kept_changed"][:20],
                                 "failed": out["failed"][:20]})
    if not (out["removed_files"] or out["failed"] or out["kept_changed"]):
        return None
    if out["kept_changed"]:
        out["note"] = f"작업 트리와 내용이 다른 보관본은 끝난 뒤 {sett['temp_days']}일 동안 보관합니다(사용자 작업 원본일 수 있음)"
    return out | {"applied": True}


def cmd_artifact_clean(project: Path, a) -> None:
    """끝난 패키지의 시작 전 보관본(pre/) 정리 — 기본은 계획만(읽기 전용), --apply로 삭제. finalize·abandon 뒤 자동 정리와 같은 규칙이며
    [retention] auto=false여도 이 명령은 동작합니다. 조회 명령(status)은 더 이상 정리하지 않습니다."""
    st = load(project) if (project / STATE_REL).is_file() else {}
    r = cleanup_package_backups(project, st, None, apply=bool(a.apply), auto=False) or {"removed_files": 0, "kept_changed": [], "failed": [], "plan": []}
    if r.get("warning"):
        emit({"ok": False, "error": r["warning"], "message": "정리 계획·검사에 실패해 아무것도 지우지 않았습니다(fail-closed).", **r}, 2)
    emit({"ok": not r.get("failed"), "applied": bool(a.apply), **r,
          **({} if a.apply else {"next": "목록을 확인한 뒤 artifact-clean --apply로 정리합니다"})}, 0 if not r.get("failed") else 2)


def judgment_snapshot(project: Path) -> dict:
    """이관·정리 전후 비교용 판정 스냅샷(읽기 전용): 패키지 상태·계약 승인·영향 digest·그래프 무결성·게이트(진행 중·유예 검증)·펼친 상태 digest."""
    st = load(project) if (project / STATE_REL).is_file() else {}
    pk_out = {}
    for pid, pk in (st.get("packages") or {}).items():
        if not isinstance(pk, dict):
            continue
        pk_out[pid] = {"status": pk.get("status"),
                       "contract_approvals": [[x.get("revision"), x.get("digest"), x.get("impact_digest"), x.get("contract_sha256")]
                                              for x in pk.get("contract_approvals") or []],
                       "final": [(pk.get("final") or {}).get("digest"), bool((pk.get("final") or {}).get("statement"))],
                       "impact_digest": (pk.get("impact") or {}).get("digest"),
                       "graph_integrity": impact_basis(pk).get("graph_integrity")}
    act = {k: v["status"] for k, v in (st.get("packages") or {}).items() if v.get("status") in ACTIVE}
    dfr = deferred_checks(project, st) if (project / ".ai-workflow/build.json").is_file() else {}
    return {"enabled": bool(st.get("enabled")), "packages": pk_out, "gate": {"active": act, "deferred": dfr},
            "verdict_view": _verdict_view(st) if st else None}


def cmd_judgment_snapshot(project: Path, a) -> None:
    """판정 스냅샷(읽기 전용 — 상태 파일·보관본을 쓰거나 지우지 않음)."""
    emit({"ok": True, "snapshot": judgment_snapshot(project) if (project / STATE_REL).is_file() else {"absent": True}})


def save_step(project: Path, pid: str, name: str, done: bool, detail) -> None:
    st = load(project)
    pk = st["packages"][pid]
    pk["finalize"][name] = {"done": done, "at": now(), **({"detail": detail} if detail else {})}
    save(project, st)


def cmd_finalize(project: Path, a) -> None:
    finalize(project, a.id)


def cmd_resume(project: Path, a) -> None:
    st = require_enabled(project)
    pk = get_pkg(st, a.id)
    if getattr(a, "reopen", False):
        # 최종 승인 대기 → 실행 상태(공식 전이): 제출 묶음은 이력으로 보존하고 승인으로 기록하지 않습니다.
        # 검증·회귀 결과는 건드리지 않습니다(submit-final이 다시 유효성을 판정).
        # 예외 1가지: finalize의 build 단계가 '배치 검증 기록이 최종 묶음과 다름'(package_batch_changed)으로 멈춘 경우.
        # 승인된 묶음으로는 끝낼 수 없으므로 실행 상태로 돌려 다시 제출·승인합니다. 끝난 기획·디자인 finalize 기록은 유지합니다.
        build_step = (pk.get("finalize") or {}).get("build") or {}
        stuck = (pk["status"] == "finalizing" and not build_step.get("done")
                 and (build_step.get("detail") or {}).get("error") == "package_batch_changed")
        if pk["status"] != "awaiting_final_approval" and not stuck:
            raise Blocked("invalid_transition", f"--reopen은 최종 승인 대기 패키지(또는 finalize가 package_batch_changed로 멈춘 패키지)에만 씁니다({pk['id']} 상태 {pk['status']}).")
        reason = (getattr(a, "reason", "") or "").strip()
        if not reason:
            raise Blocked("reason_required", "실행 상태로 되돌리는 사유(--reason)가 필요합니다.")
        pk.setdefault("final_history", []).append(dict(pk["final"] or {}, reopened_at=now(), reopen_reason=reason))
        pk["final"] = None
        pk["status"] = "executing"
        log(pk, "final_reopened", reason=reason[:200], digest=(pk["final_history"][-1].get("digest") or "")[:12])
        save(project, st)
        emit({"ok": True, "id": pk["id"], "status": "executing", "final_history": len(pk["final_history"]),
              "next": "필요한 수정·검증(verify·regression) 후 submit-final → 사용자 최종 승인(approve-final)"})
    if pk["status"] == "finalizing":
        return finalize(project, pk["id"])
    nxt = {"awaiting_contract_approval": "계약을 사용자에게 보여 주고 approve-contract", "escalated": "amend-contract → approve-contract",
           "awaiting_final_approval": "묶음을 보여 주고 approve-final(제출 이후 다시 고쳐야 하면 resume --reopen --reason)", "approved": "완료", "abandoned": "취소됨"}.get(pk["status"])
    if pk["status"] == "executing":
        done = []
        if (pk.get("planning") or {}).get("proposal"):
            done.append("snapshot-planning")
        if design_package_cr(project, pk["id"]):
            done.append("design CR " + design_package_cr(project, pk["id"])["status"])
        if (pk.get("build") or {}).get("plan_proposal"):
            done.append("snapshot-plan")
        if (pk.get("regression") or {}).get("ok"):
            done.append("regression")
        nxt = {"done": done, "next": "남은 단계: " + ", ".join(x for x in ("snapshot-planning", "design", "snapshot-plan", "구현·verify", "regression", "submit-final")
                                                              if not any(x.split()[0] in d for d in done)),
               **({"design_path": design_path_of(pk["contract"]["scope"])} if contract_design_path(pk["contract"]["scope"]) else {})}
        if design_path_of(pk["contract"]["scope"]) == "direct" and contract_design_path(pk["contract"]["scope"]):
            nxt["design_path_note"] = ("Direct: 디자인 변경은 문서만(design-preview 수정 없음), 제품 코드는 재작업 배치, "
                                       "화면 검증은 verify --available browser(제품 화면 실측)입니다")
    emit({"ok": True, "id": pk["id"], "status": pk["status"], "next": nxt})


def cmd_abandon(project: Path, a) -> None:
    st = require_enabled(project)
    pk = get_pkg(st, a.id)
    if pk["status"] in ("approved", "abandoned"):
        raise Blocked("invalid_transition", f"{pk['id']} 상태가 {pk['status']}입니다.")
    if pk["status"] == "finalizing":
        raise Blocked("finalizing", "finalize가 시작된 패키지는 취소하지 않습니다(일부 공식 기록이 있음). finalize를 다시 실행해 마무리합니다.")
    if not (a.reason or "").strip():
        raise Blocked("reason_required", "취소 사유(--reason)가 필요합니다.")
    ch = changed_since_open(project, pk)
    scope = scope_violations(project, pk)
    restored, skipped, conflicts = [], [], []
    if a.restore:
        for rel, (o, n) in ch.items():
            if rel.startswith(CHANGES_DIR + "/"):
                continue
            if rel in scope["out_of_scope"]:
                skipped.append({"file": rel, "why": "계약 범위 밖 변경(사용자 작업일 수 있음) — 복원하지 않음"})
                continue
            if rel in pk["base"]["dirty"]:
                pre = project / pk["base"]["backup_dir"] / rel
                if pk["base"]["dirty"][rel] is None:
                    skipped.append({"file": rel, "why": "패키지 시작 전 삭제돼 있던 파일 — 그대로 둠"})
                    continue
                if not pre.is_file() or sha256_file(pre) != pk["base"]["dirty"][rel]:
                    conflicts.append({"file": rel, "why": "시작 전 미커밋 내용의 보관본이 없거나 달라 안전하게 복원할 수 없음"})
                    continue
                data = pre.read_bytes()
            else:
                data = git_bytes(project, pk["base"]["commit"], rel)
                if data is None:
                    skipped.append({"file": rel, "why": "패키지가 새로 만든 파일 — 지우지 않음(사용자가 확인 후 정리)"})
                    continue
            restored.append(rel)
            p = project / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=p.parent, prefix=".pc-restore.", suffix=".tmp")
            with os.fdopen(fd, "wb") as f:
                f.write(data)
            os.replace(tmp, p)
        if conflicts:
            emit({"ok": False, "error": "restore_conflict", "message": "일부 파일을 안전하게 복원할 수 없어 패키지를 취소 상태로 바꾸지 않았습니다. 복원된 파일과 충돌 목록을 확인합니다.",
                  "restored": restored, "conflicts": conflicts, "skipped": skipped}, 2)
    cr = design_package_cr(project, pk["id"])
    design_cancel = None
    if cr and cr["status"] not in ("approved", "cancelled"):
        code, out = run(PD, "change", "cancel", "--project", project, "--id", cr["id"], "--reason", f"{pk['id']} 취소: {a.reason.strip()[:100]}")
        design_cancel = {"code": code, "result": out.get("status") or out.get("error")}
    st = load(project)
    pk = st["packages"][a.id]
    pk["status"] = "abandoned"
    log(pk, "abandoned", reason=a.reason.strip()[:200], restored=restored)
    save(project, st)
    cleanup = cleanup_package_backups(project, st, pk["id"])
    emit({"ok": True, "id": pk["id"], "status": "abandoned", "restored": restored, "skipped": skipped, "design_cr_cancel": design_cancel,
          **({"artifact_cleanup": cleanup} if cleanup else {}),
          "kept_preexisting_uncommitted": sorted(pk["base"]["dirty"]),
          "note": "기존 승인 기록은 바뀐 적이 없습니다. 패키지 기준으로 한 Build 검증은 stale이 됩니다. 남은 파일 차이는 사용자가 검토합니다."})


def cmd_status(project: Path, a) -> None:
    st = load(project)  # 조회 전용: 정리·저장하지 않음(보관본 정리는 artifact-clean·finalize·abandon)
    if a.id:
        pk = get_pkg(st, a.id)
        emit({"ok": True, "package": {k: v for k, v in pk.items()}, "impact_basis": impact_basis(pk)})
    emit({"ok": True, "enabled": bool(st.get("enabled")), "packages": {k: {"status": v["status"], "purpose": v["contract"]["scope"].get("purpose")}
                                                                       for k, v in (st.get("packages") or {}).items()}})


def deferred_checks(project: Path, st: dict) -> dict:
    """미실행·유예·무효 검증(읽기 전용): 진행 중 패키지의 회귀·제품 실측 상태와 구현 배치의 검증 상태. 유예 항목은 통과로 세지 않습니다."""
    b = build_state(project)
    out: dict = {}
    pend = {k: x["status"] for k, x in (b.get("batches") or {}).items() if (x.get("run") or {}).get("submitted")
            and x["status"] not in ("verified", "approved")}
    if pend:
        out["batches_not_verified"] = pend
    bp = sorted(k for k, x in (b.get("batches") or {}).items() if ((x.get("verification") or {}).get("browser_pending")))
    if bp:
        out["browser_pending"] = bp
    for pid, pk in (st.get("packages") or {}).items():
        if pk.get("status") in ("executing", "escalated"):
            reg = pk.get("regression") or {}
            out.setdefault("packages", {})[pid] = {"regression": ("not_run" if not reg else "failed" if not reg.get("ok")
                                                                  else "stale" if reg.get("artifacts") != digest(changed_since_open(project, pk)) else "passed"),
                                                   "final_approval": "not_submitted"}
    return out


def deploy_blockers(dfr: dict) -> list[str]:
    """배포 준비 검사(gate --deploy): 배포 대상(구현을 제출한 배치)의 필수 검증 누락. 미구현(제출 기록 없는) 배치와
    선택(optional) 검증 단계는 대상이 아닙니다(deferred_checks가 이미 제외). 유예·미검증을 통과로 바꾸지 않고 보고만 합니다."""
    out = [f"{k}: 검증되지 않았습니다(상태 {v})" for k, v in sorted((dfr.get("batches_not_verified") or {}).items())]
    out += [f"{k}: 필수 브라우저 검증이 실행되지 않았습니다(browser_pending)" for k in dfr.get("browser_pending") or []
            if k not in (dfr.get("batches_not_verified") or {})]
    return out


def cmd_gate(project: Path, a) -> None:
    """공식 빌드·배포 게이트: 최종 승인·finalize가 끝나지 않은 패키지가 있으면 종료 2(미승인 산출물이 작업 트리에 있음).
    미실행·유예 검증(deferred)을 함께 보여 줍니다. 중간 커밋은 막지 않지만, 유예 항목은 통과가 아니며 최종 승인·배포 전에 해소합니다.
    --deploy(실제 배포 직전): 위에 더해 배포 대상 배치의 필수 검증 누락(deferred의 미검증 배치·browser_pending)도 종료 2로 막습니다."""
    st = load(project) if (project / STATE_REL).is_file() else {}
    act = {k: v["status"] for k, v in (st.get("packages") or {}).items() if v["status"] in ACTIVE}
    dfr = deferred_checks(project, st) if (project / ".ai-workflow/build.json").is_file() else {}
    if getattr(a, "deploy", False):
        why = deploy_blockers(dfr)
        if act or why:
            emit({"ok": False, "error": "package_pending" if act else "deploy_not_ready",
                  "message": "배포 준비 검사: " + ("최종 승인·finalize가 끝나지 않은 변경 패키지가 있습니다. " if act else "")
                  + ("배포 대상의 필수 검증이 끝나지 않았습니다(유예·미검증은 통과 아님)." if why else ""),
                  **({"packages": act} if act else {}), "blockers": why, **({"deferred": dfr} if dfr else {})}, 2)
        emit({"ok": True, "message": "배포 준비 검사 통과: 진행 중인 변경 패키지와 배포 대상의 필수 검증 누락이 없습니다.", "deploy": True})
    if act:
        emit({"ok": False, "error": "package_pending", "message": "최종 승인·finalize가 끝나지 않은 변경 패키지가 있어 공식 빌드·배포를 막습니다.", "packages": act,
              **({"deferred": dfr} if dfr else {})}, 2)
    emit({"ok": True, "message": "진행 중인 변경 패키지가 없습니다.", **({"deferred": dfr, "deploy_note": "미실행·유예 검증이 있습니다(통과 아님)"} if dfr else {})})


# ---------------------------------------------------------------- 상태 경량화 공식 이관(state-compact, M6)
def _compaction_preconditions(project: Path, st: dict) -> list[str]:
    import pd_temp as TP  # noqa: PLC0415
    probs = []
    act = sorted(k for k, v in (st.get("packages") or {}).items() if isinstance(v, dict) and v.get("status") in ACTIVE)
    if act:
        probs.append(f"진행 중인 변경 패키지가 있습니다: {', '.join(act)}")
    if (project / ".ai-workflow/build/lock.json").exists():
        probs.append("/product-build 잠금(.ai-workflow/build/lock.json)이 있습니다(작업 중)")
    for base in TP._project_bases(project):
        for d in (base / "runs").glob("*/*") if (base / "runs").is_dir() else []:
            try:
                x = json.loads((d / TP.ACTIVE_META).read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if isinstance(x, dict) and TP.pid_alive(x.get("pid")):
                probs.append(f"사용 중인 TEMP 실행이 있습니다(다른 세션): {d}")
    for loc in TP.interrupted_archives(project):
        probs.append(f"중단된 이관이 있습니다(적용 중 표시가 남음): {loc} — 해당 엔진의 --restore로 먼저 복구합니다")
    return probs


def _verdict_view(st: dict) -> str:
    """이관 전후가 같아야 하는 내용: 펼친 상태 전체(이관 이력·갱신 시각 제외). 영향 그래프는 무손실이므로 모두 같아야 합니다."""
    view = copy.deepcopy({k: v for k, v in st.items() if k not in ("migrations", "updated_at", "schema")})
    for pk in (view.get("packages") or {}).values():
        if isinstance(pk, dict):
            for h, k in _impacts(pk):
                if isinstance(h.get(k), dict):
                    h[k].pop("_graph_sha256", None)  # 읽을 때 메모리에만 붙는 무결성 표시
    return digest(view)


def _index_differs(project: Path, rel: str) -> bool:
    p = subprocess.run(["git", "-C", str(project), "show", f":{rel}"], capture_output=True)
    return p.returncode == 0 and ((project / rel).is_file() is False or sha256_bytes(p.stdout) != sha256_file(project / rel))


def cmd_state_compact(project: Path, a) -> None:
    """change.json 경량화 공식 이관(기본 dry-run): schema v1 → v2(영향 그래프 무손실 정규화). --all: 세 엔진의 dry-run을 함께 보여 줍니다."""
    import pd_temp as TP  # noqa: PLC0415
    if getattr(a, "all", False):
        if a.apply or a.restore:
            raise Blocked("invalid_arguments", "--all은 계획(dry-run)만 모아 보여 줍니다. 적용은 엔진별 명령으로 각각 승인 후 실행합니다.")
        out = {"ok": True, "applied": False, "engines": {}}
        for name, script, args in (("product-design", PD, ["artifact-compact"]), ("product-build", PB, ["state-compact"])):
            if name == "product-design" and not (project / ".ai-workflow/design.json").is_file() or \
                    name == "product-build" and not (project / ".ai-workflow/build.json").is_file():
                continue
            code, r = run(script, *args, "--project", project)
            out["engines"][name] = r
        if (project / STATE_REL).is_file():
            code, r = run(Path(__file__), "state-compact", "--project", project)
            out["engines"]["product-change"] = r
        out["saving_bytes"] = sum(int(v.get("saving_bytes") or 0) for v in out["engines"].values())
        out["preconditions"] = sorted({x for v in out["engines"].values() for x in v.get("preconditions") or []})
        emit(out)
    st = load(project)
    if not st:
        raise Blocked("not_enabled", f"{STATE_REL}이 없습니다.")
    if getattr(a, "release_archive", None):
        try:
            emit(TP.archive_release(project, a.release_archive, bool(getattr(a, "accept_local_history", False)), a.note or ""))
        except TP.TempPathError as e:
            raise Blocked(e.code, e.message)
    if a.restore:
        if not (a.note or "").strip():
            raise Blocked("note_required", "복구에는 사용자 확인 문장(--note)이 필요합니다.")
        chk = TP.archive_read(project, a.restore)
        if not chk["ok"] or (chk["manifest"] or {}).get("engine") != "product-change":
            raise Blocked("archive_invalid", "/product-change 이관 보관소를 확인할 수 없습니다.", problems=chk["problems"])
        interrupted = (Path(a.restore) / TP.APPLYING_MARK).is_file()
        if not interrupted:
            try:
                after = json.loads((Path(a.restore) / "AFTER.json").read_text(encoding="utf-8"))["files"]
            except (OSError, ValueError, KeyError):
                raise Blocked("archive_incomplete", "이관 완료 기록(AFTER.json)이 없습니다(이관이 끝나지 않았거나 이미 복구됨).")
            if any(not (project / r).is_file() or sha256_file(project / r) != h for r, h in after.items()):
                raise Blocked("changed_since_compaction", "이관 뒤 파일이 바뀌어 되돌리면 이후 변경이 사라집니다. 되돌리지 않습니다.")
        restored = TP.archive_restore_files(project, a.restore)
        st = load(project)
        st.setdefault("migrations", []).append({"event": "restored", "at": now(), "note": a.note.strip(), "interrupted": interrupted,
                                                "archive": {"location": a.restore, "manifest_sha256": chk["manifest_sha256"]}})
        save(project, st)
        (Path(a.restore) / (TP.APPLYING_MARK if interrupted else "AFTER.json")).rename(Path(a.restore) / "RESTORED.json")
        emit({"ok": True, "restored": restored, "interrupted": interrupted})
    pre = _compaction_preconditions(project, st)
    before_bytes = (project / STATE_REL).stat().st_size
    sim = dict(st, schema=SCHEMA_V2)
    after_est = len((json.dumps(compact_state(sim), ensure_ascii=False, indent=2) + "\n").encode())
    change = st.get("schema") != SCHEMA_V2
    graphs = sum(1 for pk in (st.get("packages") or {}).values() if isinstance(pk, dict) for h, k in _impacts(pk)
                 if isinstance(h.get(k), dict) and isinstance(h[k].get("items"), list))
    dirty = [STATE_REL] if _index_differs(project, STATE_REL) else []
    pred = []
    if change:  # 판정 예측(읽기 전용): 펼친 상태가 같은지(무손실) + change.json이 Build 검증 범위의 입력인지
        try:
            rt = expand_state(json.loads(json.dumps(compact_state(dict(st, schema=SCHEMA_V2)), ensure_ascii=False)))
            if _verdict_view(rt) != _verdict_view(st):
                pred.append("펼친 상태가 이관 전과 다릅니다(영향 그래프 정규화가 무손실이 아님)")
            if STATE_REL in TP.build_scope_refs(project):
                pred.append(f"{STATE_REL}: Build 검증 범위가 읽는 파일입니다(이관하면 그 배치 검증이 무효가 됨 — 먼저 /product-build state-compact로 범위를 고정)")
        except TP.TempPathError as e:
            pred.append(f"Build 검증 범위를 확인할 수 없습니다(fail-closed): {e.message}")
    out = {"ok": True, "applied": False, "engine": "product-change", "schema": {"from": st.get("schema"), "to": SCHEMA_V2, "change": change},
           "impact_graphs": graphs, "state_bytes": {"before": before_bytes, "after_estimate": after_est},
           "saving_bytes": before_bytes - after_est if change else 0, "preconditions": pre, "predicted_judgment_changes": pred,
           "unstaged_changes": dirty, "archives": TP.archives(project)}
    if not a.apply:
        out["next"] = ("이관할 항목이 없습니다." if not change else
                       "판정 변화가 예측되어 적용할 수 없습니다(predicted_judgment_changes)." if pred else
                       "계획(대상·예상 절감)을 사용자에게 보여 주고 승인 문장을 받아 state-compact --apply --note \"<사용자 문장>\"")
        emit(out)
    if not (a.note or "").strip():
        raise Blocked("note_required", "이관 적용에는 사용자 승인 문장(--note)이 필요합니다.")
    if pre:
        raise Blocked("compaction_preconditions", "지금은 이관할 수 없습니다.", problems=pre)
    if pred:
        raise Blocked("judgment_change_predicted", "이관하면 판정이 달라지는 것으로 예측되어 적용하지 않습니다(아무것도 쓰지 않음).", changes=pred)
    if not change:
        emit(out | {"next": "이관할 항목이 없습니다(반복 실행 안전)."})
    if dirty and not a.accept_unstaged:
        raise Blocked("unstaged_changes", "작업 트리 파일이 스테이징본과 다릅니다. 확인 후 --accept-unstaged로 다시 실행합니다.", files=dirty)
    note = a.note.strip()
    sha_before = sha256_file(project / STATE_REL)

    def do(archive: dict) -> list[str]:
        cur = load(project)
        before = _verdict_view(cur)
        digests = {pid: (pk.get("impact") or {}).get("digest") for pid, pk in (cur.get("packages") or {}).items()}
        cur["schema"] = SCHEMA_V2
        cur.setdefault("migrations", []).append({"event": "compacted", "at": now(), "note": note, "schema": [out["schema"]["from"], SCHEMA_V2],
                                                 "state_sha256_before": sha_before, "archive": archive})
        save(project, cur)
        if os.environ.get("AIW_SIMULATE_COMPACT_FAIL") == "after_save":  # 테스트 전용: 자동 복구 확인
            raise RuntimeError("(시뮬레이션) after_save 실패")
        if os.environ.get("AIW_SIMULATE_COMPACT_FAIL") == "crash_after_save":  # 테스트 전용: 중단(적용 중 표시 남음)
            os._exit(3)
        st2 = load(project)
        problems = []
        if _verdict_view(st2) != before:
            problems.append("펼친 상태가 이관 전과 다릅니다")
        if {pid: (pk.get("impact") or {}).get("digest") for pid, pk in (st2.get("packages") or {}).items()} != digests:
            problems.append("영향 digest가 이관 전과 다릅니다")
        if any(impact_basis(pk).get("graph_integrity") for pk in (st2.get("packages") or {}).values()):
            problems.append("영향 그래프 무결성 확인 실패")
        return problems
    try:
        r = TP.guarded_apply(project, "product-change", [STATE_REL], note, {"engine": "product-change", "state_sha256_before": sha_before}, do)
    except TP.TempPathError as e:
        raise Blocked(e.code, e.message)
    if not r["ok"]:
        emit(out | {"applied": False, "result": r}, 2)
    emit(out | {"applied": True, "result": {"ok": True, "archive": r["archive"], "after": r["after"],
                                            "state_bytes": {"before": before_bytes, "after": (project / STATE_REL).stat().st_size}}})


def main() -> None:
    ap = argparse.ArgumentParser(description="/product-change helper")
    sub = ap.add_subparsers(dest="cmd", required=True)
    cmds = {"enable": cmd_enable, "plan": cmd_plan, "open": cmd_open, "amend-contract": cmd_amend, "approve-contract": cmd_approve_contract,
            "snapshot-planning": cmd_snapshot_planning, "snapshot-plan": cmd_snapshot_plan, "review": cmd_review, "check": cmd_check,
            "regression": cmd_regression, "submit-final": cmd_submit_final, "approve-final": cmd_approve_final, "finalize": cmd_finalize,
            "resume": cmd_resume, "abandon": cmd_abandon, "status": cmd_status, "gate": cmd_gate, "state-compact": cmd_state_compact,
            "judgment-snapshot": cmd_judgment_snapshot, "artifact-clean": cmd_artifact_clean}
    for name, fn in cmds.items():
        s = sub.add_parser(name)
        s.add_argument("--project", required=True)
        s.set_defaults(fn=fn)
        if name == "state-compact":
            s.add_argument("--apply", action="store_true"); s.add_argument("--note", default=""); s.add_argument("--restore")
            s.add_argument("--release-archive"); s.add_argument("--accept-unstaged", action="store_true"); s.add_argument("--all", action="store_true")
            s.add_argument("--accept-local-history", action="store_true")
        if name == "artifact-clean":
            s.add_argument("--apply", action="store_true")
        if name not in ("enable", "plan", "open", "gate", "state-compact", "judgment-snapshot", "artifact-clean"):
            s.add_argument("--id", required=name != "status")
        if name in ("enable",):
            s.add_argument("--confirm", action="store_true")
        if name in ("enable", "approve-contract", "approve-final"):
            s.add_argument("--note", default="")
        if name in ("open", "amend-contract"):
            s.add_argument("--contract", required=True)
        if name in ("amend-contract", "review", "abandon", "resume"):
            s.add_argument("--reason", default="")
        if name == "plan":
            s.add_argument("--ids")
        if name == "review":
            s.add_argument("--unit", required=True)
        if name == "abandon":
            s.add_argument("--restore", action="store_true")
        if name == "resume":
            s.add_argument("--reopen", action="store_true")
        if name == "gate":  # 실제 배포 직전 검사(일반 gate 동작·종료 코드는 그대로)
            s.add_argument("--deploy", action="store_true")
        if name == "regression":  # 검증 단계가 요구하는 환경(예: test-pg)을 /product-build verify에 그대로 전달
            s.add_argument("--available", default="")
            s.add_argument("--force", action="store_true")  # 유효한 검증도 모두 다시 실행(기본은 증분)
    a = ap.parse_args()
    project = Path(a.project).resolve()
    project_for_render[:] = [project]
    try:
        a.fn(project, a)
    except Blocked as e:
        emit(e.payload, 2)
    except SystemExit:
        raise
    except Exception as e:  # noqa: BLE001
        emit({"ok": False, "error": "internal_error", "message": f"{type(e).__name__}: {e}"}, 1)


if __name__ == "__main__":
    main()
