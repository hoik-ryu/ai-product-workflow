"""TEMP 산출물(일회성 탐색·검증·디버깅 결과) 작업 폴더 경로(docs/policies/artifact-retention.md).

원칙
- 엔진 명령이 아닌 작업(검토용 캡처·임시 측정 JSON·테스트 로그·중간 렌더)은 제품 저장소 **밖**의 실행 폴더에 씁니다.
  기본 경로: `$AI_WORKFLOW_TEMP_ROOT` → `$XDG_CACHE_HOME/ai-product-workflow/temp` → `~/.cache/ai-product-workflow/temp`
  그 아래 `<프로젝트 키>/runs/<용도>/<실행 ID>/`(프로젝트 키 = 폴더 이름 + 절대 경로 해시).
- 저장소 밖에 쓸 수 없으면(샌드박스 등) 저장소 안 `.ai-workflow/tmp/`로 대체합니다. 이 폴더는 스스로를 무시하는
  `.gitignore`(`*`)를 가지므로 프로젝트 `.gitignore`를 고치지 않아도 Git 변경 파일이 늘지 않습니다.
- 오류 재현 자료는 `--keep`(새 폴더) 또는 `--mark-keep <폴더>`(기존 폴더)로 보관 표시(KEEP.json)를 남깁니다. 옮기지 않습니다.
- 생명주기(docs/policies/artifact-retention.md v2): 사용이 끝난 실행 폴더는 `temp-clean --release <폴더>`로 바로 지웁니다.
  비정상 종료 등으로 남은 폴더는 마지막 활동 이후 보관 기한(기본 14일, `docs/build/runtime.toml [retention] temp_days`)이 지나면
  자동 정리합니다. 보관 표시(KEEP.json)·상태 파일이 참조하는 폴더·활동 중인 폴더는 지우지 않습니다.
- 안전 삭제(`safe_remove`): 허용 루트 안에서만, 심볼릭 링크는 따라가지 않고, Git 인덱스(추적·staged)에 있는 파일은 지우지 않습니다.
  삭제 실패는 예외로 올리지 않고 결과·정리 기록(CLEANUP.jsonl, 저장소 밖)에 남깁니다(다음 정리 때 다시 시도).
- 상태 파일(state.yaml·design.json·build.json)·승인 해시·기존 산출물 경로는 쓰지 않습니다(참조 확인을 위해 읽기만 합니다).
- product-design의 pd_temp.py와 같은 규칙입니다(Skill 간 import 없음). 한쪽을 바꾸면 다른 쪽도 같이 바꿉니다(테스트가 일치를 확인).
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

TEMP_FORMAT = "ai-workflow-temp-run/v1"
ENV_ROOT = "AI_WORKFLOW_TEMP_ROOT"
REPO_FALLBACK_REL = ".ai-workflow/tmp"
PURPOSE_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,39}$")
RUN_META = "RUN.json"
KEEP_META = "KEEP.json"
ACTIVE_META = "ACTIVE.json"  # 엔진 내부 사용 중 표시(pid). 프로세스가 없으면 무시합니다
RETENTION_REL = "docs/build/runtime.toml"  # [retention] auto·keep_failed·temp_days (실행 환경 설정 — 승인 해시 대상 아님)
ENV_AUTO = "AI_WORKFLOW_AUTO_CLEAN"  # 0/false/off면 자동 정리를 끕니다(수동 명령은 동작)
DEFAULT_TEMP_DAYS = 14
DEFAULT_KEEP_FAILED = 2
GRACE_SECONDS = 600  # 기록되기 전(방금 끝난) 실행을 지우지 않도록 두는 최소 유예
CLEANUP_LOG = "CLEANUP.jsonl"
STATE_FILES = (".ai-workflow/build.json", ".ai-workflow/design.json", ".ai-workflow/change.json")
# 엔진이 만드는 생성 산출물(Git 제외 + 재생성 가능 또는 생명주기 정리 대상) — 정의는 여기 한 곳(두 사본 동일, 테스트가 확인).
# /product-build 변경 판정(배치 기준선·작업 파일·범위 검사)에서 뺍니다. 프로젝트 .gitignore가 빠져도 같은 결과가 되도록 엔진이 직접 적용합니다.
# 넣지 않는 것: 실행 폴더의 report.json·measure-spec.json(검증 기록), 계약·상태 파일, 승인 근거, 제품 경로, 패키지 사전 백업, 탐색 측정 캡처.
GENERATED_PATTERNS = (
    r"^\.ai-workflow/changes/[^/]+/runs/[^/]+/shots/",  # CR 화면 검증 캡처·원시 리포트
    r"^\.ai-workflow/tmp/",                            # TEMP 저장소 안 폴백
)
# 기존 보호 규칙(df41ad0)과 같은 범위만 둡니다. 패키지 사전 백업(pre/)·탐색 측정 캡처(design-explore/*/shots/)는 변경 판정 대상으로 남깁니다
# (제외 범위를 넓히면 Build 변경 검사가 완화됨 — tests/artifact_lifecycle_test.py C18).
GENERATED_RES = tuple(re.compile(x) for x in GENERATED_PATTERNS)


def is_generated(rel: str) -> bool:
    return any(r.match(rel) for r in GENERATED_RES)


class TempPathError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code, self.message = code, message


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def default_root() -> tuple[Path, str]:
    env = os.environ.get(ENV_ROOT, "").strip()
    if env:
        p = Path(env).expanduser()
        if not p.is_absolute():
            raise TempPathError("temp_root_not_absolute", f"{ENV_ROOT}는 절대 경로여야 합니다: {env}")
        return p, "env"
    xdg = os.environ.get("XDG_CACHE_HOME", "").strip()
    base = Path(xdg).expanduser() if xdg and Path(xdg).expanduser().is_absolute() else Path.home() / ".cache"
    return base / "ai-product-workflow" / "temp", "default"


def project_key(project: Path) -> str:
    rp = project.resolve()
    name = re.sub(r"[^A-Za-z0-9._-]+", "-", rp.name).strip("-.") or "project"
    return f"{name[:40]}-{hashlib.sha256(str(rp).encode('utf-8')).hexdigest()[:10]}"


def _inside(child: Path, parent: Path) -> bool:
    try:
        child.resolve().relative_to(parent.resolve())
        return True
    except ValueError:
        return False


def _ensure_repo_fallback(project: Path) -> Path:
    base = project / REPO_FALLBACK_REL
    base.mkdir(parents=True, exist_ok=True)
    gi = base / ".gitignore"
    if not gi.exists():
        gi.write_text("# ai-product-workflow TEMP 폴백 경로(저장소 밖에 쓸 수 없을 때). 이 폴더 전체를 Git에서 제외합니다.\n*\n", encoding="utf-8")
    return base


def _run_id() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:6]


def create_run(project: Path, purpose: str, keep: bool = False, note: str = "", location: str = "auto") -> dict:
    """실행 단위 TEMP 폴더를 만들고 경로를 돌려줍니다. location: auto(밖 → 실패 시 저장소 안 폴백) | outside | repo."""
    project = project.resolve()
    if not project.is_dir():
        raise TempPathError("project_not_found", f"프로젝트 폴더가 없습니다: {project}")
    if not PURPOSE_RE.match(purpose or ""):
        raise TempPathError("invalid_purpose", "--purpose는 영문 소문자·숫자·하이픈 1–40자입니다(예: preview-review, explore-review, e2e, visual, measure, debug).")
    if keep and not note.strip():
        raise TempPathError("keep_note_required", "--keep에는 보관 이유(--note)가 필요합니다.")
    rid, kind = _run_id(), ("kept" if keep else "runs")
    fallback_reason = None
    base = None
    if location in ("auto", "outside"):
        root, source = default_root()
        if _inside(root, project):
            raise TempPathError("temp_root_inside_project", f"TEMP 루트({root})가 제품 저장소 안입니다. 저장소 밖 경로를 쓰거나 --location repo를 쓰세요.")
        try:
            base = root / project_key(project)
            (base / kind / purpose / rid).mkdir(parents=True)
            pj = base / "PROJECT.json"
            if not pj.exists():
                pj.write_text(json.dumps({"format": TEMP_FORMAT, "project": str(project), "created_at": _now()}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        except OSError as e:
            if location == "outside":
                raise TempPathError("temp_root_unwritable", f"TEMP 루트에 쓸 수 없습니다({root}): {e}")
            fallback_reason, base = f"저장소 밖 TEMP 루트에 쓸 수 없음({type(e).__name__}): {root}", None
    if base is None:
        root, source = _ensure_repo_fallback(project), "repo_fallback"
        base = root
        (base / kind / purpose / rid).mkdir(parents=True)
    d = base / kind / purpose / rid
    meta = {"format": TEMP_FORMAT, "class": "TEMP", "project": str(project), "purpose": purpose, "run_id": rid, "created_at": _now(),
            "location": source, "keep": keep, "retention_days": None if keep else retention_settings(project)["temp_days"]}
    (d / RUN_META).write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if keep:
        _write_keep(d, note)
    return {"ok": True, "temp_dir": str(d), "run_id": rid, "purpose": purpose, "kept": keep, "location": source,
            "inside_repo": _inside(d, project), "root": str(root), "project_key": project_key(project), "fallback_reason": fallback_reason,
            "env": {"AI_WORKFLOW_TEMP_DIR": str(d)},
            "note": "일회성 캡처·측정·로그는 이 폴더에 씁니다. 승인 근거로 남길 파일만 엔진 명령(explore-choose --evidence 등)으로 등록하세요. "
                    "사용이 끝나면 temp-clean --release <이 폴더>로 바로 지웁니다. 남은 폴더는 마지막 활동 후 보관 기한이 지나면 자동 정리됩니다"
                    "(보관 표시 KEEP.json 제외)."}


def _write_keep(d: Path, note: str) -> None:
    (d / KEEP_META).write_text(json.dumps({"format": TEMP_FORMAT, "keep": True, "note": note.strip(), "marked_at": _now()},
                                          ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def mark_keep(project: Path, run_dir: str, note: str) -> dict:
    """기존 실행 폴더에 보관 표시만 남깁니다(이동·복사 없음). 이 프로젝트의 TEMP 실행 폴더만 허용합니다."""
    project = project.resolve()
    if not note.strip():
        raise TempPathError("keep_note_required", "--mark-keep에는 보관 이유(--note)가 필요합니다.")
    d = Path(run_dir).expanduser().resolve()
    meta_p = d / RUN_META
    try:
        meta = json.loads(meta_p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        raise TempPathError("not_temp_run", f"TEMP 실행 폴더가 아닙니다({RUN_META} 없음): {d}")
    if meta.get("format") != TEMP_FORMAT or Path(meta.get("project") or "").resolve() != project:
        raise TempPathError("not_temp_run", f"이 프로젝트의 TEMP 실행 폴더가 아닙니다: {d}")
    _write_keep(d, note)
    return {"ok": True, "temp_dir": str(d), "kept": True, "note": "보관 표시(KEEP.json)를 남겼습니다. 향후 정리 대상에서 제외됩니다."}


def cli(project: Path, purpose: str | None, keep: bool, note: str, location: str, mark: str | None) -> dict:
    if mark:
        return mark_keep(project, mark, note)
    if not purpose:
        raise TempPathError("invalid_arguments", "--purpose 또는 --mark-keep 중 하나가 필요합니다.")
    out = create_run(project, purpose, keep=keep, note=note, location=location)
    if retention_settings(project)["auto"]:  # 새 실행을 만들 때 보관 기한이 지난 고아 폴더를 함께 정리(실패해도 생성 결과는 그대로)
        try:
            r = clean(project, apply=True)
            if r.get("removed") or r.get("failed"):
                out["auto_clean"] = {k: r.get(k) for k in ("removed", "bytes_removed", "failed")}
        except Exception as e:  # noqa: BLE001 — 정리 실패가 작업을 막지 않음
            out["auto_clean"] = {"error": f"{type(e).__name__}: {e}"[:200]}
    return out


# ---------------------------------------------------------------- 보관 설정
def retention_settings(project: Path) -> dict:
    """[retention] auto(기본 true)·keep_failed(해결된 실패 실행 보존 수, 기본 2)·temp_days(TEMP 고아 폴더 보관 기한, 기본 14).
    형식 오류면 자동 정리를 끕니다(잘못된 설정으로 지우지 않음). 환경 변수 AI_WORKFLOW_AUTO_CLEAN=0이면 자동 정리를 끕니다."""
    out = {"auto": True, "keep_failed": DEFAULT_KEEP_FAILED, "temp_days": DEFAULT_TEMP_DAYS, "errors": [], "source": "default"}
    p = Path(project) / RETENTION_REL
    if p.is_file():
        try:
            import tomllib
            raw = tomllib.loads(p.read_text(encoding="utf-8")).get("retention") or {}
        except (OSError, ValueError) as e:
            raw = None
            out["errors"].append(f"{RETENTION_REL}를 읽을 수 없습니다: {e}")
        if isinstance(raw, dict) and raw:
            out["source"] = RETENTION_REL
            if "auto" in raw:
                if isinstance(raw["auto"], bool):
                    out["auto"] = raw["auto"]
                else:
                    out["errors"].append("[retention] auto는 true/false입니다")
            for k in ("keep_failed", "temp_days"):
                if k in raw:
                    v = raw[k]
                    if isinstance(v, int) and not isinstance(v, bool) and 0 <= v <= 3650:
                        out[k] = v
                    else:
                        out["errors"].append(f"[retention] {k}는 0–3650 정수입니다")
        elif raw is not None and not isinstance(raw, dict):
            out["errors"].append("[retention]은 표(table)여야 합니다")
    if out["errors"]:
        out["auto"] = False
    if os.environ.get(ENV_AUTO, "").strip().lower() in ("0", "false", "off", "no"):
        out["auto"], out["source"] = False, f"env:{ENV_AUTO}"
    return out


# ---------------------------------------------------------------- 안전 삭제
def _git_index_paths(project: Path, target: Path) -> set[str] | None:
    """target 아래에서 Git 인덱스에 있는(추적·staged) 파일의 저장소 상대 경로. Git 저장소가 아니면 빈 집합, 확인 실패면 None."""
    try:
        rel = os.path.relpath(target, project)
    except ValueError:
        return set()
    if rel.startswith(".."):
        return set()
    try:
        top = subprocess.run(["git", "-C", str(project), "rev-parse", "--show-toplevel"], capture_output=True, text=True, timeout=30)
        if top.returncode != 0:
            return set()
        p = subprocess.run(["git", "-C", str(project), "ls-files", "-z", "--cached", "--", rel], capture_output=True, timeout=60)
    except (OSError, subprocess.SubprocessError):
        return None
    if p.returncode != 0:
        return None
    # -C project에서 실행하므로 경로는 project 기준 상대 경로입니다(project가 저장소의 하위 폴더여도 동일)
    return {os.path.normpath(x) for x in p.stdout.decode("utf-8", "replace").split("\0") if x}


def _within(path: Path, root: Path) -> bool:
    """정규화한 경로가 root 안인지(상위 경로 이탈 금지) + root에서 path까지 중간 폴더에 심볼릭 링크가 없는지."""
    ap, ar = Path(os.path.abspath(path)), Path(os.path.abspath(root))
    try:
        parts = ap.relative_to(ar).parts
    except ValueError:
        return False
    if not parts:
        return False
    cur = ar
    for part in parts[:-1]:
        cur = cur / part
        if cur.is_symlink():
            return False
    try:
        ap.parent.resolve().relative_to(ar.resolve())
    except ValueError:
        return False
    return True


def tree_size(path: Path) -> int:
    total = 0
    if path.is_symlink() or path.is_file():
        try:
            return path.lstat().st_size
        except OSError:
            return 0
    for dp, dn, fn in os.walk(path, followlinks=False):
        for f in fn:
            try:
                total += os.lstat(os.path.join(dp, f)).st_size
            except OSError:
                pass
    return total


def last_activity(path: Path) -> float:
    """폴더 안 가장 최근 수정 시각(심볼릭 링크는 따라가지 않음)."""
    try:
        latest = path.lstat().st_mtime
    except OSError:
        return 0.0
    if path.is_dir() and not path.is_symlink():
        for dp, dn, fn in os.walk(path, followlinks=False):
            for f in fn + dn:
                try:
                    latest = max(latest, os.lstat(os.path.join(dp, f)).st_mtime)
                except OSError:
                    pass
    return latest


def pid_alive(pid) -> bool:
    try:
        os.kill(int(pid), 0)
        return True
    except (OSError, ValueError, TypeError):
        return False


def safe_remove(project: Path, target: Path, allowed_root: Path, keep_paths: set[str] | None = None) -> dict:
    """allowed_root 안의 target(파일·폴더)을 지웁니다. 지우지 않는 것: Git 인덱스(추적·staged) 파일, keep_paths(저장소 상대 경로),
    root 밖·심볼릭 링크를 거친 경로. 심볼릭 링크 자체는 지우되 대상은 따라가지 않습니다. 실패는 예외 대신 failed로 돌려줍니다(재실행 안전)."""
    project = Path(project)
    res = {"target": str(target), "removed_files": 0, "bytes": 0, "skipped_tracked": 0, "skipped_kept": 0, "failed": []}
    if not os.path.lexists(target):
        return res
    if not _within(target, allowed_root):
        res["failed"].append({"path": str(target), "error": "outside_allowed_root_or_symlink"})
        return res
    index = _git_index_paths(project, Path(os.path.abspath(target)))
    if index is None:
        res["failed"].append({"path": str(target), "error": "git_index_unavailable(추적 여부를 확인할 수 없어 지우지 않음)"})
        return res
    keep = set(keep_paths or ())

    def rel(p: str) -> str:
        return os.path.normpath(os.path.relpath(p, project))

    def rm_file(p: str) -> None:
        r = rel(p)
        if r in index:
            res["skipped_tracked"] += 1
            return
        if r in keep:
            res["skipped_kept"] += 1
            return
        try:
            size = os.lstat(p).st_size
            os.unlink(p)
            res["removed_files"] += 1
            res["bytes"] += size
        except OSError as e:
            res["failed"].append({"path": r, "error": f"{type(e).__name__}: {e}"[:200]})

    t = str(os.path.abspath(target))
    if os.path.islink(t) or not os.path.isdir(t):
        rm_file(t)
        return res
    for dp, dn, fn in os.walk(t, topdown=False, followlinks=False):
        for f in fn:
            rm_file(os.path.join(dp, f))
        for d in dn:
            full = os.path.join(dp, d)
            if os.path.islink(full):
                rm_file(full)
            else:
                try:
                    os.rmdir(full)
                except OSError:
                    pass  # 남은 파일(추적·보존·실패)이 있으면 폴더도 남깁니다
    try:
        os.rmdir(t)
    except OSError:
        pass
    return res


def merge_results(results: list[dict]) -> dict:
    out = {"removed_files": 0, "bytes": 0, "skipped_tracked": 0, "skipped_kept": 0, "failed": []}
    for r in results:
        for k in ("removed_files", "bytes", "skipped_tracked", "skipped_kept"):
            out[k] += r.get(k, 0)
        out["failed"] += r.get("failed", [])
    return out


def _project_bases(project: Path, create: bool = False) -> list[Path]:
    """이 프로젝트의 TEMP 기준 폴더들(저장소 밖 + 저장소 안 폴백). create면 기록용 첫 폴더를 만듭니다."""
    out = []
    try:
        root, _ = default_root()
        if not _inside(root, project):
            out.append(root / project_key(project))
    except TempPathError:
        pass
    out.append(project / REPO_FALLBACK_REL)
    if create:
        for b in out:
            try:
                if b == project / REPO_FALLBACK_REL:
                    _ensure_repo_fallback(project)
                else:
                    b.mkdir(parents=True, exist_ok=True)
                return [b]
            except OSError:
                continue
        return []
    return [b for b in out if b.is_dir()]


def log_cleanup(project: Path, rec: dict) -> str | None:
    """정리 기록(경로·크기·근거·실패)을 저장소 밖 CLEANUP.jsonl에 남깁니다(실패해도 예외 없음). 1MB를 넘으면 뒤쪽 절반만 남깁니다."""
    try:
        bases = _project_bases(Path(project).resolve(), create=True)
        if not bases:
            return None
        p = bases[0] / CLEANUP_LOG
        with open(p, "a", encoding="utf-8") as f:
            f.write(json.dumps({"at": _now(), **rec}, ensure_ascii=False) + "\n")
        if p.stat().st_size > 1024 * 1024:
            lines = p.read_text(encoding="utf-8").splitlines()
            p.write_text("\n".join(lines[len(lines) // 2:]) + "\n", encoding="utf-8")
        return str(p)
    except OSError:
        return None


def _state_text(project: Path) -> str:
    out = []
    for rel in STATE_FILES:
        try:
            out.append((project / rel).read_text(encoding="utf-8"))
        except OSError:
            pass
    return "\n".join(out)


def _run_meta(d: Path) -> dict | None:
    try:
        meta = json.loads((d / RUN_META).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return meta if isinstance(meta, dict) and meta.get("format") == TEMP_FORMAT else None


# ---------------------------------------------------------------- TEMP 정리
def release(project: Path, run_dir: str) -> dict:
    """사용이 끝난 TEMP 실행 폴더를 바로 지웁니다. 이 프로젝트의 runs/ 아래 실행 폴더만, 보관 표시·상태 파일 참조가 있으면 지우지 않습니다."""
    project = project.resolve()
    d = Path(os.path.abspath(Path(run_dir).expanduser()))
    meta = _run_meta(d)
    if meta is None or Path(meta.get("project") or "").resolve() != project:
        raise TempPathError("not_temp_run", f"이 프로젝트의 TEMP 실행 폴더가 아닙니다({RUN_META} 없음·다른 프로젝트): {d}")
    base = next((b for b in _project_bases(project) if _within(d, b / "runs")), None)
    if base is None:
        raise TempPathError("not_temp_run", f"TEMP 루트의 runs/ 아래 실행 폴더만 지웁니다(kept/·임의 경로 제외): {d}")
    if (d / KEEP_META).exists():
        raise TempPathError("temp_kept", "보관 표시(KEEP.json)가 있는 폴더입니다. 지우지 않습니다.")
    txt = _state_text(project)
    if str(d) in txt or os.path.relpath(d, project) in txt:
        raise TempPathError("temp_referenced", "상태 파일(build/design/change.json)이 이 폴더를 참조합니다. 지우지 않습니다.")
    r = safe_remove(project, d, base / "runs")
    log_cleanup(project, {"kind": "temp_release", "path": str(d), "bytes": r["bytes"], "failed": r["failed"]})
    return {"ok": not r["failed"], "released": str(d), "removed_files": r["removed_files"], "bytes_removed": r["bytes"], "failed": r["failed"],
            **({"note": "일부 파일을 지우지 못했습니다(다음 temp-clean에서 다시 시도)"} if r["failed"] else {})}


def clean(project: Path, apply: bool = False, days: int | None = None) -> dict:
    """보관 기한이 지난 고아 TEMP 실행 폴더 정리(기본: 목록만). 대상: 이 프로젝트 runs/ 아래, 마지막 활동 후 days일 지난 폴더.
    제외: 보관 표시(KEEP.json)·kept/ 폴더, 사용 중 표시(ACTIVE.json)의 프로세스가 살아 있는 폴더, 상태 파일이 참조하는 폴더."""
    project = project.resolve()
    sett = retention_settings(project)
    days = sett["temp_days"] if days is None else int(days)
    if days < 0:
        raise TempPathError("invalid_days", "--days는 0 이상입니다.")
    now_ts, txt = time.time(), _state_text(project)
    expired, kept, active, recent, referenced = [], 0, 0, 0, 0
    for base in _project_bases(project):
        kept += sum(1 for _ in (base / "kept").glob("*/*")) if (base / "kept").is_dir() else 0
        for d in sorted((base / "runs").glob("*/*")) if (base / "runs").is_dir() else []:
            if not d.is_dir() or d.is_symlink() or _run_meta(d) is None:
                continue
            if (d / KEEP_META).exists():
                kept += 1
                continue
            try:
                act = json.loads((d / ACTIVE_META).read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                act = None
            if isinstance(act, dict) and pid_alive(act.get("pid")):
                active += 1
                continue
            if str(d) in txt or os.path.relpath(d, project) in txt:
                referenced += 1
                continue
            idle = now_ts - last_activity(d)
            if idle < max(days * 86400, GRACE_SECONDS):
                recent += 1
                continue
            expired.append((base, d, idle))
    out = {"ok": True, "applied": bool(apply), "retention_days": days, "expired": [str(d) for _, d, _ in expired][:200],
           "expired_count": len(expired), "bytes_expired": sum(tree_size(d) for _, d, _ in expired),
           "kept_marked": kept, "active": active, "recent": recent, "referenced": referenced, "removed": 0, "bytes_removed": 0, "failed": []}
    if apply and expired:
        res = merge_results([safe_remove(project, d, b / "runs") for b, d, _ in expired])
        out.update(removed=sum(1 for _, d, _ in expired if not d.exists()), bytes_removed=res["bytes"], failed=res["failed"][:50])
        log_cleanup(project, {"kind": "temp_clean", "removed": out["removed"], "bytes": res["bytes"], "days": days, "failed": res["failed"][:20]})
    elif not apply:
        out["next"] = "목록을 확인한 뒤 temp-clean --apply로 정리합니다(보관 표시·사용 중·참조된 폴더는 대상이 아님)"
    return out


def clean_cli(project: Path, apply: bool, days: int | None, release_dir: str | None) -> dict:
    if release_dir:
        return release(project, release_dir)
    return clean(project, apply=apply, days=days)


# ---------------------------------------------------------------- 이관 보관소(공식 경량화 이관의 원본 보존·복구)
# 이관 원본은 TEMP 보관 표시(KEEP.json) 폴더에 MANIFEST.json(파일별 sha256)과 함께 복사합니다. 자동 정리(temp-clean) 대상이 아닙니다.
# 보관본 삭제(archive_release)는 모든 원본을 Git HEAD에서 같은 SHA-256으로 복구할 수 있을 때만 허용합니다(기간만으로 지우지 않음).
ARCHIVE_PURPOSE = "state-compaction"
ARCHIVE_FORMAT = "ai-workflow-compaction-archive/v1"
ARCHIVE_MANIFEST = "MANIFEST.json"


def _sha_file(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def atomic_write_bytes(p: Path, data: bytes) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(f".{p.name}.{uuid.uuid4().hex[:8]}.tmp")
    tmp.write_bytes(data)
    os.replace(tmp, p)


def archive_create(project: Path, rels: list[str], note: str, meta: dict) -> dict:
    """원본 파일들을 보관소에 복사하고 manifest를 씁니다(복사본 해시 = 원본 해시 확인). 실패하면 TempPathError."""
    project = Path(project).resolve()
    run = create_run(project, ARCHIVE_PURPOSE, keep=True, note=note or "state compaction archive")
    d = Path(run["temp_dir"])
    files = {}
    for rel in rels:
        src = project / rel
        if not src.is_file() or src.is_symlink():
            raise TempPathError("archive_source_missing", f"보관할 원본이 없습니다: {rel}")
        dst = d / "files" / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        data = src.read_bytes()
        dst.write_bytes(data)
        h = hashlib.sha256(data).hexdigest()
        if _sha_file(dst) != h:
            raise TempPathError("archive_copy_mismatch", f"보관 사본의 해시가 원본과 다릅니다: {rel}")
        files[rel] = {"sha256": h, "bytes": len(data)}
    man = {"format": ARCHIVE_FORMAT, "project": str(project), "created_at": _now(), "note": note, "files": files, **meta}
    raw = (json.dumps(man, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    (d / ARCHIVE_MANIFEST).write_bytes(raw)
    return {"location": str(d), "manifest_sha256": hashlib.sha256(raw).hexdigest(), "files": files}


def archive_read(project: Path, location: str, manifest_sha256: str | None = None) -> dict:
    """보관소 manifest와 사본을 확인합니다. → {ok, manifest, problems}."""
    d = Path(location).expanduser()
    try:
        raw = (d / ARCHIVE_MANIFEST).read_bytes()
        man = json.loads(raw.decode("utf-8"))
    except (OSError, ValueError) as e:
        return {"ok": False, "manifest": None, "problems": [f"manifest를 읽을 수 없습니다: {e}"]}
    probs = []
    if man.get("format") != ARCHIVE_FORMAT or Path(man.get("project") or "").resolve() != Path(project).resolve():
        probs.append("이 프로젝트의 이관 보관소가 아닙니다")
    if manifest_sha256 and hashlib.sha256(raw).hexdigest() != manifest_sha256:
        probs.append("manifest 해시가 기록과 다릅니다")
    for rel, f in (man.get("files") or {}).items():
        p = d / "files" / rel
        if not p.is_file():
            probs.append(f"보관 사본이 없습니다: {rel}")
        elif _sha_file(p) != f.get("sha256"):
            probs.append(f"보관 사본의 해시가 manifest와 다릅니다: {rel}")
    return {"ok": not probs, "manifest": man, "problems": probs, "manifest_sha256": hashlib.sha256(raw).hexdigest()}


def archive_restore_files(project: Path, location: str, rels: list[str] | None = None) -> list[str]:
    """보관 사본을 원래 위치에 원자적으로 되돌립니다(manifest 확인 후). → 되돌린 경로."""
    chk = archive_read(project, location)
    if not chk["ok"]:
        raise TempPathError("archive_invalid", "; ".join(chk["problems"][:5]))
    out = []
    for rel in rels if rels is not None else list(chk["manifest"]["files"]):
        atomic_write_bytes(Path(project) / rel, (Path(location) / "files" / rel).read_bytes())
        out.append(rel)
    return out


def git_head_sha256(project: Path, rel: str) -> str | None:
    """Git HEAD에 커밋된 파일 내용의 SHA-256(없으면 None)."""
    try:
        p = subprocess.run(["git", "-C", str(project), "show", f"HEAD:{rel}"], capture_output=True, timeout=120)
    except (OSError, subprocess.SubprocessError):
        return None
    return hashlib.sha256(p.stdout).hexdigest() if p.returncode == 0 else None


def archive_recoverability(project: Path, location: str) -> dict:
    """보관 원본마다 Git HEAD에서 같은 SHA-256으로 복구할 수 있는지. 해시 목록만 있는 것과 원본을 실제로 검증할 수 있는 것을 구분합니다."""
    chk = archive_read(project, location)
    files = (chk.get("manifest") or {}).get("files") or {}
    rec = {rel: git_head_sha256(project, rel) == f.get("sha256") for rel, f in files.items()}
    return {"ok": chk["ok"], "problems": chk["problems"], "git_recoverable": sorted(k for k, v in rec.items() if v),
            "archive_only": sorted(k for k, v in rec.items() if not v), "all_git_recoverable": bool(rec) and all(rec.values())}


def archive_release(project: Path, location: str) -> dict:
    """보관소 삭제: 모든 원본이 Git HEAD에서 같은 SHA-256으로 복구될 때만. 아니면 지우지 않습니다(기간만으로 삭제하지 않음)."""
    project = Path(project).resolve()
    r = archive_recoverability(project, location)
    if not r["ok"]:
        raise TempPathError("archive_invalid", "; ".join(r["problems"][:5]))
    if not r["all_git_recoverable"]:
        raise TempPathError("archive_not_recoverable", "Git HEAD에서 같은 원본을 복구할 수 없는 파일이 있어 보관소를 지우지 않습니다: "
                            + ", ".join(r["archive_only"][:10]))
    d = Path(os.path.abspath(Path(location).expanduser()))
    base = next((b for b in _project_bases(project) if _within(d, b / "kept")), None)
    if base is None:
        raise TempPathError("not_archive", f"이 프로젝트 TEMP 보관(kept/) 폴더가 아닙니다: {d}")
    res = safe_remove(project, d, base / "kept")
    log_cleanup(project, {"kind": "compaction_archive_release", "path": str(d), "bytes": res["bytes"], "failed": res["failed"][:20]})
    return {"ok": not res["failed"], "released": str(d), "bytes_removed": res["bytes"], "failed": res["failed"],
            "git_recoverable": r["git_recoverable"]}


def archives(project: Path) -> list[dict]:
    """이 프로젝트의 이관 보관소 목록(복구 가능성 포함)."""
    out = []
    for base in _project_bases(Path(project).resolve()):
        for d in sorted((base / "kept" / ARCHIVE_PURPOSE).glob("*")) if (base / "kept" / ARCHIVE_PURPOSE).is_dir() else []:
            if (d / ARCHIVE_MANIFEST).is_file():
                r = archive_recoverability(project, str(d))
                man = archive_read(project, str(d)).get("manifest") or {}
                out.append({"location": str(d), "engine": man.get("engine"), "created_at": man.get("created_at"),
                            "files": len(man.get("files") or {}), "bytes": tree_size(d), "ok": r["ok"],
                            "all_git_recoverable": r["all_git_recoverable"], "archive_only": r["archive_only"][:10]})
    return out
