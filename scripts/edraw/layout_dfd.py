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


def _choose_ports_and_route(
    src: NodeShape,
    dst: NodeShape,
    pair_idx: int,
    pair_total: int,
    obstacles: list[NodeShape],
    lane_offset: float,
) -> tuple[int, int, list[tuple[float, float]]]:
    """Select glued CPoint IDs and compute clean orthogonal polyline."""
    dx = dst.x - src.x
    dy = dst.y - src.y

    # Port IDs from build_standard_cpoints:
    # Rect/Process/Store: 1=top, 2=right, 3=bottom, 4=left,
    # 5=top_l, 6=top_r, 7=right_t, 8=right_b, 9=bottom_l, 10=bottom_r, 11=left_t, 12=left_b
    src_has_12 = len(src.cpoints) >= 12
    dst_has_12 = len(dst.cpoints) >= 12

    def _pick_side_port(node: NodeShape, side: str, slot: int, has12: bool) -> int:
        # slot: 0 = center, -1 = first third, +1 = second third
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
        # bottom
        if has12 and slot < 0:
            return 9
        if has12 and slot > 0:
            return 10
        return 3

    # Stagger parallel / bidirectional flows on distinct ports (supports up to 3 distinct ports cleanly)
    slot = 0
    if pair_total == 2:
        slot = -1 if pair_idx == 0 else 1
    elif pair_total >= 3:
        slot = (-1, 0, 1)[pair_idx % 3]

    if abs(dx) >= abs(dy) * 0.72:
        if dx >= 0:
            src_side, dst_side = "right", "left"
        else:
            src_side, dst_side = "left", "right"
    else:
        if dy >= 0:
            src_side, dst_side = "bottom", "top"
        else:
            src_side, dst_side = "top", "bottom"

    from_cp = _pick_side_port(src, src_side, slot, src_has_12)
    to_cp = _pick_side_port(dst, dst_side, slot, dst_has_12)
    bx, by = src.cpoint_world(from_cp)
    ex, ey = dst.cpoint_world(to_cp)

    other_boxes = [
        (n.left - 8.0, n.top - 8.0, n.right + 8.0, n.bottom + 8.0)
        for n in obstacles
        if n.uid not in (src.uid, dst.uid) and n.kind not in ("dfd_boundary", "label")
    ]

    # Build clean orthogonal route
    if src_side in ("left", "right"):
        if abs(by - ey) < 2.0 and not any(_segment_hits_box((bx, by), (ex, ey), ob) for ob in other_boxes):
            pts = [(bx, by), (ex, ey)]
        else:
            # Clamp mid_x safely inside the open horizontal gap between src and dst
            gap_l = min(src.right, dst.right) + 18.0
            gap_r = max(src.left, dst.left) - 18.0
            if gap_r > gap_l + 8.0:
                mid_x = max(gap_l, min(gap_r, (bx + ex) * 0.5 + lane_offset))
            else:
                mid_x = (bx + ex) * 0.5 + lane_offset
            cand = [(bx, by), (mid_x, by), (mid_x, ey), (ex, ey)]
            hits = any(
                _segment_hits_box(cand[i], cand[i + 1], ob)
                for i in range(len(cand) - 1)
                for ob in other_boxes
            )
            if hits:
                stub = 26.0 if src_side == "right" else -26.0
                estub = -26.0 if dst_side == "left" else 26.0
                # Detour cleanly around ALL boxes lying horizontally between src and dst
                x_lo, x_hi = min(bx, ex), max(bx, ex)
                between_boxes = [
                    ob for ob in other_boxes
                    if ob[2] > x_lo + 4.0 and ob[0] < x_hi - 4.0
                ]
                if between_boxes:
                    top_clear = min(ob[1] for ob in between_boxes) - 24.0 - abs(lane_offset) * 0.6
                    bot_clear = max(ob[3] for ob in between_boxes) + 24.0 + abs(lane_offset) * 0.6
                    avg_y = (by + ey) * 0.5
                    mid_y = top_clear if abs(top_clear - avg_y) < abs(bot_clear - avg_y) else bot_clear
                    if pair_total >= 2:
                        mid_y += (pair_idx - (pair_total - 1) * 0.5) * 26.0
                    pts = [(bx, by), (bx + stub, by), (bx + stub, mid_y), (ex + estub, mid_y), (ex + estub, ey), (ex, ey)]
                else:
                    pts = cand
            else:
                pts = cand
    else:
        if abs(bx - ex) < 1.5 and not any(_segment_hits_box((bx, by), (ex, ey), ob) for ob in other_boxes):
            pts = [(bx, by), (ex, ey)]
        else:
            mid_y = (by + ey) * 0.5 + lane_offset
            cand = [(bx, by), (bx, mid_y), (ex, mid_y), (ex, ey)]
            hits = any(
                _segment_hits_box(cand[i], cand[i + 1], ob)
                for i in range(len(cand) - 1)
                for ob in other_boxes
            )
            if hits:
                stub = 22.0 if src_side == "bottom" else -22.0
                estub = -22.0 if dst_side == "top" else 22.0
                blockers = [
                    ob for ob in other_boxes
                    if any(_segment_hits_box(cand[i], cand[i + 1], ob) for i in range(len(cand) - 1))
                ]
                min_l = min(ob[0] for ob in blockers) - 28.0 - abs(lane_offset) * 0.5
                max_r = max(ob[2] for ob in blockers) + 28.0 + abs(lane_offset) * 0.5
                mid_x = min_l if abs(min_l - (bx + ex) * 0.5) <= abs(max_r - (bx + ex) * 0.5) else max_r
                pts = [(bx, by), (bx, by + stub), (mid_x, by + stub), (mid_x, ey + estub), (ex, ey + estub), (ex, ey)]
            else:
                pts = cand

    return (from_cp, to_cp, pts)


def _place_flow_label(
    pts: list[tuple[float, float]],
    label: str,
    node_boxes: list[tuple[float, float, float, float]],
    placed_labels: list[tuple[float, float, float, float]],
    pair_idx: int,
) -> tuple[float, float]:
    """Find a collision-free label position near the longest segment of the connector."""
    lw = max(44.0, estimate_text_width(label, 9.5) + 12.0)
    lh = 20.0

    # Rank segments by length (prefer horizontal segments slightly for readability)
    segs: list[tuple[float, tuple[float, float], tuple[float, float]]] = []
    for i in range(len(pts) - 1):
        a, b = pts[i], pts[i + 1]
        length = abs(b[0] - a[0]) + abs(b[1] - a[1])
        is_horiz = abs(b[1] - a[1]) < 1.5
        score = length * (1.25 if is_horiz else 1.0)
        segs.append((score, a, b))
    segs.sort(key=lambda s: -s[0])

    sign_order = (-1.0, 1.0) if pair_idx % 2 == 0 else (1.0, -1.0)
    candidates: list[tuple[float, float]] = []
    for _, a, b in segs[:2]:
        is_horiz = abs(b[1] - a[1]) < 1.5
        for t in (0.5, 0.35, 0.65, 0.25, 0.75):
            mx = a[0] + (b[0] - a[0]) * t
            my = a[1] + (b[1] - a[1]) * t
            if is_horiz:
                for sgn in sign_order:
                    candidates.append((mx, my + sgn * 13.0))
                candidates.append((mx, my))
                for sgn in sign_order:
                    candidates.append((mx, my + sgn * 28.0))
            else:
                for sgn in sign_order:
                    candidates.append((mx + sgn * (lw * 0.5 + 10.0), my))
                candidates.append((mx, my))

    for cx, cy in candidates:
        box = (cx - lw * 0.5, cy - lh * 0.5, cx + lw * 0.5, cy + lh * 0.5)
        if any(_rect_intersects(box, nb, pad=12.0) for nb in node_boxes):
            continue
        if any(_rect_intersects(box, lb, pad=6.0) for lb in placed_labels):
            continue
        placed_labels.append(box)
        return (cx, cy)

    # Fallback: pick candidate with minimum overlap count
    best = candidates[0] if candidates else (pts[0][0], pts[0][1] - 12.0)
    best_cost = 1e9
    for cx, cy in candidates:
        box = (cx - lw * 0.5, cy - lh * 0.5, cx + lw * 0.5, cy + lh * 0.5)
        cost = (
            sum(5 for nb in node_boxes if _rect_intersects(box, nb, pad=2.0))
            + sum(2 for lb in placed_labels if _rect_intersects(box, lb, pad=2.0))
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
            # Put first half on left, rest on right (classic symmetric context/level-1 DFD)
            if len(externals) == 1:
                left_exts.append(uid)
            elif idx < (len(externals) + 1) // 2:
                left_exts.append(uid)
            else:
                right_exts.append(uid)

    # Place processes by topological rank
    ranks = _topological_ranks(proc_ids, flows)
    max_rank = max(ranks.values(), default=0)
    by_rank: dict[int, list[str]] = defaultdict(list)
    for pid in proc_ids:
        by_rank[ranks[pid]].append(pid)

    proc_col_gap = 250.0
    proc_row_gap = 135.0
    proc_start_x = 340.0 if left_exts else 160.0

    # Determine max vertical span among process columns
    max_in_col = max((len(v) for v in by_rank.values()), default=1)
    center_y = max(240.0, 110.0 + (max_in_col - 1) * proc_row_gap * 0.5)

    for r in range(max_rank + 1):
        col_procs = by_rank[r]
        n_col = len(col_procs)
        col_x = proc_start_x + r * proc_col_gap
        start_y = center_y - (n_col - 1) * proc_row_gap * 0.5
        for idx, pid in enumerate(col_procs):
            nodes_by_uid[pid].x = col_x
            nodes_by_uid[pid].y = start_y + idx * proc_row_gap

    # Place stores in a clean column to the right of processes, ordered by barycenter Y of connected processes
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

        store_x = proc_right_x + 280.0
        store_gap = 108.0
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

    ext_gap = 148.0
    if left_exts:
        min_inner_left = min(
            (nodes_by_uid[u].left for u in inside_boundary_uids if u in nodes_by_uid),
            default=proc_start_x - 60.0,
        )
        lx = min_inner_left - (230.0 if boundary_spec else 245.0)
        ly0 = center_y - (len(left_exts) - 1) * ext_gap * 0.5
        for idx, uid in enumerate(left_exts):
            nodes_by_uid[uid].x = lx
            nodes_by_uid[uid].y = ly0 + idx * ext_gap

    if right_exts:
        max_inner_right = max(
            (nodes_by_uid[u].right for u in (proc_ids + store_ids) if u in nodes_by_uid),
            default=proc_right_x,
        )
        rx = max_inner_right + (235.0 if boundary_spec else 245.0)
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

    # 4. Build dashed parent-process boundary if specified
    boundary_node: NodeShape | None = None
    if boundary_spec and inside_boundary_uids:
        b_nodes = [nodes_by_uid[u] for u in inside_boundary_uids if u in nodes_by_uid]
        if b_nodes:
            bl = min(n.left for n in b_nodes) - 48.0
            bt = min(n.top for n in b_nodes) - 52.0
            br = max(n.right for n in b_nodes) + 48.0
            bb = max(n.bottom for n in b_nodes) + 36.0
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

    # 6. Route flows with bidirectional port staggering + collision-free labels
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
    placed_labels: list[tuple[float, float, float, float]] = []
    edges: list[EdgeConnector] = []

    # Spread vertical trunk lanes for flows crossing the same horizontal channel
    channel_groups: dict[tuple[int, int], list[int]] = defaultdict(list)
    for idx, f in enumerate(flows):
        u, v = str(f.get("from", "")).strip(), str(f.get("to", "")).strip()
        if u in nodes_by_uid and v in nodes_by_uid:
            nu, nv = nodes_by_uid[u], nodes_by_uid[v]
            if abs(nv.x - nu.x) >= abs(nv.y - nu.y) * 0.72:
                bucket = (int(min(nu.x, nv.x) // 120), int(max(nu.x, nv.x) // 120))
                channel_groups[bucket].append(idx)
    channel_lane: dict[int, float] = {}
    for idxs in channel_groups.values():
        m = len(idxs)
        if m > 1:
            step = min(28.0, 140.0 / max(1, m - 1))
            for k, f_idx in enumerate(idxs):
                channel_lane[f_idx] = (k - (m - 1) * 0.5) * step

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

        from_cp, to_cp, pts = _choose_ports_and_route(
            nodes_by_uid[u], nodes_by_uid[v], p_idx, p_tot,
            list(nodes_by_uid.values()), lane_off,
        )
        lbl_pos = (
            _place_flow_label(pts, full_label, node_boxes, placed_labels, p_idx)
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
