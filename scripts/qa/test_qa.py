#!/usr/bin/env python3
"""Unit & integration test suite for the NWAFU Cross-Artifact Practicum QA Validator."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

QA_DIR = Path(__file__).resolve().parent
EXAMPLES_DIR = QA_DIR / "examples"
VALID_DIR = EXAMPLES_DIR / "valid_project"
CLI = QA_DIR / "check_artifacts.py"

if str(QA_DIR) not in sys.path:
    sys.path.insert(0, str(QA_DIR))

from check_artifacts import run_qa
from json_schema import SCHEMAS_DIR, list_schemas, load_json_strict, validate_against_schema
from schema_checker import attribute_closure, check_er_and_relations, find_candidate_keys


def _codes(report: dict, severity: str | None = None) -> set[str]:
    return {
        i["code"]
        for i in report["issues"]
        if severity is None or i["severity"] == severity
    }


class TestValidProject(unittest.TestCase):
    def test_valid_relations_against_edraw_global_er(self) -> None:
        edraw_er = QA_DIR.parent / "edraw" / "examples" / "sample_er_global.json"
        if not edraw_er.is_file():
            self.skipTest("scripts/edraw/examples/sample_er_global.json not present")
        report = run_qa(
            er_file=str(edraw_er),
            relations_file=str(VALID_DIR / "relations.json"),
        )
        self.assertTrue(report["ok"], msg=report["issues"])
        self.assertEqual(report["counts"]["errors"], 0)
        self.assertEqual(report["counts"]["warnings"], 0)

    def test_cli_mixed_dfd_dir_skips_non_dfd_specs_strict(self) -> None:
        proc = subprocess.run(
            [
                sys.executable,
                str(CLI),
                "--strict",
                "--dfd-dir", str(VALID_DIR),
                "--dd", str(VALID_DIR / "dd.json"),
                "--er", str(VALID_DIR / "er_global.json"),
                "--relations", str(VALID_DIR / "relations.json"),
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stderr + proc.stdout)
        self.assertIn("[DFD] pages=5 flows=21 stores=4 parents=4 leaves=9", proc.stdout)
        self.assertIn("Summary: PASS (0 error(s), 0 warning(s)", proc.stdout)

    def test_dfd_dir_only_ignores_non_dfd_json(self) -> None:
        report = run_qa(dfd_dirs=[str(VALID_DIR)])
        self.assertTrue(report["ok"], msg=report["issues"])
        self.assertEqual(report["counts"]["errors"], 0)
        self.assertEqual(report["counts"]["warnings"], 0)
        self.assertEqual(report["dfd"]["pages"], 5)

    def test_explicit_dfd_flag_stays_strict_on_non_dfd_file(self) -> None:
        report = run_qa(dfd_files=[str(VALID_DIR / "dd.json")])
        self.assertFalse(report["ok"])
        self.assertIn("DFD-R3-ISOLATED", _codes(report, "error"))

    def test_dfd_dir_skips_bundle_wrapper_when_split_pages_coexist(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            dfd_dir = Path(tmp) / "dfd"
            dfd_dir.mkdir()
            pages = []
            for p in sorted(VALID_DIR.glob("dfd_*.json")):
                text = p.read_text(encoding="utf-8")
                (dfd_dir / p.name).write_text(text, encoding="utf-8")
                pages.append(json.loads(text))
            bundle_path = dfd_dir / "all_dfd_bundle.json"
            bundle_path.write_text(
                json.dumps({"title": "DFD Bundle", "pages": pages}, ensure_ascii=False),
                encoding="utf-8",
            )
            # Also verify a multi-page wrapper without the _bundle.json suffix is skipped.
            alt_wrapper = dfd_dir / "combined_pages.json"
            alt_wrapper.write_text(
                json.dumps({"pages": pages}, ensure_ascii=False),
                encoding="utf-8",
            )
            report = run_qa(
                dfd_dirs=[str(dfd_dir)],
                dd_file=str(VALID_DIR / "dd.json"),
                er_file=str(VALID_DIR / "er_global.json"),
                relations_file=str(VALID_DIR / "relations.json"),
            )
            self.assertTrue(report["ok"], msg=report["issues"])
            self.assertEqual(report["counts"]["errors"], 0)
            self.assertEqual(report["counts"]["warnings"], 0)
            self.assertEqual(report["dfd"]["pages"], 5)

            # Explicit --dfd stays strict and reports duplicate decomposition.
            strict_report = run_qa(
                dfd_files=[str(bundle_path), str(dfd_dir / "dfd_l1.json")],
            )
            self.assertFalse(strict_report["ok"])
            self.assertIn("DFD-DUP-DECOMPOSITION", _codes(strict_report, "error"))

    def test_dfd_dir_accepts_bundle_when_no_split_pages(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            dfd_dir = Path(tmp) / "bundle_only"
            dfd_dir.mkdir()
            pages = [json.loads(p.read_text(encoding="utf-8")) for p in sorted(VALID_DIR.glob("dfd_*.json"))]
            (dfd_dir / "all_dfd_bundle.json").write_text(
                json.dumps({"title": "DFD Bundle", "pages": pages}, ensure_ascii=False),
                encoding="utf-8",
            )
            report = run_qa(dfd_dirs=[str(dfd_dir)])
            self.assertTrue(report["ok"], msg=report["issues"])
            self.assertEqual(report["dfd"]["pages"], 5)

    def test_cli_multi_dfd_args_pass_strict(self) -> None:
        dfd_files = sorted(str(p) for p in VALID_DIR.glob("dfd_*.json"))
        proc = subprocess.run(
            [
                sys.executable,
                str(CLI),
                "--dfd", *dfd_files,
                "--dd", str(VALID_DIR / "dd.json"),
                "--er", str(VALID_DIR / "er_global.json"),
                "--relations", str(VALID_DIR / "relations.json"),
                "--strict",
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stderr + proc.stdout)
        self.assertIn("Summary: PASS (0 error(s), 0 warning(s)", proc.stdout)

    def test_valid_project_dfd_dd_er_rel_zero_errors_zero_warnings(self) -> None:
        dfd_files = sorted(str(p) for p in VALID_DIR.glob("dfd_*.json"))
        report = run_qa(
            dfd_files=dfd_files,
            dd_file=str(VALID_DIR / "dd.json"),
            er_file=str(VALID_DIR / "er_global.json"),
            relations_file=str(VALID_DIR / "relations.json"),
        )
        self.assertEqual(report["counts"]["errors"], 0, msg=report["issues"])
        self.assertEqual(report["counts"]["warnings"], 0, msg=report["issues"])
        self.assertTrue(report["ok"])
        self.assertEqual(report["dfd"]["pages"], 5)
        self.assertEqual(report["dfd"]["flows"], 21)
        self.assertEqual(report["dfd"]["stores"], 4)
        self.assertEqual(len(report["dfd"]["leaf_processes"]), 9)
        for rel in report["relations"]:
            self.assertIn(rel["normal_form"], ("3NF", "BCNF"))

    def test_cli_valid_with_strict_and_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            dfd_dir = Path(tmp) / "dfd"
            dfd_dir.mkdir()
            for p in VALID_DIR.glob("dfd_*.json"):
                (dfd_dir / p.name).write_text(p.read_text(encoding="utf-8"), encoding="utf-8")
            proc = subprocess.run(
                [
                    sys.executable,
                    str(CLI),
                    "--dfd-dir", str(dfd_dir),
                    "--dd", str(VALID_DIR / "dd.json"),
                    "--er", str(VALID_DIR / "er_global.json"),
                    "--relations", str(VALID_DIR / "relations.json"),
                    "--strict",
                    "--json",
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
            )
            self.assertEqual(proc.returncode, 0, msg=proc.stderr + proc.stdout)
            data = json.loads(proc.stdout)
            self.assertTrue(data["ok"])
            self.assertEqual(data["counts"]["errors"], 0)
            self.assertEqual(data["counts"]["warnings"], 0)


class TestDfdRules(unittest.TestCase):
    def test_parent_child_imbalance(self) -> None:
        report = run_qa(dfd_files=[str(EXAMPLES_DIR / "invalid_dfd_imbalance.json")])
        err_codes = _codes(report, "error")
        self.assertFalse(report["ok"])
        self.assertIn("DFD-R2-BAL-MISSING", err_codes)  # F2 missing in L1
        self.assertIn("DFD-R2-BAL-EXTRA", err_codes)    # F9 extra in L1
        self.assertIn("DFD-R2-BAL-DIR", err_codes)      # F4 flipped out->in
        self.assertIn("DFD-R2-BAL-LABEL", err_codes)    # F3 renamed

    def test_redlines_and_invalid_ids(self) -> None:
        report = run_qa(dfd_files=[str(EXAMPLES_DIR / "invalid_dfd_redlines.json")])
        err_codes = _codes(report, "error")
        self.assertIn("DFD-ID-INVALID", err_codes)
        self.assertIn("DFD-R1-NO-PROCESS", err_codes)
        self.assertIn("DFD-R3-BLACKHOLE", err_codes)
        self.assertIn("DFD-R3-MIRACLE", err_codes)

    def test_guidelines_proc_count_and_uniform_depth(self) -> None:
        spec = {
            "pages": [
                {
                    "page_name": "L0",
                    "externals": [{"id": "E1", "name": "顾客"}],
                    "processes": [{"id": "P0", "name": "系统"}],
                    "stores": [],
                    "flows": [
                        {"id": "F1", "from": "E1", "to": "P0", "label": "输入"},
                        {"id": "F2", "from": "P0", "to": "E1", "label": "输出"},
                    ],
                },
                {
                    "page_name": "L1",
                    "boundary": {"id": "P0"},
                    "externals": [{"id": "E1", "name": "顾客"}],
                    "processes": [
                        {"id": "P1", "name": "模块1"},
                        {"id": "P2", "name": "模块2"},
                    ],
                    "stores": [],
                    "flows": [
                        {"id": "F1", "from": "E1", "to": "P1", "label": "输入"},
                        {"id": "F3", "from": "P1", "to": "P2", "label": "中间"},
                        {"id": "F2", "from": "P2", "to": "E1", "label": "输出"},
                    ],
                },
                {
                    "page_name": "L2-P1",
                    "boundary": {"id": "P1"},
                    "externals": [{"id": "E1", "name": "顾客"}],
                    "processes": [
                        {"id": "P1.1", "name": "子1"},
                        {"id": "P1.2", "name": "子2"},
                    ],
                    "stores": [],
                    "flows": [
                        {"id": "F1", "from": "E1", "to": "P1.1", "label": "输入"},
                        {"id": "F4", "from": "P1.1", "to": "P1.2", "label": "传递"},
                        {"id": "F3", "from": "P1.2", "to": "E1", "label": "中间"},
                    ],
                },
            ]
        }
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "dfd.json"
            p.write_text(json.dumps(spec, ensure_ascii=False), encoding="utf-8")
            report = run_qa(dfd_files=[str(p)])
            warn_codes = _codes(report, "warning")
            self.assertIn("DFD-GUIDE-PROC-COUNT", warn_codes)
            self.assertIn("DFD-GUIDE-UNIFORM-DEPTH", warn_codes)


class TestDdAndCrossConsistency(unittest.TestCase):
    def test_dd_mismatch_and_nonleaf_and_cycle(self) -> None:
        dfd_files = sorted(str(p) for p in VALID_DIR.glob("dfd_*.json"))
        report = run_qa(
            dfd_files=dfd_files,
            dd_file=str(EXAMPLES_DIR / "invalid_dd_mismatch.json"),
        )
        err_codes = _codes(report, "error")
        self.assertFalse(report["ok"])
        self.assertIn("DD-REF-UNKNOWN-ITEM", err_codes)     # DI-99 undefined
        self.assertIn("DD-DS-CYCLE", err_codes)             # DS-1 <-> DS-2
        self.assertIn("X-DFD-DD-FLOW-MISSING", err_codes)   # F2..F21 missing
        self.assertIn("X-DFD-DD-FLOW-ORPHAN", err_codes)    # F99 orphan
        self.assertIn("X-DFD-DD-PROC-NONLEAF", err_codes)   # P1 is parent!
        self.assertIn("X-DFD-DD-PROC-MISSING", err_codes)   # P1.1..P3.3 missing
        self.assertIn("X-DFD-DD-STORE-MISSING", err_codes)  # S2..S4 missing

    def test_dd_missing_official_table(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "bad_dd.json"
            p.write_text(json.dumps({"data_items": []}), encoding="utf-8")
            report = run_qa(dd_file=str(p))
            err_codes = _codes(report, "error")
            self.assertIn("DD-TABLE-MISSING", err_codes)
            self.assertIn("DD-TABLE-EMPTY", err_codes)

    def test_dd_data_item_accepts_constraints_aliases(self) -> None:
        base = json.loads((VALID_DIR / "dd.json").read_text(encoding="utf-8"))
        for alias in ("constraints", "约束规则"):
            with self.subTest(alias=alias):
                dd_copy = json.loads(json.dumps(base, ensure_ascii=False))
                for item in dd_copy["data_items"]:
                    item[alias] = item.pop("relation", "—")
                with tempfile.TemporaryDirectory() as tmp:
                    p = Path(tmp) / "dd_alias.json"
                    p.write_text(json.dumps(dd_copy, ensure_ascii=False), encoding="utf-8")
                    report = run_qa(dd_file=str(p))
                    self.assertNotIn("DD-COL-MISSING", _codes(report, "error"), msg=report["issues"])
                    self.assertTrue(report["ok"], msg=report["issues"])

        # Omitting all three aliases still triggers DD-COL-MISSING.
        dd_missing = json.loads(json.dumps(base, ensure_ascii=False))
        dd_missing["data_items"][0].pop("relation", None)
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "dd_missing_rel.json"
            p.write_text(json.dumps(dd_missing, ensure_ascii=False), encoding="utf-8")
            report = run_qa(dd_file=str(p))
            self.assertIn("DD-COL-MISSING", _codes(report, "error"))


class TestSchemaAnd3NF(unittest.TestCase):
    def test_armstrong_closure_and_candidate_keys(self) -> None:
        u = frozenset(["A", "B", "C", "D"])
        fds = [
            (frozenset(["A"]), frozenset(["B"])),
            (frozenset(["B"]), frozenset(["C"])),
        ]
        self.assertEqual(attribute_closure(frozenset(["A"]), fds), frozenset(["A", "B", "C"]))

        atomic_multi = [
            (frozenset(["A", "B"]), "C"),
            (frozenset(["C"]), "B"),
        ]
        keys, exhaustive = find_candidate_keys(frozenset(["A", "B", "C"]), atomic_multi)
        self.assertTrue(exhaustive)
        self.assertEqual(keys, [frozenset(["A", "B"]), frozenset(["A", "C"])])

    def test_partial_dependency_2nf_violation(self) -> None:
        report = run_qa(relations_file=str(EXAMPLES_DIR / "invalid_rel_2nf.json"))
        self.assertFalse(report["ok"])
        self.assertIn("REL-2NF-VIOLATION", _codes(report, "error"))
        rel = report["relations"][0]
        self.assertEqual(rel["normal_form"], "1NF")
        self.assertTrue(rel["partial_deps"])

    def test_transitive_dependency_3nf_violation(self) -> None:
        report = run_qa(relations_file=str(EXAMPLES_DIR / "invalid_rel_3nf.json"))
        self.assertFalse(report["ok"])
        self.assertIn("REL-3NF-VIOLATION", _codes(report, "error"))
        rel = report["relations"][0]
        self.assertEqual(rel["normal_form"], "2NF")
        self.assertTrue(rel["transitive_deps"])

    def test_3nf_pass_when_rhs_is_prime_but_not_bcnf(self) -> None:
        spec = {
            "relations": [
                {
                    "name": "Teach",
                    "attributes": ["StudentID", "Course", "Teacher"],
                    "primary_key": ["StudentID", "Course"],
                    "foreign_keys": [],
                    "functional_dependencies": [
                        {"lhs": ["StudentID", "Course"], "rhs": ["Teacher"]},
                        {"lhs": ["Teacher"], "rhs": ["Course"]},
                    ],
                }
            ]
        }
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "rel_3nf_not_bcnf.json"
            p.write_text(json.dumps(spec), encoding="utf-8")
            report = run_qa(relations_file=str(p))
            self.assertTrue(report["ok"], msg=report["issues"])
            self.assertEqual(report["relations"][0]["normal_form"], "3NF")
            self.assertEqual(len(report["relations"][0]["candidate_keys"]), 2)
            self.assertIn("REL-BCNF-NOTE", _codes(report, "info"))

    def test_er_missing_entity_mn_and_bad_fk(self) -> None:
        er_spec = {
            "entities": [
                {"id": "student", "name": "学生"},
                {"id": "course", "name": "课程"},
            ],
            "relationships": [
                {
                    "id": "sc",
                    "name": "选课",
                    "ends": [
                        {"entity": "student", "card": "m"},
                        {"entity": "course", "card": "n"},
                    ],
                }
            ],
        }
        rel_spec = {
            "relations": [
                {
                    "name": "Student",
                    "source_er": ["student", "sc"],
                    "attributes": ["StuID", "StuName"],
                    "primary_key": ["StuID"],
                    "foreign_keys": [
                        {"columns": ["StuName"], "ref_table": "Ghost", "ref_columns": ["ID"]}
                    ],
                    "functional_dependencies": [
                        {"lhs": ["StuID"], "rhs": ["StuName"]}
                    ],
                }
            ]
        }
        with tempfile.TemporaryDirectory() as tmp:
            er_p = Path(tmp) / "er.json"
            rel_p = Path(tmp) / "rel.json"
            er_p.write_text(json.dumps(er_spec, ensure_ascii=False), encoding="utf-8")
            rel_p.write_text(json.dumps(rel_spec, ensure_ascii=False), encoding="utf-8")
            report = run_qa(er_file=str(er_p), relations_file=str(rel_p))
            err_codes = _codes(report, "error")
            self.assertIn("X-ER-REL-MISSING-ENTITY", err_codes)
            self.assertIn("X-ER-REL-MN-MERGED", err_codes)
            self.assertIn("REL-FK-UNKNOWN-TABLE", err_codes)

    def test_cli_strict_exits_2_on_warnings_only(self) -> None:
        rel_spec = {
            "relations": [
                {
                    "name": "NoFdTable",
                    "attributes": ["ID", "Name"],
                    "primary_key": ["ID"],
                    "foreign_keys": [],
                }
            ]
        }
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "rel.json"
            p.write_text(json.dumps(rel_spec), encoding="utf-8")
            proc = subprocess.run(
                [sys.executable, str(CLI), "--relations", str(p), "--strict"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
            )
            self.assertEqual(proc.returncode, 2, msg=proc.stdout + proc.stderr)

    def test_er_isolated_entity_and_disconnected_components(self) -> None:
        er_spec = {
            "entities": [
                {"id": "member", "name": "会员"},
                {"id": "card", "name": "会员卡"},
                {"id": "trial", "name": "访客体验"},
                {"id": "equip", "name": "健身设备"},
                {"id": "repair", "name": "故障报修"},
            ],
            "relationships": [
                {"id": "r1", "name": "办理", "ends": [{"entity": "member", "card": "1"}, {"entity": "card", "card": "n"}]},
                {"id": "r2", "name": "报修", "ends": [{"entity": "equip", "card": "1"}, {"entity": "repair", "card": "n"}]},
            ],
        }
        with tempfile.TemporaryDirectory() as tmp:
            er_p = Path(tmp) / "er_iso.json"
            er_p.write_text(json.dumps(er_spec, ensure_ascii=False), encoding="utf-8")
            report = run_qa(er_file=str(er_p))
            warn_codes = _codes(report, "warning")
            self.assertIn("ER-ISOLATED-ENTITY", warn_codes)
            self.assertIn("ER-DISCONNECTED-COMP", warn_codes)
            self.assertEqual(report["counts"]["errors"], 0)

    def test_dd_truncated_detection(self) -> None:
        dd = json.loads((VALID_DIR / "dd.json").read_text(encoding="utf-8"))
        dd["processes"][0]["description"] = "核验客户身份并创建或变更会员档案…"
        dd["data_flows"][0]["description"] = "会员开卡信息提交..."
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "dd_trunc.json"
            p.write_text(json.dumps(dd, ensure_ascii=False), encoding="utf-8")
            report = run_qa(dd_file=str(p))
            trunc = [i for i in report["issues"] if i["code"] == "DD-TRUNCATED"]
            self.assertEqual(len(trunc), 2, trunc)
            self.assertFalse(report["ok"])

    def test_r2_dd_flow_gap_orphan_di_and_proc_flow_mismatch(self) -> None:
        dd = json.loads((VALID_DIR / "dd.json").read_text(encoding="utf-8"))
        # Create F19 gap by removing F19 and its refs
        dd["data_flows"] = [f for f in dd["data_flows"] if f["id"] != "F19"]
        for p in dd["processes"]:
            p["inputs"] = [x for x in p["inputs"] if x != "F19"]
            p["outputs"] = [x for x in p["outputs"] if x != "F19"]
        # Add orphan DI-99
        dd["data_items"].append(
            {"id": "DI-99", "name": "UnusedMin", "meaning": "孤立字段", "relation": "—", "type": "NUMBER", "length": 4, "range": ">0"}
        )
        # Create P2.1 / P2.2 vs F18 mismatch (F18 says source=P2.1, move F18 from P2.1 outputs to P2.2 outputs)
        for p in dd["processes"]:
            if p["id"] == "P2.1":
                p["outputs"] = [x for x in p["outputs"] if x != "F18"]
            if p["id"] == "P2.2":
                p["outputs"].append("F18")
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "dd_r2.json"
            p.write_text(json.dumps(dd, ensure_ascii=False), encoding="utf-8")
            report = run_qa(dd_file=str(p))
            warn_codes = _codes(report, "warning")
            err_codes = _codes(report, "error")
            self.assertIn("DD-FLOW-GAP", warn_codes)
            self.assertIn("DD-ORPHAN-DI", warn_codes)
            self.assertIn("DD-PROC-FLOW-MISMATCH", err_codes)
            self.assertFalse(report["ok"])

    def test_r2_rel_nullable_contradiction(self) -> None:
        spec = {
            "relations": [
                {
                    "name": "VISITOR_TRIAL",
                    "attributes": ["TrialNo", "CourseNo", "Note"],
                    "primary_key": ["TrialNo"],
                    "foreign_keys": [],
                    "columns": [
                        {"name": "TrialNo", "constraints": "PK, NOT NULL", "description": "体验单号，不能为空"},
                        {"name": "CourseNo", "constraints": "FK -> COURSE(CourseNo), NOT NULL", "description": "可选，自由器械区体验为空"},
                        {"name": "Note", "constraints": "NULL", "description": "可选备注"},
                    ],
                    "functional_dependencies": [
                        {"lhs": ["TrialNo"], "rhs": ["CourseNo", "Note"]}
                    ],
                }
            ]
        }
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "rel_contradict.json"
            p.write_text(json.dumps(spec, ensure_ascii=False), encoding="utf-8")
            report = run_qa(relations_file=str(p))
            hits = [i for i in report["issues"] if i["code"] == "REL-NULLABLE-CONTRADICTION"]
            self.assertEqual(len(hits), 1, hits)
            self.assertEqual(hits[0]["context"], "VISITOR_TRIAL.CourseNo")
            self.assertFalse(report["ok"])

    def test_r2_tfd_single_exit(self) -> None:
        tfd_bad = {
            "title": "课程预约业务流程图",
            "page_name": "TFD-2",
            "roles": [{"id": "member", "name": "会员"}, {"id": "ops", "name": "前台与运营人员"}],
            "nodes": [
                {"id": "A1", "type": "action", "role": "member", "name": "申请预约"},
                {"id": "Q1", "type": "decision", "role": "ops", "name": "余位且课时足"},
                {"id": "A2", "type": "action", "role": "ops", "name": "确认预约"},
            ],
            "flows": [
                {"from": "A1", "to": "Q1"},
                {"from": "Q1", "to": "A2", "label": "通过"},
            ],
        }
        with tempfile.TemporaryDirectory() as tmp:
            p_bad = Path(tmp) / "tfd_bad.json"
            p_bad.write_text(json.dumps(tfd_bad, ensure_ascii=False), encoding="utf-8")
            report = run_qa(tfd_files=[str(p_bad)])
            self.assertFalse(report["ok"])
            self.assertIn("TFD-SINGLE-EXIT", _codes(report, "error"))

            sample_tfd = QA_DIR.parent / "edraw" / "examples" / "sample_tfd.json"
            if sample_tfd.is_file():
                ok_report = run_qa(tfd_files=[str(sample_tfd)])
                self.assertTrue(ok_report["ok"], ok_report["issues"])
                self.assertNotIn("TFD-SINGLE-EXIT", _codes(ok_report))


class TestJsonSchemaAndStrictLoader(unittest.TestCase):
    EXPECTED_SCHEMAS = {
        "practicum.schema.json",
        "tfd.schema.json",
        "dfd.schema.json",
        "er.schema.json",
        "dd.schema.json",
        "relations.schema.json",
        "deck.schema.json",
        "project-facts.schema.json",
        "build-manifest.schema.json",
    }

    def test_all_nine_schemas_exist_and_parse(self) -> None:
        found = set(list_schemas())
        self.assertTrue(self.EXPECTED_SCHEMAS.issubset(found), f"Missing: {self.EXPECTED_SCHEMAS - found}")
        for name in sorted(self.EXPECTED_SCHEMAS):
            res = load_json_strict(SCHEMAS_DIR / name)
            self.assertEqual(res.status, "READY", res.format_error())
            self.assertIsInstance(res.data, dict)
            self.assertEqual(res.data.get("$schema"), "https://json-schema.org/draft/2020-12/schema")

    def test_load_json_strict_four_states_and_lineno_colno(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            # 1. MISSING
            missing = load_json_strict(tdir / "nope.json")
            self.assertEqual(missing.status, "MISSING")

            # 2. EMPTY
            empty_p = tdir / "empty.json"
            empty_p.write_text("   \n\t  ", encoding="utf-8")
            empty = load_json_strict(empty_p)
            self.assertEqual(empty.status, "EMPTY")

            # 3. INVALID with exact line & column
            bad_p = tdir / "broken.json"
            bad_p.write_text('{\n  "a": 1,\n  "b": [2, ]\n}\n', encoding="utf-8")
            bad = load_json_strict(bad_p)
            self.assertEqual(bad.status, "INVALID")
            self.assertEqual(bad.lineno, 3)
            self.assertIsNotNone(bad.colno)
            self.assertIn("broken.json:3:", bad.format_error())

            # 4. READY
            ok_p = tdir / "ok.json"
            ok_p.write_text('{"ok": true}', encoding="utf-8")
            ok = load_json_strict(ok_p)
            self.assertEqual(ok.status, "READY")
            self.assertEqual(ok.data, {"ok": True})

            # Verify check_artifacts surfaces line/column for broken JSON (never swallows JSONDecodeError)
            report = run_qa(relations_file=str(bad_p))
            self.assertFalse(report["ok"])
            self.assertIn("REL-JSON-INVALID", _codes(report, "error"))
            self.assertTrue(any("broken.json:3:" in i["message"] for i in report["issues"]))

    def test_repo_samples_validate_against_formal_schemas(self) -> None:
        edraw_ex = QA_DIR.parent / "edraw" / "examples"
        ppt_ex = QA_DIR.parent / "ppt" / "examples"
        pairs = [
            (VALID_DIR / "dfd_l0.json", "dfd"),
            (VALID_DIR / "dfd_l1.json", "dfd"),
            (VALID_DIR / "dfd_l2_p1.json", "dfd"),
            (VALID_DIR / "er_global.json", "er"),
            (VALID_DIR / "dd.json", "dd"),
            (VALID_DIR / "relations.json", "relations"),
            (edraw_ex / "sample_tfd.json", "tfd"),
            (edraw_ex / "sample_er_local.json", "er"),
            (ppt_ex / "sample_defense_deck.json", "deck"),
        ]
        for path, schema in pairs:
            if not path.is_file():
                continue
            with self.subTest(file=path.name, schema=schema):
                res = load_json_strict(path)
                self.assertEqual(res.status, "READY", res.format_error())
                diags = validate_against_schema(res.data, schema)
                self.assertEqual(diags, [], f"{path.name} failed {schema}: {[d.to_dict() for d in diags]}")

    def test_schema_validation_rules_and_unknown_fields(self) -> None:
        bad_rel = {
            "relations": [
                {
                    "name": "Bad",
                    "attributes": [],  # violates minItems
                    "primary_key": ["ID"],
                }
            ],
            "extra_top_key": 123,
        }
        diags = validate_against_schema(bad_rel, "relations")
        codes = {d.code for d in diags}
        self.assertIn("SCHEMA-MINITEMS", codes)
        self.assertIn("SCHEMA-UNKNOWN-FIELD", codes)

        bad_manifest = {
            "encoding_mode": "latin1",  # violates enum
            "src_hashes": {"a.sql": "not-a-sha256"},  # violates pattern
            "dist_files": [],
        }
        mdiags = validate_against_schema(bad_manifest, "build-manifest")
        mcodes = {d.code for d in mdiags}
        self.assertIn("SCHEMA-ENUM", mcodes)
        self.assertIn("SCHEMA-PATTERN", mcodes)

        bad_facts = {
            "project_title": 42,  # wrong type
            "business_scope": "测试范围",
            # missing confirmed_requirements
        }
        fdiags = validate_against_schema(bad_facts, "project-facts")
        fcodes = {d.code for d in fdiags}
        self.assertIn("SCHEMA-REQUIRED", fcodes)
        self.assertIn("SCHEMA-TYPE", fcodes)

        # CLI --validate-schemas passes cleanly on valid_project
        proc = subprocess.run(
            [
                sys.executable,
                str(CLI),
                "--validate-schemas",
                "--strict",
                "--dfd-dir", str(VALID_DIR),
                "--dd", str(VALID_DIR / "dd.json"),
                "--er", str(VALID_DIR / "er_global.json"),
                "--relations", str(VALID_DIR / "relations.json"),
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stderr + proc.stdout)


class TestCycleKeySearchT12(unittest.TestCase):
    def _build_cycle_relation(self, n_cycle: int) -> dict:
        attrs = ["K"] + [f"A{i}" for i in range(n_cycle)]
        fds = [
            {"lhs": [f"A{i}"], "rhs": [f"A{(i + 1) % n_cycle}"]}
            for i in range(n_cycle)
        ]
        return {
            "relations": [
                {
                    "name": f"Cycle{n_cycle}",
                    "attributes": attrs,
                    "primary_key": ["K", "A0"],
                    "foreign_keys": [],
                    "functional_dependencies": fds,
                }
            ]
        }

    def test_t12_14_and_15_cycle_attrs_never_false_1nf(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            # 14 cycle attrs: exhaustive within default max_lr=14 -> exact 3NF with 14 CKs
            p14 = Path(tmp) / "cycle14.json"
            p14.write_text(json.dumps(self._build_cycle_relation(14)), encoding="utf-8")
            r14 = run_qa(relations_file=str(p14))
            rel14 = r14["relations"][0]
            self.assertEqual(rel14["normal_form"], "3NF", msg=r14["issues"])
            self.assertTrue(rel14["candidate_keys_exhaustive"])
            self.assertEqual(len(rel14["candidate_keys"]), 14)
            self.assertNotIn("REL-2NF-VIOLATION", _codes(r14))
            self.assertNotIn("REL-3NF-VIOLATION", _codes(r14))
            self.assertTrue(r14["ok"], msg=r14["issues"])

            # 15 cycle attrs: exceeds max_lr=14 -> MUST be UNKNOWN + WARNING REL-CK-SEARCH-INCONCLUSIVE
            # and MUST NOT report 1NF or REL-2NF-VIOLATION or REL-3NF-VIOLATION!
            p15 = Path(tmp) / "cycle15.json"
            p15.write_text(json.dumps(self._build_cycle_relation(15)), encoding="utf-8")
            r15 = run_qa(relations_file=str(p15))
            rel15 = r15["relations"][0]
            self.assertEqual(rel15["normal_form"], "UNKNOWN", msg=r15["issues"])
            self.assertFalse(rel15["candidate_keys_exhaustive"])
            self.assertIn("REL-CK-SEARCH-INCONCLUSIVE", _codes(r15, "warning"))
            self.assertNotIn("REL-2NF-VIOLATION", _codes(r15))
            self.assertNotIn("REL-3NF-VIOLATION", _codes(r15))
            self.assertTrue(r15["ok"], msg=r15["issues"])

    def test_2nf_subset_budget_returns_unknown(self) -> None:
        spec = {
            "relations": [
                {
                    "name": "WidePK",
                    "attributes": ["A", "B", "C", "D", "X"],
                    "primary_key": ["A", "B", "C", "D"],
                    "foreign_keys": [],
                    "functional_dependencies": [
                        {"lhs": ["A", "B", "C", "D"], "rhs": ["X"]},
                        {"lhs": ["A"], "rhs": ["X"]},
                    ],
                }
            ]
        }
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "wide_pk.json"
            p.write_text(json.dumps(spec), encoding="utf-8")
            summary = check_er_and_relations(None, p, max_2nf_checks=2)
            self.assertEqual(summary.relation_reports[0].normal_form, "UNKNOWN")
            codes = {i.code for i in summary.issues}
            self.assertIn("REL-CK-SEARCH-INCONCLUSIVE", codes)
            self.assertNotIn("REL-2NF-VIOLATION", codes)


class TestDfdEmptyAndProfileT09T10T11(unittest.TestCase):
    def test_t09_empty_dfd_page_rejected(self) -> None:
        empty_page = {
            "page_name": "空图",
            "externals": [],
            "processes": [],
            "stores": [],
            "flows": [],
        }
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "empty_dfd.json"
            p.write_text(json.dumps(empty_page, ensure_ascii=False), encoding="utf-8")
            report = run_qa(dfd_files=[str(p)])
            self.assertFalse(report["ok"])
            self.assertIn("DFD-EMPTY-PAGE", _codes(report, "error"))

            bundle_empty = Path(tmp) / "empty_bundle.json"
            bundle_empty.write_text(json.dumps({"pages": []}), encoding="utf-8")
            rb = run_qa(dfd_files=[str(bundle_empty)])
            self.assertFalse(rb["ok"])
            self.assertIn("DFD-EMPTY-PAGE", _codes(rb, "error"))

    def test_t10_l0_only_passes_draft_but_fails_release(self) -> None:
        l0 = str(VALID_DIR / "dfd_l0.json")
        draft_report = run_qa(dfd_files=[l0], profile="draft")
        self.assertTrue(draft_report["ok"], msg=draft_report["issues"])
        self.assertEqual(draft_report["dfd"]["levels_present"], [0])

        rel_report = run_qa(dfd_files=[l0], profile="release")
        self.assertFalse(rel_report["ok"])
        self.assertIn("DFD-INCOMPLETE-LEVELS", _codes(rel_report, "error"))

        # CLI --profile release exits 1 on L0-only
        proc = subprocess.run(
            [sys.executable, str(CLI), "--dfd", l0, "--profile", "release"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        self.assertEqual(proc.returncode, 1, msg=proc.stdout + proc.stderr)
        self.assertIn("DFD-INCOMPLETE-LEVELS", proc.stdout)

        # L0 + L1 without L2 also fails release
        l1 = str(VALID_DIR / "dfd_l1.json")
        l01_report = run_qa(dfd_files=[l0, l1], profile="release")
        self.assertFalse(l01_report["ok"])
        self.assertIn("DFD-INCOMPLETE-LEVELS", _codes(l01_report, "error"))

    def test_t11_single_file_dfd_bundle_release_validation(self) -> None:
        pages = [json.loads(p.read_text(encoding="utf-8")) for p in sorted(VALID_DIR.glob("dfd_*.json"))]
        with tempfile.TemporaryDirectory() as tmp:
            full_bundle = Path(tmp) / "dfd_bundle.json"
            full_bundle.write_text(json.dumps({"title": "三层DFD", "pages": pages}, ensure_ascii=False), encoding="utf-8")
            proc = subprocess.run(
                [sys.executable, str(CLI), "--dfd", str(full_bundle), "--profile", "release", "--strict"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
            )
            self.assertEqual(proc.returncode, 0, msg=proc.stdout + proc.stderr)
            self.assertIn("levels=[L0,L1,L2]", proc.stdout)

            l0_only_bundle = Path(tmp) / "dfd_l0_bundle.json"
            l0_only_bundle.write_text(json.dumps({"pages": [pages[0]]}, ensure_ascii=False), encoding="utf-8")
            r_bad = run_qa(dfd_files=[str(l0_only_bundle)], profile="release")
            self.assertFalse(r_bad["ok"])
            self.assertIn("DFD-INCOMPLETE-LEVELS", _codes(r_bad, "error"))


class TestCrossArtifactConsistencyT15(unittest.TestCase):
    def _write_matching_sql(self, sql_dir: Path) -> None:
        sql_dir.mkdir(parents=True, exist_ok=True)
        (sql_dir / "01_schema.sql").write_text(
            """
            -- Matching Toy schema
            CREATE TABLE Supplier (
                SupNo    VARCHAR2(12) NOT NULL,
                SupName  VARCHAR2(80) NOT NULL,
                SupPhone VARCHAR2(20) NOT NULL,
                CONSTRAINT pk_sup PRIMARY KEY (SupNo)
            );
            CREATE TABLE Toy (
                ToyNo     VARCHAR2(12) NOT NULL,
                ToyName   VARCHAR2(80) NOT NULL,
                StockQty  NUMBER(10,0) NOT NULL,
                SalePrice NUMBER(10,2) NOT NULL,
                CONSTRAINT pk_toy PRIMARY KEY (ToyNo)
            );
            CREATE TABLE Customer (
                CustNo   VARCHAR2(12) NOT NULL,
                CustName VARCHAR2(60) NOT NULL,
                Phone    VARCHAR2(20) NOT NULL,
                CONSTRAINT pk_cust PRIMARY KEY (CustNo)
            );
            CREATE TABLE Purchase (
                PurNo   VARCHAR2(16) NOT NULL,
                PurDate DATE         NOT NULL,
                SupNo   VARCHAR2(12) NOT NULL,
                CONSTRAINT pk_pur PRIMARY KEY (PurNo)
            );
            CREATE TABLE PurchaseItem (
                PurNo     VARCHAR2(16) NOT NULL,
                ToyNo     VARCHAR2(12) NOT NULL,
                Qty       NUMBER(10,0) NOT NULL,
                UnitPrice NUMBER(10,2) NOT NULL,
                CONSTRAINT pk_pi PRIMARY KEY (PurNo, ToyNo)
            );
            CREATE TABLE Damage (
                DmgNo   VARCHAR2(16) NOT NULL,
                ToyNo   VARCHAR2(12) NOT NULL,
                DmgQty  NUMBER(10,0) NOT NULL,
                Reason  VARCHAR2(120) NOT NULL,
                DmgDate DATE          NOT NULL,
                CONSTRAINT pk_dmg PRIMARY KEY (DmgNo)
            );
            CREATE TABLE Sale (
                SaleNo   VARCHAR2(16) NOT NULL,
                SaleDate DATE         NOT NULL,
                CustNo   VARCHAR2(12) NOT NULL,
                CONSTRAINT pk_sale PRIMARY KEY (SaleNo)
            );
            CREATE TABLE SaleItem (
                SaleNo    VARCHAR2(16) NOT NULL,
                ToyNo     VARCHAR2(12) NOT NULL,
                Qty       NUMBER(10,0) NOT NULL,
                UnitPrice NUMBER(10,2) NOT NULL,
                CONSTRAINT pk_si PRIMARY KEY (SaleNo, ToyNo)
            );
            """,
            encoding="utf-8",
        )
        (sql_dir / "03_objects.sql").write_text(
            """
            CREATE OR REPLACE VIEW v_toy_sales AS SELECT ToyNo FROM Toy;
            CREATE OR REPLACE TRIGGER trg_si_ai AFTER INSERT ON SaleItem FOR EACH ROW BEGIN NULL; END;
            /
            CREATE OR REPLACE PROCEDURE sp_restock IS BEGIN NULL; END;
            /
            """,
            encoding="utf-8",
        )

    def test_t15_topic_mismatch_caught_on_unrelated_deck(self) -> None:
        unrelated_deck = QA_DIR.parent / "ppt" / "examples" / "sample_defense_deck.json"
        if not unrelated_deck.is_file():
            self.skipTest("sample_defense_deck.json missing")
        report = run_qa(
            dfd_dirs=[str(VALID_DIR)],
            er_file=str(VALID_DIR / "er_global.json"),
            relations_file=str(VALID_DIR / "relations.json"),
            deck_file=str(unrelated_deck),
        )
        self.assertFalse(report["ok"])
        self.assertIn("CROSS-TOPIC-MISMATCH", _codes(report, "error"))
        self.assertEqual(report["cross"]["checks"]["topic_consistency"]["status"], "FAIL")

    def test_cross_checker_all_pass_when_aligned(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            sql_dir = tdir / "sql"
            self._write_matching_sql(sql_dir)
            practicum_p = tdir / "practicum.json"
            practicum_p.write_text(
                json.dumps(
                    {
                        "schema_version": 1,
                        "title": "玩具进销存管理系统",
                        "paths": {
                            "tfd_dir": "specs/tfd",
                            "dfd_dir": "specs/dfd",
                            "er_dir": "specs/er",
                            "dd_file": "specs/dd.json",
                            "relations_file": "specs/relations.json",
                        },
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            facts_p = tdir / "project_facts.json"
            facts_p.write_text(
                json.dumps(
                    {
                        "project_title": "玩具进销存管理系统",
                        "business_scope": "玩具采购、盘存报损与销售管理",
                        "confirmed_requirements": ["库存非负校验"],
                        "counts": {"tables": 8, "views": 1, "triggers": 1, "procedures": 1},
                        "objects": {
                            "tables": ["Supplier", "Toy"],
                            "views": ["v_toy_sales"],
                            "triggers": ["trg_si_ai"],
                            "procedures": ["sp_restock"],
                        },
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            deck_p = tdir / "deck.json"
            deck_p.write_text(
                json.dumps(
                    {
                        "title": "玩具进销存管理系统",
                        "slides": [
                            {
                                "type": "cover",
                                "title": "玩具进销存管理系统",
                            },
                            {
                                "type": "bullets",
                                "title": "逻辑设计",
                                "bullets": ["共设计 8 张核心表，1 个视图，1 个触发器。"],
                            },
                        ],
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            dd_aligned = json.loads((VALID_DIR / "dd.json").read_text(encoding="utf-8"))
            existing_di_names = {item["name"].upper() for item in dd_aligned["data_items"]}
            next_id = len(dd_aligned["data_items"]) + 1
            for extra_col in (
                "SupPhone", "StockQty", "SalePrice", "CustName", "Phone",
                "PurNo", "PurDate", "DmgNo", "DmgQty", "DmgDate", "SaleNo", "SaleDate",
            ):
                if extra_col.upper() not in existing_di_names:
                    dd_aligned["data_items"].append({
                        "id": f"DI-{next_id}",
                        "name": extra_col,
                        "meaning": f"测试字段{extra_col}",
                        "relation": f"与业务表字段 {extra_col} 对应",
                        "type": "VARCHAR2",
                        "length": 20,
                        "range": "非空，长度1-20字符",
                    })
                    dd_aligned["data_structures"][0]["composition"].append(f"DI-{next_id}")
                    next_id += 1
            dd_p = tdir / "dd.json"
            dd_p.write_text(json.dumps(dd_aligned, ensure_ascii=False), encoding="utf-8")

            report = run_qa(
                dfd_dirs=[str(VALID_DIR)],
                dd_file=str(dd_p),
                er_file=str(VALID_DIR / "er_global.json"),
                relations_file=str(VALID_DIR / "relations.json"),
                sql_dir=str(sql_dir),
                deck_file=str(deck_p),
                practicum_file=str(practicum_p),
                facts_file=str(facts_p),
                profile="release",
                validate_schemas=True,
            )
            self.assertTrue(report["ok"], msg=report["issues"])
            self.assertEqual(report["counts"]["errors"], 0, msg=report["issues"])
            self.assertEqual(report["counts"]["warnings"], 0, msg=report["issues"])
            self.assertEqual(report["cross"]["status"], "PASS")
            for chk in report["cross"]["checks"].values():
                self.assertEqual(chk["status"], "PASS")

    def test_cross_checker_catches_missing_table_col_nullability_and_counts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            sql_dir = tdir / "sql"
            sql_dir.mkdir()
            (sql_dir / "01_schema.sql").write_text(
                """
                CREATE TABLE Supplier (
                    SupNo   VARCHAR2(12) NOT NULL,
                    SupName VARCHAR2(80) NULL,
                    CONSTRAINT pk_sup PRIMARY KEY (SupNo)
                );
                CREATE TABLE Toy (
                    ToyNo    NUMBER(10) NOT NULL,
                    ToyName  VARCHAR2(80) NOT NULL,
                    CONSTRAINT pk_toy PRIMARY KEY (ToyNo)
                );
                """,
                encoding="utf-8",
            )
            rel_p = tdir / "relations.json"
            rel_p.write_text(
                json.dumps(
                    {
                        "relations": [
                            {
                                "name": "Supplier",
                                "attributes": ["SupNo", "SupName", "SupPhone"],
                                "primary_key": ["SupNo"],
                                "columns": [
                                    {"name": "SupNo", "type": "VARCHAR2(12)", "not_null": True},
                                    {"name": "SupName", "type": "VARCHAR2(80)", "not_null": True},
                                ],
                                "functional_dependencies": [
                                    {"lhs": ["SupNo"], "rhs": ["SupName", "SupPhone"]}
                                ],
                            },
                            {
                                "name": "Toy",
                                "attributes": ["ToyNo", "ToyName"],
                                "primary_key": ["ToyNo"],
                                "columns": [
                                    {"name": "ToyNo", "type": "VARCHAR2(12)", "not_null": True},
                                ],
                                "functional_dependencies": [
                                    {"lhs": ["ToyNo"], "rhs": ["ToyName"]}
                                ],
                            },
                            {
                                "name": "GhostTbl",
                                "attributes": ["ID"],
                                "primary_key": ["ID"],
                            },
                        ]
                    }
                ),
                encoding="utf-8",
            )
            facts_p = tdir / "facts.json"
            facts_p.write_text(
                json.dumps(
                    {
                        "project_title": "玩具进销存管理系统",
                        "business_scope": "玩具库存管理",
                        "confirmed_requirements": ["R1"],
                        "counts": {"tables": 5, "triggers": 2},
                        "objects": {"triggers": ["trg_missing"]},
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            report = run_qa(
                relations_file=str(rel_p),
                sql_dir=str(sql_dir),
                facts_file=str(facts_p),
            )
            errs = _codes(report, "error")
            self.assertIn("CROSS-SQL-TABLE-MISSING", errs)
            self.assertIn("CROSS-SQL-COL-MISSING", errs)
            self.assertIn("CROSS-SQL-NULLABILITY-MISMATCH", errs)
            self.assertIn("CROSS-SQL-TYPE-MISMATCH", errs)
            self.assertIn("CROSS-COUNT-MISMATCH", errs)
            self.assertIn("CROSS-OBJECT-MISSING", errs)
            self.assertEqual(report["cross"]["status"], "FAIL")

    def test_cross_checker_explicit_statuses_unknown_incomplete_skipped(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            facts_p = tdir / "facts.json"
            facts_p.write_text(
                json.dumps(
                    {
                        "project_title": "玩具进销存管理系统",
                        "business_scope": "测试",
                        "confirmed_requirements": [],
                        "counts": {"tables": 8},
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            r_unknown = run_qa(facts_file=str(facts_p))
            self.assertEqual(r_unknown["cross"]["checks"]["claimed_counts_and_objects"]["status"], "UNKNOWN")
            self.assertEqual(r_unknown["cross"]["checks"]["topic_consistency"]["status"], "SKIPPED")
            self.assertEqual(r_unknown["status"], "UNKNOWN")

            empty_sql = tdir / "empty_sql"
            empty_sql.mkdir()
            r_inc = run_qa(sql_dir=str(empty_sql), relations_file=str(VALID_DIR / "relations.json"))
            self.assertEqual(r_inc["cross"]["checks"]["entity_relation_sql_coverage"]["status"], "INCOMPLETE")
            self.assertEqual(r_inc["status"], "INCOMPLETE")

    def test_dd_sql_missing_col_caught(self) -> None:
        """Reproduce #198 P0-1: physical SQL columns omitted from dd.json data_items."""
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            sql_dir = tdir / "sql"
            sql_dir.mkdir()
            (sql_dir / "01_schema.sql").write_text(
                """
                CREATE TABLE CARD_TYPE (
                    TypeCode    VARCHAR2(10) NOT NULL,
                    Description VARCHAR2(100),
                    CONSTRAINT pk_ct PRIMARY KEY (TypeCode)
                );
                CREATE TABLE EQUIPMENT (
                    EquipNo      VARCHAR2(12) NOT NULL,
                    PurchaseDate DATE,
                    CONSTRAINT pk_eq PRIMARY KEY (EquipNo)
                );
                CREATE TABLE REPAIR_ORDER (
                    OrderNo      VARCHAR2(16) NOT NULL,
                    ReportTime   DATE NOT NULL,
                    RepairerName VARCHAR2(40),
                    RepairTime   DATE,
                    CONSTRAINT pk_ro PRIMARY KEY (OrderNo)
                );
                """,
                encoding="utf-8",
            )
            dd = json.loads((VALID_DIR / "dd.json").read_text(encoding="utf-8"))
            dd["data_items"] = [
                {"id": "DI-1", "name": "TypeCode", "meaning": "卡种编码", "relation": "—", "type": "VARCHAR2", "length": 10, "range": "非空唯一"},
                {"id": "DI-2", "name": "EquipNo", "meaning": "设备编号", "relation": "—", "type": "VARCHAR2", "length": 12, "range": "非空唯一"},
                {"id": "DI-3", "name": "OrderNo", "meaning": "工单号", "relation": "—", "type": "VARCHAR2", "length": 16, "range": "非空唯一"},
            ]
            dd_p = tdir / "dd.json"
            dd_p.write_text(json.dumps(dd, ensure_ascii=False), encoding="utf-8")

            report = run_qa(dd_file=str(dd_p), sql_dir=str(sql_dir))
            self.assertFalse(report["ok"])
            dd_chk = report["cross"]["checks"]["dd_sql_column_coverage"]
            self.assertEqual(dd_chk["status"], "FAIL")
            self.assertEqual(dd_chk["missing_count"], 5)
            missing_ctx = {i["context"] for i in report["issues"] if i["code"] == "CROSS-DD-SQL-MISSING-COL"}
            self.assertEqual(
                missing_ctx,
                {
                    "CARD_TYPE.Description",
                    "EQUIPMENT.PurchaseDate",
                    "REPAIR_ORDER.ReportTime",
                    "REPAIR_ORDER.RepairerName",
                    "REPAIR_ORDER.RepairTime",
                },
            )

    def test_relations_check_vs_constraints_and_sql_mismatch(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tdir = Path(td)
            rel_path = tdir / "relations.json"
            rel_path.write_text(
                json.dumps(
                    {
                        "relations": [
                            {
                                "name": "TRANS_LOG",
                                "attributes": ["LogNo", "TransType", "TransAmount"],
                                "primary_key": ["LogNo"],
                                "functional_dependencies": [{"lhs": ["LogNo"], "rhs": ["TransType", "TransAmount"]}],
                                "columns": [
                                    {"name": "LogNo", "constraints": "NOT NULL, PK"},
                                    {
                                        "name": "TransType",
                                        "check": "TransType IN ('办卡','退款')",
                                        "constraints": "NOT NULL, CHECK IN ('办卡','退费入卡','退卡退现')",
                                    },
                                    {
                                        "name": "TransAmount",
                                        "check": "(TransType IN ('办卡') AND TransAmount > 0) OR (TransType IN ('退款') AND TransAmount < 0)",
                                        "constraints": "NOT NULL, CHECK (办卡>0；退卡退现<0)",
                                    },
                                ],
                            },
                            {
                                "name": "VISITOR_TRIAL",
                                "attributes": ["TrialNo", "PayMethod"],
                                "primary_key": ["TrialNo"],
                                "functional_dependencies": [{"lhs": ["TrialNo"], "rhs": ["PayMethod"]}],
                                "columns": [
                                    {"name": "TrialNo", "constraints": "NOT NULL, PK"},
                                    {
                                        "name": "PayMethod",
                                        "check": "PayMethod IN ('储值','微信','现金')",
                                    },
                                ],
                            },
                        ]
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            sql_schema = tdir / "01_schema.sql"
            sql_schema.write_text(
                """
                CREATE TABLE VISITOR_TRIAL (
                    TrialNo   VARCHAR2(16) NOT NULL,
                    PayMethod VARCHAR2(10) NOT NULL,
                    CONSTRAINT pk_vt PRIMARY KEY (TrialNo),
                    CONSTRAINT ck_vt_pm CHECK (PayMethod IN ('微信','现金'))
                );
                """,
                encoding="utf-8",
            )
            summary = check_er_and_relations(None, rel_path, sql_schema_path=sql_schema)
            codes_ctx = {(i.code, i.context) for i in summary.issues}
            self.assertIn(("REL-CHECK-CONTRADICTION", "TRANS_LOG.TransType"), codes_ctx)
            self.assertIn(("REL-CHECK-CONTRADICTION", "TRANS_LOG.TransAmount"), codes_ctx)
            self.assertIn(("REL-SQL-CHECK-MISMATCH", "VISITOR_TRIAL.PayMethod"), codes_ctx)


if __name__ == "__main__":
    unittest.main(verbosity=2)
