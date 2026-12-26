"""Check 1 — 3-Layer DFD validator (official NWAFU rules & parent-child balance).

Directly understands `scripts/edraw/` JSON diagram specs (single-page files or
multi-page `{"pages": [...]}` bundles).

Rules checked:
- ID patterns: E<n>, P0 / P<n> / P<n>.<m>..., F<n>, S<n>
- Redline 1 (DFD-R1): every flow has at least one process (P) endpoint
- Redline 2 (DFD-R2): strict parent-child boundary balance across levels
- Redline 3 (DFD-R3): data conservation (every P has >=1 input and >=1 output)
- Redline 4 (DFD-R4): store read/write sanity warnings (write-only / read-only)
- Guidelines: child process count 3..8, uniform decomposition depth
"""

from __future__ import annotations

import json
import re
import sys
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from json_schema import load_json_strict

_SCRIPTS_DIR = Path(__file__).resolve().parent.parent
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

from core.course_config import load_course_config

EXT_ID_RE = re.compile(r"^E[1-9]\d*$")
PROC_ID_RE = re.compile(r"^P(0|[1-9]\d*(\.[1-9]\d*)*)$")
FLOW_ID_RE = re.compile(r"^F[1-9]\d*$")
STORE_ID_RE = re.compile(r"^S[1-9]\d*$")


@dataclass
class Issue:
    severity: str  # "error" | "warning" | "info"
    code: str
    message: str
    context: str = ""

    def to_dict(self) -> dict[str, str]:
        d = {"severity": self.severity, "code": self.code, "message": self.message}
        if self.context:
            d["context"] = self.context
        return d


@dataclass
class FlowInfo:
    fid: str
    label: str
    src: str
    dst: str
    page: str


@dataclass
class DfdPageModel:
    page_name: str
    source_file: str
    parent_id: str | None
    level: int
    externals: dict[str, str] = field(default_factory=dict)  # id -> name
    processes: dict[str, str] = field(default_factory=dict)  # id -> name
    stores: dict[str, tuple[str, bool]] = field(default_factory=dict)  # id -> (name, inside_boundary_explicit_or_default)
    stores_explicit_inside: dict[str, bool | None] = field(default_factory=dict)
    flows: list[FlowInfo] = field(default_factory=list)


@dataclass
class DfdSummary:
    pages: list[DfdPageModel] = field(default_factory=list)
    flows: dict[str, dict[str, Any]] = field(default_factory=dict)
    stores: dict[str, dict[str, Any]] = field(default_factory=dict)
    all_processes: dict[str, dict[str, Any]] = field(default_factory=dict)
    leaf_processes: dict[str, dict[str, Any]] = field(default_factory=dict)
    parent_processes: set[str] = field(default_factory=set)
    levels_present: list[int] = field(default_factory=list)
    issues: list[Issue] = field(default_factory=list)


def _norm_label(text: str) -> str:
    return re.sub(r"\s+", "", text or "")


def _proc_depth(pid: str) -> int:
    if pid == "P0":
        return 0
    if not pid.startswith("P"):
        return -1
    return len(pid[1:].split("."))


def _expected_parent(pid: str) -> str | None:
    if pid == "P0":
        return None
    if not PROC_ID_RE.match(pid):
        return None
    parts = pid[1:].split(".")
    if len(parts) == 1:
        return "P0"
    return "P" + ".".join(parts[:-1])


def _extract_boundary_id(boundary: Any) -> str | None:
    if isinstance(boundary, dict):
        raw = str(boundary.get("id", "")).strip()
        return raw or None
    if isinstance(boundary, str):
        raw = boundary.strip()
        # Accept "P0 玩具进销存管理系统" or plain "P0"
        token = raw.split()[0] if raw else ""
        return token if PROC_ID_RE.match(token) else (raw or None)
    return None


def load_dfd_specs(paths: list[Path]) -> tuple[list[tuple[str, dict[str, Any]]], list[Issue]]:
    """Load DFD page specs from JSON files (supporting multi-page `pages` arrays)."""
    specs: list[tuple[str, dict[str, Any]]] = []
    issues: list[Issue] = []
    for path in paths:
        res = load_json_strict(path)
        if res.status == "MISSING":
            issues.append(Issue("error", "DFD-FILE-NOT-FOUND", res.format_error()))
            continue
        if res.status in ("EMPTY", "INVALID"):
            issues.append(Issue("error", "DFD-JSON-INVALID", res.format_error()))
            continue
        raw = res.data
        if isinstance(raw, dict) and isinstance(raw.get("pages"), list):
            if len(raw["pages"]) == 0:
                issues.append(
                    Issue("error", "DFD-EMPTY-PAGE", f"DFD bundle '{path.name}' contains an empty 'pages' array", path.name)
                )
                continue
            for idx, page in enumerate(raw["pages"], start=1):
                if isinstance(page, dict):
                    specs.append((f"{path.name}#p{idx}", page))
                else:
                    issues.append(
                        Issue("error", "DFD-SPEC-INVALID", f"Page {idx} in {path} must be a JSON object")
                    )
        elif isinstance(raw, dict):
            specs.append((path.name, raw))
        else:
            issues.append(Issue("error", "DFD-SPEC-INVALID", f"DFD spec {path} must be a JSON object"))
    return specs, issues


_NON_DFD_KEYS = frozenset(
    {"data_items", "data_structures", "data_flows", "data_stores", "entities", "relationships", "relations"}
)


def _looks_like_dfd_obj(obj: Any) -> bool:
    if not isinstance(obj, dict):
        return False
    if any(k in obj for k in _NON_DFD_KEYS):
        return False
    return any(k in obj for k in ("flows", "externals", "stores", "boundary", "processes"))


def _is_dfd_spec_file(path: Path) -> bool:
    """Return True if a JSON file looks like a DFD spec (used when auto-scanning --dfd-dir)."""
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        # Keep unreadable/broken JSON so load_dfd_specs reports an explicit error.
        return True
    if not isinstance(raw, dict):
        return False
    if isinstance(raw.get("pages"), list):
        pages = [p for p in raw["pages"] if isinstance(p, dict)]
        return bool(pages) and any(_looks_like_dfd_obj(p) for p in pages)
    return _looks_like_dfd_obj(raw)


def _is_dfd_bundle_file(path: Path) -> bool:
    """Return True if a JSON file is a multi-page DFD bundle wrapper."""
    if path.name.lower().endswith("_bundle.json"):
        return True
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return False
    if not isinstance(raw, dict) or not isinstance(raw.get("pages"), list):
        return False
    return not any(k in raw for k in ("flows", "externals", "stores", "processes"))


def collect_dfd_paths(
    dfd_files: list[str],
    dfd_dirs: list[str],
    *,
    exclude_paths: set[Path] | None = None,
) -> tuple[list[Path], list[Issue]]:
    paths: list[Path] = []
    issues: list[Issue] = []
    excluded = {p.resolve() for p in (exclude_paths or set())}
    for d in dfd_dirs:
        dp = Path(d).expanduser()
        if not dp.is_dir():
            issues.append(Issue("error", "DFD-DIR-NOT-FOUND", f"DFD directory not found: {dp}"))
            continue
        single_pages: list[Path] = []
        bundles: list[Path] = []
        for p in sorted(dp.glob("*.json")):
            if not p.is_file():
                continue
            if p.resolve() in excluded:
                continue
            if not _is_dfd_spec_file(p):
                continue
            if _is_dfd_bundle_file(p):
                bundles.append(p)
            else:
                single_pages.append(p)
        # Skip multi-page bundle wrappers when split single-page DFD files coexist
        # so both layouts can live in the same directory without DFD-DUP-DECOMPOSITION.
        found = single_pages if single_pages else bundles
        if not found:
            issues.append(Issue("warning", "DFD-DIR-EMPTY", f"No DFD .json files found in DFD directory: {dp}"))
        paths.extend(found)
    for f in dfd_files:
        paths.append(Path(f).expanduser())
    return paths, issues


def _parse_page(source_file: str, spec: dict[str, Any], issues: list[Issue]) -> DfdPageModel:
    page_name = str(spec.get("page_name") or spec.get("title") or source_file).strip()
    parent_id = _extract_boundary_id(spec.get("boundary"))

    externals_raw = spec.get("externals", [])
    processes_raw = spec.get("processes", [])
    stores_raw = spec.get("stores", [])
    flows_raw = spec.get("flows", [])

    if parent_id is not None:
        if not PROC_ID_RE.match(parent_id):
            issues.append(
                Issue("error", "DFD-ID-INVALID", f"Boundary process ID '{parent_id}' does not match P0/P<n>/P<n>.<m>", page_name)
            )
        level = _proc_depth(parent_id) + 1 if _proc_depth(parent_id) >= 0 else 1
    else:
        proc_ids = [str(p.get("id", "")).strip() for p in processes_raw if isinstance(p, dict)]
        level = 0 if proc_ids == ["P0"] else 1

    model = DfdPageModel(page_name=page_name, source_file=source_file, parent_id=parent_id, level=level)
    kind_by_id: dict[str, str] = {}

    for group_name, items, id_re in (
        ("external", externals_raw, EXT_ID_RE),
        ("process", processes_raw, PROC_ID_RE),
        ("store", stores_raw, STORE_ID_RE),
    ):
        if not isinstance(items, list):
            issues.append(Issue("error", "DFD-SPEC-INVALID", f"'{group_name}s' must be a list", page_name))
            continue
        for it in items:
            if not isinstance(it, dict):
                issues.append(Issue("error", "DFD-SPEC-INVALID", f"Invalid {group_name} entry: {it!r}", page_name))
                continue
            uid = str(it.get("id", "")).strip()
            name = str(it.get("name", "")).strip()
            if not uid:
                issues.append(Issue("error", "DFD-ID-MISSING", f"{group_name} entry missing 'id'", page_name))
                continue
            if not id_re.match(uid):
                # Allow sibling process stubs (e.g. P2) in externals for inter-process boundary balancing
                if not (group_name == "external" and parent_id is not None and PROC_ID_RE.match(uid)):
                    issues.append(
                        Issue(
                            "error",
                            "DFD-ID-INVALID",
                            f"{group_name} ID '{uid}' does not match official pattern ({id_re.pattern})",
                            page_name,
                        )
                    )
            if uid in kind_by_id:
                issues.append(Issue("error", "DFD-ID-DUP", f"Duplicate node ID '{uid}' on page '{page_name}'", page_name))
                continue
            kind_by_id[uid] = group_name
            if not name:
                issues.append(Issue("warning", "DFD-NAME-EMPTY", f"Node '{uid}' has empty 'name'", page_name))
            if group_name == "external":
                model.externals[uid] = name
            elif group_name == "process":
                model.processes[uid] = name
            else:
                explicit_inside = it["inside_boundary"] if "inside_boundary" in it else None
                model.stores[uid] = (name, bool(explicit_inside) if explicit_inside is not None else True)
                model.stores_explicit_inside[uid] = bool(explicit_inside) if explicit_inside is not None else None

    if not isinstance(flows_raw, list):
        issues.append(Issue("error", "DFD-SPEC-INVALID", "'flows' must be a list", page_name))
        return model

    seen_fids: set[str] = set()
    in_deg: dict[str, int] = defaultdict(int)
    out_deg: dict[str, int] = defaultdict(int)

    for idx, f in enumerate(flows_raw, start=1):
        if not isinstance(f, dict):
            issues.append(Issue("error", "DFD-SPEC-INVALID", f"Invalid flow entry #{idx}", page_name))
            continue
        fid = str(f.get("id", "")).strip()
        label = str(f.get("label", "")).strip()
        src = str(f.get("from", "")).strip()
        dst = str(f.get("to", "")).strip()

        if not fid:
            issues.append(Issue("error", "DFD-ID-MISSING", f"Flow #{idx} ({src}->{dst}) missing 'id'", page_name))
            continue
        if not FLOW_ID_RE.match(fid):
            issues.append(
                Issue("error", "DFD-ID-INVALID", f"Flow ID '{fid}' does not match official pattern F<n>", page_name)
            )
        if fid in seen_fids:
            issues.append(Issue("error", "DFD-ID-DUP", f"Duplicate flow ID '{fid}' on page '{page_name}'", page_name))
        seen_fids.add(fid)

        if not label:
            issues.append(Issue("warning", "DFD-FLOW-LABEL-EMPTY", f"Flow '{fid}' has empty 'label'", page_name))

        if src not in kind_by_id:
            issues.append(Issue("error", "DFD-FLOW-BAD-REF", f"Flow '{fid}' references unknown source '{src}'", page_name))
            continue
        if dst not in kind_by_id:
            issues.append(Issue("error", "DFD-FLOW-BAD-REF", f"Flow '{fid}' references unknown target '{dst}'", page_name))
            continue

        sk, dk = kind_by_id[src], kind_by_id[dst]
        # Redline 1: every flow must touch at least one Process (P)
        if sk != "process" and dk != "process":
            issues.append(
                Issue(
                    "error",
                    "DFD-R1-NO-PROCESS",
                    f"Flow '{fid}' ({src}->{dst}) violates DFD Redline 1: forbidden {sk}->{dk} (must touch P)",
                    page_name,
                )
            )
        if src == dst:
            issues.append(
                Issue("error", "DFD-R1-SELF-LOOP", f"Flow '{fid}' is a self-loop on '{src}'", page_name)
            )

        in_deg[dst] += 1
        out_deg[src] += 1
        model.flows.append(FlowInfo(fid=fid, label=label, src=src, dst=dst, page=page_name))

    # Empty DFD page check (must have >=1 valid process and >=1 valid flow)
    if not model.processes or not model.flows:
        reasons: list[str] = []
        if not model.processes:
            reasons.append("processes is empty")
        if not model.flows:
            reasons.append("0 valid business flows")
        issues.append(
            Issue(
                "error",
                "DFD-EMPTY-PAGE",
                f"DFD page '{page_name}' is empty or has no valid connections ({'; '.join(reasons)})",
                page_name,
            )
        )

    # Redline 3: Data conservation (no black holes / miracle processes / isolated processes)
    for pid in model.processes:
        ind = in_deg[pid]
        outd = out_deg[pid]
        if ind == 0 and outd == 0:
            issues.append(
                Issue("error", "DFD-R3-ISOLATED", f"Process '{pid}' has no input or output flows", page_name)
            )
        elif ind == 0:
            issues.append(
                Issue("error", "DFD-R3-MIRACLE", f"Process '{pid}' has outputs but no inputs (无源之水)", page_name)
            )
        elif outd == 0:
            issues.append(
                Issue("error", "DFD-R3-BLACKHOLE", f"Process '{pid}' has inputs but no outputs (黑洞)", page_name)
            )

    # Child process hierarchy & 3..8 count guideline
    if parent_id is not None:
        n_proc = len(model.processes)
        if n_proc < 3 or n_proc > 8:
            issues.append(
                Issue(
                    "warning",
                    "DFD-GUIDE-PROC-COUNT",
                    f"Decomposed diagram for '{parent_id}' has {n_proc} sub-processes (official guideline: 3–8)",
                    page_name,
                )
            )
        for pid in model.processes:
            exp_parent = _expected_parent(pid)
            if PROC_ID_RE.match(pid) and exp_parent != parent_id:
                issues.append(
                    Issue(
                        "error",
                        "DFD-CHILD-ID-MISMATCH",
                        f"Process '{pid}' under boundary '{parent_id}' does not follow child numbering (expected parent '{exp_parent}')",
                        page_name,
                    )
                )
    elif level == 0:
        if list(model.processes.keys()) != ["P0"]:
            issues.append(
                Issue("error", "DFD-L0-ROOT", f"Level 0 context diagram must contain single process 'P0', found {list(model.processes.keys())}", page_name)
            )

    return model


def _check_parent_child_balance(pages: list[DfdPageModel], issues: list[Issue]) -> None:
    pages_by_parent: dict[str, list[DfdPageModel]] = defaultdict(list)
    proc_owner_pages: dict[str, list[DfdPageModel]] = defaultdict(list)

    for pg in pages:
        if pg.parent_id is not None:
            pages_by_parent[pg.parent_id].append(pg)
        for pid in pg.processes:
            proc_owner_pages[pid].append(pg)

    for parent_id, child_pages in pages_by_parent.items():
        if len(child_pages) > 1:
            names = ", ".join(p.page_name for p in child_pages)
            issues.append(
                Issue("error", "DFD-DUP-DECOMPOSITION", f"Process '{parent_id}' is decomposed multiple times: {names}")
            )
        child_page = child_pages[0]
        owners = proc_owner_pages.get(parent_id, [])
        if not owners:
            issues.append(
                Issue(
                    "warning",
                    "DFD-PARENT-MISSING",
                    f"Child diagram '{child_page.page_name}' declares boundary '{parent_id}', which is not defined on any parent page",
                    child_page.page_name,
                )
            )
            continue
        parent_page = owners[0]

        # Parent boundary flows incident to parent_id
        parent_boundary: dict[str, tuple[str, str, str]] = {}  # fid -> (dir, peer, label)
        external_peers: set[str] = set()
        for fl in parent_page.flows:
            if fl.dst == parent_id:
                parent_boundary[fl.fid] = ("in", fl.src, fl.label)
                external_peers.add(fl.src)
            elif fl.src == parent_id:
                parent_boundary[fl.fid] = ("out", fl.dst, fl.label)
                external_peers.add(fl.dst)

        # Determine child boundary flows:
        # - Always flows touching an external entity (or sibling process stub in externals)
        # - Flows touching a store that is explicitly outside boundary OR connected to parent_id in parent_page
        child_boundary: dict[str, tuple[str, str, str]] = {}
        child_internal_procs = set(child_page.processes.keys())
        for fl in child_page.flows:
            src_in = fl.src in child_internal_procs
            dst_in = fl.dst in child_internal_procs

            def _is_boundary_peer(nid: str) -> bool:
                if nid in child_page.externals:
                    return True
                if nid in child_page.stores:
                    explicit = child_page.stores_explicit_inside.get(nid)
                    if explicit is False:
                        return True
                    if explicit is None and nid in external_peers:
                        return True
                return False

            if dst_in and _is_boundary_peer(fl.src):
                child_boundary[fl.fid] = ("in", fl.src, fl.label)
            elif src_in and _is_boundary_peer(fl.dst):
                child_boundary[fl.fid] = ("out", fl.dst, fl.label)

        ctx = f"{parent_page.page_name} -> {child_page.page_name} ({parent_id})"
        p_ids = set(parent_boundary.keys())
        c_ids = set(child_boundary.keys())

        for fid in sorted(p_ids - c_ids):
            p_dir, p_peer, p_lbl = parent_boundary[fid]
            issues.append(
                Issue(
                    "error",
                    "DFD-R2-BAL-MISSING",
                    f"Parent flow '{fid}' ({p_dir} via {p_peer}, '{p_lbl}') on '{parent_id}' is missing from child boundary",
                    ctx,
                )
            )
        for fid in sorted(c_ids - p_ids):
            c_dir, c_peer, c_lbl = child_boundary[fid]
            issues.append(
                Issue(
                    "error",
                    "DFD-R2-BAL-EXTRA",
                    f"Child boundary flow '{fid}' ({c_dir} via {c_peer}, '{c_lbl}') does not exist on parent '{parent_id}'",
                    ctx,
                )
            )
        for fid in sorted(p_ids & c_ids):
            p_dir, p_peer, p_lbl = parent_boundary[fid]
            c_dir, c_peer, c_lbl = child_boundary[fid]
            if p_dir != c_dir:
                issues.append(
                    Issue(
                        "error",
                        "DFD-R2-BAL-DIR",
                        f"Flow '{fid}' direction mismatch on '{parent_id}': parent={p_dir}, child={c_dir}",
                        ctx,
                    )
                )
            if _norm_label(p_lbl) != _norm_label(c_lbl):
                issues.append(
                    Issue(
                        "error",
                        "DFD-R2-BAL-LABEL",
                        f"Flow '{fid}' label mismatch on '{parent_id}': parent='{p_lbl}', child='{c_lbl}'",
                        ctx,
                    )
                )
            if p_peer != c_peer and (p_peer.startswith("E") or p_peer.startswith("S") or c_peer in child_page.externals):
                issues.append(
                    Issue(
                        "error",
                        "DFD-R2-BAL-PEER",
                        f"Flow '{fid}' external peer mismatch on '{parent_id}': parent={p_peer}, child={c_peer}",
                        ctx,
                    )
                )


def check_dfd(
    paths: list[Path],
    *,
    profile: str = "draft",
    min_levels: int | None = None,
    course_config: str | Path | None = None,
) -> DfdSummary:
    summary = DfdSummary()
    specs, load_issues = load_dfd_specs(paths)
    summary.issues.extend(load_issues)
    if not specs:
        return summary

    for source_file, spec in specs:
        page = _parse_page(source_file, spec, summary.issues)
        summary.pages.append(page)

    summary.levels_present = sorted({pg.level for pg in summary.pages})
    if profile == "release":
        required_levels = min_levels if min_levels is not None else load_course_config(course_config).dfd_levels
        present_set = set(summary.levels_present)
        missing_levels: list[str] = []
        for lv in range(required_levels):
            if lv == 0:
                if 0 not in present_set:
                    missing_levels.append("L0 (top-level context P0)")
            elif lv == 1:
                if 1 not in present_set:
                    missing_levels.append("L1 (first-level decomposition of P0)")
            elif lv == required_levels - 1:
                if not any(p_lv >= lv for p_lv in present_set):
                    if lv == 2:
                        missing_levels.append("L2 (second-level decomposition of at least one L1 process)")
                    else:
                        missing_levels.append(f"L{lv} (level-{lv} decomposition of at least one L{lv - 1} process)")
            else:
                if lv not in present_set:
                    missing_levels.append(f"L{lv} (level-{lv} decomposition)")
        if missing_levels:
            req_desc = " + ".join(
                f">=1 L{lv} page" if lv == required_levels - 1 and lv >= 2 else f"L{lv}"
                for lv in range(required_levels)
            )
            summary.issues.append(
                Issue(
                    "error",
                    "DFD-INCOMPLETE-LEVELS",
                    f"Release profile requires complete {required_levels}-layer DFD ({req_desc}); missing: {', '.join(missing_levels)} (present levels: {summary.levels_present})",
                )
            )

    _check_parent_child_balance(summary.pages, summary.issues)

    # Identify parent vs leaf processes
    for pg in summary.pages:
        if pg.parent_id is not None:
            summary.parent_processes.add(pg.parent_id)

    for pg in summary.pages:
        for pid, pname in pg.processes.items():
            summary.all_processes[pid] = {
                "id": pid,
                "name": pname,
                "page": pg.page_name,
                "depth": _proc_depth(pid),
                "is_leaf": pid not in summary.parent_processes,
            }
            if pid not in summary.parent_processes:
                summary.leaf_processes[pid] = {
                    "id": pid,
                    "name": pname,
                    "page": pg.page_name,
                    "depth": _proc_depth(pid),
                    "inputs": [],
                    "outputs": [],
                }

    # Aggregate flows & stores across pages, checking cross-page naming consistency
    store_readers: dict[str, set[str]] = defaultdict(set)
    store_writers: dict[str, set[str]] = defaultdict(set)

    for pg in summary.pages:
        for sid, (sname, _) in pg.stores.items():
            entry = summary.stores.setdefault(
                sid,
                {"id": sid, "name": sname, "pages": [], "related_processes": set(), "related_leaf_processes": set()},
            )
            entry["pages"].append(pg.page_name)
            if entry["name"] and sname and _norm_label(entry["name"]) != _norm_label(sname):
                summary.issues.append(
                    Issue(
                        "error",
                        "DFD-STORE-NAME-CONFLICT",
                        f"Store '{sid}' has conflicting names across pages: '{entry['name']}' vs '{sname}'",
                        pg.page_name,
                    )
                )

        for fl in pg.flows:
            f_entry = summary.flows.setdefault(
                fl.fid,
                {"id": fl.fid, "name": fl.label, "pages": [], "edges": []},
            )
            f_entry["pages"].append(pg.page_name)
            f_entry["edges"].append((fl.src, fl.dst, pg.page_name))
            if f_entry["name"] and fl.label and _norm_label(f_entry["name"]) != _norm_label(fl.label):
                summary.issues.append(
                    Issue(
                        "error",
                        "DFD-FLOW-NAME-CONFLICT",
                        f"Flow '{fl.fid}' has conflicting labels across pages: '{f_entry['name']}' vs '{fl.label}'",
                        pg.page_name,
                    )
                )

            if fl.src in summary.leaf_processes and fl.fid not in summary.leaf_processes[fl.src]["outputs"]:
                summary.leaf_processes[fl.src]["outputs"].append(fl.fid)
            if fl.dst in summary.leaf_processes and fl.fid not in summary.leaf_processes[fl.dst]["inputs"]:
                summary.leaf_processes[fl.dst]["inputs"].append(fl.fid)

            if fl.src in pg.stores:
                store_readers[fl.src].add(fl.dst)
                summary.stores[fl.src]["related_processes"].add(fl.dst)
                if fl.dst in summary.leaf_processes:
                    summary.stores[fl.src]["related_leaf_processes"].add(fl.dst)
            if fl.dst in pg.stores:
                store_writers[fl.dst].add(fl.src)
                summary.stores[fl.dst]["related_processes"].add(fl.src)
                if fl.src in summary.leaf_processes:
                    summary.stores[fl.dst]["related_leaf_processes"].add(fl.src)

    # Redline 4: store read/write sanity warnings across whole model
    for sid, sinfo in sorted(summary.stores.items()):
        writers = store_writers.get(sid, set())
        readers = store_readers.get(sid, set())
        if not writers and not readers:
            summary.issues.append(Issue("warning", "DFD-R4-STORE-ISOLATED", f"Store '{sid}' ({sinfo['name']}) has no reads or writes"))
        elif not writers:
            summary.issues.append(Issue("warning", "DFD-R4-STORE-READONLY", f"Store '{sid}' ({sinfo['name']}) is only read, never written"))
        elif not readers:
            summary.issues.append(Issue("warning", "DFD-R4-STORE-WRITEONLY", f"Store '{sid}' ({sinfo['name']}) is only written, never read"))

    # Guideline: uniform decomposition depth across leaf processes
    leaf_depths = {info["depth"] for info in summary.leaf_processes.values() if info["depth"] >= 0}
    if len(leaf_depths) > 1:
        detail = ", ".join(
            f"{pid}(L{info['depth']})" for pid, info in sorted(summary.leaf_processes.items())
        )
        summary.issues.append(
            Issue(
                "warning",
                "DFD-GUIDE-UNIFORM-DEPTH",
                f"Leaf processes have non-uniform decomposition depths {sorted(leaf_depths)}: {detail}",
            )
        )

    return summary
