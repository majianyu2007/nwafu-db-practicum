# Output Files & Quality Rules (`nature-paper2ppt` Vendored Reference)

> Adapted from `nature-paper2ppt` v2.0.0 (`static/core/output-and-quality.md`).

## Deliverables

Keep the student output folder spotless:
- Primary deliverable: `答辩PPT.pptx` (copied cleanly into `交付成品/04-论文与汇报/` by `practicum.py build`).
- Optional backup PDF: `答辩PPT.pdf` rendered from the PPTX or Typst slides.
- Optional audit summary (stored outside the clean submission folder, e.g., `.tmp/` or `output/`): `pptx_audit.md`.

## Attribution & Honesty Rules

- Every object name, column, constraint, row count, and `ORA-*` error code must match the actual SQL scripts and database test results verbatim.
- Adapted/redrawn diagram labels should stay concise and factual (e.g. `L1 数据流程图`, `全局 E-R 图`).
- Never fabricate screenshots, execution times, concurrency benchmarks, or errors that did not happen.

## Quality Rules

- Always deliver a real `.pptx` when tooling is available; never stop at an outline.
- Zero internal tooling/skill leaks anywhere in slides OR speaker notes (no `.py`, `.json`, `Skill`, `Agent`, `Typst`, `SSOT`, script names).
- Zero presentation meta-junk on slides (no `建议用时`, no `本页要点`, no `待补截图`, no `占位`, no `TODO`).
- Zero dead bottom whitespace: fill the 16:9 canvas with balanced, full-height figures, tables, code panels, or well-proportioned cards.
- Every body font on projection slides must be readable from the back row (`>= 14pt` minimum for tables/captions; `16–18pt` for bullets/cards; `26–32pt` for slide titles; `36–40pt` for cover & closing banners; only corner slide numbers may be `12pt`).
- No text overflow, no overlapping elements, no out-of-bounds shapes.
- Run at least one rendered-preview visual inspection pass before final delivery whenever LibreOffice is available.
