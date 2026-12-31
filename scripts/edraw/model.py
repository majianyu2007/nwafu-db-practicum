"""Shared scene-graph dataclasses for Edraw 7.0 (.edx) and SVG rendering."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

ShapeKind = Literal[
    "dfd_external",      # Strict square with outer top-left L-corner bracket (E1 供应商)
    "dfd_process",       # Sharp-cornered rectangle with top ID band (P1 / 采购管理)
    "dfd_process_circle",# Yourdon-DeMarco circle process
    "dfd_store",         # Open-ended right rectangle with left ID compartment (S1 | 库存账目)
    "dfd_boundary",      # Dashed rectangle enclosing decomposed parent process
    "er_entity",         # Rectangle (optionally weak double rectangle)
    "er_relationship",   # Diamond (optionally identifying double diamond)
    "er_attribute",      # Ellipse (optionally pk underlined, multivalued double, derived dashed)
    "er_attr_box",       # Below-diagram attribute description text box (rich inline PK underline)
    "tfd_lane",          # Horizontal role/department swimlane band with left header
    "tfd_actor",         # Circle: business actor / department / external unit
    "tfd_action",        # Standalone rectangular action box (NWAFU 领料 style)
    "tfd_decision",      # Diamond: inspection / condition branch
    "tfd_document",      # Wavy-bottom form / document / report (optional multi-copy)
    "tfd_ledger",        # Open-right ledger / archive box (台账/存档)
    "tfd_card",          # Top-left chamfered card (收集/统计数据)
    "label",             # Borderless title / annotation text box
]

ConnectorStyle = Literal["orthogonal", "straight"]


@dataclass
class CPoint:
    """Connection point in local shape coordinates (origin = top-left of shape)."""

    id: int        # 1-based Edraw CPoint ID -> ToPart = 100 + id
    x: float       # Local X (0..width)
    y: float       # Local Y (0..height)
    fx: str = ""   # Optional Edraw formula e.g. Width*0.5
    fy: str = ""   # Optional Edraw formula e.g. Height*0.5
    side: str = "" # Hint: top, right, bottom, left, center


@dataclass
class NodeShape:
    """A visual node on a diagram page (Edraw internal units: 4 units = 1 mm)."""

    uid: str                 # Logical user ID (e.g., "P1", "E1", "ent_student")
    edraw_id: int            # Unique positive integer ID in the .edx document
    kind: ShapeKind
    x: float                 # Center X (GPinX) in page coordinates
    y: float                 # Center Y (GPinY) in page coordinates
    width: float
    height: float
    label: str               # Main display label
    code: str = ""           # Optional prefix ID (e.g., "P1.1", "S1", "E1")
    fill: str = "#FFFFFF"
    stroke: str = "#000000"
    stroke_width: float = 1.8
    dashed: bool = False
    double_border: bool = False
    underline: bool = False
    bold: bool = False
    font_size: float = 11.5  # Font size in pt (Edraw FontHeight; ~14.7px SVG)
    header_ratio: float = 0.30  # For dfd_process top band or dfd_store left compartment
    header_width: float = 0.0   # For tfd_lane left role header strip
    copies: int = 1             # For tfd_document multi-copy stack (1..3)
    is_duplicate: bool = False  # For dfd_store textbook double-left-bar (||) duplicate instance
    cpoints: list[CPoint] = field(default_factory=list)

    @property
    def left(self) -> float:
        return self.x - self.width / 2.0

    @property
    def right(self) -> float:
        return self.x + self.width / 2.0

    @property
    def top(self) -> float:
        return self.y - self.height / 2.0

    @property
    def bottom(self) -> float:
        return self.y + self.height / 2.0

    def cpoint_world(self, cp_id: int) -> tuple[float, float]:
        for cp in self.cpoints:
            if cp.id == cp_id:
                return (self.left + cp.x, self.top + cp.y)
        return (self.x, self.y)


@dataclass
class EdgeConnector:
    """A connector between two shapes (glued in Edraw 7.0 via Connects)."""

    edraw_id: int
    from_uid: str
    to_uid: str
    from_shape_id: int
    to_shape_id: int
    from_cp_id: int
    to_cp_id: int
    points: list[tuple[float, float]]  # Page-coordinate polyline (first=begin, last=end)
    style: ConnectorStyle = "orthogonal"
    label: str = ""                    # Middle label (e.g., "F1 库存清单")
    begin_label: str = ""              # Near-start label (e.g., cardinality "1")
    end_label: str = ""                # Near-end label (e.g., cardinality "n")
    label_pos: tuple[float, float] | None = None
    begin_label_pos: tuple[float, float] | None = None
    end_label_pos: tuple[float, float] | None = None
    end_arrow: bool = True
    begin_arrow: bool = False
    stroke: str = "#000000"
    stroke_width: float = 1.7
    dashed: bool = False
    font_size: float = 10.0


@dataclass
class DiagramPage:
    """One page/tab of an Edraw 7.0 document (and one standalone SVG preview)."""

    name: str
    title: str
    width: float             # Page width in Edraw units (e.g. 1188 = A4 landscape 297mm)
    height: float            # Page height in Edraw units (e.g. 840 = A4 landscape 210mm)
    nodes: list[NodeShape] = field(default_factory=list)
    edges: list[EdgeConnector] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


def estimate_text_width(text: str, font_pt: float = 10.5) -> float:
    """Estimate rendered width in Edraw units (4 units = 1 mm ~= 2.835 pt; ~1.33 px/pt)."""
    if not text:
        return 0.0
    max_w = 0.0
    for line in text.splitlines():
        w = 0.0
        for ch in line:
            o = ord(ch)
            if o >= 0x2E80:  # CJK ideographs & full-width punctuation
                w += font_pt * 1.42
            elif ch in "WM@#%&":
                w += font_pt * 1.05
            elif ch in "ilI1.,:;|! ":
                w += font_pt * 0.45
            else:
                w += font_pt * 0.78
        if w > max_w:
            max_w = w
    return max_w


def estimate_edge_label_width(
    text: str,
    font_pt: float = 10.0,
    *,
    min_width: float = 48.0,
    pad: float = 14.0,
) -> float:
    """Single-source-of-truth width estimate for edge labels across layout and .edx export.

    Always covers both font-scaled estimate_text_width() and Edraw 7.0's CJK/ASCII
    TextBox fallback so laid-out label boxes never silently expand into nearby nodes.
    """
    if not text:
        return 0.0
    scaled = estimate_text_width(text, font_pt)
    edx_max_line = max(
        (sum(13.8 if ord(ch) >= 0x2E80 else 8.0 for ch in line) for line in text.splitlines()),
        default=0.0,
    )
    return max(min_width, max(scaled, edx_max_line) + pad)


def build_standard_cpoints(width: float, height: float, kind: ShapeKind) -> list[CPoint]:
    """Create well-positioned Edraw CPoints with formulas matching Edraw 7.0 stencils."""
    if kind in ("er_relationship", "tfd_decision"):
        # Diamond: 4 vertices + center (matches Chen ERD.edt Relationship)
        return [
            CPoint(1, width * 0.5, 0.0, "Width*0.5", "0", "top"),
            CPoint(2, width, height * 0.5, "Width*1", "Height*0.5", "right"),
            CPoint(3, width * 0.5, height, "Width*0.5", "Height*1", "bottom"),
            CPoint(4, 0.0, height * 0.5, "0", "Height*0.5", "left"),
            CPoint(5, width * 0.5, height * 0.5, "Width*0.5", "Height*0.5", "center"),
        ]

    if kind in ("er_attribute", "dfd_process_circle", "tfd_actor"):
        # Ellipse / circle: 4 cardinal + 4 diagonal points on ellipse perimeter
        rx, ry = width * 0.5, height * 0.5
        d = 0.70710678  # cos(45)
        return [
            CPoint(1, rx, 0.0, "Width*0.5", "0", "top"),
            CPoint(2, width, ry, "Width*1", "Height*0.5", "right"),
            CPoint(3, rx, height, "Width*0.5", "Height*1", "bottom"),
            CPoint(4, 0.0, ry, "0", "Height*0.5", "left"),
            CPoint(5, rx * (1.0 + d), ry * (1.0 - d), "Width*0.85355", "Height*0.14645", "tr"),
            CPoint(6, rx * (1.0 + d), ry * (1.0 + d), "Width*0.85355", "Height*0.85355", "br"),
            CPoint(7, rx * (1.0 - d), ry * (1.0 + d), "Width*0.14645", "Height*0.85355", "bl"),
            CPoint(8, rx * (1.0 - d), ry * (1.0 - d), "Width*0.14645", "Height*0.14645", "tl"),
        ]

    if kind == "tfd_document":
        # Wavy-bottom document: symmetric cubic Bezier crosses base_y exactly at x=0.5*w.
        # Keep side center ports at Height*0.5 so horizontal action->document arrows stay dead-straight.
        amp = min(5.5, height * 0.11)
        base_y = height - amp - 1.0
        base_ratio = base_y / height if height > 0 else 0.88
        return [
            CPoint(1, width * 0.5, 0.0, "Width*0.5", "0", "top"),
            CPoint(2, width, height * 0.5, "Width*1", "Height*0.5", "right"),
            CPoint(3, width * 0.5, base_y, "Width*0.5", f"Height*{base_ratio:.4f}", "bottom"),
            CPoint(4, 0.0, height * 0.5, "0", "Height*0.5", "left"),
            CPoint(5, width * 0.28, 0.0, "Width*0.28", "0", "top_l"),
            CPoint(6, width * 0.72, 0.0, "Width*0.72", "0", "top_r"),
            CPoint(7, width, base_y * 0.28, "Width*1", f"Height*{base_ratio * 0.28:.4f}", "right_t"),
            CPoint(8, width, base_y * 0.72, "Width*1", f"Height*{base_ratio * 0.72:.4f}", "right_b"),
            CPoint(9, width * 0.28, base_y, "Width*0.28", f"Height*{base_ratio:.4f}", "bottom_l"),
            CPoint(10, width * 0.72, base_y, "Width*0.72", f"Height*{base_ratio:.4f}", "bottom_r"),
            CPoint(11, 0.0, base_y * 0.28, "0", f"Height*{base_ratio * 0.28:.4f}", "left_t"),
            CPoint(12, 0.0, base_y * 0.72, "0", f"Height*{base_ratio * 0.72:.4f}", "left_b"),
        ]

    if kind == "er_entity":
        # Centered symmetric side ports (0.50 / 0.19 / 0.81) so horizontal E-R lines
        # align dead-straight with diamond vertices (Height*0.50) AND adjacent parallel
        # entity legs stay >= 14.88px apart (> 14px double-line threshold on 48px entities).
        return [
            CPoint(1, width * 0.5, 0.0, "Width*0.5", "0", "top"),
            CPoint(2, width, height * 0.5, "Width*1", "Height*0.5", "right"),
            CPoint(3, width * 0.5, height, "Width*0.5", "Height*1", "bottom"),
            CPoint(4, 0.0, height * 0.5, "0", "Height*0.5", "left"),
            CPoint(5, width * 0.28, 0.0, "Width*0.28", "0", "top_l"),
            CPoint(6, width * 0.72, 0.0, "Width*0.72", "0", "top_r"),
            CPoint(7, width, height * 0.19, "Width*1", "Height*0.19", "right_t"),
            CPoint(8, width, height * 0.81, "Width*1", "Height*0.81", "right_b"),
            CPoint(9, width * 0.28, height, "Width*0.28", "Height*1", "bottom_l"),
            CPoint(10, width * 0.72, height, "Width*0.72", "Height*1", "bottom_r"),
            CPoint(11, 0.0, height * 0.19, "0", "Height*0.19", "left_t"),
            CPoint(12, 0.0, height * 0.81, "0", "Height*0.81", "left_b"),
        ]

    if kind in ("tfd_action", "tfd_ledger", "tfd_card"):
        # Centered symmetric side ports (0.50 / 0.28 / 0.72) so horizontal E-R and TFD
        # lines align dead-straight with diamond vertices (Height*0.50) without micro-jogs.
        return [
            CPoint(1, width * 0.5, 0.0, "Width*0.5", "0", "top"),
            CPoint(2, width, height * 0.5, "Width*1", "Height*0.5", "right"),
            CPoint(3, width * 0.5, height, "Width*0.5", "Height*1", "bottom"),
            CPoint(4, 0.0, height * 0.5, "0", "Height*0.5", "left"),
            CPoint(5, width * 0.28, 0.0, "Width*0.28", "0", "top_l"),
            CPoint(6, width * 0.72, 0.0, "Width*0.72", "0", "top_r"),
            CPoint(7, width, height * 0.28, "Width*1", "Height*0.28", "right_t"),
            CPoint(8, width, height * 0.72, "Width*1", "Height*0.72", "right_b"),
            CPoint(9, width * 0.28, height, "Width*0.28", "Height*1", "bottom_l"),
            CPoint(10, width * 0.72, height, "Width*0.72", "Height*1", "bottom_r"),
            CPoint(11, 0.0, height * 0.28, "0", "Height*0.28", "left_t"),
            CPoint(12, 0.0, height * 0.72, "0", "Height*0.72", "left_b"),
        ]

    # Rectangles / Rounded Processes / Data Stores: 4 cardinal + 8 offset ports
    # Side ports at 0.38 / 0.74 stay cleanly below dfd_process top ID band (0.28).
    return [
        CPoint(1, width * 0.5, 0.0, "Width*0.5", "0", "top"),
        CPoint(2, width, height * 0.56, "Width*1", "Height*0.56", "right"),
        CPoint(3, width * 0.5, height, "Width*0.5", "Height*1", "bottom"),
        CPoint(4, 0.0, height * 0.56, "0", "Height*0.56", "left"),
        CPoint(5, width * 0.28, 0.0, "Width*0.28", "0", "top_l"),
        CPoint(6, width * 0.72, 0.0, "Width*0.72", "0", "top_r"),
        CPoint(7, width, height * 0.38, "Width*1", "Height*0.38", "right_t"),
        CPoint(8, width, height * 0.76, "Width*1", "Height*0.76", "right_b"),
        CPoint(9, width * 0.28, height, "Width*0.28", "Height*1", "bottom_l"),
        CPoint(10, width * 0.72, height, "Width*0.72", "Height*1", "bottom_r"),
        CPoint(11, 0.0, height * 0.38, "0", "Height*0.38", "left_t"),
        CPoint(12, 0.0, height * 0.76, "0", "Height*0.76", "left_b"),
    ]
