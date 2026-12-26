#!/usr/bin/env python3
"""Unified workspace bootstrapper & build/check orchestrator for nwafu-db-practicum.

Pure Python 3 standard library, cross-platform (macOS / Linux / Windows).
Never writes student artifacts into the skill repository itself.

Subcommands:
  init   Initialize a clean external student practicum workspace.
  build  Detect authored specs and build all ready deliverables transactionally.
  check  Run all applicable QA, Oracle SQL, PPTX, freshness, integrity & release audits.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
from pathlib import Path
from typing import Any

# Ensure repo scripts/ is importable when executed directly as `python3 scripts/practicum.py`.
_SCRIPTS_DIR = Path(__file__).resolve().parent
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

from core.builders import (  # noqa: E402
    BUILD_MANIFEST_NAME,
    BUILD_STATE_NAME,
    DEFAULT_PATHS,
    EMPTY_DD,
    EMPTY_RELATIONS,
    MANIFEST_NAME,
    MANIFEST_VERSION,
    QA_VALID_DIR,
    SAMPLE_TOY_DIR,
    SCAFFOLD_READMES,
    SKILL_ROOT,
    SQL_MANIFEST_NAME,
    _load_prev_stage_manifest_strict,
    _record_stage_manifest_from_result,
    build_diagrams,
    build_manifest_payload,
    build_ppt,
    build_sql,
    build_tables,
    build_typst,
    cleanup_commit_staging,
    collect_src_hashes,
    commit_deliverables_and_manifest,
    course_defaults,
    detect_output_conflict_stage,
    detect_snapshot_conflict_stage,
    finalize_deliverables_commit,
    is_inside,
    load_practicum_manifest_strict,
    merge_stage_into_existing_manifest,
    record_build_state,
    safe_cleanup_staging,
    seed_sample_sql,
    stage_deliverables,
    stage_result,
    utc_now,
    validate_deliverables_preflight,
    write_json,
)
from core.checks import (  # noqa: E402
    check_artifact_integrity_stage,
    check_freshness,
    check_oracle,
    check_ppt,
    check_qa,
    check_release_completeness,
    compute_check_overall,
    resolve_submission_mode,
)
from core.course_config import load_course_config  # noqa: E402
from core.io_utils import decode_fs_text, ensure_utf8_stdio, write_text_utf8  # noqa: E402
from core.status import Status, TransactionState, aggregate_status, coerce_status  # noqa: E402
from core.transaction import recover_incomplete_transactions  # noqa: E402
from core.workspace import WorkspaceBuildLock, WorkspaceLockError, new_build_id  # noqa: E402

ensure_utf8_stdio()

# Backward-compatible helper aliases
_load_manifest_strict = load_practicum_manifest_strict
_safe_cleanup_staging = safe_cleanup_staging


def _format_runnable_self_cmd() -> str:
    script = Path(__file__).resolve()
    rel_default = Path("scripts") / "practicum.py"
    try:
        if (Path.cwd().resolve() / rel_default).resolve() == script:
            return "scripts/practicum.py"
    except OSError:
        pass
    try:
        rel = os.path.relpath(script, Path.cwd().resolve())
        if not rel.startswith(".."):
            return Path(rel).as_posix()
    except (OSError, ValueError):
        pass
    return str(script)


def _emit_error(args: argparse.Namespace, msg: str, *, status: str | None = None) -> int:
    if args.json:
        payload: dict[str, Any] = {"ok": False, "error": msg}
        if status:
            payload["status"] = status
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(f"ERROR: {msg}", file=sys.stderr)
    return 1


def _print_dashboard(title: str, ws_dir: Path, stages: list[dict[str, Any]], *, overall: str) -> None:
    print(f"{title}: {ws_dir}")
    print("-" * 64)
    for st in stages:
        tag = f"[{st['status']:<10}]"
        print(f"{tag} {st['stage']:<18} {st['summary']}")
        if st.get("output"):
            for line in st["output"].splitlines():
                print(f"                   {line}")
    print("-" * 64)
    counts: dict[str, int] = {}
    for s in stages:
        st_name = s["status"]
        counts[st_name] = counts.get(st_name, 0) + 1
    order = ("PASS", "CONFLICT", "FAIL", "CORRUPT", "MISSING", "MODIFIED", "STALE", "INCOMPLETE", "UNKNOWN", "SKIPPED")
    parts = ", ".join(
        f"{k}={counts.get(k, 0)}"
        for k in order
        if counts.get(k, 0) or k in ("PASS", "FAIL", "SKIPPED")
    )
    print(f"Overall: {overall} ({parts})")


# ---------------------------------------------------------------------------
# Subcommand: init
# ---------------------------------------------------------------------------
def cmd_init(args: argparse.Namespace) -> int:
    out_dir = Path(args.out).expanduser().resolve()
    if is_inside(out_dir, SKILL_ROOT):
        return _emit_error(
            args,
            f"Refusing to initialize a student workspace inside the skill repo ({SKILL_ROOT}). Choose an external directory.",
        )
    if out_dir.exists() and not out_dir.is_dir():
        return _emit_error(args, f"Output path exists and is not a directory: {out_dir}")
    if out_dir.is_dir() and any(out_dir.iterdir()) and not args.force:
        return _emit_error(args, f"Output directory is not empty: {out_dir}. Pass --force to initialize into it.")

    def_minutes, _, def_service = course_defaults()
    service = args.service if args.service is not None else def_service
    expected_minutes = args.expected_minutes if args.expected_minutes is not None else def_minutes

    for key in (
        "tfd_dir",
        "dfd_dir",
        "er_dir",
        "diagrams_dir",
        "sql_src_dir",
        "sql_dist_dir",
        "report_dir",
        "tables_dir",
        "ppt_dir",
    ):
        (out_dir / DEFAULT_PATHS[key]).mkdir(parents=True, exist_ok=True)

    title = decode_fs_text(args.title)
    manifest = {
        "schema_version": MANIFEST_VERSION,
        "title": title,
        "created_at": utc_now(),
        "sample_seeded": bool(args.with_sample),
        "submission": {
            "mode": "sample" if args.with_sample else "identified",
            "student_name": None,
            "student_id": None,
            "class_name": None,
            "instructor": None,
        },
        "paths": dict(DEFAULT_PATHS),
        "oracle": {"service": service, "dmp_file": args.dmp_file},
        "ppt": {"expected_minutes": expected_minutes},
    }
    write_json(out_dir / MANIFEST_NAME, manifest)

    created_notes: list[str] = []
    for rel, content in SCAFFOLD_READMES:
        write_text_utf8(out_dir / rel, content)
        created_notes.append(rel)

    copied_files: list[str] = []
    if args.with_sample:
        tfd_src = SAMPLE_TOY_DIR / "tfd_toy_flow.json"
        if tfd_src.is_file():
            shutil.copy2(tfd_src, out_dir / "specs" / "tfd" / tfd_src.name)
            copied_files.append(f"specs/tfd/{tfd_src.name}")
        for p in sorted(QA_VALID_DIR.glob("dfd_*.json")):
            shutil.copy2(p, out_dir / "specs" / "dfd" / p.name)
            copied_files.append(f"specs/dfd/{p.name}")
        er_global = QA_VALID_DIR / "er_global.json"
        if er_global.is_file():
            shutil.copy2(er_global, out_dir / "specs" / "er" / er_global.name)
            copied_files.append("specs/er/er_global.json")
        for er_local in sorted(SAMPLE_TOY_DIR.glob("er_local_*.json")):
            shutil.copy2(er_local, out_dir / "specs" / "er" / er_local.name)
            copied_files.append(f"specs/er/{er_local.name}")
        for src_name, dst_rel in (
            ("dd.json", "specs/dd.json"),
            ("project_facts.json", "specs/project_facts.json"),
            ("report.typ", "report/report.typ"),
            ("deck.json", "ppt/deck.json"),
        ):
            src_p = SAMPLE_TOY_DIR / src_name
            if src_p.is_file():
                shutil.copy2(src_p, out_dir / dst_rel)
                copied_files.append(dst_rel)
        rel_src = QA_VALID_DIR / "relations.json"
        if rel_src.is_file():
            shutil.copy2(rel_src, out_dir / "specs" / "relations.json")
            copied_files.append("specs/relations.json")
        copied_files.extend(seed_sample_sql(out_dir / "sql" / "src", service, args.dmp_file))
    else:
        write_json(out_dir / "specs" / "dd.json", EMPTY_DD)
        write_json(out_dir / "specs" / "relations.json", EMPTY_RELATIONS)
        copied_files.extend(["specs/dd.json", "specs/relations.json"])

    cmd_entry = _format_runnable_self_cmd()
    payload = {
        "ok": True,
        "workspace": decode_fs_text(str(out_dir)),
        "title": title,
        "with_sample": bool(args.with_sample),
        "manifest": MANIFEST_NAME,
        "files_written": copied_files + created_notes,
        "next_commands": [
            f'python3 {cmd_entry} build --dir "{out_dir}" --encoding both',
            f'python3 {cmd_entry} check --dir "{out_dir}" --profile {"release" if args.with_sample else "draft"} --strict',
        ],
    }
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        mode = "sample-seeded" if args.with_sample else "clean scaffold"
        print(f"Initialized NWAFU DB practicum workspace ({mode}): {out_dir}")
        print(f"  Title: {args.title}")
        print(f"  Manifest: {MANIFEST_NAME}")
        print(f"  Files written: {len(payload['files_written'])}")
        print("Next:")
        for line in payload["next_commands"]:
            print(f"  {line}")
    return 0


# ---------------------------------------------------------------------------
# Subcommand: build
# ---------------------------------------------------------------------------
def _finish_build(
    args: argparse.Namespace,
    ws_dir: Path,
    *,
    build_id: str,
    encoding_mode: str,
    stages: list[dict[str, Any]],
    manifest_written: bool,
    overall: str,
    ok: bool,
    transaction_state: str | None = None,
) -> int:
    if args.json:
        payload: dict[str, Any] = {
            "ok": ok,
            "status": overall,
            "build_id": build_id,
            "workspace": str(ws_dir),
            "only": args.only,
            "encoding": encoding_mode,
            "build_manifest": BUILD_MANIFEST_NAME if manifest_written else None,
            "transaction_state": transaction_state,
            "stages": stages,
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        _print_dashboard("Practicum Build", ws_dir, stages, overall=overall)
        if transaction_state:
            print(f"Transaction: {transaction_state}")
    return 0 if ok else 1


def cmd_build(args: argparse.Namespace) -> int:
    ws_dir = Path(args.dir).expanduser().resolve()
    if not ws_dir.is_dir():
        return _emit_error(args, f"Workspace directory not found: {ws_dir}")

    cfg = load_course_config()
    try:
        manifest, _ = load_practicum_manifest_strict(ws_dir, config=cfg)
    except ValueError as exc:
        return _emit_error(args, str(exc))

    paths = manifest["paths"]
    encoding_mode = args.encoding
    build_id = new_build_id("build")
    selected = ("diagrams", "tables", "sql", "ppt", "typst", "deliverables") if args.only == "all" else (args.only,)

    try:
        lock = WorkspaceBuildLock(ws_dir, timeout=float(args.lock_timeout), build_id=build_id)
        lock.acquire()
    except WorkspaceLockError as exc:
        return _emit_error(args, str(exc), status="LOCKED")

    try:
        rec = recover_incomplete_transactions(
            ws_dir, deliverables_dir=paths["deliverables_dir"], manifest_path=ws_dir / BUILD_MANIFEST_NAME
        )
        if not rec.ok:
            return _emit_error(args, f"Transaction recovery blocked build: {rec.message}", status=rec.status.value)
        stages: list[dict[str, Any]] = []
        stage_map: dict[str, dict[str, Any]] = {}
        manifest_written = False
        tx_state: str | None = None
        sub_mode = resolve_submission_mode(manifest_data=manifest)
        sm_res = _load_prev_stage_manifest_strict(ws_dir)
        if sm_res.status is Status.CORRUPT:
            return _emit_error(args, f"Corrupt stage manifest: {sm_res.reason}", status=Status.CORRUPT.value)
        # P1-05 (T57/T58): Snapshot inputs right after acquiring lock; reject commit if mutated during build.
        before_snapshot = collect_src_hashes(ws_dir, paths, exclude_auto_synced=True)

        for name in selected:
            if name == "diagrams":
                st = build_diagrams(ws_dir, paths, strict=args.strict, stage_manifest=sm_res)
            elif name == "tables":
                st = build_tables(ws_dir, paths)
            elif name == "sql":
                st = build_sql(ws_dir, paths, manifest["oracle"], encoding=encoding_mode, strict=args.strict, force=args.force, stage_manifest=sm_res)
            elif name == "ppt":
                st = build_ppt(ws_dir, paths, ppt_cfg=manifest["ppt"], stage_manifest=sm_res, submission_mode=sub_mode)
            elif name == "typst":
                st = build_typst(ws_dir, paths, report_cfg=manifest["report"], ppt_cfg=manifest["ppt"], stage_manifest=sm_res)
            elif name == "deliverables":
                failed_prev = [
                    s["stage"]
                    for s in stages
                    if s["status"] not in (Status.PASS.value, Status.SKIPPED.value)
                ]
                if args.only == "all" and failed_prev:
                    tx_state = TransactionState.ABORTED.value
                    st = stage_result(
                        "deliverables",
                        Status.SKIPPED,
                        f"Preserved previous {paths['deliverables_dir']}/ because build stage(s) failed: {', '.join(failed_prev)}",
                        details={"preserved_previous": True, "failed_stages": failed_prev, "transaction_state": tx_state},
                    )
                else:
                    if args.only == "deliverables":
                        valid, preflight_err = validate_deliverables_preflight(ws_dir, paths, config=cfg)
                        if not valid and preflight_err is not None:
                            stages.append(preflight_err)
                            return _finish_build(
                                args, ws_dir, build_id=build_id, encoding_mode=encoding_mode,
                                stages=stages, manifest_written=False, overall=preflight_err["status"],
                                ok=False, transaction_state=TransactionState.ABORTED.value,
                            )

                    eff_sql_enc = encoding_mode if ("sql" in stage_map and stage_map["sql"]["status"] == Status.PASS.value) else None
                    commit = stage_deliverables(
                        ws_dir, paths, build_id=build_id,
                        prior_stages=stage_map if args.only == "all" else None,
                        encoding_mode=eff_sql_enc, dfd_required_levels=cfg.dfd_levels,
                        oracle_cfg=manifest["oracle"], report_cfg=manifest["report"], ppt_cfg=manifest["ppt"],
                    )
                    st = commit.stage
                    if commit.transaction_state is not None:
                        tx_state = commit.transaction_state.value
                    if st["status"] not in (Status.FAIL.value, Status.CONFLICT.value):
                        # P1-05 + P0-03: re-verify input snapshot and frozen output hashes before commit.
                        after_snapshot = collect_src_hashes(ws_dir, paths, exclude_auto_synced=True)
                        conflict_st = (
                            detect_snapshot_conflict_stage(before_snapshot, after_snapshot)
                            or detect_output_conflict_stage(ws_dir, commit.producer_frozen_hashes, phase="pre_commit")
                        )
                        if conflict_st is not None:
                            cleanup_commit_staging(commit, ws_dir)
                            tx_state = TransactionState.ABORTED.value
                            st = conflict_st
                        else:
                            st, manifest_written, tx_state = finalize_deliverables_commit(
                                commit, ws_dir, paths, manifest["oracle"],
                                build_id=build_id, encoding_mode=encoding_mode, only=args.only,
                                prior_stages_list=stages, config=cfg,
                            )
            else:
                continue
            if name != "deliverables" and st.get("status") == Status.PASS.value:
                _record_stage_manifest_from_result(ws_dir, paths, st, build_id, encoding_mode=encoding_mode if name == "sql" else None)
                sm_res = _load_prev_stage_manifest_strict(ws_dir)
            stages.append(st)
            stage_map[name] = st

        failed_stages = [s["stage"] for s in stages if s["status"] != Status.PASS.value and s["status"] != Status.SKIPPED.value]
        ok = not failed_stages
        if ok:
            overall = "PASS"
        elif len(stages) == 1:
            overall = stages[-1]["status"]
        else:
            overall = aggregate_status([coerce_status(s["status"]) for s in stages]).value

        if ok and args.only != "all" and args.only != "deliverables":
            after_snapshot = collect_src_hashes(ws_dir, paths, exclude_auto_synced=True)
            frozen_single = (stages[0].get("details") or {}).get("produced_hashes")
            conflict_st = (
                detect_snapshot_conflict_stage(before_snapshot, after_snapshot)
                or detect_output_conflict_stage(ws_dir, frozen_single, phase="pre_manifest_merge")
            )
            if conflict_st is not None:
                stages.append(conflict_st)
                failed_stages = [conflict_st["stage"]]
                ok = False
                overall = Status.CONFLICT.value
            else:
                merged = merge_stage_into_existing_manifest(
                    ws_dir,
                    paths,
                    manifest["oracle"],
                    build_id=build_id,
                    stage=stages[0],
                    encoding_mode=encoding_mode if args.only == "sql" else None,
                )
                manifest_written = merged is not None

        if ok:
            record_build_state(ws_dir, ok=True, build_id=build_id, only=args.only)
        else:
            err_note = next(
                (
                    r for r in ("OUTPUT_CHANGED_DURING_BUILD", "SOURCE_CHANGED_DURING_BUILD")
                    if any((s.get("details") or {}).get("reason") == r for s in stages)
                ),
                "",
            )
            record_build_state(ws_dir, ok=False, build_id=build_id, only=args.only, failed_stages=failed_stages, error=err_note)

        return _finish_build(
            args,
            ws_dir,
            build_id=build_id,
            encoding_mode=encoding_mode,
            stages=stages,
            manifest_written=manifest_written,
            overall=overall,
            ok=ok,
            transaction_state=tx_state,
        )
    finally:
        lock.release()


# ---------------------------------------------------------------------------
# Subcommand: check
# ---------------------------------------------------------------------------
def cmd_check(args: argparse.Namespace) -> int:
    ws_dir = Path(args.dir).expanduser().resolve()
    if not ws_dir.is_dir():
        return _emit_error(args, f"Workspace directory not found: {ws_dir}")

    cfg = load_course_config()
    try:
        manifest, manifest_res = load_practicum_manifest_strict(ws_dir, config=cfg)
    except ValueError as exc:
        return _emit_error(args, str(exc))

    profile = args.profile
    strict = bool(args.strict)
    submission_mode = resolve_submission_mode(
        cli_mode=getattr(args, "submission_mode", None),
        anonymous_flag=bool(getattr(args, "anonymous", False)),
        manifest_data=manifest,
    )
    anonymous = submission_mode == "anonymous"
    paths = manifest["paths"]

    qa_stage = check_qa(ws_dir, paths, strict=strict, profile=profile)
    oracle_stage = check_oracle(ws_dir, paths, strict=strict, profile=profile)
    ppt_stage = check_ppt(
        ws_dir, paths, manifest["ppt"], strict=strict, profile=profile,
        anonymous=anonymous, submission_mode=submission_mode,
        submission_info=manifest.get("submission"), config=cfg,
    )
    freshness_stage = check_freshness(ws_dir, paths, config=cfg)
    integrity_stage = check_artifact_integrity_stage(ws_dir, paths, profile=profile, strict=strict)

    stages = [qa_stage, oracle_stage, ppt_stage, freshness_stage, integrity_stage]
    if profile == "release":
        stages.append(
            check_release_completeness(
                ws_dir, paths, manifest_res, qa_stage,
                anonymous=anonymous, submission_mode=submission_mode,
                submission_info=manifest.get("submission"), config=cfg,
            )
        )

    overall, ok = compute_check_overall(stages, profile=profile, strict=strict)

    if args.json:
        print(
            json.dumps(
                {
                    "ok": ok,
                    "status": overall,
                    "profile": profile,
                    "submission_mode": submission_mode,
                    "workspace": str(ws_dir),
                    "strict": strict,
                    "stages": stages,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    else:
        _print_dashboard("Practicum Check", ws_dir, stages, overall=overall)

    return 0 if ok else 1


def build_parser() -> argparse.ArgumentParser:
    cfg = load_course_config()
    parser = argparse.ArgumentParser(
        description="Unified workspace bootstrapper & build/check orchestrator for nwafu-db-practicum."
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_init = sub.add_parser("init", help="Initialize a clean external student practicum workspace.")
    p_init.add_argument("--title", required=True, help="Practicum project title (课题名).")
    p_init.add_argument("--out", required=True, help="Target workspace directory (outside the skill repo).")
    p_init.add_argument("--with-sample", action="store_true", help="Copy unified 玩具进销存管理系统 sample.")
    p_init.add_argument("--force", action="store_true", help="Allow initializing into an existing non-empty directory.")
    p_init.add_argument("--service", default=None, help="Oracle service name placeholder (default from course.yaml).")
    p_init.add_argument("--dmp-file", default="practicum_backup.dmp", help="Oracle exp/imp .dmp filename placeholder.")
    p_init.add_argument(
        "--expected-minutes",
        type=float,
        default=None,
        help=f"Target defense talk length in minutes (default from course.yaml: {cfg.defense_minutes}).",
    )
    p_init.add_argument("--json", action="store_true", help="Emit machine-readable JSON output.")
    p_init.set_defaults(func=cmd_init)

    p_build = sub.add_parser("build", help="Detect authored specs and build all ready deliverables transactionally.")
    p_build.add_argument("--dir", required=True, help="Path to the student practicum workspace.")
    p_build.add_argument("--encoding", choices=("utf8", "utf8-bom", "gbk", "both"), default="both")
    p_build.add_argument(
        "--only",
        choices=("diagrams", "tables", "sql", "ppt", "typst", "deliverables", "all"),
        default="all",
    )
    p_build.add_argument("--lock-timeout", type=float, default=0.0, help="Seconds to wait for concurrent build lock (default: 0).")
    p_build.add_argument("--strict", action="store_true", help="Forward --strict to Edraw and Oracle packaging checks.")
    p_build.add_argument("--force", action="store_true", help="Forward --force to Oracle SQL packager.")
    p_build.add_argument("--json", action="store_true", help="Emit machine-readable JSON output.")
    p_build.set_defaults(func=cmd_build)

    p_check = sub.add_parser("check", help="Run QA, Oracle SQL, PPTX, freshness, integrity & release audits.")
    p_check.add_argument("--dir", required=True, help="Path to the student practicum workspace.")
    p_check.add_argument("--profile", choices=("draft", "release"), default="draft")
    p_check.add_argument("--strict", action="store_true", help="Treat warnings / medium findings / STALE as failures.")
    p_check.add_argument(
        "--submission-mode",
        choices=("sample", "identified", "anonymous"),
        default=None,
        help="Identity check mode: sample (allow labeled sample identity), identified (strict), anonymous (suppress identity checks).",
    )
    p_check.add_argument(
        "--anonymous",
        action="store_true",
        help="Allow anonymous submission (suppress unfilled student/teacher identity placeholder checks).",
    )
    p_check.add_argument("--json", action="store_true", help="Emit machine-readable JSON output.")
    p_check.set_defaults(func=cmd_check)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
