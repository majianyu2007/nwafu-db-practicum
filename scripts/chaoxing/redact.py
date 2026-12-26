#!/usr/bin/env python3
"""Centralized privacy & secret redaction helpers for Chaoxing CLI & browser copilot.

Pure Python 3 stdlib only. Ensures stdout, stderr, JSON payloads, saved output files,
and exception logs never leak UID, cpi, personal name, school/org, phone, cookie,
token, or password values.
"""

from __future__ import annotations

import re
from typing import Any, Iterable, Mapping

REDACTED = "[REDACTED]"
REDACTED_PHONE = "[REDACTED_PHONE]"

# Keys whose values must ALWAYS be redacted regardless of nesting context.
_ALWAYS_REDACT_KEYS = frozenset(
    {
        "uid",
        "_uid",
        "userid",
        "user_id",
        "cpi",
        "realname",
        "real_name",
        "student_name",
        "nickname",
        "username",
        "uname",
        "phone",
        "mobile",
        "tel",
        "email",
        "school",
        "org",
        "unit",
        "unitname",
        "inputunitname",
        "idcard",
        "id_card",
        "sno",
        "student_no",
        "stu_no",
        "studentid",
        "student_id",
        "cookie",
        "cookies",
        "set_cookie",
        "setcookie",
        "cookie_header",
        "authorization",
        "token",
        "p_auth_token",
        "password",
        "passwd",
        "pwd",
        "secret",
        "vc3",
        "jsessionid",
        "dsstash_log",
        "xxtenc",
        "enc",
        "enc2",
        "stuenc",
        "workenc",
        "work_enc",
        "examenc",
        "exam_enc",
        "aienc",
        "ai_enc",
        "openc",
        "standardenc",
        "enc_work",
        "worktimesenc",
        "uploadenc",
        "upload_enc",
    }
)

# Keys whose presence identifies a mapping as an account/profile object, where
# a generic `name` key refers to a personal name rather than a course/file/task name.
_IDENTITY_HINT_KEYS = frozenset(
    {
        "uid",
        "_uid",
        "cpi",
        "logged_in",
        "realname",
        "real_name",
        "school",
        "org",
        "unitname",
        "inputunitname",
        "phone",
        "mobile",
        "email",
        "page_title",
    }
)

# Parent dict keys whose child mapping represents a user/account/profile.
_IDENTITY_CONTAINER_KEYS = frozenset(
    {
        "account",
        "profile",
        "user",
        "identity",
        "student",
        "account_info",
    }
)

# Safe placeholder/boolean literals that should not be rewritten in key=value logs.
_SAFE_LITERALS = frozenset(
    {
        REDACTED.lower(),
        REDACTED_PHONE.lower(),
        "true",
        "false",
        "null",
        "none",
        "ok",
        "missing",
        "present",
        "n/a",
        "(hidden)",
        "(n/a)",
        "(not",
    }
)

# Cookie header lines: `Cookie: ...` or `Set-Cookie: ...`
_COOKIE_HEADER_RE = re.compile(
    r"((?:set-)?cookie\s*[:=]\s*)([^\r\n]+)",
    re.IGNORECASE,
)

# Sensitive URL query parameters (e.g. `?cpi=12345&userId=67890&stuenc=abc`).
_URL_QUERY_RE = re.compile(
    r"([?&;])(uid|_uid|userId|user_id|cpi|realname|real_name|school|org|unitname|"
    r"phone|mobile|password|passwd|pwd|cookie|token|p_auth_token|vc3|JSESSIONID|"
    r"DSSTASH_LOG|xxtenc|aiEnc|ai_enc|stuenc|enc2|workEnc|work_enc|examEnc|exam_enc|"
    r"openc|standardEnc|enc_work|workTimesEnc|uploadEnc|upload_enc)"
    r"=([^&\s\"'<>#;]+)",
    re.IGNORECASE,
)

# Standalone known Chaoxing cookie key=value pairs anywhere in text.
_COOKIE_PAIR_RE = re.compile(
    r"(?<![A-Za-z0-9_])(_uid|UID|vc3|JSESSIONID|DSSTASH_LOG|xxtenc|p_auth_token)"
    r"\s*=\s*(\"[^\"]*\"|'[^']*'|[^;\s\"'&<>}\]]+)",
)

# Inline key=value / JSON-like snippets in stdout, logs, and exception messages.
_KV_SENSITIVE_RE = re.compile(
    r"(?<![A-Za-z0-9_])([\"']?)"
    r"(uid|_uid|userid|user_id|cpi|realname|real_name|student_name|school|org|"
    r"unitname|inputunitname|phone|mobile|email|password|passwd|pwd|cookie|"
    r"cookie_header|token|authorization|aienc|ai_enc|stuenc|workenc|work_enc|"
    r"examenc|exam_enc|enc2|uploadenc|upload_enc)"
    r"\1(\s*[:=]\s*)"
    r"(\"[^\"]*\"|'[^']*'|[^\s,;&}\])]+)",
    re.IGNORECASE,
)

# Bare mainland China 11-digit mobile numbers (won't match 13-digit epoch ms).
_CN_PHONE_RE = re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")


def _norm_key(key: str) -> str:
    return key.strip().lower().replace("-", "_")


def _replace_kv(match: re.Match[str]) -> str:
    quote = match.group(1)
    key = match.group(2)
    sep = match.group(3)
    raw_val = match.group(4)
    stripped = raw_val.strip("\"'")
    if not stripped or stripped.lower() in _SAFE_LITERALS or stripped.startswith("[REDACTED"):
        return match.group(0)
    # Preserve key spelling and quoting while scrubbing the value.
    if raw_val.startswith('"') and raw_val.endswith('"'):
        return f'{quote}{key}{quote}{sep}"{REDACTED}"'
    if raw_val.startswith("'") and raw_val.endswith("'"):
        return f"{quote}{key}{quote}{sep}'{REDACTED}'"
    return f"{quote}{key}{quote}{sep}{REDACTED}"


def _replace_cookie_pair(match: re.Match[str]) -> str:
    key = match.group(1)
    raw_val = match.group(2)
    stripped = raw_val.strip("\"'")
    if not stripped or stripped.startswith("[REDACTED"):
        return match.group(0)
    return f"{key}={REDACTED}"


def redact_text(text: str, *, extra_secrets: Iterable[str] | None = None) -> str:
    """Redact UID, cpi, PII, cookies, tokens, and passwords from a text string."""
    if not isinstance(text, str) or not text:
        return text if isinstance(text, str) else str(text)

    out = text
    # Scrub caller-supplied raw secrets first (longest first to avoid partial leftovers).
    if extra_secrets:
        secrets_sorted = sorted(
            {s for s in extra_secrets if isinstance(s, str) and len(s) >= 4},
            key=len,
            reverse=True,
        )
        for secret in secrets_sorted:
            if secret in out:
                out = out.replace(secret, REDACTED)

    # 1) Full Cookie / Set-Cookie headers
    out = _COOKIE_HEADER_RE.sub(lambda m: f"{m.group(1)}{REDACTED}", out)
    # 2) URL query parameters
    out = _URL_QUERY_RE.sub(lambda m: f"{m.group(1)}{m.group(2)}={REDACTED}", out)
    # 3) Known standalone Chaoxing cookie pairs
    out = _COOKIE_PAIR_RE.sub(_replace_cookie_pair, out)
    # 4) Generic key=value / JSON-like sensitive fields
    out = _KV_SENSITIVE_RE.sub(_replace_kv, out)
    # 5) Bare Chinese mobile numbers
    out = _CN_PHONE_RE.sub(REDACTED_PHONE, out)
    return out


def _is_identity_mapping(mapping: Mapping[Any, Any], parent_key: str | None) -> bool:
    if parent_key and _norm_key(parent_key) in _IDENTITY_CONTAINER_KEYS:
        return True
    keys_norm = {_norm_key(str(k)) for k in mapping.keys()}
    return bool(keys_norm & _IDENTITY_HINT_KEYS)


def redact_obj(
    obj: Any,
    *,
    extra_secrets: Iterable[str] | None = None,
    _parent_key: str | None = None,
) -> Any:
    """Recursively redact sensitive keys and string values from JSON-like structures."""
    if obj is None or isinstance(obj, (bool, int, float)):
        return obj
    if isinstance(obj, str):
        return redact_text(obj, extra_secrets=extra_secrets)
    if isinstance(obj, Mapping):
        is_identity = _is_identity_mapping(obj, _parent_key)
        redacted: dict[Any, Any] = {}
        for k, v in obj.items():
            ks = str(k)
            kn = _norm_key(ks)
            if kn in _ALWAYS_REDACT_KEYS:
                redacted[k] = REDACTED if v not in (None, "", False, [], {}) else v
            elif kn == "name" and is_identity:
                redacted[k] = REDACTED if v not in (None, "") else v
            elif kn in {"final_url"} and is_identity:
                redacted[k] = redact_text(str(v), extra_secrets=extra_secrets) if v else v
            else:
                redacted[k] = redact_obj(v, extra_secrets=extra_secrets, _parent_key=ks)
        return redacted
    if isinstance(obj, list):
        return [redact_obj(item, extra_secrets=extra_secrets, _parent_key=_parent_key) for item in obj]
    if isinstance(obj, tuple):
        return tuple(redact_obj(item, extra_secrets=extra_secrets, _parent_key=_parent_key) for item in obj)
    return redact_text(str(obj), extra_secrets=extra_secrets)


def safe_identity_summary(
    info: Mapping[str, Any],
    *,
    courses: Iterable[Any] | None = None,
    course_count: int | None = None,
    course_names: Iterable[str] | None = None,
) -> dict[str, Any]:
    """Build a strictly PII-free login/session summary dict.

    Never includes uid, cpi, personal name/realname, school/org, phone, cookie
    values, tokens, passwords, or raw account URLs.
    """
    if "logged_in" in info:
        logged_in = bool(info.get("logged_in"))
    elif "logged_in_hint" in info:
        logged_in = bool(info.get("logged_in_hint"))
    elif "status" in info:
        logged_in = bool(info.get("status"))
    else:
        logged_in = bool(info.get("uid"))

    credential_present = bool(
        info.get("credential_present")
        or logged_in
        or info.get("uid")
        or (isinstance(info.get("cookie_count"), int) and info.get("cookie_count", 0) > 0)
    )

    summary: dict[str, Any] = {
        "logged_in": logged_in,
        "session_valid": bool(info.get("session_valid", logged_in)),
        "credential_present": credential_present,
    }

    if isinstance(info.get("cookie_count"), int):
        summary["cookie_count"] = info["cookie_count"]
    if info.get("cdp_url"):
        summary["cdp_url"] = redact_text(str(info["cdp_url"]))
    if info.get("saved_to"):
        summary["saved_to"] = redact_text(str(info["saved_to"]))

    names_out: list[str] | None = None
    count_out: int | None = course_count
    if courses is not None:
        extracted: list[str] = []
        for c in courses:
            if isinstance(c, Mapping):
                nm = str(c.get("name") or "").strip()
            else:
                nm = str(getattr(c, "name", "") or "").strip()
            if nm:
                extracted.append(redact_text(nm))
        names_out = extracted
        if count_out is None:
            count_out = len(extracted)
    elif course_names is not None:
        names_out = [redact_text(str(n).strip()) for n in course_names if str(n).strip()]
        if count_out is None:
            count_out = len(names_out)

    if count_out is not None:
        summary["course_count"] = int(count_out)
    if names_out is not None:
        summary["course_names"] = names_out

    return summary
