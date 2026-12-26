#!/usr/bin/env python3
"""Unified workspace bootstrapper & build/check orchestrator for nwafu-db-practicum.

Pure Python 3 standard library, cross-platform (macOS / Linux / Windows).
Never writes student artifacts into the skill repository itself.

Subcommands:
  init   Initialize a clean external student practicum workspace.
  build  Detect authored specs and build all ready deliverables (non-blocking).
  check  Run all applicable QA, Oracle SQL, and PPTX audits with one dashboard.

Usage:
  python3 scripts/practicum.py init --title "实验室设备借用管理系统" --out ~/practicum-lab
  python3 scripts/practicum.py init --title "玩具进销存管理系统" --out /tmp/demo --with-sample
  python3 scripts/practicum.py build --dir ~/practicum-lab --encoding both
  python3 scripts/practicum.py check --dir ~/practicum-lab --strict
"""

from __future__ import annotations

import argparse
import datetime
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8")

SKILL_ROOT = Path(__file__).resolve().parent.parent
MANIFEST_NAME = "practicum.json"
MANIFEST_VERSION = 1

# Sub-tool paths relative to the skill repo root
EDRAW_SCRIPT = SKILL_ROOT / "scripts" / "edraw" / "generate_edraw.py"
RENDER_SCRIPT = SKILL_ROOT / "scripts" / "render" / "render_tables.py"
ORACLE_PKG_SCRIPT = SKILL_ROOT / "scripts" / "oracle" / "package_sql.py"
ORACLE_VAL_SCRIPT = SKILL_ROOT / "scripts" / "oracle" / "validate_oracle_sql.py"
QA_SCRIPT = SKILL_ROOT / "scripts" / "qa" / "check_artifacts.py"
PPT_BUILD_SCRIPT = SKILL_ROOT / "scripts" / "ppt" / "build_pptx.py"
PPT_AUDIT_SCRIPT = SKILL_ROOT / "scripts" / "ppt" / "audit_pptx_quality.py"

# Starters & sample fixtures inside the skill repo
TYPST_REPORT_STARTER = SKILL_ROOT / "templates" / "typst" / "starter.typ"
TYPST_SLIDES_STARTER = SKILL_ROOT / "scripts" / "ppt" / "typst_slides_starter.typ"
QA_VALID_DIR = SKILL_ROOT / "scripts" / "qa" / "examples" / "valid_project"
SAMPLE_TFD_PATH = SKILL_ROOT / "scripts" / "edraw" / "examples" / "sample_tfd.json"
SAMPLE_ER_LOCAL_PATH = SKILL_ROOT / "scripts" / "edraw" / "examples" / "sample_er_local.json"
SAMPLE_DECK_PATH = SKILL_ROOT / "scripts" / "ppt" / "examples" / "sample_defense_deck.json"

DEFAULT_PATHS = {
    "tfd_dir": "specs/tfd",
    "dfd_dir": "specs/dfd",
    "er_dir": "specs/er",
    "dd_file": "specs/dd.json",
    "relations_file": "specs/relations.json",
    "diagrams_dir": "diagrams",
    "sql_src_dir": "sql/src",
    "sql_dist_dir": "sql/dist",
    "report_dir": "report",
    "tables_dir": "report/tables",
    "ppt_dir": "ppt",
    "ppt_deck_file": "ppt/deck.json",
    "ppt_out_file": "ppt/defense.pptx",
}

EMPTY_DD = {
    "data_items": [],
    "data_structures": [],
    "data_flows": [],
    "processes": [],
    "data_stores": [],
}

EMPTY_RELATIONS = {"relations": []}

TFD_README = """# TFD 业务流程图规格目录 (`specs/tfd/`)

在此放置符合 `scripts/edraw/generate_edraw.py --mode tfd` 规范的 `*.json` 文件。
运行 `build` 后，会在 `diagrams/tfd/` 下生成对应 `.edx` 与 `.svg`。
"""

DFD_README = """# DFD 数据流程图规格目录 (`specs/dfd/`)

在此放置顶层（0层）、1层与2层 DFD 的 `*.json` 文件（如 `dfd_l0.json`、`dfd_l1.json`、`dfd_l2_p1.json`）。
运行 `build` 后，会在 `diagrams/dfd/` 下生成 `.edx` 与 `.svg`；运行 `check` 会自动核验层次平衡与红线。
"""

ER_README = """# E-R 图规格目录 (`specs/er/`)

在此放置全局与局部 Chen 氏 E-R 图的 `*.json` 文件（建议全局图命名为 `er_global.json`）。
运行 `build` 后，会在 `diagrams/er/` 下生成 `.edx` 与 `.svg`；运行 `check` 会优先取 `er_global.json` 与 `specs/relations.json` 对照核验。
"""

SQL_SRC_README = """# Oracle 19c 源 SQL 目录 (`sql/src/`)

在此编写分步 SQL 源文件，推荐命名：
- `01_schema.sql`：建表与完整性约束
- `02_data.sql`：10–20 条真实业务数据（末尾显式 `COMMIT;`）
- `03_objects.sql`：索引、视图、存储过程、函数、触发器（每个 PL/SQL 块末尾独立行 `/`）
- `04_verify.sql`：核验查询与测试匿名块

运行 `build --encoding both` 后，会在 `sql/dist/` 生成 UTF-8 主包，并在 `sql/dist/gbk/` 生成 Windows `ZHS16GBK` 镜像包。
"""

PPT_README = """# 答辩演示文稿目录 (`ppt/`)

- `deck.json`：可选的 5 分钟答辩文稿 JSON 规格（运行 `build` 后生成可编辑 `defense.pptx`）
- `defense.pptx`：由 `build_pptx.py` 自动生成并经质量审计的 16:9 演示文稿
- `slides.typ`：可选的 Typst 16:9 幻灯片源码起步模板
"""


def _is_inside(path: Path, parent: Path) -> bool:
    try:
        path.resolve().relative_to(parent.resolve())
        return True
    except ValueError:
        return False


def _write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _load_json(path: Path) -> Any | None:
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None


def _load_manifest(ws_dir: Path) -> dict[str, Any]:
    manifest_path = ws_dir / MANIFEST_NAME
    data = _load_json(manifest_path)
    if not isinstance(data, dict):
        return {
            "schema_version": MANIFEST_VERSION,
            "title": ws_dir.name,
            "paths": dict(DEFAULT_PATHS),
            "oracle": {"service": "orcl", "dmp_file": "practicum_backup.dmp"},
            "ppt": {"expected_minutes": 5},
        }
    paths = dict(DEFAULT_PATHS)
    if isinstance(data.get("paths"), dict):
        for k, v in data["paths"].items():
            if isinstance(k, str) and isinstance(v, str) and v.strip():
                paths[k] = v.strip()
    data["paths"] = paths
    oracle = data.get("oracle")
    if not isinstance(oracle, dict):
        oracle = {}
    data["oracle"] = {
        "service": str(oracle.get("service") or "orcl"),
        "dmp_file": str(oracle.get("dmp_file") or "practicum_backup.dmp"),
    }
    ppt = data.get("ppt")
    if not isinstance(ppt, dict):
        ppt = {}
    exp_min = ppt.get("expected_minutes", 5)
    try:
        exp_min_f = float(exp_min)
    except (TypeError, ValueError):
        exp_min_f = 5.0
    data["ppt"] = {"expected_minutes": exp_min_f}
    return data


def _dd_has_content(dd_path: Path) -> bool:
    data = _load_json(dd_path)
    if not isinstance(data, dict):
        return False
    keys = ("data_items", "data_structures", "data_flows", "processes", "data_stores")
    return any(isinstance(data.get(k), list) and len(data[k]) > 0 for k in keys)


def _relations_has_content(rel_path: Path) -> bool:
    data = _load_json(rel_path)
    if not isinstance(data, dict):
        return False
    rels = data.get("relations")
    return isinstance(rels, list) and len(rels) > 0


def _deck_has_content(deck_path: Path) -> bool:
    data = _load_json(deck_path)
    if not isinstance(data, dict):
        return False
    slides = data.get("slides")
    return isinstance(slides, list) and len(slides) > 0


def _list_json_files(directory: Path) -> list[Path]:
    if not directory.is_dir():
        return []
    return sorted(p for p in directory.iterdir() if p.is_file() and p.suffix.lower() == ".json")


def _list_top_sql_files(directory: Path) -> list[Path]:
    if not directory.is_dir():
        return []
    return sorted(p for p in directory.iterdir() if p.is_file() and p.suffix.lower() == ".sql")


def _pick_er_file(er_dir: Path) -> Path | None:
    files = _list_json_files(er_dir)
    if not files:
        return None
    exact = er_dir / "er_global.json"
    if exact in files:
        return exact
    for f in files:
        if "global" in f.stem.lower():
            return f
    return files[0]


def _pick_pptx_file(ppt_dir: Path, preferred: Path) -> Path | None:
    if preferred.is_file():
        return preferred
    if not ppt_dir.is_dir():
        return None
    found = sorted(p for p in ppt_dir.iterdir() if p.is_file() and p.suffix.lower() == ".pptx")
    return found[0] if found else None


def _run_cmd(cmd: list[str], cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        cmd,
        cwd=str(cwd) if cwd else None,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )


def _trim_output(text: str, max_lines: int = 20) -> str:
    lines = [line.rstrip() for line in text.strip().splitlines() if line.strip()]
    if len(lines) <= max_lines:
        return "\n".join(lines)
    head = lines[:max_lines]
    head.append(f"... ({len(lines) - max_lines} more line(s))")
    return "\n".join(head)


def _stage_result(
    stage: str,
    status: str,
    summary: str,
    *,
    details: dict[str, Any] | None = None,
    output: str = "",
) -> dict[str, Any]:
    item: dict[str, Any] = {
        "stage": stage,
        "status": status,  # PASS | FAIL | SKIPPED
        "summary": summary,
    }
    if details:
        item["details"] = details
    if output:
        item["output"] = output
    return item


def _seed_sample_sql(sql_src_dir: Path, service: str, dmp_file: str) -> list[str]:
    """Generate strict-passing sample Oracle 19c source SQL files via package_sql.py --init."""
    copied: list[str] = []
    if not ORACLE_PKG_SCRIPT.is_file():
        return copied
    with tempfile.TemporaryDirectory(prefix="nwafu_sql_seed_") as tmp:
        tmp_dir = Path(tmp)
        proc = _run_cmd(
            [
                sys.executable,
                str(ORACLE_PKG_SCRIPT),
                "--init",
                "--out-dir",
                str(tmp_dir),
                "--service",
                service,
                "--dmp-file",
                dmp_file,
            ]
        )
        if proc.returncode != 0:
            raise RuntimeError(f"Failed to seed sample SQL via package_sql.py: {proc.stderr.strip() or proc.stdout.strip()}")
        for name in ("01_schema.sql", "02_data.sql", "03_objects.sql", "04_verify.sql"):
            src = tmp_dir / name
            if src.is_file():
                dst = sql_src_dir / name
                shutil.copy2(src, dst)
                copied.append(str(dst.relative_to(sql_src_dir.parent.parent)))
    return copied


def cmd_init(args: argparse.Namespace) -> int:
    out_dir = Path(args.out).expanduser().resolve()
    if _is_inside(out_dir, SKILL_ROOT):
        msg = f"Refusing to initialize a student workspace inside the skill repo ({SKILL_ROOT}). Choose an external directory."
        if args.json:
            print(json.dumps({"ok": False, "error": msg}, ensure_ascii=False, indent=2))
        else:
            print(f"ERROR: {msg}", file=sys.stderr)
        return 1

    if out_dir.exists() and not out_dir.is_dir():
        msg = f"Output path exists and is not a directory: {out_dir}"
        if args.json:
            print(json.dumps({"ok": False, "error": msg}, ensure_ascii=False, indent=2))
        else:
            print(f"ERROR: {msg}", file=sys.stderr)
        return 1

    if out_dir.is_dir() and any(out_dir.iterdir()) and not args.force:
        msg = f"Output directory is not empty: {out_dir}. Pass --force to initialize into it."
        if args.json:
            print(json.dumps({"ok": False, "error": msg}, ensure_ascii=False, indent=2))
        else:
            print(f"ERROR: {msg}", file=sys.stderr)
        return 1

    # Create directory tree
    for key in (
        "tfd_dir",
        "dfd_dir",
        "er_dir",
        "diagrams_dir",
        "sql_src_dir",
        "sql_dist_dir",
        "report_dir",
        "tables_dir",
        "ppt_dir",
    ):
        (out_dir / DEFAULT_PATHS[key]).mkdir(parents=True, exist_ok=True)

    manifest = {
        "schema_version": MANIFEST_VERSION,
        "title": args.title,
        "created_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "sample_seeded": bool(args.with_sample),
        "paths": dict(DEFAULT_PATHS),
        "oracle": {
            "service": args.service,
            "dmp_file": args.dmp_file,
        },
        "ppt": {
            "expected_minutes": args.expected_minutes,
        },
    }
    _write_json(out_dir / MANIFEST_NAME, manifest)

    created_notes: list[str] = []
    # Guide READMEs (non-.json / non-.sql so tool globs skip them cleanly)
    for rel, content in (
        ("specs/tfd/README.md", TFD_README),
        ("specs/dfd/README.md", DFD_README),
        ("specs/er/README.md", ER_README),
        ("sql/src/README.md", SQL_SRC_README),
        ("ppt/README.md", PPT_README),
    ):
        p = out_dir / rel
        p.write_text(content, encoding="utf-8")
        created_notes.append(rel)

    # Starter Typst report & slides (copied when present)
    copied_files: list[str] = []
    if TYPST_REPORT_STARTER.is_file():
        dst = out_dir / "report" / "report.typ"
        shutil.copy2(TYPST_REPORT_STARTER, dst)
        copied_files.append("report/report.typ")
    if TYPST_SLIDES_STARTER.is_file():
        dst = out_dir / "ppt" / "slides.typ"
        shutil.copy2(TYPST_SLIDES_STARTER, dst)
        copied_files.append("ppt/slides.typ")

    if args.with_sample:
        # 1. Sample TFD
        if SAMPLE_TFD_PATH.is_file():
            shutil.copy2(SAMPLE_TFD_PATH, out_dir / "specs" / "tfd" / SAMPLE_TFD_PATH.name)
            copied_files.append(f"specs/tfd/{SAMPLE_TFD_PATH.name}")
        # 2. Sample DFD (3-layer valid project)
        for p in sorted(QA_VALID_DIR.glob("dfd_*.json")):
            shutil.copy2(p, out_dir / "specs" / "dfd" / p.name)
            copied_files.append(f"specs/dfd/{p.name}")
        # 3. Sample ER (global from valid_project + optional local)
        er_global = QA_VALID_DIR / "er_global.json"
        if er_global.is_file():
            shutil.copy2(er_global, out_dir / "specs" / "er" / er_global.name)
            copied_files.append("specs/er/er_global.json")
        # 4. Sample DD & Relations
        for name in ("dd.json", "relations.json"):
            src = QA_VALID_DIR / name
            if src.is_file():
                shutil.copy2(src, out_dir / "specs" / name)
                copied_files.append(f"specs/{name}")
        # 5. Sample Oracle 19c SQL sources
        copied_files.extend(_seed_sample_sql(out_dir / "sql" / "src", args.service, args.dmp_file))
        # 6. Sample defense deck
        if SAMPLE_DECK_PATH.is_file():
            shutil.copy2(SAMPLE_DECK_PATH, out_dir / "ppt" / "deck.json")
            copied_files.append("ppt/deck.json")
    else:
        _write_json(out_dir / "specs" / "dd.json", EMPTY_DD)
        _write_json(out_dir / "specs" / "relations.json", EMPTY_RELATIONS)
        copied_files.extend(["specs/dd.json", "specs/relations.json"])

    payload = {
        "ok": True,
        "workspace": str(out_dir),
        "title": args.title,
        "with_sample": bool(args.with_sample),
        "manifest": MANIFEST_NAME,
        "files_written": copied_files + created_notes,
    }
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        mode = "sample-seeded" if args.with_sample else "clean scaffold"
        print(f"Initialized NWAFU DB practicum workspace ({mode}): {out_dir}")
        print(f"  Title: {args.title}")
        print(f"  Manifest: {MANIFEST_NAME}")
        print(f"  Files written: {len(payload['files_written'])}")
        print("Next:")
        print(f"  python3 {Path(__file__).name} build --dir \"{out_dir}\" --encoding both")
        print(f"  python3 {Path(__file__).name} check --dir \"{out_dir}\" --strict")
    return 0


def _build_diagrams(ws_dir: Path, paths: dict[str, str], strict: bool) -> dict[str, Any]:
    if not EDRAW_SCRIPT.is_file():
        return _stage_result("diagrams", "SKIPPED", f"Tool missing: {EDRAW_SCRIPT.name}")

    mode_dirs = (
        ("tfd", ws_dir / paths["tfd_dir"]),
        ("dfd", ws_dir / paths["dfd_dir"]),
        ("er", ws_dir / paths["er_dir"]),
    )
    specs_to_run: list[tuple[str, Path]] = []
    for mode, directory in mode_dirs:
        for spec_file in _list_json_files(directory):
            specs_to_run.append((mode, spec_file))

    if not specs_to_run:
        return _stage_result("diagrams", "SKIPPED", "No TFD/DFD/ER JSON specs authored yet")

    out_root = ws_dir / paths["diagrams_dir"]
    emitted: list[str] = []
    errors: list[str] = []
    per_mode: dict[str, int] = {"tfd": 0, "dfd": 0, "er": 0}

    for mode, spec_file in specs_to_run:
        mode_out = out_root / mode
        mode_out.mkdir(parents=True, exist_ok=True)
        out_edx = mode_out / f"{spec_file.stem}.edx"
        out_svg = mode_out / f"{spec_file.stem}.svg"
        cmd = [
            sys.executable,
            str(EDRAW_SCRIPT),
            "--mode",
            mode,
            "--spec",
            str(spec_file),
            "--out-edx",
            str(out_edx),
            "--out-svg",
            str(out_svg),
        ]
        if strict:
            cmd.append("--strict")
        proc = _run_cmd(cmd)
        if proc.returncode != 0:
            err_msg = _trim_output(proc.stderr or proc.stdout, max_lines=6)
            errors.append(f"[{mode}] {spec_file.name}: {err_msg or f'exit {proc.returncode}'}")
        else:
            per_mode[mode] += 1
            emitted.append(str(out_edx.relative_to(ws_dir)))
            if out_svg.is_file():
                emitted.append(str(out_svg.relative_to(ws_dir)))
            else:
                for p in sorted(mode_out.glob(f"{spec_file.stem}_p*.svg")):
                    emitted.append(str(p.relative_to(ws_dir)))

    counts_desc = ", ".join(f"{m.upper()}={c}" for m, c in per_mode.items() if c > 0)
    if errors:
        return _stage_result(
            "diagrams",
            "FAIL",
            f"{len(errors)}/{len(specs_to_run)} spec(s) failed ({counts_desc or 'none ok'})",
            details={"emitted": emitted, "counts": per_mode},
            output="\n".join(errors),
        )
    return _stage_result(
        "diagrams",
        "PASS",
        f"Built {len(specs_to_run)} spec(s) ({counts_desc}) -> {len(emitted)} file(s)",
        details={"emitted": emitted, "counts": per_mode},
    )


def _build_tables(ws_dir: Path, paths: dict[str, str]) -> dict[str, Any]:
    if not RENDER_SCRIPT.is_file():
        return _stage_result("tables", "SKIPPED", f"Tool missing: {RENDER_SCRIPT.name}")

    dd_path = ws_dir / paths["dd_file"]
    rel_path = ws_dir / paths["relations_file"]
    has_dd = _dd_has_content(dd_path)
    has_rel = _relations_has_content(rel_path)

    if not has_dd and not has_rel:
        return _stage_result("tables", "SKIPPED", "dd.json and relations.json are empty or missing")

    out_dir = ws_dir / paths["tables_dir"]
    out_dir.mkdir(parents=True, exist_ok=True)
    cmd = [
        sys.executable,
        str(RENDER_SCRIPT),
        "--format",
        "both",
        "--out-dir",
        str(out_dir),
    ]
    if has_dd:
        cmd.extend(["--dd", str(dd_path)])
    if has_rel:
        cmd.extend(["--relations", str(rel_path)])

    proc = _run_cmd(cmd)
    if proc.returncode != 0:
        return _stage_result(
            "tables",
            "FAIL",
            f"render_tables.py exited {proc.returncode}",
            output=_trim_output(proc.stderr or proc.stdout),
        )
    emitted = [str(p.relative_to(ws_dir)) for p in sorted(out_dir.iterdir()) if p.is_file()]
    sources = [name for ok, name in ((has_dd, "dd.json"), (has_rel, "relations.json")) if ok]
    return _stage_result(
        "tables",
        "PASS",
        f"Rendered {' + '.join(sources)} -> {len(emitted)} file(s) in {paths['tables_dir']}/",
        details={"emitted": emitted},
    )


def _build_sql(
    ws_dir: Path,
    paths: dict[str, str],
    oracle_cfg: dict[str, str],
    *,
    encoding: str,
    strict: bool,
    force: bool,
) -> dict[str, Any]:
    if not ORACLE_PKG_SCRIPT.is_file():
        return _stage_result("sql", "SKIPPED", f"Tool missing: {ORACLE_PKG_SCRIPT.name}")

    sql_src = ws_dir / paths["sql_src_dir"]
    sql_files = list(sql_src.rglob("*.sql")) if sql_src.is_dir() else []
    if not sql_files:
        return _stage_result("sql", "SKIPPED", f"No .sql files in {paths['sql_src_dir']}/")

    sql_dist = ws_dir / paths["sql_dist_dir"]
    cmd = [
        sys.executable,
        str(ORACLE_PKG_SCRIPT),
        "--from-dir",
        str(sql_src),
        "--out-dir",
        str(sql_dist),
        "--service",
        oracle_cfg["service"],
        "--dmp-file",
        oracle_cfg["dmp_file"],
        "--encoding",
        encoding,
    ]
    if strict:
        cmd.append("--strict")
    if force:
        cmd.append("--force")

    proc = _run_cmd(cmd)
    if proc.returncode != 0:
        return _stage_result(
            "sql",
            "FAIL",
            f"package_sql.py exited {proc.returncode} (encoding={encoding})",
            output=_trim_output(proc.stderr or proc.stdout),
        )
    emitted = [
        str(p.relative_to(ws_dir))
        for p in sorted(sql_dist.rglob("*"))
        if p.is_file()
    ]
    return _stage_result(
        "sql",
        "PASS",
        f"Packaged {len(sql_files)} src SQL file(s) -> {len(emitted)} dist file(s) (encoding={encoding})",
        details={"encoding": encoding, "emitted": emitted},
    )


def _build_ppt(ws_dir: Path, paths: dict[str, str]) -> dict[str, Any]:
    if not PPT_BUILD_SCRIPT.is_file():
        return _stage_result("ppt", "SKIPPED", f"Tool missing: {PPT_BUILD_SCRIPT.name}")

    deck_path = ws_dir / paths["ppt_deck_file"]
    if not _deck_has_content(deck_path):
        return _stage_result("ppt", "SKIPPED", f"No authored slide deck at {paths['ppt_deck_file']}")

    out_pptx = ws_dir / paths["ppt_out_file"]
    out_pptx.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        sys.executable,
        str(PPT_BUILD_SCRIPT),
        "--spec",
        str(deck_path),
        "--out",
        str(out_pptx),
    ]
    proc = _run_cmd(cmd)
    if proc.returncode != 0:
        return _stage_result(
            "ppt",
            "FAIL",
            f"build_pptx.py exited {proc.returncode}",
            output=_trim_output(proc.stderr or proc.stdout),
        )
    return _stage_result(
        "ppt",
        "PASS",
        f"Built {paths['ppt_out_file']} from {paths['ppt_deck_file']}",
        details={"emitted": [paths["ppt_out_file"]]},
    )


def _print_dashboard(title: str, ws_dir: Path, stages: list[dict[str, Any]]) -> None:
    print(f"{title}: {ws_dir}")
    print("-" * 64)
    for st in stages:
        tag = f"[{st['status']:<7}]"
        print(f"{tag} {st['stage']:<10} {st['summary']}")
        if st.get("output"):
            for line in st["output"].splitlines():
                print(f"          {line}")
    print("-" * 64)
    n_pass = sum(1 for s in stages if s["status"] == "PASS")
    n_fail = sum(1 for s in stages if s["status"] == "FAIL")
    n_skip = sum(1 for s in stages if s["status"] == "SKIPPED")
    overall = "PASS" if n_fail == 0 else "FAIL"
    print(f"Overall: {overall} (PASS={n_pass}, FAIL={n_fail}, SKIPPED={n_skip})")


def cmd_build(args: argparse.Namespace) -> int:
    ws_dir = Path(args.dir).expanduser().resolve()
    if not ws_dir.is_dir():
        msg = f"Workspace directory not found: {ws_dir}"
        if args.json:
            print(json.dumps({"ok": False, "error": msg}, ensure_ascii=False, indent=2))
        else:
            print(f"ERROR: {msg}", file=sys.stderr)
        return 1

    manifest = _load_manifest(ws_dir)
    paths = manifest["paths"]
    selected = ("diagrams", "tables", "sql", "ppt") if args.only == "all" else (args.only,)

    stages: list[dict[str, Any]] = []
    for name in selected:
        if name == "diagrams":
            stages.append(_build_diagrams(ws_dir, paths, strict=args.strict))
        elif name == "tables":
            stages.append(_build_tables(ws_dir, paths))
        elif name == "sql":
            stages.append(
                _build_sql(
                    ws_dir,
                    paths,
                    manifest["oracle"],
                    encoding=args.encoding,
                    strict=args.strict,
                    force=args.force,
                )
            )
        elif name == "ppt":
            stages.append(_build_ppt(ws_dir, paths))

    ok = all(s["status"] != "FAIL" for s in stages)
    if args.json:
        print(
            json.dumps(
                {
                    "ok": ok,
                    "workspace": str(ws_dir),
                    "only": args.only,
                    "encoding": args.encoding,
                    "stages": stages,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    else:
        _print_dashboard("Practicum Build", ws_dir, stages)

    return 0 if ok else 1


def _check_qa(ws_dir: Path, paths: dict[str, str], strict: bool) -> dict[str, Any]:
    if not QA_SCRIPT.is_file():
        return _stage_result("qa", "SKIPPED", f"Tool missing: {QA_SCRIPT.name}")

    dfd_dir = ws_dir / paths["dfd_dir"]
    has_dfd = bool(_list_json_files(dfd_dir))
    dd_path = ws_dir / paths["dd_file"]
    has_dd = _dd_has_content(dd_path)
    er_file = _pick_er_file(ws_dir / paths["er_dir"])
    rel_path = ws_dir / paths["relations_file"]
    has_rel = _relations_has_content(rel_path)

    if not any((has_dfd, has_dd, er_file, has_rel)):
        return _stage_result("qa", "SKIPPED", "No DFD/DD/ER/relations specs authored yet")

    cmd = [sys.executable, str(QA_SCRIPT), "--json"]
    checked: list[str] = []
    if has_dfd:
        cmd.extend(["--dfd-dir", str(dfd_dir)])
        checked.append("DFD")
    if has_dd:
        cmd.extend(["--dd", str(dd_path)])
        checked.append("DD")
    if er_file:
        cmd.extend(["--er", str(er_file)])
        checked.append("ER")
    if has_rel:
        cmd.extend(["--relations", str(rel_path)])
        checked.append("REL")
    if strict:
        cmd.append("--strict")

    proc = _run_cmd(cmd)
    parsed = None
    try:
        parsed = json.loads(proc.stdout)
    except Exception:
        pass

    if isinstance(parsed, dict) and isinstance(parsed.get("counts"), dict):
        cnt = parsed["counts"]
        errs = int(cnt.get("errors", 0))
        warns = int(cnt.get("warnings", 0))
        status = "PASS" if proc.returncode == 0 else "FAIL"
        summary = f"Checked {'/'.join(checked)}: {errs} error(s), {warns} warning(s)"
        detail_lines: list[str] = []
        if status == "FAIL":
            for iss in parsed.get("issues", []):
                if iss.get("severity") in ("error", "warning"):
                    detail_lines.append(
                        f"{str(iss.get('severity')).upper()} {iss.get('code')}: {iss.get('message')}"
                    )
        return _stage_result(
            "qa",
            status,
            summary,
            details={"checked": checked, "counts": cnt},
            output=_trim_output("\n".join(detail_lines), max_lines=12),
        )

    return _stage_result(
        "qa",
        "PASS" if proc.returncode == 0 else "FAIL",
        f"check_artifacts.py exited {proc.returncode} ({'/'.join(checked)})",
        output=_trim_output(proc.stderr or proc.stdout),
    )


def _check_oracle(ws_dir: Path, paths: dict[str, str], strict: bool) -> dict[str, Any]:
    if not ORACLE_VAL_SCRIPT.is_file():
        return _stage_result("oracle", "SKIPPED", f"Tool missing: {ORACLE_VAL_SCRIPT.name}")

    dist_dir = ws_dir / paths["sql_dist_dir"]
    src_dir = ws_dir / paths["sql_src_dir"]

    # Prefer packaged sql/dist/ directory (validate_oracle_sql.py auto-separates gbk/ mirror
    # to check ORC-E01 garble without double-counting rows or noisy mixed-encoding warnings).
    dist_sql = _list_top_sql_files(dist_dir)
    if dist_sql:
        targets = [dist_dir]
        label = paths["sql_dist_dir"]
        file_count = len(list(dist_dir.rglob("*.sql")))
    else:
        src_sql = sorted(src_dir.rglob("*.sql")) if src_dir.is_dir() else []
        targets = [src_dir] if src_sql else []
        label = paths["sql_src_dir"]
        file_count = len(src_sql)

    if not targets:
        return _stage_result("oracle", "SKIPPED", "No .sql files in sql/dist/ or sql/src/")

    cmd = [sys.executable, str(ORACLE_VAL_SCRIPT), *[str(p) for p in targets], "--json"]
    if strict:
        cmd.append("--strict")

    proc = _run_cmd(cmd)
    parsed = None
    try:
        parsed = json.loads(proc.stdout)
    except Exception:
        pass

    if isinstance(parsed, dict) and isinstance(parsed.get("summary"), dict):
        s = parsed["summary"]
        errs = int(s.get("error_count", 0))
        warns = int(s.get("warning_count", 0))
        status = "PASS" if proc.returncode == 0 else "FAIL"
        summary = f"Scanned {file_count} file(s) in {label}/: {errs} error(s), {warns} warning(s)"
        detail_lines: list[str] = []
        if status == "FAIL":
            for iss in parsed.get("issues", []):
                detail_lines.append(
                    f"[{iss.get('severity')}] {iss.get('code')} {Path(str(iss.get('file', ''))).name}:{iss.get('line')} - {iss.get('message')}"
                )
        return _stage_result(
            "oracle",
            status,
            summary,
            details={"source": label, "files": file_count, "error_count": errs, "warning_count": warns},
            output=_trim_output("\n".join(detail_lines), max_lines=12),
        )

    return _stage_result(
        "oracle",
        "PASS" if proc.returncode == 0 else "FAIL",
        f"validate_oracle_sql.py exited {proc.returncode} ({label})",
        output=_trim_output(proc.stderr or proc.stdout),
    )


def _check_ppt(ws_dir: Path, paths: dict[str, str], ppt_cfg: dict[str, Any], strict: bool) -> dict[str, Any]:
    if not PPT_AUDIT_SCRIPT.is_file():
        return _stage_result("ppt", "SKIPPED", f"Tool missing: {PPT_AUDIT_SCRIPT.name}")

    pptx_file = _pick_pptx_file(ws_dir / paths["ppt_dir"], ws_dir / paths["ppt_out_file"])
    if pptx_file is None:
        return _stage_result("ppt", "SKIPPED", f"No built .pptx found under {paths['ppt_dir']}/")

    fail_on = "medium" if strict else "high"
    expected_minutes = str(ppt_cfg.get("expected_minutes", 5))
    with tempfile.TemporaryDirectory(prefix="nwafu_ppt_audit_") as tmp:
        json_out = Path(tmp) / "audit.json"
        cmd = [
            sys.executable,
            str(PPT_AUDIT_SCRIPT),
            str(pptx_file),
            "--expected-minutes",
            expected_minutes,
            "--fail-on",
            fail_on,
            "--json",
            str(json_out),
        ]
        proc = _run_cmd(cmd)
        parsed = _load_json(json_out)

    if isinstance(parsed, dict) and isinstance(parsed.get("finding_counts"), dict):
        fc = parsed["finding_counts"]
        high = int(fc.get("high", 0))
        med = int(fc.get("medium", 0))
        low = int(fc.get("low", 0))
        est = parsed.get("estimated_speaking_minutes", 0)
        slides = parsed.get("slide_count", 0)
        status = "PASS" if proc.returncode == 0 else "FAIL"
        summary = (
            f"{pptx_file.relative_to(ws_dir)} ({slides} slides, ~{est} min): "
            f"high={high}, medium={med}, low={low} (fail-on={fail_on})"
        )
        detail_lines: list[str] = []
        if status == "FAIL":
            for f in parsed.get("findings", []):
                slide_lbl = f"s{f['slide']}" if f.get("slide") else "deck"
                detail_lines.append(f"[{str(f.get('severity')).upper()}] {slide_lbl} {f.get('code')}: {f.get('message')}")
        return _stage_result(
            "ppt",
            status,
            summary,
            details={"file": str(pptx_file.relative_to(ws_dir)), "finding_counts": fc, "estimated_minutes": est},
            output=_trim_output("\n".join(detail_lines), max_lines=12),
        )

    return _stage_result(
        "ppt",
        "PASS" if proc.returncode == 0 else "FAIL",
        f"audit_pptx_quality.py exited {proc.returncode}",
        output=_trim_output(proc.stderr or proc.stdout),
    )


def cmd_check(args: argparse.Namespace) -> int:
    ws_dir = Path(args.dir).expanduser().resolve()
    if not ws_dir.is_dir():
        msg = f"Workspace directory not found: {ws_dir}"
        if args.json:
            print(json.dumps({"ok": False, "error": msg}, ensure_ascii=False, indent=2))
        else:
            print(f"ERROR: {msg}", file=sys.stderr)
        return 1

    manifest = _load_manifest(ws_dir)
    paths = manifest["paths"]
    stages = [
        _check_qa(ws_dir, paths, strict=args.strict),
        _check_oracle(ws_dir, paths, strict=args.strict),
        _check_ppt(ws_dir, paths, manifest["ppt"], strict=args.strict),
    ]

    ok = all(s["status"] != "FAIL" for s in stages)
    if args.json:
        print(
            json.dumps(
                {
                    "ok": ok,
                    "workspace": str(ws_dir),
                    "strict": bool(args.strict),
                    "stages": stages,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    else:
        _print_dashboard("Practicum Check", ws_dir, stages)

    return 0 if ok else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Unified workspace bootstrapper & build/check orchestrator for nwafu-db-practicum."
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_init = sub.add_parser("init", help="Initialize a clean external student practicum workspace.")
    p_init.add_argument("--title", required=True, help="Practicum project title (课题名).")
    p_init.add_argument("--out", required=True, help="Target workspace directory (outside the skill repo).")
    p_init.add_argument("--with-sample", action="store_true", help="Copy valid starter samples so build & check run immediately.")
    p_init.add_argument("--force", action="store_true", help="Allow initializing into an existing non-empty directory.")
    p_init.add_argument("--service", default="orcl", help="Oracle service name placeholder (default: orcl).")
    p_init.add_argument("--dmp-file", default="practicum_backup.dmp", help="Oracle exp/imp .dmp filename placeholder.")
    p_init.add_argument("--expected-minutes", type=float, default=5.0, help="Target defense talk length in minutes (default: 5).")
    p_init.add_argument("--json", action="store_true", help="Emit machine-readable JSON output.")
    p_init.set_defaults(func=cmd_init)

    p_build = sub.add_parser("build", help="Detect authored specs and build all ready deliverables.")
    p_build.add_argument("--dir", required=True, help="Path to the student practicum workspace.")
    p_build.add_argument(
        "--encoding",
        choices=("utf8", "utf8-bom", "gbk", "both"),
        default="both",
        help="Oracle SQL bundle encoding (default: both).",
    )
    p_build.add_argument(
        "--only",
        choices=("diagrams", "tables", "sql", "ppt", "all"),
        default="all",
        help="Build only a single stage or all ready stages (default: all).",
    )
    p_build.add_argument("--strict", action="store_true", help="Forward --strict to Edraw and Oracle packaging checks.")
    p_build.add_argument("--force", action="store_true", help="Forward --force to Oracle SQL packager.")
    p_build.add_argument("--json", action="store_true", help="Emit machine-readable JSON output.")
    p_build.set_defaults(func=cmd_build)

    p_check = sub.add_parser("check", help="Run all applicable QA, Oracle SQL, and PPTX audits.")
    p_check.add_argument("--dir", required=True, help="Path to the student practicum workspace.")
    p_check.add_argument("--strict", action="store_true", help="Treat warnings / medium findings as failures.")
    p_check.add_argument("--json", action="store_true", help="Emit machine-readable JSON output.")
    p_check.set_defaults(func=cmd_check)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
