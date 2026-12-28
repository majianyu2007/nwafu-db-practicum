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
from layout_er import _seg_parallel_conflict, _segment_hits_ellipse, _segment_hits_rect_any, build_er_page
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

            # Node titles >= 11pt (renders >= 14px in SVG) and strokes >= 1.6px (except lane border/title)
            for node in page.nodes:
                if node.kind in ("label", "dfd_boundary", "tfd_lane", "er_attribute"):
                    continue
                self.assertGreaterEqual(node.font_size, 11.5, f"{page.name}:{node.uid} font too small")
                self.assertGreaterEqual(node.stroke_width, 1.6, f"{page.name}:{node.uid} stroke too thin")

            # Edge labels >= 10pt (~12.4px SVG)
            for edge in page.edges:
                if edge.label or edge.begin_label or edge.end_label:
                    self.assertGreaterEqual(edge.font_size, 10.0)
                    self.assertGreaterEqual(edge.stroke_width, 1.6)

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
        self.assertIn('fill="#FDE68A"', svg)
        edx = build_edx_xml([page])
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
        dup_bars = [
            sh for sh in root.iter("Shape")
            if sh.attrib.get("NameU") == "Duplicate store bar"
        ]
        self.assertEqual(len(dup_bars), sum(1 for st in stores if st.is_duplicate))
        for bar in dup_bars:
            fill_color = bar.find("./ShapeFormat/FillFormat/Color")
            self.assertIsNotNone(fill_color)
            self.assertEqual(fill_color.attrib.get("Value"), "#FFFDE68A")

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
        s10_block = re.search(r'<g data-uid="S10" data-kind="dfd_store">(.*?)</g>', svg, re.S)
        self.assertIsNotNone(s10_block)
        self.assertNotIn("#FDE68A", s10_block.group(1))
        for n in s1_nodes:
            blk = re.search(rf'<g data-uid="{re.escape(n.uid)}" data-kind="dfd_store">(.*?)</g>', svg, re.S)
            self.assertIsNotNone(blk)
            self.assertIn("#FDE68A", blk.group(1))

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


if __name__ == "__main__":
    unittest.main()
