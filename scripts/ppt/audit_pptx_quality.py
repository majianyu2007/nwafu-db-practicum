#!/usr/bin/env python3
"""PPTX XML, readability, anti-leak, and style quality auditor (pure Python 3 stdlib).

Inspects slide XML and speaker notes (`ppt/notesSlides/notesSlide*.xml`) for:
  - Structural issues: out-of-bounds shapes, image crop flags, tiny images,
    near-miss alignment, dense/overloaded text boxes.
  - HARD `high`-severity blockers (slides AND speaker notes):
      * Internal skill/script/artifact leaks (`.py`, `.json`, script names,
        `SSOT`, `Typst`, `qu-ai-wei`, `Skill`, `Agent`, ...)
      * Slide meta-junk (`建议用时`, `本页要点`, `待补截图`, `占位`, `微调间距`, `TODO`)
      * Meta-craft bragging (`减少跨线交叉`, `双竖线`, `画图规范`, `同源一致`, `同源字典`,
        `导出五表`, `五表 Excel`, `双编码`, `GBK 镜像`, `三线表排版`)
      * Corporate/AI buzzwords (`下沉库内`, `赋能`, `抓手`, `闭环`, `颗粒度`, `痛点 01..03`)
  - Back-row readability font-size checks:
      * Non-page-number body text `< 12 pt` -> `high` (`tiny_body_font`)
      * Non-page-number body text `12–13.9 pt` -> `medium` (`small_body_font`)
      * Code panel text `< 11 pt` -> `high` (`tiny_code_font`)
  - Mild AI-template phrases (`medium`) and speaker-note pacing estimate
    (`~200 CJK chars or English words / min`).
"""

from __future__ import annotations

import argparse
import json
import math
import re
import sys
import zipfile
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Iterable
from xml.etree import ElementTree as ET

_SCRIPTS_DIR = Path(__file__).resolve().parent.parent
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

from core.course_config import load_course_config
from core.io_utils import ensure_utf8_stdio


EMU_PER_INCH = 914400
EMU_PER_POINT = 12700
DEFAULT_SLIDE_CX = 12192000
DEFAULT_SLIDE_CY = 6858000
DEFAULT_SPEAKING_RATE_PER_MIN = 200.0

MIN_BODY_FONT_PT = 14.0
TINY_BODY_FONT_PT = 12.0
MIN_CODE_FONT_PT = 11.0

NS = {
    "p": "http://schemas.openxmlformats.org/presentationml/2006/main",
    "a": "http://schemas.openxmlformats.org/drawingml/2006/main",
}
CORE_NS = {
    "cp": "http://schemas.openxmlformats.org/package/2006/metadata/core-properties",
    "dc": "http://purl.org/dc/elements/1.1/",
}

# Hard HIGH-severity blockers: internal skill/script/artifact & build-log leaks
LEAK_PATTERNS = [
    ("scripts/ 内部路径", re.compile(r"\bscripts/", re.IGNORECASE)),
    (".py 文件名", re.compile(r"\.py\b", re.IGNORECASE)),
    (".json 文件名", re.compile(r"\.json\b", re.IGNORECASE)),
    ("check_artifacts", re.compile(r"\bcheck_artifacts\b", re.IGNORECASE)),
    ("package_sql", re.compile(r"\bpackage_sql\b", re.IGNORECASE)),
    ("validate_oracle", re.compile(r"\bvalidate_oracle", re.IGNORECASE)),
    ("render_tables", re.compile(r"\brender_tables\b", re.IGNORECASE)),
    ("generate_edraw", re.compile(r"\bgenerate_edraw\b", re.IGNORECASE)),
    ("build_pptx", re.compile(r"\bbuild_pptx\b", re.IGNORECASE)),
    ("practicum.py", re.compile(r"\bpracticum\.py\b", re.IGNORECASE)),
    ("search_kb", re.compile(r"\bsearch_kb\b", re.IGNORECASE)),
    ("SSOT", re.compile(r"\bSSOT\b", re.IGNORECASE)),
    ("Typst", re.compile(r"\bTypst\b", re.IGNORECASE)),
    ("qu-ai-wei", re.compile(r"\bqu-ai-wei\b", re.IGNORECASE)),
    ("nwafu-db-practicum", re.compile(r"\bnwafu-db-practicum\b", re.IGNORECASE)),
    ("SKILL.md", re.compile(r"\bSKILL\.md\b", re.IGNORECASE)),
    (
        "AI Agent Skill 工具痕迹",
        re.compile(
            r"(?:AI\s+)?Agent\s+Skill\b"
            r"|Skill\s+Agent\b"
            r"|(?:本|该|这个|使用|调用|基于|借助)\s*Skill\b"
            r"|\bSkill\s*(?:工作流|助手|技能包|规范|脚本|工具|模块)",
            re.IGNORECASE,
        ),
    ),
    (
        "Agent 工具痕迹",
        re.compile(
            r"(?:本|该|这个|使用|调用|借助|由)\s*(?:AI\s+)?Agent\b(?:\s*(?:生成|完成|编写|执行|工作流|自动))?"
            r"|(?:AI\s+|Coding\s+)?Agent\s*(?:工作流|自动生成|辅助生成|脚本|工具)"
            r"|Skill\s+Agent\b",
            re.IGNORECASE,
        ),
    ),
    ("构建日志 0 error(s)", re.compile(r"\b0\s+error\(s\)", re.IGNORECASE)),
    ("构建日志 0 warning(s)", re.compile(r"\b0\s+warning\(s\)", re.IGNORECASE)),
    ("QA 日志 Overall: PASS", re.compile(r"\bOverall\s*:\s*PASS\b", re.IGNORECASE)),
    ("QA 日志 high=0", re.compile(r"\bhigh\s*=\s*0\b", re.IGNORECASE)),
]

# Hard HIGH-severity blockers: presentation meta-junk & template replacement prompts
META_JUNK_PATTERNS = [
    ("建议用时", re.compile(r"建议用时")),
    ("本页要点", re.compile(r"本页要点")),
    ("待补截图", re.compile(r"待补截图")),
    (
        "模板占位批注",
        re.compile(
            r"(?:此处|这里|临时|仅作|用作|待替换|图片|截图|文本|内容)\s*占位"
            r"|占位(?:图|符|文本|内容|框|页|示例|区域)"
            r"|[（(\[【]\s*占位\s*[）)\]】]"
        ),
    ),
    ("微调间距", re.compile(r"微调间距")),
    (
        "TODO 模板标记",
        re.compile(
            r"\[\s*TODO\s*\]"
            r"|\bTODO\s*[:：]"
            r"|\bTODO\s*(?:待补|待填|待完善|待替换|替换|截图|补图)",
            re.IGNORECASE,
        ),
    ),
    ("连库实跑后可换", re.compile(r"连库实跑")),
    ("可换/替换截图提示", re.compile(r"(?:可换|替换为|换成).{0,12}(?:真实)?截图")),
    ("实跑后替换提示", re.compile(r"实跑后.{0,8}(?:可换|替换|补图|换图)")),
]

# Hard HIGH-severity blockers (FOREGROUND SLIDE ONLY): Q&A cheat-sheets belong in speaker notes, not slides
SLIDE_ONLY_QA_PATTERNS = [
    ("常见提问小抄", re.compile(r"常见提问")),
    ("提问准备小抄", re.compile(r"提问准备")),
    ("追问准备小抄", re.compile(r"(?:答辩)?追问准备")),
    ("Q/A 小抄", re.compile(r"\bQ\s*[/&]\s*A\b", re.IGNORECASE)),
]

# Numeric consistency checks between slide body text and speaker notes
CONSISTENCY_METRIC_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("数据存储", re.compile(r"(\d+)\s*(?:个|类)?\s*数据存储")),
    ("实体", re.compile(r"(\d+)\s*(?:个)?\s*实体")),
    ("联系", re.compile(r"(\d+)\s*(?:个)?\s*联系")),
    ("数据流", re.compile(r"(\d+)\s*(?:条|个)?\s*数据流")),
    ("数据表", re.compile(r"(\d+)\s*(?:张|个)?\s*(?:数据表|关系表|核心表|物理表)")),
    ("视图", re.compile(r"(\d+)\s*(?:个)?\s*视图")),
    ("索引", re.compile(r"(\d+)\s*(?:个)?\s*索引")),
    ("触发器", re.compile(r"(\d+)\s*(?:个)?\s*触发器")),
    ("存储过程", re.compile(r"(\d+)\s*(?:个)?\s*存储过程")),
]

# Hard HIGH-severity blockers: bragging about drawing/export/formatting craft instead of DB domain
META_CRAFT_BRAG_PATTERNS = [
    ("减少跨线交叉", re.compile(r"减少跨线交叉")),
    ("双竖线", re.compile(r"双竖线")),
    ("画图规范", re.compile(r"画图规范")),
    ("同源一致", re.compile(r"同源一致")),
    ("同源字典", re.compile(r"同源字典")),
    ("导出五表", re.compile(r"导出五表")),
    ("五表 Excel", re.compile(r"五表\s*Excel", re.IGNORECASE)),
    ("双编码", re.compile(r"双编码")),
    ("GBK 镜像", re.compile(r"GBK\s*镜像", re.IGNORECASE)),
    ("三线表排版", re.compile(r"三线表排版")),
]

# Unfilled student/teacher template placeholders (low in draft/sample, high in identified+release)
UNFILLED_TEMPLATE_PATTERNS = [
    ("姓名 · 班级 / 学号", re.compile(r"姓名\s*[·•]\s*班级\s*/\s*学号")),
    ("教师姓名", re.compile(r"教师姓名")),
    ("模板变量 {{...}}", re.compile(r"\{\{\s*[^{}\n]{1,64}\s*\}\}")),
    ("占位学号 XXXXXXXX", re.compile(r"\b20\d{0,2}[Xx]{4,}\b|\b[Xx]{6,}\b")),
]

# Explicit sample identity markers (low in draft/sample, high in identified+release, ignored in anonymous)
SAMPLE_IDENTITY_PATTERNS = [
    ("示例学生", re.compile(r"示例学生")),
    ("示例同学", re.compile(r"示例同学")),
    ("软工示例班", re.compile(r"软工示例班")),
    ("示例学号 2025000000", re.compile(r"(?<!\d)2025000000(?!\d)")),
    ("示例指导教师", re.compile(r"示例指导教师")),
    ("示例署名 王一明", re.compile(r"王一明")),
    ("示例署名 陈立峰", re.compile(r"陈立峰")),
    ("示例学号 2025010001", re.compile(r"(?<!\d)2025010001(?!\d)")),
]

VALID_PROFILES = ("draft", "release")
VALID_SUBMISSION_MODES = ("sample", "identified", "anonymous")

IDENTITY_INFO_KEYS = ("student_name", "student_id", "class_name", "instructor")
REQUIRED_IDENTIFIED_KEYS = ("student_name", "student_id", "instructor")
SAMPLE_PLACEHOLDER_IDS = frozenset({"2025000000", "2025010001"})

ANON_STUDENT_ID_LABEL_RE = re.compile(r"学号\s*[:：]?\s*(\d{6,})")
ANON_PRESENTER_ID_RE = re.compile(r"(?:汇报人|答辩人|姓名)\s*[:：]?\s*[^\n]{0,40}?(?<!\d)(\d{8,12})(?!\d)")
ANON_BARE_ID_RE = re.compile(r"(?<!\d)(\d{8,12})(?!\d)")

IDENTITY_LABEL_RE = re.compile(r"^(汇报人|答辩人|指导教师|姓名|学号)\s*[:：]\s*(.*)$")
INLINE_BLANK_IDENTITY_RE = re.compile(
    r"(汇报人|答辩人|指导教师|姓名|学号)\s*[:：]\s*(?=(?:汇报人|答辩人|指导教师|姓名|学号)\s*[:：]|$)"
)
IDENTITY_PUNCT_ONLY_RE = re.compile(r"[\s·•/／|｜\-—–_,，;；:：()（）\[\]【】]+")


def _resolve_submission_mode(submission_mode: str | None, anonymous: bool) -> str:
    if submission_mode is not None and submission_mode not in VALID_SUBMISSION_MODES:
        raise ValueError(
            f"Unsupported submission_mode {submission_mode!r}; expected one of {VALID_SUBMISSION_MODES}."
        )
    if anonymous:
        return "anonymous"
    return submission_mode if submission_mode is not None else "identified"

# Hard HIGH-severity blockers: corporate / AI-architect buzzwords
BUZZWORD_PATTERNS = [
    ("下沉库内", re.compile(r"下沉库内")),
    ("赋能", re.compile(r"赋能")),
    ("抓手", re.compile(r"抓手")),
    ("闭环", re.compile(r"闭环")),
    ("颗粒度", re.compile(r"颗粒度")),
    ("痛点 01", re.compile(r"痛点\s*01")),
    ("痛点 02", re.compile(r"痛点\s*02")),
    ("痛点 03", re.compile(r"痛点\s*03")),
]

# Milder template phrases (MEDIUM severity)
AI_PATTERNS = [
    ("一句话总结", re.compile(r"一句话总结")),
    ("最有价值的后续方向", re.compile(r"最有价值的后续方向")),
    ("不是……而是……", re.compile(r"不是.{0,18}而是")),
    ("不只是……更是……", re.compile(r"不只是.{0,18}更是")),
    ("不仅……更……", re.compile(r"不仅.{0,24}更")),
    ("值得注意的是", re.compile(r"值得注意的是")),
    ("值得一提的是", re.compile(r"值得一提的是")),
    ("总的来说", re.compile(r"总的来说")),
    ("综上所述", re.compile(r"综上所述")),
    ("从某种意义上", re.compile(r"从某种意义上")),
    ("提供了新的视角", re.compile(r"提供.{0,8}新的视角")),
    ("具有重要意义", re.compile(r"具有重要意义")),
    ("奠定坚实基础", re.compile(r"奠定.{0,4}坚实.{0,4}基础")),
    ("随着……发展", re.compile(r"随着.{0,16}发展")),
    ("未来可以进一步探索", re.compile(r"未来可以进一步探索")),
]

MONO_FONT_NAMES = {
    "consolas",
    "menlo",
    "dejavu sans mono",
    "courier new",
    "monaco",
    "cascadia mono",
    "fira code",
}

PAGE_NUM_RE = re.compile(r"^\d+\s*(?:/\s*\d+)?$")
CJK_RE = re.compile(r"[\u4e00-\u9fff]")
LATIN_WORD_RE = re.compile(r"[A-Za-z0-9_]+")


@dataclass
class Finding:
    severity: str
    slide: int | None
    code: str
    message: str


@dataclass
class ShapeInfo:
    kind: str
    name: str
    left: int
    top: int
    width: int
    height: int
    text: str
    min_font_pt: float | None = None
    is_code: bool = False
    cropped: bool = False
    crop_values: dict[str, int] | None = None
    paragraphs: list[str] = field(default_factory=list)

    @property
    def right(self) -> int:
        return self.left + self.width

    @property
    def bottom(self) -> int:
        return self.top + self.height


def parse_xml(raw: bytes, path: str) -> ET.Element:
    try:
        return ET.fromstring(raw)
    except ET.ParseError as exc:
        raise SystemExit(f"Failed to parse {path}: {exc}") from exc


def local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def slide_number_from_path(path: str) -> int:
    match = re.search(r"slide(\d+)\.xml$", path)
    return int(match.group(1)) if match else 0


def notes_number_from_path(path: str) -> int:
    match = re.search(r"notesSlide(\d+)\.xml$", path)
    return int(match.group(1)) if match else 0


def get_slide_size(zf: zipfile.ZipFile) -> tuple[int, int]:
    try:
        root = parse_xml(zf.read("ppt/presentation.xml"), "ppt/presentation.xml")
    except KeyError:
        return DEFAULT_SLIDE_CX, DEFAULT_SLIDE_CY
    size = root.find(".//p:sldSz", NS)
    if size is None:
        return DEFAULT_SLIDE_CX, DEFAULT_SLIDE_CY
    return int(size.get("cx", DEFAULT_SLIDE_CX)), int(size.get("cy", DEFAULT_SLIDE_CY))


def text_from_node(node: ET.Element) -> str:
    return "".join(t.text or "" for t in node.findall(".//a:t", NS)).strip()


def paragraph_texts_from_node(node: ET.Element) -> list[str]:
    paras = node.findall(".//a:p", NS)
    if not paras:
        txt = text_from_node(node)
        return [txt] if txt else []
    result: list[str] = []
    for p in paras:
        txt = "".join(t.text or "" for t in p.findall(".//a:t", NS)).strip()
        if txt:
            result.append(txt)
    return result


def extract_core_metadata(zf: zipfile.ZipFile) -> dict[str, str]:
    if "docProps/core.xml" not in zf.namelist():
        return {}
    root = parse_xml(zf.read("docProps/core.xml"), "docProps/core.xml")
    meta: dict[str, str] = {}
    for field_name, xpath in (
        ("dc:creator", ".//dc:creator"),
        ("cp:lastModifiedBy", ".//cp:lastModifiedBy"),
    ):
        el = root.find(xpath, CORE_NS)
        if el is not None and el.text:
            val = el.text.strip()
            if val:
                meta[field_name] = val
    return meta


def shape_name_from_node(node: ET.Element) -> str:
    c_nv_pr = node.find(".//p:cNvPr", NS)
    return c_nv_pr.get("name", "") if c_nv_pr is not None else ""


def extract_min_font_info(node: ET.Element, name: str) -> tuple[float | None, bool]:
    """Return (min_font_pt_across_nonempty_runs, is_monospace_code_shape)."""
    sizes: list[float] = []
    mono_runs = 0
    total_runs = 0
    is_code_name = name in {"CodeBody", "CodePanel"} or name.startswith("Code")

    for run in node.findall(".//a:r", NS):
        t_el = run.find("a:t", NS)
        txt = (t_el.text or "").strip() if t_el is not None else ""
        if not txt:
            continue
        rpr = run.find("a:rPr", NS)
        if rpr is None:
            continue
        total_runs += 1
        latin = rpr.find("a:latin", NS)
        if latin is not None and (latin.get("typeface", "").strip().lower() in MONO_FONT_NAMES):
            mono_runs += 1
        sz_raw = rpr.get("sz")
        if sz_raw:
            try:
                sizes.append(int(sz_raw) / 100.0)
            except ValueError:
                pass

    is_code = is_code_name and name != "CodeFilename"
    if not is_code and total_runs > 0 and mono_runs == total_runs and total_runs >= 2:
        is_code = True
    return (min(sizes) if sizes else None), is_code


def extract_notes_body_text(root: ET.Element) -> str:
    """Extract speaker notes text, skipping slide-number/image placeholders."""
    chunks: list[str] = []
    for sp in root.findall(".//p:sp", NS):
        ph = sp.find(".//p:ph", NS)
        if ph is not None and ph.get("type") in {"sldNum", "sldImg"}:
            continue
        txt = text_from_node(sp)
        if txt:
            chunks.append(txt)
    if not chunks:
        return text_from_node(root)
    return "\n".join(chunks)


def count_spoken_units(text: str) -> int:
    return len(CJK_RE.findall(text)) + len(LATIN_WORD_RE.findall(text))


def shape_bounds(node: ET.Element) -> tuple[int, int, int, int] | None:
    xfrm = node.find(".//a:xfrm", NS)
    if xfrm is None:
        xfrm = node.find(".//p:xfrm", NS)
    if xfrm is None:
        return None
    off = xfrm.find("a:off", NS)
    ext = xfrm.find("a:ext", NS)
    if off is None or ext is None:
        return None
    return (
        int(off.get("x", "0")),
        int(off.get("y", "0")),
        int(ext.get("cx", "0")),
        int(ext.get("cy", "0")),
    )


def crop_info(node: ET.Element) -> tuple[bool, dict[str, int] | None]:
    src_rect = node.find(".//a:srcRect", NS)
    if src_rect is None:
        return False, None
    values = {key: int(src_rect.get(key, "0")) for key in ("l", "r", "t", "b")}
    return any(value != 0 for value in values.values()), values


IDENTITY = (1, 0, 0, 1, 0, 0)


def compose(parent, child):
    a, b, c, d, e, f = parent
    g, h, i, j, k, l = child
    return (a * g + c * h, b * g + d * h, a * i + c * j, b * i + d * j, a * k + c * l + e, b * k + d * l + f)


def orientation(xfrm, left, top, width, height):
    if xfrm is None:
        return IDENTITY
    angle = math.radians(int(xfrm.get("rot", "0")) / 60000)
    flip_x = -1 if xfrm.get("flipH") in {"1", "true"} else 1
    flip_y = -1 if xfrm.get("flipV") in {"1", "true"} else 1
    a, b = math.cos(angle) * flip_x, math.sin(angle) * flip_x
    c, d = -math.sin(angle) * flip_y, math.cos(angle) * flip_y
    x, y = left + width / 2, top + height / 2
    return (a, b, c, d, x - a * x - c * y, y - b * x - d * y)


def group_transform(node):
    xfrm = node.find("./p:grpSpPr/a:xfrm", NS)
    if xfrm is None:
        return IDENTITY
    off, ext = xfrm.find("a:off", NS), xfrm.find("a:ext", NS)
    child_off, child_ext = xfrm.find("a:chOff", NS), xfrm.find("a:chExt", NS)
    if any(value is None for value in (off, ext, child_off, child_ext)):
        return IDENTITY
    x, y = int(off.get("x", "0")), int(off.get("y", "0"))
    w, h = int(ext.get("cx", "0")), int(ext.get("cy", "0"))
    cw, ch = int(child_ext.get("cx", "0")), int(child_ext.get("cy", "0"))
    sx, sy = w / cw if cw else 1, h / ch if ch else 1
    mapping = (sx, 0, 0, sy, x - sx * int(child_off.get("x", "0")), y - sy * int(child_off.get("y", "0")))
    return compose(orientation(xfrm, x, y, w, h), mapping)


def transformed_bounds(bounds, transform):
    left, top, width, height = bounds
    a, b, c, d, e, f = transform
    points = [(a * x + c * y + e, b * x + d * y + f) for x in (left, left + width) for y in (top, top + height)]
    x = math.floor(min(p[0] for p in points) + 1e-6)
    y = math.floor(min(p[1] for p in points) + 1e-6)
    right = math.ceil(max(p[0] for p in points) - 1e-6)
    bottom = math.ceil(max(p[1] for p in points) - 1e-6)
    return x, y, right - x, bottom - y


def extract_shapes(root: ET.Element) -> list[ShapeInfo]:
    shapes: list[ShapeInfo] = []

    def visit(node, transform):
        name = local_name(node.tag)
        if name == "grpSp":
            transform = compose(transform, group_transform(node))
        elif name in {"sp", "pic", "graphicFrame"}:
            bounds = shape_bounds(node)
            if bounds is None:
                return
            xfrm = node.find(".//a:xfrm", NS)
            if xfrm is None:
                xfrm = node.find(".//p:xfrm", NS)
            bounds = transformed_bounds(bounds, compose(transform, orientation(xfrm, *bounds)))
            cropped, crops = crop_info(node)
            kind = "image" if name == "pic" else "table" if name == "graphicFrame" else "text"
            sname = shape_name_from_node(node)
            txt = text_from_node(node)
            paras = paragraph_texts_from_node(node)
            min_pt, is_code = extract_min_font_info(node, sname) if kind in {"text", "table"} else (None, False)
            shapes.append(
                ShapeInfo(
                    kind=kind,
                    name=sname,
                    left=bounds[0],
                    top=bounds[1],
                    width=bounds[2],
                    height=bounds[3],
                    text=txt,
                    min_font_pt=min_pt,
                    is_code=is_code,
                    cropped=cropped,
                    crop_values=crops,
                    paragraphs=paras,
                )
            )
            return
        for child in node:
            visit(child, transform)

    visit(root, IDENTITY)
    return shapes


def chars_per_square_inch(text: str, width: int, height: int) -> float:
    if not text or width <= 0 or height <= 0:
        return 0.0
    area = (width / EMU_PER_INCH) * (height / EMU_PER_INCH)
    return len(text) / max(area, 0.01)


def is_page_number_shape(shape: ShapeInfo, slide_cy: int) -> bool:
    if shape.name == "FooterPageNum":
        return True
    if PAGE_NUM_RE.match(shape.text.strip()) and shape.top > slide_cy * 0.85:
        return True
    return False


def add_bounds_findings(findings: list[Finding], slide_no: int, shapes: list[ShapeInfo], slide_cx: int, slide_cy: int) -> None:
    for shape in shapes:
        if shape.left < 0 or shape.top < 0 or shape.right > slide_cx or shape.bottom > slide_cy:
            findings.append(
                Finding(
                    "high",
                    slide_no,
                    "shape_out_of_bounds",
                    f"{shape.kind} shape extends outside slide bounds",
                )
            )


def _scan_pattern_group(
    findings: list[Finding],
    slide_no: int,
    text: str,
    source: str,
    patterns: list[tuple[str, re.Pattern[str]]],
    severity: str,
    code: str,
    prefix: str,
) -> None:
    if not text:
        return
    for label, pattern in patterns:
        if pattern.search(text):
            findings.append(
                Finding(
                    severity,
                    slide_no,
                    code,
                    f"{prefix} in {source}: {label}",
                )
            )


def add_content_policy_findings(
    findings: list[Finding],
    slide_no: int,
    text: str,
    source: str,
    *,
    profile: str = "draft",
    anonymous: bool = False,
    submission_mode: str | None = None,
) -> None:
    effective_mode = _resolve_submission_mode(submission_mode, anonymous)
    _scan_pattern_group(findings, slide_no, text, source, LEAK_PATTERNS, "high", "internal_artifact_leak", "Internal script/skill leak")
    _scan_pattern_group(findings, slide_no, text, source, META_JUNK_PATTERNS, "high", "slide_meta_junk", "Slide meta-junk")
    if source == "slide":
        _scan_pattern_group(findings, slide_no, text, source, SLIDE_ONLY_QA_PATTERNS, "high", "slide_qa_cheatsheet", "Q&A cheat-sheet leaked onto foreground slide")
    _scan_pattern_group(findings, slide_no, text, source, META_CRAFT_BRAG_PATTERNS, "high", "meta_craft_brag", "Drawing/export meta-craft brag")
    _scan_pattern_group(findings, slide_no, text, source, BUZZWORD_PATTERNS, "high", "banned_buzzword", "Banned AI/architect buzzword")
    _scan_pattern_group(findings, slide_no, text, source, AI_PATTERNS, "medium", "ai_template_phrase", "AI/template phrase found")
    if effective_mode != "anonymous":
        identity_sev = "high" if (profile == "release" and effective_mode == "identified") else "low"
        _scan_pattern_group(
            findings,
            slide_no,
            text,
            source,
            UNFILLED_TEMPLATE_PATTERNS,
            identity_sev,
            "unfilled_template_field",
            "Unfilled student/teacher template field",
        )
        _scan_pattern_group(
            findings,
            slide_no,
            text,
            source,
            SAMPLE_IDENTITY_PATTERNS,
            identity_sev,
            "sample_identity_not_replaced",
            "Unreplaced sample identity marker",
        )


def _extract_metric_counts(text: str) -> dict[str, set[int]]:
    counts: dict[str, set[int]] = {}
    if not text:
        return counts
    for label, pat in CONSISTENCY_METRIC_PATTERNS:
        vals = {int(m.group(1)) for m in pat.finditer(text)}
        if vals:
            counts[label] = vals
    return counts


def add_slide_note_consistency_findings(
    findings: list[Finding],
    slide_no: int,
    slide_text: str,
    note_text: str,
) -> None:
    if not slide_text or not note_text:
        return
    s_metrics = _extract_metric_counts(slide_text)
    n_metrics = _extract_metric_counts(note_text)
    for label in sorted(set(s_metrics) & set(n_metrics)):
        s_vals = s_metrics[label]
        n_vals = n_metrics[label]
        if s_vals and n_vals and not (s_vals & n_vals):
            s_desc = "/".join(str(v) for v in sorted(s_vals))
            n_desc = "/".join(str(v) for v in sorted(n_vals))
            findings.append(
                Finding(
                    "high",
                    slide_no,
                    "slide_note_number_mismatch",
                    f"Count mismatch for '{label}': slide states {s_desc}, speaker note states {n_desc}",
                )
            )


def add_anonymous_identity_leak_findings(
    findings: list[Finding],
    slide_no: int | None,
    text: str,
    source: str,
    submission_info: dict | None = None,
    *,
    is_core_meta: bool = False,
) -> None:
    if not text:
        return
    if submission_info:
        for key in IDENTITY_INFO_KEYS:
            raw_val = submission_info.get(key)
            if raw_val is None or isinstance(raw_val, bool):
                continue
            val = str(raw_val).strip()
            if not val:
                continue
            pat = (
                re.compile(rf"(?<!\d){re.escape(val)}(?!\d)")
                if val.isdigit()
                else re.compile(re.escape(val), re.IGNORECASE)
            )
            if pat.search(text):
                findings.append(
                    Finding(
                        "high",
                        slide_no,
                        "anonymous_identity_leak",
                        f"Identity leak in {source}: matches submission.{key}",
                    )
                )
    for m in ANON_STUDENT_ID_LABEL_RE.finditer(text):
        digits = m.group(1)
        if digits not in SAMPLE_PLACEHOLDER_IDS:
            findings.append(
                Finding(
                    "high",
                    slide_no,
                    "anonymous_identity_leak",
                    f"Identity leak in {source}: student ID pattern ({digits})",
                )
            )
            break
    if is_core_meta:
        for m in ANON_BARE_ID_RE.finditer(text):
            digits = m.group(1)
            if digits not in SAMPLE_PLACEHOLDER_IDS:
                findings.append(
                    Finding(
                        "high",
                        slide_no,
                        "anonymous_identity_leak",
                        f"Identity leak in {source}: numeric ID in metadata ({digits})",
                    )
                )
                break
    else:
        for m in ANON_PRESENTER_ID_RE.finditer(text):
            digits = m.group(1)
            if digits not in SAMPLE_PLACEHOLDER_IDS:
                findings.append(
                    Finding(
                        "high",
                        slide_no,
                        "anonymous_identity_leak",
                        f"Identity leak in {source}: presenter label with student ID ({digits})",
                    )
                )
                break


def add_blank_identity_findings(
    findings: list[Finding],
    slide_no: int | None,
    paragraphs: Iterable[str],
    source: str,
) -> None:
    for raw_para in paragraphs:
        para = raw_para.strip()
        if not para:
            continue
        emitted_labels: set[str] = set()
        m = IDENTITY_LABEL_RE.match(para)
        if m:
            label = m.group(1)
            val = m.group(2).strip()
            cleaned = IDENTITY_PUNCT_ONLY_RE.sub("", val)
            if not cleaned:
                findings.append(
                    Finding(
                        "high",
                        slide_no,
                        "blank_identity_field",
                        f"Blank identity field in {source}: {label}",
                    )
                )
                emitted_labels.add(label)
        for im in INLINE_BLANK_IDENTITY_RE.finditer(para):
            label = im.group(1)
            if label not in emitted_labels:
                findings.append(
                    Finding(
                        "high",
                        slide_no,
                        "blank_identity_field",
                        f"Blank identity field in {source}: {label}",
                    )
                )
                emitted_labels.add(label)


def add_text_and_font_findings(
    findings: list[Finding],
    slide_no: int,
    shapes: list[ShapeInfo],
    slide_cy: int,
    *,
    profile: str = "draft",
    anonymous: bool = False,
    submission_mode: str | None = None,
    submission_info: dict | None = None,
) -> None:
    effective_mode = _resolve_submission_mode(submission_mode, anonymous)
    for shape in shapes:
        if not shape.text:
            continue
        add_content_policy_findings(
            findings,
            slide_no,
            shape.text,
            "slide",
            profile=profile,
            anonymous=anonymous,
            submission_mode=submission_mode,
        )
        para_texts = shape.paragraphs if shape.paragraphs else [shape.text]
        if effective_mode == "anonymous" and profile == "release":
            for para_text in para_texts:
                add_anonymous_identity_leak_findings(
                    findings,
                    slide_no,
                    para_text,
                    "slide",
                    submission_info,
                )
        elif effective_mode == "identified" and profile == "release":
            add_blank_identity_findings(findings, slide_no, para_texts, "slide")
        density = chars_per_square_inch(shape.text, shape.width, shape.height)
        if not shape.is_code and len(shape.text) >= 65 and density > 85:
            findings.append(
                Finding(
                    "medium",
                    slide_no,
                    "text_overload",
                    f"Text box may overflow or feel dense ({len(shape.text)} chars)",
                )
            )
        # Back-row font-size checks (skip corner page numbers)
        if shape.min_font_pt is not None and not is_page_number_shape(shape, slide_cy):
            if shape.is_code:
                if shape.min_font_pt < MIN_CODE_FONT_PT:
                    findings.append(
                        Finding(
                            "high",
                            slide_no,
                            "tiny_code_font",
                            f"Code text too small ({shape.min_font_pt:.1f} pt < {MIN_CODE_FONT_PT:.0f} pt)",
                        )
                    )
            elif shape.min_font_pt < TINY_BODY_FONT_PT:
                findings.append(
                    Finding(
                        "high",
                        slide_no,
                        "tiny_body_font",
                        f"Body text unreadable ({shape.min_font_pt:.1f} pt < {TINY_BODY_FONT_PT:.0f} pt) in '{shape.name or shape.kind}'",
                    )
                )
            elif shape.min_font_pt < MIN_BODY_FONT_PT:
                findings.append(
                    Finding(
                        "medium",
                        slide_no,
                        "small_body_font",
                        f"Body text below classroom floor ({shape.min_font_pt:.1f} pt < {MIN_BODY_FONT_PT:.0f} pt) in '{shape.name or shape.kind}'",
                    )
                )


def add_image_findings(findings: list[Finding], slide_no: int, shapes: list[ShapeInfo], slide_cx: int, slide_cy: int) -> None:
    slide_area = slide_cx * slide_cy
    for shape in shapes:
        if shape.kind != "image":
            continue
        fraction = (shape.width * shape.height) / max(slide_area, 1)
        if shape.cropped:
            crop_sum = sum((shape.crop_values or {}).values())
            severity = "high" if crop_sum >= 25000 else "medium"
            findings.append(
                Finding(
                    severity,
                    slide_no,
                    "image_crop_applied",
                    f"Image has PPT crop settings {shape.crop_values}; confirm axes, legends, panel labels, and ORA-* codes are preserved",
                )
            )
        if fraction < 0.08:
            findings.append(
                Finding(
                    "medium",
                    slide_no,
                    "small_evidence_image",
                    f"Image occupies only {fraction:.1%} of slide area; main evidence may be unreadable",
                )
            )


def near_miss_pairs(values: list[tuple[int, ShapeInfo]], threshold_min: int, threshold_max: int) -> Iterable[tuple[ShapeInfo, ShapeInfo, int]]:
    for index, (value_a, shape_a) in enumerate(values):
        for value_b, shape_b in values[index + 1 :]:
            delta = abs(value_a - value_b)
            if threshold_min <= delta <= threshold_max:
                yield shape_a, shape_b, delta


def _is_contained_in(inner: ShapeInfo, outer: ShapeInfo) -> bool:
    tol = EMU_PER_POINT * 1
    return (
        inner.left >= outer.left - tol
        and inner.top >= outer.top - tol
        and inner.right <= outer.right + tol
        and inner.bottom <= outer.bottom + tol
    )


def _is_decorative_name(name: str) -> bool:
    return name.endswith(("Bar", "Rule", "Accent", "Bg", "Frame"))


def add_alignment_findings(findings: list[Finding], slide_no: int, shapes: list[ShapeInfo]) -> None:
    meaningful = [
        s
        for s in shapes
        if s.width > EMU_PER_POINT * 20
        and s.height > EMU_PER_POINT * 12
        and not _is_decorative_name(s.name)
    ]
    min_delta = 2 * EMU_PER_POINT
    max_delta = 8 * EMU_PER_POINT
    emitted = 0
    for axis, values in (
        ("left", [(s.left, s) for s in meaningful]),
        ("top", [(s.top, s) for s in meaningful]),
    ):
        for shape_a, shape_b, delta in near_miss_pairs(values, min_delta, max_delta):
            # Ignore deliberate container/child inset relationships (e.g. text inside card or caption inside panel)
            if _is_contained_in(shape_a, shape_b) or _is_contained_in(shape_b, shape_a):
                continue
            findings.append(
                Finding(
                    "low",
                    slide_no,
                    "alignment_near_miss",
                    f"Two objects ({shape_a.name or shape_a.kind} vs {shape_b.name or shape_b.kind}) have {axis}-edge near-miss alignment ({delta / EMU_PER_POINT:.1f} pt apart)",
                )
            )
            emitted += 1
            if emitted >= 4:
                return


def audit_pptx(
    path: Path,
    expected_minutes: float | None = None,
    course_config: str | Path | None = None,
    *,
    profile: str = "draft",
    anonymous: bool = False,
    submission_mode: str | None = None,
    submission_info: dict | None = None,
) -> dict:
    if profile not in VALID_PROFILES:
        raise ValueError(f"Unsupported audit profile {profile!r}; expected one of {VALID_PROFILES}.")
    if submission_info is not None and not isinstance(submission_info, dict):
        raise ValueError(f"submission_info must be a dict or None, got {type(submission_info).__name__}.")
    effective_mode = _resolve_submission_mode(submission_mode, anonymous)
    effective_anonymous = effective_mode == "anonymous"
    if expected_minutes is None:
        expected_minutes = float(load_course_config(course_config).defense_minutes)
    recommended_units_min = int(round(expected_minutes * 0.65 * DEFAULT_SPEAKING_RATE_PER_MIN))
    recommended_units_max = int(round(expected_minutes * 1.15 * DEFAULT_SPEAKING_RATE_PER_MIN))
    findings: list[Finding] = []
    slide_summaries: list[dict] = []
    total_notes_units = 0

    if effective_mode == "identified" and profile == "release" and submission_info:
        for key in REQUIRED_IDENTIFIED_KEYS:
            if key in submission_info:
                raw_val = submission_info[key]
                if isinstance(raw_val, str) and not raw_val.strip():
                    findings.append(
                        Finding(
                            "high",
                            None,
                            "blank_identity_field",
                            f"Blank identity field in submission metadata: {key}",
                        )
                    )

    with zipfile.ZipFile(path) as zf:
        slide_cx, slide_cy = get_slide_size(zf)
        core_meta = extract_core_metadata(zf)
        if effective_mode == "anonymous" and profile == "release":
            for field_name, meta_val in core_meta.items():
                add_anonymous_identity_leak_findings(
                    findings,
                    None,
                    meta_val,
                    f"docProps/core.xml ({field_name})",
                    submission_info,
                    is_core_meta=True,
                )
        slide_paths = sorted(
            (name for name in zf.namelist() if re.match(r"ppt/slides/slide\d+\.xml$", name)),
            key=slide_number_from_path,
        )
        notes_paths = sorted(
            (name for name in zf.namelist() if re.match(r"ppt/notesSlides/notesSlide\d+\.xml$", name)),
            key=notes_number_from_path,
        )
        media_count = len([name for name in zf.namelist() if name.startswith("ppt/media/")])

        notes_by_no: dict[int, str] = {}
        for notes_path in notes_paths:
            note_no = notes_number_from_path(notes_path)
            note_root = parse_xml(zf.read(notes_path), notes_path)
            note_text = extract_notes_body_text(note_root)
            notes_by_no[note_no] = note_text
            if note_text:
                total_notes_units += count_spoken_units(note_text)
                add_content_policy_findings(
                    findings,
                    note_no,
                    note_text,
                    "speaker_note",
                    profile=profile,
                    anonymous=effective_anonymous,
                    submission_mode=effective_mode,
                )
                if effective_mode == "anonymous" and profile == "release":
                    for note_line in note_text.splitlines():
                        add_anonymous_identity_leak_findings(
                            findings,
                            note_no,
                            note_line,
                            "speaker_note",
                            submission_info,
                        )

        for slide_path in slide_paths:
            slide_no = slide_number_from_path(slide_path)
            root = parse_xml(zf.read(slide_path), slide_path)
            shapes = extract_shapes(root)
            add_bounds_findings(findings, slide_no, shapes, slide_cx, slide_cy)
            add_text_and_font_findings(
                findings,
                slide_no,
                shapes,
                slide_cy,
                profile=profile,
                anonymous=effective_anonymous,
                submission_mode=effective_mode,
                submission_info=submission_info,
            )
            add_image_findings(findings, slide_no, shapes, slide_cx, slide_cy)
            add_alignment_findings(findings, slide_no, shapes)
            note_text = notes_by_no.get(slide_no, "")
            combined_slide_text = "\n".join(s.text for s in shapes if s.text)
            add_slide_note_consistency_findings(findings, slide_no, combined_slide_text, note_text)
            slide_summaries.append(
                {
                    "slide": slide_no,
                    "shape_count": len(shapes),
                    "image_count": sum(1 for s in shapes if s.kind == "image"),
                    "text_chars": sum(len(s.text) for s in shapes if s.text),
                    "notes_chars": len(note_text),
                    "notes_spoken_units": count_spoken_units(note_text),
                }
            )

    estimated_minutes = round(total_notes_units / DEFAULT_SPEAKING_RATE_PER_MIN, 2)
    if expected_minutes is not None and notes_paths:
        if estimated_minutes > expected_minutes * 1.15:
            findings.append(
                Finding(
                    "medium",
                    None,
                    "notes_too_long",
                    f"Estimated speaking time {estimated_minutes:.1f} min exceeds target {expected_minutes:.1f} min (>15% over)",
                )
            )
        elif estimated_minutes < expected_minutes * 0.65:
            findings.append(
                Finding(
                    "low",
                    None,
                    "notes_too_short",
                    f"Estimated speaking time {estimated_minutes:.1f} min is well below target {expected_minutes:.1f} min",
                )
            )

    counts = {"high": 0, "medium": 0, "low": 0}
    for finding in findings:
        counts[finding.severity] += 1
    return {
        "file": str(path),
        "profile": profile,
        "submission_mode": effective_mode,
        "anonymous": effective_anonymous,
        "slide_count": len(slide_summaries),
        "media_count": media_count,
        "notes_count": len(notes_paths),
        "notes_spoken_units": total_notes_units,
        "estimated_speaking_minutes": estimated_minutes,
        "expected_minutes": expected_minutes,
        "recommended_spoken_units_range": [recommended_units_min, recommended_units_max],
        "finding_counts": counts,
        "findings": [asdict(finding) for finding in findings],
        "slides": slide_summaries,
    }


def markdown_report(result: dict) -> str:
    rec_range = result.get("recommended_spoken_units_range") or []
    target_min = result.get("expected_minutes")
    target_suffix = (
        f", target {target_min:.1f} min / {rec_range[0]}-{rec_range[1]} units"
        if target_min is not None and len(rec_range) == 2
        else ""
    )
    lines = [
        "# PPTX Quality Audit",
        "",
        f"- File: `{result['file']}`",
        f"- Slides: {result['slide_count']}",
        f"- Embedded media: {result['media_count']}",
        f"- Notes slides: {result['notes_count']} (spoken units: {result['notes_spoken_units']}, est. ~{result['estimated_speaking_minutes']:.1f} min @ {int(DEFAULT_SPEAKING_RATE_PER_MIN)}/min{target_suffix})",
        f"- Findings: high={result['finding_counts']['high']}, medium={result['finding_counts']['medium']}, low={result['finding_counts']['low']}",
        "",
        "## Findings",
        "",
    ]
    if not result["findings"]:
        lines.append("No structural, readability, leak, meta-junk, or wording findings detected.")
    else:
        lines.append("| Severity | Slide | Code | Message |")
        lines.append("|---|---:|---|---|")
        for item in result["findings"]:
            slide = "" if item["slide"] is None else str(item["slide"])
            message = item["message"].replace("|", "\\|")
            lines.append(f"| {item['severity']} | {slide} | `{item['code']}` | {message} |")
    lines.extend(
        [
            "",
            "## Scope",
            "",
            "This XML audit checks bounds, font sizes, internal artifact leaks, slide meta-junk, buzzwords, AI-template wording, and speaker-note pacing. Always inspect rendered PNGs via `render_pptx_preview.py` before final handoff.",
        ]
    )
    return "\n".join(lines) + "\n"


def severity_rank(name: str) -> int:
    return {"none": 99, "low": 1, "medium": 2, "high": 3}[name]


def should_fail(result: dict, fail_on: str) -> bool:
    if fail_on == "none":
        return False
    threshold = severity_rank(fail_on)
    return any(severity_rank(item["severity"]) >= threshold for item in result["findings"])


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Audit PPTX structure, fonts, leaks, meta-junk, buzzwords, and speaker notes.")
    parser.add_argument("pptx", type=Path)
    parser.add_argument("--report", type=Path, help="Write a Markdown report to this path.")
    parser.add_argument(
        "--json",
        nargs="?",
        const="-",
        default=None,
        metavar="PATH",
        help="Emit raw JSON audit data: print to stdout when bare (or '-'), or write to PATH.",
    )
    parser.add_argument(
        "--course-config",
        default=None,
        help="Optional path to course.yaml override (overrides NWAFU_COURSE_CONFIG env var).",
    )
    parser.add_argument(
        "--expected-minutes",
        type=float,
        default=None,
        help="Target talk length in minutes (default: from config/course.yaml requirements.defense_minutes).",
    )
    parser.add_argument(
        "--profile",
        choices=list(VALID_PROFILES),
        default="draft",
        help="Audit profile: 'draft' reports unfilled template fields as low hints; 'release' blocks them as high.",
    )
    parser.add_argument(
        "--submission-mode",
        choices=list(VALID_SUBMISSION_MODES),
        default=None,
        help="Submission identity mode: 'identified' (default, blocks placeholders, blank fields, and sample identities in release), 'sample' (allows explicit sample identity markers), or 'anonymous' (blocks identity leaks in release).",
    )
    parser.add_argument(
        "--submission-json",
        default=None,
        metavar="JSON",
        help="Optional JSON object string from practicum.json['submission'] (student_name, student_id, class_name, instructor).",
    )
    parser.add_argument(
        "--anonymous",
        action="store_true",
        help="Allow anonymous submission (equivalent to --submission-mode anonymous).",
    )
    parser.add_argument("--fail-on", choices=["high", "medium", "low", "none"], default="high")
    return parser.parse_args()


def main() -> int:
    ensure_utf8_stdio()
    args = parse_args()
    if not args.pptx.exists():
        raise SystemExit(f"PPTX not found: {args.pptx}")
    submission_info: dict | None = None
    if args.submission_json is not None:
        try:
            parsed_sub = json.loads(args.submission_json)
        except json.JSONDecodeError as exc:
            raise SystemExit(f"Invalid --submission-json: {exc}") from exc
        if not isinstance(parsed_sub, dict):
            raise SystemExit("Invalid --submission-json: expected a JSON object.")
        submission_info = parsed_sub
    result = audit_pptx(
        args.pptx,
        expected_minutes=args.expected_minutes,
        course_config=args.course_config,
        profile=args.profile,
        anonymous=args.anonymous,
        submission_mode=args.submission_mode,
        submission_info=submission_info,
    )
    report = markdown_report(result)
    json_text = json.dumps(result, indent=2, ensure_ascii=False) + "\n"
    if args.json == "-":
        if args.report:
            args.report.parent.mkdir(parents=True, exist_ok=True)
            args.report.write_text(report, encoding="utf-8")
        print(json_text, end="")
    else:
        if args.report:
            args.report.parent.mkdir(parents=True, exist_ok=True)
            args.report.write_text(report, encoding="utf-8")
        else:
            print(report)
        if args.json:
            out_path = Path(args.json)
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_text(json_text, encoding="utf-8")
    return 1 if should_fail(result, args.fail_on) else 0


if __name__ == "__main__":
    raise SystemExit(main())
