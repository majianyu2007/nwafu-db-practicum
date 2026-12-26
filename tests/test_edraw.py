"""Unit tests for Edraw 7.0 (.edx) and SVG readability, layout, and visual-norm fixes."""

from __future__ import annotations

import json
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
from layout_dfd import build_dfd_page
from layout_er import build_er_page
from layout_tfd import build_tfd_page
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


if __name__ == "__main__":
    unittest.main()
