"""Standard status enumeration and trustworthy aggregation helpers."""

from __future__ import annotations

from collections.abc import Iterable
from enum import Enum


class Status(str, Enum):
    """Canonical verification/build status values across the practicum toolkit."""

    PASS = "PASS"
    FAIL = "FAIL"
    SKIPPED = "SKIPPED"
    STALE = "STALE"
    UNKNOWN = "UNKNOWN"
    INCOMPLETE = "INCOMPLETE"
    MISSING = "MISSING"
    CORRUPT = "CORRUPT"
    MODIFIED = "MODIFIED"
    CONFLICT = "CONFLICT"


# Precedence order from most severe blocking failure to benign outcome.
_SEVERITY_ORDER: tuple[Status, ...] = (
    Status.CORRUPT,
    Status.CONFLICT,
    Status.FAIL,
    Status.MISSING,
    Status.MODIFIED,
    Status.INCOMPLETE,
    Status.STALE,
    Status.UNKNOWN,
)

HARD_FAILURE_STATUSES: frozenset[Status] = frozenset(
    {
        Status.FAIL,
        Status.STALE,
        Status.MISSING,
        Status.CORRUPT,
        Status.MODIFIED,
        Status.INCOMPLETE,
        Status.CONFLICT,
    }
)

NON_PASS_STATUSES: frozenset[Status] = HARD_FAILURE_STATUSES | frozenset({Status.UNKNOWN})


class TransactionState(str, Enum):
    """Explicit deliverable commit/rollback transaction states (P2-06 / T78).

    Distinguishes committed deliveries whose backup cleanup was blocked
    (``COMMITTED_WITH_BACKUP``) from uncommitted build failures (``ABORTED``)
    and failed rollbacks requiring operator intervention (``ROLLBACK_FAILED``).
    """

    ABORTED = "ABORTED"
    COMMITTED = "COMMITTED"
    COMMITTED_WITH_BACKUP = "COMMITTED_WITH_BACKUP"
    ROLLBACK_FAILED = "ROLLBACK_FAILED"


COMMITTED_TRANSACTION_STATES: frozenset[TransactionState] = frozenset(
    {
        TransactionState.COMMITTED,
        TransactionState.COMMITTED_WITH_BACKUP,
    }
)


def coerce_status(value: Status | str) -> Status:
    """Normalize a Status enum member or string into a canonical Status."""
    if isinstance(value, Status):
        return value
    if not isinstance(value, str):
        raise ValueError(f"Invalid status type: {type(value).__name__}")
    normalized = value.strip().upper()
    try:
        return Status(normalized)
    except ValueError as exc:
        raise ValueError(f"Unknown status value: {value!r}") from exc


def is_passing(status: Status | str) -> bool:
    """Return True only when status is strictly PASS."""
    return coerce_status(status) is Status.PASS


def is_blocking(status: Status | str) -> bool:
    """Return True when status prevents a trustworthy PASS result."""
    return coerce_status(status) in NON_PASS_STATUSES


def aggregate_status(
    statuses: Iterable[Status | str],
    *,
    allow_all_skipped_pass: bool = False,
    fail_on_unknown: bool = False,
) -> Status:
    """Aggregate multiple statuses without ever masking failures or unknowns as PASS.

    Rules:
    - Empty input returns UNKNOWN (never PASS).
    - Any status in {CORRUPT, CONFLICT, FAIL, MISSING, MODIFIED, INCOMPLETE, STALE} blocks PASS
      and returns the highest-severity status found.
    - Any UNKNOWN returns UNKNOWN (or FAIL when ``fail_on_unknown=True``).
    - All SKIPPED returns SKIPPED (or PASS only if ``allow_all_skipped_pass=True``).
    - Otherwise (at least one PASS and optional SKIPPED) returns PASS.
    """
    items = [coerce_status(s) for s in statuses]
    if not items:
        return Status.UNKNOWN

    present = set(items)
    for severe in _SEVERITY_ORDER:
        if severe in present:
            if severe is Status.UNKNOWN and fail_on_unknown:
                return Status.FAIL
            return severe

    if present == {Status.SKIPPED}:
        return Status.PASS if allow_all_skipped_pass else Status.SKIPPED

    return Status.PASS
