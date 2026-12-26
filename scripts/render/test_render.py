#!/usr/bin/env python3
"""Self-test suite for the NWAFU SSOT Table Renderer (`scripts/render/render_tables.py`).

Tests:
  1. Rendering `scripts/qa/examples/valid_project/dd.json` + `relations.json` (both `.md` and `.typ`)
  2. Verifying 100% row/ID preservation across all 5 official DD tables and all relation tables
  3. Verifying official Chinese column headers in both Markdown and Typst outputs
  4. Stress fixture with 60 `DI-n` rows + tricky special characters (`_`, `<`, `>`, `$`, `|`, `#`, `*`, `~`, `@`, `//`, `[`, `]`, `` ` ``, `\\`, Chinese)
  5. Wrapping generated `.typ` fragments into a temp Typst wrapper document AND compiling with `--standalone-typst`
     via live `typst compile` -> exit 0, 0 errors, 0 warnings (cleaning up all temp files)
  6. Checking 2NF / 3NF / BCNF conformance summary rendering against `invalid_rel_2nf.json` and `invalid_rel_3nf.json`
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

RENDER_DIR = Path(__file__).resolve().parent
CLI = RENDER_DIR / "render_tables.py"
QA_EXAMPLES = RENDER_DIR.parent / "qa" / "examples"
VALID_DIR = QA_EXAMPLES / "valid_project"

OFFICIAL_XLSX_SHEET_NAMES = ["数据项", "数据结构", "数据流", "数据存储", "数据处理"]
OFFICIAL_XLSX_DI_HEADERS = [
    "数据项编号",
    "数据项名",
    "数据项含义",
    "与其它数据项关系",
    "类型",
    "长度",
    "取值范围",
]
REQUIRED_OOXML_PARTS = {
    "[Content_Types].xml",
    "_rels/.rels",
    "xl/workbook.xml",
    "xl/_rels/workbook.xml.rels",
    "xl/styles.xml",
    "xl/worksheets/sheet1.xml",
    "xl/worksheets/sheet2.xml",
    "xl/worksheets/sheet3.xml",
    "xl/worksheets/sheet4.xml",
    "xl/worksheets/sheet5.xml",
}
_SS_NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"

OFFICIAL_DD_HEADERS = [
    "数据项编号", "数据项名", "数据项含义", "与其它数据项关系", "类型", "长度", "取值范围",
    "数据结构编号", "数据结构名", "数据结构含义", "组成",
    "数据流编号", "数据流名称", "简述", "数据流来源", "数据流去向", "数据流组成", "数据流量", "高峰流量",
    "处理逻辑编号", "处理逻辑名称", "输入的数据流", "处理", "输出的数据流", "处理频率",
    "数据存储编号", "数据存储名称", "数据存储组成", "相关联的处理",
]

TYPST_WRAPPER_TEMPLATE = """\
#let platform = sys.inputs.at("platform", default: "macos")
#let fonts = (
  macos: (
    serif: ((name: "Times New Roman", covers: "latin-in-cjk"), "Songti SC", "STSong"),
    sans: ((name: "Times New Roman", covers: "latin-in-cjk"), "PingFang SC", "Heiti SC"),
    mono: ("Menlo", "DejaVu Sans Mono", "PingFang SC"),
  ),
  linux: (
    serif: ((name: "Liberation Serif", covers: "latin-in-cjk"), "Noto Serif CJK SC"),
    sans: ((name: "Liberation Sans", covers: "latin-in-cjk"), "Noto Sans CJK SC"),
    mono: ("DejaVu Sans Mono", "Noto Sans CJK SC"),
  ),
).at(platform, default: (
  serif: ((name: "Times New Roman", covers: "latin-in-cjk"), "Songti SC", "STSong"),
  sans: ((name: "Times New Roman", covers: "latin-in-cjk"), "PingFang SC", "Heiti SC"),
  mono: ("Menlo", "DejaVu Sans Mono", "PingFang SC"),
))

#set page(paper: "a4", margin: (top: 2.2cm, bottom: 2.2cm, left: 2.0cm, right: 2.0cm))
#set text(font: fonts.serif, size: 10.5pt, lang: "zh", region: "cn", cjk-latin-spacing: auto)
#set par(first-line-indent: (amount: 2em, all: true), justify: true)
#show raw: set text(font: fonts.mono, size: 0.92em, ligatures: false)

= SSOT 表格集成编译测试

#include "dd_tables.typ"
#include "schema_tables.typ"
"""


def _build_stress_dd(count: int = 60) -> dict:
    tricky_samples = [
        ("col_alpha_01", "含下划线_字段名", "a_b * c_d", "VARCHAR2", 64, "len>=1 && len<=64"),
        ("price$usd", "金额$符号与|竖线", "qty*unit$price | net", "NUMBER", "12,2", ">=0 && <999999"),
        ("tag<xml>", "尖括号<tag>与[方括号]", "a->b | c<=d", "VARCHAR2", 128, "非空|唯一"),
        ("expr#hash", "井号#波浪~艾特@", "http://example.com/a/*b*/c", "VARCHAR2", 255, "不含\\反斜杠"),
        ("tick`name", "反引号`与中文全角（括号）", "A\\B + C = D", "VARCHAR2", 80, "=固定值"),
        ("minus-lead", "-前缀短横线与+加号", "+10 | -5", "NUMBER", 10, "-100<=x<=100"),
    ]
    data_items = []
    for i in range(1, count + 1):
        base_name, base_meaning, base_rel, dtype, length, rng = tricky_samples[(i - 1) % len(tricky_samples)]
        data_items.append(
            {
                "id": f"DI-{i}",
                "name": f"{base_name}_{i}",
                "meaning": f"第{i}项：{base_meaning}",
                "relation": base_rel,
                "type": dtype,
                "length": length,
                "range": rng,
            }
        )
    return {
        "data_items": data_items,
        "data_structures": [
            {"id": "DS-1", "name": "Stress_Header", "meaning": "压力测试头 <A|B>", "composition": ["DI-1", "DI-2", "DI-3"]},
            {"id": "DS-2", "name": "Stress$Body", "meaning": "含#号与*号结构", "composition": ["DI-4", "DI-5", "DI-60"]},
        ],
        "data_flows": [
            {
                "id": "F1",
                "name": "入库|出库单",
                "description": "包含 <a&b> 与 $金额 的流量测试\n第二行说明",
                "source": "E1",
                "target": "P1.1",
                "composition": ["DS-1", "DS-2"],
                "volume": "100次/日",
                "peak_volume": "500次/日",
            },
            {
                "id": "F2",
                "name": "结果报表_v2",
                "description": "校验规则 >=0 且 <=100% | http://local/report",
                "source": "P1.1",
                "target": "S1",
                "composition": ["DI-1", "DI-60"],
                "volume": "50次/日",
                "peak_volume": "200次/日",
            },
        ],
        "processes": [
            {
                "id": "P1.1",
                "name": "压力_校验#1",
                "description": "执行表达式 a<b && c>d | e~f",
                "inputs": ["F1"],
                "logic": "1. 解析[字段]\n2. 计算 qty*price$10\n3. 写入存储S1",
                "outputs": ["F2"],
                "frequency": "100次/日",
            }
        ],
        "data_stores": [
            {
                "id": "S1",
                "name": "压力账目_表",
                "description": "存储含 # / $ / < / > / | 的汇总数据",
                "composition": ["DS-1", "DS-2"],
                "related_processes": ["P1.1"],
            }
        ],
    }


def _run_cli(args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(CLI), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )


def _assert_typst_compiles_cleanly(test: unittest.TestCase, typ_path: Path, pdf_path: Path) -> None:
    if shutil.which("typst") is None:
        test.skipTest("typst CLI not available on PATH")
    proc = subprocess.run(
        ["typst", "compile", str(typ_path), str(pdf_path)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    test.assertEqual(proc.returncode, 0, msg=f"typst compile failed:\nSTDOUT: {proc.stdout}\nSTDERR: {proc.stderr}")
    test.assertNotIn("warning:", proc.stderr.lower(), msg=f"Unexpected typst warning:\n{proc.stderr}")
    test.assertNotIn("error:", proc.stderr.lower(), msg=f"Unexpected typst error:\n{proc.stderr}")
    test.assertTrue(pdf_path.is_file() and pdf_path.stat().st_size > 1000, msg="Generated PDF is missing or empty")


def _read_xlsx_workbook(test: unittest.TestCase, xlsx_path: Path) -> dict[str, list[list[str]]]:
    """Validate OOXML ZIP structure, XML well-formedness, sheet names, and return cell grids."""
    test.assertTrue(xlsx_path.is_file() and xlsx_path.stat().st_size > 1000)
    test.assertTrue(zipfile.is_zipfile(xlsx_path), f"{xlsx_path} is not a valid ZIP/OOXML file")

    with zipfile.ZipFile(xlsx_path, "r") as zf:
        names = set(zf.namelist())
        missing = REQUIRED_OOXML_PARTS - names
        test.assertFalse(missing, f"Missing required OOXML parts: {missing}")

        parsed: dict[str, ET.Element] = {}
        for part in REQUIRED_OOXML_PARTS:
            raw = zf.read(part)
            test.assertNotIn(b"ns0:", raw, f"Unexpected ns0 prefix in {part}")
            parsed[part] = ET.fromstring(raw)

        wb_root = parsed["xl/workbook.xml"]
        sheet_els = wb_root.findall(f".//{_SS_NS}sheet")
        sheet_names = [el.attrib["name"] for el in sheet_els]
        test.assertEqual(sheet_names, OFFICIAL_XLSX_SHEET_NAMES)

        # Verify styles contain required fills and freeze pane exists on every worksheet
        styles_root = parsed["xl/styles.xml"]
        fills = styles_root.findall(f".//{_SS_NS}fills/{_SS_NS}fill")
        test.assertGreaterEqual(len(fills), 3)

        result: dict[str, list[list[str]]] = {}
        for idx, name in enumerate(sheet_names, start=1):
            ws = parsed[f"xl/worksheets/sheet{idx}.xml"]
            pane = ws.find(f".//{_SS_NS}pane")
            test.assertIsNotNone(pane, f"Missing freeze pane on sheet {name}")
            test.assertEqual(pane.attrib.get("ySplit"), "1")
            test.assertEqual(pane.attrib.get("state"), "frozen")
            test.assertIsNotNone(ws.find(f"{_SS_NS}autoFilter"), f"Missing autoFilter on sheet {name}")

            rows: list[list[str]] = []
            for row_el in ws.findall(f"{_SS_NS}sheetData/{_SS_NS}row"):
                cells: list[str] = []
                for c_el in row_el.findall(f"{_SS_NS}c"):
                    t_el = c_el.find(f"{_SS_NS}is/{_SS_NS}t")
                    cells.append("" if t_el is None or t_el.text is None else t_el.text)
                rows.append(cells)
            result[name] = rows
        return result


class TestRenderTables(unittest.TestCase):
    def test_valid_project_both_formats_and_typst_compile(self) -> None:
        dd_path = VALID_DIR / "dd.json"
        rel_path = VALID_DIR / "relations.json"
        dd = json.loads(dd_path.read_text(encoding="utf-8"))
        rels = json.loads(rel_path.read_text(encoding="utf-8"))["relations"]

        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / "out"
            proc = _run_cli(
                [
                    "--dd", str(dd_path),
                    "--relations", str(rel_path),
                    "--format", "both",
                    "--out-dir", str(out_dir),
                ]
            )
            self.assertEqual(proc.returncode, 0, msg=proc.stderr + proc.stdout)

            dd_md = (out_dir / "dd_tables.md").read_text(encoding="utf-8")
            dd_typ = (out_dir / "dd_tables.typ").read_text(encoding="utf-8")
            rel_md = (out_dir / "schema_tables.md").read_text(encoding="utf-8")
            rel_typ = (out_dir / "schema_tables.typ").read_text(encoding="utf-8")

            for content in (dd_md, dd_typ, rel_md, rel_typ):
                self.assertTrue(content.strip())

            # Official Chinese headers present in both outputs
            for hdr in OFFICIAL_DD_HEADERS:
                self.assertIn(hdr, dd_md)
                self.assertIn(hdr, dd_typ)

            # 100% ID preservation across all 5 DD tables
            for tbl_key in ("data_items", "data_structures", "data_flows", "processes", "data_stores"):
                for row in dd[tbl_key]:
                    self.assertIn(row["id"], dd_md)
                    self.assertIn(row["id"], dd_typ)

            # 100% relation & attribute preservation + DD-derived Oracle 19c type enrichment
            for rel in rels:
                self.assertIn(rel["name"], rel_md)
                self.assertIn(rel["name"], rel_typ)
                for attr in rel["attributes"]:
                    self.assertIn(attr, rel_md)
                    self.assertIn(attr, rel_typ)
            self.assertIn("VARCHAR2(8)", rel_md)
            self.assertIn("VARCHAR2(8)", rel_typ)
            self.assertNotIn("FK → Supplier(SupNo)、NOT NULL、UNIQUE", rel_md)
            self.assertIn("BCNF", rel_md)
            self.assertIn("BCNF", rel_typ)
            self.assertIn("table.header(repeat: true", dd_typ)
            self.assertIn("breakable: true", dd_typ)

            # Verify live Typst compilation via wrapper `#include`
            wrapper = out_dir / "wrapper.typ"
            wrapper.write_text(TYPST_WRAPPER_TEMPLATE, encoding="utf-8")
            _assert_typst_compiles_cleanly(self, wrapper, out_dir / "wrapper.pdf")

    def test_valid_project_standalone_typst_compiles(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / "standalone"
            proc = _run_cli(
                [
                    "--dd", str(VALID_DIR / "dd.json"),
                    "--relations", str(VALID_DIR / "relations.json"),
                    "--format", "typst",
                    "--standalone-typst",
                    "--out-dir", str(out_dir),
                ]
            )
            self.assertEqual(proc.returncode, 0, msg=proc.stderr + proc.stdout)
            self.assertFalse((out_dir / "dd_tables.md").exists())
            self.assertFalse((out_dir / "schema_tables.md").exists())
            _assert_typst_compiles_cleanly(self, out_dir / "dd_tables.typ", out_dir / "dd.pdf")
            _assert_typst_compiles_cleanly(self, out_dir / "schema_tables.typ", out_dir / "schema.pdf")

    def test_stress_60_di_items_special_chars_and_multipage_compile(self) -> None:
        stress_dd = _build_stress_dd(60)
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            dd_path = tmp_path / "stress_dd.json"
            dd_path.write_text(json.dumps(stress_dd, ensure_ascii=False, indent=2), encoding="utf-8")
            out_dir = tmp_path / "out"

            proc = _run_cli(
                [
                    "--dd", str(dd_path),
                    "--format", "both",
                    "--expand-refs",
                    "--out-dir", str(out_dir),
                ]
            )
            self.assertEqual(proc.returncode, 0, msg=proc.stderr + proc.stdout)

            dd_md = (out_dir / "dd_tables.md").read_text(encoding="utf-8")
            dd_typ = (out_dir / "dd_tables.typ").read_text(encoding="utf-8")

            # Verify all 60 DI IDs exist in both MD and Typst
            for i in range(1, 61):
                self.assertIn(f"DI-{i}", dd_md)
                self.assertIn(f"DI-{i}", dd_typ)

            # Verify Markdown pipe escaping (no unescaped `|` inside cell contents like `非空|唯一`)
            self.assertIn(r"非空\|唯一", dd_md)
            self.assertIn(r"入库\|出库单", dd_md)
            self.assertIn("<br>", dd_md)

            # Verify Typst escaping of tricky characters
            self.assertIn(r"\$", dd_typ)
            self.assertIn(r"\#", dd_typ)
            self.assertIn(r"\<", dd_typ)
            self.assertIn(r"\>", dd_typ)
            self.assertIn(r"\_", dd_typ)
            self.assertIn(r"\~", dd_typ)
            self.assertIn(r"\@", dd_typ)
            self.assertIn("#linebreak()", dd_typ)

            # Verify wrapper compile produces a clean multi-page PDF with 0 warnings
            wrapper = out_dir / "stress_wrapper.typ"
            wrapper.write_text(
                TYPST_WRAPPER_TEMPLATE.replace('#include "schema_tables.typ"\n', ""),
                encoding="utf-8",
            )
            pdf_path = out_dir / "stress.pdf"
            _assert_typst_compiles_cleanly(self, wrapper, pdf_path)

            if shutil.which("pdfinfo"):
                info = subprocess.run(
                    ["pdfinfo", str(pdf_path)],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    check=False,
                )
                if info.returncode == 0:
                    for line in info.stdout.splitlines():
                        if line.startswith("Pages:"):
                            pages = int(line.split(":", 1)[1].strip())
                            self.assertGreaterEqual(pages, 2, msg=f"Expected 60-row DI table to span >=2 pages, got {pages}")

    def test_nf_violations_and_column_specs_rendered(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out_2nf = Path(tmp) / "nf2"
            out_3nf = Path(tmp) / "nf3"
            out_custom = Path(tmp) / "custom"

            p2 = _run_cli(["--relations", str(QA_EXAMPLES / "invalid_rel_2nf.json"), "--format", "both", "--out-dir", str(out_2nf)])
            self.assertEqual(p2.returncode, 0, msg=p2.stderr + p2.stdout)
            self.assertIn("1NF", (out_2nf / "schema_tables.md").read_text(encoding="utf-8"))
            self.assertIn("违反 2NF", (out_2nf / "schema_tables.typ").read_text(encoding="utf-8"))

            p3 = _run_cli(["--relations", str(QA_EXAMPLES / "invalid_rel_3nf.json"), "--format", "both", "--out-dir", str(out_3nf)])
            self.assertEqual(p3.returncode, 0, msg=p3.stderr + p3.stdout)
            self.assertIn("2NF", (out_3nf / "schema_tables.md").read_text(encoding="utf-8"))
            self.assertIn("违反 3NF", (out_3nf / "schema_tables.typ").read_text(encoding="utf-8"))

            custom_rel = {
                "relations": [
                    {
                        "name": "Account",
                        "description": "账户信息表",
                        "attributes": ["AcctNo", "Owner", "Balance"],
                        "primary_key": ["AcctNo"],
                        "unique_keys": [["Owner"]],
                        "column_specs": {
                            "AcctNo": {"type": "CHAR", "length": 12, "description": "账户编号"},
                            "Owner": {"type": "VARCHAR2", "length": 60, "nullable": False, "description": "户主_姓名"},
                            "Balance": {"type": "NUMBER", "length": "14,2", "default": "0", "check": "Balance >= 0", "description": "余额($)"},
                        },
                        "functional_dependencies": [{"lhs": ["AcctNo"], "rhs": ["Owner", "Balance"]}, {"lhs": ["Owner"], "rhs": ["AcctNo"]}],
                    }
                ]
            }
            rel_file = Path(tmp) / "custom_rel.json"
            rel_file.write_text(json.dumps(custom_rel, ensure_ascii=False), encoding="utf-8")
            pc = _run_cli(["--relations", str(rel_file), "--format", "both", "--standalone-typst", "--out-dir", str(out_custom)])
            self.assertEqual(pc.returncode, 0, msg=pc.stderr + pc.stdout)
            md_txt = (out_custom / "schema_tables.md").read_text(encoding="utf-8")
            self.assertIn("CHAR(12)", md_txt)
            self.assertIn("NUMBER(14,2)", md_txt)
            self.assertIn("CHECK (Balance >= 0)", md_txt)
            self.assertIn("DEFAULT 0", md_txt)
            _assert_typst_compiles_cleanly(self, out_custom / "schema_tables.typ", out_custom / "custom.pdf")

    def test_valid_project_xlsx_and_all_formats(self) -> None:
        dd_path = VALID_DIR / "dd.json"
        rel_path = VALID_DIR / "relations.json"
        dd = json.loads(dd_path.read_text(encoding="utf-8"))

        with tempfile.TemporaryDirectory() as tmp:
            xlsx_dir = Path(tmp) / "xlsx_only"
            p_xlsx = _run_cli(["--dd", str(dd_path), "--format", "xlsx", "--out-dir", str(xlsx_dir)])
            self.assertEqual(p_xlsx.returncode, 0, msg=p_xlsx.stderr + p_xlsx.stdout)
            self.assertTrue((xlsx_dir / "dd_tables.xlsx").is_file())
            self.assertFalse((xlsx_dir / "dd_tables.md").exists())
            self.assertFalse((xlsx_dir / "dd_tables.typ").exists())

            sheets = _read_xlsx_workbook(self, xlsx_dir / "dd_tables.xlsx")
            self.assertEqual(sheets["数据项"][0], OFFICIAL_XLSX_DI_HEADERS)
            self.assertEqual(len(sheets["数据项"]) - 1, len(dd["data_items"]))
            self.assertEqual(len(sheets["数据结构"]) - 1, len(dd["data_structures"]))
            self.assertEqual(len(sheets["数据流"]) - 1, len(dd["data_flows"]))
            self.assertEqual(len(sheets["数据存储"]) - 1, len(dd["data_stores"]))
            self.assertEqual(len(sheets["数据处理"]) - 1, len(dd["processes"]))

            di_by_id = {r[0]: r for r in sheets["数据项"][1:]}
            self.assertEqual(di_by_id["DI-1"][3], "—")
            self.assertEqual(di_by_id["DI-1"][6], "非空唯一")
            self.assertEqual(di_by_id["DI-7"][3], "Qty*UnitPrice")

            # Verify --format xlsx without --dd fails cleanly
            p_err = _run_cli(["--relations", str(rel_path), "--format", "xlsx", "--out-dir", str(xlsx_dir)])
            self.assertNotEqual(p_err.returncode, 0)

            # Verify --format all emits Typst + MD + XLSX together
            all_dir = Path(tmp) / "all_out"
            p_all = _run_cli(
                [
                    "--dd", str(dd_path),
                    "--relations", str(rel_path),
                    "--format", "all",
                    "--out-dir", str(all_dir),
                ]
            )
            self.assertEqual(p_all.returncode, 0, msg=p_all.stderr + p_all.stdout)
            for fname in ("dd_tables.md", "dd_tables.typ", "dd_tables.xlsx", "schema_tables.md", "schema_tables.typ"):
                self.assertTrue((all_dir / fname).is_file(), f"Missing {fname} for --format all")
            _read_xlsx_workbook(self, all_dir / "dd_tables.xlsx")

    def test_stress_60_di_xlsx_xml_escaping_and_constraints(self) -> None:
        stress_dd = _build_stress_dd(60)
        # Inject tricky XML chars (&, <, >, ", ', newlines, illegal ctrl char, Chinese) and explicit constraints
        stress_dd["data_items"][0]["meaning"] = "供应商 & \"客户\" <tag> '单引号'\n第二行说明\x07"
        stress_dd["data_items"][0]["constraints"] = "主键; 唯一"
        stress_dd["data_items"][1]["nullable"] = False
        stress_dd["data_items"][1]["unique"] = True
        stress_dd["data_items"][2]["约束规则"] = ["非空", "FK -> Parent(ID)"]

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            dd_path = tmp_path / "stress_xml_dd.json"
            dd_path.write_text(json.dumps(stress_dd, ensure_ascii=False, indent=2), encoding="utf-8")
            out_dir = tmp_path / "out"

            proc = _run_cli(["--dd", str(dd_path), "--format", "xlsx", "--expand-refs", "--out-dir", str(out_dir)])
            self.assertEqual(proc.returncode, 0, msg=proc.stderr + proc.stdout)

            sheets = _read_xlsx_workbook(self, out_dir / "dd_tables.xlsx")
            di_rows = sheets["数据项"][1:]
            self.assertEqual(len(di_rows), 60)
            self.assertEqual(di_rows[0][0], "DI-1")
            self.assertEqual(di_rows[0][2], "供应商 & \"客户\" <tag> '单引号'\n第二行说明")
            self.assertIn("主键; 唯一", di_rows[0][3])
            self.assertIn("非空", di_rows[1][3])
            self.assertIn("唯一", di_rows[1][3])
            self.assertIn("FK -> Parent(ID)", di_rows[2][3])
            for i in range(1, 61):
                self.assertEqual(di_rows[i - 1][0], f"DI-{i}")
            # Verify --expand-refs propagated into data_flows composition column
            self.assertIn("DS-1（Stress_Header）", sheets["数据流"][1][5])
            self.assertIn("包含 <a&b> 与 $金额 的流量测试\n第二行说明", sheets["数据流"][1][2])

    def test_typst_soft_wrap_row_guard_sticky_caption_and_unified_constraints(self) -> None:
        dd = {
            "data_items": [
                {
                    "id": "DI-14",
                    "name": "ExpireDate",
                    "meaning": "到期时间",
                    "relation": "OpenDate+DurationDays",
                    "type": "DATE",
                    "length": "",
                    "range": ">=OpenDate",
                    "constraints": "非空",
                },
                {
                    "id": "DI-33",
                    "name": "CheckinResult",
                    "meaning": "签到核验结果",
                    "relation": "—",
                    "type": "VARCHAR2",
                    "length": 12,
                    "range": "通过/拒绝",
                    "约束规则": ["非空", "仅限枚举"],
                },
                {
                    "id": "DI-54",
                    "name": "ScheduleStatus",
                    "meaning": "排课状态",
                    "relation": "—",
                    "type": "VARCHAR2",
                    "length": 12,
                    "range": "开放/已满",
                    "nullable": False,
                    "unique": True,
                },
            ],
            "data_structures": [
                {"id": "DS-9", "name": "EquipmentRepairInfo", "meaning": "设备报修明细", "composition": ["DI-14", "DI-33"]},
            ],
            "data_flows": [
                {
                    "id": "F50",
                    "name": "课次签到通知",
                    "description": "同步开课信息",
                    "source": "P2.1",
                    "target": "P2.4",
                    "composition": ["DS-9"],
                    "volume": "20次/日",
                    "peak_volume": "60次/日",
                }
            ],
            "processes": [
                {
                    "id": "P2.1",
                    "name": "排课管理",
                    "description": "发布课表",
                    "inputs": ["F50"],
                    "logic": "校验冲突",
                    "outputs": ["F50"],
                    "frequency": "20次/日",
                }
            ],
            "data_stores": [
                {"id": "S1", "name": "课程排班存储", "description": "存储课表", "composition": ["DS-9"], "related_processes": ["P2.1"]},
            ],
        }
        relations = {
            "relations": [
                {
                    "name": "COURSE_SCHEDULE",
                    "description": "课程排班表",
                    "attributes": ["ScheduleNo", "CourseNo", "CoachNo", "ClassDate", "StartTime", "EndTime"],
                    "primary_key": ["ScheduleNo"],
                    "functional_dependencies": [
                        {"lhs": ["ScheduleNo"], "rhs": ["CourseNo", "CoachNo", "ClassDate", "StartTime", "EndTime"]},
                    ],
                },
                {
                    "name": "COURSE_BOOKING",
                    "description": "课程预约表",
                    "attributes": ["BookingNo", "MemberNo", "ScheduleNo", "OrderNo", "BookingStatus"],
                    "primary_key": ["BookingNo"],
                    "unique_keys": [["MemberNo", "ScheduleNo"]],
                    "functional_dependencies": [
                        {"lhs": ["BookingNo"], "rhs": ["MemberNo", "ScheduleNo", "OrderNo", "BookingStatus"]},
                        {"lhs": ["MemberNo", "ScheduleNo"], "rhs": ["BookingNo"]},
                    ],
                },
            ]
        }
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            dd_path = tmp_path / "dd.json"
            rel_path = tmp_path / "relations.json"
            dd_path.write_text(json.dumps(dd, ensure_ascii=False, indent=2), encoding="utf-8")
            rel_path.write_text(json.dumps(relations, ensure_ascii=False, indent=2), encoding="utf-8")
            out_dir = tmp_path / "out"

            proc = _run_cli(["--dd", str(dd_path), "--relations", str(rel_path), "--format", "all", "--out-dir", str(out_dir)])
            self.assertEqual(proc.returncode, 0, msg=proc.stderr + proc.stdout)

            dd_typ = (out_dir / "dd_tables.typ").read_text(encoding="utf-8")
            dd_md = (out_dir / "dd_tables.md").read_text(encoding="utf-8")
            rel_typ = (out_dir / "schema_tables.typ").read_text(encoding="utf-8")
            sheets = _read_xlsx_workbook(self, out_dir / "dd_tables.xlsx")

            # Typst soft-wrap helpers, per-row break guard, sticky caption, and small-table keep-together
            self.assertIn("#let _ssot-code(s)", rel_typ)
            self.assertIn('#_ssot-code("COURSE_SCHEDULE")', rel_typ)
            self.assertIn('#_ssot-code("COURSE_BOOKING")', rel_typ)
            self.assertIn("block(breakable: false, c)", rel_typ)
            self.assertIn("#show figure.caption: it => block(sticky: true, it)", rel_typ)
            self.assertIn("#show figure.where(kind: table): set block(breakable: false)", rel_typ)
            self.assertIn("OpenDate+#sym.zws;DurationDays", dd_typ)
            self.assertIn("通过/#sym.zws;拒绝", dd_typ)
            self.assertIn('#_ssot-code("EquipmentRepairInfo")', dd_typ)

            # Unified constraints/约束规则/relation handling across Typst, MD, and XLSX
            self.assertIn("OpenDate+DurationDays；非空", dd_md)
            self.assertIn("非空、仅限枚举", dd_md)
            self.assertIn("非空、唯一", dd_md)
            self.assertIn("非空、仅限枚举", dd_typ)
            di_by_id = {r[0]: r for r in sheets["数据项"][1:]}
            self.assertEqual(di_by_id["DI-14"][3], "OpenDate+DurationDays；非空")
            self.assertEqual(di_by_id["DI-33"][3], "非空、仅限枚举")
            self.assertEqual(di_by_id["DI-54"][3], "非空、唯一")

            # Live Typst compilation check with wrapper
            wrapper = out_dir / "regression_wrapper.typ"
            wrapper.write_text(TYPST_WRAPPER_TEMPLATE, encoding="utf-8")
            _assert_typst_compiles_cleanly(self, wrapper, out_dir / "regression.pdf")

    def test_dd_typst_column_widths_prevent_length_wrap(self) -> None:
        if str(RENDER_DIR) not in sys.path:
            sys.path.insert(0, str(RENDER_DIR))
        import render_tables as rt  # noqa: PLC0415

        by_key = {spec["key"]: spec for spec in rt.DD_TABLE_DEFS}

        def _fr(val: str) -> float:
            self.assertTrue(val.endswith("fr"), f"Expected fr unit, got {val}")
            return float(val[:-2])

        di_cols = dict(zip(by_key["data_items"]["headers"], (_fr(c) for c in by_key["data_items"]["typst_columns"])))
        self.assertGreaterEqual(di_cols["长度"], 0.90, "长度 column must be >= 0.90fr so '20 CHAR' stays single-line")
        self.assertGreaterEqual(di_cols["数据项编号"], 0.80, "数据项编号 header must not orphan-wrap")
        self.assertGreaterEqual(di_cols["类型"], 0.90, "类型 column must keep VARCHAR2 single-line")

        df_cols = dict(zip(by_key["data_flows"]["headers"], (_fr(c) for c in by_key["data_flows"]["typst_columns"])))
        for hdr in ("数据流编号", "数据流来源", "数据流去向"):
            self.assertGreaterEqual(df_cols[hdr], 0.72, f"{hdr} header must fit without single-char orphan")
        self.assertGreaterEqual(df_cols["数据流名称"], 1.45, "数据流名称 column must prevent narrow single-char wraps")
        self.assertGreaterEqual(df_cols["简述"], 1.50, "简述 column must remain balanced")

        # Verify generated dd_tables.typ embeds the widened column spec cleanly
        dd = {
            "data_items": [
                {"id": "DI-1", "name": "MemberName", "meaning": "会员姓名", "relation": "—", "type": "VARCHAR2", "length": "20 CHAR", "range": "非空"},
                {"id": "DI-2", "name": "Remark", "meaning": "业务备注", "relation": "—", "type": "VARCHAR2", "length": "120 CHAR", "range": "可空"},
                {"id": "DI-3", "name": "CardPrice", "meaning": "标准售价", "relation": "—", "type": "NUMBER(10,2)", "length": "10, 2", "range": ">=0"},
            ],
            "data_structures": [],
            "data_flows": [
                {"id": "F9", "name": "课表发布申请与考勤确认", "description": "教练提交排课申请并确认考勤", "source": "E2", "target": "P2.1", "composition": ["DI-1"], "volume": "50次/日", "peak_volume": "150次/日"},
            ],
            "processes": [],
            "data_stores": [],
        }
        typ_src = rt.render_dd_typst(dd, standalone=True)
        self.assertIn("0.98fr", typ_src)
        self.assertIn("20 CHAR", typ_src)
        self.assertIn("120 CHAR", typ_src)
        with tempfile.TemporaryDirectory() as tmp:
            tpath = Path(tmp) / "dd_widths.typ"
            tpath.write_text(typ_src, encoding="utf-8")
            _assert_typst_compiles_cleanly(self, tpath, Path(tmp) / "dd_widths.pdf")

    def test_relation_constraints_deduplicated_across_bool_and_manual(self) -> None:
        if str(RENDER_DIR) not in sys.path:
            sys.path.insert(0, str(RENDER_DIR))
        import render_tables as rt  # noqa: PLC0415

        raw_rel = {
            "relations": [
                {
                    "name": "EXPIRY_REMINDER",
                    "description": "到期提醒",
                    "attributes": ["RemindId", "CardNo", "RemindType", "RemindDate"],
                    "primary_key": ["RemindId"],
                    "foreign_keys": [
                        {"columns": ["CardNo"], "ref_table": "MEMBER_CARD", "ref_columns": ["CardNo"]}
                    ],
                    "unique_keys": [["CardNo", "RemindType", "RemindDate"]],
                    "column_specs": {
                        "RemindId": {"type": "NUMBER(10)", "nullable": False, "constraints": ["PK", "NOT NULL"]},
                        "CardNo": {
                            "type": "CHAR(11)",
                            "nullable": False,
                            "constraints": "FK -> MEMBER_CARD(CardNo)、UK(CardNo, RemindType, RemindDate)、NOT NULL",
                        },
                        "RemindType": {
                            "type": "VARCHAR2(20)",
                            "nullable": False,
                            "check": "RemindType IN ('提前7天','提前3天','已到期')",
                            "constraints": [
                                "NOT NULL",
                                "UK(CardNo, RemindType, RemindDate)",
                                "CHECK (RemindType IN ('提前7天','提前3天','已到期'))",
                            ],
                        },
                        "RemindDate": {
                            "type": "DATE",
                            "nullable": False,
                            "constraints": "UQ(CardNo,RemindDate,RemindType), not null",
                        },
                    },
                    "functional_dependencies": [
                        {"lhs": ["RemindId"], "rhs": ["CardNo", "RemindType", "RemindDate"]},
                        {"lhs": ["CardNo", "RemindType", "RemindDate"], "rhs": ["RemindId"]},
                    ],
                }
            ]
        }
        typ_out = rt.render_relations_typst(raw_rel, [], dd=None)
        md_out = rt.render_relations_markdown(raw_rel, [], dd=None)
        for out_name, text in (("typst", typ_out), ("markdown", md_out)):
            for line in text.splitlines():
                if "RemindId" in line or "CardNo" in line or "RemindType" in line or "RemindDate" in line:
                    if "table" in line or line.startswith("    (") or line.startswith("| `"):
                        self.assertLessEqual(line.count("NOT NULL"), 1, f"{out_name} duplicate NOT NULL: {line}")
                        self.assertLessEqual(line.count("CHECK"), 1, f"{out_name} duplicate CHECK: {line}")
                        self.assertLessEqual(line.count("FK"), 1, f"{out_name} duplicate FK: {line}")
                        self.assertLessEqual(line.count("UK("), 1, f"{out_name} duplicate UK(: {line}")
                        self.assertLessEqual(line.count("PK"), 1, f"{out_name} duplicate PK: {line}")

    def test_source_er_maps_chinese_names_and_omits_raw_snake_case_ids(self) -> None:
        if str(RENDER_DIR) not in sys.path:
            sys.path.insert(0, str(RENDER_DIR))
        import render_tables as rt  # noqa: PLC0415

        raw_rel = {
            "relations": [
                {
                    "name": "VISITOR_TRIAL",
                    "description": "访客体验",
                    "source_er": ["visitor_trial", "r_trial_course"],
                    "attributes": ["TrialNo", "CourseNo"],
                    "primary_key": ["TrialNo"],
                    "foreign_keys": [],
                    "functional_dependencies": [{"lhs": ["TrialNo"], "rhs": ["CourseNo"]}],
                },
                {
                    "name": "COACH_SHIFT",
                    "description": "教练排班",
                    "source_er": "coach_shift, r_coach_shift",
                    "attributes": ["ShiftNo", "CoachNo"],
                    "primary_key": ["ShiftNo"],
                    "foreign_keys": [],
                    "functional_dependencies": [{"lhs": ["ShiftNo"], "rhs": ["CoachNo"]}],
                },
                {
                    "name": "LOCAL_NOTE",
                    "description": "备注表",
                    "source_er": ["备注实体", "关联说明"],
                    "attributes": ["NoteNo", "Body"],
                    "primary_key": ["NoteNo"],
                    "foreign_keys": [],
                    "functional_dependencies": [{"lhs": ["NoteNo"], "rhs": ["Body"]}],
                },
            ]
        }

        # Without ER map: raw internal snake_case/lowercase IDs are omitted; Chinese names preserved
        typ_nomap = rt.render_relations_typst(raw_rel, [], dd=None)
        md_nomap = rt.render_relations_markdown(raw_rel, [], dd=None)
        for text in (typ_nomap, md_nomap):
            self.assertNotIn("visitor_trial", text)
            self.assertNotIn("r_trial_course", text)
            self.assertNotIn("coach_shift", text)
            self.assertNotIn("r_coach_shift", text)
            self.assertIn("E-R 来源：备注实体、关联说明", text)
            self.assertEqual(text.count("E-R 来源："), 1)

        # With ER map: internal IDs map to Chinese display names (no #raw / backticks)
        er_map = {
            "visitor_trial": "访客体验",
            "r_trial_course": "体验课程",
            "coach_shift": "教练排班",
            "r_coach_shift": "安排班次",
        }
        typ_mapped = rt.render_relations_typst(raw_rel, [], dd=None, er_name_map=er_map)
        md_mapped = rt.render_relations_markdown(raw_rel, [], dd=None, er_name_map=er_map)
        for text in (typ_mapped, md_mapped):
            self.assertNotIn("visitor_trial", text)
            self.assertNotIn("r_trial_course", text)
            self.assertIn("E-R 来源：访客体验、体验课程", text)
            self.assertIn("E-R 来源：教练排班、安排班次", text)
            self.assertIn("E-R 来源：备注实体、关联说明", text)
            self.assertNotIn('#raw("访客体验', text)
            self.assertNotIn("`访客体验", text)


if __name__ == "__main__":
    unittest.main()
