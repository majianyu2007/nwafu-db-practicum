"""Chen E-R diagram (分 E-R 图 & 全局 E-R 图) validator and clean auto-layout.

Follows Wang Shan 6th-ed & NWAFU DB practicum conventions:
- Entity: Rectangle (optional weak=true -> double rectangle)
- Attribute: Ellipse (pk=true -> underlined text; multivalued=true -> double ellipse;
  derived=true -> dashed ellipse)
- Relationship: Diamond (optional identifying=true -> double diamond)
- Connectors: Glued undirected straight lines (EndArrowID=0) with cardinality
  labels (1, n, m, p) on entity-relationship legs.
"""

from __future__ import annotations

import math
from collections import defaultdict, deque
from typing import Any

from model import (
    CPoint,
    DiagramPage,
    EdgeConnector,
    NodeShape,
    build_standard_cpoints,
    estimate_text_width,
)

_FILL_ENTITY = "#FFFFFF"
_FILL_REL = "#FFFFFF"
_FILL_ATTR = "#FFFFFF"
_FILL_ATTR_PK = "#FFFFFF"
_STROKE_DARK = "#000000"

_WRAP_BREAK_SUFFIXES = (
    "信息记录", "进入记录", "修改记录", "使用记录", "缺货记录", "充值记录",
    "消费细则", "清单细则", "单细则", "明细", "细则", "记录", "清单", "账单",
    "信息", "流水", "通知单", "进入", "借书", "管理",
)


def _wrap_er_label(name: str, max_chars: int) -> str:
    """Wrap long CJK/mixed E-R entity or relationship labels into 2 balanced lines."""
    s = name.strip()
    if "\n" in s or len(s) <= max_chars:
        return s
    # Only wrap primarily CJK labels cleanly without splitting ASCII words mid-token
    if all(ord(ch) < 0x2E80 for ch in s):
        return s
    for suf in _WRAP_BREAK_SUFFIXES:
        if s.endswith(suf) and len(s) > len(suf) >= 2:
            head = s[: -len(suf)]
            if 2 <= len(head) <= max_chars + 1 and len(suf) <= max_chars + 1:
                return f"{head}\n{suf}"
    split_at = (len(s) + 1) // 2
    if split_at < 2:
        return s
    return f"{s[:split_at]}\n{s[split_at:]}"


def _size_entity(name: str) -> tuple[str, float, float]:
    wrapped = _wrap_er_label(name, 6)
    lines = wrapped.splitlines() or [name]
    max_tw = max(estimate_text_width(ln, 11.5) for ln in lines)
    w = max(94.0, min(162.0, max_tw + 26.0))
    h = 48.0 if len(lines) == 1 else 58.0
    return (wrapped, w, h)


def _size_rel(name: str) -> tuple[str, float, float]:
    wrapped = _wrap_er_label(name, 4)
    lines = wrapped.splitlines() or [name]
    max_tw = max(estimate_text_width(ln, 11.0) for ln in lines)
    if len(lines) == 1:
        w = max(96.0, min(166.0, max_tw * 1.32 + 30.0))
        h = 54.0
    else:
        w = max(108.0, min(176.0, max_tw * 1.52 + 34.0))
        h = 68.0
    return (wrapped, w, h)


def _size_attr(name: str) -> tuple[float, float]:
    w = max(62.0, min(156.0, estimate_text_width(name, 10.0) + 22.0))
    return (w, 34.0)


def _build_er_attr_box_lines(
    entities: list[dict[str, Any]],
    relationships: list[dict[str, Any]],
    max_chars: int = 44,
) -> list[str]:
    """Build wrapped rich-text lines (inline <b> / <u>) for the below-diagram attribute box."""
    lines: list[str] = []
    has_pk = False

    def _emit_group(prefix_rich: str, prefix_plain: str, raw_attrs: list[Any]) -> None:
        nonlocal has_pk
        tokens: list[tuple[str, str]] = []
        for raw_a in raw_attrs:
            a = _normalize_attr_item(raw_a)
            aname = str(a.get("name", "")).strip()
            if not aname:
                continue
            pk = bool(a.get("pk", False))
            if pk:
                has_pk = True
                tokens.append((f"<u>{aname}</u>", aname))
            else:
                tokens.append((aname, aname))
        if not tokens:
            return
        cur_rich = prefix_rich
        cur_plain = prefix_plain
        first_tok = True
        for rich_tok, plain_tok in tokens:
            sep = "" if first_tok else "，"
            if not first_tok and len(cur_plain) + len(sep) + len(plain_tok) > max_chars:
                lines.append(cur_rich + "，")
                cur_rich = "　　" + rich_tok
                cur_plain = "　　" + plain_tok
            else:
                cur_rich += sep + rich_tok
                cur_plain += sep + plain_tok
            first_tok = False
        lines.append(cur_rich)

    for e in entities:
        attrs = list(e.get("attributes") or [])
        if not attrs:
            continue
        ename = str(e.get("name") or e.get("id") or "").strip()
        _emit_group(f"<b>{ename}</b>实体的属性：", f"{ename}实体的属性：", attrs)

    for r in relationships:
        attrs = list(r.get("attributes") or [])
        if not attrs:
            continue
        rname = str(r.get("name") or r.get("id") or "").strip()
        _emit_group(f"<b>{rname}</b>联系的属性：", f"{rname}联系的属性：", attrs)

    if lines and has_pk:
        lines.append("注：带下划线的属性为主码。")
    return lines


def _normalize_attr_item(attr: Any) -> dict[str, Any]:
    """Normalize string or dict attribute spec entries to a dict."""
    if isinstance(attr, str):
        return {"name": attr.strip()}
    if isinstance(attr, dict):
        return attr
    return {"name": ""}


def _dedup_angles(occupied: list[float], tol: float = 1e-3) -> list[float]:
    """Sort & deduplicate normalized angles so duplicate rays (e.g. self-relationships) never create fake 360° gaps."""
    raw = sorted(_normalize_angle(a) for a in occupied)
    dedup: list[float] = []
    for a in raw:
        if not dedup or abs(a - dedup[-1]) > tol:
            dedup.append(a)
    if len(dedup) > 1 and (2.0 * math.pi - dedup[-1] + dedup[0]) <= tol:
        dedup.pop()
    return dedup


def _append_cpoint(node: NodeShape, x: float, y: float, fx: str, fy: str, side: str) -> int:
    """Append a new glued CPoint to a NodeShape and return its 1-based ID."""
    new_id = max((cp.id for cp in node.cpoints), default=0) + 1
    node.cpoints.append(CPoint(new_id, x, y, fx, fy, side))
    return new_id


def _assign_side_cpoints(
    node: NodeShape,
    side: str,
    reqs: list[tuple[int, float]],
) -> dict[int, int]:
    """Assign clean, collision-free CPoint IDs along one side of a node.

    - Preserves dead-straight center port for collinear legs when 2 legs share a side.
    - Dynamically adds evenly distributed glued CPoints on hub entities with >= 4 legs on one side.
    """
    out: dict[int, int] = {}
    n = len(reqs)
    if n == 0:
        return out
    has_12 = len(node.cpoints) >= 12
    if not has_12 or n == 1:
        cp_id = {"top": 1, "right": 2, "bottom": 3, "left": 4}.get(side, 1)
        for leg_idx, _ in reqs:
            out[leg_idx] = cp_id
        return out

    slots = {
        "top": (5, 1, 6),
        "right": (7, 2, 8),
        "bottom": (9, 3, 10),
        "left": (11, 4, 12),
    }[side]
    center_coord = node.y if side in ("left", "right") else node.x

    if n == 2:
        (l0, c0), (l1, c1) = reqs[0], reqs[1]
        d0 = abs(c0 - center_coord)
        d1 = abs(c1 - center_coord)
        if d0 < 14.0 and d0 <= d1:
            out[l0] = slots[1]
            out[l1] = slots[2] if c1 >= center_coord else slots[0]
        elif d1 < 14.0 and d1 < d0:
            out[l1] = slots[1]
            out[l0] = slots[0] if c0 <= center_coord else slots[2]
        else:
            out[l0] = slots[0]
            out[l1] = slots[2]
        return out

    if n == 3:
        for i, (leg_idx, _) in enumerate(reqs):
            out[leg_idx] = slots[i]
        return out

    # Hub side with >= 4 legs: preserve exact 0.50 center port for any collinear leg,
    # distributing remaining legs cleanly on either side across [0.14, 0.86].
    collinear_i: int | None = None
    best_cd = 12.0
    for i, (_leg_idx, coord) in enumerate(reqs):
        d = abs(coord - center_coord)
        if d < best_cd:
            best_cd = d
            collinear_i = i

    ratios: list[float] = []
    if collinear_i is not None and 0 < collinear_i < n - 1:
        left_n = collinear_i
        right_n = n - 1 - collinear_i
        left_ratios = [0.14 + 0.22 * (k / max(1, left_n - 1)) for k in range(left_n)] if left_n > 1 else [0.22]
        right_ratios = [0.64 + 0.22 * (k / max(1, right_n - 1)) for k in range(right_n)] if right_n > 1 else [0.78]
        ratios = left_ratios + [0.50] + right_ratios
    else:
        ratios = [0.16 + 0.68 * (i / (n - 1)) for i in range(n)]

    for i, (leg_idx, _) in enumerate(reqs):
        ratio = ratios[i]
        if side == "top":
            cp_id = _append_cpoint(node, node.width * ratio, 0.0, f"Width*{ratio:.4f}", "0", "top")
        elif side == "bottom":
            cp_id = _append_cpoint(node, node.width * ratio, node.height, f"Width*{ratio:.4f}", "Height*1", "bottom")
        elif side == "left":
            cp_id = _append_cpoint(node, 0.0, node.height * ratio, "0", f"Height*{ratio:.4f}", "left")
        else:
            cp_id = _append_cpoint(node, node.width, node.height * ratio, "Width*1", f"Height*{ratio:.4f}", "right")
        out[leg_idx] = cp_id
    return out


def _build_self_rel_cpoints(
    enode: NodeShape,
    rnode: NodeShape,
    e_side: str,
) -> tuple[tuple[int, int], tuple[int, int]]:
    """Create two symmetric glued CPoint pairs for textbook parallel self-relationships (e.g. 职工 — 1/n — 领导)."""
    if e_side in ("top", "bottom"):
        dx = min(enode.width * 0.22, rnode.width * 0.24)
        er0 = 0.5 - dx / enode.width
        er1 = 0.5 + dx / enode.width
        ey = 0.0 if e_side == "top" else enode.height
        efy = "0" if e_side == "top" else "Height*1"
        ecp0 = _append_cpoint(enode, enode.width * er0, ey, f"Width*{er0:.4f}", efy, e_side)
        ecp1 = _append_cpoint(enode, enode.width * er1, ey, f"Width*{er1:.4f}", efy, e_side)

        u = max(0.06, min(0.42, dx / rnode.width))
        rr0 = 0.5 - u
        rr1 = 0.5 + u
        # Diamond boundary: top edges at y=u*h (when r below e); bottom edges at y=(1-u)*h (when r above e)
        ry_ratio = (1.0 - u) if e_side == "top" else u
        r_side_tag = "bottom" if e_side == "top" else "top"
        rcp0 = _append_cpoint(
            rnode, rnode.width * rr0, rnode.height * ry_ratio,
            f"Width*{rr0:.4f}", f"Height*{ry_ratio:.4f}", r_side_tag,
        )
        rcp1 = _append_cpoint(
            rnode, rnode.width * rr1, rnode.height * ry_ratio,
            f"Width*{rr1:.4f}", f"Height*{ry_ratio:.4f}", r_side_tag,
        )
        return ((ecp0, rcp0), (ecp1, rcp1))

    dy = min(enode.height * 0.24, rnode.height * 0.22)
    er0 = 0.5 - dy / enode.height
    er1 = 0.5 + dy / enode.height
    ex = 0.0 if e_side == "left" else enode.width
    efx = "0" if e_side == "left" else "Width*1"
    ecp0 = _append_cpoint(enode, ex, enode.height * er0, efx, f"Height*{er0:.4f}", e_side)
    ecp1 = _append_cpoint(enode, ex, enode.height * er1, efx, f"Height*{er1:.4f}", e_side)

    v = max(0.06, min(0.42, dy / rnode.height))
    rr0 = 0.5 - v
    rr1 = 0.5 + v
    rx_ratio = (1.0 - v) if e_side == "left" else v
    r_side_tag = "right" if e_side == "left" else "left"
    rcp0 = _append_cpoint(
        rnode, rnode.width * rx_ratio, rnode.height * rr0,
        f"Width*{rx_ratio:.4f}", f"Height*{rr0:.4f}", r_side_tag,
    )
    rcp1 = _append_cpoint(
        rnode, rnode.width * rx_ratio, rnode.height * rr1,
        f"Width*{rx_ratio:.4f}", f"Height*{rr1:.4f}", r_side_tag,
    )
    return ((ecp0, rcp0), (ecp1, rcp1))


def format_er_attributes_text(specs: list[dict[str, Any]], *, fmt: str = "md") -> str:
    """Format NWAFU / Wang Shan P226-227 under-figure entity & relationship attribute lists.

    Matches video 2.2 official submission norm: diagrams show Entity-Relationship skeletons only,
    while attributes are listed below each local E-R diagram in text with primary keys underlined.
    """
    is_typ = fmt.strip().lower() == "typ"

    def _fmt_attr_list(raw_attrs: list[Any]) -> str:
        parts: list[str] = []
        for raw in raw_attrs:
            a = _normalize_attr_item(raw)
            aname = str(a.get("name", "")).strip()
            if not aname:
                continue
            if bool(a.get("pk", False)):
                parts.append(f"#underline[{aname}]" if is_typ else f"<u>{aname}</u>")
            else:
                parts.append(aname)
        return "，".join(parts)

    blocks: list[str] = []
    for idx, spec in enumerate(specs, start=1):
        heading = str(spec.get("title") or spec.get("page_name") or f"E-R 图 {idx}").strip()
        ent_lines: list[str] = []
        for e in spec.get("entities") or []:
            if not isinstance(e, dict):
                continue
            attrs = list(e.get("attributes") or [])
            if not attrs:
                continue
            ename = str(e.get("name") or e.get("id") or "").strip()
            joined = _fmt_attr_list(attrs)
            if joined:
                if is_typ:
                    ent_lines.append(f"- *{ename}*（{joined}）")
                else:
                    ent_lines.append(f"- **{ename}**（{joined}）")
        rel_lines: list[str] = []
        for r in spec.get("relationships") or []:
            if not isinstance(r, dict):
                continue
            attrs = list(r.get("attributes") or [])
            if not attrs:
                continue
            rname = str(r.get("name") or r.get("id") or "").strip()
            joined = _fmt_attr_list(attrs)
            if joined:
                if is_typ:
                    rel_lines.append(f"- *{rname}*（{joined}）")
                else:
                    rel_lines.append(f"- **{rname}**（{joined}）")
        if not ent_lines and not rel_lines:
            continue
        sec_lines: list[str] = []
        if len(specs) > 1:
            sec_lines.append(f"=== {heading}" if is_typ else f"### {heading}")
        if ent_lines:
            sec_lines.append("各实体属性如下（带下划线者为主码）：")
            sec_lines.extend(ent_lines)
        if rel_lines:
            sec_lines.append("联系属性如下：")
            sec_lines.extend(rel_lines)
        blocks.append("\n".join(sec_lines))

    return "\n\n".join(blocks) + ("\n" if blocks else "")


def _closest_cpoint(node: NodeShape, target_x: float, target_y: float) -> int:
    best_id = 1
    best_d2 = 1e18
    for cp in node.cpoints:
        if cp.side == "center":
            continue
        wx, wy = node.left + cp.x, node.top + cp.y
        d2 = (wx - target_x) ** 2 + (wy - target_y) ** 2
        if d2 < best_d2:
            best_d2 = d2
            best_id = cp.id
    return best_id


def _normalize_angle(a: float) -> float:
    while a < 0:
        a += 2.0 * math.pi
    while a >= 2.0 * math.pi:
        a -= 2.0 * math.pi
    return a


def _largest_free_arc(
    occupied: list[float],
    prefer_angle: float,
    *,
    oval_clearance_rad: float = 0.0,
) -> tuple[float, float]:
    """Return (start_angle, span) of a clean angular fan well clear of incident edges."""
    if not occupied:
        return (prefer_angle - math.radians(80), math.radians(160))
    angles = _dedup_angles(occupied)
    gaps: list[tuple[float, float, float]] = []
    for i in range(len(angles)):
        a0 = angles[i]
        a1 = angles[(i + 1) % len(angles)]
        span = (a1 - a0) % (2.0 * math.pi)
        if span < 1e-4:
            span = 2.0 * math.pi
        mid = _normalize_angle(a0 + span * 0.5)
        diff = abs(((mid - prefer_angle + math.pi) % (2.0 * math.pi)) - math.pi)
        score = span - 0.15 * diff
        gaps.append((score, a0, span))
    gaps.sort(reverse=True)
    _, start, span = gaps[0]
    # Keep attribute ovals cleanly clear of every incident relationship edge & cardinality label
    base_clear = max(math.radians(34), oval_clearance_rad)
    min_clear = min(base_clear, span * 0.30)
    usable = max(math.radians(22), span - 2.0 * min_clear)
    max_fan = math.radians(175)
    if usable > max_fan:
        mid = start + span * 0.5
        return (mid - max_fan * 0.5, max_fan)
    return (start + min_clear, usable)


def _free_arcs(
    occupied: list[float],
    prefer_angle: float,
    *,
    oval_clearance_rad: float = 0.0,
    min_usable_rad: float = math.radians(36),
) -> list[tuple[float, float]]:
    """Return usable angular arcs sorted by quality (largest + closest to prefer_angle)."""
    if not occupied:
        return [(prefer_angle - math.radians(85), math.radians(170))]
    angles = _dedup_angles(occupied)
    base_clear = max(math.radians(30), oval_clearance_rad)
    arcs: list[tuple[float, float, float]] = []
    for i in range(len(angles)):
        a0 = angles[i]
        a1 = angles[(i + 1) % len(angles)]
        span = (a1 - a0) % (2.0 * math.pi)
        if span < 1e-4:
            span = 2.0 * math.pi
        min_clear = min(base_clear, span * 0.28)
        usable = span - 2.0 * min_clear
        if usable < min_usable_rad and len(angles) > 1:
            continue
        usable = max(math.radians(22), usable)
        mid = _normalize_angle(a0 + span * 0.5)
        diff = abs(((mid - prefer_angle + math.pi) % (2.0 * math.pi)) - math.pi)
        score = span - 0.14 * diff
        max_fan = math.radians(175)
        if usable > max_fan:
            arcs.append((score, mid - max_fan * 0.5, max_fan))
        else:
            arcs.append((score, a0 + min_clear, usable))
    if not arcs:
        return [_largest_free_arc(occupied, prefer_angle, oval_clearance_rad=oval_clearance_rad)]
    arcs.sort(reverse=True)
    return [(st, sp) for _, st, sp in arcs]


def _segment_hits_ellipse(
    p0: tuple[float, float],
    p1: tuple[float, float],
    cx: float,
    cy: float,
    rx: float,
    ry: float,
    pad: float = 4.0,
) -> bool:
    """Exact quadratic test for whether segment p0->p1 enters ellipse (cx, cy, rx+pad, ry+pad)."""
    ax = rx + pad
    ay = ry + pad
    if ax <= 0.0 or ay <= 0.0:
        return False
    x0 = (p0[0] - cx) / ax
    y0 = (p0[1] - cy) / ay
    dx = (p1[0] - p0[0]) / ax
    dy = (p1[1] - p0[1]) / ay
    a = dx * dx + dy * dy
    if a < 1e-12:
        return (x0 * x0 + y0 * y0) < 1.0
    b = 2.0 * (x0 * dx + y0 * dy)
    c = x0 * x0 + y0 * y0 - 1.0
    disc = b * b - 4.0 * a * c
    if disc <= 1e-9:
        return False
    sq = math.sqrt(disc)
    t1 = (-b - sq) / (2.0 * a)
    t2 = (-b + sq) / (2.0 * a)
    return (t2 > 0.02) and (t1 < 0.98)


def _segment_hits_rect_any(
    p0: tuple[float, float],
    p1: tuple[float, float],
    box: tuple[float, float, float, float],
    pad: float = 2.0,
) -> bool:
    """Liang-Barsky segment vs axis-aligned rectangle test (supports diagonal spokes)."""
    l, t, r, b = box[0] - pad, box[1] - pad, box[2] + pad, box[3] + pad
    x0, y0 = p0
    dx, dy = p1[0] - x0, p1[1] - y0
    t0, t1 = 0.0, 1.0
    for p, q in ((-dx, x0 - l), (dx, r - x0), (-dy, y0 - t), (dy, b - y0)):
        if abs(p) < 1e-12:
            if q < 0.0:
                return False
        else:
            u = q / p
            if p < 0.0:
                if u > t1:
                    return False
                if u > t0:
                    t0 = u
            else:
                if u < t0:
                    return False
                if u < t1:
                    t1 = u
    return t1 > max(0.02, t0) and t0 < min(0.98, t1)


def _point_to_segment_closest(
    px: float,
    py: float,
    ax: float,
    ay: float,
    bx: float,
    by: float,
) -> tuple[float, float, float]:
    """Return (closest_x, closest_y, distance) from point (px, py) to segment AB."""
    vx, vy = bx - ax, by - ay
    denom = vx * vx + vy * vy
    if denom < 1e-6:
        return (ax, ay, math.hypot(px - ax, py - ay))
    t = max(0.0, min(1.0, ((px - ax) * vx + (py - ay) * vy) / denom))
    cx, cy = ax + t * vx, ay + t * vy
    return (cx, cy, math.hypot(px - cx, py - cy))


def _place_skeleton_grid(
    ent_ids: list[str],
    rel_ids: list[str],
    rel_ends: dict[str, list[str]],
    has_attrs: bool,
    *,
    step_x_override: float | None = None,
    step_y_override: float | None = None,
) -> tuple[dict[str, tuple[float, float]], dict[str, tuple[int, int]]]:
    """Place Entities and Relationships on a compact, low-crossing 2D grid targeting 4:3~16:10."""
    adj: dict[str, list[str]] = defaultdict(list)
    for rid in rel_ids:
        for eid in rel_ends[rid]:
            if eid not in adj[rid]:
                adj[rid].append(eid)
            if rid not in adj[eid]:
                adj[eid].append(rid)

    ent_set = set(ent_ids)
    all_ids = ent_ids + rel_ids
    ordered_ents = sorted(ent_ids, key=lambda e: (-len(adj[e]), ent_ids.index(e)))

    step_x = step_x_override if step_x_override is not None else (270.0 if has_attrs else 188.0)
    step_y = step_y_override if step_y_override is not None else (240.0 if has_attrs else 150.0)
    target_ratio = 1.45

    def _aspect_penalty(occ_keys: list[tuple[int, int]]) -> float:
        if not occ_keys:
            return 0.0
        min_gx = min(x for x, _ in occ_keys)
        max_gx = max(x for x, _ in occ_keys)
        min_gy = min(y for _, y in occ_keys)
        max_gy = max(y for _, y in occ_keys)
        w = max(1, max_gx - min_gx + 1) * step_x
        h = max(1, max_gy - min_gy + 1) * step_y
        ratio = w / h
        if ratio > 1.72:
            return (ratio - 1.72) * 9.0
        if ratio < 1.28:
            return (1.28 - ratio) * 9.0
        return abs(ratio - target_ratio) * 1.4

    # 1. Lay out each connected component on its own local integer grid
    visited: set[str] = set()
    components: list[dict[str, tuple[int, int]]] = []

    def _layout_component(root: str) -> dict[str, tuple[int, int]]:
        occ: dict[tuple[int, int], str] = {}
        pos: dict[str, tuple[int, int]] = {}

        def _put(uid: str, gx: int, gy: int) -> None:
            pos[uid] = (gx, gy)
            occ[(gx, gy)] = uid
            visited.add(uid)

        def _find_free_near(tx: int, ty: int, pref_dirs: list[tuple[int, int]]) -> tuple[int, int]:
            cands: list[tuple[int, int]] = []
            for dx, dy in pref_dirs:
                if (tx + dx, ty + dy) not in occ:
                    cands.append((tx + dx, ty + dy))
            if not cands:
                for r in range(1, 14):
                    for dx in range(-r, r + 1):
                        for dy in (-r + abs(dx), r - abs(dx)):
                            if (tx + dx, ty + dy) not in occ:
                                cands.append((tx + dx, ty + dy))
                    if cands:
                        break
            if not cands:
                return (tx, ty + 10)

            occ_list = list(occ.keys())
            cx_occ = sum(x for x, _ in occ_list) / max(1, len(occ_list))
            cy_occ = sum(y for _, y in occ_list) / max(1, len(occ_list))
            best_xy = cands[0]
            best_score = 1e18
            for nx, ny in cands:
                dist_p = abs(nx - tx) + abs(ny - ty)
                is_diag = 1 if (nx != tx and ny != ty) else 0
                ap = _aspect_penalty(occ_list + [(nx, ny)])
                ap_w = 0.6 if len(occ_list) <= 8 else 2.2
                center_d = abs(nx - cx_occ) * 0.22 + abs(ny - cy_occ) * 0.22
                # Strongly favor cardinal straight lines over diagonal bends, plus balanced canvas ratio
                score = dist_p * 2.2 + is_diag * 8.5 + ap * ap_w + center_d
                if score < best_score:
                    best_score = score
                    best_xy = (nx, ny)
            return best_xy

        _put(root, 0, 0)
        q = deque([root])
        while q:
            u = q.popleft()
            ux, uy = pos[u]
            neighbors = [v for v in adj[u] if v not in pos]
            if u in ent_set:
                dirs = [(1, 0), (0, 1), (-1, 0), (0, -1), (1, 1), (-1, 1), (1, -1), (-1, -1)]
            else:
                placed_parents = [p for p in adj[u] if p in pos]
                if placed_parents:
                    px0, py0 = pos[placed_parents[0]]
                    sx = max(-1, min(1, ux - px0))
                    sy = max(-1, min(1, uy - py0))
                    if sx != 0 and sy == 0:
                        dirs = [(sx, 0), (0, 1), (0, -1), (sx, 1), (sx, -1)]
                    elif sy != 0 and sx == 0:
                        dirs = [(0, sy), (1, 0), (-1, 0), (1, sy), (-1, sy)]
                    else:
                        dirs = [(1, 0), (0, 1), (-1, 0), (0, -1)]
                else:
                    dirs = [(1, 0), (0, 1), (-1, 0), (0, -1)]
            for nb in neighbors:
                px, py = _find_free_near(ux, uy, dirs)
                _put(nb, px, py)
                q.append(nb)

        # Tighten triangle/cycle edges AND pull flat chains into compact 4:3~16:10 shapes,
        # while strictly keeping 2-end relationship diamonds BETWEEN their two entities!
        two_end_rels: list[tuple[str, str, str]] = [
            (rid, rel_ends[rid][0], rel_ends[rid][1])
            for rid in pos
            if rid not in ent_set and len(rel_ends.get(rid, [])) == 2
            and rel_ends[rid][0] in pos and rel_ends[rid][1] in pos
        ]

        if len(pos) >= 3:
            def _layout_cost(cur_pos: dict[str, tuple[int, int]], uid: str, gx: int, gy: int) -> float:
                def _xy(k: str) -> tuple[int, int]:
                    return (gx, gy) if k == uid else cur_pos[k]

                edge_c = 0.0
                for v in adj[uid]:
                    vx, vy = cur_pos[v]
                    d2 = (gx - vx) ** 2 + (gy - vy) ** 2
                    diag_pen = 8.5 if (gx != vx and gy != vy) else 0.0
                    edge_c += d2 + diag_pen

                between_pen = 0.0
                for rid, ea, eb in two_end_rels:
                    rx, ry = _xy(rid)
                    ax, ay = _xy(ea)
                    bx, by = _xy(eb)
                    # Entities sharing a 2-end relationship must not collapse onto adjacent cells
                    # with no room for the diamond between them.
                    if abs(ax - bx) + abs(ay - by) <= 1:
                        between_pen += 28.0
                    min_ex, max_ex = min(ax, bx), max(ax, bx)
                    min_ey, max_ey = min(ay, by), max(ay, by)
                    outside_x = rx < min_ex or rx > max_ex
                    outside_y = ry < min_ey or ry > max_ey
                    # Penalize flinging a diamond outside the axis-aligned span of its two entities.
                    if outside_x and outside_y:
                        between_pen += 24.0
                    elif outside_x or outside_y:
                        between_pen += 14.0
                    # Small bonus when E1-R-E2 form a clean straight line (collinear midpoint)
                    if (rx * 2 == ax + bx) and (ry * 2 == ay + by) and (ax == bx or ay == by):
                        between_pen -= 1.8

                keys = [cur_pos[k] for k in cur_pos if k != uid] + [(gx, gy)]
                min_x = min(x for x, _ in keys)
                max_x = max(x for x, _ in keys)
                min_y = min(y for _, y in keys)
                max_y = max(y for _, y in keys)
                area_c = (max_x - min_x + 1) * (max_y - min_y + 1) * 0.16
                ap_w = 0.45 if len(cur_pos) <= 9 else 1.6
                return edge_c + between_pen + area_c + _aspect_penalty(keys) * ap_w

            for _ in range(10):
                changed = False
                for uid in list(pos.keys()):
                    ox, oy = pos[uid]
                    best_c = _layout_cost(pos, uid, ox, oy)
                    best_xy = (ox, oy)
                    for dx in range(-2, 3):
                        for dy in range(-2, 3):
                            if dx == 0 and dy == 0:
                                continue
                            nx, ny = ox + dx, oy + dy
                            if (nx, ny) in occ:
                                continue
                            # Never pull a node straight onto an orthogonal line between a neighbor and itself
                            if any(
                                (min(nx, pos[v][0]) < tx < max(nx, pos[v][0]) and ny == pos[v][1] == ty)
                                or (min(ny, pos[v][1]) < ty < max(ny, pos[v][1]) and nx == pos[v][0] == tx)
                                for v in adj[uid]
                                for (tx, ty), other in occ.items()
                                if other not in (uid, v)
                            ):
                                continue
                            cand_c = _layout_cost(pos, uid, nx, ny)
                            if cand_c + 0.05 < best_c:
                                best_c = cand_c
                                best_xy = (nx, ny)
                    if best_xy != (ox, oy):
                        del occ[(ox, oy)]
                        pos[uid] = best_xy
                        occ[best_xy] = uid
                        changed = True
                if not changed:
                    break

        min_gx = min(x for x, _ in pos.values())
        min_gy = min(y for _, y in pos.values())
        return {u: (x - min_gx, y - min_gy) for u, (x, y) in pos.items()}

    for root in ordered_ents:
        if root not in visited:
            components.append(_layout_component(root))
    for rid in rel_ids:
        if rid not in visited:
            components.append(_layout_component(rid))

    # 2. Sort islands by bounding-box area descending and 2D-pack into landscape holes
    def _comp_dims(comp: dict[str, tuple[int, int]]) -> tuple[int, int]:
        cw = max(x for x, _ in comp.values()) + 1
        ch = max(y for _, y in comp.values()) + 1
        return (cw, ch)

    components.sort(key=lambda c: (-_comp_dims(c)[0] * _comp_dims(c)[1], -len(c)))

    grid_pos: dict[str, tuple[int, int]] = {}
    occupied: set[tuple[int, int]] = set()
    gap = 1

    def _can_place(comp: dict[str, tuple[int, int]], ox: int, oy: int) -> bool:
        for gx, gy in comp.values():
            tx, ty = gx + ox, gy + oy
            for ddx in range(-gap, gap + 1):
                for ddy in range(-gap, gap + 1):
                    if (tx + ddx, ty + ddy) in occupied:
                        return False
        return True

    for c_idx, comp in enumerate(components):
        if c_idx == 0:
            for u, (gx, gy) in comp.items():
                grid_pos[u] = (gx, gy)
                occupied.add((gx, gy))
            continue

        cw, ch = _comp_dims(comp)
        min_x = min(x for x, _ in occupied)
        max_x = max(x for x, _ in occupied)
        min_y = min(y for _, y in occupied)
        max_y = max(y for _, y in occupied)

        best_score: tuple[float, float, float] | None = None
        best_off = (max_x + gap + 1, min_y)
        for oy in range(min_y, max_y + gap + 2):
            for ox in range(min_x, max_x + gap + 2):
                if not _can_place(comp, ox, oy):
                    continue
                n_min_x = min(min_x, ox)
                n_max_x = max(max_x, ox + cw - 1)
                n_min_y = min(min_y, oy)
                n_max_y = max(max_y, oy + ch - 1)
                nw = n_max_x - n_min_x + 1
                nh = n_max_y - n_min_y + 1
                area = float(nw * nh)
                ratio = (nw * step_x) / max(1.0, float(nh * step_y))
                aspect_pen = 0.0
                if ratio < 1.22:
                    aspect_pen = (1.22 - ratio) * 16.0
                elif ratio > 1.72:
                    aspect_pen = (ratio - 1.72) * 14.0
                score = (area + aspect_pen, float(oy), float(ox))
                if best_score is None or score < best_score:
                    best_score = score
                    best_off = (ox, oy)

        ox, oy = best_off
        for u, (gx, gy) in comp.items():
            grid_pos[u] = (gx + ox, gy + oy)
            occupied.add((gx + ox, gy + oy))

    # Compact completely empty grid columns/rows
    used_xs = sorted({x for x, _ in grid_pos.values()})
    used_ys = sorted({y for _, y in grid_pos.values()})
    x_map = {x: i for i, x in enumerate(used_xs)}
    y_map = {y: i for i, y in enumerate(used_ys)}
    grid_pos = {u: (x_map[gx], y_map[gy]) for u, (gx, gy) in grid_pos.items()}

    coords: dict[str, tuple[float, float]] = {}
    for uid in all_ids:
        gx, gy = grid_pos[uid]
        coords[uid] = (gx * step_x, gy * step_y)
    return (coords, grid_pos)


def _relax_attribute_overlaps(
    attr_nodes: list[NodeShape],
    fixed_nodes: list[NodeShape],
    parent_by_attr: dict[str, NodeShape],
    edge_segments: list[tuple[tuple[float, float], tuple[float, float], str, str]] | None = None,
    iterations: int = 56,
) -> None:
    """Push overlapping attribute ovals apart and clear of nodes & connector lines."""
    pad_x, pad_y = 18.0, 14.0
    segs = edge_segments or []
    for _ in range(iterations):
        moved = False
        # Attribute vs Attribute
        for i in range(len(attr_nodes)):
            a = attr_nodes[i]
            for j in range(i + 1, len(attr_nodes)):
                b = attr_nodes[j]
                ox = (a.width + b.width) * 0.5 + pad_x - abs(a.x - b.x)
                oy = (a.height + b.height) * 0.5 + pad_y - abs(a.y - b.y)
                if ox > 0 and oy > 0:
                    moved = True
                    if ox < oy:
                        push = ox * 0.52
                        sgn = -1.0 if a.x <= b.x else 1.0
                        a.x += sgn * push
                        b.x -= sgn * push
                    else:
                        push = oy * 0.52
                        sgn = -1.0 if a.y <= b.y else 1.0
                        a.y += sgn * push
                        b.y -= sgn * push

        # Attribute vs Fixed (Entity / Relationship)
        for a in attr_nodes:
            for fx in fixed_nodes:
                ox = (a.width + fx.width) * 0.5 + 20.0 - abs(a.x - fx.x)
                oy = (a.height + fx.height) * 0.5 + 18.0 - abs(a.y - fx.y)
                if ox > 0 and oy > 0:
                    moved = True
                    parent = parent_by_attr[a.uid]
                    dx = a.x - fx.x
                    dy = a.y - fx.y
                    if abs(dx) < 1e-3 and abs(dy) < 1e-3:
                        dx, dy = a.x - parent.x, a.y - parent.y - 10.0
                    if ox < oy:
                        a.x += (ox + 2.0) * (1.0 if dx >= 0 else -1.0)
                    else:
                        a.y += (oy + 2.0) * (1.0 if dy >= 0 else -1.0)

        # Attribute vs Entity-Relationship connector segments (never sit on a line!)
        for a in attr_nodes:
            clear_r = max(a.height * 0.5 + 12.0, min(a.width * 0.5 + 8.0, 44.0))
            for (ax, ay), (bx, by), _u, _v in segs:
                cx, cy, dist = _point_to_segment_closest(a.x, a.y, ax, ay, bx, by)
                # Account for horizontal oval width when segment is mostly vertical
                seg_dx, seg_dy = bx - ax, by - ay
                seg_len = math.hypot(seg_dx, seg_dy) or 1.0
                nx, ny = -seg_dy / seg_len, seg_dx / seg_len
                eff_r = math.hypot(nx * (a.width * 0.5 + 10.0), ny * (a.height * 0.5 + 10.0))
                if dist < eff_r:
                    moved = True
                    push = min(24.0, (eff_r - dist) * 0.75 + 2.0)
                    if dist > 1e-3:
                        ux, uy = (a.x - cx) / dist, (a.y - cy) / dist
                    else:
                        ux, uy = nx, ny
                    a.x += ux * push
                    a.y += uy * push
                elif dist < clear_r and (a.x - cx) * (a.x - cx) + (a.y - cy) * (a.y - cy) < clear_r * clear_r:
                    pass
        if not moved:
            break


def _seg_hits_rect_er(
    p0: tuple[float, float],
    p1: tuple[float, float],
    box: tuple[float, float, float, float],
) -> bool:
    x0, y0 = p0
    x1, y1 = p1
    l, t, r, b = box
    if abs(x0 - x1) < 1.0:
        ymin, ymax = min(y0, y1), max(y0, y1)
        return (l < x0 < r) and (ymax > t and ymin < b)
    if abs(y0 - y1) < 1.0:
        xmin, xmax = min(x0, x1), max(x0, x1)
        return (t < y0 < b) and (xmax > l and xmin < r)
    return False


def _polyline_hits_any_er(
    pts: list[tuple[float, float]],
    boxes: list[tuple[float, float, float, float]],
) -> int:
    hits = 0
    for i in range(len(pts) - 1):
        for ob in boxes:
            if _seg_hits_rect_er(pts[i], pts[i + 1], ob):
                hits += 1
    return hits


def _pick_er_side(node: NodeShape, target_x: float, target_y: float) -> str:
    dx = target_x - node.x
    dy = target_y - node.y
    if abs(dx) >= abs(dy) * 0.85:
        return "right" if dx >= 0 else "left"
    return "bottom" if dy >= 0 else "top"


def _pick_er_side_cp(node: NodeShape, side: str, slot_idx: int, slot_total: int) -> int:
    has_12 = len(node.cpoints) >= 12
    if not has_12 or slot_total <= 1:
        return {"top": 1, "right": 2, "bottom": 3, "left": 4}.get(side, 1)
    slots = {
        "top": (5, 1, 6),
        "right": (7, 2, 8),
        "bottom": (9, 3, 10),
        "left": (11, 4, 12),
    }[side]
    if slot_total == 2:
        return slots[0] if slot_idx == 0 else slots[2]
    return slots[slot_idx % 3]


def _resolve_attribute_ray_overlaps(
    attr_nodes: list[NodeShape],
    fixed_nodes: list[NodeShape],
    parent_by_attr: dict[str, NodeShape],
    edge_segments: list[tuple[tuple[float, float], tuple[float, float], str, str]] | None = None,
    iterations: int = 48,
) -> None:
    """Guarantee no attribute spoke ray passes through any other attribute ellipse or fixed node."""
    segs = edge_segments or []
    for _ in range(iterations):
        moved = False
        # 1. Spoke vs OTHER attribute ellipses
        for a in attr_nodes:
            p = parent_by_attr[a.uid]
            pcp = _closest_cpoint(p, a.x, a.y)
            acp = _closest_cpoint(a, p.x, p.y)
            p_pt = p.cpoint_world(pcp)
            a_pt = a.cpoint_world(acp)
            vx, vy = a.x - p.x, a.y - p.y
            vlen = math.hypot(vx, vy) or 1.0
            ux, uy = vx / vlen, vy / vlen
            tx, ty = -uy, ux  # unit tangent perpendicular to spoke

            for b in attr_nodes:
                if b.uid == a.uid:
                    continue
                if not (
                    _segment_hits_ellipse(p_pt, a_pt, b.x, b.y, b.width * 0.5, b.height * 0.5, pad=4.0)
                    or _segment_hits_ellipse((p.x, p.y), (a.x, a.y), b.x, b.y, b.width * 0.5, b.height * 0.5, pad=2.0)
                ):
                    continue
                moved = True
                # Determine side of ray on which b's center lies
                cross = ux * (b.y - p.y) - uy * (b.x - p.x)
                sgn = 1.0 if cross >= 0.0 else -1.0
                # Push blocker tangentially away from spoke, and outer attr slightly radially outward + opposite tangent
                b_same_parent = parent_by_attr[b.uid].uid == p.uid
                if b_same_parent:
                    b.x += tx * sgn * 16.0
                    b.y += ty * sgn * 16.0
                    a.x -= tx * sgn * 10.0
                    a.y -= ty * sgn * 10.0
                    # If b is closer to p than a, nudge a outward slightly to keep arc uncluttered
                    if math.hypot(b.x - p.x, b.y - p.y) < vlen:
                        a.x += ux * 8.0
                        a.y += uy * 8.0
                else:
                    a.x -= tx * sgn * 14.0
                    a.y -= ty * sgn * 14.0
                    b.x += tx * sgn * 10.0
                    b.y += ty * sgn * 10.0

        # 2. Spoke vs non-parent fixed nodes
        for a in attr_nodes:
            p = parent_by_attr[a.uid]
            pcp = _closest_cpoint(p, a.x, a.y)
            acp = _closest_cpoint(a, p.x, p.y)
            p_pt = p.cpoint_world(pcp)
            a_pt = a.cpoint_world(acp)
            for fx in fixed_nodes:
                if fx.uid == p.uid:
                    continue
                if _segment_hits_rect_any(p_pt, a_pt, (fx.left, fx.top, fx.right, fx.bottom), pad=2.0):
                    moved = True
                    vx, vy = a.x - p.x, a.y - p.y
                    vlen = math.hypot(vx, vy) or 1.0
                    tx, ty = -vy / vlen, vx / vlen
                    cross = vx * (fx.y - p.y) - vy * (fx.x - p.x)
                    sgn = -1.0 if cross >= 0.0 else 1.0
                    a.x += tx * sgn * 18.0
                    a.y += ty * sgn * 18.0

        if moved:
            _relax_attribute_overlaps(attr_nodes, fixed_nodes, parent_by_attr, edge_segments=segs, iterations=8)
        else:
            break


def _seg_parallel_conflict(
    p0: tuple[float, float],
    p1: tuple[float, float],
    existing_segs: list[tuple[tuple[float, float], tuple[float, float]]],
    min_pitch: float = 18.0,
) -> tuple[int, int]:
    """Return (parallel_close_count, crossing_count) against existing orthogonal segments."""
    x0, y0 = p0
    x1, y1 = p1
    is_h = abs(y0 - y1) < 1.2
    par_hits = 0
    cross_hits = 0
    if is_h:
        lo, hi = min(x0, x1), max(x0, x1)
        if hi - lo < 2.0:
            return (0, 0)
        y = (y0 + y1) * 0.5
        for (ax, ay), (bx, by) in existing_segs:
            if abs(ay - by) < 1.2:
                elo, ehi = min(ax, bx), max(ax, bx)
                if abs((ay + by) * 0.5 - y) < min_pitch and (hi > elo - 2.0 and lo < ehi + 2.0):
                    par_hits += 1
            elif abs(ax - bx) < 1.2:
                ex = (ax + bx) * 0.5
                elo, ehi = min(ay, by), max(ay, by)
                if (lo + 2.0 < ex < hi - 2.0) and (elo + 2.0 < y < ehi - 2.0):
                    cross_hits += 1
    elif abs(x0 - x1) < 1.2:
        lo, hi = min(y0, y1), max(y0, y1)
        if hi - lo < 2.0:
            return (0, 0)
        x = (x0 + x1) * 0.5
        for (ax, ay), (bx, by) in existing_segs:
            if abs(ax - bx) < 1.2:
                elo, ehi = min(ay, by), max(ay, by)
                if abs((ax + bx) * 0.5 - x) < min_pitch and (hi > elo - 2.0 and lo < ehi + 2.0):
                    par_hits += 1
            elif abs(ay - by) < 1.2:
                ey = (ay + by) * 0.5
                elo, ehi = min(ax, bx), max(ax, bx)
                if (lo + 2.0 < ey < hi - 2.0) and (elo + 2.0 < x < ehi - 2.0):
                    cross_hits += 1
    return (par_hits, cross_hits)


def _simplify_orthogonal(
    pts: list[tuple[float, float]],
    eps: float = 0.5,
) -> list[tuple[float, float]]:
    """Remove zero-length segments and redundant collinear vertices from an orthogonal polyline."""
    if len(pts) <= 2:
        return list(pts)
    dedup: list[tuple[float, float]] = [pts[0]]
    for pt in pts[1:]:
        if abs(pt[0] - dedup[-1][0]) > eps or abs(pt[1] - dedup[-1][1]) > eps:
            dedup.append(pt)
    if len(dedup) < 2:
        return [pts[0], pts[-1]]
    if abs(dedup[-1][0] - pts[-1][0]) > 1e-6 or abs(dedup[-1][1] - pts[-1][1]) > 1e-6:
        dedup[-1] = pts[-1]
    out: list[tuple[float, float]] = [dedup[0]]
    for pt in dedup[1:]:
        while len(out) >= 2:
            a, b = out[-2], out[-1]
            same_x = abs(a[0] - b[0]) <= eps and abs(b[0] - pt[0]) <= eps
            same_y = abs(a[1] - b[1]) <= eps and abs(b[1] - pt[1]) <= eps
            if same_x or same_y:
                out.pop()
            else:
                break
        out.append(pt)
    return out


def _port_normal_violations(
    pts: list[tuple[float, float]],
    e_side: str,
    r_side: str,
) -> int:
    """Count exit/entry violations against strict outward port normals (0, 1, or 2)."""
    clean = _simplify_orthogonal(pts)
    if len(clean) < 2:
        return 2
    dx0, dy0 = clean[1][0] - clean[0][0], clean[1][1] - clean[0][1]
    if e_side == "right":
        exit_ok = dx0 > 0.5 and abs(dy0) < 1.0
    elif e_side == "left":
        exit_ok = dx0 < -0.5 and abs(dy0) < 1.0
    elif e_side == "bottom":
        exit_ok = dy0 > 0.5 and abs(dx0) < 1.0
    elif e_side == "top":
        exit_ok = dy0 < -0.5 and abs(dx0) < 1.0
    else:
        exit_ok = True

    dx1, dy1 = clean[-1][0] - clean[-2][0], clean[-1][1] - clean[-2][1]
    if r_side == "left":
        enter_ok = dx1 > 0.5 and abs(dy1) < 1.0
    elif r_side == "right":
        enter_ok = dx1 < -0.5 and abs(dy1) < 1.0
    elif r_side == "top":
        enter_ok = dy1 > 0.5 and abs(dx1) < 1.0
    elif r_side == "bottom":
        enter_ok = dy1 < -0.5 and abs(dx1) < 1.0
    else:
        enter_ok = True

    return (0 if exit_ok else 1) + (0 if enter_ok else 1)


def _route_er_orthogonal(
    p0: tuple[float, float],
    p1: tuple[float, float],
    e_side: str,
    r_side: str,
    other_boxes: list[tuple[float, float, float, float]],
    existing_segs: list[tuple[tuple[float, float], tuple[float, float]]] | None = None,
    endpoint_boxes: list[tuple[float, float, float, float]] | None = None,
) -> list[tuple[float, float]]:
    """Return a clean axis-aligned orthogonal polyline honoring port normals and avoiding boxes/hugs."""
    x0, y0 = p0
    x1, y1 = p1
    ex_segs = existing_segs or []
    all_boxes = other_boxes + (endpoint_boxes or [])
    cands: list[list[tuple[float, float]]] = []

    if abs(y0 - y1) < 2.0 or abs(x0 - x1) < 2.0:
        if abs(y0 - y1) < 2.0:
            ym = (y0 + y1) * 0.5
            pts = [(x0, y0), (x1, y1)] if abs(y0 - y1) < 0.6 else [(x0, y0), (x0, ym), (x1, ym), (x1, y1)]
        else:
            xm = (x0 + x1) * 0.5
            pts = [(x0, y0), (x1, y1)] if abs(x0 - x1) < 0.6 else [(x0, y0), (xm, y0), (xm, y1), (x1, y1)]
        pts = _simplify_orthogonal(pts)
        if _port_normal_violations(pts, e_side, r_side) == 0 and _polyline_hits_any_er(pts, all_boxes) == 0:
            p_conf = sum(_seg_parallel_conflict(pts[i], pts[i + 1], ex_segs)[0] for i in range(len(pts) - 1))
            if p_conf == 0:
                return pts
        cands.append(pts)

    # L-bends and midpoint Z-bends matching exit/entry directions first
    if e_side in ("left", "right") and r_side in ("top", "bottom"):
        cands.append([(x0, y0), (x1, y0), (x1, y1)])
        cands.append([(x0, y0), (x0, y1), (x1, y1)])
    elif e_side in ("top", "bottom") and r_side in ("left", "right"):
        cands.append([(x0, y0), (x0, y1), (x1, y1)])
        cands.append([(x0, y0), (x1, y0), (x1, y1)])
    else:
        mx = (x0 + x1) * 0.5
        my = (y0 + y1) * 0.5
        if e_side in ("left", "right"):
            cands.append([(x0, y0), (mx, y0), (mx, y1), (x1, y1)])
            cands.append([(x0, y0), (x1, y0), (x1, y1)])
            cands.append([(x0, y0), (x0, y1), (x1, y1)])
        else:
            cands.append([(x0, y0), (x0, my), (x1, my), (x1, y1)])
            cands.append([(x0, y0), (x0, y1), (x1, y1)])
            cands.append([(x0, y0), (x1, y0), (x1, y1)])

    # Add offset Z-bend detours + bypass corridors around blocking boxes so lines never pierce or hug
    for off in (-28.0, 28.0, -56.0, 56.0, -90.0, 90.0, -135.0, 135.0, -185.0, 185.0, -240.0, 240.0):
        mx = (x0 + x1) * 0.5 + off
        my = (y0 + y1) * 0.5 + off
        cands.append([(x0, y0), (mx, y0), (mx, y1), (x1, y1)])
        cands.append([(x0, y0), (x0, my), (x1, my), (x1, y1)])
    x_lo, x_hi = min(x0, x1), max(x0, x1)
    y_lo, y_hi = min(y0, y1), max(y0, y1)
    for ob in other_boxes:
        if ob[2] > x_lo - 20.0 and ob[0] < x_hi + 20.0 and ob[3] > y_lo - 20.0 and ob[1] < y_hi + 20.0:
            for pad in (22.0, 44.0):
                for cand_x in (ob[0] - pad, ob[2] + pad):
                    cands.append([(x0, y0), (cand_x, y0), (cand_x, y1), (x1, y1)])
                    if e_side in ("top", "bottom") and r_side in ("top", "bottom"):
                        for stub_byp in (22.0, 48.0):
                            sy_byp = y0 + (stub_byp if e_side == "bottom" else -stub_byp)
                            ry_byp = y1 + (stub_byp if r_side == "bottom" else -stub_byp)
                            cands.append([(x0, y0), (x0, sy_byp), (cand_x, sy_byp), (cand_x, ry_byp), (x1, ry_byp), (x1, y1)])
                for cand_y in (ob[1] - pad, ob[3] + pad):
                    cands.append([(x0, y0), (x0, cand_y), (x1, cand_y), (x1, y1)])
                    if e_side in ("left", "right") and r_side in ("left", "right"):
                        for stub_byp in (22.0, 48.0):
                            sx_byp = x0 + (stub_byp if e_side == "right" else -stub_byp)
                            rx_byp = x1 + (stub_byp if r_side == "right" else -stub_byp)
                            cands.append([(x0, y0), (sx_byp, y0), (sx_byp, cand_y), (rx_byp, cand_y), (rx_byp, y1), (x1, y1)])

    # Port-normal-preserving U/S/Z stubbed detours for all (e_side, r_side) combinations
    for stub in (22.0, 42.0, 68.0):
        sx = x0 + (stub if e_side == "right" else (-stub if e_side == "left" else 0.0))
        sy = y0 + (stub if e_side == "bottom" else (-stub if e_side == "top" else 0.0))
        rx = x1 + (stub if r_side == "right" else (-stub if r_side == "left" else 0.0))
        ry = y1 + (stub if r_side == "bottom" else (-stub if r_side == "top" else 0.0))
        if e_side in ("left", "right") and r_side in ("left", "right"):
            if e_side == r_side:
                x_out = (max(x0, x1) + stub) if e_side == "right" else (min(x0, x1) - stub)
                cands.append([(x0, y0), (x_out, y0), (x_out, y1), (x1, y1)])
            for my in ((y0 + y1) * 0.5, y1 - 36.0, y1 + 36.0, y0 - 48.0, y0 + 48.0):
                cands.append([(x0, y0), (sx, y0), (sx, my), (rx, my), (rx, y1), (x1, y1)])
        elif e_side in ("top", "bottom") and r_side in ("top", "bottom"):
            if e_side == r_side:
                y_out = (max(y0, y1) + stub) if e_side == "bottom" else (min(y0, y1) - stub)
                cands.append([(x0, y0), (x0, y_out), (x1, y_out), (x1, y1)])
            for mx in ((x0 + x1) * 0.5, x1 - 36.0, x1 + 36.0, x0 - 48.0, x0 + 48.0):
                cands.append([(x0, y0), (x0, sy), (mx, sy), (mx, ry), (x1, ry), (x1, y1)])
        elif e_side in ("left", "right") and r_side in ("top", "bottom"):
            cands.append([(x0, y0), (sx, y0), (sx, ry), (x1, ry), (x1, y1)])
            for my in (y1 - 28.0, y1 + 28.0, y0 - 48.0, y0 + 48.0):
                cands.append([(x0, y0), (sx, y0), (sx, my), (x1, my), (x1, y1)])
        else:
            cands.append([(x0, y0), (x0, sy), (rx, sy), (rx, y1), (x1, y1)])
            for mx in (x1 - 28.0, x1 + 28.0, x0 - 48.0, x0 + 48.0):
                cands.append([(x0, y0), (x0, sy), (mx, sy), (mx, y1), (x1, y1)])

    best = _simplify_orthogonal(cands[0])
    best_cost = 1e18
    for idx_c, raw_pts in enumerate(cands):
        pts = _simplify_orthogonal(raw_pts)
        hits = _polyline_hits_any_er(pts, all_boxes)
        port_v = _port_normal_violations(pts, e_side, r_side)
        par_hits = 0
        cross_hits = 0
        for i in range(len(pts) - 1):
            ph, ch = _seg_parallel_conflict(pts[i], pts[i + 1], ex_segs, min_pitch=18.0)
            par_hits += ph
            cross_hits += ch
        bends = max(0, len(pts) - 2)
        length = sum(abs(pts[i + 1][0] - pts[i][0]) + abs(pts[i + 1][1] - pts[i][1]) for i in range(len(pts) - 1))
        cost = (
            hits * 12000.0
            + port_v * 10000.0
            + par_hits * 4500.0
            + cross_hits * 180.0
            + bends * 42.0
            + length * 0.1
            + idx_c * 0.2
        )
        if cost < best_cost:
            best_cost = cost
            best = pts
    return best


def _place_cardinality_label(
    pts: list[tuple[float, float]],
    label: str,
    node_boxes: list[tuple[float, float, float, float]],
    placed_labels: list[tuple[float, float, float, float]],
    edge_idx: int,
    *,
    other_edge_segs: list[tuple[tuple[float, float], tuple[float, float]]] | None = None,
    attr_boxes: list[tuple[float, float, float, float]] | None = None,
    attr_spokes: list[tuple[tuple[float, float], tuple[float, float]]] | None = None,
) -> tuple[float, float]:
    """Place 1/n/m cleanly along the entity leg, close to its midpoint and clear of attributes/spokes."""
    p0 = pts[0]
    p1 = pts[1] if len(pts) > 1 else pts[-1]
    dx, dy = p1[0] - p0[0], p1[1] - p0[1]
    seg_len = math.hypot(dx, dy) or 1.0
    ux, uy = dx / seg_len, dy / seg_len
    nx, ny = -uy, ux
    lw = max(16.0, estimate_text_width(label, 10.5) + 6.0)
    lh = 14.5
    o_segs = other_edge_segs or []
    a_boxes = attr_boxes or []
    a_spokes = attr_spokes or []

    # Preferred perpendicular sign alternates to spread adjacent edges cleanly
    perp_order = (1.0, -1.0) if edge_idx % 2 == 0 else (-1.0, 1.0)
    # Prefer the clear middle portion of the entity leg (avoiding hugging the entity's corner/attributes)
    raw_dists = [seg_len * 0.48, seg_len * 0.36, 38.0, 52.0, 26.0, 68.0]
    dists = sorted({round(min(max(18.0, seg_len - 16.0), d), 1) for d in raw_dists if 16.0 <= d <= max(26.0, seg_len - 10.0)})
    if not dists:
        dists = [min(24.0, seg_len * 0.5)]

    cands: list[tuple[float, float, float]] = []
    for d in dists:
        # Mild preference for sitting near 36%-52% of the first segment (clearly attached to its own leg!)
        mid_target = min(56.0, seg_len * 0.46)
        d_pen = abs(d - mid_target) * 0.12
        for perp, p_pen in ((14.5, 0.0), (24.0, 6.0), (34.0, 14.0), (11.5, 18.0)):
            for sgn in perp_order:
                cands.append((p0[0] + ux * d + nx * perp * sgn, p0[1] + uy * d + ny * perp * sgn, d_pen + p_pen))

    # Also add fallback positions on the second segment when the first leg is short or crowded
    if len(pts) >= 3:
        q0, q1 = pts[1], pts[2]
        qdx, qdy = q1[0] - q0[0], q1[1] - q0[1]
        ql = math.hypot(qdx, qdy) or 1.0
        qux, quy = qdx / ql, qdy / ql
        qnx, qny = -quy, qux
        for d in (18.0, 32.0, 48.0):
            if d < ql - 8.0:
                for perp in (15.0, 25.0):
                    for sgn in perp_order:
                        cands.append((q0[0] + qux * d + qnx * perp * sgn, q0[1] + quy * d + qny * perp * sgn, 24.0 + d * 0.2 + perp * 0.3))

    def _overlaps(a: tuple[float, float, float, float], b: tuple[float, float, float, float], pad: float) -> bool:
        return not (a[2] + pad <= b[0] or b[2] + pad <= a[0] or a[3] + pad <= b[1] or b[3] + pad <= a[1])

    best = (cands[0][0], cands[0][1])
    best_cost = 1e18
    for cx, cy, base_pen in cands:
        box = (cx - lw * 0.5, cy - lh * 0.5, cx + lw * 0.5, cy + lh * 0.5)
        cost = base_pen
        for nb in node_boxes:
            if _overlaps(box, nb, 4.0):
                cost += 12000.0
        # Keep cardinality labels well clear of attribute ovals so readers never confuse ownership
        for ab in a_boxes:
            if _overlaps(box, ab, 12.0):
                cost += 2200.0
        for lb in placed_labels:
            if _overlaps(box, lb, 6.0):
                cost += 8000.0
        # Stay cleanly clear of OTHER edges' segments (so 1/n/m is never masked by a crossing line!)
        for sa, sb in o_segs:
            if _segment_hits_rect_any(sa, sb, box, pad=6.0):
                cost += 3000.0
        # Avoid sitting directly on or next to attribute spokes
        for sa, sb in a_spokes:
            if _segment_hits_rect_any(sa, sb, box, pad=11.0):
                cost += 3400.0
        if cost < best_cost:
            best_cost = cost
            best = (cx, cy)
            if cost < 15.0:
                break

    placed_labels.append((best[0] - lw * 0.5, best[1] - lh * 0.5, best[0] + lw * 0.5, best[1] + lh * 0.5))
    return best


def _compact_grid_bands(
    fixed_nodes: list[NodeShape],
    attr_nodes: list[NodeShape],
    parent_by_attr: dict[str, NodeShape],
    grid_pos: dict[str, tuple[int, int]],
    *,
    pad_x: float = 38.0,
    pad_y: float = 34.0,
) -> None:
    """Compact empty space between grid rows & columns using actual cluster (node + attrs) footprints."""
    attrs_by_parent: dict[str, list[NodeShape]] = defaultdict(list)
    for a in attr_nodes:
        attrs_by_parent[parent_by_attr[a.uid].uid].append(a)

    def _cluster_bbox(n: NodeShape) -> tuple[float, float, float, float]:
        xs0 = [n.left]
        ys0 = [n.top]
        xs1 = [n.right]
        ys1 = [n.bottom]
        for a in attrs_by_parent[n.uid]:
            xs0.append(a.left)
            ys0.append(a.top)
            xs1.append(a.right)
            ys1.append(a.bottom)
        return (min(xs0), min(ys0), max(xs1), max(ys1))

    # Compact columns left-to-right
    col_groups: dict[int, list[NodeShape]] = defaultdict(list)
    row_groups: dict[int, list[NodeShape]] = defaultdict(list)
    for n in fixed_nodes:
        if n.uid in grid_pos:
            gx, gy = grid_pos[n.uid]
            col_groups[gx].append(n)
            row_groups[gy].append(n)

    cols_sorted = sorted(col_groups.keys())
    prev_right: float | None = None
    for gx in cols_sorted:
        ns = col_groups[gx]
        bboxes = [_cluster_bbox(n) for n in ns]
        cur_left = min(b[0] for b in bboxes)
        cur_right = max(b[2] for b in bboxes)
        if prev_right is not None:
            dx = (prev_right + pad_x) - cur_left
            if dx < 0.0:
                for n in ns:
                    n.x += dx
                    for a in attrs_by_parent[n.uid]:
                        a.x += dx
                cur_right += dx
        prev_right = cur_right

    # Compact rows top-to-bottom
    rows_sorted = sorted(row_groups.keys())
    prev_bottom: float | None = None
    for gy in rows_sorted:
        ns = row_groups[gy]
        bboxes = [_cluster_bbox(n) for n in ns]
        cur_top = min(b[1] for b in bboxes)
        cur_bottom = max(b[3] for b in bboxes)
        if prev_bottom is not None:
            dy = (prev_bottom + pad_y) - cur_top
            if dy < 0.0:
                for n in ns:
                    n.y += dy
                    for a in attrs_by_parent[n.uid]:
                        a.y += dy
                cur_bottom += dy
        prev_bottom = cur_bottom


def build_er_page(spec: dict[str, Any], *, id_start: int = 1000) -> DiagramPage:
    """Validate and lay out a Chen E-R diagram spec into a DiagramPage."""
    title = str(spec.get("title", "")).strip()
    page_name = str(spec.get("page_name", "Chen-ER")).strip() or "Chen-ER"
    show_attrs = bool(spec.get("show_attributes", True))

    entities = list(spec.get("entities", []))
    relationships = list(spec.get("relationships", []))

    warnings: list[str] = []
    errors: list[str] = []

    ent_ids: list[str] = []
    ent_by_id: dict[str, dict[str, Any]] = {}
    for e in entities:
        eid = str(e.get("id", "")).strip()
        if not eid:
            errors.append(f"Entity missing 'id': {e}")
            continue
        if eid in ent_by_id:
            errors.append(f"Duplicate entity id '{eid}'")
        ent_ids.append(eid)
        ent_by_id[eid] = e
        raw_e_attrs = [_normalize_attr_item(a) for a in (e.get("attributes") or [])]
        if raw_e_attrs:
            if not any(bool(a.get("pk", False)) for a in raw_e_attrs):
                warnings.append(f"[Chen E-R提示] 实体 '{e.get('name', eid)}' 未标记任何主码属性 (pk: true)")

    if not relationships:
        warnings.append(
            "[课程规范提示] 当前 E-R 图不含任何联系（视频 2.2 明确要求禁止提交孤立的“单实体+属性”图，应绘制包含实体与联系的分/全局 E-R 图）"
        )

    rel_ids: list[str] = []
    rel_ends_ids: dict[str, list[str]] = {}
    ent_degree: dict[str, int] = defaultdict(int)
    mn_rel_names: dict[str, list[str]] = defaultdict(list)

    def _card_base(card_str: str) -> str:
        s = card_str.strip().lower()
        if ".." in s:
            s = s.split("..")[-1].strip()
        return s

    for idx, r in enumerate(relationships, start=1):
        rid = str(r.get("id", f"R{idx}")).strip()
        rname = str(r.get("name", rid)).strip()
        if rid in ent_by_id or rid in rel_ends_ids:
            errors.append(f"Duplicate relationship/entity id '{rid}'")
        rel_ids.append(rid)
        ends = list(r.get("ends", []))
        if len(ends) < 2:
            warnings.append(f"[Chen E-R提示] 联系 '{rname}' 连接实体少于 2 个")
        valid_ends: list[str] = []
        raw_cards: list[str] = []
        for end in ends:
            target = str(end.get("entity", "")).strip()
            c_str = str(end.get("card", "")).strip()
            raw_cards.append(c_str)
            if not c_str:
                warnings.append(f"[Chen E-R规范] 联系 '{rname}' 与实体 '{target or '?'}' 的连线未标注联系类型 (1/n/m/p)")
            if target not in ent_by_id:
                errors.append(f"Relationship '{rid}' references unknown entity '{target}'")
            else:
                valid_ends.append(target)
                ent_degree[target] += 1
        rel_ends_ids[rid] = valid_ends

        # Validate Wang Shan / Video 2.1 cardinality letter conventions (1:1, 1:n, m:n, m:n:p)
        non_empty_bases = [_card_base(c) for c in raw_cards if c]
        if len(ends) == 2 and len(non_empty_bases) == 2:
            b0, b1 = non_empty_bases[0], non_empty_bases[1]
            if (b0 == "1") != (b1 == "1"):
                other = b1 if b0 == "1" else b0
                if other != "n":
                    warnings.append(
                        f"[Chen E-R规范] 二元一对多联系 '{rname}' 建议规范标注为 1:n（当前为 {raw_cards[0]}:{raw_cards[1]}）"
                    )
            elif b0 != "1" and b1 != "1":
                mn_rel_names[rname].append(rid)
                if {b0, b1} != {"m", "n"}:
                    warnings.append(
                        f"[Chen E-R规范] 二元多对多联系 '{rname}' 建议规范标注为 m:n（当前为 {raw_cards[0]}:{raw_cards[1]}）"
                    )
        elif len(ends) >= 3:
            mn_rel_names[rname].append(rid)
            if len(non_empty_bases) == 3 and all(b != "1" for b in non_empty_bases):
                if set(non_empty_bases) != {"m", "n", "p"}:
                    warnings.append(
                        f"[Chen E-R规范] 三元多对多联系 '{rname}' 建议规范标注为 m:n:p（当前为 {':'.join(raw_cards)}）"
                    )

    if len(ent_ids) >= 2 and relationships:
        for eid in ent_ids:
            if ent_degree[eid] == 0:
                ename = str(ent_by_id[eid].get("name", eid)).strip()
                warnings.append(f"[Chen E-R提示] 实体 '{ename}' ({eid}) 未参与任何联系（孤立实体）")

    for rname, rids in mn_rel_names.items():
        if len(rids) > 1:
            warnings.append(
                f"[Chen E-R提示] 多个多对多/多元联系重名 '{rname}' ({', '.join(rids)})，转换为独立关系表时易冲突，建议加序号或细化动词"
            )

    has_any_attrs = show_attrs and (
        any(bool(e.get("attributes")) for e in entities)
        or any(bool(r.get("attributes")) for r in relationships)
    )

    # Estimate max attribute-fan radius so neighboring entities never collide
    max_attr_cnt = 0
    if has_any_attrs:
        for e in entities:
            max_attr_cnt = max(max_attr_cnt, len(e.get("attributes", [])))
        for r in relationships:
            max_attr_cnt = max(max_attr_cnt, len(r.get("attributes", [])))
    if has_any_attrs:
        est_rx = 114.0 + max(0, max_attr_cnt - 3) * 14.0
        est_ry = 94.0 + max(0, max_attr_cnt - 3) * 12.0
        step_x_ov = max(290.0, min(390.0, est_rx * 1.85 + 78.0))
        step_y_ov = max(260.0, min(360.0, est_ry * 1.85 + 78.0))
    else:
        step_x_ov = None
        step_y_ov = None

    # 1. Place entity & relationship skeleton (balanced 4:3~16:10 + island packing)
    skeleton, grid_pos = _place_skeleton_grid(
        ent_ids, rel_ids, rel_ends_ids, has_any_attrs,
        step_x_override=step_x_ov, step_y_override=step_y_ov,
    )

    has_manual_pos = any(
        (it.get("x") is not None) or (it.get("y") is not None)
        for group in (entities, relationships)
        for it in group
    )

    next_id = id_start
    nodes_by_uid: dict[str, NodeShape] = {}
    fixed_nodes: list[NodeShape] = []

    for e in entities:
        eid = str(e["id"]).strip()
        name = str(e.get("name", eid)).strip()
        wrapped_name, w, h = _size_entity(name)
        sx, sy = skeleton[eid]
        if e.get("x") is not None:
            sx = float(e["x"])
        if e.get("y") is not None:
            sy = float(e["y"])
        node = NodeShape(
            uid=eid, edraw_id=next_id, kind="er_entity",
            x=sx, y=sy, width=w, height=h, label=wrapped_name,
            fill=_FILL_ENTITY, stroke=_STROKE_DARK, stroke_width=1.25,
            double_border=bool(e.get("weak", False)), bold=False, font_size=11.5,
            cpoints=build_standard_cpoints(w, h, "er_entity"),
        )
        next_id += 1
        nodes_by_uid[eid] = node
        fixed_nodes.append(node)

    for idx, r in enumerate(relationships, start=1):
        rid = str(r.get("id", f"R{idx}")).strip()
        name = str(r.get("name", rid)).strip()
        wrapped_name, w, h = _size_rel(name)
        sx, sy = skeleton[rid]
        if r.get("x") is not None:
            sx = float(r["x"])
        if r.get("y") is not None:
            sy = float(r["y"])
        node = NodeShape(
            uid=rid, edraw_id=next_id, kind="er_relationship",
            x=sx, y=sy, width=w, height=h, label=wrapped_name,
            fill=_FILL_REL, stroke=_STROKE_DARK, stroke_width=1.25,
            double_border=bool(r.get("identifying", False)), bold=False, font_size=11.0,
            cpoints=build_standard_cpoints(w, h, "er_relationship"),
        )
        next_id += 1
        nodes_by_uid[rid] = node
        fixed_nodes.append(node)

    # 2. Compute occupied edge angles around each entity / relationship for attribute fan placement
    incident_angles: dict[str, list[float]] = defaultdict(list)
    for idx, r in enumerate(relationships, start=1):
        rid = str(r.get("id", f"R{idx}")).strip()
        rnode = nodes_by_uid[rid]
        for eid in rel_ends_ids[rid]:
            enode = nodes_by_uid[eid]
            a_e2r = math.atan2(rnode.y - enode.y, rnode.x - enode.x)
            a_r2e = math.atan2(enode.y - rnode.y, enode.x - rnode.x)
            incident_angles[eid].append(a_e2r)
            incident_angles[rid].append(a_r2e)

    # Diagram centroid (prefer fanning attributes outward from center)
    cx_all = sum(n.x for n in fixed_nodes) / max(1, len(fixed_nodes))
    cy_all = sum(n.y for n in fixed_nodes) / max(1, len(fixed_nodes))

    attr_nodes: list[NodeShape] = []
    parent_by_attr: dict[str, NodeShape] = {}
    attr_links: list[tuple[str, str]] = []

    def _add_attributes(parent_uid: str, attrs: list[dict[str, Any]]) -> None:
        nonlocal next_id
        if not show_attrs or not attrs:
            return
        parent = nodes_by_uid[parent_uid]
        out_ang = (
            math.atan2(parent.y - cy_all, parent.x - cx_all)
            if math.hypot(parent.x - cx_all, parent.y - cy_all) > 10.0
            else -math.pi * 0.5
        )
        n_a = len(attrs)
        # Scale radius gracefully when an entity has many attributes
        rx_dist = max(parent.width * 0.5 + 96.0, 126.0 + max(0, n_a - 3) * 15.0)
        ry_dist = max(parent.height * 0.5 + 88.0, 108.0 + max(0, n_a - 3) * 13.0)
        oval_clear_rad = math.atan2(32.0, max(90.0, ry_dist))
        arcs = _free_arcs(
            incident_angles[parent_uid],
            out_ang,
            oval_clearance_rad=oval_clear_rad,
            min_usable_rad=math.radians(38),
        )

        # If a hub entity (e.g. 会员卡) has many attributes and 2 clean free quadrants,
        # split attributes across the top 2 arcs to eliminate crowding and spoke occlusions!
        placements: list[tuple[float, float, float]] = []  # (ang, r_bump, idx_in_arc)
        if n_a >= 5 and len(arcs) >= 2 and arcs[0][1] < math.radians(125) and arcs[1][1] >= math.radians(40):
            # Proportional split across the two best free arcs
            w0, w1 = max(1e-3, arcs[0][1]), max(1e-3, arcs[1][1])
            n0 = max(2, min(n_a - 2, round(n_a * w0 / (w0 + w1))))
            n1 = n_a - n0
            for arc_idx, cnt in ((0, n0), (1, n1)):
                sa, sp = arcs[arc_idx]
                for k in range(cnt):
                    ang = sa + sp * 0.5 if cnt == 1 else sa + sp * (k / (cnt - 1))
                    r_bump = 64.0 if (cnt >= 4 and sp < math.radians(95) and k % 2 == 1) else 0.0
                    placements.append((ang, r_bump, k))
        else:
            start_a, span = arcs[0]
            stagger = (n_a >= 5 and span < math.radians(160))
            for i in range(n_a):
                ang = start_a + span * 0.5 if n_a == 1 else start_a + span * (i / (n_a - 1))
                r_bump = 68.0 if (stagger and i % 2 == 1) else 0.0
                placements.append((ang, r_bump, i))

        for i, raw_a in enumerate(attrs):
            a = _normalize_attr_item(raw_a)
            aname = str(a.get("name", "")).strip()
            if not aname:
                continue
            pk = bool(a.get("pk", False))
            multivalued = bool(a.get("multivalued", False))
            derived = bool(a.get("derived", False))
            aw, ah = _size_attr(aname)
            ang, r_bump, _ = placements[i]
            ax = float(a["x"]) if a.get("x") is not None else parent.x + math.cos(ang) * (rx_dist + r_bump)
            ay = float(a["y"]) if a.get("y") is not None else parent.y + math.sin(ang) * (ry_dist + r_bump)
            auid = f"{parent_uid}__attr_{i}"
            anode = NodeShape(
                uid=auid, edraw_id=next_id, kind="er_attribute",
                x=ax, y=ay, width=aw, height=ah, label=aname,
                fill=_FILL_ATTR_PK if pk else _FILL_ATTR,
                stroke=_STROKE_DARK, stroke_width=1.1,
                dashed=derived, double_border=multivalued,
                underline=pk, bold=False, font_size=10.0,
                cpoints=build_standard_cpoints(aw, ah, "er_attribute"),
            )
            next_id += 1
            nodes_by_uid[auid] = anode
            attr_nodes.append(anode)
            parent_by_attr[auid] = parent
            attr_links.append((parent_uid, auid))

    for e in entities:
        _add_attributes(str(e["id"]).strip(), list(e.get("attributes", [])))
    for idx, r in enumerate(relationships, start=1):
        rid = str(r.get("id", f"R{idx}")).strip()
        _add_attributes(rid, list(r.get("attributes", [])))

    # 3. Compact empty space between grid rows/columns in BOTH attribute & skeleton modes
    #    (video 2.2 explicitly stresses compact layout & short wires for paper readability)
    if not has_manual_pos:
        if attr_nodes:
            _compact_grid_bands(fixed_nodes, attr_nodes, parent_by_attr, grid_pos, pad_x=32.0, pad_y=22.0)
        else:
            _compact_grid_bands(fixed_nodes, [], {}, grid_pos, pad_x=46.0, pad_y=38.0)

    # 4. Pre-plan Entity <-> Relationship orthogonal edges BEFORE final attribute relaxation
    #    Detect self-relationships (same entity twice on one diamond) for clean parallel same-side routing;
    #    claim cardinal legs on diamonds first so diagonal legs pick FREE vertices (prevents false double-lines!)
    er_legs: list[dict[str, Any]] = []
    side_reqs: dict[tuple[str, str], list[tuple[int, float]]] = defaultdict(list)
    raw_legs: list[tuple[int, float, int, str, str, str, str, int, bool]] = []
    self_rel_pairs: set[tuple[str, str]] = set()
    for idx, r in enumerate(relationships, start=1):
        rid = str(r.get("id", f"R{idx}")).strip()
        ends = list(r.get("ends", []))
        e_counts: dict[str, int] = defaultdict(int)
        for end in ends:
            eid = str(end.get("entity", "")).strip()
            if eid in nodes_by_uid:
                e_counts[eid] += 1
        seen_e: dict[str, int] = defaultdict(int)
        for end in ends:
            eid = str(end.get("entity", "")).strip()
            if eid not in nodes_by_uid:
                continue
            dup_i = seen_e[eid]
            seen_e[eid] += 1
            is_self_pair = e_counts[eid] == 2
            if is_self_pair:
                self_rel_pairs.add((eid, rid))
            enode, rnode = nodes_by_uid[eid], nodes_by_uid[rid]
            is_cardinal = 0 if (abs(enode.x - rnode.x) < 20.0 or abs(enode.y - rnode.y) < 20.0) else 1
            dist_er = abs(enode.x - rnode.x) + abs(enode.y - rnode.y)
            raw_legs.append((
                is_cardinal, dist_er, len(raw_legs), eid, rid,
                str(end.get("card", "")).strip(), str(end.get("role", "")).strip(), dup_i, is_self_pair,
            ))

    # Assign closest cardinal legs first so diamonds reserve their direct vertex cleanly
    claimed_r_sides: dict[str, set[str]] = defaultdict(set)
    chosen_sides: dict[int, tuple[str, str]] = {}
    for is_cardinal, _dist_er, orig_i, eid, rid, _card, _role, dup_i, is_self_pair in sorted(raw_legs):
        enode, rnode = nodes_by_uid[eid], nodes_by_uid[rid]
        e_side = _pick_er_side(enode, rnode.x, rnode.y)
        r_side = _pick_er_side(rnode, enode.x, enode.y)
        if is_self_pair:
            # Both legs of a self-relationship share the adjacent facing side cleanly in parallel
            claimed_r_sides[rid].add(r_side)
            chosen_sides[orig_i] = (e_side, r_side)
            continue
        if dup_i > 0:
            e_side = "top" if e_side != "top" else "bottom"
            r_side = "top" if r_side != "top" else "bottom"
        elif r_side in claimed_r_sides[rid]:
            # Switch secondary relationship leg (diagonal OR long blocked cardinal) to a free perpendicular diamond vertex!
            dx = enode.x - rnode.x
            dy = enode.y - rnode.y
            if r_side in ("left", "right"):
                cand_alts = ("bottom", "top") if dy >= 0 else ("top", "bottom")
            else:
                cand_alts = ("right", "left") if dx >= 0 else ("left", "right")
            for alt in cand_alts:
                if alt not in claimed_r_sides[rid]:
                    r_side = alt
                    break
        claimed_r_sides[rid].add(r_side)
        chosen_sides[orig_i] = (e_side, r_side)

    cp_assign: dict[tuple[int, str], int] = {}
    self_rel_cp_cache: dict[tuple[str, str], tuple[tuple[int, int], tuple[int, int]]] = {}

    for _, _, orig_i, eid, rid, card, role, dup_i, is_self_pair in raw_legs:
        enode, rnode = nodes_by_uid[eid], nodes_by_uid[rid]
        e_side, r_side = chosen_sides[orig_i]
        leg_idx = len(er_legs)
        er_legs.append({
            "eid": eid, "rid": rid,
            "card": card, "role": role,
            "e_side": e_side, "r_side": r_side,
            "is_self": is_self_pair, "dup_i": dup_i,
        })
        if is_self_pair:
            if (eid, rid) not in self_rel_cp_cache:
                self_rel_cp_cache[(eid, rid)] = _build_self_rel_cpoints(enode, rnode, e_side)
            ecp_id, rcp_id = self_rel_cp_cache[(eid, rid)][dup_i]
            cp_assign[(leg_idx, eid)] = ecp_id
            cp_assign[(leg_idx, rid)] = rcp_id
        else:
            ek = rnode.y if e_side in ("left", "right") else rnode.x
            rk = enode.y if r_side in ("left", "right") else enode.x
            side_reqs[(eid, e_side)].append((leg_idx, ek))
            side_reqs[(rid, r_side)].append((leg_idx, rk))

    for (uid, side), reqs in side_reqs.items():
        reqs.sort(key=lambda t: (t[1], t[0]))
        node = nodes_by_uid[uid]
        assigned = _assign_side_cpoints(node, side, reqs)
        for leg_idx, cp_id in assigned.items():
            cp_assign[(leg_idx, uid)] = cp_id

    # Route shorter/straight legs first, longer detours afterward with parallel-line separation
    routed_er_pts: list[list[tuple[float, float]]] = [[] for _ in er_legs]
    existing_er_segs: list[tuple[tuple[float, float], tuple[float, float]]] = []
    route_order = sorted(
        range(len(er_legs)),
        key=lambda i: (
            abs(nodes_by_uid[er_legs[i]["eid"]].x - nodes_by_uid[er_legs[i]["rid"]].x)
            + abs(nodes_by_uid[er_legs[i]["eid"]].y - nodes_by_uid[er_legs[i]["rid"]].y),
            i,
        ),
    )
    for leg_idx in route_order:
        leg = er_legs[leg_idx]
        eid, rid = leg["eid"], leg["rid"]
        enode, rnode = nodes_by_uid[eid], nodes_by_uid[rid]
        ecp = cp_assign[(leg_idx, eid)]
        rcp = cp_assign[(leg_idx, rid)]
        p0 = enode.cpoint_world(ecp)
        p1 = rnode.cpoint_world(rcp)
        other_boxes = [
            (n.left - 4.0, n.top - 4.0, n.right + 4.0, n.bottom + 4.0)
            for n in fixed_nodes
            if n.uid not in (eid, rid)
        ]
        attr_boxes = [
            (a.left - 3.0, a.top - 3.0, a.right + 3.0, a.bottom + 3.0)
            for a in attr_nodes
        ]
        endpoint_boxes = (
            [
                (enode.left + 2.0, enode.top + 2.0, enode.right - 2.0, enode.bottom - 2.0),
                (rnode.left + 2.0, rnode.top + 2.0, rnode.right - 2.0, rnode.bottom - 2.0),
            ]
            if not leg["is_self"]
            else []
        )
        pts = _route_er_orthogonal(
            p0, p1, leg["e_side"], leg["r_side"], other_boxes + attr_boxes,
            existing_segs=existing_er_segs,
            endpoint_boxes=endpoint_boxes,
        )
        routed_er_pts[leg_idx] = pts
        for k in range(len(pts) - 1):
            existing_er_segs.append((pts[k], pts[k + 1]))

    # Relax any attribute ovals clear of sibling ovals, fixed boxes, E<->R segments,
    # AND guarantee zero spoke-to-other-ellipse intersections!
    if attr_nodes:
        rel_segs: list[tuple[tuple[float, float], tuple[float, float], str, str]] = []
        for leg, pts in zip(er_legs, routed_er_pts):
            for i in range(len(pts) - 1):
                rel_segs.append((pts[i], pts[i + 1], leg["eid"], leg["rid"]))
        _relax_attribute_overlaps(attr_nodes, fixed_nodes, parent_by_attr, edge_segments=rel_segs)
        _resolve_attribute_ray_overlaps(attr_nodes, fixed_nodes, parent_by_attr, edge_segments=rel_segs)

    # 5. Normalize coordinates into positive canvas with compact margins
    all_nodes = fixed_nodes + attr_nodes
    min_x = min((n.left for n in all_nodes), default=0.0)
    min_y = min((n.top for n in all_nodes), default=0.0)
    top_margin = 68.0 if title else 32.0
    left_margin = 32.0
    shift_x = left_margin - min_x
    shift_y = top_margin - min_y
    for n in all_nodes:
        n.x += shift_x
        n.y += shift_y
    routed_er_pts = [[(x + shift_x, y + shift_y) for x, y in pts] for pts in routed_er_pts]

    # 6. Build glued undirected connectors (pre-compute attribute spokes so cardinality labels avoid them)
    attr_edge_specs: list[tuple[str, str, int, int, tuple[float, float], tuple[float, float]]] = []
    attr_spoke_segs: list[tuple[tuple[float, float], tuple[float, float]]] = []
    for p_uid, a_uid in attr_links:
        pnode = nodes_by_uid[p_uid]
        anode = nodes_by_uid[a_uid]
        pcp = _closest_cpoint(pnode, anode.x, anode.y)
        acp = _closest_cpoint(anode, pnode.x, pnode.y)
        sp0 = pnode.cpoint_world(pcp)
        sp1 = anode.cpoint_world(acp)
        attr_edge_specs.append((p_uid, a_uid, pcp, acp, sp0, sp1))
        attr_spoke_segs.append((sp0, sp1))

    edges: list[EdgeConnector] = []
    all_node_boxes = [(n.left, n.top, n.right, n.bottom) for n in all_nodes]
    attr_only_boxes = [(a.left, a.top, a.right, a.bottom) for a in attr_nodes]
    placed_cards: list[tuple[float, float, float, float]] = []

    for leg_idx, leg in enumerate(er_legs):
        eid, rid = leg["eid"], leg["rid"]
        enode, rnode = nodes_by_uid[eid], nodes_by_uid[rid]
        ecp = cp_assign[(leg_idx, eid)]
        rcp = cp_assign[(leg_idx, rid)]
        pts = routed_er_pts[leg_idx]
        card = leg["card"]
        other_er_segs = [
            (p[k], p[k + 1])
            for oi, p in enumerate(routed_er_pts)
            if oi != leg_idx
            for k in range(len(p) - 1)
        ]
        card_pos = (
            _place_cardinality_label(
                pts,
                card,
                all_node_boxes,
                placed_cards,
                leg_idx,
                other_edge_segs=other_er_segs,
                attr_boxes=attr_only_boxes,
                attr_spokes=attr_spoke_segs,
            )
            if card
            else None
        )
        edges.append(
            EdgeConnector(
                edraw_id=next_id,
                from_uid=eid,
                to_uid=rid,
                from_shape_id=enode.edraw_id,
                to_shape_id=rnode.edraw_id,
                from_cp_id=ecp,
                to_cp_id=rcp,
                points=pts,
                style="orthogonal",
                label=leg["role"],
                begin_label=card,
                begin_label_pos=card_pos,
                end_arrow=False,
                begin_arrow=False,
                stroke="#000000",
                stroke_width=1.15,
                font_size=10.5,
            )
        )
        next_id += 1

    # 5b. Parent <-> Attribute straight radial spokes
    for p_uid, a_uid, pcp, acp, sp0, sp1 in attr_edge_specs:
        pnode = nodes_by_uid[p_uid]
        anode = nodes_by_uid[a_uid]
        edges.append(
            EdgeConnector(
                edraw_id=next_id,
                from_uid=p_uid,
                to_uid=a_uid,
                from_shape_id=pnode.edraw_id,
                to_shape_id=anode.edraw_id,
                from_cp_id=pcp,
                to_cp_id=acp,
                points=[sp0, sp1],
                style="straight",
                end_arrow=False,
                begin_arrow=False,
                stroke="#000000",
                stroke_width=1.0,
            )
        )
        next_id += 1

    # 6. Page dimensions, optional below-diagram attribute text box (local ER), & centered title
    max_x = max(
        [n.right for n in all_nodes] + [p[0] for e in edges for p in e.points] + [b[2] for b in placed_cards],
        default=680.0,
    )
    max_y = max(
        [n.bottom for n in all_nodes] + [p[1] for e in edges for p in e.points] + [b[3] for b in placed_cards],
        default=360.0,
    )

    role_val = str(spec.get("role", "")).strip().lower()
    is_global = (role_val == "global") or ("全局" in title) or ("global" in page_name.lower())
    raw_show_attr_box = spec.get("show_attr_box")
    show_attr_box = bool(raw_show_attr_box) if raw_show_attr_box is not None else (not show_attrs and not is_global)
    attr_box_lines = _build_er_attr_box_lines(entities, relationships) if show_attr_box else []

    page_w = max(680.0, max_x + 32.0)
    if attr_box_lines:
        attr_font_pt = 10.0
        attr_font_px = attr_font_pt * 1.333
        plain_lines = [ln.replace("<b>", "").replace("</b>", "").replace("<u>", "").replace("</u>", "") for ln in attr_box_lines]
        need_box_w = max(estimate_text_width(pl, attr_font_pt) for pl in plain_lines) + 34.0
        box_w = max(min(max_x - 32.0, 740.0), min(760.0, need_box_w))
        page_w = max(page_w, box_w + 64.0)
        # Center the skeleton horizontally on the final page width for balanced visual framing
        diag_span_w = max_x - 32.0
        extra_x = (page_w - 64.0 - diag_span_w) * 0.5
        if extra_x > 2.0:
            for n in all_nodes:
                n.x += extra_x
            for e in edges:
                e.points = [(px + extra_x, py) for px, py in e.points]
                if e.begin_label_pos is not None:
                    e.begin_label_pos = (e.begin_label_pos[0] + extra_x, e.begin_label_pos[1])
                if e.end_label_pos is not None:
                    e.end_label_pos = (e.end_label_pos[0] + extra_x, e.end_label_pos[1])
                if e.label_pos is not None:
                    e.label_pos = (e.label_pos[0] + extra_x, e.label_pos[1])
        box_h = len(attr_box_lines) * (attr_font_px * 1.52) + 22.0
        box_top = max_y + 24.0
        all_nodes.append(
            NodeShape(
                uid="__attr_box__",
                edraw_id=next_id,
                kind="er_attr_box",
                x=page_w * 0.5,
                y=box_top + box_h * 0.5,
                width=box_w,
                height=box_h,
                label="\n".join(attr_box_lines),
                fill="#FFFFFF",
                stroke="#000000",
                stroke_width=0.95,
                bold=False,
                font_size=attr_font_pt,
            )
        )
        next_id += 1
        max_y = box_top + box_h

    page_h = max(340.0, max_y + 32.0)

    if title:
        all_nodes.append(
            NodeShape(
                uid="__title__", edraw_id=next_id, kind="label",
                x=page_w * 0.5, y=30.0,
                width=max(420.0, estimate_text_width(title, 15.0) + 40.0),
                height=34.0, label=title, bold=True, font_size=15.0,
            )
        )
        next_id += 1

    return DiagramPage(
        name=page_name,
        title=title,
        width=page_w,
        height=page_h,
        nodes=all_nodes,
        edges=edges,
        warnings=warnings,
        errors=errors,
    )
