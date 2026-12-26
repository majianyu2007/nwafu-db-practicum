"""Modular check stages, independent artifact integrity gate, and overall aggregation."""

from __future__ import annotations

import json
import re
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from .builders import (
    BUILD_MANIFEST_NAME,
    MANIFEST_NAME,
    ORACLE_VAL_SCRIPT,
    PPT_AUDIT_SCRIPT,
    QA_SCRIPT,
    SQL_MANIFEST_NAME,
    collect_sql_src_hashes,
    collect_src_hashes,
    dfd_levels_complete,
    discover_asset_svg_mappings,
    discover_ppt_asset_png_mappings,
    find_typst_bin,
    inspect_dd_file,
    inspect_deck_file,
    inspect_facts_file,
    inspect_relations_file,
    is_ppt_png_stale,
    list_json_files,
    list_recursive_typ_files,
    list_top_typ_files,
    load_json_strict_file,
    pick_paper_pdf,
    pick_pptx_file,
    run_cmd,
    stage_result,
    trim_output,
)
from .course_config import CourseConfig, load_course_config
from .integrity import check_artifact_integrity
from .io_utils import read_text_utf8
from .lifecycle import (
    compute_course_config_sha256,
    discover_diagram_specs,
    discover_global_er_spec,
    extract_typst_deps,
)
from .manifest import load_manifest_strict, sha256_file
from .status import Status, aggregate_status, coerce_status
from .transaction import (
    TERMINAL_WAL_STATES,
    TRANSACTION_LOG_FILENAME,
    WalState,
    load_transaction_log,
)

VALID_SUBMISSION_MODES: tuple[str, ...] = ("sample", "identified", "anonymous")

UNFILLED_TEMPLATE_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("姓名 · 班级 / 学号", re.compile(r"姓名\s*[·•]\s*班级\s*/\s*学号")),
    ("教师姓名", re.compile(r"教师姓名")),
    ("模板变量 {{...}}", re.compile(r"\{\{\s*[^{}\n]{1,64}\s*\}\}")),
    ("占位学号 XXXXXXXX", re.compile(r"\b20\d{0,2}[Xx]{4,}\b|\b[Xx]{6,}\b")),
)

# Must stay aligned with scripts/ppt/audit_pptx_quality.py SAMPLE_IDENTITY_PATTERNS.
SAMPLE_IDENTITY_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("示例学生", re.compile(r"示例学生")),
    ("示例同学", re.compile(r"示例同学")),
    ("软工示例班", re.compile(r"软工示例班")),
    ("示例学号 2025000000", re.compile(r"(?<!\d)2025000000(?!\d)")),
    ("示例指导教师", re.compile(r"示例指导教师")),
    ("示例署名 王一明", re.compile(r"王一明")),
    ("示例署名 陈立峰", re.compile(r"陈立峰")),
    ("示例学号 2025010001", re.compile(r"(?<!\d)2025010001(?!\d)")),
)

IDENTITY_INFO_KEYS: tuple[str, ...] = ("student_name", "student_id", "class_name", "instructor")
REQUIRED_IDENTIFIED_KEYS: tuple[str, ...] = ("student_name", "student_id", "instructor")
SAMPLE_PLACEHOLDER_IDS: frozenset[str] = frozenset({"2025000000", "2025010001"})
ANON_STUDENT_ID_LABEL_RE = re.compile(r"学号\s*[:：]?\s*(\d{6,})")
ANON_PRESENTER_ID_RE = re.compile(r"(?:汇报人|答辩人|姓名|作者)\s*[:：]?\s*[^\n]{0,40}?(?<!\d)(\d{8,12})(?!\d)")
TYPST_LET_IDENTITY_RE = re.compile(
    r'^\s*#let\s+(author|student_name|student_id|class_name|instructor|advisor|teacher)\s*=\s*"([^"]*)"'
)
TYPST_BLANK_LABEL_RE = re.compile(
    r"^\s*(?:[-*+]\s*)?(?:[*_]+\s*)?(汇报人|答辩人|指导教师|姓名|学号|作者|班级)\s*[:：]\s*(.*?)\s*$"
)
INLINE_BLANK_IDENTITY_RE = re.compile(
    r"(汇报人|答辩人|指导教师|姓名|学号|作者)\s*[:：]\s*(?=(?:汇报人|答辩人|指导教师|姓名|学号|作者)\s*[:：]|$)"
)
IDENTITY_PUNCT_ONLY_RE = re.compile(r"[\s·•/／|｜\-—–_,，;；:：()（）\[\]【】\"'*_\\]+")


def resolve_submission_mode(
    cli_mode: str | None = None,
    anonymous_flag: bool = False,
    manifest_data: dict[str, Any] | None = None,
) -> str:
    """Resolve submission identity mode with strict precedence (P2-08 / T80).

    Priority:
      1. Explicit CLI ``--submission-mode``
      2. Explicit CLI ``--anonymous`` flag (maps to ``"anonymous"``)
      3. ``practicum.json["submission"]["mode"]``
      4. Legacy ``practicum.json["anonymous_submission"]`` (``True`` -> ``"anonymous"``)
      5. Default ``"identified"``
    """
    if cli_mode is not None:
        norm = str(cli_mode).strip().lower()
        if norm not in VALID_SUBMISSION_MODES:
            raise ValueError(
                f"Unsupported submission_mode {cli_mode!r}; expected one of {VALID_SUBMISSION_MODES}"
            )
        return norm
    if anonymous_flag:
        return "anonymous"
    data = manifest_data if isinstance(manifest_data, dict) else {}
    sub = data.get("submission")
    if isinstance(sub, dict):
        mode_val = sub.get("mode")
        if isinstance(mode_val, str) and mode_val.strip().lower() in VALID_SUBMISSION_MODES:
            return mode_val.strip().lower()
    if bool(data.get("anonymous_submission", False)):
        return "anonymous"
    return "identified"


def _scan_single_typ_file(
    ws_root: Path,
    typ_fp: Path,
    *,
    include_sample_identity: bool = False,
) -> list[str]:
    try:
        text = read_text_utf8(typ_fp, errors="replace")
    except OSError:
        return []
    rel = typ_fp.resolve().relative_to(ws_root).as_posix()
    patterns = (
        UNFILLED_TEMPLATE_PATTERNS + SAMPLE_IDENTITY_PATTERNS
        if include_sample_identity
        else UNFILLED_TEMPLATE_PATTERNS
    )
    hits: list[str] = []
    for lineno, line in enumerate(text.splitlines(), start=1):
        stripped = line.lstrip()
        if stripped.startswith("//"):
            continue
        for label, pat in patterns:
            m = pat.search(line)
            if m:
                hits.append(f"{rel}:{lineno}: unfilled template field '{label}' ({m.group(0)!r})")
    return hits


def _pick_report_entry_typ(ws_root: Path, paths: dict[str, str]) -> Path | None:
    report_dir = ws_root / paths["report_dir"]
    if not report_dir.is_dir():
        return None
    preferred = report_dir / "report.typ"
    if preferred.is_file():
        return preferred
    top_typs = [p for p in list_top_typ_files(report_dir) if not p.name.startswith("_")]
    paper_pdf = pick_paper_pdf(report_dir)
    if paper_pdf is not None:
        for cand in top_typs:
            if cand.stem == paper_pdf.stem:
                return cand
    if top_typs:
        return sorted(top_typs)[0]
    all_top = list_top_typ_files(report_dir)
    return sorted(all_top)[0] if all_top else None


def _collect_scoped_typ_files(ws_root: Path, paths: dict[str, str]) -> tuple[list[Path], set[Path]]:
    root = ws_root.resolve()
    tables_dir = root / paths["tables_dir"]
    diagrams_dir = root / paths["diagrams_dir"]
    deliv_dir = root / paths["deliverables_dir"]
    all_typs = list_recursive_typ_files(
        root / paths["report_dir"],
        exclude_dirs=(tables_dir, diagrams_dir, deliv_dir),
    )
    if not all_typs:
        return [], set()

    main_typ = _pick_report_entry_typ(root, paths)
    blocking_set: set[Path] = set()
    if main_typ is not None and main_typ.is_file():
        blocking_set.add(main_typ.resolve())
        deps_res = extract_typst_deps(root, main_typ)
        for dep_rel in deps_res.deps:
            dep_fp = (root / dep_rel).resolve()
            if dep_fp.suffix.lower() == ".typ" and dep_fp.is_file():
                blocking_set.add(dep_fp)
    else:
        blocking_set.update(p.resolve() for p in all_typs)
    return all_typs, blocking_set


def scan_typst_identity_leaks_scoped(
    ws_root: Path,
    paths: dict[str, str],
    submission_info: Mapping[str, Any] | None = None,
) -> tuple[list[str], list[str]]:
    """Detect identity leaks in scoped Typst paper files for ``anonymous + release`` (T94)."""
    root = ws_root.resolve()
    all_typs, blocking_set = _collect_scoped_typ_files(root, paths)
    if not all_typs:
        return [], []

    configured_vals: list[tuple[str, str]] = []
    if isinstance(submission_info, Mapping):
        for key in IDENTITY_INFO_KEYS:
            val = submission_info.get(key)
            if isinstance(val, str) and val.strip():
                configured_vals.append((key, val.strip()))

    blocking_hits: list[str] = []
    unrelated_info_hits: list[str] = []
    for typ_fp in all_typs:
        try:
            text = read_text_utf8(typ_fp, errors="replace")
        except OSError:
            continue
        rel = typ_fp.resolve().relative_to(root).as_posix()
        hits: list[str] = []
        for lineno, line in enumerate(text.splitlines(), start=1):
            stripped = line.lstrip()
            if stripped.startswith("//"):
                continue
            for key, val in configured_vals:
                if val in line:
                    hits.append(f"{rel}:{lineno}: ANONYMOUS_IDENTITY_LEAK ({key}={val!r})")
            for m in ANON_STUDENT_ID_LABEL_RE.finditer(line):
                sid = m.group(1)
                if sid not in SAMPLE_PLACEHOLDER_IDS:
                    hits.append(f"{rel}:{lineno}: ANONYMOUS_IDENTITY_LEAK (student_id={sid!r})")
            for m in ANON_PRESENTER_ID_RE.finditer(line):
                sid = m.group(1)
                if sid not in SAMPLE_PLACEHOLDER_IDS:
                    hits.append(f"{rel}:{lineno}: ANONYMOUS_IDENTITY_LEAK (presenter_id={sid!r})")
        if not hits:
            continue
        if typ_fp.resolve() in blocking_set:
            blocking_hits.extend(hits)
        else:
            unrelated_info_hits.extend(hits)
    return blocking_hits, unrelated_info_hits


def scan_typst_blank_identity_scoped(
    ws_root: Path,
    paths: dict[str, str],
    submission_info: Mapping[str, Any] | None = None,
) -> tuple[list[str], list[str]]:
    """Detect blank identity fields in scoped Typst files and ``submission`` for ``identified + release`` (T95)."""
    root = ws_root.resolve()
    all_typs, blocking_set = _collect_scoped_typ_files(root, paths)
    blocking_hits: list[str] = []
    unrelated_info_hits: list[str] = []

    if isinstance(submission_info, Mapping):
        for key in REQUIRED_IDENTIFIED_KEYS:
            val = submission_info.get(key)
            if isinstance(val, str) and not val.strip():
                blocking_hits.append(f"{MANIFEST_NAME}: BLANK_IDENTITY_FIELD (submission.{key} is empty)")

    for typ_fp in all_typs:
        try:
            text = read_text_utf8(typ_fp, errors="replace")
        except OSError:
            continue
        rel = typ_fp.resolve().relative_to(root).as_posix()
        hits: list[str] = []
        for lineno, line in enumerate(text.splitlines(), start=1):
            stripped = line.lstrip()
            if stripped.startswith("//"):
                continue
            m_let = TYPST_LET_IDENTITY_RE.match(line)
            if m_let:
                var_name, var_val = m_let.group(1), m_let.group(2)
                if not IDENTITY_PUNCT_ONLY_RE.sub("", var_val):
                    hits.append(f"{rel}:{lineno}: BLANK_IDENTITY_FIELD (#let {var_name} = {var_val!r})")
                continue
            m_lbl = TYPST_BLANK_LABEL_RE.match(line)
            if m_lbl:
                label_name, rest = m_lbl.group(1), m_lbl.group(2)
                cleaned_rest = re.sub(r"\\s*$", "", rest.strip())
                if not IDENTITY_PUNCT_ONLY_RE.sub("", cleaned_rest):
                    hits.append(f"{rel}:{lineno}: BLANK_IDENTITY_FIELD ({label_name} is blank)")
                    continue
            for m_in in INLINE_BLANK_IDENTITY_RE.finditer(line):
                lbl = m_in.group(1)
                if lbl == "学号" and "：" not in m_in.group(0) and ":" not in m_in.group(0):
                    continue
                # Avoid double-reporting lines already matched by TYPST_BLANK_LABEL_RE
                # Only trigger inline blank when preceded by text or followed by another label
                end_pos = m_in.end()
                if end_pos < len(line) or re.search(r"\S", line[: m_in.start()]):
                    hits.append(f"{rel}:{lineno}: BLANK_IDENTITY_FIELD ({lbl} is blank)")
        if not hits:
            continue
        if typ_fp.resolve() in blocking_set:
            blocking_hits.extend(hits)
        else:
            unrelated_info_hits.extend(hits)
    return blocking_hits, unrelated_info_hits


def scan_typst_unfilled_templates_scoped(
    ws_root: Path,
    paths: dict[str, str],
    *,
    include_sample_identity: bool = False,
) -> tuple[list[str], list[str]]:
    """Scan main paper ``.typ`` and its transitive ``extract_typst_deps`` closure (P2-07 / T79).

    Returns ``(blocking_hits, unrelated_info_hits)``. Unreferenced draft files (e.g.
    ``report/_unrelated.typ``) never block release.
    """
    root = ws_root.resolve()
    all_typs, blocking_set = _collect_scoped_typ_files(root, paths)
    if not all_typs:
        return [], []

    blocking_hits: list[str] = []
    unrelated_info_hits: list[str] = []
    for typ_fp in all_typs:
        hits = _scan_single_typ_file(root, typ_fp, include_sample_identity=include_sample_identity)
        if not hits:
            continue
        if typ_fp.resolve() in blocking_set:
            blocking_hits.extend(hits)
        else:
            unrelated_info_hits.extend(hits)
    return blocking_hits, unrelated_info_hits


def scan_typst_unfilled_templates(
    ws_root: Path,
    paths: dict[str, str],
    *,
    include_sample_identity: bool = False,
) -> list[str]:
    """Scan ``report/**/*.typ`` (excluding generated ``tables_dir``) for unfilled template placeholders."""
    root = ws_root.resolve()
    tables_dir = root / paths["tables_dir"]
    diagrams_dir = root / paths["diagrams_dir"]
    deliv_dir = root / paths["deliverables_dir"]
    typ_files = list_recursive_typ_files(
        root / paths["report_dir"],
        exclude_dirs=(tables_dir, diagrams_dir, deliv_dir),
    )
    hits: list[str] = []
    for typ_fp in typ_files:
        hits.extend(_scan_single_typ_file(root, typ_fp, include_sample_identity=include_sample_identity))
    return hits


def check_freshness(
    ws_dir: Path,
    paths: dict[str, str],
    *,
    config: CourseConfig | None = None,
) -> dict[str, Any]:
    """Compare workspace source SHA-256 hashes and ``course.yaml`` hash against ``build_manifest.json``."""
    ws_root = ws_dir.resolve()
    bm_path = ws_root / BUILD_MANIFEST_NAME
    sql_dist = ws_root / paths["sql_dist_dir"]
    sql_manifest_path = sql_dist / SQL_MANIFEST_NAME
    cur_src_hashes = collect_src_hashes(ws_root, paths)
    cur_sql_hashes = collect_sql_src_hashes(ws_root, paths)

    if not cur_src_hashes:
        return stage_result("freshness", Status.SKIPPED, "No source files present to verify build freshness")

    stale_reasons: list[str] = []
    bm_res = load_manifest_strict(bm_path)
    if bm_res.status is Status.CORRUPT:
        return stage_result(
            "freshness",
            Status.CORRUPT,
            f"Corrupt {BUILD_MANIFEST_NAME}",
            details=bm_res.to_dict(),
            output=bm_res.reason,
        )
    if bm_res.status is Status.MISSING:
        stale_assets_nomf: list[str] = []
        for src_svg, dst_asset in discover_asset_svg_mappings(ws_root, paths):
            if sha256_file(src_svg) != sha256_file(dst_asset):
                src_rel = src_svg.resolve().relative_to(ws_root).as_posix()
                dst_rel = dst_asset.resolve().relative_to(ws_root).as_posix()
                stale_assets_nomf.append(f"{dst_rel} != {src_rel}")
        stale_ppt_assets_nomf: list[str] = []
        for src_svg, dst_png in discover_ppt_asset_png_mappings(ws_root, paths):
            dst_rel = dst_png.resolve().relative_to(ws_root).as_posix()
            if is_ppt_png_stale(src_svg, dst_png, dst_rel, {}):
                src_rel = src_svg.resolve().relative_to(ws_root).as_posix()
                stale_ppt_assets_nomf.append(f"{dst_rel} older than {src_rel}")
        if stale_assets_nomf:
            stale_reasons.append(
                f"report/assets SVG(s) out of sync with diagrams/: {', '.join(stale_assets_nomf[:8])}"
                + (f" (+{len(stale_assets_nomf) - 8} more)" if len(stale_assets_nomf) > 8 else "")
            )
        if stale_ppt_assets_nomf:
            stale_reasons.append(
                f"ppt/assets PNG(s) older than diagrams/: {', '.join(stale_ppt_assets_nomf[:8])}"
                + (f" (+{len(stale_ppt_assets_nomf) - 8} more)" if len(stale_ppt_assets_nomf) > 8 else "")
            )
        if cur_sql_hashes and sql_dist.is_dir() and any(sql_dist.rglob("*.sql")):
            if sql_manifest_path.is_file():
                sres = load_json_strict_file(sql_manifest_path)
                if sres.status == "READY" and isinstance(sres.data, dict):
                    if (sres.data.get("src_hashes") or {}) != cur_sql_hashes:
                        stale_reasons.append("sql/src changed since sql_manifest.json was generated")
            else:
                stale_reasons.append(f"Missing {BUILD_MANIFEST_NAME} and {SQL_MANIFEST_NAME}")
        if stale_reasons:
            nomf_details: dict[str, Any] = {}
            if stale_assets_nomf:
                nomf_details["stale_assets"] = stale_assets_nomf
            if stale_ppt_assets_nomf:
                nomf_details["stale_ppt_assets"] = stale_ppt_assets_nomf
            return stage_result(
                "freshness",
                Status.STALE,
                "Build outputs are stale; re-run build",
                details=nomf_details or None,
                output="\n".join(stale_reasons),
            )
        return stage_result("freshness", Status.SKIPPED, f"No {BUILD_MANIFEST_NAME} yet (run build first)")

    bm_data = bm_res.data
    assert bm_data is not None
    rec_hashes = bm_data.get("src_hashes") or {}
    if not isinstance(rec_hashes, dict):
        return stage_result("freshness", Status.CORRUPT, f"{BUILD_MANIFEST_NAME} src_hashes must be an object")

    changed = sorted(k for k, v in cur_src_hashes.items() if k in rec_hashes and rec_hashes[k] != v)
    added = sorted(k for k in cur_src_hashes if k not in rec_hashes)
    removed = sorted(k for k in rec_hashes if k not in cur_src_hashes)

    # T43: detect course.yaml changes via recorded course_config_sha256
    course_config_changed = False
    rec_cfg_sha = bm_data.get("course_config_sha256")
    if isinstance(rec_cfg_sha, str) and rec_cfg_sha.strip():
        cur_cfg_sha = compute_course_config_sha256(config)
        if rec_cfg_sha.strip().lower() != cur_cfg_sha.lower():
            course_config_changed = True
            stale_reasons.append(
                f"course.yaml changed since build (recorded {rec_cfg_sha[:12]}..., current {cur_cfg_sha[:12]}...)"
            )

    if changed:
        stale_reasons.append(f"Modified since build: {', '.join(changed[:8])}")
    if added:
        stale_reasons.append(f"Added since build: {', '.join(added[:8])}")
    if removed:
        stale_reasons.append(f"Removed since build: {', '.join(removed[:8])}")

    if cur_sql_hashes and sql_manifest_path.is_file():
        sres = load_json_strict_file(sql_manifest_path)
        if sres.status == "READY" and isinstance(sres.data, dict):
            rec_sql = sres.data.get("src_hashes") or {}
            if isinstance(rec_sql, dict) and rec_sql != cur_sql_hashes:
                stale_reasons.append("sql/src hashes differ from sql/dist/sql_manifest.json")

    stale_assets: list[str] = []
    for src_svg, dst_asset in discover_asset_svg_mappings(ws_root, paths):
        if sha256_file(src_svg) != sha256_file(dst_asset):
            src_rel = src_svg.resolve().relative_to(ws_root).as_posix()
            dst_rel = dst_asset.resolve().relative_to(ws_root).as_posix()
            stale_assets.append(f"{dst_rel} != {src_rel}")
    if stale_assets:
        stale_reasons.append(
            f"report/assets SVG(s) out of sync with diagrams/: {', '.join(stale_assets[:8])}"
            + (f" (+{len(stale_assets) - 8} more)" if len(stale_assets) > 8 else "")
        )

    recorded_ppt_src: dict[str, str] = {}
    if isinstance(bm_data.get("dist_files"), list):
        for item in bm_data["dist_files"]:
            if isinstance(item, dict) and item.get("path") and item.get("source_svg_sha256"):
                recorded_ppt_src[str(item["path"])] = str(item["source_svg_sha256"])
    stale_ppt_assets: list[str] = []
    for src_svg, dst_png in discover_ppt_asset_png_mappings(ws_root, paths):
        dst_rel = dst_png.resolve().relative_to(ws_root).as_posix()
        if is_ppt_png_stale(src_svg, dst_png, dst_rel, recorded_ppt_src):
            src_rel = src_svg.resolve().relative_to(ws_root).as_posix()
            stale_ppt_assets.append(f"{dst_rel} out of sync with {src_rel}")
    if stale_ppt_assets:
        stale_reasons.append(
            f"ppt/assets PNG(s) out of sync with diagrams/: {', '.join(stale_ppt_assets[:8])}"
            + (f" (+{len(stale_ppt_assets) - 8} more)" if len(stale_ppt_assets) > 8 else "")
        )

    if stale_reasons:
        return stage_result(
            "freshness",
            Status.STALE,
            (
                f"Build artifacts are STALE ({len(changed)} modified, {len(added)} added, "
                f"{len(removed)} removed, {len(stale_assets)} stale asset SVG(s), "
                f"{len(stale_ppt_assets)} stale PPT PNG(s)"
                f"{', course.yaml changed' if course_config_changed else ''})"
            ),
            details={
                "modified": changed,
                "added": added,
                "removed": removed,
                "stale_assets": stale_assets,
                "stale_ppt_assets": stale_ppt_assets,
                "course_config_changed": course_config_changed,
            },
            output="\n".join(stale_reasons),
        )

    return stage_result(
        "freshness",
        Status.PASS,
        f"All {len(cur_src_hashes)} source file(s) match {BUILD_MANIFEST_NAME} (encoding={bm_data.get('encoding_mode')})",
        details={"encoding_mode": bm_data.get("encoding_mode"), "src_count": len(cur_src_hashes)},
    )


def check_artifact_integrity_stage(
    ws_dir: Path,
    paths: dict[str, str],
    *,
    profile: str,
    strict: bool,
) -> dict[str, Any]:
    """Independent integrity gate for ``build_manifest.json``, WAL, and deliverables (#04, T21-T23/T32/T112)."""
    ws_root = ws_dir.resolve()

    # T112: Under --strict or --profile release, any hanging/corrupt WAL must block PASS.
    if profile == "release" or strict:
        wal_status, wal_record, wal_reason = load_transaction_log(ws_root)
        if wal_status is Status.CORRUPT:
            msg = f"FAIL: INCOMPLETE-TRANSACTION-WAL (corrupt {TRANSACTION_LOG_FILENAME}): {wal_reason}"
            return stage_result(
                "artifact_integrity",
                Status.FAIL,
                msg,
                details={
                    "code": "INCOMPLETE-TRANSACTION-WAL",
                    "wal_status": wal_status.value,
                    "transaction_log": TRANSACTION_LOG_FILENAME,
                    "reason": wal_reason,
                },
                output=f"[FAIL] INCOMPLETE-TRANSACTION-WAL {TRANSACTION_LOG_FILENAME}: {wal_reason}",
            )
        if wal_status is Status.PASS and wal_record is not None:
            raw_state = str(wal_record.get("state") or "").strip().upper()
            try:
                wal_state = WalState(raw_state)
            except ValueError:
                wal_state = None
            if wal_state is None or wal_state not in TERMINAL_WAL_STATES:
                bid = wal_record.get("build_id")
                state_label = wal_state.value if wal_state is not None else raw_state
                msg = f"FAIL: INCOMPLETE-TRANSACTION-WAL (state={state_label}, build_id={bid})"
                return stage_result(
                    "artifact_integrity",
                    Status.FAIL,
                    msg,
                    details={
                        "code": "INCOMPLETE-TRANSACTION-WAL",
                        "wal_status": wal_status.value,
                        "wal_state": state_label,
                        "build_id": bid,
                        "transaction_log": TRANSACTION_LOG_FILENAME,
                    },
                    output=(
                        f"[FAIL] INCOMPLETE-TRANSACTION-WAL {TRANSACTION_LOG_FILENAME}: "
                        f"incomplete transaction state={state_label} build_id={bid}"
                    ),
                )

    bm_path = ws_root / BUILD_MANIFEST_NAME
    bm_res = load_manifest_strict(bm_path)

    if bm_res.status is Status.CORRUPT:
        return stage_result(
            "artifact_integrity",
            Status.CORRUPT,
            f"CORRUPT: {bm_res.reason}",
            details=bm_res.to_dict(),
            output="\n".join(bm_res.errors),
        )

    if bm_res.status is Status.MISSING:
        deliv_dir = ws_root / paths["deliverables_dir"]
        sql_dist = ws_root / paths["sql_dist_dir"]
        has_outputs = deliv_dir.exists() or (sql_dist.is_dir() and any(sql_dist.rglob("*.sql")))
        if profile == "release" or strict or has_outputs:
            # In draft --strict on a truly empty scaffold (no authored specs and no outputs),
            # keep graceful SKIPPED so empty scaffolds pass draft check.
            has_specs = bool(collect_src_hashes(ws_root, paths))
            if profile != "release" and not has_outputs and not has_specs:
                return stage_result(
                    "artifact_integrity",
                    Status.SKIPPED,
                    f"No {BUILD_MANIFEST_NAME} yet (empty draft workspace)",
                )
            return stage_result(
                "artifact_integrity",
                Status.MISSING,
                f"MISSING: {BUILD_MANIFEST_NAME} not found",
                details=bm_res.to_dict(),
                output=bm_res.reason,
            )
        return stage_result(
            "artifact_integrity",
            Status.SKIPPED,
            f"No {BUILD_MANIFEST_NAME} yet (run build first)",
        )

    report = check_artifact_integrity(
        ws_root,
        bm_res,
        deliverables_dir=paths["deliverables_dir"],
        profile=profile,
        sql_dist_dir=paths["sql_dist_dir"],
    )
    out_lines = [f"[{iss.status.value}] {iss.code} {iss.path}: {iss.message}" for iss in report.issues]
    return stage_result(
        "artifact_integrity",
        report.status,
        report.summary(),
        details=report.to_dict(),
        output=trim_output("\n".join(out_lines), max_lines=14),
    )


def check_qa(
    ws_dir: Path,
    paths: dict[str, str],
    *,
    strict: bool,
    profile: str,
) -> dict[str, Any]:
    if not QA_SCRIPT.is_file():
        return stage_result("qa", Status.SKIPPED, f"Tool missing: {QA_SCRIPT.name}")

    ws_root = ws_dir.resolve()
    diag_specs = discover_diagram_specs(ws_root, paths)
    dfd_dir = ws_root / paths["dfd_dir"]
    tfd_dir = ws_root / paths["tfd_dir"]
    er_dir = ws_root / paths["er_dir"]

    has_dfd_dir = bool(diag_specs.dfd.dir_singles or diag_specs.dfd.dir_bundles or diag_specs.dfd.invalid_dir_files)
    has_dfd_ext_bundle = diag_specs.dfd.uses_external_bundle
    dfd_bundle_ext = diag_specs.dfd.external_bundle

    has_tfd_dir = bool(diag_specs.tfd.dir_singles or diag_specs.tfd.dir_bundles or diag_specs.tfd.invalid_dir_files)
    has_tfd_ext_bundle = diag_specs.tfd.uses_external_bundle
    tfd_bundle_ext = diag_specs.tfd.external_bundle
    has_tfd = diag_specs.tfd.has_specs

    dd_path = ws_root / paths["dd_file"]
    dd_state, dd_res = inspect_dd_file(dd_path)
    rel_path = ws_root / paths["relations_file"]
    rel_state, rel_res = inspect_relations_file(rel_path)
    deck_path = ws_root / paths["ppt_deck_file"]
    deck_state, deck_res = inspect_deck_file(deck_path)
    facts_path = ws_root / paths["facts_file"]
    facts_state, facts_res = inspect_facts_file(facts_path)
    er_sel = discover_global_er_spec(ws_root, diag_specs.er)
    er_file = er_sel.path
    practicum_path = ws_root / MANIFEST_NAME

    pre_errors: list[str] = []
    if dd_state in ("EMPTY", "INVALID"):
        pre_errors.append(dd_res.format_error())
    if rel_state in ("EMPTY", "INVALID"):
        pre_errors.append(rel_res.format_error())
    if deck_state in ("EMPTY", "INVALID"):
        pre_errors.append(deck_res.format_error())
    if facts_state in ("EMPTY", "INVALID"):
        pre_errors.append(facts_res.format_error())
    for d in (dfd_dir, tfd_dir, er_dir):
        for jf in list_json_files(d):
            jres = load_json_strict_file(jf)
            if jres.status in ("EMPTY", "INVALID"):
                pre_errors.append(jres.format_error())
    for ms in diag_specs.all_mode_specs():
        if ms.uses_external_bundle and ms.external_bundle is not None:
            bres = load_json_strict_file(ms.external_bundle)
            if bres.status in ("EMPTY", "INVALID"):
                pre_errors.append(bres.format_error())

    if pre_errors:
        return stage_result(
            "qa",
            Status.FAIL,
            f"INVALID JSON detected in {len(pre_errors)} spec file(s)",
            details={"status_reason": "INVALID_JSON"},
            output="\n".join(pre_errors),
        )

    has_dd = dd_state == "READY"
    has_rel = rel_state == "READY"
    has_deck = deck_state == "READY"
    has_facts = facts_state == "READY"
    sql_src_dir = ws_root / paths["sql_src_dir"]
    sql_dist_dir = ws_root / paths["sql_dist_dir"]
    sql_dir_for_qa: Path | None = None
    if sql_src_dir.is_dir() and list(sql_src_dir.rglob("*.sql")):
        sql_dir_for_qa = sql_src_dir
    elif sql_dist_dir.is_dir() and list(sql_dist_dir.rglob("*.sql")):
        sql_dir_for_qa = sql_dist_dir

    if not any((has_dfd_dir, has_dfd_ext_bundle, has_tfd, has_dd, er_file, has_rel)):
        if profile == "release":
            return stage_result(
                "qa",
                Status.INCOMPLETE,
                "Release profile requires TFD, 3-layer DFD, DD, E-R, and relations specs (workspace is empty)",
            )
        return stage_result("qa", Status.SKIPPED, "No DFD/TFD/DD/ER/relations specs authored yet")

    cmd = [sys.executable, str(QA_SCRIPT), "--json", "--profile", profile, "--validate-schemas"]
    checked: list[str] = []
    if has_dfd_dir:
        cmd.extend(["--dfd-dir", str(dfd_dir)])
        checked.append("DFD")
    elif has_dfd_ext_bundle and dfd_bundle_ext is not None:
        cmd.extend(["--dfd", str(dfd_bundle_ext)])
        checked.append("DFD")
    if has_tfd_dir:
        cmd.extend(["--tfd-dir", str(tfd_dir)])
        checked.append("TFD")
    elif has_tfd_ext_bundle and tfd_bundle_ext is not None:
        cmd.extend(["--tfd", str(tfd_bundle_ext)])
        checked.append("TFD")
    if has_dd:
        cmd.extend(["--dd", str(dd_path)])
        checked.append("DD")
    if er_file:
        cmd.extend(["--er", str(er_file)])
        checked.append("ER")
    if has_rel:
        cmd.extend(["--relations", str(rel_path)])
        checked.append("REL")
    if sql_dir_for_qa is not None:
        cmd.extend(["--sql-dir", str(sql_dir_for_qa)])
        checked.append("SQL")
    if has_deck:
        cmd.extend(["--deck", str(deck_path)])
        checked.append("DECK")
    if has_facts:
        cmd.extend(["--facts", str(facts_path)])
        checked.append("FACTS")
    if practicum_path.is_file():
        cmd.extend(["--practicum", str(practicum_path)])
    if strict:
        cmd.append("--strict")

    proc = run_cmd(cmd)
    parsed = None
    try:
        parsed = json.loads(proc.stdout)
    except Exception:
        pass

    if isinstance(parsed, dict) and isinstance(parsed.get("counts"), dict):
        cnt = parsed["counts"]
        errs = int(cnt.get("errors", 0))
        warns = int(cnt.get("warnings", 0))
        qa_status = str(parsed.get("status") or ("PASS" if proc.returncode == 0 else "FAIL"))
        unknown_nf_rels = [
            r["name"]
            for r in (parsed.get("relations") or [])
            if isinstance(r, dict) and str(r.get("normal_form") or "").upper() == "UNKNOWN"
        ]
        if errs > 0 or (strict and warns > 0):
            status = Status.FAIL
        elif unknown_nf_rels:
            status = Status.UNKNOWN
        elif qa_status in ("INCOMPLETE", "UNKNOWN"):
            status = coerce_status(qa_status)
        else:
            status = Status.PASS if proc.returncode == 0 else Status.FAIL

        summary = f"Checked {'/'.join(checked)} [profile={profile}]: {errs} error(s), {warns} warning(s)"
        if unknown_nf_rels:
            summary += f"; UNKNOWN NF: {', '.join(unknown_nf_rels)}"
        detail_lines: list[str] = []
        if status is not Status.PASS:
            for iss in parsed.get("issues", []):
                if iss.get("severity") in ("error", "warning"):
                    detail_lines.append(f"{str(iss.get('severity')).upper()} {iss.get('code')}: {iss.get('message')}")
        return stage_result(
            "qa",
            status,
            summary,
            details={
                "checked": checked,
                "counts": cnt,
                "unknown_nf_relations": unknown_nf_rels,
                "dfd_levels": (parsed.get("dfd") or {}).get("levels_present", []),
                "cross": parsed.get("cross"),
            },
            output=trim_output("\n".join(detail_lines), max_lines=14),
        )

    return stage_result(
        "qa",
        Status.PASS if proc.returncode == 0 else Status.FAIL,
        f"check_artifacts.py exited {proc.returncode} ({'/'.join(checked)})",
        output=trim_output(proc.stderr or proc.stdout),
    )


def check_oracle(ws_dir: Path, paths: dict[str, str], *, strict: bool, profile: str) -> dict[str, Any]:
    if not ORACLE_VAL_SCRIPT.is_file():
        return stage_result("oracle", Status.SKIPPED, f"Tool missing: {ORACLE_VAL_SCRIPT.name}")

    ws_root = ws_dir.resolve()
    dist_dir = ws_root / paths["sql_dist_dir"]
    src_dir = ws_root / paths["sql_src_dir"]
    src_sql = sorted(src_dir.rglob("*.sql")) if src_dir.is_dir() else []
    dist_sql = sorted(dist_dir.rglob("*.sql")) if dist_dir.is_dir() else []

    if not src_sql and not dist_sql:
        if profile == "release":
            return stage_result("oracle", Status.INCOMPLETE, "No .sql files in sql/src/ or sql/dist/")
        return stage_result("oracle", Status.SKIPPED, "No .sql files in sql/dist/ or sql/src/")

    rel_path = ws_root / paths["relations_file"]
    rel_state, _ = inspect_relations_file(rel_path)

    def _run_val(target: Path) -> tuple[int, dict[str, Any] | None, str]:
        cmd = [sys.executable, str(ORACLE_VAL_SCRIPT), str(target), "--encoding", "auto", "--json"]
        if rel_state == "READY":
            cmd.extend(["--relations", str(rel_path)])
        if strict:
            cmd.append("--strict")
        proc = run_cmd(cmd)
        parsed = None
        try:
            parsed = json.loads(proc.stdout)
        except Exception:
            pass
        return proc.returncode, parsed, trim_output(proc.stderr or proc.stdout, max_lines=10)

    sub_reports: dict[str, Any] = {}
    detail_lines: list[str] = []
    any_fail = False
    is_stale = False
    total_errs = 0
    total_warns = 0

    for label, target, files in (
        (paths["sql_src_dir"], src_dir, src_sql),
        (paths["sql_dist_dir"], dist_dir, dist_sql),
    ):
        if not files:
            continue
        rc, parsed, raw_out = _run_val(target)
        if isinstance(parsed, dict) and isinstance(parsed.get("summary"), dict):
            s = parsed["summary"]
            errs = int(s.get("error_count", 0))
            warns = int(s.get("warning_count", 0))
            total_errs += errs
            total_warns += warns
            sub_reports[label] = {
                "files": len(files),
                "error_count": errs,
                "warning_count": warns,
                "encoding_mode": s.get("encoding_mode", "auto"),
            }
            if rc != 0:
                any_fail = True
                for iss in parsed.get("issues", []):
                    detail_lines.append(
                        f"[{label} {iss.get('severity')}] {iss.get('code')} {Path(str(iss.get('file', ''))).name}:{iss.get('line')} - {iss.get('message')}"
                    )
        else:
            if rc != 0:
                any_fail = True
                detail_lines.append(f"[{label}] validate_oracle_sql.py exited {rc}: {raw_out}")

    if src_sql:
        sql_manifest_path = dist_dir / SQL_MANIFEST_NAME
        cur_sql_hashes = collect_sql_src_hashes(ws_root, paths)
        if not dist_sql:
            is_stale = True
            detail_lines.append("sql/src/ has SQL files but sql/dist/ has not been packaged yet.")
        elif sql_manifest_path.is_file():
            mres = load_json_strict_file(sql_manifest_path)
            if mres.status == "READY" and isinstance(mres.data, dict):
                if (mres.data.get("src_hashes") or {}) != cur_sql_hashes:
                    is_stale = True
                    detail_lines.append("sql/src/ content changed since sql/dist/sql_manifest.json was built.")
            else:
                any_fail = True
                detail_lines.append(mres.format_error() or f"Invalid {SQL_MANIFEST_NAME}")
    elif dist_sql:
        # P1-03 / T36: sql/src/ is empty while historical generated sql/dist/ remains on disk.
        sql_manifest_path = dist_dir / SQL_MANIFEST_NAME
        if sql_manifest_path.is_file():
            mres = load_json_strict_file(sql_manifest_path)
            if mres.status == "READY" and isinstance(mres.data, dict):
                rec_src = mres.data.get("src_hashes") or {}
                if isinstance(rec_src, dict) and rec_src:
                    is_stale = True
                    detail_lines.append(
                        "sql/src/ is empty but sql/dist/ contains orphaned SQL generated from deleted source files."
                    )

    if any_fail:
        status = Status.FAIL
    elif is_stale:
        status = Status.STALE
    else:
        status = Status.PASS

    parts = [f"{k}={v['files']}f({v['error_count']}e/{v['warning_count']}w)" for k, v in sub_reports.items()]
    summary = f"Scanned {', '.join(parts)}: {total_errs} error(s), {total_warns} warning(s)"
    if is_stale and not any_fail:
        summary += " [STALE vs sql/src]"
    return stage_result(
        "oracle",
        status,
        summary,
        details={"sub_reports": sub_reports, "stale": is_stale, "error_count": total_errs, "warning_count": total_warns},
        output=trim_output("\n".join(detail_lines), max_lines=14),
    )


def check_ppt(
    ws_dir: Path,
    paths: dict[str, str],
    ppt_cfg: dict[str, Any],
    *,
    strict: bool,
    profile: str,
    anonymous: bool = False,
    submission_mode: str | None = None,
    submission_info: Mapping[str, Any] | None = None,
    config: CourseConfig | None = None,
) -> dict[str, Any]:
    if not PPT_AUDIT_SCRIPT.is_file():
        return stage_result("ppt", Status.SKIPPED, f"Tool missing: {PPT_AUDIT_SCRIPT.name}")

    ws_root = ws_dir.resolve()
    pptx_file = pick_pptx_file(ws_root / paths["ppt_dir"], ws_root / paths["ppt_out_file"])
    if pptx_file is None:
        if profile == "release":
            return stage_result("ppt", Status.INCOMPLETE, f"No built .pptx found under {paths['ppt_dir']}/")
        return stage_result("ppt", Status.SKIPPED, f"No built .pptx found under {paths['ppt_dir']}/")

    cfg = config if config is not None else load_course_config()
    eff_mode = resolve_submission_mode(cli_mode=submission_mode, anonymous_flag=anonymous)
    fail_on = "medium" if (strict or profile == "release") else "high"
    expected_minutes = str(ppt_cfg.get("expected_minutes", cfg.defense_minutes))
    cmd = [
        sys.executable,
        str(PPT_AUDIT_SCRIPT),
        str(pptx_file),
        "--expected-minutes",
        expected_minutes,
        "--profile",
        profile,
        "--fail-on",
        fail_on,
        "--submission-mode",
        eff_mode,
        "--json",
    ]
    if isinstance(submission_info, Mapping):
        cmd.extend(["--submission-json", json.dumps(dict(submission_info), ensure_ascii=False)])
    proc = run_cmd(cmd)
    parsed = None
    try:
        parsed = json.loads(proc.stdout)
    except Exception:
        pass

    if isinstance(parsed, dict) and isinstance(parsed.get("finding_counts"), dict):
        fc = parsed["finding_counts"]
        high = int(fc.get("high", 0))
        med = int(fc.get("medium", 0))
        low = int(fc.get("low", 0))
        est = parsed.get("estimated_speaking_minutes", 0)
        slides = parsed.get("slide_count", 0)
        status = Status.PASS if proc.returncode == 0 else Status.FAIL
        summary = (
            f"{pptx_file.relative_to(ws_root).as_posix()} ({slides} slides, ~{est} min): "
            f"high={high}, medium={med}, low={low} (fail-on={fail_on}, mode={eff_mode})"
        )
        detail_lines: list[str] = []
        if status is Status.FAIL:
            for f in parsed.get("findings", []):
                slide_lbl = f"s{f['slide']}" if f.get("slide") else "deck"
                detail_lines.append(f"[{str(f.get('severity')).upper()}] {slide_lbl} {f.get('code')}: {f.get('message')}")
        return stage_result(
            "ppt",
            status,
            summary,
            details={
                "file": pptx_file.relative_to(ws_root).as_posix(),
                "finding_counts": fc,
                "estimated_minutes": est,
                "submission_mode": eff_mode,
            },
            output=trim_output("\n".join(detail_lines), max_lines=12),
        )

    return stage_result(
        "ppt",
        Status.PASS if proc.returncode == 0 else Status.FAIL,
        f"audit_pptx_quality.py exited {proc.returncode}",
        output=trim_output(proc.stderr or proc.stdout),
    )


def check_release_completeness(
    ws_dir: Path,
    paths: dict[str, str],
    manifest_res: Any,
    qa_stage: dict[str, Any],
    *,
    anonymous: bool = False,
    submission_mode: str | None = None,
    submission_info: Mapping[str, Any] | None = None,
    config: CourseConfig | None = None,
) -> dict[str, Any]:
    """Verify full deliverable completeness, global E-R delivery, unfilled templates, and required tools."""
    ws_root = ws_dir.resolve()
    cfg = config if config is not None else load_course_config()
    eff_mode = resolve_submission_mode(cli_mode=submission_mode, anonymous_flag=anonymous)
    eff_sub_info: Mapping[str, Any] | None = submission_info
    if eff_sub_info is None and isinstance(getattr(manifest_res, "data", None), Mapping):
        raw_sub = manifest_res.data.get("submission")
        if isinstance(raw_sub, Mapping):
            eff_sub_info = raw_sub
    req_dfd = cfg.dfd_levels
    missing: list[str] = []
    unfilled_fields: list[str] = []
    identity_leaks: list[str] = []
    blank_identity_fields: list[str] = []
    unrelated_info: list[str] = []

    diag_specs = discover_diagram_specs(ws_root, paths)
    if manifest_res.status != "READY":
        missing.append(MANIFEST_NAME)
    if not diag_specs.tfd.has_specs:
        missing.append(f"{paths['tfd_dir']}/*.json (TFD)")
    dfd_levels = set((qa_stage.get("details") or {}).get("dfd_levels") or [])
    if not dfd_levels_complete(dfd_levels, required_levels=req_dfd):
        missing.append(f"complete {req_dfd}-layer DFD (present={sorted(dfd_levels)})")
    dd_state, _ = inspect_dd_file(ws_root / paths["dd_file"])
    if dd_state != "READY":
        missing.append(paths["dd_file"])
    global_er_sel = discover_global_er_spec(ws_root, diag_specs.er)
    if not diag_specs.er.has_specs or global_er_sel.path is None:
        missing.append(f"{paths['er_dir']}/*.json (global E-R)")
    rel_state, _ = inspect_relations_file(ws_root / paths["relations_file"])
    if rel_state != "READY":
        missing.append(paths["relations_file"])
    sql_src = ws_root / paths["sql_src_dir"]
    if not (sql_src.is_dir() and list(sql_src.rglob("*.sql"))):
        missing.append(f"{paths['sql_src_dir']}/*.sql")
    sql_dist = ws_root / paths["sql_dist_dir"]
    if not (sql_dist.is_dir() and list(sql_dist.rglob("*.sql"))):
        missing.append(f"{paths['sql_dist_dir']}/ (packaged SQL)")
    if not find_typst_bin():
        missing.append("typst CLI (required in release profile for course paper PDF)")
    if not pick_paper_pdf(ws_root / paths["report_dir"]):
        missing.append(f"{paths['report_dir']}/*.pdf (course paper PDF)")
    if not pick_pptx_file(ws_root / paths["ppt_dir"], ws_root / paths["ppt_out_file"]):
        missing.append(paths["ppt_out_file"])
    deliv_root = ws_root / paths["deliverables_dir"]
    if not deliv_root.is_dir() or not (deliv_root / "01-需求分析").is_dir():
        missing.append(f"{paths['deliverables_dir']}/ (run build)")
    # P1-04 / T52: global E-R deliverable must exist in release mode.
    global_er_deliv = deliv_root / "02-概念设计" / "全局E-R图.edx"
    if not global_er_deliv.is_file():
        missing.append(f"{paths['deliverables_dir']}/02-概念设计/全局E-R图.edx")

    # P2-07 / T79 + P2-08 / T80 + T94/T95: symmetric Typst identity checks across all 3 modes.
    if eff_mode == "anonymous":
        identity_leaks, unrelated_info = scan_typst_identity_leaks_scoped(
            ws_root, paths, submission_info=eff_sub_info
        )
    elif eff_mode == "identified":
        unfilled_fields, unrelated_info = scan_typst_unfilled_templates_scoped(
            ws_root, paths, include_sample_identity=True
        )
        blank_identity_fields, blank_info = scan_typst_blank_identity_scoped(
            ws_root, paths, submission_info=eff_sub_info
        )
        unrelated_info = unrelated_info + blank_info
    else:
        unfilled_fields, unrelated_info = scan_typst_unfilled_templates_scoped(
            ws_root, paths, include_sample_identity=False
        )

    info_details = {"unrelated_template_info": unrelated_info} if unrelated_info else {}
    if identity_leaks:
        out_lines = [f"- {m}" for m in missing] + [f"- ANONYMOUS_IDENTITY_LEAK: {h}" for h in identity_leaks]
        if unrelated_info:
            out_lines.extend(f"- INFO (unreferenced): {u}" for u in unrelated_info)
        return stage_result(
            "release",
            Status.FAIL,
            f"Release blocked (ANONYMOUS_IDENTITY_LEAK): {len(identity_leaks)} identity leak(s) in report/",
            details={
                "reason": "ANONYMOUS_IDENTITY_LEAK",
                "missing": missing,
                "unfilled_fields": [],
                "identity_leaks": identity_leaks,
                "anonymous": True,
                "submission_mode": eff_mode,
                **info_details,
            },
            output=trim_output("\n".join(out_lines), max_lines=20),
        )
    if blank_identity_fields or unfilled_fields:
        out_lines = [f"- {m}" for m in missing]
        out_lines.extend(f"- BLANK_IDENTITY_FIELD: {b}" for b in blank_identity_fields)
        out_lines.extend(f"- UNFILLED_TEMPLATE: {u}" for u in unfilled_fields)
        if unrelated_info:
            out_lines.extend(f"- INFO (unreferenced): {u}" for u in unrelated_info)
        reason_tag = "BLANK_IDENTITY_FIELD" if blank_identity_fields else "UNFILLED_TEMPLATE"
        parts_msg: list[str] = []
        if blank_identity_fields:
            parts_msg.append(f"{len(blank_identity_fields)} blank identity field(s)")
        if unfilled_fields:
            parts_msg.append(f"{len(unfilled_fields)} unfilled template field(s)")
        if missing:
            parts_msg.append(f"{len(missing)} missing item(s)")
        return stage_result(
            "release",
            Status.FAIL,
            f"Release blocked ({reason_tag}): {', '.join(parts_msg)} in report/",
            details={
                "reason": reason_tag,
                "missing": missing,
                "unfilled_fields": unfilled_fields,
                "blank_identity_fields": blank_identity_fields,
                "anonymous": False,
                "submission_mode": eff_mode,
                **info_details,
            },
            output=trim_output("\n".join(out_lines), max_lines=20),
        )
    if missing:
        return stage_result(
            "release",
            Status.INCOMPLETE,
            f"Release incomplete: {len(missing)} required item(s) or tool(s) missing",
            details={
                "missing": missing,
                "unfilled_fields": [],
                "anonymous": eff_mode == "anonymous",
                "submission_mode": eff_mode,
                **info_details,
            },
            output="\n".join(f"- {m}" for m in missing),
        )
    info_lines = [f"INFO (unreferenced): {u}" for u in unrelated_info]
    summary = f"All required release deliverables and tools are present (mode={eff_mode})"
    if unrelated_info:
        summary += f"; {len(unrelated_info)} info notice(s) in unreferenced draft file(s)"
    return stage_result(
        "release",
        Status.PASS,
        summary,
        details={
            "missing": [],
            "unfilled_fields": [],
            "anonymous": eff_mode == "anonymous",
            "submission_mode": eff_mode,
            "global_er": global_er_sel.rel_path,
            **info_details,
        },
        output=trim_output("\n".join(info_lines), max_lines=10),
    )


def compute_check_overall(
    stages: list[dict[str, Any]],
    *,
    profile: str,
    strict: bool,
) -> tuple[str, bool]:
    """Compute trustworthy ``(overall_status, ok)`` from check stage results.

    Guarantees:
    - Any non-PASS/non-SKIPPED ``artifact_integrity`` status strictly blocks ``PASS``.
    - In ``draft --strict``, ``STALE`` is surfaced explicitly instead of being masked by
      optional-tool ``INCOMPLETE`` (T01).
    - In ``release``, any non-PASS status (including ``SKIPPED``/``UNKNOWN``/``INCOMPLETE``)
      blocks ``PASS``.
    """
    status_by_stage = {str(s.get("stage") or ""): coerce_status(str(s.get("status") or "UNKNOWN")) for s in stages}
    statuses = list(status_by_stage.values())
    status_set = set(statuses)
    integrity_st = status_by_stage.get("artifact_integrity")

    # Hard rule (#04): non-PASS artifact_integrity must NEVER allow Overall: PASS.
    integrity_blocking = integrity_st is not None and integrity_st not in (Status.PASS, Status.SKIPPED)

    if profile == "release":
        if all(st is Status.PASS for st in statuses) and statuses:
            return Status.PASS.value, True
        agg = aggregate_status(statuses)
        if agg is Status.SKIPPED:
            return Status.INCOMPLETE.value, False
        return agg.value, False

    # Draft profile
    severe_hard = {Status.CORRUPT, Status.CONFLICT, Status.FAIL, Status.MISSING, Status.MODIFIED}
    present_severe = status_set & severe_hard
    if present_severe:
        return aggregate_status(present_severe).value, False

    if integrity_blocking:
        assert integrity_st is not None
        return integrity_st.value, False

    # T01: In draft --strict, surface STALE clearly rather than masking with INCOMPLETE.
    if strict and Status.STALE in status_set:
        return Status.STALE.value, False

    if Status.UNKNOWN in status_set:
        return Status.UNKNOWN.value, False

    if Status.INCOMPLETE in status_set:
        return Status.INCOMPLETE.value, False

    return Status.PASS.value, True
