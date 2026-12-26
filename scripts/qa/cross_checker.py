"""Check 4 — Cross-Artifact SSOT Consistency Validator.

Checks consistency across:
  - practicum.json (workspace manifest)
  - DFD summary (processes / P0 title)
  - er_global.json (title / entities)
  - relations.json (relation names, attributes, PK, optional column metadata)
  - sql_dir (Oracle 19c DDL: tables, columns, base types, NOT NULL, PK, views/procedures/triggers/functions/sequences/indexes)
  - deck.json (presentation title, entity/topic alignment, claimed counts/objects)
  - project_facts.json (authoritative project facts, claimed counts/objects)

Each sub-check reports an explicit status:
  PASS | FAIL | SKIPPED | UNKNOWN | INCOMPLETE
"""

from __future__ import annotations

import codecs
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from dfd_checker import DfdSummary, Issue
from json_schema import load_json_strict


# ---------------------------------------------------------------------------
# Data structures
# ---------------------------------------------------------------------------
@dataclass
class SqlColumn:
    name: str          # original identifier
    key: str           # uppercase canonical name
    base_type: str     # uppercase base type e.g. VARCHAR2, NUMBER, DATE
    raw_type: str
    not_null: bool = False
    is_pk: bool = False


@dataclass
class SqlTable:
    name: str
    key: str
    columns: dict[str, SqlColumn] = field(default_factory=dict)  # UPPER -> SqlColumn
    primary_key: list[str] = field(default_factory=list)         # UPPER column keys
    source_file: str = ""


@dataclass
class SqlInventory:
    status: str  # READY | MISSING | EMPTY | INVALID
    files_scanned: list[str] = field(default_factory=list)
    tables: dict[str, SqlTable] = field(default_factory=dict)
    views: set[str] = field(default_factory=set)
    procedures: set[str] = field(default_factory=set)
    functions: set[str] = field(default_factory=set)
    triggers: set[str] = field(default_factory=set)
    packages: set[str] = field(default_factory=set)
    sequences: set[str] = field(default_factory=set)
    indexes: set[str] = field(default_factory=set)
    error: str = ""

    def count_map(self) -> dict[str, int]:
        return {
            "tables": len(self.tables),
            "views": len(self.views),
            "procedures": len(self.procedures),
            "functions": len(self.functions),
            "triggers": len(self.triggers),
            "packages": len(self.packages),
            "sequences": len(self.sequences),
            "indexes": len(self.indexes),
        }

    def name_map(self) -> dict[str, set[str]]:
        return {
            "tables": set(self.tables.keys()),
            "views": set(self.views),
            "procedures": set(self.procedures),
            "functions": set(self.functions),
            "triggers": set(self.triggers),
            "packages": set(self.packages),
            "sequences": set(self.sequences),
            "indexes": set(self.indexes),
        }


@dataclass
class CrossSummary:
    checks: dict[str, dict[str, Any]] = field(default_factory=dict)
    sql_inventory: SqlInventory | None = None
    issues: list[Issue] = field(default_factory=list)

    def overall_status(self) -> str:
        statuses = {c["status"] for c in self.checks.values()}
        if "FAIL" in statuses:
            return "FAIL"
        if "INCOMPLETE" in statuses:
            return "INCOMPLETE"
        if "UNKNOWN" in statuses:
            return "UNKNOWN"
        if "PASS" in statuses:
            return "PASS"
        return "SKIPPED"

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "status": self.overall_status(),
            "checks": self.checks,
        }
        if self.sql_inventory is not None and self.sql_inventory.status == "READY":
            out["sql_inventory"] = {
                "files": len(self.sql_inventory.files_scanned),
                "counts": self.sql_inventory.count_map(),
            }
        return out


# ---------------------------------------------------------------------------
# Topic / Domain Keyword Extraction (T15)
# ---------------------------------------------------------------------------
_BOILERPLATE_PHRASES = (
    "西北农林科技大学",
    "数据库综合实践",
    "数据库原理与应用",
    "数据库系统设计",
    "数据库课程设计",
    "数据库设计",
    "关系建模与",
    "顶层数据流程图",
    "第二层数据流程图",
    "第三层数据流程图",
    "数据流程图",
    "业务流程图",
    "全局E-R图",
    "全局 E-R 图",
    "分E-R图",
    "分 E-R 图",
    "信息管理系统",
    "综合管理系统",
    "管理系统",
    "信息系统",
    "课程汇报",
    "课程设计",
    "课程论文",
    "实践汇报",
    "答辩汇报",
    "设计与实现",
    "数据库",
    "系统",
    "管理",
    "设计",
    "实现",
    "汇报",
    "答辩",
    "实践",
    "方案",
    "模块",
    "平台",
    "应用",
    "信息",
    "数据",
    "场景",
    "面向",
    "基于",
    "的",
    "与",
    "及",
    "和",
)

_STOP_WORDS = frozenset({
    "管理", "系统", "信息", "数据", "设计", "实现", "模块", "平台", "应用",
    "业务", "流程", "记录", "明细", "台账", "账目", "查询", "统计", "汇总",
    "核心", "关系", "实体", "字段", "主键", "外键", "约束", "索引", "视图",
    "过程", "函数", "触发", "脚本", "课程", "实践", "综合", "汇报", "答辩",
    "西北", "农林", "科技", "大学", "学院", "面向", "基于", "场景", "工作",
    "表", "单", "图", "层", "个", "张", "行", "条", "类",
    "oracle", "19c", "sql", "plsql", "pl", "dfd", "tfd", "er", "dd", "3nf",
    "bcnf", "pk", "fk", "nn", "ck", "uq", "not", "null", "al32utf8", "zhs16gbk",
    "utf8", "gbk", "nwafu", "orcl", "json", "typst", "pptx", "pdf",
})

_CJK_RUN_RE = re.compile(r"[\u4e00-\u9fff]{2,}")
_LATIN_TOKEN_RE = re.compile(r"[A-Za-z][A-Za-z0-9_]{2,}")
_CAMEL_SPLIT_RE = re.compile(r"[A-Z]?[a-z]+|[A-Z]+(?=[A-Z]|$)|\d+")


def _strip_boilerplate(text: str) -> str:
    cleaned = re.sub(r"（[^）]*(?:0层|1层|2层|TFD|DFD|E-R|ER|Oracle|orcl)[^）]*）", " ", text, flags=re.IGNORECASE)
    cleaned = re.sub(r"\([^)]*(?:0层|1层|2层|TFD|DFD|E-R|ER|Oracle|orcl)[^)]*\)", " ", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"[—\-_:：·•/|\\]+", " ", cleaned)
    for phrase in _BOILERPLATE_PHRASES:
        cleaned = cleaned.replace(phrase, " ")
    return cleaned


def _cjk_ngrams(text: str) -> set[str]:
    """Extract informative 2-char CJK bigrams from domain text."""
    grams: set[str] = set()
    for run in _CJK_RUN_RE.findall(text):
        if len(run) == 2:
            if run not in _STOP_WORDS:
                grams.add(run)
        else:
            for i in range(len(run) - 1):
                bg = run[i : i + 2]
                if bg not in _STOP_WORDS:
                    grams.add(bg)
    return grams


def _latin_terms(text: str) -> set[str]:
    terms: set[str] = set()
    for tok in _LATIN_TOKEN_RE.findall(text):
        parts = tok.split("_")
        for p in parts:
            low = p.lower()
            if len(low) >= 3 and low not in _STOP_WORDS:
                terms.add(low)
            for sub in _CAMEL_SPLIT_RE.findall(p):
                sl = sub.lower()
                if len(sl) >= 3 and sl not in _STOP_WORDS:
                    terms.add(sl)
    return terms


def _extract_domain_terms(text: str) -> set[str]:
    cleaned = _strip_boilerplate(text or "")
    return _cjk_ngrams(cleaned) | _latin_terms(cleaned)


def _extract_deck_full_text(deck: dict[str, Any]) -> str:
    parts: list[str] = []
    for k in ("title", "short_title"):
        if isinstance(deck.get(k), str):
            parts.append(deck[k])
    for slide in deck.get("slides") or []:
        if not isinstance(slide, dict):
            continue
        for k in ("title", "subtitle", "lead", "caption", "filename"):
            if isinstance(slide.get(k), str):
                parts.append(slide[k])
        for lk in ("bullets", "highlights", "achievements", "limitations"):
            for item in slide.get(lk) or []:
                if isinstance(item, dict):
                    for ik in ("lead", "title", "text", "body"):
                        if isinstance(item.get(ik), str):
                            parts.append(item[ik])
                elif isinstance(item, str):
                    parts.append(item)
        for card in slide.get("cards") or []:
            if isinstance(card, dict):
                if isinstance(card.get("title"), str):
                    parts.append(card["title"])
                for it in card.get("items") or []:
                    if isinstance(it, str):
                        parts.append(it)
        for row in slide.get("rows") or []:
            if isinstance(row, list):
                parts.extend(str(c) for c in row)
        callout = slide.get("callout")
        if isinstance(callout, dict):
            if isinstance(callout.get("title"), str):
                parts.append(callout["title"])
            for it in callout.get("items") or []:
                if isinstance(it, dict):
                    for ik in ("lead", "text", "title"):
                        if isinstance(it.get(ik), str):
                            parts.append(it[ik])
        code = slide.get("code")
        if isinstance(code, list):
            parts.extend(str(x) for x in code)
        elif isinstance(code, str):
            parts.append(code)
    return "\n".join(parts)


# ---------------------------------------------------------------------------
# Oracle SQL Parsing (lightweight, comment- & string-safe)
# ---------------------------------------------------------------------------
def _strip_sql_comments_and_strings(sql: str, *, blank_strings: bool = True) -> str:
    """Replace comments (and optionally string literals) with spaces while preserving newlines."""
    out: list[str] = []
    i = 0
    n = len(sql)
    while i < n:
        ch = sql[i]
        nxt = sql[i + 1] if i + 1 < n else ""
        # Single-line comment --
        if ch == "-" and nxt == "-":
            while i < n and sql[i] != "\n":
                out.append(" ")
                i += 1
            continue
        # Block comment /* ... */
        if ch == "/" and nxt == "*":
            out.append("  ")
            i += 2
            while i < n:
                if sql[i] == "*" and i + 1 < n and sql[i + 1] == "/":
                    out.append("  ")
                    i += 2
                    break
                out.append("\n" if sql[i] == "\n" else " ")
                i += 1
            continue
        # String literal '...'
        if ch == "'":
            if blank_strings:
                out.append(" ")
                i += 1
                while i < n:
                    if sql[i] == "'":
                        if i + 1 < n and sql[i + 1] == "'":
                            out.append("  ")
                            i += 2
                            continue
                        out.append(" ")
                        i += 1
                        break
                    out.append("\n" if sql[i] == "\n" else " ")
                    i += 1
            else:
                out.append(ch)
                i += 1
                while i < n:
                    out.append(sql[i])
                    if sql[i] == "'":
                        if i + 1 < n and sql[i + 1] == "'":
                            out.append(sql[i + 1])
                            i += 2
                            continue
                        i += 1
                        break
                    i += 1
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def _norm_ident(raw: str) -> str:
    s = raw.strip()
    if s.startswith('"') and s.endswith('"') and len(s) >= 2:
        s = s[1:-1]
    return s.upper()


def _extract_object_name(qual: str) -> str:
    parts = qual.strip().split(".")
    return _norm_ident(parts[-1])


def _split_top_level_commas(body: str) -> list[str]:
    parts: list[str] = []
    cur: list[str] = []
    depth = 0
    for ch in body:
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth = max(0, depth - 1)
        elif ch == "," and depth == 0:
            item = "".join(cur).strip()
            if item:
                parts.append(item)
            cur = []
            continue
        cur.append(ch)
    tail = "".join(cur).strip()
    if tail:
        parts.append(tail)
    return parts


def _read_sql_text(path: Path, force_encoding: str | None = None) -> tuple[str | None, str]:
    raw = path.read_bytes()
    if raw.startswith(codecs.BOM_UTF8):
        try:
            return raw.decode("utf-8-sig", errors="strict"), "utf-8-bom"
        except UnicodeDecodeError as exc:
            return None, f"Invalid UTF-8 BOM file {path.name}: {exc}"
    if force_encoding == "gbk":
        try:
            return raw.decode("gbk", errors="strict"), "gbk"
        except UnicodeDecodeError as exc:
            return None, f"Invalid GBK file {path.name}: {exc}"
    try:
        return raw.decode("utf-8", errors="strict"), "utf-8"
    except UnicodeDecodeError:
        try:
            return raw.decode("gbk", errors="strict"), "gbk"
        except UnicodeDecodeError as exc:
            return None, f"Invalid encoding in {path.name} (neither UTF-8 nor GBK): {exc}"


_IDENT_RE = r'(?:"[^"]+"|[A-Za-z][A-Za-z0-9_$#]*)'
_QUAL_IDENT_RE = rf'(?:{_IDENT_RE}\.)?{_IDENT_RE}'

_CREATE_TABLE_RE = re.compile(
    rf'\bCREATE\s+(?:GLOBAL\s+TEMPORARY\s+)?TABLE\s+({_QUAL_IDENT_RE})\s*\(',
    re.IGNORECASE,
)
_CREATE_VIEW_RE = re.compile(
    rf'\bCREATE\s+(?:OR\s+REPLACE\s+)?(?:(?:NO)?FORCE\s+)?(?:EDITIONABLE\s+|NONEDITIONABLE\s+)?VIEW\s+({_QUAL_IDENT_RE})\b',
    re.IGNORECASE,
)
_CREATE_PROC_RE = re.compile(
    rf'\bCREATE\s+(?:OR\s+REPLACE\s+)?(?:EDITIONABLE\s+|NONEDITIONABLE\s+)?PROCEDURE\s+({_QUAL_IDENT_RE})\b',
    re.IGNORECASE,
)
_CREATE_FUNC_RE = re.compile(
    rf'\bCREATE\s+(?:OR\s+REPLACE\s+)?(?:EDITIONABLE\s+|NONEDITIONABLE\s+)?FUNCTION\s+({_QUAL_IDENT_RE})\b',
    re.IGNORECASE,
)
_CREATE_TRG_RE = re.compile(
    rf'\bCREATE\s+(?:OR\s+REPLACE\s+)?(?:EDITIONABLE\s+|NONEDITIONABLE\s+)?TRIGGER\s+({_QUAL_IDENT_RE})\b',
    re.IGNORECASE,
)
_CREATE_PKG_RE = re.compile(
    rf'\bCREATE\s+(?:OR\s+REPLACE\s+)?(?:EDITIONABLE\s+|NONEDITIONABLE\s+)?PACKAGE\s+(?!BODY\b)({_QUAL_IDENT_RE})\b',
    re.IGNORECASE,
)
_CREATE_SEQ_RE = re.compile(
    rf'\bCREATE\s+SEQUENCE\s+({_QUAL_IDENT_RE})\b',
    re.IGNORECASE,
)
_CREATE_IDX_RE = re.compile(
    rf'\bCREATE\s+(?:UNIQUE\s+|BITMAP\s+)?INDEX\s+({_QUAL_IDENT_RE})\b',
    re.IGNORECASE,
)
_TABLE_CONSTRAINT_START_RE = re.compile(
    r'^(?:CONSTRAINT\s+\S+\s+)?(?:PRIMARY\s+KEY|FOREIGN\s+KEY|UNIQUE|CHECK|SUPPLEMENTAL\s+LOG)\b',
    re.IGNORECASE,
)
_PK_CONSTRAINT_RE = re.compile(
    r'PRIMARY\s+KEY\s*\(([^)]+)\)',
    re.IGNORECASE,
)


def _norm_base_type(raw_type: str) -> str:
    t = re.sub(r"\s+", " ", raw_type.strip().upper())
    if not t:
        return ""
    m = re.match(r"([A-Z0-9_]+)", t)
    head = m.group(1) if m else t
    aliases = {
        "INT": "NUMBER",
        "INTEGER": "NUMBER",
        "SMALLINT": "NUMBER",
        "DECIMAL": "NUMBER",
        "NUMERIC": "NUMBER",
        "DEC": "NUMBER",
        "VARCHAR": "VARCHAR2",
    }
    return aliases.get(head, head)


def _parse_create_table_body(table: SqlTable, body: str) -> None:
    items = _split_top_level_commas(body)
    for item in items:
        stripped = item.strip()
        if not stripped:
            continue
        if _TABLE_CONSTRAINT_START_RE.match(stripped):
            m_pk = _PK_CONSTRAINT_RE.search(stripped)
            if m_pk and not re.match(r"^(?:CONSTRAINT\s+\S+\s+)?FOREIGN\s+KEY\b", stripped, re.IGNORECASE):
                for raw_c in m_pk.group(1).split(","):
                    ck = _norm_ident(raw_c)
                    if ck and ck not in table.primary_key:
                        table.primary_key.append(ck)
            continue

        m_col = re.match(rf'^({_IDENT_RE})\s+(.+)$', stripped, re.DOTALL)
        if not m_col:
            continue
        col_name = m_col.group(1).strip().strip('"')
        col_key = _norm_ident(m_col.group(1))
        rest = m_col.group(2).strip()
        # Extract type token (including optional paren args like VARCHAR2(60 CHAR) or TIMESTAMP(6))
        m_type = re.match(r'^([A-Za-z][A-Za-z0-9_]*(?:\s+WITH\s+(?:LOCAL\s+)?TIME\s+ZONE)?(?:\s*\([^)]*\))?)', rest, re.IGNORECASE)
        raw_type = m_type.group(1).strip() if m_type else rest.split()[0]
        base_type = _norm_base_type(raw_type)
        has_not_null = bool(re.search(r'\bNOT\s+NULL\b', rest, re.IGNORECASE))
        has_inline_pk = bool(re.search(r'\bPRIMARY\s+KEY\b', rest, re.IGNORECASE))
        if has_inline_pk:
            has_not_null = True
            if col_key not in table.primary_key:
                table.primary_key.append(col_key)
        table.columns[col_key] = SqlColumn(
            name=col_name,
            key=col_key,
            base_type=base_type,
            raw_type=raw_type,
            not_null=has_not_null,
            is_pk=has_inline_pk,
        )

    for pk_col in table.primary_key:
        if pk_col in table.columns:
            table.columns[pk_col].is_pk = True
            table.columns[pk_col].not_null = True


def scan_sql_dir(sql_dir: Path) -> SqlInventory:
    """Scan Oracle SQL directory (prefers UTF8/ subdir when packaged with both UTF8/ and GBK/)."""
    p = sql_dir.expanduser()
    if not p.exists():
        return SqlInventory(status="MISSING", error=f"SQL directory not found: {p}")

    force_enc: str | None = None
    if p.is_file():
        sql_files = [p]
    elif p.is_dir():
        utf8_sub = p / "UTF8"
        gbk_sub = p / "GBK"
        gbk_lower = p / "gbk"
        if utf8_sub.is_dir() and list(utf8_sub.glob("*.sql")):
            sql_files = sorted(utf8_sub.glob("*.sql"))
        elif gbk_sub.is_dir() and list(gbk_sub.glob("*.sql")):
            sql_files = sorted(gbk_sub.glob("*.sql"))
            force_enc = "gbk"
        else:
            top = sorted(p.glob("*.sql"))
            if top:
                sql_files = top
            elif gbk_lower.is_dir() and list(gbk_lower.glob("*.sql")):
                sql_files = sorted(gbk_lower.glob("*.sql"))
                force_enc = "gbk"
            else:
                sql_files = []
    else:
        return SqlInventory(status="INVALID", error=f"SQL path is neither file nor directory: {p}")

    # Exclude orchestrator wrapper run_all.sql from DDL parsing when sibling SQL files exist
    non_runner = [f for f in sql_files if f.name.lower() != "run_all.sql"]
    target_files = non_runner if non_runner else sql_files
    if not target_files:
        return SqlInventory(status="EMPTY", error=f"No .sql files found in {p}")

    inv = SqlInventory(status="READY", files_scanned=[str(f) for f in target_files])
    for sf in target_files:
        text, info = _read_sql_text(sf, force_encoding=force_enc)
        if text is None:
            return SqlInventory(status="INVALID", error=info, files_scanned=inv.files_scanned)
        clean = _strip_sql_comments_and_strings(text, blank_strings=True)

        # CREATE TABLE with balanced paren extraction
        for m in _CREATE_TABLE_RE.finditer(clean):
            tname_raw = m.group(1).strip()
            tkey = _extract_object_name(tname_raw)
            start = m.end()
            depth = 1
            pos = start
            while pos < len(clean) and depth > 0:
                if clean[pos] == "(":
                    depth += 1
                elif clean[pos] == ")":
                    depth -= 1
                pos += 1
            if depth == 0:
                body = clean[start : pos - 1]
                tbl = SqlTable(name=tname_raw.split(".")[-1].strip('"'), key=tkey, source_file=sf.name)
                _parse_create_table_body(tbl, body)
                inv.tables[tkey] = tbl

        for regex, target_set in (
            (_CREATE_VIEW_RE, inv.views),
            (_CREATE_PROC_RE, inv.procedures),
            (_CREATE_FUNC_RE, inv.functions),
            (_CREATE_TRG_RE, inv.triggers),
            (_CREATE_PKG_RE, inv.packages),
            (_CREATE_SEQ_RE, inv.sequences),
            (_CREATE_IDX_RE, inv.indexes),
        ):
            for m in regex.finditer(clean):
                target_set.add(_extract_object_name(m.group(1)))

    return inv


# ---------------------------------------------------------------------------
# Sub-checks
# ---------------------------------------------------------------------------
def _collect_relation_col_meta(rel: dict[str, Any]) -> dict[str, dict[str, Any]]:
    meta_map: dict[str, dict[str, Any]] = {}
    for list_key in ("columns", "column_meta", "attributes_meta", "column_defs"):
        raw = rel.get(list_key)
        if isinstance(raw, list):
            for item in raw:
                if isinstance(item, dict):
                    cname = str(item.get("name") or item.get("column") or "").strip()
                    if cname:
                        meta_map[cname.upper()] = item
        elif isinstance(raw, dict):
            for cname, item in raw.items():
                if isinstance(item, dict):
                    meta_map[str(cname).strip().upper()] = item
    for attr in rel.get("attributes") or []:
        if isinstance(attr, dict):
            cname = str(attr.get("name") or attr.get("column") or "").strip()
            if cname:
                meta_map[cname.upper()] = attr
    col_cons = rel.get("column_constraints") if isinstance(rel.get("column_constraints"), dict) else {}
    for cname, cons in col_cons.items():
        ck = str(cname).strip().upper()
        entry = dict(meta_map.get(ck, {}))
        entry.setdefault("constraints", cons)
        meta_map[ck] = entry
    return meta_map


def _check_topic_consistency(
    *,
    practicum_data: dict[str, Any] | None,
    dfd: DfdSummary | None,
    er_data: dict[str, Any] | None,
    rel_data: dict[str, Any] | None,
    deck_data: dict[str, Any] | None,
    facts_data: dict[str, Any] | None,
    issues: list[Issue],
) -> dict[str, Any]:
    title_sources: dict[str, str] = {}
    if practicum_data and isinstance(practicum_data.get("title"), str) and practicum_data["title"].strip():
        title_sources["practicum"] = practicum_data["title"].strip()
    if facts_data and isinstance(facts_data.get("project_title"), str) and facts_data["project_title"].strip():
        title_sources["project_facts"] = facts_data["project_title"].strip()
    if er_data:
        er_title = er_data.get("title")
        if isinstance(er_title, str) and er_title.strip():
            title_sources["er_global"] = er_title.strip()
        elif isinstance(er_data.get("pages"), list):
            for pg in er_data["pages"]:
                if isinstance(pg, dict) and isinstance(pg.get("title"), str) and pg["title"].strip():
                    title_sources["er_global"] = pg["title"].strip()
                    break
    if dfd and dfd.pages:
        p0 = dfd.all_processes.get("P0")
        if p0 and p0.get("name"):
            title_sources["dfd_P0"] = str(p0["name"]).strip()
        elif dfd.pages[0].page_name:
            title_sources["dfd"] = dfd.pages[0].page_name

    # Collect core entity / table terms from specs
    spec_entity_terms: set[str] = set()
    if er_data:
        pages = er_data["pages"] if isinstance(er_data.get("pages"), list) else [er_data]
        for pg in pages:
            if not isinstance(pg, dict):
                continue
            for ent in pg.get("entities") or []:
                if isinstance(ent, dict):
                    spec_entity_terms.update(_extract_domain_terms(str(ent.get("name", ""))))
                    spec_entity_terms.update(_extract_domain_terms(str(ent.get("id", ""))))
    if rel_data:
        for rel in rel_data.get("relations") or []:
            if isinstance(rel, dict):
                spec_entity_terms.update(_extract_domain_terms(str(rel.get("name", ""))))

    deck_title = ""
    if deck_data and isinstance(deck_data.get("title"), str):
        deck_title = deck_data["title"].strip()

    total_sources = len(title_sources) + (1 if deck_title else 0)
    if total_sources < 2:
        return {"status": "SKIPPED", "reason": "Fewer than 2 titled artifacts provided"}

    mismatches = 0
    # 1. Compare spec titles pairwise
    spec_keys = list(title_sources.keys())
    for i in range(len(spec_keys)):
        for j in range(i + 1, len(spec_keys)):
            ka, kb = spec_keys[i], spec_keys[j]
            ta = _extract_domain_terms(title_sources[ka])
            tb = _extract_domain_terms(title_sources[kb])
            if ta and tb and not (ta & tb):
                mismatches += 1
                issues.append(
                    Issue(
                        "error",
                        "CROSS-TOPIC-MISMATCH",
                        f"Project topic mismatch between {ka} ('{title_sources[ka]}') and {kb} ('{title_sources[kb]}'): zero shared domain terms",
                        f"{ka}<->{kb}",
                    )
                )

    # 2. Compare deck.json title + content against spec titles and core entities
    if deck_title and title_sources:
        deck_title_terms = _extract_domain_terms(deck_title)
        deck_all_terms = _extract_domain_terms(_extract_deck_full_text(deck_data or {}))
        # Compare deck title against the primary spec title
        ref_key = spec_keys[0]
        ref_title = title_sources[ref_key]
        ref_title_terms = _extract_domain_terms(ref_title)
        all_spec_title_terms: set[str] = set()
        for t in title_sources.values():
            all_spec_title_terms.update(_extract_domain_terms(t))

        title_overlap = deck_title_terms & all_spec_title_terms
        entity_overlap = deck_all_terms & spec_entity_terms
        # Entity overlap ratio protects against slightly rephrased deck titles describing the same domain
        entity_ratio = (len(entity_overlap) / len(spec_entity_terms)) if spec_entity_terms else 0.0

        if deck_title_terms and all_spec_title_terms and not title_overlap and entity_ratio < 0.35:
            mismatches += 1
            issues.append(
                Issue(
                    "error",
                    "CROSS-TOPIC-MISMATCH",
                    f"Presentation deck ('{deck_title}') does not match practicum topic {ref_key} ('{ref_title}'): "
                    f"no shared title domain terms (entity overlap={len(entity_overlap)}/{len(spec_entity_terms)})",
                    "deck.json",
                )
            )

    return {
        "status": "FAIL" if mismatches else "PASS",
        "sources": list(title_sources.keys()) + (["deck"] if deck_title else []),
        "mismatches": mismatches,
    }


def _check_entity_relation_sql_coverage(
    *,
    er_data: dict[str, Any] | None,
    rel_data: dict[str, Any] | None,
    sql_inv: SqlInventory | None,
    issues: list[Issue],
) -> dict[str, Any]:
    if sql_inv is None:
        return {"status": "SKIPPED", "reason": "No --sql-dir provided"}
    if sql_inv.status == "MISSING":
        issues.append(Issue("error", "CROSS-SQL-DIR-MISSING", sql_inv.error, "sql_dir"))
        return {"status": "FAIL", "reason": sql_inv.error}
    if sql_inv.status == "EMPTY":
        issues.append(Issue("warning", "CROSS-SQL-EMPTY", sql_inv.error, "sql_dir"))
        return {"status": "INCOMPLETE", "reason": sql_inv.error}
    if sql_inv.status == "INVALID":
        issues.append(Issue("error", "CROSS-SQL-INVALID", sql_inv.error, "sql_dir"))
        return {"status": "FAIL", "reason": sql_inv.error}

    if not rel_data or not isinstance(rel_data.get("relations"), list) or not rel_data["relations"]:
        if er_data is None:
            return {"status": "SKIPPED", "reason": "No relations.json or er_global.json provided"}
        return {"status": "INCOMPLETE", "reason": "relations.json missing or empty; cannot verify ER -> SQL table coverage"}

    rel_tables: dict[str, dict[str, Any]] = {}
    mapped_er_ids: set[str] = set()
    for rel in rel_data["relations"]:
        if not isinstance(rel, dict):
            continue
        rname = str(rel.get("name", "")).strip()
        if not rname:
            continue
        rel_tables[rname.upper()] = rel
        src_er = rel.get("source_er")
        if isinstance(src_er, str) and src_er.strip():
            mapped_er_ids.add(src_er.strip())
        elif isinstance(src_er, list):
            for s in src_er:
                if str(s).strip():
                    mapped_er_ids.add(str(s).strip())

    errors = 0
    # Check ER entities -> relation -> SQL table
    if er_data:
        pages = er_data["pages"] if isinstance(er_data.get("pages"), list) else [er_data]
        er_target = pages[-1] if pages else {}
        for pg in pages:
            if isinstance(pg, dict) and ("全局" in str(pg.get("page_name", "")) or "global" in str(pg.get("title", "")).lower()):
                er_target = pg
                break
        if isinstance(er_target, dict):
            for ent in er_target.get("entities") or []:
                if not isinstance(ent, dict) or not ent.get("id"):
                    continue
                eid = str(ent["id"]).strip()
                ename = str(ent.get("name", "")).strip()
                if eid in mapped_er_ids:
                    continue
                if eid.upper() in rel_tables or (ename and ename.upper() in rel_tables):
                    continue
                errors += 1
                issues.append(
                    Issue(
                        "error",
                        "CROSS-ER-SQL-MISSING",
                        f"ER entity '{eid}' ({ename}) is not mapped to any relation/SQL table",
                        eid,
                    )
                )

    sql_keys = set(sql_inv.tables.keys())
    rel_keys = set(rel_tables.keys())
    for rk in sorted(rel_keys - sql_keys):
        rname = str(rel_tables[rk].get("name", rk))
        errors += 1
        issues.append(
            Issue(
                "error",
                "CROSS-SQL-TABLE-MISSING",
                f"Relation '{rname}' has no matching CREATE TABLE in SQL scripts",
                rname,
            )
        )
    for sk in sorted(sql_keys - rel_keys):
        sname = sql_inv.tables[sk].name
        issues.append(
            Issue(
                "warning",
                "CROSS-SQL-TABLE-EXTRA",
                f"SQL table '{sname}' is not declared in relations.json",
                sname,
            )
        )

    return {
        "status": "FAIL" if errors else "PASS",
        "relations": len(rel_keys),
        "sql_tables": len(sql_keys),
        "matched": len(rel_keys & sql_keys),
    }


def _check_columns_and_constraints(
    *,
    rel_data: dict[str, Any] | None,
    sql_inv: SqlInventory | None,
    issues: list[Issue],
) -> dict[str, Any]:
    if sql_inv is None or sql_inv.status != "READY":
        return {"status": "SKIPPED", "reason": "SQL inventory not available"}
    if not rel_data or not isinstance(rel_data.get("relations"), list) or not rel_data["relations"]:
        return {"status": "SKIPPED", "reason": "relations.json not available"}

    _NOT_NULL_RE = re.compile(r"\bNOT\s+NULL\b|非空", re.IGNORECASE)
    errors = 0
    matched_tables = 0

    for rel in rel_data["relations"]:
        if not isinstance(rel, dict):
            continue
        rname = str(rel.get("name", "")).strip()
        if not rname or rname.upper() not in sql_inv.tables:
            continue
        matched_tables += 1
        sql_tbl = sql_inv.tables[rname.upper()]

        rel_attrs: dict[str, str] = {}
        for attr in rel.get("attributes") or []:
            cname = str(attr.get("name") or attr.get("column") or "").strip() if isinstance(attr, dict) else str(attr).strip()
            if cname:
                rel_attrs[cname.upper()] = cname

        # Columns presence
        for ck in sorted(set(rel_attrs) - set(sql_tbl.columns)):
            errors += 1
            issues.append(
                Issue(
                    "error",
                    "CROSS-SQL-COL-MISSING",
                    f"Relation '{rname}' attribute '{rel_attrs[ck]}' missing from SQL table '{sql_tbl.name}'",
                    f"{rname}.{rel_attrs[ck]}",
                )
            )
        for sk in sorted(set(sql_tbl.columns) - set(rel_attrs)):
            issues.append(
                Issue(
                    "warning",
                    "CROSS-SQL-COL-EXTRA",
                    f"SQL table '{sql_tbl.name}' column '{sql_tbl.columns[sk].name}' is not listed in relation '{rname}'",
                    f"{rname}.{sql_tbl.columns[sk].name}",
                )
            )

        # PK alignment
        rel_pk = [str(c).strip().upper() for c in (rel.get("primary_key") or []) if str(c).strip()]
        if rel_pk and set(rel_pk) != set(sql_tbl.primary_key):
            errors += 1
            issues.append(
                Issue(
                    "error",
                    "CROSS-SQL-PK-MISMATCH",
                    f"Primary key mismatch for '{rname}': relations={rel_pk} vs SQL={sql_tbl.primary_key}",
                    rname,
                )
            )

        # Optional column metadata: base type & NOT NULL alignment
        meta_map = _collect_relation_col_meta(rel)
        for ck, meta in sorted(meta_map.items()):
            if ck not in sql_tbl.columns:
                continue
            scol = sql_tbl.columns[ck]
            # Type check
            raw_rel_type = str(meta.get("type") or "").strip()
            if raw_rel_type:
                rt = _norm_base_type(raw_rel_type)
                st = scol.base_type
                if rt and st and rt != st:
                    compat = (
                        {rt, st} <= {"CHAR", "VARCHAR2", "NVARCHAR2", "NCHAR"}
                        or {rt, st} <= {"DATE", "TIMESTAMP"}
                    )
                    if compat:
                        issues.append(
                            Issue(
                                "warning",
                                "CROSS-SQL-TYPE-MISMATCH",
                                f"Column '{rname}.{scol.name}' type differs slightly: relations={raw_rel_type} vs SQL={scol.raw_type}",
                                f"{rname}.{scol.name}",
                            )
                        )
                    else:
                        errors += 1
                        issues.append(
                            Issue(
                                "error",
                                "CROSS-SQL-TYPE-MISMATCH",
                                f"Column '{rname}.{scol.name}' incompatible type: relations={raw_rel_type} vs SQL={scol.raw_type}",
                                f"{rname}.{scol.name}",
                            )
                        )

            # Nullability check
            cons_raw = meta.get("constraints") or meta.get("constraint") or ""
            cons_str = " ".join(str(x) for x in cons_raw) if isinstance(cons_raw, list) else str(cons_raw)
            rel_not_null = (
                (meta.get("nullable") is False)
                or (meta.get("not_null") is True)
                or bool(_NOT_NULL_RE.search(cons_str))
            )
            rel_explicit_null = meta.get("nullable") is True
            if rel_not_null and not scol.not_null:
                errors += 1
                issues.append(
                    Issue(
                        "error",
                        "CROSS-SQL-NULLABILITY-MISMATCH",
                        f"Column '{rname}.{scol.name}' is marked NOT NULL in relations.json but nullable in SQL",
                        f"{rname}.{scol.name}",
                    )
                )
            elif rel_explicit_null and scol.not_null and not scol.is_pk:
                issues.append(
                    Issue(
                        "warning",
                        "CROSS-SQL-NULLABILITY-MISMATCH",
                        f"Column '{rname}.{scol.name}' is marked nullable in relations.json but NOT NULL in SQL",
                        f"{rname}.{scol.name}",
                    )
                )

    if matched_tables == 0:
        return {"status": "INCOMPLETE", "reason": "No matching tables between relations.json and SQL"}
    return {"status": "FAIL" if errors else "PASS", "matched_tables": matched_tables}


_DECK_COUNT_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("tables", re.compile(r"(\d+)\s*张(?:核心|关系|业务|数据)?表")),
    ("views", re.compile(r"(\d+)\s*个(?:自定义|业务)?视图")),
    ("triggers", re.compile(r"(\d+)\s*个(?:核心|业务)?触发器")),
    ("procedures", re.compile(r"(\d+)\s*个(?:核心|业务)?存储过程")),
    ("functions", re.compile(r"(\d+)\s*个(?:自定义|业务)?函数")),
    ("sequences", re.compile(r"(\d+)\s*个(?:自增)?序列")),
    ("indexes", re.compile(r"(\d+)\s*个(?:辅助|组合|业务)?索引")),
)


def _extract_deck_count_claims(deck: dict[str, Any]) -> list[tuple[str, int, str]]:
    claims: list[tuple[str, int, str]] = []
    seen: set[tuple[str, int]] = set()
    for idx, slide in enumerate(deck.get("slides") or [], start=1):
        if not isinstance(slide, dict):
            continue
        texts: list[str] = []
        for k in ("title", "subtitle", "lead", "caption"):
            if isinstance(slide.get(k), str):
                texts.append(slide[k])
        for lk in ("bullets", "highlights", "achievements", "limitations"):
            for item in slide.get(lk) or []:
                if isinstance(item, dict):
                    for ik in ("lead", "title", "text", "body"):
                        if isinstance(item.get(ik), str):
                            texts.append(item[ik])
                elif isinstance(item, str):
                    texts.append(item)
        blob = " ".join(texts)
        for kind, pat in _DECK_COUNT_PATTERNS:
            for m in pat.finditer(blob):
                val = int(m.group(1))
                if (kind, val) not in seen:
                    seen.add((kind, val))
                    claims.append((kind, val, f"deck.json#slide{idx}"))
    return claims


def _check_claimed_counts_and_objects(
    *,
    deck_data: dict[str, Any] | None,
    facts_data: dict[str, Any] | None,
    sql_inv: SqlInventory | None,
    issues: list[Issue],
) -> dict[str, Any]:
    count_claims: list[tuple[str, int, str]] = []
    named_claims: list[tuple[str, str, str]] = []

    if facts_data:
        counts_obj = facts_data.get("counts")
        if isinstance(counts_obj, dict):
            for kind in ("tables", "views", "procedures", "functions", "triggers", "packages", "sequences", "indexes"):
                v = counts_obj.get(kind)
                if isinstance(v, int) and not isinstance(v, bool):
                    count_claims.append((kind, v, "project_facts.json"))
        objs = facts_data.get("objects")
        if isinstance(objs, dict):
            for kind in ("tables", "views", "procedures", "functions", "triggers", "packages", "sequences", "indexes"):
                lst = objs.get(kind)
                if isinstance(lst, list):
                    for name in lst:
                        if isinstance(name, str) and name.strip():
                            named_claims.append((kind, name.strip(), "project_facts.json"))

    if deck_data:
        count_claims.extend(_extract_deck_count_claims(deck_data))

    if not count_claims and not named_claims:
        return {"status": "SKIPPED", "reason": "No object count or named-object claims found in deck/facts"}

    if sql_inv is None:
        return {"status": "UNKNOWN", "reason": "Claims found but no --sql-dir provided to verify"}
    if sql_inv.status != "READY":
        return {"status": "INCOMPLETE", "reason": f"SQL inventory unavailable ({sql_inv.status})"}

    actual_counts = sql_inv.count_map()
    actual_names = sql_inv.name_map()
    errors = 0

    for kind, claimed, src in count_claims:
        actual = actual_counts.get(kind, 0)
        if claimed != actual:
            errors += 1
            issues.append(
                Issue(
                    "error",
                    "CROSS-COUNT-MISMATCH",
                    f"{src} claims {claimed} {kind}, but SQL defines {actual}",
                    f"{src}:{kind}",
                )
            )

    for kind, name, src in named_claims:
        if name.upper() not in actual_names.get(kind, set()):
            errors += 1
            issues.append(
                Issue(
                    "error",
                    "CROSS-OBJECT-MISSING",
                    f"{src} claims {kind} object '{name}', but it is not defined in SQL scripts",
                    f"{src}:{name}",
                )
            )

    return {
        "status": "FAIL" if errors else "PASS",
        "count_claims_checked": len(count_claims),
        "named_claims_checked": len(named_claims),
        "mismatches": errors,
    }


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------
def _check_dd_sql_column_coverage(
    *,
    dd_data: dict[str, Any] | None,
    sql_inv: SqlInventory | None,
    issues: list[Issue],
) -> dict[str, Any]:
    """Check that physical columns in SQL CREATE TABLE statements are covered by dd.json data_items."""
    if dd_data is None:
        return {"status": "SKIPPED", "reason": "No dd.json provided"}
    if sql_inv is None:
        return {"status": "SKIPPED", "reason": "No --sql-dir provided"}
    if sql_inv.status == "MISSING":
        return {"status": "FAIL", "reason": sql_inv.error}
    if sql_inv.status == "EMPTY":
        return {"status": "INCOMPLETE", "reason": sql_inv.error}
    if sql_inv.status == "INVALID":
        return {"status": "FAIL", "reason": sql_inv.error}

    data_items = dd_data.get("data_items")
    if not isinstance(data_items, list):
        return {"status": "INCOMPLETE", "reason": "dd.json missing data_items list"}

    di_names: set[str] = set()
    di_qual_names: set[str] = set()  # explicit TABLE.COL keys when authored that way
    for row in data_items:
        if not isinstance(row, dict):
            continue
        raw = str(row.get("name", "")).strip()
        if not raw:
            continue
        up = raw.upper()
        di_names.add(up)
        if "." in up:
            di_qual_names.add(up)
            di_names.add(up.split(".")[-1].strip())
        m = re.match(r"^([A-Za-z][A-Za-z0-9_$#]*)", raw)
        if m:
            di_names.add(m.group(1).upper())

    total_cols = 0
    missing_cols: list[str] = []
    for tkey in sorted(sql_inv.tables):
        tbl = sql_inv.tables[tkey]
        for ckey in sorted(tbl.columns):
            total_cols += 1
            col = tbl.columns[ckey]
            qual = f"{tkey}.{ckey}"
            if ckey not in di_names and qual not in di_qual_names:
                label = f"{tbl.name}.{col.name}"
                missing_cols.append(label)
                issues.append(
                    Issue(
                        "error",
                        "CROSS-DD-SQL-MISSING-COL",
                        f"SQL physical column '{label}' is missing from dd.json data_items",
                        label,
                    )
                )

    return {
        "status": "FAIL" if missing_cols else "PASS",
        "sql_columns": total_cols,
        "covered_columns": total_cols - len(missing_cols),
        "missing_count": len(missing_cols),
    }


def check_cross_consistency(
    *,
    practicum_path: Path | None = None,
    dfd: DfdSummary | None = None,
    dd_path: Path | None = None,
    er_path: Path | None = None,
    relations_path: Path | None = None,
    sql_dir: Path | None = None,
    deck_path: Path | None = None,
    facts_path: Path | None = None,
) -> CrossSummary:
    summary = CrossSummary()

    def _load_opt(p: Path | None, code: str) -> dict[str, Any] | None:
        if p is None:
            return None
        res = load_json_strict(p)
        if res.status == "MISSING":
            summary.issues.append(Issue("error", code, res.format_error(), str(p.name)))
            return None
        if res.status in ("EMPTY", "INVALID"):
            summary.issues.append(Issue("error", code, res.format_error(), str(p.name)))
            return None
        if not isinstance(res.data, dict):
            summary.issues.append(Issue("error", code, f"{p.name} must be a JSON object", str(p.name)))
            return None
        return res.data

    practicum_data = _load_opt(practicum_path, "CROSS-PRACTICUM-INVALID")
    dd_data = _load_opt(dd_path, "DD-JSON-INVALID")
    er_data = _load_opt(er_path, "ER-JSON-INVALID")
    rel_data = _load_opt(relations_path, "REL-JSON-INVALID")
    deck_data = _load_opt(deck_path, "CROSS-DECK-INVALID")
    facts_data = _load_opt(facts_path, "CROSS-FACTS-INVALID")

    sql_inv = scan_sql_dir(sql_dir) if sql_dir is not None else None
    summary.sql_inventory = sql_inv

    summary.checks["topic_consistency"] = _check_topic_consistency(
        practicum_data=practicum_data,
        dfd=dfd,
        er_data=er_data,
        rel_data=rel_data,
        deck_data=deck_data,
        facts_data=facts_data,
        issues=summary.issues,
    )
    summary.checks["entity_relation_sql_coverage"] = _check_entity_relation_sql_coverage(
        er_data=er_data,
        rel_data=rel_data,
        sql_inv=sql_inv,
        issues=summary.issues,
    )
    summary.checks["columns_and_constraints_ssot"] = _check_columns_and_constraints(
        rel_data=rel_data,
        sql_inv=sql_inv,
        issues=summary.issues,
    )
    summary.checks["dd_sql_column_coverage"] = _check_dd_sql_column_coverage(
        dd_data=dd_data,
        sql_inv=sql_inv,
        issues=summary.issues,
    )
    summary.checks["claimed_counts_and_objects"] = _check_claimed_counts_and_objects(
        deck_data=deck_data,
        facts_data=facts_data,
        sql_inv=sql_inv,
        issues=summary.issues,
    )

    return summary
