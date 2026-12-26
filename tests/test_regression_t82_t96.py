#!/usr/bin/env python3
"""Regression tests T82-T96: v1.0.0 final hardening & invariants.

Covers:
  T82: Output modified during staging (ppt/defense.pptx) -> CONFLICT/OUTPUT_CHANGED_DURING_BUILD
  T83: Output modified during swap/manifest commit window -> rollback + user edit preserved
  T84: Direct copy three-hash equality H(stage) == H(staging) == H(delivered) == manifest
  T85: PPT audit failure (high > 0) preserves previous valid ppt/defense.pptx & no candidate left
  T86: Fix deck.json after T85 failure -> retry build --only ppt succeeds
  T87: build_diagrams atomic commit: TFD ok + DFD fail -> zero writes to diagrams/
  T88: build_diagrams atomic abort preserves previously committed diagrams/ byte-for-byte
  T89: Fix broken DFD spec after T87/T88 -> retry build --only diagrams succeeds
  T90: Crash recovery from WalState.PREPARED cleans staging + pending manifest + WAL
  T91: Crash recovery from WalState.SWAPPED auto-rolls back to previous deliverables
  T92: Crash recovery from WalState.MANIFEST_COMMITTED finalizes backup & WAL cleanup
  T93: Crash recovery halts on user modification inside crash window or corrupt WAL
  T94: anonymous + release blocks identity leaks in PPT & Typst (exempting sample IDs)
  T95: identified + release blocks blank identity fields in PPT & Typst & submission
  T96: Conservative orphan temp dir cleanup & WAL/temp exclusion from src_hashes/integrity
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
PRACTICUM = SCRIPTS_DIR / "practicum.py"

if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from core import (  # noqa: E402
    Status,
    TRANSACTION_LOG_FILENAME,
    TransactionState,
    WalState,
    cleanup_orphan_temp_dirs,
    create_transaction_record,
    load_manifest_strict,
    recover_incomplete_transactions,
    sha256_file,
    snapshot_directory_hashes,
    write_managed_marker,
    write_transaction_log,
)
from core.builders import (  # noqa: E402
    BUILD_MANIFEST_NAME,
    MANIFEST_NAME,
    build_diagrams,
    build_manifest_payload,
    build_ppt,
    collect_src_hashes,
    commit_deliverables_and_manifest,
    finalize_deliverables_commit,
    load_practicum_manifest_strict,
    stage_deliverables,
)
from core.checks import (  # noqa: E402
    check_artifact_integrity_stage,
    check_ppt,
    check_release_completeness,
)
from core.io_utils import utf8_env, write_text_utf8  # noqa: E402
from core.manifest import stage_manifest_path  # noqa: E402
from core.workspace import make_staging_dir, new_build_id  # noqa: E402

PPT_BUILD_SCRIPT = SCRIPTS_DIR / "ppt" / "build_pptx.py"
PPT_AUDIT_SCRIPT = SCRIPTS_DIR / "ppt" / "audit_pptx_quality.py"


def _run_cli(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-B", str(PRACTICUM), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=utf8_env(),
    )


def _init_sample_ws(tmp: str, title: str = "T82T96Test") -> Path:
    ws = Path(tmp) / "ws"
    res = _run_cli("init", "--title", title, "--out", str(ws), "--with-sample", "--json")
    if res.returncode != 0:
        raise AssertionError(f"init failed: {res.stderr}\n{res.stdout}")
    return ws


def _build_ws(ws: Path, *extra: str) -> tuple[subprocess.CompletedProcess[str], dict]:
    res = _run_cli("build", "--dir", str(ws), "--json", *extra)
    data = json.loads(res.stdout) if res.stdout.strip().startswith("{") else {}
    return res, data


class TestRegressionT82ToT96(unittest.TestCase):
    # ------------------------------------------------------------------
    # T82: Output changed during staging (P0-03)
    # ------------------------------------------------------------------
    def test_t82_output_changed_during_staging_aborts_and_preserves_user_edit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = _init_sample_ws(tmp)
            res1, d1 = _build_ws(ws)
            self.assertEqual(res1.returncode, 0, msg=res1.stdout + res1.stderr)
            self.assertTrue(d1.get("ok"))

            manifest, _ = load_practicum_manifest_strict(ws)
            paths = manifest["paths"]
            deliv_dir = ws / paths["deliverables_dir"]
            prev_deliv_snap = snapshot_directory_hashes(ws, deliv_dir)
            prev_bm_bytes = (ws / BUILD_MANIFEST_NAME).read_bytes()

            ppt_out = ws / paths["ppt_out_file"]
            ppt_stage = build_ppt(ws, paths, ppt_cfg=manifest["ppt"])
            self.assertEqual(ppt_stage["status"], Status.PASS.value)
            frozen_ppt_sha = ppt_stage["details"]["produced_hashes"]["ppt/defense.pptx"]
            self.assertEqual(sha256_file(ppt_out), frozen_ppt_sha)

            # User edits ppt/defense.pptx right before staging copies it.
            user_bytes = b"USER_HAND_EDITED_PPT_T82_" + os.urandom(32)
            ppt_out.write_bytes(user_bytes)
            user_sha = sha256_file(ppt_out)

            commit = stage_deliverables(
                ws,
                paths,
                build_id=new_build_id("build"),
                prior_stages={"ppt": ppt_stage},
                oracle_cfg=manifest["oracle"],
                report_cfg=manifest["report"],
                ppt_cfg=manifest["ppt"],
            )
            self.assertEqual(commit.stage["status"], Status.CONFLICT.value)
            self.assertEqual((commit.stage.get("details") or {}).get("reason"), "OUTPUT_CHANGED_DURING_BUILD")
            # User edit & previous deliverables & previous manifest must be untouched.
            self.assertEqual(sha256_file(ppt_out), user_sha)
            self.assertEqual(snapshot_directory_hashes(ws, deliv_dir), prev_deliv_snap)
            self.assertEqual((ws / BUILD_MANIFEST_NAME).read_bytes(), prev_bm_bytes)

    # ------------------------------------------------------------------
    # T83: Output changed during swap/manifest commit window (P0-03)
    # ------------------------------------------------------------------
    def test_t83_output_changed_during_commit_window_rolls_back(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = _init_sample_ws(tmp)
            res1, _ = _build_ws(ws)
            self.assertEqual(res1.returncode, 0, msg=res1.stdout + res1.stderr)

            manifest, _ = load_practicum_manifest_strict(ws)
            paths = manifest["paths"]
            deliv_dir = ws / paths["deliverables_dir"]
            prev_deliv_snap = snapshot_directory_hashes(ws, deliv_dir)
            prev_bm_bytes = (ws / BUILD_MANIFEST_NAME).read_bytes()

            ppt_out = ws / paths["ppt_out_file"]
            ppt_stage = build_ppt(ws, paths, ppt_cfg=manifest["ppt"])
            self.assertEqual(ppt_stage["status"], Status.PASS.value)

            commit = stage_deliverables(
                ws,
                paths,
                build_id=new_build_id("build"),
                prior_stages={"ppt": ppt_stage},
                oracle_cfg=manifest["oracle"],
                report_cfg=manifest["report"],
                ppt_cfg=manifest["ppt"],
            )
            self.assertEqual(commit.stage["status"], Status.PASS.value)

            user_bytes = b"USER_HAND_EDITED_PPT_T83_" + os.urandom(32)
            orig_perform_swap = commit.perform_swap

            def _tamper_after_swap() -> None:
                orig_perform_swap()
                ppt_out.write_bytes(user_bytes)

            with mock.patch.object(commit, "perform_swap", side_effect=_tamper_after_swap):
                st, written, tx_state = finalize_deliverables_commit(
                    commit,
                    ws,
                    paths,
                    manifest["oracle"],
                    build_id=commit.build_id,
                    encoding_mode="both",
                    only="all",
                    prior_stages_list=[ppt_stage],
                )

            self.assertEqual(st["status"], Status.CONFLICT.value)
            self.assertFalse(written)
            self.assertEqual(tx_state, TransactionState.ABORTED.value)
            self.assertEqual((st.get("details") or {}).get("reason"), "OUTPUT_CHANGED_DURING_BUILD")
            # User file preserved, old deliverables restored, WAL cleared, manifest untouched.
            self.assertEqual(ppt_out.read_bytes(), user_bytes)
            self.assertEqual(snapshot_directory_hashes(ws, deliv_dir), prev_deliv_snap)
            self.assertEqual((ws / BUILD_MANIFEST_NAME).read_bytes(), prev_bm_bytes)
            self.assertFalse((ws / TRANSACTION_LOG_FILENAME).exists())

    # ------------------------------------------------------------------
    # T84: Direct copy three-hash equality H(stage) == H(staging) == H(delivered)
    # ------------------------------------------------------------------
    def test_t84_three_hash_equality_stage_staging_delivered_manifest(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = _init_sample_ws(tmp)
            manifest, _ = load_practicum_manifest_strict(ws)
            paths = manifest["paths"]
            deliv_dir = ws / paths["deliverables_dir"]

            diag_st = build_diagrams(ws, paths, strict=False)
            ppt_st = build_ppt(ws, paths, ppt_cfg=manifest["ppt"])
            self.assertEqual(diag_st["status"], Status.PASS.value)
            self.assertEqual(ppt_st["status"], Status.PASS.value)

            h_stage_ppt = ppt_st["details"]["produced_hashes"]["ppt/defense.pptx"]
            h_stage_er = diag_st["details"]["produced_hashes"]["diagrams/er/er_global.edx"]

            bid = new_build_id("build")
            commit = stage_deliverables(
                ws,
                paths,
                build_id=bid,
                prior_stages={"diagrams": diag_st, "ppt": ppt_st},
                oracle_cfg=manifest["oracle"],
                report_cfg=manifest["report"],
                ppt_cfg=manifest["ppt"],
            )
            self.assertEqual(commit.stage["status"], Status.PASS.value)
            self.assertEqual(commit.staging_hashes["04-论文与汇报/答辩PPT.pptx"], h_stage_ppt)
            self.assertEqual(commit.staging_hashes["02-概念设计/全局E-R图.edx"], h_stage_er)

            st, written, tx_state = finalize_deliverables_commit(
                commit,
                ws,
                paths,
                manifest["oracle"],
                build_id=bid,
                encoding_mode="both",
                only="all",
                prior_stages_list=[diag_st, ppt_st],
            )
            self.assertEqual(st["status"], Status.PASS.value)
            self.assertTrue(written)
            self.assertEqual(tx_state, TransactionState.COMMITTED.value)

            h_deliv_ppt = sha256_file(deliv_dir / "04-论文与汇报" / "答辩PPT.pptx")
            h_deliv_er = sha256_file(deliv_dir / "02-概念设计" / "全局E-R图.edx")
            self.assertEqual(h_stage_ppt, h_deliv_ppt)
            self.assertEqual(h_stage_er, h_deliv_er)

            bm_res = load_manifest_strict(ws / BUILD_MANIFEST_NAME)
            self.assertEqual(bm_res.status, Status.PASS)
            by_path = {e["path"]: e for e in bm_res.data["artifacts"]}
            self.assertEqual(by_path["ppt/defense.pptx"]["sha256"], h_stage_ppt)
            self.assertEqual(by_path[f"{paths['deliverables_dir']}/04-论文与汇报/答辩PPT.pptx"]["sha256"], h_stage_ppt)
            self.assertEqual(by_path["diagrams/er/er_global.edx"]["sha256"], h_stage_er)
            self.assertEqual(by_path[f"{paths['deliverables_dir']}/02-概念设计/全局E-R图.edx"]["sha256"], h_stage_er)

    # ------------------------------------------------------------------
    # T85 & T86: PPT atomic candidate commit failure preserves previous & retry passes
    # ------------------------------------------------------------------
    def test_t85_t86_ppt_audit_failure_preserves_old_and_retry_passes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = _init_sample_ws(tmp)
            res1, _ = _build_ws(ws, "--only", "ppt")
            self.assertEqual(res1.returncode, 0, msg=res1.stdout + res1.stderr)
            ppt_out = ws / "ppt" / "defense.pptx"
            orig_sha = sha256_file(ppt_out)

            deck_path = ws / "ppt" / "deck.json"
            orig_deck_text = deck_path.read_text(encoding="utf-8")
            broken_deck = json.loads(orig_deck_text)
            broken_deck["slides"][0]["subtitle"] = "Internal leak scripts/practicum.py TODO: fix"
            deck_path.write_text(json.dumps(broken_deck, ensure_ascii=False, indent=2), encoding="utf-8")

            # T85: build --only ppt fails audit, old ppt/defense.pptx preserved byte-for-byte.
            res2, d2 = _build_ws(ws, "--only", "ppt")
            self.assertNotEqual(res2.returncode, 0)
            self.assertFalse(d2.get("ok"))
            self.assertEqual(sha256_file(ppt_out), orig_sha)
            candidates = list((ws / "ppt").glob("*.candidate.*"))
            self.assertEqual(candidates, [])

            # T86: fix deck.json -> retry succeeds cleanly.
            deck_path.write_text(orig_deck_text, encoding="utf-8")
            res3, d3 = _build_ws(ws, "--only", "ppt")
            self.assertEqual(res3.returncode, 0, msg=res3.stdout + res3.stderr)
            self.assertTrue(d3.get("ok"))
            self.assertTrue(ppt_out.is_file())

    # ------------------------------------------------------------------
    # T87, T88, T89: build_diagrams atomic temp-dir commit & retry
    # ------------------------------------------------------------------
    def test_t87_build_diagrams_tfd_ok_dfd_fail_writes_nothing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = _init_sample_ws(tmp)
            # Break a DFD spec while keeping TFD specs valid.
            dfd_bad = ws / "specs" / "dfd" / "dfd_l0.json"
            dfd_bad.write_text("{invalid json", encoding="utf-8")

            res, d = _build_ws(ws, "--only", "diagrams")
            self.assertNotEqual(res.returncode, 0)
            self.assertFalse(d.get("ok"))
            # Zero files written under diagrams/ (no partial TFD outputs!).
            diag_files = [p for p in (ws / "diagrams").rglob("*") if p.is_file()]
            self.assertEqual(diag_files, [])
            # No residual .stage_diagrams_* directory.
            self.assertEqual(list(ws.glob(".stage_diagrams_*")), [])

    def test_t88_t89_build_diagrams_preserves_old_then_retries_cleanly(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = _init_sample_ws(tmp)
            res1, d1 = _build_ws(ws, "--only", "diagrams")
            self.assertEqual(res1.returncode, 0, msg=res1.stdout + res1.stderr)
            self.assertTrue(d1.get("ok"))

            diag_dir = ws / "diagrams"
            old_snap = snapshot_directory_hashes(ws, diag_dir)
            self.assertTrue(len(old_snap) >= 3)

            dfd_l0 = ws / "specs" / "dfd" / "dfd_l0.json"
            orig_dfd = dfd_l0.read_text(encoding="utf-8")
            # Break DFD rendering (valid JSON so it passes invalid_dir_files and fails inside edraw!).
            dfd_l0.write_text(json.dumps({"processes": "not-a-list"}, ensure_ascii=False), encoding="utf-8")

            # T88: TFD renders ok in staging, DFD fails in staging -> diagrams/ untouched!
            res2, d2 = _build_ws(ws, "--only", "diagrams")
            self.assertNotEqual(res2.returncode, 0)
            self.assertFalse(d2.get("ok"))
            self.assertEqual(snapshot_directory_hashes(ws, diag_dir), old_snap)
            self.assertEqual(list(ws.glob(".stage_diagrams_*")), [])

            # T89: Repair DFD spec -> retry succeeds cleanly with all diagram outputs intact.
            dfd_l0.write_text(orig_dfd, encoding="utf-8")
            res3, d3 = _build_ws(ws, "--only", "diagrams")
            self.assertEqual(res3.returncode, 0, msg=res3.stdout + res3.stderr)
            self.assertTrue(d3.get("ok"))
            new_snap = snapshot_directory_hashes(ws, diag_dir)
            self.assertEqual(set(new_snap.keys()), set(old_snap.keys()))
            self.assertEqual(list(ws.glob(".stage_diagrams_*")), [])
            for rel, old_sha in old_snap.items():
                if rel.lower().endswith(".svg"):
                    self.assertEqual(new_snap[rel], old_sha, msg=f"SVG changed after clean retry: {rel}")

    # ------------------------------------------------------------------
    # T90: Crash recovery from PREPARED
    # ------------------------------------------------------------------
    def test_t90_crash_recovery_prepared_cleans_and_continues(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = _init_sample_ws(tmp)
            bid = new_build_id("build")
            staging = make_staging_dir(ws, prefix=".staging_", build_id=bid, ws_root=ws, meta={"role": "deliverables"})
            (staging / "tmp.txt").write_text("temp", encoding="utf-8")
            write_managed_marker(staging, {"role": "deliverables", "build_id": bid}, files=["tmp.txt"])
            pending = ws / f".pending_manifest_{bid}.json"
            pending.write_text("{}", encoding="utf-8")

            rec = create_transaction_record(
                build_id=bid,
                deliverables_dir="交付成品",
                staging_dir=staging,
                pending_manifest_path=pending,
                staging_hashes=snapshot_directory_hashes(ws, staging),
                state=WalState.PREPARED,
                ws_root=ws,
            )
            write_transaction_log(ws, rec)

            res, d = _build_ws(ws, "--only", "ppt")
            self.assertEqual(res.returncode, 0, msg=res.stdout + res.stderr)
            self.assertTrue(d.get("ok"))
            self.assertFalse(staging.exists())
            self.assertFalse(pending.exists())
            self.assertFalse((ws / TRANSACTION_LOG_FILENAME).exists())

    # ------------------------------------------------------------------
    # T91: Crash recovery from SWAPPED rolls back previous deliverables
    # ------------------------------------------------------------------
    def test_t91_crash_recovery_swapped_rolls_back_and_continues(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = _init_sample_ws(tmp)
            res1, _ = _build_ws(ws)
            self.assertEqual(res1.returncode, 0, msg=res1.stdout + res1.stderr)

            deliv_dir = ws / "交付成品"
            old_snap = snapshot_directory_hashes(ws, deliv_dir)
            prev_bm_sha = sha256_file(ws / BUILD_MANIFEST_NAME)

            bid = new_build_id("build")
            backup_dir = ws / f".prev_{bid}"
            deliv_dir.rename(backup_dir)
            deliv_dir.mkdir(parents=True, exist_ok=True)
            (deliv_dir / "new_partial.txt").write_text("partial", encoding="utf-8")
            write_managed_marker(deliv_dir, {"role": "deliverables", "build_id": bid}, files=["new_partial.txt"])
            pending = ws / f".pending_manifest_{bid}.json"
            pending.write_text("{}", encoding="utf-8")

            rec = create_transaction_record(
                build_id=bid,
                deliverables_dir="交付成品",
                backup_dir=backup_dir,
                pending_manifest_path=pending,
                deliv_before_hashes=old_snap,
                staging_hashes=snapshot_directory_hashes(ws, deliv_dir),
                prev_manifest_sha256=prev_bm_sha,
                state=WalState.SWAPPED,
                ws_root=ws,
            )
            write_transaction_log(ws, rec)

            # Build --only ppt triggers recovery first without replacing deliverables.
            res2, d2 = _build_ws(ws, "--only", "ppt")
            self.assertEqual(res2.returncode, 0, msg=res2.stdout + res2.stderr)
            self.assertTrue(d2.get("ok"))
            self.assertEqual(snapshot_directory_hashes(ws, deliv_dir), old_snap)
            self.assertFalse(backup_dir.exists())
            self.assertFalse(pending.exists())
            self.assertFalse((ws / TRANSACTION_LOG_FILENAME).exists())

    # ------------------------------------------------------------------
    # T92: Crash recovery from MANIFEST_COMMITTED cleans backup & WAL
    # ------------------------------------------------------------------
    def test_t92_crash_recovery_manifest_committed_cleans_backup(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = _init_sample_ws(tmp)
            res1, _ = _build_ws(ws)
            self.assertEqual(res1.returncode, 0, msg=res1.stdout + res1.stderr)

            bm_path = ws / BUILD_MANIFEST_NAME
            bm_data = json.loads(bm_path.read_text(encoding="utf-8"))
            bid = bm_data["build_id"]
            new_bm_sha = sha256_file(bm_path)

            backup_dir = ws / f".prev_{bid}"
            backup_dir.mkdir(parents=True, exist_ok=True)
            (backup_dir / "old.txt").write_text("old-content", encoding="utf-8")
            write_managed_marker(backup_dir, {"role": "deliverables", "build_id": bid}, files=["old.txt"])
            pending = ws / f".pending_manifest_{bid}.json"
            pending.write_text("{}", encoding="utf-8")

            rec = create_transaction_record(
                build_id=bid,
                deliverables_dir="交付成品",
                backup_dir=backup_dir,
                pending_manifest_path=pending,
                deliv_before_hashes=snapshot_directory_hashes(ws, backup_dir),
                new_manifest_sha256=new_bm_sha,
                state=WalState.MANIFEST_COMMITTED,
                ws_root=ws,
            )
            write_transaction_log(ws, rec)

            res2, d2 = _build_ws(ws, "--only", "ppt")
            self.assertEqual(res2.returncode, 0, msg=res2.stdout + res2.stderr)
            self.assertTrue(d2.get("ok"))
            self.assertFalse(backup_dir.exists())
            self.assertFalse(pending.exists())
            self.assertFalse((ws / TRANSACTION_LOG_FILENAME).exists())

    # ------------------------------------------------------------------
    # T93: Crash recovery halts on user modification or corrupt WAL
    # ------------------------------------------------------------------
    def test_t93_crash_recovery_user_modification_and_corrupt_wal_preserved(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = _init_sample_ws(tmp)
            res1, _ = _build_ws(ws)
            self.assertEqual(res1.returncode, 0, msg=res1.stdout + res1.stderr)

            deliv_dir = ws / "交付成品"
            old_snap = snapshot_directory_hashes(ws, deliv_dir)
            prev_bm_sha = sha256_file(ws / BUILD_MANIFEST_NAME)

            bid = new_build_id("build")
            backup_dir = ws / f".prev_{bid}"
            deliv_dir.rename(backup_dir)
            deliv_dir.mkdir(parents=True, exist_ok=True)
            (deliv_dir / "new_partial.txt").write_text("partial", encoding="utf-8")
            write_managed_marker(deliv_dir, {"role": "deliverables", "build_id": bid}, files=["new_partial.txt"])
            staged_snap = snapshot_directory_hashes(ws, deliv_dir)

            # User adds a note inside deliverables during crash window!
            user_note = deliv_dir / "USER_NOTE.txt"
            user_note.write_text("keep my note", encoding="utf-8")

            rec = create_transaction_record(
                build_id=bid,
                deliverables_dir="交付成品",
                backup_dir=backup_dir,
                deliv_before_hashes=old_snap,
                staging_hashes=staged_snap,
                prev_manifest_sha256=prev_bm_sha,
                state=WalState.SWAPPED,
                ws_root=ws,
            )
            write_transaction_log(ws, rec)

            res2, d2 = _build_ws(ws, "--only", "ppt")
            self.assertNotEqual(res2.returncode, 0)
            self.assertEqual(d2.get("status"), Status.CONFLICT.value)
            self.assertTrue(user_note.is_file())
            self.assertEqual(user_note.read_text(encoding="utf-8"), "keep my note")
            self.assertTrue(backup_dir.is_dir())
            self.assertTrue((ws / TRANSACTION_LOG_FILENAME).is_file())

            # Corrupt WAL also halts cleanly without deleting anything.
            (ws / TRANSACTION_LOG_FILENAME).write_text("{corrupt", encoding="utf-8")
            res3, d3 = _build_ws(ws, "--only", "ppt")
            self.assertNotEqual(res3.returncode, 0)
            self.assertEqual(d3.get("status"), Status.CORRUPT.value)
            self.assertTrue(user_note.is_file())
            self.assertTrue(backup_dir.is_dir())

    # ------------------------------------------------------------------
    # T94: anonymous + release blocks identity leaks in PPT & Typst
    # ------------------------------------------------------------------
    def test_t94_anonymous_release_blocks_identity_leaks_ppt_and_typst(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = _init_sample_ws(tmp)
            manifest, manifest_res = load_practicum_manifest_strict(ws)
            paths = manifest["paths"]
            sub_info = {
                "mode": "anonymous",
                "student_name": "张三丰",
                "student_id": "2023123456",
                "class_name": "软工2305班",
                "instructor": "李明远",
            }
            manifest["submission"] = sub_info
            (ws / MANIFEST_NAME).write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")

            # Typst leak via configured value + real student ID
            report_typ = ws / "report" / "report.typ"
            orig_report = report_typ.read_text(encoding="utf-8")
            report_typ.write_text(orig_report + "\n作者：张三丰\n学号：2023998877\n", encoding="utf-8")
            rel_res = check_release_completeness(
                ws, paths, manifest_res, {"details": {"dfd_levels": [0, 1, 2]}},
                submission_mode="anonymous", submission_info=sub_info,
            )
            self.assertEqual(rel_res["status"], Status.FAIL.value)
            self.assertEqual((rel_res.get("details") or {}).get("reason"), "ANONYMOUS_IDENTITY_LEAK")
            self.assertIn("ANONYMOUS_IDENTITY_LEAK", rel_res["summary"])

            # Sample ID 2025000000 is exempt from anonymous student ID leak regex.
            report_typ.write_text(orig_report + "\n学号：2025000000\n", encoding="utf-8")
            rel_sample_ok = check_release_completeness(
                ws, paths, manifest_res, {"details": {"dfd_levels": [0, 1, 2]}},
                submission_mode="anonymous", submission_info={"mode": "anonymous"},
            )
            self.assertNotEqual((rel_sample_ok.get("details") or {}).get("reason"), "ANONYMOUS_IDENTITY_LEAK")

            # PPT leak propagated through check_ppt --submission-json.
            deck_path = ws / "ppt" / "deck.json"
            deck = json.loads(deck_path.read_text(encoding="utf-8"))
            deck["slides"][0]["subtitle"] = "汇报人：张三丰"
            deck_path.write_text(json.dumps(deck, ensure_ascii=False, indent=2), encoding="utf-8")
            ppt_out = ws / "ppt" / "defense.pptx"
            proc = subprocess.run(
                [sys.executable, "-B", str(PPT_BUILD_SCRIPT), "--workspace", str(ws), "--spec", str(deck_path), "--out", str(ppt_out), "--no-audit"],
                capture_output=True, text=True, encoding="utf-8", env=utf8_env(),
            )
            self.assertEqual(proc.returncode, 0, msg=proc.stderr + proc.stdout)
            ppt_chk = check_ppt(
                ws, paths, manifest["ppt"], strict=True, profile="release",
                submission_mode="anonymous", submission_info=sub_info,
            )
            self.assertEqual(ppt_chk["status"], Status.FAIL.value)
            self.assertIn("anonymous_identity_leak", ppt_chk.get("output", ""))

    # ------------------------------------------------------------------
    # T95: identified + release blocks blank identity fields in PPT & Typst
    # ------------------------------------------------------------------
    def test_t95_identified_release_blocks_blank_identity_fields(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = _init_sample_ws(tmp)
            manifest, manifest_res = load_practicum_manifest_strict(ws)
            paths = manifest["paths"]

            # Typst blank #let and label + empty submission string
            report_typ = ws / "report" / "report.typ"
            orig_report = report_typ.read_text(encoding="utf-8")
            report_typ.write_text('#let author = ""\n指导教师：\n' + orig_report, encoding="utf-8")
            sub_blank = {
                "mode": "identified",
                "student_name": "   ",
                "student_id": "2023123456",
                "instructor": "",
            }
            rel_res = check_release_completeness(
                ws, paths, manifest_res, {"details": {"dfd_levels": [0, 1, 2]}},
                submission_mode="identified", submission_info=sub_blank,
            )
            self.assertEqual(rel_res["status"], Status.FAIL.value)
            self.assertEqual((rel_res.get("details") or {}).get("reason"), "BLANK_IDENTITY_FIELD")
            self.assertIn("BLANK_IDENTITY_FIELD", rel_res["summary"])
            blanks = (rel_res.get("details") or {}).get("blank_identity_fields") or []
            self.assertTrue(any("submission.student_name" in b for b in blanks))
            self.assertTrue(any("#let author" in b for b in blanks))
            self.assertTrue(any("指导教师" in b for b in blanks))

            # PPT blank identity propagated through check_ppt --submission-json.
            res_ppt, _ = _build_ws(ws, "--only", "ppt")
            self.assertEqual(res_ppt.returncode, 0, msg=res_ppt.stdout + res_ppt.stderr)
            ppt_chk = check_ppt(
                ws, paths, manifest["ppt"], strict=True, profile="release",
                submission_mode="identified", submission_info=sub_blank,
            )
            self.assertEqual(ppt_chk["status"], Status.FAIL.value)
            self.assertIn("blank_identity_field", ppt_chk.get("output", ""))

    # ------------------------------------------------------------------
    # T96: Safe orphan temp dir cleanup & src_hashes/integrity isolation
    # ------------------------------------------------------------------
    def test_t96_orphan_temp_cleanup_and_hash_isolation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = _init_sample_ws(tmp)
            res1, _ = _build_ws(ws)
            self.assertEqual(res1.returncode, 0, msg=res1.stdout + res1.stderr)

            manifest, _ = load_practicum_manifest_strict(ws)
            paths = manifest["paths"]
            base_src = collect_src_hashes(ws, paths)

            # 1) Clean managed orphan staging dir (with exact managed_hashes) -> removed
            clean_orphan = ws / ".staging_build-clean-001"
            clean_orphan.mkdir()
            clean_file = clean_orphan / "a.txt"
            clean_file.write_text("ok", encoding="utf-8")
            write_managed_marker(
                clean_orphan,
                {"role": "deliverables"},
                files=["a.txt"],
                managed_hashes={"a.txt": sha256_file(clean_file)},
            )

            # 2) Unmarked orphan staging dir -> preserved
            unmarked_orphan = ws / ".staging_build-unmarked-002"
            unmarked_orphan.mkdir()
            (unmarked_orphan / "keep.txt").write_text("user", encoding="utf-8")

            # 3) Managed orphan with extra unmanaged file -> preserved
            dirty_orphan = ws / ".staging_build-dirty-003"
            dirty_orphan.mkdir()
            (dirty_orphan / "managed.txt").write_text("m", encoding="utf-8")
            (dirty_orphan / "user_extra.txt").write_text("u", encoding="utf-8")
            write_managed_marker(dirty_orphan, {"role": "deliverables"}, files=["managed.txt"])

            # 4) Temp WAL/pending/stage_diagrams files must NOT pollute src_hashes or integrity
            (ws / TRANSACTION_LOG_FILENAME).write_text("{}", encoding="utf-8")
            (ws / ".pending_manifest_build-xyz.json").write_text("{}", encoding="utf-8")
            sd = ws / ".stage_diagrams_test"
            sd.mkdir()
            (sd / "x.edx").write_text("x", encoding="utf-8")

            self.assertEqual(collect_src_hashes(ws, paths), base_src)
            integ = check_artifact_integrity_stage(ws, paths, profile="draft", strict=False)
            self.assertEqual(integ["status"], Status.PASS.value)

            # Run orphan cleanup directly
            (ws / TRANSACTION_LOG_FILENAME).unlink()
            res_cl = cleanup_orphan_temp_dirs(ws)
            self.assertIn(".staging_build-clean-001", res_cl.removed)
            self.assertIn(".pending_manifest_build-xyz.json", res_cl.removed)
            self.assertFalse(clean_orphan.exists())
            self.assertTrue(unmarked_orphan.is_dir())
            self.assertTrue((unmarked_orphan / "keep.txt").is_file())
            self.assertTrue(dirty_orphan.is_dir())
            self.assertTrue((dirty_orphan / "user_extra.txt").is_file())
            # .stage_diagrams_* is not matched by orphan staging prefix (cleaned by build_diagrams finally)
            self.assertTrue(sd.is_dir())


if __name__ == "__main__":
    unittest.main()
