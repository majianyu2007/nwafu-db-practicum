#!/usr/bin/env python3
"""End-to-end integration tests for scripts/practicum.py.

Runs a full init --with-sample -> build --encoding both -> check --strict cycle
inside tempfile.TemporaryDirectory(), verifying every orchestrated sub-tool:
  1. Edraw TFD + DFD + ER (.edx + .svg)
  2. SSOT table renderer (.typ + .md)
  3. Oracle 19c SQL packager (UTF-8 + GBK mirror + Windows runners)
  4. Editable PPTX builder (defense.pptx + speaker notes)
  5. Unified QA / Oracle / PPT audit dashboard (PASS)
"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SKILL_ROOT = Path(__file__).resolve().parent.parent
PRACTICUM = SKILL_ROOT / "scripts" / "practicum.py"


def _run(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(PRACTICUM), *args],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )


class TestPracticumWorkspace(unittest.TestCase):
    def test_refuses_init_inside_skill_repo(self) -> None:
        inside_target = SKILL_ROOT / "_should_not_exist_workspace"
        res = _run("init", "--title", "Forbidden", "--out", str(inside_target))
        self.assertNotEqual(res.returncode, 0)
        self.assertFalse(inside_target.exists())

    def test_clean_scaffold_build_and_check_gracefully_skip(self) -> None:
        with tempfile.TemporaryDirectory(prefix="practicum_empty_") as tmp:
            ws = Path(tmp) / "empty_ws"
            init_res = _run("init", "--title", "空课题", "--out", str(ws), "--json")
            self.assertEqual(init_res.returncode, 0, init_res.stderr or init_res.stdout)
            self.assertTrue((ws / "practicum.json").is_file())
            self.assertTrue((ws / "specs" / "dd.json").is_file())
            self.assertTrue((ws / "specs" / "relations.json").is_file())

            # Non-empty check without --force must refuse
            dup_res = _run("init", "--title", "空课题", "--out", str(ws))
            self.assertNotEqual(dup_res.returncode, 0)

            build_res = _run("build", "--dir", str(ws), "--json")
            self.assertEqual(build_res.returncode, 0, build_res.stderr or build_res.stdout)
            build_data = json.loads(build_res.stdout)
            self.assertTrue(build_data["ok"])
            self.assertTrue(all(s["status"] == "SKIPPED" for s in build_data["stages"]))

            check_res = _run("check", "--dir", str(ws), "--strict", "--json")
            self.assertEqual(check_res.returncode, 0, check_res.stderr or check_res.stdout)
            check_data = json.loads(check_res.stdout)
            self.assertTrue(check_data["ok"])
            self.assertTrue(all(s["status"] == "SKIPPED" for s in check_data["stages"]))

    def test_e2e_sample_init_build_both_and_check_strict(self) -> None:
        with tempfile.TemporaryDirectory(prefix="practicum_e2e_") as tmp:
            ws = Path(tmp) / "sample_ws"

            # 1. Init with sample specs
            init_res = _run(
                "init",
                "--title",
                "玩具进销存与实验室设备示例",
                "--out",
                str(ws),
                "--with-sample",
                "--json",
            )
            self.assertEqual(init_res.returncode, 0, init_res.stderr or init_res.stdout)
            manifest = json.loads((ws / "practicum.json").read_text(encoding="utf-8"))
            self.assertTrue(manifest["sample_seeded"])

            # Verify sample inputs exist for all 4 modules
            self.assertTrue(list((ws / "specs" / "tfd").glob("*.json")), "Missing sample TFD spec")
            self.assertTrue(list((ws / "specs" / "dfd").glob("*.json")), "Missing sample DFD specs")
            self.assertTrue(list((ws / "specs" / "er").glob("*.json")), "Missing sample ER spec")
            self.assertTrue(list((ws / "sql" / "src").glob("*.sql")), "Missing sample SQL sources")
            self.assertTrue((ws / "ppt" / "deck.json").is_file(), "Missing sample PPT deck.json")

            # 2. Build all stages with --encoding both
            build_res = _run("build", "--dir", str(ws), "--encoding", "both", "--json")
            self.assertEqual(build_res.returncode, 0, build_res.stderr or build_res.stdout)
            build_data = json.loads(build_res.stdout)
            self.assertTrue(build_data["ok"], json.dumps(build_data, ensure_ascii=False, indent=2))
            status_map = {s["stage"]: s["status"] for s in build_data["stages"]}
            for stage in ("diagrams", "tables", "sql", "ppt"):
                self.assertEqual(status_map.get(stage), "PASS", f"Stage {stage} not PASS: {build_data}")

            # Verify TFD, DFD, ER .edx & .svg outputs
            for mode in ("tfd", "dfd", "er"):
                mode_dir = ws / "diagrams" / mode
                self.assertTrue(list(mode_dir.glob("*.edx")), f"No .edx generated for {mode}")
                self.assertTrue(list(mode_dir.glob("*.svg")), f"No .svg generated for {mode}")

            # Verify Typst & Markdown table outputs
            tables_dir = ws / "report" / "tables"
            self.assertTrue(list(tables_dir.glob("*.typ")), "No .typ table fragments generated")
            self.assertTrue(list(tables_dir.glob("*.md")), "No .md tables generated")

            # Verify Oracle UTF-8 + GBK mirror bundle
            sql_dist = ws / "sql" / "dist"
            for name in ("01_schema.sql", "02_data.sql", "03_objects.sql", "04_verify.sql", "run_all.sql"):
                self.assertTrue((sql_dist / name).is_file(), f"Missing UTF-8 {name}")
            gbk_dir = sql_dist / "gbk"
            self.assertTrue(gbk_dir.is_dir(), "Missing sql/dist/gbk/ mirror directory")
            self.assertTrue((gbk_dir / "01_schema.sql").is_file(), "Missing GBK 01_schema.sql")

            # Verify built PPTX
            self.assertTrue((ws / "ppt" / "defense.pptx").is_file(), "Missing ppt/defense.pptx")

            # 3. Unified check --strict (both JSON and human dashboard)
            check_json = _run("check", "--dir", str(ws), "--strict", "--json")
            self.assertEqual(check_json.returncode, 0, check_json.stderr or check_json.stdout)
            check_data = json.loads(check_json.stdout)
            self.assertTrue(check_data["ok"], json.dumps(check_data, ensure_ascii=False, indent=2))
            chk_map = {s["stage"]: s["status"] for s in check_data["stages"]}
            for stage in ("qa", "oracle", "ppt"):
                self.assertEqual(chk_map.get(stage), "PASS", f"Check {stage} not PASS: {check_data}")

            check_human = _run("check", "--dir", str(ws), "--strict")
            self.assertEqual(check_human.returncode, 0, check_human.stderr or check_human.stdout)
            self.assertIn("Practicum Check:", check_human.stdout)
            self.assertIn("Overall: PASS", check_human.stdout)

    def test_only_flag_filters_build_stage(self) -> None:
        with tempfile.TemporaryDirectory(prefix="practicum_only_") as tmp:
            ws = Path(tmp) / "only_ws"
            init_res = _run("init", "--title", "单阶段测试", "--out", str(ws), "--with-sample")
            self.assertEqual(init_res.returncode, 0, init_res.stderr or init_res.stdout)

            build_res = _run("build", "--dir", str(ws), "--only", "sql", "--encoding", "utf8", "--json")
            self.assertEqual(build_res.returncode, 0, build_res.stderr or build_res.stdout)
            data = json.loads(build_res.stdout)
            self.assertEqual([s["stage"] for s in data["stages"]], ["sql"])
            self.assertEqual(data["stages"][0]["status"], "PASS")
            self.assertFalse((ws / "diagrams" / "dfd").exists())


if __name__ == "__main__":
    unittest.main()
