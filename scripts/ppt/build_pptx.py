#!/usr/bin/env python3
"""Zero-dependency pure Python 3 stdlib editable .pptx builder.

Builds a 16:9 widescreen (13.333" x 7.5", 12192000 x 6858000 EMU) OOXML
presentation compatible with Microsoft PowerPoint, WPS Office, Keynote, and
LibreOffice Impress — using only Python standard library modules (`zipfile`,
`struct`, `json`, `xml.sax.saxutils`, etc.).

Supported slide layouts (`type`):
  - cover    : Title, subtitle, metadata strip, NWAFU accent bar
  - bullets  : Concise bullet list or 2-3 horizontal highlight cards
  - two_col  : Left takeaways/stats + right embedded PNG/JPEG or native diagram
  - table    : Native editable `<a:tbl>` shaded-header / three-line table
  - code     : Monospace SQL/PL-SQL panel with syntax tinting + highlights
  - summary  : Achievements, limitations, and Q&A defense prep cards

Every slide supports native speaker notes (`ppt/notesSlides/notesSlideN.xml`)
and estimated duration (`seconds`). By default runs `audit_pptx_quality.py`
on the generated deck immediately after creation.

CLI:
  python3 scripts/ppt/build_pptx.py --spec <deck.json> --out <deck.pptx> [--no-audit] [--json]
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import struct
import sys
import zipfile
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape as _xml_escape

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8")

# ---------------------------------------------------------------------------
# Slide geometry & strict alignment grid (EMU; 1 inch = 914400 EMU)
# ---------------------------------------------------------------------------
EMU_PER_INCH = 914400
EMU_PER_PT = 12700

SLIDE_CX = 12192000  # 13.3333 in
SLIDE_CY = 6858000   # 7.5 in

MARGIN_L = 548640    # 0.6 in
MARGIN_R = 548640    # 0.6 in
CONTENT_W = SLIDE_CX - MARGIN_L - MARGIN_R  # 11094720 EMU (12.133 in)

# Shared vertical grid so header/body/takeaway/footer never near-miss align
HEADER_KICKER_Y = 304800
HEADER_KICKER_H = 274320
HEADER_TITLE_Y = 579120
HEADER_TITLE_H = 594360
HEADER_RULE_Y = 1220000
HEADER_RULE_H = 38100     # ~3 pt accent rule (below 12 pt near-miss threshold)

BODY_Y = 1480000
BODY_BOTTOM = 6100000
BODY_H = BODY_BOTTOM - BODY_Y  # 4620000 EMU
TAKEAWAY_H = 520000
TAKEAWAY_GAP = 180000
TAKEAWAY_Y = BODY_BOTTOM - TAKEAWAY_H  # 5580000 EMU

FOOTER_LINE_Y = 6320000
FOOTER_Y = 6380000
FOOTER_H = 280000

# ---------------------------------------------------------------------------
# Default NWAFU academic theme
# ---------------------------------------------------------------------------
DEFAULT_THEME = {
    "primary": "1B5E20",      # Deep forest green
    "primary_dark": "144618",
    "primary_soft": "E8F5E9",
    "accent": "B7791F",       # Subtle wheat gold
    "accent_soft": "FEF7E6",
    "ink": "1E293B",          # Title slate
    "body": "334155",         # Body slate
    "muted": "64748B",        # Caption/footer slate
    "card_bg": "F8FAFC",      # Crisp light card
    "border": "E2E8F0",       # Subtle divider/border
    "white": "FFFFFF",
    "code_bg": "1E293B",      # Dark slate code panel
    "code_fg": "E2E8F0",
    "code_kw": "86EFAC",      # Soft emerald for SQL keywords
    "code_str": "FCD34D",     # Soft amber for string literals
    "code_cmt": "94A3B8",     # Muted slate for SQL comments
    "code_num": "93C5FD",     # Soft sky for numeric literals
    "warn_bg": "FFF7ED",
    "warn_border": "C2410C",
    "font_sans": "Microsoft YaHei",
    "font_mono": "Consolas",
}

SQL_KEYWORDS = frozenset({
    "SELECT", "FROM", "WHERE", "INSERT", "INTO", "VALUES", "UPDATE", "SET",
    "DELETE", "CREATE", "OR", "REPLACE", "TRIGGER", "PROCEDURE", "FUNCTION",
    "PACKAGE", "VIEW", "TABLE", "INDEX", "SEQUENCE", "BEFORE", "AFTER",
    "ON", "FOR", "EACH", "ROW", "DECLARE", "BEGIN", "END", "EXCEPTION",
    "WHEN", "THEN", "ELSE", "ELSIF", "IF", "LOOP", "EXIT", "CURSOR",
    "OPEN", "FETCH", "CLOSE", "COMMIT", "ROLLBACK", "RETURN", "RETURNS",
    "RAISE", "RAISE_APPLICATION_ERROR", "NUMBER", "VARCHAR2", "DATE",
    "TIMESTAMP", "CHAR", "CLOB", "BLOB", "INTEGER", "BOOLEAN", "AS", "IS",
    "IN", "OUT", "NOCOPY", "NOT", "NULL", "AND", "LIKE", "BETWEEN", "ORDER",
    "BY", "GROUP", "HAVING", "JOIN", "INNER", "LEFT", "RIGHT", "PRIMARY",
    "KEY", "FOREIGN", "REFERENCES", "UNIQUE", "CHECK", "DEFAULT", "CONSTRAINT",
    "OF", "NEW", "OLD", "OTHERS", "NO_DATA_FOUND", "DUP_VAL_ON_INDEX",
    "SYS_REFCURSOR", "COUNT", "SUM", "AVG", "MIN", "MAX", "NVL", "SYSDATE",
    "SYSTIMESTAMP", "ROWTYPE", "TYPE", "DESC", "ASC", "DISTINCT", "EXISTS",
    "UNION", "ALL", "CASE", "WITH", "OPTION", "GRANT", "REVOKE", "ALTER",
    "DROP", "TRUNCATE",
})

SQL_TOKEN_RE = re.compile(
    r"(--[^\n]*)"                           # single-line comment
    r"|('(?:''|[^'])*')"                    # SQL string literal
    r"|(\b\d+(?:\.\d+)?\b)"                 # number
    r"|(:?[A-Za-z_][A-Za-z0-9_$#]*)"        # identifier / keyword / :NEW
)


# ---------------------------------------------------------------------------
# XML / color / text helpers
# ---------------------------------------------------------------------------
def xesc(value: Any) -> str:
    """Escape text for XML element content or double-quoted attributes."""
    s = "" if value is None else str(value)
    # Strip illegal XML 1.0 control characters (keep tab, LF, CR)
    s = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", s)
    return _xml_escape(s, {'"': "&quot;"})


def norm_hex(color: str, fallback: str) -> str:
    if not color:
        return fallback
    c = color.strip().lstrip("#").upper()
    if re.fullmatch(r"[0-9A-F]{6}", c):
        return c
    return fallback


def pt(points: float) -> int:
    """Convert font size in points to OOXML hundredths of a point."""
    return int(round(points * 100))


def split_lines(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, list):
        return [str(v) for v in value]
    return str(value).splitlines()


def estimate_text_units(text: str) -> int:
    cjk = len(re.findall(r"[\u4e00-\u9fff]", text))
    latin = len(re.findall(r"[A-Za-z0-9_]+", text))
    return cjk + latin


def parse_item(item: Any) -> tuple[str, str]:
    """Normalize a bullet/highlight item into (lead, body)."""
    if isinstance(item, dict):
        lead = str(item.get("lead") or item.get("title") or item.get("label") or "").strip()
        body = str(item.get("text") or item.get("body") or item.get("desc") or "").strip()
        return lead, body
    text = str(item).strip()
    return "", text


# ---------------------------------------------------------------------------
# Pure Python stdlib image header parsing (PNG & JPEG)
# ---------------------------------------------------------------------------
def detect_image_info(path: Path) -> tuple[str, str, int, int]:
    """Return (ext, content_type, width_px, height_px) for PNG or JPEG.

    Uses only Python stdlib (`struct`) — zero Pillow dependency.
    """
    data = path.read_bytes()
    if len(data) < 24:
        raise ValueError(f"Image file too small or truncated: {path}")

    # PNG: 8-byte signature + IHDR chunk (length, type, width, height)
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        if data[12:16] != b"IHDR":
            raise ValueError(f"Invalid PNG missing IHDR header: {path}")
        width, height = struct.unpack(">II", data[16:24])
        if width <= 0 or height <= 0:
            raise ValueError(f"Invalid PNG dimensions ({width}x{height}): {path}")
        return "png", "image/png", width, height

    # JPEG: SOI (FF D8), walk markers until SOF*
    if data[:2] == b"\xff\xd8":
        idx = 2
        n = len(data)
        sof_markers = {
            0xC0, 0xC1, 0xC2, 0xC3,
            0xC5, 0xC6, 0xC7,
            0xC9, 0xCA, 0xCB,
            0xCD, 0xCE, 0xCF,
        }
        standalone = {0x01, 0xD8, 0xD9} | set(range(0xD0, 0xD8))
        while idx < n:
            if data[idx] != 0xFF:
                idx += 1
                continue
            while idx < n and data[idx] == 0xFF:
                idx += 1
            if idx >= n:
                break
            marker = data[idx]
            idx += 1
            if marker in standalone:
                continue
            if idx + 2 > n:
                break
            seg_len = struct.unpack(">H", data[idx:idx + 2])[0]
            if seg_len < 2 or idx + seg_len > n:
                break
            if marker in sof_markers:
                if seg_len < 7:
                    raise ValueError(f"Truncated JPEG SOF marker in {path}")
                height, width = struct.unpack(">HH", data[idx + 3:idx + 7])
                if width <= 0 or height <= 0:
                    raise ValueError(f"Invalid JPEG dimensions ({width}x{height}): {path}")
                return "jpeg", "image/jpeg", width, height
            idx += seg_len
        raise ValueError(f"Could not find SOF dimensions in JPEG: {path}")

    raise ValueError(
        f"Unsupported image format for {path.name}; only PNG and JPEG are supported in zero-dep mode."
    )


def fit_aspect_box(
    box_x: int, box_y: int, box_w: int, box_h: int, img_w: int, img_h: int
) -> tuple[int, int, int, int]:
    """Fit (img_w, img_h) inside (box_x, box_y, box_w, box_h), centered."""
    img_ratio = img_w / img_h
    box_ratio = box_w / box_h
    if img_ratio >= box_ratio:
        w = box_w
        h = int(round(box_w / img_ratio))
    else:
        h = box_h
        w = int(round(box_h * img_ratio))
    x = box_x + (box_w - w) // 2
    y = box_y + (box_h - h) // 2
    return x, y, w, h


# ---------------------------------------------------------------------------
# OOXML drawing primitives
# ---------------------------------------------------------------------------
class ShapeIdGen:
    def __init__(self, start: int = 2) -> None:
        self._next = start

    def next_id(self) -> int:
        val = self._next
        self._next += 1
        return val


def rpr_xml(
    font_latin: str,
    font_ea: str,
    size_pt: float,
    color_hex: str,
    bold: bool = False,
    italic: bool = False,
    lang: str = "zh-CN",
) -> str:
    attrs = [f'lang="{xesc(lang)}"', f'sz="{pt(size_pt)}"']
    if bold:
        attrs.append('b="1"')
    if italic:
        attrs.append('i="1"')
    attrs.append('dirty="0"')
    return (
        f'<a:rPr {" ".join(attrs)}>'
        f'<a:solidFill><a:srgbClr val="{color_hex}"/></a:solidFill>'
        f'<a:latin typeface="{xesc(font_latin)}"/>'
        f'<a:ea typeface="{xesc(font_ea)}"/>'
        f'<a:cs typeface="{xesc(font_ea)}"/>'
        f"</a:rPr>"
    )


def run_xml(
    text: str,
    font_latin: str,
    font_ea: str,
    size_pt: float,
    color_hex: str,
    bold: bool = False,
    italic: bool = False,
    lang: str = "zh-CN",
) -> str:
    rpr = rpr_xml(font_latin, font_ea, size_pt, color_hex, bold=bold, italic=italic, lang=lang)
    return f"<a:r>{rpr}<a:t>{xesc(text)}</a:t></a:r>"


def para_xml(
    runs: list[str],
    align: str = "l",
    line_spc_pct: int | None = 120000,
    space_before_pt: float = 0,
    space_after_pt: float = 0,
    end_size_pt: float = 12,
    end_color: str = "334155",
) -> str:
    ppr_attrs = f'algn="{align}"'
    ppr_inner = []
    if line_spc_pct is not None:
        ppr_inner.append(f'<a:lnSpc><a:spcPct val="{line_spc_pct}"/></a:lnSpc>')
    if space_before_pt > 0:
        ppr_inner.append(f'<a:spcBef><a:spcPts val="{pt(space_before_pt)}"/></a:spcBef>')
    if space_after_pt > 0:
        ppr_inner.append(f'<a:spcAft><a:spcPts val="{pt(space_after_pt)}"/></a:spcAft>')
    ppr_inner.append("<a:buNone/>")
    ppr = f"<a:pPr {ppr_attrs}>{''.join(ppr_inner)}</a:pPr>"
    body = "".join(runs)
    end_rpr = f'<a:endParaRPr lang="zh-CN" sz="{pt(end_size_pt)}" dirty="0"><a:solidFill><a:srgbClr val="{end_color}"/></a:solidFill></a:endParaRPr>'
    return f"<a:p>{ppr}{body}{end_rpr}</a:p>"


def rect_shape(
    sid: int,
    name: str,
    x: int,
    y: int,
    w: int,
    h: int,
    fill_hex: str | None = None,
    line_hex: str | None = None,
    line_pt: float = 0.75,
    dash: str | None = None,
    prst: str = "rect",
    paragraphs: list[str] | None = None,
    anchor: str = "t",
    pad_l_pt: float = 0,
    pad_r_pt: float = 0,
    pad_t_pt: float = 0,
    pad_b_pt: float = 0,
    wrap: str = "square",
    adj_val: int | None = None,
) -> str:
    fill_xml = (
        f'<a:solidFill><a:srgbClr val="{fill_hex}"/></a:solidFill>'
        if fill_hex
        else "<a:noFill/>"
    )
    if line_hex:
        dash_xml = f'<a:prstDash val="{dash}"/>' if dash else ""
        ln_xml = (
            f'<a:ln w="{int(round(line_pt * EMU_PER_PT))}">'
            f'<a:solidFill><a:srgbClr val="{line_hex}"/></a:solidFill>'
            f"{dash_xml}"
            f"</a:ln>"
        )
    else:
        ln_xml = "<a:ln><a:noFill/></a:ln>"

    av_lst = (
        f'<a:avLst><a:gd name="adj" fmla="val {adj_val}"/></a:avLst>'
        if adj_val is not None
        else "<a:avLst/>"
    )

    body_paras = "".join(paragraphs) if paragraphs else '<a:p><a:endParaRPr lang="zh-CN"/></a:p>'
    body_pr = (
        f'<a:bodyPr wrap="{wrap}" '
        f'lIns="{int(round(pad_l_pt * EMU_PER_PT))}" '
        f'rIns="{int(round(pad_r_pt * EMU_PER_PT))}" '
        f'tIns="{int(round(pad_t_pt * EMU_PER_PT))}" '
        f'bIns="{int(round(pad_b_pt * EMU_PER_PT))}" '
        f'anchor="{anchor}"><a:noAutofit/></a:bodyPr>'
    )

    return (
        "<p:sp>"
        "<p:nvSpPr>"
        f'<p:cNvPr id="{sid}" name="{xesc(name)}"/>'
        "<p:cNvSpPr/>"
        "<p:nvPr/>"
        "</p:nvSpPr>"
        "<p:spPr>"
        f'<a:xfrm><a:off x="{x}" y="{y}"/><a:ext cx="{w}" cy="{h}"/></a:xfrm>'
        f'<a:prstGeom prst="{prst}">{av_lst}</a:prstGeom>'
        f"{fill_xml}"
        f"{ln_xml}"
        "</p:spPr>"
        f"<p:txBody>{body_pr}<a:lstStyle/>{body_paras}</p:txBody>"
        "</p:sp>"
    )


def textbox(
    sid: int,
    name: str,
    x: int,
    y: int,
    w: int,
    h: int,
    paragraphs: list[str],
    anchor: str = "t",
    pad_l_pt: float = 0,
    pad_r_pt: float = 0,
    pad_t_pt: float = 0,
    pad_b_pt: float = 0,
    fill_hex: str | None = None,
    line_hex: str | None = None,
    line_pt: float = 0.75,
    prst: str = "rect",
) -> str:
    return rect_shape(
        sid, name, x, y, w, h,
        fill_hex=fill_hex,
        line_hex=line_hex,
        line_pt=line_pt,
        prst=prst,
        paragraphs=paragraphs,
        anchor=anchor,
        pad_l_pt=pad_l_pt,
        pad_r_pt=pad_r_pt,
        pad_t_pt=pad_t_pt,
        pad_b_pt=pad_b_pt,
    )


def pic_shape(sid: int, name: str, rel_id: str, x: int, y: int, w: int, h: int, descr: str = "") -> str:
    return (
        "<p:pic>"
        "<p:nvPicPr>"
        f'<p:cNvPr id="{sid}" name="{xesc(name)}" descr="{xesc(descr)}"/>'
        '<p:cNvPicPr><a:picLocks noChangeAspect="1"/></p:cNvPicPr>'
        "<p:nvPr/>"
        "</p:nvPicPr>"
        "<p:blipFill>"
        f'<a:blip r:embed="{rel_id}"/>'
        "<a:stretch><a:fillRect/></a:stretch>"
        "</p:blipFill>"
        "<p:spPr>"
        f'<a:xfrm><a:off x="{x}" y="{y}"/><a:ext cx="{w}" cy="{h}"/></a:xfrm>'
        '<a:prstGeom prst="rect"><a:avLst/></a:prstGeom>'
        "</p:spPr>"
        "</p:pic>"
    )


def _cell_border(tag: str, color_hex: str | None, width_pt: float = 0.75) -> str:
    if not color_hex:
        return f'<{tag} w="0"><a:noFill/></{tag}>'
    w_emu = int(round(width_pt * EMU_PER_PT))
    return (
        f'<{tag} w="{w_emu}" cap="flat" cmpd="sng" algn="ctr">'
        f'<a:solidFill><a:srgbClr val="{color_hex}"/></a:solidFill>'
        f'<a:prstDash val="solid"/>'
        f"</{tag}>"
    )


def table_shape(
    sid: int,
    name: str,
    x: int,
    y: int,
    w: int,
    h: int,
    headers: list[str],
    rows: list[list[str]],
    col_widths: list[int],
    row_heights: list[int],
    theme: dict[str, str],
    style: str = "shaded",
    font_size_pt: float = 11.5,
    header_size_pt: float = 12.0,
    col_aligns: list[str] | None = None,
) -> str:
    font_sans = theme["font_sans"]
    primary = theme["primary"]
    border = theme["border"]
    card_bg = theme["card_bg"]
    body_color = theme["body"]
    white = theme["white"]
    ink = theme["ink"]

    grid_cols = "".join(f'<a:gridCol w="{cw}"/>' for cw in col_widths)
    n_cols = len(headers)
    aligns = col_aligns or ["l"] * n_cols
    if len(aligns) < n_cols:
        aligns = aligns + ["l"] * (n_cols - len(aligns))

    def make_cell(
        text: str,
        is_header: bool,
        row_idx: int,
        is_last_row: bool,
        align: str,
    ) -> str:
        if style == "three_line":
            fill_hex = None
            text_color = primary if is_header else body_color
            top_b = _cell_border("a:lnT", primary, 1.5) if is_header else _cell_border("a:lnT", None)
            bot_b = (
                _cell_border("a:lnB", primary, 1.0)
                if is_header
                else (_cell_border("a:lnB", primary, 1.5) if is_last_row else _cell_border("a:lnB", border, 0.5))
            )
        else:  # shaded academic header + subtle row separators
            fill_hex = primary if is_header else (card_bg if row_idx % 2 == 1 else white)
            text_color = white if is_header else (ink if align == "l" and len(text) <= 24 and text.startswith("t_") else body_color)
            top_b = _cell_border("a:lnT", primary, 1.0) if is_header else _cell_border("a:lnT", None)
            bot_b = (
                _cell_border("a:lnB", primary, 1.25)
                if (is_header or is_last_row)
                else _cell_border("a:lnB", border, 0.6)
            )

        left_b = _cell_border("a:lnL", None)
        right_b = _cell_border("a:lnR", None)
        fill_xml = (
            f'<a:solidFill><a:srgbClr val="{fill_hex}"/></a:solidFill>'
            if fill_hex
            else "<a:noFill/>"
        )
        fsize = header_size_pt if is_header else font_size_pt
        p_run = run_xml(text, font_sans, font_sans, fsize, text_color, bold=is_header)
        p_xml = para_xml([p_run], align=align, line_spc_pct=115000, end_size_pt=fsize, end_color=text_color)
        mar_lr = int(round(9 * EMU_PER_PT))
        mar_tb = int(round(5 * EMU_PER_PT))
        return (
            "<a:tc>"
            f"<a:txBody><a:bodyPr/><a:lstStyle/>{p_xml}</a:txBody>"
            f'<a:tcPr marL="{mar_lr}" marR="{mar_lr}" marT="{mar_tb}" marB="{mar_tb}" anchor="ctr">'
            f"{left_b}{right_b}{top_b}{bot_b}{fill_xml}"
            "</a:tcPr>"
            "</a:tc>"
        )

    tr_list: list[str] = []
    # Header row
    h_cells = "".join(
        make_cell(str(h), True, 0, len(rows) == 0, aligns[ci])
        for ci, h in enumerate(headers)
    )
    tr_list.append(f'<a:tr h="{row_heights[0]}">{h_cells}</a:tr>')

    for ri, row in enumerate(rows):
        padded = [str(row[ci]) if ci < len(row) else "" for ci in range(n_cols)]
        is_last = ri == len(rows) - 1
        d_cells = "".join(
            make_cell(padded[ci], False, ri, is_last, aligns[ci])
            for ci in range(n_cols)
        )
        tr_list.append(f'<a:tr h="{row_heights[ri + 1]}">{d_cells}</a:tr>')

    return (
        "<p:graphicFrame>"
        "<p:nvGraphicFramePr>"
        f'<p:cNvPr id="{sid}" name="{xesc(name)}"/>'
        '<p:cNvGraphicFramePr><a:graphicFrameLocks noGrp="1"/></p:cNvGraphicFramePr>'
        "<p:nvPr/>"
        "</p:nvGraphicFramePr>"
        f'<p:xfrm><a:off x="{x}" y="{y}"/><a:ext cx="{w}" cy="{h}"/></p:xfrm>'
        '<a:graphic><a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/table">'
        "<a:tbl>"
        '<a:tblPr firstRow="1" bandRow="0"/>'
        f"<a:tblGrid>{grid_cols}</a:tblGrid>"
        f"{''.join(tr_list)}"
        "</a:tbl>"
        "</a:graphicData></a:graphic>"
        "</p:graphicFrame>"
    )


# ---------------------------------------------------------------------------
# Slide layout builders
# ---------------------------------------------------------------------------
class DeckBuilder:
    def __init__(self, spec: dict[str, Any], spec_dir: Path) -> None:
        self.spec = spec
        self.spec_dir = spec_dir
        self.theme = dict(DEFAULT_THEME)
        raw_theme = spec.get("theme") or {}
        if isinstance(raw_theme, dict):
            for k in ("primary", "primary_dark", "primary_soft", "accent", "accent_soft", "ink", "body", "muted", "card_bg", "border", "code_bg", "code_fg"):
                if k in raw_theme:
                    self.theme[k] = norm_hex(str(raw_theme[k]), self.theme[k])
            if raw_theme.get("font_sans"):
                self.theme["font_sans"] = str(raw_theme["font_sans"])
            if raw_theme.get("font_mono"):
                self.theme["font_mono"] = str(raw_theme["font_mono"])

        self.deck_title = str(spec.get("title") or "数据库综合实践汇报")
        self.short_title = str(spec.get("short_title") or self.deck_title)
        self.expected_minutes = float(spec.get("expected_minutes") or 5.0)
        self.author = str(spec.get("author") or "NWAFU Student")
        self.slides_spec: list[dict[str, Any]] = list(spec.get("slides") or [])
        if not self.slides_spec:
            raise ValueError("Deck spec must contain at least one slide in 'slides'.")

        # Embedded media registry: source resolved Path -> (zip_name, ext, content_type, w, h)
        self.media_map: dict[Path, tuple[str, str, str, int, int]] = {}
        self.media_bytes: dict[str, bytes] = {}
        self.media_exts: dict[str, str] = {}

    def _register_image(self, raw_path: str) -> tuple[str, int, int]:
        cand = Path(raw_path)
        if not cand.is_absolute():
            rel_spec = (self.spec_dir / cand).resolve()
            cand = rel_spec if rel_spec.exists() else cand.resolve()
        if not cand.exists():
            raise FileNotFoundError(f"Referenced image not found: {raw_path} (checked {cand})")
        if cand in self.media_map:
            zip_name, _, _, w, h = self.media_map[cand]
            return zip_name, w, h
        ext, ctype, w, h = detect_image_info(cand)
        idx = len(self.media_map) + 1
        zip_name = f"image{idx}.{ext}"
        self.media_map[cand] = (zip_name, ext, ctype, w, h)
        self.media_bytes[zip_name] = cand.read_bytes()
        self.media_exts[ext] = ctype
        return zip_name, w, h

    def _chrome(
        self,
        shapes: list[str],
        ids: ShapeIdGen,
        slide_no: int,
        total: int,
        slide: dict[str, Any],
    ) -> None:
        t = self.theme
        fs = t["font_sans"]
        kicker = str(slide.get("kicker") or "")
        title = str(slide.get("title") or "")
        secs = slide.get("seconds")

        # Top subtle accent bar along the very top edge
        shapes.append(
            rect_shape(ids.next_id(), "TopAccentBar", 0, 0, SLIDE_CX, 68580, fill_hex=t["primary"])
        )

        # Kicker (left) and pacing hint (right) share exact top/height
        if kicker:
            p = para_xml([run_xml(kicker, fs, fs, 10.5, t["primary"], bold=True)], line_spc_pct=100000, end_size_pt=10.5, end_color=t["primary"])
            shapes.append(textbox(ids.next_id(), "Kicker", MARGIN_L, HEADER_KICKER_Y, 8500000, HEADER_KICKER_H, [p], anchor="b"))
        if secs is not None:
            pace_txt = f"建议用时 {int(round(float(secs)))} s"
            p = para_xml([run_xml(pace_txt, fs, fs, 10, t["muted"])], align="r", line_spc_pct=100000, end_size_pt=10, end_color=t["muted"])
            shapes.append(textbox(ids.next_id(), "PaceHint", SLIDE_CX - MARGIN_R - 2200000, HEADER_KICKER_Y, 2200000, HEADER_KICKER_H, [p], anchor="b"))

        # Conclusion-led slide title
        title_size = 24 if len(title) <= 22 else 21
        tp = para_xml([run_xml(title, fs, fs, title_size, t["ink"], bold=True)], line_spc_pct=110000, end_size_pt=title_size, end_color=t["ink"])
        shapes.append(textbox(ids.next_id(), "SlideTitle", MARGIN_L, HEADER_TITLE_Y, CONTENT_W, HEADER_TITLE_H, [tp], anchor="ctr"))

        # Header divider rule + subtle gold lead mark
        shapes.append(rect_shape(ids.next_id(), "HeaderRule", MARGIN_L, HEADER_RULE_Y, CONTENT_W, 19050, fill_hex=t["border"]))
        shapes.append(rect_shape(ids.next_id(), "HeaderRuleAccent", MARGIN_L, HEADER_RULE_Y - 9525, 1600000, HEADER_RULE_H, fill_hex=t["primary"]))

        # Footer divider + left short title + right slide number
        shapes.append(rect_shape(ids.next_id(), "FooterRule", MARGIN_L, FOOTER_LINE_Y, CONTENT_W, 12700, fill_hex=t["border"]))
        fp_l = para_xml([run_xml(self.short_title, fs, fs, 9, t["muted"])], line_spc_pct=100000, end_size_pt=9, end_color=t["muted"])
        shapes.append(textbox(ids.next_id(), "FooterTitle", MARGIN_L, FOOTER_Y, 7500000, FOOTER_H, [fp_l], anchor="ctr"))
        fp_r = para_xml([run_xml(f"{slide_no} / {total}", fs, fs, 9, t["muted"], bold=True)], align="r", line_spc_pct=100000, end_size_pt=9, end_color=t["muted"])
        shapes.append(textbox(ids.next_id(), "FooterPageNum", SLIDE_CX - MARGIN_R - 1500000, FOOTER_Y, 1500000, FOOTER_H, [fp_r], anchor="ctr"))

    def _takeaway(self, shapes: list[str], ids: ShapeIdGen, text: str) -> None:
        if not text:
            return
        t = self.theme
        fs = t["font_sans"]
        shapes.append(
            rect_shape(
                ids.next_id(), "TakeawayStrip",
                MARGIN_L, TAKEAWAY_Y, CONTENT_W, TAKEAWAY_H,
                fill_hex=t["primary_soft"],
                line_hex=None,
                prst="rect",
            )
        )
        # Thin left accent bar (width < 20pt so not flagged by near-miss)
        shapes.append(
            rect_shape(
                ids.next_id(), "TakeawayBar",
                MARGIN_L, TAKEAWAY_Y, 57150, TAKEAWAY_H,
                fill_hex=t["primary"],
            )
        )
        p = para_xml(
            [run_xml(text, fs, fs, 12.5, t["ink"], bold=False)],
            line_spc_pct=115000,
            end_size_pt=12.5,
            end_color=t["ink"],
        )
        shapes.append(
            textbox(
                ids.next_id(), "TakeawayText",
                MARGIN_L + 200000, TAKEAWAY_Y, CONTENT_W - 360000, TAKEAWAY_H,
                [p], anchor="ctr",
            )
        )

    # ---- Layout 1: Cover ----
    def _build_cover(self, shapes: list[str], ids: ShapeIdGen, slide: dict[str, Any]) -> None:
        t = self.theme
        fs = t["font_sans"]

        # Bold NWAFU forest-green left column band + crisp gold edge strip
        band_w = 420000
        shapes.append(rect_shape(ids.next_id(), "CoverBand", 0, 0, band_w, SLIDE_CY, fill_hex=t["primary"]))
        shapes.append(rect_shape(ids.next_id(), "CoverGoldLine", band_w, 0, 50800, SLIDE_CY, fill_hex=t["accent"]))

        # Subtle decorative light block at top-right corner for visual balance
        shapes.append(rect_shape(ids.next_id(), "CoverCornerAccent", SLIDE_CX - 1800000, 0, 1800000, 160000, fill_hex=t["primary"]))

        left_x = 1097280  # 1.2 in
        content_w = SLIDE_CX - left_x - 822960

        kicker = str(slide.get("kicker") or "西北农林科技大学 · 《数据库综合实践》交流汇报")
        badge_w = min(content_w, max(3600000, int(len(kicker) * 195000) + 400000))
        shapes.append(
            rect_shape(
                ids.next_id(), "CoverBadge",
                left_x, 1280000, badge_w, 420000,
                fill_hex=t["primary_soft"], prst="roundRect", adj_val=15000,
                paragraphs=[para_xml([run_xml(kicker, fs, fs, 12, t["primary"], bold=True)], line_spc_pct=100000, end_size_pt=12, end_color=t["primary"])],
                anchor="ctr", pad_l_pt=12, pad_r_pt=12,
            )
        )

        # Title
        title = str(slide.get("title") or self.deck_title)
        title_pt = 36 if len(title) <= 18 else (31 if len(title) <= 26 else 27)
        tp = para_xml([run_xml(title, fs, fs, title_pt, t["ink"], bold=True)], line_spc_pct=122000, end_size_pt=title_pt, end_color=t["ink"])
        shapes.append(textbox(ids.next_id(), "CoverTitle", left_x, 2000000, content_w, 1600000, [tp], anchor="ctr"))

        # Short wheat-gold accent rule
        shapes.append(rect_shape(ids.next_id(), "CoverAccentBar", left_x, 3720000, 1400000, 57150, fill_hex=t["accent"]))

        # Subtitle
        subtitle = str(slide.get("subtitle") or "")
        if subtitle:
            sp = para_xml([run_xml(subtitle, fs, fs, 16, t["muted"])], line_spc_pct=130000, end_size_pt=16, end_color=t["muted"])
            shapes.append(textbox(ids.next_id(), "CoverSubtitle", left_x, 3980000, content_w, 720000, [sp], anchor="t"))

        # Metadata cards/row at bottom
        meta = slide.get("meta") or []
        if meta:
            shapes.append(rect_shape(ids.next_id(), "CoverMetaRule", left_x, 5140000, content_w, 19050, fill_hex=t["border"]))
            n = len(meta)
            gap = 240000
            cell_w = (content_w - gap * (n - 1)) // n
            for i, item in enumerate(meta):
                cx = left_x + i * (cell_w + gap)
                if isinstance(item, dict):
                    lbl = str(item.get("label") or "")
                    val = str(item.get("value") or "")
                else:
                    lbl = ""
                    val = str(item)
                paras = []
                if lbl:
                    paras.append(para_xml([run_xml(lbl, fs, fs, 10, t["muted"], bold=True)], line_spc_pct=110000, space_after_pt=4, end_size_pt=10, end_color=t["muted"]))
                paras.append(para_xml([run_xml(val, fs, fs, 13, t["ink"], bold=True)], line_spc_pct=120000, end_size_pt=13, end_color=t["ink"]))
                shapes.append(textbox(ids.next_id(), f"CoverMeta{i + 1}", cx, 5360000, cell_w, 820000, paras, anchor="t"))

    # ---- Layout 2: Bullets / Highlight Cards ----
    def _build_bullets(self, shapes: list[str], ids: ShapeIdGen, slide: dict[str, Any]) -> None:
        t = self.theme
        fs = t["font_sans"]
        takeaway = str(slide.get("takeaway") or "")
        avail_h = BODY_H - (TAKEAWAY_H + TAKEAWAY_GAP if takeaway else 0)

        cards = slide.get("cards") or []
        bullets = slide.get("bullets") or []
        lead_text = str(slide.get("lead") or "")

        cur_y = BODY_Y
        if lead_text:
            lp = para_xml([run_xml(lead_text, fs, fs, 14, t["body"])], line_spc_pct=125000, end_size_pt=14, end_color=t["body"])
            shapes.append(textbox(ids.next_id(), "LeadLine", MARGIN_L, cur_y, CONTENT_W, 440000, [lp], anchor="t"))
            cur_y += 580000
            avail_h -= 580000

        if cards:
            n = min(len(cards), 3)
            gap = 280000
            card_w = (CONTENT_W - gap * (n - 1)) // n
            card_h = min(avail_h - 320000, 3100000) if not bullets else min(int(avail_h * 0.56), 2150000)
            for i, card in enumerate(cards[:n]):
                cx = MARGIN_L + i * (card_w + gap)
                # Card body
                shapes.append(
                    rect_shape(
                        ids.next_id(), f"CardBg{i + 1}", cx, cur_y, card_w, card_h,
                        fill_hex=t["card_bg"], line_hex=t["border"], line_pt=0.75,
                    )
                )
                # Top accent bar (h < 12pt)
                bar_color = t["primary"] if i % 2 == 0 else t["accent"]
                shapes.append(rect_shape(ids.next_id(), f"CardBar{i + 1}", cx, cur_y, card_w, 57150, fill_hex=bar_color))

                num_str = str(card.get("tag") or f"0{i + 1}")
                c_title = str(card.get("title") or "")
                c_body = card.get("body") or card.get("text") or ""
                c_items = card.get("items") or []

                paras = [
                    para_xml([run_xml(num_str, fs, fs, 11, bar_color, bold=True)], line_spc_pct=110000, space_after_pt=6, end_size_pt=11, end_color=bar_color),
                    para_xml([run_xml(c_title, fs, fs, 16, t["ink"], bold=True)], line_spc_pct=120000, space_after_pt=10, end_size_pt=16, end_color=t["ink"]),
                ]
                if c_body:
                    paras.append(para_xml([run_xml(str(c_body), fs, fs, 12.5, t["body"])], line_spc_pct=135000, space_after_pt=6, end_size_pt=12.5, end_color=t["body"]))
                for bi in c_items:
                    bl, bt = parse_item(bi)
                    runs = [run_xml("▪ ", fs, fs, 11.5, bar_color, bold=True)]
                    if bl:
                        runs.append(run_xml(bl + "：", fs, fs, 12, t["ink"], bold=True))
                    runs.append(run_xml(bt, fs, fs, 12, t["body"]))
                    paras.append(para_xml(runs, line_spc_pct=132000, space_after_pt=6, end_size_pt=12, end_color=t["body"]))

                shapes.append(
                    textbox(
                        ids.next_id(), f"CardText{i + 1}",
                        cx, cur_y, card_w, card_h,
                        paras, anchor="t", pad_l_pt=17, pad_r_pt=17, pad_t_pt=17, pad_b_pt=12,
                    )
                )
            cur_y += card_h + 280000
            avail_h = (BODY_BOTTOM - (TAKEAWAY_H + TAKEAWAY_GAP if takeaway else 0)) - cur_y

        if bullets and avail_h >= 600000:
            self._render_bullet_rows(shapes, ids, MARGIN_L, cur_y, CONTENT_W, avail_h, bullets, font_size=14.5 if not cards else 13.0)

        self._takeaway(shapes, ids, takeaway)

    def _render_bullet_rows(
        self,
        shapes: list[str],
        ids: ShapeIdGen,
        x: int,
        y: int,
        w: int,
        h: int,
        items: list[Any],
        font_size: float = 13.5,
        marker_color: str | None = None,
    ) -> None:
        t = self.theme
        fs = t["font_sans"]
        m_color = marker_color or t["primary"]
        paras = []
        for idx, item in enumerate(items):
            lead, body = parse_item(item)
            runs = [run_xml("■  ", fs, fs, max(9.5, font_size - 2.5), m_color, bold=True)]
            if lead:
                runs.append(run_xml(f"{lead}：", fs, fs, font_size, t["ink"], bold=True))
            runs.append(run_xml(body, fs, fs, font_size, t["body"]))
            paras.append(
                para_xml(
                    runs,
                    line_spc_pct=132000,
                    space_after_pt=10 if idx < len(items) - 1 else 0,
                    end_size_pt=font_size,
                    end_color=t["body"],
                )
            )
        shapes.append(textbox(ids.next_id(), "BulletList", x, y, w, h, paras, anchor="t"))

    # ---- Layout 3: Two Column (bullets + image / native diagram / callout) ----
    def _build_two_col(
        self,
        shapes: list[str],
        ids: ShapeIdGen,
        slide: dict[str, Any],
        slide_img_rels: list[tuple[str, str]],
    ) -> None:
        t = self.theme
        fs = t["font_sans"]
        takeaway = str(slide.get("takeaway") or "")
        avail_h = BODY_H - (TAKEAWAY_H + TAKEAWAY_GAP if takeaway else 0)

        split = float(slide.get("split") or 0.43)
        split = max(0.32, min(0.62, split))
        col_gap = 360000
        left_w = int(round((CONTENT_W - col_gap) * split))
        right_x = MARGIN_L + left_w + col_gap
        right_w = CONTENT_W - left_w - col_gap

        # Left column heading + bullets / stats
        ly = BODY_Y
        left_title = str(slide.get("left_title") or "")
        if left_title:
            lp = para_xml([run_xml(left_title, fs, fs, 14, t["primary"], bold=True)], line_spc_pct=115000, end_size_pt=14, end_color=t["primary"])
            shapes.append(textbox(ids.next_id(), "LeftHeading", MARGIN_L, ly, left_w, 380000, [lp], anchor="t"))
            ly += 440000

        left_bullets = slide.get("bullets") or slide.get("left_bullets") or []
        stats = slide.get("stats") or []
        if stats:
            sgap = 160000
            sc = min(len(stats), 2)
            sw = (left_w - sgap * (sc - 1)) // sc
            sh = 960000
            for si, st in enumerate(stats[:sc]):
                sx = MARGIN_L + si * (sw + sgap)
                shapes.append(rect_shape(ids.next_id(), f"StatCard{si + 1}", sx, ly, sw, sh, fill_hex=t["card_bg"], line_hex=t["border"], line_pt=0.75))
                shapes.append(rect_shape(ids.next_id(), f"StatBar{si + 1}", sx, ly, sw, 44450, fill_hex=t["primary"]))
                val = str(st.get("value") or "")
                lbl = str(st.get("label") or "")
                ps = [
                    para_xml([run_xml(val, fs, fs, 20, t["primary"], bold=True)], line_spc_pct=110000, space_after_pt=2, end_size_pt=20, end_color=t["primary"]),
                    para_xml([run_xml(lbl, fs, fs, 10.5, t["muted"])], line_spc_pct=115000, end_size_pt=10.5, end_color=t["muted"]),
                ]
                shapes.append(
                    textbox(
                        ids.next_id(), f"StatTxt{si + 1}",
                        sx, ly, sw, sh, ps, anchor="ctr", pad_l_pt=11, pad_r_pt=11, pad_t_pt=6, pad_b_pt=4,
                    )
                )
            ly += sh + 260000

        if left_bullets:
            rem_h = max(600000, BODY_Y + avail_h - ly)
            self._render_bullet_rows(shapes, ids, MARGIN_L, ly, left_w, rem_h, left_bullets, font_size=13.0)

        # Right column: image > diagram > callout > placeholder
        caption = str(slide.get("caption") or "")
        cap_h = 340000 if caption else 0
        box_h = avail_h - cap_h - (80000 if caption else 0)

        image_path = slide.get("image")
        diagram = slide.get("diagram")
        callout = slide.get("callout")
        placeholder = slide.get("placeholder")

        if image_path:
            zip_name, iw, ih = self._register_image(str(image_path))
            # Subtle backing frame
            shapes.append(rect_shape(ids.next_id(), "ImgFrame", right_x, BODY_Y, right_w, box_h, fill_hex=t["card_bg"], line_hex=t["border"], line_pt=0.75))
            pad = 120000
            ix, iy, fw, fh = fit_aspect_box(right_x + pad, BODY_Y + pad, right_w - 2 * pad, box_h - 2 * pad, iw, ih)
            rel_id = f"rId{len(slide_img_rels) + 3}"
            slide_img_rels.append((rel_id, f"../media/{zip_name}"))
            shapes.append(pic_shape(ids.next_id(), f"Figure_{zip_name}", rel_id, ix, iy, fw, fh, descr=caption or Path(str(image_path)).name))
        elif isinstance(diagram, dict):
            self._render_diagram(shapes, ids, right_x, BODY_Y, right_w, box_h, diagram)
        elif isinstance(callout, dict):
            self._render_callout(shapes, ids, right_x, BODY_Y, right_w, box_h, callout)
        else:
            p_title = str(placeholder.get("title") if isinstance(placeholder, dict) else (placeholder or "图表 / 截图放置区"))
            p_sub = str(placeholder.get("subtitle") if isinstance(placeholder, dict) else "替换为 Edraw 导出 PNG 或 PL/SQL Developer 实测截图")
            shapes.append(rect_shape(ids.next_id(), "PlaceholderBox", right_x, BODY_Y, right_w, box_h, fill_hex=t["card_bg"], line_hex=t["border"], line_pt=1.25, dash="dash"))
            ps = [
                para_xml([run_xml(p_title, fs, fs, 15, t["primary"], bold=True)], align="ctr", line_spc_pct=120000, space_after_pt=8, end_size_pt=15, end_color=t["primary"]),
                para_xml([run_xml(p_sub, fs, fs, 11.5, t["muted"])], align="ctr", line_spc_pct=125000, end_size_pt=11.5, end_color=t["muted"]),
            ]
            shapes.append(textbox(ids.next_id(), "PlaceholderTxt", right_x + 300000, BODY_Y + 400000, right_w - 600000, box_h - 800000, ps, anchor="ctr"))

        if caption:
            cp = para_xml([run_xml(caption, fs, fs, 9.5, t["muted"])], align="ctr", line_spc_pct=110000, end_size_pt=9.5, end_color=t["muted"])
            shapes.append(textbox(ids.next_id(), "FigureCaption", right_x, BODY_Y + box_h + 80000, right_w, cap_h, [cp], anchor="t"))

        self._takeaway(shapes, ids, takeaway)

    def _render_diagram(
        self,
        shapes: list[str],
        ids: ShapeIdGen,
        x: int,
        y: int,
        w: int,
        h: int,
        diagram: dict[str, Any],
    ) -> None:
        """Render a clean editable vector block-flow diagram inside a card."""
        t = self.theme
        fs = t["font_sans"]
        shapes.append(rect_shape(ids.next_id(), "DiagramBg", x, y, w, h, fill_hex=t["card_bg"], line_hex=t["border"], line_pt=0.75))
        d_title = str(diagram.get("title") or "")
        inner_y = y + 140000
        inner_h = h - 280000
        if d_title:
            tp = para_xml([run_xml(d_title, fs, fs, 12.5, t["primary"], bold=True)], align="ctr", line_spc_pct=110000, end_size_pt=12.5, end_color=t["primary"])
            shapes.append(textbox(ids.next_id(), "DiagramTitle", x, inner_y, w, 340000, [tp], anchor="ctr", pad_l_pt=16, pad_r_pt=16))
            inner_y += 460000
            inner_h -= 460000

        nodes = diagram.get("nodes") or []
        direction = str(diagram.get("direction") or "vertical")
        n = len(nodes)
        if n == 0:
            return

        pad_x = 340000
        if direction == "horizontal":
            arrow_gap = 300000
            nw = (w - 2 * pad_x - arrow_gap * (n - 1)) // n
            nh = min(inner_h - 320000, 1500000)
            ny = inner_y + (inner_h - nh) // 2
            for i, node in enumerate(nodes):
                nx = x + pad_x + i * (nw + arrow_gap)
                is_hi = bool(node.get("highlight"))
                fill = t["primary"] if is_hi else t["white"]
                l_col = t["primary"]
                t_col = t["white"] if is_hi else t["ink"]
                s_col = t["primary_soft"] if is_hi else t["muted"]
                ps = [para_xml([run_xml(str(node.get("title") or ""), fs, fs, 12.5, t_col, bold=True)], align="ctr", line_spc_pct=115000, space_after_pt=4, end_size_pt=12.5, end_color=t_col)]
                if node.get("sub"):
                    ps.append(para_xml([run_xml(str(node["sub"]), fs, fs, 10, s_col)], align="ctr", line_spc_pct=120000, end_size_pt=10, end_color=s_col))
                shapes.append(rect_shape(ids.next_id(), f"DiagNode{i + 1}", nx, ny, nw, nh, fill_hex=fill, line_hex=l_col, line_pt=1.25, prst="roundRect", adj_val=10000, paragraphs=ps, anchor="ctr", pad_l_pt=8, pad_r_pt=8))
                if i < n - 1:
                    ax = nx + nw + 40000
                    ay = ny + nh // 2 - 90000
                    shapes.append(rect_shape(ids.next_id(), f"DiagArrow{i + 1}", ax, ay, arrow_gap - 80000, 180000, fill_hex=t["accent"], prst="rightArrow"))
        else:
            arrow_gap = 250000
            nh = min((inner_h - arrow_gap * (n - 1)) // n, 820000)
            total_nh = nh * n + arrow_gap * (n - 1)
            start_y = inner_y + (inner_h - total_nh) // 2
            nw = w - 2 * pad_x
            for i, node in enumerate(nodes):
                ny = start_y + i * (nh + arrow_gap)
                is_hi = bool(node.get("highlight"))
                fill = t["primary"] if is_hi else t["white"]
                l_col = t["primary"] if is_hi else t["primary"]
                t_col = t["white"] if is_hi else t["ink"]
                s_col = t["primary_soft"] if is_hi else t["muted"]
                ps = [para_xml([run_xml(str(node.get("title") or ""), fs, fs, 12.5, t_col, bold=True)], align="ctr", line_spc_pct=115000, space_after_pt=2, end_size_pt=12.5, end_color=t_col)]
                if node.get("sub"):
                    ps.append(para_xml([run_xml(str(node["sub"]), fs, fs, 10, s_col)], align="ctr", line_spc_pct=115000, end_size_pt=10, end_color=s_col))
                shapes.append(rect_shape(ids.next_id(), f"DiagNode{i + 1}", x + pad_x, ny, nw, nh, fill_hex=fill, line_hex=l_col, line_pt=1.0, prst="roundRect", adj_val=12000, paragraphs=ps, anchor="ctr", pad_l_pt=12, pad_r_pt=12))
                if i < n - 1:
                    shapes.append(rect_shape(ids.next_id(), f"DiagArrow{i + 1}", x + w // 2 - 110000, ny + nh + 40000, 220000, arrow_gap - 80000, fill_hex=t["accent"], prst="downArrow"))

    def _render_callout(
        self,
        shapes: list[str],
        ids: ShapeIdGen,
        x: int,
        y: int,
        w: int,
        h: int,
        callout: dict[str, Any],
    ) -> None:
        t = self.theme
        fs = t["font_sans"]
        shapes.append(rect_shape(ids.next_id(), "CalloutBg", x, y, w, h, fill_hex=t["card_bg"], line_hex=t["border"], line_pt=0.75))
        shapes.append(rect_shape(ids.next_id(), "CalloutBar", x, y, w, 57150, fill_hex=t["primary"]))

        c_title = str(callout.get("title") or "")
        items = callout.get("items") or []
        cy = y + 160000
        if c_title:
            tp = para_xml([run_xml(c_title, fs, fs, 13.5, t["primary"], bold=True)], line_spc_pct=115000, end_size_pt=13.5, end_color=t["primary"])
            shapes.append(textbox(ids.next_id(), "CalloutTitle", x + 220000, cy, w - 440000, 340000, [tp], anchor="ctr"))
            cy += 440000

        # Render items as crisp mini horizontal rows
        if items:
            row_gap = 120000
            rem_h = y + h - 220000 - cy
            rh = min((rem_h - row_gap * (len(items) - 1)) // len(items), 820000)
            for i, it in enumerate(items):
                ry = cy + i * (rh + row_gap)
                lead, body = parse_item(it)
                is_err = "ORA-" in lead or "ORA-" in body
                row_bg = t["warn_bg"] if is_err else t["white"]
                row_bd = t["warn_border"] if is_err else t["border"]
                shapes.append(rect_shape(ids.next_id(), f"CalloutRow{i + 1}", x + 220000, ry, w - 440000, rh, fill_hex=row_bg, line_hex=row_bd, line_pt=0.75))
                if is_err:
                    shapes.append(rect_shape(ids.next_id(), f"CalloutErrBar{i + 1}", x + 220000, ry, 50800, rh, fill_hex=t["warn_border"]))
                ps = []
                if lead:
                    lc = t["warn_border"] if is_err else t["ink"]
                    ps.append(para_xml([run_xml(lead, fs, fs, 11.5, lc, bold=True)], line_spc_pct=115000, space_after_pt=2, end_size_pt=11.5, end_color=lc))
                if body:
                    ps.append(para_xml([run_xml(body, fs, fs, 11, t["body"])], line_spc_pct=120000, end_size_pt=11, end_color=t["body"]))
                shapes.append(textbox(ids.next_id(), f"CalloutRowTxt{i + 1}", x + 220000, ry, w - 440000, rh, ps, anchor="ctr", pad_l_pt=12, pad_r_pt=12, pad_t_pt=4, pad_b_pt=4))

    # ---- Layout 4: Native editable Table ----
    def _build_table(self, shapes: list[str], ids: ShapeIdGen, slide: dict[str, Any]) -> None:
        t = self.theme
        fs = t["font_sans"]
        takeaway = str(slide.get("takeaway") or "")
        lead = str(slide.get("lead") or "")

        cur_y = BODY_Y
        avail_h = BODY_H - (TAKEAWAY_H + TAKEAWAY_GAP if takeaway else 0)
        if lead:
            lp = para_xml([run_xml(lead, fs, fs, 13.5, t["body"])], line_spc_pct=120000, end_size_pt=13.5, end_color=t["body"])
            shapes.append(textbox(ids.next_id(), "TableLead", MARGIN_L, cur_y, CONTENT_W, 400000, [lp], anchor="t"))
            cur_y += 480000
            avail_h -= 480000

        headers = [str(h) for h in (slide.get("headers") or [])]
        rows = [[str(c) for c in r] for r in (slide.get("rows") or [])]
        if not headers:
            raise ValueError(f"Table slide '{slide.get('title', '')}' requires non-empty 'headers'.")

        n_cols = len(headers)
        weights = slide.get("col_widths") or [1] * n_cols
        if len(weights) != n_cols:
            weights = [1] * n_cols
        w_sum = sum(float(x) for x in weights)
        col_widths = [int(round(CONTENT_W * float(x) / w_sum)) for x in weights]
        col_widths[-1] += CONTENT_W - sum(col_widths)  # exact sum = CONTENT_W

        n_rows_total = 1 + len(rows)
        header_h = 500000
        max_row_h = 620000
        data_h = min(max_row_h, (avail_h - header_h - 160000) // max(1, len(rows)))
        row_heights = [header_h] + [data_h] * len(rows)
        tbl_h = sum(row_heights)

        # Vertically keep table nicely seated
        tbl_y = cur_y + max(0, (avail_h - tbl_h) // 4)
        col_aligns = slide.get("align")
        if not isinstance(col_aligns, list):
            col_aligns = None

        fsize = 11.5 if len(rows) <= 6 else 10.5
        shapes.append(
            table_shape(
                ids.next_id(), "DataTable",
                MARGIN_L, tbl_y, CONTENT_W, tbl_h,
                headers=headers,
                rows=rows,
                col_widths=col_widths,
                row_heights=row_heights,
                theme=t,
                style=str(slide.get("style") or "shaded"),
                font_size_pt=fsize,
                header_size_pt=12.0,
                col_aligns=col_aligns,
            )
        )

        self._takeaway(shapes, ids, takeaway)

    # ---- Layout 5: Monospace SQL / PL-SQL Code Panel ----
    def _highlight_sql_line(self, line: str, size_pt: float) -> list[str]:
        t = self.theme
        fm = t["font_mono"]
        fe = t["font_sans"]
        if not line:
            return [run_xml(" ", fm, fe, size_pt, t["code_fg"], lang="en-US")]
        runs: list[str] = []
        pos = 0
        for m in SQL_TOKEN_RE.finditer(line):
            if m.start() > pos:
                runs.append(run_xml(line[pos:m.start()], fm, fe, size_pt, t["code_fg"], lang="en-US"))
            tok = m.group(0)
            if m.group(1) is not None:
                runs.append(run_xml(tok, fm, fe, size_pt, t["code_cmt"], italic=True, lang="zh-CN"))
            elif m.group(2) is not None:
                runs.append(run_xml(tok, fm, fe, size_pt, t["code_str"], lang="zh-CN"))
            elif m.group(3) is not None:
                runs.append(run_xml(tok, fm, fe, size_pt, t["code_num"], lang="en-US"))
            else:
                upper = tok.lstrip(":").upper()
                if upper in SQL_KEYWORDS:
                    runs.append(run_xml(tok, fm, fe, size_pt, t["code_kw"], bold=True, lang="en-US"))
                else:
                    runs.append(run_xml(tok, fm, fe, size_pt, t["code_fg"], lang="en-US"))
            pos = m.end()
        if pos < len(line):
            runs.append(run_xml(line[pos:], fm, fe, size_pt, t["code_fg"], lang="en-US"))
        return runs

    def _build_code(self, shapes: list[str], ids: ShapeIdGen, slide: dict[str, Any]) -> None:
        t = self.theme
        fs = t["font_sans"]
        fm = t["font_mono"]
        takeaway = str(slide.get("takeaway") or "")
        avail_h = BODY_H - (TAKEAWAY_H + TAKEAWAY_GAP if takeaway else 0)

        code_lines = split_lines(slide.get("code"))
        filename = str(slide.get("filename") or "oracle_object.sql")
        highlights = slide.get("highlights") or slide.get("bullets") or []

        if highlights:
            code_w = int(round(CONTENT_W * 0.62))
            gap = 340000
            hi_x = MARGIN_L + code_w + gap
            hi_w = CONTENT_W - code_w - gap
        else:
            code_w = CONTENT_W
            hi_x = hi_w = 0

        # Code header bar + panel
        bar_h = 400000
        shapes.append(rect_shape(ids.next_id(), "CodeHeader", MARGIN_L, BODY_Y, code_w, bar_h, fill_hex=t["primary_dark"]))
        shapes.append(rect_shape(ids.next_id(), "CodePanel", MARGIN_L, BODY_Y + bar_h, code_w, avail_h - bar_h, fill_hex=t["code_bg"]))

        # Filename label
        fp = para_xml([run_xml(f"SQL  ·  {filename}", fm, fs, 10.5, t["white"], bold=True, lang="en-US")], line_spc_pct=100000, end_size_pt=10.5, end_color=t["white"])
        shapes.append(textbox(ids.next_id(), "CodeFilename", MARGIN_L + 180000, BODY_Y, code_w - 360000, bar_h, [fp], anchor="ctr"))

        # Scale monospace font neatly to avoid overflow
        n_lines = max(1, len(code_lines))
        max_len = max((len(line) for line in code_lines), default=0)
        code_pt = 11.0
        if n_lines > 17 or max_len > 60:
            code_pt = 9.5
        elif n_lines > 14 or max_len > 50:
            code_pt = 10.0
        elif n_lines <= 10 and max_len <= 44:
            code_pt = 11.5

        code_paras = [
            para_xml(self._highlight_sql_line(line, code_pt), line_spc_pct=122000, end_size_pt=code_pt, end_color=t["code_fg"])
            for line in code_lines
        ]
        shapes.append(
            textbox(
                ids.next_id(), "CodeBody",
                MARGIN_L, BODY_Y + bar_h, code_w, avail_h - bar_h,
                code_paras, anchor="t", pad_l_pt=15, pad_r_pt=13, pad_t_pt=12, pad_b_pt=10,
            )
        )

        # Engineering highlights column
        if highlights:
            htitle = str(slide.get("highlights_title") or "设计要点")
            tp = para_xml([run_xml(htitle, fs, fs, 14, t["primary"], bold=True)], line_spc_pct=115000, end_size_pt=14, end_color=t["primary"])
            shapes.append(textbox(ids.next_id(), "HiHeading", hi_x, BODY_Y, hi_w, 380000, [tp], anchor="t"))
            hy = BODY_Y + bar_h
            hgap = 180000
            n_hi = len(highlights)
            card_h = min((BODY_Y + avail_h - hy - hgap * (n_hi - 1)) // max(1, n_hi), 1080000)
            for i, it in enumerate(highlights):
                cy = hy + i * (card_h + hgap)
                lead, body = parse_item(it)
                shapes.append(rect_shape(ids.next_id(), f"HiCard{i + 1}", hi_x, cy, hi_w, card_h, fill_hex=t["card_bg"], line_hex=t["border"], line_pt=0.75))
                shapes.append(rect_shape(ids.next_id(), f"HiBar{i + 1}", hi_x, cy, 50800, card_h, fill_hex=t["accent"] if i % 2 == 1 else t["primary"]))
                ps = []
                if lead:
                    ps.append(para_xml([run_xml(lead, fs, fs, 12.5, t["ink"], bold=True)], line_spc_pct=115000, space_after_pt=4, end_size_pt=12.5, end_color=t["ink"]))
                if body:
                    ps.append(para_xml([run_xml(body, fs, fs, 11.5, t["body"])], line_spc_pct=125000, end_size_pt=11.5, end_color=t["body"]))
                shapes.append(textbox(ids.next_id(), f"HiTxt{i + 1}", hi_x, cy, hi_w, card_h, ps, anchor="ctr", pad_l_pt=14, pad_r_pt=11, pad_t_pt=8, pad_b_pt=8))

        self._takeaway(shapes, ids, takeaway)

    # ---- Layout 6: Summary & Q&A Prep ----
    def _build_summary(self, shapes: list[str], ids: ShapeIdGen, slide: dict[str, Any]) -> None:
        t = self.theme
        fs = t["font_sans"]
        takeaway = str(slide.get("takeaway") or "")
        avail_h = BODY_H - (TAKEAWAY_H + TAKEAWAY_GAP if takeaway else 0)

        gap = 340000
        left_w = int(round((CONTENT_W - gap) * 0.49))
        right_x = MARGIN_L + left_w + gap
        right_w = CONTENT_W - left_w - gap

        achievements = slide.get("achievements") or []
        limitations = slide.get("limitations") or []
        qa_items = slide.get("qa") or []

        # Left column: two stacked clean cards
        card_gap = 240000
        ach_h = (avail_h - card_gap) // 2
        lim_y = BODY_Y + ach_h + card_gap
        lim_h = avail_h - ach_h - card_gap

        def mini_card(name: str, cx: int, cy: int, cw: int, ch: int, title: str, items: list[Any], accent_hex: str) -> None:
            shapes.append(rect_shape(ids.next_id(), name, cx, cy, cw, ch, fill_hex=t["card_bg"], line_hex=t["border"], line_pt=0.75))
            shapes.append(rect_shape(ids.next_id(), name + "Bar", cx, cy, cw, 50800, fill_hex=accent_hex))
            ps = [para_xml([run_xml(title, fs, fs, 13.5, accent_hex, bold=True)], line_spc_pct=115000, space_after_pt=8, end_size_pt=13.5, end_color=accent_hex)]
            for idx, it in enumerate(items):
                lead, body = parse_item(it)
                runs = [run_xml("▪ ", fs, fs, 11, accent_hex, bold=True)]
                if lead:
                    runs.append(run_xml(lead + "：", fs, fs, 12, t["ink"], bold=True))
                runs.append(run_xml(body, fs, fs, 12, t["body"]))
                ps.append(para_xml(runs, line_spc_pct=128000, space_after_pt=6 if idx < len(items) - 1 else 0, end_size_pt=12, end_color=t["body"]))
            shapes.append(textbox(ids.next_id(), name + "Txt", cx, cy, cw, ch, ps, anchor="t", pad_l_pt=16, pad_r_pt=16, pad_t_pt=14, pad_b_pt=10))

        mini_card("AchCard", MARGIN_L, BODY_Y, left_w, ach_h, str(slide.get("achievements_title") or "已完成与排错复盘"), achievements, t["primary"])
        mini_card("LimCard", MARGIN_L, lim_y, left_w, lim_h, str(slide.get("limitations_title") or "当前不足与后续改进"), limitations, t["accent"])

        # Right column: Q&A prep cards
        qt = str(slide.get("qa_title") or "答辩高频追问预案")
        qp = para_xml([run_xml(qt, fs, fs, 13.5, t["primary"], bold=True)], line_spc_pct=115000, end_size_pt=13.5, end_color=t["primary"])
        shapes.append(textbox(ids.next_id(), "QATitle", right_x, BODY_Y, right_w, 340000, [qp], anchor="t"))
        qy = BODY_Y + 420000
        if qa_items:
            q_gap = 150000
            n_q = len(qa_items)
            qh = min((BODY_Y + avail_h - qy - q_gap * (n_q - 1)) // n_q, 900000)
            for i, qa in enumerate(qa_items):
                ry = qy + i * (qh + q_gap)
                q_txt = str(qa.get("q") or qa.get("question") or "")
                a_txt = str(qa.get("a") or qa.get("answer") or "")
                shapes.append(rect_shape(ids.next_id(), f"QACard{i + 1}", right_x, ry, right_w, qh, fill_hex=t["white"], line_hex=t["border"], line_pt=0.75))
                shapes.append(rect_shape(ids.next_id(), f"QABar{i + 1}", right_x, ry, 50800, qh, fill_hex=t["primary"]))
                ps = [
                    para_xml([run_xml("Q  ", fs, fs, 11.5, t["primary"], bold=True), run_xml(q_txt, fs, fs, 12, t["ink"], bold=True)], line_spc_pct=115000, space_after_pt=3, end_size_pt=12, end_color=t["ink"]),
                    para_xml([run_xml("A  ", fs, fs, 11, t["accent"], bold=True), run_xml(a_txt, fs, fs, 11.5, t["body"])], line_spc_pct=120000, end_size_pt=11.5, end_color=t["body"]),
                ]
                shapes.append(textbox(ids.next_id(), f"QATxt{i + 1}", right_x, ry, right_w, qh, ps, anchor="ctr", pad_l_pt=14, pad_r_pt=12, pad_t_pt=5, pad_b_pt=5))

        self._takeaway(shapes, ids, takeaway)

    # -----------------------------------------------------------------------
    # OOXML package XML documents
    # -----------------------------------------------------------------------
    def _slide_xml(self, shapes: list[str]) -> str:
        return (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<p:sld xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
            'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main">'
            "<p:cSld>"
            "<p:bg><p:bgPr>"
            '<a:solidFill><a:srgbClr val="FFFFFF"/></a:solidFill>'
            "<a:effectLst/>"
            "</p:bgPr></p:bg>"
            "<p:spTree>"
            "<p:nvGrpSpPr>"
            '<p:cNvPr id="1" name=""/>'
            "<p:cNvGrpSpPr/><p:nvPr/>"
            "</p:nvGrpSpPr>"
            "<p:grpSpPr>"
            '<a:xfrm><a:off x="0" y="0"/><a:ext cx="0" cy="0"/>'
            '<a:chOff x="0" y="0"/><a:chExt cx="0" cy="0"/></a:xfrm>'
            "</p:grpSpPr>"
            f"{''.join(shapes)}"
            "</p:spTree>"
            "</p:cSld>"
            '<p:clrMapOvr><a:masterClrMapping/></p:clrMapOvr>'
            "</p:sld>"
        )

    def _slide_rels_xml(self, slide_no: int, has_notes: bool, img_rels: list[tuple[str, str]]) -> str:
        rels = [
            '<Relationship Id="rId1" '
            'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slideLayout" '
            'Target="../slideLayouts/slideLayout1.xml"/>'
        ]
        if has_notes:
            rels.append(
                '<Relationship Id="rId2" '
                'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/notesSlide" '
                f'Target="../notesSlides/notesSlide{slide_no}.xml"/>'
            )
        for rid, target in img_rels:
            rels.append(
                f'<Relationship Id="{rid}" '
                'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/image" '
                f'Target="{xesc(target)}"/>'
            )
        return (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            f"{''.join(rels)}"
            "</Relationships>"
        )

    def _notes_xml(self, slide_no: int, text: str) -> str:
        lines = split_lines(text)
        if not lines:
            lines = [""]
        paras = []
        for ln in lines:
            if ln.strip():
                paras.append(
                    "<a:p>"
                    f'{run_xml(ln, self.theme["font_sans"], self.theme["font_sans"], 12, "1E293B")}'
                    '<a:endParaRPr lang="zh-CN" sz="1200"/>'
                    "</a:p>"
                )
            else:
                paras.append('<a:p><a:endParaRPr lang="zh-CN" sz="1200"/></a:p>')
        return (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<p:notes xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
            'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main">'
            "<p:cSld><p:spTree>"
            '<p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr>'
            '<p:grpSpPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="0" cy="0"/>'
            '<a:chOff x="0" y="0"/><a:chExt cx="0" cy="0"/></a:xfrm></p:grpSpPr>'
            "<p:sp>"
            '<p:nvSpPr><p:cNvPr id="2" name="Slide Image Placeholder 1"/>'
            '<p:cNvSpPr><a:spLocks noGrp="1" noRot="1" noChangeAspect="1"/></p:cNvSpPr>'
            '<p:nvPr><p:ph type="sldImg" idx="2"/></p:nvPr></p:nvSpPr>'
            "<p:spPr/>"
            "</p:sp>"
            "<p:sp>"
            '<p:nvSpPr><p:cNvPr id="3" name="Notes Placeholder 2"/>'
            '<p:cNvSpPr><a:spLocks noGrp="1"/></p:cNvSpPr>'
            '<p:nvPr><p:ph type="body" idx="1"/></p:nvPr></p:nvSpPr>'
            "<p:spPr/>"
            f"<p:txBody><a:bodyPr/><a:lstStyle/>{''.join(paras)}</p:txBody>"
            "</p:sp>"
            "<p:sp>"
            '<p:nvSpPr><p:cNvPr id="4" name="Slide Number Placeholder 3"/>'
            '<p:cNvSpPr><a:spLocks noGrp="1"/></p:cNvSpPr>'
            '<p:nvPr><p:ph type="sldNum" sz="quarter" idx="5"/></p:nvPr></p:nvSpPr>'
            "<p:spPr/>"
            "<p:txBody><a:bodyPr/><a:lstStyle/>"
            f'<a:p><a:r><a:rPr lang="en-US" sz="1200"/><a:t>{slide_no}</a:t></a:r>'
            '<a:endParaRPr lang="en-US" sz="1200"/></a:p>'
            "</p:txBody>"
            "</p:sp>"
            "</p:spTree></p:cSld>"
            "<p:clrMapOvr><a:masterClrMapping/></p:clrMapOvr>"
            "</p:notes>"
        )

    def _notes_rels_xml(self, slide_no: int) -> str:
        return (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" '
            'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/notesMaster" '
            'Target="../notesMasters/notesMaster1.xml"/>'
            '<Relationship Id="rId2" '
            'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slide" '
            f'Target="../slides/slide{slide_no}.xml"/>'
            "</Relationships>"
        )

    def _content_types_xml(self, n_slides: int, notes_indices: list[int]) -> str:
        defaults = [
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>',
            '<Default Extension="xml" ContentType="application/xml"/>',
        ]
        for ext, ctype in sorted(self.media_exts.items()):
            defaults.append(f'<Default Extension="{ext}" ContentType="{ctype}"/>')

        overrides = [
            '<Override PartName="/ppt/presentation.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml"/>',
            '<Override PartName="/ppt/slideMasters/slideMaster1.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.slideMaster+xml"/>',
            '<Override PartName="/ppt/slideLayouts/slideLayout1.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.slideLayout+xml"/>',
            '<Override PartName="/ppt/notesMasters/notesMaster1.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.notesMaster+xml"/>',
            '<Override PartName="/ppt/theme/theme1.xml" ContentType="application/vnd.openxmlformats-officedocument.theme+xml"/>',
            '<Override PartName="/ppt/presProps.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.presProps+xml"/>',
            '<Override PartName="/ppt/viewProps.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.viewProps+xml"/>',
            '<Override PartName="/ppt/tableStyles.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.tableStyles+xml"/>',
            '<Override PartName="/docProps/core.xml" ContentType="application/vnd.openxmlformats-package.core-properties+xml"/>',
            '<Override PartName="/docProps/app.xml" ContentType="application/vnd.openxmlformats-officedocument.extended-properties+xml"/>',
        ]
        for i in range(1, n_slides + 1):
            overrides.append(
                f'<Override PartName="/ppt/slides/slide{i}.xml" '
                'ContentType="application/vnd.openxmlformats-officedocument.presentationml.slide+xml"/>'
            )
        for i in notes_indices:
            overrides.append(
                f'<Override PartName="/ppt/notesSlides/notesSlide{i}.xml" '
                'ContentType="application/vnd.openxmlformats-officedocument.presentationml.notesSlide+xml"/>'
            )
        return (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            f"{''.join(defaults)}{''.join(overrides)}"
            "</Types>"
        )

    def _root_rels_xml(self) -> str:
        return (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="ppt/presentation.xml"/>'
            '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/package/2006/relationships/metadata/core-properties" Target="docProps/core.xml"/>'
            '<Relationship Id="rId3" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/extended-properties" Target="docProps/app.xml"/>'
            "</Relationships>"
        )

    def _presentation_xml(self, n_slides: int) -> str:
        sld_ids = "".join(
            f'<p:sldId id="{255 + i}" r:id="rId{6 + i}"/>'
            for i in range(1, n_slides + 1)
        )
        return (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<p:presentation xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
            'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
            'saveSubsetFonts="1">'
            '<p:sldMasterIdLst><p:sldMasterId id="2147483648" r:id="rId1"/></p:sldMasterIdLst>'
            '<p:notesMasterIdLst><p:notesMasterId r:id="rId2"/></p:notesMasterIdLst>'
            f"<p:sldIdLst>{sld_ids}</p:sldIdLst>"
            f'<p:sldSz cx="{SLIDE_CX}" cy="{SLIDE_CY}"/>'
            '<p:notesSz cx="6858000" cy="9144000"/>'
            "<p:defaultTextStyle>"
            "<a:defPPr><a:defRPr lang=\"zh-CN\"/></a:defPPr>"
            "</p:defaultTextStyle>"
            "</p:presentation>"
        )

    def _presentation_rels_xml(self, n_slides: int) -> str:
        rels = [
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slideMaster" Target="slideMasters/slideMaster1.xml"/>',
            '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/notesMaster" Target="notesMasters/notesMaster1.xml"/>',
            '<Relationship Id="rId3" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/theme" Target="theme/theme1.xml"/>',
            '<Relationship Id="rId4" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/presProps" Target="presProps.xml"/>',
            '<Relationship Id="rId5" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/viewProps" Target="viewProps.xml"/>',
            '<Relationship Id="rId6" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/tableStyles" Target="tableStyles.xml"/>',
        ]
        for i in range(1, n_slides + 1):
            rels.append(
                f'<Relationship Id="rId{6 + i}" '
                'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slide" '
                f'Target="slides/slide{i}.xml"/>'
            )
        return (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            f"{''.join(rels)}"
            "</Relationships>"
        )

    def _theme_xml(self) -> str:
        t = self.theme
        fs = xesc(t["font_sans"])
        return (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<a:theme xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" name="NWAFU Academic">'
            "<a:themeElements>"
            '<a:clrScheme name="NWAFU">'
            '<a:dk1><a:srgbClr val="1E293B"/></a:dk1>'
            '<a:lt1><a:srgbClr val="FFFFFF"/></a:lt1>'
            '<a:dk2><a:srgbClr val="334155"/></a:dk2>'
            '<a:lt2><a:srgbClr val="F8FAFC"/></a:lt2>'
            f'<a:accent1><a:srgbClr val="{t["primary"]}"/></a:accent1>'
            f'<a:accent2><a:srgbClr val="{t["accent"]}"/></a:accent2>'
            '<a:accent3><a:srgbClr val="2E7D32"/></a:accent3>'
            '<a:accent4><a:srgbClr val="475569"/></a:accent4>'
            '<a:accent5><a:srgbClr val="64748B"/></a:accent5>'
            '<a:accent6><a:srgbClr val="0F766E"/></a:accent6>'
            f'<a:hlink><a:srgbClr val="{t["primary"]}"/></a:hlink>'
            '<a:folHlink><a:srgbClr val="475569"/></a:folHlink>'
            "</a:clrScheme>"
            '<a:fontScheme name="NWAFU Fonts">'
            f'<a:majorFont><a:latin typeface="{fs}"/><a:ea typeface="{fs}"/><a:cs typeface="{fs}"/></a:majorFont>'
            f'<a:minorFont><a:latin typeface="{fs}"/><a:ea typeface="{fs}"/><a:cs typeface="{fs}"/></a:minorFont>'
            "</a:fontScheme>"
            '<a:fmtScheme name="Office">'
            "<a:fillStyleLst>"
            '<a:solidFill><a:schemeClr val="phClr"/></a:solidFill>'
            '<a:solidFill><a:schemeClr val="phClr"/></a:solidFill>'
            '<a:solidFill><a:schemeClr val="phClr"/></a:solidFill>'
            "</a:fillStyleLst>"
            "<a:lnStyleLst>"
            '<a:ln w="9525"><a:solidFill><a:schemeClr val="phClr"/></a:solidFill></a:ln>'
            '<a:ln w="19050"><a:solidFill><a:schemeClr val="phClr"/></a:solidFill></a:ln>'
            '<a:ln w="25400"><a:solidFill><a:schemeClr val="phClr"/></a:solidFill></a:ln>'
            "</a:lnStyleLst>"
            "<a:effectStyleLst>"
            "<a:effectStyle><a:effectLst/></a:effectStyle>"
            "<a:effectStyle><a:effectLst/></a:effectStyle>"
            "<a:effectStyle><a:effectLst/></a:effectStyle>"
            "</a:effectStyleLst>"
            "<a:bgFillStyleLst>"
            '<a:solidFill><a:schemeClr val="phClr"/></a:solidFill>'
            '<a:solidFill><a:schemeClr val="phClr"/></a:solidFill>'
            '<a:solidFill><a:schemeClr val="phClr"/></a:solidFill>'
            "</a:bgFillStyleLst>"
            "</a:fmtScheme>"
            "</a:themeElements>"
            "<a:objectDefaults/>"
            "<a:extraClrSchemeLst/>"
            "</a:theme>"
        )

    def _slide_master_xml(self) -> str:
        return (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<p:sldMaster xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
            'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main">'
            "<p:cSld>"
            '<p:bg><p:bgRef idx="1001"><a:schemeClr val="bg1"/></p:bgRef></p:bg>'
            "<p:spTree>"
            '<p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr>'
            '<p:grpSpPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="0" cy="0"/>'
            '<a:chOff x="0" y="0"/><a:chExt cx="0" cy="0"/></a:xfrm></p:grpSpPr>'
            "</p:spTree>"
            "</p:cSld>"
            '<p:clrMap bg1="lt1" tx1="dk1" bg2="lt2" tx2="dk2" accent1="accent1" accent2="accent2" '
            'accent3="accent3" accent4="accent4" accent5="accent5" accent6="accent6" hlink="hlink" folHlink="folHlink"/>'
            '<p:sldLayoutIdLst><p:sldLayoutId id="2147483649" r:id="rId1"/></p:sldLayoutIdLst>'
            "<p:txStyles>"
            '<p:titleStyle><a:lvl1pPr><a:defRPr lang="zh-CN" sz="2800" b="1"/></a:lvl1pPr></p:titleStyle>'
            '<p:bodyStyle><a:lvl1pPr><a:defRPr lang="zh-CN" sz="1600"/></a:lvl1pPr></p:bodyStyle>'
            '<p:otherStyle><a:defPPr><a:defRPr lang="zh-CN" sz="1400"/></a:defPPr></p:otherStyle>'
            "</p:txStyles>"
            "</p:sldMaster>"
        )

    def _slide_master_rels_xml(self) -> str:
        return (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slideLayout" Target="../slideLayouts/slideLayout1.xml"/>'
            '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/theme" Target="../theme/theme1.xml"/>'
            "</Relationships>"
        )

    def _slide_layout_xml(self) -> str:
        return (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<p:sldLayout xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
            'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
            'type="blank" preserve="1">'
            '<p:cSld name="Blank">'
            "<p:spTree>"
            '<p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr>'
            '<p:grpSpPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="0" cy="0"/>'
            '<a:chOff x="0" y="0"/><a:chExt cx="0" cy="0"/></a:xfrm></p:grpSpPr>'
            "</p:spTree>"
            "</p:cSld>"
            "<p:clrMapOvr><a:masterClrMapping/></p:clrMapOvr>"
            "</p:sldLayout>"
        )

    def _slide_layout_rels_xml(self) -> str:
        return (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slideMaster" Target="../slideMasters/slideMaster1.xml"/>'
            "</Relationships>"
        )

    def _notes_master_xml(self) -> str:
        return (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<p:notesMaster xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
            'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main">'
            "<p:cSld>"
            '<p:bg><p:bgRef idx="1001"><a:schemeClr val="bg1"/></p:bgRef></p:bg>'
            "<p:spTree>"
            '<p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr>'
            '<p:grpSpPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="0" cy="0"/>'
            '<a:chOff x="0" y="0"/><a:chExt cx="0" cy="0"/></a:xfrm></p:grpSpPr>'
            "<p:sp>"
            '<p:nvSpPr><p:cNvPr id="2" name="Slide Image Placeholder 1"/>'
            '<p:cNvSpPr><a:spLocks noGrp="1" noRot="1" noChangeAspect="1"/></p:cNvSpPr>'
            '<p:nvPr><p:ph type="sldImg" idx="2"/></p:nvPr></p:nvSpPr>'
            '<p:spPr><a:xfrm><a:off x="685800" y="1143000"/><a:ext cx="5486400" cy="3086100"/></a:xfrm>'
            '<a:prstGeom prst="rect"><a:avLst/></a:prstGeom></p:spPr>'
            "</p:sp>"
            "<p:sp>"
            '<p:nvSpPr><p:cNvPr id="3" name="Notes Placeholder 2"/>'
            '<p:cNvSpPr><a:spLocks noGrp="1"/></p:cNvSpPr>'
            '<p:nvPr><p:ph type="body" idx="1"/></p:nvPr></p:nvSpPr>'
            '<p:spPr><a:xfrm><a:off x="685800" y="4572000"/><a:ext cx="5486400" cy="3657600"/></a:xfrm>'
            '<a:prstGeom prst="rect"><a:avLst/></a:prstGeom></p:spPr>'
            '<p:txBody><a:bodyPr/><a:lstStyle/><a:p><a:endParaRPr lang="zh-CN"/></a:p></p:txBody>'
            "</p:sp>"
            "<p:sp>"
            '<p:nvSpPr><p:cNvPr id="4" name="Slide Number Placeholder 3"/>'
            '<p:cNvSpPr><a:spLocks noGrp="1"/></p:cNvSpPr>'
            '<p:nvPr><p:ph type="sldNum" sz="quarter" idx="5"/></p:nvPr></p:nvSpPr>'
            '<p:spPr><a:xfrm><a:off x="3884613" y="8685213"/><a:ext cx="2971800" cy="457200"/></a:xfrm>'
            '<a:prstGeom prst="rect"><a:avLst/></a:prstGeom></p:spPr>'
            '<p:txBody><a:bodyPr/><a:lstStyle/><a:p><a:endParaRPr lang="en-US"/></a:p></p:txBody>'
            "</p:sp>"
            "</p:spTree>"
            "</p:cSld>"
            '<p:clrMap bg1="lt1" tx1="dk1" bg2="lt2" tx2="dk2" accent1="accent1" accent2="accent2" '
            'accent3="accent3" accent4="accent4" accent5="accent5" accent6="accent6" hlink="hlink" folHlink="folHlink"/>'
            '<p:notesStyle><a:lvl1pPr><a:defRPr lang="zh-CN" sz="1200"/></a:lvl1pPr></p:notesStyle>'
            "</p:notesMaster>"
        )

    def _notes_master_rels_xml(self) -> str:
        return (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/theme" Target="../theme/theme1.xml"/>'
            "</Relationships>"
        )

    def _core_props_xml(self) -> str:
        now = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        return (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties" '
            'xmlns:dc="http://purl.org/dc/elements/1.1/" '
            'xmlns:dcterms="http://purl.org/dc/terms/" '
            'xmlns:dcmitype="http://purl.org/dc/dcmitype/" '
            'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">'
            f"<dc:title>{xesc(self.deck_title)}</dc:title>"
            f"<dc:creator>{xesc(self.author)}</dc:creator>"
            f'<dcterms:created xsi:type="dcterms:W3CDTF">{now}</dcterms:created>'
            f'<dcterms:modified xsi:type="dcterms:W3CDTF">{now}</dcterms:modified>'
            "</cp:coreProperties>"
        )

    def _app_props_xml(self, n_slides: int, n_notes: int) -> str:
        return (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Properties xmlns="http://schemas.openxmlformats.org/officeDocument/2006/extended-properties" '
            'xmlns:vt="http://schemas.openxmlformats.org/officeDocument/2006/docPropsVTypes">'
            "<Application>nwafu-db-practicum build_pptx.py</Application>"
            "<PresentationFormat>Widescreen</PresentationFormat>"
            f"<Slides>{n_slides}</Slides>"
            f"<Notes>{n_notes}</Notes>"
            "<ScaleCrop>false</ScaleCrop>"
            "<LinksUpToDate>false</LinksUpToDate>"
            "<SharedDoc>false</SharedDoc>"
            "<HyperlinksChanged>false</HyperlinksChanged>"
            "<AppVersion>16.0000</AppVersion>"
            "</Properties>"
        )

    def _pres_props_xml(self) -> str:
        return (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<p:presentationPr xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
            'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main"/>'
        )

    def _view_props_xml(self) -> str:
        return (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<p:viewPr xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
            'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main">'
            '<p:normalViewPr><p:restoredLeft sz="15620"/><p:restoredTop sz="94660"/></p:normalViewPr>'
            "<p:slideViewPr><p:cSldViewPr><p:cViewPr varScale=\"1\">"
            '<p:scale><a:sx n="100" d="100"/><a:sy n="100" d="100"/></p:scale>'
            '<p:origin x="0" y="0"/></p:cViewPr></p:cSldViewPr></p:slideViewPr>'
            "</p:viewPr>"
        )

    def _table_styles_xml(self) -> str:
        return (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<a:tblStyleLst xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
            'def="{5C22544A-7EE6-4342-B048-85BDC9FD1C3A}"/>'
        )

    # -----------------------------------------------------------------------
    # Build archive
    # -----------------------------------------------------------------------
    def build(self, out_path: Path) -> dict[str, Any]:
        n_slides = len(self.slides_spec)
        slide_xmls: list[tuple[int, str, str]] = []
        notes_indices: list[int] = []
        notes_xmls: list[tuple[int, str, str]] = []
        per_slide_meta: list[dict[str, Any]] = []
        total_seconds = 0.0
        total_note_units = 0

        for idx, slide in enumerate(self.slides_spec, start=1):
            layout = str(slide.get("type") or "bullets").strip().lower()
            shapes: list[str] = []
            img_rels: list[tuple[str, str]] = []
            ids = ShapeIdGen(2)

            if layout == "cover":
                self._build_cover(shapes, ids, slide)
            else:
                self._chrome(shapes, ids, idx, n_slides, slide)
                if layout == "bullets":
                    self._build_bullets(shapes, ids, slide)
                elif layout == "two_col":
                    self._build_two_col(shapes, ids, slide, img_rels)
                elif layout == "table":
                    self._build_table(shapes, ids, slide)
                elif layout == "code":
                    self._build_code(shapes, ids, slide)
                elif layout == "summary":
                    self._build_summary(shapes, ids, slide)
                else:
                    raise ValueError(
                        f"Unknown slide type '{layout}' on slide {idx}. "
                        "Supported: cover, bullets, two_col, table, code, summary."
                    )

            raw_notes = slide.get("notes")
            notes_text = "\n".join(split_lines(raw_notes)).strip() if raw_notes is not None else ""
            has_notes = bool(notes_text)
            if has_notes:
                notes_indices.append(idx)
                notes_xmls.append((idx, self._notes_xml(idx, notes_text), self._notes_rels_xml(idx)))
                units = estimate_text_units(notes_text)
                total_note_units += units
            else:
                units = 0

            secs = float(slide["seconds"]) if slide.get("seconds") is not None else round(units / 200.0 * 60.0, 1)
            total_seconds += secs

            slide_xmls.append((idx, self._slide_xml(shapes), self._slide_rels_xml(idx, has_notes, img_rels)))
            per_slide_meta.append({
                "slide": idx,
                "type": layout,
                "title": str(slide.get("title") or ""),
                "seconds": round(secs, 1),
                "has_notes": has_notes,
                "notes_units": units,
            })

        out_path.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(out_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("[Content_Types].xml", self._content_types_xml(n_slides, notes_indices))
            zf.writestr("_rels/.rels", self._root_rels_xml())
            zf.writestr("docProps/core.xml", self._core_props_xml())
            zf.writestr("docProps/app.xml", self._app_props_xml(n_slides, len(notes_indices)))

            zf.writestr("ppt/presentation.xml", self._presentation_xml(n_slides))
            zf.writestr("ppt/_rels/presentation.xml.rels", self._presentation_rels_xml(n_slides))
            zf.writestr("ppt/presProps.xml", self._pres_props_xml())
            zf.writestr("ppt/viewProps.xml", self._view_props_xml())
            zf.writestr("ppt/tableStyles.xml", self._table_styles_xml())
            zf.writestr("ppt/theme/theme1.xml", self._theme_xml())

            zf.writestr("ppt/slideMasters/slideMaster1.xml", self._slide_master_xml())
            zf.writestr("ppt/slideMasters/_rels/slideMaster1.xml.rels", self._slide_master_rels_xml())
            zf.writestr("ppt/slideLayouts/slideLayout1.xml", self._slide_layout_xml())
            zf.writestr("ppt/slideLayouts/_rels/slideLayout1.xml.rels", self._slide_layout_rels_xml())
            zf.writestr("ppt/notesMasters/notesMaster1.xml", self._notes_master_xml())
            zf.writestr("ppt/notesMasters/_rels/notesMaster1.xml.rels", self._notes_master_rels_xml())

            for idx, sxml, srels in slide_xmls:
                zf.writestr(f"ppt/slides/slide{idx}.xml", sxml)
                zf.writestr(f"ppt/slides/_rels/slide{idx}.xml.rels", srels)
            for idx, nxml, nrels in notes_xmls:
                zf.writestr(f"ppt/notesSlides/notesSlide{idx}.xml", nxml)
                zf.writestr(f"ppt/notesSlides/_rels/notesSlide{idx}.xml.rels", nrels)
            for zip_name, raw_bytes in self.media_bytes.items():
                zf.writestr(f"ppt/media/{zip_name}", raw_bytes)

        return {
            "output": str(out_path),
            "slide_count": n_slides,
            "notes_count": len(notes_indices),
            "media_count": len(self.media_bytes),
            "planned_seconds": round(total_seconds, 1),
            "notes_spoken_units": total_note_units,
            "estimated_speaking_minutes": round(total_note_units / 200.0, 2),
            "expected_minutes": self.expected_minutes,
            "slides": per_slide_meta,
        }


def run_quality_audit(pptx_path: Path, expected_minutes: float) -> dict[str, Any]:
    script_dir = Path(__file__).resolve().parent
    if str(script_dir) not in sys.path:
        sys.path.insert(0, str(script_dir))
    import audit_pptx_quality  # type: ignore

    return audit_pptx_quality.audit_pptx(pptx_path, expected_minutes=expected_minutes)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Build an editable 16:9 .pptx deck from JSON using pure Python 3 stdlib."
    )
    parser.add_argument("--spec", type=Path, required=True, help="Path to deck JSON specification.")
    parser.add_argument("--out", type=Path, required=True, help="Output .pptx file path.")
    parser.add_argument(
        "--no-audit",
        action="store_true",
        help="Skip automatic post-build audit via audit_pptx_quality.py.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Print build summary (and audit result) as JSON to stdout.",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    if not args.spec.exists():
        print(f"ERROR: spec file not found: {args.spec}", file=sys.stderr)
        return 1

    try:
        spec = json.loads(args.spec.read_text(encoding="utf-8"))
        builder = DeckBuilder(spec, spec_dir=args.spec.resolve().parent)
        summary = builder.build(args.out)
    except Exception as exc:
        print(f"ERROR: failed to build PPTX: {exc}", file=sys.stderr)
        return 1

    audit_result: dict[str, Any] | None = None
    exit_code = 0
    if not args.no_audit:
        audit_result = run_quality_audit(args.out, expected_minutes=builder.expected_minutes)
        summary["audit"] = {
            "finding_counts": audit_result["finding_counts"],
            "findings": audit_result["findings"],
        }
        if audit_result["finding_counts"]["high"] > 0:
            exit_code = 1

    if args.json:
        print(json.dumps(summary, indent=2, ensure_ascii=False))
    else:
        print(
            f"Built: {summary['output']} | "
            f"slides={summary['slide_count']}, notes={summary['notes_count']}, "
            f"media={summary['media_count']}, planned={summary['planned_seconds']:.0f}s, "
            f"est_talk={summary['estimated_speaking_minutes']:.2f}m"
        )
        if audit_result is not None:
            counts = audit_result["finding_counts"]
            print(
                f"Audit: high={counts['high']}, medium={counts['medium']}, low={counts['low']}"
            )
            for item in audit_result["findings"]:
                sl = f"slide {item['slide']}" if item["slide"] is not None else "deck"
                print(f"  - [{item['severity']}] {sl} ({item['code']}): {item['message']}")
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
