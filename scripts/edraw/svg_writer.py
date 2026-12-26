"""Clean standalone SVG preview renderer with 1:1 visual parity to Edraw 7.0 .edx."""

from __future__ import annotations

import math
from pathlib import Path
from xml.sax.saxutils import escape as xml_escape

from model import DiagramPage, EdgeConnector, NodeShape, estimate_text_width

_CJK_FONT_STACK = (
    "'Songti SC', 'SimSun', 'STSong', 'Noto Serif CJK SC', "
    "'PingFang SC', 'Microsoft YaHei', Arial, sans-serif"
)


def _fmt(val: float) -> str:
    if abs(val) < 1e-6:
        return "0"
    s = f"{val:.2f}".rstrip("0").rstrip(".")
    return "0" if s == "-0" else s


def _svg_text_width_px(text: str, font_px: float) -> float:
    """Tight pixel-width estimate for SVG background pills."""
    w = 0.0
    for ch in text:
        o = ord(ch)
        if o >= 0x2E80:
            w += font_px * 1.04
        elif ch in "WM@#%&":
            w += font_px * 0.84
        elif ch in "ilI1.,:;|! ":
            w += font_px * 0.34
        else:
            w += font_px * 0.56
    return w


def _svg_text_lines(
    x: float,
    y: float,
    text: str,
    *,
    font_px: float,
    bold: bool = False,
    underline: bool = False,
    color: str = "#0F172A",
    anchor: str = "middle",
    halo: bool = False,
) -> str:
    lines = text.splitlines() or [""]
    line_h = font_px * 1.32
    start_y = y - (len(lines) - 1) * line_h * 0.5
    weight = "700" if bold else "400"
    deco = ' text-decoration="underline"' if underline else ""

    out: list[str] = []
    for i, line in enumerate(lines):
        ly = start_y + i * line_h
        if halo and line:
            pad_x = 3.0
            pad_y = 1.5
            tw = _svg_text_width_px(line, font_px)
            rw = tw + pad_x * 2.0
            rh = font_px * 1.18 + pad_y * 2.0
            if anchor == "start":
                rx = x - pad_x
            elif anchor == "end":
                rx = x - tw - pad_x
            else:
                rx = x - rw * 0.5
            ry = ly - rh * 0.5
            out.append(
                f'<rect x="{_fmt(rx)}" y="{_fmt(ry)}" width="{_fmt(rw)}" height="{_fmt(rh)}" '
                f'rx="2" ry="2" fill="#FFFFFF" fill-opacity="0.95"/>'
            )
        out.append(
            f'<text x="{_fmt(x)}" y="{_fmt(ly)}" text-anchor="{anchor}" '
            f'dominant-baseline="central" font-family="{_CJK_FONT_STACK}" '
            f'font-size="{_fmt(font_px)}" font-weight="{weight}" '
            f'fill="{color}"{deco}>{xml_escape(line)}</text>'
        )
        if underline and line:
            # Draw explicit crisp underline for viewers (e.g. Typst/resvg) with subtle underline metrics
            tw = _svg_text_width_px(line, font_px)
            ux0 = x - tw * 0.5 if anchor == "middle" else x
            ux1 = x + tw * 0.5 if anchor == "middle" else x + tw
            uy = ly + font_px * 0.56
            out.append(
                f'<line x1="{_fmt(ux0)}" y1="{_fmt(uy)}" x2="{_fmt(ux1)}" y2="{_fmt(uy)}" '
                f'stroke="{color}" stroke-width="1.15"/>'
            )
    return "\n  ".join(out)


def _wavy_doc_svg_path(l: float, t: float, w: float, h: float) -> str:
    amp = min(5.5, h * 0.11)
    base_y = h - amp - 1.0
    ctrl = amp / 0.288675
    return (
        f"M {_fmt(l)} {_fmt(t)} "
        f"L {_fmt(l + w)} {_fmt(t)} "
        f"L {_fmt(l + w)} {_fmt(t + base_y)} "
        f"C {_fmt(l + w * 0.6667)} {_fmt(t + base_y - ctrl)} "
        f"{_fmt(l + w * 0.3333)} {_fmt(t + base_y + ctrl)} "
        f"{_fmt(l)} {_fmt(t + base_y)} Z"
    )


def _render_node(node: NodeShape) -> str:
    l, t, w, h = node.left, node.top, node.width, node.height
    font_px = node.font_size * 1.28
    dash = ' stroke-dasharray="6,4"' if node.dashed else ""
    parts: list[str] = [f'<g data-uid="{xml_escape(node.uid)}" data-kind="{node.kind}">']

    if node.kind == "dfd_external":
        parts.append(
            f'  <rect x="{_fmt(l)}" y="{_fmt(t)}" width="{_fmt(w)}" height="{_fmt(h)}" '
            f'fill="{node.fill}" stroke="{node.stroke}" stroke-width="{_fmt(node.stroke_width)}"{dash}/>'
        )
        full_txt = f"{node.code}\n{node.label}" if node.code else node.label
        parts.append("  " + _svg_text_lines(node.x, node.y, full_txt, font_px=font_px, bold=node.bold))

    elif node.kind == "dfd_process":
        parts.append(
            f'  <rect x="{_fmt(l)}" y="{_fmt(t)}" width="{_fmt(w)}" height="{_fmt(h)}" rx="10" ry="10" '
            f'fill="{node.fill}" stroke="{node.stroke}" stroke-width="{_fmt(node.stroke_width)}"{dash}/>'
        )
        if node.code:
            band_h = max(20.0, h * node.header_ratio)
            parts.append(
                f'  <line x1="{_fmt(l)}" y1="{_fmt(t + band_h)}" x2="{_fmt(l + w)}" y2="{_fmt(t + band_h)}" '
                f'stroke="{node.stroke}" stroke-width="{_fmt(node.stroke_width * 0.85)}"/>'
            )
            parts.append(
                "  " + _svg_text_lines(
                    node.x, t + band_h * 0.5, node.code,
                    font_px=max(11.0, font_px - 1.0), bold=True,
                )
            )
            parts.append(
                "  " + _svg_text_lines(
                    node.x, t + band_h + (h - band_h) * 0.5, node.label,
                    font_px=font_px, bold=node.bold,
                )
            )
        else:
            parts.append("  " + _svg_text_lines(node.x, node.y, node.label, font_px=font_px, bold=node.bold))

    elif node.kind == "dfd_process_circle":
        parts.append(
            f'  <ellipse cx="{_fmt(node.x)}" cy="{_fmt(node.y)}" rx="{_fmt(w * 0.5)}" ry="{_fmt(h * 0.5)}" '
            f'fill="{node.fill}" stroke="{node.stroke}" stroke-width="{_fmt(node.stroke_width)}"{dash}/>'
        )
        full_txt = f"{node.code}\n{node.label}" if node.code else node.label
        parts.append("  " + _svg_text_lines(node.x, node.y, full_txt, font_px=font_px, bold=node.bold))

    elif node.kind == "dfd_store":
        # Open right-ended rectangle with left ID compartment
        parts.append(
            f'  <rect x="{_fmt(l)}" y="{_fmt(t)}" width="{_fmt(w)}" height="{_fmt(h)}" '
            f'fill="{node.fill}" stroke="none"/>'
        )
        d = f"M {_fmt(l + w)} {_fmt(t)} L {_fmt(l)} {_fmt(t)} L {_fmt(l)} {_fmt(t + h)} L {_fmt(l + w)} {_fmt(t + h)}"
        parts.append(
            f'  <path d="{d}" fill="none" stroke="{node.stroke}" stroke-width="{_fmt(node.stroke_width)}"/>'
        )
        if node.code:
            id_w = max(28.0, min(42.0, w * node.header_ratio))
            parts.append(
                f'  <line x1="{_fmt(l + id_w)}" y1="{_fmt(t)}" x2="{_fmt(l + id_w)}" y2="{_fmt(t + h)}" '
                f'stroke="{node.stroke}" stroke-width="{_fmt(node.stroke_width * 0.9)}"/>'
            )
            parts.append(
                "  " + _svg_text_lines(
                    l + id_w * 0.5, node.y, node.code,
                    font_px=max(11.0, font_px - 1.0), bold=True,
                )
            )
            parts.append(
                "  " + _svg_text_lines(
                    l + id_w + (w - id_w) * 0.5, node.y, node.label,
                    font_px=font_px, bold=node.bold,
                )
            )
        else:
            parts.append("  " + _svg_text_lines(node.x, node.y, node.label, font_px=font_px, bold=node.bold))

    elif node.kind == "dfd_boundary":
        parts.append(
            f'  <rect x="{_fmt(l)}" y="{_fmt(t)}" width="{_fmt(w)}" height="{_fmt(h)}" rx="6" ry="6" '
            f'fill="none" stroke="{node.stroke}" stroke-width="{_fmt(node.stroke_width)}" stroke-dasharray="8,5"/>'
        )
        if node.label:
            parts.append(
                "  " + _svg_text_lines(
                    l + 14.0, t + 16.0, node.label,
                    font_px=font_px, bold=True, color="#334155", anchor="start", halo=True,
                )
            )

    elif node.kind == "er_entity":
        parts.append(
            f'  <rect x="{_fmt(l)}" y="{_fmt(t)}" width="{_fmt(w)}" height="{_fmt(h)}" '
            f'fill="{node.fill}" stroke="{node.stroke}" stroke-width="{_fmt(node.stroke_width)}"/>'
        )
        if node.double_border:
            parts.append(
                f'  <rect x="{_fmt(l + 4.5)}" y="{_fmt(t + 4.5)}" width="{_fmt(w - 9.0)}" height="{_fmt(h - 9.0)}" '
                f'fill="none" stroke="{node.stroke}" stroke-width="{_fmt(node.stroke_width * 0.85)}"/>'
            )
        parts.append("  " + _svg_text_lines(node.x, node.y, node.label, font_px=font_px, bold=node.bold))

    elif node.kind == "er_relationship":
        pts = f"{_fmt(l)},{_fmt(node.y)} {_fmt(node.x)},{_fmt(t)} {_fmt(l + w)},{_fmt(node.y)} {_fmt(node.x)},{_fmt(t + h)}"
        parts.append(
            f'  <polygon points="{pts}" fill="{node.fill}" stroke="{node.stroke}" stroke-width="{_fmt(node.stroke_width)}"/>'
        )
        if node.double_border:
            ix, iy = 7.0, 4.5
            ipts = (
                f"{_fmt(l + ix)},{_fmt(node.y)} {_fmt(node.x)},{_fmt(t + iy)} "
                f"{_fmt(l + w - ix)},{_fmt(node.y)} {_fmt(node.x)},{_fmt(t + h - iy)}"
            )
            parts.append(
                f'  <polygon points="{ipts}" fill="none" stroke="{node.stroke}" stroke-width="{_fmt(node.stroke_width * 0.85)}"/>'
            )
        parts.append("  " + _svg_text_lines(node.x, node.y, node.label, font_px=font_px, bold=node.bold))

    elif node.kind == "er_attribute":
        attr_dash = ' stroke-dasharray="5,3"' if node.dashed else ""
        parts.append(
            f'  <ellipse cx="{_fmt(node.x)}" cy="{_fmt(node.y)}" rx="{_fmt(w * 0.5)}" ry="{_fmt(h * 0.5)}" '
            f'fill="{node.fill}" stroke="{node.stroke}" stroke-width="{_fmt(node.stroke_width)}"{attr_dash}/>'
        )
        if node.double_border:
            parts.append(
                f'  <ellipse cx="{_fmt(node.x)}" cy="{_fmt(node.y)}" rx="{_fmt(w * 0.5 - 4.5)}" ry="{_fmt(h * 0.5 - 3.5)}" '
                f'fill="none" stroke="{node.stroke}" stroke-width="{_fmt(node.stroke_width * 0.85)}"/>'
            )
        parts.append(
            "  " + _svg_text_lines(
                node.x, node.y, node.label,
                font_px=font_px, bold=node.bold, underline=node.underline,
            )
        )

    elif node.kind == "tfd_lane":
        hw = node.header_width if node.header_width > 0 else min(120.0, w * 0.16)
        parts.append(
            f'  <rect x="{_fmt(l)}" y="{_fmt(t)}" width="{_fmt(w)}" height="{_fmt(h)}" '
            f'fill="{node.fill}" stroke="{node.stroke}" stroke-width="{_fmt(node.stroke_width)}"/>'
        )
        parts.append(
            f'  <rect x="{_fmt(l)}" y="{_fmt(t)}" width="{_fmt(hw)}" height="{_fmt(h)}" '
            f'fill="#E2E8F0" stroke="{node.stroke}" stroke-width="{_fmt(node.stroke_width)}"/>'
        )
        parts.append(
            "  " + _svg_text_lines(
                l + hw * 0.5, node.y, node.label,
                font_px=font_px, bold=True, color="#0F172A",
            )
        )

    elif node.kind == "tfd_actor":
        parts.append(
            f'  <ellipse cx="{_fmt(node.x)}" cy="{_fmt(node.y)}" rx="{_fmt(w * 0.5)}" ry="{_fmt(h * 0.5)}" '
            f'fill="{node.fill}" stroke="{node.stroke}" stroke-width="{_fmt(node.stroke_width)}"/>'
        )
        parts.append("  " + _svg_text_lines(node.x, node.y, node.label, font_px=font_px, bold=node.bold))

    elif node.kind == "tfd_action":
        parts.append(
            f'  <rect x="{_fmt(l)}" y="{_fmt(t)}" width="{_fmt(w)}" height="{_fmt(h)}" '
            f'fill="{node.fill}" stroke="{node.stroke}" stroke-width="{_fmt(node.stroke_width)}"/>'
        )
        if node.code:
            band_h = max(17.0, min(22.0, h * node.header_ratio))
            parts.append(
                f'  <line x1="{_fmt(l)}" y1="{_fmt(t + band_h)}" x2="{_fmt(l + w)}" y2="{_fmt(t + band_h)}" '
                f'stroke="{node.stroke}" stroke-width="{_fmt(node.stroke_width * 0.85)}"/>'
            )
            parts.append(
                "  " + _svg_text_lines(
                    node.x, t + band_h * 0.5, node.code,
                    font_px=max(10.0, font_px - 1.5), bold=True, color="#334155",
                )
            )
            parts.append(
                "  " + _svg_text_lines(
                    node.x, t + band_h + (h - band_h) * 0.5, node.label,
                    font_px=font_px, bold=node.bold,
                )
            )
        else:
            parts.append("  " + _svg_text_lines(node.x, node.y, node.label, font_px=font_px, bold=node.bold))

    elif node.kind == "tfd_decision":
        pts = f"{_fmt(l)},{_fmt(node.y)} {_fmt(node.x)},{_fmt(t)} {_fmt(l + w)},{_fmt(node.y)} {_fmt(node.x)},{_fmt(t + h)}"
        parts.append(
            f'  <polygon points="{pts}" fill="{node.fill}" stroke="{node.stroke}" stroke-width="{_fmt(node.stroke_width)}"/>'
        )
        parts.append("  " + _svg_text_lines(node.x, node.y, node.label, font_px=font_px, bold=node.bold))

    elif node.kind == "tfd_document":
        n_copies = max(1, min(3, node.copies))
        for k in range(n_copies - 1, 0, -1):
            d_back = _wavy_doc_svg_path(l + k * 4.5, t - k * 4.0, w, h)
            parts.append(
                f'  <path d="{d_back}" fill="{node.fill}" stroke="{node.stroke}" '
                f'stroke-width="{_fmt(node.stroke_width * 0.92)}"/>'
            )
        d_front = _wavy_doc_svg_path(l, t, w, h)
        parts.append(
            f'  <path d="{d_front}" fill="{node.fill}" stroke="{node.stroke}" '
            f'stroke-width="{_fmt(node.stroke_width)}"/>'
        )
        amp = min(5.5, h * 0.11)
        base_y = h - amp - 1.0
        parts.append("  " + _svg_text_lines(node.x, t + base_y * 0.5, node.label, font_px=font_px, bold=node.bold))

    elif node.kind == "tfd_ledger":
        parts.append(
            f'  <rect x="{_fmt(l)}" y="{_fmt(t)}" width="{_fmt(w)}" height="{_fmt(h)}" '
            f'fill="{node.fill}" stroke="none"/>'
        )
        d = f"M {_fmt(l + w)} {_fmt(t)} L {_fmt(l)} {_fmt(t)} L {_fmt(l)} {_fmt(t + h)} L {_fmt(l + w)} {_fmt(t + h)}"
        parts.append(
            f'  <path d="{d}" fill="none" stroke="{node.stroke}" stroke-width="{_fmt(node.stroke_width)}"/>'
        )
        if node.code:
            id_w = max(26.0, min(38.0, w * 0.28))
            parts.append(
                f'  <line x1="{_fmt(l + id_w)}" y1="{_fmt(t)}" x2="{_fmt(l + id_w)}" y2="{_fmt(t + h)}" '
                f'stroke="{node.stroke}" stroke-width="{_fmt(node.stroke_width * 0.9)}"/>'
            )
            parts.append(
                "  " + _svg_text_lines(
                    l + id_w * 0.5, node.y, node.code,
                    font_px=max(10.0, font_px - 1.0), bold=True,
                )
            )
            parts.append(
                "  " + _svg_text_lines(
                    l + id_w + (w - id_w) * 0.5, node.y, node.label,
                    font_px=font_px, bold=node.bold,
                )
            )
        else:
            accent_x = 10.0
            parts.append(
                f'  <line x1="{_fmt(l + accent_x)}" y1="{_fmt(t)}" x2="{_fmt(l + accent_x)}" y2="{_fmt(t + h)}" '
                f'stroke="{node.stroke}" stroke-width="{_fmt(node.stroke_width * 0.9)}"/>'
            )
            parts.append(
                "  " + _svg_text_lines(
                    l + accent_x + (w - accent_x) * 0.5, node.y, node.label,
                    font_px=font_px, bold=node.bold,
                )
            )

    elif node.kind == "tfd_card":
        cut = min(14.0, w * 0.14, h * 0.28)
        pts = (
            f"{_fmt(l + cut)},{_fmt(t)} {_fmt(l + w)},{_fmt(t)} "
            f"{_fmt(l + w)},{_fmt(t + h)} {_fmt(l)},{_fmt(t + h)} {_fmt(l)},{_fmt(t + cut)}"
        )
        parts.append(
            f'  <polygon points="{pts}" fill="{node.fill}" stroke="{node.stroke}" stroke-width="{_fmt(node.stroke_width)}"/>'
        )
        parts.append(
            "  " + _svg_text_lines(
                node.x + cut * 0.15, node.y, node.label,
                font_px=font_px, bold=node.bold,
            )
        )

    elif node.kind == "label":
        parts.append("  " + _svg_text_lines(node.x, node.y, node.label, font_px=font_px, bold=node.bold))

    parts.append("</g>")
    return "\n".join(parts)


def _render_edge_line(edge: EdgeConnector) -> str:
    pts_str = " ".join(f"{_fmt(x)},{_fmt(y)}" for x, y in edge.points)
    dash = ' stroke-dasharray="6,4"' if edge.dashed else ""
    m_end = ' marker-end="url(#edraw-arrow)"' if edge.end_arrow else ""
    m_start = ' marker-start="url(#edraw-arrow-start)"' if edge.begin_arrow else ""
    return (
        f'<polyline data-edge="{edge.edraw_id}" points="{pts_str}" fill="none" '
        f'stroke="{edge.stroke}" stroke-width="{_fmt(edge.stroke_width)}" '
        f'stroke-linejoin="round"{dash}{m_start}{m_end}/>'
    )


def _render_edge_labels(edge: EdgeConnector) -> str:
    if not (edge.label or edge.begin_label or edge.end_label):
        return ""
    font_px = edge.font_size * 1.24
    parts: list[str] = [f'<g data-edge-label="{edge.edraw_id}">']

    p0 = edge.points[0]
    p1 = edge.points[-1]
    dx, dy = p1[0] - p0[0], p1[1] - p0[1]
    dist = math.hypot(dx, dy) or 1.0
    nx, ny = -dy / dist, dx / dist

    if edge.begin_label:
        t_pos = min(0.28, 24.0 / dist)
        lx = p0[0] + dx * t_pos + nx * 13.0
        ly = p0[1] + dy * t_pos + ny * 13.0
        parts.append("  " + _svg_text_lines(lx, ly, edge.begin_label, font_px=font_px, bold=True, halo=True))

    if edge.end_label:
        t_pos = max(0.72, 1.0 - 24.0 / dist)
        lx = p0[0] + dx * t_pos + nx * 13.0
        ly = p0[1] + dy * t_pos + ny * 13.0
        parts.append("  " + _svg_text_lines(lx, ly, edge.end_label, font_px=font_px, bold=True, halo=True))

    if edge.label:
        if edge.label_pos is not None:
            lx, ly = edge.label_pos
        else:
            mid_idx = len(edge.points) // 2
            a, b = edge.points[mid_idx - 1], edge.points[mid_idx]
            lx, ly = (a[0] + b[0]) * 0.5, (a[1] + b[1]) * 0.5 - 10.0
        parts.append("  " + _svg_text_lines(lx, ly, edge.label, font_px=font_px, halo=True))

    parts.append("</g>")
    return "\n".join(parts)


def build_svg(page: DiagramPage) -> str:
    """Render a DiagramPage as a crisp standalone UTF-8 SVG document."""
    w, h = page.width, page.height
    bg_kinds = ("dfd_boundary", "tfd_lane")
    backgrounds = [n for n in page.nodes if n.kind in bg_kinds]
    others = [n for n in page.nodes if n.kind not in bg_kinds]

    # Layer order: boundaries & swimlanes -> shapes -> connector lines -> connector labels (always readable)
    parts = (
        [_render_node(n) for n in backgrounds]
        + [_render_node(n) for n in others]
        + [_render_edge_line(e) for e in page.edges]
        + [lbl for e in page.edges if (lbl := _render_edge_labels(e))]
    )
    body = "\n".join(parts)

    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{_fmt(w)}" height="{_fmt(h)}" '
        f'viewBox="0 0 {_fmt(w)} {_fmt(h)}">\n'
        "<defs>\n"
        '  <marker id="edraw-arrow" viewBox="0 0 10 10" refX="9" refY="5" '
        'markerWidth="7" markerHeight="7" orient="auto">\n'
        '    <path d="M 0 1 L 10 5 L 0 9 z" fill="#334155"/>\n'
        "  </marker>\n"
        '  <marker id="edraw-arrow-start" viewBox="0 0 10 10" refX="1" refY="5" '
        'markerWidth="7" markerHeight="7" orient="auto">\n'
        '    <path d="M 10 1 L 0 5 L 10 9 z" fill="#334155"/>\n'
        "  </marker>\n"
        "</defs>\n"
        f'<rect x="0" y="0" width="{_fmt(w)}" height="{_fmt(h)}" fill="#FFFFFF"/>\n'
        f"{body}\n"
        "</svg>\n"
    )


def write_svg(page: DiagramPage, out_path: Path) -> Path:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(build_svg(page), encoding="utf-8")
    return out_path
