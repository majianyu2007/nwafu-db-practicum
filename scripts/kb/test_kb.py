#!/usr/bin/env python3
"""Automated test suite for scripts/kb/search_kb.py."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().with_name("search_kb.py")
DEFAULT_ROOT = Path(__file__).resolve().parents[2]


def detect_repo_root() -> Path:
    if (DEFAULT_ROOT / "references" / "practicum-requirements").is_dir():
        return DEFAULT_ROOT
    env_root = os.environ.get("NWAFU_KB_ROOT")
    if env_root:
        return Path(env_root).resolve()
    raise RuntimeError("Cannot locate repo root containing references/practicum-requirements.")


class TestSearchKB(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.root = detect_repo_root()
        cls.tmpdir = tempfile.TemporaryDirectory(prefix="nwafu-kb-test-")
        cls.index_path = Path(cls.tmpdir.name) / "kb-index.json"

    @classmethod
    def tearDownClass(cls) -> None:
        cls.tmpdir.cleanup()

    def _run(self, *args: str) -> subprocess.CompletedProcess[str]:
        env = os.environ.copy()
        env["NWAFU_KB_ROOT"] = str(self.root)
        env["NWAFU_KB_INDEX"] = str(self.index_path)
        return subprocess.run(
            [sys.executable, "-B", str(SCRIPT), *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            check=False,
        )

    def test_01_rebuild_and_cache_hit(self) -> None:
        res1 = self._run("--stats", "--rebuild", "--json")
        self.assertEqual(res1.returncode, 0, res1.stderr)
        st1 = json.loads(res1.stdout)
        self.assertFalse(st1["cache_hit"])
        self.assertGreater(st1["total_files"], 40)
        self.assertGreater(st1["total_chunks"], 500)
        self.assertGreater(st1["tier_chunks"].get("p0", 0), 20)
        self.assertGreater(st1["tier_chunks"].get("p1", 0), 100)
        self.assertGreater(st1["tier_chunks"].get("p2", 0), 300)
        self.assertGreater(st1["tier_chunks"].get("ops", 0), 20)
        self.assertLess(st1["build_ms"], 5000.0)
        self.assertTrue(self.index_path.is_file())

        res2 = self._run("--stats", "--json")
        self.assertEqual(res2.returncode, 0, res2.stderr)
        st2 = json.loads(res2.stdout)
        self.assertTrue(st2["cache_hit"])

    def test_02_core_practicum_queries(self) -> None:
        cases = [
            ("DFD 父子平衡", ("p0", "p1", "p2"), ("官方", "实训规范", "平衡")),
            ("3NF 传递依赖", ("p0", "p1", "p2"), ("3NF", "第三范式", "传递")),
            ("ORA-04091 触发器", ("p1", "p0", "p2"), ("ORA-04091", "04091", "触发器")),
            ("exp imp 导入导出", ("p0",), ("oracle-import-export", "导出", "exp")),
            ("exp imp 转储 备份 恢复", ("p0",), ("oracle-import-export",)),
            ("P0 动词 业务流程图 TFD", ("p0",), ("practicum-videos", "动词", "TFD")),
            ("10-20 行 真实数据", ("p0",), ("practicum-requirements", "10", "20")),
        ]
        max_chars = 360
        for query, expected_tiers, keywords in cases:
            with self.subTest(query=query):
                res = self._run(query, "--top", "5", "--max-chars", str(max_chars), "--json")
                self.assertEqual(res.returncode, 0, res.stderr)
                payload = json.loads(res.stdout)
                hits = payload["hits"]
                self.assertGreaterEqual(len(hits), 1, f"No hits for {query}")
                top1 = hits[0]
                self.assertIn(top1["tier"], expected_tiers, f"Unexpected top1 tier for {query}: {top1}")
                haystack = f"{top1['citation']} {top1['snippet']} {top1['source_path']}"
                self.assertTrue(
                    any(k.lower() in haystack.lower() for k in keywords),
                    f"Top1 did not match expected keywords {keywords} for {query}: {top1}",
                )
                for h in hits:
                    self.assertLessEqual(len(h["snippet"]), max_chars, f"Snippet exceeded budget: {h}")
                    self.assertTrue(h["citation"].strip())
                    self.assertFalse(h["source_path"].startswith("/"))
                    self.assertIn("#L", h["citation"])
                    target = self.root / h["source_path"]
                    self.assertTrue(target.is_file(), f"Missing source_path: {target}")
                    total_lines = len(target.read_text(encoding="utf-8", errors="replace").splitlines())
                    self.assertGreaterEqual(h["line_start"], 1)
                    self.assertLessEqual(h["line_end"], total_lines)
                    self.assertLessEqual(h["line_start"], h["line_end"])

    def test_03_tier_filter_and_include_ops(self) -> None:
        tb = self._run("无损连接", "--tier", "textbook", "--top", "3", "--json")
        self.assertEqual(tb.returncode, 0, tb.stderr)
        tb_hits = json.loads(tb.stdout)["hits"]
        self.assertGreaterEqual(len(tb_hits), 1)
        self.assertTrue(all(h["tier"] == "p2" for h in tb_hits))
        self.assertTrue(any(h["book_page"] for h in tb_hits))
        self.assertTrue(any("《数据库系统概论（第6版）》" in h["citation"] for h in tb_hits))

        ops_off = self._run("qu-ai-wei", "--top", "3", "--json")
        self.assertEqual(ops_off.returncode, 0, ops_off.stderr)
        self.assertTrue(all(h["tier"] != "ops" for h in json.loads(ops_off.stdout)["hits"]))

        ops_on = self._run("qu-ai-wei", "--include-ops", "--top", "3", "--json")
        self.assertEqual(ops_on.returncode, 0, ops_on.stderr)
        self.assertTrue(any(h["tier"] == "ops" for h in json.loads(ops_on.stdout)["hits"]))

    def test_04_expand_and_read_exact_lines(self) -> None:
        res = self._run("ORA-04091 触发器", "--top", "1", "--json")
        self.assertEqual(res.returncode, 0, res.stderr)
        hit = json.loads(res.stdout)["hits"][0]

        exp = self._run("--expand", hit["chunk_id"], "--json")
        self.assertEqual(exp.returncode, 0, exp.stderr)
        ep = json.loads(exp.stdout)
        self.assertEqual(ep["chunk_id"], hit["chunk_id"])
        self.assertEqual(ep["citation"], hit["citation"])
        self.assertTrue(ep["content"].strip())

        spec = f"{hit['source_path']}:L{hit['line_start']}-L{min(hit['line_end'], hit['line_start'] + 5)}"
        rd = self._run("--read", spec, "--json")
        self.assertEqual(rd.returncode, 0, rd.stderr)
        rp = json.loads(rd.stdout)
        self.assertEqual(rp["source_path"], hit["source_path"])
        self.assertIn(f"{hit['line_start']}: ", rp["content"])

        bad = self._run("--read", "../../etc/passwd:L1-L5")
        self.assertNotEqual(bad.returncode, 0)

    def test_05_text_output_compactness(self) -> None:
        res = self._run("DFD 父子平衡", "--top", "3", "--max-chars", "280")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("引用:", res.stdout)
        self.assertIn("摘录:", res.stdout)
        self.assertIn("最新通知为准", res.stdout)
        self.assertLess(len(res.stdout), 2200)

    def test_07_authority_metadata_and_notice(self) -> None:
        res = self._run("10-20 行 真实数据", "--top", "3", "--json")
        self.assertEqual(res.returncode, 0, res.stderr)
        payload = json.loads(res.stdout)
        self.assertIn("最新通知为准", payload.get("notice", ""))
        self.assertGreaterEqual(len(payload["hits"]), 1)
        for h in payload["hits"]:
            for key in ("source_type", "authority_tier", "scope", "updated_or_edition"):
                self.assertIn(key, h, f"Missing metadata field {key}: {h}")
                self.assertTrue(str(h[key]).strip(), f"Empty metadata field {key}: {h}")
        tb = self._run("第三范式", "--tier", "textbook", "--top", "1", "--json")
        tb_hit = json.loads(tb.stdout)["hits"][0]
        self.assertEqual(tb_hit["source_type"], "textbook")
        self.assertEqual(tb_hit["authority_tier"], "p2_textbook")
        self.assertEqual(tb_hit["updated_or_edition"], "第6版")

        help_res = self._run("--help")
        self.assertEqual(help_res.returncode, 0)
        self.assertIn("最新通知为准", help_res.stdout)

    def test_06_top_k_alias_and_default_max_chars(self) -> None:
        res = self._run("exp imp 转储 备份 恢复", "--top-k", "2", "--json")
        self.assertEqual(res.returncode, 0, res.stderr)
        payload = json.loads(res.stdout)
        self.assertEqual(payload["max_chars"], 700)
        self.assertLessEqual(len(payload["hits"]), 2)
        self.assertGreaterEqual(len(payload["hits"]), 1)
        self.assertIn("oracle-import-export.md", payload["hits"][0]["source_path"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
