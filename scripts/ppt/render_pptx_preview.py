#!/usr/bin/env python3
"""Cross-platform headless PPTX -> PNG slide preview renderer (pure Python 3 stdlib).

Auto-detects LibreOffice (`soffice`) and a PDF rasterizer (`pdftoppm` or `gs`)
to convert every slide of a `.pptx` deck into `slide-01.png`, `slide-02.png`, ...
for mandatory visual self-review before delivery.

Usage:
  python3 scripts/ppt/render_pptx_preview.py <deck.pptx> --out-dir /tmp/ppt-preview [--dpi 120] [--json]
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8")


def find_soffice() -> str | None:
    """Locate LibreOffice headless binary across macOS, Linux, and Windows."""
    for name in ("soffice", "libreoffice"):
        found = shutil.which(name)
        if found:
            return found

    candidates: list[Path] = []
    if sys.platform == "darwin":
        candidates.extend([
            Path("/Applications/LibreOffice.app/Contents/MacOS/soffice"),
            Path.home() / "Applications" / "LibreOffice.app" / "Contents" / "MacOS" / "soffice",
        ])
    elif os.name == "nt":
        for env_key in ("PROGRAMFILES", "PROGRAMFILES(X86)"):
            base = os.environ.get(env_key)
            if base:
                candidates.append(Path(base) / "LibreOffice" / "program" / "soffice.exe")
    else:
        candidates.extend([
            Path("/usr/bin/soffice"),
            Path("/usr/local/bin/soffice"),
            Path("/snap/bin/libreoffice"),
        ])

    for cand in candidates:
        if cand.is_file():
            return str(cand)
    return None


def find_rasterizer() -> tuple[str, str] | None:
    """Locate `pdftoppm` or Ghostscript (`gs` / `gswin64c` / `gswin32c`)."""
    pdftoppm = shutil.which("pdftoppm")
    if pdftoppm:
        return ("pdftoppm", pdftoppm)
    for gs_name in ("gs", "gswin64c", "gswin32c"):
        gs = shutil.which(gs_name)
        if gs:
            return ("gs", gs)
    return None


def _normalize_slide_filenames(out_dir: Path, raw_prefix: str) -> list[Path]:
    """Rename generated `<prefix>-1.png` / `<prefix>-01.png` to `slide-01.png`, ..."""
    pattern = re.compile(rf"^{re.escape(raw_prefix)}-(\d+)\.png$")
    matched: list[tuple[int, Path]] = []
    for p in out_dir.iterdir():
        if not p.is_file():
            continue
        m = pattern.match(p.name)
        if m:
            matched.append((int(m.group(1)), p))
    matched.sort(key=lambda item: item[0])

    width = max(2, len(str(matched[-1][0]))) if matched else 2
    final_paths: list[Path] = []
    temp_moves: list[tuple[Path, Path]] = []
    for idx, src in matched:
        tmp_dst = out_dir / f".__tmp_slide_{idx:0{width}d}.png"
        src.rename(tmp_dst)
        temp_moves.append((tmp_dst, out_dir / f"slide-{idx:0{width}d}.png"))

    for tmp_dst, final_dst in temp_moves:
        if final_dst.exists():
            final_dst.unlink()
        tmp_dst.rename(final_dst)
        final_paths.append(final_dst)
    return final_paths


def render_pptx_to_pngs(
    pptx_path: Path,
    out_dir: Path | None = None,
    dpi: int = 120,
    keep_pdf: bool = False,
    pdf_out: Path | None = None,
) -> dict:
    pptx_path = pptx_path.resolve()
    if not pptx_path.is_file():
        raise FileNotFoundError(f"PPTX not found: {pptx_path}")
    if out_dir is None and pdf_out is None:
        raise ValueError("Provide at least one of --out-dir or --pdf-out.")

    soffice = find_soffice()
    if not soffice:
        raise RuntimeError(
            "LibreOffice (`soffice`) not found. Install LibreOffice or inspect slides manually."
        )

    raster: tuple[str, str] | None = None
    if out_dir is not None:
        raster = find_rasterizer()
        if not raster:
            raise RuntimeError(
                "PDF rasterizer (`pdftoppm` or `gs`) not found. Install poppler-utils or Ghostscript."
            )
        out_dir = out_dir.resolve()
        out_dir.mkdir(parents=True, exist_ok=True)
        for old in out_dir.glob("slide-*.png"):
            old.unlink()

    slides: list[Path] = []
    saved_pdf: str | None = None
    tool_kind: str | None = None

    with tempfile.TemporaryDirectory(prefix="nwafu-ppt-pdf-") as tmp_str:
        tmp_dir = Path(tmp_str)
        # Use an isolated LibreOffice user profile so headless runs never conflict with open GUI instances
        lo_profile = tmp_dir / "lo_profile"
        cmd_lo = [
            soffice,
            f"-env:UserInstallation={lo_profile.as_uri()}",
            "--headless",
            "--convert-to",
            "pdf",
            "--outdir",
            str(tmp_dir),
            str(pptx_path),
        ]
        proc_lo = subprocess.run(
            cmd_lo,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        if proc_lo.returncode != 0:
            raise RuntimeError(
                f"LibreOffice conversion failed ({proc_lo.returncode}): "
                f"{proc_lo.stderr.strip() or proc_lo.stdout.strip()}"
            )

        pdfs = list(tmp_dir.glob("*.pdf"))
        if not pdfs:
            raise RuntimeError(
                f"LibreOffice produced no PDF output for {pptx_path.name}."
            )
        pdf_path = pdfs[0]

        if pdf_out is not None:
            dst_pdf = pdf_out.resolve()
            dst_pdf.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(pdf_path, dst_pdf)
            saved_pdf = str(dst_pdf)
        elif keep_pdf and out_dir is not None:
            dst_pdf = out_dir / f"{pptx_path.stem}.pdf"
            shutil.copy2(pdf_path, dst_pdf)
            saved_pdf = str(dst_pdf)

        if out_dir is not None and raster is not None:
            tool_kind, tool_bin = raster
            raw_prefix = "__raw_slide"
            if tool_kind == "pdftoppm":
                cmd_ras = [
                    tool_bin,
                    "-png",
                    "-r",
                    str(dpi),
                    str(pdf_path),
                    str(out_dir / raw_prefix),
                ]
            else:
                cmd_ras = [
                    tool_bin,
                    "-dSAFER",
                    "-dBATCH",
                    "-dNOPAUSE",
                    "-sDEVICE=png16m",
                    f"-r{dpi}",
                    f"-sOutputFile={out_dir / (raw_prefix + '-%02d.png')}",
                    str(pdf_path),
                ]

            proc_ras = subprocess.run(
                cmd_ras,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
            )
            if proc_ras.returncode != 0:
                raise RuntimeError(
                    f"{tool_kind} rasterization failed ({proc_ras.returncode}): "
                    f"{proc_ras.stderr.strip() or proc_ras.stdout.strip()}"
                )

            slides = _normalize_slide_filenames(out_dir, raw_prefix)

    return {
        "pptx": str(pptx_path),
        "out_dir": str(out_dir) if out_dir is not None else None,
        "dpi": dpi,
        "soffice": soffice,
        "rasterizer": tool_kind,
        "slide_count": len(slides),
        "slides": [str(p) for p in slides],
        "pdf": saved_pdf,
    }


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Render a .pptx file to an identical PDF and/or per-slide PNGs using LibreOffice + pdftoppm/gs."
    )
    parser.add_argument("pptx", type=Path, help="Input .pptx file path.")
    parser.add_argument("--out-dir", type=Path, default=None, help="Directory for slide-XX.png outputs.")
    parser.add_argument("--pdf-out", type=Path, default=None, help="Export the exact 1:1 LibreOffice PDF directly to this path.")
    parser.add_argument("--dpi", type=int, default=120, help="Rasterization DPI (default: 120).")
    parser.add_argument("--keep-pdf", action="store_true", help="Also save the intermediate PDF in --out-dir.")
    parser.add_argument("--json", action="store_true", help="Print JSON summary to stdout.")
    return parser.parse_args()


def main() -> int:
    _scripts_dir = Path(__file__).resolve().parent.parent
    if str(_scripts_dir) not in sys.path:
        sys.path.insert(0, str(_scripts_dir))
    from core.io_utils import ensure_utf8_stdio

    ensure_utf8_stdio()
    args = parse_args()
    if args.out_dir is None and args.pdf_out is None:
        print("ERROR: provide at least one of --out-dir or --pdf-out.", file=sys.stderr)
        return 1
    try:
        result = render_pptx_to_pngs(
            args.pptx,
            out_dir=args.out_dir,
            dpi=args.dpi,
            keep_pdf=args.keep_pdf,
            pdf_out=args.pdf_out,
        )
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps(result, indent=2, ensure_ascii=False))
    else:
        if result["pdf"]:
            print(f"Exported PDF: {result['pdf']}")
        if result["out_dir"]:
            print(
                f"Rendered {result['slide_count']} slide(s) to {result['out_dir']} "
                f"({result['dpi']} dpi via {result['rasterizer']})"
            )
            for p in result["slides"]:
                print(f"  - {p}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
