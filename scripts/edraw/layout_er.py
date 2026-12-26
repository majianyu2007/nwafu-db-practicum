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
    DiagramPage,
    EdgeConnector,
    NodeShape,
    build_standard_cpoints,
    estimate_text_width,
)

_FILL_ENTITY = "#EFF6FF"
_FILL_REL = "#FEF3C7"
_FILL_ATTR = "#FFFFFF"
_FILL_ATTR_PK = "#F0FDF4"
_STROKE_DARK = "#1E293B"


def _size_entity(name: str) -> tuple[float, float]:
    w = max(110.0, min(196.0, estimate_text_width(name, 12.0) + 34.0))
    return (w, 54.0)


def _size_rel(name: str) -> tuple[float, float]:
    w = max(112.0, min(186.0, estimate_text_width(name, 11.5) * 1.40 + 40.0))
    return (w, 68.0)


def _size_attr(name: str) -> tuple[float, float]:
    w = max(84.0, min(172.0, estimate_text_width(name, 10.5) + 30.0))
    return (w, 42.0)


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
    angles = sorted(_normalize_angle(a) for a in occupied)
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
                center_d = abs(nx - cx_occ) * 0.22 + abs(ny - cy_occ) * 0.22
                # Slightly favor cardinal adjacency (orthogonal lines!) and balanced 4:3~16:10 box
                score = dist_p * 2.2 + is_diag * 2.8 + ap * 2.4 + center_d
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

        # Tighten triangle/cycle edges AND pull flat chains into compact 4:3~16:10 shapes
        if len(pos) >= 3:
            def _layout_cost(cur_pos: dict[str, tuple[int, int]], uid: str, gx: int, gy: int) -> float:
                edge_c = 0.0
                for v in adj[uid]:
                    vx, vy = cur_pos[v]
                    d2 = (gx - vx) ** 2 + (gy - vy) ** 2
                    diag_pen = 1.4 if (gx != vx and gy != vy) else 0.0
                    edge_c += d2 + diag_pen
                keys = [cur_pos[k] for k in cur_pos if k != uid] + [(gx, gy)]
                min_x = min(x for x, _ in keys)
                max_x = max(x for x, _ in keys)
                min_y = min(y for _, y in keys)
                max_y = max(y for _, y in keys)
                area_c = (max_x - min_x + 1) * (max_y - min_y + 1) * 0.16
                return edge_c + area_c + _aspect_penalty(keys) * 1.6

            for _ in range(6):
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


def _route_er_orthogonal(
    p0: tuple[float, float],
    p1: tuple[float, float],
    e_side: str,
    r_side: str,
    other_boxes: list[tuple[float, float, float, float]],
) -> list[tuple[float, float]]:
    """Return a clean axis-aligned orthogonal polyline (straight / L / Z) avoiding boxes."""
    x0, y0 = p0
    x1, y1 = p1
    if abs(y0 - y1) < 2.0 or abs(x0 - x1) < 2.0:
        if abs(y0 - y1) < 2.0:
            ym = (y0 + y1) * 0.5
            pts = [(x0, y0), (x1, y1)] if abs(y0 - y1) < 0.6 else [(x0, y0), (x0, ym), (x1, ym), (x1, y1)]
        else:
            xm = (x0 + x1) * 0.5
            pts = [(x0, y0), (x1, y1)] if abs(x0 - x1) < 0.6 else [(x0, y0), (xm, y0), (xm, y1), (x1, y1)]
        if _polyline_hits_any_er(pts, other_boxes) == 0:
            return pts

    cands: list[list[tuple[float, float]]] = []
    # L-bends matching exit directions first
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

    # Add offset Z-bend detours + bypass corridors around blocking boxes so lines never pierce diamonds/entities
    for off in (-60.0, 60.0, -110.0, 110.0, -170.0, 170.0, -230.0, 230.0):
        mx = (x0 + x1) * 0.5 + off
        my = (y0 + y1) * 0.5 + off
        cands.append([(x0, y0), (mx, y0), (mx, y1), (x1, y1)])
        cands.append([(x0, y0), (x0, my), (x1, my), (x1, y1)])
    x_lo, x_hi = min(x0, x1), max(x0, x1)
    y_lo, y_hi = min(y0, y1), max(y0, y1)
    for ob in other_boxes:
        if ob[2] > x_lo and ob[0] < x_hi and ob[3] > y_lo and ob[1] < y_hi:
            for cand_x in (ob[0] - 24.0, ob[2] + 24.0):
                cands.append([(x0, y0), (cand_x, y0), (cand_x, y1), (x1, y1)])
            for cand_y in (ob[1] - 24.0, ob[3] + 24.0):
                cands.append([(x0, y0), (x0, cand_y), (x1, cand_y), (x1, y1)])

    best = cands[0]
    best_cost = 1e18
    for idx_c, pts in enumerate(cands):
        hits = _polyline_hits_any_er(pts, other_boxes)
        bends = max(0, len(pts) - 2)
        length = sum(abs(pts[i + 1][0] - pts[i][0]) + abs(pts[i + 1][1] - pts[i][1]) for i in range(len(pts) - 1))
        cost = hits * 10000.0 + bends * 40.0 + length * 0.1 + idx_c * 0.5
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
) -> tuple[float, float]:
    """Place 1/n/m near the entity leg with generous staggered offset preventing collisions."""
    p0 = pts[0]
    p1 = pts[1] if len(pts) > 1 else pts[-1]
    dx, dy = p1[0] - p0[0], p1[1] - p0[1]
    seg_len = math.hypot(dx, dy) or 1.0
    ux, uy = dx / seg_len, dy / seg_len
    nx, ny = -uy, ux
    lw = max(20.0, estimate_text_width(label, 10.5) + 10.0)
    lh = 19.0

    # Preferred perpendicular sign alternates to spread adjacent edges cleanly
    perp_order = (1.0, -1.0) if edge_idx % 2 == 0 else (-1.0, 1.0)
    dists = [min(seg_len * 0.48, d) for d in (24.0, 36.0, 48.0)]
    cands: list[tuple[float, float]] = []
    for d in dists:
        for perp in (15.0, 26.0, 36.0):
            for sgn in perp_order:
                cands.append((p0[0] + ux * d + nx * perp * sgn, p0[1] + uy * d + ny * perp * sgn))

    def _overlaps(a: tuple[float, float, float, float], b: tuple[float, float, float, float], pad: float) -> bool:
        return not (a[2] + pad <= b[0] or b[2] + pad <= a[0] or a[3] + pad <= b[1] or b[3] + pad <= a[1])

    for cx, cy in cands:
        box = (cx - lw * 0.5, cy - lh * 0.5, cx + lw * 0.5, cy + lh * 0.5)
        if any(_overlaps(box, nb, 4.0) for nb in node_boxes):
            continue
        if any(_overlaps(box, lb, 5.0) for lb in placed_labels):
            continue
        placed_labels.append(box)
        return (cx, cy)

    best = cands[0]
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
        if show_attrs and e.get("attributes"):
            if not any(bool(a.get("pk", False)) for a in e["attributes"]):
                warnings.append(f"[Chen E-R提示] 实体 '{e.get('name', eid)}' 未标记任何主码属性 (pk: true)")

    rel_ids: list[str] = []
    rel_ends_ids: dict[str, list[str]] = {}
    for idx, r in enumerate(relationships, start=1):
        rid = str(r.get("id", f"R{idx}")).strip()
        if rid in ent_by_id or rid in rel_ends_ids:
            errors.append(f"Duplicate relationship/entity id '{rid}'")
        rel_ids.append(rid)
        ends = list(r.get("ends", []))
        if len(ends) < 2:
            warnings.append(f"[Chen E-R提示] 联系 '{r.get('name', rid)}' 连接实体少于 2 个")
        valid_ends: list[str] = []
        for end in ends:
            target = str(end.get("entity", "")).strip()
            if target not in ent_by_id:
                errors.append(f"Relationship '{rid}' references unknown entity '{target}'")
            else:
                valid_ends.append(target)
        rel_ends_ids[rid] = valid_ends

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
        w, h = _size_entity(name)
        sx, sy = skeleton[eid]
        if e.get("x") is not None:
            sx = float(e["x"])
        if e.get("y") is not None:
            sy = float(e["y"])
        node = NodeShape(
            uid=eid, edraw_id=next_id, kind="er_entity",
            x=sx, y=sy, width=w, height=h, label=name,
            fill=_FILL_ENTITY, stroke=_STROKE_DARK, stroke_width=1.8,
            double_border=bool(e.get("weak", False)), bold=True, font_size=12.0,
            cpoints=build_standard_cpoints(w, h, "er_entity"),
        )
        next_id += 1
        nodes_by_uid[eid] = node
        fixed_nodes.append(node)

    for idx, r in enumerate(relationships, start=1):
        rid = str(r.get("id", f"R{idx}")).strip()
        name = str(r.get("name", rid)).strip()
        w, h = _size_rel(name)
        sx, sy = skeleton[rid]
        if r.get("x") is not None:
            sx = float(r["x"])
        if r.get("y") is not None:
            sy = float(r["y"])
        node = NodeShape(
            uid=rid, edraw_id=next_id, kind="er_relationship",
            x=sx, y=sy, width=w, height=h, label=name,
            fill=_FILL_REL, stroke=_STROKE_DARK, stroke_width=1.8,
            double_border=bool(r.get("identifying", False)), bold=True, font_size=11.5,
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
        rx_dist = max(parent.width * 0.5 + 92.0, 122.0 + max(0, n_a - 3) * 15.0)
        ry_dist = max(parent.height * 0.5 + 84.0, 102.0 + max(0, n_a - 3) * 13.0)
        oval_clear_rad = math.atan2(32.0, max(90.0, ry_dist))
        start_a, span = _largest_free_arc(
            incident_angles[parent_uid], out_ang, oval_clearance_rad=oval_clear_rad
        )
        stagger = (n_a >= 5 and span < math.radians(145))

        for i, a in enumerate(attrs):
            aname = str(a.get("name", "")).strip()
            if not aname:
                continue
            pk = bool(a.get("pk", False))
            multivalued = bool(a.get("multivalued", False))
            derived = bool(a.get("derived", False))
            aw, ah = _size_attr(aname)
            if n_a == 1:
                ang = start_a + span * 0.5
            else:
                ang = start_a + span * (i / (n_a - 1))
            r_bump = 46.0 if (stagger and i % 2 == 1) else 0.0
            ax = float(a["x"]) if a.get("x") is not None else parent.x + math.cos(ang) * (rx_dist + r_bump)
            ay = float(a["y"]) if a.get("y") is not None else parent.y + math.sin(ang) * (ry_dist + r_bump)
            auid = f"{parent_uid}__attr_{i}"
            anode = NodeShape(
                uid=auid, edraw_id=next_id, kind="er_attribute",
                x=ax, y=ay, width=aw, height=ah, label=aname,
                fill=_FILL_ATTR_PK if pk else _FILL_ATTR,
                stroke=_STROKE_DARK, stroke_width=1.6,
                dashed=derived, double_border=multivalued,
                underline=pk, bold=pk, font_size=10.5,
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

    # 3. Compact empty space between grid rows/columns (eliminates blank bands like er_local_course)
    if attr_nodes and not has_manual_pos:
        _compact_grid_bands(fixed_nodes, attr_nodes, parent_by_attr, grid_pos, pad_x=38.0, pad_y=34.0)

    # 4. Pre-plan Entity <-> Relationship orthogonal edges BEFORE final attribute relaxation
    #    so attribute ovals stay completely clear of EVERY actual orthogonal polyline segment!
    er_legs: list[dict[str, Any]] = []
    side_reqs: dict[tuple[str, str], list[tuple[int, float]]] = defaultdict(list)
    for idx, r in enumerate(relationships, start=1):
        rid = str(r.get("id", f"R{idx}")).strip()
        rnode = nodes_by_uid[rid]
        ends = list(r.get("ends", []))
        seen_e: dict[str, int] = defaultdict(int)
        for end in ends:
            eid = str(end.get("entity", "")).strip()
            if eid not in nodes_by_uid:
                continue
            enode = nodes_by_uid[eid]
            dup_i = seen_e[eid]
            seen_e[eid] += 1
            e_side = _pick_er_side(enode, rnode.x, rnode.y)
            r_side = _pick_er_side(rnode, enode.x, enode.y)
            if dup_i > 0:
                e_side = "top" if e_side != "top" else "bottom"
                r_side = "top" if r_side != "top" else "bottom"
            leg_idx = len(er_legs)
            er_legs.append({
                "eid": eid, "rid": rid,
                "card": str(end.get("card", "")).strip(),
                "role": str(end.get("role", "")).strip(),
                "e_side": e_side, "r_side": r_side,
            })
            ek = rnode.y if e_side in ("left", "right") else rnode.x
            rk = enode.y if r_side in ("left", "right") else enode.x
            side_reqs[(eid, e_side)].append((leg_idx, ek))
            side_reqs[(rid, r_side)].append((leg_idx, rk))

    cp_assign: dict[tuple[int, str], int] = {}
    for (uid, side), reqs in side_reqs.items():
        reqs.sort(key=lambda t: (t[1], t[0]))
        node = nodes_by_uid[uid]
        for slot_i, (leg_idx, _) in enumerate(reqs):
            cp_assign[(leg_idx, uid)] = _pick_er_side_cp(node, side, slot_i, len(reqs))

    routed_er_pts: list[list[tuple[float, float]]] = []
    for leg_idx, leg in enumerate(er_legs):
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
        # Avoid attribute ovals too during routing when possible
        attr_boxes = [
            (a.left - 3.0, a.top - 3.0, a.right + 3.0, a.bottom + 3.0)
            for a in attr_nodes
        ]
        pts = _route_er_orthogonal(p0, p1, leg["e_side"], leg["r_side"], other_boxes + attr_boxes)
        routed_er_pts.append(pts)

    # Relax any attribute ovals clear of sibling ovals, fixed boxes, AND exact orthogonal E<->R segments!
    if attr_nodes:
        rel_segs: list[tuple[tuple[float, float], tuple[float, float], str, str]] = []
        for leg, pts in zip(er_legs, routed_er_pts):
            for i in range(len(pts) - 1):
                rel_segs.append((pts[i], pts[i + 1], leg["eid"], leg["rid"]))
        _relax_attribute_overlaps(attr_nodes, fixed_nodes, parent_by_attr, edge_segments=rel_segs)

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

    # 6. Build glued undirected connectors
    edges: list[EdgeConnector] = []
    all_node_boxes = [(n.left, n.top, n.right, n.bottom) for n in all_nodes]
    placed_cards: list[tuple[float, float, float, float]] = []

    for leg_idx, leg in enumerate(er_legs):
        eid, rid = leg["eid"], leg["rid"]
        enode, rnode = nodes_by_uid[eid], nodes_by_uid[rid]
        ecp = cp_assign[(leg_idx, eid)]
        rcp = cp_assign[(leg_idx, rid)]
        pts = routed_er_pts[leg_idx]
        card = leg["card"]
        card_pos = (
            _place_cardinality_label(pts, card, all_node_boxes, placed_cards, leg_idx)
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
                stroke="#334155",
                stroke_width=1.7,
                font_size=10.5,
            )
        )
        next_id += 1

    # 5b. Parent <-> Attribute straight radial spokes
    for p_uid, a_uid in attr_links:
        pnode = nodes_by_uid[p_uid]
        anode = nodes_by_uid[a_uid]
        pcp = _closest_cpoint(pnode, anode.x, anode.y)
        acp = _closest_cpoint(anode, pnode.x, pnode.y)
        edges.append(
            EdgeConnector(
                edraw_id=next_id,
                from_uid=p_uid,
                to_uid=a_uid,
                from_shape_id=pnode.edraw_id,
                to_shape_id=anode.edraw_id,
                from_cp_id=pcp,
                to_cp_id=acp,
                points=[pnode.cpoint_world(pcp), anode.cpoint_world(acp)],
                style="straight",
                end_arrow=False,
                begin_arrow=False,
                stroke="#64748B",
                stroke_width=1.4,
            )
        )
        next_id += 1

    # 6. Page dimensions & centered title (tight margins)
    max_x = max(
        [n.right for n in all_nodes] + [p[0] for e in edges for p in e.points] + [b[2] for b in placed_cards],
        default=720.0,
    )
    max_y = max(
        [n.bottom for n in all_nodes] + [p[1] for e in edges for p in e.points] + [b[3] for b in placed_cards],
        default=420.0,
    )
    page_w = max(720.0, max_x + 32.0)
    page_h = max(360.0, max_y + 32.0)

    if title:
        all_nodes.append(
            NodeShape(
                uid="__title__", edraw_id=next_id, kind="label",
                x=page_w * 0.5, y=30.0,
                width=max(420.0, estimate_text_width(title, 15.5) + 40.0),
                height=34.0, label=title, bold=True, font_size=15.5,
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
