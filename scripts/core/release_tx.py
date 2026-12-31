"""Deliverables staging, manifest payload construction, and monotonic WAL release transaction."""

from __future__ import annotations

import shutil
import sys
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .build_common import (
    BUILD_MANIFEST_NAME,
    MANIFEST_NAME,
    MANIFEST_VERSION,
    PPT_PREVIEW_SCRIPT,
    SQL_MANIFEST_NAME,
    OutputChangedDuringBuildError,
    _finalize_managed_marker_for_cleanup,
    _load_prev_manifest_strict,
    collect_frozen_hashes,
    detect_output_conflict_stage,
    inspect_dd_file,
    inspect_deck_file,
    is_inside,
    list_recursive_typ_files,
    list_top_typ_files,
    load_build_state,
    load_json_strict_file,
    pick_first_edx,
    pick_paper_pdf,
    pick_pptx_file,
    pick_slides_pdf,
    run_cmd,
    stage_result,
    utc_now,
)
from .build_diagrams import (
    detect_dfd_levels_from_specs,
    dfd_deliverable_filename,
    discover_asset_svg_mappings,
    discover_ppt_asset_png_mappings,
)
from .build_sql import (
    _collect_sql_deliverable_items,
    collect_sql_src_hashes,
    detect_sql_encoding_for_file,
)
from .course_config import CourseConfig
from .integrity import check_artifact_integrity
from .lifecycle import (
    DECISION_BLOCK_COMMIT,
    DECISION_DELIVER_FRESH,
    DECISION_DELIVER_IMPORTED,
    assess_replace_directory,
    compute_course_config_sha256,
    diff_directory_snapshots,
    discover_diagram_specs,
    discover_global_er_spec,
    extract_ppt_image_deps,
    extract_typst_deps,
    is_inside_deliverables,
    resolve_delivery_artifacts,
    resolve_stage_delivery_decision,
    snapshot_directory_hashes,
)
from .manifest import (
    build_artifact_entry,
    load_manifest_strict,
    record_stage_artifacts,
    save_manifest_atomic,
    sha256_file,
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

    tables_dir = ws_root / paths["tables_dir"]
    diagrams_dir = ws_root / paths["diagrams_dir"]
    deliv_dir = ws_root / paths["deliverables_dir"]
    excluded_typ_dirs = (tables_dir, diagrams_dir, deliv_dir)

    for key in ("report_dir", "ppt_dir"):
        for p in list_recursive_typ_files(ws_root / paths[key], exclude_dirs=excluded_typ_dirs):
            files.add(p)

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
        {
            normalize_rel_path(str(k)): str(v).strip().lower()
            for k, v in details["produced_hashes"].items()
            if isinstance(v, str) and v.strip()
        }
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


def validate_deliverables_preflight(
    ws_dir: Path,
    paths: dict[str, str],
    *,
    config: CourseConfig | None = None,
) -> tuple[bool, dict[str, Any] | None]:
    """Verify manifest validity, course config freshness, source freshness, last build health, and core artifacts."""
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
    """Stage ``交付成品/`` inside a marker-protected ``.staging_<build_id>`` dir with ``managed_hashes``."""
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

    # 02-概念设计
    er_out_prefix = normalize_rel_path(paths["diagrams_dir"]).rstrip("/") + "/er/"
    diag_specs_all = discover_diagram_specs(ws_root, paths)
    global_er_sel = discover_global_er_spec(ws_root, diag_specs_all.er)
    global_er_stem = global_er_sel.path.stem if global_er_sel.path is not None else None

    if prior_stages is not None:
        diag_details = (prior_stages.get("diagrams") or {}).get("details") or {}
        diag_status = (prior_stages.get("diagrams") or {}).get("status")
        er_rel_candidates = resolve_delivery_artifacts(
            ws_root,
            prev_manifest_res,
            "diagrams",
            diag_status,
            (diag_details.get("fresh_edx") or {}).get("er") or [],
        )
        diag_all_candidates = resolve_delivery_artifacts(
            ws_root,
            prev_manifest_res,
            "diagrams",
            diag_status,
            diag_details.get("emitted") or [],
        )
    else:
        diag_all_candidates = resolve_delivery_artifacts(
            ws_root, prev_manifest_res, "diagrams", "LOCAL_REFRESH", None
        )
        er_rel_candidates = [
            p
            for p in diag_all_candidates
            if p.lower().endswith(".edx") and p.startswith(er_out_prefix)
        ]

    er_edx_files = [ws_root / p for p in er_rel_candidates if (ws_root / p).is_file()]
    if er_edx_files:
        er_all_tabs_cand = next((p for p in er_edx_files if p.name == "er_all_tabs.edx"), None)
        if er_all_tabs_cand is not None:
            plan["02-概念设计"].append((er_all_tabs_cand, "E-R图合集.edx"))
            er_all_zip_rel = f"{er_out_prefix}er_all_tabs.zip"
            if er_all_zip_rel in diag_all_candidates and (ws_root / er_all_zip_rel).is_file():
                plan["02-概念设计"].append((ws_root / er_all_zip_rel, "E-R图合集.zip"))

        er_global_cand: Path | None = None
        if global_er_stem is not None:
            er_global_cand = next((p for p in er_edx_files if p.stem == global_er_stem), None)
        if er_global_cand is None and global_er_sel.path is None:
            er_global_cand = next((p for p in er_edx_files if p.name == "er_global.edx"), None)
        if er_global_cand is not None:
            plan["02-概念设计"].append((er_global_cand, "全局E-R图.edx"))
            g_png_rel = f"{er_out_prefix}{er_global_cand.stem}.png"
            if g_png_rel in diag_all_candidates and (ws_root / g_png_rel).is_file():
                plan["02-概念设计"].append((ws_root / g_png_rel, "全局E-R图.png"))
        local_role_stems: set[str] = set()
        for sp in diag_specs_all.er.active_files:
            sp_res = load_json_strict_file(sp)
            if sp_res.status == "READY" and isinstance(sp_res.data, dict):
                if str(sp_res.data.get("role") or "").strip().lower() == "local":
                    local_role_stems.add(sp.stem)
        for local_edx in sorted(
            p
            for p in er_edx_files
            if p not in (er_global_cand, er_all_tabs_cand)
            and (p.stem.startswith("er_local_") or p.stem in local_role_stems)
        ):
            if local_edx.stem.startswith("er_local_"):
                suffix = local_edx.stem[len("er_local_") :] or local_edx.stem
            elif local_edx.stem.startswith("er_"):
                suffix = local_edx.stem[len("er_") :] or local_edx.stem
            else:
                suffix = local_edx.stem
            plan["02-概念设计"].append((local_edx, f"分E-R图_{suffix}.edx"))
            l_png_rel = f"{er_out_prefix}{local_edx.stem}.png"
            if l_png_rel in diag_all_candidates and (ws_root / l_png_rel).is_file():
                plan["02-概念设计"].append((ws_root / l_png_rel, f"分E-R图_{suffix}.png"))

    er_attrs_rel = f"{er_out_prefix}er_attributes.md"
    if er_attrs_rel in diag_all_candidates and (ws_root / er_attrs_rel).is_file():
        plan["02-概念设计"].append((ws_root / er_attrs_rel, "分E-R图属性清单.md"))

    # 03-Oracle实施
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
    elif has_sql_src or oracle_origin == "imported":
        plan["03-Oracle实施"] = _collect_sql_deliverable_items(
            sql_dist_dir,
            encoding_mode,
            ws_root=ws_root,
        )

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
    staging_managed_hashes: dict[str, str] = {}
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
                within_rel = normalize_rel_path(f"{sub_name}/{rel_dst}")
                emitted_rel_within.append(within_rel)
                staging_managed_hashes[within_rel] = staged_sha.lower()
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
                    within_pdf = normalize_rel_path("04-论文与汇报/答辩PPT.pdf")
                    pdf_sha = sha256_file(pptx_pdf_dst)
                    emitted_rel_within.append(within_pdf)
                    staging_managed_hashes[within_pdf] = pdf_sha.lower()
                    counts["04-论文与汇报"] = counts.get("04-论文与汇报", 0) + 1
                    deliv_pdf_rel = normalize_rel_path(f"{deliv_rel}/{within_pdf}")
                    deliv_produced_hashes[deliv_pdf_rel] = pdf_sha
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

        # P0-03: Persist complete managed_hashes on staging_dir (becomes 交付成品/ and future .prev_build-*).
        write_managed_marker(
            staging_dir,
            {"role": "deliverables", "build_id": build_id},
            files=emitted_rel_within,
            managed_hashes=staging_managed_hashes,
        )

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
        commit.transaction_state = TransactionState.ABORTED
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
    cleaned_set = {normalize_rel_path(p) for p in ((stage.get("details") or {}).get("cleaned") or [])}
    if cleaned_set:
        keep_dist = [e for e in keep_dist if normalize_rel_path(str(e.get("path") or "")) not in cleaned_set]
        keep_art = [e for e in keep_art if normalize_rel_path(str(e.get("path") or "")) not in cleaned_set]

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


def _verify_rollback_state(
    commit: DeliverablesCommit,
    manifest_path: Path,
    *,
    prev_manifest_sha: str | None,
    prev_build_id: str | None,
    allow_user_edits_in_deliv: bool = False,
) -> tuple[bool, str]:
    """Verify post-rollback deliverables directory and manifest match ``previous_build_id`` (T103)."""
    if prev_manifest_sha:
        if not manifest_path.is_file() or manifest_path.is_symlink():
            return False, f"rollback manifest check failed: '{manifest_path.name}' missing"
        actual_sha = sha256_file(manifest_path).lower()
        if actual_sha != prev_manifest_sha.lower():
            return False, (
                f"rollback manifest hash mismatch "
                f"(expected {prev_manifest_sha[:12]}..., got {actual_sha[:12]}...)"
            )
    elif prev_build_id:
        m_res = load_manifest_strict(manifest_path)
        if m_res.status is not Status.PASS or m_res.data is None or m_res.data.get("build_id") != prev_build_id:
            return False, f"rollback manifest build_id mismatch (expected {prev_build_id!r})"
    else:
        if manifest_path.exists():
            return False, f"rollback manifest check failed: unexpected '{manifest_path.name}' present on first publish"

    if commit.had_old:
        if not commit.deliv_root.is_dir() or commit.deliv_root.is_symlink():
            return False, f"rollback deliverables check failed: '{commit.deliv_rel}' missing"
        if not allow_user_edits_in_deliv:
            actual_deliv = snapshot_directory_hashes(commit.ws_root, commit.deliv_root)
            diff = diff_directory_snapshots(commit.deliv_before, actual_deliv)
            if _snapshot_has_diff(diff):
                return False, f"rollback deliverables hash mismatch: {diff}"
    else:
        if commit.deliv_root.exists():
            return False, f"rollback deliverables check failed: unexpected '{commit.deliv_rel}' present on first publish"

    return True, ""


def _rollback_and_abort(
    commit: DeliverablesCommit,
    manifest_path: Path,
    *,
    prev_manifest_sha: str | None,
    prev_build_id: str | None,
    wal_state: WalState,
    err_prefix: str,
) -> tuple[bool, str]:
    """Perform rollback, verify consistency with previous build (T103), then clear WAL."""
    try:
        commit.rollback()
    except DeliverablesRollbackFailedError as rb_exc:
        commit.transaction_state = TransactionState.ROLLBACK_FAILED
        return False, f"{err_prefix}; rollback failed: {rb_exc}"
    ok_rb, rb_err = _verify_rollback_state(
        commit,
        manifest_path,
        prev_manifest_sha=prev_manifest_sha,
        prev_build_id=prev_build_id,
    )
    if not ok_rb:
        commit.transaction_state = TransactionState.ROLLBACK_FAILED
        return False, f"{err_prefix}; rollback verification failed ({rb_err})"
    _abort_wal(commit, wal_state)
    commit.transaction_state = TransactionState.ABORTED
    return False, err_prefix


def commit_deliverables_and_manifest(
    commit: DeliverablesCommit,
    manifest_payload_or_builder: dict[str, Any] | Any,
    manifest_path: Path,
) -> tuple[bool, str]:
    """Atomically swap deliverables and commit ``build_manifest.json`` with monotonic WAL durability."""
    build_id = commit.build_id or new_build_id("build")
    prev_manifest_sha = (
        sha256_file(manifest_path).lower()
        if manifest_path.is_file() and not manifest_path.is_symlink()
        else None
    )
    prev_build_id: str | None = None
    if prev_manifest_sha is not None:
        prev_res = load_manifest_strict(manifest_path)
        if prev_res.status is Status.PASS and prev_res.data is not None:
            raw_bid = prev_res.data.get("build_id")
            if isinstance(raw_bid, str) and raw_bid.strip():
                prev_build_id = raw_bid.strip()

    # P0-03: Check frozen producer hashes BEFORE creating PREPARED or touching deliverables.
    pre_frozen_conflict = detect_output_conflict_stage(
        commit.ws_root, commit.producer_frozen_hashes, phase="pre_swap"
    )
    if pre_frozen_conflict is not None:
        commit._safe_discard_staging()
        commit._safe_discard_pending_manifest()
        commit.transaction_state = TransactionState.ABORTED
        return False, pre_frozen_conflict["summary"]

    # Step 1 (WAL PREPARED): Persist pending manifest and compute exact expected_manifest_sha256.
    pending_path = commit.pending_manifest_path
    expected_manifest_sha: str | None = None
    if not callable(manifest_payload_or_builder) and pending_path is not None:
        try:
            save_manifest_atomic(pending_path, manifest_payload_or_builder, validate=True)
            expected_manifest_sha = sha256_file(pending_path).lower()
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
        previous_build_id=prev_build_id,
        expected_manifest_sha256=expected_manifest_sha,
        state=WalState.PREPARED,
        ws_root=commit.ws_root,
    )
    write_transaction_log(commit.ws_root, wal_rec)
    commit.wal_record = wal_rec

    # Step 2 (Swap + WAL SWAPPED + backup tamper check).
    try:
        commit.perform_swap()
    except DeliverablesConflictError as exc:
        if exc.phase != "pre_swap":
            ok_rb, rb_err = _verify_rollback_state(
                commit,
                manifest_path,
                prev_manifest_sha=prev_manifest_sha,
                prev_build_id=prev_build_id,
                allow_user_edits_in_deliv=True,
            )
            if not ok_rb:
                commit.transaction_state = TransactionState.ROLLBACK_FAILED
                return False, f"{exc}; rollback verification failed ({rb_err})"
        _abort_wal(commit, WalState.ROLLED_BACK if exc.phase != "pre_swap" else WalState.ABORTED)
        commit.transaction_state = TransactionState.ABORTED
        return False, str(exc)
    except DeliverablesRollbackFailedError as exc:
        commit.transaction_state = TransactionState.ROLLBACK_FAILED
        return False, str(exc)
    except Exception as exc:
        return _rollback_and_abort(
            commit,
            manifest_path,
            prev_manifest_sha=prev_manifest_sha,
            prev_build_id=prev_build_id,
            wal_state=WalState.ABORTED,
            err_prefix=f"Deliverables swap failed: {exc}",
        )

    # Step 3 (Verify frozen hashes + backup unchanged + save manifest -> MONOTONIC COMMIT POINT).
    manifest_committed = False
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
        # MONOTONIC COMMIT POINT (F05 / T102): NEVER roll back after manifest hits disk.
        manifest_committed = True
    except OutputChangedDuringBuildError as exc:
        return _rollback_and_abort(
            commit,
            manifest_path,
            prev_manifest_sha=prev_manifest_sha,
            prev_build_id=prev_build_id,
            wal_state=WalState.ROLLED_BACK,
            err_prefix=str(exc),
        )
    except DeliverablesConflictError as exc:
        ok_rb, rb_err = _verify_rollback_state(
            commit,
            manifest_path,
            prev_manifest_sha=prev_manifest_sha,
            prev_build_id=prev_build_id,
            allow_user_edits_in_deliv=True,
        )
        if not ok_rb:
            commit.transaction_state = TransactionState.ROLLBACK_FAILED
            return False, f"{exc}; rollback verification failed ({rb_err})"
        _abort_wal(commit, WalState.ROLLED_BACK)
        commit.transaction_state = TransactionState.ABORTED
        return False, str(exc)
    except DeliverablesRollbackFailedError as exc:
        commit.transaction_state = TransactionState.ROLLBACK_FAILED
        return False, str(exc)
    except Exception as exc:
        return _rollback_and_abort(
            commit,
            manifest_path,
            prev_manifest_sha=prev_manifest_sha,
            prev_build_id=prev_build_id,
            wal_state=WalState.ROLLED_BACK,
            err_prefix=f"Manifest commit failed (deliverables rolled back): {exc}",
        )

    assert manifest_committed

    # Record WAL MANIFEST_COMMITTED; if this fails, DO NOT roll back (leave WAL + backup for REDO).
    try:
        new_manifest_sha = sha256_file(manifest_path).lower()
        if commit.wal_record is not None:
            commit.wal_record = transition_transaction_state(
                commit.ws_root,
                commit.wal_record,
                WalState.MANIFEST_COMMITTED,
                new_manifest_sha256=new_manifest_sha,
            )
    except Exception as exc:
        commit.transaction_state = TransactionState.COMMITTED_WITH_BACKUP
        commit.backup_retained = commit.prev_dir if (commit.prev_dir is not None and commit.prev_dir.exists()) else None
        return (
            True,
            f"Committed deliverables and manifest (monotonic commit point crossed), "
            f"but failed to persist WAL MANIFEST_COMMITTED state ({exc}); "
            f"kept WAL and backup for automatic REDO recovery on next run",
        )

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
    except OSError as exc:
        commit.transaction_state = TransactionState.COMMITTED_WITH_BACKUP
        commit.backup_retained = commit.prev_dir if (commit.prev_dir is not None and commit.prev_dir.exists()) else None
        return (
            True,
            f"Committed deliverables and manifest, but backup cleanup failed ({exc}); "
            f"kept WAL and backup for automatic REDO recovery on next run",
        )

    if commit.wal_record is not None:
        try:
            transition_transaction_state(commit.ws_root, commit.wal_record, WalState.CLEANED)
            clear_transaction_log(commit.ws_root)
            commit.wal_record = None
        except OSError as exc:
            commit.transaction_state = TransactionState.COMMITTED_WITH_BACKUP
            return (
                True,
                f"Committed deliverables and manifest, but WAL finalization failed ({exc}); "
                f"kept WAL for automatic REDO cleanup on next run",
            )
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
    """Commit staged deliverables (for ``all`` or ``--only deliverables``) via WAL protocol."""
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
        if commit_msg:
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
