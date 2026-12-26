"""Workspace path isolation, managed-directory ownership markers, and build locking."""

from __future__ import annotations

import json
import os
import shutil
import socket
import tempfile
import time
import uuid
from collections.abc import Iterable, Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .io_utils import read_text_utf8, write_text_utf8

MANAGED_MARKER = ".practicum-managed"
MANAGED_TOOL_ID = "nwafu-db-practicum"
MARKER_SCHEMA_VERSION = 1
LOCK_FILE_NAME = ".practicum.lock"


class WorkspaceSecurityError(RuntimeError):
    """Raised when a path escapes the workspace or an unsafe deletion is attempted."""


class WorkspaceLockError(RuntimeError):
    """Raised when a concurrent build lock cannot be acquired."""


def _utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _is_relative_to(child: Path, parent: Path) -> bool:
    try:
        child.relative_to(parent)
        return True
    except ValueError:
        return False


def normalize_rel_path(path: str | Path) -> str:
    """Normalize a path to POSIX separators while stripping only literal leading ``./``.

    NEVER uses ``str.lstrip("./")``, which corrupts hidden directories such as
    ``.ppt/``, ``.assets/``, and ``.config/``.
    """
    raw = str(path).replace("\\", "/")
    if not raw:
        return ""
    is_abs = raw.startswith("/")
    s = raw
    while s.startswith("./"):
        s = s[2:]
    if s == ".":
        return ""
    parts = [part for part in s.split("/") if part not in ("", ".")]
    if is_abs:
        return "/" + "/".join(parts)
    return "/".join(parts)


def is_within_workspace(path: str | Path, ws_root: str | Path) -> bool:
    """Return True if ``path`` safely resolves inside ``ws_root``."""
    try:
        ensure_within_workspace(path, ws_root, allow_root=True)
        return True
    except WorkspaceSecurityError:
        return False


def ensure_within_workspace(
    path: str | Path,
    ws_root: str | Path,
    *,
    allow_root: bool = False,
) -> Path:
    """Resolve ``path`` and enforce strict containment inside ``ws_root``.

    Catches ``..`` traversal and symlinks pointing outside ``ws_root`` even when
    the target path does not yet exist.
    """
    resolved_ws = Path(ws_root).expanduser().resolve()
    raw_path = Path(path).expanduser()
    joined = raw_path if raw_path.is_absolute() else (resolved_ws / raw_path)

    # Walk ancestor symlinks before resolving to catch escapes through non-existent children.
    if not raw_path.is_absolute():
        cur = resolved_ws
        for part in raw_path.parts:
            if part in ("", "."):
                continue
            cur = cur / part
            if cur.is_symlink():
                sym_target = cur.resolve()
                if not _is_relative_to(sym_target, resolved_ws):
                    raise WorkspaceSecurityError(
                        f"Symlink escape rejected: '{path}' resolves via '{cur}' outside workspace '{resolved_ws}'"
                    )

    resolved_target = joined.resolve()
    if not _is_relative_to(resolved_target, resolved_ws):
        raise WorkspaceSecurityError(
            f"Path escape rejected: '{path}' resolves to '{resolved_target}' outside workspace '{resolved_ws}'"
        )
    if not allow_root and resolved_target == resolved_ws:
        raise WorkspaceSecurityError(f"Path must not equal workspace root '{resolved_ws}': '{path}'")
    return resolved_target


def write_managed_marker(
    dir_path: str | Path,
    meta: Mapping[str, Any] | str | None = None,
    *,
    files: Iterable[str] | None = None,
    managed_hashes: Mapping[str, str] | None = None,
) -> Path:
    """Atomically write ``.practicum-managed`` ownership metadata in ``dir_path``."""
    target_dir = Path(dir_path)
    target_dir.mkdir(parents=True, exist_ok=True)
    payload: dict[str, Any] = {
        "tool": MANAGED_TOOL_ID,
        "schema_version": MARKER_SCHEMA_VERSION,
        "created_at": _utc_now(),
    }
    if isinstance(meta, str):
        payload["role"] = meta
    elif isinstance(meta, Mapping):
        for k, v in meta.items():
            payload[str(k)] = v
    if files is not None:
        normalized = sorted({normalize_rel_path(p) for p in files if normalize_rel_path(p)})
        payload["managed_files"] = normalized
    if managed_hashes is not None:
        norm_hashes: dict[str, str] = {}
        for k, v in managed_hashes.items():
            rel = normalize_rel_path(str(k))
            if rel:
                norm_hashes[rel] = str(v).strip().lower()
        payload["managed_hashes"] = dict(sorted(norm_hashes.items()))
        if files is None and "managed_files" not in payload:
            payload["managed_files"] = sorted(norm_hashes.keys())

    marker_path = target_dir / MANAGED_MARKER
    write_text_utf8(
        marker_path,
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        atomic=True,
    )
    return marker_path


def read_managed_marker(dir_path: str | Path) -> dict[str, Any] | None:
    """Read and validate ``.practicum-managed`` metadata; return None if absent/invalid."""
    marker_path = Path(dir_path) / MANAGED_MARKER
    if not marker_path.is_file() or marker_path.is_symlink():
        return None
    try:
        data = json.loads(read_text_utf8(marker_path, errors="strict"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict) or data.get("tool") != MANAGED_TOOL_ID:
        return None
    return data


def has_managed_marker(dir_path: str | Path) -> bool:
    """Return True iff ``dir_path`` carries a valid ``.practicum-managed`` marker."""
    return read_managed_marker(dir_path) is not None


def find_unmanaged_entries(dir_path: str | Path) -> list[str]:
    """Return relative POSIX paths of entries inside ``dir_path`` not owned by the tool.

    - If ``dir_path`` lacks a valid marker OR the marker lacks a ``managed_files`` list,
      every non-marker entry inside it is considered unmanaged (never returns ``[]``).
    - If the marker defines ``managed_files``, any file or symlink not in that list
      (and any empty directory not implied by that list) is considered unmanaged.
    """
    root = Path(dir_path)
    if not root.is_dir():
        return []
    marker = read_managed_marker(root)
    managed_list = marker.get("managed_files") if marker is not None else None
    if not isinstance(managed_list, list):
        unmanaged_all: list[str] = []
        for entry in sorted(root.rglob("*")):
            rel = normalize_rel_path(entry.relative_to(root).as_posix())
            if rel == MANAGED_MARKER:
                continue
            if entry.is_dir() and not entry.is_symlink():
                unmanaged_all.append(rel + "/")
            else:
                unmanaged_all.append(rel)
        return unmanaged_all

    managed_files = {
        normalize_rel_path(str(item))
        for item in managed_list
        if normalize_rel_path(str(item))
    }
    managed_dirs: set[str] = set()
    for rel in managed_files:
        parts = rel.split("/")
        for i in range(1, len(parts)):
            managed_dirs.add("/".join(parts[:i]))

    unmanaged: list[str] = []
    for entry in sorted(root.rglob("*")):
        rel = normalize_rel_path(entry.relative_to(root).as_posix())
        if rel == MANAGED_MARKER:
            continue
        if entry.is_dir() and not entry.is_symlink():
            if rel not in managed_dirs:
                unmanaged.append(rel + "/")
        else:
            if rel not in managed_files:
                unmanaged.append(rel)
    return unmanaged


def safe_rmtree(
    path: str | Path,
    ws_root: str | Path,
    *,
    preserve_unmanaged: bool = True,
) -> bool:
    """Safely remove a managed directory inside ``ws_root``.

    NEVER deletes without a valid ``.practicum-managed`` marker on ``path`` itself
    (including ``.staging_*`` and ``.prev_*``). Refuses deletion and preserves files
    when unmanaged files are present inside the directory.

    Returns True if the directory existed and was removed, False if it did not exist.
    """
    raw_target = Path(path)
    if raw_target.is_symlink():
        raise WorkspaceSecurityError(f"Refusing to delete symlink path: {raw_target}")

    resolved_target = ensure_within_workspace(raw_target, ws_root, allow_root=False)
    if not resolved_target.exists():
        return False
    if not resolved_target.is_dir():
        raise WorkspaceSecurityError(f"Refusing to rmtree non-directory path: {resolved_target}")

    entries = list(resolved_target.iterdir())
    if entries:
        if not has_managed_marker(resolved_target):
            raise WorkspaceSecurityError(
                f"Refusing to delete unmanaged non-empty directory without {MANAGED_MARKER}: {resolved_target}"
            )
        unmanaged = find_unmanaged_entries(resolved_target)
        if unmanaged and preserve_unmanaged:
            preview = ", ".join(unmanaged[:5])
            suffix = f" (+{len(unmanaged) - 5} more)" if len(unmanaged) > 5 else ""
            raise WorkspaceSecurityError(
                f"Refusing to delete directory containing unmanaged entries ({preview}{suffix}): {resolved_target}"
            )

    shutil.rmtree(resolved_target)
    return True


def new_build_id(prefix: str = "") -> str:
    """Generate a unique sortable build identifier (UTC timestamp + random hex)."""
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    token = uuid.uuid4().hex[:12]
    if prefix:
        safe_prefix = prefix.strip().strip("-")
        return f"{safe_prefix}-{stamp}-{token}"
    return f"{stamp}-{token}"


def make_staging_dir(
    parent: str | Path,
    prefix: str = ".staging_",
    build_id: str | None = None,
    *,
    ws_root: str | Path | None = None,
    meta: Mapping[str, Any] | None = None,
) -> Path:
    """Create an isolated random staging directory with a ``.practicum-managed`` marker."""
    parent_path = Path(parent).expanduser().resolve()
    parent_path.mkdir(parents=True, exist_ok=True)
    bid = build_id or new_build_id()
    safe_prefix = prefix if prefix else ".staging_"

    candidate = parent_path / f"{safe_prefix}{bid}"
    if ws_root is not None:
        ensure_within_workspace(candidate, ws_root, allow_root=False)

    if candidate.exists():
        # Guarantee uniqueness even if caller reused a build_id for two staging dirs.
        candidate = Path(tempfile.mkdtemp(prefix=f"{safe_prefix}{bid}_", dir=parent_path))
    else:
        candidate.mkdir(parents=False, exist_ok=False)

    marker_meta: dict[str, Any] = {"role": "staging", "build_id": bid}
    if meta:
        marker_meta.update(meta)
    write_managed_marker(candidate, marker_meta)
    return candidate


def _is_pid_alive(pid: int) -> bool | None:
    """Return True if process is alive, False if dead, or None if indeterminate."""
    if pid <= 0:
        return False
    if os.name == "nt":
        try:
            import ctypes
            from ctypes import wintypes

            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
            kernel32.OpenProcess.restype = wintypes.HANDLE
            kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
            kernel32.GetExitCodeProcess.restype = wintypes.BOOL
            kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
            kernel32.CloseHandle.restype = wintypes.BOOL

            process_query_limited = 0x1000
            still_active = 259
            error_access_denied = 5
            error_invalid_parameter = 87

            handle = kernel32.OpenProcess(process_query_limited, False, pid)
            if not handle:
                last_err = ctypes.get_last_error()
                if last_err == error_access_denied:
                    return True
                if last_err == error_invalid_parameter:
                    return False
                return False
            try:
                exit_code = wintypes.DWORD()
                if kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                    return exit_code.value == still_active
                return None
            finally:
                kernel32.CloseHandle(handle)
        except Exception:
            return None
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return None


class WorkspaceBuildLock:
    """Atomic cross-process build lock using ``O_CREAT | O_EXCL | O_WRONLY``."""

    def __init__(
        self,
        ws_root: str | Path,
        timeout: float = 0.0,
        *,
        stale_after_seconds: float | None = 3600.0,
        poll_interval: float = 0.05,
        build_id: str | None = None,
        lock_name: str = LOCK_FILE_NAME,
    ) -> None:
        self.ws_root = Path(ws_root).expanduser().resolve()
        self.timeout = max(0.0, float(timeout))
        self.stale_after_seconds = stale_after_seconds
        self.poll_interval = max(0.005, float(poll_interval))
        self.build_id = build_id or new_build_id()
        self.lock_path = ensure_within_workspace(self.ws_root / lock_name, self.ws_root, allow_root=False)
        self._acquired = False
        self._hostname = socket.gethostname()

    @property
    def acquired(self) -> bool:
        return self._acquired

    def _read_lock_info(self) -> tuple[dict[str, Any] | None, int | None]:
        try:
            st = os.stat(self.lock_path)
            raw = self.lock_path.read_text(encoding="utf-8", errors="replace")
            data = json.loads(raw) if raw.strip() else None
            return (data if isinstance(data, dict) else None), getattr(st, "st_ino", None)
        except OSError:
            return None, None
        except json.JSONDecodeError:
            return None, None

    def _is_lock_stale(self, info: dict[str, Any] | None) -> bool:
        now = time.time()
        try:
            mtime = os.stat(self.lock_path).st_mtime
        except OSError:
            return False

        if info is None:
            # Unreadable/empty lock: only reap if older than a short grace window
            # (prevents stealing a lock mid-write by another process).
            return (now - mtime) > max(5.0, (self.stale_after_seconds or 3600.0))

        ts = info.get("timestamp")
        if self.stale_after_seconds is not None and isinstance(ts, (int, float)):
            if (now - float(ts)) > self.stale_after_seconds:
                return True

        owner_host = info.get("hostname")
        owner_pid = info.get("pid")
        if owner_host == self._hostname and isinstance(owner_pid, int):
            alive = _is_pid_alive(owner_pid)
            if alive is False:
                return True

        return False

    def _try_cleanup_stale(self, expected_info: dict[str, Any] | None, expected_ino: int | None) -> bool:
        try:
            cur_info, cur_ino = self._read_lock_info()
            if expected_ino is not None and cur_ino != expected_ino:
                return False
            if expected_info != cur_info:
                return False
            self.lock_path.unlink(missing_ok=True)
            return True
        except OSError:
            return False

    def _try_acquire_once(self) -> bool:
        self.ws_root.mkdir(parents=True, exist_ok=True)
        payload = {
            "tool": MANAGED_TOOL_ID,
            "pid": os.getpid(),
            "hostname": self._hostname,
            "timestamp": time.time(),
            "created_at": _utc_now(),
            "build_id": self.build_id,
        }
        raw = (json.dumps(payload, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
        try:
            fd = os.open(str(self.lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            return False
        try:
            try:
                os.write(fd, raw)
                os.fsync(fd)
            finally:
                os.close(fd)
        except Exception:
            try:
                self.lock_path.unlink(missing_ok=True)
            except OSError:
                pass
            raise
        self._acquired = True
        return True

    def acquire(self) -> "WorkspaceBuildLock":
        if self._acquired:
            return self
        deadline = time.monotonic() + self.timeout
        while True:
            if self._try_acquire_once():
                return self

            info, ino = self._read_lock_info()
            if self._is_lock_stale(info):
                if self._try_cleanup_stale(info, ino):
                    continue

            if time.monotonic() >= deadline:
                owner_pid = info.get("pid") if info else "unknown"
                owner_bid = info.get("build_id") if info else "unknown"
                owner_ts = info.get("created_at") if info else "unknown"
                raise WorkspaceLockError(
                    f"Workspace build lock is already held at '{self.lock_path}' "
                    f"(pid={owner_pid}, build_id={owner_bid}, created_at={owner_ts})"
                )
            time.sleep(min(self.poll_interval, max(0.005, deadline - time.monotonic())))

    def release(self) -> None:
        if not self._acquired:
            return
        try:
            for attempt in range(5):
                try:
                    info, _ = self._read_lock_info()
                    if info is None or info.get("build_id") == self.build_id:
                        self.lock_path.unlink(missing_ok=True)
                    break
                except PermissionError:
                    # Windows can transiently raise WinError 32 while a polling waiter reads the lock file.
                    if attempt == 4:
                        raise
                    time.sleep(0.02 * (attempt + 1))
        except OSError:
            pass
        finally:
            self._acquired = False

    def __enter__(self) -> "WorkspaceBuildLock":
        return self.acquire()

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.release()
