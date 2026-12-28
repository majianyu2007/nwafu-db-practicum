"""Regression tests for DFD/TFD layout fixes, duplicate-store convergence, and .edx export parity."""

from __future__ import annotations

import re
import sys
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
EDRAW_DIR = ROOT / "scripts" / "edraw"
if str(EDRAW_DIR) not in sys.path:
    sys.path.insert(0, str(EDRAW_DIR))

from edx_writer import build_edx_xml
from layout_dfd import (
    _rect_intersects,
    _remove_micro_jogs,
    _segment_hits_box,
    build_dfd_page,
)
from layout_tfd import _remove_micro_jogs as _tfd_remove_micro_jogs
from layout_tfd import build_tfd_page
from model import estimate_edge_label_width
from svg_writer import build_svg


class TestEdrawLayoutFixes(unittest.TestCase):
    def test_row_oriented_dfd_respects_inside_boundary_false(self) -> None:
        spec = {
            "title": "教练排班与设备管理（2层图-P4）",
            "page_name": "2层-P4",
            "boundary": {"id": "P4", "label": "P4 教练排班与设备管理"},
            "externals": [{"id": "E2", "name": "教练", "side": "right"}],
            "processes": [
                {"id": "P4.1", "name": "教练排班管理"},
                {"id": "P4.2", "name": "设备故障报修受理"},
                {"id": "P4.3", "name": "报修处理与反馈"},
            ],
            "stores": [
                {"id": "S4", "name": "课程信息", "inside_boundary": False},
                {"id": "S6", "name": "教练排班表", "inside_boundary": False},
                {"id": "S7", "name": "设备报修记录", "inside_boundary": False},
            ],
            "flows": [
                {"id": "F10", "from": "E2", "to": "P4.1", "label": "教练排班与开课申请"},
                {"id": "F28", "from": "P4.1", "to": "S4", "label": "课程信息登记"},
                {"id": "F32", "from": "P4.1", "to": "S6", "label": "排班记录登记"},
                {"id": "F11", "from": "P4.1", "to": "E2", "label": "排班通知与上课名单"},
                {"id": "F12", "from": "E2", "to": "P4.2", "label": "设备故障报修单"},
                {"id": "F34", "from": "P4.2", "to": "S7", "label": "设备报修记录"},
                {"id": "F35", "from": "S7", "to": "P4.3", "label": "维修进度查询"},
                {"id": "F13", "from": "P4.3", "to": "E2", "label": "维修处理结果"},
            ],
        }
        page = build_dfd_page(spec)
        self.assertEqual(page.errors, [])

        boundary = next(n for n in page.nodes if n.kind == "dfd_boundary")
        stores = [n for n in page.nodes if n.kind == "dfd_store"]
        procs = [n for n in page.nodes if n.kind == "dfd_process"]

        # All processes remain inside the boundary
        for p in procs:
            self.assertGreaterEqual(p.left, boundary.left)
            self.assertLessEqual(p.right, boundary.right)
            self.assertGreaterEqual(p.top, boundary.top)
            self.assertLessEqual(p.bottom, boundary.bottom)

        # All external stores (inside_boundary: false) sit strictly OUTSIDE the boundary
        for s in stores:
            self.assertGreater(
                s.left, boundary.right,
                f"External store {s.uid} placed inside boundary ({s.left:.1f} <= {boundary.right:.1f})",
            )

        # Adjacent 2-process store S7 stays single (no unnecessary duplicate)
        s7_nodes = [s for s in stores if s.code == "S7"]
        self.assertEqual(len(s7_nodes), 1)
        self.assertFalse(s7_nodes[0].is_duplicate)

        # Zero label-node overlaps using unified width estimator
        shape_nodes = [n for n in page.nodes if n.kind not in ("label", "dfd_boundary")]
        for e in page.edges:
            if not e.label or e.label_pos is None:
                continue
            lx, ly = e.label_pos
            lw = estimate_edge_label_width(e.label, e.font_size, min_width=40.0)
            box = (lx - lw * 0.5, ly - 10.0, lx + lw * 0.5, ly + 10.0)
            for n in shape_nodes:
                self.assertFalse(
                    _rect_intersects(box, (n.left, n.top, n.right, n.bottom), pad=0.0),
                    f"Label '{e.label}' hits node {n.uid}",
                )

    def test_duplicate_store_convergence_in_multi_rank(self) -> None:
        spec = {
            "title": "L2-P1 共享存储收敛测试",
            "page_name": "2层-P1",
            "boundary": {"id": "P1", "label": "P1 会员卡务"},
            "externals": [{"id": "E1", "name": "会员", "side": "left"}],
            "processes": [
                {"id": "P1.1", "name": "资料登记"},
                {"id": "P1.2", "name": "开卡充值"},
                {"id": "P1.3", "name": "到期提醒"},
            ],
            "stores": [
                {"id": "S1", "name": "会员档案", "inside_boundary": False},
                {"id": "S2", "name": "会员卡账户", "inside_boundary": False},
                {"id": "S8", "name": "消费流水", "inside_boundary": False},
            ],
            "flows": [
                {"id": "F1", "from": "E1", "to": "P1.1", "label": "办卡申请"},
                {"id": "F18", "from": "P1.1", "to": "S1", "label": "会员写入"},
                {"id": "F41", "from": "P1.1", "to": "P1.2", "label": "开卡信息"},
                {"id": "F20", "from": "P1.2", "to": "S2", "label": "开卡记录"},
                {"id": "F36", "from": "P1.2", "to": "S8", "label": "充值流水"},
                {"id": "F2", "from": "P1.2", "to": "E1", "label": "办理凭据"},
                {"id": "F21", "from": "S2", "to": "P1.3", "label": "到期查询"},
                {"id": "F3", "from": "P1.3", "to": "E1", "label": "到期提醒"},
            ],
        }
        page = build_dfd_page(spec)
        self.assertEqual(page.errors, [])
        stores = [n for n in page.nodes if n.kind == "dfd_store"]
        self.assertEqual(len(stores), 3)
        self.assertTrue(all(not s.is_duplicate for s in stores))

        # No interior micro-jogs <= 8px on any edge
        for e in page.edges:
            pts = e.points
            for i in range(1, max(1, len(pts) - 2)):
                ln = abs(pts[i + 1][0] - pts[i][0]) + abs(pts[i + 1][1] - pts[i][1])
                self.assertGreater(ln, 8.0, f"Edge {e.label} retains micro-jog len={ln:.2f} in {pts}")

    def test_remove_micro_jogs_collapses_hooks_and_steps(self) -> None:
        # F20-like 1px + 3.2px backtrack hook
        f20 = [(845.3, 342.0), (866.0, 342.0), (866.0, 341.0), (862.8, 341.0), (862.8, 647.0), (840.8, 647.0)]
        cleaned = _remove_micro_jogs(f20, [], max_jog=8.0)
        self.assertEqual(cleaned[0], f20[0])
        self.assertEqual(cleaned[-1], f20[-1])
        self.assertLessEqual(len(cleaned), 4)
        for i in range(1, len(cleaned) - 2):
            self.assertGreater(abs(cleaned[i + 1][0] - cleaned[i][0]) + abs(cleaned[i + 1][1] - cleaned[i][1]), 8.0)

        # F2-like 7px + 1px staircase steps
        f2 = [(682.7, 348.0), (660.7, 348.0), (660.7, 355.0), (533.0, 355.0), (533.0, 329.0), (162.0, 329.0), (162.0, 328.0), (140.0, 328.0)]
        cleaned2 = _remove_micro_jogs(f2, [], max_jog=8.0)
        self.assertEqual(cleaned2[0], f2[0])
        self.assertEqual(cleaned2[-1], f2[-1])
        self.assertEqual(len(cleaned2), 4)

        # TFD helper respects swimlane min_x/min_y
        tfd_pts = [(100.0, 100.0), (120.0, 100.0), (120.0, 104.0), (200.0, 104.0), (200.0, 140.0)]
        tfd_clean = _tfd_remove_micro_jogs(tfd_pts, [], min_x=50.0, min_y=50.0, max_jog=8.0)
        self.assertEqual(tfd_clean[0], tfd_pts[0])
        self.assertEqual(tfd_clean[-1], tfd_pts[-1])
        self.assertEqual(len(tfd_clean), 3)

    def test_row_dfd_dense_left_labels_do_not_overlap(self) -> None:
        spec = {
            "title": "1层 DFD 标签避障测试",
            "page_name": "1层 DFD",
            "boundary": {"id": "P0", "label": "P0 业务系统"},
            "externals": [
                {"id": "E1", "name": "会员", "side": "left"},
                {"id": "E4", "name": "访客", "side": "left"},
            ],
            "processes": [
                {"id": "P1", "name": "卡务管理"},
                {"id": "P2", "name": "到店签到"},
            ],
            "stores": [{"id": "S1", "name": "签到记录"}],
            "flows": [
                {"id": "F1", "from": "E1", "to": "P1", "label": "办卡申请"},
                {"id": "F4", "from": "E1", "to": "P2", "label": "到店签到请求"},
                {"id": "F5", "from": "P2", "to": "E1", "label": "签到成功凭证"},
                {"id": "F14", "from": "E4", "to": "P2", "label": "访客体验登记"},
                {"id": "F15", "from": "P2", "to": "E4", "label": "访客体验凭据"},
                {"id": "F26", "from": "P2", "to": "S1", "label": "签到记录写入"},
            ],
        }
        page = build_dfd_page(spec)
        self.assertEqual(page.errors, [])
        lbl_boxes = []
        for e in page.edges:
            if not e.label or e.label_pos is None:
                continue
            lw = estimate_edge_label_width(e.label, e.font_size, min_width=40.0)
            lx, ly = e.label_pos
            lbl_boxes.append((e.label, (lx - lw * 0.5, ly - 10.0, lx + lw * 0.5, ly + 10.0)))
        for i in range(len(lbl_boxes)):
            for j in range(i + 1, len(lbl_boxes)):
                self.assertFalse(
                    _rect_intersects(lbl_boxes[i][1], lbl_boxes[j][1], pad=0.0),
                    f"Labels overlap: {lbl_boxes[i][0]} <-> {lbl_boxes[j][0]}",
                )

    def test_edx_connector_and_page_open_config_and_dup_bar_parity(self) -> None:
        spec = {
            "title": "导出配置校验",
            "page_name": "1层 DFD",
            "boundary": {"id": "P0", "label": "P0"},
            "externals": [{"id": "E1", "name": "用户", "side": "left"}],
            "processes": [
                {"id": "P1", "name": "处理一"},
                {"id": "P2", "name": "处理二"},
                {"id": "P3", "name": "处理三"},
            ],
            "stores": [{"id": "S1", "name": "共享库"}, {"id": "S2", "name": "独享库"}],
            "flows": [
                {"id": "F1", "from": "E1", "to": "P1", "label": "输入"},
                {"id": "F2", "from": "P1", "to": "S1", "label": "写一"},
                {"id": "F3", "from": "S1", "to": "P2", "label": "读二"},
                {"id": "F4", "from": "S1", "to": "P3", "label": "读三"},
                {"id": "F5", "from": "P3", "to": "S2", "label": "写独"},
            ],
        }
        page = build_dfd_page(spec)
        edx_xml = build_edx_xml([page])
        svg = build_svg(page)
        root = ET.fromstring(edx_xml)

        # Unique shape IDs across the whole page
        all_ids = [sh.attrib["ID"] for sh in root.iter("Shape")]
        self.assertEqual(len(all_ids), len(set(all_ids)), "Duplicate Shape IDs in .edx XML")

        # Duplicate store monochrome double-left-bar (||) parity between .edx and .svg
        dup_count = sum(1 for n in page.nodes if n.kind == "dfd_store" and n.is_duplicate)
        self.assertGreaterEqual(dup_count, 2)
        edx_bars = [sh for sh in root.iter("Shape") if sh.attrib.get("NameU") == "Duplicate store bar"]
        self.assertEqual(edx_bars, [])
        edx_dup_stores = [
            sh for sh in root.iter("Shape")
            if sh.attrib.get("NameU") == "Data Store" and len(sh.findall("./Geometries/Geometry")) == 4
        ]
        self.assertEqual(len(edx_dup_stores), dup_count)
        svg_dup_lines = sum(
            1
            for m in re.finditer(r'<g data-uid="[^"]+" data-kind="dfd_store">(.*?)</g>', svg, re.S)
            if len(re.findall(r"<line\b[^>]*>", m.group(1))) == 2
        )
        self.assertEqual(svg_dup_lines, dup_count)
        # Strict monochrome check on both .svg and .edx
        for kind, content in (("svg", svg), ("edx", edx_xml)):
            bad = sorted({
                m.group(0)
                for m in re.finditer(r"#[0-9A-Fa-f]{6,8}\b", content)
                if m.group(0)[-6:].upper() not in {"000000", "FFFFFF"}
            })
            self.assertEqual(bad, [], f"Non-monochrome hex colors in {kind}: {bad}")

        # DocConfig & PrintConfig & PageProps scroll
        doc_cfg = root.find("./DocProps/DocConfig")
        self.assertEqual(doc_cfg.findtext("ConLineJumpStyle"), "1")
        self.assertEqual(doc_cfg.findtext("ShowPageBreak"), "FALSE")
        self.assertEqual(doc_cfg.findtext("AutoPageSize"), "FALSE")
        self.assertEqual(doc_cfg.findtext("PageMarginTop"), "10")

        print_cfg = root.find("./DocProps/PrintConfig")
        self.assertEqual(print_cfg.findtext("FittoSheet"), "TRUE")
        self.assertEqual(print_cfg.findtext("AutoFitPage"), "TRUE")

        page_props = root.find("./Page/PageProps")
        self.assertEqual(page_props.findtext("ScrollX"), "0")
        self.assertEqual(page_props.findtext("ScrollY"), "0")

        # Every ConnectLine preserves routed polyline (ConLineFixCode=1) and matches DocConfig jump style
        conns = [sh for sh in root.iter("Shape") if sh.attrib.get("Type") == "ConnectLine"]
        self.assertGreater(len(conns), 0)
        for conn in conns:
            layout = conn.find("./ShapeLayout")
            self.assertEqual(layout.findtext("ConLineJumpStyle"), "1")
            self.assertEqual(layout.findtext("ConLineFixCode"), "1")
            self.assertEqual(layout.findtext("ConLineType"), "2")

    def test_tfd_dense_labels_avoid_nodes(self) -> None:
        spec = {
            "title": "会员卡务提醒测试",
            "page_name": "TFD-1",
            "roles": [{"id": "sys", "name": "系统"}],
            "nodes": [
                {"id": "A1", "type": "action", "role": "sys", "name": "扫描卡库"},
                {"id": "L2", "type": "ledger", "role": "sys", "code": "S2", "name": "会员卡账户"},
                {"id": "A7", "type": "action", "role": "sys", "name": "生成到期提醒"},
            ],
            "flows": [
                {"from": "A1", "to": "L2"},
                {"from": "L2", "to": "A7", "label": "到期会员"},
            ],
        }
        page = build_tfd_page(spec)
        self.assertEqual(page.errors, [])
        shape_nodes = [n for n in page.nodes if n.kind not in ("label", "tfd_lane")]
        for e in page.edges:
            if not e.label or e.label_pos is None:
                continue
            lx, ly = e.label_pos
            lw = estimate_edge_label_width(e.label, e.font_size, min_width=40.0)
            box = (lx - lw * 0.5, ly - 10.0, lx + lw * 0.5, ly + 10.0)
            for n in shape_nodes:
                self.assertFalse(
                    _rect_intersects(box, (n.left, n.top, n.right, n.bottom), pad=0.0),
                    f"TFD label '{e.label}' hits node {n.uid}",
                )


if __name__ == "__main__":
    unittest.main()
