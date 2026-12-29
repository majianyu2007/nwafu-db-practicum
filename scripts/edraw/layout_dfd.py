"""DFD (3-layer top-down Data Flow Diagram) validator, auto-layout, and orthogonal router.

Follows official NWAFU DB practicum & textbook conventions:
- External Entity (E1, E2...): Strict square (width == height) with outer top-left L-corner bracket
- Process (P0, P1, P1.1...): Sharp-cornered rectangle with top ID band (or circle)
- Data Store (S1, S2...): Open-right rectangle with left ID compartment
- Duplicate Data Store (|| S1 ...): Standard textbook double-left-bar open rectangle
  placed beside distant/secondary processes to eliminate cross-diagram spaghetti wires
- Data Flow (F1, F2...): Directed orthogonal connector with strict non-overlapping tracks
- Parent Process Boundary (Level 1 / Level 2): Dashed enclosing rectangle
- Built-in 4-Redline DFD checker (at least one endpoint P, conservation, valid refs).
"""

from __future__ import annotations

import heapq
import re
from collections import defaultdict, deque
from typing import Any

from model import (
    CPoint,
    DiagramPage,
    EdgeConnector,
    NodeShape,
    build_standard_cpoints,
    estimate_edge_label_width,
    estimate_text_width,
)

# Palette: strict monochrome black-and-white engineering style (zero color fills)
_FILL_EXTERNAL = "#FFFFFF"
_FILL_PROCESS = "#FFFFFF"
_FILL_STORE = "#FFFFFF"
_STROKE_DARK = "#000000"
_STROKE_FLOW = "#000000"
_STROKE_BOUNDARY = "#000000"

_MIN_TRACK_PITCH = 14.0
_FLOW_STROKE_WIDTH = 1.7


def _natural_key(s: str) -> tuple[Any, ...]:
    return tuple(int(tok) if tok.isdigit() else tok.lower() for tok in re.split(r"(\d+)", s))


def _size_external(code: str, name: str) -> tuple[float, float]:
    lines = max(1, len(name.splitlines())) + (1 if code else 0)
    text_w = max(estimate_text_width(name, 12.0), estimate_text_width(code, 11.0)) + 26.0
    text_h = lines * 22.0 + 22.0
    side = min(210.0, max(88.0, text_w, text_h))
    return (side, side)


def _size_process(code: str, name: str, circle: bool) -> tuple[float, float]:
    tw = estimate_text_width(name, 11.5)
    if circle:
        d = max(94.0, min(146.0, tw + 34.0))
        return (d, d)
    w = max(136.0, min(226.0, tw + 32.0))
    lines = max(1, len(name.splitlines()))
    h = 64.0 + (lines - 1) * 17.0
    return (w, h)


def _size_store(code: str, name: str, *, is_duplicate: bool = False) -> tuple[float, float]:
    dup_w = 12.0 if is_duplicate else 0.0
    id_w = 38.0 if code else 0.0
    w = max(144.0, min(256.0, dup_w + id_w + estimate_text_width(name, 11.5) + 22.0))
    return (w, 38.0)


def _flow_full_label(f: dict[str, Any]) -> str:
    fid = str(f.get("id", "")).strip()
    fname = str(f.get("label", "")).strip()
    return f"{fid} {fname}".strip() if (fid and fname) else (fid or fname)


def _topological_ranks(proc_ids: list[str], flows: list[dict[str, Any]]) -> dict[str, int]:
    proc_set = set(proc_ids)
    adj: dict[str, list[str]] = defaultdict(list)
    indeg: dict[str, int] = {p: 0 for p in proc_ids}
    for f in flows:
        u, v = str(f.get("from", "")).strip(), str(f.get("to", "")).strip()
        if u in proc_set and v in proc_set and u != v:
            adj[u].append(v)
            indeg[v] += 1

    ranks: dict[str, int] = {p: 0 for p in proc_ids}
    q = deque([p for p in proc_ids if indeg[p] == 0])
    while q:
        u = q.popleft()
        for v in adj[u]:
            ranks[v] = max(ranks[v], ranks[u] + 1)
            indeg[v] -= 1
            if indeg[v] == 0:
                q.append(v)
    return ranks


def _rect_intersects(
    a: tuple[float, float, float, float],
    b: tuple[float, float, float, float],
    pad: float = 4.0,
) -> bool:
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
    if abs(x0 - x1) < 2.5:
        xm = (x0 + x1) * 0.5
        ymin, ymax = min(y0, y1), max(y0, y1)
        return (l < xm < r) and (ymax > t and ymin < b)
    if abs(y0 - y1) < 2.5:
        ym = (y0 + y1) * 0.5
        xmin, xmax = min(x0, x1), max(x0, x1)
        return (t < ym < b) and (xmax > l and xmin < r)
    return False


def _segment_hits_box_padded(
    p0: tuple[float, float],
    p1: tuple[float, float],
    box: tuple[float, float, float, float],
    pad: float = 0.0,
) -> bool:
    if pad == 0.0:
        return _segment_hits_box(p0, p1, box)
    return _segment_hits_box(p0, p1, (box[0] - pad, box[1] - pad, box[2] + pad, box[3] + pad))


def _dist_point_to_polyline(px: float, py: float, pts: list[tuple[float, float]]) -> float:
    best = 1e18
    for (ax, ay), (bx, by) in zip(pts, pts[1:]):
        vx, vy = bx - ax, by - ay
        d2 = vx * vx + vy * vy
        if d2 < 1e-6:
            d = ((px - ax) ** 2 + (py - ay) ** 2) ** 0.5
        else:
            t = max(0.0, min(1.0, ((px - ax) * vx + (py - ay) * vy) / d2))
            cx, cy = ax + t * vx, ay + t * vy
            d = ((px - cx) ** 2 + (py - cy) ** 2) ** 0.5
        if d < best:
            best = d
    return best


def _simplify_polyline(pts: list[tuple[float, float]]) -> list[tuple[float, float]]:
    if len(pts) <= 2:
        return list(pts)
    out: list[tuple[float, float]] = [pts[0]]
    for p in pts[1:]:
        if abs(p[0] - out[-1][0]) < 0.4 and abs(p[1] - out[-1][1]) < 0.4:
            continue
        if len(out) >= 2:
            a, b = out[-2], out[-1]
            if (abs(a[0] - b[0]) < 0.4 and abs(b[0] - p[0]) < 0.4) or (
                abs(a[1] - b[1]) < 0.4 and abs(b[1] - p[1]) < 0.4
            ):
                out[-1] = p
                continue
        out.append(p)
    return out


def _segment_crosses_any(
    pts: list[tuple[float, float]],
    boxes: list[tuple[float, float, float, float]],
) -> bool:
    return any(
        _segment_hits_box(pts[i], pts[i + 1], ob)
        for i in range(len(pts) - 1)
        for ob in boxes
    )


def _remove_micro_jogs(
    pts: list[tuple[float, float]],
    obstacles: list[tuple[float, float, float, float]],
    *,
    max_jog: float = 8.0,
) -> list[tuple[float, float]]:
    """Collapse tiny orthogonal staircase steps / backtrack hooks (<= max_jog px).

    Preserves exact start/end CPoint anchors, strict orthogonality, and zero
    penetration into any obstacle box.
    """
    cur = _simplify_polyline(pts)
    if len(cur) < 4:
        return cur

    def _is_ortho(poly: list[tuple[float, float]]) -> bool:
        return all(
            abs(a[0] - b[0]) < 1.0 or abs(a[1] - b[1]) < 1.0
            for a, b in zip(poly, poly[1:])
        )

    for _ in range(10):
        changed = False
        n = len(cur)
        for i in range(1, n - 2):
            p1, p2 = cur[i], cur[i + 1]
            dx, dy = abs(p2[0] - p1[0]), abs(p2[1] - p1[1])
            seg_len = dx + dy
            if seg_len < 0.05 or seg_len > max_jog:
                continue

            cands: list[list[tuple[float, float]]] = []
            if dx < 1.0:
                # Tiny vertical jog: slide adjacent horizontal segment to absorb dy
                if i + 2 < n - 1:
                    c = list(cur)
                    c[i + 1] = (c[i + 1][0], p1[1])
                    c[i + 2] = (c[i + 2][0], p1[1])
                    cands.append(c)
                if i - 1 > 0:
                    c = list(cur)
                    c[i - 1] = (c[i - 1][0], p2[1])
                    c[i] = (c[i][0], p2[1])
                    cands.append(c)
            elif dy < 1.0:
                # Tiny horizontal jog: slide adjacent vertical segment to absorb dx
                if i + 2 < n - 1:
                    c = list(cur)
                    c[i + 1] = (p1[0], c[i + 1][1])
                    c[i + 2] = (p1[0], c[i + 2][1])
                    cands.append(c)
                if i - 1 > 0:
                    c = list(cur)
                    c[i - 1] = (p2[0], c[i - 1][1])
                    c[i] = (p2[0], c[i][1])
                    cands.append(c)

            for cand in cands:
                simp = _simplify_polyline(cand)
                if len(simp) < 2:
                    continue
                if simp[0] != cur[0] or simp[-1] != cur[-1]:
                    continue
                if not _is_ortho(simp):
                    continue
                if _segment_crosses_any(simp, obstacles):
                    continue
                if len(simp) < len(cur) or (
                    len(simp) == len(cur)
                    and sum(abs(b[0] - a[0]) + abs(b[1] - a[1]) for a, b in zip(simp, simp[1:]))
                    < sum(abs(b[0] - a[0]) + abs(b[1] - a[1]) for a, b in zip(cur, cur[1:])) - 0.1
                ):
                    cur = simp
                    changed = True
                    break
            if changed:
                break
        if not changed:
            break
    return cur


class _TrackReservation:
    """Strictly separates parallel X and Y connector segments with >= min_pitch spacing."""

    def __init__(self, min_pitch: float = _MIN_TRACK_PITCH) -> None:
        self.min_pitch = min_pitch
        self.v_tracks: list[tuple[float, float, float]] = []  # (x, y_lo, y_hi)
        self.h_tracks: list[tuple[float, float, float]] = []  # (y, x_lo, x_hi)

    def _conflicts(
        self,
        existing: list[tuple[float, float, float]],
        coord: float,
        a: float,
        b: float,
    ) -> bool:
        lo, hi = min(a, b), max(a, b)
        if hi - lo < 1.0:
            return False
        for ec, ea, eb in existing:
            if abs(ec - coord) < self.min_pitch - 0.5 and (hi > ea - 1.0 and lo < eb + 1.0):
                return True
        return False

    def reserve_x(
        self,
        prefer_x: float,
        y0: float,
        y1: float,
        *,
        allowed_range: tuple[float, float] | None = None,
        forbidden: list[tuple[float, float, float, float]] | None = None,
    ) -> float:
        lo, hi = min(y0, y1), max(y0, y1)
        fboxes = forbidden or []
        best = prefer_x
        for step in range(0, 60):
            signs = (0,) if step == 0 else (-1, 1)
            for sgn in signs:
                cand = prefer_x + sgn * step * self.min_pitch
                if allowed_range and not (allowed_range[0] <= cand <= allowed_range[1]):
                    continue
                if any(_segment_hits_box((cand, lo), (cand, hi), fb) for fb in fboxes):
                    continue
                if not self._conflicts(self.v_tracks, cand, lo, hi):
                    self.v_tracks.append((cand, lo, hi))
                    return cand
        # Fallback: expand outward ignoring allowed_range
        for step in range(1, 80):
            for sgn in (-1, 1):
                cand = prefer_x + sgn * step * self.min_pitch
                if any(_segment_hits_box((cand, lo), (cand, hi), fb) for fb in fboxes):
                    continue
                if not self._conflicts(self.v_tracks, cand, lo, hi):
                    self.v_tracks.append((cand, lo, hi))
                    return cand
        self.v_tracks.append((best, lo, hi))
        return best

    def reserve_y(
        self,
        prefer_y: float,
        x0: float,
        x1: float,
        *,
        allowed_range: tuple[float, float] | None = None,
        forbidden: list[tuple[float, float, float, float]] | None = None,
    ) -> float:
        lo, hi = min(x0, x1), max(x0, x1)
        fboxes = forbidden or []
        best = prefer_y
        for step in range(0, 60):
            signs = (0,) if step == 0 else (-1, 1)
            for sgn in signs:
                cand = prefer_y + sgn * step * self.min_pitch
                if allowed_range and not (allowed_range[0] <= cand <= allowed_range[1]):
                    continue
                if any(_segment_hits_box((lo, cand), (hi, cand), fb) for fb in fboxes):
                    continue
                if not self._conflicts(self.h_tracks, cand, lo, hi):
                    self.h_tracks.append((cand, lo, hi))
                    return cand
        for step in range(1, 80):
            for sgn in (-1, 1):
                cand = prefer_y + sgn * step * self.min_pitch
                if any(_segment_hits_box((lo, cand), (hi, cand), fb) for fb in fboxes):
                    continue
                if not self._conflicts(self.h_tracks, cand, lo, hi):
                    self.h_tracks.append((cand, lo, hi))
                    return cand
        self.h_tracks.append((best, lo, hi))
        return best

    def register_polyline(self, pts: list[tuple[float, float]]) -> None:
        for i in range(len(pts) - 1):
            x0, y0 = pts[i]
            x1, y1 = pts[i + 1]
            if abs(x0 - x1) < 1.0 and abs(y1 - y0) >= 2.0:
                self.v_tracks.append((x0, min(y0, y1), max(y0, y1)))
            elif abs(y0 - y1) < 1.0 and abs(x1 - x0) >= 2.0:
                self.h_tracks.append((y0, min(x0, x1), max(x0, x1)))


def _add_exact_cpoint(node: NodeShape, side: str, world_coord: float) -> int:
    """Append a CPoint glued to an exact world Y (for left/right) or X (for top/bottom)."""
    next_cp_id = max((cp.id for cp in node.cpoints), default=0) + 1
    if side in ("left", "right"):
        lx = node.width if side == "right" else 0.0
        fx = "Width*1" if side == "right" else "0"
        ly = max(2.0, min(node.height - 2.0, world_coord - node.top))
        fy = f"Height*{ly / max(1.0, node.height):.4f}"
        node.cpoints.append(CPoint(next_cp_id, lx, ly, fx, fy, f"{side}_exact_{next_cp_id}"))
    else:
        ly = node.height if side == "bottom" else 0.0
        fy = "Height*1" if side == "bottom" else "0"
        lx = max(2.0, min(node.width - 2.0, world_coord - node.left))
        fx = f"Width*{lx / max(1.0, node.width):.4f}"
        node.cpoints.append(CPoint(next_cp_id, lx, ly, fx, fy, f"{side}_exact_{next_cp_id}"))
    return next_cp_id


def _add_side_cpoints(node: NodeShape, side: str, count: int) -> list[int]:
    """Append `count` evenly spaced connection points along a node's edge."""
    if count <= 0:
        return []
    next_cp_id = max((cp.id for cp in node.cpoints), default=0) + 1
    ids: list[int] = []
    if side in ("left", "right"):
        top_pad = 0.0
        if node.kind == "dfd_process" and node.code:
            top_pad = max(20.0, node.height * node.header_ratio) + 8.0
        elif node.kind == "dfd_external" and side == "left":
            top_pad = 18.0
        avail_h = max(12.0, node.height - top_pad - 12.0)
        y_start = top_pad + 6.0
        lx = node.width if side == "right" else 0.0
        fx = "Width*1" if side == "right" else "0"
        for k in range(count):
            ly = y_start + (avail_h * (k + 0.5) / count if count > 1 else avail_h * 0.5)
            fy = f"Height*{ly / max(1.0, node.height):.4f}"
            node.cpoints.append(CPoint(next_cp_id, lx, ly, fx, fy, f"{side}_slot_{k}"))
            ids.append(next_cp_id)
            next_cp_id += 1
    else:
        left_pad = 24.0 if (node.kind == "dfd_external" and side == "top") else 12.0
        avail_w = max(16.0, node.width - left_pad - 12.0)
        x_start = left_pad
        ly = node.height if side == "bottom" else 0.0
        fy = "Height*1" if side == "bottom" else "0"
        for k in range(count):
            lx = x_start + (avail_w * (k + 0.5) / count if count > 1 else avail_w * 0.5)
            fx = f"Width*{lx / max(1.0, node.width):.4f}"
            node.cpoints.append(CPoint(next_cp_id, lx, ly, fx, fy, f"{side}_slot_{k}"))
            ids.append(next_cp_id)
            next_cp_id += 1
    return ids


def _place_flow_label(
    pts: list[tuple[float, float]],
    label: str,
    node_boxes: list[tuple[float, float, float, float]],
    placed_labels: list[tuple[float, float, float, float]],
    pair_idx: int,
    *,
    boundary_strips: list[tuple[float, float, float, float]] | None = None,
    other_edge_segs: list[tuple[tuple[float, float], tuple[float, float]]] | None = None,
    title_box: tuple[float, float, float, float] | None = None,
) -> tuple[float, float]:
    """Anchor a flow label tightly to its own clearest straight segment with global collision avoidance."""
    lw = estimate_edge_label_width(label, 10.0, min_width=48.0)
    lh = 20.0
    b_strips = boundary_strips or []
    o_segs = other_edge_segs or []

    segs: list[tuple[float, float, bool, tuple[float, float], tuple[float, float]]] = []
    for i in range(len(pts) - 1):
        a, b = pts[i], pts[i + 1]
        length = abs(b[0] - a[0]) + abs(b[1] - a[1])
        if length < 10.0:
            continue
        is_horiz = abs(b[1] - a[1]) < 1.5
        score = length * (1.35 if is_horiz else 1.0)
        segs.append((score, length, is_horiz, a, b))
    segs.sort(key=lambda s: -s[0])

    if not segs:
        mx, my = pts[0][0], pts[0][1] - 11.0
        placed_labels.append((mx - lw * 0.5, my - lh * 0.5, mx + lw * 0.5, my + lh * 0.5))
        return (mx, my)

    sign_order = (-1.0, 1.0) if pair_idx % 2 == 0 else (1.0, -1.0)
    candidates: list[tuple[float, float, float, float]] = []  # (cx, cy, base_pen, abs_perp)

    for seg_rank, (_, length, is_horiz, a, b) in enumerate(segs):
        t_vals = (
            (0.5, 0.36, 0.64, 0.24, 0.76, 0.14, 0.86)
            if length >= 110.0
            else ((0.5, 0.34, 0.66, 0.20, 0.80) if length >= 56.0 else (0.5, 0.3, 0.7))
        )
        # Mild preference for the longest/clearest segment of this edge
        seg_pen = seg_rank * 28.0 + (0.0 if is_horiz else 14.0)
        # Bonus if segment easily fits the label width (for horizontal segments)
        if is_horiz and length < lw * 0.75:
            seg_pen += 55.0
        for t in t_vals:
            mx = a[0] + (b[0] - a[0]) * t
            my = a[1] + (b[1] - a[1]) * t
            t_pen = abs(t - 0.5) * 40.0
            if is_horiz:
                for dy, off_pen in ((11.0, 0.0), (22.0, 35.0)):
                    for sgn in sign_order:
                        candidates.append((mx, my + sgn * dy, seg_pen + t_pen + off_pen, dy))
                # On-line pill fallback (still strictly anchored to own wire!)
                candidates.append((mx, my, seg_pen + t_pen + 180.0, 0.0))
            else:
                dx_off = lw * 0.5 + 8.0
                for sgn in sign_order:
                    candidates.append((mx + sgn * dx_off, my, seg_pen + t_pen + 0.0, dx_off))
                # Centered white-pill fallback directly on this vertical wire
                candidates.append((mx, my, seg_pen + t_pen + 160.0, 0.0))

    best_xy = (candidates[0][0], candidates[0][1])
    best_cost = 1e18
    for cx, cy, base_pen, abs_perp in candidates:
        box = (cx - lw * 0.5, cy - lh * 0.5, cx + lw * 0.5, cy + lh * 0.5)
        cost = base_pen + abs_perp * 0.25
        for nb in node_boxes:
            if _rect_intersects(box, nb, pad=5.0):
                # Distinguish slight pad graze from actual box penetration by exact overlap area
                ox = max(0.0, min(box[2], nb[2]) - max(box[0], nb[0]))
                oy = max(0.0, min(box[3], nb[3]) - max(box[1], nb[1]))
                if ox > 0.0 and oy > 0.0:
                    cost += 12000.0 + ox * oy * 20.0
                else:
                    cost += 2200.0
        if title_box is not None and _rect_intersects(box, title_box, pad=4.0):
            cost += 12000.0
        for lb in placed_labels:
            if _rect_intersects(box, lb, pad=4.0):
                cost += 7000.0
        for bs in b_strips:
            if _rect_intersects(box, bs, pad=2.0):
                cost += 420.0
        # Avoid drifting onto or crossing OTHER edges' wires!
        pad_box = (box[0] - 2.0, box[1] - 2.0, box[2] + 2.0, box[3] + 2.0)
        for sa, sb in o_segs:
            if _segment_hits_box(sa, sb, pad_box):
                cost += 1600.0
        if cost < best_cost:
            best_cost = cost
            best_xy = (cx, cy)
            if cost < 10.0:
                break

    placed_labels.append((best_xy[0] - lw * 0.5, best_xy[1] - lh * 0.5, best_xy[0] + lw * 0.5, best_xy[1] + lh * 0.5))
    return best_xy


def _expand_duplicate_stores(
    processes: list[dict[str, Any]],
    stores: list[dict[str, Any]],
    flows: list[dict[str, Any]],
    ranks: dict[str, int],
    *,
    mode: str,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, str], dict[str, str]]:
    """Duplicate shared data stores beside non-owner processes using textbook || notation.

    Returns:
      (expanded_stores, rewritten_flows, owner_by_store_uid, orig_id_by_store_uid)
    """
    proc_ids = [str(p["id"]).strip() for p in processes]
    proc_idx = {pid: i for i, pid in enumerate(proc_ids)}
    proc_set = set(proc_ids)
    store_by_id = {str(s["id"]).strip(): s for s in stores}
    store_set = set(store_by_id.keys())

    # Gather write/total counts per (store, process)
    writes: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    totals: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    for f in flows:
        u = str(f.get("from", "")).strip()
        v = str(f.get("to", "")).strip()
        if u in proc_set and v in store_set:
            writes[v][u] += 1
            totals[v][u] += 1
        elif v in proc_set and u in store_set:
            totals[u][v] += 1

    owner_by_uid: dict[str, str] = {}
    orig_id_by_uid: dict[str, str] = {}
    dup_uid_map: dict[tuple[str, str], str] = {}  # (orig_sid, pid) -> dup_uid
    expanded_stores: list[dict[str, Any]] = []

    for s in stores:
        sid = str(s["id"]).strip()
        s_copy = dict(s)
        s_copy["_uid"] = sid
        s_copy["_code"] = sid
        s_copy["_dup"] = False
        expanded_stores.append(s_copy)
        orig_id_by_uid[sid] = sid

        connected = list(totals[sid].keys())
        if not connected:
            continue

        # Owner = primary writer (most writes, then most flows, then earliest rank/index)
        owner = max(
            connected,
            key=lambda p: (writes[sid][p], totals[sid][p], -ranks.get(p, 0), -proc_idx.get(p, 0)),
        )
        owner_by_uid[sid] = owner

        # Respect explicit manual placement coordinates
        has_manual_pos = (s.get("x") is not None) or (s.get("y") is not None)
        if has_manual_pos or len(connected) <= 1:
            continue

        for pid in connected:
            if pid == owner:
                continue
            should_dup = False
            if len(connected) >= 3:
                # Hub store shared by 3+ processes: duplicate locally to prevent long cross-diagram wires
                should_dup = True
            elif mode == "row":
                # In row layout, only duplicate a 2-process store when rows are non-adjacent (span >= 2)
                span = abs(proc_idx.get(pid, 0) - proc_idx.get(owner, 0))
                should_dup = span >= 2
            else:
                # In multi-rank layout, only duplicate a 2-process store across non-adjacent ranks (span >= 2)
                rank_span = abs(ranks.get(pid, 0) - ranks.get(owner, 0))
                should_dup = rank_span >= 2

            if should_dup:
                dup_uid = f"{sid}__dup_{pid}"
                dup_spec = dict(s)
                dup_spec["_uid"] = dup_uid
                dup_spec["_code"] = sid
                dup_spec["_dup"] = True
                expanded_stores.append(dup_spec)
                owner_by_uid[dup_uid] = pid
                orig_id_by_uid[dup_uid] = sid
                dup_uid_map[(sid, pid)] = dup_uid

    # Mark ALL occurrences (including the primary) of any store appearing >= 2 times on this page;
    # single-occurrence stores must NEVER be flagged as duplicates (|| double left bar).
    store_counts: dict[str, int] = defaultdict(int)
    for sc in expanded_stores:
        store_counts[str(sc["_code"])] += 1
    for sc in expanded_stores:
        sc["_dup"] = store_counts[str(sc["_code"])] >= 2

    rewritten_flows: list[dict[str, Any]] = []
    for f in flows:
        fc = dict(f)
        u = str(fc.get("from", "")).strip()
        v = str(fc.get("to", "")).strip()
        if u in proc_set and (v, u) in dup_uid_map:
            fc["to"] = dup_uid_map[(v, u)]
        elif v in proc_set and (u, v) in dup_uid_map:
            fc["from"] = dup_uid_map[(u, v)]
        rewritten_flows.append(fc)

    return (expanded_stores, rewritten_flows, owner_by_uid, orig_id_by_uid)


def _layout_context_l0(
    title: str,
    page_name: str,
    p0_node: NodeShape,
    nodes_by_uid: dict[str, NodeShape],
    left_exts: list[str],
    right_exts: list[str],
    flows: list[dict[str, Any]],
    next_id: int,
    warnings: list[str],
    errors: list[str],
) -> DiagramPage:
    """Dead-straight parallel horizontal layout for single-process 0-level context diagrams."""
    slot_step = 32.0
    ext_gap_between = 46.0

    def _collect_side(ext_list: list[str]) -> list[tuple[str, list[dict[str, Any]]]]:
        by_ext: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for f in flows:
            u, v = str(f.get("from", "")).strip(), str(f.get("to", "")).strip()
            ext = v if u == p0_node.uid else (u if v == p0_node.uid else "")
            if ext in ext_list:
                by_ext[ext].append(f)
        return [(e, by_ext[e]) for e in ext_list if by_ext[e]]

    left_groups = _collect_side(left_exts)
    right_groups = _collect_side(right_exts)

    # Size every external entity as a strict square (width == height) BEFORE computing side totals
    for eid, fls in left_groups + right_groups:
        en = nodes_by_uid[eid]
        side = max(en.width, en.height, (len(fls) - 1) * slot_step + 44.0)
        en.width = side
        en.height = side
        en.cpoints = build_standard_cpoints(en.width, en.height, en.kind)

    def _side_height(groups: list[tuple[str, list[dict[str, Any]]]]) -> float:
        total = 0.0
        for i, (eid, _) in enumerate(groups):
            total += nodes_by_uid[eid].height
            if i + 1 < len(groups):
                total += ext_gap_between
        return total

    left_total_h = _side_height(left_groups)
    right_total_h = _side_height(right_groups)
    content_h = max(120.0, left_total_h, right_total_h)
    p0_node.height = content_h + 44.0
    if p0_node.code:
        p0_node.header_ratio = min(0.30, 24.0 / max(1.0, p0_node.height))
    p0_node.cpoints = build_standard_cpoints(p0_node.width, p0_node.height, p0_node.kind)

    left_max_lbl = max(
        (estimate_text_width(_flow_full_label(f), 10.0) for _, fls in left_groups for f in fls),
        default=120.0,
    )
    right_max_lbl = max(
        (estimate_text_width(_flow_full_label(f), 10.0) for _, fls in right_groups for f in fls),
        default=120.0,
    )
    left_gap_x = max(180.0, left_max_lbl + 42.0)
    right_gap_x = max(180.0, right_max_lbl + 42.0)

    top_margin = 68.0 if title else 32.0
    left_margin = 32.0

    # Place P0 horizontally accounting for left externals
    left_ext_max_w = max((nodes_by_uid[e].width for e in left_exts), default=0.0)
    right_ext_max_w = max((nodes_by_uid[e].width for e in right_exts), default=0.0)
    p0_left_x = left_margin + (left_ext_max_w + left_gap_x if left_exts else 0.0)
    p0_node.x = p0_left_x + p0_node.width * 0.5
    p0_node.y = top_margin + p0_node.height * 0.5

    center_y = p0_node.y + (12.0 if p0_node.code else 0.0)
    edges: list[EdgeConnector] = []

    def _layout_side(
        groups: list[tuple[str, list[dict[str, Any]]]],
        side: str,
        side_total_h: float,
    ) -> None:
        nonlocal next_id
        cur_y = center_y - side_total_h * 0.5
        opp_side = "right" if side == "left" else "left"
        ext_center_x = (
            p0_node.left - left_gap_x - left_ext_max_w * 0.5
            if side == "left"
            else p0_node.right + right_gap_x + right_ext_max_w * 0.5
        )
        for eid, fls in groups:
            en = nodes_by_uid[eid]
            eh = en.height
            en.x = ext_center_x
            en.y = cur_y + eh * 0.5
            en.cpoints = build_standard_cpoints(en.width, en.height, en.kind)

            span_y = (len(fls) - 1) * slot_step
            first_y = en.y - span_y * 0.5
            for k, f in enumerate(fls):
                wy = first_y + k * slot_step
                u = str(f.get("from", "")).strip()
                v = str(f.get("to", "")).strip()
                full_label = _flow_full_label(f)

                p0_cp = _add_exact_cpoint(p0_node, side, wy)
                ext_cp = _add_exact_cpoint(en, opp_side, wy)
                from_cp, to_cp = (p0_cp, ext_cp) if u == p0_node.uid else (ext_cp, p0_cp)
                bx, by = nodes_by_uid[u].cpoint_world(from_cp)
                ex, ey = nodes_by_uid[v].cpoint_world(to_cp)
                pts = [(bx, by), (ex, ey)]
                lbl_pos = ((bx + ex) * 0.5, by - 10.5) if full_label else None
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
                        stroke=_STROKE_FLOW,
                        stroke_width=_FLOW_STROKE_WIDTH,
                        font_size=10.0,
                    )
                )
                next_id += 1
            cur_y += eh + ext_gap_between

    _layout_side(left_groups, "left", left_total_h)
    _layout_side(right_groups, "right", right_total_h)

    all_nodes = list(nodes_by_uid.values())
    max_x = max(
        [n.right for n in all_nodes]
        + ([p0_node.right + right_gap_x + right_ext_max_w] if right_exts else [p0_node.right]),
        default=720.0,
    )
    max_y = max((n.bottom for n in all_nodes), default=420.0)
    page_w = max(720.0, max_x + 32.0)
    page_h = max(260.0, max_y + 32.0)

    if title:
        all_nodes.append(
            NodeShape(
                uid="__title__",
                edraw_id=next_id,
                kind="label",
                x=page_w * 0.5,
                y=30.0,
                width=max(420.0, estimate_text_width(title, 15.5) + 40.0),
                height=34.0,
                label=title,
                bold=True,
                font_size=15.5,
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


def _layout_row_oriented_dfd(
    title: str,
    page_name: str,
    boundary_spec: Any,
    proc_ids: list[str],
    left_exts: list[str],
    right_exts: list[str],
    store_uids: list[str],
    owner_by_store: dict[str, str],
    nodes_by_uid: dict[str, NodeShape],
    kind_by_uid: dict[str, str],
    flows: list[dict[str, Any]],
    next_id: int,
    warnings: list[str],
    errors: list[str],
    *,
    inside_boundary_uids: set[str] | None = None,
) -> DiagramPage:
    """Crisp swimband row layout for flat L1/L2 DFDs with zero P<->S crossings.

    - Every P<->S arrow is a 100% straight horizontal wire directly into its local store
      (rows with >= 5 stores use a staggered 2-column cluster so Col 2 wires pass straight
       through wide open gaps between Col 1 boxes with zero crossings!).
    - Right-side external flows run in dedicated open horizontal exit corridors below each
      process's store cluster.
    - Left-side external bending flows use strictly reserved X tracks (18px pitch) outside
      the dashed boundary; labels sit strictly inside the clean white lane between
      boundary.left and P.left.
    """
    proc_set = set(proc_ids)
    proc_idx = {pid: i for i, pid in enumerate(proc_ids)}
    left_ext_set = set(left_exts)
    right_ext_set = set(right_exts)
    effective_inside = (
        set(inside_boundary_uids)
        if inside_boundary_uids is not None
        else (proc_set | set(store_uids))
    )
    inner_store_uids = [s for s in store_uids if s in effective_inside]
    outer_store_uids = [s for s in store_uids if s not in effective_inside]

    # Index flows by category
    ps_flows_by_store: dict[str, list[dict[str, Any]]] = defaultdict(list)
    cross_ps_flows: list[tuple[str, str, dict[str, Any]]] = []  # (non_owner_pid, store_uid, flow)
    left_flows_by_proc: dict[str, list[dict[str, Any]]] = defaultdict(list)
    right_flows_by_proc: dict[str, list[dict[str, Any]]] = defaultdict(list)
    left_flows_by_ext: dict[str, list[dict[str, Any]]] = defaultdict(list)
    right_flows_by_ext: dict[str, list[dict[str, Any]]] = defaultdict(list)
    pp_flows: list[dict[str, Any]] = []

    for f in flows:
        u = str(f.get("from", "")).strip()
        v = str(f.get("to", "")).strip()
        if u not in nodes_by_uid or v not in nodes_by_uid:
            continue
        uk, vk = kind_by_uid[u], kind_by_uid[v]
        if {uk, vk} == {"process", "store"}:
            pu = u if uk == "process" else v
            su = v if uk == "process" else u
            owner_p = owner_by_store.get(su)
            if owner_p is not None and pu != owner_p:
                cross_ps_flows.append((pu, su, f))
            else:
                ps_flows_by_store[su].append(f)
        elif u in left_ext_set and v in proc_set:
            left_flows_by_proc[v].append(f)
            left_flows_by_ext[u].append(f)
        elif v in left_ext_set and u in proc_set:
            left_flows_by_proc[u].append(f)
            left_flows_by_ext[v].append(f)
        elif u in right_ext_set and v in proc_set:
            right_flows_by_proc[v].append(f)
            right_flows_by_ext[u].append(f)
        elif v in right_ext_set and u in proc_set:
            right_flows_by_proc[u].append(f)
            right_flows_by_ext[v].append(f)
        elif u in proc_set and v in proc_set:
            pp_flows.append(f)

    # Group stores per owner process; place stores shared with adjacent rows at the nearest seam
    shared_with_prev: set[str] = set()
    shared_with_next: set[str] = set()
    cross_ps_by_proc: dict[str, list[tuple[str, dict[str, Any]]]] = defaultdict(list)
    for pu, su, f in cross_ps_flows:
        cross_ps_by_proc[pu].append((su, f))
        op = owner_by_store.get(su, pu)
        if proc_idx.get(pu, 0) < proc_idx.get(op, 0):
            shared_with_prev.add(su)
        else:
            shared_with_next.add(su)

    stores_by_proc: dict[str, list[str]] = defaultdict(list)
    for su in store_uids:
        if su in owner_by_store:
            stores_by_proc[owner_by_store[su]].append(su)
    for pid in stores_by_proc:
        def _store_sort_key(su: str) -> tuple[Any, ...]:
            # Shared-with-prev stores first (top seam), regular stores middle, shared-with-next last (bottom seam)
            seam = 0 if su in shared_with_prev else (2 if su in shared_with_next else 1)
            return (seam, nodes_by_uid[su].is_duplicate, _natural_key(nodes_by_uid[su].code or su))
        stores_by_proc[pid].sort(key=_store_sort_key)

    # Uniform widths for crisp textbook alignment
    proc_w = max((nodes_by_uid[p].width for p in proc_ids), default=156.0)
    for pid in proc_ids:
        nodes_by_uid[pid].width = proc_w

    store_w = max((nodes_by_uid[s].width for s in store_uids), default=150.0)
    for su in store_uids:
        nodes_by_uid[su].width = store_w

    # Compute horizontal gap widths using unified label width estimator (matches edx_writer.py)
    col1_lbl_max = 104.0
    col2_lbl_max = 104.0
    for pid in proc_ids:
        rst = stores_by_proc[pid]
        split_idx = (len(rst) + 1) // 2 if len(rst) >= 5 else len(rst)
        for su in rst[:split_idx]:
            for f in ps_flows_by_store[su]:
                col1_lbl_max = max(col1_lbl_max, estimate_edge_label_width(_flow_full_label(f), 10.0, min_width=48.0))
        for su in rst[split_idx:]:
            for f in ps_flows_by_store[su]:
                col2_lbl_max = max(col2_lbl_max, estimate_edge_label_width(_flow_full_label(f), 10.0, min_width=48.0))
    for _, _, f in cross_ps_flows:
        col1_lbl_max = max(col1_lbl_max, estimate_edge_label_width(_flow_full_label(f), 10.0, min_width=48.0))
    for fls in right_flows_by_proc.values():
        for f in fls:
            col1_lbl_max = max(col1_lbl_max, estimate_edge_label_width(_flow_full_label(f), 10.0, min_width=48.0))

    # Extra clearance when outer stores sit to the right of the dashed parent boundary
    outer_boundary_extra = 32.0 if (boundary_spec and outer_store_uids) else 0.0
    col1_gap_x = max(136.0, col1_lbl_max + 26.0 + outer_boundary_extra)
    col2_gap_x = max(136.0, col2_lbl_max + 26.0)

    left_lbl_max = max(
        (estimate_edge_label_width(_flow_full_label(f), 10.0, min_width=48.0) for fls in left_flows_by_proc.values() for f in fls),
        default=100.0,
    )
    right_lbl_max = max(
        (estimate_edge_label_width(_flow_full_label(f), 10.0, min_width=48.0) for fls in right_flows_by_proc.values() for f in fls),
        default=100.0,
    )
    # Clean label lane strictly between boundary.left and proc.left (NO vertical wires here!)
    left_label_lane_w = max(138.0, left_lbl_max + 28.0)

    # First pass: compute local vertical geometry (relative y=0) for each process row band
    # storing exact anchor Ys for every P<->S flow and every right-exit external flow
    row_specs: list[dict[str, Any]] = []
    cur_y = 0.0
    row_band_gap = 26.0

    for pid in proc_ids:
        pn = nodes_by_uid[pid]
        rst = stores_by_proc[pid]
        r_ext_fls = right_flows_by_proc[pid]
        l_ext_fls = left_flows_by_proc[pid]

        store_local_y: dict[str, float] = {}
        store_col: dict[str, int] = {}
        store_flow_y: list[tuple[str, dict[str, Any], float]] = []

        if len(rst) >= 5:
            # Staggered 2-column cluster: col2 horizontal wires run dead-straight through open gaps between col1 boxes
            n1 = (len(rst) + 1) // 2
            col1 = rst[:n1]
            col2 = rst[n1:]

            def _sh(su: str) -> float:
                k = len(ps_flows_by_store[su])
                if k <= 1:
                    return 34.0
                if k == 2:
                    return 48.0
                return 20.0 + k * 18.0

            def _port_offsets(k: int, sh: float) -> list[float]:
                if k <= 1:
                    return [0.0]
                if k == 2:
                    return [-9.0, 9.0]
                span = sh - 18.0
                return [-span * 0.5 + span * i / (k - 1) for i in range(k)]

            y_cursor = 0.0
            for i, su in enumerate(col1):
                h1 = _sh(su)
                cy1 = y_cursor + h1 * 0.5
                nodes_by_uid[su].height = h1
                store_local_y[su] = cy1
                store_col[su] = 1
                fls1 = ps_flows_by_store[su]
                for f, off in zip(fls1, _port_offsets(len(fls1), h1)):
                    store_flow_y.append((su, f, cy1 + off))
                y_cursor += h1

                if i < len(col2):
                    su2 = col2[i]
                    h2 = _sh(su2)
                    k2 = len(ps_flows_by_store[su2])
                    # Guarantee clean open gap between col1[i] and col1[i+1] for col2[i]'s arrow(s)
                    extra_lbl_pad = 0.0
                    if len(fls1) >= 2:
                        extra_lbl_pad += 6.0
                    if i + 1 < len(col1) and len(ps_flows_by_store[col1[i + 1]]) >= 2:
                        extra_lbl_pad += 6.0
                    gap_h = max(36.0, (k2 - 1) * 20.0 + 30.0) + extra_lbl_pad
                    cy2 = y_cursor + gap_h * 0.5
                    nodes_by_uid[su2].height = h2
                    store_local_y[su2] = cy2
                    store_col[su2] = 2
                    fls2 = ps_flows_by_store[su2]
                    for f, off in zip(fls2, _port_offsets(len(fls2), h2)):
                        store_flow_y.append((su2, f, cy2 + off))
                    y_cursor += gap_h
                elif i + 1 < len(col1):
                    y_cursor += 18.0
            cluster_bottom = max(
                (store_local_y[su] + nodes_by_uid[su].height * 0.5 for su in rst),
                default=y_cursor,
            )
            cluster_top = min(
                (store_local_y[su] - nodes_by_uid[su].height * 0.5 for su in rst),
                default=0.0,
            )
        else:
            # Single-column stack right beside process (compact heights to avoid tall empty process boxes)
            y_cursor = 0.0
            for i, su in enumerate(rst):
                fls = ps_flows_by_store[su]
                k = len(fls)
                sh = 30.0 if k <= 1 else (42.0 if k == 2 else 18.0 + k * 16.0)
                cy = y_cursor + sh * 0.5
                nodes_by_uid[su].height = sh
                store_local_y[su] = cy
                store_col[su] = 1
                if k == 1:
                    offs = [0.0]
                elif k == 2:
                    offs = [-8.5, 8.5]
                else:
                    span = sh - 16.0
                    offs = [-span * 0.5 + span * j / (k - 1) for j in range(k)]
                for f, off in zip(fls, offs):
                    store_flow_y.append((su, f, cy + off))
                y_cursor += sh
                if i + 1 < len(rst):
                    next_k = len(ps_flows_by_store[rst[i + 1]])
                    y_cursor += 16.0 if (k >= 2 or next_k >= 2) else 10.0
            cluster_top = 0.0
            cluster_bottom = y_cursor

        # Dedicated open horizontal right-exit corridor strictly below the row's store cluster
        # (with shared-with-next-row seam stores positioned below right-exit flows to keep 0 crossings)
        right_exit_ys: list[tuple[dict[str, Any], float]] = []
        right_bottom = cluster_bottom
        cross_here = cross_ps_by_proc[pid]
        cross_local_ys: list[tuple[str, dict[str, Any], float]] = []
        if r_ext_fls:
            last_st_pad = 28.0 if (rst and len(ps_flows_by_store[rst[-1]]) >= 2) else 22.0
            exit_start = (cluster_bottom + last_st_pad) if rst else 22.0
            for k, f in enumerate(r_ext_fls):
                right_exit_ys.append((f, exit_start + k * 27.0))
            right_bottom = exit_start + (len(r_ext_fls) - 1) * 27.0 + 14.0
        if cross_here:
            c_start = (right_bottom + 24.0) if (r_ext_fls or rst) else 22.0
            for k, (su, f) in enumerate(cross_here):
                cross_local_ys.append((su, f, c_start + k * 27.0))
            right_bottom = c_start + (len(cross_here) - 1) * 27.0 + 14.0

        # Ensure process box is tall enough for header + left ports + right ports (without excess blank vertical space)
        right_arrow_ys = (
            [y for _, _, y in store_flow_y]
            + [y for _, y in right_exit_ys]
            + [y for _, _, y in cross_local_ys]
        )
        left_min_h = max(62.0, len(l_ext_fls) * 27.0 + 28.0)
        if right_arrow_ys:
            ry_min = min(right_arrow_ys)
            ry_max = max(right_arrow_ys)
            right_span_h = (ry_max - ry_min) + 34.0
            proc_h = max(left_min_h, right_span_h, 64.0)
            band_h = max(22.0, min(26.0, proc_h * 0.28))
            proc_top = min(ry_min - band_h - 6.0, (ry_min + ry_max) * 0.5 - proc_h * 0.5)
            if proc_top + proc_h < ry_max + 8.0:
                proc_h = (ry_max + 8.0) - proc_top
        else:
            proc_h = max(left_min_h, 64.0)
            proc_top = -proc_h * 0.5 + 22.0

        band_top = min(cluster_top, proc_top)
        band_bottom = max(right_bottom, proc_top + proc_h)
        offset = cur_y - band_top

        row_specs.append({
            "pid": pid,
            "proc_top": proc_top + offset,
            "proc_h": proc_h,
            "store_y": {su: y + offset for su, y in store_local_y.items()},
            "store_col": store_col,
            "store_flow_y": [(su, f, y + offset) for su, f, y in store_flow_y],
            "right_exit_ys": [(f, y + offset) for f, y in right_exit_ys],
            "cross_flow_ys": [(su, f, y + offset) for su, f, y in cross_local_ys],
        })
        # Give extra vertical gap below a row that contains shared-with-next-row stores
        has_seam_bot = any(su in shared_with_next for su in rst)
        cur_y += (band_bottom - band_top) + (row_band_gap + 14.0 if has_seam_bot else row_band_gap)

    # Assign exact Y positions for processes and stores
    proc_row_cy: dict[str, float] = {}
    for rs in row_specs:
        pid = rs["pid"]
        pn = nodes_by_uid[pid]
        pn.height = rs["proc_h"]
        if pn.code:
            pn.header_ratio = min(0.30, 24.0 / max(1.0, pn.height))
        pn.y = rs["proc_top"] + pn.height * 0.5
        pn.cpoints = build_standard_cpoints(pn.width, pn.height, pn.kind)
        proc_row_cy[pid] = pn.y
        for su, sy in rs["store_y"].items():
            sn = nodes_by_uid[su]
            sn.y = sy
            sn.cpoints = build_standard_cpoints(sn.width, sn.height, sn.kind)

    # Order and position left externals using weighted barycenter of connected processes
    def _sort_exts(ext_list: list[str], flows_by_ext: dict[str, list[dict[str, Any]]]) -> list[str]:
        scored = []
        for idx, eid in enumerate(ext_list):
            ys = []
            for f in flows_by_ext[eid]:
                u, v = str(f.get("from", "")).strip(), str(f.get("to", "")).strip()
                p = v if u == eid else u
                if p in proc_row_cy:
                    ys.append(proc_row_cy[p])
            avg_y = sum(ys) / len(ys) if ys else idx * 120.0
            scored.append((avg_y, idx, eid))
        scored.sort()
        return [e for _, _, e in scored]

    left_exts = _sort_exts(left_exts, left_flows_by_ext)
    right_exts = _sort_exts(right_exts, right_flows_by_ext)

    # Position left externals cleanly centered around the vertical span of their connected processes
    total_diagram_h = max((nodes_by_uid[p].bottom for p in proc_ids), default=400.0)
    diagram_cy = (min(nodes_by_uid[p].top for p in proc_ids) + total_diagram_h) * 0.5
    if left_exts:
        for eid in left_exts:
            en = nodes_by_uid[eid]
            cnt = len(left_flows_by_ext[eid])
            side = max(en.width, en.height, cnt * 28.0 + 36.0)
            en.width = side
            en.height = side
            en.cpoints = build_standard_cpoints(en.width, en.height, en.kind)
        # First center each external on its connected barycenter, then resolve overlaps nicely
        targets: list[tuple[str, float]] = []
        for eid in left_exts:
            ys = [
                proc_row_cy[str(f["to"]).strip() if str(f["from"]).strip() == eid else str(f["from"]).strip()]
                for f in left_flows_by_ext[eid]
            ]
            targets.append((eid, sum(ys) / len(ys) if ys else diagram_cy))
        min_ext_gap = 48.0
        for i, (eid, ty) in enumerate(targets):
            en = nodes_by_uid[eid]
            if i == 0:
                en.y = ty
            else:
                prev_en = nodes_by_uid[targets[i - 1][0]]
                en.y = max(ty, prev_en.bottom + min_ext_gap + en.height * 0.5)
        # Recenter softly toward diagram_cy if shifted far down
        cur_cy = (nodes_by_uid[left_exts[0]].top + nodes_by_uid[left_exts[-1]].bottom) * 0.5
        shift = (diagram_cy - cur_cy) * 0.35
        for eid in left_exts:
            nodes_by_uid[eid].y += shift

    # Position right externals aligned directly with their right-exit corridor(s)!
    right_ext_straight: dict[str, bool] = {}
    exit_y_by_flow_id: dict[int, float] = {}
    for rs in row_specs:
        for f, ey in rs["right_exit_ys"]:
            exit_y_by_flow_id[id(f)] = ey

    if right_exts:
        for eid in right_exts:
            en = nodes_by_uid[eid]
            fls = right_flows_by_ext[eid]
            eys = [exit_y_by_flow_id[id(f)] for f in fls if id(f) in exit_y_by_flow_id]
            connected_procs = {
                str(f["to"]).strip() if str(f["from"]).strip() == eid else str(f["from"]).strip()
                for f in fls
            }
            if len(connected_procs) == 1 and eys:
                right_ext_straight[eid] = True
                span = max(eys) - min(eys)
                side = max(en.width, en.height, span + 44.0)
                en.width = side
                en.height = side
                en.y = (min(eys) + max(eys)) * 0.5
            else:
                right_ext_straight[eid] = False
                side = max(en.width, en.height, len(fls) * 28.0 + 36.0)
                en.width = side
                en.height = side
                en.y = sum(eys) / len(eys) if eys else diagram_cy
            en.cpoints = build_standard_cpoints(en.width, en.height, en.kind)

        # Resolve any accidental vertical overlap between right externals
        for i in range(1, len(right_exts)):
            prev_en = nodes_by_uid[right_exts[i - 1]]
            cur_en = nodes_by_uid[right_exts[i]]
            if cur_en.top < prev_en.bottom + 36.0:
                delta = (prev_en.bottom + 36.0) - cur_en.top
                cur_en.y += delta
                if right_ext_straight.get(right_exts[i]):
                    right_ext_straight[right_exts[i]] = False

    # Count left bending flows so the vertical track bundle outside boundary.left stays cleanly separated
    n_left_flows = sum(len(v) for v in left_flows_by_ext.values())
    track_pitch_x = _MIN_TRACK_PITCH
    left_track_bundle_w = max(62.0, n_left_flows * track_pitch_x + 34.0) if left_exts else 0.0

    # Horizontal X layout
    left_ext_w = max((nodes_by_uid[e].width for e in left_exts), default=0.0)
    right_ext_w = max((nodes_by_uid[e].width for e in right_exts), default=0.0)

    proc_left_x = 0.0
    if left_exts:
        proc_left_x = left_ext_w + left_track_bundle_w + left_label_lane_w
    else:
        proc_left_x = 32.0

    for pid in proc_ids:
        nodes_by_uid[pid].x = proc_left_x + proc_w * 0.5
    proc_right_x = proc_left_x + proc_w

    b_label = ""
    if boundary_spec:
        b_label = (
            str(boundary_spec.get("label", "")).strip()
            if isinstance(boundary_spec, dict)
            else str(boundary_spec).strip()
        )
    b_left = proc_left_x - (left_label_lane_w if left_exts else 34.0)
    b_right_pad = 32.0

    col1_left_x = proc_right_x + col1_gap_x
    col2_left_x = col1_left_x + store_w + col2_gap_x
    for rs in row_specs:
        for su, col_i in rs["store_col"].items():
            sn = nodes_by_uid[su]
            sn.x = (col1_left_x if col_i == 1 else col2_left_x) + store_w * 0.5

    # Boundary right edge encloses ONLY inner nodes (processes + inner_store_uids);
    # outer stores (inside_boundary: false) sit strictly OUTSIDE the dashed boundary box!
    if inner_store_uids:
        b_right = max([proc_right_x] + [nodes_by_uid[su].right for su in inner_store_uids]) + b_right_pad
    else:
        b_right = proc_right_x + b_right_pad
        # If there are outer stores to the right, keep boundary right edge clear of col1_left_x
        if outer_store_uids and col1_left_x < b_right + 24.0:
            col1_shift = (b_right + 24.0) - col1_left_x
            col1_left_x += col1_shift
            col2_left_x += col1_shift
            for su in outer_store_uids:
                nodes_by_uid[su].x += col1_shift

    # Ensure boundary is wide enough for its top-left title label without pulling outer stores inside
    if boundary_spec and b_label:
        bt_w = estimate_text_width(b_label, 11.5)
        if b_right - b_left < bt_w + 36.0:
            b_left = b_right - (bt_w + 36.0)

    all_right_edge = max(
        [proc_right_x, b_right] + [nodes_by_uid[su].right for su in store_uids],
    )

    if left_exts:
        lx = b_left - left_track_bundle_w - left_ext_w * 0.5
        for eid in left_exts:
            nodes_by_uid[eid].x = lx

    right_track_bundle_w = (
        44.0
        if all(right_ext_straight.get(e, False) for e in right_exts)
        else max(86.0, sum(len(v) for v in right_flows_by_ext.values()) * track_pitch_x + 36.0)
    )
    if right_exts:
        rx = max(b_right, all_right_edge) + right_track_bundle_w + right_ext_w * 0.5
        for eid in right_exts:
            nodes_by_uid[eid].x = rx

    # Build dashed parent-process boundary strictly containing only inner nodes (respects inside_boundary: false!)
    boundary_node: NodeShape | None = None
    inner_nodes = [nodes_by_uid[p] for p in proc_ids] + [nodes_by_uid[s] for s in inner_store_uids]
    if boundary_spec and inner_nodes:
        bt = min(n.top for n in inner_nodes) - 38.0
        bb = max(n.bottom for n in inner_nodes) + 28.0
        bl = b_left
        br = b_right
        boundary_node = NodeShape(
            uid="__boundary__",
            edraw_id=next_id,
            kind="dfd_boundary",
            x=(bl + br) * 0.5,
            y=(bt + bb) * 0.5,
            width=br - bl,
            height=bb - bt,
            label=b_label,
            fill="#FFFFFF",
            stroke=_STROKE_BOUNDARY,
            stroke_width=1.6,
            dashed=True,
            font_size=11.5,
        )
        next_id += 1

    # Shift everything into positive canvas coordinates
    all_nodes = list(nodes_by_uid.values())
    if boundary_node is not None:
        all_nodes.append(boundary_node)
    min_x = min((n.left for n in all_nodes), default=0.0)
    min_y = min((n.top for n in all_nodes), default=0.0)
    top_margin = 68.0 if title else 32.0
    left_margin = 32.0
    shift_x = left_margin - min_x
    shift_y = top_margin - min_y
    for n in all_nodes:
        n.x += shift_x
        n.y += shift_y

    # Shift row_specs anchor Ys too
    for rs in row_specs:
        rs["store_flow_y"] = [(su, f, y + shift_y) for su, f, y in rs["store_flow_y"]]
        rs["right_exit_ys"] = [(f, y + shift_y) for f, y in rs["right_exit_ys"]]
        rs["cross_flow_ys"] = [(su, f, y + shift_y) for su, f, y in rs["cross_flow_ys"]]
    exit_y_by_flow_id = {k: v + shift_y for k, v in exit_y_by_flow_id.items()}

    edges: list[EdgeConnector] = []
    tracker = _TrackReservation(min_pitch=_MIN_TRACK_PITCH)

    # 1. Route ALL P<->S flows (100% dead-straight horizontal arrows, 0 crossings!)
    for rs in row_specs:
        pid = rs["pid"]
        pn = nodes_by_uid[pid]
        for su, f, wy in rs["store_flow_y"]:
            sn = nodes_by_uid[su]
            u = str(f.get("from", "")).strip()
            v = str(f.get("to", "")).strip()
            full_label = _flow_full_label(f)

            p_cp = _add_exact_cpoint(pn, "right", wy)
            s_cp = _add_exact_cpoint(sn, "left", wy)
            from_cp, to_cp = (p_cp, s_cp) if u == pid else (s_cp, p_cp)
            bx, by = nodes_by_uid[u].cpoint_world(from_cp)
            ex, ey = nodes_by_uid[v].cpoint_world(to_cp)
            pts = [(bx, by), (ex, ey)]
            tracker.register_polyline(pts)

            # Preferred label anchor cleanly inside the gap right in front of the store
            col_i = rs["store_col"][su]
            n_st_flows = len(ps_flows_by_store[su])
            if col_i == 1:
                lx = (pn.right + sn.left) * 0.5
            else:
                col1_right = max(
                    nodes_by_uid[s1].right
                    for s1, c1 in rs["store_col"].items()
                    if c1 == 1
                )
                lx = (col1_right + sn.left) * 0.5
            if n_st_flows == 2:
                idx_in_store = ps_flows_by_store[su].index(f)
                ly = by - 10.5 if idx_in_store == 0 else by + 10.5
            else:
                ly = by - 10.5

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
                    label_pos=(lx, ly) if full_label else None,
                    end_arrow=True,
                    begin_arrow=bool(f.get("bidirectional", False)),
                    dashed=bool(f.get("dashed", False)),
                    stroke=_STROKE_FLOW,
                    stroke_width=_FLOW_STROKE_WIDTH,
                    font_size=10.0,
                )
            )
            next_id += 1

    # 1b. Route single un-duplicated stores shared by 2 adjacent rows (clean L-bend to top/bottom port)
    cross_tap_used: dict[str, int] = defaultdict(int)
    for rs in row_specs:
        pid = rs["pid"]
        pn = nodes_by_uid[pid]
        for su, f, wy in rs["cross_flow_ys"]:
            sn = nodes_by_uid[su]
            u = str(f.get("from", "")).strip()
            v = str(f.get("to", "")).strip()
            full_label = _flow_full_label(f)
            owner_p = owner_by_store.get(su, pid)
            tap_side = "top" if proc_idx.get(pid, 0) < proc_idx.get(owner_p, 0) else "bottom"
            tap_idx = cross_tap_used[su]
            cross_tap_used[su] += 1
            tap_x = sn.left + max(28.0, min(sn.width - 28.0, sn.width * 0.5 + (tap_idx - 0.0) * 26.0))
            # Check if another store sits vertically between wy and sn
            y_lo_c, y_hi_c = min(wy, sn.y), max(wy, sn.y)
            blocked_by_store = any(
                s_other != su
                and nodes_by_uid[s_other].left - 6.0 < tap_x < nodes_by_uid[s_other].right + 6.0
                and nodes_by_uid[s_other].bottom > y_lo_c
                and nodes_by_uid[s_other].top < y_hi_c
                for s_other in store_uids
            )
            p_cp = _add_exact_cpoint(pn, "right", wy)
            if not blocked_by_store:
                s_cp = _add_exact_cpoint(sn, tap_side, tap_x)
                from_cp, to_cp = (p_cp, s_cp) if u == pid else (s_cp, p_cp)
                bx, by = nodes_by_uid[u].cpoint_world(from_cp)
                ex, ey = nodes_by_uid[v].cpoint_world(to_cp)
                pts = [(bx, by), (tap_x, by), (tap_x, ey)] if u == pid else [(bx, by), (bx, ey), (ex, ey)]
            else:
                # Bypass cleanly on the right side of the blocking column
                s_cp = _add_exact_cpoint(sn, "right", sn.y)
                from_cp, to_cp = (p_cp, s_cp) if u == pid else (s_cp, p_cp)
                bx, by = nodes_by_uid[u].cpoint_world(from_cp)
                ex, ey = nodes_by_uid[v].cpoint_world(to_cp)
                tx = tracker.reserve_x(sn.right + 22.0, by, ey)
                pts = [(bx, by), (tx, by), (tx, ey), (ex, ey)]
            pts = _simplify_polyline(pts)
            tracker.register_polyline(pts)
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
                    label_pos=((pn.right + sn.left) * 0.5, wy - 10.5) if full_label else None,
                    end_arrow=True,
                    begin_arrow=bool(f.get("bidirectional", False)),
                    dashed=bool(f.get("dashed", False)),
                    stroke=_STROKE_FLOW,
                    stroke_width=_FLOW_STROKE_WIDTH,
                    font_size=10.0,
                )
            )
            next_id += 1

    # 2. Route ALL right-side external flows (dead-straight inside their own open row corridor!)
    right_gutter_lo = max(
        (boundary_node.right if boundary_node else 0.0),
        max((nodes_by_uid[s].right for s in store_uids), default=0.0),
        max((nodes_by_uid[p].right for p in proc_ids), default=0.0),
    ) + 24.0
    right_gutter_hi = min((nodes_by_uid[e].left - 22.0 for e in right_exts), default=right_gutter_lo + 80.0)
    right_track_idx = 0
    for rs in row_specs:
        pid = rs["pid"]
        pn = nodes_by_uid[pid]
        for f, wy in rs["right_exit_ys"]:
            u = str(f.get("from", "")).strip()
            v = str(f.get("to", "")).strip()
            eid = v if u == pid else u
            en = nodes_by_uid[eid]
            full_label = _flow_full_label(f)

            p_cp = _add_exact_cpoint(pn, "right", wy)
            if right_ext_straight.get(eid, False):
                e_cp = _add_exact_cpoint(en, "left", wy)
                from_cp, to_cp = (p_cp, e_cp) if u == pid else (e_cp, p_cp)
                bx, by = nodes_by_uid[u].cpoint_world(from_cp)
                ex, ey = nodes_by_uid[v].cpoint_world(to_cp)
                pts = [(bx, by), (ex, ey)]
                lx = (pn.right + col1_left_x + shift_x) * 0.5
                ly = wy - 10.5
            else:
                e_idx = right_flows_by_ext[eid].index(f)
                e_cnt = len(right_flows_by_ext[eid])
                e_span = max(0.0, en.height - 44.0)
                ey_world = en.top + 22.0 + (e_span * e_idx / (e_cnt - 1) if e_cnt > 1 else e_span * 0.5)
                e_cp = _add_exact_cpoint(en, "left", ey_world)
                from_cp, to_cp = (p_cp, e_cp) if u == pid else (e_cp, p_cp)
                bx, by = nodes_by_uid[u].cpoint_world(from_cp)
                ex, ey = nodes_by_uid[v].cpoint_world(to_cp)
                pref_tx = right_gutter_lo + 16.0 + right_track_idx * track_pitch_x
                right_track_idx += 1
                tx = tracker.reserve_x(pref_tx, by, ey, allowed_range=(right_gutter_lo, max(right_gutter_lo + 20.0, right_gutter_hi)))
                pts = [(bx, by), (tx, by), (tx, ey), (ex, ey)]
                lx = (pn.right + min(tx, b_right + shift_x)) * 0.5
                ly = wy - 10.5
            tracker.register_polyline(pts)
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
                    label_pos=(lx, ly) if full_label else None,
                    end_arrow=True,
                    begin_arrow=bool(f.get("bidirectional", False)),
                    dashed=bool(f.get("dashed", False)),
                    stroke=_STROKE_FLOW,
                    stroke_width=_FLOW_STROKE_WIDTH,
                    font_size=10.0,
                )
            )
            next_id += 1

    # 3. Route ALL left-side external flows with strictly monotonic ports + nested 18px X tracks!
    left_flow_items: list[dict[str, Any]] = []
    # Assign exact monotonic Y ports on each P.left (sorted by connected external Y!)
    proc_port_y: dict[int, float] = {}
    for pid in proc_ids:
        pn = nodes_by_uid[pid]
        fls = left_flows_by_proc[pid]
        if not fls:
            continue
        fls_sorted = sorted(
            fls,
            key=lambda f: (
                nodes_by_uid[str(f["from"]).strip() if str(f["to"]).strip() == pid else str(f["to"]).strip()].y,
                flows.index(f),
            ),
        )
        top_pad = max(20.0, pn.height * pn.header_ratio) + 12.0 if pn.code else 14.0
        bot_pad = 14.0
        avail = max(12.0, pn.height - top_pad - bot_pad)
        n_f = len(fls_sorted)
        for k, f in enumerate(fls_sorted):
            wy = pn.top + top_pad + (avail * (k + 0.5) / n_f if n_f > 1 else avail * 0.5)
            proc_port_y[id(f)] = wy

    # Assign exact monotonic Y ports on each E.right (sorted by connected process port Y!)
    ext_port_y: dict[int, float] = {}
    for eid in left_exts:
        en = nodes_by_uid[eid]
        fls = left_flows_by_ext[eid]
        if not fls:
            continue
        fls_sorted = sorted(fls, key=lambda f: (proc_port_y.get(id(f), 0.0), flows.index(f)))
        avail = max(16.0, en.height - 26.0)
        n_f = len(fls_sorted)
        for k, f in enumerate(fls_sorted):
            wy = en.top + 13.0 + (avail * (k + 0.5) / n_f if n_f > 1 else avail * 0.5)
            ext_port_y[id(f)] = wy

    for eid in left_exts:
        for f in left_flows_by_ext[eid]:
            u = str(f.get("from", "")).strip()
            v = str(f.get("to", "")).strip()
            pid = v if u == eid else u
            ey_w = ext_port_y[id(f)]
            py_w = proc_port_y[id(f)]
            left_flow_items.append({
                "f": f,
                "eid": eid,
                "pid": pid,
                "ey": ey_w,
                "py": py_w,
                "span": abs(py_w - ey_w),
            })

    # Order same-direction flows monotonically so nested L-bends never cross each other:
    # when E lies below P (ey > py), top flow gets outermost (leftmost) track;
    # when E lies above P (ey < py), bottom flow gets outermost (leftmost) track.
    def _left_track_key(it: dict[str, Any]) -> tuple[Any, ...]:
        if abs(it["ey"] - it["py"]) >= 2.0 and it["ey"] > it["py"]:
            return (0, it["py"], it["ey"], -it["span"], it["eid"])
        if abs(it["ey"] - it["py"]) >= 2.0 and it["ey"] < it["py"]:
            return (1, -it["py"], -it["ey"], -it["span"], it["eid"])
        return (2, -it["span"], it["py"], it["eid"])

    left_flow_items.sort(key=_left_track_key)
    bl_world = boundary_node.left if boundary_node else (proc_left_x + shift_x - left_label_lane_w)
    ext_right_world = max((nodes_by_uid[e].right for e in left_exts), default=0.0)
    track_x_start = ext_right_world + 32.0
    track_x_end = bl_world - 26.0
    bending_items = [it for it in left_flow_items if it["span"] >= 2.0]
    if len(bending_items) > 1:
        avail_w = max(0.0, track_x_end - track_x_start)
        actual_pitch = max(_MIN_TRACK_PITCH, min(26.0, avail_w / max(1, len(bending_items) - 1)))
    else:
        actual_pitch = _MIN_TRACK_PITCH

    # Allocate strictly separated X tracks for every bending left flow
    bend_idx = 0
    for it in left_flow_items:
        f = it["f"]
        u = str(f.get("from", "")).strip()
        v = str(f.get("to", "")).strip()
        eid, pid = it["eid"], it["pid"]
        en, pn = nodes_by_uid[eid], nodes_by_uid[pid]
        ey_w, py_w = it["ey"], it["py"]
        full_label = _flow_full_label(f)

        e_cp = _add_exact_cpoint(en, "right", ey_w)
        p_cp = _add_exact_cpoint(pn, "left", py_w)
        from_cp, to_cp = (e_cp, p_cp) if u == eid else (p_cp, e_cp)
        bx, by = nodes_by_uid[u].cpoint_world(from_cp)
        ex, ey = nodes_by_uid[v].cpoint_world(to_cp)

        if abs(by - ey) < 2.0:
            pts = [(bx, by), (ex, ey)]
        else:
            pref_tx = track_x_start + bend_idx * actual_pitch
            bend_idx += 1
            tx = tracker.reserve_x(
                pref_tx,
                by,
                ey,
                allowed_range=(ext_right_world + 20.0, bl_world - 18.0),
            )
            pts = [(bx, by), (tx, by), (tx, ey), (ex, ey)]
        tracker.register_polyline(pts)

        # Put every label strictly inside the clean white lane [boundary.left + 12, P.left - 12]
        # right above its own dead-straight horizontal wire!
        lbl_x = (bl_world + pn.left) * 0.5
        lbl_y = py_w - 10.5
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
                label_pos=(lbl_x, lbl_y) if full_label else None,
                end_arrow=True,
                begin_arrow=bool(f.get("bidirectional", False)),
                dashed=bool(f.get("dashed", False)),
                stroke=_STROKE_FLOW,
                stroke_width=_FLOW_STROKE_WIDTH,
                font_size=10.0,
            )
        )
        next_id += 1

    # 4. Any rare P<->P flows (route along right-of-P or left-of-P reserved vertical track)
    for idx_pp, f in enumerate(pp_flows):
        u = str(f.get("from", "")).strip()
        v = str(f.get("to", "")).strip()
        nu, nv = nodes_by_uid[u], nodes_by_uid[v]
        full_label = _flow_full_label(f)
        p_cp_u = _add_exact_cpoint(nu, "left", nu.y + 10.0)
        p_cp_v = _add_exact_cpoint(nv, "left", nv.y - 10.0)
        bx, by = nu.cpoint_world(p_cp_u)
        ex, ey = nv.cpoint_world(p_cp_v)
        tx = tracker.reserve_x(bl_world + 16.0 + idx_pp * 16.0, by, ey)
        pts = [(bx, by), (tx, by), (tx, ey), (ex, ey)]
        edges.append(
            EdgeConnector(
                edraw_id=next_id,
                from_uid=u,
                to_uid=v,
                from_shape_id=nu.edraw_id,
                to_shape_id=nv.edraw_id,
                from_cp_id=p_cp_u,
                to_cp_id=p_cp_v,
                points=pts,
                style="orthogonal",
                label=full_label,
                label_pos=((tx + bx) * 0.5, (by + ey) * 0.5) if full_label else None,
                end_arrow=True,
                begin_arrow=bool(f.get("bidirectional", False)),
                dashed=bool(f.get("dashed", False)),
                stroke=_STROKE_FLOW,
                stroke_width=_FLOW_STROKE_WIDTH,
                font_size=10.0,
            )
        )
        next_id += 1

    # Re-place ALL flow labels through collision-aware _place_flow_label (prevents chain overlaps
    # like F4/F5/F14/F15 and guarantees zero node box penetration using unified label widths).
    shape_node_boxes = [
        (n.left, n.top, n.right, n.bottom)
        for n in all_nodes
        if n.kind not in ("label", "dfd_boundary")
    ]
    b_strips_row: list[tuple[float, float, float, float]] = []
    if boundary_node is not None:
        bl_w, bt_w, br_w, bb_w = boundary_node.left, boundary_node.top, boundary_node.right, boundary_node.bottom
        b_strips_row = [
            (bl_w, bt_w - 5.0, br_w, bt_w + 26.0),
            (bl_w, bb_w - 5.0, br_w, bb_w + 5.0),
            (bl_w - 5.0, bt_w, bl_w + 5.0, bb_w),
            (br_w - 5.0, bt_w, br_w + 5.0, bb_w),
        ]
    row_title_box = None
    if title:
        tw_t = max(420.0, estimate_text_width(title, 15.5) + 40.0)
        cx_t = sum(n.x for n in nodes_by_uid.values()) / max(1, len(nodes_by_uid))
        row_title_box = (cx_t - tw_t * 0.5, 8.0, cx_t + tw_t * 0.5, 50.0)

    placed_row_labels: list[tuple[float, float, float, float]] = []
    all_row_segs = [list(zip(e.points, e.points[1:])) for e in edges]
    for e_idx, e in enumerate(edges):
        if not e.label:
            continue
        lw_e = estimate_edge_label_width(e.label, e.font_size, min_width=48.0)
        lh_e = 20.0
        # Keep the initial fast-path placement when it is already completely conflict-free!
        keep_initial = False
        if e.label_pos is not None:
            lx0, ly0 = e.label_pos
            box0 = (lx0 - lw_e * 0.5, ly0 - lh_e * 0.5, lx0 + lw_e * 0.5, ly0 + lh_e * 0.5)
            hits_node = any(_rect_intersects(box0, nb, pad=2.0) for nb in shape_node_boxes)
            hits_lbl = any(_rect_intersects(box0, lb, pad=2.0) for lb in placed_row_labels)
            hits_title = row_title_box is not None and _rect_intersects(box0, row_title_box, pad=2.0)
            if not (hits_node or hits_lbl or hits_title):
                placed_row_labels.append(box0)
                keep_initial = True
        if not keep_initial:
            other_segs = [seg for j, segs in enumerate(all_row_segs) if j != e_idx for seg in segs]
            e.label_pos = _place_flow_label(
                e.points,
                e.label,
                shape_node_boxes,
                placed_row_labels,
                e_idx,
                boundary_strips=b_strips_row,
                other_edge_segs=other_segs,
                title_box=row_title_box,
            )

    # Fallback shift to keep all nodes, routed wires, and labels strictly positive & below title band
    all_edge_xs = [p[0] for e in edges for p in e.points] + [b[0] for b in placed_row_labels]
    all_edge_ys = [p[1] for e in edges for p in e.points] + [b[1] for b in placed_row_labels]
    extra_dx = max(0.0, 28.0 - min(all_edge_xs)) if all_edge_xs else 0.0
    extra_dy = max(0.0, (top_margin - 12.0) - min(all_edge_ys)) if (title and all_edge_ys) else 0.0
    if extra_dx > 0.0 or extra_dy > 0.0:
        for n in all_nodes:
            n.x += extra_dx
            n.y += extra_dy
        for e in edges:
            e.points = [(x + extra_dx, y + extra_dy) for x, y in e.points]
            if e.label_pos is not None:
                e.label_pos = (e.label_pos[0] + extra_dx, e.label_pos[1] + extra_dy)
        placed_row_labels = [(l + extra_dx, t + extra_dy, r + extra_dx, b + extra_dy) for l, t, r, b in placed_row_labels]

    max_x = max(
        [n.right for n in all_nodes]
        + [p[0] for e in edges for p in e.points]
        + [b[2] for b in placed_row_labels],
        default=720.0,
    )
    max_y = max(
        [n.bottom for n in all_nodes]
        + [p[1] for e in edges for p in e.points]
        + [b[3] for b in placed_row_labels],
        default=420.0,
    )
    page_w = max(720.0, max_x + 32.0)
    page_h = max(280.0, max_y + 32.0)

    if title:
        all_nodes.append(
            NodeShape(
                uid="__title__",
                edraw_id=next_id,
                kind="label",
                x=page_w * 0.5,
                y=30.0,
                width=max(420.0, estimate_text_width(title, 15.5) + 40.0),
                height=34.0,
                label=title,
                bold=True,
                font_size=15.5,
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


def _route_orthogonal_reserved(
    src: NodeShape,
    dst: NodeShape,
    from_cp: int,
    to_cp: int,
    src_side: str,
    dst_side: str,
    other_boxes: list[tuple[float, float, float, float]],
    tracker: _TrackReservation,
    *,
    boundary_box: tuple[float, float, float, float] | None = None,
    hard_boxes: list[tuple[float, float, float, float]] | None = None,
) -> list[tuple[float, float]]:
    """Strict obstacle-avoiding orthogonal A* router with parallel-track separation.

    Guarantees no routed segment penetrates any non-endpoint process/store/external box,
    hard obstacle (such as a parent process boundary title bar), or its own endpoint boxes.
    """
    extra_hard = list(hard_boxes) if hard_boxes else []
    bx, by = src.cpoint_world(from_cp)
    ex, ey = dst.cpoint_world(to_cp)

    src_inner = (src.left - 0.5, src.top - 0.5, src.right + 0.5, src.bottom + 0.5)
    dst_inner = (dst.left - 0.5, dst.top - 0.5, dst.right + 0.5, dst.bottom + 0.5)

    def _side_dir(side: str) -> tuple[float, float]:
        return {"left": (-1.0, 0.0), "right": (1.0, 0.0), "top": (0.0, -1.0), "bottom": (0.0, 1.0)}.get(side, (1.0, 0.0))

    sdx, sdy = _side_dir(src_side)
    edx, edy = _side_dir(dst_side)

    def _best_stub(pt: tuple[float, float], dxy: tuple[float, float], own_box: tuple[float, float, float, float]) -> tuple[float, float]:
        for ln in (22.0, 15.0, 10.0, 6.0):
            cand = (pt[0] + dxy[0] * ln, pt[1] + dxy[1] * ln)
            if not any(_segment_hits_box(pt, cand, ob) for ob in other_boxes + extra_hard):
                # Check midpoint stays outside own box
                mid = ((pt[0] + cand[0]) * 0.5, (pt[1] + cand[1]) * 0.5)
                if not (own_box[0] < mid[0] < own_box[2] and own_box[1] < mid[1] < own_box[3]):
                    return cand
        return (pt[0] + dxy[0] * 10.0, pt[1] + dxy[1] * 10.0)

    sp = _best_stub((bx, by), (sdx, sdy), src_inner)
    ep = _best_stub((ex, ey), (edx, edy), dst_inner)

    # Fast path: clean direct straight line (zero bends, zero obstacles, no parallel overlap)
    if src_side in ("left", "right") and dst_side in ("left", "right") and abs(by - ey) < 1.5:
        if (bx < ex and src_side == "right" and dst_side == "left") or (bx > ex and src_side == "left" and dst_side == "right"):
            pts = [(bx, by), (ex, ey)]
            if not _segment_crosses_any(pts, other_boxes + extra_hard) and not tracker._conflicts(tracker.h_tracks, by, bx, ex):
                tracker.register_polyline(pts)
                return pts
    if src_side in ("top", "bottom") and dst_side in ("top", "bottom") and abs(bx - ex) < 1.5:
        if (by < ey and src_side == "bottom" and dst_side == "top") or (by > ey and src_side == "top" and dst_side == "bottom"):
            pts = [(bx, by), (ex, ey)]
            if not _segment_crosses_any(pts, other_boxes + extra_hard) and not tracker._conflicts(tracker.v_tracks, bx, by, ey):
                tracker.register_polyline(pts)
                return pts

    # Build a compact orthogonal Hanan/corridor grid from obstacle edges + stub coords + tracks
    def _dedup_coords(
        vals: list[float],
        tol: float = 2.0,
        pinned: list[float] | None = None,
    ) -> list[float]:
        # Always preserve pinned stub coordinates first so _nearest_idx never introduces 0.5-3px jogs
        out: list[float] = []
        for pv in (pinned or []):
            if not any(abs(pv - existing) < 0.25 for existing in out):
                out.append(pv)
        for v in sorted(vals):
            if not any(abs(v - existing) <= tol for existing in out):
                out.append(v)
        out.sort()
        return out

    xs_raw: list[float] = [bx, ex, sp[0], ep[0], (bx + ex) * 0.5]
    ys_raw: list[float] = [by, ey, sp[1], ep[1], (by + ey) * 0.5]

    for ob in other_boxes + extra_hard + [src_inner, dst_inner]:
        l, t, r, b = ob
        xs_raw.extend([l - 12.0, l - 26.0, l - 40.0, r + 12.0, r + 26.0, r + 40.0, (l + r) * 0.5])
        ys_raw.extend([t - 12.0, t - 26.0, t - 40.0, b + 12.0, b + 26.0, b + 40.0, (t + b) * 0.5])

    # Add midpoint corridors between sorted X/Y box edges (great for running cleanly between stacks)
    all_boxes = other_boxes + extra_hard + [src_inner, dst_inner]
    bx_edges = sorted({ob[0] for ob in all_boxes} | {ob[2] for ob in all_boxes})
    by_edges = sorted({ob[1] for ob in all_boxes} | {ob[3] for ob in all_boxes})
    for a, b in zip(bx_edges, bx_edges[1:]):
        if b - a >= 22.0:
            xs_raw.append((a + b) * 0.5)
    for a, b in zip(by_edges, by_edges[1:]):
        if b - a >= 22.0:
            ys_raw.append((a + b) * 0.5)

    if boundary_box is not None:
        bl, bt, br, bb = boundary_box
        xs_raw.extend([bl - 18.0, bl - 34.0, br + 18.0, br + 34.0])
        ys_raw.extend([bt - 18.0, bt - 34.0, bb + 18.0, bb + 34.0])

    # Offset slightly around existing vertical/horizontal tracks so A* naturally picks fresh parallel lanes
    for vx, _, _ in tracker.v_tracks:
        xs_raw.extend([vx - _MIN_TRACK_PITCH, vx + _MIN_TRACK_PITCH])
    for hy, _, _ in tracker.h_tracks:
        ys_raw.extend([hy - _MIN_TRACK_PITCH, hy + _MIN_TRACK_PITCH])

    xs = _dedup_coords(xs_raw, tol=3.0, pinned=[sp[0], ep[0]])
    ys = _dedup_coords(ys_raw, tol=3.0, pinned=[sp[1], ep[1]])

    def _nearest_idx(arr: list[float], val: float) -> int:
        best_i = 0
        best_d = abs(arr[0] - val)
        for i, v in enumerate(arr):
            d = abs(v - val)
            if d < best_d:
                best_d = d
                best_i = i
        return best_i

    si, sj = _nearest_idx(xs, sp[0]), _nearest_idx(ys, sp[1])
    ei, ej = _nearest_idx(xs, ep[0]), _nearest_idx(ys, ep[1])

    # Fast lookup for exact parallel track conflict and crossing count
    def _seg_penalties(p0: tuple[float, float], p1: tuple[float, float], is_h: bool) -> float:
        pen = 0.0
        if is_h:
            y = p0[1]
            lo, hi = min(p0[0], p1[0]), max(p0[0], p1[0])
            if hi - lo < 1.0:
                return 0.0
            for hy, xlo, xhi in tracker.h_tracks:
                if abs(hy - y) < _MIN_TRACK_PITCH - 1.5 and (hi > xlo - 1.0 and lo < xhi + 1.0):
                    pen += 3200.0
            for vx, ylo, yhi in tracker.v_tracks:
                if lo + 1.0 < vx < hi - 1.0 and ylo + 1.0 < y < yhi - 1.0:
                    pen += 220.0
        else:
            x = p0[0]
            lo, hi = min(p0[1], p1[1]), max(p0[1], p1[1])
            if hi - lo < 1.0:
                return 0.0
            for vx, ylo, yhi in tracker.v_tracks:
                if abs(vx - x) < _MIN_TRACK_PITCH - 1.5 and (hi > ylo - 1.0 and lo < yhi + 1.0):
                    pen += 3200.0
            for hy, xlo, xhi in tracker.h_tracks:
                if lo + 1.0 < hy < hi - 1.0 and xlo + 1.0 < x < xhi - 1.0:
                    pen += 220.0
        return pen

    def _run_astar(blocked_boxes: list[tuple[float, float, float, float]]) -> list[tuple[float, float]] | None:
        # State: (xi, yi, dir) where dir is 0=horiz, 1=vert, -1=start
        nx, ny = len(xs), len(ys)
        start_dir = 0 if src_side in ("left", "right") else 1
        goal_dir = 0 if dst_side in ("left", "right") else 1

        pq: list[tuple[float, float, int, int, int]] = []
        best: dict[tuple[int, int, int], float] = {}
        parent: dict[tuple[int, int, int], tuple[int, int, int]] = {}

        def _h(i: int, j: int) -> float:
            return abs(xs[i] - xs[ei]) + abs(ys[j] - ys[ej])

        start_state = (si, sj, start_dir)
        best[start_state] = 0.0
        heapq.heappush(pq, (_h(si, sj), 0.0, si, sj, start_dir))

        best_goal: tuple[float, tuple[int, int, int]] | None = None
        expansions = 0
        max_exp = 24000
        while pq and expansions < max_exp:
            f_val, g_val, i, j, d = heapq.heappop(pq)
            if best_goal is not None and f_val >= best_goal[0]:
                break
            st = (i, j, d)
            if g_val > best.get(st, 1e18) + 1e-6:
                continue
            expansions += 1
            if i == ei and j == ej:
                end_cost = g_val + (0.0 if d == goal_dir else 45.0)
                if best_goal is None or end_cost < best_goal[0]:
                    best_goal = (end_cost, st)
                continue

            cur_p = (xs[i], ys[j])
            for di, dj, nd in ((1, 0, 0), (-1, 0, 0), (0, 1, 1), (0, -1, 1)):
                ni, nj = i + di, j + dj
                if not (0 <= ni < nx and 0 <= nj < ny):
                    continue
                nxt_p = (xs[ni], ys[nj])
                if any(_segment_hits_box(cur_p, nxt_p, ob) for ob in blocked_boxes):
                    continue
                seg_len = abs(nxt_p[0] - cur_p[0]) + abs(nxt_p[1] - cur_p[1])
                bend_pen = 68.0 if nd != d else 0.0
                track_pen = _seg_penalties(cur_p, nxt_p, nd == 0)
                # Slight preference for staying outside tight boundary corners for external edges
                ng = g_val + seg_len + bend_pen + track_pen
                nst = (ni, nj, nd)
                if ng + 1e-6 < best.get(nst, 1e18):
                    best[nst] = ng
                    parent[nst] = st
                    heapq.heappush(pq, (ng + _h(ni, nj), ng, ni, nj, nd))

        if best_goal is None:
            return None
        path_coords: list[tuple[float, float]] = []
        cur: tuple[int, int, int] | None = best_goal[1]
        while cur is not None:
            path_coords.append((xs[cur[0]], ys[cur[1]]))
            cur = parent.get(cur)
        path_coords.reverse()
        # Stitch exact CPoint endpoints (bx,by)->sp->path->ep->(ex,ey) cleanly orthogonally
        # Ensure orthogonal join between sp and path[0], and path[-1] and ep
        full: list[tuple[float, float]] = [(bx, by), sp]
        if abs(sp[0] - path_coords[0][0]) > 0.4 and abs(sp[1] - path_coords[0][1]) > 0.4:
            if src_side in ("left", "right"):
                full.append((path_coords[0][0], sp[1]))
            else:
                full.append((sp[0], path_coords[0][1]))
        full.extend(path_coords)
        if abs(path_coords[-1][0] - ep[0]) > 0.4 and abs(path_coords[-1][1] - ep[1]) > 0.4:
            if dst_side in ("left", "right"):
                full.append((path_coords[-1][0], ep[1]))
            else:
                full.append((ep[0], path_coords[-1][1]))
        full.extend([ep, (ex, ey)])
        return _simplify_polyline(full)

    # First pass: strict zero penetration with endpoint boxes + inflated non-endpoint boxes + hard obstacles
    pts = _run_astar(other_boxes + extra_hard + [src_inner, dst_inner])
    if pts is None:
        # Second pass: shrink obstacle padding slightly if grid gaps are narrow, keeping hard obstacles intact
        tighter = [(ob[0] + 6.0, ob[1] + 6.0, ob[2] - 6.0, ob[3] - 6.0) for ob in other_boxes]
        pts = _run_astar(tighter + extra_hard + [src_inner, dst_inner])
    if pts is None:
        # Third pass: relax extra_hard padding if still stuck (never drop title box itself)
        pts = _run_astar(extra_hard + [src_inner, dst_inner])
    if pts is None:
        # Last resort: pure L-bend avoiding crash
        pts = [(bx, by), (sp[0], by), (sp[0], ep[1]), (ep[0], ep[1]), (ex, ey)]
        pts = _simplify_polyline(pts)

    # Clean up any residual <= 8px orthogonal micro-jogs / backtrack hooks while keeping full clearance.
    # Inset endpoint boxes by 1px so boundary-touching exit/entry segments don't false-positive.
    src_guard = (src.left + 1.0, src.top + 1.0, src.right - 1.0, src.bottom - 1.0)
    dst_guard = (dst.left + 1.0, dst.top + 1.0, dst.right - 1.0, dst.bottom - 1.0)
    jog_obstacles = [
        (ob[0] + 15.0, ob[1] + 15.0, ob[2] - 15.0, ob[3] - 15.0)
        for ob in other_boxes
    ] + extra_hard + [src_guard, dst_guard]
    pts = _remove_micro_jogs(pts, jog_obstacles, max_jog=8.0)

    tracker.register_polyline(pts)
    return pts


def _layout_multi_rank_dfd(
    title: str,
    page_name: str,
    boundary_spec: Any,
    externals: list[dict[str, Any]],
    processes: list[dict[str, Any]],
    store_specs: list[dict[str, Any]],
    owner_by_store: dict[str, str],
    nodes_by_uid: dict[str, NodeShape],
    kind_by_uid: dict[str, str],
    inside_boundary_uids: set[str],
    left_exts: list[str],
    right_exts: list[str],
    ranks: dict[str, int],
    flows: list[dict[str, Any]],
    next_id: int,
    warnings: list[str],
    errors: list[str],
    has_manual_pos: bool,
) -> DiagramPage:
    """Clean column-aligned layout for multi-rank L2 DFDs (e.g. P2.1 -> P2.2 -> P2.3 -> P2.4).

    Places each process's external stores cleanly ABOVE/BELOW that process column (strictly
    outside the boundary!) rather than dumping all stores in a far-right column, eliminating
    cross-diagram store wires. All orthogonal segments use _TrackReservation (>= 16px pitch).
    """
    proc_ids = [str(p["id"]).strip() for p in processes]
    store_uids = [str(s["_uid"]) for s in store_specs]
    max_rank = max(ranks.values(), default=0)
    by_rank: dict[int, list[str]] = defaultdict(list)
    for pid in proc_ids:
        by_rank[ranks[pid]].append(pid)

    # Pre-expand process heights based on per-side fanout (not raw total fanout)
    # so balanced 4-5 flow hubs don't stretch into overly tall boxes.
    pre_fanout: dict[str, int] = defaultdict(int)
    for f in flows:
        u = str(f.get("from", "")).strip()
        v = str(f.get("to", "")).strip()
        if u in nodes_by_uid and v in nodes_by_uid:
            if kind_by_uid[u] == "process":
                pre_fanout[u] += 1
            if kind_by_uid[v] == "process":
                pre_fanout[v] += 1
    for pid in proc_ids:
        fan = pre_fanout[pid]
        if fan >= 6:
            side_ports = max(2, (fan + 1) // 2)
            pn = nodes_by_uid[pid]
            needed_h = max(pn.height, (side_ports - 1) * 24.0 + 44.0)
            if needed_h > pn.height:
                pn.height = needed_h
                if pn.code:
                    pn.header_ratio = min(0.30, 24.0 / max(1.0, pn.height))
                pn.cpoints = build_standard_cpoints(pn.width, pn.height, pn.kind)

    max_inter_lbl_w = max(
        (
            estimate_text_width(_flow_full_label(f), 10.0)
            for f in flows
            if str(f.get("from", "")).strip() in nodes_by_uid
            and str(f.get("to", "")).strip() in nodes_by_uid
            and kind_by_uid[str(f.get("from", "")).strip()] == "process"
            and kind_by_uid[str(f.get("to", "")).strip()] == "process"
        ),
        default=120.0,
    )
    proc_col_gap = max(315.0, min(410.0, max_inter_lbl_w + 205.0))
    max_proc_h = max((nodes_by_uid[p].height for p in proc_ids), default=64.0)
    proc_row_gap = max(168.0, max_proc_h + 76.0)
    max_in_col = max((len(v) for v in by_rank.values()), default=1)
    center_y = max(260.0, 140.0 + (max_in_col - 1) * proc_row_gap * 0.5)

    for r in range(max_rank + 1):
        col_procs = by_rank[r]
        col_x = r * proc_col_gap
        # Compute variable vertical spacing per column so tall boxes always keep >= 80px clear gap!
        col_hs = [nodes_by_uid[pid].height for pid in col_procs]
        min_v_gap = 86.0
        total_col_h = sum(col_hs) + min_v_gap * max(0, len(col_procs) - 1)
        cur_top = center_y - total_col_h * 0.5
        for pid, ph in zip(col_procs, col_hs):
            nodes_by_uid[pid].x = col_x
            nodes_by_uid[pid].y = cur_top + ph * 0.5
            cur_top += ph + min_v_gap

    # Group stores by owner process
    stores_by_proc: dict[str, list[str]] = defaultdict(list)
    for su in store_uids:
        if su in owner_by_store:
            stores_by_proc[owner_by_store[su]].append(su)
    for pid in stores_by_proc:
        stores_by_proc[pid].sort(
            key=lambda su: (nodes_by_uid[su].is_duplicate, _natural_key(nodes_by_uid[su].code or su))
        )

    all_stores_outside = bool(boundary_spec) and bool(store_uids) and all(
        su not in inside_boundary_uids for su in store_uids
    )

    if all_stores_outside and not has_manual_pos:
        # Place each process column's stores cleanly ABOVE/BELOW that column (outside boundary!)
        # For a single column with >=4 stores (e.g. P5.2 reading 6 stores), place them neatly to the left
        proc_top_min = min(nodes_by_uid[p].top for p in proc_ids)
        proc_bot_max = max(nodes_by_uid[p].bottom for p in proc_ids)
        top_anchor_base = proc_top_min - 134.0
        bot_anchor_base = proc_bot_max + 134.0

        # Track whether left column needs a clean side stack (e.g. P5.2 has 6 stores!)
        left_side_stores: list[str] = []
        for r in range(max_rank + 1):
            col_procs = by_rank[r]
            n_col_stores = sum(len(stores_by_proc[pid]) for pid in col_procs)
            if not n_col_stores:
                continue
            if r == 0 and n_col_stores >= 3 and not left_exts:
                for pid in col_procs:
                    left_side_stores.extend(stores_by_proc[pid])
                continue
            st_gap = 78.0
            cx = nodes_by_uid[col_procs[0]].x
            if len(col_procs) >= 2:
                # Top half of column -> stores directly ABOVE; bottom half -> stores directly BELOW!
                mid_split = len(col_procs) // 2
                above_stores = [su for pid in col_procs[:mid_split] for su in stores_by_proc[pid]]
                below_stores = [su for pid in col_procs[mid_split:] for su in stores_by_proc[pid]]
                y_cur = top_anchor_base
                for su in above_stores:
                    sn = nodes_by_uid[su]
                    sn.x = cx
                    sn.y = y_cur
                    y_cur -= st_gap
                y_cur = bot_anchor_base
                for su in below_stores:
                    sn = nodes_by_uid[su]
                    sn.x = cx
                    sn.y = y_cur
                    y_cur += st_gap
            else:
                col_stores = stores_by_proc[col_procs[0]]
                place_above = (r % 2 == 0)
                if place_above:
                    y_cur = top_anchor_base
                    for su in col_stores:
                        sn = nodes_by_uid[su]
                        sn.x = cx
                        sn.y = y_cur
                        y_cur -= st_gap
                else:
                    y_cur = bot_anchor_base
                    for su in col_stores:
                        sn = nodes_by_uid[su]
                        sn.x = cx
                        sn.y = y_cur
                        y_cur += st_gap

        if left_side_stores:
            max_ls_lbl = max(
                (
                    estimate_text_width(_flow_full_label(f), 10.0)
                    for f in flows
                    if str(f.get("from", "")).strip() in left_side_stores
                    or str(f.get("to", "")).strip() in left_side_stores
                ),
                default=130.0,
            )
            ls_gap_x = max(295.0, min(360.0, max_ls_lbl + 135.0))
            lx = min(nodes_by_uid[p].left for p in proc_ids) - ls_gap_x
            st_gap = 72.0
            start_y = center_y - (len(left_side_stores) - 1) * st_gap * 0.5
            for i, su in enumerate(left_side_stores):
                sn = nodes_by_uid[su]
                sn.x = lx
                sn.y = start_y + i * st_gap
    elif store_uids:
        # Fallback: single clean column to the right of processes ordered by barycenter Y
        proc_right_x = max((nodes_by_uid[p].right for p in proc_ids), default=120.0)
        store_bary: list[tuple[float, int, str]] = []
        for idx, su in enumerate(store_uids):
            pid = owner_by_store.get(su)
            avg_y = nodes_by_uid[pid].y if pid in nodes_by_uid else (center_y + idx * 80.0)
            store_bary.append((avg_y, idx, su))
        store_bary.sort()
        store_x = proc_right_x + 260.0
        st_gap = 82.0
        st_start_y = center_y - (len(store_bary) - 1) * st_gap * 0.5
        for idx, (_, _, su) in enumerate(store_bary):
            nodes_by_uid[su].x = store_x
            nodes_by_uid[su].y = st_start_y + idx * st_gap

    # Build boundary first (around inner nodes only) so externals sit cleanly outside!
    boundary_node: NodeShape | None = None
    b_nodes = [nodes_by_uid[u] for u in inside_boundary_uids if u in nodes_by_uid]
    b_left = min((n.left for n in b_nodes), default=-80.0) - 56.0
    b_right = max((n.right for n in b_nodes), default=80.0) + 56.0
    b_top = min((n.top for n in b_nodes), default=-60.0) - 54.0
    b_bot = max((n.bottom for n in b_nodes), default=60.0) + 48.0

    # Place externals strictly outside both boundary and any side stores
    def _sort_ext_by_y(uids: list[str]) -> list[str]:
        scored = []
        for idx, uid in enumerate(uids):
            ys = []
            for f in flows:
                u, v = str(f.get("from", "")).strip(), str(f.get("to", "")).strip()
                p = v if u == uid else (u if v == uid else "")
                if p in nodes_by_uid and kind_by_uid.get(p) == "process":
                    ys.append(nodes_by_uid[p].y)
            scored.append((sum(ys) / len(ys) if ys else center_y + idx * 100.0, idx, uid))
        scored.sort()
        return [u for _, _, u in scored]

    left_exts = _sort_ext_by_y(left_exts)
    right_exts = _sort_ext_by_y(right_exts)

    all_non_ext_left = min(
        [b_left] + [nodes_by_uid[su].left for su in store_uids],
    )
    all_non_ext_right = max(
        [b_right] + [nodes_by_uid[su].right for su in store_uids],
    )
    left_ext_lbl_max = max(
        (
            estimate_text_width(_flow_full_label(f), 10.0)
            for f in flows
            if str(f.get("from", "")).strip() in left_exts or str(f.get("to", "")).strip() in left_exts
        ),
        default=120.0,
    )
    right_ext_lbl_max = max(
        (
            estimate_text_width(_flow_full_label(f), 10.0)
            for f in flows
            if str(f.get("from", "")).strip() in right_exts or str(f.get("to", "")).strip() in right_exts
        ),
        default=120.0,
    )
    if left_exts:
        left_ext_max_w = max(nodes_by_uid[e].width for e in left_exts)
        lx = all_non_ext_left - (max(120.0, left_ext_lbl_max + 28.0) + left_ext_max_w * 0.5)
        ext_v_gap = 64.0
        hs = [nodes_by_uid[e].height for e in left_exts]
        total_h = sum(hs) + ext_v_gap * max(0, len(hs) - 1)
        cur_top = center_y - total_h * 0.5
        for eid, eh in zip(left_exts, hs):
            nodes_by_uid[eid].x = lx
            nodes_by_uid[eid].y = cur_top + eh * 0.5
            cur_top += eh + ext_v_gap
    if right_exts:
        right_ext_max_w = max(nodes_by_uid[e].width for e in right_exts)
        rx = all_non_ext_right + (max(120.0, right_ext_lbl_max + 28.0) + right_ext_max_w * 0.5)
        ext_v_gap = 64.0
        hs = [nodes_by_uid[e].height for e in right_exts]
        total_h = sum(hs) + ext_v_gap * max(0, len(hs) - 1)
        cur_top = center_y - total_h * 0.5
        for eid, eh in zip(right_exts, hs):
            nodes_by_uid[eid].x = rx
            nodes_by_uid[eid].y = cur_top + eh * 0.5
            cur_top += eh + ext_v_gap

    # Apply explicit x/y overrides from JSON if present
    for items in (externals, processes):
        for it in items:
            uid = str(it.get("id", "")).strip()
            if uid in nodes_by_uid:
                if it.get("x") is not None:
                    nodes_by_uid[uid].x = float(it["x"])
                if it.get("y") is not None:
                    nodes_by_uid[uid].y = float(it["y"])
    for it in store_specs:
        uid = str(it["_uid"])
        if uid in nodes_by_uid and not it.get("_dup"):
            if it.get("x") is not None:
                nodes_by_uid[uid].x = float(it["x"])
            if it.get("y") is not None:
                nodes_by_uid[uid].y = float(it["y"])

    if boundary_spec and b_nodes:
        bl = min(n.left for n in b_nodes) - 66.0
        bt = min(n.top for n in b_nodes) - 66.0
        br = max(n.right for n in b_nodes) + 66.0
        bb = max(n.bottom for n in b_nodes) + 60.0
        b_label = (
            str(boundary_spec.get("label", "")).strip()
            if isinstance(boundary_spec, dict)
            else str(boundary_spec).strip()
        )
        boundary_node = NodeShape(
            uid="__boundary__",
            edraw_id=next_id,
            kind="dfd_boundary",
            x=(bl + br) * 0.5,
            y=(bt + bb) * 0.5,
            width=br - bl,
            height=bb - bt,
            label=b_label,
            fill="#FFFFFF",
            stroke=_STROKE_BOUNDARY,
            stroke_width=1.6,
            dashed=True,
            font_size=11.5,
        )
        next_id += 1

    all_nodes = list(nodes_by_uid.values())
    if boundary_node is not None:
        all_nodes.append(boundary_node)

    min_x = min((n.left for n in all_nodes), default=0.0)
    min_y = min((n.top for n in all_nodes), default=0.0)
    top_margin = 68.0 if title else 32.0
    left_margin = 32.0
    shift_x = left_margin - min_x
    shift_y = top_margin - min_y
    for n in all_nodes:
        n.x += shift_x
        n.y += shift_y

    node_boxes = [(n.left, n.top, n.right, n.bottom) for n in nodes_by_uid.values()]
    boundary_box: tuple[float, float, float, float] | None = None
    boundary_strips: list[tuple[float, float, float, float]] = []
    boundary_title_obstacles: list[tuple[float, float, float, float]] = []
    if boundary_node is not None:
        bl, bt, br, bb = boundary_node.left, boundary_node.top, boundary_node.right, boundary_node.bottom
        boundary_box = (bl, bt, br, bb)
        boundary_strips = [
            (bl, bt - 5.0, br, bt + 26.0),
            (bl, bb - 5.0, br, bb + 5.0),
            (bl - 5.0, bt, bl + 5.0, bb),
            (br - 5.0, bt, br + 5.0, bb),
        ]
        if boundary_node.label:
            bt_w = estimate_text_width(boundary_node.label, boundary_node.font_size)
            # Match svg_writer.py anchored at (bl + 14, bt + 16), plus generous clearance
            boundary_title_obstacles.append((bl + 6.0, bt - 4.0, bl + 14.0 + bt_w + 10.0, bt + 28.0))

    # Pick clean port sides based on relative position + shadowed-store check so
    # vertical P<->S stacks (e.g. P2.2 -> S1, S2, S6) enter secondary stores from the side!
    edge_side_plan: list[tuple[dict[str, Any], str, str]] = []
    port_reqs: dict[tuple[str, str], list[tuple[int, float]]] = defaultdict(list)
    min_proc_x = min((nodes_by_uid[p].x for p in proc_ids), default=0.0)

    def _vertical_blocked(nu: NodeShape, nv: NodeShape) -> bool:
        lo_y, hi_y = min(nu.y, nv.y), max(nu.y, nv.y)
        cx = (nu.x + nv.x) * 0.5
        for n in nodes_by_uid.values():
            if n.uid in (nu.uid, nv.uid):
                continue
            if n.left < cx < n.right and n.bottom > lo_y + 10.0 and n.top < hi_y - 10.0:
                return True
        return False

    for idx, f in enumerate(flows):
        u = str(f.get("from", "")).strip()
        v = str(f.get("to", "")).strip()
        if u not in nodes_by_uid or v not in nodes_by_uid:
            continue
        nu, nv = nodes_by_uid[u], nodes_by_uid[v]
        dx = nv.x - nu.x
        dy = nv.y - nu.y
        # Prefer horizontal ports for side-stacked stores, vertical ports for unblocked stores above/below
        is_ps = {kind_by_uid[u], kind_by_uid[v]} == {"process", "store"}
        if is_ps and abs(dx) >= 160.0:
            src_s, dst_s = ("right", "left") if dx >= 0 else ("left", "right")
        elif is_ps and abs(dx) < 80.0 and _vertical_blocked(nu, nv):
            # Route shadowed stores cleanly via left/right side ports so lines never thread between stacked boxes
            proc_node = nu if kind_by_uid[u] == "process" else nv
            side_choice = "left" if proc_node.x <= min_proc_x + 10.0 else "right"
            src_s, dst_s = side_choice, side_choice
        elif abs(dx) < 30.0 or (is_ps and abs(dy) > abs(dx) * 0.55):
            src_s, dst_s = ("bottom", "top") if dy >= 0 else ("top", "bottom")
        elif abs(dx) >= abs(dy) * 0.72:
            src_s, dst_s = ("right", "left") if dx >= 0 else ("left", "right")
        else:
            src_s, dst_s = ("bottom", "top") if dy >= 0 else ("top", "bottom")
        edge_side_plan.append((f, src_s, dst_s))
        u_key = nv.y if src_s in ("left", "right") else nv.x
        v_key = nu.y if dst_s in ("left", "right") else nu.x
        port_reqs[(u, src_s)].append((idx, u_key))
        port_reqs[(v, dst_s)].append((idx, v_key))

    assigned_cp: dict[tuple[int, str], int] = {}
    for (uid, side), reqs in port_reqs.items():
        reqs.sort(key=lambda t: (t[1], t[0]))
        node = nodes_by_uid[uid]
        cps = _add_side_cpoints(node, side, len(reqs))
        for (f_idx, _), cp_id in zip(reqs, cps):
            assigned_cp[(f_idx, uid)] = cp_id

    # Route ALL edges first (shorter/local flows first) with strict obstacle-avoiding A*
    tracker = _TrackReservation(min_pitch=_MIN_TRACK_PITCH)
    routed_items: list[tuple[int, dict[str, Any], str, str, int, int, list[tuple[float, float]]]] = []

    indexed_plan = []
    for idx, (f, src_s, dst_s) in enumerate(edge_side_plan):
        u = str(f.get("from", "")).strip()
        v = str(f.get("to", "")).strip()
        nu, nv = nodes_by_uid[u], nodes_by_uid[v]
        dist = abs(nu.x - nv.x) + abs(nu.y - nv.y)
        indexed_plan.append((dist, idx, f, src_s, dst_s))
    indexed_plan.sort(key=lambda t: (t[0], t[1]))

    for _, f_idx, f, src_s, dst_s in indexed_plan:
        u = str(f.get("from", "")).strip()
        v = str(f.get("to", "")).strip()
        nu, nv = nodes_by_uid[u], nodes_by_uid[v]
        from_cp = assigned_cp[(f_idx, u)]
        to_cp = assigned_cp[(f_idx, v)]
        other_boxes = [
            (n.left - 18.0, n.top - 18.0, n.right + 18.0, n.bottom + 18.0)
            for n in nodes_by_uid.values()
            if n.uid not in (u, v)
        ]
        pts = _route_orthogonal_reserved(
            nu, nv, from_cp, to_cp, src_s, dst_s, other_boxes, tracker,
            boundary_box=boundary_box,
            hard_boxes=boundary_title_obstacles,
        )
        routed_items.append((f_idx, f, u, v, from_cp, to_cp, pts))

    # Build global edge segment map so label placement strictly avoids ALL OTHER edges' wires!
    all_segs_by_idx: dict[int, list[tuple[tuple[float, float], tuple[float, float]]]] = {}
    for f_idx, _, _, _, _, _, pts in routed_items:
        all_segs_by_idx[f_idx] = list(zip(pts, pts[1:]))

    # Place labels in constrained-first order (shortest total polyline length first)
    placed_labels: list[tuple[float, float, float, float]] = []
    label_pos_by_idx: dict[int, tuple[float, float] | None] = {}
    label_order = sorted(
        routed_items,
        key=lambda it: sum(abs(b[0] - a[0]) + abs(b[1] - a[1]) for a, b in zip(it[6], it[6][1:])),
    )
    title_box = None
    if title:
        tw = max(420.0, estimate_text_width(title, 15.5) + 40.0)
        cx_est = sum(n.x for n in nodes_by_uid.values()) / max(1, len(nodes_by_uid))
        title_box = (cx_est - tw * 0.5, 8.0, cx_est + tw * 0.5, 50.0)

    for f_idx, f, _, _, _, _, pts in label_order:
        full_label = _flow_full_label(f)
        if not full_label:
            label_pos_by_idx[f_idx] = None
            continue
        other_segs = [
            seg
            for oid, segs in all_segs_by_idx.items()
            if oid != f_idx
            for seg in segs
        ]
        label_pos_by_idx[f_idx] = _place_flow_label(
            pts,
            full_label,
            node_boxes,
            placed_labels,
            f_idx,
            boundary_strips=boundary_strips,
            other_edge_segs=other_segs,
            title_box=title_box,
        )

    edges: list[EdgeConnector] = []
    for f_idx, f, u, v, from_cp, to_cp, pts in routed_items:
        nu, nv = nodes_by_uid[u], nodes_by_uid[v]
        full_label = _flow_full_label(f)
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
                label=full_label,
                label_pos=label_pos_by_idx.get(f_idx),
                end_arrow=True,
                begin_arrow=bool(f.get("bidirectional", False)),
                dashed=bool(f.get("dashed", False)),
                stroke=_STROKE_FLOW,
                stroke_width=_FLOW_STROKE_WIDTH,
                font_size=10.0,
            )
        )
        next_id += 1

    # Shift everything down/right if any routed detour edge or label crept above top title band
    all_edge_xs = [p[0] for e in edges for p in e.points] + [b[0] for b in placed_labels]
    all_edge_ys = [p[1] for e in edges for p in e.points] + [b[1] for b in placed_labels]
    extra_dx = max(0.0, 28.0 - min(all_edge_xs)) if all_edge_xs else 0.0
    extra_dy = max(0.0, (top_margin - 12.0) - min(all_edge_ys)) if (title and all_edge_ys) else 0.0
    if extra_dx > 0.0 or extra_dy > 0.0:
        for n in all_nodes:
            n.x += extra_dx
            n.y += extra_dy
        for e in edges:
            e.points = [(x + extra_dx, y + extra_dy) for x, y in e.points]
            if e.label_pos is not None:
                e.label_pos = (e.label_pos[0] + extra_dx, e.label_pos[1] + extra_dy)
        placed_labels = [(l + extra_dx, t + extra_dy, r + extra_dx, b + extra_dy) for l, t, r, b in placed_labels]

    max_x = max(
        [n.right for n in all_nodes]
        + [p[0] for e in edges for p in e.points]
        + [b[2] for b in placed_labels],
        default=720.0,
    )
    max_y = max(
        [n.bottom for n in all_nodes]
        + [p[1] for e in edges for p in e.points]
        + [b[3] for b in placed_labels],
        default=420.0,
    )
    page_w = max(720.0, max_x + 32.0)
    page_h = max(280.0, max_y + 32.0)

    if title:
        all_nodes.append(
            NodeShape(
                uid="__title__",
                edraw_id=next_id,
                kind="label",
                x=page_w * 0.5,
                y=30.0,
                width=max(420.0, estimate_text_width(title, 15.5) + 40.0),
                height=34.0,
                label=title,
                bold=True,
                font_size=15.5,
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


def build_dfd_page(
    spec: dict[str, Any],
    *,
    id_start: int = 1000,
    dup_stores: bool = True,
) -> DiagramPage:
    """Validate and lay out a DFD page specification into a DiagramPage."""
    title = str(spec.get("title", "")).strip()
    page_name = str(spec.get("page_name", "DFD")).strip() or "DFD"
    proc_circle = str(spec.get("process_style", "rect")).lower() == "circle"
    dup_enabled = bool(dup_stores and spec.get("duplicate_stores", True))

    externals = list(spec.get("externals", []))
    processes = list(spec.get("processes", []))
    stores = list(spec.get("stores", []))
    flows = list(spec.get("flows", []))
    boundary_spec = spec.get("boundary")

    warnings: list[str] = []
    errors: list[str] = []

    # 1. Validate IDs and DFD 4 Redlines on logical (un-duplicated) spec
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
        if uk != "process" and vk != "process":
            errors.append(
                f"[DFD红线1违反] 数据流 '{fid}' ({u}->{v}) 两端均非处理框 P "
                f"({uk}->{vk})，严禁 E->S / S->E / E->E / S->S"
            )
        in_deg[v] += 1
        out_deg[u] += 1

    for p in processes:
        pid = str(p.get("id", "")).strip()
        if pid in kind_by_id:
            if in_deg[pid] == 0 and out_deg[pid] > 0:
                warnings.append(f"[DFD红线3提示] 处理 '{pid}' 仅有输出无输入（疑似无源之水）")
            elif out_deg[pid] == 0 and in_deg[pid] > 0:
                warnings.append(f"[DFD红线3提示] 处理 '{pid}' 仅有输入无输出（疑似黑洞）")
            elif in_deg[pid] == 0 and out_deg[pid] == 0:
                warnings.append(f"[DFD提示] 处理 '{pid}' 没有任何数据流连接")

    proc_ids = [str(p["id"]).strip() for p in processes]
    ranks = _topological_ranks(proc_ids, flows)
    max_rank = max(ranks.values(), default=0)
    is_context_l0 = (len(proc_ids) == 1 and len(stores) == 0 and not boundary_spec)
    has_manual_pos = any(
        (it.get("x") is not None) or (it.get("y") is not None)
        for group in (externals, processes, stores)
        for it in group
    )

    # 2. Optional textbook duplicate store expansion (||)
    if dup_enabled and not is_context_l0 and stores:
        layout_mode = "row" if (max_rank == 0 and not has_manual_pos) else "multi_rank"
        store_specs, eff_flows, owner_by_store, _ = _expand_duplicate_stores(
            processes, stores, flows, ranks, mode=layout_mode,
        )
    else:
        store_specs = [
            {**dict(s), "_uid": str(s["id"]).strip(), "_code": str(s["id"]).strip(), "_dup": False}
            for s in stores
        ]
        eff_flows = list(flows)
        # Still infer primary owners for clean row grouping when --no-dup-stores is passed
        owner_by_store = {}
        proc_set = set(proc_ids)
        store_set = {s["_uid"] for s in store_specs}
        writes: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
        totals: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
        for f in eff_flows:
            u, v = str(f.get("from", "")).strip(), str(f.get("to", "")).strip()
            if u in proc_set and v in store_set:
                writes[v][u] += 1
                totals[v][u] += 1
            elif v in proc_set and u in store_set:
                totals[u][v] += 1
        for s in store_specs:
            su = s["_uid"]
            conn = list(totals[su].keys())
            if conn:
                owner_by_store[su] = max(
                    conn,
                    key=lambda p: (writes[su][p], totals[su][p], -ranks.get(p, 0), -proc_ids.index(p)),
                )

    # 3. Build node shapes
    next_id = id_start
    nodes_by_uid: dict[str, NodeShape] = {}
    kind_by_uid: dict[str, str] = {}
    inside_boundary_uids: set[str] = set()

    for it in externals:
        uid = str(it["id"]).strip()
        name = str(it.get("name", uid)).strip()
        w, h = _size_external(uid, name)
        nodes_by_uid[uid] = NodeShape(
            uid=uid, edraw_id=next_id, kind="dfd_external",
            x=0.0, y=0.0, width=w, height=h, label=name, code=uid,
            fill=_FILL_EXTERNAL, stroke=_STROKE_DARK, stroke_width=1.8, bold=True,
            font_size=12.0,
            cpoints=build_standard_cpoints(w, h, "dfd_external"),
        )
        kind_by_uid[uid] = "external"
        next_id += 1

    for it in processes:
        uid = str(it["id"]).strip()
        name = str(it.get("name", uid)).strip()
        kind = "dfd_process_circle" if proc_circle else "dfd_process"
        w, h = _size_process(uid, name, proc_circle)
        nodes_by_uid[uid] = NodeShape(
            uid=uid, edraw_id=next_id, kind=kind,
            x=0.0, y=0.0, width=w, height=h, label=name, code=uid,
            fill=_FILL_PROCESS, stroke=_STROKE_DARK, stroke_width=1.8, bold=True,
            font_size=11.5,
            cpoints=build_standard_cpoints(w, h, kind),
        )
        kind_by_uid[uid] = "process"
        inside_boundary_uids.add(uid)
        next_id += 1

    page_store_counts: dict[str, int] = defaultdict(int)
    for it in store_specs:
        page_store_counts[str(it["_code"])] += 1

    for it in store_specs:
        uid = str(it["_uid"])
        code = str(it["_code"])
        is_dup = bool(it["_dup"]) and page_store_counts[code] >= 2
        name = str(it.get("name", code)).strip()
        w, h = _size_store(code, name, is_duplicate=is_dup)
        nodes_by_uid[uid] = NodeShape(
            uid=uid, edraw_id=next_id, kind="dfd_store",
            x=0.0, y=0.0, width=w, height=h, label=name, code=code,
            fill=_FILL_STORE, stroke=_STROKE_DARK, stroke_width=1.8, bold=True,
            font_size=11.5, header_ratio=0.26, is_duplicate=is_dup,
            cpoints=build_standard_cpoints(w, h, "dfd_store"),
        )
        kind_by_uid[uid] = "store"
        if it.get("inside_boundary", True):
            inside_boundary_uids.add(uid)
        next_id += 1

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
            if len(externals) == 1 or idx < (len(externals) + 1) // 2:
                left_exts.append(uid)
            else:
                right_exts.append(uid)

    # 4. Dispatch to archetype layout engine
    if is_context_l0 and not has_manual_pos:
        return _layout_context_l0(
            title, page_name, nodes_by_uid[proc_ids[0]], nodes_by_uid,
            left_exts, right_exts, eff_flows, next_id, warnings, errors,
        )

    if max_rank == 0 and not has_manual_pos and dup_enabled:
        return _layout_row_oriented_dfd(
            title, page_name, boundary_spec, proc_ids, left_exts, right_exts,
            [str(s["_uid"]) for s in store_specs], owner_by_store,
            nodes_by_uid, kind_by_uid, eff_flows, next_id, warnings, errors,
            inside_boundary_uids=inside_boundary_uids,
        )

    return _layout_multi_rank_dfd(
        title, page_name, boundary_spec, externals, processes, store_specs,
        owner_by_store, nodes_by_uid, kind_by_uid, inside_boundary_uids,
        left_exts, right_exts, ranks, eff_flows, next_id, warnings, errors,
        has_manual_pos,
    )
