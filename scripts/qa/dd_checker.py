"""Check 2 — 5-Table Data Dictionary validator & DFD <-> DD cross-consistency.

Official NWAFU tables (from requirements-analysis-guide.md):
1. data_items (DI-n)       : id, name, meaning, relation, type, length, range
2. data_structures (DS-n)  : id, name, meaning, composition
3. data_flows (Fn)         : id, name, description, source, target, composition, volume, peak_volume
4. processes (Pn.m leaf!)  : id, name, description, inputs, logic, outputs, frequency
5. data_stores (Sn)        : id, name, description, composition, related_processes
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from dfd_checker import FLOW_ID_RE, PROC_ID_RE, STORE_ID_RE, DfdSummary, Issue
from json_schema import load_json_strict

DI_ID_RE = re.compile(r"^DI-[1-9]\d*$")
DS_ID_RE = re.compile(r"^DS-[1-9]\d*$")

TABLE_SPECS: dict[str, tuple[str, re.Pattern[str], tuple[str, ...]]] = {
    "data_items": (
        "数据项(DI-n)",
        DI_ID_RE,
        ("id", "name", "meaning", "relation", "type", "length", "range"),
    ),
    "data_structures": (
        "数据结构(DS-n)",
        DS_ID_RE,
        ("id", "name", "meaning", "composition"),
    ),
    "data_flows": (
        "数据流(Fn)",
        FLOW_ID_RE,
        ("id", "name", "description", "source", "target", "composition", "volume", "peak_volume"),
    ),
    "processes": (
        "处理逻辑(Pn.m)",
        PROC_ID_RE,
        ("id", "name", "description", "inputs", "logic", "outputs", "frequency"),
    ),
    "data_stores": (
        "数据存储(Sn)",
        STORE_ID_RE,
        ("id", "name", "description", "composition", "related_processes"),
    ),
}

# Columns allowed to be blank/dash without raising empty-value errors.
# Note: data_items.length is validated conditionally by Oracle data type.
OPTIONAL_BLANK_COLS: dict[str, set[str]] = {
    "data_items": {"relation"},
    "data_structures": set(),
    "data_flows": set(),
    "processes": set(),
    "data_stores": set(),
}

# Accepted column-name aliases matching official XLSX headers
COL_ALIASES: dict[str, dict[str, tuple[str, ...]]] = {
    "data_items": {
        "relation": ("relation", "constraints", "constraint", "约束规则"),
    },
}

# Placeholder tokens treated as empty in required columns
_PLACEHOLDER_LOWER: frozenset[str] = frozenset({
    "n/a", "na", "none", "null", "nil", "tbd", "todo", "无", "暂无", "待定", "略", "空",
})
_DASH_ONLY_RE = re.compile(r"^[-–—−‐‑―\s]+$")

# Oracle types that REQUIRE explicit length/precision when not embedded as TYPE(n)
_LENGTH_REQUIRED_TYPES: frozenset[str] = frozenset({
    "CHAR", "VARCHAR", "VARCHAR2", "NCHAR", "NVARCHAR2",
    "NUMBER", "NUMERIC", "DECIMAL", "RAW",
})

# Oracle character types subject to UTF-8 byte-length overflow check
_CHAR_BYTE_TYPES: frozenset[str] = frozenset({"CHAR", "VARCHAR", "VARCHAR2"})

_INLINE_TYPE_RE = re.compile(
    r"^\s*([A-Za-z][A-Za-z0-9_ ]*?)\s*\(\s*(\d+)(?:\s*,\s*\d+)?(?:\s+(BYTE|CHAR))?\s*\)\s*$",
    re.IGNORECASE,
)
_LEN_SPEC_RE = re.compile(r"^\s*(\d+)(?:\s+(BYTE|CHAR))?\s*$", re.IGNORECASE)

_QUOTED_LITERAL_RE = re.compile(r"""['"“‘]([^'"”’\r\n]{1,32})['"”’]""")
_ENUM_MARKER_RE = re.compile(
    r"(?:取值(?:范围)?|枚举(?:值)?|选项|可选(?:值)?|状态|类型|如|例如|包括|包含|仅限|限定为|限定|分为)"
    r"\s*[:：=是为]?\s*([^\n。；;!！?？]{1,80})"
)
_ENUM_SPLIT_RE = re.compile(r"[、/|｜,，]|或")
_PROSE_STOP_RE = re.compile(
    r"(?:大于|小于|等于|不早于|不晚于|不超过|不低于|高于|低于|晚于|早于|"
    r"范围|区间|格式|正则|位数字|字母|前缀|后缀|编码|组成|规则|默认|"
    r"非空|唯一|有效|其他|其它|根据|计算|汇总|统计|记录|必须|不得|不能|允许|可选|空值|NULL|"
    r"YYYY|HH24|MM-DD|MI|SS|^[A-Za-z0-9_]+$)",
    re.IGNORECASE,
)
_PURE_FORMAT_TOKEN_RE = re.compile(r"^[A-Za-z0-9_:.\-\[\]^$+*?\\{}()/]+$")

# Anti-laziness thresholds and generic range vocabulary
_MIN_ITEMS_FOR_QUALITY_GATE = 15
_RELATION_SPARSE_THRESHOLD = 0.80
_GENERIC_RANGE_RATIO_THRESHOLD = 0.50
_GENERIC_RANGE_TOKENS: frozenset[str] = frozenset({
    "非空", "非空唯一", "唯一", "有效日期", "有效日期时间", "有效时间",
    "大于0", "大于等于0", ">0", ">=0", "大于零", "大于等于零",
    "正整数", "非负整数", "非负数", "正数",
    "字符串", "文本", "数字", "整数", "日期", "日期时间", "布尔", "布尔值",
    "无限制", "任意", "任意字符", "不限",
})


@dataclass
class DdSummary:
    counts: dict[str, int] = field(default_factory=dict)
    issues: list[Issue] = field(default_factory=list)


def _norm(text: str) -> str:
    return re.sub(r"\s+", "", text or "")


def _is_placeholder_str(val: str) -> bool:
    s = val.strip()
    if not s:
        return True
    if _DASH_ONLY_RE.match(s):
        return True
    return s.lower() in _PLACEHOLDER_LOWER


def _is_empty_val(val: Any) -> bool:
    if val is None:
        return True
    if isinstance(val, str):
        return _is_placeholder_str(val)
    if isinstance(val, list):
        return len(val) == 0 or all(_is_empty_val(x) for x in val)
    return False


def _parse_oracle_type_length(raw_type: Any, raw_length: Any) -> tuple[str, int | None, str]:
    """Return (base_type_upper, char_or_byte_limit, semantics) where semantics in {'BYTE', 'CHAR'}."""
    t_str = str(raw_type or "").strip()
    m = _INLINE_TYPE_RE.match(t_str)
    if m:
        base_type = re.sub(r"\s+", " ", m.group(1).strip().upper())
        limit = int(m.group(2))
        sem = (m.group(3) or "BYTE").upper()
        return base_type, limit, sem

    base_type = re.sub(r"\s+", " ", t_str.upper())
    if isinstance(raw_length, int) and not isinstance(raw_length, bool):
        return base_type, raw_length, "BYTE"
    if isinstance(raw_length, str):
        lm = _LEN_SPEC_RE.match(raw_length)
        if lm:
            return base_type, int(lm.group(1)), (lm.group(2) or "BYTE").upper()
    return base_type, None, "BYTE"


def _has_inline_length(raw_type: Any) -> bool:
    return "(" in str(raw_type or "")


def _extract_enum_literals(row: dict[str, Any]) -> list[str]:
    """Extract plausible discrete enum/example literals from range/constraints/description."""
    texts: list[str] = []
    for key in ("range", "constraints", "constraint", "约束规则"):
        val = row.get(key)
        if isinstance(val, str) and val.strip():
            texts.append(val.strip())
        elif isinstance(val, list):
            texts.extend(str(x).strip() for x in val if isinstance(x, str) and x.strip())

    desc = row.get("description")
    if isinstance(desc, str) and desc.strip():
        # From prose description, only extract explicitly quoted literals to avoid false positives.
        for qm in _QUOTED_LITERAL_RE.finditer(desc):
            cand = qm.group(1).strip()
            if cand and not _PROSE_STOP_RE.search(cand) and re.search(r"[\u4e00-\u9fff]", cand):
                texts.append(f"'{cand}'")

    candidates: list[str] = []
    seen: set[str] = set()

    def _add(tok: str) -> None:
        t = tok.strip().strip("'\"“”‘’()（）")
        if not t or t in seen or len(t) > 16:
            return
        if _is_placeholder_str(t):
            return
        if re.search(r"[\s。；;!！?？=<>]", t):
            return
        # Skip pure ASCII format/regex descriptors (e.g. HH24:MI, YYYY-MM-DD, SUP00001)
        if _PURE_FORMAT_TOKEN_RE.match(t) and not re.search(r"[\u4e00-\u9fff]", t):
            return
        # Only inspect non-ASCII (CJK) literals or explicitly quoted items; handled by callers
        if _PROSE_STOP_RE.search(t):
            return
        seen.add(t)
        candidates.append(t)

    for text in texts:
        # 1. Explicitly quoted literals (highest confidence)
        quoted_hits = [m.group(1).strip() for m in _QUOTED_LITERAL_RE.finditer(text)]
        for q in quoted_hits:
            if q and not _PROSE_STOP_RE.search(q) and not _PURE_FORMAT_TOKEN_RE.match(q):
                _add(q)

        # 2. Marker-introduced lists (e.g., "取值：待处理、维修中、已完成")
        for mm in _ENUM_MARKER_RE.finditer(text):
            seg = mm.group(1).strip()
            parts = [p.strip() for p in _ENUM_SPLIT_RE.split(seg) if p.strip()]
            if len(parts) >= 2:
                for p in parts:
                    if re.search(r"[\u4e00-\u9fff]", p) and len(p) <= 10:
                        _add(p)

        # 3. Direct short enum expression covering the entire field
        #    (e.g., "男或女", "团课、私教课", "会员签到、访客体验", "正常、故障、维修中、报废")
        stripped = text.strip().rstrip("。；;.")
        if not any(ch in stripped for ch in "。；;"):
            parts = [p.strip() for p in _ENUM_SPLIT_RE.split(stripped) if p.strip()]
            if len(parts) >= 2 and all(len(p) <= 12 for p in parts):
                for p in parts:
                    # Must contain CJK and must not look like a generic rule/comparison phrase
                    if re.search(r"[\u4e00-\u9fff]", p) and not _PROSE_STOP_RE.search(p):
                        _add(p)

    return candidates


def _check_oracle_byte_overflow(data_items: dict[str, dict[str, Any]], issues: list[Issue]) -> None:
    """DD-BYTE-OVERFLOW: detect CHAR/VARCHAR2 UTF-8 byte-length overflow under Oracle 19c default BYTE semantics."""
    for did, row in data_items.items():
        base_type, limit, sem = _parse_oracle_type_length(row.get("type"), row.get("length"))
        if base_type not in _CHAR_BYTE_TYPES or limit is None or limit <= 0:
            continue
        literals = _extract_enum_literals(row)
        if not literals:
            continue
        overflows: list[str] = []
        for lit in literals:
            if sem == "CHAR":
                size = len(lit)
                unit = "字符"
            else:
                size = len(lit.encode("utf-8"))
                unit = "B"
            if size > limit:
                overflows.append(f"'{lit}'({size}{unit})")
        if overflows:
            dname = str(row.get("name", "")).strip()
            label = f"{did} ({dname})" if dname else did
            sem_note = "CHAR 语义" if sem == "CHAR" else "Oracle 默认 BYTE 语义，UTF-8 中文 3B/字"
            issues.append(
                Issue(
                    "error",
                    "DD-BYTE-OVERFLOW",
                    f"data_items {label} type {base_type}({limit}{' CHAR' if sem == 'CHAR' else ''}) cannot hold literal(s) {', '.join(overflows)} ({sem_note})",
                    did,
                )
            )


def _check_data_item_quality_gates(data_items: dict[str, dict[str, Any]], issues: list[Issue]) -> None:
    """Anti-laziness gates for data_items relation completeness and generic range wording."""
    total = len(data_items)
    if total < _MIN_ITEMS_FOR_QUALITY_GATE:
        return

    # 1. Relation completeness gate
    blank_rel_ids: list[str] = []
    for did, row in data_items.items():
        rel_val = None
        for alias in ("relation", "constraints", "constraint", "约束规则"):
            if alias in row and not _is_empty_val(row[alias]):
                rel_val = row[alias]
                break
        if rel_val is None:
            blank_rel_ids.append(did)

    blank_ratio = len(blank_rel_ids) / total
    if len(blank_rel_ids) == total:
        issues.append(
            Issue(
                "error",
                "DD-RELATION-ALL-EMPTY",
                f"All {total}/{total} data_items have empty/placeholder 'relation' ('—' or blank); document real derivation/FK/business relationships",
                "data_items",
            )
        )
    elif blank_ratio > _RELATION_SPARSE_THRESHOLD:
        issues.append(
            Issue(
                "warning",
                "DD-RELATION-SPARSE",
                f"{len(blank_rel_ids)}/{total} ({blank_ratio:.0%}) data_items have empty/placeholder 'relation' (threshold: <={_RELATION_SPARSE_THRESHOLD:.0%})",
                "data_items",
            )
        )

    # 2. Generic/templated range gate
    generic_items: list[tuple[str, str]] = []
    for did, row in data_items.items():
        raw_rng = row.get("range")
        if not isinstance(raw_rng, str):
            continue
        norm_rng = re.sub(r"[\s,，。；;]+", "", raw_rng)
        if norm_rng in _GENERIC_RANGE_TOKENS:
            generic_items.append((did, raw_rng.strip()))

    generic_ratio = len(generic_items) / total
    if generic_ratio >= _GENERIC_RANGE_RATIO_THRESHOLD:
        sample = ", ".join(f"{did}:{val}" for did, val in generic_items[:6])
        issues.append(
            Issue(
                "warning",
                "DD-RANGE-GENERIC",
                f"{len(generic_items)}/{total} ({generic_ratio:.0%}) data_items use generic/templated 'range' values (e.g. {sample}); add encoding rules, formats, defaults, or concrete bounds",
                "data_items",
            )
        )


def _detect_ds_cycles(ds_map: dict[str, list[str]], ds_by_name: dict[str, str], issues: list[Issue]) -> None:
    color: dict[str, int] = {}  # 0=unvisited, 1=visiting, 2=done

    def dfs(node: str, stack: list[str]) -> None:
        color[node] = 1
        for raw_ref in ds_map.get(node, []):
            ref = str(raw_ref).strip()
            target = ref if ref in ds_map else ds_by_name.get(ref)
            if target is None:
                continue
            state = color.get(target, 0)
            if state == 1:
                cycle = " -> ".join(stack[stack.index(target) :] + [target])
                issues.append(Issue("error", "DD-DS-CYCLE", f"Cyclic data structure composition detected: {cycle}", node))
            elif state == 0:
                dfs(target, stack + [target])
        color[node] = 2

    for ds_id in ds_map:
        if color.get(ds_id, 0) == 0:
            dfs(ds_id, [ds_id])


def _split_endpoints(raw: Any) -> set[str]:
    """Split a source/target string (or list) into clean node IDs."""
    if isinstance(raw, list):
        tokens: set[str] = set()
        for item in raw:
            tokens.update(_split_endpoints(item))
        return tokens
    text = str(raw or "").strip()
    if not text:
        return set()
    return {tok.strip() for tok in re.split(r"[/,，、;；\s]+", text) if tok.strip()}


def _check_flow_gaps(flow_ids: set[str], issues: list[Issue]) -> None:
    """DD-FLOW-GAP: warn when data flow numbering F1..Fn has missing gaps."""
    nums = sorted(int(fid[1:]) for fid in flow_ids if FLOW_ID_RE.match(fid))
    if not nums:
        return
    present = set(nums)
    missing = [f"F{n}" for n in range(1, max(nums) + 1) if n not in present]
    if missing:
        sample = ", ".join(missing[:12])
        suffix = f" (+{len(missing) - 12} more)" if len(missing) > 12 else ""
        issues.append(
            Issue(
                "warning",
                "DD-FLOW-GAP",
                f"Data flow numbering has gaps between F1 and F{max(nums)}: missing {sample}{suffix}",
                sample,
            )
        )


def _check_orphan_data_items(
    data_items: dict[str, dict[str, Any]],
    data_structures: dict[str, dict[str, Any]],
    data_flows: dict[str, dict[str, Any]],
    di_by_name: dict[str, str],
    issues: list[Issue],
) -> None:
    """DD-ORPHAN-DI: warn when a data item is unreferenced by any DS or data flow."""
    referenced_ids: set[str] = set()
    for t_dict in (data_structures, data_flows):
        for row in t_dict.values():
            comp = row.get("composition")
            if not isinstance(comp, list):
                continue
            for item in comp:
                tok = str(item).strip()
                if tok in data_items:
                    referenced_ids.add(tok)
                elif tok in di_by_name:
                    referenced_ids.add(di_by_name[tok])

    for did in sorted(data_items, key=lambda x: int(x[3:]) if x.startswith("DI-") and x[3:].isdigit() else 0):
        if did not in referenced_ids:
            dname = str(data_items[did].get("name", "")).strip()
            label = f"{did} ({dname})" if dname else did
            issues.append(
                Issue(
                    "warning",
                    "DD-ORPHAN-DI",
                    f"Data item {label} is not referenced by any data_structures or data_flows composition",
                    did,
                )
            )


def _check_process_flow_bidirectional(
    data_flows: dict[str, dict[str, Any]],
    processes: dict[str, dict[str, Any]],
    issues: list[Issue],
) -> None:
    """DD-PROC-FLOW-MISMATCH: verify bidirectional consistency between data_flows and processes."""
    reported: set[tuple[str, str, str]] = set()

    def _emit(fid: str, pid: str, direction: str, msg: str) -> None:
        key = (fid, pid, direction)
        if key not in reported:
            reported.add(key)
            issues.append(Issue("error", "DD-PROC-FLOW-MISMATCH", msg, f"{pid}/{fid}"))

    proc_inputs: dict[str, set[str]] = {}
    proc_outputs: dict[str, set[str]] = {}
    for pid, prow in processes.items():
        proc_inputs[pid] = {str(x).strip() for x in prow.get("inputs", [])} if isinstance(prow.get("inputs"), list) else set()
        proc_outputs[pid] = {str(x).strip() for x in prow.get("outputs", [])} if isinstance(prow.get("outputs"), list) else set()

    # Flow source/target -> Process outputs/inputs
    for fid, frow in sorted(data_flows.items()):
        srcs = _split_endpoints(frow.get("source"))
        dsts = _split_endpoints(frow.get("target"))
        for src in sorted(srcs):
            if src in processes and fid not in proc_outputs[src]:
                _emit(
                    fid,
                    src,
                    "out",
                    f"Flow '{fid}' declares source='{frow.get('source')}', but process '{src}' outputs {sorted(proc_outputs[src])} does not include '{fid}'",
                )
        for dst in sorted(dsts):
            if dst in processes and fid not in proc_inputs[dst]:
                _emit(
                    fid,
                    dst,
                    "in",
                    f"Flow '{fid}' declares target='{frow.get('target')}', but process '{dst}' inputs {sorted(proc_inputs[dst])} does not include '{fid}'",
                )

    # Process inputs/outputs -> Flow target/source
    for pid in sorted(processes):
        for fid in sorted(proc_outputs[pid]):
            if fid not in data_flows:
                continue
            srcs = _split_endpoints(data_flows[fid].get("source"))
            if pid not in srcs:
                _emit(
                    fid,
                    pid,
                    "out",
                    f"Process '{pid}' outputs includes '{fid}', but flow '{fid}' declares source='{data_flows[fid].get('source')}'",
                )
        for fid in sorted(proc_inputs[pid]):
            if fid not in data_flows:
                continue
            dsts = _split_endpoints(data_flows[fid].get("target"))
            if pid not in dsts:
                _emit(
                    fid,
                    pid,
                    "in",
                    f"Process '{pid}' inputs includes '{fid}', but flow '{fid}' declares target='{data_flows[fid].get('target')}'",
                )


def check_dd(dd_path: Path, dfd: DfdSummary | None = None) -> DdSummary:
    summary = DdSummary()
    res = load_json_strict(dd_path)
    if res.status == "MISSING":
        summary.issues.append(Issue("error", "DD-FILE-NOT-FOUND", res.format_error()))
        return summary
    if res.status in ("EMPTY", "INVALID"):
        summary.issues.append(Issue("error", "DD-JSON-INVALID", res.format_error()))
        return summary
    raw = res.data

    if not isinstance(raw, dict):
        summary.issues.append(Issue("error", "DD-SPEC-INVALID", "DD JSON root must be an object"))
        return summary

    # 1. Validate 5 official tables, required columns, IDs & uniqueness
    tables: dict[str, dict[str, dict[str, Any]]] = {}
    for key, (label, id_re, req_cols) in TABLE_SPECS.items():
        if key not in raw:
            summary.issues.append(Issue("error", "DD-TABLE-MISSING", f"Missing official DD table '{key}' ({label})"))
            tables[key] = {}
            summary.counts[key] = 0
            continue
        rows = raw[key]
        if not isinstance(rows, list):
            summary.issues.append(Issue("error", "DD-TABLE-INVALID", f"DD table '{key}' must be a list"))
            tables[key] = {}
            summary.counts[key] = 0
            continue

        if len(rows) == 0:
            sev = "warning" if key == "data_structures" else "error"
            summary.issues.append(Issue(sev, "DD-TABLE-EMPTY", f"DD table '{key}' ({label}) is empty"))

        tbl: dict[str, dict[str, Any]] = {}
        opt_blank = OPTIONAL_BLANK_COLS[key]
        for idx, row in enumerate(rows, start=1):
            if not isinstance(row, dict):
                summary.issues.append(Issue("error", "DD-ROW-INVALID", f"{key}[{idx}] must be an object"))
                continue
            rid = str(row.get("id", "")).strip()
            if not rid:
                summary.issues.append(Issue("error", "DD-ID-MISSING", f"{key}[{idx}] missing required 'id'"))
                continue
            if not id_re.match(rid):
                summary.issues.append(
                    Issue("error", "DD-ID-INVALID", f"{key} ID '{rid}' does not match pattern {id_re.pattern}", rid)
                )
            if rid in tbl:
                summary.issues.append(Issue("error", "DD-ID-DUP", f"Duplicate ID '{rid}' in DD table '{key}'", rid))
                continue
            tbl[rid] = row

            aliases_for_table = COL_ALIASES.get(key, {})
            for col in req_cols:
                candidates = aliases_for_table.get(col, (col,))
                matched_col = next((c for c in candidates if c in row), None)
                if matched_col is None:
                    summary.issues.append(
                        Issue("error", "DD-COL-MISSING", f"{key} entry '{rid}' missing required column '{col}'", rid)
                    )
                elif key == "data_items" and col == "length":
                    base_type, _, _ = _parse_oracle_type_length(row.get("type"), row.get(matched_col))
                    if base_type in _LENGTH_REQUIRED_TYPES and not _has_inline_length(row.get("type")) and _is_empty_val(row[matched_col]):
                        summary.issues.append(
                            Issue(
                                "error",
                                "DD-COL-EMPTY",
                                f"{key} entry '{rid}' type '{row.get('type')}' requires non-empty '{matched_col}'",
                                rid,
                            )
                        )
                elif col not in opt_blank and _is_empty_val(row[matched_col]):
                    summary.issues.append(
                        Issue("error", "DD-COL-EMPTY", f"{key} entry '{rid}' has empty/placeholder value for required column '{matched_col}'", rid)
                    )
                elif col in ("description", "logic", "meaning") and isinstance(row[matched_col], str):
                    txt_val = row[matched_col].rstrip()
                    if "…" in txt_val or txt_val.endswith("..."):
                        summary.issues.append(
                            Issue(
                                "error",
                                "DD-TRUNCATED",
                                f"{key} entry '{rid}' field '{matched_col}' appears truncated (contains '…' or trailing '...')",
                                rid,
                            )
                        )
        tables[key] = tbl
        summary.counts[key] = len(tbl)

    # 2. Validate composition references (DS / F / S -> DI or DS)
    di_ids = set(tables["data_items"].keys())
    ds_ids = set(tables["data_structures"].keys())
    di_by_name = {str(r.get("name", "")).strip(): did for did, r in tables["data_items"].items() if r.get("name")}
    ds_by_name = {str(r.get("name", "")).strip(): sid for sid, r in tables["data_structures"].items() if r.get("name")}
    defined_tokens = di_ids | ds_ids | set(di_by_name.keys()) | set(ds_by_name.keys())

    for tname in ("data_structures", "data_flows", "data_stores"):
        for rid, row in tables[tname].items():
            comp = row.get("composition")
            if comp is None:
                continue
            if not isinstance(comp, list):
                summary.issues.append(
                    Issue("error", "DD-COMP-INVALID", f"{tname} '{rid}' field 'composition' must be a list of DI/DS IDs or names", rid)
                )
                continue
            for item in comp:
                tok = str(item).strip()
                if not tok:
                    continue
                if tok not in defined_tokens:
                    summary.issues.append(
                        Issue(
                            "error",
                            "DD-REF-UNKNOWN-ITEM",
                            f"{tname} '{rid}' composition references undefined DI/DS item '{tok}'",
                            rid,
                        )
                    )

    ds_comp_map = {
        ds_id: list(row.get("composition", [])) if isinstance(row.get("composition"), list) else []
        for ds_id, row in tables["data_structures"].items()
    }
    _detect_ds_cycles(ds_comp_map, ds_by_name, summary.issues)

    # 3. Validate internal DD references: processes -> flows, stores -> processes
    dd_flow_ids = set(tables["data_flows"].keys())
    dd_proc_ids = set(tables["processes"].keys())
    for pid, row in tables["processes"].items():
        for field_name in ("inputs", "outputs"):
            vals = row.get(field_name)
            if not isinstance(vals, list):
                if field_name in row:
                    summary.issues.append(
                        Issue("error", "DD-FIELD-TYPE", f"processes '{pid}' field '{field_name}' must be a list of flow IDs", pid)
                    )
                continue
            for fid in vals:
                f_str = str(fid).strip()
                if f_str not in dd_flow_ids:
                    summary.issues.append(
                        Issue(
                            "error",
                            "DD-REF-UNKNOWN-FLOW",
                            f"processes '{pid}' {field_name} references undefined flow '{f_str}'",
                            pid,
                        )
                    )

    for sid, row in tables["data_stores"].items():
        vals = row.get("related_processes")
        if not isinstance(vals, list):
            if "related_processes" in row:
                summary.issues.append(
                    Issue("error", "DD-FIELD-TYPE", f"data_stores '{sid}' field 'related_processes' must be a list of process IDs", sid)
                )
            continue
        for pid in vals:
            p_str = str(pid).strip()
            if p_str not in dd_proc_ids:
                summary.issues.append(
                    Issue(
                        "error",
                        "DD-REF-UNKNOWN-PROC",
                        f"data_stores '{sid}' related_processes references undefined/non-DD process '{p_str}'",
                        sid,
                    )
                )

    # 3b. DD internal quality, Oracle UTF-8 byte-overflow & bidirectional consistency checks
    _check_oracle_byte_overflow(tables["data_items"], summary.issues)
    _check_data_item_quality_gates(tables["data_items"], summary.issues)
    _check_flow_gaps(dd_flow_ids, summary.issues)
    _check_orphan_data_items(
        tables["data_items"],
        tables["data_structures"],
        tables["data_flows"],
        di_by_name,
        summary.issues,
    )
    _check_process_flow_bidirectional(
        tables["data_flows"],
        tables["processes"],
        summary.issues,
    )

    # 4. Cross-check DFD <-> DD consistency (when DFD is provided)
    if dfd is not None and dfd.pages:
        # 4a. Flows
        dfd_fids = set(dfd.flows.keys())
        for fid in sorted(dfd_fids - dd_flow_ids):
            summary.issues.append(
                Issue("error", "X-DFD-DD-FLOW-MISSING", f"DFD flow '{fid}' ({dfd.flows[fid]['name']}) is missing from DD data_flows", fid)
            )
        for fid in sorted(dd_flow_ids - dfd_fids):
            summary.issues.append(
                Issue("error", "X-DFD-DD-FLOW-ORPHAN", f"DD data_flows entry '{fid}' does not exist in DFD", fid)
            )
        for fid in sorted(dfd_fids & dd_flow_ids):
            dfd_name = dfd.flows[fid]["name"]
            dd_name = str(tables["data_flows"][fid].get("name", ""))
            if dfd_name and dd_name and _norm(dfd_name) != _norm(dd_name):
                summary.issues.append(
                    Issue("error", "X-DFD-DD-FLOW-NAME", f"Flow '{fid}' name mismatch: DFD='{dfd_name}' vs DD='{dd_name}'", fid)
                )

        # 4b. Stores
        dfd_sids = set(dfd.stores.keys())
        dd_sids = set(tables["data_stores"].keys())
        for sid in sorted(dfd_sids - dd_sids):
            summary.issues.append(
                Issue("error", "X-DFD-DD-STORE-MISSING", f"DFD store '{sid}' ({dfd.stores[sid]['name']}) is missing from DD data_stores", sid)
            )
        for sid in sorted(dd_sids - dfd_sids):
            summary.issues.append(
                Issue("error", "X-DFD-DD-STORE-ORPHAN", f"DD data_stores entry '{sid}' does not exist in DFD", sid)
            )
        for sid in sorted(dfd_sids & dd_sids):
            dfd_name = dfd.stores[sid]["name"]
            dd_name = str(tables["data_stores"][sid].get("name", ""))
            if dfd_name and dd_name and _norm(dfd_name) != _norm(dd_name):
                summary.issues.append(
                    Issue("error", "X-DFD-DD-STORE-NAME", f"Store '{sid}' name mismatch: DFD='{dfd_name}' vs DD='{dd_name}'", sid)
                )
            dfd_rel_leaf = set(dfd.stores[sid]["related_leaf_processes"])
            dd_rel = {str(p).strip() for p in tables["data_stores"][sid].get("related_processes", [])}
            if dfd_rel_leaf and dfd_rel_leaf != dd_rel:
                missing_p = sorted(dfd_rel_leaf - dd_rel)
                extra_p = sorted(dd_rel - dfd_rel_leaf)
                parts = []
                if missing_p:
                    parts.append(f"missing {missing_p}")
                if extra_p:
                    parts.append(f"extra {extra_p}")
                summary.issues.append(
                    Issue(
                        "warning",
                        "X-DFD-DD-STORE-PROCS",
                        f"Store '{sid}' related_processes differs from DFD leaf connections ({'; '.join(parts)})",
                        sid,
                    )
                )

        # 4c. Processes — LEAF PROCESSES ONLY!
        dfd_leaf_pids = set(dfd.leaf_processes.keys())
        dfd_parent_pids = set(dfd.parent_processes)
        for pid in sorted(dfd_leaf_pids - dd_proc_ids):
            pname = dfd.leaf_processes[pid]["name"]
            summary.issues.append(
                Issue("error", "X-DFD-DD-PROC-MISSING", f"DFD leaf process '{pid}' ({pname}) is missing from DD processes", pid)
            )
        for pid in sorted(dd_proc_ids & dfd_parent_pids):
            summary.issues.append(
                Issue(
                    "error",
                    "X-DFD-DD-PROC-NONLEAF",
                    f"DD processes entry '{pid}' is a non-leaf parent process (official rule: document leaf processes only)",
                    pid,
                )
            )
        for pid in sorted(dd_proc_ids - dfd_leaf_pids - dfd_parent_pids):
            summary.issues.append(
                Issue("error", "X-DFD-DD-PROC-ORPHAN", f"DD processes entry '{pid}' does not exist in DFD", pid)
            )
        for pid in sorted(dfd_leaf_pids & dd_proc_ids):
            dfd_name = dfd.leaf_processes[pid]["name"]
            dd_name = str(tables["processes"][pid].get("name", ""))
            if dfd_name and dd_name and _norm(dfd_name) != _norm(dd_name):
                summary.issues.append(
                    Issue("error", "X-DFD-DD-PROC-NAME", f"Process '{pid}' name mismatch: DFD='{dfd_name}' vs DD='{dd_name}'", pid)
                )
            dfd_in = set(dfd.leaf_processes[pid]["inputs"])
            dfd_out = set(dfd.leaf_processes[pid]["outputs"])
            dd_in = {str(x).strip() for x in tables["processes"][pid].get("inputs", []) if isinstance(tables["processes"][pid].get("inputs"), list)}
            dd_out = {str(x).strip() for x in tables["processes"][pid].get("outputs", []) if isinstance(tables["processes"][pid].get("outputs"), list)}
            if dfd_in != dd_in:
                summary.issues.append(
                    Issue(
                        "error",
                        "X-DFD-DD-PROC-IO",
                        f"Leaf process '{pid}' inputs mismatch: DFD={sorted(dfd_in)} vs DD={sorted(dd_in)}",
                        pid,
                    )
                )
            if dfd_out != dd_out:
                summary.issues.append(
                    Issue(
                        "error",
                        "X-DFD-DD-PROC-IO",
                        f"Leaf process '{pid}' outputs mismatch: DFD={sorted(dfd_out)} vs DD={sorted(dd_out)}",
                        pid,
                    )
                )

    return summary
