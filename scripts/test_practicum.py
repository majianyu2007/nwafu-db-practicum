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

            # 3. Unified check --profile release --strict (JSON & human)
            check_json = _run("check", "--dir", str(ws), "--profile", "release", "--strict", "--json")
            self.assertEqual(check_json.returncode, 0, check_json.stderr or check_json.stdout)
            check_data = json.loads(check_json.stdout)
            self.assertTrue(check_data["ok"], json.dumps(check_data, ensure_ascii=False, indent=2))
            chk_map = {s["stage"]: s["status"] for s in check_data["stages"]}
            for stage in ("qa", "oracle", "ppt", "freshness", "release"):
                self.assertEqual(chk_map.get(stage), "PASS", f"Check {stage} not PASS: {check_data}")

            check_human = _run("check", "--dir", str(ws), "--profile", "release", "--strict")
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
            (ws / "report" / "report.pdf").write_bytes(b"blank-starter-report")
            (ws / "report" / "toy_report.pdf").write_bytes(b"real-course-report-content")
            (ws / "ppt" / "slides.pdf").write_bytes(b"blank-starter-slides")
            (ws / "ppt" / "toy_slides.pdf").write_bytes(b"real-defense-slides-content")

            deliv = ws / "交付成品"
            (deliv / "01-需求分析" / "stale.tmp").write_text("old", encoding="utf-8")
            (deliv / "04-论文与汇报" / "report.pdf").write_bytes(b"old-dup")
            (deliv / "04-论文与汇报" / "slides.pdf").write_bytes(b"old-dup")

            diag_res = _run("build", "--dir", str(ws), "--only", "diagrams", "--json")
            self.assertEqual(diag_res.returncode, 0, diag_res.stderr or diag_res.stdout)
            self.assertFalse(stale_dfd.exists())
            self.assertTrue((ws / "diagrams" / "dfd" / "dfd_all_tabs.edx").is_file())
            self.assertTrue((ws / "diagrams" / "dfd" / "dfd_l0.svg").is_file())

            deliv_res = _run("build", "--dir", str(ws), "--only", "deliverables", "--json")
            self.assertEqual(deliv_res.returncode, 0, deliv_res.stderr or deliv_res.stdout)
            deliv_stage = json.loads(deliv_res.stdout)["stages"][0]
            self.assertFalse((deliv / "01-需求分析" / "stale.tmp").exists())
            self.assertFalse((deliv / "04-论文与汇报" / "report.pdf").exists())
            self.assertFalse((deliv / "04-论文与汇报" / "slides.pdf").exists())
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

            (ws / "ppt" / "defense.pptx").unlink()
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

            # First build diagrams + report
            b1 = _run("build", "--dir", str(ws), "--only", "diagrams", "--json")
            self.assertEqual(b1.returncode, 0, b1.stderr or b1.stdout)
            tfd_src = next((ws / "diagrams" / "tfd").glob("tfd_*.svg"))
            dfd_src = ws / "diagrams" / "dfd" / "dfd_l0.svg"
            er_src = ws / "diagrams" / "er" / "er_global.svg"
            self.assertTrue(tfd_src.is_file())
            self.assertTrue(dfd_src.is_file())
            self.assertTrue(er_src.is_file())

            # Seed report/assets with stale short-name TFD and exact-name DFD/ER SVGs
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

            # Build typst stage (or full build) must auto-sync report/assets/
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

            b1 = _run("build", "--dir", str(ws), "--only", "diagrams", "--json")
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


if __name__ == "__main__":
    unittest.main()
