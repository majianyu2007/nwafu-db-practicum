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

from package_sql import init_bundle, package_from_dir
from validate_oracle_sql import validate_paths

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
            self.assertEqual(len(files), 8)
            expected = {
                "01_schema.sql",
                "02_data.sql",
                "03_objects.sql",
                "04_verify.sql",
                "run_all.sql",
                "run_windows_sqlplus.bat",
                "exp_backup.bat",
                "imp_restore.bat",
            }
            self.assertEqual({Path(f).name for f in files}, expected)

            # Validate CLI with --strict and --json
            proc = subprocess.run(
                [sys.executable, str(VALIDATOR), str(out_dir), "--strict", "--json"],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, f"stdout={proc.stdout}\nstderr={proc.stderr}")
            data = json.loads(proc.stdout)
            self.assertEqual(data["summary"]["error_count"], 0)
            self.assertEqual(data["summary"]["warning_count"], 0)
            self.assertEqual(data["summary"]["row_counts"]["LAB_EQUIPMENT"], 10)
            self.assertEqual(data["summary"]["row_counts"]["LAB_LOAN"], 10)
            self.assertEqual(data["summary"]["missing_categories"], [])

            # Check run_all.sql and Windows .bat templates
            run_all = (out_dir / "run_all.sql").read_text(encoding="utf-8")
            for needle in ("SET DEFINE OFF", "SET SERVEROUTPUT ON", "SPOOL", "@01_schema.sql", "@04_verify.sql", "SHOW ERRORS", "NLS_LANG"):
                self.assertIn(needle, run_all)
            for bat_name in ("run_windows_sqlplus.bat", "exp_backup.bat", "imp_restore.bat"):
                raw_bat = (out_dir / bat_name).read_bytes()
                bat_text = raw_bat.decode("ascii")
                self.assertIn(b"\r\n", raw_bat)
                self.assertNotIn(b"\n", raw_bat.replace(b"\r\n", b""))
                self.assertIn("chcp 65001 >nul", bat_text)
                self.assertIn("set NLS_LANG=SIMPLIFIED CHINESE_CHINA.AL32UTF8", bat_text)
                self.assertIn("<user>/<pass>@orcl", bat_text)
            exp_bat = (out_dir / "exp_backup.bat").read_text(encoding="ascii")
            imp_bat = (out_dir / "imp_restore.bat").read_text(encoding="ascii")
            self.assertIn("owner=<user>", exp_bat)
            self.assertIn("full=y ignore=y", imp_bat)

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
            r_ok = subprocess.run([sys.executable, str(VALIDATOR), str(warn_only)], capture_output=True, text=True, check=False)
            self.assertEqual(r_ok.returncode, 0)
            r_strict = subprocess.run([sys.executable, str(VALIDATOR), str(warn_only), "--strict"], capture_output=True, text=True, check=False)
            self.assertEqual(r_strict.returncode, 2)

            err_file = _write(Path(td), "err.sql", "SELECT * FROM dual LIMIT 1;\n")
            r_err = subprocess.run([sys.executable, str(VALIDATOR), str(err_file)], capture_output=True, text=True, check=False)
            self.assertEqual(r_err.returncode, 1)


class TestOraclePackager(unittest.TestCase):
    def test_from_dir_packages_clean_bundle_and_rejects_dirty(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            src = base / "src"
            # Generate valid SQL via init_bundle, copy into custom-named files
            init_bundle(base / "seed", "orcl", "x.dmp")
            src.mkdir()
            (src / "tables_def.sql").write_text((base / "seed" / "01_schema.sql").read_text(encoding="utf-8"), encoding="utf-8")
            (src / "load_records.sql").write_text((base / "seed" / "02_data.sql").read_text(encoding="utf-8"), encoding="utf-8")
            (src / "views_and_triggers.sql").write_text((base / "seed" / "03_objects.sql").read_text(encoding="utf-8"), encoding="utf-8")
            (src / "checks.sql").write_text((base / "seed" / "04_verify.sql").read_text(encoding="utf-8"), encoding="utf-8")

            out = base / "packaged"
            proc = subprocess.run(
                [sys.executable, str(PACKAGER), "--from-dir", str(src), "--out-dir", str(out), "--strict"],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, f"stdout={proc.stdout}\nstderr={proc.stderr}")
            self.assertIn("CREATE TABLE lab_equipment", (out / "01_schema.sql").read_text(encoding="utf-8"))
            self.assertIn("INSERT INTO lab_equipment", (out / "02_data.sql").read_text(encoding="utf-8"))
            self.assertIn("CREATE OR REPLACE TRIGGER", (out / "03_objects.sql").read_text(encoding="utf-8"))
            self.assertIn("sp_count_open_loans", (out / "04_verify.sql").read_text(encoding="utf-8"))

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
            self.assertEqual(len(written_f), 8)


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

            # 1. utf8
            out_utf8 = base / "out_utf8"
            r_utf8 = subprocess.run(
                [sys.executable, str(PACKAGER), "--from-dir", str(src), "--out-dir", str(out_utf8), "--encoding", "utf8", "--strict"],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(r_utf8.returncode, 0, r_utf8.stderr)
            raw_data_utf8 = (out_utf8 / "02_data.sql").read_bytes()
            self.assertFalse(raw_data_utf8.startswith(b"\xef\xbb\xbf"))
            self.assertNotIn(b"\r\n", raw_data_utf8)
            self.assertIn("陕西杨陵农林实验室", raw_data_utf8.decode("utf-8"))
            self.assertEqual(validate_paths([str(out_utf8)], check_bundle=True)["summary"]["warning_count"], 0)

            # 2. utf8-bom
            out_bom = base / "out_bom"
            r_bom = subprocess.run(
                [sys.executable, str(PACKAGER), "--from-dir", str(src), "--out-dir", str(out_bom), "--encoding", "utf8-bom", "--strict"],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(r_bom.returncode, 0, r_bom.stderr)
            for sql_name in ("01_schema.sql", "02_data.sql", "03_objects.sql", "04_verify.sql", "run_all.sql"):
                raw = (out_bom / sql_name).read_bytes()
                self.assertTrue(raw.startswith(b"\xef\xbb\xbf"), f"Missing BOM in {sql_name}")
            self.assertIn("示波器第10号机", (out_bom / "02_data.sql").read_bytes().decode("utf-8-sig"))
            val_bom = validate_paths([str(out_bom)], check_bundle=True)
            self.assertEqual(val_bom["summary"]["error_count"], 0, val_bom["issues"])
            self.assertEqual(val_bom["summary"]["warning_count"], 0, val_bom["issues"])
            self.assertEqual(val_bom["summary"]["row_counts"]["LAB_DEVICE"], 10)

            # 3. gbk
            out_gbk = base / "out_gbk"
            r_gbk = subprocess.run(
                [sys.executable, str(PACKAGER), "--from-dir", str(src), "--out-dir", str(out_gbk), "--encoding", "gbk", "--strict"],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(r_gbk.returncode, 0, r_gbk.stderr)
            raw_gbk = (out_gbk / "02_data.sql").read_bytes()
            self.assertIn(b"\r\n", raw_gbk)
            self.assertNotIn(b"\n", raw_gbk.replace(b"\r\n", b""))
            self.assertIn("陕西杨陵农林实验室", raw_gbk.decode("gbk", errors="strict"))
            for bat_name in ("run_windows_sqlplus.bat", "exp_backup.bat", "imp_restore.bat"):
                raw_bat = (out_gbk / bat_name).read_bytes()
                bat_text = raw_bat.decode("ascii")
                self.assertIn(b"\r\n", raw_bat)
                self.assertNotIn(b"\n", raw_bat.replace(b"\r\n", b""))
                self.assertIn("chcp 936 >nul", bat_text)
                self.assertIn("set NLS_LANG=SIMPLIFIED CHINESE_CHINA.ZHS16GBK", bat_text)
                self.assertIn("<user>/<pass>@orcl", bat_text)
            val_gbk = validate_paths([str(out_gbk)], check_bundle=True)
            self.assertEqual(val_gbk["summary"]["error_count"], 0, val_gbk["issues"])
            self.assertIn("ORC-E02", _codes(val_gbk))

            # 4. both
            out_both = base / "out_both"
            r_both = subprocess.run(
                [sys.executable, str(PACKAGER), "--from-dir", str(src), "--out-dir", str(out_both), "--encoding", "both", "--strict", "--json"],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(r_both.returncode, 0, r_both.stderr)
            payload = json.loads(r_both.stdout)
            self.assertEqual(payload["encoding"], "both")
            self.assertEqual(len(payload["files"]), 16)
            primary_text = (out_both / "02_data.sql").read_bytes().decode("utf-8", errors="strict")
            mirror_bytes = (out_both / "gbk" / "02_data.sql").read_bytes()
            self.assertIn(b"\r\n", mirror_bytes)
            self.assertNotIn(b"\n", mirror_bytes.replace(b"\r\n", b""))
            mirror_text = mirror_bytes.decode("gbk", errors="strict")
            self.assertEqual(primary_text, mirror_text.replace("\r\n", "\n"))
            self.assertIn("AL32UTF8", (out_both / "run_windows_sqlplus.bat").read_text(encoding="ascii"))
            self.assertIn("ZHS16GBK", (out_both / "gbk" / "run_windows_sqlplus.bat").read_text(encoding="ascii"))

            # Validating parent dir does not double-count or emit mixed-encoding noise
            val_both = validate_paths([str(out_both)], check_bundle=True)
            self.assertEqual(val_both["summary"]["error_count"], 0, val_both["issues"])
            self.assertEqual(val_both["summary"]["warning_count"], 0, val_both["issues"])
            self.assertEqual(val_both["summary"]["row_counts"]["LAB_DEVICE"], 10)
            self.assertEqual(len(val_both["summary"]["mirror_files"]), 5)

            # Corrupting a gbk/ mirror file is still caught as ORC-E01
            (out_both / "gbk" / "02_data.sql").write_bytes(b"-- broken \xff\xfe\r\n")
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
            self.assertEqual(len(written), 16)
            self.assertIn("机房导入中文", (out / "02_data.sql").read_text(encoding="utf-8"))
            self.assertIn("机房导入中文", (out / "gbk" / "02_data.sql").read_bytes().decode("gbk"))
            self.assertNotIn("\ufffd", (out / "02_data.sql").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
