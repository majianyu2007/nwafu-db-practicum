#!/usr/bin/env python3
"""Zero-dependency Python client for Chaoxing (超星学习通) read-only workflows.

Endpoints, hidden-field rules, and HTML DOM parsing are aligned with
https://github.com/LIXIYAN01/chaoxing-api (MIT License), adapted for:
- Managed-browser CDP cookie reuse (recommended for NWAFU SSO/CAPTCHA safety)
- HTTPS-first requests so Chrome `Secure` cookies are sent reliably
- Practicum report task text & attachment extraction (including `ananas`
  `objectid` resolution and authenticated file downloads)
- Pure Python 3.10+ standard library (zero pip dependencies)
"""

from __future__ import annotations

import base64
import html as html_lib
import http.cookiejar
import json
import os
import re
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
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


class _PlainTextExtractor(HTMLParser):
    """Strip HTML tags cleanly while preserving paragraph/line breaks."""

    _SKIP_TAGS = {"script", "style", "noscript", "svg"}
    _BLOCK_TAGS = {
        "p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6",
        "section", "article", "blockquote", "pre", "hr",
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
    for tag in re.findall(r"<(?:a|li|div)\b[^>]*data-url\s*=\s*[\"'][^\"']+[\"'][^>]*>", page_html, re.IGNORECASE):
        url_m = re.search(r'data-url\s*=\s*["\']([^"\']+)["\']', tag, re.IGNORECASE)
        if not url_m:
            continue
        url = html_lib.unescape(url_m.group(1))
        title_m = re.search(r'title\s*=\s*["\']([^"\']+)["\']', tag, re.IGNORECASE)
        dname_m = re.search(r'dataname\s*=\s*["\']([^"\']+)["\']', tag, re.IGNORECASE)
        if title_m:
            nav[html_lib.unescape(title_m.group(1))] = url
        if dname_m:
            nav[html_lib.unescape(dname_m.group(1))] = url
    return nav


def parse_course_list_html(page_html: str) -> list[Course]:
    """Parse courses from `mooc2-ans.chaoxing.com/visit/courses/list` HTML.

    Uses paired matching (per upstream chaoxing-api fix bbec913) so course
    names never shift against unrelated `title="..."` attributes, and
    deduplicates by `(course_id, class_id)`.
    """
    courses: list[Course] = []
    seen: set[tuple[str, str]] = set()

    # Primary paired pattern: <a href="...stucoursemiddle...">...<span title="Course Name">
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

    # Secondary fallback if Chaoxing renders <a href="...stucoursemiddle..." title="...">
    if not courses:
        alt_re = re.compile(
            r'<a[^>]*href="(https?://[^"]*stucoursemiddle[^"]+)"[^>]*title="([^"]+)"',
            re.IGNORECASE,
        )
        for raw_link, raw_name in alt_re.findall(page_html):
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

        # Extract deadline / remaining time text if present in the <li> block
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
    """Parse `div.questionLi` question blocks from a homework detail page."""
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
            # Open-ended / unsubmitted practicum question fallback (h3.mark_name)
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

        stu_m = re.search(
            r'<span[^>]*class="[^"]*stuAnswerContent[^"]*"[^>]*>(.*?)</span>',
            block,
            re.DOTALL,
        )
        student_answer = html_to_text(stu_m.group(1)) if stu_m else ""

        right_m = re.search(
            r'<span[^>]*class="[^"]*rightAnswerContent[^"]*"[^>]*>(.*?)</span>',
            block,
            re.DOTALL,
        )
        correct_answer = html_to_text(right_m.group(1)) if right_m else ""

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
            or "downloadfile" in href.lower()
            or bool(doc_ext_re.search(href))
        )
        if is_download:
            label = html_to_text(inner)
            _add(name=label, url=href, source="anchor-href")

    return attachments


class ChaoxingClient:
    """HTTP session client for Chaoxing using Python stdlib only."""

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
        """Verify session against `passport2.chaoxing.com/mooc/account`."""
        final_url, page_html = self.request_text(
            "https://passport2.chaoxing.com/mooc/account", throttle=False
        )
        text = html_to_text(page_html)
        lines = [ln for ln in text.splitlines() if ln.strip()]
        return {
            "logged_in": True,
            "uid": self.uid,
            "final_url": final_url,
            "summary_lines": lines[:20],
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
                if needle in c.name.lower() or needle == c.course_id or needle == c.class_id
            ]
        return courses

    def resolve_course(self, query: str) -> Course:
        """Find a single course by exact courseId or substring match on name."""
        courses = self.list_courses()
        q = query.strip()
        for c in courses:
            if c.course_id == q or c.class_id == q:
                return c
        q_low = q.lower()
        exact = [c for c in courses if c.name.lower() == q_low]
        if exact:
            return exact[0]
        partial = [c for c in courses if q_low in c.name.lower()]
        if partial:
            return partial[0]
        available = ", ".join(f"{c.name}({c.course_id})" for c in courses[:10])
        raise ChaoxingError(f"No course matching '{query}'. Sample available: {available}")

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
            "enc": hidden.get("enc") or "",
            "work_enc": hidden.get("workEnc") or hidden.get("enc") or "",
            "exam_enc": hidden.get("examEnc") or hidden.get("enc") or "",
            "openc": hidden.get("openc") or "",
            "fid": hidden.get("fid") or "",
            "bbsid": hidden.get("bbsid") or "",
            "user_id": hidden.get("userId") or self.uid or "",
            "hidden_fields": hidden,
            "nav_urls": nav,
        }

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
        hw_url = f"{base_work_url}{sep}courseId={cid}&classId={clid}&enc={wenc}"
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
                        if meta.get("size") is not None:
                            att.size = int(meta["size"])
                    except Exception:
                        pass

        # Extract main prompt/body text for open practicum tasks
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
        """Resolve a Chaoxing `ananas` objectid into filename & download URL."""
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
        """Download an attachment using current Chaoxing cookies."""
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
                chosen_name = m_plain.group(1)
        if not chosen_name:
            chosen_name = Path(urllib.parse.urlparse(final_url).path).name or "chaoxing-attachment.bin"

        # Sanitize filename to prevent path traversal
        safe_name = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", Path(chosen_name).name).strip() or "attachment.bin"
        out_path = target_dir / safe_name
        out_path.write_bytes(content)
        return out_path

    def list_exams(self, course_ctx: dict[str, Any]) -> list[dict[str, str]]:
        """Fetch course exam list via `examEnc`."""
        cid = course_ctx["course_id"]
        clid = course_ctx["class_id"]
        eenc = course_ctx["exam_enc"]
        if not (cid and clid and eenc):
            raise ChaoxingError("Missing course parameters for exam list.")
        url = f"https://mooc1.chaoxing.com/exam-ans/mooc2/exam/exam-list?courseId={cid}&classId={clid}&enc={eenc}"
        _, html_text = self.request_text(
            url,
            headers={
                "Referer": course_ctx["url"],
                "X-Requested-With": "XMLHttpRequest",
            },
        )
        exams: list[dict[str, str]] = []
        for attrs, body in re.findall(r"<li\b([^>]*)>(.*?)</li>", html_text, re.IGNORECASE | re.DOTALL):
            aria_m = re.search(r'aria-label\s*=\s*"([^"]*)"', attrs, re.IGNORECASE)
            data_m = re.search(r'\bdata\s*=\s*"([^"]*)"', attrs, re.IGNORECASE)
            if not aria_m and not data_m:
                continue
            label = html_lib.unescape(aria_m.group(1)).strip() if aria_m else html_to_text(body)
            exams.append(
                {
                    "label": label,
                    "detail_url": upgrade_chaoxing_https(html_lib.unescape(data_m.group(1))) if data_m else "",
                    "text": html_to_text(body),
                }
            )
        return exams

    def list_materials(self, course_ctx: dict[str, Any]) -> dict[str, Any]:
        """Attempt to fetch course materials (`zl` / stu-datalist) and extract attachments.

        Note: Chaoxing's materials tab is partially JS-driven; if this returns
        empty results, inspect the materials tab in the managed browser.
        """
        cid = course_ctx["course_id"]
        clid = course_ctx["class_id"]
        cpi = course_ctx["cpi"]
        enc = course_ctx["enc"]
        ts = int(time.time() * 1000)
        url = (
            f"https://mooc2-ans.chaoxing.com/mooc2-ans/coursedata/stu-datalist"
            f"?courseid={cid}&clazzid={clid}&cpi={cpi}&ut=s&enc={enc}&t={ts}"
        )
        final_url, html_text = self.request_text(url, headers={"Referer": course_ctx["url"]})
        attachments = extract_attachments_from_html(html_text)
        return {
            "url": final_url,
            "attachment_count": len(attachments),
            "attachments": [asdict(a) for a in attachments],
            "text_preview": html_to_text(html_text)[:3000],
            "note": (
                "If materials are missing, this course's 资料 tab may load via JS; "
                "open the course in the managed browser to view/download."
            ),
        }
