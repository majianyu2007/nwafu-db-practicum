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
from schema_checker import attribute_closure, find_candidate_keys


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


if __name__ == "__main__":
    unittest.main(verbosity=2)
