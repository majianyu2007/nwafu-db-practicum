"""Unified artifact lifecycle, safe deletion guards, delivery decisions, and diagram spec discovery.

Single authoritative source of truth for:
1. P0-01 Safe deletion of previously generated artifacts (all 5 strict conditions).
2. P0-02 Deliverable directory write-boundary enforcement (builders may never touch ``交付成品/``).
3. P1-03 Unified stage delivery decision table (PASS / SKIPPED / imported / FAIL).
4. P2-05/P2-06 Unified diagram spec discovery covering ``specs/{tfd,dfd,er}/*.json`` and
   external bundles ``specs/{tfd,dfd,er}_bundle.json``.
5. T43 Course config SHA-256 helper.
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import sys
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .course_config import CourseConfig, load_course_config
from .io_utils import read_text_utf8
from .manifest import ManifestLoadResult, load_manifest_strict, sha256_file, validate_manifest_data
from .status import Status, coerce_status
from .workspace import (
    MANAGED_MARKER,
    WorkspaceSecurityError,
    ensure_within_workspace,
    normalize_rel_path,
)

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
_JSON_SCHEMA_MOD_PATH = REPO_ROOT / "scripts" / "qa" / "json_schema.py"
_JSON_SCHEMA_CACHE: Any = None

DEFAULT_SPEC_DIRS: dict[str, str] = {
    "tfd_dir": "specs/tfd",
    "dfd_dir": "specs/dfd",
    "er_dir": "specs/er",
}

DIAGRAM_MODES: tuple[str, ...] = ("tfd", "dfd", "er")

# Stage delivery decisions (P1-03)
DECISION_DELIVER_FRESH = "DELIVER_FRESH"
DECISION_DELIVER_IMPORTED = "DELIVER_IMPORTED"
DECISION_SKIP_NO_DELIVERY = "SKIP_NO_DELIVERY"
DECISION_BLOCK_COMMIT = "BLOCK_COMMIT"


def _load_json_schema_mod() -> Any:
    global _JSON_SCHEMA_CACHE
    if _JSON_SCHEMA_CACHE is not None:
        return _JSON_SCHEMA_CACHE
    spec = importlib.util.spec_from_file_location("_nwafu_qa_json_schema_lifecycle", _JSON_SCHEMA_MOD_PATH)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Unable to load json_schema module: {_JSON_SCHEMA_MOD_PATH}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    _JSON_SCHEMA_CACHE = mod
    return mod


def _norm_rel(path: str | Path) -> str:
    return normalize_rel_path(path)


def is_inside_deliverables(rel_path: str | Path, deliverables_dir: str | Path) -> bool:
    """Return True if ``rel_path`` equals or resides inside ``deliverables_dir``."""
    rel = _norm_rel(rel_path).rstrip("/")
    deliv = _norm_rel(deliverables_dir).rstrip("/")
    if not deliv:
        return False
    return rel == deliv or rel.startswith(deliv + "/")


def compute_course_config_sha256(config: CourseConfig | None = None) -> str:
    """Return SHA-256 hex digest of the active ``course.yaml`` file."""
    cfg = config if config is not None else load_course_config()
    if cfg.source_path is None or not cfg.source_path.is_file():
        raise FileNotFoundError(f"Course config file not found: {cfg.source_path}")
    return sha256_file(cfg.source_path)


def collect_manifest_entries(manifest_data: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    """Merge ``dist_files`` and ``artifacts`` entries keyed by normalized POSIX relative path."""
    merged: dict[str, dict[str, Any]] = {}

    dist_files = manifest_data.get("dist_files")
    if isinstance(dist_files, list):
        for item in dist_files:
            if not isinstance(item, dict) or not item.get("path"):
                continue
            rel = _norm_rel(str(item["path"]))
            entry = dict(item)
            entry["path"] = rel
            merged[rel] = entry
    elif isinstance(dist_files, dict):
        for key, item in dist_files.items():
            if not isinstance(item, dict):
                continue
            rel = _norm_rel(str(key))
            entry = dict(item)
            entry["path"] = rel
            merged[rel] = entry

    artifacts = manifest_data.get("artifacts")
    if isinstance(artifacts, list):
        for item in artifacts:
            if not isinstance(item, dict) or not item.get("path"):
                continue
            rel = _norm_rel(str(item["path"]))
            if rel in merged:
                merged[rel].update(item)
                merged[rel]["path"] = rel
            else:
                entry = dict(item)
                entry["path"] = rel
                merged[rel] = entry

    return merged


def _resolve_valid_manifest(
    prev_manifest: ManifestLoadResult | Mapping[str, Any] | Path | str | None,
) -> tuple[Mapping[str, Any] | None, str, str]:
    """Validate historical ``build_manifest.json`` input.

    Returns ``(data_or_None, error_code, error_reason)``.
    """
    if prev_manifest is None:
        return None, "MANIFEST_MISSING", "Historical build_manifest.json is missing"
    if isinstance(prev_manifest, (Path, str)):
        res = load_manifest_strict(prev_manifest)
        if res.status is Status.MISSING:
            return None, "MANIFEST_MISSING", res.reason or "Historical build_manifest.json is missing"
        if res.status is not Status.PASS or res.data is None:
            return None, "MANIFEST_INVALID", res.reason or "Historical build_manifest.json is corrupt or invalid"
        return res.data, "", ""
    if isinstance(prev_manifest, ManifestLoadResult):
        if prev_manifest.status is Status.MISSING:
            return None, "MANIFEST_MISSING", prev_manifest.reason or "Historical build_manifest.json is missing"
        if prev_manifest.status is not Status.PASS or prev_manifest.data is None:
            return None, "MANIFEST_INVALID", prev_manifest.reason or "Historical build_manifest.json is corrupt or invalid"
        return prev_manifest.data, "", ""
    if isinstance(prev_manifest, Mapping):
        errors = validate_manifest_data(dict(prev_manifest))
        if errors:
            return None, "MANIFEST_INVALID", f"Historical build_manifest.json failed schema validation: {errors[0]}"
        return prev_manifest, "", ""
    return None, "MANIFEST_INVALID", f"Unsupported manifest object type: {type(prev_manifest).__name__}"


@dataclass(frozen=True)
class RemovalDecision:
    """Outcome of evaluating whether a historical file may be safely removed."""

    allowed: bool
    code: str
    reason: str
    entry: dict[str, Any] | None = None


@dataclass(frozen=True)
class WriteDecision:
    """Outcome of evaluating whether a target file may be safely written/overwritten."""

    allowed: bool
    status: Status
    reason: str
    message: str = ""
    path: str = ""
    entry: dict[str, Any] | None = None


@dataclass(frozen=True)
class DirectoryReplaceDecision:
    """Outcome of evaluating whether a managed directory may be safely replaced."""

    allowed: bool
    status: Status
    reason: str
    message: str = ""
    extra_files: list[str] = field(default_factory=list)
    modified_files: list[str] = field(default_factory=list)
    untracked_files: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class GlobalErSelection:
    """Authoritative global E-R spec selection result (P1-04)."""

    path: Path | None
    rel_path: str | None
    source: str
    reason: str
    candidates: list[str] = field(default_factory=list)

    def __bool__(self) -> bool:
        return self.path is not None


@dataclass(frozen=True)
class IndirectDepsResult:
    """Extracted indirect file dependencies for PPT decks or Typst reports (P1-06)."""

    deps: list[str] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.missing and not self.errors


def _input_exists_in_workspace(ws_root: Path, inp_rel: str) -> bool:
    try:
        fp = ensure_within_workspace(inp_rel, ws_root, allow_root=False)
    except WorkspaceSecurityError:
        return True  # Conservative: refuse deletion if input path is invalid/ambiguous
    return fp.exists()


def assess_generated_removal(
    ws_root: str | Path,
    rel_path: str | Path,
    prev_manifest: ManifestLoadResult | Mapping[str, Any] | Path | str | None,
    *,
    primary_inputs: Iterable[str | Path] | None = None,
) -> RemovalDecision:
    """Strictly evaluate all 5 P0-01 conditions before allowing deletion of an old output.

    All 5 conditions MUST hold simultaneously:
      1) Historical ``build_manifest.json`` exists and is schema-valid.
      2) ``rel_path`` is explicitly registered in that historical manifest.
      3) ``entry.get("origin") == "generated"``.
      4) Current file exists as a regular non-symlink inside ``ws_root`` and its
         SHA-256 equals ``entry["sha256"]`` (detecting any user manual edit).
      5) Its recorded ``inputs`` source file(s) have genuinely been deleted.
    """
    root = Path(ws_root).expanduser().resolve()
    rel = _norm_rel(rel_path)

    # Condition 1: Valid historical manifest
    data, m_code, m_reason = _resolve_valid_manifest(prev_manifest)
    if data is None:
        return RemovalDecision(False, m_code, f"Preserved '{rel}': {m_reason}")

    # Condition 2: Registered in historical manifest
    entries = collect_manifest_entries(data)
    entry = entries.get(rel)
    if entry is None:
        return RemovalDecision(
            False,
            "UNREGISTERED",
            f"Preserved '{rel}': not registered in historical build_manifest.json",
        )

    # Condition 3: Explicitly marked as tool-generated
    origin = str(entry.get("origin") or "").strip().lower()
    if origin != "generated":
        return RemovalDecision(
            False,
            "NOT_GENERATED",
            f"Preserved '{rel}': origin is '{origin or 'unspecified'}', not 'generated'",
            entry=entry,
        )

    # Condition 4: Regular file inside workspace & unmodified SHA-256
    try:
        raw_fp = root / rel
        if raw_fp.is_symlink():
            return RemovalDecision(
                False,
                "SYMLINK_REJECTED",
                f"Preserved '{rel}': path is a symlink",
                entry=entry,
            )
        fp = ensure_within_workspace(rel, root, allow_root=False)
    except WorkspaceSecurityError as exc:
        return RemovalDecision(False, "PATH_ESCAPE", f"Preserved '{rel}': {exc}", entry=entry)

    if not fp.exists() or not fp.is_file():
        return RemovalDecision(False, "FILE_MISSING", f"Skipped '{rel}': file does not exist", entry=entry)

    expected_sha = entry.get("sha256")
    if not isinstance(expected_sha, str) or not expected_sha.strip():
        return RemovalDecision(
            False,
            "MISSING_RECORDED_SHA256",
            f"Preserved '{rel}': historical manifest entry lacks recorded SHA-256",
            entry=entry,
        )

    actual_sha = sha256_file(fp)
    if actual_sha.lower() != expected_sha.strip().lower():
        return RemovalDecision(
            False,
            "USER_MODIFIED",
            f"Conflict: preserved user-modified '{rel}' (SHA-256 differs from build_manifest.json)",
            entry=entry,
        )

    # Condition 5: Recorded source inputs have genuinely been deleted
    raw_inputs = entry.get("inputs")
    if not isinstance(raw_inputs, list) or not raw_inputs:
        return RemovalDecision(
            False,
            "MISSING_INPUT_PROVENANCE",
            f"Preserved '{rel}': historical manifest entry lacks recorded inputs provenance",
            entry=entry,
        )

    norm_inputs = [_norm_rel(str(i)) for i in raw_inputs if str(i).strip()]
    if not norm_inputs:
        return RemovalDecision(
            False,
            "MISSING_INPUT_PROVENANCE",
            f"Preserved '{rel}': historical manifest entry has empty inputs list",
            entry=entry,
        )

    if primary_inputs is not None:
        check_inputs = [_norm_rel(p) for p in primary_inputs if str(p).strip()]
        if not check_inputs:
            return RemovalDecision(
                False,
                "INPUT_STILL_EXISTS",
                f"Preserved '{rel}': no deleted primary input specified",
                entry=entry,
            )
        # Ensure specified primary inputs are actually recorded inputs for this artifact
        input_set = set(norm_inputs)
        if not all(ci in input_set for ci in check_inputs):
            return RemovalDecision(
                False,
                "INPUT_MISMATCH",
                f"Preserved '{rel}': primary input mismatch against recorded provenance",
                entry=entry,
            )
    else:
        producer = str(entry.get("producer") or "")
        if producer == "build_pptx.py" and len(norm_inputs) > 1:
            # Exclude auxiliary specs/project_facts.json when a deck input is recorded
            non_facts = [i for i in norm_inputs if not i.lower().endswith("project_facts.json")]
            check_inputs = non_facts if non_facts else norm_inputs
        else:
            check_inputs = norm_inputs

    still_present = [inp for inp in check_inputs if _input_exists_in_workspace(root, inp)]
    if still_present:
        return RemovalDecision(
            False,
            "INPUT_STILL_EXISTS",
            f"Preserved '{rel}': source input(s) still exist: {', '.join(still_present[:4])}",
            entry=entry,
        )

    return RemovalDecision(
        True,
        "SAFE_TO_REMOVE",
        f"Safe to remove unmodified generated artifact '{rel}' (source input deleted)",
        entry=entry,
    )


def can_safely_remove_generated(
    ws_root: str | Path,
    rel_path: str | Path,
    prev_manifest: ManifestLoadResult | Mapping[str, Any] | Path | str | None,
    *,
    primary_inputs: Iterable[str | Path] | None = None,
) -> bool:
    """Authoritative P0-01 boolean guard for removing a previously generated output."""
    return assess_generated_removal(
        ws_root,
        rel_path,
        prev_manifest,
        primary_inputs=primary_inputs,
    ).allowed


def safe_remove_generated_for_stage(
    ws_root: str | Path,
    rel_path: str | Path,
    prev_manifest: ManifestLoadResult | Mapping[str, Any] | Path | str | None,
    *,
    deliverables_dir: str | Path,
    allowed_roots: Sequence[str | Path],
    primary_inputs: Iterable[str | Path] | None = None,
) -> RemovalDecision:
    """Safely delete an orphaned generated artifact inside a builder's own output directory.

    Enforces BOTH:
    - P0-02 write-boundary: NEVER touches ``deliverables_dir`` and ONLY touches ``allowed_roots``.
    - P0-01 all 5 strict conditions via ``assess_generated_removal``.
    """
    root = Path(ws_root).expanduser().resolve()
    rel = _norm_rel(rel_path)

    # Hard P0-02 boundary: non-deliverable builders may NEVER delete from 交付成品/
    if is_inside_deliverables(rel, deliverables_dir):
        return RemovalDecision(
            False,
            "DELIVERABLES_BOUNDARY",
            f"Refused to touch deliverable '{rel}' from non-deliverables build stage",
        )

    norm_roots = [_norm_rel(r).rstrip("/") for r in allowed_roots if _norm_rel(r).rstrip("/")]
    if not any(rel == r or rel.startswith(r + "/") for r in norm_roots):
        return RemovalDecision(
            False,
            "OUTSIDE_STAGE_OUTPUT_DIR",
            f"Refused to delete '{rel}': outside stage output dir(s) {', '.join(norm_roots)}",
        )

    decision = assess_generated_removal(
        root,
        rel,
        prev_manifest,
        primary_inputs=primary_inputs,
    )
    if not decision.allowed:
        return decision

    fp = ensure_within_workspace(rel, root, allow_root=False)
    fp.unlink()
    return RemovalDecision(
        True,
        "REMOVED",
        f"Removed obsolete generated artifact '{rel}'",
        entry=decision.entry,
    )


def _normalize_ws_rel_path(ws_root: Path, path: str | Path) -> str:
    """Normalize a path (absolute inside ``ws_root`` or relative) to POSIX rel path."""
    raw = Path(path).expanduser()
    if raw.is_absolute():
        resolved = raw.resolve()
        try:
            return normalize_rel_path(resolved.relative_to(ws_root).as_posix())
        except ValueError:
            pass
    return normalize_rel_path(path)


def assess_write(
    ws_root: str | Path,
    rel_path: str | Path,
    prev_manifest: ManifestLoadResult | Mapping[str, Any] | Path | str | None,
    *,
    origin: str = "generated",
) -> WriteDecision:
    """Unified P0-01 write-protection guard before creating or overwriting a file.

    Rules (T45/T49):
      - Target does not exist (and is not a symlink) -> ``allowed=True, reason="target_missing"``.
      - Valid historical manifest records ``rel_path`` with ``origin == "generated"`` and
        current SHA-256 equals recorded SHA-256 -> ``allowed=True, reason="unchanged_generated"``.
      - Historical manifest records ``origin == "imported"`` ->
        ``allowed=False, status=CONFLICT, reason="imported_protected"``.
      - Historical manifest records ``origin == "generated"`` but SHA-256 differs (or is missing) ->
        ``allowed=False, status=CONFLICT, reason="user_modified_generated"``.
      - Target exists but is untracked in a valid manifest (or manifest missing/invalid) ->
        ``allowed=False, status=CONFLICT, reason="untracked_existing_file"``.
    """
    _ = origin
    root = Path(ws_root).expanduser().resolve()
    rel = _normalize_ws_rel_path(root, rel_path)
    if not rel:
        return WriteDecision(
            False,
            Status.CONFLICT,
            "untracked_existing_file",
            f"Invalid empty target path: {rel_path!r}",
            path="",
        )

    raw_fp = root / rel
    if raw_fp.is_symlink():
        return WriteDecision(
            False,
            Status.CONFLICT,
            "untracked_existing_file",
            f"Conflict: refusing to overwrite symlink '{rel}'",
            path=rel,
        )

    try:
        fp = ensure_within_workspace(rel, root, allow_root=False)
    except WorkspaceSecurityError as exc:
        return WriteDecision(
            False,
            Status.FAIL,
            "path_escape",
            f"Refused to write outside workspace '{rel}': {exc}",
            path=rel,
        )

    if not fp.exists():
        return WriteDecision(
            True,
            Status.PASS,
            "target_missing",
            f"Target '{rel}' does not exist; write allowed",
            path=rel,
        )

    if not fp.is_file():
        return WriteDecision(
            False,
            Status.CONFLICT,
            "untracked_existing_file",
            f"Conflict: existing target '{rel}' is not a regular file",
            path=rel,
        )

    data, _m_code, m_reason = _resolve_valid_manifest(prev_manifest)
    if data is None:
        return WriteDecision(
            False,
            Status.CONFLICT,
            "untracked_existing_file",
            f"Conflict: preserved existing '{rel}' ({m_reason})",
            path=rel,
        )

    entries = collect_manifest_entries(data)
    entry = entries.get(rel)
    if entry is None:
        return WriteDecision(
            False,
            Status.CONFLICT,
            "untracked_existing_file",
            f"Conflict: preserved untracked existing file '{rel}' (not in build_manifest.json)",
            path=rel,
        )

    entry_origin = str(entry.get("origin") or "").strip().lower()
    if entry_origin == "imported":
        return WriteDecision(
            False,
            Status.CONFLICT,
            "imported_protected",
            f"Conflict: preserved imported file '{rel}' (origin=imported)",
            path=rel,
            entry=entry,
        )

    if entry_origin == "generated":
        expected_sha = entry.get("sha256")
        if not isinstance(expected_sha, str) or not expected_sha.strip():
            return WriteDecision(
                False,
                Status.CONFLICT,
                "user_modified_generated",
                f"Conflict: preserved generated file '{rel}' (historical manifest lacks recorded SHA-256)",
                path=rel,
                entry=entry,
            )
        actual_sha = sha256_file(fp)
        if actual_sha.lower() == expected_sha.strip().lower():
            return WriteDecision(
                True,
                Status.PASS,
                "unchanged_generated",
                f"Unchanged generated file '{rel}'; overwrite allowed",
                path=rel,
                entry=entry,
            )
        return WriteDecision(
            False,
            Status.CONFLICT,
            "user_modified_generated",
            f"Conflict: preserved user-modified file '{rel}' (SHA-256 differs from build_manifest.json)",
            path=rel,
            entry=entry,
        )

    return WriteDecision(
        False,
        Status.CONFLICT,
        "untracked_existing_file",
        f"Conflict: preserved existing file '{rel}' (origin '{entry_origin or 'unspecified'}' is not 'generated')",
        path=rel,
        entry=entry,
    )


def assess_remove(
    ws_root: str | Path,
    rel_path: str | Path,
    prev_manifest: ManifestLoadResult | Mapping[str, Any] | Path | str | None,
    deleted_inputs: Iterable[str | Path] | None = None,
) -> RemovalDecision:
    """Unified wrapper around the 5-condition P0-01 safe-removal guard."""
    return assess_generated_removal(
        ws_root,
        rel_path,
        prev_manifest,
        primary_inputs=deleted_inputs,
    )


def assess_replace_directory(
    ws_root: str | Path,
    target_dir: str | Path,
    prev_manifest: ManifestLoadResult | Mapping[str, Any] | Path | str | None,
) -> DirectoryReplaceDecision:
    """Unified P0-02 guard before replacing a managed directory (e.g. ``交付成品/``).

    Scans every file/symlink inside ``target_dir`` (skipping ``.practicum-managed``):
      - Directory missing or empty -> ``allowed=True, status=PASS``.
      - Non-empty directory with missing/invalid ``prev_manifest`` ->
        ``allowed=False, status=CONFLICT`` listing all unknown files (T48).
      - Any file present on disk but absent from ``prev_manifest`` (``D - M``) ->
        ``allowed=False, status=CONFLICT, extra_files=[...]`` (T47).
      - Any registered file whose SHA-256 differs (or is symlink/unreadable) ->
        ``allowed=False, status=CONFLICT, modified_files=[...]`` (T46).
    """
    root = Path(ws_root).expanduser().resolve()
    raw_arg = Path(target_dir).expanduser()
    if raw_arg.is_absolute():
        abs_lexical = Path(os.path.abspath(str(raw_arg)))
        try:
            target_rel = normalize_rel_path(abs_lexical.relative_to(root).as_posix())
        except ValueError:
            try:
                target_rel = normalize_rel_path(raw_arg.resolve().relative_to(root).as_posix())
            except ValueError:
                return DirectoryReplaceDecision(
                    False,
                    Status.CONFLICT,
                    "unsafe_target_dir",
                    f"Target directory '{target_dir}' is outside workspace '{root}'",
                )
    else:
        target_rel = normalize_rel_path(target_dir)

    if not target_rel:
        return DirectoryReplaceDecision(
            False,
            Status.CONFLICT,
            "unsafe_target_dir",
            f"Refusing to replace workspace root: '{target_dir}'",
        )

    raw_target = root / target_rel
    if raw_target.is_symlink():
        return DirectoryReplaceDecision(
            False,
            Status.CONFLICT,
            "unsafe_target_dir",
            f"Conflict: refusing to replace symlink directory '{target_rel}'",
        )

    try:
        resolved_target = ensure_within_workspace(target_rel, root, allow_root=False)
    except WorkspaceSecurityError as exc:
        return DirectoryReplaceDecision(
            False,
            Status.CONFLICT,
            "unsafe_target_dir",
            f"Conflict: unsafe target directory '{target_rel}': {exc}",
        )

    if not resolved_target.exists():
        return DirectoryReplaceDecision(
            True,
            Status.PASS,
            "directory_missing",
            f"Target directory '{target_rel}/' does not exist; replace allowed",
        )

    if not resolved_target.is_dir():
        return DirectoryReplaceDecision(
            False,
            Status.CONFLICT,
            "unsafe_target_dir",
            f"Conflict: target path '{target_rel}' is not a directory",
        )

    disk_files: list[str] = []
    for entry in sorted(resolved_target.rglob("*")):
        if entry.is_dir() and not entry.is_symlink():
            continue
        rel_within = normalize_rel_path(entry.relative_to(resolved_target).as_posix())
        if rel_within == MANAGED_MARKER:
            continue
        disk_files.append(f"{target_rel}/{rel_within}")

    if not disk_files:
        return DirectoryReplaceDecision(
            True,
            Status.PASS,
            "directory_empty",
            f"Target directory '{target_rel}/' is empty; replace allowed",
        )

    data, _m_code, m_reason = _resolve_valid_manifest(prev_manifest)
    if data is None:
        return DirectoryReplaceDecision(
            False,
            Status.CONFLICT,
            "manifest_missing_or_invalid",
            f"Conflict: cannot replace non-empty '{target_rel}/' without valid build_manifest.json ({m_reason}); "
            f"{len(disk_files)} unknown file(s) preserved",
            extra_files=list(disk_files),
            untracked_files=list(disk_files),
        )

    entries = collect_manifest_entries(data)
    extra_files: list[str] = []
    modified_files: list[str] = []

    for rel in disk_files:
        entry = entries.get(rel)
        if entry is None:
            extra_files.append(rel)
            continue
        fp = root / rel
        if fp.is_symlink() or not fp.is_file():
            modified_files.append(rel)
            continue
        expected_sha = entry.get("sha256")
        if not isinstance(expected_sha, str) or not expected_sha.strip():
            modified_files.append(rel)
            continue
        actual_sha = sha256_file(fp)
        if actual_sha.lower() != expected_sha.strip().lower():
            modified_files.append(rel)

    if extra_files or modified_files:
        if extra_files and modified_files:
            reason = "extra_and_modified_files"
        elif extra_files:
            reason = "extra_untracked_files"
        else:
            reason = "user_modified_files"
        parts: list[str] = []
        if extra_files:
            parts.append(f"{len(extra_files)} untracked file(s)")
        if modified_files:
            parts.append(f"{len(modified_files)} modified file(s)")
        return DirectoryReplaceDecision(
            False,
            Status.CONFLICT,
            reason,
            f"Conflict: refused to replace '{target_rel}/' containing {' and '.join(parts)}",
            extra_files=extra_files,
            modified_files=modified_files,
        )

    return DirectoryReplaceDecision(
        True,
        Status.PASS,
        "safe_to_replace",
        f"All {len(disk_files)} file(s) in '{target_rel}/' match historical build_manifest.json",
    )


_LOCAL_REFRESH_MARKERS: frozenset[str] = frozenset(
    {"REUSE", "NOT_RUN", "LOCAL_REFRESH", "UNCHANGED"}
)


def resolve_delivery_artifacts(
    ws_root: str | Path,
    prev_manifest: ManifestLoadResult | Mapping[str, Any] | Path | str | None,
    stage_name: str,
    stage_status: Status | str | None,
    fresh_paths: Iterable[str | Path] | None,
    *,
    imported_paths: Iterable[str | Path] | None = None,
) -> list[str]:
    """Unified P1-03 artifact selector for all build stages (never globs directories).

    Rules (T50):
      - ``PASS`` -> return only normalized ``fresh_paths`` emitted this round.
      - ``SKIPPED`` with non-empty ``imported_paths`` -> return normalized ``imported_paths``.
      - ``SKIPPED`` without ``imported_paths`` -> return ``[]`` (never reuse stale generated outputs).
      - ``None`` / ``REUSE`` / ``NOT_RUN`` / ``LOCAL_REFRESH`` (e.g. ``--only deliverables``) ->
        return only paths registered for ``stage_name`` in a valid ``prev_manifest``.
      - Any failure/blocking status (``FAIL``, ``CONFLICT``, ``STALE``, ``CORRUPT``, etc.) -> ``[]``.
    """
    root = Path(ws_root).expanduser().resolve()

    def _dedup(paths: Iterable[str | Path] | None) -> list[str]:
        if not paths:
            return []
        seen: set[str] = set()
        out: list[str] = []
        for p in paths:
            rel = _normalize_ws_rel_path(root, p)
            if rel and rel not in seen:
                seen.add(rel)
                out.append(rel)
        return out

    if stage_status is None or (
        isinstance(stage_status, str) and stage_status.strip().upper() in _LOCAL_REFRESH_MARKERS
    ):
        data, _m_code, _m_reason = _resolve_valid_manifest(prev_manifest)
        if data is None:
            return []
        target_stage = stage_name.strip().lower()
        entries = collect_manifest_entries(data)
        matched = sorted(
            rel
            for rel, entry in entries.items()
            if str(entry.get("stage") or "").strip().lower() == target_stage
        )
        return matched

    try:
        st = coerce_status(stage_status)
    except ValueError:
        return []

    if st is Status.PASS:
        return _dedup(fresh_paths)
    if st is Status.SKIPPED:
        return _dedup(imported_paths)
    return []


def resolve_stage_delivery_decision(
    stage_name: str,
    stage_res: Mapping[str, Any] | None,
    *,
    origin: str = "generated",
) -> str:
    """Unified P1-03 stage delivery decision table.

    - ``PASS`` -> ``DELIVER_FRESH`` (deliver only explicitly emitted artifacts)
    - ``SKIPPED`` with ``origin == "imported"`` -> ``DELIVER_IMPORTED``
    - ``SKIPPED`` otherwise -> ``SKIP_NO_DELIVERY`` (never reuse historical generated outputs)
    - ``FAIL`` / ``STALE`` / ``CORRUPT`` / etc. -> ``BLOCK_COMMIT`` (preserve previous 交付成品/)
    """
    _ = stage_name
    if stage_res is None:
        return DECISION_DELIVER_IMPORTED if origin.strip().lower() == "imported" else DECISION_SKIP_NO_DELIVERY

    raw_status = str(stage_res.get("status") or "").strip().upper()
    if raw_status == Status.PASS.value:
        return DECISION_DELIVER_FRESH
    if raw_status == Status.SKIPPED.value:
        if origin.strip().lower() == "imported":
            return DECISION_DELIVER_IMPORTED
        return DECISION_SKIP_NO_DELIVERY
    return DECISION_BLOCK_COMMIT


# ---------------------------------------------------------------------------
# Unified Diagram Spec Discovery (P2-05 & P2-06)
# ---------------------------------------------------------------------------
def is_bundle_spec(path: Path, data: Any | None = None) -> bool:
    """Return True if a JSON file is a multi-page bundle spec (``*_bundle.json`` or ``pages`` list)."""
    stem = path.stem.lower()
    if stem.endswith("_bundle") or stem == "bundle":
        return True
    if data is None:
        res = _load_json_schema_mod().load_json_strict(path)
        data = res.data if res.status == "READY" else None
    return isinstance(data, dict) and isinstance(data.get("pages"), list)


def _list_dir_json(directory: Path) -> list[Path]:
    if not directory.is_dir():
        return []
    return sorted(p for p in directory.iterdir() if p.is_file() and p.suffix.lower() == ".json")


@dataclass
class DiagramModeSpecs:
    """Discovered specs for one diagram mode (``tfd`` / ``dfd`` / ``er``)."""

    mode: str
    spec_dir: Path
    external_bundle: Path | None
    dir_singles: list[Path] = field(default_factory=list)
    dir_bundles: list[Path] = field(default_factory=list)
    invalid_dir_files: list[Path] = field(default_factory=list)

    @property
    def active_files(self) -> list[Path]:
        """Authoritative active spec file(s) for QA/building (dir singles > dir bundles > external bundle)."""
        if self.invalid_dir_files:
            return list(self.invalid_dir_files) + list(self.dir_singles) + list(self.dir_bundles)
        if self.dir_singles:
            return list(self.dir_singles)
        if self.dir_bundles:
            return list(self.dir_bundles)
        if self.external_bundle is not None:
            return [self.external_bundle]
        return []

    @property
    def all_files(self) -> list[Path]:
        """All existing JSON spec files (dir files + external bundle) for source hashing."""
        found: list[Path] = list(self.dir_singles) + list(self.dir_bundles) + list(self.invalid_dir_files)
        if self.external_bundle is not None:
            found.append(self.external_bundle)
        seen: set[Path] = set()
        unique: list[Path] = []
        for p in sorted(found):
            rp = p.resolve()
            if rp not in seen:
                seen.add(rp)
                unique.append(p)
        return unique

    @property
    def uses_external_bundle(self) -> bool:
        return not self.dir_singles and not self.dir_bundles and not self.invalid_dir_files and self.external_bundle is not None

    @property
    def has_specs(self) -> bool:
        return bool(self.active_files)


@dataclass
class DiagramSpecs:
    """Unified TFD/DFD/ER diagram spec discovery result."""

    tfd: DiagramModeSpecs
    dfd: DiagramModeSpecs
    er: DiagramModeSpecs

    def by_mode(self, mode: str) -> DiagramModeSpecs:
        if mode == "tfd":
            return self.tfd
        if mode == "dfd":
            return self.dfd
        if mode == "er":
            return self.er
        raise ValueError(f"Unknown diagram mode: {mode!r}")

    def all_mode_specs(self) -> tuple[DiagramModeSpecs, DiagramModeSpecs, DiagramModeSpecs]:
        return (self.tfd, self.dfd, self.er)

    def all_files(self) -> list[Path]:
        files: list[Path] = []
        for ms in self.all_mode_specs():
            files.extend(ms.all_files)
        return sorted(dict.fromkeys(files))

    def all_rel_paths(self, ws_root: str | Path) -> list[str]:
        root = Path(ws_root).expanduser().resolve()
        return sorted(dict.fromkeys(p.resolve().relative_to(root).as_posix() for p in self.all_files()))


def _extract_spec_paths(cfg: Mapping[str, Any] | None) -> dict[str, str]:
    paths = dict(DEFAULT_SPEC_DIRS)
    if cfg is None:
        return paths
    candidate = cfg.get("paths") if isinstance(cfg.get("paths"), Mapping) else cfg
    for key in ("tfd_dir", "dfd_dir", "er_dir"):
        val = candidate.get(key)
        if isinstance(val, str) and val.strip():
            paths[key] = val.strip()
    return paths


def discover_diagram_specs(
    ws_root: str | Path,
    cfg: Mapping[str, Any] | None = None,
) -> DiagramSpecs:
    """Discover all TFD, DFD, and ER specs uniformly (directories + external ``*_bundle.json``)."""
    root = Path(ws_root).expanduser().resolve()
    paths = _extract_spec_paths(cfg)
    json_mod = _load_json_schema_mod()
    results: dict[str, DiagramModeSpecs] = {}

    for mode in DIAGRAM_MODES:
        spec_dir = root / paths[f"{mode}_dir"]
        ext_bundle_cand = spec_dir.parent / f"{mode}_bundle.json"
        ext_bundle = ext_bundle_cand if ext_bundle_cand.is_file() else None

        dir_singles: list[Path] = []
        dir_bundles: list[Path] = []
        invalid_dir_files: list[Path] = []

        for jf in _list_dir_json(spec_dir):
            res = json_mod.load_json_strict(jf)
            if res.status != "READY" or not isinstance(res.data, dict):
                invalid_dir_files.append(jf)
                continue
            if is_bundle_spec(jf, res.data):
                dir_bundles.append(jf)
            else:
                dir_singles.append(jf)

        results[mode] = DiagramModeSpecs(
            mode=mode,
            spec_dir=spec_dir,
            external_bundle=ext_bundle,
            dir_singles=dir_singles,
            dir_bundles=dir_bundles,
            invalid_dir_files=invalid_dir_files,
        )

    return DiagramSpecs(tfd=results["tfd"], dfd=results["dfd"], er=results["er"])


# ---------------------------------------------------------------------------
# Unified Global E-R Spec Discovery (P1-04)
# ---------------------------------------------------------------------------
def _coerce_er_candidates(
    root: Path,
    er_specs: DiagramSpecs | DiagramModeSpecs | Iterable[Path | str] | None,
) -> list[Path]:
    if er_specs is None:
        return []
    if isinstance(er_specs, DiagramSpecs):
        raw_items: Iterable[Path | str] = er_specs.er.active_files
    elif isinstance(er_specs, DiagramModeSpecs):
        raw_items = er_specs.active_files
    else:
        raw_items = er_specs

    seen: set[Path] = set()
    candidates: list[Path] = []
    for item in raw_items:
        p = Path(item).expanduser()
        if not p.is_absolute():
            p = root / p
        rp = p.resolve()
        if rp not in seen:
            seen.add(rp)
            candidates.append(p)
    return sorted(candidates, key=lambda x: _normalize_ws_rel_path(root, x))


def discover_global_er_spec(
    ws_root: str | Path,
    er_specs: DiagramSpecs | DiagramModeSpecs | Iterable[Path | str] | None,
) -> GlobalErSelection:
    """Select the single authoritative global E-R spec file (P1-04, T51–T53).

    Deterministic precedence:
      1. Explicit JSON ``"role": "global"`` (case-insensitive).
      2. Exact filename ``er_global.json`` or stem containing ``global``.
      3. Single file or bundle (``er_bundle.json`` / ``*_bundle.json`` / ``pages`` list).
      4. When multiple files include ``er_local*`` file(s), pick the non-``local`` file
         (e.g. ``00_overview.json`` alongside ``er_local_*.json``).
      5. Deterministic sorted fallback recording selection source explicitly.
    """
    root = Path(ws_root).expanduser().resolve()
    candidates = _coerce_er_candidates(root, er_specs)
    cand_rels = [_normalize_ws_rel_path(root, p) for p in candidates]

    if not candidates:
        return GlobalErSelection(
            path=None,
            rel_path=None,
            source="none",
            reason="No E-R specification files provided",
            candidates=[],
        )

    def _result(chosen: Path, source: str, reason: str) -> GlobalErSelection:
        return GlobalErSelection(
            path=chosen,
            rel_path=_normalize_ws_rel_path(root, chosen),
            source=source,
            reason=reason,
            candidates=cand_rels,
        )

    # Tier 1: explicit "role": "global" in JSON
    json_mod = _load_json_schema_mod()
    explicit_global: list[Path] = []
    parsed_map: dict[Path, dict[str, Any]] = {}
    for p in candidates:
        if not p.is_file():
            continue
        res = json_mod.load_json_strict(p)
        if res.status == "READY" and isinstance(res.data, dict):
            parsed_map[p] = res.data
            if str(res.data.get("role") or "").strip().lower() == "global":
                explicit_global.append(p)

    if explicit_global:
        # Deterministic tie-break: exact er_global.json > contains global > sorted rel path
        explicit_global.sort(
            key=lambda x: (
                0 if x.name.lower() == "er_global.json" else 1,
                0 if "global" in x.stem.lower() else 1,
                _normalize_ws_rel_path(root, x),
            )
        )
        chosen = explicit_global[0]
        return _result(
            chosen,
            "explicit_role",
            f"Selected '{_normalize_ws_rel_path(root, chosen)}' via explicit role='global'",
        )

    # Tier 2: er_global.json or stem containing "global"
    exact_global = [p for p in candidates if p.name.lower() == "er_global.json"]
    if exact_global:
        chosen = exact_global[0]
        return _result(
            chosen,
            "global_filename",
            f"Selected '{_normalize_ws_rel_path(root, chosen)}' matching er_global.json",
        )
    stem_global = [p for p in candidates if "global" in p.stem.lower()]
    if stem_global:
        chosen = stem_global[0]
        return _result(
            chosen,
            "global_filename",
            f"Selected '{_normalize_ws_rel_path(root, chosen)}' (stem contains 'global')",
        )

    # Tier 3: single file or bundle (er_bundle.json)
    if len(candidates) == 1:
        chosen = candidates[0]
        return _result(
            chosen,
            "single_or_bundle",
            f"Selected '{_normalize_ws_rel_path(root, chosen)}' (only E-R spec file)",
        )

    bundles = [
        p
        for p in candidates
        if p.name.lower() == "er_bundle.json" or is_bundle_spec(p, parsed_map.get(p))
    ]
    if len(bundles) == 1:
        chosen = bundles[0]
        return _result(
            chosen,
            "single_or_bundle",
            f"Selected '{_normalize_ws_rel_path(root, chosen)}' (single E-R bundle spec)",
        )

    # Tier 4: multiple files with er_local* + non-local overview (e.g. 00_overview.json)
    has_er_local = any(p.stem.lower().startswith("er_local") for p in candidates)
    if has_er_local:
        non_local = [
            p
            for p in candidates
            if not p.stem.lower().startswith("er_local") and "local" not in p.stem.lower()
        ]
        if non_local:
            chosen = non_local[0]
            return _result(
                chosen,
                "non_local_with_locals",
                f"Selected '{_normalize_ws_rel_path(root, chosen)}' (only non-local spec alongside er_local* files)",
            )

    # Tier 5: deterministic fallback
    chosen = candidates[0]
    return _result(
        chosen,
        "fallback_sorted",
        f"Selected '{_normalize_ws_rel_path(root, chosen)}' by deterministic sorted fallback",
    )


# ---------------------------------------------------------------------------
# Indirect Dependency Extractors (P1-06, T59–T62)
# ---------------------------------------------------------------------------
_URL_PREFIXES: tuple[str, ...] = ("http://", "https://", "data:")
_PPT_IMAGE_KEYS: tuple[str, ...] = ("image", "images", "figures", "logo")
_PPT_OBJ_PATH_KEYS: tuple[str, ...] = ("path", "src", "file")

_TYPST_INCLUDE_RE = re.compile(
    r"""(?<![\w.])#?include\s*\(?\s*"((?:\\.|[^"\\])*)"\s*\)?"""
)
_TYPST_IMPORT_RE = re.compile(
    r"""(?<![\w.])#?import\s*\(?\s*"((?:\\.|[^"\\])*)"(?:\s*[,):]|\s|$)"""
)
_TYPST_IMAGE_RE = re.compile(
    r"""(?<![\w.])#?image\s*\(\s*"((?:\\.|[^"\\])*)" """.rstrip()
)


def _is_external_ref(ref: str) -> bool:
    low = ref.strip().lower()
    return any(low.startswith(prefix) for prefix in _URL_PREFIXES)


def _collect_ppt_image_refs(value: Any, out: list[str]) -> None:
    if isinstance(value, str):
        ref = value.strip()
        if ref and not _is_external_ref(ref):
            out.append(ref)
    elif isinstance(value, Mapping):
        for key in _PPT_OBJ_PATH_KEYS:
            v = value.get(key)
            if isinstance(v, str) and v.strip() and not _is_external_ref(v):
                out.append(v.strip())
                break
    elif isinstance(value, (list, tuple)):
        for item in value:
            _collect_ppt_image_refs(item, out)


def extract_ppt_image_deps(
    ws_root: str | Path,
    deck_path: str | Path,
) -> IndirectDepsResult:
    """Extract all image/figure/logo file dependencies referenced in ``deck.json`` (P1-06).

    Supports string paths and object specs (``{"path": "..."}``, ``src``, ``file``) inside
    ``image``, ``images``, ``figures``, and ``logo`` fields on each slide as well as top-level
    ``logo`` and ``theme.logo``. Resolves relative to ``deck_path.parent`` first, then ``ws_root``.
    """
    root = Path(ws_root).expanduser().resolve()
    raw_deck = Path(deck_path).expanduser()
    deck_fp = raw_deck if raw_deck.is_absolute() else (root / raw_deck)
    try:
        deck_fp = ensure_within_workspace(deck_fp, root, allow_root=False)
    except WorkspaceSecurityError as exc:
        return IndirectDepsResult(errors=[f"Deck path escapes workspace: {exc}"])

    if not deck_fp.is_file():
        return IndirectDepsResult(
            missing=[_normalize_ws_rel_path(root, deck_fp)],
            errors=[f"Deck file not found: {deck_fp}"],
        )

    try:
        data = json.loads(read_text_utf8(deck_fp, errors="strict"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        return IndirectDepsResult(errors=[f"Failed to parse deck '{deck_fp.name}': {exc}"])

    if not isinstance(data, dict):
        return IndirectDepsResult(errors=[f"Deck root must be a JSON object: '{deck_fp.name}'"])

    raw_refs: list[str] = []
    if "logo" in data:
        _collect_ppt_image_refs(data.get("logo"), raw_refs)
    theme = data.get("theme")
    if isinstance(theme, Mapping) and "logo" in theme:
        _collect_ppt_image_refs(theme.get("logo"), raw_refs)

    slides = data.get("slides")
    if isinstance(slides, list):
        for slide in slides:
            if not isinstance(slide, Mapping):
                continue
            for key in _PPT_IMAGE_KEYS:
                if key in slide:
                    _collect_ppt_image_refs(slide.get(key), raw_refs)

    deps: set[str] = set()
    missing: set[str] = set()
    errors: list[str] = []

    for ref in raw_refs:
        ref_path = Path(ref)
        if ref_path.is_absolute():
            try:
                resolved = ensure_within_workspace(ref_path, root, allow_root=False)
            except WorkspaceSecurityError as exc:
                errors.append(f"Image dependency escapes workspace '{ref}': {exc}")
                continue
            rel = normalize_rel_path(resolved.relative_to(root).as_posix())
            if resolved.is_file():
                deps.add(rel)
            else:
                missing.add(rel)
            continue

        # Try relative to deck_path.parent first, then ws_root.
        escaped_deck_rel: str | None = None
        cand_deck: Path | None = None
        try:
            cand_deck = ensure_within_workspace(deck_fp.parent / ref, root, allow_root=False)
        except WorkspaceSecurityError as exc:
            escaped_deck_rel = str(exc)

        if cand_deck is not None and cand_deck.is_file():
            deps.add(normalize_rel_path(cand_deck.relative_to(root).as_posix()))
            continue

        cand_ws: Path | None = None
        escaped_ws_rel: str | None = None
        try:
            cand_ws = ensure_within_workspace(root / ref, root, allow_root=False)
        except WorkspaceSecurityError as exc:
            escaped_ws_rel = str(exc)

        if cand_ws is not None and cand_ws.is_file():
            deps.add(normalize_rel_path(cand_ws.relative_to(root).as_posix()))
            continue

        if escaped_deck_rel is not None and cand_ws is None:
            errors.append(f"Image dependency escapes workspace '{ref}': {escaped_deck_rel}")
        elif escaped_ws_rel is not None and cand_deck is None:
            errors.append(f"Image dependency escapes workspace '{ref}': {escaped_ws_rel}")
        elif cand_deck is not None:
            missing.add(normalize_rel_path(cand_deck.relative_to(root).as_posix()))
        else:
            missing.add(normalize_rel_path(ref))

    return IndirectDepsResult(
        deps=sorted(deps),
        missing=sorted(missing),
        errors=errors,
    )


def _strip_typst_comments_and_raw(text: str) -> str:
    """Strip Typst ``//``, nested ``/* */`` comments, and fenced raw blocks while preserving strings."""
    out: list[str] = []
    n = len(text)
    i = 0
    block_depth = 0
    while i < n:
        ch = text[i]
        if block_depth > 0:
            if ch == "/" and i + 1 < n and text[i + 1] == "*":
                block_depth += 1
                i += 2
                continue
            if ch == "*" and i + 1 < n and text[i + 1] == "/":
                block_depth -= 1
                out.append(" ")
                i += 2
                continue
            if ch == "\n":
                out.append("\n")
            i += 1
            continue

        # Block comment start
        if ch == "/" and i + 1 < n and text[i + 1] == "*":
            block_depth = 1
            i += 2
            continue
        # Line comment start
        if ch == "/" and i + 1 < n and text[i + 1] == "/":
            while i < n and text[i] != "\n":
                i += 1
            continue
        # Fenced raw block ```...```
        if text.startswith("```", i):
            end = text.find("```", i + 3)
            if end == -1:
                break
            out.append("\n" * text[i : end + 3].count("\n"))
            i = end + 3
            continue
        # Double-quoted string literal (preserve intact)
        if ch == '"':
            j = i + 1
            while j < n:
                if text[j] == "\\" and j + 1 < n:
                    j += 2
                    continue
                if text[j] == '"':
                    j += 1
                    break
                j += 1
            out.append(text[i:j])
            i = j
            continue

        out.append(ch)
        i += 1
    return "".join(out)


def _unescape_typst_string(raw: str) -> str:
    return raw.replace('\\"', '"').replace("\\\\", "\\")


def extract_typst_deps(
    ws_root: str | Path,
    main_typ_path: str | Path,
) -> IndirectDepsResult:
    """Recursively extract ``.typ`` includes/imports and image dependencies from a Typst entrypoint.

    Parses ``#include "..."``, ``#import "..."`` (skipping ``@preview/...`` and other ``@...``
    package specs), and ``#image("...")`` / ``image("...")``.
    """
    root = Path(ws_root).expanduser().resolve()
    raw_main = Path(main_typ_path).expanduser()
    main_fp = raw_main if raw_main.is_absolute() else (root / raw_main)
    try:
        main_fp = ensure_within_workspace(main_fp, root, allow_root=False)
    except WorkspaceSecurityError as exc:
        return IndirectDepsResult(errors=[f"Main Typst path escapes workspace: {exc}"])

    if not main_fp.is_file():
        return IndirectDepsResult(
            missing=[_normalize_ws_rel_path(root, main_fp)],
            errors=[f"Main Typst file not found: {main_fp}"],
        )

    deps: set[str] = set()
    missing: set[str] = set()
    errors: list[str] = []
    visited: set[Path] = set()

    def _resolve_ref(cur_file: Path, raw_ref: str) -> tuple[Path | None, str | None]:
        ref = _unescape_typst_string(raw_ref).strip()
        if not ref or ref.startswith("@") or _is_external_ref(ref):
            return None, None
        if ref.startswith("/"):
            stripped = ref.lstrip("/")
            try:
                cand_ws = ensure_within_workspace(root / stripped, root, allow_root=False)
            except WorkspaceSecurityError as exc:
                return None, f"Typst dependency escapes workspace '{ref}': {exc}"
            if cand_ws.is_file():
                return cand_ws, None
            try:
                cand_main = ensure_within_workspace(main_fp.parent / stripped, root, allow_root=False)
                if cand_main.is_file():
                    return cand_main, None
            except WorkspaceSecurityError:
                pass
            return cand_ws, None

        try:
            cand = ensure_within_workspace(cur_file.parent / ref, root, allow_root=False)
            return cand, None
        except WorkspaceSecurityError as exc:
            return None, f"Typst dependency escapes workspace '{ref}': {exc}"

    def _walk(typ_fp: Path) -> None:
        resolved_cur = typ_fp.resolve()
        if resolved_cur in visited:
            return
        visited.add(resolved_cur)

        try:
            text = read_text_utf8(resolved_cur, errors="strict")
        except (OSError, UnicodeDecodeError) as exc:
            errors.append(f"Failed to read Typst file '{resolved_cur.name}': {exc}")
            return

        cleaned = _strip_typst_comments_and_raw(text)

        typ_refs: list[str] = []
        for match in _TYPST_INCLUDE_RE.finditer(cleaned):
            typ_refs.append(match.group(1))
        for match in _TYPST_IMPORT_RE.finditer(cleaned):
            typ_refs.append(match.group(1))

        for ref in typ_refs:
            cand, err = _resolve_ref(resolved_cur, ref)
            if err:
                errors.append(err)
                continue
            if cand is None:
                continue
            rel = normalize_rel_path(cand.relative_to(root).as_posix())
            if cand.is_file():
                if cand.resolve() != main_fp.resolve():
                    deps.add(rel)
                if cand.suffix.lower() == ".typ":
                    _walk(cand)
            else:
                missing.add(rel)

        for match in _TYPST_IMAGE_RE.finditer(cleaned):
            cand, err = _resolve_ref(resolved_cur, match.group(1))
            if err:
                errors.append(err)
                continue
            if cand is None:
                continue
            rel = normalize_rel_path(cand.relative_to(root).as_posix())
            if cand.is_file():
                deps.add(rel)
            else:
                missing.add(rel)

    _walk(main_fp)
    return IndirectDepsResult(
        deps=sorted(deps),
        missing=sorted(missing),
        errors=errors,
    )
