"""Unit tests for scripts/core/transaction.py (WAL & crash recovery, P1-06 / P2-08, T90-T93 / T96)."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from core import (
    MANAGED_MARKER,
    TERMINAL_WAL_STATES,
    TRANSACTION_LOG_FILENAME,
    OrphanCleanupResult,
    RecoveryResult,
    Status,
    TransactionState,
    WalState,
    WorkspaceBuildLock,
    WorkspaceSecurityError,
    build_artifact_entry,
    cleanup_orphan_temp_dirs,
    clear_transaction_log,
    create_transaction_record,
    load_transaction_log,
    new_build_id,
    recover_incomplete_transactions,
    save_manifest_atomic,
    sha256_file,
    snapshot_directory_hashes,
    transaction_log_path,
    transition_transaction_state,
    validate_transaction_record,
    write_managed_marker,
    write_transaction_log,
)
from core.checks import check_artifact_integrity_stage


def _write_file(path: Path, content: str | bytes) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(content, bytes):
        path.write_bytes(content)
    else:
        path.write_text(content, encoding="utf-8")
    return path


def _write_valid_manifest(ws: Path, build_id: str, rel_file: str = "交付成品/01-需求分析/说明.txt") -> tuple[Path, str]:
    fp = ws / rel_file
    if not fp.exists():
        _write_file(fp, f"content-{build_id}\n")
    entry = build_artifact_entry(ws, rel_file, stage="docs", origin="generated")
    manifest = {
        "schema_version": 1,
        "build_id": build_id,
        "profile": "release",
        "deliverables_dir": "交付成品",
        "encoding_mode": "utf8",
        "src_hashes": {},
        "dist_files": [
            {
                "path": entry["path"],
                "encoding": "utf-8",
                "sha256": entry["sha256"],
                "stage": "docs",
            }
        ],
        "artifacts": [entry],
    }
    mp = ws / "build_manifest.json"
    save_manifest_atomic(mp, manifest, validate=True)
    return mp, sha256_file(mp)


class TestTransactionLogApi(unittest.TestCase):
    def test_wal_lifecycle_and_state_transitions(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td).resolve()
            self.assertEqual(transaction_log_path(ws), ws / TRANSACTION_LOG_FILENAME)

            st, rec, _ = load_transaction_log(ws)
            self.assertEqual(st, Status.MISSING)
            self.assertIsNone(rec)

            bid = new_build_id("build")
            record = create_transaction_record(
                build_id=bid,
                deliverables_dir="交付成品",
                staging_dir=ws / f".staging_{bid}",
                backup_dir=ws / f".prev_{bid}",
                pending_manifest_path=ws / f".pending_manifest_{bid}.json",
                ws_root=ws,
            )
            self.assertEqual(record["schema_version"], 1)
            self.assertEqual(record["state"], WalState.PREPARED.value)
            self.assertEqual(record["staging_dir"], f".staging_{bid}")
            self.assertEqual(record["backup_dir"], f".prev_{bid}")
            self.assertEqual(record["pending_manifest_path"], f".pending_manifest_{bid}.json")

            log_path = write_transaction_log(ws, record)
            self.assertTrue(log_path.is_file())

            st, loaded, reason = load_transaction_log(ws)
            self.assertEqual(st, Status.PASS, reason)
            assert loaded is not None
            self.assertEqual(loaded["build_id"], bid)
            created_at = loaded["created_at"]

            swapped = transition_transaction_state(
                ws,
                loaded,
                WalState.SWAPPED,
                deliv_before_hashes={"a.txt": "1" * 64},
                staging_hashes={"b.txt": "2" * 64},
            )
            self.assertEqual(swapped["state"], WalState.SWAPPED.value)
            self.assertEqual(swapped["created_at"], created_at)

            committed = transition_transaction_state(
                ws,
                swapped,
                "MANIFEST_COMMITTED",
                new_manifest_sha256="A" * 64,
            )
            self.assertEqual(committed["state"], WalState.MANIFEST_COMMITTED.value)
            self.assertEqual(committed["new_manifest_sha256"], "a" * 64)

            st2, reloaded, _ = load_transaction_log(ws)
            self.assertEqual(st2, Status.PASS)
            assert reloaded is not None
            self.assertEqual(reloaded["state"], WalState.MANIFEST_COMMITTED.value)

            clear_transaction_log(ws)
            self.assertEqual(load_transaction_log(ws)[0], Status.MISSING)
            # Clearing again is a safe no-op.
            clear_transaction_log(ws)

    def test_load_rejects_corrupt_and_invalid_logs(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td).resolve()
            log_path = ws / TRANSACTION_LOG_FILENAME

            cases = [
                b"",
                b"   \n",
                b"{truncated json",
                b"\xff\xfeinvalid-utf8",
                json.dumps({"schema_version": 2, "build_id": "b", "state": "PREPARED", "created_at": "t", "updated_at": "t", "deliverables_dir": "d"}).encode("utf-8"),
                json.dumps({"schema_version": 1, "build_id": "b", "state": "UNKNOWN_STATE", "created_at": "t", "updated_at": "t", "deliverables_dir": "d"}).encode("utf-8"),
                json.dumps({"schema_version": 1, "build_id": "", "state": "PREPARED", "created_at": "t", "updated_at": "t", "deliverables_dir": "d"}).encode("utf-8"),
                json.dumps({"schema_version": 1, "build_id": "b", "state": "PREPARED", "created_at": "t", "updated_at": "t", "deliverables_dir": "d", "staging_hashes": ["bad"]}).encode("utf-8"),
                b"[]",
            ]
            for raw in cases:
                log_path.write_bytes(raw)
                st, rec, msg = load_transaction_log(ws)
                self.assertEqual(st, Status.CORRUPT, f"Expected CORRUPT for {raw!r}, got {st} ({msg})")
                self.assertIsNone(rec)

            # Schema validation error on write raises ValueError.
            with self.assertRaises(ValueError):
                write_transaction_log(ws, {"build_id": "b1", "state": "BOGUS", "deliverables_dir": "d"})

            # Symlink transaction log must be rejected on load/write/clear.
            log_path.unlink()
            real_target = _write_file(ws / "other.json", "{}")
            try:
                log_path.symlink_to(real_target)
            except OSError:
                return
            self.assertEqual(load_transaction_log(ws)[0], Status.CORRUPT)
            with self.assertRaises(WorkspaceSecurityError):
                write_transaction_log(ws, create_transaction_record(build_id="b1"))
            with self.assertRaises(WorkspaceSecurityError):
                clear_transaction_log(ws)


class TestRecoveryPrepared(unittest.TestCase):
    def test_prepared_clean_recovery_t90(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td).resolve()
            bid = new_build_id("build")
            staging = ws / f".staging_{bid}"
            _write_file(staging / "01-需求分析" / "需求说明.md", "# 需求\n")
            write_managed_marker(
                staging,
                {"role": "staging", "build_id": bid},
                files=["01-需求分析/需求说明.md"],
            )
            pending = _write_file(ws / f".pending_manifest_{bid}.json", "{}")
            staging_hashes = snapshot_directory_hashes(ws, staging)

            rec = create_transaction_record(
                build_id=bid,
                deliverables_dir="交付成品",
                staging_dir=f".staging_{bid}",
                pending_manifest_path=pending.name,
                staging_hashes=staging_hashes,
                state=WalState.PREPARED,
            )
            write_transaction_log(ws, rec)

            with WorkspaceBuildLock(ws, build_id="recovery"):
                res = recover_incomplete_transactions(ws)

            self.assertIsInstance(res, RecoveryResult)
            self.assertTrue(res.ok)
            self.assertEqual(res.status, Status.PASS)
            self.assertTrue(res.recovered)
            self.assertEqual(res.action, "cleaned_prepared")
            self.assertEqual(res.state, WalState.PREPARED)
            self.assertEqual(res.transaction_state, TransactionState.ABORTED)
            self.assertFalse(staging.exists())
            self.assertFalse(pending.exists())
            self.assertEqual(load_transaction_log(ws)[0], Status.MISSING)

    def test_prepared_missing_and_marker_only_staging(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td).resolve()
            bid = new_build_id("build")
            pending = _write_file(ws / f".pending_manifest_{bid}.json", "{}")
            write_transaction_log(
                ws,
                create_transaction_record(
                    build_id=bid,
                    staging_dir=f".staging_{bid}",
                    pending_manifest_path=pending.name,
                    state=WalState.PREPARED,
                ),
            )
            res = recover_incomplete_transactions(ws)
            self.assertTrue(res.ok)
            self.assertTrue(res.recovered)
            self.assertEqual(res.action, "cleaned_prepared")
            self.assertFalse(pending.exists())
            self.assertEqual(load_transaction_log(ws)[0], Status.MISSING)

            # Empty staging dir containing only .practicum-managed
            bid2 = new_build_id("build")
            staging2 = ws / f".staging_{bid2}"
            staging2.mkdir()
            write_managed_marker(staging2, {"role": "staging", "build_id": bid2})
            write_transaction_log(
                ws,
                create_transaction_record(
                    build_id=bid2,
                    staging_dir=f".staging_{bid2}",
                    state=WalState.PREPARED,
                ),
            )
            res2 = recover_incomplete_transactions(ws)
            self.assertTrue(res2.ok)
            self.assertEqual(res2.action, "cleaned_prepared")
            self.assertFalse(staging2.exists())

    def test_prepared_preserves_unmanaged_or_modified_user_files_t93(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td).resolve()

            # Case 1: extra unmanaged user file inside staging_dir
            bid1 = new_build_id("build")
            s1 = ws / f".staging_{bid1}"
            _write_file(s1 / "gen.txt", "generated")
            write_managed_marker(s1, {"role": "staging", "build_id": bid1}, files=["gen.txt"])
            hashes1 = snapshot_directory_hashes(ws, s1)
            user_file = _write_file(s1 / "手工补充.txt", "do not delete")
            write_transaction_log(
                ws,
                create_transaction_record(
                    build_id=bid1,
                    staging_dir=s1.name,
                    staging_hashes=hashes1,
                    state=WalState.PREPARED,
                ),
            )
            res1 = recover_incomplete_transactions(ws)
            self.assertEqual(res1.status, Status.CONFLICT)
            self.assertFalse(res1.recovered)
            self.assertTrue(user_file.is_file())
            self.assertEqual(load_transaction_log(ws)[0], Status.PASS)

            # Case 2: tracked file modified by user after PREPARED snapshot
            user_file.unlink()
            _write_file(s1 / "gen.txt", "user-edited")
            res2 = recover_incomplete_transactions(ws)
            self.assertEqual(res2.status, Status.CONFLICT)
            self.assertFalse(res2.recovered)
            self.assertEqual((s1 / "gen.txt").read_text(encoding="utf-8"), "user-edited")
            self.assertIn("staging_diff", res2.details)

            # Case 3: missing .practicum-managed marker
            (s1 / MANAGED_MARKER).unlink()
            res3 = recover_incomplete_transactions(ws)
            self.assertEqual(res3.status, Status.CONFLICT)
            self.assertFalse(res3.recovered)
            self.assertTrue((s1 / "gen.txt").is_file())

    def test_prepared_rejects_path_escape(self) -> None:
        with tempfile.TemporaryDirectory() as td, tempfile.TemporaryDirectory() as outside:
            ws = Path(td).resolve()
            outside_file = _write_file(Path(outside) / "precious.txt", "keep")
            write_transaction_log(
                ws,
                create_transaction_record(
                    build_id="build-escape",
                    staging_dir=str(Path(outside)),
                    state=WalState.PREPARED,
                ),
            )
            res = recover_incomplete_transactions(ws)
            self.assertEqual(res.status, Status.CONFLICT)
            self.assertTrue(outside_file.is_file())


class TestRecoverySwapped(unittest.TestCase):
    def _setup_swapped_state(self, ws: Path) -> tuple[str, Path, Path, Path, Path, str]:
        bid = new_build_id("build")
        deliv = ws / "交付成品"
        backup = ws / f".prev_{bid}"
        pending = ws / f".pending_manifest_{bid}.json"

        # Old deliverables moved to backup_dir
        _write_file(backup / "01-需求分析" / "old.txt", "old-v1")
        write_managed_marker(backup, {"role": "deliverables", "build_id": "prev"}, files=["01-需求分析/old.txt"])
        deliv_before_hashes = snapshot_directory_hashes(ws, backup)

        # Previous build_manifest.json still points to old build
        mp, prev_sha = _write_valid_manifest(ws, "build-prev", "交付成品/01-需求分析/old.txt")
        # Recreate exact content of old.txt in manifest then ensure deliv has NEW content
        old_in_deliv = ws / "交付成品" / "01-需求分析" / "old.txt"
        old_in_deliv.unlink()

        # New staged deliverables now live at deliv_dir
        _write_file(deliv / "01-需求分析" / "new.txt", "new-v2")
        write_managed_marker(deliv, {"role": "deliverables", "build_id": bid}, files=["01-需求分析/new.txt"])
        staging_hashes = snapshot_directory_hashes(ws, deliv)

        _write_file(pending, '{"pending": true}')
        rec = create_transaction_record(
            build_id=bid,
            deliverables_dir="交付成品",
            staging_dir=f".staging_{bid}",
            backup_dir=backup.name,
            pending_manifest_path=pending.name,
            deliv_before_hashes=deliv_before_hashes,
            staging_hashes=staging_hashes,
            prev_manifest_sha256=prev_sha,
            state=WalState.SWAPPED,
        )
        write_transaction_log(ws, rec)
        return bid, deliv, backup, pending, mp, prev_sha

    def test_swapped_clean_rollback_t91(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td).resolve()
            bid, deliv, backup, pending, mp, prev_sha = self._setup_swapped_state(ws)

            res = recover_incomplete_transactions(ws)
            self.assertTrue(res.ok, res.message)
            self.assertTrue(res.recovered)
            self.assertEqual(res.action, "rolled_back_swapped")
            self.assertEqual(res.state, WalState.SWAPPED)
            self.assertEqual(res.transaction_state, TransactionState.ABORTED)
            self.assertEqual(res.build_id, bid)

            # Old deliverables restored, new deliverables removed, backup/pending/WAL gone.
            self.assertTrue((deliv / "01-需求分析" / "old.txt").is_file())
            self.assertEqual((deliv / "01-需求分析" / "old.txt").read_text(encoding="utf-8"), "old-v1")
            self.assertFalse((deliv / "01-需求分析" / "new.txt").exists())
            self.assertFalse(backup.exists())
            self.assertFalse(pending.exists())
            self.assertEqual(load_transaction_log(ws)[0], Status.MISSING)
            self.assertEqual(sha256_file(mp), prev_sha)

    def test_swapped_clean_rollback_when_backup_was_empty(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td).resolve()
            bid = new_build_id("build")
            deliv = ws / "交付成品"
            backup = ws / f".prev_{bid}"
            backup.mkdir()
            write_managed_marker(backup, {"role": "deliverables_backup", "build_id": bid})
            _write_file(deliv / "03-Oracle实施" / "01_ddl.sql", "CREATE TABLE T(id INT);\n")
            write_managed_marker(deliv, {"role": "deliverables", "build_id": bid}, files=["03-Oracle实施/01_ddl.sql"])
            staging_hashes = snapshot_directory_hashes(ws, deliv)

            write_transaction_log(
                ws,
                create_transaction_record(
                    build_id=bid,
                    deliverables_dir="交付成品",
                    backup_dir=backup.name,
                    deliv_before_hashes={},
                    staging_hashes=staging_hashes,
                    prev_manifest_sha256=None,
                    state=WalState.SWAPPED,
                ),
            )

            res = recover_incomplete_transactions(ws)
            self.assertTrue(res.ok, res.message)
            self.assertTrue(res.recovered)
            self.assertEqual(res.action, "rolled_back_swapped")
            self.assertFalse(deliv.exists())
            self.assertFalse(backup.exists())
            self.assertEqual(load_transaction_log(ws)[0], Status.MISSING)

    def test_swapped_preserves_user_modification_in_deliverables_t93(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td).resolve()
            _, deliv, backup, pending, _, _ = self._setup_swapped_state(ws)

            # User edits a file in deliverables_dir during crash window
            _write_file(deliv / "01-需求分析" / "new.txt", "user-manual-edit")
            res = recover_incomplete_transactions(ws)
            self.assertEqual(res.status, Status.CONFLICT)
            self.assertFalse(res.recovered)
            self.assertEqual(res.action, "conflict_swapped")
            self.assertEqual((deliv / "01-需求分析" / "new.txt").read_text(encoding="utf-8"), "user-manual-edit")
            self.assertTrue((backup / "01-需求分析" / "old.txt").is_file())
            self.assertTrue(pending.is_file())
            self.assertEqual(load_transaction_log(ws)[0], Status.PASS)

    def test_swapped_preserves_user_modification_in_backup_t93(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td).resolve()
            _, deliv, backup, _, _, _ = self._setup_swapped_state(ws)

            # User adds a file inside backup_dir during crash window
            extra = _write_file(backup / "我的备份笔记.txt", "keep me")
            res = recover_incomplete_transactions(ws)
            self.assertEqual(res.status, Status.CONFLICT)
            self.assertFalse(res.recovered)
            self.assertTrue(extra.is_file())
            self.assertTrue((deliv / "01-需求分析" / "new.txt").is_file())
            self.assertEqual(load_transaction_log(ws)[0], Status.PASS)

    def test_swapped_refuses_rollback_when_manifest_changed(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td).resolve()
            bid, deliv, backup, _, _, _ = self._setup_swapped_state(ws)
            # Simulate manifest replaced right before crash (before WAL moved to MANIFEST_COMMITTED)
            _write_valid_manifest(ws, bid, "交付成品/01-需求分析/new.txt")

            res = recover_incomplete_transactions(ws)
            self.assertEqual(res.status, Status.CONFLICT)
            self.assertFalse(res.recovered)
            self.assertTrue((deliv / "01-需求分析" / "new.txt").is_file())
            self.assertTrue((backup / "01-需求分析" / "old.txt").is_file())

    def test_swapped_refuses_mismatched_deliverables_dir_arg(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td).resolve()
            _, deliv, backup, _, _, _ = self._setup_swapped_state(ws)

            res = recover_incomplete_transactions(ws, deliverables_dir="其他目录")
            self.assertEqual(res.status, Status.CONFLICT)
            self.assertFalse(res.recovered)
            self.assertTrue(deliv.is_dir())
            self.assertTrue(backup.is_dir())

    def test_swapped_preserves_empty_subdir_in_empty_backup(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td).resolve()
            bid = new_build_id("build")
            deliv = ws / "交付成品"
            backup = ws / f".prev_{bid}"
            (backup / "用户新建空目录").mkdir(parents=True)
            write_managed_marker(backup, {"role": "deliverables_backup", "build_id": bid}, files=[])
            _write_file(deliv / "a.txt", "v2")
            write_managed_marker(deliv, {"role": "deliverables", "build_id": bid}, files=["a.txt"])
            write_transaction_log(
                ws,
                create_transaction_record(
                    build_id=bid,
                    deliverables_dir="交付成品",
                    backup_dir=backup.name,
                    deliv_before_hashes={},
                    staging_hashes=snapshot_directory_hashes(ws, deliv),
                    state=WalState.SWAPPED,
                ),
            )
            res = recover_incomplete_transactions(ws)
            self.assertEqual(res.status, Status.CONFLICT)
            self.assertTrue((backup / "用户新建空目录").is_dir())
            self.assertTrue((deliv / "a.txt").is_file())


class TestRecoveryManifestCommitted(unittest.TestCase):
    def _setup_committed_state(
        self,
        ws: Path,
        *,
        include_managed_files: bool = True,
        with_marker: bool = True,
    ) -> tuple[str, Path, Path, Path, Path]:
        bid = new_build_id("build")
        deliv = ws / "交付成品"
        backup = ws / f".prev_{bid}"
        pending = ws / f".pending_manifest_{bid}.json"

        _write_file(backup / "01-需求分析" / "old.txt", "old-v1")
        if with_marker:
            if include_managed_files:
                write_managed_marker(backup, {"role": "deliverables", "build_id": "prev"}, files=["01-需求分析/old.txt"])
            else:
                write_managed_marker(backup, {"role": "deliverables", "build_id": "prev"})
        deliv_before_hashes = snapshot_directory_hashes(ws, backup)

        mp, new_sha = _write_valid_manifest(ws, bid, "交付成品/01-需求分析/new.txt")
        _write_file(pending, '{"pending": true}')
        write_transaction_log(
            ws,
            create_transaction_record(
                build_id=bid,
                deliverables_dir="交付成品",
                backup_dir=backup.name,
                pending_manifest_path=pending.name,
                deliv_before_hashes=deliv_before_hashes,
                new_manifest_sha256=new_sha,
                state=WalState.MANIFEST_COMMITTED,
            ),
        )
        return bid, deliv, backup, pending, mp

    def test_manifest_committed_clean_finalization_t92(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td).resolve()
            bid, deliv, backup, pending, mp = self._setup_committed_state(ws)

            res = recover_incomplete_transactions(ws)
            self.assertTrue(res.ok, res.message)
            self.assertTrue(res.recovered)
            self.assertEqual(res.action, "finalized_committed")
            self.assertEqual(res.state, WalState.MANIFEST_COMMITTED)
            self.assertEqual(res.transaction_state, TransactionState.COMMITTED)
            self.assertEqual(res.build_id, bid)

            self.assertFalse(backup.exists())
            self.assertFalse(pending.exists())
            self.assertTrue(mp.is_file())
            self.assertTrue((deliv / "01-需求分析" / "new.txt").is_file())
            self.assertEqual(load_transaction_log(ws)[0], Status.MISSING)

    def test_manifest_committed_legacy_minimal_marker_matching_snapshot(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td).resolve()
            _, _, backup, pending, _ = self._setup_committed_state(ws, include_managed_files=False)

            res = recover_incomplete_transactions(ws)
            self.assertTrue(res.ok, res.message)
            self.assertEqual(res.action, "finalized_committed")
            self.assertFalse(backup.exists())
            self.assertFalse(pending.exists())

    def test_manifest_committed_preserves_modified_backup_t93(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td).resolve()
            _, deliv, backup, _, mp = self._setup_committed_state(ws)
            extra = _write_file(backup / "用户改动.txt", "keep backup")

            res = recover_incomplete_transactions(ws)
            self.assertEqual(res.status, Status.CONFLICT)
            self.assertFalse(res.recovered)
            self.assertEqual(res.action, "conflict_committed_backup")
            self.assertEqual(res.transaction_state, TransactionState.COMMITTED_WITH_BACKUP)
            self.assertIn(backup.name, res.preserved_paths)
            self.assertTrue(extra.is_file())
            self.assertTrue(mp.is_file())
            self.assertTrue((deliv / "01-需求分析" / "new.txt").is_file())
            # Pending manifest and WAL are cleared once commit point is confirmed.
            self.assertEqual(load_transaction_log(ws)[0], Status.MISSING)

    def test_manifest_committed_preserves_unmarked_backup(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td).resolve()
            _, _, backup, _, _ = self._setup_committed_state(ws, with_marker=False)

            res = recover_incomplete_transactions(ws)
            self.assertEqual(res.status, Status.CONFLICT)
            self.assertEqual(res.transaction_state, TransactionState.COMMITTED_WITH_BACKUP)
            self.assertTrue((backup / "01-需求分析" / "old.txt").is_file())
            self.assertEqual(load_transaction_log(ws)[0], Status.MISSING)

    def test_manifest_committed_rejects_mismatched_manifest(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td).resolve()
            _, _, backup, _, _ = self._setup_committed_state(ws)
            _write_valid_manifest(ws, "other-build-id", "交付成品/01-需求分析/new.txt")

            res = recover_incomplete_transactions(ws)
            self.assertEqual(res.status, Status.CONFLICT)
            self.assertEqual(res.action, "conflict_committed_manifest")
            self.assertTrue((backup / "01-需求分析" / "old.txt").is_file())

    def test_manifest_committed_missing_backup_finalizes(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td).resolve()
            bid = new_build_id("build")
            _, new_sha = _write_valid_manifest(ws, bid, "交付成品/01-需求分析/new.txt")
            pending = _write_file(ws / f".pending_manifest_{bid}.json", "{}")
            write_transaction_log(
                ws,
                create_transaction_record(
                    build_id=bid,
                    backup_dir=f".prev_{bid}",
                    pending_manifest_path=pending.name,
                    new_manifest_sha256=new_sha,
                    state=WalState.MANIFEST_COMMITTED,
                ),
            )
            res = recover_incomplete_transactions(ws)
            self.assertTrue(res.ok)
            self.assertEqual(res.action, "finalized_committed")
            self.assertEqual(res.transaction_state, TransactionState.COMMITTED)
            self.assertFalse(pending.exists())
            self.assertEqual(load_transaction_log(ws)[0], Status.MISSING)


class TestCorruptTerminalAndOrphans(unittest.TestCase):
    def test_corrupt_log_does_not_delete_anything(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td).resolve()
            orphan = ws / ".staging_build-20260101T000000Z-aaaa1111bbbb"
            _write_file(orphan / "a.txt", "gen")
            write_managed_marker(orphan, {"role": "staging"}, files=["a.txt"])
            _write_file(ws / TRANSACTION_LOG_FILENAME, "{corrupt json")

            res = recover_incomplete_transactions(ws)
            self.assertEqual(res.status, Status.CORRUPT)
            self.assertFalse(res.recovered)
            self.assertEqual(res.action, "corrupt_log")
            self.assertTrue(orphan.is_dir())
            self.assertTrue((ws / TRANSACTION_LOG_FILENAME).is_file())

    def test_terminal_states_cleared(self) -> None:
        for terminal in TERMINAL_WAL_STATES:
            with tempfile.TemporaryDirectory() as td:
                ws = Path(td).resolve()
                write_transaction_log(
                    ws,
                    create_transaction_record(build_id="build-term", state=terminal),
                )
                res = recover_incomplete_transactions(ws)
                self.assertTrue(res.ok)
                self.assertTrue(res.recovered)
                self.assertEqual(res.action, "cleared_terminal")
                self.assertEqual(res.state, terminal)
                self.assertEqual(load_transaction_log(ws)[0], Status.MISSING)

    def test_cleanup_orphan_temp_dirs_t96(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td).resolve()

            # 1) Clean managed orphan staging dir -> removed
            s_clean = ws / ".staging_build-20260101T000000Z-clean0000001"
            _write_file(s_clean / "out.txt", "ok")
            write_managed_marker(
                s_clean,
                {"role": "staging", "managed_hashes": {"out.txt": sha256_file(s_clean / "out.txt")}},
                files=["out.txt"],
            )

            # 2) Clean managed orphan backup dir (marker-only) -> removed
            p_clean = ws / ".prev_build-20260101T000000Z-clean0000002"
            p_clean.mkdir()
            write_managed_marker(p_clean, {"role": "deliverables_backup"})

            # 3) Orphan pending manifest -> removed
            pm_clean = _write_file(ws / ".pending_manifest_build-20260101T000000Z-clean0000003.json", "{}")

            # 4) Active staging dir -> skipped (neither removed nor preserved)
            s_active = ws / ".staging_build-20260101T000000Z-active000001"
            s_active.mkdir()
            write_managed_marker(s_active, {"role": "staging"})

            # 5) Unmarked staging dir -> preserved!
            s_unmarked = ws / ".staging_build-20260101T000000Z-unmarked0001"
            unmarked_file = _write_file(s_unmarked / "user.txt", "keep")

            # 6) Marked dir with unmanaged user file -> preserved!
            s_extra = ws / ".prev_build-20260101T000000Z-extra0000001"
            _write_file(s_extra / "gen.txt", "gen")
            write_managed_marker(s_extra, {"role": "deliverables"}, files=["gen.txt"])
            extra_file = _write_file(s_extra / "用户文件.txt", "keep")

            # 7) Marked dir whose managed file hash changed -> preserved!
            s_tampered = ws / ".staging_build-20260101T000000Z-tamper000001"
            _write_file(s_tampered / "gen.txt", "orig")
            write_managed_marker(
                s_tampered,
                {"role": "staging", "managed_hashes": {"gen.txt": sha256_file(s_tampered / "gen.txt")}},
                files=["gen.txt"],
            )
            _write_file(s_tampered / "gen.txt", "edited-by-user")

            # 8) Non-matching directory (.staging_manual) -> untouched
            s_manual = ws / ".staging_manual"
            _write_file(s_manual / "notes.txt", "manual")

            # 9) Symlink matching orphan pattern -> preserved!
            real_dir = ws / "real_keep_dir"
            _write_file(real_dir / "safe.txt", "safe")
            s_link = ws / ".staging_build-20260101T000000Z-symlink00001"
            symlink_created = False
            try:
                s_link.symlink_to(real_dir)
                symlink_created = True
            except OSError:
                pass

            res = cleanup_orphan_temp_dirs(ws, active_names=[s_active.name])
            self.assertIsInstance(res, OrphanCleanupResult)

            self.assertEqual(
                set(res.removed),
                {s_clean.name, p_clean.name, pm_clean.name},
            )
            self.assertFalse(s_clean.exists())
            self.assertFalse(p_clean.exists())
            self.assertFalse(pm_clean.exists())
            self.assertTrue(s_active.is_dir())
            self.assertNotIn(s_active.name, res.removed)
            self.assertNotIn(s_active.name, res.preserved)

            self.assertTrue(unmarked_file.is_file())
            self.assertTrue(extra_file.is_file())
            self.assertEqual((s_tampered / "gen.txt").read_text(encoding="utf-8"), "edited-by-user")
            self.assertTrue((s_manual / "notes.txt").is_file())
            self.assertIn(s_unmarked.name, res.preserved)
            self.assertIn(s_extra.name, res.preserved)
            self.assertIn(s_tampered.name, res.preserved)
            if symlink_created:
                self.assertIn(s_link.name, res.preserved)
                self.assertTrue((real_dir / "safe.txt").is_file())

    def test_missing_wal_triggers_orphan_cleanup(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td).resolve()
            s_clean = ws / ".staging_build-20260101T000000Z-orphan000001"
            s_clean.mkdir()
            write_managed_marker(s_clean, {"role": "staging"})
            s_unmarked = ws / ".staging_build-20260101T000000Z-keep00000001"
            _write_file(s_unmarked / "keep.txt", "keep")

            res = recover_incomplete_transactions(ws)
            self.assertTrue(res.ok)
            self.assertFalse(res.recovered)
            self.assertEqual(res.action, "none")
            self.assertFalse(s_clean.exists())
            self.assertIn(s_clean.name, res.removed_paths)
            self.assertTrue((s_unmarked / "keep.txt").is_file())
            self.assertIn(s_unmarked.name, res.preserved_paths)


class TestHardenedOrphanAndWalUndoRedo(unittest.TestCase):
    def _create_prev_release(self, ws: Path, prev_bid: str = "build-prev") -> tuple[Path, Path, dict[str, str], str]:
        deliv = ws / "交付成品"
        sql_fp = _write_file(deliv / "03-Oracle实施" / "01_ddl.sql", "CREATE TABLE t(id NUMBER);\n")
        write_managed_marker(
            deliv,
            {"role": "deliverables", "build_id": prev_bid},
            managed_hashes={"03-Oracle实施/01_ddl.sql": sha256_file(sql_fp)},
        )
        deliv_snap = snapshot_directory_hashes(ws, deliv)
        mp, prev_sha = _write_valid_manifest(ws, prev_bid, "交付成品/03-Oracle实施/01_ddl.sql")
        return deliv, mp, deliv_snap, prev_sha

    def test_cleanup_orphan_preserves_modified_backup_sql_t97(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td).resolve()
            self._create_prev_release(ws)
            backup = ws / ".prev_build-20260101T000000Z-t97"
            sql_fp = _write_file(backup / "03-Oracle实施" / "01_ddl.sql", "CREATE TABLE t(id NUMBER);\n")
            write_managed_marker(
                backup,
                {"role": "deliverables_backup", "build_id": "prev"},
                managed_hashes={"03-Oracle实施/01_ddl.sql": sha256_file(sql_fp)},
            )
            # User adds USER_NOTE inside orphan backup SQL.
            _write_file(sql_fp, "CREATE TABLE t(id NUMBER);\n-- USER_NOTE: keep this\n")

            res = cleanup_orphan_temp_dirs(ws)
            self.assertIn(backup.name, res.preserved)
            self.assertNotIn(backup.name, res.removed)
            self.assertIn("USER_NOTE", sql_fp.read_text(encoding="utf-8"))

    def test_cleanup_orphan_preserves_missing_managed_hashes_t98(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td).resolve()
            self._create_prev_release(ws)

            b_no_hash = ws / ".prev_build-20260101T000000Z-nohash"
            f1 = _write_file(b_no_hash / "03-Oracle实施" / "01_ddl.sql", "SELECT 1 FROM dual;\n")
            write_managed_marker(b_no_hash, {"role": "deliverables_backup"}, files=["03-Oracle实施/01_ddl.sql"])

            s_no_hash = ws / ".staging_build-20260101T000000Z-nohash"
            f2 = _write_file(s_no_hash / "report.pdf", b"%PDF-1.4")
            write_managed_marker(s_no_hash, {"role": "staging"}, files=["report.pdf"])

            # Empty managed_hashes must also be preserved.
            s_empty_hash = ws / ".staging_build-20260101T000000Z-emptyhash"
            f3 = _write_file(s_empty_hash / "a.txt", "data")
            write_managed_marker(s_empty_hash, {"role": "staging"}, files=["a.txt"], managed_hashes={})

            # Partial managed_hashes missing one actual file must also be preserved.
            s_partial = ws / ".staging_build-20260101T000000Z-partial"
            fa = _write_file(s_partial / "a.txt", "a")
            fb = _write_file(s_partial / "b.txt", "b")
            write_managed_marker(
                s_partial,
                {"role": "staging"},
                files=["a.txt", "b.txt"],
                managed_hashes={"a.txt": sha256_file(fa)},
            )

            # Legacy file_hashes covering all files cleanly IS removed.
            s_legacy_ok = ws / ".staging_build-20260101T000000Z-legacyok"
            fl = _write_file(s_legacy_ok / "ok.txt", "ok")
            write_managed_marker(
                s_legacy_ok,
                {"role": "staging", "file_hashes": {"ok.txt": sha256_file(fl)}},
            )

            res = cleanup_orphan_temp_dirs(ws)
            self.assertIn(b_no_hash.name, res.preserved)
            self.assertIn(s_no_hash.name, res.preserved)
            self.assertIn(s_empty_hash.name, res.preserved)
            self.assertIn(s_partial.name, res.preserved)
            self.assertIn(s_legacy_ok.name, res.removed)
            self.assertTrue(f1.is_file())
            self.assertTrue(f2.is_file())
            self.assertTrue(f3.is_file())
            self.assertTrue(fb.is_file())
            self.assertFalse(s_legacy_ok.exists())

    def test_cleanup_orphan_preserves_when_deliverables_missing_or_wal_active(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td).resolve()
            # 交付成品/ is absent -> non-empty .prev_build-* is the only recoverable version.
            backup = ws / ".prev_build-20260101T000000Z-onlycopy"
            sql_fp = _write_file(backup / "03-Oracle实施" / "01_ddl.sql", "CREATE TABLE t(id INT);\n")
            write_managed_marker(
                backup,
                {"role": "deliverables_backup"},
                managed_hashes={"03-Oracle实施/01_ddl.sql": sha256_file(sql_fp)},
            )
            res_missing_deliv = cleanup_orphan_temp_dirs(ws)
            self.assertIn(backup.name, res_missing_deliv.preserved)
            self.assertTrue(sql_fp.is_file())

            # Now create 交付成品/, but write an active WAL -> everything preserved!
            _write_file(ws / "交付成品" / "03-Oracle实施" / "01_ddl.sql", "CREATE TABLE t2(id INT);\n")
            staging = ws / ".staging_build-20260101T000000Z-walactive"
            sf = _write_file(staging / "x.txt", "x")
            write_managed_marker(staging, {"role": "staging"}, managed_hashes={"x.txt": sha256_file(sf)})
            pm = _write_file(ws / ".pending_manifest_build-20260101T000000Z-walactive.json", "{}")
            write_transaction_log(ws, create_transaction_record(build_id="build-active", state=WalState.PREPARED))

            res_wal = cleanup_orphan_temp_dirs(ws)
            self.assertIn(backup.name, res_wal.preserved)
            self.assertIn(staging.name, res_wal.preserved)
            self.assertIn(pm.name, res_wal.preserved)
            self.assertEqual(res_wal.removed, [])

    def test_wal_f01_crash_between_rename_deliv_to_backup_and_staging_to_deliv_t99(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td).resolve()
            deliv, mp, deliv_before, prev_sha = self._create_prev_release(ws, "build-prev")

            bid = new_build_id("build")
            backup = ws / f".prev_{bid}"
            staging = ws / f".staging_{bid}"
            deliv.rename(backup)
            new_fp = _write_file(staging / "03-Oracle实施" / "01_ddl.sql", "CREATE TABLE t_v2(id INT);\n")
            write_managed_marker(
                staging,
                {"role": "staging", "build_id": bid},
                managed_hashes={"03-Oracle实施/01_ddl.sql": sha256_file(new_fp)},
            )
            staging_snap = snapshot_directory_hashes(ws, staging)
            pending = _write_file(ws / f".pending_manifest_{bid}.json", "{}")

            write_transaction_log(
                ws,
                create_transaction_record(
                    build_id=bid,
                    previous_build_id="build-prev",
                    deliverables_dir="交付成品",
                    staging_dir=staging.name,
                    backup_dir=backup.name,
                    pending_manifest_path=pending.name,
                    deliv_before_hashes=deliv_before,
                    staging_hashes=staging_snap,
                    prev_manifest_sha256=prev_sha,
                    expected_manifest_sha256="f" * 64,
                    state=WalState.PREPARED,
                ),
            )

            res = recover_incomplete_transactions(ws)
            self.assertTrue(res.ok, res.message)
            self.assertTrue(res.recovered)
            self.assertEqual(res.action, "undo_restored_backup")
            self.assertEqual(res.transaction_state, TransactionState.ABORTED)
            self.assertEqual(snapshot_directory_hashes(ws, deliv), deliv_before)
            self.assertFalse(backup.exists())
            self.assertFalse(staging.exists())
            self.assertFalse(pending.exists())
            self.assertEqual(sha256_file(mp), prev_sha)
            self.assertEqual(load_transaction_log(ws)[0], Status.MISSING)

            # T105: Second consecutive recovery is idempotent no-op.
            res2 = recover_incomplete_transactions(ws)
            self.assertTrue(res2.ok)
            self.assertFalse(res2.recovered)
            self.assertEqual(res2.action, "none")

    def test_wal_f02_crash_after_second_rename_while_wal_still_prepared_t100(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td).resolve()
            deliv, mp, deliv_before, prev_sha = self._create_prev_release(ws, "build-prev")

            bid = new_build_id("build")
            backup = ws / f".prev_{bid}"
            deliv.rename(backup)
            new_fp = _write_file(deliv / "03-Oracle实施" / "01_ddl.sql", "CREATE TABLE t_v2(id INT);\n")
            write_managed_marker(
                deliv,
                {"role": "deliverables", "build_id": bid},
                managed_hashes={"03-Oracle实施/01_ddl.sql": sha256_file(new_fp)},
            )
            staging_snap = snapshot_directory_hashes(ws, deliv)
            pending = _write_file(ws / f".pending_manifest_{bid}.json", "{}")

            write_transaction_log(
                ws,
                create_transaction_record(
                    build_id=bid,
                    previous_build_id="build-prev",
                    deliverables_dir="交付成品",
                    staging_dir=f".staging_{bid}",  # Already renamed onto deliv
                    backup_dir=backup.name,
                    pending_manifest_path=pending.name,
                    deliv_before_hashes=deliv_before,
                    staging_hashes=staging_snap,
                    prev_manifest_sha256=prev_sha,
                    expected_manifest_sha256="e" * 64,
                    state=WalState.PREPARED,
                ),
            )

            res = recover_incomplete_transactions(ws)
            self.assertTrue(res.ok, res.message)
            self.assertTrue(res.recovered)
            self.assertEqual(res.action, "rolled_back_swapped")
            self.assertEqual(snapshot_directory_hashes(ws, deliv), deliv_before)
            self.assertFalse(backup.exists())
            self.assertFalse(pending.exists())
            self.assertEqual(sha256_file(mp), prev_sha)
            self.assertEqual(load_transaction_log(ws)[0], Status.MISSING)

    def test_wal_f03_crash_after_manifest_committed_wal_still_swapped_redo_t101(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td).resolve()
            deliv, mp, deliv_before, prev_sha = self._create_prev_release(ws, "build-prev")

            bid = new_build_id("build")
            backup = ws / f".prev_{bid}"
            deliv.rename(backup)
            _write_file(deliv / "03-Oracle实施" / "01_ddl.sql", "CREATE TABLE t_v2(id INT);\n")
            write_managed_marker(deliv, {"role": "deliverables", "build_id": bid}, files=["03-Oracle实施/01_ddl.sql"])
            staging_snap = snapshot_directory_hashes(ws, deliv)

            # Write new manifest (commit point crossed) while WAL is STILL SWAPPED!
            _, expected_new_sha = _write_valid_manifest(ws, bid, "交付成品/03-Oracle实施/01_ddl.sql")
            pending = _write_file(ws / f".pending_manifest_{bid}.json", mp.read_text(encoding="utf-8"))

            write_transaction_log(
                ws,
                create_transaction_record(
                    build_id=bid,
                    previous_build_id="build-prev",
                    deliverables_dir="交付成品",
                    staging_dir=f".staging_{bid}",
                    backup_dir=backup.name,
                    pending_manifest_path=pending.name,
                    deliv_before_hashes=deliv_before,
                    staging_hashes=staging_snap,
                    prev_manifest_sha256=prev_sha,
                    expected_manifest_sha256=expected_new_sha,
                    state=WalState.SWAPPED,
                ),
            )

            res = recover_incomplete_transactions(ws)
            self.assertTrue(res.ok, res.message)
            self.assertTrue(res.recovered)
            self.assertEqual(res.action, "redo_committed")
            self.assertEqual(res.transaction_state, TransactionState.COMMITTED)
            self.assertEqual(snapshot_directory_hashes(ws, deliv), staging_snap)
            self.assertEqual(sha256_file(mp), expected_new_sha)
            self.assertFalse(backup.exists())
            self.assertFalse(pending.exists())
            self.assertEqual(load_transaction_log(ws)[0], Status.MISSING)

            # Sub-case: backup already absent -> redo_finalized
            pending2 = _write_file(ws / f".pending_manifest_{bid}.json", mp.read_text(encoding="utf-8"))
            write_transaction_log(
                ws,
                create_transaction_record(
                    build_id=bid,
                    previous_build_id="build-prev",
                    deliverables_dir="交付成品",
                    backup_dir=backup.name,
                    pending_manifest_path=pending2.name,
                    deliv_before_hashes=deliv_before,
                    staging_hashes=staging_snap,
                    prev_manifest_sha256=prev_sha,
                    expected_manifest_sha256=expected_new_sha,
                    state=WalState.SWAPPED,
                ),
            )
            res2 = recover_incomplete_transactions(ws)
            self.assertTrue(res2.ok)
            self.assertEqual(res2.action, "redo_finalized")
            self.assertEqual(res2.transaction_state, TransactionState.COMMITTED)
            self.assertFalse(pending2.exists())

            # Sub-case: deliverables modified after commit -> CONFLICT, WAL retained
            _write_file(deliv / "03-Oracle实施" / "01_ddl.sql", "CREATE TABLE t_user_edit(id INT);\n")
            write_transaction_log(
                ws,
                create_transaction_record(
                    build_id=bid,
                    previous_build_id="build-prev",
                    deliverables_dir="交付成品",
                    deliv_before_hashes=deliv_before,
                    staging_hashes=staging_snap,
                    prev_manifest_sha256=prev_sha,
                    expected_manifest_sha256=expected_new_sha,
                    state=WalState.SWAPPED,
                ),
            )
            res3 = recover_incomplete_transactions(ws)
            self.assertEqual(res3.status, Status.CONFLICT)
            self.assertEqual(res3.action, "conflict_redo_deliverables")
            self.assertEqual(load_transaction_log(ws)[0], Status.PASS)

    def test_wal_first_publish_undo_and_mid_recovery_crash_t104_t105(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td).resolve()
            bid = new_build_id("build")
            deliv = ws / "交付成品"
            _write_file(deliv / "01-需求分析" / "a.txt", "first-publish")
            write_managed_marker(deliv, {"role": "deliverables", "build_id": bid}, files=["01-需求分析/a.txt"])
            staging_snap = snapshot_directory_hashes(ws, deliv)

            # Morphology D: first publish, no prev manifest, no backup, no staging
            write_transaction_log(
                ws,
                create_transaction_record(
                    build_id=bid,
                    deliverables_dir="交付成品",
                    deliv_before_hashes={},
                    staging_hashes=staging_snap,
                    state=WalState.SWAPPED,
                ),
            )
            res_d = recover_incomplete_transactions(ws)
            self.assertTrue(res_d.ok, res_d.message)
            self.assertEqual(res_d.action, "rolled_back_swapped")
            self.assertFalse(deliv.exists())
            self.assertEqual(load_transaction_log(ws)[0], Status.MISSING)

        # T104: simulated crash midway through Morphology B (backup already renamed to deliv, staging still exists)
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td).resolve()
            deliv, _, deliv_before, prev_sha = self._create_prev_release(ws, "build-prev")
            bid = new_build_id("build")
            staging = ws / f".staging_{bid}"
            _write_file(staging / "new.txt", "new")
            write_managed_marker(staging, {"role": "staging", "build_id": bid}, files=["new.txt"])
            write_transaction_log(
                ws,
                create_transaction_record(
                    build_id=bid,
                    previous_build_id="build-prev",
                    deliverables_dir="交付成品",
                    staging_dir=staging.name,
                    backup_dir=f".prev_{bid}",  # Already restored to deliv
                    deliv_before_hashes=deliv_before,
                    staging_hashes=snapshot_directory_hashes(ws, staging),
                    prev_manifest_sha256=prev_sha,
                    state=WalState.SWAPPED,
                ),
            )
            res_mid = recover_incomplete_transactions(ws)
            self.assertTrue(res_mid.ok, res_mid.message)
            self.assertEqual(res_mid.action, "cleaned_prepared")
            self.assertFalse(staging.exists())
            self.assertEqual(snapshot_directory_hashes(ws, deliv), deliv_before)
            self.assertEqual(load_transaction_log(ws)[0], Status.MISSING)

            # T105: consecutive call is idempotent.
            res_again = recover_incomplete_transactions(ws)
            self.assertTrue(res_again.ok)
            self.assertFalse(res_again.recovered)
            self.assertEqual(res_again.action, "none")

    def test_check_artifact_integrity_stage_detects_incomplete_wal_t112(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td).resolve()
            self._create_prev_release(ws, "build-prev")
            paths = {
                "deliverables_dir": "交付成品",
                "sql_dist_dir": "sql/dist",
                "sql_src_dir": "sql/src",
                "tfd_dir": "specs/tfd",
                "dfd_dir": "specs/dfd",
                "er_dir": "specs/er",
                "dd_file": "specs/dd.json",
                "relations_file": "specs/relations.json",
                "facts_file": "specs/project_facts.json",
                "ppt_deck_file": "ppt/deck.json",
                "report_dir": "report",
            }
            # Hanging PREPARED WAL
            write_transaction_log(
                ws,
                create_transaction_record(build_id="build-hang", state=WalState.PREPARED),
            )
            strict_res = check_artifact_integrity_stage(ws, paths, profile="draft", strict=True)
            self.assertEqual(strict_res["status"], Status.FAIL.value)
            self.assertEqual(strict_res["details"]["code"], "INCOMPLETE-TRANSACTION-WAL")

            release_res = check_artifact_integrity_stage(ws, paths, profile="release", strict=False)
            self.assertEqual(release_res["status"], Status.FAIL.value)
            self.assertEqual(release_res["details"]["code"], "INCOMPLETE-TRANSACTION-WAL")

            # Non-strict draft remains compatible with T96.
            draft_res = check_artifact_integrity_stage(ws, paths, profile="draft", strict=False)
            self.assertEqual(draft_res["status"], Status.PASS.value)

            # Corrupt WAL also fails under strict/release.
            (ws / TRANSACTION_LOG_FILENAME).write_text("{corrupt", encoding="utf-8")
            corrupt_res = check_artifact_integrity_stage(ws, paths, profile="release", strict=True)
            self.assertEqual(corrupt_res["status"], Status.FAIL.value)
            self.assertEqual(corrupt_res["details"]["code"], "INCOMPLETE-TRANSACTION-WAL")

            # Terminal WAL does not fail.
            write_transaction_log(
                ws,
                create_transaction_record(build_id="build-done", state=WalState.CLEANED),
            )
            ok_res = check_artifact_integrity_stage(ws, paths, profile="release", strict=True)
            self.assertNotEqual(ok_res.get("details", {}).get("code"), "INCOMPLETE-TRANSACTION-WAL")


if __name__ == "__main__":
    unittest.main()
