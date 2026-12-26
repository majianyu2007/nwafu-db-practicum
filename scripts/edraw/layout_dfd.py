"""DFD (3-layer top-down Data Flow Diagram) validator, auto-layout, and orthogonal router.

Follows official NWAFU DB practicum conventions:
- External Entity (E1, E2...): Rectangle
- Process (P0, P1, P1.1...): Gane-Sarson rounded box with top ID band (or circle)
- Data Store (S1, S2...): Open-right rectangle with left ID compartment
- Data Flow (F1, F2...): Directed orthogonal connector with white-haloed label
- Parent Process Boundary (Level 1 / Level 2): Dashed enclosing rectangle
- Built-in 4-Redline DFD checker (at least one endpoint P, conservation, valid refs).
"""

from __future__ import annotations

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

# Palette: crisp, academic, print-safe (high contrast in B&W and color)
_FILL_EXTERNAL = "#F8FAFC"
_FILL_PROCESS = "#EFF6FF"
_FILL_STORE = "#FFFBEB"
_STROKE_DARK = "#1E293B"
_STROKE_BOUNDARY = "#475569"


def _size_external(code: str, name: str) -> tuple[float, float]:
    w = max(112.0, estimate_text_width(name, 10.5) + 34.0, estimate_text_width(code, 10.0) + 34.0)
    return (min(210.0, w), 58.0)


def _size_process(code: str, name: str, circle: bool) -> tuple[float, float]:
    tw = estimate_text_width(name, 10.5)
    if circle:
        d = max(92.0, min(140.0, tw + 34.0))
        return (d, d)
    w = max(124.0, min(220.0, tw + 36.0))
    lines = max(1, len(name.splitlines()))
    h = 70.0 + (lines - 1) * 16.0
    return (w, h)


def _size_store(code: str, name: str) -> tuple[float, float]:
    id_w = 34.0 if code else 0.0
    w = max(136.0, min(230.0, id_w + estimate_text_width(name, 10.5) + 28.0))
    return (w, 46.0)


def _topological_ranks(proc_ids: list[str], flows: list[dict[str, Any]]) -> dict[str, int]:
    proc_set = set(proc_ids)
    adj: dict[str, list[str]] = defaultdict(list)
    indeg: dict[str, int] = {p: 0 for p in proc_ids}
    for f in flows:
        u, v = f.get("from", ""), f.get("to", "")
        if u in proc_set and v in proc_set and u != v:
            adj[u].append(v)
            indeg[v] += 1

    ranks: dict[str, int] = {p: 0 for p in proc_ids}
    q = deque([p for p in proc_ids if indeg[p] == 0])
    visited: set[str] = set()
    while q:
        u = q.popleft()
        visited.add(u)
        for v in adj[u]:
            ranks[v] = max(ranks[v], ranks[u] + 1)
            indeg[v] -= 1
            if indeg[v] == 0:
                q.append(v)
    # Any nodes in cycles stay at their computed rank
    return ranks


def _rect_intersects(a: tuple[float, float, float, float], b: tuple[float, float, float, float], pad: float = 4.0) -> bool:
    return not (
        a[2] + pad <= b[0]
        or b[2] + pad <= a[0]
        or a[3] + pad <= b[1]
        or b[3] + pad <= a[1]
    )


def _segment_hits_box(
    p0: tuple[float, float],
    p1: tuple[float, float],
    box: tuple[float, float, float, float],
) -> bool:
    x0, y0 = p0
    x1, y1 = p1
    l, t, r, b = box
    if abs(x0 - x1) < 1e-3:  # Vertical segment
        ymin, ymax = min(y0, y1), max(y0, y1)
        return (l < x0 < r) and (ymax > t and ymin < b)
    if abs(y0 - y1) < 1e-3:  # Horizontal segment
        xmin, xmax = min(x0, x1), max(x0, x1)
        return (t < y0 < b) and (xmax > l and xmin < r)
    return False


def _add_side_cpoints(node: NodeShape, side: str, count: int) -> list[int]:
    """Append `count` evenly spaced connection points along node's left/right edge."""
    if count <= 0:
        return []
    next_cp_id = max((cp.id for cp in node.cpoints), default=0) + 1
    top_pad = 0.0
    if node.kind == "dfd_process" and node.code:
        top_pad = max(20.0, node.height * node.header_ratio) + 6.0
    avail_h = max(12.0, node.height - top_pad - 12.0)
    y_start = top_pad + 6.0
    lx = node.width if side == "right" else 0.0
    fx = "Width*1" if side == "right" else "0"
    ids: list[int] = []
    for k in range(count):
        ratio_y = y_start + (avail_h * (k + 0.5) / count if count > 1 else avail_h * 0.5)
        fy = f"Height*{ratio_y / max(1.0, node.height):.4f}"
        node.cpoints.append(CPoint(next_cp_id, lx, ratio_y, fx, fy, f"{side}_slot_{k}"))
        ids.append(next_cp_id)
        next_cp_id += 1
    return ids


def _segment_crosses_any(
    pts: list[tuple[float, float]],
    boxes: list[tuple[float, float, float, float]],
) -> bool:
    return any(
        _segment_hits_box(pts[i], pts[i + 1], ob)
        for i in range(len(pts) - 1)
        for ob in boxes
    )


def _find_clear_corridor_y(
    x_lo: float,
    x_hi: float,
    prefer_y: float,
    boxes: list[tuple[float, float, float, float]],
    used_corridors: list[float],
    *,
    boundary_box: tuple[float, float, float, float] | None = None,
) -> float | None:
    """Find an open horizontal Y corridor strictly between blocking boxes inside [x_lo, x_hi]."""
    blockers = sorted(
        [ob for ob in boxes if ob[2] > x_lo + 2.0 and ob[0] < x_hi - 2.0],
        key=lambda ob: ob[1],
    )
    if not blockers:
        return None
    # Merge vertically overlapping blocker intervals
    merged: list[tuple[float, float]] = []
    for _, t, _, b in blockers:
        if merged and t <= merged[-1][1] + 2.0:
            merged[-1] = (merged[-1][0], max(merged[-1][1], b))
        else:
            merged.append((t, b))
    gaps: list[float] = []
    for i in range(len(merged) - 1):
        g_top, g_bot = merged[i][1], merged[i + 1][0]
        if g_bot - g_top >= 22.0:
            mid = (g_top + g_bot) * 0.5
            # Avoid running directly along the boundary top/bottom dashed line
            if boundary_box is not None:
                if abs(mid - boundary_box[1]) < 14.0 or abs(mid - boundary_box[3]) < 14.0:
                    continue
            gaps.append(mid)
    if not gaps:
        return None
    # Prefer gap closest to prefer_y that isn't already crowded
    scored = []
    for gy in gaps:
        crowd = sum(1 for uy in used_corridors if abs(uy - gy) < 16.0)
        scored.append((crowd * 400.0 + abs(gy - prefer_y), gy))
    scored.sort()
    chosen = scored[0][1]
    # Nudge slightly if another corridor already sits near chosen
    offset = sum(1 for uy in used_corridors if abs(uy - chosen) < 12.0)
    if offset:
        chosen += (10.0 if offset % 2 == 1 else -10.0) * ((offset + 1) // 2)
    return chosen


def _choose_ports_and_route(
    src: NodeShape,
    dst: NodeShape,
    pair_idx: int,
    pair_total: int,
    obstacles: list[NodeShape],
    lane_offset: float,
    *,
    force_horizontal: bool = False,
    forced_from_cp: int | None = None,
    forced_to_cp: int | None = None,
    boundary_box: tuple[float, float, float, float] | None = None,
    used_corridors: list[float] | None = None,
) -> tuple[int, int, list[tuple[float, float]]]:
    """Select glued CPoint IDs and compute clean orthogonal polyline."""
    dx = dst.x - src.x
    dy = dst.y - src.y

    src_has_12 = len(src.cpoints) >= 12
    dst_has_12 = len(dst.cpoints) >= 12

    def _pick_side_port(node: NodeShape, side: str, slot: int, has12: bool) -> int:
        if side == "right":
            if has12 and slot < 0:
                return 7
            if has12 and slot > 0:
                return 8
            return 2
        if side == "left":
            if has12 and slot < 0:
                return 11
            if has12 and slot > 0:
                return 12
            return 4
        if side == "top":
            if has12 and slot < 0:
                return 5
            if has12 and slot > 0:
                return 6
            return 1
        if has12 and slot < 0:
            return 9
        if has12 and slot > 0:
            return 10
        return 3

    slot = 0
    if pair_total == 2:
        slot = -1 if pair_idx == 0 else 1
    elif pair_total >= 3:
        slot = (-1, 0, 1)[pair_idx % 3]

    if force_horizontal or abs(dx) >= abs(dy) * 0.72:
        if dx >= 0:
            src_side, dst_side = "right", "left"
        else:
            src_side, dst_side = "left", "right"
    else:
        if dy >= 0:
            src_side, dst_side = "bottom", "top"
        else:
            src_side, dst_side = "top", "bottom"

    from_cp = forced_from_cp if forced_from_cp is not None else _pick_side_port(src, src_side, slot, src_has_12)
    to_cp = forced_to_cp if forced_to_cp is not None else _pick_side_port(dst, dst_side, slot, dst_has_12)
    bx, by = src.cpoint_world(from_cp)
    ex, ey = dst.cpoint_world(to_cp)

    other_boxes = [
        (n.left - 8.0, n.top - 8.0, n.right + 8.0, n.bottom + 8.0)
        for n in obstacles
        if n.uid not in (src.uid, dst.uid) and n.kind not in ("dfd_boundary", "label")
    ]

    if src_side in ("left", "right"):
        if abs(by - ey) < 2.0 and not _segment_crosses_any([(bx, by), (ex, ey)], other_boxes):
            pts = [(bx, by), (ex, ey)]
        else:
            gap_l = min(src.right, dst.right) + 18.0
            gap_r = max(src.left, dst.left) - 18.0
            if gap_r > gap_l + 8.0:
                mid_x = max(gap_l, min(gap_r, (bx + ex) * 0.5 + lane_offset))
            else:
                mid_x = (bx + ex) * 0.5 + lane_offset
            cand = [(bx, by), (mid_x, by), (mid_x, ey), (ex, ey)]
            if not _segment_crosses_any(cand, other_boxes):
                pts = cand
            else:
                stub = 28.0 if src_side == "right" else -28.0
                estub = -28.0 if dst_side == "left" else 28.0
                x_lo, x_hi = min(bx, ex), max(bx, ex)
                between_boxes = [
                    ob for ob in other_boxes
                    if ob[2] > x_lo + 4.0 and ob[0] < x_hi - 4.0
                ]
                corridor_y = _find_clear_corridor_y(
                    x_lo + 16.0, x_hi - 16.0, (by + ey) * 0.5,
                    other_boxes, used_corridors if used_corridors is not None else [],
                    boundary_box=boundary_box,
                )
                if corridor_y is not None:
                    detour = [(bx, by), (bx + stub, by), (bx + stub, corridor_y), (ex + estub, corridor_y), (ex + estub, ey), (ex, ey)]
                    if not _segment_crosses_any(detour, other_boxes):
                        if used_corridors is not None:
                            used_corridors.append(corridor_y)
                        return (from_cp, to_cp, detour)
                if between_boxes:
                    avg_y = (by + ey) * 0.5
                    # Keep detours strictly clear of the dashed boundary (never riding along it!)
                    top_ref = min(ob[1] for ob in between_boxes)
                    bot_ref = max(ob[3] for ob in between_boxes)
                    if boundary_box is not None and (src.kind == "dfd_external" or dst.kind == "dfd_external"):
                        top_clear = min(top_ref, boundary_box[1]) - 30.0 - abs(lane_offset) * 0.35
                        bot_clear = max(bot_ref, boundary_box[3]) + 30.0 + abs(lane_offset) * 0.35
                    else:
                        top_clear = top_ref - 22.0 - abs(lane_offset) * 0.45
                        bot_clear = bot_ref + 22.0 + abs(lane_offset) * 0.45
                    mid_y = top_clear if abs(top_clear - avg_y) < abs(bot_clear - avg_y) else bot_clear
                    if used_corridors is not None:
                        while any(abs(mid_y - uy) < 16.0 for uy in used_corridors):
                            mid_y += -20.0 if mid_y <= avg_y else 20.0
                        used_corridors.append(mid_y)
                    pts = [(bx, by), (bx + stub, by), (bx + stub, mid_y), (ex + estub, mid_y), (ex + estub, ey), (ex, ey)]
                else:
                    pts = cand
    else:
        if abs(bx - ex) < 1.5 and not _segment_crosses_any([(bx, by), (ex, ey)], other_boxes):
            pts = [(bx, by), (ex, ey)]
        else:
            mid_y = (by + ey) * 0.5 + lane_offset
            cand = [(bx, by), (bx, mid_y), (ex, mid_y), (ex, ey)]
            if not _segment_crosses_any(cand, other_boxes):
                pts = cand
            else:
                stub = 22.0 if src_side == "bottom" else -22.0
                estub = -22.0 if dst_side == "top" else 22.0
                blockers = [
                    ob for ob in other_boxes
                    if _segment_crosses_any(cand, [ob])
                ]
                min_l = min(ob[0] for ob in blockers) - 28.0 - abs(lane_offset) * 0.5
                max_r = max(ob[2] for ob in blockers) + 28.0 + abs(lane_offset) * 0.5
                mid_x = min_l if abs(min_l - (bx + ex) * 0.5) <= abs(max_r - (bx + ex) * 0.5) else max_r
                pts = [(bx, by), (bx, by + stub), (mid_x, by + stub), (mid_x, ey + estub), (ex, ey + estub), (ex, ey)]

    return (from_cp, to_cp, pts)


def _place_flow_label(
    pts: list[tuple[float, float]],
    label: str,
    node_boxes: list[tuple[float, float, float, float]],
    placed_labels: list[tuple[float, float, float, float]],
    pair_idx: int,
    *,
    boundary_strips: list[tuple[float, float, float, float]] | None = None,
) -> tuple[float, float]:
    """Find a collision-free label position with guaranteed spacing from nodes, borders, and sibling labels."""
    lw = max(44.0, estimate_text_width(label, 9.0) + 8.0)
    lh = 18.0
    b_strips = boundary_strips or []

    segs: list[tuple[float, tuple[float, float], tuple[float, float]]] = []
    for i in range(len(pts) - 1):
        a, b = pts[i], pts[i + 1]
        length = abs(b[0] - a[0]) + abs(b[1] - a[1])
        is_horiz = abs(b[1] - a[1]) < 1.5
        score = length * (1.35 if is_horiz else 1.0)
        segs.append((score, a, b))
    segs.sort(key=lambda s: -s[0])

    sign_order = (-1.0, 1.0) if pair_idx % 2 == 0 else (1.0, -1.0)
    candidates: list[tuple[float, float]] = []
    for _, a, b in segs:
        length = abs(b[0] - a[0]) + abs(b[1] - a[1])
        if length < 14.0:
            continue
        is_horiz = abs(b[1] - a[1]) < 1.5
        t_vals = (0.5, 0.34, 0.66, 0.22, 0.78, 0.14, 0.86) if length >= 110.0 else (0.5, 0.35, 0.65)
        for t in t_vals:
            mx = a[0] + (b[0] - a[0]) * t
            my = a[1] + (b[1] - a[1]) * t
            if is_horiz:
                for dy in (10.5, 22.0, 34.0):
                    for sgn in sign_order:
                        candidates.append((mx, my + sgn * dy))
                candidates.append((mx, my))
            else:
                for sgn in sign_order:
                    candidates.append((mx + sgn * (lw * 0.5 + 8.0), my))
                for dy in (-18.0, 18.0):
                    for sgn in sign_order:
                        candidates.append((mx + sgn * (lw * 0.5 + 8.0), my + dy))

    for cx, cy in candidates:
        box = (cx - lw * 0.5, cy - lh * 0.5, cx + lw * 0.5, cy + lh * 0.5)
        if any(_rect_intersects(box, nb, pad=8.0) for nb in node_boxes):
            continue
        if any(_rect_intersects(box, bs, pad=4.0) for bs in b_strips):
            continue
        if any(_rect_intersects(box, lb, pad=4.0) for lb in placed_labels):
            continue
        placed_labels.append(box)
        return (cx, cy)

    # Secondary search: nudge candidate vertically in 18px steps around the longest segment midpoint
    if segs:
        _, a, b = segs[0]
        mx0, my0 = (a[0] + b[0]) * 0.5, (a[1] + b[1]) * 0.5
        for step in range(1, 10):
            for sgn in (-1.0, 1.0):
                for dx_off in (0.0, -lw * 0.6, lw * 0.6):
                    cx, cy = mx0 + dx_off, my0 + sgn * (12.0 + step * 18.0)
                    box = (cx - lw * 0.5, cy - lh * 0.5, cx + lw * 0.5, cy + lh * 0.5)
                    if any(_rect_intersects(box, nb, pad=4.0) for nb in node_boxes):
                        continue
                    if any(_rect_intersects(box, lb, pad=4.0) for lb in placed_labels):
                        continue
                    placed_labels.append(box)
                    return (cx, cy)

    best = candidates[0] if candidates else (pts[0][0], pts[0][1] - 11.0)
    best_cost = 1e9
    for cx, cy in candidates:
        box = (cx - lw * 0.5, cy - lh * 0.5, cx + lw * 0.5, cy + lh * 0.5)
        cost = (
            sum(8 for nb in node_boxes if _rect_intersects(box, nb, pad=2.0))
            + sum(3 for bs in b_strips if _rect_intersects(box, bs, pad=2.0))
            + sum(6 for lb in placed_labels if _rect_intersects(box, lb, pad=2.0))
        )
        if cost < best_cost:
            best_cost = cost
            best = (cx, cy)
    placed_labels.append((best[0] - lw * 0.5, best[1] - lh * 0.5, best[0] + lw * 0.5, best[1] + lh * 0.5))
    return best


def build_dfd_page(spec: dict[str, Any], *, id_start: int = 1000) -> DiagramPage:
    """Validate and lay out a DFD page specification into a DiagramPage."""
    title = str(spec.get("title", "")).strip()
    page_name = str(spec.get("page_name", "DFD")).strip() or "DFD"
    proc_circle = str(spec.get("process_style", "rounded")).lower() == "circle"

    externals = list(spec.get("externals", []))
    processes = list(spec.get("processes", []))
    stores = list(spec.get("stores", []))
    flows = list(spec.get("flows", []))
    boundary_spec = spec.get("boundary")

    warnings: list[str] = []
    errors: list[str] = []

    # 1. Validate IDs and DFD 4 Redlines
    kind_by_id: dict[str, str] = {}
    for group_kind, items in (("external", externals), ("process", processes), ("store", stores)):
        for it in items:
            uid = str(it.get("id", "")).strip()
            if not uid:
                errors.append(f"DFD {group_kind} item missing 'id': {it}")
                continue
            if uid in kind_by_id:
                errors.append(f"Duplicate DFD node id '{uid}'")
            kind_by_id[uid] = group_kind

    in_deg: dict[str, int] = defaultdict(int)
    out_deg: dict[str, int] = defaultdict(int)
    for idx, f in enumerate(flows, start=1):
        fid = str(f.get("id", f"F{idx}")).strip()
        u = str(f.get("from", "")).strip()
        v = str(f.get("to", "")).strip()
        if u not in kind_by_id:
            errors.append(f"Flow '{fid}' references unknown source '{u}'")
            continue
        if v not in kind_by_id:
            errors.append(f"Flow '{fid}' references unknown target '{v}'")
            continue
        uk, vk = kind_by_id[u], kind_by_id[v]
        # Redline 1: At least one endpoint must be a Process (P)
        if uk != "process" and vk != "process":
            errors.append(
                f"[DFD红线1违反] 数据流 '{fid}' ({u}->{v}) 两端均非处理框 P "
                f"({uk}->{vk})，严禁 E->S / S->E / E->E / S->S"
            )
        in_deg[v] += 1
        out_deg[u] += 1

    # Redline 3: Data conservation (black hole / miracle)
    for p in processes:
        pid = str(p.get("id", "")).strip()
        if pid in kind_by_id:
            if in_deg[pid] == 0 and out_deg[pid] > 0:
                warnings.append(f"[DFD红线3提示] 处理 '{pid}' 仅有输出无输入（疑似无源之水）")
            elif out_deg[pid] == 0 and in_deg[pid] > 0:
                warnings.append(f"[DFD红线3提示] 处理 '{pid}' 仅有输入无输出（疑似黑洞）")
            elif in_deg[pid] == 0 and out_deg[pid] == 0:
                warnings.append(f"[DFD提示] 处理 '{pid}' 没有任何数据流连接")

    # 2. Compute node dimensions
    next_id = id_start
    nodes_by_uid: dict[str, NodeShape] = {}
    inside_boundary_uids: set[str] = set()

    for it in externals:
        uid = str(it["id"]).strip()
        name = str(it.get("name", uid)).strip()
        w, h = _size_external(uid, name)
        node = NodeShape(
            uid=uid, edraw_id=next_id, kind="dfd_external",
            x=0.0, y=0.0, width=w, height=h, label=name, code=uid,
            fill=_FILL_EXTERNAL, stroke=_STROKE_DARK, stroke_width=1.5, bold=True,
            cpoints=build_standard_cpoints(w, h, "dfd_external"),
        )
        next_id += 1
        nodes_by_uid[uid] = node

    for it in processes:
        uid = str(it["id"]).strip()
        name = str(it.get("name", uid)).strip()
        kind = "dfd_process_circle" if proc_circle else "dfd_process"
        w, h = _size_process(uid, name, proc_circle)
        node = NodeShape(
            uid=uid, edraw_id=next_id, kind=kind,
            x=0.0, y=0.0, width=w, height=h, label=name, code=uid,
            fill=_FILL_PROCESS, stroke=_STROKE_DARK, stroke_width=1.5, bold=False,
            cpoints=build_standard_cpoints(w, h, kind),
        )
        next_id += 1
        nodes_by_uid[uid] = node
        inside_boundary_uids.add(uid)

    for it in stores:
        uid = str(it["id"]).strip()
        name = str(it.get("name", uid)).strip()
        w, h = _size_store(uid, name)
        node = NodeShape(
            uid=uid, edraw_id=next_id, kind="dfd_store",
            x=0.0, y=0.0, width=w, height=h, label=name, code=uid,
            fill=_FILL_STORE, stroke=_STROKE_DARK, stroke_width=1.5, bold=False,
            header_ratio=0.26,
            cpoints=build_standard_cpoints(w, h, "dfd_store"),
        )
        next_id += 1
        nodes_by_uid[uid] = node
        if it.get("inside_boundary", True):
            inside_boundary_uids.add(uid)

    # 3. Auto-layout positions (respecting explicit x, y if provided)
    proc_ids = [str(p["id"]).strip() for p in processes]
    ext_ids = [str(e["id"]).strip() for e in externals]
    store_ids = [str(s["id"]).strip() for s in stores]

    # Count flows touching each external & P<->S flows for adaptive spacing
    is_context_l0 = (len(proc_ids) == 1 and len(store_ids) == 0 and not boundary_spec)
    ext_flow_count: dict[str, int] = defaultdict(int)
    ps_flow_count = 0
    for f in flows:
        u, v = str(f.get("from", "")).strip(), str(f.get("to", "")).strip()
        if kind_by_id.get(u) == "external":
            ext_flow_count[u] += 1
        if kind_by_id.get(v) == "external":
            ext_flow_count[v] += 1
        if {kind_by_id.get(u), kind_by_id.get(v)} == {"process", "store"}:
            ps_flow_count += 1

    # Split externals into left vs right sides
    left_exts: list[str] = []
    right_exts: list[str] = []
    for idx, it in enumerate(externals):
        uid = str(it["id"]).strip()
        side = str(it.get("side", "")).lower()
        if side == "left":
            left_exts.append(uid)
        elif side == "right":
            right_exts.append(uid)
        else:
            if len(externals) == 1:
                left_exts.append(uid)
            elif idx < (len(externals) + 1) // 2:
                left_exts.append(uid)
            else:
                right_exts.append(uid)

    # Special clean layout for single-process L0 (context diagram):
    # stretch P0 & high-fanout externals vertically so every flow gets its own straight horizontal lane!
    if is_context_l0:
        p0_uid = proc_ids[0]
        p0_node = nodes_by_uid[p0_uid]
        slot_step = 30.0
        ext_pad_between = 40.0
        n_left_flows = sum(ext_flow_count[eid] for eid in left_exts)
        n_right_flows = sum(ext_flow_count[eid] for eid in right_exts)

        for eid in left_exts + right_exts:
            cnt = ext_flow_count[eid]
            if cnt >= 2:
                en = nodes_by_uid[eid]
                en.height = max(en.height, cnt * slot_step + 16.0)
                en.cpoints = build_standard_cpoints(en.width, en.height, en.kind)

        # Stack left and right externals tightly around vertical center
        left_total_h = sum(nodes_by_uid[e].height for e in left_exts) + max(0, len(left_exts) - 1) * ext_pad_between
        right_total_h = sum(nodes_by_uid[e].height for e in right_exts) + max(0, len(right_exts) - 1) * ext_pad_between
        needed_p0_h = max(
            p0_node.height,
            max(n_left_flows, n_right_flows) * slot_step + 46.0,
            max(left_total_h, right_total_h) * 0.85,
        )
        p0_node.height = needed_p0_h
        if p0_node.code:
            p0_node.header_ratio = min(0.30, 24.0 / max(1.0, p0_node.height))
        p0_node.cpoints = build_standard_cpoints(p0_node.width, p0_node.height, p0_node.kind)

        center_y = max(260.0, max(left_total_h, right_total_h, p0_node.height) * 0.5 + 40.0)
        boundary_flow_total = len(flows)
        ext_gap_x = 320.0 if boundary_flow_total > 12 else 255.0
        p0_node.x = (ext_gap_x + 240.0) if left_exts else 240.0
        p0_node.y = center_y

        if left_exts:
            lx = p0_node.left - ext_gap_x
            cur_y = center_y - left_total_h * 0.5
            for eid in left_exts:
                en = nodes_by_uid[eid]
                en.x = lx
                en.y = cur_y + en.height * 0.5
                cur_y += en.height + ext_pad_between

        if right_exts:
            rx = p0_node.right + ext_gap_x
            cur_y = center_y - right_total_h * 0.5
            for eid in right_exts:
                en = nodes_by_uid[eid]
                en.x = rx
                en.y = cur_y + en.height * 0.5
                cur_y += en.height + ext_pad_between
    else:
        # Place processes by topological rank
        ranks = _topological_ranks(proc_ids, flows)
        max_rank = max(ranks.values(), default=0)
        by_rank: dict[int, list[str]] = defaultdict(list)
        for pid in proc_ids:
            by_rank[ranks[pid]].append(pid)

        proc_col_gap = 250.0
        # Spread process rows closer to store column height when there are many stores
        proc_row_gap = 135.0
        if max_rank == 0 and len(proc_ids) >= 3 and len(store_ids) > len(proc_ids) + 1:
            store_span = (len(store_ids) - 1) * 100.0
            proc_row_gap = max(135.0, min(200.0, store_span / max(1, len(proc_ids) - 1)))
        proc_start_x = 380.0 if left_exts else 160.0

        max_in_col = max((len(v) for v in by_rank.values()), default=1)
        center_y = max(260.0, 120.0 + (max_in_col - 1) * proc_row_gap * 0.5)

        for r in range(max_rank + 1):
            col_procs = by_rank[r]
            n_col = len(col_procs)
            col_x = proc_start_x + r * proc_col_gap
            start_y = center_y - (n_col - 1) * proc_row_gap * 0.5
            for idx, pid in enumerate(col_procs):
                nodes_by_uid[pid].x = col_x
                nodes_by_uid[pid].y = start_y + idx * proc_row_gap

        # Place stores in a clean column to the right of processes, ordered by barycenter Y
        proc_right_x = max((nodes_by_uid[p].right for p in proc_ids), default=proc_start_x + 80.0)
        if store_ids:
            store_bary: list[tuple[float, int, str]] = []
            for idx, sid in enumerate(store_ids):
                ys = []
                for f in flows:
                    u, v = str(f.get("from", "")).strip(), str(f.get("to", "")).strip()
                    if u == sid and v in nodes_by_uid and kind_by_id.get(v) == "process":
                        ys.append(nodes_by_uid[v].y)
                    elif v == sid and u in nodes_by_uid and kind_by_id.get(u) == "process":
                        ys.append(nodes_by_uid[u].y)
                avg_y = sum(ys) / len(ys) if ys else (center_y + idx * 90.0)
                store_bary.append((avg_y, idx, sid))
            store_bary.sort()

            ps_gap = max(290.0, min(420.0, 220.0 + ps_flow_count * 7.5))
            store_x = proc_right_x + ps_gap
            store_gap = 104.0
            n_st = len(store_bary)
            st_start_y = center_y - (n_st - 1) * store_gap * 0.5
            for idx, (_, _, sid) in enumerate(store_bary):
                nodes_by_uid[sid].x = store_x
                nodes_by_uid[sid].y = st_start_y + idx * store_gap

        # Place left and right externals aligned with connected processes (outside boundary!)
        def _sort_by_neighbor_y(uids: list[str]) -> list[str]:
            scored = []
            for idx, uid in enumerate(uids):
                ys = []
                for f in flows:
                    u, v = str(f.get("from", "")).strip(), str(f.get("to", "")).strip()
                    if u == uid and v in nodes_by_uid and kind_by_id.get(v) == "process":
                        ys.append(nodes_by_uid[v].y)
                    elif v == uid and u in nodes_by_uid and kind_by_id.get(u) == "process":
                        ys.append(nodes_by_uid[u].y)
                scored.append((sum(ys) / len(ys) if ys else center_y + idx * 100.0, idx, uid))
            scored.sort()
            return [u for _, _, u in scored]

        left_exts = _sort_by_neighbor_y(left_exts)
        right_exts = _sort_by_neighbor_y(right_exts)

        boundary_flow_total = sum(ext_flow_count.values())
        ext_gap = 165.0 if boundary_flow_total > 12 else 148.0
        ext_h_margin = 290.0 if boundary_flow_total > 12 else 235.0
        if left_exts:
            min_inner_left = min(
                (nodes_by_uid[u].left for u in inside_boundary_uids if u in nodes_by_uid),
                default=proc_start_x - 60.0,
            )
            lx = min_inner_left - ext_h_margin
            ly0 = center_y - (len(left_exts) - 1) * ext_gap * 0.5
            for idx, uid in enumerate(left_exts):
                nodes_by_uid[uid].x = lx
                nodes_by_uid[uid].y = ly0 + idx * ext_gap

        if right_exts:
            max_inner_right = max(
                (nodes_by_uid[u].right for u in (proc_ids + store_ids) if u in nodes_by_uid),
                default=proc_right_x,
            )
            rx = max_inner_right + ext_h_margin
            ry0 = center_y - (len(right_exts) - 1) * ext_gap * 0.5
            for idx, uid in enumerate(right_exts):
                nodes_by_uid[uid].x = rx
                nodes_by_uid[uid].y = ry0 + idx * ext_gap

    # Apply explicit x/y overrides from JSON if present
    for items in (externals, processes, stores):
        for it in items:
            uid = str(it.get("id", "")).strip()
            if uid in nodes_by_uid:
                if "x" in it and it["x"] is not None:
                    nodes_by_uid[uid].x = float(it["x"])
                if "y" in it and it["y"] is not None:
                    nodes_by_uid[uid].y = float(it["y"])

    # 4. Build dashed parent-process boundary strictly containing all internal P and S nodes
    boundary_node: NodeShape | None = None
    if boundary_spec and inside_boundary_uids:
        b_nodes = [nodes_by_uid[u] for u in inside_boundary_uids if u in nodes_by_uid]
        if b_nodes:
            bl = min(n.left for n in b_nodes) - 54.0
            bt = min(n.top for n in b_nodes) - 58.0
            br = max(n.right for n in b_nodes) + 78.0
            bb = max(n.bottom for n in b_nodes) + 48.0
            bw, bh = br - bl, bb - bt
            b_label = (
                str(boundary_spec.get("label", "")).strip()
                if isinstance(boundary_spec, dict)
                else str(boundary_spec).strip()
            )
            boundary_node = NodeShape(
                uid="__boundary__", edraw_id=next_id, kind="dfd_boundary",
                x=(bl + br) * 0.5, y=(bt + bb) * 0.5, width=bw, height=bh,
                label=b_label, fill="#FFFFFF", stroke=_STROKE_BOUNDARY,
                stroke_width=1.4, dashed=True, font_size=10.5,
            )
            next_id += 1

    # 5. Shift everything into positive canvas with margins + top title space
    all_nodes = list(nodes_by_uid.values())
    if boundary_node is not None:
        all_nodes.append(boundary_node)

    min_x = min((n.left for n in all_nodes), default=0.0)
    min_y = min((n.top for n in all_nodes), default=0.0)
    top_margin = 92.0 if title else 56.0
    left_margin = 64.0
    shift_x = left_margin - min_x
    shift_y = top_margin - min_y
    for n in all_nodes:
        n.x += shift_x
        n.y += shift_y

    # 6. Route flows with dedicated ports for high-fanout + collision-free labels
    pair_counts: dict[tuple[str, str], int] = defaultdict(int)
    for f in flows:
        u, v = str(f.get("from", "")).strip(), str(f.get("to", "")).strip()
        if u in nodes_by_uid and v in nodes_by_uid:
            pair_counts[(min(u, v), max(u, v))] += 1

    pair_seen: dict[tuple[str, str], int] = defaultdict(int)
    node_boxes = [
        (n.left, n.top, n.right, n.bottom)
        for n in nodes_by_uid.values()
    ]
    boundary_box: tuple[float, float, float, float] | None = None
    boundary_strips: list[tuple[float, float, float, float]] = []
    if boundary_node is not None:
        bl, bt, br, bb = boundary_node.left, boundary_node.top, boundary_node.right, boundary_node.bottom
        boundary_box = (bl, bt, br, bb)
        boundary_strips = [
            (bl, bt - 5.0, br, bt + 26.0),  # top edge + P0 label
            (bl, bb - 5.0, br, bb + 5.0),   # bottom edge
            (bl - 5.0, bt, bl + 5.0, bb),   # left edge
            (br - 5.0, bt, br + 5.0, bb),   # right edge
        ]

    placed_labels: list[tuple[float, float, float, float]] = []
    used_corridors: list[float] = []
    edges: list[EdgeConnector] = []

    if is_context_l0:
        # Assign exact monotonic top-to-bottom horizontal ports on P0 and each external
        p0_uid = proc_ids[0]
        p0_node = nodes_by_uid[p0_uid]
        side_groups: dict[str, list[tuple[int, dict[str, Any], str]]] = {"left": [], "right": []}
        for idx, f in enumerate(flows):
            u, v = str(f.get("from", "")).strip(), str(f.get("to", "")).strip()
            if u not in nodes_by_uid or v not in nodes_by_uid:
                continue
            ext_uid = v if u == p0_uid else u
            side = "left" if nodes_by_uid[ext_uid].x < p0_node.x else "right"
            side_groups[side].append((idx, f, ext_uid))

        for side in ("left", "right"):
            items = side_groups[side]
            if not items:
                continue
            # Sort strictly by external Y so lines NEVER cross!
            items.sort(key=lambda t: (nodes_by_uid[t[2]].y, t[0]))
            p0_cps = _add_side_cpoints(p0_node, side, len(items))
            # Allocate facing CPoints per external in matching top-to-bottom order
            by_ext: dict[str, list[int]] = defaultdict(list)
            for pos_i, (_, _, ext_uid) in enumerate(items):
                by_ext[ext_uid].append(pos_i)
            ext_cp_map: dict[int, int] = {}
            opp_side = "right" if side == "left" else "left"
            for ext_uid, pos_list in by_ext.items():
                en = nodes_by_uid[ext_uid]
                ecps = _add_side_cpoints(en, opp_side, len(pos_list))
                for pos_i, ecp in zip(pos_list, ecps):
                    ext_cp_map[pos_i] = ecp

            for pos_i, (_, f, ext_uid) in enumerate(items):
                u = str(f.get("from", "")).strip()
                v = str(f.get("to", "")).strip()
                fid = str(f.get("id", "")).strip()
                fname = str(f.get("label", "")).strip()
                full_label = f"{fid} {fname}".strip() if (fid and fname) else (fid or fname)

                if u == p0_uid:
                    from_cp, to_cp = p0_cps[pos_i], ext_cp_map[pos_i]
                else:
                    from_cp, to_cp = ext_cp_map[pos_i], p0_cps[pos_i]

                bx, by = nodes_by_uid[u].cpoint_world(from_cp)
                ex, ey = nodes_by_uid[v].cpoint_world(to_cp)
                # Straight horizontal or gently stepped elbow (never crossing sibling lines!)
                if abs(by - ey) < 2.0:
                    pts = [(bx, by), (ex, ey)]
                else:
                    # Monotonic kink x staggered nicely near the midpoint so parallel lines don't merge
                    mid_x_base = (bx + ex) * 0.5
                    # Offset kink horizontally away from the center label zone when ext has many flows
                    kink_frac = (pos_i - (len(items) - 1) * 0.5) * 14.0
                    gap_l = min(nodes_by_uid[u].right, nodes_by_uid[v].right) + 34.0
                    gap_r = max(nodes_by_uid[u].left, nodes_by_uid[v].left) - 34.0
                    mid_x = max(gap_l, min(gap_r, mid_x_base + kink_frac))
                    pts = [(bx, by), (mid_x, by), (mid_x, ey), (ex, ey)]

                # Place label directly on/above the P0-side horizontal segment (guaranteed evenly spaced by P0's CPoints!)
                if full_label:
                    lw = max(44.0, estimate_text_width(full_label, 9.0) + 8.0)
                    lh = 18.0
                    # Prefer placing near P0 side (guaranteed 30px vertical spacing!)
                    if side == "left":
                        # Horizontal segment approaching P0 is [mid_x .. p0.left] at y = p0_y
                        p0_y = by if u == p0_uid else ey
                        x_near_p0 = p0_node.left - 14.0 - lw * 0.5
                        x_mid = (nodes_by_uid[ext_uid].right + p0_node.left) * 0.5
                        cands = [
                            (x_near_p0, p0_y - 10.5),
                            (x_mid, p0_y - 10.5),
                            (nodes_by_uid[ext_uid].right + 14.0 + lw * 0.5, p0_y - 10.5),
                            (x_near_p0, p0_y),
                            (x_mid, p0_y),
                            (x_near_p0, p0_y + 10.5),
                        ]
                    else:
                        p0_y = by if u == p0_uid else ey
                        x_near_p0 = p0_node.right + 14.0 + lw * 0.5
                        x_mid = (p0_node.right + nodes_by_uid[ext_uid].left) * 0.5
                        cands = [
                            (x_near_p0, p0_y - 10.5),
                            (x_mid, p0_y - 10.5),
                            (nodes_by_uid[ext_uid].left - 14.0 - lw * 0.5, p0_y - 10.5),
                            (x_near_p0, p0_y),
                            (x_mid, p0_y),
                            (x_near_p0, p0_y + 10.5),
                        ]
                    chosen_lbl: tuple[float, float] | None = None
                    for cx, cy in cands:
                        box = (cx - lw * 0.5, cy - lh * 0.5, cx + lw * 0.5, cy + lh * 0.5)
                        if any(_rect_intersects(box, nb, pad=4.0) for nb in node_boxes):
                            continue
                        if any(_rect_intersects(box, lb, pad=4.0) for lb in placed_labels):
                            continue
                        placed_labels.append(box)
                        chosen_lbl = (cx, cy)
                        break
                    if chosen_lbl is None:
                        chosen_lbl = _place_flow_label(pts, full_label, node_boxes, placed_labels, pos_i)
                    lbl_pos = chosen_lbl
                else:
                    lbl_pos = None

                edges.append(
                    EdgeConnector(
                        edraw_id=next_id,
                        from_uid=u,
                        to_uid=v,
                        from_shape_id=nodes_by_uid[u].edraw_id,
                        to_shape_id=nodes_by_uid[v].edraw_id,
                        from_cp_id=from_cp,
                        to_cp_id=to_cp,
                        points=pts,
                        style="orthogonal",
                        label=full_label,
                        label_pos=lbl_pos,
                        end_arrow=True,
                        begin_arrow=bool(f.get("bidirectional", False)),
                        dashed=bool(f.get("dashed", False)),
                        font_size=9.5,
                    )
                )
                next_id += 1
    else:
        # Spread vertical trunk lanes across the FULL open horizontal gap between nodes
        channel_groups: dict[tuple[int, int], list[int]] = defaultdict(list)
        for idx, f in enumerate(flows):
            u, v = str(f.get("from", "")).strip(), str(f.get("to", "")).strip()
            if u in nodes_by_uid and v in nodes_by_uid:
                nu, nv = nodes_by_uid[u], nodes_by_uid[v]
                is_ps = {kind_by_id.get(u), kind_by_id.get(v)} == {"process", "store"}
                if is_ps or abs(nv.x - nu.x) >= abs(nv.y - nu.y) * 0.72:
                    bucket = (int(min(nu.x, nv.x) // 160), int(max(nu.x, nv.x) // 160))
                    channel_groups[bucket].append(idx)
        channel_lane: dict[int, float] = {}
        for idxs in channel_groups.values():
            m = len(idxs)
            if m > 1:
                # Estimate gap width from first edge in bucket
                f0 = flows[idxs[0]]
                n0u, n0v = nodes_by_uid[str(f0["from"]).strip()], nodes_by_uid[str(f0["to"]).strip()]
                raw_gap = max(120.0, max(n0u.left, n0v.left) - min(n0u.right, n0v.right) - 44.0)
                step = min(28.0, raw_gap / max(1, m - 1))
                for k, f_idx in enumerate(idxs):
                    channel_lane[f_idx] = (k - (m - 1) * 0.5) * step

        # Pre-allocate dedicated CPoints for high-fanout pairs (> 3 parallel flows)
        pair_extra_cps: dict[tuple[str, str], tuple[list[int], list[int]]] = {}
        for pk, tot in pair_counts.items():
            if tot > 3:
                nu, nv = nodes_by_uid[pk[0]], nodes_by_uid[pk[1]]
                u_side = "right" if nv.x >= nu.x else "left"
                v_side = "left" if nv.x >= nu.x else "right"
                pair_extra_cps[pk] = (
                    _add_side_cpoints(nu, u_side, tot),
                    _add_side_cpoints(nv, v_side, tot),
                )

        for idx, f in enumerate(flows, start=1):
            u = str(f.get("from", "")).strip()
            v = str(f.get("to", "")).strip()
            if u not in nodes_by_uid or v not in nodes_by_uid:
                continue
            fid = str(f.get("id", "")).strip()
            fname = str(f.get("label", "")).strip()
            full_label = f"{fid} {fname}".strip() if (fid and fname) else (fid or fname)

            pair_key = (min(u, v), max(u, v))
            p_idx = pair_seen[pair_key]
            pair_seen[pair_key] += 1
            p_tot = pair_counts[pair_key]

            lane_off = channel_lane.get(idx - 1, 0.0)
            if p_tot > 1 and abs(lane_off) < 1e-3:
                lane_off = (p_idx - (p_tot - 1) * 0.5) * 26.0

            is_ps = {kind_by_id.get(u), kind_by_id.get(v)} == {"process", "store"}
            ff_cp, ft_cp = None, None
            if pair_key in pair_extra_cps:
                cps_0, cps_1 = pair_extra_cps[pair_key]
                if u == pair_key[0]:
                    ff_cp, ft_cp = cps_0[p_idx], cps_1[p_idx]
                else:
                    ff_cp, ft_cp = cps_1[p_idx], cps_0[p_idx]

            from_cp, to_cp, pts = _choose_ports_and_route(
                nodes_by_uid[u], nodes_by_uid[v], p_idx, p_tot,
                list(nodes_by_uid.values()), lane_off,
                force_horizontal=is_ps,
                forced_from_cp=ff_cp,
                forced_to_cp=ft_cp,
                boundary_box=boundary_box,
                used_corridors=used_corridors,
            )
            lbl_pos = (
                _place_flow_label(
                    pts, full_label, node_boxes, placed_labels, p_idx,
                    boundary_strips=boundary_strips,
                )
                if full_label
                else None
            )
            edges.append(
                EdgeConnector(
                    edraw_id=next_id,
                    from_uid=u,
                    to_uid=v,
                    from_shape_id=nodes_by_uid[u].edraw_id,
                    to_shape_id=nodes_by_uid[v].edraw_id,
                    from_cp_id=from_cp,
                    to_cp_id=to_cp,
                    points=pts,
                    style="orthogonal",
                    label=full_label,
                    label_pos=lbl_pos,
                    end_arrow=True,
                    begin_arrow=bool(f.get("bidirectional", False)),
                    dashed=bool(f.get("dashed", False)),
                    font_size=9.5,
                )
            )
            next_id += 1

    # 7. Compute final page dimensions (at least A4 landscape if near A4, else snug with margins)
    max_x = max(
        [n.right for n in all_nodes]
        + [p[0] for e in edges for p in e.points]
        + [b[2] for b in placed_labels],
        default=800.0,
    )
    max_y = max(
        [n.bottom for n in all_nodes]
        + [p[1] for e in edges for p in e.points]
        + [b[3] for b in placed_labels],
        default=560.0,
    )
    page_w = max(840.0, max_x + 64.0)
    page_h = max(290.0, max_y + 56.0)

    # Add centered title banner node at top
    if title:
        title_node = NodeShape(
            uid="__title__", edraw_id=next_id, kind="label",
            x=page_w * 0.5, y=38.0,
            width=max(420.0, estimate_text_width(title, 14.0) + 40.0),
            height=34.0, label=title, bold=True, font_size=14.0,
        )
        next_id += 1
        all_nodes.append(title_node)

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
