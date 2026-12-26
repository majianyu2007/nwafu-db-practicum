#!/usr/bin/env python3
"""Cross-Artifact Practicum QA Validator for NWAFU Database Practicum.

Pure Python 3 stdlib CLI that checks consistency and official NWAFU rules across:
  1. 3-Layer DFD specs (directly reusing `scripts/edraw/` JSON format)
  2. 5-Table Data Dictionary (DI-n, DS-n, Fn, Pn.m leaf-only, Sn) <-> DFD
  3. Global E-R spec -> Relation Schemas (PK/FK, exact Armstrong closure X+,
     candidate keys, 2NF partial dependencies, 3NF transitive dependencies)

Usage:
  python3 scripts/qa/check_artifacts.py --dfd-dir <dir> --dd dd.json --er er_global.json --relations relations.json
  python3 scripts/qa/check_artifacts.py --dfd page0.json --dfd page1.json --json
  python3 scripts/qa/check_artifacts.py --relations relations.json --strict
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from dd_checker import DdSummary, check_dd
from dfd_checker import DfdSummary, Issue, check_dfd, collect_dfd_paths
from schema_checker import SchemaSummary, check_er_and_relations


def _check_tfd_paths(tfd_paths: list[Path]) -> tuple[int, list[Issue]]:
    """Validate TFD JSON specs for single-exit / dead-end decision diamonds (TFD-SINGLE-EXIT)."""
    issues: list[Issue] = []
    page_count = 0
    for path in tfd_paths:
        if not path.is_file():
            issues.append(Issue("error", "TFD-FILE-NOT-FOUND", f"TFD file not found: {path}"))
            continue
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            issues.append(Issue("error", "TFD-JSON-INVALID", f"Failed to parse {path}: {exc}"))
            continue
        specs = raw.get("pages") if isinstance(raw, dict) and isinstance(raw.get("pages"), list) else [raw]
        for idx, spec in enumerate(specs, start=1):
            if not isinstance(spec, dict):
                continue
            nodes = spec.get("nodes")
            flows = spec.get("flows")
            if not isinstance(nodes, list) or not isinstance(flows, list):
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
            try:
                raw = json.loads(p.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            if isinstance(raw, dict) and (
                ("roles" in raw and "nodes" in raw)
                or (isinstance(raw.get("pages"), list) and any(isinstance(pg, dict) and "roles" in pg and "nodes" in pg for pg in raw["pages"]))
            ):
                paths.append(p)
    for f in tfd_files:
        paths.append(Path(f).expanduser())
    return paths


def run_qa(
    *,
    dfd_files: list[str] | None = None,
    dfd_dirs: list[str] | None = None,
    tfd_files: list[str] | None = None,
    tfd_dirs: list[str] | None = None,
    dd_file: str | None = None,
    er_file: str | None = None,
    relations_file: str | None = None,
) -> dict[str, Any]:
    """Run requested QA checks and return a structured report dictionary."""
    all_issues: list[Issue] = []
    dfd_summary: DfdSummary | None = None
    dd_summary: DdSummary | None = None
    schema_summary: SchemaSummary | None = None
    tfd_pages = 0

    if dfd_files or dfd_dirs:
        exclude = {
            Path(p).expanduser().resolve()
            for p in (dd_file, er_file, relations_file)
            if p
        }
        paths, path_issues = collect_dfd_paths(
            dfd_files or [], dfd_dirs or [], exclude_paths=exclude
        )
        all_issues.extend(path_issues)
        dfd_summary = check_dfd(paths)
        all_issues.extend(dfd_summary.issues)

    if tfd_files or tfd_dirs:
        tfd_paths = _collect_tfd_paths(tfd_files or [], tfd_dirs or [])
        tfd_pages, tfd_issues = _check_tfd_paths(tfd_paths)
        all_issues.extend(tfd_issues)

    if dd_file:
        dd_summary = check_dd(Path(dd_file).expanduser(), dfd=dfd_summary)
        all_issues.extend(dd_summary.issues)

    if er_file or relations_file:
        er_p = Path(er_file).expanduser() if er_file else None
        rel_p = Path(relations_file).expanduser() if relations_file else None
        schema_summary = check_er_and_relations(er_p, rel_p)
        all_issues.extend(schema_summary.issues)

    errors = [i for i in all_issues if i.severity == "error"]
    warnings = [i for i in all_issues if i.severity == "warning"]
    infos = [i for i in all_issues if i.severity == "info"]

    report: dict[str, Any] = {
        "ok": len(errors) == 0,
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

    return report


def _format_human(report: dict[str, Any]) -> str:
    lines: list[str] = []
    if "dfd" in report:
        d = report["dfd"]
        lines.append(
            f"[DFD] pages={d['pages']} flows={d['flows']} stores={d['stores']} "
            f"parents={len(d['parent_processes'])} leaves={len(d['leaf_processes'])}"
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
            lines.append(f"  - {r['name']}: PK={r['primary_key']} CK=[{cks}] -> {r['normal_form']}")

    for iss in report["issues"]:
        sev = iss["severity"].upper()
        ctx = f" [{iss['context']}]" if iss.get("context") else ""
        lines.append(f"{sev} {iss['code']}{ctx}: {iss['message']}")

    cnt = report["counts"]
    status = "PASS" if report["ok"] else "FAIL"
    lines.append(
        f"Summary: {status} ({cnt['errors']} error(s), {cnt['warnings']} warning(s), {cnt['infos']} info)"
    )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Cross-Artifact Practicum QA Validator (DFD / Data Dictionary / E-R -> 3NF)."
    )
    parser.add_argument(
        "--dfd",
        action="extend",
        nargs="+",
        default=[],
        help="Path(s) to DFD JSON specs (single-page or multi-page). Repeatable and glob-friendly.",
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
    parser.add_argument(
        "--dd",
        default="",
        help="Path to the 5-table Data Dictionary JSON spec.",
    )
    parser.add_argument(
        "--er",
        default="",
        help="Path to the global E-R JSON spec (reuses scripts/edraw/ format).",
    )
    parser.add_argument(
        "--relations",
        default="",
        help="Path to the relation schemas & functional dependencies JSON spec.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Emit machine-readable JSON output.",
    )
    parser.add_argument(
        "--strict",
        action="store_true",
        help="Treat warnings as failures (exit code 2).",
    )
    args = parser.parse_args(argv)

    if not any([args.dfd, args.dfd_dir, args.tfd, args.tfd_dir, args.dd, args.er, args.relations]):
        parser.error("Specify at least one of --dfd, --dfd-dir, --tfd, --tfd-dir, --dd, --er, or --relations.")

    report = run_qa(
        dfd_files=args.dfd,
        dfd_dirs=args.dfd_dir,
        tfd_files=args.tfd,
        tfd_dirs=args.tfd_dir,
        dd_file=args.dd or None,
        er_file=args.er or None,
        relations_file=args.relations or None,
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
