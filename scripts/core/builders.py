"""Modular build stages, provenance tracking, and transactional deliverables commit."""

from __future__ import annotations

import datetime
import importlib.util
import json
import os
import re
import shutil
import sys
import tempfile
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .course_config import CourseConfig, load_course_config
from .integrity import check_artifact_integrity
from .io_utils import read_text_utf8, run_utf8_subprocess, write_text_utf8
from .lifecycle import (
    DECISION_BLOCK_COMMIT,
    DECISION_DELIVER_FRESH,
    DECISION_DELIVER_IMPORTED,
    DECISION_SKIP_NO_DELIVERY,
    assess_generated_removal,
    assess_replace_directory,
    assess_write,
    collect_manifest_entries,
    collect_stage_manifest_entries,
    compute_course_config_sha256,
    diff_directory_snapshots,
    discover_diagram_specs,
    discover_global_er_spec,
    extract_ppt_image_deps,
    extract_typst_deps,
    is_bundle_spec as _is_bundle_spec_core,
    is_inside_deliverables,
    resolve_delivery_artifacts,
    resolve_stage_delivery_decision,
    safe_remove_generated_for_stage,
    snapshot_directory_hashes,
)
from .manifest import (
    STAGE_MANIFEST_FILENAME,
    ManifestLoadResult,
    build_artifact_entry,
    load_manifest_strict,
    load_stage_manifest_strict,
    record_stage_artifacts,
    save_manifest_atomic,
    sha256_file,
    stage_manifest_path,
)
from .status import Status, TransactionState
from .transaction import (
    WalState,
    clear_transaction_log,
    create_transaction_record,
    transition_transaction_state,
    write_transaction_log,
)
from .workspace import (
    MANAGED_MARKER,
    WorkspaceSecurityError,
    ensure_within_workspace,
    has_managed_marker,
    make_staging_dir,
    new_build_id,
    normalize_rel_path,
    safe_rmtree,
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

在此放置顶层（0层）、1层与2层 DFD 的 `*.json` 文件（如 `dfd_l0.json`、`dfd_l1.json`、`dfd_l2_p1.json`）。
运行 `build` 后，多份单页规格会按 `第一层 → 第二层 → 第三层` 自动在 `diagrams/dfd/` 下合成单个多页签 `dfd_all_tabs.edx` 及各页 `.svg` 预览（自动忽略目录内 `*_bundle.json` 包装文件）；运行 `check` 会自动核验层次平衡与红线。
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
_DFD_BOUNDARY_RE = re.compile(r"^P(\d+)(?:\.(\d+))?$", re.IGNORECASE)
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


# ---------------------------------------------------------------------------
# General filesystem, hashing & formatting helpers
# ---------------------------------------------------------------------------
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


def safe_cleanup_staging(path: Path, ws_root: Path) -> bool:
    """Safely remove a managed staging/prev directory, preserving unmanaged files."""
    return safe_rmtree(path, ws_root, preserve_unmanaged=True)


def detect_snapshot_conflict_stage(
    before_snapshot: Mapping[str, str],
    after_snapshot: Mapping[str, str],
) -> dict[str, Any] | None:
    """Return a ``Status.CONFLICT`` deliverables stage if source hashes changed during build."""
    if before_snapshot == after_snapshot:
        return None
    modified = sorted(
        k for k, v in after_snapshot.items() if k in before_snapshot and before_snapshot[k] != v
    )
    added = sorted(k for k in after_snapshot if k not in before_snapshot)
    removed = sorted(k for k in before_snapshot if k not in after_snapshot)
    changed_all = modified + added + removed
    lines: list[str] = []
    if modified:
        lines.append(f"Modified during build: {', '.join(modified)}")
    if added:
        lines.append(f"Added during build: {', '.join(added)}")
    if removed:
        lines.append(f"Removed during build: {', '.join(removed)}")
    return stage_result(
        "deliverables",
        Status.CONFLICT,
        f"SOURCE_CHANGED_DURING_BUILD: aborted commit because {len(changed_all)} source file(s) changed during build",
        details={
            "reason": "SOURCE_CHANGED_DURING_BUILD",
            "modified": modified,
            "added": added,
            "removed": removed,
            "changed": changed_all,
            "preserved_previous": True,
        },
        output="\n".join(lines),
    )


def cleanup_commit_staging(commit_obj: Any, ws_root: Path) -> None:
    """Safely remove a staged deliverables temp dir when commit is aborted."""
    sdir = getattr(commit_obj, "staging_dir", None)
    if sdir is not None and sdir.exists():
        try:
            _finalize_managed_marker_for_cleanup(sdir, role="deliverables_staging")
            safe_rmtree(sdir, ws_root, preserve_unmanaged=True)
        except Exception:
            pass
        commit_obj.staging_dir = None
    pending_p = getattr(commit_obj, "pending_manifest_path", None)
    if pending_p is not None and Path(pending_p).exists() and not Path(pending_p).is_symlink():
        try:
            Path(pending_p).unlink(missing_ok=True)
        except OSError:
            pass
        commit_obj.pending_manifest_path = None


def _finalize_managed_marker_for_cleanup(dir_path: Path, *, role: str, build_id: str = "") -> None:
    """Prune empty subdirs and update ``.practicum-managed`` ``managed_files`` on a private temp dir."""
    if not dir_path.is_dir() or dir_path.is_symlink():
        return
    _prune_empty_subdirs(dir_path, stop_at=dir_path)
    rels = sorted(
        normalize_rel_path(p.relative_to(dir_path).as_posix())
        for p in dir_path.rglob("*")
        if p.name != MANAGED_MARKER and (p.is_file() or p.is_symlink())
    )
    meta: dict[str, Any] = {"role": role}
    if build_id:
        meta["build_id"] = build_id
    write_managed_marker(dir_path, meta, files=rels)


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


# ---------------------------------------------------------------------------
# Strict spec inspection & file listing helpers
# ---------------------------------------------------------------------------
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


def dfd_page_level(data: dict[str, Any]) -> int:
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


def detect_dfd_levels_from_specs(ws_dir: Path, paths: dict[str, str]) -> list[int]:
    dfd_specs = discover_diagram_specs(ws_dir, paths).dfd
    pages: list[dict[str, Any]] = []
    for f in dfd_specs.active_files:
        res = load_json_strict_file(f)
        if res.status != "READY" or not isinstance(res.data, dict):
            continue
        if is_bundle_spec(f, res.data):
            for pg in res.data.get("pages") or []:
                if isinstance(pg, dict):
                    pages.append(pg)
        else:
            pages.append(res.data)
    if not pages:
        return []
    return sorted({dfd_page_level(pg) for pg in pages})


def dfd_levels_complete(levels: Iterable[int], required_levels: int | None = None) -> bool:
    req = required_levels if required_levels is not None else load_course_config().dfd_levels
    lv_set = set(levels)
    if req <= 1:
        return 0 in lv_set
    if req == 2:
        return 0 in lv_set and 1 in lv_set
    return all(lv in lv_set for lv in range(req - 1)) and any(lv >= req - 1 for lv in lv_set)


def dfd_deliverable_filename(levels: list[int], required_levels: int | None = None) -> str:
    req = required_levels if required_levels is not None else load_course_config().dfd_levels
    if dfd_levels_complete(levels, required_levels=req):
        return "三层数据流程图.edx" if req == 3 else f"{req}层数据流程图.edx"
    if levels == [0]:
        return "数据流程图_仅顶层草稿.edx"
    return "数据流程图_草稿.edx"


def dfd_sort_key(path: Path, data: dict[str, Any]) -> tuple[int, int, int, list[int | str]]:
    page_name = str(data.get("page_name") or "")
    boundary = data.get("boundary")
    b_id = str(boundary.get("id") or "").strip() if isinstance(boundary, dict) else ""
    if b_id:
        if b_id.upper() == "P0":
            return (1, 0, 0, natural_key(path.stem))
        m = _DFD_BOUNDARY_RE.match(b_id)
        if m:
            return (2, int(m.group(1)), int(m.group(2) or 0), natural_key(path.stem))
    if "第一层" in page_name or "0层" in page_name:
        return (0, 0, 0, natural_key(path.stem))
    if "第二层" in page_name or "1层" in page_name:
        return (1, 0, 0, natural_key(path.stem))
    if "第三层" in page_name or "2层" in page_name:
        return (2, 999, 0, natural_key(path.stem))
    stem_low = path.stem.lower()
    if re.search(r"(^|_)l0($|_)", stem_low) or "context" in stem_low:
        return (0, 0, 0, natural_key(path.stem))
    if re.search(r"(^|_)l1($|_)", stem_low):
        return (1, 0, 0, natural_key(path.stem))
    if re.search(r"(^|_)l2($|_)", stem_low):
        return (2, 999, 0, natural_key(path.stem))
    if not boundary:
        return (0, 0, 0, natural_key(path.stem))
    return (2, 999, 0, natural_key(path.stem))


def pick_er_file(er_dir: Path, *, ws_root: Path | None = None) -> Path | None:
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


# ---------------------------------------------------------------------------
# Source hashing & asset synchronization
# ---------------------------------------------------------------------------
def collect_src_hashes(
    ws_dir: Path,
    paths: dict[str, str],
    *,
    exclude_auto_synced: bool = False,
) -> dict[str, str]:
    ws_root = ws_dir.resolve()
    files: set[Path] = set()

    pm = ws_root / MANIFEST_NAME
    if pm.is_file():
        files.add(pm)
    files.update(discover_diagram_specs(ws_root, paths).all_files())
    for key in ("dd_file", "relations_file", "facts_file", "ppt_deck_file"):
        f = ws_root / paths[key]
        if f.is_file():
            files.add(f)
    sql_src = ws_root / paths["sql_src_dir"]
    if sql_src.is_dir():
        for p in sorted(sql_src.rglob("*.sql")):
            if p.is_file():
                files.add(p)

    # Generated fragment/output directories excluded from source hashing
    tables_dir = ws_root / paths["tables_dir"]
    diagrams_dir = ws_root / paths["diagrams_dir"]
    deliv_dir = ws_root / paths["deliverables_dir"]
    excluded_typ_dirs = (tables_dir, diagrams_dir, deliv_dir)

    for key in ("report_dir", "ppt_dir"):
        for p in list_recursive_typ_files(ws_root / paths[key], exclude_dirs=excluded_typ_dirs):
            files.add(p)

    # P1-06: Indirect dependency tracking for PPT images and Typst includes/imports/images
    auto_synced_rels: set[str] = set()
    if exclude_auto_synced:
        for _src, dst in discover_asset_svg_mappings(ws_root, paths):
            auto_synced_rels.add(normalize_rel_path(dst.resolve().relative_to(ws_root).as_posix()))
        for _src, dst in discover_ppt_asset_png_mappings(ws_root, paths):
            auto_synced_rels.add(normalize_rel_path(dst.resolve().relative_to(ws_root).as_posix()))

    tables_prefix = normalize_rel_path(paths["tables_dir"]).rstrip("/") + "/"

    def _add_indirect(dep_rel: str) -> None:
        norm = normalize_rel_path(dep_rel)
        if not norm or norm.startswith(tables_prefix):
            return
        if exclude_auto_synced and norm in auto_synced_rels:
            return
        cand = ws_root / norm
        if cand.is_file():
            files.add(cand)

    deck_path = ws_root / paths["ppt_deck_file"]
    if deck_path.is_file():
        ppt_deps = extract_ppt_image_deps(ws_root, deck_path)
        for dep_rel in ppt_deps.deps:
            _add_indirect(dep_rel)

    for key in ("report_dir", "ppt_dir"):
        for top_typ in list_top_typ_files(ws_root / paths[key]):
            typ_deps = extract_typst_deps(ws_root, top_typ)
            for dep_rel in typ_deps.deps:
                _add_indirect(dep_rel)

    return {
        normalize_rel_path(p.resolve().relative_to(ws_root).as_posix()): sha256_file(p)
        for p in sorted(files)
    }


def collect_sql_src_hashes(ws_dir: Path, paths: dict[str, str]) -> dict[str, str]:
    sql_src = (ws_dir / paths["sql_src_dir"]).resolve()
    if not sql_src.is_dir():
        return {}
    return {
        p.resolve().relative_to(sql_src).as_posix(): sha256_file(p)
        for p in sorted(sql_src.rglob("*.sql"))
        if p.is_file()
    }


def detect_sql_encoding_for_file(path: Path, encoding_mode: str) -> str:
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


def discover_diagram_asset_mappings(
    ws_dir: Path,
    paths: dict[str, str],
    assets_dir: Path,
    ext: str,
) -> list[tuple[Path, Path]]:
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


def discover_asset_svg_mappings(ws_dir: Path, paths: dict[str, str]) -> list[tuple[Path, Path]]:
    ws_root = ws_dir.resolve()
    return discover_diagram_asset_mappings(ws_root, paths, (ws_root / paths["report_dir"]) / "assets", ".svg")


def discover_ppt_asset_png_mappings(ws_dir: Path, paths: dict[str, str]) -> list[tuple[Path, Path]]:
    ws_root = ws_dir.resolve()
    return discover_diagram_asset_mappings(ws_root, paths, (ws_root / paths["ppt_dir"]) / "assets", ".png")


def load_recorded_ppt_src_hashes(ws_root: Path) -> dict[str, str]:
    bm_res = load_manifest_strict(ws_root / BUILD_MANIFEST_NAME)
    if bm_res.status is not Status.PASS or not isinstance(bm_res.data, dict):
        return {}
    out: dict[str, str] = {}
    dist_files = bm_res.data.get("dist_files")
    if isinstance(dist_files, list):
        for item in dist_files:
            if isinstance(item, dict) and item.get("path") and item.get("source_svg_sha256"):
                out[str(item["path"])] = str(item["source_svg_sha256"])
    return out


def is_ppt_png_stale(
    src_svg: Path,
    dst_png: Path,
    dst_rel: str,
    recorded_src_hashes: Mapping[str, str],
) -> bool:
    if not dst_png.is_file():
        return True
    if dst_png.stat().st_mtime_ns < src_svg.stat().st_mtime_ns:
        return True
    rec_hash = recorded_src_hashes.get(dst_rel)
    if rec_hash and rec_hash != sha256_file(src_svg):
        return True
    return False


def rasterize_svg_to_png(src_svg: Path, dst_png: Path, *, dpi: int = 180) -> tuple[bool, str]:
    dst_png.parent.mkdir(parents=True, exist_ok=True)
    rsvg_bin = shutil.which("rsvg-convert")
    if rsvg_bin:
        proc = run_cmd([rsvg_bin, "-f", "png", "-d", str(dpi), "-p", str(dpi), "-o", str(dst_png), str(src_svg)])
        if proc.returncode == 0 and dst_png.is_file():
            return True, "rsvg-convert"
        return False, f"rsvg-convert failed: {trim_output(proc.stderr or proc.stdout, max_lines=4)}"

    typst_bin = find_typst_bin()
    pdftoppm_bin = shutil.which("pdftoppm")
    if typst_bin and pdftoppm_bin:
        with tempfile.TemporaryDirectory(prefix="nwafu_svg2png_") as tmp:
            tmp_dir = Path(tmp)
            tmp_svg = tmp_dir / "diagram.svg"
            tmp_typ = tmp_dir / "diagram.typ"
            tmp_pdf = tmp_dir / "diagram.pdf"
            out_prefix = tmp_dir / "diagram_out"
            shutil.copyfile(src_svg, tmp_svg)
            write_text_utf8(
                tmp_typ,
                '#set page(width: auto, height: auto, margin: 0pt, fill: white)\n#image("diagram.svg")\n',
            )
            r1 = run_cmd([typst_bin, "compile", "--root", str(tmp_dir), str(tmp_typ), str(tmp_pdf)])
            if r1.returncode != 0 or not tmp_pdf.is_file():
                return False, f"typst failed: {trim_output(r1.stderr or r1.stdout, max_lines=4)}"
            r2 = run_cmd([pdftoppm_bin, "-png", "-r", str(dpi), "-singlefile", str(tmp_pdf), str(out_prefix)])
            gen_png = Path(f"{out_prefix}.png")
            if r2.returncode != 0 or not gen_png.is_file():
                return False, f"pdftoppm failed: {trim_output(r2.stderr or r2.stdout, max_lines=4)}"
            shutil.copyfile(gen_png, dst_png)
            return True, "typst+pdftoppm"

    return False, "No SVG rasterizer found (install rsvg-convert, or typst + pdftoppm)"


def sync_ppt_assets(
    ws_dir: Path,
    paths: dict[str, str],
    *,
    prev_manifest: ManifestLoadResult | None = None,
    stage_manifest: ManifestLoadResult | None = None,
) -> tuple[list[str], list[str], list[str], dict[str, str], list[str]]:
    ws_root = ws_dir.resolve()
    prev_res = prev_manifest if prev_manifest is not None else _load_prev_manifest_strict(ws_root)
    sm_res = stage_manifest if stage_manifest is not None else _load_prev_stage_manifest_strict(ws_root)
    recorded = load_recorded_ppt_src_hashes(ws_root)
    all_mapped: list[str] = []
    updated: list[str] = []
    errors: list[str] = []
    conflicts: list[str] = []
    src_map: dict[str, str] = {}
    mappings = discover_ppt_asset_png_mappings(ws_root, paths)
    stale_targets: list[tuple[Path, Path, str]] = []
    for src_svg, dst_png in mappings:
        rel = normalize_rel_path(dst_png.resolve().relative_to(ws_root).as_posix())
        src_rel = normalize_rel_path(src_svg.resolve().relative_to(ws_root).as_posix())
        all_mapped.append(rel)
        src_map[rel] = src_rel
        if is_ppt_png_stale(src_svg, dst_png, rel, recorded):
            dec = assess_write(ws_root, rel, prev_res, stage_manifest=sm_res)
            if not dec.allowed:
                conflicts.append(dec.message)
            else:
                stale_targets.append((src_svg, dst_png, rel))
    if conflicts:
        return sorted(dict.fromkeys(all_mapped)), [], errors, src_map, conflicts
    for src_svg, dst_png, rel in stale_targets:
        ok, info = rasterize_svg_to_png(src_svg, dst_png)
        if ok:
            updated.append(rel)
        else:
            errors.append(f"{rel}: {info}")
    return sorted(dict.fromkeys(all_mapped)), sorted(dict.fromkeys(updated)), errors, src_map, conflicts


def sync_report_assets(
    ws_dir: Path,
    paths: dict[str, str],
    *,
    prev_manifest: ManifestLoadResult | None = None,
    stage_manifest: ManifestLoadResult | None = None,
) -> tuple[list[str], list[str], dict[str, str], list[str]]:
    ws_root = ws_dir.resolve()
    prev_res = prev_manifest if prev_manifest is not None else _load_prev_manifest_strict(ws_root)
    sm_res = stage_manifest if stage_manifest is not None else _load_prev_stage_manifest_strict(ws_root)
    all_mapped: list[str] = []
    updated: list[str] = []
    conflicts: list[str] = []
    src_map: dict[str, str] = {}
    stale_targets: list[tuple[Path, Path, str]] = []
    for src, dst in discover_asset_svg_mappings(ws_root, paths):
        rel = normalize_rel_path(dst.resolve().relative_to(ws_root).as_posix())
        src_rel = normalize_rel_path(src.resolve().relative_to(ws_root).as_posix())
        all_mapped.append(rel)
        src_map[rel] = src_rel
        if sha256_file(src) != sha256_file(dst):
            dec = assess_write(ws_root, rel, prev_res, stage_manifest=sm_res)
            if not dec.allowed:
                conflicts.append(dec.message)
            else:
                stale_targets.append((src, dst, rel))
    if conflicts:
        return sorted(dict.fromkeys(all_mapped)), [], src_map, conflicts
    for src, dst, rel in stale_targets:
        shutil.copy2(src, dst)
        updated.append(rel)
    return sorted(dict.fromkeys(all_mapped)), sorted(dict.fromkeys(updated)), src_map, conflicts


# ---------------------------------------------------------------------------
# Build state tracking (tracks failed builds without polluting manifest schema)
# ---------------------------------------------------------------------------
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


def _record_stage_manifest_from_result(
    ws_root: Path,
    paths: dict[str, str],
    stage_res: dict[str, Any],
    build_id: str,
    *,
    encoding_mode: str | None = None,
) -> Path | None:
    """Persist a succeeded non-deliverables stage's outputs into ``.practicum-stage-manifest.json``."""
    stage_name = str(stage_res.get("stage") or "").strip()
    if not stage_name or stage_name == "deliverables":
        return None
    if stage_res.get("status") != Status.PASS.value:
        return None
    details = stage_res.get("details") or {}
    emitted = details.get("emitted") or []
    prov_map = details.get("provenance") if isinstance(details.get("provenance"), Mapping) else {}
    produced_hashes = (
        {normalize_rel_path(str(k)): str(v).strip().lower() for k, v in details["produced_hashes"].items() if isinstance(v, str) and v.strip()}
        if isinstance(details.get("produced_hashes"), Mapping)
        else {}
    )
    deliv_dir = paths["deliverables_dir"]
    artifacts: list[dict[str, Any]] = []
    seen: set[str] = set()
    for rel_str in emitted:
        rel = normalize_rel_path(rel_str)
        if not rel or rel in seen or is_inside_deliverables(rel, deliv_dir):
            continue
        fp = ws_root / rel
        if not fp.is_file():
            continue
        if rel in produced_hashes and sha256_file(fp).lower() != produced_hashes[rel]:
            # P0-03: Never record a user-modified intermediate artifact hash as generated.
            continue
        seen.add(rel)
        prov = prov_map.get(rel) if isinstance(prov_map, Mapping) else None
        producer = str(prov.get("producer") or stage_name) if isinstance(prov, Mapping) else stage_name
        inputs = prov.get("inputs") if isinstance(prov, Mapping) else None
        origin = str(prov.get("origin") or "generated") if isinstance(prov, Mapping) else "generated"
        enc = "utf-8"
        if stage_name == "sql" or rel.lower().endswith((".sql", ".bat")):
            enc = detect_sql_encoding_for_file(Path(rel), encoding_mode or "both")
        entry = build_artifact_entry(
            ws_root,
            rel,
            stage=stage_name,
            encoding=enc,
            producer=producer,
            inputs=inputs,
            origin=origin,
        )
        if rel in produced_hashes:
            entry["sha256"] = produced_hashes[rel]
        entry["build_id"] = build_id
        artifacts.append(entry)
    if not artifacts:
        return None
    return record_stage_artifacts(ws_root, stage_name, artifacts, build_id, encoding_mode=encoding_mode)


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
    """Safely remove orphaned generated artifacts for a stage via ``lifecycle.py`` (P0-01 + P0-02).

    Returns ``(cleaned, conflicts, untracked)``.
    """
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


# ---------------------------------------------------------------------------
# Build stages
# ---------------------------------------------------------------------------
def _clean_mode_orphans(
    ws_root: Path,
    paths: dict[str, str],
    mode: str,
    mode_out: Path,
    *,
    stage_manifest: ManifestLoadResult | None = None,
) -> tuple[list[str], list[str]]:
    """Remove only P0-01 verified orphaned generated diagram outputs inside ``diagrams/<mode>/``."""
    _ = mode_out
    mode_rel = Path(paths["diagrams_dir"]).as_posix().rstrip("/") + "/" + mode

    def _deleted_diagram_inputs(_rel: str, entry: Mapping[str, Any]) -> list[str] | None:
        raw_inputs = entry.get("inputs")
        if not isinstance(raw_inputs, list) or not raw_inputs:
            return None
        norm = [normalize_rel_path(i) for i in raw_inputs if str(i).strip()]
        deleted = [inp for inp in norm if not (ws_root / inp).exists()]
        return deleted if deleted else None

    cleaned, conflicts, _ = _cleanup_orphans_for_stage(
        ws_root,
        paths,
        stage_name="diagrams",
        allowed_roots=[mode_rel],
        candidate_filter=lambda rel, _e: rel.lower().endswith((".edx", ".svg")),
        primary_inputs_fn=_deleted_diagram_inputs,
        stage_manifest=stage_manifest,
    )
    return cleaned, conflicts


def build_diagrams(
    ws_dir: Path,
    paths: dict[str, str],
    strict: bool,
    *,
    stage_manifest: ManifestLoadResult | None = None,
) -> dict[str, Any]:
    if not EDRAW_SCRIPT.is_file():
        return stage_result("diagrams", Status.SKIPPED, f"Tool missing: {EDRAW_SCRIPT.name}")

    ws_root = ws_dir.resolve()
    prev_res = _load_prev_manifest_strict(ws_root)
    sm_res = stage_manifest if stage_manifest is not None else _load_prev_stage_manifest_strict(ws_root)
    if sm_res.status is Status.CORRUPT:
        return stage_result(
            "diagrams",
            Status.CORRUPT,
            f"Corrupt {STAGE_MANIFEST_FILENAME}: {sm_res.reason}",
            output=sm_res.reason,
        )
    diag_specs = discover_diagram_specs(ws_root, paths)
    out_root = ws_root / paths["diagrams_dir"]
    diagrams_rel_root = normalize_rel_path(paths["diagrams_dir"]).rstrip("/")
    emitted: list[str] = []
    produced_hashes: dict[str, str] = {}
    provenance: dict[str, dict[str, Any]] = {}
    cleaned_all: list[str] = []
    conflicts_all: list[str] = []
    errors: list[str] = []
    per_mode: dict[str, int] = {"tfd": 0, "dfd": 0, "er": 0}
    bundled_notes: list[str] = []
    fresh_mode_edx: dict[str, list[str]] = {"tfd": [], "dfd": [], "er": []}
    dfd_levels: list[int] = []
    total_units = 0

    # P1-04: fail early without touching diagrams/ if any mode directory has invalid JSON files.
    invalid_dir_errors: list[str] = []
    for mode in ("tfd", "dfd", "er"):
        ms = diag_specs.by_mode(mode)
        for bad_file in ms.invalid_dir_files:
            total_units += 1
            res = load_json_strict_file(bad_file)
            msg = res.format_error() if res.status != "READY" else f"{bad_file.name}: non-object JSON spec"
            invalid_dir_errors.append(f"[{mode}] {msg}")
    if invalid_dir_errors:
        return stage_result(
            "diagrams",
            Status.FAIL,
            f"{len(invalid_dir_errors)}/{total_units} target(s) failed (none ok)",
            details={
                "emitted": [],
                "produced_hashes": {},
                "provenance": {},
                "counts": per_mode,
                "fresh_edx": fresh_mode_edx,
                "dfd_levels": dfd_levels,
            },
            output="\n".join(invalid_dir_errors),
        )

    # P0-01: pre-check ALL planned diagram output targets before rendering, writing, or deleting anything.
    planned_targets: list[str] = []
    for mode in ("tfd", "dfd", "er"):
        ms = diag_specs.by_mode(mode)
        mode_rel_prefix = f"{diagrams_rel_root}/{mode}"
        single_pre: list[Path] = []
        for sf in ms.dir_singles:
            res = load_json_strict_file(sf)
            if res.status == "READY" and isinstance(res.data, dict):
                single_pre.append(sf)
        if mode in ("dfd", "tfd"):
            if len(single_pre) >= 2:
                planned_targets.append(f"{mode_rel_prefix}/{mode}_all_tabs.edx")
                for sf in single_pre:
                    planned_targets.append(f"{mode_rel_prefix}/{sf.stem}.svg")
            elif len(single_pre) == 1:
                sf = single_pre[0]
                planned_targets.append(f"{mode_rel_prefix}/{sf.stem}.edx")
                planned_targets.append(f"{mode_rel_prefix}/{sf.stem}.svg")
            else:
                explicit_pre = list(ms.dir_bundles)
                if not explicit_pre and ms.external_bundle is not None:
                    bres = load_json_strict_file(ms.external_bundle)
                    if bres.status == "READY" and isinstance(bres.data, dict) and is_bundle_spec(ms.external_bundle, bres.data):
                        explicit_pre.append(ms.external_bundle)
                for bf in explicit_pre:
                    planned_targets.append(f"{mode_rel_prefix}/{bf.stem}.edx")
                    planned_targets.append(f"{mode_rel_prefix}/{bf.stem}.svg")
                    bres = load_json_strict_file(bf)
                    if bres.status == "READY" and isinstance(bres.data, dict) and isinstance(bres.data.get("pages"), list):
                        for idx in range(1, len(bres.data["pages"]) + 1):
                            planned_targets.append(f"{mode_rel_prefix}/{bf.stem}_p{idx}.svg")
        else:
            for sf in ms.active_files:
                planned_targets.append(f"{mode_rel_prefix}/{sf.stem}.edx")
                planned_targets.append(f"{mode_rel_prefix}/{sf.stem}.svg")
                bres = load_json_strict_file(sf)
                if bres.status == "READY" and isinstance(bres.data, dict) and isinstance(bres.data.get("pages"), list):
                    for idx in range(1, len(bres.data["pages"]) + 1):
                        planned_targets.append(f"{mode_rel_prefix}/{sf.stem}_p{idx}.svg")

    write_conflicts = _check_write_conflicts(ws_root, planned_targets, prev_res, stage_manifest=sm_res)
    if write_conflicts:
        return stage_result(
            "diagrams",
            Status.CONFLICT,
            f"Refused to overwrite {len(write_conflicts)} protected diagram file(s)",
            details={"conflicts": write_conflicts},
            output="\n".join(write_conflicts),
        )

    def _run_edraw(mode: str, spec_path: Path, out_edx: Path, out_svg: Path) -> Any:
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
        return run_cmd(cmd)

    def _make_prov(inputs: list[str]) -> dict[str, Any]:
        return {
            "producer": "generate_edraw.py",
            "inputs": list(inputs),
            "origin": "generated",
        }

    # P1-04 & P1-05 (T87-T89): Render ALL TFD/DFD/E-R targets inside an isolated workspace temp dir;
    # commit via os.replace ONLY when ALL targets succeed, leaving diagrams/ untouched on any failure.
    diag_stage_id = new_build_id("diag")
    stage_diag_dir = make_staging_dir(
        ws_root,
        prefix=".stage_diagrams_",
        build_id=diag_stage_id,
        ws_root=ws_root,
        meta={"role": "diagrams_staging", "build_id": diag_stage_id},
    )
    staged_outputs: list[tuple[Path, str, str, dict[str, Any]]] = []  # (stage_fp, mode, dst_rel, prov)
    active_modes: list[str] = []

    try:
        for mode in ("tfd", "dfd", "er"):
            ms = diag_specs.by_mode(mode)
            stage_mode_out = stage_diag_dir / mode
            mode_rel_prefix = f"{diagrams_rel_root}/{mode}"

            single_specs: list[tuple[Path, dict[str, Any]]] = []
            for sf in ms.dir_singles:
                res = load_json_strict_file(sf)
                if res.status == "READY" and isinstance(res.data, dict):
                    single_specs.append((sf, res.data))

            if mode in ("dfd", "tfd"):
                if len(single_specs) >= 2:
                    total_units += 1
                    active_modes.append(mode)
                    if mode == "dfd":
                        ordered = sorted(single_specs, key=lambda item: dfd_sort_key(item[0], item[1]))
                        dfd_levels = sorted({dfd_page_level(d) for _, d in ordered})
                    else:
                        ordered = sorted(single_specs, key=lambda item: natural_key(item[0].stem))

                    stage_mode_out.mkdir(parents=True, exist_ok=True)
                    stage_edx = stage_mode_out / f"{mode}_all_tabs.edx"
                    bundle_payload = {"pages": [data for _, data in ordered]}
                    spec_rels = [sf.resolve().relative_to(ws_root).as_posix() for sf, _ in ordered]
                    with tempfile.TemporaryDirectory(prefix=f"nwafu_{mode}_bundle_") as tmp:
                        tmp_dir = Path(tmp)
                        tmp_bundle = tmp_dir / f"{mode}_all_tabs.json"
                        tmp_svg_base = tmp_dir / f"{mode}_all_tabs.svg"
                        write_json(tmp_bundle, bundle_payload)
                        proc = _run_edraw(mode, tmp_bundle, stage_edx, tmp_svg_base)
                        if proc.returncode != 0:
                            err_msg = trim_output(proc.stderr or proc.stdout, max_lines=6)
                            errors.append(f"[{mode}] {stage_edx.name}: {err_msg or f'exit {proc.returncode}'}")
                        else:
                            per_mode[mode] += len(ordered)
                            bundled_notes.append(f"{mode.upper()}={len(ordered)}p->1edx")
                            rel_edx = normalize_rel_path(f"{mode_rel_prefix}/{mode}_all_tabs.edx")
                            staged_outputs.append((stage_edx, mode, rel_edx, _make_prov(spec_rels)))
                            for idx, (spec_file, _) in enumerate(ordered, start=1):
                                gen_svg = tmp_dir / f"{mode}_all_tabs_p{idx}.svg"
                                if gen_svg.is_file():
                                    stage_svg = stage_mode_out / f"{spec_file.stem}.svg"
                                    shutil.copyfile(gen_svg, stage_svg)
                                    rel_svg = normalize_rel_path(f"{mode_rel_prefix}/{spec_file.stem}.svg")
                                    spec_rel = spec_file.resolve().relative_to(ws_root).as_posix()
                                    staged_outputs.append((stage_svg, mode, rel_svg, _make_prov([spec_rel])))
                    continue

                if len(single_specs) == 1:
                    spec_file, spec_data = single_specs[0]
                    total_units += 1
                    active_modes.append(mode)
                    if mode == "dfd":
                        dfd_levels = [dfd_page_level(spec_data)]
                    stage_mode_out.mkdir(parents=True, exist_ok=True)
                    before = snapshot_files(stage_mode_out)
                    stage_edx = stage_mode_out / f"{spec_file.stem}.edx"
                    stage_svg = stage_mode_out / f"{spec_file.stem}.svg"
                    proc = _run_edraw(mode, spec_file, stage_edx, stage_svg)
                    if proc.returncode != 0:
                        err_msg = trim_output(proc.stderr or proc.stdout, max_lines=6)
                        errors.append(f"[{mode}] {spec_file.name}: {err_msg or f'exit {proc.returncode}'}")
                    else:
                        per_mode[mode] += 1
                        after = snapshot_files(stage_mode_out)
                        spec_rel = spec_file.resolve().relative_to(ws_root).as_posix()
                        for rel_in_stage in diff_emitted(stage_mode_out, before, after):
                            dst_rel = normalize_rel_path(f"{mode_rel_prefix}/{rel_in_stage}")
                            staged_outputs.append((stage_mode_out / rel_in_stage, mode, dst_rel, _make_prov([spec_rel])))
                    continue

                explicit_bundles = list(ms.dir_bundles)
                if not explicit_bundles and ms.external_bundle is not None:
                    bres = load_json_strict_file(ms.external_bundle)
                    if bres.status != "READY" or not isinstance(bres.data, dict):
                        total_units += 1
                        errors.append(f"[{mode}] {bres.format_error() or ms.external_bundle.name + ': invalid bundle'}")
                        continue
                    if is_bundle_spec(ms.external_bundle, bres.data):
                        explicit_bundles.append(ms.external_bundle)
                    else:
                        total_units += 1
                        errors.append(f"[{mode}] {ms.external_bundle.name}: bundle JSON must contain a 'pages' list")
                        continue

                if explicit_bundles:
                    stage_mode_out.mkdir(parents=True, exist_ok=True)
                    active_modes.append(mode)

                for bundle_file in explicit_bundles:
                    total_units += 1
                    bres = load_json_strict_file(bundle_file)
                    if bres.status != "READY" or not isinstance(bres.data, dict):
                        errors.append(f"[{mode}] {bres.format_error() or bundle_file.name + ': invalid bundle'}")
                        continue
                    if mode == "dfd":
                        pages = [pg for pg in (bres.data.get("pages") or []) if isinstance(pg, dict)]
                        dfd_levels = sorted({dfd_page_level(pg) for pg in pages})
                    before = snapshot_files(stage_mode_out)
                    stage_edx = stage_mode_out / f"{bundle_file.stem}.edx"
                    stage_svg = stage_mode_out / f"{bundle_file.stem}.svg"
                    proc = _run_edraw(mode, bundle_file, stage_edx, stage_svg)
                    if proc.returncode != 0:
                        err_msg = trim_output(proc.stderr or proc.stdout, max_lines=6)
                        errors.append(f"[{mode}] {bundle_file.name}: {err_msg or f'exit {proc.returncode}'}")
                    else:
                        n_pages = len(bres.data["pages"]) if isinstance(bres.data.get("pages"), list) else 1
                        per_mode[mode] += n_pages
                        bundled_notes.append(f"{mode.upper()}={n_pages}p->1edx")
                        after = snapshot_files(stage_mode_out)
                        b_rel = bundle_file.resolve().relative_to(ws_root).as_posix()
                        for rel_in_stage in diff_emitted(stage_mode_out, before, after):
                            dst_rel = normalize_rel_path(f"{mode_rel_prefix}/{rel_in_stage}")
                            staged_outputs.append((stage_mode_out / rel_in_stage, mode, dst_rel, _make_prov([b_rel])))
                continue

            # ER mode (supports specs/er/*.json and external specs/er_bundle.json)
            er_targets = list(ms.active_files)
            if er_targets:
                stage_mode_out.mkdir(parents=True, exist_ok=True)
                active_modes.append(mode)
            for spec_file in er_targets:
                total_units += 1
                before = snapshot_files(stage_mode_out)
                stage_edx = stage_mode_out / f"{spec_file.stem}.edx"
                stage_svg = stage_mode_out / f"{spec_file.stem}.svg"
                proc = _run_edraw(mode, spec_file, stage_edx, stage_svg)
                if proc.returncode != 0:
                    err_msg = trim_output(proc.stderr or proc.stdout, max_lines=6)
                    errors.append(f"[{mode}] {spec_file.name}: {err_msg or f'exit {proc.returncode}'}")
                else:
                    per_mode[mode] += 1
                    after = snapshot_files(stage_mode_out)
                    spec_rel = spec_file.resolve().relative_to(ws_root).as_posix()
                    for rel_in_stage in diff_emitted(stage_mode_out, before, after):
                        dst_rel = normalize_rel_path(f"{mode_rel_prefix}/{rel_in_stage}")
                        staged_outputs.append((stage_mode_out / rel_in_stage, mode, dst_rel, _make_prov([spec_rel])))

        if total_units == 0:
            for mode in ("tfd", "dfd", "er"):
                mode_out = out_root / mode
                if mode_out.is_dir():
                    cl, cf = _clean_mode_orphans(ws_root, paths, mode, mode_out, stage_manifest=sm_res)
                    cleaned_all.extend(cl)
                    conflicts_all.extend(cf)
            skip_details: dict[str, Any] = {}
            if cleaned_all:
                skip_details["cleaned"] = sorted(dict.fromkeys(cleaned_all))
            if conflicts_all:
                skip_details["preserved_conflicts"] = conflicts_all
            msg = "No TFD/DFD/ER JSON specs authored yet"
            if cleaned_all:
                msg += f"; cleaned {len(cleaned_all)} obsolete generated diagram(s)"
            return stage_result(
                "diagrams",
                Status.SKIPPED,
                msg,
                details=skip_details or None,
                output="\n".join(conflicts_all),
            )

        # Atomic abort: if ANY sub-target failed, discard staging dir without touching diagrams/.
        if errors:
            return stage_result(
                "diagrams",
                Status.FAIL,
                f"{len(errors)}/{total_units} target(s) failed (atomic rollback: diagrams/ untouched)",
                details={
                    "emitted": [],
                    "produced_hashes": {},
                    "provenance": {},
                    "counts": {"tfd": 0, "dfd": 0, "er": 0},
                    "fresh_edx": {"tfd": [], "dfd": [], "er": []},
                    "dfd_levels": [],
                },
                output="\n".join(errors),
            )

        # Final write-conflict gate across EVERY actual rendered target before touching diagrams/.
        actual_target_rels = [dst_rel for _, _, dst_rel, _ in staged_outputs]
        final_conflicts = _check_write_conflicts(ws_root, actual_target_rels, prev_res, stage_manifest=sm_res)
        if final_conflicts:
            return stage_result(
                "diagrams",
                Status.CONFLICT,
                f"Refused to overwrite {len(final_conflicts)} protected diagram file(s)",
                details={"conflicts": final_conflicts},
                output="\n".join(final_conflicts),
            )

        # Commit all verified staged outputs atomically via os.replace and freeze SHA-256 hashes.
        for mode in ("tfd", "dfd", "er"):
            mode_out = out_root / mode
            if mode in active_modes:
                mode_out.mkdir(parents=True, exist_ok=True)
                cl, cf = _clean_mode_orphans(ws_root, paths, mode, mode_out, stage_manifest=sm_res)
                cleaned_all.extend(cl)
                conflicts_all.extend(cf)
                write_managed_marker(mode_out, f"diagrams-{mode}")
            elif mode_out.is_dir():
                cl, cf = _clean_mode_orphans(ws_root, paths, mode, mode_out, stage_manifest=sm_res)
                cleaned_all.extend(cl)
                conflicts_all.extend(cf)

        for stage_fp, mode, dst_rel, prov in staged_outputs:
            dst_fp = ensure_within_workspace(dst_rel, ws_root, allow_root=False)
            dst_fp.parent.mkdir(parents=True, exist_ok=True)
            frozen_sha = sha256_file(stage_fp)
            os.replace(stage_fp, dst_fp)
            emitted.append(dst_rel)
            produced_hashes[dst_rel] = frozen_sha
            provenance[dst_rel] = prov
            if dst_rel.lower().endswith(".edx"):
                fresh_mode_edx[mode].append(dst_rel)
    finally:
        try:
            _finalize_managed_marker_for_cleanup(stage_diag_dir, role="diagrams_staging", build_id=diag_stage_id)
            safe_rmtree(stage_diag_dir, ws_root, preserve_unmanaged=True)
        except Exception:
            pass

    emitted = sorted(dict.fromkeys(emitted))
    counts_desc = ", ".join(f"{m.upper()}={c}" for m, c in per_mode.items() if c > 0)
    bundle_suffix = f" [multi-tab: {', '.join(bundled_notes)}]" if bundled_notes else ""
    details = {
        "emitted": emitted,
        "produced_hashes": produced_hashes,
        "provenance": provenance,
        "counts": per_mode,
        "fresh_edx": fresh_mode_edx,
        "dfd_levels": dfd_levels,
    }
    if cleaned_all:
        details["cleaned"] = sorted(dict.fromkeys(cleaned_all))
    if conflicts_all:
        details["preserved_conflicts"] = conflicts_all
    return stage_result(
        "diagrams",
        Status.PASS,
        f"Built {sum(per_mode.values())} page(s) ({counts_desc}){bundle_suffix} -> {len(emitted)} file(s)",
        details=details,
        output="\n".join(conflicts_all),
    )


def build_tables(
    ws_dir: Path,
    paths: dict[str, str],
    *,
    stage_manifest: ManifestLoadResult | None = None,
) -> dict[str, Any]:
    if not RENDER_SCRIPT.is_file():
        return stage_result("tables", Status.SKIPPED, f"Tool missing: {RENDER_SCRIPT.name}")

    ws_root = ws_dir.resolve()
    dd_path = ws_root / paths["dd_file"]
    rel_path = ws_root / paths["relations_file"]
    dd_state, dd_res = inspect_dd_file(dd_path)
    rel_state, rel_res = inspect_relations_file(rel_path)

    invalid_msgs: list[str] = []
    if dd_state in ("EMPTY", "INVALID"):
        invalid_msgs.append(dd_res.format_error())
    if rel_state in ("EMPTY", "INVALID"):
        invalid_msgs.append(rel_res.format_error())
    if invalid_msgs:
        return stage_result("tables", Status.FAIL, "Invalid JSON in dd.json/relations.json", output="\n".join(invalid_msgs))

    has_dd = dd_state == "READY"
    has_rel = rel_state == "READY"
    prev_res = _load_prev_manifest_strict(ws_root)
    sm_res = stage_manifest if stage_manifest is not None else _load_prev_stage_manifest_strict(ws_root)
    if sm_res.status is Status.CORRUPT:
        return stage_result(
            "tables",
            Status.CORRUPT,
            f"Corrupt {STAGE_MANIFEST_FILENAME}: {sm_res.reason}",
            output=sm_res.reason,
        )

    # P0-01: pre-check ALL planned table outputs before modifying or deleting anything.
    out_dir = ws_root / paths["tables_dir"]
    tables_rel_prefix = normalize_rel_path(paths["tables_dir"]).rstrip("/")
    planned_table_targets: list[str] = []
    if has_dd:
        planned_table_targets.extend(
            [
                f"{tables_rel_prefix}/dd_tables.md",
                f"{tables_rel_prefix}/dd_tables.typ",
                f"{tables_rel_prefix}/dd_tables.xlsx",
            ]
        )
    if has_rel:
        planned_table_targets.extend(
            [
                f"{tables_rel_prefix}/schema_tables.md",
                f"{tables_rel_prefix}/schema_tables.typ",
            ]
        )
    if planned_table_targets:
        tbl_conflicts = _check_write_conflicts(ws_root, planned_table_targets, prev_res, stage_manifest=sm_res)
        if tbl_conflicts:
            return stage_result(
                "tables",
                Status.CONFLICT,
                f"Refused to overwrite {len(tbl_conflicts)} protected table file(s)",
                details={"conflicts": tbl_conflicts},
                output="\n".join(tbl_conflicts),
            )

    cleaned, conflicts, _ = _cleanup_orphans_for_stage(
        ws_root,
        paths,
        stage_name="tables",
        allowed_roots=[paths["tables_dir"]],
        stage_manifest=sm_res,
    )

    if not has_dd and not has_rel:
        details_skip: dict[str, Any] = {}
        if cleaned:
            details_skip["cleaned"] = cleaned
        if conflicts:
            details_skip["preserved_conflicts"] = conflicts
        msg = "dd.json and relations.json are empty or missing"
        if cleaned:
            msg += f"; cleaned {len(cleaned)} obsolete generated table(s)"
        return stage_result(
            "tables",
            Status.SKIPPED,
            msg,
            details=details_skip or None,
            output="\n".join(conflicts),
        )

    out_dir.mkdir(parents=True, exist_ok=True)
    before = snapshot_files(out_dir)

    fmt = "all" if has_dd else "both"
    cmd = [sys.executable, str(RENDER_SCRIPT), "--format", fmt, "--out-dir", str(out_dir)]
    dd_rel = dd_path.resolve().relative_to(ws_root).as_posix()
    rel_rel = rel_path.resolve().relative_to(ws_root).as_posix()
    er_rel: str | None = None
    if has_dd:
        cmd.extend(["--dd", str(dd_path)])
    if has_rel:
        cmd.extend(["--relations", str(rel_path)])
        er_file = pick_er_file(ws_root / paths["er_dir"], ws_root=ws_root)
        if er_file is not None:
            cmd.extend(["--er", str(er_file)])
            er_rel = er_file.resolve().relative_to(ws_root).as_posix()

    proc = run_cmd(cmd)
    if proc.returncode != 0:
        return stage_result(
            "tables",
            Status.FAIL,
            f"render_tables.py exited {proc.returncode}",
            output=trim_output(proc.stderr or proc.stdout),
        )
    after = snapshot_files(out_dir)
    emitted = diff_emitted(ws_root, before, after)
    provenance: dict[str, dict[str, Any]] = {}
    for rel_p in emitted:
        fname = Path(rel_p).name.lower()
        if fname.startswith("dd_tables."):
            p_inputs = [dd_rel] if has_dd else []
        elif fname.startswith("schema_tables."):
            p_inputs = [rel_rel] if has_rel else []
            if er_rel:
                p_inputs.append(er_rel)
        else:
            p_inputs = ([dd_rel] if has_dd else []) + ([rel_rel] if has_rel else [])
        provenance[rel_p] = {"producer": "render_tables.py", "inputs": p_inputs, "origin": "generated"}
    sources = [name for ok, name in ((has_dd, "dd.json"), (has_rel, "relations.json")) if ok]
    produced_hashes = _freeze_produced_hashes(ws_root, emitted)
    details: dict[str, Any] = {
        "format": fmt,
        "emitted": emitted,
        "produced_hashes": produced_hashes,
        "provenance": provenance,
        "has_dd": has_dd,
        "has_rel": has_rel,
    }
    if cleaned:
        details["cleaned"] = cleaned
    if conflicts:
        details["preserved_conflicts"] = conflicts
    return stage_result(
        "tables",
        Status.PASS,
        f"Rendered {' + '.join(sources)} (format={fmt}) -> {len(emitted)} fresh file(s) in {paths['tables_dir']}/",
        details=details,
        output="\n".join(conflicts),
    )


def _read_sql_manifest_paths(sql_dist_dir: Path) -> set[str] | None:
    """Return exact relative paths listed in ``sql_manifest.json``'s ``dist_files``, or None if missing/invalid."""
    sm_path = sql_dist_dir / SQL_MANIFEST_NAME
    if not sm_path.is_file():
        return None
    mres = load_json_strict_file(sm_path)
    if mres.status != "READY" or not isinstance(mres.data, dict):
        return None
    dist_files = mres.data.get("dist_files")
    out: set[str] = set()
    if isinstance(dist_files, dict):
        for key in dist_files:
            out.add(normalize_rel_path(key))
    elif isinstance(dist_files, list):
        for item in dist_files:
            if isinstance(item, dict) and item.get("path"):
                out.add(normalize_rel_path(item["path"]))
    else:
        return None
    return out


def build_sql(
    ws_dir: Path,
    paths: dict[str, str],
    oracle_cfg: dict[str, str],
    *,
    encoding: str,
    strict: bool,
    force: bool,
    stage_manifest: ManifestLoadResult | None = None,
) -> dict[str, Any]:
    if not ORACLE_PKG_SCRIPT.is_file():
        return stage_result("sql", Status.SKIPPED, f"Tool missing: {ORACLE_PKG_SCRIPT.name}")

    ws_root = ws_dir.resolve()
    sm_res = stage_manifest if stage_manifest is not None else _load_prev_stage_manifest_strict(ws_root)
    if sm_res.status is Status.CORRUPT:
        return stage_result(
            "sql",
            Status.CORRUPT,
            f"Corrupt {STAGE_MANIFEST_FILENAME}: {sm_res.reason}",
            output=sm_res.reason,
        )
    sql_src = ws_root / paths["sql_src_dir"]
    sql_dist = ws_root / paths["sql_dist_dir"]
    oracle_origin = str(oracle_cfg.get("origin") or "generated").strip().lower()
    sql_files = sorted(p for p in sql_src.rglob("*.sql") if p.is_file()) if sql_src.is_dir() else []
    if not sql_files:
        if oracle_origin == "imported":
            return stage_result(
                "sql",
                Status.SKIPPED,
                f"No .sql files in {paths['sql_src_dir']}/ (oracle.origin=imported; preserving {paths['sql_dist_dir']}/)",
                details={"origin": "imported"},
            )
        cleaned, conflicts, untracked = _cleanup_orphans_for_stage(
            ws_root,
            paths,
            stage_name="sql",
            allowed_roots=[paths["sql_dist_dir"]],
            stage_manifest=sm_res,
        )
        _prune_empty_subdirs(sql_dist, stop_at=sql_dist)
        details_skip: dict[str, Any] = {}
        if cleaned:
            details_skip["cleaned"] = cleaned
        if conflicts:
            details_skip["preserved_conflicts"] = conflicts
        if untracked:
            details_skip["preserved_untracked"] = untracked
        msg = f"No .sql files in {paths['sql_src_dir']}/"
        if cleaned:
            msg += f"; cleaned {len(cleaned)} obsolete generated SQL dist file(s)"
        if conflicts:
            msg += f"; preserved {len(conflicts)} user-modified file(s)"
        return stage_result(
            "sql",
            Status.SKIPPED,
            msg,
            details=details_skip or None,
            output="\n".join(conflicts + untracked),
        )

    # P0-01: pre-check ALL planned SQL dist outputs (and any inactive variant dirs
    # that package_sql.py would delete) before invoking package_sql.py.
    prev_res = _load_prev_manifest_strict(ws_root)
    sm_res = stage_manifest if stage_manifest is not None else _load_prev_stage_manifest_strict(ws_root)
    if sm_res.status is Status.CORRUPT:
        return stage_result(
            "sql",
            Status.CORRUPT,
            f"Corrupt {STAGE_MANIFEST_FILENAME}: {sm_res.reason}",
            output=sm_res.reason,
        )
    sql_dist_rel = normalize_rel_path(paths["sql_dist_dir"]).rstrip("/")
    active_variants = ("UTF8", "GBK") if encoding == "both" else (("GBK",) if encoding == "gbk" else ("UTF8",))
    sql_bundle_names = (
        "01_schema.sql",
        "02_data.sql",
        "03_objects.sql",
        "04_verify.sql",
        "run_all.sql",
        "run_all.bat",
        "run_windows_sqlplus.bat",
        "exp_backup.bat",
        "imp_restore.bat",
    )
    planned_sql_targets: list[str] = [f"{sql_dist_rel}/{SQL_MANIFEST_NAME}"]
    for var in active_variants:
        for fname in sql_bundle_names:
            planned_sql_targets.append(f"{sql_dist_rel}/{var}/{fname}")
    if sql_dist.is_dir():
        keep_upper = {v.upper() for v in active_variants}
        for entry in sorted(sql_dist.iterdir()):
            if entry.is_dir() and entry.name.upper() in {"UTF8", "GBK"} and entry.name.upper() not in keep_upper:
                for sub_fp in sorted(entry.rglob("*")):
                    if sub_fp.is_file() or sub_fp.is_symlink():
                        planned_sql_targets.append(
                            normalize_rel_path(sub_fp.relative_to(ws_root).as_posix())
                        )
    sql_conflicts = _check_write_conflicts(ws_root, planned_sql_targets, prev_res, stage_manifest=sm_res)
    if sql_conflicts:
        return stage_result(
            "sql",
            Status.CONFLICT,
            f"Refused to overwrite {len(sql_conflicts)} protected SQL dist file(s)",
            details={"conflicts": sql_conflicts},
            output="\n".join(sql_conflicts),
        )

    before = snapshot_files(sql_dist, recursive=True)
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

    proc = run_cmd(cmd)
    if proc.returncode != 0:
        return stage_result(
            "sql",
            Status.FAIL,
            f"package_sql.py exited {proc.returncode} (encoding={encoding})",
            output=trim_output(proc.stderr or proc.stdout),
        )
    after = snapshot_files(sql_dist, recursive=True)
    raw_emitted = diff_emitted(ws_root, before, after)
    # P1-04: restrict emitted SQL files strictly to sql_manifest.json dist_files (+ sql_manifest.json itself)
    manifest_rel_paths = _read_sql_manifest_paths(sql_dist)
    sql_dist_prefix = Path(paths["sql_dist_dir"]).as_posix().rstrip("/") + "/"
    if manifest_rel_paths is not None:
        allowed_emitted = {f"{sql_dist_prefix}{p}" for p in manifest_rel_paths}
        allowed_emitted.add(f"{sql_dist_prefix}{SQL_MANIFEST_NAME}")
        emitted = sorted(p for p in raw_emitted if p in allowed_emitted)
        # Ensure unchanged files declared in sql_manifest.json are also listed in emitted for fresh delivery
        for p in sorted(allowed_emitted):
            if (ws_root / p).is_file() and p not in emitted:
                emitted.append(p)
        emitted = sorted(dict.fromkeys(emitted))
    else:
        emitted = raw_emitted

    src_rels = [p.resolve().relative_to(ws_root).as_posix() for p in sql_files]
    provenance = {
        rel_p: {"producer": "package_sql.py", "inputs": list(src_rels), "origin": "generated"}
        for rel_p in emitted
    }
    produced_hashes = _freeze_produced_hashes(ws_root, emitted)
    return stage_result(
        "sql",
        Status.PASS,
        f"Packaged {len(sql_files)} src SQL file(s) -> {len(emitted)} fresh dist file(s) (encoding={encoding})",
        details={"encoding": encoding, "emitted": emitted, "produced_hashes": produced_hashes, "provenance": provenance},
    )


def _cleanup_stale_ppt_outputs(
    ws_root: Path,
    paths: dict[str, str],
    ppt_cfg: Mapping[str, Any],
    *,
    stage_manifest: ManifestLoadResult | None = None,
) -> tuple[list[str], list[str], list[str]]:
    """Safely remove previously tool-generated PPTX/PDF artifacts inside ``ppt/`` ONLY.

    Enforces BOTH:
    - P0-02 write-boundary: NEVER touches ``交付成品/`` (only ``paths["ppt_dir"]``).
    - P0-01 all 5 strict conditions via ``lifecycle.py`` (no ``or not prev_entries`` fallback!).

    Returns ``(cleaned, conflicts, untracked)``.
    """
    if str(ppt_cfg.get("origin") or "generated").strip().lower() == "imported":
        return [], [], []

    ppt_dir_rel = Path(paths["ppt_dir"]).as_posix().rstrip("/")
    ppt_out_rel = normalize_rel_path(paths["ppt_out_file"])
    deck_rel = normalize_rel_path(paths["ppt_deck_file"])
    deliv_dir = paths["deliverables_dir"]
    prev_res = _load_prev_manifest_strict(ws_root)
    sm_raw = stage_manifest if stage_manifest is not None else _load_prev_stage_manifest_strict(ws_root)
    sm_res = _stage_manifest_for_cleanup(ws_root, paths, prev_res, sm_raw)

    cleaned: list[str] = []
    conflicts: list[str] = []
    untracked: list[str] = []
    checked_paths: set[str] = set()

    entries: dict[str, dict[str, Any]] = {}
    if sm_res is not None and sm_res.status is Status.PASS and sm_res.data is not None:
        entries.update(collect_stage_manifest_entries(sm_res.data))
    if prev_res.status is Status.PASS and prev_res.data is not None:
        entries.update(collect_manifest_entries(prev_res.data))
    if entries:
        for rel, entry in sorted(entries.items()):
            if is_inside_deliverables(rel, deliv_dir):
                continue
            if not (rel == ppt_out_rel or rel.startswith(ppt_dir_rel + "/")):
                continue
            if not rel.lower().endswith((".pptx", ".pdf")):
                continue
            producer = str(entry.get("producer") or "")
            stage = str(entry.get("stage") or "")
            inputs = [normalize_rel_path(i) for i in (entry.get("inputs") or []) if str(i).strip()]
            is_ppt_generated = (
                producer in ("build_pptx.py", "libreoffice_from_pptx")
                or stage == "ppt"
                or rel == ppt_out_rel
                or deck_rel in inputs
            )
            if not is_ppt_generated:
                continue
            checked_paths.add(rel)
            p_inputs = [deck_rel] if deck_rel in inputs else None
            decision = safe_remove_generated_for_stage(
                ws_root,
                rel,
                prev_res,
                deliverables_dir=deliv_dir,
                allowed_roots=[ppt_dir_rel],
                primary_inputs=p_inputs,
                stage_manifest=sm_res,
            )
            if decision.allowed:
                cleaned.append(rel)
            elif decision.code == "USER_MODIFIED":
                conflicts.append(decision.reason)
            elif decision.code in ("UNREGISTERED", "NOT_GENERATED", "MISSING_INPUT_PROVENANCE"):
                untracked.append(decision.reason)

    # T33/T44: If ppt/defense.pptx exists on disk and wasn't safely removed, report preserved notice
    # (NEVER delete it without passing all 5 P0-01 conditions!).
    ppt_out_fp = ws_root / ppt_out_rel
    if ppt_out_fp.exists() and ppt_out_rel not in cleaned and ppt_out_rel not in checked_paths:
        decision = assess_generated_removal(
            ws_root, ppt_out_rel, prev_res, primary_inputs=[deck_rel], stage_manifest=sm_res
        )
        if decision.code == "USER_MODIFIED":
            conflicts.append(decision.reason)
        else:
            untracked.append(decision.reason)

    return sorted(dict.fromkeys(cleaned)), conflicts, untracked


def build_ppt(
    ws_dir: Path,
    paths: dict[str, str],
    *,
    ppt_cfg: Mapping[str, Any] | None = None,
    stage_manifest: ManifestLoadResult | None = None,
    submission_mode: str | None = None,
) -> dict[str, Any]:
    ws_root = ws_dir.resolve()
    cfg = dict(ppt_cfg or {"origin": "generated"})
    prev_res = _load_prev_manifest_strict(ws_root)
    sm_res = stage_manifest if stage_manifest is not None else _load_prev_stage_manifest_strict(ws_root)
    if sm_res.status is Status.CORRUPT:
        return stage_result(
            "ppt",
            Status.CORRUPT,
            f"Corrupt {STAGE_MANIFEST_FILENAME}: {sm_res.reason}",
            output=sm_res.reason,
        )
    mapped_pngs, updated_pngs, sync_errors, png_src_map, sync_conflicts = sync_ppt_assets(
        ws_root, paths, prev_manifest=prev_res, stage_manifest=sm_res
    )
    provenance: dict[str, dict[str, Any]] = {
        rel_png: {
            "producer": "rasterize_svg_to_png",
            "inputs": [png_src_map[rel_png]],
            "origin": "generated",
        }
        for rel_png in mapped_pngs
        if rel_png in png_src_map
    }
    if sync_conflicts:
        return stage_result(
            "ppt",
            Status.CONFLICT,
            f"Refused to overwrite {len(sync_conflicts)} protected PPT asset file(s)",
            details={"conflicts": sync_conflicts, "provenance": provenance},
            output="\n".join(sync_conflicts),
        )
    if sync_errors:
        return stage_result(
            "ppt",
            Status.FAIL,
            f"Failed to refresh {len(sync_errors)} stale PPT diagram PNG(s) from diagrams/",
            details={"emitted": mapped_pngs, "synced_assets": updated_pngs, "provenance": provenance},
            output="\n".join(sync_errors),
        )

    deck_path = ws_root / paths["ppt_deck_file"]
    deck_state, deck_res = inspect_deck_file(deck_path)
    if deck_state in ("EMPTY", "INVALID"):
        return stage_result(
            "ppt",
            Status.FAIL,
            f"Invalid slide deck at {paths['ppt_deck_file']}",
            output=deck_res.format_error(),
        )
    if deck_state != "READY":
        cleaned, conflicts, untracked = (
            _cleanup_stale_ppt_outputs(ws_root, paths, cfg, stage_manifest=sm_res)
            if deck_state == "MISSING"
            else ([], [], [])
        )
        details: dict[str, Any] = {}
        if mapped_pngs:
            details["emitted"] = mapped_pngs
            details["synced_assets"] = updated_pngs
            details["provenance"] = provenance
        if cleaned:
            details["cleaned"] = cleaned
        if conflicts:
            details["preserved_conflicts"] = conflicts
        if untracked:
            details["preserved_untracked"] = untracked
        notices = conflicts + untracked
        if updated_pngs:
            msg = f"Synced {len(updated_pngs)} PNG asset(s) to ppt/assets/ (no authored slide deck)"
            if cleaned:
                msg += f"; cleaned {len(cleaned)} stale generated PPT file(s)"
            if notices:
                msg += f"; preserved {len(notices)} user/untracked file(s)"
            return stage_result("ppt", Status.PASS, msg, details=details or None, output="\n".join(notices))
        msg = f"No authored slide deck at {paths['ppt_deck_file']}"
        if cleaned:
            msg += f"; cleaned {len(cleaned)} stale generated PPT file(s): {', '.join(cleaned)}"
        if conflicts:
            msg += f"; preserved {len(conflicts)} user-modified PPT file(s)"
        elif untracked:
            msg += f"; preserved {len(untracked)} untracked PPT file(s)"
        return stage_result("ppt", Status.SKIPPED, msg, details=details or None, output="\n".join(notices))

    if not PPT_BUILD_SCRIPT.is_file():
        return stage_result(
            "ppt",
            Status.SKIPPED,
            f"Tool missing: {PPT_BUILD_SCRIPT.name}",
            details={"emitted": mapped_pngs, "synced_assets": updated_pngs, "provenance": provenance}
            if mapped_pngs
            else None,
        )

    out_pptx = ws_root / paths["ppt_out_file"]
    ppt_out_rel = normalize_rel_path(paths["ppt_out_file"])
    # P0-01: protect existing user-modified / untracked / imported pptx before overwriting.
    ppt_conflicts = _check_write_conflicts(ws_root, [ppt_out_rel], prev_res, stage_manifest=sm_res)
    if ppt_conflicts:
        return stage_result(
            "ppt",
            Status.CONFLICT,
            f"Refused to overwrite protected PPT output '{ppt_out_rel}'",
            details={"conflicts": ppt_conflicts, "emitted": mapped_pngs, "synced_assets": updated_pngs, "provenance": provenance},
            output="\n".join(ppt_conflicts),
        )

    out_pptx.parent.mkdir(parents=True, exist_ok=True)
    before = snapshot_files(out_pptx.parent)
    cmd = [
        sys.executable,
        str(PPT_BUILD_SCRIPT),
        "--workspace",
        str(ws_root),
        "--spec",
        str(deck_path),
        "--out",
        str(out_pptx),
    ]
    if submission_mode in ("sample", "identified", "anonymous"):
        cmd.extend(["--submission-mode", submission_mode])
        if submission_mode == "anonymous":
            cmd.append("--anonymous")
    proc = run_cmd(cmd)
    if proc.returncode != 0:
        return stage_result(
            "ppt",
            Status.FAIL,
            f"build_pptx.py exited {proc.returncode}",
            details={"emitted": mapped_pngs, "synced_assets": updated_pngs, "provenance": provenance}
            if mapped_pngs
            else None,
            output=trim_output(proc.stderr or proc.stdout),
        )
    after = snapshot_files(out_pptx.parent)
    emitted = diff_emitted(ws_root, before, after)
    if not emitted and out_pptx.is_file():
        emitted = [normalize_rel_path(out_pptx.resolve().relative_to(ws_root).as_posix())]

    deck_rel = normalize_rel_path(deck_path.resolve().relative_to(ws_root).as_posix())
    ppt_inputs = [deck_rel]
    facts_path = ws_root / paths["facts_file"]
    if facts_path.is_file():
        ppt_inputs.append(normalize_rel_path(facts_path.resolve().relative_to(ws_root).as_posix()))
    # P1-06: record indirect image dependencies in inputs (+ input_hashes via build_artifact_entry)
    ppt_img_deps = extract_ppt_image_deps(ws_root, deck_path)
    for dep_rel in ppt_img_deps.deps:
        if dep_rel not in ppt_inputs:
            ppt_inputs.append(dep_rel)
    ppt_origin = str(cfg.get("origin") or "generated").strip().lower()
    for rel_p in emitted:
        provenance[rel_p] = {
            "producer": "build_pptx.py",
            "inputs": list(ppt_inputs),
            "origin": ppt_origin,
        }

    emitted = sorted(dict.fromkeys(emitted + mapped_pngs))
    produced_hashes = _freeze_produced_hashes(ws_root, emitted)
    sync_note = f" (synced {len(updated_pngs)}/{len(mapped_pngs)} asset PNG(s))" if mapped_pngs else ""
    return stage_result(
        "ppt",
        Status.PASS,
        f"Built {paths['ppt_out_file']} from {paths['ppt_deck_file']}{sync_note}",
        details={"emitted": emitted, "produced_hashes": produced_hashes, "synced_assets": updated_pngs, "provenance": provenance},
    )


def _cleanup_stale_typst_outputs(
    ws_root: Path,
    paths: dict[str, str],
    *,
    report_cfg: Mapping[str, Any],
    ppt_cfg: Mapping[str, Any],
    stage_manifest: ManifestLoadResult | None = None,
) -> tuple[list[str], list[str], list[str]]:
    """Safely remove previously Typst-generated PDFs inside ``report/`` or ``ppt/`` ONLY.

    Enforces P0-01 (all 5 strict conditions) and P0-02 (never touches ``交付成品/``).
    Returns ``(cleaned, conflicts, untracked)``.
    """
    report_imported = str(report_cfg.get("origin") or "generated").strip().lower() == "imported"
    ppt_imported = str(ppt_cfg.get("origin") or "generated").strip().lower() == "imported"
    report_dir_rel = Path(paths["report_dir"]).as_posix().rstrip("/")
    ppt_dir_rel = Path(paths["ppt_dir"]).as_posix().rstrip("/")
    report_prefix = report_dir_rel + "/"
    ppt_prefix = ppt_dir_rel + "/"
    deliv_dir = paths["deliverables_dir"]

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

    for rel, entry in sorted(entries.items()):
        if is_inside_deliverables(rel, deliv_dir):
            continue
        if not rel.lower().endswith(".pdf"):
            continue
        producer = str(entry.get("producer") or "")
        stage = str(entry.get("stage") or "")
        if stage != "typst" and producer != "typst":
            continue
        if rel.startswith(report_prefix) and report_imported:
            continue
        if rel.startswith(ppt_prefix) and ppt_imported:
            continue

        inputs = [normalize_rel_path(i) for i in (entry.get("inputs") or []) if str(i).strip()]
        typ_inputs = [i for i in inputs if i.lower().endswith(".typ")]
        if not typ_inputs:
            # Strict P0-01: no recorded .typ provenance -> preserve file safely.
            untracked.append(f"Preserved '{rel}': missing .typ input provenance")
            continue

        decision = safe_remove_generated_for_stage(
            ws_root,
            rel,
            prev_res,
            deliverables_dir=deliv_dir,
            allowed_roots=[report_dir_rel, ppt_dir_rel],
            primary_inputs=typ_inputs,
            stage_manifest=sm_res,
        )
        if decision.allowed:
            cleaned.append(rel)
        elif decision.code == "USER_MODIFIED":
            conflicts.append(decision.reason)
        elif decision.code in ("UNREGISTERED", "NOT_GENERATED", "MISSING_INPUT_PROVENANCE"):
            untracked.append(decision.reason)
    return sorted(dict.fromkeys(cleaned)), conflicts, untracked


def build_typst(
    ws_dir: Path,
    paths: dict[str, str],
    *,
    report_cfg: Mapping[str, Any] | None = None,
    ppt_cfg: Mapping[str, Any] | None = None,
    stage_manifest: ManifestLoadResult | None = None,
) -> dict[str, Any]:
    ws_root = ws_dir.resolve()
    r_cfg = dict(report_cfg or {"origin": "generated"})
    p_cfg = dict(ppt_cfg or {"origin": "generated"})
    prev_res = _load_prev_manifest_strict(ws_root)
    sm_res = stage_manifest if stage_manifest is not None else _load_prev_stage_manifest_strict(ws_root)
    if sm_res.status is Status.CORRUPT:
        return stage_result(
            "typst",
            Status.CORRUPT,
            f"Corrupt {STAGE_MANIFEST_FILENAME}: {sm_res.reason}",
            output=sm_res.reason,
        )

    mapped_assets, updated_assets, svg_src_map, svg_conflicts = sync_report_assets(
        ws_root, paths, prev_manifest=prev_res, stage_manifest=sm_res
    )
    provenance: dict[str, dict[str, Any]] = {
        rel_svg: {
            "producer": "sync_report_assets",
            "inputs": [svg_src_map[rel_svg]],
            "origin": "generated",
        }
        for rel_svg in mapped_assets
        if rel_svg in svg_src_map
    }
    if svg_conflicts:
        return stage_result(
            "typst",
            Status.CONFLICT,
            f"Refused to overwrite {len(svg_conflicts)} protected report asset file(s)",
            details={"conflicts": svg_conflicts, "provenance": provenance},
            output="\n".join(svg_conflicts),
        )

    typ_files = list_top_typ_files(ws_root / paths["report_dir"]) + list_top_typ_files(ws_root / paths["ppt_dir"])
    typst_bin = find_typst_bin()
    if typ_files and typst_bin:
        # P0-01: pre-check ALL planned PDF targets before running cleanup or typst compile.
        planned_pdfs = [
            normalize_rel_path(tf.with_suffix(".pdf").resolve().relative_to(ws_root).as_posix())
            for tf in typ_files
        ]
        pdf_conflicts = _check_write_conflicts(ws_root, planned_pdfs, prev_res, stage_manifest=sm_res)
        if pdf_conflicts:
            return stage_result(
                "typst",
                Status.CONFLICT,
                f"Refused to overwrite {len(pdf_conflicts)} protected Typst PDF file(s)",
                details={"conflicts": pdf_conflicts, "emitted": mapped_assets, "synced_assets": updated_assets, "provenance": provenance},
                output="\n".join(pdf_conflicts),
            )

    cleaned, conflicts, untracked = _cleanup_stale_typst_outputs(
        ws_root,
        paths,
        report_cfg=r_cfg,
        ppt_cfg=p_cfg,
        stage_manifest=sm_res,
    )
    notices = conflicts + untracked

    if not typ_files:
        details: dict[str, Any] = {}
        if mapped_assets:
            details["emitted"] = mapped_assets
            details["synced_assets"] = updated_assets
            details["provenance"] = provenance
        if cleaned:
            details["cleaned"] = cleaned
        if conflicts:
            details["preserved_conflicts"] = conflicts
        if untracked:
            details["preserved_untracked"] = untracked
        if updated_assets:
            msg = f"Synced {len(updated_assets)} SVG asset(s) to report/assets/ (no top-level .typ documents)"
            if cleaned:
                msg += f"; cleaned {len(cleaned)} stale generated PDF(s)"
            return stage_result("typst", Status.PASS, msg, details=details or None, output="\n".join(notices))
        msg = f"No top-level .typ documents in {paths['report_dir']}/ or {paths['ppt_dir']}/"
        if cleaned:
            msg += f"; cleaned {len(cleaned)} stale generated PDF(s): {', '.join(cleaned)}"
        if conflicts:
            msg += f"; preserved {len(conflicts)} user-modified PDF(s)"
        return stage_result("typst", Status.SKIPPED, msg, details=details or None, output="\n".join(notices))

    if not typst_bin:
        details = {"emitted": mapped_assets, "synced_assets": updated_assets, "provenance": provenance} if mapped_assets else {}
        if cleaned:
            details["cleaned"] = cleaned
        if conflicts:
            details["preserved_conflicts"] = conflicts
        if untracked:
            details["preserved_untracked"] = untracked
        return stage_result(
            "typst",
            Status.SKIPPED,
            "typst CLI not found on PATH",
            details=details or None,
            output="\n".join(notices),
        )

    report_prefix = Path(paths["report_dir"]).as_posix().rstrip("/") + "/"
    tables_prefix = normalize_rel_path(paths["tables_dir"]).rstrip("/") + "/"
    emitted: list[str] = list(mapped_assets)
    errors: list[str] = []
    compiled = 0

    for typ_file in typ_files:
        pdf_file = typ_file.with_suffix(".pdf")
        typ_rel = normalize_rel_path(typ_file.resolve().relative_to(ws_root).as_posix())
        before = snapshot_files(typ_file.parent)
        proc = run_cmd([typst_bin, "compile", "--root", str(ws_root), str(typ_file), str(pdf_file)])
        if proc.returncode != 0:
            err_msg = trim_output(proc.stderr or proc.stdout, max_lines=6)
            errors.append(f"{typ_rel}: {err_msg or f'exit {proc.returncode}'}")
        else:
            compiled += 1
            after = snapshot_files(typ_file.parent)
            changed = diff_emitted(ws_root, before, after)
            out_rels = changed if changed else [normalize_rel_path(pdf_file.resolve().relative_to(ws_root).as_posix())]
            # P1-06: include indirect Typst includes/imports/images in inputs (+ input_hashes)
            typ_inputs = [typ_rel]
            typ_deps = extract_typst_deps(ws_root, typ_file)
            for dep_rel in typ_deps.deps:
                norm_dep = normalize_rel_path(dep_rel)
                if norm_dep and norm_dep not in typ_inputs and not norm_dep.startswith(tables_prefix):
                    typ_inputs.append(norm_dep)
            for rel_out in out_rels:
                if rel_out.lower().endswith(".pdf"):
                    origin = (
                        str(r_cfg.get("origin") or "generated").strip().lower()
                        if rel_out.startswith(report_prefix)
                        else str(p_cfg.get("origin") or "generated").strip().lower()
                    )
                    provenance[rel_out] = {"producer": "typst", "inputs": list(typ_inputs), "origin": origin}
            emitted.extend(out_rels)

    emitted = sorted(dict.fromkeys(emitted))
    produced_hashes = _freeze_produced_hashes(ws_root, emitted)
    sync_note = f", synced {len(updated_assets)}/{len(mapped_assets)} asset SVG(s)" if mapped_assets else ""
    details = {"emitted": emitted, "produced_hashes": produced_hashes, "synced_assets": updated_assets, "provenance": provenance}
    if cleaned:
        details["cleaned"] = cleaned
    if conflicts:
        details["preserved_conflicts"] = conflicts
    if untracked:
        details["preserved_untracked"] = untracked
    if errors:
        return stage_result(
            "typst",
            Status.FAIL,
            f"{len(errors)}/{len(typ_files)} Typst doc(s) failed ({compiled} ok{sync_note})",
            details=details,
            output="\n".join(errors + notices),
        )
    return stage_result(
        "typst",
        Status.PASS,
        f"Compiled {compiled} Typst doc(s) (--root .{sync_note}) -> {len(emitted)} file(s)",
        details=details,
        output="\n".join(notices),
    )


def _collect_sql_deliverable_items(
    sql_dist_dir: Path,
    encoding_mode: str | None,
    *,
    allowed_emitted: set[str] | None = None,
    ws_root: Path | None = None,
) -> list[tuple[Path, str]]:
    """Collect SQL deliverable items STRICTLY from ``sql_manifest.json`` (P1-04 / T37).

    Never scans/globs ``sql/dist/`` subdirectories so stray manually placed files
    such as ``obsolete.sql`` can never enter ``交付成品/03-Oracle实施/``.
    """
    items: list[tuple[Path, str]] = []
    if not sql_dist_dir.is_dir():
        return items

    sql_manifest_path = sql_dist_dir / SQL_MANIFEST_NAME
    if not sql_manifest_path.is_file():
        return items

    mres = load_json_strict_file(sql_manifest_path)
    if mres.status != "READY" or not isinstance(mres.data, dict):
        return items

    active_mode = encoding_mode
    if active_mode is None:
        mode_val = mres.data.get("encoding_mode")
        if isinstance(mode_val, str) and mode_val:
            active_mode = mode_val

    want_utf8 = active_mode in (None, "utf8", "utf8-bom", "both")
    want_gbk = active_mode in (None, "gbk", "both")

    dist_files = mres.data.get("dist_files")
    raw_rel_keys: list[str] = []
    if isinstance(dist_files, dict):
        raw_rel_keys = sorted(normalize_rel_path(k) for k in dist_files)
    elif isinstance(dist_files, list):
        raw_rel_keys = sorted(
            normalize_rel_path(item["path"])
            for item in dist_files
            if isinstance(item, dict) and item.get("path")
        )
    else:
        return items

    dist_root_resolved = sql_dist_dir.resolve()
    ws_resolved = ws_root.resolve() if ws_root is not None else None

    for rel_key in raw_rel_keys:
        if rel_key.lower() == SQL_MANIFEST_NAME.lower():
            continue
        top = rel_key.split("/", 1)[0].upper() if "/" in rel_key else "UTF8"
        if top == "UTF8" and not want_utf8:
            continue
        if top == "GBK" and not want_gbk:
            continue
        try:
            src_fp = ensure_within_workspace(rel_key, dist_root_resolved, allow_root=False)
        except WorkspaceSecurityError:
            continue
        if not src_fp.is_file():
            continue
        if allowed_emitted is not None and ws_resolved is not None:
            ws_rel = src_fp.relative_to(ws_resolved).as_posix()
            if ws_rel not in allowed_emitted:
                continue
        dst_rel = rel_key if "/" in rel_key else f"UTF8/{rel_key}"
        items.append((src_fp, dst_rel))
    return items


# ---------------------------------------------------------------------------
# Pre-flight validation for --only deliverables (#05, T24)
# ---------------------------------------------------------------------------
def validate_deliverables_preflight(
    ws_dir: Path,
    paths: dict[str, str],
    *,
    config: CourseConfig | None = None,
) -> tuple[bool, dict[str, Any] | None]:
    """Verify manifest validity, course config freshness, source freshness, last build health, and core artifacts.

    Returns ``(True, None)`` when safe to refresh ``交付成品/``, or
    ``(False, stage_result_dict)`` describing why refresh was rejected.
    """
    ws_root = ws_dir.resolve()
    last_state = load_build_state(ws_root)
    if last_state is not None and last_state.get("ok") is False:
        failed = last_state.get("failed_stages") or []
        detail = f"failed stage(s): {', '.join(failed)}" if failed else str(last_state.get("error") or "unknown error")
        return (
            False,
            stage_result(
                "deliverables",
                Status.FAIL,
                f"Refusing to refresh {paths['deliverables_dir']}/ because previous build failed ({detail})",
                details={"reason": "PREVIOUS_BUILD_FAILED", "failed_stages": failed},
            ),
        )

    bm_res = load_manifest_strict(ws_root / BUILD_MANIFEST_NAME)
    if bm_res.status is not Status.PASS or bm_res.data is None:
        return (
            False,
            stage_result(
                "deliverables",
                bm_res.status,
                f"Refusing to refresh {paths['deliverables_dir']}/: {BUILD_MANIFEST_NAME} is {bm_res.status.value}",
                details={"reason": f"MANIFEST_{bm_res.status.value}", "errors": bm_res.errors},
                output=bm_res.reason,
            ),
        )

    bm_data = bm_res.data
    rec_cfg_sha = bm_data.get("course_config_sha256")
    if isinstance(rec_cfg_sha, str) and rec_cfg_sha.strip():
        cur_cfg_sha = compute_course_config_sha256(config)
        if rec_cfg_sha.strip().lower() != cur_cfg_sha.lower():
            return (
                False,
                stage_result(
                    "deliverables",
                    Status.STALE,
                    f"Refusing to refresh {paths['deliverables_dir']}/: course.yaml changed since last build",
                    details={
                        "reason": "COURSE_CONFIG_CHANGED",
                        "recorded_course_config_sha256": rec_cfg_sha,
                        "current_course_config_sha256": cur_cfg_sha,
                    },
                    output=(
                        f"course.yaml changed since build "
                        f"(recorded {rec_cfg_sha[:12]}..., current {cur_cfg_sha[:12]}...)"
                    ),
                ),
            )

    rec_hashes = bm_data.get("src_hashes") if isinstance(bm_data.get("src_hashes"), dict) else {}
    cur_hashes = collect_src_hashes(ws_root, paths)
    changed = sorted(k for k, v in cur_hashes.items() if k in rec_hashes and rec_hashes[k] != v)
    added = sorted(k for k in cur_hashes if k not in rec_hashes)
    removed = sorted(k for k in rec_hashes if k not in cur_hashes)
    stale_lines: list[str] = []
    if changed:
        stale_lines.append(f"Modified since build: {', '.join(changed[:8])}")
    if added:
        stale_lines.append(f"Added since build: {', '.join(added[:8])}")
    if removed:
        stale_lines.append(f"Removed since build: {', '.join(removed[:8])}")

    # Check sql_manifest.json consistency if present
    cur_sql_hashes = collect_sql_src_hashes(ws_root, paths)
    sql_manifest_path = ws_root / paths["sql_dist_dir"] / SQL_MANIFEST_NAME
    if cur_sql_hashes and sql_manifest_path.is_file():
        sres = load_json_strict_file(sql_manifest_path)
        if sres.status != "READY" or not isinstance(sres.data, dict):
            return (
                False,
                stage_result(
                    "deliverables",
                    Status.CORRUPT,
                    f"Refusing to refresh {paths['deliverables_dir']}/: corrupt {SQL_MANIFEST_NAME}",
                    output=sres.format_error(),
                ),
            )
        rec_sql = sres.data.get("src_hashes") or {}
        if isinstance(rec_sql, dict) and rec_sql != cur_sql_hashes:
            stale_lines.append("sql/src hashes differ from sql/dist/sql_manifest.json")

    if stale_lines:
        return (
            False,
            stage_result(
                "deliverables",
                Status.STALE,
                f"Refusing to refresh {paths['deliverables_dir']}/ from stale build outputs ({len(changed)} modified, {len(added)} added, {len(removed)} removed)",
                details={"reason": "STALE_SOURCES", "modified": changed, "added": added, "removed": removed},
                output="\n".join(stale_lines),
            ),
        )

    # Verify non-deliverable core artifacts recorded in build_manifest.json are intact
    deliv_prefix = normalize_rel_path(paths["deliverables_dir"]).rstrip("/") + "/"
    core_dist = [
        e for e in (bm_data.get("dist_files") or [])
        if isinstance(e, dict) and not normalize_rel_path(str(e.get("path") or "")).startswith(deliv_prefix)
    ]
    core_artifacts = [
        e for e in (bm_data.get("artifacts") or [])
        if isinstance(e, dict) and not normalize_rel_path(str(e.get("path") or "")).startswith(deliv_prefix)
    ]
    core_manifest = dict(bm_data)
    core_manifest["dist_files"] = core_dist
    core_manifest["artifacts"] = core_artifacts
    report = check_artifact_integrity(
        ws_root,
        core_manifest,
        deliverables_dir=None,
        profile="draft",
        sql_dist_dir=None,
    )
    if report.status not in (Status.PASS, Status.SKIPPED):
        return (
            False,
            stage_result(
                "deliverables",
                report.status,
                f"Refusing to refresh {paths['deliverables_dir']}/: core artifact integrity is {report.status.value}",
                details={"reason": "CORE_ARTIFACT_INVALID", "integrity": report.to_dict()},
                output=report.summary(),
            ),
        )

    return True, None


# ---------------------------------------------------------------------------
# Transactional deliverables staging + atomic swap + manifest commit (#07)
# ---------------------------------------------------------------------------
class DeliverablesConflictError(RuntimeError):
    """Raised when ``交付成品/`` changes during staging or the swap window (P0-01 / T69 / T70)."""

    def __init__(
        self,
        message: str,
        *,
        diff: Mapping[str, list[str]] | None = None,
        phase: str = "pre_swap",
    ) -> None:
        super().__init__(message)
        self.diff: dict[str, list[str]] = {
            "added": list((diff or {}).get("added") or []),
            "removed": list((diff or {}).get("removed") or []),
            "modified": list((diff or {}).get("modified") or []),
        }
        self.phase = phase
        self.transaction_state = TransactionState.ABORTED


class DeliverablesRollbackFailedError(RuntimeError):
    """Raised when rolling back a failed deliverables swap itself fails."""

    def __init__(self, message: str, *, backup_dir: Path | None = None) -> None:
        super().__init__(message)
        self.backup_dir = backup_dir
        self.transaction_state = TransactionState.ROLLBACK_FAILED


def _snapshot_has_diff(diff: Mapping[str, list[str]]) -> bool:
    return bool(diff.get("added") or diff.get("removed") or diff.get("modified"))


@dataclass
class DeliverablesCommit:
    """Handle for a staged deliverables swap waiting to commit with build_manifest.json."""

    ws_root: Path
    deliv_root: Path
    deliv_rel: str
    build_id: str = ""
    staging_dir: Path | None = None
    prev_dir: Path | None = None
    pending_manifest_path: Path | None = None
    had_old: bool = False
    swapped: bool = False
    deliv_before: dict[str, str] = field(default_factory=dict)
    staging_hashes: dict[str, str] = field(default_factory=dict)
    producer_frozen_hashes: dict[str, str] = field(default_factory=dict)
    frozen_hashes: dict[str, str] = field(default_factory=dict)
    wal_record: dict[str, Any] | None = None
    transaction_state: TransactionState | None = None
    backup_retained: Path | None = None
    stage: dict[str, Any] = field(default_factory=dict)

    def _safe_discard_staging(self) -> None:
        if self.staging_dir is not None and self.staging_dir.exists():
            try:
                _finalize_managed_marker_for_cleanup(
                    self.staging_dir, role="deliverables_staging", build_id=self.build_id
                )
                safe_rmtree(self.staging_dir, self.ws_root, preserve_unmanaged=True)
            except Exception:
                pass

    def _safe_discard_pending_manifest(self) -> None:
        if self.pending_manifest_path is not None and self.pending_manifest_path.exists():
            if not self.pending_manifest_path.is_symlink():
                try:
                    self.pending_manifest_path.unlink(missing_ok=True)
                except OSError:
                    pass

    def verify_backup_unchanged(self, *, phase: str = "post_swap") -> None:
        """Verify ``backup_dir`` still matches ``deliv_before`` before manifest commit."""
        if not self.had_old or self.prev_dir is None or not self.prev_dir.exists():
            return
        backup_snap = snapshot_directory_hashes(self.ws_root, self.prev_dir)
        post_diff = diff_directory_snapshots(self.deliv_before, backup_snap)
        if _snapshot_has_diff(post_diff):
            self.rollback()
            self.transaction_state = TransactionState.ABORTED
            raise DeliverablesConflictError(
                f"Deliverables directory '{self.deliv_rel}/' changed during {phase} window; rolled back to preserve user edits",
                diff=post_diff,
                phase=phase,
            )

    def perform_swap(self) -> None:
        if self.staging_dir is None:
            return
        # Pre-swap TOCTOU check (T69): abort without touching 交付成品/ if anything changed.
        if self.deliv_root.exists() or self.deliv_root.is_symlink():
            if not self.had_old:
                self._safe_discard_staging()
                self.transaction_state = TransactionState.ABORTED
                raise DeliverablesConflictError(
                    f"Deliverables directory '{self.deliv_rel}/' was created concurrently before swap; aborted",
                    diff={"added": [self.deliv_rel], "removed": [], "modified": []},
                    phase="pre_swap",
                )
            deliv_pre_swap = snapshot_directory_hashes(self.ws_root, self.deliv_root)
            pre_diff = diff_directory_snapshots(self.deliv_before, deliv_pre_swap)
            if _snapshot_has_diff(pre_diff):
                self._safe_discard_staging()
                self.transaction_state = TransactionState.ABORTED
                raise DeliverablesConflictError(
                    f"Deliverables directory '{self.deliv_rel}/' changed before swap; aborted without modifying deliverables",
                    diff=pre_diff,
                    phase="pre_swap",
                )
        elif self.had_old:
            self._safe_discard_staging()
            self.transaction_state = TransactionState.ABORTED
            raise DeliverablesConflictError(
                f"Deliverables directory '{self.deliv_rel}/' was removed concurrently before swap; aborted",
                diff={"added": [], "removed": sorted(self.deliv_before.keys()), "modified": []},
                phase="pre_swap",
            )

        if self.had_old and self.deliv_root.exists():
            assert self.prev_dir is not None
            self.deliv_root.rename(self.prev_dir)
        try:
            self.staging_dir.rename(self.deliv_root)
            self.swapped = True
        except Exception:
            if self.had_old and self.prev_dir is not None and self.prev_dir.exists() and not self.deliv_root.exists():
                self.prev_dir.rename(self.deliv_root)
            self.transaction_state = TransactionState.ABORTED
            raise

        # Record WAL SWAPPED immediately after atomic directory rename (P1-06 / T91).
        if self.wal_record is not None:
            self.wal_record = transition_transaction_state(self.ws_root, self.wal_record, WalState.SWAPPED)

        # Post-swap TOCTOU check (T70): ensure backup matches deliv_before BEFORE manifest commit.
        self.verify_backup_unchanged(phase="post_swap")

    def rollback(self) -> None:
        errors: list[str] = []
        try:
            if self.swapped and self.deliv_root.exists() and self.staging_dir is not None and not self.staging_dir.exists():
                self.deliv_root.rename(self.staging_dir)
                self.swapped = False
        except Exception as exc:
            errors.append(f"move new deliverables back to staging failed: {exc}")
        try:
            if self.had_old and self.prev_dir is not None and self.prev_dir.exists() and not self.deliv_root.exists():
                self.prev_dir.rename(self.deliv_root)
        except Exception as exc:
            errors.append(f"restore backup '{self.prev_dir}' to '{self.deliv_root}' failed: {exc}")
        if errors:
            self.transaction_state = TransactionState.ROLLBACK_FAILED
            raise DeliverablesRollbackFailedError(
                f"Deliverables rollback failed (backup at '{self.prev_dir}'): {'; '.join(errors)}",
                backup_dir=self.prev_dir,
            )
        self._safe_discard_staging()
        if self.transaction_state is None:
            self.transaction_state = TransactionState.ABORTED

    def finalize_cleanup(self) -> None:
        if self.prev_dir is not None and self.prev_dir.exists():
            safe_rmtree(self.prev_dir, self.ws_root, preserve_unmanaged=True)
        self._safe_discard_pending_manifest()


def stage_deliverables(
    ws_dir: Path,
    paths: dict[str, str],
    *,
    build_id: str,
    prior_stages: dict[str, dict[str, Any]] | None = None,
    encoding_mode: str | None = None,
    dfd_required_levels: int | None = None,
    oracle_cfg: Mapping[str, Any] | None = None,
    report_cfg: Mapping[str, Any] | None = None,
    ppt_cfg: Mapping[str, Any] | None = None,
) -> DeliverablesCommit:
    """Stage ``交付成品/`` inside a random marker-protected ``.staging_<build_id>`` dir.

    Enforces:
    - P0-02: ONLY this commit module writes to or deletes from ``交付成品/``.
    - P1-03: Unified stage delivery decision table (never reuses skipped-stage generated outputs).
    - P1-04: SQL files are copied strictly by ``sql_manifest.json`` (never directory glob).
    """
    ws_root = ws_dir.resolve()
    deliv_rel = paths["deliverables_dir"]
    deliv_root = ensure_within_workspace(deliv_rel, ws_root, allow_root=False)
    diagrams_dir = ws_root / paths["diagrams_dir"]
    tables_dir = ws_root / paths["tables_dir"]
    sql_dist_dir = ws_root / paths["sql_dist_dir"]
    sql_src_dir = ws_root / paths["sql_src_dir"]
    report_dir = ws_root / paths["report_dir"]
    ppt_dir = ws_root / paths["ppt_dir"]

    oracle_origin = str((oracle_cfg or {}).get("origin") or "generated").strip().lower()
    report_origin = str((report_cfg or {}).get("origin") or "generated").strip().lower()
    ppt_origin = str((ppt_cfg or {}).get("origin") or "generated").strip().lower()

    prev_manifest_res = _load_prev_manifest_strict(ws_root)

    # P0-01 (T69/T70): Snapshot deliverables directory right before assessment and staging.
    try:
        deliv_before = snapshot_directory_hashes(ws_root, deliv_root)
    except WorkspaceSecurityError as exc:
        res = stage_result(
            "deliverables",
            Status.CONFLICT,
            f"Refusing to snapshot unsafe deliverables directory '{deliv_rel}/': {exc}",
            details={"preserved_previous": True, "transaction_state": TransactionState.ABORTED.value},
        )
        return DeliverablesCommit(
            ws_root=ws_root,
            deliv_root=deliv_root,
            deliv_rel=deliv_rel,
            transaction_state=TransactionState.ABORTED,
            stage=res,
        )

    # P0-02: Protect existing 交付成品/ against untracked extras, modified files, or missing manifest (T46/T47/T48).
    if deliv_root.is_dir() and any(deliv_root.iterdir()) and not has_managed_marker(deliv_root):
        res = stage_result(
            "deliverables",
            Status.CONFLICT,
            f"Refusing to overwrite unmanaged directory '{deliv_rel}/' without {MANAGED_MARKER}",
            details={"preserved_previous": True, "transaction_state": TransactionState.ABORTED.value},
        )
        return DeliverablesCommit(
            ws_root=ws_root,
            deliv_root=deliv_root,
            deliv_rel=deliv_rel,
            deliv_before=deliv_before,
            transaction_state=TransactionState.ABORTED,
            stage=res,
        )

    if deliv_root.exists():
        replace_dec = assess_replace_directory(ws_root, deliv_rel, prev_manifest_res)
        if not replace_dec.allowed:
            conflict_items = list(replace_dec.extra_files) + list(replace_dec.modified_files) + list(replace_dec.untracked_files)
            res = stage_result(
                "deliverables",
                Status.CONFLICT,
                replace_dec.message,
                details={
                    "reason": replace_dec.reason,
                    "extra_files": list(replace_dec.extra_files),
                    "modified_files": list(replace_dec.modified_files),
                    "untracked_files": list(replace_dec.untracked_files),
                    "preserved_previous": True,
                    "transaction_state": TransactionState.ABORTED.value,
                },
                output="\n".join(conflict_items[:20]),
            )
            return DeliverablesCommit(
                ws_root=ws_root,
                deliv_root=deliv_root,
                deliv_rel=deliv_rel,
                deliv_before=deliv_before,
                transaction_state=TransactionState.ABORTED,
                stage=res,
            )

    # P1-03: If any prior stage in this build run is blocking (FAIL/STALE/etc.), never commit 交付成品/.
    if prior_stages is not None:
        blocking = [
            name
            for name, sres in prior_stages.items()
            if resolve_stage_delivery_decision(name, sres) == DECISION_BLOCK_COMMIT
        ]
        if blocking:
            res = stage_result(
                "deliverables",
                Status.FAIL,
                f"Preserved previous {deliv_rel}/ because build stage(s) blocked commit: {', '.join(blocking)}",
                details={"preserved_previous": True, "blocking_stages": blocking},
            )
            return DeliverablesCommit(ws_root=ws_root, deliv_root=deliv_root, deliv_rel=deliv_rel, stage=res)

    def _decision(name: str, origin: str = "generated") -> str:
        if prior_stages is None:
            return DECISION_DELIVER_FRESH
        return resolve_stage_delivery_decision(name, prior_stages.get(name), origin=origin)

    plan: dict[str, list[tuple[Path, str]]] = {
        "01-需求分析": [],
        "02-概念设计": [],
        "03-Oracle实施": [],
        "04-论文与汇报": [],
    }

    diag_decision = _decision("diagrams")
    tbl_decision = _decision("tables")
    sql_decision = _decision("sql", origin=oracle_origin)
    ppt_decision = _decision("ppt", origin=ppt_origin)
    typst_report_decision = _decision("typst", origin=report_origin)
    typst_ppt_decision = _decision("typst", origin=ppt_origin)

    # 01-需求分析
    dfd_edx: Path | None = None
    dfd_levels: list[int] = []
    if prior_stages is not None:
        if diag_decision == DECISION_DELIVER_FRESH:
            diag_details = prior_stages["diagrams"].get("details") or {}
            fresh_dfd = (diag_details.get("fresh_edx") or {}).get("dfd") or []
            if fresh_dfd:
                cand = ws_root / fresh_dfd[0]
                if cand.is_file():
                    dfd_edx = cand
            dfd_levels = list(diag_details.get("dfd_levels") or [])
    else:
        if discover_diagram_specs(ws_root, paths).dfd.has_specs:
            dfd_edx = pick_first_edx(diagrams_dir / "dfd", ("dfd_all_tabs.edx", "dfd_bundle.edx"))
            dfd_levels = detect_dfd_levels_from_specs(ws_root, paths)

    if dfd_edx:
        dfd_out_name = (
            dfd_deliverable_filename(dfd_levels, required_levels=dfd_required_levels)
            if dfd_levels
            else "数据流程图_草稿.edx"
        )
        plan["01-需求分析"].append((dfd_edx, dfd_out_name))

    dd_xlsx = tables_dir / "dd_tables.xlsx"
    if dd_xlsx.is_file():
        if prior_stages is not None:
            if tbl_decision == DECISION_DELIVER_FRESH:
                tbl_emitted = (prior_stages["tables"].get("details") or {}).get("emitted") or []
                if any(Path(p).name == "dd_tables.xlsx" for p in tbl_emitted):
                    plan["01-需求分析"].append((dd_xlsx, "数据字典.xlsx"))
        else:
            dd_state, _ = inspect_dd_file(ws_root / paths["dd_file"])
            if dd_state == "READY":
                plan["01-需求分析"].append((dd_xlsx, "数据字典.xlsx"))

    # 02-概念设计 (P1-03 & P1-04: NO directory glob; unified discover_global_er_spec + resolve_delivery_artifacts)
    er_out_prefix = normalize_rel_path(paths["diagrams_dir"]).rstrip("/") + "/er/"
    diag_specs_all = discover_diagram_specs(ws_root, paths)
    global_er_sel = discover_global_er_spec(ws_root, diag_specs_all.er)
    global_er_stem = global_er_sel.path.stem if global_er_sel.path is not None else None

    if prior_stages is not None:
        diag_details = (prior_stages.get("diagrams") or {}).get("details") or {}
        er_rel_candidates = resolve_delivery_artifacts(
            ws_root,
            prev_manifest_res,
            "diagrams",
            (prior_stages.get("diagrams") or {}).get("status"),
            (diag_details.get("fresh_edx") or {}).get("er") or [],
        )
    else:
        # --only deliverables: strictly select registered E-R .edx from valid prev_manifest (NO glob!)
        er_rel_candidates = [
            p
            for p in resolve_delivery_artifacts(ws_root, prev_manifest_res, "diagrams", "LOCAL_REFRESH", None)
            if p.lower().endswith(".edx") and p.startswith(er_out_prefix)
        ]

    er_edx_files = [ws_root / p for p in er_rel_candidates if (ws_root / p).is_file()]
    if er_edx_files:
        er_global_cand: Path | None = None
        if global_er_stem is not None:
            er_global_cand = next((p for p in er_edx_files if p.stem == global_er_stem), None)
        if er_global_cand is None and global_er_sel.path is None:
            er_global_cand = next((p for p in er_edx_files if p.name == "er_global.edx"), None)
        if er_global_cand is not None:
            plan["02-概念设计"].append((er_global_cand, "全局E-R图.edx"))
        for local_edx in sorted(
            p for p in er_edx_files if p != er_global_cand and p.stem.startswith("er_local_")
        ):
            suffix = local_edx.stem[len("er_local_") :] or local_edx.stem
            plan["02-概念设计"].append((local_edx, f"分E-R图_{suffix}.edx"))

    # 03-Oracle实施 (P1-03 + P1-04: never reuse deleted sql/src/ dist, copy strictly by sql_manifest.json)
    has_sql_src = sql_src_dir.is_dir() and any(p.is_file() for p in sql_src_dir.rglob("*.sql"))
    if prior_stages is not None:
        if sql_decision == DECISION_DELIVER_FRESH:
            sql_emitted_raw = (prior_stages["sql"].get("details") or {}).get("emitted") or []
            allowed_sql = {normalize_rel_path(p) for p in sql_emitted_raw}
            plan["03-Oracle实施"] = _collect_sql_deliverable_items(
                sql_dist_dir,
                encoding_mode,
                allowed_emitted=allowed_sql,
                ws_root=ws_root,
            )
        elif sql_decision == DECISION_DELIVER_IMPORTED:
            plan["03-Oracle实施"] = _collect_sql_deliverable_items(
                sql_dist_dir,
                encoding_mode,
                ws_root=ws_root,
            )
        else:
            plan["03-Oracle实施"] = []
    else:
        if has_sql_src or oracle_origin == "imported":
            plan["03-Oracle实施"] = _collect_sql_deliverable_items(
                sql_dist_dir,
                encoding_mode,
                ws_root=ws_root,
            )
        else:
            plan["03-Oracle实施"] = []

    # 04-论文与汇报
    paper_pdf: Path | None = None
    if prior_stages is not None:
        if typst_report_decision == DECISION_DELIVER_FRESH:
            typ_emitted = (prior_stages["typst"].get("details") or {}).get("emitted") or []
            report_prefix = Path(paths["report_dir"]).as_posix().rstrip("/") + "/"
            cand_pdfs = [
                ws_root / p
                for p in typ_emitted
                if p.lower().endswith(".pdf") and p.startswith(report_prefix) and (ws_root / p).is_file()
            ]
            if cand_pdfs:
                custom = [p for p in cand_pdfs if p.name.lower() != "report.pdf"]
                pool = custom if custom else cand_pdfs
                pref = [p for p in pool if p.stem.lower().endswith("_report")]
                paper_pdf = max(pref if pref else pool, key=lambda p: (p.stat().st_size, p.stat().st_mtime_ns))
        elif typst_report_decision == DECISION_DELIVER_IMPORTED:
            paper_pdf = pick_paper_pdf(report_dir)
    else:
        has_report_typ = bool(list_top_typ_files(report_dir))
        if has_report_typ or report_origin == "imported":
            paper_pdf = pick_paper_pdf(report_dir)

    if paper_pdf:
        plan["04-论文与汇报"].append((paper_pdf, "课程论文.pdf"))

    pptx_file: Path | None = None
    pptx_pdf_source: str | None = None
    if prior_stages is not None:
        if ppt_decision == DECISION_DELIVER_FRESH:
            ppt_emitted = (prior_stages["ppt"].get("details") or {}).get("emitted") or []
            fresh_pptx = [
                ws_root / p
                for p in ppt_emitted
                if p.lower().endswith(".pptx") and (ws_root / p).is_file()
            ]
            pptx_file = fresh_pptx[0] if fresh_pptx else None
        elif ppt_decision == DECISION_DELIVER_IMPORTED:
            pptx_file = pick_pptx_file(ppt_dir, ws_root / paths["ppt_out_file"])
    else:
        deck_state, _ = inspect_deck_file(ws_root / paths["ppt_deck_file"])
        if deck_state == "READY" or ppt_origin == "imported":
            pptx_file = pick_pptx_file(ppt_dir, ws_root / paths["ppt_out_file"])

    if pptx_file:
        plan["04-论文与汇报"].append((pptx_file, "答辩PPT.pptx"))
    else:
        slides_pdf: Path | None = None
        if prior_stages is not None:
            if typst_ppt_decision == DECISION_DELIVER_FRESH:
                typ_emitted = (prior_stages["typst"].get("details") or {}).get("emitted") or []
                ppt_prefix = Path(paths["ppt_dir"]).as_posix().rstrip("/") + "/"
                cand_slides = [
                    ws_root / p
                    for p in typ_emitted
                    if p.lower().endswith(".pdf") and p.startswith(ppt_prefix) and "slide" in Path(p).stem.lower() and (ws_root / p).is_file()
                ]
                if cand_slides:
                    custom = [p for p in cand_slides if p.name.lower() != "slides.pdf"]
                    slides_pdf = max(custom if custom else cand_slides, key=lambda p: (p.stat().st_size, p.stat().st_mtime_ns))
            elif typst_ppt_decision == DECISION_DELIVER_IMPORTED:
                slides_pdf = pick_slides_pdf(ppt_dir)
        else:
            # In --only deliverables mode, allow explicit typst slides PDFs when no PPTX is active
            slides_pdf = pick_slides_pdf(ppt_dir)

        if slides_pdf:
            plan["04-论文与汇报"].append((slides_pdf, "答辩PPT.pdf"))
            pptx_pdf_source = "typst_slides"

    total_files = sum(len(items) for items in plan.values())
    if total_files == 0:
        if prev_manifest_res.status is Status.PASS and deliv_root.is_dir() and has_managed_marker(deliv_root):
            del_dec = assess_replace_directory(ws_root, deliv_rel, prev_manifest_res)
            if not del_dec.allowed:
                res = stage_result(
                    "deliverables",
                    Status.CONFLICT,
                    del_dec.message,
                    details={
                        "reason": del_dec.reason,
                        "extra_files": list(del_dec.extra_files),
                        "modified_files": list(del_dec.modified_files),
                        "untracked_files": list(del_dec.untracked_files),
                        "preserved_previous": True,
                    },
                )
                return DeliverablesCommit(ws_root=ws_root, deliv_root=deliv_root, deliv_rel=deliv_rel, stage=res)
            safe_rmtree(deliv_root, ws_root, preserve_unmanaged=True)
        res = stage_result("deliverables", Status.SKIPPED, "No built submission artifacts ready yet")
        return DeliverablesCommit(ws_root=ws_root, deliv_root=deliv_root, deliv_rel=deliv_rel, stage=res)

    staging_dir = make_staging_dir(
        ws_root,
        prefix=".staging_",
        build_id=build_id,
        ws_root=ws_root,
        meta={"role": "deliverables", "build_id": build_id},
    )
    prev_dir = ensure_within_workspace(ws_root / f".prev_{build_id}", ws_root, allow_root=False)
    pending_manifest_path = ensure_within_workspace(
        ws_root / f".pending_manifest_{build_id}.json", ws_root, allow_root=False
    )
    producer_frozen = collect_frozen_hashes(prior_stages.values() if prior_stages is not None else None)
    commit = DeliverablesCommit(
        ws_root=ws_root,
        deliv_root=deliv_root,
        deliv_rel=deliv_rel,
        build_id=build_id,
        staging_dir=staging_dir,
        prev_dir=prev_dir,
        pending_manifest_path=pending_manifest_path,
        had_old=deliv_root.exists(),
        deliv_before=deliv_before,
        producer_frozen_hashes=dict(producer_frozen),
    )

    emitted_rel_within: list[str] = []
    try:
        counts: dict[str, int] = {}
        provenance: dict[str, dict[str, Any]] = {}
        deliv_produced_hashes: dict[str, str] = {}

        for sub_name, items in plan.items():
            if not items:
                continue
            sub_dir = staging_dir / sub_name
            sub_dir.mkdir(parents=True, exist_ok=True)
            for src, rel_dst in items:
                src_resolved = src.resolve()
                src_rel = normalize_rel_path(src_resolved.relative_to(ws_root).as_posix())
                if not src_resolved.is_file() or src_resolved.is_symlink():
                    raise OutputChangedDuringBuildError(
                        f"OUTPUT_CHANGED_DURING_BUILD: produced output '{src_rel}' vanished before staging",
                        removed=[src_rel],
                    )
                actual_src_sha = sha256_file(src_resolved)
                if src_rel in producer_frozen:
                    expected_sha = producer_frozen[src_rel]
                    if actual_src_sha.lower() != expected_sha.lower():
                        raise OutputChangedDuringBuildError(
                            f"OUTPUT_CHANGED_DURING_BUILD: produced output '{src_rel}' changed before staging "
                            f"(frozen {expected_sha[:12]}..., disk {actual_src_sha[:12]}...)",
                            modified=[src_rel],
                        )
                else:
                    expected_sha = actual_src_sha

                dst = sub_dir / rel_dst
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src_resolved, dst)
                staged_sha = sha256_file(dst)
                if staged_sha.lower() != expected_sha.lower():
                    raise OutputChangedDuringBuildError(
                        f"OUTPUT_CHANGED_DURING_BUILD: staged copy hash mismatch for '{src_rel}' -> "
                        f"'{sub_name}/{rel_dst}' (expected {expected_sha[:12]}..., staged {staged_sha[:12]}...)",
                        modified=[src_rel],
                    )
                within_rel = f"{sub_name}/{rel_dst}"
                emitted_rel_within.append(within_rel)
                deliv_out_rel = normalize_rel_path(f"{deliv_rel}/{within_rel}")
                deliv_produced_hashes[deliv_out_rel] = staged_sha
                provenance[deliv_out_rel] = {
                    "producer": "deliverables",
                    "inputs": [src_rel],
                    "origin": "generated",
                }
            counts[sub_name] = len(items)

        if pptx_file:
            pptx_dst = staging_dir / "04-论文与汇报" / "答辩PPT.pptx"
            pptx_pdf_dst = staging_dir / "04-论文与汇报" / "答辩PPT.pdf"
            if PPT_PREVIEW_SCRIPT.is_file() and pptx_dst.is_file():
                proc = run_cmd(
                    [sys.executable, str(PPT_PREVIEW_SCRIPT), str(pptx_dst), "--pdf-out", str(pptx_pdf_dst)]
                )
                if proc.returncode == 0 and pptx_pdf_dst.is_file():
                    within_pdf = "04-论文与汇报/答辩PPT.pdf"
                    emitted_rel_within.append(within_pdf)
                    counts["04-论文与汇报"] = counts.get("04-论文与汇报", 0) + 1
                    deliv_pdf_rel = normalize_rel_path(f"{deliv_rel}/{within_pdf}")
                    deliv_produced_hashes[deliv_pdf_rel] = sha256_file(pptx_pdf_dst)
                    provenance[deliv_pdf_rel] = {
                        "producer": "libreoffice_from_pptx",
                        "inputs": [normalize_rel_path(pptx_file.resolve().relative_to(ws_root).as_posix())],
                        "origin": "generated",
                    }
                    pptx_pdf_source = "libreoffice_from_pptx"
                else:
                    if pptx_pdf_dst.exists():
                        pptx_pdf_dst.unlink()
                    pptx_pdf_source = "libreoffice_unavailable"

        # Update marker role metadata cleanly inside staging WITH managed_files (P0-02)
        write_managed_marker(
            staging_dir,
            {"role": "deliverables", "build_id": build_id},
            files=emitted_rel_within,
        )

        # P0-03 (T82-T84): Re-verify ALL producer frozen hashes after staging completes.
        post_stage_conflict = detect_output_conflict_stage(
            ws_root, producer_frozen, phase="staging"
        )
        if post_stage_conflict is not None:
            commit._safe_discard_staging()
            commit.staging_dir = None
            commit.transaction_state = TransactionState.ABORTED
            commit.stage = post_stage_conflict
            return commit

        commit.staging_hashes = snapshot_directory_hashes(ws_root, staging_dir)
        commit.frozen_hashes = dict(producer_frozen)
        commit.frozen_hashes.update(deliv_produced_hashes)

        emitted = [f"{deliv_rel}/{p}" for p in emitted_rel_within]
        summary_parts = [f"{k}={v}" for k, v in counts.items()]
        details: dict[str, Any] = {
            "counts": counts,
            "emitted": emitted,
            "produced_hashes": deliv_produced_hashes,
            "provenance": provenance,
            "build_id": build_id,
        }
        if pptx_pdf_source:
            details["pptx_pdf_source"] = pptx_pdf_source
        commit.stage = stage_result(
            "deliverables",
            Status.PASS,
            f"Refreshed {deliv_rel}/ ({', '.join(summary_parts)}) -> {len(emitted)} clean file(s)",
            details=details,
        )
        return commit
    except OutputChangedDuringBuildError as exc:
        try:
            _finalize_managed_marker_for_cleanup(staging_dir, role="deliverables", build_id=build_id)
            safe_rmtree(staging_dir, ws_root, preserve_unmanaged=True)
        except Exception:
            pass
        commit.staging_dir = None
        commit.transaction_state = TransactionState.ABORTED
        commit.stage = stage_result(
            "deliverables",
            Status.CONFLICT,
            str(exc),
            details={
                "reason": "OUTPUT_CHANGED_DURING_BUILD",
                "modified": exc.modified,
                "removed": exc.removed,
                "changed": exc.changed,
                "preserved_previous": True,
                "transaction_state": TransactionState.ABORTED.value,
            },
        )
        return commit
    except Exception as exc:
        try:
            _finalize_managed_marker_for_cleanup(staging_dir, role="deliverables", build_id=build_id)
            safe_rmtree(staging_dir, ws_root, preserve_unmanaged=True)
        except Exception:
            pass
        commit.staging_dir = None
        commit.stage = stage_result(
            "deliverables",
            Status.FAIL,
            f"Transactional deliverables staging failed (previous deliverables preserved): {exc}",
        )
        return commit


def build_manifest_payload(
    ws_dir: Path,
    paths: dict[str, str],
    oracle_cfg: dict[str, str],
    *,
    build_id: str,
    encoding_mode: str,
    stages: list[dict[str, Any]],
    config: CourseConfig | None = None,
) -> dict[str, Any]:
    """Construct a schema-valid ``build_manifest.json`` payload with full provenance."""
    ws_root = ws_dir.resolve()
    src_hashes = collect_src_hashes(ws_root, paths)
    course_cfg_sha = compute_course_config_sha256(config)
    ppt_asset_src_map = {
        dst.resolve().relative_to(ws_root).as_posix(): src
        for src, dst in discover_ppt_asset_png_mappings(ws_root, paths)
    }

    dist_files: list[dict[str, Any]] = []
    artifacts: list[dict[str, Any]] = []
    seen_paths: set[str] = set()

    for st in stages:
        stage_name = str(st.get("stage") or "")
        details = st.get("details") or {}
        prov_map = details.get("provenance") if isinstance(details.get("provenance"), Mapping) else {}
        for rel_str in details.get("emitted") or []:
            norm = normalize_rel_path(rel_str)
            if norm in seen_paths:
                continue
            fp = ws_root / norm
            if not fp.is_file():
                continue
            seen_paths.add(norm)
            enc = "utf-8"
            if stage_name == "sql" or norm.lower().endswith((".sql", ".bat")):
                enc = detect_sql_encoding_for_file(Path(norm), encoding_mode)

            prov = prov_map.get(norm) if isinstance(prov_map, Mapping) else None
            producer = str(prov.get("producer") or stage_name) if isinstance(prov, Mapping) else stage_name
            inputs = prov.get("inputs") if isinstance(prov, Mapping) else None
            origin = str(prov.get("origin") or "generated") if isinstance(prov, Mapping) else "generated"

            entry = build_artifact_entry(
                ws_root,
                norm,
                stage=stage_name,
                encoding=enc,
                producer=producer,
                inputs=inputs,
                origin=origin,
            )
            if stage_name == "ppt" and norm.lower().endswith(".png"):
                src_svg = ppt_asset_src_map.get(norm)
                if src_svg is not None and src_svg.is_file():
                    entry["source_svg_sha256"] = sha256_file(src_svg)
            dist_files.append(entry)
            art_entry = {k: v for k, v in entry.items() if k != "source_svg_sha256"}
            artifacts.append(art_entry)

    return {
        "schema_version": MANIFEST_VERSION,
        "build_id": build_id,
        "deliverables_dir": paths["deliverables_dir"],
        "encoding_mode": encoding_mode,
        "built_at": utc_now(),
        "service": oracle_cfg["service"],
        "dmp_file": oracle_cfg["dmp_file"],
        "course_config_sha256": course_cfg_sha,
        "src_hashes": src_hashes,
        "dist_files": dist_files,
        "artifacts": artifacts,
    }


def merge_stage_into_existing_manifest(
    ws_dir: Path,
    paths: dict[str, str],
    oracle_cfg: dict[str, str],
    *,
    build_id: str,
    stage: dict[str, Any],
    encoding_mode: str | None = None,
) -> dict[str, Any] | None:
    """Incrementally update an existing valid ``build_manifest.json`` for a single stage."""
    ws_root = ws_dir.resolve()
    bm_path = ws_root / BUILD_MANIFEST_NAME
    bm_res = load_manifest_strict(bm_path)
    if bm_res.status is not Status.PASS or bm_res.data is None:
        return None

    data = dict(bm_res.data)
    stage_name = str(stage.get("stage") or "")
    eff_enc = encoding_mode or str(data.get("encoding_mode") or "both")

    keep_dist = [
        e for e in (data.get("dist_files") or [])
        if isinstance(e, dict) and str(e.get("stage") or "") != stage_name
    ]
    keep_art = [
        e for e in (data.get("artifacts") or [])
        if isinstance(e, dict) and str(e.get("stage") or "") != stage_name
    ]
    new_payload = build_manifest_payload(
        ws_root,
        paths,
        oracle_cfg,
        build_id=build_id,
        encoding_mode=eff_enc,
        stages=[stage],
    )
    # Remove any cleaned files from remaining entries too
    cleaned_set = {normalize_rel_path(p) for p in ((stage.get("details") or {}).get("cleaned") or [])}
    if cleaned_set:
        keep_dist = [e for e in keep_dist if normalize_rel_path(str(e.get("path") or "")) not in cleaned_set]
        keep_art = [e for e in keep_art if normalize_rel_path(str(e.get("path") or "")) not in cleaned_set]

    # When deliverables refreshes, sync the active encoding_mode and leave src_hashes verified;
    # for a specific stage, only update src_hashes owned by that stage.
    merged_src = dict(data.get("src_hashes") or {})
    cur_src = collect_src_hashes(ws_root, paths)
    if stage_name == "sql":
        sql_prefix = normalize_rel_path(paths["sql_src_dir"]).rstrip("/") + "/"
        merged_src = {k: v for k, v in merged_src.items() if not k.startswith(sql_prefix)}
        for k, v in cur_src.items():
            if k.startswith(sql_prefix):
                merged_src[k] = v
        if encoding_mode:
            data["encoding_mode"] = encoding_mode
    elif stage_name == "ppt":
        deck_rel = normalize_rel_path(paths["ppt_deck_file"])
        if deck_rel in cur_src:
            merged_src[deck_rel] = cur_src[deck_rel]
        else:
            merged_src.pop(deck_rel, None)
        deck_fp = ws_root / deck_rel
        if deck_fp.is_file():
            for dep_rel in extract_ppt_image_deps(ws_root, deck_fp).deps:
                norm_dep = normalize_rel_path(dep_rel)
                if norm_dep in cur_src:
                    merged_src[norm_dep] = cur_src[norm_dep]
    elif stage_name == "typst":
        tables_prefix = normalize_rel_path(paths["tables_dir"]).rstrip("/") + "/"
        for key in ("report_dir", "ppt_dir"):
            prefix = normalize_rel_path(paths[key]).rstrip("/") + "/"
            merged_src = {
                k: v
                for k, v in merged_src.items()
                if not (k.startswith(prefix) and not k.startswith(tables_prefix) and k.lower().endswith(".typ"))
            }
            for k, v in cur_src.items():
                if k.startswith(prefix) and not k.startswith(tables_prefix) and k.lower().endswith(".typ"):
                    merged_src[k] = v
            for top_typ in list_top_typ_files(ws_root / paths[key]):
                for dep_rel in extract_typst_deps(ws_root, top_typ).deps:
                    norm_dep = normalize_rel_path(dep_rel)
                    if norm_dep in cur_src:
                        merged_src[norm_dep] = cur_src[norm_dep]
    elif stage_name == "diagrams":
        # P2-06 / T41: refresh ALL diagram spec hashes including external *_bundle.json files
        diag_specs = discover_diagram_specs(ws_root, paths)
        prefixes = tuple(normalize_rel_path(paths[k]).rstrip("/") + "/" for k in ("tfd_dir", "dfd_dir", "er_dir"))
        ext_bundle_rels = {
            normalize_rel_path(Path(paths[f"{m}_dir"]).parent / f"{m}_bundle.json")
            for m in ("tfd", "dfd", "er")
        }
        cur_diag_rels = set(diag_specs.all_rel_paths(ws_root))
        merged_src = {
            k: v
            for k, v in merged_src.items()
            if not (k.startswith(prefixes) or k in ext_bundle_rels)
        }
        for rel in sorted(cur_diag_rels):
            if rel in cur_src:
                merged_src[rel] = cur_src[rel]
    elif stage_name == "tables":
        for key in ("dd_file", "relations_file"):
            rel = normalize_rel_path(paths[key])
            if rel in cur_src:
                merged_src[rel] = cur_src[rel]
            else:
                merged_src.pop(rel, None)

    data["build_id"] = build_id
    data["built_at"] = utc_now()
    data["deliverables_dir"] = paths["deliverables_dir"]
    data["src_hashes"] = merged_src
    data["dist_files"] = keep_dist + new_payload["dist_files"]
    data["artifacts"] = keep_art + new_payload["artifacts"]
    save_manifest_atomic(bm_path, data, validate=True)
    return data


def build_manifest_payload(
    ws_dir: Path,
    paths: dict[str, str],
    oracle_cfg: dict[str, str],
    *,
    build_id: str,
    encoding_mode: str,
    stages: list[dict[str, Any]],
    config: CourseConfig | None = None,
    frozen_hashes: Mapping[str, str] | None = None,
    path_overrides: Mapping[str, Path] | None = None,
) -> dict[str, Any]:
    """Construct a schema-valid ``build_manifest.json`` payload using frozen output hashes (P0-03)."""
    ws_root = ws_dir.resolve()
    src_hashes = collect_src_hashes(ws_root, paths)
    course_cfg_sha = compute_course_config_sha256(config)
    ppt_asset_src_map = {
        dst.resolve().relative_to(ws_root).as_posix(): src
        for src, dst in discover_ppt_asset_png_mappings(ws_root, paths)
    }

    effective_frozen = collect_frozen_hashes(stages)
    if frozen_hashes:
        for k, v in frozen_hashes.items():
            norm_k = normalize_rel_path(str(k))
            if norm_k and isinstance(v, str) and v.strip():
                effective_frozen[norm_k] = v.strip().lower()

    dist_files: list[dict[str, Any]] = []
    artifacts: list[dict[str, Any]] = []
    seen_paths: set[str] = set()

    for st in stages:
        stage_name = str(st.get("stage") or "")
        details = st.get("details") or {}
        prov_map = details.get("provenance") if isinstance(details.get("provenance"), Mapping) else {}
        for rel_str in details.get("emitted") or []:
            norm = normalize_rel_path(rel_str)
            if norm in seen_paths:
                continue
            override_fp = path_overrides.get(norm) if path_overrides and norm in path_overrides else None
            fp = override_fp if override_fp is not None else (ws_root / norm)
            if not fp.is_file() or fp.is_symlink():
                if norm in effective_frozen:
                    raise OutputChangedDuringBuildError(
                        f"OUTPUT_CHANGED_DURING_BUILD: produced output '{norm}' is missing before manifest commit",
                        removed=[norm],
                    )
                continue
            seen_paths.add(norm)
            enc = "utf-8"
            if stage_name == "sql" or norm.lower().endswith((".sql", ".bat")):
                enc = detect_sql_encoding_for_file(Path(norm), encoding_mode)

            prov = prov_map.get(norm) if isinstance(prov_map, Mapping) else None
            producer = str(prov.get("producer") or stage_name) if isinstance(prov, Mapping) else stage_name
            inputs = prov.get("inputs") if isinstance(prov, Mapping) else None
            origin = str(prov.get("origin") or "generated") if isinstance(prov, Mapping) else "generated"

            actual_sha = sha256_file(fp)
            if norm in effective_frozen:
                frozen_sha = effective_frozen[norm]
                if actual_sha.lower() != frozen_sha.lower():
                    raise OutputChangedDuringBuildError(
                        f"OUTPUT_CHANGED_DURING_BUILD: produced output '{norm}' changed before manifest commit "
                        f"(frozen {frozen_sha[:12]}..., disk {actual_sha[:12]}...)",
                        modified=[norm],
                    )
                entry_sha = frozen_sha
            else:
                entry_sha = actual_sha

            if override_fp is not None:
                entry: dict[str, Any] = {
                    "path": norm,
                    "sha256": entry_sha,
                    "size": fp.stat().st_size,
                    "origin": origin,
                }
                if stage_name:
                    entry["stage"] = stage_name
                if enc:
                    entry["encoding"] = enc
                if producer:
                    entry["producer"] = producer
                if inputs is not None:
                    norm_inputs: list[str] = []
                    input_hashes: dict[str, str] = {}
                    for item in inputs:
                        inp_rel = normalize_rel_path(item)
                        norm_inputs.append(inp_rel)
                        inp_fp = ws_root / inp_rel
                        if inp_fp.is_file():
                            input_hashes[inp_rel] = (
                                effective_frozen[inp_rel]
                                if inp_rel in effective_frozen
                                else sha256_file(inp_fp)
                            )
                    entry["inputs"] = norm_inputs
                    if input_hashes:
                        entry["input_hashes"] = input_hashes
            else:
                entry = build_artifact_entry(
                    ws_root,
                    norm,
                    stage=stage_name,
                    encoding=enc,
                    producer=producer,
                    inputs=inputs,
                    origin=origin,
                )
                entry["sha256"] = entry_sha
            if stage_name == "ppt" and norm.lower().endswith(".png"):
                src_svg = ppt_asset_src_map.get(norm)
                if src_svg is not None and src_svg.is_file():
                    entry["source_svg_sha256"] = sha256_file(src_svg)
            dist_files.append(entry)
            art_entry = {k: v for k, v in entry.items() if k != "source_svg_sha256"}
            artifacts.append(art_entry)

    return {
        "schema_version": MANIFEST_VERSION,
        "build_id": build_id,
        "deliverables_dir": paths["deliverables_dir"],
        "encoding_mode": encoding_mode,
        "built_at": utc_now(),
        "service": oracle_cfg["service"],
        "dmp_file": oracle_cfg["dmp_file"],
        "course_config_sha256": course_cfg_sha,
        "src_hashes": src_hashes,
        "dist_files": dist_files,
        "artifacts": artifacts,
    }


def merge_stage_into_existing_manifest(
    ws_dir: Path,
    paths: dict[str, str],
    oracle_cfg: dict[str, str],
    *,
    build_id: str,
    stage: dict[str, Any],
    encoding_mode: str | None = None,
    build_only: bool = False,
    frozen_hashes: Mapping[str, str] | None = None,
    path_overrides: Mapping[str, Path] | None = None,
) -> dict[str, Any] | None:
    """Incrementally update an existing valid ``build_manifest.json`` for a single stage."""
    ws_root = ws_dir.resolve()
    bm_path = ws_root / BUILD_MANIFEST_NAME
    bm_res = load_manifest_strict(bm_path)
    if bm_res.status is not Status.PASS or bm_res.data is None:
        return None

    data = dict(bm_res.data)
    stage_name = str(stage.get("stage") or "")
    eff_enc = encoding_mode or str(data.get("encoding_mode") or "both")

    keep_dist = [
        e for e in (data.get("dist_files") or [])
        if isinstance(e, dict) and str(e.get("stage") or "") != stage_name
    ]
    keep_art = [
        e for e in (data.get("artifacts") or [])
        if isinstance(e, dict) and str(e.get("stage") or "") != stage_name
    ]
    new_payload = build_manifest_payload(
        ws_root,
        paths,
        oracle_cfg,
        build_id=build_id,
        encoding_mode=eff_enc,
        stages=[stage],
        frozen_hashes=frozen_hashes,
        path_overrides=path_overrides,
    )
    # Remove any cleaned files from remaining entries too
    cleaned_set = {normalize_rel_path(p) for p in ((stage.get("details") or {}).get("cleaned") or [])}
    if cleaned_set:
        keep_dist = [e for e in keep_dist if normalize_rel_path(str(e.get("path") or "")) not in cleaned_set]
        keep_art = [e for e in keep_art if normalize_rel_path(str(e.get("path") or "")) not in cleaned_set]

    # When deliverables refreshes, sync the active encoding_mode and leave src_hashes verified;
    # for a specific stage, only update src_hashes owned by that stage.
    merged_src = dict(data.get("src_hashes") or {})
    cur_src = collect_src_hashes(ws_root, paths)
    if stage_name == "sql":
        sql_prefix = normalize_rel_path(paths["sql_src_dir"]).rstrip("/") + "/"
        merged_src = {k: v for k, v in merged_src.items() if not k.startswith(sql_prefix)}
        for k, v in cur_src.items():
            if k.startswith(sql_prefix):
                merged_src[k] = v
        if encoding_mode:
            data["encoding_mode"] = encoding_mode
    elif stage_name == "ppt":
        deck_rel = normalize_rel_path(paths["ppt_deck_file"])
        if deck_rel in cur_src:
            merged_src[deck_rel] = cur_src[deck_rel]
        else:
            merged_src.pop(deck_rel, None)
        deck_fp = ws_root / deck_rel
        if deck_fp.is_file():
            for dep_rel in extract_ppt_image_deps(ws_root, deck_fp).deps:
                norm_dep = normalize_rel_path(dep_rel)
                if norm_dep in cur_src:
                    merged_src[norm_dep] = cur_src[norm_dep]
    elif stage_name == "typst":
        tables_prefix = normalize_rel_path(paths["tables_dir"]).rstrip("/") + "/"
        for key in ("report_dir", "ppt_dir"):
            prefix = normalize_rel_path(paths[key]).rstrip("/") + "/"
            merged_src = {
                k: v
                for k, v in merged_src.items()
                if not (k.startswith(prefix) and not k.startswith(tables_prefix) and k.lower().endswith(".typ"))
            }
            for k, v in cur_src.items():
                if k.startswith(prefix) and not k.startswith(tables_prefix) and k.lower().endswith(".typ"):
                    merged_src[k] = v
            for top_typ in list_top_typ_files(ws_root / paths[key]):
                for dep_rel in extract_typst_deps(ws_root, top_typ).deps:
                    norm_dep = normalize_rel_path(dep_rel)
                    if norm_dep in cur_src:
                        merged_src[norm_dep] = cur_src[norm_dep]
    elif stage_name == "diagrams":
        # P2-06 / T41: refresh ALL diagram spec hashes including external *_bundle.json files
        diag_specs = discover_diagram_specs(ws_root, paths)
        prefixes = tuple(normalize_rel_path(paths[k]).rstrip("/") + "/" for k in ("tfd_dir", "dfd_dir", "er_dir"))
        ext_bundle_rels = {
            normalize_rel_path(Path(paths[f"{m}_dir"]).parent / f"{m}_bundle.json")
            for m in ("tfd", "dfd", "er")
        }
        cur_diag_rels = set(diag_specs.all_rel_paths(ws_root))
        merged_src = {
            k: v
            for k, v in merged_src.items()
            if not (k.startswith(prefixes) or k in ext_bundle_rels)
        }
        for rel in sorted(cur_diag_rels):
            if rel in cur_src:
                merged_src[rel] = cur_src[rel]
    elif stage_name == "tables":
        for key in ("dd_file", "relations_file"):
            rel = normalize_rel_path(paths[key])
            if rel in cur_src:
                merged_src[rel] = cur_src[rel]
            else:
                merged_src.pop(rel, None)

    data["build_id"] = build_id
    data["built_at"] = utc_now()
    data["deliverables_dir"] = paths["deliverables_dir"]
    data["src_hashes"] = merged_src
    data["dist_files"] = keep_dist + new_payload["dist_files"]
    data["artifacts"] = keep_art + new_payload["artifacts"]
    if not build_only:
        save_manifest_atomic(bm_path, data, validate=True)
    return data


def _build_deliverables_path_overrides(commit: DeliverablesCommit) -> dict[str, Path]:
    """Map ``交付成品/<rel>`` to ``staging_dir/<rel>`` prior to atomic directory swap."""
    if commit.staging_dir is None or not commit.staging_dir.is_dir():
        return {}
    overrides: dict[str, Path] = {}
    prefix = normalize_rel_path(commit.deliv_rel).rstrip("/")
    for rel_within in commit.staging_hashes:
        norm_within = normalize_rel_path(rel_within)
        overrides[normalize_rel_path(f"{prefix}/{norm_within}")] = commit.staging_dir / norm_within
    return overrides


def _abort_wal(commit: DeliverablesCommit, state: WalState) -> None:
    if commit.wal_record is not None:
        try:
            transition_transaction_state(commit.ws_root, commit.wal_record, state)
        except Exception:
            pass
    commit._safe_discard_pending_manifest()
    if commit.wal_record is not None:
        try:
            clear_transaction_log(commit.ws_root)
        except Exception:
            pass
        commit.wal_record = None


def commit_deliverables_and_manifest(
    commit: DeliverablesCommit,
    manifest_payload_or_builder: dict[str, Any] | Any,
    manifest_path: Path,
) -> tuple[bool, str]:
    """Atomically swap deliverables and commit ``build_manifest.json`` with WAL durability.

    Sets ``commit.transaction_state`` explicitly to one of:
      - ``COMMITTED``: deliverables + manifest committed and backup removed.
      - ``COMMITTED_WITH_BACKUP``: deliverables + manifest committed, backup retained due to unmanaged entries (T78).
      - ``ABORTED``: pre-commit conflict/TOCTOU or error; previous deliverables preserved/restored.
      - ``ROLLBACK_FAILED``: rollback itself failed; operator intervention required.
    """
    build_id = commit.build_id or new_build_id("build")
    prev_manifest_sha = (
        sha256_file(manifest_path) if manifest_path.is_file() and not manifest_path.is_symlink() else None
    )

    # P0-03: Check frozen producer hashes BEFORE creating PREPARED or touching deliverables.
    pre_frozen_conflict = detect_output_conflict_stage(
        commit.ws_root, commit.producer_frozen_hashes, phase="pre_swap"
    )
    if pre_frozen_conflict is not None:
        commit._safe_discard_staging()
        commit._safe_discard_pending_manifest()
        commit.transaction_state = TransactionState.ABORTED
        return False, pre_frozen_conflict["summary"]

    # Step 1 (WAL PREPARED): Persist candidate manifest (if already built) and WAL log.
    pending_path = commit.pending_manifest_path
    if not callable(manifest_payload_or_builder) and pending_path is not None:
        try:
            save_manifest_atomic(pending_path, manifest_payload_or_builder, validate=True)
        except Exception as exc:
            commit._safe_discard_staging()
            commit._safe_discard_pending_manifest()
            commit.transaction_state = TransactionState.ABORTED
            return False, f"Manifest preparation failed: {exc}"

    staging_snap = (
        commit.staging_hashes
        if commit.staging_hashes
        else (
            snapshot_directory_hashes(commit.ws_root, commit.staging_dir)
            if commit.staging_dir is not None and commit.staging_dir.exists()
            else {}
        )
    )
    commit.staging_hashes = staging_snap
    wal_rec = create_transaction_record(
        build_id=build_id,
        deliverables_dir=commit.deliv_rel,
        staging_dir=commit.staging_dir,
        backup_dir=commit.prev_dir if commit.had_old else None,
        pending_manifest_path=(
            pending_path if (pending_path is not None and pending_path.exists()) else None
        ),
        manifest_path=manifest_path,
        deliv_before_hashes=commit.deliv_before,
        staging_hashes=staging_snap,
        prev_manifest_sha256=prev_manifest_sha,
        state=WalState.PREPARED,
        ws_root=commit.ws_root,
    )
    write_transaction_log(commit.ws_root, wal_rec)
    commit.wal_record = wal_rec

    # Step 2 (Swap + WAL SWAPPED + backup tamper check).
    try:
        commit.perform_swap()
    except DeliverablesConflictError as exc:
        _abort_wal(commit, WalState.ROLLED_BACK if exc.phase != "pre_swap" else WalState.ABORTED)
        commit.transaction_state = TransactionState.ABORTED
        return False, str(exc)
    except DeliverablesRollbackFailedError as exc:
        commit.transaction_state = TransactionState.ROLLBACK_FAILED
        return False, str(exc)
    except Exception as exc:
        try:
            commit.rollback()
        except DeliverablesRollbackFailedError as rb_exc:
            commit.transaction_state = TransactionState.ROLLBACK_FAILED
            return False, f"Deliverables swap failed ({exc}); rollback failed: {rb_exc}"
        _abort_wal(commit, WalState.ABORTED)
        commit.transaction_state = TransactionState.ABORTED
        return False, f"Deliverables swap failed: {exc}"

    # Step 3 (Verify frozen hashes + backup unchanged + save manifest -> WAL MANIFEST_COMMITTED).
    try:
        post_swap_conflict = detect_output_conflict_stage(
            commit.ws_root, commit.frozen_hashes, phase="pre_manifest_commit"
        )
        if post_swap_conflict is not None:
            raise OutputChangedDuringBuildError(
                post_swap_conflict["summary"],
                modified=list((post_swap_conflict.get("details") or {}).get("modified") or []),
                removed=list((post_swap_conflict.get("details") or {}).get("removed") or []),
            )
        payload = manifest_payload_or_builder() if callable(manifest_payload_or_builder) else manifest_payload_or_builder
        commit.verify_backup_unchanged(phase="pre_manifest_commit")
        final_conflict = detect_output_conflict_stage(
            commit.ws_root, commit.frozen_hashes, phase="pre_manifest_commit"
        )
        if final_conflict is not None:
            raise OutputChangedDuringBuildError(
                final_conflict["summary"],
                modified=list((final_conflict.get("details") or {}).get("modified") or []),
                removed=list((final_conflict.get("details") or {}).get("removed") or []),
            )
        save_manifest_atomic(manifest_path, payload, validate=True)
        new_manifest_sha = sha256_file(manifest_path)
        if commit.wal_record is not None:
            commit.wal_record = transition_transaction_state(
                commit.ws_root,
                commit.wal_record,
                WalState.MANIFEST_COMMITTED,
                new_manifest_sha256=new_manifest_sha,
            )
    except OutputChangedDuringBuildError as exc:
        try:
            commit.rollback()
        except DeliverablesRollbackFailedError as rb_exc:
            commit.transaction_state = TransactionState.ROLLBACK_FAILED
            return False, f"{exc}; rollback failed: {rb_exc}"
        _abort_wal(commit, WalState.ROLLED_BACK)
        commit.transaction_state = TransactionState.ABORTED
        return False, str(exc)
    except DeliverablesConflictError as exc:
        _abort_wal(commit, WalState.ROLLED_BACK)
        commit.transaction_state = TransactionState.ABORTED
        return False, str(exc)
    except DeliverablesRollbackFailedError as exc:
        commit.transaction_state = TransactionState.ROLLBACK_FAILED
        return False, str(exc)
    except Exception as exc:
        try:
            commit.rollback()
        except DeliverablesRollbackFailedError as rb_exc:
            commit.transaction_state = TransactionState.ROLLBACK_FAILED
            return False, f"Manifest commit failed ({exc}); rollback failed: {rb_exc}"
        _abort_wal(commit, WalState.ROLLED_BACK)
        commit.transaction_state = TransactionState.ABORTED
        return False, f"Manifest commit failed (deliverables rolled back): {exc}"

    # Step 4 (Cleanup backup & pending manifest -> WAL CLEANED -> clear_transaction_log).
    try:
        commit.finalize_cleanup()
    except WorkspaceSecurityError as exc:
        commit._safe_discard_pending_manifest()
        if commit.wal_record is not None:
            try:
                clear_transaction_log(commit.ws_root)
            except Exception:
                pass
            commit.wal_record = None
        commit.transaction_state = TransactionState.COMMITTED_WITH_BACKUP
        commit.backup_retained = commit.prev_dir
        backup_label = (
            normalize_rel_path(commit.prev_dir.resolve().relative_to(commit.ws_root).as_posix())
            if commit.prev_dir is not None and is_inside(commit.prev_dir, commit.ws_root)
            else str(commit.prev_dir)
        )
        return (
            True,
            f"Committed deliverables and manifest, but retained backup directory '{backup_label}' because unmanaged entries were preserved: {exc}",
        )

    if commit.wal_record is not None:
        transition_transaction_state(commit.ws_root, commit.wal_record, WalState.CLEANED)
        clear_transaction_log(commit.ws_root)
        commit.wal_record = None
    commit.transaction_state = TransactionState.COMMITTED
    return True, ""


def finalize_deliverables_commit(
    commit: DeliverablesCommit,
    ws_dir: Path,
    paths: dict[str, str],
    oracle_cfg: dict[str, str],
    *,
    build_id: str,
    encoding_mode: str,
    only: str,
    prior_stages_list: list[dict[str, Any]],
    config: CourseConfig | None = None,
) -> tuple[dict[str, Any], bool, str | None]:
    """Commit staged deliverables (for ``all`` or ``--only deliverables``) via WAL protocol.

    Returns ``(updated_stage, manifest_written, transaction_state_value)``.
    """
    st = commit.stage
    commit.build_id = commit.build_id or build_id
    bm_path = ws_dir / BUILD_MANIFEST_NAME
    overrides = _build_deliverables_path_overrides(commit)

    try:
        if only == "all":
            candidate_payload = build_manifest_payload(
                ws_dir,
                paths,
                oracle_cfg,
                build_id=build_id,
                encoding_mode=encoding_mode,
                stages=prior_stages_list + [st],
                config=config,
                frozen_hashes=commit.frozen_hashes,
                path_overrides=overrides,
            )
        else:
            candidate_payload = merge_stage_into_existing_manifest(
                ws_dir,
                paths,
                oracle_cfg,
                build_id=build_id,
                stage=st,
                build_only=True,
                frozen_hashes=commit.frozen_hashes,
                path_overrides=overrides,
            )
    except OutputChangedDuringBuildError as exc:
        cleanup_commit_staging(commit, ws_dir)
        tx_val = TransactionState.ABORTED.value
        return (
            stage_result(
                "deliverables",
                Status.CONFLICT,
                str(exc),
                details={
                    "reason": "OUTPUT_CHANGED_DURING_BUILD",
                    "modified": exc.modified,
                    "removed": exc.removed,
                    "changed": exc.changed,
                    "transaction_state": tx_val,
                    "preserved_previous": True,
                },
            ),
            False,
            tx_val,
        )

    if candidate_payload is None:
        cleanup_commit_staging(commit, ws_dir)
        tx_val = TransactionState.ABORTED.value
        return (
            stage_result(
                "deliverables",
                Status.FAIL,
                f"Cannot commit deliverables: {BUILD_MANIFEST_NAME} missing or invalid",
                details={"transaction_state": tx_val, "preserved_previous": True},
            ),
            False,
            tx_val,
        )

    ok_commit, commit_msg = commit_deliverables_and_manifest(
        commit,
        candidate_payload,
        bm_path,
    )
    tx_val = commit.transaction_state.value if commit.transaction_state else None
    if ok_commit:
        det = dict(st.get("details") or {})
        det["transaction_state"] = tx_val
        if commit.backup_retained is not None:
            det["backup_dir"] = str(commit.backup_retained)
            return (
                stage_result("deliverables", Status.PASS, f"{st['summary']} [{tx_val}]", details=det, output=commit_msg),
                True,
                tx_val,
            )
        st["details"] = det
        return st, True, tx_val

    is_conflict = (
        commit.transaction_state is TransactionState.ABORTED
        and (
            "changed during" in commit_msg
            or "changed before" in commit_msg
            or "OUTPUT_CHANGED_DURING_BUILD" in commit_msg
        )
    )
    err_status = Status.CONFLICT if is_conflict else Status.FAIL
    det_err: dict[str, Any] = {
        "transaction_state": tx_val,
        "preserved_previous": commit.transaction_state is TransactionState.ABORTED,
    }
    if "OUTPUT_CHANGED_DURING_BUILD" in commit_msg:
        det_err["reason"] = "OUTPUT_CHANGED_DURING_BUILD"
    return (
        stage_result("deliverables", err_status, commit_msg, details=det_err),
        False,
        tx_val,
    )


def seed_sample_sql(sql_src_dir: Path, service: str, dmp_file: str) -> list[str]:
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

    data_lines = ["-- 02_data.sql: 玩具进销存管理系统示例数据（每表 10 条）", "SET DEFINE OFF;", ""]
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
        "02_data.sql": "\n".join(data_lines),
        "03_objects.sql": objects_sql,
        "04_verify.sql": verify_sql,
    }
    copied: list[str] = []
    for name, content in files.items():
        dst = sql_src_dir / name
        write_text_utf8(dst, content)
        copied.append(str(dst.relative_to(sql_src_dir.parent.parent).as_posix()))
    return copied
