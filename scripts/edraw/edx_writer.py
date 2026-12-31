"""Native EdrawMax 7.0 (.edx) XML serializer.

Grounded strictly in EdrawMax 7.0.0.0 (Document Version="6.6") extracted from
the official course package:
- Units: 4 Edraw internal units = 1 mm (A4 landscape = 1188 x 840 = 297 x 210 mm).
- Text: Windows RichEdit RTF 1.x inside <Text Rtf="..."/> with CP936 (GBK)
  hex escapes for CJK characters and SimSun (宋体, fcharset134) + Arial (fcharset0).
- Gluing: <Connect FromShape="..." FromPart="9|12" ToShape="..." ToPart="100+cp"/>
  paired with Parent.LOCALX/Y(ShapeN.WORLDX/Y(...)) formulas on <ConPoints>.
- Line styles: LinePattern 1 = solid, 2 = dashed, 9 = fine dash.
- Arrowheads: EndArrowID 0 = none, 4 = standard filled triangle arrow.
"""

from __future__ import annotations

import math
import re
from pathlib import Path
from xml.sax.saxutils import escape as xml_escape

from model import CPoint, DiagramPage, EdgeConnector, NodeShape, estimate_edge_label_width, estimate_text_width

# Minimal valid 1x1 white GIF (base64) for <Preview> thumbnail slot
_MINIMAL_PREVIEW_GIF_B64 = "R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7"


def _fmt(val: float) -> str:
    if abs(val) < 1e-6:
        return "0"
    s = f"{val:.4f}".rstrip("0").rstrip(".")
    return "0" if s == "-0" else s


def _hex_to_argb(color: str) -> str:
    c = color.strip().lstrip("#").upper()
    if len(c) == 6:
        return f"#FF{c}"
    if len(c) == 8:
        return f"#{c}"
    return "#FF000000"


def _hex_to_rgb(color: str) -> tuple[int, int, int]:
    c = color.strip().lstrip("#")
    if len(c) == 8:
        c = c[2:]
    if len(c) != 6:
        return (0, 0, 0)
    return (int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16))


def _encode_rtf_text(text: str) -> str:
    """Encode Unicode text for Windows RichEdit CP936 (GBK + Unicode fallback)."""
    parts: list[str] = []
    lines = text.split("\n")
    for idx, line in enumerate(lines):
        if idx > 0:
            parts.append(r"\par ")
        for ch in line:
            o = ord(ch)
            if ch in ("\\", "{", "}"):
                parts.append("\\" + ch)
            elif 0x20 <= o < 0x7F:
                parts.append(ch)
            else:
                try:
                    gbk = ch.encode("gbk")
                    parts.append("".join(f"\\'{b:02x}" for b in gbk))
                except UnicodeEncodeError:
                    # Signed 16-bit RTF \uN? fallback
                    uval = o if o < 32768 else o - 65536
                    parts.append(f"\\u{uval}?")
    return "".join(parts)


_RICH_TAG_RE = re.compile(r"(<u>.*?</u>|<b>.*?</b>)", re.S)


def _encode_rtf_rich_text(text: str, fs_half: int) -> str:
    """Encode inline <b>...</b> and <u>...</u> runs as native Windows RichEdit RTF."""
    out_lines: list[str] = []
    for line in text.split("\n"):
        segs: list[str] = []
        for tok in _RICH_TAG_RE.split(line):
            if not tok:
                continue
            if tok.startswith("<u>") and tok.endswith("</u>"):
                inner = _encode_rtf_text(tok[3:-4])
                segs.append(rf"\ul\f1\fs{fs_half} {inner}\ulnone")
            elif tok.startswith("<b>") and tok.endswith("</b>"):
                inner = _encode_rtf_text(tok[3:-4])
                segs.append(rf"\b\f1\fs{fs_half} {inner}\b0")
            else:
                inner = _encode_rtf_text(tok)
                segs.append(rf"\f1\fs{fs_half} {inner}")
        out_lines.append("".join(segs))
    return r"\par ".join(out_lines)


def _build_rtf(
    text: str,
    *,
    font_pt: float = 11.5,
    bold: bool = False,
    underline: bool = False,
    color: str = "#000000",
    back_color: str | None = None,
    align: str = "Center",
    rich: bool = False,
) -> str:
    """Build Windows RichEdit RTF string matching Edraw 7.0 CN conventions."""
    r, g, b = _hex_to_rgb(color)
    fs_half = max(12, int(round(font_pt * 2)))
    align_cmd = {"Left": r"\ql", "Right": r"\qr", "Center": r"\qc"}.get(align, r"\qc")
    style_prefix = ""
    style_suffix = ""
    if bold:
        style_prefix += r"\b"
        style_suffix = r"\b0" + style_suffix
    if underline:
        style_prefix += r"\ul"
        style_suffix = r"\ulnone" + style_suffix

    body = _encode_rtf_rich_text(text, fs_half) if (rich and text) else (_encode_rtf_text(text) if text else "")
    # Font 0: Arial (Latin), Font 1: 宋体 (GBK \'cb\'ce\'cc\'e5, fcharset134)
    # Using f1 for mixed CJK/ASCII renders both crisply in Chinese Windows RichEdit.
    font_tbl = (
        r"{\fonttbl"
        r"{\f0\fswiss\fprq2\fcharset0 Arial;}"
        r"{\f1\fnil\fcharset134 \'cb\'ce\'cc\'e5;}}"
    )
    if back_color:
        br, bg, bb = _hex_to_rgb(back_color)
        color_tbl = rf"{{\colortbl ;\red{r}\green{g}\blue{b};\red{br}\green{bg}\blue{bb};}}"
        bg_prefix = r"\highlight2\chshdng0\chcbpat2"
        bg_suffix = r"\chcbpat0\highlight0"
    else:
        color_tbl = rf"{{\colortbl ;\red{r}\green{g}\blue{b};}}"
        bg_prefix = ""
        bg_suffix = ""
    if rich and body:
        run = rf"{bg_prefix}{body}{bg_suffix}"
    elif body:
        run = rf"{bg_prefix}{style_prefix}\f1\fs{fs_half} {body}{style_suffix}{bg_suffix}"
    else:
        run = rf"\f1\fs{fs_half}"
    line_sp = r"\sl276\slmult1" if rich else r"\sl240\slmult1"
    return (
        rf"{{\rtf1\ansi\ansicpg936\deff1\deflang1033\deflangfe2052{font_tbl}"
        f"\r\n{color_tbl}\r\n"
        rf"\viewkind4\uc1\pard\li20\ri20{line_sp}{align_cmd}\cf1\lang2052{run}\par"
        "\r\n}"
    )


def _xml_attr(val: str) -> str:
    return (
        xml_escape(val, {'"': "&quot;"})
        .replace("\r", "&#x0D;")
        .replace("\n", "&#x0A;")
    )


def _protection_xml() -> str:
    return (
        "<Protection>"
        "<LockWidth>FALSE</LockWidth><LockHeight>FALSE</LockHeight>"
        "<LockCalcWH>FALSE</LockCalcWH><LockMoveX>FALSE</LockMoveX>"
        "<LockMoveY>FALSE</LockMoveY><LockRotate>FALSE</LockRotate>"
        "<LockBegin>FALSE</LockBegin><LockEnd>FALSE</LockEnd>"
        "<LockDelete>FALSE</LockDelete><LockSelect>FALSE</LockSelect>"
        "<LockGroup>FALSE</LockGroup><LockFormat>FALSE</LockFormat>"
        "<LockCustPro>FALSE</LockCustPro><LockTextEdit>FALSE</LockTextEdit>"
        "<LockVtxEdit>FALSE</LockVtxEdit><LockGrpFormat>FALSE</LockGrpFormat>"
        "<LockFromTheme>FALSE</LockFromTheme>"
        "</Protection>"
    )


def _misc_xml() -> str:
    return (
        "<Misc>"
        "<HideText>FALSE</HideText><HideShape>FALSE</HideShape>"
        "<NoObjHandles>FALSE</NoObjHandles><NoCtrlHandles>FALSE</NoCtrlHandles>"
        "<NoAlignBox>FALSE</NoAlignBox><ObjectType>1</ObjectType>"
        "<FillAlternate>FALSE</FillAlternate><DrawScale>1</DrawScale>"
        "</Misc>"
        "<Events><EventDrop>0</EventDrop><EventDbClick>0</EventDbClick></Events>"
    )


def _shape_format_xml(
    *,
    fill: str | None = "#FFFFFF",
    stroke: str = "#000000",
    stroke_width: float = 1.4,
    line_pattern: int = 1,
    begin_arrow_id: int = 0,
    end_arrow_id: int = 0,
    arrow_size: int = 3,
    rounding: float = 0.0,
) -> str:
    if fill is None:
        fill_xml = '<FillFormat Type="None"/>'
    else:
        fill_xml = f'<FillFormat Type="Solid"><Color Value="{_hex_to_argb(fill)}"/></FillFormat>'
    line_xml = (
        "<LineFormat>"
        f"<LineWeight>{_fmt(stroke_width)}</LineWeight>"
        "<LineCap>0</LineCap>"
        f"<LinePattern>{line_pattern}</LinePattern>"
        f"<Rounding>{_fmt(rounding)}</Rounding>"
        f"<BeginArrowID>{begin_arrow_id}</BeginArrowID>"
        f"<BeginArrowSize>{arrow_size}</BeginArrowSize>"
        f"<EndArrowID>{end_arrow_id}</EndArrowID>"
        f"<EndArrowSize>{arrow_size}</EndArrowSize>"
        f'<LineFill Type="Solid"><Color Value="{_hex_to_argb(stroke)}"/></LineFill>'
        "</LineFormat>"
    )
    return (
        '<ShapeFormat QuickMask="0">'
        f"{fill_xml}{line_xml}"
        '<EffectFormat><Shadow Mode="0"/></EffectFormat>'
        "</ShapeFormat>"
    )


def _text_block_xml(
    text_id: int,
    text: str,
    *,
    width: float,
    height: float,
    gpin_x: float,
    gpin_y: float,
    font_pt: float = 10.5,
    bold: bool = False,
    underline: bool = False,
    color: str = "#000000",
    align_h: str = "Center",
    align_v: str = "Middle",
    angle_formula: str = "",
    angle_val: float = 0.0,
    extend_mode: int = 0,
    back_halo: bool = False,
    w_formula: str = "",
    h_formula: str = "",
    gpin_x_formula: str = "",
    gpin_y_formula: str = "",
    rich: bool = False,
) -> str:
    rtf = _build_rtf(
        text,
        font_pt=font_pt,
        bold=bold,
        underline=underline,
        color=color,
        back_color="#FFFFFF" if back_halo else None,
        align=align_h,
        rich=rich,
    )
    tmask = 32768 if back_halo else 0
    fweight = 700 if bold else 400
    ful = "TRUE" if underline else "FALSE"
    fback = "#FFFFFFFF" if back_halo else "#FFFFFF"
    w_attr = f' F="{_xml_attr(w_formula)}"' if w_formula else ""
    h_attr = f' F="{_xml_attr(h_formula)}"' if h_formula else ""
    gx_attr = f' F="{_xml_attr(gpin_x_formula)}"' if gpin_x_formula else ""
    gy_attr = f' F="{_xml_attr(gpin_y_formula)}"' if gpin_y_formula else ""
    ang_attr = f' F="{_xml_attr(angle_formula)}"' if angle_formula else ""
    name = f"T{text_id}"
    return (
        f'<Text ID="{text_id}" Name="{name}" Rtf="{_xml_attr(rtf)}" ExtendMode="{extend_mode}">'
        "<TextFormat>"
        f"<TextFormatMask>{tmask}</TextFormatMask>"
        "<FontFamily>宋体</FontFamily>"
        f"<FontWeight>{fweight}</FontWeight>"
        f"<FontHeight>{_fmt(font_pt)}</FontHeight>"
        "<FontItalic>FALSE</FontItalic>"
        f"<FontUnderline>{ful}</FontUnderline>"
        "<FontStrikeout>FALSE</FontStrikeout>"
        f"<AlignHorizontal>{align_h}</AlignHorizontal>"
        f"<AlignVertical>{align_v}</AlignVertical>"
        f'<Color Value="{_hex_to_argb(color)}"/>'
        "<FontOffset>0</FontOffset>"
        f"<FontBackColor>{fback}</FontBackColor>"
        "<FontBullet>0</FontBullet>"
        "<LeftOffset>0</LeftOffset>"
        "<StartIndent>20</StartIndent>"
        "<RightIndent>20</RightIndent>"
        "<LineSpace>20</LineSpace>"
        "<SpaceBefore>0</SpaceBefore>"
        "<SpaceAfter>0</SpaceAfter>"
        "</TextFormat>"
        "<Transform>"
        f"<Width{w_attr}>{_fmt(width)}</Width>"
        f"<Height{h_attr}>{_fmt(height)}</Height>"
        f"<Angle{ang_attr}>{_fmt(angle_val)}</Angle>"
        f"<GPinX{gx_attr}>{_fmt(gpin_x)}</GPinX>"
        f"<GPinY{gy_attr}>{_fmt(gpin_y)}</GPinY>"
        f'<LocPinX F="Text.{name}.Width*0.5">{_fmt(width * 0.5)}</LocPinX>'
        f'<LocPinY F="Text.{name}.Height*0.5">{_fmt(height * 0.5)}</LocPinY>'
        "</Transform>"
        "<TxtField/>"
        "</Text>"
    )


def _cpoints_xml(cpoints: list[CPoint]) -> str:
    if not cpoints:
        return ""
    items: list[str] = []
    for cp in cpoints:
        fx = f' F="{_xml_attr(cp.fx)}"' if cp.fx else ""
        fy = f' F="{_xml_attr(cp.fy)}"' if cp.fy else ""
        items.append(
            f'<CPoint Name="Pt{cp.id}" ID="{cp.id}" Type="0">'
            f"<X{fx}>{_fmt(cp.x)}</X>"
            f"<Y{fy}>{_fmt(cp.y)}</Y>"
            "</CPoint>"
        )
    return "<CPoints>" + "".join(items) + "</CPoints>"


def _rect_geometry(
    w: float,
    h: float,
    *,
    inset: float = 0.0,
    no_fill: bool = False,
    no_line: bool = False,
) -> str:
    x0, y0 = inset, inset
    x1, y1 = w - inset, h - inset
    nf = "TRUE" if no_fill else "FALSE"
    nl = "TRUE" if no_line else "FALSE"
    return (
        "<Geometry>"
        f"<NoFill>{nf}</NoFill><NoLine>{nl}</NoLine><Closed>TRUE</Closed>"
        "<NoShow>FALSE</NoShow><NoSnap>TRUE</NoSnap>"
        f'<MoveTo JointType="0"><X>{_fmt(x0)}</X><Y>{_fmt(y0)}</Y></MoveTo>'
        f'<LineTo JointType="0"><X>{_fmt(x1)}</X><Y>{_fmt(y0)}</Y></LineTo>'
        f'<LineTo JointType="0"><X>{_fmt(x1)}</X><Y>{_fmt(y1)}</Y></LineTo>'
        f'<LineTo JointType="0"><X>{_fmt(x0)}</X><Y>{_fmt(y1)}</Y></LineTo>'
        f'<LineTo JointType="0"><X>{_fmt(x0)}</X><Y>{_fmt(y0)}</Y></LineTo>'
        "</Geometry>"
    )


def _rounded_rect_geometry(w: float, h: float, r: float) -> str:
    """Rounded rectangle using cubic Bezier CurveTo matching Edraw Data Flow Model.edt."""
    r = min(r, w * 0.45, h * 0.45)
    k = r * 0.55228475
    return (
        "<Geometry>"
        "<NoFill>FALSE</NoFill><NoLine>FALSE</NoLine><Closed>TRUE</Closed>"
        "<NoShow>FALSE</NoShow><NoSnap>TRUE</NoSnap>"
        f'<MoveTo JointType="0"><X>{_fmt(r)}</X><Y>0</Y></MoveTo>'
        f'<LineTo JointType="0"><X>{_fmt(w - r)}</X><Y>0</Y></LineTo>'
        f'<CurveTo JointType="0"><X>{_fmt(w)}</X><Y>{_fmt(r)}</Y>'
        f"<A>{_fmt(w - r + k)}</A><B>0</B><C>{_fmt(w)}</C><D>{_fmt(r - k)}</D></CurveTo>"
        f'<LineTo JointType="0"><X>{_fmt(w)}</X><Y>{_fmt(h - r)}</Y></LineTo>'
        f'<CurveTo JointType="0"><X>{_fmt(w - r)}</X><Y>{_fmt(h)}</Y>'
        f"<A>{_fmt(w)}</A><B>{_fmt(h - r + k)}</B><C>{_fmt(w - r + k)}</C><D>{_fmt(h)}</D></CurveTo>"
        f'<LineTo JointType="0"><X>{_fmt(r)}</X><Y>{_fmt(h)}</Y></LineTo>'
        f'<CurveTo JointType="0"><X>0</X><Y>{_fmt(h - r)}</Y>'
        f"<A>{_fmt(r - k)}</A><B>{_fmt(h)}</B><C>0</C><D>{_fmt(h - r + k)}</D></CurveTo>"
        f'<LineTo JointType="0"><X>0</X><Y>{_fmt(r)}</Y></LineTo>'
        f'<CurveTo JointType="0"><X>{_fmt(r)}</X><Y>0</Y>'
        f"<A>0</A><B>{_fmt(r - k)}</B><C>{_fmt(r - k)}</C><D>0</D></CurveTo>"
        "</Geometry>"
    )


def _ellipse_geometry(w: float, h: float, *, inset_x: float = 0.0, inset_y: float = 0.0, no_fill: bool = False) -> str:
    """Ellipse geometry matching Chen ERD.edt Attribute shape."""
    nf = "TRUE" if no_fill else "FALSE"
    cx, cy = w * 0.5, h * 0.5
    return (
        "<Geometry>"
        f"<NoFill>{nf}</NoFill><NoLine>FALSE</NoLine><Closed>FALSE</Closed>"
        "<NoShow>FALSE</NoShow><NoSnap>TRUE</NoSnap>"
        f'<MoveTo JointType="0"><X>{_fmt(inset_x)}</X><Y>{_fmt(inset_y)}</Y></MoveTo>'
        f'<Ellipse JointType="0">'
        f"<X>{_fmt(cx)}</X><Y>{_fmt(cy)}</Y>"
        f"<A>{_fmt(inset_x)}</A><B>{_fmt(cy)}</B>"
        f"<C>{_fmt(cx)}</C><D>{_fmt(inset_y)}</D>"
        "</Ellipse>"
        "</Geometry>"
    )


def _diamond_geometry(w: float, h: float, *, inset_x: float = 0.0, inset_y: float = 0.0, no_fill: bool = False) -> str:
    """Diamond geometry matching Chen ERD.edt Relationship shape."""
    nf = "TRUE" if no_fill else "FALSE"
    cx, cy = w * 0.5, h * 0.5
    return (
        "<Geometry>"
        f"<NoFill>{nf}</NoFill><NoLine>FALSE</NoLine><Closed>TRUE</Closed>"
        "<NoShow>FALSE</NoShow><NoSnap>TRUE</NoSnap>"
        f'<MoveTo JointType="0"><X>{_fmt(inset_x)}</X><Y>{_fmt(cy)}</Y></MoveTo>'
        f'<LineTo JointType="0"><X>{_fmt(cx)}</X><Y>{_fmt(inset_y)}</Y></LineTo>'
        f'<LineTo JointType="0"><X>{_fmt(w - inset_x)}</X><Y>{_fmt(cy)}</Y></LineTo>'
        f'<LineTo JointType="0"><X>{_fmt(cx)}</X><Y>{_fmt(h - inset_y)}</Y></LineTo>'
        f'<LineTo JointType="0"><X>{_fmt(inset_x)}</X><Y>{_fmt(cy)}</Y></LineTo>'
        "</Geometry>"
    )


def _wavy_document_geometry(w: float, h: float, *, dx: float = 0.0, dy: float = 0.0) -> str:
    """Wavy-bottom document/form symbol using cubic Bezier CurveTo (Edraw 7.0 compatible)."""
    amp = min(5.5, h * 0.11)
    base_y = h - amp - 1.0
    ctrl = amp / 0.288675
    return (
        "<Geometry>"
        "<NoFill>FALSE</NoFill><NoLine>FALSE</NoLine><Closed>TRUE</Closed>"
        "<NoShow>FALSE</NoShow><NoSnap>TRUE</NoSnap>"
        f'<MoveTo JointType="0"><X>{_fmt(dx)}</X><Y>{_fmt(dy)}</Y></MoveTo>'
        f'<LineTo JointType="0"><X>{_fmt(dx + w)}</X><Y>{_fmt(dy)}</Y></LineTo>'
        f'<LineTo JointType="0"><X>{_fmt(dx + w)}</X><Y>{_fmt(dy + base_y)}</Y></LineTo>'
        f'<CurveTo JointType="0"><X>{_fmt(dx)}</X><Y>{_fmt(dy + base_y)}</Y>'
        f'<A>{_fmt(dx + w * 0.6667)}</A><B>{_fmt(dy + base_y - ctrl)}</B>'
        f'<C>{_fmt(dx + w * 0.3333)}</C><D>{_fmt(dy + base_y + ctrl)}</D></CurveTo>'
        f'<LineTo JointType="0"><X>{_fmt(dx)}</X><Y>{_fmt(dy)}</Y></LineTo>'
        "</Geometry>"
    )


def _chamfer_card_geometry(w: float, h: float) -> str:
    """Top-left chamfered corner card symbol (收集/统计数据卡片)."""
    cut = min(14.0, w * 0.14, h * 0.28)
    return (
        "<Geometry>"
        "<NoFill>FALSE</NoFill><NoLine>FALSE</NoLine><Closed>TRUE</Closed>"
        "<NoShow>FALSE</NoShow><NoSnap>TRUE</NoSnap>"
        f'<MoveTo JointType="0"><X>{_fmt(cut)}</X><Y>0</Y></MoveTo>'
        f'<LineTo JointType="0"><X>{_fmt(w)}</X><Y>0</Y></LineTo>'
        f'<LineTo JointType="0"><X>{_fmt(w)}</X><Y>{_fmt(h)}</Y></LineTo>'
        f'<LineTo JointType="0"><X>0</X><Y>{_fmt(h)}</Y></LineTo>'
        f'<LineTo JointType="0"><X>0</X><Y>{_fmt(cut)}</Y></LineTo>'
        f'<LineTo JointType="0"><X>{_fmt(cut)}</X><Y>0</Y></LineTo>'
        "</Geometry>"
    )


def _serialize_node(node: NodeShape) -> str:
    w, h = node.width, node.height
    name_map = {
        "dfd_external": ("External entity", "外部实体"),
        "dfd_process": ("Process", "处理"),
        "dfd_process_circle": ("Data process", "处理"),
        "dfd_store": ("Data Store", "数据存储"),
        "dfd_boundary": ("System boundary", "系统边界"),
        "er_entity": ("Entity", "实体"),
        "er_relationship": ("Relationship", "联系"),
        "er_attribute": ("Attribute", "属性"),
        "er_attr_box": ("Text Box", "属性说明文本框"),
        "tfd_lane": ("Swimlane", "泳道"),
        "tfd_actor": ("Actor", "业务单位"),
        "tfd_action": ("Action", "操作"),
        "tfd_decision": ("Decision", "判断"),
        "tfd_document": ("Document", "单据"),
        "tfd_ledger": ("Ledger", "台账存档"),
        "tfd_card": ("Card", "统计卡片"),
        "label": ("Title", "标题"),
    }
    name_u, name_cn = name_map.get(node.kind, ("Shape", "形状"))
    shape_type = "Ellipse" if node.kind in ("dfd_process_circle", "er_attribute", "tfd_actor") else "Shape"

    transform = (
        "<Transform>"
        f"<Width>{_fmt(w)}</Width><Height>{_fmt(h)}</Height>"
        "<Angle>0</Angle>"
        f"<GPinX>{_fmt(node.x)}</GPinX><GPinY>{_fmt(node.y)}</GPinY>"
        f'<LocPinX FW="Width*0.5">{_fmt(w * 0.5)}</LocPinX>'
        f'<LocPinY FH="Height*0.5">{_fmt(h * 0.5)}</LocPinY>'
        "<FlipX>FALSE</FlipX><FlipY>FALSE</FlipY>"
        "</Transform>"
    )

    line_pat = 2 if node.dashed else 1
    if node.kind == "er_attribute" and node.dashed:
        line_pat = 9

    fill = None if node.kind in ("dfd_boundary", "label") else node.fill
    stroke = "#FFFFFF" if node.kind == "label" else node.stroke
    stroke_w = 0.0 if node.kind == "label" else node.stroke_width

    sfmt = _shape_format_xml(
        fill=fill,
        stroke=stroke,
        stroke_width=stroke_w,
        line_pattern=line_pat,
    )

    geoms: list[str] = []
    texts: list[str] = []

    if node.kind == "dfd_external":
        geoms.append(_rect_geometry(w, h))
        # Outer top-left symmetric L-corner bracket on square external entity (stays clear of top/left flows)
        gap = 6.0
        leg = min(16.0, min(w, h) * 0.20)
        geoms.append(
            "<Geometry><NoFill>TRUE</NoFill><NoLine>FALSE</NoLine><Closed>FALSE</Closed>"
            "<NoShow>FALSE</NoShow><NoSnap>TRUE</NoSnap>"
            f'<MoveTo JointType="0"><X>{_fmt(-gap)}</X><Y>{_fmt(leg)}</Y></MoveTo>'
            f'<LineTo JointType="0"><X>{_fmt(-gap)}</X><Y>{_fmt(-gap)}</Y></LineTo>'
            f'<LineTo JointType="0"><X>{_fmt(leg)}</X><Y>{_fmt(-gap)}</Y></LineTo>'
            "</Geometry>"
        )
        full_txt = f"{node.code}\n{node.label}" if node.code else node.label
        texts.append(
            _text_block_xml(
                1, full_txt, width=w - 8, height=h - 6, gpin_x=w * 0.5, gpin_y=h * 0.5,
                font_pt=node.font_size, bold=node.bold, color="#000000",
            )
        )
    elif node.kind == "dfd_process":
        # Sharp-cornered rectangle with top ID divider bar (NWAFU official DFD symbol)
        geoms.append(_rect_geometry(w, h))
        if node.code:
            band_h = max(23.0, h * node.header_ratio)
            geoms.append(
                "<Geometry><NoFill>TRUE</NoFill><NoLine>FALSE</NoLine><Closed>FALSE</Closed>"
                "<NoShow>FALSE</NoShow><NoSnap>TRUE</NoSnap>"
                f'<MoveTo JointType="0"><X>0</X><Y>{_fmt(band_h)}</Y></MoveTo>'
                f'<LineTo JointType="0"><X>{_fmt(w)}</X><Y>{_fmt(band_h)}</Y></LineTo>'
                "</Geometry>"
            )
            texts.append(
                _text_block_xml(
                    1, node.code, width=w - 8, height=band_h - 2,
                    gpin_x=w * 0.5, gpin_y=band_h * 0.5,
                    font_pt=max(9.5, node.font_size - 0.5), bold=True, color="#000000",
                )
            )
            texts.append(
                _text_block_xml(
                    2, node.label, width=w - 10, height=h - band_h - 4,
                    gpin_x=w * 0.5, gpin_y=band_h + (h - band_h) * 0.5,
                    font_pt=node.font_size, bold=node.bold, color="#000000",
                )
            )
        else:
            texts.append(
                _text_block_xml(
                    1, node.label, width=w - 10, height=h - 8,
                    gpin_x=w * 0.5, gpin_y=h * 0.5,
                    font_pt=node.font_size, bold=node.bold, color="#000000",
                )
            )
    elif node.kind == "dfd_process_circle":
        geoms.append(_ellipse_geometry(w, h))
        full_txt = f"{node.code}\n{node.label}" if node.code else node.label
        texts.append(
            _text_block_xml(
                1, full_txt, width=w * 0.84, height=h * 0.78,
                gpin_x=w * 0.5, gpin_y=h * 0.5,
                font_pt=node.font_size, bold=node.bold, color="#000000",
            )
        )
    elif node.kind == "dfd_store":
        # Fill background (no border) + optional double-bar accent (||) + open-right U-frame + left ID divider
        geoms.append(_rect_geometry(w, h, no_fill=False, no_line=True))
        dup_bar = 10.0 if node.is_duplicate else 0.0
        geoms.append(
            "<Geometry><NoFill>TRUE</NoFill><NoLine>FALSE</NoLine><Closed>FALSE</Closed>"
            "<NoShow>FALSE</NoShow><NoSnap>TRUE</NoSnap>"
            f'<MoveTo JointType="0"><X>{_fmt(w)}</X><Y>0</Y></MoveTo>'
            '<LineTo JointType="0"><X>0</X><Y>0</Y></LineTo>'
            f'<LineTo JointType="0"><X>0</X><Y>{_fmt(h)}</Y></LineTo>'
            f'<LineTo JointType="0"><X>{_fmt(w)}</X><Y>{_fmt(h)}</Y></LineTo>'
            "</Geometry>"
        )
        if node.is_duplicate:
            geoms.append(
                "<Geometry><NoFill>TRUE</NoFill><NoLine>FALSE</NoLine><Closed>FALSE</Closed>"
                "<NoShow>FALSE</NoShow><NoSnap>TRUE</NoSnap>"
                f'<MoveTo JointType="0"><X>{_fmt(dup_bar)}</X><Y>0</Y></MoveTo>'
                f'<LineTo JointType="0"><X>{_fmt(dup_bar)}</X><Y>{_fmt(h)}</Y></LineTo>'
                "</Geometry>"
            )
        if node.code:
            id_w = max(34.0, min(48.0, (w - dup_bar) * node.header_ratio))
            div_x = dup_bar + id_w
            geoms.append(
                "<Geometry><NoFill>TRUE</NoFill><NoLine>FALSE</NoLine><Closed>FALSE</Closed>"
                "<NoShow>FALSE</NoShow><NoSnap>TRUE</NoSnap>"
                f'<MoveTo JointType="0"><X>{_fmt(div_x)}</X><Y>0</Y></MoveTo>'
                f'<LineTo JointType="0"><X>{_fmt(div_x)}</X><Y>{_fmt(h)}</Y></LineTo>'
                "</Geometry>"
            )
            texts.append(
                _text_block_xml(
                    1, node.code, width=id_w - 4, height=h - 4,
                    gpin_x=dup_bar + id_w * 0.5, gpin_y=h * 0.5,
                    font_pt=max(9.5, node.font_size - 0.5), bold=True, color="#000000",
                )
            )
            texts.append(
                _text_block_xml(
                    2, node.label, width=w - div_x - 8, height=h - 4,
                    gpin_x=div_x + (w - div_x) * 0.5, gpin_y=h * 0.5,
                    font_pt=node.font_size, bold=node.bold, color="#000000",
                )
            )
        else:
            texts.append(
                _text_block_xml(
                    1, node.label, width=w - dup_bar - 10, height=h - 4,
                    gpin_x=dup_bar + (w - dup_bar) * 0.5, gpin_y=h * 0.5,
                    font_pt=node.font_size, bold=node.bold, color="#000000",
                )
            )
    elif node.kind == "dfd_boundary":
        geoms.append(_rect_geometry(w, h, no_fill=True, no_line=False))
        if node.label:
            lbl_w = min(w - 20.0, max(120.0, estimate_text_width(node.label, node.font_size) + 18.0))
            texts.append(
                _text_block_xml(
                    1, node.label, width=lbl_w, height=24.0,
                    gpin_x=lbl_w * 0.5 + 12.0, gpin_y=16.0,
                    font_pt=node.font_size, bold=True, color="#000000",
                    align_h="Left", align_v="Middle", back_halo=True,
                )
            )
    elif node.kind == "er_entity":
        geoms.append(_rect_geometry(w, h))
        if node.double_border:
            geoms.append(_rect_geometry(w, h, inset=4.5, no_fill=True))
        texts.append(
            _text_block_xml(
                1, node.label, width=w - 10, height=h - 8,
                gpin_x=w * 0.5, gpin_y=h * 0.5,
                font_pt=node.font_size, bold=node.bold, color="#000000",
            )
        )
    elif node.kind == "er_relationship":
        geoms.append(_diamond_geometry(w, h))
        if node.double_border:
            geoms.append(_diamond_geometry(w, h, inset_x=7.0, inset_y=4.5, no_fill=True))
        texts.append(
            _text_block_xml(
                1, node.label, width=w * 0.72, height=h * 0.62,
                gpin_x=w * 0.5, gpin_y=h * 0.5,
                font_pt=node.font_size, bold=node.bold, color="#000000",
            )
        )
    elif node.kind == "er_attribute":
        geoms.append(_ellipse_geometry(w, h))
        if node.double_border:
            geoms.append(_ellipse_geometry(w, h, inset_x=4.5, inset_y=3.5, no_fill=True))
        texts.append(
            _text_block_xml(
                1, node.label, width=w * 0.88, height=h * 0.78,
                gpin_x=w * 0.5, gpin_y=h * 0.5,
                font_pt=node.font_size, bold=node.bold, underline=node.underline,
                color="#000000",
            )
        )
    elif node.kind == "tfd_lane":
        geoms.append(_rect_geometry(w, h))
        hw = node.header_width if node.header_width > 0 else min(120.0, w * 0.16)
        geoms.append(
            "<Geometry><NoFill>TRUE</NoFill><NoLine>FALSE</NoLine><Closed>FALSE</Closed>"
            "<NoShow>FALSE</NoShow><NoSnap>TRUE</NoSnap>"
            f'<MoveTo JointType="0"><X>{_fmt(hw)}</X><Y>0</Y></MoveTo>'
            f'<LineTo JointType="0"><X>{_fmt(hw)}</X><Y>{_fmt(h)}</Y></LineTo>'
            "</Geometry>"
        )
        texts.append(
            _text_block_xml(
                1, node.label, width=hw - 10.0, height=h - 10.0,
                gpin_x=hw * 0.5, gpin_y=h * 0.5,
                font_pt=node.font_size, bold=True, color="#000000",
            )
        )
    elif node.kind == "tfd_actor":
        geoms.append(_ellipse_geometry(w, h))
        texts.append(
            _text_block_xml(
                1, node.label, width=w * 0.84, height=h * 0.78,
                gpin_x=w * 0.5, gpin_y=h * 0.5,
                font_pt=node.font_size, bold=node.bold, color="#000000",
            )
        )
    elif node.kind == "tfd_action":
        geoms.append(_rect_geometry(w, h))
        if node.code:
            band_h = max(17.0, min(22.0, h * node.header_ratio))
            geoms.append(
                "<Geometry><NoFill>TRUE</NoFill><NoLine>FALSE</NoLine><Closed>FALSE</Closed>"
                "<NoShow>FALSE</NoShow><NoSnap>TRUE</NoSnap>"
                f'<MoveTo JointType="0"><X>0</X><Y>{_fmt(band_h)}</Y></MoveTo>'
                f'<LineTo JointType="0"><X>{_fmt(w)}</X><Y>{_fmt(band_h)}</Y></LineTo>'
                "</Geometry>"
            )
            texts.append(
                _text_block_xml(
                    1, node.code, width=w - 8, height=band_h - 2,
                    gpin_x=w * 0.5, gpin_y=band_h * 0.5,
                    font_pt=max(8.5, node.font_size - 1.0), bold=True, color="#000000",
                )
            )
            texts.append(
                _text_block_xml(
                    2, node.label, width=w - 10, height=h - band_h - 4,
                    gpin_x=w * 0.5, gpin_y=band_h + (h - band_h) * 0.5,
                    font_pt=node.font_size, bold=node.bold, color="#000000",
                )
            )
        else:
            texts.append(
                _text_block_xml(
                    1, node.label, width=w - 10, height=h - 8,
                    gpin_x=w * 0.5, gpin_y=h * 0.5,
                    font_pt=node.font_size, bold=node.bold, color="#000000",
                )
            )
    elif node.kind == "tfd_decision":
        geoms.append(_diamond_geometry(w, h))
        texts.append(
            _text_block_xml(
                1, node.label, width=w * 0.72, height=h * 0.62,
                gpin_x=w * 0.5, gpin_y=h * 0.5,
                font_pt=node.font_size, bold=node.bold, color="#000000",
            )
        )
    elif node.kind == "tfd_document":
        n_copies = max(1, min(3, node.copies))
        for k in range(n_copies - 1, 0, -1):
            geoms.append(_wavy_document_geometry(w, h, dx=k * 4.5, dy=-k * 4.0))
        geoms.append(_wavy_document_geometry(w, h, dx=0.0, dy=0.0))
        amp = min(5.5, h * 0.11)
        base_y = h - amp - 1.0
        texts.append(
            _text_block_xml(
                1, node.label, width=w - 12, height=base_y - 6,
                gpin_x=w * 0.5, gpin_y=base_y * 0.5,
                font_pt=node.font_size, bold=node.bold, color="#000000",
            )
        )
    elif node.kind == "tfd_ledger":
        geoms.append(_rect_geometry(w, h, no_fill=False, no_line=True))
        geoms.append(
            "<Geometry><NoFill>TRUE</NoFill><NoLine>FALSE</NoLine><Closed>FALSE</Closed>"
            "<NoShow>FALSE</NoShow><NoSnap>TRUE</NoSnap>"
            f'<MoveTo JointType="0"><X>{_fmt(w)}</X><Y>0</Y></MoveTo>'
            '<LineTo JointType="0"><X>0</X><Y>0</Y></LineTo>'
            f'<LineTo JointType="0"><X>0</X><Y>{_fmt(h)}</Y></LineTo>'
            f'<LineTo JointType="0"><X>{_fmt(w)}</X><Y>{_fmt(h)}</Y></LineTo>'
            "</Geometry>"
        )
        if node.code:
            id_w = max(26.0, min(38.0, w * 0.28))
            geoms.append(
                "<Geometry><NoFill>TRUE</NoFill><NoLine>FALSE</NoLine><Closed>FALSE</Closed>"
                "<NoShow>FALSE</NoShow><NoSnap>TRUE</NoSnap>"
                f'<MoveTo JointType="0"><X>{_fmt(id_w)}</X><Y>0</Y></MoveTo>'
                f'<LineTo JointType="0"><X>{_fmt(id_w)}</X><Y>{_fmt(h)}</Y></LineTo>'
                "</Geometry>"
            )
            texts.append(
                _text_block_xml(
                    1, node.code, width=id_w - 4, height=h - 4,
                    gpin_x=id_w * 0.5, gpin_y=h * 0.5,
                    font_pt=max(8.5, node.font_size - 0.5), bold=True, color="#000000",
                )
            )
            texts.append(
                _text_block_xml(
                    2, node.label, width=w - id_w - 8, height=h - 4,
                    gpin_x=id_w + (w - id_w) * 0.5, gpin_y=h * 0.5,
                    font_pt=node.font_size, bold=node.bold, color="#000000",
                )
            )
        else:
            texts.append(
                _text_block_xml(
                    1, node.label, width=w - 12, height=h - 4,
                    gpin_x=w * 0.5, gpin_y=h * 0.5,
                    font_pt=node.font_size, bold=node.bold, color="#000000",
                )
            )
    elif node.kind == "tfd_card":
        geoms.append(_chamfer_card_geometry(w, h))
        cut = min(14.0, w * 0.14, h * 0.28)
        texts.append(
            _text_block_xml(
                1, node.label, width=w - cut * 0.6 - 10, height=h - 8,
                gpin_x=w * 0.5 + cut * 0.15, gpin_y=h * 0.5,
                font_pt=node.font_size, bold=node.bold, color="#000000",
            )
        )
    elif node.kind == "er_attr_box":
        geoms.append(_rect_geometry(w, h))
        texts.append(
            _text_block_xml(
                1, node.label, width=max(40.0, w - 20.0), height=max(20.0, h - 12.0),
                gpin_x=w * 0.5, gpin_y=h * 0.5,
                font_pt=node.font_size, bold=False, color="#000000",
                align_h="Left", align_v="Middle", rich=True,
            )
        )
    elif node.kind == "label":
        geoms.append(_rect_geometry(w, h, no_fill=True, no_line=True))
        texts.append(
            _text_block_xml(
                1, node.label, width=w, height=h,
                gpin_x=w * 0.5, gpin_y=h * 0.5,
                font_pt=node.font_size, bold=node.bold, color="#000000",
            )
        )

    texts_xml = "<Texts>" + "".join(texts) + "</Texts>" if texts else ""
    geoms_xml = "<Geometries>" + "".join(geoms) + "</Geometries>"

    return (
        f'<Shape Type="{shape_type}" Version="5.7" NameU="{name_u}" Name="{name_cn}" ID="{node.edraw_id}">'
        f"{transform}"
        f"{_cpoints_xml(node.cpoints)}"
        f"{_protection_xml()}"
        f"{_misc_xml()}"
        f"{sfmt}"
        f"{texts_xml}"
        f"{geoms_xml}"
        "</Shape>"
    )


def _glue_formula(axis: str, shape_id: int, cp_id: int) -> str:
    s = f"Shape{shape_id}"
    return (
        f"Parent.LOCAL{axis}("
        f"{s}.WORLDX({s}.CPoints.X{cp_id},{s}.CPoints.Y{cp_id}),"
        f"{s}.WORLDY({s}.CPoints.X{cp_id},{s}.CPoints.Y{cp_id}))"
    )


def _serialize_edge(edge: EdgeConnector) -> str:
    bx, by = edge.points[0]
    ex, ey = edge.points[-1]
    dx = ex - bx
    dy = ey - by
    line_pat = 2 if edge.dashed else 1
    end_arrow = 4 if edge.end_arrow else 0
    begin_arrow = 4 if edge.begin_arrow else 0

    con_points = (
        "<ConPoints>"
        f'<BeginX F="{_glue_formula("X", edge.from_shape_id, edge.from_cp_id)}">{_fmt(bx)}</BeginX>'
        f'<BeginY F="{_glue_formula("Y", edge.from_shape_id, edge.from_cp_id)}">{_fmt(by)}</BeginY>'
        f'<EndX F="{_glue_formula("X", edge.to_shape_id, edge.to_cp_id)}">{_fmt(ex)}</EndX>'
        f'<EndY F="{_glue_formula("Y", edge.to_shape_id, edge.to_cp_id)}">{_fmt(ey)}</EndY>'
        "</ConPoints>"
    )

    sfmt = _shape_format_xml(
        fill=None,
        stroke=edge.stroke,
        stroke_width=edge.stroke_width,
        line_pattern=line_pat,
        begin_arrow_id=begin_arrow,
        end_arrow_id=end_arrow,
        arrow_size=3,
        rounding=0.0,
    )

    if edge.style == "straight":
        length = math.hypot(dx, dy)
        angle = math.degrees(math.atan2(dy, dx)) if length > 1e-6 else 0.0
        transform = (
            "<Transform>"
            f'<Width F="HYP(EndX-BeginX,EndY-BeginY)">{_fmt(length)}</Width>'
            "<Height>0</Height>"
            f'<Angle F="FlipX*180+ATAN2(EndY-BeginY,EndX-BeginX)">{_fmt(angle)}</Angle>'
            f'<GPinX F="(BeginX+EndX)*0.5">{_fmt((bx + ex) * 0.5)}</GPinX>'
            f'<GPinY F="(BeginY+EndY)*0.5">{_fmt((by + ey) * 0.5)}</GPinY>'
            f'<LocPinX FW="Width*0.5">{_fmt(length * 0.5)}</LocPinX>'
            '<LocPinY FH="Height*0.5">0</LocPinY>'
            "<FlipX>FALSE</FlipX><FlipY>FALSE</FlipY>"
            "</Transform>"
        )
        geom = (
            "<Geometries><Geometry>"
            "<NoFill>TRUE</NoFill><NoLine>FALSE</NoLine><Closed>FALSE</Closed>"
            "<NoShow>FALSE</NoShow><NoSnap>TRUE</NoSnap>"
            '<MoveTo JointType="0"><X F="0">0</X><Y>0</Y></MoveTo>'
            f'<LineTo JointType="0"><X FW="Width*1">{_fmt(length)}</X><Y>0</Y></LineTo>'
            "</Geometry></Geometries>"
        )
        rad = math.atan2(dy, dx) if length > 1e-6 else 0.0
        cos_a, sin_a = math.cos(rad), math.sin(rad)

        def _world_to_local(pos: tuple[float, float]) -> tuple[float, float]:
            dvx, dvy = pos[0] - bx, pos[1] - by
            return (dvx * cos_a + dvy * sin_a, -dvx * sin_a + dvy * cos_a)

        texts: list[str] = []
        if edge.begin_label:
            if edge.begin_label_pos is not None:
                blx, bly = _world_to_local(edge.begin_label_pos)
            else:
                blx, bly = min(length * 0.30, 30.0), -15.0
            texts.append(
                _text_block_xml(
                    1, edge.begin_label, width=30.0, height=20.0,
                    gpin_x=blx, gpin_y=bly,
                    font_pt=edge.font_size, bold=True, color="#000000",
                    angle_formula="-Angle", angle_val=-angle,
                    extend_mode=2, back_halo=True,
                )
            )
        if edge.label:
            if edge.label_pos is not None:
                lx, ly = _world_to_local(edge.label_pos)
            else:
                lx, ly = length * 0.5, -15.0
            est_w = estimate_edge_label_width(edge.label, edge.font_size, min_width=40.0)
            texts.append(
                _text_block_xml(
                    2, edge.label, width=est_w, height=22.0,
                    gpin_x=lx, gpin_y=ly,
                    font_pt=edge.font_size, color="#000000",
                    angle_formula="-Angle", angle_val=-angle,
                    extend_mode=2, back_halo=True,
                )
            )
        if edge.end_label:
            if edge.end_label_pos is not None:
                elx, ely = _world_to_local(edge.end_label_pos)
            else:
                elx, ely = max(length * 0.70, length - 30.0), -15.0
            texts.append(
                _text_block_xml(
                    3, edge.end_label, width=30.0, height=20.0,
                    gpin_x=elx, gpin_y=ely,
                    font_pt=edge.font_size, bold=True, color="#000000",
                    angle_formula="-Angle", angle_val=-angle,
                    extend_mode=2, back_halo=True,
                )
            )
        texts_xml = "<Texts>" + "".join(texts) + "</Texts>" if texts else ""
        return (
            f'<Shape Type="Line" Version="5.7" NameU="Line connector" Name="连接线" ID="{edge.edraw_id}">'
            f"{con_points}{transform}{_protection_xml()}{_misc_xml()}{sfmt}{texts_xml}{geom}"
            "</Shape>"
        )

    # Orthogonal ConnectLine (exact Edraw 7.0 Dynamic connector structure)
    transform = (
        "<Transform>"
        f'<Width F="EndX-BeginX">{_fmt(dx)}</Width>'
        f'<Height F="EndY-BeginY">{_fmt(dy)}</Height>'
        '<Angle F="GUARD(0)">0</Angle>'
        f'<GPinX F="(BeginX+EndX)*0.5">{_fmt((bx + ex) * 0.5)}</GPinX>'
        f'<GPinY F="(BeginY+EndY)*0.5">{_fmt((by + ey) * 0.5)}</GPinY>'
        f'<LocPinX FW="Width*0.5">{_fmt(dx * 0.5)}</LocPinX>'
        f'<LocPinY FH="Height*0.5">{_fmt(dy * 0.5)}</LocPinY>'
        '<FlipX F="GUARD(FALSE)">FALSE</FlipX>'
        '<FlipY F="GUARD(FALSE)">FALSE</FlipY>'
        "</Transform>"
    )
    segs: list[str] = ['<MoveTo JointType="0"><X>0</X><Y>0</Y></MoveTo>']
    for px, py in edge.points[1:]:
        segs.append(f'<LineTo JointType="0"><X>{_fmt(px - bx)}</X><Y>{_fmt(py - by)}</Y></LineTo>')
    geom = (
        "<Geometries><Geometry>"
        "<NoFill>TRUE</NoFill><NoLine>FALSE</NoLine><Closed>FALSE</Closed>"
        "<NoShow>FALSE</NoShow><NoSnap>TRUE</NoSnap>"
        + "".join(segs)
        + "</Geometry></Geometries>"
    )

    texts = []
    controls_xml = ""
    if edge.label:
        if edge.label_pos is not None:
            lx, ly = edge.label_pos[0] - bx, edge.label_pos[1] - by
        else:
            mid_idx = len(edge.points) // 2
            p0 = edge.points[mid_idx - 1]
            p1 = edge.points[mid_idx]
            lx = (p0[0] + p1[0]) * 0.5 - bx
            ly = (p0[1] + p1[1]) * 0.5 - by - 12.0
        est_w = estimate_edge_label_width(edge.label, edge.font_size, min_width=40.0)
        controls_xml = (
            "<Controls>"
            '<Control Name="TextPos1" ID="1">'
            f"<X>{_fmt(lx)}</X><Y>{_fmt(ly)}</Y>"
            '<DynX F="Controls.TextPos1.X">' + _fmt(lx) + "</DynX>"
            '<DynY F="Controls.TextPos1.Y">' + _fmt(ly) + "</DynY>"
            '<XBehaviour Unit="INT">2</XBehaviour>'
            '<YBehaviour Unit="INT">2</YBehaviour>'
            "<CanGlue>FALSE</CanGlue><AutoSnap>FALSE</AutoSnap>"
            "<Disabled>FALSE</Disabled><Prompt/>"
            "</Control>"
            "</Controls>"
        )
        texts.append(
            _text_block_xml(
                1, edge.label, width=est_w, height=20.0,
                gpin_x=lx, gpin_y=ly,
                font_pt=edge.font_size, color="#000000",
                extend_mode=2, back_halo=True,
                w_formula="GUARD(TEXTWIDTH(Text.T1))",
                h_formula="GUARD(TEXTHEIGHT(Text.T1))",
                gpin_x_formula="GUARD(Controls.TextPos1.X)",
                gpin_y_formula="GUARD(Controls.TextPos1.Y)",
            )
        )
    if edge.begin_label:
        if edge.begin_label_pos is not None:
            blx, bly = edge.begin_label_pos[0] - bx, edge.begin_label_pos[1] - by
        else:
            p0, p1 = edge.points[0], edge.points[1] if len(edge.points) > 1 else edge.points[-1]
            sdx, sdy = p1[0] - p0[0], p1[1] - p0[1]
            slen = math.hypot(sdx, sdy) or 1.0
            nx, ny = -sdy / slen, sdx / slen
            step = min(28.0, slen * 0.4)
            blx = p0[0] + sdx / slen * step + nx * 15.0 - bx
            bly = p0[1] + sdy / slen * step + ny * 15.0 - by
        texts.append(
            _text_block_xml(
                2, edge.begin_label, width=28.0, height=20.0,
                gpin_x=blx, gpin_y=bly,
                font_pt=edge.font_size, bold=True, color="#000000",
                extend_mode=2, back_halo=True,
            )
        )
    if edge.end_label:
        if edge.end_label_pos is not None:
            elx, ely = edge.end_label_pos[0] - bx, edge.end_label_pos[1] - by
        else:
            p1, p0 = edge.points[-1], edge.points[-2] if len(edge.points) > 1 else edge.points[0]
            sdx, sdy = p0[0] - p1[0], p0[1] - p1[1]
            slen = math.hypot(sdx, sdy) or 1.0
            nx, ny = -sdy / slen, sdx / slen
            step = min(28.0, slen * 0.4)
            elx = p1[0] + sdx / slen * step + nx * 15.0 - bx
            ely = p1[1] + sdy / slen * step + ny * 15.0 - by
        texts.append(
            _text_block_xml(
                3, edge.end_label, width=28.0, height=20.0,
                gpin_x=elx, gpin_y=ely,
                font_pt=edge.font_size, bold=True, color="#000000",
                extend_mode=2, back_halo=True,
            )
        )

    texts_xml = "<Texts>" + "".join(texts) + "</Texts>" if texts else ""
    layout_xml = (
        "<ShapeLayout>"
        "<ConLineJumpStyle>1</ConLineJumpStyle><ConLineFixCode>1</ConLineFixCode>"
        "<ConLineJumpCode>0</ConLineJumpCode><ConLineJumpDirX>0</ConLineJumpDirX>"
        "<ConLineJumpDirY>0</ConLineJumpDirY><ConLineType>2</ConLineType>"
        "</ShapeLayout>"
    )
    return (
        f'<Shape Type="ConnectLine" Version="5.7" NameU="Dynamic connector" Name="动态连接线" ID="{edge.edraw_id}">'
        f"{con_points}{transform}{controls_xml}{_protection_xml()}{_misc_xml()}{sfmt}{texts_xml}{geom}{layout_xml}"
        "</Shape>"
    )


def _doc_props_xml() -> str:
    """Standard Edraw 7.0 DocProps block matching config/blank.edx (Version 6.6)."""
    return (
        "<DocProps>"
        "<DocConfig>"
        "<ConLineJumpCode>7</ConLineJumpCode><ConLineJumpStyle>1</ConLineJumpStyle>"
        "<ConLineJumpDirX>1</ConLineJumpDirX><ConLineJumpDirY>2</ConLineJumpDirY>"
        "<ConLineJumpSize>6</ConLineJumpSize><DefaultQuickFmt>22</DefaultQuickFmt>"
        "<SolMask>0</SolMask><ShowGrid>FALSE</ShowGrid><ShowRuler>TRUE</ShowRuler>"
        "<ShowGuideline>TRUE</ShowGuideline><ShowPageBreak>FALSE</ShowPageBreak>"
        "<AutoPageSize>FALSE</AutoPageSize><PageScale>1</PageScale>"
        "<PageMarginLeft>10</PageMarginLeft><PageMarginRight>10</PageMarginRight>"
        "<PageMarginTop>10</PageMarginTop><PageMarginBottom>10</PageMarginBottom>"
        "<PageMarginUnit>10001</PageMarginUnit>"
        "</DocConfig>"
        "<OrgAutoLayout>TRUE</OrgAutoLayout>"
        "<ActivePageIndex>0</ActivePageIndex>"
        "<PrintConfig>"
        "<Name>A4 sheet, 210 mm x 297 mm</Name><Portrait>FALSE</Portrait>"
        "<ShowGrid>FALSE</ShowGrid><ShowGuideline>FALSE</ShowGuideline>"
        "<FittoSheet>TRUE</FittoSheet><Zoom>1</Zoom>"
        "<SheetNumX>1</SheetNumX><SheetNumY>1</SheetNumY><AutoFitPage>TRUE</AutoFitPage>"
        "</PrintConfig>"
        '<Theme Name="General" PreDefine="TRUE" Default="TRUE">'
        '<ThemeColor Name="General" PreDefine="TRUE" White="#FFFFFFFF" Black="#FF000000" '
        'Background="#FFFFFFFF" Fill="#FFFFFFFF" Line="#FF000000" Accent1="#FF000000" '
        'Accent2="#FF000000" Accent3="#FF000000" Accent4="#FF000000" Accent5="#FF000000" '
        'Shadow="#FF000000" Text="#FF000000"/>'
        '<ThemeEffect Name="General" PreDefine="TRUE">'
        '<ShapeFormat QuickMask="-1">'
        '<FillFormat Type="Solid"><Color Value="#FFFFFFFF"/></FillFormat>'
        "<LineFormat><LineWeight>1.7</LineWeight><LineCap>0</LineCap><LinePattern>1</LinePattern>"
        "<Rounding>0</Rounding><BeginArrowID>0</BeginArrowID><BeginArrowSize>3</BeginArrowSize>"
        "<EndArrowID>0</EndArrowID><EndArrowSize>3</EndArrowSize>"
        '<LineFill Type="Solid"><Color Value="#FF000000"/></LineFill></LineFormat>'
        '<EffectFormat><Shadow Mode="0"/></EffectFormat>'
        "</ShapeFormat>"
        "</ThemeEffect>"
        '<ThemeText Name="宋体" PreDefine="TRUE">'
        "<TextFormat><TextFormatMask>0</TextFormatMask><FontFamily>宋体</FontFamily>"
        "<FontWeight>400</FontWeight><FontHeight>11.5</FontHeight>"
        "<FontItalic>FALSE</FontItalic><FontUnderline>FALSE</FontUnderline>"
        "<FontStrikeout>FALSE</FontStrikeout><AlignHorizontal>Center</AlignHorizontal>"
        "<AlignVertical>Middle</AlignVertical><Color Value=\"#FF000000\"/>"
        "<FontOffset>0</FontOffset><FontBackColor>#FFFFFF</FontBackColor>"
        "<FontBullet>0</FontBullet><LeftOffset>0</LeftOffset>"
        "<StartIndent>20</StartIndent><RightIndent>20</RightIndent>"
        "<LineSpace>20</LineSpace><SpaceBefore>0</SpaceBefore><SpaceAfter>0</SpaceAfter>"
        "</TextFormat></ThemeText>"
        "</Theme>"
        '<WaterMark Type="None"/>'
        "</DocProps>"
    )


def _serialize_page(page: DiagramPage, page_idx: int) -> str:
    page_id = 100 + page_idx * 10
    bg_layer_id = page_id + 1
    fg_layer_id = page_id + 2
    cust_w = page.width / 4.0
    cust_h = page.height / 4.0
    pre_paper = 13 if (abs(cust_w - 297.0) < 1.0 and abs(cust_h - 210.0) < 1.0) else -1

    page_props = (
        "<PageProps>"
        f"<Width>{_fmt(page.width)}</Width><Height>{_fmt(page.height)}</Height>"
        f"<CustWidth>{_fmt(cust_w)}</CustWidth><CustHeight>{_fmt(cust_h)}</CustHeight>"
        f"<PageBreakWidth>{_fmt(page.width)}</PageBreakWidth>"
        f"<PageBreakHeight>{_fmt(page.height)}</PageBreakHeight>"
        "<PageBreakLeft>0</PageBreakLeft><PageBreakTop>0</PageBreakTop>"
        "<PageBreakRight>1</PageBreakRight><PageBreakBottom>1</PageBreakBottom>"
        "<ScrollX>0</ScrollX>"
        "<ScrollY>0</ScrollY>"
        "<BackColor>#FFFFFFFF</BackColor><GridColor>#FFFFFFFF</GridColor>"
        "<GridSpace>1</GridSpace><GridRealSpace>20</GridRealSpace>"
        "<GridSubGrid>2</GridSubGrid><GridStyle>3</GridStyle>"
        "</PageProps>"
    )
    layout_props = (
        "<Layout><Solution>501</Solution><NumbLevel>0</NumbLevel>"
        "<mmVerMapFir>20</mmVerMapFir><mmVerMapSub>10</mmVerMapSub>"
        "<mmHorMapFir>40</mmHorMapFir><mmHorMapSub>20</mmHorMapSub>"
        "<mmHorTreeFir>80</mmHorTreeFir><mmVerOrg>32</mmVerOrg>"
        "<mmHorOrg>24</mmHorOrg><mmHorTree>32</mmHorTree>"
        "<OrgVerDist>16</OrgVerDist><OrgHorDist>16</OrgHorDist>"
        "<OrgHorAss>8</OrgHorAss><ExtMargin>8</ExtMargin>"
        "<HpScale>50</HpScale><HpPrecistion>00</HpPrecistion></Layout>"
    )

    # Order: boundaries & swimlanes first (behind), then regular nodes, then edges on top
    bg_kinds = ("dfd_boundary", "tfd_lane")
    backgrounds = [n for n in page.nodes if n.kind in bg_kinds]
    others = [n for n in page.nodes if n.kind not in bg_kinds]
    shapes_xml = (
        "".join(_serialize_node(n) for n in backgrounds)
        + "".join(_serialize_node(n) for n in others)
        + "".join(_serialize_edge(e) for e in page.edges)
    )

    connects: list[str] = []
    for e in page.edges:
        connects.append(
            f'<Connect FromShape="{e.edraw_id}" FromPart="9" FromName="" '
            f'ToShape="{e.from_shape_id}" ToPart="{100 + e.from_cp_id}" ToName=""/>'
        )
        connects.append(
            f'<Connect FromShape="{e.edraw_id}" FromPart="12" FromName="" '
            f'ToShape="{e.to_shape_id}" ToPart="{100 + e.to_cp_id}" ToName=""/>'
        )
    connects_xml = "<Connects>" + "".join(connects) + "</Connects>"

    return (
        f'<Page Type="Page" Name="{_xml_attr(page.name)}" Zoom="1" ZoomUI="1" '
        f'Unit="mm" PrePaper="{pre_paper}" ID="{page_id}">'
        f"{page_props}{layout_props}"
        f'<Layer Type="Layer" Name="Background" Background="TRUE" ID="{bg_layer_id}"/>'
        f'<Layer Type="Layer" Name="Layer-1" ID="{fg_layer_id}">{shapes_xml}</Layer>'
        f"{connects_xml}"
        "</Page>"
    )


def build_edx_xml(pages: list[DiagramPage]) -> str:
    """Serialize one or more DiagramPages to a complete Edraw 7.0 .edx XML string."""
    pages_xml = "".join(_serialize_page(p, i) for i, p in enumerate(pages))
    return (
        '<?xml version="1.0" encoding="utf-8" standalone="no"?>'
        '<Document Version="6.6">'
        f"{_doc_props_xml()}"
        f"{pages_xml}"
        f"<Preview><![CDATA[{_MINIMAL_PREVIEW_GIF_B64}]]></Preview>"
        "</Document>"
    )


def write_edx(pages: list[DiagramPage], out_path: Path) -> Path:
    """Write native Edraw 7.0 .edx file to disk."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    xml_str = build_edx_xml(pages)
    out_path.write_text(xml_str, encoding="utf-8")
    return out_path
