#!/usr/bin/env python3
"""v1.0.0 Combined-Failure Regression Test Suite: T69 through T81.

Covers all v1.0.0 P0/P1/P2 fixes (works both with and without Typst):
  - T69 (P0-01): Deliverables pre-swap TOCTOU edit aborts cleanly (ABORTED / CONFLICT).
  - T70 (P0-01): Deliverables post-swap backup edit rolls back cleanly (ABORTED); rollback failure -> ROLLBACK_FAILED.
  - T71 (P1-03): First `--only ppt` twice without `build_manifest.json` succeeds via stage manifest.
  - T72 (P1-03): `--only diagrams` twice (with edit) without `build_manifest.json` succeeds via stage manifest.
  - T73 (P1-04): Full build fails on bad SQL after diagrams/tables pass -> fix SQL -> retry succeeds cleanly.
  - T74 (P1-03/04): Stage manifest keeps user-edit CONFLICT protection, rejects corrupt manifest, excluded from src_hashes.
  - T75 (P1-05): `build --only ppt` passes `--workspace`, embedding workspace PNG instead of CWD shadow PNG.
  - T76 (P1-05): `build --only ppt` never falls back to CWD image when missing from workspace.
  - T77 (P1-05): `extract_ppt_image_deps` and `resolve_ppt_asset` agree on exact workspace file regardless of CWD.
  - T78 (P2-06): Unmanaged file in backup dir after manifest commit reports COMMITTED_WITH_BACKUP (not FAIL).
  - T79 (P2-07): Unreferenced `report/_unrelated.typ` with placeholders does not block release; included one does.
  - T80 (P2-08): Tri-state `submission.mode` (sample / identified / anonymous) precedence across init/check/ppt/release.
  - T81 (Journey): Full student lifecycle: init -> --only diagrams -> edit DD -> --only ppt -> break SQL fail -> fix SQL full pass -> manual edit PPT CONFLICT.
"""

from __future__ import annotations

import json
import os
import struct
import subprocess
import sys
import tempfile
import unittest
import zipfile
import zlib
from pathlib import Path
from unittest import mock

SKILL_ROOT = Path(__file__).resolve().parent.parent
PRACTICUM = SKILL_ROOT / "scripts" / "practicum.py"
SCRIPTS_DIR = SKILL_ROOT / "scripts"

if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from core.builders import (  # noqa: E402
    BUILD_MANIFEST_NAME,
    DeliverablesConflictError,
    build_manifest_payload,
    collect_src_hashes,
    commit_deliverables_and_manifest,
    load_practicum_manifest_strict,
    stage_deliverables,
    stage_result,
)
from core.checks import (  # noqa: E402
    check_ppt,
    check_release_completeness,
    resolve_submission_mode,
)
from core.lifecycle import (  # noqa: E402
    extract_ppt_image_deps,
    resolve_ppt_asset,
)
from core.manifest import STAGE_MANIFEST_FILENAME, load_stage_manifest_strict  # noqa: E402
from core.status import Status, TransactionState  # noqa: E402
from core.workspace import WorkspaceSecurityError, new_build_id  # noqa: E402


def _make_solid_png(width: int, height: int, rgb: tuple[int, int, int]) -> bytes:
    """Create a valid RGB PNG using pure Python stdlib."""
    def _chunk(tag: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(tag + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)

    raw_row = b"\x00" + bytes(rgb) * width
    raw = raw_row * height
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _chunk(b"IHDR", ihdr)
        + _chunk(b"IDAT", zlib.compress(raw, level=9))
        + _chunk(b"IEND", b"")
    )


def _run_py(
    script: Path,
    *args: str,
    cwd: Path | None = None,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(script), *args],
        cwd=str(cwd) if cwd is not None else None,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        check=False,
    )


def _init_sample(ws: Path) -> None:
    r = _run_py(PRACTICUM, "init", "--title", "玩具进销存管理系统", "--out", str(ws), "--with-sample", "--json")
    assert r.returncode == 0, f"init failed:\n{r.stdout}\n{r.stderr}"


def _init_and_build_sample(ws: Path) -> dict:
    _init_sample(ws)
    r = _run_py(PRACTICUM, "build", "--dir", str(ws), "--encoding", "both", "--json")
    assert r.returncode == 0, f"build failed:\n{r.stdout}\n{r.stderr}"
    return json.loads(r.stdout)


def _first_regular_deliverable(ws: Path) -> Path:
    deliv = ws / "交付成品"
    for p in sorted(deliv.rglob("*")):
        if p.is_file() and p.name != ".practicum-managed":
            return p
    raise AssertionError(f"No deliverable file found under {deliv}")


def _extract_embedded_pngs(pptx_path: Path) -> list[bytes]:
    blobs: list[bytes] = []
    with zipfile.ZipFile(pptx_path, "r") as zf:
        for name in sorted(zf.namelist()):
            if name.startswith("ppt/media/") and name.lower().endswith(".png"):
                blobs.append(zf.read(name))
    return blobs


class TestRegressionT69ToT81(unittest.TestCase):
    # T69 (P0-01): Pre-swap TOCTOU modification in 交付成品/ aborts cleanly
    def test_t69_deliverables_pre_swap_toctou_aborts_preserving_user_edit(self) -> None:
        with tempfile.TemporaryDirectory(prefix="reg_t69_") as tmp:
            ws = Path(tmp) / "ws"
            _init_and_build_sample(ws)
            manifest, _ = load_practicum_manifest_strict(ws)
            old_bm = (ws / BUILD_MANIFEST_NAME).read_bytes()

            commit = stage_deliverables(
                ws,
                manifest["paths"],
                build_id=new_build_id("t69"),
                oracle_cfg=manifest["oracle"],
                report_cfg=manifest["report"],
                ppt_cfg=manifest["ppt"],
            )
            self.assertEqual(commit.stage["status"], Status.PASS.value, commit.stage)

            # Inject user edit AFTER staging snapshot and BEFORE swap.
            target = _first_regular_deliverable(ws)
            marker = b"\nUSER-PRE-SWAP-EDIT\n"
            original_plus_edit = target.read_bytes() + marker
            target.write_bytes(original_plus_edit)

            with self.assertRaises(DeliverablesConflictError):
                commit.perform_swap()

            self.assertIs(commit.transaction_state, TransactionState.ABORTED)
            self.assertEqual(target.read_bytes(), original_plus_edit)
            self.assertEqual((ws / BUILD_MANIFEST_NAME).read_bytes(), old_bm)
            if commit.staging_dir is not None:
                self.assertFalse(commit.staging_dir.exists())

    # T70 (P0-01): Post-swap backup change rolls back cleanly; rollback failure -> ROLLBACK_FAILED
    def test_t70_deliverables_post_swap_backup_change_rolls_back(self) -> None:
        with tempfile.TemporaryDirectory(prefix="reg_t70_") as tmp:
            ws = Path(tmp) / "ws"
            _init_and_build_sample(ws)
            manifest, _ = load_practicum_manifest_strict(ws)
            old_bm = (ws / BUILD_MANIFEST_NAME).read_bytes()

            commit = stage_deliverables(
                ws,
                manifest["paths"],
                build_id=new_build_id("t70"),
                oracle_cfg=manifest["oracle"],
                report_cfg=manifest["report"],
                ppt_cfg=manifest["ppt"],
            )
            self.assertEqual(commit.stage["status"], Status.PASS.value, commit.stage)
            target_rel = _first_regular_deliverable(ws).relative_to(ws / "交付成品")

            # Simulate an edit landing in backup_dir during the swap -> manifest window.
            injected = b"USER-POST-SWAP-EDIT"

            def _tampering_payload_builder() -> dict:
                assert commit.prev_dir is not None
                (commit.prev_dir / target_rel).write_bytes(injected)
                return build_manifest_payload(
                    ws,
                    manifest["paths"],
                    manifest["oracle"],
                    build_id=new_build_id("t70"),
                    encoding_mode="both",
                    stages=[commit.stage],
                )

            ok, msg = commit_deliverables_and_manifest(
                commit,
                _tampering_payload_builder,
                ws / BUILD_MANIFEST_NAME,
            )
            self.assertFalse(ok)
            self.assertIs(commit.transaction_state, TransactionState.ABORTED)
            self.assertIn("rolled back", msg.lower())
            self.assertEqual((ws / "交付成品" / target_rel).read_bytes(), injected)
            self.assertEqual((ws / BUILD_MANIFEST_NAME).read_bytes(), old_bm)

            # Verify ROLLBACK_FAILED state when rollback rename itself fails.
            ws2 = Path(tmp) / "ws2"
            _init_and_build_sample(ws2)
            manifest2, _ = load_practicum_manifest_strict(ws2)
            commit2 = stage_deliverables(
                ws2,
                manifest2["paths"],
                build_id=new_build_id("t70rb"),
                oracle_cfg=manifest2["oracle"],
                report_cfg=manifest2["report"],
                ppt_cfg=manifest2["ppt"],
            )
            target2_rel = _first_regular_deliverable(ws2).relative_to(ws2 / "交付成品")

            def _tamper_and_break_rollback() -> dict:
                assert commit2.prev_dir is not None
                (commit2.prev_dir / target2_rel).write_bytes(b"EDIT")
                orig_rename = Path.rename

                def _fail_on_deliv_restore(self_p: Path, target_p: Path) -> Path:
                    if self_p == commit2.prev_dir:
                        raise OSError("simulated rename failure")
                    return orig_rename(self_p, target_p)

                with mock.patch.object(Path, "rename", _fail_on_deliv_restore):
                    commit2.verify_backup_unchanged(phase="pre_manifest_commit")
                return {}

            ok2, msg2 = commit_deliverables_and_manifest(
                commit2,
                _tamper_and_break_rollback,
                ws2 / BUILD_MANIFEST_NAME,
            )
            self.assertFalse(ok2)
            self.assertIs(commit2.transaction_state, TransactionState.ROLLBACK_FAILED)
            self.assertIn("backup", msg2.lower())

    # T71 (P1-03): First --only ppt twice without build_manifest.json succeeds
    def test_t71_only_ppt_twice_without_build_manifest_succeeds(self) -> None:
        with tempfile.TemporaryDirectory(prefix="reg_t71_") as tmp:
            ws = Path(tmp) / "ws"
            _init_sample(ws)

            r1 = _run_py(PRACTICUM, "build", "--dir", str(ws), "--only", "ppt", "--json")
            self.assertEqual(r1.returncode, 0, f"{r1.stdout}\n{r1.stderr}")
            self.assertFalse((ws / BUILD_MANIFEST_NAME).exists())
            sm = load_stage_manifest_strict(ws / STAGE_MANIFEST_FILENAME)
            self.assertIs(sm.status, Status.PASS)
            assert sm.data is not None
            self.assertIn("ppt", sm.data["stages"])

            r2 = _run_py(PRACTICUM, "build", "--dir", str(ws), "--only", "ppt", "--json")
            self.assertEqual(r2.returncode, 0, f"{r2.stdout}\n{r2.stderr}")
            self.assertFalse((ws / BUILD_MANIFEST_NAME).exists())

    # T72 (P1-03): --only diagrams twice (with edit) without build_manifest.json succeeds
    def test_t72_only_diagrams_twice_without_build_manifest_succeeds(self) -> None:
        with tempfile.TemporaryDirectory(prefix="reg_t72_") as tmp:
            ws = Path(tmp) / "ws"
            _init_sample(ws)

            r1 = _run_py(PRACTICUM, "build", "--dir", str(ws), "--only", "diagrams", "--json")
            self.assertEqual(r1.returncode, 0, f"{r1.stdout}\n{r1.stderr}")
            self.assertFalse((ws / BUILD_MANIFEST_NAME).exists())
            sm = load_stage_manifest_strict(ws / STAGE_MANIFEST_FILENAME)
            self.assertIs(sm.status, Status.PASS)
            assert sm.data is not None
            self.assertIn("diagrams", sm.data["stages"])

            tfd_fp = ws / "specs" / "tfd" / "tfd_toy_flow.json"
            tfd = json.loads(tfd_fp.read_text(encoding="utf-8"))
            tfd["title"] = "玩具进销存业务流程图（更新）"
            tfd_fp.write_text(json.dumps(tfd, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

            r2 = _run_py(PRACTICUM, "build", "--dir", str(ws), "--only", "diagrams", "--json")
            self.assertEqual(r2.returncode, 0, f"{r2.stdout}\n{r2.stderr}")
            self.assertFalse((ws / BUILD_MANIFEST_NAME).exists())

    # T73 (P1-04): Full build fails on SQL -> fix SQL -> retry full build succeeds
    def test_t73_partial_failure_then_fix_sql_retries_cleanly(self) -> None:
        with tempfile.TemporaryDirectory(prefix="reg_t73_") as tmp:
            ws = Path(tmp) / "ws"
            _init_sample(ws)

            sql_fp = ws / "sql" / "src" / "01_schema.sql"
            orig_sql = sql_fp.read_text(encoding="utf-8")
            sql_fp.write_text("CREATE TABLE bad_tbl (id INT AUTO_INCREMENT PRIMARY KEY);\n", encoding="utf-8")

            r_fail = _run_py(PRACTICUM, "build", "--dir", str(ws), "--encoding", "both", "--json")
            self.assertNotEqual(r_fail.returncode, 0)
            fail_data = json.loads(r_fail.stdout)
            self.assertFalse(fail_data["ok"])
            self.assertFalse((ws / BUILD_MANIFEST_NAME).exists())
            sm = load_stage_manifest_strict(ws / STAGE_MANIFEST_FILENAME)
            self.assertIs(sm.status, Status.PASS)
            assert sm.data is not None
            self.assertIn("diagrams", sm.data["stages"])
            self.assertIn("tables", sm.data["stages"])

            # Fix SQL and retry full build.
            sql_fp.write_text(orig_sql, encoding="utf-8")
            r_ok = _run_py(PRACTICUM, "build", "--dir", str(ws), "--encoding", "both", "--json")
            self.assertEqual(r_ok.returncode, 0, f"{r_ok.stdout}\n{r_ok.stderr}")
            ok_data = json.loads(r_ok.stdout)
            self.assertTrue(ok_data["ok"])
            self.assertEqual(ok_data["transaction_state"], TransactionState.COMMITTED.value)
            self.assertTrue((ws / BUILD_MANIFEST_NAME).is_file())

    # T74 (P1-03/04): Stage manifest keeps user-edit CONFLICT, rejects CORRUPT, excluded from src_hashes
    def test_t74_stage_manifest_protection_and_corrupt_rejection(self) -> None:
        with tempfile.TemporaryDirectory(prefix="reg_t74_") as tmp:
            ws = Path(tmp) / "ws"
            _init_sample(ws)
            r1 = _run_py(PRACTICUM, "build", "--dir", str(ws), "--only", "ppt", "--json")
            self.assertEqual(r1.returncode, 0, f"{r1.stdout}\n{r1.stderr}")

            manifest, _ = load_practicum_manifest_strict(ws)
            self.assertNotIn(STAGE_MANIFEST_FILENAME, collect_src_hashes(ws, manifest["paths"]))

            # User manually edits ppt/defense.pptx -> rebuild must report CONFLICT & preserve bytes.
            pptx_fp = ws / "ppt" / "defense.pptx"
            tampered = pptx_fp.read_bytes() + b"MANUAL-EDIT"
            pptx_fp.write_bytes(tampered)
            r_conflict = _run_py(PRACTICUM, "build", "--dir", str(ws), "--only", "ppt", "--json")
            self.assertNotEqual(r_conflict.returncode, 0)
            c_data = json.loads(r_conflict.stdout)
            self.assertEqual(c_data["status"], Status.CONFLICT.value)
            self.assertEqual(pptx_fp.read_bytes(), tampered)

            # Corrupt stage manifest -> build refuses with CORRUPT without overwriting.
            sm_fp = ws / STAGE_MANIFEST_FILENAME
            bad_bytes = b"{not valid json"
            sm_fp.write_bytes(bad_bytes)
            r_corrupt = _run_py(PRACTICUM, "build", "--dir", str(ws), "--only", "diagrams", "--json")
            self.assertNotEqual(r_corrupt.returncode, 0)
            self.assertEqual(json.loads(r_corrupt.stdout)["status"], Status.CORRUPT.value)
            self.assertEqual(sm_fp.read_bytes(), bad_bytes)

    # T75 (P1-05): build --only ppt passes --workspace, beats CWD shadow image
    def test_t75_build_ppt_passes_workspace_beats_cwd_shadow_image(self) -> None:
        with tempfile.TemporaryDirectory(prefix="reg_t75_") as tmp:
            ws = Path(tmp) / "ws"
            cwd_dir = Path(tmp) / "cwd_shadow"
            cwd_dir.mkdir(parents=True)
            _init_sample(ws)

            ws_png = _make_solid_png(64, 64, (220, 20, 20))
            cwd_png = _make_solid_png(128, 128, (20, 20, 220))
            (ws / "deck_fig.png").write_bytes(ws_png)
            (cwd_dir / "deck_fig.png").write_bytes(cwd_png)

            deck_fp = ws / "ppt" / "deck.json"
            deck = json.loads(deck_fp.read_text(encoding="utf-8"))
            deck["slides"].append(
                {
                    "type": "two_col",
                    "title": "资源解析校验",
                    "bullets": ["确保优先使用工作区图片。"],
                    "image": "deck_fig.png",
                    "notes": "核验工作区图片解析。",
                }
            )
            deck_fp.write_text(json.dumps(deck, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

            r = _run_py(PRACTICUM, "build", "--dir", str(ws), "--only", "ppt", "--json", cwd=cwd_dir)
            self.assertEqual(r.returncode, 0, f"{r.stdout}\n{r.stderr}")
            media = _extract_embedded_pngs(ws / "ppt" / "defense.pptx")
            self.assertIn(ws_png, media)
            self.assertNotIn(cwd_png, media)

    # T76 (P1-05): Missing image in workspace never falls back to CWD
    def test_t76_build_ppt_workspace_missing_image_never_falls_back_to_cwd(self) -> None:
        with tempfile.TemporaryDirectory(prefix="reg_t76_") as tmp:
            ws = Path(tmp) / "ws"
            cwd_dir = Path(tmp) / "cwd_only"
            cwd_dir.mkdir(parents=True)
            _init_sample(ws)

            (cwd_dir / "only_in_cwd.png").write_bytes(_make_solid_png(64, 64, (20, 180, 20)))
            deck_fp = ws / "ppt" / "deck.json"
            deck = json.loads(deck_fp.read_text(encoding="utf-8"))
            deck["slides"].append(
                {
                    "type": "two_col",
                    "title": "缺失图片校验",
                    "bullets": ["不应回退读取进程工作目录文件。"],
                    "image": "only_in_cwd.png",
                    "notes": "缺失图片应报错。",
                }
            )
            deck_fp.write_text(json.dumps(deck, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

            r = _run_py(PRACTICUM, "build", "--dir", str(ws), "--only", "ppt", "--json", cwd=cwd_dir)
            self.assertNotEqual(r.returncode, 0)
            payload = json.loads(r.stdout)
            self.assertEqual(payload["status"], Status.FAIL.value)
            out = "\n".join(s.get("output", "") for s in payload["stages"])
            self.assertIn("only_in_cwd.png", out)
            self.assertNotIn("Unknown slide type", out)

    # T77 (P1-05): extract_ppt_image_deps and resolve_ppt_asset agree regardless of CWD
    def test_t77_extract_ppt_image_deps_and_resolve_ppt_asset_agree_on_path(self) -> None:
        with tempfile.TemporaryDirectory(prefix="reg_t77_") as tmp:
            ws = Path(tmp) / "ws"
            cwd_dir = Path(tmp) / "cwd_other"
            cwd_dir.mkdir(parents=True)
            _init_sample(ws)

            (ws / "shared_name.png").write_bytes(_make_solid_png(32, 32, (200, 100, 0)))
            (cwd_dir / "shared_name.png").write_bytes(_make_solid_png(64, 64, (0, 100, 200)))
            deck_fp = ws / "ppt" / "deck.json"
            deck = json.loads(deck_fp.read_text(encoding="utf-8"))
            deck["slides"].append({"type": "two_col", "title": "同源", "bullets": ["ok"], "image": "shared_name.png"})
            deck_fp.write_text(json.dumps(deck, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

            old_cwd = Path.cwd()
            try:
                os.chdir(cwd_dir)
                resolved = resolve_ppt_asset(ws, deck_fp, "shared_name.png")
                deps = extract_ppt_image_deps(ws, deck_fp)
            finally:
                os.chdir(old_cwd)

            self.assertEqual(resolved.resolve(), (ws / "shared_name.png").resolve())
            self.assertIn("shared_name.png", deps.deps)
            self.assertTrue(deps.ok, deps.missing)

    # T78 (P2-06): Unmanaged file in backup dir after manifest commit -> COMMITTED_WITH_BACKUP
    def test_t78_unmanaged_file_in_backup_reports_committed_with_backup(self) -> None:
        with tempfile.TemporaryDirectory(prefix="reg_t78_") as tmp:
            ws = Path(tmp) / "ws"
            _init_and_build_sample(ws)
            manifest, _ = load_practicum_manifest_strict(ws)
            bid = new_build_id("t78")

            commit = stage_deliverables(
                ws,
                manifest["paths"],
                build_id=bid,
                oracle_cfg=manifest["oracle"],
                report_cfg=manifest["report"],
                ppt_cfg=manifest["ppt"],
            )
            self.assertEqual(commit.stage["status"], Status.PASS.value, commit.stage)

            def _blocked_cleanup() -> None:
                raise WorkspaceSecurityError("unmanaged file retained in backup")

            with mock.patch.object(commit, "finalize_cleanup", side_effect=_blocked_cleanup):
                ok, msg = commit_deliverables_and_manifest(
                    commit,
                    lambda: build_manifest_payload(
                        ws,
                        manifest["paths"],
                        manifest["oracle"],
                        build_id=bid,
                        encoding_mode="both",
                        stages=[commit.stage],
                    ),
                    ws / BUILD_MANIFEST_NAME,
                )

            self.assertTrue(ok, msg)
            self.assertIs(commit.transaction_state, TransactionState.COMMITTED_WITH_BACKUP)
            self.assertEqual(commit.backup_retained, commit.prev_dir)
            self.assertIn("retained backup", msg.lower())
            bm = json.loads((ws / BUILD_MANIFEST_NAME).read_text(encoding="utf-8"))
            self.assertEqual(bm["build_id"], bid)

    # T79 (P2-07): Unreferenced report/_unrelated.typ does not block release; included one does
    def test_t79_unreferenced_draft_typ_does_not_block_release(self) -> None:
        with tempfile.TemporaryDirectory(prefix="reg_t79_") as tmp:
            ws = Path(tmp) / "ws"
            _init_and_build_sample(ws)
            draft_fp = ws / "report" / "_unrelated.typ"
            draft_fp.write_text("草稿占位：{{待填写}}  姓名 · 班级 / 学号\n", encoding="utf-8")

            manifest, manifest_res = load_practicum_manifest_strict(ws)
            qa_pass = {"stage": "qa", "status": "PASS", "details": {"dfd_levels": [0, 1, 2]}}

            rel_unlinked = check_release_completeness(
                ws, manifest["paths"], manifest_res, qa_pass, submission_mode="sample"
            )
            self.assertEqual((rel_unlinked.get("details") or {}).get("unfilled_fields"), [])
            self.assertTrue((rel_unlinked.get("details") or {}).get("unrelated_template_info"))

            # Including it from report.typ must immediately block release.
            main_typ = ws / "report" / "report.typ"
            main_typ.write_text(
                main_typ.read_text(encoding="utf-8") + '\n#include "_unrelated.typ"\n',
                encoding="utf-8",
            )
            rel_linked = check_release_completeness(
                ws, manifest["paths"], manifest_res, qa_pass, submission_mode="sample"
            )
            self.assertEqual(rel_linked["status"], Status.FAIL.value, rel_linked)
            self.assertTrue((rel_linked.get("details") or {}).get("unfilled_fields"))

    # T80 (P2-08): Tri-state submission.mode precedence across init / check / ppt / release
    def test_t80_submission_mode_tri_state_end_to_end(self) -> None:
        with tempfile.TemporaryDirectory(prefix="reg_t80_") as tmp:
            ws_clean = Path(tmp) / "clean"
            r_clean = _run_py(PRACTICUM, "init", "--title", "正式课题", "--out", str(ws_clean), "--json")
            self.assertEqual(r_clean.returncode, 0, r_clean.stderr)
            pm_clean = json.loads((ws_clean / "practicum.json").read_text(encoding="utf-8"))
            self.assertEqual(pm_clean["submission"]["mode"], "identified")

            ws_sample = Path(tmp) / "sample"
            _init_and_build_sample(ws_sample)
            pm_sample = json.loads((ws_sample / "practicum.json").read_text(encoding="utf-8"))
            self.assertEqual(pm_sample["submission"]["mode"], "sample")

            # Precedence checks
            self.assertEqual(resolve_submission_mode("identified", True, {"submission": {"mode": "sample"}, "anonymous_submission": True}), "identified")
            self.assertEqual(resolve_submission_mode(None, True, {"submission": {"mode": "identified"}}), "anonymous")
            self.assertEqual(resolve_submission_mode(None, False, {"submission": {"mode": "sample"}, "anonymous_submission": True}), "sample")
            self.assertEqual(resolve_submission_mode(None, False, {"anonymous_submission": True}), "anonymous")
            self.assertEqual(resolve_submission_mode(None, False, {}), "identified")

            manifest, manifest_res = load_practicum_manifest_strict(ws_sample)
            qa_pass = {"stage": "qa", "status": "PASS", "details": {"dfd_levels": [0, 1, 2]}}

            # sample mode allows explicit sample identity markers
            ppt_sample = check_ppt(ws_sample, manifest["paths"], manifest["ppt"], strict=True, profile="release", submission_mode="sample")
            self.assertEqual(ppt_sample["status"], Status.PASS.value, ppt_sample)
            rel_sample = check_release_completeness(ws_sample, manifest["paths"], manifest_res, qa_pass, submission_mode="sample")
            self.assertEqual((rel_sample.get("details") or {}).get("unfilled_fields"), [])

            # identified mode blocks unreplaced sample identity markers in both PPT and report
            ppt_id = check_ppt(ws_sample, manifest["paths"], manifest["ppt"], strict=True, profile="release", submission_mode="identified")
            self.assertEqual(ppt_id["status"], Status.FAIL.value, ppt_id)
            self.assertIn("sample_identity_not_replaced", ppt_id.get("output", ""))
            rel_id = check_release_completeness(ws_sample, manifest["paths"], manifest_res, qa_pass, submission_mode="identified")
            self.assertEqual(rel_id["status"], Status.FAIL.value, rel_id)
            self.assertTrue((rel_id.get("details") or {}).get("unfilled_fields"))

            # CLI --submission-mode identified overrides practicum.json submission.mode=sample
            r_cli = _run_py(PRACTICUM, "check", "--dir", str(ws_sample), "--profile", "release", "--submission-mode", "identified", "--json")
            self.assertNotEqual(r_cli.returncode, 0)
            cli_data = json.loads(r_cli.stdout)
            self.assertEqual(cli_data["submission_mode"], "identified")
            ppt_cli = next(s for s in cli_data["stages"] if s["stage"] == "ppt")
            self.assertEqual(ppt_cli["status"], Status.FAIL.value)

    # T81: Complete real-world student lifecycle journey
    def test_t81_full_real_world_lifecycle_journey(self) -> None:
        with tempfile.TemporaryDirectory(prefix="reg_t81_") as tmp:
            ws = Path(tmp) / "student_ws"
            # 1. init
            _init_sample(ws)
            # 2. --only diagrams
            r_diag = _run_py(PRACTICUM, "build", "--dir", str(ws), "--only", "diagrams", "--json")
            self.assertEqual(r_diag.returncode, 0, f"{r_diag.stdout}\n{r_diag.stderr}")
            self.assertFalse((ws / BUILD_MANIFEST_NAME).exists())
            # 3. Edit DD
            dd_fp = ws / "specs" / "dd.json"
            dd = json.loads(dd_fp.read_text(encoding="utf-8"))
            if dd.get("data_items"):
                dd["data_items"][0]["description"] = "用户修订后的字段说明"
            dd_fp.write_text(json.dumps(dd, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            # 4. --only ppt
            r_ppt = _run_py(PRACTICUM, "build", "--dir", str(ws), "--only", "ppt", "--json")
            self.assertEqual(r_ppt.returncode, 0, f"{r_ppt.stdout}\n{r_ppt.stderr}")
            self.assertFalse((ws / BUILD_MANIFEST_NAME).exists())
            # 5. Break SQL -> full build fails
            sql_fp = ws / "sql" / "src" / "01_schema.sql"
            orig_sql = sql_fp.read_text(encoding="utf-8")
            sql_fp.write_text("CREATE TABLE broken (id INT AUTO_INCREMENT);\n", encoding="utf-8")
            r_bad = _run_py(PRACTICUM, "build", "--dir", str(ws), "--encoding", "both", "--json")
            self.assertNotEqual(r_bad.returncode, 0)
            self.assertFalse((ws / BUILD_MANIFEST_NAME).exists())
            # 6. Fix SQL -> full build succeeds
            sql_fp.write_text(orig_sql, encoding="utf-8")
            r_good = _run_py(PRACTICUM, "build", "--dir", str(ws), "--encoding", "both", "--json")
            self.assertEqual(r_good.returncode, 0, f"{r_good.stdout}\n{r_good.stderr}")
            good_data = json.loads(r_good.stdout)
            self.assertEqual(good_data["transaction_state"], TransactionState.COMMITTED.value)
            self.assertTrue((ws / BUILD_MANIFEST_NAME).is_file())
            # 7. Manual edit PPT -> rebuild reports CONFLICT and preserves manual bytes
            pptx_fp = ws / "ppt" / "defense.pptx"
            manual_bytes = pptx_fp.read_bytes() + b"STUDENT-MANUAL-POLISH"
            pptx_fp.write_bytes(manual_bytes)
            r_conf = _run_py(PRACTICUM, "build", "--dir", str(ws), "--encoding", "both", "--json")
            self.assertNotEqual(r_conf.returncode, 0)
            conf_data = json.loads(r_conf.stdout)
            self.assertEqual(conf_data["status"], Status.CONFLICT.value)
            self.assertEqual(pptx_fp.read_bytes(), manual_bytes)


if __name__ == "__main__":
    unittest.main(verbosity=2)
