#!/usr/bin/env python3
"""Zero-dependency CLI generator for native EdrawMax 7.0 (.edx) + SVG previews.

Supports:
  - --mode dfd : 3-layer top-down Data Flow Diagrams (E/P/S/F + dashed boundary + 4-redline checks)
  - --mode er  : Chen E-R Diagrams (local E-R with underlined PKs & global E-R skeletons)
  - --mode tfd : Business Flowcharts / TFD (swimlanes or circle actors, standalone action boxes,
                 wavy documents, ledgers, cards, decision branches)
  - Single-page specs or multi-page specs ({"pages": [...]}) -> 1 multi-tab .edx + per-page .svg

Usage:
  python3 scripts/edraw/generate_edraw.py --mode dfd --spec spec.json --out-edx out.edx --out-svg out.svg
  python3 scripts/edraw/generate_edraw.py --mode er  --spec spec.json --out-edx out.edx --out-svg out.svg
  python3 scripts/edraw/generate_edraw.py --mode tfd --spec spec.json --out-edx out.edx --out-svg out.svg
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

from edx_writer import write_edx
from layout_dfd import build_dfd_page
from layout_er import build_er_page, format_er_attributes_text
from layout_tfd import build_tfd_page
from model import DiagramPage
from svg_writer import write_svg


def _build_page(
    mode: str,
    page_spec: dict[str, Any],
    page_idx: int,
    *,
    dup_stores: bool = True,
) -> DiagramPage:
    effective_mode = str(page_spec.get("mode", mode)).strip().lower()
    id_start = 1000 + page_idx * 1000
    if effective_mode == "dfd":
        return build_dfd_page(page_spec, id_start=id_start, dup_stores=dup_stores)
    if effective_mode == "er":
        return build_er_page(page_spec, id_start=id_start)
    if effective_mode == "tfd":
        return build_tfd_page(page_spec, id_start=id_start)
    raise ValueError(f"Unsupported mode '{effective_mode}'. Use 'dfd', 'er', or 'tfd'.")


def main(argv: list[str] | None = None) -> int:
    for _stream in (sys.stdout, sys.stderr):
        if hasattr(_stream, "reconfigure"):
            try:
                _stream.reconfigure(encoding="utf-8", errors="replace")
            except (AttributeError, OSError, ValueError):
                pass
    parser = argparse.ArgumentParser(
        description="Generate native EdrawMax 7.0 (.edx) editable diagrams and SVG previews."
    )
    parser.add_argument(
        "--mode",
        choices=("dfd", "er", "tfd"),
        required=True,
        help="Diagram mode: 'dfd' (Data Flow Diagram), 'er' (Chen E-R Diagram), or 'tfd' (Business Flowchart / TFD).",
    )
    parser.add_argument(
        "--spec",
        required=True,
        help="Path to JSON specification file.",
    )
    parser.add_argument(
        "--out-edx",
        default="",
        help="Output path for native Edraw 7.0 .edx file (note: Edraw 7.0 uses .edx, not .eddx).",
    )
    parser.add_argument(
        "--out-svg",
        default="",
        help="Output path for SVG preview (for multi-page specs, writes <stem>_p1.svg, <stem>_p2.svg, ...).",
    )
    parser.add_argument(
        "--out-attrs",
        default="",
        help="(ER mode) Export textbook P226-227 under-figure entity/relationship attribute list (.md or .typ).",
    )
    parser.add_argument(
        "--strict",
        action="store_true",
        help="Fail with exit code 2 if any validation errors or warnings are detected.",
    )
    parser.add_argument(
        "--validate-only",
        action="store_true",
        help="Validate spec and print diagnostics without writing output files.",
    )
    parser.add_argument(
        "--no-dup-stores",
        action="store_true",
        help="Disable automatic textbook duplicate data stores (||) in DFD layouts.",
    )
    args = parser.parse_args(argv)

    spec_path = Path(args.spec).expanduser()
    if not spec_path.is_file():
        print(f"ERROR: spec file not found: {spec_path}", file=sys.stderr)
        return 1

    raw_spec = json.loads(spec_path.read_text(encoding="utf-8"))
    if isinstance(raw_spec, dict) and isinstance(raw_spec.get("pages"), list):
        page_specs = raw_spec["pages"]
    elif isinstance(raw_spec, dict):
        page_specs = [raw_spec]
    else:
        print("ERROR: JSON spec must be an object (or an object with a 'pages' list).", file=sys.stderr)
        return 1

    pages: list[DiagramPage] = []
    all_errors: list[str] = []
    all_warnings: list[str] = []

    for i, ps in enumerate(page_specs):
        page = _build_page(args.mode, ps, i, dup_stores=not args.no_dup_stores)
        pages.append(page)
        for err in page.errors:
            all_errors.append(f"[{page.name}] {err}")
        for warn in page.warnings:
            all_warnings.append(f"[{page.name}] {warn}")

    for w in all_warnings:
        print(f"WARNING: {w}", file=sys.stderr)
    for e in all_errors:
        print(f"ERROR: {e}", file=sys.stderr)

    if all_errors or (args.strict and all_warnings):
        return 2

    if args.validate_only:
        print(f"OK: validated {len(pages)} page(s) ({sum(len(p.nodes) for p in pages)} shapes, {sum(len(p.edges) for p in pages)} connectors).")
        return 0

    if not args.out_edx and not args.out_svg and not args.out_attrs:
        print("ERROR: specify at least one of --out-edx, --out-svg, or --out-attrs (or --validate-only).", file=sys.stderr)
        return 1

    if args.out_edx:
        edx_path = Path(args.out_edx).expanduser()
        if edx_path.suffix.lower() == ".eddx":
            print(
                "WARNING: Edraw 7.0 ONLY opens .edx (not .eddx). Consider naming the output with .edx.",
                file=sys.stderr,
            )
        write_edx(pages, edx_path)
        print(f"Wrote Edraw 7.0 XML: {edx_path} ({len(pages)} page(s))")

    if args.out_svg:
        svg_base = Path(args.out_svg).expanduser()
        if len(pages) == 1:
            write_svg(pages[0], svg_base)
            print(f"Wrote SVG preview:   {svg_base}")
        else:
            for idx, page in enumerate(pages, start=1):
                p_svg = svg_base.with_name(f"{svg_base.stem}_p{idx}{svg_base.suffix or '.svg'}")
                write_svg(page, p_svg)
                print(f"Wrote SVG preview:   {p_svg}")

    if args.out_attrs:
        if args.mode != "er":
            print("WARNING: --out-attrs is only applicable to --mode er; skipped.", file=sys.stderr)
        else:
            attrs_path = Path(args.out_attrs).expanduser()
            attrs_path.parent.mkdir(parents=True, exist_ok=True)
            fmt = "typ" if attrs_path.suffix.lower() == ".typ" else "md"
            attrs_text = format_er_attributes_text(page_specs, fmt=fmt)
            attrs_path.write_text(attrs_text, encoding="utf-8")
            print(f"Wrote E-R attrs list: {attrs_path} ({fmt})")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
