#!/usr/bin/env python3
"""Zero-dependency static validator for NWAFU Oracle 19c + PL/SQL Developer SQL scripts.

Checks:
  1. Dialect redlines (ERROR/WARNING): flags MySQL/PostgreSQL syntax forbidden in Oracle 19c.
  2. PL/SQL Developer execution hygiene: standalone '/' after PL/SQL blocks/units,
     COMMIT after INSERT scripts, unescaped '&' substitution vars (when SET DEFINE OFF absent),
     forbidden COMMIT/ROLLBACK/SAVEPOINT and direct DDL inside triggers.
  3. Oracle ORA-04091 mutating-table warning for FOR EACH ROW triggers querying/modifying
     their own base table.
  4. Practicum completeness & row counts: tables, constraints, indexes, views, procedures,
     functions, triggers, packages, and INSERT/INSERT ALL row counts (default 10-20 rows/table).

Usage:
  python3 scripts/oracle/validate_oracle_sql.py sql_dir/
  python3 scripts/oracle/validate_oracle_sql.py 01_schema.sql 02_data.sql --json --strict
"""

from __future__ import annotations

import argparse
import codecs
import json
import re
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Iterable

_SCRIPTS_DIR = Path(__file__).resolve().parent.parent
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

from core.course_config import load_course_config
from core.io_utils import ensure_utf8_stdio

IDENT_PART = r'(?:"[A-Za-z0-9_$# ]+"|[A-Za-z][A-Za-z0-9_$#]*)'
QUAL_IDENT = rf'(?:({IDENT_PART})\.)?({IDENT_PART})'

REQUIRED_CATEGORIES = (
    "tables",
    "constraints",
    "indexes",
    "views",
    "procedures",
    "triggers",
)

DUMMY_LITERALS = {
    "张三",
    "李四",
    "王五",
    "赵六",
    "测试",
    "测试数据",
    "test",
    "test1",
    "test2",
    "user1",
    "user2",
    "abc",
    "aaa",
    "xxx",
    "demo",
}

RE_TOKEN = re.compile(r'"[^"]*"|[A-Za-z_][A-Za-z0-9_$#]*|[0-9]+|[:;().,/]|[^\s\w]')
RE_CJK = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")
RE_ENCODING_NOTE = re.compile(
    r"\bNLS_LANG\s*=",
    flags=re.IGNORECASE,
)
RE_DATE_LIKE_LITERAL = re.compile(
    r"^\d{4}[-/]\d{2}[-/]\d{2}(?:[ T]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?)?$"
)
RE_NUMERIC_LITERAL = re.compile(r"^[+-]?\d+(?:\.\d+)?$")
MAX_UFFFD_SAMPLES = 3

VALID_ENCODING_MODES = ("auto", "utf8", "utf8-bom", "gbk", "both")

VALID_RULE_CATEGORIES = (
    "ORACLE_ERROR",
    "COURSE_REQUIREMENT",
    "PORTABILITY_WARNING",
    "STYLE_SUGGESTION",
)

RULE_CATEGORIES: dict[str, str] = {
    # Encoding & Windows portability
    "ORC-E01": "ORACLE_ERROR",
    "ORC-E02": "PORTABILITY_WARNING",
    "ORC-E03": "PORTABILITY_WARNING",
    "ORC-E04": "PORTABILITY_WARNING",
    # Dialect / SQL semantics
    "ORC-D01": "ORACLE_ERROR",
    "ORC-D02": "ORACLE_ERROR",
    "ORC-D03": "ORACLE_ERROR",
    "ORC-D04": "ORACLE_ERROR",
    "ORC-D05": "ORACLE_ERROR",
    "ORC-D06": "ORACLE_ERROR",
    "ORC-D07": "ORACLE_ERROR",
    "ORC-D08": "ORACLE_ERROR",
    "ORC-D09": "ORACLE_ERROR",
    "ORC-D10": "ORACLE_ERROR",
    "ORC-D11": "ORACLE_ERROR",
    "ORC-D12": "COURSE_REQUIREMENT",
    "ORC-D13": "STYLE_SUGGESTION",
    "ORC-D14": "ORACLE_ERROR",
    "ORC-D15": "ORACLE_ERROR",
    "ORC-D16": "PORTABILITY_WARNING",
    "ORC-D17": "ORACLE_ERROR",
    # Execution hygiene / triggers
    "ORC-H01": "ORACLE_ERROR",
    "ORC-H02": "ORACLE_ERROR",
    "ORC-H03": "COURSE_REQUIREMENT",
    "ORC-H04": "PORTABILITY_WARNING",
    "ORC-H05": "ORACLE_ERROR",
    "ORC-H06": "ORACLE_ERROR",
    "ORC-H07": "ORACLE_ERROR",
    # Mutating table
    "ORC-M01": "ORACLE_ERROR",
    # Views
    "ORC-V01": "ORACLE_ERROR",
    "ORC-V02": "STYLE_SUGGESTION",
    # Cross-statement integrity & ordering
    "ORC-I01": "ORACLE_ERROR",
    "ORC-I02": "ORACLE_ERROR",
    "ORC-I03": "ORACLE_ERROR",
    "ORC-I04": "ORACLE_ERROR",
    "ORC-ORD01": "ORACLE_ERROR",
    # Course completeness
    "ORC-C01": "COURSE_REQUIREMENT",
    "ORC-C02": "COURSE_REQUIREMENT",
    "ORC-C03": "COURSE_REQUIREMENT",
    # Quality & style
    "ORC-Q01": "COURSE_REQUIREMENT",
    "ORC-Q02": "STYLE_SUGGESTION",
    "ORC-Q03": "STYLE_SUGGESTION",
    "ORC-Q04": "ORACLE_ERROR",
    "ORC-Q05": "STYLE_SUGGESTION",
    # relations.json cross-check
    "ORC-R01": "COURSE_REQUIREMENT",
    "ORC-R02": "COURSE_REQUIREMENT",
}


def _normalize_expected_encoding(enc: str | None) -> str | None:
    if not enc:
        return None
    low = enc.strip().lower().replace("_", "-")
    if low in ("utf8", "utf-8", "al32utf8"):
        return "utf-8"
    if low in ("utf8-bom", "utf-8-bom", "utf-8-sig"):
        return "utf-8-bom"
    if low in ("gbk", "zhs16gbk", "cp936"):
        return "gbk"
    if low == "ascii":
        return "ascii"
    return None


def read_sql_file(path: Path, expected_encoding: str | None = None) -> tuple[str, str, list[Issue]]:
    """Read a SQL file cleanly supporting pure ASCII, UTF-8, UTF-8-BOM, and GBK.

    When expected_encoding is provided ("utf-8", "utf-8-bom", "gbk", or "ascii"),
    decoding strictly uses that encoding (pure ASCII is always accepted as compatible
    with both UTF-8 and GBK).

    Returns:
      (decoded_text, encoding_label, issues)
      encoding_label is one of: "ascii", "utf-8", "utf-8-bom", "gbk", "invalid".
    """
    fname = str(path)
    raw = path.read_bytes()
    issues: list[Issue] = []
    exp = _normalize_expected_encoding(expected_encoding)
    has_bom = raw.startswith(codecs.BOM_UTF8)
    is_pure_ascii = not has_bom and all(b < 128 for b in raw)

    if is_pure_ascii:
        text = raw.decode("ascii", errors="strict")
        encoding = "ascii"
    elif exp == "gbk":
        if has_bom:
            text = raw.decode("utf-8-sig", errors="replace")
            encoding = "invalid"
            issues.append(
                Issue(
                    severity="ERROR",
                    code="ORC-E01",
                    file=fname,
                    line=1,
                    message="File has UTF-8 BOM but GBK encoding was expected.",
                    hint="Repackage with `package_sql.py --encoding gbk` or pass `--encoding auto`.",
                )
            )
        else:
            try:
                text = raw.decode("gbk", errors="strict")
                encoding = "gbk"
            except UnicodeDecodeError as exc:
                text = raw.decode("gbk", errors="replace")
                encoding = "invalid"
                line_no = raw[: exc.start].count(b"\n") + 1
                issues.append(
                    Issue(
                        severity="ERROR",
                        code="ORC-E01",
                        file=fname,
                        line=line_no,
                        message=f"File contains invalid GBK byte sequence at byte offset {exc.start}.",
                        hint="Re-save cleanly as GBK (ZHS16GBK) or regenerate via `package_sql.py --encoding gbk`.",
                    )
                )
    elif exp in ("utf-8", "utf-8-bom"):
        decode_codec = "utf-8-sig" if has_bom else "utf-8"
        if exp == "utf-8-bom" and not has_bom:
            try:
                text = raw.decode("utf-8", errors="strict")
                encoding = "utf-8"
            except UnicodeDecodeError as exc:
                text = raw.decode("utf-8", errors="replace")
                encoding = "invalid"
                line_no = raw[: exc.start].count(b"\n") + 1
                issues.append(
                    Issue(
                        severity="ERROR",
                        code="ORC-E01",
                        file=fname,
                        line=line_no,
                        message=f"File contains invalid UTF-8 byte sequence at byte offset {exc.start}.",
                        hint="Re-save cleanly as UTF-8 or regenerate via `package_sql.py --encoding utf8-bom`.",
                    )
                )
        else:
            try:
                text = raw.decode(decode_codec, errors="strict")
                encoding = "utf-8-bom" if has_bom else "utf-8"
            except UnicodeDecodeError as exc:
                text = raw.decode(decode_codec, errors="replace")
                encoding = "invalid"
                line_no = raw[: exc.start].count(b"\n") + 1
                issues.append(
                    Issue(
                        severity="ERROR",
                        code="ORC-E01",
                        file=fname,
                        line=line_no,
                        message=f"File contains invalid UTF-8 byte sequence at byte offset {exc.start}.",
                        hint="Re-save cleanly as UTF-8 (or regenerate via `package_sql.py --encoding utf8|gbk|both`).",
                    )
                )
    elif has_bom:
        try:
            text = raw.decode("utf-8-sig", errors="strict")
            encoding = "utf-8-bom"
        except UnicodeDecodeError as exc:
            text = raw.decode("utf-8-sig", errors="replace")
            encoding = "invalid"
            line_no = raw[: exc.start].count(b"\n") + 1
            issues.append(
                Issue(
                    severity="ERROR",
                    code="ORC-E01",
                    file=fname,
                    line=line_no,
                    message=f"File has UTF-8 BOM but contains invalid UTF-8 byte sequence at byte offset {exc.start}.",
                    hint="Re-save the script cleanly as UTF-8 (or regenerate via package_sql.py --encoding utf8|gbk|both).",
                )
            )
    else:
        try:
            text = raw.decode("utf-8", errors="strict")
            encoding = "utf-8"
        except UnicodeDecodeError:
            try:
                text = raw.decode("gbk", errors="strict")
                encoding = "gbk"
            except UnicodeDecodeError as exc:
                text = raw.decode("utf-8", errors="replace")
                encoding = "invalid"
                line_no = raw[: exc.start].count(b"\n") + 1
                issues.append(
                    Issue(
                        severity="ERROR",
                        code="ORC-E01",
                        file=fname,
                        line=line_no,
                        message=f"File contains invalid byte sequence (neither valid UTF-8 nor valid GBK) at byte offset {exc.start}.",
                        hint="Re-save the script cleanly as UTF-8 or GBK; avoid partial encoding conversion or binary garbage.",
                    )
                )

    # Check for U+FFFD replacement characters already persisted in the file.
    # Skip when encoding == "invalid" because fallback replace-decoding of a
    # corrupt GBK file otherwise floods hundreds of bogus U+FFFD errors.
    if encoding != "invalid" and "\ufffd" in text:
        found = 0
        extra = 0
        last_line = 1
        for line_no, line in enumerate(text.splitlines(), start=1):
            if "\ufffd" in line:
                found += 1
                last_line = line_no
                if found <= MAX_UFFFD_SAMPLES:
                    col = line.index("\ufffd") + 1
                    issues.append(
                        Issue(
                            severity="ERROR",
                            code="ORC-E01",
                            file=fname,
                            line=line_no,
                            message=f"Garbled replacement character U+FFFD detected at column {col}.",
                            hint="Restore the original Chinese text from a clean source and repackage with matching NLS_LANG (AL32UTF8 or ZHS16GBK).",
                        )
                    )
                else:
                    extra += 1
        if extra > 0:
            issues.append(
                Issue(
                    severity="ERROR",
                    code="ORC-E01",
                    file=fname,
                    line=last_line,
                    message=f"Garbled replacement character U+FFFD also detected on {extra} additional line(s) (truncated at {MAX_UFFFD_SAMPLES} samples).",
                    hint="Restore the original Chinese text from a clean source and repackage with matching NLS_LANG (AL32UTF8 or ZHS16GBK).",
                )
            )

    return text, encoding, issues


@dataclass
class Issue:
    severity: str  # "ERROR" | "WARNING"
    code: str
    file: str
    line: int
    message: str
    hint: str = ""
    category: str = ""

    def __post_init__(self) -> None:
        if not self.category:
            cat = RULE_CATEGORIES.get(self.code)
            if cat is None:
                raise ValueError(f"Unmapped validation rule code '{self.code}' in RULE_CATEGORIES.")
            self.category = cat
        elif self.category not in VALID_RULE_CATEGORIES:
            raise ValueError(
                f"Invalid rule category '{self.category}' for {self.code}; expected one of {VALID_RULE_CATEGORIES}."
            )


@dataclass
class SqlUnit:
    kind: str  # "PLSQL_DDL" | "ANON_BLOCK" | "SQL_STMT"
    object_type: str  # e.g., "PROCEDURE", "TRIGGER", "PACKAGE", "PACKAGE BODY", "FUNCTION", ""
    name: str
    start_line: int
    end_line: int
    header_text: str
    body_text: str
    full_text: str
    masked_text: str
    raw_no_comments: str
    has_slash_after: bool = False
    slash_line: int | None = None


@dataclass
class ColumnDef:
    name: str
    raw_name: str
    data_type: str
    length: int | None = None
    length_unit: str = "BYTE"
    is_identity: bool = False


@dataclass
class ForeignKeyDef:
    columns: list[str]
    ref_table: str
    ref_columns: list[str]
    file: str
    line: int
    constraint_name: str = ""


@dataclass
class TableSchema:
    name: str
    file: str
    line: int
    declared: bool = True
    columns: dict[str, ColumnDef] = field(default_factory=dict)
    column_order: list[str] = field(default_factory=list)
    primary_key: list[str] = field(default_factory=list)
    unique_keys: list[list[str]] = field(default_factory=list)
    foreign_keys: list[ForeignKeyDef] = field(default_factory=list)
    check_constraints: list[tuple[str, int, str]] = field(default_factory=list)
    pk_name: str = ""
    uk_names: dict[tuple[str, ...], str] = field(default_factory=dict)


@dataclass
class IndexDef:
    name: str
    table: str
    columns: list[str]
    unique: bool
    file: str
    line: int
    has_expression: bool = False


@dataclass
class InsertRow:
    table: str
    columns: list[str] | None
    values: list[str]
    file: str
    line: int
    seq: int


@dataclass
class BundleSummary:
    files: list[str] = field(default_factory=list)
    tables: list[str] = field(default_factory=list)
    constraints: dict[str, int] = field(
        default_factory=lambda: {
            "PRIMARY KEY": 0,
            "FOREIGN KEY": 0,
            "CHECK": 0,
            "NOT NULL": 0,
            "UNIQUE": 0,
        }
    )
    indexes: list[str] = field(default_factory=list)
    views: list[str] = field(default_factory=list)
    procedures: list[str] = field(default_factory=list)
    functions: list[str] = field(default_factory=list)
    triggers: list[str] = field(default_factory=list)
    packages: list[str] = field(default_factory=list)
    row_counts: dict[str, int] = field(default_factory=dict)
    tables_with_pk: set[str] = field(default_factory=set)
    select_inserts: dict[str, int] = field(default_factory=dict)
    encodings: dict[str, str] = field(default_factory=dict)
    has_cjk: bool = False
    has_encoding_note: bool = False
    schemas: dict[str, TableSchema] = field(default_factory=dict)
    index_defs: list[IndexDef] = field(default_factory=list)
    insert_rows: list[InsertRow] = field(default_factory=list)
    next_insert_seq: int = 0
    comment_count: int = 0
    sequences: list[str] = field(default_factory=list)
    plsql_units: list[tuple[str, int, str, str, str]] = field(default_factory=list)


def _norm_ident(raw: str) -> str:
    s = raw.strip()
    if s.startswith('"') and s.endswith('"') and len(s) >= 2:
        return s[1:-1].upper()
    return s.upper()


def _line_of(text: str, pos: int) -> int:
    return text.count("\n", 0, pos) + 1


def _scan_sql(text: str) -> tuple[str, str, list[tuple[int, int, str]]]:
    """Scan SQL text preserving line numbers and character offsets.

    Returns:
      masked: comments and single-quoted string literal interiors replaced with spaces.
      raw_no_comments: comments replaced with spaces, string literals intact.
      string_literals: list of (start, end, inner_value) for single-quoted literals.
    """
    n = len(text)
    masked = list(text)
    raw_nc = list(text)
    string_literals: list[tuple[int, int, str]] = []
    i = 0

    while i < n:
        ch = text[i]
        nxt = text[i + 1] if i + 1 < n else ""

        # Line comment: -- ... \n
        if ch == "-" and nxt == "-":
            while i < n and text[i] != "\n":
                masked[i] = " "
                raw_nc[i] = " "
                i += 1
            continue

        # Block comment: /* ... */
        if ch == "/" and nxt == "*":
            masked[i] = " "
            masked[i + 1] = " "
            raw_nc[i] = " "
            raw_nc[i + 1] = " "
            i += 2
            while i < n:
                if text[i] == "*" and i + 1 < n and text[i + 1] == "/":
                    masked[i] = " "
                    masked[i + 1] = " "
                    raw_nc[i] = " "
                    raw_nc[i + 1] = " "
                    i += 2
                    break
                if text[i] != "\n":
                    masked[i] = " "
                    raw_nc[i] = " "
                i += 1
            continue

        # Oracle alternative quoting: q'[...]'
        if ch in ("q", "Q") and nxt == "'" and i + 2 < n:
            opener = text[i + 2]
            closer = {"[": "]", "(": ")", "{": "}", "<": ">"}.get(opener, opener)
            start = i
            j = i + 3
            while j < n:
                if text[j] == closer and j + 1 < n and text[j + 1] == "'":
                    end = j + 2
                    for k in range(start + 3, j):
                        if masked[k] != "\n":
                            masked[k] = " "
                    string_literals.append((start, end, text[start + 3 : j]))
                    i = end
                    break
                j += 1
            else:
                i += 1
            continue

        # Standard single-quoted string literal
        if ch == "'":
            start = i
            i += 1
            buf: list[str] = []
            while i < n:
                if text[i] == "'":
                    if i + 1 < n and text[i + 1] == "'":
                        buf.append("'")
                        if masked[i] != "\n":
                            masked[i] = " "
                        if masked[i + 1] != "\n":
                            masked[i + 1] = " "
                        i += 2
                        continue
                    end = i + 1
                    string_literals.append((start, end, "".join(buf)))
                    i = end
                    break
                buf.append(text[i])
                if masked[i] != "\n":
                    masked[i] = " "
                i += 1
            continue

        # Double-quoted identifier (skip contents for string scanning)
        if ch == '"':
            i += 1
            while i < n and text[i] != '"':
                i += 1
            if i < n:
                i += 1
            continue

        i += 1

    return "".join(masked), "".join(raw_nc), string_literals


def _split_top_level_commas(text: str) -> list[str]:
    """Split text on commas at parenthesis depth 0, respecting SQL quotes."""
    parts: list[str] = []
    depth = 0
    start = 0
    n = len(text)
    i = 0
    while i < n:
        ch = text[i]
        nxt = text[i + 1] if i + 1 < n else ""
        if ch in ("q", "Q") and nxt == "'" and i + 2 < n:
            opener = text[i + 2]
            closer = {"[": "]", "(": ")", "{": "}", "<": ">"}.get(opener, opener)
            j = i + 3
            while j < n:
                if text[j] == closer and j + 1 < n and text[j + 1] == "'":
                    i = j + 2
                    break
                j += 1
            else:
                i += 1
            continue
        if ch == "'":
            i += 1
            while i < n:
                if text[i] == "'":
                    if i + 1 < n and text[i + 1] == "'":
                        i += 2
                        continue
                    i += 1
                    break
                i += 1
            continue
        if ch == '"':
            i += 1
            while i < n and text[i] != '"':
                i += 1
            i += 1
            continue
        if ch == "(":
            depth += 1
        elif ch == ")" and depth > 0:
            depth -= 1
        elif ch == "," and depth == 0:
            parts.append(text[start:i])
            start = i + 1
        i += 1
    parts.append(text[start:])
    return parts


def _extract_matching_paren(text: str, open_idx: int) -> int:
    """Return index of matching ')' for '(' at open_idx, respecting SQL quotes, or -1."""
    depth = 0
    n = len(text)
    i = open_idx
    while i < n:
        ch = text[i]
        nxt = text[i + 1] if i + 1 < n else ""
        if ch in ("q", "Q") and nxt == "'" and i + 2 < n:
            opener = text[i + 2]
            closer = {"[": "]", "(": ")", "{": "}", "<": ">"}.get(opener, opener)
            j = i + 3
            while j < n:
                if text[j] == closer and j + 1 < n and text[j + 1] == "'":
                    i = j + 2
                    break
                j += 1
            else:
                i += 1
            continue
        if ch == "'":
            i += 1
            while i < n:
                if text[i] == "'":
                    if i + 1 < n and text[i + 1] == "'":
                        i += 2
                        continue
                    i += 1
                    break
                i += 1
            continue
        if ch == '"':
            i += 1
            while i < n and text[i] != '"':
                i += 1
            i += 1
            continue
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return -1


def _extract_string_literal(expr: str) -> str | None:
    """If expr is a single SQL string literal ('...' or q'[...]'), return its unescaped value."""
    s = expr.strip()
    n = len(s)
    if n < 2:
        return None
    if s[0] in ("q", "Q") and s[1] == "'" and n >= 5:
        opener = s[2]
        closer = {"[": "]", "(": ")", "{": "}", "<": ">"}.get(opener, opener)
        if s[-2] == closer and s[-1] == "'":
            return s[3:-2]
        return None
    if s[0] == "'":
        i = 1
        buf: list[str] = []
        while i < n:
            if s[i] == "'":
                if i + 1 < n and s[i + 1] == "'":
                    buf.append("'")
                    i += 2
                    continue
                if i == n - 1:
                    return "".join(buf)
                return None
            buf.append(s[i])
            i += 1
    return None


def _parse_ident_list(raw: str) -> list[str]:
    cols: list[str] = []
    for part in _split_top_level_commas(raw):
        tok = part.strip()
        if not tok:
            continue
        cols.append(_norm_ident(tok))
    return cols


def _is_null_literal(expr: str) -> bool:
    return expr.strip().upper() == "NULL"


def _parse_literal_key_value(expr: str) -> tuple[str, str] | None:
    """Return a hashable canonical tuple for pure string/numeric literals, else None."""
    s = _extract_string_literal(expr)
    if s is not None:
        return ("STR", s)
    t = expr.strip()
    if RE_NUMERIC_LITERAL.match(t):
        if "." in t:
            int_part, frac_part = t.split(".", 1)
            frac_part = frac_part.rstrip("0")
            sign = "-" if int_part.startswith("-") else ""
            digits = int_part.lstrip("+-").lstrip("0") or "0"
            canon = f"{sign}{digits}.{frac_part}" if frac_part else f"{sign}{digits}"
        else:
            sign = "-" if t.startswith("-") else ""
            digits = t.lstrip("+-").lstrip("0") or "0"
            canon = f"{sign}{digits}"
        if canon == "-0":
            canon = "0"
        return ("NUM", canon)
    return None


def _has_standalone_slash_after(raw_no_comments: str, pos: int) -> tuple[bool, int | None]:
    """Check whether the next non-blank, non-comment line after pos is a standalone '/'."""
    n = len(raw_no_comments)
    line_start = pos
    # Advance to the end of the current line first (trailing spaces/comments allowed).
    nl = raw_no_comments.find("\n", pos)
    if nl == -1:
        return False, None
    rest_same_line = raw_no_comments[pos:nl].strip()
    if rest_same_line == "/":
        # SQL*Plus requires '/' on its own line; inline trailing '/' is invalid.
        return False, None
    line_start = nl + 1

    while line_start < n:
        nl = raw_no_comments.find("\n", line_start)
        if nl == -1:
            nl = n
        stripped = raw_no_comments[line_start:nl].strip()
        if stripped:
            if stripped == "/":
                return True, _line_of(raw_no_comments, line_start)
            return False, None
        line_start = nl + 1
    return False, None


def _tokenize_with_pos(text: str) -> list[tuple[str, int]]:
    return [(m.group(0), m.start()) for m in RE_TOKEN.finditer(text)]


def _parse_units(text: str, masked: str, raw_nc: str) -> list[SqlUnit]:
    """Split a SQL script into SQL statements, PL/SQL DDL units, and anonymous blocks."""
    units: list[SqlUnit] = []
    tokens = _tokenize_with_pos(masked)
    n = len(tokens)
    idx = 0

    def _upper(i: int) -> str:
        return tokens[i][0].upper() if 0 <= i < n else ""

    while idx < n:
        tok, pos = tokens[idx]
        up = tok.upper()

        # Skip standalone '/' or ';' separators between statements
        if tok in ("/", ";"):
            idx += 1
            continue

        # Detect CREATE [OR REPLACE] [EDITIONABLE|NONEDITIONABLE] PROCEDURE|FUNCTION|TRIGGER|PACKAGE [BODY]
        if up == "CREATE":
            j = idx + 1
            if _upper(j) == "OR" and _upper(j + 1) == "REPLACE":
                j += 2
            if _upper(j) in ("EDITIONABLE", "NONEDITIONABLE"):
                j += 1
            if _upper(j) in ("PROCEDURE", "FUNCTION", "TRIGGER", "PACKAGE"):
                obj_type = _upper(j)
                k = j + 1
                if obj_type == "PACKAGE" and _upper(k) == "BODY":
                    obj_type = "PACKAGE BODY"
                    k += 1
                # Parse optional schema.name
                if k + 2 < n and tokens[k + 1][0] == ".":
                    name = _norm_ident(tokens[k + 2][0])
                    name_end_pos = tokens[k + 2][1] + len(tokens[k + 2][0])
                    k += 3
                elif k < n:
                    name = _norm_ident(tokens[k][0])
                    name_end_pos = tokens[k][1] + len(tokens[k][0])
                    k += 1
                else:
                    name = "<UNKNOWN>"
                    name_end_pos = pos

                # Scan until the matching END [name]; for this PL/SQL unit
                begin_pos = None
                end_pos = len(masked)
                end_idx = n
                block_depth = 0
                case_depth = 0
                is_package_spec = obj_type == "PACKAGE"
                is_compound_trigger = False
                seen_as_is = False
                paren_depth = 0
                in_sql_select_case = False

                m = k
                while m < n:
                    t = _upper(m)
                    if t == "(":
                        paren_depth += 1
                    elif t == ")" and paren_depth > 0:
                        paren_depth -= 1
                    elif t == "COMPOUND" and _upper(m + 1) == "TRIGGER" and obj_type == "TRIGGER":
                        is_compound_trigger = True
                        block_depth = 1
                    elif t in ("IS", "AS") and paren_depth == 0 and not seen_as_is:
                        seen_as_is = True
                        if is_package_spec:
                            block_depth = 1
                    elif t == "BEGIN" and paren_depth == 0:
                        if begin_pos is None:
                            begin_pos = tokens[m][1]
                        block_depth += 1
                    elif t == "CASE" and _upper(m - 1) != "END":
                        case_depth += 1
                    elif t == "END":
                        nxt_t = _upper(m + 1)
                        if nxt_t in ("IF", "LOOP"):
                            m += 2
                            continue
                        if nxt_t == "CASE":
                            if case_depth > 0:
                                case_depth -= 1
                            m += 2
                            continue
                        if is_compound_trigger and nxt_t in ("BEFORE", "AFTER") and _upper(m + 2) in ("STATEMENT", "EACH"):
                            if block_depth > 1:
                                block_depth -= 1
                            m += 2
                            continue
                        # Could be closing a SQL CASE expression (no 'END CASE')
                        # Look ahead past optional alias/punctuation
                        if case_depth > 0 and nxt_t not in (";",):
                            if nxt_t in (")", ",", "FROM", "WHERE", "WHEN", "THEN", "ELSE", "AS", "AND", "OR", "ORDER", "GROUP", "HAVING", "INTO", "UNION", "||", "+", "-", "*", "/", "=", "<", ">"):
                                case_depth -= 1
                                m += 1
                                continue
                            # Case alias followed by comma/FROM/)/etc.
                            nxt2 = _upper(m + 2)
                            if nxt2 in (",", "FROM", ")", "INTO"):
                                case_depth -= 1
                                m += 2
                                continue

                        # Check if this END closes a BEGIN block or package spec
                        if block_depth > 0:
                            block_depth -= 1
                        if block_depth == 0 and (seen_as_is or begin_pos is not None or is_compound_trigger):
                            # Consume optional unit name and semicolon
                            sem = m + 1
                            while sem < n and tokens[sem][0] not in (";", "/"):
                                sem += 1
                            if sem < n and tokens[sem][0] == ";":
                                end_pos = tokens[sem][1] + 1
                                end_idx = sem + 1
                            else:
                                end_pos = tokens[min(sem, n - 1)][1]
                                end_idx = sem
                            break
                    elif t == "/" and tokens[m][1] > name_end_pos:
                        # Line-start slash terminates unit if END was missing/malformed
                        line_start = masked.rfind("\n", 0, tokens[m][1]) + 1
                        if masked[line_start : tokens[m][1]].strip() == "":
                            end_pos = tokens[m][1]
                            end_idx = m
                            break
                    m += 1

                # Handle edge case: package spec without BEGIN where block_depth stayed > 0
                header_end = begin_pos if begin_pos is not None else end_pos
                body_start = begin_pos if begin_pos is not None else name_end_pos
                has_slash, slash_line = _has_standalone_slash_after(raw_nc, end_pos)
                units.append(
                    SqlUnit(
                        kind="PLSQL_DDL",
                        object_type=obj_type,
                        name=name,
                        start_line=_line_of(text, pos),
                        end_line=_line_of(text, max(pos, end_pos - 1)),
                        header_text=masked[pos:header_end],
                        body_text=masked[body_start:end_pos],
                        full_text=text[pos:end_pos],
                        masked_text=masked[pos:end_pos],
                        raw_no_comments=raw_nc[pos:end_pos],
                        has_slash_after=has_slash,
                        slash_line=slash_line,
                    )
                )
                idx = end_idx
                continue

        # Detect anonymous PL/SQL block: DECLARE ... BEGIN ... END; or top-level BEGIN ... END;
        if up in ("DECLARE", "BEGIN"):
            begin_pos = pos if up == "BEGIN" else None
            block_depth = 1 if up == "BEGIN" else 0
            case_depth = 0
            paren_depth = 0
            end_pos = len(masked)
            end_idx = n
            m = idx + 1
            while m < n:
                t = _upper(m)
                if t == "(":
                    paren_depth += 1
                elif t == ")" and paren_depth > 0:
                    paren_depth -= 1
                elif t == "BEGIN" and paren_depth == 0:
                    if begin_pos is None:
                        begin_pos = tokens[m][1]
                    block_depth += 1
                elif t == "CASE" and _upper(m - 1) != "END":
                    case_depth += 1
                elif t == "END":
                    nxt_t = _upper(m + 1)
                    if nxt_t in ("IF", "LOOP"):
                        m += 2
                        continue
                    if nxt_t == "CASE":
                        if case_depth > 0:
                            case_depth -= 1
                        m += 2
                        continue
                    if case_depth > 0 and nxt_t not in (";",):
                        if nxt_t in (")", ",", "FROM", "WHERE", "WHEN", "THEN", "ELSE", "AS", "AND", "OR", "ORDER", "GROUP", "HAVING", "INTO", "UNION", "||", "+", "-", "*", "/", "=", "<", ">"):
                            case_depth -= 1
                            m += 1
                            continue
                        if _upper(m + 2) in (",", "FROM", ")", "INTO"):
                            case_depth -= 1
                            m += 2
                            continue
                    if block_depth > 0:
                        block_depth -= 1
                    if block_depth == 0 and begin_pos is not None:
                        sem = m + 1
                        while sem < n and tokens[sem][0] not in (";", "/"):
                            sem += 1
                        if sem < n and tokens[sem][0] == ";":
                            end_pos = tokens[sem][1] + 1
                            end_idx = sem + 1
                        else:
                            end_pos = tokens[min(sem, n - 1)][1]
                            end_idx = sem
                        break
                elif t == "/":
                    line_start = masked.rfind("\n", 0, tokens[m][1]) + 1
                    if masked[line_start : tokens[m][1]].strip() == "":
                        end_pos = tokens[m][1]
                        end_idx = m
                        break
                m += 1

            has_slash, slash_line = _has_standalone_slash_after(raw_nc, end_pos)
            units.append(
                SqlUnit(
                    kind="ANON_BLOCK",
                    object_type="ANONYMOUS",
                    name="",
                    start_line=_line_of(text, pos),
                    end_line=_line_of(text, max(pos, end_pos - 1)),
                    header_text=masked[pos : begin_pos if begin_pos is not None else end_pos],
                    body_text=masked[begin_pos if begin_pos is not None else pos : end_pos],
                    full_text=text[pos:end_pos],
                    masked_text=masked[pos:end_pos],
                    raw_no_comments=raw_nc[pos:end_pos],
                    has_slash_after=has_slash,
                    slash_line=slash_line,
                )
            )
            idx = end_idx
            continue

        # SQL*Plus / PL/SQL Developer client directives (single-line commands without ';')
        if up in ("SET", "PROMPT", "SPOOL", "SHOW", "HOST", "REM", "EXIT", "QUIT", "WHENEVER", "COLUMN", "COL", "PAGESIZE", "LINESIZE", "FEEDBACK", "SERVEROUTPUT") or tok == "@":
            nl = masked.find("\n", pos)
            end_pos = nl if nl != -1 else len(masked)
            end_idx = idx
            while end_idx < n and tokens[end_idx][1] < end_pos:
                end_idx += 1
            units.append(
                SqlUnit(
                    kind="SQL_STMT",
                    object_type="DIRECTIVE",
                    name=up,
                    start_line=_line_of(text, pos),
                    end_line=_line_of(text, max(pos, end_pos - 1)),
                    header_text=masked[pos:end_pos],
                    body_text="",
                    full_text=text[pos:end_pos],
                    masked_text=masked[pos:end_pos],
                    raw_no_comments=raw_nc[pos:end_pos],
                )
            )
            idx = max(end_idx, idx + 1)
            continue

        # Ordinary SQL statement terminated by ';'
        m = idx
        while m < n and tokens[m][0] != ";":
            if tokens[m][0] == "/":
                line_start = masked.rfind("\n", 0, tokens[m][1]) + 1
                if masked[line_start : tokens[m][1]].strip() == "":
                    break
            m += 1
        end_pos = tokens[m][1] + 1 if m < n and tokens[m][0] == ";" else (tokens[m][1] if m < n else len(masked))
        end_idx = m + 1 if m < n and tokens[m][0] == ";" else m
        units.append(
            SqlUnit(
                kind="SQL_STMT",
                object_type=up,
                name="",
                start_line=_line_of(text, pos),
                end_line=_line_of(text, max(pos, end_pos - 1)),
                header_text=masked[pos:end_pos],
                body_text="",
                full_text=text[pos:end_pos],
                masked_text=masked[pos:end_pos],
                raw_no_comments=raw_nc[pos:end_pos],
            )
        )
        idx = max(end_idx, idx + 1)

    return units


def _check_dialect_rules(
    filename: str,
    text: str,
    masked: str,
    raw_nc: str,
    string_literals: list[tuple[int, int, str]],
) -> list[Issue]:
    issues: list[Issue] = []

    patterns: list[tuple[str, str, str, str, str]] = [
        ("ERROR", "ORC-D01", r"\bAUTO_INCREMENT\b", "MySQL AUTO_INCREMENT is not supported in Oracle 19c.", "Use GENERATED BY DEFAULT AS IDENTITY or a SEQUENCE + trigger."),
        ("ERROR", "ORC-D02", r"\bDATETIME(?:\s*\(\s*\d+\s*\))?\b", "MySQL DATETIME type is not supported in Oracle 19c.", "Use DATE (with TO_DATE) or TIMESTAMP."),
        ("ERROR", "ORC-D03", r"\bLIMIT\s+(?:\d+|:\w+)(?:\s*,\s*\d+|\s+OFFSET\s+\d+)?\b", "MySQL/PostgreSQL LIMIT clause is not supported in Oracle 19c.", "Use FETCH FIRST N ROWS ONLY or ROWNUM <= N."),
        ("ERROR", "ORC-D04", r"\bENGINE\s*=\s*[A-Za-z0-9_]+\b", "MySQL storage option ENGINE=... is invalid in Oracle 19c.", "Remove ENGINE=... (optionally specify TABLESPACE USERS)."),
        ("ERROR", "ORC-D05", r"\bUNSIGNED\b", "MySQL UNSIGNED attribute is invalid in Oracle 19c.", "Use NUMBER(p,s) with a CHECK (col >= 0) constraint."),
        ("ERROR", "ORC-D06", r"(?m)^\s*DELIMITER\b", "MySQL DELIMITER directive is invalid in PL/SQL Developer / Oracle 19c.", "Remove DELIMITER and end PL/SQL blocks with a standalone '/' line."),
        ("ERROR", "ORC-D08", r"\bSIGNAL\s+SQLSTATE\b", "MySQL SIGNAL SQLSTATE is not supported in Oracle 19c.", "Use RAISE_APPLICATION_ERROR(-20001, 'message')."),
        ("ERROR", "ORC-D09", r"\bCREATE\s+(?:GLOBAL\s+TEMPORARY\s+)?TABLE\s+IF\s+NOT\s+EXISTS\b", "CREATE TABLE IF NOT EXISTS is not supported in Oracle 19c.", "Remove IF NOT EXISTS (or drop/handle ORA-00955 explicitly)."),
        ("ERROR", "ORC-D10", r"\bENUM\s*\(", "MySQL ENUM(...) type is not supported in Oracle 19c.", "Use VARCHAR2(n) with CHECK (col IN (...))."),
        ("ERROR", "ORC-D11", r"\b(?:INT|INTEGER|TINYINT|SMALLINT|MEDIUMINT|BIGINT)\s*\(\s*\d+\s*\)", "Display-width integer syntax (e.g. INT(11)) is invalid in Oracle 19c.", "Use NUMBER(p) instead."),
        ("ERROR", "ORC-D11", r"\b(?:TINYINT|MEDIUMINT|BIGINT)\b", "MySQL integer type (TINYINT/MEDIUMINT/BIGINT) is invalid in Oracle 19c.", "Use NUMBER(p) instead."),
        ("WARNING", "ORC-D12", r"\bINT\b", "NWAFU course standard prohibits bare INT; prefer Oracle native NUMBER.", "Replace INT with NUMBER or NUMBER(p)."),
        ("WARNING", "ORC-D13", r"\bVARCHAR\s*\(", "Use Oracle VARCHAR2(n) instead of VARCHAR(n).", "Replace VARCHAR(n) with VARCHAR2(n)."),
    ]

    for severity, code, pat, msg, hint in patterns:
        for m in re.finditer(pat, masked, flags=re.IGNORECASE):
            # Avoid ORC-D12 double-firing on INT(11) already caught by ORC-D11
            if code == "ORC-D12" and re.match(r"\s*\(\s*\d+\s*\)", masked[m.end() :]):
                continue
            # Allow valid Oracle PL/SQL: FETCH ... BULK COLLECT INTO ... LIMIT n;
            if code == "ORC-D03":
                stmt_start = masked.rfind(";", 0, m.start()) + 1
                if re.search(r"\bBULK\s+COLLECT\b", masked[stmt_start : m.start()], flags=re.IGNORECASE):
                    continue
            issues.append(
                Issue(
                    severity=severity,
                    code=code,
                    file=filename,
                    line=_line_of(text, m.start()),
                    message=f"{msg} (found: `{m.group(0).strip()}`)",
                    hint=hint,
                )
            )

    # ORC-D07: backtick identifiers (outside comments and single-quoted literals)
    for m in re.finditer(r"`[^`\n]+`", masked):
        issues.append(
            Issue(
                severity="ERROR",
                code="ORC-D07",
                file=filename,
                line=_line_of(text, m.start()),
                message=f"Backtick identifier `{m.group(0)}` is invalid in Oracle 19c.",
                hint="Remove backticks (use standard unquoted identifiers or double quotes only if needed).",
            )
        )

    # ORC-D04b: DEFAULT CHARSET=...
    for m in re.finditer(r"\bDEFAULT\s+(?:CHARSET|CHARACTER\s+SET)\s*=?\s*[A-Za-z0-9_]+\b", masked, flags=re.IGNORECASE):
        issues.append(
            Issue(
                severity="ERROR",
                code="ORC-D04",
                file=filename,
                line=_line_of(text, m.start()),
                message=f"MySQL table charset option is invalid in Oracle 19c (found: `{m.group(0).strip()}`).",
                hint="Remove DEFAULT CHARSET=... (database uses AL32UTF8).",
            )
        )

    return issues


def _check_substitution_vars(filename: str, text: str, raw_nc: str) -> list[Issue]:
    """Warn on unescaped '&' substitution variables when SET DEFINE OFF is not active."""
    issues: list[Issue] = []
    define_off = False
    for line_no, line in enumerate(raw_nc.splitlines(), start=1):
        stripped = line.strip()
        if re.match(r"^SET\s+DEF(?:INE)?\s+OFF\b", stripped, flags=re.IGNORECASE):
            define_off = True
            continue
        if re.match(r"^SET\s+DEF(?:INE)?\s+ON\b", stripped, flags=re.IGNORECASE):
            define_off = False
            continue
        if define_off:
            continue
        if re.match(r"^REM(?:ARK)?\b", stripped, flags=re.IGNORECASE):
            continue
        # Match SQL*Plus / PL/SQL Developer substitution var patterns: &name, &1, or 'x&y'
        for m in re.finditer(r"&[A-Za-z0-9_#]+", line):
            # Ignore '&&' double-amp? Still triggers substitution prompt unless define off!
            issues.append(
                Issue(
                    severity="WARNING",
                    code="ORC-H04",
                    file=filename,
                    line=line_no,
                    message=f"Possible unescaped substitution variable `{m.group(0)}` without SET DEFINE OFF.",
                    hint="Add `SET DEFINE OFF;` at top of script (or escape '&' via CHR(38)) so PL/SQL Developer will not prompt.",
                )
            )
            break  # one warning per line is plenty
    return issues


def _check_trigger_body(filename: str, unit: SqlUnit) -> list[Issue]:
    """Check Oracle ORA-04091 mutating table, ORA-04092 COMMIT/ROLLBACK, and direct DDL in triggers."""
    issues: list[Issue] = []
    header = unit.header_text
    body = unit.body_text
    body_offset = unit.full_text.find(body)
    if body_offset < 0:
        body_offset = 0

    def _body_line(rel_pos: int) -> int:
        # Compute absolute line offset inside the unit
        prefix = unit.masked_text[: unit.masked_text.find(body)] if body and body in unit.masked_text else ""
        return unit.start_line + prefix.count("\n") + body.count("\n", 0, rel_pos)

    is_autonomous = bool(re.search(r"\bPRAGMA\s+AUTONOMOUS_TRANSACTION\b", unit.masked_text, flags=re.IGNORECASE))

    # ORC-H05: COMMIT / ROLLBACK / SAVEPOINT inside trigger
    if not is_autonomous:
        for m in re.finditer(r"\b(COMMIT|ROLLBACK|SAVEPOINT)\b", body, flags=re.IGNORECASE):
            issues.append(
                Issue(
                    severity="ERROR",
                    code="ORC-H05",
                    file=filename,
                    line=_body_line(m.start()),
                    message=f"Trigger `{unit.name}` contains `{m.group(1).upper()}` which raises ORA-04092.",
                    hint="Remove transaction control statements from triggers (and procedures called by them).",
                )
            )

    # ORC-H06: direct DDL inside trigger
    for m in re.finditer(r"(?:^|[;\s])(?:BEGIN|THEN|ELSE|LOOP)?\s*(CREATE|ALTER|DROP|TRUNCATE)\s+(?:TABLE|INDEX|VIEW|PROCEDURE|FUNCTION|TRIGGER|SEQUENCE)\b", body, flags=re.IGNORECASE):
        issues.append(
            Issue(
                severity="ERROR",
                code="ORC-H06",
                file=filename,
                line=_body_line(m.start(1)),
                message=f"Trigger `{unit.name}` contains direct DDL (`{m.group(1).upper()}`), forbidden in Oracle triggers.",
                hint="Only DML statements (SELECT/INSERT/UPDATE/DELETE) are allowed directly inside triggers.",
            )
        )

    # ORC-M01: ORA-04091 mutating table check for FOR EACH ROW DML triggers
    if re.search(r"\bINSTEAD\s+OF\b", header, flags=re.IGNORECASE):
        return issues
    if re.search(r"\bCOMPOUND\s+TRIGGER\b", unit.masked_text, flags=re.IGNORECASE):
        return issues
    if not re.search(r"\bFOR\s+EACH\s+ROW\b", header, flags=re.IGNORECASE):
        return issues

    m_on = re.search(rf"\bON\s+{QUAL_IDENT}\b", header, flags=re.IGNORECASE)
    if not m_on:
        return issues
    base_table = _norm_ident(m_on.group(2))
    esc_table = re.escape(base_table)
    opt_schema = rf'(?:{IDENT_PART}\.)?'
    tbl_pat = rf'{opt_schema}"?{esc_table}"?(?![A-Za-z0-9_$#])'

    # Check INSERT/UPDATE/DELETE/MERGE against same table
    dml_patterns = [
        ("INSERT", rf"\bINSERT\s+INTO\s+{tbl_pat}"),
        ("UPDATE", rf"\bUPDATE\s+{tbl_pat}"),
        ("DELETE", rf"\bDELETE\s+(?:FROM\s+)?{tbl_pat}"),
        ("MERGE", rf"\bMERGE\s+INTO\s+{tbl_pat}"),
    ]
    for verb, pat in dml_patterns:
        for m in re.finditer(pat, body, flags=re.IGNORECASE):
            issues.append(
                Issue(
                    severity="WARNING",
                    code="ORC-M01",
                    file=filename,
                    line=_body_line(m.start()),
                    message=f"Possible ORA-04091 mutating table: FOR EACH ROW trigger `{unit.name}` executes {verb} on its own table `{base_table}`.",
                    hint="Even in a BEFORE EACH ROW trigger, querying or modifying the table currently being changed can still raise ORA-04091. Assign `:NEW.col := ...` directly for current-row updates; for cross-row statistics or updates, use a COMPOUND TRIGGER.",
                )
            )

    # Check SELECT ... FROM / JOIN same table (skip `DELETE FROM tbl`, already reported as DELETE)
    for m in re.finditer(rf"\b(?:FROM|JOIN)\s+{tbl_pat}", body, flags=re.IGNORECASE):
        prefix_before = body[: m.start()].rstrip()
        if m.group(0).upper().startswith("FROM") and re.search(r"\bDELETE$", prefix_before, flags=re.IGNORECASE):
            continue
        issues.append(
            Issue(
                severity="WARNING",
                code="ORC-M01",
                file=filename,
                line=_body_line(m.start()),
                message=f"Possible ORA-04091 mutating table: FOR EACH ROW trigger `{unit.name}` executes SELECT against its own table `{base_table}`.",
                hint="Even in a BEFORE EACH ROW trigger, querying the table currently being modified can still raise ORA-04091 (especially on multi-row DML / INSERT...SELECT). For cross-row statistics or checks, use a COMPOUND TRIGGER.",
            )
        )

    return issues


RE_AGG_FUNCS = re.compile(
    r"\b(?:COUNT|SUM|AVG|MIN|MAX|LISTAGG|MEDIAN|STDDEV|STDDEV_POP|STDDEV_SAMP|VARIANCE|VAR_POP|VAR_SAMP|FIRST_VALUE|LAST_VALUE|WM_CONCAT)\s*\(",
    flags=re.IGNORECASE,
)

RE_CLAUSE_KW = re.compile(
    r"\b(?:SELECT|FROM|WHERE|GROUP\s+BY|HAVING|ORDER\s+BY|FETCH|OFFSET|UNION|INTERSECT|MINUS)\b",
    flags=re.IGNORECASE,
)


def _check_ident_len(
    issues: list[Issue],
    kind: str,
    name: str,
    filename: str,
    line: int,
) -> None:
    """ORC-D16: warn on identifiers > 30 chars for classic Oracle compatibility."""
    if name and name != "<UNKNOWN>" and len(name) > 30:
        issues.append(
            Issue(
                severity="WARNING",
                code="ORC-D16",
                file=filename,
                line=line,
                message=f"{kind} identifier `{name}` is {len(name)} chars (> 30), violating classic Oracle identifier length limit.",
                hint="Shorten the identifier to <= 30 characters for compatibility with Oracle 11g/12.1 and classic course standards.",
            )
        )


def _find_top_level_clauses(query: str) -> dict[str, tuple[int, int]]:
    """Locate top-level SELECT/FROM/WHERE/GROUP BY/HAVING/ORDER BY/FETCH spans in a query."""
    # Blank out anything inside parentheses while preserving character offsets.
    flat_chars: list[str] = []
    depth = 0
    for ch in query:
        if ch == "(":
            depth += 1
            flat_chars.append(" ")
        elif ch == ")":
            if depth > 0:
                depth -= 1
            flat_chars.append(" ")
        elif depth > 0:
            flat_chars.append("\n" if ch == "\n" else " ")
        else:
            flat_chars.append(ch)
    flat = "".join(flat_chars)

    hits: list[tuple[str, int, int]] = []
    for m in RE_CLAUSE_KW.finditer(flat):
        kw = re.sub(r"\s+", " ", m.group(0).upper())
        # Stop scanning top-level clauses once a set operator begins a new branch
        if kw in ("UNION", "INTERSECT", "MINUS") and hits:
            hits.append(("__END__", m.start(), m.end()))
            break
        hits.append((kw, m.start(), m.end()))

    spans: dict[str, tuple[int, int]] = {}
    for idx, (kw, _s, body_start) in enumerate(hits):
        if kw == "__END__":
            break
        body_end = hits[idx + 1][1] if idx + 1 < len(hits) else len(query)
        # Keep the first SELECT / GROUP BY / ORDER BY in the primary query block
        if kw not in spans:
            spans[kw] = (body_start, body_end)
    return spans


def _mask_balanced_calls(expr: str, pattern: re.Pattern[str]) -> str:
    """Replace matched function calls `FUNC(...)` (and optional `WITHIN GROUP (...)`/`OVER (...)`) with spaces."""
    out = list(expr)
    pos = 0
    while True:
        m = pattern.search(expr, pos)
        if not m:
            break
        open_idx = m.end() - 1
        close_idx = _extract_matching_paren(expr, open_idx)
        if close_idx == -1:
            pos = m.end()
            continue
        end_idx = close_idx + 1
        # Also consume optional WITHIN GROUP (...) / OVER (...)
        while True:
            tail_m = re.match(r"\s*(?:WITHIN\s+GROUP|OVER)\s*\(", expr[end_idx:], flags=re.IGNORECASE)
            if not tail_m:
                break
            t_open = end_idx + tail_m.end() - 1
            t_close = _extract_matching_paren(expr, t_open)
            if t_close == -1:
                break
            end_idx = t_close + 1
        for k in range(m.start(), end_idx):
            if out[k] != "\n":
                out[k] = " "
        pos = end_idx
    return "".join(out)


def _norm_expr_ws(s: str) -> str:
    return re.sub(r"\s+", "", s).upper()


def _strip_select_alias(item: str) -> str:
    """Remove trailing `AS alias` or bare `alias` from a SELECT projection item."""
    s = item.strip()
    m_as = re.search(r"\bAS\s+(?:\"[^\"]+\"|[A-Za-z][A-Za-z0-9_$#]*)\s*$", s, flags=re.IGNORECASE)
    if m_as:
        return s[: m_as.start()].strip()
    # Trailing bare alias after ')' or identifier/literal (not preceded by operator/comma)
    m_bare = re.match(r"^(.+?[\)\"A-Za-z0-9_$#])\s+([A-Za-z][A-Za-z0-9_$#]*|\"[^\"]+\")\s*$", s, flags=re.DOTALL)
    if m_bare:
        last_tok = m_bare.group(2).upper()
        if last_tok not in ("END", "NULL", "ASC", "DESC", "FIRST", "LAST", "TRUE", "FALSE"):
            # Ensure prefix doesn't end with a keyword operator
            prev = m_bare.group(1).rstrip()
            if not re.search(r"\b(?:AS|AND|OR|NOT|CASE|WHEN|THEN|ELSE|END|DISTINCT|ALL|FROM)\s*$", prev, flags=re.IGNORECASE):
                return prev
    return s


def _strip_order_dir(item: str) -> str:
    s = item.strip()
    s = re.sub(r"\s+NULLS\s+(?:FIRST|LAST)\s*$", "", s, flags=re.IGNORECASE)
    s = re.sub(r"\s+(?:ASC|DESC)\s*$", "", s, flags=re.IGNORECASE)
    return s.strip()


def _extract_col_refs(expr: str) -> list[str]:
    """Extract normalized bare column names referenced in an expression (ignoring function names)."""
    skip_kw = {
        "AND", "OR", "NOT", "NULL", "IS", "IN", "AS", "CASE", "WHEN", "THEN", "ELSE", "END",
        "ASC", "DESC", "NULLS", "FIRST", "LAST", "DISTINCT", "ALL", "TRUE", "FALSE",
        "DATE", "TIMESTAMP", "INTERVAL", "YEAR", "MONTH", "DAY", "HOUR", "MINUTE", "SECOND",
        "SYSDATE", "SYSTIMESTAMP", "USER", "LEVEL", "ROWNUM", "ROWID",
    }
    cols: list[str] = []
    # Match optional table.col, skipping identifiers immediately followed by '(' (function calls)
    for m in re.finditer(rf"(?:({IDENT_PART})\.)?({IDENT_PART})", expr):
        tail = expr[m.end() :]
        if re.match(r"^\s*\(", tail):
            continue
        col = _norm_ident(m.group(2))
        if col in skip_kw:
            continue
        cols.append(col)
    return cols


def _check_view_statement(
    filename: str,
    unit: SqlUnit,
    view_name: str,
) -> list[Issue]:
    """Check CREATE VIEW for ORC-V01 (ORA-00979 GROUP BY mismatch) and ORC-V02 (ORDER BY in view)."""
    issues: list[Issue] = []
    sm = unit.masked_text
    # Find top-level AS <query>
    m_as = re.search(r"\bAS\s+(SELECT|WITH)\b", sm, flags=re.IGNORECASE)
    if not m_as:
        return issues
    query_start = m_as.start(1)
    query = sm[query_start:]
    if query.endswith(";"):
        query = query[:-1]

    # If CTE (WITH ... AS (...)), advance to final top-level SELECT
    if query[:4].upper() == "WITH":
        depth = 0
        final_sel = -1
        for m in re.finditer(r"[()]|\bSELECT\b", query, flags=re.IGNORECASE):
            tok = m.group(0).upper()
            if tok == "(":
                depth += 1
            elif tok == ")" and depth > 0:
                depth -= 1
            elif tok == "SELECT" and depth == 0:
                final_sel = m.start()
                break
        if final_sel == -1:
            return issues
        query_offset = query_start + final_sel
        query = query[final_sel:]
    else:
        query_offset = query_start

    spans = _find_top_level_clauses(query)

    # ORC-V02: ORDER BY inside CREATE VIEW without FETCH FIRST / ROWNUM
    if "ORDER BY" in spans:
        ob_s, ob_e = spans["ORDER BY"]
        ob_line = unit.start_line + sm[: query_offset + ob_s].count("\n")
        has_fetch = "FETCH" in spans or "OFFSET" in spans
        where_text = query[spans["WHERE"][0] : spans["WHERE"][1]] if "WHERE" in spans else ""
        has_rownum = bool(re.search(r"\bROWNUM\b", where_text, flags=re.IGNORECASE))
        if not has_fetch and not has_rownum:
            issues.append(
                Issue(
                    severity="WARNING",
                    code="ORC-V02",
                    file=filename,
                    line=ob_line,
                    message=f"View `{view_name}` contains `ORDER BY` without `FETCH FIRST` / `OFFSET`.",
                    hint="Oracle views do not guarantee row order unless queried with ORDER BY; remove ORDER BY from the view (or pair with FETCH FIRST N ROWS ONLY).",
                )
            )

    # ORC-V01: GROUP BY <expr> with bare column from TRUNC(col)/TO_CHAR(col) in SELECT or ORDER BY (ORA-00979)
    if "GROUP BY" not in spans:
        return issues
    gb_s, gb_e = spans["GROUP BY"]
    gb_items = [_strip_order_dir(p) for p in _split_top_level_commas(query[gb_s:gb_e]) if p.strip()]
    standalone_cols: set[str] = set()
    wrapped_cols: dict[str, str] = {}  # bare col -> original group expr
    exact_exprs: list[str] = []

    for item in gb_items:
        norm = _norm_expr_ws(item)
        exact_exprs.append(norm)
        if "(" in item:
            # Check wrapped expressions like TRUNC(col), TO_CHAR(col, ...), etc.
            for col in _extract_col_refs(item):
                wrapped_cols.setdefault(col, item.strip())
        else:
            for col in _extract_col_refs(item):
                standalone_cols.add(col)

    # Only columns that appear inside a function in GROUP BY and NOT standalone in GROUP BY
    unguarded_cols = {c: expr for c, expr in wrapped_cols.items() if c not in standalone_cols}
    if not unguarded_cols:
        return issues

    def _mask_grouped_exprs(text_part: str) -> str:
        # Remove exact grouped expressions such as TRUNC(ExpireDate) or TO_CHAR(dt, 'YYYY-MM')
        # Match whitespace-insensitively on the unmasked expression
        result = text_part
        for gexpr in sorted(gb_items, key=len, reverse=True):
            if "(" not in gexpr:
                continue
            tokens = re.findall(r'[A-Za-z_][A-Za-z0-9_$#]*|[0-9]+|[^\s\w]', gexpr)
            if not tokens:
                continue
            pat = r"\s*".join(re.escape(t) for t in tokens)
            result = re.sub(pat, " ", result, flags=re.IGNORECASE)
        return result

    # Collect SELECT aliases so `ORDER BY <alias>` is NOT falsely flagged
    select_aliases: set[str] = set()
    if "SELECT" in spans:
        sel_s, sel_e = spans["SELECT"]
        for raw_sel in _split_top_level_commas(query[sel_s:sel_e]):
            m_al = re.search(r"\bAS\s+([A-Za-z][A-Za-z0-9_$#]*|\"[^\"]+\")\s*$", raw_sel.strip(), flags=re.IGNORECASE)
            if m_al:
                select_aliases.add(_norm_ident(m_al.group(1)))

    # Inspect SELECT items
    if "SELECT" in spans:
        sel_s, sel_e = spans["SELECT"]
        sel_line = unit.start_line + sm[: query_offset + sel_s].count("\n")
        for raw_sel in _split_top_level_commas(query[sel_s:sel_e]):
            expr = _strip_select_alias(raw_sel)
            # Remove aggregates and exact grouped expressions
            cleaned = _mask_balanced_calls(expr, RE_AGG_FUNCS)
            cleaned = _mask_grouped_exprs(cleaned)
            for col in _extract_col_refs(cleaned):
                if col in unguarded_cols:
                    issues.append(
                        Issue(
                            severity="ERROR",
                            code="ORC-V01",
                            file=filename,
                            line=sel_line,
                            message=(
                                f"View `{view_name}` SELECT references bare column `{col}` which is only grouped as "
                                f"`{unguarded_cols[col]}` (ORA-00979: not a GROUP BY expression)."
                            ),
                            hint=f"Replace bare `{col}` with `{unguarded_cols[col]}` or wrap it in an aggregate function (e.g. MIN/MAX).",
                        )
                    )
                    break

    # Inspect ORDER BY items
    if "ORDER BY" in spans:
        ob_s, ob_e = spans["ORDER BY"]
        ob_line = unit.start_line + sm[: query_offset + ob_s].count("\n")
        for raw_ob in _split_top_level_commas(query[ob_s:ob_e]):
            expr = _strip_order_dir(raw_ob)
            if _norm_ident(expr) in select_aliases:
                continue
            cleaned = _mask_balanced_calls(expr, RE_AGG_FUNCS)
            cleaned = _mask_grouped_exprs(cleaned)
            for col in _extract_col_refs(cleaned):
                if col in unguarded_cols:
                    issues.append(
                        Issue(
                            severity="ERROR",
                            code="ORC-V01",
                            file=filename,
                            line=ob_line,
                            message=(
                                f"View `{view_name}` ORDER BY references bare column `{col}` which is only grouped as "
                                f"`{unguarded_cols[col]}` (ORA-00979: not a GROUP BY expression)."
                            ),
                            hint=f"Order by `{unguarded_cols[col]}` (or its SELECT alias) instead of bare `{col}`, or remove ORDER BY from the view.",
                        )
                    )
                    break

    return issues


def _check_plsql_id_synthesis(filename: str, unit: SqlUnit) -> list[Issue]:
    """ORC-Q02: warn on COUNT(*)+1 or MAX(col)+1 PK synthesis inside PL/SQL units."""
    issues: list[Issue] = []
    # Match SELECT ... COUNT(*|1|col) ... + 1 or SELECT ... MAX(...) ... + 1, or direct assignment `:= v_cnt + 1` after COUNT
    pat = re.compile(
        r"\b(?:COUNT|MAX)\s*\(\s*(?:\*|1|[A-Za-z0-9_.$#\"]+)\s*\)\s*\+\s*1\b",
        flags=re.IGNORECASE,
    )
    # Also catch `SELECT COUNT(*) + 1`, `NVL(MAX(col), 0) + 1`, `COALESCE(MAX(col), 0) + 1`
    pat_nvl = re.compile(
        r"\b(?:NVL|COALESCE)\s*\(\s*MAX\s*\([^)]+\)\s*,\s*0\s*\)\s*\+\s*1\b",
        flags=re.IGNORECASE,
    )
    for rx in (pat, pat_nvl):
        for m in rx.finditer(unit.masked_text):
            line_no = unit.start_line + unit.masked_text.count("\n", 0, m.start())
            issues.append(
                Issue(
                    severity="WARNING",
                    code="ORC-Q02",
                    file=filename,
                    line=line_no,
                    message=f"{unit.object_type} `{unit.name}` synthesizes an ID via `{m.group(0).strip()}` (risk of ORA-00001 on delete or concurrency).",
                    hint="Use an Oracle `SEQUENCE` (`seq_name.NEXTVAL`) or `GENERATED BY DEFAULT AS IDENTITY` instead of COUNT/MAX + 1.",
                )
            )
    # Also catch two-step pattern: `SELECT COUNT(*) INTO v_x ...; ... v_x + 1`
    for m_sel in re.finditer(
        r"\bSELECT\s+COUNT\s*\(\s*(?:\*|1|[A-Za-z0-9_.$#\"]+)\s*\)\s+INTO\s+([A-Za-z][A-Za-z0-9_$#]*)",
        unit.masked_text,
        flags=re.IGNORECASE,
    ):
        var_name = m_sel.group(1)
        tail = unit.masked_text[m_sel.end() :]
        m_plus = re.search(rf"\b{re.escape(var_name)}\s*\+\s*1\b", tail, flags=re.IGNORECASE)
        if m_plus:
            line_no = unit.start_line + unit.masked_text.count("\n", 0, m_sel.end() + m_plus.start())
            issues.append(
                Issue(
                    severity="WARNING",
                    code="ORC-Q02",
                    file=filename,
                    line=line_no,
                    message=f"{unit.object_type} `{unit.name}` derives an ID from `COUNT(*) INTO {var_name}` then `{m_plus.group(0).strip()}` (risk of ORA-00001 on delete or concurrency).",
                    hint="Replace COUNT(*)+1 with an Oracle `SEQUENCE` (`seq_name.NEXTVAL`) to guarantee collision-free IDs.",
                )
            )
    return issues


_MOD_SEQ_NEXTVAL_RE = re.compile(
    r"\bMOD\s*\(\s*(?:[A-Za-z0-9_$#\"]+\.)?(SEQ[A-Za-z0-9_$#]*|[A-Za-z0-9_$#]*SEQ)\.NEXTVAL\b|\bMOD\s*\(\s*[A-Za-z0-9_$#.\"]+\.NEXTVAL\b",
    flags=re.IGNORECASE,
)


def _check_sequence_mod_wrap(filename: str, unit: SqlUnit) -> list[Issue]:
    """ORC-D17: warn on MOD(SEQ_*.NEXTVAL, ...) wrap-around risking ORA-00001."""
    issues: list[Issue] = []
    for m in _MOD_SEQ_NEXTVAL_RE.finditer(unit.masked_text):
        line_no = unit.start_line + unit.masked_text.count("\n", 0, m.start())
        issues.append(
            Issue(
                severity="WARNING",
                code="ORC-D17",
                file=filename,
                line=line_no,
                message=f"{unit.object_type or 'SQL'} `{unit.name}` wraps sequence `.NEXTVAL` in `MOD(...)` (will recycle numbers and trigger ORA-00001).",
                hint="Remove `MOD(...)` and format directly with `LPAD(seq_name.NEXTVAL, N, '0')` using sufficient column/sequence width.",
            )
        )
    return issues


_CANCEL_FILTER_RE = re.compile(
    r"(?:<>|!=)\s*'已取消'|NOT\s+IN\s*\([^)]*'已取消'[^)]*\)",
    flags=re.IGNORECASE,
)
_PAYMETHOD_COL_RE = re.compile(r"^(?:PAY_?METHOD|PAYMENT_?METHOD)$", flags=re.IGNORECASE)
_AMOUNT_COL_RE = re.compile(r"(?:^|_)(?:AMOUNT|TRANSAMOUNT|AMT)$", flags=re.IGNORECASE)
_TRANS_TYPE_COL_RE = re.compile(r"\b(?:TRANS_?TYPE|TXN_?TYPE|TRX_?TYPE)\b", flags=re.IGNORECASE)
_NONZERO_ONLY_RE = re.compile(r"(?:<>|!=)\s*0(?:\.0+)?\b")


def _extract_check_expr(text: str, start_pos: int = 0) -> str:
    m = re.search(r"\bCHECK\s*\(", text[start_pos:], flags=re.IGNORECASE)
    if not m:
        return ""
    open_idx = start_pos + m.end() - 1
    close_idx = _extract_matching_paren(text, open_idx)
    if close_idx == -1:
        return text[open_idx + 1 :]
    return text[open_idx + 1 : close_idx]


def _check_semantic_quality_rules(summary: BundleSummary) -> list[Issue]:
    """Cross-statement semantic warnings: ORC-Q04 (UNIQUE vs cancel-rebook) and ORC-Q05 (PayMethod/amount CHECK)."""
    issues: list[Issue] = []

    # ORC-Q04: full-table UNIQUE(c1, c2, ...) paired with PL/SQL filtering <> '已取消' on same table
    for tname, schema in sorted(summary.schemas.items()):
        if not schema.declared or not schema.unique_keys:
            continue
        t_pat = re.compile(
            rf"\b(?:FROM|INTO|UPDATE|DELETE\s+FROM)\s+{re.escape(tname)}\b",
            flags=re.IGNORECASE,
        )
        matched_unit: tuple[str, int, str, str] | None = None
        for fname, u_line, u_type, u_name, u_raw in summary.plsql_units:
            if not t_pat.search(u_raw):
                continue
            # Require the cancel filter to appear in the same statement/query context as the table
            if _CANCEL_FILTER_RE.search(u_raw):
                # Narrow check: avoid false match when the cancel filter targets a different table in the same unit
                stmt_pat = re.compile(
                    rf"\b(?:FROM|INTO|UPDATE)\s+{re.escape(tname)}\b[^;]*?{_CANCEL_FILTER_RE.pattern}",
                    flags=re.IGNORECASE | re.DOTALL,
                )
                insert_pat = re.compile(rf"\bINSERT\s+INTO\s+{re.escape(tname)}\b", flags=re.IGNORECASE)
                if stmt_pat.search(u_raw) or (insert_pat.search(u_raw) and _CANCEL_FILTER_RE.search(u_raw)):
                    matched_unit = (fname, u_line, u_type, u_name)
                    break
        if matched_unit is not None:
            fname, u_line, u_type, u_name = matched_unit
            for uk in schema.unique_keys:
                uk_cols = ", ".join(uk)
                uk_name = schema.uk_names.get(tuple(uk), "")
                uk_label = f" `{uk_name}`" if uk_name else ""
                issues.append(
                    Issue(
                        severity="WARNING",
                        code="ORC-Q04",
                        file=fname,
                        line=u_line,
                        message=(
                            f"Table `{tname}` has full-table UNIQUE{uk_label} ({uk_cols}) while {u_type} `{u_name}` "
                            f"filters `<> '已取消'` to allow rebooking — re-inserting after cancellation will raise ORA-00001."
                        ),
                        hint=(
                            f"Replace full-table UNIQUE({uk_cols}) with an Oracle function-based unique index: "
                            f"`CREATE UNIQUE INDEX ux_{tname.lower()}_active ON {tname}("
                            + ", ".join(f"CASE WHEN status <> '已取消' THEN {c} END" for c in uk)
                            + ")`."
                        ),
                    )
                )

    # ORC-Q05: PayMethod missing CHECK constraint; amount CHECK only checking <> 0 without TransType sign rule
    for tname, schema in sorted(summary.schemas.items()):
        if not schema.declared:
            continue
        all_checks_upper = [(cf, cl, expr.upper()) for cf, cl, expr in schema.check_constraints]
        has_transtype_col = any(_TRANS_TYPE_COL_RE.search(c) for c in schema.column_order)
        for col in schema.column_order:
            if _PAYMETHOD_COL_RE.match(col):
                col_re = re.compile(rf"\b{re.escape(col)}\b")
                if not any(col_re.search(expr_u) for _, _, expr_u in all_checks_upper):
                    issues.append(
                        Issue(
                            severity="WARNING",
                            code="ORC-Q05",
                            file=schema.file,
                            line=schema.line,
                            message=f"Enum-like column `{tname}.{col}` has no `CHECK` constraint restricting allowed payment methods.",
                            hint=f"Add `CONSTRAINT ck_{tname.lower()}_pay CHECK ({col} IN (...))` matching the Data Dictionary enum.",
                        )
                    )
            if has_transtype_col and _AMOUNT_COL_RE.search(col):
                col_re = re.compile(rf"\b{re.escape(col)}\b")
                for cf, cl, expr_u in all_checks_upper:
                    if col_re.search(expr_u) and _NONZERO_ONLY_RE.search(expr_u):
                        if not _TRANS_TYPE_COL_RE.search(expr_u) and "CASE" not in expr_u:
                            issues.append(
                                Issue(
                                    severity="WARNING",
                                    code="ORC-Q05",
                                    file=cf,
                                    line=cl,
                                    message=(
                                        f"CHECK constraint on `{tname}.{col}` only validates `<> 0` without tying "
                                        f"positive/negative sign to the transaction type column."
                                    ),
                                    hint="Validate sign direction alongside TransType (e.g. `CASE WHEN TransType IN (...) THEN Amount > 0 ELSE Amount < 0 END`).",
                                )
                            )
                            break

    return issues


def _parse_table_constraints(
    stmt_masked: str,
    summary: BundleSummary,
    table_name: str,
    filename: str = "",
    start_line: int = 1,
) -> None:
    schema = summary.schemas.get(table_name)
    if schema is None:
        schema = TableSchema(name=table_name, file=filename, line=start_line, declared=True)
        summary.schemas[table_name] = schema
    elif not schema.declared:
        schema.declared = True
        schema.file = filename
        schema.line = start_line

    open_idx = stmt_masked.find("(")
    if open_idx == -1:
        return
    close_idx = _extract_matching_paren(stmt_masked, open_idx)
    if close_idx == -1:
        return
    inner = stmt_masked[open_idx + 1 : close_idx]
    for raw_item in _split_top_level_commas(inner):
        item = raw_item.strip()
        if not item:
            continue

        # ORC-D16: check explicit constraint names on this item
        for m_cn in re.finditer(rf"\bCONSTRAINT\s+({IDENT_PART})\b", item, flags=re.IGNORECASE):
            cn = _norm_ident(m_cn.group(1))
            # Avoid duplicate warning later if also parsed
            if len(cn) > 30:
                summary.schemas[table_name]  # ensure exists
                setattr(summary, "_pending_issues", getattr(summary, "_pending_issues", []))
                getattr(summary, "_pending_issues").append(
                    Issue(
                        severity="WARNING",
                        code="ORC-D16",
                        file=filename,
                        line=start_line + stmt_masked[: stmt_masked.find(item)].count("\n") if item in stmt_masked else start_line,
                        message=f"Constraint identifier `{cn}` is {len(cn)} chars (> 30), violating classic Oracle identifier length limit.",
                        hint="Shorten the constraint name to <= 30 characters.",
                    )
                )

        # Count constraints as before
        if re.search(r"\bPRIMARY\s+KEY\b", item, flags=re.IGNORECASE):
            summary.constraints["PRIMARY KEY"] += 1
            summary.tables_with_pk.add(table_name)
        if re.search(r"\bFOREIGN\s+KEY\b", item, flags=re.IGNORECASE) or re.search(r"\bREFERENCES\b", item, flags=re.IGNORECASE):
            summary.constraints["FOREIGN KEY"] += 1
        if re.search(r"\bCHECK\s*\(", item, flags=re.IGNORECASE):
            summary.constraints["CHECK"] += 1
        if re.search(r"\bNOT\s+NULL\b", item, flags=re.IGNORECASE):
            summary.constraints["NOT NULL"] += 1
        if re.search(r"\bUNIQUE\b", item, flags=re.IGNORECASE):
            summary.constraints["UNIQUE"] += 1

        # Table-level PRIMARY KEY
        m_tpk = re.match(
            rf"^(?:CONSTRAINT\s+({IDENT_PART})\s+)?PRIMARY\s+KEY\s*\(([^)]+)\)",
            item,
            flags=re.IGNORECASE,
        )
        if m_tpk:
            cname = _norm_ident(m_tpk.group(1)) if m_tpk.group(1) else ""
            cols = _parse_ident_list(m_tpk.group(2))
            if cols:
                schema.primary_key = cols
                schema.pk_name = cname
            continue

        # Table-level UNIQUE
        m_tuk = re.match(
            rf"^(?:CONSTRAINT\s+({IDENT_PART})\s+)?UNIQUE\s*\(([^)]+)\)",
            item,
            flags=re.IGNORECASE,
        )
        if m_tuk:
            cname = _norm_ident(m_tuk.group(1)) if m_tuk.group(1) else ""
            cols = _parse_ident_list(m_tuk.group(2))
            if cols:
                schema.unique_keys.append(cols)
                if cname:
                    schema.uk_names[tuple(cols)] = cname
            continue

        # Table-level FOREIGN KEY
        m_tfk = re.match(
            rf"^(?:CONSTRAINT\s+({IDENT_PART})\s+)?FOREIGN\s+KEY\s*\(([^)]+)\)\s*REFERENCES\s+{QUAL_IDENT}(?:\s*\(([^)]+)\))?",
            item,
            flags=re.IGNORECASE,
        )
        if m_tfk:
            cname = _norm_ident(m_tfk.group(1)) if m_tfk.group(1) else ""
            local_cols = _parse_ident_list(m_tfk.group(2))
            ref_tbl = _norm_ident(m_tfk.group(4))
            ref_cols = _parse_ident_list(m_tfk.group(5)) if m_tfk.group(5) else []
            schema.foreign_keys.append(
                ForeignKeyDef(
                    columns=local_cols,
                    ref_table=ref_tbl,
                    ref_columns=ref_cols,
                    file=filename,
                    line=start_line,
                    constraint_name=cname,
                )
            )
            continue

        # Table-level CHECK / supplemental clauses (not a column definition)
        if re.match(rf"^(?:CONSTRAINT\s+{IDENT_PART}\s+)?CHECK\s*\(", item, flags=re.IGNORECASE):
            expr = _extract_check_expr(item)
            if expr:
                schema.check_constraints.append((filename, start_line, expr))
            continue
        if re.match(r"^(?:SUPPLEMENTAL|PERIOD)\b", item, flags=re.IGNORECASE):
            continue

        # Column definition
        m_col = re.match(rf"^({IDENT_PART})\s+(.+)$", item, flags=re.IGNORECASE | re.DOTALL)
        if not m_col:
            continue
        raw_col = m_col.group(1).strip()
        col_name = _norm_ident(raw_col)
        if len(col_name) > 30:
            setattr(summary, "_pending_issues", getattr(summary, "_pending_issues", []))
            getattr(summary, "_pending_issues").append(
                Issue(
                    severity="WARNING",
                    code="ORC-D16",
                    file=filename,
                    line=start_line + stmt_masked[: stmt_masked.find(item)].count("\n") if item in stmt_masked else start_line,
                    message=f"Column identifier `{col_name}` on `{table_name}` is {len(col_name)} chars (> 30), violating classic Oracle identifier length limit.",
                    hint="Shorten the column name to <= 30 characters.",
                )
            )
        rest = m_col.group(2).strip()

        data_type = ""
        length: int | None = None
        length_unit = "BYTE"

        m_str_t = re.match(
            r"^(VARCHAR2|VARCHAR|CHAR)\s*\(\s*(\d+)\s*(BYTE|CHAR)?\s*\)",
            rest,
            flags=re.IGNORECASE,
        )
        m_nstr_t = re.match(
            r"^(NVARCHAR2|NCHAR)\s*\(\s*(\d+)\s*\)",
            rest,
            flags=re.IGNORECASE,
        )
        m_ts_t = re.match(
            r"^TIMESTAMP(?:\s*\(\s*\d+\s*\))?(?:\s+WITH(?:\s+LOCAL)?\s+TIME\s+ZONE)?\b",
            rest,
            flags=re.IGNORECASE,
        )
        m_date_t = re.match(r"^DATE\b", rest, flags=re.IGNORECASE)
        m_gen_t = re.match(r"^([A-Za-z][A-Za-z0-9_]*)", rest)

        if m_str_t:
            data_type = m_str_t.group(1).upper()
            length = int(m_str_t.group(2))
            length_unit = m_str_t.group(3).upper() if m_str_t.group(3) else "BYTE"
        elif m_nstr_t:
            data_type = m_nstr_t.group(1).upper()
            length = int(m_nstr_t.group(2))
            length_unit = "CHAR"
        elif m_ts_t:
            data_type = "TIMESTAMP"
        elif m_date_t:
            data_type = "DATE"
        elif m_gen_t:
            data_type = m_gen_t.group(1).upper()

        is_identity = bool(re.search(r"\bGENERATED\b.*\bAS\s+IDENTITY\b", rest, flags=re.IGNORECASE | re.DOTALL))
        schema.columns[col_name] = ColumnDef(
            name=col_name,
            raw_name=raw_col,
            data_type=data_type,
            length=length,
            length_unit=length_unit,
            is_identity=is_identity,
        )
        if col_name not in schema.column_order:
            schema.column_order.append(col_name)

        # Inline PRIMARY KEY
        m_ipk = re.search(rf"(?:CONSTRAINT\s+({IDENT_PART})\s+)?PRIMARY\s+KEY\b", rest, flags=re.IGNORECASE)
        if m_ipk:
            schema.primary_key = [col_name]
            schema.pk_name = _norm_ident(m_ipk.group(1)) if m_ipk.group(1) else ""

        # Inline UNIQUE
        m_iuk = re.search(rf"(?:CONSTRAINT\s+({IDENT_PART})\s+)?UNIQUE\b", rest, flags=re.IGNORECASE)
        if m_iuk:
            schema.unique_keys.append([col_name])
            if m_iuk.group(1):
                schema.uk_names[(col_name,)] = _norm_ident(m_iuk.group(1))

        # Inline CHECK
        for m_ick in re.finditer(rf"(?:CONSTRAINT\s+{IDENT_PART}\s+)?CHECK\s*\(", rest, flags=re.IGNORECASE):
            expr = _extract_check_expr(rest, m_ick.start())
            if expr:
                schema.check_constraints.append((filename, start_line, expr))

        # Inline REFERENCES
        m_ifk = re.search(
            rf"(?:CONSTRAINT\s+({IDENT_PART})\s+)?REFERENCES\s+{QUAL_IDENT}(?:\s*\(([^)]+)\))?",
            rest,
            flags=re.IGNORECASE,
        )
        if m_ifk:
            cname = _norm_ident(m_ifk.group(1)) if m_ifk.group(1) else ""
            ref_tbl = _norm_ident(m_ifk.group(3))
            ref_cols = _parse_ident_list(m_ifk.group(4)) if m_ifk.group(4) else []
            schema.foreign_keys.append(
                ForeignKeyDef(
                    columns=[col_name],
                    ref_table=ref_tbl,
                    ref_columns=ref_cols,
                    file=filename,
                    line=start_line,
                    constraint_name=cname,
                )
            )


def _parse_alter_table_schema(
    stmt_masked: str,
    table_name: str,
    filename: str,
    start_line: int,
    summary: BundleSummary,
) -> None:
    if not re.search(r"\bADD\b", stmt_masked, flags=re.IGNORECASE):
        return
    schema = summary.schemas.get(table_name)
    if schema is None:
        schema = TableSchema(name=table_name, file=filename, line=start_line, declared=False)
        summary.schemas[table_name] = schema

    for m_pk in re.finditer(
        rf"(?:CONSTRAINT\s+({IDENT_PART})\s+)?PRIMARY\s+KEY\s*\(([^)]+)\)",
        stmt_masked,
        flags=re.IGNORECASE,
    ):
        cols = _parse_ident_list(m_pk.group(2))
        if cols:
            schema.primary_key = cols
            schema.pk_name = _norm_ident(m_pk.group(1)) if m_pk.group(1) else ""

    for m_uk in re.finditer(
        rf"(?:CONSTRAINT\s+({IDENT_PART})\s+)?UNIQUE\s*\(([^)]+)\)",
        stmt_masked,
        flags=re.IGNORECASE,
    ):
        cols = _parse_ident_list(m_uk.group(2))
        if cols:
            schema.unique_keys.append(cols)
            if m_uk.group(1):
                schema.uk_names[tuple(cols)] = _norm_ident(m_uk.group(1))

    for m_ck in re.finditer(
        rf"(?:CONSTRAINT\s+{IDENT_PART}\s+)?CHECK\s*\(",
        stmt_masked,
        flags=re.IGNORECASE,
    ):
        expr = _extract_check_expr(stmt_masked, m_ck.start())
        if expr:
            schema.check_constraints.append((filename, start_line, expr))

    for m_fk in re.finditer(
        rf"(?:CONSTRAINT\s+({IDENT_PART})\s+)?FOREIGN\s+KEY\s*\(([^)]+)\)\s*REFERENCES\s+{QUAL_IDENT}(?:\s*\(([^)]+)\))?",
        stmt_masked,
        flags=re.IGNORECASE,
    ):
        cname = _norm_ident(m_fk.group(1)) if m_fk.group(1) else ""
        local_cols = _parse_ident_list(m_fk.group(2))
        ref_tbl = _norm_ident(m_fk.group(4))
        ref_cols = _parse_ident_list(m_fk.group(5)) if m_fk.group(5) else []
        schema.foreign_keys.append(
            ForeignKeyDef(
                columns=local_cols,
                ref_table=ref_tbl,
                ref_columns=ref_cols,
                file=filename,
                line=start_line,
                constraint_name=cname,
            )
        )


def _parse_create_index_def(
    stmt_masked: str,
    idx_name: str,
    is_unique: bool,
    filename: str,
    start_line: int,
    summary: BundleSummary,
) -> None:
    m_on = re.search(rf"\bON\s+{QUAL_IDENT}\s*\(", stmt_masked, flags=re.IGNORECASE)
    if not m_on:
        return
    tbl = _norm_ident(m_on.group(2))
    open_idx = m_on.end() - 1
    close_idx = _extract_matching_paren(stmt_masked, open_idx)
    if close_idx == -1:
        return
    inner = stmt_masked[open_idx + 1 : close_idx]
    cols: list[str] = []
    has_expr = False
    for raw_part in _split_top_level_commas(inner):
        part = raw_part.strip()
        if not part:
            continue
        if "(" in part or ")" in part:
            has_expr = True
            cols.append(part.upper())
            continue
        part = re.sub(r"\s+(?:ASC|DESC)(?:\s+NULLS\s+(?:FIRST|LAST))?\s*$", "", part, flags=re.IGNORECASE)
        part = re.sub(r"\s+NULLS\s+(?:FIRST|LAST)\s*$", "", part, flags=re.IGNORECASE).strip()
        cols.append(_norm_ident(part))
    summary.index_defs.append(
        IndexDef(
            name=idx_name,
            table=tbl,
            columns=cols,
            unique=is_unique,
            file=filename,
            line=start_line,
            has_expression=has_expr,
        )
    )


def _parse_single_into_values(
    masked: str,
    raw_nc: str,
    pos: int,
) -> tuple[str, list[str] | None, list[str] | None, int] | None:
    """Parse `<tbl> [(cols)] VALUES (vals)` starting right after `INTO`.

    Returns (table_name, cols_or_none, values_or_none, next_pos) or None.
    """
    m_tbl = re.match(rf"\s*{QUAL_IDENT}", masked[pos:], flags=re.IGNORECASE)
    if not m_tbl:
        return None
    tbl = _norm_ident(m_tbl.group(2))
    cur = pos + m_tbl.end()
    n = len(masked)
    while cur < n and masked[cur].isspace():
        cur += 1

    cols: list[str] | None = None
    if cur < n and masked[cur] == "(":
        close_col = _extract_matching_paren(raw_nc, cur)
        if close_col == -1:
            return None
        cols = _parse_ident_list(raw_nc[cur + 1 : close_col])
        cur = close_col + 1
        while cur < n and masked[cur].isspace():
            cur += 1

    m_val = re.match(r"VALUES\s*\(", masked[cur:], flags=re.IGNORECASE)
    if not m_val:
        return tbl, cols, None, cur
    open_val = cur + m_val.end() - 1
    close_val = _extract_matching_paren(raw_nc, open_val)
    if close_val == -1:
        return tbl, cols, None, cur
    vals = [v.strip() for v in _split_top_level_commas(raw_nc[open_val + 1 : close_val])]
    return tbl, cols, vals, close_val + 1


def _record_insert_rows(
    stmt_masked: str,
    stmt_raw_nc: str,
    summary: BundleSummary,
    filename: str = "",
    start_line: int = 1,
) -> None:
    # INSERT ALL / INSERT FIRST multi-table or multi-row insert
    if re.match(r"^\s*INSERT\s+(?:ALL|FIRST)\b", stmt_masked, flags=re.IGNORECASE):
        depth = 0
        sel_pos = len(stmt_masked)
        for m in re.finditer(r"[()]|\bSELECT\b", stmt_masked, flags=re.IGNORECASE):
            tok = m.group(0).upper()
            if tok == "(":
                depth += 1
            elif tok == ")" and depth > 0:
                depth -= 1
            elif tok == "SELECT" and depth == 0:
                sel_pos = m.start()
                break
        prefix_masked = stmt_masked[:sel_pos]
        for m in re.finditer(r"\bINTO\b", prefix_masked, flags=re.IGNORECASE):
            parsed = _parse_single_into_values(prefix_masked, stmt_raw_nc[:sel_pos], m.end())
            if not parsed:
                continue
            tbl, cols, vals, _nxt = parsed
            summary.row_counts[tbl] = summary.row_counts.get(tbl, 0) + 1
            if vals is not None:
                line_no = start_line + stmt_masked.count("\n", 0, m.start())
                summary.next_insert_seq += 1
                summary.insert_rows.append(
                    InsertRow(
                        table=tbl,
                        columns=cols,
                        values=vals,
                        file=filename,
                        line=line_no,
                        seq=summary.next_insert_seq,
                    )
                )
        return

    # Standard INSERT INTO table [(cols)] VALUES (...)
    m = re.match(r"^\s*INSERT\s+INTO\b", stmt_masked, flags=re.IGNORECASE)
    if not m:
        return
    parsed = _parse_single_into_values(stmt_masked, stmt_raw_nc, m.end())
    if not parsed:
        return
    tbl, cols, vals, nxt = parsed
    if vals is not None:
        summary.row_counts[tbl] = summary.row_counts.get(tbl, 0) + 1
        summary.next_insert_seq += 1
        summary.insert_rows.append(
            InsertRow(
                table=tbl,
                columns=cols,
                values=vals,
                file=filename,
                line=start_line,
                seq=summary.next_insert_seq,
            )
        )
    elif re.search(r"\bSELECT\b", stmt_masked[nxt:], flags=re.IGNORECASE):
        summary.select_inserts[tbl] = summary.select_inserts.get(tbl, 0) + 1


def validate_file(
    path: Path,
    summary: BundleSummary,
    *,
    expected_encoding: str | None = None,
    suppress_gbk_warning: bool = False,
) -> list[Issue]:
    issues: list[Issue] = []
    fname = str(path)
    summary.files.append(fname)
    text, encoding, enc_issues = read_sql_file(path, expected_encoding=expected_encoding)
    issues.extend(enc_issues)
    summary.encodings[fname] = encoding
    if encoding == "gbk" and not suppress_gbk_warning:
        issues.append(
            Issue(
                severity="WARNING",
                code="ORC-E02",
                file=fname,
                line=1,
                message="File uses non-UTF-8 encoding (GBK). Ensure Windows runs with chcp 936 and NLS_LANG=SIMPLIFIED CHINESE_CHINA.ZHS16GBK.",
                hint="For cross-OS workflows, keep primary scripts in UTF-8 and generate a GBK mirror via `package_sql.py --encoding both` (or declare `--encoding gbk` mode).",
            )
        )
    if RE_CJK.search(text):
        summary.has_cjk = True
    if RE_ENCODING_NOTE.search(text):
        summary.has_encoding_note = True
    masked, raw_nc, string_literals = _scan_sql(text)

    # 1. Dialect redlines
    issues.extend(_check_dialect_rules(fname, text, masked, raw_nc, string_literals))

    # 2. Substitution variable check (&var without SET DEFINE OFF)
    issues.extend(_check_substitution_vars(fname, text, raw_nc))

    # 3. Parse units / statements
    units = _parse_units(text, masked, raw_nc)
    has_top_level_insert = False
    has_commit = False

    for unit in units:
        if unit.kind in ("PLSQL_DDL", "ANON_BLOCK"):
            if not unit.has_slash_after:
                if unit.kind == "PLSQL_DDL":
                    issues.append(
                        Issue(
                            severity="ERROR",
                            code="ORC-H01",
                            file=fname,
                            line=unit.end_line,
                            message=f"{unit.object_type} `{unit.name}` is not followed by a standalone `/` terminator line.",
                            hint="Add `/` on its own line immediately after `END;` so PL/SQL Developer Command Window compiles it.",
                        )
                    )
                else:
                    issues.append(
                        Issue(
                            severity="ERROR",
                            code="ORC-H02",
                            file=fname,
                            line=unit.end_line,
                            message="Anonymous PL/SQL block (`DECLARE`/`BEGIN...END;`) is not followed by a standalone `/` terminator line.",
                            hint="Add `/` on its own line immediately after `END;`.",
                        )
                    )

            # RAISE_APPLICATION_ERROR code range check
            for m in re.finditer(r"\bRAISE_APPLICATION_ERROR\s*\(\s*(-?\d+)", unit.masked_text, flags=re.IGNORECASE):
                err_code = int(m.group(1))
                if not (-20999 <= err_code <= -20000):
                    issues.append(
                        Issue(
                            severity="WARNING",
                            code="ORC-H07",
                            file=fname,
                            line=unit.start_line + unit.masked_text.count("\n", 0, m.start()),
                            message=f"RAISE_APPLICATION_ERROR code {err_code} is outside Oracle user-defined range -20999..-20000.",
                            hint="Use a code between -20999 and -20000.",
                        )
                    )

            # Record PL/SQL objects & check ORC-D16 / ORC-Q02 / ORC-D17
            if unit.kind == "PLSQL_DDL":
                _check_ident_len(issues, unit.object_type, unit.name, fname, unit.start_line)
                issues.extend(_check_plsql_id_synthesis(fname, unit))
                issues.extend(_check_sequence_mod_wrap(fname, unit))
                summary.plsql_units.append((fname, unit.start_line, unit.object_type, unit.name, unit.raw_no_comments))
                if unit.object_type == "PROCEDURE":
                    summary.procedures.append(unit.name)
                elif unit.object_type == "FUNCTION":
                    summary.functions.append(unit.name)
                elif unit.object_type == "TRIGGER":
                    summary.triggers.append(unit.name)
                    issues.extend(_check_trigger_body(fname, unit))
                elif unit.object_type in ("PACKAGE", "PACKAGE BODY"):
                    if unit.name not in summary.packages:
                        summary.packages.append(unit.name)

            # Anonymous block may contain COMMIT
            if unit.kind == "ANON_BLOCK" and re.search(r"\bCOMMIT\b", unit.masked_text, flags=re.IGNORECASE):
                has_commit = True
            continue

        # Ordinary SQL statements
        sm = unit.masked_text
        if re.search(r"\bMOD\s*\(", sm, flags=re.IGNORECASE):
            issues.extend(_check_sequence_mod_wrap(fname, unit))
        if re.match(r"^\s*COMMIT\b", sm, flags=re.IGNORECASE):
            has_commit = True

        # COMMENT ON TABLE / COLUMN
        if re.match(r"^\s*COMMENT\s+ON\s+(?:TABLE|COLUMN)\b", sm, flags=re.IGNORECASE):
            summary.comment_count += 1
            continue

        # CREATE SEQUENCE
        m_seq = re.match(rf"^\s*CREATE\s+SEQUENCE\s+{QUAL_IDENT}\b", sm, flags=re.IGNORECASE)
        if m_seq:
            seq_name = _norm_ident(m_seq.group(2))
            if seq_name not in summary.sequences:
                summary.sequences.append(seq_name)
            _check_ident_len(issues, "SEQUENCE", seq_name, fname, unit.start_line)
            continue

        # CREATE TABLE
        m_tbl = re.match(rf"^\s*CREATE\s+(?:GLOBAL\s+TEMPORARY\s+|PRIVATE\s+TEMPORARY\s+)?TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?{QUAL_IDENT}\b", sm, flags=re.IGNORECASE)
        if m_tbl:
            tbl = _norm_ident(m_tbl.group(2))
            _check_ident_len(issues, "TABLE", tbl, fname, unit.start_line)
            if tbl not in summary.tables:
                summary.tables.append(tbl)
            summary.row_counts.setdefault(tbl, 0)
            _parse_table_constraints(sm, summary, tbl, filename=fname, start_line=unit.start_line)
            pending = getattr(summary, "_pending_issues", None)
            if pending:
                issues.extend(pending)
                pending.clear()
            continue

        # ALTER TABLE ... ADD/MODIFY constraints
        m_alt = re.match(rf"^\s*ALTER\s+TABLE\s+{QUAL_IDENT}\b", sm, flags=re.IGNORECASE)
        if m_alt:
            tbl = _norm_ident(m_alt.group(2))
            for m_cn in re.finditer(rf"\bCONSTRAINT\s+({IDENT_PART})\b", sm, flags=re.IGNORECASE):
                _check_ident_len(issues, "Constraint", _norm_ident(m_cn.group(1)), fname, unit.start_line)
            if re.search(r"\bADD\b.*\bPRIMARY\s+KEY\b", sm, flags=re.IGNORECASE | re.DOTALL):
                summary.constraints["PRIMARY KEY"] += 1
                summary.tables_with_pk.add(tbl)
            if re.search(r"\bADD\b.*\bFOREIGN\s+KEY\b", sm, flags=re.IGNORECASE | re.DOTALL):
                summary.constraints["FOREIGN KEY"] += 1
            if re.search(r"\bADD\b.*\bCHECK\s*\(", sm, flags=re.IGNORECASE | re.DOTALL):
                summary.constraints["CHECK"] += 1
            if re.search(r"\bADD\b.*\bUNIQUE\b", sm, flags=re.IGNORECASE | re.DOTALL):
                summary.constraints["UNIQUE"] += 1
            if re.search(r"\bMODIFY\b.*\bNOT\s+NULL\b", sm, flags=re.IGNORECASE | re.DOTALL):
                summary.constraints["NOT NULL"] += 1
            _parse_alter_table_schema(sm, tbl, fname, unit.start_line, summary)
            continue

        # CREATE INDEX
        m_idx = re.match(rf"^\s*CREATE\s+(UNIQUE\s+|BITMAP\s+)?INDEX\s+{QUAL_IDENT}\b", sm, flags=re.IGNORECASE)
        if m_idx:
            is_unique = bool(m_idx.group(1) and m_idx.group(1).strip().upper() == "UNIQUE")
            idx_name = _norm_ident(m_idx.group(3))
            _check_ident_len(issues, "INDEX", idx_name, fname, unit.start_line)
            summary.indexes.append(idx_name)
            _parse_create_index_def(sm, idx_name, is_unique, fname, unit.start_line, summary)
            continue

        # CREATE VIEW
        m_view = re.match(rf"^\s*CREATE\s+(?:OR\s+REPLACE\s+)?(?:(?:NO)?FORCE\s+)?(?:(?:NON)?EDITIONABLE\s+)?VIEW\s+{QUAL_IDENT}\b", sm, flags=re.IGNORECASE)
        if m_view:
            v_name = _norm_ident(m_view.group(2))
            _check_ident_len(issues, "VIEW", v_name, fname, unit.start_line)
            summary.views.append(v_name)
            issues.extend(_check_view_statement(fname, unit, v_name))
            continue

        # INSERT statements
        if re.match(r"^\s*INSERT\b", sm, flags=re.IGNORECASE):
            has_top_level_insert = True
            _record_insert_rows(sm, unit.raw_no_comments, summary, filename=fname, start_line=unit.start_line)

    # 4. COMMIT check for scripts with top-level INSERT
    if has_top_level_insert and not has_commit:
        issues.append(
            Issue(
                severity="ERROR",
                code="ORC-H03",
                file=fname,
                line=1,
                message="Script contains INSERT statements without an explicit `COMMIT;`.",
                hint="Oracle does not auto-commit DML; append `COMMIT;` at the end of seed data scripts.",
            )
        )

    # 5. Dummy placeholder literal check inside INSERT scripts
    if has_top_level_insert:
        for start, _end, val in string_literals:
            low = val.strip().lower()
            if val.strip() in DUMMY_LITERALS or low in DUMMY_LITERALS:
                issues.append(
                    Issue(
                        severity="WARNING",
                        code="ORC-Q01",
                        file=fname,
                        line=_line_of(text, start),
                        message=f"Placeholder/dummy literal `'{val.strip()}'` detected in INSERT script.",
                        hint="Replace dummy names/values (e.g. 张三/李四/user1/test) with realistic domain data.",
                    )
                )

    return issues


def _check_bundle_completeness(
    summary: BundleSummary,
    min_rows: int,
    max_rows: int,
) -> tuple[list[Issue], list[str]]:
    issues: list[Issue] = []
    anchor_file = summary.files[0] if summary.files else "<bundle>"

    # Row count check per declared table (or inserted table)
    all_tables = list(dict.fromkeys(list(summary.tables) + list(summary.row_counts.keys())))
    for tbl in all_tables:
        count = summary.row_counts.get(tbl, 0)
        dyn = summary.select_inserts.get(tbl, 0)
        if count < min_rows or count > max_rows:
            note = f" (plus {dyn} INSERT...SELECT statement(s) not statically counted)" if dyn else ""
            issues.append(
                Issue(
                    severity="WARNING",
                    code="ORC-C01",
                    file=anchor_file,
                    line=1,
                    message=f"Table `{tbl}` has {count} INSERT row(s){note}, outside required range [{min_rows}, {max_rows}].",
                    hint=f"NWAFU practicum requires {min_rows}-{max_rows} realistic rows per table.",
                )
            )

    # Missing PK check
    for tbl in summary.tables:
        if tbl not in summary.tables_with_pk:
            issues.append(
                Issue(
                    severity="WARNING",
                    code="ORC-C03",
                    file=anchor_file,
                    line=1,
                    message=f"Table `{tbl}` has no detected PRIMARY KEY constraint.",
                    hint="Define an explicit `CONSTRAINT pk_<table> PRIMARY KEY (...)`.",
                )
            )

    # ORC-Q03: schema DDL with CREATE TABLE but 0 COMMENT ON TABLE/COLUMN statements
    if summary.tables and summary.comment_count == 0:
        issues.append(
            Issue(
                severity="WARNING",
                code="ORC-Q03",
                file=anchor_file,
                line=1,
                message=f"Schema defines {len(summary.tables)} table(s) but has 0 `COMMENT ON TABLE/COLUMN` statements.",
                hint="Add Chinese `COMMENT ON TABLE` and `COMMENT ON COLUMN` statements for maintainability and practicum grading.",
            )
        )

    # Required object categories check
    counts = {
        "tables": len(summary.tables),
        "constraints": sum(summary.constraints.values()),
        "indexes": len(summary.indexes),
        "views": len(summary.views),
        "procedures": len(summary.procedures),
        "triggers": len(summary.triggers),
    }
    missing = [cat for cat in REQUIRED_CATEGORIES if counts[cat] == 0]
    if missing:
        issues.append(
            Issue(
                severity="WARNING",
                code="ORC-C02",
                file=anchor_file,
                line=1,
                message=f"Missing required practicum object category(ies): {', '.join(missing)}.",
                hint="Deliver all 6 categories: tables, constraints, indexes, views, procedures, triggers.",
            )
        )
    return issues, missing


def _check_ddl_dml_semantics(summary: BundleSummary) -> list[Issue]:
    """Static cross-statement Oracle 19c checks:
    - ORC-D14: bare date-like literal into DATE/TIMESTAMP without TO_DATE/TO_TIMESTAMP/DATE '...' (ORA-01861)
    - ORC-D15: string literal UTF-8 byte/char length exceeding VARCHAR2/CHAR column size (ORA-12899)
    - ORC-I01: FK referencing non-existent parent table or column (ORA-00942/ORA-02270)
    - ORC-I02: duplicate literal PK tuple within INSERT rows (ORA-00001)
    - ORC-I03: child INSERT referencing missing parent key or inserted before parent row (ORA-02291)
    - ORC-I04: explicit CREATE [UNIQUE] INDEX duplicating PK or UNIQUE constraint column list (ORA-01408)
    """
    issues: list[Issue] = []

    # 1. ORC-I01: FK target table/column existence
    for tbl_name, schema in summary.schemas.items():
        if not schema.foreign_keys:
            continue
        for fk in schema.foreign_keys:
            parent = summary.schemas.get(fk.ref_table)
            if parent is None or not parent.declared:
                issues.append(
                    Issue(
                        severity="ERROR",
                        code="ORC-I01",
                        file=fk.file or schema.file,
                        line=fk.line or schema.line,
                        message=f"FOREIGN KEY on `{tbl_name}({', '.join(fk.columns)})` references non-existent parent table `{fk.ref_table}` (ORA-00942).",
                        hint="Verify the referenced table name spelling and ensure parent CREATE TABLE appears in the bundle.",
                    )
                )
                continue
            ref_cols = fk.ref_columns if fk.ref_columns else parent.primary_key
            if not ref_cols:
                issues.append(
                    Issue(
                        severity="ERROR",
                        code="ORC-I01",
                        file=fk.file or schema.file,
                        line=fk.line or schema.line,
                        message=f"FOREIGN KEY on `{tbl_name}({', '.join(fk.columns)})` omits referenced columns, but parent `{fk.ref_table}` has no PRIMARY KEY (ORA-02270).",
                        hint="Define a PRIMARY KEY on the parent table or explicitly specify REFERENCES parent(col).",
                    )
                )
                continue
            missing_ref = [c for c in ref_cols if c not in parent.columns]
            if missing_ref:
                issues.append(
                    Issue(
                        severity="ERROR",
                        code="ORC-I01",
                        file=fk.file or schema.file,
                        line=fk.line or schema.line,
                        message=f"FOREIGN KEY on `{tbl_name}({', '.join(fk.columns)})` references non-existent column(s) `{', '.join(missing_ref)}` in `{fk.ref_table}` (ORA-02270).",
                        hint="Fix the referenced column name(s) to match the parent table's CREATE TABLE definition.",
                    )
                )
                continue
            if len(fk.columns) != len(ref_cols):
                issues.append(
                    Issue(
                        severity="ERROR",
                        code="ORC-I01",
                        file=fk.file or schema.file,
                        line=fk.line or schema.line,
                        message=f"FOREIGN KEY column count mismatch: `{tbl_name}({', '.join(fk.columns)})` vs `{fk.ref_table}({', '.join(ref_cols)})` (ORA-02256).",
                        hint="Ensure the number of FK columns matches the referenced parent key columns.",
                    )
                )

    # 2. ORC-D14, ORC-D15, ORC-I02 & index parent keys for ORC-I03
    pk_index: dict[str, dict[tuple[tuple[str, str], ...], tuple[str, int, int]]] = {}
    uk_index: dict[tuple[str, tuple[str, ...]], dict[tuple[tuple[str, str], ...], int]] = {}
    dynamic_pk_tables: set[str] = {
        tbl for tbl, cnt in summary.select_inserts.items() if cnt > 0
    }
    row_col_maps: list[tuple[InsertRow, dict[str, str]]] = []

    for row in summary.insert_rows:
        schema = summary.schemas.get(row.table)
        if schema is None or not schema.declared:
            continue
        cols = row.columns if row.columns is not None else schema.column_order
        col_map = dict(zip(cols, row.values))
        row_col_maps.append((row, col_map))

        # ORC-D14 & ORC-D15 per column value
        for col_name, val_expr in col_map.items():
            col_def = schema.columns.get(col_name)
            if col_def is None:
                continue
            str_val = _extract_string_literal(val_expr)
            if str_val is None:
                continue

            if col_def.data_type in ("DATE", "TIMESTAMP") and RE_DATE_LIKE_LITERAL.match(str_val.strip()):
                issues.append(
                    Issue(
                        severity="ERROR",
                        code="ORC-D14",
                        file=row.file,
                        line=row.line,
                        message=f"Bare date literal `'{str_val}'` inserted into {col_def.data_type} column `{row.table}.{col_def.raw_name}` without TO_DATE/TO_TIMESTAMP/DATE literal (ORA-01861).",
                        hint="Wrap date strings in TO_DATE('YYYY-MM-DD', 'YYYY-MM-DD') or TO_TIMESTAMP(...) so NLS_DATE_FORMAT cannot break execution.",
                    )
                )

            if col_def.data_type in ("VARCHAR2", "VARCHAR", "CHAR", "NVARCHAR2", "NCHAR") and col_def.length is not None:
                if col_def.length_unit == "CHAR":
                    char_len = len(str_val)
                    if char_len > col_def.length:
                        issues.append(
                            Issue(
                                severity="ERROR",
                                code="ORC-D15",
                                file=row.file,
                                line=row.line,
                                message=f"String literal `'{str_val}'` ({char_len} char(s)) exceeds `{row.table}.{col_def.raw_name}` {col_def.data_type}({col_def.length} CHAR) (ORA-12899).",
                                hint=f"Shorten the value or widen `{col_def.raw_name}` to at least {col_def.data_type}({char_len} CHAR).",
                            )
                        )
                else:
                    byte_len = len(str_val.encode("utf-8"))
                    if byte_len > col_def.length:
                        issues.append(
                            Issue(
                                severity="ERROR",
                                code="ORC-D15",
                                file=row.file,
                                line=row.line,
                                message=f"String literal `'{str_val}'` ({len(str_val)} char(s), {byte_len} UTF-8 byte(s)) exceeds `{row.table}.{col_def.raw_name}` {col_def.data_type}({col_def.length} BYTE) (ORA-12899).",
                                hint=f"In AL32UTF8, Chinese characters take 3 bytes each; widen `{col_def.raw_name}` to {col_def.data_type}({byte_len}) or {col_def.data_type}({len(str_val)} CHAR).",
                            )
                        )

        # ORC-I02: duplicate literal PK tuple
        if schema.primary_key:
            seen = pk_index.setdefault(row.table, {})
            if all(pkc in col_map for pkc in schema.primary_key):
                pk_vals = [_parse_literal_key_value(col_map[pkc]) for pkc in schema.primary_key]
                if all(v is not None for v in pk_vals):
                    pk_key = tuple(v for v in pk_vals if v is not None)
                    if pk_key in seen:
                        prev_file, prev_line, _prev_seq = seen[pk_key]
                        disp = ", ".join(v[1] for v in pk_key)
                        issues.append(
                            Issue(
                                severity="ERROR",
                                code="ORC-I02",
                                file=row.file,
                                line=row.line,
                                message=f"Duplicate PRIMARY KEY value ({disp}) for `{row.table}({', '.join(schema.primary_key)})`; first seen at {prev_file}:{prev_line} (ORA-00001).",
                                hint="Ensure every INSERT row has a unique primary key value.",
                            )
                        )
                    else:
                        seen[pk_key] = (row.file, row.line, row.seq)
                else:
                    dynamic_pk_tables.add(row.table)
            else:
                dynamic_pk_tables.add(row.table)

        # Index literal UNIQUE key values for FK references targeting a UK
        for uk in schema.unique_keys:
            if all(uc in col_map for uc in uk):
                uk_vals = [_parse_literal_key_value(col_map[uc]) for uc in uk]
                if all(v is not None for v in uk_vals):
                    uk_key = tuple(v for v in uk_vals if v is not None)
                    uk_map = uk_index.setdefault((row.table, tuple(uk)), {})
                    uk_map.setdefault(uk_key, row.seq)

    # 3. ORC-I03: child FK referencing missing parent key or inserted BEFORE parent row
    for row, col_map in row_col_maps:
        schema = summary.schemas.get(row.table)
        if schema is None or not schema.foreign_keys:
            continue
        for fk in schema.foreign_keys:
            parent = summary.schemas.get(fk.ref_table)
            if parent is None or not parent.declared:
                continue
            ref_cols = fk.ref_columns if fk.ref_columns else parent.primary_key
            if not ref_cols or len(fk.columns) != len(ref_cols):
                continue
            if any(c not in parent.columns for c in ref_cols):
                continue
            if any(c not in col_map for c in fk.columns):
                continue
            raw_vals = [col_map[c] for c in fk.columns]
            if any(_is_null_literal(v) for v in raw_vals):
                continue
            lit_vals = [_parse_literal_key_value(v) for v in raw_vals]
            if any(v is None for v in lit_vals):
                continue
            fk_key = tuple(v for v in lit_vals if v is not None)
            disp = ", ".join(v[1] for v in fk_key)
            ref_tuple = tuple(ref_cols)

            if parent.primary_key and ref_tuple == tuple(parent.primary_key):
                if parent.name in dynamic_pk_tables:
                    continue
                parent_map = pk_index.get(parent.name, {})
                if fk_key not in parent_map:
                    issues.append(
                        Issue(
                            severity="ERROR",
                            code="ORC-I03",
                            file=row.file,
                            line=row.line,
                            message=f"Child INSERT into `{row.table}({', '.join(fk.columns)})` references missing parent key ({disp}) in `{parent.name}({', '.join(ref_cols)})` (ORA-02291).",
                            hint=f"Insert parent row ({disp}) into `{parent.name}` before inserting referencing child rows.",
                        )
                    )
                else:
                    p_file, p_line, p_seq = parent_map[fk_key]
                    if p_seq > row.seq:
                        issues.append(
                            Issue(
                                severity="ERROR",
                                code="ORC-I03",
                                file=row.file,
                                line=row.line,
                                message=f"Child INSERT into `{row.table}({', '.join(fk.columns)})` references parent key ({disp}) inserted later in `{parent.name}` at {p_file}:{p_line} (ORA-02291).",
                                hint=f"Reorder seed data so parent table `{parent.name}` INSERT rows appear before child table `{row.table}`.",
                            )
                        )
            elif any(ref_tuple == tuple(uk) for uk in parent.unique_keys):
                if summary.select_inserts.get(parent.name, 0) > 0:
                    continue
                parent_uk_map = uk_index.get((parent.name, ref_tuple), {})
                if fk_key not in parent_uk_map:
                    issues.append(
                        Issue(
                            severity="ERROR",
                            code="ORC-I03",
                            file=row.file,
                            line=row.line,
                            message=f"Child INSERT into `{row.table}({', '.join(fk.columns)})` references missing parent UNIQUE key ({disp}) in `{parent.name}({', '.join(ref_cols)})` (ORA-02291).",
                            hint=f"Insert parent row ({disp}) into `{parent.name}` before inserting referencing child rows.",
                        )
                    )
                elif parent_uk_map[fk_key] > row.seq:
                    issues.append(
                        Issue(
                            severity="ERROR",
                            code="ORC-I03",
                            file=row.file,
                            line=row.line,
                            message=f"Child INSERT into `{row.table}({', '.join(fk.columns)})` references parent UNIQUE key ({disp}) inserted later in `{parent.name}` (ORA-02291).",
                            hint=f"Reorder seed data so parent table `{parent.name}` INSERT rows appear before child table `{row.table}`.",
                        )
                    )

    # 4. ORC-I04: explicit index duplicating PK/UNIQUE column list (ORA-01408)
    for idx in summary.index_defs:
        if idx.has_expression or not idx.columns:
            continue
        schema = summary.schemas.get(idx.table)
        if schema is None or not schema.declared:
            continue
        idx_cols = tuple(idx.columns)
        if schema.primary_key and idx_cols == tuple(schema.primary_key):
            pk_label = f" ({schema.pk_name})" if schema.pk_name else ""
            issues.append(
                Issue(
                    severity="ERROR",
                    code="ORC-I04",
                    file=idx.file,
                    line=idx.line,
                    message=f"Index `{idx.name}` on `{idx.table}({', '.join(idx.columns)})` duplicates the automatic PRIMARY KEY{pk_label} index (ORA-01408).",
                    hint="Remove the redundant CREATE INDEX; Oracle automatically creates a unique index for PRIMARY KEY constraints.",
                )
            )
            continue
        for uk in schema.unique_keys:
            if idx_cols == tuple(uk):
                uk_name = schema.uk_names.get(tuple(uk), "")
                uk_label = f" ({uk_name})" if uk_name else ""
                issues.append(
                    Issue(
                        severity="ERROR",
                        code="ORC-I04",
                        file=idx.file,
                        line=idx.line,
                        message=f"Index `{idx.name}` on `{idx.table}({', '.join(idx.columns)})` duplicates the automatic UNIQUE constraint{uk_label} index (ORA-01408).",
                        hint="Remove the redundant CREATE INDEX; Oracle automatically creates a unique index for UNIQUE constraints.",
                    )
                )
                break

    return issues


def _check_relations_alignment(
    summary: BundleSummary,
    relations_path: Path,
) -> tuple[list[Issue], int]:
    """Cross-check DDL tables/columns/PK/FK against specs/relations.json."""
    issues: list[Issue] = []
    if not relations_path.is_file():
        raise FileNotFoundError(f"relations.json not found: {relations_path}")
    data = json.loads(relations_path.read_text(encoding="utf-8"))
    rel_list = data.get("relations") if isinstance(data, dict) else data
    if not isinstance(rel_list, list):
        raise ValueError(f"Invalid relations.json format in {relations_path}: expected object with 'relations' list.")

    anchor_file = summary.files[0] if summary.files else str(relations_path)
    spec_tables: set[str] = set()

    for rel in rel_list:
        rname = _norm_ident(str(rel["name"]))
        spec_tables.add(rname)
        rcols = [_norm_ident(str(c)) for c in rel.get("attributes", [])]
        schema = summary.schemas.get(rname)
        if schema is None or not schema.declared:
            issues.append(
                Issue(
                    severity="ERROR",
                    code="ORC-R01",
                    file=anchor_file,
                    line=1,
                    message=f"Table `{rname}` defined in `{relations_path.name}` is missing from SQL DDL (CREATE TABLE).",
                    hint=f"Add CREATE TABLE {rname} matching `{relations_path.name}`.",
                )
            )
            continue

        ddl_col_set = set(schema.column_order)
        spec_col_set = set(rcols)
        missing_cols = [c for c in rcols if c not in ddl_col_set]
        extra_cols = [c for c in schema.column_order if c not in spec_col_set]
        if missing_cols:
            issues.append(
                Issue(
                    severity="ERROR",
                    code="ORC-R01",
                    file=schema.file,
                    line=schema.line,
                    message=f"Table `{rname}` is missing column(s) declared in `{relations_path.name}`: {', '.join(missing_cols)}.",
                    hint="Align CREATE TABLE columns with relations.json.",
                )
            )
        if extra_cols:
            issues.append(
                Issue(
                    severity="WARNING",
                    code="ORC-R01",
                    file=schema.file,
                    line=schema.line,
                    message=f"Table `{rname}` has extra column(s) not listed in `{relations_path.name}`: {', '.join(extra_cols)}.",
                    hint="Update relations.json or remove unintended columns from CREATE TABLE.",
                )
            )

        rpk = [_norm_ident(str(c)) for c in rel.get("primary_key", [])]
        if rpk and schema.primary_key and rpk != schema.primary_key:
            issues.append(
                Issue(
                    severity="WARNING",
                    code="ORC-R02",
                    file=schema.file,
                    line=schema.line,
                    message=f"Table `{rname}` PRIMARY KEY mismatch: DDL ({', '.join(schema.primary_key)}) vs `{relations_path.name}` ({', '.join(rpk)}).",
                    hint="Align PRIMARY KEY columns between DDL and relations.json.",
                )
            )

        spec_fks = rel.get("foreign_keys", []) or []
        ddl_fk_sigs = {
            (
                tuple(fk.columns),
                fk.ref_table,
                tuple(
                    fk.ref_columns
                    if fk.ref_columns
                    else (summary.schemas[fk.ref_table].primary_key if fk.ref_table in summary.schemas else [])
                ),
            )
            for fk in schema.foreign_keys
        }
        for sfk in spec_fks:
            scols = tuple(_norm_ident(str(c)) for c in sfk.get("columns", []))
            sref_tbl = _norm_ident(str(sfk.get("ref_table", "")))
            sref_cols = tuple(_norm_ident(str(c)) for c in sfk.get("ref_columns", []))
            if (scols, sref_tbl, sref_cols) not in ddl_fk_sigs:
                issues.append(
                    Issue(
                        severity="WARNING",
                        code="ORC-R02",
                        file=schema.file,
                        line=schema.line,
                        message=f"Table `{rname}` missing FK declared in `{relations_path.name}`: ({', '.join(scols)}) -> {sref_tbl}({', '.join(sref_cols)}).",
                        hint="Add the matching FOREIGN KEY constraint to CREATE TABLE.",
                    )
                )

    for tbl_name in summary.tables:
        if tbl_name not in spec_tables:
            schema = summary.schemas.get(tbl_name)
            issues.append(
                Issue(
                    severity="WARNING",
                    code="ORC-R01",
                    file=schema.file if schema else anchor_file,
                    line=schema.line if schema else 1,
                    message=f"Table `{tbl_name}` exists in SQL DDL but is not listed in `{relations_path.name}`.",
                    hint="Confirm whether this table belongs in relations.json.",
                )
            )

    return issues, len(rel_list)


def _has_sibling_encoding_note(files: list[Path]) -> bool:
    """Check sibling Windows runner .bat/.cmd scripts for explicit NLS_LANG= settings."""
    checked_dirs: set[Path] = set()
    for f in files:
        parent = f.resolve().parent
        if parent in checked_dirs:
            continue
        checked_dirs.add(parent)
        try:
            entries = sorted(parent.iterdir())
        except OSError:
            continue
        for entry in entries:
            if not entry.is_file():
                continue
            low = entry.name.lower()
            if not low.endswith((".bat", ".cmd")):
                continue
            try:
                content, _enc, _issues = read_sql_file(entry)
            except OSError:
                continue
            if RE_ENCODING_NOTE.search(content):
                return True
    return False


def _check_bundle_encoding_hygiene(
    summary: BundleSummary,
    primary_files: list[Path],
) -> list[Issue]:
    issues: list[Issue] = []
    anchor_file = summary.files[0] if summary.files else "<bundle>"

    # Pure ASCII is compatible with both UTF-8 and GBK; ignore it (and invalid)
    # when checking for mixed encodings across a bundle.
    distinct_encodings = sorted(
        {enc for enc in summary.encodings.values() if enc not in ("invalid", "ascii")}
    )
    if len(distinct_encodings) > 1:
        detail = ", ".join(distinct_encodings)
        issues.append(
            Issue(
                severity="WARNING",
                code="ORC-E03",
                file=anchor_file,
                line=1,
                message=f"Mixed file encodings detected across SQL bundle: {detail}.",
                hint="Normalize all primary .sql files to one encoding (recommended: UTF-8, plus a GBK mirror under GBK/ via `package_sql.py --encoding both`).",
            )
        )

    if summary.has_cjk and not summary.has_encoding_note and not _has_sibling_encoding_note(primary_files):
        issues.append(
            Issue(
                severity="WARNING",
                code="ORC-E04",
                file=anchor_file,
                line=1,
                message="Chinese characters detected in SQL bundle with no NLS_LANG / encoding note or Windows runner script.",
                hint="Add an encoding/NLS_LANG comment or package with `package_sql.py --encoding both` to generate run_all.bat with explicit NLS_LANG.",
            )
        )

    return issues


def _discover_manifest(targets: Iterable[str]) -> tuple[Path | None, dict[str, object] | None]:
    """Locate sql_manifest.json in any target directory or its immediate parent."""
    candidates: list[Path] = []
    seen_cand: set[Path] = set()
    for raw in targets:
        p = Path(raw).expanduser().resolve()
        base_dir = p if p.is_dir() else p.parent
        for d in (base_dir, base_dir.parent):
            cand = d / "sql_manifest.json"
            if cand not in seen_cand:
                seen_cand.add(cand)
                candidates.append(cand)
    for cand in candidates:
        if cand.is_file():
            try:
                data = json.loads(cand.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    return cand, data
            except (OSError, json.JSONDecodeError):
                continue
    return None, None


def _manifest_file_encoding(
    file_path: Path,
    manifest_root: Path | None,
    manifest_data: dict[str, object] | None,
) -> str | None:
    if manifest_root is None or manifest_data is None:
        return None
    dist_files = manifest_data.get("dist_files")
    if not isinstance(dist_files, dict):
        return None
    try:
        rel = file_path.resolve().relative_to(manifest_root.resolve()).as_posix()
    except ValueError:
        return None
    entry = dist_files.get(rel)
    if isinstance(entry, dict):
        enc = entry.get("encoding")
        if isinstance(enc, str):
            return _normalize_expected_encoding(enc)
    elif isinstance(entry, str):
        return _normalize_expected_encoding(entry)
    return None


def _collect_sql_files_split(targets: Iterable[str]) -> tuple[list[Path], list[Path]]:
    """Collect SQL files, separating packager-generated GBK/ mirror files when UTF8/ or flat siblings exist."""
    files: list[Path] = []
    seen: set[Path] = set()
    for raw in targets:
        p = Path(raw).expanduser()
        if not p.exists():
            raise FileNotFoundError(f"Path not found: {p}")
        if p.is_dir():
            for child in sorted(p.rglob("*.sql")):
                rp = child.resolve()
                if rp not in seen:
                    seen.add(rp)
                    files.append(child)
        elif p.is_file():
            rp = p.resolve()
            if rp not in seen:
                seen.add(rp)
                files.append(p)
        else:
            raise ValueError(f"Unsupported path: {p}")

    # Build lookup of resolved files under any UTF8/ folder by (grandparent, filename)
    utf8_siblings: set[tuple[Path, str]] = set()
    for f in files:
        rp = f.resolve()
        if rp.parent.name.upper() == "UTF8":
            utf8_siblings.add((rp.parent.parent, rp.name.lower()))

    primary_files: list[Path] = []
    mirror_files: list[Path] = []
    for f in files:
        rp = f.resolve()
        if rp.parent.name.upper() == "GBK":
            # Case 1: paired with dist/UTF8/<name>
            if (rp.parent.parent, rp.name.lower()) in utf8_siblings:
                mirror_files.append(f)
                continue
            # Case 2: legacy paired with dist/<name>
            sibling = rp.parent.parent / rp.name
            if sibling in seen:
                mirror_files.append(f)
                continue
        primary_files.append(f)
    return primary_files, mirror_files


def _collect_sql_files(targets: Iterable[str]) -> list[Path]:
    primary, mirrors = _collect_sql_files_split(targets)
    return primary + mirrors


def _load_row_bounds(course_config: str | Path | None = None) -> tuple[int, int]:
    cfg = load_course_config(course_config)
    return cfg.rows_min, cfg.rows_max


def validate_paths(
    targets: list[str],
    min_rows: int | None = None,
    max_rows: int | None = None,
    check_bundle: bool = True,
    relations_path: str | Path | None = None,
    encoding_mode: str = "auto",
    course_config: str | Path | None = None,
) -> dict[str, object]:
    if min_rows is None or max_rows is None:
        cfg_min, cfg_max = _load_row_bounds(course_config)
        if min_rows is None:
            min_rows = cfg_min
        if max_rows is None:
            max_rows = cfg_max

    if encoding_mode not in VALID_ENCODING_MODES:
        raise ValueError(
            f"Unsupported encoding mode '{encoding_mode}'. Choose from: {', '.join(VALID_ENCODING_MODES)}"
        )

    primary_files, mirror_files = _collect_sql_files_split(targets)
    if not primary_files and not mirror_files:
        raise ValueError("No .sql files found.")

    manifest_path, manifest_data = _discover_manifest(targets)
    manifest_root = manifest_path.parent if manifest_path else None
    manifest_mode = (
        str(manifest_data.get("encoding_mode")).lower()
        if manifest_data and manifest_data.get("encoding_mode")
        else None
    )

    effective_mode = encoding_mode
    if effective_mode == "auto" and manifest_mode in ("utf8", "utf8-bom", "gbk", "both"):
        effective_mode = manifest_mode

    suppress_gbk_warning = effective_mode == "gbk"

    summary = BundleSummary()
    issues: list[Issue] = []
    for f in primary_files:
        manifest_enc = _manifest_file_encoding(f, manifest_root, manifest_data)
        exp_enc = manifest_enc
        if exp_enc is None:
            if effective_mode == "gbk":
                exp_enc = "gbk"
            elif effective_mode in ("utf8", "both"):
                exp_enc = "utf-8"
            elif effective_mode == "utf8-bom":
                exp_enc = "utf-8-bom"
        file_suppress_gbk = suppress_gbk_warning or (manifest_enc == "gbk")
        issues.extend(
            validate_file(
                f,
                summary,
                expected_encoding=exp_enc,
                suppress_gbk_warning=file_suppress_gbk,
            )
        )

    # Cross-statement / cross-file Oracle 19c semantic checks (always run)
    issues.extend(_check_ddl_dml_semantics(summary))
    issues.extend(_check_semantic_quality_rules(summary))

    # Optional relations.json cross-check
    relations_checked = False
    relations_count = 0
    if relations_path is not None:
        rel_issues, relations_count = _check_relations_alignment(
            summary, Path(relations_path).expanduser()
        )
        issues.extend(rel_issues)
        relations_checked = True

    # Still verify packager GBK/ mirror files decode cleanly without U+FFFD garble,
    # without double-counting rows/objects or triggering mixed-encoding noise.
    mirror_encodings: dict[str, str] = {}
    for mf in mirror_files:
        m_exp = _manifest_file_encoding(mf, manifest_root, manifest_data) or "gbk"
        _text, enc, enc_issues = read_sql_file(mf, expected_encoding=m_exp)
        mirror_encodings[str(mf)] = enc
        issues.extend(enc_issues)

    missing: list[str] = []
    if check_bundle:
        bundle_issues, missing = _check_bundle_completeness(summary, min_rows, max_rows)
        issues.extend(bundle_issues)
        issues.extend(_check_bundle_encoding_hygiene(summary, primary_files))

    error_count = sum(1 for i in issues if i.severity == "ERROR")
    warning_count = sum(1 for i in issues if i.severity == "WARNING")
    category_counts: dict[str, int] = {cat: 0 for cat in VALID_RULE_CATEGORIES}
    for i in issues:
        category_counts[i.category] = category_counts.get(i.category, 0) + 1

    all_encodings = dict(summary.encodings)
    all_encodings.update(mirror_encodings)

    return {
        "files": summary.files,
        "summary": {
            "error_count": error_count,
            "warning_count": warning_count,
            "category_counts": category_counts,
            "min_rows": min_rows,
            "max_rows": max_rows,
            "encoding_mode": effective_mode,
            "manifest_path": str(manifest_path) if manifest_path else None,
            "encodings": all_encodings,
            "mirror_files": [str(mf) for mf in mirror_files],
            "relations_checked": relations_checked,
            "relations_count": relations_count,
            "objects": {
                "tables": summary.tables,
                "constraints": summary.constraints,
                "indexes": summary.indexes,
                "views": summary.views,
                "procedures": summary.procedures,
                "functions": summary.functions,
                "triggers": summary.triggers,
                "packages": summary.packages,
            },
            "row_counts": summary.row_counts,
            "missing_categories": missing,
        },
        "issues": [asdict(i) for i in issues],
    }


def _print_text_report(result: dict[str, object]) -> None:
    s = result["summary"]
    objs = s["objects"]
    print(f"Scanned {len(result['files'])} SQL file(s):")
    print(
        f"  Objects: {len(objs['tables'])} tables, "
        f"{sum(objs['constraints'].values())} constraints, "
        f"{len(objs['indexes'])} indexes, "
        f"{len(objs['views'])} views, "
        f"{len(objs['procedures'])} procedures, "
        f"{len(objs['functions'])} functions, "
        f"{len(objs['triggers'])} triggers, "
        f"{len(objs['packages'])} packages"
    )
    if s["row_counts"]:
        rc = ", ".join(f"{k}={v}" for k, v in s["row_counts"].items())
        print(f"  Rows: {rc}")
    if s.get("encodings"):
        enc_counts: dict[str, int] = {}
        for enc in s["encodings"].values():
            enc_counts[enc] = enc_counts.get(enc, 0) + 1
        enc_str = ", ".join(f"{k}={v}" for k, v in sorted(enc_counts.items()))
        mirror_cnt = len(s.get("mirror_files") or [])
        mirror_note = f" (incl. {mirror_cnt} GBK/ mirror file(s))" if mirror_cnt else ""
        mode_note = f" [mode={s.get('encoding_mode', 'auto')}]"
        print(f"  Encodings{mode_note}: {enc_str}{mirror_note}")
    cat_counts = s.get("category_counts") or {}
    cat_summary = ", ".join(f"{k}={v}" for k, v in cat_counts.items() if v)
    cat_suffix = f" ({cat_summary})" if cat_summary else ""
    print(f"  Diagnostics: {s['error_count']} error(s), {s['warning_count']} warning(s){cat_suffix}")

    for item in result["issues"]:
        print(f"[{item['severity']}] [{item['category']}] {item['code']} {item['file']}:{item['line']} - {item['message']}")
        if item.get("hint"):
            print(f"    hint: {item['hint']}")


def main(argv: list[str] | None = None) -> int:
    ensure_utf8_stdio()
    parser = argparse.ArgumentParser(
        description="Static validator for NWAFU Oracle 19c + PL/SQL Developer SQL scripts."
    )
    parser.add_argument(
        "paths",
        nargs="+",
        help="One or more .sql files or directories containing .sql files.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Output structured JSON report.",
    )
    parser.add_argument(
        "--strict",
        action="store_true",
        help="Treat warnings as failures (exit code 2 when warnings exist and no errors).",
    )
    parser.add_argument(
        "--encoding",
        choices=VALID_ENCODING_MODES,
        default="auto",
        help="Encoding mode for decoding checks: auto (reads sql_manifest.json if present), utf8, utf8-bom, gbk, or both.",
    )
    parser.add_argument(
        "--course-config",
        default=None,
        help="Optional path to course.yaml override (overrides NWAFU_COURSE_CONFIG env var).",
    )
    parser.add_argument(
        "--min-rows",
        type=int,
        default=None,
        help="Minimum required INSERT rows per table (default: from config/course.yaml).",
    )
    parser.add_argument(
        "--max-rows",
        type=int,
        default=None,
        help="Maximum required INSERT rows per table (default: from config/course.yaml).",
    )
    parser.add_argument(
        "--no-bundle-checks",
        action="store_true",
        help="Skip cross-file completeness and row-count range checks.",
    )
    parser.add_argument(
        "--relations",
        default=None,
        help="Optional path to specs/relations.json to cross-check DDL tables, columns, PKs, and FKs.",
    )
    args = parser.parse_args(argv)

    try:
        result = validate_paths(
            args.paths,
            min_rows=args.min_rows,
            max_rows=args.max_rows,
            check_bundle=not args.no_bundle_checks,
            relations_path=args.relations,
            encoding_mode=args.encoding,
            course_config=args.course_config,
        )
    except Exception as exc:
        if args.json:
            print(json.dumps({"error": str(exc)}, ensure_ascii=False, indent=2))
        else:
            print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        _print_text_report(result)

    err_count = int(result["summary"]["error_count"])
    warn_count = int(result["summary"]["warning_count"])
    if err_count > 0:
        return 1
    if args.strict and warn_count > 0:
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
