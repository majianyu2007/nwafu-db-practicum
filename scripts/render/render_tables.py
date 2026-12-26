#!/usr/bin/env python3
"""SSOT Table Renderer for NWAFU Database Practicum (Typst, Markdown & Excel .xlsx).

Pure Python 3 stdlib CLI that renders QA-verified JSON specifications
(`dd.json` and `relations.json`) directly into:
  - Academic three-line Typst tables (`.typ`), breakable with repeating headers
  - Clean, aligned GitHub-Flavored Markdown tables (`.md`)
  - 5-sheet OOXML Excel workbook (`dd_tables.xlsx`) matching the live NWAFU
    Stage 1 Chaoxing submission format (`数据项`, `数据结构`, `数据流`, `数据存储`, `数据处理`)

Zero-drift SSOT:
  - Reuses the exact 5 official NWAFU Data Dictionary schemas & column headers
    from `references/official-docs/requirements-analysis-guide.md` and `scripts/qa/`.
  - Reuses Armstrong attribute-closure 2NF/3NF/BCNF verification from
    `scripts/qa/schema_checker.py` directly when rendering schema summaries.
  - Cross-references `dd.json` `data_items` (when `--dd` is provided) to enrich
    physical column Oracle 19c datatypes and descriptions without guessing.

Usage:
  python3 scripts/render/render_tables.py --dd dd.json --relations relations.json --format both --out-dir out/
  python3 scripts/render/render_tables.py --dd dd.json --format xlsx --out-dir out/
  python3 scripts/render/render_tables.py --dd dd.json --relations relations.json --format all --out-dir out/
  python3 scripts/render/render_tables.py --dd dd.json --format typst --standalone-typst --out-dir out/
  python3 scripts/render/render_tables.py --relations relations.json --format md --out-dir out/
"""

from __future__ import annotations

import argparse
import json
import math
import re
import sys
import unicodedata
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
QA_DIR = SCRIPT_DIR.parent / "qa"
if str(QA_DIR) not in sys.path:
    sys.path.insert(0, str(QA_DIR))

from schema_checker import RelationReport, check_er_and_relations  # noqa: E402

# ---------------------------------------------------------------------------
# Official NWAFU 5-table Data Dictionary specifications
# (aligned with references/official-docs/requirements-analysis-guide.md)
# ---------------------------------------------------------------------------

DD_TABLE_DEFS: list[dict[str, Any]] = [
    {
        "key": "data_items",
        "title": "数据项（DI-n）数据字典",
        "label": "tbl-dd-data-items",
        "md_heading": "数据项表（DI-n）",
        "headers": [
            "数据项编号",
            "数据项名",
            "数据项含义",
            "与其它数据项关系",
            "类型",
            "长度",
            "取值范围",
        ],
        "fields": ["id", "name", "meaning", "relation", "type", "length", "range"],
        "code_fields": {"id", "name", "type"},
        "typst_columns": ("0.82fr", "1.02fr", "1.64fr", "1.22fr", "0.90fr", "0.90fr", "1.24fr"),
        "typst_text_size": "8pt",
        "typst_inset_x": "3.5pt",
        "typst_align": ("center", "left", "left", "left", "center", "center", "left"),
        "md_align": ("center", "left", "left", "left", "center", "center", "left"),
    },
    {
        "key": "data_structures",
        "title": "数据结构（DS-n）数据字典",
        "label": "tbl-dd-data-structures",
        "md_heading": "数据结构表（DS-n）",
        "headers": ["数据结构编号", "数据结构名", "数据结构含义", "组成"],
        "fields": ["id", "name", "meaning", "composition"],
        "code_fields": {"id", "name"},
        "typst_columns": ("1.05fr", "1.75fr", "1.80fr", "2.60fr"),
        "typst_text_size": "8pt",
        "typst_inset_x": "4pt",
        "typst_align": ("center", "left", "left", "left"),
        "md_align": ("center", "left", "left", "left"),
    },
    {
        "key": "data_flows",
        "title": "数据流（Fn）数据字典",
        "label": "tbl-dd-data-flows",
        "md_heading": "数据流表（Fn）",
        "headers": [
            "数据流编号",
            "数据流名称",
            "简述",
            "数据流来源",
            "数据流去向",
            "数据流组成",
            "数据流量",
            "高峰流量",
        ],
        "fields": [
            "id",
            "name",
            "description",
            "source",
            "target",
            "composition",
            "volume",
            "peak_volume",
        ],
        "code_fields": {"id", "source", "target"},
        "typst_columns": ("0.74fr", "1.48fr", "1.64fr", "0.74fr", "0.74fr", "1.36fr", "0.70fr", "0.70fr"),
        "typst_text_size": "7.5pt",
        "typst_inset_x": "3pt",
        "typst_align": ("center", "left", "left", "center", "center", "left", "center", "center"),
        "md_align": ("center", "left", "left", "center", "center", "left", "center", "center"),
    },
    {
        "key": "processes",
        "title": "处理逻辑（Pn.m）数据字典",
        "label": "tbl-dd-processes",
        "md_heading": "处理逻辑表（Pn.m，仅限最底层基本处理）",
        "headers": [
            "处理逻辑编号",
            "处理逻辑名称",
            "简述",
            "输入的数据流",
            "处理",
            "输出的数据流",
            "处理频率",
        ],
        "fields": ["id", "name", "description", "inputs", "logic", "outputs", "frequency"],
        "code_fields": {"id"},
        "typst_columns": ("0.98fr", "1.00fr", "1.56fr", "0.98fr", "1.68fr", "0.98fr", "0.70fr"),
        "typst_text_size": "7.8pt",
        "typst_inset_x": "3.5pt",
        "typst_align": ("center", "left", "left", "center", "left", "center", "center"),
        "md_align": ("center", "left", "left", "center", "left", "center", "center"),
    },
    {
        "key": "data_stores",
        "title": "数据存储（Sn）数据字典",
        "label": "tbl-dd-data-stores",
        "md_heading": "数据存储表（Sn）",
        "headers": [
            "数据存储编号",
            "数据存储名称",
            "简述",
            "数据存储组成",
            "相关联的处理",
        ],
        "fields": ["id", "name", "description", "composition", "related_processes"],
        "code_fields": {"id"},
        "typst_columns": ("1.05fr", "1.15fr", "1.70fr", "1.75fr", "1.45fr"),
        "typst_text_size": "8pt",
        "typst_inset_x": "4pt",
        "typst_align": ("center", "left", "left", "left", "left"),
        "md_align": ("center", "left", "left", "left", "left"),
    },
]

# ---------------------------------------------------------------------------
# Escaping & formatting helpers
# ---------------------------------------------------------------------------

_TYPST_ESCAPE_TABLE = str.maketrans(
    {
        "\\": "\\\\",
        "#": "\\#",
        "$": "\\$",
        "<": "\\<",
        ">": "\\>",
        "*": "\\*",
        "_": "\\_",
        "~": "\\~",
        "@": "\\@",
        "[": "\\[",
        "]": "\\]",
        "`": "\\`",
    }
)

_LINE_START_MARKUP_RE = re.compile(r"^([=+\-])")
_LABEL_SLUG_RE = re.compile(r"[^a-z0-9]+")
_SOFT_BREAK_RE = re.compile(
    r"((?<=[A-Za-z0-9)}\u4e00-\u9fff])(?:\\_|[+,→])|(?<=[A-Za-z0-9)}\u4e00-\u9fff])(?<![\\/])/(?![\\/]))(?=[A-Za-z0-9\u4e00-\u9fff])"
)


def _clean_text(val: Any, *, empty: str = "—") -> str:
    if val is None:
        return empty
    if isinstance(val, bool):
        return "是" if val else "否"
    s = str(val).strip()
    return s if s else empty


def escape_typst_markup(text: Any) -> str:
    """Escape arbitrary text for safe use inside Typst content brackets `[...]`."""
    raw = str(text)
    raw = raw.replace("\r\n", "\n").replace("\r", "\n")
    lines = raw.split("\n")
    escaped_lines: list[str] = []
    for line in lines:
        esc = line.translate(_TYPST_ESCAPE_TABLE)
        # Prevent `//` inside text from opening a Typst line comment.
        esc = esc.replace("//", "\\/\\/")
        # Prevent leading `=`, `+`, `-` from triggering heading/list syntax in table cells.
        esc = _LINE_START_MARKUP_RE.sub(r"\\\1", esc)
        # Insert soft break hints after _, +, /, ,, → inside dense expressions.
        esc = _SOFT_BREAK_RE.sub(r"\1#sym.zws;", esc)
        escaped_lines.append(esc)
    return " #linebreak() ".join(escaped_lines)


def escape_typst_string(text: Any) -> str:
    """Escape arbitrary text for safe use inside a Typst double-quoted string literal."""
    s = str(text).replace("\r\n", " ").replace("\r", " ").replace("\n", " ")
    return s.replace("\\", "\\\\").replace('"', '\\"')


def typst_code_inline(text: Any) -> str:
    """Render an inline monospace token safely with zero-width break points."""
    s = _clean_text(text)
    if s == "—":
        return "[—]"
    return f'[#_ssot-code("{escape_typst_string(s)}")]'


def typst_content_cell(text: Any) -> str:
    s = _clean_text(text)
    return f"[{escape_typst_markup(s)}]"


def typst_constraint_cell(text: Any) -> str:
    """Keep multi-word SQL constraints like `NOT NULL` from splitting across lines."""
    s = _clean_text(text)
    esc = escape_typst_markup(s)
    esc = re.sub(r"\bNOT NULL\b", "#box[NOT NULL]", esc)
    esc = re.sub(r"\bPRIMARY KEY\b", "#box[PRIMARY KEY]", esc)
    return f"[{esc}]"


def escape_md_cell(text: Any) -> str:
    """Escape text for safe inclusion inside a GFM table cell."""
    s = _clean_text(text)
    s = s.replace("\r\n", "\n").replace("\r", "\n")
    s = s.replace("|", "\\|")
    s = s.replace("\n", "<br>")
    return s


def md_code_inline(text: Any) -> str:
    """Render an inline code span in Markdown, choosing backtick fence length safely."""
    s = _clean_text(text)
    if s == "—":
        return "—"
    s = s.replace("\r\n", " ").replace("\r", " ").replace("\n", " ")
    s_escaped = s.replace("|", "\\|")
    # Pick shortest backtick fence longer than any run inside `s`.
    runs = re.findall(r"`+", s_escaped)
    fence = "`" * (max((len(r) for r in runs), default=0) + 1)
    if s_escaped.startswith("`") or s_escaped.endswith("`"):
        return f"{fence} {s_escaped} {fence}"
    return f"{fence}{s_escaped}{fence}"


def _make_typst_label(prefix: str, name: str) -> str:
    slug = _LABEL_SLUG_RE.sub("-", name.lower()).strip("-") or "item"
    return f"{prefix}-{slug}"


def _build_dd_ref_index(dd: dict[str, Any] | None) -> dict[str, str]:
    """Map DI/DS/F/P/S IDs to their display names for optional `--expand-refs`."""
    idx: dict[str, str] = {}
    if not dd:
        return idx
    for key in ("data_items", "data_structures", "data_flows", "processes", "data_stores"):
        for row in dd.get(key, []) or []:
            if isinstance(row, dict) and row.get("id") and row.get("name"):
                idx[str(row["id"]).strip()] = str(row["name"]).strip()
    return idx


def _build_di_by_name(dd: dict[str, Any] | None) -> dict[str, dict[str, Any]]:
    """Map normalized lowercase DI names to `data_items` rows for schema enrichment."""
    result: dict[str, dict[str, Any]] = {}
    if not dd:
        return result
    for row in dd.get("data_items", []) or []:
        if isinstance(row, dict) and row.get("name"):
            result[str(row["name"]).strip().lower()] = row
    return result


def _format_list_value(
    val: Any,
    *,
    ref_index: dict[str, str],
    expand_refs: bool,
) -> str:
    if isinstance(val, list):
        items: list[str] = []
        for elem in val:
            tok = str(elem).strip()
            if not tok:
                continue
            if expand_refs and tok in ref_index:
                items.append(f"{tok}（{ref_index[tok]}）")
            else:
                items.append(tok)
        return "、".join(items) if items else "—"
    return _clean_text(val)


def _format_oracle_type(dtype: Any, length: Any) -> str:
    t = _clean_text(dtype, empty="")
    if not t or t in ("—", "-"):
        return "—"
    if "(" in t:
        return t
    ln = _clean_text(length, empty="")
    if not ln or ln in ("—", "-"):
        return t
    return f"{t}({ln})"


# ---------------------------------------------------------------------------
# Markdown table rendering
# ---------------------------------------------------------------------------


def _md_align_sep(align: str) -> str:
    if align == "center":
        return ":---:"
    if align == "right":
        return "---:"
    return "---"


def render_md_table(
    headers: list[str],
    rows: list[list[str]],
    aligns: tuple[str, ...] | None = None,
) -> str:
    """Render a clean, visually aligned GFM Markdown table."""
    ncols = len(headers)
    eff_aligns = aligns if aligns and len(aligns) == ncols else tuple("left" for _ in range(ncols))
    sep_row = [_md_align_sep(a) for a in eff_aligns]
    lines = [
        "| " + " | ".join(escape_md_cell(h) for h in headers) + " |",
        "| " + " | ".join(sep_row) + " |",
    ]
    for r in rows:
        lines.append("| " + " | ".join(r) + " |")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Typst table rendering helpers & standalone wrapper
# ---------------------------------------------------------------------------

TYPST_HELPER_BLOCK = """\
#let _ssot-code(s) = {
  let parts = ()
  let buf = ""
  for ch in s.clusters() {
    buf += ch
    if ch in ("_", ",", "+", "/", "→", ";") {
      parts.push(buf)
      buf = ""
    }
  }
  if buf != "" { parts.push(buf) }
  parts.map(p => raw(p)).join(sym.zws)
}
#let _ssot-three-line-table(
  columns: auto,
  align: left + horizon,
  text-size: 8pt,
  inset-x: 4pt,
  inset-y: 3.5pt,
  header: (),
  ..rows,
) = {
  let cells = rows.pos().map(r => {
    let row = if type(r) == array { r } else { (r,) }
    row.map(c => block(breakable: false, c))
  }).flatten()
  set par(first-line-indent: 0pt, justify: false, leading: 0.55em)
  set text(size: text-size)
  table(
    columns: columns,
    align: align,
    inset: (x: inset-x, y: inset-y),
    stroke: none,
    table.hline(stroke: 1.2pt),
    table.header(repeat: true, ..header.map(h => strong(h))),
    table.hline(stroke: 0.6pt),
    ..cells,
    table.hline(stroke: 1.2pt),
  )
}
#show figure.where(kind: table): set block(breakable: true)
#show figure.where(kind: table): set figure(supplement: [表])
#show figure.where(kind: table): set figure.caption(position: top)
#show figure.caption: it => block(sticky: true, it)
#show raw: set text(ligatures: false)
"""


def _typst_standalone_preamble(title: str, default_platform: str) -> str:
    """Emit a zero-dependency cross-platform Typst preamble matching starter.typ."""
    return f"""\
// Auto-generated standalone Typst document by scripts/render/render_tables.py
// Cross-platform font presets (override with `--input platform=windows|linux|source-han`)
#let _ssot-platform = sys.inputs.at("platform", default: "{escape_typst_string(default_platform)}")
#let _ssot-font-presets = (
  macos: (
    serif: ((name: "Times New Roman", covers: "latin-in-cjk"), "Songti SC", "STSong"),
    sans: ((name: "Times New Roman", covers: "latin-in-cjk"), "PingFang SC", "Heiti SC"),
    mono: ("Menlo", "DejaVu Sans Mono", "PingFang SC"),
  ),
  windows: (
    serif: ((name: "Times New Roman", covers: "latin-in-cjk"), "SimSun"),
    sans: ((name: "Times New Roman", covers: "latin-in-cjk"), "Microsoft YaHei", "SimHei"),
    mono: ("Consolas", "DejaVu Sans Mono", "Microsoft YaHei"),
  ),
  linux: (
    serif: ((name: "Liberation Serif", covers: "latin-in-cjk"), "Noto Serif CJK SC"),
    sans: ((name: "Liberation Sans", covers: "latin-in-cjk"), "Noto Sans CJK SC"),
    mono: ("DejaVu Sans Mono", "Noto Sans CJK SC"),
  ),
  "source-han": (
    serif: ((name: "Times New Roman", covers: "latin-in-cjk"), "Source Han Serif SC"),
    sans: ((name: "Times New Roman", covers: "latin-in-cjk"), "Source Han Sans SC"),
    mono: ("DejaVu Sans Mono", "Source Han Sans SC"),
  ),
)
#let _ssot-fonts = _ssot-font-presets.at(_ssot-platform, default: _ssot-font-presets.macos)

#set document(title: "{escape_typst_string(title)}")
#set page(
  paper: "a4",
  margin: (top: 2.2cm, bottom: 2.2cm, left: 2.0cm, right: 2.0cm),
  numbering: "1",
  header: align(right, text(size: 8.5pt, fill: luma(110))[{escape_typst_markup(title)}]),
  footer: context align(center, text(size: 8.5pt, fill: luma(110))[第 #counter(page).display("1") 页 / 共 #counter(page).final().first() 页]),
)
#set text(font: _ssot-fonts.serif, size: 10.5pt, lang: "zh", region: "cn", cjk-latin-spacing: auto)
#set par(leading: 0.75em, spacing: 0.8em, justify: true, first-line-indent: 0pt)
#show heading: it => {{
  set par(first-line-indent: 0pt, justify: false)
  set text(font: _ssot-fonts.sans, weight: "bold")
  block(above: 1.0em, below: 0.55em, sticky: true, it)
}}
#show figure.caption: it => {{
  set par(first-line-indent: 0pt, justify: false)
  set text(font: _ssot-fonts.sans, size: 9.5pt, fill: luma(60))
  [#strong[#it.supplement #context it.counter.display(it.numbering)] #h(0.4em) #it.body]
}}
#show raw: set text(font: _ssot-fonts.mono, size: 0.92em, ligatures: false)
"""


def _wrap_typst_figure_table(
    *,
    columns: tuple[str, ...],
    aligns: tuple[str, ...],
    headers: list[str],
    rows: list[list[str]],
    caption: str,
    label: str,
    text_size: str = "8pt",
    inset_x: str = "4pt",
    inset_y: str = "3.5pt",
    breakable: bool | None = None,
) -> str:
    cols_expr = "(" + ", ".join(columns) + ")"
    align_expr = "(" + ", ".join(f"{a} + horizon" for a in aligns) + ")"
    hdr_expr = "(" + ", ".join(f"[{escape_typst_markup(h)}]" for h in headers) + ",)"
    row_lines = []
    for r in rows:
        row_lines.append("    (" + ", ".join(r) + ",),")
    rows_body = "\n".join(row_lines) if row_lines else f"    ({', '.join('[—]' for _ in headers)},),"
    fig_block = (
        "#figure(\n"
        "  _ssot-three-line-table(\n"
        f"    columns: {cols_expr},\n"
        f"    align: {align_expr},\n"
        f"    text-size: {text_size},\n"
        f"    inset-x: {inset_x},\n"
        f"    inset-y: {inset_y},\n"
        f"    header: {hdr_expr},\n"
        f"{rows_body}\n"
        "  ),\n"
        f"  caption: [{escape_typst_markup(caption)}],\n"
        f") <{label}>\n"
    )
    is_breakable = (len(rows) > 14) if breakable is None else breakable
    if is_breakable:
        return fig_block
    indented = "\n".join("  " + line if line else "" for line in fig_block.rstrip().splitlines())
    return (
        "#[\n"
        "  #show figure.where(kind: table): set block(breakable: false)\n"
        f"{indented}\n"
        "]\n"
    )


# ---------------------------------------------------------------------------
# Data Dictionary (5 official tables) renderers
# ---------------------------------------------------------------------------


def _collect_explicit_di_constraints(row: dict[str, Any]) -> list[str]:
    """Collect explicit `约束规则` / `constraints` / `constraint` values from a DI row."""
    tokens: list[str] = []
    for explicit_key in ("约束规则", "constraints", "constraint"):
        val = row.get(explicit_key)
        if isinstance(val, list):
            for item in val:
                tok = _clean_text(item, empty="")
                if tok and tok not in ("—", "-"):
                    tokens.append(tok)
        elif val is not None:
            tok = _clean_text(val, empty="")
            if tok and tok not in ("—", "-"):
                tokens.append(tok)
    if row.get("primary_key") is True:
        tokens.append("主键")
    if row.get("nullable") is False:
        tokens.append("非空")
    if row.get("unique") is True:
        tokens.append("唯一")
    return list(dict.fromkeys(tokens))


def _resolve_di_relation_display(row: dict[str, Any]) -> str:
    """Resolve `与其它数据项关系` uniformly across `relation`, `constraints`, and `约束规则`."""
    rel = _clean_text(row.get("relation"), empty="")
    if rel in ("—", "-"):
        rel = ""
    explicit = _collect_explicit_di_constraints(row)
    if rel and explicit:
        return f"{rel}；{'、'.join(explicit)}"
    if rel:
        return rel
    if explicit:
        return "、".join(explicit)
    return "—"


def _dd_cell_value(
    row: dict[str, Any],
    field: str,
    ref_index: dict[str, str],
    expand_refs: bool,
    *,
    table_key: str = "",
) -> str:
    if table_key == "data_items" and field == "relation":
        return _resolve_di_relation_display(row)
    val = row.get(field)
    if isinstance(val, list):
        return _format_list_value(val, ref_index=ref_index, expand_refs=expand_refs)
    return _clean_text(val)


def render_dd_markdown(dd: dict[str, Any], *, expand_refs: bool = False) -> str:
    ref_index = _build_dd_ref_index(dd)
    parts = [
        "# 数据字典（五张官方标准二维表）",
        "",
        "> 由 `scripts/render/render_tables.py` 基于 SSOT `dd.json` 自动生成，请勿手工修改表格数据。",
        "",
    ]
    for spec in DD_TABLE_DEFS:
        raw_rows = dd.get(spec["key"], []) or []
        parts.append(f"## {spec['md_heading']}")
        parts.append("")
        md_rows: list[list[str]] = []
        for row in raw_rows:
            if not isinstance(row, dict):
                continue
            cells: list[str] = []
            for field in spec["fields"]:
                text = _dd_cell_value(row, field, ref_index, expand_refs, table_key=spec["key"])
                if field in spec["code_fields"]:
                    cells.append(md_code_inline(text))
                else:
                    cells.append(escape_md_cell(text))
            md_rows.append(cells)
        if not md_rows:
            md_rows.append(["—" for _ in spec["fields"]])
        parts.append(render_md_table(spec["headers"], md_rows, spec["md_align"]))
        parts.append("")
    return "\n".join(parts).rstrip() + "\n"


def render_dd_typst(
    dd: dict[str, Any],
    *,
    standalone: bool = False,
    platform: str = "macos",
    expand_refs: bool = False,
) -> str:
    ref_index = _build_dd_ref_index(dd)
    chunks: list[str] = []
    if standalone:
        chunks.append(_typst_standalone_preamble("数据字典（五张官方标准二维表）", platform))
    else:
        chunks.append(
            "// Auto-generated includable Typst fragment by scripts/render/render_tables.py\n"
            "// Labels: " + ", ".join(f"<{s['label']}>" for s in DD_TABLE_DEFS) + "\n"
        )
    chunks.append(TYPST_HELPER_BLOCK)

    if standalone:
        chunks.append("= 数据字典（五张官方标准二维表）\n")

    for spec in DD_TABLE_DEFS:
        raw_rows = dd.get(spec["key"], []) or []
        typ_rows: list[list[str]] = []
        for row in raw_rows:
            if not isinstance(row, dict):
                continue
            cells: list[str] = []
            for field in spec["fields"]:
                text = _dd_cell_value(row, field, ref_index, expand_refs, table_key=spec["key"])
                if field in spec["code_fields"]:
                    cells.append(typst_code_inline(text))
                else:
                    cells.append(typst_content_cell(text))
            typ_rows.append(cells)
        chunks.append(
            _wrap_typst_figure_table(
                columns=spec["typst_columns"],
                aligns=spec["typst_align"],
                headers=spec["headers"],
                rows=typ_rows,
                caption=spec["title"],
                label=spec["label"],
                text_size=spec.get("typst_text_size", "8pt"),
                inset_x=spec.get("typst_inset_x", "4pt"),
            )
        )
    return "\n".join(chunks).rstrip() + "\n"


# ---------------------------------------------------------------------------
# Zero-dependency OOXML Excel (.xlsx) 5-sheet Data Dictionary exporter
# (Live NWAFU Chaoxing Stage 1 sheet names & `数据项` column layout)
# ---------------------------------------------------------------------------

_XML_INVALID_CTRL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")

_DD_DEF_BY_KEY: dict[str, dict[str, Any]] = {spec["key"]: spec for spec in DD_TABLE_DEFS}

_XLSX_SHEET_SPECS: list[dict[str, Any]] = [
    {
        "key": "data_items",
        "sheet_name": "数据项",
        "headers": list(_DD_DEF_BY_KEY["data_items"]["headers"]),
        "aligns": tuple(_DD_DEF_BY_KEY["data_items"]["md_align"]),
        "min_widths": (12, 14, 18, 20, 12, 8, 16),
    },
    {
        "key": "data_structures",
        "sheet_name": "数据结构",
        "headers": list(_DD_DEF_BY_KEY["data_structures"]["headers"]),
        "aligns": tuple(_DD_DEF_BY_KEY["data_structures"]["md_align"]),
        "min_widths": (13, 16, 22, 28),
    },
    {
        "key": "data_flows",
        "sheet_name": "数据流",
        "headers": list(_DD_DEF_BY_KEY["data_flows"]["headers"]),
        "aligns": tuple(_DD_DEF_BY_KEY["data_flows"]["md_align"]),
        "min_widths": (12, 16, 22, 12, 12, 24, 12, 12),
    },
    {
        "key": "data_stores",
        "sheet_name": "数据存储",
        "headers": list(_DD_DEF_BY_KEY["data_stores"]["headers"]),
        "aligns": tuple(_DD_DEF_BY_KEY["data_stores"]["md_align"]),
        "min_widths": (13, 16, 24, 26, 20),
    },
    {
        "key": "processes",
        "sheet_name": "数据处理",
        "headers": list(_DD_DEF_BY_KEY["processes"]["headers"]),
        "aligns": tuple(_DD_DEF_BY_KEY["processes"]["md_align"]),
        "min_widths": (13, 16, 22, 14, 28, 14, 12),
    },
]


def _sanitize_xml_text(text: Any) -> str:
    """Remove XML 1.0 illegal control characters while preserving tabs and newlines."""
    s = str(text).replace("\r\n", "\n").replace("\r", "\n")
    return _XML_INVALID_CTRL_RE.sub("", s)


def _excel_col_letter(index_1based: int) -> str:
    """Convert a 1-based column index to Excel letters (1 -> A, 27 -> AA)."""
    letters: list[str] = []
    n = index_1based
    while n > 0:
        n, rem = divmod(n - 1, 26)
        letters.append(chr(65 + rem))
    return "".join(reversed(letters))


def _display_width(text: str) -> float:
    """Estimate Excel character-column width, counting CJK full-width chars as ~2.0."""
    width = 0.0
    for ch in text:
        if ch == "\t":
            width += 4.0
        elif unicodedata.east_asian_width(ch) in ("F", "W"):
            width += 2.05
        else:
            width += 1.0
    return width


def _resolve_di_constraints(row: dict[str, Any]) -> str:
    """Build the official `约束规则` column value from optional DD fields gracefully."""
    tokens: list[str] = _collect_explicit_di_constraints(row)

    rel = _clean_text(row.get("relation"), empty="")
    if rel and rel not in ("—", "-"):
        tokens.append(f"关系：{rel}")

    if not tokens:
        rng = _clean_text(row.get("range"), empty="")
        if "非空" in rng:
            tokens.append("非空")
        if "唯一" in rng:
            tokens.append("唯一")

    return "、".join(dict.fromkeys(tokens)) if tokens else "—"


def _extract_xlsx_sheet_rows(
    dd: dict[str, Any],
    spec: dict[str, Any],
    *,
    ref_index: dict[str, str],
    expand_refs: bool,
) -> list[list[str]]:
    raw_rows = dd.get(spec["key"], []) or []
    rows: list[list[str]] = []
    if spec["key"] == "data_items":
        for row in raw_rows:
            if not isinstance(row, dict):
                continue
            rows.append(
                [
                    _clean_text(row.get("id")),
                    _clean_text(row.get("name")),
                    _clean_text(row.get("meaning")),
                    _resolve_di_relation_display(row),
                    _clean_text(row.get("type")),
                    _clean_text(row.get("length")),
                    _clean_text(row.get("range")),
                ]
            )
    else:
        fields = _DD_DEF_BY_KEY[spec["key"]]["fields"]
        for row in raw_rows:
            if not isinstance(row, dict):
                continue
            rows.append(
                [_dd_cell_value(row, field, ref_index, expand_refs, table_key=spec["key"]) for field in fields]
            )
    if not rows:
        rows.append(["—" for _ in spec["headers"]])
    return rows


def _xml_bytes(root: ET.Element) -> bytes:
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def _build_xlsx_content_types(sheet_count: int) -> bytes:
    root = ET.Element(
        "Types",
        {"xmlns": "http://schemas.openxmlformats.org/package/2006/content-types"},
    )
    ET.SubElement(
        root,
        "Default",
        {
            "Extension": "rels",
            "ContentType": "application/vnd.openxmlformats-package.relationships+xml",
        },
    )
    ET.SubElement(root, "Default", {"Extension": "xml", "ContentType": "application/xml"})
    ET.SubElement(
        root,
        "Override",
        {
            "PartName": "/xl/workbook.xml",
            "ContentType": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml",
        },
    )
    ET.SubElement(
        root,
        "Override",
        {
            "PartName": "/xl/styles.xml",
            "ContentType": "application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml",
        },
    )
    for i in range(1, sheet_count + 1):
        ET.SubElement(
            root,
            "Override",
            {
                "PartName": f"/xl/worksheets/sheet{i}.xml",
                "ContentType": "application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml",
            },
        )
    return _xml_bytes(root)


def _build_xlsx_root_rels() -> bytes:
    root = ET.Element(
        "Relationships",
        {"xmlns": "http://schemas.openxmlformats.org/package/2006/relationships"},
    )
    ET.SubElement(
        root,
        "Relationship",
        {
            "Id": "rId1",
            "Type": "http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument",
            "Target": "xl/workbook.xml",
        },
    )
    return _xml_bytes(root)


def _build_xlsx_workbook(sheet_names: list[str]) -> bytes:
    root = ET.Element(
        "workbook",
        {
            "xmlns": "http://schemas.openxmlformats.org/spreadsheetml/2006/main",
            "xmlns:r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
        },
    )
    sheets = ET.SubElement(root, "sheets")
    for idx, name in enumerate(sheet_names, start=1):
        ET.SubElement(
            sheets,
            "sheet",
            {
                "name": _sanitize_xml_text(name),
                "sheetId": str(idx),
                "r:id": f"rId{idx}",
            },
        )
    return _xml_bytes(root)


def _build_xlsx_workbook_rels(sheet_count: int) -> bytes:
    root = ET.Element(
        "Relationships",
        {"xmlns": "http://schemas.openxmlformats.org/package/2006/relationships"},
    )
    for idx in range(1, sheet_count + 1):
        ET.SubElement(
            root,
            "Relationship",
            {
                "Id": f"rId{idx}",
                "Type": "http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet",
                "Target": f"worksheets/sheet{idx}.xml",
            },
        )
    ET.SubElement(
        root,
        "Relationship",
        {
            "Id": f"rId{sheet_count + 1}",
            "Type": "http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles",
            "Target": "styles.xml",
        },
    )
    return _xml_bytes(root)


def _build_xlsx_styles() -> bytes:
    """Create minimal OOXML styles: bold sage-green header, thin slate borders, CJK-friendly wrap.

    cellXfs indices:
      0 = default (required by OOXML)
      1 = header cell (bold, #E2EFE8 fill, stronger bottom border, center, wrap)
      2 = body left (thin border, wrap)
      3 = body center (thin border, wrap)
      4 = body left zebra (#F7FAF8 fill, thin border, wrap)
      5 = body center zebra (#F7FAF8 fill, thin border, wrap)
    """
    root = ET.Element(
        "styleSheet",
        {"xmlns": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"},
    )

    fonts = ET.SubElement(root, "fonts", {"count": "2"})
    f0 = ET.SubElement(fonts, "font")
    ET.SubElement(f0, "sz", {"val": "10"})
    ET.SubElement(f0, "color", {"rgb": "FF1F2937"})
    ET.SubElement(f0, "name", {"val": "Microsoft YaHei"})
    f1 = ET.SubElement(fonts, "font")
    ET.SubElement(f1, "b")
    ET.SubElement(f1, "sz", {"val": "10.5"})
    ET.SubElement(f1, "color", {"rgb": "FF1E3A2F"})
    ET.SubElement(f1, "name", {"val": "Microsoft YaHei"})

    fills = ET.SubElement(root, "fills", {"count": "4"})
    # Fills 0 (none) and 1 (gray125) are mandatory per ECMA-376.
    fill0 = ET.SubElement(fills, "fill")
    ET.SubElement(fill0, "patternFill", {"patternType": "none"})
    fill1 = ET.SubElement(fills, "fill")
    ET.SubElement(fill1, "patternFill", {"patternType": "gray125"})
    fill2 = ET.SubElement(fills, "fill")
    pf2 = ET.SubElement(fill2, "patternFill", {"patternType": "solid"})
    ET.SubElement(pf2, "fgColor", {"rgb": "FFE2EFE8"})
    ET.SubElement(pf2, "bgColor", {"indexed": "64"})
    fill3 = ET.SubElement(fills, "fill")
    pf3 = ET.SubElement(fill3, "patternFill", {"patternType": "solid"})
    ET.SubElement(pf3, "fgColor", {"rgb": "FFF7FAF8"})
    ET.SubElement(pf3, "bgColor", {"indexed": "64"})

    borders = ET.SubElement(root, "borders", {"count": "3"})
    b0 = ET.SubElement(borders, "border")
    for side in ("left", "right", "top", "bottom", "diagonal"):
        ET.SubElement(b0, side)
    b1 = ET.SubElement(borders, "border")
    for side in ("left", "right", "top", "bottom"):
        s = ET.SubElement(b1, side, {"style": "thin"})
        ET.SubElement(s, "color", {"rgb": "FFCBD5E1"})
    ET.SubElement(b1, "diagonal")
    b2 = ET.SubElement(borders, "border")
    for side in ("left", "right", "top"):
        s = ET.SubElement(b2, side, {"style": "thin"})
        ET.SubElement(s, "color", {"rgb": "FF94A3B8"})
    sb = ET.SubElement(b2, "bottom", {"style": "medium"})
    ET.SubElement(sb, "color", {"rgb": "FF2F6B4F"})
    ET.SubElement(b2, "diagonal")

    cell_style_xfs = ET.SubElement(root, "cellStyleXfs", {"count": "1"})
    ET.SubElement(
        cell_style_xfs,
        "xf",
        {"numFmtId": "0", "fontId": "0", "fillId": "0", "borderId": "0"},
    )

    cell_xfs = ET.SubElement(root, "cellXfs", {"count": "6"})
    ET.SubElement(
        cell_xfs,
        "xf",
        {"numFmtId": "0", "fontId": "0", "fillId": "0", "borderId": "0", "xfId": "0"},
    )
    xf_hdr = ET.SubElement(
        cell_xfs,
        "xf",
        {
            "numFmtId": "0",
            "fontId": "1",
            "fillId": "2",
            "borderId": "2",
            "xfId": "0",
            "applyFont": "1",
            "applyFill": "1",
            "applyBorder": "1",
            "applyAlignment": "1",
        },
    )
    ET.SubElement(
        xf_hdr,
        "alignment",
        {"horizontal": "center", "vertical": "center", "wrapText": "1"},
    )

    body_defs = (
        ("0", "left"),
        ("0", "center"),
        ("3", "left"),
        ("3", "center"),
    )
    for fill_id, horiz in body_defs:
        attrs = {
            "numFmtId": "0",
            "fontId": "0",
            "fillId": fill_id,
            "borderId": "1",
            "xfId": "0",
            "applyFont": "1",
            "applyBorder": "1",
            "applyAlignment": "1",
        }
        if fill_id != "0":
            attrs["applyFill"] = "1"
        xf = ET.SubElement(cell_xfs, "xf", attrs)
        ET.SubElement(
            xf,
            "alignment",
            {"horizontal": horiz, "vertical": "center", "wrapText": "1"},
        )

    cell_styles = ET.SubElement(root, "cellStyles", {"count": "1"})
    ET.SubElement(cell_styles, "cellStyle", {"name": "Normal", "xfId": "0", "builtinId": "0"})
    return _xml_bytes(root)


def _compute_col_widths(
    headers: list[str],
    rows: list[list[str]],
    min_widths: tuple[float, ...],
) -> list[float]:
    widths: list[float] = []
    for c_idx, hdr in enumerate(headers):
        max_w = _display_width(hdr) + 3.0
        for row in rows:
            cell = row[c_idx] if c_idx < len(row) else ""
            for line in cell.split("\n"):
                max_w = max(max_w, _display_width(line) + 3.0)
        min_w = min_widths[c_idx] if c_idx < len(min_widths) else 10.0
        widths.append(round(min(max(max_w, min_w), 56.0), 2))
    return widths


def _estimate_row_height(row: list[str], col_widths: list[float]) -> float:
    max_lines = 1
    for c_idx, text in enumerate(row):
        eff_w = max(col_widths[c_idx] - 2.5, 6.0)
        total_lines = 0
        for seg in text.split("\n"):
            seg_w = _display_width(seg)
            total_lines += max(1, math.ceil(seg_w / eff_w))
        max_lines = max(max_lines, total_lines)
    return round(min(max(20.0, max_lines * 15.5 + 6.0), 240.0), 1)


def _append_inline_str_cell(parent: ET.Element, ref: str, text: str, style_idx: str) -> None:
    cell = ET.SubElement(parent, "c", {"r": ref, "t": "inlineStr", "s": style_idx})
    is_el = ET.SubElement(cell, "is")
    t_el = ET.SubElement(is_el, "t")
    cleaned = _sanitize_xml_text(text)
    if cleaned != cleaned.strip() or "\n" in cleaned or "\t" in cleaned:
        t_el.set("xml:space", "preserve")
    t_el.text = cleaned


def _build_xlsx_worksheet(
    headers: list[str],
    rows: list[list[str]],
    *,
    aligns: tuple[str, ...],
    min_widths: tuple[float, ...],
    selected: bool,
) -> bytes:
    ncols = len(headers)
    total_rows = 1 + len(rows)
    last_col = _excel_col_letter(ncols)
    col_widths = _compute_col_widths(headers, rows, min_widths)

    root = ET.Element(
        "worksheet",
        {"xmlns": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"},
    )
    ET.SubElement(root, "dimension", {"ref": f"A1:{last_col}{total_rows}"})

    sheet_views = ET.SubElement(root, "sheetViews")
    sv_attrs = {"workbookViewId": "0"}
    if selected:
        sv_attrs["tabSelected"] = "1"
    sv = ET.SubElement(sheet_views, "sheetView", sv_attrs)
    ET.SubElement(
        sv,
        "pane",
        {
            "ySplit": "1",
            "topLeftCell": "A2",
            "activePane": "bottomLeft",
            "state": "frozen",
        },
    )
    ET.SubElement(
        sv,
        "selection",
        {"pane": "bottomLeft", "activeCell": "A2", "sqref": "A2"},
    )

    ET.SubElement(root, "sheetFormatPr", {"defaultRowHeight": "20"})

    cols_el = ET.SubElement(root, "cols")
    for idx, w in enumerate(col_widths, start=1):
        ET.SubElement(
            cols_el,
            "col",
            {"min": str(idx), "max": str(idx), "width": str(w), "customWidth": "1"},
        )

    sheet_data = ET.SubElement(root, "sheetData")

    hdr_row = ET.SubElement(
        sheet_data,
        "row",
        {"r": "1", "ht": "28", "customHeight": "1"},
    )
    for c_idx, hdr in enumerate(headers, start=1):
        _append_inline_str_cell(hdr_row, f"{_excel_col_letter(c_idx)}1", hdr, "1")

    for r_idx, row in enumerate(rows, start=2):
        zebra = (r_idx % 2) == 1
        row_ht = _estimate_row_height(row, col_widths)
        row_el = ET.SubElement(
            sheet_data,
            "row",
            {"r": str(r_idx), "ht": str(row_ht), "customHeight": "1"},
        )
        for c_idx in range(1, ncols + 1):
            val = row[c_idx - 1] if c_idx - 1 < len(row) else "—"
            align = aligns[c_idx - 1] if c_idx - 1 < len(aligns) else "left"
            if align == "center":
                style_idx = "5" if zebra else "3"
            else:
                style_idx = "4" if zebra else "2"
            _append_inline_str_cell(row_el, f"{_excel_col_letter(c_idx)}{r_idx}", val, style_idx)

    ET.SubElement(root, "autoFilter", {"ref": f"A1:{last_col}{total_rows}"})
    ET.SubElement(
        root,
        "pageMargins",
        {"left": "0.5", "right": "0.5", "top": "0.6", "bottom": "0.6", "header": "0.3", "footer": "0.3"},
    )
    ET.SubElement(
        root,
        "pageSetup",
        {"orientation": "landscape", "fitToWidth": "1", "fitToHeight": "0"},
    )
    return _xml_bytes(root)


def render_dd_xlsx(
    dd: dict[str, Any],
    out_path: Path,
    *,
    expand_refs: bool = False,
) -> Path:
    """Write a pure-stdlib 5-sheet OOXML Excel workbook (`dd_tables.xlsx`)."""
    ref_index = _build_dd_ref_index(dd)
    sheet_names = [s["sheet_name"] for s in _XLSX_SHEET_SPECS]
    fixed_dt = (2026, 1, 1, 0, 0, 0)

    def _write_part(zf: zipfile.ZipFile, arcname: str, payload: bytes) -> None:
        info = zipfile.ZipInfo(filename=arcname, date_time=fixed_dt)
        info.compress_type = zipfile.ZIP_DEFLATED
        zf.writestr(info, payload)

    with zipfile.ZipFile(out_path, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        _write_part(zf, "[Content_Types].xml", _build_xlsx_content_types(len(_XLSX_SHEET_SPECS)))
        _write_part(zf, "_rels/.rels", _build_xlsx_root_rels())
        _write_part(zf, "xl/workbook.xml", _build_xlsx_workbook(sheet_names))
        _write_part(zf, "xl/_rels/workbook.xml.rels", _build_xlsx_workbook_rels(len(_XLSX_SHEET_SPECS)))
        _write_part(zf, "xl/styles.xml", _build_xlsx_styles())
        for idx, spec in enumerate(_XLSX_SHEET_SPECS, start=1):
            rows = _extract_xlsx_sheet_rows(dd, spec, ref_index=ref_index, expand_refs=expand_refs)
            ws_xml = _build_xlsx_worksheet(
                spec["headers"],
                rows,
                aligns=spec["aligns"],
                min_widths=spec["min_widths"],
                selected=(idx == 1),
            )
            _write_part(zf, f"xl/worksheets/sheet{idx}.xml", ws_xml)
    return out_path


def _extract_column_meta(rel: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Support optional `column_specs` (dict) or `columns` (list[dict]) in relations.json."""
    meta: dict[str, dict[str, Any]] = {}
    col_specs = rel.get("column_specs")
    if isinstance(col_specs, dict):
        for k, v in col_specs.items():
            if isinstance(v, dict):
                meta[str(k).strip()] = v
    cols_list = rel.get("columns")
    if isinstance(cols_list, list):
        for item in cols_list:
            if isinstance(item, dict) and item.get("name"):
                meta[str(item["name"]).strip()] = item
    return meta


def _collect_fk_maps(rel: dict[str, Any]) -> tuple[set[str], dict[str, list[str]], list[str]]:
    fk_cols: set[str] = set()
    fk_by_col: dict[str, list[str]] = {}
    fk_summaries: list[str] = []
    for fk in rel.get("foreign_keys", []) or []:
        if not isinstance(fk, dict):
            continue
        cols = [str(c).strip() for c in (fk.get("columns") or []) if str(c).strip()]
        ref_tbl = str(fk.get("ref_table", "")).strip()
        ref_cols = [str(c).strip() for c in (fk.get("ref_columns") or []) if str(c).strip()]
        if not cols or not ref_tbl or not ref_cols:
            continue
        fk_desc = f"{', '.join(cols)} → {ref_tbl}({', '.join(ref_cols)})"
        fk_summaries.append(fk_desc)
        for col, ref_col in zip(cols, ref_cols):
            fk_cols.add(col)
            fk_by_col.setdefault(col, []).append(f"FK → {ref_tbl}({ref_col})")
    return fk_cols, fk_by_col, fk_summaries


def _collect_unique_maps(rel: dict[str, Any]) -> tuple[set[str], dict[str, list[str]]]:
    single_uk: set[str] = set()
    composite_uk_notes: dict[str, list[str]] = {}
    for uk in rel.get("unique_keys", []) or []:
        if not isinstance(uk, list):
            continue
        cols = [str(c).strip() for c in uk if str(c).strip()]
        if len(cols) == 1:
            single_uk.add(cols[0])
        elif len(cols) > 1:
            note = f"UK({', '.join(cols)})"
            for c in cols:
                composite_uk_notes.setdefault(c, []).append(note)
    return single_uk, composite_uk_notes


def _split_constraint_tokens(text: str) -> list[str]:
    """Split a compound constraint string on top-level separators without breaking parens."""
    tokens: list[str] = []
    buf: list[str] = []
    depth = 0
    for ch in text:
        if ch in "(（":
            depth += 1
            buf.append(ch)
        elif ch in ")）":
            depth = max(0, depth - 1)
            buf.append(ch)
        elif depth == 0 and ch in "、,，;；":
            tok = "".join(buf).strip()
            if tok and tok not in ("—", "-"):
                tokens.append(tok)
            buf = []
        else:
            buf.append(ch)
    tail = "".join(buf).strip()
    if tail and tail not in ("—", "-"):
        tokens.append(tail)
    return tokens


def _canonical_constraint_key(token: str) -> str:
    """Normalize a single constraint token so equivalent declarations deduplicate cleanly."""
    t = re.sub(r"\s+", " ", token.strip())
    t = t.replace("（", "(").replace("）", ")")
    t = t.replace("->", "→").replace("=>", "→")
    t = re.sub(r"\s*→\s*", " → ", t)
    t = re.sub(r"\s*,\s*", ",", t)
    t = re.sub(r"\(\s+", "(", t)
    t = re.sub(r"\s+\)", ")", t)
    up = t.upper()
    if up in ("PRIMARY KEY", "PK"):
        return "PK"
    if up in ("NOT NULL", "NN", "NON-NULL", "非空"):
        return "NOT NULL"
    if up in ("UNIQUE", "UQ", "UK", "唯一"):
        return "UNIQUE"
    if up.startswith("CHECK("):
        return "CHECK " + up[5:]
    if up.startswith("CHECK "):
        return "CHECK " + up[6:].strip()
    if up.startswith("UK(") or up.startswith("UQ(") or up.startswith("UNIQUE("):
        inner = up[up.index("("):]
        return "UK" + inner
    if up.startswith("FK → ") or up.startswith("FK→"):
        return "FK → " + re.sub(r"^FK\s*→\s*", "", up)
    if up.startswith("DEFAULT "):
        return "DEFAULT " + up[8:].strip()
    return up


def _dedup_constraint_tokens(tokens: list[str]) -> list[str]:
    """Expand compound constraint strings and deduplicate PK/FK/NOT NULL/UK/CHECK/DEFAULT."""
    seen: set[str] = set()
    out: list[str] = []
    for raw in tokens:
        for tok in _split_constraint_tokens(str(raw)):
            key = _canonical_constraint_key(tok)
            if not key or key in seen:
                continue
            seen.add(key)
            out.append(tok)
    return out


def _format_constraints_and_meta(
    col: str,
    rel: dict[str, Any],
    *,
    pk_set: set[str],
    fk_by_col: dict[str, list[str]],
    single_uk: set[str],
    composite_uk_notes: dict[str, list[str]],
    col_meta: dict[str, Any],
    di_row: dict[str, Any] | None,
) -> tuple[str, str, str]:
    """Return `(oracle_type, constraints, description)` for a physical column."""
    # Oracle 19c type: explicit column_specs > matching DD data_item > "—"
    if col_meta.get("type") is not None:
        oracle_type = _format_oracle_type(col_meta.get("type"), col_meta.get("length"))
    elif di_row is not None:
        oracle_type = _format_oracle_type(di_row.get("type"), di_row.get("length"))
    else:
        oracle_type = "—"

    tokens: list[str] = []
    if col in pk_set:
        tokens.append("PK")
    for fk_note in fk_by_col.get(col, []):
        tokens.append(fk_note)
    if col in single_uk:
        tokens.append("UNIQUE")
    for uk_note in composite_uk_notes.get(col, []):
        tokens.append(uk_note)

    if col_meta.get("nullable") is False or (col in pk_set and col_meta.get("nullable") is not True):
        tokens.append("NOT NULL")

    if col_meta.get("default") is not None and str(col_meta["default"]).strip() != "":
        tokens.append(f"DEFAULT {str(col_meta['default']).strip()}")

    if col_meta.get("check"):
        chk = str(col_meta["check"]).strip()
        tokens.append(chk if chk.upper().startswith("CHECK") else f"CHECK ({chk})")

    extra_constraint = col_meta.get("constraint") or col_meta.get("constraints")
    if extra_constraint:
        if isinstance(extra_constraint, list):
            tokens.extend(str(x).strip() for x in extra_constraint if str(x).strip())
        elif str(extra_constraint).strip():
            tokens.append(str(extra_constraint).strip())

    deduped = _dedup_constraint_tokens(tokens)
    seen_keys = {_canonical_constraint_key(t) for t in deduped}

    # Append DD `range` constraint hint only when not already superseded by column_specs
    if di_row is not None and not col_meta.get("check") and not extra_constraint:
        rng = _clean_text(di_row.get("range"), empty="")
        if rng and rng not in ("—", "-"):
            if "非空" in rng and col_meta.get("nullable") is not True and "NOT NULL" not in seen_keys:
                deduped.append("NOT NULL")
                seen_keys.add("NOT NULL")
            if "唯一" in rng and "PK" not in seen_keys and "UNIQUE" not in seen_keys and col not in fk_by_col:
                deduped.append("UNIQUE")
                seen_keys.add("UNIQUE")
            if re.search(r"[<>=]", rng):
                chk_tok = f"CHECK ({rng})"
                if _canonical_constraint_key(chk_tok) not in seen_keys:
                    deduped.append(chk_tok)
                    seen_keys.add(_canonical_constraint_key(chk_tok))

    constraints = "、".join(_dedup_constraint_tokens(deduped)) if deduped else "—"

    desc = (
        col_meta.get("description")
        or col_meta.get("meaning")
        or col_meta.get("comment")
        or (di_row.get("meaning") if di_row else None)
    )
    return oracle_type, constraints, _clean_text(desc)


_RAW_INTERNAL_ER_ID_RE = re.compile(r"^[a-z][a-z0-9_]*$")


def _load_er_name_map(er_path: Path | None) -> dict[str, str]:
    """Build an internal-ID -> display-name map from an E-R JSON spec."""
    mapping: dict[str, str] = {}
    if er_path is None or not er_path.is_file():
        return mapping
    data = _load_json(er_path, "E-R")
    for section in ("entities", "relationships"):
        for item in data.get(section) or []:
            if not isinstance(item, dict):
                continue
            item_id = str(item.get("id") or "").strip()
            item_name = str(item.get("name") or "").strip()
            if item_id and item_name:
                mapping[item_id] = item_name
    return mapping


def _format_source_er(rel: dict[str, Any], er_name_map: dict[str, str] | None = None) -> str:
    """Format relation `source_er` for academic prose without leaking raw internal IDs.

    - Prefers human-readable Chinese entity/relationship names from `er_name_map` when provided.
    - Omits unmapped bare lowercase ASCII/snake_case IDs (e.g. `visitor_trial`, `r_trial_course`).
    - Preserves already-human-readable values (e.g. Chinese names).
    """
    src = rel.get("source_er")
    raw_items: list[str] = []
    if isinstance(src, str) and src.strip():
        raw_items = [part.strip() for part in re.split(r"[,，、;；]+", src) if part.strip()]
    elif isinstance(src, list):
        raw_items = [str(s).strip() for s in src if str(s).strip()]
    if not raw_items:
        return ""

    display_items: list[str] = []
    seen: set[str] = set()
    for tok in raw_items:
        if er_name_map and tok in er_name_map:
            disp = er_name_map[tok]
        elif _RAW_INTERNAL_ER_ID_RE.fullmatch(tok):
            continue
        else:
            disp = tok
        if disp and disp not in seen:
            seen.add(disp)
            display_items.append(disp)
    return "、".join(display_items)


def _format_fd_list(rel: dict[str, Any]) -> str:
    fds = rel.get("functional_dependencies") or []
    parts: list[str] = []
    for fd in fds:
        if not isinstance(fd, dict):
            continue
        lhs = [str(x).strip() for x in (fd.get("lhs") or []) if str(x).strip()]
        rhs = [str(x).strip() for x in (fd.get("rhs") or []) if str(x).strip()]
        if lhs and rhs:
            parts.append("{" + ", ".join(lhs) + "} → {" + ", ".join(rhs) + "}")
    return "；".join(parts) if parts else "—"


def _format_bcnf_note(rep: RelationReport, rel: dict[str, Any] | None) -> str:
    """Produce a concise, structure-grounded BCNF rationale without verbatim repetition."""
    pk = list(rep.primary_key or [])
    if not pk and rel:
        pk = [str(c).strip() for c in (rel.get("primary_key") or []) if str(c).strip()]
    attrs = [str(a).strip() for a in ((rel or {}).get("attributes") or []) if str(a).strip()]
    pk_set = set(pk)
    non_pk = [a for a in attrs if a not in pk_set]

    fk_cols: list[str] = []
    fk_refs: list[tuple[str, str]] = []
    if rel:
        for fk in rel.get("foreign_keys") or []:
            if not isinstance(fk, dict):
                continue
            cols = [str(c).strip() for c in (fk.get("columns") or []) if str(c).strip()]
            ref_tbl = str(fk.get("ref_table") or "").strip()
            for c in cols:
                if c not in fk_cols:
                    fk_cols.append(c)
                if ref_tbl:
                    fk_refs.append((c, ref_tbl))

    uk_cols: list[str] = []
    if rel:
        for uk in rel.get("unique_keys") or []:
            if isinstance(uk, list):
                cleaned = [str(c).strip() for c in uk if str(c).strip()]
                if cleaned and set(cleaned) != pk_set:
                    uk_cols.append("、".join(cleaned))

    # Case 1: multiple candidate keys
    if len(rep.candidate_keys) > 1:
        return f"全部 {len(rep.candidate_keys)} 个候选码均可唯一决定全表属性，决定因素均为超码，满足 BCNF"

    # Case 2: composite primary key
    if len(pk) >= 2:
        pk_label = "、".join(pk)
        if attrs and not non_pk:
            return f"联合主键（{pk_label}）覆盖全部属性，无非主属性，满足 BCNF"
        fk_in_pk = [c for c in pk if c in fk_cols]
        if fk_in_pk:
            return f"联合主键含外键（{'、'.join(fk_in_pk)}），非主属性仅依赖全码，无部分与传递依赖，满足 BCNF"
        return f"复合主键（{pk_label}）作为唯一决定因素直接确定其余 {len(non_pk)} 个非主属性，满足 BCNF"

    # Case 3: single-column primary key
    pk_name = pk[0] if pk else "主键"
    if fk_refs:
        ref_tables = list(dict.fromkeys(rt for _, rt in fk_refs))
        non_fk_non_pk = [a for a in non_pk if a not in fk_cols]
        if len(ref_tables) == 1 and len(non_fk_non_pk) == 1:
            return f"外键引用 {ref_tables[0]} 主键，{non_fk_non_pk[0]} 直接依赖 {pk_name}，无传递依赖，满足 BCNF"
        if len(ref_tables) == 1 and non_fk_non_pk:
            return f"外键引用 {ref_tables[0]} 主键，其余 {len(non_fk_non_pk)} 个业务属性直接依赖 {pk_name}，满足 BCNF"
        return f"外键仅引用父表（{'、'.join(ref_tables)}）主键，非主属性间无传递依赖，满足 BCNF"

    if uk_cols:
        return f"单列主键 {pk_name} 直接决定全部非主属性，{'、'.join(uk_cols)} 另设唯一约束，无传递依赖，满足 BCNF"

    if non_pk:
        return f"单列主键 {pk_name} 直接决定其余 {len(non_pk)} 个非主属性，无部分与传递依赖，满足 BCNF"

    return "全部函数依赖的决定因素均为超码，无部分与传递依赖，满足 BCNF"


def _format_nf_note(rep: RelationReport, rel: dict[str, Any] | None = None) -> str:
    if rep.normal_form == "BCNF":
        return _format_bcnf_note(rep, rel)
    if rep.normal_form == "3NF":
        detail = "；".join(rep.bcnf_notes)
        return f"满足 3NF（非 BCNF：{detail}）" if detail else "满足 3NF（非 BCNF）"
    if rep.normal_form == "2NF":
        detail = "；".join(rep.transitive_deps)
        return f"违反 3NF（传递依赖：{detail}）" if detail else "违反 3NF（存在传递依赖）"
    if rep.normal_form == "1NF":
        issues = rep.partial_deps + rep.transitive_deps
        detail = "；".join(issues)
        return f"违反 2NF（部分依赖：{detail}）" if detail else "违反 2NF（存在部分依赖）"
    return "未声明有效函数依赖，跳过范式判定"


def _format_candidate_keys(rep: RelationReport) -> str:
    if not rep.candidate_keys:
        return "—"
    return "；".join("{" + ", ".join(ck) + "}" for ck in rep.candidate_keys)


def _format_pk_display(pk: list[str]) -> str:
    return "{" + ", ".join(pk) + "}" if pk else "—"


def _analyze_relations(relations_path: Path) -> list[RelationReport]:
    summary = check_er_and_relations(er_path=None, relations_path=relations_path)
    return summary.relation_reports


def render_relations_markdown(
    raw_rel: dict[str, Any],
    reports: list[RelationReport],
    *,
    dd: dict[str, Any] | None = None,
    er_name_map: dict[str, str] | None = None,
) -> str:
    rels = [r for r in (raw_rel.get("relations") or []) if isinstance(r, dict)]
    di_by_name = _build_di_by_name(dd)
    report_by_name = {rep.name: rep for rep in reports}

    lines = [
        "# 逻辑与物理模式及范式（3NF）汇总",
        "",
        "> 由 `scripts/render/render_tables.py` 基于 SSOT `relations.json`"
        + (" 与 `dd.json`" if dd is not None else "")
        + " 自动生成，请勿手工修改表格数据。",
        "",
        "## 一、关系模式概览",
        "",
        "> 图例：<u>**加粗下划线**</u> 表示主码（PK）；上标 `FK` 表示外键。",
        "",
    ]

    for rel in rels:
        name = str(rel.get("name", "")).strip()
        attrs = [str(a).strip() for a in (rel.get("attributes") or []) if str(a).strip()]
        pk_set = {str(c).strip() for c in (rel.get("primary_key") or []) if str(c).strip()}
        fk_cols, _, fk_summaries = _collect_fk_maps(rel)

        formatted_attrs: list[str] = []
        for attr in attrs:
            esc = escape_md_cell(attr)
            if attr in pk_set:
                tok = f"<u>**{esc}**</u>"
            else:
                tok = esc
            if attr in fk_cols:
                tok += "<sup>FK</sup>"
            formatted_attrs.append(tok)

        suffix_parts: list[str] = []
        if fk_summaries:
            suffix_parts.append("外键：" + "；".join(escape_md_cell(s) for s in fk_summaries))
        src_er = _format_source_er(rel, er_name_map=er_name_map)
        if src_er:
            suffix_parts.append(f"E-R 来源：{escape_md_cell(src_er)}")
        suffix = f"（{'；'.join(suffix_parts)}）" if suffix_parts else ""
        lines.append(f"- **{escape_md_cell(name)}**({', '.join(formatted_attrs)}){suffix}")

    lines.extend(["", "## 二、物理表结构说明（Oracle 19c）", ""])
    if dd is None:
        lines.append("> 注：未传入 `--dd`，且关系模式中未声明 `column_specs` 的列其类型与说明标记为 `—`。")
        lines.append("")

    for rel in rels:
        name = str(rel.get("name", "")).strip()
        desc = _clean_text(rel.get("description") or rel.get("comment"), empty="")
        heading = f"### `{name}`" + (f"（{desc}）" if desc else "")
        lines.extend([heading, ""])

        attrs = [str(a).strip() for a in (rel.get("attributes") or []) if str(a).strip()]
        pk_set = {str(c).strip() for c in (rel.get("primary_key") or []) if str(c).strip()}
        _, fk_by_col, _ = _collect_fk_maps(rel)
        single_uk, comp_uk = _collect_unique_maps(rel)
        col_metas = _extract_column_meta(rel)

        md_rows: list[list[str]] = []
        for col in attrs:
            col_meta = col_metas.get(col, {})
            di_row = di_by_name.get(col.lower())
            otype, constraints, cdesc = _format_constraints_and_meta(
                col,
                rel,
                pk_set=pk_set,
                fk_by_col=fk_by_col,
                single_uk=single_uk,
                composite_uk_notes=comp_uk,
                col_meta=col_meta,
                di_row=di_row,
            )
            md_rows.append(
                [
                    md_code_inline(col),
                    md_code_inline(otype),
                    escape_md_cell(constraints),
                    escape_md_cell(cdesc),
                ]
            )
        lines.append(
            render_md_table(
                ["列名", "数据类型(Oracle 19c)", "约束", "说明"],
                md_rows,
                ("left", "center", "left", "left"),
            )
        )
        lines.append("")

    lines.extend(["## 三、函数依赖与 3NF 范式判定汇总", ""])
    nf_rows: list[list[str]] = []
    for rel in rels:
        name = str(rel.get("name", "")).strip()
        rep = report_by_name.get(name)
        if rep is None:
            continue
        nf_rows.append(
            [
                md_code_inline(name),
                escape_md_cell(_format_candidate_keys(rep)),
                escape_md_cell(_format_pk_display(rep.primary_key)),
                escape_md_cell(_format_fd_list(rel)),
                f"**{escape_md_cell(rep.normal_form)}**",
                escape_md_cell(_format_nf_note(rep, rel)),
            ]
        )
    lines.append(
        render_md_table(
            ["关系模式", "候选码", "主码", "函数依赖集", "范式等级", "规范化说明"],
            nf_rows,
            ("left", "left", "left", "left", "center", "left"),
        )
    )
    lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def render_relations_typst(
    raw_rel: dict[str, Any],
    reports: list[RelationReport],
    *,
    dd: dict[str, Any] | None = None,
    er_name_map: dict[str, str] | None = None,
    standalone: bool = False,
    platform: str = "macos",
) -> str:
    rels = [r for r in (raw_rel.get("relations") or []) if isinstance(r, dict)]
    di_by_name = _build_di_by_name(dd)
    report_by_name = {rep.name: rep for rep in reports}

    table_labels = [_make_typst_label("tbl-schema", str(r.get("name", ""))) for r in rels]
    chunks: list[str] = []
    if standalone:
        chunks.append(_typst_standalone_preamble("逻辑与物理模式及范式（3NF）汇总", platform))
    else:
        chunks.append(
            "// Auto-generated includable Typst fragment by scripts/render/render_tables.py\n"
            "// Labels: " + ", ".join(f"<{lb}>" for lb in table_labels + ["tbl-schema-3nf-summary"]) + "\n"
        )
    chunks.append(TYPST_HELPER_BLOCK)

    if standalone:
        chunks.append("= 逻辑与物理模式及范式（3NF）汇总\n")

    # (a) Compact relational-schema overview list
    overview_lines = [
        "== 关系模式概览" if standalone else "// 关系模式概览（加粗下划线为主码 PK，上标 FK 为外键）",
        "",
        "#[",
        "  #set par(first-line-indent: 0pt, leading: 0.7em, spacing: 0.5em)",
        "  #text(size: 9pt, fill: luma(80))[说明：#strong[#underline[加粗下划线]] 表示主码（PK）；上标 #super[FK] 表示外键。]",
        "",
    ]
    for rel in rels:
        name = str(rel.get("name", "")).strip()
        attrs = [str(a).strip() for a in (rel.get("attributes") or []) if str(a).strip()]
        pk_set = {str(c).strip() for c in (rel.get("primary_key") or []) if str(c).strip()}
        fk_cols, _, fk_summaries = _collect_fk_maps(rel)

        attr_parts: list[str] = []
        for attr in attrs:
            esc = escape_typst_markup(attr)
            tok = f"#strong[#underline[{esc}]]" if attr in pk_set else esc
            if attr in fk_cols:
                tok += "#super[FK]"
            attr_parts.append(tok)

        extra_bits: list[str] = []
        if fk_summaries:
            extra_bits.append("外键：" + "；".join(escape_typst_markup(s) for s in fk_summaries))
        src_er = _format_source_er(rel, er_name_map=er_name_map)
        if src_er:
            extra_bits.append(f"E-R 来源：{escape_typst_markup(src_er)}")
        extra_str = f" #text(size: 8.5pt, fill: luma(90))[（{'；'.join(extra_bits)}）]" if extra_bits else ""
        overview_lines.append(
            f"  - #strong[{escape_typst_markup(name)}]\\({', '.join(attr_parts)}\\){extra_str}"
        )
    overview_lines.append("]\n")
    chunks.append("\n".join(overview_lines))

    # (b) Per-table physical column specification tables
    if standalone:
        chunks.append("== 物理表结构说明（Oracle 19c）\n")
    if dd is None:
        chunks.append(
            "#text(size: 8.5pt, fill: luma(100))[注：未传入 #raw(\"--dd\")，未在 #raw(\"column_specs\") 声明的类型与说明标记为 —。]\n"
        )

    for rel in rels:
        name = str(rel.get("name", "")).strip()
        desc = _clean_text(rel.get("description") or rel.get("comment"), empty="")
        caption = f"{name} 物理表结构（{desc}）" if desc else f"{name} 物理表结构"
        label = _make_typst_label("tbl-schema", name)

        attrs = [str(a).strip() for a in (rel.get("attributes") or []) if str(a).strip()]
        pk_set = {str(c).strip() for c in (rel.get("primary_key") or []) if str(c).strip()}
        _, fk_by_col, _ = _collect_fk_maps(rel)
        single_uk, comp_uk = _collect_unique_maps(rel)
        col_metas = _extract_column_meta(rel)

        typ_rows: list[list[str]] = []
        for col in attrs:
            col_meta = col_metas.get(col, {})
            di_row = di_by_name.get(col.lower())
            otype, constraints, cdesc = _format_constraints_and_meta(
                col,
                rel,
                pk_set=pk_set,
                fk_by_col=fk_by_col,
                single_uk=single_uk,
                composite_uk_notes=comp_uk,
                col_meta=col_meta,
                di_row=di_row,
            )
            typ_rows.append(
                [
                    typst_code_inline(col),
                    typst_code_inline(otype),
                    typst_constraint_cell(constraints),
                    typst_content_cell(cdesc),
                ]
            )
        chunks.append(
            _wrap_typst_figure_table(
                columns=("1.20fr", "1.26fr", "2.48fr", "1.72fr"),
                aligns=("left", "center", "left", "left"),
                headers=["列名", "数据类型(Oracle 19c)", "约束", "说明"],
                rows=typ_rows,
                caption=caption,
                label=label,
                text_size="8pt",
                inset_x="4pt",
            )
        )

    # (c) Functional-dependency & 3NF conformance summary table
    if standalone:
        chunks.append("== 函数依赖与 3NF 范式判定汇总\n")

    nf_rows: list[list[str]] = []
    for rel in rels:
        name = str(rel.get("name", "")).strip()
        rep = report_by_name.get(name)
        if rep is None:
            continue
        nf_rows.append(
            [
                typst_code_inline(name),
                typst_content_cell(_format_candidate_keys(rep)),
                typst_content_cell(_format_pk_display(rep.primary_key)),
                typst_content_cell(_format_fd_list(rel)),
                f"[#strong[{escape_typst_markup(rep.normal_form)}]]",
                typst_content_cell(_format_nf_note(rep, rel)),
            ]
        )
    chunks.append(
        _wrap_typst_figure_table(
            columns=("1.08fr", "0.92fr", "0.80fr", "1.70fr", "0.72fr", "2.45fr"),
            aligns=("left", "left", "left", "left", "center", "left"),
            headers=["关系模式", "候选码", "主码", "函数依赖集", "范式等级", "规范化说明"],
            rows=nf_rows,
            caption="关系模式函数依赖与 3NF 范式判定汇总",
            label="tbl-schema-3nf-summary",
            text_size="7.5pt",
            inset_x="3.5pt",
        )
    )
    return "\n".join(chunks).rstrip() + "\n"


# ---------------------------------------------------------------------------
# CLI entrypoint
# ---------------------------------------------------------------------------


def _load_json(path: Path, kind: str) -> dict[str, Any]:
    if not path.is_file():
        raise FileNotFoundError(f"{kind} JSON file not found: {path}")
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"{kind} JSON root must be an object: {path}")
    return data


def main(argv: list[str] | None = None) -> int:
    for _stream in (sys.stdout, sys.stderr):
        if hasattr(_stream, "reconfigure"):
            try:
                _stream.reconfigure(encoding="utf-8", errors="replace")
            except (AttributeError, OSError, ValueError):
                pass
    parser = argparse.ArgumentParser(
        description="Render QA-verified dd.json / relations.json into Typst three-line tables, GFM Markdown tables, and/or 5-sheet Excel (.xlsx)."
    )
    parser.add_argument(
        "--dd",
        default="",
        help="Path to the 5-table Data Dictionary JSON spec (dd.json).",
    )
    parser.add_argument(
        "--relations",
        default="",
        help="Path to the relation schemas & functional dependencies JSON spec (relations.json).",
    )
    parser.add_argument(
        "--er",
        default="",
        help="Optional path to the global E-R JSON spec (er_global.json) to map internal source_er IDs to Chinese display names.",
    )
    parser.add_argument(
        "--format",
        choices=("typst", "md", "both", "xlsx", "all"),
        default="both",
        help="Output format: typst, md, both (typst+md), xlsx (5-sheet dd_tables.xlsx), or all (typst+md+xlsx) (default: both).",
    )
    parser.add_argument(
        "--out-dir",
        required=True,
        help="Output directory for generated .typ / .md / .xlsx files (created if missing).",
    )
    parser.add_argument(
        "--standalone-typst",
        action="store_true",
        help="Emit standalone compilable .typ documents with page/font setup instead of includable fragments.",
    )
    parser.add_argument(
        "--platform",
        choices=("macos", "windows", "linux", "source-han"),
        default="macos",
        help="Default font preset for --standalone-typst (default: macos; overridable via typst --input platform=...).",
    )
    parser.add_argument(
        "--expand-refs",
        action="store_true",
        help="Append reference names next to DI/DS/F/P/S IDs inside DD composition/flow/process columns.",
    )
    args = parser.parse_args(argv)

    if not args.dd and not args.relations:
        parser.error("Specify at least one of --dd or --relations.")
    if args.format == "xlsx" and not args.dd:
        parser.error("--format xlsx requires --dd <dd.json>.")

    out_dir = Path(args.out_dir).expanduser()
    out_dir.mkdir(parents=True, exist_ok=True)

    dd_data: dict[str, Any] | None = None
    if args.dd:
        dd_data = _load_json(Path(args.dd).expanduser(), "DD")

    er_name_map: dict[str, str] | None = None
    if args.er:
        er_name_map = _load_er_name_map(Path(args.er).expanduser())

    written: list[Path] = []
    want_typst = args.format in ("typst", "both", "all")
    want_md = args.format in ("md", "both", "all")
    want_xlsx = args.format in ("xlsx", "all")

    if dd_data is not None:
        if want_md:
            out_path = out_dir / "dd_tables.md"
            out_path.write_text(render_dd_markdown(dd_data, expand_refs=args.expand_refs), encoding="utf-8")
            written.append(out_path)
        if want_typst:
            out_path = out_dir / "dd_tables.typ"
            out_path.write_text(
                render_dd_typst(
                    dd_data,
                    standalone=args.standalone_typst,
                    platform=args.platform,
                    expand_refs=args.expand_refs,
                ),
                encoding="utf-8",
            )
            written.append(out_path)
        if want_xlsx:
            out_path = out_dir / "dd_tables.xlsx"
            render_dd_xlsx(dd_data, out_path, expand_refs=args.expand_refs)
            written.append(out_path)

    if args.relations:
        rel_path = Path(args.relations).expanduser()
        raw_rel = _load_json(rel_path, "Relations")
        reports = _analyze_relations(rel_path)
        if want_md:
            out_path = out_dir / "schema_tables.md"
            out_path.write_text(
                render_relations_markdown(raw_rel, reports, dd=dd_data, er_name_map=er_name_map),
                encoding="utf-8",
            )
            written.append(out_path)
        if want_typst:
            out_path = out_dir / "schema_tables.typ"
            out_path.write_text(
                render_relations_typst(
                    raw_rel,
                    reports,
                    dd=dd_data,
                    er_name_map=er_name_map,
                    standalone=args.standalone_typst,
                    platform=args.platform,
                ),
                encoding="utf-8",
            )
            written.append(out_path)

    for p in written:
        print(f"wrote {p}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
