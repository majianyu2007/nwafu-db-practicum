# Toolchain Policy & Fast Path (`nature-paper2ppt` Vendored Reference)

> Adapted from `nature-paper2ppt` v2.0.0 (`static/core/toolchain.md`) and tailored for zero-dependency cross-platform execution in `nwafu-db-practicum`.

## Cross-Platform Python-First Stack

- **PPTX builder**: `scripts/ppt/build_pptx.py` — pure Python 3 stdlib OOXML generator (zero `python-pptx` or `Pillow` requirement; native editable shapes, `<a:tbl>` tables, PNG/JPEG embedding, SQL syntax tinting, speaker notes).
- **XML & Content Auditor**: `scripts/ppt/audit_pptx_quality.py` — pure Python 3 stdlib checker covering shape bounds, crop flags, tiny images, tiny body fonts (`< 14pt`), internal script/skill leaks, slide meta-junk, AI buzzwords, near-miss alignment, and 5-minute speaking-rate pacing.
- **Rendered Preview Converter**: `scripts/ppt/render_pptx_preview.py` — pure Python 3 stdlib wrapper that auto-detects LibreOffice (`soffice` in `PATH`, macOS `/Applications/LibreOffice.app/Contents/MacOS/soffice`, Windows `C:\Program Files\LibreOffice\program\soffice.exe`) plus `pdftoppm` or Ghostscript (`gs`) to render `slide-01.png`, `slide-02.png`, ... for mandatory visual self-review.
- **Optional PDF alternative**: `scripts/ppt/typst_slides_starter.typ` — zero-external-package 16:9 Typst deck with `sys.inputs.platform` font presets (`macos`, `windows`, `linux`, `source-han`).

## Default Fast Path

1. Verify every image asset (exported `.png`/`.jpg` from Edraw/Typst/PL/SQL Developer screenshots) exists and is unclipped.
2. Author the deck JSON spec using grounded, student-voice Chinese and exact database identifiers.
3. Build with `python3 scripts/ppt/build_pptx.py --spec <deck.json> --out <deck.pptx>` (runs `audit_pptx_quality.py` automatically).
4. Render PNG previews with `python3 scripts/ppt/render_pptx_preview.py <deck.pptx> --out-dir /tmp/ppt-preview` and visually inspect key slides (cover, bullets, diagram/image, table, code, closing).
5. Fix any visual, spacing, font-size, or wording issues, rebuild, re-verify, and remove `/tmp/ppt-preview`.

All scripts use `pathlib`, UTF-8 encoding, and Office-safe theme fonts — never hardcode OS user directories or depend on desktop GUI automation (no AppleScript, Keynote, or PowerPoint COM).
