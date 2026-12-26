"""Cross-process write-ahead transaction log (WAL) and crash recovery engine.

Provides:
- Atomic ``.practicum-transaction.json`` state machine (``PREPARED`` ->
  ``SWAPPED`` -> ``MANIFEST_COMMITTED`` -> ``CLEANED`` / ``ABORTED`` /
  ``ROLLED_BACK``)
- Safe crash recovery (``recover_incomplete_transactions``) that never
  overwrites or deletes user modifications introduced inside crash windows
  (P1-06, P2-08, T90-T93)
- Conservative orphan temp directory cleanup (``cleanup_orphan_temp_dirs``)
  requiring valid ``.practicum-managed`` markers and zero unmanaged entries
  (T96)
"""

from __future__ import annotations

import json
import os
import uuid
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any

from .lifecycle import diff_directory_snapshots, snapshot_directory_hashes
from .manifest import _atomic_write_json, load_manifest_strict, sha256_file
from .status import Status, TransactionState
from .workspace import (
    WorkspaceSecurityError,
    ensure_within_workspace,
    find_unmanaged_entries,
    has_managed_marker,
    normalize_rel_path,
    read_managed_marker,
    safe_rmtree,
    write_managed_marker,
)

TRANSACTION_LOG_FILENAME = ".practicum-transaction.json"
TRANSACTION_SCHEMA_VERSION = 1

ORPHAN_STAGING_PREFIX = ".staging_build-"
ORPHAN_BACKUP_PREFIX = ".prev_build-"
ORPHAN_PENDING_MANIFEST_PREFIX = ".pending_manifest_build-"
ORPHAN_PENDING_MANIFEST_SUFFIX = ".json"

DEFAULT_MANIFEST_FILENAME = "build_manifest.json"
DEFAULT_DELIVERABLES_DIR = "交付成品"

_HASH_MAP_FIELDS = ("deliv_before_hashes", "staging_hashes")
_OPTIONAL_STR_FIELDS = (
    "staging_dir",
    "backup_dir",
    "pending_manifest_path",
    "manifest_path",
    "prev_manifest_sha256",
    "new_manifest_sha256",
    "previous_build_id",
    "expected_manifest_sha256",
)
_SHA_FIELDS = (
    "prev_manifest_sha256",
    "new_manifest_sha256",
    "expected_manifest_sha256",
)
_PATH_FIELDS = (
    "deliverables_dir",
    "staging_dir",
    "backup_dir",
    "pending_manifest_path",
    "manifest_path",
)


class WalState(str, Enum):
    """Lifecycle states persisted in ``.practicum-transaction.json``."""

    PREPARED = "PREPARED"
    SWAPPED = "SWAPPED"
    MANIFEST_COMMITTED = "MANIFEST_COMMITTED"
    CLEANED = "CLEANED"
    ABORTED = "ABORTED"
    ROLLED_BACK = "ROLLED_BACK"


TERMINAL_WAL_STATES: frozenset[WalState] = frozenset(
    {
        WalState.CLEANED,
        WalState.ABORTED,
        WalState.ROLLED_BACK,
    }
)


@dataclass
class RecoveryResult:
    """Outcome of ``recover_incomplete_transactions``."""

    status: Status
    recovered: bool = False
    action: str = "none"
    state: WalState | None = None
    build_id: str | None = None
    message: str = ""
    preserved_paths: list[str] = field(default_factory=list)
    removed_paths: list[str] = field(default_factory=list)
    details: dict[str, Any] = field(default_factory=dict)
    transaction_state: TransactionState | None = None

    @property
    def ok(self) -> bool:
        return self.status is Status.PASS

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status.value,
            "recovered": self.recovered,
            "action": self.action,
            "state": self.state.value if self.state is not None else None,
            "build_id": self.build_id,
            "message": self.message,
            "preserved_paths": list(self.preserved_paths),
            "removed_paths": list(self.removed_paths),
            "transaction_state": (
                self.transaction_state.value if self.transaction_state is not None else None
            ),
            "details": dict(self.details),
        }


@dataclass
class OrphanCleanupResult:
    """Outcome of ``cleanup_orphan_temp_dirs``."""

    removed: list[str] = field(default_factory=list)
    preserved: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "removed": list(self.removed),
            "preserved": list(self.preserved),
            "errors": list(self.errors),
        }


def _utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _coerce_wal_state(value: WalState | str) -> WalState:
    if isinstance(value, WalState):
        return value
    if not isinstance(value, str):
        raise ValueError(f"Invalid WAL state type: {type(value).__name__}")
    normalized = value.strip().upper()
    try:
        return WalState(normalized)
    except ValueError as exc:
        raise ValueError(f"Unknown WAL state: {value!r}") from exc


def _has_snapshot_diff(diff: Mapping[str, list[str]]) -> bool:
    return bool(diff.get("added") or diff.get("removed") or diff.get("modified"))


def _rel_or_str(root: Path, path: Path) -> str:
    try:
        return normalize_rel_path(path.relative_to(root).as_posix())
    except ValueError:
        try:
            return normalize_rel_path(path.resolve().relative_to(root).as_posix())
        except ValueError:
            return str(path)


def _strip_workspace_prefix(root: Path, abs_lexical: Path) -> str | None:
    """Return normalized POSIX path relative to ``root`` even through OS root aliases (e.g. macOS ``/var``)."""
    try:
        return normalize_rel_path(abs_lexical.relative_to(root).as_posix())
    except ValueError:
        pass
    for anc in abs_lexical.parents:
        try:
            if anc.resolve() == root:
                return normalize_rel_path(abs_lexical.relative_to(anc).as_posix())
        except OSError:
            continue
    return None


def _normalize_record_path(root: Path, value: str | Path) -> str:
    raw = Path(value).expanduser()
    if raw.is_absolute():
        abs_lexical = Path(os.path.abspath(str(raw)))
        rel = _strip_workspace_prefix(root, abs_lexical)
        if rel is not None:
            return rel
        return str(value)
    return normalize_rel_path(str(value))


def _resolve_wal_path(root: Path, value: str | Path | None) -> tuple[Path | None, str]:
    """Safely resolve a workspace-contained path referenced by a WAL record.

    Rejects symlink components anywhere below ``root``, ``..`` escapes,
    paths outside ``root``, and ``root`` itself.
    Returns ``(resolved_path, rel_label)`` or raises ``WorkspaceSecurityError``.
    """
    if value is None:
        return None, ""
    raw_str = str(value).strip()
    if not raw_str:
        return None, ""

    raw_path = Path(raw_str).expanduser()
    if raw_path.is_absolute():
        abs_lexical = Path(os.path.abspath(str(raw_path)))
        rel = _strip_workspace_prefix(root, abs_lexical)
        if rel is None:
            raise WorkspaceSecurityError(
                f"WAL path escapes workspace '{root}': '{raw_str}'"
            )
    else:
        rel = normalize_rel_path(raw_str)

    if not rel:
        raise WorkspaceSecurityError(f"WAL path must not equal workspace root: '{raw_str}'")

    cur = root
    for part in rel.split("/"):
        if part == "..":
            raise WorkspaceSecurityError(f"WAL path traversal rejected: '{raw_str}'")
        cur = cur / part
        if cur.is_symlink():
            raise WorkspaceSecurityError(f"WAL path traverses symlink '{cur}': '{raw_str}'")

    resolved = ensure_within_workspace(rel, root, allow_root=False)
    return resolved, rel


def _is_regular_non_symlink_file(path: Path) -> bool:
    return path.exists() and not path.is_symlink() and path.is_file()


def _unlink_if_regular_file(root: Path, path: Path | None) -> tuple[bool, str | None]:
    """Unlink ``path`` only if it exists and is a regular non-symlink file.

    Returns ``(removed, error_or_none)``.
    """
    if path is None or not path.exists():
        return False, None
    if path.is_symlink():
        return False, f"Refusing to delete symlink '{_rel_or_str(root, path)}'"
    if not path.is_file():
        return False, f"Refusing to unlink non-file '{_rel_or_str(root, path)}'"
    try:
        path.unlink()
        return True, None
    except OSError as exc:
        return False, f"Failed to unlink '{_rel_or_str(root, path)}': {exc}"


def _prepare_managed_cleanup_marker(
    dir_path: Path,
    *,
    expected_hashes: Mapping[str, str],
    build_id: str,
    role: str,
    allow_missing_marker: bool = False,
) -> tuple[bool, str]:
    """Verify (and backfill ``managed_files`` only when safe) before ``safe_rmtree``.

    - If the marker is absent and ``allow_missing_marker`` is False, refuse deletion.
    - If the marker explicitly defines ``managed_files`` and unmanaged entries exist,
      refuse deletion.
    - If the marker exists without ``managed_files`` (legacy minimal marker) OR
      ``allow_missing_marker`` is True (used solely for a rollback trash dir whose
      contents were already verified equal to ``staging_hashes``), populate
      ``managed_files`` strictly from the verified snapshot keys.
    """
    marker = read_managed_marker(dir_path)
    if marker is None:
        if not allow_missing_marker:
            return False, f"Missing valid .practicum-managed marker on '{dir_path.name}'"
        write_managed_marker(
            dir_path,
            {"role": role, "build_id": build_id},
            files=sorted(expected_hashes.keys()),
        )
        return True, ""

    managed_list = marker.get("managed_files")
    if isinstance(managed_list, list):
        unmanaged = find_unmanaged_entries(dir_path)
        if unmanaged:
            preview = ", ".join(unmanaged[:5])
            return False, f"Unmanaged entries found in '{dir_path.name}': {preview}"
        return True, ""

    # Minimal marker lacking managed_files: only backfill keys already verified against WAL snapshot.
    # Refuse if any non-file empty directory exists that isn't implied by expected_hashes.
    implied_dirs: set[str] = set()
    for rel in expected_hashes:
        parts = normalize_rel_path(rel).split("/")
        for i in range(1, len(parts)):
            implied_dirs.add("/".join(parts[:i]))
    for entry in sorted(dir_path.rglob("*")):
        rel = normalize_rel_path(entry.relative_to(dir_path).as_posix())
        if rel == ".practicum-managed":
            continue
        if entry.is_dir() and not entry.is_symlink():
            if rel not in implied_dirs:
                return False, f"Unexpected directory '{rel}/' in '{dir_path.name}'"
        elif rel not in expected_hashes:
            return False, f"Unexpected entry '{rel}' in '{dir_path.name}'"

    updated_meta = dict(marker)
    updated_meta.setdefault("role", role)
    updated_meta.setdefault("build_id", build_id)
    write_managed_marker(dir_path, updated_meta, files=sorted(expected_hashes.keys()))
    return True, ""


def _unique_rollback_trash(root: Path, build_id: str) -> Path:
    safe_bid = "".join(ch if ch.isalnum() or ch in ("-", "_") else "_" for ch in build_id) or "tx"
    candidate = root / f".rollback_tmp_{safe_bid}"
    if not candidate.exists() and not candidate.is_symlink():
        return ensure_within_workspace(candidate, root, allow_root=False)
    for _ in range(16):
        candidate = root / f".rollback_tmp_{safe_bid}_{uuid.uuid4().hex[:8]}"
        if not candidate.exists() and not candidate.is_symlink():
            return ensure_within_workspace(candidate, root, allow_root=False)
    raise WorkspaceSecurityError("Unable to allocate unique rollback temporary directory")


def transaction_log_path(ws_root: str | Path) -> Path:
    """Return canonical path to ``.practicum-transaction.json`` inside ``ws_root``."""
    root = Path(ws_root).expanduser().resolve()
    return ensure_within_workspace(root / TRANSACTION_LOG_FILENAME, root, allow_root=False)


def validate_transaction_record(data: Any) -> list[str]:
    """Validate structure and field types of a WAL transaction record."""
    if not isinstance(data, dict):
        return [f"$: WAL record must be a JSON object, got {type(data).__name__}"]

    errors: list[str] = []

    schema_version = data.get("schema_version")
    if isinstance(schema_version, bool) or schema_version != TRANSACTION_SCHEMA_VERSION:
        errors.append(
            f"$.schema_version: expected integer {TRANSACTION_SCHEMA_VERSION}, got {schema_version!r}"
        )

    build_id = data.get("build_id")
    if not isinstance(build_id, str) or not build_id.strip():
        errors.append(f"$.build_id: expected non-empty string, got {build_id!r}")

    state = data.get("state")
    if not isinstance(state, str):
        errors.append(f"$.state: expected WAL state string, got {state!r}")
    else:
        try:
            _coerce_wal_state(state)
        except ValueError:
            valid = ", ".join(s.value for s in WalState)
            errors.append(f"$.state: invalid WAL state {state!r} (expected one of {valid})")

    for ts_field in ("created_at", "updated_at"):
        val = data.get(ts_field)
        if not isinstance(val, str) or not val.strip():
            errors.append(f"$.{ts_field}: expected non-empty ISO timestamp string, got {val!r}")

    deliv_dir = data.get("deliverables_dir")
    if not isinstance(deliv_dir, str) or not deliv_dir.strip():
        errors.append(f"$.deliverables_dir: expected non-empty string, got {deliv_dir!r}")

    for opt_field in _OPTIONAL_STR_FIELDS:
        if opt_field in data and data[opt_field] is not None:
            val = data[opt_field]
            if not isinstance(val, str):
                errors.append(f"$.{opt_field}: expected string or null, got {type(val).__name__}")
            elif opt_field == "manifest_path" and not val.strip():
                errors.append("$.manifest_path: must not be empty string")

    for map_field in _HASH_MAP_FIELDS:
        if map_field in data and data[map_field] is not None:
            val = data[map_field]
            if not isinstance(val, dict) or not all(
                isinstance(k, str) and isinstance(v, str) for k, v in val.items()
            ):
                errors.append(f"$.{map_field}: expected object mapping string -> string")

    return errors


def create_transaction_record(
    *,
    build_id: str,
    deliverables_dir: str | Path = DEFAULT_DELIVERABLES_DIR,
    staging_dir: str | Path | None = None,
    backup_dir: str | Path | None = None,
    pending_manifest_path: str | Path | None = None,
    manifest_path: str | Path | None = DEFAULT_MANIFEST_FILENAME,
    deliv_before_hashes: Mapping[str, str] | None = None,
    staging_hashes: Mapping[str, str] | None = None,
    prev_manifest_sha256: str | None = None,
    new_manifest_sha256: str | None = None,
    previous_build_id: str | None = None,
    expected_manifest_sha256: str | None = None,
    state: WalState | str = WalState.PREPARED,
    ws_root: str | Path | None = None,
) -> dict[str, Any]:
    """Build a normalized, schema-valid WAL record dict ready for persistence."""
    now = _utc_now()
    state_enum = _coerce_wal_state(state)
    root = Path(ws_root).expanduser().resolve() if ws_root is not None else None

    def _fmt(val: str | Path | None) -> str | None:
        if val is None:
            return None
        if root is not None:
            return _normalize_record_path(root, val)
        return normalize_rel_path(str(val))

    record: dict[str, Any] = {
        "schema_version": TRANSACTION_SCHEMA_VERSION,
        "build_id": str(build_id).strip(),
        "state": state_enum.value,
        "created_at": now,
        "updated_at": now,
        "deliverables_dir": _fmt(deliverables_dir) or DEFAULT_DELIVERABLES_DIR,
        "staging_dir": _fmt(staging_dir),
        "backup_dir": _fmt(backup_dir),
        "pending_manifest_path": _fmt(pending_manifest_path),
        "manifest_path": _fmt(manifest_path) if manifest_path is not None else None,
        "deliv_before_hashes": {
            normalize_rel_path(k): str(v) for k, v in (deliv_before_hashes or {}).items()
        },
        "staging_hashes": {
            normalize_rel_path(k): str(v) for k, v in (staging_hashes or {}).items()
        },
        "prev_manifest_sha256": (
            str(prev_manifest_sha256).strip().lower()
            if prev_manifest_sha256 is not None
            else None
        ),
        "new_manifest_sha256": (
            str(new_manifest_sha256).strip().lower()
            if new_manifest_sha256 is not None
            else None
        ),
        "previous_build_id": (
            str(previous_build_id).strip() if previous_build_id is not None else None
        ),
        "expected_manifest_sha256": (
            str(expected_manifest_sha256).strip().lower()
            if expected_manifest_sha256 is not None
            else None
        ),
    }
    errors = validate_transaction_record(record)
    if errors:
        raise ValueError(f"Invalid WAL record: {'; '.join(errors)}")
    return record


def load_transaction_log(ws_root: str | Path) -> tuple[Status, dict[str, Any] | None, str]:
    """Load and validate ``.practicum-transaction.json``.

    Returns ``(status, record, reason)`` where ``status`` is:
    - ``Status.MISSING`` if no transaction log exists
    - ``Status.CORRUPT`` if the log is a symlink, unreadable, invalid UTF-8/JSON,
      empty, or fails schema validation
    - ``Status.PASS`` if valid
    """
    root = Path(ws_root).expanduser().resolve()
    raw_log = root / TRANSACTION_LOG_FILENAME
    if raw_log.is_symlink():
        return (
            Status.CORRUPT,
            None,
            f"Transaction log must not be a symlink: {TRANSACTION_LOG_FILENAME}",
        )
    if not raw_log.exists():
        return Status.MISSING, None, f"Transaction log not found: {raw_log}"
    if not raw_log.is_file():
        return (
            Status.CORRUPT,
            None,
            f"Transaction log path is not a regular file: {raw_log}",
        )

    try:
        raw_bytes = raw_log.read_bytes()
    except OSError as exc:
        return Status.CORRUPT, None, f"Unable to read transaction log: {exc}"

    try:
        text = raw_bytes.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        return Status.CORRUPT, None, f"Invalid UTF-8 in transaction log: {exc.reason}"

    if not text.strip():
        return Status.CORRUPT, None, "Empty transaction log file"

    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        return (
            Status.CORRUPT,
            None,
            f"Invalid JSON in transaction log line {exc.lineno} col {exc.colno}: {exc.msg}",
        )

    errors = validate_transaction_record(data)
    if errors:
        return Status.CORRUPT, None, f"Invalid transaction log schema: {errors[0]}"

    return Status.PASS, data, ""


def write_transaction_log(ws_root: str | Path, record: Mapping[str, Any]) -> Path:
    """Atomically validate and write ``.practicum-transaction.json``."""
    root = Path(ws_root).expanduser().resolve()
    raw_log = root / TRANSACTION_LOG_FILENAME
    if raw_log.is_symlink():
        raise WorkspaceSecurityError(
            f"Refusing to write transaction log through symlink: {raw_log}"
        )
    log_path = transaction_log_path(root)

    now = _utc_now()
    payload: dict[str, Any] = dict(record)
    payload.setdefault("schema_version", TRANSACTION_SCHEMA_VERSION)
    payload.setdefault("created_at", now)
    payload["updated_at"] = payload.get("updated_at") or now

    if isinstance(payload.get("state"), WalState):
        payload["state"] = payload["state"].value

    for path_key in _PATH_FIELDS:
        val = payload.get(path_key)
        if isinstance(val, Path):
            payload[path_key] = _normalize_record_path(root, val)
        elif isinstance(val, str) and val.strip():
            payload[path_key] = _normalize_record_path(root, val)

    for map_key in _HASH_MAP_FIELDS:
        if map_key not in payload:
            payload[map_key] = {}
        elif isinstance(payload[map_key], Mapping):
            payload[map_key] = {
                normalize_rel_path(str(k)): str(v) for k, v in payload[map_key].items()
            }

    for opt_key in (
        "staging_dir",
        "backup_dir",
        "pending_manifest_path",
        "prev_manifest_sha256",
        "new_manifest_sha256",
        "previous_build_id",
        "expected_manifest_sha256",
    ):
        payload.setdefault(opt_key, None)

    for sha_key in _SHA_FIELDS:
        if isinstance(payload.get(sha_key), str):
            payload[sha_key] = payload[sha_key].strip().lower()

    errors = validate_transaction_record(payload)
    if errors:
        raise ValueError(f"Refusing to write invalid WAL record: {'; '.join(errors)}")

    return _atomic_write_json(log_path, payload)


def transition_transaction_state(
    ws_root: str | Path,
    record: Mapping[str, Any],
    new_state: WalState | str,
    **updates: Any,
) -> dict[str, Any]:
    """Atomically transition a WAL record to ``new_state`` with optional field updates."""
    root = Path(ws_root).expanduser().resolve()
    state_enum = _coerce_wal_state(new_state)

    updated = dict(record)
    for key, value in updates.items():
        if key in _PATH_FIELDS and value is not None:
            updated[key] = _normalize_record_path(root, value)
        elif key in _HASH_MAP_FIELDS and isinstance(value, Mapping):
            updated[key] = {normalize_rel_path(str(k)): str(v) for k, v in value.items()}
        elif key in _SHA_FIELDS and value is not None:
            updated[key] = str(value).strip().lower()
        else:
            updated[key] = value

    updated["state"] = state_enum.value
    updated["updated_at"] = _utc_now()
    write_transaction_log(root, updated)
    return updated


def clear_transaction_log(ws_root: str | Path) -> None:
    """Safely remove ``.practicum-transaction.json`` if it exists as a regular file."""
    root = Path(ws_root).expanduser().resolve()
    raw_log = root / TRANSACTION_LOG_FILENAME
    if raw_log.is_symlink():
        raise WorkspaceSecurityError(
            f"Refusing to unlink symlink transaction log: {raw_log}"
        )
    if raw_log.exists():
        raw_log.unlink()


def _is_orphan_dir_name(name: str) -> bool:
    return name.startswith(ORPHAN_STAGING_PREFIX) or name.startswith(ORPHAN_BACKUP_PREFIX)


def _is_orphan_pending_manifest_name(name: str) -> bool:
    return (
        name.startswith(ORPHAN_PENDING_MANIFEST_PREFIX)
        and name.endswith(ORPHAN_PENDING_MANIFEST_SUFFIX)
        and len(name) > len(ORPHAN_PENDING_MANIFEST_PREFIX) + len(ORPHAN_PENDING_MANIFEST_SUFFIX)
    )


def _scan_dir_payload(dir_path: Path) -> tuple[list[str], list[str], list[str]]:
    """List ``(actual_files, actual_dirs, symlinks)`` under ``dir_path`` excluding marker."""
    actual_files: list[str] = []
    actual_dirs: list[str] = []
    symlinks: list[str] = []
    for entry in sorted(dir_path.rglob("*")):
        rel = normalize_rel_path(entry.relative_to(dir_path).as_posix())
        if rel == ".practicum-managed":
            continue
        if entry.is_symlink():
            symlinks.append(rel)
        elif entry.is_dir():
            actual_dirs.append(rel)
        elif entry.is_file():
            actual_files.append(rel)
    return actual_files, actual_dirs, symlinks


def _has_non_marker_entries(dir_path: Path) -> bool:
    if not dir_path.is_dir() or dir_path.is_symlink():
        return False
    for entry in dir_path.rglob("*"):
        rel = normalize_rel_path(entry.relative_to(dir_path).as_posix())
        if rel != ".practicum-managed":
            return True
    return False


def _verify_strict_orphan_marker_hashes(
    dir_path: Path,
    marker: Mapping[str, Any],
    actual_files: list[str],
    actual_dirs: list[str],
    symlinks: list[str],
) -> tuple[bool, str, bool]:
    """Strictly verify ``managed_hashes`` / ``file_hashes`` for orphan cleanup (P0-03).

    Returns ``(ok, error_message, needs_managed_files_backfill)``.
    Non-empty orphan directories MUST have a valid non-empty hash map covering
    100% of files on disk with every SHA-256 matching verbatim.
    """
    if symlinks:
        return False, f"Symlink(s) present inside {dir_path.name}: {', '.join(symlinks[:3])}", False

    if not actual_files and not actual_dirs:
        return True, "", False

    hash_maps: list[tuple[str, dict[str, str]]] = []
    for hash_key in ("managed_hashes", "file_hashes"):
        raw = marker.get(hash_key)
        if raw is None:
            continue
        if not isinstance(raw, dict) or not raw:
            return False, f"Invalid or empty {hash_key} metadata in {dir_path.name}", False
        if not all(isinstance(k, str) and isinstance(v, str) for k, v in raw.items()):
            return False, f"Invalid {hash_key} metadata types in {dir_path.name}", False
        norm_map: dict[str, str] = {}
        for k, v in raw.items():
            rk = normalize_rel_path(k)
            rv = v.strip().lower()
            if not rk or not rv:
                return False, f"Blank key or hash in {hash_key} of {dir_path.name}", False
            norm_map[rk] = rv
        hash_maps.append((hash_key, norm_map))

    if not hash_maps:
        return (
            False,
            f"Missing managed_hashes in {dir_path.name}; refusing deletion of non-empty orphan dir (T98)",
            False,
        )

    actual_file_set = set(actual_files)
    implied_dirs: set[str] = set()
    for hash_key, expected_map in hash_maps:
        if set(expected_map.keys()) != actual_file_set:
            missing = sorted(set(expected_map.keys()) - actual_file_set)
            extra = sorted(actual_file_set - set(expected_map.keys()))
            return (
                False,
                f"{hash_key} coverage mismatch in {dir_path.name} (missing={missing[:3]}, extra={extra[:3]})",
                False,
            )
        for rel in expected_map:
            parts = rel.split("/")
            for i in range(1, len(parts)):
                implied_dirs.add("/".join(parts[:i]))

    extra_dirs = sorted(set(actual_dirs) - implied_dirs)
    if extra_dirs:
        return (
            False,
            f"Unexpected subdirectory(ies) in {dir_path.name}: {', '.join(extra_dirs[:3])}",
            False,
        )

    if isinstance(marker.get("managed_files"), list):
        unmanaged = find_unmanaged_entries(dir_path)
        if unmanaged:
            return (
                False,
                f"Unmanaged entries in {dir_path.name}: {', '.join(unmanaged[:3])}",
                False,
            )
        needs_backfill = False
    else:
        needs_backfill = True

    for rel in actual_files:
        fp = dir_path / rel
        try:
            actual_sha = sha256_file(fp).lower()
        except OSError as exc:
            return False, f"Unable to hash {rel}: {exc}", False
        for hash_key, expected_map in hash_maps:
            if actual_sha != expected_map[rel]:
                return False, f"Hash mismatch for {rel} against {hash_key} (T97)", False

    return True, "", needs_backfill


def cleanup_orphan_temp_dirs(
    ws_root: str | Path,
    *,
    active_names: Iterable[str | Path] = (),
    deliverables_dir: str | Path | None = None,
) -> OrphanCleanupResult:
    """Conservatively remove orphaned build temp artifacts directly under ``ws_root``.

    Scans only entries matching:
    - ``.staging_build-*`` (directories)
    - ``.prev_build-*`` (directories)
    - ``.pending_manifest_build-*.json`` (regular files)

    P0-03 strict preservation rules (T96–T98):
    - Skips any name in ``active_names``.
    - If an incomplete or corrupt ``.practicum-transaction.json`` exists, preserves ALL
      orphan entries without deleting anything.
    - Non-empty orphan directories MUST have a valid ``.practicum-managed`` marker AND
      a non-empty ``managed_hashes`` (or ``file_hashes``) covering 100% of files on disk
      with matching SHA-256 digests.
    - Non-empty ``.prev_build-*`` backups are NEVER deleted when ``deliverables_dir`` is
      missing or empty (only recoverable version).
    - Everything failing any check is preserved and recorded in ``result.preserved``.
    """
    root = Path(ws_root).expanduser().resolve()
    result = OrphanCleanupResult()
    if not root.is_dir():
        return result

    active_set = {
        Path(str(name)).name if ("/" in str(name) or "\\" in str(name)) else str(name)
        for name in active_names
        if str(name).strip()
    }
    active_set.update(
        normalize_rel_path(str(name))
        for name in active_names
        if normalize_rel_path(str(name))
    )

    try:
        children = sorted(root.iterdir(), key=lambda p: p.name)
    except OSError as exc:
        result.errors.append(f"Unable to scan workspace '{root}': {exc}")
        return result

    # Never delete orphan temp artifacts while an incomplete or corrupt WAL exists.
    wal_status, wal_rec, _ = load_transaction_log(root)
    has_active_wal = False
    if wal_status is Status.CORRUPT:
        has_active_wal = True
    elif wal_status is Status.PASS and wal_rec is not None:
        try:
            has_active_wal = _coerce_wal_state(wal_rec["state"]) not in TERMINAL_WAL_STATES
        except ValueError:
            has_active_wal = True

    default_deliv_ref = deliverables_dir if deliverables_dir is not None else DEFAULT_DELIVERABLES_DIR

    for entry in children:
        name = entry.name
        if name in active_set:
            continue

        if _is_orphan_pending_manifest_name(name):
            if has_active_wal or entry.is_symlink() or not entry.is_file():
                result.preserved.append(name)
                continue
            try:
                entry.unlink()
                result.removed.append(name)
            except OSError as exc:
                result.errors.append(f"Failed to remove orphan pending manifest '{name}': {exc}")
                result.preserved.append(name)
            continue

        if not _is_orphan_dir_name(name):
            continue

        if has_active_wal:
            result.preserved.append(name)
            continue

        if entry.is_symlink() or not entry.is_dir():
            result.preserved.append(name)
            continue

        marker = read_managed_marker(entry)
        if marker is None:
            result.preserved.append(name)
            continue

        try:
            actual_files, actual_dirs, symlinks = _scan_dir_payload(entry)
        except OSError as exc:
            result.errors.append(f"Preserved '{name}': unable to scan directory: {exc}")
            result.preserved.append(name)
            continue

        # Never delete a non-empty backup if the formal deliverables directory is missing/empty.
        if name.startswith(ORPHAN_BACKUP_PREFIX) and (actual_files or actual_dirs or symlinks):
            deliv_ref = deliverables_dir if deliverables_dir is not None else (marker.get("deliverables_dir") or default_deliv_ref)
            try:
                deliv_path, _ = _resolve_wal_path(root, deliv_ref)
            except WorkspaceSecurityError:
                deliv_path = None
            if deliv_path is None or not _has_non_marker_entries(deliv_path):
                result.preserved.append(name)
                continue

        hashes_ok, hash_err, needs_backfill = _verify_strict_orphan_marker_hashes(
            entry,
            marker,
            actual_files,
            actual_dirs,
            symlinks,
        )
        if not hashes_ok:
            result.errors.append(f"Preserved '{name}': {hash_err}")
            result.preserved.append(name)
            continue

        try:
            if needs_backfill:
                updated_meta = dict(marker)
                write_managed_marker(entry, updated_meta, files=actual_files)
            removed = safe_rmtree(entry, root, preserve_unmanaged=True)
            if removed:
                result.removed.append(name)
        except (WorkspaceSecurityError, OSError) as exc:
            result.errors.append(f"Preserved '{name}': {exc}")
            result.preserved.append(name)

    return result


def _classify_manifest_state(
    manifest_path: Path | None,
    pending_path: Path | None,
    record: Mapping[str, Any],
    build_id: str,
    state: WalState,
    *,
    backup_exists: bool,
) -> tuple[str, str, dict[str, Any]]:
    """Classify disk ``build_manifest.json`` relative to the WAL transaction.

    Returns ``(classification, reason, details)`` where classification is one of:
    - ``"MATCHES_EXPECTED_NEW"``: commit point crossed -> safe to REDO forward.
    - ``"MATCHES_PREV"``: still on prior release (or first publish) -> safe to UNDO.
    - ``"OTHER"``: ambiguous/conflicting manifest -> halt and preserve everything.
    """
    prev_sha = str(record.get("prev_manifest_sha256") or "").strip().lower()
    prev_bid = str(record.get("previous_build_id") or "").strip()
    expected_new_sha = str(
        record.get("expected_manifest_sha256") or record.get("new_manifest_sha256") or ""
    ).strip().lower()
    explicit_new_sha = str(record.get("new_manifest_sha256") or "").strip().lower()

    if manifest_path is None:
        if not prev_sha and not prev_bid:
            return "MATCHES_PREV", "no_manifest_path", {}
        return "OTHER", "missing_manifest_path", {}

    if manifest_path.is_symlink():
        return "OTHER", "manifest_is_symlink", {}

    if not manifest_path.exists():
        if not prev_sha and not prev_bid:
            return "MATCHES_PREV", "first_publish_no_manifest", {}
        return "OTHER", "expected_previous_manifest_missing", {"expected_prev_manifest_sha256": prev_sha}

    if not manifest_path.is_file():
        return "OTHER", "manifest_not_regular_file", {}

    try:
        actual_sha = sha256_file(manifest_path).lower()
    except OSError as exc:
        return "OTHER", f"manifest_read_error:{exc}", {}

    m_res = load_manifest_strict(manifest_path)

    # 1) Check MATCHES_EXPECTED_NEW (commit point already crossed -> REDO)
    if m_res.status is Status.PASS and m_res.data is not None:
        m_bid = m_res.data.get("build_id")
        if expected_new_sha and actual_sha == expected_new_sha:
            if m_bid is None or m_bid == build_id:
                return "MATCHES_EXPECTED_NEW", "expected_manifest_sha256_match", {"actual_manifest_sha256": actual_sha}
        elif explicit_new_sha and actual_sha != explicit_new_sha:
            pass
        elif m_bid == build_id:
            if pending_path is not None and _is_regular_non_symlink_file(pending_path):
                pending_res = load_manifest_strict(pending_path)
                if pending_res.status is Status.PASS and pending_res.data == m_res.data:
                    return (
                        "MATCHES_EXPECTED_NEW",
                        "pending_manifest_content_match",
                        {"actual_manifest_sha256": actual_sha},
                    )
            elif state is WalState.MANIFEST_COMMITTED and not expected_new_sha:
                return (
                    "MATCHES_EXPECTED_NEW",
                    "committed_build_id_match",
                    {"actual_manifest_sha256": actual_sha},
                )

    # 2) Check MATCHES_PREV (commit point not yet crossed -> UNDO)
    if prev_sha:
        if actual_sha == prev_sha:
            return "MATCHES_PREV", "prev_manifest_sha256_match", {"actual_manifest_sha256": actual_sha}
    elif prev_bid:
        if m_res.status is Status.PASS and m_res.data is not None and m_res.data.get("build_id") == prev_bid:
            return "MATCHES_PREV", "previous_build_id_match", {"actual_manifest_sha256": actual_sha}
    elif (
        state is WalState.PREPARED
        and not backup_exists
        and m_res.status is Status.PASS
        and m_res.data is not None
        and m_res.data.get("build_id") != build_id
    ):
        return "MATCHES_PREV", "legacy_prepared_prior_manifest", {"actual_manifest_sha256": actual_sha}

    details: dict[str, Any] = {"actual_manifest_sha256": actual_sha}
    if expected_new_sha:
        details["expected_new_manifest_sha256"] = expected_new_sha
    if prev_sha:
        details["expected_prev_manifest_sha256"] = prev_sha
    if m_res.status is not Status.PASS:
        details["manifest_error"] = m_res.reason
    elif m_res.data is not None:
        details["manifest_build_id"] = m_res.data.get("build_id")
    return "OTHER", "manifest_mismatch", details


def _check_staging_clean(
    root: Path,
    staging_dir: Path,
    staging_rel: str,
    staging_hashes: Any,
) -> tuple[bool, str, dict[str, Any]]:
    """Verify ``staging_dir`` has no unmanaged entries or post-snapshot edits."""
    if staging_dir.is_symlink() or not staging_dir.is_dir():
        return False, f"Staging path '{staging_rel}' is not a regular directory; preserved.", {}
    if not has_managed_marker(staging_dir):
        return (
            False,
            f"Staging directory '{staging_rel}' lacks valid .practicum-managed marker; preserved for manual inspection.",
            {},
        )
    unmanaged = find_unmanaged_entries(staging_dir)
    if unmanaged:
        return (
            False,
            f"Staging directory '{staging_rel}' contains unmanaged entries ({', '.join(unmanaged[:5])}); preserved for manual inspection.",
            {"unmanaged_entries": unmanaged},
        )
    if isinstance(staging_hashes, dict) and staging_hashes:
        try:
            actual_staging_hashes = snapshot_directory_hashes(root, staging_dir)
        except WorkspaceSecurityError as exc:
            return False, f"Unable to verify staging directory '{staging_rel}': {exc}", {}
        diff = diff_directory_snapshots(staging_hashes, actual_staging_hashes)
        if _has_snapshot_diff(diff):
            return (
                False,
                f"Staging directory '{staging_rel}' was modified after snapshot; preserved for manual inspection.",
                {"staging_diff": diff},
            )
    return True, "", {}


def _redo_committed(
    root: Path,
    record: dict[str, Any],
    state: WalState,
    build_id: str,
    *,
    deliv_dir: Path | None,
    deliv_rel: str,
    backup_dir: Path | None,
    backup_rel: str,
    staging_dir: Path | None,
    staging_rel: str,
    pending_path: Path | None,
    pending_rel: str,
) -> RecoveryResult:
    """REDO forward recovery when disk ``build_manifest.json`` already matches expected new build."""
    preserved_all = [p for p in (deliv_rel, backup_rel, staging_rel, TRANSACTION_LOG_FILENAME) if p]
    staging_hashes = record.get("staging_hashes")

    # Verify deliverables_dir still matches staging_hashes (when recorded).
    if isinstance(staging_hashes, dict) and staging_hashes and deliv_dir is not None:
        try:
            deliv_actual = snapshot_directory_hashes(root, deliv_dir)
        except WorkspaceSecurityError as exc:
            return RecoveryResult(
                status=Status.CONFLICT,
                recovered=False,
                action="conflict_redo_deliverables",
                state=state,
                build_id=build_id,
                message=f"Unable to verify deliverables directory '{deliv_rel}' during REDO: {exc}",
                preserved_paths=preserved_all,
            )
        deliv_diff = diff_directory_snapshots(staging_hashes, deliv_actual)
        if _has_snapshot_diff(deliv_diff):
            return RecoveryResult(
                status=Status.CONFLICT,
                recovered=False,
                action="conflict_redo_deliverables",
                state=state,
                build_id=build_id,
                message=(
                    f"Committed manifest matches '{build_id}', but deliverables directory "
                    f"'{deliv_rel}' was modified; preserving all directories and WAL."
                ),
                preserved_paths=preserved_all,
                details={"deliverables_diff": deliv_diff},
            )

    removed: list[str] = []
    backup_existed = False
    backup_conflict_msg = ""
    backup_conflict_details: dict[str, Any] = {}

    if backup_dir is not None and (backup_dir.exists() or backup_dir.is_symlink()):
        backup_existed = True
        if backup_dir.is_symlink() or not backup_dir.is_dir():
            backup_conflict_msg = f"Backup path '{backup_rel}' is not a regular directory; preserved."
            backup_conflict_details = {"backup_dir": backup_rel}
        else:
            deliv_before_hashes = record.get("deliv_before_hashes")
            if not isinstance(deliv_before_hashes, dict):
                backup_conflict_msg = (
                    f"Backup directory '{backup_rel}' cannot be verified (missing deliv_before_hashes); "
                    "retained at backup location."
                )
                backup_conflict_details = {"backup_dir": backup_rel}
            else:
                try:
                    backup_actual = snapshot_directory_hashes(root, backup_dir)
                except WorkspaceSecurityError as exc:
                    backup_conflict_msg = f"Unable to verify backup directory '{backup_rel}': {exc}"
                    backup_conflict_details = {"backup_dir": backup_rel}
                else:
                    backup_diff = diff_directory_snapshots(deliv_before_hashes, backup_actual)
                    if _has_snapshot_diff(backup_diff):
                        backup_conflict_msg = (
                            f"Build '{build_id}' is committed, but backup directory '{backup_rel}' was "
                            "modified after commit; backup retained for manual inspection."
                        )
                        backup_conflict_details = {"backup_dir": backup_rel, "backup_diff": backup_diff}
                    else:
                        ok_backup, backup_err = _prepare_managed_cleanup_marker(
                            backup_dir,
                            expected_hashes=deliv_before_hashes,
                            build_id=build_id,
                            role="deliverables_backup",
                            allow_missing_marker=False,
                        )
                        if not ok_backup:
                            backup_conflict_msg = (
                                f"Build '{build_id}' is committed, but backup directory '{backup_rel}' "
                                f"cannot be safely deleted ({backup_err}); backup retained."
                            )
                            backup_conflict_details = {"backup_dir": backup_rel}
                        else:
                            try:
                                if safe_rmtree(backup_dir, root, preserve_unmanaged=True):
                                    removed.append(backup_rel)
                            except (WorkspaceSecurityError, OSError) as exc:
                                backup_conflict_msg = (
                                    f"Build '{build_id}' is committed, but failed to remove backup directory "
                                    f"'{backup_rel}': {exc}"
                                )
                                backup_conflict_details = {"backup_dir": backup_rel}

    # Remove clean leftover staging_dir if present.
    if staging_dir is not None and staging_dir.exists() and not staging_dir.is_symlink():
        st_ok, _st_err, _ = _check_staging_clean(root, staging_dir, staging_rel, staging_hashes)
        if st_ok:
            try:
                if safe_rmtree(staging_dir, root, preserve_unmanaged=True):
                    removed.append(staging_rel)
            except (WorkspaceSecurityError, OSError):
                pass

    # Always clean pending_manifest and WAL once commit point is confirmed.
    if pending_path is not None and pending_path.exists():
        unlinked, _ = _unlink_if_regular_file(root, pending_path)
        if unlinked:
            removed.append(pending_rel)

    transition_transaction_state(root, record, WalState.CLEANED)
    clear_transaction_log(root)
    removed.append(TRANSACTION_LOG_FILENAME)

    if backup_conflict_msg:
        return RecoveryResult(
            status=Status.CONFLICT,
            recovered=False,
            action="conflict_committed_backup",
            state=state,
            build_id=build_id,
            message=backup_conflict_msg,
            preserved_paths=[backup_rel] if backup_rel else [],
            removed_paths=removed,
            transaction_state=TransactionState.COMMITTED_WITH_BACKUP,
            details=backup_conflict_details,
        )

    if state is WalState.MANIFEST_COMMITTED:
        action = "finalized_committed"
    elif backup_existed:
        action = "redo_committed"
    else:
        action = "redo_finalized"

    return RecoveryResult(
        status=Status.PASS,
        recovered=True,
        action=action,
        state=state,
        build_id=build_id,
        message=f"Finalized committed transaction '{build_id}' ({action}).",
        removed_paths=removed,
        transaction_state=TransactionState.COMMITTED,
    )


def _undo_incomplete(
    root: Path,
    record: dict[str, Any],
    state: WalState,
    build_id: str,
    *,
    deliv_dir: Path,
    deliv_rel: str,
    backup_dir: Path | None,
    backup_rel: str,
    staging_dir: Path | None,
    staging_rel: str,
    pending_path: Path | None,
    pending_rel: str,
) -> RecoveryResult:
    """UNDO recovery driven strictly by filesystem truth ``(deliv, backup, staging)``."""
    deliv_exists = deliv_dir.exists() or deliv_dir.is_symlink()
    backup_exists = backup_dir is not None and (backup_dir.exists() or backup_dir.is_symlink())
    staging_exists = staging_dir is not None and (staging_dir.exists() or staging_dir.is_symlink())

    preserved = [p for p in (deliv_rel, backup_rel, staging_rel, TRANSACTION_LOG_FILENAME) if p]
    conflict_action = "conflict_prepared" if (state is WalState.PREPARED and not backup_exists) else "conflict_swapped"

    staging_hashes = record.get("staging_hashes")
    deliv_before_hashes = record.get("deliv_before_hashes")
    prev_sha = record.get("prev_manifest_sha256")
    prev_bid = record.get("previous_build_id")

    # Reject symlinks / non-directories for any present directory slot.
    for label, p, exists in (
        (deliv_rel, deliv_dir, deliv_exists),
        (backup_rel, backup_dir, backup_exists),
        (staging_rel, staging_dir, staging_exists),
    ):
        if exists and p is not None and (p.is_symlink() or not p.is_dir()):
            return RecoveryResult(
                status=Status.CONFLICT,
                recovered=False,
                action=conflict_action,
                state=state,
                build_id=build_id,
                message=f"Path '{label}' is not a regular directory; preserved for manual inspection.",
                preserved_paths=preserved,
            )

    # ------------------------------------------------------------------
    # Morphology B (F01 / T99): deliv missing, backup present (staging may exist or not).
    # Covers both crash between rename(deliv->backup) and rename(staging->deliv)
    # AND crash mid-rollback after rename(deliv->trash) before rename(backup->deliv).
    # ------------------------------------------------------------------
    if not deliv_exists and backup_exists and backup_dir is not None:
        if not isinstance(deliv_before_hashes, dict):
            return RecoveryResult(
                status=Status.CONFLICT,
                recovered=False,
                action=conflict_action,
                state=state,
                build_id=build_id,
                message=(
                    f"Cannot restore backup '{backup_rel}' for '{build_id}': "
                    "missing deliv_before_hashes snapshot."
                ),
                preserved_paths=preserved,
            )
        try:
            backup_actual = snapshot_directory_hashes(root, backup_dir)
        except WorkspaceSecurityError as exc:
            return RecoveryResult(
                status=Status.CONFLICT,
                recovered=False,
                action=conflict_action,
                state=state,
                build_id=build_id,
                message=f"Unable to snapshot backup directory '{backup_rel}': {exc}",
                preserved_paths=preserved,
            )
        backup_diff = diff_directory_snapshots(deliv_before_hashes, backup_actual)
        if _has_snapshot_diff(backup_diff):
            return RecoveryResult(
                status=Status.CONFLICT,
                recovered=False,
                action=conflict_action,
                state=state,
                build_id=build_id,
                message=(
                    f"Backup directory '{backup_rel}' was modified during crash window for '{build_id}'; "
                    "preserving all directories."
                ),
                preserved_paths=preserved,
                details={"backup_diff": backup_diff},
            )
        if not deliv_before_hashes and list(backup_dir.iterdir()):
            ok_empty, empty_err = _prepare_managed_cleanup_marker(
                backup_dir,
                expected_hashes={},
                build_id=build_id,
                role="deliverables_backup",
                allow_missing_marker=False,
            )
            if not ok_empty:
                return RecoveryResult(
                    status=Status.CONFLICT,
                    recovered=False,
                    action=conflict_action,
                    state=state,
                    build_id=build_id,
                    message=f"Backup directory '{backup_rel}' contains unmanaged entries: {empty_err}",
                    preserved_paths=preserved,
                )
        if staging_exists and staging_dir is not None:
            st_ok, st_err, st_details = _check_staging_clean(root, staging_dir, staging_rel, staging_hashes)
            if not st_ok:
                return RecoveryResult(
                    status=Status.CONFLICT,
                    recovered=False,
                    action=conflict_action,
                    state=state,
                    build_id=build_id,
                    message=st_err,
                    preserved_paths=preserved,
                    details=st_details,
                )

        removed: list[str] = []
        restored_backup = False
        if deliv_before_hashes:
            try:
                os.rename(backup_dir, deliv_dir)
                restored_backup = True
            except OSError as exc:
                return RecoveryResult(
                    status=Status.FAIL,
                    recovered=False,
                    action="rollback_failed",
                    state=state,
                    build_id=build_id,
                    message=f"Failed to restore backup '{backup_rel}' -> '{deliv_rel}': {exc}",
                    preserved_paths=preserved,
                    transaction_state=TransactionState.ROLLBACK_FAILED,
                )
            post_diff = diff_directory_snapshots(
                deliv_before_hashes, snapshot_directory_hashes(root, deliv_dir)
            )
            if _has_snapshot_diff(post_diff):
                return RecoveryResult(
                    status=Status.FAIL,
                    recovered=False,
                    action="rollback_failed",
                    state=state,
                    build_id=build_id,
                    message=f"Post-restore verification failed for '{deliv_rel}'",
                    preserved_paths=preserved,
                    details={"deliverables_diff": post_diff},
                    transaction_state=TransactionState.ROLLBACK_FAILED,
                )
        else:
            try:
                if safe_rmtree(backup_dir, root, preserve_unmanaged=True):
                    removed.append(backup_rel)
            except (WorkspaceSecurityError, OSError):
                pass

        if staging_exists and staging_dir is not None:
            try:
                if safe_rmtree(staging_dir, root, preserve_unmanaged=True):
                    removed.append(staging_rel)
            except (WorkspaceSecurityError, OSError) as exc:
                return RecoveryResult(
                    status=Status.CONFLICT,
                    recovered=True,
                    action="undo_restored_backup_with_staging",
                    state=state,
                    build_id=build_id,
                    message=f"Restored '{deliv_rel}', but failed to clean '{staging_rel}': {exc}",
                    preserved_paths=[staging_rel, TRANSACTION_LOG_FILENAME],
                    removed_paths=removed,
                    transaction_state=TransactionState.ABORTED,
                )

        if pending_path is not None and pending_path.exists():
            unlinked, _ = _unlink_if_regular_file(root, pending_path)
            if unlinked:
                removed.append(pending_rel)

        transition_transaction_state(root, record, WalState.ROLLED_BACK)
        clear_transaction_log(root)
        removed.append(TRANSACTION_LOG_FILENAME)
        return RecoveryResult(
            status=Status.PASS,
            recovered=True,
            action="undo_restored_backup",
            state=state,
            build_id=build_id,
            message=(
                f"Restored previous deliverables from '{backup_rel}'"
                if restored_backup
                else f"Cleaned empty backup '{backup_rel}'"
            )
            + f" for incomplete transaction '{build_id}'.",
            removed_paths=removed,
            transaction_state=TransactionState.ABORTED,
        )

    # ------------------------------------------------------------------
    # Morphology C (F02 / T100 & F06): deliv present, backup present, staging absent.
    # Second rename finished before WAL advanced to SWAPPED (or normal SWAPPED rollback).
    # ------------------------------------------------------------------
    if deliv_exists and backup_exists and backup_dir is not None and not staging_exists:
        if not isinstance(staging_hashes, dict) or not isinstance(deliv_before_hashes, dict):
            return RecoveryResult(
                status=Status.CONFLICT,
                recovered=False,
                action="conflict_swapped",
                state=state,
                build_id=build_id,
                message=(
                    f"Transaction '{build_id}' lacks required hash snapshots; "
                    "refusing automatic rollback."
                ),
                preserved_paths=preserved,
            )

        try:
            deliv_actual = snapshot_directory_hashes(root, deliv_dir)
            backup_actual = snapshot_directory_hashes(root, backup_dir)
        except WorkspaceSecurityError as exc:
            return RecoveryResult(
                status=Status.CONFLICT,
                recovered=False,
                action="conflict_swapped",
                state=state,
                build_id=build_id,
                message=f"Unable to snapshot directories during rollback: {exc}",
                preserved_paths=preserved,
            )

        deliv_diff = diff_directory_snapshots(staging_hashes, deliv_actual)
        backup_diff = diff_directory_snapshots(deliv_before_hashes, backup_actual)
        if _has_snapshot_diff(deliv_diff) or _has_snapshot_diff(backup_diff):
            return RecoveryResult(
                status=Status.CONFLICT,
                recovered=False,
                action="conflict_swapped",
                state=state,
                build_id=build_id,
                message=(
                    f"Detected user modifications during swap crash window for '{build_id}'; "
                    "preserving both deliverables and backup directories."
                ),
                preserved_paths=preserved,
                details={"deliverables_diff": deliv_diff, "backup_diff": backup_diff},
            )

        if not deliv_before_hashes and list(backup_dir.iterdir()):
            ok_empty, empty_err = _prepare_managed_cleanup_marker(
                backup_dir,
                expected_hashes={},
                build_id=build_id,
                role="deliverables_backup",
                allow_missing_marker=False,
            )
            if not ok_empty:
                return RecoveryResult(
                    status=Status.CONFLICT,
                    recovered=False,
                    action="conflict_swapped",
                    state=state,
                    build_id=build_id,
                    message=f"Backup directory '{backup_rel}' contains unmanaged entries: {empty_err}",
                    preserved_paths=preserved,
                )

        removed = []
        rollback_trash: Path | None = None
        moved_deliv = False
        restored_backup = False
        try:
            rollback_trash = _unique_rollback_trash(root, build_id)
            os.rename(deliv_dir, rollback_trash)
            moved_deliv = True
            if deliv_before_hashes:
                os.rename(backup_dir, deliv_dir)
                restored_backup = True
        except OSError as exc:
            restore_note = ""
            if moved_deliv and rollback_trash is not None and not restored_backup and not deliv_dir.exists():
                try:
                    os.rename(rollback_trash, deliv_dir)
                    restore_note = " (new deliverables restored back in place)"
                except OSError as restore_exc:
                    restore_note = f" (restore also failed: {restore_exc})"
            return RecoveryResult(
                status=Status.FAIL,
                recovered=False,
                action="rollback_failed",
                state=state,
                build_id=build_id,
                message=f"Failed to roll back transaction '{build_id}': {exc}{restore_note}",
                preserved_paths=preserved,
                transaction_state=TransactionState.ROLLBACK_FAILED,
            )

        if restored_backup:
            post_diff = diff_directory_snapshots(
                deliv_before_hashes, snapshot_directory_hashes(root, deliv_dir)
            )
            if _has_snapshot_diff(post_diff):
                return RecoveryResult(
                    status=Status.FAIL,
                    recovered=False,
                    action="rollback_failed",
                    state=state,
                    build_id=build_id,
                    message=f"Post-rollback verification failed for '{deliv_rel}'",
                    preserved_paths=preserved,
                    details={"deliverables_diff": post_diff},
                    transaction_state=TransactionState.ROLLBACK_FAILED,
                )

        if rollback_trash is not None and rollback_trash.exists():
            ok_trash, trash_err = _prepare_managed_cleanup_marker(
                rollback_trash,
                expected_hashes=staging_hashes,
                build_id=build_id,
                role="rollback_trash",
                allow_missing_marker=True,
            )
            if ok_trash:
                try:
                    if safe_rmtree(rollback_trash, root, preserve_unmanaged=True):
                        removed.append(deliv_rel)
                except (WorkspaceSecurityError, OSError) as exc:
                    trash_err = str(exc)
            if trash_err:
                return RecoveryResult(
                    status=Status.CONFLICT,
                    recovered=True,
                    action="rolled_back_swapped_with_trash",
                    state=state,
                    build_id=build_id,
                    message=(
                        f"Rolled back '{deliv_rel}', but failed to clean temp dir "
                        f"'{_rel_or_str(root, rollback_trash)}': {trash_err}"
                    ),
                    preserved_paths=[_rel_or_str(root, rollback_trash)],
                    removed_paths=removed,
                    transaction_state=TransactionState.ABORTED,
                )

        if backup_dir.exists() and not deliv_before_hashes:
            try:
                if safe_rmtree(backup_dir, root, preserve_unmanaged=True):
                    removed.append(backup_rel)
            except (WorkspaceSecurityError, OSError):
                pass

        if pending_path is not None and pending_path.exists():
            unlinked, _ = _unlink_if_regular_file(root, pending_path)
            if unlinked:
                removed.append(pending_rel)

        transition_transaction_state(root, record, WalState.ROLLED_BACK)
        clear_transaction_log(root)
        removed.append(TRANSACTION_LOG_FILENAME)
        return RecoveryResult(
            status=Status.PASS,
            recovered=True,
            action="rolled_back_swapped",
            state=state,
            build_id=build_id,
            message=(
                f"Rolled back incomplete transaction '{build_id}'"
                + (" and restored previous deliverables." if restored_backup else " (removed new deliverables).")
            ),
            removed_paths=removed,
            transaction_state=TransactionState.ABORTED,
        )

    # ------------------------------------------------------------------
    # Morphology A: backup absent, staging present (swap has not started yet,
    # or crash happened after backup->deliv restore before staging cleanup).
    # ------------------------------------------------------------------
    if not backup_exists and staging_exists and staging_dir is not None:
        if isinstance(deliv_before_hashes, dict) and deliv_before_hashes:
            try:
                deliv_actual = snapshot_directory_hashes(root, deliv_dir)
            except WorkspaceSecurityError as exc:
                return RecoveryResult(
                    status=Status.CONFLICT,
                    recovered=False,
                    action=conflict_action,
                    state=state,
                    build_id=build_id,
                    message=f"Unable to verify deliverables directory '{deliv_rel}': {exc}",
                    preserved_paths=preserved,
                )
            deliv_diff = diff_directory_snapshots(deliv_before_hashes, deliv_actual)
            if _has_snapshot_diff(deliv_diff):
                return RecoveryResult(
                    status=Status.CONFLICT,
                    recovered=False,
                    action=conflict_action,
                    state=state,
                    build_id=build_id,
                    message=(
                        f"Deliverables directory '{deliv_rel}' does not match deliv_before_hashes "
                        f"for '{build_id}'; preserved for manual inspection."
                    ),
                    preserved_paths=preserved,
                    details={"deliverables_diff": deliv_diff},
                )

        st_ok, st_err, st_details = _check_staging_clean(root, staging_dir, staging_rel, staging_hashes)
        if not st_ok:
            return RecoveryResult(
                status=Status.CONFLICT,
                recovered=False,
                action=conflict_action,
                state=state,
                build_id=build_id,
                message=st_err,
                preserved_paths=preserved,
                details=st_details,
            )

        removed = []
        try:
            if safe_rmtree(staging_dir, root, preserve_unmanaged=True):
                removed.append(staging_rel)
        except (WorkspaceSecurityError, OSError) as exc:
            return RecoveryResult(
                status=Status.CONFLICT,
                recovered=False,
                action=conflict_action,
                state=state,
                build_id=build_id,
                message=f"Refusing to remove staging directory '{staging_rel}': {exc}",
                preserved_paths=[staging_rel, TRANSACTION_LOG_FILENAME],
            )

        if pending_path is not None and pending_path.exists():
            unlinked, unlink_err = _unlink_if_regular_file(root, pending_path)
            if unlink_err is not None:
                return RecoveryResult(
                    status=Status.CONFLICT,
                    recovered=False,
                    action=conflict_action,
                    state=state,
                    build_id=build_id,
                    message=unlink_err,
                    removed_paths=removed,
                    preserved_paths=[pending_rel, TRANSACTION_LOG_FILENAME],
                )
            if unlinked:
                removed.append(pending_rel)

        transition_transaction_state(
            root, record, WalState.ABORTED if state is WalState.PREPARED else WalState.ROLLED_BACK
        )
        clear_transaction_log(root)
        removed.append(TRANSACTION_LOG_FILENAME)
        return RecoveryResult(
            status=Status.PASS,
            recovered=True,
            action="cleaned_prepared",
            state=state,
            build_id=build_id,
            message=f"Cleaned incomplete transaction '{build_id}'.",
            removed_paths=removed,
            transaction_state=TransactionState.ABORTED,
        )

    # ------------------------------------------------------------------
    # Morphology D & E: both backup and staging are absent.
    # ------------------------------------------------------------------
    if not backup_exists and not staging_exists:
        is_first_publish = not prev_sha and not prev_bid and not deliv_before_hashes
        if (
            deliv_exists
            and is_first_publish
            and isinstance(staging_hashes, dict)
            and staging_hashes
        ):
            try:
                deliv_actual = snapshot_directory_hashes(root, deliv_dir)
            except WorkspaceSecurityError as exc:
                return RecoveryResult(
                    status=Status.CONFLICT,
                    recovered=False,
                    action="conflict_swapped",
                    state=state,
                    build_id=build_id,
                    message=f"Unable to verify deliverables directory '{deliv_rel}': {exc}",
                    preserved_paths=preserved,
                )
            deliv_diff = diff_directory_snapshots(staging_hashes, deliv_actual)
            if not _has_snapshot_diff(deliv_diff):
                # Morphology D: First-time publish uncommitted deliverables -> remove safely.
                removed = []
                rollback_trash = _unique_rollback_trash(root, build_id)
                try:
                    os.rename(deliv_dir, rollback_trash)
                except OSError as exc:
                    return RecoveryResult(
                        status=Status.FAIL,
                        recovered=False,
                        action="rollback_failed",
                        state=state,
                        build_id=build_id,
                        message=f"Failed to roll back first-publish '{deliv_rel}': {exc}",
                        preserved_paths=preserved,
                        transaction_state=TransactionState.ROLLBACK_FAILED,
                    )
                ok_trash, trash_err = _prepare_managed_cleanup_marker(
                    rollback_trash,
                    expected_hashes=staging_hashes,
                    build_id=build_id,
                    role="rollback_trash",
                    allow_missing_marker=True,
                )
                if ok_trash:
                    try:
                        if safe_rmtree(rollback_trash, root, preserve_unmanaged=True):
                            removed.append(deliv_rel)
                    except (WorkspaceSecurityError, OSError) as exc:
                        trash_err = str(exc)
                if trash_err:
                    return RecoveryResult(
                        status=Status.CONFLICT,
                        recovered=True,
                        action="rolled_back_swapped_with_trash",
                        state=state,
                        build_id=build_id,
                        message=(
                            f"Rolled back '{deliv_rel}', but failed to clean temp dir "
                            f"'{_rel_or_str(root, rollback_trash)}': {trash_err}"
                        ),
                        preserved_paths=[_rel_or_str(root, rollback_trash)],
                        removed_paths=removed,
                        transaction_state=TransactionState.ABORTED,
                    )
                if pending_path is not None and pending_path.exists():
                    unlinked, _ = _unlink_if_regular_file(root, pending_path)
                    if unlinked:
                        removed.append(pending_rel)
                transition_transaction_state(root, record, WalState.ROLLED_BACK)
                clear_transaction_log(root)
                removed.append(TRANSACTION_LOG_FILENAME)
                return RecoveryResult(
                    status=Status.PASS,
                    recovered=True,
                    action="rolled_back_swapped",
                    state=state,
                    build_id=build_id,
                    message=f"Rolled back uncommitted first-publish transaction '{build_id}'.",
                    removed_paths=removed,
                    transaction_state=TransactionState.ABORTED,
                )
            # If deliv does not match staging_hashes, fall through to conflict check.
            return RecoveryResult(
                status=Status.CONFLICT,
                recovered=False,
                action="conflict_swapped",
                state=state,
                build_id=build_id,
                message=(
                    f"Uncommitted deliverables '{deliv_rel}' were modified for '{build_id}'; "
                    "preserved for manual inspection."
                ),
                preserved_paths=preserved,
                details={"deliverables_diff": deliv_diff},
            )

        # Morphology E: already rolled back (or empty PREPARED) -> idempotent cleanup.
        if isinstance(deliv_before_hashes, dict) and deliv_before_hashes:
            try:
                deliv_actual = snapshot_directory_hashes(root, deliv_dir)
            except WorkspaceSecurityError as exc:
                return RecoveryResult(
                    status=Status.CONFLICT,
                    recovered=False,
                    action=conflict_action,
                    state=state,
                    build_id=build_id,
                    message=f"Unable to verify deliverables directory '{deliv_rel}': {exc}",
                    preserved_paths=preserved,
                )
            deliv_diff = diff_directory_snapshots(deliv_before_hashes, deliv_actual)
            if _has_snapshot_diff(deliv_diff):
                return RecoveryResult(
                    status=Status.CONFLICT,
                    recovered=False,
                    action=conflict_action,
                    state=state,
                    build_id=build_id,
                    message=(
                        f"Deliverables directory '{deliv_rel}' does not match deliv_before_hashes "
                        f"for '{build_id}'; preserved for manual inspection."
                    ),
                    preserved_paths=preserved,
                    details={"deliverables_diff": deliv_diff},
                )
        elif deliv_exists and state is not WalState.PREPARED and _has_non_marker_entries(deliv_dir):
            return RecoveryResult(
                status=Status.CONFLICT,
                recovered=False,
                action="conflict_swapped",
                state=state,
                build_id=build_id,
                message=(
                    f"Deliverables directory '{deliv_rel}' is non-empty with empty "
                    f"deliv_before_hashes for '{build_id}'; preserved for manual inspection."
                ),
                preserved_paths=preserved,
            )

        removed = []
        if pending_path is not None and pending_path.exists():
            unlinked, unlink_err = _unlink_if_regular_file(root, pending_path)
            if unlink_err is not None:
                return RecoveryResult(
                    status=Status.CONFLICT,
                    recovered=False,
                    action=conflict_action,
                    state=state,
                    build_id=build_id,
                    message=unlink_err,
                    removed_paths=removed,
                    preserved_paths=[pending_rel, TRANSACTION_LOG_FILENAME],
                )
            if unlinked:
                removed.append(pending_rel)

        transition_transaction_state(
            root, record, WalState.ABORTED if state is WalState.PREPARED else WalState.ROLLED_BACK
        )
        clear_transaction_log(root)
        removed.append(TRANSACTION_LOG_FILENAME)
        return RecoveryResult(
            status=Status.PASS,
            recovered=True,
            action=("cleaned_prepared" if state is WalState.PREPARED else "undo_finalized"),
            state=state,
            build_id=build_id,
            message=(
                f"Cleaned incomplete PREPARED transaction '{build_id}'."
                if state is WalState.PREPARED
                else f"Finalized already-rolled-back transaction '{build_id}'."
            ),
            removed_paths=removed,
            transaction_state=TransactionState.ABORTED,
        )

    # Unexpected triple state (deliv + backup + staging all exist simultaneously).
    return RecoveryResult(
        status=Status.CONFLICT,
        recovered=False,
        action=conflict_action,
        state=state,
        build_id=build_id,
        message=(
            f"Ambiguous filesystem state for transaction '{build_id}' "
            "(deliverables, backup, and staging all exist); preserving all directories."
        ),
        preserved_paths=preserved,
    )


def recover_incomplete_transactions(
    ws_root: str | Path,
    deliverables_dir: str | Path | None = None,
    *,
    manifest_path: str | Path | None = None,
) -> RecoveryResult:
    """Inspect ``.practicum-transaction.json`` and recover via filesystem-truth UNDO/REDO.

    Idempotent state machine driven by the 4-tuple ``(deliv, backup, staging, manifest)``:
    - ``MISSING``: no incomplete transaction; runs ``cleanup_orphan_temp_dirs``.
    - ``CORRUPT``: refuses to delete anything; returns ``Status.CORRUPT``.
    - ``CLEANED`` / ``ABORTED`` / ``ROLLED_BACK``: clears residual log.
    - ``MATCHES_EXPECTED_NEW`` (commit point crossed): REDO forward — verifies
      deliverables match ``staging_hashes`` (if recorded), deletes unmodified
      backup (or retains backup with ``COMMITTED_WITH_BACKUP`` + ``CONFLICT``),
      clears ``pending_manifest`` and WAL.
    - ``MATCHES_PREV`` (or first publish with no manifest): UNDO backward based
      on actual disk directories (Morphologies A–E), handling crashes between
      ``rename(deliv->backup)`` and ``rename(staging->deliv)`` (F01/T99),
      after second rename before WAL update (F02/T100), mid-recovery (T104),
      and repeated calls idempotently (T105). Never overwrites user modifications.
    - ``OTHER``: preserves all directories and WAL, returning ``Status.CONFLICT``.
    """
    root = Path(ws_root).expanduser().resolve()
    log_status, record, reason = load_transaction_log(root)

    if log_status is Status.MISSING:
        orphan_res = cleanup_orphan_temp_dirs(root, deliverables_dir=deliverables_dir)
        return RecoveryResult(
            status=Status.PASS,
            recovered=False,
            action="none",
            message="No incomplete transaction log found.",
            removed_paths=list(orphan_res.removed),
            preserved_paths=list(orphan_res.preserved),
            details={"orphan_cleanup": orphan_res.to_dict()},
        )

    if log_status is Status.CORRUPT or record is None:
        return RecoveryResult(
            status=Status.CORRUPT,
            recovered=False,
            action="corrupt_log",
            message=(
                f"Corrupt transaction log '{TRANSACTION_LOG_FILENAME}'; refusing automatic cleanup. "
                f"Manual inspection required: {reason}"
            ),
            preserved_paths=[TRANSACTION_LOG_FILENAME],
        )

    state = _coerce_wal_state(record["state"])
    build_id = str(record["build_id"])

    if state in TERMINAL_WAL_STATES:
        clear_transaction_log(root)
        return RecoveryResult(
            status=Status.PASS,
            recovered=True,
            action="cleared_terminal",
            state=state,
            build_id=build_id,
            message=f"Cleared residual terminal transaction log ({state.value}).",
            removed_paths=[TRANSACTION_LOG_FILENAME],
        )

    if state not in (WalState.PREPARED, WalState.SWAPPED, WalState.MANIFEST_COMMITTED):
        return RecoveryResult(
            status=Status.CORRUPT,
            recovered=False,
            action="corrupt_log",
            state=state,
            build_id=build_id,
            message=f"Unhandled WAL state: {state!r}",
            preserved_paths=[TRANSACTION_LOG_FILENAME],
        )

    conflict_action = (
        "conflict_committed_manifest"
        if state is WalState.MANIFEST_COMMITTED
        else ("conflict_prepared" if state is WalState.PREPARED else "conflict_swapped")
    )

    try:
        wal_deliv_dir, wal_deliv_rel = _resolve_wal_path(root, record.get("deliverables_dir"))
        if deliverables_dir is not None:
            arg_deliv_dir, arg_deliv_rel = _resolve_wal_path(root, deliverables_dir)
            if arg_deliv_dir != wal_deliv_dir:
                return RecoveryResult(
                    status=Status.CONFLICT,
                    recovered=False,
                    action=conflict_action,
                    state=state,
                    build_id=build_id,
                    message=(
                        f"Requested deliverables_dir '{arg_deliv_rel}' does not match WAL "
                        f"deliverables_dir '{wal_deliv_rel}'; refusing recovery."
                    ),
                    preserved_paths=[wal_deliv_rel, TRANSACTION_LOG_FILENAME],
                )
        deliv_dir, deliv_rel = wal_deliv_dir, wal_deliv_rel
        backup_dir, backup_rel = _resolve_wal_path(root, record.get("backup_dir"))
        staging_dir, staging_rel = _resolve_wal_path(root, record.get("staging_dir"))
        pending_path, pending_rel = _resolve_wal_path(root, record.get("pending_manifest_path"))
        manifest_ref = (
            manifest_path
            if manifest_path is not None
            else (record.get("manifest_path") or DEFAULT_MANIFEST_FILENAME)
        )
        resolved_manifest_path, manifest_rel = _resolve_wal_path(root, manifest_ref)
    except WorkspaceSecurityError as exc:
        return RecoveryResult(
            status=Status.CONFLICT,
            recovered=False,
            action=conflict_action,
            state=state,
            build_id=build_id,
            message=f"Unsafe path in {state.value} transaction log; refusing recovery: {exc}",
            preserved_paths=[TRANSACTION_LOG_FILENAME],
        )

    assert deliv_dir is not None
    backup_exists = backup_dir is not None and (backup_dir.exists() or backup_dir.is_symlink())
    manifest_state, manifest_reason, manifest_details = _classify_manifest_state(
        resolved_manifest_path,
        pending_path,
        record,
        build_id,
        state,
        backup_exists=backup_exists,
    )

    if manifest_state == "MATCHES_EXPECTED_NEW":
        return _redo_committed(
            root,
            record,
            state,
            build_id,
            deliv_dir=deliv_dir,
            deliv_rel=deliv_rel,
            backup_dir=backup_dir,
            backup_rel=backup_rel,
            staging_dir=staging_dir,
            staging_rel=staging_rel,
            pending_path=pending_path,
            pending_rel=pending_rel,
        )

    if manifest_state == "MATCHES_PREV":
        return _undo_incomplete(
            root,
            record,
            state,
            build_id,
            deliv_dir=deliv_dir,
            deliv_rel=deliv_rel,
            backup_dir=backup_dir,
            backup_rel=backup_rel,
            staging_dir=staging_dir,
            staging_rel=staging_rel,
            pending_path=pending_path,
            pending_rel=pending_rel,
        )

    preserved = [p for p in (deliv_rel, backup_rel, staging_rel, TRANSACTION_LOG_FILENAME) if p]
    return RecoveryResult(
        status=Status.CONFLICT,
        recovered=False,
        action=("conflict_committed_manifest" if state is WalState.MANIFEST_COMMITTED else "conflict_swapped"),
        state=state,
        build_id=build_id,
        message=(
            f"Manifest '{manifest_rel}' matches neither previous nor expected new build "
            f"for transaction '{build_id}' ({manifest_reason}); preserving all directories."
        ),
        preserved_paths=preserved,
        details=manifest_details,
    )
