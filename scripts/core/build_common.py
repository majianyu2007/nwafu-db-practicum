"""Shared constants, manifest loaders, and filesystem helpers for build modules."""

from __future__ import annotations

import datetime
import importlib.util
import json
import re
import shutil
import sys
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

from .course_config import CourseConfig, load_course_config
from .io_utils import read_text_utf8, run_utf8_subprocess, write_text_utf8
from .lifecycle import (
    assess_write,
    collect_manifest_entries,
    collect_stage_manifest_entries,
    is_bundle_spec as _is_bundle_spec_core,
    is_inside_deliverables,
    safe_remove_generated_for_stage,
)
from .manifest import (
    ManifestLoadResult,
    load_manifest_strict,
    load_stage_manifest_strict,
    sha256_file,
    stage_manifest_path,
)
from .status import Status, TransactionState
from .workspace import (
    MANAGED_MARKER,
    WorkspaceSecurityError,
    ensure_within_workspace,
    normalize_rel_path,
    write_managed_marker,
)

SKILL_ROOT = Path(__file__).resolve().parent.parent.parent
MANIFEST_NAME = "practicum.json"
BUILD_MANIFEST_NAME = "build_manifest.json"
BUILD_STATE_NAME = ".practicum-build-state.json"
SQL_MANIFEST_NAME = "sql_manifest.json"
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

DEFAULT_PATHS: dict[str, str] = {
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

SOURCE_PATH_KEYS: tuple[str, ...] = (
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

EMPTY_DD: dict[str, list[Any]] = {
    "data_items": [],
    "data_structures": [],
    "data_flows": [],
    "processes": [],
    "data_stores": [],
}

EMPTY_RELATIONS: dict[str, list[Any]] = {"relations": []}

SCAFFOLD_READMES: tuple[tuple[str, str], ...] = (
    (
        "specs/tfd/README.md",
        """# TFD 业务流程图规格目录 (`specs/tfd/`)

在此放置符合 `scripts/edraw/generate_edraw.py --mode tfd` 规范的 `*.json` 文件。
运行 `build` 后，当存在多份 TFD 规格时会自动在 `diagrams/tfd/` 下合成单个多页签 `tfd_all_tabs.edx` 及各页 `.svg` 预览；单份规格输出同名 `.edx` 与 `.svg`。
""",
    ),
    (
        "specs/dfd/README.md",
        """# DFD 数据流程图规格目录 (`specs/dfd/`)

在此放置 0层（顶层）、1层与 2层 DFD 的 `*.json` 文件（如 `dfd_l0.json`、`dfd_l1.json`、`dfd_l2_p1.json`）。
请统一 `page_name` 与 `title` 的层级编号口径（推荐统一使用 `0层 DFD`、`1层 DFD`、`2层 DFD-P<n>`，勿一处写“第一/二/三层”另一处写“0/1/2层”）；L2 子图引用外层存储时请显式填写 `"inside_boundary": false`。
运行 `build` 后，多份单页规格会按 `0层 → 1层 → 2层` 自动在 `diagrams/dfd/` 下合成单个多页签 `dfd_all_tabs.edx`（明文 XML，非 zip）及各页 `.svg` 预览（自动忽略目录内 `*_bundle.json` 包装文件）；运行 `check` 会自动核验层次平衡与红线。
""",
    ),
    (
        "specs/er/README.md",
        """# E-R 图规格目录 (`specs/er/`)

在此放置全局与局部 Chen 氏 E-R 图的 `*.json` 文件（建议全局图命名为 `er_global.json`）。
运行 `build` 后，会在 `diagrams/er/` 下生成 `.edx` 与 `.svg`；运行 `check` 会优先取 `er_global.json` 与 `specs/relations.json` 对照核验。
""",
    ),
    (
        "sql/src/README.md",
        """# Oracle 19c 源 SQL 目录 (`sql/src/`)

在此编写分步 SQL 源文件，推荐命名：
- `01_schema.sql`：建表与完整性约束
- `02_data.sql`：10–20 条真实业务数据（末尾显式 `COMMIT;`）
- `03_objects.sql`：索引、视图、存储过程、函数、触发器（每个 PL/SQL 块末尾独立行 `/`）
- `04_verify.sql`：核验查询与测试匿名块

运行 `build --encoding both` 后，会在 `sql/dist/UTF8/` 与 `sql/dist/GBK/` 生成分编码镜像包及 `sql_manifest.json`。
""",
    ),
    (
        "ppt/README.md",
        """# 答辩演示文稿目录 (`ppt/`)

- `deck.json`：可选的答辩文稿 JSON 规格（运行 `build` 后生成可编辑 `defense.pptx`）
- `defense.pptx`：由 `build_pptx.py` 自动生成并经质量审计的 16:9 演示文稿
- `slides.typ`：可选的 Typst 16:9 幻灯片源码（仅在使用 Typst 幻灯片时放置）
""",
    ),
)

_NATURAL_NUM_RE = re.compile(r"(\d+)")
_JSON_SCHEMA_MOD_CACHE: Any = None


def _load_json_schema_module() -> Any:
    global _JSON_SCHEMA_MOD_CACHE
    if _JSON_SCHEMA_MOD_CACHE is not None:
        return _JSON_SCHEMA_MOD_CACHE
    mod_path = SKILL_ROOT / "scripts" / "qa" / "json_schema.py"
    spec = importlib.util.spec_from_file_location("_nwafu_qa_json_schema_builders", mod_path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Unable to load json_schema module: {mod_path}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    _JSON_SCHEMA_MOD_CACHE = mod
    return mod


def load_json_strict_file(path: Path) -> Any:
    """Strictly load a JSON file using ``scripts/qa/json_schema.py``."""
    return _load_json_schema_module().load_json_strict(path)


def course_defaults(config: CourseConfig | None = None) -> tuple[float, int, str]:
    """Return ``(defense_minutes, dfd_levels, service_name)`` from ``config/course.yaml``."""
    cfg = config if config is not None else load_course_config()
    db_raw = cfg.raw.get("database") if isinstance(cfg.raw, dict) else None
    service_name = "orcl"
    if isinstance(db_raw, dict) and str(db_raw.get("service_name") or "").strip():
        service_name = str(db_raw["service_name"]).strip()
    return float(cfg.defense_minutes), int(cfg.dfd_levels), service_name


def utc_now() -> str:
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def is_inside(path: Path, parent: Path) -> bool:
    try:
        path.resolve().relative_to(parent.resolve())
        return True
    except ValueError:
        return False


def paths_overlap(a: Path, b: Path) -> bool:
    ra = a.resolve()
    rb = b.resolve()
    return ra == rb or is_inside(ra, rb) or is_inside(rb, ra)


def write_json(path: Path, data: Any) -> Path:
    return write_text_utf8(path, json.dumps(data, ensure_ascii=False, indent=2) + "\n", atomic=True)


def run_cmd(cmd: list[str], cwd: Path | None = None) -> Any:
    return run_utf8_subprocess(cmd, cwd=cwd, check=False)


def trim_output(text: str, max_lines: int = 20) -> str:
    lines = [line.rstrip() for line in text.strip().splitlines() if line.strip()]
    if len(lines) <= max_lines:
        return "\n".join(lines)
    head = lines[:max_lines]
    head.append(f"... ({len(lines) - max_lines} more line(s))")
    return "\n".join(head)


def stage_result(
    stage: str,
    status: str | Status,
    summary: str,
    *,
    details: dict[str, Any] | None = None,
    output: str = "",
) -> dict[str, Any]:
    st_val = status.value if isinstance(status, Status) else str(status)
    item: dict[str, Any] = {
        "stage": stage,
        "status": st_val,
        "summary": summary,
    }
    if details:
        item["details"] = details
    if output:
        item["output"] = output
    return item


def find_typst_bin() -> str | None:
    return shutil.which("typst")


def _prune_empty_subdirs(directory: Path, *, stop_at: Path) -> None:
    """Remove completely empty subdirectories inside ``directory`` without deleting ``directory`` itself."""
    if not directory.is_dir():
        return
    resolved_stop = stop_at.resolve()
    for sub in sorted((p for p in directory.rglob("*") if p.is_dir()), key=lambda p: len(p.parts), reverse=True):
        if sub.resolve() == resolved_stop:
            continue
        try:
            if not any(sub.iterdir()):
                sub.rmdir()
        except OSError:
            pass


def _finalize_managed_marker_for_cleanup(dir_path: Path, *, role: str, build_id: str = "") -> None:
    """Prune empty subdirs and update ``.practicum-managed`` with ``managed_files`` and ``managed_hashes``."""
    if not dir_path.is_dir() or dir_path.is_symlink():
        return
    _prune_empty_subdirs(dir_path, stop_at=dir_path)
    rels: list[str] = []
    hashes: dict[str, str] = {}
    for p in sorted(dir_path.rglob("*")):
        if p.name == MANAGED_MARKER:
            continue
        if p.is_symlink():
            rels.append(normalize_rel_path(p.relative_to(dir_path).as_posix()))
        elif p.is_file():
            rel = normalize_rel_path(p.relative_to(dir_path).as_posix())
            rels.append(rel)
            try:
                hashes[rel] = sha256_file(p)
            except OSError:
                pass
    meta: dict[str, Any] = {"role": role}
    if build_id:
        meta["build_id"] = build_id
    write_managed_marker(dir_path, meta, files=sorted(rels), managed_hashes=hashes)


def _freeze_produced_hashes(ws_root: Path, rel_paths: Iterable[str]) -> dict[str, str]:
    """Immediately compute and freeze SHA-256 digests of produced outputs right after writing."""
    frozen: dict[str, str] = {}
    for rel_str in rel_paths:
        rel = normalize_rel_path(rel_str)
        if not rel or rel in frozen:
            continue
        fp = ws_root / rel
        if fp.is_file() and not fp.is_symlink():
            frozen[rel] = sha256_file(fp)
    return frozen


def make_pending_stage_entry(
    ws_root: Path,
    rel: str,
    *,
    stage: str,
    producer: str,
    inputs: Iterable[str],
    sha256: str,
    size: int,
    build_id: str,
    origin: str = "generated",
    encoding: str = "utf-8",
) -> dict[str, Any]:
    """Build a stage manifest artifact entry prior to ``os.replace`` for ``pending_stages``."""
    norm_inputs = [normalize_rel_path(i) for i in inputs if str(i).strip()]
    input_hashes: dict[str, str] = {}
    for inp_rel in norm_inputs:
        inp_fp = ws_root / inp_rel
        if inp_fp.is_file() and not inp_fp.is_symlink():
            try:
                input_hashes[inp_rel] = sha256_file(inp_fp)
            except OSError:
                pass
    entry: dict[str, Any] = {
        "path": normalize_rel_path(rel),
        "sha256": sha256.strip().lower(),
        "size": int(size),
        "origin": origin,
        "stage": stage,
        "encoding": encoding,
        "producer": producer,
        "inputs": norm_inputs,
        "build_id": build_id,
    }
    if input_hashes:
        entry["input_hashes"] = input_hashes
    return entry


def validate_and_resolve_paths(ws_dir: Path, raw_paths: dict[str, str]) -> dict[str, str]:
    """Validate that configured paths stay inside ws_dir and deliverables do not overlap sources."""
    ws_root = ws_dir.resolve()
    resolved: dict[str, Path] = {}

    for key, val in raw_paths.items():
        if not isinstance(val, str) or not val.strip():
            raise ValueError(f"Invalid empty path for '{key}' in {MANIFEST_NAME}")
        raw_p = Path(val.strip()).expanduser()
        try:
            cand = ensure_within_workspace(raw_p, ws_root, allow_root=True)
        except WorkspaceSecurityError as exc:
            raise ValueError(f"Path escape rejected for '{key}' = '{val}': {exc}") from exc
        resolved[key] = cand

    deliv = resolved["deliverables_dir"]
    if deliv == ws_root:
        raise ValueError("Configured 'deliverables_dir' must not equal the workspace root directory.")

    for key in SOURCE_PATH_KEYS:
        if key in resolved and paths_overlap(deliv, resolved[key]):
            raise ValueError(
                f"Configured 'deliverables_dir' ('{raw_paths['deliverables_dir']}') overlaps source path "
                f"'{key}' ('{raw_paths[key]}'). Choose an isolated deliverables directory."
            )
    for key in ("diagrams_dir", "sql_dist_dir", "tables_dir"):
        if key in resolved and paths_overlap(deliv, resolved[key]):
            raise ValueError(
                f"Configured 'deliverables_dir' ('{raw_paths['deliverables_dir']}') overlaps build output "
                f"'{key}' ('{raw_paths[key]}'). Choose an isolated deliverables directory."
            )
    return raw_paths


def load_practicum_manifest_strict(
    ws_dir: Path,
    *,
    config: CourseConfig | None = None,
) -> tuple[dict[str, Any], Any]:
    """Load ``practicum.json`` strictly using course config defaults."""
    def_minutes, _, def_service = course_defaults(config)
    manifest_path = ws_dir / MANIFEST_NAME
    res = load_json_strict_file(manifest_path)
    if res.status in ("EMPTY", "INVALID"):
        raise ValueError(res.format_error())
    if res.status == "MISSING":
        defaults: dict[str, Any] = {
            "schema_version": MANIFEST_VERSION,
            "title": ws_dir.name,
            "paths": dict(DEFAULT_PATHS),
            "oracle": {"service": def_service, "dmp_file": "practicum_backup.dmp", "encoding": ""},
            "ppt": {"expected_minutes": def_minutes, "origin": "generated"},
            "report": {"origin": "generated"},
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
    validate_and_resolve_paths(ws_dir, paths)
    data["paths"] = paths

    oracle = data.get("oracle") if isinstance(data.get("oracle"), dict) else {}
    oracle_origin = str(oracle.get("origin") or "generated").strip().lower()
    if oracle_origin not in ("generated", "imported"):
        raise ValueError(f"Invalid {MANIFEST_NAME}: 'oracle.origin' must be 'generated' or 'imported'")
    data["oracle"] = {
        "service": str(oracle.get("service") or def_service),
        "dmp_file": str(oracle.get("dmp_file") or "practicum_backup.dmp"),
        "encoding": str(oracle.get("encoding") or ""),
        "origin": oracle_origin,
    }

    ppt = data.get("ppt") if isinstance(data.get("ppt"), dict) else {}
    exp_min = ppt.get("expected_minutes", def_minutes)
    try:
        exp_min_f = float(exp_min)
    except (TypeError, ValueError):
        exp_min_f = def_minutes
    ppt_origin = str(ppt.get("origin") or "generated").strip().lower()
    if ppt_origin not in ("generated", "imported"):
        raise ValueError(f"Invalid {MANIFEST_NAME}: 'ppt.origin' must be 'generated' or 'imported'")
    data["ppt"] = {"expected_minutes": exp_min_f, "origin": ppt_origin}

    report = data.get("report") if isinstance(data.get("report"), dict) else {}
    report_origin = str(report.get("origin") or "generated").strip().lower()
    if report_origin not in ("generated", "imported"):
        raise ValueError(f"Invalid {MANIFEST_NAME}: 'report.origin' must be 'generated' or 'imported'")
    data["report"] = {"origin": report_origin}

    anon_raw = data.get("anonymous_submission", False)
    if not isinstance(anon_raw, bool):
        raise ValueError(f"Invalid {MANIFEST_NAME}: 'anonymous_submission' must be a boolean")
    data["anonymous_submission"] = anon_raw

    raw_sub = data.get("submission")
    if raw_sub is not None:
        if not isinstance(raw_sub, dict):
            raise ValueError(f"Invalid {MANIFEST_NAME}: 'submission' must be a JSON object")
        allowed_sub_keys = {"mode", "student_name", "student_id", "class_name", "instructor"}
        extra_sub_keys = sorted(set(raw_sub.keys()) - allowed_sub_keys)
        if extra_sub_keys:
            raise ValueError(
                f"Invalid {MANIFEST_NAME}: unexpected 'submission' field(s): {', '.join(extra_sub_keys)}"
            )
        sub_mode = raw_sub.get("mode")
        if sub_mode is not None:
            if not isinstance(sub_mode, str) or sub_mode not in ("sample", "identified", "anonymous"):
                raise ValueError(
                    f"Invalid {MANIFEST_NAME}: 'submission.mode' must be 'sample', 'identified', or 'anonymous'"
                )
        norm_sub: dict[str, Any] = {}
        if sub_mode is not None:
            norm_sub["mode"] = sub_mode
        for field_key in ("student_name", "student_id", "class_name", "instructor"):
            val = raw_sub.get(field_key)
            if val is not None and not isinstance(val, str):
                raise ValueError(f"Invalid {MANIFEST_NAME}: 'submission.{field_key}' must be a string or null")
            norm_sub[field_key] = val
        data["submission"] = norm_sub
    return data, res


def inspect_dd_file(dd_path: Path) -> tuple[str, Any]:
    res = load_json_strict_file(dd_path)
    if res.status != "READY":
        return res.status, res
    if not isinstance(res.data, dict):
        cls = _load_json_schema_module().JsonLoadResult
        return "INVALID", cls("INVALID", dd_path, error="Top-level DD JSON must be an object")
    keys = ("data_items", "data_structures", "data_flows", "processes", "data_stores")
    has_data = any(isinstance(res.data.get(k), list) and len(res.data[k]) > 0 for k in keys)
    return ("READY" if has_data else "EMPTY_CONTENT"), res


def inspect_relations_file(rel_path: Path) -> tuple[str, Any]:
    res = load_json_strict_file(rel_path)
    if res.status != "READY":
        return res.status, res
    if not isinstance(res.data, dict):
        cls = _load_json_schema_module().JsonLoadResult
        return "INVALID", cls("INVALID", rel_path, error="Top-level relations JSON must be an object")
    rels = res.data.get("relations")
    has_data = isinstance(rels, list) and len(rels) > 0
    return ("READY" if has_data else "EMPTY_CONTENT"), res


def inspect_deck_file(deck_path: Path) -> tuple[str, Any]:
    res = load_json_strict_file(deck_path)
    if res.status != "READY":
        return res.status, res
    if not isinstance(res.data, dict):
        cls = _load_json_schema_module().JsonLoadResult
        return "INVALID", cls("INVALID", deck_path, error="Top-level deck JSON must be an object")
    slides = res.data.get("slides")
    has_data = isinstance(slides, list) and len(slides) > 0
    return ("READY" if has_data else "EMPTY_CONTENT"), res


def inspect_facts_file(facts_path: Path) -> tuple[str, Any]:
    res = load_json_strict_file(facts_path)
    if res.status != "READY":
        return res.status, res
    if not isinstance(res.data, dict):
        cls = _load_json_schema_module().JsonLoadResult
        return "INVALID", cls("INVALID", facts_path, error="Top-level project_facts JSON must be an object")
    return "READY", res


def list_json_files(directory: Path) -> list[Path]:
    if not directory.is_dir():
        return []
    return sorted(p for p in directory.iterdir() if p.is_file() and p.suffix.lower() == ".json")


def list_top_typ_files(directory: Path) -> list[Path]:
    if not directory.is_dir():
        return []
    return sorted(
        p
        for p in directory.iterdir()
        if p.is_file() and p.suffix.lower() == ".typ" and not p.name.startswith("_")
    )


def list_recursive_typ_files(
    directory: Path,
    *,
    exclude_dirs: Iterable[Path] = (),
) -> list[Path]:
    """Return all ``*.typ`` files recursively under ``directory``, skipping ``exclude_dirs``."""
    if not directory.is_dir():
        return []
    excluded = [d.resolve() for d in exclude_dirs]
    found: list[Path] = []
    for p in sorted(directory.rglob("*.typ")):
        if not p.is_file():
            continue
        rp = p.resolve()
        if any(is_inside(rp, ex) for ex in excluded):
            continue
        found.append(p)
    return found


def _check_write_conflicts(
    ws_root: Path,
    rel_targets: Iterable[str | Path],
    prev_manifest: ManifestLoadResult,
    *,
    stage_manifest: ManifestLoadResult | None = None,
) -> list[str]:
    """Return conflict messages for any target path rejected by ``assess_write`` (P0-01)."""
    conflicts: list[str] = []
    seen: set[str] = set()
    for target in rel_targets:
        rel = normalize_rel_path(target)
        if not rel or rel in seen:
            continue
        seen.add(rel)
        dec = assess_write(ws_root, rel, prev_manifest, stage_manifest=stage_manifest)
        if not dec.allowed:
            conflicts.append(dec.message)
    return conflicts


def snapshot_files(directory: Path, *, recursive: bool = False) -> dict[Path, tuple[int, int]]:
    if not directory.is_dir():
        return {}
    it = directory.rglob("*") if recursive else directory.iterdir()
    snap: dict[Path, tuple[int, int]] = {}
    for p in it:
        if p.is_file() and p.name != MANAGED_MARKER:
            st = p.stat()
            snap[p.resolve()] = (st.st_mtime_ns, st.st_size)
    return snap


def diff_emitted(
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


def natural_key(text: str) -> list[int | str]:
    return [int(part) if part.isdigit() else part.lower() for part in _NATURAL_NUM_RE.split(text)]


def is_bundle_spec(path: Path, data: Any | None = None) -> bool:
    return _is_bundle_spec_core(path, data)


def record_build_state(
    ws_root: Path,
    *,
    ok: bool,
    build_id: str,
    only: str,
    failed_stages: list[str] | None = None,
    error: str = "",
) -> Path:
    payload: dict[str, Any] = {
        "schema_version": 1,
        "ok": bool(ok),
        "build_id": build_id,
        "only": only,
        "updated_at": utc_now(),
        "failed_stages": list(failed_stages or []),
    }
    if error:
        payload["error"] = error
    return write_json(ws_root / BUILD_STATE_NAME, payload)


def load_build_state(ws_root: Path) -> dict[str, Any] | None:
    path = ws_root / BUILD_STATE_NAME
    if not path.is_file():
        return None
    try:
        data = json.loads(read_text_utf8(path, errors="strict"))
        return data if isinstance(data, dict) else None
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return {"ok": False, "error": f"Corrupt {BUILD_STATE_NAME}"}


def _load_prev_manifest_strict(ws_root: Path) -> ManifestLoadResult:
    """Strictly load previous ``build_manifest.json`` (MISSING/CORRUPT blocks auto-deletion)."""
    return load_manifest_strict(ws_root / BUILD_MANIFEST_NAME)


def _load_prev_stage_manifest_strict(ws_root: Path) -> ManifestLoadResult:
    """Strictly load previous ``.practicum-stage-manifest.json`` (CORRUPT blocks overwrite)."""
    return load_stage_manifest_strict(stage_manifest_path(ws_root))


def _stage_manifest_for_cleanup(
    ws_root: Path,
    paths: dict[str, str],
    prev_res: ManifestLoadResult,
    sm_res: ManifestLoadResult | None,
) -> ManifestLoadResult | None:
    """Allow stage-manifest cleanup ONLY when release manifest isn't corrupt/lost after delivery (T44)."""
    if sm_res is None:
        return None
    if prev_res.status is Status.CORRUPT:
        return None
    if prev_res.status is Status.MISSING:
        deliv_root = ws_root / paths["deliverables_dir"]
        if deliv_root.exists():
            return None
    return sm_res


def _cleanup_orphans_for_stage(
    ws_root: Path,
    paths: dict[str, str],
    *,
    stage_name: str,
    allowed_roots: list[str],
    candidate_filter: Any = None,
    primary_inputs_fn: Any = None,
    stage_manifest: ManifestLoadResult | None = None,
) -> tuple[list[str], list[str], list[str]]:
    """Safely remove orphaned generated artifacts for a stage via ``lifecycle.py`` (P0-01 + P0-02)."""
    prev_res = _load_prev_manifest_strict(ws_root)
    sm_raw = stage_manifest if stage_manifest is not None else _load_prev_stage_manifest_strict(ws_root)
    sm_res = _stage_manifest_for_cleanup(ws_root, paths, prev_res, sm_raw)
    entries: dict[str, dict[str, Any]] = {}
    if sm_res is not None and sm_res.status is Status.PASS and sm_res.data is not None:
        entries.update(collect_stage_manifest_entries(sm_res.data))
    if prev_res.status is Status.PASS and prev_res.data is not None:
        entries.update(collect_manifest_entries(prev_res.data))
    if not entries:
        return [], [], []
    cleaned: list[str] = []
    conflicts: list[str] = []
    untracked: list[str] = []
    deliv_dir = paths["deliverables_dir"]

    for rel, entry in sorted(entries.items()):
        if is_inside_deliverables(rel, deliv_dir):
            continue
        if str(entry.get("stage") or "") != stage_name:
            continue
        if candidate_filter is not None and not candidate_filter(rel, entry):
            continue
        p_inputs = primary_inputs_fn(rel, entry) if primary_inputs_fn is not None else None
        decision = safe_remove_generated_for_stage(
            ws_root,
            rel,
            prev_res,
            deliverables_dir=deliv_dir,
            allowed_roots=allowed_roots,
            primary_inputs=p_inputs,
            stage_manifest=sm_res,
        )
        if decision.allowed:
            cleaned.append(rel)
        elif decision.code == "USER_MODIFIED":
            conflicts.append(decision.reason)
        elif decision.code in ("UNREGISTERED", "MANIFEST_MISSING", "MANIFEST_INVALID"):
            untracked.append(decision.reason)
    return sorted(dict.fromkeys(cleaned)), conflicts, untracked


class OutputChangedDuringBuildError(RuntimeError):
    """Raised when a frozen build output changes before staging, swap, or manifest commit (P0-03)."""

    def __init__(
        self,
        message: str,
        *,
        modified: list[str] | None = None,
        removed: list[str] | None = None,
    ) -> None:
        super().__init__(message)
        self.modified = list(modified or [])
        self.removed = list(removed or [])
        self.changed = self.modified + self.removed


def collect_frozen_hashes(stages: Iterable[Mapping[str, Any]] | None) -> dict[str, str]:
    """Merge frozen ``produced_hashes`` maps recorded by producer stages."""
    merged: dict[str, str] = {}
    if not stages:
        return merged
    for st in stages:
        if not isinstance(st, Mapping):
            continue
        details = st.get("details")
        if not isinstance(details, Mapping):
            continue
        ph = details.get("produced_hashes")
        if isinstance(ph, Mapping):
            for k, v in ph.items():
                norm = normalize_rel_path(str(k))
                if norm and isinstance(v, str) and v.strip():
                    merged[norm] = v.strip().lower()
    return merged


def detect_output_conflict_stage(
    ws_root: Path,
    frozen_hashes: Mapping[str, str] | None,
    *,
    phase: str = "commit",
    path_overrides: Mapping[str, Path] | None = None,
) -> dict[str, Any] | None:
    """Return a ``Status.CONFLICT`` stage if any frozen build output changed or vanished (P0-03)."""
    if not frozen_hashes:
        return None
    root = ws_root.resolve()
    modified: list[str] = []
    removed: list[str] = []
    for rel_raw, exp_sha in sorted(frozen_hashes.items()):
        rel = normalize_rel_path(rel_raw)
        if not rel or not isinstance(exp_sha, str) or not exp_sha.strip():
            continue
        fp = path_overrides.get(rel) if path_overrides and rel in path_overrides else (root / rel)
        if not fp.is_file() or fp.is_symlink():
            removed.append(rel)
            continue
        try:
            actual_sha = sha256_file(fp)
        except OSError:
            removed.append(rel)
            continue
        if actual_sha.lower() != exp_sha.strip().lower():
            modified.append(rel)
    if not modified and not removed:
        return None
    changed_all = modified + removed
    lines: list[str] = []
    if modified:
        lines.append(f"Modified during {phase}: {', '.join(modified)}")
    if removed:
        lines.append(f"Removed during {phase}: {', '.join(removed)}")
    return stage_result(
        "deliverables",
        Status.CONFLICT,
        f"OUTPUT_CHANGED_DURING_BUILD: aborted {phase} because {len(changed_all)} produced output(s) changed during build",
        details={
            "reason": "OUTPUT_CHANGED_DURING_BUILD",
            "phase": phase,
            "modified": modified,
            "removed": removed,
            "changed": changed_all,
            "preserved_previous": True,
            "transaction_state": TransactionState.ABORTED.value,
        },
        output="\n".join(lines),
    )


def pick_er_file(er_dir: Path, *, ws_root: Path | None = None) -> Path | None:
    from .lifecycle import discover_global_er_spec

    files = list_json_files(er_dir)
    if not files:
        return None
    root = ws_root.resolve() if ws_root is not None else er_dir.resolve().parent
    return discover_global_er_spec(root, files).path


def pick_pptx_file(ppt_dir: Path, preferred: Path) -> Path | None:
    if preferred.is_file():
        return preferred
    if not ppt_dir.is_dir():
        return None
    found = sorted(p for p in ppt_dir.iterdir() if p.is_file() and p.suffix.lower() == ".pptx")
    return found[0] if found else None


def pick_first_edx(directory: Path, preferred_names: tuple[str, ...] = ()) -> Path | None:
    if not directory.is_dir():
        return None
    for name in preferred_names:
        cand = directory / name
        if cand.is_file():
            return cand
    found = sorted(p for p in directory.iterdir() if p.is_file() and p.suffix.lower() == ".edx")
    return found[0] if found else None


def pick_paper_pdf(report_dir: Path) -> Path | None:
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


def pick_slides_pdf(ppt_dir: Path) -> Path | None:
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
