"""Check 3 — E-R -> Relation Schema mapping & exact Armstrong 2NF/3NF verifier.

Directly understands `scripts/edraw/` E-R JSON specs (single-page or multi-page)
and checks relation schemas with exact attribute closure (X+), minimal candidate
key discovery, PK/FK integrity, 2NF partial dependency detection, and 3NF
transitive dependency detection.
"""

from __future__ import annotations

import json
import re
from collections import deque
from dataclasses import dataclass, field
from itertools import combinations
from pathlib import Path
from typing import Any

from dfd_checker import Issue
from json_schema import load_json_strict


@dataclass
class RelationReport:
    name: str
    attributes: list[str]
    primary_key: list[str]
    candidate_keys: list[list[str]]
    normal_form: str  # "1NF" | "2NF" | "3NF" | "BCNF" | "UNKNOWN"
    partial_deps: list[str] = field(default_factory=list)
    transitive_deps: list[str] = field(default_factory=list)
    bcnf_notes: list[str] = field(default_factory=list)
    candidate_keys_exhaustive: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "primary_key": self.primary_key,
            "candidate_keys": self.candidate_keys,
            "candidate_keys_exhaustive": self.candidate_keys_exhaustive,
            "normal_form": self.normal_form,
            "partial_deps": self.partial_deps,
            "transitive_deps": self.transitive_deps,
            "bcnf_notes": self.bcnf_notes,
        }


@dataclass
class SchemaSummary:
    relation_reports: list[RelationReport] = field(default_factory=list)
    issues: list[Issue] = field(default_factory=list)


def attribute_closure(
    seed: frozenset[str],
    fds: list[tuple[frozenset[str], frozenset[str]]],
) -> frozenset[str]:
    """Compute exact Armstrong attribute closure X+ under functional dependencies."""
    result = set(seed)
    changed = True
    while changed:
        changed = False
        for lhs, rhs in fds:
            if lhs.issubset(result) and not rhs.issubset(result):
                result.update(rhs)
                changed = True
    return frozenset(result)


def find_candidate_keys(
    universe: frozenset[str],
    atomic_fds: list[tuple[frozenset[str], str]],
    *,
    max_lr: int = 14,
    max_steps: int = 10000,
) -> tuple[list[frozenset[str]], bool]:
    """Find all minimal candidate keys using L/R/N/LR attribute classification.

    Returns (candidate_keys, exhaustive). When len(lr) > max_lr or the BFS
    exceeds max_steps, returns (partial_minimal_keys, False) so callers MUST
    treat prime/non-prime membership as inconclusive.
    """
    fds_pairs = [(lhs, frozenset([rhs])) for lhs, rhs in atomic_fds]
    lhs_attrs: set[str] = set()
    rhs_attrs: set[str] = set()
    for lhs, rhs in atomic_fds:
        lhs_attrs.update(lhs)
        rhs_attrs.add(rhs)

    # Mandatory core = attributes never appearing on RHS (L U N)
    core = frozenset(universe - rhs_attrs)
    if attribute_closure(core, fds_pairs) == universe:
        return ([core], True)

    lr = sorted(universe & lhs_attrs & rhs_attrs)
    if len(lr) > max_lr:
        return ([], False)

    found: list[frozenset[str]] = []
    # BFS over increasing subset sizes of LR with an explicit step budget
    q: deque[tuple[int, frozenset[str]]] = deque([(0, core)])
    steps = 0
    while q:
        steps += 1
        if steps > max_steps:
            partial = [k for k in found if not any(other < k for other in found)]
            partial.sort(key=lambda s: (len(s), sorted(s)))
            return (partial, False)
        start_idx, cur = q.popleft()
        if any(k.issubset(cur) for k in found):
            continue
        if attribute_closure(cur, fds_pairs) == universe:
            found.append(cur)
            continue
        for i in range(start_idx, len(lr)):
            nxt = cur | {lr[i]}
            if not any(k.issubset(nxt) for k in found):
                q.append((i + 1, nxt))

    # Keep only guaranteed minimal keys sorted deterministically
    minimal = [
        k for k in found if not any(other < k for other in found)
    ]
    minimal.sort(key=lambda s: (len(s), sorted(s)))
    return (minimal, True)


def _is_many_to_many_or_nary(rel: dict[str, Any]) -> tuple[bool, str]:
    ends = rel.get("ends", [])
    if not isinstance(ends, list):
        return (False, "")
    if len(ends) >= 3:
        return (True, f"{len(ends)}-ary")
    if len(ends) == 2:
        cards = [str(e.get("card", "")).strip().lower() for e in ends if isinstance(e, dict)]
        non_one = [c for c in cards if c not in ("1", "")]
        if len(non_one) == 2:
            return (True, "m:n")
        if cards == ["1", "1"]:
            return (False, "1:1")
        return (False, "1:n")
    return (False, "")


def _select_global_er(raw: Any, issues: list[Issue], er_path: Path) -> dict[str, Any] | None:
    if isinstance(raw, dict) and isinstance(raw.get("pages"), list):
        pages = [p for p in raw["pages"] if isinstance(p, dict)]
        if not pages:
            issues.append(Issue("error", "ER-EMPTY", f"ER file {er_path} contains empty 'pages' list"))
            return None
        for p in pages:
            label = f"{p.get('page_name', '')} {p.get('title', '')}".lower()
            if "全局" in label or "global" in label:
                return p
        return pages[-1]
    if isinstance(raw, dict):
        return raw
    issues.append(Issue("error", "ER-SPEC-INVALID", f"ER spec {er_path} must be a JSON object"))
    return None


def _fmt_set(s: frozenset[str] | set[str]) -> str:
    return "{" + ", ".join(sorted(s)) + "}"


def _check_er_connectivity(er_spec: dict[str, Any], issues: list[Issue]) -> None:
    """Warn on isolated entities (0 relationships) and multiple disconnected components."""
    er_entities: dict[str, str] = {}
    for ent in er_spec.get("entities", []) or []:
        if isinstance(ent, dict) and ent.get("id"):
            eid = str(ent["id"]).strip()
            er_entities[eid] = str(ent.get("name", eid)).strip() or eid
    if not er_entities:
        return

    adj: dict[str, set[str]] = {eid: set() for eid in er_entities}
    degree: dict[str, int] = {eid: 0 for eid in er_entities}
    for rel in er_spec.get("relationships", []) or []:
        if not isinstance(rel, dict):
            continue
        ends = rel.get("ends", []) or []
        rel_ents: list[str] = []
        for end in ends:
            if isinstance(end, dict) and end.get("entity"):
                eid = str(end["entity"]).strip()
                if eid in er_entities:
                    rel_ents.append(eid)
        for eid in rel_ents:
            degree[eid] += 1
        for i, a in enumerate(rel_ents):
            for b in rel_ents[i + 1 :]:
                if a != b:
                    adj[a].add(b)
                    adj[b].add(a)

    for eid in sorted(er_entities):
        if degree[eid] == 0:
            issues.append(
                Issue(
                    "warning",
                    "ER-ISOLATED-ENTITY",
                    f"Global E-R entity '{eid}' ({er_entities[eid]}) participates in 0 relationships (isolated entity)",
                    eid,
                )
            )

    # Connected components via BFS
    visited: set[str] = set()
    components: list[list[str]] = []
    for eid in sorted(er_entities):
        if eid in visited:
            continue
        comp: list[str] = []
        q: deque[str] = deque([eid])
        visited.add(eid)
        while q:
            u = q.popleft()
            comp.append(u)
            for v in sorted(adj[u]):
                if v not in visited:
                    visited.add(v)
                    q.append(v)
        components.append(comp)

    if len(components) > 1:
        comp_desc = "; ".join(
            "{" + ", ".join(f"{e}({er_entities[e]})" for e in c) + "}"
            for c in components
        )
        issues.append(
            Issue(
                "warning",
                "ER-DISCONNECTED-COMP",
                f"Global E-R diagram has {len(components)} disconnected components: {comp_desc}",
                "",
            )
        )


_NOT_NULL_RE = re.compile(r"\bNOT\s+NULL\b|非空", re.IGNORECASE)
_NULLABLE_DESC_RE = re.compile(r"(?:可选|可为空|允许为空|为空)")
_NON_NULL_NEG_RE = re.compile(r"(?:不|非|禁|不得|严禁|不可|不能)\s*(?:可|允许|得)?\s*为空|非空")


def _check_nullable_contradictions(rel_by_name: dict[str, dict[str, Any]], issues: list[Issue]) -> None:
    """REL-NULLABLE-CONTRADICTION: catch NOT NULL columns whose description claims optional/nullable."""
    for name, rel in rel_by_name.items():
        # Support multiple metadata shapes: `columns`, `column_meta`, `attributes_meta`, `column_defs`
        candidates: list[dict[str, Any]] = []
        for list_key in ("columns", "column_meta", "attributes_meta", "column_defs"):
            raw_list = rel.get(list_key)
            if isinstance(raw_list, list):
                candidates.extend(item for item in raw_list if isinstance(item, dict))
            elif isinstance(raw_list, dict):
                for cname, meta in raw_list.items():
                    if isinstance(meta, dict):
                        entry = dict(meta)
                        entry.setdefault("name", cname)
                        candidates.append(entry)

        # Also support dict entries inside `attributes`
        for attr in rel.get("attributes") or []:
            if isinstance(attr, dict):
                candidates.append(attr)

        # Also support optional `constraints` / `descriptions` maps on the relation object
        col_constraints_map = rel.get("column_constraints") if isinstance(rel.get("column_constraints"), dict) else {}
        col_desc_map = rel.get("column_descriptions") if isinstance(rel.get("column_descriptions"), dict) else {}
        for cname in sorted(set(col_constraints_map) & set(col_desc_map)):
            candidates.append(
                {
                    "name": cname,
                    "constraints": col_constraints_map[cname],
                    "description": col_desc_map[cname],
                }
            )

        for meta in candidates:
            col = str(meta.get("name") or meta.get("column") or "").strip()
            if not col:
                continue
            cons_raw = meta.get("constraints") or meta.get("constraint") or ""
            cons_str = " ".join(str(x) for x in cons_raw) if isinstance(cons_raw, list) else str(cons_raw)
            is_not_null = (meta.get("nullable") is False) or (meta.get("not_null") is True) or bool(_NOT_NULL_RE.search(cons_str))
            if not is_not_null:
                continue
            desc = " ".join(
                str(meta.get(k) or "")
                for k in ("description", "meaning", "note", "notes", "comment", "desc")
            ).strip()
            if not desc:
                continue
            cleaned_desc = _NON_NULL_NEG_RE.sub("", desc)
            m = _NULLABLE_DESC_RE.search(cleaned_desc)
            if m:
                issues.append(
                    Issue(
                        "error",
                        "REL-NULLABLE-CONTRADICTION",
                        f"Relation '{name}' column '{col}' is marked NOT NULL but its description says '{m.group(0)}' ({desc})",
                        f"{name}.{col}",
                    )
                )


_IN_CLAUSE_RE = re.compile(r"\bIN\s*\(([^()]*)\)", re.IGNORECASE)
_QUOTED_STR_RE = re.compile(r"'([^']*)'")
_NUMERIC_OR_DATE_LIT_RE = re.compile(r"^\d+(?:[.\-:/]\d+)*$")
_CHECK_CLAUSE_RE = re.compile(r"\bCHECK\s*\(", re.IGNORECASE)
_CREATE_TABLE_RE = re.compile(r"\bCREATE\s+TABLE\s+(?:\"?\w+\"?\.)?\"?([A-Za-z_]\w*)\"?\s*\(", re.IGNORECASE)
_SIMPLE_COL_IN_RE = re.compile(r"^\s*\"?([A-Za-z_]\w*)\"?\s+IN\s*\(([^()]*)\)\s*$", re.IGNORECASE)


def _strip_sql_comments(sql: str) -> str:
    sql = re.sub(r"/\*.*?\*/", " ", sql, flags=re.S)
    sql = re.sub(r"--[^\n]*", " ", sql)
    return sql


def _extract_balanced_parens(text: str, open_idx: int) -> tuple[str, int]:
    depth = 0
    in_str = False
    i = open_idx
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == "'":
            if in_str and i + 1 < n and text[i + 1] == "'":
                i += 2
                continue
            in_str = not in_str
        elif not in_str:
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth == 0:
                    return text[open_idx + 1 : i], i
        i += 1
    return text[open_idx + 1 :], n - 1


def _extract_sql_col_in_checks(sql_schema_path: Path | None) -> dict[tuple[str, str], set[str]]:
    """Parse simple CHECK (col IN ('...')) enums from 01_schema.sql keyed by (TABLE_UPPER, COL_UPPER)."""
    result: dict[tuple[str, str], set[str]] = {}
    if sql_schema_path is None or not sql_schema_path.is_file():
        return result
    try:
        raw = sql_schema_path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return result
    cleaned = _strip_sql_comments(raw)
    for m in _CREATE_TABLE_RE.finditer(cleaned):
        tname = m.group(1).upper()
        body, _ = _extract_balanced_parens(cleaned, m.end() - 1)
        for cm in _CHECK_CLAUSE_RE.finditer(body):
            expr, _ = _extract_balanced_parens(body, cm.end() - 1)
            sm = _SIMPLE_COL_IN_RE.match(expr)
            if not sm:
                continue
            cname = sm.group(1).upper()
            lits = {q.strip() for q in _QUOTED_STR_RE.findall(sm.group(2)) if q.strip()}
            if lits:
                result[(tname, cname)] = lits
    return result


def _enum_literals(text: str) -> set[str]:
    return {
        q.strip()
        for q in _QUOTED_STR_RE.findall(text)
        if q.strip() and not _NUMERIC_OR_DATE_LIT_RE.match(q.strip())
    }


def _iter_relation_column_metas(rel: dict[str, Any]) -> list[dict[str, Any]]:
    candidates: list[dict[str, Any]] = []
    for list_key in ("columns", "column_meta", "attributes_meta", "column_defs"):
        raw_list = rel.get(list_key)
        if isinstance(raw_list, list):
            candidates.extend(item for item in raw_list if isinstance(item, dict))
        elif isinstance(raw_list, dict):
            for cname, meta in raw_list.items():
                if isinstance(meta, dict):
                    entry = dict(meta)
                    entry.setdefault("name", cname)
                    candidates.append(entry)
    for attr in rel.get("attributes") or []:
        if isinstance(attr, dict):
            candidates.append(attr)
    return candidates


def _check_check_contradictions(
    rel_by_name: dict[str, dict[str, Any]],
    issues: list[Issue],
    sql_schema_path: Path | None = None,
) -> None:
    """REL-CHECK-CONTRADICTION / REL-SQL-CHECK-MISMATCH: catch stale column-level `check` specs."""
    sql_in_map = _extract_sql_col_in_checks(sql_schema_path)
    for name, rel in rel_by_name.items():
        tname_up = name.upper()
        for meta in _iter_relation_column_metas(rel):
            col = str(meta.get("name") or meta.get("column") or "").strip()
            if not col:
                continue
            chk_raw = str(meta.get("check") or "").strip()
            if not chk_raw:
                continue
            cons_raw = meta.get("constraints") or meta.get("constraint") or ""
            cons_str = " ".join(str(x) for x in cons_raw) if isinstance(cons_raw, list) else str(cons_raw).strip()

            # 1. Compare column `check` vs sibling `constraints` inside relations.json
            if cons_str and re.search(r"\bCHECK\b", cons_str, re.IGNORECASE):
                chk_has_or = bool(re.search(r"\bOR\b", chk_raw, re.IGNORECASE))
                cons_has_or = bool(re.search(r"\bOR\b", cons_str, re.IGNORECASE))
                chk_in = _IN_CLAUSE_RE.search(chk_raw)
                cons_in = _IN_CLAUSE_RE.search(cons_str)
                if chk_in and cons_in and not chk_has_or and not cons_has_or:
                    chk_set = _enum_literals(chk_in.group(1))
                    cons_set = _enum_literals(cons_in.group(1))
                    if chk_set and cons_set and chk_set != cons_set:
                        issues.append(
                            Issue(
                                "error",
                                "REL-CHECK-CONTRADICTION",
                                f"Relation '{name}' column '{col}' check enum {sorted(chk_set)} conflicts with constraints {sorted(cons_set)}",
                                f"{name}.{col}",
                            )
                        )
                        continue
                # Catch stale quoted enum tokens in compound check expressions (e.g. '退款' left behind)
                chk_lits = _enum_literals(chk_raw)
                if chk_lits:
                    cons_chk_match = _CHECK_CLAUSE_RE.search(cons_str)
                    if cons_chk_match:
                        cons_chk_body, _ = _extract_balanced_parens(cons_str, cons_chk_match.end() - 1)
                        missing_in_cons = sorted(tok for tok in chk_lits if tok not in cons_chk_body)
                        if missing_in_cons:
                            issues.append(
                                Issue(
                                    "error",
                                    "REL-CHECK-CONTRADICTION",
                                    f"Relation '{name}' column '{col}' check references token(s) {missing_in_cons} absent from constraints CHECK ({cons_chk_body})",
                                    f"{name}.{col}",
                                )
                            )

            # 2. Compare simple `col IN (...)` against 01_schema.sql CHECK (col IN (...))
            sql_lits = sql_in_map.get((tname_up, col.upper()))
            if sql_lits:
                sm = _SIMPLE_COL_IN_RE.match(chk_raw)
                if sm and sm.group(1).upper() == col.upper():
                    chk_set = _enum_literals(sm.group(2))
                    if chk_set and chk_set != sql_lits:
                        issues.append(
                            Issue(
                                "error",
                                "REL-SQL-CHECK-MISMATCH",
                                f"Relation '{name}' column '{col}' check enum {sorted(chk_set)} conflicts with 01_schema.sql {sorted(sql_lits)}",
                                f"{name}.{col}",
                            )
                        )


def check_er_and_relations(
    er_path: Path | None,
    relations_path: Path | None,
    *,
    sql_schema_path: Path | None = None,
    max_lr: int = 14,
    max_ck_steps: int = 10000,
    max_2nf_checks: int = 20000,
    target_normal_form: str = "3NF",
) -> SchemaSummary:
    nf_ranks = {"1NF": 1, "2NF": 2, "3NF": 3, "BCNF": 4}
    target_rank = nf_ranks.get(str(target_normal_form).strip().upper(), 3)
    summary = SchemaSummary()
    er_spec: dict[str, Any] | None = None
    if er_path is not None:
        er_res = load_json_strict(er_path)
        if er_res.status == "MISSING":
            summary.issues.append(Issue("error", "ER-FILE-NOT-FOUND", er_res.format_error()))
        elif er_res.status in ("EMPTY", "INVALID"):
            summary.issues.append(Issue("error", "ER-JSON-INVALID", er_res.format_error()))
        else:
            er_spec = _select_global_er(er_res.data, summary.issues, er_path)

    if er_spec is not None:
        # Check global E-R connectivity (isolated entities & disconnected components)
        _check_er_connectivity(er_spec, summary.issues)

    if relations_path is None:
        return summary

    rel_res = load_json_strict(relations_path)
    if rel_res.status == "MISSING":
        summary.issues.append(Issue("error", "REL-FILE-NOT-FOUND", rel_res.format_error()))
        return summary
    if rel_res.status in ("EMPTY", "INVALID"):
        summary.issues.append(Issue("error", "REL-JSON-INVALID", rel_res.format_error()))
        return summary
    raw_rel = rel_res.data

    rels = raw_rel.get("relations") if isinstance(raw_rel, dict) else None
    if not isinstance(rels, list):
        summary.issues.append(Issue("error", "REL-SPEC-INVALID", "Relations JSON must contain a 'relations' list"))
        return summary

    # First pass: index relations, validate attributes & PKs
    rel_by_name: dict[str, dict[str, Any]] = {}
    valid_keys_by_table: dict[str, set[frozenset[str]]] = {}
    er_sources_by_rel: dict[str, list[str]] = {}

    for idx, rel in enumerate(rels, start=1):
        if not isinstance(rel, dict):
            summary.issues.append(Issue("error", "REL-ENTRY-INVALID", f"relations[{idx}] must be an object"))
            continue
        name = str(rel.get("name", "")).strip()
        if not name:
            summary.issues.append(Issue("error", "REL-NAME-MISSING", f"relations[{idx}] missing 'name'"))
            continue
        if name in rel_by_name:
            summary.issues.append(Issue("error", "REL-NAME-DUP", f"Duplicate relation name '{name}'", name))
            continue

        attrs_raw = rel.get("attributes", [])
        if not isinstance(attrs_raw, list) or not attrs_raw:
            summary.issues.append(Issue("error", "REL-ATTRS-EMPTY", f"Relation '{name}' has no attributes", name))
            continue
        attrs = [str(a).strip() for a in attrs_raw if str(a).strip()]
        if len(attrs) != len(set(attrs)):
            summary.issues.append(Issue("error", "REL-ATTRS-DUP", f"Relation '{name}' has duplicate attributes", name))
        attr_set = set(attrs)

        pk_raw = rel.get("primary_key", [])
        pk = [str(c).strip() for c in pk_raw if str(c).strip()] if isinstance(pk_raw, list) else []
        if not pk:
            summary.issues.append(Issue("error", "REL-PK-EMPTY", f"Relation '{name}' must have a non-empty primary_key", name))
        else:
            for c in pk:
                if c not in attr_set:
                    summary.issues.append(
                        Issue("error", "REL-PK-UNKNOWN-ATTR", f"Relation '{name}' PK column '{c}' not in attributes", name)
                    )

        rel_by_name[name] = rel
        valid_keys_by_table[name] = set()
        if pk and all(c in attr_set for c in pk):
            valid_keys_by_table[name].add(frozenset(pk))
        for uk in rel.get("unique_keys", []) or []:
            if isinstance(uk, list) and uk:
                uk_set = frozenset(str(c).strip() for c in uk if str(c).strip())
                if uk_set.issubset(attr_set):
                    valid_keys_by_table[name].add(uk_set)

        src_er = rel.get("source_er")
        if isinstance(src_er, str) and src_er.strip():
            er_sources_by_rel[name] = [src_er.strip()]
        elif isinstance(src_er, list):
            er_sources_by_rel[name] = [str(s).strip() for s in src_er if str(s).strip()]
        else:
            er_sources_by_rel[name] = []

    # Second pass: FD closure, candidate keys, 2NF & 3NF checks
    _check_nullable_contradictions(rel_by_name, summary.issues)
    _check_check_contradictions(rel_by_name, summary.issues, sql_schema_path=sql_schema_path)
    for name, rel in rel_by_name.items():
        attrs = [str(a).strip() for a in rel.get("attributes", []) if str(a).strip()]
        universe = frozenset(attrs)
        pk = [str(c).strip() for c in rel.get("primary_key", []) if str(c).strip()]
        pk_set = frozenset(pk)

        fds_raw = rel.get("functional_dependencies")
        if fds_raw is None or (isinstance(fds_raw, list) and len(fds_raw) == 0):
            # A single-attribute relation is trivially BCNF, otherwise FDs are missing
            if len(universe) == 1:
                summary.relation_reports.append(
                    RelationReport(name, attrs, pk, [list(pk)] if pk else [], "BCNF")
                )
            else:
                summary.issues.append(
                    Issue(
                        "warning",
                        "REL-FD-MISSING",
                        f"Relation '{name}' has no 'functional_dependencies'; skipping 2NF/3NF verification",
                        name,
                    )
                )
                summary.relation_reports.append(
                    RelationReport(name, attrs, pk, [], "UNKNOWN")
                )
            continue

        if not isinstance(fds_raw, list):
            summary.issues.append(
                Issue("error", "REL-FD-INVALID", f"Relation '{name}' 'functional_dependencies' must be a list", name)
            )
            continue

        atomic_fds: list[tuple[frozenset[str], str]] = []
        all_fds_pairs: list[tuple[frozenset[str], frozenset[str]]] = []
        fd_valid = True
        for f_idx, fd in enumerate(fds_raw, start=1):
            if not isinstance(fd, dict) or not isinstance(fd.get("lhs"), list) or not isinstance(fd.get("rhs"), list):
                summary.issues.append(
                    Issue("error", "REL-FD-INVALID", f"Relation '{name}' FD #{f_idx} must have list 'lhs' and 'rhs'", name)
                )
                fd_valid = False
                continue
            lhs = frozenset(str(x).strip() for x in fd["lhs"] if str(x).strip())
            rhs = frozenset(str(x).strip() for x in fd["rhs"] if str(x).strip())
            if not lhs or not rhs:
                summary.issues.append(
                    Issue("error", "REL-FD-EMPTY", f"Relation '{name}' FD #{f_idx} has empty lhs or rhs", name)
                )
                fd_valid = False
                continue
            bad_attrs = (lhs | rhs) - universe
            if bad_attrs:
                summary.issues.append(
                    Issue(
                        "error",
                        "REL-FD-UNKNOWN-ATTR",
                        f"Relation '{name}' FD #{f_idx} references unknown attribute(s): {sorted(bad_attrs)}",
                        name,
                    )
                )
                fd_valid = False
                continue
            all_fds_pairs.append((lhs, rhs))
            for a in sorted(rhs):
                if a not in lhs:
                    atomic_fds.append((lhs, a))

        if not fd_valid:
            summary.relation_reports.append(RelationReport(name, attrs, pk, [], "UNKNOWN"))
            continue

        # Discover minimal candidate keys (budgeted to prevent exponential blowup)
        cand_keys, exhaustive = find_candidate_keys(
            universe, atomic_fds, max_lr=max_lr, max_steps=max_ck_steps
        )
        if not exhaustive:
            summary.issues.append(
                Issue(
                    "warning",
                    "REL-CK-SEARCH-INCONCLUSIVE",
                    f"Relation '{name}' candidate key search exceeded budget (max_lr={max_lr}, max_steps={max_ck_steps}); "
                    "normal form is reported as UNKNOWN and 2NF/3NF violation claims are suppressed to avoid false positives",
                    name,
                )
            )
            # Register verified declared PK for FK checks only; NEVER treat it as the complete CK set.
            if pk_set and pk_set.issubset(universe) and attribute_closure(pk_set, all_fds_pairs) == universe:
                valid_keys_by_table[name].add(pk_set)
            for ck in cand_keys:
                valid_keys_by_table[name].add(ck)

            # Still report mathematically provable PK errors (non-superkey or single-attr redundant PK)
            if pk_set and pk_set.issubset(universe):
                pk_closure = attribute_closure(pk_set, all_fds_pairs)
                if pk_closure != universe:
                    missing = sorted(universe - pk_closure)
                    summary.issues.append(
                        Issue(
                            "error",
                            "REL-PK-NOT-SUPERKEY",
                            f"Relation '{name}' PK {_fmt_set(pk_set)} is NOT a superkey (closure misses: {missing})",
                            name,
                        )
                    )
                elif len(pk_set) <= 50:
                    for col in sorted(pk_set):
                        reduced = pk_set - {col}
                        if reduced and attribute_closure(reduced, all_fds_pairs) == universe:
                            summary.issues.append(
                                Issue(
                                    "error",
                                    "REL-PK-NOT-MINIMAL",
                                    f"Relation '{name}' PK {_fmt_set(pk_set)} is NOT minimal; proper subset {_fmt_set(reduced)} is already a superkey",
                                    name,
                                )
                            )
                            break

            # Provable non-superkey BCNF notes remain sound (no prime/non-prime assumption needed)
            bcnf_notes_inc: list[str] = []
            seen_bcnf_inc: set[tuple[frozenset[str], str]] = set()
            for lhs, rhs_attr in atomic_fds:
                if attribute_closure(lhs, all_fds_pairs) != universe:
                    if (lhs, rhs_attr) not in seen_bcnf_inc:
                        seen_bcnf_inc.add((lhs, rhs_attr))
                        note = f"{_fmt_set(lhs)} -> {rhs_attr} (not BCNF: LHS is not a superkey; 2NF/3NF inconclusive)"
                        bcnf_notes_inc.append(note)
                        summary.issues.append(
                            Issue(
                                "info",
                                "REL-BCNF-NOTE",
                                f"Relation '{name}' violates BCNF (LHS not a superkey; 2NF/3NF inconclusive): {_fmt_set(lhs)} -> {rhs_attr}",
                                name,
                            )
                        )

            summary.relation_reports.append(
                RelationReport(
                    name=name,
                    attributes=attrs,
                    primary_key=pk,
                    candidate_keys=[sorted(ck) for ck in cand_keys],
                    normal_form="UNKNOWN",
                    partial_deps=[],
                    transitive_deps=[],
                    bcnf_notes=bcnf_notes_inc,
                    candidate_keys_exhaustive=False,
                )
            )
            continue

        # Register discovered candidate keys for FK validation too
        for ck in cand_keys:
            valid_keys_by_table[name].add(ck)

        # Verify declared PK is a minimal superkey
        if pk_set and pk_set.issubset(universe):
            pk_closure = attribute_closure(pk_set, all_fds_pairs)
            if pk_closure != universe:
                missing = sorted(universe - pk_closure)
                summary.issues.append(
                    Issue(
                        "error",
                        "REL-PK-NOT-SUPERKEY",
                        f"Relation '{name}' PK {_fmt_set(pk_set)} is NOT a superkey (closure misses: {missing})",
                        name,
                    )
                )
            else:
                for ck in cand_keys:
                    if ck < pk_set:
                        summary.issues.append(
                            Issue(
                                "error",
                                "REL-PK-NOT-MINIMAL",
                                f"Relation '{name}' PK {_fmt_set(pk_set)} is NOT minimal; proper subset {_fmt_set(ck)} is already a candidate key",
                                name,
                            )
                        )
                        break

        prime_attrs: set[str] = set()
        for ck in cand_keys:
            prime_attrs.update(ck)
        non_prime = universe - prime_attrs

        # 2NF check: partial dependency of any non-prime attribute on a proper subset of any candidate key
        # Budgeted to avoid exponential subset enumeration on high-arity composite keys.
        partial_deps: list[str] = []
        reported_partial: set[tuple[frozenset[str], str]] = set()
        nf2_inconclusive = False
        nf2_checks = 0
        for ck in cand_keys:
            if len(ck) < 2:
                continue
            if (1 << len(ck)) - 2 > max_2nf_checks - nf2_checks:
                nf2_inconclusive = True
                break
            ck_sorted = sorted(ck)
            found_for_attr: dict[str, list[frozenset[str]]] = {}
            for r in range(1, len(ck_sorted)):
                for comb in combinations(ck_sorted, r):
                    nf2_checks += 1
                    if nf2_checks > max_2nf_checks:
                        nf2_inconclusive = True
                        break
                    sub = frozenset(comb)
                    sub_cl = attribute_closure(sub, all_fds_pairs)
                    for a in sorted(sub_cl & non_prime):
                        prev = found_for_attr.get(a, [])
                        if any(p.issubset(sub) for p in prev):
                            continue
                        prev.append(sub)
                        found_for_attr[a] = prev
                        if (sub, a) not in reported_partial:
                            reported_partial.add((sub, a))
                            msg = f"{_fmt_set(sub)} -> {a} (partial dependency on key {_fmt_set(ck)})"
                            partial_deps.append(msg)
                if nf2_inconclusive:
                    break
            if nf2_inconclusive:
                break

        if nf2_inconclusive:
            summary.issues.append(
                Issue(
                    "warning",
                    "REL-CK-SEARCH-INCONCLUSIVE",
                    f"Relation '{name}' 2NF proper-subset enumeration exceeded budget (max_2nf_checks={max_2nf_checks}); "
                    "normal form is reported as UNKNOWN and partial/transitive violation claims are suppressed",
                    name,
                )
            )
            bcnf_notes_inc2: list[str] = []
            seen_bcnf_inc2: set[tuple[frozenset[str], str]] = set()
            for lhs, rhs_attr in atomic_fds:
                if attribute_closure(lhs, all_fds_pairs) != universe:
                    if (lhs, rhs_attr) not in seen_bcnf_inc2:
                        seen_bcnf_inc2.add((lhs, rhs_attr))
                        note = f"{_fmt_set(lhs)} -> {rhs_attr} (not BCNF: LHS is not a superkey; 2NF/3NF inconclusive)"
                        bcnf_notes_inc2.append(note)
                        summary.issues.append(
                            Issue(
                                "info",
                                "REL-BCNF-NOTE",
                                f"Relation '{name}' violates BCNF (LHS not a superkey; 2NF/3NF inconclusive): {_fmt_set(lhs)} -> {rhs_attr}",
                                name,
                            )
                        )
            summary.relation_reports.append(
                RelationReport(
                    name=name,
                    attributes=attrs,
                    primary_key=pk,
                    candidate_keys=[sorted(ck) for ck in cand_keys],
                    normal_form="UNKNOWN",
                    partial_deps=[],
                    transitive_deps=[],
                    bcnf_notes=bcnf_notes_inc2,
                    candidate_keys_exhaustive=True,
                )
            )
            continue

        sev_2nf = "error" if target_rank >= 2 else "info"
        for msg in partial_deps:
            summary.issues.append(
                Issue(sev_2nf, "REL-2NF-VIOLATION", f"Relation '{name}' violates 2NF: {msg}", name)
            )

        # 3NF check: every atomic non-trivial X -> A must have X superkey OR A prime
        transitive_deps: list[str] = []
        bcnf_notes: list[str] = []
        reported_trans: set[tuple[frozenset[str], str]] = set()
        reported_bcnf: set[tuple[frozenset[str], str]] = set()
        is_bcnf = True
        for lhs, rhs_attr in atomic_fds:
            lhs_is_super = attribute_closure(lhs, all_fds_pairs) == universe
            if lhs_is_super:
                continue
            is_bcnf = False
            if rhs_attr in prime_attrs:
                if (lhs, rhs_attr) not in reported_bcnf:
                    reported_bcnf.add((lhs, rhs_attr))
                    note = f"{_fmt_set(lhs)} -> {rhs_attr} (3NF OK: RHS is prime; not BCNF)"
                    bcnf_notes.append(note)
                    if target_rank >= 4:
                        summary.issues.append(
                            Issue("error", "REL-BCNF-VIOLATION", f"Relation '{name}' violates BCNF: {_fmt_set(lhs)} -> {rhs_attr}", name)
                        )
                    else:
                        summary.issues.append(
                            Issue("info", "REL-BCNF-NOTE", f"Relation '{name}' satisfies 3NF but not BCNF: {_fmt_set(lhs)} -> {rhs_attr}", name)
                        )
                continue
            # Skip if already reported verbatim as a partial dependency on a candidate key
            is_partial = any(lhs < ck for ck in cand_keys)
            if is_partial:
                continue
            if (lhs, rhs_attr) not in reported_trans:
                reported_trans.add((lhs, rhs_attr))
                msg = f"{_fmt_set(lhs)} -> {rhs_attr} (transitive dependency: non-superkey LHS -> non-prime RHS)"
                transitive_deps.append(msg)
                sev_3nf = "error" if target_rank >= 3 else "info"
                summary.issues.append(
                    Issue(sev_3nf, "REL-3NF-VIOLATION", f"Relation '{name}' violates 3NF: {msg}", name)
                )

        if partial_deps:
            nf = "1NF"
        elif transitive_deps:
            nf = "2NF"
        elif not is_bcnf:
            nf = "3NF"
        else:
            nf = "BCNF"

        summary.relation_reports.append(
            RelationReport(
                name=name,
                attributes=attrs,
                primary_key=pk,
                candidate_keys=[sorted(ck) for ck in cand_keys],
                normal_form=nf,
                partial_deps=partial_deps,
                transitive_deps=transitive_deps,
                bcnf_notes=bcnf_notes,
                candidate_keys_exhaustive=True,
            )
        )

    # Third pass: Foreign key integrity check
    for name, rel in rel_by_name.items():
        attr_set = {str(a).strip() for a in rel.get("attributes", [])}
        fks = rel.get("foreign_keys", []) or []
        if not isinstance(fks, list):
            summary.issues.append(Issue("error", "REL-FK-INVALID", f"Relation '{name}' foreign_keys must be a list", name))
            continue
        for fk_idx, fk in enumerate(fks, start=1):
            if not isinstance(fk, dict):
                summary.issues.append(Issue("error", "REL-FK-INVALID", f"Relation '{name}' FK #{fk_idx} must be an object", name))
                continue
            cols = [str(c).strip() for c in (fk.get("columns") or []) if str(c).strip()]
            ref_tbl = str(fk.get("ref_table", "")).strip()
            ref_cols = [str(c).strip() for c in (fk.get("ref_columns") or []) if str(c).strip()]
            if not cols or not ref_tbl or not ref_cols:
                summary.issues.append(
                    Issue("error", "REL-FK-INCOMPLETE", f"Relation '{name}' FK #{fk_idx} must specify columns, ref_table, ref_columns", name)
                )
                continue
            for c in cols:
                if c not in attr_set:
                    summary.issues.append(
                        Issue("error", "REL-FK-UNKNOWN-COL", f"Relation '{name}' FK column '{c}' not in attributes", name)
                    )
            if ref_tbl not in rel_by_name:
                summary.issues.append(
                    Issue("error", "REL-FK-UNKNOWN-TABLE", f"Relation '{name}' FK references unknown table '{ref_tbl}'", name)
                )
                continue
            ref_attr_set = {str(a).strip() for a in rel_by_name[ref_tbl].get("attributes", [])}
            if len(cols) != len(ref_cols):
                summary.issues.append(
                    Issue("error", "REL-FK-ARITY", f"Relation '{name}' FK {cols} arity mismatches {ref_tbl}{ref_cols}", name)
                )
                continue
            for rc in ref_cols:
                if rc not in ref_attr_set:
                    summary.issues.append(
                        Issue("error", "REL-FK-UNKNOWN-REF-COL", f"Relation '{name}' FK references unknown column '{ref_tbl}.{rc}'", name)
                    )
            if frozenset(ref_cols) not in valid_keys_by_table.get(ref_tbl, set()):
                summary.issues.append(
                    Issue(
                        "error",
                        "REL-FK-NOT-PK",
                        f"Relation '{name}' FK {cols} -> {ref_tbl}{ref_cols} does not reference a PK/candidate/unique key of '{ref_tbl}'",
                        name,
                    )
                )

    # Fourth pass: E-R -> Relation mapping check (when E-R spec is provided)
    if er_spec is not None:
        er_entities: dict[str, dict[str, Any]] = {}
        er_rels: dict[str, dict[str, Any]] = {}
        for ent in er_spec.get("entities", []) or []:
            if isinstance(ent, dict) and ent.get("id"):
                er_entities[str(ent["id"]).strip()] = ent
        for r in er_spec.get("relationships", []) or []:
            if isinstance(r, dict) and r.get("id"):
                er_rels[str(r["id"]).strip()] = r

        all_er_ids = set(er_entities.keys()) | set(er_rels.keys())
        # Index explicit & name-based mappings
        explicit_map: dict[str, list[str]] = {}
        for rname, srcs in er_sources_by_rel.items():
            for s in srcs:
                if s not in all_er_ids:
                    summary.issues.append(
                        Issue("error", "X-ER-REL-BAD-REF", f"Relation '{rname}' source_er references unknown ER element '{s}'", rname)
                    )
                else:
                    explicit_map.setdefault(s, []).append(rname)

        def _matched_relations(er_id: str, er_name: str) -> list[str]:
            if er_id in explicit_map:
                return explicit_map[er_id]
            matches = []
            for rname in rel_by_name:
                if rname.lower() == er_id.lower() or (er_name and rname.lower() == er_name.lower()):
                    matches.append(rname)
            return matches

        for eid, ent in er_entities.items():
            ename = str(ent.get("name", "")).strip()
            if not _matched_relations(eid, ename):
                summary.issues.append(
                    Issue(
                        "error",
                        "X-ER-REL-MISSING-ENTITY",
                        f"ER entity '{eid}' ({ename}) has no corresponding relation schema (set 'source_er': '{eid}')",
                        eid,
                    )
                )

        for rid, er_r in er_rels.items():
            rname_er = str(er_r.get("name", "")).strip()
            is_mn, kind = _is_many_to_many_or_nary(er_r)
            matched = _matched_relations(rid, rname_er)
            if is_mn:
                if not matched:
                    summary.issues.append(
                        Issue(
                            "error",
                            "X-ER-REL-MISSING-MN",
                            f"ER {kind} relationship '{rid}' ({rname_er}) must map to an independent relation schema",
                            rid,
                        )
                    )
                else:
                    # Must be independent (not merged into an entity table!)
                    for rel_tbl in matched:
                        srcs = er_sources_by_rel.get(rel_tbl, [])
                        if any(s in er_entities for s in srcs):
                            summary.issues.append(
                                Issue(
                                    "error",
                                    "X-ER-REL-MN-MERGED",
                                    f"ER {kind} relationship '{rid}' ({rname_er}) cannot be merged into entity relation '{rel_tbl}'; create an independent relation",
                                    rid,
                                )
                            )
            else:
                if not matched:
                    summary.issues.append(
                        Issue(
                            "warning",
                            "X-ER-REL-UNMAPPED-REL",
                            f"ER {kind or '1:n'} relationship '{rid}' ({rname_er}) is not explicitly mapped via 'source_er' (verify merge or standalone table)",
                            rid,
                        )
                    )

    return summary
