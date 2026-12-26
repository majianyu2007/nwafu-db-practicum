#!/usr/bin/env python3
"""Wave B Regression Test Suite: T01 through T20.

Every test constructs real inputs, executes real CLI commands/modules,
and asserts concrete outputs and failure modes.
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
PKG_SQL = SKILL_ROOT / "scripts" / "oracle" / "package_sql.py"
VAL_SQL = SKILL_ROOT / "scripts" / "oracle" / "validate_oracle_sql.py"
CHECK_ART = SKILL_ROOT / "scripts" / "qa" / "check_artifacts.py"
AUDIT_PPT = SKILL_ROOT / "scripts" / "ppt" / "audit_pptx_quality.py"
CHAOXING_CLI = SKILL_ROOT / "scripts" / "chaoxing" / "cli.py"
CHAOXING_COPILOT = SKILL_ROOT / "scripts" / "browser" / "chaoxing_copilot.py"

sys.path.insert(0, str(SKILL_ROOT / "scripts" / "qa"))
from json_schema import load_json_strict, validate_against_schema  # noqa: E402
from schema_checker import check_er_and_relations  # noqa: E402

sys.path.insert(0, str(SKILL_ROOT / "scripts" / "chaoxing"))
from redact import redact_obj, redact_text, safe_identity_summary  # noqa: E402


def _run_py(script: Path, *args: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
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


def _sha256_tree(root: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    for p in sorted(root.rglob("*")):
        if p.is_file():
            out[p.relative_to(root).as_posix()] = hashlib.sha256(p.read_bytes()).hexdigest()
    return out


class TestRegressionT01ToT20(unittest.TestCase):
    def _init_and_build_sample(self, ws: Path, encoding: str = "both") -> dict:
        r_init = _run_py(PRACTICUM, "init", "--title", "玩具进销存管理系统", "--out", str(ws), "--with-sample", "--json")
        self.assertEqual(r_init.returncode, 0, r_init.stderr or r_init.stdout)
        r_build = _run_py(PRACTICUM, "build", "--dir", str(ws), "--encoding", encoding, "--json")
        self.assertEqual(r_build.returncode, 0, r_build.stderr or r_build.stdout)
        return json.loads(r_build.stdout)

    # T01: Source modified without rebuilding -> STALE blocks --strict and --profile release
    def test_t01_stale_detection_after_source_edit(self) -> None:
        with tempfile.TemporaryDirectory(prefix="reg_t01_") as tmp:
            ws = Path(tmp) / "ws"
            self._init_and_build_sample(ws)

            # Mutate SQL source without rebuilding
            sql_file = ws / "sql" / "src" / "04_verify.sql"
            sql_file.write_text(sql_file.read_text(encoding="utf-8") + "\n-- edited\n", encoding="utf-8")

            r_strict = _run_py(PRACTICUM, "check", "--dir", str(ws), "--profile", "draft", "--strict", "--json")
            self.assertNotEqual(r_strict.returncode, 0)
            data_s = json.loads(r_strict.stdout)
            self.assertFalse(data_s["ok"])
            st_map = {s["stage"]: s["status"] for s in data_s["stages"]}
            self.assertEqual(st_map["freshness"], "STALE")
            self.assertEqual(st_map["oracle"], "STALE")

            r_rel = _run_py(PRACTICUM, "check", "--dir", str(ws), "--profile", "release", "--json")
            self.assertNotEqual(r_rel.returncode, 0)
            data_r = json.loads(r_rel.stdout)
            self.assertFalse(data_r["ok"])
            st_map_r = {s["stage"]: s["status"] for s in data_r["stages"]}
            self.assertEqual(st_map_r["freshness"], "STALE")
            self.assertEqual(st_map_r["oracle"], "STALE")
            if shutil.which("typst"):
                self.assertEqual(data_r["status"], "STALE")
            else:
                self.assertIn(data_r["status"], ("STALE", "INCOMPLETE"))

    # T02: Build failure after prior green build preserves previous 交付成品/ & build_manifest.json
    def test_t02_failed_sql_build_preserves_previous_deliverables(self) -> None:
        with tempfile.TemporaryDirectory(prefix="reg_t02_") as tmp:
            ws = Path(tmp) / "ws"
            self._init_and_build_sample(ws)
            deliv = ws / "交付成品"
            before_tree = _sha256_tree(deliv)
            before_bm = (ws / "build_manifest.json").read_text(encoding="utf-8")

            # Inject invalid MySQL syntax into sql/src/01_schema.sql
            schema = ws / "sql" / "src" / "01_schema.sql"
            schema.write_text(
                schema.read_text(encoding="utf-8") + "\nCREATE TABLE BadTbl (id INT AUTO_INCREMENT PRIMARY KEY);\n",
                encoding="utf-8",
            )

            r_fail = _run_py(PRACTICUM, "build", "--dir", str(ws), "--encoding", "both", "--json")
            self.assertNotEqual(r_fail.returncode, 0)
            data = json.loads(r_fail.stdout)
            self.assertFalse(data["ok"])
            st_map = {s["stage"]: s["status"] for s in data["stages"]}
            self.assertEqual(st_map["sql"], "FAIL")
            self.assertEqual(st_map["deliverables"], "SKIPPED")
            self.assertEqual(_sha256_tree(deliv), before_tree)
            self.assertEqual((ws / "build_manifest.json").read_text(encoding="utf-8"), before_bm)

    # T03: Strict SQL stage classification & ORC-ORD01 execution order blocking
    def test_t03_sql_stage_classification_and_order_check(self) -> None:
        with tempfile.TemporaryDirectory(prefix="reg_t03_") as tmp:
            src = Path(tmp) / "src"
            out = Path(tmp) / "dist"
            src.mkdir()
            # Filename contains "data" misleadingly, but contains CREATE TABLE
            (src / "create_database.sql").write_text(
                "SET DEFINE OFF;\nCREATE TABLE T_Ord (id NUMBER(10) PRIMARY KEY, nm VARCHAR2(20));\n",
                encoding="utf-8",
            )
            # Filename contains "latest_data" with INSERT (must land in 02_data.sql after 01_schema.sql)
            (src / "latest_data.sql").write_text(
                "SET DEFINE OFF;\nINSERT INTO T_Ord VALUES (1, 'ok');\nCOMMIT;\n",
                encoding="utf-8",
            )
            r_ok = _run_py(PKG_SQL, "--from-dir", str(src), "--out-dir", str(out), "--encoding", "utf8", "--skip-validate")
            self.assertEqual(r_ok.returncode, 0, r_ok.stderr or r_ok.stdout)
            self.assertIn("CREATE TABLE T_Ord", (out / "UTF8" / "01_schema.sql").read_text(encoding="utf-8"))
            self.assertIn("INSERT INTO T_Ord", (out / "UTF8" / "02_data.sql").read_text(encoding="utf-8"))

            # Same-file INSERT before CREATE TABLE must block with ORC-ORD01
            bad_src = Path(tmp) / "bad_src"
            bad_out = Path(tmp) / "bad_dist"
            bad_src.mkdir()
            (bad_src / "01_schema.sql").write_text(
                "INSERT INTO T_Late VALUES (1);\nCREATE TABLE T_Late (id NUMBER(10) PRIMARY KEY);\nCOMMIT;\n",
                encoding="utf-8",
            )
            r_bad = _run_py(PKG_SQL, "--from-dir", str(bad_src), "--out-dir", str(bad_out), "--encoding", "utf8", "--json")
            self.assertNotEqual(r_bad.returncode, 0)
            self.assertIn("ORC-ORD01", r_bad.stdout + r_bad.stderr)

    # T04: Reducing DFD from 5 pages to 1 page removes stale dfd_all_tabs.edx & renames draft deliverable
    def test_t04_dfd_shrink_cleans_old_multitab_edx(self) -> None:
        with tempfile.TemporaryDirectory(prefix="reg_t04_") as tmp:
            ws = Path(tmp) / "ws"
            self._init_and_build_sample(ws)
            self.assertTrue((ws / "diagrams" / "dfd" / "dfd_all_tabs.edx").is_file())
            self.assertTrue((ws / "交付成品" / "01-需求分析" / "三层数据流程图.edx").is_file())

            # Keep only L0 DFD
            for p in (ws / "specs" / "dfd").glob("*.json"):
                if p.name != "dfd_l0.json":
                    p.unlink()

            r_build = _run_py(PRACTICUM, "build", "--dir", str(ws), "--encoding", "both", "--json")
            self.assertEqual(r_build.returncode, 0, r_build.stderr or r_build.stdout)
            self.assertFalse((ws / "diagrams" / "dfd" / "dfd_all_tabs.edx").exists())
            self.assertTrue((ws / "diagrams" / "dfd" / "dfd_l0.edx").is_file())
            self.assertFalse((ws / "交付成品" / "01-需求分析" / "三层数据流程图.edx").exists())
            self.assertTrue((ws / "交付成品" / "01-需求分析" / "数据流程图_仅顶层草稿.edx").is_file())

    # T05: Corrupt JSON fails strictly with filename + line:col (never SKIPPED or PASS)
    def test_t05_corrupt_json_fails_with_exact_location(self) -> None:
        with tempfile.TemporaryDirectory(prefix="reg_t05_") as tmp:
            ws = Path(tmp) / "ws"
            self._init_and_build_sample(ws)

            # Corrupt practicum.json -> immediate exit 1 with line:col
            pm = ws / "practicum.json"
            pm.write_text('{\n  "title": "bad",\n  "paths": { broken }\n}\n', encoding="utf-8")
            r_pm = _run_py(PRACTICUM, "check", "--dir", str(ws), "--json")
            self.assertNotEqual(r_pm.returncode, 0)
            self.assertIn("practicum.json:3:", r_pm.stdout + r_pm.stderr)

            # Restore practicum.json; corrupt dd.json & deck.json
            _run_py(PRACTICUM, "init", "--title", "玩具进销存管理系统", "--out", str(ws), "--with-sample", "--force")
            (ws / "specs" / "dd.json").write_text('{\n  "data_items": [\n    { bad }\n  ]\n}\n', encoding="utf-8")
            (ws / "ppt" / "deck.json").write_text('{"slides": [}', encoding="utf-8")
            r_chk = _run_py(PRACTICUM, "check", "--dir", str(ws), "--json")
            self.assertNotEqual(r_chk.returncode, 0)
            chk = json.loads(r_chk.stdout)
            self.assertFalse(chk["ok"])
            qa_st = next(s for s in chk["stages"] if s["stage"] == "qa")
            self.assertEqual(qa_st["status"], "FAIL")
            self.assertIn("dd.json:3:", qa_st["output"])
            self.assertIn("deck.json:1:", qa_st["output"])

    # T06: Empty JSON file classified as EMPTY and fails build/check
    def test_t06_empty_json_file_rejected(self) -> None:
        with tempfile.TemporaryDirectory(prefix="reg_t06_") as tmp:
            ws = Path(tmp) / "ws"
            _run_py(PRACTICUM, "init", "--title", "空JSON测试", "--out", str(ws), "--with-sample")
            (ws / "specs" / "dd.json").write_text("   \n\t\n", encoding="utf-8")
            res = load_json_strict(ws / "specs" / "dd.json")
            self.assertEqual(res.status, "EMPTY")
            r_build = _run_py(PRACTICUM, "build", "--dir", str(ws), "--only", "tables", "--json")
            self.assertNotEqual(r_build.returncode, 0)
            self.assertEqual(json.loads(r_build.stdout)["stages"][0]["status"], "FAIL")

    # T07: Empty workspace passes draft check (SKIPPED) and fails release check (INCOMPLETE)
    def test_t07_empty_workspace_draft_vs_release(self) -> None:
        with tempfile.TemporaryDirectory(prefix="reg_t07_") as tmp:
            ws = Path(tmp) / "ws"
            _run_py(PRACTICUM, "init", "--title", "空白工作区", "--out", str(ws))
            r_draft = _run_py(PRACTICUM, "check", "--dir", str(ws), "--profile", "draft", "--json")
            self.assertEqual(r_draft.returncode, 0)
            self.assertTrue(json.loads(r_draft.stdout)["ok"])

            r_rel = _run_py(PRACTICUM, "check", "--dir", str(ws), "--profile", "release", "--json")
            self.assertNotEqual(r_rel.returncode, 0)
            rel_data = json.loads(r_rel.stdout)
            self.assertFalse(rel_data["ok"])
            self.assertIn(rel_data["status"], ("MISSING", "INCOMPLETE"))
            rel_map = {s["stage"]: s["status"] for s in rel_data["stages"]}
            self.assertEqual(rel_map.get("release"), "INCOMPLETE")
            self.assertEqual(rel_map.get("artifact_integrity"), "MISSING")

    # T08: check wires --tfd-dir and detects TFD-SINGLE-EXIT
    def test_t08_tfd_single_exit_detected_via_practicum_check(self) -> None:
        with tempfile.TemporaryDirectory(prefix="reg_t08_") as tmp:
            ws = Path(tmp) / "ws"
            self._init_and_build_sample(ws)
            bad_tfd = {
                "title": "单出口测试TFD",
                "roles": [{"id": "r1", "name": "角色"}],
                "nodes": [
                    {"id": "A1", "type": "action", "role": "r1", "name": "开始"},
                    {"id": "Q1", "type": "decision", "role": "r1", "name": "是否通过"},
                    {"id": "A2", "type": "action", "role": "r1", "name": "结束"},
                ],
                "flows": [{"from": "A1", "to": "Q1"}, {"from": "Q1", "to": "A2", "label": "是"}],
            }
            (ws / "specs" / "tfd" / "tfd_bad.json").write_text(json.dumps(bad_tfd, ensure_ascii=False), encoding="utf-8")
            r_chk = _run_py(PRACTICUM, "check", "--dir", str(ws), "--json")
            self.assertNotEqual(r_chk.returncode, 0)
            self.assertIn("TFD-SINGLE-EXIT", r_chk.stdout)

    # T09: Blank DFD page rejected with DFD-EMPTY-PAGE
    def test_t09_blank_dfd_rejected(self) -> None:
        with tempfile.TemporaryDirectory(prefix="reg_t09_") as tmp:
            blank = Path(tmp) / "blank_dfd.json"
            blank.write_text(json.dumps({"page_name": "空DFD", "externals": [], "processes": [], "stores": [], "flows": []}), encoding="utf-8")
            r = _run_py(CHECK_ART, "--dfd", str(blank), "--json")
            self.assertNotEqual(r.returncode, 0)
            self.assertIn("DFD-EMPTY-PAGE", r.stdout)

    # T10: L0-only DFD passes draft, fails release with DFD-INCOMPLETE-LEVELS
    def test_t10_l0_only_dfd_fails_release_profile(self) -> None:
        with tempfile.TemporaryDirectory(prefix="reg_t10_") as tmp:
            l0 = SKILL_ROOT / "scripts" / "qa" / "examples" / "valid_project" / "dfd_l0.json"
            r_draft = _run_py(CHECK_ART, "--dfd", str(l0), "--profile", "draft", "--json")
            self.assertEqual(r_draft.returncode, 0, r_draft.stdout)
            r_rel = _run_py(CHECK_ART, "--dfd", str(l0), "--profile", "release", "--json")
            self.assertNotEqual(r_rel.returncode, 0)
            self.assertIn("DFD-INCOMPLETE-LEVELS", r_rel.stdout)

    # T11: Multi-page dfd_bundle.json supported in build & check --profile release
    def test_t11_dfd_bundle_json_supported(self) -> None:
        with tempfile.TemporaryDirectory(prefix="reg_t11_") as tmp:
            ws = Path(tmp) / "ws"
            _run_py(PRACTICUM, "init", "--title", "玩具进销存管理系统", "--out", str(ws), "--with-sample")
            valid_dir = SKILL_ROOT / "scripts" / "qa" / "examples" / "valid_project"
            pages = [json.loads(p.read_text(encoding="utf-8")) for p in sorted(valid_dir.glob("dfd_*.json"))]
            for p in (ws / "specs" / "dfd").glob("*.json"):
                p.unlink()
            (ws / "specs" / "dfd_bundle.json").write_text(json.dumps({"pages": pages}, ensure_ascii=False), encoding="utf-8")

            r_build = _run_py(PRACTICUM, "build", "--dir", str(ws), "--encoding", "both", "--json")
            self.assertEqual(r_build.returncode, 0, r_build.stderr or r_build.stdout)
            self.assertTrue((ws / "交付成品" / "01-需求分析" / "三层数据流程图.edx").is_file())
            # Base env: verify dfd_bundle.json is wired into QA with all 3 levels.
            r_draft = _run_py(PRACTICUM, "check", "--dir", str(ws), "--profile", "draft", "--strict", "--json")
            self.assertEqual(r_draft.returncode, 0, r_draft.stderr or r_draft.stdout)
            draft_data = json.loads(r_draft.stdout)
            qa_stage = next(s for s in draft_data["stages"] if s["stage"] == "qa")
            self.assertEqual(qa_stage["status"], "PASS", qa_stage)
            self.assertEqual(sorted((qa_stage.get("details") or {}).get("dfd_levels") or []), [0, 1, 2])
            if shutil.which("typst"):
                r_chk = _run_py(PRACTICUM, "check", "--dir", str(ws), "--profile", "release", "--strict", "--json")
                self.assertEqual(r_chk.returncode, 0, r_chk.stderr or r_chk.stdout)

    # T12: Candidate key budget marks UNKNOWN (no false 2NF/3NF), release fails on UNKNOWN
    def test_t12_ck_budget_unknown_nf_blocks_release(self) -> None:
        with tempfile.TemporaryDirectory(prefix="reg_t12_") as tmp:
            def _make_cycle_rel(n: int) -> Path:
                attrs = [f"A{i}" for i in range(n)]
                fds = [{"lhs": [attrs[i]], "rhs": [attrs[(i + 1) % n]]} for i in range(n)]
                p = Path(tmp) / f"rel_{n}.json"
                p.write_text(
                    json.dumps({"relations": [{"name": f"R{n}", "attributes": attrs, "primary_key": ["A0"], "foreign_keys": [], "functional_dependencies": fds}]}),
                    encoding="utf-8",
                )
                return p

            s14 = check_er_and_relations(None, _make_cycle_rel(14))
            self.assertIn(s14.relation_reports[0].normal_form, ("3NF", "BCNF"))
            self.assertEqual(len(s14.relation_reports[0].candidate_keys), 14)
            p15 = _make_cycle_rel(15)
            s15 = check_er_and_relations(None, p15)
            self.assertEqual(s15.relation_reports[0].normal_form, "UNKNOWN")
            self.assertTrue(any(i.code == "REL-CK-SEARCH-INCONCLUSIVE" for i in s15.issues))

            # Verify practicum.py check --profile release blocks UNKNOWN NF
            ws = Path(tmp) / "ws"
            _run_py(PRACTICUM, "init", "--title", "范式UNKNOWN阻断测试", "--out", str(ws))
            shutil.copy2(p15, ws / "specs" / "relations.json")
            r_rel = _run_py(PRACTICUM, "check", "--dir", str(ws), "--profile", "release", "--json")
            self.assertNotEqual(r_rel.returncode, 0)
            qa_st = next(s for s in json.loads(r_rel.stdout)["stages"] if s["stage"] == "qa")
            self.assertIn(qa_st["status"], ("UNKNOWN", "FAIL"))
            self.assertIn("R15", qa_st["details"].get("unknown_nf_relations", []))

    # T13: Encoding switch both -> utf8 -> gbk cleans stale opposite mirror in dist and deliverables
    def test_t13_encoding_switch_cleans_opposite_mirror(self) -> None:
        with tempfile.TemporaryDirectory(prefix="reg_t13_") as tmp:
            ws = Path(tmp) / "ws"
            self._init_and_build_sample(ws, encoding="both")
            self.assertTrue((ws / "sql" / "dist" / "UTF8").is_dir())
            self.assertTrue((ws / "sql" / "dist" / "GBK").is_dir())
            self.assertTrue((ws / "交付成品" / "03-Oracle实施" / "UTF8").is_dir())
            self.assertTrue((ws / "交付成品" / "03-Oracle实施" / "GBK").is_dir())

            # Switch to utf8
            r_u = _run_py(PRACTICUM, "build", "--dir", str(ws), "--encoding", "utf8", "--json")
            self.assertEqual(r_u.returncode, 0, r_u.stderr or r_u.stdout)
            self.assertTrue((ws / "sql" / "dist" / "UTF8").is_dir())
            self.assertFalse((ws / "sql" / "dist" / "GBK").exists())
            self.assertTrue((ws / "交付成品" / "03-Oracle实施" / "UTF8").is_dir())
            self.assertFalse((ws / "交付成品" / "03-Oracle实施" / "GBK").exists())
            bm = json.loads((ws / "build_manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(bm["encoding_mode"], "utf8")

            # Switch to gbk
            r_g = _run_py(PRACTICUM, "build", "--dir", str(ws), "--encoding", "gbk", "--json")
            self.assertEqual(r_g.returncode, 0, r_g.stderr or r_g.stdout)
            self.assertFalse((ws / "sql" / "dist" / "UTF8").exists())
            self.assertTrue((ws / "sql" / "dist" / "GBK").is_dir())
            self.assertFalse((ws / "交付成品" / "03-Oracle实施" / "UTF8").exists())
            self.assertTrue((ws / "交付成品" / "03-Oracle实施" / "GBK").is_dir())
            # Base env: verify GBK single-encoding build passes draft --strict (independent of typst).
            r_draft = _run_py(PRACTICUM, "check", "--dir", str(ws), "--profile", "draft", "--strict", "--json")
            self.assertEqual(r_draft.returncode, 0, r_draft.stderr or r_draft.stdout)
            draft_map = {s["stage"]: s["status"] for s in json.loads(r_draft.stdout)["stages"]}
            for st_name in ("qa", "oracle", "freshness", "artifact_integrity"):
                self.assertEqual(draft_map.get(st_name), "PASS", draft_map)
            if shutil.which("typst"):
                r_chk = _run_py(PRACTICUM, "check", "--dir", str(ws), "--profile", "release", "--strict", "--json")
                self.assertEqual(r_chk.returncode, 0, r_chk.stderr or r_chk.stdout)

    # T14: validate_oracle_sql.py --encoding auto respects sql_manifest.json (no spurious ORC-E02/E03)
    def test_t14_validator_auto_encoding_gbk_and_ascii(self) -> None:
        with tempfile.TemporaryDirectory(prefix="reg_t14_") as tmp:
            ws = Path(tmp) / "ws"
            self._init_and_build_sample(ws, encoding="gbk")
            r = _run_py(VAL_SQL, str(ws / "sql" / "dist"), "--encoding", "auto", "--strict", "--json")
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            codes = {i["code"] for i in json.loads(r.stdout).get("issues", [])}
            self.assertNotIn("ORC-E02", codes)
            self.assertNotIn("ORC-E03", codes)

    # T15: Cross-artifact SSOT (topic mismatch, DD-SQL missing col, count mismatch)
    def test_t15_cross_artifact_ssot_checks(self) -> None:
        valid = SKILL_ROOT / "scripts" / "qa" / "examples" / "valid_project"
        unrelated_deck = SKILL_ROOT / "scripts" / "ppt" / "examples" / "sample_defense_deck.json"
        r = _run_py(
            CHECK_ART,
            "--dfd-dir", str(valid),
            "--er", str(valid / "er_global.json"),
            "--relations", str(valid / "relations.json"),
            "--deck", str(unrelated_deck),
            "--json",
        )
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("CROSS-TOPIC-MISMATCH", r.stdout)

        with tempfile.TemporaryDirectory(prefix="reg_t15_") as tmp:
            ws = Path(tmp) / "ws"
            self._init_and_build_sample(ws)
            # Remove SupPhone from dd.json -> CROSS-DD-SQL-MISSING-COL
            dd_p = ws / "specs" / "dd.json"
            dd = json.loads(dd_p.read_text(encoding="utf-8"))
            dd["data_items"] = [x for x in dd["data_items"] if x["name"] != "SupPhone"]
            dd_p.write_text(json.dumps(dd, ensure_ascii=False), encoding="utf-8")
            # Wrong count in project_facts.json -> CROSS-COUNT-MISMATCH
            fp = ws / "specs" / "project_facts.json"
            facts = json.loads(fp.read_text(encoding="utf-8"))
            facts["counts"]["tables"] = 99
            fp.write_text(json.dumps(facts, ensure_ascii=False), encoding="utf-8")
            r_chk = _run_py(PRACTICUM, "check", "--dir", str(ws), "--json")
            self.assertNotEqual(r_chk.returncode, 0)
            self.assertIn("CROSS-DD-SQL-MISSING-COL", r_chk.stdout)
            self.assertIn("CROSS-COUNT-MISMATCH", r_chk.stdout)

    # T16: Privacy redaction & unified 4-level authorization gates
    def test_t16_redaction_and_auth_gates(self) -> None:
        raw_obj = {"uid": "123456", "cpi": "999888", "realname": "测试学生", "school": "某高校", "course_name": "数据库综合实践"}
        red = redact_obj(raw_obj)
        self.assertNotIn("123456", json.dumps(red, ensure_ascii=False))
        self.assertNotIn("999888", json.dumps(red, ensure_ascii=False))
        self.assertNotIn("测试学生", json.dumps(red, ensure_ascii=False))
        self.assertEqual(red["course_name"], "数据库综合实践")
        self.assertNotIn("secret_tok", redact_text("token=secret_tok"))
        summary = safe_identity_summary(
            {"logged_in": True, "session_valid": True, "uid": "123456", "cpi": "999888", "realname": "测试学生"},
            course_count=3,
        )
        self.assertNotIn("uid", summary)
        self.assertNotIn("123456", json.dumps(summary, ensure_ascii=False))

        # DRAFT without --confirm-draft -> exit 2
        r_draft = _run_py(CHAOXING_CLI, "dowork-save-draft", "--work-id", "1", "--course", "1")
        self.assertEqual(r_draft.returncode, 2)
        # SEND without --auto-send --ack-risk -> exit 2
        r_send = _run_py(CHAOXING_CLI, "dialogue-send", "--course", "1", "--relation", "x", "--record-uuid", "y", "--text", "hi")
        self.assertEqual(r_send.returncode, 2)
        r_copilot = _run_py(CHAOXING_COPILOT, "work-save-draft", "--match", "dowork")
        self.assertEqual(r_copilot.returncode, 2)

    # T17: Path traversal escape, overlapping deliverables, and unmanaged directory protection
    def test_t17_workspace_isolation_and_managed_marker(self) -> None:
        with tempfile.TemporaryDirectory(prefix="reg_t17_") as tmp:
            ws = Path(tmp) / "ws"
            _run_py(PRACTICUM, "init", "--title", "隔离测试", "--out", str(ws))
            pm = ws / "practicum.json"
            base = json.loads(pm.read_text(encoding="utf-8"))

            # 1. Traversal outside workspace rejected
            escaped = dict(base)
            escaped["paths"] = dict(base["paths"], deliverables_dir="../escaped_out")
            pm.write_text(json.dumps(escaped, ensure_ascii=False), encoding="utf-8")
            r_esc = _run_py(PRACTICUM, "build", "--dir", str(ws), "--json")
            self.assertNotEqual(r_esc.returncode, 0)
            self.assertIn("outside workspace", (r_esc.stdout + r_esc.stderr).lower())

            # 2. Overlapping deliverables_dir with sql_src_dir rejected
            overlap = dict(base)
            overlap["paths"] = dict(base["paths"], deliverables_dir="sql/src")
            pm.write_text(json.dumps(overlap, ensure_ascii=False), encoding="utf-8")
            r_ov = _run_py(PRACTICUM, "build", "--dir", str(ws), "--json")
            self.assertNotEqual(r_ov.returncode, 0)
            self.assertIn("overlap", (r_ov.stdout + r_ov.stderr).lower())

            # 3. Unmanaged non-empty 交付成品/ without .practicum-managed refused
            pm.write_text(json.dumps(base, ensure_ascii=False), encoding="utf-8")
            _run_py(PRACTICUM, "init", "--title", "玩具进销存管理系统", "--out", str(ws), "--with-sample", "--force")
            unmanaged = ws / "交付成品"
            unmanaged.mkdir(parents=True, exist_ok=True)
            keep_file = unmanaged / "student_personal_notes.txt"
            keep_file.write_text("DO NOT DELETE", encoding="utf-8")
            r_unm = _run_py(PRACTICUM, "build", "--dir", str(ws), "--json")
            self.assertNotEqual(r_unm.returncode, 0)
            self.assertTrue(keep_file.is_file())
            self.assertEqual(keep_file.read_text(encoding="utf-8"), "DO NOT DELETE")

    # T18: Mid-build PPT failure leaves no .staging_deliverables/ and keeps previous 交付成品/
    def test_t18_mid_build_failure_atomic_rollback(self) -> None:
        with tempfile.TemporaryDirectory(prefix="reg_t18_") as tmp:
            ws = Path(tmp) / "ws"
            self._init_and_build_sample(ws)
            deliv = ws / "交付成品"
            before = _sha256_tree(deliv)

            # Corrupt deck.json so ppt fails while diagrams/tables/sql succeed
            (ws / "ppt" / "deck.json").write_text("{corrupt", encoding="utf-8")
            r_fail = _run_py(PRACTICUM, "build", "--dir", str(ws), "--encoding", "both", "--json")
            self.assertNotEqual(r_fail.returncode, 0)
            self.assertFalse((ws / ".staging_deliverables").exists())
            self.assertFalse((ws / ".prev_deliverables").exists())
            self.assertEqual(_sha256_tree(deliv), before)

    # T19: Missing required tool (typst) in release profile -> INCOMPLETE
    def test_t19_missing_typst_fails_release_allows_draft(self) -> None:
        with tempfile.TemporaryDirectory(prefix="reg_t19_") as tmp:
            ws = Path(tmp) / "ws"
            self._init_and_build_sample(ws)
            no_typst_env = dict(os.environ)
            # Minimal PATH without typst binary dir
            empty_bin = Path(tmp) / "empty_bin"
            empty_bin.mkdir()
            no_typst_env["PATH"] = str(empty_bin)

            r_rel = _run_py(PRACTICUM, "check", "--dir", str(ws), "--profile", "release", "--json", env=no_typst_env)
            self.assertNotEqual(r_rel.returncode, 0)
            data = json.loads(r_rel.stdout)
            self.assertEqual(data["status"], "INCOMPLETE")
            self.assertIn("typst", r_rel.stdout.lower())

            r_draft = _run_py(PRACTICUM, "check", "--dir", str(ws), "--profile", "draft", "--json", env=no_typst_env)
            self.assertEqual(r_draft.returncode, 0, r_draft.stdout)

    # T20: Unified golden sample end-to-end (玩具进销存管理系统) passes release --strict 100%
    def test_t20_unified_golden_sample_all_green(self) -> None:
        with tempfile.TemporaryDirectory(prefix="reg_t20_") as tmp:
            ws = Path(tmp) / "ws"
            build_data = self._init_and_build_sample(ws, encoding="both")
            self.assertTrue(build_data["ok"])

            # Verify build_manifest.json conforms strictly to JSON Schema
            bm_res = load_json_strict(ws / "build_manifest.json")
            self.assertEqual(bm_res.status, "READY")
            self.assertEqual(validate_against_schema(bm_res.data, "build-manifest"), [])

            # Verify project_facts.json conforms strictly to JSON Schema
            pf_res = load_json_strict(ws / "specs" / "project_facts.json")
            self.assertEqual(pf_res.status, "READY")
            self.assertEqual(validate_against_schema(pf_res.data, "project-facts"), [])

            if shutil.which("typst"):
                # Full env: check --profile release --strict passes 0 errors, 0 warnings (incl. paper PDF)
                self.assertTrue((ws / "交付成品" / "04-论文与汇报" / "课程论文.pdf").is_file())
                r_chk = _run_py(PRACTICUM, "check", "--dir", str(ws), "--profile", "release", "--strict", "--json")
                self.assertEqual(r_chk.returncode, 0, r_chk.stderr or r_chk.stdout)
                chk = json.loads(r_chk.stdout)
                self.assertTrue(chk["ok"])
                self.assertEqual(chk["status"], "PASS")
                for st in chk["stages"]:
                    self.assertEqual(st["status"], "PASS", st)
            else:
                # Base env (no typst): all pure-Python stages PASS; release reports INCOMPLETE only for typst/paper PDF
                r_draft = _run_py(PRACTICUM, "check", "--dir", str(ws), "--profile", "draft", "--strict", "--json")
                self.assertEqual(r_draft.returncode, 0, r_draft.stderr or r_draft.stdout)
                draft = json.loads(r_draft.stdout)
                self.assertTrue(draft["ok"])
                self.assertEqual(draft["status"], "PASS")
                for st in draft["stages"]:
                    self.assertEqual(st["status"], "PASS", st)

                r_rel = _run_py(PRACTICUM, "check", "--dir", str(ws), "--profile", "release", "--strict", "--json")
                self.assertNotEqual(r_rel.returncode, 0)
                rel = json.loads(r_rel.stdout)
                self.assertEqual(rel["status"], "INCOMPLETE")
                rel_st = next(s for s in rel["stages"] if s["stage"] == "release")
                missing = (rel_st.get("details") or {}).get("missing") or []
                self.assertTrue(missing)
                self.assertTrue(all(("typst" in m.lower() or "report/" in m.lower()) for m in missing), missing)

            # Verify single business domain across TFD, DFD, ER, deck, facts
            for p in (
                ws / "specs" / "tfd" / "tfd_toy_flow.json",
                ws / "specs" / "dfd" / "dfd_l0.json",
                ws / "specs" / "er" / "er_global.json",
                ws / "specs" / "project_facts.json",
                ws / "ppt" / "deck.json",
            ):
                self.assertIn("玩具", p.read_text(encoding="utf-8"), f"Missing unified topic in {p.name}")

            # Verify PPTX quality audit: high=0, medium=0
            r_ppt = _run_py(AUDIT_PPT, str(ws / "ppt" / "defense.pptx"), "--fail-on", "medium", "--json")
            self.assertEqual(r_ppt.returncode, 0, r_ppt.stdout)
            fc = json.loads(r_ppt.stdout)["finding_counts"]
            self.assertEqual(fc["high"], 0)
            self.assertEqual(fc["medium"], 0)


if __name__ == "__main__":
    unittest.main()
