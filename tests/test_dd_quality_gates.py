"""Unit tests for DD quality gates, default expand_refs, schema alignment, and XLSX integrity."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

SKILL_ROOT = Path(__file__).resolve().parent.parent
QA_DIR = SKILL_ROOT / "scripts" / "qa"
RENDER_DIR = SKILL_ROOT / "scripts" / "render"
for p in (str(SKILL_ROOT), str(QA_DIR), str(RENDER_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

import render_tables
from dd_checker import check_dd
from json_schema import validate_against_schema
from scripts.core.integrity import verify_xlsx_content_integrity

VALID_DD_PATH = QA_DIR / "examples" / "valid_project" / "dd.json"
SAMPLE_TOY_DD_PATH = SKILL_ROOT / "templates" / "sample_toy" / "dd.json"
DD_SCHEMA_PATH = SKILL_ROOT / "schemas" / "dd.schema.json"


def _make_dd(data_items: list[dict], **overrides: object) -> dict:
    dd: dict = {
        "data_items": data_items,
        "data_structures": [
            {"id": "DS-1", "name": "Header", "meaning": "通用头", "composition": [data_items[0]["id"]]}
        ],
        "data_flows": [
            {
                "id": "F1",
                "name": "测试流",
                "description": "输入测试数据",
                "source": "E1",
                "target": "P1.1",
                "composition": ["DS-1"],
                "volume": "20次/月",
                "peak_volume": "40次/月",
            },
            {
                "id": "F2",
                "name": "输出流",
                "description": "输出测试结果",
                "source": "P1.1",
                "target": "E1",
                "composition": ["DS-1"],
                "volume": "20次/月",
                "peak_volume": "40次/月",
            },
        ],
        "processes": [
            {
                "id": "P1.1",
                "name": "处理一",
                "description": "基本处理步骤",
                "inputs": ["F1"],
                "logic": "校验并输出",
                "outputs": ["F2"],
                "frequency": "20次/月",
            }
        ],
        "data_stores": [
            {
                "id": "S1",
                "name": "主存储",
                "description": "存储测试记录",
                "composition": ["DS-1"],
                "related_processes": ["P1.1"],
            }
        ],
    }
    dd.update(overrides)
    return dd


def _run_check_dd(dd: dict) -> list[tuple[str, str, str]]:
    with tempfile.TemporaryDirectory() as tmp:
        p = Path(tmp) / "dd.json"
        p.write_text(json.dumps(dd, ensure_ascii=False, indent=2), encoding="utf-8")
        res = check_dd(p)
        return [(i.severity, i.code, i.message) for i in res.issues]


def _read_xlsx_sheet_map(path: Path) -> dict[str, list[list[str]]]:
    ns = {"x": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
    with zipfile.ZipFile(path, "r") as zf:
        wb = ET.fromstring(zf.read("xl/workbook.xml"))
        sheet_names = [elem.attrib["name"] for elem in wb.findall(".//x:sheet", ns)]
        result: dict[str, list[list[str]]] = {}
        for idx, name in enumerate(sheet_names, start=1):
            ws = ET.fromstring(zf.read(f"xl/worksheets/sheet{idx}.xml"))
            rows: list[list[str]] = []
            for row_elem in ws.findall(".//x:sheetData/x:row", ns):
                vals: list[str] = []
                for c in row_elem.findall("x:c", ns):
                    t_elem = c.find(".//x:t", ns)
                    vals.append(t_elem.text if (t_elem is not None and t_elem.text) else "")
                rows.append(vals)
            result[name] = rows
        return result


class TestRenderDefaultsAndDeadCode(unittest.TestCase):
    def test_expand_refs_default_true_and_cli_no_expand_refs(self) -> None:
        dd = json.loads(VALID_DD_PATH.read_text(encoding="utf-8"))
        self.assertFalse(hasattr(render_tables, "_resolve_di_constraints"))

        md = render_tables.render_dd_markdown(dd)
        self.assertIn("DI-1（SupNo）", md)
        typ = render_tables.render_dd_typst(dd)
        self.assertIn("DI-1（SupNo）", typ)

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            xlsx_default = tmp_path / "default.xlsx"
            render_tables.render_dd_xlsx(dd, xlsx_default)
            sheets = _read_xlsx_sheet_map(xlsx_default)
            self.assertIn("DI-1（SupNo）", sheets["数据结构"][1][3])

            out_default = tmp_path / "cli_default"
            p1 = subprocess.run(
                [sys.executable, str(RENDER_DIR / "render_tables.py"), "--dd", str(VALID_DD_PATH), "--format", "all", "--out-dir", str(out_default)],
                capture_output=True,
                text=True,
            )
            self.assertEqual(p1.returncode, 0, p1.stderr + p1.stdout)
            sheets_cli = _read_xlsx_sheet_map(out_default / "dd_tables.xlsx")
            self.assertIn("DI-1（SupNo）", sheets_cli["数据结构"][1][3])
            self.assertIn("DS-3（OrderHeader）", sheets_cli["数据流"][1][5])
            self.assertIn("P1.2（验收入库）", sheets_cli["数据存储"][1][4])
            self.assertIn("F15（报损补货参考）", sheets_cli["数据处理"][1][3])

            out_off = tmp_path / "cli_no_expand"
            p2 = subprocess.run(
                [
                    sys.executable,
                    str(RENDER_DIR / "render_tables.py"),
                    "--dd",
                    str(VALID_DD_PATH),
                    "--format",
                    "all",
                    "--no-expand-refs",
                    "--out-dir",
                    str(out_off),
                ],
                capture_output=True,
                text=True,
            )
            self.assertEqual(p2.returncode, 0, p2.stderr + p2.stdout)
            sheets_off = _read_xlsx_sheet_map(out_off / "dd_tables.xlsx")
            self.assertEqual(sheets_off["数据结构"][1][3], "DI-1、DI-2")
            self.assertNotIn("（SupNo）", (out_off / "dd_tables.md").read_text(encoding="utf-8"))
            self.assertNotIn("（SupNo）", (out_off / "dd_tables.typ").read_text(encoding="utf-8"))


class TestDdSchemaAlignment(unittest.TestCase):
    def test_schema_accepts_constraint_arrays_and_bool_flags(self) -> None:
        dd = _make_dd(
            [
                {
                    "id": "DI-1",
                    "name": "Code",
                    "meaning": "编码",
                    "type": "VARCHAR2",
                    "length": 12,
                    "range": "格式 AB+6位数字",
                    "constraints": ["主键", "唯一"],
                    "constraint": "非空",
                    "约束规则": ["PK", "NOT NULL"],
                    "primary_key": True,
                    "nullable": False,
                    "unique": True,
                }
            ]
        )
        diags = validate_against_schema(dd, DD_SCHEMA_PATH)
        self.assertEqual([d for d in diags if d.severity == "error"], [], diags)

        # String form remains valid
        dd["data_items"][0]["constraints"] = "主键; 唯一"
        dd["data_items"][0]["约束规则"] = "非空"
        diags_str = validate_against_schema(dd, DD_SCHEMA_PATH)
        self.assertEqual([d for d in diags_str if d.severity == "error"], [], diags_str)

        # Invalid type rejected
        dd_bad = json.loads(json.dumps(dd, ensure_ascii=False))
        dd_bad["data_items"][0]["constraints"] = 123
        dd_bad["data_items"][0]["primary_key"] = "yes"
        diags_bad = validate_against_schema(dd_bad, DD_SCHEMA_PATH)
        self.assertGreaterEqual(len([d for d in diags_bad if d.severity == "error"]), 2)


class TestDdQualityGates(unittest.TestCase):
    def test_placeholder_dashes_rejected_and_type_aware_length(self) -> None:
        items = [
            {"id": "DI-1", "name": "OkDate", "meaning": "日期", "relation": "依赖单据", "type": "DATE", "length": "—", "range": "有效日期，YYYY-MM-DD"},
            {"id": "DI-2", "name": "OkClob", "meaning": "长文", "relation": "备注信息", "type": "CLOB", "length": "", "range": "最多10万字"},
            {"id": "DI-3", "name": "BadLen", "meaning": "名称", "relation": "主属性", "type": "VARCHAR2", "length": "—", "range": "1-30字"},
            {"id": "DI-4", "name": "BadNumLen", "meaning": "金额", "relation": "汇总", "type": "NUMBER", "length": "-", "range": "0-99999元"},
            {"id": "DI-5", "name": "InlineLen", "meaning": "代码", "relation": "主码", "type": "CHAR(6)", "length": "", "range": "6位字母数字"},
            {"id": "DI-6", "name": "BadRange", "meaning": "说明", "relation": "补充", "type": "VARCHAR2", "length": 100, "range": "N/A"},
            {"id": "DI-7", "name": "BadRangeZh", "meaning": "备注", "relation": "补充", "type": "VARCHAR2", "length": 100, "range": "无"},
        ]
        dd = _make_dd(items)
        dd["data_structures"][0]["composition"] = [f"DI-{i}" for i in range(1, 8)]
        dd["data_flows"][0]["volume"] = "—"
        dd["processes"][0]["logic"] = "TBD"

        issues = _run_check_dd(dd)
        empty_contexts = {msg for sev, code, msg in issues if sev == "error" and code == "DD-COL-EMPTY"}
        joined = "\n".join(empty_contexts)
        self.assertIn("DI-3", joined)
        self.assertIn("DI-4", joined)
        self.assertIn("DI-6", joined)
        self.assertIn("DI-7", joined)
        self.assertIn("F1", joined)
        self.assertIn("P1.1", joined)
        self.assertNotIn("DI-1", joined)
        self.assertNotIn("DI-2", joined)
        self.assertNotIn("DI-5", joined)

    def test_oracle_utf8_byte_overflow_and_char_semantics(self) -> None:
        items = [
            {"id": "DI-1", "name": "Gender", "meaning": "性别", "relation": "会员属性", "type": "CHAR", "length": 1, "range": "男或女"},
            {"id": "DI-2", "name": "CourseType", "meaning": "课程类型", "relation": "课程分类", "type": "VARCHAR2", "length": 8, "range": "团课、私教课"},
            {"id": "DI-3", "name": "CheckinType", "meaning": "签到类型", "relation": "签到分类", "type": "VARCHAR2(8)", "length": "", "range": "会员签到、访客体验"},
            {"id": "DI-4", "name": "EquipStatus", "meaning": "设备状态", "relation": "随报修更新", "type": "VARCHAR2", "length": 8, "range": "正常、故障、维修中、报废"},
            {"id": "DI-5", "name": "CharSemOk", "meaning": "签到类型", "relation": "显式字符语义", "type": "VARCHAR2(8 CHAR)", "length": "", "range": "会员签到、访客体验"},
            {"id": "DI-6", "name": "Phone", "meaning": "手机", "relation": "唯一联系", "type": "VARCHAR2", "length": 11, "range": "11位数字且唯一"},
            {"id": "DI-7", "name": "ShiftEnd", "meaning": "班次结束", "relation": "晚于开始", "type": "VARCHAR2", "length": 5, "range": "HH24:MI格式且晚于开始时间"},
            {"id": "DI-8", "name": "QuotedRule", "meaning": "审批状态", "relation": "工作流", "type": "VARCHAR2", "length": 6, "range": "非空", "constraints": "取值仅限 '待审批'、'已通过'"},
        ]
        dd = _make_dd(items)
        dd["data_structures"][0]["composition"] = [f"DI-{i}" for i in range(1, 9)]
        issues = _run_check_dd(dd)
        overflows = [(sev, msg) for sev, code, msg in issues if code == "DD-BYTE-OVERFLOW"]
        overflow_ids = {msg.split()[1] for _, msg in overflows}
        self.assertEqual(overflow_ids, {"DI-1", "DI-2", "DI-3", "DI-4", "DI-8"}, overflows)
        self.assertTrue(all(sev == "error" for sev, _ in overflows))

    def test_relation_and_generic_range_anti_laziness_gates(self) -> None:
        # 15 items with 100% empty relation -> error DD-RELATION-ALL-EMPTY
        items_all_empty = [
            {
                "id": f"DI-{i}",
                "name": f"Field{i}",
                "meaning": f"字段{i}",
                "relation": "—",
                "type": "VARCHAR2",
                "length": 20,
                "range": "非空",
            }
            for i in range(1, 16)
        ]
        dd_all = _make_dd(items_all_empty)
        dd_all["data_structures"][0]["composition"] = [f"DI-{i}" for i in range(1, 16)]
        issues_all = _run_check_dd(dd_all)
        codes_all = {(sev, code) for sev, code, _ in issues_all}
        self.assertIn(("error", "DD-RELATION-ALL-EMPTY"), codes_all)
        self.assertIn(("warning", "DD-RANGE-GENERIC"), codes_all)

        # 15 items with 13/15 (87%) blank relation -> warning DD-RELATION-SPARSE
        items_sparse = json.loads(json.dumps(items_all_empty, ensure_ascii=False))
        items_sparse[0]["relation"] = "主键"
        items_sparse[1]["relation"] = "依赖 DI-1"
        for it in items_sparse:
            it["range"] = "格式 F+4位数字，非空"
        dd_sparse = _make_dd(items_sparse)
        dd_sparse["data_structures"][0]["composition"] = [f"DI-{i}" for i in range(1, 16)]
        issues_sparse = _run_check_dd(dd_sparse)
        codes_sparse = {(sev, code) for sev, code, _ in issues_sparse}
        self.assertIn(("warning", "DD-RELATION-SPARSE"), codes_sparse)
        self.assertNotIn(("error", "DD-RELATION-ALL-EMPTY"), codes_sparse)
        self.assertNotIn(("warning", "DD-RANGE-GENERIC"), codes_sparse)

    def test_repo_sample_dds_pass_cleanly(self) -> None:
        for path in (VALID_DD_PATH, SAMPLE_TOY_DD_PATH):
            res = check_dd(path)
            self.assertEqual(res.issues, [], f"{path.name} unexpectedly had issues: {res.issues}")


class TestXlsxContentIntegrity(unittest.TestCase):
    def test_valid_and_invalid_xlsx_workbooks(self) -> None:
        dd = json.loads(VALID_DD_PATH.read_text(encoding="utf-8"))
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)

            valid_dd = tmp_path / "数据字典.xlsx"
            render_tables.render_dd_xlsx(dd, valid_dd)
            self.assertIsNone(verify_xlsx_content_integrity(valid_dd))

            # Workbook with no worksheets
            no_ws = tmp_path / "no_ws.xlsx"
            with zipfile.ZipFile(no_ws, "w") as zf:
                zf.writestr("xl/workbook.xml", "<workbook/>")
            self.assertIsNotNone(verify_xlsx_content_integrity(no_ws))

            # Header-only worksheet
            hdr_only = tmp_path / "hdr_only.xlsx"
            with zipfile.ZipFile(hdr_only, "w") as zf:
                zf.writestr(
                    "xl/workbook.xml",
                    '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
                    'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
                    '<sheets><sheet name="Sheet1" sheetId="1" r:id="rId1"/></sheets></workbook>',
                )
                zf.writestr(
                    "xl/_rels/workbook.xml.rels",
                    '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                    '<Relationship Id="rId1" Target="worksheets/sheet1.xml"/></Relationships>',
                )
                zf.writestr(
                    "xl/worksheets/sheet1.xml",
                    '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                    '<sheetData><row r="1"><c r="A1" t="inlineStr"><is><t>编号</t></is></c></row></sheetData>'
                    "</worksheet>",
                )
            self.assertIn("header only", verify_xlsx_content_integrity(hdr_only) or "")

            # Placeholder-dash-only data row
            dash_only = tmp_path / "dash_only.xlsx"
            with zipfile.ZipFile(dash_only, "w") as zf:
                zf.writestr(
                    "xl/workbook.xml",
                    '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
                    'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
                    '<sheets><sheet name="Sheet1" sheetId="1" r:id="rId1"/></sheets></workbook>',
                )
                zf.writestr(
                    "xl/_rels/workbook.xml.rels",
                    '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                    '<Relationship Id="rId1" Target="worksheets/sheet1.xml"/></Relationships>',
                )
                zf.writestr(
                    "xl/worksheets/sheet1.xml",
                    '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                    '<sheetData>'
                    '<row r="1"><c r="A1" t="inlineStr"><is><t>编号</t></is></c></row>'
                    '<row r="2"><c r="A2" t="inlineStr"><is><t>—</t></is></c></row>'
                    '</sheetData></worksheet>',
                )
            self.assertIn("placeholder", verify_xlsx_content_integrity(dash_only) or "")

            # Missing expected DD sheet name when filename is 数据字典.xlsx
            missing_sheet = tmp_path / "数据字典.xlsx"
            with zipfile.ZipFile(missing_sheet, "w") as zf:
                zf.writestr(
                    "xl/workbook.xml",
                    '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
                    'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
                    '<sheets><sheet name="数据项" sheetId="1" r:id="rId1"/></sheets></workbook>',
                )
                zf.writestr(
                    "xl/_rels/workbook.xml.rels",
                    '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                    '<Relationship Id="rId1" Target="worksheets/sheet1.xml"/></Relationships>',
                )
                zf.writestr(
                    "xl/worksheets/sheet1.xml",
                    '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                    '<sheetData>'
                    '<row r="1"><c r="A1" t="inlineStr"><is><t>编号</t></is></c></row>'
                    '<row r="2"><c r="A2" t="inlineStr"><is><t>DI-1</t></is></c></row>'
                    '</sheetData></worksheet>',
                )
            self.assertIn("missing expected worksheet", verify_xlsx_content_integrity(missing_sheet) or "")

            # Shared-strings non-DD workbook passes
            shared_ok = tmp_path / "custom.xlsx"
            with zipfile.ZipFile(shared_ok, "w") as zf:
                zf.writestr(
                    "xl/workbook.xml",
                    '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
                    'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
                    '<sheets><sheet name="Data" sheetId="1" r:id="rId1"/></sheets></workbook>',
                )
                zf.writestr(
                    "xl/_rels/workbook.xml.rels",
                    '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                    '<Relationship Id="rId1" Target="worksheets/sheet1.xml"/></Relationships>',
                )
                zf.writestr(
                    "xl/sharedStrings.xml",
                    '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                    '<si><t>Header</t></si><si><t>Value1</t></si></sst>',
                )
                zf.writestr(
                    "xl/worksheets/sheet1.xml",
                    '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                    '<sheetData>'
                    '<row r="1"><c r="A1" t="s"><v>0</v></c></row>'
                    '<row r="2"><c r="A2" t="s"><v>1</v></c></row>'
                    '</sheetData></worksheet>',
                )
            self.assertIsNone(verify_xlsx_content_integrity(shared_ok))


if __name__ == "__main__":
    unittest.main()
