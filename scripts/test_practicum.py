#!/usr/bin/env python3
"""End-to-end integration tests for scripts/practicum.py.

Runs init -> build --encoding both -> check --profile release --strict inside
tempfile.TemporaryDirectory(), verifying every orchestrated sub-tool:
  1. Edraw TFD + DFD (multi-tab .edx + per-page .svg) + ER (.edx + .svg)
  2. SSOT table renderer (.typ + .md + 5-sheet .xlsx, accurate emitted tracking)
  3. Oracle 19c SQL packager (UTF8/ + GBK/ + sql_manifest.json + Windows runners)
  4. Editable PPTX builder (defense.pptx + speaker notes)
  5. Optional Typst report compilation (--root <workspace_dir>)
  6. Transactional 交付成品/ with .practicum-managed marker & build_manifest.json
  7. Unified QA / Oracle / PPT / Freshness / Release dashboard (PASS)
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

SKILL_ROOT = Path(__file__).resolve().parent.parent
PRACTICUM = SKILL_ROOT / "scripts" / "practicum.py"


def _has_libreoffice() -> bool:
    sys.path.insert(0, str(SKILL_ROOT / "scripts" / "ppt"))
    try:
        from render_pptx_preview import find_soffice  # type: ignore

        return find_soffice() is not None
    finally:
        if sys.path and sys.path[0] == str(SKILL_ROOT / "scripts" / "ppt"):
            sys.path.pop(0)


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

    def test_init_prints_runnable_script_path(self) -> None:
        with tempfile.TemporaryDirectory(prefix="practicum_hint_") as tmp:
            ws = Path(tmp) / "hint_ws"
            res = _run("init", "--title", "路径提示测试", "--out", str(ws))
            self.assertEqual(res.returncode, 0, res.stderr or res.stdout)
            self.assertNotIn("python3 practicum.py", res.stdout)
            self.assertIn("practicum.py build", res.stdout)

    def test_clean_scaffold_draft_skips_and_release_fails(self) -> None:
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
            self.assertFalse((ws / "report" / "report.typ").exists())
            self.assertFalse((ws / "ppt" / "slides.typ").exists())
            self.assertFalse((ws / "交付成品").exists())
            for s in build_data["stages"]:
                self.assertEqual(s["status"], "SKIPPED", f"Expected {s['stage']} SKIPPED: {s}")

            # draft mode gracefully skips
            check_draft = _run("check", "--dir", str(ws), "--profile", "draft", "--strict", "--json")
            self.assertEqual(check_draft.returncode, 0, check_draft.stderr or check_draft.stdout)
            draft_data = json.loads(check_draft.stdout)
            self.assertTrue(draft_data["ok"])

            # release mode must reject empty workspace
            check_rel = _run("check", "--dir", str(ws), "--profile", "release", "--json")
            self.assertNotEqual(check_rel.returncode, 0)
            rel_data = json.loads(check_rel.stdout)
            self.assertFalse(rel_data["ok"])
            self.assertIn(rel_data["status"], ("INCOMPLETE", "FAIL"))

    def test_e2e_sample_init_build_both_and_check_release_strict(self) -> None:
        with tempfile.TemporaryDirectory(prefix="practicum_e2e_") as tmp:
            ws = Path(tmp) / "sample_ws"

            # 1. Init with unified 玩具进销存管理系统 golden sample
            init_res = _run(
                "init",
                "--title",
                "玩具进销存管理系统",
                "--out",
                str(ws),
                "--with-sample",
                "--json",
            )
            self.assertEqual(init_res.returncode, 0, init_res.stderr or init_res.stdout)
            manifest = json.loads((ws / "practicum.json").read_text(encoding="utf-8"))
            self.assertTrue(manifest["sample_seeded"])

            # Verify unified golden sample inputs exist for all modules
            self.assertTrue(list((ws / "specs" / "tfd").glob("*.json")))
            self.assertTrue(list((ws / "specs" / "dfd").glob("*.json")))
            self.assertTrue((ws / "specs" / "er" / "er_global.json").is_file())
            self.assertTrue((ws / "specs" / "project_facts.json").is_file())
            self.assertTrue(list((ws / "sql" / "src").glob("*.sql")))
            self.assertTrue((ws / "ppt" / "deck.json").is_file())
            self.assertTrue((ws / "report" / "report.typ").is_file())

            # 2. Build all stages with --encoding both
            build_res = _run("build", "--dir", str(ws), "--encoding", "both", "--json")
            self.assertEqual(build_res.returncode, 0, build_res.stderr or build_res.stdout)
            build_data = json.loads(build_res.stdout)
            self.assertTrue(build_data["ok"], json.dumps(build_data, ensure_ascii=False, indent=2))
            self.assertTrue((ws / "build_manifest.json").is_file())
            status_map = {s["stage"]: s["status"] for s in build_data["stages"]}
            for stage in ("diagrams", "tables", "sql", "ppt", "deliverables"):
                self.assertEqual(status_map.get(stage), "PASS", f"Stage {stage} not PASS: {build_data}")

            # Verify TFD, DFD (single multi-tab .edx + individual .svg), ER outputs
            for mode in ("tfd", "dfd", "er"):
                mode_dir = ws / "diagrams" / mode
                self.assertTrue(list(mode_dir.glob("*.edx")), f"No .edx generated for {mode}")
                self.assertTrue(list(mode_dir.glob("*.svg")), f"No .svg generated for {mode}")
            dfd_edx_files = sorted((ws / "diagrams" / "dfd").glob("*.edx"))
            self.assertEqual([p.name for p in dfd_edx_files], ["dfd_all_tabs.edx"])

            # Verify Typst, Markdown, and 5-sheet XLSX table outputs
            tables_dir = ws / "report" / "tables"
            self.assertTrue(list(tables_dir.glob("*.typ")))
            self.assertTrue(list(tables_dir.glob("*.md")))
            self.assertTrue((tables_dir / "dd_tables.xlsx").is_file())
            tables_stage = next(s for s in build_data["stages"] if s["stage"] == "tables")
            self.assertIn("report/tables/dd_tables.xlsx", tables_stage["details"]["emitted"])

            # Verify modern Oracle UTF8/ + GBK/ + sql_manifest.json layout
            sql_dist = ws / "sql" / "dist"
            self.assertTrue((sql_dist / "sql_manifest.json").is_file())
            for name in ("01_schema.sql", "02_data.sql", "03_objects.sql", "04_verify.sql", "run_all.sql", "run_all.bat"):
                self.assertTrue((sql_dist / "UTF8" / name).is_file(), f"Missing UTF8/{name}")
                self.assertTrue((sql_dist / "GBK" / name).is_file(), f"Missing GBK/{name}")

            # Verify built PPTX
            self.assertTrue((ws / "ppt" / "defense.pptx").is_file())

            # Verify spotless managed 交付成品/ submission folder
            deliv = ws / "交付成品"
            self.assertTrue((deliv / ".practicum-managed").is_file())
            stage1_files = sorted(p.name for p in (deliv / "01-需求分析").iterdir() if p.is_file())
            self.assertEqual(stage1_files, ["三层数据流程图.edx", "数据字典.xlsx"])
            self.assertTrue((deliv / "02-概念设计" / "全局E-R图.edx").is_file())
            for name in ("01_schema.sql", "02_data.sql", "03_objects.sql", "04_verify.sql", "run_all.sql"):
                self.assertTrue((deliv / "03-Oracle实施" / "UTF8" / name).is_file())
                self.assertTrue((deliv / "03-Oracle实施" / "GBK" / name).is_file())
            self.assertTrue((deliv / "04-论文与汇报" / "答辩PPT.pptx").is_file())
            if shutil.which("typst"):
                self.assertTrue((deliv / "04-论文与汇报" / "课程论文.pdf").is_file())
            if _has_libreoffice():
                self.assertTrue((deliv / "04-论文与汇报" / "答辩PPT.pdf").is_file())
                self.assertTrue((deliv / "04-论文与汇报" / "答辩PPT.pdf").read_bytes().startswith(b"%PDF-"))
            else:
                self.assertFalse((deliv / "04-论文与汇报" / "答辩PPT.pdf").exists())
            for f in deliv.rglob("*"):
                if f.is_file() and f.name != ".practicum-managed":
                    self.assertNotIn(f.suffix.lower(), {".json", ".typ", ".svg", ".tmp"}, f"Clutter in 交付成品/: {f}")

            # Verify unified check (full release --strict when typst installed; base draft --strict otherwise)
            if shutil.which("typst"):
                check_json = _run("check", "--dir", str(ws), "--profile", "release", "--strict", "--json")
                self.assertEqual(check_json.returncode, 0, check_json.stderr or check_json.stdout)
                check_data = json.loads(check_json.stdout)
                self.assertTrue(check_data["ok"], json.dumps(check_data, ensure_ascii=False, indent=2))
                chk_map = {s["stage"]: s["status"] for s in check_data["stages"]}
                for stage in ("qa", "oracle", "ppt", "freshness", "artifact_integrity", "release"):
                    self.assertEqual(chk_map.get(stage), "PASS", f"Check {stage} not PASS: {check_data}")
            else:
                check_draft = _run("check", "--dir", str(ws), "--profile", "draft", "--strict", "--json")
                self.assertEqual(check_draft.returncode, 0, check_draft.stderr or check_draft.stdout)
                draft_data = json.loads(check_draft.stdout)
                self.assertTrue(draft_data["ok"], json.dumps(draft_data, ensure_ascii=False, indent=2))
                draft_map = {s["stage"]: s["status"] for s in draft_data["stages"]}
                for stage in ("qa", "oracle", "ppt", "freshness", "artifact_integrity"):
                    self.assertEqual(draft_map.get(stage), "PASS", f"Check {stage} not PASS: {draft_data}")

                check_rel = _run("check", "--dir", str(ws), "--profile", "release", "--strict", "--json")
                self.assertNotEqual(check_rel.returncode, 0)
                rel_data = json.loads(check_rel.stdout)
                self.assertEqual(rel_data["status"], "INCOMPLETE")
                rel_stage = next(s for s in rel_data["stages"] if s["stage"] == "release")
                missing = (rel_stage.get("details") or {}).get("missing") or []
                self.assertTrue(missing)
                self.assertTrue(all(("typst" in m.lower() or "report/" in m.lower()) for m in missing), missing)

            # Confirm build_manifest.json records build_id, provenance, and 交付成品/**
            bm = json.loads((ws / "build_manifest.json").read_text(encoding="utf-8"))
            self.assertTrue(bm.get("build_id"))
            bm_by_path = {d["path"]: d for d in bm.get("dist_files") or []}
            self.assertIn("交付成品/03-Oracle实施/UTF8/01_schema.sql", bm_by_path)
            self.assertIn("交付成品/01-需求分析/数据字典.xlsx", bm_by_path)
            self.assertIn("ppt/defense.pptx", bm_by_path)
            self.assertEqual(bm_by_path["ppt/defense.pptx"].get("producer"), "build_pptx.py")
            self.assertEqual(bm_by_path["ppt/defense.pptx"].get("origin"), "generated")
            self.assertIn("ppt/deck.json", bm_by_path["ppt/defense.pptx"].get("inputs") or [])
            self.assertIn("ppt/deck.json", bm_by_path["ppt/defense.pptx"].get("input_hashes") or {})

            if shutil.which("typst"):
                check_human = _run("check", "--dir", str(ws), "--profile", "release", "--strict")
                self.assertEqual(check_human.returncode, 0, check_human.stderr or check_human.stdout)
                self.assertIn("Practicum Check:", check_human.stdout)
                self.assertIn("Overall: PASS", check_human.stdout)
            else:
                check_human = _run("check", "--dir", str(ws), "--profile", "draft", "--strict")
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

    def test_tables_emits_xlsx_and_ignores_stale_untouched_files(self) -> None:
        with tempfile.TemporaryDirectory(prefix="practicum_tables_") as tmp:
            ws = Path(tmp) / "tables_ws"
            init_res = _run("init", "--title", "表格新鲜度测试", "--out", str(ws), "--with-sample")
            self.assertEqual(init_res.returncode, 0, init_res.stderr or init_res.stdout)

            tables_dir = ws / "report" / "tables"
            stale_file = tables_dir / "stale_untouched.tmp"
            stale_file.write_text("old", encoding="utf-8")

            # Full build establishes build_manifest.json so subsequent --only tables can safely overwrite generated outputs
            init_full = _run("build", "--dir", str(ws), "--encoding", "both", "--json")
            self.assertEqual(init_full.returncode, 0, init_full.stderr or init_full.stdout)
            build_res = _run("build", "--dir", str(ws), "--only", "tables", "--json")
            self.assertEqual(build_res.returncode, 0, build_res.stderr or build_res.stdout)
            stage = json.loads(build_res.stdout)["stages"][0]
            self.assertEqual(stage["status"], "PASS")
            emitted = stage["details"]["emitted"]
            self.assertIn("report/tables/dd_tables.xlsx", emitted)
            self.assertIn("report/tables/dd_tables.typ", emitted)
            self.assertIn("report/tables/dd_tables.md", emitted)
            self.assertNotIn("report/tables/stale_untouched.tmp", emitted)

            (ws / "specs" / "dd.json").write_text(
                json.dumps({"data_items": [], "data_structures": [], "data_flows": [], "processes": [], "data_stores": []}),
                encoding="utf-8",
            )
            rel_only_res = _run("build", "--dir", str(ws), "--only", "tables", "--json")
            self.assertEqual(rel_only_res.returncode, 0, rel_only_res.stderr or rel_only_res.stdout)
            rel_stage = json.loads(rel_only_res.stdout)["stages"][0]
            self.assertEqual(rel_stage["details"]["format"], "both")
            self.assertNotIn("report/tables/dd_tables.xlsx", rel_stage["details"]["emitted"])
            self.assertIn("report/tables/schema_tables.typ", rel_stage["details"]["emitted"])

    def test_diagrams_synthesizes_multitab_dfd_and_tfd_edx(self) -> None:
        with tempfile.TemporaryDirectory(prefix="practicum_multitab_") as tmp:
            ws = Path(tmp) / "multitab_ws"
            init_res = _run("init", "--title", "多页签合成测试", "--out", str(ws), "--with-sample")
            self.assertEqual(init_res.returncode, 0, init_res.stderr or init_res.stdout)

            tfd_dir = ws / "specs" / "tfd"
            tfd_src = next(tfd_dir.glob("*.json"))
            tfd2_data = json.loads(tfd_src.read_text(encoding="utf-8"))
            tfd2_data["title"] = "第二业务流程图"
            tfd2_data["page_name"] = "TFD-2"
            (tfd_dir / "tfd_02_second.json").write_text(json.dumps(tfd2_data, ensure_ascii=False), encoding="utf-8")

            dfd_dir = ws / "specs" / "dfd"
            fake_bundle = dfd_dir / "dfd_bundle.json"
            fake_bundle.write_text(json.dumps({"pages": [{"page_name": "SHOULD_IGNORE"}]}, ensure_ascii=False), encoding="utf-8")

            build_res = _run("build", "--dir", str(ws), "--only", "diagrams", "--json")
            self.assertEqual(build_res.returncode, 0, build_res.stderr or build_res.stdout)
            stage = json.loads(build_res.stdout)["stages"][0]
            self.assertEqual(stage["status"], "PASS", stage)

            dfd_edx = ws / "diagrams" / "dfd" / "dfd_all_tabs.edx"
            tfd_edx = ws / "diagrams" / "tfd" / "tfd_all_tabs.edx"
            self.assertTrue(dfd_edx.is_file())
            self.assertTrue(tfd_edx.is_file())
            self.assertEqual([p.name for p in (ws / "diagrams" / "dfd").glob("*.edx")], ["dfd_all_tabs.edx"])
            self.assertEqual([p.name for p in (ws / "diagrams" / "tfd").glob("*.edx")], ["tfd_all_tabs.edx"])

            root = ET.fromstring(dfd_edx.read_text(encoding="utf-8"))
            pages = [el.attrib.get("Name", "") for el in root.findall("./Page")]
            self.assertEqual(pages, ["0层DFD", "1层DFD", "2层DFD-P1", "2层DFD-P2", "2层DFD-P3"])

            tfd_root = ET.fromstring(tfd_edx.read_text(encoding="utf-8"))
            self.assertEqual(len(tfd_root.findall("./Page")), 2)

            for p in dfd_dir.glob("*.json"):
                if p.name != "dfd_bundle.json":
                    self.assertTrue((ws / "diagrams" / "dfd" / f"{p.stem}.svg").is_file())
            for p in tfd_dir.glob("*.json"):
                self.assertTrue((ws / "diagrams" / "tfd" / f"{p.stem}.svg").is_file())

    @unittest.skipUnless(shutil.which("typst"), "typst CLI not installed")
    def test_typst_build_uses_workspace_root_for_parent_svg(self) -> None:
        with tempfile.TemporaryDirectory(prefix="practicum_typst_") as tmp:
            ws = Path(tmp) / "typst_ws"
            init_res = _run("init", "--title", "Typst根路径测试", "--out", str(ws), "--with-sample")
            self.assertEqual(init_res.returncode, 0, init_res.stderr or init_res.stdout)

            diag_res = _run("build", "--dir", str(ws), "--only", "diagrams")
            self.assertEqual(diag_res.returncode, 0, diag_res.stderr or diag_res.stdout)

            custom_typ = ws / "report" / "custom_report.typ"
            custom_typ.write_text(
                '#set page(paper: "a4")\n= Test\n#image("../diagrams/er/er_global.svg", width: 80%)\n',
                encoding="utf-8",
            )
            (ws / "report" / "tables" / "fragment_only.typ").write_text("#not_a_standalone_doc(", encoding="utf-8")

            build_res = _run("build", "--dir", str(ws), "--only", "typst", "--json")
            self.assertEqual(build_res.returncode, 0, build_res.stderr or build_res.stdout)
            stage = json.loads(build_res.stdout)["stages"][0]
            self.assertEqual(stage["status"], "PASS", stage)
            self.assertTrue((ws / "report" / "custom_report.pdf").is_file())
            self.assertIn("report/custom_report.pdf", stage["details"]["emitted"])
            self.assertFalse((ws / "report" / "tables" / "fragment_only.pdf").exists())

    def test_deliverables_cleans_stale_files_and_prefers_custom_pdfs(self) -> None:
        with tempfile.TemporaryDirectory(prefix="practicum_deliv_") as tmp:
            ws = Path(tmp) / "deliv_ws"
            init_res = _run("init", "--title", "交付目录洁净度测试", "--out", str(ws), "--with-sample")
            self.assertEqual(init_res.returncode, 0, init_res.stderr or init_res.stdout)

            base_res = _run("build", "--dir", str(ws), "--encoding", "both", "--json")
            self.assertEqual(base_res.returncode, 0, base_res.stderr or base_res.stdout)

            stale_dfd = ws / "diagrams" / "dfd" / "dfd_l0.edx"
            stale_dfd.write_text("stale", encoding="utf-8")
            local_er = ws / "diagrams" / "er" / "er_local_member.edx"
            local_er.write_text("<Edraw/>", encoding="utf-8")
            (ws / "report" / "toy_report.pdf").write_bytes(b"real-course-report-content")
            (ws / "ppt" / "slides.pdf").write_bytes(b"blank-starter-slides")
            (ws / "ppt" / "toy_slides.pdf").write_bytes(b"real-defense-slides-content")

            # v1.2 P0-02 (T47): untracked files in 交付成品/ must block replacement with CONFLICT and be preserved
            deliv = ws / "交付成品"
            (deliv / "01-需求分析" / "stale.tmp").write_text("old", encoding="utf-8")
            (deliv / "04-论文与汇报" / "report.pdf").write_bytes(b"old-dup")
            (deliv / "04-论文与汇报" / "slides.pdf").write_bytes(b"old-dup")

            diag_res = _run("build", "--dir", str(ws), "--only", "diagrams", "--json")
            self.assertEqual(diag_res.returncode, 0, diag_res.stderr or diag_res.stdout)
            # P0-01: unregistered manual file in diagrams/dfd/ must be preserved on disk, not blindly deleted
            self.assertTrue(stale_dfd.exists())
            self.assertEqual(stale_dfd.read_text(encoding="utf-8"), "stale")
            self.assertTrue((ws / "diagrams" / "dfd" / "dfd_all_tabs.edx").is_file())
            self.assertTrue((ws / "diagrams" / "dfd" / "dfd_l0.svg").is_file())

            blocked_res = _run("build", "--dir", str(ws), "--only", "deliverables", "--json")
            self.assertNotEqual(blocked_res.returncode, 0)
            self.assertEqual(json.loads(blocked_res.stdout)["status"], "CONFLICT")
            self.assertTrue((deliv / "01-需求分析" / "stale.tmp").is_file())
            self.assertTrue((deliv / "04-论文与汇报" / "report.pdf").is_file())
            self.assertTrue((deliv / "04-论文与汇报" / "slides.pdf").is_file())

            # Remove untracked files explicitly; rebuild cleanly and refresh deliverables (ignoring unregistered local ER, T50)
            (deliv / "01-需求分析" / "stale.tmp").unlink()
            (deliv / "04-论文与汇报" / "report.pdf").unlink()
            (deliv / "04-论文与汇报" / "slides.pdf").unlink()
            refresh_full = _run("build", "--dir", str(ws), "--encoding", "both", "--json")
            self.assertEqual(refresh_full.returncode, 0, refresh_full.stderr or refresh_full.stdout)
            deliv_res = _run("build", "--dir", str(ws), "--only", "deliverables", "--json")
            self.assertEqual(deliv_res.returncode, 0, deliv_res.stderr or deliv_res.stdout)
            deliv_stage = json.loads(deliv_res.stdout)["stages"][0]
            self.assertFalse((deliv / "01-需求分析" / "stale.tmp").exists())
            self.assertFalse((deliv / "04-论文与汇报" / "report.pdf").exists())
            self.assertFalse((deliv / "04-论文与汇报" / "slides.pdf").exists())
            self.assertFalse((deliv / "02-概念设计" / "分E-R图_member.edx").exists())
            self.assertTrue((deliv / "02-概念设计" / "分E-R图_purchase.edx").is_file())
            self.assertEqual((deliv / "04-论文与汇报" / "课程论文.pdf").read_bytes(), b"real-course-report-content")
            self.assertTrue((deliv / "04-论文与汇报" / "答辩PPT.pptx").is_file())
            slides_pdf_out = deliv / "04-论文与汇报" / "答辩PPT.pdf"
            if _has_libreoffice():
                self.assertEqual(deliv_stage["details"].get("pptx_pdf_source"), "libreoffice_from_pptx")
                self.assertTrue(slides_pdf_out.is_file())
                self.assertTrue(slides_pdf_out.read_bytes().startswith(b"%PDF-"))
            else:
                self.assertEqual(deliv_stage["details"].get("pptx_pdf_source"), "libreoffice_unavailable")
                self.assertFalse(slides_pdf_out.exists())

            # Remove deck.json and run --only ppt so generated defense.pptx is cleanly retired
            (ws / "ppt" / "deck.json").unlink()
            ppt_clean_res = _run("build", "--dir", str(ws), "--only", "ppt", "--json")
            self.assertEqual(ppt_clean_res.returncode, 0, ppt_clean_res.stderr or ppt_clean_res.stdout)
            self.assertFalse((ws / "ppt" / "defense.pptx").exists())
            deliv_typ_res = _run("build", "--dir", str(ws), "--only", "deliverables", "--json")
            self.assertEqual(deliv_typ_res.returncode, 0, deliv_typ_res.stderr or deliv_typ_res.stdout)
            deliv_typ_stage = json.loads(deliv_typ_res.stdout)["stages"][0]
            self.assertEqual(deliv_typ_stage["details"].get("pptx_pdf_source"), "typst_slides")
            self.assertFalse((deliv / "04-论文与汇报" / "答辩PPT.pptx").exists())
            self.assertEqual(slides_pdf_out.read_bytes(), b"real-defense-slides-content")

            # Rebuilding SQL with --encoding utf8 removes GBK/ from both dist and deliverables
            sql_utf8_res = _run("build", "--dir", str(ws), "--only", "sql", "--encoding", "utf8", "--json")
            self.assertEqual(sql_utf8_res.returncode, 0, sql_utf8_res.stderr or sql_utf8_res.stdout)
            deliv_res2 = _run("build", "--dir", str(ws), "--only", "deliverables", "--json")
            self.assertEqual(deliv_res2.returncode, 0, deliv_res2.stderr or deliv_res2.stdout)
            self.assertFalse((deliv / "03-Oracle实施" / "GBK").exists())
            self.assertTrue((deliv / "03-Oracle实施" / "UTF8" / "01_schema.sql").is_file())
            for f in deliv.rglob("*"):
                if f.is_file() and f.name != ".practicum-managed":
                    self.assertNotIn(f.suffix.lower(), {".json", ".typ", ".svg", ".tmp"})

    def test_report_assets_staleness_detection_and_auto_sync(self) -> None:
        with tempfile.TemporaryDirectory(prefix="practicum_assets_sync_") as tmp:
            ws = Path(tmp) / "ws"
            res = _run("init", "--title", "玩具进销存管理系统", "--out", str(ws), "--with-sample", "--json")
            self.assertEqual(res.returncode, 0, res.stderr or res.stdout)

            # First full build establishes build_manifest.json tracking diagrams/tables/sql/ppt/report
            b1 = _run("build", "--dir", str(ws), "--encoding", "both", "--json")
            self.assertEqual(b1.returncode, 0, b1.stderr or b1.stdout)
            tfd_src = next((ws / "diagrams" / "tfd").glob("tfd_*.svg"))
            dfd_src = ws / "diagrams" / "dfd" / "dfd_l0.svg"
            er_src = ws / "diagrams" / "er" / "er_global.svg"
            self.assertTrue(tfd_src.is_file())
            self.assertTrue(dfd_src.is_file())
            self.assertTrue(er_src.is_file())

            # Seed report/assets with stale short-name TFD and exact-name DFD/ER SVGs (untracked)
            assets = ws / "report" / "assets"
            assets.mkdir(parents=True, exist_ok=True)
            tfd_short = assets / f"{'_'.join(tfd_src.stem.split('_')[:2])}.svg"
            tfd_short.write_text("<svg>stale-tfd</svg>", encoding="utf-8")
            (assets / "dfd_l0.svg").write_text("<svg>stale-dfd</svg>", encoding="utf-8")
            (assets / "er_global.svg").write_text("<svg>stale-er</svg>", encoding="utf-8")

            # Check must detect STALE and fail in --strict mode
            chk_stale = _run("check", "--dir", str(ws), "--strict", "--json")
            self.assertNotEqual(chk_stale.returncode, 0)
            chk_data = json.loads(chk_stale.stdout)
            fresh = next(s for s in chk_data["stages"] if s["stage"] == "freshness")
            self.assertEqual(fresh["status"], "STALE")
            stale_assets = (fresh.get("details") or {}).get("stale_assets") or []
            self.assertEqual(len(stale_assets), 3)

            # Build typst stage refuses overwriting untracked report/assets/*.svg (P0-01)
            b2_conflict = _run("build", "--dir", str(ws), "--only", "typst", "--json")
            self.assertNotEqual(b2_conflict.returncode, 0)
            self.assertEqual(json.loads(b2_conflict.stdout)["status"], "CONFLICT")

            # Sync initial copies, register them in build_manifest.json, then regenerate diagrams so they become stale
            tfd_short.write_bytes(tfd_src.read_bytes())
            (assets / "dfd_l0.svg").write_bytes(dfd_src.read_bytes())
            (assets / "er_global.svg").write_bytes(er_src.read_bytes())
            b_reg = _run("build", "--dir", str(ws), "--encoding", "both", "--json")
            self.assertEqual(b_reg.returncode, 0, b_reg.stderr or b_reg.stdout)

            tfd_spec = next((ws / "specs" / "tfd").glob("*.json"))
            tfd_obj = json.loads(tfd_spec.read_text(encoding="utf-8"))
            tfd_obj["title"] = tfd_obj.get("title", "") + " v2"
            tfd_spec.write_text(json.dumps(tfd_obj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            b_diag2 = _run("build", "--dir", str(ws), "--only", "diagrams", "--json")
            self.assertEqual(b_diag2.returncode, 0, b_diag2.stderr or b_diag2.stdout)

            b2 = _run("build", "--dir", str(ws), "--only", "typst", "--json")
            self.assertEqual(b2.returncode, 0, b2.stderr or b2.stdout)
            self.assertEqual(tfd_short.read_bytes(), tfd_src.read_bytes())
            self.assertEqual((assets / "dfd_l0.svg").read_bytes(), dfd_src.read_bytes())
            self.assertEqual((assets / "er_global.svg").read_bytes(), er_src.read_bytes())

            # Full build writes synced report/assets/*.svg hashes into build_manifest.json
            b3 = _run("build", "--dir", str(ws), "--encoding", "both", "--json")
            self.assertEqual(b3.returncode, 0, b3.stderr or b3.stdout)
            bm = json.loads((ws / "build_manifest.json").read_text(encoding="utf-8"))
            dist_paths = {d["path"] for d in bm.get("dist_files") or []}
            self.assertIn(f"report/assets/{tfd_short.name}", dist_paths)
            self.assertIn("report/assets/dfd_l0.svg", dist_paths)
            self.assertIn("report/assets/er_global.svg", dist_paths)

            # Freshness is now PASS
            chk_ok = _run("check", "--dir", str(ws), "--profile", "release", "--strict", "--json")
            chk_ok_data = json.loads(chk_ok.stdout)
            fresh_ok = next(s for s in chk_ok_data["stages"] if s["stage"] == "freshness")
            self.assertEqual(fresh_ok["status"], "PASS", fresh_ok)

    def test_ppt_assets_png_staleness_detection_and_auto_sync(self) -> None:
        with tempfile.TemporaryDirectory(prefix="practicum_ppt_assets_sync_") as tmp:
            ws = Path(tmp) / "ws"
            res = _run("init", "--title", "玩具进销存管理系统", "--out", str(ws), "--with-sample", "--json")
            self.assertEqual(res.returncode, 0, res.stderr or res.stdout)

            b1 = _run("build", "--dir", str(ws), "--encoding", "both", "--json")
            self.assertEqual(b1.returncode, 0, b1.stderr or b1.stdout)
            tfd_src = next((ws / "diagrams" / "tfd").glob("tfd_*.svg"))
            dfd_src = ws / "diagrams" / "dfd" / "dfd_l0.svg"
            er_src = ws / "diagrams" / "er" / "er_global.svg"

            ppt_assets = ws / "ppt" / "assets"
            ppt_assets.mkdir(parents=True, exist_ok=True)
            tfd_png = ppt_assets / f"{'_'.join(tfd_src.stem.split('_')[:2])}.png"
            dfd_png = ppt_assets / "dfd_l0.png"
            er_png = ppt_assets / "er_global.png"
            old_ts = dfd_src.stat().st_mtime - 120
            for png in (tfd_png, dfd_png, er_png):
                png.write_bytes(b"stale-png")
                os.utime(png, (old_ts, old_ts))

            chk_stale = _run("check", "--dir", str(ws), "--strict", "--json")
            self.assertNotEqual(chk_stale.returncode, 0)
            chk_data = json.loads(chk_stale.stdout)
            fresh = next(s for s in chk_data["stages"] if s["stage"] == "freshness")
            self.assertEqual(fresh["status"], "STALE")
            stale_ppt = (fresh.get("details") or {}).get("stale_ppt_assets") or []
            self.assertEqual(len(stale_ppt), 3)

            has_rasterizer = bool(
                shutil.which("rsvg-convert")
                or (shutil.which("typst") and shutil.which("pdftoppm"))
            )
            if has_rasterizer:
                # v1.2 P0-01: untracked stale PNGs are preserved with CONFLICT
                b_ppt_conflict = _run("build", "--dir", str(ws), "--only", "ppt", "--json")
                self.assertNotEqual(b_ppt_conflict.returncode, 0)
                self.assertEqual(json.loads(b_ppt_conflict.stdout)["status"], "CONFLICT")
                self.assertEqual(tfd_png.read_bytes(), b"stale-png")

                # Register real PNGs via --only ppt (so diagrams/*.svg mtime stays older), then regenerate diagrams to verify auto-sync
                if str(Path(__file__).resolve().parent) not in sys.path:
                    sys.path.insert(0, str(Path(__file__).resolve().parent))
                from core.builders import rasterize_svg_to_png  # noqa: E402
                for src_s, dst_p in ((tfd_src, tfd_png), (dfd_src, dfd_png), (er_src, er_png)):
                    ok_r, info_r = rasterize_svg_to_png(src_s, dst_p)
                    self.assertTrue(ok_r, info_r)
                b_reg = _run("build", "--dir", str(ws), "--only", "ppt", "--json")
                self.assertEqual(b_reg.returncode, 0, b_reg.stderr or b_reg.stdout)

                tfd_spec = next((ws / "specs" / "tfd").glob("*.json"))
                tfd_obj = json.loads(tfd_spec.read_text(encoding="utf-8"))
                tfd_obj["title"] = tfd_obj.get("title", "") + " v2"
                tfd_spec.write_text(json.dumps(tfd_obj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
                b_diag2 = _run("build", "--dir", str(ws), "--only", "diagrams", "--json")
                self.assertEqual(b_diag2.returncode, 0, b_diag2.stderr or b_diag2.stdout)

                b_ppt = _run("build", "--dir", str(ws), "--only", "ppt", "--json")
                self.assertEqual(b_ppt.returncode, 0, b_ppt.stderr or b_ppt.stdout)
                for png in (tfd_png, dfd_png, er_png):
                    self.assertTrue(png.read_bytes().startswith(b"\x89PNG\r\n\x1a\n"), f"{png.name} must be refreshed PNG")

                b_all = _run("build", "--dir", str(ws), "--encoding", "both", "--json")
                self.assertEqual(b_all.returncode, 0, b_all.stderr or b_all.stdout)
                bm = json.loads((ws / "build_manifest.json").read_text(encoding="utf-8"))
                dist_by_path = {d["path"]: d for d in bm.get("dist_files") or []}
                for png in (tfd_png, dfd_png, er_png):
                    rel = f"ppt/assets/{png.name}"
                    self.assertIn(rel, dist_by_path)
                    self.assertIn("source_svg_sha256", dist_by_path[rel])

                chk_ok = _run("check", "--dir", str(ws), "--profile", "release", "--strict", "--json")
                chk_ok_data = json.loads(chk_ok.stdout)
                fresh_ok = next(s for s in chk_ok_data["stages"] if s["stage"] == "freshness")
                self.assertEqual(fresh_ok["status"], "PASS", fresh_ok)


class TestWave2IntegrityAndHardening(unittest.TestCase):
    """Regression suite for #04/#05/#06/#07/#09 (T01, T21-T26, T28, T29, T32)."""

    def _init_and_build(self, tmp: str, name: str = "ws") -> Path:
        ws = Path(tmp) / name
        res = _run("init", "--title", "玩具进销存管理系统", "--out", str(ws), "--with-sample", "--json")
        self.assertEqual(res.returncode, 0, res.stderr or res.stdout)
        b = _run("build", "--dir", str(ws), "--encoding", "both", "--json")
        self.assertEqual(b.returncode, 0, b.stderr or b.stdout)
        return ws

    def test_t21_t22_t23_t32_artifact_integrity_gate(self) -> None:
        with tempfile.TemporaryDirectory(prefix="practicum_integrity_") as tmp:
            ws = self._init_and_build(tmp)
            deliv = ws / "交付成品"

            # T21: Delete entire 03-Oracle实施/ directory
            oracle_dir = deliv / "03-Oracle实施"
            backup_oracle = Path(tmp) / "oracle_bak"
            shutil.move(str(oracle_dir), str(backup_oracle))
            chk_t21 = _run("check", "--dir", str(ws), "--profile", "release", "--strict", "--json")
            self.assertNotEqual(chk_t21.returncode, 0)
            d21 = json.loads(chk_t21.stdout)
            self.assertFalse(d21["ok"])
            int21 = next(s for s in d21["stages"] if s["stage"] == "artifact_integrity")
            self.assertIn(int21["status"], ("MISSING", "INCOMPLETE"))
            shutil.move(str(backup_oracle), str(oracle_dir))

            # T22a: Truncate 数据字典.xlsx to 0 bytes -> CORRUPT
            xlsx = deliv / "01-需求分析" / "数据字典.xlsx"
            orig_xlsx = xlsx.read_bytes()
            xlsx.write_bytes(b"")
            chk_t22a = _run("check", "--dir", str(ws), "--profile", "draft", "--json")
            self.assertNotEqual(chk_t22a.returncode, 0)
            d22a = json.loads(chk_t22a.stdout)
            int22a = next(s for s in d22a["stages"] if s["stage"] == "artifact_integrity")
            self.assertEqual(int22a["status"], "CORRUPT")

            # T22b: Corrupt ZIP bytes in 数据字典.xlsx -> CORRUPT
            xlsx.write_bytes(b"NOT-A-VALID-ZIP-ARCHIVE-BYTES")
            chk_t22b = _run("check", "--dir", str(ws), "--profile", "release", "--strict", "--json")
            self.assertNotEqual(chk_t22b.returncode, 0)
            d22b = json.loads(chk_t22b.stdout)
            int22b = next(s for s in d22b["stages"] if s["stage"] == "artifact_integrity")
            self.assertEqual(int22b["status"], "CORRUPT")
            xlsx.write_bytes(orig_xlsx)

            # T23: Tamper content of delivered file keeping filename -> MODIFIED
            sql_deliv = deliv / "03-Oracle实施" / "UTF8" / "01_schema.sql"
            orig_sql = sql_deliv.read_text(encoding="utf-8")
            sql_deliv.write_text(orig_sql + "\n-- tampered\n", encoding="utf-8")
            chk_t23 = _run("check", "--dir", str(ws), "--profile", "draft", "--json")
            self.assertNotEqual(chk_t23.returncode, 0)
            d23 = json.loads(chk_t23.stdout)
            int23 = next(s for s in d23["stages"] if s["stage"] == "artifact_integrity")
            self.assertEqual(int23["status"], "MODIFIED")
            sql_deliv.write_text(orig_sql, encoding="utf-8")

            # T32a: Corrupt build_manifest.json JSON -> CORRUPT
            bm_path = ws / "build_manifest.json"
            orig_bm = bm_path.read_text(encoding="utf-8")
            bm_path.write_text("{corrupt json", encoding="utf-8")
            chk_t32a = _run("check", "--dir", str(ws), "--profile", "draft", "--json")
            self.assertNotEqual(chk_t32a.returncode, 0)
            d32a = json.loads(chk_t32a.stdout)
            int32a = next(s for s in d32a["stages"] if s["stage"] == "artifact_integrity")
            self.assertEqual(int32a["status"], "CORRUPT")

            # T32b: Schema-invalid build_manifest.json -> CORRUPT
            bad_bm = json.loads(orig_bm)
            bad_bm["unexpected_extra_key"] = True
            bm_path.write_text(json.dumps(bad_bm, ensure_ascii=False), encoding="utf-8")
            chk_t32b = _run("check", "--dir", str(ws), "--profile", "release", "--strict", "--json")
            self.assertNotEqual(chk_t32b.returncode, 0)
            d32b = json.loads(chk_t32b.stdout)
            int32b = next(s for s in d32b["stages"] if s["stage"] == "artifact_integrity")
            self.assertEqual(int32b["status"], "CORRUPT")

            # T32c: Delete build_manifest.json -> MISSING (never PASS)
            bm_path.unlink()
            chk_t32c = _run("check", "--dir", str(ws), "--profile", "release", "--strict", "--json")
            self.assertNotEqual(chk_t32c.returncode, 0)
            d32c = json.loads(chk_t32c.stdout)
            int32c = next(s for s in d32c["stages"] if s["stage"] == "artifact_integrity")
            self.assertEqual(int32c["status"], "MISSING")
            self.assertNotEqual(d32c["status"], "PASS")

    def test_t01_draft_strict_surfaces_stale_over_incomplete(self) -> None:
        sys.path.insert(0, str(SKILL_ROOT / "scripts"))
        try:
            from core.checks import compute_check_overall  # type: ignore

            stages = [
                {"stage": "qa", "status": "PASS"},
                {"stage": "oracle", "status": "PASS"},
                {"stage": "ppt", "status": "INCOMPLETE"},
                {"stage": "freshness", "status": "STALE"},
                {"stage": "artifact_integrity", "status": "PASS"},
            ]
            overall, ok = compute_check_overall(stages, profile="draft", strict=True)
            self.assertFalse(ok)
            self.assertEqual(overall, "STALE")
        finally:
            if sys.path and sys.path[0] == str(SKILL_ROOT / "scripts"):
                sys.path.pop(0)

    def test_t24_only_deliverables_rejects_stale_corrupt_missing_and_failed(self) -> None:
        with tempfile.TemporaryDirectory(prefix="practicum_t24_") as tmp:
            ws = self._init_and_build(tmp)
            marker_file = ws / "交付成品" / "03-Oracle实施" / "UTF8" / "01_schema.sql"
            orig_deliv_sql = marker_file.read_bytes()

            # Modify source SQL without rebuilding -> STALE
            sql_src = ws / "sql" / "src" / "01_schema.sql"
            orig_src_sql = sql_src.read_text(encoding="utf-8")
            sql_src.write_text(orig_src_sql + "\n-- edited without rebuild\n", encoding="utf-8")
            res_stale = _run("build", "--dir", str(ws), "--only", "deliverables", "--json")
            self.assertNotEqual(res_stale.returncode, 0)
            self.assertEqual(json.loads(res_stale.stdout)["status"], "STALE")
            self.assertEqual(marker_file.read_bytes(), orig_deliv_sql)

            # Corrupt manifest -> CORRUPT
            sql_src.write_text(orig_src_sql, encoding="utf-8")
            bm_path = ws / "build_manifest.json"
            orig_bm = bm_path.read_text(encoding="utf-8")
            bm_path.write_text("{bad", encoding="utf-8")
            res_corrupt = _run("build", "--dir", str(ws), "--only", "deliverables", "--json")
            self.assertNotEqual(res_corrupt.returncode, 0)
            self.assertEqual(json.loads(res_corrupt.stdout)["status"], "CORRUPT")

            # Missing manifest -> MISSING
            bm_path.unlink()
            res_missing = _run("build", "--dir", str(ws), "--only", "deliverables", "--json")
            self.assertNotEqual(res_missing.returncode, 0)
            self.assertEqual(json.loads(res_missing.stdout)["status"], "MISSING")

            # Previous build failed -> FAIL
            bm_path.write_text(orig_bm, encoding="utf-8")
            (ws / ".practicum-build-state.json").write_text(
                json.dumps({"schema_version": 1, "ok": False, "build_id": "prev", "only": "all", "failed_stages": ["sql"]}),
                encoding="utf-8",
            )
            res_failed = _run("build", "--dir", str(ws), "--only", "deliverables", "--json")
            self.assertNotEqual(res_failed.returncode, 0)
            self.assertEqual(json.loads(res_failed.stdout)["status"], "FAIL")

    def test_t25_t26_deleted_ppt_and_report_sources_clean_generated_outputs(self) -> None:
        with tempfile.TemporaryDirectory(prefix="practicum_t25_t26_") as tmp:
            ws = self._init_and_build(tmp)
            self.assertTrue((ws / "ppt" / "defense.pptx").is_file())
            self.assertTrue((ws / "交付成品" / "04-论文与汇报" / "答辩PPT.pptx").is_file())

            # T25: Delete ppt/deck.json -> check detects STALE, build cleans generated defense.pptx
            (ws / "ppt" / "deck.json").unlink()
            chk_stale = _run("check", "--dir", str(ws), "--profile", "draft", "--strict", "--json")
            self.assertNotEqual(chk_stale.returncode, 0)

            b_after = _run("build", "--dir", str(ws), "--encoding", "both", "--json")
            self.assertEqual(b_after.returncode, 0, b_after.stderr or b_after.stdout)
            self.assertFalse((ws / "ppt" / "defense.pptx").exists())
            self.assertFalse((ws / "交付成品" / "04-论文与汇报" / "答辩PPT.pptx").exists())
            self.assertFalse((ws / "交付成品" / "04-论文与汇报" / "答辩PPT.pdf").exists())
            bm_after = json.loads((ws / "build_manifest.json").read_text(encoding="utf-8"))
            bm_paths = {d["path"] for d in bm_after.get("dist_files") or []}
            self.assertNotIn("ppt/defense.pptx", bm_paths)
            self.assertNotIn("交付成品/04-论文与汇报/答辩PPT.pptx", bm_paths)

            # T25 imported exemption: ppt.origin == "imported" preserves user PPTX
            pm = json.loads((ws / "practicum.json").read_text(encoding="utf-8"))
            pm["ppt"]["origin"] = "imported"
            (ws / "practicum.json").write_text(json.dumps(pm, ensure_ascii=False, indent=2), encoding="utf-8")
            imported_pptx = ws / "ppt" / "defense.pptx"
            imported_pptx.write_bytes(b"imported-pptx-marker")
            b_imp = _run("build", "--dir", str(ws), "--only", "ppt", "--json")
            self.assertEqual(b_imp.returncode, 0, b_imp.stderr or b_imp.stdout)
            self.assertTrue(imported_pptx.is_file())
            self.assertEqual(imported_pptx.read_bytes(), b"imported-pptx-marker")

            # T26: Delete report/report.typ -> old generated report.pdf is cleaned & excluded from deliverables
            report_pdf = ws / "report" / "report.pdf"
            if not report_pdf.is_file():
                # Seed a manifest-tracked generated report.pdf when typst isn't installed on host
                report_pdf.write_bytes(b"%PDF-1.4\nfake-generated\n")
                bm_cur = json.loads((ws / "build_manifest.json").read_text(encoding="utf-8"))
                import hashlib

                sha = hashlib.sha256(report_pdf.read_bytes()).hexdigest()
                bm_cur["dist_files"].append({
                    "path": "report/report.pdf",
                    "encoding": "utf-8",
                    "sha256": sha,
                    "size": report_pdf.stat().st_size,
                    "stage": "typst",
                    "producer": "typst",
                    "inputs": ["report/report.typ"],
                    "origin": "generated",
                })
                (ws / "build_manifest.json").write_text(json.dumps(bm_cur, ensure_ascii=False, indent=2), encoding="utf-8")

            (ws / "report" / "report.typ").unlink()
            b_typ = _run("build", "--dir", str(ws), "--encoding", "both", "--json")
            self.assertEqual(b_typ.returncode, 0, b_typ.stderr or b_typ.stdout)
            self.assertFalse(report_pdf.exists())
            self.assertFalse((ws / "交付成品" / "04-论文与汇报" / "课程论文.pdf").exists())
            bm_typ = json.loads((ws / "build_manifest.json").read_text(encoding="utf-8"))
            bm_typ_paths = {d["path"] for d in bm_typ.get("dist_files") or []}
            self.assertNotIn("report/report.pdf", bm_typ_paths)
            self.assertNotIn("交付成品/04-论文与汇报/课程论文.pdf", bm_typ_paths)

    def test_t28_concurrent_build_lock_rejects_second_writer(self) -> None:
        sys.path.insert(0, str(SKILL_ROOT / "scripts"))
        try:
            from core.workspace import WorkspaceBuildLock  # type: ignore

            with tempfile.TemporaryDirectory(prefix="practicum_lock_") as tmp:
                ws = self._init_and_build(tmp)
                with WorkspaceBuildLock(ws, timeout=0.0, build_id="holder-1"):
                    res_locked = _run("build", "--dir", str(ws), "--encoding", "both", "--json")
                    self.assertNotEqual(res_locked.returncode, 0)
                    locked_data = json.loads(res_locked.stdout)
                    self.assertFalse(locked_data["ok"])
                    self.assertEqual(locked_data.get("status"), "LOCKED")

                res_ok = _run("build", "--dir", str(ws), "--encoding", "both", "--json")
                self.assertEqual(res_ok.returncode, 0, res_ok.stderr or res_ok.stdout)
        finally:
            if sys.path and sys.path[0] == str(SKILL_ROOT / "scripts"):
                sys.path.pop(0)

    def test_t29_unmanaged_staging_prev_and_deliverables_preserved(self) -> None:
        with tempfile.TemporaryDirectory(prefix="practicum_t29_") as tmp:
            ws = self._init_and_build(tmp)
            fake_staging = ws / ".staging_deliverables"
            fake_prev = ws / ".prev_deliverables"
            fake_staging.mkdir()
            fake_prev.mkdir()
            (fake_staging / "keep_me.txt").write_text("user-staging", encoding="utf-8")
            (fake_prev / "keep_prev.txt").write_text("user-prev", encoding="utf-8")

            b = _run("build", "--dir", str(ws), "--encoding", "both", "--json")
            self.assertEqual(b.returncode, 0, b.stderr or b.stdout)
            self.assertEqual((fake_staging / "keep_me.txt").read_text(encoding="utf-8"), "user-staging")
            self.assertEqual((fake_prev / "keep_prev.txt").read_text(encoding="utf-8"), "user-prev")

            # Unmanaged deliverables directory must never be wiped
            ws2 = Path(tmp) / "unmanaged_ws"
            res = _run("init", "--title", "玩具进销存管理系统", "--out", str(ws2), "--with-sample", "--json")
            self.assertEqual(res.returncode, 0, res.stderr or res.stdout)
            deliv2 = ws2 / "交付成品"
            deliv2.mkdir()
            (deliv2 / "manual_notes.txt").write_text("do-not-delete", encoding="utf-8")
            b2 = _run("build", "--dir", str(ws2), "--encoding", "both", "--json")
            self.assertNotEqual(b2.returncode, 0)
            self.assertEqual((deliv2 / "manual_notes.txt").read_text(encoding="utf-8"), "do-not-delete")

    def test_issue09_practicum_cli_is_slim_and_safe(self) -> None:
        lines = PRACTICUM.read_text(encoding="utf-8").splitlines()
        self.assertLessEqual(len(lines), 600, f"practicum.py should be <= 600 lines, got {len(lines)}")
        builders_src = (SKILL_ROOT / "scripts" / "core" / "builders.py").read_text(encoding="utf-8")
        self.assertNotIn("require_marker=False", builders_src)
        self.assertNotIn(".staging_deliverables", builders_src)
        self.assertNotIn(".prev_deliverables", builders_src)


if __name__ == "__main__":
    unittest.main()
