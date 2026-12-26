"""Shared core infrastructure for NWAFU Database Practicum toolkit."""

from .course_config import (
    DEFAULT_CONFIG_PATH,
    ENV_COURSE_CONFIG,
    CourseConfig,
    load_course_config,
    parse_course_yaml,
    resolve_course_config_path,
)
from .integrity import (
    REQUIRED_RELEASE_SUBDIRS,
    ZIP_CHECK_SUFFIXES,
    IntegrityIssue,
    IntegrityReport,
    check_artifact_integrity,
    verify_zip_integrity,
)
from .io_utils import (
    ensure_utf8_stdio,
    read_text_utf8,
    run_utf8_subprocess,
    utf8_env,
    write_text_utf8,
)
from .manifest import (
    DEFAULT_SCHEMA_PATH,
    ManifestLoadResult,
    build_artifact_entry,
    load_manifest_strict,
    save_manifest_atomic,
    sha256_file,
    validate_manifest_data,
)
from .status import (
    HARD_FAILURE_STATUSES,
    NON_PASS_STATUSES,
    Status,
    aggregate_status,
    coerce_status,
    is_blocking,
    is_passing,
)
from .workspace import (
    LOCK_FILE_NAME,
    MANAGED_MARKER,
    MANAGED_TOOL_ID,
    WorkspaceBuildLock,
    WorkspaceLockError,
    WorkspaceSecurityError,
    ensure_within_workspace,
    find_unmanaged_entries,
    has_managed_marker,
    is_within_workspace,
    make_staging_dir,
    new_build_id,
    read_managed_marker,
    safe_rmtree,
    write_managed_marker,
)

__all__ = [
    # status
    "Status",
    "HARD_FAILURE_STATUSES",
    "NON_PASS_STATUSES",
    "coerce_status",
    "is_passing",
    "is_blocking",
    "aggregate_status",
    # io_utils
    "ensure_utf8_stdio",
    "read_text_utf8",
    "write_text_utf8",
    "utf8_env",
    "run_utf8_subprocess",
    # course_config
    "ENV_COURSE_CONFIG",
    "DEFAULT_CONFIG_PATH",
    "CourseConfig",
    "parse_course_yaml",
    "resolve_course_config_path",
    "load_course_config",
    # workspace
    "MANAGED_MARKER",
    "MANAGED_TOOL_ID",
    "LOCK_FILE_NAME",
    "WorkspaceSecurityError",
    "WorkspaceLockError",
    "is_within_workspace",
    "ensure_within_workspace",
    "write_managed_marker",
    "read_managed_marker",
    "has_managed_marker",
    "find_unmanaged_entries",
    "safe_rmtree",
    "new_build_id",
    "make_staging_dir",
    "WorkspaceBuildLock",
    # manifest
    "DEFAULT_SCHEMA_PATH",
    "ManifestLoadResult",
    "sha256_file",
    "validate_manifest_data",
    "load_manifest_strict",
    "save_manifest_atomic",
    "build_artifact_entry",
    # integrity
    "REQUIRED_RELEASE_SUBDIRS",
    "ZIP_CHECK_SUFFIXES",
    "IntegrityIssue",
    "IntegrityReport",
    "verify_zip_integrity",
    "check_artifact_integrity",
]
