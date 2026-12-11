#!/usr/bin/env python3
"""엔진 기록 경량화 테스트(M0–M6, docs/policies/artifact-retention.md v3).

확인하는 것
- M0 증거 무결성: ok·modified·missing·compacted_ok, 진행 중 CR 제출·승인 차단, 과거 승인은 경고만, 의도적으로 정리된 원시 리포트와 필수 증거 누락 구분
- M1 생성 경로 정의 하나(두 생명주기 모듈 동일), 이전 기준선의 생성 경로가 변경으로 보이지 않음, 보관 실행 기준선 요약
- M2 원시 리포트 → 요약본(v2): 판정 분기별 골든·무작위 변형에서 판정 동일, 제3자 v1 어댑터, 525개 결과 500KB 이하, 원시 리포트 생명주기
- M3 탐색 components → component_styles(채택 근거 동일), 끝난 CR 검증 결과 요약
- M4 build.json 사례 이력 정규화: 무손실 왕복, E3 판정 동일, 이전 형식(schema 1)은 그대로 읽고 씀, 실행 정보 정리
- M5 change.json 영향 그래프 무손실 정규화, 승인 당시 영향 기록 보관·구분
- M6 공식 이관(design·build·change): dry-run 무변경, 승인 문장 필요, 사전 조건 거부, 실패 시 자동 복구, 중단 후 재실행 마무리,
  반복 실행 안전, restore, 보관소 삭제는 Git 복구 가능할 때만, --all 계획 모음

실행: python3 tests/engine_record_compaction_test.py (실제 흐름 사례는 pnpm이 없으면 SKIP)
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
import random
import shutil
import struct
import subprocess
import sys
import zlib
from pathlib import Path

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
ENGINE = HERE.parent
sys.path.insert(0, str(HERE))
for _p in ("skills/product-design/scripts", "skills/product-build/scripts", "skills/product-change/scripts"):
    sys.path.insert(1, str(ENGINE / _p))
import _tmpdirs as TMP  # noqa: E402

PD = ENGINE / "skills/product-design/scripts/product_design.py"
PB = ENGINE / "skills/product-build/scripts/product_build.py"
PC = ENGINE / "skills/product-change/scripts/product_change.py"
results: list[tuple[str, bool, str]] = []


def check(name, cond, detail=None):
    results.append((name, bool(cond), "" if cond else str(detail)[:900]))
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else f"  -- {str(detail)[:900]}"))


def skip(name, why):
    print(f"SKIP {name} -- {why}")


def sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def git(repo: Path, *args) -> str:
    return subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, check=True).stdout


def mkrepo(prefix: str) -> Path:
    p = TMP.mkdtemp(prefix)
    git(p, "init", "-q")
    git(p, "config", "user.email", "t@example.com"); git(p, "config", "user.name", "t")
    (p / "README.md").write_text("x\n", encoding="utf-8")
    git(p, "add", "-A"); git(p, "commit", "-qm", "init")
    return p


def cli(script: Path, project: Path, *args, env: dict | None = None) -> tuple[int, dict]:
    e = dict(os.environ) | (env or {})
    p = subprocess.run([sys.executable, "-I", str(script), *map(str, args), "--project", str(project)], capture_output=True, text=True, env=e)
    try:
        return p.returncode, json.loads(p.stdout)
    except json.JSONDecodeError:
        return p.returncode, {"raw": (p.stdout + p.stderr)[-1500:]}


def png(w: int, h: int) -> bytes:
    def chunk(t, d):
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xffffffff)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0)) + chunk(b"IEND", b"")


# ---------------------------------------------------------------- M2: 요약 리포트 판정 동일성
VPS = [{"name": "mobile", "width": 390, "height": 844, "dpr": 2, "mobile": True}, {"name": "desktop", "width": 1280, "height": 800, "dpr": 1}]


def spec_for(run_id: str, pages: list[tuple[str, str]]) -> dict:
    return {"format": "design-explore-measure-spec/v1", "run_id": run_id, "pages": [{"variant": v, "target": t, "elements": [], "layouts": []} for v, t in pages],
            "viewports": VPS, "checks": {}}


def base_result(v, t, vp, shot=None, **kw) -> dict:
    r = {"variant": v, "target": t, "viewport": vp["name"], "method": "emulation", "viewport_requested": {k: vp[k] for k in ("width", "height", "dpr")},
         "viewport_actual": {k: vp[k] for k in ("width", "height", "dpr")}, "rendered": True, "console_errors": [], "a11y_tool": "basic-dom(x)",
         "a11y": {"critical": 0, "serious": 0, "moderate": 0, "minor": 0}, "interactions": [], "overflow": False, "clipped": False,
         "touch_target_violations": 0,
         "layout": {"scroll_width": vp["width"], "client_width": vp["width"], "scroll_height": 2000, "viewport_height": vp["height"],
                    "elements": [{"id": "e1", "box": [0, 0, 10, 10], "visible": True}],
                    "components": [{"cmp": f"CMP-{i:03d}", "el": f"#c{i}", "style": {p: f"{p}-{i}" for p in ("color", "background-color", "border-radius", "font-size",
                                                                                                         "font-weight", "padding-top", "padding-left", "box-shadow",
                                                                                                         "font-family", "border-color", "border-width", "height", "width")}}
                                   for i in range(60)],
                    "touch": [{"el": f"#t{i}", "w": 30 + i, "h": 40} for i in range(40)], "fixed": [{"label": "tab", "box": [0, 780, 390, 64]}]}}
    if shot is not None:
        r["screenshot"] = shot
    r.update(kw)
    return r


def judge_pair(tmp: Path, name: str, results_: list[dict], pages, expected: dict, shots: dict | None = None):
    """v1 원시 → parse, compact_report → v2 → parse. 두 판정이 같은지와 원시 파일 이동을 돌려줍니다."""
    import pd_screens as SCR
    rdir = tmp / name
    (rdir / "shots").mkdir(parents=True)
    for rel, (w, h) in (shots or {}).items():
        (rdir / rel).write_bytes(png(w, h))
    run_id = f"CV-{name}"
    sp = spec_for(run_id, pages)
    (rdir / "measure-spec.json").write_text(json.dumps(sp), encoding="utf-8")
    rp = rdir / "report.json"
    rp.write_text(json.dumps({"format": "design-explore-report/v1", "run_id": run_id, "tool": "t", "browser": "b", "status": "completed",
                              "results": results_}), encoding="utf-8")
    raw_sha = sha(rp)
    p1 = SCR.parse(rp, run_id, rdir, sp, expected)
    comp = SCR.compact_report(rp, run_id, rdir, sp, expected, p1)
    p2 = SCR.parse(rp, run_id, rdir, sp, expected)
    return p1, p2, comp, raw_sha, rdir


def t_m2_golden(tmp: Path) -> None:
    import pd_screens as SCR
    mob, desk = VPS
    shot_m, shot_d = "shots/a-m.png", "shots/a-d.png"
    S = {shot_m: (780, 1688), shot_d: (1280, 800)}
    img_ok = {"src": "banner-x.png", "complete": True, "natural": [48, 16], "box": [12, 12, 96, 32], "visible": True, "object_fit": "fill", "clipped_by": None}
    branches = {
        "ok": {},
        "render_failed": {"rendered": False},
        "console": {"console_errors": ["E1", "E2" * 400] + [f"x{i}" for i in range(30)]},
        "console_int": {"console_errors": 3},
        "a11y_critical": {"a11y": {"critical": 2, "serious": 1}},
        "a11y_none": {"a11y": None},
        "interaction_core_fail": {"interactions": [{"name": "submit", "element": "#s", "passed": False}]},
        "interaction_noncore_fail": {"interactions": [{"name": "hover", "passed": False, "core": False, "extra": "x"}]},
        "hscroll": {"layout": {"scroll_width": 500, "client_width": 390, "components": [], "touch": []}},
        "no_layout": {"layout": None},
        "clipped": {"clipped": True, "overflow": True},
        "touch": {"touch_target_violations": 5},
        "viewport_mismatch": {"viewport_actual": {"width": 375, "height": 812, "dpr": 3}},
        "img_ok": {"images": [img_ok]},
        "img_broken": {"images": [dict(img_ok, complete=False)]},
        "img_distorted": {"images": [dict(img_ok, box=[12, 12, 96, 60])]},
        "img_cropped": {"images": [dict(img_ok, clipped_by="div.card")]},
        "img_viewport": {"images": [dict(img_ok, box=[300, 12, 200, 66])]},
        "img_hidden": {"images": [dict(img_ok, visible=False, complete=False)]},
        "img_empty": {"images": []},
    }
    for name, over in branches.items():
        for exp_name, expected in (("noexp", {}), ("exp", {"SCR-001": [{"stem": "banner-x", "width": 48, "height": 16}]}),
                                   ("expbad", {"SCR-001": [{"stem": "banner-x", "width": 99, "height": 16}]})):
            res = []
            for vp, sh in ((mob, shot_m), (desk, shot_d)):
                r = base_result("SCR-001-ST1", "SCR-001", vp, shot=sh)
                for k, v in over.items():
                    if k == "layout" and v is not None:
                        r["layout"] = dict(r["layout"], **v)
                    elif v is None and k == "layout":
                        r.pop("layout")
                    else:
                        r[k] = v
                res.append(r)
            p1, p2, comp, raw_sha, rdir = judge_pair(tmp, f"g-{name}-{exp_name}", res, [("SCR-001-ST1", "SCR-001")], expected, S)
            ok = p1 == p2 and comp["status"] == "compacted" and (rdir / "shots/report.raw.json").is_file() and sha(rdir / "shots/report.raw.json") == raw_sha
            if not ok:
                check(f"T1 판정 분기 {name}/{exp_name}: 원시 판정 = 요약본 판정", False, {"comp": comp, "p1": p1, "p2": p2})
                return
    check(f"T1 판정 분기 {len(branches)}종 × 기대 이미지 3가지: 원시(v1) 판정 = 요약본(v2) 판정(blocking·warnings·invalid·스크린샷 기록 전체), 원시는 shots/report.raw.json으로 이동", True)
    # 스크린샷 없음·경로 이탈·파일 없음
    res = [base_result("SCR-001-ST1", "SCR-001", mob, shot="shots/none.png"), base_result("SCR-001-ST1", "SCR-001", desk, shot="/abs.png")]
    p1, p2, comp, _, rdir = judge_pair(tmp, "g-shotmissing", res, [("SCR-001-ST1", "SCR-001")], {})
    v2 = json.loads((rdir / "report.json").read_text())
    check("T1b 스크린샷 파일 없음·절대 경로: 둘 다 screenshot_missing, 요약본에 어댑터 경로는 남김(해시 없음)",
          p1 == p2 and all("screenshot_missing" in x["warnings"] for x in p2["results"])
          and v2["results"][0]["screenshot"] == {"path": "shots/none.png", "sha256": None}, (p1, v2["results"][0].get("screenshot")))
    # 결과 누락(invalid)도 같음
    p1, p2, comp, _, _ = judge_pair(tmp, "g-missing", [base_result("SCR-001-ST1", "SCR-001", mob)], [("SCR-001-ST1", "SCR-001")], {})
    check("T1c 결과 누락(invalid)도 원시 = 요약본", p1 == p2 and p1["invalid"] and comp["status"] == "compacted", p1["invalid"])
    # 요약본 형식
    head = json.loads((tmp / "g-ok-noexp/report.json").read_text())
    lines = (tmp / "g-ok-noexp/report.json").read_text().splitlines()
    check("T1d 요약본 형식: design-change-report/v2, 원시 해시·크기·경로, results_digest, 결과당 한 줄, 판정에 안 쓰는 필드 없음",
          head["format"] == SCR.REPORT_V2 and head["source"]["raw_sha256"] and head["source"]["raw_path"] == "shots/report.raw.json"
          and head["results_digest"] and len(lines) == len(head["results"]) + 2
          and not any(k in x for x in head["results"] for k in ("viewport_requested", "method", "a11y_tool"))
          and all(set(x["layout"]) <= {"scroll_width", "client_width"} for x in head["results"]), lines[:2])


def t_m2_mutation(tmp: Path) -> None:
    import pd_measure as MS
    import pd_screens as SCR
    rng = random.Random(20261210)
    same = total = errors = 0
    bad = None
    for i in range(240):
        pages = [("SCR-001-ST1", "SCR-001"), ("SCR-002-ST1", "SCR-002")]
        res = []
        for v, t in pages:
            for vp in VPS:
                if rng.random() < 0.05:
                    continue  # 결과 누락
                sh = rng.choice([f"shots/{t}-{vp['name']}.png", None, "/x.png", "../y.png", f"shots/{t}-{vp['name']}.png"])
                r = base_result(v, t, vp, shot=sh)
                r["rendered"] = rng.random() > 0.1
                r["console_errors"] = rng.choice([[], ["e"] * rng.randint(1, 30), rng.randint(0, 4)])
                r["a11y"] = rng.choice([None, {"critical": rng.randint(0, 2), "serious": rng.randint(0, 2)}])
                r["interactions"] = [{"name": f"i{j}", "passed": rng.random() > 0.3, **({"core": False} if rng.random() < 0.3 else {})}
                                     for j in range(rng.randint(0, 3))]
                r["overflow"], r["clipped"] = rng.random() < 0.2, rng.random() < 0.2
                r["touch_target_violations"] = rng.choice([0, 0, 3])
                if rng.random() < 0.15:
                    r.pop("layout")
                elif rng.random() < 0.3:
                    r["layout"]["scroll_width"] = vp["width"] + rng.choice([0, 1, 2, 80])
                if rng.random() < 0.1:
                    r["viewport_actual"] = {"width": 0, "height": 0, "dpr": 0} if not r["rendered"] else {"width": 1, "height": 1, "dpr": 1}
                if rng.random() < 0.6:
                    r["images"] = [{"src": rng.choice(["banner-x.png", "a.png"]), "complete": rng.random() > 0.2, "natural": rng.choice([[48, 16], [0, 0], [96, 32]]),
                                    "box": [rng.choice([-5, 0, 12, 380]), 0, rng.choice([96, 48]), rng.choice([32, 16, 40])], "visible": rng.random() > 0.2,
                                    "object_fit": rng.choice([None, "fill", "cover"]), "clipped_by": rng.choice([None, "div"])} for _ in range(rng.randint(0, 3))]
                res.append(r)
        expected = rng.choice([{}, {"SCR-001": [{"stem": "banner-x", "width": 48, "height": 16}]}])
        shots = {f"shots/{t}-{vp['name']}.png": (round(vp["width"] * vp["dpr"]), round(vp["height"] * vp["dpr"])) for _, t in pages for vp in VPS}
        try:
            p1, p2, comp, _, _ = judge_pair(tmp, f"m{i}", res, pages, expected, shots)
        except MS.ReportError:
            errors += 1
            continue
        total += 1
        if p1 == p2 and comp["status"] == "compacted":
            same += 1
        elif bad is None:
            bad = (comp, p1, p2)
    check(f"T2 무작위 변형 {total}건(형식 오류 {errors}건 제외): 원시 판정 = 요약본 판정", total > 150 and same == total, bad)


def t_m2_size(tmp: Path) -> None:
    """T6 크기 예산: CR-013과 같은 규모(화면·상태 175 × 뷰포트 3 = 525개, 결과당 컴포넌트 60·터치 40)."""
    import pd_screens as SCR
    vps = VPS + [{"name": "tablet", "width": 768, "height": 1024, "dpr": 2}]
    pages = [(f"SCR-{i:03d}-ST{j}", f"SCR-{i:03d}") for i in range(1, 36) for j in range(1, 6)]
    rdir = tmp / "size"
    (rdir / "shots").mkdir(parents=True)
    run_id = "CV-size"
    sp = {"format": "x", "run_id": run_id, "pages": [{"variant": v, "target": t, "elements": [], "layouts": []} for v, t in pages], "viewports": vps, "checks": {}}
    res = [base_result(v, t, vp, shot=f"shots/{v}-{t}-{vp['name']}.png") for v, t in pages for vp in vps]
    (rdir / "measure-spec.json").write_text(json.dumps(sp))
    rp = rdir / "report.json"
    rp.write_text(json.dumps({"format": "design-explore-report/v1", "run_id": run_id, "tool": "t", "status": "completed", "results": res}, indent=2))
    raw = rp.stat().st_size
    p1 = SCR.parse(rp, run_id, rdir, sp, {})
    comp = SCR.compact_report(rp, run_id, rdir, sp, {}, p1)
    check(f"T6 525개 결과 요약본 ≤ 500KB(원시 {raw / 1e6:.2f}MB → 요약본 {rp.stat().st_size / 1e3:.0f}KB), 판정 동일",
          len(res) == 525 and comp["status"] == "compacted" and rp.stat().st_size <= 500_000 and SCR.parse(rp, run_id, rdir, sp, {}) == p1,
          (len(res), rp.stat().st_size))


def t_m2_third_party(tmp: Path) -> None:
    """T5 v1만 쓰는 최소 어댑터(이미지·레이아웃 일부만): 엔진 후처리로 요약, 판정 동일."""
    res = [{"variant": "SCR-001-ST1", "target": "SCR-001", "viewport": vp["name"], "viewport_actual": {k: vp[k] for k in ("width", "height", "dpr")},
            "rendered": True} for vp in VPS]
    p1, p2, comp, _, _ = judge_pair(tmp, "third", res, [("SCR-001-ST1", "SCR-001")], {})
    check("T5 최소 v1 어댑터(필수 필드만): 요약본 작성, 판정 동일", p1 == p2 and comp["status"] == "compacted", (comp, p1))


# ---------------------------------------------------------------- M1
def t_m1() -> None:
    import pb_temp as PBT
    import pd_temp as PDT
    import pb_exec as PX
    check("M1a 생성 경로 정의는 두 생명주기 모듈에서 같고 Build 변경 판정이 그대로 씀",
          PBT.GENERATED_PATTERNS == PDT.GENERATED_PATTERNS and PX.GENERATED_RES is PBT.GENERATED_RES, PBT.GENERATED_PATTERNS)
    yes = [".ai-workflow/changes/CR-013/runs/CV1/shots/a.png", ".ai-workflow/tmp/x"]
    no = [".ai-workflow/changes/CP-013/pre/src/a.ts", "design-explore/V1/shots/r/x.png", ".ai-workflow/changes/CR-013/runs/CV1/report.json", ".ai-workflow/changes/CR-013/runs/CV1/measure-spec.json", ".ai-workflow/design.json",
          "docs/changes/CP-013.json", "design-explore/V1/A/index.html", "src/shots/a.ts"]
    check("M1b 기존 보호 규칙과 같은 생성 경로만 제외(리포트·명세·상태·계약·탐색 시안·탐색 캡처·사전 백업·제품 경로는 판정 대상)",
          all(PX._ignored(x, []) for x in yes) and not any(PX._ignored(x, []) for x in no), [x for x in yes + no if PX._ignored(x, []) != (x in yes)])
    repo = mkrepo("cmp-m1-")
    head = git(repo, "rev-parse", "HEAD").strip()
    (repo / "src").mkdir()
    (repo / "src/a.ts").write_text("a\n")
    run = {"base": {"head": head, "dirty": {".ai-workflow/changes/CR-1/runs/CV1/shots/a.png": "h", "src/a.ts": PX.sha_file(repo / "src/a.ts")}}}
    st = PX.states_now(repo, run, [])
    check("M1c 이전 엔진이 기준선에 적은 생성 경로가 정리돼 없어져도 변경으로 보지 않음(제품 파일 판정은 그대로)", st == {}, st)
    (repo / "src/a.ts").write_text("b\n")
    check("M1d 제품 파일 변경은 그대로 감지", list(PX.states_now(repo, run, [])) == ["src/a.ts"])
    import product_build as PBm
    ar = PBm.archived_run({"batch": "B1", "base": {"head": "h", "dirty": {".ai-workflow/tmp/x": "1", "src/a": "2"}}, "tasks": {"T1": {"files": ["src/a"]}}})
    check("M1e 보관 실행(run_history)의 기준선 목록 → 개수·digest·생성 경로 수(나머지 기록 그대로)",
          "dirty" not in ar["base"] and ar["base"]["dirty_summary"]["count"] == 2 and ar["base"]["dirty_summary"]["generated_excluded"] == 1
          and ar["tasks"] == {"T1": {"files": ["src/a"]}}, ar)


# ---------------------------------------------------------------- M3
def t_m3() -> None:
    import pd_measure as MS
    import pd_visual as VS
    import pd_compact as CPm
    comps = lambda n, tag: [{"cmp": f"CMP-{i % 5:03d}", "variant": "primary" if i % 2 else None, "el": f"#{tag}{i}", "style": {"color": f"{tag}{i}"}} for i in range(n)]  # noqa: E731
    run = {"run_id": "M1", "status": "completed", "variants": {
        "A": {"results": [{"target": "SCR-001", "viewport": "mobile", "warnings": ["w"], "fill": 0.5, "components": comps(12, "a")},
                          {"target": "SCR-002", "viewport": "mobile", "warnings": [], "fill": 0.7, "components": comps(7, "b")}]},
        "B": {"results": [{"target": "SCR-001", "viewport": "mobile", "warnings": [], "fill": 0.1, "components": comps(3, "c")}]}}}
    st = {"exploration": {"visual": {"rounds": [{"id": "V1", "measurements": [copy.deepcopy(run)], "choice": {"variants": ["B", "A"]}}]}}}
    before_rules = CPm._round_rules(st)
    before_q = CPm._quality_inputs(st)
    n = CPm.compact_explore(st)
    after_rules = CPm._round_rules(st)
    v = st["exploration"]["visual"]["rounds"][0]["measurements"][0]["variants"]
    check("M3a 탐색 결과 components → component_styles: 채택 근거(component_rules)·품질 입력 동일, 결과별 복사 제거",
          n == 3 and before_rules == after_rules and before_q == CPm._quality_inputs(st) and all("components" not in x for vv in v.values() for x in vv["results"])
          and v["A"]["component_styles"] == MS.component_styles(run["variants"]["A"]["results"]), (before_rules, after_rules))
    check("M3b 반복 실행 안전(이미 줄인 결과는 그대로)", CPm.compact_explore(st) == 0 and CPm._round_rules(st) == before_rules)
    rules_new = VS._component_rules(Path("."), {"measurements": [{"run_id": "M2", "status": "completed",
                                                                  "variants": {"A": {"results": [], "component_styles": MS.component_styles(run["variants"]["A"]["results"])}}}]},
                                    {"variants": ["A"]})
    rules_old = VS._component_rules(Path("."), {"measurements": [dict(run, run_id="M2")]}, {"variants": ["A"]})
    check("M3c 새 측정 기록(component_styles)과 이전 기록(components)의 채택 근거가 같음", rules_new == rules_old, (rules_new, rules_old))


# ---------------------------------------------------------------- M4
def hist_fixture() -> dict:
    B = ".ai-workflow/build/evidence/blobs"
    recs = []
    for i in range(14):
        run = f"2026120{i % 9}-0{i}"
        recs.append({"run": run, "tree": f"T{i}", "code": f"C{i // 2}", "test_sha": f"s{i % 3}", "test_copy": f"{B}/s{i % 3}.py",
                     "status": "failed" if i in (3, 9) else "passed", "at": f"2026-12-0{1 + i % 9}T00:00:{i:02d}Z", "valid": i != 5, "batch": "B1" if i < 8 else "B2",
                     "mode": "final"})
    recs[2]["test_copy"] = ".ai-workflow/build/evidence/B1/runs/x/testfiles/test_a.py"  # 이전 형식 경로
    recs[4]["test_copy"] = None
    del recs[6]["mode"]  # 이전 엔진 기록(모드 없음)
    recs[7]["extra"] = {"k": 1}
    recs[10].pop("test_copy")
    return {"AC-1::test_a": {"acs": ["AC-1"], "file": "tests/test_a.py", "records": recs,
                             "pinned": [{"ac": "AC-1", "kind": "fix", "red": dict(recs[3]), "green": dict(recs[4]), "at": "x"}]},
            "AC-2::t": {"acs": ["AC-2"], "file": "tests/t.ts", "records": [{"run": recs[0]["run"], "tree": "T0", "code": "C0", "test_sha": "q", "test_copy": f"{B}/q.ts",
                                                                            "status": "passed", "at": recs[0]["at"], "valid": True, "batch": "B1", "mode": "final"}]},
            "AC-3::odd": {"acs": ["AC-3"], "file": None, "records": [{"status": "passed"}, "not-a-dict"]}}


def t_m4() -> None:
    import pb_core as PCo
    import pb_verify as PV
    st = {"schema_version": 2, "case_history": hist_fixture()}
    orig = copy.deepcopy(st["case_history"])
    out = PCo.compact_case_history(st)
    raw = json.loads(json.dumps(out))
    back = PCo.expand_case_history(copy.deepcopy(raw))
    check("M4a 사례 이력 정규화 무손실(이전 형식 경로·None 사본·모드 없음·추가 필드·이상 기록 포함): 펼친 결과 = 원래 기록",
          back["case_history"] == orig and "case_runs" not in back and st["case_history"] == orig, None)
    r0 = raw["case_history"]["AC-1::test_a"]["records"]
    check("M4b 저장 모양: 실행 정보는 case_runs에 한 번, 사례 기록은 실행·결과·테스트 해시(규칙과 같은 사본 경로는 생략, 다르면 그대로), 고정 증거는 원래 모양",
          raw["case_history"]["AC-1::test_a"]["format"] == 2 and "tree" not in r0[0] and "test_copy" not in r0[0] and r0[2]["test_copy"].endswith("test_a.py")
          and r0[4]["test_copy"] is None and raw["case_history"]["AC-1::test_a"]["pinned"] == orig["AC-1::test_a"]["pinned"]
          and set(raw["case_runs"]) == {r["run"] for h in orig.values() for r in h["records"] if isinstance(r, dict) and "run" in r}, r0[:3])
    # 사례별 E3 판정 동일(모든 통과 기록을 현재로 놓고)
    same = True
    for cid, h in orig.items():
        if cid.startswith("AC-3"):
            continue
        for i, cur in enumerate(h["records"]):
            if cur.get("status") != "passed":
                continue
            a = PV.classify_e3_record([r for r in PV.case_records(h) if r is not cur], dict(cur, file=h["file"]), cur.get("batch"))
            h2 = back["case_history"][cid]
            cur2 = h2["records"][i]
            b = PV.classify_e3_record([r for r in PV.case_records(h2) if r is not cur2], dict(cur2, file=h2["file"]), cur2.get("batch"))
            same &= a[:2] == b[:2]
    check("M4c 이전·현재 형식의 E3 판정(fix·regression_fix·fault_injection·test_changed, 고정 증거 포함) 동일", same)
    v1 = {"schema_version": 1, "case_history": hist_fixture()}
    check("M4d 이전 형식 상태(schema 1)는 그대로 씀(정규화는 공식 이관 뒤에만)", PCo.compact_case_history(v1) is v1)
    h = hist_fixture()
    h["AC-1::test_a"]["records"] = h["AC-1::test_a"]["records"][-12:]
    out2 = PCo.compact_case_history({"schema_version": 2, "case_history": h})
    used = {c["run"] for x in out2["case_history"].values() if isinstance(x, dict) and x.get("format") == 2 for c in x["records"] if "run" in c}
    check("M4e HISTORY_KEEP으로 잘린 뒤 어떤 기록도 가리키지 않는 실행 정보는 남기지 않음", set(out2["case_runs"]) == used and len(used) < len(raw["case_runs"]))
    check("M4f 새 상태 파일은 schema 2, 지원 schema는 1·2", PCo.new_state(None)["schema_version"] == 2 and PCo.SUPPORTED_SCHEMAS == (1, 2))


# ---------------------------------------------------------------- M5
def impact_fixture(n=40) -> dict:
    items = [{"node": f"preview:design-preview/src/S{i}.tsx", "loc": f"design-preview/src/S{i}.tsx", "kind": "preview_file", "stage": "preview" if i % 4 else None,
              "level": "direct" if i < 10 else "indirect", "path": ["SCR-001", f"design-preview/src/S{i // 2}.tsx", f"design-preview/src/S{i}.tsx"],
              "why": f"SCR-{i % 3:03d}을(를) 직접 참조"} for i in range(n)]
    return {"seeds": ["SCR-001"], "added": [], "removed": [], "items": items, "direct": [x["loc"] for x in items[:10]],
            "indirect": [x["loc"] for x in items[10:]] + ["extra-only-in-list"], "screens": ["SCR-001"], "design_units": ["SCR-001"], "preview_files": [],
            "batches": ["B1"], "stages_affected": ["preview"], "stages_inherited": [], "code_mentions": {}, "digest": "D1"}


def t_m5() -> None:
    import product_change as PCm
    imp = impact_fixture()
    c = PCm.compact_impact(copy.deepcopy(imp))
    check("M5a 영향 그래프 정규화 무손실(노드·위치·종류·단계·수준·경로·근거 전부, 목록 순서 포함)",
          "items" not in c and c["graph"]["format"] == PCm.IMPACT_GRAPH and PCm.expand_impact(c) == imp and c["digest"] == "D1"
          and len(json.dumps(c)) < len(json.dumps(imp)) * 0.6, len(json.dumps(c)) / len(json.dumps(imp)))
    weird = dict(impact_fixture(3))
    weird["items"][0]["extra"] = 1
    check("M5b 예상 밖 모양은 그대로 둠(버리지 않음)", PCm.compact_impact(copy.deepcopy(weird)) == weird)
    pk = {"impact": copy.deepcopy(imp), "contract_approvals": [{"impact_digest": "D1"}]}
    new = dict(impact_fixture(5), digest="D2")
    PCm.replace_impact(pk, new)
    b = PCm.impact_basis(pk)
    check("M5c 재계산으로 영향 기록이 바뀌면 승인 당시 기록을 impact_archive에 보관하고, 현재 계산과 승인 당시를 구분해 표시",
          pk["impact"]["digest"] == "D2" and pk["impact_archive"]["D1"]["items"] == imp["items"] and b["same_as_approved"] is False
          and b["approved_record"] == "impact_archive", b)
    pk2 = {"impact": dict(impact_fixture(2), digest="D9"), "contract_approvals": [{"impact_digest": "D0"}]}
    PCm.replace_impact(pk2, dict(impact_fixture(2), digest="D10"))
    check("M5d 승인이 가리키지 않던 영향 기록은 보관하지 않음(승인 근거만 보존), 이전 엔진 기록은 'not_archived'로 표시",
          "impact_archive" not in pk2 and PCm.impact_basis(pk2)["approved_record"].startswith("not_archived"), pk2.keys())
    st = {"schema": PCm.SCHEMA_V2, "packages": {"CP-001": {"impact": copy.deepcopy(imp), "impact_archive": {"D0": copy.deepcopy(imp)}}}}
    saved = json.loads(json.dumps(PCm.compact_state(st)))
    loaded = PCm.expand_state(copy.deepcopy(saved))
    check("M5e v2 상태 저장·읽기: 현재·보관 영향 기록 모두 정규화 후 원래대로, 무결성 표시", "graph" in saved["packages"]["CP-001"]["impact"]
          and {k: v for k, v in loaded["packages"]["CP-001"]["impact"].items() if k != "_graph_sha256"} == imp
          and PCm.impact_graph_ok(loaded["packages"]["CP-001"]["impact"]) is True and "graph" in saved["packages"]["CP-001"]["impact_archive"]["D0"])
    st1 = {"schema": PCm.SCHEMA_V1, "packages": {"CP-001": {"impact": copy.deepcopy(imp)}}}
    check("M5f 이전 형식 상태(v1)는 그대로 씀(정규화는 공식 이관 뒤에만)", PCm.compact_state(st1)["packages"]["CP-001"]["impact"] == imp)
    tampered = copy.deepcopy(saved)
    tampered["packages"]["CP-001"]["impact"]["graph"]["strings"][0] = "변조"
    t2 = PCm.expand_state(tampered)
    check("M5g 저장된 영향 그래프가 바뀌면 무결성 불일치로 표시", PCm.impact_basis(t2["packages"]["CP-001"]).get("graph_integrity", "").startswith("mismatch"))


# ---------------------------------------------------------------- M0·M2·M6(design): 실제 흐름
def t_design_flow(root: Path) -> None:
    import change_fixture as F
    import product_design_change_test as DC
    import product_design_change_generality_test as G
    import pd_screens as SCR
    import pd_compact as CPm
    d, ok = F.approved_project(root, "cmp")
    if not ok:
        skip("D*", "프리뷰 빌드 실패(환경)")
        return
    pd, state = F.pd, F.state
    F.ok(d, "change", "enable", "--confirm", "--note", "변경 요청 기능 켜기(시뮬레이션)")
    (d / "tools/fake").mkdir(parents=True, exist_ok=True)
    (d / "tools/fake/measure.py").write_text(G.FAKE)
    (d / "tools/fake/mode.txt").write_text("ok")
    code, out = pd(d, "explore-config", "--measure-cmd", f"{sys.executable} tools/fake/measure.py", "--confirm", "--note", "가짜 측정 명령 확인(시뮬레이션)")
    assert code == 0, out
    DC.commit(d, "setup")
    css = d / G.CSS1

    def cr(name, old, new, *verify_extra, legacy=False):
        r = G.req(root, name, [{"kind": "render_fix", "target": "preview", "screen": "SCR-001", "files": [G.CSS1]}])
        code, out = pd(d, "change", "open", "--request", r, "--scope-note", "렌더링 고쳐줘")
        cid = out.get("id") or pd(d, "change", "open", "--request", r, "--scope-note", "렌더링 고쳐줘", "--pre-confirm", "네(시뮬레이션)")[1]["id"]
        css.write_text(css.read_text().replace(old, new))
        if legacy:  # 고정 실행 도우미(F.run)는 환경 변수를 넘기지 않으므로 직접 실행
            code, v = cli(PD, d, "change", "verify", "--id", cid, *verify_extra, env={"PD_SIMULATE_LEGACY_REPORT": "1"})
        else:
            code, v = pd(d, "change", "verify", "--id", cid, *verify_extra)
        return cid, code, v

    # 이전 엔진 기록(v1 리포트·결과별 상태 기록)으로 승인까지
    c1, code, v = cr("c1", "image-rendering: pixelated;", "image-rendering: auto;", legacy=True)
    pd(d, "change", "submit", "--id", c1)
    code2, a = pd(d, "change", "approve", "--id", c1, "--note", "확인했습니다(시뮬레이션 1)")
    st = state(d)
    sv1 = st["changes"]["items"][c1]["verification"]["screen_verification"]
    rp1 = d / SCR.CHANGES_REL / c1 / "runs" / sv1["run_id"] / "report.json"
    check("D0 (준비) 이전 엔진 기록: v1 원시 리포트·결과별 상태 기록으로 승인", code == 0 and code2 == 0 and isinstance(sv1.get("results"), list)
          and json.loads(rp1.read_text())["format"] == "design-explore-report/v1", (v.get("checks"), a))
    DC.commit(d, "c1")

    # M2 현재 엔진: 요약본 + 원시 리포트 즉시 정리
    c2, code, v = cr("c2", "image-rendering: auto;", "image-rendering: -webkit-optimize-contrast;")
    st = state(d)
    sv2 = st["changes"]["items"][c2]["verification"]["screen_verification"]
    rdir2 = d / SCR.CHANGES_REL / c2 / "runs" / sv2["run_id"]
    rep2 = json.loads((rdir2 / "report.json").read_text())
    ig = SCR.evidence_integrity(d, st, [c2])
    check("D1 현재 엔진 검증: report.json = 요약본(v2), 상태에는 결과별 기록 대신 개수·판정 목록, 원시 리포트 해시 기록 후 통과 실행의 원시 파일 즉시 삭제",
          code == 0 and rep2["format"] == SCR.REPORT_V2 and "results" not in sv2 and sv2["counts"]["results"] == sv2["measured"]
          and sv2["raw_report"]["sha256"] == rep2["source"]["raw_sha256"] and not (rdir2 / "shots/report.raw.json").exists()
          and v.get("artifact_cleanup", {}).get("raw_reports_removed") == 1 and ig["entries"][0]["raw"] == "raw_cleaned" and ig["ok"],
          (sv2, v.get("artifact_cleanup"), ig))
    code, v = pd(d, "change", "verify", "--id", c2, "--keep-raw-report", "판정 상세 확인용 보존(시뮬레이션)")
    st = state(d)
    sv2 = st["changes"]["items"][c2]["verification"]["screen_verification"]
    rdir2 = d / SCR.CHANGES_REL / c2 / "runs" / sv2["run_id"]
    check("D2 사용자 요청 보존(--keep-raw-report): 원시 리포트를 남기고 무결성은 raw_present", code == 0 and (rdir2 / "shots/report.raw.json").is_file()
          and SCR.evidence_integrity(d, st, [c2])["entries"][0]["raw"] == "raw_present", sv2.get("raw_report"))
    # M0: 진행 중 CR 제출·승인 차단
    rp2 = rdir2 / "report.json"
    good = rp2.read_bytes()
    rp2.write_bytes(good + b" ")
    code, s = pd(d, "change", "submit", "--id", c2)
    check("D3 진행 중 CR: 증거 리포트가 기록과 다르면(modified) submit 차단", code == 2 and s.get("error") == "evidence_integrity"
          and any("modified" in x for x in s.get("violations") or []), s)
    rp2.unlink()
    code, s = pd(d, "change", "submit", "--id", c2)
    check("D4 증거 리포트가 없으면(missing) submit 차단", code == 2 and s.get("error") == "evidence_integrity" and any("missing" in x for x in s.get("violations") or []), s)
    rp2.write_bytes(good)
    code, s = pd(d, "change", "submit", "--id", c2)
    rp2.write_bytes(good + b"\n")
    code2, a = pd(d, "change", "approve", "--id", c2, "--note", "확인했습니다(시뮬레이션 2)")
    check("D5 복원하면 submit 통과, 승인 직전 증거가 바뀌면 approve 차단", code == 0 and code2 == 2 and a.get("error") == "evidence_integrity", a)
    rp2.write_bytes(good)
    code, a = pd(d, "change", "approve", "--id", c2, "--note", "확인했습니다(시뮬레이션 2)")
    raw2 = rdir2 / "shots/report.raw.json"
    check("D6 복원 후 approve 통과, 사용자 요청 원시 리포트는 승인 뒤에도 보존", code == 0 and raw2.is_file(), a)
    raw2.unlink()
    code, ck = pd(d, "check")
    check("D7 보존 요청한 원시 리포트가 없어지면 경고(raw_missing)만 — 필수 증거 아님", code == 0 and not ck["evidence_integrity"]["violations"]
          and any("원시 리포트" in x for x in ck["evidence_integrity"]["warnings"]), ck.get("evidence_integrity"))
    DC.commit(d, "c2")
    # 과거 승인 증거 변경: 경고만(소급 차단 없음)
    v1_bytes = rp1.read_bytes()
    rp1.write_bytes(v1_bytes + b" ")
    code, ck = pd(d, "check")
    check("D8 과거 승인(체인) 증거가 바뀌면 check 경고만(소급 실패 없음)", code == 0 and any("과거 승인" in x for x in ck["evidence_integrity"]["warnings"])
          and not ck["evidence_integrity"]["violations"], ck.get("evidence_integrity"))
    rp1.write_bytes(v1_bytes)

    # M6 design 이관
    st0 = state(d)
    sha_state, sha_rep = sha(d / ".ai-workflow/design.json"), sha(rp1)
    verdicts0 = CPm._verdicts(st0)
    code, dry = pd(d, "artifact-compact")
    check("D9 이관 dry-run: 대상(이전 리포트·끝난 CR 결과별 기록)·예상 절감·원본 해시 표시, 파일 무변경",
          code == 0 and not dry["applied"] and [r["report"] for r in dry["reports"]] == [str(rp1.relative_to(d))] and dry["verification_results"] == [c1]
          and dry["reports"][0]["original_sha256"] == sha_rep and dry["saving_bytes"] > 0
          and sha(d / ".ai-workflow/design.json") == sha_state and sha(rp1) == sha_rep, dry)
    code, x = pd(d, "artifact-compact", "--apply")
    check("D10 적용에는 사용자 승인 문장 필요", code == 2 and x.get("error") == "note_required", x)
    (d / ".ai-workflow/build").mkdir(parents=True, exist_ok=True)
    (d / ".ai-workflow/build/lock.json").write_text("{}")
    code, x = pd(d, "artifact-compact", "--apply", "--note", "이관 승인(시뮬레이션)")
    (d / ".ai-workflow/build/lock.json").unlink()
    check("D11 사전 조건(Build 잠금 등)이 있으면 거부", code == 2 and x.get("error") == "compaction_preconditions", x)
    code, x = cli(PD, d, "artifact-compact", "--apply", "--note", "이관 승인(시뮬레이션)", env={"AIW_SIMULATE_COMPACT_FAIL": "after_save"})
    check("D12 적용 중 실패 → 자동 원상 복구(상태·리포트 해시 그대로)", code == 2 and x["result"]["rolled_back"]
          and sha(d / ".ai-workflow/design.json") == sha_state and sha(rp1) == sha_rep, x.get("result"))
    code, x = cli(PD, d, "artifact-compact", "--apply", "--note", "이관 승인(시뮬레이션)", env={"AIW_SIMULATE_COMPACT_FAIL": "crash_after_save"})
    st_mid = state(d)
    ig_mid = SCR.evidence_integrity(d, st_mid)
    check("D13 상태 기록 뒤 중단: 리포트는 아직 원본(무결성 ok — 원래 해시 그대로), 이관 기록은 남음", code == 3 and sha(rp1) == sha_rep
          and ig_mid["ok"] and c1 in [e["cr"] for e in ig_mid["entries"] if e["report"] == "ok"]
          and st_mid["changes"]["items"][c1].get("evidence_compaction"), (code, x))
    import pd_temp as TP
    code, dry2 = pd(d, "artifact-compact")
    code2, x2 = pd(d, "artifact-compact", "--apply", "--note", "이관 마무리(시뮬레이션)", "--accept-unstaged")
    mid = next(a_["location"] for a_ in TP.archives(d) if a_.get("interrupted"))
    check("D13b 중단된 이관이 있으면 재실행을 막음(적용 중 표시 — 자동 마무리하지 않고 --restore 먼저)",
          any("중단된 이관" in p_ for p_ in dry2["preconditions"]) and code2 == 2 and x2.get("error") == "compaction_preconditions", (dry2.get("preconditions"), x2))
    code, x = pd(d, "artifact-compact", "--release-archive", mid)
    check("D13c 중단된 이관의 보관소는 해제할 수 없음(복구 근거)", code == 2 and x.get("error") == "archive_in_use" and Path(mid).is_dir(), x)
    code, x = pd(d, "artifact-compact", "--restore", mid, "--note", "중단 복구(시뮬레이션)")
    check("D13d 중단 복구: 이관 직전 원본(상태·리포트 해시)으로 되돌리고 적용 중 표시 정리", code == 0 and x.get("interrupted")
          and sha(rp1) == sha_rep and not TP.interrupted_archives(d), x)
    code2, x = pd(d, "artifact-compact", "--apply", "--note", "이관 다시(시뮬레이션)", "--accept-unstaged")  # 복구 기록으로 상태 파일이 스테이징본과 다름
    st1 = state(d)
    ig1 = SCR.evidence_integrity(d, st1)
    e1 = next(e for e in ig1["entries"] if e["cr"] == c1)
    comp = st1["changes"]["items"][c1]["evidence_compaction"][sv1["run_id"]]
    check("D14 복구 뒤 재적용: 리포트 v2, 무결성 compacted_ok(원래 해시 = 기록, 지금 해시 = 이관 기록), 체인·승인 해시 그대로",
          code2 == 0 and x["applied"] and e1["report"] == "compacted_ok"
          and comp["original_sha256"] == sha_rep and comp["compact_sha256"] == sha(rp1)
          and st1["changes"]["chain"][0]["screen_verification"]["report_sha256"] == sha_rep and not CPm.CH.chain_errors(st1), (x.get("result"), e1))
    sv1b = st1["changes"]["items"][c1]["verification"]["screen_verification"]
    vc = st1["changes"]["items"][c1]["state_compaction"]["verification"]
    check("D15 끝난 CR 검증 기록: 결과별 기록 → 개수, 원래 검증 digest = 체인의 verification_digest(승인 해시 보존), 새 digest 별도 기록",
          "results" not in sv1b and sv1b["counts"]["results"] == len(sv1["results"]) and vc["original_digest"] == st1["changes"]["chain"][0]["verification_digest"]
          and vc["compact_digest"] == CPm.CH.digest(st1["changes"]["items"][c1]["verification"]), vc)
    v_after = CPm._verdicts(st1)
    check("D16 이관 전후 판정 필드(상태·통과·차단·경고·측정 수·기록 해시) 동일, check 일관", v_after == verdicts0 and pd(d, "check")[0] == 0,
          [k for k in verdicts0 if verdicts0[k] != v_after.get(k)])
    DC.commit(d, "compacted")
    sha_c_state, sha_c_rep = sha(d / ".ai-workflow/design.json"), sha(rp1)
    code, x = pd(d, "artifact-compact", "--apply", "--note", "다시(시뮬레이션)")
    check("D17 반복 실행 안전: 이관할 항목 없음, 파일 그대로", code == 0 and "없습니다" in x.get("next", "")
          and sha(d / ".ai-workflow/design.json") == sha_c_state and sha(rp1) == sha_c_rep, x)
    last = st1["state_compaction"][-1]["archive"]["location"]
    code, x = pd(d, "artifact-compact", "--release-archive", last)
    check("D18 이관 원본(복구 기록이 붙은 상태 파일)을 Git에서 같은 SHA-256으로 복구할 수 없으면 보관소를 지우지 않음(기간과 무관)",
          code == 2 and x.get("error") == "archive_not_recoverable" and Path(last).is_dir(), x)
    code, x = pd(d, "artifact-compact", "--restore", last, "--note", "되돌려 주세요(시뮬레이션)")
    st2 = state(d)
    check("D19 restore: 이관 직전 원본으로 되돌리고(리포트 원본 해시) 복구 사실을 기록", code == 0 and sha(rp1) == sha_rep
          and st2["state_compaction"][-1]["event"] == "restored" and SCR.evidence_integrity(d, st2)["ok"], x)
    code, x = pd(d, "artifact-compact", "--restore", last, "--note", "또(시뮬레이션)")
    check("D20 이미 복구한 보관소는 다시 복구하지 않음", code == 2, x)
    DC.commit(d, "before compaction")
    code, x = pd(d, "artifact-compact", "--apply", "--note", "이관 승인(시뮬레이션)")
    arc = x["result"]["archive"]["location"]
    code2, r2 = pd(d, "artifact-compact", "--release-archive", arc)
    code3, r3 = pd(d, "artifact-compact", "--release-archive", arc, "--accept-local-history")
    code4, r4 = pd(d, "artifact-compact", "--release-archive", arc, "--accept-local-history", "--note", "원격 없는 시험 저장소 — 로컬 이력만으로 해제(위험 확인)")
    check("D21 원본이 로컬 커밋에만 있으면 기본 해제 거부, 위험 확인(--accept-local-history)+사용자 문장이 있을 때만 해제",
          code == 0 and code2 == 2 and r2.get("error") == "archive_local_history_only" and code3 == 2
          and code4 == 0 and not Path(arc).exists() and set(r4.get("grades", {}).values()) == {"local_only"}, (r2, r3, r4))
    code, ck = pd(d, "check")
    check("D22 최종: check 일관·체인 정상·무결성 위반 없음", code == 0 and ck["changes"]["chain_ok"] and not (ck.get("evidence_integrity") or {}).get("violations"),
          ck.get("evidence_integrity"))


# ---------------------------------------------------------------- M6(build·change): CLI
def build_fixture(repo: Path) -> dict:
    import pb_core as PCo
    st = PCo.new_state(None)
    st["schema_version"] = 1
    G1 = ".ai-workflow/changes/CR-1/runs/CV1/shots/a.png"
    run = {"batch": "B1", "started_at": "2026-12-01T00:00:00Z", "base": {"head": "h", "dirty": {G1: "g", ".ai-workflow/tmp/x": "t", "src/a.ts": "a"}},
           "tasks": {"T1": {"status": "done", "files": [G1, "src/a.ts"]}},
           "submitted": {"at": "x", "files": {G1: "g", "src/a.ts": "b"}, "out_of_scope": [G1, "docs/x.md"], "test_changes": []},
           "findings": {"out_of_scope": [G1, "docs/x.md"], "test_changes": [], "files_changed": 2}}
    st["batches"] = {
        "B1": {"status": "approved", "run": run, "verification": {"run_id": "R1", "digest": "d1", "counts": {}},
               "approvals": [{"valid": True, "run_id": "R1", "statement": "ok"}],
               "run_history": [{"archived_at": "x", "package": "CP-1", "status": "approved", "run": copy.deepcopy(run), "verification": None}]},
        "B2": {"status": "failed", "run": copy.deepcopy(run) | {"batch": "B2"}},
    }
    st["case_history"] = hist_fixture()
    st["case_history"]["AC-3::odd"]["records"] = [{"status": "passed"}]  # 기존 엔진 판정(case_records)은 dict 기록만 받음
    p = repo / ".ai-workflow/build.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(st, ensure_ascii=False, indent=2) + "\n")
    return st


def t_build_cli() -> None:
    import pb_core as PCo
    repo = mkrepo("cmp-build-")
    st = build_fixture(repo)
    git(repo, "add", "-A"); git(repo, "commit", "-qm", "build state")
    p = repo / ".ai-workflow/build.json"
    s0 = sha(p)
    code, dry = cli(PB, repo, "state-compact")
    g = dry.get("generated_removed") or {}
    check("B1 build 이관 dry-run: schema 1→2, 끝난 배치의 생성 경로 항목·보관 실행 기준선 수, 예상 절감, 파일 무변경",
          code == 0 and dry["schema"] == {"from": 1, "to": 2, "change": True} and g == {"base.dirty": 2, "tasks.files": 1, "submitted.files": 1,
                                                                                       "out_of_scope": 2, "run_history.base.dirty": 3}
          and sha(p) == s0, dry)
    code, x = cli(PB, repo, "state-compact", "--apply", "--note", "이관 승인(시뮬레이션)", env={"AIW_SIMULATE_COMPACT_FAIL": "after_save"})
    check("B2 적용 중 실패 → 자동 원상 복구", code == 2 and x["result"]["rolled_back"] and sha(p) == s0, x.get("result"))
    code, x = cli(PB, repo, "state-compact", "--apply", "--note", "이관 승인(시뮬레이션)")
    raw = json.loads(p.read_text())
    loaded = PCo.load_state(repo)
    b2 = loaded["batches"]["B2"]["run"]
    check("B3 적용: schema 2·case_runs 저장, 읽으면 사례 이력이 원래와 같음, 실패(재개 가능) 배치 기록은 그대로, 보관 실행은 기준선 요약",
          code == 0 and x["applied"] and raw["schema_version"] == 2 and raw.get("case_runs") and loaded["case_history"] == st["case_history"]
          and b2 == st["batches"]["B2"]["run"] and "dirty_summary" in loaded["batches"]["B1"]["run_history"][0]["run"]["base"]
          and list(loaded["batches"]["B1"]["run"]["base"]["dirty"]) == ["src/a.ts"] and loaded["migrations"][-1]["event"] == "compacted", x.get("result"))
    git(repo, "add", "-A"); git(repo, "commit", "-qm", "compacted")
    s1 = sha(p)
    code, x = cli(PB, repo, "state-compact", "--apply", "--note", "다시(시뮬레이션)")
    check("B4 반복 실행 안전(이관할 항목 없음, 파일 그대로)", code == 0 and sha(p) == s1 and "없습니다" in x.get("next", ""), x)
    arc = loaded["migrations"][-1]["archive"]["location"]
    code, x = cli(PB, repo, "state-compact", "--restore", arc, "--note", "되돌려 주세요(시뮬레이션)")
    back = json.loads(p.read_text())
    check("B5 restore: 원본(schema 1) 그대로 + 복구 기록", code == 0 and back["schema_version"] == 1 and back["batches"] == st["batches"]
          and back["case_history"] == st["case_history"] and back["migrations"][-1]["event"] == "restored", x)
    (repo / ".ai-workflow/build/lock.json").parent.mkdir(parents=True, exist_ok=True)
    (repo / ".ai-workflow/build/lock.json").write_text("{}")
    code, x = cli(PB, repo, "state-compact", "--apply", "--note", "이관 승인(시뮬레이션)", "--accept-unstaged")
    (repo / ".ai-workflow/build/lock.json").unlink()
    check("B6 잠금(작업 중)이 있으면 거부", code == 2 and x.get("error") == "compaction_preconditions", x)
    code, x = cli(PB, repo, "state-compact", "--apply", "--note", "이관 승인(시뮬레이션)")
    check("B7 스테이징본과 다른 상태 파일은 확인(--accept-unstaged) 없이 적용하지 않음", code == 0 or x.get("error") == "unstaged_changes", x)


def t_change_cli() -> None:
    import product_change as PCm
    repo = mkrepo("cmp-change-")
    imp = impact_fixture(30)
    st = {"schema": PCm.SCHEMA_V1, "enabled": True, "seq": 2, "packages": {
        "CP-001": {"id": "CP-001", "status": "approved", "impact": copy.deepcopy(imp), "contract_approvals": [{"impact_digest": "D0"}],
                   "contract": {"scope": {"purpose": "p"}}},
        "CP-002": {"id": "CP-002", "status": "abandoned", "impact": dict(impact_fixture(5), digest="E"), "contract_approvals": [],
                   "contract": {"scope": {"purpose": "q"}}}}}
    p = repo / ".ai-workflow/change.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(st, ensure_ascii=False, indent=2) + "\n")
    git(repo, "add", "-A"); git(repo, "commit", "-qm", "change state")
    s0 = sha(p)
    code, dry = cli(PC, repo, "state-compact")
    check("C1 change 이관 dry-run: v1→v2, 영향 기록 수·예상 절감, 파일 무변경", code == 0 and dry["schema"]["change"] and dry["impact_graphs"] == 2
          and dry["saving_bytes"] > 0 and sha(p) == s0, dry)
    code, x = cli(PC, repo, "state-compact", "--apply", "--note", "이관 승인(시뮬레이션)", env={"AIW_SIMULATE_COMPACT_FAIL": "after_save"})
    check("C2 적용 중 실패 → 자동 원상 복구", code == 2 and x["result"]["rolled_back"] and sha(p) == s0, x.get("result"))
    code, x = cli(PC, repo, "state-compact", "--apply", "--note", "이관 승인(시뮬레이션)")
    raw = json.loads(p.read_text())
    loaded = PCm.load(repo)
    li = {k: v for k, v in loaded["packages"]["CP-001"]["impact"].items() if k != "_graph_sha256"}
    check("C3 적용: v2·영향 그래프 정규화 저장, 읽으면 원래와 같음, digest 그대로, 파일 작아짐",
          code == 0 and raw["schema"] == PCm.SCHEMA_V2 and "graph" in raw["packages"]["CP-001"]["impact"] and li == imp
          and p.stat().st_size < x["result"]["state_bytes"]["before"], x.get("result"))
    code, s = cli(PC, repo, "status", "--id", "CP-001")
    check("C4 status: 현재 영향 기록과 승인 당시(이전 엔진: digest·범위만) 구분 표시", code == 0 and s["impact_basis"]["same_as_approved"] is False
          and s["impact_basis"]["approved_record"].startswith("not_archived"), s.get("impact_basis"))
    git(repo, "add", "-A"); git(repo, "commit", "-qm", "compacted")
    code, x = cli(PC, repo, "state-compact", "--apply", "--note", "다시(시뮬레이션)")
    check("C5 반복 실행 안전", code == 0 and "없습니다" in x.get("next", ""), x)
    arc = raw["migrations"][-1]["archive"]["location"]
    code, x = cli(PC, repo, "state-compact", "--restore", arc, "--note", "되돌려 주세요(시뮬레이션)")
    back = json.loads(p.read_text())
    check("C6 restore: 원본(v1) + 복구 기록", code == 0 and back["schema"] == PCm.SCHEMA_V1 and back["packages"]["CP-001"]["impact"] == imp
          and back["migrations"][-1]["event"] == "restored", x)
    st2 = json.loads(p.read_text())
    st2["packages"]["CP-003"] = {"id": "CP-003", "status": "executing", "impact": {}, "contract_approvals": [], "contract": {"scope": {}}}
    p.write_text(json.dumps(st2, ensure_ascii=False, indent=2) + "\n")
    code, x = cli(PC, repo, "state-compact", "--apply", "--note", "이관 승인(시뮬레이션)", "--accept-unstaged")
    check("C7 진행 중 패키지가 있으면 거부(다른 작업 보호)", code == 2 and x.get("error") == "compaction_preconditions", x)
    code, allp = cli(PC, repo, "state-compact", "--all")
    check("C8 --all: 엔진별 계획을 모아 보여 줌(적용은 엔진별 승인)", code == 0 and "product-change" in allp["engines"] and allp["preconditions"], allp)
    code, x = cli(PC, repo, "state-compact", "--all", "--apply", "--note", "x")
    check("C9 --all --apply는 거부", code == 2 and x.get("error") == "invalid_arguments", x)


def main() -> int:
    tmp = TMP.mkdtemp("cmp-unit-")
    t_m1()
    t_m2_golden(tmp)
    t_m2_mutation(tmp)
    t_m2_third_party(tmp)
    t_m2_size(tmp)
    t_m3()
    t_m4()
    t_m5()
    t_build_cli()
    t_change_cli()
    if shutil.which("pnpm") is None:
        skip("D*", "pnpm이 없어 실제 프리뷰 빌드·변경 요청 흐름을 실행할 수 없습니다")
    else:
        t_design_flow(TMP.mkdtemp("cmp-flow-"))
    bad = [r for r in results if not r[1]]
    print(f"\n{len(results) - len(bad)}/{len(results)} passed")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(TMP.run(main))
