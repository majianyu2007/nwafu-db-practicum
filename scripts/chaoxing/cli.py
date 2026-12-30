#!/usr/bin/env python3
"""Command-line interface for Chaoxing (超星学习通) read-only practicum helpers.

Examples:
  python3 scripts/chaoxing/cli.py sync-cookies
  python3 scripts/chaoxing/cli.py whoami
  python3 scripts/chaoxing/cli.py courses --filter 数据库
  python3 scripts/chaoxing/cli.py notices --course 软工2503
  python3 scripts/chaoxing/cli.py chapters --course 软工2503
  python3 scripts/chaoxing/cli.py materials --course 软工2503
  python3 scripts/chaoxing/cli.py activities --course 25软工1-5班 --type sign
  python3 scripts/chaoxing/cli.py homeworks --course 数据库原理
  python3 scripts/chaoxing/cli.py homework-detail --course 数据库原理 --work 实验6 --json
  python3 scripts/chaoxing/cli.py exams --course 数据库原理
  python3 scripts/chaoxing/cli.py download --objectid <id> --dir ./materials
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from dataclasses import asdict
from pathlib import Path
from typing import Any

# Allow running directly as `python3 scripts/chaoxing/cli.py`
SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from cdp_cookies import (
    DEFAULT_COOKIES_PATH,
    load_cookies_json,
    normalize_cookie_dict,
    parse_cookie_header,
    parse_netscape_cookies,
    save_cookies_json,
)
from client import (
    ChaoxingAuthError,
    ChaoxingClient,
    ChaoxingError,
)
from dialogue_style import (
    VALID_PHASES,
    check_student_chat_style,
    normalize_cli_text,
    strip_markdown_for_chat,
)
from redact import redact_obj, redact_text, safe_identity_summary


def _emit(
    data: Any,
    *,
    as_json: bool,
    out_path: str | None = None,
    human_text: str | None = None,
    extra_secrets: list[str] | None = None,
) -> None:
    safe_data = redact_obj(data, extra_secrets=extra_secrets)
    safe_human = redact_text(human_text, extra_secrets=extra_secrets) if human_text is not None else None
    if out_path:
        dest = Path(out_path).expanduser()
        dest.parent.mkdir(parents=True, exist_ok=True)
        if as_json or dest.suffix.lower() == ".json":
            dest.write_text(json.dumps(safe_data, ensure_ascii=False, indent=2), encoding="utf-8")
        else:
            dest.write_text(
                safe_human if safe_human is not None else json.dumps(safe_data, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        print(f"Saved output to {redact_text(str(dest), extra_secrets=extra_secrets)}")
        return

    if as_json or safe_human is None:
        print(json.dumps(safe_data, ensure_ascii=False, indent=2))
    else:
        print(safe_human)


def _client_with_cookies(args: argparse.Namespace) -> ChaoxingClient:
    client = ChaoxingClient(cookies_path=Path(args.cookies), rate_limit_sec=args.delay)
    client.load_cookies_from_file()
    return client


def cmd_sync_cookies(args: argparse.Namespace) -> int:
    client = ChaoxingClient(cookies_path=Path(args.cookies))
    res = client.sync_cookies_from_cdp(cdp_url=args.cdp_url, save=True)
    summary = safe_identity_summary(res)
    human = (
        f"Synced {summary.get('cookie_count', 0)} Chaoxing cookie(s) from {summary.get('cdp_url', '')}\n"
        f"  logged_in: {str(summary['logged_in']).lower()} | credential_present: {str(summary['credential_present']).lower()}\n"
        f"  Saved: {summary.get('saved_to', '')}"
    )
    _emit(summary, as_json=args.json, out_path=args.out, human_text=human)
    return 0


def _parse_cookie_text(raw_text: str, fmt: str | None) -> list[dict[str, Any]]:
    stripped = raw_text.strip()
    if not stripped:
        raise ChaoxingError("Cookie input is empty.")
    try:
        if fmt == "netscape":
            return parse_netscape_cookies(raw_text)
        if fmt == "header":
            return parse_cookie_header(stripped)
        if fmt == "json":
            parsed = json.loads(raw_text)
            raw_list = parsed["cookies"] if isinstance(parsed, dict) and isinstance(parsed.get("cookies"), list) else parsed
            if isinstance(raw_list, list):
                return [normalize_cookie_dict(c) for c in raw_list if isinstance(c, dict) and c.get("name")]
            if isinstance(raw_list, dict):
                return [
                    normalize_cookie_dict({"name": k, "value": str(v), "domain": ".chaoxing.com", "path": "/"})
                    for k, v in raw_list.items()
                ]
            raise ChaoxingError("Unrecognized cookie JSON format.")
        # Auto-detect format for stdin
        if stripped.startswith(("{", "[")):
            return _parse_cookie_text(raw_text, "json")
        if "\t" in stripped or stripped.startswith("# Netscape") or stripped.startswith("#HttpOnly_"):
            return parse_netscape_cookies(raw_text)
        return parse_cookie_header(stripped)
    except ChaoxingError:
        raise
    except Exception:
        raise ChaoxingError("Failed to parse cookie input (content suppressed for safety).") from None


def cmd_import_cookies(args: argparse.Namespace) -> int:
    file_arg = args.cookie_file or args.from_file
    sources = sum(bool(x) for x in (args.cookie_stdin, file_arg, args.cookie_header))
    if sources == 0:
        raise ChaoxingError("Specify one of --cookie-stdin, --cookie-file <path>, or (deprecated) --cookie-header.")
    if sources > 1:
        raise ChaoxingError("Specify only one cookie source: --cookie-stdin, --cookie-file, or --cookie-header.")

    extra_secrets: list[str] = []
    if args.cookie_header:
        print(
            "[SECURITY WARNING] --cookie-header exposes cookies in shell history and process arguments. "
            "Prefer --cookie-stdin or --cookie-file <path> instead.",
            file=sys.stderr,
        )
        extra_secrets.append(args.cookie_header)
        cookies = _parse_cookie_text(args.cookie_header, "header")
        for c in cookies:
            if c.get("value"):
                extra_secrets.append(str(c["value"]))
    elif args.cookie_stdin or file_arg == "-":
        raw_text = sys.stdin.read()
        if raw_text.strip():
            extra_secrets.append(raw_text.strip())
        cookies = _parse_cookie_text(raw_text, args.format if args.format != "auto" else None)
    else:
        src = Path(file_arg).expanduser()
        if not src.is_file():
            raise ChaoxingError(f"Cookie file not found: {src}")
        fmt = args.format if args.format != "auto" else ("netscape" if src.suffix.lower() == ".txt" else "json")
        if fmt == "netscape":
            cookies = _parse_cookie_text(src.read_text(encoding="utf-8"), "netscape")
        elif fmt == "json":
            try:
                cookies = load_cookies_json(src)
            except Exception:
                raise ChaoxingError("Failed to parse cookie JSON file (content suppressed for safety).") from None
        else:
            cookies = _parse_cookie_text(src.read_text(encoding="utf-8"), fmt)

    if not cookies:
        raise ChaoxingError("No valid cookies parsed from input (content suppressed for safety).")

    saved = save_cookies_json(cookies, Path(args.cookies))
    uid_present = any(c["name"] in ("_uid", "UID") and c.get("value") for c in cookies)
    summary = safe_identity_summary(
        {
            "cookie_count": len(cookies),
            "logged_in_hint": uid_present,
            "session_valid": uid_present,
            "credential_present": bool(uid_present or cookies),
            "saved_to": str(saved),
        }
    )
    human = (
        f"Imported {summary['cookie_count']} cookie(s) -> {summary['saved_to']} "
        f"(credential_present={str(summary['credential_present']).lower()}, "
        f"logged_in={str(summary['logged_in']).lower()})"
    )
    _emit(summary, as_json=args.json, out_path=args.out, human_text=human, extra_secrets=extra_secrets)
    return 0


def cmd_login(args: argparse.Namespace) -> int:
    phone = os.environ.get("CHAOXING_PHONE", "").strip()
    password = os.environ.get("CHAOXING_PASSWORD", "").strip()
    if not phone or not password:
        raise ChaoxingAuthError(
            "Set CHAOXING_PHONE and CHAOXING_PASSWORD environment variables, "
            "or use `sync-cookies` after logging in via the managed browser."
        )
    client = ChaoxingClient(cookies_path=Path(args.cookies))
    res = client.login_password(phone, password, save=True)
    summary = safe_identity_summary(res)
    human = (
        f"Login OK. logged_in={str(summary['logged_in']).lower()} "
        f"credential_present={str(summary['credential_present']).lower()} "
        f"Saved={summary.get('saved_to', '')}"
    )
    _emit(summary, as_json=args.json, out_path=args.out, human_text=human, extra_secrets=[phone, password])
    return 0


def cmd_whoami(args: argparse.Namespace) -> int:
    client = _client_with_cookies(args)
    info = client.get_account_info()
    courses = None
    try:
        courses = client.list_courses()
    except Exception:
        courses = None
    summary = safe_identity_summary(info, courses=courses)
    lines = [
        f"logged_in: {str(summary['logged_in']).lower()}",
        f"session_valid: {str(summary['session_valid']).lower()}",
        f"credential_present: {str(summary['credential_present']).lower()}",
    ]
    if "course_count" in summary:
        lines.append(f"course_count: {summary['course_count']}")
    if summary.get("course_names"):
        preview = ", ".join(summary["course_names"][:10])
        suffix = f" (+{len(summary['course_names']) - 10} more)" if len(summary["course_names"]) > 10 else ""
        lines.append(f"courses: {preview}{suffix}")
    extra = [str(info.get(k) or "") for k in ("uid", "name", "school") if info.get(k)]
    _emit(summary, as_json=args.json, out_path=args.out, human_text="\n".join(lines), extra_secrets=extra)
    return 0


def cmd_courses(args: argparse.Namespace) -> int:
    client = _client_with_cookies(args)
    courses = client.list_courses(filter_text=args.filter)
    payload = [asdict(c) for c in courses]
    lines = [f"Found {len(courses)} course(s):"]
    for i, c in enumerate(courses, start=1):
        extra = " | ".join(x for x in (c.class_name, c.teacher) if x)
        extra_s = f" [{extra}]" if extra else ""
        lines.append(f"[{i}] {c.name}{extra_s} (courseId={c.course_id}, classId={c.class_id})")
    _emit(payload, as_json=args.json, out_path=args.out, human_text="\n".join(lines))
    return 0


def cmd_course_info(args: argparse.Namespace) -> int:
    client = _client_with_cookies(args)
    course = client.resolve_course(args.course)
    ctx = client.get_course_context(course.url)
    payload = {"course": asdict(course), "context": ctx}
    lines = [
        f"Course: {course.name} [{course.class_name or course.class_id}] (courseId={ctx['course_id']}, classId={ctx['class_id']})",
        f"  tokens: enc={'ok' if ctx['enc'] else 'missing'}, enc2={'ok' if ctx['enc2'] else 'missing'}, "
        f"workEnc={'ok' if ctx['work_enc'] else 'missing'}, examEnc={'ok' if ctx['exam_enc'] else 'missing'}, "
        f"openc={'ok' if ctx['openc'] else 'missing'}",
        f"  nav keys: {', '.join(sorted(ctx['nav_urls'].keys()))}",
    ]
    _emit(payload, as_json=args.json, out_path=args.out, human_text="\n".join(lines))
    return 0


def cmd_notices(args: argparse.Namespace) -> int:
    client = _client_with_cookies(args)
    course = client.resolve_course(args.course)
    ctx = client.get_course_context(course.url)
    res = client.get_notices(ctx)
    payload = {"course": asdict(course), **res}
    human = f"Course: {course.name} [{course.class_name or course.class_id}]\n\n{res['text']}"
    _emit(payload, as_json=args.json, out_path=args.out, human_text=human)
    return 0


def cmd_chapters(args: argparse.Namespace) -> int:
    client = _client_with_cookies(args)
    course = client.resolve_course(args.course)
    ctx = client.get_course_context(course.url)
    res = client.list_chapters(ctx)
    payload = {"course": asdict(course), **res}
    progress = (
        f"{res['completed_tasks']}/{res['total_tasks']}"
        if res["completed_tasks"] is not None and res["total_tasks"] is not None
        else "N/A"
    )
    lines = [f"Course: {course.name} [{course.class_name or course.class_id}] | Task Points: {progress}"]
    for ch in res["chapters"]:
        indent = "  " * max(0, ch["level"] - 1)
        st = f" [{ch['status']}]" if ch["status"] else ""
        cid_s = f" (id={ch['chapter_id']})" if ch["chapter_id"] else ""
        lines.append(f"{indent}{ch['number']} {ch['title']}{st}{cid_s}".strip())
    _emit(payload, as_json=args.json, out_path=args.out, human_text="\n".join(lines))
    return 0


def cmd_homeworks(args: argparse.Namespace) -> int:
    client = _client_with_cookies(args)
    course = client.resolve_course(args.course)
    ctx = client.get_course_context(course.url)
    hws = client.list_homeworks(ctx)
    if args.todo_only:
        hws = [h for h in hws if not h.is_done]
    payload = {"course": asdict(course), "count": len(hws), "homeworks": [asdict(h) for h in hws]}
    lines = [f"Course: {course.name} [{course.class_name or course.class_id}] ({len(hws)} homework item(s)):"]
    for i, h in enumerate(hws, start=1):
        tag = "[DONE]" if h.is_done else "[TODO]"
        dl = f" | {h.deadline}" if h.deadline else ""
        lines.append(f"  {i}. {tag} {h.name} ({h.status}{dl}) [workId={h.work_id}]")
    _emit(payload, as_json=args.json, out_path=args.out, human_text="\n".join(lines))
    return 0


def cmd_homework_detail(args: argparse.Namespace) -> int:
    client = _client_with_cookies(args)
    referer = "https://mooc1.chaoxing.com/"
    detail_url = args.url

    if not detail_url:
        if not (args.course and args.work):
            raise ChaoxingError("Provide either --url or both --course and --work.")
        course = client.resolve_course(args.course)
        ctx = client.get_course_context(course.url)
        referer = ctx["url"]
        hws = client.list_homeworks(ctx)
        q = args.work.strip().lower()
        matched = [
            h for h in hws
            if h.work_id == args.work.strip() or q in h.name.lower()
        ]
        if not matched:
            names = ", ".join(f"{h.name}({h.work_id})" for h in hws[:10])
            raise ChaoxingError(f"No homework matching '{args.work}'. Available: {names}")
        detail_url = matched[0].detail_url
        if not detail_url:
            raise ChaoxingError(f"Matched homework '{matched[0].name}' has no detail URL.")

    detail = client.get_homework_detail(
        detail_url, referer=referer, resolve_attachments=not args.no_resolve_attachments
    )
    raw_html = detail.pop("_raw_html", "")
    if args.save_html:
        html_dest = Path(args.save_html).expanduser()
        html_dest.parent.mkdir(parents=True, exist_ok=True)
        html_dest.write_text(raw_html, encoding="utf-8")

    lines = [
        f"Detail URL: {detail['url']}",
        f"Questions parsed: {detail['question_count']} | Attachments found: {len(detail['attachments'])}",
    ]
    if detail["attachments"]:
        lines.append("\nAttachments:")
        for a in detail["attachments"]:
            lines.append(f"  - {a['name']} | objectId={a['object_id'] or '-'} | url={a['url'] or '-'}")
    if detail["questions"]:
        lines.append("\nQuestions:")
        for q in detail["questions"]:
            lines.append(f"  Q{q['index']} [{q['qtype']}] {q['title'][:200]}")
            for opt in q["options"]:
                lines.append(f"      {opt}")
            if q["student_answer"] or q["correct_answer"] or q["score"]:
                ans_prev = q["student_answer"].replace("\n", " ")[:120]
                lines.append(
                    f"      my={ans_prev or '-'} | right={q['correct_answer'] or '-'} | score={q['score'] or '-'}"
                )
    else:
        lines.append("\nPrompt Text Preview:")
        lines.append(detail["prompt_text"][:2500])

    _emit(detail, as_json=args.json, out_path=args.out, human_text="\n".join(lines))
    return 0


def cmd_exams(args: argparse.Namespace) -> int:
    client = _client_with_cookies(args)
    course = client.resolve_course(args.course)
    ctx = client.get_course_context(course.url)
    exams = client.list_exams(ctx)
    payload = {"course": asdict(course), "count": len(exams), "exams": [asdict(e) for e in exams]}
    lines = [f"Course: {course.name} [{course.class_name or course.class_id}] ({len(exams)} exam(s)):"]
    for i, e in enumerate(exams, start=1):
        tag = "[DONE]" if e.is_done else "[TODO]"
        lines.append(f"  {i}. {tag} {e.name} ({e.status}) [examId={e.exam_id or '-'}]")
    _emit(payload, as_json=args.json, out_path=args.out, human_text="\n".join(lines))
    return 0


def cmd_materials(args: argparse.Namespace) -> int:
    client = _client_with_cookies(args)
    course = client.resolve_course(args.course)
    ctx = client.get_course_context(course.url)
    res = client.list_materials(ctx, folder_id=args.folder)
    payload = {"course": asdict(course), **res}
    folder_note = f" folder={args.folder}" if args.folder else ""
    lines = [f"Course: {course.name} [{course.class_name or course.class_id}]{folder_note} ({res['item_count']} item(s)):"]
    for i, it in enumerate(res["items"], start=1):
        kind = "[DIR] " if it["is_folder"] else f"[{it['item_type'].upper() or 'FILE'}]"
        lines.append(
            f"  {i}. {kind} {it['name']} | size={it['size'] or '-'} | by={it['creator'] or '-'} "
            f"| {it['created_at'] or '-'} | dataId={it['data_id']} | objectId={it['object_id'] or '-'}"
        )
    _emit(payload, as_json=args.json, out_path=args.out, human_text="\n".join(lines))
    return 0


def cmd_activities(args: argparse.Namespace) -> int:
    client = _client_with_cookies(args)
    course = client.resolve_course(args.course)
    ctx = client.get_course_context(course.url)
    items = client.list_activities(ctx, kind=args.type)
    payload = {
        "course": asdict(course),
        "filter": args.type,
        "count": len(items),
        "activities": [asdict(x) for x in items],
    }
    lines = [f"Course: {course.name} [{course.class_name or course.class_id}] ({len(items)} activity item(s), type={args.type}):"]
    for i, a in enumerate(items, start=1):
        ust = f" userStatus={a.user_status}" if a.user_status is not None else ""
        title_line = a.name.splitlines()[0] if a.name else "(无标题)"
        lines.append(
            f"  {i}. [{a.type_label}] {title_line} ({a.status_label}{ust}) | {a.start_time or '-'} [id={a.active_id}]"
        )
    _emit(payload, as_json=args.json, out_path=args.out, human_text="\n".join(lines))
    return 0


def cmd_tasks(args: argparse.Namespace) -> int:
    client = _client_with_cookies(args)
    course = client.resolve_course(args.course)
    ctx = client.get_course_context(course.url)
    res = client.get_task_engine_summary(ctx)
    payload = {"course": asdict(course), **res}
    lines = [
        f"Course: {course.name} [{course.class_name or course.class_id}] ({res['task_count']} task-engine course(s)):"
    ]
    if not res["tasks"]:
        lines.append("  (No task-engine project tasks linked to this class.)")
    for t in res["tasks"]:
        pct = f"{t['speed_percent']}%" if t.get("speed_percent") is not None else "N/A"
        lines.append(
            f"  Task: {t['name']} | {t['plan_finish_count']}/{t['plan_count']} ({pct}) | "
            f"qualify={t['qualify_status'] or '-'}"
        )
        if t.get("error"):
            lines.append(f"    [WARN] {t['error']}")
        for g in t.get("groups", []):
            lock = "UNLOCKED" if g["allow_study"] else f"LOCKED ({g['unlock_condition'] or '需完成前置'})"
            lines.append(f"    [Group {g['sort']}] {g['name']} — {lock} ({g['plan_count']} plan(s))")
            for idx, p in enumerate(g["plans"], 1):
                tag = "[DONE]" if p["is_finish"] else "[TODO]"
                rate = f"{p['job_complete_rate']}%" if p.get("job_complete_rate") is not None else "-"
                extra = f" | score={p['total_score']}" if p.get("total_score") else ""
                ai_uuid = (p.get("ai_publish_uuid") or "").strip()
                uuid_part = f" | ai_publish_uuid={ai_uuid}" if ai_uuid else ""
                lines.append(
                    f"      {idx}. {tag} [{p['plan_type_name'] or p['plan_type']}] {p['name']} ({rate}{extra}{uuid_part})"
                )
    _emit(payload, as_json=args.json, out_path=args.out, human_text="\n".join(lines))
    return 0


def _resolve_ai_practice_target(
    client: ChaoxingClient, args: argparse.Namespace
) -> tuple[str, dict[str, Any] | None]:
    """Resolve an AI实践 target URL from `--url` or pure-HTTP `--course [--plan]`."""
    target_url = (getattr(args, "url", None) or "").strip()
    if target_url:
        return target_url, None

    course_q = (getattr(args, "course", None) or "").strip()
    if not course_q:
        raise ChaoxingError(
            "Provide `--course <课程> [--plan <任务名或planId>]` (pure-HTTP auto-discovery via getToStudyUrl) "
            "or `--url <situationalDialogue_url>`.\n"
            "若接口拿不到直链，可运行 `python3 scripts/browser/chaoxing_copilot.py open-module --course <课程> --tab tasks` "
            "（注意：不是非计分的 `--tab ai-practice`），点开任务后复制地址栏 URL 传给 `--url`。\n"
            "硬性熔断警告：严禁猜 UUID、严禁 CDP 注入 Cookie、严禁抓前端 JS 逆向！"
        )

    course = client.resolve_course(course_q)
    ctx = client.get_course_context(course.url)
    resolved = ChaoxingClient.resolve_ai_practice_plan(
        client,
        ctx,
        plan_query=getattr(args, "plan", None),
        prefer_todo=not getattr(args, "include_done", False),
    )
    if resolved.get("url"):
        return str(resolved["url"]), resolved

    ai_plans = resolved.get("all_ai_plans") or []
    names = ", ".join(p.get("name") or "(unnamed)" for p in ai_plans) or "(none)"
    uuids = [
        (p.get("ai_publish_uuid") or "").strip()
        for p in ai_plans
        if (p.get("ai_publish_uuid") or "").strip()
    ]
    if uuids:
        uuid_note = f" (ai_publish_uuid={', '.join(uuids)})"
    else:
        uuid_note = " (未开始的任务在首次作答前列表 API 的 hyper_link 与 ai_publish_uuid 均为空，且 getToStudyUrl 未返回直链)"
    jump_note = f" [getToStudyUrl: {resolved['jump_error']}]" if resolved.get("jump_error") else ""
    raise ChaoxingError(
        f"Found AI实践 plan(s) ({names}) but task API did not expose a direct "
        f"situationalDialogue URL{uuid_note}{jump_note}.\n"
        "下一步：\n"
        f"  1. 运行 `python3 scripts/browser/chaoxing_copilot.py open-module --course \"{course_q}\" --tab tasks` 打开任务页（注意：不是非计分的 `--tab ai-practice`）；\n"
        "  2. 或请用户在浏览器中打开课程「任务」页点击进入 AI 实践情景对话，复制 `situationalDialogue` 完整 URL 传给 `--url <situationalDialogue_url>`。\n"
        "硬性熔断警告：严禁猜 UUID、严禁 CDP 注入 Cookie、严禁抓前端 JS 逆向！拿不到直链或连续失败 2 次必须立即停手请求用户提供 URL。"
    )


def cmd_ai_practice_info(args: argparse.Namespace) -> int:
    client = _client_with_cookies(args)
    target_url, resolved = _resolve_ai_practice_target(client, args)
    info = client.get_ai_practice_info(target_url)
    if resolved:
        info = dict(info)
        info["resolved_plan"] = {
            "task_name": resolved.get("task_name"),
            "group_sort": resolved.get("group_sort"),
            "group_name": resolved.get("group_name"),
            "plan_id": (resolved.get("plan") or {}).get("plan_id"),
            "plan_name": (resolved.get("plan") or {}).get("name"),
            "is_finish": (resolved.get("plan") or {}).get("is_finish"),
            "url_source": resolved.get("url_source"),
            "clean_url": resolved.get("clean_url"),
        }
    clean_url = info.get("clean_url") or (resolved.get("clean_url") if resolved else "") or info.get("url") or ""
    lines = [
        f"AI实践: {info['title']} ({info['start_time']} ~ {info['end_time']})",
    ]
    if resolved:
        pl = resolved.get("plan") or {}
        st = "DONE" if pl.get("is_finish") else "TODO"
        lines.append(
            f"  Plan: [Group {resolved.get('group_sort')}] {pl.get('name')} "
            f"[{st}] (planId={pl.get('plan_id') or '-'}, via={resolved.get('url_source') or '-'})"
        )
    if clean_url:
        lines.append(f"  URL: {clean_url}")
    lines.extend(
        [
            f"  Pass Standard: {info['reach_standard']}分 (strict={info['score_strict_level'] or '-'}) | notAllowPaste={info['not_allow_paste']}",
            f"  Quota: started={info['answer_count']} (remain={info['remain_answer_count']}) | "
            f"scored={info['score_count']} (remain={info['remain_score_count']}) | limit={info['answer_count_limit']}",
            f"  Roles: student={info['user_character']} | AI={info['ai_character']} | model={info['model_mode'] or '-'}",
            f"  Requirement: {info['requirement'][:800]}",
            f"  Prologue: {info['prologue'][:500]}",
            f"  Scored Records: {len(info['answer_records'])}",
        ]
    )
    if info.get("answer_records"):
        latest = info["answer_records"][0]
        if isinstance(latest, dict):
            lines.append(
                f"  Latest Record: score={latest.get('score')} | status={latest.get('statusMsg') or latest.get('status')} | time={latest.get('submitTime') or latest.get('time') or '-'}"
            )
    if info.get("record_uuid") and info.get("record_status") == 0:
        lines.append(
            f"  Active Draft: recordUuid={info['record_uuid']} (status=0, messages={info.get('message_count', 0)})"
        )
    _emit(info, as_json=args.json, out_path=args.out, human_text="\n".join(lines))
    return 0


DIALOGUE_RISK_NOTICE = (
    "[风险提示 / RISK NOTICE] 即将通过纯 HTTP 向超星「AI实践-情景对话」发起写操作。\n"
    "  1. 配额消耗：dialogue-init 会消耗 1 次作答机会，dialogue-submit 会结束并评分；\n"
    "  2. 不可撤回：对话内容与评分记录会保存至教师可见的学习记录中；\n"
    "  3. 风控提醒：请勿高频调用，脚本不绕过登录或验证码门禁。"
)

DOWORK_RISK_NOTICE = (
    "[风险提示 / RISK NOTICE] 即将通过纯 HTTP 向超星「作业作答页」上传附件或保存草稿。\n"
    "  1. dowork-save-draft 仅触发 pyFlag=1 草稿保存（绝不最终提交），但会覆盖该题已有草稿；\n"
    "  2. 最终提交必须在浏览器中亲自目视核对附件与正文后点击「提交」。"
)


def cmd_dialogue_init(args: argparse.Namespace) -> int:
    if not args.ack_risk:
        print("REFUSED: dialogue-init requires --ack-risk.\n" + DIALOGUE_RISK_NOTICE, file=sys.stderr)
        return 2
    print(DIALOGUE_RISK_NOTICE, file=sys.stderr)
    client = _client_with_cookies(args)
    target_url, resolved = _resolve_ai_practice_target(client, args)
    res = client.dialogue_init(target_url, reuse_active=args.reuse_active)
    if resolved:
        res = dict(res)
        res["url_source"] = resolved.get("url_source")
    tag = "Reused active" if res.get("reused_active") else "Initialized"
    clean_url = res.get("clean_url") or (resolved.get("clean_url") if resolved else "") or target_url
    lines = [
        f"{tag} recordUuid={res['record_uuid']} (remain_started={res.get('remain_answer_count')})",
        f"  URL: {clean_url}",
    ]
    if res.get("prologue"):
        lines.append(f"  Prologue: {str(res['prologue'])[:400]}")
    _emit(
        res,
        as_json=args.json,
        out_path=args.out,
        human_text="\n".join(lines),
    )
    return 0


def cmd_dialogue_check_style(args: argparse.Namespace) -> int:
    text = (
        normalize_cli_text(args.text)
        if args.text is not None
        else Path(args.file).read_text(encoding="utf-8").strip()
    )
    stripped = False
    if args.strip_markdown:
        text = strip_markdown_for_chat(text)
        stripped = True
    res = check_student_chat_style(text, phase=args.phase)
    res["stripped"] = stripped
    status = "PASS" if res["ok"] else "WARN"
    lines = [
        f"[{status}] phase={res['phase']} | chars={res['char_count']} | paras={res['paragraph_count']} "
        f"| questions={res['question_count']} | example={str(res['has_example']).lower()} "
        f"| continuity={str(res['has_continuity']).lower()}",
    ]
    for w in res["warnings"]:
        lines.append(f"STYLE_WARN: {w}")
    for h in res["hints"]:
        lines.append(f"STYLE_HINT: {h}")
    _emit(res, as_json=args.json, out_path=args.out, human_text="\n".join(lines))
    if args.strict_style and not res["ok"]:
        print(
            "REFUSED: --strict-style rejected draft due to style warning(s) above. "
            "Rewrite as a short plain-text two-beat student turn (reply + concrete example + 1 question).",
            file=sys.stderr,
        )
        return 2
    return 0


def cmd_dialogue_send(args: argparse.Namespace) -> int:
    if not (args.auto_send and args.ack_risk):
        print("REFUSED: dialogue-send requires BOTH --auto-send and --ack-risk.\n" + DIALOGUE_RISK_NOTICE, file=sys.stderr)
        return 2
    print(DIALOGUE_RISK_NOTICE, file=sys.stderr)
    text = (
        normalize_cli_text(args.text)
        if args.text is not None
        else Path(args.file).read_text(encoding="utf-8").strip()
    )
    if args.strip_markdown:
        text = strip_markdown_for_chat(text)
    style_res = check_student_chat_style(text, phase=args.phase)
    style_warnings = style_res["warnings"]
    for w in style_warnings:
        print(f"STYLE_WARN: {redact_text(w)}", file=sys.stderr)
    for h in style_res["hints"]:
        print(f"STYLE_HINT: {redact_text(h)}", file=sys.stderr)
    if args.strict_style and not style_res["ok"]:
        print(
            "REFUSED: --strict-style rejected message due to style warning(s) above. "
            "Rewrite as a short plain-text two-beat student turn or pass --strip-markdown.",
            file=sys.stderr,
        )
        return 2
    client = _client_with_cookies(args)
    target_url, _ = _resolve_ai_practice_target(client, args)
    res = client.dialogue_send(target_url, args.record_uuid, text, attachments=args.attachment, model_id=args.model_id)
    res["style_warnings"] = style_warnings
    res["style_check"] = style_res
    _emit(res, as_json=args.json, out_path=args.out, human_text=res["reply"])
    return 0


def cmd_dialogue_submit(args: argparse.Namespace) -> int:
    if not (args.confirm_submit and args.ack_risk):
        print("REFUSED: dialogue-submit requires BOTH --confirm-submit and --ack-risk.\n" + DIALOGUE_RISK_NOTICE, file=sys.stderr)
        return 2
    print(DIALOGUE_RISK_NOTICE, file=sys.stderr)
    client = _client_with_cookies(args)
    target_url, _ = _resolve_ai_practice_target(client, args)
    res = client.dialogue_submit(target_url, args.record_uuid)
    ev = res.get("evaluation") or {}
    lines = [f"Submitted recordUuid={res['record_uuid']} | score={ev.get('score')}"]
    ev_obj = ev.get("result")
    if isinstance(ev_obj, dict):
        points = ev_obj.get("points")
        if isinstance(points, list):
            for pt in points:
                if isinstance(pt, dict):
                    lines.append(f"  - {pt.get('name') or '维度'}: {pt.get('score')}分")
        summary = str(ev_obj.get("summary") or "").strip()
        if summary:
            lines.append(f"  Summary: {summary[:400]}")
    _emit(res, as_json=args.json, out_path=args.out, human_text="\n".join(lines))
    return 0


def cmd_dowork_inspect(args: argparse.Namespace) -> int:
    client = _client_with_cookies(args)
    info = client.inspect_dowork(args.url)
    lines = [
        f"Title: {info['title']} | is_dowork={info['is_dowork']} | upload_ready={info['upload_ready']}",
        f"Buttons: save_draft={info['has_save_draft_button']} | submit={info['has_submit_button']} | questions={info['question_count']}",
    ]
    for q in info["questions"]:
        lines.append(f"  Q{q['index']} [qid={q['qid']}, type={q['typename']}/{q['answertype']}] attachments={len(q['attachments'])}")
        lines.append(f"    {q['prompt'][:220]}")
    _emit(info, as_json=args.json, out_path=args.out, human_text="\n".join(lines))
    return 0


def cmd_dowork_upload(args: argparse.Namespace) -> int:
    if not args.confirm_draft:
        print(
            "REFUSED: dowork-upload requires --confirm-draft (explicit draft-only confirmation; never final submits).\n"
            + DOWORK_RISK_NOTICE,
            file=sys.stderr,
        )
        return 2
    print(DOWORK_RISK_NOTICE, file=sys.stderr)
    client = _client_with_cookies(args)
    res = client.upload_dowork_attachment(args.url, Path(args.file))
    _emit(res, as_json=args.json, out_path=args.out, human_text=f"Uploaded {res['filename']} ({res['filesize']}) objectId={res['objectid']}")
    return 0


def cmd_dowork_save_draft(args: argparse.Namespace) -> int:
    if not args.confirm_draft:
        print(
            "REFUSED: dowork-save-draft requires --confirm-draft (explicit draft-only confirmation; never final submits).\n"
            + DOWORK_RISK_NOTICE,
            file=sys.stderr,
        )
        return 2
    print(DOWORK_RISK_NOTICE, file=sys.stderr)
    client = _client_with_cookies(args)
    res = client.save_dowork_draft(
        args.url,
        args.qid,
        text=args.text or "",
        html_content=args.html,
        files=[Path(p) for p in (args.file or [])],
    )
    _emit(res, as_json=args.json, out_path=args.out, human_text=f"Draft saved={res['saved_draft']} | submitted=False | uploads={len(res['uploaded_attachments'])}")
    return 0 if res.get("ok") else 1


def cmd_ai_workbench(args: argparse.Namespace) -> int:
    client = _client_with_cookies(args)
    course = client.resolve_course(args.course)
    ctx = client.get_course_context(course.url)
    res = client.get_ai_workbench(ctx)
    payload = {"course": asdict(course), **res}
    lines = [
        f"Course: {course.name} [{course.class_name or course.class_id}] AI Workbench",
        f"  Tabs: {len(res['tabs'])}",
        f"  AI Practice Assistant URL: {res['ai_practice_assistant_url'] or '(none)'}",
    ]
    _emit(payload, as_json=args.json, out_path=args.out, human_text="\n".join(lines))
    return 0


def cmd_download(args: argparse.Namespace) -> int:
    client = _client_with_cookies(args)
    download_url = args.url
    filename = args.filename
    if args.objectid:
        meta = client.resolve_ananas_object(args.objectid)
        download_url = meta.get("download") or download_url
        if not filename and meta.get("filename"):
            filename = str(meta["filename"])
    if not download_url:
        raise ChaoxingError("Provide --url or a valid --objectid.")
    saved = client.download_file(download_url, Path(args.dir), filename=filename)
    res = {"saved_to": str(saved), "bytes": saved.stat().st_size, "url": download_url}
    _emit(res, as_json=args.json, out_path=args.out, human_text=f"Downloaded {res['bytes']} bytes -> {saved}")
    return 0


def _make_common_parent() -> argparse.ArgumentParser:
    """Shared options accepted both before and after subcommands."""
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "--cookies",
        default=argparse.SUPPRESS,
        help=f"Path to Chaoxing cookies JSON (default: {DEFAULT_COOKIES_PATH})",
    )
    common.add_argument(
        "--delay",
        type=float,
        default=argparse.SUPPRESS,
        help="Minimum seconds between HTTP requests (default: 1.0)",
    )
    common.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="Output JSON")
    common.add_argument("--out", default=argparse.SUPPRESS, help="Write output to file (UTF-8)")
    return common


def build_parser() -> argparse.ArgumentParser:
    common = _make_common_parent()
    parser = argparse.ArgumentParser(
        prog="chaoxing-cli",
        description="Read-only Chaoxing (超星学习通) helper CLI calibrated for NWAFU.",
    )
    parser.add_argument(
        "--cookies",
        default=str(DEFAULT_COOKIES_PATH),
        help=f"Path to Chaoxing cookies JSON (default: {DEFAULT_COOKIES_PATH})",
    )
    parser.add_argument(
        "--delay",
        type=float,
        default=1.0,
        help="Minimum seconds between HTTP requests (default: 1.0)",
    )
    parser.add_argument("--json", action="store_true", default=False, help="Output JSON")
    parser.add_argument("--out", default=None, help="Write output to file (UTF-8)")

    sub = parser.add_subparsers(dest="command", required=True)

    p_sync = sub.add_parser("sync-cookies", parents=[common], help="Sync .chaoxing.com cookies from managed browser CDP")
    p_sync.add_argument(
        "--cdp-url",
        default=None,
        help="CDP base URL (auto-reads $HOME/.nwafu-db-practicum/browser-state.json or NWAFU_CDP_URL, fallback http://127.0.0.1:9222)",
    )
    p_sync.set_defaults(func=cmd_sync_cookies)

    p_imp = sub.add_parser("import-cookies", parents=[common], help="Import cookies securely from stdin, file, or deprecated header")
    p_imp.add_argument("--cookie-file", help="Path to JSON or Netscape cookies.txt (preferred; use '-' for stdin)")
    p_imp.add_argument("--cookie-stdin", action="store_true", help="Read cookies from stdin (auto-detects JSON/Netscape/Cookie header; preferred)")
    p_imp.add_argument("--from-file", help="Deprecated alias for --cookie-file (use '-' for stdin)")
    p_imp.add_argument("--format", choices=["auto", "json", "netscape", "header"], default="auto")
    p_imp.add_argument("--cookie-header", help="[Deprecated] Raw `Cookie: k=v; ...` header string (prefer --cookie-stdin or --cookie-file)")
    p_imp.set_defaults(func=cmd_import_cookies)

    p_login = sub.add_parser("login", parents=[common], help="Fallback AES-CBC login using CHAOXING_PHONE & CHAOXING_PASSWORD")
    p_login.set_defaults(func=cmd_login)

    p_who = sub.add_parser("whoami", parents=[common], help="Verify active Chaoxing session & account info")
    p_who.set_defaults(func=cmd_whoami)

    p_courses = sub.add_parser("courses", parents=[common], help="List courses (active & ended, with class & teacher)")
    p_courses.add_argument("--filter", help="Filter by course name, class name, teacher, courseId, or classId")
    p_courses.set_defaults(func=cmd_courses)

    p_cinfo = sub.add_parser("course-info", parents=[common], help="Inspect course hidden tokens & navigation tabs")
    p_cinfo.add_argument("--course", required=True, help="Course name, class name, classId, or courseId")
    p_cinfo.set_defaults(func=cmd_course_info)

    p_not = sub.add_parser("notices", parents=[common], help="Read course notices & grading criteria (课程须知/考核标准)")
    p_not.add_argument("--course", required=True, help="Course name, class name, classId, or courseId")
    p_not.set_defaults(func=cmd_notices)

    p_ch = sub.add_parser("chapters", parents=[common], help="List chapter tree & task-point completion progress (章节/任务点)")
    p_ch.add_argument("--course", required=True, help="Course name, class name, classId, or courseId")
    p_ch.set_defaults(func=cmd_chapters)

    p_hw = sub.add_parser("homeworks", parents=[common], help="List homework/practicum assignments and deadlines (作业)")
    p_hw.add_argument("--course", required=True, help="Course name, class name, classId, or courseId")
    p_hw.add_argument("--todo-only", action="store_true", help="Only show incomplete assignments")
    p_hw.set_defaults(func=cmd_homeworks)

    p_hwd = sub.add_parser("homework-detail", parents=[common], help="Fetch task requirements, questions, and attachments")
    p_hwd.add_argument("--url", help="Direct detail URL from `homeworks` output")
    p_hwd.add_argument("--course", help="Course name, class name, classId, or courseId (used with --work)")
    p_hwd.add_argument("--work", help="Homework name substring or workId")
    p_hwd.add_argument("--save-html", help="Optionally save raw detail HTML to a file")
    p_hwd.add_argument("--no-resolve-attachments", action="store_true", help="Skip resolving ananas objectids")
    p_hwd.set_defaults(func=cmd_homework_detail)

    p_ex = sub.add_parser("exams", parents=[common], help="List exams/quizzes for a course (考试)")
    p_ex.add_argument("--course", required=True, help="Course name, class name, classId, or courseId")
    p_ex.set_defaults(func=cmd_exams)

    p_mat = sub.add_parser("materials", parents=[common], help="List course materials & folders (资料)")
    p_mat.add_argument("--course", required=True, help="Course name, class name, classId, or courseId")
    p_mat.add_argument("--folder", help="Optional folder dataId to traverse into a subfolder")
    p_mat.set_defaults(func=cmd_materials)

    p_act = sub.add_parser("activities", parents=[common], help="Read-only class activities, attendance/sign-in history & AI实践 (任务)")
    p_act.add_argument("--course", required=True, help="Course name, class name, classId, or courseId")
    p_act.add_argument("--type", choices=["all", "sign", "ai"], default="all", help="Filter activity kind (default: all)")
    p_act.set_defaults(func=cmd_activities)

    p_tasks = sub.add_parser("tasks", parents=[common], help="Read-only dynamic task.chaoxing.com task-engine groups, plans & progress")
    p_tasks.add_argument("--course", required=True, help="Course name, class name, classId, or courseId")
    p_tasks.set_defaults(func=cmd_tasks)

    p_aip = sub.add_parser("ai-practice-info", parents=[common], help="Read-only metadata inspection for AI实践 situationalDialogue (pure-HTTP via --course or --url)")
    p_aip.add_argument("--url", help="Direct situationalDialogue URL (with courseid, clazzid, publishRelationUuid)")
    p_aip.add_argument("--course", help="Course name, class name, classId, or courseId (auto-resolves via task.chaoxing.com getToStudyUrl)")
    p_aip.add_argument("--plan", help="Optional AI实践 plan name substring or planId (default: first unlocked unfinished AI实践)")
    p_aip.add_argument("--include-done", action="store_true", help="When --plan is omitted, allow selecting the latest finished AI实践 instead of preferring TODO")
    p_aip.set_defaults(func=cmd_ai_practice_info)

    p_di = sub.add_parser("dialogue-init", parents=[common], help="[Gated HTTP] Start situationalDialogue session (consumes 1 attempt; accepts --url or --course)")
    p_di.add_argument("--url", help="situationalDialogue URL (or use --course [--plan])")
    p_di.add_argument("--course", help="Course hint to auto-resolve AI实践 URL via pure HTTP (when --url is omitted)")
    p_di.add_argument("--plan", help="Optional AI实践 plan name substring or planId (used with --course)")
    p_di.add_argument("--include-done", action="store_true", help="Allow selecting a finished AI实践 when --plan is omitted")
    p_di.add_argument("--reuse-active", action="store_true", help="Reuse existing unfinished draft (recordStatus=0) without consuming a new attempt")
    p_di.add_argument("--ack-risk", action="store_true", help="Acknowledge quota/record risks")
    p_di.set_defaults(func=cmd_dialogue_init)

    p_dcs = sub.add_parser(
        "dialogue-check-style",
        parents=[common],
        help="Read-only preflight check for two-beat natural student-dialogue style",
    )
    g_dcs = p_dcs.add_mutually_exclusive_group(required=True)
    g_dcs.add_argument("--text", help="Draft message text to check")
    g_dcs.add_argument("--file", help="UTF-8 file containing draft message text")
    p_dcs.add_argument(
        "--phase",
        choices=VALID_PHASES,
        default="middle",
        help="Dialogue turn phase: opening | middle (default) | confirm | closing",
    )
    p_dcs.add_argument("--strip-markdown", action="store_true", help="Strip common Markdown markers before checking")
    p_dcs.add_argument("--strict-style", action="store_true", help="Exit with code 2 if any style warning is triggered")
    p_dcs.set_defaults(func=cmd_dialogue_check_style)

    p_ds = sub.add_parser("dialogue-send", parents=[common], help="[Gated HTTP] Send one turn to situationalDialogue (built-in --strict-style; requires --auto-send --ack-risk)")
    p_ds.add_argument("--url", help="situationalDialogue URL (recommended after init to avoid extra task-list lookups; or use --course [--plan])")
    p_ds.add_argument("--course", help="Course hint to auto-resolve AI实践 URL when --url is omitted")
    p_ds.add_argument("--plan", help="Optional AI实践 plan name substring or planId (used with --course)")
    p_ds.add_argument("--include-done", action="store_true", help="Allow selecting a finished AI实践 when --plan is omitted")
    p_ds.add_argument("--record-uuid", required=True, help="recordUuid from dialogue-init")
    g_ds = p_ds.add_mutually_exclusive_group(required=True)
    g_ds.add_argument("--text", help="Message text")
    g_ds.add_argument("--file", help="UTF-8 file containing message text")
    p_ds.add_argument("--attachment", action="append", default=[], help="Optional uploaded objectId (repeatable)")
    p_ds.add_argument("--model-id", default=None, help="Optional modelId")
    p_ds.add_argument("--auto-send", action="store_true", help="Explicitly opt into sending a live turn automatically")
    p_ds.add_argument("--ack-risk", action="store_true", help="Acknowledge record/quota risks")
    p_ds.add_argument(
        "--phase",
        choices=VALID_PHASES,
        default="middle",
        help="Dialogue turn phase: opening | middle (default) | confirm | closing",
    )
    p_ds.add_argument("--strip-markdown", action="store_true", help="Strip common Markdown markers (**, `, #, - ) before linting/sending")
    p_ds.add_argument("--strict-style", action="store_true", help="Refuse with exit code 2 if student-chat style warnings are triggered")
    p_ds.set_defaults(func=cmd_dialogue_send)

    p_dsub = sub.add_parser("dialogue-submit", parents=[common], help="[Gated HTTP] Submit situationalDialogue & parse evaluate/stream SSE score (accepts --url or --course)")
    p_dsub.add_argument("--url", help="situationalDialogue URL (or use --course [--plan])")
    p_dsub.add_argument("--course", help="Course hint to auto-resolve AI实践 URL when --url is omitted")
    p_dsub.add_argument("--plan", help="Optional AI实践 plan name substring or planId (used with --course)")
    p_dsub.add_argument("--include-done", action="store_true", help="Allow selecting a finished AI实践 when --plan is omitted")
    p_dsub.add_argument("--record-uuid", required=True, help="recordUuid from dialogue-init")
    p_dsub.add_argument("--confirm-submit", action="store_true", help="Explicitly confirm ending & scoring session")
    p_dsub.add_argument("--ack-risk", action="store_true", help="Acknowledge irreversible scoring risk")
    p_dsub.set_defaults(func=cmd_dialogue_submit)

    p_dwi = sub.add_parser("dowork-inspect", parents=[common], help="Read-only HTTP inspection of an unsubmitted mooc2/work/dowork page")
    p_dwi.add_argument("--url", required=True, help="Direct mooc2/work/dowork URL")
    p_dwi.set_defaults(func=cmd_dowork_inspect)

    p_dwu = sub.add_parser("dowork-upload", parents=[common], help="[Draft-gated HTTP] Multipart upload attachment for dowork (requires --confirm-draft; never submits)")
    p_dwu.add_argument("--url", required=True, help="Direct mooc2/work/dowork URL")
    p_dwu.add_argument("--file", required=True, help="Local file path (max 500MB; .html/.gif blocked)")
    p_dwu.add_argument("--confirm-draft", action="store_true", help="Explicitly confirm draft-only attachment upload (never final submits)")
    p_dwu.add_argument("--ack-risk", action="store_true", help="Optional risk acknowledgment flag (also requires --confirm-draft)")
    p_dwu.set_defaults(func=cmd_dowork_upload)

    p_dws = sub.add_parser("dowork-save-draft", parents=[common], help="[Draft-gated HTTP] Save draft (pyFlag=1) on dowork (requires --confirm-draft; NEVER final submits)")
    p_dws.add_argument("--url", required=True, help="Direct mooc2/work/dowork URL")
    p_dws.add_argument("--qid", required=True, help="Question ID from dowork-inspect")
    p_dws.add_argument("--text", default="", help="Plain text answer content")
    p_dws.add_argument("--html", default=None, help="Raw HTML answer content")
    p_dws.add_argument("--file", action="append", default=[], help="Optional local attachment(s) to upload & append")
    p_dws.add_argument("--confirm-draft", action="store_true", help="Explicitly confirm draft-only save (never final submits)")
    p_dws.add_argument("--ack-risk", action="store_true", help="Optional risk acknowledgment flag (also requires --confirm-draft)")
    p_dws.set_defaults(func=cmd_dowork_save_draft)

    p_ai = sub.add_parser("ai-workbench", parents=[common], help="Read-only inspection of course AI workbench (AI助教)")
    p_ai.add_argument("--course", required=True, help="Course name, class name, classId, or courseId")
    p_ai.set_defaults(func=cmd_ai_workbench)

    p_dl = sub.add_parser("download", parents=[common], help="Download a Chaoxing attachment by URL or ananas objectid")
    p_dl.add_argument("--url", help="Direct download URL (e.g. coursedata/downloadData)")
    p_dl.add_argument("--objectid", help="Chaoxing ananas objectid")
    p_dl.add_argument("--dir", default="./materials", help="Destination directory (default: ./materials)")
    p_dl.add_argument("--filename", help="Optional override filename")
    p_dl.set_defaults(func=cmd_download)

    return parser


def main(argv: list[str] | None = None) -> int:
    for _stream in (sys.stdin, sys.stdout, sys.stderr):
        if hasattr(_stream, "reconfigure"):
            try:
                _stream.reconfigure(encoding="utf-8", errors="replace")
            except (AttributeError, OSError, ValueError):
                pass
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except ChaoxingAuthError as exc:
        print(f"[AUTH ERROR] {redact_text(str(exc))}", file=sys.stderr)
        return 2
    except ChaoxingError as exc:
        print(f"[ERROR] {redact_text(str(exc))}", file=sys.stderr)
        return 1
    except Exception as exc:
        print(f"[UNEXPECTED ERROR] {redact_text(str(exc))}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
