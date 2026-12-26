#!/usr/bin/env python3
"""Unified workspace bootstrapper & build/check orchestrator for nwafu-db-practicum.

Pure Python 3 standard library, cross-platform (macOS / Linux / Windows).
Never writes student artifacts into the skill repository itself.

Subcommands:
  init   Initialize a clean external student practicum workspace.
  build  Detect authored specs and build all ready deliverables transactionally.
  check  Run all applicable QA, Oracle SQL, PPTX, freshness & release audits.

Usage:
  python3 scripts/practicum.py init --title "实验室设备借用管理系统" --out ~/practicum-lab
  python3 scripts/practicum.py init --title "玩具进销存管理系统" --out /tmp/demo --with-sample
  python3 scripts/practicum.py build --dir ~/practicum-lab --encoding both
  python3 scripts/practicum.py check --dir ~/practicum-lab --profile release --strict
"""

from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import os
import re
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
QA_DIR = SKILL_ROOT / "scripts" / "qa"
if str(QA_DIR) not in sys.path:
    sys.path.insert(0, str(QA_DIR))

from json_schema import JsonLoadResult, load_json_strict, validate_against_schema  # noqa: E402

MANIFEST_NAME = "practicum.json"
BUILD_MANIFEST_NAME = "build_manifest.json"
SQL_MANIFEST_NAME = "sql_manifest.json"
MANAGED_MARKER = ".practicum-managed"
STAGING_DIR_NAME = ".staging_deliverables"
PREV_DELIV_DIR_NAME = ".prev_deliverables"
MANIFEST_VERSION = 1

# Sub-tool paths relative to the skill repo root
EDRAW_SCRIPT = SKILL_ROOT / "scripts" / "edraw" / "generate_edraw.py"
RENDER_SCRIPT = SKILL_ROOT / "scripts" / "render" / "render_tables.py"
ORACLE_PKG_SCRIPT = SKILL_ROOT / "scripts" / "oracle" / "package_sql.py"
ORACLE_VAL_SCRIPT = SKILL_ROOT / "scripts" / "oracle" / "validate_oracle_sql.py"
QA_SCRIPT = SKILL_ROOT / "scripts" / "qa" / "check_artifacts.py"
PPT_BUILD_SCRIPT = SKILL_ROOT / "scripts" / "ppt" / "build_pptx.py"
PPT_AUDIT_SCRIPT = SKILL_ROOT / "scripts" / "ppt" / "audit_pptx_quality.py"
PPT_PREVIEW_SCRIPT = SKILL_ROOT / "scripts" / "ppt" / "render_pptx_preview.py"

# Unified golden sample (玩具进销存管理系统)
SAMPLE_TOY_DIR = SKILL_ROOT / "templates" / "sample_toy"
QA_VALID_DIR = SKILL_ROOT / "scripts" / "qa" / "examples" / "valid_project"

DEFAULT_PATHS = {
    "tfd_dir": "specs/tfd",
    "dfd_dir": "specs/dfd",
    "er_dir": "specs/er",
    "dd_file": "specs/dd.json",
    "relations_file": "specs/relations.json",
    "facts_file": "specs/project_facts.json",
    "diagrams_dir": "diagrams",
    "sql_src_dir": "sql/src",
    "sql_dist_dir": "sql/dist",
    "report_dir": "report",
    "tables_dir": "report/tables",
    "ppt_dir": "ppt",
    "ppt_deck_file": "ppt/deck.json",
    "ppt_out_file": "ppt/defense.pptx",
    "deliverables_dir": "交付成品",
}

SOURCE_PATH_KEYS = (
    "tfd_dir",
    "dfd_dir",
    "er_dir",
    "dd_file",
    "relations_file",
    "facts_file",
    "sql_src_dir",
    "report_dir",
    "ppt_dir",
    "ppt_deck_file",
)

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
运行 `build` 后，当存在多份 TFD 规格时会自动在 `diagrams/tfd/` 下合成单个多页签 `tfd_all_tabs.edx` 及各页 `.svg` 预览；单份规格输出同名 `.edx` 与 `.svg`。
"""

DFD_README = """# DFD 数据流程图规格目录 (`specs/dfd/`)

在此放置顶层（0层）、1层与2层 DFD 的 `*.json` 文件（如 `dfd_l0.json`、`dfd_l1.json`、`dfd_l2_p1.json`）。
运行 `build` 后，多份单页规格会按 `第一层 → 第二层 → 第三层` 自动在 `diagrams/dfd/` 下合成单个多页签 `dfd_all_tabs.edx` 及各页 `.svg` 预览（自动忽略目录内 `*_bundle.json` 包装文件）；运行 `check` 会自动核验层次平衡与红线。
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

运行 `build --encoding both` 后，会在 `sql/dist/UTF8/` 与 `sql/dist/GBK/` 生成分编码镜像包及 `sql_manifest.json`。
"""

PPT_README = """# 答辩演示文稿目录 (`ppt/`)

- `deck.json`：可选的 5 分钟答辩文稿 JSON 规格（运行 `build` 后生成可编辑 `defense.pptx`）
- `defense.pptx`：由 `build_pptx.py` 自动生成并经质量审计的 16:9 演示文稿
- `slides.typ`：可选的 Typst 16:9 幻灯片源码（仅在使用 Typst 幻灯片时放置）
"""

_NATURAL_NUM_RE = re.compile(r"(\d+)")
_DFD_BOUNDARY_RE = re.compile(r"^P(\d+)(?:\.(\d+))?$", re.IGNORECASE)


# ---------------------------------------------------------------------------
# Filesystem safety, ownership markers & hashing
# ---------------------------------------------------------------------------
def _utc_now() -> str:
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _is_inside(path: Path, parent: Path) -> bool:
    try:
        path.resolve().relative_to(parent.resolve())
        return True
    except ValueError:
        return False


def _paths_overlap(a: Path, b: Path) -> bool:
    ra = a.resolve()
    rb = b.resolve()
    return ra == rb or _is_inside(ra, rb) or _is_inside(rb, ra)


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _write_managed_marker(directory: Path, role: str) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    marker_path = directory / MANAGED_MARKER
    payload = {
        "tool": "nwafu-db-practicum",
        "schema_version": MANIFEST_VERSION,
        "role": role,
        "created_at": _utc_now(),
    }
    marker_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _has_managed_marker(directory: Path) -> bool:
    marker = directory / MANAGED_MARKER
    if not marker.is_file():
        return False
    res = load_json_strict(marker)
    return res.status == "READY" and isinstance(res.data, dict) and res.data.get("tool") == "nwafu-db-practicum"


def _safe_rmtree(target: Path, ws_root: Path, *, require_marker: bool = True) -> None:
    """Safely delete a managed directory strictly inside ws_root."""
    resolved_ws = ws_root.resolve()
    if target.is_symlink():
        raise RuntimeError(f"Refusing to delete symlink path: {target}")
    resolved_target = target.resolve()
    if resolved_target == resolved_ws or not _is_inside(resolved_target, resolved_ws):
        raise RuntimeError(f"Refusing to delete path outside workspace ({resolved_ws}): {resolved_target}")
    if not target.exists():
        return
    if not target.is_dir():
        raise RuntimeError(f"Refusing to rmtree non-directory path: {target}")
    if require_marker and any(target.iterdir()):
        if not _has_managed_marker(target) and not _has_managed_marker(target.parent):
            raise RuntimeError(
                f"Refusing to delete unmanaged non-empty directory without {MANAGED_MARKER}: {target}"
            )
    shutil.rmtree(target)


def _validate_and_resolve_paths(ws_dir: Path, raw_paths: dict[str, str]) -> dict[str, str]:
    """Validate that every configured path stays inside ws_dir and deliverables doesn't overlap sources."""
    ws_root = ws_dir.resolve()
    resolved: dict[str, Path] = {}

    for key, val in raw_paths.items():
        if not isinstance(val, str) or not val.strip():
            raise ValueError(f"Invalid empty path for '{key}' in {MANIFEST_NAME}")
        raw_p = Path(val.strip()).expanduser()
        cand = raw_p.resolve() if raw_p.is_absolute() else (ws_root / raw_p).resolve()
        if not _is_inside(cand, ws_root):
            raise ValueError(
                f"Path escape rejected for '{key}' = '{val}': resolves outside workspace ({ws_root})"
            )
        # Also catch raw parent symlink pointing outside even if target does not exist yet
        if not raw_p.is_absolute():
            joined = ws_root / raw_p
            if joined.is_symlink():
                target = joined.resolve()
                if not _is_inside(target, ws_root):
                    raise ValueError(
                        f"Symlink escape rejected for '{key}' = '{val}': points outside workspace ({ws_root})"
                    )
        resolved[key] = cand

    deliv = resolved["deliverables_dir"]
    if deliv == ws_root:
        raise ValueError("Configured 'deliverables_dir' must not equal the workspace root directory.")

    for key in SOURCE_PATH_KEYS:
        if key in resolved and _paths_overlap(deliv, resolved[key]):
            raise ValueError(
                f"Configured 'deliverables_dir' ('{raw_paths['deliverables_dir']}') overlaps source path "
                f"'{key}' ('{raw_paths[key]}'). Choose an isolated deliverables directory."
            )
    for key in ("diagrams_dir", "sql_dist_dir", "tables_dir"):
        if key in resolved and _paths_overlap(deliv, resolved[key]):
            raise ValueError(
                f"Configured 'deliverables_dir' ('{raw_paths['deliverables_dir']}') overlaps build output "
                f"'{key}' ('{raw_paths[key]}'). Choose an isolated deliverables directory."
            )
    return raw_paths


def _load_manifest_strict(ws_dir: Path) -> tuple[dict[str, Any], JsonLoadResult]:
    """Load practicum.json strictly.

    - MISSING: returns default manifest (caller decides whether MISSING is allowed in draft/release).
    - EMPTY / INVALID: raises ValueError with exact filename + lineno:colno.
    - READY: validates paths stay inside workspace and deliverables do not overlap sources.
    """
    manifest_path = ws_dir / MANIFEST_NAME
    res = load_json_strict(manifest_path)
    if res.status in ("EMPTY", "INVALID"):
        raise ValueError(res.format_error())
    if res.status == "MISSING":
        defaults = {
            "schema_version": MANIFEST_VERSION,
            "title": ws_dir.name,
            "paths": dict(DEFAULT_PATHS),
            "oracle": {"service": "orcl", "dmp_file": "practicum_backup.dmp"},
            "ppt": {"expected_minutes": 5.0},
        }
        return defaults, res

    if not isinstance(res.data, dict):
        raise ValueError(f"Invalid {MANIFEST_NAME}: top-level value must be a JSON object")

    data = dict(res.data)
    paths = dict(DEFAULT_PATHS)
    raw_paths = data.get("paths")
    if raw_paths is not None and not isinstance(raw_paths, dict):
        raise ValueError(f"Invalid {MANIFEST_NAME}: 'paths' must be a JSON object")
    if isinstance(raw_paths, dict):
        for k, v in raw_paths.items():
            if not isinstance(k, str):
                continue
            if not isinstance(v, str) or not v.strip():
                raise ValueError(f"Invalid {MANIFEST_NAME}: 'paths.{k}' must be a non-empty string")
            paths[k] = v.strip()
    _validate_and_resolve_paths(ws_dir, paths)
    data["paths"] = paths

    oracle = data.get("oracle")
    if not isinstance(oracle, dict):
        oracle = {}
    data["oracle"] = {
        "service": str(oracle.get("service") or "orcl"),
        "dmp_file": str(oracle.get("dmp_file") or "practicum_backup.dmp"),
        "encoding": str(oracle.get("encoding") or ""),
    }

    ppt = data.get("ppt")
    if not isinstance(ppt, dict):
        ppt = {}
    exp_min = ppt.get("expected_minutes", 5.0)
    try:
        exp_min_f = float(exp_min)
    except (TypeError, ValueError):
        exp_min_f = 5.0
    data["ppt"] = {"expected_minutes": exp_min_f}
    return data, res


# ---------------------------------------------------------------------------
# Strict JSON inspection helpers (no swallowed errors)
# ---------------------------------------------------------------------------
def _inspect_dd_file(dd_path: Path) -> tuple[str, JsonLoadResult]:
    res = load_json_strict(dd_path)
    if res.status != "READY":
        return res.status, res
    if not isinstance(res.data, dict):
        return "INVALID", JsonLoadResult("INVALID", dd_path, error="Top-level DD JSON must be an object")
    keys = ("data_items", "data_structures", "data_flows", "processes", "data_stores")
    has_data = any(isinstance(res.data.get(k), list) and len(res.data[k]) > 0 for k in keys)
    return ("READY" if has_data else "EMPTY_CONTENT"), res


def _inspect_relations_file(rel_path: Path) -> tuple[str, JsonLoadResult]:
    res = load_json_strict(rel_path)
    if res.status != "READY":
        return res.status, res
    if not isinstance(res.data, dict):
        return "INVALID", JsonLoadResult("INVALID", rel_path, error="Top-level relations JSON must be an object")
    rels = res.data.get("relations")
    has_data = isinstance(rels, list) and len(rels) > 0
    return ("READY" if has_data else "EMPTY_CONTENT"), res


def _inspect_deck_file(deck_path: Path) -> tuple[str, JsonLoadResult]:
    res = load_json_strict(deck_path)
    if res.status != "READY":
        return res.status, res
    if not isinstance(res.data, dict):
        return "INVALID", JsonLoadResult("INVALID", deck_path, error="Top-level deck JSON must be an object")
    slides = res.data.get("slides")
    has_data = isinstance(slides, list) and len(slides) > 0
    return ("READY" if has_data else "EMPTY_CONTENT"), res


def _inspect_facts_file(facts_path: Path) -> tuple[str, JsonLoadResult]:
    res = load_json_strict(facts_path)
    if res.status != "READY":
        return res.status, res
    if not isinstance(res.data, dict):
        return "INVALID", JsonLoadResult("INVALID", facts_path, error="Top-level project_facts JSON must be an object")
    return "READY", res


def _list_json_files(directory: Path) -> list[Path]:
    if not directory.is_dir():
        return []
    return sorted(p for p in directory.iterdir() if p.is_file() and p.suffix.lower() == ".json")


def _list_top_sql_files(directory: Path) -> list[Path]:
    if not directory.is_dir():
        return []
    return sorted(p for p in directory.iterdir() if p.is_file() and p.suffix.lower() == ".sql")


def _list_top_typ_files(directory: Path) -> list[Path]:
    """List top-level .typ document files only (excludes subdirectories like report/tables/)."""
    if not directory.is_dir():
        return []
    return sorted(
        p
        for p in directory.iterdir()
        if p.is_file() and p.suffix.lower() == ".typ" and not p.name.startswith("_")
    )


def _snapshot_files(directory: Path, *, recursive: bool = False) -> dict[Path, tuple[int, int]]:
    if not directory.is_dir():
        return {}
    it = directory.rglob("*") if recursive else directory.iterdir()
    snap: dict[Path, tuple[int, int]] = {}
    for p in it:
        if p.is_file() and p.name != MANAGED_MARKER:
            st = p.stat()
            snap[p.resolve()] = (st.st_mtime_ns, st.st_size)
    return snap


def _diff_emitted(
    ws_dir: Path,
    before: dict[Path, tuple[int, int]],
    after: dict[Path, tuple[int, int]],
) -> list[str]:
    ws_root = ws_dir.resolve()
    changed: list[str] = []
    for p, meta in sorted(after.items()):
        if before.get(p) != meta:
            changed.append(str(p.relative_to(ws_root).as_posix()))
    return changed


def _natural_key(text: str) -> list[int | str]:
    return [int(part) if part.isdigit() else part.lower() for part in _NATURAL_NUM_RE.split(text)]


def _is_bundle_spec(path: Path, data: Any | None = None) -> bool:
    stem = path.stem.lower()
    if stem.endswith("_bundle") or stem == "bundle":
        return True
    if data is None:
        res = load_json_strict(path)
        data = res.data if res.status == "READY" else None
    return isinstance(data, dict) and isinstance(data.get("pages"), list)


def _dfd_page_level(data: dict[str, Any]) -> int:
    boundary = data.get("boundary")
    if isinstance(boundary, dict):
        b_id = str(boundary.get("id") or "").strip()
        if b_id.upper() == "P0":
            return 1
        m = _DFD_BOUNDARY_RE.match(b_id)
        if m:
            return 2 + (1 if m.group(2) else 0)
    page_name = str(data.get("page_name") or "")
    if "第一层" in page_name or "0层" in page_name:
        return 0
    if "第二层" in page_name or "1层" in page_name:
        return 1
    if "第三层" in page_name or "2层" in page_name:
        return 2
    procs = data.get("processes")
    if isinstance(procs, list):
        proc_ids = [str(p.get("id") or "").strip().upper() for p in procs if isinstance(p, dict)]
        if proc_ids == ["P0"]:
            return 0
    return 1 if boundary else 0


def _detect_dfd_levels_from_specs(ws_dir: Path, paths: dict[str, str]) -> list[int]:
    dfd_dir = ws_dir / paths["dfd_dir"]
    pages: list[dict[str, Any]] = []
    if dfd_dir.is_dir():
        singles: list[dict[str, Any]] = []
        bundles: list[dict[str, Any]] = []
        for f in _list_json_files(dfd_dir):
            res = load_json_strict(f)
            if res.status != "READY" or not isinstance(res.data, dict):
                continue
            if _is_bundle_spec(f, res.data):
                for pg in res.data.get("pages") or []:
                    if isinstance(pg, dict):
                        bundles.append(pg)
            else:
                singles.append(res.data)
        pages = singles if singles else bundles
    if not pages:
        ext_bundle = ws_dir / "specs" / "dfd_bundle.json"
        if ext_bundle.is_file():
            res = load_json_strict(ext_bundle)
            if res.status == "READY" and isinstance(res.data, dict):
                pages = [pg for pg in (res.data.get("pages") or []) if isinstance(pg, dict)]
    if not pages:
        return []
    return sorted({_dfd_page_level(pg) for pg in pages})


def _dfd_deliverable_filename(levels: list[int]) -> str:
    lv_set = set(levels)
    if 0 in lv_set and 1 in lv_set and any(lv >= 2 for lv in lv_set):
        return "三层数据流程图.edx"
    if levels == [0]:
        return "数据流程图_仅顶层草稿.edx"
    return "数据流程图_草稿.edx"


def _dfd_sort_key(path: Path, data: dict[str, Any]) -> tuple[int, int, int, list[int | str]]:
    """Order DFD pages canonically: L0 (第一层) -> L1 (第二层) -> L2 (第三层——P1, P2, ...)."""
    page_name = str(data.get("page_name") or "")
    boundary = data.get("boundary")
    b_id = str(boundary.get("id") or "").strip() if isinstance(boundary, dict) else ""

    if b_id:
        if b_id.upper() == "P0":
            return (1, 0, 0, _natural_key(path.stem))
        m = _DFD_BOUNDARY_RE.match(b_id)
        if m:
            return (2, int(m.group(1)), int(m.group(2) or 0), _natural_key(path.stem))
    if "第一层" in page_name or "0层" in page_name:
        return (0, 0, 0, _natural_key(path.stem))
    if "第二层" in page_name or "1层" in page_name:
        return (1, 0, 0, _natural_key(path.stem))
    if "第三层" in page_name or "2层" in page_name:
        return (2, 999, 0, _natural_key(path.stem))
    stem_low = path.stem.lower()
    if re.search(r"(^|_)l0($|_)", stem_low) or "context" in stem_low:
        return (0, 0, 0, _natural_key(path.stem))
    if re.search(r"(^|_)l1($|_)", stem_low):
        return (1, 0, 0, _natural_key(path.stem))
    if re.search(r"(^|_)l2($|_)", stem_low):
        return (2, 999, 0, _natural_key(path.stem))
    if not boundary:
        return (0, 0, 0, _natural_key(path.stem))
    return (2, 999, 0, _natural_key(path.stem))


def _collect_src_hashes(ws_dir: Path, paths: dict[str, str]) -> dict[str, str]:
    """Compute SHA-256 hashes of all authoritative workspace source files."""
    ws_root = ws_dir.resolve()
    files: set[Path] = set()

    pm = ws_root / MANIFEST_NAME
    if pm.is_file():
        files.add(pm)
    for key in ("tfd_dir", "dfd_dir", "er_dir"):
        d = ws_root / paths[key]
        if d.is_dir():
            files.update(_list_json_files(d))
    for key in ("dd_file", "relations_file", "facts_file", "ppt_deck_file"):
        f = ws_root / paths[key]
        if f.is_file():
            files.add(f)
    ext_dfd_bundle = ws_root / "specs" / "dfd_bundle.json"
    if ext_dfd_bundle.is_file():
        files.add(ext_dfd_bundle)
    ext_tfd_bundle = ws_root / "specs" / "tfd_bundle.json"
    if ext_tfd_bundle.is_file():
        files.add(ext_tfd_bundle)
    sql_src = ws_root / paths["sql_src_dir"]
    if sql_src.is_dir():
        for p in sorted(sql_src.rglob("*.sql")):
            if p.is_file():
                files.add(p)
    for key in ("report_dir", "ppt_dir"):
        for p in _list_top_typ_files(ws_root / paths[key]):
            files.add(p)

    hashes: dict[str, str] = {}
    for p in sorted(files):
        rel = p.resolve().relative_to(ws_root).as_posix()
        hashes[rel] = _sha256_file(p)
    return hashes


def _collect_sql_src_hashes(ws_dir: Path, paths: dict[str, str]) -> dict[str, str]:
    sql_src = (ws_dir / paths["sql_src_dir"]).resolve()
    if not sql_src.is_dir():
        return {}
    out: dict[str, str] = {}
    for p in sorted(sql_src.rglob("*.sql")):
        if p.is_file():
            out[p.resolve().relative_to(sql_src).as_posix()] = _sha256_file(p)
    return out


def _detect_sql_encoding_for_file(path: Path, encoding_mode: str) -> str:
    parts_upper = {part.upper() for part in path.parts}
    if "GBK" in parts_upper:
        return "gbk"
    if "UTF8" in parts_upper:
        return "utf-8-bom" if encoding_mode == "utf8-bom" else "utf-8"
    if encoding_mode == "gbk":
        return "gbk"
    if encoding_mode == "utf8-bom":
        return "utf-8-bom"
    return "utf-8"


def _write_build_manifest(
    ws_dir: Path,
    paths: dict[str, str],
    oracle_cfg: dict[str, str],
    *,
    encoding_mode: str,
    stages: list[dict[str, Any]],
) -> dict[str, Any]:
    """Write build_manifest.json conforming strictly to schemas/build-manifest.schema.json."""
    ws_root = ws_dir.resolve()
    src_hashes = _collect_src_hashes(ws_dir, paths)
    ppt_asset_src_map = {
        dst.resolve().relative_to(ws_root).as_posix(): src
        for src, dst in _discover_ppt_asset_png_mappings(ws_root, paths)
    }
    dist_files: list[dict[str, Any]] = []
    seen_paths: set[str] = set()

    for st in stages:
        stage_name = str(st.get("stage") or "")
        details = st.get("details") or {}
        for rel_str in details.get("emitted") or []:
            norm = Path(rel_str).as_posix()
            if norm in seen_paths:
                continue
            fp = ws_root / norm
            if not fp.is_file():
                continue
            seen_paths.add(norm)
            enc = "utf-8"
            if stage_name == "sql" or norm.lower().endswith((".sql", ".bat")):
                enc = _detect_sql_encoding_for_file(Path(norm), encoding_mode)
            entry: dict[str, Any] = {
                "path": norm,
                "encoding": enc,
                "sha256": _sha256_file(fp),
                "stage": stage_name,
            }
            if stage_name == "ppt" and norm.lower().endswith(".png"):
                src_svg = ppt_asset_src_map.get(norm)
                if src_svg is not None and src_svg.is_file():
                    entry["source_svg_sha256"] = _sha256_file(src_svg)
            dist_files.append(entry)

    manifest = {
        "schema_version": MANIFEST_VERSION,
        "encoding_mode": encoding_mode,
        "built_at": _utc_now(),
        "service": oracle_cfg["service"],
        "dmp_file": oracle_cfg["dmp_file"],
        "src_hashes": src_hashes,
        "dist_files": dist_files,
    }
    _write_json(ws_root / BUILD_MANIFEST_NAME, manifest)
    return manifest


def _find_typst_bin() -> str | None:
    return shutil.which("typst")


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
        "status": status,  # PASS | FAIL | SKIPPED | STALE | UNKNOWN | INCOMPLETE
        "summary": summary,
    }
    if details:
        item["details"] = details
    if output:
        item["output"] = output
    return item


def _format_runnable_self_cmd() -> str:
    """Return an accurate, copy-paste-runnable path to scripts/practicum.py."""
    script = Path(__file__).resolve()
    rel_default = Path("scripts") / "practicum.py"
    try:
        if (Path.cwd().resolve() / rel_default).resolve() == script:
            return "scripts/practicum.py"
    except OSError:
        pass
    try:
        rel = os.path.relpath(script, Path.cwd().resolve())
        if not rel.startswith(".."):
            return Path(rel).as_posix()
    except (OSError, ValueError):
        pass
    return str(script)


def _seed_sample_sql(sql_src_dir: Path, service: str, dmp_file: str) -> list[str]:
    """Generate strict-passing sample Oracle 19c SQL aligned with 玩具进销存管理系统."""
    _ = (service, dmp_file)
    schema_sql = """-- 01_schema.sql: 玩具进销存管理系统示例建表脚本（与 specs/relations.json、specs/dd.json 一致）
-- 编码说明: UTF-8 (NLS_LANG=SIMPLIFIED CHINESE_CHINA.AL32UTF8)
SET DEFINE OFF;

CREATE TABLE Supplier (
    SupNo    VARCHAR2(12)  NOT NULL,
    SupName  VARCHAR2(80)  NOT NULL,
    SupPhone VARCHAR2(20)  NOT NULL,
    CONSTRAINT pk_supplier PRIMARY KEY (SupNo),
    CONSTRAINT uq_supplier_phone UNIQUE (SupPhone)
);

CREATE TABLE Toy (
    ToyNo     VARCHAR2(12)  NOT NULL,
    ToyName   VARCHAR2(80)  NOT NULL,
    StockQty  NUMBER(10,0)  DEFAULT 0 NOT NULL,
    SalePrice NUMBER(10,2)  NOT NULL,
    CONSTRAINT pk_toy PRIMARY KEY (ToyNo),
    CONSTRAINT ck_toy_stock CHECK (StockQty >= 0),
    CONSTRAINT ck_toy_price CHECK (SalePrice > 0)
);

CREATE TABLE Customer (
    CustNo   VARCHAR2(12)  NOT NULL,
    CustName VARCHAR2(60)  NOT NULL,
    Phone    VARCHAR2(20)  NOT NULL,
    CONSTRAINT pk_customer PRIMARY KEY (CustNo),
    CONSTRAINT uq_customer_phone UNIQUE (Phone)
);

CREATE TABLE Purchase (
    PurNo   VARCHAR2(16) NOT NULL,
    PurDate DATE         NOT NULL,
    SupNo   VARCHAR2(12) NOT NULL,
    CONSTRAINT pk_purchase PRIMARY KEY (PurNo),
    CONSTRAINT fk_purchase_supplier FOREIGN KEY (SupNo) REFERENCES Supplier (SupNo)
);

CREATE TABLE PurchaseItem (
    PurNo     VARCHAR2(16) NOT NULL,
    ToyNo     VARCHAR2(12) NOT NULL,
    Qty       NUMBER(10,0) NOT NULL,
    UnitPrice NUMBER(10,2) NOT NULL,
    CONSTRAINT pk_purchaseitem PRIMARY KEY (PurNo, ToyNo),
    CONSTRAINT fk_pi_purchase FOREIGN KEY (PurNo) REFERENCES Purchase (PurNo),
    CONSTRAINT fk_pi_toy FOREIGN KEY (ToyNo) REFERENCES Toy (ToyNo),
    CONSTRAINT ck_pi_qty CHECK (Qty > 0),
    CONSTRAINT ck_pi_price CHECK (UnitPrice > 0)
);

CREATE TABLE Damage (
    DmgNo   VARCHAR2(16)  NOT NULL,
    ToyNo   VARCHAR2(12)  NOT NULL,
    DmgQty  NUMBER(10,0)  NOT NULL,
    Reason  VARCHAR2(120) NOT NULL,
    DmgDate DATE          NOT NULL,
    CONSTRAINT pk_damage PRIMARY KEY (DmgNo),
    CONSTRAINT fk_damage_toy FOREIGN KEY (ToyNo) REFERENCES Toy (ToyNo),
    CONSTRAINT ck_damage_qty CHECK (DmgQty > 0)
);

CREATE TABLE Sale (
    SaleNo   VARCHAR2(16) NOT NULL,
    SaleDate DATE         NOT NULL,
    CustNo   VARCHAR2(12) NOT NULL,
    CONSTRAINT pk_sale PRIMARY KEY (SaleNo),
    CONSTRAINT fk_sale_customer FOREIGN KEY (CustNo) REFERENCES Customer (CustNo)
);

CREATE TABLE SaleItem (
    SaleNo    VARCHAR2(16) NOT NULL,
    ToyNo     VARCHAR2(12) NOT NULL,
    Qty       NUMBER(10,0) NOT NULL,
    UnitPrice NUMBER(10,2) NOT NULL,
    CONSTRAINT pk_saleitem PRIMARY KEY (SaleNo, ToyNo),
    CONSTRAINT fk_si_sale FOREIGN KEY (SaleNo) REFERENCES Sale (SaleNo),
    CONSTRAINT fk_si_toy FOREIGN KEY (ToyNo) REFERENCES Toy (ToyNo),
    CONSTRAINT ck_si_qty CHECK (Qty > 0),
    CONSTRAINT ck_si_price CHECK (UnitPrice > 0)
);

COMMENT ON TABLE Supplier IS '供应商信息表';
COMMENT ON TABLE Toy IS '玩具商品与库存表';
COMMENT ON TABLE Customer IS '客户信息表';
COMMENT ON TABLE Purchase IS '采购入库单表';
COMMENT ON TABLE PurchaseItem IS '采购明细表';
COMMENT ON TABLE Damage IS '报损记录表';
COMMENT ON TABLE Sale IS '销售单表';
COMMENT ON TABLE SaleItem IS '销售明细表';
"""
    sup_names = [
        "星辰积木厂", "乐童木玩", "云帆模型", "童趣毛绒", "智慧拼图",
        "彩虹益智", "青禾科教", "海贝动漫", "森语桌游", "跃动滑板",
    ]
    toy_names = [
        "城堡积木套装", "原木轨道火车", "遥控越野车", "长耳兔毛绒", "世界地图拼图",
        "磁力几何片", "太阳能机器人", "桌面航海棋", "声光工程车", "儿童平衡滑板",
    ]
    cust_names = [
        "林小禾", "陈启明", "周雨桐", "赵景行", "吴思远",
        "郑安然", "王书瑶", "孙明泽", "徐知夏", "胡景辰",
    ]
    dmg_reasons = [
        "外箱受潮", "运输挤压破损", "展品零件缺失", "陈列掉漆", "包装封口开裂",
        "电池仓接触不良", "轮轴卡滞", "布面轻微勾丝", "卡片折角", "漆面划痕",
    ]

    data_lines = [
        "-- 02_data.sql: 玩具进销存管理系统示例数据（每表 10 条）",
        "SET DEFINE OFF;",
        "",
    ]
    for i in range(1, 11):
        data_lines.append(
            f"INSERT INTO Supplier (SupNo, SupName, SupPhone) VALUES ('SUP{i:03d}', '{sup_names[i-1]}', '1380000{i:04d}');"
        )
    data_lines.append("")
    for i in range(1, 11):
        data_lines.append(
            f"INSERT INTO Toy (ToyNo, ToyName, StockQty, SalePrice) VALUES ('TOY{i:03d}', '{toy_names[i-1]}', {40 + i * 5}, {29 + i * 10}.00);"
        )
    data_lines.append("")
    for i in range(1, 11):
        data_lines.append(
            f"INSERT INTO Customer (CustNo, CustName, Phone) VALUES ('CUS{i:03d}', '{cust_names[i-1]}', '1390000{i:04d}');"
        )
    data_lines.append("")
    for i in range(1, 11):
        data_lines.append(
            f"INSERT INTO Purchase (PurNo, PurDate, SupNo) VALUES ('PUR2026{i:03d}', TO_DATE('2026-09-{i:02d}', 'YYYY-MM-DD'), 'SUP{i:03d}');"
        )
    data_lines.append("")
    for i in range(1, 11):
        data_lines.append(
            f"INSERT INTO PurchaseItem (PurNo, ToyNo, Qty, UnitPrice) VALUES ('PUR2026{i:03d}', 'TOY{i:03d}', {10 + i}, {18 + i * 6}.00);"
        )
    data_lines.append("")
    for i in range(1, 11):
        data_lines.append(
            f"INSERT INTO Damage (DmgNo, ToyNo, DmgQty, Reason, DmgDate) VALUES ('DMG2026{i:03d}', 'TOY{i:03d}', {(i % 3) + 1}, '{dmg_reasons[i-1]}', TO_DATE('2026-10-{i:02d}', 'YYYY-MM-DD'));"
        )
    data_lines.append("")
    for i in range(1, 11):
        data_lines.append(
            f"INSERT INTO Sale (SaleNo, SaleDate, CustNo) VALUES ('SAL2026{i:03d}', TO_DATE('2026-11-{i:02d}', 'YYYY-MM-DD'), 'CUS{i:03d}');"
        )
    data_lines.append("")
    for i in range(1, 11):
        data_lines.append(
            f"INSERT INTO SaleItem (SaleNo, ToyNo, Qty, UnitPrice) VALUES ('SAL2026{i:03d}', 'TOY{i:03d}', {(i % 4) + 1}, {29 + i * 10}.00);"
        )
    data_lines.extend(["", "COMMIT;", ""])
    data_sql = "\n".join(data_lines)

    objects_sql = """-- 03_objects.sql: 索引、视图、存储过程与触发器示例
SET DEFINE OFF;

CREATE INDEX idx_purchase_supno ON Purchase (SupNo);
CREATE INDEX idx_sale_custno ON Sale (CustNo);
CREATE INDEX idx_damage_toyno ON Damage (ToyNo);

CREATE OR REPLACE VIEW v_toy_sales_summary AS
SELECT t.ToyNo,
       t.ToyName,
       NVL(SUM(si.Qty), 0) AS TotalSoldQty,
       NVL(SUM(si.Qty * si.UnitPrice), 0) AS TotalSalesAmt
FROM Toy t
LEFT JOIN SaleItem si ON si.ToyNo = t.ToyNo
GROUP BY t.ToyNo, t.ToyName;

CREATE OR REPLACE VIEW v_instock_toys AS
SELECT ToyNo, ToyName, StockQty, SalePrice
FROM Toy
WHERE StockQty > 0
WITH CHECK OPTION;

CREATE OR REPLACE PROCEDURE sp_restock_toy (
    p_toy_no IN Toy.ToyNo%TYPE,
    p_qty    IN NUMBER
) IS
BEGIN
    IF p_qty <= 0 THEN
        RAISE_APPLICATION_ERROR(-20001, '补货数量必须大于 0');
    END IF;
    UPDATE Toy
    SET StockQty = StockQty + p_qty
    WHERE ToyNo = p_toy_no;
    IF SQL%ROWCOUNT = 0 THEN
        RAISE_APPLICATION_ERROR(-20002, '未找到指定玩具编号');
    END IF;
    COMMIT;
END sp_restock_toy;
/

CREATE OR REPLACE TRIGGER trg_si_after_insert
AFTER INSERT ON SaleItem
FOR EACH ROW
BEGIN
    UPDATE Toy
    SET StockQty = StockQty - :NEW.Qty
    WHERE ToyNo = :NEW.ToyNo;
END trg_si_after_insert;
/
"""

    verify_sql = """-- 04_verify.sql: 核验脚本
SET DEFINE OFF;
SET SERVEROUTPUT ON;

SELECT 'SUPPLIER' AS tbl, COUNT(*) AS cnt FROM Supplier
UNION ALL SELECT 'TOY', COUNT(*) FROM Toy
UNION ALL SELECT 'CUSTOMER', COUNT(*) FROM Customer
UNION ALL SELECT 'PURCHASE', COUNT(*) FROM Purchase
UNION ALL SELECT 'PURCHASEITEM', COUNT(*) FROM PurchaseItem
UNION ALL SELECT 'DAMAGE', COUNT(*) FROM Damage
UNION ALL SELECT 'SALE', COUNT(*) FROM Sale
UNION ALL SELECT 'SALEITEM', COUNT(*) FROM SaleItem;

SELECT ToyNo, ToyName, TotalSoldQty, TotalSalesAmt
FROM v_toy_sales_summary
ORDER BY TotalSalesAmt DESC;

BEGIN
    DBMS_OUTPUT.PUT_LINE('Toy sample verification completed.');
END;
/
"""

    files = {
        "01_schema.sql": schema_sql,
        "02_data.sql": data_sql,
        "03_objects.sql": objects_sql,
        "04_verify.sql": verify_sql,
    }
    copied: list[str] = []
    for name, content in files.items():
        dst = sql_src_dir / name
        dst.write_text(content, encoding="utf-8")
        copied.append(str(dst.relative_to(sql_src_dir.parent.parent).as_posix()))
    return copied


# ---------------------------------------------------------------------------
# Subcommand: init
# ---------------------------------------------------------------------------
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
        "created_at": _utc_now(),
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

    copied_files: list[str] = []
    if args.with_sample:
        # Unified single-business golden sample: 玩具进销存管理系统
        # 1. TFD (玩具进销存核心业务流程图)
        tfd_src = SAMPLE_TOY_DIR / "tfd_toy_flow.json"
        if tfd_src.is_file():
            shutil.copy2(tfd_src, out_dir / "specs" / "tfd" / tfd_src.name)
            copied_files.append(f"specs/tfd/{tfd_src.name}")
        # 2. Complete 3-layer DFD (L0 + L1 + 3x L2)
        for p in sorted(QA_VALID_DIR.glob("dfd_*.json")):
            shutil.copy2(p, out_dir / "specs" / "dfd" / p.name)
            copied_files.append(f"specs/dfd/{p.name}")
        # 3. Global + local E-R diagrams (all 玩具进销存管理系统)
        er_global = QA_VALID_DIR / "er_global.json"
        if er_global.is_file():
            shutil.copy2(er_global, out_dir / "specs" / "er" / er_global.name)
            copied_files.append("specs/er/er_global.json")
        for er_local in sorted(SAMPLE_TOY_DIR.glob("er_local_*.json")):
            shutil.copy2(er_local, out_dir / "specs" / "er" / er_local.name)
            copied_files.append(f"specs/er/{er_local.name}")
        # 4. Complete DD covering all SQL columns + 3NF relations + authoritative project_facts
        dd_src = SAMPLE_TOY_DIR / "dd.json"
        if dd_src.is_file():
            shutil.copy2(dd_src, out_dir / "specs" / "dd.json")
            copied_files.append("specs/dd.json")
        rel_src = QA_VALID_DIR / "relations.json"
        if rel_src.is_file():
            shutil.copy2(rel_src, out_dir / "specs" / "relations.json")
            copied_files.append("specs/relations.json")
        facts_src = SAMPLE_TOY_DIR / "project_facts.json"
        if facts_src.is_file():
            shutil.copy2(facts_src, out_dir / "specs" / "project_facts.json")
            copied_files.append("specs/project_facts.json")
        # 5. Oracle 19c SQL sources (8 tables x 10 rows + 3 indexes + 2 views + 1 proc + 1 trigger)
        copied_files.extend(_seed_sample_sql(out_dir / "sql" / "src", args.service, args.dmp_file))
        # 6. Typst course report source (玩具进销存管理系统)
        report_src = SAMPLE_TOY_DIR / "report.typ"
        if report_src.is_file():
            shutil.copy2(report_src, out_dir / "report" / "report.typ")
            copied_files.append("report/report.typ")
        # 7. Unified 9-slide defense PPT deck.json (玩具进销存管理系统)
        deck_src = SAMPLE_TOY_DIR / "deck.json"
        if deck_src.is_file():
            shutil.copy2(deck_src, out_dir / "ppt" / "deck.json")
            copied_files.append("ppt/deck.json")
    else:
        _write_json(out_dir / "specs" / "dd.json", EMPTY_DD)
        _write_json(out_dir / "specs" / "relations.json", EMPTY_RELATIONS)
        copied_files.extend(["specs/dd.json", "specs/relations.json"])

    cmd_entry = _format_runnable_self_cmd()
    payload = {
        "ok": True,
        "workspace": str(out_dir),
        "title": args.title,
        "with_sample": bool(args.with_sample),
        "manifest": MANIFEST_NAME,
        "files_written": copied_files + created_notes,
        "next_commands": [
            f'python3 {cmd_entry} build --dir "{out_dir}" --encoding both',
            f'python3 {cmd_entry} check --dir "{out_dir}" --profile {"release" if args.with_sample else "draft"} --strict',
        ],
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
        for line in payload["next_commands"]:
            print(f"  {line}")
    return 0


# ---------------------------------------------------------------------------
# Build stages
# ---------------------------------------------------------------------------
def _clean_mode_outputs(mode_out: Path, mode: str) -> None:
    """Clean stale tool-generated .edx / .svg outputs before rebuilding a diagram mode."""
    if not mode_out.is_dir():
        return
    if _has_managed_marker(mode_out):
        for p in list(mode_out.iterdir()):
            if p.is_file() and p.suffix.lower() in (".edx", ".svg"):
                p.unlink()
    else:
        # Even without marker (legacy workspace), always remove stale generated multi-tab bundles
        for stale_name in (f"{mode}_all_tabs.edx", f"{mode}_bundle.edx", f"{mode}_all_tabs.svg"):
            p = mode_out / stale_name
            if p.is_file():
                p.unlink()


def _build_diagrams(ws_dir: Path, paths: dict[str, str], strict: bool) -> dict[str, Any]:
    if not EDRAW_SCRIPT.is_file():
        return _stage_result("diagrams", "SKIPPED", f"Tool missing: {EDRAW_SCRIPT.name}")

    mode_dirs = (
        ("tfd", ws_dir / paths["tfd_dir"]),
        ("dfd", ws_dir / paths["dfd_dir"]),
        ("er", ws_dir / paths["er_dir"]),
    )
    out_root = ws_dir / paths["diagrams_dir"]
    emitted: list[str] = []
    errors: list[str] = []
    per_mode: dict[str, int] = {"tfd": 0, "dfd": 0, "er": 0}
    bundled_notes: list[str] = []
    fresh_mode_edx: dict[str, list[str]] = {"tfd": [], "dfd": [], "er": []}
    dfd_levels: list[int] = []
    total_units = 0

    def _run_edraw(mode: str, spec_path: Path, out_edx: Path, out_svg: Path) -> subprocess.CompletedProcess[str]:
        cmd = [
            sys.executable,
            str(EDRAW_SCRIPT),
            "--mode",
            mode,
            "--spec",
            str(spec_path),
            "--out-edx",
            str(out_edx),
            "--out-svg",
            str(out_svg),
        ]
        if strict:
            cmd.append("--strict")
        return _run_cmd(cmd)

    for mode, directory in mode_dirs:
        all_files = _list_json_files(directory)
        single_specs: list[tuple[Path, dict[str, Any]]] = []
        dir_bundles: list[Path] = []
        dir_errors: list[str] = []

        for spec_file in all_files:
            res = load_json_strict(spec_file)
            if res.status != "READY" or not isinstance(res.data, dict):
                total_units += 1
                msg = res.format_error() if res.status != "READY" else f"{spec_file.name}: non-object JSON spec"
                dir_errors.append(f"[{mode}] {msg}")
                continue
            if _is_bundle_spec(spec_file, res.data):
                dir_bundles.append(spec_file)
            else:
                single_specs.append((spec_file, res.data))

        if dir_errors:
            errors.extend(dir_errors)
            continue

        mode_out = out_root / mode

        if mode in ("dfd", "tfd"):
            if len(single_specs) >= 2:
                total_units += 1
                if mode == "dfd":
                    ordered = sorted(single_specs, key=lambda item: _dfd_sort_key(item[0], item[1]))
                    dfd_levels = sorted({_dfd_page_level(d) for _, d in ordered})
                else:
                    ordered = sorted(single_specs, key=lambda item: _natural_key(item[0].stem))

                mode_out.mkdir(parents=True, exist_ok=True)
                _clean_mode_outputs(mode_out, mode)
                _write_managed_marker(mode_out, f"diagrams-{mode}")
                out_edx = mode_out / f"{mode}_all_tabs.edx"
                bundle_payload = {"pages": [data for _, data in ordered]}
                with tempfile.TemporaryDirectory(prefix=f"nwafu_{mode}_bundle_") as tmp:
                    tmp_dir = Path(tmp)
                    tmp_bundle = tmp_dir / f"{mode}_all_tabs.json"
                    tmp_svg_base = tmp_dir / f"{mode}_all_tabs.svg"
                    _write_json(tmp_bundle, bundle_payload)
                    proc = _run_edraw(mode, tmp_bundle, out_edx, tmp_svg_base)
                    if proc.returncode != 0:
                        err_msg = _trim_output(proc.stderr or proc.stdout, max_lines=6)
                        errors.append(f"[{mode}] {out_edx.name}: {err_msg or f'exit {proc.returncode}'}")
                    else:
                        per_mode[mode] += len(ordered)
                        bundled_notes.append(f"{mode.upper()}={len(ordered)}p->1edx")
                        rel_edx = str(out_edx.relative_to(ws_dir).as_posix())
                        emitted.append(rel_edx)
                        fresh_mode_edx[mode].append(rel_edx)
                        for idx, (spec_file, _) in enumerate(ordered, start=1):
                            gen_svg = tmp_dir / f"{mode}_all_tabs_p{idx}.svg"
                            if gen_svg.is_file():
                                dst_svg = mode_out / f"{spec_file.stem}.svg"
                                shutil.copyfile(gen_svg, dst_svg)
                                emitted.append(str(dst_svg.relative_to(ws_dir).as_posix()))
                continue

            if len(single_specs) == 1:
                spec_file, spec_data = single_specs[0]
                total_units += 1
                if mode == "dfd":
                    dfd_levels = [_dfd_page_level(spec_data)]
                mode_out.mkdir(parents=True, exist_ok=True)
                _clean_mode_outputs(mode_out, mode)
                _write_managed_marker(mode_out, f"diagrams-{mode}")
                before = _snapshot_files(mode_out)
                out_edx = mode_out / f"{spec_file.stem}.edx"
                out_svg = mode_out / f"{spec_file.stem}.svg"
                proc = _run_edraw(mode, spec_file, out_edx, out_svg)
                if proc.returncode != 0:
                    err_msg = _trim_output(proc.stderr or proc.stdout, max_lines=6)
                    errors.append(f"[{mode}] {spec_file.name}: {err_msg or f'exit {proc.returncode}'}")
                else:
                    per_mode[mode] += 1
                    after = _snapshot_files(mode_out)
                    diffed = _diff_emitted(ws_dir, before, after)
                    emitted.extend(diffed)
                    fresh_mode_edx[mode].extend(p for p in diffed if p.lower().endswith(".edx"))
                continue

            # No single-page specs in specs/{mode}/: fall back to explicit bundle JSON
            explicit_bundles = list(dir_bundles)
            if not explicit_bundles:
                ext_bundle = ws_dir / "specs" / f"{mode}_bundle.json"
                if ext_bundle.is_file():
                    bres = load_json_strict(ext_bundle)
                    if bres.status != "READY" or not isinstance(bres.data, dict):
                        total_units += 1
                        errors.append(f"[{mode}] {bres.format_error() or ext_bundle.name + ': invalid bundle'}")
                        continue
                    if _is_bundle_spec(ext_bundle, bres.data):
                        explicit_bundles.append(ext_bundle)

            if explicit_bundles:
                mode_out.mkdir(parents=True, exist_ok=True)
                _clean_mode_outputs(mode_out, mode)
                _write_managed_marker(mode_out, f"diagrams-{mode}")

            for bundle_file in explicit_bundles:
                total_units += 1
                bres = load_json_strict(bundle_file)
                if bres.status != "READY" or not isinstance(bres.data, dict):
                    errors.append(f"[{mode}] {bres.format_error() or bundle_file.name + ': invalid bundle'}")
                    continue
                if mode == "dfd":
                    pages = [pg for pg in (bres.data.get("pages") or []) if isinstance(pg, dict)]
                    dfd_levels = sorted({_dfd_page_level(pg) for pg in pages})
                before = _snapshot_files(mode_out)
                out_edx = mode_out / f"{bundle_file.stem}.edx"
                out_svg = mode_out / f"{bundle_file.stem}.svg"
                proc = _run_edraw(mode, bundle_file, out_edx, out_svg)
                if proc.returncode != 0:
                    err_msg = _trim_output(proc.stderr or proc.stdout, max_lines=6)
                    errors.append(f"[{mode}] {bundle_file.name}: {err_msg or f'exit {proc.returncode}'}")
                else:
                    n_pages = len(bres.data["pages"]) if isinstance(bres.data.get("pages"), list) else 1
                    per_mode[mode] += n_pages
                    bundled_notes.append(f"{mode.upper()}={n_pages}p->1edx")
                    after = _snapshot_files(mode_out)
                    diffed = _diff_emitted(ws_dir, before, after)
                    emitted.extend(diffed)
                    fresh_mode_edx[mode].extend(p for p in diffed if p.lower().endswith(".edx"))
            if not explicit_bundles and mode_out.is_dir():
                _clean_mode_outputs(mode_out, mode)
            continue

        # ER mode: emit one .edx + .svg per spec
        er_targets = [p for p, _ in single_specs] + dir_bundles
        if er_targets:
            mode_out.mkdir(parents=True, exist_ok=True)
            _clean_mode_outputs(mode_out, mode)
            _write_managed_marker(mode_out, f"diagrams-{mode}")
        for spec_file in er_targets:
            total_units += 1
            before = _snapshot_files(mode_out)
            out_edx = mode_out / f"{spec_file.stem}.edx"
            out_svg = mode_out / f"{spec_file.stem}.svg"
            proc = _run_edraw(mode, spec_file, out_edx, out_svg)
            if proc.returncode != 0:
                err_msg = _trim_output(proc.stderr or proc.stdout, max_lines=6)
                errors.append(f"[{mode}] {spec_file.name}: {err_msg or f'exit {proc.returncode}'}")
            else:
                per_mode[mode] += 1
                after = _snapshot_files(mode_out)
                diffed = _diff_emitted(ws_dir, before, after)
                emitted.extend(diffed)
                fresh_mode_edx[mode].extend(p for p in diffed if p.lower().endswith(".edx"))

    if total_units == 0:
        return _stage_result("diagrams", "SKIPPED", "No TFD/DFD/ER JSON specs authored yet")

    emitted = sorted(dict.fromkeys(emitted))
    counts_desc = ", ".join(f"{m.upper()}={c}" for m, c in per_mode.items() if c > 0)
    bundle_suffix = f" [multi-tab: {', '.join(bundled_notes)}]" if bundled_notes else ""
    details: dict[str, Any] = {
        "emitted": emitted,
        "counts": per_mode,
        "fresh_edx": fresh_mode_edx,
        "dfd_levels": dfd_levels,
    }
    if errors:
        return _stage_result(
            "diagrams",
            "FAIL",
            f"{len(errors)}/{total_units} target(s) failed ({counts_desc or 'none ok'})",
            details=details,
            output="\n".join(errors),
        )
    return _stage_result(
        "diagrams",
        "PASS",
        f"Built {sum(per_mode.values())} page(s) ({counts_desc}){bundle_suffix} -> {len(emitted)} file(s)",
        details=details,
    )


def _build_tables(ws_dir: Path, paths: dict[str, str]) -> dict[str, Any]:
    if not RENDER_SCRIPT.is_file():
        return _stage_result("tables", "SKIPPED", f"Tool missing: {RENDER_SCRIPT.name}")

    dd_path = ws_dir / paths["dd_file"]
    rel_path = ws_dir / paths["relations_file"]
    dd_state, dd_res = _inspect_dd_file(dd_path)
    rel_state, rel_res = _inspect_relations_file(rel_path)

    invalid_msgs: list[str] = []
    if dd_state in ("EMPTY", "INVALID"):
        invalid_msgs.append(dd_res.format_error())
    if rel_state in ("EMPTY", "INVALID"):
        invalid_msgs.append(rel_res.format_error())
    if invalid_msgs:
        return _stage_result(
            "tables",
            "FAIL",
            "Invalid JSON in dd.json/relations.json",
            output="\n".join(invalid_msgs),
        )

    has_dd = dd_state == "READY"
    has_rel = rel_state == "READY"
    if not has_dd and not has_rel:
        return _stage_result("tables", "SKIPPED", "dd.json and relations.json are empty or missing")

    out_dir = ws_dir / paths["tables_dir"]
    out_dir.mkdir(parents=True, exist_ok=True)
    before = _snapshot_files(out_dir)

    fmt = "all" if has_dd else "both"
    cmd = [
        sys.executable,
        str(RENDER_SCRIPT),
        "--format",
        fmt,
        "--out-dir",
        str(out_dir),
    ]
    if has_dd:
        cmd.extend(["--dd", str(dd_path)])
    if has_rel:
        cmd.extend(["--relations", str(rel_path)])
        er_file = _pick_er_file(ws_dir / paths["er_dir"])
        if er_file is not None:
            cmd.extend(["--er", str(er_file)])

    proc = _run_cmd(cmd)
    if proc.returncode != 0:
        return _stage_result(
            "tables",
            "FAIL",
            f"render_tables.py exited {proc.returncode}",
            output=_trim_output(proc.stderr or proc.stdout),
        )
    after = _snapshot_files(out_dir)
    emitted = _diff_emitted(ws_dir, before, after)
    sources = [name for ok, name in ((has_dd, "dd.json"), (has_rel, "relations.json")) if ok]
    return _stage_result(
        "tables",
        "PASS",
        f"Rendered {' + '.join(sources)} (format={fmt}) -> {len(emitted)} fresh file(s) in {paths['tables_dir']}/",
        details={"format": fmt, "emitted": emitted, "has_dd": has_dd, "has_rel": has_rel},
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
    before = _snapshot_files(sql_dist, recursive=True)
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
    after = _snapshot_files(sql_dist, recursive=True)
    emitted = _diff_emitted(ws_dir, before, after)
    return _stage_result(
        "sql",
        "PASS",
        f"Packaged {len(sql_files)} src SQL file(s) -> {len(emitted)} fresh dist file(s) (encoding={encoding})",
        details={"encoding": encoding, "emitted": emitted},
    )


def _build_ppt(ws_dir: Path, paths: dict[str, str]) -> dict[str, Any]:
    mapped_pngs, updated_pngs, sync_errors = _sync_ppt_assets(ws_dir, paths)
    if sync_errors:
        return _stage_result(
            "ppt",
            "FAIL",
            f"Failed to refresh {len(sync_errors)} stale PPT diagram PNG(s) from diagrams/",
            details={"emitted": mapped_pngs, "synced_assets": updated_pngs},
            output="\n".join(sync_errors),
        )

    if not PPT_BUILD_SCRIPT.is_file():
        return _stage_result(
            "ppt",
            "SKIPPED",
            f"Tool missing: {PPT_BUILD_SCRIPT.name}",
            details={"emitted": mapped_pngs, "synced_assets": updated_pngs} if mapped_pngs else None,
        )

    deck_path = ws_dir / paths["ppt_deck_file"]
    deck_state, deck_res = _inspect_deck_file(deck_path)
    if deck_state in ("EMPTY", "INVALID"):
        return _stage_result(
            "ppt",
            "FAIL",
            f"Invalid slide deck at {paths['ppt_deck_file']}",
            output=deck_res.format_error(),
        )
    if deck_state != "READY":
        if updated_pngs:
            return _stage_result(
                "ppt",
                "PASS",
                f"Synced {len(updated_pngs)} PNG asset(s) to ppt/assets/ (no authored slide deck)",
                details={"emitted": mapped_pngs, "synced_assets": updated_pngs},
            )
        return _stage_result("ppt", "SKIPPED", f"No authored slide deck at {paths['ppt_deck_file']}")

    out_pptx = ws_dir / paths["ppt_out_file"]
    out_pptx.parent.mkdir(parents=True, exist_ok=True)
    before = _snapshot_files(out_pptx.parent)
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
            details={"emitted": mapped_pngs, "synced_assets": updated_pngs} if mapped_pngs else None,
            output=_trim_output(proc.stderr or proc.stdout),
        )
    after = _snapshot_files(out_pptx.parent)
    emitted = _diff_emitted(ws_dir, before, after)
    if not emitted and out_pptx.is_file():
        emitted = [str(out_pptx.relative_to(ws_dir).as_posix())]
    emitted = sorted(dict.fromkeys(emitted + mapped_pngs))
    sync_note = f" (synced {len(updated_pngs)}/{len(mapped_pngs)} asset PNG(s))" if mapped_pngs else ""
    return _stage_result(
        "ppt",
        "PASS",
        f"Built {paths['ppt_out_file']} from {paths['ppt_deck_file']}{sync_note}",
        details={"emitted": emitted, "synced_assets": updated_pngs},
    )


def _discover_diagram_asset_mappings(
    ws_dir: Path,
    paths: dict[str, str],
    assets_dir: Path,
    ext: str,
) -> list[tuple[Path, Path]]:
    """Map existing assets/*<ext> files to canonical diagrams/{tfd,dfd,er}/*.svg sources.

    Supports exact stems (e.g. dfd_l0, er_global) and unique mode-prefixed short stems
    (e.g. tfd_01 <-> tfd_01_card_visitor.svg).
    """
    if not assets_dir.is_dir():
        return []

    diag_root = ws_dir.resolve() / paths["diagrams_dir"]
    by_stem: dict[str, Path] = {}
    by_mode: dict[str, list[Path]] = {"tfd": [], "dfd": [], "er": []}
    for mode in ("tfd", "dfd", "er"):
        mdir = diag_root / mode
        if not mdir.is_dir():
            continue
        for p in sorted(mdir.glob("*.svg")):
            if p.is_file():
                by_stem[p.stem] = p
                by_mode[mode].append(p)

    if not by_stem:
        return []

    mappings: list[tuple[Path, Path]] = []
    for asset_file in sorted(assets_dir.glob(f"*{ext}")):
        if not asset_file.is_file():
            continue
        stem = asset_file.stem
        if stem in by_stem:
            mappings.append((by_stem[stem], asset_file))
            continue
        mode_hint = stem.split("_", 1)[0].lower()
        pool = by_mode.get(mode_hint) if mode_hint in by_mode and by_mode[mode_hint] else list(by_stem.values())
        cands = [p for p in pool if p.stem.startswith(stem + "_")]
        if len(cands) == 1:
            mappings.append((cands[0], asset_file))
    return mappings


def _discover_asset_svg_mappings(ws_dir: Path, paths: dict[str, str]) -> list[tuple[Path, Path]]:
    """Map existing report/assets/*.svg files to their canonical diagrams/{tfd,dfd,er}/*.svg sources."""
    ws_root = ws_dir.resolve()
    return _discover_diagram_asset_mappings(ws_root, paths, (ws_root / paths["report_dir"]) / "assets", ".svg")


def _discover_ppt_asset_png_mappings(ws_dir: Path, paths: dict[str, str]) -> list[tuple[Path, Path]]:
    """Map existing ppt/assets/*.png files to their canonical diagrams/{tfd,dfd,er}/*.svg sources."""
    ws_root = ws_dir.resolve()
    return _discover_diagram_asset_mappings(ws_root, paths, (ws_root / paths["ppt_dir"]) / "assets", ".png")


def _load_recorded_ppt_src_hashes(ws_root: Path) -> dict[str, str]:
    bm_path = ws_root / BUILD_MANIFEST_NAME
    bm_res = load_json_strict(bm_path)
    if bm_res.status != "READY" or not isinstance(bm_res.data, dict):
        return {}
    out: dict[str, str] = {}
    dist_files = bm_res.data.get("dist_files")
    if isinstance(dist_files, list):
        for item in dist_files:
            if isinstance(item, dict) and item.get("path") and item.get("source_svg_sha256"):
                out[str(item["path"])] = str(item["source_svg_sha256"])
    return out


def _is_ppt_png_stale(
    src_svg: Path,
    dst_png: Path,
    dst_rel: str,
    recorded_src_hashes: dict[str, str],
) -> bool:
    if not dst_png.is_file():
        return True
    if dst_png.stat().st_mtime_ns < src_svg.stat().st_mtime_ns:
        return True
    rec_hash = recorded_src_hashes.get(dst_rel)
    if rec_hash and rec_hash != _sha256_file(src_svg):
        return True
    return False


def _rasterize_svg_to_png(src_svg: Path, dst_png: Path, *, dpi: int = 180) -> tuple[bool, str]:
    """Rasterize an SVG diagram to PNG using rsvg-convert or typst+pdftoppm."""
    dst_png.parent.mkdir(parents=True, exist_ok=True)
    rsvg_bin = shutil.which("rsvg-convert")
    if rsvg_bin:
        proc = _run_cmd([rsvg_bin, "-f", "png", "-d", str(dpi), "-p", str(dpi), "-o", str(dst_png), str(src_svg)])
        if proc.returncode == 0 and dst_png.is_file():
            return True, "rsvg-convert"
        return False, f"rsvg-convert failed: {_trim_output(proc.stderr or proc.stdout, max_lines=4)}"

    typst_bin = _find_typst_bin()
    pdftoppm_bin = shutil.which("pdftoppm")
    if typst_bin and pdftoppm_bin:
        with tempfile.TemporaryDirectory(prefix="nwafu_svg2png_") as tmp:
            tmp_dir = Path(tmp)
            tmp_svg = tmp_dir / "diagram.svg"
            tmp_typ = tmp_dir / "diagram.typ"
            tmp_pdf = tmp_dir / "diagram.pdf"
            out_prefix = tmp_dir / "diagram_out"
            shutil.copyfile(src_svg, tmp_svg)
            tmp_typ.write_text(
                '#set page(width: auto, height: auto, margin: 0pt, fill: white)\n#image("diagram.svg")\n',
                encoding="utf-8",
            )
            r1 = _run_cmd([typst_bin, "compile", "--root", str(tmp_dir), str(tmp_typ), str(tmp_pdf)])
            if r1.returncode != 0 or not tmp_pdf.is_file():
                return False, f"typst failed: {_trim_output(r1.stderr or r1.stdout, max_lines=4)}"
            r2 = _run_cmd([pdftoppm_bin, "-png", "-r", str(dpi), "-singlefile", str(tmp_pdf), str(out_prefix)])
            gen_png = Path(f"{out_prefix}.png")
            if r2.returncode != 0 or not gen_png.is_file():
                return False, f"pdftoppm failed: {_trim_output(r2.stderr or r2.stdout, max_lines=4)}"
            shutil.copyfile(gen_png, dst_png)
            return True, "typst+pdftoppm"

    return False, "No SVG rasterizer found (install rsvg-convert, or typst + pdftoppm)"


def _sync_ppt_assets(ws_dir: Path, paths: dict[str, str]) -> tuple[list[str], list[str], list[str]]:
    """Refresh stale ppt/assets/*.png files from diagrams/{tfd,dfd,er}/*.svg.

    Returns (all_mapped_rel_paths, updated_rel_paths, error_messages).
    """
    ws_root = ws_dir.resolve()
    recorded = _load_recorded_ppt_src_hashes(ws_root)
    all_mapped: list[str] = []
    updated: list[str] = []
    errors: list[str] = []
    for src_svg, dst_png in _discover_ppt_asset_png_mappings(ws_root, paths):
        rel = dst_png.resolve().relative_to(ws_root).as_posix()
        all_mapped.append(rel)
        if _is_ppt_png_stale(src_svg, dst_png, rel, recorded):
            ok, info = _rasterize_svg_to_png(src_svg, dst_png)
            if ok:
                updated.append(rel)
            else:
                errors.append(f"{rel}: {info}")
    return sorted(dict.fromkeys(all_mapped)), sorted(dict.fromkeys(updated)), errors


def _sync_report_assets(ws_dir: Path, paths: dict[str, str]) -> tuple[list[str], list[str]]:
    """Copy fresh diagrams/{tfd,dfd,er}/*.svg files into report/assets/.

    Returns (all_mapped_rel_paths, updated_rel_paths).
    """
    ws_root = ws_dir.resolve()
    all_mapped: list[str] = []
    updated: list[str] = []
    for src, dst in _discover_asset_svg_mappings(ws_root, paths):
        rel = dst.resolve().relative_to(ws_root).as_posix()
        all_mapped.append(rel)
        if _sha256_file(src) != _sha256_file(dst):
            shutil.copy2(src, dst)
            updated.append(rel)
    return sorted(dict.fromkeys(all_mapped)), sorted(dict.fromkeys(updated))


def _build_typst(ws_dir: Path, paths: dict[str, str]) -> dict[str, Any]:
    mapped_assets, updated_assets = _sync_report_assets(ws_dir, paths)
    typ_files = _list_top_typ_files(ws_dir / paths["report_dir"]) + _list_top_typ_files(ws_dir / paths["ppt_dir"])
    if not typ_files:
        if updated_assets:
            return _stage_result(
                "typst",
                "PASS",
                f"Synced {len(updated_assets)} SVG asset(s) to report/assets/ (no top-level .typ documents)",
                details={"emitted": mapped_assets, "synced_assets": updated_assets},
            )
        return _stage_result("typst", "SKIPPED", f"No top-level .typ documents in {paths['report_dir']}/ or {paths['ppt_dir']}/")

    typst_bin = _find_typst_bin()
    if not typst_bin:
        return _stage_result(
            "typst",
            "SKIPPED",
            "typst CLI not found on PATH",
            details={"emitted": mapped_assets, "synced_assets": updated_assets} if mapped_assets else None,
        )

    emitted: list[str] = list(mapped_assets)
    errors: list[str] = []
    compiled = 0

    for typ_file in typ_files:
        pdf_file = typ_file.with_suffix(".pdf")
        before = _snapshot_files(typ_file.parent)
        proc = _run_cmd([typst_bin, "compile", "--root", str(ws_dir), str(typ_file), str(pdf_file)])
        if proc.returncode != 0:
            err_msg = _trim_output(proc.stderr or proc.stdout, max_lines=6)
            errors.append(f"{typ_file.relative_to(ws_dir).as_posix()}: {err_msg or f'exit {proc.returncode}'}")
        else:
            compiled += 1
            after = _snapshot_files(typ_file.parent)
            changed = _diff_emitted(ws_dir, before, after)
            emitted.extend(changed if changed else [str(pdf_file.relative_to(ws_dir).as_posix())])

    emitted = sorted(dict.fromkeys(emitted))
    sync_note = f", synced {len(updated_assets)}/{len(mapped_assets)} asset SVG(s)" if mapped_assets else ""
    details = {"emitted": emitted, "synced_assets": updated_assets}
    if errors:
        return _stage_result(
            "typst",
            "FAIL",
            f"{len(errors)}/{len(typ_files)} Typst doc(s) failed ({compiled} ok{sync_note})",
            details=details,
            output="\n".join(errors),
        )
    return _stage_result(
        "typst",
        "PASS",
        f"Compiled {compiled} Typst doc(s) (--root .{sync_note}) -> {len(emitted)} file(s)",
        details=details,
    )


def _pick_first_edx(directory: Path, preferred_names: tuple[str, ...] = ()) -> Path | None:
    if not directory.is_dir():
        return None
    for name in preferred_names:
        cand = directory / name
        if cand.is_file():
            return cand
    found = sorted(p for p in directory.iterdir() if p.is_file() and p.suffix.lower() == ".edx")
    return found[0] if found else None


def _pick_paper_pdf(report_dir: Path) -> Path | None:
    if not report_dir.is_dir():
        return None
    pdfs = [p for p in report_dir.iterdir() if p.is_file() and p.suffix.lower() == ".pdf"]
    if not pdfs:
        return None
    custom = [p for p in pdfs if p.name.lower() != "report.pdf"]
    pool = custom if custom else pdfs
    preferred = [p for p in pool if p.stem.lower().endswith("_report")]
    ranked = preferred if preferred else pool
    return max(ranked, key=lambda p: (p.stat().st_size, p.stat().st_mtime_ns))


def _pick_slides_pdf(ppt_dir: Path) -> Path | None:
    if not ppt_dir.is_dir():
        return None
    pdfs = [
        p
        for p in ppt_dir.iterdir()
        if p.is_file() and p.suffix.lower() == ".pdf" and "slide" in p.stem.lower()
    ]
    if not pdfs:
        return None
    custom = [p for p in pdfs if p.name.lower() != "slides.pdf"]
    pool = custom if custom else pdfs
    return max(pool, key=lambda p: (p.stat().st_size, p.stat().st_mtime_ns))


def _collect_sql_deliverable_items(
    sql_dist_dir: Path,
    encoding_mode: str | None,
) -> list[tuple[Path, str]]:
    """Collect SQL dist files matching the active encoding mode (UTF8/ and/or GBK/)."""
    items: list[tuple[Path, str]] = []
    if not sql_dist_dir.is_dir():
        return items

    active_mode = encoding_mode
    sql_manifest_path = sql_dist_dir / SQL_MANIFEST_NAME
    if active_mode is None and sql_manifest_path.is_file():
        mres = load_json_strict(sql_manifest_path)
        if mres.status == "READY" and isinstance(mres.data, dict):
            mode_val = mres.data.get("encoding_mode")
            if isinstance(mode_val, str) and mode_val:
                active_mode = mode_val

    want_utf8 = active_mode in (None, "utf8", "utf8-bom", "both")
    want_gbk = active_mode in (None, "gbk", "both")

    # Modern layout: sql/dist/UTF8/ and sql/dist/GBK/
    utf8_sub = sql_dist_dir / "UTF8"
    gbk_sub = sql_dist_dir / "GBK"
    found_modern = False
    if utf8_sub.is_dir():
        found_modern = True
        if want_utf8:
            for p in sorted(utf8_sub.iterdir()):
                if p.is_file() and p.suffix.lower() in (".sql", ".bat"):
                    items.append((p, f"UTF8/{p.name}"))
    if gbk_sub.is_dir():
        # Guard against case-insensitive macOS filesystem aliasing gbk/ == GBK/
        if gbk_sub.resolve() != utf8_sub.resolve() or not utf8_sub.is_dir():
            found_modern = True
            if want_gbk:
                for p in sorted(gbk_sub.iterdir()):
                    if p.is_file() and p.suffix.lower() in (".sql", ".bat"):
                        items.append((p, f"GBK/{p.name}"))

    if not found_modern:
        # Legacy flat layout fallback
        if want_utf8:
            for p in sorted(sql_dist_dir.iterdir()):
                if p.is_file() and p.suffix.lower() in (".sql", ".bat"):
                    items.append((p, f"UTF8/{p.name}"))
        legacy_gbk = sql_dist_dir / "gbk"
        if want_gbk and legacy_gbk.is_dir():
            for p in sorted(legacy_gbk.iterdir()):
                if p.is_file() and p.suffix.lower() in (".sql", ".bat"):
                    items.append((p, f"GBK/{p.name}"))
    return items


def _build_deliverables(
    ws_dir: Path,
    paths: dict[str, str],
    *,
    prior_stages: dict[str, dict[str, Any]] | None = None,
    encoding_mode: str | None = None,
) -> dict[str, Any]:
    """Transactionally assemble 交付成品/ inside .staging_deliverables/ and atomically swap."""
    ws_root = ws_dir.resolve()
    deliv_root = (ws_root / paths["deliverables_dir"]).resolve()
    diagrams_dir = ws_root / paths["diagrams_dir"]
    tables_dir = ws_root / paths["tables_dir"]
    sql_dist_dir = ws_root / paths["sql_dist_dir"]
    report_dir = ws_root / paths["report_dir"]
    ppt_dir = ws_root / paths["ppt_dir"]

    # Safety: refuse to wipe an unmanaged non-empty deliverables dir
    if deliv_root.is_dir() and any(deliv_root.iterdir()) and not _has_managed_marker(deliv_root):
        return _stage_result(
            "deliverables",
            "FAIL",
            f"Refusing to overwrite unmanaged directory '{paths['deliverables_dir']}/' without {MANAGED_MARKER}",
        )

    plan: dict[str, list[tuple[Path, str]]] = {
        "01-需求分析": [],
        "02-概念设计": [],
        "03-Oracle实施": [],
        "04-论文与汇报": [],
    }

    # 01-需求分析: DFD .edx (named accurately by layer completeness) + 数据字典.xlsx
    dfd_edx: Path | None = None
    dfd_levels: list[int] = []
    if prior_stages and "diagrams" in prior_stages:
        diag_details = prior_stages["diagrams"].get("details") or {}
        fresh_dfd = (diag_details.get("fresh_edx") or {}).get("dfd") or []
        if fresh_dfd:
            cand = ws_root / fresh_dfd[0]
            if cand.is_file():
                dfd_edx = cand
        dfd_levels = list(diag_details.get("dfd_levels") or [])
    else:
        dfd_edx = _pick_first_edx(diagrams_dir / "dfd", ("dfd_all_tabs.edx", "dfd_bundle.edx"))
        dfd_levels = _detect_dfd_levels_from_specs(ws_root, paths)

    if dfd_edx:
        dfd_out_name = _dfd_deliverable_filename(dfd_levels) if dfd_levels else "数据流程图_草稿.edx"
        plan["01-需求分析"].append((dfd_edx, dfd_out_name))

    dd_xlsx = tables_dir / "dd_tables.xlsx"
    if dd_xlsx.is_file():
        if prior_stages and "tables" in prior_stages:
            tbl_emitted = (prior_stages["tables"].get("details") or {}).get("emitted") or []
            if any(Path(p).name == "dd_tables.xlsx" for p in tbl_emitted):
                plan["01-需求分析"].append((dd_xlsx, "数据字典.xlsx"))
        else:
            plan["01-需求分析"].append((dd_xlsx, "数据字典.xlsx"))

    # 02-概念设计
    er_dir = diagrams_dir / "er"
    if er_dir.is_dir():
        er_global = er_dir / "er_global.edx"
        if not er_global.is_file():
            global_cands = sorted(
                p for p in er_dir.iterdir()
                if p.is_file() and p.suffix.lower() == ".edx" and "global" in p.stem.lower()
            )
            er_global = global_cands[0] if global_cands else er_global
        if er_global.is_file():
            plan["02-概念设计"].append((er_global, "全局E-R图.edx"))
        for local_edx in sorted(er_dir.glob("er_local_*.edx")):
            suffix = local_edx.stem[len("er_local_"):] or local_edx.stem
            plan["02-概念设计"].append((local_edx, f"分E-R图_{suffix}.edx"))

    # 03-Oracle实施 (only active encoding mode!)
    plan["03-Oracle实施"] = _collect_sql_deliverable_items(sql_dist_dir, encoding_mode)

    # 04-论文与汇报
    paper_pdf = _pick_paper_pdf(report_dir)
    if paper_pdf:
        plan["04-论文与汇报"].append((paper_pdf, "课程论文.pdf"))
    pptx_file = _pick_pptx_file(ppt_dir, ws_root / paths["ppt_out_file"])
    pptx_pdf_source: str | None = None
    if pptx_file:
        plan["04-论文与汇报"].append((pptx_file, "答辩PPT.pptx"))
    else:
        slides_pdf = _pick_slides_pdf(ppt_dir)
        if slides_pdf:
            plan["04-论文与汇报"].append((slides_pdf, "答辩PPT.pdf"))
            pptx_pdf_source = "typst_slides"

    total_files = sum(len(items) for items in plan.values())
    if total_files == 0:
        if deliv_root.is_dir() and _has_managed_marker(deliv_root):
            _safe_rmtree(deliv_root, ws_root, require_marker=True)
        return _stage_result("deliverables", "SKIPPED", "No built submission artifacts ready yet")

    staging_dir = ws_root / STAGING_DIR_NAME
    prev_dir = ws_root / PREV_DELIV_DIR_NAME

    try:
        if staging_dir.exists():
            _safe_rmtree(staging_dir, ws_root, require_marker=False)
        staging_dir.mkdir(parents=True, exist_ok=True)
        _write_managed_marker(staging_dir, "deliverables")

        emitted_rel_within: list[str] = []
        counts: dict[str, int] = {}

        for sub_name, items in plan.items():
            if not items:
                continue
            sub_dir = staging_dir / sub_name
            sub_dir.mkdir(parents=True, exist_ok=True)
            for src, rel_dst in items:
                dst = sub_dir / rel_dst
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dst)
                emitted_rel_within.append(f"{sub_name}/{rel_dst}")
            counts[sub_name] = len(items)

        # Optional LibreOffice PPTX->PDF export inside staging before swap
        if pptx_file:
            pptx_dst = staging_dir / "04-论文与汇报" / "答辩PPT.pptx"
            pptx_pdf_dst = staging_dir / "04-论文与汇报" / "答辩PPT.pdf"
            if PPT_PREVIEW_SCRIPT.is_file() and pptx_dst.is_file():
                proc = _run_cmd(
                    [sys.executable, str(PPT_PREVIEW_SCRIPT), str(pptx_dst), "--pdf-out", str(pptx_pdf_dst)]
                )
                if proc.returncode == 0 and pptx_pdf_dst.is_file():
                    emitted_rel_within.append("04-论文与汇报/答辩PPT.pdf")
                    counts["04-论文与汇报"] = counts.get("04-论文与汇报", 0) + 1
                    pptx_pdf_source = "libreoffice_from_pptx"
                else:
                    if pptx_pdf_dst.exists():
                        pptx_pdf_dst.unlink()
                    pptx_pdf_source = "libreoffice_unavailable"

        # Atomic swap: deliv_root -> prev_dir, staging_dir -> deliv_root, delete prev_dir
        if prev_dir.exists():
            _safe_rmtree(prev_dir, ws_root, require_marker=False)

        had_old = deliv_root.exists()
        if had_old:
            deliv_root.rename(prev_dir)
        try:
            staging_dir.rename(deliv_root)
        except Exception:
            if had_old and prev_dir.exists() and not deliv_root.exists():
                prev_dir.rename(deliv_root)
            raise
        if had_old and prev_dir.exists():
            _safe_rmtree(prev_dir, ws_root, require_marker=False)

        emitted = [f"{paths['deliverables_dir']}/{p}" for p in emitted_rel_within]
        summary_parts = [f"{k}={v}" for k, v in counts.items()]
        details: dict[str, Any] = {"counts": counts, "emitted": emitted}
        if pptx_pdf_source:
            details["pptx_pdf_source"] = pptx_pdf_source
        return _stage_result(
            "deliverables",
            "PASS",
            f"Refreshed {paths['deliverables_dir']}/ ({', '.join(summary_parts)}) -> {len(emitted)} clean file(s)",
            details=details,
        )
    except Exception as exc:
        if staging_dir.exists():
            try:
                _safe_rmtree(staging_dir, ws_root, require_marker=False)
            except Exception:
                pass
        return _stage_result(
            "deliverables",
            "FAIL",
            f"Transactional deliverables swap failed (previous deliverables preserved): {exc}",
        )


def _print_dashboard(title: str, ws_dir: Path, stages: list[dict[str, Any]], *, overall: str | None = None) -> None:
    print(f"{title}: {ws_dir}")
    print("-" * 64)
    for st in stages:
        tag = f"[{st['status']:<10}]"
        print(f"{tag} {st['stage']:<12} {st['summary']}")
        if st.get("output"):
            for line in st["output"].splitlines():
                print(f"             {line}")
    print("-" * 64)
    counts: dict[str, int] = {}
    for s in stages:
        st_name = s["status"]
        counts[st_name] = counts.get(st_name, 0) + 1
    if overall is None:
        bad = any(s["status"] == "FAIL" for s in stages)
        overall = "FAIL" if bad else "PASS"
    parts = ", ".join(
        f"{k}={counts.get(k, 0)}"
        for k in ("PASS", "FAIL", "STALE", "INCOMPLETE", "UNKNOWN", "SKIPPED")
        if counts.get(k, 0) or k in ("PASS", "FAIL", "SKIPPED")
    )
    print(f"Overall: {overall} ({parts})")


# ---------------------------------------------------------------------------
# Subcommand: build
# ---------------------------------------------------------------------------
def cmd_build(args: argparse.Namespace) -> int:
    ws_dir = Path(args.dir).expanduser().resolve()
    if not ws_dir.is_dir():
        msg = f"Workspace directory not found: {ws_dir}"
        if args.json:
            print(json.dumps({"ok": False, "error": msg}, ensure_ascii=False, indent=2))
        else:
            print(f"ERROR: {msg}", file=sys.stderr)
        return 1

    try:
        manifest, _ = _load_manifest_strict(ws_dir)
    except ValueError as exc:
        msg = str(exc)
        if args.json:
            print(json.dumps({"ok": False, "error": msg}, ensure_ascii=False, indent=2))
        else:
            print(f"ERROR: {msg}", file=sys.stderr)
        return 1

    paths = manifest["paths"]
    encoding_mode = args.encoding
    selected = (
        ("diagrams", "tables", "sql", "ppt", "typst", "deliverables")
        if args.only == "all"
        else (args.only,)
    )

    stages: list[dict[str, Any]] = []
    stage_map: dict[str, dict[str, Any]] = {}

    for name in selected:
        if name == "diagrams":
            st = _build_diagrams(ws_dir, paths, strict=args.strict)
        elif name == "tables":
            st = _build_tables(ws_dir, paths)
        elif name == "sql":
            st = _build_sql(
                ws_dir,
                paths,
                manifest["oracle"],
                encoding=encoding_mode,
                strict=args.strict,
                force=args.force,
            )
        elif name == "ppt":
            st = _build_ppt(ws_dir, paths)
        elif name == "typst":
            st = _build_typst(ws_dir, paths)
        elif name == "deliverables":
            failed_prev = [s["stage"] for s in stages if s["status"] == "FAIL"]
            if args.only == "all" and failed_prev:
                st = _stage_result(
                    "deliverables",
                    "SKIPPED",
                    f"Preserved previous {paths['deliverables_dir']}/ because build stage(s) failed: {', '.join(failed_prev)}",
                    details={"preserved_previous": True, "failed_stages": failed_prev},
                )
            else:
                st = _build_deliverables(
                    ws_dir,
                    paths,
                    prior_stages=stage_map if args.only == "all" else None,
                    encoding_mode=encoding_mode if ("sql" in stage_map and stage_map["sql"]["status"] == "PASS") else None,
                )
        else:
            continue
        stages.append(st)
        stage_map[name] = st

    ok = all(s["status"] != "FAIL" for s in stages)
    if ok and args.only == "all":
        _write_build_manifest(ws_dir, paths, manifest["oracle"], encoding_mode=encoding_mode, stages=stages)

    if args.json:
        print(
            json.dumps(
                {
                    "ok": ok,
                    "workspace": str(ws_dir),
                    "only": args.only,
                    "encoding": encoding_mode,
                    "build_manifest": BUILD_MANIFEST_NAME if (ok and args.only == "all") else None,
                    "stages": stages,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    else:
        _print_dashboard("Practicum Build", ws_dir, stages, overall="PASS" if ok else "FAIL")

    return 0 if ok else 1


# ---------------------------------------------------------------------------
# Check stages
# ---------------------------------------------------------------------------
def _check_freshness(ws_dir: Path, paths: dict[str, str]) -> dict[str, Any]:
    """Compare current workspace source SHA-256 hashes against build_manifest.json and sql_manifest.json."""
    ws_root = ws_dir.resolve()
    bm_path = ws_root / BUILD_MANIFEST_NAME
    sql_dist = ws_root / paths["sql_dist_dir"]
    sql_manifest_path = sql_dist / SQL_MANIFEST_NAME
    cur_src_hashes = _collect_src_hashes(ws_root, paths)
    cur_sql_hashes = _collect_sql_src_hashes(ws_root, paths)

    if not cur_src_hashes:
        return _stage_result("freshness", "SKIPPED", "No source files present to verify build freshness")

    stale_reasons: list[str] = []
    bm_res = load_json_strict(bm_path)
    if bm_res.status in ("EMPTY", "INVALID"):
        return _stage_result("freshness", "FAIL", f"Corrupt {BUILD_MANIFEST_NAME}", output=bm_res.format_error())
    if bm_res.status == "MISSING":
        # No build manifest yet: check whether SQL dist exists without manifest or differs, or diagram assets stale
        stale_assets_nomf: list[str] = []
        for src_svg, dst_asset in _discover_asset_svg_mappings(ws_root, paths):
            if _sha256_file(src_svg) != _sha256_file(dst_asset):
                src_rel = src_svg.resolve().relative_to(ws_root).as_posix()
                dst_rel = dst_asset.resolve().relative_to(ws_root).as_posix()
                stale_assets_nomf.append(f"{dst_rel} != {src_rel}")
        stale_ppt_assets_nomf: list[str] = []
        for src_svg, dst_png in _discover_ppt_asset_png_mappings(ws_root, paths):
            dst_rel = dst_png.resolve().relative_to(ws_root).as_posix()
            if _is_ppt_png_stale(src_svg, dst_png, dst_rel, {}):
                src_rel = src_svg.resolve().relative_to(ws_root).as_posix()
                stale_ppt_assets_nomf.append(f"{dst_rel} older than {src_rel}")
        if stale_assets_nomf:
            stale_reasons.append(
                f"report/assets SVG(s) out of sync with diagrams/: {', '.join(stale_assets_nomf[:8])}"
                + (f" (+{len(stale_assets_nomf) - 8} more)" if len(stale_assets_nomf) > 8 else "")
            )
        if stale_ppt_assets_nomf:
            stale_reasons.append(
                f"ppt/assets PNG(s) older than diagrams/: {', '.join(stale_ppt_assets_nomf[:8])}"
                + (f" (+{len(stale_ppt_assets_nomf) - 8} more)" if len(stale_ppt_assets_nomf) > 8 else "")
            )
        if cur_sql_hashes and sql_dist.is_dir() and any(sql_dist.rglob("*.sql")):
            if sql_manifest_path.is_file():
                sres = load_json_strict(sql_manifest_path)
                if sres.status == "READY" and isinstance(sres.data, dict):
                    rec_sql = sres.data.get("src_hashes") or {}
                    if rec_sql != cur_sql_hashes:
                        stale_reasons.append("sql/src changed since sql_manifest.json was generated")
            else:
                stale_reasons.append(f"Missing {BUILD_MANIFEST_NAME} and {SQL_MANIFEST_NAME}")
        if stale_reasons:
            nomf_details: dict[str, Any] = {}
            if stale_assets_nomf:
                nomf_details["stale_assets"] = stale_assets_nomf
            if stale_ppt_assets_nomf:
                nomf_details["stale_ppt_assets"] = stale_ppt_assets_nomf
            return _stage_result(
                "freshness",
                "STALE",
                "Build outputs are stale; re-run build",
                details=nomf_details or None,
                output="\n".join(stale_reasons),
            )
        return _stage_result("freshness", "SKIPPED", f"No {BUILD_MANIFEST_NAME} yet (run build first)")

    bm_data = bm_res.data
    if not isinstance(bm_data, dict):
        return _stage_result("freshness", "FAIL", f"{BUILD_MANIFEST_NAME} must be a JSON object")

    rec_hashes = bm_data.get("src_hashes") or {}
    if not isinstance(rec_hashes, dict):
        return _stage_result("freshness", "FAIL", f"{BUILD_MANIFEST_NAME} src_hashes must be an object")

    changed: list[str] = []
    added: list[str] = []
    removed: list[str] = []
    for k, v in cur_src_hashes.items():
        if k not in rec_hashes:
            added.append(k)
        elif rec_hashes[k] != v:
            changed.append(k)
    for k in rec_hashes:
        if k not in cur_src_hashes:
            removed.append(k)

    if changed:
        stale_reasons.append(f"Modified since build: {', '.join(sorted(changed)[:8])}")
    if added:
        stale_reasons.append(f"Added since build: {', '.join(sorted(added)[:8])}")
    if removed:
        stale_reasons.append(f"Removed since build: {', '.join(sorted(removed)[:8])}")

    if cur_sql_hashes and sql_manifest_path.is_file():
        sres = load_json_strict(sql_manifest_path)
        if sres.status == "READY" and isinstance(sres.data, dict):
            rec_sql = sres.data.get("src_hashes") or {}
            if isinstance(rec_sql, dict) and rec_sql != cur_sql_hashes:
                stale_reasons.append("sql/src hashes differ from sql/dist/sql_manifest.json")

    stale_assets: list[str] = []
    for src_svg, dst_asset in _discover_asset_svg_mappings(ws_root, paths):
        if _sha256_file(src_svg) != _sha256_file(dst_asset):
            src_rel = src_svg.resolve().relative_to(ws_root).as_posix()
            dst_rel = dst_asset.resolve().relative_to(ws_root).as_posix()
            stale_assets.append(f"{dst_rel} != {src_rel}")
    if stale_assets:
        stale_reasons.append(
            f"report/assets SVG(s) out of sync with diagrams/: {', '.join(stale_assets[:8])}"
            + (f" (+{len(stale_assets) - 8} more)" if len(stale_assets) > 8 else "")
        )

    recorded_ppt_src: dict[str, str] = {}
    if isinstance(bm_data.get("dist_files"), list):
        for item in bm_data["dist_files"]:
            if isinstance(item, dict) and item.get("path") and item.get("source_svg_sha256"):
                recorded_ppt_src[str(item["path"])] = str(item["source_svg_sha256"])
    stale_ppt_assets: list[str] = []
    for src_svg, dst_png in _discover_ppt_asset_png_mappings(ws_root, paths):
        dst_rel = dst_png.resolve().relative_to(ws_root).as_posix()
        if _is_ppt_png_stale(src_svg, dst_png, dst_rel, recorded_ppt_src):
            src_rel = src_svg.resolve().relative_to(ws_root).as_posix()
            stale_ppt_assets.append(f"{dst_rel} out of sync with {src_rel}")
    if stale_ppt_assets:
        stale_reasons.append(
            f"ppt/assets PNG(s) out of sync with diagrams/: {', '.join(stale_ppt_assets[:8])}"
            + (f" (+{len(stale_ppt_assets) - 8} more)" if len(stale_ppt_assets) > 8 else "")
        )

    if stale_reasons:
        return _stage_result(
            "freshness",
            "STALE",
            f"Build artifacts are STALE ({len(changed)} modified, {len(added)} added, {len(removed)} removed, {len(stale_assets)} stale asset SVG(s), {len(stale_ppt_assets)} stale PPT PNG(s))",
            details={
                "modified": sorted(changed),
                "added": sorted(added),
                "removed": sorted(removed),
                "stale_assets": stale_assets,
                "stale_ppt_assets": stale_ppt_assets,
            },
            output="\n".join(stale_reasons),
        )

    return _stage_result(
        "freshness",
        "PASS",
        f"All {len(cur_src_hashes)} source file(s) match {BUILD_MANIFEST_NAME} (encoding={bm_data.get('encoding_mode')})",
        details={"encoding_mode": bm_data.get("encoding_mode"), "src_count": len(cur_src_hashes)},
    )


def _check_qa(
    ws_dir: Path,
    paths: dict[str, str],
    *,
    strict: bool,
    profile: str,
) -> dict[str, Any]:
    if not QA_SCRIPT.is_file():
        return _stage_result("qa", "SKIPPED", f"Tool missing: {QA_SCRIPT.name}")

    dfd_dir = ws_dir / paths["dfd_dir"]
    dfd_bundle_ext = ws_dir / "specs" / "dfd_bundle.json"
    dfd_dir_files = _list_json_files(dfd_dir)
    has_dfd_dir = bool(dfd_dir_files)
    has_dfd_ext_bundle = dfd_bundle_ext.is_file() and not has_dfd_dir

    tfd_dir = ws_dir / paths["tfd_dir"]
    has_tfd = bool(_list_json_files(tfd_dir))

    dd_path = ws_dir / paths["dd_file"]
    dd_state, dd_res = _inspect_dd_file(dd_path)
    rel_path = ws_dir / paths["relations_file"]
    rel_state, rel_res = _inspect_relations_file(rel_path)
    deck_path = ws_dir / paths["ppt_deck_file"]
    deck_state, deck_res = _inspect_deck_file(deck_path)
    facts_path = ws_dir / paths["facts_file"]
    facts_state, facts_res = _inspect_facts_file(facts_path)
    er_file = _pick_er_file(ws_dir / paths["er_dir"])
    practicum_path = ws_dir / MANIFEST_NAME

    # Immediately surface corrupt/empty JSON as FAIL rather than silently skipping
    pre_errors: list[str] = []
    if dd_state in ("EMPTY", "INVALID"):
        pre_errors.append(dd_res.format_error())
    if rel_state in ("EMPTY", "INVALID"):
        pre_errors.append(rel_res.format_error())
    if deck_state in ("EMPTY", "INVALID"):
        pre_errors.append(deck_res.format_error())
    if facts_state in ("EMPTY", "INVALID"):
        pre_errors.append(facts_res.format_error())
    for d in (dfd_dir, tfd_dir, ws_dir / paths["er_dir"]):
        for jf in _list_json_files(d):
            jres = load_json_strict(jf)
            if jres.status in ("EMPTY", "INVALID"):
                pre_errors.append(jres.format_error())
    if has_dfd_ext_bundle:
        bres = load_json_strict(dfd_bundle_ext)
        if bres.status in ("EMPTY", "INVALID"):
            pre_errors.append(bres.format_error())

    if pre_errors:
        return _stage_result(
            "qa",
            "FAIL",
            f"INVALID JSON detected in {len(pre_errors)} spec file(s)",
            details={"status_reason": "INVALID_JSON"},
            output="\n".join(pre_errors),
        )

    has_dd = dd_state == "READY"
    has_rel = rel_state == "READY"
    has_deck = deck_state == "READY"
    has_facts = facts_state == "READY"
    sql_src_dir = ws_dir / paths["sql_src_dir"]
    sql_dist_dir = ws_dir / paths["sql_dist_dir"]
    sql_dir_for_qa: Path | None = None
    if sql_src_dir.is_dir() and list(sql_src_dir.rglob("*.sql")):
        sql_dir_for_qa = sql_src_dir
    elif sql_dist_dir.is_dir() and list(sql_dist_dir.rglob("*.sql")):
        sql_dir_for_qa = sql_dist_dir

    if not any((has_dfd_dir, has_dfd_ext_bundle, has_tfd, has_dd, er_file, has_rel)):
        if profile == "release":
            return _stage_result(
                "qa",
                "INCOMPLETE",
                "Release profile requires TFD, 3-layer DFD, DD, E-R, and relations specs (workspace is empty)",
            )
        return _stage_result("qa", "SKIPPED", "No DFD/TFD/DD/ER/relations specs authored yet")

    cmd = [sys.executable, str(QA_SCRIPT), "--json", "--profile", profile, "--validate-schemas"]
    checked: list[str] = []
    if has_dfd_dir:
        cmd.extend(["--dfd-dir", str(dfd_dir)])
        checked.append("DFD")
    elif has_dfd_ext_bundle:
        cmd.extend(["--dfd", str(dfd_bundle_ext)])
        checked.append("DFD")
    if has_tfd:
        cmd.extend(["--tfd-dir", str(tfd_dir)])
        checked.append("TFD")
    if has_dd:
        cmd.extend(["--dd", str(dd_path)])
        checked.append("DD")
    if er_file:
        cmd.extend(["--er", str(er_file)])
        checked.append("ER")
    if has_rel:
        cmd.extend(["--relations", str(rel_path)])
        checked.append("REL")
    if sql_dir_for_qa is not None:
        cmd.extend(["--sql-dir", str(sql_dir_for_qa)])
        checked.append("SQL")
    if has_deck:
        cmd.extend(["--deck", str(deck_path)])
        checked.append("DECK")
    if has_facts:
        cmd.extend(["--facts", str(facts_path)])
        checked.append("FACTS")
    if practicum_path.is_file():
        cmd.extend(["--practicum", str(practicum_path)])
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
        qa_status = str(parsed.get("status") or ("PASS" if proc.returncode == 0 else "FAIL"))
        unknown_nf_rels = [
            r["name"]
            for r in (parsed.get("relations") or [])
            if isinstance(r, dict) and str(r.get("normal_form") or "").upper() == "UNKNOWN"
        ]
        if errs > 0 or (strict and warns > 0):
            status = "FAIL"
        elif unknown_nf_rels:
            status = "UNKNOWN"
        elif qa_status in ("INCOMPLETE", "UNKNOWN"):
            status = qa_status
        else:
            status = "PASS" if proc.returncode == 0 else "FAIL"

        summary = f"Checked {'/'.join(checked)} [profile={profile}]: {errs} error(s), {warns} warning(s)"
        if unknown_nf_rels:
            summary += f"; UNKNOWN NF: {', '.join(unknown_nf_rels)}"
        detail_lines: list[str] = []
        if status != "PASS":
            for iss in parsed.get("issues", []):
                if iss.get("severity") in ("error", "warning"):
                    detail_lines.append(
                        f"{str(iss.get('severity')).upper()} {iss.get('code')}: {iss.get('message')}"
                    )
        return _stage_result(
            "qa",
            status,
            summary,
            details={
                "checked": checked,
                "counts": cnt,
                "unknown_nf_relations": unknown_nf_rels,
                "dfd_levels": (parsed.get("dfd") or {}).get("levels_present", []),
                "cross": parsed.get("cross"),
            },
            output=_trim_output("\n".join(detail_lines), max_lines=14),
        )

    return _stage_result(
        "qa",
        "PASS" if proc.returncode == 0 else "FAIL",
        f"check_artifacts.py exited {proc.returncode} ({'/'.join(checked)})",
        output=_trim_output(proc.stderr or proc.stdout),
    )


def _check_oracle(ws_dir: Path, paths: dict[str, str], *, strict: bool, profile: str) -> dict[str, Any]:
    if not ORACLE_VAL_SCRIPT.is_file():
        return _stage_result("oracle", "SKIPPED", f"Tool missing: {ORACLE_VAL_SCRIPT.name}")

    dist_dir = ws_dir / paths["sql_dist_dir"]
    src_dir = ws_dir / paths["sql_src_dir"]
    src_sql = sorted(src_dir.rglob("*.sql")) if src_dir.is_dir() else []
    dist_sql = sorted(dist_dir.rglob("*.sql")) if dist_dir.is_dir() else []

    if not src_sql and not dist_sql:
        if profile == "release":
            return _stage_result("oracle", "INCOMPLETE", "No .sql files in sql/src/ or sql/dist/")
        return _stage_result("oracle", "SKIPPED", "No .sql files in sql/dist/ or sql/src/")

    rel_path = ws_dir / paths["relations_file"]
    rel_state, _ = _inspect_relations_file(rel_path)

    def _run_val(target: Path) -> tuple[int, dict[str, Any] | None, str]:
        cmd = [sys.executable, str(ORACLE_VAL_SCRIPT), str(target), "--encoding", "auto", "--json"]
        if rel_state == "READY":
            cmd.extend(["--relations", str(rel_path)])
        if strict:
            cmd.append("--strict")
        proc = _run_cmd(cmd)
        parsed = None
        try:
            parsed = json.loads(proc.stdout)
        except Exception:
            pass
        return proc.returncode, parsed, _trim_output(proc.stderr or proc.stdout, max_lines=10)

    # Separately validate sql/src/ AND sql/dist/
    sub_reports: dict[str, Any] = {}
    detail_lines: list[str] = []
    any_fail = False
    is_stale = False
    total_errs = 0
    total_warns = 0

    for label, target, files in (
        (paths["sql_src_dir"], src_dir, src_sql),
        (paths["sql_dist_dir"], dist_dir, dist_sql),
    ):
        if not files:
            continue
        rc, parsed, raw_out = _run_val(target)
        if isinstance(parsed, dict) and isinstance(parsed.get("summary"), dict):
            s = parsed["summary"]
            errs = int(s.get("error_count", 0))
            warns = int(s.get("warning_count", 0))
            total_errs += errs
            total_warns += warns
            sub_reports[label] = {
                "files": len(files),
                "error_count": errs,
                "warning_count": warns,
                "encoding_mode": s.get("encoding_mode", "auto"),
            }
            if rc != 0:
                any_fail = True
                for iss in parsed.get("issues", []):
                    detail_lines.append(
                        f"[{label} {iss.get('severity')}] {iss.get('code')} {Path(str(iss.get('file', ''))).name}:{iss.get('line')} - {iss.get('message')}"
                    )
        else:
            if rc != 0:
                any_fail = True
                detail_lines.append(f"[{label}] validate_oracle_sql.py exited {rc}: {raw_out}")

    # Check sql/src vs sql/dist/sql_manifest.json freshness
    if src_sql:
        sql_manifest_path = dist_dir / SQL_MANIFEST_NAME
        cur_sql_hashes = _collect_sql_src_hashes(ws_dir, paths)
        if not dist_sql:
            is_stale = True
            detail_lines.append("sql/src/ has SQL files but sql/dist/ has not been packaged yet.")
        elif sql_manifest_path.is_file():
            mres = load_json_strict(sql_manifest_path)
            if mres.status == "READY" and isinstance(mres.data, dict):
                rec_sql = mres.data.get("src_hashes") or {}
                if rec_sql != cur_sql_hashes:
                    is_stale = True
                    detail_lines.append("sql/src/ content changed since sql/dist/sql_manifest.json was built.")
            else:
                any_fail = True
                detail_lines.append(mres.format_error() or f"Invalid {SQL_MANIFEST_NAME}")

    if any_fail:
        status = "FAIL"
    elif is_stale:
        status = "STALE"
    else:
        status = "PASS"

    parts = [f"{k}={v['files']}f({v['error_count']}e/{v['warning_count']}w)" for k, v in sub_reports.items()]
    summary = f"Scanned {', '.join(parts)}: {total_errs} error(s), {total_warns} warning(s)"
    if is_stale and not any_fail:
        summary += " [STALE vs sql/src]"
    return _stage_result(
        "oracle",
        status,
        summary,
        details={"sub_reports": sub_reports, "stale": is_stale, "error_count": total_errs, "warning_count": total_warns},
        output=_trim_output("\n".join(detail_lines), max_lines=14),
    )


def _check_ppt(ws_dir: Path, paths: dict[str, str], ppt_cfg: dict[str, Any], *, strict: bool, profile: str) -> dict[str, Any]:
    if not PPT_AUDIT_SCRIPT.is_file():
        return _stage_result("ppt", "SKIPPED", f"Tool missing: {PPT_AUDIT_SCRIPT.name}")

    pptx_file = _pick_pptx_file(ws_dir / paths["ppt_dir"], ws_dir / paths["ppt_out_file"])
    if pptx_file is None:
        if profile == "release":
            return _stage_result("ppt", "INCOMPLETE", f"No built .pptx found under {paths['ppt_dir']}/")
        return _stage_result("ppt", "SKIPPED", f"No built .pptx found under {paths['ppt_dir']}/")

    fail_on = "medium" if (strict or profile == "release") else "high"
    expected_minutes = str(ppt_cfg.get("expected_minutes", 5))
    cmd = [
        sys.executable,
        str(PPT_AUDIT_SCRIPT),
        str(pptx_file),
        "--expected-minutes",
        expected_minutes,
        "--fail-on",
        fail_on,
        "--json",
    ]
    proc = _run_cmd(cmd)
    parsed = None
    try:
        parsed = json.loads(proc.stdout)
    except Exception:
        pass

    if isinstance(parsed, dict) and isinstance(parsed.get("finding_counts"), dict):
        fc = parsed["finding_counts"]
        high = int(fc.get("high", 0))
        med = int(fc.get("medium", 0))
        low = int(fc.get("low", 0))
        est = parsed.get("estimated_speaking_minutes", 0)
        slides = parsed.get("slide_count", 0)
        status = "PASS" if proc.returncode == 0 else "FAIL"
        summary = (
            f"{pptx_file.relative_to(ws_dir).as_posix()} ({slides} slides, ~{est} min): "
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
            details={"file": str(pptx_file.relative_to(ws_dir).as_posix()), "finding_counts": fc, "estimated_minutes": est},
            output=_trim_output("\n".join(detail_lines), max_lines=12),
        )

    return _stage_result(
        "ppt",
        "PASS" if proc.returncode == 0 else "FAIL",
        f"audit_pptx_quality.py exited {proc.returncode}",
        output=_trim_output(proc.stderr or proc.stdout),
    )


def _check_release_completeness(
    ws_dir: Path,
    paths: dict[str, str],
    manifest_res: JsonLoadResult,
    qa_stage: dict[str, Any],
) -> dict[str, Any]:
    """Verify full deliverable completeness and required tools for --profile release."""
    missing: list[str] = []

    if manifest_res.status != "READY":
        missing.append(MANIFEST_NAME)
    if not _list_json_files(ws_dir / paths["tfd_dir"]):
        missing.append(f"{paths['tfd_dir']}/*.json (TFD)")
    dfd_levels = set((qa_stage.get("details") or {}).get("dfd_levels") or [])
    if not (0 in dfd_levels and 1 in dfd_levels and any(lv >= 2 for lv in dfd_levels)):
        missing.append(f"complete 3-layer DFD (L0+L1+>=1 L2; present={sorted(dfd_levels)})")
    dd_state, _ = _inspect_dd_file(ws_dir / paths["dd_file"])
    if dd_state != "READY":
        missing.append(paths["dd_file"])
    if not _list_json_files(ws_dir / paths["er_dir"]):
        missing.append(f"{paths['er_dir']}/*.json (E-R)")
    rel_state, _ = _inspect_relations_file(ws_dir / paths["relations_file"])
    if rel_state != "READY":
        missing.append(paths["relations_file"])
    sql_src = ws_dir / paths["sql_src_dir"]
    if not (sql_src.is_dir() and list(sql_src.rglob("*.sql"))):
        missing.append(f"{paths['sql_src_dir']}/*.sql")
    sql_dist = ws_dir / paths["sql_dist_dir"]
    if not (sql_dist.is_dir() and list(sql_dist.rglob("*.sql"))):
        missing.append(f"{paths['sql_dist_dir']}/ (packaged SQL)")
    if not _find_typst_bin():
        missing.append("typst CLI (required in release profile for course paper PDF)")
    if not _pick_paper_pdf(ws_dir / paths["report_dir"]):
        missing.append(f"{paths['report_dir']}/*.pdf (course paper PDF)")
    if not _pick_pptx_file(ws_dir / paths["ppt_dir"], ws_dir / paths["ppt_out_file"]):
        missing.append(paths["ppt_out_file"])
    deliv_root = ws_dir / paths["deliverables_dir"]
    if not deliv_root.is_dir() or not (deliv_root / "01-需求分析").is_dir():
        missing.append(f"{paths['deliverables_dir']}/ (run build)")

    if missing:
        return _stage_result(
            "release",
            "INCOMPLETE",
            f"Release incomplete: {len(missing)} required item(s) or tool(s) missing",
            details={"missing": missing},
            output="\n".join(f"- {m}" for m in missing),
        )
    return _stage_result(
        "release",
        "PASS",
        "All required release deliverables and tools are present",
        details={"missing": []},
    )


# ---------------------------------------------------------------------------
# Subcommand: check
# ---------------------------------------------------------------------------
def cmd_check(args: argparse.Namespace) -> int:
    ws_dir = Path(args.dir).expanduser().resolve()
    if not ws_dir.is_dir():
        msg = f"Workspace directory not found: {ws_dir}"
        if args.json:
            print(json.dumps({"ok": False, "error": msg}, ensure_ascii=False, indent=2))
        else:
            print(f"ERROR: {msg}", file=sys.stderr)
        return 1

    try:
        manifest, manifest_res = _load_manifest_strict(ws_dir)
    except ValueError as exc:
        msg = str(exc)
        if args.json:
            print(json.dumps({"ok": False, "error": msg}, ensure_ascii=False, indent=2))
        else:
            print(f"ERROR: {msg}", file=sys.stderr)
        return 1

    profile = args.profile
    strict = bool(args.strict)
    paths = manifest["paths"]

    qa_stage = _check_qa(ws_dir, paths, strict=strict, profile=profile)
    oracle_stage = _check_oracle(ws_dir, paths, strict=strict, profile=profile)
    ppt_stage = _check_ppt(ws_dir, paths, manifest["ppt"], strict=strict, profile=profile)
    freshness_stage = _check_freshness(ws_dir, paths)

    stages = [qa_stage, oracle_stage, ppt_stage, freshness_stage]
    if profile == "release":
        stages.append(_check_release_completeness(ws_dir, paths, manifest_res, qa_stage))

    statuses = {s["status"] for s in stages}
    if "FAIL" in statuses:
        overall = "FAIL"
        ok = False
    elif profile == "release" and (statuses & {"INCOMPLETE", "STALE", "UNKNOWN", "SKIPPED"}):
        if "INCOMPLETE" in statuses:
            overall = "INCOMPLETE"
        elif "STALE" in statuses:
            overall = "STALE"
        elif "UNKNOWN" in statuses:
            overall = "UNKNOWN"
        else:
            overall = "INCOMPLETE"
        ok = False
    elif strict and "STALE" in statuses:
        overall = "STALE"
        ok = False
    else:
        overall = "PASS"
        ok = True

    if args.json:
        print(
            json.dumps(
                {
                    "ok": ok,
                    "status": overall,
                    "profile": profile,
                    "workspace": str(ws_dir),
                    "strict": strict,
                    "stages": stages,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    else:
        _print_dashboard("Practicum Check", ws_dir, stages, overall=overall)

    return 0 if ok else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Unified workspace bootstrapper & build/check orchestrator for nwafu-db-practicum."
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_init = sub.add_parser("init", help="Initialize a clean external student practicum workspace.")
    p_init.add_argument("--title", required=True, help="Practicum project title (课题名).")
    p_init.add_argument("--out", required=True, help="Target workspace directory (outside the skill repo).")
    p_init.add_argument("--with-sample", action="store_true", help="Copy unified 玩具进销存管理系统 sample so build & check --profile release pass immediately.")
    p_init.add_argument("--force", action="store_true", help="Allow initializing into an existing non-empty directory.")
    p_init.add_argument("--service", default="orcl", help="Oracle service name placeholder (default: orcl).")
    p_init.add_argument("--dmp-file", default="practicum_backup.dmp", help="Oracle exp/imp .dmp filename placeholder.")
    p_init.add_argument("--expected-minutes", type=float, default=5.0, help="Target defense talk length in minutes (default: 5).")
    p_init.add_argument("--json", action="store_true", help="Emit machine-readable JSON output.")
    p_init.set_defaults(func=cmd_init)

    p_build = sub.add_parser("build", help="Detect authored specs and build all ready deliverables transactionally.")
    p_build.add_argument("--dir", required=True, help="Path to the student practicum workspace.")
    p_build.add_argument(
        "--encoding",
        choices=("utf8", "utf8-bom", "gbk", "both"),
        default="both",
        help="Oracle SQL bundle encoding (default: both).",
    )
    p_build.add_argument(
        "--only",
        choices=("diagrams", "tables", "sql", "ppt", "typst", "deliverables", "all"),
        default="all",
        help="Build only a single stage or all ready stages (default: all).",
    )
    p_build.add_argument("--strict", action="store_true", help="Forward --strict to Edraw and Oracle packaging checks.")
    p_build.add_argument("--force", action="store_true", help="Forward --force to Oracle SQL packager.")
    p_build.add_argument("--json", action="store_true", help="Emit machine-readable JSON output.")
    p_build.set_defaults(func=cmd_build)

    p_check = sub.add_parser("check", help="Run all applicable QA, Oracle SQL, PPTX, freshness & release audits.")
    p_check.add_argument("--dir", required=True, help="Path to the student practicum workspace.")
    p_check.add_argument(
        "--profile",
        choices=("draft", "release"),
        default="draft",
        help="Audit profile: 'draft' (default, allows partial workspaces) or 'release' (requires full 3-layer DFD, all deliverables, fresh build, no UNKNOWN NF).",
    )
    p_check.add_argument("--strict", action="store_true", help="Treat warnings / medium findings / STALE as failures.")
    p_check.add_argument("--json", action="store_true", help="Emit machine-readable JSON output.")
    p_check.set_defaults(func=cmd_check)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
