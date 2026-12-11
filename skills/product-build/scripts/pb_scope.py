"""/product-build 검증 범위 분류·고정(scope_basis, pb-scope/v2) — docs/policies/artifact-retention.md v4 §8.

책임 분리
- freshness(이 모듈 + product_build.freshness): 제품 코드·테스트·계약 범위·실제 의존성의 변경
- evidence integrity(product-design evidence_integrity·각 엔진 승인 체인): 승인·제출 근거 파일의 해시·역할
- artifact retention(pb_temp/pd_temp·정리 명령): 생성 산출물·보관소의 생성·정리·복구

범위 항목 분류(경로의 역할·소비 관계 기준, 프로젝트·배치별 예외 없음)
- generated   : 엔진 생성 산출물(pb_temp.GENERATED_PATTERNS). 존재·부재·이동·복원 모두 freshness와 무관
- product     : 계획 paths.allow·shared에 명시된 경로, AC 테스트 파일(case_files), 그 밖의 분류되지 않은 모든 경로(보수적 기본값 —
                계획 밖 제출 제품 변경·계약·UI Plan·테스트 설정·상태 파일 포함). 내용·존재(삭제 포함)·구성원(추가·이동)을 비교
- scope_rule  : Git ignore 규칙 파일(.gitignore). 계획에 명시되지 않은 경우만. 내용이 아니라 효과(제품 구성원 변화·제품 파일 숨김)로 판단
- engine_record: 다른 엔진이 소유하고 독립 무결성 검사로 보호되는 기록(ENGINE_RECORDS 표). 계획에 명시되지 않은 경우만

고정(scope_basis)
- 새 검증: 검증 시점의 product 범위를 기록하고 scope_tree = product 범위 해시(native)
- 기존 검증: 기존 방식(legacy freshness)으로 지금 유효함을 증명한 경우에만 이관(migrated). 기존 scope_tree 값(승인·EM·UI 연결 키)은 그대로 두고,
  product 범위가 고정 시점과 같을 때만 그 값을 현재 범위 키로 돌려줍니다. 무효였던 검증은 고정하지 않습니다(이관으로 유효해지지 않음).
- 고정 뒤에도 새 제품 파일(계획 패턴 안 추가·이동)·삭제·내용·의존성·계획 변경·Git에서 숨겨진 제품 파일은 무효로 판정합니다.
"""
from __future__ import annotations

import re
import subprocess
from pathlib import Path

from pb_core import digest, now, sha_file
from pb_exec import in_patterns
import pb_temp as TP
import pb_verify as PV

FORMAT = "pb-scope/v2"
CLASSES = ("product", "scope_rule", "engine_record", "generated")
# 다른 엔진 기록 중 독립 무결성 검사로 보호되고 Build 검증 입력이 아닌 것(명시 목록 — 여기 없는 .ai-workflow 경로는 product로 보수 처리)
ENGINE_RECORDS = (
    {"pattern": r"^\.ai-workflow/changes/[^/]+/runs/[^/]+/(?:report|measure-spec)\.json$", "owner": "product-design",
     "integrity": "evidence_integrity(승인·제출 참조 해시) + 승인 체인; 참조 없는 실행은 artifact-clean 보존 규칙",
     "why": "CR 화면 검증 기록. Build 테스트·코드가 읽지 않음(배치 실행 중 다른 엔진이 만들어 제출 기록에 섞일 수 있음)"},
)
ENGINE_RECORD_RES = tuple(re.compile(x["pattern"]) for x in ENGINE_RECORDS)
SCOPE_RULE_NAMES = (".gitignore",)


def classify(rel: str, pats: list[str], case_files: list[str] | tuple = ()) -> str:
    if TP.is_generated(rel):
        return "generated"
    if in_patterns(rel, pats) or rel in case_files:
        return "product"  # 계획·AC 테스트에 명시된 경로는 무엇이든 제품 입력
    if rel.rsplit("/", 1)[-1] in SCOPE_RULE_NAMES:
        return "scope_rule"
    if any(r.match(rel) for r in ENGINE_RECORD_RES):
        return "engine_record"
    return "product"  # 분류되지 않은 경로: 기존 보호 유지


def _pats(plan_batch: dict | None) -> list[str]:
    paths = (plan_batch or {}).get("paths") or {}
    return list(paths.get("allow") or []) + list(paths.get("shared") or [])


def _candidates(project: Path, prof: dict, plan_batch: dict | None) -> list[str]:
    """계획 패턴에 맞는 지금 파일(추적 + ignore되지 않은 새 파일). legacy 범위의 첫 항과 같은 계산."""
    pats = _pats(plan_batch)
    return [f for f in PV.tracked_files(project, list(prof["paths"].get("exclude") or [])) if in_patterns(f, pats)]


def split(project: Path, prof: dict, plan_batch: dict | None, batch: dict, case_files: list[str]) -> dict:
    """legacy 범위(batch_scope_files)를 분류합니다. → {class: [경로]} + extras(계획 패턴 밖에서 범위에 들어온 product 경로)."""
    pats = _pats(plan_batch)
    legacy = PV.batch_scope_files(project, prof, plan_batch or {}, batch, case_files)
    out = {c: [] for c in CLASSES}
    for f in legacy:
        out[classify(f, pats, case_files)].append(f)
    cand = set(f for f in _candidates(project, prof, plan_batch) if classify(f, pats, case_files) == "product")
    out["extras"] = sorted(set(out["product"]) - cand)
    return out


def basis(v: dict) -> dict | None:
    b = (v or {}).get("scope_basis")
    return b if isinstance(b, dict) and b.get("format") == FORMAT else None


def product_now(project: Path, prof: dict, plan_batch: dict | None, sb: dict) -> list[str]:
    """고정 범위 기준의 지금 product 범위: 계획 패턴에 맞는 지금 파일(분류 product) ∪ 고정된 extras(계획 밖 제출 제품 파일·AC 테스트)."""
    pats = _pats(plan_batch)
    case = sb.get("case_files") or []
    cur = {f for f in _candidates(project, prof, plan_batch) if classify(f, pats, case) == "product"}
    return sorted(cur | set(sb.get("extras") or []))


def _git_lines(project: Path, *args, stdin: str | None = None) -> list[str] | None:
    try:
        p = subprocess.run(["git", "-C", str(project), *args], input=stdin, capture_output=True, text=True, timeout=120)
    except (OSError, subprocess.SubprocessError):
        return None
    if p.returncode not in (0, 1):
        return None
    return [x for x in p.stdout.splitlines() if x]


def hidden_products(project: Path, files: list[str]) -> list[str] | None:
    """범위의 product 파일 중 Git이 추적하지 않으면서 ignore 규칙에 걸리는 것(커밋되지 않아 검증 상태를 재현할 수 없음). 확인 실패면 None."""
    tracked = _git_lines(project, "ls-files", "-c", "--", *files) if files else []
    if tracked is None:
        return None
    untracked = sorted(set(files) - set(tracked))
    if not untracked:
        return []
    ign = _git_lines(project, "check-ignore", "--stdin", stdin="\n".join(untracked) + "\n")
    return None if ign is None else sorted(ign)


def scope_problem(project: Path, prof: dict, plan_batch: dict | None, v: dict) -> str | None:
    """고정 범위(scope_basis) 기준 무효 사유. None이면 범위 유효(의존성은 product_build.freshness가 scope_basis.deps로 확인)."""
    sb = basis(v)
    files = product_now(project, prof, plan_batch, sb)
    if PV.tree_hash(project, files) != sb["product_tree"]:
        return "검증 이후 배치 범위의 제품 코드·테스트가 바뀌었습니다(내용·삭제·새 파일·이동)"
    hid = hidden_products(project, files)
    if hid is None:
        return "Git 상태를 확인할 수 없어 검증 범위를 확인하지 못했습니다"
    if hid:
        return f"검증 범위의 제품 파일이 Git ignore 규칙으로 숨겨졌습니다(커밋되지 않음): {', '.join(hid[:5])}"
    return None


def deps_now(project: Path, prof: dict, plan_batch: dict | None, sb: dict) -> dict:
    """지금 product 범위에 영향을 주는 의존성 파일(새로 생긴 의존성 파일 포함) → 해시. scope_basis.deps와 비교합니다."""
    return PV.deps_affecting(PV.deps_tree(project, prof), product_now(project, prof, plan_batch, sb))


def scope_key(project: Path, prof: dict, plan_batch: dict | None, b: dict, case_files: list[str] | None = None) -> str:
    """현재 범위 키(검증 기록 scope_tree와 비교·승인·재검증 재사용이 쓰는 값). 범위가 고정된 검증은 고정 범위로,
    migrated는 product 범위가 고정 시점과 같을 때만 기존 값(legacy_scope_tree)을 돌려줍니다. 고정 안 된 검증은 기존 계산 그대로."""
    v = b.get("verification") or {}
    sb = basis(v)
    if sb is None:
        cf = v.get("case_files", []) if case_files is None else case_files
        return PV.tree_hash(project, PV.batch_scope_files(project, prof, plan_batch or {}, b, cf))
    cur = PV.tree_hash(project, product_now(project, prof, plan_batch, sb))
    if sb.get("method") == "migrated":
        return sb["legacy_scope_tree"] if cur == sb["product_tree"] else "changed:" + cur
    return cur


def em_scope(project: Path, prof: dict, plan_batch: dict | None, b: dict) -> str:
    """수동 증거(EM) 범위 키: 기존 계산은 case_files 없이 범위 해시. 고정된 검증은 product 범위가 같을 때 고정 시점의 EM 키."""
    sb = basis((b.get("verification") or {}))
    if sb is None:
        return PV.tree_hash(project, PV.batch_scope_files(project, prof, plan_batch or {}, b, []))
    cur = PV.tree_hash(project, product_now(project, prof, plan_batch, sb))
    if sb.get("method") == "migrated":
        return sb["legacy_em_scope"] if cur == sb["product_tree"] else "changed:" + cur
    return cur


def identity(v: dict) -> str | None:
    """두 검증이 같은 제품 범위 상태인지 비교하는 값(재검증 뒤 승인 유지 판단): 고정 범위면 product 해시, 아니면 scope_tree."""
    sb = basis(v)
    return sb["product_tree"] if sb else (v or {}).get("scope_tree")


def make_basis(project: Path, prof: dict, plan_batch: dict | None, b: dict, case_files: list[str], method: str,
               deps_at_verify: dict | None = None) -> tuple[dict, str, dict]:
    """범위 고정 기록을 만듭니다. → (scope_basis, product_tree, deps). native는 검증 시점(run deps_tree) 의존성,
    migrated는 고정 시점에 다시 계산한 의존성(증명 단계에서 기존 기록과 같음을 확인)."""
    sp = split(project, prof, plan_batch, b, case_files)
    product = sp["product"]
    tree = PV.tree_hash(project, product)
    deps = PV.deps_affecting(deps_at_verify if deps_at_verify is not None else PV.deps_tree(project, prof), product)
    sb = {"format": FORMAT, "method": method, "at": now(), "product_tree": tree, "product_count": len(product),
          "extras": sp["extras"], "case_files": sorted(case_files), "patterns_digest": digest(_pats(plan_batch)),
          "deps": deps, "scope_rules": {f: sha_file(project / f) for f in sp["scope_rule"]},
          "detached": {"generated": len(sp["generated"]), "engine_record": len(sp["engine_record"]), "scope_rule": len(sp["scope_rule"]),
                       "digest": digest({c: [[f, sha_file(project / f) or "deleted"] for f in sp[c]] for c in ("generated", "engine_record", "scope_rule")})}}
    return sb, tree, deps


def warnings(project: Path, prof: dict, plan_batch: dict | None, v: dict) -> list[str]:
    """무효 사유는 아니지만 알릴 것: 범위를 바꾸지 않은 ignore 규칙 변경, 추적 중 제품 파일에 걸린 ignore 규칙."""
    sb = basis(v)
    if sb is None:
        return []
    out = []
    changed = [f for f, h in (sb.get("scope_rules") or {}).items() if sha_file(project / f) != h]
    if changed:
        out.append(f"ignore 규칙이 바뀌었지만 검증 범위는 그대로입니다: {', '.join(changed[:5])}")
    files = product_now(project, prof, plan_batch, sb)
    ign = _git_lines(project, "ls-files", "-c", "-i", "--exclude-standard", "--", *files) if files else []
    if ign:
        out.append(f"추적 중인 제품 파일에 ignore 규칙이 걸립니다(커밋에는 계속 포함): {', '.join(ign[:5])}")
    return out


def scope_judgment(project: Path, prof: dict, plan_batch: dict | None, b: dict) -> dict:
    """판정 스냅샷용 범위 요약: 현재 범위 키·EM 키·제품 범위 해시(분류 기준). 이관 전후 의미가 같으면 값도 같습니다."""
    v = b.get("verification") or {}
    sb = basis(v)
    if sb is None:
        sp = split(project, prof, plan_batch, b, v.get("case_files", []))
        prod = PV.tree_hash(project, sp["product"])
    else:
        prod = PV.tree_hash(project, product_now(project, prof, plan_batch, sb))
    return {"key": scope_key(project, prof, plan_batch, b), "em_key": em_scope(project, prof, plan_batch, b) if b.get("manual_evidence") else None,
            "product_tree_now": prod}
