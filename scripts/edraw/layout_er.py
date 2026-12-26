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
    w = max(112.0, min(190.0, estimate_text_width(name, 11.0) + 38.0))
    return (w, 52.0)


def _size_rel(name: str) -> tuple[float, float]:
    w = max(112.0, min(180.0, estimate_text_width(name, 10.5) * 1.42 + 44.0))
    return (w, 66.0)


def _size_attr(name: str) -> tuple[float, float]:
    w = max(84.0, min(168.0, estimate_text_width(name, 9.5) + 34.0))
    return (w, 40.0)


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


def _largest_free_arc(occupied: list[float], prefer_angle: float) -> tuple[float, float]:
    """Return (start_angle, span) of a clean angular fan well clear of incident edges."""
    if not occupied:
        return (prefer_angle - math.radians(75), math.radians(150))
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
    # Keep at least 38 degrees clear of every incident relationship edge, and cap total fan to 160 deg
    min_clear = min(math.radians(42), span * 0.24)
    usable = max(math.radians(24), span - 2.0 * min_clear)
    max_fan = math.radians(160)
    if usable > max_fan:
        # Center the 160-deg fan around the midpoint of the free gap (facing outward)
        mid = start + span * 0.5
        return (mid - max_fan * 0.5, max_fan)
    return (start + min_clear, usable)


def _place_skeleton_grid(
    ent_ids: list[str],
    rel_ids: list[str],
    rel_ends: dict[str, list[str]],
    has_attrs: bool,
) -> dict[str, tuple[float, float]]:
    """Place Entities and Relationships on a clean, low-crossing 2D grid."""
    # Build bipartite adjacency between entities and relationships
    adj: dict[str, list[str]] = defaultdict(list)
    for rid in rel_ids:
        for eid in rel_ends[rid]:
            if eid not in adj[rid]:
                adj[rid].append(eid)
            if rid not in adj[eid]:
                adj[eid].append(rid)

    all_ids = ent_ids + rel_ids
    occupied: dict[tuple[int, int], str] = {}
    grid_pos: dict[str, tuple[int, int]] = {}

    def _put(uid: str, gx: int, gy: int) -> None:
        grid_pos[uid] = (gx, gy)
        occupied[(gx, gy)] = uid

    def _find_free_near(tx: int, ty: int, pref_dirs: list[tuple[int, int]]) -> tuple[int, int]:
        for dx, dy in pref_dirs:
            if (tx + dx, ty + dy) not in occupied:
                return (tx + dx, ty + dy)
        # Expanding Manhattan ring search
        for r in range(1, 14):
            for dx in range(-r, r + 1):
                for dy in (-r + abs(dx), r - abs(dx)):
                    if (tx + dx, ty + dy) not in occupied:
                        return (tx + dx, ty + dy)
        return (tx, ty + 10)

    # Sort entities by degree descending so central hub entities anchor cleanly
    ordered_ents = sorted(ent_ids, key=lambda e: (-len(adj[e]), ent_ids.index(e)))
    comp_offset_y = 0

    for root in ordered_ents:
        if root in grid_pos:
            continue
        _put(root, 0, comp_offset_y)
        q = deque([root])
        while q:
            u = q.popleft()
            ux, uy = grid_pos[u]
            is_ent = u in set(ent_ids)
            neighbors = [v for v in adj[u] if v not in grid_pos]
            if is_ent:
                # Entity -> place its unplaced relationships to right, down, left, up
                dirs = [(1, 0), (0, 1), (-1, 0), (0, -1), (1, 1), (-1, 1), (1, -1), (-1, -1)]
                for nb in neighbors:
                    px, py = _find_free_near(ux, uy, dirs)
                    _put(nb, px, py)
                    q.append(nb)
            else:
                # Relationship -> continue outward from the already-placed parent entity!
                placed_parents = [p for p in adj[u] if p in grid_pos]
                if placed_parents:
                    px0, py0 = grid_pos[placed_parents[0]]
                    step_x = max(-1, min(1, ux - px0))
                    step_y = max(-1, min(1, uy - py0))
                    if step_x != 0 and step_y == 0:
                        dirs = [(step_x, 0), (0, 1), (0, -1), (step_x, 1), (step_x, -1)]
                    elif step_y != 0 and step_x == 0:
                        dirs = [(0, step_y), (1, 0), (-1, 0), (1, step_y), (-1, step_y)]
                    else:
                        dirs = [(1, 0), (0, 1), (-1, 0), (0, -1)]
                else:
                    dirs = [(1, 0), (0, 1), (-1, 0), (0, -1)]
                for nb in neighbors:
                    px, py = _find_free_near(ux, uy, dirs)
                    _put(nb, px, py)
                    q.append(nb)

        # Advance offset for any disconnected component
        comp_offset_y = max(y for _, y in grid_pos.values()) + 2

    # Place any isolated relationships (unlikely, but defensive)
    for rid in rel_ids:
        if rid not in grid_pos:
            px, py = _find_free_near(0, comp_offset_y, [(0, 0), (1, 0)])
            _put(rid, px, py)

    # Convert grid coords to Edraw units
    step_x = 270.0 if has_attrs else 210.0
    step_y = 240.0 if has_attrs else 165.0
    coords: dict[str, tuple[float, float]] = {}
    for uid in all_ids:
        gx, gy = grid_pos[uid]
        coords[uid] = (gx * step_x, gy * step_y)
    return coords


def _relax_attribute_overlaps(
    attr_nodes: list[NodeShape],
    fixed_nodes: list[NodeShape],
    parent_by_attr: dict[str, NodeShape],
    iterations: int = 36,
) -> None:
    """Push overlapping attribute ovals apart while keeping them close to their parent."""
    pad_x, pad_y = 14.0, 12.0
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
                ox = (a.width + fx.width) * 0.5 + 18.0 - abs(a.x - fx.x)
                oy = (a.height + fx.height) * 0.5 + 16.0 - abs(a.y - fx.y)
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
        if not moved:
            break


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

    # 1. Place entity & relationship skeleton
    skeleton = _place_skeleton_grid(ent_ids, rel_ids, rel_ends_ids, has_any_attrs)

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
            fill=_FILL_ENTITY, stroke=_STROKE_DARK, stroke_width=1.5,
            double_border=bool(e.get("weak", False)), bold=True, font_size=11.0,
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
            fill=_FILL_REL, stroke=_STROKE_DARK, stroke_width=1.5,
            double_border=bool(r.get("identifying", False)), bold=False, font_size=10.5,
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
        start_a, span = _largest_free_arc(incident_angles[parent_uid], out_ang)
        n_a = len(attrs)
        # Scale radius gracefully when an entity has many attributes
        rx_dist = max(parent.width * 0.5 + 88.0, 118.0 + max(0, n_a - 3) * 14.0)
        ry_dist = max(parent.height * 0.5 + 78.0, 96.0 + max(0, n_a - 3) * 12.0)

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
            ax = float(a["x"]) if a.get("x") is not None else parent.x + math.cos(ang) * rx_dist
            ay = float(a["y"]) if a.get("y") is not None else parent.y + math.sin(ang) * ry_dist
            auid = f"{parent_uid}__attr_{i}"
            anode = NodeShape(
                uid=auid, edraw_id=next_id, kind="er_attribute",
                x=ax, y=ay, width=aw, height=ah, label=aname,
                fill=_FILL_ATTR_PK if pk else _FILL_ATTR,
                stroke=_STROKE_DARK, stroke_width=1.35,
                dashed=derived, double_border=multivalued,
                underline=pk, bold=pk, font_size=9.5,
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

    # 3. Relax any attribute overlaps cleanly
    if attr_nodes:
        _relax_attribute_overlaps(attr_nodes, fixed_nodes, parent_by_attr)

    # 4. Normalize coordinates into positive canvas with top title space
    all_nodes = fixed_nodes + attr_nodes
    min_x = min((n.left for n in all_nodes), default=0.0)
    min_y = min((n.top for n in all_nodes), default=0.0)
    top_margin = 90.0 if title else 56.0
    left_margin = 64.0
    shift_x = left_margin - min_x
    shift_y = top_margin - min_y
    for n in all_nodes:
        n.x += shift_x
        n.y += shift_y

    # 5. Build glued undirected connectors (straight Lines matching Chen ERD.edt)
    edges: list[EdgeConnector] = []

    # 5a. Entity <-> Relationship legs with cardinality labels
    for idx, r in enumerate(relationships, start=1):
        rid = str(r.get("id", f"R{idx}")).strip()
        rnode = nodes_by_uid[rid]
        ends = list(r.get("ends", []))
        # Track duplicate entity legs (for self-relationships like Employee-Manages-Employee)
        seen_e: dict[str, int] = defaultdict(int)
        for end in ends:
            eid = str(end.get("entity", "")).strip()
            if eid not in nodes_by_uid:
                continue
            enode = nodes_by_uid[eid]
            card = str(end.get("card", "")).strip()
            role = str(end.get("role", "")).strip()
            dup_i = seen_e[eid]
            seen_e[eid] += 1

            # Pick closest CPoints (stagger on self-relationship)
            if dup_i == 0:
                ecp = _closest_cpoint(enode, rnode.x, rnode.y)
                rcp = _closest_cpoint(rnode, enode.x, enode.y)
            else:
                ecp = 5 if len(enode.cpoints) >= 12 else 1
                rcp = 1 if _closest_cpoint(rnode, enode.x, enode.y) != 1 else 3

            p0 = enode.cpoint_world(ecp)
            p1 = rnode.cpoint_world(rcp)
            # Place cardinality label clearly near the entity leg (or middle if short)
            edges.append(
                EdgeConnector(
                    edraw_id=next_id,
                    from_uid=eid,
                    to_uid=rid,
                    from_shape_id=enode.edraw_id,
                    to_shape_id=rnode.edraw_id,
                    from_cp_id=ecp,
                    to_cp_id=rcp,
                    points=[p0, p1],
                    style="straight",
                    label=role,
                    begin_label=card,
                    end_arrow=False,
                    begin_arrow=False,
                    stroke="#334155",
                    stroke_width=1.35,
                    font_size=10.0,
                )
            )
            next_id += 1

    # 5b. Parent <-> Attribute straight lines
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
                stroke_width=1.15,
            )
        )
        next_id += 1

    # 6. Page dimensions & centered title
    max_x = max((n.right for n in all_nodes), default=800.0)
    max_y = max((n.bottom for n in all_nodes), default=540.0)
    page_w = max(840.0, max_x + 64.0)
    page_h = max(480.0, max_y + 56.0)

    if title:
        all_nodes.append(
            NodeShape(
                uid="__title__", edraw_id=next_id, kind="label",
                x=page_w * 0.5, y=38.0,
                width=max(420.0, estimate_text_width(title, 14.0) + 40.0),
                height=34.0, label=title, bold=True, font_size=14.0,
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
