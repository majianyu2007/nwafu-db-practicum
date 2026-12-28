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
    COMMITTED_TRANSACTION_STATES,
    HARD_FAILURE_STATUSES,
    MANAGED_MARKER,
    NON_PASS_STATUSES,
    REQUIRED_RELEASE_SUBDIRS,
    STAGE_MANIFEST_FILENAME,
    Status,
    TransactionState,
    WorkspaceBuildLock,
    WorkspaceLockError,
    WorkspaceSecurityError,
    aggregate_status,
    assess_remove,
    assess_replace_directory,
    assess_write,
    build_artifact_entry,
    check_artifact_integrity,
    clear_pending_stage_artifacts,
    coerce_status,
    collect_stage_manifest_entries,
    compute_course_config_sha256,
    diff_directory_snapshots,
    discover_diagram_specs,
    discover_global_er_spec,
    ensure_utf8_stdio,
    ensure_within_workspace,
    extract_ppt_image_deps,
    extract_typst_deps,
    find_unmanaged_entries,
    has_managed_marker,
    is_blocking,
    is_inside_deliverables,
    is_passing,
    load_course_config,
    load_manifest_strict,
    load_stage_manifest_strict,
    make_staging_dir,
    new_build_id,
    normalize_rel_path,
    parse_course_yaml,
    promote_pending_stage_artifacts,
    read_managed_marker,
    read_text_utf8,
    record_pending_stage_artifacts,
    record_stage_artifacts,
    resolve_delivery_artifacts,
    resolve_ppt_asset,
    resolve_stage_delivery_decision,
    run_utf8_subprocess,
    safe_remove_generated_for_stage,
    safe_rmtree,
    save_manifest_atomic,
    save_stage_manifest_atomic,
    sha256_file,
    snapshot_directory_hashes,
    stage_manifest_path,
    validate_manifest_data,
    validate_stage_manifest_data,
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
            "CONFLICT",
        }
        self.assertEqual({s.value for s in Status}, expected)
        self.assertIn(Status.CONFLICT, HARD_FAILURE_STATUSES)
        self.assertIn(Status.CONFLICT, NON_PASS_STATUSES)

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
            Status.CONFLICT,
        ):
            agg = aggregate_status([Status.PASS, bad, Status.SKIPPED])
            self.assertNotEqual(agg, Status.PASS, f"{bad} must not aggregate to PASS")
            self.assertTrue(is_blocking(agg))
            self.assertFalse(is_passing(agg))

    def test_severity_precedence_and_coerce(self) -> None:
        self.assertEqual(aggregate_status([Status.STALE, Status.MISSING, Status.CORRUPT]), Status.CORRUPT)
        self.assertEqual(aggregate_status([Status.FAIL, Status.CONFLICT, Status.MODIFIED]), Status.CONFLICT)
        self.assertEqual(aggregate_status([Status.UNKNOWN], fail_on_unknown=True), Status.FAIL)
        self.assertEqual(coerce_status("pass"), Status.PASS)
        self.assertEqual(coerce_status("conflict"), Status.CONFLICT)
        with self.assertRaises(ValueError):
            coerce_status("TOTALLY_FAKE")

    def test_transaction_state_enum_t78(self) -> None:
        expected = {"ABORTED", "COMMITTED", "COMMITTED_WITH_BACKUP", "ROLLBACK_FAILED"}
        self.assertEqual({s.value for s in TransactionState}, expected)
        self.assertIn(TransactionState.COMMITTED, COMMITTED_TRANSACTION_STATES)
        self.assertIn(TransactionState.COMMITTED_WITH_BACKUP, COMMITTED_TRANSACTION_STATES)
        self.assertNotIn(TransactionState.ABORTED, COMMITTED_TRANSACTION_STATES)
        self.assertNotIn(TransactionState.ROLLBACK_FAILED, COMMITTED_TRANSACTION_STATES)
        self.assertNotEqual(TransactionState.COMMITTED_WITH_BACKUP, TransactionState.ABORTED)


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

            # 3) Staging dir without managed_files refuses deletion; once registered removes cleanly.
            bid = new_build_id()
            staging = make_staging_dir(ws, ".staging_", bid, ws_root=ws)
            (staging / "artifact.txt").write_text("ok", encoding="utf-8")
            self.assertTrue(has_managed_marker(staging))
            self.assertEqual(find_unmanaged_entries(staging), ["artifact.txt"])
            with self.assertRaises(WorkspaceSecurityError):
                safe_rmtree(staging, ws, preserve_unmanaged=True)
            write_managed_marker(staging, {"role": "staging", "build_id": bid}, files=["artifact.txt"])
            self.assertEqual(find_unmanaged_entries(staging), [])
            self.assertTrue(safe_rmtree(staging, ws))
            self.assertFalse(staging.exists())
            self.assertNotEqual(new_build_id(), new_build_id())

    def test_normalize_rel_path_preserves_hidden_dirs(self) -> None:
        self.assertEqual(normalize_rel_path("./.ppt/cache.png"), ".ppt/cache.png")
        self.assertEqual(normalize_rel_path(".ppt/cache.png"), ".ppt/cache.png")
        self.assertEqual(normalize_rel_path("././.assets//logo.svg"), ".assets/logo.svg")
        self.assertEqual(normalize_rel_path(".config/app.json"), ".config/app.json")
        self.assertEqual(normalize_rel_path("a\\b\\./c.txt"), "a/b/c.txt")
        self.assertEqual(normalize_rel_path("./"), "")
        self.assertEqual(normalize_rel_path("."), "")
        self.assertEqual(normalize_rel_path(""), "")
        self.assertEqual(normalize_rel_path("../escape.txt"), "../escape.txt")
        self.assertEqual(normalize_rel_path(".hidden"), ".hidden")

    def test_find_unmanaged_entries_without_managed_files_never_empty(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            d = ws / "交付成品"
            (d / "01-需求分析").mkdir(parents=True)
            (d / "01-需求分析" / "用户笔记.txt").write_text("keep", encoding="utf-8")
            (d / ".assets").mkdir()
            (d / ".assets" / "logo.png").write_bytes(b"png")

            for meta in (
                {"role": "deliverables"},
                {"role": "deliverables", "managed_files": None},
                {"role": "deliverables", "managed_files": "not-a-list"},
                {"role": "deliverables", "managed_files": {}},
            ):
                write_managed_marker(d, meta)
                unmanaged = find_unmanaged_entries(d)
                self.assertIn("01-需求分析/用户笔记.txt", unmanaged)
                self.assertIn(".assets/logo.png", unmanaged)
                self.assertNotIn(MANAGED_MARKER, unmanaged)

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


def _create_minimal_dd_xlsx(path: Path) -> Path:
    """Create a valid minimal 5-sheet OOXML DD workbook with header + 1 data row per sheet."""
    import sys

    render_dir = str(Path(__file__).resolve().parent.parent / "scripts" / "render")
    if render_dir not in sys.path:
        sys.path.insert(0, render_dir)
    from render_tables import render_dd_xlsx

    sample_dd = {
        "data_items": [
            {"id": "DI-1", "name": "Id", "meaning": "编号", "relation": "主键", "type": "VARCHAR2", "length": 10, "range": "非空唯一"},
        ],
        "data_structures": [
            {"id": "DS-1", "name": "Rec", "meaning": "记录", "composition": ["DI-1"]},
        ],
        "data_flows": [
            {"id": "F1", "name": "输入", "description": "输入流", "source": "E1", "target": "P1.1", "composition": ["DS-1"], "volume": "10次/月", "peak_volume": "20次/月"},
        ],
        "processes": [
            {"id": "P1.1", "name": "处理", "description": "基本处理", "inputs": ["F1"], "logic": "写入", "outputs": ["F1"], "frequency": "10次/月"},
        ],
        "data_stores": [
            {"id": "S1", "name": "存储", "description": "数据存储", "composition": ["DS-1"], "related_processes": ["P1.1"]},
        ],
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    return render_dd_xlsx(sample_dd, path)


class TestManifestAndIntegrity(unittest.TestCase):
    def _build_full_release_ws(self, ws: Path) -> tuple[Path, dict]:
        deliv = ws / "交付成品"
        src = ws / "specs" / "dd.json"
        src.parent.mkdir(parents=True, exist_ok=True)
        src.write_text('{"items": []}\n', encoding="utf-8")

        xlsx_path = deliv / "01-需求分析" / "数据字典.xlsx"
        _create_minimal_dd_xlsx(xlsx_path)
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

    def test_assess_write_protection_rules_t45_t49(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            mp = ws / "build_manifest.json"
            rel = ".ppt/cache/slide1.png"
            target = ws / rel

            # Missing target -> allowed
            dec_missing = assess_write(ws, "./.ppt/cache/slide1.png", None)
            self.assertTrue(dec_missing.allowed)
            self.assertEqual(dec_missing.status, Status.PASS)
            self.assertEqual(dec_missing.reason, "target_missing")
            self.assertEqual(dec_missing.path, ".ppt/cache/slide1.png")

            # Existing file with missing/corrupt manifest -> CONFLICT
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(b"v1")
            dec_no_manifest = assess_write(ws, rel, None)
            self.assertFalse(dec_no_manifest.allowed)
            self.assertEqual(dec_no_manifest.status, Status.CONFLICT)
            self.assertEqual(dec_no_manifest.reason, "untracked_existing_file")

            mp.write_text("{bad json", encoding="utf-8")
            dec_bad_manifest = assess_write(ws, rel, mp)
            self.assertFalse(dec_bad_manifest.allowed)
            self.assertEqual(dec_bad_manifest.status, Status.CONFLICT)
            self.assertEqual(dec_bad_manifest.reason, "untracked_existing_file")

            # Existing file untracked in valid manifest -> CONFLICT
            self._make_manifest(ws, [])
            dec_untracked = assess_write(ws, rel, mp)
            self.assertFalse(dec_untracked.allowed)
            self.assertEqual(dec_untracked.status, Status.CONFLICT)
            self.assertEqual(dec_untracked.reason, "untracked_existing_file")

            # Unchanged generated file -> allowed
            entry = {
                "path": rel,
                "encoding": "utf-8",
                "sha256": sha256_file(target),
                "origin": "generated",
            }
            self._make_manifest(ws, [entry])
            dec_unchanged = assess_write(ws, rel, mp)
            self.assertTrue(dec_unchanged.allowed)
            self.assertEqual(dec_unchanged.status, Status.PASS)
            self.assertEqual(dec_unchanged.reason, "unchanged_generated")

            # User-modified generated file -> CONFLICT
            target.write_bytes(b"user-edited")
            dec_modified = assess_write(ws, rel, mp)
            self.assertFalse(dec_modified.allowed)
            self.assertEqual(dec_modified.status, Status.CONFLICT)
            self.assertEqual(dec_modified.reason, "user_modified_generated")

            # Imported file -> CONFLICT even when hash matches
            entry_imp = {
                "path": rel,
                "encoding": "utf-8",
                "sha256": sha256_file(target),
                "origin": "imported",
            }
            self._make_manifest(ws, [entry_imp])
            dec_imp = assess_write(ws, rel, mp)
            self.assertFalse(dec_imp.allowed)
            self.assertEqual(dec_imp.status, Status.CONFLICT)
            self.assertEqual(dec_imp.reason, "imported_protected")

    def test_assess_remove_wrapper(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            src = ws / "specs" / "a.json"
            out = ws / "diagrams" / "a.svg"
            src.parent.mkdir(parents=True)
            out.parent.mkdir(parents=True)
            src.write_text("{}", encoding="utf-8")
            out.write_text("<svg/>", encoding="utf-8")
            mp = self._make_manifest(
                ws,
                [{
                    "path": "diagrams/a.svg",
                    "encoding": "utf-8",
                    "sha256": sha256_file(out),
                    "origin": "generated",
                    "inputs": ["specs/a.json"],
                }],
            )
            self.assertFalse(assess_remove(ws, "diagrams/a.svg", mp, deleted_inputs=["specs/a.json"]).allowed)
            src.unlink()
            dec = assess_remove(ws, "diagrams/a.svg", mp, deleted_inputs=["specs/a.json"])
            self.assertTrue(dec.allowed)
            self.assertEqual(dec.code, "SAFE_TO_REMOVE")

    def test_assess_replace_directory_t46_t47_t48(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            deliv = ws / "交付成品"
            mp = ws / "build_manifest.json"

            # Missing directory -> allowed
            self.assertTrue(assess_replace_directory(ws, "交付成品", None).allowed)

            # Empty (or marker-only) directory -> allowed
            deliv.mkdir()
            write_managed_marker(deliv, {"role": "deliverables"})
            self.assertTrue(assess_replace_directory(ws, deliv, None).allowed)

            # Populate deliverable file
            pptx = deliv / "04-论文与汇报" / "答辩PPT.pptx"
            pptx.parent.mkdir(parents=True)
            pptx.write_bytes(b"gen-pptx")

            # T48: non-empty with missing/invalid manifest -> CONFLICT listing all unknown files
            dec_no_m = assess_replace_directory(ws, "交付成品", None)
            self.assertFalse(dec_no_m.allowed)
            self.assertEqual(dec_no_m.status, Status.CONFLICT)
            self.assertEqual(dec_no_m.untracked_files, ["交付成品/04-论文与汇报/答辩PPT.pptx"])

            mp.write_text("{corrupt", encoding="utf-8")
            dec_bad_m = assess_replace_directory(ws, "交付成品", mp)
            self.assertFalse(dec_bad_m.allowed)
            self.assertEqual(dec_bad_m.status, Status.CONFLICT)
            self.assertEqual(dec_bad_m.untracked_files, ["交付成品/04-论文与汇报/答辩PPT.pptx"])

            # Clean matching manifest -> allowed
            self._make_manifest(
                ws,
                [{
                    "path": "交付成品/04-论文与汇报/答辩PPT.pptx",
                    "encoding": "utf-8",
                    "sha256": sha256_file(pptx),
                    "origin": "generated",
                }],
            )
            dec_ok = assess_replace_directory(ws, "交付成品", mp)
            self.assertTrue(dec_ok.allowed)
            self.assertEqual(dec_ok.status, Status.PASS)

            # T47: extra user file (D - M) -> CONFLICT
            notes = deliv / "笔记.txt"
            notes.write_text("my notes", encoding="utf-8")
            dec_extra = assess_replace_directory(ws, "交付成品", mp)
            self.assertFalse(dec_extra.allowed)
            self.assertEqual(dec_extra.status, Status.CONFLICT)
            self.assertEqual(dec_extra.extra_files, ["交付成品/笔记.txt"])
            self.assertEqual(dec_extra.modified_files, [])
            notes.unlink()

            # T46: user modified delivered file -> CONFLICT
            pptx.write_bytes(b"user-modified-pptx")
            dec_mod = assess_replace_directory(ws, "交付成品", mp)
            self.assertFalse(dec_mod.allowed)
            self.assertEqual(dec_mod.status, Status.CONFLICT)
            self.assertEqual(dec_mod.modified_files, ["交付成品/04-论文与汇报/答辩PPT.pptx"])
            self.assertEqual(dec_mod.extra_files, [])

    def test_resolve_delivery_artifacts_t50(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            mp = self._make_manifest(
                ws,
                [
                    {
                        "path": "diagrams/er/old.svg",
                        "encoding": "utf-8",
                        "sha256": "0" * 64,
                        "stage": "er",
                        "origin": "generated",
                    },
                    {
                        "path": "sql/dist/01_ddl.sql",
                        "encoding": "utf-8",
                        "sha256": "1" * 64,
                        "stage": "sql",
                        "origin": "generated",
                    },
                ],
            )
            # PASS -> only fresh_paths (preserves .assets/ hidden path)
            self.assertEqual(
                resolve_delivery_artifacts(ws, mp, "er", Status.PASS, ["./.assets/er.svg", ".assets/er.svg"]),
                [".assets/er.svg"],
            )
            # SKIPPED with imported_paths -> imported
            self.assertEqual(
                resolve_delivery_artifacts(
                    ws, mp, "er", Status.SKIPPED, [], imported_paths=["imports/er.svg"]
                ),
                ["imports/er.svg"],
            )
            # SKIPPED without imported_paths -> NEVER reuse historical generated output
            self.assertEqual(
                resolve_delivery_artifacts(ws, mp, "er", Status.SKIPPED, []),
                [],
            )
            # Local refresh (--only deliverables) -> only prev_manifest entries for that stage
            self.assertEqual(
                resolve_delivery_artifacts(ws, mp, "er", "LOCAL_REFRESH", []),
                ["diagrams/er/old.svg"],
            )
            self.assertEqual(
                resolve_delivery_artifacts(ws, mp, "er", None, []),
                ["diagrams/er/old.svg"],
            )
            # Failure statuses -> []
            for bad in (Status.FAIL, Status.CONFLICT, Status.STALE, Status.CORRUPT):
                self.assertEqual(
                    resolve_delivery_artifacts(ws, mp, "er", bad, ["diagrams/er/fresh.svg"]),
                    [],
                )

    def test_discover_global_er_spec_precedence_t51_t53(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            er_dir = ws / "specs" / "er"
            er_dir.mkdir(parents=True)

            # Empty
            self.assertIsNone(discover_global_er_spec(ws, []).path)

            # Tier 4: 00_overview.json + er_local_*.json -> 00_overview.json
            overview = er_dir / "00_overview.json"
            loc1 = er_dir / "er_local_purchase.json"
            loc2 = er_dir / "er_local_sale.json"
            overview.write_text('{"entities": []}', encoding="utf-8")
            loc1.write_text('{"entities": []}', encoding="utf-8")
            loc2.write_text('{"entities": []}', encoding="utf-8")
            sel4 = discover_global_er_spec(ws, discover_diagram_specs(ws).er)
            self.assertEqual(sel4.rel_path, "specs/er/00_overview.json")
            self.assertEqual(sel4.source, "non_local_with_locals")

            # Tier 2: er_global.json beats 00_overview.json
            global_f = er_dir / "er_global.json"
            global_f.write_text('{"entities": []}', encoding="utf-8")
            sel2 = discover_global_er_spec(ws, discover_diagram_specs(ws))
            self.assertEqual(sel2.rel_path, "specs/er/er_global.json")
            self.assertEqual(sel2.source, "global_filename")

            # Tier 1: explicit role="global" beats er_global.json
            overview.write_text('{"role": "global", "entities": []}', encoding="utf-8")
            sel1 = discover_global_er_spec(ws, [overview, global_f, loc1])
            self.assertEqual(sel1.rel_path, "specs/er/00_overview.json")
            self.assertEqual(sel1.source, "explicit_role")

            # Tier 3: single file / bundle
            sel3_single = discover_global_er_spec(ws, [loc1])
            self.assertEqual(sel3_single.rel_path, "specs/er/er_local_purchase.json")
            self.assertEqual(sel3_single.source, "single_or_bundle")

            bundle = ws / "specs" / "er_bundle.json"
            bundle.write_text('{"pages": [{}]}', encoding="utf-8")
            sel3_bundle = discover_global_er_spec(ws, [bundle, loc1, loc2])
            self.assertEqual(sel3_bundle.rel_path, "specs/er_bundle.json")
            self.assertEqual(sel3_bundle.source, "single_or_bundle")

            # Tier 5: deterministic fallback
            alpha = er_dir / "alpha.json"
            beta = er_dir / "beta.json"
            alpha.write_text('{"entities": []}', encoding="utf-8")
            beta.write_text('{"entities": []}', encoding="utf-8")
            sel5 = discover_global_er_spec(ws, [beta, alpha])
            self.assertEqual(sel5.rel_path, "specs/er/alpha.json")
            self.assertEqual(sel5.source, "fallback_sorted")

    def test_extract_ppt_image_deps_t59_t60(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            deck = ws / "ppt" / "deck.json"
            deck.parent.mkdir(parents=True)
            img1 = ws / ".ppt" / "assets" / "er.png"
            img2 = ws / ".assets" / "logo.png"
            img3 = ws / "diagrams" / "dfd.png"
            img4 = ws / "ppt" / "fig_obj.png"
            for p in (img1, img2, img3, img4):
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(b"img")

            deck.write_text(
                json.dumps(
                    {
                        "title": "Demo",
                        "logo": "../.assets/logo.png",
                        "slides": [
                            {
                                "type": "bullets",
                                "title": "S1",
                                "image": "../.ppt/assets/er.png",
                                "images": [{"path": "fig_obj.png"}, "diagrams/dfd.png", "https://example.com/a.png"],
                                "figures": [{"src": "missing_fig.png"}],
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )
            res = extract_ppt_image_deps(ws, deck)
            self.assertEqual(
                res.deps,
                [".assets/logo.png", ".ppt/assets/er.png", "diagrams/dfd.png", "ppt/fig_obj.png"],
            )
            self.assertEqual(res.missing, ["ppt/missing_fig.png"])
            self.assertEqual(res.errors, [])

    def test_extract_typst_deps_recursive_t61_t62(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            main_typ = ws / "report" / "main.typ"
            ch1 = ws / "report" / "chapters" / "01_intro.typ"
            tbl = ws / "report" / "tables" / "dd.typ"
            fig = ws / ".assets" / "er_global.svg"
            for p in (main_typ, ch1, tbl, fig):
                p.parent.mkdir(parents=True, exist_ok=True)
            fig.write_text("<svg/>", encoding="utf-8")
            tbl.write_text('#import "../chapters/01_intro.typ"\n#import "nonexistent.typ"\n', encoding="utf-8")  # real cycle + missing
            ch1.write_text(
                '// #include "ignored.typ"\n'
                '/* /* nested comment #image("ignored.png") */ */\n'
                '```\n#include "raw_block.typ"\n```\n'
                '#include "../tables/dd.typ"\n'
                '#image("../../.assets/er_global.svg", width: 85%)\n'
                '#image("missing_pic.png")\n',
                encoding="utf-8",
            )
            main_typ.write_text(
                '#import "@preview/touying:0.5.3": *\n'
                '#include "chapters/01_intro.typ"\n',
                encoding="utf-8",
            )
            res = extract_typst_deps(ws, main_typ)
            self.assertEqual(
                res.deps,
                [".assets/er_global.svg", "report/chapters/01_intro.typ", "report/tables/dd.typ"],
            )
            self.assertIn("report/chapters/missing_pic.png", res.missing)
            self.assertIn("report/tables/nonexistent.typ", res.missing)
            self.assertEqual(res.errors, [])

    def test_schemas_support_anonymous_and_hidden_paths(self) -> None:
        from core.lifecycle import _load_json_schema_mod

        schema_mod = _load_json_schema_mod()
        prac_schema = REPO_ROOT / "schemas" / "practicum.schema.json"
        base_prac = {
            "schema_version": 1,
            "title": "Test",
            "anonymous_submission": True,
            "paths": {
                "tfd_dir": "specs/tfd",
                "dfd_dir": "specs/dfd",
                "er_dir": "specs/er",
                "dd_file": "specs/dd.json",
                "relations_file": "specs/relations.json",
            },
        }
        errs = [d for d in schema_mod.validate_against_schema(base_prac, prac_schema) if d.severity == "error"]
        self.assertEqual(errs, [])

        bad_prac = dict(base_prac, anonymous_submission="yes")
        bad_errs = [d for d in schema_mod.validate_against_schema(bad_prac, prac_schema) if d.severity == "error"]
        self.assertTrue(bad_errs)

        # Build manifest accepts hidden dot-dirs and indirect dependencies
        hidden_manifest = {
            "schema_version": 1,
            "encoding_mode": "utf8",
            "src_hashes": {".assets/er.svg": "a" * 64},
            "dist_files": [
                {
                    "path": ".ppt/out.pptx",
                    "encoding": "utf-8",
                    "sha256": "b" * 64,
                    "inputs": ["ppt/deck.json", ".assets/er.svg", "report/chapters/01.typ"],
                    "input_hashes": {".assets/er.svg": "a" * 64},
                }
            ],
        }
        self.assertEqual(validate_manifest_data(hidden_manifest), [])

    def test_resolve_ppt_asset_workspace_isolation_t75_t77(self) -> None:
        with tempfile.TemporaryDirectory() as td_ws, tempfile.TemporaryDirectory() as td_cwd:
            ws = Path(td_ws).resolve()
            cwd_dir = Path(td_cwd).resolve()
            deck = ws / "ppt" / "deck.json"
            deck.parent.mkdir(parents=True)
            deck.write_text('{"title": "t", "slides": []}', encoding="utf-8")

            ws_fig = ws / "figure.png"
            ws_fig.write_bytes(b"ws-512")
            cwd_fig = cwd_dir / "figure.png"
            cwd_fig.write_bytes(b"cwd-256")
            cwd_only = cwd_dir / "only_in_cwd.png"
            cwd_only.write_bytes(b"cwd-only")

            prev_cwd = Path.cwd()
            try:
                os.chdir(cwd_dir)
                # 1) Workspace root takes priority over process CWD same-named file.
                self.assertEqual(resolve_ppt_asset(ws, deck, "figure.png"), ws_fig)
                # 2) Relative deck_path is anchored to workspace (no CWD leakage).
                self.assertEqual(resolve_ppt_asset(ws, Path("ppt/deck.json"), "figure.png"), ws_fig)
                # 3) Deck directory beats workspace root.
                deck_fig = ws / "ppt" / "figure.png"
                deck_fig.write_bytes(b"deck-local")
                self.assertEqual(resolve_ppt_asset(ws, deck, "figure.png"), deck_fig)
                # 4) Missing asset with workspace set NEVER falls back to CWD.
                self.assertEqual(
                    resolve_ppt_asset(ws, deck, "only_in_cwd.png"),
                    (deck.parent / "only_in_cwd.png").resolve(),
                )
                # 5) Standalone call (workspace=None) keeps CWD compatibility fallback.
                self.assertEqual(resolve_ppt_asset(None, deck, "only_in_cwd.png"), cwd_only)
                # 6) Absolute path resolves directly.
                self.assertEqual(resolve_ppt_asset(ws, deck, str(cwd_fig)), cwd_fig)

                # 7) extract_ppt_image_deps delegates to resolve_ppt_asset (no CWD fallback).
                deck_fig.unlink()
                deck.write_text(
                    json.dumps(
                        {
                            "title": "Demo",
                            "slides": [
                                {
                                    "type": "bullets",
                                    "title": "S1",
                                    "images": ["figure.png", "only_in_cwd.png"],
                                }
                            ],
                        }
                    ),
                    encoding="utf-8",
                )
                deps_res = extract_ppt_image_deps(ws, deck)
                self.assertEqual(deps_res.deps, ["figure.png"])
                self.assertEqual(deps_res.missing, ["ppt/only_in_cwd.png"])
                self.assertEqual(deps_res.errors, [])
            finally:
                os.chdir(prev_cwd)

    def test_stage_manifest_roundtrip_and_strict_validation_t71_t74(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td).resolve()
            sm_path = stage_manifest_path(ws)
            self.assertEqual(sm_path, ws / STAGE_MANIFEST_FILENAME)
            self.assertEqual(load_stage_manifest_strict(sm_path).status, Status.MISSING)

            # Corrupt JSON -> CORRUPT
            sm_path.write_text("{broken", encoding="utf-8")
            self.assertEqual(load_stage_manifest_strict(sm_path).status, Status.CORRUPT)

            # Schema violation -> CORRUPT
            sm_path.write_text(json.dumps({"schema_version": 2, "stages": {}}), encoding="utf-8")
            self.assertEqual(load_stage_manifest_strict(sm_path).status, Status.CORRUPT)
            self.assertTrue(validate_stage_manifest_data({"schema_version": 1, "stages": {"a": "bad"}}))

            # record_stage_artifacts refuses to silently overwrite corrupt stage manifest
            src_ppt = ws / "ppt" / "deck.json"
            out_ppt = ws / "ppt" / "defense.pptx"
            src_ppt.parent.mkdir(parents=True)
            src_ppt.write_text("{}", encoding="utf-8")
            out_ppt.write_bytes(b"pptx-v1")
            with self.assertRaises(ValueError):
                record_stage_artifacts(ws, "ppt", ["ppt/defense.pptx"], "bid-bad")

            # Remove corrupt file and test clean multi-stage recording
            sm_path.unlink()
            record_stage_artifacts(
                ws,
                "ppt",
                [
                    {
                        "path": "ppt/defense.pptx",
                        "producer": "build_pptx.py",
                        "inputs": ["ppt/deck.json"],
                        "origin": "generated",
                    }
                ],
                "bid-1",
                encoding_mode="utf8",
            )
            # Independent of build_manifest.json (remains absent)
            self.assertFalse((ws / "build_manifest.json").exists())

            out_svg = ws / "diagrams" / "er.svg"
            out_svg.parent.mkdir(parents=True)
            out_svg.write_text("<svg/>", encoding="utf-8")
            record_stage_artifacts(ws, "diagrams", [out_svg], "bid-2", encoding_mode="utf8")

            loaded = load_stage_manifest_strict(sm_path)
            self.assertEqual(loaded.status, Status.PASS)
            assert loaded.data is not None
            self.assertEqual(set(loaded.data["stages"].keys()), {"ppt", "diagrams"})
            entries = collect_stage_manifest_entries(loaded.data)
            self.assertEqual(entries["ppt/defense.pptx"]["origin"], "generated")
            self.assertEqual(entries["ppt/defense.pptx"]["build_id"], "bid-1")
            self.assertEqual(entries["ppt/defense.pptx"]["sha256"], sha256_file(out_ppt))
            self.assertEqual(entries["ppt/defense.pptx"]["size"], out_ppt.stat().st_size)
            self.assertEqual(entries["ppt/defense.pptx"]["input_hashes"]["ppt/deck.json"], sha256_file(src_ppt))
            self.assertEqual(entries["diagrams/er.svg"]["build_id"], "bid-2")

            # save_stage_manifest_atomic rejects invalid payload
            with self.assertRaises(ValueError):
                save_stage_manifest_atomic(sm_path, {"schema_version": 1, "stages": []})

    def test_dual_layer_assess_write_and_remove_t71_t74(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td).resolve()
            src = ws / "ppt" / "deck.json"
            out = ws / "ppt" / "defense.pptx"
            src.parent.mkdir(parents=True)
            src.write_text('{"slides": []}', encoding="utf-8")
            out.write_bytes(b"user-dropped-pptx")

            # T33: fresh workspace, untracked file not in either manifest -> CONFLICT
            sm_path = stage_manifest_path(ws)
            mp = ws / "build_manifest.json"
            dec_untracked = assess_write(ws, "ppt/defense.pptx", mp, stage_manifest=sm_path)
            self.assertFalse(dec_untracked.allowed)
            self.assertEqual(dec_untracked.status, Status.CONFLICT)

            # T71/T72: first partial build records stage manifest (no build_manifest.json yet)
            out.write_bytes(b"stage-gen-v1")
            record_stage_artifacts(
                ws,
                "ppt",
                [{"path": "ppt/defense.pptx", "producer": "build_pptx.py", "inputs": ["ppt/deck.json"]}],
                "bid-partial-1",
            )
            dec_retry = assess_write(ws, "ppt/defense.pptx", mp, stage_manifest=sm_path)
            self.assertTrue(dec_retry.allowed)
            self.assertEqual(dec_retry.status, Status.PASS)
            self.assertEqual(dec_retry.reason, "unchanged_stage_generated")

            # T73/T74: older build_manifest.json has hash v0; partial build updated to v1 in stage_manifest
            self._make_manifest(
                ws,
                [{
                    "path": "ppt/defense.pptx",
                    "encoding": "utf-8",
                    "sha256": "0" * 64,
                    "origin": "generated",
                    "producer": "build_pptx.py",
                    "inputs": ["ppt/deck.json"],
                }],
            )
            dec_partial_over_old = assess_write(ws, "ppt/defense.pptx", mp, stage_manifest=sm_path)
            self.assertTrue(dec_partial_over_old.allowed)
            self.assertEqual(dec_partial_over_old.reason, "unchanged_stage_generated")

            # User edits file after partial build -> hash matches NEITHER manifest -> CONFLICT
            out.write_bytes(b"user-edited-after-partial")
            dec_user_mod = assess_write(ws, "ppt/defense.pptx", mp, stage_manifest=sm_path)
            self.assertFalse(dec_user_mod.allowed)
            self.assertEqual(dec_user_mod.status, Status.CONFLICT)
            self.assertEqual(dec_user_mod.reason, "user_modified_generated")

            # Both manifests corrupt -> CONFLICT
            mp.write_text("{corrupt-pub", encoding="utf-8")
            sm_path.write_text("{corrupt-stage", encoding="utf-8")
            dec_both_bad = assess_write(ws, "ppt/defense.pptx", mp, stage_manifest=sm_path)
            self.assertFalse(dec_both_bad.allowed)
            self.assertEqual(dec_both_bad.status, Status.CONFLICT)

            # Release manifest origin=imported cannot be overridden by stage_manifest
            out.write_bytes(b"imported-pptx")
            sm_path.unlink()
            record_stage_artifacts(
                ws,
                "ppt",
                [{"path": "ppt/defense.pptx", "producer": "build_pptx.py", "inputs": ["ppt/deck.json"]}],
                "bid-stage-override-attempt",
            )
            self._make_manifest(
                ws,
                [{
                    "path": "ppt/defense.pptx",
                    "encoding": "utf-8",
                    "sha256": sha256_file(out),
                    "origin": "imported",
                    "inputs": ["ppt/deck.json"],
                }],
            )
            dec_imp = assess_write(ws, "ppt/defense.pptx", mp, stage_manifest=sm_path)
            self.assertFalse(dec_imp.allowed)
            self.assertEqual(dec_imp.status, Status.CONFLICT)
            self.assertEqual(dec_imp.reason, "imported_protected")
            src.unlink()
            self.assertFalse(assess_remove(ws, "ppt/defense.pptx", mp, stage_manifest=sm_path).allowed)

            # Dual-layer assess_remove allows unmodified stage-generated artifact once input is deleted
            mp.unlink()
            src.write_text("{}", encoding="utf-8")
            self.assertFalse(assess_remove(ws, "ppt/defense.pptx", mp, stage_manifest=sm_path).allowed)
            src.unlink()
            dec_rm = assess_remove(ws, "ppt/defense.pptx", mp, stage_manifest=sm_path)
            self.assertTrue(dec_rm.allowed)
            self.assertEqual(dec_rm.code, "SAFE_TO_REMOVE")

    def test_snapshot_directory_hashes_and_diff_t69_t70(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td).resolve()
            deliv = ws / "交付成品"

            # Missing directory -> empty snapshot
            self.assertEqual(snapshot_directory_hashes(ws, deliv), {})

            (deliv / "01-需求分析").mkdir(parents=True)
            (deliv / "04-论文与汇报").mkdir(parents=True)
            f_keep = deliv / "01-需求分析" / "keep.txt"
            f_mod = deliv / "01-需求分析" / "mod.txt"
            f_rem = deliv / "04-论文与汇报" / "rem.txt"
            f_keep.write_text("keep", encoding="utf-8")
            f_mod.write_text("v1", encoding="utf-8")
            f_rem.write_text("old", encoding="utf-8")
            write_managed_marker(deliv, {"role": "deliverables"})

            before = snapshot_directory_hashes(ws, deliv)
            self.assertNotIn(MANAGED_MARKER, before)
            self.assertEqual(
                set(before.keys()),
                {"01-需求分析/keep.txt", "01-需求分析/mod.txt", "04-论文与汇报/rem.txt"},
            )
            self.assertEqual(before["01-需求分析/keep.txt"], sha256_file(f_keep))

            # Modify, remove, add
            f_mod.write_text("v2", encoding="utf-8")
            f_rem.unlink()
            f_add = deliv / "04-论文与汇报" / "added.txt"
            f_add.write_text("new", encoding="utf-8")

            after = snapshot_directory_hashes(ws, deliv)
            diff = diff_directory_snapshots(before, after)
            self.assertEqual(
                diff,
                {
                    "added": ["04-论文与汇报/added.txt"],
                    "removed": ["04-论文与汇报/rem.txt"],
                    "modified": ["01-需求分析/mod.txt"],
                },
            )

            # Symlink target directory is rejected
            link_dir = ws / "deliv_link"
            try:
                link_dir.symlink_to(deliv)
            except OSError:
                return
            with self.assertRaises(WorkspaceSecurityError):
                snapshot_directory_hashes(ws, link_dir)

    def test_write_managed_marker_supports_managed_hashes(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            d = Path(td) / ".prev_build-1"
            fp = d / "03-Oracle实施" / "01_ddl.sql"
            fp.parent.mkdir(parents=True)
            fp.write_text("SELECT 1 FROM dual;\n", encoding="utf-8")
            digest = sha256_file(fp)
            write_managed_marker(
                d,
                {"role": "deliverables_backup"},
                managed_hashes={"./03-Oracle实施/01_ddl.sql": digest.upper()},
            )
            marker = read_managed_marker(d)
            assert marker is not None
            self.assertEqual(marker["managed_files"], ["03-Oracle实施/01_ddl.sql"])
            self.assertEqual(marker["managed_hashes"], {"03-Oracle实施/01_ddl.sql": digest})

    def test_pending_stages_prewrite_promote_clear_and_dual_layer_assess_write(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td).resolve()
            sm_path = stage_manifest_path(ws)
            mp = ws / "build_manifest.json"
            diag_dir = ws / "diagrams"
            diag_dir.mkdir(parents=True)

            # Previous committed v1 files in stages["diagrams"]
            a_fp = diag_dir / "a.svg"
            b_fp = diag_dir / "b.svg"
            a_fp.write_text("<svg>a-v1</svg>", encoding="utf-8")
            b_fp.write_text("<svg>b-v1</svg>", encoding="utf-8")
            record_stage_artifacts(ws, "diagrams", [a_fp, b_fp], "bid-1")

            # Compute intended v2 hashes BEFORE os.replace happens
            tmp_a = ws / "tmp_a_v2.svg"
            tmp_b = ws / "tmp_b_v2.svg"
            tmp_a.write_text("<svg>a-v2</svg>", encoding="utf-8")
            tmp_b.write_text("<svg>b-v2</svg>", encoding="utf-8")
            sha_a_v2 = sha256_file(tmp_a)
            sha_b_v2 = sha256_file(tmp_b)
            record_pending_stage_artifacts(
                ws,
                "diagrams",
                [
                    {"path": "diagrams/a.svg", "sha256": sha_a_v2, "origin": "generated"},
                    {"path": "diagrams/b.svg", "sha256": sha_b_v2, "origin": "generated"},
                ],
                "bid-2",
                encoding_mode="utf8",
            )

            # Validation rejects invalid pending_stages
            self.assertTrue(validate_stage_manifest_data({"schema_version": 1, "stages": {}, "pending_stages": []}))

            # Simulated F04/F08 crash: a.svg replaced with v2, b.svg still v1
            a_fp.write_text("<svg>a-v2</svg>", encoding="utf-8")
            loaded = load_stage_manifest_strict(sm_path)
            self.assertEqual(loaded.status, Status.PASS)
            assert loaded.data is not None
            self.assertIn("diagrams", loaded.data["pending_stages"])
            merged = collect_stage_manifest_entries(loaded.data)
            self.assertEqual(merged["diagrams/a.svg"]["sha256"], sha_a_v2)
            self.assertEqual(merged["diagrams/b.svg"]["sha256"], sha_b_v2)

            # Both a.svg (matches pending v2) and b.svg (matches committed v1) are safely retryable!
            dec_a = assess_write(ws, "diagrams/a.svg", mp, stage_manifest=sm_path)
            self.assertTrue(dec_a.allowed)
            self.assertEqual(dec_a.reason, "unchanged_stage_generated")
            dec_b = assess_write(ws, "diagrams/b.svg", mp, stage_manifest=sm_path)
            self.assertTrue(dec_b.allowed)
            self.assertEqual(dec_b.reason, "unchanged_stage_generated")

            # User-modified file matches NEITHER v1 NOR v2 -> CONFLICT!
            a_fp.write_text("<svg>user-hand-edited</svg>", encoding="utf-8")
            dec_user = assess_write(ws, "diagrams/a.svg", mp, stage_manifest=sm_path)
            self.assertFalse(dec_user.allowed)
            self.assertEqual(dec_user.status, Status.CONFLICT)
            self.assertEqual(dec_user.reason, "user_modified_generated")

            # Promote pending_stages -> stages and remove pending_stages key
            a_fp.write_text("<svg>a-v2</svg>", encoding="utf-8")
            b_fp.write_text("<svg>b-v2</svg>", encoding="utf-8")
            promote_pending_stage_artifacts(ws, "diagrams")
            after_promote = load_stage_manifest_strict(sm_path)
            assert after_promote.data is not None
            self.assertNotIn("pending_stages", after_promote.data)
            self.assertEqual(after_promote.data["last_build_id"], "bid-2")
            self.assertEqual(after_promote.data["stages"]["diagrams"]["build_id"], "bid-2")

            # record_pending + clear_pending_stage_artifacts
            c_fp = ws / "diagrams" / "c.svg"
            record_pending_stage_artifacts(
                ws,
                "diagrams_extra",
                [{"path": "diagrams/c.svg", "sha256": "c" * 64, "origin": "generated"}],
                "bid-3",
            )
            self.assertIn("diagrams_extra", load_stage_manifest_strict(sm_path).data["pending_stages"])
            clear_pending_stage_artifacts(ws, "diagrams_extra")
            self.assertNotIn("pending_stages", load_stage_manifest_strict(sm_path).data)
            self.assertFalse(c_fp.exists())


if __name__ == "__main__":
    unittest.main()
