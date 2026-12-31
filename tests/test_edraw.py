"""Unit tests for Edraw 7.0 (.edx) and SVG readability, layout, and visual-norm fixes."""

from __future__ import annotations

import json
import re
import sys
import unittest
import xml.etree.ElementTree as ET
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
EDRAW_DIR = ROOT / "scripts" / "edraw"
if str(EDRAW_DIR) not in sys.path:
    sys.path.insert(0, str(EDRAW_DIR))

from edx_writer import build_edx_xml
from layout_dfd import _rect_intersects, _segment_hits_box, build_dfd_page
from layout_er import (
    _port_normal_violations,
    _seg_parallel_conflict,
    _segment_hits_ellipse,
    _segment_hits_rect_any,
    build_er_page,
    format_er_attributes_text,
)
from layout_tfd import build_tfd_page
from model import estimate_text_width
from svg_writer import build_svg


def _is_orthogonal(points: list[tuple[float, float]], tol: float = 1.0) -> bool:
    for (x0, y0), (x1, y1) in zip(points, points[1:]):
        if abs(x0 - x1) > tol and abs(y0 - y1) > tol:
            return False
    return True


def _sample_dfd_multi_store() -> dict:
    return {
        "title": "测试一层 DFD",
        "page_name": "L1",
        "boundary": {"id": "P0", "label": "P0 系统边界"},
        "externals": [
            {"id": "E1", "name": "会员", "side": "left"},
            {"id": "E2", "name": "教练", "side": "left"},
            {"id": "E3", "name": "管理层", "side": "right"},
        ],
        "processes": [
            {"id": "P1", "name": "办卡与签到"},
            {"id": "P2", "name": "课程预约"},
            {"id": "P3", "name": "运营统计"},
        ],
        "stores": [
            {"id": "S1", "name": "会员档案"},
            {"id": "S2", "name": "交易流水"},
            {"id": "S3", "name": "统计汇总"},
        ],
        "flows": [
            {"id": "F1", "from": "E1", "to": "P1", "label": "办卡申请"},
            {"id": "F2", "from": "P1", "to": "E1", "label": "办卡回执"},
            {"id": "F3", "from": "E2", "to": "P2", "label": "排课申请"},
            {"id": "F4", "from": "P3", "to": "E3", "label": "统计报表"},
            {"id": "F5", "from": "P1", "to": "S1", "label": "会员写入"},
            {"id": "F6", "from": "P1", "to": "S2", "label": "充值流水"},
            {"id": "F7", "from": "S1", "to": "P2", "label": "余额核验"},
            {"id": "F8", "from": "S1", "to": "P3", "label": "会员统计源"},
            {"id": "F9", "from": "S2", "to": "P3", "label": "流水统计源"},
            {"id": "F10", "from": "P3", "to": "S3", "label": "统计快照"},
        ],
    }


def _sample_er_global_rich() -> dict:
    return {
        "title": "全局 E-R 测试图",
        "page_name": "GlobalER",
        "show_attributes": False,
        "entities": [
            {"id": "member", "name": "会员"},
            {"id": "card_type", "name": "卡种"},
            {"id": "member_card", "name": "会员卡"},
            {"id": "trans_log", "name": "消费充值流水"},
            {"id": "checkin", "name": "到店签到"},
            {"id": "reminder", "name": "到期提醒"},
            {"id": "coach", "name": "教练"},
            {"id": "shift", "name": "教练排班"},
            {"id": "course", "name": "课程"},
            {"id": "schedule", "name": "课程排课"},
            {"id": "equipment", "name": "健身设备"},
            {"id": "repair", "name": "故障报修单"},
            {"id": "trial", "name": "访客体验"},
        ],
        "relationships": [
            {"id": "r1", "name": "持有", "ends": [{"entity": "member", "card": "1"}, {"entity": "member_card", "card": "n"}]},
            {"id": "r2", "name": "属于", "ends": [{"entity": "card_type", "card": "1"}, {"entity": "member_card", "card": "n"}]},
            {"id": "r3", "name": "产生流水", "ends": [{"entity": "member_card", "card": "1"}, {"entity": "trans_log", "card": "n"}]},
            {"id": "r4", "name": "刷卡签到", "ends": [{"entity": "member_card", "card": "1"}, {"entity": "checkin", "card": "n"}]},
            {"id": "r5", "name": "生成提醒", "ends": [{"entity": "member_card", "card": "1"}, {"entity": "reminder", "card": "n"}]},
            {"id": "r6", "name": "安排值班", "ends": [{"entity": "coach", "card": "1"}, {"entity": "shift", "card": "n"}]},
            {"id": "r7", "name": "授课", "ends": [{"entity": "coach", "card": "1"}, {"entity": "schedule", "card": "n"}]},
            {"id": "r8", "name": "排课", "ends": [{"entity": "course", "card": "1"}, {"entity": "schedule", "card": "n"}]},
            {"id": "r9", "name": "购课", "ends": [{"entity": "member", "card": "m"}, {"entity": "course", "card": "n"}]},
            {"id": "r10", "name": "预约消课", "ends": [{"entity": "member", "card": "m"}, {"entity": "schedule", "card": "n"}]},
            {"id": "r11", "name": "报修", "ends": [{"entity": "equipment", "card": "1"}, {"entity": "repair", "card": "n"}]},
            {"id": "r12", "name": "体验", "ends": [{"entity": "course", "card": "1"}, {"entity": "trial", "card": "n"}]},
            {"id": "r13", "name": "报修提交", "ends": [{"entity": "coach", "card": "1"}, {"entity": "repair", "card": "n"}]},
        ],
    }


def _sample_er_local_course() -> dict:
    return {
        "title": "课程与教练模块——分 E-R 图",
        "page_name": "LocalCourse",
        "show_attributes": True,
        "entities": [
            {"id": "member", "name": "会员", "attributes": [{"name": "会员编号", "pk": True}, {"name": "姓名"}, {"name": "手机号"}]},
            {"id": "coach", "name": "教练", "attributes": [{"name": "教练编号", "pk": True}, {"name": "教练姓名"}, {"name": "手机号"}, {"name": "专长方向"}, {"name": "在职状态"}]},
            {"id": "shift", "name": "教练排班", "attributes": [{"name": "排班编号", "pk": True}, {"name": "排班日期"}, {"name": "班次时段"}, {"name": "排班状态"}]},
            {"id": "course", "name": "课程", "attributes": [{"name": "课程编号", "pk": True}, {"name": "课程名称"}, {"name": "课程类型"}, {"name": "时长分钟"}, {"name": "单节售价"}, {"name": "额定人数"}]},
            {"id": "sched", "name": "课程排课", "attributes": [{"name": "排课编号", "pk": True}, {"name": "上课日期"}, {"name": "开始时间"}, {"name": "结束时间"}, {"name": "教室名称"}, {"name": "最大人数"}]},
        ],
        "relationships": [
            {"id": "r_shift", "name": "安排值班", "ends": [{"entity": "coach", "card": "1"}, {"entity": "shift", "card": "n"}]},
            {"id": "r_teach", "name": "授课", "ends": [{"entity": "coach", "card": "1"}, {"entity": "sched", "card": "n"}]},
            {"id": "r_sched", "name": "排课", "ends": [{"entity": "course", "card": "1"}, {"entity": "sched", "card": "n"}]},
            {"id": "r_buy", "name": "购课", "ends": [{"entity": "member", "card": "m"}, {"entity": "course", "card": "n"}], "attributes": [{"name": "订单号"}, {"name": "总课时"}, {"name": "剩余课时"}, {"name": "实付金额"}]},
            {"id": "r_book", "name": "预约消课", "ends": [{"entity": "member", "card": "m"}, {"entity": "sched", "card": "n"}], "attributes": [{"name": "预约号"}, {"name": "预约状态"}, {"name": "签到时间"}, {"name": "消课标志"}]},
        ],
    }


def _sample_tfd_dual(include_reject: bool = True) -> dict:
    nodes = [
        {"id": "A1", "type": "action", "role": "coach", "name": "提交排课计划"},
        {"id": "A2", "type": "action", "role": "ops", "name": "审核发布课表"},
        {"id": "A3", "type": "action", "role": "member", "name": "线上预约课程"},
        {"id": "Q1", "type": "decision", "role": "ops", "name": "余位且课时足"},
        {"id": "A4", "type": "action", "role": "ops", "name": "锁定名额通知"},
        {"id": "D1", "type": "document", "role": "ops", "name": "预约确认单"},
    ]
    flows = [
        {"from": "A1", "to": "A2"},
        {"from": "A2", "to": "Q1"},
        {"from": "A3", "to": "Q1"},
        {"from": "Q1", "to": "A4", "label": "通过"},
        {"from": "A4", "to": "D1"},
    ]
    if include_reject:
        nodes.append({"id": "A_rej", "type": "action", "role": "ops", "name": "退回预约并提示"})
        flows.append({"from": "Q1", "to": "A_rej", "label": "否/驳回"})
        flows.append({"from": "A_rej", "to": "A3", "label": "重选课"})
    return {
        "title": "排课预约业务流程图",
        "page_name": "TFD-2",
        "roles": [
            {"id": "coach", "name": "教练"},
            {"id": "member", "name": "会员"},
            {"id": "ops", "name": "课程运营"},
        ],
        "nodes": nodes,
        "flows": flows,
    }


def _assert_strict_monochrome(testcase: unittest.TestCase, svg: str, edx: str, label: str) -> None:
    """Assert .svg and .edx contain zero color/gray hex values outside pure B&W."""
    allowed_rgb = {"000000", "FFFFFF"}
    for kind, content in (("svg", svg), ("edx", edx)):
        bad = sorted({
            m.group(0)
            for m in re.finditer(r"#[0-9A-Fa-f]{3,8}\b", content)
            if (
                (len(m.group(0)) == 7 and m.group(0)[1:].upper() not in allowed_rgb)
                or (len(m.group(0)) == 9 and m.group(0)[3:].upper() not in allowed_rgb)
                or (len(m.group(0)) == 4 and (m.group(0)[1] * 2 + m.group(0)[2] * 2 + m.group(0)[3] * 2).upper() not in allowed_rgb)
            )
        })
        testcase.assertEqual(bad, [], f"{label} ({kind}) contains non-monochrome hex colors: {bad}")
    # Also verify RTF colortbl entries in .edx are strictly black (0,0,0) or white (255,255,255)
    for m in re.finditer(r"\\red(\d+)\\green(\d+)\\blue(\d+)", edx):
        rgb = (int(m.group(1)), int(m.group(2)), int(m.group(3)))
        testcase.assertIn(rgb, {(0, 0, 0), (255, 255, 255)}, f"{label} RTF color {rgb} is not monochrome")


class TestEdrawRound2Fixes(unittest.TestCase):
    def test_readability_defaults_and_xml_validity(self) -> None:
        dfd_page = build_dfd_page(_sample_dfd_multi_store())
        er_page = build_er_page(_sample_er_global_rich())
        tfd_page = build_tfd_page(_sample_tfd_dual(include_reject=True))

        for page in (dfd_page, er_page, tfd_page):
            self.assertEqual(page.errors, [])
            svg = build_svg(page)
            edx = build_edx_xml([page])
            ET.fromstring(svg)
            ET.fromstring(edx)
            _assert_strict_monochrome(self, svg, edx, page.name)

            # Node titles and strokes: DFD/TFD >= 11.5pt / 1.6px; E-R textbook fine-line >= 11.0pt / 1.1px
            for node in page.nodes:
                if node.kind in ("label", "dfd_boundary", "tfd_lane", "er_attribute", "er_attr_box"):
                    continue
                if node.kind in ("er_entity", "er_relationship"):
                    self.assertGreaterEqual(node.font_size, 11.0, f"{page.name}:{node.uid} font too small")
                    self.assertGreaterEqual(node.stroke_width, 1.1, f"{page.name}:{node.uid} stroke too thin")
                else:
                    self.assertGreaterEqual(node.font_size, 11.5, f"{page.name}:{node.uid} font too small")
                    self.assertGreaterEqual(node.stroke_width, 1.6, f"{page.name}:{node.uid} stroke too thin")

            # Edge labels >= 10pt (~12.4px SVG)
            for edge in page.edges:
                if edge.label or edge.begin_label or edge.end_label:
                    self.assertGreaterEqual(edge.font_size, 10.0)
                    min_ew = 1.0 if page is er_page else 1.6
                    self.assertGreaterEqual(edge.stroke_width, min_ew)

    def test_edx_opaque_white_label_background(self) -> None:
        dfd_page = build_dfd_page(_sample_dfd_multi_store())
        edx_xml = build_edx_xml([dfd_page])
        root = ET.fromstring(edx_xml)

        conn_shapes = [s for s in root.iter("Shape") if s.attrib.get("Type") in ("ConnectLine", "Line")]
        labeled = [s for s in conn_shapes if s.find("./Texts/Text") is not None]
        self.assertGreater(len(labeled), 0)

        for shape in labeled:
            for txt in shape.findall("./Texts/Text"):
                tmask = txt.findtext("./TextFormat/TextFormatMask")
                fback = txt.findtext("./TextFormat/FontBackColor")
                rtf = txt.attrib.get("Rtf", "")
                self.assertEqual(tmask, "32768")
                self.assertEqual(fback, "#FFFFFFFF")
                self.assertIn(r"\red255\green255\blue255;", rtf)
                self.assertIn(r"\highlight2\chshdng0\chcbpat2", rtf)

    def test_dfd_duplicate_stores_double_bar_on_all_copies(self) -> None:
        page = build_dfd_page(_sample_dfd_multi_store())
        stores = [n for n in page.nodes if n.kind == "dfd_store"]
        counts = Counter(n.code for n in stores)

        self.assertGreater(counts["S1"], 1)
        self.assertGreater(counts["S2"], 1)
        self.assertEqual(counts["S3"], 1)

        # ALL instances of repeated stores (including primary) MUST carry is_duplicate=True
        for st in stores:
            if counts[st.code] > 1:
                self.assertTrue(st.is_duplicate, f"Repeated store {st.code} ({st.uid}) missing || flag")
            else:
                self.assertFalse(st.is_duplicate, f"Single store {st.code} should not carry || flag")

        svg = build_svg(page)
        edx = build_edx_xml([page])
        _assert_strict_monochrome(self, svg, edx, "DFD-dup")
        root = ET.fromstring(edx)
        for sh in root.iter("Shape"):
            if sh.attrib.get("NameU") == "Data Store":
                code_txt = sh.findtext("./Texts/Text[@ID='1']/TextFormat/FontFamily")
                geoms = sh.findall("./Geometries/Geometry")
                # Primary single store S3 has 3 geoms (fill + U + ID divider);
                # duplicate stores have 4 geoms (fill + U + dup bar at x=10 + ID divider).
                if code_txt is not None:
                    self.assertIn(len(geoms), (3, 4))
        dup_geoms = [
            sh for sh in root.iter("Shape")
            if sh.attrib.get("NameU") == "Data Store" and len(sh.findall("./Geometries/Geometry")) == 4
        ]
        self.assertEqual(len(dup_geoms), sum(1 for st in stores if st.is_duplicate))
        # No colored companion overlay bar should be emitted in .edx
        dup_bars = [
            sh for sh in root.iter("Shape")
            if sh.attrib.get("NameU") == "Duplicate store bar"
        ]
        self.assertEqual(dup_bars, [])
        # SVG must render pure black double-left-bar lines (||) for every duplicate store (no yellow rect)
        for st in stores:
            blk = re.search(rf'<g data-uid="{re.escape(st.uid)}" data-kind="dfd_store">(.*?)</g>', svg, re.S)
            self.assertIsNotNone(blk)
            lines = re.findall(r"<line\b[^>]*>", blk.group(1))
            if st.is_duplicate:
                # 1 dup bar line (x=left+10) + 1 ID divider line
                self.assertEqual(len(lines), 2, f"Duplicate store {st.uid} expected 2 inner <line> elements")
                m_x1 = re.search(r'x1="([^"]+)"', lines[0])
                self.assertIsNotNone(m_x1)
                self.assertAlmostEqual(float(m_x1.group(1)), st.left + 10.0, places=1)
            else:
                self.assertEqual(len(lines), 1, f"Single store {st.uid} expected 1 inner <line> element")

    def test_er_global_aspect_ratio_orthogonal_and_cardinality(self) -> None:
        page = build_er_page(_sample_er_global_rich())
        ratio = page.width / page.height
        self.assertGreaterEqual(ratio, 0.95, f"Global E-R too narrow: {ratio:.2f}")
        self.assertLessEqual(ratio, 1.75, f"Global E-R too flat: {ratio:.2f}")

        # Every Entity <-> Relationship edge must be orthogonal (no stray diagonals)
        rel_edges = [e for e in page.edges if e.begin_label]
        self.assertGreater(len(rel_edges), 10)
        for e in rel_edges:
            self.assertEqual(e.style, "orthogonal")
            self.assertTrue(_is_orthogonal(e.points), f"Non-orthogonal E-R edge {e.from_uid}->{e.to_uid}: {e.points}")
            self.assertIsNotNone(e.begin_label_pos)

        # Cardinality labels must not overlap pairwise
        pos_list = [e.begin_label_pos for e in rel_edges if e.begin_label_pos is not None]
        for i in range(len(pos_list)):
            for j in range(i + 1, len(pos_list)):
                dx = abs(pos_list[i][0] - pos_list[j][0])
                dy = abs(pos_list[i][1] - pos_list[j][1])
                self.assertTrue(dx >= 14.0 or dy >= 14.0, f"Overlapping cardinality labels at {pos_list[i]} and {pos_list[j]}")

        # ConnectLine in .edx MUST serialize begin_label with white halo
        edx = build_edx_xml([page])
        root = ET.fromstring(edx)
        conn_with_card = [
            s for s in root.iter("Shape")
            if s.attrib.get("Type") == "ConnectLine" and s.find("./Texts/Text[@ID='2']") is not None
        ]
        self.assertEqual(len(conn_with_card), len(rel_edges))

    def test_er_local_course_compact_no_giant_gap(self) -> None:
        page = build_er_page(_sample_er_local_course())
        self.assertEqual(page.errors, [])
        ratio = page.width / page.height
        self.assertLess(page.width, 1900.0, f"Local E-R still bloated wide: {page.width}")
        self.assertLess(page.height, 1250.0, f"Local E-R still bloated tall: {page.height}")
        self.assertGreaterEqual(ratio, 1.1)
        self.assertLessEqual(ratio, 1.85)
        for e in page.edges:
            if e.begin_label:
                self.assertEqual(e.style, "orthogonal")
                self.assertTrue(_is_orthogonal(e.points))

    def test_tfd_decision_dual_exit_and_single_exit_warning(self) -> None:
        single_page = build_tfd_page(_sample_tfd_dual(include_reject=False))
        self.assertTrue(
            any("Q1" in w and "outgoing" in w for w in single_page.warnings),
            f"Expected single-exit decision warning, got: {single_page.warnings}",
        )

        dual_page = build_tfd_page(_sample_tfd_dual(include_reject=True))
        self.assertEqual(dual_page.errors, [])
        self.assertEqual(dual_page.warnings, [])
        q1_outs = [e for e in dual_page.edges if e.from_uid == "Q1"]
        self.assertEqual(len(q1_outs), 2)
        cp_ids = {e.from_cp_id for e in q1_outs}
        self.assertEqual(len(cp_ids), 2, f"Decision branches must exit distinct diamond vertices, got {cp_ids}")

        # Verify swimlane layout stays compact
        self.assertLess(dual_page.height, 560.0)

    def test_bundled_examples_still_generate_cleanly(self) -> None:
        examples_dir = EDRAW_DIR / "examples"
        for name, builder in (
            ("sample_dfd_l0.json", build_dfd_page),
            ("sample_dfd_l1.json", build_dfd_page),
            ("sample_er_global.json", build_er_page),
            ("sample_er_local.json", build_er_page),
            ("sample_tfd.json", build_tfd_page),
        ):
            spec = json.loads((examples_dir / name).read_text(encoding="utf-8"))
            page = builder(spec)
            self.assertEqual(page.errors, [], f"Errors in {name}: {page.errors}")
            ET.fromstring(build_svg(page))
            ET.fromstring(build_edx_xml([page]))
            _assert_strict_monochrome(self, build_svg(page), build_edx_xml([page]), name)

    def test_dfd_l2_zero_pierce_and_zero_label_node_overlap(self) -> None:
        # Topology stressing high-fanout process + stacked external stores + bidirectional store (mirrors P2/P4/P5)
        l2_specs = [
            {
                "title": "L2 P5 压力测试",
                "page_name": "L2-P5",
                "boundary": {"id": "P5", "label": "P5 提醒与统计"},
                "externals": [{"id": "E1", "name": "会员", "side": "right"}, {"id": "E5", "name": "管理层", "side": "right"}],
                "processes": [{"id": "P5.1", "name": "生成到期提醒"}, {"id": "P5.2", "name": "汇总每日数据"}, {"id": "P5.3", "name": "分析留存报表"}],
                "stores": [
                    {"id": "S1", "name": "会员档案", "inside_boundary": False},
                    {"id": "S2", "name": "消费流水", "inside_boundary": False},
                    {"id": "S3", "name": "访客体验", "inside_boundary": False},
                    {"id": "S4", "name": "签到记录", "inside_boundary": False},
                    {"id": "S6", "name": "购课记录", "inside_boundary": False},
                    {"id": "S7", "name": "预约消课", "inside_boundary": False},
                    {"id": "S9", "name": "设备档案", "inside_boundary": False},
                    {"id": "S10", "name": "提醒统计汇总", "inside_boundary": False},
                ],
                "flows": [
                    {"id": "F39", "from": "S1", "to": "P5.1", "label": "到期数据"},
                    {"id": "F6", "from": "P5.1", "to": "E1", "label": "到期自动提醒"},
                    {"id": "F56", "from": "P5.1", "to": "P5.3", "label": "临期会员名单"},
                    {"id": "F40", "from": "S3", "to": "P5.2", "label": "访客体验源"},
                    {"id": "F41", "from": "S4", "to": "P5.2", "label": "每日签到源"},
                    {"id": "F42", "from": "S6", "to": "P5.2", "label": "课程售卖源"},
                    {"id": "F43", "from": "S2", "to": "P5.2", "label": "消费流水源"},
                    {"id": "F44", "from": "S7", "to": "P5.2", "label": "上课消课源"},
                    {"id": "F45", "from": "S9", "to": "P5.2", "label": "设备状态源"},
                    {"id": "F57", "from": "P5.2", "to": "P5.3", "label": "日度指标结果"},
                    {"id": "F14", "from": "E5", "to": "P5.3", "label": "查询请求"},
                    {"id": "F47", "from": "S10", "to": "P5.3", "label": "历史统计读取"},
                    {"id": "F46", "from": "P5.3", "to": "S10", "label": "统计快照写入"},
                    {"id": "F15", "from": "P5.3", "to": "E5", "label": "运营统计报表"},
                ],
            },
            {
                "title": "L2 P2 叠放存储测试",
                "page_name": "L2-P2",
                "boundary": {"id": "P2", "label": "P2 课程与预约"},
                "externals": [{"id": "E1", "name": "会员", "side": "left"}, {"id": "E2", "name": "教练", "side": "right"}],
                "processes": [
                    {"id": "P2.1", "name": "发布排课"},
                    {"id": "P2.2", "name": "办理售卖"},
                    {"id": "P2.3", "name": "线上预约"},
                    {"id": "P2.4", "name": "签到消课"},
                ],
                "stores": [
                    {"id": "S1", "name": "会员档案", "inside_boundary": False},
                    {"id": "S2", "name": "消费流水", "inside_boundary": False},
                    {"id": "S5", "name": "排课档案", "inside_boundary": False},
                    {"id": "S6", "name": "购课记录", "inside_boundary": False},
                    {"id": "S7", "name": "预约记录", "inside_boundary": False},
                    {"id": "S8", "name": "教练排班", "inside_boundary": False},
                ],
                "flows": [
                    {"id": "F9", "from": "E2", "to": "P2.1", "label": "排课申请"},
                    {"id": "F27", "from": "S8", "to": "P2.1", "label": "可用排班"},
                    {"id": "F28", "from": "P2.1", "to": "S5", "label": "排课写入"},
                    {"id": "F49", "from": "P2.1", "to": "P2.4", "label": "签到通知"},
                    {"id": "F5", "from": "E1", "to": "P2.2", "label": "购课请求"},
                    {"id": "F24", "from": "S1", "to": "P2.2", "label": "余额核验"},
                    {"id": "F25", "from": "P2.2", "to": "S1", "label": "扣款更新"},
                    {"id": "F26", "from": "P2.2", "to": "S2", "label": "购课流水"},
                    {"id": "F30", "from": "P2.2", "to": "S6", "label": "订单写入"},
                    {"id": "F50", "from": "P2.2", "to": "P2.3", "label": "资格转发"},
                    {"id": "F29", "from": "S5", "to": "P2.3", "label": "余量查询"},
                    {"id": "F31", "from": "S6", "to": "P2.3", "label": "课时核验"},
                    {"id": "F16", "from": "P2.3", "to": "E1", "label": "预约回执"},
                    {"id": "F51", "from": "P2.3", "to": "P2.4", "label": "签到清单"},
                    {"id": "F33", "from": "S7", "to": "P2.4", "label": "预约核验"},
                    {"id": "F32", "from": "P2.4", "to": "S7", "label": "消课写入"},
                    {"id": "F17", "from": "P2.4", "to": "E2", "label": "消课回执"},
                ],
            },
        ]
        for spec in l2_specs:
            page = build_dfd_page(spec)
            self.assertEqual(page.errors, [])
            shape_nodes = [n for n in page.nodes if n.kind not in ("label", "dfd_boundary")]
            # 1. Zero non-endpoint box penetrations
            for e in page.edges:
                for p0, p1 in zip(e.points, e.points[1:]):
                    for n in shape_nodes:
                        if n.uid in (e.from_uid, e.to_uid):
                            continue
                        self.assertFalse(
                            _segment_hits_box(p0, p1, (n.left, n.top, n.right, n.bottom)),
                            f"{spec['page_name']}: edge {e.label} pierces node {n.uid}",
                        )
            # 2. Zero edge-label overlaps with any shape node or sibling label
            lbl_boxes: list[tuple[str, tuple[float, float, float, float]]] = []
            for e in page.edges:
                if not e.label or e.label_pos is None:
                    continue
                lx, ly = e.label_pos
                lw = max(48.0, estimate_text_width(e.label, 10.0) + 10.0)
                box = (lx - lw * 0.5, ly - 9.0, lx + lw * 0.5, ly + 9.0)
                for n in shape_nodes:
                    self.assertFalse(
                        _rect_intersects(box, (n.left, n.top, n.right, n.bottom), pad=0.5),
                        f"{spec['page_name']}: label '{e.label}' overlaps node {n.uid}",
                    )
                lbl_boxes.append((e.label, box))
            for i in range(len(lbl_boxes)):
                for j in range(i + 1, len(lbl_boxes)):
                    self.assertFalse(
                        _rect_intersects(lbl_boxes[i][1], lbl_boxes[j][1], pad=1.0),
                        f"{spec['page_name']}: labels '{lbl_boxes[i][0]}' and '{lbl_boxes[j][0]}' overlap",
                    )

    def test_er_zero_spoke_ellipse_piercing_and_no_false_double_line(self) -> None:
        hub_member_spec = {
            "title": "会员与卡务分 E-R 校验",
            "page_name": "HubMember",
            "show_attributes": True,
            "entities": [
                {"id": "member", "name": "会员", "attributes": [{"name": "会员编号", "pk": True}, {"name": "姓名"}, {"name": "性别"}, {"name": "手机号"}]},
                {"id": "card_type", "name": "卡种", "attributes": [{"name": "卡种编码", "pk": True}, {"name": "卡种名称"}, {"name": "有效天数"}]},
                {
                    "id": "member_card",
                    "name": "会员卡",
                    "attributes": [
                        {"name": "卡号", "pk": True},
                        {"name": "开卡时间"},
                        {"name": "到期时间"},
                        {"name": "剩余次数"},
                        {"name": "储值余额"},
                        {"name": "卡状态"},
                    ],
                },
                {"id": "trans_log", "name": "消费充值流水", "attributes": [{"name": "流水号", "pk": True}, {"name": "交易类型"}, {"name": "交易金额"}]},
                {"id": "checkin", "name": "到店签到", "attributes": [{"name": "签到编号", "pk": True}, {"name": "签到时间"}, {"name": "核验结果"}]},
                {"id": "reminder", "name": "到期提醒", "attributes": [{"name": "提醒编号", "pk": True}, {"name": "提醒日期"}, {"name": "发送状态"}]},
            ],
            "relationships": [
                {"id": "r1", "name": "持有", "ends": [{"entity": "member", "card": "1"}, {"entity": "member_card", "card": "n"}]},
                {"id": "r2", "name": "属于", "ends": [{"entity": "card_type", "card": "1"}, {"entity": "member_card", "card": "n"}]},
                {"id": "r3", "name": "产生流水", "ends": [{"entity": "member_card", "card": "1"}, {"entity": "trans_log", "card": "n"}]},
                {"id": "r4", "name": "刷卡签到", "ends": [{"entity": "member_card", "card": "1"}, {"entity": "checkin", "card": "n"}]},
                {"id": "r5", "name": "生成提醒", "ends": [{"entity": "member_card", "card": "1"}, {"entity": "reminder", "card": "n"}]},
            ],
        }
        ops_spec = {
            "title": "设备报修分 E-R 校验",
            "page_name": "OpsER",
            "show_attributes": True,
            "entities": [
                {"id": "equipment", "name": "健身设备", "attributes": [{"name": "设备编号", "pk": True}, {"name": "设备名称"}, {"name": "设备状态"}]},
                {"id": "repair", "name": "故障报修单", "attributes": [{"name": "报修单号", "pk": True}, {"name": "故障描述"}, {"name": "维修状态"}]},
                {"id": "coach", "name": "教练", "attributes": [{"name": "教练编号", "pk": True}, {"name": "教练姓名"}]},
            ],
            "relationships": [
                {"id": "r_rep", "name": "报修", "ends": [{"entity": "equipment", "card": "1"}, {"entity": "repair", "card": "n"}]},
                {"id": "r_sub", "name": "报修提交", "ends": [{"entity": "coach", "card": "1"}, {"entity": "repair", "card": "n"}]},
            ],
        }

        for spec in (_sample_er_global_rich(), hub_member_spec, _sample_er_local_course(), ops_spec):
            page = build_er_page(spec)
            self.assertEqual(page.errors, [])
            attrs = [n for n in page.nodes if n.kind == "er_attribute"]
            attr_by_uid = {n.uid: n for n in attrs}
            # 1. Zero attribute spoke rays piercing any other attribute ellipse
            for e in page.edges:
                if e.style == "straight" and e.to_uid in attr_by_uid:
                    p0, p1 = e.points[0], e.points[-1]
                    for other in attrs:
                        if other.uid == e.to_uid:
                            continue
                        self.assertFalse(
                            _segment_hits_ellipse(p0, p1, other.x, other.y, other.width * 0.5, other.height * 0.5, pad=2.0),
                            f"{spec['page_name']}: spoke to '{attr_by_uid[e.to_uid].label}' pierces '{other.label}'",
                        )
            # 2. Zero tight parallel edge hugs (< 14px) that mimic double-line total participation
            er_edges = [e for e in page.edges if e.style == "orthogonal"]
            for i in range(len(er_edges)):
                s1 = list(zip(er_edges[i].points, er_edges[i].points[1:]))
                for j in range(i + 1, len(er_edges)):
                    s2 = list(zip(er_edges[j].points, er_edges[j].points[1:]))
                    for seg in s1:
                        ph, _ = _seg_parallel_conflict(seg[0], seg[1], s2, min_pitch=14.0)
                        self.assertEqual(
                            ph, 0,
                            f"{spec['page_name']}: parallel hug between {er_edges[i].from_uid}-{er_edges[i].to_uid} and {er_edges[j].from_uid}-{er_edges[j].to_uid}",
                        )
            # 3. Zero cardinality labels intersecting other E-R edges
            for i, e in enumerate(er_edges):
                if not e.begin_label or e.begin_label_pos is None:
                    continue
                cx, cy = e.begin_label_pos
                lw = max(16.0, estimate_text_width(e.begin_label, 10.5) + 4.0)
                box = (cx - lw * 0.5, cy - 7.0, cx + lw * 0.5, cy + 7.0)
                for j, o in enumerate(er_edges):
                    if i == j:
                        continue
                    for p0, p1 in zip(o.points, o.points[1:]):
                        self.assertFalse(
                            _segment_hits_rect_any(p0, p1, box, pad=1.0),
                            f"{spec['page_name']}: card '{e.begin_label}' on {e.from_uid}-{e.to_uid} clipped by {o.from_uid}-{o.to_uid}",
                        )

    def test_dfd_single_occurrence_store_not_marked_duplicate(self) -> None:
        spec = {
            "page_name": "第二层数据流程图（1层图）",
            "title": "Single vs Duplicate Store Test",
            "boundary": {"id": "P0", "name": "系统"},
            "externals": [{"id": "E1", "name": "用户", "side": "left"}],
            "processes": [
                {"id": "P1", "name": "登记"},
                {"id": "P2", "name": "审核"},
                {"id": "P3", "name": "汇总"},
            ],
            "stores": [
                {"id": "S1", "name": "共享档案"},
                {"id": "S10", "name": "唯一汇总"},
            ],
            "flows": [
                {"id": "F1", "from": "E1", "to": "P1", "label": "录入"},
                {"id": "F2", "from": "P1", "to": "S1", "label": "写入档案"},
                {"id": "F3", "from": "S1", "to": "P2", "label": "审核读取"},
                {"id": "F4", "from": "S1", "to": "P3", "label": "汇总读取"},
                {"id": "F5", "from": "P3", "to": "S10", "label": "写入汇总"},
                {"id": "F6", "from": "S10", "to": "P3", "label": "读取汇总"},
            ],
        }
        page = build_dfd_page(spec)
        self.assertEqual(page.errors, [])
        stores = [n for n in page.nodes if n.kind == "dfd_store"]
        s10_nodes = [n for n in stores if n.code == "S10"]
        s1_nodes = [n for n in stores if n.code == "S1"]
        self.assertEqual(len(s10_nodes), 1)
        self.assertFalse(s10_nodes[0].is_duplicate)
        self.assertGreaterEqual(len(s1_nodes), 2)
        self.assertTrue(all(n.is_duplicate for n in s1_nodes))

        svg = build_svg(page)
        edx = build_edx_xml([page])
        _assert_strict_monochrome(self, svg, edx, "single-vs-dup")
        s10_block = re.search(r'<g data-uid="S10" data-kind="dfd_store">(.*?)</g>', svg, re.S)
        self.assertIsNotNone(s10_block)
        self.assertEqual(len(re.findall(r"<line\b[^>]*>", s10_block.group(1))), 1)
        for n in s1_nodes:
            blk = re.search(rf'<g data-uid="{re.escape(n.uid)}" data-kind="dfd_store">(.*?)</g>', svg, re.S)
            self.assertIsNotNone(blk)
            self.assertEqual(len(re.findall(r"<line\b[^>]*>", blk.group(1))), 2)

    def test_dfd_external_has_top_left_corner_bracket(self) -> None:
        page = build_dfd_page(_sample_dfd_multi_store())
        externals = [n for n in page.nodes if n.kind == "dfd_external"]
        self.assertGreater(len(externals), 0)

        svg = build_svg(page)
        edx = build_edx_xml([page])
        _assert_strict_monochrome(self, svg, edx, "DFD-external-bracket")

        # SVG: every dfd_external group has 1 strict-square <rect> + 1 symmetric outer top-left L-bracket <path>
        for ext in externals:
            self.assertAlmostEqual(ext.width, ext.height, places=4, msg=f"External {ext.uid} is not square: {ext.width}x{ext.height}")
            blk = re.search(rf'<g data-uid="{re.escape(ext.uid)}" data-kind="dfd_external">(.*?)</g>', svg, re.S)
            self.assertIsNotNone(blk)
            rects = re.findall(r"<rect\b[^>]*>", blk.group(1))
            self.assertEqual(len(rects), 1)
            mw = re.search(r'width="([^"]+)"', rects[0])
            mh = re.search(r'height="([^"]+)"', rects[0])
            self.assertIsNotNone(mw)
            self.assertIsNotNone(mh)
            self.assertAlmostEqual(float(mw.group(1)), float(mh.group(1)), places=2)
            paths = re.findall(r'<path\b[^>]*d="([^"]+)"[^>]*stroke="#000000"', blk.group(1))
            self.assertEqual(len(paths), 1, f"External {ext.uid} missing top-left L-bracket <path>")
            coords = [float(v) for v in re.findall(r"-?\d+(?:\.\d+)?", paths[0])]
            self.assertEqual(len(coords), 6)
            # (x0, y0) -> (x1, y1) -> (x2, y2): x0 == x1 == left-6, y1 == y2 == top-6, symmetric legs
            self.assertAlmostEqual(coords[0], ext.left - 6.0, places=1)
            self.assertAlmostEqual(coords[2], ext.left - 6.0, places=1)
            self.assertAlmostEqual(coords[3], ext.top - 6.0, places=1)
            self.assertAlmostEqual(coords[5], ext.top - 6.0, places=1)
            self.assertAlmostEqual(coords[1] - ext.top, coords[4] - ext.left, places=1)
            self.assertGreater(coords[1], ext.top)
            self.assertGreater(coords[4], ext.left)
            # Stays strictly inside canvas and clear of CPoints (0.28w, 0.38h)
            self.assertGreaterEqual(coords[2], 0.0)
            self.assertGreaterEqual(coords[3], 0.0)
            self.assertLess(coords[1] - ext.top, ext.height * 0.38)
            self.assertLess(coords[4] - ext.left, ext.width * 0.28)

        # EDX: every External entity shape is strictly square and has 2 geometries (rect + symmetric top-left L-bracket)
        root = ET.fromstring(edx)
        edx_exts = [sh for sh in root.iter("Shape") if sh.attrib.get("NameU") == "External entity"]
        self.assertEqual(len(edx_exts), len(externals))
        for sh in edx_exts:
            tw = float(sh.findtext("./Transform/Width"))
            th = float(sh.findtext("./Transform/Height"))
            self.assertAlmostEqual(tw, th, places=3, msg=f"EDX External entity not square: {tw}x{th}")
            geoms = sh.findall("./Geometries/Geometry")
            self.assertEqual(len(geoms), 2, "EDX External entity must contain rect + top-left L-bracket geometry")
            bracket = geoms[1]
            self.assertEqual(bracket.findtext("NoFill"), "TRUE")
            self.assertEqual(bracket.findtext("NoLine"), "FALSE")
            self.assertEqual(bracket.findtext("Closed"), "FALSE")
            mv = bracket.find("MoveTo")
            lns = bracket.findall("LineTo")
            self.assertIsNotNone(mv)
            self.assertEqual(len(lns), 2)
            self.assertAlmostEqual(float(mv.findtext("X")), -6.0, places=2)
            self.assertAlmostEqual(float(lns[0].findtext("X")), -6.0, places=2)
            self.assertAlmostEqual(float(lns[0].findtext("Y")), -6.0, places=2)
            self.assertAlmostEqual(float(lns[1].findtext("Y")), -6.0, places=2)
            leg_y = float(mv.findtext("Y"))
            leg_x = float(lns[1].findtext("X"))
            self.assertAlmostEqual(leg_y, leg_x, places=2)
            self.assertGreater(leg_y, 0.0)
            self.assertLessEqual(leg_y, 16.0 + 1e-3)

    def test_dfd_external_square_and_process_sharp_rect_across_all_archetypes(self) -> None:
        # Cover L0 context (multi-flow external), L1 row-oriented, L2 multi-rank, and legacy "rounded" style
        l0_spec = {
            "title": "0层数据流程图",
            "page_name": "0层DFD",
            "process_style": "rounded",  # Legacy value must still render sharp-cornered rect
            "externals": [
                {"id": "E1", "name": "会员", "side": "left"},
                {"id": "E2", "name": "第三方支付平台", "side": "left"},
                {"id": "E3", "name": "管理层", "side": "right"},
            ],
            "processes": [{"id": "P0", "name": "健身房业务处理"}],
            "stores": [],
            "flows": [
                {"id": "F1", "from": "E1", "to": "P0", "label": "办卡申请"},
                {"id": "F2", "from": "P0", "to": "E1", "label": "办卡回执"},
                {"id": "F3", "from": "E1", "to": "P0", "label": "刷卡签到"},
                {"id": "F4", "from": "P0", "to": "E1", "label": "签到凭证"},
                {"id": "F5", "from": "E1", "to": "P0", "label": "约课申请"},
                {"id": "F6", "from": "E2", "to": "P0", "label": "支付回调"},
                {"id": "F7", "from": "P0", "to": "E3", "label": "日度报表"},
                {"id": "F8", "from": "E3", "to": "P0", "label": "查询指令"},
            ],
        }
        l2_multi_ext = {
            "title": "2层多外部实体测试",
            "page_name": "2层DFD-P1",
            "boundary": {"id": "P1", "label": "P1 会员管理"},
            "externals": [
                {"id": "E1", "name": "会员", "side": "left"},
                {"id": "E2", "name": "第三方支付", "side": "left"},
                {"id": "E3", "name": "设备维修公司", "side": "right"},
                {"id": "E4", "name": "管理层", "side": "right"},
            ],
            "processes": [
                {"id": "P1.1", "name": "开卡登记"},
                {"id": "P1.2", "name": "储值结算"},
                {"id": "P1.3", "name": "报表输出"},
            ],
            "stores": [{"id": "S1", "name": "会员档案", "inside_boundary": False}],
            "flows": [
                {"id": "F1", "from": "E1", "to": "P1.1", "label": "开卡申请"},
                {"id": "F2", "from": "P1.1", "to": "P1.2", "label": "待支付单"},
                {"id": "F3", "from": "E2", "to": "P1.2", "label": "支付通知"},
                {"id": "F4", "from": "P1.2", "to": "S1", "label": "写入档案"},
                {"id": "F5", "from": "P1.2", "to": "P1.3", "label": "结算汇总"},
                {"id": "F6", "from": "P1.3", "to": "E3", "label": "通知单"},
                {"id": "F7", "from": "P1.3", "to": "E4", "label": "汇总报表"},
            ],
        }
        spec_list = [
            ("L0-context", l0_spec),
            ("L1-row", _sample_dfd_multi_store()),
            ("L2-multi-rank", l2_multi_ext),
        ]
        for sp in [
            *sorted((EDRAW_DIR / "examples").glob("sample_dfd_*.json")),
            *sorted((ROOT / "scripts" / "qa" / "examples" / "valid_project").glob("dfd_*.json")),
        ]:
            spec_list.append((sp.name, json.loads(sp.read_text(encoding="utf-8"))))

        for name, spec in spec_list:
            page = build_dfd_page(spec)
            self.assertEqual(page.errors, [], f"{name} errors: {page.errors}")
            svg = build_svg(page)
            edx = build_edx_xml([page])
            root = ET.fromstring(edx)

            # 1. Every dfd_external must be strictly square and non-overlapping with sibling externals
            exts = [n for n in page.nodes if n.kind == "dfd_external"]
            for i, ext in enumerate(exts):
                self.assertAlmostEqual(
                    ext.width, ext.height, places=4,
                    msg=f"{name}:{ext.uid} external not strictly square ({ext.width}x{ext.height})",
                )
                for other in exts[i + 1 :]:
                    self.assertFalse(
                        _rect_intersects(
                            (ext.left, ext.top, ext.right, ext.bottom),
                            (other.left, other.top, other.right, other.bottom),
                            pad=12.0,
                        ),
                        f"{name}: external squares {ext.uid} and {other.uid} overlap or crowd",
                    )

            for sh in root.iter("Shape"):
                if sh.attrib.get("NameU") == "External entity":
                    tw = float(sh.findtext("./Transform/Width"))
                    th = float(sh.findtext("./Transform/Height"))
                    self.assertAlmostEqual(tw, th, places=3, msg=f"{name}: EDX External entity {tw}x{th} not square")

            # 2. Every dfd_process must be a sharp-cornered rectangle (zero rx/ry in SVG, zero CurveTo in EDX)
            procs = [n for n in page.nodes if n.kind == "dfd_process"]
            self.assertGreater(len(procs), 0, f"{name}: expected at least one dfd_process")
            for proc in procs:
                blk = re.search(rf'<g data-uid="{re.escape(proc.uid)}" data-kind="dfd_process">(.*?)</g>', svg, re.S)
                self.assertIsNotNone(blk)
                rects = re.findall(r"<rect\b[^>]*>", blk.group(1))
                self.assertEqual(len(rects), 1)
                self.assertNotIn("rx=", rects[0], f"{name}:{proc.uid} SVG process box must not have rounded rx")
                self.assertNotIn("ry=", rects[0], f"{name}:{proc.uid} SVG process box must not have rounded ry")

            edx_procs = [sh for sh in root.iter("Shape") if sh.attrib.get("NameU") == "Process"]
            self.assertEqual(len(edx_procs), len(procs))
            for sh in edx_procs:
                geoms = sh.findall("./Geometries/Geometry")
                self.assertGreaterEqual(len(geoms), 1)
                outer = geoms[0]
                self.assertEqual(outer.findall("CurveTo"), [], f"{name}: EDX Process must not use rounded CurveTo")
                self.assertEqual(len(outer.findall("LineTo")), 4, f"{name}: EDX Process outer geometry must be 4-side rect")

            # 3. Dashed boundary border rect in SVG also has sharp corners (parity with EDX)
            for b_blk in re.findall(r'<g data-uid="[^"]+" data-kind="dfd_boundary">(.*?)</g>', svg, re.S):
                b_rects = re.findall(r"<rect\b[^>]*>", b_blk)
                self.assertGreaterEqual(len(b_rects), 1)
                self.assertNotIn("rx=", b_rects[0])
                self.assertNotIn("ry=", b_rects[0])

    def test_dfd_external_bracket_clears_left_edge_arrows_on_examples(self) -> None:
        spec_paths = [
            *sorted((EDRAW_DIR / "examples").glob("sample_dfd_*.json")),
            *sorted((ROOT / "scripts" / "qa" / "examples" / "valid_project").glob("dfd_*.json")),
        ]
        self.assertGreaterEqual(len(spec_paths), 5)
        for sp in spec_paths:
            spec = json.loads(sp.read_text(encoding="utf-8"))
            # Verify page_name & title do not mix 第一层/第二层/第三层 with 0层/1层/2层
            pn, tt = spec.get("page_name", ""), spec.get("title", "")
            if "0层" in pn or "1层" in pn or "2层" in pn:
                for bad_tok in ("第一层", "第二层", "第三层"):
                    self.assertNotIn(bad_tok, tt, f"{sp.name} mixes page_name='{pn}' with title='{tt}'")

            page = build_dfd_page(spec)
            nodes = {n.uid: n for n in page.nodes}
            for e in page.edges:
                for uid, pt in ((e.from_uid, e.points[0]), (e.to_uid, e.points[-1])):
                    n = nodes.get(uid)
                    if n and n.kind == "dfd_external" and abs(pt[0] - n.left) < 1.0:
                        leg_y = min(16.0, min(n.width, n.height) * 0.20)
                        bracket_bottom = n.top + leg_y
                        self.assertGreaterEqual(
                            pt[1] - bracket_bottom, 5.0,
                            f"{sp.name} {uid} flow '{e.label}' y={pt[1]:.1f} too close to L-bracket bottom {bracket_bottom:.1f}",
                        )

    def test_spec_parity_fixes_boundary_straight_underline_dashed_lane_ledger(self) -> None:
        from model import DiagramPage, EdgeConnector, NodeShape, build_standard_cpoints
        from svg_writer import _svg_text_lines

        # 1. Long dfd_boundary title in .edx gets back_halo and is not capped at 320.0
        long_title = "P1 非常长的父处理模块名称用于验证边界标题不会被三百二十像素截断"
        bnode = NodeShape(
            uid="P1", edraw_id=10, kind="dfd_boundary", x=400.0, y=220.0,
            width=700.0, height=360.0, label=long_title, font_size=12.0, bold=True,
        )
        # 2. Code-less tfd_ledger has NO extra x=10 bar (distinct from dup dfd_store ||)
        ledger = NodeShape(
            uid="L1", edraw_id=11, kind="tfd_ledger", x=200.0, y=160.0,
            width=120.0, height=52.0, label="台账存档",
            cpoints=build_standard_cpoints(120.0, 52.0, "tfd_ledger"),
        )
        # 3. Default header_width tfd_lane matches between .edx and .svg (min(120, w*0.16))
        lane = NodeShape(
            uid="LN1", edraw_id=12, kind="tfd_lane", x=400.0, y=340.0,
            width=600.0, height=100.0, label="业务科室", header_width=0.0,
        )
        # 4. Dashed nodes render stroke-dasharray in SVG across all kinds
        dashed_nodes = [
            NodeShape(uid=f"D_{k}", edraw_id=20 + i, kind=k, x=150.0 + i * 80.0, y=500.0,
                      width=64.0, height=42.0, label=k, dashed=True,
                      cpoints=build_standard_cpoints(64.0, 42.0, k))
            for i, k in enumerate(("er_entity", "er_relationship", "tfd_actor", "tfd_action", "tfd_decision", "tfd_document", "tfd_ledger", "tfd_card", "tfd_lane"))
        ]
        # 5. PK attribute renders single explicit underline (no text-decoration="underline")
        pk_attr = NodeShape(
            uid="A_pk", edraw_id=40, kind="er_attribute", x=200.0, y=260.0,
            width=96.0, height=42.0, label="会员编号", underline=True,
            cpoints=build_standard_cpoints(96.0, 42.0, "er_attribute"),
        )
        # 6. Straight connector in .edx respects label_pos/begin_label_pos/end_label_pos
        straight_edge = EdgeConnector(
            edraw_id=50, from_uid="L1", to_uid="A_pk", from_shape_id=11, to_shape_id=40,
            from_cp_id=3, to_cp_id=1, points=[(200.0, 186.0), (200.0, 239.0)],
            style="straight", label="关联标签说明文字", begin_label="1", end_label="n",
            label_pos=(230.0, 212.5), begin_label_pos=(218.0, 195.0), end_label_pos=(222.0, 230.0),
        )
        page = DiagramPage(
            name="parity", title="parity", width=1188.0, height=840.0,
            nodes=[bnode, ledger, lane, pk_attr, *dashed_nodes],
            edges=[straight_edge],
        )
        svg = build_svg(page)
        edx = build_edx_xml([page])
        _assert_strict_monochrome(self, svg, edx, "parity")
        root = ET.fromstring(edx)

        # Boundary checks
        sh_b = next(sh for sh in root.iter("Shape") if sh.attrib.get("ID") == "10")
        b_txt = sh_b.find("./Texts/Text[@ID='1']")
        self.assertEqual(b_txt.findtext("./TextFormat/TextFormatMask"), "32768")
        self.assertEqual(b_txt.findtext("./TextFormat/FontBackColor"), "#FFFFFFFF")
        self.assertGreater(float(b_txt.findtext("./Transform/Width")), 320.0)

        # Code-less ledger checks (2 geoms in edx: fill + U-frame; 0 inner <line> in svg)
        sh_l = next(sh for sh in root.iter("Shape") if sh.attrib.get("ID") == "11")
        self.assertEqual(len(sh_l.findall("./Geometries/Geometry")), 2)
        l_blk = re.search(r'<g data-uid="L1" data-kind="tfd_ledger">(.*?)</g>', svg, re.S)
        self.assertEqual(re.findall(r"<line\b[^>]*>", l_blk.group(1)), [])

        # Lane default header_width matches (min(120, 600*0.16) == 96.0)
        sh_ln = next(sh for sh in root.iter("Shape") if sh.attrib.get("ID") == "12")
        ln_x = float(sh_ln.findall("./Geometries/Geometry")[1].findtext("./MoveTo/X"))
        self.assertAlmostEqual(ln_x, 96.0, places=2)
        ln_blk = re.search(r'<g data-uid="LN1" data-kind="tfd_lane">(.*?)</g>', svg, re.S)
        self.assertIn('width="96"', ln_blk.group(1))

        # Dashed rendering across all kinds in SVG
        for dn in dashed_nodes:
            blk = re.search(rf'<g data-uid="{re.escape(dn.uid)}" data-kind="{dn.kind}">(.*?)</g>', svg, re.S)
            self.assertIsNotNone(blk)
            self.assertIn('stroke-dasharray="6,4"', blk.group(1), f"{dn.kind} missing stroke-dasharray")

        # Single underline for PK in SVG + anchor="end" check
        pk_blk = re.search(r'<g data-uid="A_pk" data-kind="er_attribute">(.*?)</g>', svg, re.S)
        self.assertNotIn('text-decoration="underline"', pk_blk.group(1))
        self.assertEqual(len(re.findall(r"<line\b[^>]*>", pk_blk.group(1))), 1)
        end_svg = _svg_text_lines(100.0, 50.0, "主码", font_px=14.0, underline=True, anchor="end")
        self.assertNotIn('text-decoration="underline"', end_svg)
        m_ul = re.search(r'<line x1="([^"]+)" y1="[^"]+" x2="([^"]+)"', end_svg)
        self.assertIsNotNone(m_ul)
        self.assertAlmostEqual(float(m_ul.group(2)), 100.0, places=1)
        self.assertLess(float(m_ul.group(1)), 100.0)

        # Straight edge local coordinates in .edx (bx=200, by=186, angle=+90 deg -> (wx-200, wy-186) rotated -90: local_x=wy-186, local_y=-(wx-200))
        sh_e = next(sh for sh in root.iter("Shape") if sh.attrib.get("ID") == "50")
        t1 = sh_e.find("./Texts/Text[@ID='1']")
        t2 = sh_e.find("./Texts/Text[@ID='2']")
        t3 = sh_e.find("./Texts/Text[@ID='3']")
        self.assertAlmostEqual(float(t1.findtext("./Transform/GPinX")), 9.0, places=1)
        self.assertAlmostEqual(float(t1.findtext("./Transform/GPinY")), -18.0, places=1)
        self.assertAlmostEqual(float(t2.findtext("./Transform/GPinX")), 26.5, places=1)
        self.assertAlmostEqual(float(t2.findtext("./Transform/GPinY")), -30.0, places=1)
        self.assertAlmostEqual(float(t3.findtext("./Transform/GPinX")), 44.0, places=1)
        self.assertAlmostEqual(float(t3.findtext("./Transform/GPinY")), -22.0, places=1)
        self.assertGreater(float(t2.findtext("./Transform/Width")), 100.0)

    def test_dfd_l2_boundary_title_box_not_pierced(self) -> None:
        # Mirror P1/P2 topologies where top-mounted stores sit directly above the parent title bar
        p1_spec = {
            "title": "会员办卡与签到管理细化（2层图——P1）",
            "page_name": "第二层——P1",
            "boundary": {"id": "P1", "label": "P1 会员办卡与签到管理"},
            "externals": [{"id": "E1", "name": "会员", "side": "left"}, {"id": "E3", "name": "前台", "side": "left"}],
            "processes": [
                {"id": "P1.1", "name": "办理开卡与变更"},
                {"id": "P1.2", "name": "处理储值充值与流水"},
                {"id": "P1.3", "name": "登记访客单次体验"},
                {"id": "P1.4", "name": "核验到店刷卡签到"},
            ],
            "stores": [
                {"id": "S1", "name": "会员与卡种档案", "inside_boundary": False},
                {"id": "S2", "name": "充值与消费流水", "inside_boundary": False},
                {"id": "S3", "name": "访客体验记录", "inside_boundary": False},
                {"id": "S4", "name": "到店签到记录", "inside_boundary": False},
            ],
            "flows": [
                {"id": "F1", "from": "E1", "to": "P1.1", "label": "办卡申请"},
                {"id": "F48", "from": "P1.1", "to": "P1.2", "label": "开卡指令"},
                {"id": "F19", "from": "P1.1", "to": "S1", "label": "会员写入"},
                {"id": "F21", "from": "P1.2", "to": "S2", "label": "充值流水"},
                {"id": "F2", "from": "P1.2", "to": "E1", "label": "消费回执"},
                {"id": "F7", "from": "E3", "to": "P1.3", "label": "访客登记"},
                {"id": "F22", "from": "P1.3", "to": "S3", "label": "体验明细"},
                {"id": "F8", "from": "P1.3", "to": "E3", "label": "体验凭证"},
                {"id": "F3", "from": "E1", "to": "P1.4", "label": "刷卡签到"},
                {"id": "F20", "from": "S1", "to": "P1.4", "label": "卡效校验"},
                {"id": "F23", "from": "P1.4", "to": "S4", "label": "签到流水"},
                {"id": "F4", "from": "P1.4", "to": "E1", "label": "签到反馈"},
            ],
        }
        p2_spec = {
            "title": "课程售卖与预约消课管理细化（2层图——P2）",
            "page_name": "第二层——P2",
            "boundary": {"id": "P2", "label": "P2 课程售卖与预约消课管理"},
            "externals": [{"id": "E1", "name": "会员", "side": "left"}, {"id": "E2", "name": "教练", "side": "right"}],
            "processes": [
                {"id": "P2.1", "name": "发布课程与排课"},
                {"id": "P2.2", "name": "办理课程售卖"},
                {"id": "P2.3", "name": "处理线上预约"},
                {"id": "P2.4", "name": "核验上课签到与消课"},
            ],
            "stores": [
                {"id": "S1", "name": "会员与卡种档案", "inside_boundary": False},
                {"id": "S2", "name": "充值与消费流水", "inside_boundary": False},
                {"id": "S5", "name": "课程与排课档案", "inside_boundary": False},
                {"id": "S6", "name": "课程售卖与购课记录", "inside_boundary": False},
                {"id": "S7", "name": "预约与消课记录", "inside_boundary": False},
                {"id": "S8", "name": "教练排班档案", "inside_boundary": False},
            ],
            "flows": [
                {"id": "F9", "from": "E2", "to": "P2.1", "label": "排课申请"},
                {"id": "F27", "from": "S8", "to": "P2.1", "label": "可用排班"},
                {"id": "F28", "from": "P2.1", "to": "S5", "label": "排课写入"},
                {"id": "F49", "from": "P2.1", "to": "P2.4", "label": "签到通知"},
                {"id": "F5", "from": "E1", "to": "P2.2", "label": "购课请求"},
                {"id": "F24", "from": "S1", "to": "P2.2", "label": "余额核验"},
                {"id": "F25", "from": "P2.2", "to": "S1", "label": "扣款更新"},
                {"id": "F26", "from": "P2.2", "to": "S2", "label": "购课流水"},
                {"id": "F30", "from": "P2.2", "to": "S6", "label": "订单写入"},
                {"id": "F50", "from": "P2.2", "to": "P2.3", "label": "资格转发"},
                {"id": "F29", "from": "S5", "to": "P2.3", "label": "余量查询"},
                {"id": "F31", "from": "S6", "to": "P2.3", "label": "课时核验"},
                {"id": "F16", "from": "P2.3", "to": "E1", "label": "预约回执"},
                {"id": "F51", "from": "P2.3", "to": "P2.4", "label": "签到清单"},
                {"id": "F33", "from": "S7", "to": "P2.4", "label": "预约核验"},
                {"id": "F32", "from": "P2.4", "to": "S7", "label": "消课写入"},
                {"id": "F17", "from": "P2.4", "to": "E2", "label": "消课回执"},
            ],
        }
        for spec in (p1_spec, p2_spec):
            page = build_dfd_page(spec)
            self.assertEqual(page.errors, [])
            bnode = next(n for n in page.nodes if n.kind == "dfd_boundary")
            bt_w = estimate_text_width(bnode.label, bnode.font_size)
            title_box = (bnode.left + 8.0, bnode.top, bnode.left + 14.0 + bt_w + 4.0, bnode.top + 24.0)
            for e in page.edges:
                for p0, p1 in zip(e.points, e.points[1:]):
                    self.assertFalse(
                        _segment_hits_box(p0, p1, title_box),
                        f"{spec['page_name']}: edge {e.label} ({p0}->{p1}) pierces boundary title box {title_box}",
                    )

    def test_tfd_routes_stay_inside_top_swimlane_boundary(self) -> None:
        spec = {
            "title": "设备登记与故障报修业务流程图（TFD-3）",
            "page_name": "TFD-3",
            "roles": [
                {"id": "ops", "name": "前台与运营人员"},
                {"id": "maint", "name": "设备维修人员"},
                {"id": "mgr", "name": "管理层"},
            ],
            "nodes": [
                {"id": "A1", "type": "action", "role": "ops", "name": "采购设备建档"},
                {"id": "L1", "type": "ledger", "role": "ops", "code": "S9", "name": "设备档案"},
                {"id": "A2", "type": "action", "role": "ops", "name": "巡检登记故障"},
                {"id": "L2", "type": "ledger", "role": "ops", "code": "S11", "name": "维修工单记录"},
                {"id": "D1", "type": "document", "role": "ops", "name": "故障报修派单"},
                {"id": "A3", "type": "action", "role": "maint", "name": "接单检修设备"},
                {"id": "Q1", "type": "decision", "role": "maint", "name": "修复合格？"},
                {"id": "A4", "type": "action", "role": "maint", "name": "反馈完工记录"},
                {"id": "A5", "type": "action", "role": "maint", "name": "申请报废停用"},
                {"id": "A6", "type": "action", "role": "ops", "name": "验收更新状态"},
                {"id": "C1", "type": "card", "role": "mgr", "name": "设备完好率报表"},
            ],
            "flows": [
                {"from": "A1", "to": "L1"},
                {"from": "A2", "to": "D1"},
                {"from": "A2", "to": "L1", "dashed": True, "label": "状态置维修中"},
                {"from": "A2", "to": "L2", "dashed": True, "label": "新建工单"},
                {"from": "D1", "to": "A3", "label": "派单"},
                {"from": "A3", "to": "Q1"},
                {"from": "Q1", "to": "A4", "label": "已修复"},
                {"from": "Q1", "to": "A5", "label": "需报废"},
                {"from": "A4", "to": "A6"},
                {"from": "A5", "to": "A6"},
                {"from": "A6", "to": "L1", "label": "更新状态"},
                {"from": "A6", "to": "L2", "dashed": True, "label": "工单结单"},
                {"from": "L1", "to": "C1", "dashed": True, "label": "设备汇总"},
                {"from": "L2", "to": "C1", "dashed": True, "label": "报修统计"},
            ],
        }
        page = build_tfd_page(spec)
        self.assertEqual(page.errors, [])
        lanes = [n for n in page.nodes if n.kind == "tfd_lane"]
        top_lane_y = min(ln.top for ln in lanes)
        for e in page.edges:
            for x, y in e.points:
                self.assertGreaterEqual(
                    y, top_lane_y + 1.0,
                    f"TFD edge {e.from_uid}->{e.to_uid} ({e.label}) escaped above top swimlane ({y:.1f} < {top_lane_y:.1f})",
                )
            if e.label_pos is not None:
                self.assertGreaterEqual(
                    e.label_pos[1], top_lane_y + 4.0,
                    f"TFD label '{e.label}' escaped above top swimlane ({e.label_pos[1]:.1f} < {top_lane_y:.1f})",
                )

    def test_er_video_rules_self_rel_ternary_mnp_straight_ports_and_schema(self) -> None:
        """Verify Video 2.1/2.2 E-R rules: m:n:p ternary schema, parallel self-rel, zero horizontal jogs."""
        qa_dir = ROOT / "scripts" / "qa"
        if str(qa_dir) not in sys.path:
            sys.path.insert(0, str(qa_dir))
        from json_schema import validate_against_schema

        factory_spec = {
            "title": "某工厂物资管理——Chen 氏 E-R 图",
            "page_name": "工厂物资管理",
            "show_attributes": True,
            "entities": [
                {"id": "supplier", "name": "供应商", "attributes": [{"name": "供应商号", "pk": True}, {"name": "姓名"}, {"name": "地址"}]},
                {"id": "project", "name": "项目", "attributes": [{"name": "项目号", "pk": True}, {"name": "预算"}, {"name": "开工日期"}]},
                {"id": "part", "name": "零件", "attributes": [{"name": "零件号", "pk": True}, {"name": "名称"}, {"name": "规格"}]},
                {"id": "warehouse", "name": "仓库", "attributes": [{"name": "仓库号", "pk": True}, {"name": "面积"}]},
                {"id": "staff", "name": "职工", "attributes": [{"name": "职工号", "pk": True}, {"name": "姓名"}, {"name": "职称"}]},
            ],
            "relationships": [
                {"id": "supply", "name": "供应", "ends": [{"entity": "supplier", "card": "m"}, {"entity": "project", "card": "n"}, {"entity": "part", "card": "p"}], "attributes": [{"name": "供应量"}]},
                {"id": "store", "name": "存放", "ends": [{"entity": "warehouse", "card": "m"}, {"entity": "part", "card": "n"}], "attributes": [{"name": "库存量"}]},
                {"id": "work", "name": "工作", "ends": [{"entity": "warehouse", "card": "1"}, {"entity": "staff", "card": "n"}]},
                {"id": "lead", "name": "领导", "ends": [{"entity": "staff", "card": "1"}, {"entity": "staff", "card": "n"}]},
            ],
        }
        # 1. JSON Schema must accept ternary cardinality 'p'
        schema_diags = validate_against_schema(factory_spec, "er")
        self.assertEqual(schema_diags, [], f"Ternary m:n:p rejected by er.schema.json: {schema_diags}")

        page = build_er_page(factory_spec)
        self.assertEqual(page.errors, [])
        self.assertEqual(page.warnings, [])
        svg = build_svg(page)
        edx = build_edx_xml([page])
        ET.fromstring(svg)
        ET.fromstring(edx)
        _assert_strict_monochrome(self, svg, edx, "factory-video-2.1")

        # 2. Self-relationship (staff <-> lead) must have 2 distinct parallel straight legs, never piercing staff or lead
        nodes_by_uid = {n.uid: n for n in page.nodes}
        staff = nodes_by_uid["staff"]
        lead = nodes_by_uid["lead"]
        lead_edges = [e for e in page.edges if e.from_uid == "staff" and e.to_uid == "lead"]
        self.assertEqual(len(lead_edges), 2)
        self.assertNotEqual(lead_edges[0].from_cp_id, lead_edges[1].from_cp_id)
        self.assertNotEqual(lead_edges[0].to_cp_id, lead_edges[1].to_cp_id)
        for le in lead_edges:
            self.assertEqual(len(le.points), 2, f"Self-rel leg should be a clean straight line, got {le.points}")
            self.assertTrue(_is_orthogonal(le.points))
            # Midpoint must sit strictly outside both staff and lead interiors
            mx = (le.points[0][0] + le.points[1][0]) * 0.5
            my = (le.points[0][1] + le.points[1][1]) * 0.5
            self.assertFalse(staff.left + 1 < mx < staff.right - 1 and staff.top + 1 < my < staff.bottom - 1)
            self.assertFalse(lead.left + 1 < mx < lead.right - 1 and lead.top + 1 < my < lead.bottom - 1)

        # 3. Same-row horizontal Entity <-> Relationship edges must be dead-straight (zero Height*0.56 staircase jog)
        for e in page.edges:
            if e.style != "orthogonal":
                continue
            u, v = nodes_by_uid[e.from_uid], nodes_by_uid[e.to_uid]
            if abs(u.y - v.y) < 1.0 and len(e.points) == 2:
                self.assertAlmostEqual(e.points[0][1], e.points[1][1], places=2)

        # 4. Textbook P226-227 attribute text export (MD + Typst)
        md_txt = format_er_attributes_text([factory_spec], fmt="md")
        typ_txt = format_er_attributes_text([factory_spec], fmt="typ")
        self.assertIn("**供应商**（<u>供应商号</u>，姓名，地址）", md_txt)
        self.assertIn("**供应**（供应量）", md_txt)
        self.assertIn("*仓库*（#underline[仓库号]，面积）", typ_txt)
        self.assertIn("*存放*（库存量）", typ_txt)

    def test_er_video_semantic_warnings_and_hub_cpoint_distribution(self) -> None:
        """Verify Video 2.1/2.2 semantic warnings and hub multi-port distribution."""
        # Standalone single-entity attribute diagram (explicitly banned in Video 2.2)
        solo = build_er_page({
            "title": "孤立实体反例",
            "entities": [{"id": "s", "name": "学生", "attributes": [{"name": "学号", "pk": True}]}],
            "relationships": [],
        })
        self.assertTrue(any("不含任何联系" in w for w in solo.warnings), solo.warnings)

        # Non-standard cardinality letters (1:m, p:n), missing card, isolated entity, duplicate M:N name
        bad = build_er_page({
            "title": "规范告警测试",
            "show_attributes": False,
            "entities": [
                {"id": "a", "name": "实体A"},
                {"id": "b", "name": "实体B"},
                {"id": "c", "name": "实体C"},
                {"id": "iso", "name": "孤立实体"},
            ],
            "relationships": [
                {"id": "r1", "name": "关联1", "ends": [{"entity": "a", "card": "1"}, {"entity": "b", "card": "m"}]},
                {"id": "r2", "name": "重名多对多", "ends": [{"entity": "a", "card": "p"}, {"entity": "c", "card": "n"}]},
                {"id": "r3", "name": "重名多对多", "ends": [{"entity": "b", "card": "m"}, {"entity": "c", "card": "n"}]},
                {"id": "r4", "name": "漏基数", "ends": [{"entity": "a", "card": ""}, {"entity": "b", "card": "1"}]},
            ],
        })
        joined = "\n".join(bad.warnings)
        self.assertIn("1:n", joined)
        self.assertIn("m:n", joined)
        self.assertIn("未标注联系类型", joined)
        self.assertIn("孤立实体", joined)
        self.assertIn("重名", joined)

        # Hub entity with 10 relationships: zero shared CPoints on any single side of hub
        hub_spec = {
            "title": "校园卡管理系统——全局 E-R 图",
            "show_attributes": False,
            "entities": [{"id": "stu", "name": "学生"}] + [{"id": f"e{i}", "name": f"账单记录{i}"} for i in range(1, 11)],
            "relationships": [
                {"id": f"r{i}", "name": f"图书馆业务{i}", "ends": [{"entity": "stu", "card": "1"}, {"entity": f"e{i}", "card": "n"}]}
                for i in range(1, 11)
            ],
        }
        hub_page = build_er_page(hub_spec)
        self.assertEqual(hub_page.errors, [])
        self.assertEqual(hub_page.warnings, [])
        stu_cps = [e.from_cp_id for e in hub_page.edges if e.from_uid == "stu"]
        self.assertEqual(len(stu_cps), len(set(stu_cps)), f"Hub entity reused CPoints: {stu_cps}")
        ET.fromstring(build_edx_xml([hub_page]))
        ET.fromstring(build_svg(hub_page))

    def test_er_strict_port_normals_and_no_border_hugging(self) -> None:
        """Every orthogonal E-R edge must exit/enter strictly along its port outward normal (no border-hugging hooks)."""
        diag_spec = {
            "title": "对角联系出线法向回归测试",
            "page_name": "DiagNormal",
            "show_attributes": False,
            "entities": [
                {"id": "member", "name": "会员"},
                {"id": "checkin", "name": "到店签到记录"},
                {"id": "course", "name": "课程"},
                {"id": "card", "name": "会员卡"},
            ],
            "relationships": [
                {"id": "r_checkin", "name": "到店签到", "ends": [{"entity": "member", "card": "1"}, {"entity": "checkin", "card": "n"}]},
                {"id": "r_reserve", "name": "预约消课", "ends": [{"entity": "member", "card": "m"}, {"entity": "course", "card": "n"}]},
                {"id": "r_hold", "name": "办理持有", "ends": [{"entity": "member", "card": "1"}, {"entity": "card", "card": "n"}]},
            ],
        }
        valid_global = json.loads((ROOT / "scripts" / "qa" / "examples" / "valid_project" / "er_global.json").read_text(encoding="utf-8"))
        for label, spec in (
            ("diag_spec", diag_spec),
            ("valid_project_er_global", valid_global),
            ("sample_er_global_rich", _sample_er_global_rich()),
            ("sample_er_local_course", _sample_er_local_course()),
        ):
            page = build_er_page(spec)
            self.assertEqual(page.errors, [])
            nodes = {n.edraw_id: n for n in page.nodes}
            er_edges = [e for e in page.edges if e.style == "orthogonal"]
            for e in er_edges:
                fn, tn = nodes[e.from_shape_id], nodes[e.to_shape_id]
                fcp = next(c for c in fn.cpoints if c.id == e.from_cp_id)
                tcp = next(c for c in tn.cpoints if c.id == e.to_cp_id)
                v = _port_normal_violations(e.points, fcp.side.split("_")[0], tcp.side.split("_")[0])
                self.assertEqual(
                    v, 0,
                    f"{label}: {fn.label}({fcp.side}) -> {tn.label}({tcp.side}) violates port normal: {e.points}",
                )
            # Also verify no tight parallel hug (< 14px) on the diagonal hub case
            if label == "diag_spec":
                for i in range(len(er_edges)):
                    s1 = list(zip(er_edges[i].points, er_edges[i].points[1:]))
                    for j in range(i + 1, len(er_edges)):
                        s2 = list(zip(er_edges[j].points, er_edges[j].points[1:]))
                        for seg in s1:
                            ph, _ = _seg_parallel_conflict(seg[0], seg[1], s2, min_pitch=14.0)
                            self.assertEqual(ph, 0, f"diag_spec parallel hug: {er_edges[i].from_uid}-{er_edges[i].to_uid} vs {er_edges[j].from_uid}-{er_edges[j].to_uid}")

    def test_er_local_below_diagram_attribute_textbox(self) -> None:
        """Local skeleton E-R diagrams auto-render a clean below-diagram attribute text box with native PK underlines."""
        local_spec = {
            "title": "课程预约域——分 E-R 图",
            "page_name": "分ER-课程",
            "role": "local",
            "show_attributes": False,
            "entities": [
                {"id": "stu", "name": "学生", "attributes": [{"name": "学号", "pk": True}, {"name": "姓名"}, {"name": "性别"}]},
                {"id": "crs", "name": "课程", "attributes": [{"name": "课程号", "pk": True}, {"name": "课程名"}, {"name": "学分"}]},
            ],
            "relationships": [
                {
                    "id": "r_sc",
                    "name": "选修",
                    "ends": [{"entity": "stu", "card": "m"}, {"entity": "crs", "card": "n"}],
                    "attributes": [{"name": "选课号", "pk": True}, {"name": "成绩"}],
                }
            ],
        }
        page = build_er_page(local_spec)
        self.assertEqual(page.errors, [])
        box_nodes = [n for n in page.nodes if n.kind == "er_attr_box"]
        self.assertEqual(len(box_nodes), 1)
        box = box_nodes[0]
        self.assertIn("学生</b>实体的属性：<u>学号</u>", box.label)
        self.assertIn("选修</b>联系的属性：<u>选课号</u>", box.label)
        diag_bottom = max(n.bottom for n in page.nodes if n.kind in ("er_entity", "er_relationship"))
        self.assertGreater(box.top, diag_bottom + 12.0)

        svg = build_svg(page)
        edx = build_edx_xml([page])
        ET.fromstring(svg)
        ET.fromstring(edx)
        _assert_strict_monochrome(self, svg, edx, "LocalAttrBox")
        # Native RTF underline inside .edx and explicit crisp underline <line> inside .svg
        self.assertIn(r"\ul\f1", edx)
        self.assertIn(r"\ulnone", edx)
        self.assertIn('stroke-width="0.95"', svg)

        # Global E-R diagram must stay pure skeleton (no bottom attribute text box by default)
        global_spec = dict(local_spec, title="全局 E-R 图", page_name="GlobalER", role="global")
        gpage = build_er_page(global_spec)
        self.assertEqual([n for n in gpage.nodes if n.kind == "er_attr_box"], [])


if __name__ == "__main__":
    unittest.main()
