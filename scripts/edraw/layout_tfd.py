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
import heapq
from typing import Any

from model import (
    DiagramPage,
    EdgeConnector,
    NodeShape,
    ShapeKind,
    build_standard_cpoints,
    estimate_edge_label_width,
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

_OBSTACLE_PAD = 14.0
_MIN_TRACK_PITCH = 12.0
_SWIMLANE_BORDER_PAD = 18.0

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
    # Prefer 2+4 split for 6-char verb-object CJK phrases (e.g. 提交/购货请求, 查询/玩具库存)
    if len(text) == 6 and all(ord(ch) >= 0x2E80 for ch in text):
        return text[:2] + "\n" + text[2:]
    # Prefer 3+4 split for 7-char verb-object CJK phrases (e.g. 校验卡/余额次数 -> avoids 余/额 mid-word break)
    if len(text) == 7 and all(ord(ch) >= 0x2E80 for ch in text):
        return text[:3] + "\n" + text[3:]
    # Wrap cleanly around the middle for balanced 2-line CJK labels
    mid = (len(text) + 1) // 2
    return text[:mid] + "\n" + text[mid:]


_POS_BRANCH_TOKENS = ("是", "通过", "合格", "充足", "正常", "有效", "同意", "满足", "yes", "true", "pass", "ok")
_NEG_BRANCH_TOKENS = (
    "否", "不通过", "驳回", "不合格", "不足", "异常", "拒绝", "无效",
    "不满足", "失败", "取消", "退课", "退回", "no", "false", "fail", "reject",
)


def _classify_decision_branch(label: str) -> str:
    """Return 'pos', 'neg', or '' for a decision branch label."""
    s = label.strip().lower()
    if not s:
        return ""
    for tok in _NEG_BRANCH_TOKENS:
        if tok in s:
            return "neg"
    for tok in _POS_BRANCH_TOKENS:
        if tok in s:
            return "pos"
    return ""


def _size_tfd_node(kind: ShapeKind, code: str, name: str, copies: int = 1) -> tuple[float, float]:
    tw = estimate_text_width(name, 11.5)
    lines = max(1, len(name.splitlines()))
    if kind == "tfd_action":
        min_w = 94.0 if lines >= 2 else 108.0
        w = max(min_w, min(206.0, tw + 24.0))
        h = max(46.0, 28.0 + lines * 16.0 + (14.0 if code else 0.0))
        return (w, h)
    if kind == "tfd_decision":
        w = max(112.0, min(192.0, tw * 1.40 + 38.0))
        h = max(66.0, 42.0 + lines * 21.0)
        return (w, h)
    if kind == "tfd_document":
        min_w = 94.0 if lines >= 2 else 104.0
        w = max(min_w, min(194.0, tw + 24.0))
        h = max(52.0, 36.0 + lines * 16.0)
        return (w, h)
    if kind == "tfd_ledger":
        id_w = 32.0 if code else 12.0
        w = max(106.0, min(210.0, id_w + tw + 20.0))
        h = max(42.0, 26.0 + lines * 16.0)
        return (w, h)
    if kind == "tfd_card":
        w = max(112.0, min(194.0, tw + 34.0))
        h = max(46.0, 28.0 + lines * 16.0)
        return (w, h)
    if kind == "tfd_actor":
        d = max(72.0, min(114.0, tw + 26.0))
        return (d, d)
    return (116.0, 46.0)


def _rect_intersects(a: tuple[float, float, float, float], b: tuple[float, float, float, float], pad: float = 4.0) -> bool:
    return not (
        a[2] + pad <= b[0]
        or b[2] + pad <= a[0]
        or a[3] + pad <= b[1]
        or b[3] + pad <= a[1]
    )


def _node_box(n: NodeShape, pad: float = 0.0) -> tuple[float, float, float, float]:
    """Axis-aligned visual bounding box of a TFD node (including multi-copy stack)."""
    extra_r = (n.copies - 1) * 4.5 if n.kind == "tfd_document" and n.copies > 1 else 0.0
    extra_t = (n.copies - 1) * 4.0 if n.kind == "tfd_document" and n.copies > 1 else 0.0
    return (n.left - pad, n.top - extra_t - pad, n.right + extra_r + pad, n.bottom + pad)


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


class _TrackReservation:
    """Strictly separates parallel X and Y connector segments with >= min_pitch spacing."""

    def __init__(self, min_pitch: float = _MIN_TRACK_PITCH) -> None:
        self.min_pitch = min_pitch
        self.v_tracks: list[tuple[float, float, float]] = []  # (x, y_lo, y_hi)
        self.h_tracks: list[tuple[float, float, float]] = []  # (y, x_lo, x_hi)

    def conflicts_v(self, x: float, y0: float, y1: float, pitch: float | None = None) -> bool:
        p = self.min_pitch if pitch is None else pitch
        if p <= 0.0:
            return False
        lo, hi = min(y0, y1), max(y0, y1)
        if hi - lo < 1.0:
            return False
        for ec, ea, eb in self.v_tracks:
            if abs(ec - x) < p - 0.5 and (hi > ea - 1.0 and lo < eb + 1.0):
                return True
        return False

    def conflicts_h(self, y: float, x0: float, x1: float, pitch: float | None = None) -> bool:
        p = self.min_pitch if pitch is None else pitch
        if p <= 0.0:
            return False
        lo, hi = min(x0, x1), max(x0, x1)
        if hi - lo < 1.0:
            return False
        for ec, ea, eb in self.h_tracks:
            if abs(ec - y) < p - 0.5 and (hi > ea - 1.0 and lo < eb + 1.0):
                return True
        return False

    def count_crossings_v(self, x: float, y0: float, y1: float) -> int:
        lo, hi = min(y0, y1), max(y0, y1)
        cnt = 0
        for hy, hx0, hx1 in self.h_tracks:
            if (hx0 + 1.0 < x < hx1 - 1.0) and (lo + 1.0 < hy < hi - 1.0):
                cnt += 1
        return cnt

    def count_crossings_h(self, y: float, x0: float, x1: float) -> int:
        lo, hi = min(x0, x1), max(x0, x1)
        cnt = 0
        for vx, vy0, vy1 in self.v_tracks:
            if (vy0 + 1.0 < y < vy1 - 1.0) and (lo + 1.0 < vx < hi - 1.0):
                cnt += 1
        return cnt

    def polyline_conflicts(self, pts: list[tuple[float, float]], pitch: float | None = None) -> bool:
        for i in range(len(pts) - 1):
            x0, y0 = pts[i]
            x1, y1 = pts[i + 1]
            if abs(x0 - x1) < 1e-3:
                if self.conflicts_v(x0, y0, y1, pitch=pitch):
                    return True
            elif abs(y0 - y1) < 1e-3:
                if self.conflicts_h(y0, x0, x1, pitch=pitch):
                    return True
        return False

    def register_polyline(self, pts: list[tuple[float, float]]) -> None:
        for i in range(len(pts) - 1):
            x0, y0 = pts[i]
            x1, y1 = pts[i + 1]
            if abs(x0 - x1) < 1.0 and abs(y1 - y0) >= 2.0:
                self.v_tracks.append((x0, min(y0, y1), max(y0, y1)))
            elif abs(y0 - y1) < 1.0 and abs(x1 - x0) >= 2.0:
                self.h_tracks.append((y0, min(x0, x1), max(x0, x1)))

    def polyline_crossings(self, pts: list[tuple[float, float]]) -> int:
        total = 0
        for i in range(len(pts) - 1):
            x0, y0 = pts[i]
            x1, y1 = pts[i + 1]
            if abs(x0 - x1) < 1e-3:
                total += self.count_crossings_v(x0, y0, y1)
            elif abs(y0 - y1) < 1e-3:
                total += self.count_crossings_h(y0, x0, x1)
        return total

    def all_segments(self) -> list[tuple[tuple[float, float], tuple[float, float]]]:
        segs: list[tuple[tuple[float, float], tuple[float, float]]] = []
        for vx, vy0, vy1 in self.v_tracks:
            segs.append(((vx, vy0), (vx, vy1)))
        for hy, hx0, hx1 in self.h_tracks:
            segs.append(((hx0, hy), (hx1, hy)))
        return segs


def _segment_hits_any(
    pts: list[tuple[float, float]],
    boxes: list[tuple[float, float, float, float]],
) -> bool:
    for i in range(len(pts) - 1):
        p0, p1 = pts[i], pts[i + 1]
        for box in boxes:
            if _segment_hits_box(p0, p1, box):
                return True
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


def _remove_micro_jogs(
    pts: list[tuple[float, float]],
    obstacles: list[tuple[float, float, float, float]],
    *,
    min_x: float = 0.0,
    min_y: float = 0.0,
    max_jog: float = 8.0,
) -> list[tuple[float, float]]:
    """Collapse tiny orthogonal staircase steps / hooks (<= max_jog px) in TFD routes."""
    cur = _remove_collinear(pts)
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
                simp = _remove_collinear(cand)
                if len(simp) < 2 or simp[0] != cur[0] or simp[-1] != cur[-1]:
                    continue
                if not _is_ortho(simp):
                    continue
                if any(px < min_x - 0.1 or py < min_y - 0.1 for px, py in simp[1:-1]):
                    continue
                if _segment_hits_any(simp, obstacles):
                    continue
                if len(simp) < len(cur):
                    cur = simp
                    changed = True
                    break
            if changed:
                break
        if not changed:
            break
    return cur


def _compute_columns(
    node_ids: list[str],
    kinds: dict[str, ShapeKind],
    flows: list[dict[str, Any]],
    explicit_cols: dict[str, int],
    node_role: dict[str, str] | None = None,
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

    # Tuck trailing ledger sinks (only written by one producer, with no forward non-dashed outputs)
    # into their producer's column to keep wide 5-7 step TFDs compact (~1.7:1 ~ 2.3:1).
    roles_map = node_role or {}
    for u in node_ids:
        if u in explicit_cols or kinds[u] != "tfd_ledger":
            continue
        if len(radj[u]) == 1:
            prod = radj[u][0]
            if cols[u] <= cols[prod]:
                continue
            # All outgoing edges (if any) must be feedback edges pointing left of producer
            all_feedback = all(cols[v] < cols[prod] for v in adj[u])
            same_or_no_lane = (not roles_map) or (roles_map.get(u, "") == roles_map.get(prod, ""))
            if all_feedback and same_or_no_lane:
                # Only tuck when producer's column stays tidy (<= 3 nodes in that lane)
                same_col_cnt = sum(
                    1
                    for w in node_ids
                    if cols[w] == cols[prod]
                    and ((not roles_map) or roles_map.get(w, "") == roles_map.get(prod, ""))
                )
                if same_col_cnt <= 2:
                    cols[u] = cols[prod]

    # Compact any gaps left by tucked trailing columns and normalize to start at 0
    used_cols = sorted(set(cols.values()))
    col_remap = {c: i for i, c in enumerate(used_cols)}
    cols = {u: col_remap[c] for u, c in cols.items()}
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


def _stub_point(bx: float, by: float, side: str, length: float) -> tuple[float, float]:
    if side == "right":
        return (bx + length, by)
    if side == "left":
        return (bx - length, by)
    if side == "top":
        return (bx, by - length)
    return (bx, by + length)


def _side_dir(side: str, *, exiting: bool) -> int:
    # 0=right(+x), 1=down(+y), 2=left(-x), 3=up(-y)
    base = {"right": 0, "bottom": 1, "left": 2, "top": 3}[side]
    return base if exiting else (base + 2) % 4


def _dedup_coords(vals: list[float], tol: float = 0.5) -> list[float]:
    s = sorted(vals)
    out: list[float] = []
    for v in s:
        if not out or v - out[-1] > tol:
            out.append(v)
    return out


def _gap_corridor_coords(
    intervals: list[tuple[float, float]],
    outer_lo: float,
    outer_hi: float,
    pitch: float,
    max_per_gap: int = 7,
) -> list[float]:
    """Generate clean, evenly-spaced corridor tracks inside every open gap and outer bypass."""
    # Merge overlapping intervals
    merged: list[tuple[float, float]] = []
    for a, b in sorted(intervals):
        if not merged or a > merged[-1][1]:
            merged.append((a, b))
        else:
            merged[-1] = (merged[-1][0], max(merged[-1][1], b))

    coords: list[float] = []
    step = max(8.0, pitch)

    # Outer bypass corridors (before first interval and after last interval)
    if merged:
        lo0 = merged[0][0]
        for k in range(3):
            c = lo0 - k * step
            if c >= outer_lo:
                coords.append(c)
        hiN = merged[-1][1]
        for k in range(3):
            c = hiN + k * step
            if c <= outer_hi:
                coords.append(c)

    # Interior gaps between consecutive merged intervals
    for i in range(len(merged) - 1):
        g_lo = merged[i][1]
        g_hi = merged[i + 1][0]
        span = g_hi - g_lo
        if span < -0.1:
            continue
        mid = (g_lo + g_hi) * 0.5
        coords.append(mid)
        if span >= 2.0 * step:
            n_half = min((max_per_gap - 1) // 2, int(span / (2.0 * step)))
            for k in range(1, n_half + 1):
                if mid - k * step >= g_lo:
                    coords.append(mid - k * step)
                if mid + k * step <= g_hi:
                    coords.append(mid + k * step)
        if span >= 0.5:
            coords.append(g_lo)
            coords.append(g_hi)
    return coords


def _astar_orthogonal_route(
    bx: float,
    by: float,
    src_side: str,
    ex: float,
    ey: float,
    dst_side: str,
    src_box: tuple[float, float, float, float],
    dst_box: tuple[float, float, float, float],
    src_guard_box: tuple[float, float, float, float],
    dst_guard_box: tuple[float, float, float, float],
    other_boxes: list[tuple[float, float, float, float]],
    tracker: _TrackReservation,
    *,
    pad: float,
    pitch: float,
    min_x: float,
    min_y: float,
    lane_dividers_y: list[float],
) -> list[tuple[float, float]] | None:
    """Guaranteed obstacle-avoiding orthogonal A* on a Hanan + corridor coordinate grid."""
    stub_len = max(6.0, min(_OBSTACLE_PAD, pad)) if pad >= 6.0 else max(4.0, pad + 3.0)
    sx, sy = _stub_point(bx, by, src_side, stub_len)
    tx, ty = _stub_point(ex, ey, dst_side, stub_len)

    # Ensure endpoint stubs stay outside header/title and don't pierce any other box
    if sx < min_x - 2.0 or tx < min_x - 2.0 or sy < min_y - 2.0 or ty < min_y - 2.0:
        return None
    if _segment_hits_any([(bx, by), (sx, sy)], other_boxes):
        return None
    if _segment_hits_any([(tx, ty), (ex, ey)], other_boxes):
        return None
    if _segment_hits_any([(bx, by), (sx, sy)], [dst_box]) or _segment_hits_any([(tx, ty), (ex, ey)], [src_box]):
        return None

    # Guard against looping back through src/dst front shape (not multi-copy shadow where CPoints exit)
    src_guard = (src_guard_box[0] + 1.0, src_guard_box[1] + 1.0, src_guard_box[2] - 1.0, src_guard_box[3] - 1.0)
    dst_guard = (dst_guard_box[0] + 1.0, dst_guard_box[1] + 1.0, dst_guard_box[2] - 1.0, dst_guard_box[3] - 1.0)
    hard_boxes = other_boxes + [src_guard, dst_guard]

    all_boxes_x = [(b[0], b[2]) for b in other_boxes] + [(src_box[0] - pad, src_box[2] + pad), (dst_box[0] - pad, dst_box[2] + pad)]
    all_boxes_y = [(b[1], b[3]) for b in other_boxes] + [(src_box[1] - pad, src_box[3] + pad), (dst_box[1] - pad, dst_box[3] + pad)]

    max_bx = max([b[1] for b in all_boxes_x] + [sx, tx], default=900.0)
    max_by = max([b[1] for b in all_boxes_y] + [sy, ty], default=600.0)
    outer_lo_x = min_x
    outer_hi_x = max_bx + max(48.0, pitch * 4.0)
    outer_lo_y = min_y
    outer_hi_y = max_by + max(48.0, pitch * 4.0)

    xs_raw = [sx, tx] + _gap_corridor_coords(all_boxes_x, outer_lo_x, outer_hi_x, pitch)
    ys_raw = [sy, ty] + _gap_corridor_coords(all_boxes_y, outer_lo_y, outer_hi_y, pitch)
    # Add clear parallel corridors on both sides of each swimlane divider so return rails don't hug dividers
    for ly in lane_dividers_y:
        ys_raw.extend([ly - 14.0, ly - 18.0, ly + 14.0, ly + 18.0])

    # Also add exact port clearance coords for src and dst so tight L/Z turns work cleanly
    xs_raw.extend([src_box[0] - pad, src_box[2] + pad, dst_box[0] - pad, dst_box[2] + pad])
    ys_raw.extend([src_box[1] - pad, src_box[3] + pad, dst_box[1] - pad, dst_box[3] + pad])

    xs = _dedup_coords([x for x in xs_raw if outer_lo_x - 0.1 <= x <= outer_hi_x + 0.1])
    ys = _dedup_coords([y for y in ys_raw if outer_lo_y - 0.1 <= y <= outer_hi_y + 0.1])

    def _find_idx(arr: list[float], val: float) -> int:
        best_i = 0
        best_d = abs(arr[0] - val)
        for i, a in enumerate(arr):
            d = abs(a - val)
            if d < best_d:
                best_d = d
                best_i = i
        return best_i

    # Ensure exact stub coords exist in grid
    if not xs or min(abs(x - sx) for x in xs) > 0.25:
        xs = _dedup_coords(xs + [sx])
    if min(abs(x - tx) for x in xs) > 0.25:
        xs = _dedup_coords(xs + [tx])
    if not ys or min(abs(y - sy) for y in ys) > 0.25:
        ys = _dedup_coords(ys + [sy])
    if min(abs(y - ty) for y in ys) > 0.25:
        ys = _dedup_coords(ys + [ty])

    si, sj = _find_idx(xs, sx), _find_idx(ys, sy)
    ti, tj = _find_idx(xs, tx), _find_idx(ys, ty)
    nx, ny = len(xs), len(ys)

    start_dir = _side_dir(src_side, exiting=True)
    end_dir = _side_dir(dst_side, exiting=False)

    # Precompute neighbor passability lazily via cache
    def _edge_cost(i0: int, j0: int, i1: int, j1: int, d: int) -> float | None:
        x0, y0 = xs[i0], ys[j0]
        x1, y1 = xs[i1], ys[j1]
        if d in (0, 2):  # horizontal
            if _segment_hits_any([(x0, y0), (x1, y1)], hard_boxes):
                return None
            if tracker.conflicts_h(y0, x0, x1, pitch=pitch):
                return None
            dist = abs(x1 - x0)
            cross = tracker.count_crossings_h(y0, x0, x1)
            lane_pen = 220.0 if any(abs(y0 - ly) < 12.0 for ly in lane_dividers_y) else 0.0
            return dist + cross * 26.0 + lane_pen
        else:  # vertical
            if x0 < min_x - 0.1:
                return None
            if _segment_hits_any([(x0, y0), (x1, y1)], hard_boxes):
                return None
            if tracker.conflicts_v(x0, y0, y1, pitch=pitch):
                return None
            dist = abs(y1 - y0)
            cross = tracker.count_crossings_v(x0, y0, y1)
            return dist + cross * 26.0

    # A* search over (i, j, dir)
    def _heur(i: int, j: int) -> float:
        return abs(xs[i] - xs[ti]) + abs(ys[j] - ys[tj])

    start_state = (si, sj, start_dir)
    dist_map: dict[tuple[int, int, int], float] = {start_state: 0.0}
    prev_map: dict[tuple[int, int, int], tuple[int, int, int] | None] = {start_state: None}
    pq: list[tuple[float, float, int, int, int]] = [(_heur(si, sj), 0.0, si, sj, start_dir)]

    dirs = ((1, 0, 0), (0, 1, 1), (-1, 0, 2), (0, -1, 3))
    goal_state: tuple[int, int, int] | None = None
    best_goal_cost = 1e18

    # Allow arriving from any non-reversed direction, preferring exact end_dir (zero extra bend)
    while pq:
        f_cost, g_cost, ci, cj, cd = heapq.heappop(pq)
        if f_cost >= best_goal_cost:
            break
        if g_cost > dist_map.get((ci, cj, cd), 1e18) + 1e-6:
            continue
        if ci == ti and cj == tj:
            if cd != (end_dir + 2) % 4:
                final_turn = 0.0 if cd == end_dir else 48.0
                total = g_cost + final_turn
                if total < best_goal_cost:
                    best_goal_cost = total
                    goal_state = (ci, cj, cd)
            continue

        for di, dj, nd in dirs:
            if nd == (cd + 2) % 4:
                continue  # never fold 180 degrees back on itself
            ni, nj = ci + di, cj + dj
            if not (0 <= ni < nx and 0 <= nj < ny):
                continue
            step_c = _edge_cost(ci, cj, ni, nj, nd)
            if step_c is None:
                continue
            turn_pen = 0.0 if nd == cd else 48.0
            ng = g_cost + step_c + turn_pen
            nstate = (ni, nj, nd)
            if ng + 1e-6 < dist_map.get(nstate, 1e18):
                dist_map[nstate] = ng
                prev_map[nstate] = (ci, cj, cd)
                heapq.heappush(pq, (ng + _heur(ni, nj), ng, ni, nj, nd))

    if goal_state is None:
        return None

    chain: list[tuple[float, float]] = []
    cur: tuple[int, int, int] | None = goal_state
    while cur is not None:
        chain.append((xs[cur[0]], ys[cur[1]]))
        cur = prev_map[cur]
    chain.reverse()

    pts = _remove_collinear([(bx, by)] + chain + [(ex, ey)])
    if _segment_hits_any(pts, other_boxes):
        return None
    if _segment_hits_any(pts, [src_guard, dst_guard]):
        return None
    return pts


def _candidate_side_pairs(
    src: NodeShape,
    dst: NodeShape,
    same_lane: bool,
) -> list[tuple[str, str]]:
    dx = dst.x - src.x
    dy = dst.y - src.y
    is_vertical_primary = abs(dx) < max(src.width, dst.width) * 0.45 and abs(dy) > 20.0
    is_back_edge = dx < -src.width * 0.5

    if is_vertical_primary:
        v_s, v_d = ("bottom", "top") if dy >= 0 else ("top", "bottom")
        return [(v_s, v_d), ("right", "right"), ("left", "left"), ("right", v_d), ("left", v_d)]
    if src.kind == "tfd_decision" and not is_back_edge and abs(dy) > src.height * 0.5:
        v_s = "bottom" if dy > 0 else "top"
        h_d = "left" if dx >= 0 else "right"
        h_s = "right" if dx >= 0 else "left"
        v_d = "top" if dy > 0 else "bottom"
        return [(v_s, h_d), (h_s, h_d), (v_s, v_d), (h_s, v_d)]
    if is_back_edge:
        if same_lane or abs(dy) < 20.0:
            return [("bottom", "bottom"), ("top", "top"), ("left", "right"), ("right", "right")]
        v_s = "bottom" if dy > 0 else "top"
        v_d = "top" if dy > 0 else "bottom"
        return [(v_s, v_d), ("right", "right"), ("bottom", "bottom"), ("top", "top"), ("left", "right"), (v_s, "right"), ("left", v_d)]
    if same_lane or abs(dx) >= abs(dy) * 0.72:
        h_s, h_d = ("right", "left") if dx >= 0 else ("left", "right")
        v_s, v_d = ("bottom", "top") if dy >= 0 else ("top", "bottom")
        return [(h_s, h_d), (v_s, v_d), (h_s, v_d), (v_s, h_d)]
    v_s, v_d = ("bottom", "top") if dy >= 0 else ("top", "bottom")
    h_s, h_d = ("right", "left") if dx >= 0 else ("left", "right")
    return [(v_s, v_d), (h_s, h_d), (v_s, h_d), (h_s, v_d)]


def _fast_template_routes(
    bx: float,
    by: float,
    src_side: str,
    ex: float,
    ey: float,
    dst_side: str,
    src_box: tuple[float, float, float, float],
    dst_box: tuple[float, float, float, float],
    src_guard_box: tuple[float, float, float, float],
    dst_guard_box: tuple[float, float, float, float],
    other_boxes: list[tuple[float, float, float, float]],
    tracker: _TrackReservation,
    *,
    pad: float,
    pitch: float,
    min_x: float,
    min_y: float,
) -> list[tuple[float, float]] | None:
    """Try clean 0/1/2/3-bend orthogonal templates before falling back to A*."""
    src_guard = (src_guard_box[0] + 1.0, src_guard_box[1] + 1.0, src_guard_box[2] - 1.0, src_guard_box[3] - 1.0)
    dst_guard = (dst_guard_box[0] + 1.0, dst_guard_box[1] + 1.0, dst_guard_box[2] - 1.0, dst_guard_box[3] - 1.0)

    def _ok(pts: list[tuple[float, float]]) -> bool:
        pts = _remove_collinear(pts)
        if len(pts) < 2:
            return False
        for i in range(len(pts) - 1):
            x0, y0 = pts[i]
            x1, y1 = pts[i + 1]
            if abs(x0 - x1) < 1e-3 and x0 < min_x - 0.1:
                return False
            if min(y0, y1) < min_y - 0.1:
                return False
        if _segment_hits_any(pts, other_boxes):
            return False
        if _segment_hits_any(pts, [src_guard, dst_guard]):
            return False
        if tracker.polyline_conflicts(pts, pitch=pitch):
            return False
        return True

    cands: list[list[tuple[float, float]]] = []
    # Horizontal -> Horizontal
    if src_side in ("left", "right") and dst_side in ("left", "right"):
        if src_side != dst_side:
            if abs(by - ey) < 1.5 and ((src_side == "right" and ex > bx) or (src_side == "left" and ex < bx)):
                cands.append([(bx, by), (ex, ey)])
            lo_x = min(src_box[2], dst_box[2]) + pad
            hi_x = max(src_box[0], dst_box[0]) - pad
            mid = (bx + ex) * 0.5
            if hi_x >= lo_x:
                mids = [max(lo_x, min(hi_x, mid))]
                for k in range(1, 5):
                    for sgn in (-1, 1):
                        v = mid + sgn * k * pitch
                        if lo_x <= v <= hi_x:
                            mids.append(v)
                for mx in mids:
                    cands.append([(bx, by), (mx, by), (mx, ey), (ex, ey)])
        else:
            # Same-side U-loop (e.g. right->right bypass)
            base_x = max(src_box[2], dst_box[2]) + pad if src_side == "right" else min(src_box[0], dst_box[0]) - pad
            sgn = 1.0 if src_side == "right" else -1.0
            for k in range(0, 4):
                ux = base_x + sgn * k * pitch
                cands.append([(bx, by), (ux, by), (ux, ey), (ex, ey)])

    # Vertical -> Vertical
    elif src_side in ("top", "bottom") and dst_side in ("top", "bottom"):
        if src_side != dst_side:
            if abs(bx - ex) < 1.5 and ((src_side == "bottom" and ey > by) or (src_side == "top" and ey < by)):
                cands.append([(bx, by), (ex, ey)])
            lo_y = min(src_box[3], dst_box[3]) + pad
            hi_y = max(src_box[1], dst_box[1]) - pad
            mid = (by + ey) * 0.5
            if hi_y >= lo_y:
                mids = [max(lo_y, min(hi_y, mid))]
                for k in range(1, 5):
                    for sgn in (-1, 1):
                        v = mid + sgn * k * pitch
                        if lo_y <= v <= hi_y:
                            mids.append(v)
                for my in mids:
                    cands.append([(bx, by), (bx, my), (ex, my), (ex, ey)])
        else:
            # Same-side U-loop (classic return/rework loop above or below intermediate boxes)
            x_lo, x_hi = min(src_box[0], dst_box[0]), max(src_box[2], dst_box[2])
            between = [ob for ob in other_boxes if ob[2] > x_lo and ob[0] < x_hi]
            if src_side == "bottom":
                base_y = max([src_box[3], dst_box[3]] + [ob[3] for ob in between]) + pad
                for k in range(0, 5):
                    uy = base_y + k * pitch
                    cands.append([(bx, by), (bx, uy), (ex, uy), (ex, ey)])
            else:
                base_y = min([src_box[1], dst_box[1]] + [ob[1] for ob in between]) - pad
                for k in range(0, 5):
                    uy = base_y - k * pitch
                    cands.append([(bx, by), (bx, uy), (ex, uy), (ex, ey)])

    # Mixed L-route
    elif src_side in ("top", "bottom") and dst_side in ("left", "right"):
        if ((src_side == "top" and ey < by) or (src_side == "bottom" and ey > by)) and (
            (dst_side == "left" and bx < ex) or (dst_side == "right" and bx > ex)
        ):
            cands.append([(bx, by), (bx, ey), (ex, ey)])
    elif src_side in ("left", "right") and dst_side in ("top", "bottom"):
        if ((src_side == "right" and ex > bx) or (src_side == "left" and ex < bx)) and (
            (dst_side == "top" and by < ey) or (dst_side == "bottom" and by > ey)
        ):
            cands.append([(bx, by), (ex, by), (ex, ey)])

    best: list[tuple[float, float]] | None = None
    best_score = 1e18
    for raw in cands:
        pts = _remove_collinear(raw)
        if not _ok(pts):
            continue
        length = sum(abs(pts[i + 1][0] - pts[i][0]) + abs(pts[i + 1][1] - pts[i][1]) for i in range(len(pts) - 1))
        bends = max(0, len(pts) - 2)
        cross = tracker.polyline_crossings(pts)
        score = length + bends * 48.0 + cross * 26.0
        if score < best_score:
            best_score = score
            best = pts
    return best


def _choose_tfd_ports_and_route(
    src: NodeShape,
    dst: NodeShape,
    src_slot: int,
    dst_slot: int,
    obstacles: list[NodeShape],
    same_lane: bool,
    tracker: _TrackReservation,
    *,
    min_x: float,
    min_y: float,
    lane_dividers_y: list[float],
    preferred_src_side: str | None = None,
) -> tuple[int, int, list[tuple[float, float]]]:
    """Route a TFD connector with strict box avoidance, track separation, and A* fallback."""
    src_box = _node_box(src, pad=0.0)
    dst_box = _node_box(dst, pad=0.0)
    src_guard_box = (src.left, src.top, src.right, src.bottom)
    dst_guard_box = (dst.left, dst.top, dst.right, dst.bottom)
    other_nodes = [
        n for n in obstacles
        if n.uid not in (src.uid, dst.uid) and n.kind not in ("tfd_lane", "dfd_boundary", "label")
    ]
    side_pairs = _candidate_side_pairs(src, dst, same_lane)
    if preferred_src_side:
        pref_first = [p for p in side_pairs if p[0] == preferred_src_side]
        # Ensure at least one sensible entry side exists for preferred_src_side
        if not pref_first:
            h_d = "left" if dst.x >= src.x else "right"
            v_d = "top" if dst.y >= src.y else "bottom"
            pref_first = [(preferred_src_side, h_d), (preferred_src_side, v_d)]
        rest = [p for p in side_pairs if p[0] != preferred_src_side]
        side_pairs = pref_first + rest

    # Tier 1: strict clearance (_OBSTACLE_PAD=14.0) + full track separation (_MIN_TRACK_PITCH=12.0)
    tiers = [
        (_OBSTACLE_PAD, _MIN_TRACK_PITCH),
        (_OBSTACLE_PAD, 8.0),
        (8.0, 8.0),
        (2.0, 6.0),
        (0.5, 0.0),
    ]

    for pad, pitch in tiers:
        other_boxes = [_node_box(n, pad=pad) for n in other_nodes]

        # 1. Fast templates in preferred port-side order (pick lowest-cost among first clean matches)
        best_choice: tuple[float, int, int, list[tuple[float, float]]] | None = None
        for pref_idx, (src_side, dst_side) in enumerate(side_pairs):
            from_cp = _pick_side_port(src, src_side, src_slot)
            to_cp = _pick_side_port(dst, dst_side, dst_slot)
            bx, by = src.cpoint_world(from_cp)
            ex, ey = dst.cpoint_world(to_cp)
            pts = _fast_template_routes(
                bx, by, src_side, ex, ey, dst_side,
                src_box, dst_box, src_guard_box, dst_guard_box, other_boxes, tracker,
                pad=pad, pitch=pitch, min_x=min_x, min_y=min_y,
            )
            if pts is not None:
                length = sum(abs(pts[i + 1][0] - pts[i][0]) + abs(pts[i + 1][1] - pts[i][1]) for i in range(len(pts) - 1))
                bends = max(0, len(pts) - 2)
                cross = tracker.polyline_crossings(pts)
                lane_pen = sum(
                    220.0 for i in range(len(pts) - 1)
                    if abs(pts[i][1] - pts[i + 1][1]) < 1e-3 and any(abs(pts[i][1] - ly) < 12.0 for ly in lane_dividers_y)
                )
                side_pen = 240.0 if (preferred_src_side and src_side != preferred_src_side) else 0.0
                score = length + bends * 48.0 + cross * 26.0 + lane_pen + pref_idx * 18.0 + side_pen
                if best_choice is None or score < best_choice[0]:
                    best_choice = (score, from_cp, to_cp, pts)
        if best_choice is not None:
            _, from_cp, to_cp, pts = best_choice
            jog_obs = [_node_box(n, pad=2.0) for n in other_nodes] + [
                (src_guard_box[0] + 1.0, src_guard_box[1] + 1.0, src_guard_box[2] - 1.0, src_guard_box[3] - 1.0),
                (dst_guard_box[0] + 1.0, dst_guard_box[1] + 1.0, dst_guard_box[2] - 1.0, dst_guard_box[3] - 1.0),
            ]
            pts = _remove_micro_jogs(pts, jog_obs, min_x=min_x, min_y=min_y, max_jog=8.0)
            tracker.register_polyline(pts)
            return (from_cp, to_cp, pts)

        # 2. Full orthogonal Hanan-grid A* across preferred side pairs
        # Include all 4 cardinal sides as extra options if preferred list missed something
        all_sides = list(side_pairs)
        for s1 in ("right", "bottom", "top", "left"):
            for s2 in ("left", "top", "bottom", "right"):
                if (s1, s2) not in all_sides:
                    all_sides.append((s1, s2))

        for pref_idx, (src_side, dst_side) in enumerate(all_sides[:8] if pad >= 8.0 else all_sides):
            from_cp = _pick_side_port(src, src_side, src_slot)
            to_cp = _pick_side_port(dst, dst_side, dst_slot)
            bx, by = src.cpoint_world(from_cp)
            ex, ey = dst.cpoint_world(to_cp)
            pts = _astar_orthogonal_route(
                bx, by, src_side, ex, ey, dst_side,
                src_box, dst_box, src_guard_box, dst_guard_box, other_boxes, tracker,
                pad=pad, pitch=pitch, min_x=min_x, min_y=min_y,
                lane_dividers_y=lane_dividers_y,
            )
            if pts is not None:
                length = sum(abs(pts[i + 1][0] - pts[i][0]) + abs(pts[i + 1][1] - pts[i][1]) for i in range(len(pts) - 1))
                bends = max(0, len(pts) - 2)
                cross = tracker.polyline_crossings(pts)
                lane_pen = sum(
                    220.0 for i in range(len(pts) - 1)
                    if abs(pts[i][1] - pts[i + 1][1]) < 1e-3 and any(abs(pts[i][1] - ly) < 12.0 for ly in lane_dividers_y)
                )
                side_pen = 240.0 if (preferred_src_side and src_side != preferred_src_side) else 0.0
                score = length + bends * 48.0 + cross * 26.0 + lane_pen + pref_idx * 16.0 + side_pen
                if best_choice is None or score < best_choice[0]:
                    best_choice = (score, from_cp, to_cp, pts)
        if best_choice is not None:
            _, from_cp, to_cp, pts = best_choice
            jog_obs = [_node_box(n, pad=2.0) for n in other_nodes] + [
                (src_guard_box[0] + 1.0, src_guard_box[1] + 1.0, src_guard_box[2] - 1.0, src_guard_box[3] - 1.0),
                (dst_guard_box[0] + 1.0, dst_guard_box[1] + 1.0, dst_guard_box[2] - 1.0, dst_guard_box[3] - 1.0),
            ]
            pts = _remove_micro_jogs(pts, jog_obs, min_x=min_x, min_y=min_y, max_jog=8.0)
            tracker.register_polyline(pts)
            return (from_cp, to_cp, pts)

    # Ultimate fallback (only reached if graph geometry is completely degenerate/overlapping)
    src_side, dst_side = side_pairs[0]
    from_cp = _pick_side_port(src, src_side, src_slot)
    to_cp = _pick_side_port(dst, dst_side, dst_slot)
    bx, by = src.cpoint_world(from_cp)
    ex, ey = dst.cpoint_world(to_cp)
    pts = _remove_collinear([(bx, by), (ex, by), (ex, ey)])
    tracker.register_polyline(pts)
    return (from_cp, to_cp, pts)


def _place_tfd_label(
    pts: list[tuple[float, float]],
    label: str,
    node_boxes: list[tuple[float, float, float, float]],
    placed_labels: list[tuple[float, float, float, float]],
    pair_idx: int,
    *,
    forbidden_rects: list[tuple[float, float, float, float]] | None = None,
    lane_dividers_y: list[float] | None = None,
    other_segs: list[tuple[tuple[float, float], tuple[float, float]]] | None = None,
    prefer_first_seg: bool = False,
) -> tuple[float, float]:
    lw = estimate_edge_label_width(label, 10.0, min_width=40.0)
    lh = 20.0
    f_rects = forbidden_rects or []
    div_ys = lane_dividers_y or []
    o_segs = other_segs or []

    def _on_lane_div(box: tuple[float, float, float, float], pad: float = 2.0) -> bool:
        return any(box[1] - pad <= ly <= box[3] + pad for ly in div_ys)

    segs: list[tuple[float, int, tuple[float, float], tuple[float, float]]] = []
    for i in range(len(pts) - 1):
        a, b = pts[i], pts[i + 1]
        length = abs(b[0] - a[0]) + abs(b[1] - a[1])
        is_horiz = abs(b[1] - a[1]) < 1.5
        boost = 2.5 if (prefer_first_seg and i == 0 and length >= 14.0) else (1.2 if is_horiz else 1.0)
        segs.append((length * boost, i, a, b))
    segs.sort(key=lambda s: -s[0])

    sign_order = (-1.0, 1.0) if pair_idx % 2 == 0 else (1.0, -1.0)
    candidates: list[tuple[float, float, float]] = []  # (cx, cy, base_pen)
    for seg_rank, (_, seg_idx, a, b) in enumerate(segs):
        seg_len = abs(b[0] - a[0]) + abs(b[1] - a[1])
        if seg_len < 10.0:
            continue
        is_horiz = abs(b[1] - a[1]) < 1.5
        t_list = (0.35, 0.5, 0.25, 0.65, 0.75, 0.15, 0.85) if prefer_first_seg else (0.5, 0.35, 0.65, 0.25, 0.75, 0.15, 0.85)
        for t in t_list:
            mx = a[0] + (b[0] - a[0]) * t
            my = a[1] + (b[1] - a[1]) * t
            bp = seg_rank * 6.0 + abs(t - 0.5) * 4.0
            if prefer_first_seg and seg_idx == 0:
                bp -= 4.0
            if is_horiz:
                # Keep label tightly tethered to its own horizontal arrow; only allow extra vertical
                # clearance above/below a short connector when the label itself is wider than the gap.
                dy_opts = [(14.0, 0.0), (20.0, 8.0)]
                if seg_len < lw + 8.0:
                    dy_opts.extend([(36.0, 22.0), (42.0, 30.0)])
                for dy, off_p in dy_opts:
                    for sgn in sign_order:
                        candidates.append((mx, my + sgn * dy, bp + off_p))
                candidates.append((mx, my, bp + 40.0))
            else:
                # Keep label cleanly beside its own vertical arrow (avoid covering the vertical shaft when possible)
                for sgn in sign_order:
                    candidates.append((mx + sgn * (lw * 0.5 + 8.0), my, bp))
                    candidates.append((mx + sgn * (lw * 0.5 + 15.0), my, bp + 8.0))
                candidates.append((mx, my, bp + 160.0))

    # For very short vertical connectors (e.g. direct ledger->action <= 28px), always allow midpoint beside the shaft
    if not candidates and len(pts) >= 2:
        a, b = pts[0], pts[-1]
        mx, my = (a[0] + b[0]) * 0.5, (a[1] + b[1]) * 0.5
        for sgn in sign_order:
            candidates.append((mx + sgn * (lw * 0.5 + 8.0), my, 0.0))
        candidates.append((mx, my, 160.0))

    def _seg_hits_rect(box: tuple[float, float, float, float], seg_list: list[tuple[tuple[float, float], tuple[float, float]]]) -> int:
        hits = 0
        for s0, s1 in seg_list:
            if _segment_hits_box(s0, s1, box):
                hits += 1
        return hits

    best_clean: tuple[float, float] | None = None
    best_clean_cost = 1e9
    for cx, cy, bp in candidates:
        box = (cx - lw * 0.5, cy - lh * 0.5, cx + lw * 0.5, cy + lh * 0.5)
        if any(_rect_intersects(box, nb, pad=4.0) for nb in node_boxes):
            continue
        if any(_rect_intersects(box, fb, pad=3.0) for fb in f_rects):
            continue
        if any(_rect_intersects(box, lb, pad=3.0) for lb in placed_labels):
            continue
        div_pen = 300.0 if _on_lane_div(box, pad=2.0) else 0.0
        seg_pen = _seg_hits_rect(box, o_segs) * 90.0 + bp + div_pen
        if seg_pen < best_clean_cost:
            best_clean_cost = seg_pen
            best_clean = (cx, cy)
            if seg_pen < 4.0:
                break

    if best_clean is not None and best_clean_cost < 260.0:
        placed_labels.append((best_clean[0] - lw * 0.5, best_clean[1] - lh * 0.5, best_clean[0] + lw * 0.5, best_clean[1] + lh * 0.5))
        return best_clean

    best = (candidates[0][0], candidates[0][1]) if candidates else (pts[0][0], pts[0][1] - 11.0)
    best_cost = 1e18
    for cx, cy, bp in candidates:
        box = (cx - lw * 0.5, cy - lh * 0.5, cx + lw * 0.5, cy + lh * 0.5)
        cost = bp
        for nb in node_boxes:
            if _rect_intersects(box, nb, pad=2.0):
                ox = max(0.0, min(box[2], nb[2]) - max(box[0], nb[0]))
                oy = max(0.0, min(box[3], nb[3]) - max(box[1], nb[1]))
                cost += (12000.0 + ox * oy * 20.0) if (ox > 0.0 and oy > 0.0) else 2000.0
        for fb in f_rects:
            if _rect_intersects(box, fb, pad=2.0):
                cost += 12000.0
        if _on_lane_div(box, pad=1.5):
            cost += 4500.0
        for lb in placed_labels:
            if _rect_intersects(box, lb, pad=2.0):
                cost += 7000.0
        cost += _seg_hits_rect(box, o_segs) * 600.0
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

    # 4. Compute column grid first so wide 6+ column flows can wrap labels into compact boxes
    cols = _compute_columns(node_ids, kinds, valid_flows, explicit_cols, node_role=node_role)
    max_col = max(cols.values(), default=0)
    compact_wrap = max_col + 1 >= 6

    next_id = id_start
    nodes_by_uid: dict[str, NodeShape] = {}
    for uid in node_ids:
        item = node_meta[uid]
        kind = kinds[uid]
        name = str(item.get("name", item.get("label", uid))).strip()
        if compact_wrap and kind in ("tfd_action", "tfd_document", "tfd_ledger", "tfd_card") and "\n" not in name and len(name) >= 8:
            name = _wrap_cjk_label(name, max_chars_per_line=5)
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
            stroke_width=1.8,
            bold=(kind in ("tfd_actor", "tfd_action", "tfd_decision")),
            font_size=12.0 if kind == "tfd_actor" else 11.5,
            header_ratio=0.26,
            copies=copies,
            cpoints=cpoints,
        )
        next_id += 1

    # 5. Lay out nodes (compact swimlane or free-flow targeting 1.7:1 ~ 2.3:1)
    is_dense = len(valid_flows) >= 12 or len(node_ids) >= 14
    col_gap = 44.0 if is_dense else 38.0
    row_gap = 38.0 if is_dense else 34.0
    lane_pad_y = 26.0 if is_dense else 22.0
    lane_pad_x = 16.0 if is_dense else 14.0
    if use_lanes:
        max_role_tw = max(
            (estimate_text_width(role_names[rid], 12.0) for rid in role_ids),
            default=60.0,
        )
        header_w = max(84.0, min(122.0, max_role_tw + 20.0))
    else:
        header_w = 0.0

    # Column widths based on widest node in each column (plus small reserve for doc copy offsets)
    col_widths: list[float] = []
    for c in range(max_col + 1):
        in_c = [nodes_by_uid[u] for u in node_ids if cols[u] == c]
        cw = max((n.width + (n.copies - 1) * 5.0 for n in in_c), default=96.0)
        col_widths.append(max(96.0, cw))

    col_centers: list[float] = []
    cursor_x = header_w + lane_pad_x
    for cw in col_widths:
        col_centers.append(cursor_x + cw * 0.5)
        cursor_x += cw + col_gap
    content_right = cursor_x - col_gap + lane_pad_x

    lane_nodes: list[NodeShape] = []
    top_start = 62.0 if title else 24.0
    left_margin = 28.0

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
                    stroke_width=1.3,
                    bold=True,
                    font_size=12.0,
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

    # 6. Route connectors with strict obstacle avoidance, track reservation & collision-free labels
    pair_counts: dict[tuple[str, str], int] = defaultdict(int)
    for f in valid_flows:
        u = str(f.get("from", "")).strip()
        v = str(f.get("to", "")).strip()
        pair_counts[(min(u, v), max(u, v))] += 1

    # Assign vertical/horizontal spread slots for nodes with multiple outgoing/incoming edges
    out_by_node: dict[str, list[int]] = defaultdict(list)
    in_by_node: dict[str, list[int]] = defaultdict(list)
    for idx, f in enumerate(valid_flows):
        u = str(f.get("from", "")).strip()
        v = str(f.get("to", "")).strip()
        out_by_node[u].append(idx)
        in_by_node[v].append(idx)

    # Check decision diamonds for missing negative/reject branch AND assign distinct exit vertices
    preferred_src_side_by_idx: dict[int, str] = {}
    decision_outgoing_indices: set[int] = set()
    for u, idxs in out_by_node.items():
        if kinds[u] != "tfd_decision":
            continue
        if len(idxs) < 2:
            warnings.append(
                f"TFD decision '{u}' ({nodes_by_uid[u].label}) has only {len(idxs)} outgoing branch(es); "
                "add both 是/通过 and 否/驳回 branches for completeness."
            )
            continue
        decision_outgoing_indices.update(idxs)
        nu = nodes_by_uid[u]
        pos_idxs = [k for k in idxs if _classify_decision_branch(str(valid_flows[k].get("label", ""))) == "pos"]
        neg_idxs = [k for k in idxs if _classify_decision_branch(str(valid_flows[k].get("label", ""))) == "neg"]
        other_idxs = [k for k in idxs if k not in pos_idxs and k not in neg_idxs]
        used_sides: set[str] = set()

        def _pick_free_side(preferred: list[str]) -> str:
            for s in preferred:
                if s not in used_sides:
                    used_sides.add(s)
                    return s
            return preferred[0]

        for k in pos_idxs:
            dst = nodes_by_uid[str(valid_flows[k].get("to", "")).strip()]
            prefs = ["right", "bottom", "top", "left"] if dst.x >= nu.x - 10.0 else ["left", "bottom", "top", "right"]
            preferred_src_side_by_idx[k] = _pick_free_side(prefs)
        for k in neg_idxs:
            dst = nodes_by_uid[str(valid_flows[k].get("to", "")).strip()]
            if dst.y < nu.y - 20.0:
                prefs = ["top", "bottom", "left", "right"]
            else:
                prefs = ["bottom", "top", "left", "right"]
            preferred_src_side_by_idx[k] = _pick_free_side(prefs)
        for k in other_idxs:
            dst = nodes_by_uid[str(valid_flows[k].get("to", "")).strip()]
            if abs(dst.x - nu.x) >= abs(dst.y - nu.y):
                prefs = ["right", "bottom", "top", "left"] if dst.x >= nu.x else ["left", "bottom", "top", "right"]
            else:
                prefs = ["bottom", "top", "right", "left"] if dst.y >= nu.y else ["top", "bottom", "right", "left"]
            preferred_src_side_by_idx[k] = _pick_free_side(prefs)

    src_slot_by_idx: dict[int, int] = {}
    dst_slot_by_idx: dict[int, int] = {}
    for u, idxs in out_by_node.items():
        if len(idxs) == 1:
            src_slot_by_idx[idxs[0]] = 0
        else:
            idxs_sorted = sorted(
                idxs,
                key=lambda k: (
                    nodes_by_uid[str(valid_flows[k].get("to", "")).strip()].y,
                    nodes_by_uid[str(valid_flows[k].get("to", "")).strip()].x,
                ),
            )
            slots = (-1, 1) if len(idxs_sorted) == 2 else (-1, 0, 1)
            for pos, k in enumerate(idxs_sorted):
                src_slot_by_idx[k] = slots[pos % len(slots)]
    for v, idxs in in_by_node.items():
        if len(idxs) == 1:
            dst_slot_by_idx[idxs[0]] = 0
        else:
            idxs_sorted = sorted(
                idxs,
                key=lambda k: (
                    nodes_by_uid[str(valid_flows[k].get("from", "")).strip()].y,
                    nodes_by_uid[str(valid_flows[k].get("from", "")).strip()].x,
                ),
            )
            slots = (-1, 1) if len(idxs_sorted) == 2 else (-1, 0, 1)
            for pos, k in enumerate(idxs_sorted):
                dst_slot_by_idx[k] = slots[pos % len(slots)]

    # Route short/local edges first so long return/cross-lane wires arch cleanly around them
    route_order = sorted(
        range(len(valid_flows)),
        key=lambda k: (
            1 if nodes_by_uid[str(valid_flows[k].get("to", "")).strip()].x < nodes_by_uid[str(valid_flows[k].get("from", "")).strip()].x - 20.0 else 0,
            abs(nodes_by_uid[str(valid_flows[k].get("to", "")).strip()].x - nodes_by_uid[str(valid_flows[k].get("from", "")).strip()].x)
            + abs(nodes_by_uid[str(valid_flows[k].get("to", "")).strip()].y - nodes_by_uid[str(valid_flows[k].get("from", "")).strip()].y),
            k,
        ),
    )

    tracker = _TrackReservation(min_pitch=_MIN_TRACK_PITCH)
    min_route_x = (left_margin + header_w + _SWIMLANE_BORDER_PAD) if use_lanes else 18.0
    min_route_y = (top_start + 8.0) if use_lanes else ((top_start - 18.0) if title else 16.0)
    lane_dividers_y = [ln.bottom for ln in lane_nodes[:-1]]
    all_tfd_nodes = list(nodes_by_uid.values())

    routed_by_idx: dict[int, tuple[int, int, list[tuple[float, float]]]] = {}
    for idx in route_order:
        f = valid_flows[idx]
        u = str(f.get("from", "")).strip()
        v = str(f.get("to", "")).strip()
        nu, nv = nodes_by_uid[u], nodes_by_uid[v]
        same_lane = use_lanes and (node_role[u] == node_role[v])
        routed_by_idx[idx] = _choose_tfd_ports_and_route(
            nu, nv,
            src_slot_by_idx.get(idx, 0),
            dst_slot_by_idx.get(idx, 0),
            all_tfd_nodes,
            same_lane,
            tracker,
            min_x=min_route_x,
            min_y=min_route_y,
            lane_dividers_y=lane_dividers_y,
            preferred_src_side=preferred_src_side_by_idx.get(idx),
        )

    # Place labels cleanly away from all nodes, swimlane header strip, other labels, and other wires
    node_boxes = [_node_box(n, pad=0.0) for n in all_tfd_nodes]
    header_forbidden = (
        [(left_margin, 0.0, left_margin + header_w, 1e6), (0.0, 0.0, 1e6, top_start + 2.0)]
        if use_lanes
        else []
    )
    placed_labels: list[tuple[float, float, float, float]] = []
    pair_seen: dict[tuple[str, str], int] = defaultdict(int)
    edges: list[EdgeConnector] = []

    all_edge_segs_by_idx: dict[int, list[tuple[tuple[float, float], tuple[float, float]]]] = {}
    for idx, (_, _, pts) in routed_by_idx.items():
        all_edge_segs_by_idx[idx] = [(pts[i], pts[i + 1]) for i in range(len(pts) - 1)]

    for idx, f in enumerate(valid_flows):
        u = str(f.get("from", "")).strip()
        v = str(f.get("to", "")).strip()
        nu, nv = nodes_by_uid[u], nodes_by_uid[v]
        lbl = str(f.get("label", "")).strip()

        pair_key = (min(u, v), max(u, v))
        p_idx = pair_seen[pair_key]
        pair_seen[pair_key] += 1

        from_cp, to_cp, pts = routed_by_idx[idx]
        other_segs = [
            seg for j, segs in all_edge_segs_by_idx.items()
            if j != idx
            for seg in segs
        ]
        lbl_pos = (
            _place_tfd_label(
                pts, lbl, node_boxes, placed_labels, p_idx,
                forbidden_rects=header_forbidden,
                lane_dividers_y=lane_dividers_y,
                other_segs=other_segs,
                prefer_first_seg=(idx in decision_outgoing_indices),
            )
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
                stroke_width=1.7,
                font_size=10.0,
            )
        )
        next_id += 1

    # 7. Assemble final page + dimensions + title banner (extend swimlanes if return/bypass wires widen canvas)
    max_route_x = max(
        [n.right for n in nodes_by_uid.values()]
        + [p[0] for e in edges for p in e.points]
        + [b[2] for b in placed_labels],
        default=720.0,
    )
    if lane_nodes:
        target_lane_right = max(max(ln.right for ln in lane_nodes), max_route_x + 28.0)
        for ln in lane_nodes:
            if target_lane_right > ln.right:
                new_w = target_lane_right - ln.left
                ln.x = ln.left + new_w * 0.5
                ln.width = new_w

    all_nodes: list[NodeShape] = lane_nodes + list(nodes_by_uid.values())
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
    page_w = max(720.0, max_x + 28.0)
    page_h = max(260.0, max_y + 28.0)

    if title:
        all_nodes.append(
            NodeShape(
                uid="__title__",
                edraw_id=next_id,
                kind="label",
                x=page_w * 0.5,
                y=28.0,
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
