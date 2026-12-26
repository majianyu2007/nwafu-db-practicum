#!/usr/bin/env python3
"""Command-line interface for Chaoxing (超星学习通) read-only practicum helpers.

Examples:
  python3 scripts/chaoxing/cli.py sync-cookies
  python3 scripts/chaoxing/cli.py whoami
  python3 scripts/chaoxing/cli.py courses --filter 数据库
  python3 scripts/chaoxing/cli.py homeworks --course 数据库
  python3 scripts/chaoxing/cli.py homework-detail --course 数据库 --work 实践 --json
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
from client import ChaoxingAuthError, ChaoxingClient, ChaoxingError


def _emit(data: Any, *, as_json: bool, out_path: str | None = None, human_text: str | None = None) -> None:
    if out_path:
        dest = Path(out_path).expanduser()
        dest.parent.mkdir(parents=True, exist_ok=True)
        if as_json or dest.suffix.lower() == ".json":
            dest.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        else:
            dest.write_text(human_text if human_text is not None else json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"Saved output to {dest}")
        return

    if as_json or human_text is None:
        print(json.dumps(data, ensure_ascii=False, indent=2))
    else:
        print(human_text)


def _client_with_cookies(args: argparse.Namespace) -> ChaoxingClient:
    client = ChaoxingClient(cookies_path=Path(args.cookies), rate_limit_sec=args.delay)
    client.load_cookies_from_file()
    return client


def cmd_sync_cookies(args: argparse.Namespace) -> int:
    client = ChaoxingClient(cookies_path=Path(args.cookies))
    res = client.sync_cookies_from_cdp(cdp_url=args.cdp_url, save=True)
    human = (
        f"Synced {res['cookie_count']} Chaoxing cookie(s) from {res['cdp_url']}\n"
        f"  UID: {res['uid'] or '(not logged in yet)'}\n"
        f"  Saved: {res['saved_to']}"
    )
    _emit(res, as_json=args.json, out_path=args.out, human_text=human)
    return 0


def cmd_import_cookies(args: argparse.Namespace) -> int:
    if args.cookie_header:
        cookies = parse_cookie_header(args.cookie_header)
    elif args.from_file:
        if args.from_file == "-":
            raw_text = sys.stdin.read()
            if args.format == "netscape":
                cookies = parse_netscape_cookies(raw_text)
            else:
                parsed = json.loads(raw_text)
                raw_list = parsed["cookies"] if isinstance(parsed, dict) and isinstance(parsed.get("cookies"), list) else parsed
                cookies = [normalize_cookie_dict(c) for c in raw_list if isinstance(c, dict) and c.get("name")]
        else:
            src = Path(args.from_file).expanduser()
            if args.format == "netscape":
                cookies = parse_netscape_cookies(src.read_text(encoding="utf-8"))
            else:
                cookies = load_cookies_json(src)
    else:
        raise ChaoxingError("Specify either --from-file or --cookie-header.")

    saved = save_cookies_json(cookies, Path(args.cookies))
    uid = next((c["value"] for c in cookies if c["name"] in ("_uid", "UID")), None)
    res = {"cookie_count": len(cookies), "uid": uid, "saved_to": str(saved)}
    _emit(res, as_json=args.json, human_text=f"Imported {len(cookies)} cookie(s) -> {saved} (UID={uid or 'N/A'})")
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
    _emit(res, as_json=args.json, human_text=f"Login OK. UID={res['uid']} Saved={res['saved_to']}")
    return 0


def cmd_whoami(args: argparse.Namespace) -> int:
    client = _client_with_cookies(args)
    info = client.get_account_info()
    human = f"Logged in: UID={info['uid']}\n" + "\n".join(f"  {ln}" for ln in info["summary_lines"][:12])
    _emit(info, as_json=args.json, out_path=args.out, human_text=human)
    return 0


def cmd_courses(args: argparse.Namespace) -> int:
    client = _client_with_cookies(args)
    courses = client.list_courses(filter_text=args.filter)
    payload = [asdict(c) for c in courses]
    lines = [f"Found {len(courses)} course(s):"]
    for i, c in enumerate(courses, start=1):
        lines.append(f"[{i}] {c.name}  (courseId={c.course_id}, classId={c.class_id})")
    _emit(payload, as_json=args.json, out_path=args.out, human_text="\n".join(lines))
    return 0


def cmd_course_info(args: argparse.Namespace) -> int:
    client = _client_with_cookies(args)
    course = client.resolve_course(args.course)
    ctx = client.get_course_context(course.url)
    payload = {"course": asdict(course), "context": ctx}
    lines = [
        f"Course: {course.name} (courseId={ctx['course_id']}, classId={ctx['class_id']})",
        f"  cpi={ctx['cpi']} fid={ctx['fid']} bbsid={ctx['bbsid']}",
        f"  workEnc={'present' if ctx['work_enc'] else 'missing'}  examEnc={'present' if ctx['exam_enc'] else 'missing'}",
        f"  nav keys: {', '.join(sorted(ctx['nav_urls'].keys()))}",
    ]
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
    lines = [f"Course: {course.name} ({len(hws)} homework item(s)):"]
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
            lines.append(f"  Q{q['index']} [{q['qtype']}] {q['title']}")
            for opt in q["options"]:
                lines.append(f"      {opt}")
            if q["student_answer"] or q["correct_answer"] or q["score"]:
                lines.append(
                    f"      my={q['student_answer'] or '-'} | right={q['correct_answer'] or '-'} | score={q['score'] or '-'}"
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
    payload = {"course": asdict(course), "count": len(exams), "exams": exams}
    lines = [f"Course: {course.name} ({len(exams)} exam(s)):"]
    for i, e in enumerate(exams, start=1):
        lines.append(f"  {i}. {e['label']}")
    _emit(payload, as_json=args.json, out_path=args.out, human_text="\n".join(lines))
    return 0


def cmd_materials(args: argparse.Namespace) -> int:
    client = _client_with_cookies(args)
    course = client.resolve_course(args.course)
    ctx = client.get_course_context(course.url)
    res = client.list_materials(ctx)
    payload = {"course": asdict(course), **res}
    lines = [f"Course: {course.name} ({res['attachment_count']} material link(s)):"]
    for a in res["attachments"]:
        lines.append(f"  - {a['name']} | objectId={a['object_id'] or '-'} | url={a['url'] or '-'}")
    if not res["attachments"]:
        lines.append(f"  Note: {res['note']}")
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
    _emit(res, as_json=args.json, human_text=f"Downloaded {res['bytes']} bytes -> {saved}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="chaoxing-cli",
        description="Read-only Chaoxing (超星学习通) helper CLI aligned with LIXIYAN01/chaoxing-api.",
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
    parser.add_argument("--json", action="store_true", help="Output JSON")
    parser.add_argument("--out", help="Write output to file (UTF-8)")

    sub = parser.add_subparsers(dest="command", required=True)

    p_sync = sub.add_parser("sync-cookies", help="Sync .chaoxing.com cookies from managed browser CDP")
    p_sync.add_argument(
        "--cdp-url",
        default=None,
        help="CDP base URL (auto-reads $HOME/.nwafu-db-practicum/browser-state.json or NWAFU_CDP_URL, fallback http://127.0.0.1:9222)",
    )
    p_sync.set_defaults(func=cmd_sync_cookies)

    p_imp = sub.add_parser("import-cookies", help="Import cookies from JSON, Netscape file, or Cookie header")
    p_imp.add_argument("--from-file", help="Path to JSON or Netscape cookies.txt (use '-' for stdin)")
    p_imp.add_argument("--format", choices=["json", "netscape"], default="json")
    p_imp.add_argument("--cookie-header", help="Raw `Cookie: k=v; ...` header string")
    p_imp.set_defaults(func=cmd_import_cookies)

    p_login = sub.add_parser("login", help="Fallback AES-CBC login using CHAOXING_PHONE & CHAOXING_PASSWORD")
    p_login.set_defaults(func=cmd_login)

    p_who = sub.add_parser("whoami", help="Verify active Chaoxing session & account info")
    p_who.set_defaults(func=cmd_whoami)

    p_courses = sub.add_parser("courses", help="List courses (active & ended)")
    p_courses.add_argument("--filter", help="Filter by course name substring or courseId")
    p_courses.set_defaults(func=cmd_courses)

    p_cinfo = sub.add_parser("course-info", help="Inspect course hidden fields (workEnc, examEnc, etc.)")
    p_cinfo.add_argument("--course", required=True, help="Course name substring or courseId")
    p_cinfo.set_defaults(func=cmd_course_info)

    p_hw = sub.add_parser("homeworks", help="List homework/practicum assignments and deadlines for a course")
    p_hw.add_argument("--course", required=True, help="Course name substring or courseId")
    p_hw.add_argument("--todo-only", action="store_true", help="Only show incomplete assignments")
    p_hw.set_defaults(func=cmd_homeworks)

    p_hwd = sub.add_parser("homework-detail", help="Fetch task requirements, questions, and attachments")
    p_hwd.add_argument("--url", help="Direct detail URL from `homeworks` output")
    p_hwd.add_argument("--course", help="Course name substring or courseId (used with --work)")
    p_hwd.add_argument("--work", help="Homework name substring or workId")
    p_hwd.add_argument("--save-html", help="Optionally save raw detail HTML to a file")
    p_hwd.add_argument("--no-resolve-attachments", action="store_true", help="Skip resolving ananas objectids")
    p_hwd.set_defaults(func=cmd_homework_detail)

    p_ex = sub.add_parser("exams", help="List exams for a course")
    p_ex.add_argument("--course", required=True, help="Course name substring or courseId")
    p_ex.set_defaults(func=cmd_exams)

    p_mat = sub.add_parser("materials", help="Attempt to list course materials (资料)")
    p_mat.add_argument("--course", required=True, help="Course name substring or courseId")
    p_mat.set_defaults(func=cmd_materials)

    p_dl = sub.add_parser("download", help="Download a Chaoxing attachment by URL or ananas objectid")
    p_dl.add_argument("--url", help="Direct download URL")
    p_dl.add_argument("--objectid", help="Chaoxing ananas objectid")
    p_dl.add_argument("--dir", default="./materials", help="Destination directory (default: ./materials)")
    p_dl.add_argument("--filename", help="Optional override filename")
    p_dl.set_defaults(func=cmd_download)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except ChaoxingAuthError as exc:
        print(f"[AUTH ERROR] {exc}", file=sys.stderr)
        return 2
    except ChaoxingError as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        return 1
    except Exception as exc:
        print(f"[UNEXPECTED ERROR] {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
