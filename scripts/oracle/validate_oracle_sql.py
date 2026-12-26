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

DEFAULT_MIN_ROWS = 10
DEFAULT_MAX_ROWS = 20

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
    r"\b(?:NLS_LANG|AL32UTF8|ZHS16GBK|UTF-?8|UTF8-BOM|GBK|GB18030|CHCP\s+(?:65001|936))\b",
    flags=re.IGNORECASE,
)


def read_sql_file(path: Path) -> tuple[str, str, list[Issue]]:
    """Read a SQL file cleanly supporting UTF-8, UTF-8-BOM, and GBK fallback.

    Returns:
      (decoded_text, encoding_label, issues)
      encoding_label is one of: "utf-8", "utf-8-bom", "gbk", "invalid".
    """
    fname = str(path)
    raw = path.read_bytes()
    issues: list[Issue] = []

    if raw.startswith(codecs.BOM_UTF8):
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

    # Check for U+FFFD replacement characters already persisted in the file
    if "\ufffd" in text:
        for line_no, line in enumerate(text.splitlines(), start=1):
            if "\ufffd" in line:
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

    return text, encoding, issues


@dataclass
class Issue:
    severity: str  # "ERROR" | "WARNING"
    code: str
    file: str
    line: int
    message: str
    hint: str = ""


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
    """Split text on commas at parenthesis depth 0."""
    parts: list[str] = []
    depth = 0
    start = 0
    for idx, ch in enumerate(text):
        if ch == "(":
            depth += 1
        elif ch == ")" and depth > 0:
            depth -= 1
        elif ch == "," and depth == 0:
            parts.append(text[start:idx])
            start = idx + 1
    parts.append(text[start:])
    return parts


def _extract_matching_paren(text: str, open_idx: int) -> int:
    """Return index of matching ')' for '(' at open_idx, or -1."""
    depth = 0
    for i in range(open_idx, len(text)):
        if text[i] == "(":
            depth += 1
        elif text[i] == ")":
            depth -= 1
            if depth == 0:
                return i
    return -1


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
                    hint="To modify current row values, use a BEFORE ... FOR EACH ROW trigger and assign `:NEW.col := ...` directly; for cross-row logic, use a COMPOUND TRIGGER or package/statement trigger.",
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
                hint="Querying the triggering table in a row-level trigger fails on multi-row DML / INSERT...SELECT. Consider a COMPOUND TRIGGER or BEFORE trigger with :NEW/:OLD.",
            )
        )

    return issues


def _parse_table_constraints(stmt_masked: str, summary: BundleSummary, table_name: str) -> None:
    open_idx = stmt_masked.find("(")
    if open_idx == -1:
        return
    close_idx = _extract_matching_paren(stmt_masked, open_idx)
    if close_idx == -1:
        return
    inner = stmt_masked[open_idx + 1 : close_idx]
    for item in _split_top_level_commas(inner):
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


def _record_insert_rows(stmt_masked: str, summary: BundleSummary) -> None:
    # INSERT ALL / INSERT FIRST multi-table or multi-row insert
    if re.match(r"^\s*INSERT\s+(?:ALL|FIRST)\b", stmt_masked, flags=re.IGNORECASE):
        # Stop before final SELECT clause at paren depth 0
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
        prefix = stmt_masked[:sel_pos]
        for m in re.finditer(rf"\bINTO\s+{QUAL_IDENT}\b", prefix, flags=re.IGNORECASE):
            tbl = _norm_ident(m.group(2))
            summary.row_counts[tbl] = summary.row_counts.get(tbl, 0) + 1
        return

    # Standard INSERT INTO table ... VALUES (...)
    m = re.match(rf"^\s*INSERT\s+INTO\s+{QUAL_IDENT}\b", stmt_masked, flags=re.IGNORECASE)
    if not m:
        return
    tbl = _norm_ident(m.group(2))
    if re.search(r"\bVALUES\s*\(", stmt_masked[m.end() :], flags=re.IGNORECASE):
        summary.row_counts[tbl] = summary.row_counts.get(tbl, 0) + 1
    elif re.search(r"\bSELECT\b", stmt_masked[m.end() :], flags=re.IGNORECASE):
        summary.select_inserts[tbl] = summary.select_inserts.get(tbl, 0) + 1


def validate_file(path: Path, summary: BundleSummary) -> list[Issue]:
    issues: list[Issue] = []
    fname = str(path)
    summary.files.append(fname)
    text, encoding, enc_issues = read_sql_file(path)
    issues.extend(enc_issues)
    summary.encodings[fname] = encoding
    if encoding == "gbk":
        issues.append(
            Issue(
                severity="WARNING",
                code="ORC-E02",
                file=fname,
                line=1,
                message="File uses non-UTF-8 encoding (GBK). Ensure Windows runs with chcp 936 and NLS_LANG=SIMPLIFIED CHINESE_CHINA.ZHS16GBK.",
                hint="For cross-OS workflows, keep primary scripts in UTF-8 and generate a GBK mirror via `package_sql.py --encoding both`.",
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

            # Record PL/SQL objects
            if unit.kind == "PLSQL_DDL":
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
        if re.match(r"^\s*COMMIT\b", sm, flags=re.IGNORECASE):
            has_commit = True

        # CREATE TABLE
        m_tbl = re.match(rf"^\s*CREATE\s+(?:GLOBAL\s+TEMPORARY\s+|PRIVATE\s+TEMPORARY\s+)?TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?{QUAL_IDENT}\b", sm, flags=re.IGNORECASE)
        if m_tbl:
            tbl = _norm_ident(m_tbl.group(2))
            if tbl not in summary.tables:
                summary.tables.append(tbl)
            summary.row_counts.setdefault(tbl, 0)
            _parse_table_constraints(sm, summary, tbl)
            continue

        # ALTER TABLE ... ADD/MODIFY constraints
        m_alt = re.match(rf"^\s*ALTER\s+TABLE\s+{QUAL_IDENT}\b", sm, flags=re.IGNORECASE)
        if m_alt:
            tbl = _norm_ident(m_alt.group(2))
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
            continue

        # CREATE INDEX
        m_idx = re.match(rf"^\s*CREATE\s+(?:UNIQUE\s+|BITMAP\s+)?INDEX\s+{QUAL_IDENT}\b", sm, flags=re.IGNORECASE)
        if m_idx:
            summary.indexes.append(_norm_ident(m_idx.group(2)))
            continue

        # CREATE VIEW
        m_view = re.match(rf"^\s*CREATE\s+(?:OR\s+REPLACE\s+)?(?:(?:NO)?FORCE\s+)?(?:(?:NON)?EDITIONABLE\s+)?VIEW\s+{QUAL_IDENT}\b", sm, flags=re.IGNORECASE)
        if m_view:
            summary.views.append(_norm_ident(m_view.group(2)))
            continue

        # INSERT statements
        if re.match(r"^\s*INSERT\b", sm, flags=re.IGNORECASE):
            has_top_level_insert = True
            _record_insert_rows(sm, summary)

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


def _has_sibling_encoding_note(files: list[Path]) -> bool:
    """Check sibling Windows runner .bat/.cmd scripts or README files for NLS_LANG / encoding notes."""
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
            if not (low.endswith((".bat", ".cmd")) or low.startswith("readme")):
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

    distinct_encodings = sorted({enc for enc in summary.encodings.values() if enc != "invalid"})
    if len(distinct_encodings) > 1:
        detail = ", ".join(distinct_encodings)
        issues.append(
            Issue(
                severity="WARNING",
                code="ORC-E03",
                file=anchor_file,
                line=1,
                message=f"Mixed file encodings detected across SQL bundle: {detail}.",
                hint="Normalize all primary .sql files to one encoding (recommended: UTF-8, plus a GBK mirror under gbk/ via `package_sql.py --encoding both`).",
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
                hint="Add an encoding/NLS_LANG comment or package with `package_sql.py --encoding both` to generate run_windows_sqlplus.bat with explicit NLS_LANG.",
            )
        )

    return issues


def _collect_sql_files_split(targets: Iterable[str]) -> tuple[list[Path], list[Path]]:
    """Collect SQL files, separating packager-generated gbk/ mirror files when primary siblings exist."""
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

    primary_files: list[Path] = []
    mirror_files: list[Path] = []
    for f in files:
        rp = f.resolve()
        if rp.parent.name.lower() == "gbk":
            sibling = rp.parent.parent / rp.name
            if sibling in seen:
                mirror_files.append(f)
                continue
        primary_files.append(f)
    return primary_files, mirror_files


def _collect_sql_files(targets: Iterable[str]) -> list[Path]:
    primary, mirrors = _collect_sql_files_split(targets)
    return primary + mirrors


def validate_paths(
    targets: list[str],
    min_rows: int = DEFAULT_MIN_ROWS,
    max_rows: int = DEFAULT_MAX_ROWS,
    check_bundle: bool = True,
) -> dict[str, object]:
    primary_files, mirror_files = _collect_sql_files_split(targets)
    if not primary_files and not mirror_files:
        raise ValueError("No .sql files found.")

    summary = BundleSummary()
    issues: list[Issue] = []
    for f in primary_files:
        issues.extend(validate_file(f, summary))

    # Still verify packager gbk/ mirror files decode cleanly without U+FFFD garble,
    # without double-counting rows/objects or triggering mixed-encoding noise.
    mirror_encodings: dict[str, str] = {}
    for mf in mirror_files:
        _text, enc, enc_issues = read_sql_file(mf)
        mirror_encodings[str(mf)] = enc
        issues.extend(enc_issues)

    missing: list[str] = []
    if check_bundle:
        bundle_issues, missing = _check_bundle_completeness(summary, min_rows, max_rows)
        issues.extend(bundle_issues)
        issues.extend(_check_bundle_encoding_hygiene(summary, primary_files))

    error_count = sum(1 for i in issues if i.severity == "ERROR")
    warning_count = sum(1 for i in issues if i.severity == "WARNING")

    all_encodings = dict(summary.encodings)
    all_encodings.update(mirror_encodings)

    return {
        "files": summary.files,
        "summary": {
            "error_count": error_count,
            "warning_count": warning_count,
            "min_rows": min_rows,
            "max_rows": max_rows,
            "encodings": all_encodings,
            "mirror_files": [str(mf) for mf in mirror_files],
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
        mirror_note = f" (incl. {mirror_cnt} gbk/ mirror file(s))" if mirror_cnt else ""
        print(f"  Encodings: {enc_str}{mirror_note}")
    print(f"  Diagnostics: {s['error_count']} error(s), {s['warning_count']} warning(s)")

    for item in result["issues"]:
        print(f"[{item['severity']}] {item['code']} {item['file']}:{item['line']} - {item['message']}")
        if item.get("hint"):
            print(f"    hint: {item['hint']}")


def main(argv: list[str] | None = None) -> int:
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
        "--min-rows",
        type=int,
        default=DEFAULT_MIN_ROWS,
        help=f"Minimum required INSERT rows per table (default: {DEFAULT_MIN_ROWS}).",
    )
    parser.add_argument(
        "--max-rows",
        type=int,
        default=DEFAULT_MAX_ROWS,
        help=f"Maximum required INSERT rows per table (default: {DEFAULT_MAX_ROWS}).",
    )
    parser.add_argument(
        "--no-bundle-checks",
        action="store_true",
        help="Skip cross-file completeness and row-count range checks.",
    )
    args = parser.parse_args(argv)

    try:
        result = validate_paths(
            args.paths,
            min_rows=args.min_rows,
            max_rows=args.max_rows,
            check_bundle=not args.no_bundle_checks,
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
