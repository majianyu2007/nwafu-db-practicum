#!/usr/bin/env python3
"""Two-beat natural student-dialogue style checker for Chaoxing AI practice.

Shared by `scripts/chaoxing/cli.py`, `scripts/chaoxing/client.py`, and
`scripts/browser/chaoxing_copilot.py` so HTTP and browser paths enforce one
consistent, pure-stdlib conversational quality gate.
"""

from __future__ import annotations

import re
import sys
from typing import Any

STUDENT_CHAT_MIN_CHARS = 25
STUDENT_CHAT_RECOMMENDED_MIN = 60
STUDENT_CHAT_RECOMMENDED_MAX = 260
STUDENT_CHAT_MAX_CHARS = 320
STUDENT_CHAT_MAX_PARAGRAPHS = 2
STUDENT_CHAT_MAX_QUESTIONS = 2
VALID_PHASES = ("opening", "middle", "closing")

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

# Concrete business example / scenario cues expected in opening & middle turns.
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
    re.compile(r"如果[^。！？!?\n]{1,40}的话"),
    re.compile(r"假设"),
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
    """Normalize drafted chat text to plain text by stripping common Markdown markers."""
    s = re.sub(r"(?m)^\s*```[a-zA-Z0-9_+-]*\s*$", "", text)
    s = s.replace("```", "")
    s = re.sub(r"\*\*(.+?)\*\*", r"\1", s, flags=re.DOTALL)
    s = s.replace("**", "")
    s = re.sub(r"`([^`]+)`", r"\1", s)
    s = s.replace("`", "")
    s = re.sub(r"(?m)^\s*#{1,6}\s+", "", s)
    s = re.sub(r"(?m)^\s*(?:[-*]\s+|[•▪◦]\s*)", "", s)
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
    min_chars: int = STUDENT_CHAT_MIN_CHARS,
    max_chars: int = STUDENT_CHAT_MAX_CHARS,
    max_paragraphs: int = STUDENT_CHAT_MAX_PARAGRAPHS,
    max_questions: int = STUDENT_CHAT_MAX_QUESTIONS,
) -> dict[str, Any]:
    """Check whether drafted Chaoxing AI dialogue text reads like a natural student turn.

    Phases:
    - ``opening``: briefly introduce the topic and ask 1 question grounded in a concrete example.
    - ``middle`` (default): two-beat turn — answer the previous turn + concrete example + 1 follow-up question.
    - ``closing``: brief natural confirmation; 0 questions and no forced example are allowed.
    """
    if phase not in VALID_PHASES:
        raise ValueError(f"Unsupported dialogue phase {phase!r}; expected one of {VALID_PHASES}.")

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

    # 1. Pure spoken text — block Markdown & outline formatting.
    if "```" in s:
        _add_issue(
            issues,
            "MARKDOWN_CODE_BLOCK",
            "Contains fenced code block (```); send plain text without Markdown.",
        )
    if "**" in s:
        _add_issue(
            issues,
            "MARKDOWN_BOLD",
            "Contains raw Markdown bold syntax (**).",
        )
    if "`" in s.replace("```", ""):
        _add_issue(
            issues,
            "MARKDOWN_INLINE_CODE",
            "Contains inline code backticks (`); use plain text instead.",
        )
    if re.search(r"(?m)^\s*#{1,6}\s+\S", s):
        _add_issue(
            issues,
            "MARKDOWN_HEADING",
            "Contains Markdown heading (# ...).",
        )

    bullet_lines = re.findall(r"(?m)^\s*(?:[-*]\s+|[•▪◦]\s*)\S", s)
    if bullet_lines:
        _add_issue(
            issues,
            "MARKDOWN_BULLET",
            f"Contains Markdown bullet list ({len(bullet_lines)} line(s) starting with -/* /•).",
        )

    num_lines = re.findall(r"(?m)^\s*\d+[\.、)）]\s*\S", s)
    paren_nums = re.findall(r"[（(][1-9一二三四五六七八九十][）)]", s)
    cn_ordinals = re.findall(r"(?:^|[，。；！？!?\n\s])第[一二三四五六七八九十][、，,]", s)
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

    if char_count < min_chars:
        _add_issue(
            issues,
            "TOO_SHORT",
            f"Message length ({char_count} chars) is too short (min {min_chars}); "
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
                "Missing a concrete business example/scenario (e.g., 比如 / 举个例子 / 像……这样 / 要是 / 如果……的话 / 假如).",
            )
    else:
        # closing: 0 questions and no forced example allowed; only guard against multi-question blitz.
        if question_count > max_questions:
            _add_issue(
                issues,
                "TOO_MANY_QUESTIONS",
                f"Closing turn contains {question_count} questions (max {max_questions}); wrap up cleanly instead of opening new branches.",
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
) -> list[str]:
    """Compatibility wrapper returning warning strings for drafted student chat text."""
    return check_student_chat_style(text, phase=phase, max_chars=max_chars)["warnings"]
