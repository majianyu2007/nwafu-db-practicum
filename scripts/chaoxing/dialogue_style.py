#!/usr/bin/env python3
"""Natural student-dialogue style checker for Chaoxing AI practice.

Shared by `scripts/chaoxing/cli.py`, `scripts/chaoxing/client.py`, and
`scripts/browser/chaoxing_copilot.py` so HTTP and browser paths enforce one
consistent, pure-stdlib conversational quality gate.
"""

from __future__ import annotations

import re
import sys
from typing import Any

STUDENT_CHAT_MIN_CHARS = 25
STUDENT_CHAT_CONFIRM_MIN_CHARS = 6
STUDENT_CHAT_RECOMMENDED_MIN = 60
STUDENT_CHAT_RECOMMENDED_MAX = 260
STUDENT_CHAT_MAX_CHARS = 320
STUDENT_CHAT_MAX_PARAGRAPHS = 2
STUDENT_CHAT_MAX_QUESTIONS = 2
VALID_PHASES = ("opening", "middle", "closing", "confirm")

AI_REPORT_PHRASES = (
    "综上",
    "闭环",
    "维度",
    "如下所示",
    "核心痛点",
    "方案如下",
    "以下为",
    "修正版草案如下",
    "修正草案如下",
)

# Concrete business example / scenario cues (non-blocking hint check in opening & middle turns).
_CONCRETE_EXAMPLE_RES = (
    re.compile(r"比如说"),
    re.compile(r"比如"),
    re.compile(r"举个例子"),
    re.compile(r"打个比方"),
    re.compile(r"比方说"),
    re.compile(r"例如"),
    re.compile(r"就像"),
    re.compile(r"像[^。！？!?\n]{1,40}(?:这样|这种|一样)"),
    re.compile(r"假如"),
    re.compile(r"要是"),
    re.compile(r"如果[^。！？!?\n]{1,40}(?:的话|了|时|后|时候)"),
    re.compile(r"假设"),
    re.compile(r"一旦[^。！？!?\n]{1,30}"),
    re.compile(r"(?<![这那每哪第])(?:\d+|[一二两三四五六七八九十百千万]+)\s*(?:块钱|元|角|天|小时|分钟|周|个月|年|本|节课?|张|件|份|次|人|条|笔|单|折|倍)"),
    re.compile(r"(?:退号|退款|退卡|退课|退货|超期|逾期|扣费|扣款|扣减|罚金|违约|报修|报废|冻结|作废|挂失|补卡|改签|调价|调标准|历史罚金|负数记录|按小时|按天|快照)"),
)

# Natural reply / conversational bridge cues for middle turns.
_CONTINUITY_CUE_RE = re.compile(
    r"(?:^(?:嗯|哦对|哦|好吧|好的|行吧|行[，,。！\s]|对[，,。！呀啊\s]|收到|明白|了解|懂了|确实|有道理|感谢|谢谢|那|不过|其实)"
    r"|刚才|上轮|上一轮|按你|照你|顺着|你提醒|你说的|这块|这一块|这里|那这块|那我|"
    r"我想了想|我改一下|我调整|我补充|那如果|那要是|那像)"
)

_RIGID_HEADER_RE = re.compile(r"^\s*[\u4e00-\u9fffA-Za-z0-9]{2,14}[：:]\s*\S")

# Identifiers resembling code/DB field dumps (snake_case, SCREAMING_SNAKE, camelCase, PascalCase).
_FIELD_TOKEN = (
    r"(?:[a-z][a-z0-9]*(?:_[a-z0-9]+)+"
    r"|[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+"
    r"|[a-z]+[A-Z][a-zA-Z0-9]*"
    r"|[A-Z][a-z]+[A-Z][a-zA-Z0-9]*)"
)
_FIELD_LIST_RE = re.compile(
    rf"\b{_FIELD_TOKEN}\b(?:\s*[,，、/|；;\s]\s*\b{_FIELD_TOKEN}\b){{2,}}"
)

_URL_RE = re.compile(r"https?://\S+")

# Paired Markdown bold: must not touch exponentiation (`2 ** 3`, `x**2`).
# Opening `**` must not follow an ASCII word char or precede whitespace;
# closing `**` must not follow whitespace or precede an ASCII word char.
_BOLD_RE = re.compile(
    r"(?<![A-Za-z0-9_])\*\*(?!\s)((?:(?!\*\*).)*?[^\s*])\*\*(?![A-Za-z0-9_])"
)
_INLINE_CODE_RE = re.compile(r"`([^`\n]+)`")
_FENCE_OPEN_RE = re.compile(r"^\s*```[a-zA-Z0-9_+-]*\s*$")
_FENCE_CLOSE_RE = re.compile(r"^\s*```\s*$")
_CJK_RE = re.compile(r"[\u4e00-\u9fff]")
_SQL_KEYWORD_RE = re.compile(
    r"\b(?:SELECT|FROM|WHERE|SET|VALUES|HAVING|ORDER\s+BY|GROUP\s+BY|INSERT|UPDATE|DELETE|"
    r"CASE|WHEN|THEN|ELSE|END|AND|OR|AS|JOIN|ON|UNION|INTO|RETURNING)\b",
    re.IGNORECASE,
)
_MATH_OR_SQL_EXPR_RE = re.compile(
    r"^(?:\d|\.\d|[A-Za-z_:(][A-Za-z0-9_.$()]*(?:\s*(?:[+\-*/%=<>!(),;]|$)|(?:\s+[A-Za-z0-9_.$()+\-*/%=<>!,;'\"]+)*$))"
)
_NON_LIST_HEADER_RE = re.compile(r"[:：]\s*$")
_DASH_LINE_RE = re.compile(r"^(\s*)-\s+(.*)$")
_OTHER_BULLET_LINE_RE = re.compile(r"^\s*(?:\*\s+|[•▪◦]\s*)")
_OPENING_SPLIT_RE = re.compile(r"[，,。！？!?：:\n]")


def _is_protected_dash_line(prev_line: str, line: str) -> bool:
    """Return True when a leading `- ` line represents math/SQL rather than a Markdown bullet."""
    m = _DASH_LINE_RE.match(line)
    if not m:
        return False
    rest = m.group(2).strip()
    if not rest:
        return True
    # 1. Negative / subtraction numeric literal: `- 100 + 30 = -70`, `- 5`, `- 0.5`
    if re.match(r"^(?:\d|\.\d)", rest):
        return True
    # 2. If the line has CJK characters, only preserve when clearly inside SQL context
    has_cjk = bool(_CJK_RE.search(rest))
    prev_sql = bool(_SQL_KEYWORD_RE.search(prev_line))
    curr_sql = bool(_SQL_KEYWORD_RE.search(rest))
    if has_cjk:
        return (prev_sql or curr_sql) and bool(re.match(r"^[A-Za-z0-9_(:]", rest))
    # 3. Pure ASCII line: protect SQL continuation (`- discount AS total FROM orders;`)
    #    and standalone math/identifier expressions (`- col`, `- (a + b)`, `- a + b = c`).
    if prev_sql or curr_sql:
        return True
    if _MATH_OR_SQL_EXPR_RE.match(rest) and not _NON_LIST_HEADER_RE.search(prev_line):
        return True
    return False


def _strip_bold_safe(text: str) -> str:
    """Remove paired Markdown `**bold**` markers without touching exponentiation `**`."""
    prev = None
    cur = text
    while cur != prev:
        prev = cur
        cur = _BOLD_RE.sub(r"\1", cur)
    return cur


def _strip_inline_code_and_bold(line: str) -> str:
    """Unwrap inline code spans (preserving inner operators verbatim) and safe bold markers."""
    stashed: list[str] = []
    prefix = "__IC_"
    while prefix in line:
        prefix += "_"

    def _stash(match: re.Match[str]) -> str:
        idx = len(stashed)
        stashed.append(match.group(1))
        return f"{prefix}{idx}__"

    tmp = _INLINE_CODE_RE.sub(_stash, line)
    tmp = _strip_bold_safe(tmp)
    tmp = tmp.replace("`", "")
    for idx, content in enumerate(stashed):
        tmp = tmp.replace(f"{prefix}{idx}__", content)
    return tmp


def _mask_code_spans_for_lint(text: str) -> tuple[str, bool, bool]:
    """Return (prose_only_text, has_code_block, has_inline_code) without inspecting code internals."""
    lines = text.splitlines()
    prose_lines: list[str] = []
    in_code = False
    has_code_block = False
    for line in lines:
        if in_code:
            if _FENCE_CLOSE_RE.match(line):
                in_code = False
            continue
        if _FENCE_OPEN_RE.match(line):
            in_code = True
            has_code_block = True
            continue
        if "```" in line:
            has_code_block = True
            line = re.sub(r"```.*?```", " ", line).replace("```", " ")
        prose_lines.append(line)
    prose = "\n".join(prose_lines)
    has_inline_code = "`" in prose
    prose_no_inline = _INLINE_CODE_RE.sub(" ", prose).replace("`", "")
    return prose_no_inline, has_code_block, has_inline_code


def _opening_signature(text: str) -> str:
    """Extract normalized opening phrase for repetitive-opening detection."""
    stripped = text.strip().lstrip("“”\"'‘’()（） ")
    if not stripped:
        return ""
    first_clause = _OPENING_SPLIT_RE.split(stripped, maxsplit=1)[0]
    norm_clause = re.sub(r"[\s“”\"'‘’()（）]+", "", first_clause)
    return norm_clause


def _openings_match(a: str, b: str) -> bool:
    sig_a = _opening_signature(a)
    sig_b = _opening_signature(b)
    if not sig_a or not sig_b:
        return False
    if len(sig_a) >= 2 and sig_a == sig_b:
        return True
    clean_a = re.sub(r"[\s，,。！？!?、：:；;“”\"'‘’()（）]+", "", a.lstrip())
    clean_b = re.sub(r"[\s，,。！？!?、：:；;“”\"'‘’()（）]+", "", b.lstrip())
    return len(clean_a) >= 4 and len(clean_b) >= 4 and clean_a[:4] == clean_b[:4]


def _add_issue(
    issues: list[dict[str, str]],
    code: str,
    message: str,
    *,
    severity: str = "warn",
) -> None:
    issues.append({"code": code, "severity": severity, "message": message})


def normalize_cli_text(text: str) -> str:
    """Recover UTF-8 text if POSIX LC_ALL=C / PYTHONUTF8=0 decoded argv with surrogateescape."""
    if not any(0xDC80 <= ord(ch) <= 0xDCFF for ch in text):
        return text
    try:
        return text.encode(sys.getfilesystemencoding(), "surrogateescape").decode("utf-8")
    except (UnicodeEncodeError, UnicodeDecodeError):
        return text


def strip_markdown_for_chat(text: str) -> str:
    """Normalize drafted chat text to plain text with semantic-safe Markdown stripping.

    Preserves:
    - All lines and operators inside fenced code blocks (only fence lines are removed);
    - All characters inside inline code backticks (only the surrounding backticks are removed);
    - Negative numbers / subtraction lines (e.g. ``- 100 + 30 = -70``);
    - SQL continuation lines and subtraction expressions (e.g. ``SELECT amount\\n- discount AS total`` or ``- col``);
    - Exponentiation operators (``2 ** 3``, ``x**2``).
    """
    raw_lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    out_lines: list[str] = []
    in_code = False
    prev_prose = ""

    for line in raw_lines:
        if in_code:
            if _FENCE_CLOSE_RE.match(line):
                in_code = False
            else:
                # Preserve code block line verbatim (never strip -, *, **, #, `).
                out_lines.append(line)
            continue

        if _FENCE_OPEN_RE.match(line):
            in_code = True
            continue

        # Handle single-line inline fenced snippets like ```SELECT x - y FROM t```
        stripped_line = line.strip()
        if stripped_line.startswith("```") and stripped_line.endswith("```") and len(stripped_line) >= 6:
            inner = stripped_line[3:-3]
            out_lines.append(inner)
            prev_prose = inner
            continue
        if "```" in line:
            line = line.replace("```", "")

        # Protect inline code first, then strip only paired Markdown bold outside code.
        processed = _strip_inline_code_and_bold(line)
        processed = re.sub(r"^\s*#{1,6}\s+", "", processed)

        if _DASH_LINE_RE.match(processed):
            if not _is_protected_dash_line(prev_prose, processed):
                processed = _DASH_LINE_RE.sub(r"\1\2", processed)
        else:
            processed = _OTHER_BULLET_LINE_RE.sub("", processed)

        out_lines.append(processed)
        if processed.strip():
            prev_prose = processed.strip()

    s = "\n".join(out_lines)
    s = re.sub(r"\n{3,}", "\n\n", s)
    return s.strip()


def _count_questions(text: str) -> int:
    # Strip URLs first so query strings like `?id=1` are not counted as questions.
    cleaned = _URL_RE.sub("", text)
    return len(re.findall(r"[？?]+", cleaned))


def _has_concrete_example(text: str) -> bool:
    return any(rx.search(text) for rx in _CONCRETE_EXAMPLE_RES)


def _has_continuity_cue(text: str) -> bool:
    head = text.lstrip()[:24]
    if _RIGID_HEADER_RE.search(text):
        return False
    return bool(_CONTINUITY_CUE_RE.search(head))


def check_student_chat_style(
    text: str,
    phase: str = "middle",
    *,
    min_chars: int | None = None,
    max_chars: int = STUDENT_CHAT_MAX_CHARS,
    max_paragraphs: int = STUDENT_CHAT_MAX_PARAGRAPHS,
    max_questions: int = STUDENT_CHAT_MAX_QUESTIONS,
    recent_turns: list[str] | None = None,
) -> dict[str, Any]:
    """Check whether drafted Chaoxing AI dialogue text reads like a natural student turn.

    Phases:
    - ``opening``: briefly introduce the topic and ask 1-2 focused questions (concrete detail encouraged as hint).
    - ``middle`` (default): reply naturally and ask 1-2 follow-up questions (concrete detail & continuity are hints).
    - ``confirm``: brief natural confirmation; short text (>= 6 chars), 0 questions, and no forced example are allowed.
    - ``closing``: brief natural confirmation; 0 questions and no forced example are allowed.
    """
    if phase not in VALID_PHASES:
        raise ValueError(f"Unsupported dialogue phase {phase!r}; expected one of {VALID_PHASES}.")

    effective_min_chars = (
        (STUDENT_CHAT_CONFIRM_MIN_CHARS if phase == "confirm" else STUDENT_CHAT_MIN_CHARS)
        if min_chars is None
        else min_chars
    )

    s = (text or "").strip()
    issues: list[dict[str, str]] = []
    if not s:
        _add_issue(issues, "EMPTY_MESSAGE", "Message is empty.")
        return {
            "ok": False,
            "phase": phase,
            "char_count": 0,
            "paragraph_count": 0,
            "question_count": 0,
            "has_example": False,
            "has_continuity": False,
            "issues": issues,
            "codes": ["EMPTY_MESSAGE"],
            "hint_codes": [],
            "warnings": ["[EMPTY_MESSAGE] Message is empty."],
            "hints": [],
        }

    prose_only, has_code_block, has_inline_code = _mask_code_spans_for_lint(s)

    # 1. Pure spoken text — block Markdown & outline formatting.
    if has_code_block:
        _add_issue(
            issues,
            "MARKDOWN_CODE_BLOCK",
            "Contains fenced code block (```); send plain text without Markdown.",
        )
    if _BOLD_RE.search(prose_only):
        _add_issue(
            issues,
            "MARKDOWN_BOLD",
            "Contains raw Markdown bold syntax (**).",
        )
    if has_inline_code:
        _add_issue(
            issues,
            "MARKDOWN_INLINE_CODE",
            "Contains inline code backticks (`); use plain text instead.",
        )
    if re.search(r"(?m)^\s*#{1,6}\s+\S", prose_only):
        _add_issue(
            issues,
            "MARKDOWN_HEADING",
            "Contains Markdown heading (# ...).",
        )

    bullet_lines: list[str] = []
    prev_prose_line = ""
    for line in prose_only.splitlines():
        if re.match(r"^\s*(?:\*\s+|[•▪◦]\s*)\S", line):
            bullet_lines.append(line)
        elif _DASH_LINE_RE.match(line) and not _is_protected_dash_line(prev_prose_line, line):
            bullet_lines.append(line)
        if line.strip():
            prev_prose_line = line.strip()
    if bullet_lines:
        _add_issue(
            issues,
            "MARKDOWN_BULLET",
            f"Contains Markdown bullet list ({len(bullet_lines)} line(s) starting with -/* /•).",
        )

    num_lines = re.findall(r"(?m)^\s*\d+[\.、)）]\s*\S", prose_only)
    paren_nums = re.findall(r"[（(][1-9一二三四五六七八九十][）)]", prose_only)
    cn_ordinals = re.findall(r"(?:^|[，。；！？!?\n\s])第[一二三四五六七八九十][、，,]", prose_only)
    list_count = max(
        len(num_lines) if len(num_lines) >= 2 else 0,
        len(paren_nums) if len(paren_nums) >= 2 else 0,
        len(cn_ordinals) if len(cn_ordinals) >= 2 else 0,
    )
    if list_count:
        _add_issue(
            issues,
            "NUMBERED_LIST",
            f"Contains numbered outline list ({list_count} items matching '1. ...' / '（1）' / '第一、').",
        )

    # 2. Field-list dumps & AI report phrasing.
    field_dump = _FIELD_LIST_RE.search(s)
    if field_dump:
        _add_issue(
            issues,
            "FIELD_LIST_DUMP",
            f"Contains English field-list dump ('{field_dump.group(0)}'); describe fields in natural Chinese instead.",
        )

    matched_jargon = [p for p in AI_REPORT_PHRASES if p in s]
    if matched_jargon:
        _add_issue(
            issues,
            "AI_REPORT_TONE",
            f"Contains AI report-style phrasing ({'、'.join(matched_jargon)}); write like a student chatting.",
        )

    # 3. Length & paragraph shape.
    char_count = len(s)
    paragraphs = [p.strip() for p in re.split(r"\r?\n+", s) if p.strip()]
    paragraph_count = len(paragraphs)

    if char_count < effective_min_chars:
        _add_issue(
            issues,
            "TOO_SHORT",
            f"Message length ({char_count} chars) is too short (min {effective_min_chars}); "
            "write a brief natural reply rather than a bare fragment.",
        )
    if char_count > max_chars:
        _add_issue(
            issues,
            "TOO_LONG",
            f"Message length ({char_count} chars) exceeds student-chat threshold ({max_chars}); "
            f"split into shorter turns (recommended {STUDENT_CHAT_RECOMMENDED_MIN}-{STUDENT_CHAT_RECOMMENDED_MAX} chars).",
        )
    if paragraph_count > max_paragraphs:
        _add_issue(
            issues,
            "TOO_MANY_PARAGRAPHS",
            f"Message has {paragraph_count} paragraphs/lines (max {max_paragraphs}); "
            "keep it to 1-2 short natural paragraphs.",
        )

    # 4. Two-beat conversational progression checks.
    question_count = _count_questions(s)
    has_example = _has_concrete_example(s)
    has_continuity = _has_continuity_cue(s)

    if phase in ("opening", "middle"):
        if question_count == 0:
            _add_issue(
                issues,
                "NO_FOLLOWUP_QUESTION",
                "Missing a follow-up question (？/?); end the turn with 1 concrete question to keep the dialogue moving.",
            )
        elif question_count > max_questions:
            _add_issue(
                issues,
                "TOO_MANY_QUESTIONS",
                f"Contains {question_count} questions (max {max_questions}); ask only 1 focused question per turn instead of interrogating.",
            )
        if not has_example:
            _add_issue(
                issues,
                "NO_CONCRETE_EXAMPLE",
                "Consider mentioning a quick concrete business detail (e.g., an amount, duration, status change, or short example) if it helps clarify your question.",
                severity="hint",
            )
    else:
        # closing & confirm: 0 questions and no forced example allowed; only guard against multi-question blitz.
        if question_count > max_questions:
            _add_issue(
                issues,
                "TOO_MANY_QUESTIONS",
                f"{phase.capitalize()} turn contains {question_count} questions (max {max_questions}); keep it concise instead of opening new branches.",
            )

    if phase == "middle" and not has_continuity:
        if _RIGID_HEADER_RE.search(s):
            _add_issue(
                issues,
                "WEAK_CONTINUITY",
                "Starts like a standalone section header instead of replying to the previous turn; try picking up naturally (e.g., 嗯，这块我按你说的……).",
                severity="hint",
            )
        else:
            _add_issue(
                issues,
                "WEAK_CONTINUITY",
                "Consider briefly reacting to the previous turn before giving your example and follow-up question.",
                severity="hint",
            )

    # 5. Anti-template hint: detect repeated opening phrase across consecutive turns.
    if recent_turns:
        consecutive_repeats = 0
        for prev in reversed(recent_turns):
            if not (prev or "").strip():
                continue
            if _openings_match(prev, s):
                consecutive_repeats += 1
            else:
                break
        if consecutive_repeats >= 1:
            sig = _opening_signature(s)
            _add_issue(
                issues,
                "REPETITIVE_OPENING",
                f"Opening phrase ('{sig}') repeats the previous {consecutive_repeats} consecutive turn(s); vary your opener instead of reusing a template.",
                severity="hint",
            )

    warn_issues = [i for i in issues if i["severity"] == "warn"]
    hint_issues = [i for i in issues if i["severity"] == "hint"]
    return {
        "ok": len(warn_issues) == 0,
        "phase": phase,
        "char_count": char_count,
        "paragraph_count": paragraph_count,
        "question_count": question_count,
        "has_example": has_example,
        "has_continuity": has_continuity,
        "issues": issues,
        "codes": [i["code"] for i in warn_issues],
        "hint_codes": [i["code"] for i in hint_issues],
        "warnings": [f"[{i['code']}] {i['message']}" for i in warn_issues],
        "hints": [f"[{i['code']}] {i['message']}" for i in hint_issues],
    }


def lint_student_chat_text(
    text: str,
    *,
    phase: str = "middle",
    max_chars: int = STUDENT_CHAT_MAX_CHARS,
    recent_turns: list[str] | None = None,
) -> list[str]:
    """Compatibility wrapper returning warning strings for drafted student chat text."""
    return check_student_chat_style(
        text,
        phase=phase,
        max_chars=max_chars,
        recent_turns=recent_turns,
    )["warnings"]
