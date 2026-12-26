#!/usr/bin/env python3
"""v1.0 Regression Test Suite: T21 through T32.

Covers deliverable integrity, stale guards, provenance retirement, course config
sync, concurrent build locking, unmanaged-file preservation, Typst-free DFD/QA,
non-UTF-8 CLI/IO resilience, and manifest failure handling.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

SKILL_ROOT = Path(__file__).resolve().parent.parent
PRACTICUM = SKILL_ROOT / "scripts" / "practicum.py"
VAL_SQL = SKILL_ROOT / "scripts" / "oracle" / "validate_oracle_sql.py"
CHECK_ART = SKILL_ROOT / "scripts" / "qa" / "check_artifacts.py"
GEN_EDRAW = SKILL_ROOT / "scripts" / "edraw" / "generate_edraw.py"
SEARCH_KB = SKILL_ROOT / "scripts" / "kb" / "search_kb.py"
SAMPLE_VALID_DIR = SKILL_ROOT / "scripts" / "qa" / "examples" / "valid_project"

sys.path.insert(0, str(SKILL_ROOT / "scripts"))
from core.io_utils import ensure_utf8_stdio  # noqa: E402
from core.workspace import WorkspaceSecurityError, safe_rmtree  # noqa: E402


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


def _env_without_typst() -> dict[str, str]:
    """Return a copy of os.environ with every directory containing typst removed."""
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


def _make_oracle_sql_with_rows(dst: Path, row_count: int) -> Path:
    """Write a minimal valid Oracle 19c table + INSERT script with exact row_count."""
    dst.mkdir(parents=True, exist_ok=True)
    sql_file = dst / "01_all.sql"
    lines = [
        "SET DEFINE OFF;",
        "CREATE TABLE T_CfgTest (",
        "    id NUMBER(10) PRIMARY KEY,",
        "    item_name VARCHAR2(50) NOT NULL",
        ");",
        "COMMENT ON TABLE T_CfgTest IS '配置测试表';",
        "COMMENT ON COLUMN T_CfgTest.id IS '主键编号';",
        "COMMENT ON COLUMN T_CfgTest.item_name IS '名称';",
    ]
    for i in range(1, row_count + 1):
        lines.append(f"INSERT INTO T_CfgTest (id, item_name) VALUES ({i}, '项目{i}');")
    lines.append("COMMIT;")
    sql_file.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return sql_file


class TestRegressionT21ToT32(unittest.TestCase):
    def _init_and_build_sample(self, ws: Path, encoding: str = "both") -> dict:
        r_init = _run_py(
            PRACTICUM,
            "init",
            "--title",
            "玩具进销存管理系统",
            "--out",
            str(ws),
            "--with-sample",
            "--json",
        )
        self.assertEqual(r_init.returncode, 0, r_init.stderr or r_init.stdout)
        r_build = _run_py(PRACTICUM, "build", "--dir", str(ws), "--encoding", encoding, "--json")
        self.assertEqual(r_build.returncode, 0, r_build.stderr or r_build.stdout)
        return json.loads(r_build.stdout)

    # T21: Deleting entire 交付成品/03-Oracle实施/ must fail check (MISSING/INCOMPLETE)
    def test_t21_deleted_oracle_deliverable_dir_fails(self) -> None:
        with tempfile.TemporaryDirectory(prefix="reg_t21_") as tmp:
            ws = Path(tmp) / "ws"
            self._init_and_build_sample(ws)
            oracle_dir = ws / "交付成品" / "03-Oracle实施"
            self.assertTrue(oracle_dir.is_dir())
            shutil.rmtree(oracle_dir)

            r_rel = _run_py(PRACTICUM, "check", "--dir", str(ws), "--profile", "release", "--strict", "--json")
            self.assertNotEqual(r_rel.returncode, 0)
            data_r = json.loads(r_rel.stdout)
            self.assertFalse(data_r["ok"])
            self.assertNotEqual(data_r["status"], "PASS")
            int_r = next(s for s in data_r["stages"] if s["stage"] == "artifact_integrity")
            self.assertIn(int_r["status"], ("MISSING", "INCOMPLETE"))

            r_draft = _run_py(PRACTICUM, "check", "--dir", str(ws), "--profile", "draft", "--json")
            self.assertNotEqual(r_draft.returncode, 0)
            int_d = next(s for s in json.loads(r_draft.stdout)["stages"] if s["stage"] == "artifact_integrity")
            self.assertEqual(int_d["status"], "MISSING")

    # T22: Truncating 数据字典.xlsx to 0 bytes or corrupting ZIP must fail with CORRUPT
    def test_t22_truncated_and_corrupt_zip_xlsx_fails(self) -> None:
        with tempfile.TemporaryDirectory(prefix="reg_t22_") as tmp:
            ws = Path(tmp) / "ws"
            self._init_and_build_sample(ws)
            xlsx = ws / "交付成品" / "01-需求分析" / "数据字典.xlsx"
            orig_bytes = xlsx.read_bytes()

            # (a) 0-byte truncation
            xlsx.write_bytes(b"")
            r_zero = _run_py(PRACTICUM, "check", "--dir", str(ws), "--profile", "draft", "--json")
            self.assertNotEqual(r_zero.returncode, 0)
            d_zero = json.loads(r_zero.stdout)
            self.assertFalse(d_zero["ok"])
            int_zero = next(s for s in d_zero["stages"] if s["stage"] == "artifact_integrity")
            self.assertEqual(int_zero["status"], "CORRUPT")

            # (b) Non-ZIP garbage bytes
            xlsx.write_bytes(b"NOT-A-VALID-ZIP-PAYLOAD")
            r_bad = _run_py(PRACTICUM, "check", "--dir", str(ws), "--profile", "release", "--strict", "--json")
            self.assertNotEqual(r_bad.returncode, 0)
            int_bad = next(s for s in json.loads(r_bad.stdout)["stages"] if s["stage"] == "artifact_integrity")
            self.assertEqual(int_bad["status"], "CORRUPT")

            # (c) Structurally valid ZIP header with corrupted member payload (CRC mismatch)
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_STORED) as zf:
                zf.writestr("xl/workbook.xml", "<workbook>ok</workbook>")
            raw = bytearray(buf.getvalue())
            idx = raw.find(b"ok")
            self.assertGreater(idx, 0)
            raw[idx] = ord("X")
            xlsx.write_bytes(bytes(raw))
            r_crc = _run_py(PRACTICUM, "check", "--dir", str(ws), "--profile", "draft", "--json")
            self.assertNotEqual(r_crc.returncode, 0)
            int_crc = next(s for s in json.loads(r_crc.stdout)["stages"] if s["stage"] == "artifact_integrity")
            self.assertEqual(int_crc["status"], "CORRUPT")

            xlsx.write_bytes(orig_bytes)

    # T23: Modifying a delivered file's content keeping filename must report MODIFIED and fail
    def test_t23_modified_deliverable_content_fails(self) -> None:
        with tempfile.TemporaryDirectory(prefix="reg_t23_") as tmp:
            ws = Path(tmp) / "ws"
            self._init_and_build_sample(ws)
            deliv_sql = ws / "交付成品" / "03-Oracle实施" / "UTF8" / "01_schema.sql"
            deliv_sql.write_text(deliv_sql.read_text(encoding="utf-8") + "\n-- tampered\n", encoding="utf-8")

            r_chk = _run_py(PRACTICUM, "check", "--dir", str(ws), "--profile", "draft", "--json")
            self.assertNotEqual(r_chk.returncode, 0)
            data = json.loads(r_chk.stdout)
            self.assertFalse(data["ok"])
            self.assertEqual(data["status"], "MODIFIED")
            int_st = next(s for s in data["stages"] if s["stage"] == "artifact_integrity")
            self.assertEqual(int_st["status"], "MODIFIED")

    # T24: Editing SQL source and running `build --only deliverables` must refuse with STALE
    def test_t24_only_deliverables_rejects_stale_after_sql_edit(self) -> None:
        with tempfile.TemporaryDirectory(prefix="reg_t24_") as tmp:
            ws = Path(tmp) / "ws"
            self._init_and_build_sample(ws)
            deliv_sql = ws / "交付成品" / "03-Oracle实施" / "UTF8" / "01_schema.sql"
            before = deliv_sql.read_bytes()

            src_sql = ws / "sql" / "src" / "01_schema.sql"
            src_sql.write_text(src_sql.read_text(encoding="utf-8") + "\n-- source edited\n", encoding="utf-8")

            r_deliv = _run_py(PRACTICUM, "build", "--dir", str(ws), "--only", "deliverables", "--json")
            self.assertNotEqual(r_deliv.returncode, 0)
            data = json.loads(r_deliv.stdout)
            self.assertFalse(data["ok"])
            self.assertEqual(data["status"], "STALE")
            self.assertEqual(deliv_sql.read_bytes(), before)

    # T25: Deleting ppt/deck.json and rebuilding must not reuse/re-certify old defense.pptx
    def test_t25_deleted_deck_json_never_reuses_old_pptx(self) -> None:
        with tempfile.TemporaryDirectory(prefix="reg_t25_") as tmp:
            ws = Path(tmp) / "ws"
            self._init_and_build_sample(ws)
            self.assertTrue((ws / "ppt" / "defense.pptx").is_file())
            self.assertTrue((ws / "交付成品" / "04-论文与汇报" / "答辩PPT.pptx").is_file())

            (ws / "ppt" / "deck.json").unlink()
            r_build = _run_py(PRACTICUM, "build", "--dir", str(ws), "--encoding", "both", "--json")
            self.assertEqual(r_build.returncode, 0, r_build.stderr or r_build.stdout)
            self.assertFalse((ws / "ppt" / "defense.pptx").exists())
            self.assertFalse((ws / "交付成品" / "04-论文与汇报" / "答辩PPT.pptx").exists())
            self.assertFalse((ws / "交付成品" / "04-论文与汇报" / "答辩PPT.pdf").exists())

            bm = json.loads((ws / "build_manifest.json").read_text(encoding="utf-8"))
            bm_paths = {d["path"] for d in bm.get("dist_files") or []}
            self.assertNotIn("ppt/defense.pptx", bm_paths)
            self.assertNotIn("交付成品/04-论文与汇报/答辩PPT.pptx", bm_paths)

    # T26: Deleting report/*.typ and rebuilding must not reuse/re-certify old report/*.pdf
    def test_t26_deleted_report_typ_never_reuses_old_pdf(self) -> None:
        with tempfile.TemporaryDirectory(prefix="reg_t26_") as tmp:
            ws = Path(tmp) / "ws"
            self._init_and_build_sample(ws)
            report_pdf = ws / "report" / "report.pdf"
            if not report_pdf.is_file():
                # Simulate previously generated PDF tracked in build_manifest.json when typst is absent.
                report_pdf.write_bytes(b"%PDF-1.4\nlegacy-generated-pdf\n")
                bm_cur = json.loads((ws / "build_manifest.json").read_text(encoding="utf-8"))
                bm_cur["dist_files"].append(
                    {
                        "path": "report/report.pdf",
                        "encoding": "utf-8",
                        "sha256": hashlib.sha256(report_pdf.read_bytes()).hexdigest(),
                        "size": report_pdf.stat().st_size,
                        "stage": "typst",
                        "producer": "typst",
                        "inputs": ["report/report.typ"],
                        "origin": "generated",
                    }
                )
                (ws / "build_manifest.json").write_text(json.dumps(bm_cur, ensure_ascii=False, indent=2), encoding="utf-8")

            for typ in (ws / "report").glob("*.typ"):
                typ.unlink()

            r_build = _run_py(PRACTICUM, "build", "--dir", str(ws), "--encoding", "both", "--json")
            self.assertEqual(r_build.returncode, 0, r_build.stderr or r_build.stdout)
            self.assertFalse(report_pdf.exists())
            self.assertFalse((ws / "交付成品" / "04-论文与汇报" / "课程论文.pdf").exists())

            bm = json.loads((ws / "build_manifest.json").read_text(encoding="utf-8"))
            bm_paths = {d["path"] for d in bm.get("dist_files") or []}
            self.assertNotIn("report/report.pdf", bm_paths)
            self.assertNotIn("交付成品/04-论文与汇报/课程论文.pdf", bm_paths)

    # T27: Updating rows_per_table in course.yaml dynamically updates Oracle validator bounds
    def test_t27_course_config_rows_per_table_sync(self) -> None:
        with tempfile.TemporaryDirectory(prefix="reg_t27_") as tmp:
            cfg_path = Path(tmp) / "course.yaml"
            cfg_path.write_text(
                "schema_version: 1\n"
                "requirements:\n"
                "  rows_per_table:\n"
                "    min: 30\n"
                "    max: 50\n",
                encoding="utf-8",
            )
            sql_15 = _make_oracle_sql_with_rows(Path(tmp) / "sql15", 15)
            sql_40 = _make_oracle_sql_with_rows(Path(tmp) / "sql40", 40)

            env = dict(os.environ)
            env["NWAFU_COURSE_CONFIG"] = str(cfg_path)

            r15 = _run_py(VAL_SQL, str(sql_15), "--encoding", "utf8", "--json", env=env)
            d15 = json.loads(r15.stdout)
            c01_15 = [i for i in d15.get("issues", []) if i.get("code") == "ORC-C01"]
            self.assertTrue(c01_15, f"Expected ORC-C01 for 15 rows with min=30, got {d15}")

            r40 = _run_py(VAL_SQL, str(sql_40), "--encoding", "utf8", "--json", "--course-config", str(cfg_path))
            self.assertEqual(r40.returncode, 0, r40.stdout + r40.stderr)
            d40 = json.loads(r40.stdout)
            c01_40 = [i for i in d40.get("issues", []) if i.get("code") == "ORC-C01"]
            self.assertEqual(c01_40, [], f"Did not expect ORC-C01 for 40 rows within 30..50: {c01_40}")

    # T28: Two concurrent build subprocesses either fail cleanly with LOCKED or serialize safely
    def test_t28_concurrent_build_processes_serialized_or_rejected(self) -> None:
        def _spawn_pair(lock_timeout: str, tmp_dir: Path, tag: str) -> list[tuple[int, str, str]]:
            # Redirect stdout/stderr to files instead of PIPE to prevent the Windows 4KB pipe-buffer
            # deadlock when a lock-holder blocks writing JSON while waiting on the other process.
            procs: list[tuple[subprocess.Popen[bytes], Path, Path]] = []
            for idx in (1, 2):
                out_p = tmp_dir / f"{tag}_{idx}.out"
                err_p = tmp_dir / f"{tag}_{idx}.err"
                with out_p.open("wb") as out_f, err_p.open("wb") as err_f:
                    proc = subprocess.Popen(
                        [
                            sys.executable,
                            str(PRACTICUM),
                            "build",
                            "--dir",
                            str(ws),
                            "--encoding",
                            "both",
                            "--lock-timeout",
                            lock_timeout,
                            "--json",
                        ],
                        stdin=subprocess.DEVNULL,
                        stdout=out_f,
                        stderr=err_f,
                    )
                procs.append((proc, out_p, err_p))
            results: list[tuple[int, str, str]] = []
            for proc, out_p, err_p in procs:
                rc = proc.wait(timeout=180)
                results.append(
                    (
                        rc,
                        out_p.read_text(encoding="utf-8", errors="replace"),
                        err_p.read_text(encoding="utf-8", errors="replace"),
                    )
                )
            return results

        with tempfile.TemporaryDirectory(prefix="reg_t28_") as tmp:
            tmp_dir = Path(tmp)
            ws = tmp_dir / "ws"
            self._init_and_build_sample(ws)

            # (a) Fail-fast conflict detection (lock-timeout=0)
            results = _spawn_pair("0", tmp_dir, "ff")
            successes = [r for r in results if r[0] == 0]
            self.assertGreaterEqual(len(successes), 1, f"At least one concurrent build must succeed: {results}")
            for rc, out, err in results:
                if rc != 0:
                    payload = json.loads(out)
                    self.assertEqual(payload.get("status"), "LOCKED", f"Unexpected concurrent failure: {out} {err}")

            # (b) Explicit wait timeout serializes both cleanly
            ser_results = _spawn_pair("120", tmp_dir, "ser")
            (rc3, out3, err3), (rc4, out4, err4) = ser_results
            self.assertEqual(
                (rc3, rc4),
                (0, 0),
                f"p3=({rc3}) {out3}{err3}\np4=({rc4}) {out4}{err4}",
            )

            # Final workspace must remain completely valid & uncorrupted
            r_chk = _run_py(PRACTICUM, "check", "--dir", str(ws), "--profile", "draft", "--strict", "--json")
            self.assertEqual(r_chk.returncode, 0, r_chk.stdout + r_chk.stderr)

    # T29: Unmanaged staging / user files are refused for deletion and preserved intact
    def test_t29_unmanaged_files_in_staging_or_deliverables_preserved(self) -> None:
        with tempfile.TemporaryDirectory(prefix="reg_t29_") as tmp:
            ws = Path(tmp) / "ws"
            self._init_and_build_sample(ws)

            # Direct safe_rmtree guard on unmanaged staging directory
            staging = ws / ".staging_custom"
            staging.mkdir()
            user_file = staging / "important_notes.txt"
            user_file.write_text("KEEP-ME", encoding="utf-8")
            with self.assertRaises(WorkspaceSecurityError):
                safe_rmtree(staging, ws, preserve_unmanaged=True)
            self.assertTrue(user_file.is_file())
            self.assertEqual(user_file.read_text(encoding="utf-8"), "KEEP-ME")

            # Build must leave unmanaged legacy staging/prev dirs untouched
            fake_staging = ws / ".staging_deliverables"
            fake_staging.mkdir()
            (fake_staging / "keep_staging.txt").write_text("USER-STAGING", encoding="utf-8")
            r_b = _run_py(PRACTICUM, "build", "--dir", str(ws), "--encoding", "both", "--json")
            self.assertEqual(r_b.returncode, 0, r_b.stderr or r_b.stdout)
            self.assertEqual((fake_staging / "keep_staging.txt").read_text(encoding="utf-8"), "USER-STAGING")

            # Unmanaged 交付成品/ without .practicum-managed must refuse overwrite
            ws2 = Path(tmp) / "ws_unmanaged"
            _run_py(PRACTICUM, "init", "--title", "玩具进销存管理系统", "--out", str(ws2), "--with-sample")
            deliv2 = ws2 / "交付成品"
            deliv2.mkdir()
            keep2 = deliv2 / "my_manual_file.txt"
            keep2.write_text("DO-NOT-DELETE", encoding="utf-8")
            r_b2 = _run_py(PRACTICUM, "build", "--dir", str(ws2), "--encoding", "both", "--json")
            self.assertNotEqual(r_b2.returncode, 0)
            self.assertTrue(keep2.is_file())
            self.assertEqual(keep2.read_text(encoding="utf-8"), "DO-NOT-DELETE")

    # T30: DFD drawing and QA work 100% cleanly without typst on PATH
    def test_t30_dfd_drawing_and_qa_work_without_typst(self) -> None:
        env = _env_without_typst()
        self.assertIsNone(shutil.which("typst", path=env.get("PATH", "")))

        with tempfile.TemporaryDirectory(prefix="reg_t30_") as tmp:
            out_dir = Path(tmp) / "dfd_out"
            out_dir.mkdir()
            dfd_l0 = SAMPLE_VALID_DIR / "dfd_l0.json"

            # 1. Edraw DFD generation works without typst
            r_edraw = _run_py(
                GEN_EDRAW,
                "--mode",
                "dfd",
                "--spec",
                str(dfd_l0),
                "--out-edx",
                str(out_dir / "dfd_l0.edx"),
                "--out-svg",
                str(out_dir / "dfd_l0.svg"),
                env=env,
            )
            self.assertEqual(r_edraw.returncode, 0, r_edraw.stderr or r_edraw.stdout)
            self.assertTrue((out_dir / "dfd_l0.edx").is_file())
            self.assertTrue((out_dir / "dfd_l0.svg").is_file())

            # 2. QA check_artifacts passes release profile without typst
            r_qa = _run_py(
                CHECK_ART,
                "--dfd-dir",
                str(SAMPLE_VALID_DIR),
                "--er",
                str(SAMPLE_VALID_DIR / "er_global.json"),
                "--relations",
                str(SAMPLE_VALID_DIR / "relations.json"),
                "--profile",
                "release",
                "--json",
                env=env,
            )
            self.assertEqual(r_qa.returncode, 0, r_qa.stdout + r_qa.stderr)
            self.assertEqual(json.loads(r_qa.stdout).get("status"), "PASS")

            # 3. practicum build --only diagrams passes without typst
            ws = Path(tmp) / "ws"
            r_init = _run_py(PRACTICUM, "init", "--title", "无Typst测试", "--out", str(ws), "--with-sample", env=env)
            self.assertEqual(r_init.returncode, 0, r_init.stderr or r_init.stdout)
            r_diag = _run_py(PRACTICUM, "build", "--dir", str(ws), "--only", "diagrams", "--json", env=env)
            self.assertEqual(r_diag.returncode, 0, r_diag.stderr or r_diag.stdout)
            self.assertEqual(json.loads(r_diag.stdout)["stages"][0]["status"], "PASS")

    # T31: Non-UTF-8 environment (PYTHONUTF8=0, no PYTHONIOENCODING) handles Chinese CLI & IO
    def test_t31_chinese_cli_and_io_under_non_utf8_env(self) -> None:
        base_env = dict(os.environ)
        base_env["PYTHONUTF8"] = "0"
        base_env.pop("PYTHONIOENCODING", None)

        strict_c_env = dict(base_env)
        if os.name != "nt":
            strict_c_env["LC_ALL"] = "C"

        # 1. search_kb Chinese query (fresh index build under strict LC_ALL=C / PYTHONUTF8=0)
        with tempfile.TemporaryDirectory(prefix="reg_t31_kb_") as kb_tmp:
            kb_idx = Path(kb_tmp) / "kb-index.json"
            r_kb = _run_py(SEARCH_KB, "DFD 父子平衡", "--index", str(kb_idx), "--rebuild", "--json", env=strict_c_env)
            self.assertEqual(r_kb.returncode, 0, r_kb.stderr or r_kb.stdout)
            self.assertNotIn("UnicodeEncodeError", r_kb.stderr)
            self.assertNotIn("UnicodeDecodeError", r_kb.stderr)
            kb_data = json.loads(r_kb.stdout)
            self.assertTrue(kb_data.get("hits"))

        # 2. practicum init (strict LC_ALL=C / PYTHONUTF8=0) + check (PYTHONUTF8=0, no PYTHONIOENCODING)
        with tempfile.TemporaryDirectory(prefix="reg_t31_") as tmp:
            ws = Path(tmp) / "中文工作区"
            r_init = _run_py(
                PRACTICUM,
                "init",
                "--title",
                "玩具进销存管理系统",
                "--out",
                str(ws),
                "--with-sample",
                "--json",
                env=strict_c_env,
            )
            self.assertEqual(r_init.returncode, 0, r_init.stderr or r_init.stdout)
            self.assertNotIn("UnicodeEncodeError", r_init.stderr)
            self.assertNotIn("UnicodeDecodeError", r_init.stderr)
            self.assertEqual(json.loads(r_init.stdout)["title"], "玩具进销存管理系统")

            r_chk = _run_py(PRACTICUM, "check", "--dir", str(ws), "--profile", "draft", "--json", env=base_env)
            self.assertEqual(r_chk.returncode, 0, r_chk.stderr or r_chk.stdout)
            self.assertNotIn("UnicodeEncodeError", r_chk.stderr)
            self.assertNotIn("UnicodeDecodeError", r_chk.stderr)

        # 3. Direct cp1252 TextIOWrapper stream reconfiguration check
        raw = io.BytesIO()
        cp1252_stream = io.TextIOWrapper(raw, encoding="cp1252", errors="strict")
        ensure_utf8_stdio(streams=(cp1252_stream,))
        cp1252_stream.write("西北农林科技大学 数据库综合实践 玩具进销存管理系统")
        cp1252_stream.flush()
        self.assertEqual(raw.getvalue().decode("utf-8"), "西北农林科技大学 数据库综合实践 玩具进销存管理系统")

    # T32: Missing or corrupt build_manifest.json must fail check --profile release (MISSING/CORRUPT)
    def test_t32_missing_or_corrupt_build_manifest_fails_release(self) -> None:
        with tempfile.TemporaryDirectory(prefix="reg_t32_") as tmp:
            ws = Path(tmp) / "ws"
            self._init_and_build_sample(ws)
            bm_path = ws / "build_manifest.json"
            orig = bm_path.read_text(encoding="utf-8")

            # (a) Corrupt JSON syntax
            bm_path.write_text("{not valid json", encoding="utf-8")
            r_json = _run_py(PRACTICUM, "check", "--dir", str(ws), "--profile", "release", "--json")
            self.assertNotEqual(r_json.returncode, 0)
            d_json = json.loads(r_json.stdout)
            self.assertFalse(d_json["ok"])
            self.assertEqual(next(s for s in d_json["stages"] if s["stage"] == "artifact_integrity")["status"], "CORRUPT")

            # (b) Schema-invalid manifest
            bad = json.loads(orig)
            bad["unknown_field_should_fail"] = 123
            bm_path.write_text(json.dumps(bad, ensure_ascii=False), encoding="utf-8")
            r_schema = _run_py(PRACTICUM, "check", "--dir", str(ws), "--profile", "release", "--json")
            self.assertNotEqual(r_schema.returncode, 0)
            d_schema = json.loads(r_schema.stdout)
            self.assertFalse(d_schema["ok"])
            self.assertEqual(next(s for s in d_schema["stages"] if s["stage"] == "artifact_integrity")["status"], "CORRUPT")

            # (c) Deleted manifest
            bm_path.unlink()
            r_miss = _run_py(PRACTICUM, "check", "--dir", str(ws), "--profile", "release", "--json")
            self.assertNotEqual(r_miss.returncode, 0)
            d_miss = json.loads(r_miss.stdout)
            self.assertFalse(d_miss["ok"])
            self.assertNotEqual(d_miss["status"], "PASS")
            self.assertEqual(next(s for s in d_miss["stages"] if s["stage"] == "artifact_integrity")["status"], "MISSING")


if __name__ == "__main__":
    unittest.main()
