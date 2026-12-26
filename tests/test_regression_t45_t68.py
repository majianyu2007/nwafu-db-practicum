#!/usr/bin/env python3
"""v1.2 Combined-Failure Regression Test Suite: T45 through T68.

Covers all 10 v1.2 work items across P0/P1/P2 (works both with and without Typst):
  - T45 (P0-01): User-modified ppt/defense.pptx with valid deck.json -> CONFLICT, preserved.
  - T46 (P0-02): User-modified deliverable in 交付成品/ -> CONFLICT, preserved, no staging left.
  - T47 (P0-02): Untracked file (notes.txt / 手工补充.txt) in 交付成品/ -> CONFLICT, preserved.
  - T48 (P0-02): Missing build_manifest.json with non-empty 交付成品/ -> CONFLICT, preserved.
  - T49 (P0-01): User-modified dd_tables.xlsx / diagram SVG / SQL dist -> CONFLICT, preserved.
  - T50 (P1-03): Unregistered diagrams/er/er_local_old.edx excluded by --only deliverables (no glob).
  - T51 (P1-04): Global E-R named 00_overview.json selected consistently across QA/build/delivery.
  - T52 (P1-04): Missing 交付成品/02-概念设计/全局E-R图.edx fails release completeness check.
  - T53 (P1-04): Explicit "role": "global" overrides er_global.json across QA/build/delivery.
  - T54 (P2-10): Dialogue style preserves exponentiation (2 ** 3, x**2) while stripping **bold**.
  - T55 (P2-10): Dialogue style preserves SQL subtraction (- discount) and negative numbers.
  - T56 (P2-10): Dialogue style preserves code blocks, confirm phase, and REPETITIVE_OPENING hint.
  - T57 (P1-05): Source modified mid-build -> SOURCE_CHANGED_DURING_BUILD, old outputs preserved.
  - T58 (P1-05): Source added mid-build (--only sql) -> SOURCE_CHANGED_DURING_BUILD, manifest untouched.
  - T59 (P1-06): Deleting PPT-referenced ppt/test.png -> check reports STALE / ARTIFACT-INPUT-MISSING.
  - T60 (P1-06): Replacing PPT-referenced ppt/test.png -> check reports STALE / ARTIFACT-INPUT-CHANGED.
  - T61 (P1-06): Modifying Typst sub-chapter report/chapters/ch1.typ -> STALE / ARTIFACT-INPUT-CHANGED.
  - T62 (P1-06): Deleting Typst-referenced report/figs/arch.png -> STALE / ARTIFACT-INPUT-MISSING.
  - T63 (P2-07): deck.json image object contract (contain/cover/alt + .assets/ hidden path).
  - T64 (P2-08): Hidden .ppt/ workspace directory works cleanly without lstrip("./") corruption.
  - T65 (P2-08): Hidden .assets/ directory preserved across deps extraction, build, and check.
  - T66 (P2-09): Unfilled template fields in PPT: low in draft, high blocker in release.
  - T67 (P2-09): Unfilled template fields in report/**/*.typ block release; sample_toy is clean.
  - T68 (P2-09): --anonymous CLI flag and practicum.json anonymous_submission=true allow release check.
"""

from __future__ import annotations

import base64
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
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

SKILL_ROOT = Path(__file__).resolve().parent.parent
PRACTICUM = SKILL_ROOT / "scripts" / "practicum.py"
SCRIPTS_DIR = SKILL_ROOT / "scripts"

if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import practicum as practicum_mod  # noqa: E402
from chaoxing.dialogue_style import (  # noqa: E402
    check_student_chat_style,
    strip_markdown_for_chat,
)
from core.builders import (  # noqa: E402
    BUILD_MANIFEST_NAME,
    collect_src_hashes,
    load_practicum_manifest_strict,
)
from core.checks import (  # noqa: E402
    check_artifact_integrity_stage,
    check_freshness,
    check_ppt,
    check_release_completeness,
    scan_typst_unfilled_templates,
)
from core.lifecycle import (  # noqa: E402
    discover_diagram_specs,
    discover_global_er_spec,
    extract_ppt_image_deps,
    extract_typst_deps,
)
from core.manifest import build_artifact_entry, save_manifest_atomic  # noqa: E402
from core.status import Status  # noqa: E402
from core.workspace import normalize_rel_path  # noqa: E402

# Valid 1x1 PNG bytes (blue) and alternate 1x1 PNG bytes (red)
_PNG_BLUE = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPj/HwADBwIAMCbHYQAAAABJRU5ErkJggg=="
)
_PNG_RED = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)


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


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _snapshot_tree_hashes(directory: Path) -> dict[str, str]:
    snap: dict[str, str] = {}
    if not directory.is_dir():
        return snap
    for p in sorted(directory.rglob("*")):
        if p.is_file():
            snap[p.relative_to(directory).as_posix()] = _sha256_bytes(p.read_bytes())
    return snap


def _init_and_build_sample(ws: Path) -> None:
    r_init = _run_py(
        PRACTICUM, "init", "--title", "玩具进销存管理系统", "--out", str(ws), "--with-sample", "--json"
    )
    assert r_init.returncode == 0, f"init failed: {r_init.stdout}\n{r_init.stderr}"
    r_build = _run_py(PRACTICUM, "build", "--dir", str(ws), "--encoding", "both", "--json")
    assert r_build.returncode == 0, f"build failed: {r_build.stdout}\n{r_build.stderr}"


def _write_png_of_size(path: Path, width: int, height: int) -> None:
    """Write a minimal valid uncompressed PNG of the requested pixel dimensions (pure stdlib)."""
    import struct
    import zlib

    def _chunk(ctype: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(ctype + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + ctype + data + struct.pack(">I", crc)

    raw_rows = bytearray()
    for _ in range(height):
        raw_rows.append(0)
        raw_rows.extend(b"\x22\x66\xaa" * width)
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    png = b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", zlib.compress(bytes(raw_rows))) + _chunk(b"IEND", b"")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(png)


class TestRegressionT45ToT68(unittest.TestCase):
    # T45 (P0-01): User-modified ppt/defense.pptx with valid deck.json -> CONFLICT, preserved
    def test_t45_user_modified_pptx_never_overwritten(self) -> None:
        with tempfile.TemporaryDirectory(prefix="reg_t45_") as tmp:
            ws = Path(tmp) / "ws"
            _init_and_build_sample(ws)
            pptx_path = ws / "ppt" / "defense.pptx"
            deliv_before = _snapshot_tree_hashes(ws / "交付成品")

            custom_bytes = pptx_path.read_bytes() + b"\nUSER-PPTX-EDIT"
            pptx_path.write_bytes(custom_bytes)
            expected_sha = _sha256_bytes(custom_bytes)

            r_ppt = _run_py(PRACTICUM, "build", "--dir", str(ws), "--only", "ppt", "--json")
            self.assertNotEqual(r_ppt.returncode, 0)
            payload = json.loads(r_ppt.stdout)
            self.assertEqual(payload["status"], "CONFLICT")
            self.assertEqual(_sha256_bytes(pptx_path.read_bytes()), expected_sha)

            r_all = _run_py(PRACTICUM, "build", "--dir", str(ws), "--encoding", "both", "--json")
            self.assertNotEqual(r_all.returncode, 0)
            self.assertEqual(_sha256_bytes(pptx_path.read_bytes()), expected_sha)
            self.assertEqual(_snapshot_tree_hashes(ws / "交付成品"), deliv_before)

    # T46 (P0-02): User-modified deliverable in 交付成品/ -> CONFLICT, preserved
    def test_t46_modified_deliverable_blocks_replace(self) -> None:
        with tempfile.TemporaryDirectory(prefix="reg_t46_") as tmp:
            ws = Path(tmp) / "ws"
            _init_and_build_sample(ws)
            deliv_pptx = ws / "交付成品" / "04-论文与汇报" / "答辩PPT.pptx"
            self.assertTrue(deliv_pptx.is_file())
            custom_bytes = deliv_pptx.read_bytes() + b"USER-MODIFIED-DELIV"
            deliv_pptx.write_bytes(custom_bytes)
            deliv_before = _snapshot_tree_hashes(ws / "交付成品")

            r_build = _run_py(PRACTICUM, "build", "--dir", str(ws), "--encoding", "both", "--json")
            self.assertNotEqual(r_build.returncode, 0)
            payload = json.loads(r_build.stdout)
            self.assertEqual(payload["status"], "CONFLICT")
            self.assertEqual(_snapshot_tree_hashes(ws / "交付成品"), deliv_before)
            self.assertFalse(list(ws.glob(".staging_*")))

    # T47 (P0-02): Untracked file (notes.txt / 手工补充.txt) in 交付成品/ -> CONFLICT, preserved
    def test_t47_untracked_file_in_deliverables_blocks_replace(self) -> None:
        with tempfile.TemporaryDirectory(prefix="reg_t47_") as tmp:
            ws = Path(tmp) / "ws"
            _init_and_build_sample(ws)
            notes_en = ws / "交付成品" / "notes.txt"
            notes_zh = ws / "交付成品" / "手工补充.txt"
            notes_en.write_text("personal reminder", encoding="utf-8")
            notes_zh.write_text("答辩前手工补充说明", encoding="utf-8")
            deliv_before = _snapshot_tree_hashes(ws / "交付成品")

            r_build = _run_py(PRACTICUM, "build", "--dir", str(ws), "--encoding", "both", "--json")
            self.assertNotEqual(r_build.returncode, 0)
            payload = json.loads(r_build.stdout)
            self.assertEqual(payload["status"], "CONFLICT")
            self.assertEqual(_snapshot_tree_hashes(ws / "交付成品"), deliv_before)
            self.assertEqual(notes_zh.read_text(encoding="utf-8"), "答辩前手工补充说明")
            self.assertFalse(list(ws.glob(".staging_*")))

    # T48 (P0-02): Missing build_manifest.json with non-empty 交付成品/ -> CONFLICT, preserved
    def test_t48_missing_manifest_blocks_deliverables_replace(self) -> None:
        with tempfile.TemporaryDirectory(prefix="reg_t48_") as tmp:
            ws = Path(tmp) / "ws"
            _init_and_build_sample(ws)
            deliv_before = _snapshot_tree_hashes(ws / "交付成品")
            (ws / BUILD_MANIFEST_NAME).unlink()

            r_build = _run_py(PRACTICUM, "build", "--dir", str(ws), "--encoding", "both", "--json")
            self.assertNotEqual(r_build.returncode, 0)
            payload = json.loads(r_build.stdout)
            self.assertEqual(payload["status"], "CONFLICT")
            self.assertEqual(_snapshot_tree_hashes(ws / "交付成品"), deliv_before)
            self.assertFalse(list(ws.glob(".staging_*")))

    # T49 (P0-01): User-modified dd_tables.xlsx / diagram SVG / SQL dist -> CONFLICT, preserved
    def test_t49_all_generators_protect_user_modified_outputs(self) -> None:
        with tempfile.TemporaryDirectory(prefix="reg_t49_") as tmp:
            ws = Path(tmp) / "ws"
            _init_and_build_sample(ws)

            # 1. Modified dd_tables.xlsx
            dd_xlsx = ws / "report" / "tables" / "dd_tables.xlsx"
            dd_custom = dd_xlsx.read_bytes() + b"USER-XLSX"
            dd_xlsx.write_bytes(dd_custom)
            r_tbl = _run_py(PRACTICUM, "build", "--dir", str(ws), "--only", "tables", "--json")
            self.assertNotEqual(r_tbl.returncode, 0)
            self.assertEqual(json.loads(r_tbl.stdout)["status"], "CONFLICT")
            self.assertEqual(dd_xlsx.read_bytes(), dd_custom)

            # 2. Modified diagram SVG
            er_svg = ws / "diagrams" / "er" / "er_global.svg"
            svg_custom = er_svg.read_text(encoding="utf-8") + "\n<!-- USER EDIT -->\n"
            er_svg.write_text(svg_custom, encoding="utf-8")
            r_diag = _run_py(PRACTICUM, "build", "--dir", str(ws), "--only", "diagrams", "--json")
            self.assertNotEqual(r_diag.returncode, 0)
            self.assertEqual(json.loads(r_diag.stdout)["status"], "CONFLICT")
            self.assertEqual(er_svg.read_text(encoding="utf-8"), svg_custom)

            # 3. Modified SQL dist file
            sql_file = ws / "sql" / "dist" / "UTF8" / "01_schema.sql"
            sql_custom = sql_file.read_text(encoding="utf-8") + "\n-- USER SQL EDIT\n"
            sql_file.write_text(sql_custom, encoding="utf-8")
            r_sql = _run_py(PRACTICUM, "build", "--dir", str(ws), "--only", "sql", "--json")
            self.assertNotEqual(r_sql.returncode, 0)
            self.assertEqual(json.loads(r_sql.stdout)["status"], "CONFLICT")
            self.assertEqual(sql_file.read_text(encoding="utf-8"), sql_custom)

    # T50 (P1-03): Unregistered diagrams/er/er_local_old.edx never enters 交付成品/02-概念设计/
    def test_t50_no_glob_unregistered_er_local_old(self) -> None:
        with tempfile.TemporaryDirectory(prefix="reg_t50_") as tmp:
            ws = Path(tmp) / "ws"
            _init_and_build_sample(ws)
            stray = ws / "diagrams" / "er" / "er_local_old.edx"
            stray.write_bytes(b"STRAY-OLD-LOCAL-EDX")

            r_deliv = _run_py(PRACTICUM, "build", "--dir", str(ws), "--only", "deliverables", "--json")
            self.assertEqual(r_deliv.returncode, 0, f"{r_deliv.stdout}\n{r_deliv.stderr}")
            self.assertFalse((ws / "交付成品" / "02-概念设计" / "分E-R图_old.edx").exists())
            self.assertTrue(stray.is_file())

    # T51 (P1-04): Global E-R named 00_overview.json selected consistently across QA/build/delivery
    def test_t51_global_er_00_overview_consistency(self) -> None:
        with tempfile.TemporaryDirectory(prefix="reg_t51_") as tmp:
            ws = Path(tmp) / "ws"
            _run_py(PRACTICUM, "init", "--title", "玩具进销存管理系统", "--out", str(ws), "--with-sample", "--json")
            old_global = ws / "specs" / "er" / "er_global.json"
            overview = ws / "specs" / "er" / "00_overview.json"
            old_global.rename(overview)

            manifest, _ = load_practicum_manifest_strict(ws)
            diag_specs = discover_diagram_specs(ws, manifest["paths"])
            sel = discover_global_er_spec(ws, diag_specs.er)
            self.assertEqual(sel.rel_path, "specs/er/00_overview.json")

            r_build = _run_py(PRACTICUM, "build", "--dir", str(ws), "--encoding", "both", "--json")
            self.assertEqual(r_build.returncode, 0, f"{r_build.stdout}\n{r_build.stderr}")
            built_edx = ws / "diagrams" / "er" / "00_overview.edx"
            deliv_global = ws / "交付成品" / "02-概念设计" / "全局E-R图.edx"
            self.assertTrue(built_edx.is_file())
            self.assertTrue(deliv_global.is_file())
            self.assertEqual(_sha256_bytes(built_edx.read_bytes()), _sha256_bytes(deliv_global.read_bytes()))

            r_check = _run_py(PRACTICUM, "check", "--dir", str(ws), "--profile", "draft", "--json")
            data = json.loads(r_check.stdout)
            qa_stage = next(s for s in data["stages"] if s["stage"] == "qa")
            self.assertEqual(qa_stage["status"], "PASS", qa_stage)

    # T52 (P1-04): Missing 交付成品/02-概念设计/全局E-R图.edx fails release completeness check
    def test_t52_missing_global_er_deliverable_fails_release(self) -> None:
        with tempfile.TemporaryDirectory(prefix="reg_t52_") as tmp:
            ws = Path(tmp) / "ws"
            _init_and_build_sample(ws)
            (ws / "交付成品" / "02-概念设计" / "全局E-R图.edx").unlink()

            manifest, manifest_res = load_practicum_manifest_strict(ws)
            rel_stage = check_release_completeness(
                ws,
                manifest["paths"],
                manifest_res,
                {"stage": "qa", "status": "PASS", "details": {"dfd_levels": [0, 1, 2]}},
                anonymous=False,
            )
            self.assertNotEqual(rel_stage["status"], "PASS")
            missing = (rel_stage.get("details") or {}).get("missing") or []
            self.assertTrue(any("全局E-R图.edx" in m for m in missing), missing)

    # T53 (P1-04): Explicit "role": "global" overrides er_global.json across QA/build/delivery
    def test_t53_explicit_role_global_overrides_filename(self) -> None:
        with tempfile.TemporaryDirectory(prefix="reg_t53_") as tmp:
            ws = Path(tmp) / "ws"
            _run_py(PRACTICUM, "init", "--title", "玩具进销存管理系统", "--out", str(ws), "--with-sample", "--json")
            er_global = ws / "specs" / "er" / "er_global.json"
            data = json.loads(er_global.read_text(encoding="utf-8"))
            data["role"] = "global"
            main_model = ws / "specs" / "er" / "main_model.json"
            main_model.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

            # Demote er_global.json so main_model.json must win by role
            demoted = json.loads(er_global.read_text(encoding="utf-8"))
            demoted["role"] = "local"
            er_global.write_text(json.dumps(demoted, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

            manifest, _ = load_practicum_manifest_strict(ws)
            sel = discover_global_er_spec(ws, discover_diagram_specs(ws, manifest["paths"]).er)
            self.assertEqual(sel.rel_path, "specs/er/main_model.json")

            r_build = _run_py(PRACTICUM, "build", "--dir", str(ws), "--encoding", "both", "--json")
            self.assertEqual(r_build.returncode, 0, f"{r_build.stdout}\n{r_build.stderr}")
            self.assertEqual(
                _sha256_bytes((ws / "diagrams" / "er" / "main_model.edx").read_bytes()),
                _sha256_bytes((ws / "交付成品" / "02-概念设计" / "全局E-R图.edx").read_bytes()),
            )

    # T54 (P2-10): Dialogue style preserves exponentiation while stripping paired **bold**
    def test_t54_dialogue_style_preserves_exponentiation(self) -> None:
        raw = "请计算 **重要结论**，注意 `2 ** 3` 和表达式 2 ** 3 以及 x**2 的区别。"
        cleaned = strip_markdown_for_chat(raw)
        self.assertIn("重要结论", cleaned)
        self.assertNotIn("**重要结论**", cleaned)
        self.assertIn("2 ** 3", cleaned)
        self.assertIn("x**2", cleaned)

    # T55 (P2-10): Dialogue style preserves SQL subtraction and negative numbers
    def test_t55_dialogue_style_preserves_sql_minus_and_negatives(self) -> None:
        raw = "- 普通列表项\n- 100 + 30 = -70\nSELECT amount\n- discount AS total FROM orders;"
        cleaned = strip_markdown_for_chat(raw)
        self.assertNotIn("- 普通列表项", cleaned)
        self.assertIn("普通列表项", cleaned)
        self.assertIn("- 100 + 30 = -70", cleaned)
        self.assertIn("- discount AS total FROM orders;", cleaned)

    # T56 (P2-10): Code block preservation, confirm phase, and REPETITIVE_OPENING hint
    def test_t56_dialogue_style_code_fence_confirm_and_repetition(self) -> None:
        raw = "这里有个样例：\n```sql\n-- 保持原样\nSELECT * FROM Toy WHERE StockQty > 0;\n- col\n```"
        cleaned = strip_markdown_for_chat(raw)
        self.assertNotIn("```", cleaned)
        self.assertIn("SELECT * FROM Toy WHERE StockQty > 0;", cleaned)
        self.assertIn("- col", cleaned)

        ok_confirm = check_student_chat_style("好的，这个字段设计没问题。", phase="confirm")
        self.assertTrue(ok_confirm["ok"], ok_confirm)

        rep = check_student_chat_style(
            "我们先看这个表的主键设计，例如 Toy 表用 ToyNo。你觉得这样合理吗？",
            recent_turns=["我们先看这个表的字段类型。", "我们先看这个表的索引设计。"],
        )
        hint_codes = set(rep.get("hint_codes", []))
        self.assertIn("REPETITIVE_OPENING", hint_codes, rep)

    # T57 (P1-05): Source modified mid-build -> SOURCE_CHANGED_DURING_BUILD, previous outputs intact
    def test_t57_source_modified_during_full_build_aborts_commit(self) -> None:
        with tempfile.TemporaryDirectory(prefix="reg_t57_") as tmp:
            ws = Path(tmp) / "ws"
            _init_and_build_sample(ws)
            deliv_before = _snapshot_tree_hashes(ws / "交付成品")
            bm_before = (ws / BUILD_MANIFEST_NAME).read_text(encoding="utf-8")
            orig_build_tables = practicum_mod.build_tables

            def _tampering_build_tables(ws_dir: Path, paths: dict[str, str]):
                res = orig_build_tables(ws_dir, paths)
                dd_fp = ws_dir / paths["dd_file"]
                dd_data = json.loads(dd_fp.read_text(encoding="utf-8"))
                dd_data["data_items"][0]["remark"] = "concurrent edit"
                dd_fp.write_text(json.dumps(dd_data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
                return res

            buf = io.StringIO()
            with mock.patch.object(practicum_mod, "build_tables", side_effect=_tampering_build_tables):
                with redirect_stdout(buf):
                    rc = practicum_mod.main(["build", "--dir", str(ws), "--encoding", "both", "--json"])
            self.assertNotEqual(rc, 0)
            payload = json.loads(buf.getvalue())
            self.assertEqual(payload["status"], "CONFLICT")
            self.assertIn("SOURCE_CHANGED_DURING_BUILD", json.dumps(payload, ensure_ascii=False))
            self.assertEqual(_snapshot_tree_hashes(ws / "交付成品"), deliv_before)
            self.assertEqual((ws / BUILD_MANIFEST_NAME).read_text(encoding="utf-8"), bm_before)
            self.assertFalse(list(ws.glob(".staging_*")))

    # T58 (P1-05): Source added mid-build (--only sql) -> SOURCE_CHANGED_DURING_BUILD
    def test_t58_source_added_during_single_stage_build_aborts_manifest(self) -> None:
        with tempfile.TemporaryDirectory(prefix="reg_t58_") as tmp:
            ws = Path(tmp) / "ws"
            _init_and_build_sample(ws)
            bm_before = (ws / BUILD_MANIFEST_NAME).read_text(encoding="utf-8")
            orig_build_sql = practicum_mod.build_sql

            def _adding_build_sql(*args, **kwargs):
                res = orig_build_sql(*args, **kwargs)
                (ws / "sql" / "src" / "99_late.sql").write_text("SELECT 1 FROM DUAL;\n", encoding="utf-8")
                return res

            buf = io.StringIO()
            with mock.patch.object(practicum_mod, "build_sql", side_effect=_adding_build_sql):
                with redirect_stdout(buf):
                    rc = practicum_mod.main(["build", "--dir", str(ws), "--only", "sql", "--json"])
            self.assertNotEqual(rc, 0)
            payload = json.loads(buf.getvalue())
            self.assertEqual(payload["status"], "CONFLICT")
            self.assertIn("SOURCE_CHANGED_DURING_BUILD", json.dumps(payload, ensure_ascii=False))
            self.assertEqual((ws / BUILD_MANIFEST_NAME).read_text(encoding="utf-8"), bm_before)

    # T59 & T60 (P1-06): Deleting / replacing PPT-referenced ppt/test.png
    def _build_ws_with_ppt_image(self, ws: Path, img_rel: str = "ppt/test.png") -> None:
        _run_py(PRACTICUM, "init", "--title", "玩具进销存管理系统", "--out", str(ws), "--with-sample", "--json")
        img_path = ws / img_rel
        img_path.parent.mkdir(parents=True, exist_ok=True)
        img_path.write_bytes(_PNG_BLUE)
        deck_path = ws / "ppt" / "deck.json"
        deck = json.loads(deck_path.read_text(encoding="utf-8"))
        # Relative path from ppt/deck.json
        rel_from_deck = os.path.relpath(img_path, deck_path.parent).replace("\\", "/")
        deck["slides"][2]["image"] = rel_from_deck
        deck_path.write_text(json.dumps(deck, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        r_build = _run_py(PRACTICUM, "build", "--dir", str(ws), "--encoding", "both", "--json")
        self.assertEqual(r_build.returncode, 0, f"{r_build.stdout}\n{r_build.stderr}")

    def test_t59_delete_ppt_referenced_image_fails_check(self) -> None:
        with tempfile.TemporaryDirectory(prefix="reg_t59_") as tmp:
            ws = Path(tmp) / "ws"
            self._build_ws_with_ppt_image(ws, "ppt/test.png")
            (ws / "ppt" / "test.png").unlink()

            r_check = _run_py(PRACTICUM, "check", "--dir", str(ws), "--profile", "draft", "--strict", "--json")
            self.assertNotEqual(r_check.returncode, 0)
            out = r_check.stdout
            self.assertIn("STALE", out)
            self.assertIn("ARTIFACT-INPUT-MISSING", out)
            self.assertIn("ppt/test.png", out)

    def test_t60_replace_ppt_referenced_image_fails_check(self) -> None:
        with tempfile.TemporaryDirectory(prefix="reg_t60_") as tmp:
            ws = Path(tmp) / "ws"
            self._build_ws_with_ppt_image(ws, "ppt/test.png")
            (ws / "ppt" / "test.png").write_bytes(_PNG_RED)

            r_check = _run_py(PRACTICUM, "check", "--dir", str(ws), "--profile", "draft", "--strict", "--json")
            self.assertNotEqual(r_check.returncode, 0)
            out = r_check.stdout
            self.assertIn("STALE", out)
            self.assertIn("ARTIFACT-INPUT-CHANGED", out)
            self.assertIn("ppt/test.png", out)

    # T61 & T62 (P1-06): Typst sub-chapter & referenced image indirect deps (no Typst binary required)
    def _setup_typst_indirect_deps_ws(self, ws: Path) -> None:
        _run_py(PRACTICUM, "init", "--title", "玩具进销存管理系统", "--out", str(ws), "--with-sample", "--json")
        ch_dir = ws / "report" / "chapters"
        fig_dir = ws / "report" / "figs"
        ch_dir.mkdir(parents=True, exist_ok=True)
        fig_dir.mkdir(parents=True, exist_ok=True)
        ch1 = ch_dir / "ch1.typ"
        arch = fig_dir / "arch.png"
        ch1.write_text('= 第一章\n#image("../figs/arch.png")\n', encoding="utf-8")
        arch.write_bytes(_PNG_BLUE)
        report_typ = ws / "report" / "report.typ"
        report_typ.write_text(
            report_typ.read_text(encoding="utf-8") + '\n#include "chapters/ch1.typ"\n',
            encoding="utf-8",
        )
        # Write a synthetic PDF + valid build_manifest.json registering indirect inputs
        pdf_fp = ws / "report" / "report.pdf"
        pdf_fp.write_bytes(b"%PDF-1.4\n% synthetic\n%%EOF\n")
        manifest, _ = load_practicum_manifest_strict(ws)
        deps = extract_typst_deps(ws, report_typ)
        self.assertIn("report/chapters/ch1.typ", deps.deps)
        self.assertIn("report/figs/arch.png", deps.deps)
        src_hashes = collect_src_hashes(ws, manifest["paths"])
        self.assertIn("report/chapters/ch1.typ", src_hashes)
        self.assertIn("report/figs/arch.png", src_hashes)
        art = build_artifact_entry(
            ws,
            "report/report.pdf",
            stage="typst",
            producer="typst",
            inputs=["report/report.typ"] + deps.deps,
            origin="generated",
        )
        save_manifest_atomic(
            ws / BUILD_MANIFEST_NAME,
            {
                "schema_version": 1,
                "build_id": "test-typst-deps",
                "deliverables_dir": "交付成品",
                "encoding_mode": "both",
                "built_at": "2026-12-26T00:00:00Z",
                "service": "orcl",
                "dmp_file": "practicum_backup.dmp",
                "src_hashes": src_hashes,
                "dist_files": [art],
                "artifacts": [art],
            },
            validate=True,
        )

    def test_t61_modify_typst_subchapter_fails_check(self) -> None:
        with tempfile.TemporaryDirectory(prefix="reg_t61_") as tmp:
            ws = Path(tmp) / "ws"
            self._setup_typst_indirect_deps_ws(ws)
            manifest, _ = load_practicum_manifest_strict(ws)
            (ws / "report" / "chapters" / "ch1.typ").write_text(
                '= 第一章（已修改）\n#image("../figs/arch.png")\n', encoding="utf-8"
            )
            fresh = check_freshness(ws, manifest["paths"])
            integ = check_artifact_integrity_stage(ws, manifest["paths"], profile="draft", strict=True)
            self.assertEqual(fresh["status"], "STALE")
            self.assertEqual(integ["status"], "STALE")
            self.assertIn("ARTIFACT-INPUT-CHANGED", integ.get("output", ""))
            self.assertIn("report/chapters/ch1.typ", integ.get("output", ""))

    def test_t62_delete_typst_referenced_image_fails_check(self) -> None:
        with tempfile.TemporaryDirectory(prefix="reg_t62_") as tmp:
            ws = Path(tmp) / "ws"
            self._setup_typst_indirect_deps_ws(ws)
            manifest, _ = load_practicum_manifest_strict(ws)
            (ws / "report" / "figs" / "arch.png").unlink()
            fresh = check_freshness(ws, manifest["paths"])
            integ = check_artifact_integrity_stage(ws, manifest["paths"], profile="draft", strict=True)
            self.assertEqual(fresh["status"], "STALE")
            self.assertEqual(integ["status"], "STALE")
            self.assertIn("ARTIFACT-INPUT-MISSING", integ.get("output", ""))
            self.assertIn("report/figs/arch.png", integ.get("output", ""))

    # T63 (P2-07): deck.json image object contract (contain/cover/alt + .assets/)
    def test_t63_ppt_image_object_contract_cover_and_contain(self) -> None:
        with tempfile.TemporaryDirectory(prefix="reg_t63_") as tmp:
            t = Path(tmp)
            img = t / ".assets" / "wide.png"
            _write_png_of_size(img, 80, 20)
            spec = {
                "title": "图片契约测试",
                "expected_minutes": 1,
                "slides": [
                    {
                        "type": "two_col",
                        "kicker": "01 · 测试",
                        "title": "封面与包含裁剪测试",
                        "left_title": "说明",
                        "bullets": [{"lead": "裁剪模式", "text": "支持 cover 居中裁剪并保留 alt 文本。"}],
                        "image": {"path": ".assets/wide.png", "fit": "cover", "alt": "系统结构示意图"},
                        "seconds": 30,
                        "notes": "本页测试 cover 裁剪模式与 alt 文本写入。",
                    },
                    {
                        "type": "two_col",
                        "kicker": "02 · 测试",
                        "title": "完整显示模式测试",
                        "left_title": "说明",
                        "bullets": [{"lead": "包含模式", "text": "支持 contain 不裁剪显示图片。"}],
                        "image": {"path": ".assets/wide.png", "fit": "contain", "alt": "完整构架图"},
                        "seconds": 30,
                        "notes": "本页测试 contain 完整显示模式。",
                    },
                ],
            }
            spec_fp = t / "deck.json"
            out_pptx = t / "out.pptx"
            spec_fp.write_text(json.dumps(spec, ensure_ascii=False, indent=2), encoding="utf-8")
            r = _run_py(
                SKILL_ROOT / "scripts" / "ppt" / "build_pptx.py",
                "--spec",
                str(spec_fp),
                "--out",
                str(out_pptx),
                "--no-audit",
                "--json",
            )
            self.assertEqual(r.returncode, 0, f"{r.stdout}\n{r.stderr}")
            with zipfile.ZipFile(out_pptx, "r") as zf:
                s1 = zf.read("ppt/slides/slide1.xml").decode("utf-8")
                s2 = zf.read("ppt/slides/slide2.xml").decode("utf-8")
            self.assertIn("<a:srcRect", s1)
            self.assertIn("系统结构示意图", s1)
            self.assertNotIn("<a:srcRect", s2)
            self.assertIn("完整构架图", s2)

    # T64 (P2-08): Hidden .ppt/ workspace directory works cleanly without lstrip("./") corruption
    def test_t64_hidden_ppt_dir_build_and_check(self) -> None:
        with tempfile.TemporaryDirectory(prefix="reg_t64_") as tmp:
            ws = Path(tmp) / "ws"
            _run_py(PRACTICUM, "init", "--title", "玩具进销存管理系统", "--out", str(ws), "--with-sample", "--json")
            shutil.move(str(ws / "ppt"), str(ws / ".ppt"))
            pm_fp = ws / "practicum.json"
            pm = json.loads(pm_fp.read_text(encoding="utf-8"))
            pm["paths"]["ppt_dir"] = ".ppt"
            pm["paths"]["ppt_deck_file"] = ".ppt/deck.json"
            pm["paths"]["ppt_out_file"] = ".ppt/defense.pptx"
            pm_fp.write_text(json.dumps(pm, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

            r_build = _run_py(PRACTICUM, "build", "--dir", str(ws), "--encoding", "both", "--json")
            self.assertEqual(r_build.returncode, 0, f"{r_build.stdout}\n{r_build.stderr}")
            self.assertTrue((ws / ".ppt" / "defense.pptx").is_file())
            self.assertFalse((ws / "ppt").exists())
            bm = json.loads((ws / BUILD_MANIFEST_NAME).read_text(encoding="utf-8"))
            self.assertIn(".ppt/deck.json", bm["src_hashes"])
            self.assertNotIn("ppt/deck.json", bm["src_hashes"])

            r_check = _run_py(PRACTICUM, "check", "--dir", str(ws), "--profile", "draft", "--strict", "--json")
            data = json.loads(r_check.stdout)
            fresh = next(s for s in data["stages"] if s["stage"] == "freshness")
            integ = next(s for s in data["stages"] if s["stage"] == "artifact_integrity")
            self.assertEqual(fresh["status"], "PASS", fresh)
            self.assertEqual(integ["status"], "PASS", integ)

    # T65 (P2-08): Hidden .assets/ directory preserved across normalization, deps, build, and check
    def test_t65_hidden_assets_dir_preserved(self) -> None:
        self.assertEqual(normalize_rel_path("./.assets/er.png"), ".assets/er.png")
        with tempfile.TemporaryDirectory(prefix="reg_t65_") as tmp:
            ws = Path(tmp) / "ws"
            self._build_ws_with_ppt_image(ws, ".assets/chart.png")
            deps = extract_ppt_image_deps(ws, "ppt/deck.json")
            self.assertIn(".assets/chart.png", deps.deps)
            bm = json.loads((ws / BUILD_MANIFEST_NAME).read_text(encoding="utf-8"))
            self.assertIn(".assets/chart.png", bm["src_hashes"])
            self.assertNotIn("assets/chart.png", bm["src_hashes"])

    # T66 (P2-09): Unfilled template fields in PPT -> low in draft, high blocker in release
    def test_t66_ppt_unfilled_templates_draft_vs_release(self) -> None:
        with tempfile.TemporaryDirectory(prefix="reg_t66_") as tmp:
            ws = Path(tmp) / "ws"
            _run_py(PRACTICUM, "init", "--title", "玩具进销存管理系统", "--out", str(ws), "--with-sample", "--json")
            deck_fp = ws / "ppt" / "deck.json"
            deck = json.loads(deck_fp.read_text(encoding="utf-8"))
            deck["slides"][0]["meta"][0]["value"] = "姓名 · 班级 / 学号"
            deck["slides"][0]["meta"][1]["value"] = "教师姓名"
            deck_fp.write_text(json.dumps(deck, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

            r_build = _run_py(PRACTICUM, "build", "--dir", str(ws), "--only", "ppt", "--json")
            self.assertEqual(r_build.returncode, 0, f"{r_build.stdout}\n{r_build.stderr}")

            manifest, _ = load_practicum_manifest_strict(ws)
            draft_st = check_ppt(ws, manifest["paths"], manifest["ppt"], strict=False, profile="draft", anonymous=False)
            self.assertEqual(draft_st["status"], "PASS", draft_st)

            rel_st = check_ppt(ws, manifest["paths"], manifest["ppt"], strict=True, profile="release", anonymous=False)
            self.assertEqual(rel_st["status"], "FAIL", rel_st)
            self.assertIn("unfilled_template_field", rel_st.get("output", ""))

    # T67 (P2-09): Unfilled template fields in report/**/*.typ block release; sample_toy is clean
    def test_t67_report_unfilled_templates_block_release_and_sample_clean(self) -> None:
        sample_report = (SKILL_ROOT / "templates" / "sample_toy" / "report.typ").read_text(encoding="utf-8")
        sample_deck = (SKILL_ROOT / "templates" / "sample_toy" / "deck.json").read_text(encoding="utf-8")
        for token in ("姓名 · 班级 / 学号", "教师姓名", "{{", "202XXXXXXX"):
            self.assertNotIn(token, sample_report)
            self.assertNotIn(token, sample_deck)

        with tempfile.TemporaryDirectory(prefix="reg_t67_") as tmp:
            ws = Path(tmp) / "ws"
            _init_and_build_sample(ws)
            sub_dir = ws / "report" / "chapters"
            sub_dir.mkdir(parents=True, exist_ok=True)
            (sub_dir / "cover.typ").write_text(
                "作者：{{学生姓名}}  学号：202XXXXXXX\n// 注释里的 教师姓名 应忽略\n",
                encoding="utf-8",
            )
            # P2-07 (T79): referenced sub-chapter must be included by main report.typ
            main_typ = ws / "report" / "report.typ"
            main_typ.write_text(
                main_typ.read_text(encoding="utf-8") + '\n#include "chapters/cover.typ"\n',
                encoding="utf-8",
            )
            manifest, manifest_res = load_practicum_manifest_strict(ws)
            hits = scan_typst_unfilled_templates(ws, manifest["paths"])
            self.assertEqual(len(hits), 2, hits)

            rel_st = check_release_completeness(
                ws,
                manifest["paths"],
                manifest_res,
                {"stage": "qa", "status": "PASS", "details": {"dfd_levels": [0, 1, 2]}},
                anonymous=False,
            )
            self.assertEqual(rel_st["status"], "FAIL", rel_st)
            self.assertTrue((rel_st.get("details") or {}).get("unfilled_fields"))

    # T68 (P2-09): --anonymous flag and practicum.json anonymous_submission=true allow release check
    def test_t68_anonymous_submission_allows_placeholders(self) -> None:
        with tempfile.TemporaryDirectory(prefix="reg_t68_") as tmp:
            ws = Path(tmp) / "ws"
            _run_py(PRACTICUM, "init", "--title", "玩具进销存管理系统", "--out", str(ws), "--with-sample", "--json")
            deck_fp = ws / "ppt" / "deck.json"
            deck = json.loads(deck_fp.read_text(encoding="utf-8"))
            deck["slides"][0]["meta"][0]["value"] = "姓名 · 班级 / 学号"
            deck["slides"][0]["meta"][1]["value"] = "教师姓名"
            deck_fp.write_text(json.dumps(deck, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            (ws / "report" / "report.typ").write_text(
                (ws / "report" / "report.typ").read_text(encoding="utf-8") + "\n作者：姓名 · 班级 / 学号\n",
                encoding="utf-8",
            )
            r_build = _run_py(PRACTICUM, "build", "--dir", str(ws), "--encoding", "both", "--json")
            self.assertEqual(r_build.returncode, 0, f"{r_build.stdout}\n{r_build.stderr}")

            # 1. CLI --anonymous suppresses PPT unfilled_template_field failure
            r_cli = _run_py(PRACTICUM, "check", "--dir", str(ws), "--profile", "release", "--anonymous", "--json")
            cli_data = json.loads(r_cli.stdout)
            ppt_st = next(s for s in cli_data["stages"] if s["stage"] == "ppt")
            rel_st = next(s for s in cli_data["stages"] if s["stage"] == "release")
            self.assertEqual(ppt_st["status"], "PASS", ppt_st)
            self.assertEqual((rel_st.get("details") or {}).get("unfilled_fields"), [])

            # 2. Legacy practicum.json anonymous_submission=true works when submission.mode is unset
            pm_fp = ws / "practicum.json"
            pm = json.loads(pm_fp.read_text(encoding="utf-8"))
            pm.pop("submission", None)
            pm["anonymous_submission"] = True
            pm_fp.write_text(json.dumps(pm, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            r_cfg = _run_py(PRACTICUM, "check", "--dir", str(ws), "--profile", "release", "--json")
            cfg_data = json.loads(r_cfg.stdout)
            ppt_st2 = next(s for s in cfg_data["stages"] if s["stage"] == "ppt")
            rel_st2 = next(s for s in cfg_data["stages"] if s["stage"] == "release")
            self.assertEqual(ppt_st2["status"], "PASS", ppt_st2)
            self.assertEqual((rel_st2.get("details") or {}).get("unfilled_fields"), [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
