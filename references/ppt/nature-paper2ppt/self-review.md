# Self-Review and Verification (`nature-paper2ppt` Vendored Reference)

> Adapted from `nature-paper2ppt` v2.0.0 (`references/self-review.md`).

## Mandatory Loop

After generating the first `.pptx` draft, run an explicit defect-finding pass before delivering:

1. Run programmatic XML, anti-leak, buzzword, and font-size audit:
   ```bash
   python3 scripts/ppt/audit_pptx_quality.py <deck.pptx> --expected-minutes 5 --report /tmp/pptx_audit.md --fail-on high
   ```
2. Render every slide to PNG using LibreOffice headless + `pdftoppm`/`gs`:
   ```bash
   python3 scripts/ppt/render_pptx_preview.py <deck.pptx> --out-dir /tmp/ppt-preview
   ```
3. Visually inspect the rendered PNG slides (at minimum: cover, a bullet/card slide, diagram/image slide, table slide, code slide, summary slide, closing slide — ideally every slide for an 8–10 slide deck).
4. Record defects by severity (`high` / `medium` / `low`), fix every `high` and reasonable `medium` item, regenerate, re-audit, and re-inspect the affected PNGs.
5. Delete temporary preview directories when satisfied.

## Visual & Content Self-Review Checklist

- **Canvas fill & balance**: Does every slide use the 16:9 canvas cleanly without an awkward empty bottom 30–40%?
- **Back-row readability**: Are all body bullets/cards `16–18pt`, titles `26–32pt`, cover/closing `36–40pt`, tables `14–16pt`, captions `14pt`? Any tiny ants left?
- **Zero meta-junk**: No `建议用时 XX s`, no `本页要点：`, no `待补截图`, no `占位`, no `微调间距`, no `TODO` on any slide or note?
- **Zero internal leaks**: No `.py`, `.json`, `check_artifacts`, `package_sql`, `validate_oracle`, `render_tables`, `generate_edraw`, `build_pptx`, `practicum.py`, `search_kb`, `SSOT`, `Typst`, `qu-ai-wei`, `Skill`, or `Agent` anywhere in slides or speaker notes?
- **Natural student voice**: Zero corporate/AI buzzwords (`下沉库内`, `赋能`, `抓手`, `闭环`, `颗粒度`, `痛点 01/02/03`, `一句话总结`, `值得注意的是`, `不仅……更……`)?
- **No overflow or clipping**: Do long titles wrap cleanly? Do table cells or code lines stay well inside their boxes? Do all shapes stay inside slide bounds?
- **Authentic defense rhythm**: Strong cover banner, varied middle layouts, exact closing banner (`请各位老师批评指正！`).

## Severity Rules

- **`high` (delivery blocker)**:
  - Out-of-bounds shapes, severe image cropping, clipped scientific/DB evidence (`ORA-*`, PK underline, cardinalities).
  - Any internal script/tool/skill leak in slides or speaker notes.
  - Any slide meta-junk (`建议用时`, `本页要点`, `待补截图`, `占位`, `微调间距`, `TODO`).
  - Any banned AI/architect buzzword (`下沉库内`, `赋能`, `抓手`, `闭环`, `颗粒度`, `痛点 01/02/03`).
  - Tiny unreadable non-page-number body text (`< 14pt`, or `< 11pt` code text).
- **`medium`**:
  - Dense/overloaded text boxes, small evidence images (`< 8%` slide area), mild AI template phrases (`综上所述`, `值得注意的是`, etc.), speaking time >15% over target.
- **`low`**:
  - Minor alignment near-miss (2–8 pt apart), speaking time well below target.

## When LibreOffice Is Unavailable

If `render_pptx_preview.py` reports LibreOffice is missing in the current environment, still run `audit_pptx_quality.py --fail-on high`, reopen the `.pptx` package to check slide/media/notes counts and XML integrity, inspect all source images directly, and explicitly report that rendered PNG preview was unavailable.
