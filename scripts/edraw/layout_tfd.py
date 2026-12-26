"""TFD (业务流程图 / Transaction Flow Diagram) validator, swimlane layout, and router.

Follows official NWAFU DB practicum conventions (requirements-analysis-guide.md &
practicum-videos.md):
- Role/department swimlanes (optional horizontal bands with left header strip)
  OR classic circle actor symbols (业务处理单位/人员)
- Standalone rectangular action boxes (独立矩形操作框 — 领料 example style)
  rather than stuffing verb prose onto arrows
- Document/form/report symbols (波浪底单据/报表, optional copies=1..3 for 一式多联)
- Ledger/archive symbols (右敞口台账/数据文件存档)
- Card symbols (左上切角收集/统计数据卡片)
- Decision/inspection diamonds (条件/检验分支，箭头仅标简短条件如 合格/不合格、是/否)
"""

from __future__ import annotations

from collections import defaultdict, deque
from typing import Any

from model import (
    DiagramPage,
    EdgeConnector,
    NodeShape,
    ShapeKind,
    build_standard_cpoints,
    estimate_text_width,
)

# Print-safe, high-contrast academic palette matching DFD/ER style
_FILL_ACTION = "#EFF6FF"
_FILL_DECISION = "#FEF3C7"
_FILL_DOCUMENT = "#FFFFFF"
_FILL_LEDGER = "#FFFBEB"
_FILL_CARD = "#F0FDF4"
_FILL_ACTOR = "#F1F5F9"
_LANE_FILLS = ("#F8FAFC", "#FFFFFF")
_STROKE_DARK = "#1E293B"
_STROKE_LANE = "#94A3B8"

_TYPE_TO_KIND: dict[str, ShapeKind] = {
    "action": "tfd_action",
    "process": "tfd_action",
    "step": "tfd_action",
    "actor": "tfd_actor",
    "role": "tfd_actor",
    "unit": "tfd_actor",
    "department": "tfd_actor",
    "decision": "tfd_decision",
    "check": "tfd_decision",
    "branch": "tfd_decision",
    "document": "tfd_document",
    "form": "tfd_document",
    "report": "tfd_document",
    "doc": "tfd_document",
    "ledger": "tfd_ledger",
    "archive": "tfd_ledger",
    "store": "tfd_ledger",
    "file": "tfd_ledger",
    "card": "tfd_card",
    "stat": "tfd_card",
    "stats": "tfd_card",
}

_KIND_FILL: dict[ShapeKind, str] = {
    "tfd_action": _FILL_ACTION,
    "tfd_decision": _FILL_DECISION,
    "tfd_document": _FILL_DOCUMENT,
    "tfd_ledger": _FILL_LEDGER,
    "tfd_card": _FILL_CARD,
    "tfd_actor": _FILL_ACTOR,
}


def _wrap_cjk_label(text: str, max_chars_per_line: int = 7) -> str:
    if "\n" in text or len(text) <= max_chars_per_line:
        return text
    # Wrap cleanly around the middle for balanced 2-line CJK labels
    mid = (len(text) + 1) // 2
    return text[:mid] + "\n" + text[mid:]


def _size_tfd_node(kind: ShapeKind, code: str, name: str, copies: int = 1) -> tuple[float, float]:
    tw = estimate_text_width(name, 10.0)
    lines = max(1, len(name.splitlines()))
    if kind == "tfd_action":
        w = max(108.0, min(196.0, tw + 30.0))
        h = max(46.0, 32.0 + lines * 15.0 + (14.0 if code else 0.0))
        return (w, h)
    if kind == "tfd_decision":
        w = max(110.0, min(180.0, tw * 1.40 + 44.0))
        h = max(62.0, 40.0 + lines * 20.0)
        return (w, h)
    if kind == "tfd_document":
        w = max(104.0, min(186.0, tw + 30.0))
        h = max(52.0, 38.0 + lines * 15.0)
        # Slightly reserve space internally (copy stack drawn just outside top-right)
        return (w, h)
    if kind == "tfd_ledger":
        id_w = 30.0 if code else 12.0
        w = max(114.0, min(200.0, id_w + tw + 26.0))
        h = max(42.0, 28.0 + lines * 15.0)
        return (w, h)
    if kind == "tfd_card":
        w = max(108.0, min(186.0, tw + 36.0))
        h = max(46.0, 30.0 + lines * 15.0)
        return (w, h)
    if kind == "tfd_actor":
        d = max(68.0, min(108.0, tw + 26.0))
        return (d, d)
    return (112.0, 46.0)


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
    if abs(x0 - x1) < 1e-3:
        ymin, ymax = min(y0, y1), max(y0, y1)
        return (l < x0 < r) and (ymax > t and ymin < b)
    if abs(y0 - y1) < 1e-3:
        xmin, xmax = min(x0, x1), max(x0, x1)
        return (t < y0 < b) and (xmax > l and xmin < r)
    return False


def _remove_collinear(pts: list[tuple[float, float]]) -> list[tuple[float, float]]:
    if len(pts) <= 2:
        return pts
    out = [pts[0]]
    for i in range(1, len(pts) - 1):
        ax, ay = out[-1]
        bx, by = pts[i]
        cx, cy = pts[i + 1]
        if abs(bx - ax) < 1e-3 and abs(by - ay) < 1e-3:
            continue
        same_x = abs(ax - bx) < 1e-3 and abs(bx - cx) < 1e-3
        same_y = abs(ay - by) < 1e-3 and abs(by - cy) < 1e-3
        if same_x or same_y:
            continue
        out.append((bx, by))
    if abs(pts[-1][0] - out[-1][0]) >= 1e-3 or abs(pts[-1][1] - out[-1][1]) >= 1e-3:
        out.append(pts[-1])
    return out


def _compute_columns(
    node_ids: list[str],
    kinds: dict[str, ShapeKind],
    flows: list[dict[str, Any]],
    explicit_cols: dict[str, int],
) -> dict[str, int]:
    """Assign left-to-right topological columns with cycle handling and smart leaf pulling."""
    node_set = set(node_ids)
    adj: dict[str, list[str]] = defaultdict(list)
    radj: dict[str, list[str]] = defaultdict(list)
    for f in flows:
        u = str(f.get("from", "")).strip()
        v = str(f.get("to", "")).strip()
        if u in node_set and v in node_set and u != v:
            adj[u].append(v)
            radj[v].append(u)

    # Break cycles via DFS back-edge detection (respect spec order for determinism)
    state: dict[str, int] = {}  # 0=unvisited, 1=active, 2=done
    dag_adj: dict[str, list[str]] = defaultdict(list)
    indeg: dict[str, int] = {u: 0 for u in node_ids}

    def _dfs(u: str) -> None:
        state[u] = 1
        for v in adj[u]:
            sv = state.get(v, 0)
            if sv == 1:
                continue  # back-edge
            dag_adj[u].append(v)
            indeg[v] += 1
            if sv == 0:
                _dfs(v)
        state[u] = 2

    for u in node_ids:
        if state.get(u, 0) == 0:
            _dfs(u)

    # Longest-path topological column
    cols: dict[str, int] = {u: 0 for u in node_ids}
    q = deque([u for u in node_ids if indeg[u] == 0])
    while q:
        u = q.popleft()
        base_c = explicit_cols.get(u, cols[u])
        cols[u] = base_c
        for v in dag_adj[u]:
            if v not in explicit_cols:
                cols[v] = max(cols[v], base_c + 1)
            indeg[v] -= 1
            if indeg[v] == 0:
                q.append(v)

    for u, c in explicit_cols.items():
        if u in cols:
            cols[u] = c

    # Pull read-only helper nodes (ledger/card/document with in_deg==0, out_deg==1)
    # close to their consumer so they sit right beside the action that reads them.
    for u in node_ids:
        if u in explicit_cols:
            continue
        if kinds[u] in ("tfd_ledger", "tfd_card", "tfd_document"):
            if len(radj[u]) == 0 and len(adj[u]) == 1:
                consumer = adj[u][0]
                cols[u] = cols[consumer]

    # Normalize to start at 0
    if cols:
        min_c = min(cols.values())
        if min_c != 0:
            cols = {u: c - min_c for u, c in cols.items()}
    return cols


def _pick_side_port(node: NodeShape, side: str, slot: int) -> int:
    has_12 = len(node.cpoints) >= 12
    if side == "right":
        if has_12 and slot < 0:
            return 7
        if has_12 and slot > 0:
            return 8
        return 2
    if side == "left":
        if has_12 and slot < 0:
            return 11
        if has_12 and slot > 0:
            return 12
        return 4
    if side == "top":
        if has_12 and slot < 0:
            return 5
        if has_12 and slot > 0:
            return 6
        return 1
    if has_12 and slot < 0:
        return 9
    if has_12 and slot > 0:
        return 10
    return 3


def _choose_tfd_ports_and_route(
    src: NodeShape,
    dst: NodeShape,
    pair_idx: int,
    pair_total: int,
    obstacles: list[NodeShape],
    lane_offset: float,
    same_lane: bool,
) -> tuple[int, int, list[tuple[float, float]]]:
    dx = dst.x - src.x
    dy = dst.y - src.y

    slot = 0
    if pair_total == 2:
        slot = -1 if pair_idx == 0 else 1
    elif pair_total >= 3:
        slot = (-1, 0, 1)[pair_idx % 3]

    other_boxes = [
        (n.left - 14.0, n.top - 14.0, n.right + 14.0, n.bottom + 14.0)
        for n in obstacles
        if n.uid not in (src.uid, dst.uid) and n.kind not in ("tfd_lane", "dfd_boundary", "label")
    ]

    # Same-column or strongly vertical jump (e.g., cross-lane handoff or ledger read/write)
    is_vertical_primary = (abs(dx) < max(src.width, dst.width) * 0.45 and abs(dy) > 20.0)
    is_back_edge = dx < -src.width * 0.5

    if is_vertical_primary:
        src_side, dst_side = ("bottom", "top") if dy >= 0 else ("top", "bottom")
    elif src.kind == "tfd_decision" and not is_back_edge and abs(dy) > src.height * 0.55:
        # Fan decision branches out from separate diamond vertices (top/bottom + right)
        src_side = "bottom" if dy > 0 else "top"
        dst_side = "left" if dx > 0 else "right"
    elif is_back_edge:
        # Route return/rework branches cleanly via bottom (or top) detour
        if same_lane or abs(dy) < 20.0:
            src_side = "bottom"
            dst_side = "bottom"
        else:
            src_side = "bottom" if dy > 0 else "top"
            dst_side = "top" if dy > 0 else "bottom"
    elif same_lane or abs(dx) >= abs(dy) * 0.72:
        src_side, dst_side = ("right", "left") if dx >= 0 else ("left", "right")
    else:
        src_side, dst_side = ("bottom", "top") if dy >= 0 else ("top", "bottom")

    from_cp = _pick_side_port(src, src_side, slot)
    to_cp = _pick_side_port(dst, dst_side, slot)
    bx, by = src.cpoint_world(from_cp)
    ex, ey = dst.cpoint_world(to_cp)

    def _hits_any(pts: list[tuple[float, float]]) -> bool:
        return any(
            _segment_hits_box(pts[i], pts[i + 1], ob)
            for i in range(len(pts) - 1)
            for ob in other_boxes
        )

    if is_back_edge and src_side == dst_side:
        # Clean U-shaped loop below (or above) all boxes between src and dst
        x_lo, x_hi = min(src.left, dst.left), max(src.right, dst.right)
        between = [ob for ob in other_boxes if ob[2] > x_lo and ob[0] < x_hi]
        base_y = max([src.bottom, dst.bottom] + [ob[3] for ob in between if ob[1] < max(src.bottom, dst.bottom) + 40.0])
        detour_y = base_y + 22.0 + abs(lane_offset) * 0.6 + pair_idx * 16.0
        pts = _remove_collinear([(bx, by), (bx, detour_y), (ex, detour_y), (ex, ey)])
        return (from_cp, to_cp, pts)

    if src_side in ("top", "bottom") and dst_side in ("left", "right"):
        # Crisp 1-bend L-route from diamond top/bottom vertex into target side
        cand_l = _remove_collinear([(bx, by), (bx, ey), (ex, ey)])
        if not _hits_any(cand_l):
            return (from_cp, to_cp, cand_l)
        mid_x = (bx + ex) * 0.5 + lane_offset
        cand_z = _remove_collinear([(bx, by), (bx, ey), (mid_x, ey), (ex, ey)])
        return (from_cp, to_cp, cand_z)

    if src_side in ("left", "right") and dst_side in ("left", "right"):
        if abs(by - ey) < 2.0 and not _hits_any([(bx, by), (ex, ey)]):
            return (from_cp, to_cp, [(bx, by), (ex, ey)])
        gap_l = min(src.right, dst.right) + 16.0
        gap_r = max(src.left, dst.left) - 16.0
        if gap_r > gap_l + 6.0:
            mid_x = max(gap_l, min(gap_r, (bx + ex) * 0.5 + lane_offset))
        else:
            mid_x = (bx + ex) * 0.5 + lane_offset
        cand = _remove_collinear([(bx, by), (mid_x, by), (mid_x, ey), (ex, ey)])
        if not _hits_any(cand):
            return (from_cp, to_cp, cand)

        # Fallback: exit cleanly right/left and go around between-boxes
        stub = 20.0 if src_side == "right" else -20.0
        estub = -20.0 if dst_side == "left" else 20.0
        x_lo, x_hi = min(bx, ex), max(bx, ex)
        between = [
            ob for ob in other_boxes
            if ob[2] > x_lo + 4.0 and ob[0] < x_hi - 4.0
            and ob[3] > min(by, ey) - 30.0 and ob[1] < max(by, ey) + 30.0
        ]
        if between:
            top_y = min(ob[1] for ob in between) - 18.0 - abs(lane_offset) * 0.5
            bot_y = max(ob[3] for ob in between) + 18.0 + abs(lane_offset) * 0.5
            avg_y = (by + ey) * 0.5
            mid_y = top_y if abs(top_y - avg_y) <= abs(bot_y - avg_y) else bot_y
            detour = _remove_collinear([(bx, by), (bx + stub, by), (bx + stub, mid_y), (ex + estub, mid_y), (ex + estub, ey), (ex, ey)])
            if not _hits_any(detour):
                return (from_cp, to_cp, detour)
        # Try switching to bottom/top L-shape if vertical detour avoids boxes
        if abs(dx) > 10.0 and abs(dy) > 10.0:
            v_src = "bottom" if dy > 0 else "top"
            v_dst = "top" if dy > 0 else "bottom"
            f_cp2 = _pick_side_port(src, v_src, slot)
            t_cp2 = _pick_side_port(dst, v_dst, slot)
            bx2, by2 = src.cpoint_world(f_cp2)
            ex2, ey2 = dst.cpoint_world(t_cp2)
            mid_y2 = (by2 + ey2) * 0.5 + lane_offset
            cand2 = _remove_collinear([(bx2, by2), (bx2, mid_y2), (ex2, mid_y2), (ex2, ey2)])
            if not _hits_any(cand2):
                return (f_cp2, t_cp2, cand2)
        return (from_cp, to_cp, cand)

    # Vertical primary route (top/bottom)
    if abs(bx - ex) < 2.0 and not _hits_any([(bx, by), (ex, ey)]):
        return (from_cp, to_cp, [(bx, by), (ex, ey)])
    mid_y = (by + ey) * 0.5 + lane_offset
    cand = _remove_collinear([(bx, by), (bx, mid_y), (ex, mid_y), (ex, ey)])
    if not _hits_any(cand):
        return (from_cp, to_cp, cand)

    # Try L-bend with stub before turning sideways
    stub_y = 20.0 if src_side == "bottom" else -20.0
    l_cand = _remove_collinear([(bx, by), (bx, by + stub_y), (ex, by + stub_y), (ex, ey)])
    if not _hits_any(l_cand):
        return (from_cp, to_cp, l_cand)

    # Detour horizontally around blockers
    blockers = [
        ob for ob in other_boxes
        if any(_segment_hits_box(cand[i], cand[i + 1], ob) for i in range(len(cand) - 1))
    ]
    if blockers:
        min_l = min(ob[0] for ob in blockers) - 22.0 - abs(lane_offset) * 0.4
        max_r = max(ob[2] for ob in blockers) + 22.0 + abs(lane_offset) * 0.4
        mid_x = min_l if abs(min_l - (bx + ex) * 0.5) <= abs(max_r - (bx + ex) * 0.5) else max_r
        estub_y = -20.0 if dst_side == "top" else 20.0
        detour = _remove_collinear([(bx, by), (bx, by + stub_y), (mid_x, by + stub_y), (mid_x, ey + estub_y), (ex, ey + estub_y), (ex, ey)])
        return (from_cp, to_cp, detour)
    return (from_cp, to_cp, cand)


def _place_tfd_label(
    pts: list[tuple[float, float]],
    label: str,
    node_boxes: list[tuple[float, float, float, float]],
    placed_labels: list[tuple[float, float, float, float]],
    pair_idx: int,
) -> tuple[float, float]:
    lw = max(32.0, estimate_text_width(label, 9.0) + 10.0)
    lh = 18.0

    segs: list[tuple[float, tuple[float, float], tuple[float, float]]] = []
    for i in range(len(pts) - 1):
        a, b = pts[i], pts[i + 1]
        length = abs(b[0] - a[0]) + abs(b[1] - a[1])
        is_horiz = abs(b[1] - a[1]) < 1.5
        segs.append((length * (1.25 if is_horiz else 1.0), a, b))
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
                    candidates.append((mx, my + sgn * 12.0))
                candidates.append((mx, my))
            else:
                for sgn in sign_order:
                    candidates.append((mx + sgn * (lw * 0.5 + 8.0), my))
                candidates.append((mx, my))

    for cx, cy in candidates:
        box = (cx - lw * 0.5, cy - lh * 0.5, cx + lw * 0.5, cy + lh * 0.5)
        if any(_rect_intersects(box, nb, pad=8.0) for nb in node_boxes):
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
            sum(6 for nb in node_boxes if _rect_intersects(box, nb, pad=2.0))
            + sum(3 for lb in placed_labels if _rect_intersects(box, lb, pad=2.0))
        )
        if cost < best_cost:
            best_cost = cost
            best = (cx, cy)
    placed_labels.append((best[0] - lw * 0.5, best[1] - lh * 0.5, best[0] + lw * 0.5, best[1] + lh * 0.5))
    return best


def build_tfd_page(spec: dict[str, Any], *, id_start: int = 1000) -> DiagramPage:
    """Validate and lay out a TFD (业务流程图) specification into a DiagramPage."""
    title = str(spec.get("title", "")).strip()
    page_name = str(spec.get("page_name", "TFD")).strip() or "TFD"

    roles_raw = list(spec.get("roles", spec.get("lanes", [])))
    nodes_raw = list(spec.get("nodes", []))
    flows_raw = list(spec.get("flows", spec.get("edges", [])))

    warnings: list[str] = []
    errors: list[str] = []

    # 1. Validate roles / swimlanes
    role_ids: list[str] = []
    role_names: dict[str, str] = {}
    for r in roles_raw:
        rid = str(r.get("id", "")).strip()
        rname = str(r.get("name", rid)).strip()
        if not rid:
            errors.append(f"TFD role/lane missing 'id': {r}")
            continue
        if rid in role_names:
            errors.append(f"Duplicate TFD role id '{rid}'")
            continue
        role_ids.append(rid)
        role_names[rid] = rname
    use_lanes = len(role_ids) > 0

    # 2. Validate nodes
    node_ids: list[str] = []
    kinds: dict[str, ShapeKind] = {}
    node_meta: dict[str, dict[str, Any]] = {}
    node_role: dict[str, str] = {}
    explicit_cols: dict[str, int] = {}
    action_count = 0

    for item in nodes_raw:
        uid = str(item.get("id", "")).strip()
        if not uid:
            errors.append(f"TFD node missing 'id': {item}")
            continue
        if uid in kinds:
            errors.append(f"Duplicate TFD node id '{uid}'")
            continue
        raw_type = str(item.get("type", "action")).strip().lower()
        kind = _TYPE_TO_KIND.get(raw_type)
        if kind is None:
            errors.append(
                f"TFD node '{uid}' has unsupported type '{raw_type}'. "
                f"Use one of: action, decision, document, ledger, card, actor."
            )
            continue
        if kind == "tfd_action":
            action_count += 1

        role = str(item.get("role", item.get("lane", ""))).strip()
        if use_lanes:
            if not role:
                role = "__unassigned__"
                warnings.append(f"TFD node '{uid}' has no 'role' while swimlanes are enabled; placed in fallback lane.")
            elif role not in role_names:
                errors.append(f"TFD node '{uid}' references unknown role '{role}'.")
                continue

        node_ids.append(uid)
        kinds[uid] = kind
        node_meta[uid] = item
        node_role[uid] = role
        if "col" in item and item["col"] is not None:
            explicit_cols[uid] = int(item["col"])

    if use_lanes and any(r == "__unassigned__" for r in node_role.values()):
        role_ids.append("__unassigned__")
        role_names["__unassigned__"] = "其他"

    if nodes_raw and action_count == 0:
        warnings.append(
            "TFD contains no standalone 'action' boxes; NWAFU recommends rectangular action boxes "
            "(独立矩形操作框) for business operations."
        )

    # 3. Validate flows
    valid_flows: list[dict[str, Any]] = []
    node_set = set(node_ids)
    for idx, f in enumerate(flows_raw, start=1):
        u = str(f.get("from", "")).strip()
        v = str(f.get("to", "")).strip()
        if u not in node_set:
            errors.append(f"TFD flow #{idx} references unknown source '{u}'")
            continue
        if v not in node_set:
            errors.append(f"TFD flow #{idx} references unknown target '{v}'")
            continue
        lbl = str(f.get("label", "")).strip()
        if len(lbl) > 14:
            warnings.append(
                f"TFD flow #{idx} ({u}->{v}) has a long label ({len(lbl)} chars: '{lbl}'). "
                "Prefer standalone rectangular action boxes over prose on arrows."
            )
        valid_flows.append(f)

    # 4. Create NodeShape objects with accurate sizes
    next_id = id_start
    nodes_by_uid: dict[str, NodeShape] = {}
    for uid in node_ids:
        item = node_meta[uid]
        kind = kinds[uid]
        name = str(item.get("name", item.get("label", uid))).strip()
        code = str(item.get("code", "")).strip()
        copies = max(1, min(3, int(item.get("copies", 1)))) if kind == "tfd_document" else 1
        w, h = _size_tfd_node(kind, code, name, copies=copies)
        cpoints = build_standard_cpoints(w, h, kind)
        nodes_by_uid[uid] = NodeShape(
            uid=uid,
            edraw_id=next_id,
            kind=kind,
            x=0.0,
            y=0.0,
            width=w,
            height=h,
            label=name,
            code=code,
            fill=_KIND_FILL.get(kind, "#FFFFFF"),
            stroke=_STROKE_DARK,
            stroke_width=1.35,
            bold=(kind == "tfd_actor"),
            font_size=10.0,
            header_ratio=0.26,
            copies=copies,
            cpoints=cpoints,
        )
        next_id += 1

    # 5. Compute column grid & lay out nodes (swimlane or free-flow)
    cols = _compute_columns(node_ids, kinds, valid_flows, explicit_cols)
    max_col = max(cols.values(), default=0)

    col_gap = 64.0
    row_gap = 28.0
    lane_pad_y = 28.0
    lane_pad_x = 34.0
    if use_lanes:
        max_role_tw = max(
            (estimate_text_width(role_names[rid], 10.5) for rid in role_ids),
            default=60.0,
        )
        # Keep up to 6 CJK chars (e.g., "设备维修人员") cleanly on one line
        header_w = max(120.0, min(160.0, max_role_tw + 30.0))
    else:
        header_w = 0.0

    # Column widths based on widest node in each column (plus small reserve for doc copy offsets)
    col_widths: list[float] = []
    for c in range(max_col + 1):
        in_c = [nodes_by_uid[u] for u in node_ids if cols[u] == c]
        cw = max((n.width + (n.copies - 1) * 5.0 for n in in_c), default=112.0)
        col_widths.append(max(112.0, cw))

    col_centers: list[float] = []
    cursor_x = header_w + lane_pad_x
    for cw in col_widths:
        col_centers.append(cursor_x + cw * 0.5)
        cursor_x += cw + col_gap
    content_right = cursor_x - col_gap + lane_pad_x

    lane_nodes: list[NodeShape] = []
    top_start = 82.0 if title else 42.0
    left_margin = 48.0

    if use_lanes:
        role_index = {rid: idx for idx, rid in enumerate(role_ids)}
        # Pre-compute average neighbor lane index to order stacked nodes cleanly
        # (e.g. a document heading UP to lane 0 sits above an action heading DOWN to lane 2)
        nbr_lane_avg: dict[str, float] = {}
        for uid in node_ids:
            my_idx = role_index.get(node_role[uid], 0)
            other_lanes: list[int] = []
            for f in valid_flows:
                fu = str(f.get("from", "")).strip()
                fv = str(f.get("to", "")).strip()
                if fu == uid and fv in node_role:
                    li = role_index.get(node_role[fv], my_idx)
                    if li != my_idx:
                        other_lanes.append(li)
                elif fv == uid and fu in node_role:
                    li = role_index.get(node_role[fu], my_idx)
                    if li != my_idx:
                        other_lanes.append(li)
            nbr_lane_avg[uid] = (sum(other_lanes) / len(other_lanes)) if other_lanes else float(my_idx)

        cursor_y = top_start
        for l_idx, rid in enumerate(role_ids):
            cell_buckets: dict[int, list[NodeShape]] = defaultdict(list)
            for uid in node_ids:
                if node_role[uid] == rid:
                    cell_buckets[cols[uid]].append(nodes_by_uid[uid])

            # Compute lane height from tallest column stack inside this lane
            max_stack_h = 68.0
            for ns in cell_buckets.values():
                # Prefer placing nodes bound for upper lanes near the top and lower lanes near the bottom;
                # break ties by keeping actions/decisions before attached docs/ledgers/cards.
                ns.sort(
                    key=lambda n: (
                        0 if nbr_lane_avg.get(n.uid, float(l_idx)) < l_idx - 0.1
                        else (2 if nbr_lane_avg.get(n.uid, float(l_idx)) > l_idx + 0.1 else 1),
                        0 if n.kind in ("tfd_actor", "tfd_action", "tfd_decision") else 1,
                    )
                )
                stack_h = sum(n.height + (n.copies - 1) * 4.0 for n in ns) + max(0, len(ns) - 1) * row_gap
                max_stack_h = max(max_stack_h, stack_h)

            lane_h = max_stack_h + lane_pad_y * 2.0
            lane_w = max(720.0, content_right)
            lane_cx = left_margin + lane_w * 0.5
            lane_cy = cursor_y + lane_h * 0.5

            lane_label = _wrap_cjk_label(role_names[rid], max_chars_per_line=6)
            lane_nodes.append(
                NodeShape(
                    uid=f"__lane_{rid}__",
                    edraw_id=next_id,
                    kind="tfd_lane",
                    x=lane_cx,
                    y=lane_cy,
                    width=lane_w,
                    height=lane_h,
                    label=lane_label,
                    fill=_LANE_FILLS[l_idx % 2],
                    stroke=_STROKE_LANE,
                    stroke_width=1.1,
                    bold=True,
                    font_size=10.5,
                    header_width=header_w,
                )
            )
            next_id += 1

            # Center each column stack vertically within the lane
            for c, ns in cell_buckets.items():
                stack_h = sum(n.height for n in ns) + max(0, len(ns) - 1) * row_gap
                ny = cursor_y + (lane_h - stack_h) * 0.5
                for n in ns:
                    n.x = left_margin + col_centers[c]
                    n.y = ny + n.height * 0.5
                    ny += n.height + row_gap

            cursor_y += lane_h
    else:
        # Free-flow layout (no swimlanes; keep main spine aligned, tuck ledgers cleanly below)
        col_buckets: dict[int, list[NodeShape]] = defaultdict(list)
        for uid in node_ids:
            col_buckets[cols[uid]].append(nodes_by_uid[uid])
        max_main_stack_h = 80.0
        for ns in col_buckets.values():
            ns.sort(key=lambda n: 1 if n.kind == "tfd_ledger" else 0)
            mains = [n for n in ns if n.kind != "tfd_ledger"]
            if mains:
                mh = sum(n.height for n in mains) + max(0, len(mains) - 1) * row_gap
                max_main_stack_h = max(max_main_stack_h, mh)
        spine_cy = top_start + 16.0 + max_main_stack_h * 0.5
        for c, ns in col_buckets.items():
            mains = [n for n in ns if n.kind != "tfd_ledger"]
            ledgers = [n for n in ns if n.kind == "tfd_ledger"]
            if mains:
                mh = sum(n.height for n in mains) + max(0, len(mains) - 1) * row_gap
                ny = spine_cy - mh * 0.5
                for n in mains:
                    n.x = left_margin + col_centers[c]
                    n.y = ny + n.height * 0.5
                    ny += n.height + row_gap
                ly = ny
                for n in ledgers:
                    n.x = left_margin + col_centers[c]
                    n.y = ly + n.height * 0.5
                    ly += n.height + row_gap
            else:
                lh = sum(n.height for n in ledgers) + max(0, len(ledgers) - 1) * row_gap
                ly = spine_cy - lh * 0.5
                for n in ledgers:
                    n.x = left_margin + col_centers[c]
                    n.y = ly + n.height * 0.5
                    ly += n.height + row_gap

    # Apply explicit x/y overrides if provided
    for uid in node_ids:
        item = node_meta[uid]
        if "x" in item and item["x"] is not None:
            nodes_by_uid[uid].x = float(item["x"])
        if "y" in item and item["y"] is not None:
            nodes_by_uid[uid].y = float(item["y"])

    # 6. Route connectors with orthogonal detour & collision-free labels
    pair_counts: dict[tuple[str, str], int] = defaultdict(int)
    for f in valid_flows:
        u = str(f.get("from", "")).strip()
        v = str(f.get("to", "")).strip()
        pair_counts[(min(u, v), max(u, v))] += 1

    pair_seen: dict[tuple[str, str], int] = defaultdict(int)
    channel_groups: dict[tuple[int, int], list[int]] = defaultdict(list)
    for idx, f in enumerate(valid_flows):
        u = str(f.get("from", "")).strip()
        v = str(f.get("to", "")).strip()
        nu, nv = nodes_by_uid[u], nodes_by_uid[v]
        if abs(nv.x - nu.x) >= abs(nv.y - nu.y) * 0.6:
            bucket = (int(min(nu.x, nv.x) // 130), int(max(nu.x, nv.x) // 130))
            channel_groups[bucket].append(idx)

    channel_lane: dict[int, float] = {}
    for idxs in channel_groups.values():
        m = len(idxs)
        if m > 1:
            step = min(20.0, 96.0 / max(1, m - 1))
            for k, f_idx in enumerate(idxs):
                channel_lane[f_idx] = (k - (m - 1) * 0.5) * step

    node_boxes = [(n.left, n.top, n.right, n.bottom) for n in nodes_by_uid.values()]
    placed_labels: list[tuple[float, float, float, float]] = []
    edges: list[EdgeConnector] = []

    for idx, f in enumerate(valid_flows):
        u = str(f.get("from", "")).strip()
        v = str(f.get("to", "")).strip()
        nu, nv = nodes_by_uid[u], nodes_by_uid[v]
        lbl = str(f.get("label", "")).strip()

        pair_key = (min(u, v), max(u, v))
        p_idx = pair_seen[pair_key]
        pair_seen[pair_key] += 1
        p_tot = pair_counts[pair_key]

        lane_off = channel_lane.get(idx, 0.0)
        same_lane = use_lanes and (node_role[u] == node_role[v])
        from_cp, to_cp, pts = _choose_tfd_ports_and_route(
            nu, nv, p_idx, p_tot, list(nodes_by_uid.values()), lane_off, same_lane
        )
        lbl_pos = (
            _place_tfd_label(pts, lbl, node_boxes, placed_labels, p_idx)
            if lbl
            else None
        )
        edges.append(
            EdgeConnector(
                edraw_id=next_id,
                from_uid=u,
                to_uid=v,
                from_shape_id=nu.edraw_id,
                to_shape_id=nv.edraw_id,
                from_cp_id=from_cp,
                to_cp_id=to_cp,
                points=pts,
                style="orthogonal",
                label=lbl,
                label_pos=lbl_pos,
                end_arrow=True,
                begin_arrow=bool(f.get("bidirectional", False)),
                dashed=bool(f.get("dashed", False)),
                font_size=9.0,
            )
        )
        next_id += 1

    # 7. Assemble final page + dimensions + title banner
    all_nodes: list[NodeShape] = lane_nodes + list(nodes_by_uid.values())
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
        default=520.0,
    )
    page_w = max(840.0, max_x + 48.0)
    page_h = max(320.0, max_y + 48.0)

    if title:
        all_nodes.append(
            NodeShape(
                uid="__title__",
                edraw_id=next_id,
                kind="label",
                x=page_w * 0.5,
                y=38.0,
                width=max(420.0, estimate_text_width(title, 14.0) + 40.0),
                height=34.0,
                label=title,
                bold=True,
                font_size=14.0,
            )
        )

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
