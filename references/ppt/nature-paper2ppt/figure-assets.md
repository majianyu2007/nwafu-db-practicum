# Figure and Table Assets (`nature-paper2ppt` Vendored Reference)

> Adapted from `nature-paper2ppt` v2.0.0 (`references/figure-assets.md`).

## Select Figures as Evidence, Not Decoration

For a database practicum defense deck, prioritize real technical visuals that prove the work:

1. **System flow / DFD** (context or Level-1 DFD rendered cleanly from `scripts/edraw/` SVG/EDX at high DPI).
2. **Global or key local E-R diagram** (Chen notation with primary-key underlines and `1:1` / `1:n` / `m:n` cardinalities legible).
3. **Normal execution proof** (real PL/SQL Developer SQL Window or Test Window screenshot showing actual rows or procedure execution).
4. **Constraint / trigger interception proof** (real `ORA-00001` / `ORA-02290` / `ORA-02291` / `ORA-20001` screenshot showing the error code and message).

Prefer 2–4 crisp, large visuals over a cluttered collage of tiny screenshots.

## Native Tables vs. Screenshots

- Use **native editable PPTX `<a:tbl>` tables** for relation schemas, 3NF summaries, data dictionary overviews, and test case summaries (`14–16pt` crisp text, zero blur).
- Use **embedded PNG/JPEG images** for DFD/E-R diagrams and real PL/SQL Developer execution screenshots — never redraw fake screenshots!

## Figure Preparation & Scaling

- Export SVGs to PNG at high resolution (`>= 200 DPI` / `>= 1600px` wide) before embedding into `build_pptx.py` (which parses PNG/JPEG headers with pure Python stdlib and preserves exact aspect ratio with zero `srcRect` cropping).
- Leave a small clean safety margin around diagrams and screenshots so borders and text never touch the frame edge.

## Crop QA Hard Gate

Before embedding any image, confirm:
- No clipped titles, entity names, primary-key underlines, relationship cardinalities (`1`, `n`, `m`), or arrow labels.
- No clipped table headers, row counts, or `ORA-*` error codes/dialogs in PL/SQL Developer screenshots.
- Text inside the image remains legible at actual projection size on the slide.
- If a full diagram is too dense to read at slide scale, either give it a full-width slide or split out the core subgraph — never shrink it into a tiny corner box.
- Never insert empty dashed `待补截图` placeholder boxes into a finished deck.
