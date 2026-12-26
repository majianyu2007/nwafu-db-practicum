"""Comprehensive unit tests for scripts/core/ infrastructure (Wave 1)."""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import zipfile
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from core import (
    MANAGED_MARKER,
    REQUIRED_RELEASE_SUBDIRS,
    Status,
    WorkspaceBuildLock,
    WorkspaceLockError,
    WorkspaceSecurityError,
    aggregate_status,
    build_artifact_entry,
    check_artifact_integrity,
    coerce_status,
    compute_course_config_sha256,
    discover_diagram_specs,
    ensure_utf8_stdio,
    ensure_within_workspace,
    find_unmanaged_entries,
    has_managed_marker,
    is_blocking,
    is_inside_deliverables,
    is_passing,
    load_course_config,
    load_manifest_strict,
    make_staging_dir,
    new_build_id,
    parse_course_yaml,
    read_text_utf8,
    resolve_stage_delivery_decision,
    run_utf8_subprocess,
    safe_remove_generated_for_stage,
    safe_rmtree,
    save_manifest_atomic,
    sha256_file,
    write_managed_marker,
    write_text_utf8,
    can_safely_remove_generated,
    DECISION_BLOCK_COMMIT,
    DECISION_DELIVER_FRESH,
    DECISION_DELIVER_IMPORTED,
    DECISION_SKIP_NO_DELIVERY,
)


def _create_valid_zip(path: Path, member_name: str = "content.xml", payload: bytes = b"<ok/>") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(member_name, payload)
    return path


def _create_corrupt_crc_zip(path: Path) -> Path:
    _create_valid_zip(path, "doc.xml", b"hello-world-zip-payload-1234567890")
    data = bytearray(path.read_bytes())
    # Flip a byte inside the compressed stream without updating CRC.
    mid = min(len(data) - 1, 35)
    data[mid] ^= 0xFF
    path.write_bytes(bytes(data))
    return path


class TestStatus(unittest.TestCase):
    def test_all_canonical_members_exist(self) -> None:
        expected = {
            "PASS",
            "FAIL",
            "SKIPPED",
            "STALE",
            "UNKNOWN",
            "INCOMPLETE",
            "MISSING",
            "CORRUPT",
            "MODIFIED",
        }
        self.assertEqual({s.value for s in Status}, expected)

    def test_aggregate_never_masks_failures_or_unknowns(self) -> None:
        self.assertEqual(aggregate_status([]), Status.UNKNOWN)
        self.assertEqual(aggregate_status([Status.PASS, Status.SKIPPED]), Status.PASS)
        self.assertEqual(aggregate_status([Status.SKIPPED]), Status.SKIPPED)
        self.assertEqual(aggregate_status([Status.SKIPPED], allow_all_skipped_pass=True), Status.PASS)
        for bad in (
            Status.FAIL,
            Status.STALE,
            Status.UNKNOWN,
            Status.INCOMPLETE,
            Status.MISSING,
            Status.CORRUPT,
            Status.MODIFIED,
        ):
            agg = aggregate_status([Status.PASS, bad, Status.SKIPPED])
            self.assertNotEqual(agg, Status.PASS, f"{bad} must not aggregate to PASS")
            self.assertTrue(is_blocking(agg))
            self.assertFalse(is_passing(agg))

    def test_severity_precedence_and_coerce(self) -> None:
        self.assertEqual(aggregate_status([Status.STALE, Status.MISSING, Status.CORRUPT]), Status.CORRUPT)
        self.assertEqual(aggregate_status([Status.UNKNOWN], fail_on_unknown=True), Status.FAIL)
        self.assertEqual(coerce_status("pass"), Status.PASS)
        with self.assertRaises(ValueError):
            coerce_status("TOTALLY_FAKE")


class TestIoUtils(unittest.TestCase):
    def test_ensure_utf8_stdio_reconfigures_cp1252_stream(self) -> None:
        buf = io.BytesIO()
        wrapper = io.TextIOWrapper(buf, encoding="cp1252", errors="strict")
        self.assertEqual(wrapper.encoding.lower(), "cp1252")
        ensure_utf8_stdio([wrapper])
        self.assertEqual(wrapper.encoding.lower(), "utf-8")
        self.assertEqual(wrapper.errors, "replace")
        wrapper.write("数据库综合实践-交付成品✓\n")
        wrapper.flush()
        self.assertIn("数据库综合实践", buf.getvalue().decode("utf-8"))

    def test_read_write_text_utf8_and_atomic(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "sub" / "notes.txt"
            content = "西北农林科技大学\n数据字典✓"
            write_text_utf8(p, content, atomic=True)
            self.assertEqual(read_text_utf8(p), content)

    def test_run_utf8_subprocess_sets_env_and_decodes_utf8(self) -> None:
        code = (
            "import os, sys; "
            "print(os.environ.get('PYTHONUTF8')); "
            "print(os.environ.get('PYTHONIOENCODING')); "
            "print('中文输出✓')"
        )
        res = run_utf8_subprocess([sys.executable, "-c", code], check=True)
        lines = res.stdout.strip().splitlines()
        self.assertEqual(lines[0], "1")
        self.assertEqual(lines[1], "utf-8")
        self.assertEqual(lines[2], "中文输出✓")

    def test_run_utf8_subprocess_replaces_invalid_bytes(self) -> None:
        code = "import sys; sys.stdout.buffer.write(b'ok-\\xff\\xfe-end\\n')"
        res = run_utf8_subprocess([sys.executable, "-c", code], check=True)
        self.assertIn("ok-", res.stdout)
        self.assertIn("\ufffd", res.stdout)
        self.assertIn("-end", res.stdout)


class TestCourseConfig(unittest.TestCase):
    def test_loads_repo_course_yaml(self) -> None:
        cfg = load_course_config()
        self.assertEqual(cfg.rows_min, 10)
        self.assertEqual(cfg.rows_max, 20)
        self.assertEqual(cfg.dfd_levels, 3)
        self.assertEqual(cfg.normal_form, "3NF")
        self.assertEqual(cfg.defense_minutes, 5)
        self.assertEqual(cfg.db_vendor, "Oracle")
        self.assertEqual(cfg.db_version, "19c")
        self.assertEqual(cfg.client, "PL/SQL Developer")
        self.assertIn("table", cfg.required_objects)
        self.assertIn("trigger", cfg.required_objects)
        self.assertEqual(cfg.assessment_weights["report_and_implementation"], 50)
        self.assertIsInstance(cfg.raw, dict)

    def test_yaml_changes_take_effect_immediately(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            yaml_path = Path(td) / "course.yaml"
            yaml_path.write_text(
                """# custom config
database:
  engine: "Oracle 21c"
  client: "DBeaver"
requirements:
  rows_per_table:
    min: 30 # changed lower bound
    max: 50
  dfd_levels: 4
  normal_form: "BCNF"
  defense_minutes: 8
  required_object_categories:
    - "table"
    - "view"
assessment:
  weights:
    report_and_implementation: 60
    presentation: 40
flags:
  strict: true
  ratio: 0.75
  disabled: false
  empty_val: null
  flow_list: [1, 2, "a#b"]
""",
                encoding="utf-8",
            )
            cfg = load_course_config(yaml_path)
            self.assertEqual(cfg.rows_min, 30)
            self.assertEqual(cfg.rows_max, 50)
            self.assertEqual(cfg.dfd_levels, 4)
            self.assertEqual(cfg.normal_form, "BCNF")
            self.assertEqual(cfg.defense_minutes, 8)
            self.assertEqual(cfg.db_vendor, "Oracle")
            self.assertEqual(cfg.db_version, "21c")
            self.assertEqual(cfg.client, "DBeaver")
            self.assertEqual(cfg.required_objects, ("table", "view"))
            self.assertEqual(cfg.assessment_weights, {"report_and_implementation": 60, "presentation": 40})
            self.assertTrue(cfg.raw["flags"]["strict"])
            self.assertFalse(cfg.raw["flags"]["disabled"])
            self.assertAlmostEqual(cfg.raw["flags"]["ratio"], 0.75)
            self.assertIsNone(cfg.raw["flags"]["empty_val"])
            self.assertEqual(cfg.raw["flags"]["flow_list"], [1, 2, "a#b"])

            # Mutate the same file and verify immediate reload without stale caching.
            yaml_path.write_text(
                yaml_path.read_text(encoding="utf-8").replace("min: 30", "min: 15").replace("max: 50", "max: 25"),
                encoding="utf-8",
            )
            with mock.patch.dict(os.environ, {"NWAFU_COURSE_CONFIG": str(yaml_path)}):
                cfg2 = load_course_config()
            self.assertEqual(cfg2.rows_min, 15)
            self.assertEqual(cfg2.rows_max, 25)

    def test_parse_inline_dict_list_and_invalid_yaml(self) -> None:
        parsed = parse_course_yaml("items:\n  - name: alpha\n    count: 2\n  - name: beta\n")
        self.assertEqual(parsed["items"], [{"name": "alpha", "count": 2}, {"name": "beta"}])
        with self.assertRaises(ValueError):
            parse_course_yaml("bad:\n\tindented: true\n")


class TestWorkspace(unittest.TestCase):
    def test_path_isolation_and_symlink_escape(self) -> None:
        with tempfile.TemporaryDirectory() as td, tempfile.TemporaryDirectory() as outside:
            ws = Path(td)
            ok = ensure_within_workspace("sub/file.txt", ws)
            self.assertEqual(ok, (ws / "sub" / "file.txt").resolve())
            with self.assertRaises(WorkspaceSecurityError):
                ensure_within_workspace("../escape.txt", ws)
            with self.assertRaises(WorkspaceSecurityError):
                ensure_within_workspace(ws, ws, allow_root=False)
            link = ws / "out_link"
            try:
                link.symlink_to(Path(outside))
            except OSError:
                self.skipTest("Symlinks not supported in this environment")
            with self.assertRaises(WorkspaceSecurityError):
                ensure_within_workspace("out_link/nested.txt", ws)

    def test_safe_rmtree_refuses_unmarked_and_preserves_unmanaged_files(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            # 1) Unmarked staging-like directory must NOT be deleted.
            unmarked = ws / ".staging_manual"
            unmarked.mkdir()
            keep_file = unmarked / "user_notes.txt"
            keep_file.write_text("do not delete", encoding="utf-8")
            with self.assertRaises(WorkspaceSecurityError):
                safe_rmtree(unmarked, ws)
            self.assertTrue(keep_file.exists())

            # 2) Marked directory with an extra user-placed file not in managed_files must be preserved.
            deliv = ws / "交付成品"
            deliv.mkdir()
            (deliv / "generated.txt").write_text("gen", encoding="utf-8")
            (deliv / "handcrafted.txt").write_text("user", encoding="utf-8")
            write_managed_marker(deliv, {"role": "deliverables"}, files=["generated.txt"])
            self.assertTrue(has_managed_marker(deliv))
            self.assertEqual(find_unmanaged_entries(deliv), ["handcrafted.txt"])
            with self.assertRaises(WorkspaceSecurityError):
                safe_rmtree(deliv, ws, preserve_unmanaged=True)
            self.assertTrue((deliv / "handcrafted.txt").exists())

            # 3) Clean managed staging dir removes cleanly.
            bid = new_build_id()
            staging = make_staging_dir(ws, ".staging_", bid, ws_root=ws)
            (staging / "artifact.txt").write_text("ok", encoding="utf-8")
            self.assertTrue(has_managed_marker(staging))
            self.assertTrue(safe_rmtree(staging, ws))
            self.assertFalse(staging.exists())
            self.assertNotEqual(new_build_id(), new_build_id())

    def test_build_lock_contention_timeout_and_stale_recovery(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            with WorkspaceBuildLock(ws, timeout=0.0, build_id="bid-1") as lock1:
                self.assertTrue(lock1.acquired)
                self.assertTrue(lock1.lock_path.is_file())
                with self.assertRaises(WorkspaceLockError):
                    with WorkspaceBuildLock(ws, timeout=0.0, build_id="bid-2"):
                        pass

            # Lock released after exit.
            self.assertFalse((ws / ".practicum.lock").exists())

            # Concurrent thread waits and succeeds once holder releases.
            events: list[str] = []

            def holder() -> None:
                with WorkspaceBuildLock(ws, timeout=1.0, build_id="holder"):
                    events.append("holder-acquired")
                    time.sleep(0.15)
                    events.append("holder-releasing")

            def waiter() -> None:
                time.sleep(0.03)
                with WorkspaceBuildLock(ws, timeout=2.0, poll_interval=0.02, build_id="waiter"):
                    events.append("waiter-acquired")

            t1 = threading.Thread(target=holder)
            t2 = threading.Thread(target=waiter)
            t1.start()
            t2.start()
            t1.join()
            t2.join()
            self.assertEqual(events, ["holder-acquired", "holder-releasing", "waiter-acquired"])

            # Dead-PID stale lock should be reclaimed cleanly.
            stale_lock = ws / ".practicum.lock"
            stale_lock.write_text(
                json.dumps(
                    {
                        "pid": 999999,
                        "hostname": __import__("socket").gethostname(),
                        "timestamp": time.time() - 7200,
                        "created_at": "2020-01-01T00:00:00Z",
                        "build_id": "dead-build",
                    }
                ),
                encoding="utf-8",
            )
            with WorkspaceBuildLock(ws, timeout=0.0, stale_after_seconds=3600.0, build_id="reclaimer"):
                self.assertTrue(True)


class TestManifestAndIntegrity(unittest.TestCase):
    def _build_full_release_ws(self, ws: Path) -> tuple[Path, dict]:
        deliv = ws / "交付成品"
        src = ws / "specs" / "dd.json"
        src.parent.mkdir(parents=True, exist_ok=True)
        src.write_text('{"items": []}\n', encoding="utf-8")

        xlsx_path = deliv / "01-需求分析" / "数据字典.xlsx"
        _create_valid_zip(xlsx_path, "xl/workbook.xml", b"<workbook/>")
        (deliv / "02-概念设计").mkdir(parents=True, exist_ok=True)
        (deliv / "02-概念设计" / "er.svg").write_text("<svg/>", encoding="utf-8")
        (deliv / "03-Oracle实施").mkdir(parents=True, exist_ok=True)
        (deliv / "03-Oracle实施" / "01_ddl.sql").write_text("CREATE TABLE T(id INT);\n", encoding="utf-8")
        pptx_path = deliv / "04-论文与汇报" / "答辩PPT.pptx"
        _create_valid_zip(pptx_path, "ppt/presentation.xml", b"<presentation/>")

        artifacts = [
            build_artifact_entry(
                ws,
                "交付成品/01-需求分析/数据字典.xlsx",
                stage="tables",
                producer="render_tables",
                inputs=["specs/dd.json"],
                origin="generated",
            ),
            build_artifact_entry(
                ws,
                "交付成品/02-概念设计/er.svg",
                stage="diagrams",
                origin="imported",
            ),
            build_artifact_entry(
                ws,
                "交付成品/03-Oracle实施/01_ddl.sql",
                stage="sql",
                origin="generated",
            ),
            build_artifact_entry(
                ws,
                "交付成品/04-论文与汇报/答辩PPT.pptx",
                stage="ppt",
                origin="generated",
            ),
        ]
        manifest = {
            "schema_version": 1,
            "build_id": new_build_id(),
            "profile": "release",
            "deliverables_dir": "交付成品",
            "encoding_mode": "utf8",
            "src_hashes": {"specs/dd.json": sha256_file(src)},
            "dist_files": [
                {
                    "path": a["path"],
                    "encoding": "utf-8",
                    "sha256": a["sha256"],
                    "stage": a["stage"],
                }
                for a in artifacts
            ],
            "artifacts": artifacts,
        }
        mp = ws / "build_manifest.json"
        save_manifest_atomic(mp, manifest, validate=True)
        return mp, manifest

    def test_manifest_missing_corrupt_json_and_schema_violation(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            mp = ws / "build_manifest.json"

            res_missing = load_manifest_strict(mp)
            self.assertEqual(res_missing.status, Status.MISSING)
            self.assertEqual(check_artifact_integrity(ws, res_missing).status, Status.MISSING)

            mp.write_text("{broken json", encoding="utf-8")
            res_bad_json = load_manifest_strict(mp)
            self.assertEqual(res_bad_json.status, Status.CORRUPT)
            self.assertIn("Invalid JSON", res_bad_json.reason)
            self.assertEqual(check_artifact_integrity(ws, mp).status, Status.CORRUPT)

            # Schema violation (missing required encoding_mode + unknown field).
            mp.write_text(json.dumps({"src_hashes": {}, "dist_files": [], "bogus": 1}), encoding="utf-8")
            res_bad_schema = load_manifest_strict(mp)
            self.assertEqual(res_bad_schema.status, Status.CORRUPT)
            self.assertTrue(len(res_bad_schema.errors) >= 1)

    def test_integrity_release_pass_and_failure_modes(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            mp, _ = self._build_full_release_ws(ws)

            # Clean release passes.
            res = load_manifest_strict(mp)
            self.assertEqual(res.status, Status.PASS)
            rep = check_artifact_integrity(ws, res, ws / "交付成品", profile="release")
            self.assertEqual(rep.status, Status.PASS, rep.summary())

            # T23: Modified SHA-256 -> MODIFIED
            sql_fp = ws / "交付成品/03-Oracle实施/01_ddl.sql"
            orig_sql = sql_fp.read_text(encoding="utf-8")
            sql_fp.write_text(orig_sql + "-- tampered\n", encoding="utf-8")
            self.assertEqual(check_artifact_integrity(ws, res, ws / "交付成品", profile="release").status, Status.MODIFIED)
            sql_fp.write_text(orig_sql, encoding="utf-8")

            # T22: 0-byte artifact -> CORRUPT
            orig_svg = (ws / "交付成品/02-概念设计/er.svg").read_text(encoding="utf-8")
            (ws / "交付成品/02-概念设计/er.svg").write_bytes(b"")
            self.assertEqual(check_artifact_integrity(ws, res, ws / "交付成品", profile="release").status, Status.CORRUPT)
            (ws / "交付成品/02-概念设计/er.svg").write_text(orig_svg, encoding="utf-8")

            # T22: Corrupt ZIP (.pptx) -> CORRUPT
            pptx_fp = ws / "交付成品/04-论文与汇报/答辩PPT.pptx"
            orig_pptx = pptx_fp.read_bytes()
            _create_corrupt_crc_zip(pptx_fp)
            rep_zip = check_artifact_integrity(ws, res, ws / "交付成品", profile="release")
            self.assertEqual(rep_zip.status, Status.CORRUPT)
            self.assertTrue(any(i.code == "ARTIFACT-BAD-ZIP" for i in rep_zip.issues))
            pptx_fp.write_bytes(orig_pptx)

            # T25/T26: Deleted input source for generated artifact -> STALE
            src_dd = ws / "specs/dd.json"
            orig_dd = src_dd.read_text(encoding="utf-8")
            src_dd.unlink()
            rep_stale = check_artifact_integrity(ws, res, ws / "交付成品", profile="release")
            self.assertEqual(rep_stale.status, Status.STALE)
            self.assertTrue(any(i.code == "ARTIFACT-INPUT-MISSING" for i in rep_stale.issues))
            src_dd.write_text(orig_dd, encoding="utf-8")

            # T21: Deleted artifact file -> MISSING
            pptx_fp.unlink()
            rep_missing = check_artifact_integrity(ws, res, ws / "交付成品", profile="release")
            self.assertEqual(rep_missing.status, Status.MISSING)
            self.assertTrue(any(i.code == "ARTIFACT-MISSING" for i in rep_missing.issues))

    def test_release_missing_required_subdir_is_incomplete(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            deliv = ws / "交付成品"
            only_one = deliv / REQUIRED_RELEASE_SUBDIRS[0] / "a.txt"
            only_one.parent.mkdir(parents=True, exist_ok=True)
            only_one.write_text("ok", encoding="utf-8")
            manifest = {
                "schema_version": 1,
                "encoding_mode": "utf8",
                "src_hashes": {},
                "dist_files": [],
                "artifacts": [build_artifact_entry(ws, "交付成品/01-需求分析/a.txt", origin="imported")],
            }
            rep = check_artifact_integrity(ws, manifest, deliv, profile="release")
            self.assertEqual(rep.status, Status.INCOMPLETE)
            missing_codes = [i.code for i in rep.issues]
            self.assertIn("DELIVERABLES-SUBDIR-MISSING", missing_codes)


class TestLifecycle(unittest.TestCase):
    def _make_manifest(self, ws: Path, entries: list[dict]) -> Path:
        manifest = {
            "schema_version": 1,
            "build_id": new_build_id(),
            "deliverables_dir": "交付成品",
            "encoding_mode": "utf8",
            "src_hashes": {},
            "dist_files": entries,
            "artifacts": entries,
        }
        mp = ws / "build_manifest.json"
        save_manifest_atomic(mp, manifest, validate=True)
        return mp

    def test_can_safely_remove_generated_all_five_conditions(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            src = ws / "ppt" / "deck.json"
            out = ws / "ppt" / "defense.pptx"
            src.parent.mkdir(parents=True, exist_ok=True)
            src.write_text('{"slides": []}\n', encoding="utf-8")
            out.write_bytes(b"generated-pptx")
            orig_sha = sha256_file(out)

            # (1) Missing/corrupt manifest -> False
            mp = ws / "build_manifest.json"
            self.assertFalse(can_safely_remove_generated(ws, "ppt/defense.pptx", None))
            self.assertFalse(can_safely_remove_generated(ws, "ppt/defense.pptx", mp))
            mp.write_text("{corrupt", encoding="utf-8")
            self.assertFalse(can_safely_remove_generated(ws, "ppt/defense.pptx", mp))

            # (2) Unregistered file -> False
            self._make_manifest(ws, [])
            self.assertFalse(can_safely_remove_generated(ws, "ppt/defense.pptx", mp))

            # (3) origin != "generated" -> False
            self._make_manifest(
                ws,
                [{
                    "path": "ppt/defense.pptx",
                    "encoding": "utf-8",
                    "sha256": orig_sha,
                    "origin": "imported",
                    "producer": "build_pptx.py",
                    "inputs": ["ppt/deck.json"],
                }],
            )
            src.unlink()
            self.assertFalse(can_safely_remove_generated(ws, "ppt/defense.pptx", mp))

            # (4) Hash mismatch (user edited) -> False
            src.write_text('{"slides": []}\n', encoding="utf-8")
            self._make_manifest(
                ws,
                [{
                    "path": "ppt/defense.pptx",
                    "encoding": "utf-8",
                    "sha256": orig_sha,
                    "origin": "generated",
                    "producer": "build_pptx.py",
                    "inputs": ["ppt/deck.json"],
                }],
            )
            out.write_bytes(b"user-edited-pptx")
            src.unlink()
            self.assertFalse(can_safely_remove_generated(ws, "ppt/defense.pptx", mp))

            # (5) Input still exists -> False
            out.write_bytes(b"generated-pptx")
            src.write_text('{"slides": []}\n', encoding="utf-8")
            self.assertFalse(can_safely_remove_generated(ws, "ppt/defense.pptx", mp))

            # All 5 conditions satisfied -> True
            src.unlink()
            self.assertTrue(can_safely_remove_generated(ws, "ppt/defense.pptx", mp))

            # P0-02 boundary: never touch 交付成品/
            deliv_file = ws / "交付成品" / "04-论文与汇报" / "答辩PPT.pptx"
            deliv_file.parent.mkdir(parents=True, exist_ok=True)
            deliv_file.write_bytes(b"delivered-pptx")
            self._make_manifest(
                ws,
                [{
                    "path": "交付成品/04-论文与汇报/答辩PPT.pptx",
                    "encoding": "utf-8",
                    "sha256": sha256_file(deliv_file),
                    "origin": "generated",
                    "producer": "deliverables",
                    "inputs": ["ppt/deck.json"],
                }],
            )
            self.assertTrue(is_inside_deliverables("交付成品/04-论文与汇报/答辩PPT.pptx", "交付成品"))
            dec = safe_remove_generated_for_stage(
                ws,
                "交付成品/04-论文与汇报/答辩PPT.pptx",
                mp,
                deliverables_dir="交付成品",
                allowed_roots=["ppt"],
            )
            self.assertFalse(dec.allowed)
            self.assertEqual(dec.code, "DELIVERABLES_BOUNDARY")
            self.assertTrue(deliv_file.is_file())

    def test_delivery_decision_table(self) -> None:
        self.assertEqual(
            resolve_stage_delivery_decision("sql", {"status": "PASS"}),
            DECISION_DELIVER_FRESH,
        )
        self.assertEqual(
            resolve_stage_delivery_decision("sql", {"status": "SKIPPED"}, origin="generated"),
            DECISION_SKIP_NO_DELIVERY,
        )
        self.assertEqual(
            resolve_stage_delivery_decision("sql", {"status": "SKIPPED"}, origin="imported"),
            DECISION_DELIVER_IMPORTED,
        )
        for bad in ("FAIL", "STALE", "CORRUPT", "MISSING", "MODIFIED"):
            self.assertEqual(
                resolve_stage_delivery_decision("sql", {"status": bad}),
                DECISION_BLOCK_COMMIT,
            )

    def test_discover_diagram_specs_covers_external_bundles(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            (ws / "specs" / "tfd").mkdir(parents=True)
            (ws / "specs" / "dfd").mkdir(parents=True)
            (ws / "specs" / "er").mkdir(parents=True)
            for name in ("tfd_bundle.json", "dfd_bundle.json", "er_bundle.json"):
                (ws / "specs" / name).write_text(json.dumps({"pages": [{}]}), encoding="utf-8")

            specs = discover_diagram_specs(ws)
            self.assertTrue(specs.tfd.uses_external_bundle)
            self.assertTrue(specs.dfd.uses_external_bundle)
            self.assertTrue(specs.er.uses_external_bundle)
            self.assertEqual(
                specs.all_rel_paths(ws),
                ["specs/dfd_bundle.json", "specs/er_bundle.json", "specs/tfd_bundle.json"],
            )

    def test_compute_course_config_sha256(self) -> None:
        digest = compute_course_config_sha256()
        self.assertEqual(len(digest), 64)
        self.assertEqual(digest, sha256_file(load_course_config().source_path))


if __name__ == "__main__":
    unittest.main()
