#!/usr/bin/env python3
"""Pure-stdlib deterministic rule-based stateful machine testing 8 invariants.

Runs multiple seeded pseudo-random operation sequences across a real student
practicum workspace and asserts all 8 core invariants after every step:
  1. User file protection (hand-edited ppt/defense.pptx never overwritten)
  2. Build idempotency (consecutive clean full builds produce identical hashes)
  3. Failure recoverability (failed stage preserves prior outputs; fix -> pass)
  4. Publish atomicity (no lingering WAL/temp artifacts after completed build)
  5. Source truthfulness (user-edited PPT hash never tagged origin="generated")
  6. Manifest consistency (valid schema & M == D on deliverables dir)
  7. Deliverable completeness (H(source) == H(delivered), honest check results)
  8. Crash recovery (PREPARED/SWAPPED WAL cleanly recovered before next build)
"""

from __future__ import annotations

import json
import os
import random
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
PRACTICUM = SCRIPTS_DIR / "practicum.py"

if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from core import (  # noqa: E402
    Status,
    TRANSACTION_LOG_FILENAME,
    WalState,
    create_transaction_record,
    load_manifest_strict,
    sha256_file,
    snapshot_directory_hashes,
    write_managed_marker,
    write_transaction_log,
)
from core.builders import BUILD_MANIFEST_NAME  # noqa: E402
from core.io_utils import utf8_env  # noqa: E402
from core.workspace import make_staging_dir, new_build_id  # noqa: E402

SEEDS = (20260101, 20260202, 20260303, 20260404)
STEPS_PER_SEED = 20

ALL_OPS = (
    "edit_sql",
    "break_sql",
    "fix_sql",
    "edit_deck",
    "break_deck_audit",
    "fix_deck",
    "hand_edit_ppt",
    "delete_source",
    "restore_source",
    "build_all",
    "build_only_ppt",
    "build_only_diagrams",
    "build_only_deliverables",
    "simulate_crash_prepared",
    "simulate_crash_swapped",
    "check_draft",
    "check_release",
)


def _run_cli(*args: str) -> tuple[int, dict]:
    proc = subprocess.run(
        [sys.executable, "-B", str(PRACTICUM), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=utf8_env(),
    )
    payload = {}
    if proc.stdout.strip().startswith("{"):
        try:
            payload = json.loads(proc.stdout)
        except json.JSONDecodeError:
            payload = {}
    return proc.returncode, payload


class WorkspaceModel:
    """Reference shadow model tracking expected workspace safety facts."""

    def __init__(self, ws: Path) -> None:
        self.ws = ws
        self.sql_path = ws / "sql" / "src" / "04_verify.sql"
        self.deck_path = ws / "ppt" / "deck.json"
        self.ppt_out = ws / "ppt" / "defense.pptx"
        self.deliv_dir = ws / "交付成品"
        self.bm_path = ws / BUILD_MANIFEST_NAME
        self.wal_path = ws / TRANSACTION_LOG_FILENAME

        self.orig_sql = self.sql_path.read_text(encoding="utf-8")
        self.orig_deck = self.deck_path.read_text(encoding="utf-8")
        self.edit_seq = 0

        self.sql_broken = False
        self.sql_deleted = False
        self.deck_broken = False
        self.deck_deleted = False
        self.user_ppt_sha: str | None = None
        self.last_committed_deliv: dict[str, str] = {}
        self.last_committed_bm_bytes: bytes | None = None
        self.pending_wal_state: WalState | None = None
        self.clean_full_build_done = False

    def _is_source_broken_or_deleted(self) -> bool:
        return self.sql_broken or self.sql_deleted or self.deck_broken or self.deck_deleted

    def step(self, op: str, tc: unittest.TestCase, seed: int, idx: int) -> None:
        ctx = f"[seed={seed} step={idx} op={op}]"
        if op == "edit_sql":
            if self.sql_deleted:
                return
            self.edit_seq += 1
            self.sql_path.write_text(self.orig_sql + f"\n-- stateful edit {self.edit_seq}\n", encoding="utf-8")
            self.sql_broken = False

        elif op == "break_sql":
            if self.sql_deleted:
                return
            # Inject an obvious Oracle packaging failure (unterminated / invalid SQL)
            self.sql_path.write_text("CREATE TABLE (( BROKEN SYNTAX;\nSELECT FROM;\n", encoding="utf-8")
            self.sql_broken = True

        elif op == "fix_sql":
            self.sql_path.write_text(self.orig_sql, encoding="utf-8")
            self.sql_broken = False
            self.sql_deleted = False

        elif op == "edit_deck":
            if self.deck_deleted:
                return
            self.edit_seq += 1
            data = json.loads(self.orig_deck)
            data["slides"][-1]["notes"] = f"本页总结课程设计关键收获（迭代 {self.edit_seq}）。"
            self.deck_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            self.deck_broken = False

        elif op == "break_deck_audit":
            if self.deck_deleted:
                return
            data = json.loads(self.orig_deck)
            data["slides"][0]["subtitle"] = "Internal leak scripts/practicum.py TODO: fix"
            self.deck_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            self.deck_broken = True

        elif op == "fix_deck":
            self.deck_path.write_text(self.orig_deck, encoding="utf-8")
            self.deck_broken = False
            self.deck_deleted = False

        elif op == "hand_edit_ppt":
            # Only simulate hand edit if a manifest already exists or ppt/defense.pptx exists
            # so we genuinely test user-file protection.
            if self.ppt_out.is_file():
                user_bytes = f"USER_OWNED_PPT_{seed}_{idx}_".encode("utf-8") + os.urandom(16)
                self.ppt_out.write_bytes(user_bytes)
                self.user_ppt_sha = sha256_file(self.ppt_out)

        elif op == "delete_source":
            if not self.sql_deleted and self.sql_path.is_file():
                self.sql_path.unlink()
                self.sql_deleted = True
                self.sql_broken = False

        elif op == "restore_source":
            if self.sql_deleted:
                self.sql_path.write_text(self.orig_sql, encoding="utf-8")
                self.sql_deleted = False
                self.sql_broken = False
            elif self.deck_deleted:
                self.deck_path.write_text(self.orig_deck, encoding="utf-8")
                self.deck_deleted = False
                self.deck_broken = False

        elif op == "simulate_crash_prepared":
            if self.wal_path.exists():
                return
            bid = new_build_id("build")
            staging = make_staging_dir(self.ws, prefix=".staging_", build_id=bid, ws_root=self.ws, meta={"role": "deliverables"})
            (staging / "orphan.txt").write_text("orphan", encoding="utf-8")
            write_managed_marker(staging, {"role": "deliverables", "build_id": bid}, files=["orphan.txt"])
            pending = self.ws / f".pending_manifest_{bid}.json"
            pending.write_text("{}", encoding="utf-8")
            rec = create_transaction_record(
                build_id=bid,
                deliverables_dir="交付成品",
                staging_dir=staging,
                pending_manifest_path=pending,
                staging_hashes=snapshot_directory_hashes(self.ws, staging),
                state=WalState.PREPARED,
                ws_root=self.ws,
            )
            write_transaction_log(self.ws, rec)
            self.pending_wal_state = WalState.PREPARED

        elif op == "simulate_crash_swapped":
            if self.wal_path.exists() or not self.deliv_dir.is_dir() or not self.bm_path.is_file():
                return
            old_snap = snapshot_directory_hashes(self.ws, self.deliv_dir)
            prev_bm_sha = sha256_file(self.bm_path)
            bid = new_build_id("build")
            backup = self.ws / f".prev_{bid}"
            self.deliv_dir.rename(backup)
            self.deliv_dir.mkdir(parents=True, exist_ok=True)
            (self.deliv_dir / "partial_new.txt").write_text("crash", encoding="utf-8")
            write_managed_marker(self.deliv_dir, {"role": "deliverables", "build_id": bid}, files=["partial_new.txt"])
            pending = self.ws / f".pending_manifest_{bid}.json"
            pending.write_text("{}", encoding="utf-8")
            rec = create_transaction_record(
                build_id=bid,
                deliverables_dir="交付成品",
                backup_dir=backup,
                pending_manifest_path=pending,
                deliv_before_hashes=old_snap,
                staging_hashes=snapshot_directory_hashes(self.ws, self.deliv_dir),
                prev_manifest_sha256=prev_bm_sha,
                state=WalState.SWAPPED,
                ws_root=self.ws,
            )
            write_transaction_log(self.ws, rec)
            self.pending_wal_state = WalState.SWAPPED

        elif op == "build_all":
            rc, payload = _run_cli("build", "--dir", str(self.ws), "--json")
            # Invariant 8: WAL must be recovered & cleared after any build runs
            tc.assertFalse(self.wal_path.exists(), msg=f"{ctx} WAL still present after build_all")
            self.pending_wal_state = None
            if self.user_ppt_sha is not None or self.deck_broken or self.sql_broken:
                tc.assertNotEqual(rc, 0, msg=f"{ctx} expected failure/conflict")
                # Invariant 3: failed build must preserve last committed deliverables & manifest
                if self.last_committed_deliv:
                    tc.assertEqual(
                        snapshot_directory_hashes(self.ws, self.deliv_dir),
                        self.last_committed_deliv,
                        msg=f"{ctx} deliverables mutated on failed build_all",
                    )
                if self.last_committed_bm_bytes is not None:
                    tc.assertEqual(
                        self.bm_path.read_bytes(),
                        self.last_committed_bm_bytes,
                        msg=f"{ctx} manifest mutated on failed build_all",
                    )
            else:
                tc.assertEqual(rc, 0, msg=f"{ctx} clean build_all failed: {payload}")
                self.last_committed_deliv = snapshot_directory_hashes(self.ws, self.deliv_dir)
                self.last_committed_bm_bytes = self.bm_path.read_bytes()
                self.clean_full_build_done = True

        elif op == "build_only_ppt":
            rc, _ = _run_cli("build", "--dir", str(self.ws), "--only", "ppt", "--json")
            tc.assertFalse(self.wal_path.exists(), msg=f"{ctx} WAL left after build_only_ppt")
            self.pending_wal_state = None
            if self.user_ppt_sha is not None or self.deck_broken:
                tc.assertNotEqual(rc, 0, msg=f"{ctx} expected failure/conflict for ppt")
            else:
                tc.assertEqual(rc, 0, msg=f"{ctx} clean build_only_ppt failed")
                if self.bm_path.is_file():
                    self.last_committed_bm_bytes = self.bm_path.read_bytes()

        elif op == "build_only_diagrams":
            rc, _ = _run_cli("build", "--dir", str(self.ws), "--only", "diagrams", "--json")
            tc.assertFalse(self.wal_path.exists(), msg=f"{ctx} WAL left after build_only_diagrams")
            self.pending_wal_state = None
            tc.assertEqual(rc, 0, msg=f"{ctx} build_only_diagrams failed")
            if self.bm_path.is_file():
                self.last_committed_bm_bytes = self.bm_path.read_bytes()

        elif op == "build_only_deliverables":
            rc, _ = _run_cli("build", "--dir", str(self.ws), "--only", "deliverables", "--json")
            tc.assertFalse(self.wal_path.exists(), msg=f"{ctx} WAL left after build_only_deliverables")
            self.pending_wal_state = None
            if rc == 0 and self.deliv_dir.is_dir():
                self.last_committed_deliv = snapshot_directory_hashes(self.ws, self.deliv_dir)
                if self.bm_path.is_file():
                    self.last_committed_bm_bytes = self.bm_path.read_bytes()

        elif op == "check_draft":
            rc, payload = _run_cli("check", "--dir", str(self.ws), "--profile", "draft", "--strict", "--json")
            if self.sql_broken or self.deck_broken or self.sql_deleted or self.user_ppt_sha is not None:
                tc.assertNotEqual(rc, 0, msg=f"{ctx} check_draft falsely passed: {payload}")

        elif op == "check_release":
            rc, payload = _run_cli("check", "--dir", str(self.ws), "--profile", "release", "--strict", "--json")
            if self.sql_broken or self.deck_broken or self.sql_deleted or self.user_ppt_sha is not None:
                tc.assertNotEqual(rc, 0, msg=f"{ctx} check_release falsely passed: {payload}")

        self.assert_invariants(tc, ctx)

    def assert_invariants(self, tc: unittest.TestCase, ctx: str) -> None:
        # Invariant 1: User file protection
        if self.user_ppt_sha is not None:
            tc.assertTrue(self.ppt_out.is_file(), msg=f"{ctx} user ppt deleted")
            tc.assertEqual(sha256_file(self.ppt_out), self.user_ppt_sha, msg=f"{ctx} user ppt overwritten")

        # Invariant 4: Publish atomicity (no residual temp dirs outside intentional crash simulation)
        if self.pending_wal_state is None:
            tc.assertFalse(self.wal_path.exists(), msg=f"{ctx} unexpected WAL file")
            tc.assertEqual(list(self.ws.glob(".stage_diagrams_*")), [], msg=f"{ctx} leftover .stage_diagrams_*")
            tc.assertEqual(list(self.ws.glob(".pending_manifest_*")), [], msg=f"{ctx} leftover .pending_manifest_*")
            tc.assertEqual(list((self.ws / "ppt").glob("*.candidate.*")), [], msg=f"{ctx} leftover ppt candidate")

        # Invariant 5 & 6: Source truthfulness & manifest consistency
        if self.bm_path.is_file():
            bm_res = load_manifest_strict(self.bm_path)
            tc.assertEqual(bm_res.status, Status.PASS, msg=f"{ctx} corrupt manifest: {bm_res.reason}")
            assert bm_res.data is not None
            artifacts = bm_res.data.get("artifacts") or []
            for entry in artifacts:
                if entry.get("path") == "ppt/defense.pptx" and entry.get("origin") == "generated":
                    if self.user_ppt_sha is not None:
                        tc.assertNotEqual(
                            entry.get("sha256"),
                            self.user_ppt_sha,
                            msg=f"{ctx} user-edited PPT hash falsely recorded as generated!",
                        )
            # Invariant 7: Deliverable completeness against manifest when no crash simulated
            if self.pending_wal_state is None and self.deliv_dir.is_dir():
                by_path = {e["path"]: e for e in artifacts}
                deliv_prefix = "交付成品/"
                manifest_deliv = {p for p in by_path if p.startswith(deliv_prefix)}
                disk_deliv = {
                    p.relative_to(self.ws).as_posix()
                    for p in self.deliv_dir.rglob("*")
                    if p.is_file() and p.name != ".practicum-managed"
                }
                tc.assertEqual(manifest_deliv, disk_deliv, msg=f"{ctx} M != D on deliverables dir")


class TestStatefulLifecycle(unittest.TestCase):
    def test_seeded_stateful_sequences_hold_all_8_invariants(self) -> None:
        for seed in SEEDS:
            rng = random.Random(seed)
            with tempfile.TemporaryDirectory() as tmp:
                ws = Path(tmp) / f"ws_{seed}"
                rc, init_out = _run_cli("init", "--title", "玩具进销存管理系统", "--out", str(ws), "--with-sample", "--json")
                self.assertEqual(rc, 0, msg=f"seed={seed} init failed: {init_out}")
                model = WorkspaceModel(ws)

                # Initial clean build establishes baseline
                model.step("build_all", self, seed, 0)
                # Invariant 2: Build idempotency (second consecutive clean build yields identical
                # deliverable file set and identical SHA-256 on all deterministic text/SQL/BAT files)
                first_deliv = snapshot_directory_hashes(ws, model.deliv_dir)
                model.step("build_all", self, seed, 1)
                second_deliv = snapshot_directory_hashes(ws, model.deliv_dir)
                self.assertEqual(
                    set(second_deliv.keys()),
                    set(first_deliv.keys()),
                    msg=f"seed={seed} consecutive clean builds produced different file sets",
                )
                for rel, sha1 in first_deliv.items():
                    # Binary containers (.edx/.xlsx/.pptx/.pdf) may embed creation timestamps.
                    if not rel.lower().endswith((".edx", ".xlsx", ".pptx", ".pdf")):
                        self.assertEqual(
                            second_deliv[rel],
                            sha1,
                            msg=f"seed={seed} deterministic file changed on identical rebuild: {rel}",
                        )

                # Deterministic random walk across all operations
                for idx in range(2, STEPS_PER_SEED + 2):
                    op = rng.choice(ALL_OPS)
                    model.step(op, self, seed, idx)

                # Final crash-recovery + fix + rebuild check (Invariant 3 & 8)
                model.step("fix_sql", self, seed, 901)
                model.step("fix_deck", self, seed, 902)
                if model.pending_wal_state is not None:
                    # Trigger recovery via build_only_diagrams even if user owns ppt
                    model.step("build_only_diagrams", self, seed, 903)
                if model.user_ppt_sha is None:
                    model.step("build_all", self, seed, 904)
                    # Verify H(source) == H(delivered) for PPT
                    if model.ppt_out.is_file() and (model.deliv_dir / "04-论文与汇报" / "答辩PPT.pptx").is_file():
                        self.assertEqual(
                            sha256_file(model.ppt_out),
                            sha256_file(model.deliv_dir / "04-论文与汇报" / "答辩PPT.pptx"),
                        )


if __name__ == "__main__":
    unittest.main()
