#!/usr/bin/env python3
"""Self-test suite for scripts/oracle/validate_oracle_sql.py and package_sql.py.

Uses only Python 3 stdlib (unittest + tempfile) so no temp files are left behind.
Run:
  python3 scripts/oracle/test_oracle_tools.py
"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from package_sql import _classify_file, init_bundle, package_from_dir
from validate_oracle_sql import RULE_CATEGORIES, VALID_RULE_CATEGORIES, validate_paths

VALIDATOR = SCRIPT_DIR / "validate_oracle_sql.py"
PACKAGER = SCRIPT_DIR / "package_sql.py"


def _codes(report: dict[str, object]) -> set[str]:
    return {item["code"] for item in report["issues"]}


def _write(tmp: Path, name: str, content: str) -> Path:
    p = tmp / name
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(content, encoding="utf-8")
    return p


class TestOracleValidatorPositive(unittest.TestCase):
    def test_init_skeleton_passes_strict(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            out_dir = Path(td) / "bundle"
            files = init_bundle(out_dir, "orcl", "campus.dmp")
            # 9 files inside UTF8/ + 1 sql_manifest.json at bundle root
            self.assertEqual(len(files), 10)
            utf8_dir = out_dir / "UTF8"
            self.assertTrue(utf8_dir.is_dir())
            self.assertFalse((out_dir / "GBK").exists())
            expected_variant = {
                "01_schema.sql",
                "02_data.sql",
                "03_objects.sql",
                "04_verify.sql",
                "run_all.sql",
                "run_all.bat",
                "run_windows_sqlplus.bat",
                "exp_backup.bat",
                "imp_restore.bat",
            }
            self.assertEqual({p.name for p in utf8_dir.iterdir()}, expected_variant)
            self.assertTrue((out_dir / "sql_manifest.json").is_file())
            manifest = json.loads((out_dir / "sql_manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["encoding_mode"], "utf8")
            self.assertIn("generated_at", manifest)
            self.assertIn("src_hashes", manifest)
            self.assertIn("UTF8/01_schema.sql", manifest["dist_files"])

            # Validate CLI with --strict and --json
            proc = subprocess.run(
                [sys.executable, str(VALIDATOR), str(out_dir), "--strict", "--json"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
            )
            self.assertEqual(proc.returncode, 0, f"stdout={proc.stdout}\nstderr={proc.stderr}")
            data = json.loads(proc.stdout)
            self.assertEqual(data["summary"]["error_count"], 0)
            self.assertEqual(data["summary"]["warning_count"], 0)
            self.assertEqual(data["summary"]["encoding_mode"], "utf8")
            self.assertEqual(data["summary"]["row_counts"]["LAB_EQUIPMENT"], 10)
            self.assertEqual(data["summary"]["row_counts"]["LAB_LOAN"], 10)
            self.assertEqual(data["summary"]["missing_categories"], [])

            # Check run_all.sql hardening (#16) and Windows .bat safe interactive templates
            run_all = (utf8_dir / "run_all.sql").read_text(encoding="utf-8")
            for needle in (
                "WHENEVER OSERROR EXIT FAILURE",
                "WHENEVER SQLERROR EXIT SQL.SQLCODE",
                "SET DEFINE OFF",
                "SET SERVEROUTPUT ON",
                "SPOOL",
                "@01_schema.sql",
                "@04_verify.sql",
                "SHOW ERRORS",
                "NLS_LANG",
                "user_objects",
                "status <> 'VALID'",
                "user_errors",
            ):
                self.assertIn(needle, run_all)
            for bat_name in ("run_all.bat", "run_windows_sqlplus.bat", "exp_backup.bat", "imp_restore.bat"):
                raw_bat = (utf8_dir / bat_name).read_bytes()
                bat_text = raw_bat.decode("ascii")
                self.assertIn(b"\r\n", raw_bat)
                self.assertNotIn(b"\n", raw_bat.replace(b"\r\n", b""))
                self.assertIn("chcp 65001 >nul", bat_text)
                self.assertIn('set "NLS_LANG=SIMPLIFIED CHINESE_CHINA.AL32UTF8"', bat_text)
                self.assertNotIn("<user>", bat_text)
                self.assertNotIn("<pass>", bat_text)
                self.assertIn("set /p DB_USER=", bat_text)
                self.assertIn("set /p DB_CONN=", bat_text)
                self.assertIn("exit /b %RC%", bat_text)
            run_bat = (utf8_dir / "run_all.bat").read_text(encoding="ascii")
            self.assertIn("sqlplus /nolog", run_bat)
            self.assertIn("CONNECT %DB_USER%@%DB_CONN%", run_bat)
            exp_bat = (utf8_dir / "exp_backup.bat").read_text(encoding="ascii")
            imp_bat = (utf8_dir / "imp_restore.bat").read_text(encoding="ascii")
            self.assertIn('owner="%DB_USER%"', exp_bat)
            self.assertIn("full=y ignore=y", imp_bat)
            self.assertNotIn("references/", exp_bat)
            self.assertNotIn("references/", imp_bat)
            self.assertNotIn("oracle-import-export.md", exp_bat)
            self.assertNotIn("oracle-import-export.md", imp_bat)

    def test_insert_all_row_counting(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = _write(
                Path(td),
                "data.sql",
                "SET DEFINE OFF;\n"
                "INSERT ALL\n"
                + "\n".join(f"  INTO book_item (id, title) VALUES ({i}, 'Book {i}')" for i in range(1, 13))
                + "\nSELECT 1 FROM dual;\nCOMMIT;\n",
            )
            report = validate_paths([str(p)], check_bundle=True)
            self.assertEqual(report["summary"]["row_counts"]["BOOK_ITEM"], 12)
            self.assertEqual(report["summary"]["error_count"], 0)
            self.assertNotIn("ORC-C01", _codes(report))

    def test_comments_and_strings_do_not_false_positive(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = _write(
                Path(td),
                "safe.sql",
                """SET DEFINE OFF;
-- Do not use AUTO_INCREMENT, DATETIME, LIMIT 5, ENGINE=InnoDB, `id`
/* SIGNAL SQLSTATE ENUM('a') INT(11) UNSIGNED DELIMITER */
SELECT 'LIMIT 10 DATETIME AUTO_INCREMENT `x` R&D' AS note FROM dual;
""",
            )
            report = validate_paths([str(p)], check_bundle=False)
            self.assertEqual(report["summary"]["error_count"], 0)
            self.assertEqual(report["summary"]["warning_count"], 0)

    def test_valid_bulk_collect_limit_and_compound_trigger_and_instead_of(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = _write(
                Path(td),
                "plsql_ok.sql",
                """SET DEFINE OFF;
CREATE OR REPLACE PROCEDURE sp_batch AS
    CURSOR c_emp IS SELECT equip_id FROM lab_equipment;
    TYPE t_ids IS TABLE OF lab_equipment.equip_id%TYPE;
    v_ids t_ids;
BEGIN
    OPEN c_emp;
    FETCH c_emp BULK COLLECT INTO v_ids LIMIT 100;
    CLOSE c_emp;
END sp_batch;
/

CREATE OR REPLACE TRIGGER trg_view_ins
INSTEAD OF INSERT ON v_active_loans
FOR EACH ROW
BEGIN
    INSERT INTO v_active_loans (loan_id) VALUES (:NEW.loan_id);
END trg_view_ins;
/

CREATE OR REPLACE TRIGGER trg_emp_cmp
FOR UPDATE ON lab_equipment
COMPOUND TRIGGER
    BEFORE EACH ROW IS
    BEGIN
        NULL;
    END BEFORE EACH ROW;
    AFTER STATEMENT IS
    BEGIN
        UPDATE lab_equipment SET status = status WHERE 1 = 0;
    END AFTER STATEMENT;
END trg_emp_cmp;
/
""",
            )
            report = validate_paths([str(p)], check_bundle=False)
            self.assertEqual(report["summary"]["error_count"], 0, report["issues"])
            self.assertEqual(report["summary"]["warning_count"], 0, report["issues"])

    def test_nested_plsql_blocks_with_case_if_loop(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = _write(
                Path(td),
                "nested.sql",
                """SET DEFINE OFF;
DECLARE
    v_x NUMBER := 1;
    v_label VARCHAR2(20);
BEGIN
    IF v_x = 1 THEN
        FOR i IN 1..3 LOOP
            SELECT CASE WHEN i = 1 THEN 'one' ELSE 'many' END AS lbl
              INTO v_label
              FROM dual;
            CASE v_x
                WHEN 1 THEN NULL;
                ELSE NULL;
            END CASE;
        END LOOP;
    END IF;
    BEGIN
        NULL;
    END;
END;
/
""",
            )
            report = validate_paths([str(p)], check_bundle=False)
            self.assertEqual(report["summary"]["error_count"], 0, report["issues"])
            self.assertEqual(report["summary"]["warning_count"], 0, report["issues"])

    def test_before_trigger_assigning_new_and_logging_other_table_is_clean(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = _write(
                Path(td),
                "trg_ok.sql",
                """SET DEFINE OFF;
CREATE OR REPLACE TRIGGER trg_salary_floor
BEFORE INSERT OR UPDATE ON sal_teach
FOR EACH ROW
BEGIN
    IF :NEW.job = 'PROFESSOR' AND :NEW.sal < 4000 THEN
        :NEW.sal := 4000;
    END IF;
    INSERT INTO sal_teach_log (eno) VALUES (:NEW.eno);
END trg_salary_floor;
/
""",
            )
            report = validate_paths([str(p)], check_bundle=False)
            self.assertEqual(report["summary"]["error_count"], 0, report["issues"])
            self.assertNotIn("ORC-M01", _codes(report))


class TestOracleValidatorNegative(unittest.TestCase):
    def test_all_dialect_redlines(self) -> None:
        bad_sql = """DELIMITER //
CREATE TABLE IF NOT EXISTS `orders` (
    id INT(11) UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    qty INT,
    memo VARCHAR(50),
    created_at DATETIME,
    state ENUM('open', 'closed')
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
SELECT * FROM orders LIMIT 10;
CREATE OR REPLACE PROCEDURE sp_bad AS
BEGIN
    SIGNAL SQLSTATE '45000';
END sp_bad;
/
"""
        with tempfile.TemporaryDirectory() as td:
            p = _write(Path(td), "bad_dialect.sql", bad_sql)
            report = validate_paths([str(p)], check_bundle=False)
            codes = _codes(report)
            for expected in (
                "ORC-D01",  # AUTO_INCREMENT
                "ORC-D02",  # DATETIME
                "ORC-D03",  # LIMIT
                "ORC-D04",  # ENGINE= / DEFAULT CHARSET=
                "ORC-D05",  # UNSIGNED
                "ORC-D06",  # DELIMITER
                "ORC-D07",  # backtick
                "ORC-D08",  # SIGNAL SQLSTATE
                "ORC-D09",  # CREATE TABLE IF NOT EXISTS
                "ORC-D10",  # ENUM(
                "ORC-D11",  # INT(11)
                "ORC-D12",  # bare INT
                "ORC-D13",  # VARCHAR(
            ):
                self.assertIn(expected, codes, f"Missing {expected}; got {codes}")

    def test_missing_slash_on_plsql_units_and_anon_block(self) -> None:
        sql = """SET DEFINE OFF;
CREATE OR REPLACE PROCEDURE sp_no_slash AS
BEGIN
    NULL;
END sp_no_slash;

CREATE OR REPLACE FUNCTION fn_no_slash RETURN NUMBER AS
BEGIN
    RETURN 1;
END fn_no_slash;

CREATE OR REPLACE PACKAGE pkg_no_slash AS
    PROCEDURE p1;
END pkg_no_slash;

CREATE OR REPLACE TRIGGER trg_no_slash
BEFORE INSERT ON lab_loan
FOR EACH ROW
BEGIN
    NULL;
END trg_no_slash;

DECLARE
    v NUMBER := 1;
BEGIN
    DBMS_OUTPUT.PUT_LINE(v);
END;
"""
        with tempfile.TemporaryDirectory() as td:
            p = _write(Path(td), "no_slash.sql", sql)
            report = validate_paths([str(p)], check_bundle=False)
            h01 = [i for i in report["issues"] if i["code"] == "ORC-H01"]
            h02 = [i for i in report["issues"] if i["code"] == "ORC-H02"]
            self.assertEqual(len(h01), 4, f"Expected 4 ORC-H01, got {h01}")
            self.assertEqual(len(h02), 1, f"Expected 1 ORC-H02, got {h02}")

    def test_missing_commit_and_unescaped_ampersand(self) -> None:
        sql = """INSERT INTO lab_equipment (equip_id, equip_name) VALUES ('EQ0099', 'R&D Scope');
"""
        with tempfile.TemporaryDirectory() as td:
            p = _write(Path(td), "no_commit.sql", sql)
            report = validate_paths([str(p)], check_bundle=False)
            codes = _codes(report)
            self.assertIn("ORC-H03", codes)
            self.assertIn("ORC-H04", codes)

    def test_trigger_mutating_table_commit_and_ddl(self) -> None:
        sql = """SET DEFINE OFF;
CREATE OR REPLACE TRIGGER trg_mutating
AFTER UPDATE ON sal_teach
FOR EACH ROW
DECLARE
    v_avg NUMBER;
BEGIN
    SELECT AVG(sal) INTO v_avg FROM sal_teach;
    UPDATE sal_teach SET sal = v_avg WHERE eno = :NEW.eno;
    INSERT INTO sal_teach (eno) VALUES ('X1');
    DELETE FROM sal_teach WHERE eno = 'X2';
    CREATE TABLE tmp_log (id NUMBER);
    COMMIT;
END trg_mutating;
/
"""
        with tempfile.TemporaryDirectory() as td:
            p = _write(Path(td), "bad_trigger.sql", sql)
            report = validate_paths([str(p)], check_bundle=False)
            m01 = [i for i in report["issues"] if i["code"] == "ORC-M01"]
            self.assertEqual(len(m01), 4, f"Expected 4 ORA-04091 hits, got {m01}")
            codes = _codes(report)
            self.assertIn("ORC-H05", codes)
            self.assertIn("ORC-H06", codes)

    def test_row_counts_out_of_range_and_missing_categories_and_dummy_data(self) -> None:
        sql = """SET DEFINE OFF;
CREATE TABLE t_few (id NUMBER(5) CONSTRAINT pk_t_few PRIMARY KEY, name VARCHAR2(20));
CREATE TABLE t_many (id NUMBER(5));
""" + "\n".join(f"INSERT INTO t_few VALUES ({i}, '张三');" for i in range(1, 4)) + "\n" + "\n".join(
            f"INSERT INTO t_many VALUES ({i});" for i in range(1, 22)
        ) + "\nCOMMIT;\n"
        with tempfile.TemporaryDirectory() as td:
            p = _write(Path(td), "counts.sql", sql)
            report = validate_paths([str(p)], check_bundle=True)
            codes = _codes(report)
            self.assertIn("ORC-C01", codes)
            self.assertIn("ORC-C02", codes)
            self.assertIn("ORC-C03", codes)
            self.assertIn("ORC-Q01", codes)
            missing = set(report["summary"]["missing_categories"])
            self.assertEqual(missing, {"indexes", "views", "procedures", "triggers"})
            self.assertEqual(report["summary"]["row_counts"]["T_FEW"], 3)
            self.assertEqual(report["summary"]["row_counts"]["T_MANY"], 21)

    def test_cli_exit_codes(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            warn_only = _write(
                Path(td),
                "warn.sql",
                "SET DEFINE OFF;\nCREATE TABLE t1 (id NUMBER(5) PRIMARY KEY);\n",
            )
            r_ok = subprocess.run(
                [sys.executable, str(VALIDATOR), str(warn_only)],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
            )
            self.assertEqual(r_ok.returncode, 0)
            r_strict = subprocess.run(
                [sys.executable, str(VALIDATOR), str(warn_only), "--strict"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
            )
            self.assertEqual(r_strict.returncode, 2)

            err_file = _write(Path(td), "err.sql", "SELECT * FROM dual LIMIT 1;\n")
            r_err = subprocess.run(
                [sys.executable, str(VALIDATOR), str(err_file)],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
            )
            self.assertEqual(r_err.returncode, 1)


class TestOraclePackager(unittest.TestCase):
    def test_from_dir_packages_clean_bundle_and_rejects_dirty(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            src = base / "src"
            # Generate valid SQL via init_bundle, copy into custom-named files
            init_bundle(base / "seed", "orcl", "x.dmp")
            seed_dir = base / "seed" / "UTF8"
            src.mkdir()
            (src / "tables_def.sql").write_text((seed_dir / "01_schema.sql").read_text(encoding="utf-8"), encoding="utf-8")
            (src / "load_records.sql").write_text((seed_dir / "02_data.sql").read_text(encoding="utf-8"), encoding="utf-8")
            (src / "views_and_triggers.sql").write_text((seed_dir / "03_objects.sql").read_text(encoding="utf-8"), encoding="utf-8")
            (src / "checks.sql").write_text((seed_dir / "04_verify.sql").read_text(encoding="utf-8"), encoding="utf-8")

            out = base / "packaged"
            proc = subprocess.run(
                [sys.executable, str(PACKAGER), "--from-dir", str(src), "--out-dir", str(out), "--strict"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
            )
            self.assertEqual(proc.returncode, 0, f"stdout={proc.stdout}\nstderr={proc.stderr}")
            self.assertIn("CREATE TABLE lab_equipment", (out / "UTF8" / "01_schema.sql").read_text(encoding="utf-8"))
            self.assertIn("INSERT INTO lab_equipment", (out / "UTF8" / "02_data.sql").read_text(encoding="utf-8"))
            self.assertIn("CREATE OR REPLACE TRIGGER", (out / "UTF8" / "03_objects.sql").read_text(encoding="utf-8"))
            self.assertIn("sp_count_open_loans", (out / "UTF8" / "04_verify.sql").read_text(encoding="utf-8"))

            # Re-validate packaged output with --strict
            val = validate_paths([str(out)], check_bundle=True)
            self.assertEqual(val["summary"]["error_count"], 0, val["issues"])
            self.assertEqual(val["summary"]["warning_count"], 0, val["issues"])

            # Dirty source rejected without --force
            dirty = base / "dirty"
            _write(dirty, "bad.sql", "CREATE TABLE t (id INT(11) AUTO_INCREMENT);\n")
            _written, report, code = package_from_dir(dirty, base / "dirty_out", "orcl", "x.dmp")
            self.assertEqual(code, 1)
            self.assertIsNotNone(report)
            self.assertFalse((base / "dirty_out").exists())

            # Allowed with --force
            written_f, _report_f, code_f = package_from_dir(dirty, base / "dirty_out", "orcl", "x.dmp", force=True)
            self.assertEqual(code_f, 0)
            self.assertEqual(len(written_f), 10)


class TestOracleEncoding(unittest.TestCase):
    def _make_chinese_src(self, src: Path, extra_memo: str = "正常仪器设备") -> None:
        src.mkdir(parents=True, exist_ok=True)
        _write(
            src,
            "01_schema.sql",
            """-- Encoding: UTF-8 (AL32UTF8)
SET DEFINE OFF;
CREATE TABLE lab_device (
    dev_id   CHAR(6)       CONSTRAINT pk_lab_device PRIMARY KEY,
    dev_name VARCHAR2(80)  CONSTRAINT nn_dev_name NOT NULL,
    memo     VARCHAR2(120)
);
COMMENT ON TABLE lab_device IS '实验室设备台账';
""",
        )
        rows = "\n".join(
            f"INSERT INTO lab_device (dev_id, dev_name, memo) VALUES ('DV{i:04d}', '示波器第{i}号机', '{extra_memo}-{i}');"
            for i in range(1, 11)
        )
        _write(
            src,
            "02_data.sql",
            f"""-- Encoding: UTF-8 (AL32UTF8)
SET DEFINE OFF;
{rows}
COMMIT;
""",
        )
        _write(
            src,
            "03_objects.sql",
            """-- Encoding: UTF-8 (AL32UTF8)
SET DEFINE OFF;
CREATE INDEX idx_lab_device_name ON lab_device (dev_name);
CREATE OR REPLACE VIEW v_lab_device AS SELECT dev_id, dev_name FROM lab_device;
CREATE OR REPLACE PROCEDURE sp_ping(p_cnt OUT NUMBER) AS
BEGIN
    SELECT COUNT(*) INTO p_cnt FROM lab_device;
END sp_ping;
/
CREATE OR REPLACE TRIGGER trg_lab_device_bi
BEFORE INSERT ON lab_device
FOR EACH ROW
BEGIN
    IF :NEW.memo IS NULL THEN
        :NEW.memo := '无备注';
    END IF;
END trg_lab_device_bi;
/
""",
        )
        _write(
            src,
            "04_verify.sql",
            """-- Encoding: UTF-8 (AL32UTF8)
SET DEFINE OFF;
SELECT COUNT(*) FROM lab_device;
""",
        )

    def test_encoding_utf8_utf8bom_gbk_and_both_round_trip(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            src = base / "src"
            self._make_chinese_src(src, extra_memo="陕西杨陵农林实验室")

            # 1. utf8 -> only UTF8/ + sql_manifest.json
            out_utf8 = base / "out_utf8"
            r_utf8 = subprocess.run(
                [sys.executable, str(PACKAGER), "--from-dir", str(src), "--out-dir", str(out_utf8), "--encoding", "utf8", "--strict"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
            )
            self.assertEqual(r_utf8.returncode, 0, r_utf8.stderr)
            self.assertTrue((out_utf8 / "UTF8").is_dir())
            self.assertFalse((out_utf8 / "GBK").exists())
            raw_data_utf8 = (out_utf8 / "UTF8" / "02_data.sql").read_bytes()
            self.assertFalse(raw_data_utf8.startswith(b"\xef\xbb\xbf"))
            self.assertNotIn(b"\r\n", raw_data_utf8)
            self.assertIn("陕西杨陵农林实验室", raw_data_utf8.decode("utf-8"))
            self.assertEqual(validate_paths([str(out_utf8)], check_bundle=True)["summary"]["warning_count"], 0)

            # 2. utf8-bom -> only UTF8/ with BOM
            out_bom = base / "out_bom"
            r_bom = subprocess.run(
                [sys.executable, str(PACKAGER), "--from-dir", str(src), "--out-dir", str(out_bom), "--encoding", "utf8-bom", "--strict"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
            )
            self.assertEqual(r_bom.returncode, 0, r_bom.stderr)
            self.assertTrue((out_bom / "UTF8").is_dir())
            self.assertFalse((out_bom / "GBK").exists())
            for sql_name in ("01_schema.sql", "02_data.sql", "03_objects.sql", "04_verify.sql", "run_all.sql"):
                raw = (out_bom / "UTF8" / sql_name).read_bytes()
                self.assertTrue(raw.startswith(b"\xef\xbb\xbf"), f"Missing BOM in {sql_name}")
            self.assertIn("示波器第10号机", (out_bom / "UTF8" / "02_data.sql").read_bytes().decode("utf-8-sig"))
            val_bom = validate_paths([str(out_bom)], check_bundle=True)
            self.assertEqual(val_bom["summary"]["error_count"], 0, val_bom["issues"])
            self.assertEqual(val_bom["summary"]["warning_count"], 0, val_bom["issues"])
            self.assertEqual(val_bom["summary"]["row_counts"]["LAB_DEVICE"], 10)

            # 3. gbk -> ONLY GBK/ (must NOT write to UTF8/!), manifest records gbk, validator passes with 0 err/warn
            out_gbk = base / "out_gbk"
            r_gbk = subprocess.run(
                [sys.executable, str(PACKAGER), "--from-dir", str(src), "--out-dir", str(out_gbk), "--encoding", "gbk", "--strict"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
            )
            self.assertEqual(r_gbk.returncode, 0, r_gbk.stderr)
            self.assertTrue((out_gbk / "GBK").is_dir())
            self.assertFalse((out_gbk / "UTF8").exists())
            m_gbk = json.loads((out_gbk / "sql_manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(m_gbk["encoding_mode"], "gbk")
            self.assertEqual(m_gbk["dist_files"]["GBK/02_data.sql"]["encoding"], "gbk")
            raw_gbk = (out_gbk / "GBK" / "02_data.sql").read_bytes()
            self.assertIn(b"\r\n", raw_gbk)
            self.assertNotIn(b"\n", raw_gbk.replace(b"\r\n", b""))
            self.assertIn("陕西杨陵农林实验室", raw_gbk.decode("gbk", errors="strict"))
            for bat_name in ("run_all.bat", "run_windows_sqlplus.bat", "exp_backup.bat", "imp_restore.bat"):
                raw_bat = (out_gbk / "GBK" / bat_name).read_bytes()
                bat_text = raw_bat.decode("ascii")
                self.assertIn(b"\r\n", raw_bat)
                self.assertNotIn(b"\n", raw_bat.replace(b"\r\n", b""))
                self.assertIn("chcp 936 >nul", bat_text)
                self.assertIn('set "NLS_LANG=SIMPLIFIED CHINESE_CHINA.ZHS16GBK"', bat_text)
                self.assertNotIn("<user>", bat_text)
                self.assertNotIn("<pass>", bat_text)
            # Auto-reads sql_manifest.json -> 0 errors and 0 warnings in official gbk mode!
            val_gbk = validate_paths([str(out_gbk)], check_bundle=True)
            self.assertEqual(val_gbk["summary"]["error_count"], 0, val_gbk["issues"])
            self.assertEqual(val_gbk["summary"]["warning_count"], 0, val_gbk["issues"])
            self.assertEqual(val_gbk["summary"]["encoding_mode"], "gbk")
            # Direct validation of GBK/ subdir also reads parent sql_manifest.json cleanly
            val_gbk_sub = validate_paths([str(out_gbk / "GBK")], check_bundle=True)
            self.assertEqual(val_gbk_sub["summary"]["error_count"], 0, val_gbk_sub["issues"])
            self.assertEqual(val_gbk_sub["summary"]["warning_count"], 0, val_gbk_sub["issues"])

            # 4. both -> UTF8/ + GBK/ + sql_manifest.json
            out_both = base / "out_both"
            r_both = subprocess.run(
                [sys.executable, str(PACKAGER), "--from-dir", str(src), "--out-dir", str(out_both), "--encoding", "both", "--strict", "--json"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
            )
            self.assertEqual(r_both.returncode, 0, r_both.stderr)
            payload = json.loads(r_both.stdout)
            self.assertEqual(payload["encoding"], "both")
            self.assertEqual(len(payload["files"]), 19)  # 9 UTF8 + 9 GBK + 1 sql_manifest.json
            self.assertTrue((out_both / "UTF8").is_dir())
            self.assertTrue((out_both / "GBK").is_dir())
            primary_text = (out_both / "UTF8" / "02_data.sql").read_bytes().decode("utf-8", errors="strict")
            mirror_bytes = (out_both / "GBK" / "02_data.sql").read_bytes()
            self.assertIn(b"\r\n", mirror_bytes)
            self.assertNotIn(b"\n", mirror_bytes.replace(b"\r\n", b""))
            mirror_text = mirror_bytes.decode("gbk", errors="strict")
            self.assertEqual(primary_text, mirror_text.replace("\r\n", "\n"))
            self.assertIn("AL32UTF8", (out_both / "UTF8" / "run_all.bat").read_text(encoding="ascii"))
            self.assertIn("ZHS16GBK", (out_both / "GBK" / "run_all.bat").read_text(encoding="ascii"))

            # Validating parent dir does not double-count or emit mixed-encoding noise
            val_both = validate_paths([str(out_both)], check_bundle=True)
            self.assertEqual(val_both["summary"]["error_count"], 0, val_both["issues"])
            self.assertEqual(val_both["summary"]["warning_count"], 0, val_both["issues"])
            self.assertEqual(val_both["summary"]["row_counts"]["LAB_DEVICE"], 10)
            self.assertEqual(len(val_both["summary"]["mirror_files"]), 5)

            # Corrupting a GBK/ mirror file is still caught as ORC-E01
            (out_both / "GBK" / "02_data.sql").write_bytes(b"-- broken \xff\xfe\r\n")
            val_corrupt = validate_paths([str(out_both)], check_bundle=True)
            self.assertIn("ORC-E01", _codes(val_corrupt))

    def test_gbk_rejects_unencodable_emoji_loudly(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            src = base / "emoji_src"
            self._make_chinese_src(src, extra_memo="实验设备🚀测试")

            for mode in ("gbk", "both"):
                out_dir = base / f"out_{mode}"
                proc = subprocess.run(
                    [sys.executable, str(PACKAGER), "--from-dir", str(src), "--out-dir", str(out_dir), "--encoding", mode],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    check=False,
                )
                self.assertNotEqual(proc.returncode, 0)
                self.assertIn("U+1F680", proc.stderr)
                self.assertIn("02_data.sql", proc.stderr)
                self.assertFalse(out_dir.exists(), f"{out_dir} should not be created on GBK encoding failure")

    def test_validator_detects_garble_mixed_encoding_and_missing_nls_lang(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)

            # U+FFFD replacement char -> ORC-E01
            garbled = _write(base, "garbled.sql", "SET DEFINE OFF;\nSELECT '乱码\ufffd字符' FROM dual;\n")
            r_garble = validate_paths([str(garbled)], check_bundle=False)
            self.assertIn("ORC-E01", _codes(r_garble))
            e01 = [i for i in r_garble["issues"] if i["code"] == "ORC-E01"][0]
            self.assertEqual(e01["line"], 2)

            # Invalid raw bytes -> ORC-E01
            bad_bytes = base / "bad_bytes.sql"
            bad_bytes.write_bytes(b"SET DEFINE OFF;\nSELECT '\xff\xfe' FROM dual;\n")
            r_bytes = validate_paths([str(bad_bytes)], check_bundle=False)
            self.assertIn("ORC-E01", _codes(r_bytes))

            # Mixed encoding (UTF-8 + GBK in same dir) -> ORC-E02 + ORC-E03
            mixed_dir = base / "mixed"
            mixed_dir.mkdir()
            (mixed_dir / "a.sql").write_text("SET DEFINE OFF;\n-- UTF-8\nSELECT '中文甲' FROM dual;\n", encoding="utf-8")
            (mixed_dir / "b.sql").write_bytes("SET DEFINE OFF;\nSELECT '中文乙' FROM dual;\n".encode("gbk"))
            r_mixed = validate_paths([str(mixed_dir)], check_bundle=True)
            mixed_codes = _codes(r_mixed)
            self.assertIn("ORC-E02", mixed_codes)
            self.assertIn("ORC-E03", mixed_codes)

            # Chinese text without NLS_LANG / encoding note -> ORC-E04
            no_note_dir = base / "no_note"
            _write(no_note_dir, "data.sql", "SET DEFINE OFF;\nSELECT '西北农林科技大学' FROM dual;\n")
            r_no_note = validate_paths([str(no_note_dir)], check_bundle=True)
            self.assertIn("ORC-E04", _codes(r_no_note))

            # Adding sibling run_windows_sqlplus.bat with NLS_LANG clears ORC-E04
            (no_note_dir / "run_windows_sqlplus.bat").write_text(
                "@echo off\r\nchcp 65001 >nul\r\nset NLS_LANG=SIMPLIFIED CHINESE_CHINA.AL32UTF8\r\n",
                encoding="ascii",
            )
            r_with_bat = validate_paths([str(no_note_dir)], check_bundle=True)
            self.assertNotIn("ORC-E04", _codes(r_with_bat))

    def test_from_dir_reads_gbk_source_without_mojibake(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            src = base / "gbk_src"
            self._make_chinese_src(src, extra_memo="机房导入中文")
            # Re-encode all source files as GBK
            for p in src.glob("*.sql"):
                text = p.read_text(encoding="utf-8")
                p.write_bytes(text.encode("gbk"))

            out = base / "repackaged"
            written, _report, code = package_from_dir(src, out, "orcl", "backup.dmp", encoding="both")
            self.assertEqual(code, 0)
            self.assertEqual(len(written), 19)
            self.assertIn("机房导入中文", (out / "UTF8" / "02_data.sql").read_text(encoding="utf-8"))
            self.assertIn("机房导入中文", (out / "GBK" / "02_data.sql").read_bytes().decode("gbk"))
            self.assertNotIn("\ufffd", (out / "UTF8" / "02_data.sql").read_text(encoding="utf-8"))


class TestOracleDdlDmlSemantics(unittest.TestCase):
    def test_orc_d14_bare_date_literal_vs_to_date(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            bad = _write(
                Path(td),
                "bad_date.sql",
                """SET DEFINE OFF;
CREATE TABLE ev (
    id NUMBER(5) PRIMARY KEY,
    d1 DATE NOT NULL,
    t1 TIMESTAMP(6)
);
INSERT INTO ev (id, d1, t1) VALUES (1, '2026-12-26', '2026-12-26 14:30:00');
INSERT INTO ev (id, d1, t1) VALUES (2, '2026/12/27', TO_TIMESTAMP('2026-12-27 09:00:00', 'YYYY-MM-DD HH24:MI:SS'));
COMMIT;
""",
            )
            r_bad = validate_paths([str(bad)], check_bundle=False)
            d14 = [i for i in r_bad["issues"] if i["code"] == "ORC-D14"]
            self.assertEqual(len(d14), 3, d14)
            self.assertTrue(all(i["severity"] == "ERROR" for i in d14))

            good = _write(
                Path(td),
                "good_date.sql",
                """SET DEFINE OFF;
CREATE TABLE ev (
    id NUMBER(5) PRIMARY KEY,
    d1 DATE NOT NULL,
    t1 TIMESTAMP(6)
);
INSERT INTO ev (id, d1, t1) VALUES (1, TO_DATE('2026-12-26', 'YYYY-MM-DD'), TO_TIMESTAMP('2026-12-26 14:30:00', 'YYYY-MM-DD HH24:MI:SS'));
INSERT INTO ev (id, d1, t1) VALUES (2, DATE '2026-12-27', SYSTIMESTAMP);
INSERT INTO ev (id, d1, t1) VALUES (3, SYSDATE, NULL);
COMMIT;
""",
            )
            r_good = validate_paths([str(good)], check_bundle=False)
            self.assertEqual(r_good["summary"]["error_count"], 0, r_good["issues"])

    def test_orc_d15_utf8_byte_length_and_char_semantics(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            bad = _write(
                Path(td),
                "bad_len.sql",
                """SET DEFINE OFF;
CREATE TABLE member_t (
    id VARCHAR2(10) PRIMARY KEY,
    nm VARCHAR2(12) NOT NULL,
    code CHAR(3) NOT NULL,
    nm_char VARCHAR2(8 CHAR)
);
-- '超长中文姓名测试' is 8 chars = 24 UTF-8 bytes > VARCHAR2(12 BYTE)
INSERT INTO member_t (id, nm, code, nm_char) VALUES ('M1', '超长中文姓名测试', '中文', '超长中文姓名测试');
-- '超长中文姓名测试多' is 9 chars > VARCHAR2(8 CHAR)
INSERT INTO member_t (id, nm, code, nm_char) VALUES ('M2', '周明轩', 'ABC', '超长中文姓名测试多');
COMMIT;
""",
            )
            r_bad = validate_paths([str(bad)], check_bundle=False)
            d15 = [i for i in r_bad["issues"] if i["code"] == "ORC-D15"]
            self.assertEqual(len(d15), 3, d15)
            self.assertTrue(all(i["severity"] == "ERROR" for i in d15))

            good = _write(
                Path(td),
                "good_len.sql",
                """SET DEFINE OFF;
CREATE TABLE member_t (
    id VARCHAR2(10) PRIMARY KEY,
    nm VARCHAR2(12) NOT NULL,
    code CHAR(6) NOT NULL,
    nm_char VARCHAR2(8 CHAR)
);
INSERT INTO member_t (id, nm, code, nm_char) VALUES ('M1', '周明轩林', '中文', '超长中文姓名测试');
COMMIT;
""",
            )
            r_good = validate_paths([str(good)], check_bundle=False)
            self.assertEqual(r_good["summary"]["error_count"], 0, r_good["issues"])

    def test_orc_i01_i02_i03_fk_pk_and_insert_order(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            # I01: missing parent table & missing parent column
            i01 = _write(
                Path(td),
                "i01.sql",
                """SET DEFINE OFF;
CREATE TABLE parent_ok (id VARCHAR2(10) PRIMARY KEY);
CREATE TABLE child_bad (
    cid VARCHAR2(10) PRIMARY KEY,
    p_ghost VARCHAR2(10) REFERENCES non_existent_parent(id),
    p_badcol VARCHAR2(10) REFERENCES parent_ok(no_such_col)
);
""",
            )
            r_i01 = validate_paths([str(i01)], check_bundle=False)
            e_i01 = [i for i in r_i01["issues"] if i["code"] == "ORC-I01"]
            self.assertEqual(len(e_i01), 2, e_i01)
            self.assertTrue(all(i["severity"] == "ERROR" for i in e_i01))

            # I02: duplicate PK (single, composite, numeric normalization, INSERT ALL)
            i02 = _write(
                Path(td),
                "i02.sql",
                """SET DEFINE OFF;
CREATE TABLE t_pk (id VARCHAR2(10) PRIMARY KEY, nm VARCHAR2(20));
CREATE TABLE t_comp (a NUMBER(5), b VARCHAR2(10), PRIMARY KEY (a, b));
INSERT INTO t_pk VALUES ('P1', 'Alice');
INSERT INTO t_pk VALUES ('P1', 'Bob');
INSERT ALL
  INTO t_comp (a, b) VALUES (1, 'X')
  INTO t_comp (a, b) VALUES (1.00, 'X')
SELECT 1 FROM dual;
COMMIT;
""",
            )
            r_i02 = validate_paths([str(i02)], check_bundle=False)
            e_i02 = [i for i in r_i02["issues"] if i["code"] == "ORC-I02"]
            self.assertEqual(len(e_i02), 2, e_i02)
            self.assertTrue(all(i["severity"] == "ERROR" for i in e_i02))

            # I03: child before parent & missing parent PK & valid NULL FK / parent-first
            i03_bad = _write(
                Path(td),
                "i03_bad.sql",
                """SET DEFINE OFF;
CREATE TABLE p_parent (id VARCHAR2(10) PRIMARY KEY, code VARCHAR2(10) UNIQUE);
CREATE TABLE p_child (
    cid VARCHAR2(10) PRIMARY KEY,
    pid VARCHAR2(10) REFERENCES p_parent(id),
    pcode VARCHAR2(10),
    CONSTRAINT fk_pcode FOREIGN KEY (pcode) REFERENCES p_parent(code)
);
INSERT INTO p_child (cid, pid, pcode) VALUES ('C1', 'P1', NULL);
INSERT INTO p_child (cid, pid, pcode) VALUES ('C2', 'P999', 'NOPE');
INSERT INTO p_parent (id, code) VALUES ('P1', 'K1');
COMMIT;
""",
            )
            r_i03 = validate_paths([str(i03_bad)], check_bundle=False)
            e_i03 = [i for i in r_i03["issues"] if i["code"] == "ORC-I03"]
            self.assertEqual(len(e_i03), 3, e_i03)  # C1 late P1 + C2 missing P999 + C2 missing NOPE
            self.assertTrue(all(i["severity"] == "ERROR" for i in e_i03))

            # Valid parent-first + NULL self-FK + identity PK parent
            i03_ok = _write(
                Path(td),
                "i03_ok.sql",
                """SET DEFINE OFF;
CREATE TABLE p_parent (
    id NUMBER(10) GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
    code VARCHAR2(10) UNIQUE,
    boss_id NUMBER(10) REFERENCES p_parent(id)
);
CREATE TABLE p_child (
    cid VARCHAR2(10) PRIMARY KEY,
    pid NUMBER(10) REFERENCES p_parent(id),
    pcode VARCHAR2(10) REFERENCES p_parent(code)
);
INSERT INTO p_parent (code, boss_id) VALUES ('K1', NULL);
INSERT INTO p_child (cid, pid, pcode) VALUES ('C1', 1, 'K1');
COMMIT;
""",
            )
            r_ok = validate_paths([str(i03_ok)], check_bundle=False)
            self.assertEqual(r_ok["summary"]["error_count"], 0, r_ok["issues"])

            # Values containing commas inside quotes must parse cleanly
            commas = _write(
                Path(td),
                "commas.sql",
                """SET DEFINE OFF;
CREATE TABLE note_t (id VARCHAR2(10) PRIMARY KEY, txt VARCHAR2(40), dt DATE);
INSERT INTO note_t (id, txt, dt) VALUES ('N1', 'hello, world (test)', TO_DATE('2026-12-26', 'YYYY-MM-DD'));
COMMIT;
""",
            )
            r_commas = validate_paths([str(commas)], check_bundle=False)
            self.assertEqual(r_commas["summary"]["error_count"], 0, r_commas["issues"])

    def test_orc_i04_duplicate_index_on_pk_or_unique(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = _write(
                Path(td),
                "dup_idx.sql",
                """SET DEFINE OFF;
CREATE TABLE orders_t (
    ord_id VARCHAR2(12) CONSTRAINT pk_orders_t PRIMARY KEY,
    ord_no VARCHAR2(20),
    memo   VARCHAR2(50),
    CONSTRAINT uq_ord_no UNIQUE (ord_no, memo)
);
CREATE INDEX idx_dup_pk ON orders_t (ord_id);
CREATE UNIQUE INDEX idx_dup_uk ON orders_t (ord_no, memo DESC);
CREATE INDEX idx_ok_memo ON orders_t (memo);
CREATE INDEX idx_ok_func ON orders_t (UPPER(ord_id));
""",
            )
            r = validate_paths([str(p)], check_bundle=False)
            i04 = [i for i in r["issues"] if i["code"] == "ORC-I04"]
            self.assertEqual(len(i04), 2, i04)
            self.assertTrue(all(i["severity"] == "ERROR" for i in i04))

    def test_relations_json_crosscheck(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            rel_path = base / "relations.json"
            rel_path.write_text(
                json.dumps(
                    {
                        "relations": [
                            {
                                "name": "DEPT",
                                "attributes": ["DeptId", "DeptName"],
                                "primary_key": ["DeptId"],
                                "foreign_keys": [],
                            },
                            {
                                "name": "EMP",
                                "attributes": ["EmpId", "EmpName", "DeptId"],
                                "primary_key": ["EmpId"],
                                "foreign_keys": [
                                    {"columns": ["DeptId"], "ref_table": "DEPT", "ref_columns": ["DeptId"]}
                                ],
                            },
                        ]
                    }
                ),
                encoding="utf-8",
            )
            good_sql = _write(
                base,
                "good.sql",
                """SET DEFINE OFF;
CREATE TABLE DEPT (
    DeptId VARCHAR2(10) PRIMARY KEY,
    DeptName VARCHAR2(40) NOT NULL
);
CREATE TABLE EMP (
    EmpId VARCHAR2(10) PRIMARY KEY,
    EmpName VARCHAR2(40) NOT NULL,
    DeptId VARCHAR2(10) REFERENCES DEPT(DeptId)
);
""",
            )
            r_good = subprocess.run(
                [sys.executable, str(VALIDATOR), str(good_sql), "--relations", str(rel_path), "--no-bundle-checks", "--json"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
            )
            self.assertEqual(r_good.returncode, 0, r_good.stdout)
            data_good = json.loads(r_good.stdout)
            self.assertTrue(data_good["summary"]["relations_checked"])
            self.assertEqual(data_good["summary"]["relations_count"], 2)
            self.assertEqual(data_good["summary"]["error_count"], 0)
            self.assertEqual(data_good["summary"]["warning_count"], 0)

            bad_sql = _write(
                base,
                "bad.sql",
                """SET DEFINE OFF;
CREATE TABLE DEPT (
    DeptId VARCHAR2(10) PRIMARY KEY,
    ExtraCol VARCHAR2(10)
);
CREATE TABLE GHOST_TBL (id NUMBER(5) PRIMARY KEY);
""",
            )
            r_bad = validate_paths([str(bad_sql)], check_bundle=False, relations_path=rel_path)
            r_codes = _codes(r_bad)
            self.assertIn("ORC-R01", r_codes)
            self.assertEqual(r_bad["summary"]["error_count"], 2)  # missing DeptName + missing EMP

    def test_gbk_corruption_no_ufffd_storm_and_ufffd_cap(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            # Valid GBK with many Chinese rows + corrupt trailing bytes -> exactly 1 ORC-E01
            gbk_lines = ["SET DEFINE OFF;"] + [
                f"INSERT INTO t VALUES ({i}, '陕西杨陵健身房测试数据第{i}条记录');" for i in range(1, 51)
            ]
            corrupt_gbk = base / "corrupt_gbk.sql"
            corrupt_gbk.write_bytes("\r\n".join(gbk_lines).encode("gbk") + b"\r\n\xff\xfe\r\n")
            r_corrupt = validate_paths([str(corrupt_gbk)], check_bundle=False)
            e01_corrupt = [i for i in r_corrupt["issues"] if i["code"] == "ORC-E01"]
            self.assertEqual(len(e01_corrupt), 1, e01_corrupt)

            # Valid UTF-8 with 10 lines containing persisted U+FFFD -> 3 samples + 1 summary = 4
            ufffd_sql = _write(
                base,
                "ufffd_many.sql",
                "SET DEFINE OFF;\n" + "\n".join(f"SELECT '坏\ufffd{i}' FROM dual;" for i in range(1, 11)) + "\n",
            )
            r_ufffd = validate_paths([str(ufffd_sql)], check_bundle=False)
            e01_ufffd = [i for i in r_ufffd["issues"] if i["code"] == "ORC-E01"]
            self.assertEqual(len(e01_ufffd), 4, e01_ufffd)
            self.assertIn("7 additional line(s)", e01_ufffd[-1]["message"])

    def test_orc_e04_stray_comment_and_packager_dedup_and_relative_backup_dir(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            src = base / "src"
            # Stray AL32UTF8 / UTF-8 comment without NLS_LANG= must STILL trigger ORC-E04
            _write(
                src,
                "01_schema.sql",
                """-- Encoding: UTF-8 (AL32UTF8)
SET DEFINE OFF;
CREATE TABLE t_gym (id VARCHAR2(10) PRIMARY KEY, nm VARCHAR2(40));
COMMENT ON TABLE t_gym IS '健身课程表';
""",
            )
            _write(
                src,
                "02_data.sql",
                "SET DEFINE OFF;\n"
                + "\n".join(f"INSERT INTO t_gym VALUES ('G{i:02d}', '课程{i}');" for i in range(1, 11))
                + "\nCOMMIT;\n",
            )
            _write(
                src,
                "03_objects.sql",
                """SET DEFINE OFF;
CREATE INDEX idx_gym_nm ON t_gym (nm);
CREATE OR REPLACE VIEW v_gym AS SELECT id, nm FROM t_gym;
CREATE OR REPLACE PROCEDURE sp_gym(p_cnt OUT NUMBER) AS
BEGIN
    SELECT COUNT(*) INTO p_cnt FROM t_gym;
END sp_gym;
/
CREATE OR REPLACE TRIGGER trg_gym
BEFORE INSERT ON t_gym
FOR EACH ROW
BEGIN
    NULL;
END trg_gym;
/
""",
            )
            _write(
                src,
                "04_verify.sql",
                """SET SERVEROUTPUT ON;
SET DEFINE OFF;
SELECT COUNT(*) FROM t_gym;
""",
            )
            _write(src, "README.md", "本目录为 UTF-8 编码。")

            r_src = validate_paths([str(src)], check_bundle=True)
            self.assertIn("ORC-E04", _codes(r_src))

            # Packaging raw src with --strict succeeds (packager adds NLS_LANG= runners)
            dist = base / "dist"
            proc = subprocess.run(
                [sys.executable, str(PACKAGER), "--from-dir", str(src), "--out-dir", str(dist), "--encoding", "both", "--strict"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)

            # No duplicate SET DEFINE OFF or SET SERVEROUTPUT ON in packaged SQL
            for fn in ("01_schema.sql", "02_data.sql", "03_objects.sql", "04_verify.sql"):
                txt = (dist / "UTF8" / fn).read_text(encoding="utf-8")
                self.assertEqual(txt.upper().count("SET DEFINE OFF"), 1, fn)
            v_txt = (dist / "UTF8" / "04_verify.sql").read_text(encoding="utf-8")
            self.assertEqual(v_txt.upper().count("SET SERVEROUTPUT ON"), 1)

            # Portable relative BACKUP_DIR in exp/imp .bat scripts (no hardcoded C:\db_backup)
            for bat_dir in (dist / "UTF8", dist / "GBK"):
                for bat_name in ("exp_backup.bat", "imp_restore.bat"):
                    bat_txt = (bat_dir / bat_name).read_text(encoding="ascii")
                    self.assertIn('set "BACKUP_DIR=%~dp0backup"', bat_txt)
                    self.assertIn('if not exist "%BACKUP_DIR%" mkdir "%BACKUP_DIR%"', bat_txt)
                    self.assertNotIn("C:\\db_backup", bat_txt)

            # Packaged dist passes --strict with 0 errors and 0 warnings
            r_dist = validate_paths([str(dist)], check_bundle=True)
            self.assertEqual(r_dist["summary"]["error_count"], 0, r_dist["issues"])
            self.assertEqual(r_dist["summary"]["warning_count"], 0, r_dist["issues"])

    def test_r1_view_ora00979_and_order_by(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p_bad = _write(
                Path(td),
                "bad_views.sql",
                """SET DEFINE OFF;
CREATE OR REPLACE VIEW v_member_expire_stat AS
SELECT TRUNC(ExpireDate) AS ExpireDay, COUNT(*) AS Cnt
FROM MemberCard
GROUP BY TRUNC(ExpireDate)
ORDER BY ExpireDate;

CREATE OR REPLACE VIEW v_sel_bad AS
SELECT TO_CHAR(PayTime, 'YYYY-MM') AS ym, PayTime, SUM(Amount) AS total_amt
FROM PayLog
GROUP BY TO_CHAR(PayTime, 'YYYY-MM');

CREATE OR REPLACE VIEW v_order_warn AS
SELECT id, nm
FROM t_item
ORDER BY nm;
""",
            )
            r = validate_paths([str(p_bad)], check_bundle=False)
            v01 = [i for i in r["issues"] if i["code"] == "ORC-V01"]
            v02 = [i for i in r["issues"] if i["code"] == "ORC-V02"]
            self.assertEqual(len(v01), 2, r["issues"])
            self.assertEqual(len(v02), 2, r["issues"])

            p_good = _write(
                Path(td),
                "good_views.sql",
                """SET DEFINE OFF;
CREATE OR REPLACE VIEW v_member_expire_ok AS
SELECT TRUNC(ExpireDate) AS ExpireDay, COUNT(*) AS Cnt
FROM MemberCard
GROUP BY TRUNC(ExpireDate);

CREATE OR REPLACE VIEW v_top_items AS
SELECT id, nm
FROM t_item
ORDER BY nm
FETCH FIRST 10 ROWS ONLY;
""",
            )
            r_ok = validate_paths([str(p_good)], check_bundle=False)
            self.assertEqual(r_ok["summary"]["error_count"], 0, r_ok["issues"])
            self.assertEqual(r_ok["summary"]["warning_count"], 0, r_ok["issues"])

    def test_r1_q02_q03_d16(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            _write(
                base,
                "01_schema.sql",
                """SET DEFINE OFF;
CREATE TABLE t_member_demo (
    id VARCHAR2(10) CONSTRAINT pk_t_member_demo PRIMARY KEY,
    very_long_column_name_exceeding_30_chars VARCHAR2(20),
    CONSTRAINT uq_coachshift_coachno_workdate_starttime UNIQUE (id)
);
CREATE SEQUENCE seq_with_an_extremely_long_identifier_name START WITH 1;
""",
            )
            _write(
                base,
                "03_objects.sql",
                """SET DEFINE OFF;
CREATE OR REPLACE PROCEDURE sp_bad_id(p_new_id OUT NUMBER) AS
    v_cnt NUMBER;
BEGIN
    SELECT COUNT(*) + 1 INTO p_new_id FROM t_member_demo;
    SELECT COUNT(*) INTO v_cnt FROM t_member_demo;
    p_new_id := v_cnt + 1;
END sp_bad_id;
/
CREATE OR REPLACE PROCEDURE sp_ok_id(p_new_id OUT NUMBER) AS
BEGIN
    SELECT seq_with_an_extremely_long_identifier_name.NEXTVAL INTO p_new_id FROM dual;
END sp_ok_id;
/
""",
            )
            r = validate_paths([str(base)], check_bundle=True)
            codes = _codes(r)
            self.assertIn("ORC-Q02", codes)
            self.assertIn("ORC-Q03", codes)
            self.assertIn("ORC-D16", codes)
            d16 = [i for i in r["issues"] if i["code"] == "ORC-D16"]
            self.assertGreaterEqual(len(d16), 3, d16)
            q02 = [i for i in r["issues"] if i["code"] == "ORC-Q02"]
            self.assertGreaterEqual(len(q02), 2, q02)

            # Adding COMMENT ON clears ORC-Q03
            _write(
                base,
                "01_comments.sql",
                "SET DEFINE OFF;\nCOMMENT ON TABLE t_member_demo IS 'Member demo table';\n",
            )
            r2 = validate_paths([str(base)], check_bundle=True)
            self.assertNotIn("ORC-Q03", _codes(r2))

    def test_r2_mod_seq_cancel_unique_and_pay_amount_checks(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            _write(
                base,
                "01_schema.sql",
                """SET DEFINE OFF;
CREATE TABLE COURSE_BOOKING (
    BookingNo VARCHAR2(20) PRIMARY KEY,
    MemberNo VARCHAR2(12) NOT NULL,
    ScheduleNo VARCHAR2(12) NOT NULL,
    BookingStatus VARCHAR2(12) NOT NULL,
    CONSTRAINT uq_booking_pair UNIQUE (MemberNo, ScheduleNo)
);
CREATE TABLE TRANS_LOG (
    TransNo VARCHAR2(20) PRIMARY KEY,
    TransType VARCHAR2(12) NOT NULL,
    PayMethod VARCHAR2(16) NOT NULL,
    Amount NUMBER(10, 2) NOT NULL,
    CONSTRAINT ck_tl_amount CHECK (Amount <> 0)
);
COMMENT ON TABLE COURSE_BOOKING IS 'Course booking';
COMMENT ON TABLE TRANS_LOG IS 'Transaction log';
""",
            )
            _write(
                base,
                "03_objects.sql",
                """SET DEFINE OFF;
CREATE SEQUENCE SEQ_BOOK START WITH 1 INCREMENT BY 1;
CREATE OR REPLACE PROCEDURE SP_BOOK_COURSE (
    p_member IN VARCHAR2,
    p_sched IN VARCHAR2
) AS
    v_cnt NUMBER;
    v_no VARCHAR2(20);
BEGIN
    SELECT COUNT(*) INTO v_cnt
    FROM COURSE_BOOKING
    WHERE MemberNo = p_member
      AND ScheduleNo = p_sched
      AND BookingStatus <> '已取消';
    IF v_cnt = 0 THEN
        v_no := 'BK' || LPAD(MOD(SEQ_BOOK.NEXTVAL, 99999), 5, '0');
    END IF;
END;
/
""",
            )
            r = validate_paths([str(base)], check_bundle=False)
            codes = _codes(r)
            self.assertIn("ORC-D17", codes, r["issues"])
            self.assertIn("ORC-Q04", codes, r["issues"])
            q05 = [i for i in r["issues"] if i["code"] == "ORC-Q05"]
            self.assertEqual(len(q05), 2, r["issues"])

            # Verify clean counterparts do NOT trigger ORC-D17 / ORC-Q04 / ORC-Q05
            base_ok = base / "ok"
            base_ok.mkdir()
            _write(
                base_ok,
                "01_schema.sql",
                """SET DEFINE OFF;
CREATE TABLE COURSE_BOOKING (
    BookingNo VARCHAR2(20) PRIMARY KEY,
    MemberNo VARCHAR2(12) NOT NULL,
    ScheduleNo VARCHAR2(12) NOT NULL,
    BookingStatus VARCHAR2(12) NOT NULL
);
CREATE UNIQUE INDEX ux_cb_active ON COURSE_BOOKING (
    CASE WHEN BookingStatus <> '已取消' THEN MemberNo END,
    CASE WHEN BookingStatus <> '已取消' THEN ScheduleNo END
);
CREATE TABLE TRANS_LOG (
    TransNo VARCHAR2(20) PRIMARY KEY,
    TransType VARCHAR2(12) NOT NULL,
    PayMethod VARCHAR2(16) NOT NULL,
    Amount NUMBER(10, 2) NOT NULL,
    CONSTRAINT ck_tl_pay CHECK (PayMethod IN ('微信', '支付宝', '余额')),
    CONSTRAINT ck_tl_amt CHECK (CASE WHEN TransType IN ('充值', '退款') THEN Amount > 0 ELSE Amount < 0 END = 1)
);
COMMENT ON TABLE COURSE_BOOKING IS 'Course booking';
COMMENT ON TABLE TRANS_LOG IS 'Transaction log';
""",
            )
            _write(
                base_ok,
                "03_objects.sql",
                """SET DEFINE OFF;
CREATE SEQUENCE SEQ_BOOK START WITH 1 INCREMENT BY 1;
CREATE OR REPLACE PROCEDURE SP_BOOK_COURSE (p_member IN VARCHAR2) AS
    v_no VARCHAR2(20);
BEGIN
    v_no := 'BK' || LPAD(SEQ_BOOK.NEXTVAL, 8, '0');
END;
/
""",
            )
            r_ok = validate_paths([str(base_ok)], check_bundle=False)
            ok_codes = _codes(r_ok)
            self.assertNotIn("ORC-D17", ok_codes, r_ok["issues"])
            self.assertNotIn("ORC-Q04", ok_codes, r_ok["issues"])
            self.assertNotIn("ORC-Q05", ok_codes, r_ok["issues"])


class TestOracleWaveARegressions(unittest.TestCase):
    def test_t03_stage_classification_priority_and_no_substring_bugs(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            # create_database.sql contains "data" substring, MUST classify to 01_schema.sql
            f_create = _write(
                base,
                "create_database.sql",
                "SET DEFINE OFF;\nCREATE TABLE demo_item (id NUMBER(10) PRIMARY KEY, name VARCHAR2(40));\n",
            )
            self.assertEqual(_classify_file(f_create), "01_schema.sql")

            # latest_data.sql contains "test" substring, MUST classify to 02_data.sql
            f_latest = _write(
                base,
                "latest_data.sql",
                "SET DEFINE OFF;\nINSERT INTO demo_item (id, name) VALUES (1, 'Oscilloscope');\nCOMMIT;\n",
            )
            self.assertEqual(_classify_file(f_latest), "02_data.sql")

            # Header @stage overrides filename prefix and SQL content
            f_override = _write(
                base,
                "01_misnamed.sql",
                "-- @stage: verify\nSET DEFINE OFF;\nSELECT * FROM demo_item;\n",
            )
            self.assertEqual(_classify_file(f_override), "04_verify.sql")

            # Prefix ^0[1-4]_ wins over static statement analysis
            f_prefix = _write(
                base,
                "03_extra_objects.sql",
                "SET DEFINE OFF;\nCREATE OR REPLACE VIEW v_demo AS SELECT id, name FROM demo_item;\n",
            )
            self.assertEqual(_classify_file(f_prefix), "03_objects.sql")

            # Mixed statements without @stage or 01_-04_ prefix MUST raise loudly
            f_mixed = _write(
                base,
                "everything.sql",
                "SET DEFINE OFF;\nCREATE TABLE t_mix (id NUMBER(5) PRIMARY KEY);\nINSERT INTO t_mix VALUES (1);\nCOMMIT;\n",
            )
            with self.assertRaises(ValueError) as ctx_mix:
                _classify_file(f_mixed)
            self.assertIn("@stage", str(ctx_mix.exception))

            # Comment-only / empty unprefixed file MUST raise loudly
            f_empty = _write(base, "notes.sql", "-- Just comments here, no SQL statements\n")
            with self.assertRaises(ValueError) as ctx_emp:
                _classify_file(f_empty)
            self.assertIn("@stage", str(ctx_emp.exception))

            # Invalid @stage header MUST raise loudly
            f_bad_stage = _write(base, "custom.sql", "-- @stage: invalid_stage\nSELECT 1 FROM dual;\n")
            with self.assertRaises(ValueError):
                _classify_file(f_bad_stage)

            # End-to-end packaging of create_database.sql + latest_data.sql puts DDL before INSERT
            src = base / "src"
            _write(
                src,
                "create_database.sql",
                "SET DEFINE OFF;\nCREATE TABLE demo_item (id NUMBER(10) PRIMARY KEY, name VARCHAR2(40));\nCOMMENT ON TABLE demo_item IS 'Demo';\n",
            )
            _write(
                src,
                "latest_data.sql",
                "SET DEFINE OFF;\n"
                + "\n".join(f"INSERT INTO demo_item (id, name) VALUES ({i}, 'Item {i}');" for i in range(1, 11))
                + "\nCOMMIT;\n",
            )
            dist = base / "dist"
            written, _report, code = package_from_dir(src, dist, "orcl", "b.dmp", encoding="utf8")
            self.assertEqual(code, 0)
            self.assertTrue(written)
            self.assertIn("CREATE TABLE demo_item", (dist / "UTF8" / "01_schema.sql").read_text(encoding="utf-8"))
            self.assertIn("INSERT INTO demo_item", (dist / "UTF8" / "02_data.sql").read_text(encoding="utf-8"))
            manifest = json.loads((dist / "sql_manifest.json").read_text(encoding="utf-8"))
            self.assertIn("create_database.sql", manifest["src_hashes"])
            self.assertIn("latest_data.sql", manifest["src_hashes"])
            self.assertEqual(len(manifest["src_hashes"]["create_database.sql"]), 64)

    def test_t03_execution_order_validation_blocks_packaging(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            # Forced mis-staging via @stage puts INSERT in 01_schema and CREATE TABLE in 02_data
            src_cross = base / "src_cross"
            _write(
                src_cross,
                "a_insert.sql",
                "-- @stage: schema\nSET DEFINE OFF;\nINSERT INTO ord_tbl (id) VALUES (1);\nCOMMIT;\n",
            )
            _write(
                src_cross,
                "b_create.sql",
                "-- @stage: data\nSET DEFINE OFF;\nCREATE TABLE ord_tbl (id NUMBER(10) PRIMARY KEY);\n",
            )
            out_cross = base / "out_cross"
            written, report, code = package_from_dir(src_cross, out_cross, "orcl", "b.dmp", skip_validate=True, force=True)
            self.assertEqual(code, 1)
            self.assertEqual(written, [])
            self.assertFalse(out_cross.exists())
            self.assertIn("ORC-ORD01", _codes(report))

            # Same-file out-of-order: ALTER TABLE / CREATE TRIGGER before CREATE TABLE
            src_same = base / "src_same"
            _write(
                src_same,
                "01_schema.sql",
                "SET DEFINE OFF;\nALTER TABLE late_tbl ADD (memo VARCHAR2(20));\nCREATE TABLE late_tbl (id NUMBER(10) PRIMARY KEY);\n",
            )
            out_same = base / "out_same"
            written2, report2, code2 = package_from_dir(src_same, out_same, "orcl", "b.dmp", skip_validate=True)
            self.assertEqual(code2, 1)
            self.assertEqual(written2, [])
            self.assertIn("ORC-ORD01", _codes(report2))

            src_trg = base / "src_trg"
            _write(
                src_trg,
                "01_schema.sql",
                """SET DEFINE OFF;
CREATE OR REPLACE TRIGGER trg_early
BEFORE INSERT ON early_tbl
FOR EACH ROW
BEGIN
    NULL;
END trg_early;
/
CREATE TABLE early_tbl (id NUMBER(10) PRIMARY KEY);
""",
            )
            out_trg = base / "out_trg"
            written3, report3, code3 = package_from_dir(src_trg, out_trg, "orcl", "b.dmp", skip_validate=True)
            self.assertEqual(code3, 1)
            self.assertEqual(written3, [])
            self.assertIn("ORC-ORD01", _codes(report3))

    def test_t13_mode_switching_both_to_utf8_and_gbk_cleans_stale_dirs(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            src = base / "src"
            _write(
                src,
                "01_schema.sql",
                "SET DEFINE OFF;\nCREATE TABLE t_sw (id NUMBER(5) PRIMARY KEY, nm VARCHAR2(40));\nCOMMENT ON TABLE t_sw IS '切换测试';\n",
            )
            _write(
                src,
                "02_data.sql",
                "SET DEFINE OFF;\n"
                + "\n".join(f"INSERT INTO t_sw (id, nm) VALUES ({i}, '记录{i}');" for i in range(1, 11))
                + "\nCOMMIT;\n",
            )
            _write(
                src,
                "03_objects.sql",
                """SET DEFINE OFF;
CREATE INDEX idx_t_sw_nm ON t_sw (nm);
CREATE OR REPLACE VIEW v_t_sw AS SELECT id, nm FROM t_sw;
CREATE OR REPLACE PROCEDURE sp_t_sw(p_c OUT NUMBER) AS
BEGIN
    SELECT COUNT(*) INTO p_c FROM t_sw;
END sp_t_sw;
/
CREATE OR REPLACE TRIGGER trg_t_sw
BEFORE INSERT ON t_sw
FOR EACH ROW
BEGIN
    NULL;
END trg_t_sw;
/
""",
            )
            _write(src, "04_verify.sql", "SET DEFINE OFF;\nSELECT COUNT(*) FROM t_sw;\n")

            dist = base / "dist"
            # both -> both dirs present
            _w1, _r1, c1 = package_from_dir(src, dist, "orcl", "x.dmp", encoding="both")
            self.assertEqual(c1, 0)
            self.assertTrue((dist / "UTF8").is_dir())
            self.assertTrue((dist / "GBK").is_dir())

            # both -> utf8: GBK/ MUST be deleted
            _w2, _r2, c2 = package_from_dir(src, dist, "orcl", "x.dmp", encoding="utf8")
            self.assertEqual(c2, 0)
            self.assertTrue((dist / "UTF8").is_dir())
            self.assertFalse((dist / "GBK").exists())
            self.assertEqual(json.loads((dist / "sql_manifest.json").read_text(encoding="utf-8"))["encoding_mode"], "utf8")

            # utf8 -> gbk: UTF8/ MUST be deleted, only GBK/ present
            _w3, _r3, c3 = package_from_dir(src, dist, "orcl", "x.dmp", encoding="gbk")
            self.assertEqual(c3, 0)
            self.assertTrue((dist / "GBK").is_dir())
            self.assertFalse((dist / "UTF8").exists())
            self.assertEqual(json.loads((dist / "sql_manifest.json").read_text(encoding="utf-8"))["encoding_mode"], "gbk")

            # validate with auto and explicit --encoding gbk both pass cleanly
            for enc_arg in ("auto", "gbk"):
                proc = subprocess.run(
                    [sys.executable, str(VALIDATOR), str(dist), "--encoding", enc_arg, "--strict", "--json"],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    check=False,
                )
                self.assertEqual(proc.returncode, 0, f"enc={enc_arg}\n{proc.stdout}\n{proc.stderr}")
                rep = json.loads(proc.stdout)
                self.assertEqual(rep["summary"]["error_count"], 0)
                self.assertEqual(rep["summary"]["warning_count"], 0)

    def test_t14_pure_ascii_plus_gbk_not_flagged_as_mixed(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            (d / "01_ascii.sql").write_bytes(b"SET DEFINE OFF;\nCREATE TABLE t_a (id NUMBER(5) PRIMARY KEY);\n")
            (d / "02_gbk.sql").write_bytes(
                "SET DEFINE OFF;\nINSERT INTO t_a (id) VALUES (1); -- 中文备注\nCOMMIT;\n".encode("gbk")
            )
            rep = validate_paths([str(d)], check_bundle=True, encoding_mode="gbk")
            codes = _codes(rep)
            self.assertNotIn("ORC-E03", codes, rep["issues"])
            self.assertNotIn("ORC-E02", codes, rep["issues"])
            self.assertEqual(rep["summary"]["encodings"][str(d / "01_ascii.sql")], "ascii")
            self.assertEqual(rep["summary"]["encodings"][str(d / "02_gbk.sql")], "gbk")

            # Also verify auto mode without manifest does NOT flag ASCII+GBK as mixed encoding (ORC-E03)
            rep_auto = validate_paths([str(d)], check_bundle=True, encoding_mode="auto")
            self.assertNotIn("ORC-E03", _codes(rep_auto), rep_auto["issues"])

    def test_run_all_sql_on_error_continue_policy(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "cont"
            init_bundle(out, "xe", "b.dmp", encoding="utf8", on_error="continue")
            run_all = (out / "UTF8" / "run_all.sql").read_text(encoding="utf-8")
            self.assertIn("WHENEVER OSERROR EXIT FAILURE", run_all)
            self.assertIn("WHENEVER SQLERROR CONTINUE", run_all)
            self.assertIn("user_objects", run_all)
            self.assertIn("user_errors", run_all)

    def test_rule_categories_and_ora04091_before_trigger_wording(self) -> None:
        # All rule codes map to one of the 4 official categories
        self.assertEqual(
            set(VALID_RULE_CATEGORIES),
            {"ORACLE_ERROR", "COURSE_REQUIREMENT", "PORTABILITY_WARNING", "STYLE_SUGGESTION"},
        )
        for code, cat in RULE_CATEGORIES.items():
            self.assertIn(cat, VALID_RULE_CATEGORIES, f"{code} -> {cat}")

        with tempfile.TemporaryDirectory() as td:
            p = _write(
                Path(td),
                "cats.sql",
                """CREATE TABLE t_cat (
    id INT,
    memo VARCHAR(20),
    created_at DATETIME
);
CREATE OR REPLACE TRIGGER trg_cat_bi
BEFORE INSERT ON t_cat
FOR EACH ROW
DECLARE
    v_cnt NUMBER;
BEGIN
    SELECT COUNT(*) INTO v_cnt FROM t_cat;
END trg_cat_bi;
/
""",
            )
            proc_json = subprocess.run(
                [sys.executable, str(VALIDATOR), str(p), "--json"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
            )
            data = json.loads(proc_json.stdout)
            cats_seen = {item["category"] for item in data["issues"]}
            # Triggers ORACLE_ERROR (D02/M01/H03?), COURSE_REQUIREMENT (D12/C02/C03), PORTABILITY_WARNING (E04?), STYLE_SUGGESTION (D13/Q03)
            self.assertIn("ORACLE_ERROR", cats_seen)
            self.assertIn("COURSE_REQUIREMENT", cats_seen)
            self.assertIn("STYLE_SUGGESTION", cats_seen)
            self.assertTrue(all(item.get("category") in VALID_RULE_CATEGORIES for item in data["issues"]))
            self.assertIn("category_counts", data["summary"])

            # Verify text output explicitly labels categories
            proc_txt = subprocess.run(
                [sys.executable, str(VALIDATOR), str(p)],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
            )
            self.assertIn("[ORACLE_ERROR]", proc_txt.stdout)
            self.assertIn("[COURSE_REQUIREMENT]", proc_txt.stdout)
            self.assertIn("[STYLE_SUGGESTION]", proc_txt.stdout)

            # Verify precise ORA-04091 wording mentions BEFORE EACH ROW + COMPOUND TRIGGER
            m01 = [i for i in data["issues"] if i["code"] == "ORC-M01"]
            self.assertEqual(len(m01), 1)
            self.assertIn("BEFORE EACH ROW", m01[0]["hint"])
            self.assertIn("COMPOUND TRIGGER", m01[0]["hint"])

    def test_course_config_sync_row_bounds_t27(self) -> None:
        import os

        def _make_bundle(base: Path, row_count: int) -> Path:
            d = base / f"rows_{row_count}"
            _write(
                d,
                "01_schema.sql",
                """-- NLS_LANG=SIMPLIFIED CHINESE_CHINA.AL32UTF8
SET DEFINE OFF;
CREATE TABLE t_cfg (id NUMBER(5) PRIMARY KEY, name VARCHAR2(40) NOT NULL);
COMMENT ON TABLE t_cfg IS '配置测试表';
COMMENT ON COLUMN t_cfg.id IS '主键编号';
COMMENT ON COLUMN t_cfg.name IS '项目名称';
""",
            )
            inserts = "\n".join(
                f"INSERT INTO t_cfg (id, name) VALUES ({i}, '项目{i}');"
                for i in range(1, row_count + 1)
            )
            _write(d, "02_data.sql", f"SET DEFINE OFF;\n{inserts}\nCOMMIT;\n")
            _write(
                d,
                "03_objects.sql",
                """SET DEFINE OFF;
CREATE INDEX idx_cfg_name ON t_cfg (name);
CREATE OR REPLACE VIEW v_cfg AS SELECT id, name FROM t_cfg;
CREATE OR REPLACE PROCEDURE sp_cfg(p_cnt OUT NUMBER) AS
BEGIN
    SELECT COUNT(*) INTO p_cnt FROM t_cfg;
END sp_cfg;
/
CREATE OR REPLACE TRIGGER trg_cfg_bi
BEFORE INSERT ON t_cfg
FOR EACH ROW
BEGIN
    NULL;
END trg_cfg_bi;
/
""",
            )
            return d

        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            custom_cfg = base / "course_30_50.yaml"
            custom_cfg.write_text(
                """schema_version: 1
course:
  name: "测试课程"
database:
  engine: "Oracle 19c"
  client: "PL/SQL Developer"
requirements:
  rows_per_table:
    min: 30
    max: 50
  dfd_levels: 3
  normal_form: "3NF"
  defense_minutes: 5
assessment:
  weights:
    report_and_implementation: 50
    presentation: 20
    chaoxing: 20
    attendance: 10
authority_order:
  - "teacher_latest_notice"
""",
                encoding="utf-8",
            )
            bundle_15 = _make_bundle(base, 15)
            bundle_40 = _make_bundle(base, 40)

            # 1. Via NWAFU_COURSE_CONFIG env var: 15 rows triggers warning, 40 rows passes
            env = dict(os.environ)
            env["NWAFU_COURSE_CONFIG"] = str(custom_cfg)

            p15_env = subprocess.run(
                [sys.executable, str(VALIDATOR), str(bundle_15), "--json"],
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
            )
            d15_env = json.loads(p15_env.stdout)
            self.assertEqual(d15_env["summary"]["min_rows"], 30)
            self.assertEqual(d15_env["summary"]["max_rows"], 50)
            self.assertIn("ORC-C01", _codes(d15_env), d15_env["issues"])

            p40_env = subprocess.run(
                [sys.executable, str(VALIDATOR), str(bundle_40), "--strict", "--json"],
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
            )
            self.assertEqual(p40_env.returncode, 0, p40_env.stdout + p40_env.stderr)
            d40_env = json.loads(p40_env.stdout)
            self.assertEqual(d40_env["summary"]["min_rows"], 30)
            self.assertEqual(d40_env["summary"]["max_rows"], 50)
            self.assertEqual(d40_env["summary"]["warning_count"], 0, d40_env["issues"])

            # 2. Via --course-config CLI flag (without env var)
            p15_cli = subprocess.run(
                [
                    sys.executable,
                    str(VALIDATOR),
                    str(bundle_15),
                    "--course-config",
                    str(custom_cfg),
                    "--strict",
                    "--json",
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
            )
            self.assertEqual(p15_cli.returncode, 2, p15_cli.stdout + p15_cli.stderr)
            d15_cli = json.loads(p15_cli.stdout)
            self.assertIn("ORC-C01", _codes(d15_cli), d15_cli["issues"])

            # 3. Direct Python API honors course_config
            r_api_40 = validate_paths([str(bundle_40)], course_config=custom_cfg)
            self.assertEqual(r_api_40["summary"]["warning_count"], 0, r_api_40["issues"])
            self.assertEqual(r_api_40["summary"]["min_rows"], 30)
            self.assertEqual(r_api_40["summary"]["max_rows"], 50)


if __name__ == "__main__":
    unittest.main(verbosity=2)
