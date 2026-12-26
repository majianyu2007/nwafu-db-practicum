#!/usr/bin/env python3
"""Cross-Artifact Practicum QA Validator for NWAFU Database Practicum.

Pure Python 3 stdlib CLI that checks consistency and official NWAFU rules across:
  1. 3-Layer DFD specs (directly reusing `scripts/edraw/` JSON format)
  2. 5-Table Data Dictionary (DI-n, DS-n, Fn, Pn.m leaf-only, Sn) <-> DFD
  3. Global E-R spec -> Relation Schemas (PK/FK, exact Armstrong closure X+,
     budgeted candidate keys, 2NF/3NF verification with INCONCLUSIVE safeguards)
  4. Formal JSON Schema checks (Draft 2020-12 subset via `schemas/*.schema.json`)
  5. Cross-artifact SSOT consistency (topic/title, ER->relation->SQL, columns/NOT NULL,
     claimed object counts & names vs SQL)

Usage:
  python3 scripts/qa/check_artifacts.py --dfd-dir <dir> --dd dd.json --er er_global.json --relations relations.json
  python3 scripts/qa/check_artifacts.py --dfd dfd_bundle.json --profile release --strict
  python3 scripts/qa/check_artifacts.py --er er_global.json --relations relations.json --sql-dir sql/src --deck ppt/deck.json
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
SCRIPTS_DIR = SCRIPT_DIR.parent
for _p in (str(SCRIPT_DIR), str(SCRIPTS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from core.course_config import load_course_config
from core.io_utils import ensure_utf8_stdio
from cross_checker import CrossSummary, check_cross_consistency
from dd_checker import DdSummary, check_dd
from dfd_checker import DfdSummary, Issue, check_dfd, collect_dfd_paths
from json_schema import load_json_strict, validate_against_schema
from schema_checker import SchemaSummary, check_er_and_relations


def _check_tfd_paths(tfd_paths: list[Path]) -> tuple[int, list[Issue]]:
    """Validate TFD JSON specs for single-exit / dead-end decision diamonds (TFD-SINGLE-EXIT)."""
    issues: list[Issue] = []
    page_count = 0
    for path in tfd_paths:
        res = load_json_strict(path)
        if res.status == "MISSING":
            issues.append(Issue("error", "TFD-FILE-NOT-FOUND", res.format_error()))
            continue
        if res.status in ("EMPTY", "INVALID"):
            issues.append(Issue("error", "TFD-JSON-INVALID", res.format_error()))
            continue
        raw = res.data
        if isinstance(raw, dict) and "pages" in raw:
            pages = raw.get("pages")
            if not isinstance(pages, list) or len(pages) == 0:
                issues.append(
                    Issue(
                        "error",
                        "TFD-JSON-INVALID",
                        f"{path.name}: 'pages' must be a non-empty array of TFD page specs",
                        path.name,
                    )
                )
                continue
            specs = pages
        else:
            specs = [raw]
        for idx, spec in enumerate(specs, start=1):
            if not isinstance(spec, dict):
                issues.append(
                    Issue(
                        "error",
                        "TFD-JSON-INVALID",
                        f"{path.name}#p{idx}: TFD page entry must be a JSON object",
                        f"{path.name}#p{idx}",
                    )
                )
                continue
            nodes = spec.get("nodes")
            flows = spec.get("flows")
            if not isinstance(nodes, list) or not isinstance(flows, list):
                if isinstance(raw, dict) and "pages" in raw:
                    issues.append(
                        Issue(
                            "error",
                            "TFD-JSON-INVALID",
                            f"{path.name}#p{idx}: TFD page must contain 'nodes' and 'flows' arrays",
                            f"{path.name}#p{idx}",
                        )
                    )
                continue
            page_count += 1
            page_label = str(spec.get("page_name") or spec.get("title") or f"{path.name}#p{idx}").strip()
            outgoing: dict[str, list[dict[str, Any]]] = {}
            for fl in flows:
                if isinstance(fl, dict):
                    src = str(fl.get("from", "")).strip()
                    if src:
                        outgoing.setdefault(src, []).append(fl)
            for node in nodes:
                if not isinstance(node, dict):
                    continue
                if str(node.get("type", "")).strip().lower() != "decision":
                    continue
                nid = str(node.get("id", "")).strip()
                nname = str(node.get("name", "")).strip()
                exits = outgoing.get(nid, [])
                if len(exits) < 2:
                    label = f"{nid} ({nname})" if nname else nid
                    issues.append(
                        Issue(
                            "error",
                            "TFD-SINGLE-EXIT",
                            f"Decision diamond '{label}' has only {len(exits)} outgoing branch(es); expected >= 2 (e.g. 是/通过 and 否/驳回)",
                            f"{page_label}:{nid}",
                        )
                    )
    return page_count, issues


def _collect_tfd_paths(tfd_files: list[str], tfd_dirs: list[str]) -> list[Path]:
    paths: list[Path] = []
    for d in tfd_dirs:
        dp = Path(d).expanduser()
        if not dp.is_dir():
            paths.append(dp)  # let _check_tfd_paths report TFD-FILE-NOT-FOUND
            continue
        for p in sorted(dp.glob("*.json")):
            if not p.is_file():
                continue
            res = load_json_strict(p)
            if res.status != "READY":
                paths.append(p)
                continue
            raw = res.data
            if isinstance(raw, dict) and (
                ("roles" in raw and "nodes" in raw)
                or (isinstance(raw.get("pages"), list) and any(isinstance(pg, dict) and "roles" in pg and "nodes" in pg for pg in raw["pages"]))
            ):
                paths.append(p)
    for f in tfd_files:
        paths.append(Path(f).expanduser())
    return paths


def _run_schema_checks(items: list[tuple[Path, str]]) -> tuple[int, list[Issue]]:
    """Validate existing readable JSON files against their formal JSON Schemas."""
    issues: list[Issue] = []
    checked = 0
    for path, schema_name in items:
        res = load_json_strict(path)
        if res.status != "READY":
            continue  # Specific loaders already emit MISSING/EMPTY/INVALID with lineno/colno
        checked += 1
        diags = validate_against_schema(res.data, schema_name)
        for d in diags:
            issues.append(
                Issue(
                    d.severity,
                    d.code,
                    f"{path.name} ({d.schema}) {d.path}: {d.message}",
                    path.name,
                )
            )
    return checked, issues


def run_qa(
    *,
    dfd_files: list[str] | None = None,
    dfd_dirs: list[str] | None = None,
    tfd_files: list[str] | None = None,
    tfd_dirs: list[str] | None = None,
    dd_file: str | None = None,
    er_file: str | None = None,
    relations_file: str | None = None,
    sql_dir: str | None = None,
    deck_file: str | None = None,
    practicum_file: str | None = None,
    facts_file: str | None = None,
    profile: str = "draft",
    validate_schemas: bool = False,
    course_config: str | Path | None = None,
) -> dict[str, Any]:
    """Run requested QA checks and return a structured report dictionary."""
    cfg = load_course_config(course_config)
    all_issues: list[Issue] = []
    dfd_summary: DfdSummary | None = None
    dd_summary: DdSummary | None = None
    schema_summary: SchemaSummary | None = None
    cross_summary: CrossSummary | None = None
    tfd_pages = 0
    schema_items: list[tuple[Path, str]] = []

    if dfd_files or dfd_dirs:
        exclude = {
            Path(p).expanduser().resolve()
            for p in (dd_file, er_file, relations_file, deck_file, practicum_file, facts_file)
            if p
        }
        paths, path_issues = collect_dfd_paths(
            dfd_files or [], dfd_dirs or [], exclude_paths=exclude
        )
        all_issues.extend(path_issues)
        dfd_summary = check_dfd(paths, profile=profile, min_levels=cfg.dfd_levels)
        all_issues.extend(dfd_summary.issues)
        if validate_schemas:
            schema_items.extend((p, "dfd") for p in paths)

    if tfd_files or tfd_dirs:
        tfd_paths = _collect_tfd_paths(tfd_files or [], tfd_dirs or [])
        tfd_pages, tfd_issues = _check_tfd_paths(tfd_paths)
        all_issues.extend(tfd_issues)
        if validate_schemas:
            schema_items.extend((p, "tfd") for p in tfd_paths)

    if dd_file:
        dd_p = Path(dd_file).expanduser()
        dd_summary = check_dd(dd_p, dfd=dfd_summary)
        all_issues.extend(dd_summary.issues)
        if validate_schemas:
            schema_items.append((dd_p, "dd"))

    if er_file or relations_file:
        er_p = Path(er_file).expanduser() if er_file else None
        rel_p = Path(relations_file).expanduser() if relations_file else None
        sql_schema_p: Path | None = None
        if sql_dir:
            sd = Path(sql_dir).expanduser()
            if sd.is_dir():
                for cand in (sd / "01_schema.sql", sd / "UTF8" / "01_schema.sql"):
                    if cand.is_file():
                        sql_schema_p = cand
                        break
        schema_summary = check_er_and_relations(
            er_p,
            rel_p,
            sql_schema_path=sql_schema_p,
            target_normal_form=cfg.normal_form,
        )
        all_issues.extend(schema_summary.issues)
        if validate_schemas:
            if er_p is not None:
                schema_items.append((er_p, "er"))
            if rel_p is not None:
                schema_items.append((rel_p, "relations"))

    if any((sql_dir, deck_file, practicum_file, facts_file)):
        cross_summary = check_cross_consistency(
            practicum_path=Path(practicum_file).expanduser() if practicum_file else None,
            dfd=dfd_summary,
            dd_path=Path(dd_file).expanduser() if dd_file else None,
            er_path=Path(er_file).expanduser() if er_file else None,
            relations_path=Path(relations_file).expanduser() if relations_file else None,
            sql_dir=Path(sql_dir).expanduser() if sql_dir else None,
            deck_path=Path(deck_file).expanduser() if deck_file else None,
            facts_path=Path(facts_file).expanduser() if facts_file else None,
        )
        # Deduplicate ER/REL JSON parse issues if already emitted by schema_checker
        seen_keys = {(i.severity, i.code, i.message) for i in all_issues}
        for iss in cross_summary.issues:
            k = (iss.severity, iss.code, iss.message)
            if k not in seen_keys:
                all_issues.append(iss)
                seen_keys.add(k)
        if validate_schemas:
            if deck_file:
                schema_items.append((Path(deck_file).expanduser(), "deck"))
            if practicum_file:
                schema_items.append((Path(practicum_file).expanduser(), "practicum"))
            if facts_file:
                schema_items.append((Path(facts_file).expanduser(), "project-facts"))

    schema_checked = 0
    if validate_schemas and schema_items:
        schema_checked, sch_issues = _run_schema_checks(schema_items)
        all_issues.extend(sch_issues)

    errors = [i for i in all_issues if i.severity == "error"]
    warnings = [i for i in all_issues if i.severity == "warning"]
    infos = [i for i in all_issues if i.severity == "info"]

    status = "FAIL" if errors else "PASS"
    if not errors and cross_summary is not None:
        cross_st = cross_summary.overall_status()
        if cross_st in ("INCOMPLETE", "UNKNOWN"):
            status = cross_st

    report: dict[str, Any] = {
        "ok": len(errors) == 0,
        "status": status,
        "profile": profile,
        "course_config": {
            "dfd_levels": cfg.dfd_levels,
            "normal_form": cfg.normal_form,
        },
        "counts": {
            "errors": len(errors),
            "warnings": len(warnings),
            "infos": len(infos),
        },
        "issues": [i.to_dict() for i in all_issues],
    }

    if dfd_summary is not None:
        report["dfd"] = {
            "pages": len(dfd_summary.pages),
            "levels_present": dfd_summary.levels_present,
            "flows": len(dfd_summary.flows),
            "stores": len(dfd_summary.stores),
            "leaf_processes": sorted(dfd_summary.leaf_processes.keys()),
            "parent_processes": sorted(dfd_summary.parent_processes),
        }
    if tfd_files or tfd_dirs:
        report["tfd"] = {"pages": tfd_pages}
    if dd_summary is not None:
        report["dd"] = {"counts": dd_summary.counts}
    if schema_summary is not None:
        report["relations"] = [r.to_dict() for r in schema_summary.relation_reports]
    if cross_summary is not None:
        report["cross"] = cross_summary.to_dict()
    if validate_schemas:
        report["schema_validation"] = {"checked_files": schema_checked}

    return report


def _format_human(report: dict[str, Any]) -> str:
    lines: list[str] = []
    if "dfd" in report:
        d = report["dfd"]
        lvls = ",".join(f"L{lv}" for lv in d.get("levels_present", [])) or "none"
        lines.append(
            f"[DFD] pages={d['pages']} flows={d['flows']} stores={d['stores']} "
            f"parents={len(d['parent_processes'])} leaves={len(d['leaf_processes'])} "
            f"profile={report.get('profile', 'draft')} levels=[{lvls}]"
        )
    if "tfd" in report:
        lines.append(f"[TFD] pages={report['tfd']['pages']}")
    if "dd" in report:
        c = report["dd"]["counts"]
        lines.append(
            f"[DD]  DI={c.get('data_items', 0)} DS={c.get('data_structures', 0)} "
            f"F={c.get('data_flows', 0)} P(leaf)={c.get('processes', 0)} S={c.get('data_stores', 0)}"
        )
    if "relations" in report:
        lines.append(f"[REL] checked {len(report['relations'])} relation(s):")
        for r in report["relations"]:
            cks = ", ".join("{" + ",".join(ck) + "}" for ck in r["candidate_keys"]) or "—"
            suffix = "" if r.get("candidate_keys_exhaustive", True) else " (CK inconclusive)"
            lines.append(f"  - {r['name']}: PK={r['primary_key']} CK=[{cks}] -> {r['normal_form']}{suffix}")
    if "cross" in report:
        cr = report["cross"]
        lines.append(f"[XCHECK] overall={cr['status']}")
        for cname, cinfo in cr["checks"].items():
            reason = f" ({cinfo['reason']})" if cinfo.get("reason") else ""
            lines.append(f"  - {cname}: {cinfo['status']}{reason}")

    for iss in report["issues"]:
        sev = iss["severity"].upper()
        ctx = f" [{iss['context']}]" if iss.get("context") else ""
        lines.append(f"{sev} {iss['code']}{ctx}: {iss['message']}")

    cnt = report["counts"]
    lines.append(
        f"Summary: {report.get('status', 'PASS' if report['ok'] else 'FAIL')} "
        f"({cnt['errors']} error(s), {cnt['warnings']} warning(s), {cnt['infos']} info)"
    )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ensure_utf8_stdio()
    parser = argparse.ArgumentParser(
        description="Cross-Artifact Practicum QA Validator (DFD / DD / E-R -> 3NF / Cross-SSOT)."
    )
    parser.add_argument(
        "--dfd",
        action="extend",
        nargs="+",
        default=[],
        help="Path(s) to DFD JSON specs (single-page or multi-page bundle). Repeatable.",
    )
    parser.add_argument(
        "--dfd-dir",
        action="extend",
        nargs="+",
        default=[],
        help="Directory(ies) containing DFD JSON spec files (*.json). Repeatable.",
    )
    parser.add_argument(
        "--tfd",
        action="extend",
        nargs="+",
        default=[],
        help="Path(s) to TFD JSON specs (single-page or multi-page). Repeatable.",
    )
    parser.add_argument(
        "--tfd-dir",
        action="extend",
        nargs="+",
        default=[],
        help="Directory(ies) containing TFD JSON spec files (*.json). Repeatable.",
    )
    parser.add_argument("--dd", default="", help="Path to the 5-table Data Dictionary JSON spec.")
    parser.add_argument("--er", default="", help="Path to the global E-R JSON spec.")
    parser.add_argument("--relations", default="", help="Path to the relation schemas & FDs JSON spec.")
    parser.add_argument("--sql-dir", default="", help="Path to Oracle 19c SQL directory (src or dist).")
    parser.add_argument("--deck", default="", help="Path to defense PPT deck.json.")
    parser.add_argument("--practicum", default="", help="Path to workspace practicum.json manifest.")
    parser.add_argument("--facts", default="", help="Path to authoritative specs/project_facts.json.")
    parser.add_argument(
        "--course-config",
        default=None,
        help="Optional path to course.yaml override (overrides NWAFU_COURSE_CONFIG env var).",
    )
    parser.add_argument(
        "--profile",
        choices=("draft", "release"),
        default="draft",
        help="Validation profile: 'draft' (default, compatible) or 'release' (requires full DFD depth from config/course.yaml).",
    )
    parser.add_argument(
        "--validate-schemas",
        action="store_true",
        help="Also validate input JSON files against formal schemas/*.schema.json contracts.",
    )
    parser.add_argument("--json", action="store_true", help="Emit machine-readable JSON output.")
    parser.add_argument("--strict", action="store_true", help="Treat warnings as failures (exit code 2).")
    args = parser.parse_args(argv)

    if not any([
        args.dfd, args.dfd_dir, args.tfd, args.tfd_dir, args.dd, args.er,
        args.relations, args.sql_dir, args.deck, args.practicum, args.facts,
    ]):
        parser.error("Specify at least one artifact flag to validate.")

    report = run_qa(
        dfd_files=args.dfd,
        dfd_dirs=args.dfd_dir,
        tfd_files=args.tfd,
        tfd_dirs=args.tfd_dir,
        dd_file=args.dd or None,
        er_file=args.er or None,
        relations_file=args.relations or None,
        sql_dir=args.sql_dir or None,
        deck_file=args.deck or None,
        practicum_file=args.practicum or None,
        facts_file=args.facts or None,
        profile=args.profile,
        validate_schemas=args.validate_schemas,
        course_config=args.course_config,
    )

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(_format_human(report))

    if report["counts"]["errors"] > 0:
        return 1
    if args.strict and report["counts"]["warnings"] > 0:
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
