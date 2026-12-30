#!/usr/bin/env python3
"""Zero-dependency Python client for Chaoxing (超星学习通) read-only workflows.

Live-calibrated against NWAFU Chaoxing (mooc2-ans / mooc1 / mobilelearn /
passport2) with upstream baseline from https://github.com/LIXIYAN01/chaoxing-api
(MIT License):
- Managed-browser CDP cookie reuse (recommended for SSO/QR/CAPTCHA safety)
- HTTPS-first requests so Chrome `Secure` cookies are sent reliably
- Full mooc2-ans dynamic token propagation (`enc`, `enc2`, `stuenc`, `workEnc`,
  `examEnc`, `openc`, `t`, `cpi`, `userId`, `cfid`, `bbsid`)
- Read-only parsers for courses (with teacher/class disambiguation), notices,
  chapters/task-points, materials (with subfolder traversal & UTF-8 download),
  homeworks & subjective/objective detail, exams, mobilelearn activities
  (attendance/sign-in history & AI实践), and AI workbench
- Pure Python 3.10+ standard library (zero pip dependencies)
"""

from __future__ import annotations

import base64
import datetime
import html as html_lib
import http.cookiejar
import json
import mimetypes
import os
import re
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from dataclasses import asdict, dataclass, field
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

from cdp_cookies import (
    DEFAULT_COOKIES_PATH,
    dump_cookiejar,
    extract_cookies_from_cdp,
    load_cookies_json,
    populate_cookiejar,
    resolve_cdp_url,
    save_cookies_json,
)

AES_KEY = b"u2oh6Vu^HWe4_AES"
DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/126.0.0.0 Safari/537.36"
)
CHAOXING_LOGIN_INDICATORS = (
    "passport2.chaoxing.com/login",
    "passport2.chaoxing.com/mlogin",
)

# Live-verified activeType codes from mobilelearn.chaoxing.com/page/active/stuActiveList
ACTIVE_TYPE_LABELS: dict[int, str] = {
    2: "签到",
    4: "抢答",
    5: "主题讨论",
    11: "选人",
    14: "问卷",
    17: "直播",
    19: "作业",
    23: "评分",
    35: "分组/个人任务",
    42: "随堂练习",
    43: "投票",
    45: "通知",
    46: "群聊",
    47: "计时器",
    48: "课程章节",
    49: "白板",
    50: "主题讨论",
    51: "同步课堂",
    56: "泛雅课堂",
    57: "PPT文档",
    58: "教案",
    60: "教案",
    61: "WORD文档",
    62: "PDF文档",
    63: "阅读任务",
    68: "互动练习",
    74: "签退",
    75: "思政资源库",
    77: "AI实践",
    80: "抽签",
    82: "分组讨论",
}


class ChaoxingError(RuntimeError):
    """Base error for Chaoxing client operations."""


class ChaoxingAuthError(ChaoxingError):
    """Raised when the Chaoxing session is missing or expired."""


@dataclass
class Course:
    course_id: str
    class_id: str
    name: str
    url: str
    teacher: str = ""
    class_name: str = ""


@dataclass
class HomeworkItem:
    name: str
    status: str
    is_done: bool
    deadline: str = ""
    work_id: str = ""
    answer_id: str = ""
    enc: str = ""
    detail_url: str = ""


@dataclass
class QuestionItem:
    index: int
    qtype: str
    title: str
    options: list[str] = field(default_factory=list)
    student_answer: str = ""
    correct_answer: str = ""
    correct_answer_full: str = ""
    score: str = ""
    mark: str = ""
    explanation: str = ""


@dataclass
class AttachmentItem:
    name: str
    url: str = ""
    object_id: str = ""
    source: str = ""
    size: int | None = None


@dataclass
class MaterialItem:
    name: str
    item_type: str
    is_folder: bool
    data_id: str
    object_id: str = ""
    size: str = ""
    creator: str = ""
    created_at: str = ""
    download_url: str = ""


@dataclass
class ChapterItem:
    chapter_id: str
    number: str
    title: str
    level: int
    status: str = ""


@dataclass
class ExamItem:
    name: str
    status: str
    is_done: bool
    exam_id: str = ""
    answer_id: str = ""
    detail_url: str = ""
    onclick: str = ""


@dataclass
class ActivityItem:
    active_id: str
    active_type: int
    type_label: str
    name: str
    status: int
    status_label: str
    user_status: int | None = None
    start_time: str = ""
    url: str = ""


class _PlainTextExtractor(HTMLParser):
    """Strip HTML tags cleanly while preserving paragraph/line breaks."""

    _SKIP_TAGS = {"script", "style", "noscript", "svg"}
    _BLOCK_TAGS = {
        "p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6",
        "section", "article", "blockquote", "pre", "hr", "dd", "dt",
    }

    def __init__(self) -> None:
        super().__init__()
        self._skip_depth = 0
        self._parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        if t in self._SKIP_TAGS:
            self._skip_depth += 1
        elif self._skip_depth == 0 and t in self._BLOCK_TAGS:
            self._parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in self._SKIP_TAGS and self._skip_depth > 0:
            self._skip_depth -= 1
        elif self._skip_depth == 0 and t in self._BLOCK_TAGS:
            self._parts.append("\n")

    def handle_data(self, data: str) -> None:
        if self._skip_depth == 0 and data:
            self._parts.append(data)

    def get_text(self) -> str:
        raw = html_lib.unescape("".join(self._parts))
        lines = [re.sub(r"[ \t\xa0]+", " ", line).strip() for line in raw.splitlines()]
        cleaned: list[str] = []
        for line in lines:
            if line:
                cleaned.append(line)
            elif cleaned and cleaned[-1] != "":
                cleaned.append("")
        return "\n".join(cleaned).strip()


def html_to_text(fragment: str) -> str:
    """Convert an HTML fragment into readable UTF-8 plain text."""
    parser = _PlainTextExtractor()
    parser.feed(fragment)
    parser.close()
    return parser.get_text()


def upgrade_chaoxing_https(url: str) -> str:
    """Upgrade http://*.chaoxing.com URLs to https:// so Secure cookies work."""
    if not url:
        return url
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme == "http" and (parsed.hostname or "").endswith("chaoxing.com"):
        return urllib.parse.urlunparse(parsed._replace(scheme="https"))
    return url


def _fix_header_filename(raw_name: str) -> str:
    """Fix UTF-8 bytes mis-decoded as latin-1 in Content-Disposition headers."""
    try:
        fixed = raw_name.encode("latin-1").decode("utf-8")
        if fixed:
            return fixed
    except (UnicodeEncodeError, UnicodeDecodeError):
        pass
    return raw_name


def _format_epoch_ms(ms: Any) -> str:
    try:
        val = int(ms)
        if val <= 0:
            return ""
        dt = datetime.datetime.fromtimestamp(val / 1000.0)
        return dt.strftime("%Y-%m-%d %H:%M")
    except (TypeError, ValueError, OSError):
        return ""


def _aes_cbc_encrypt_base64(plaintext: str) -> str:
    """AES-128-CBC with Key=IV=u2oh6Vu^HWe4_AES, PKCS7 padding, Base64 output.

    Uses pycryptodome if installed, otherwise falls back to the system
    `openssl enc -aes-128-cbc` CLI (available out-of-the-box on macOS/Linux).
    """
    try:
        from Crypto.Cipher import AES  # type: ignore[import-not-found]
        from Crypto.Util.Padding import pad  # type: ignore[import-not-found]

        cipher = AES.new(AES_KEY, AES.MODE_CBC, AES_KEY)
        encrypted = cipher.encrypt(pad(plaintext.encode("utf-8"), AES.block_size))
        return base64.b64encode(encrypted).decode("ascii")
    except ImportError:
        pass

    key_hex = AES_KEY.hex()
    try:
        proc = subprocess.run(
            ["openssl", "enc", "-aes-128-cbc", "-K", key_hex, "-iv", key_hex, "-base64", "-A"],
            input=plaintext.encode("utf-8"),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=True,
        )
        return proc.stdout.decode("ascii").strip()
    except (FileNotFoundError, subprocess.CalledProcessError) as exc:
        raise ChaoxingError(
            "AES encryption requires either `pycryptodome` or `openssl` CLI. "
            "Prefer `sync-cookies` from the managed browser instead."
        ) from exc


def extract_hidden_inputs(page_html: str) -> dict[str, str]:
    """Extract all `<input type="hidden">` name/id -> value pairs from HTML."""
    fields: dict[str, str] = {}
    for tag in re.findall(r"<input\b[^>]*>", page_html, re.IGNORECASE):
        if not re.search(r'type\s*=\s*["\']?hidden["\']?', tag, re.IGNORECASE):
            continue
        val_m = re.search(r'value\s*=\s*["\']([^"\']*)["\']', tag, re.IGNORECASE)
        if not val_m:
            continue
        val = html_lib.unescape(val_m.group(1))
        name_m = re.search(r'name\s*=\s*["\']([^"\']+)["\']', tag, re.IGNORECASE)
        id_m = re.search(r'id\s*=\s*["\']([^"\']+)["\']', tag, re.IGNORECASE)
        if name_m:
            fields[name_m.group(1)] = val
        if id_m and id_m.group(1) not in fields:
            fields[id_m.group(1)] = val
    return fields


def extract_nav_urls(page_html: str) -> dict[str, str]:
    """Extract course sidebar navigation `data-url` mappings by title/dataname."""
    nav: dict[str, str] = {}
    # Match <li dataname="...">...<a title="..." data-url="...">
    for li_m in re.finditer(
        r'<li\b([^>]*)>([\s\S]*?)</li>', page_html, re.IGNORECASE
    ):
        li_attrs, li_body = li_m.group(1), li_m.group(2)
        url_m = re.search(r'data-url\s*=\s*["\']([^"\']+)["\']', li_body, re.IGNORECASE)
        if not url_m:
            continue
        url = html_lib.unescape(url_m.group(1))
        title_m = re.search(r'title\s*=\s*["\']([^"\']+)["\']', li_body, re.IGNORECASE)
        dname_m = re.search(r'dataname\s*=\s*["\']([^"\']+)["\']', li_attrs, re.IGNORECASE)
        if title_m:
            nav[html_lib.unescape(title_m.group(1))] = url
        if dname_m:
            nav[html_lib.unescape(dname_m.group(1))] = url

    # Fallback for standalone <a data-url="...">
    for tag in re.findall(r"<(?:a|div)\b[^>]*data-url\s*=\s*[\"'][^\"']+[\"'][^>]*>", page_html, re.IGNORECASE):
        url_m = re.search(r'data-url\s*=\s*["\']([^"\']+)["\']', tag, re.IGNORECASE)
        if not url_m:
            continue
        url = html_lib.unescape(url_m.group(1))
        title_m = re.search(r'title\s*=\s*["\']([^"\']+)["\']', tag, re.IGNORECASE)
        if title_m and html_lib.unescape(title_m.group(1)) not in nav:
            nav[html_lib.unescape(title_m.group(1))] = url
    return nav


def parse_course_list_html(page_html: str) -> list[Course]:
    """Parse courses (with teacher & class_name) from `mooc2-ans` course list HTML.

    Splits by `<li class="course clearfix ...">` cards when present so duplicate
    courses across multiple classes (e.g. attendance class vs section class) keep
    distinct `class_id` and `class_name` values, then falls back to paired regex.
    """
    courses: list[Course] = []
    seen: set[tuple[str, str]] = set()

    # 1) Card-based parser (live mooc2-ans layout)
    cards = re.split(r'(?=<li\b[^>]*class="[^"]*\bcourse\b[^"]*")', page_html, flags=re.IGNORECASE)
    for card in cards[1:]:
        link_m = re.search(r'href="(https?://[^"]*stucoursemiddle[^"]+)"', card, re.IGNORECASE)
        if not link_m:
            continue
        link = html_lib.unescape(link_m.group(1))
        cid_m = re.search(r"courseid=(\d+)", link, re.IGNORECASE)
        clid_m = re.search(r"clazzid=(\d+)", link, re.IGNORECASE)
        cid = cid_m.group(1) if cid_m else ""
        clid = clid_m.group(1) if clid_m else ""
        key = (cid, clid)
        if cid and key in seen:
            continue

        name_m = re.search(r'<span[^>]*class="[^"]*course-name[^"]*"[^>]*title="([^"]+)"', card, re.IGNORECASE)
        if not name_m:
            name_m = re.search(
                r'<a[^>]*href="https?://[^"]*stucoursemiddle[^"]+"[^>]*>.*?<span[^>]*title="([^"]+)"',
                card,
                re.IGNORECASE | re.DOTALL,
            )
        name = html_lib.unescape(name_m.group(1)).strip() if name_m else ""
        if not name:
            continue

        teacher_m = re.search(r'<p[^>]*class="[^"]*color3[^"]*"[^>]*>(.*?)</p>', card, re.IGNORECASE | re.DOTALL)
        teacher = html_to_text(teacher_m.group(1)) if teacher_m else ""

        cls_m = re.search(r'<p[^>]*class="[^"]*overHidden1[^"]*"[^>]*>(.*?)</p>', card, re.IGNORECASE | re.DOTALL)
        class_name = html_to_text(cls_m.group(1)) if cls_m else ""
        class_name = re.sub(r"^班级[：:]\s*", "", class_name).strip()

        if cid:
            seen.add(key)
        courses.append(
            Course(
                course_id=cid,
                class_id=clid,
                name=name,
                url=upgrade_chaoxing_https(link),
                teacher=teacher,
                class_name=class_name,
            )
        )

    if courses:
        return courses

    # 2) Paired regex fallback for simplified/legacy layouts
    paired_re = re.compile(
        r'<a[^>]*href="(https?://[^"]*stucoursemiddle[^"]+)"[^>]*>.*?'
        r'<span[^>]*title="([^"]+)"[^>]*>',
        re.IGNORECASE | re.DOTALL,
    )
    for raw_link, raw_name in paired_re.findall(page_html):
        link = html_lib.unescape(raw_link)
        name = html_lib.unescape(raw_name).strip()
        cid_m = re.search(r"courseid=(\d+)", link, re.IGNORECASE)
        clid_m = re.search(r"clazzid=(\d+)", link, re.IGNORECASE)
        cid = cid_m.group(1) if cid_m else ""
        clid = clid_m.group(1) if clid_m else ""
        key = (cid, clid)
        if cid and key in seen:
            continue
        if cid:
            seen.add(key)
        courses.append(Course(course_id=cid, class_id=clid, name=name, url=upgrade_chaoxing_https(link)))

    return courses


def parse_homework_list_html(hw_html: str) -> list[HomeworkItem]:
    """Parse homework items (name, status, deadline, detail_url, IDs) from HTML."""
    items: list[HomeworkItem] = []

    li_re = re.compile(r"<li\b([^>]*)>(.*?)</li>", re.IGNORECASE | re.DOTALL)
    for attrs, body in li_re.findall(hw_html):
        aria_m = re.search(r'aria-label\s*=\s*"([^"]*)"', attrs, re.IGNORECASE)
        data_m = re.search(r'\bdata\s*=\s*"([^"]*)"', attrs, re.IGNORECASE)
        if not aria_m and not data_m:
            continue

        detail_url = html_lib.unescape(data_m.group(1)).strip() if data_m else ""
        if detail_url:
            detail_url = upgrade_chaoxing_https(detail_url)

        name = ""
        status = ""
        if aria_m:
            aria = html_lib.unescape(aria_m.group(1)).replace("\xa0", " ").strip()
            parts = [p.strip() for p in aria.split(";")]
            name = parts[0] if parts else ""
            status = parts[1] if len(parts) > 1 else ""

        if not name:
            p_name = re.search(r'<p[^>]*class="[^"]*overHidden2[^"]*"[^>]*>(.*?)</p>', body, re.DOTALL)
            if p_name:
                name = html_to_text(p_name.group(1))
        if not status:
            p_status = re.search(r'<p[^>]*class="[^"]*status[^"]*"[^>]*>(.*?)</p>', body, re.DOTALL)
            if p_status:
                status = html_to_text(p_status.group(1))

        deadline = ""
        time_m = re.search(
            r'<(?:div|span|p)[^>]*class="[^"]*(?:time|notOver|overTime|endTime)[^"]*"[^>]*>(.*?)</(?:div|span|p)>',
            body,
            re.IGNORECASE | re.DOTALL,
        )
        if time_m:
            deadline = html_to_text(time_m.group(1))
        else:
            date_m = re.search(r"(?:截止|剩余)[^<\n]{0,40}", html_to_text(body))
            if date_m:
                deadline = date_m.group(0).strip()

        wid_m = re.search(r"workId=(\d+)", detail_url, re.IGNORECASE)
        aid_m = re.search(r"answerId=(\d+)", detail_url, re.IGNORECASE)
        enc_m = re.search(r"enc=([^&]+)", detail_url, re.IGNORECASE)

        if name or detail_url:
            items.append(
                HomeworkItem(
                    name=name or "(未命名作业)",
                    status=status or "未知",
                    is_done=any(k in status for k in ("已完成", "已提交", "待批阅")),
                    deadline=deadline,
                    work_id=wid_m.group(1) if wid_m else "",
                    answer_id=aid_m.group(1) if aid_m else "",
                    enc=enc_m.group(1) if enc_m else "",
                    detail_url=detail_url,
                )
            )
    return items


def parse_questions_html(detail_html: str) -> list[QuestionItem]:
    """Parse `div.questionLi` blocks (both objective MCQ and subjective essay/SQL)."""
    blocks = re.findall(
        r'<div[^>]*class="[^"]*questionLi[^"]*"[^>]*>([\s\S]*?)(?=<div[^>]*class="[^"]*questionLi[^"]*"|$)',
        detail_html,
    )
    questions: list[QuestionItem] = []

    for idx, block in enumerate(blocks, start=1):
        type_m = re.search(
            r'class="[^"]*colorShallow[^"]*"[^>]*>\s*[(（]?([^)）<]*?)[)）]?\s*</span>',
            block,
        )
        qtype = html_lib.unescape(type_m.group(1)).strip("()（） ") if type_m else ""
        qtype = re.sub(r"[,，]\s*[\d.]+\s*分$", "", qtype).strip()

        title_m = re.search(
            r'<span[^>]*class="[^"]*qtContent[^"]*"[^>]*>(.*?)</span>',
            block,
            re.DOTALL,
        )
        title = html_to_text(title_m.group(1)) if title_m else ""
        if not title:
            h3_m = re.search(r'<h3[^>]*class="[^"]*mark_name[^"]*"[^>]*>(.*?)</h3>', block, re.DOTALL)
            if h3_m:
                title = html_to_text(h3_m.group(1))

        options = [
            html_to_text(opt)
            for opt in re.findall(
                r'<li[^>]*class="[^"]*workTextWrap[^"]*"[^>]*>(.*?)</li>',
                block,
                re.DOTALL,
            )
        ]

        # Objective uses <span class="...stuAnswerContent...">; subjective uses <dd class="...stuAnswerContent...">
        stu_m = re.search(
            r'<(span|dd|div)[^>]*class="[^"]*stuAnswerContent[^"]*"[^>]*>([\s\S]*?)</\1>',
            block,
            re.IGNORECASE,
        )
        student_answer = html_to_text(stu_m.group(2)) if stu_m else ""

        right_m = re.search(
            r'<(span|dd|div)[^>]*class="[^"]*rightAnswerContent[^"]*"[^>]*>([\s\S]*?)</\1>',
            block,
            re.IGNORECASE,
        )
        correct_answer = html_to_text(right_m.group(2)) if right_m else ""

        hidden_full = re.findall(
            r'正确答案[^<]*</i><span[^>]*class="[^"]*element-invisible-hidden[^"]*"[^>]*>(.*?)</span>',
            block,
            re.DOTALL,
        )
        correct_answer_full = "; ".join(html_to_text(h) for h in hidden_full if h.strip())

        score_m = re.search(
            r'<div[^>]*class="[^"]*totalScore[^"]*"[^>]*>(.*?)</div>',
            block,
            re.DOTALL,
        )
        score = html_to_text(score_m.group(1)) if score_m else ""

        mark_m = re.search(r"marking_(dui|cuo|bandui)", block)
        mark = mark_m.group(1) if mark_m else ""

        expl_m = re.search(
            r'class="[^"]*answer_detail[^"]*"[^>]*>([\s\S]*?)</div>',
            block,
        )
        explanation = html_to_text(expl_m.group(1)) if expl_m else ""

        if title or options or student_answer:
            questions.append(
                QuestionItem(
                    index=idx,
                    qtype=qtype,
                    title=title,
                    options=options,
                    student_answer=student_answer,
                    correct_answer=correct_answer,
                    correct_answer_full=correct_answer_full,
                    score=score,
                    mark=mark,
                    explanation=explanation,
                )
            )
    return questions


def parse_materials_html(mat_html: str) -> list[MaterialItem]:
    """Parse live `mooc2-ans/coursedata/stu-datalist` `<ul class="dataBody_td">` rows."""
    items: list[MaterialItem] = []
    row_re = re.compile(
        r'<ul\b([^>]*class="[^"]*dataBody_td[^"]*"[^>]*)>([\s\S]*?)</ul>\s*(?=<ul\b[^>]*dataBody_td|</div>)',
        re.IGNORECASE,
    )
    # Use split because each row can contain nested <ul> for action dropdowns
    chunks = re.split(r'(?=<ul\b[^>]*class="[^"]*dataBody_td[^"]*")', mat_html, flags=re.IGNORECASE)
    for chunk in chunks[1:]:
        open_m = re.match(r"<ul\b([^>]*)>", chunk, re.IGNORECASE)
        if not open_m:
            continue
        attrs = open_m.group(1)

        def _attr(key: str) -> str:
            m = re.search(rf'\b{key}\s*=\s*["\']([^"\']*)["\']', attrs, re.IGNORECASE)
            return html_lib.unescape(m.group(1)).strip() if m else ""

        name = _attr("dataName")
        item_type = _attr("type")
        data_id = _attr("id") or _attr("order")
        object_id = _attr("objectId")
        if not name and not data_id:
            continue

        size_m = re.search(r'<li[^>]*class="[^"]*dataBody_size_stu[^"]*"[^>]*>(.*?)</li>', chunk, re.S | re.I)
        creator_m = re.search(r'<li[^>]*class="[^"]*dataBody_creater_stu[^"]*"[^>]*>(.*?)</li>', chunk, re.S | re.I)
        time_m = re.search(r'<li[^>]*class="[^"]*dataBody_time_stu[^"]*"[^>]*>(.*?)</li>', chunk, re.S | re.I)
        dl_m = re.search(r"href=['\"](https?://[^'\"]*coursedata/downloadData[^'\"]+)['\"]", chunk, re.I)

        items.append(
            MaterialItem(
                name=name,
                item_type=item_type,
                is_folder=(item_type.lower() == "afolder"),
                data_id=data_id,
                object_id=object_id,
                size=html_to_text(size_m.group(1)) if size_m else "",
                creator=html_to_text(creator_m.group(1)) if creator_m else "",
                created_at=html_to_text(time_m.group(1)) if time_m else "",
                download_url=upgrade_chaoxing_https(html_lib.unescape(dl_m.group(1))) if dl_m else "",
            )
        )
    return items


def parse_chapters_html(chap_html: str) -> dict[str, Any]:
    """Parse live `mooc2-ans/mycourse/studentcourse` chapter tree and task-point counts."""
    summary_m = re.search(r"已完成任务点\s*[:：]\s*(?:<[^>]+>)*(\d+)(?:</[^>]+>)*\s*/\s*(\d+)", chap_html)
    completed_tasks = int(summary_m.group(1)) if summary_m else None
    total_tasks = int(summary_m.group(2)) if summary_m else None

    chapters: list[ChapterItem] = []
    chunks = re.split(r'(?=<div\b[^>]*class="[^"]*\bchapter_item\b[^"]*")', chap_html, flags=re.IGNORECASE)
    for chunk in chunks[1:]:
        open_m = re.match(r"<div\b([^>]*)>", chunk, re.IGNORECASE)
        attrs = open_m.group(1) if open_m else ""
        id_m = re.search(r'\bid\s*=\s*"cur(\d+)"', attrs, re.IGNORECASE)
        cid = id_m.group(1) if id_m else ""

        # Top-level unit has <div class="catalog_num"> and <span title="...">
        if not cid:
            num_m = re.search(r'<div[^>]*class="[^"]*catalog_num[^"]*"[^>]*>(.*?)</div>', chunk, re.S | re.I)
            title_m = re.search(r'<a[^>]*class="[^"]*clicktitle[^"]*"[^>]*>(.*?)</a>', chunk, re.S | re.I)
            if title_m:
                chapters.append(
                    ChapterItem(
                        chapter_id="",
                        number=html_to_text(num_m.group(1)) if num_m else "",
                        title=html_to_text(title_m.group(1)),
                        level=1,
                        status="",
                    )
                )
            continue

        # Sub-section has <span class="catalog_sbar">1.1</span> and title attr / clicktitle
        sbar_m = re.search(r'<span[^>]*class="[^"]*catalog_sbar[^"]*"[^>]*>(.*?)</span>', chunk, re.S | re.I)
        num = html_to_text(sbar_m.group(1)) if sbar_m else ""
        title_attr_m = re.search(r'\btitle\s*=\s*"([^"]+)"', attrs, re.IGNORECASE)
        if title_attr_m:
            title = html_lib.unescape(title_attr_m.group(1)).strip()
        else:
            t_m = re.search(r'<a[^>]*class="[^"]*clicktitle[^"]*"[^>]*>(.*?)</a>', chunk, re.S | re.I)
            title = html_to_text(t_m.group(1)) if t_m else ""
            if num and title.startswith(num):
                title = title[len(num) :].strip()

        level = num.count(".") + 1 if num else 2
        task_m = re.search(r'<div[^>]*class="[^"]*catalog_task[^"]*"[^>]*>([\s\S]*?)</div>\s*</div>', chunk, re.I)
        status = html_to_text(task_m.group(1)) if task_m else ""
        if not status:
            if "icon_yiwanc" in chunk:
                status = "已完成"
            elif "catalog_points_er" in chunk:
                status = "待完成"

        chapters.append(
            ChapterItem(
                chapter_id=cid,
                number=num,
                title=title,
                level=level,
                status=status,
            )
        )

    return {
        "completed_tasks": completed_tasks,
        "total_tasks": total_tasks,
        "chapter_count": len(chapters),
        "chapters": [asdict(ch) for ch in chapters],
    }


def parse_exam_list_html(exam_html: str) -> list[ExamItem]:
    """Parse live `exam-ans/mooc2/exam/exam-list` items."""
    exams: list[ExamItem] = []
    for attrs, body in re.findall(r"<li\b([^>]*)>([\s\S]*?)</li>", exam_html, re.IGNORECASE):
        name_m = re.search(r'<p[^>]*class="[^"]*overHidden2[^"]*"[^>]*>(.*?)</p>', body, re.S | re.I)
        status_m = re.search(r'<p[^>]*class="[^"]*status[^"]*"[^>]*>(.*?)</p>', body, re.S | re.I)
        aria_m = re.search(r'aria-label\s*=\s*"([^"]*)"', attrs, re.IGNORECASE)
        data_m = re.search(r'\bdata\s*=\s*"([^"]*)"', attrs, re.IGNORECASE)

        if not (name_m or aria_m or data_m):
            continue

        name = html_to_text(name_m.group(1)) if name_m else ""
        status = html_to_text(status_m.group(1)) if status_m else ""
        if not name and aria_m:
            parts = [p.strip() for p in html_lib.unescape(aria_m.group(1)).split(";")]
            name = parts[0] if parts else ""
            if not status and len(parts) > 1:
                status = parts[1]
        if not name:
            continue

        onclick_m = re.search(r'onclick\s*=\s*"([^"]+)"', body, re.IGNORECASE)
        onclick = html_lib.unescape(onclick_m.group(1)).strip() if onclick_m else ""
        exam_id = ""
        answer_id = ""
        view_m = re.search(r"(?:viewExamAnswer|takeExam|toExam)\s*\(\s*'(\d+)'(?:\s*,\s*'(\d+)')?", onclick)
        if view_m:
            exam_id = view_m.group(1) or ""
            answer_id = view_m.group(2) or ""
        if not exam_id:
            rel_m = re.search(r"relationId=(\d+)", body)
            if rel_m:
                exam_id = rel_m.group(1)

        detail_url = upgrade_chaoxing_https(html_lib.unescape(data_m.group(1))) if data_m else ""
        exams.append(
            ExamItem(
                name=name,
                status=status or "未知",
                is_done=any(k in status for k in ("已完成", "已提交", "待批阅")),
                exam_id=exam_id,
                answer_id=answer_id,
                detail_url=detail_url,
                onclick=onclick,
            )
        )
    return exams


def parse_activities_json(payload: dict[str, Any]) -> list[ActivityItem]:
    """Parse `mobilelearn.chaoxing.com/v2/apis/active/student/activelist` JSON."""
    data = payload.get("data")
    raw_list = data.get("activeList", []) if isinstance(data, dict) else []
    status_map = {0: "未开始", 1: "进行中", 2: "已结束"}
    items: list[ActivityItem] = []
    for raw in raw_list:
        if not isinstance(raw, dict):
            continue
        atype = int(raw.get("activeType") or 0)
        st = int(raw.get("status") or 0)
        user_st = raw.get("userStatus")
        items.append(
            ActivityItem(
                active_id=str(raw.get("id") or ""),
                active_type=atype,
                type_label=ACTIVE_TYPE_LABELS.get(atype, f"活动({atype})"),
                name=str(raw.get("nameOne") or raw.get("title") or "").strip(),
                status=st,
                status_label=status_map.get(st, str(st)),
                user_status=int(user_st) if user_st is not None else None,
                start_time=_format_epoch_ms(raw.get("startTime")),
                url=upgrade_chaoxing_https(str(raw.get("url") or "")),
            )
        )
    return items


def parse_sse_events(raw_text: str) -> list[dict[str, str]]:
    """Parse Server-Sent Events (SSE) payload into a list of `{event, data}` dicts."""
    events: list[dict[str, str]] = []
    cur_event = "message"
    cur_data: list[str] = []

    for raw_line in raw_text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        if raw_line == "":
            if cur_data:
                events.append({"event": cur_event, "data": "\n".join(cur_data)})
            cur_event = "message"
            cur_data = []
            continue
        if raw_line.startswith(":"):
            continue
        if raw_line.startswith("event:"):
            cur_event = raw_line[6:].strip() or "message"
        elif raw_line.startswith("data:"):
            val = raw_line[5:]
            if val.startswith(" "):
                val = val[1:]
            cur_data.append(val)

    if cur_data:
        events.append({"event": cur_event, "data": "\n".join(cur_data)})
    return events


def parse_scene_chat_sse(raw_text: str) -> dict[str, Any]:
    """Parse `POST /ai-ans/ai-evaluate/v2/scene-chat` SSE stream matching Chaoxing chunk `411`."""
    events = parse_sse_events(raw_text)
    chunks: list[str] = []
    search_events: list[Any] = []
    for ev in events:
        payload = ev["data"]
        if payload == "[DONE]":
            continue
        piece = ""
        try:
            obj = json.loads(payload)
            if isinstance(obj, dict) and obj.get("type") == "conversation.search.result":
                search_events.append(obj)
                continue
            if isinstance(obj, (str, int, float)):
                piece = str(obj)
            elif isinstance(obj, dict):
                val = obj.get("content")
                if val is None:
                    val = obj.get("scene")
                if val is None:
                    val = obj.get("data")
                if isinstance(val, (str, int, float)):
                    piece = str(val)
        except json.JSONDecodeError:
            piece = payload if payload else "\n\n"
        if piece:
            chunks.append(piece)

    return {
        "reply": "".join(chunks),
        "event_count": len(events),
        "search_events": search_events,
    }


def parse_evaluate_stream_sse(raw_text: str) -> dict[str, Any]:
    """Parse `GET /ai-ans/ai-evaluate/v2/evaluate/stream` SSE events into score & summary.

    Supports both legacy raw JSON chunks (`data: {"totalScore":88,...}`) and live
    Chaoxing wrapped text frames (`data:{"type":"text","content":"..."}`).
    """
    events = parse_sse_events(raw_text)
    buffer_parts: list[str] = []
    statuses: list[str] = []
    steps: list[str] = []

    def _extract_frame_piece(payload: str) -> str:
        try:
            obj = json.loads(payload)
        except json.JSONDecodeError:
            return payload
        if isinstance(obj, dict) and "content" in obj and not any(
            k in obj for k in ("totalScore", "aiScore", "score", "points")
        ):
            val = obj.get("content")
            return str(val) if isinstance(val, (str, int, float)) else ""
        return payload

    for ev in events:
        etype = ev["event"]
        data = ev["data"]
        if etype == "result_replace":
            buffer_parts = [_extract_frame_piece(data)]
        elif etype == "status":
            statuses.append(data)
        elif etype == "step":
            steps.append(data)
        elif etype == "message":
            if data == "[DONE]":
                continue
            buffer_parts.append(_extract_frame_piece(data))

    merged = "".join(buffer_parts)

    def _try_parse_eval_json(text: str) -> Any:
        candidate = text.strip()
        if not candidate:
            return None
        # Unwrap optional Markdown ```json ... ``` fences
        fence_m = re.match(r"^```(?:json)?\s*([\s\S]*?)\s*```$", candidate, re.IGNORECASE)
        if fence_m:
            candidate = fence_m.group(1).strip()
        try:
            return json.loads(candidate)
        except json.JSONDecodeError:
            pass
        # Fallback: decode concatenated {"type":"text","content":"..."} frames
        dec = json.JSONDecoder()
        idx = 0
        unwrapped_parts: list[str] = []
        decoded_any = False
        while idx < len(candidate):
            while idx < len(candidate) and candidate[idx].isspace():
                idx += 1
            if idx >= len(candidate):
                break
            try:
                obj, end = dec.raw_decode(candidate, idx)
            except json.JSONDecodeError:
                return None
            decoded_any = True
            if isinstance(obj, dict) and "content" in obj:
                val = obj.get("content")
                if isinstance(val, (str, int, float)):
                    unwrapped_parts.append(str(val))
            idx = end
        if decoded_any and unwrapped_parts:
            inner = "".join(unwrapped_parts).strip()
            fence_m2 = re.match(r"^```(?:json)?\s*([\s\S]*?)\s*```$", inner, re.IGNORECASE)
            if fence_m2:
                inner = fence_m2.group(1).strip()
            try:
                return json.loads(inner)
            except json.JSONDecodeError:
                return None
        return None

    parsed_result: Any = _try_parse_eval_json(merged)
    score: Any = None
    if isinstance(parsed_result, dict):
        for key in ("totalScore", "aiScore", "score"):
            if parsed_result.get(key) is not None:
                score = parsed_result[key]
                break

    return {
        "score": score,
        "result": parsed_result,
        "raw_buffer": merged,
        "statuses": statuses,
        "steps": steps,
        "event_count": len(events),
    }


def format_human_size(num_bytes: int) -> str:
    """Format byte size matching Chaoxing `uploadCommon.js:getfilesize()`."""
    if num_bytes < 1024:
        return f"{num_bytes}B"
    if num_bytes < 1024 ** 2:
        return f"{num_bytes / 1024:.2f}K"
    if num_bytes < 1024 ** 3:
        return f"{num_bytes / (1024 ** 2):.2f}M"
    return f"{num_bytes / (1024 ** 3):.2f}G"


def multipart_encode(
    field_name: str, filename: str, content: bytes, content_type: str = "application/octet-stream"
) -> tuple[bytes, str]:
    """Pure stdlib multipart/form-data encoder returning `(body_bytes, content_type_header)`."""
    boundary = f"----nwafu-{uuid.uuid4().hex}"
    safe_name = filename.replace('"', "_").replace("\r", "").replace("\n", "")
    body = b"".join(
        [
            f"--{boundary}\r\n".encode("utf-8"),
            f'Content-Disposition: form-data; name="{field_name}"; filename="{safe_name}"\r\n'.encode("utf-8"),
            f"Content-Type: {content_type}\r\n\r\n".encode("utf-8"),
            content,
            f"\r\n--{boundary}--\r\n".encode("utf-8"),
        ]
    )
    return body, f"multipart/form-data; boundary={boundary}"


def build_insert_attach_html(object_id: str, filename: str, filetype: str, filesize: str) -> str:
    """Build exact Chaoxing `uploadCommon.js:addFileToEditor` `insertCloud.html` iframe HTML."""
    ext = filetype.lstrip(".").lower()
    meta = json.dumps(
        {"objectid": object_id, "name": filename, "type": ext, "size": filesize},
        ensure_ascii=False,
        separators=(",", ":"),
    )
    encoded_name = base64.b64encode(urllib.parse.quote(meta, safe="!*'()").encode("ascii")).decode("ascii")
    esc = lambda s: html_lib.escape(str(s), quote=True)
    return (
        '<p><br></p>'
        '<div class="editor-iframe" contenteditable="false">'
        '<iframe frameborder="0" scrolling="no" src="/ananas/common-modules/attachment/insertCloud.html" '
        f'class="attach-iframe" module="insertAttach" objectid="{esc(object_id)}" '
        f'filename="{esc(filename)}" filetype="{esc(ext)}" filesize="{esc(filesize)}" '
        f'name="{encoded_name}" '
        'style="display: block; max-width: 620px; width: 100%; height: 74px;"></iframe>'
        '</div>'
        '<p><br></p>'
    )


def parse_dowork_html(page_html: str, url: str = "") -> dict[str, Any]:
    """Parse an unsubmitted `mooc2/work/dowork` page (questions, form tokens, upload tokens)."""
    hidden = extract_hidden_inputs(page_html)
    title_m = re.search(r"<title[^>]*>(.*?)</title>", page_html, re.IGNORECASE | re.DOTALL)
    title = html_to_text(title_m.group(1)) if title_m else ""

    form_m = re.search(r'<form\b([^>]*\bid=["\']submitForm["\'][^>]*)>', page_html, re.IGNORECASE)
    form_action = ""
    if form_m:
        act_m = re.search(r'\baction\s*=\s*["\']([^"\']+)["\']', form_m.group(1), re.IGNORECASE)
        if act_m:
            form_action = html_lib.unescape(act_m.group(1))

    questions: list[dict[str, Any]] = []
    # Split on real question containers (not outer #fanyaMarking.TiMu wrapper)
    q_matches = list(
        re.finditer(
            r'<div\b([^>]*class="[^"]*\bquestionLi\b[^"]*\bsingleQuesId\b[^"]*"[^>]*)>',
            page_html,
            re.IGNORECASE,
        )
    )
    for idx, m in enumerate(q_matches):
        attrs = m.group(1)
        start = m.start()
        end = q_matches[idx + 1].start() if idx + 1 < len(q_matches) else len(page_html)
        block = page_html[start:end]

        data_m = re.search(r'\bdata\s*=\s*["\']([^"\']+)["\']', attrs, re.IGNORECASE)
        id_m = re.search(r'\bid\s*=\s*["\']question([^"\']+)["\']', attrs, re.IGNORECASE)
        qid = (data_m.group(1) if data_m else (id_m.group(1) if id_m else "")).strip()
        tn_m = re.search(r'\btypename\s*=\s*["\']([^"\']*)["\']', attrs, re.IGNORECASE)
        typename = html_lib.unescape(tn_m.group(1)).strip() if tn_m else ""
        answertype = hidden.get(f"answertype{qid}", "")

        ta_m = re.search(
            rf'<textarea\b[^>]*\bid=["\']answer{re.escape(qid)}["\'][^>]*>([\s\S]*?)</textarea>',
            block,
            re.IGNORECASE,
        )
        answer_html = html_lib.unescape(ta_m.group(1)) if ta_m else ""
        prompt_m = re.search(r'<h3[^>]*class="[^"]*mark_name[^"]*"[^>]*>([\s\S]*?)</h3>', block, re.IGNORECASE)
        if not prompt_m:
            prompt_m = re.search(r'<div[^>]*class="[^"]*mark_name[^"]*"[^>]*>([\s\S]*?)</div>', block, re.IGNORECASE)
        prompt_text = html_to_text(prompt_m.group(1)) if prompt_m else html_to_text(block)[:400]

        attachments: list[dict[str, str]] = []
        for ifr_attrs in re.findall(r'<iframe\b([^>]*attach-iframe[^>]*)>', answer_html, re.IGNORECASE):
            def _a(key: str) -> str:
                am = re.search(rf'\b{key}\s*=\s*["\']([^"\']*)["\']', ifr_attrs, re.IGNORECASE)
                return html_lib.unescape(am.group(1)) if am else ""
            attachments.append(
                {
                    "objectid": _a("objectid"),
                    "filename": _a("filename"),
                    "filetype": _a("filetype"),
                    "filesize": _a("filesize"),
                }
            )

        questions.append(
            {
                "index": idx + 1,
                "qid": qid,
                "typename": typename,
                "answertype": answertype,
                "prompt": prompt_text,
                "answer_length": len(answer_html),
                "attachments": attachments,
            }
        )

    return {
        "title": title,
        "url": url,
        "is_dowork": "/work/dowork" in url or bool(form_action),
        "form_action": form_action,
        "upload_ready": bool(hidden.get("uploadEnc") and hidden.get("uploadTimeStamp") and (hidden.get("userId") or hidden.get("uploadUid"))),
        "has_save_draft_button": bool(re.search(r'onclick\s*=\s*["\'][^"\']*saveWork', page_html, re.IGNORECASE)),
        "has_submit_button": bool(re.search(r'onclick\s*=\s*["\'][^"\']*submitValidate', page_html, re.IGNORECASE)),
        "hidden_tokens": {
            k: hidden.get(k, "")
            for k in (
                "courseId", "classId", "knowledgeid", "cpi", "workRelationId", "workAnswerId",
                "jobid", "standardEnc", "enc_work", "totalQuestionNum", "pyFlag", "answerwqbid",
                "mooc2", "randomOptions", "workTimesEnc", "uploadEnc", "uploadTimeStamp",
                "userId", "uploadUid", "uploadtype",
            )
            if k in hidden
        },
        "question_count": len(questions),
        "questions": questions,
    }


def build_clean_ai_practice_url(
    course_id: str, class_id: str, publish_relation_uuid: str
) -> str:
    """Build a PII-free, directly reusable AI实践 URL (omits `cpi`; recovered via API)."""
    return (
        "https://mooc2-ans.chaoxing.com/ai-evaluate/v2/answer?"
        + urllib.parse.urlencode(
            {
                "courseid": str(course_id),
                "clazzid": str(class_id),
                "publishRelationUuid": str(publish_relation_uuid),
            }
        )
    )


def _parse_situational_url_params(url: str) -> dict[str, str]:
    norm_url = upgrade_chaoxing_https(url.strip())
    qs = urllib.parse.parse_qs(urllib.parse.urlparse(norm_url).query)

    def _p(*keys: str) -> str:
        for k in keys:
            vals = qs.get(k)
            if vals and vals[0]:
                return vals[0]
        return ""

    course_id = _p("courseid", "courseId")
    class_id = _p("clazzid", "classId")
    cpi = _p("cpi")
    if cpi.strip().upper() == "[REDACTED]":
        cpi = ""
    pub_uuid = _p("publishRelationUuid")
    if not (course_id and class_id and pub_uuid):
        raise ChaoxingError(
            "situationalDialogue URL must include courseid, clazzid, and publishRelationUuid query parameters."
        )
    return {
        "url": norm_url,
        "clean_url": build_clean_ai_practice_url(course_id, class_id, pub_uuid),
        "course_id": course_id,
        "class_id": class_id,
        "cpi": cpi,
        "publish_relation_uuid": pub_uuid,
    }


def extract_attachments_from_html(page_html: str) -> list[AttachmentItem]:
    """Extract downloadable attachment links and Chaoxing `ananas` objectids."""
    attachments: list[AttachmentItem] = []
    seen: set[tuple[str, str]] = set()

    def _add(name: str, url: str = "", object_id: str = "", source: str = "") -> None:
        norm_url = upgrade_chaoxing_https(url) if url else ""
        key = (object_id, norm_url)
        if key in seen or (not object_id and not norm_url):
            return
        seen.add(key)
        attachments.append(
            AttachmentItem(
                name=name.strip() or object_id or Path(urllib.parse.urlparse(norm_url).path).name or "attachment",
                url=norm_url,
                object_id=object_id,
                source=source,
            )
        )

    # 1) Embedded JSON `data='{"objectid":"...","name":"..."}'` or double-quoted HTML-escaped JSON
    json_attr_matches = re.findall(r"data\s*=\s*'(\{[^']*objectid[^']*\})'", page_html, re.IGNORECASE)
    json_attr_matches += re.findall(r'data\s*=\s*"(\{[^"]*objectid[^"]*\})"', page_html, re.IGNORECASE)
    for raw_json in json_attr_matches:
        try:
            obj = json.loads(html_lib.unescape(raw_json))
            oid = str(obj.get("objectid") or obj.get("objectId") or "").strip()
            name = str(obj.get("name") or obj.get("filename") or "").strip()
            if oid:
                _add(name=name, object_id=oid, source="ananas-data-json")
        except json.JSONDecodeError:
            continue

    # 2) Direct `objectid` attributes (e.g. data-objectid="...", objectid="...")
    for oid in re.findall(r'(?:data-)?objectid\s*=\s*["\']([0-9a-fA-F]{20,64})["\']', page_html, re.IGNORECASE):
        _add(name="", object_id=oid, source="objectid-attr")

    # 3) Explicit download / ananas / document anchor links
    doc_ext_re = re.compile(
        r"\.(?:pdf|docx?|pptx?|xlsx?|zip|rar|7z|tar\.gz|sql|txt|md|csv|png|jpe?g)(?:$|[?#])",
        re.IGNORECASE,
    )
    for attrs, inner in re.findall(r"<a\b([^>]*)>(.*?)</a>", page_html, re.IGNORECASE | re.DOTALL):
        href_m = re.search(r'href\s*=\s*["\']([^"\']+)["\']', attrs, re.IGNORECASE)
        if not href_m:
            continue
        href = html_lib.unescape(href_m.group(1)).strip()
        if not href or href.startswith(("javascript:", "#")):
            continue
        is_download = (
            "download" in attrs.lower()
            or "ananas.chaoxing.com" in href.lower()
            or "clouddisk" in href.lower()
            or "downloaddata" in href.lower()
            or "downloadfile" in href.lower()
            or bool(doc_ext_re.search(href))
        )
        if is_download:
            label = html_to_text(inner)
            _add(name=label, url=href, source="anchor-href")

    return attachments


from dialogue_style import (  # noqa: E402,F401
    STUDENT_CHAT_MAX_CHARS,
    VALID_PHASES,
    check_student_chat_style,
    lint_student_chat_text,
    strip_markdown_for_chat,
)


class ChaoxingClient:
    """Read-only HTTP session client for Chaoxing using Python stdlib only."""

    def __init__(
        self,
        cookies_path: Path = DEFAULT_COOKIES_PATH,
        timeout: float = 20.0,
        rate_limit_sec: float = 1.0,
    ) -> None:
        self.cookies_path = Path(cookies_path).expanduser()
        self.timeout = timeout
        self.rate_limit_sec = rate_limit_sec
        self._last_req_ts = 0.0
        self.cookie_jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(self.cookie_jar)
        )
        self.default_headers = {
            "User-Agent": DEFAULT_USER_AGENT,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
        }

    def _throttle(self) -> None:
        if self.rate_limit_sec <= 0:
            return
        elapsed = time.monotonic() - self._last_req_ts
        if self._last_req_ts > 0 and elapsed < self.rate_limit_sec:
            time.sleep(self.rate_limit_sec - elapsed)
        self._last_req_ts = time.monotonic()

    @property
    def uid(self) -> str | None:
        for cookie in self.cookie_jar:
            if cookie.name in ("_uid", "UID") and cookie.value:
                return cookie.value
        return None

    def load_cookies_from_file(self, path: Path | None = None) -> int:
        target = Path(path).expanduser() if path else self.cookies_path
        if not target.exists():
            raise ChaoxingAuthError(
                f"Cookie file not found: {target}. Run `sync-cookies` after logging in via the managed browser."
            )
        cookies = load_cookies_json(target)
        return populate_cookiejar(self.cookie_jar, cookies)

    def sync_cookies_from_cdp(self, cdp_url: str | None = None, save: bool = True) -> dict[str, Any]:
        resolved = resolve_cdp_url(cdp_url)
        cookies = extract_cookies_from_cdp(cdp_url=resolved, chaoxing_only=True)
        count = populate_cookiejar(self.cookie_jar, cookies)
        saved_to = str(save_cookies_json(cookies, self.cookies_path)) if save else None
        return {
            "cdp_url": resolved,
            "cookie_count": count,
            "uid": self.uid,
            "logged_in_hint": bool(self.uid),
            "saved_to": saved_to,
        }

    def save_cookies(self, path: Path | None = None) -> Path:
        target = Path(path).expanduser() if path else self.cookies_path
        return save_cookies_json(dump_cookiejar(self.cookie_jar, chaoxing_only=True), target)

    def request_bytes(
        self,
        url: str,
        *,
        data: bytes | None = None,
        headers: dict[str, str] | None = None,
        throttle: bool = True,
    ) -> tuple[str, bytes, Any]:
        if throttle:
            self._throttle()
        req_headers = dict(self.default_headers)
        if headers:
            req_headers.update(headers)
        req = urllib.request.Request(url, data=data, headers=req_headers)
        try:
            with self.opener.open(req, timeout=self.timeout) as resp:
                return resp.geturl(), resp.read(), resp.headers
        except urllib.error.HTTPError as exc:
            body_preview = exc.read(512).decode("utf-8", errors="replace")
            raise ChaoxingError(f"HTTP {exc.code} for {url}: {body_preview[:200]}") from exc
        except urllib.error.URLError as exc:
            raise ChaoxingError(f"Network error for {url}: {exc}") from exc

    def request_text(
        self,
        url: str,
        *,
        data: bytes | None = None,
        headers: dict[str, str] | None = None,
        throttle: bool = True,
        require_auth: bool = True,
    ) -> tuple[str, str]:
        final_url, raw, resp_headers = self.request_bytes(
            url, data=data, headers=headers, throttle=throttle
        )
        charset = "utf-8"
        ctype = resp_headers.get("Content-Type", "")
        cs_m = re.search(r"charset=([^\s;]+)", ctype, re.IGNORECASE)
        if cs_m:
            charset = cs_m.group(1).strip("\"'")
        text = raw.decode(charset, errors="replace")
        if require_auth and any(ind in final_url for ind in CHAOXING_LOGIN_INDICATORS):
            raise ChaoxingAuthError(
                "Session expired or not logged in (redirected to passport2 login). "
                "Log in via the managed browser and re-run `sync-cookies`."
            )
        return final_url, text

    def login_password(self, phone: str, password: str, save: bool = True) -> dict[str, Any]:
        """Upstream-compatible AES-CBC phone/password login (fallback only)."""
        self.request_text(
            "https://passport2.chaoxing.com/login?loginType=1&newversion=true&fid=-1"
            "&refer=http%3A%2F%2Fi.chaoxing.com",
            throttle=False,
            require_auth=False,
        )
        form = urllib.parse.urlencode(
            {
                "fid": "-1",
                "uname": _aes_cbc_encrypt_base64(phone),
                "password": _aes_cbc_encrypt_base64(password),
                "refer": "http%3A%2F%2Fi.chaoxing.com",
                "t": "true",
                "forbidotherlogin": "0",
            }
        ).encode("utf-8")
        _, resp_text = self.request_text(
            "https://passport2.chaoxing.com/fanyalogin",
            data=form,
            headers={
                "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
                "X-Requested-With": "XMLHttpRequest",
                "Referer": "https://passport2.chaoxing.com/login",
            },
            throttle=False,
            require_auth=False,
        )
        try:
            result = json.loads(resp_text)
        except json.JSONDecodeError as exc:
            raise ChaoxingAuthError(f"Unexpected login response: {resp_text[:200]}") from exc
        if not result.get("status"):
            raise ChaoxingAuthError(f"Login failed: {result.get('msg2') or result.get('msg') or result}")
        saved_to = str(self.save_cookies()) if save else None
        return {"status": True, "uid": self.uid, "saved_to": saved_to}

    def get_account_info(self) -> dict[str, Any]:
        """Verify live session via `passport2.chaoxing.com/mooc/accountManage`."""
        final_url, page_html = self.request_text(
            "https://passport2.chaoxing.com/mooc/accountManage", throttle=False
        )
        title_m = re.search(r"<title[^>]*>(.*?)</title>", page_html, re.IGNORECASE | re.DOTALL)
        title = html_to_text(title_m.group(1)) if title_m else ""
        name_m = re.search(r'id="messageName"[^>]*>(.*?)<', page_html, re.IGNORECASE | re.DOTALL)
        school_m = re.search(r'id="inputunitname"[^>]*value="([^"]*)"', page_html, re.IGNORECASE)
        return {
            "logged_in": True,
            "uid": self.uid,
            "page_title": title,
            "name": html_to_text(name_m.group(1)) if name_m else "",
            "school": html_lib.unescape(school_m.group(1)).strip() if school_m else "",
            "final_url": final_url,
        }

    def list_courses(self, filter_text: str | None = None) -> list[Course]:
        """Fetch active & ended courses from `mooc2-ans.chaoxing.com`."""
        ts = int(time.time() * 1000)
        url = f"https://mooc2-ans.chaoxing.com/visit/courses/list?v={ts}&rss=1&start=0&size=500"
        _, page_html = self.request_text(url)
        courses = parse_course_list_html(page_html)
        if filter_text:
            needle = filter_text.strip().lower()
            courses = [
                c for c in courses
                if needle in c.name.lower()
                or needle in c.class_name.lower()
                or needle in c.teacher.lower()
                or needle == c.course_id
                or needle == c.class_id
            ]
        return courses

    def resolve_course(self, query: str) -> Course:
        """Find a single course by exact classId/courseId, or name/class substring."""
        courses = self.list_courses()
        q = query.strip()
        # Exact classId first (disambiguates multi-class courses sharing courseId)
        for c in courses:
            if c.class_id == q:
                return c
        # Exact courseId
        cid_matches = [c for c in courses if c.course_id == q]
        if len(cid_matches) == 1:
            return cid_matches[0]
        if len(cid_matches) > 1:
            return cid_matches[0]

        q_low = q.lower()
        # Exact match on class_name or course name
        for c in courses:
            if c.class_name.lower() == q_low or c.name.lower() == q_low:
                return c
        # Substring match across "name class_name teacher"
        partial = [
            c for c in courses
            if q_low in f"{c.name} {c.class_name} {c.teacher}".lower()
        ]
        if partial:
            return partial[0]
        available = ", ".join(
            f"{c.name}[{c.class_name or c.class_id}](courseId={c.course_id},classId={c.class_id})"
            for c in courses[:10]
        )
        raise ChaoxingError(f"No course matching '{query}'. Available: {available}")

    def get_course_context(self, course_url: str) -> dict[str, Any]:
        """Load course homepage and extract fresh dynamic `enc` tokens & nav URLs."""
        url = upgrade_chaoxing_https(course_url)
        final_url, page_html = self.request_text(url)
        hidden = extract_hidden_inputs(page_html)
        nav = extract_nav_urls(page_html)
        return {
            "url": final_url,
            "course_id": hidden.get("courseid") or hidden.get("courseId") or "",
            "class_id": hidden.get("clazzid") or hidden.get("classId") or "",
            "cpi": hidden.get("cpi") or "",
            "t": hidden.get("t") or str(int(time.time() * 1000)),
            "enc": hidden.get("enc") or "",
            "enc2": hidden.get("enc2") or "",
            "work_enc": hidden.get("workEnc") or hidden.get("enc") or "",
            "exam_enc": hidden.get("examEnc") or hidden.get("enc") or "",
            "openc": hidden.get("openc") or "",
            "oldenc": hidden.get("oldenc") or "",
            "fid": hidden.get("fid") or "",
            "cfid": hidden.get("cfid") or "",
            "bbsid": hidden.get("bbsid") or "",
            "show_ai_enc": hidden.get("showAIEnc") or "",
            "user_id": hidden.get("userId") or self.uid or "",
            "hidden_fields": hidden,
            "nav_urls": nav,
        }

    def _mooc2_base_query(self, course_ctx: dict[str, Any]) -> str:
        """Build the standard mooc2-ans query string used by `course-stu.js`."""
        params = {
            "courseid": course_ctx["course_id"],
            "clazzid": course_ctx["class_id"],
            "cpi": course_ctx["cpi"],
            "ut": "s",
            "t": course_ctx.get("t") or str(int(time.time() * 1000)),
            "userId": course_ctx.get("user_id") or "",
            "enc2": course_ctx.get("enc2") or "",
            "stuenc": course_ctx.get("enc") or "",
        }
        return urllib.parse.urlencode(params)

    def get_notices(self, course_ctx: dict[str, Any]) -> dict[str, Any]:
        """Fetch course notices & grading criteria (`coursenotices`)."""
        url = (
            "https://mooc2-ans.chaoxing.com/mooc2-ans/mycourse/coursenotices?"
            + urllib.parse.urlencode(
                {
                    "courseId": course_ctx["course_id"],
                    "clazzId": course_ctx["class_id"],
                    "cpi": course_ctx["cpi"],
                }
            )
        )
        final_url, html_text = self.request_text(
            url,
            headers={
                "Referer": course_ctx["url"],
                "X-Requested-With": "XMLHttpRequest",
            },
        )
        return {
            "url": final_url,
            "text": html_to_text(html_text),
            "html_length": len(html_text),
        }

    def list_chapters(self, course_ctx: dict[str, Any]) -> dict[str, Any]:
        """Fetch course chapter tree & task-point completion status (`studentcourse`)."""
        url = f"https://mooc2-ans.chaoxing.com/mooc2-ans/mycourse/studentcourse?{self._mooc2_base_query(course_ctx)}"
        final_url, html_text = self.request_text(url, headers={"Referer": course_ctx["url"]})
        parsed = parse_chapters_html(html_text)
        parsed["url"] = final_url
        return parsed

    def list_homeworks(self, course_ctx: dict[str, Any]) -> list[HomeworkItem]:
        """Fetch homework list HTML using a freshly extracted course context."""
        cid = course_ctx["course_id"]
        clid = course_ctx["class_id"]
        wenc = course_ctx["work_enc"]
        if not (cid and clid and wenc):
            raise ChaoxingError(
                f"Missing course parameters for homework list (course_id={cid}, class_id={clid}, work_enc={'set' if wenc else 'missing'})"
            )
        nav = course_ctx.get("nav_urls", {})
        base_work_url = nav.get("作业") or nav.get("zy") or "https://mooc1.chaoxing.com/mooc2/work/list"
        if base_work_url.startswith("/"):
            base_work_url = "https://mooc1.chaoxing.com" + base_work_url
        base_work_url = upgrade_chaoxing_https(base_work_url)

        sep = "&" if "?" in base_work_url else "?"
        params = urllib.parse.urlencode(
            {
                "courseId": cid,
                "classId": clid,
                "cpi": course_ctx.get("cpi") or "",
                "ut": "s",
                "t": course_ctx.get("t") or "",
                "stuenc": course_ctx.get("enc") or "",
                "enc": wenc,
            }
        )
        hw_url = f"{base_work_url}{sep}{params}"
        _, hw_html = self.request_text(
            hw_url,
            headers={
                "Referer": course_ctx["url"],
                "X-Requested-With": "XMLHttpRequest",
            },
        )
        return parse_homework_list_html(hw_html)

    def get_homework_detail(
        self,
        detail_url: str,
        *,
        referer: str = "https://mooc1.chaoxing.com/",
        resolve_attachments: bool = True,
    ) -> dict[str, Any]:
        """Fetch homework detail page, extracting questions, prompt text & attachments."""
        url = upgrade_chaoxing_https(detail_url)
        final_url, detail_html = self.request_text(url, headers={"Referer": referer})
        questions = parse_questions_html(detail_html)
        attachments = extract_attachments_from_html(detail_html)

        if resolve_attachments:
            for att in attachments:
                if att.object_id and not att.url:
                    try:
                        meta = self.resolve_ananas_object(att.object_id)
                        att.url = upgrade_chaoxing_https(str(meta.get("download") or ""))
                        if meta.get("filename"):
                            att.name = str(meta["filename"])
                        size_val = meta.get("length") if meta.get("length") is not None else meta.get("size")
                        if size_val is not None:
                            att.size = int(size_val)
                    except Exception:
                        pass

        prompt_text = html_to_text(detail_html)
        return {
            "url": final_url,
            "html_length": len(detail_html),
            "question_count": len(questions),
            "questions": [asdict(q) for q in questions],
            "attachments": [asdict(a) for a in attachments],
            "prompt_text": prompt_text,
            "_raw_html": detail_html,
        }

    def resolve_ananas_object(self, object_id: str) -> dict[str, Any]:
        """Resolve a Chaoxing `ananas` objectid into filename, length & download URL."""
        url = f"https://mooc1.chaoxing.com/ananas/status/{urllib.parse.quote(object_id)}"
        _, text = self.request_text(
            url,
            headers={"Referer": "https://mooc1.chaoxing.com/"},
            throttle=False,
            require_auth=False,
        )
        try:
            return json.loads(text)
        except json.JSONDecodeError as exc:
            raise ChaoxingError(f"Non-JSON response from ananas status for {object_id}: {text[:200]}") from exc

    def download_file(
        self,
        url: str,
        dest_dir: Path,
        *,
        filename: str | None = None,
        referer: str = "https://mooc1.chaoxing.com/",
    ) -> Path:
        """Download an attachment using current Chaoxing cookies (UTF-8 filename safe)."""
        target_dir = Path(dest_dir).expanduser()
        target_dir.mkdir(parents=True, exist_ok=True)
        final_url, content, resp_headers = self.request_bytes(
            upgrade_chaoxing_https(url),
            headers={"Referer": referer},
            throttle=False,
        )
        chosen_name = filename
        if not chosen_name:
            cd = resp_headers.get("Content-Disposition", "")
            m_utf8 = re.search(r"filename\*\s*=\s*UTF-8''([^;]+)", cd, re.IGNORECASE)
            m_plain = re.search(r'filename\s*=\s*"?([^";]+)"?', cd, re.IGNORECASE)
            if m_utf8:
                chosen_name = urllib.parse.unquote(m_utf8.group(1))
            elif m_plain:
                chosen_name = _fix_header_filename(m_plain.group(1).strip())
        if not chosen_name:
            chosen_name = urllib.parse.unquote(Path(urllib.parse.urlparse(final_url).path).name) or "chaoxing-attachment.bin"

        safe_name = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", Path(chosen_name).name).strip() or "attachment.bin"
        out_path = target_dir / safe_name
        out_path.write_bytes(content)
        return out_path

    def list_exams(self, course_ctx: dict[str, Any]) -> list[ExamItem]:
        """Fetch course exam list using live `course-stu.js` parameters."""
        cid = course_ctx["course_id"]
        clid = course_ctx["class_id"]
        eenc = course_ctx["exam_enc"]
        if not (cid and clid and eenc):
            raise ChaoxingError("Missing course parameters for exam list.")
        url = (
            f"https://mooc1.chaoxing.com/exam-ans/mooc2/exam/exam-list?"
            f"{self._mooc2_base_query(course_ctx)}&enc={eenc}&openc={course_ctx.get('openc', '')}"
        )
        _, html_text = self.request_text(
            url,
            headers={
                "Referer": course_ctx["url"],
                "X-Requested-With": "XMLHttpRequest",
            },
        )
        return parse_exam_list_html(html_text)

    def list_materials(
        self,
        course_ctx: dict[str, Any],
        *,
        folder_id: str | None = None,
    ) -> dict[str, Any]:
        """Fetch course materials (`stu-datalist`), supporting subfolder traversal via `folder_id`."""
        url = f"https://mooc2-ans.chaoxing.com/mooc2-ans/coursedata/stu-datalist?{self._mooc2_base_query(course_ctx)}"
        if folder_id:
            url += f"&dataId={urllib.parse.quote(str(folder_id))}&type=1"
        final_url, html_text = self.request_text(url, headers={"Referer": course_ctx["url"]})
        items = parse_materials_html(html_text)
        return {
            "url": final_url,
            "folder_id": folder_id or "",
            "item_count": len(items),
            "items": [asdict(it) for it in items],
        }

    def list_activities(
        self,
        course_ctx: dict[str, Any],
        *,
        kind: str = "all",
    ) -> list[ActivityItem]:
        """Fetch read-only mobilelearn activities (attendance/sign-in, AI实践, quizzes)."""
        url = (
            "https://mobilelearn.chaoxing.com/v2/apis/active/student/activelist?"
            + urllib.parse.urlencode(
                {
                    "fid": "0",
                    "courseId": course_ctx["course_id"],
                    "classId": course_ctx["class_id"],
                    "showNotStartedActive": "0",
                }
            )
        )
        _, raw_text = self.request_text(
            url,
            headers={
                "Referer": "https://mobilelearn.chaoxing.com/",
                "X-Requested-With": "XMLHttpRequest",
            },
        )
        try:
            payload = json.loads(raw_text)
        except json.JSONDecodeError as exc:
            raise ChaoxingError(f"Non-JSON response from mobilelearn activelist: {raw_text[:200]}") from exc
        items = parse_activities_json(payload)
        if kind == "sign":
            items = [x for x in items if x.active_type in (2, 74)]
        elif kind == "ai":
            items = [x for x in items if x.active_type == 77 or "ai" in x.name.lower()]
        return items

    def get_ai_workbench(self, course_ctx: dict[str, Any]) -> dict[str, Any]:
        """Inspect AI workbench (`AI助教` / `stuAiWorkBenchAgent`, strictly read-only)."""
        nav = course_ctx.get("nav_urls", {})
        wb_url = nav.get("AI助教") or nav.get("ai_workbench") or (
            "https://mooc1.chaoxing.com/course-ans/ai/getStuAiWorkBench?"
            + urllib.parse.urlencode(
                {
                    "courseId": course_ctx["course_id"],
                    "clazzId": course_ctx["class_id"],
                    "cpi": course_ctx["cpi"],
                    "ut": "s",
                }
            )
        )
        sep = "&" if "?" in wb_url else "?"
        wb_url = f"{upgrade_chaoxing_https(wb_url)}{sep}t={course_ctx.get('t', '')}&stuenc={course_ctx.get('enc', '')}"
        final_url, wb_html = self.request_text(wb_url, headers={"Referer": course_ctx["url"]})
        tabs = [
            {"iframe_id": m[0], "url": upgrade_chaoxing_https(html_lib.unescape(m[1]))}
            for m in re.findall(r'iframeId="([^"]+)"[^>]*hrefStr="([^"]+)"', wb_html)
        ]

        ai_practice_url = ""
        agent_summary = ""
        agent_tab = next((t for t in tabs if "stuAiWorkBenchAgent" in t["url"]), None)
        if agent_tab:
            _, agent_html = self.request_text(agent_tab["url"], headers={"Referer": final_url})
            agent_summary = html_to_text(agent_html)
            m_prac = re.search(
                r'(https?://mooc2-ans\.chaoxing\.com/mooc2-ans/qbank-ai/aiPracticeAssistant[^"\']+)',
                agent_html,
            )
            if m_prac:
                ai_practice_url = upgrade_chaoxing_https(html_lib.unescape(m_prac.group(1)))

        return {
            "url": final_url,
            "tabs": tabs,
            "ai_practice_assistant_url": ai_practice_url,
            "agent_text_preview": agent_summary[:1500],
        }

    def _request_json_get_or_post(
        self,
        url: str,
        *,
        method: str = "GET",
        referer: str,
        data: bytes | None = None,
        extra_headers: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        headers = {
            "Referer": referer,
            "X-Requested-With": "XMLHttpRequest",
            "Accept": "application/json, text/plain, */*",
        }
        if extra_headers:
            headers.update(extra_headers)
        payload_bytes = b"" if (method.upper() == "POST" and data is None) else data
        _, raw_text = self.request_text(url, data=payload_bytes, headers=headers)
        try:
            parsed = json.loads(raw_text)
        except json.JSONDecodeError as exc:
            raise ChaoxingError(f"Non-JSON response from {url}: {raw_text[:200]}") from exc
        if not isinstance(parsed, dict):
            raise ChaoxingError(f"Unexpected JSON root type from {url}: {type(parsed).__name__}")
        return parsed

    def get_task_engine_summary(self, course_ctx: dict[str, Any]) -> dict[str, Any]:
        """Fetch dynamic `task.chaoxing.com` task-engine groups, plans, and progress (read-only).

        Discovers tasks dynamically via `mobilelearn.chaoxing.com/v2/apis/active/getData`
        and follows `jumpStudyPlanList` to obtain `encryTaskUserId`. Never hardcodes
        group or plan counts.
        """
        cid = course_ctx["course_id"]
        clid = course_ctx["class_id"]
        if not (cid and clid):
            raise ChaoxingError("Missing course_id or class_id for task-engine query.")

        get_data_url = (
            "https://mobilelearn.chaoxing.com/v2/apis/active/getData?"
            + urllib.parse.urlencode(
                {
                    "DB_STRATEGY": "DEFAULT",
                    "courseId": cid,
                    "classId": clid,
                }
            )
        )
        raw_gd = self._request_json_get_or_post(
            get_data_url, referer="https://mobilelearn.chaoxing.com/"
        )
        entries = raw_gd.get("data") if isinstance(raw_gd.get("data"), list) else []
        tasks: list[dict[str, Any]] = []

        for entry in entries:
            if not isinstance(entry, dict):
                continue
            task_id = entry.get("id")
            if not task_id:
                continue
            task_summary: dict[str, Any] = {
                "task_id": str(task_id),
                "name": str(entry.get("name") or "").strip(),
                "type": str(entry.get("type") or ""),
                "create_date": str(entry.get("createDate") or ""),
                "last_study_date": str(entry.get("lastStudyDateStr") or ""),
                "qualify_status": str(entry.get("userTaskQualifyStatus") or ""),
                "plan_count": entry.get("planCount"),
                "plan_finish_count": entry.get("planFinishCount"),
                "progress": entry.get("taskStudyProgress"),
                "speed_percent": None,
                "qualified": None,
                "groups": [],
                "standards": [],
            }

            jump_url = (
                "https://task.chaoxing.com/api/v1/middlePageApi/jumpStudyPlanList?"
                + urllib.parse.urlencode({"taskId": str(task_id), "moocClassId": str(clid)})
            )
            final_url, _ = self.request_text(
                jump_url,
                headers={"Referer": "https://mobilelearn.chaoxing.com/"},
            )
            qs = urllib.parse.parse_qs(urllib.parse.urlparse(final_url).query)
            enc_task_user_id = (qs.get("encryTaskUserId") or [""])[0]
            if not enc_task_user_id:
                task_summary["error"] = f"Could not extract encryTaskUserId from redirect: {final_url}"
                tasks.append(task_summary)
                continue
            task_summary["encry_task_user_id"] = enc_task_user_id

            enc_q = urllib.parse.quote(enc_task_user_id, safe="")
            task_ref = "https://task.chaoxing.com/"

            # 1) Speed of progress
            try:
                sp = self._request_json_get_or_post(
                    f"https://task.chaoxing.com/userStudyTask/getTaskSpeedOfProgress?encryTaskUserId={enc_q}",
                    method="POST",
                    referer=task_ref,
                )
                sp_data = sp.get("data") if isinstance(sp.get("data"), dict) else {}
                task_summary["plan_finish_count"] = sp_data.get("completeNum", task_summary["plan_finish_count"])
                task_summary["plan_count"] = sp_data.get("studyPlanNum", task_summary["plan_count"])
                task_summary["speed_percent"] = sp_data.get("speedOfprogress")
            except ChaoxingError as exc:
                task_summary["progress_error"] = str(exc)

            # 2) Dynamic groups & per-group plans
            grp_resp = self._request_json_get_or_post(
                f"https://task.chaoxing.com/userStudyPlan/getGroupData?encryTaskUserId={enc_q}",
                method="POST",
                referer=task_ref,
            )
            raw_groups = grp_resp.get("data") if isinstance(grp_resp.get("data"), list) else []
            for g in raw_groups:
                if not isinstance(g, dict):
                    continue
                tg = g.get("taskGroup") if isinstance(g.get("taskGroup"), dict) else {}
                enc_gid = str(g.get("encryptGroupId") or "")
                plans_out: list[dict[str, Any]] = []
                if enc_gid:
                    egid_q = urllib.parse.quote(enc_gid, safe="")
                    pl_resp = self._request_json_get_or_post(
                        f"https://task.chaoxing.com/userStudyPlan/getPlanDataByGroupId"
                        f"?encryTaskUserId={enc_q}&encryGroupId={egid_q}",
                        method="POST",
                        referer=task_ref,
                    )
                    raw_plans = pl_resp.get("data") if isinstance(pl_resp.get("data"), list) else []
                    for p in raw_plans:
                        if not isinstance(p, dict):
                            continue
                        score_obj = p.get("score") if isinstance(p.get("score"), dict) else {}
                        plans_out.append(
                            {
                                "plan_id": str(p.get("planId") or ""),
                                "encrypt_plan_id": str(p.get("encryptPlanId") or ""),
                                "name": str(p.get("name") or "").strip(),
                                "plan_type": p.get("planType"),
                                "plan_type_name": str(p.get("planTypeName") or "").strip(),
                                "is_finish": bool(p.get("isFinish")),
                                "job_complete_rate": p.get("jobCompleteRate"),
                                "allow_study": bool(p.get("planAllowStudy", True)),
                                "allow_condition": str(p.get("planAllowStudyCondition") or ""),
                                "external_data_id": str(p.get("externalDataId") or ""),
                                "start_date": str(p.get("startDateStr") or ""),
                                "end_date": str(p.get("endDateStr") or ""),
                                "hyper_link": upgrade_chaoxing_https(str(p.get("hyperLink") or "")),
                                "total_score": score_obj.get("totalScore"),
                                "work_status": score_obj.get("workStatus"),
                                "ai_publish_uuid": str(score_obj.get("aiPublishRelationUuid") or ""),
                            }
                        )
                task_summary["groups"].append(
                    {
                        "group_id": str(tg.get("id") or ""),
                        "sort": tg.get("sort"),
                        "name": str(tg.get("name") or "").strip(),
                        "allow_study": bool(g.get("groupAllowStudy")),
                        "unlock_condition": str(g.get("groupAllowStudyCondition") or ""),
                        "plan_count": len(plans_out),
                        "plans": plans_out,
                    }
                )

            # 3) Pass standards
            try:
                std_resp = self._request_json_get_or_post(
                    f"https://task.chaoxing.com/userStudyPlan/getUserStandard?encryTaskUserId={enc_q}",
                    method="GET",
                    referer=task_ref,
                )
                std_data = std_resp.get("data") if isinstance(std_resp.get("data"), dict) else {}
                qualify_dto = (
                    std_data.get("userTaskQualifyDTO")
                    if isinstance(std_data.get("userTaskQualifyDTO"), dict)
                    else {}
                )
                task_summary["qualified"] = qualify_dto.get("qualified")
                for item in qualify_dto.get("passStandardCalcResultDTOList") or []:
                    if not isinstance(item, dict):
                        continue
                    pbo = item.get("planUserBO") if isinstance(item.get("planUserBO"), dict) else {}
                    pl = pbo.get("plan") if isinstance(pbo.get("plan"), dict) else {}
                    task_summary["standards"].append(
                        {
                            "name": str(pl.get("name") or "").strip(),
                            "plan_type": pl.get("planType"),
                            "method": str(item.get("standardPlanTypeMethod") or ""),
                            "determine_type": str(item.get("eachSetPlanDetermineType") or ""),
                            "finish": pbo.get("finish"),
                            "standard_is_set": bool(item.get("standardIsSet")),
                            "qualified": bool(item.get("qualified")),
                            "current_score_val": item.get("currentScoreVal"),
                            "current_score_str": str(item.get("currentScoreStr") or ""),
                        }
                    )
            except ChaoxingError as exc:
                task_summary["standard_error"] = str(exc)

            tasks.append(task_summary)

        return {
            "course_id": cid,
            "class_id": clid,
            "task_count": len(tasks),
            "tasks": tasks,
        }

    def get_plan_study_url(
        self,
        encry_task_user_id: str,
        encrypt_plan_id: str,
        *,
        study_jump_type: int = 0,
    ) -> dict[str, Any]:
        """Resolve a task-engine plan's live target URL via `POST /userStudyPlan/getToStudyUrl`.

        Works for unstarted AI实践 plans (where `hyperLink` and `aiPublishRelationUuid`
        in `getPlanDataByGroupId` are initially empty), returning the official
        `mooc2-ans.chaoxing.com/ai-evaluate/v2/answer?...&publishRelationUuid=...` URL.
        """
        if not (encry_task_user_id and encrypt_plan_id):
            raise ChaoxingError("get_plan_study_url requires both encry_task_user_id and encrypt_plan_id.")
        endpoint = (
            "https://task.chaoxing.com/userStudyPlan/getToStudyUrl?"
            + urllib.parse.urlencode(
                {
                    "encryptPlanId": encrypt_plan_id,
                    "encryTaskUserId": encry_task_user_id,
                    "studyJumpType": str(study_jump_type),
                    "isInterface": "false",
                }
            )
        )
        resp = self._request_json_get_or_post(
            endpoint,
            method="POST",
            referer="https://task.chaoxing.com/",
        )
        data = resp.get("data") if isinstance(resp.get("data"), dict) else {}
        url = upgrade_chaoxing_https(str(data.get("url") or "").strip())
        return {
            "ok": bool(resp.get("result")) and bool(url),
            "url": url,
            "data": data,
            "message": str(resp.get("message") or ""),
        }

    def resolve_ai_practice_plan(
        self,
        course_ctx: dict[str, Any],
        *,
        plan_query: str | None = None,
        prefer_todo: bool = True,
        summary: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Resolve a scored AI实践 task plan and its direct `publishRelationUuid` URL over pure HTTP.

        Resolution order for the selected plan:
        1. `hyper_link` if it already carries `situationalDialogue` or `publishRelationUuid=`
        2. `POST https://task.chaoxing.com/userStudyPlan/getToStudyUrl` using `encry_task_user_id` + `encrypt_plan_id`
        3. Direct URL built from `ai_publish_uuid` + `course_id` + `class_id` (when previously started)
        """
        task_summary = summary if summary is not None else self.get_task_engine_summary(course_ctx)
        cid = str(task_summary.get("course_id") or course_ctx.get("course_id") or "")
        clid = str(task_summary.get("class_id") or course_ctx.get("class_id") or "")

        candidates: list[dict[str, Any]] = []
        for t in task_summary.get("tasks") or []:
            enc_tu = str(t.get("encry_task_user_id") or "")
            for g in t.get("groups") or []:
                g_allow = bool(g.get("allow_study", True))
                for p in g.get("plans") or []:
                    if p.get("plan_type") == 15 or "AI实践" in (p.get("plan_type_name") or ""):
                        candidates.append(
                            {
                                "task_id": str(t.get("task_id") or ""),
                                "task_name": str(t.get("name") or ""),
                                "encry_task_user_id": enc_tu,
                                "group_sort": g.get("sort"),
                                "group_name": str(g.get("name") or ""),
                                "group_allow_study": g_allow,
                                "plan": p,
                            }
                        )

        if not candidates:
            raise ChaoxingError("No AI实践 plan found in task-engine summary for this course.")

        selected: dict[str, Any] | None = None
        if plan_query and plan_query.strip():
            q = plan_query.strip()
            q_low = q.lower()
            for item in candidates:
                if str(item["plan"].get("plan_id") or "") == q:
                    selected = item
                    break
            if selected is None:
                for item in candidates:
                    if str(item["plan"].get("name") or "").strip().lower() == q_low:
                        selected = item
                        break
            if selected is None:
                matched = [
                    item
                    for item in candidates
                    if q_low in f"{item['group_name']} {item['plan'].get('name', '')}".lower()
                ]
                if matched:
                    # Prefer unfinished unlocked match if multiple share a substring
                    unfinished_matched = [
                        m for m in matched
                        if m["group_allow_study"] and m["plan"].get("allow_study", True) and not m["plan"].get("is_finish")
                    ]
                    selected = unfinished_matched[0] if unfinished_matched else matched[0]
            if selected is None:
                avail = ", ".join(
                    f"{c['plan'].get('name')}(planId={c['plan'].get('plan_id') or '-'}, "
                    f"{'DONE' if c['plan'].get('is_finish') else 'TODO'})"
                    for c in candidates
                )
                raise ChaoxingError(f"No AI实践 plan matching '{plan_query}'. Available: {avail}")
        else:
            unlocked_todo = [
                c
                for c in candidates
                if c["group_allow_study"]
                and c["plan"].get("allow_study", True)
                and not c["plan"].get("is_finish")
            ]
            any_todo = [c for c in candidates if not c["plan"].get("is_finish")]
            unlocked_any = [
                c for c in candidates if c["group_allow_study"] and c["plan"].get("allow_study", True)
            ]
            if prefer_todo and unlocked_todo:
                selected = unlocked_todo[0]
            elif prefer_todo and any_todo:
                selected = any_todo[0]
            elif unlocked_any:
                selected = unlocked_any[-1]
            else:
                selected = candidates[-1]

        plan = selected["plan"]
        resolved_url = ""
        url_source = ""
        jump_error = ""

        # 1) Direct hyper_link from plan list
        hlink = str(plan.get("hyper_link") or "").strip()
        if hlink and ("publishRelationUuid=" in hlink or "situationalDialogue" in hlink):
            resolved_url = upgrade_chaoxing_https(hlink)
            url_source = "hyper_link"

        # 2) Pure-HTTP task-engine jump endpoint (works for unstarted tasks!)
        if not resolved_url:
            enc_tu = selected["encry_task_user_id"]
            enc_pid = str(plan.get("encrypt_plan_id") or "").strip()
            if enc_tu and enc_pid:
                try:
                    jump_res = self.get_plan_study_url(enc_tu, enc_pid)
                    cand_url = str(jump_res.get("url") or "").strip()
                    if cand_url and (
                        "publishRelationUuid=" in cand_url
                        or "situationalDialogue" in cand_url
                        or "/ai-evaluate/v2/answer" in cand_url
                    ):
                        resolved_url = cand_url
                        url_source = "getToStudyUrl"
                except ChaoxingError as exc:
                    jump_error = str(exc)

        # 3) Fallback for previously started tasks that already expose ai_publish_uuid
        if not resolved_url:
            ai_uuid = str(plan.get("ai_publish_uuid") or "").strip()
            if ai_uuid and cid and clid:
                resolved_url = build_clean_ai_practice_url(cid, clid, ai_uuid)
                url_source = "ai_publish_uuid"

        clean_url = resolved_url
        if resolved_url:
            try:
                clean_url = _parse_situational_url_params(resolved_url)["clean_url"]
            except ChaoxingError:
                clean_url = resolved_url

        return {
            "course_id": cid,
            "class_id": clid,
            "task_id": selected["task_id"],
            "task_name": selected["task_name"],
            "group_sort": selected["group_sort"],
            "group_name": selected["group_name"],
            "group_allow_study": selected["group_allow_study"],
            "plan": plan,
            "url": resolved_url,
            "clean_url": clean_url,
            "url_source": url_source,
            "jump_error": jump_error,
            "all_ai_plans": [c["plan"] for c in candidates],
        }

    def get_ai_practice_info(self, url: str) -> dict[str, Any]:
        """Read-only metadata inspection for `mooc2-ans-vue/situationalDialogue` AI实践."""
        params = _parse_situational_url_params(url)
        norm_url = params["url"]
        course_id = params["course_id"]
        class_id = params["class_id"]
        cpi = params["cpi"]
        pub_uuid = params["publish_relation_uuid"]

        base = "https://mooc2-ans.chaoxing.com"
        ans_meta_url = f"{base}/mooc2-ans/ai-evaluate/v2/answer/answer-data-json?" + urllib.parse.urlencode(
            {"courseid": course_id, "clazzid": class_id, "publishRelationUuid": pub_uuid}
        )
        ans_meta_resp = self._request_json_get_or_post(ans_meta_url, referer=norm_url)
        ans_meta = ans_meta_resp.get("data") if isinstance(ans_meta_resp.get("data"), dict) else {}

        cpi_eff = cpi or str(ans_meta.get("cpi") or "")
        load_params: dict[str, str] = {
            "courseid": course_id,
            "clazzid": class_id,
            "publishRelationUuid": pub_uuid,
        }
        if cpi_eff:
            load_params["cpi"] = cpi_eff
        load_url = f"{base}/mooc2-ans/ai-evaluate/v2/answer/load-data?" + urllib.parse.urlencode(load_params)
        load_resp = self._request_json_get_or_post(load_url, referer=norm_url)
        load_data = load_resp.get("data") if isinstance(load_resp.get("data"), dict) else {}

        ai_enc = str(load_data.get("aiEnc") or ans_meta.get("aiEnc") or "")
        model_mode = ""
        if ai_enc and cpi_eff:
            try:
                models_url = f"{base}/ai-ans/ai-evaluate/v2/scene-chat/models?" + urllib.parse.urlencode(
                    {
                        "courseId": course_id,
                        "clazzId": class_id,
                        "cpi": cpi_eff,
                        "aiEnc": ai_enc,
                        "isPreview": "0",
                    }
                )
                models_resp = self._request_json_get_or_post(models_url, referer=norm_url)
                mdata = models_resp.get("data") if isinstance(models_resp.get("data"), dict) else {}
                model_mode = str(mdata.get("mode") or "")
            except ChaoxingError:
                pass

        pub_setting = (
            load_data.get("publishSetting")
            if isinstance(load_data.get("publishSetting"), dict)
            else {}
        )
        return {
            "url": norm_url,
            "clean_url": params["clean_url"],
            "course_id": course_id,
            "class_id": class_id,
            "cpi": cpi_eff,
            "publish_relation_uuid": pub_uuid,
            "title": str(load_data.get("title") or "").strip(),
            "start_time": str(load_data.get("startTime") or ""),
            "end_time": str(load_data.get("endTime") or ""),
            "task_ended": str(load_data.get("taskEndedFlag") or "") == "1",
            "requirement": str(load_data.get("requirement") or "").strip(),
            "scene": str(load_data.get("scene") or "").strip(),
            "user_character": str(load_data.get("userCharacter") or "").strip(),
            "ai_character": str(load_data.get("aiCharacter") or "").strip(),
            "prologue": str(load_data.get("prologueContent") or "").strip(),
            "score_strict_level": str(load_data.get("scoreStrictLevelStr") or ""),
            "reach_standard": pub_setting.get("reachStandard"),
            "score_type": pub_setting.get("scoreType"),
            "not_allow_paste": bool(pub_setting.get("notAllowPaste") == 1),
            "answer_count": load_data.get("answerCount"),
            "score_count": load_data.get("scoreCount"),
            "remain_answer_count": load_data.get("remainAnswerCount"),
            "remain_score_count": load_data.get("remainScoreCount"),
            "answer_count_limit": load_data.get("answerCountLimit"),
            "scene_chat_call_time_limit": load_data.get("sceneChatCallTimeLimit"),
            "image_enabled": bool(load_data.get("sceneChatImageEnabled")),
            "model_mode": model_mode,
            "record_uuid": str(load_data.get("recordUuid") or ""),
            "answer_uuid": str(load_data.get("answerUuid") or ""),
            "record_status": load_data.get("recordStatus"),
            "message_count": len(load_data.get("messages") or [])
            if isinstance(load_data.get("messages"), list)
            else 0,
            "messages": load_data.get("messages")
            if isinstance(load_data.get("messages"), list)
            else [],
            "answer_records": load_data.get("answerRecords") or [],
            "ai_enc": ai_enc,
        }

    def dialogue_init(self, url: str, *, reuse_active: bool = False) -> dict[str, Any]:
        """Start a new `situationalDialogue` session (POST `/answer/init`, consumes 1 attempt).

        When ``reuse_active=True`` and ``load-data`` reports an unfinished draft
        (``recordStatus == 0`` with non-empty ``recordUuid``), returns the active
        session without calling ``/answer/init``.
        """
        params = _parse_situational_url_params(url)
        info = self.get_ai_practice_info(params["url"])
        if reuse_active and info.get("record_uuid") and info.get("record_status") == 0:
            return {
                "ok": True,
                "reused_active": True,
                "url": params["url"],
                "clean_url": params["clean_url"],
                "record_uuid": info["record_uuid"],
                "answer_uuid": info.get("answer_uuid") or "",
                "title": info.get("title"),
                "remain_answer_count": info.get("remain_answer_count"),
                "remain_score_count": info.get("remain_score_count"),
                "message_count": info.get("message_count", 0),
                "ai_enc_present": bool(info.get("ai_enc")),
                "prologue": info.get("prologue"),
            }
        cpi_eff = params["cpi"] or str(info.get("cpi") or "")
        body = urllib.parse.urlencode(
            {
                "courseid": params["course_id"],
                "clazzid": params["class_id"],
                "cpi": cpi_eff,
                "publishRelationUuid": params["publish_relation_uuid"],
                "scene": info.get("scene") or "",
            }
        ).encode("utf-8")
        resp = self._request_json_get_or_post(
            "https://mooc2-ans.chaoxing.com/mooc2-ans/ai-evaluate/v2/answer/init",
            method="POST",
            referer=params["url"],
            data=body,
            extra_headers={"Content-Type": "application/x-www-form-urlencoded;charset=UTF-8"},
        )
        data = resp.get("data") if isinstance(resp.get("data"), dict) else {}
        record_uuid = str(data.get("recordUuid") or "")
        if not record_uuid:
            raise ChaoxingError(f"dialogue_init returned no recordUuid: {resp}")
        remain_after = info.get("remain_answer_count")
        try:
            refreshed = self.get_ai_practice_info(params["url"])
            if refreshed.get("remain_answer_count") is not None:
                remain_after = refreshed.get("remain_answer_count")
        except ChaoxingError:
            pass
        return {
            "ok": True,
            "reused_active": False,
            "url": params["url"],
            "clean_url": params["clean_url"],
            "record_uuid": record_uuid,
            "answer_uuid": str(data.get("answerUuid") or ""),
            "pic_preview_prefix": str(data.get("picPreviewPrefix") or ""),
            "title": info.get("title"),
            "remain_answer_count_before": info.get("remain_answer_count"),
            "remain_answer_count": remain_after,
            "ai_enc_present": bool(info.get("ai_enc")),
            "prologue": info.get("prologue"),
            "response": resp,
        }

    def dialogue_send(
        self,
        url: str,
        record_uuid: str,
        text: str,
        *,
        attachments: list[str] | None = None,
        model_id: str | None = None,
    ) -> dict[str, Any]:
        """Send one turn to `POST /ai-ans/ai-evaluate/v2/scene-chat` and parse SSE reply."""
        if not text or not text.strip():
            raise ChaoxingError("dialogue_send requires non-empty message text.")
        params = _parse_situational_url_params(url)
        info = self.get_ai_practice_info(params["url"])
        ai_enc = str(info.get("ai_enc") or "")
        if not ai_enc:
            raise ChaoxingError("Could not obtain aiEnc from load-data.")
        cpi_eff = params["cpi"] or str(info.get("cpi") or "")
        query_dict: dict[str, str] = {
            "courseId": params["course_id"],
            "clazzId": params["class_id"] or "0",
            "cpi": cpi_eff,
            "aiEnc": ai_enc,
            "recordUuid": record_uuid,
            "isPreview": "0",
            "isUseJson": "true",
        }
        if model_id:
            query_dict["modelId"] = model_id
        body_dict: dict[str, str] = {"userMessage": text}
        if attachments:
            body_dict["attachment"] = json.dumps(attachments, ensure_ascii=False)
        endpoint = "https://mooc2-ans.chaoxing.com/ai-ans/ai-evaluate/v2/scene-chat?" + urllib.parse.urlencode(query_dict)
        _, raw_sse = self.request_text(
            endpoint,
            data=urllib.parse.urlencode(body_dict).encode("utf-8"),
            headers={
                "Referer": params["url"],
                "Content-Type": "application/x-www-form-urlencoded;charset=UTF-8",
                "Accept": "text/event-stream, */*",
            },
        )
        parsed = parse_scene_chat_sse(raw_sse)
        return {"ok": True, "record_uuid": record_uuid, **parsed}

    def dialogue_submit(self, url: str, record_uuid: str) -> dict[str, Any]:
        """Submit a `situationalDialogue` session and parse `evaluate/stream` SSE score."""
        params = _parse_situational_url_params(url)
        info = self.get_ai_practice_info(params["url"])
        ai_enc = str(info.get("ai_enc") or "")
        if not ai_enc:
            raise ChaoxingError("Could not obtain aiEnc from load-data.")
        cpi_eff = params["cpi"] or str(info.get("cpi") or "")
        submit_resp = self._request_json_get_or_post(
            "https://mooc2-ans.chaoxing.com/mooc2-ans/ai-evaluate/v2/answer/submit",
            method="POST",
            referer=params["url"],
            data=urllib.parse.urlencode(
                {
                    "courseid": params["course_id"],
                    "clazzid": params["class_id"],
                    "cpi": cpi_eff,
                    "recordUuid": record_uuid,
                }
            ).encode("utf-8"),
            extra_headers={"Content-Type": "application/x-www-form-urlencoded;charset=UTF-8"},
        )
        stream_url = "https://mooc2-ans.chaoxing.com/ai-ans/ai-evaluate/v2/evaluate/stream?" + urllib.parse.urlencode(
            {
                "courseId": params["course_id"],
                "clazzId": params["class_id"] or "0",
                "cpi": cpi_eff,
                "aiEnc": ai_enc,
                "recordUuid": record_uuid,
                "isPreview": "0",
                "useJsonScheme": "true",
            }
        )
        _, raw_sse = self.request_text(
            stream_url,
            headers={
                "Referer": params["url"],
                "Accept": "text/event-stream, */*",
            },
        )
        eval_res = parse_evaluate_stream_sse(raw_sse)
        return {
            "ok": True,
            "record_uuid": record_uuid,
            "submit_response": submit_resp,
            "evaluation": eval_res,
        }

    def inspect_dowork(self, url: str) -> dict[str, Any]:
        """Fetch an unsubmitted `mooc2/work/dowork` page over HTTP (read-only)."""
        norm_url = upgrade_chaoxing_https(url.strip())
        final_url, page_html = self.request_text(
            norm_url,
            headers={"Referer": "https://task.chaoxing.com/"},
        )
        return parse_dowork_html(page_html, url=final_url)

    def upload_dowork_attachment(self, dowork_url: str, file_path: Path) -> dict[str, Any]:
        """Pure-stdlib multipart upload to Chaoxing `ueditorupload/attachment`."""
        target = Path(file_path).expanduser().resolve()
        if not target.is_file():
            raise ChaoxingError(f"Attachment file not found: {target}")
        data = target.read_bytes()
        if not data:
            raise ChaoxingError(f"Attachment file is empty: {target}")
        if len(data) > 500 * 1024 * 1024:
            raise ChaoxingError(f"Attachment exceeds 500MB limit: {target}")
        ext = target.suffix.lstrip(".").lower()
        if ext in ("html", "gif"):
            raise ChaoxingError(f"Chaoxing local attachment upload blocks .{ext} files.")

        info = self.inspect_dowork(dowork_url)
        tokens = info.get("hidden_tokens") or {}
        upload_enc = tokens.get("uploadEnc") or ""
        upload_ts = tokens.get("uploadTimeStamp") or ""
        uid = tokens.get("userId") or tokens.get("uploadUid") or ""
        upload_type = tokens.get("uploadtype") or "work"
        if not (upload_enc and upload_ts and uid):
            raise ChaoxingError("Missing uploadEnc/uploadTimeStamp/userId tokens on dowork page.")

        upload_url = "https://mooc1.chaoxing.com/upload-ans/ueditorupload/attachment?" + urllib.parse.urlencode(
            {
                "uploadtype": upload_type,
                "source": "1",
                "enc2": upload_enc,
                "t": upload_ts,
                "uid": uid,
            }
        )
        ctype = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
        body, mp_header = multipart_encode("upfile", target.name, data, ctype)
        _, raw_resp = self.request_text(
            upload_url,
            data=body,
            headers={
                "Content-Type": mp_header,
                "Referer": info["url"],
                "Origin": "https://mooc1.chaoxing.com",
            },
            throttle=False,
        )
        try:
            up_json = json.loads(raw_resp)
        except json.JSONDecodeError as exc:
            raise ChaoxingError(f"Non-JSON upload response: {raw_resp[:240]}") from exc
        if up_json.get("state") != "SUCCESS":
            raise ChaoxingError(f"Upload failed: {up_json}")
        up_url = str(up_json.get("url") or "")
        qs = urllib.parse.parse_qs(urllib.parse.urlparse(up_url).query)
        obj_id = (qs.get("objectId") or qs.get("objectid") or [""])[0]
        if not obj_id:
            raise ChaoxingError(f"Upload succeeded without objectId: {up_url}")
        orig_name = str(up_json.get("original") or target.name)
        up_ext = str(up_json.get("fileType") or ext).lstrip(".").lower() or ext
        size_str = format_human_size(int(up_json.get("size") or len(data)))
        return {
            "ok": True,
            "objectid": obj_id,
            "filename": orig_name,
            "filetype": up_ext,
            "filesize": size_str,
            "insert_html": build_insert_attach_html(obj_id, orig_name, up_ext, size_str),
        }

    def save_dowork_draft(
        self,
        dowork_url: str,
        qid: str,
        *,
        text: str = "",
        html_content: str | None = None,
        files: list[Path] | None = None,
    ) -> dict[str, Any]:
        """Save draft (`pyFlag=1`) on an unsubmitted `dowork` question — NEVER final submits."""
        info = self.inspect_dowork(dowork_url)
        action = str(info.get("form_action") or "")
        if not action:
            raise ChaoxingError("Could not locate #submitForm action on dowork page.")
        if action.startswith("/"):
            action = "https://mooc1.chaoxing.com" + action
        action = upgrade_chaoxing_https(action)

        uploaded: list[dict[str, Any]] = []
        attach_html_parts: list[str] = []
        for fpath in files or []:
            up = self.upload_dowork_attachment(dowork_url, Path(fpath))
            uploaded.append({k: v for k, v in up.items() if k != "insert_html"})
            attach_html_parts.append(up["insert_html"])

        if html_content is not None:
            answer_html = html_content
        elif text:
            esc = html_lib.escape(text).replace("\n", "<br/>")
            answer_html = f"<p>{esc}</p>"
        else:
            answer_html = ""
        if attach_html_parts:
            answer_html += "".join(attach_html_parts)

        tokens = dict(info.get("hidden_tokens") or {})
        form_fields = {
            k: tokens.get(k, "")
            for k in (
                "courseId", "classId", "knowledgeid", "cpi", "workRelationId", "workAnswerId",
                "jobid", "standardEnc", "enc_work", "totalQuestionNum", "mooc2",
                "randomOptions", "workTimesEnc",
            )
        }
        form_fields["pyFlag"] = "1"
        form_fields["answerwqbid"] = f"{qid},"
        form_fields[f"answertype{qid}"] = tokens.get(f"answertype{qid}") or "4"
        # Match actual question answertype from parsed questions if available
        for q in info.get("questions") or []:
            if q.get("qid") == qid and q.get("answertype"):
                form_fields[f"answertype{qid}"] = q["answertype"]
                break
        form_fields[f"answer{qid}"] = answer_html

        sep = "&" if "?" in action else "?"
        post_url = f"{action}{sep}pyFlag=1&ua=pc&formType=post&saveStatus=1&version=1"
        resp = self._request_json_get_or_post(
            post_url,
            method="POST",
            referer=info["url"],
            data=urllib.parse.urlencode(form_fields).encode("utf-8"),
            extra_headers={"Content-Type": "application/x-www-form-urlencoded; charset=UTF-8"},
        )
        return {
            "ok": bool(resp.get("status")),
            "saved_draft": bool(resp.get("status")),
            "submitted": False,
            "qid": qid,
            "uploaded_attachments": uploaded,
            "response": resp,
        }
