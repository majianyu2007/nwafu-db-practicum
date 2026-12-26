#!/usr/bin/env python3
"""Zero-dependency pure Python 3 stdlib editable .pptx builder.

Builds a 16:9 widescreen (13.333" x 7.5", 12192000 x 6858000 EMU) OOXML
presentation styled for Chinese university course defenses (large back-row
readable fonts, balanced full-canvas layout, NWAFU deep-green academic theme,
zero slide meta-junk like pacing tags or takeaway banners).

Supported slide layouts (`type`):
  - cover    : Full-width solid banner title, subtitle, centered metadata
  - bullets  : Large-font bullet list or tall clean highlight cards
  - two_col  : Left takeaways/stats + right PNG/JPEG, vector diagram, or callout
  - table    : Native editable `<a:tbl>` shaded-header / three-line table
  - code     : Full-height monospace SQL/PL-SQL panel + highlight cards
  - summary  : Balanced foreground wrap-up (core achievements/debugging + limitations & next steps)
  - closing  : Mirror banner slide ("请各位老师批评指正！") + presenter info

Notes & compatibility:
  - `seconds` in JSON is used ONLY for speaker-note pacing & audit estimation
    and is NEVER rendered on any slide.
  - Legacy `takeaway` fields are accepted silently and NOT rendered as footer
    banners on slides.
  - Empty dashed placeholder boxes (`待补截图`) are never drawn; if a `two_col`
    slide omits `image`/`diagram`/`callout`, text expands cleanly full-width.

CLI:
  python3 scripts/ppt/build_pptx.py --spec <deck.json> --out <deck.pptx> [--workspace <ws>] [--no-audit] [--json]
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import math
import os
import re
import struct
import sys
import uuid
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

MARGIN_L = 502920    # 0.55 in
MARGIN_R = 502920    # 0.55 in
CONTENT_W = SLIDE_CX - MARGIN_L - MARGIN_R  # 11186160 EMU (12.233 in)

# Generous vertical canvas: header ends ~1.22 in, body fills 1.43 in -> 6.95 in (73.6% of height!)
HEADER_KICKER_Y = 175000
HEADER_KICKER_H = 300000
HEADER_TITLE_Y = 470000
HEADER_TITLE_H = 570000
HEADER_RULE_Y = 1100000
HEADER_RULE_H = 44450     # ~3.5 pt primary accent bar

BODY_Y = 1320000
BODY_BOTTOM = 6360000
BODY_H = BODY_BOTTOM - BODY_Y  # 5040000 EMU (~5.51 in)

FOOTER_Y = 6440000
FOOTER_H = 290000

# ---------------------------------------------------------------------------
# Default NWAFU academic defense theme
# ---------------------------------------------------------------------------
DEFAULT_THEME = {
    "primary": "1B5E20",      # Deep forest green
    "primary_dark": "144618",
    "primary_soft": "E8F5E9",
    "accent": "B7791F",       # Subtle wheat gold
    "accent_soft": "FEF7E6",
    "ink": "1E293B",          # Title slate
    "body": "334155",         # Body slate
    "muted": "475569",        # Readable caption slate
    "card_bg": "F8FAFC",      # Crisp light tint card
    "border": "CBD5E1",       # Clean hairline border
    "white": "FFFFFF",
    "code_bg": "1E293B",      # Dark slate code panel
    "code_fg": "F1F5F9",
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
    "DROP", "TRUNCATE", "LPAD", "RPAD", "MOD", "TRUNC", "TO_DATE", "TO_TIMESTAMP",
    "TO_CHAR", "COALESCE", "NEXTVAL", "CURRVAL", "ROWNUM", "FETCH", "FIRST",
    "ROWS", "ONLY", "SAVEPOINT", "UPDATING", "INSERTING", "DELETING", "PRAGMA",
    "AUTONOMOUS_TRANSACTION", "OUTER", "CROSS", "USING", "MATCHED", "MERGE",
    "WHILE", "BODY", "NVL2", "DECODE", "ROUND", "FLOOR", "CEIL", "UPPER",
    "LOWER", "LENGTH", "SUBSTR", "INSTR", "ELSIF",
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


def estimate_wrapped_lines(text: str, width_emu: int, font_pt: float) -> int:
    """Rough CJK-aware line-count estimator for adaptive card sizing."""
    if not text:
        return 1
    usable_pt = max(60.0, width_emu / EMU_PER_PT)
    max_lines = 0
    for para in text.splitlines() or [text]:
        vis_em = 0.0
        for ch in para:
            code = ord(ch)
            if 0x2E80 <= code <= 0x9FFF or 0xFF00 <= code <= 0xFFEF or 0x3000 <= code <= 0x303F:
                vis_em += 1.0
            else:
                vis_em += 0.56
        lines = max(1, math.ceil((vis_em * font_pt) / usable_pt))
        max_lines = max(max_lines, lines) if para == "" else max_lines + lines
    return max(1, max_lines)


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

    if data[:8] == b"\x89PNG\r\n\x1a\n":
        if data[12:16] != b"IHDR":
            raise ValueError(f"Invalid PNG missing IHDR header: {path}")
        width, height = struct.unpack(">II", data[16:24])
        if width <= 0 or height <= 0:
            raise ValueError(f"Invalid PNG dimensions ({width}x{height}): {path}")
        return "png", "image/png", width, height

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
    line_spc_pct: int | None = 122000,
    space_before_pt: float = 0,
    space_after_pt: float = 0,
    end_size_pt: float = 16,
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
    end_rpr = (
        f'<a:endParaRPr lang="zh-CN" sz="{pt(end_size_pt)}" dirty="0">'
        f'<a:solidFill><a:srgbClr val="{end_color}"/></a:solidFill></a:endParaRPr>'
    )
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


def _resolve_image_spec(raw_image: Any) -> tuple[str, str, str] | None:
    """Resolve slide `image` field (string path or {path, fit, alt} object).

    Returns ``(path, fit, alt)`` or ``None`` when absent/empty.
    """
    if raw_image is None:
        return None
    if isinstance(raw_image, str):
        path = raw_image.strip()
        return (path, "contain", "") if path else None
    if isinstance(raw_image, dict):
        path = str(raw_image.get("path") or "").strip()
        if not path:
            raise ValueError("Slide 'image' object must specify a non-empty 'path'.")
        fit = str(raw_image.get("fit") or "contain").strip().lower()
        if fit not in ("contain", "cover"):
            raise ValueError(f"Unsupported image fit {fit!r}; expected 'contain' or 'cover'.")
        alt = str(raw_image.get("alt") or "").strip()
        return (path, fit, alt)
    raise ValueError(
        f"Unsupported slide 'image' value type {type(raw_image).__name__}; expected string or object."
    )


def cover_crop_rect(box_w: int, box_h: int, img_w: int, img_h: int) -> dict[str, int] | None:
    """Compute centered OOXML `<a:srcRect>` values (1/100000 units) for `fit='cover'`."""
    img_ratio = img_w / img_h
    box_ratio = box_w / box_h
    if abs(img_ratio - box_ratio) < 1e-4:
        return None
    if img_ratio > box_ratio:
        crop_frac = (1.0 - box_ratio / img_ratio) / 2.0
        val = max(0, min(49000, int(round(crop_frac * 100000))))
        return {"l": val, "r": val, "t": 0, "b": 0} if val else None
    crop_frac = (1.0 - img_ratio / box_ratio) / 2.0
    val = max(0, min(49000, int(round(crop_frac * 100000))))
    return {"l": 0, "r": 0, "t": val, "b": val} if val else None


def pic_shape(
    sid: int,
    name: str,
    rel_id: str,
    x: int,
    y: int,
    w: int,
    h: int,
    descr: str = "",
    src_rect: dict[str, int] | None = None,
) -> str:
    src_rect_xml = (
        f'<a:srcRect l="{src_rect["l"]}" r="{src_rect["r"]}" t="{src_rect["t"]}" b="{src_rect["b"]}"/>'
        if src_rect
        else ""
    )
    return (
        "<p:pic>"
        "<p:nvPicPr>"
        f'<p:cNvPr id="{sid}" name="{xesc(name)}" descr="{xesc(descr)}"/>'
        '<p:cNvPicPr><a:picLocks noChangeAspect="1"/></p:cNvPicPr>'
        "<p:nvPr/>"
        "</p:nvPicPr>"
        "<p:blipFill>"
        f'<a:blip r:embed="{rel_id}"/>'
        f"{src_rect_xml}"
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
    font_size_pt: float = 14.5,
    header_size_pt: float = 16.0,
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
            top_b = _cell_border("a:lnT", primary, 1.75) if is_header else _cell_border("a:lnT", None)
            bot_b = (
                _cell_border("a:lnB", primary, 1.25)
                if is_header
                else (_cell_border("a:lnB", primary, 1.75) if is_last_row else _cell_border("a:lnB", border, 0.75))
            )
        else:
            fill_hex = primary if is_header else (card_bg if row_idx % 2 == 1 else white)
            is_table_id = (not is_header) and align == "l" and len(text) <= 24 and text.startswith("t_")
            text_color = white if is_header else (ink if is_table_id else body_color)
            top_b = _cell_border("a:lnT", primary, 1.0) if is_header else _cell_border("a:lnT", None)
            bot_b = (
                _cell_border("a:lnB", primary, 1.5)
                if (is_header or is_last_row)
                else _cell_border("a:lnB", border, 0.75)
            )

        left_b = _cell_border("a:lnL", None)
        right_b = _cell_border("a:lnR", None)
        fill_xml = (
            f'<a:solidFill><a:srgbClr val="{fill_hex}"/></a:solidFill>'
            if fill_hex
            else "<a:noFill/>"
        )
        fsize = header_size_pt if is_header else font_size_pt
        is_bold = is_header or (style != "three_line" and align == "l" and len(text) <= 24 and text.startswith("t_"))
        p_run = run_xml(text, font_sans, font_sans, fsize, text_color, bold=is_bold)
        p_xml = para_xml([p_run], align=align, line_spc_pct=116000, end_size_pt=fsize, end_color=text_color)
        mar_lr = int(round(11 * EMU_PER_PT))
        mar_tb = int(round(6 * EMU_PER_PT))
        return (
            "<a:tc>"
            f"<a:txBody><a:bodyPr/><a:lstStyle/>{p_xml}</a:txBody>"
            f'<a:tcPr marL="{mar_lr}" marR="{mar_lr}" marT="{mar_tb}" marB="{mar_tb}" anchor="ctr">'
            f"{left_b}{right_b}{top_b}{bot_b}{fill_xml}"
            "</a:tcPr>"
            "</a:tc>"
        )

    tr_list: list[str] = []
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
    def __init__(
        self,
        spec: dict[str, Any],
        spec_dir: Path,
        workspace: Path | None = None,
        spec_path: Path | None = None,
        submission_mode: str | None = None,
        anonymous: bool = False,
    ) -> None:
        self.spec = spec
        self.spec_dir = Path(spec_dir).expanduser().resolve()
        self.spec_path = (
            Path(spec_path).expanduser().resolve()
            if spec_path is not None
            else (self.spec_dir / "deck.json")
        )
        self.workspace = (
            Path(workspace).expanduser().resolve()
            if workspace is not None
            else None
        )
        if submission_mode is not None and submission_mode not in ("sample", "identified", "anonymous"):
            raise ValueError(
                f"Unsupported submission_mode {submission_mode!r}; expected 'sample', 'identified', or 'anonymous'."
            )
        self.submission_mode = "anonymous" if anonymous else (submission_mode or "identified")
        self.theme = dict(DEFAULT_THEME)
        raw_theme = spec.get("theme") or {}
        if isinstance(raw_theme, dict):
            for k in (
                "primary", "primary_dark", "primary_soft",
                "accent", "accent_soft", "ink", "body",
                "muted", "card_bg", "border", "code_bg", "code_fg",
            ):
                if k in raw_theme:
                    self.theme[k] = norm_hex(str(raw_theme[k]), self.theme[k])
            if raw_theme.get("font_sans"):
                self.theme["font_sans"] = str(raw_theme["font_sans"])
            if raw_theme.get("font_mono"):
                self.theme["font_mono"] = str(raw_theme["font_mono"])

        self.deck_title = str(spec.get("title") or "数据库综合实践汇报")
        self.short_title = str(spec.get("short_title") or self.deck_title)
        raw_expected = spec.get("expected_minutes")
        if raw_expected is None:
            _scripts_dir = Path(__file__).resolve().parent.parent
            if str(_scripts_dir) not in sys.path:
                sys.path.insert(0, str(_scripts_dir))
            from core.course_config import load_course_config

            self.expected_minutes = float(load_course_config().defense_minutes)
        else:
            self.expected_minutes = float(raw_expected)
        self.author = str(spec.get("author") or "NWAFU")
        self.slides_spec: list[dict[str, Any]] = list(spec.get("slides") or [])
        if not self.slides_spec:
            raise ValueError("Deck spec must contain at least one slide in 'slides'.")

        self.media_map: dict[Path, tuple[str, str, str, int, int]] = {}
        self.media_bytes: dict[str, bytes] = {}
        self.media_exts: dict[str, str] = {}

    def _resolve_asset_path(self, raw_path: str) -> Path:
        _scripts_dir = Path(__file__).resolve().parent.parent
        if str(_scripts_dir) not in sys.path:
            sys.path.insert(0, str(_scripts_dir))
        try:
            from core.lifecycle import resolve_ppt_asset  # type: ignore
        except ImportError:
            resolve_ppt_asset = None

        if resolve_ppt_asset is not None:
            return resolve_ppt_asset(self.workspace, self.spec_path, raw_path)

        cand = Path(raw_path)
        if cand.is_absolute():
            return cand.resolve()
        rel_spec = (self.spec_dir / cand).resolve()
        if rel_spec.exists():
            return rel_spec
        if self.workspace is not None:
            rel_ws = (self.workspace / cand).resolve()
            if rel_ws.exists():
                return rel_ws
            # Never fall back to process Path.cwd() when workspace is specified.
            return rel_spec
        return cand.resolve()

    def _register_image(self, raw_path: str) -> tuple[str, int, int]:
        cand = self._resolve_asset_path(raw_path)
        if not cand.exists():
            checked = (
                f"{cand} or {(self.workspace / raw_path).resolve()}"
                if self.workspace is not None and not Path(raw_path).is_absolute()
                else str(cand)
            )
            raise FileNotFoundError(f"Referenced image not found: {raw_path} (checked {checked})")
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
        """Crisp lecture-hall header + subtle bottom-right page number ONLY.

        Intentionally omits pacing tags (`建议用时`) and takeaway footer strips.
        """
        t = self.theme
        fs = t["font_sans"]
        kicker = str(slide.get("kicker") or "")
        title = str(slide.get("title") or "")

        # Top edge color bar
        shapes.append(
            rect_shape(ids.next_id(), "TopAccentBar", 0, 0, SLIDE_CX, 63500, fill_hex=t["primary"])
        )

        # Readable section kicker (15 pt bold) — never tiny ants
        if kicker:
            p = para_xml(
                [run_xml(kicker, fs, fs, 15.0, t["primary"], bold=True)],
                line_spc_pct=100000,
                end_size_pt=15.0,
                end_color=t["primary"],
            )
            shapes.append(textbox(ids.next_id(), "Kicker", MARGIN_L, HEADER_KICKER_Y, CONTENT_W, HEADER_KICKER_H, [p], anchor="b"))

        # Large bold slide title (28 pt single line, 24 pt for longer titles)
        title_size = 28.0 if len(title) <= 20 else (26.0 if len(title) <= 24 else 24.0)
        tp = para_xml(
            [run_xml(title, fs, fs, title_size, t["ink"], bold=True)],
            line_spc_pct=108000,
            end_size_pt=title_size,
            end_color=t["ink"],
        )
        shapes.append(textbox(ids.next_id(), "SlideTitle", MARGIN_L, HEADER_TITLE_Y, CONTENT_W, HEADER_TITLE_H, [tp], anchor="ctr"))

        # Crisp divider rule + chapter progress indicator proportional to slide_no / total
        shapes.append(rect_shape(ids.next_id(), "HeaderRule", MARGIN_L, HEADER_RULE_Y, CONTENT_W, 19050, fill_hex=t["border"]))
        progress_ratio = max(0.08, min(1.0, slide_no / max(1, total)))
        progress_w = int(round(CONTENT_W * progress_ratio))
        shapes.append(rect_shape(ids.next_id(), "HeaderRuleAccent", MARGIN_L, HEADER_RULE_Y - 12700, progress_w, HEADER_RULE_H, fill_hex=t["primary"]))

        # Corner page number ONLY (12 pt)
        fp_r = para_xml(
            [run_xml(f"{slide_no} / {total}", fs, fs, 12.0, t["muted"], bold=True)],
            align="r",
            line_spc_pct=100000,
            end_size_pt=12.0,
            end_color=t["muted"],
        )
        shapes.append(textbox(ids.next_id(), "FooterPageNum", SLIDE_CX - MARGIN_R - 1400000, FOOTER_Y, 1400000, FOOTER_H, [fp_r], anchor="ctr"))

    # ---- Layout 1: Cover (Full-width academic banner style) ----
    def _build_cover(self, shapes: list[str], ids: ShapeIdGen, slide: dict[str, Any]) -> None:
        t = self.theme
        fs = t["font_sans"]

        # Clean top institutional bar + crisp thin rule
        shapes.append(rect_shape(ids.next_id(), "CoverTopBar", 0, 0, SLIDE_CX, 63500, fill_hex=t["primary"]))
        kicker = str(slide.get("kicker") or "西北农林科技大学 · 《数据库综合实践》课程汇报")
        kp = para_xml(
            [run_xml(kicker, fs, fs, 18.0, t["primary"], bold=True)],
            line_spc_pct=105000,
            end_size_pt=18.0,
            end_color=t["primary"],
        )
        shapes.append(textbox(ids.next_id(), "CoverKicker", MARGIN_L, 260000, CONTENT_W, 420000, [kp], anchor="ctr"))
        shapes.append(rect_shape(ids.next_id(), "CoverTopRule", 0, 820000, SLIDE_CX, 38100, fill_hex=t["primary"]))

        # Bold full-width solid primary banner dominating center of slide
        banner_y = 1480000
        banner_h = 3040000
        shapes.append(rect_shape(ids.next_id(), "CoverBanner", 0, banner_y, SLIDE_CX, banner_h, fill_hex=t["primary"]))
        shapes.append(rect_shape(ids.next_id(), "CoverGoldTrim", 0, banner_y + banner_h, SLIDE_CX, 76200, fill_hex=t["accent"]))

        title = str(slide.get("title") or self.deck_title)
        subtitle = str(slide.get("subtitle") or "")
        title_pt = 40.0 if len(title) <= 16 else (36.0 if len(title) <= 22 else 32.0)

        banner_paras = [
            para_xml(
                [run_xml(title, fs, fs, title_pt, t["white"], bold=True)],
                align="ctr",
                line_spc_pct=120000,
                space_after_pt=14 if subtitle else 0,
                end_size_pt=title_pt,
                end_color=t["white"],
            )
        ]
        if subtitle:
            banner_paras.append(
                para_xml(
                    [run_xml(subtitle, fs, fs, 20.0, t["primary_soft"])],
                    align="ctr",
                    line_spc_pct=125000,
                    end_size_pt=20.0,
                    end_color=t["primary_soft"],
                )
            )
        shapes.append(
            textbox(
                ids.next_id(), "CoverTitle",
                MARGIN_L + 160000, banner_y + 180000, CONTENT_W - 320000, banner_h - 360000,
                banner_paras, anchor="ctr",
            )
        )

        # Clean centered metadata lines below banner (18 pt, easy to read)
        meta = slide.get("meta") or []
        if meta:
            meta_paras: list[str] = []
            for idx, item in enumerate(meta):
                if isinstance(item, dict):
                    lbl = str(item.get("label") or "").strip()
                    val = str(item.get("value") or "").strip()
                    runs = []
                    if lbl:
                        runs.append(run_xml(f"{lbl}：", fs, fs, 18.0, t["muted"], bold=True))
                    runs.append(run_xml(val, fs, fs, 18.0, t["ink"], bold=False))
                else:
                    runs = [run_xml(str(item).strip(), fs, fs, 18.0, t["ink"])]
                meta_paras.append(
                    para_xml(
                        runs,
                        align="ctr",
                        line_spc_pct=128000,
                        space_after_pt=8 if idx < len(meta) - 1 else 0,
                        end_size_pt=18.0,
                        end_color=t["ink"],
                    )
                )
            shapes.append(
                textbox(
                    ids.next_id(), "CoverMeta",
                    MARGIN_L, 4880000, CONTENT_W, 1650000,
                    meta_paras, anchor="ctr",
                )
            )

    # ---- Layout 7: Closing (Mirror banner: "请各位老师批评指正！") ----
    def _build_closing(self, shapes: list[str], ids: ShapeIdGen, slide: dict[str, Any]) -> None:
        t = self.theme
        fs = t["font_sans"]

        shapes.append(rect_shape(ids.next_id(), "ClosingTopBar", 0, 0, SLIDE_CX, 63500, fill_hex=t["primary"]))
        kicker = str(slide.get("kicker") or "西北农林科技大学 · 《数据库综合实践》课程汇报")
        kp = para_xml(
            [run_xml(kicker, fs, fs, 18.0, t["primary"], bold=True)],
            line_spc_pct=105000,
            end_size_pt=18.0,
            end_color=t["primary"],
        )
        shapes.append(textbox(ids.next_id(), "ClosingKicker", MARGIN_L, 260000, CONTENT_W, 420000, [kp], anchor="ctr"))
        shapes.append(rect_shape(ids.next_id(), "ClosingTopRule", 0, 820000, SLIDE_CX, 38100, fill_hex=t["primary"]))

        banner_y = 1780000
        banner_h = 2560000
        shapes.append(rect_shape(ids.next_id(), "ClosingBanner", 0, banner_y, SLIDE_CX, banner_h, fill_hex=t["primary"]))
        shapes.append(rect_shape(ids.next_id(), "ClosingGoldTrim", 0, banner_y + banner_h, SLIDE_CX, 76200, fill_hex=t["accent"]))

        title = str(slide.get("title") or "请各位老师批评指正！")
        subtitle = str(slide.get("subtitle") or "")
        paras = [
            para_xml(
                [run_xml(title, fs, fs, 44.0, t["white"], bold=True)],
                align="ctr",
                line_spc_pct=115000,
                space_after_pt=12 if subtitle else 0,
                end_size_pt=44.0,
                end_color=t["white"],
            )
        ]
        if subtitle:
            paras.append(
                para_xml(
                    [run_xml(subtitle, fs, fs, 20.0, t["primary_soft"])],
                    align="ctr",
                    line_spc_pct=120000,
                    end_size_pt=20.0,
                    end_color=t["primary_soft"],
                )
            )
        shapes.append(
            textbox(
                ids.next_id(), "ClosingTitle",
                MARGIN_L, banner_y + 180000, CONTENT_W, banner_h - 360000,
                paras, anchor="ctr",
            )
        )

        meta = slide.get("meta") or []
        if meta:
            meta_paras: list[str] = []
            for idx, item in enumerate(meta):
                if isinstance(item, dict):
                    lbl = str(item.get("label") or "").strip()
                    val = str(item.get("value") or "").strip()
                    runs = []
                    if lbl:
                        runs.append(run_xml(f"{lbl}：", fs, fs, 18.0, t["muted"], bold=True))
                    runs.append(run_xml(val, fs, fs, 18.0, t["ink"]))
                else:
                    runs = [run_xml(str(item).strip(), fs, fs, 18.0, t["ink"])]
                meta_paras.append(
                    para_xml(
                        runs,
                        align="ctr",
                        line_spc_pct=128000,
                        space_after_pt=8 if idx < len(meta) - 1 else 0,
                        end_size_pt=18.0,
                        end_color=t["ink"],
                    )
                )
            shapes.append(
                textbox(
                    ids.next_id(), "ClosingMeta",
                    MARGIN_L, 4780000, CONTENT_W, 1550000,
                    meta_paras, anchor="ctr",
                )
            )

    # ---- Layout 2: Bullets / Tall Clean Cards ----
    def _build_bullets(self, shapes: list[str], ids: ShapeIdGen, slide: dict[str, Any]) -> None:
        t = self.theme
        fs = t["font_sans"]
        cards = slide.get("cards") or []
        bullets = slide.get("bullets") or []
        lead_text = str(slide.get("lead") or "")

        cur_y = BODY_Y
        avail_h = BODY_H
        if lead_text:
            lp = para_xml(
                [run_xml(lead_text, fs, fs, 18.0, t["body"])],
                line_spc_pct=125000,
                end_size_pt=18.0,
                end_color=t["body"],
            )
            shapes.append(textbox(ids.next_id(), "LeadLine", MARGIN_L, cur_y, CONTENT_W, 560000, [lp], anchor="t"))
            cur_y += 660000
            avail_h -= 660000

        if cards:
            n = min(len(cards), 3)
            gap = 280000
            card_w = (CONTENT_W - gap * (n - 1)) // n
            inner_text_w = max(800000, card_w - int(round(30 * EMU_PER_PT)))

            def _card_natural_h(card: dict[str, Any]) -> int:
                raw_tag = str(card.get("tag") or "").strip()
                c_title = str(card.get("title") or "")
                c_body = str(card.get("body") or card.get("text") or "")
                c_items = card.get("items") or []
                title_len = estimate_text_units(c_title)
                if n >= 3 and title_len >= 18:
                    c_title_pt = 16.5
                elif n >= 3 and title_len >= 14:
                    c_title_pt = 18.0
                elif title_len >= 22:
                    c_title_pt = 18.5
                else:
                    c_title_pt = 20.5
                h_pt = 36.0 + 28.0  # top/bottom padding + breathing room
                if raw_tag:
                    h_pt += estimate_wrapped_lines(raw_tag, inner_text_w, 14.5) * 14.5 * 1.15 + 8.0
                h_pt += estimate_wrapped_lines(c_title, inner_text_w, c_title_pt) * c_title_pt * 1.2 + 12.0
                if c_body:
                    h_pt += estimate_wrapped_lines(c_body, inner_text_w, 16.5) * 16.5 * 1.35 + 10.0
                for bi in c_items:
                    bl, bt = parse_item(bi)
                    line_txt = "▪  " + (f"{bl}：" if bl else "") + bt
                    h_pt += estimate_wrapped_lines(line_txt, inner_text_w, 16.0) * 16.0 * 1.34 + 10.0
                return int(round(h_pt * EMU_PER_PT))

            natural_card_h = max(_card_natural_h(c) for c in cards[:n])
            if bullets:
                scope_inner_w = max(1200000, CONTENT_W - 440000)
                scope_h_pt = 34.0
                for idx, bi in enumerate(bullets):
                    bl, bt = parse_item(bi)
                    line_txt = "▸  " + (f"{bl}：" if bl else "") + bt
                    scope_h_pt += estimate_wrapped_lines(line_txt, scope_inner_w, 16.5) * 16.5 * 1.32
                    if idx < len(bullets) - 1:
                        scope_h_pt += 14.0
                scope_gap = 300000
                max_card_h = max(1800000, int(avail_h * 0.60))
                card_h = max(1850000, min(max_card_h, natural_card_h))
                scope_h = max(1080000, min(avail_h - card_h - scope_gap, int(round(scope_h_pt * EMU_PER_PT))))
                stack_h = card_h + scope_gap + scope_h
                cards_y = cur_y + max(0, int((avail_h - stack_h) * 0.36))
            else:
                scope_gap = 0
                scope_h = 0
                card_h = max(2100000, min(avail_h, natural_card_h + 200000))
                cards_y = cur_y + max(0, int((avail_h - card_h) * 0.38))

            for i, card in enumerate(cards[:n]):
                cx = MARGIN_L + i * (card_w + gap)
                shapes.append(
                    rect_shape(
                        ids.next_id(), f"CardBg{i + 1}", cx, cards_y, card_w, card_h,
                        fill_hex=t["card_bg"], line_hex=t["border"], line_pt=0.75,
                    )
                )
                bar_color = t["primary"] if i % 2 == 0 else t["accent"]
                shapes.append(rect_shape(ids.next_id(), f"CardBar{i + 1}", cx, cards_y, card_w, 63500, fill_hex=bar_color))

                raw_tag = str(card.get("tag") or "").strip()
                c_title = str(card.get("title") or "")
                c_body = card.get("body") or card.get("text") or ""
                c_items = card.get("items") or []

                paras: list[str] = []
                if raw_tag:
                    paras.append(
                        para_xml(
                            [run_xml(raw_tag, fs, fs, 14.5, bar_color, bold=True)],
                            line_spc_pct=110000, space_after_pt=8,
                            end_size_pt=14.5, end_color=bar_color,
                        )
                    )
                # Dynamic title sizing for Chinese cards to prevent single-character orphan wraps
                title_len = estimate_text_units(c_title)
                if n >= 3 and title_len >= 18:
                    c_title_pt = 16.5
                elif n >= 3 and title_len >= 14:
                    c_title_pt = 18.0
                elif title_len >= 22:
                    c_title_pt = 18.5
                else:
                    c_title_pt = 20.5
                paras.append(
                    para_xml(
                        [run_xml(c_title, fs, fs, c_title_pt, t["ink"], bold=True)],
                        line_spc_pct=118000, space_after_pt=12,
                        end_size_pt=c_title_pt, end_color=t["ink"],
                    )
                )
                if c_body:
                    paras.append(
                        para_xml(
                            [run_xml(str(c_body), fs, fs, 16.5, t["body"])],
                            line_spc_pct=135000, space_after_pt=10,
                            end_size_pt=16.5, end_color=t["body"],
                        )
                    )
                for idx_bi, bi in enumerate(c_items):
                    bl, bt = parse_item(bi)
                    runs = [run_xml("▪  ", fs, fs, 15.0, bar_color, bold=True)]
                    if bl:
                        runs.append(run_xml(bl + "：", fs, fs, 16.0, t["ink"], bold=True))
                    runs.append(run_xml(bt, fs, fs, 16.0, t["body"]))
                    paras.append(
                        para_xml(
                            runs, line_spc_pct=132000,
                            space_after_pt=10 if idx_bi < len(c_items) - 1 else 0,
                            end_size_pt=16.0, end_color=t["body"],
                        )
                    )

                shapes.append(
                    textbox(
                        ids.next_id(), f"CardText{i + 1}",
                        cx, cards_y, card_w, card_h,
                        paras, anchor="ctr",
                        pad_l_pt=15, pad_r_pt=15, pad_t_pt=16, pad_b_pt=16,
                    )
                )
            cur_y = cards_y + card_h + scope_gap
            avail_h = scope_h if bullets else 0

        if bullets and avail_h >= 600000:
            # Fill lower band cleanly with soft subtle tinted panel if paired with cards
            if cards:
                shapes.append(
                    rect_shape(
                        ids.next_id(), "ScopePanel",
                        MARGIN_L, cur_y, CONTENT_W, avail_h,
                        fill_hex=t["primary_soft"], line_hex=t["border"], line_pt=0.75,
                    )
                )
                shapes.append(
                    rect_shape(
                        ids.next_id(), "ScopeBar",
                        MARGIN_L, cur_y, 63500, avail_h,
                        fill_hex=t["primary"],
                    )
                )
                self._render_bullet_rows(
                    shapes, ids,
                    MARGIN_L + 260000, cur_y + 100000,
                    CONTENT_W - 440000, avail_h - 200000,
                    bullets, font_size=16.5, anchor="ctr",
                )
            else:
                self._render_bullet_rows(
                    shapes, ids,
                    MARGIN_L, cur_y, CONTENT_W, avail_h,
                    bullets, font_size=18.5, space_after_pt=18, anchor="ctr",
                )

    def _render_bullet_rows(
        self,
        shapes: list[str],
        ids: ShapeIdGen,
        x: int,
        y: int,
        w: int,
        h: int,
        items: list[Any],
        font_size: float = 16.5,
        marker_color: str | None = None,
        space_after_pt: float = 14,
        anchor: str = "t",
    ) -> None:
        t = self.theme
        fs = t["font_sans"]
        m_color = marker_color or t["primary"]
        paras = []
        for idx, item in enumerate(items):
            lead, body = parse_item(item)
            runs = [run_xml("▸  ", fs, fs, font_size, m_color, bold=True)]
            if lead:
                runs.append(run_xml(f"{lead}：", fs, fs, font_size, t["ink"], bold=True))
            runs.append(run_xml(body, fs, fs, font_size, t["body"]))
            paras.append(
                para_xml(
                    runs,
                    line_spc_pct=130000,
                    space_after_pt=space_after_pt if idx < len(items) - 1 else 0,
                    end_size_pt=font_size,
                    end_color=t["body"],
                )
            )
        shapes.append(textbox(ids.next_id(), "BulletList", x, y, w, h, paras, anchor=anchor))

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

        image_spec = _resolve_image_spec(slide.get("image"))
        diagram = slide.get("diagram")
        callout = slide.get("callout")
        has_right = image_spec is not None or isinstance(diagram, dict) or isinstance(callout, dict)

        left_bullets = slide.get("bullets") or slide.get("left_bullets") or []
        stats = slide.get("stats") or []
        left_title = str(slide.get("left_title") or "")

        if not has_right:
            # Never draw empty dashed placeholder boxes — gracefully expand content full-width
            ly = BODY_Y
            if left_title:
                lp = para_xml(
                    [run_xml(left_title, fs, fs, 20.0, t["primary"], bold=True)],
                    line_spc_pct=115000, end_size_pt=20.0, end_color=t["primary"],
                )
                shapes.append(textbox(ids.next_id(), "LeftHeading", MARGIN_L, ly, CONTENT_W, 440000, [lp], anchor="t"))
                ly += 540000
            if stats:
                sgap = 240000
                sc = min(len(stats), 4)
                sw = (CONTENT_W - sgap * (sc - 1)) // sc
                sh = 1180000
                for si, st in enumerate(stats[:sc]):
                    sx = MARGIN_L + si * (sw + sgap)
                    shapes.append(rect_shape(ids.next_id(), f"StatCard{si + 1}", sx, ly, sw, sh, fill_hex=t["card_bg"], line_hex=t["border"], line_pt=0.75))
                    shapes.append(rect_shape(ids.next_id(), f"StatBar{si + 1}", sx, ly, sw, 57150, fill_hex=t["primary"]))
                    ps = [
                        para_xml([run_xml(str(st.get("value") or ""), fs, fs, 30.0, t["primary"], bold=True)], align="ctr", line_spc_pct=110000, space_after_pt=4, end_size_pt=30.0, end_color=t["primary"]),
                        para_xml([run_xml(str(st.get("label") or ""), fs, fs, 15.0, t["muted"])], align="ctr", line_spc_pct=115000, end_size_pt=15.0, end_color=t["muted"]),
                    ]
                    shapes.append(textbox(ids.next_id(), f"StatTxt{si + 1}", sx, ly, sw, sh, ps, anchor="ctr", pad_l_pt=10, pad_r_pt=10))
                ly += sh + 340000
            if left_bullets:
                self._render_bullet_rows(shapes, ids, MARGIN_L, ly, CONTENT_W, max(700000, BODY_BOTTOM - ly), left_bullets, font_size=18.0, space_after_pt=16, anchor="ctr")
            return

        split = float(slide.get("split") or 0.43)
        split = max(0.30, min(0.60, split))
        col_gap = 360000
        left_w = int(round((CONTENT_W - col_gap) * split))
        right_x = MARGIN_L + left_w + col_gap
        right_w = CONTENT_W - left_w - col_gap

        ly = BODY_Y
        if left_title:
            lp = para_xml(
                [run_xml(left_title, fs, fs, 19.0, t["primary"], bold=True)],
                line_spc_pct=115000, end_size_pt=19.0, end_color=t["primary"],
            )
            shapes.append(textbox(ids.next_id(), "LeftHeading", MARGIN_L, ly, left_w, 420000, [lp], anchor="t"))
            ly += 520000

        if stats:
            sgap = 180000
            sc = min(len(stats), 2)
            sw = (left_w - sgap * (sc - 1)) // sc
            sh = 1140000
            for si, st in enumerate(stats[:sc]):
                sx = MARGIN_L + si * (sw + sgap)
                shapes.append(rect_shape(ids.next_id(), f"StatCard{si + 1}", sx, ly, sw, sh, fill_hex=t["card_bg"], line_hex=t["border"], line_pt=0.75))
                shapes.append(rect_shape(ids.next_id(), f"StatBar{si + 1}", sx, ly, sw, 57150, fill_hex=t["primary"]))
                ps = [
                    para_xml([run_xml(str(st.get("value") or ""), fs, fs, 28.0, t["primary"], bold=True)], align="ctr", line_spc_pct=110000, space_after_pt=4, end_size_pt=28.0, end_color=t["primary"]),
                    para_xml([run_xml(str(st.get("label") or ""), fs, fs, 14.5, t["muted"])], align="ctr", line_spc_pct=115000, end_size_pt=14.5, end_color=t["muted"]),
                ]
                shapes.append(textbox(ids.next_id(), f"StatTxt{si + 1}", sx, ly, sw, sh, ps, anchor="ctr", pad_l_pt=10, pad_r_pt=10))
            ly += sh + 300000

        if left_bullets:
            rem_h = max(700000, BODY_BOTTOM - ly)
            self._render_bullet_rows(shapes, ids, MARGIN_L, ly, left_w, rem_h, left_bullets, font_size=16.5, space_after_pt=15, anchor="ctr" if not stats else "t")

        caption = str(slide.get("caption") or "")
        cap_h = 380000 if caption else 0
        box_h = BODY_H - cap_h - (80000 if caption else 0)

        caption_y = BODY_Y + box_h + 80000
        if image_spec is not None:
            image_path_str, image_fit, image_alt = image_spec
            zip_name, iw, ih = self._register_image(image_path_str)
            pad = 114300  # 9 pt crisp margin inside aligned white container frame
            shapes.append(
                rect_shape(
                    ids.next_id(), "ImgFrame",
                    right_x, BODY_Y, right_w, box_h,
                    fill_hex=t["white"], line_hex=t["border"], line_pt=0.75,
                )
            )
            inner_x, inner_y = right_x + pad, BODY_Y + pad
            inner_w, inner_h = right_w - 2 * pad, box_h - 2 * pad
            if image_fit == "cover":
                ix, iy, fw, fh = inner_x, inner_y, inner_w, inner_h
                src_rect = cover_crop_rect(inner_w, inner_h, iw, ih)
            else:
                ix, iy, fw, fh = fit_aspect_box(inner_x, inner_y, inner_w, inner_h, iw, ih)
                src_rect = None
            rel_id = f"rId{len(slide_img_rels) + 3}"
            slide_img_rels.append((rel_id, f"../media/{zip_name}"))
            descr = image_alt or caption or Path(image_path_str).name
            shapes.append(
                pic_shape(
                    ids.next_id(), f"Figure_{zip_name}", rel_id, ix, iy, fw, fh,
                    descr=descr, src_rect=src_rect,
                )
            )
            caption_y = BODY_Y + box_h + 90000
        elif isinstance(diagram, dict):
            self._render_diagram(shapes, ids, right_x, BODY_Y, right_w, box_h, diagram)
        elif isinstance(callout, dict):
            self._render_callout(shapes, ids, right_x, BODY_Y, right_w, box_h, callout)

        if caption:
            cp = para_xml(
                [run_xml(caption, fs, fs, 14.0, t["muted"])],
                align="ctr", line_spc_pct=112000,
                end_size_pt=14.0, end_color=t["muted"],
            )
            shapes.append(textbox(ids.next_id(), "FigureCaption", right_x, caption_y, right_w, cap_h, [cp], anchor="t"))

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
        """Render a clean editable vector block-flow diagram sized to its nodes."""
        t = self.theme
        fs = t["font_sans"]
        d_title = str(diagram.get("title") or "")
        nodes = diagram.get("nodes") or []
        direction = str(diagram.get("direction") or "vertical")
        n = len(nodes)
        title_h = 460000 if d_title else 0
        pad_x = 260000
        pad_y = 200000

        if n > 0 and direction != "horizontal":
            arrow_gap = 220000
            nh = min(920000, max(680000, (h - 2 * pad_y - title_h - arrow_gap * (n - 1)) // n))
            total_nh = nh * n + arrow_gap * (n - 1)
            panel_h = min(h, 2 * pad_y + title_h + total_nh + 120000)
            panel_y = y
        elif n > 0:
            nh = min(h - 2 * pad_y - title_h, 1900000)
            panel_h = min(h, 2 * pad_y + title_h + nh + 260000)
            panel_y = y
        else:
            nh = 0
            panel_h = h
            panel_y = y

        shapes.append(rect_shape(ids.next_id(), "DiagramBg", x, panel_y, w, panel_h, fill_hex=t["card_bg"], line_hex=t["border"], line_pt=0.75))
        inner_y = panel_y + pad_y
        inner_h = panel_h - 2 * pad_y
        if d_title:
            tp = para_xml(
                [run_xml(d_title, fs, fs, 17.5, t["primary"], bold=True)],
                align="ctr", line_spc_pct=110000,
                end_size_pt=17.5, end_color=t["primary"],
            )
            shapes.append(textbox(ids.next_id(), "DiagramTitle", x, inner_y, w, 390000, [tp], anchor="ctr", pad_l_pt=14, pad_r_pt=14))
            inner_y += title_h
            inner_h -= title_h

        if n == 0:
            return

        if direction == "horizontal":
            arrow_gap = 280000
            nw = (w - 2 * pad_x - arrow_gap * (n - 1)) // n
            ny = inner_y + (inner_h - nh) // 2
            for i, node in enumerate(nodes):
                nx = x + pad_x + i * (nw + arrow_gap)
                is_hi = bool(node.get("highlight"))
                fill = t["primary"] if is_hi else t["white"]
                t_col = t["white"] if is_hi else t["ink"]
                s_col = t["primary_soft"] if is_hi else t["muted"]
                ps = [
                    para_xml([run_xml(str(node.get("title") or ""), fs, fs, 16.5, t_col, bold=True)], align="ctr", line_spc_pct=115000, space_after_pt=6, end_size_pt=16.5, end_color=t_col)
                ]
                if node.get("sub"):
                    ps.append(para_xml([run_xml(str(node["sub"]), fs, fs, 14.0, s_col)], align="ctr", line_spc_pct=120000, end_size_pt=14.0, end_color=s_col))
                shapes.append(rect_shape(ids.next_id(), f"DiagNode{i + 1}", nx, ny, nw, nh, fill_hex=fill, line_hex=t["primary"], line_pt=1.25, prst="roundRect", adj_val=10000, paragraphs=ps, anchor="ctr", pad_l_pt=10, pad_r_pt=10))
                if i < n - 1:
                    ax = nx + nw + 35000
                    ay = ny + nh // 2 - 105000
                    shapes.append(rect_shape(ids.next_id(), f"DiagArrow{i + 1}", ax, ay, arrow_gap - 70000, 210000, fill_hex=t["accent"], prst="rightArrow"))
        else:
            arrow_gap = 220000
            total_nh = nh * n + arrow_gap * (n - 1)
            start_y = inner_y + (inner_h - total_nh) // 2
            nw = w - 2 * pad_x
            for i, node in enumerate(nodes):
                ny = start_y + i * (nh + arrow_gap)
                is_hi = bool(node.get("highlight"))
                fill = t["primary"] if is_hi else t["white"]
                t_col = t["white"] if is_hi else t["ink"]
                s_col = t["primary_soft"] if is_hi else t["muted"]
                ps = [
                    para_xml([run_xml(str(node.get("title") or ""), fs, fs, 16.5, t_col, bold=True)], align="ctr", line_spc_pct=112000, space_after_pt=3, end_size_pt=16.5, end_color=t_col)
                ]
                if node.get("sub"):
                    ps.append(para_xml([run_xml(str(node["sub"]), fs, fs, 14.0, s_col)], align="ctr", line_spc_pct=115000, end_size_pt=14.0, end_color=s_col))
                shapes.append(rect_shape(ids.next_id(), f"DiagNode{i + 1}", x + pad_x, ny, nw, nh, fill_hex=fill, line_hex=t["primary"], line_pt=1.25, prst="roundRect", adj_val=12000, paragraphs=ps, anchor="ctr", pad_l_pt=14, pad_r_pt=14))
                if i < n - 1:
                    shapes.append(rect_shape(ids.next_id(), f"DiagArrow{i + 1}", x + w // 2 - 115000, ny + nh + 25000, 230000, arrow_gap - 50000, fill_hex=t["accent"], prst="downArrow"))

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
        c_title = str(callout.get("title") or "")
        items = callout.get("items") or []
        inner_w = max(1000000, w - 440000 - int(round(24 * EMU_PER_PT)))

        row_heights: list[int] = []
        for it in items:
            lead, body = parse_item(it)
            rh_pt = 16.0
            if lead:
                rh_pt += estimate_wrapped_lines(lead, inner_w, 15.5) * 15.5 * 1.18 + 3.0
            if body:
                rh_pt += estimate_wrapped_lines(body, inner_w, 14.5) * 14.5 * 1.24
            row_heights.append(max(580000, int(round(rh_pt * EMU_PER_PT))))

        title_block = 480000 if c_title else 0
        row_gap = 100000
        natural_rows_h = sum(row_heights) + row_gap * max(0, len(row_heights) - 1)
        panel_h = min(h, max(min(h, 2200000), 220000 + title_block + natural_rows_h + 220000))
        panel_y = y

        shapes.append(rect_shape(ids.next_id(), "CalloutBg", x, panel_y, w, panel_h, fill_hex=t["card_bg"], line_hex=t["border"], line_pt=0.75))
        shapes.append(rect_shape(ids.next_id(), "CalloutBar", x, panel_y, w, 63500, fill_hex=t["primary"]))

        cy = panel_y + 180000
        if c_title:
            tp = para_xml(
                [run_xml(c_title, fs, fs, 18.0, t["primary"], bold=True)],
                line_spc_pct=115000, end_size_pt=18.0, end_color=t["primary"],
            )
            shapes.append(textbox(ids.next_id(), "CalloutTitle", x + 220000, cy, w - 440000, 390000, [tp], anchor="ctr"))
            cy += 470000

        if items:
            rem_h = panel_y + panel_h - 180000 - cy
            scale = min(1.0, max(0.75, rem_h / max(1, natural_rows_h)))
            scaled_rh = [int(round(rv * scale)) for rv in row_heights]
            extra = max(0, rem_h - sum(scaled_rh) - row_gap * max(0, len(items) - 1))
            per_row_bonus = min(160000, extra // max(1, len(items)))
            scaled_rh = [rv + per_row_bonus for rv in scaled_rh]
            total_used = sum(scaled_rh) + row_gap * max(0, len(items) - 1)
            ry = cy + max(0, (rem_h - total_used) // 2)

            for i, it in enumerate(items):
                rh = scaled_rh[i]
                lead, body = parse_item(it)
                is_err = "ORA-" in lead or "ORA-" in body
                if is_err:
                    # Borderless soft warning tint + left accent bar (avoids nested box-in-box clutter)
                    shapes.append(rect_shape(ids.next_id(), f"CalloutRow{i + 1}", x + 220000, ry, w - 440000, rh, fill_hex=t["warn_bg"]))
                    shapes.append(rect_shape(ids.next_id(), f"CalloutErrBar{i + 1}", x + 220000, ry, 57150, rh, fill_hex=t["warn_border"]))
                elif i < len(items) - 1:
                    # Subtle horizontal hairline between plain rows instead of 4-sided nested boxes
                    shapes.append(rect_shape(ids.next_id(), f"CalloutDiv{i + 1}", x + 220000, ry + rh + row_gap // 2, w - 440000, 9525, fill_hex=t["border"]))
                ps = []
                if lead:
                    lc = t["warn_border"] if is_err else t["ink"]
                    ps.append(para_xml([run_xml(lead, fs, fs, 15.5, lc, bold=True)], line_spc_pct=115000, space_after_pt=3, end_size_pt=15.5, end_color=lc))
                if body:
                    ps.append(para_xml([run_xml(body, fs, fs, 14.5, t["body"])], line_spc_pct=122000, end_size_pt=14.5, end_color=t["body"]))
                pad_lr = 14 if is_err else 4
                shapes.append(textbox(ids.next_id(), f"CalloutRowTxt{i + 1}", x + 220000, ry, w - 440000, rh, ps, anchor="ctr", pad_l_pt=pad_lr, pad_r_pt=pad_lr, pad_t_pt=4, pad_b_pt=4))
                ry += rh + row_gap

    # ---- Layout 4: Full-Canvas Native Editable Table ----
    def _build_table(self, shapes: list[str], ids: ShapeIdGen, slide: dict[str, Any]) -> None:
        t = self.theme
        fs = t["font_sans"]
        lead = str(slide.get("lead") or "")
        caption = str(slide.get("caption") or "")

        cur_y = BODY_Y
        avail_h = BODY_H
        if lead:
            lp = para_xml(
                [run_xml(lead, fs, fs, 17.0, t["body"])],
                line_spc_pct=122000, end_size_pt=17.0, end_color=t["body"],
            )
            shapes.append(textbox(ids.next_id(), "TableLead", MARGIN_L, cur_y, CONTENT_W, 470000, [lp], anchor="t"))
            cur_y += 560000
            avail_h -= 560000

        cap_h = 380000 if caption else 0
        if caption:
            avail_h -= cap_h + 120000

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
        col_widths[-1] += CONTENT_W - sum(col_widths)

        header_h = 620000
        data_h = min(740000, (avail_h - header_h) // max(1, len(rows)))
        row_heights = [header_h] + [data_h] * len(rows)
        tbl_h = sum(row_heights)
        tbl_y = cur_y + max(0, (avail_h - tbl_h) // 3)

        col_aligns = slide.get("align")
        if not isinstance(col_aligns, list):
            col_aligns = None

        fsize = 14.5 if len(rows) <= 6 else 14.0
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
                header_size_pt=16.0,
                col_aligns=col_aligns,
            )
        )

        if caption:
            cp = para_xml(
                [run_xml(caption, fs, fs, 14.0, t["muted"])],
                align="l", line_spc_pct=115000,
                end_size_pt=14.0, end_color=t["muted"],
            )
            shapes.append(textbox(ids.next_id(), "TableCaption", MARGIN_L, tbl_y + tbl_h + 140000, CONTENT_W, cap_h, [cp], anchor="t"))

    # ---- Layout 5: Full-Height Monospace SQL / PL-SQL Code Panel ----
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

        code_lines = split_lines(slide.get("code"))
        filename = str(slide.get("filename") or "oracle_object.sql")
        highlights = slide.get("highlights") or slide.get("bullets") or []

        if highlights:
            code_w = int(round(CONTENT_W * 0.61))
            gap = 320000
            hi_x = MARGIN_L + code_w + gap
            hi_w = CONTENT_W - code_w - gap
        else:
            code_w = CONTENT_W
            hi_x = hi_w = 0

        bar_h = 460000
        shapes.append(rect_shape(ids.next_id(), "CodeHeader", MARGIN_L, BODY_Y, code_w, bar_h, fill_hex=t["primary_dark"]))
        shapes.append(rect_shape(ids.next_id(), "CodePanel", MARGIN_L, BODY_Y + bar_h, code_w, BODY_H - bar_h, fill_hex=t["code_bg"]))

        fp = para_xml(
            [run_xml(f"SQL  ·  {filename}", fm, fs, 14.0, t["white"], bold=True, lang="en-US")],
            line_spc_pct=100000, end_size_pt=14.0, end_color=t["white"],
        )
        shapes.append(textbox(ids.next_id(), "CodeFilename", MARGIN_L + 180000, BODY_Y, code_w - 360000, bar_h, [fp], anchor="ctr"))

        n_lines = max(1, len(code_lines))
        max_len = max((len(line) for line in code_lines), default=0)
        panel_h = BODY_H - bar_h
        panel_h_pt = panel_h / EMU_PER_PT - 24.0
        # Account for LibreOffice/PowerPoint monospace line metrics (~1.38x nominal height with 118% spacing)
        fit_pt = panel_h_pt / (n_lines * 1.42)
        if max_len > 62:
            len_pt = 11.0
        elif max_len > 54:
            len_pt = 12.0
        elif max_len > 46:
            len_pt = 13.0
        else:
            len_pt = 14.5
        code_pt = round(max(11.0, min(14.5, fit_pt, len_pt)), 1)

        code_paras = [
            para_xml(self._highlight_sql_line(line, code_pt), line_spc_pct=118000, end_size_pt=code_pt, end_color=t["code_fg"])
            for line in code_lines
        ]
        shapes.append(
            textbox(
                ids.next_id(), "CodeBody",
                MARGIN_L, BODY_Y + bar_h, code_w, panel_h,
                code_paras, anchor="ctr", pad_l_pt=16, pad_r_pt=14, pad_t_pt=8, pad_b_pt=8,
            )
        )

        if highlights:
            htitle = str(slide.get("highlights_title") or "关键设计")
            tp = para_xml(
                [run_xml(htitle, fs, fs, 19.0, t["primary"], bold=True)],
                line_spc_pct=115000, end_size_pt=19.0, end_color=t["primary"],
            )
            shapes.append(textbox(ids.next_id(), "HiHeading", hi_x, BODY_Y, hi_w, bar_h, [tp], anchor="ctr"))
            hy = BODY_Y + bar_h
            hgap = 200000
            n_hi = len(highlights)
            card_h = (BODY_BOTTOM - hy - hgap * (n_hi - 1)) // max(1, n_hi)
            for i, it in enumerate(highlights):
                cy = hy + i * (card_h + hgap)
                lead, body = parse_item(it)
                shapes.append(rect_shape(ids.next_id(), f"HiCard{i + 1}", hi_x, cy, hi_w, card_h, fill_hex=t["card_bg"], line_hex=t["border"], line_pt=0.75))
                shapes.append(rect_shape(ids.next_id(), f"HiBar{i + 1}", hi_x, cy, 57150, card_h, fill_hex=t["accent"] if i % 2 == 1 else t["primary"]))
                ps = []
                if lead:
                    ps.append(para_xml([run_xml(lead, fs, fs, 17.0, t["ink"], bold=True)], line_spc_pct=115000, space_after_pt=6, end_size_pt=17.0, end_color=t["ink"]))
                if body:
                    ps.append(para_xml([run_xml(body, fs, fs, 15.0, t["body"])], line_spc_pct=128000, end_size_pt=15.0, end_color=t["body"]))
                shapes.append(textbox(ids.next_id(), f"HiTxt{i + 1}", hi_x, cy, hi_w, card_h, ps, anchor="ctr", pad_l_pt=16, pad_r_pt=14, pad_t_pt=8, pad_b_pt=8))

    # ---- Layout 6: Foreground Summary (Achievements/Debugging + Limitations & Improvements) ----
    # Note: Q&A prep belongs exclusively in speaker notes (backend), NEVER on foreground slides.
    def _build_summary(self, shapes: list[str], ids: ShapeIdGen, slide: dict[str, Any]) -> None:
        t = self.theme
        fs = t["font_sans"]

        gap = 320000
        left_w = (CONTENT_W - gap) // 2
        right_x = MARGIN_L + left_w + gap
        right_w = CONTENT_W - left_w - gap

        achievements = slide.get("achievements") or []
        limitations = slide.get("limitations") or []

        def _summary_card_natural_h(title: str, items: list[Any], cw: int) -> int:
            inner_w = max(1200000, cw - int(round(44 * EMU_PER_PT)))
            h_pt = 48.0 + 38.0  # padding + balanced breathing room
            h_pt += estimate_wrapped_lines(title, inner_w, 20.5) * 20.5 * 1.2 + 18.0
            for idx, it in enumerate(items):
                lead, body = parse_item(it)
                line_txt = "▪  " + (f"{lead}：" if lead else "") + body
                h_pt += estimate_wrapped_lines(line_txt, inner_w, 16.5) * 16.5 * 1.36
                if idx < len(items) - 1:
                    h_pt += 16.0
            return int(round(h_pt * EMU_PER_PT))

        ach_title = str(slide.get("achievements_title") or "调试复盘与核心成果")
        lim_title = str(slide.get("limitations_title") or "已知局限与后续改进")
        natural_h = max(
            _summary_card_natural_h(ach_title, achievements, left_w),
            _summary_card_natural_h(lim_title, limitations, right_w),
        )
        card_h = max(2500000, min(BODY_H, natural_h))
        card_y = BODY_Y + max(0, int((BODY_H - card_h) * 0.36))

        def full_card(name: str, cx: int, cy: int, cw: int, ch: int, title: str, items: list[Any], accent_hex: str) -> None:
            shapes.append(rect_shape(ids.next_id(), name, cx, cy, cw, ch, fill_hex=t["card_bg"], line_hex=t["border"], line_pt=0.75))
            shapes.append(rect_shape(ids.next_id(), name + "Bar", cx, cy, cw, 63500, fill_hex=accent_hex))
            ps = [
                para_xml(
                    [run_xml(title, fs, fs, 20.5, accent_hex, bold=True)],
                    line_spc_pct=118000, space_after_pt=18,
                    end_size_pt=20.5, end_color=accent_hex,
                )
            ]
            for idx, it in enumerate(items):
                lead, body = parse_item(it)
                runs = [run_xml("▪  ", fs, fs, 16.0, accent_hex, bold=True)]
                if lead:
                    runs.append(run_xml(lead + "：", fs, fs, 16.5, t["ink"], bold=True))
                runs.append(run_xml(body, fs, fs, 16.5, t["body"]))
                ps.append(
                    para_xml(
                        runs, line_spc_pct=134000,
                        space_after_pt=16 if idx < len(items) - 1 else 0,
                        end_size_pt=16.5, end_color=t["body"],
                    )
                )
            shapes.append(
                textbox(
                    ids.next_id(), name + "Txt", cx, cy, cw, ch, ps,
                    anchor="ctr", pad_l_pt=22, pad_r_pt=22, pad_t_pt=16, pad_b_pt=16,
                )
            )

        full_card(
            "AchCard", MARGIN_L, card_y, left_w, card_h,
            ach_title, achievements, t["primary"],
        )
        full_card(
            "LimCard", right_x, card_y, right_w, card_h,
            lim_title, limitations, t["accent"],
        )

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
            '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/metadata/core-properties" Target="docProps/core.xml"/>'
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
            '<a:defPPr><a:defRPr lang="zh-CN"/></a:defPPr>'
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
        creator = "" if self.submission_mode == "anonymous" else self.author
        return (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties" '
            'xmlns:dc="http://purl.org/dc/elements/1.1/" '
            'xmlns:dcterms="http://purl.org/dc/terms/" '
            'xmlns:dcmitype="http://purl.org/dc/dcmitype/" '
            'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">'
            f"<dc:title>{xesc(self.deck_title)}</dc:title>"
            f"<dc:creator>{xesc(creator)}</dc:creator>"
            f'<dcterms:created xsi:type="dcterms:W3CDTF">{now}</dcterms:created>'
            f'<dcterms:modified xsi:type="dcterms:W3CDTF">{now}</dcterms:modified>'
            "</cp:coreProperties>"
        )

    def _app_props_xml(self, n_slides: int, n_notes: int) -> str:
        return (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Properties xmlns="http://schemas.openxmlformats.org/officeDocument/2006/extended-properties" '
            'xmlns:vt="http://schemas.openxmlformats.org/officeDocument/2006/docPropsVTypes">'
            "<Application>Presentation</Application>"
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
            elif layout == "closing":
                self._build_closing(shapes, ids, slide)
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
                        "Supported: cover, bullets, two_col, table, code, summary, closing."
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


def _candidate_pptx_path(out_path: Path) -> Path:
    return (
        out_path.parent
        / f".{out_path.name}.candidate.{os.getpid()}.{uuid.uuid4().hex[:8]}.pptx"
    )


def build_pptx(
    spec: dict[str, Any] | str | Path,
    out_path: str | Path,
    *,
    spec_dir: Path | None = None,
    spec_path: Path | None = None,
    workspace: Path | None = None,
    submission_mode: str | None = None,
    anonymous: bool = False,
) -> dict[str, Any]:
    """Build an editable .pptx deck atomically via a same-directory candidate file."""
    if isinstance(spec, (str, Path)):
        sp = Path(spec).expanduser().resolve()
        loaded_spec = json.loads(sp.read_text(encoding="utf-8"))
        resolved_spec_path = Path(spec_path).expanduser().resolve() if spec_path is not None else sp
        resolved_spec_dir = Path(spec_dir).expanduser().resolve() if spec_dir is not None else sp.parent
    else:
        loaded_spec = spec
        resolved_spec_dir = (
            Path(spec_dir).expanduser().resolve()
            if spec_dir is not None
            else (Path(spec_path).expanduser().resolve().parent if spec_path is not None else Path.cwd())
        )
        resolved_spec_path = (
            Path(spec_path).expanduser().resolve()
            if spec_path is not None
            else (resolved_spec_dir / "deck.json")
        )
    resolved_ws = Path(workspace).expanduser().resolve() if workspace is not None else None
    target = Path(out_path)
    builder = DeckBuilder(
        loaded_spec,
        spec_dir=resolved_spec_dir,
        workspace=resolved_ws,
        spec_path=resolved_spec_path,
        submission_mode=submission_mode,
        anonymous=anonymous,
    )
    target.parent.mkdir(parents=True, exist_ok=True)
    candidate_path = _candidate_pptx_path(target)
    try:
        summary = builder.build(candidate_path)
        os.replace(candidate_path, target)
        summary["output"] = str(target)
        summary["published"] = True
        return summary
    finally:
        if candidate_path.exists():
            try:
                candidate_path.unlink()
            except OSError:
                pass


def run_quality_audit(
    pptx_path: Path,
    expected_minutes: float,
    *,
    profile: str = "draft",
    anonymous: bool = False,
    submission_mode: str | None = None,
    submission_info: dict[str, Any] | None = None,
) -> dict[str, Any]:
    script_dir = Path(__file__).resolve().parent
    if str(script_dir) not in sys.path:
        sys.path.insert(0, str(script_dir))
    import audit_pptx_quality  # type: ignore

    return audit_pptx_quality.audit_pptx(
        pptx_path,
        expected_minutes=expected_minutes,
        profile=profile,
        anonymous=anonymous,
        submission_mode=submission_mode,
        submission_info=submission_info,
    )


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Build an editable 16:9 .pptx deck from JSON using pure Python 3 stdlib."
    )
    parser.add_argument("--spec", type=Path, required=True, help="Path to deck JSON specification.")
    parser.add_argument("--out", type=Path, required=True, help="Output .pptx file path.")
    parser.add_argument(
        "--workspace",
        type=Path,
        default=None,
        help="Optional workspace root for resolving relative image paths without falling back to CWD.",
    )
    parser.add_argument(
        "--submission-mode",
        choices=["sample", "identified", "anonymous"],
        default=None,
        help="Submission identity mode passed to builder metadata and built-in audit.",
    )
    parser.add_argument(
        "--anonymous",
        action="store_true",
        help="Build in anonymous mode (omits personal author metadata and passes anonymous mode to audit).",
    )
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
    _scripts_dir = Path(__file__).resolve().parent.parent
    if str(_scripts_dir) not in sys.path:
        sys.path.insert(0, str(_scripts_dir))
    from core.io_utils import ensure_utf8_stdio

    ensure_utf8_stdio()
    args = parse_args()
    if not args.spec.exists():
        print(f"ERROR: spec file not found: {args.spec}", file=sys.stderr)
        return 1

    effective_mode = "anonymous" if args.anonymous else (args.submission_mode or "identified")

    try:
        spec_path = args.spec.expanduser().resolve()
        spec = json.loads(spec_path.read_text(encoding="utf-8"))
        builder = DeckBuilder(
            spec,
            spec_dir=spec_path.parent,
            workspace=args.workspace,
            spec_path=spec_path,
            submission_mode=effective_mode,
            anonymous=args.anonymous,
        )
    except Exception as exc:
        print(f"ERROR: failed to build PPTX: {exc}", file=sys.stderr)
        return 1

    out_path = args.out
    out_path.parent.mkdir(parents=True, exist_ok=True)
    candidate_path = _candidate_pptx_path(out_path)
    audit_result: dict[str, Any] | None = None
    exit_code = 0
    published = False
    try:
        summary = builder.build(candidate_path)
        if not args.no_audit:
            audit_result = run_quality_audit(
                candidate_path,
                expected_minutes=builder.expected_minutes,
                anonymous=(effective_mode == "anonymous"),
                submission_mode=effective_mode,
            )
            summary["audit"] = {
                "finding_counts": audit_result["finding_counts"],
                "findings": audit_result["findings"],
            }
            if audit_result["finding_counts"]["high"] > 0:
                exit_code = 1
        if exit_code == 0:
            os.replace(candidate_path, out_path)
            published = True
        summary["output"] = str(out_path)
        summary["published"] = published
    except Exception as exc:
        print(f"ERROR: failed to build PPTX: {exc}", file=sys.stderr)
        return 1
    finally:
        if candidate_path.exists():
            try:
                candidate_path.unlink()
            except OSError:
                pass

    if args.json:
        print(json.dumps(summary, indent=2, ensure_ascii=False))
    else:
        status_label = "Built" if published else "Aborted (existing output preserved)"
        print(
            f"{status_label}: {summary['output']} | "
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
