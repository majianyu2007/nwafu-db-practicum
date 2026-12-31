#!/usr/bin/env python3
"""Low-context BM25 knowledge search and citation engine for nwafu-db-practicum.

Pure Python 3 stdlib, zero third-party dependencies, cross-platform.
Indexes local skill knowledge sources into section/page-aware chunks, caches the
inverted index under $HOME/.nwafu-db-practicum/kb-index.json (or NWAFU_KB_INDEX),
and outputs ultra-compact snippets paired with ready-to-cite references.
"""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import json
import math
import os
from pathlib import Path
import re
import sys
import tempfile
import time
from typing import Any, Iterable

SCHEMA_VERSION = "2"
DEFAULT_TOP = 5
DEFAULT_MAX_CHARS = 700
TARGET_MIN_CHARS = 300
TARGET_MAX_CHARS = 900

AUTHORITY_NOTICE = "如教师有最新变更通知，以最新通知为准（冲突优先级：最新教师通知 > config/course.yaml 与 p0 > p1 > p2）。"

AUTHORITY_TIER_LABELS = {
    "p0": "p0_official",
    "p1": "p1_course_note",
    "p2": "p2_textbook",
    "ops": "ops_tool",
}

TIER_WEIGHTS = {
    "p0": 1.45,
    "p1": 1.25,
    "p2": 1.00,
    "ops": 0.90,
}

TIER_ALIASES = {
    "all": ("p0", "p1", "p2"),
    "p0": ("p0",),
    "official": ("p0",),
    "p1": ("p1",),
    "notes": ("p1",),
    "p2": ("p2",),
    "textbook": ("p2",),
    "ops": ("ops",),
}

OPS_DIRS = (
    "edraw",
    "oracle",
    "qa",
    "typst",
    "ppt",
    "qu-ai-wei",
    "chaoxing-api",
    "browser",
    "render",
)

OPS_TOP_FILES = ("install.md", "workspace.md")

OFFICIAL_LABELS = {
    "practicum-briefing.md": "官方宣讲PPT",
    "requirements-analysis-guide.md": "官方指南",
    "practicum-videos.md": "官方视频",
    "conceptual-design-videos.md": "官方视频(概念设计)",
    "logical-physical-design-videos.md": "官方视频(逻辑物理设计)",
    "ch07-database-design-slides.md": "官方课件",
    "oracle-import-export.md": "官方导出导入",
    "README.md": "官方文档索引",
}

SKIP_FILES = {
    "references/course-notes/数据库原理与应用/00-课堂笔记索引.md",
}

CJK_STOP_UNIGRAMS = frozenset(
    "的了是在和与有为中对等也就都把被将或而且之及其并由从向到按可把以于如若则但因所个这那把让"
)

ASCII_STOP_TOKENS = frozenset(
    {
        "the",
        "and",
        "for",
        "with",
        "that",
        "this",
        "from",
        "are",
        "not",
        "can",
        "use",
        "used",
        "using",
        "into",
        "via",
        "all",
        "one",
        "two",
        "see",
        "http",
        "https",
        "com",
        "www",
        "md",
    }
)

RE_PAGE_MARKER = re.compile(
    r"<!--\s*page\s+(\d+)(?:\s*\(\s*book\s+p\.?\s*([0-9]+)\s*\))?\s*-->",
    re.IGNORECASE,
)
RE_HEADING = re.compile(r"^(#{1,4})\s+(.+?)\s*#*\s*$")
RE_FENCE = re.compile(r"^\s*(```|~~~)")
RE_MD_LINK = re.compile(r"\[([^\]]+)\]\(([^)]+)\)")
RE_IMAGE = re.compile(r"^\s*!\[[^\]]*\]\([^)]+\)\s*$")
RE_HTML_COMMENT = re.compile(r"<!--.*?-->")
RE_NOISE_LINE = re.compile(r"^[\s.·•\-_*─═│|『』「」\\/+]+$")
RE_TIMESTAMP_ONLY = re.compile(r"^\[?\d{1,2}:\d{2}(?::\d{2})?\]?$")
RE_ASCII_RUN = re.compile(r"[a-z0-9][a-z0-9_.\-]*[a-z0-9]|[a-z0-9]+", re.IGNORECASE)
RE_CJK_RUN = re.compile(r"[\u4e00-\u9fff]+")
RE_WEEK = re.compile(r"第\s*(\d+)\s*周")
RE_CHAPTER = re.compile(r"^ch(\d+)", re.IGNORECASE)
RE_VIDEO_ID = re.compile(r"`?(\d+\.\d+)`?")
RE_SECTION_NUM = re.compile(r"^§?\s*\d+(?:\.\d+)*\s*[、.．]?\s*")
RE_INLINE_MD = re.compile(r"[`*_~]+")
RE_DASHES = re.compile(r"[\u2010-\u2015\u2212]")
RE_FULLWIDTH = re.compile(r"[\uff01-\uff5e]")
RE_MULTISPACE = re.compile(r"[ \t]+")
RE_READ_SPEC = re.compile(r"^([^:#]+)[:#]L?(\d+)(?:\s*-\s*L?(\d+))?$", re.IGNORECASE)

# Small set of crisp query-expansion synonyms (only exact technical pairs).
TECH_SYNONYMS = {
    "e-r": ("er", "实体联系"),
    "er": ("e-r",),
    "3nf": ("第三范式",),
    "2nf": ("第二范式",),
    "1nf": ("第一范式",),
    "bcnf": ("巴斯-科德范式",),
    "tfd": ("业务流程图",),
    "dfd": ("数据流程图",),
    "dd": ("数据字典",),
    "pk": ("主码", "主键"),
    "fk": ("外码", "外键"),
    "mutating": ("ora-04091", "变异表"),
    "转储": ("导出", "导入", "exp", "imp"),
    "备份": ("导出", "exp", "dmp"),
    "恢复": ("导入", "imp", "dmp"),
    "导出": ("转储", "备份", "exp"),
    "导入": ("恢复", "imp"),
    "exp": ("导出", "转储", "备份"),
    "imp": ("导入", "恢复"),
    "主码": ("主键", "pk"),
    "主键": ("主码", "pk"),
    "外码": ("外键", "fk"),
    "外键": ("外码", "fk"),
    "视图": ("外模式",),
}

# Multi-character Chinese phrase synonyms (checked against normalized query text).
PHRASE_SYNONYMS = {
    "数据字典": ("dd",),
    "业务流程图": ("tfd",),
    "数据流程图": ("dfd",),
    "外模式": ("视图",),
    "实体联系": ("e-r", "er"),
    "第三范式": ("3nf",),
    "第二范式": ("2nf",),
    "第一范式": ("1nf",),
}


def resolve_root(explicit_root: str | None = None) -> Path:
    if explicit_root:
        return Path(explicit_root).expanduser().resolve()
    env_root = os.environ.get("NWAFU_KB_ROOT")
    if env_root:
        return Path(env_root).expanduser().resolve()
    return Path(__file__).resolve().parents[2]


def resolve_index_path(explicit_index: str | None = None) -> Path:
    if explicit_index:
        return Path(explicit_index).expanduser().resolve()
    env_idx = os.environ.get("NWAFU_KB_INDEX")
    if env_idx:
        return Path(env_idx).expanduser().resolve()
    return Path.home() / ".nwafu-db-practicum" / "kb-index.json"


def normalize_text(text: str) -> str:
    """Normalize dashes, fullwidth ASCII, and NBSP for consistent matching."""
    if not text:
        return ""
    text = text.replace("\u00a0", " ").replace("\u3000", " ")
    text = RE_DASHES.sub("-", text)
    if RE_FULLWIDTH.search(text):
        chars = []
        for ch in text:
            code = ord(ch)
            if 0xFF01 <= code <= 0xFF5E:
                chars.append(chr(code - 0xFEE0))
            else:
                chars.append(ch)
        text = "".join(chars)
    return text


def tokenize(text: str, *, include_unigrams: bool = True) -> list[str]:
    """Extract mixed English/SQL/code tokens and Chinese bigrams/unigrams."""
    norm = normalize_text(text).lower()
    tokens: list[str] = []

    for m in RE_ASCII_RUN.finditer(norm):
        raw = m.group(0).strip("._-")
        if not raw:
            continue
        if len(raw) == 1:
            # Keep single meaningful DFD/SQL markers only if alphabetic letter like e/f/s/p.
            if raw in ("p", "e", "f", "s"):
                tokens.append(raw)
            continue
        if raw in ASCII_STOP_TOKENS:
            continue
        tokens.append(raw)
        # Split compound identifiers like ora-04091, 10-20, pn.m, for_each_row.
        if any(sep in raw for sep in ("-", "_", ".")):
            parts = [p for p in re.split(r"[-_.]", raw) if p]
            if len(parts) > 1:
                compact = "".join(parts)
                if compact and compact != raw and compact not in ASCII_STOP_TOKENS:
                    tokens.append(compact)
                for p in parts:
                    if len(p) >= 2 and p not in ASCII_STOP_TOKENS:
                        tokens.append(p)
        # Strip trailing punctuation-free digit/letter runs like 3nf -> 3nf (kept), p0 -> p0 (kept).

    for m in RE_CJK_RUN.finditer(norm):
        run = m.group(0)
        n = len(run)
        if n == 1:
            if include_unigrams and run not in CJK_STOP_UNIGRAMS:
                tokens.append(f"c:{run}")
        else:
            for i in range(n - 1):
                tokens.append(run[i : i + 2])
            if include_unigrams:
                for ch in run:
                    if ch not in CJK_STOP_UNIGRAMS:
                        tokens.append(f"c:{ch}")

    return tokens


def term_kind_weight(term: str) -> float:
    """Weight technical tokens & CJK bigrams higher than single-char CJK unigrams."""
    if term.startswith("c:"):
        return 0.25
    return 1.0


def strip_markdown_noise(line: str, is_textbook: bool = False) -> str:
    """Clean one line for indexing/snippet display without changing line count."""
    s = line.rstrip("\r\n")
    if RE_IMAGE.match(s):
        return ""
    s = RE_HTML_COMMENT.sub("", s)
    stripped = s.strip()
    if not stripped:
        return ""
    if is_textbook and stripped.lower() in ("(blank / figure page)", "(blank page)"):
        return ""
    # Replace markdown links: drop bare timestamp video links like [08:02](https://...).
    def _replace_link(match: re.Match[str]) -> str:
        label = match.group(1).strip()
        if RE_TIMESTAMP_ONLY.match(label):
            return ""
        return label

    s = RE_MD_LINK.sub(_replace_link, s)
    # Remove leading blockquote marker cleanly for snippet compactness.
    s = re.sub(r"^\s*>\s?", "", s)
    # Collapse excess whitespace.
    s = RE_MULTISPACE.sub(" ", s).strip()
    if not s:
        return ""
    if is_textbook and len(s) >= 3 and RE_NOISE_LINE.match(s):
        return ""
    return s


def clean_heading_text(raw: str) -> str:
    text = RE_MD_LINK.sub(r"\1", raw)
    text = RE_INLINE_MD.sub("", text)
    text = RE_MULTISPACE.sub(" ", text).strip()
    return text


def shorten_label(text: str, limit: int = 34) -> str:
    text = RE_MULTISPACE.sub(" ", text).strip()
    if len(text) <= limit:
        return text
    return text[: limit - 1].rstrip(" ·,:，；、") + "…"


def parse_frontmatter(lines: list[str]) -> tuple[dict[str, str], int]:
    """Return (metadata_dict, first_body_index_0based)."""
    if not lines or lines[0].strip() != "---":
        return {}, 0
    meta: dict[str, str] = {}
    for idx in range(1, min(len(lines), 60)):
        raw = lines[idx].strip()
        if raw == "---":
            return meta, idx + 1
        if ":" in raw and not raw.startswith("-"):
            k, v = raw.split(":", 1)
            meta[k.strip().lower()] = v.strip().strip("\"'")
    return {}, 0


def _decode_fs_text(value: str) -> str:
    """Recover clean UTF-8 text from POSIX surrogateescape strings (e.g. LC_ALL=C, PYTHONUTF8=0)."""
    if not any(0xDC80 <= ord(ch) <= 0xDCFF for ch in value):
        return value
    try:
        return os.fsencode(value).decode("utf-8", errors="replace")
    except (UnicodeError, ValueError):
        return value.encode("utf-8", errors="replace").decode("utf-8")


def _resolve_fs_path(root: Path, rel: str) -> Path:
    """Join relative UTF-8 path onto root safely even when fsencoding is ASCII."""
    clean = rel.replace("\\", "/")
    while clean.startswith("./"):
        clean = clean[2:]
    if os.name != "nt":
        try:
            fs_enc = sys.getfilesystemencoding() or "utf-8"
            if fs_enc.lower() in ("ascii", "ansi_x3.4-1968", "us-ascii"):
                clean = os.fsdecode(clean.encode("utf-8"))
        except (UnicodeError, ValueError):
            pass
    return root / clean


def discover_sources(root: Path) -> list[tuple[Path, str, str, float]]:
    """Return list of (abs_path, rel_posix, tier, weight)."""
    refs = root / "references"
    if not refs.is_dir():
        return []

    found: list[tuple[Path, str, str, float]] = []
    seen: set[str] = set()

    def _add(p: Path, tier: str, weight: float) -> None:
        if not p.is_file() or p.suffix.lower() != ".md":
            return
        rel = _decode_fs_text(p.relative_to(root).as_posix())
        if rel in SKIP_FILES or rel in seen:
            return
        seen.add(rel)
        found.append((p, rel, tier, weight))

    # Tier p0: official practicum requirements & docs
    _add(refs / "practicum-requirements" / "README.md", "p0", TIER_WEIGHTS["p0"])
    official_dir = refs / "official-docs"
    if official_dir.is_dir():
        for p in sorted(official_dir.glob("*.md")):
            w = 1.10 if p.name == "README.md" else TIER_WEIGHTS["p0"]
            _add(p, "p0", w)

    # Tier p1: NWAFU course notes
    cn_readme = refs / "course-notes" / "README.md"
    _add(cn_readme, "p1", TIER_WEIGHTS["p1"])
    cn_dir = _resolve_fs_path(refs / "course-notes", "数据库原理与应用")
    if cn_dir.is_dir():
        for p in sorted(cn_dir.glob("*.md")):
            _add(p, "p1", TIER_WEIGHTS["p1"])

    # Tier p2: textbook 6th ed chapters
    tb_dir = refs / "textbook" / "chapters"
    if tb_dir.is_dir():
        for p in sorted(tb_dir.glob("*.md")):
            w = 0.55 if p.name == "00-front-matter.md" else TIER_WEIGHTS["p2"]
            _add(p, "p2", w)

    # Tier ops: operational references (opt-in via --include-ops or --tier ops)
    for dname in OPS_DIRS:
        odir = refs / dname
        if odir.is_dir():
            for p in sorted(odir.rglob("*.md")):
                _add(p, "ops", TIER_WEIGHTS["ops"])
    for fname in OPS_TOP_FILES:
        _add(refs / fname, "ops", TIER_WEIGHTS["ops"])

    return found


def build_manifest(sources: list[tuple[Path, str, str, float]]) -> dict[str, list[int]]:
    manifest: dict[str, list[int]] = {}
    for abs_path, rel, _tier, _w in sources:
        st = abs_path.stat()
        manifest[rel] = [st.st_mtime_ns, st.st_size]
    return manifest


def _split_long_unit(
    items: list[tuple[int, str]],
    max_chars: int = TARGET_MAX_CHARS,
) -> list[list[tuple[int, str]]]:
    """Split a list of (line_no, cleaned_text) into chunks <= ~max_chars."""
    chunks: list[list[tuple[int, str]]] = []
    cur: list[tuple[int, str]] = []
    cur_len = 0

    for lineno, text in items:
        tlen = len(text) + 1
        if cur and cur_len + tlen > max_chars:
            # Prefer breaking right after a blank line if we have enough chars.
            if cur_len >= TARGET_MIN_CHARS or not text:
                chunks.append(cur)
                cur = []
                cur_len = 0
            elif cur_len + tlen > max_chars + 160:
                chunks.append(cur)
                cur = []
                cur_len = 0
        if not text and not cur:
            continue
        cur.append((lineno, text))
        cur_len += tlen

    while cur and not cur[-1][1]:
        cur.pop()
    if cur:
        chunks.append(cur)
    return chunks


def _trim_blank_edges(items: list[tuple[int, str]]) -> list[tuple[int, str]]:
    start = 0
    end = len(items)
    while start < end and not items[start][1]:
        start += 1
    while end > start and not items[end - 1][1]:
        end -= 1
    return items[start:end]


def _format_page_range(pages: list[tuple[int, str | None]]) -> str | None:
    if not pages:
        return None
    book_pages = [bp for _pdf, bp in pages if bp is not None]
    if book_pages:
        uniq = list(dict.fromkeys(book_pages))
        if len(uniq) == 1:
            return f"p.{uniq[0]}"
        return f"p.{uniq[0]}-{uniq[-1]}"
    pdf_pages = list(dict.fromkeys(str(pdf) for pdf, _bp in pages))
    if len(pdf_pages) == 1:
        return f"PDF p.{pdf_pages[0]}"
    return f"PDF p.{pdf_pages[0]}-{pdf_pages[-1]}"


def _textbook_chapter_label(filename: str) -> str:
    stem = Path(filename).stem
    m = RE_CHAPTER.match(stem)
    if m:
        return f"Ch{int(m.group(1)):02d}"
    if stem.startswith("appendix"):
        return "附录"
    if stem.startswith("00-front"):
        return "前置"
    return stem


def _course_note_label(rel: str, meta: dict[str, str]) -> str:
    week = meta.get("week", "").strip()
    if not week:
        m = RE_WEEK.search(Path(rel).name)
        if m:
            week = m.group(1)
    if rel == "references/course-notes/README.md":
        return "课堂口径SSOT"
    if week:
        return f"课堂笔记 第{week}周"
    return "课堂笔记"


def format_citation(
    tier: str,
    rel: str,
    doc_title: str,
    heading: str,
    line_start: int,
    line_end: int,
    book_page: str | None,
    meta: dict[str, str],
) -> str:
    loc = f"({rel}#L{line_start}-L{line_end})"
    short_h = shorten_label(heading or doc_title, 38)
    # Remove redundant leading markdown numbering like "## " already stripped.
    if tier == "p0":
        if rel == "references/practicum-requirements/README.md":
            prefix = "实训规范"
        else:
            fname = Path(rel).name
            prefix = OFFICIAL_LABELS.get(fname, "官方文档")
            if fname == "practicum-videos.md" and heading:
                # Match standalone video IDs (e.g., "1.3 数据流程图绘制"), not ranges like "1.1–1.4".
                leaf_h = heading.split("/")[-1].strip()
                vm = re.match(r"^`?(\d+\.\d+)`?(?!\s*[–—\-~])\s+(.+)$", leaf_h)
                if vm:
                    prefix = f"官方视频 {vm.group(1)}"
                    cleaned = re.sub(r"[（(]\d+:\d+[)）]\s*$", "", vm.group(2)).strip()
                    short_h = shorten_label(cleaned or leaf_h, 30)
        return f"{prefix} · {short_h} {loc}" if short_h else f"{prefix} {loc}"

    if tier == "p1":
        prefix = _course_note_label(rel, meta)
        if rel == "references/course-notes/README.md" and "口径" in short_h:
            short_h = shorten_label(RE_SECTION_NUM.sub("", short_h), 26)
        return f"{prefix} · {short_h} {loc}" if short_h else f"{prefix} {loc}"

    if tier == "p2":
        chap = _textbook_chapter_label(rel)
        pg = f" {book_page}" if book_page else ""
        if heading and heading != doc_title and not heading.startswith("第") and len(heading) <= 24:
            return f"《数据库系统概论（第6版）》{chap}{pg} · {shorten_label(heading, 20)} {loc}"
        return f"《数据库系统概论（第6版）》{chap}{pg} {loc}"

    # ops tier
    parts = Path(rel).parts
    area = parts[1] if len(parts) >= 3 else Path(rel).stem
    return f"操作参考[{area}] · {short_h} {loc}" if short_h else f"操作参考[{area}] {loc}"


RE_NOTE_DATE = re.compile(r"(20\d{2}-\d{2}-\d{2})")


def infer_source_metadata(tier: str, rel: str, meta: dict[str, str]) -> dict[str, str]:
    """Infer authority metadata fields for conflict resolution and citations."""
    authority_tier = AUTHORITY_TIER_LABELS.get(tier, tier)
    if tier == "p0":
        if rel == "references/practicum-requirements/README.md":
            source_type = "practicum_requirement"
            scope = "course_deliverables_and_rubric"
            updated_or_edition = meta.get("updated") or meta.get("date") or "2026秋"
        elif Path(rel).name == "practicum-videos.md":
            source_type = "official_video"
            scope = "practicum_modeling_and_workflow"
            updated_or_edition = meta.get("updated") or meta.get("date") or "2026秋"
        elif Path(rel).name == "practicum-briefing.md":
            source_type = "official_briefing"
            scope = "course_rules_and_assessment"
            updated_or_edition = meta.get("updated") or meta.get("date") or "2026秋"
        elif Path(rel).name == "oracle-import-export.md":
            source_type = "official_doc"
            scope = "oracle_19c_exp_imp"
            updated_or_edition = meta.get("updated") or meta.get("date") or "Oracle 19c"
        else:
            source_type = "official_doc"
            scope = "practicum_design_guide"
            updated_or_edition = meta.get("updated") or meta.get("date") or "2026秋"
    elif tier == "p1":
        if rel == "references/course-notes/README.md":
            source_type = "course_note_ssot"
            scope = "oracle_19c_syntax_and_classroom_rules"
            updated_or_edition = meta.get("updated") or meta.get("date") or "2026秋 (第1–11周)"
        else:
            source_type = "course_note"
            scope = "classroom_theory_and_oracle_19c"
            m_date = RE_NOTE_DATE.search(Path(rel).name)
            updated_or_edition = meta.get("date") or (m_date.group(1) if m_date else "2026秋")
    elif tier == "p2":
        source_type = "textbook"
        scope = "database_theory"
        updated_or_edition = "第6版"
    else:
        source_type = "ops_reference"
        scope = "tool_usage_and_workflow"
        updated_or_edition = meta.get("updated") or meta.get("date") or "repo-current"

    return {
        "source_type": source_type,
        "authority_tier": authority_tier,
        "scope": scope,
        "updated_or_edition": updated_or_edition,
    }


def _make_chunk_record(
    chunk_id: str,
    tier: str,
    base_weight: float,
    rel: str,
    doc_title: str,
    heading: str,
    items: list[tuple[int, str]],
    pages: list[tuple[int, str | None]],
    meta: dict[str, str],
) -> dict[str, Any] | None:
    trimmed = _trim_blank_edges(items)
    if not trimmed:
        return None
    body_lines = [t for _ln, t in trimmed if t]
    body = "\n".join(body_lines).strip()
    if len(body) < 12:
        return None
    line_start = trimmed[0][0]
    line_end = trimmed[-1][0]
    book_page = _format_page_range(pages) if tier == "p2" else None
    weight = base_weight
    if rel == "references/course-notes/README.md" and (
        "三" in heading or "oracle" in heading.lower() or "口径" in heading or "排错" in heading
    ):
        weight = 1.32
    citation = format_citation(
        tier=tier,
        rel=rel,
        doc_title=doc_title,
        heading=heading,
        line_start=line_start,
        line_end=line_end,
        book_page=book_page,
        meta=meta,
    )
    auth_meta = infer_source_metadata(tier, rel, meta)
    return {
        "id": chunk_id,
        "tier": tier,
        "source_type": auth_meta["source_type"],
        "authority_tier": auth_meta["authority_tier"],
        "scope": auth_meta["scope"],
        "updated_or_edition": auth_meta["updated_or_edition"],
        "w": round(weight, 3),
        "path": rel,
        "title": doc_title,
        "heading": heading,
        "ls": line_start,
        "le": line_end,
        "page": book_page,
        "cite": citation,
        "text": body,
    }


def chunk_standard_markdown(
    lines: list[str],
    rel: str,
    tier: str,
    base_weight: float,
    counter: dict[str, int],
) -> list[dict[str, Any]]:
    meta, body_start = parse_frontmatter(lines)
    doc_title = Path(rel).stem
    h2 = ""
    h3 = ""
    in_fence = False
    sections: list[tuple[str, list[tuple[int, str]]]] = []
    cur_heading = ""
    cur_items: list[tuple[int, str]] = []

    def _flush() -> None:
        nonlocal cur_items
        if cur_items:
            sections.append((cur_heading, cur_items))
            cur_items = []

    for idx in range(body_start, len(lines)):
        raw = lines[idx]
        lineno = idx + 1
        if RE_FENCE.match(raw):
            in_fence = not in_fence
            cur_items.append((lineno, ""))
            continue
        if not in_fence:
            hm = RE_HEADING.match(raw.strip())
            if hm:
                level = len(hm.group(1))
                htext = clean_heading_text(hm.group(2))
                if level == 1:
                    if doc_title == Path(rel).stem:
                        doc_title = htext
                    continue
                if level == 2:
                    _flush()
                    h2 = htext
                    h3 = ""
                    cur_heading = h2
                    cur_items.append((lineno, htext))
                    continue
                if level == 3:
                    _flush()
                    h3 = htext
                    cur_heading = f"{h2} / {h3}" if h2 and len(h2) <= 18 and len(h3) <= 22 else h3
                    cur_items.append((lineno, htext))
                    continue
        cleaned = strip_markdown_noise(raw, is_textbook=False)
        if not cleaned and in_fence:
            continue
        cur_items.append((lineno, cleaned))

    _flush()

    chunks: list[dict[str, Any]] = []
    # Merge tiny consecutive sections under the same h2 when appropriate.
    merged: list[tuple[str, list[tuple[int, str]]]] = []
    for head, items in sections:
        trimmed = _trim_blank_edges(items)
        if not trimmed:
            continue
        body_len = sum(len(t) for _ln, t in trimmed if t)
        if (
            merged
            and body_len < 120
            and sum(len(t) for _ln, t in merged[-1][1] if t) + body_len <= TARGET_MAX_CHARS
            and "/" not in head
            and not head.startswith("1.")
        ):
            prev_head, prev_items = merged[-1]
            if not prev_head:
                merged[-1] = (head, prev_items + trimmed)
                continue
        merged.append((head, trimmed))

    for head, items in merged:
        sub_units = _split_long_unit(items, max_chars=TARGET_MAX_CHARS)
        for sub in sub_units:
            counter[tier] += 1
            cid = f"{tier}-{counter[tier]:04d}"
            rec = _make_chunk_record(
                chunk_id=cid,
                tier=tier,
                base_weight=base_weight,
                rel=rel,
                doc_title=doc_title,
                heading=head or doc_title,
                items=sub,
                pages=[],
                meta=meta,
            )
            if rec:
                chunks.append(rec)
    return chunks


def chunk_textbook_markdown(
    lines: list[str],
    rel: str,
    base_weight: float,
    counter: dict[str, int],
) -> list[dict[str, Any]]:
    doc_title = Path(rel).stem
    cur_heading = ""
    h2 = ""
    h3 = ""
    cur_page: tuple[int, str | None] | None = None
    in_fence = False

    units: list[tuple[str, list[tuple[int, str]], list[tuple[int, str | None]]]] = []
    cur_items: list[tuple[int, str]] = []
    cur_pages: list[tuple[int, str | None]] = []

    def _flush() -> None:
        nonlocal cur_items, cur_pages
        trimmed = _trim_blank_edges(cur_items)
        if trimmed:
            units.append((cur_heading or doc_title, trimmed, list(cur_pages)))
        cur_items = []
        cur_pages = []

    for idx, raw in enumerate(lines):
        lineno = idx + 1
        pm = RE_PAGE_MARKER.search(raw)
        if pm:
            # New textbook page boundary: flush if accumulated enough text.
            if sum(len(t) for _ln, t in cur_items if t) >= 180:
                _flush()
            cur_page = (int(pm.group(1)), pm.group(2))
            if cur_items:
                cur_pages.append(cur_page)
            continue

        if RE_FENCE.match(raw):
            in_fence = not in_fence
            continue

        if not in_fence:
            hm = RE_HEADING.match(raw.strip())
            if hm:
                level = len(hm.group(1))
                htext = clean_heading_text(hm.group(2))
                if level == 1:
                    if doc_title == Path(rel).stem:
                        doc_title = htext
                    continue
                if level in (2, 3):
                    if sum(len(t) for _ln, t in cur_items if t) >= 140:
                        _flush()
                    if level == 2:
                        h2 = htext
                        h3 = ""
                        cur_heading = h2
                    else:
                        h3 = htext
                        cur_heading = h3 if len(h3) <= 28 else shorten_label(h3, 28)
                    if cur_page:
                        cur_pages.append(cur_page)
                    cur_items.append((lineno, htext))
                    continue

        cleaned = strip_markdown_noise(raw, is_textbook=True)
        if not cleaned:
            if cur_items:
                cur_items.append((lineno, ""))
            continue
        if cur_page and (not cur_pages or cur_pages[-1] != cur_page):
            cur_pages.append(cur_page)
        cur_items.append((lineno, cleaned))

    _flush()

    chunks: list[dict[str, Any]] = []
    # Merge consecutive tiny page units so chunks stay dense (~300-900 chars).
    merged: list[tuple[str, list[tuple[int, str]], list[tuple[int, str | None]]]] = []
    for head, items, pages in units:
        blen = sum(len(t) for _ln, t in items if t)
        if merged:
            prev_head, prev_items, prev_pages = merged[-1]
            plen = sum(len(t) for _ln, t in prev_items if t)
            if plen < 220 and plen + blen <= TARGET_MAX_CHARS:
                merged[-1] = (prev_head if prev_head != doc_title else head, prev_items + items, prev_pages + pages)
                continue
        merged.append((head, items, pages))

    for head, items, pages in merged:
        sub_units = _split_long_unit(items, max_chars=TARGET_MAX_CHARS)
        for sub in sub_units:
            counter["p2"] += 1
            cid = f"p2-{counter['p2']:04d}"
            rec = _make_chunk_record(
                chunk_id=cid,
                tier="p2",
                base_weight=base_weight,
                rel=rel,
                doc_title=doc_title,
                heading=head,
                items=sub,
                pages=pages,
                meta={},
            )
            if rec:
                chunks.append(rec)
    return chunks


def build_index(root: Path, index_path: Path) -> dict[str, Any]:
    t0 = time.perf_counter()
    sources = discover_sources(root)
    manifest = build_manifest(sources)

    chunks: list[dict[str, Any]] = []
    counter: dict[str, int] = defaultdict(int)
    tier_files: dict[str, int] = defaultdict(int)
    tier_chunks: dict[str, int] = defaultdict(int)

    for abs_path, rel, tier, weight in sources:
        tier_files[tier] += 1
        try:
            text = abs_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        lines = text.splitlines()
        if tier == "p2":
            file_chunks = chunk_textbook_markdown(lines, rel, weight, counter)
        else:
            file_chunks = chunk_standard_markdown(lines, rel, tier, weight, counter)
        chunks.extend(file_chunks)
        tier_chunks[tier] += len(file_chunks)

    # Build inverted index: term -> flat list [doc_idx, tf, doc_idx, tf, ...]
    inv: dict[str, list[int]] = defaultdict(list)
    doc_lens: list[int] = []
    head_tokens_list: list[list[str]] = []

    for doc_idx, ch in enumerate(chunks):
        body_toks = tokenize(ch["text"], include_unigrams=True)
        head_toks = tokenize(f"{ch['title']} {ch['heading']}", include_unigrams=True)
        # Store compact deduped heading terms (excluding single-char CJK noise) only for scoring speed.
        head_tokens_list.append(list(dict.fromkeys(head_toks)))
        counts = Counter(body_toks)
        # Mild heading term inclusion in TF (+1) so BM25 captures heading terms too.
        for ht in set(head_toks):
            if not ht.startswith("c:"):
                counts[ht] += 1
        doc_len = sum(counts.values())
        doc_lens.append(doc_len)
        for term, tf in counts.items():
            inv[term].append(doc_idx)
            inv[term].append(tf)

    avgdl = (sum(doc_lens) / len(doc_lens)) if doc_lens else 1.0
    build_ms = round((time.perf_counter() - t0) * 1000.0, 2)

    data = {
        "schema": SCHEMA_VERSION,
        "root": _decode_fs_text(str(root)),
        "built_at": round(time.time(), 2),
        "build_ms": build_ms,
        "manifest": manifest,
        "stats": {
            "total_files": len(sources),
            "total_chunks": len(chunks),
            "unique_terms": len(inv),
            "tier_files": dict(tier_files),
            "tier_chunks": dict(tier_chunks),
            "avgdl": round(avgdl, 2),
            "build_ms": build_ms,
        },
        "chunks": chunks,
        "dl": doc_lens,
        "ht": head_tokens_list,
        "inv": dict(inv),
    }

    index_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".kb-index-", suffix=".tmp", dir=str(index_path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, separators=(",", ":"))
        os.replace(tmp_name, index_path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise

    return data


def load_or_build_index(root: Path, index_path: Path, rebuild: bool = False) -> tuple[dict[str, Any], bool]:
    """Return (index_data, cache_hit)."""
    if not rebuild and index_path.is_file():
        try:
            t0 = time.perf_counter()
            data = json.loads(index_path.read_text(encoding="utf-8"))
            if data.get("schema") == SCHEMA_VERSION and data.get("root") == _decode_fs_text(str(root)):
                current_manifest = build_manifest(discover_sources(root))
                if data.get("manifest") == current_manifest:
                    data["_load_ms"] = round((time.perf_counter() - t0) * 1000.0, 2)
                    return data, True
        except (OSError, json.JSONDecodeError, KeyError):
            pass
    data = build_index(root, index_path)
    data["_load_ms"] = data["build_ms"]
    return data, False


def expand_query_clauses(query: str) -> tuple[list[str], list[str], dict[str, float]]:
    """Return (exact_clauses, primary_terms, weighted_term_map)."""
    norm_q = normalize_text(query).strip()
    raw_clauses = [c.strip() for c in re.split(r"[\s,，;；、/|]+", norm_q) if c.strip()]
    exact_clauses = [c.lower() for c in raw_clauses if len(c) >= 2]

    term_weights: dict[str, float] = {}
    primary_terms: list[str] = []

    for tok in tokenize(norm_q, include_unigrams=True):
        w = term_kind_weight(tok)
        if tok not in term_weights:
            term_weights[tok] = w
            if not tok.startswith("c:"):
                primary_terms.append(tok)
        else:
            term_weights[tok] = min(term_weights[tok] + w * 0.25, w * 1.5)

    # Light domain synonym expansion (lower weight than original query terms).
    for tok in list(primary_terms):
        for syn in TECH_SYNONYMS.get(tok, ()):
            for st in tokenize(syn, include_unigrams=False):
                if st not in term_weights:
                    term_weights[st] = 0.55

    low_q = norm_q.lower()
    for phrase, syns in PHRASE_SYNONYMS.items():
        if phrase in low_q:
            for syn in syns:
                for st in tokenize(syn, include_unigrams=False):
                    if st not in term_weights:
                        term_weights[st] = 0.55

    return exact_clauses, primary_terms, term_weights


def _snippet_score(window: str, clauses: list[str], primary_terms: list[str]) -> float:
    low = normalize_text(window).lower()
    score = 0.0
    for c in clauses:
        if c in low:
            score += 4.0 + min(len(c), 8) * 0.3
    for t in primary_terms:
        if t in low:
            score += 1.5
    return score


def extract_snippet(
    text: str,
    clauses: list[str],
    primary_terms: list[str],
    max_chars: int = DEFAULT_MAX_CHARS,
) -> str:
    """Return a tightly trimmed snippet <= max_chars centered on best query matches."""
    compact_lines = [RE_MULTISPACE.sub(" ", ln).strip() for ln in text.splitlines() if ln.strip()]
    flat = "\n".join(compact_lines)
    if max_chars <= 0:
        return ""
    if len(flat) <= max_chars:
        return flat
    if max_chars <= 12:
        return flat[:max_chars]

    # Score candidate start offsets (line boundaries + match anchors).
    norm_flat = normalize_text(flat).lower()
    candidates: set[int] = {0}
    pos = 0
    for ln in compact_lines:
        candidates.add(pos)
        pos += len(ln) + 1
    for needle in clauses + primary_terms:
        if len(needle) < 2:
            continue
        start = 0
        hits = 0
        while hits < 4:
            idx = norm_flat.find(needle, start)
            if idx < 0:
                break
            candidates.add(max(0, idx - max_chars // 4))
            candidates.add(max(0, idx - 24))
            start = idx + len(needle)
            hits += 1

    best_start = 0
    best_score = -1.0
    budget_core = max_chars - 2  # reserve up to 2 chars for leading/trailing ellipsis
    for st in sorted(candidates):
        if st >= len(flat):
            continue
        win = flat[st : st + budget_core]
        sc = _snippet_score(win, clauses, primary_terms)
        # Prefer starting slightly earlier / at line start on tie.
        if st == 0 or flat[st - 1] == "\n":
            sc += 0.25
        if sc > best_score:
            best_score = sc
            best_start = st

    end = min(len(flat), best_start + max_chars)
    prefix = "…" if best_start > 0 else ""
    suffix = "…" if end < len(flat) else ""
    avail = max_chars - len(prefix) - len(suffix)
    if best_start + avail < len(flat):
        suffix = "…"
        avail = max_chars - len(prefix) - len(suffix)
    if avail <= 0:
        return flat[:max_chars]

    segment = flat[best_start : best_start + avail]
    if prefix:
        segment = segment.lstrip(" \t\r\n·•—-")
    # Snap trailing end cleanly if we're truncating.
    if suffix:
        cut_candidates = [segment.rfind("\n"), segment.rfind("。"), segment.rfind("；"), segment.rfind(" ")]
        best_cut = max(cut_candidates)
        if best_cut >= int(avail * 0.65):
            segment = segment[:best_cut].rstrip()
    result = f"{prefix}{segment}{suffix}"
    if len(result) > max_chars:
        result = result[: max_chars - 1].rstrip() + "…"
    return result


def search(
    data: dict[str, Any],
    query: str,
    *,
    tier: str = "all",
    include_ops: bool = False,
    top: int = DEFAULT_TOP,
    max_chars: int = DEFAULT_MAX_CHARS,
) -> list[dict[str, Any]]:
    allowed_tiers = set(TIER_ALIASES.get(tier.lower(), TIER_ALIASES["all"]))
    if include_ops and tier.lower() == "all":
        allowed_tiers.add("ops")

    chunks: list[dict[str, Any]] = data["chunks"]
    inv: dict[str, list[int]] = data["inv"]
    dl: list[int] = data["dl"]
    ht: list[list[str]] = data["ht"]
    avgdl = float(data["stats"]["avgdl"] or 1.0)
    n_docs = len(chunks)
    if n_docs == 0:
        return []

    exact_clauses, primary_terms, term_weights = expand_query_clauses(query)
    if not term_weights and not exact_clauses:
        return []

    k1 = 1.2
    b = 0.45
    scores: dict[int, float] = defaultdict(float)

    for term, qw in term_weights.items():
        postings = inv.get(term)
        if not postings:
            continue
        df = len(postings) // 2
        idf = math.log((n_docs - df + 0.5) / (df + 0.5) + 1.0)
        for i in range(0, len(postings), 2):
            doc_idx = postings[i]
            if chunks[doc_idx]["tier"] not in allowed_tiers:
                continue
            tf = postings[i + 1]
            denom = tf + k1 * (1.0 - b + b * (dl[doc_idx] / avgdl))
            scores[doc_idx] += qw * idf * ((tf * (k1 + 1.0)) / denom)

    # Secondary boosts: heading match, exact phrase match, full-query coverage, tier authority.
    norm_clauses = [normalize_text(c).lower() for c in exact_clauses]
    ranked: list[tuple[float, int]] = []
    for doc_idx, base_score in scores.items():
        ch = chunks[doc_idx]
        low_text = normalize_text(ch["text"]).lower()
        low_head = normalize_text(f"{ch['title']} {ch['heading']}").lower()
        head_set = set(ht[doc_idx])

        boost = 1.0
        # Exact clause presence boost.
        clause_hits = 0
        for c in norm_clauses:
            if c in low_head:
                clause_hits += 1
                boost += 0.35
            elif c in low_text:
                clause_hits += 1
                boost += 0.22
        if norm_clauses:
            coverage = clause_hits / len(norm_clauses)
            boost += coverage * 0.40

        # Heading token match boost for primary terms.
        if primary_terms:
            ht_hits = sum(1 for t in primary_terms if t in head_set)
            boost += (ht_hits / len(primary_terms)) * 0.28

        # Compact phrase bonus when multi-word query appears contiguously or close.
        final_score = base_score * boost * float(ch["w"])
        ranked.append((final_score, doc_idx))

    ranked.sort(key=lambda item: item[0], reverse=True)

    # Gentle per-file diversity: keep best 2 chunks from same file full score, then 0.88x.
    selected: list[tuple[float, int]] = []
    file_counts: dict[str, int] = defaultdict(int)
    reranked: list[tuple[float, int]] = []
    for sc, idx in ranked[: max(top * 8, 40)]:
        p = chunks[idx]["path"]
        cnt = file_counts[p]
        adj = sc if cnt < 2 else sc * (0.88 ** (cnt - 1))
        file_counts[p] = cnt + 1
        reranked.append((adj, idx))
    reranked.sort(key=lambda item: item[0], reverse=True)
    selected = reranked[:top]

    results: list[dict[str, Any]] = []
    for sc, idx in selected:
        ch = chunks[idx]
        snippet = extract_snippet(ch["text"], exact_clauses, primary_terms, max_chars=max_chars)
        results.append(
            {
                "chunk_id": ch["id"],
                "tier": ch["tier"],
                "source_type": ch.get("source_type", ""),
                "authority_tier": ch.get("authority_tier", AUTHORITY_TIER_LABELS.get(ch["tier"], ch["tier"])),
                "scope": ch.get("scope", ""),
                "updated_or_edition": ch.get("updated_or_edition", ""),
                "score": round(sc, 2),
                "title": ch["title"],
                "heading": ch["heading"],
                "source_path": ch["path"],
                "line_start": ch["ls"],
                "line_end": ch["le"],
                "lines": f"L{ch['ls']}-L{ch['le']}",
                "book_page": ch["page"],
                "citation": ch["cite"],
                "snippet": snippet,
            }
        )
    return results


def expand_chunk(data: dict[str, Any], root: Path, chunk_id: str, max_chars: int = 2500) -> dict[str, Any] | None:
    target = None
    for ch in data["chunks"]:
        if ch["id"] == chunk_id:
            target = ch
            break
    if not target:
        return None
    full_path = _resolve_fs_path(root, target["path"])
    raw_excerpt = ""
    if full_path.is_file():
        lines = full_path.read_text(encoding="utf-8", errors="replace").splitlines()
        raw_excerpt = "\n".join(lines[target["ls"] - 1 : target["le"]])
    else:
        raw_excerpt = target["text"]
    truncated = False
    if max_chars > 0 and len(raw_excerpt) > max_chars:
        raw_excerpt = raw_excerpt[: max_chars - 1].rstrip() + "…"
        truncated = True
    return {
        "chunk_id": target["id"],
        "tier": target["tier"],
        "source_type": target.get("source_type", ""),
        "authority_tier": target.get("authority_tier", AUTHORITY_TIER_LABELS.get(target["tier"], target["tier"])),
        "scope": target.get("scope", ""),
        "updated_or_edition": target.get("updated_or_edition", ""),
        "title": target["title"],
        "heading": target["heading"],
        "source_path": target["path"],
        "line_start": target["ls"],
        "line_end": target["le"],
        "lines": f"L{target['ls']}-L{target['le']}",
        "book_page": target["page"],
        "citation": target["cite"],
        "truncated": truncated,
        "content": raw_excerpt,
    }


def read_line_range(root: Path, spec: str, max_chars: int = 3000) -> dict[str, Any]:
    m = RE_READ_SPEC.match(spec.strip())
    if not m:
        raise ValueError(f"Invalid --read spec '{spec}'. Expected <relpath:Lstart-Lend>.")
    rel_raw = m.group(1).replace("\\", "/")
    while rel_raw.startswith("./"):
        rel_raw = rel_raw[2:]
    lstart = int(m.group(2))
    lend = int(m.group(3)) if m.group(3) else lstart
    if lstart < 1 or lend < lstart:
        raise ValueError(f"Invalid line range L{lstart}-L{lend}.")
    target = _resolve_fs_path(root, rel_raw).resolve()
    try:
        rel_safe = _decode_fs_text(target.relative_to(root).as_posix())
    except ValueError as exc:
        raise ValueError(f"Refusing to read outside repo root: {rel_raw}") from exc
    if not target.is_file():
        raise FileNotFoundError(f"File not found: {rel_safe}")
    lines = target.read_text(encoding="utf-8", errors="replace").splitlines()
    lend = min(lend, len(lines))
    content = "\n".join(f"{i}: {lines[i - 1]}" for i in range(lstart, lend + 1))
    truncated = False
    if max_chars > 0 and len(content) > max_chars:
        content = content[: max_chars - 1].rstrip() + "…"
        truncated = True
    return {
        "source_path": rel_safe,
        "line_start": lstart,
        "line_end": lend,
        "lines": f"L{lstart}-L{lend}",
        "citation": f"{rel_safe}#L{lstart}-L{lend}",
        "truncated": truncated,
        "content": content,
    }


def print_results_text(query: str, results: list[dict[str, Any]], max_chars: int) -> None:
    if not results:
        print(f"No matches for: {query}")
        print(f"提示: {AUTHORITY_NOTICE}")
        return
    print(f"Query: {query} | hits={len(results)} | max_chars={max_chars}")
    for idx, hit in enumerate(results, 1):
        print(
            f"[{idx}] {hit['tier']} ({hit.get('authority_tier', '')}) · "
            f"type={hit.get('source_type', '')} · ver={hit.get('updated_or_edition', '')} · "
            f"score={hit['score']} · chunk={hit['chunk_id']}"
        )
        print(f"    引用: {hit['citation']}")
        snip = hit["snippet"].replace("\n", "\n          ")
        print(f"    摘录: {snip}")
    print(f"提示: {AUTHORITY_NOTICE}")


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Low-context BM25 knowledge search & citation engine for nwafu-db-practicum.",
        epilog=AUTHORITY_NOTICE,
    )
    parser.add_argument("query", nargs="?", help="Search query (Chinese/English/SQL).")
    parser.add_argument(
        "--tier",
        default="all",
        choices=sorted(TIER_ALIASES.keys()),
        help="Knowledge tier filter (default: all = p0+p1+p2; add --include-ops for ops).",
    )
    parser.add_argument(
        "--top",
        "--top-k",
        dest="top",
        type=int,
        default=DEFAULT_TOP,
        help=f"Max results (default: {DEFAULT_TOP}).",
    )
    parser.add_argument(
        "--max-chars",
        type=int,
        default=DEFAULT_MAX_CHARS,
        help=f"Strict max snippet characters per hit (default: {DEFAULT_MAX_CHARS}).",
    )
    parser.add_argument("--include-ops", action="store_true", help="Include operational references (tier ops).")
    parser.add_argument("--expand", metavar="CHUNK_ID", help="Print exact raw lines for one chunk ID.")
    parser.add_argument("--read", metavar="SPEC", help="Read exact line range <relpath:Lstart-Lend>.")
    parser.add_argument("--stats", action="store_true", help="Print index stats per tier.")
    parser.add_argument("--rebuild", action="store_true", help="Force rebuilding the cached index.")
    parser.add_argument("--json", action="store_true", help="Emit structured JSON output.")
    parser.add_argument("--root", help="Override skill repo root (default: auto-detect or NWAFU_KB_ROOT).")
    parser.add_argument("--index", help="Override index JSON path (default: ~/.nwafu-db-practicum/kb-index.json).")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    for _stream in (sys.stdout, sys.stderr):
        if hasattr(_stream, "reconfigure"):
            try:
                _stream.reconfigure(encoding="utf-8", errors="replace")
            except (AttributeError, OSError, ValueError):
                pass
    args = parse_args(argv)
    if args.query:
        args.query = _decode_fs_text(args.query)
    if args.read:
        args.read = _decode_fs_text(args.read)
    root = resolve_root(args.root)
    index_path = resolve_index_path(args.index)

    if args.read:
        try:
            payload = read_line_range(root, args.read, max_chars=max(args.max_chars, 3000) if args.max_chars == DEFAULT_MAX_CHARS else args.max_chars)
        except (ValueError, FileNotFoundError) as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            return 2
        if args.json:
            print(json.dumps(payload, ensure_ascii=False, indent=2))
        else:
            print(f"引用: {payload['citation']}")
            print(payload["content"])
        return 0

    data, cache_hit = load_or_build_index(root, index_path, rebuild=args.rebuild)

    if args.stats:
        st = dict(data["stats"])
        st["cache_hit"] = cache_hit
        st["load_ms"] = data.get("_load_ms", st.get("build_ms"))
        st["index_path"] = str(index_path)
        if args.json:
            print(json.dumps(st, ensure_ascii=False, indent=2))
        else:
            print(
                f"KB Index: files={st['total_files']} chunks={st['total_chunks']} "
                f"terms={st['unique_terms']} avgdl={st['avgdl']}"
            )
            print(
                f"Tiers: p0={st['tier_files'].get('p0', 0)}f/{st['tier_chunks'].get('p0', 0)}c | "
                f"p1={st['tier_files'].get('p1', 0)}f/{st['tier_chunks'].get('p1', 0)}c | "
                f"p2={st['tier_files'].get('p2', 0)}f/{st['tier_chunks'].get('p2', 0)}c | "
                f"ops={st['tier_files'].get('ops', 0)}f/{st['tier_chunks'].get('ops', 0)}c"
            )
            mode = "CACHE_HIT" if cache_hit else "REBUILT"
            print(f"Status: {mode} | build_ms={st['build_ms']} | load_ms={st['load_ms']} | path={index_path}")
        return 0

    if args.expand:
        max_exp = 2500 if args.max_chars == DEFAULT_MAX_CHARS else args.max_chars
        payload = expand_chunk(data, root, args.expand, max_chars=max_exp)
        if not payload:
            print(f"ERROR: Chunk not found: {args.expand}", file=sys.stderr)
            return 1
        if args.json:
            print(json.dumps(payload, ensure_ascii=False, indent=2))
        else:
            print(f"chunk={payload['chunk_id']} ({payload['tier']})")
            print(f"引用: {payload['citation']}")
            print("---")
            print(payload["content"])
        return 0

    if not args.query:
        print("ERROR: Provide a search query, or use --stats / --expand / --read.", file=sys.stderr)
        return 2

    hits = search(
        data,
        args.query,
        tier=args.tier,
        include_ops=args.include_ops,
        top=max(1, args.top),
        max_chars=max(1, args.max_chars),
    )
    if args.json:
        print(
            json.dumps(
                {
                    "query": args.query,
                    "tier": args.tier,
                    "include_ops": args.include_ops,
                    "max_chars": args.max_chars,
                    "cache_hit": cache_hit,
                    "notice": AUTHORITY_NOTICE,
                    "hits": hits,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    else:
        print_results_text(args.query, hits, args.max_chars)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
