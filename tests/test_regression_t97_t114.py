#!/usr/bin/env python3
"""Fault-injection regression suite for v1.0.0 final wave (T97–T114).

Covers:
- T97:  Orphan backup SQL modified with USER_NOTE preserved across --only tables
- T98:  Orphan backup missing managed_hashes never auto-deleted
- T99:  F01 crash after old deliverables renamed to backup -> restart UNDO recovery
- T100: F02 crash after new deliverables swapped before WAL SWAPPED -> restart UNDO recovery
- T101: F03 crash after manifest committed before WAL MANIFEST_COMMITTED -> REDO forward recovery
- T102: F05 OSError writing WAL MANIFEST_COMMITTED never rolls back committed release -> restart REDO cleanup
- T103: Post-rollback consistency verification against previous_build_id before clearing WAL
- T104: Crash during recovery -> second restart still recovers cleanly
- T105: Repeated recover_incomplete_transactions calls are idempotent
- T106: F04 crash after first diagram EDX replaced -> retry build_diagrams passes
- T107: F08 OSError(ENOSPC) during SVG os.replace -> clean Status.FAIL without uncaught crash
- T108: Immediate retry after diagram commit failure -> PASS with matching hashes
- T109: F07 crash after PPT os.replace before stage promotion -> retry build_ppt passes
- T110: OSError writing pending PPT stage manifest -> existing valid PPT preserved
- T111: Windows Office PermissionError during PPT os.replace -> clean Status.FAIL, existing PPT preserved
- T112: Incomplete WAL causes check --profile release --strict to FAIL with INCOMPLETE-TRANSACTION-WAL
- T113: AST scan confirms zero duplicate top-level def/class across scripts/ and tests/
- T114: Real subprocess os._exit(99) at rename / save_manifest_atomic / os.replace -> real subprocess recovery
"""

from __future__ import annotations

import ast
import errno
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

SKILL_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = SKILL_ROOT / "scripts"
PRACTICUM = SCRIPTS_DIR / "practicum.py"

if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from core import build_diagrams as mod_diagrams  # noqa: E402
from core import build_docs as mod_docs  # noqa: E402
from core import release_tx as mod_release  # noqa: E402
from core.builders import (  # noqa: E402
    BUILD_MANIFEST_NAME,
    build_diagrams,
    build_manifest_payload,
    build_ppt,
    collect_src_hashes,
    commit_deliverables_and_manifest,
    load_practicum_manifest_strict,
    stage_deliverables,
)
from core.io_utils import utf8_env  # noqa: E402
from core.lifecycle import snapshot_directory_hashes  # noqa: E402
from core.manifest import (  # noqa: E402
    STAGE_MANIFEST_FILENAME,
    load_stage_manifest_strict,
    record_pending_stage_artifacts,
    sha256_file,
)
from core.status import Status, TransactionState  # noqa: E402
from core.transaction import (  # noqa: E402
    TRANSACTION_LOG_FILENAME,
    WalState,
    cleanup_orphan_temp_dirs,
    create_transaction_record,
    recover_incomplete_transactions,
    write_transaction_log,
)
from core.workspace import make_staging_dir, new_build_id, write_managed_marker  # noqa: E402


def _run_practicum(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-B", str(PRACTICUM), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=utf8_env(),
    )


def _parse_json(proc: subprocess.CompletedProcess[str]) -> dict[str, Any]:
    text = (proc.stdout or "").strip()
    assert text, f"Expected JSON stdout, got empty. stderr={proc.stderr!r}"
    return json.loads(text)


def _init_sample_ws(tmp: str, name: str = "ws") -> Path:
    ws = Path(tmp) / name
    proc = _run_practicum(
        "init",
        "--title",
        "玩具进销存管理系统",
        "--out",
        str(ws),
        "--with-sample",
        "--json",
    )
    assert proc.returncode == 0, proc.stderr + proc.stdout
    return ws


def _build_ws(ws: Path, *extra: str) -> tuple[subprocess.CompletedProcess[str], dict[str, Any]]:
    proc = _run_practicum("build", "--dir", str(ws), "--encoding", "both", "--json", *extra)
    return proc, _parse_json(proc)


def _check_ws(ws: Path, *extra: str) -> tuple[subprocess.CompletedProcess[str], dict[str, Any]]:
    proc = _run_practicum("check", "--dir", str(ws), "--json", *extra)
    return proc, _parse_json(proc)


def _write_dir_with_hashes(dir_path: Path, rel_files: dict[str, str], *, role: str = "deliverables", build_id: str = "b-prev") -> dict[str, str]:
    dir_path.mkdir(parents=True, exist_ok=True)
    hashes: dict[str, str] = {}
    for rel, content in rel_files.items():
        fp = dir_path / rel
        fp.parent.mkdir(parents=True, exist_ok=True)
        fp.write_text(content, encoding="utf-8")
        hashes[rel] = sha256_file(fp)
    write_managed_marker(
        dir_path,
        {"role": role, "build_id": build_id},
        files=sorted(hashes.keys()),
        managed_hashes=hashes,
    )
    return hashes


def _stage_sample_commit(ws: Path, paths: dict[str, str], manifest: dict[str, Any], build_id: str):
    """Build all non-deliverable stages and stage deliverables + payload for direct TX fault tests."""
    s_diag = build_diagrams(ws, paths, strict=False)
    assert s_diag["status"] == Status.PASS.value, s_diag
    s_ppt = build_ppt(ws, paths, ppt_cfg=manifest["ppt"])
    assert s_ppt["status"] == Status.PASS.value, s_ppt
    prior = {"diagrams": s_diag, "ppt": s_ppt}
    commit = stage_deliverables(
        ws,
        paths,
        build_id=build_id,
        prior_stages=prior,
        encoding_mode="both",
        oracle_cfg=manifest["oracle"],
        report_cfg=manifest["report"],
        ppt_cfg=manifest["ppt"],
    )
    assert commit.stage["status"] == Status.PASS.value, commit.stage
    overrides = mod_release._build_deliverables_path_overrides(commit)
    payload = build_manifest_payload(
        ws,
        paths,
        manifest["oracle"],
        build_id=build_id,
        encoding_mode="both",
        stages=[s_diag, s_ppt, commit.stage],
        frozen_hashes=commit.frozen_hashes,
        path_overrides=overrides,
    )
    return commit, payload


class TestRegressionT97ToT114(unittest.TestCase):
    # ------------------------------------------------------------------
    # T97: Orphan backup SQL with USER_NOTE preserved across --only tables
    # ------------------------------------------------------------------
    def test_t97_orphan_backup_user_note_preserved_across_tables_build(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = _init_sample_ws(tmp)
            proc, _ = _build_ws(ws)
            self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)

            orphan = ws / ".prev_build-orphan-t97"
            hashes = _write_dir_with_hashes(
                orphan,
                {"03-Oracle实施/UTF8/01_schema.sql": "CREATE TABLE T(id NUMBER);\n"},
                role="deliverables",
                build_id="build-orphan-t97",
            )
            self.assertTrue(hashes)
            sql_fp = orphan / "03-Oracle实施" / "UTF8" / "01_schema.sql"
            sql_fp.write_text(sql_fp.read_text(encoding="utf-8") + "-- USER_NOTE: keep this\n", encoding="utf-8")

            cl = cleanup_orphan_temp_dirs(ws)
            self.assertIn(".prev_build-orphan-t97", cl.preserved)
            self.assertTrue(sql_fp.is_file())

            proc2, data2 = _build_ws(ws, "--only", "tables")
            self.assertEqual(proc2.returncode, 0, proc2.stderr + proc2.stdout)
            self.assertEqual(data2["status"], Status.PASS.value)
            self.assertTrue(sql_fp.is_file())
            self.assertIn("USER_NOTE: keep this", sql_fp.read_text(encoding="utf-8"))

    # ------------------------------------------------------------------
    # T98: Orphan backup without managed_hashes is never auto-deleted
    # ------------------------------------------------------------------
    def test_t98_orphan_backup_missing_managed_hashes_not_deleted(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = _init_sample_ws(tmp)
            proc, _ = _build_ws(ws)
            self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)

            orphan = ws / ".prev_build-nohash-t98"
            orphan.mkdir()
            f = orphan / "01_schema.sql"
            f.write_text("SELECT 1 FROM dual;\n", encoding="utf-8")
            write_managed_marker(orphan, {"role": "deliverables"}, files=["01_schema.sql"])

            cl = cleanup_orphan_temp_dirs(ws)
            self.assertIn(".prev_build-nohash-t98", cl.preserved)
            self.assertNotIn(".prev_build-nohash-t98", cl.removed)
            self.assertTrue(f.is_file())

    # ------------------------------------------------------------------
    # T99: F01 crash after old deliverables renamed to backup -> UNDO
    # ------------------------------------------------------------------
    def test_t99_f01_crash_after_old_dir_renamed_recovers_on_restart(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = _init_sample_ws(tmp)
            proc1, _ = _build_ws(ws)
            self.assertEqual(proc1.returncode, 0, proc1.stderr + proc1.stdout)

            bm_path = ws / BUILD_MANIFEST_NAME
            old_manifest = json.loads(bm_path.read_text(encoding="utf-8"))
            old_bid = old_manifest["build_id"]
            old_sha = sha256_file(bm_path)
            deliv = ws / "交付成品"
            deliv_before = snapshot_directory_hashes(ws, deliv)

            bid = new_build_id("build")
            backup = ws / f".prev_{bid}"
            staging = make_staging_dir(ws, prefix=".staging_", build_id=bid, ws_root=ws, meta={"role": "deliverables", "build_id": bid})
            staging_hashes = _write_dir_with_hashes(staging, {"01-需求分析/new.txt": "new"}, role="deliverables", build_id=bid)

            # Simulate F01: deliverables renamed to backup, process died before staging renamed in.
            deliv.rename(backup)
            rec = create_transaction_record(
                build_id=bid,
                deliverables_dir="交付成品",
                staging_dir=staging,
                backup_dir=backup,
                manifest_path=bm_path,
                deliv_before_hashes=deliv_before,
                staging_hashes=staging_hashes,
                prev_manifest_sha256=old_sha,
                previous_build_id=old_bid,
                state=WalState.PREPARED,
                ws_root=ws,
            )
            write_transaction_log(ws, rec)

            proc2, data2 = _build_ws(ws, "--only", "tables")
            self.assertEqual(proc2.returncode, 0, proc2.stderr + proc2.stdout)
            self.assertEqual(data2["status"], Status.PASS.value)
            self.assertTrue(deliv.is_dir())
            self.assertFalse(backup.exists())
            self.assertFalse(staging.exists())
            self.assertFalse((ws / TRANSACTION_LOG_FILENAME).exists())
            self.assertEqual(snapshot_directory_hashes(ws, deliv), deliv_before)

    # ------------------------------------------------------------------
    # T100: F02 crash after swap before WAL SWAPPED -> UNDO
    # ------------------------------------------------------------------
    def test_t100_f02_crash_after_swap_before_swapped_state_recovers(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = _init_sample_ws(tmp)
            proc1, _ = _build_ws(ws)
            self.assertEqual(proc1.returncode, 0, proc1.stderr + proc1.stdout)

            bm_path = ws / BUILD_MANIFEST_NAME
            old_manifest = json.loads(bm_path.read_text(encoding="utf-8"))
            old_bid = old_manifest["build_id"]
            old_sha = sha256_file(bm_path)
            deliv = ws / "交付成品"
            deliv_before = snapshot_directory_hashes(ws, deliv)

            bid = new_build_id("build")
            backup = ws / f".prev_{bid}"
            staging = ws / f".staging_{bid}"
            new_hashes = _write_dir_with_hashes(staging, {"01-需求分析/new_only.txt": "new"}, role="deliverables", build_id=bid)

            # Simulate F02: both renames completed, WAL still PREPARED.
            deliv.rename(backup)
            staging.rename(deliv)
            rec = create_transaction_record(
                build_id=bid,
                deliverables_dir="交付成品",
                staging_dir=staging,
                backup_dir=backup,
                manifest_path=bm_path,
                deliv_before_hashes=deliv_before,
                staging_hashes=new_hashes,
                prev_manifest_sha256=old_sha,
                previous_build_id=old_bid,
                state=WalState.PREPARED,
                ws_root=ws,
            )
            write_transaction_log(ws, rec)

            proc2, data2 = _build_ws(ws, "--only", "tables")
            self.assertEqual(proc2.returncode, 0, proc2.stderr + proc2.stdout)
            self.assertEqual(data2["status"], Status.PASS.value)
            self.assertTrue(deliv.is_dir())
            self.assertFalse(backup.exists())
            self.assertFalse((deliv / "01-需求分析" / "new_only.txt").exists())
            self.assertFalse((ws / TRANSACTION_LOG_FILENAME).exists())
            self.assertEqual(snapshot_directory_hashes(ws, deliv), deliv_before)

    # ------------------------------------------------------------------
    # T101: F03 crash after manifest written before WAL MANIFEST_COMMITTED -> REDO
    # ------------------------------------------------------------------
    def test_t101_f03_crash_after_manifest_before_wal_commit_redoes_forward(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = _init_sample_ws(tmp)
            proc1, _ = _build_ws(ws)
            self.assertEqual(proc1.returncode, 0, proc1.stderr + proc1.stdout)

            bm_path = ws / BUILD_MANIFEST_NAME
            old_manifest = json.loads(bm_path.read_text(encoding="utf-8"))
            old_bid = old_manifest["build_id"]
            old_sha = sha256_file(bm_path)
            deliv = ws / "交付成品"
            deliv_before = snapshot_directory_hashes(ws, deliv)

            bid = new_build_id("build")
            backup = ws / f".prev_{bid}"
            staging = ws / f".staging_{bid}"
            pending = ws / f".pending_manifest_{bid}.json"
            new_hashes = _write_dir_with_hashes(staging, {"01-需求分析/v2.txt": "version2"}, role="deliverables", build_id=bid)

            new_manifest = dict(old_manifest)
            new_manifest["build_id"] = bid
            raw_new = json.dumps(new_manifest, ensure_ascii=False, indent=2) + "\n"
            pending.write_text(raw_new, encoding="utf-8")
            exp_sha = sha256_file(pending)

            # Simulate F03: swap + manifest written, WAL still SWAPPED.
            deliv.rename(backup)
            staging.rename(deliv)
            bm_path.write_text(raw_new, encoding="utf-8")
            rec = create_transaction_record(
                build_id=bid,
                deliverables_dir="交付成品",
                staging_dir=staging,
                backup_dir=backup,
                pending_manifest_path=pending,
                manifest_path=bm_path,
                deliv_before_hashes=deliv_before,
                staging_hashes=new_hashes,
                prev_manifest_sha256=old_sha,
                previous_build_id=old_bid,
                expected_manifest_sha256=exp_sha,
                state=WalState.SWAPPED,
                ws_root=ws,
            )
            write_transaction_log(ws, rec)

            rec_res = recover_incomplete_transactions(ws, deliverables_dir="交付成品", manifest_path=bm_path)
            self.assertTrue(rec_res.ok, rec_res.message)
            self.assertEqual(rec_res.action, "redo_committed")
            self.assertTrue((deliv / "01-需求分析" / "v2.txt").is_file())
            self.assertEqual(json.loads(bm_path.read_text(encoding="utf-8"))["build_id"], bid)
            self.assertFalse(backup.exists())
            self.assertFalse(pending.exists())
            self.assertFalse((ws / TRANSACTION_LOG_FILENAME).exists())

    # ------------------------------------------------------------------
    # T102: F05 OSError on WAL MANIFEST_COMMITTED never rolls back release
    # ------------------------------------------------------------------
    def test_t102_f05_wal_manifest_committed_oserror_does_not_rollback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = _init_sample_ws(tmp)
            proc1, _ = _build_ws(ws)
            self.assertEqual(proc1.returncode, 0, proc1.stderr + proc1.stdout)

            manifest, _ = load_practicum_manifest_strict(ws)
            paths = manifest["paths"]
            bid = new_build_id("build")
            commit, payload = _stage_sample_commit(ws, paths, manifest, bid)
            bm_path = ws / BUILD_MANIFEST_NAME
            real_transition = mod_release.transition_transaction_state

            def fail_on_committed(ws_root, record, new_state, **updates):
                if new_state is WalState.MANIFEST_COMMITTED:
                    raise OSError(errno.EIO, "simulated WAL write error")
                return real_transition(ws_root, record, new_state, **updates)

            with mock.patch.object(mod_release, "transition_transaction_state", side_effect=fail_on_committed):
                ok, msg = commit_deliverables_and_manifest(commit, payload, bm_path)

            self.assertTrue(ok, msg)
            self.assertEqual(commit.transaction_state, TransactionState.COMMITTED_WITH_BACKUP)
            self.assertEqual(json.loads(bm_path.read_text(encoding="utf-8"))["build_id"], bid)
            self.assertTrue((ws / "交付成品").is_dir())
            self.assertTrue((ws / TRANSACTION_LOG_FILENAME).is_file())
            self.assertIsNotNone(commit.prev_dir)
            self.assertTrue(commit.prev_dir.is_dir())

            # Next startup runs REDO and cleans backup + WAL cleanly.
            rec_res = recover_incomplete_transactions(ws, deliverables_dir="交付成品", manifest_path=bm_path)
            self.assertTrue(rec_res.ok, rec_res.message)
            self.assertEqual(json.loads(bm_path.read_text(encoding="utf-8"))["build_id"], bid)
            self.assertFalse(commit.prev_dir.exists())
            self.assertFalse((ws / TRANSACTION_LOG_FILENAME).exists())

    # ------------------------------------------------------------------
    # T103: Post-rollback verification guards clearing WAL
    # ------------------------------------------------------------------
    def test_t103_rollback_verifies_previous_build_id_before_clearing_wal(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = _init_sample_ws(tmp)
            proc1, _ = _build_ws(ws)
            self.assertEqual(proc1.returncode, 0, proc1.stderr + proc1.stdout)

            bm_path = ws / BUILD_MANIFEST_NAME
            prev_bid = json.loads(bm_path.read_text(encoding="utf-8"))["build_id"]
            manifest, _ = load_practicum_manifest_strict(ws)
            paths = manifest["paths"]

            # 1) Clean rollback: manifest write fails -> rollback verified -> WAL cleared.
            bid1 = new_build_id("build")
            commit1, payload1 = _stage_sample_commit(ws, paths, manifest, bid1)
            real_save = mod_release.save_manifest_atomic

            def save_side_effect(path, data, **kwargs):
                if Path(path).resolve() == bm_path.resolve():
                    raise OSError(errno.ENOSPC, "disk full")
                return real_save(path, data, **kwargs)

            with mock.patch.object(mod_release, "save_manifest_atomic", side_effect=save_side_effect):
                ok1, msg1 = commit_deliverables_and_manifest(commit1, payload1, bm_path)

            self.assertFalse(ok1)
            self.assertEqual(commit1.transaction_state, TransactionState.ABORTED, msg1)
            self.assertEqual(json.loads(bm_path.read_text(encoding="utf-8"))["build_id"], prev_bid)
            self.assertFalse((ws / TRANSACTION_LOG_FILENAME).exists())

            # 2) Inconsistent rollback state -> ROLLBACK_FAILED and WAL preserved.
            bid2 = new_build_id("build")
            commit2, payload2 = _stage_sample_commit(ws, paths, manifest, bid2)
            real_save2 = mod_release.save_manifest_atomic

            def corrupt_manifest_on_fail(path, data, **kwargs):
                if Path(path).resolve() == bm_path.resolve():
                    bm_path.write_text(json.dumps({"build_id": "wrong-bid"}), encoding="utf-8")
                    raise OSError(errno.EIO, "boom")
                return real_save2(path, data, **kwargs)

            with mock.patch.object(mod_release, "save_manifest_atomic", side_effect=corrupt_manifest_on_fail):
                ok2, msg2 = commit_deliverables_and_manifest(commit2, payload2, bm_path)

            self.assertFalse(ok2)
            self.assertEqual(commit2.transaction_state, TransactionState.ROLLBACK_FAILED, msg2)
            self.assertIn("rollback verification failed", msg2)
            self.assertTrue((ws / TRANSACTION_LOG_FILENAME).is_file())

    # ------------------------------------------------------------------
    # T104: Crash during recovery -> second restart still recovers
    # ------------------------------------------------------------------
    def test_t104_crash_during_recovery_recovers_on_second_restart(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = _init_sample_ws(tmp)
            proc1, _ = _build_ws(ws)
            self.assertEqual(proc1.returncode, 0, proc1.stderr + proc1.stdout)

            bm_path = ws / BUILD_MANIFEST_NAME
            old_bid = json.loads(bm_path.read_text(encoding="utf-8"))["build_id"]
            old_sha = sha256_file(bm_path)
            deliv = ws / "交付成品"
            deliv_before = snapshot_directory_hashes(ws, deliv)

            bid = new_build_id("build")
            backup = ws / f".prev_{bid}"
            staging = ws / f".staging_{bid}"
            new_hashes = _write_dir_with_hashes(staging, {"01-需求分析/temp.txt": "tmp"}, role="deliverables", build_id=bid)
            deliv.rename(backup)
            staging.rename(deliv)
            rec = create_transaction_record(
                build_id=bid,
                deliverables_dir="交付成品",
                staging_dir=staging,
                backup_dir=backup,
                manifest_path=bm_path,
                deliv_before_hashes=deliv_before,
                staging_hashes=new_hashes,
                prev_manifest_sha256=old_sha,
                previous_build_id=old_bid,
                state=WalState.SWAPPED,
                ws_root=ws,
            )
            write_transaction_log(ws, rec)

            # Simulate recovery crash after backup was restored to deliv (WAL still on disk).
            shutil.move(str(deliv), str(staging))
            backup.rename(deliv)
            res2 = recover_incomplete_transactions(ws, deliverables_dir="交付成品", manifest_path=bm_path)
            self.assertTrue(res2.ok, res2.message)
            self.assertTrue(deliv.is_dir())
            self.assertFalse(staging.exists())
            self.assertFalse((ws / TRANSACTION_LOG_FILENAME).exists())
            self.assertEqual(snapshot_directory_hashes(ws, deliv), deliv_before)

    # ------------------------------------------------------------------
    # T105: Repeated recovery calls are idempotent
    # ------------------------------------------------------------------
    def test_t105_consecutive_recoveries_are_idempotent(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = _init_sample_ws(tmp)
            proc1, _ = _build_ws(ws)
            self.assertEqual(proc1.returncode, 0, proc1.stderr + proc1.stdout)

            bm_path = ws / BUILD_MANIFEST_NAME
            old_bid = json.loads(bm_path.read_text(encoding="utf-8"))["build_id"]
            old_sha = sha256_file(bm_path)
            deliv = ws / "交付成品"
            deliv_before = snapshot_directory_hashes(ws, deliv)

            bid = new_build_id("build")
            backup = ws / f".prev_{bid}"
            staging = ws / f".staging_{bid}"
            new_hashes = _write_dir_with_hashes(staging, {"01-需求分析/new.txt": "n"}, role="deliverables", build_id=bid)
            deliv.rename(backup)
            rec = create_transaction_record(
                build_id=bid,
                deliverables_dir="交付成品",
                staging_dir=staging,
                backup_dir=backup,
                manifest_path=bm_path,
                deliv_before_hashes=deliv_before,
                staging_hashes=new_hashes,
                prev_manifest_sha256=old_sha,
                previous_build_id=old_bid,
                state=WalState.PREPARED,
                ws_root=ws,
            )
            write_transaction_log(ws, rec)

            r1 = recover_incomplete_transactions(ws, deliverables_dir="交付成品", manifest_path=bm_path)
            r2 = recover_incomplete_transactions(ws, deliverables_dir="交付成品", manifest_path=bm_path)
            self.assertTrue(r1.ok, r1.message)
            self.assertTrue(r1.recovered)
            self.assertTrue(r2.ok, r2.message)
            self.assertFalse(r2.recovered)
            self.assertEqual(r2.action, "none")

    # ------------------------------------------------------------------
    # T106: F04 crash after first EDX replaced -> retry passes
    # ------------------------------------------------------------------
    def test_t106_f04_crash_after_first_edx_replaced_retry_passes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = _init_sample_ws(tmp)
            manifest, _ = load_practicum_manifest_strict(ws)
            paths = manifest["paths"]
            res0 = build_diagrams(ws, paths, strict=False)
            self.assertEqual(res0["status"], Status.PASS.value, res0)

            real_replace = mod_diagrams.os.replace
            replace_count = {"n": 0}

            class SimulatedCrash(BaseException):
                pass

            def crash_after_first_edx(src, dst):
                real_replace(src, dst)
                if str(dst).lower().endswith(".edx"):
                    replace_count["n"] += 1
                    if replace_count["n"] == 1:
                        raise SimulatedCrash("F04")

            with mock.patch.object(mod_diagrams.os, "replace", side_effect=crash_after_first_edx):
                with self.assertRaises(SimulatedCrash):
                    build_diagrams(ws, paths, strict=False)

            sm_res = load_stage_manifest_strict(ws / STAGE_MANIFEST_FILENAME)
            self.assertEqual(sm_res.status, Status.PASS)
            self.assertIn("diagrams", (sm_res.data or {}).get("pending_stages") or {})

            # Retry passes cleanly and clears pending_stages["diagrams"].
            res_retry = build_diagrams(ws, paths, strict=False)
            self.assertEqual(res_retry["status"], Status.PASS.value, res_retry)
            sm_after = load_stage_manifest_strict(ws / STAGE_MANIFEST_FILENAME)
            self.assertNotIn("diagrams", (sm_after.data or {}).get("pending_stages") or {})

    # ------------------------------------------------------------------
    # T107 & T108: F08 ENOSPC during SVG replace -> clean FAIL; retry PASS
    # ------------------------------------------------------------------
    def test_t107_t108_f08_svg_enospc_clean_fail_and_retry_pass(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = _init_sample_ws(tmp)
            manifest, _ = load_practicum_manifest_strict(ws)
            paths = manifest["paths"]

            real_replace = mod_diagrams.os.replace

            def fail_on_svg(src, dst):
                if str(dst).lower().endswith(".svg"):
                    raise OSError(errno.ENOSPC, "No space left on device")
                return real_replace(src, dst)

            with mock.patch.object(mod_diagrams.os, "replace", side_effect=fail_on_svg):
                res_fail = build_diagrams(ws, paths, strict=False)

            self.assertEqual(res_fail["status"], Status.FAIL.value)
            self.assertEqual((res_fail.get("details") or {}).get("reason"), "DIAGRAM_COMMIT_IO_ERROR")
            self.assertEqual((res_fail.get("details") or {}).get("errno"), errno.ENOSPC)

            # T108: immediate retry succeeds cleanly.
            res_ok = build_diagrams(ws, paths, strict=False)
            self.assertEqual(res_ok["status"], Status.PASS.value, res_ok)
            for rel, frozen_sha in (res_ok["details"]["produced_hashes"]).items():
                self.assertEqual(sha256_file(ws / rel), frozen_sha)

    # ------------------------------------------------------------------
    # T109: F07 crash after PPT os.replace before promotion -> retry PASS
    # ------------------------------------------------------------------
    def test_t109_f07_crash_after_ppt_replace_before_promote_retry_passes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = _init_sample_ws(tmp)
            manifest, _ = load_practicum_manifest_strict(ws)
            paths = manifest["paths"]
            res0 = build_ppt(ws, paths, ppt_cfg=manifest["ppt"])
            self.assertEqual(res0["status"], Status.PASS.value, res0)

            class SimulatedCrash(BaseException):
                pass

            with mock.patch.object(mod_docs, "promote_pending_stage_artifacts", side_effect=SimulatedCrash("F07")):
                with self.assertRaises(SimulatedCrash):
                    build_ppt(ws, paths, ppt_cfg=manifest["ppt"])

            sm_res = load_stage_manifest_strict(ws / STAGE_MANIFEST_FILENAME)
            self.assertIn("ppt", (sm_res.data or {}).get("pending_stages") or {})

            res_retry = build_ppt(ws, paths, ppt_cfg=manifest["ppt"])
            self.assertEqual(res_retry["status"], Status.PASS.value, res_retry)
            sm_after = load_stage_manifest_strict(ws / STAGE_MANIFEST_FILENAME)
            self.assertNotIn("ppt", (sm_after.data or {}).get("pending_stages") or {})

    # ------------------------------------------------------------------
    # T110: OSError writing pending stage manifest preserves old valid PPT
    # ------------------------------------------------------------------
    def test_t110_pending_stage_manifest_disk_error_preserves_valid_ppt(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = _init_sample_ws(tmp)
            manifest, _ = load_practicum_manifest_strict(ws)
            paths = manifest["paths"]
            res0 = build_ppt(ws, paths, ppt_cfg=manifest["ppt"])
            self.assertEqual(res0["status"], Status.PASS.value, res0)

            ppt_path = ws / paths["ppt_out_file"]
            orig_bytes = ppt_path.read_bytes()

            with mock.patch.object(mod_docs, "record_pending_stage_artifacts", side_effect=OSError(errno.ENOSPC, "disk full")):
                res_fail = build_ppt(ws, paths, ppt_cfg=manifest["ppt"])

            self.assertEqual(res_fail["status"], Status.FAIL.value)
            self.assertEqual((res_fail.get("details") or {}).get("reason"), "PENDING_STAGE_MANIFEST_FAILED")
            self.assertEqual(ppt_path.read_bytes(), orig_bytes)

    # ------------------------------------------------------------------
    # T111: Windows Office PermissionError preserves old valid PPT
    # ------------------------------------------------------------------
    def test_t111_ppt_office_lock_permission_error_preserves_valid_ppt(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = _init_sample_ws(tmp)
            manifest, _ = load_practicum_manifest_strict(ws)
            paths = manifest["paths"]
            res0 = build_ppt(ws, paths, ppt_cfg=manifest["ppt"])
            self.assertEqual(res0["status"], Status.PASS.value, res0)

            ppt_path = ws / paths["ppt_out_file"]
            orig_bytes = ppt_path.read_bytes()
            real_replace = os.replace

            def lock_on_pptx(src, dst):
                if str(dst).lower().endswith(".pptx"):
                    raise PermissionError(errno.EACCES, "Sharing violation")
                return real_replace(src, dst)

            with mock.patch.object(mod_docs.os, "replace", side_effect=lock_on_pptx):
                res_fail = build_ppt(ws, paths, ppt_cfg=manifest["ppt"])

            self.assertEqual(res_fail["status"], Status.FAIL.value)
            self.assertEqual((res_fail.get("details") or {}).get("reason"), "PPT_COMMIT_IO_ERROR")
            self.assertIn("locked", res_fail["summary"].lower())
            self.assertEqual(ppt_path.read_bytes(), orig_bytes)

    # ------------------------------------------------------------------
    # T112: Incomplete WAL fails check --profile release --strict
    # ------------------------------------------------------------------
    def test_t112_incomplete_wal_blocks_strict_release_check(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = _init_sample_ws(tmp)
            proc1, _ = _build_ws(ws)
            self.assertEqual(proc1.returncode, 0, proc1.stderr + proc1.stdout)

            rec = create_transaction_record(
                build_id=new_build_id("build"),
                deliverables_dir="交付成品",
                manifest_path=ws / BUILD_MANIFEST_NAME,
                state=WalState.PREPARED,
                ws_root=ws,
            )
            write_transaction_log(ws, rec)

            proc_chk, chk = _check_ws(ws, "--profile", "release", "--strict")
            self.assertNotEqual(proc_chk.returncode, 0)
            integ = next(s for s in chk["stages"] if s["stage"] == "artifact_integrity")
            self.assertEqual(integ["status"], Status.FAIL.value)
            self.assertEqual((integ.get("details") or {}).get("code"), "INCOMPLETE-TRANSACTION-WAL")

    # ------------------------------------------------------------------
    # T113: AST scan zero duplicate top-level def/class & module size caps
    # ------------------------------------------------------------------
    def test_t113_no_duplicate_toplevel_defs_and_slim_facade(self) -> None:
        dups: list[str] = []
        for root_name in ("scripts", "tests"):
            root = SKILL_ROOT / root_name
            for py_file in sorted(root.rglob("*.py")):
                tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
                seen: dict[str, int] = {}
                for node in tree.body:
                    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                        if node.name in seen:
                            rel = py_file.relative_to(SKILL_ROOT).as_posix()
                            dups.append(f"{rel}:{node.name} (L{seen[node.name]}, L{node.lineno})")
                        seen[node.name] = node.lineno
        self.assertEqual(dups, [], f"Duplicate top-level definitions found: {dups}")

        builders_lines = (SCRIPTS_DIR / "core" / "builders.py").read_text(encoding="utf-8").splitlines()
        practicum_lines = (SCRIPTS_DIR / "practicum.py").read_text(encoding="utf-8").splitlines()
        self.assertLessEqual(len(builders_lines), 500, f"builders.py too large: {len(builders_lines)} lines")
        self.assertLessEqual(len(practicum_lines), 600, f"practicum.py too large: {len(practicum_lines)} lines")

    # ------------------------------------------------------------------
    # T114: Real subprocess os._exit(99) at commit boundaries -> real recovery
    # ------------------------------------------------------------------
    def test_t114_real_subprocess_hard_exit_at_commit_boundaries_recovers(self) -> None:
        # 1) Hard exit immediately after directory swap (Path.rename)
        with tempfile.TemporaryDirectory() as tmp:
            ws = _init_sample_ws(tmp, "ws_rename")
            proc1, _ = _build_ws(ws)
            self.assertEqual(proc1.returncode, 0, proc1.stderr + proc1.stdout)
            orig_deliv = snapshot_directory_hashes(ws, ws / "交付成品")
            orig_bid = json.loads((ws / BUILD_MANIFEST_NAME).read_text(encoding="utf-8"))["build_id"]

            driver_rename = (
                "import os, sys\n"
                "from pathlib import Path\n"
                f"sys.path.insert(0, {str(SCRIPTS_DIR)!r})\n"
                "from core.builders import build_diagrams, build_manifest_payload, build_ppt, commit_deliverables_and_manifest, load_practicum_manifest_strict, stage_deliverables, BUILD_MANIFEST_NAME\n"
                "from core import release_tx\n"
                "from core.workspace import new_build_id\n"
                f"ws = Path({str(ws)!r})\n"
                "manifest, _ = load_practicum_manifest_strict(ws)\n"
                "paths = manifest['paths']\n"
                "s_d = build_diagrams(ws, paths, strict=False)\n"
                "s_p = build_ppt(ws, paths, ppt_cfg=manifest['ppt'])\n"
                "bid = new_build_id('build')\n"
                "c = stage_deliverables(ws, paths, build_id=bid, prior_stages={'diagrams': s_d, 'ppt': s_p}, encoding_mode='both', oracle_cfg=manifest['oracle'], report_cfg=manifest['report'], ppt_cfg=manifest['ppt'])\n"
                "ov = release_tx._build_deliverables_path_overrides(c)\n"
                "payload = build_manifest_payload(ws, paths, manifest['oracle'], build_id=bid, encoding_mode='both', stages=[s_d, s_p, c.stage], frozen_hashes=c.frozen_hashes, path_overrides=ov)\n"
                "real_rename = Path.rename\n"
                "def crash_rename(self, target):\n"
                "    res = real_rename(self, target)\n"
                "    if Path(target).name == '交付成品':\n"
                "        os._exit(99)\n"
                "    return res\n"
                "Path.rename = crash_rename\n"
                "commit_deliverables_and_manifest(c, payload, ws / BUILD_MANIFEST_NAME)\n"
            )
            crash_proc = subprocess.run(
                [sys.executable, "-B", "-c", driver_rename],
                capture_output=True, text=True, encoding="utf-8", env=utf8_env(),
            )
            self.assertEqual(crash_proc.returncode, 99, crash_proc.stderr + crash_proc.stdout)
            self.assertTrue((ws / TRANSACTION_LOG_FILENAME).is_file())

            rec_proc, rec_data = _build_ws(ws)
            self.assertEqual(rec_proc.returncode, 0, rec_proc.stderr + rec_proc.stdout)
            self.assertEqual(rec_data["status"], Status.PASS.value)
            self.assertFalse((ws / TRANSACTION_LOG_FILENAME).exists())
            self.assertNotEqual(json.loads((ws / BUILD_MANIFEST_NAME).read_text(encoding="utf-8"))["build_id"], orig_bid)
            self.assertTrue(orig_deliv)

        # 2) Hard exit immediately after save_manifest_atomic writes build_manifest.json
        with tempfile.TemporaryDirectory() as tmp:
            ws = _init_sample_ws(tmp, "ws_manifest")
            proc1, _ = _build_ws(ws)
            self.assertEqual(proc1.returncode, 0, proc1.stderr + proc1.stdout)

            driver_manifest = (
                "import os, sys\n"
                "from pathlib import Path\n"
                f"sys.path.insert(0, {str(SCRIPTS_DIR)!r})\n"
                "from core.builders import build_diagrams, build_manifest_payload, build_ppt, commit_deliverables_and_manifest, load_practicum_manifest_strict, stage_deliverables, BUILD_MANIFEST_NAME\n"
                "from core import release_tx\n"
                "from core.workspace import new_build_id\n"
                f"ws = Path({str(ws)!r})\n"
                "bm_path = ws / BUILD_MANIFEST_NAME\n"
                "manifest, _ = load_practicum_manifest_strict(ws)\n"
                "paths = manifest['paths']\n"
                "s_d = build_diagrams(ws, paths, strict=False)\n"
                "s_p = build_ppt(ws, paths, ppt_cfg=manifest['ppt'])\n"
                "bid = new_build_id('build')\n"
                "c = stage_deliverables(ws, paths, build_id=bid, prior_stages={'diagrams': s_d, 'ppt': s_p}, encoding_mode='both', oracle_cfg=manifest['oracle'], report_cfg=manifest['report'], ppt_cfg=manifest['ppt'])\n"
                "ov = release_tx._build_deliverables_path_overrides(c)\n"
                "payload = build_manifest_payload(ws, paths, manifest['oracle'], build_id=bid, encoding_mode='both', stages=[s_d, s_p, c.stage], frozen_hashes=c.frozen_hashes, path_overrides=ov)\n"
                "real_save = release_tx.save_manifest_atomic\n"
                "def crash_save(path, data, **kw):\n"
                "    res = real_save(path, data, **kw)\n"
                "    if Path(path).resolve() == bm_path.resolve():\n"
                "        os._exit(99)\n"
                "    return res\n"
                "release_tx.save_manifest_atomic = crash_save\n"
                "commit_deliverables_and_manifest(c, payload, bm_path)\n"
            )
            crash_proc = subprocess.run(
                [sys.executable, "-B", "-c", driver_manifest],
                capture_output=True, text=True, encoding="utf-8", env=utf8_env(),
            )
            self.assertEqual(crash_proc.returncode, 99, crash_proc.stderr + crash_proc.stdout)
            self.assertTrue((ws / TRANSACTION_LOG_FILENAME).is_file())

            rec_proc, rec_data = _build_ws(ws)
            self.assertEqual(rec_proc.returncode, 0, rec_proc.stderr + rec_proc.stdout)
            self.assertEqual(rec_data["status"], Status.PASS.value)
            self.assertFalse((ws / TRANSACTION_LOG_FILENAME).exists())

        # 3) Hard exit immediately after first os.replace in build_diagrams
        with tempfile.TemporaryDirectory() as tmp:
            ws = _init_sample_ws(tmp, "ws_replace")
            manifest, _ = load_practicum_manifest_strict(ws)
            res0 = build_diagrams(ws, manifest["paths"], strict=False)
            self.assertEqual(res0["status"], Status.PASS.value, res0)

            driver_replace = (
                "import os, sys\n"
                "from pathlib import Path\n"
                f"sys.path.insert(0, {str(SCRIPTS_DIR)!r})\n"
                "from core import build_diagrams as mod_d\n"
                "from core.builders import load_practicum_manifest_strict\n"
                f"ws = Path({str(ws)!r})\n"
                "manifest, _ = load_practicum_manifest_strict(ws)\n"
                "real_replace = os.replace\n"
                "def crash_replace(src, dst):\n"
                "    real_replace(src, dst)\n"
                "    if str(dst).lower().endswith('.edx'):\n"
                "        os._exit(99)\n"
                "mod_d.os.replace = crash_replace\n"
                "mod_d.build_diagrams(ws, manifest['paths'], strict=False)\n"
            )
            crash_proc = subprocess.run(
                [sys.executable, "-B", "-c", driver_replace],
                capture_output=True, text=True, encoding="utf-8", env=utf8_env(),
            )
            self.assertEqual(crash_proc.returncode, 99, crash_proc.stderr + crash_proc.stdout)
            sm_mid = load_stage_manifest_strict(ws / STAGE_MANIFEST_FILENAME)
            self.assertIn("diagrams", (sm_mid.data or {}).get("pending_stages") or {})

            rec_proc, rec_data = _build_ws(ws)
            self.assertEqual(rec_proc.returncode, 0, rec_proc.stderr + rec_proc.stdout)
            self.assertEqual(rec_data["status"], Status.PASS.value)
            sm_end = load_stage_manifest_strict(ws / STAGE_MANIFEST_FILENAME)
            self.assertNotIn("diagrams", (sm_end.data or {}).get("pending_stages") or {})


if __name__ == "__main__":
    unittest.main()
