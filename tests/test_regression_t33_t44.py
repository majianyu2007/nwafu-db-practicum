#!/usr/bin/env python3
"""v1.1 Combined-Failure Regression Test Suite: T33 through T44.

Verifies all 6 fixes from the external 8.6/10 review (2 P0 + 2 P1 + 2 P2):
  - T33 (P0-01): Brand-new workspace manually placed ppt/defense.pptx is NEVER deleted.
  - T34 (P0-01): User-modified ppt/defense.pptx (hash mismatch) is preserved with conflict notice.
  - T35 (P0-02): SQL failure + deleted ppt/deck.json -> previous 交付成品/ byte-for-byte unchanged.
  - T36 (P1-03): Deleting all sql/src/ -> historical sql/dist/ is NOT reused/re-certified.
  - T37 (P1-04): Stray sql/dist/UTF8/obsolete.sql never enters 交付成品/ and is flagged by check.
  - T38 (P1-04): Unregistered file dropped into 交付成品/ fails exact M == D check.
  - T39 (P2-05): specs/tfd_bundle.json with TFD-SINGLE-EXIT is caught by check QA.
  - T40 (P2-05): Valid specs/tfd_bundle.json satisfies release TFD requirement (works without Typst).
  - T41 (P2-06): build --only diagrams with specs/dfd_bundle.json updates manifest; build --only deliverables succeeds.
  - T42 (P0-02): Multi-stage concurrent failures preserve previous 交付成品/ byte-for-byte.
  - T43 (cfg): Changing course.yaml (via NWAFU_COURSE_CONFIG) marks build STALE via course_config_sha256.
  - T44 (P0-01): Missing/corrupt build_manifest.json preserves ALL historical files on disk and never re-certifies them.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SKILL_ROOT = Path(__file__).resolve().parent.parent
PRACTICUM = SKILL_ROOT / "scripts" / "practicum.py"
CHECK_ART = SKILL_ROOT / "scripts" / "qa" / "check_artifacts.py"

if str(SKILL_ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(SKILL_ROOT / "scripts"))

from core.lifecycle import (  # noqa: E402
    can_safely_remove_generated,
    discover_diagram_specs,
)


def _run_py(
    script: Path,
    *args: str,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(script), *args],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        check=False,
    )


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _snapshot_tree_hashes(directory: Path) -> dict[str, str]:
    """Map relative POSIX paths to SHA-256 hex digests for every regular file under ``directory``."""
    snap: dict[str, str] = {}
    if not directory.is_dir():
        return snap
    for p in sorted(directory.rglob("*")):
        if p.is_file():
            rel = p.relative_to(directory).as_posix()
            snap[rel] = _sha256_bytes(p.read_bytes())
    return snap


def _env_without_typst() -> dict[str, str]:
    env = dict(os.environ)
    kept: list[str] = []
    for raw_dir in env.get("PATH", "").split(os.pathsep):
        if not raw_dir:
            continue
        d = Path(raw_dir)
        if (d / "typst").exists() or (d / "typst.exe").exists():
            continue
        kept.append(raw_dir)
    env["PATH"] = os.pathsep.join(kept)
    return env


def _convert_tfd_dir_to_bundle(ws: Path, *, break_single_exit: bool = False) -> Path:
    """Replace specs/tfd/*.json with a single specs/tfd_bundle.json."""
    tfd_dir = ws / "specs" / "tfd"
    files = sorted(tfd_dir.glob("*.json"))
    pages = [json.loads(f.read_text(encoding="utf-8")) for f in files]
    if break_single_exit:
        # Remove outgoing branches from a decision diamond or add a dead-end decision node.
        pg = pages[0]
        role_id = pg["roles"][0]["id"]
        pg["nodes"].append(
            {
                "id": "D_BAD_SINGLE",
                "type": "decision",
                "role": role_id,
                "name": "单出口判断",
            }
        )
        pg["flows"].append(
            {
                "id": "F_BAD_ONLY_ONE",
                "from": "D_BAD_SINGLE",
                "to": pg["nodes"][0]["id"],
                "label": "仅此一支",
            }
        )
    bundle_path = ws / "specs" / "tfd_bundle.json"
    bundle_path.write_text(
        json.dumps({"title": "TFD Bundle", "pages": pages}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    for f in files:
        f.unlink()
    return bundle_path


def _convert_dfd_dir_to_bundle(ws: Path) -> Path:
    """Replace specs/dfd/*.json with a single specs/dfd_bundle.json."""
    dfd_dir = ws / "specs" / "dfd"
    files = sorted(dfd_dir.glob("*.json"))
    # Order L0 -> L1 -> L2 so Edraw multi-page output matches expected order.
    def _sort_key(p: Path) -> tuple[int, str]:
        s = p.stem.lower()
        if "l0" in s:
            return (0, s)
        if "l1" in s:
            return (1, s)
        return (2, s)

    pages = [json.loads(f.read_text(encoding="utf-8")) for f in sorted(files, key=_sort_key)]
    bundle_path = ws / "specs" / "dfd_bundle.json"
    bundle_path.write_text(
        json.dumps({"title": "DFD Bundle", "pages": pages}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    for f in files:
        f.unlink()
    return bundle_path


class TestRegressionT33ToT44(unittest.TestCase):
    def _init_sample(self, ws: Path, *, env: dict[str, str] | None = None) -> None:
        r_init = _run_py(
            PRACTICUM,
            "init",
            "--title",
            "玩具进销存管理系统",
            "--out",
            str(ws),
            "--with-sample",
            "--json",
            env=env,
        )
        self.assertEqual(r_init.returncode, 0, r_init.stderr or r_init.stdout)

    def _init_and_build_sample(self, ws: Path, *, encoding: str = "both", env: dict[str, str] | None = None) -> dict:
        self._init_sample(ws, env=env)
        r_build = _run_py(PRACTICUM, "build", "--dir", str(ws), "--encoding", encoding, "--json", env=env)
        self.assertEqual(r_build.returncode, 0, r_build.stderr or r_build.stdout)
        return json.loads(r_build.stdout)

    # T33 (P0-01): Brand-new workspace manually placed ppt/defense.pptx must NEVER be deleted
    def test_t33_fresh_workspace_manual_pptx_preserved(self) -> None:
        with tempfile.TemporaryDirectory(prefix="reg_t33_") as tmp:
            ws = Path(tmp) / "ws"
            r_init = _run_py(PRACTICUM, "init", "--title", "手工PPT保护", "--out", str(ws), "--json")
            self.assertEqual(r_init.returncode, 0, r_init.stderr or r_init.stdout)

            manual_pptx = ws / "ppt" / "defense.pptx"
            payload = b"USER-MANUAL-PPTX-BYTES-T33"
            manual_pptx.write_bytes(payload)

            # Direct lifecycle guard check
            self.assertFalse(can_safely_remove_generated(ws, "ppt/defense.pptx", ws / "build_manifest.json"))

            # Both --only ppt and full build must preserve it
            r_ppt = _run_py(PRACTICUM, "build", "--dir", str(ws), "--only", "ppt", "--json")
            self.assertEqual(r_ppt.returncode, 0, r_ppt.stderr or r_ppt.stdout)
            self.assertTrue(manual_pptx.is_file())
            self.assertEqual(manual_pptx.read_bytes(), payload)

            r_all = _run_py(PRACTICUM, "build", "--dir", str(ws), "--encoding", "both", "--json")
            self.assertEqual(r_all.returncode, 0, r_all.stderr or r_all.stdout)
            self.assertTrue(manual_pptx.is_file())
            self.assertEqual(manual_pptx.read_bytes(), payload)
            self.assertFalse((ws / "交付成品" / "04-论文与汇报" / "答辩PPT.pptx").exists())

            ppt_st = next(s for s in json.loads(r_all.stdout)["stages"] if s["stage"] == "ppt")
            self.assertEqual(ppt_st["status"], "SKIPPED")
            self.assertTrue((ppt_st.get("details") or {}).get("preserved_untracked"))

    # T34 (P0-01): User-modified ppt/defense.pptx (hash mismatch) must be preserved + conflict reported
    def test_t34_user_modified_pptx_preserved_with_conflict(self) -> None:
        with tempfile.TemporaryDirectory(prefix="reg_t34_") as tmp:
            ws = Path(tmp) / "ws"
            self._init_and_build_sample(ws)

            pptx = ws / "ppt" / "defense.pptx"
            self.assertTrue(pptx.is_file())
            tampered = pptx.read_bytes() + b"-USER-HAND-EDITED-SLIDE"
            pptx.write_bytes(tampered)
            (ws / "ppt" / "deck.json").unlink()

            # Direct lifecycle guard check
            self.assertFalse(can_safely_remove_generated(ws, "ppt/defense.pptx", ws / "build_manifest.json"))

            r_ppt = _run_py(PRACTICUM, "build", "--dir", str(ws), "--only", "ppt", "--json")
            self.assertEqual(r_ppt.returncode, 0, r_ppt.stderr or r_ppt.stdout)
            self.assertTrue(pptx.is_file())
            self.assertEqual(pptx.read_bytes(), tampered)

            ppt_st = json.loads(r_ppt.stdout)["stages"][0]
            self.assertEqual(ppt_st["status"], "SKIPPED")
            conflicts = (ppt_st.get("details") or {}).get("preserved_conflicts") or []
            self.assertTrue(conflicts, f"Expected conflict notice in {ppt_st}")

            # Full build still preserves user-modified ppt/defense.pptx and does NOT certify it in 交付成品/
            r_all = _run_py(PRACTICUM, "build", "--dir", str(ws), "--encoding", "both", "--json")
            self.assertEqual(r_all.returncode, 0, r_all.stderr or r_all.stdout)
            self.assertTrue(pptx.is_file())
            self.assertEqual(pptx.read_bytes(), tampered)
            self.assertFalse((ws / "交付成品" / "04-论文与汇报" / "答辩PPT.pptx").exists())

    # T35 (P0-02): SQL failure + deleted ppt/deck.json -> previous 交付成品/ byte-for-byte unchanged
    def test_t35_sql_fail_plus_deleted_deck_preserves_deliverables_byte_for_byte(self) -> None:
        with tempfile.TemporaryDirectory(prefix="reg_t35_") as tmp:
            ws = Path(tmp) / "ws"
            self._init_and_build_sample(ws)
            deliv = ws / "交付成品"
            before_snap = _snapshot_tree_hashes(deliv)
            self.assertTrue(before_snap)

            # Break SQL (guaranteed Oracle validation/ordering error + MySQL syntax) AND delete ppt/deck.json simultaneously
            (ws / "sql" / "src" / "01_schema.sql").write_text(
                "CREATE TABLE broken_tbl (id INT AUTO_INCREMENT PRIMARY KEY) ENGINE=InnoDB;\n"
                "INSERT INTO Toy (ToyNo, ToyName, StockQty, SalePrice) VALUES ('T9', 'X', 1, 1.00);\n"
                "CREATE TABLE Toy (ToyNo VARCHAR2(10) PRIMARY KEY);\n",
                encoding="utf-8",
            )
            (ws / "ppt" / "deck.json").unlink()

            r_build = _run_py(PRACTICUM, "build", "--dir", str(ws), "--encoding", "both", "--json")
            self.assertNotEqual(r_build.returncode, 0, r_build.stdout + r_build.stderr)
            b_data = json.loads(r_build.stdout)
            sql_st = next(s for s in b_data["stages"] if s["stage"] == "sql")
            self.assertEqual(sql_st["status"], "FAIL", sql_st)
            deliv_st = next(s for s in b_data["stages"] if s["stage"] == "deliverables")
            self.assertEqual(deliv_st["status"], "SKIPPED", deliv_st)
            after_snap = _snapshot_tree_hashes(deliv)
            self.assertEqual(after_snap, before_snap, "交付成品/ MUST be byte-for-byte unchanged on build failure!")
            self.assertEqual(len(after_snap), len(before_snap))

    # T36 (P1-03): Deleting all sql/src/ must NEVER reuse/re-certify historical sql/dist/
    def test_t36_deleted_all_sql_src_never_reuses_old_dist(self) -> None:
        with tempfile.TemporaryDirectory(prefix="reg_t36_") as tmp:
            ws = Path(tmp) / "ws"
            self._init_and_build_sample(ws)
            self.assertTrue(list((ws / "交付成品" / "03-Oracle实施").rglob("*.sql")))

            for sql_f in (ws / "sql" / "src").rglob("*.sql"):
                sql_f.unlink()

            r_build = _run_py(PRACTICUM, "build", "--dir", str(ws), "--encoding", "both", "--json")
            self.assertEqual(r_build.returncode, 0, r_build.stderr or r_build.stdout)
            b_data = json.loads(r_build.stdout)
            sql_st = next(s for s in b_data["stages"] if s["stage"] == "sql")
            self.assertEqual(sql_st["status"], "SKIPPED")

            # Old sql/dist/ must be cleaned (all 5 P0-01 conditions satisfied) and NOT in 交付成品/
            self.assertEqual(list((ws / "sql" / "dist").rglob("*.sql")), [])
            self.assertEqual(list((ws / "交付成品" / "03-Oracle实施").rglob("*.sql")) if (ws / "交付成品" / "03-Oracle实施").exists() else [], [])

            bm = json.loads((ws / "build_manifest.json").read_text(encoding="utf-8"))
            bm_paths = {d["path"] for d in bm.get("dist_files") or []}
            self.assertFalse(any(p.startswith("sql/dist/") for p in bm_paths))
            self.assertFalse(any(p.startswith("交付成品/03-Oracle实施/") for p in bm_paths))

            # check --profile release --strict MUST FAIL (INCOMPLETE, never PASS)
            r_chk = _run_py(PRACTICUM, "check", "--dir", str(ws), "--profile", "release", "--strict", "--json")
            self.assertNotEqual(r_chk.returncode, 0)
            chk_data = json.loads(r_chk.stdout)
            self.assertFalse(chk_data["ok"])
            self.assertNotEqual(chk_data["status"], "PASS")
            oracle_st = next(s for s in chk_data["stages"] if s["stage"] == "oracle")
            self.assertEqual(oracle_st["status"], "INCOMPLETE")

    # T37 (P1-04): Stray sql/dist/UTF8/obsolete.sql must never enter 交付成品/ and must be flagged by check
    def test_t37_stray_obsolete_sql_blocked_from_deliverables_and_flagged(self) -> None:
        with tempfile.TemporaryDirectory(prefix="reg_t37_") as tmp:
            ws = Path(tmp) / "ws"
            self._init_and_build_sample(ws)

            obsolete = ws / "sql" / "dist" / "UTF8" / "obsolete.sql"
            obsolete.write_text("-- stray obsolete sql\nSELECT 1 FROM dual;\n", encoding="utf-8")

            # Refresh deliverables only -> strictly manifest-driven, obsolete.sql excluded!
            r_deliv = _run_py(PRACTICUM, "build", "--dir", str(ws), "--only", "deliverables", "--json")
            self.assertEqual(r_deliv.returncode, 0, r_deliv.stderr or r_deliv.stdout)
            self.assertFalse((ws / "交付成品" / "03-Oracle实施" / "UTF8" / "obsolete.sql").exists())

            # Full build also never copies obsolete.sql into 交付成品/
            r_all = _run_py(PRACTICUM, "build", "--dir", str(ws), "--encoding", "both", "--json")
            self.assertEqual(r_all.returncode, 0, r_all.stderr or r_all.stdout)
            self.assertFalse((ws / "交付成品" / "03-Oracle实施" / "UTF8" / "obsolete.sql").exists())

            # Re-drop obsolete.sql and verify `check` detects SQL-DIST-UNREGISTERED
            obsolete.write_text("-- stray obsolete sql\nSELECT 1 FROM dual;\n", encoding="utf-8")
            r_chk = _run_py(PRACTICUM, "check", "--dir", str(ws), "--profile", "draft", "--json")
            self.assertNotEqual(r_chk.returncode, 0)
            d_chk = json.loads(r_chk.stdout)
            self.assertFalse(d_chk["ok"])
            int_st = next(s for s in d_chk["stages"] if s["stage"] == "artifact_integrity")
            self.assertEqual(int_st["status"], "MODIFIED")
            codes = {i["code"] for i in (int_st.get("details") or {}).get("issues") or []}
            self.assertIn("SQL-DIST-UNREGISTERED", codes)

    # T38 (P1-04): Exact set equality M == D catches unregistered file dropped into 交付成品/
    def test_t38_unregistered_file_in_deliverables_fails_exact_equality(self) -> None:
        with tempfile.TemporaryDirectory(prefix="reg_t38_") as tmp:
            ws = Path(tmp) / "ws"
            self._init_and_build_sample(ws)

            stray = ws / "交付成品" / "03-Oracle实施" / "UTF8" / "unregistered_extra.sql"
            stray.write_text("-- manually dropped\n", encoding="utf-8")

            for profile in ("draft", "release"):
                r_chk = _run_py(PRACTICUM, "check", "--dir", str(ws), "--profile", profile, "--json")
                self.assertNotEqual(r_chk.returncode, 0, f"profile={profile} should fail on unregistered deliverable")
                data = json.loads(r_chk.stdout)
                self.assertFalse(data["ok"])
                int_st = next(s for s in data["stages"] if s["stage"] == "artifact_integrity")
                self.assertEqual(int_st["status"], "MODIFIED")
                codes = {i["code"] for i in (int_st.get("details") or {}).get("issues") or []}
                self.assertIn("DELIVERABLE-UNREGISTERED", codes)

    # T39 (P2-05): External specs/tfd_bundle.json is included in QA and catches TFD-SINGLE-EXIT
    def test_t39_tfd_bundle_included_in_qa_and_catches_single_exit(self) -> None:
        with tempfile.TemporaryDirectory(prefix="reg_t39_") as tmp:
            ws = Path(tmp) / "ws"
            self._init_sample(ws)
            bundle = _convert_tfd_dir_to_bundle(ws, break_single_exit=True)

            # Direct check_artifacts.py --tfd support
            r_qa_cli = _run_py(CHECK_ART, "--tfd", str(bundle), "--validate-schemas", "--json")
            self.assertNotEqual(r_qa_cli.returncode, 0)
            qa_payload = json.loads(r_qa_cli.stdout)
            codes = {i["code"] for i in qa_payload.get("issues") or []}
            self.assertIn("TFD-SINGLE-EXIT", codes)

            # Unified practicum check discovers specs/tfd_bundle.json automatically
            specs = discover_diagram_specs(ws)
            self.assertTrue(specs.tfd.uses_external_bundle)
            self.assertEqual(specs.tfd.external_bundle.resolve(), bundle.resolve())

            r_chk = _run_py(PRACTICUM, "check", "--dir", str(ws), "--profile", "draft", "--json")
            self.assertNotEqual(r_chk.returncode, 0)
            chk_data = json.loads(r_chk.stdout)
            qa_st = next(s for s in chk_data["stages"] if s["stage"] == "qa")
            self.assertEqual(qa_st["status"], "FAIL")
            self.assertIn("TFD-SINGLE-EXIT", qa_st.get("output", ""))

    # T40 (P2-05): Valid external specs/tfd_bundle.json satisfies release completeness (even without Typst)
    def test_t40_valid_tfd_bundle_satisfies_release_requirement_without_typst(self) -> None:
        env = _env_without_typst()
        with tempfile.TemporaryDirectory(prefix="reg_t40_") as tmp:
            ws = Path(tmp) / "ws"
            self._init_sample(ws, env=env)
            bundle = _convert_tfd_dir_to_bundle(ws, break_single_exit=False)
            self.assertTrue(bundle.is_file())
            self.assertEqual(list((ws / "specs" / "tfd").glob("*.json")), [])

            r_build = _run_py(PRACTICUM, "build", "--dir", str(ws), "--encoding", "both", "--json", env=env)
            self.assertEqual(r_build.returncode, 0, r_build.stderr or r_build.stdout)

            r_chk = _run_py(PRACTICUM, "check", "--dir", str(ws), "--profile", "release", "--strict", "--json", env=env)
            chk_data = json.loads(r_chk.stdout)
            qa_st = next(s for s in chk_data["stages"] if s["stage"] == "qa")
            self.assertEqual(qa_st["status"], "PASS", qa_st)
            self.assertIn("TFD", (qa_st.get("details") or {}).get("checked") or [])

            rel_st = next(s for s in chk_data["stages"] if s["stage"] == "release")
            missing = (rel_st.get("details") or {}).get("missing") or []
            self.assertFalse(any("TFD" in m for m in missing), f"TFD bundle should satisfy release: {missing}")

    # T41 (P2-06): build --only diagrams with specs/dfd_bundle.json updates manifest; --only deliverables passes
    def test_t41_dfd_bundle_only_diagrams_then_only_deliverables_succeeds(self) -> None:
        with tempfile.TemporaryDirectory(prefix="reg_t41_") as tmp:
            ws = Path(tmp) / "ws"
            self._init_and_build_sample(ws)

            bundle = _convert_dfd_dir_to_bundle(ws)
            specs = discover_diagram_specs(ws)
            self.assertTrue(specs.dfd.uses_external_bundle)
            self.assertEqual(specs.dfd.external_bundle.resolve(), bundle.resolve())

            r_diag = _run_py(PRACTICUM, "build", "--dir", str(ws), "--only", "diagrams", "--json")
            self.assertEqual(r_diag.returncode, 0, r_diag.stderr or r_diag.stdout)

            bm = json.loads((ws / "build_manifest.json").read_text(encoding="utf-8"))
            self.assertIn("specs/dfd_bundle.json", bm.get("src_hashes") or {})

            r_deliv = _run_py(PRACTICUM, "build", "--dir", str(ws), "--only", "deliverables", "--json")
            self.assertEqual(r_deliv.returncode, 0, r_deliv.stderr or r_deliv.stdout)
            deliv_data = json.loads(r_deliv.stdout)
            self.assertTrue(deliv_data["ok"], deliv_data)
            self.assertNotIn("Added since build", json.dumps(deliv_data, ensure_ascii=False))
            self.assertTrue((ws / "交付成品" / "01-需求分析" / "三层数据流程图.edx").is_file())

    # T42 (P0-02): Multi-stage concurrent failures preserve previous 交付成品/ byte-for-byte
    def test_t42_multistage_failures_preserve_deliverables_byte_for_byte(self) -> None:
        with tempfile.TemporaryDirectory(prefix="reg_t42_") as tmp:
            ws = Path(tmp) / "ws"
            self._init_and_build_sample(ws)
            deliv = ws / "交付成品"
            before_snap = _snapshot_tree_hashes(deliv)
            self.assertTrue(before_snap)

            # Fail diagrams, tables, sql, AND ppt all at once
            (ws / "specs" / "dd.json").write_text("{broken json", encoding="utf-8")
            (ws / "sql" / "src" / "01_schema.sql").write_text(
                "CREATE TABLE bad (id INT AUTO_INCREMENT PRIMARY KEY) ENGINE=InnoDB;\n",
                encoding="utf-8",
            )
            (ws / "ppt" / "deck.json").write_text("{bad deck", encoding="utf-8")
            (ws / "specs" / "er" / "er_global.json").write_text("{bad er", encoding="utf-8")

            r_build = _run_py(PRACTICUM, "build", "--dir", str(ws), "--encoding", "both", "--json")
            self.assertNotEqual(r_build.returncode, 0, r_build.stdout + r_build.stderr)
            b_data = json.loads(r_build.stdout)
            failed_names = {s["stage"] for s in b_data["stages"] if s["status"] == "FAIL"}
            self.assertTrue({"diagrams", "tables", "sql", "ppt"}.issubset(failed_names), b_data)
            after_snap = _snapshot_tree_hashes(deliv)
            self.assertEqual(after_snap, before_snap, "交付成品/ MUST be byte-for-byte unchanged on multi-stage failure!")
            self.assertEqual(len(after_snap), len(before_snap))

    # T43: Changing course.yaml (via NWAFU_COURSE_CONFIG) marks build STALE via course_config_sha256
    def test_t43_course_yaml_change_triggers_stale(self) -> None:
        with tempfile.TemporaryDirectory(prefix="reg_t43_") as tmp:
            cfg_path = Path(tmp) / "course.yaml"
            base_yaml = (SKILL_ROOT / "config" / "course.yaml").read_text(encoding="utf-8")
            cfg_path.write_text(base_yaml, encoding="utf-8")
            env = dict(os.environ)
            env["NWAFU_COURSE_CONFIG"] = str(cfg_path)

            ws = Path(tmp) / "ws"
            self._init_and_build_sample(ws, env=env)
            bm = json.loads((ws / "build_manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(
                bm.get("course_config_sha256"),
                _sha256_bytes(cfg_path.read_bytes()),
            )

            # Mutate course.yaml (e.g., rows_per_table.min 10 -> 15)
            mutated = base_yaml.replace("min: 10", "min: 15", 1)
            self.assertNotEqual(mutated, base_yaml)
            cfg_path.write_text(mutated, encoding="utf-8")

            r_chk = _run_py(PRACTICUM, "check", "--dir", str(ws), "--profile", "draft", "--strict", "--json", env=env)
            self.assertNotEqual(r_chk.returncode, 0)
            d_chk = json.loads(r_chk.stdout)
            fresh = next(s for s in d_chk["stages"] if s["stage"] == "freshness")
            self.assertEqual(fresh["status"], "STALE")
            self.assertTrue((fresh.get("details") or {}).get("course_config_changed"))

            # --only deliverables also refuses when course.yaml changed
            r_deliv = _run_py(PRACTICUM, "build", "--dir", str(ws), "--only", "deliverables", "--json", env=env)
            self.assertNotEqual(r_deliv.returncode, 0)
            self.assertEqual(json.loads(r_deliv.stdout)["status"], "STALE")

    # T44 (P0-01): Missing or corrupt build_manifest.json preserves ALL unknown historical files
    def test_t44_missing_or_corrupt_manifest_preserves_all_historical_files(self) -> None:
        for mode in ("missing", "corrupt"):
            with self.subTest(manifest_mode=mode):
                with tempfile.TemporaryDirectory(prefix=f"reg_t44_{mode}_") as tmp:
                    ws = Path(tmp) / "ws"
                    self._init_and_build_sample(ws)

                    pptx = ws / "ppt" / "defense.pptx"
                    report_pdf = ws / "report" / "report.pdf"
                    if not report_pdf.is_file():
                        report_pdf.write_bytes(b"%PDF-1.4\nhistorical-t44\n")
                    pptx_bytes = pptx.read_bytes()
                    pdf_bytes = report_pdf.read_bytes()
                    sql_dist_before = _snapshot_tree_hashes(ws / "sql" / "dist")
                    self.assertTrue(sql_dist_before)

                    bm_path = ws / "build_manifest.json"
                    if mode == "missing":
                        bm_path.unlink()
                    else:
                        bm_path.write_text("{corrupt manifest json", encoding="utf-8")

                    # Delete sources
                    (ws / "ppt" / "deck.json").unlink()
                    for typ_f in (ws / "report").glob("*.typ"):
                        typ_f.unlink()
                    for sql_f in (ws / "sql" / "src").rglob("*.sql"):
                        sql_f.unlink()

                    self.assertFalse(can_safely_remove_generated(ws, "ppt/defense.pptx", bm_path))
                    self.assertFalse(can_safely_remove_generated(ws, "report/report.pdf", bm_path))

                    deliv_before = _snapshot_tree_hashes(ws / "交付成品")
                    r_build = _run_py(PRACTICUM, "build", "--dir", str(ws), "--encoding", "both", "--json")
                    # v1.2 P0-01/P0-02 (T48): missing/corrupt build_manifest.json must fail with CONFLICT
                    # and NEVER overwrite existing generated files or replace 交付成品/.
                    self.assertNotEqual(r_build.returncode, 0, r_build.stderr or r_build.stdout)
                    payload = json.loads(r_build.stdout)
                    self.assertEqual(payload["status"], "CONFLICT", payload)

                    # ALL historical files and previous 交付成品/ must remain preserved byte-for-byte
                    self.assertTrue(pptx.is_file())
                    self.assertEqual(pptx.read_bytes(), pptx_bytes)
                    self.assertTrue(report_pdf.is_file())
                    self.assertEqual(report_pdf.read_bytes(), pdf_bytes)
                    self.assertEqual(_snapshot_tree_hashes(ws / "sql" / "dist"), sql_dist_before)
                    self.assertEqual(_snapshot_tree_hashes(ws / "交付成品"), deliv_before)
                    self.assertFalse(list(ws.glob(".staging_*")))


if __name__ == "__main__":
    unittest.main()
