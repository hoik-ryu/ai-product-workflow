"""권장 ignore 블록(docs/policies/gitignore.recommended) 확인·제안·적용(엔진 관리 블록만).

- 기본은 dry-run: 프로젝트 .gitignore의 엔진 관리 블록(시작·끝 표식 사이)과 권장 블록의 차이, 그 차이가 만드는 영향
  (새로 제외되는 미추적 파일, 다시 보이게 될 수 있는 파일, 승인 근거 report.json·measure-spec.json의 추적 상태)을 보여 줍니다.
- --apply --note: 표식 사이만 바꿉니다(블록 밖 사용자 규칙은 바이트 그대로). 적용 전후 세 엔진 판정 스냅샷이 다르거나,
  사용자 규칙이 바뀌었거나, 제품 파일이 새로 제외되면 원래 .gitignore로 되돌리고 거부합니다.
  dry-run의 제외 예측(newly_ignored)은 근사입니다. 적용 때는 실제 Git 기준(적용 전후 `git ls-files -o --exclude-standard`)으로
  새로 숨겨진 미추적 파일을 다시 확인합니다(사용자 ! 예외·하위 .gitignore 포함). 생성 경로가 아닌 파일이 숨겨지면 되돌립니다.
- 기존 프로젝트에 자동 적용하지 않습니다(다른 명령이 부르지 않음). 이미 추적 중인 파일은 ignore와 무관하게 계속 추적됩니다.
"""
from __future__ import annotations

import difflib
import os
import re
import subprocess
import tempfile
from pathlib import Path

import pd_temp as TP

START = re.compile(r"^# >>> ai-product-workflow recommended (v\d+) >>>\s*$")
END = re.compile(r"^# <<< ai-product-workflow recommended (v\d+) <<<\s*$")
REL = ".gitignore"


def recommended() -> tuple[str, str]:
    f = Path(__file__).resolve().parents[3] / "docs/policies/gitignore.recommended"
    try:
        text = f.read_text(encoding="utf-8")
    except OSError as e:
        raise TP.TempPathError("recommended_unavailable", f"권장 블록 파일을 읽을 수 없습니다: {type(e).__name__}")
    lines = text.rstrip("\n").split("\n")
    m = START.match(lines[0]) if lines else None
    if not m or not END.match(lines[-1]):
        raise TP.TempPathError("recommended_invalid", "권장 블록에 시작·끝 표식이 없습니다.")
    return m.group(1), "\n".join(lines) + "\n"


def split_managed(text: str) -> dict:
    """.gitignore → {before, block, after, version, problems}. 블록이 없으면 block=None."""
    lines = text.split("\n")
    starts = [i for i, x in enumerate(lines) if START.match(x)]
    ends = [i for i, x in enumerate(lines) if END.match(x)]
    if not starts and not ends:
        return {"before": text, "block": None, "after": "", "version": None, "problems": []}
    if len(starts) != 1 or len(ends) != 1 or ends[0] < starts[0]:
        return {"before": text, "block": None, "after": "", "version": None,
                "problems": [f"엔진 관리 블록 표식이 올바르지 않습니다(시작 {len(starts)}개·끝 {len(ends)}개). 직접 정리한 뒤 다시 실행합니다."]}
    s, e = starts[0], ends[0]
    return {"before": "\n".join(lines[:s]) + ("\n" if s else ""), "block": "\n".join(lines[s:e + 1]) + "\n",
            "after": "\n".join(lines[e + 1:]), "version": START.match(lines[s]).group(1), "problems": []}


def _git_lines(project: Path, *args) -> list[str]:
    r = subprocess.run(["git", *args], cwd=project, capture_output=True, text=True, timeout=300)
    if r.returncode != 0:
        raise TP.TempPathError("git_failed", f"git {args[0]} 실패: {r.stderr.strip()[:200]}")
    return [x for x in r.stdout.splitlines() if x]


def _matched(project: Path, block: str | None) -> set[str]:
    """블록 규칙만으로 제외되는 미추적 파일(근사: 블록 밖 사용자 규칙의 ! 예외는 고려하지 않음)."""
    if not block:
        return set()
    with tempfile.NamedTemporaryFile("w", suffix=".gitignore", delete=False, encoding="utf-8") as fh:
        fh.write(block)
        tmp = fh.name
    try:
        return set(_git_lines(project, "ls-files", "-o", "-i", f"--exclude-from={tmp}"))
    finally:
        os.unlink(tmp)


def required_evidence(project: Path) -> dict:
    """design.json이 가리키는 CR 증거(report.json·measure-spec.json)의 추적 상태: {tracked, untracked, ignored_untracked}."""
    import json
    import pd_screens as SCR
    try:
        st = json.loads((project / ".ai-workflow/design.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"tracked": [], "untracked": [], "ignored_untracked": []}
    ig = SCR.evidence_integrity(project, st)
    paths = sorted({str((project / SCR.CHANGES_REL / e["cr"] / "runs" / e["run_id"] / n).relative_to(project)) for e in ig["entries"]
                    for n in (SCR.MS.REPORT_NAME, SCR.MS.SPEC_NAME) if (project / SCR.CHANGES_REL / e["cr"] / "runs" / e["run_id"] / n).is_file()})
    tracked = set(_git_lines(project, "ls-files", "-c", "--", *paths)) if paths else set()
    ign = set(_git_lines(project, "ls-files", "-o", "-i", "--exclude-standard", "--", *paths)) if paths else set()
    return {"tracked": sorted(tracked), "untracked": sorted(set(paths) - tracked - ign), "ignored_untracked": sorted(ign)}


def plan(project: Path) -> dict:
    project = Path(project).resolve()
    ver, rec = recommended()
    p = project / REL
    try:
        cur = p.read_text(encoding="utf-8") if p.exists() else ""
    except (OSError, UnicodeDecodeError) as e:
        raise TP.TempPathError("gitignore_unreadable", f".gitignore를 읽을 수 없습니다: {type(e).__name__}")
    sp = split_managed(cur)
    out = {"ok": not sp["problems"], "recommended_version": ver, "current_version": sp["version"], "problems": sp["problems"],
           "change": False, "diff": [], "newly_ignored": [], "newly_ignored_product": [], "may_become_visible": []}
    if sp["problems"]:
        return out
    if sp["block"] is None:
        new = cur + ("" if cur == "" or cur.endswith("\n") else "\n") + ("\n" if cur.strip() else "") + rec
    else:
        new = sp["before"] + rec + sp["after"]
    out["change"] = new != cur
    if not out["change"]:
        out["required_evidence"] = required_evidence(project)
        return out
    out["diff"] = list(difflib.unified_diff((sp["block"] or "").splitlines(), rec.splitlines(), "managed-block(current)", "managed-block(recommended)", lineterm=""))[:200]
    visible = set(_git_lines(project, "ls-files", "-o", "--exclude-standard"))
    new_m, old_m = _matched(project, rec), _matched(project, sp["block"])
    newly = sorted(visible & new_m)
    out["newly_ignored"] = newly[:200]
    out["newly_ignored_product"] = [f for f in newly if not TP.is_generated(f)][:200]
    out["may_become_visible"] = sorted(old_m - new_m)[:200]
    out["required_evidence"] = required_evidence(project)
    out["_new_text"] = new
    out["_cur_text"] = cur
    return out


def apply(project: Path, note: str) -> dict:
    project = Path(project).resolve()
    pl = plan(project)
    new, cur = pl.pop("_new_text", None), pl.pop("_cur_text", None)
    if not pl["ok"]:
        return pl | {"applied": False, "error": "gitignore_block_invalid"}
    if not pl["change"]:
        return pl | {"applied": False, "next": "권장 블록과 같습니다(반복 실행 안전)."}
    if pl["newly_ignored_product"]:
        return pl | {"ok": False, "applied": False, "error": "would_hide_product",
                     "message": "권장 블록을 적용하면 미추적 제품 파일이 Git에서 제외됩니다. 파일을 커밋하거나 규칙을 확인한 뒤 다시 실행합니다."}
    before = TP.judgment_all(project)
    visible0 = set(_git_lines(project, "ls-files", "-o", "--exclude-standard"))  # 실제 Git 기준(근사 아님)
    p = project / REL
    existed = p.exists()
    TP.atomic_write_bytes(p, new.encode("utf-8"))
    problems = []
    try:
        after = TP.judgment_all(project)
        problems += TP.judgment_diff(before, after)
        hidden = sorted(f for f in visible0 - set(_git_lines(project, "ls-files", "-o", "--exclude-standard"))
                        if (project / f).exists() and not TP.is_generated(f))
        if hidden:
            problems.append(f"미추적 제품 파일이 Git에서 새로 제외됩니다(실제 Git 기준): {', '.join(hidden[:10])}")
        sa, sb_ = split_managed(cur), split_managed(p.read_text(encoding="utf-8"))
        if (sa["before"], sa["after"]) != (sb_["before"], sb_["after"]) and sa["block"] is not None:
            problems.append("블록 밖 사용자 규칙이 바뀌었습니다")
        req = required_evidence(project)
        if req["ignored_untracked"]:
            problems.append(f"승인 근거가 Git에서 제외됩니다: {', '.join(req['ignored_untracked'][:5])}")
    except Exception as e:  # noqa: BLE001 — 확인 실패도 되돌림
        problems.append(f"적용 후 확인 실패: {type(e).__name__}: {e}"[:300])
    if problems:
        if existed:
            TP.atomic_write_bytes(p, cur.encode("utf-8"))
        else:
            p.unlink(missing_ok=True)
        return pl | {"ok": False, "applied": False, "rolled_back": True, "error": "gitignore_apply_rolled_back", "problems": problems[:40]}
    TP.log_cleanup(project, {"kind": "gitignore_managed_block", "from": pl["current_version"], "to": pl["recommended_version"], "note": note[:300]})
    return pl | {"applied": True, "required_evidence": required_evidence(project)}
