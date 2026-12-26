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

    for opt_key in ("staging_dir", "backup_dir", "pending_manifest_path", "prev_manifest_sha256", "new_manifest_sha256"):
        payload.setdefault(opt_key, None)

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
        elif key in ("prev_manifest_sha256", "new_manifest_sha256") and value is not None:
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


def _verify_optional_marker_hashes(dir_path: Path, marker: Mapping[str, Any]) -> tuple[bool, str]:
    """Verify optional hash map inside ``.practicum-managed`` if present."""
    for hash_key in ("managed_hashes", "file_hashes"):
        expected = marker.get(hash_key)
        if expected is None:
            continue
        if not isinstance(expected, dict) or not all(
            isinstance(k, str) and isinstance(v, str) for k, v in expected.items()
        ):
            return False, f"Invalid {hash_key} metadata in {dir_path.name}"
        for rel_raw, exp_sha in expected.items():
            rel = normalize_rel_path(rel_raw)
            fp = dir_path / rel
            if not fp.exists() or fp.is_symlink() or not fp.is_file():
                return False, f"Tracked file missing or symlinked: {rel}"
            try:
                actual_sha = sha256_file(fp)
            except OSError as exc:
                return False, f"Unable to hash {rel}: {exc}"
            if actual_sha.lower() != exp_sha.strip().lower():
                return False, f"Hash mismatch for {rel}"
    return True, ""


def cleanup_orphan_temp_dirs(
    ws_root: str | Path,
    *,
    active_names: Iterable[str | Path] = (),
) -> OrphanCleanupResult:
    """Conservatively remove orphaned build temp artifacts directly under ``ws_root``.

    Scans only entries matching:
    - ``.staging_build-*`` (directories)
    - ``.prev_build-*`` (directories)
    - ``.pending_manifest_build-*.json`` (regular files)

    Skips any name in ``active_names``. Directories are deleted ONLY when they
    are non-symlinks, carry a valid ``.practicum-managed`` marker, have zero
    unmanaged entries, and pass optional marker hash verification. Everything
    else is preserved and recorded in ``result.preserved`` (T96).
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
    # Also retain normalized relative strings if caller passed full names.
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

    for entry in children:
        name = entry.name
        if name in active_set:
            continue

        if _is_orphan_pending_manifest_name(name):
            if entry.is_symlink() or not entry.is_file():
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

        if entry.is_symlink() or not entry.is_dir():
            result.preserved.append(name)
            continue

        marker = read_managed_marker(entry)
        if marker is None:
            result.preserved.append(name)
            continue

        unmanaged = find_unmanaged_entries(entry)
        if unmanaged:
            result.preserved.append(name)
            continue

        hashes_ok, hash_err = _verify_optional_marker_hashes(entry, marker)
        if not hashes_ok:
            result.errors.append(f"Preserved '{name}': {hash_err}")
            result.preserved.append(name)
            continue

        try:
            removed = safe_rmtree(entry, root, preserve_unmanaged=True)
            if removed:
                result.removed.append(name)
        except (WorkspaceSecurityError, OSError) as exc:
            result.errors.append(f"Preserved '{name}': {exc}")
            result.preserved.append(name)

    return result


def _recover_prepared(
    root: Path,
    record: dict[str, Any],
    build_id: str,
) -> RecoveryResult:
    try:
        staging_dir, staging_rel = _resolve_wal_path(root, record.get("staging_dir"))
        pending_path, pending_rel = _resolve_wal_path(root, record.get("pending_manifest_path"))
    except WorkspaceSecurityError as exc:
        return RecoveryResult(
            status=Status.CONFLICT,
            recovered=False,
            action="conflict_prepared",
            state=WalState.PREPARED,
            build_id=build_id,
            message=f"Unsafe path in PREPARED transaction log; refusing recovery: {exc}",
            preserved_paths=[TRANSACTION_LOG_FILENAME],
        )

    removed: list[str] = []
    if staging_dir is not None and (staging_dir.exists() or staging_dir.is_symlink()):
        if staging_dir.is_symlink() or not staging_dir.is_dir():
            return RecoveryResult(
                status=Status.CONFLICT,
                recovered=False,
                action="conflict_prepared",
                state=WalState.PREPARED,
                build_id=build_id,
                message=f"Staging path '{staging_rel}' is not a regular directory; preserved.",
                preserved_paths=[staging_rel, TRANSACTION_LOG_FILENAME],
            )

        if not has_managed_marker(staging_dir):
            return RecoveryResult(
                status=Status.CONFLICT,
                recovered=False,
                action="conflict_prepared",
                state=WalState.PREPARED,
                build_id=build_id,
                message=(
                    f"Staging directory '{staging_rel}' lacks valid .practicum-managed marker; "
                    "preserved for manual inspection."
                ),
                preserved_paths=[staging_rel, TRANSACTION_LOG_FILENAME],
            )

        unmanaged = find_unmanaged_entries(staging_dir)
        if unmanaged:
            return RecoveryResult(
                status=Status.CONFLICT,
                recovered=False,
                action="conflict_prepared",
                state=WalState.PREPARED,
                build_id=build_id,
                message=(
                    f"Staging directory '{staging_rel}' contains unmanaged entries "
                    f"({', '.join(unmanaged[:5])}); preserved for manual inspection."
                ),
                preserved_paths=[staging_rel, TRANSACTION_LOG_FILENAME],
                details={"unmanaged_entries": unmanaged},
            )

        recorded_staging_hashes = record.get("staging_hashes")
        if isinstance(recorded_staging_hashes, dict) and recorded_staging_hashes:
            try:
                actual_staging_hashes = snapshot_directory_hashes(root, staging_dir)
            except WorkspaceSecurityError as exc:
                return RecoveryResult(
                    status=Status.CONFLICT,
                    recovered=False,
                    action="conflict_prepared",
                    state=WalState.PREPARED,
                    build_id=build_id,
                    message=f"Unable to verify staging directory '{staging_rel}': {exc}",
                    preserved_paths=[staging_rel, TRANSACTION_LOG_FILENAME],
                )
            diff = diff_directory_snapshots(recorded_staging_hashes, actual_staging_hashes)
            if _has_snapshot_diff(diff):
                return RecoveryResult(
                    status=Status.CONFLICT,
                    recovered=False,
                    action="conflict_prepared",
                    state=WalState.PREPARED,
                    build_id=build_id,
                    message=(
                        f"Staging directory '{staging_rel}' was modified after PREPARED snapshot; "
                        "preserved for manual inspection."
                    ),
                    preserved_paths=[staging_rel, TRANSACTION_LOG_FILENAME],
                    details={"staging_diff": diff},
                )

        try:
            if safe_rmtree(staging_dir, root, preserve_unmanaged=True):
                removed.append(staging_rel)
        except (WorkspaceSecurityError, OSError) as exc:
            return RecoveryResult(
                status=Status.CONFLICT,
                recovered=False,
                action="conflict_prepared",
                state=WalState.PREPARED,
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
                action="conflict_prepared",
                state=WalState.PREPARED,
                build_id=build_id,
                message=unlink_err,
                removed_paths=removed,
                preserved_paths=[pending_rel, TRANSACTION_LOG_FILENAME],
            )
        if unlinked:
            removed.append(pending_rel)

    transition_transaction_state(root, record, WalState.ABORTED)
    clear_transaction_log(root)
    removed.append(TRANSACTION_LOG_FILENAME)
    return RecoveryResult(
        status=Status.PASS,
        recovered=True,
        action="cleaned_prepared",
        state=WalState.PREPARED,
        build_id=build_id,
        message=f"Cleaned incomplete PREPARED transaction '{build_id}'.",
        removed_paths=removed,
        transaction_state=TransactionState.ABORTED,
    )


def _recover_swapped(
    root: Path,
    record: dict[str, Any],
    build_id: str,
    deliverables_dir: str | Path | None,
    manifest_path_override: str | Path | None,
) -> RecoveryResult:
    try:
        wal_deliv_dir, wal_deliv_rel = _resolve_wal_path(root, record.get("deliverables_dir"))
        if deliverables_dir is not None:
            arg_deliv_dir, arg_deliv_rel = _resolve_wal_path(root, deliverables_dir)
            if arg_deliv_dir != wal_deliv_dir:
                return RecoveryResult(
                    status=Status.CONFLICT,
                    recovered=False,
                    action="conflict_swapped",
                    state=WalState.SWAPPED,
                    build_id=build_id,
                    message=(
                        f"Requested deliverables_dir '{arg_deliv_rel}' does not match WAL "
                        f"deliverables_dir '{wal_deliv_rel}'; refusing rollback."
                    ),
                    preserved_paths=[wal_deliv_rel, TRANSACTION_LOG_FILENAME],
                )
        deliv_dir, deliv_rel = wal_deliv_dir, wal_deliv_rel
        backup_dir, backup_rel = _resolve_wal_path(root, record.get("backup_dir"))
        staging_dir, staging_rel = _resolve_wal_path(root, record.get("staging_dir"))
        pending_path, pending_rel = _resolve_wal_path(root, record.get("pending_manifest_path"))
        manifest_ref = (
            manifest_path_override
            if manifest_path_override is not None
            else (record.get("manifest_path") or DEFAULT_MANIFEST_FILENAME)
        )
        manifest_path, manifest_rel = _resolve_wal_path(root, manifest_ref)
    except WorkspaceSecurityError as exc:
        return RecoveryResult(
            status=Status.CONFLICT,
            recovered=False,
            action="conflict_swapped",
            state=WalState.SWAPPED,
            build_id=build_id,
            message=f"Unsafe path in SWAPPED transaction log; refusing rollback: {exc}",
            preserved_paths=[TRANSACTION_LOG_FILENAME],
        )

    assert deliv_dir is not None
    preserved = [p for p in (deliv_rel, backup_rel, TRANSACTION_LOG_FILENAME) if p]

    staging_hashes = record.get("staging_hashes")
    deliv_before_hashes = record.get("deliv_before_hashes")
    if not isinstance(staging_hashes, dict) or not isinstance(deliv_before_hashes, dict):
        return RecoveryResult(
            status=Status.CONFLICT,
            recovered=False,
            action="conflict_swapped",
            state=WalState.SWAPPED,
            build_id=build_id,
            message=(
                f"SWAPPED transaction '{build_id}' lacks required hash snapshots; "
                "refusing automatic rollback."
            ),
            preserved_paths=preserved,
        )

    try:
        deliv_actual = snapshot_directory_hashes(root, deliv_dir)
        backup_actual = snapshot_directory_hashes(root, backup_dir) if backup_dir is not None else {}
    except WorkspaceSecurityError as exc:
        return RecoveryResult(
            status=Status.CONFLICT,
            recovered=False,
            action="conflict_swapped",
            state=WalState.SWAPPED,
            build_id=build_id,
            message=f"Unable to snapshot directories during SWAPPED recovery: {exc}",
            preserved_paths=preserved,
        )

    deliv_diff = diff_directory_snapshots(staging_hashes, deliv_actual)
    backup_diff = diff_directory_snapshots(deliv_before_hashes, backup_actual)
    if _has_snapshot_diff(deliv_diff) or _has_snapshot_diff(backup_diff):
        return RecoveryResult(
            status=Status.CONFLICT,
            recovered=False,
            action="conflict_swapped",
            state=WalState.SWAPPED,
            build_id=build_id,
            message=(
                f"Detected user modifications during SWAPPED crash window for '{build_id}'; "
                "preserving both deliverables and backup directories."
            ),
            preserved_paths=preserved,
            details={"deliverables_diff": deliv_diff, "backup_diff": backup_diff},
        )

    # Check manifest consistency against prev_manifest_sha256 to avoid desyncing
    # if the process died right after replacing build_manifest.json but before
    # advancing WAL to MANIFEST_COMMITTED.
    prev_manifest_sha = record.get("prev_manifest_sha256")
    if manifest_path is not None:
        if prev_manifest_sha:
            if not _is_regular_non_symlink_file(manifest_path):
                return RecoveryResult(
                    status=Status.CONFLICT,
                    recovered=False,
                    action="conflict_swapped",
                    state=WalState.SWAPPED,
                    build_id=build_id,
                    message=(
                        f"Expected previous manifest '{manifest_rel}' is missing; "
                        "preserving directories for manual inspection."
                    ),
                    preserved_paths=preserved,
                )
            cur_manifest_sha = sha256_file(manifest_path)
            if cur_manifest_sha.lower() != prev_manifest_sha.strip().lower():
                return RecoveryResult(
                    status=Status.CONFLICT,
                    recovered=False,
                    action="conflict_swapped",
                    state=WalState.SWAPPED,
                    build_id=build_id,
                    message=(
                        f"Manifest '{manifest_rel}' changed after swap (expected prev sha256 "
                        f"{prev_manifest_sha[:12]}, got {cur_manifest_sha[:12]}); "
                        "refusing rollback to avoid desync."
                    ),
                    preserved_paths=preserved,
                    details={
                        "expected_prev_manifest_sha256": prev_manifest_sha,
                        "actual_manifest_sha256": cur_manifest_sha,
                    },
                )
        elif manifest_path.exists():
            return RecoveryResult(
                status=Status.CONFLICT,
                recovered=False,
                action="conflict_swapped",
                state=WalState.SWAPPED,
                build_id=build_id,
                message=(
                    f"Manifest '{manifest_rel}' appeared unexpectedly before SWAPPED rollback; "
                    "preserving directories to avoid desync."
                ),
                preserved_paths=preserved,
            )

    # If backup_dir is empty of files, still guard against user-created empty subdirectories.
    if backup_dir is not None and backup_dir.exists() and not deliv_before_hashes:
        if backup_dir.is_symlink() or not backup_dir.is_dir():
            return RecoveryResult(
                status=Status.CONFLICT,
                recovered=False,
                action="conflict_swapped",
                state=WalState.SWAPPED,
                build_id=build_id,
                message=f"Backup path '{backup_rel}' is not a regular directory; preserved.",
                preserved_paths=preserved,
            )
        backup_entries = list(backup_dir.iterdir())
        if backup_entries:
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
                    state=WalState.SWAPPED,
                    build_id=build_id,
                    message=f"Backup directory '{backup_rel}' contains unmanaged entries: {empty_err}",
                    preserved_paths=preserved,
                )

    removed: list[str] = []
    rollback_trash: Path | None = None
    moved_deliv = False
    restored_backup = False
    try:
        if deliv_dir.exists():
            rollback_trash = _unique_rollback_trash(root, build_id)
            os.rename(deliv_dir, rollback_trash)
            moved_deliv = True

        if backup_dir is not None and backup_dir.exists() and deliv_before_hashes:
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
            state=WalState.SWAPPED,
            build_id=build_id,
            message=f"Failed to roll back SWAPPED transaction '{build_id}': {exc}{restore_note}",
            preserved_paths=preserved,
            transaction_state=TransactionState.ROLLBACK_FAILED,
        )

    # Remove the rolled-back new deliverables staging copy.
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
            # Rollback itself succeeded; note cleanup issue via preserved_paths.
            return RecoveryResult(
                status=Status.CONFLICT,
                recovered=True,
                action="rolled_back_swapped_with_trash",
                state=WalState.SWAPPED,
                build_id=build_id,
                message=(
                    f"Rolled back '{deliv_rel}', but failed to clean temp dir "
                    f"'{_rel_or_str(root, rollback_trash)}': {trash_err}"
                ),
                preserved_paths=[_rel_or_str(root, rollback_trash)],
                removed_paths=removed,
                transaction_state=TransactionState.ABORTED,
            )

    # If backup_dir originally had no files (empty/marker-only dir), remove it now.
    if backup_dir is not None and backup_dir.exists() and not deliv_before_hashes:
        try:
            if safe_rmtree(backup_dir, root, preserve_unmanaged=True):
                removed.append(backup_rel)
        except (WorkspaceSecurityError, OSError):
            pass

    # If staging_dir somehow remains and is clean, remove it.
    if staging_dir is not None and staging_dir.exists() and has_managed_marker(staging_dir):
        if not find_unmanaged_entries(staging_dir):
            try:
                if safe_rmtree(staging_dir, root, preserve_unmanaged=True):
                    removed.append(staging_rel)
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
        state=WalState.SWAPPED,
        build_id=build_id,
        message=(
            f"Rolled back incomplete SWAPPED transaction '{build_id}'"
            + (" and restored previous deliverables." if restored_backup else " (removed new deliverables).")
        ),
        removed_paths=removed,
        transaction_state=TransactionState.ABORTED,
    )


def _recover_manifest_committed(
    root: Path,
    record: dict[str, Any],
    build_id: str,
    manifest_path_override: str | Path | None,
) -> RecoveryResult:
    try:
        backup_dir, backup_rel = _resolve_wal_path(root, record.get("backup_dir"))
        pending_path, pending_rel = _resolve_wal_path(root, record.get("pending_manifest_path"))
        manifest_ref = (
            manifest_path_override
            if manifest_path_override is not None
            else (record.get("manifest_path") or DEFAULT_MANIFEST_FILENAME)
        )
        manifest_path, manifest_rel = _resolve_wal_path(root, manifest_ref)
    except WorkspaceSecurityError as exc:
        return RecoveryResult(
            status=Status.CONFLICT,
            recovered=False,
            action="conflict_committed_manifest",
            state=WalState.MANIFEST_COMMITTED,
            build_id=build_id,
            message=f"Unsafe path in MANIFEST_COMMITTED transaction log: {exc}",
            preserved_paths=[TRANSACTION_LOG_FILENAME],
        )

    assert manifest_path is not None
    preserved_base = [p for p in (backup_rel, TRANSACTION_LOG_FILENAME) if p]

    manifest_res = load_manifest_strict(manifest_path)
    if manifest_res.status is not Status.PASS or manifest_res.data is None:
        return RecoveryResult(
            status=Status.CONFLICT,
            recovered=False,
            action="conflict_committed_manifest",
            state=WalState.MANIFEST_COMMITTED,
            build_id=build_id,
            message=(
                f"Committed manifest '{manifest_rel}' is invalid or missing ({manifest_res.reason}); "
                "preserving backup directory."
            ),
            preserved_paths=preserved_base,
        )

    manifest_build_id = manifest_res.data.get("build_id")
    if manifest_build_id != build_id:
        return RecoveryResult(
            status=Status.CONFLICT,
            recovered=False,
            action="conflict_committed_manifest",
            state=WalState.MANIFEST_COMMITTED,
            build_id=build_id,
            message=(
                f"Committed manifest '{manifest_rel}' build_id mismatch "
                f"(expected '{build_id}', got {manifest_build_id!r}); preserving backup directory."
            ),
            preserved_paths=preserved_base,
        )

    expected_new_sha = record.get("new_manifest_sha256")
    if expected_new_sha:
        actual_new_sha = sha256_file(manifest_path)
        if actual_new_sha.lower() != expected_new_sha.strip().lower():
            return RecoveryResult(
                status=Status.CONFLICT,
                recovered=False,
                action="conflict_committed_manifest",
                state=WalState.MANIFEST_COMMITTED,
                build_id=build_id,
                message=(
                    f"Committed manifest '{manifest_rel}' sha256 mismatch; "
                    "preserving backup directory."
                ),
                preserved_paths=preserved_base,
                details={
                    "expected_new_manifest_sha256": expected_new_sha,
                    "actual_manifest_sha256": actual_new_sha,
                },
            )

    removed: list[str] = []
    if backup_dir is not None and (backup_dir.exists() or backup_dir.is_symlink()):
        if backup_dir.is_symlink() or not backup_dir.is_dir():
            return RecoveryResult(
                status=Status.CONFLICT,
                recovered=False,
                action="conflict_committed_backup",
                state=WalState.MANIFEST_COMMITTED,
                build_id=build_id,
                message=f"Backup path '{backup_rel}' is not a regular directory; preserved.",
                preserved_paths=preserved_base,
                transaction_state=TransactionState.COMMITTED_WITH_BACKUP,
            )

        deliv_before_hashes = record.get("deliv_before_hashes")
        if not isinstance(deliv_before_hashes, dict):
            return RecoveryResult(
                status=Status.CONFLICT,
                recovered=False,
                action="conflict_committed_backup",
                state=WalState.MANIFEST_COMMITTED,
                build_id=build_id,
                message=(
                    f"Backup directory '{backup_rel}' cannot be verified (missing deliv_before_hashes); "
                    "retained at backup location."
                ),
                preserved_paths=preserved_base,
                transaction_state=TransactionState.COMMITTED_WITH_BACKUP,
                details={"backup_dir": backup_rel},
            )

        try:
            backup_actual = snapshot_directory_hashes(root, backup_dir)
        except WorkspaceSecurityError as exc:
            return RecoveryResult(
                status=Status.CONFLICT,
                recovered=False,
                action="conflict_committed_backup",
                state=WalState.MANIFEST_COMMITTED,
                build_id=build_id,
                message=f"Unable to verify backup directory '{backup_rel}': {exc}",
                preserved_paths=preserved_base,
                transaction_state=TransactionState.COMMITTED_WITH_BACKUP,
                details={"backup_dir": backup_rel},
            )

        backup_diff = diff_directory_snapshots(deliv_before_hashes, backup_actual)
        if _has_snapshot_diff(backup_diff):
            return RecoveryResult(
                status=Status.CONFLICT,
                recovered=False,
                action="conflict_committed_backup",
                state=WalState.MANIFEST_COMMITTED,
                build_id=build_id,
                message=(
                    f"Build '{build_id}' is committed, but backup directory '{backup_rel}' was "
                    "modified after commit; backup retained for manual inspection."
                ),
                preserved_paths=preserved_base,
                transaction_state=TransactionState.COMMITTED_WITH_BACKUP,
                details={"backup_dir": backup_rel, "backup_diff": backup_diff},
            )

        # Verify ownership marker before removal (never remove unmarked backup directories).
        ok_backup, backup_err = _prepare_managed_cleanup_marker(
            backup_dir,
            expected_hashes=deliv_before_hashes,
            build_id=build_id,
            role="deliverables_backup",
            allow_missing_marker=False,
        )
        if not ok_backup:
            return RecoveryResult(
                status=Status.CONFLICT,
                recovered=False,
                action="conflict_committed_backup",
                state=WalState.MANIFEST_COMMITTED,
                build_id=build_id,
                message=(
                    f"Build '{build_id}' is committed, but backup directory '{backup_rel}' "
                    f"cannot be safely deleted ({backup_err}); backup retained."
                ),
                preserved_paths=preserved_base,
                transaction_state=TransactionState.COMMITTED_WITH_BACKUP,
                details={"backup_dir": backup_rel},
            )

        try:
            if safe_rmtree(backup_dir, root, preserve_unmanaged=True):
                removed.append(backup_rel)
        except (WorkspaceSecurityError, OSError) as exc:
            return RecoveryResult(
                status=Status.CONFLICT,
                recovered=False,
                action="conflict_committed_backup",
                state=WalState.MANIFEST_COMMITTED,
                build_id=build_id,
                message=(
                    f"Build '{build_id}' is committed, but failed to remove backup directory "
                    f"'{backup_rel}': {exc}"
                ),
                preserved_paths=preserved_base,
                transaction_state=TransactionState.COMMITTED_WITH_BACKUP,
                details={"backup_dir": backup_rel},
            )

    if pending_path is not None and pending_path.exists():
        unlinked, _ = _unlink_if_regular_file(root, pending_path)
        if unlinked:
            removed.append(pending_rel)

    transition_transaction_state(root, record, WalState.CLEANED)
    clear_transaction_log(root)
    removed.append(TRANSACTION_LOG_FILENAME)
    return RecoveryResult(
        status=Status.PASS,
        recovered=True,
        action="finalized_committed",
        state=WalState.MANIFEST_COMMITTED,
        build_id=build_id,
        message=f"Finalized committed transaction '{build_id}'.",
        removed_paths=removed,
        transaction_state=TransactionState.COMMITTED,
    )


def recover_incomplete_transactions(
    ws_root: str | Path,
    deliverables_dir: str | Path | None = None,
    *,
    manifest_path: str | Path | None = None,
) -> RecoveryResult:
    """Inspect ``.practicum-transaction.json`` and safely recover or halt on conflict.

    Designed to be called immediately after acquiring ``WorkspaceBuildLock``:
    - ``MISSING``: no incomplete transaction; runs ``cleanup_orphan_temp_dirs``.
    - ``CORRUPT``: refuses to delete anything; returns ``Status.CORRUPT``.
    - ``PREPARED``: cleans verified managed staging + pending manifest, or returns
      ``Status.CONFLICT`` preserving user edits (T90/T93).
    - ``SWAPPED``: rolls back cleanly when deliverables/backup match WAL snapshots
      and previous manifest is intact, or returns ``Status.CONFLICT`` preserving
      both directories on any modification (T91/T93).
    - ``MANIFEST_COMMITTED``: verifies committed manifest + ``build_id`` and cleans
      unmodified backup, or returns ``Status.CONFLICT`` (``COMMITTED_WITH_BACKUP``)
      preserving modified backup (T92/T93).
    - ``CLEANED`` / ``ABORTED`` / ``ROLLED_BACK``: clears residual log.
    """
    root = Path(ws_root).expanduser().resolve()
    log_status, record, reason = load_transaction_log(root)

    if log_status is Status.MISSING:
        orphan_res = cleanup_orphan_temp_dirs(root)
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

    if state is WalState.PREPARED:
        return _recover_prepared(root, record, build_id)

    if state is WalState.SWAPPED:
        return _recover_swapped(root, record, build_id, deliverables_dir, manifest_path)

    if state is WalState.MANIFEST_COMMITTED:
        return _recover_manifest_committed(root, record, build_id, manifest_path)

    return RecoveryResult(
        status=Status.CORRUPT,
        recovered=False,
        action="corrupt_log",
        state=state,
        build_id=build_id,
        message=f"Unhandled WAL state: {state!r}",
        preserved_paths=[TRANSACTION_LOG_FILENAME],
    )
