# Workflow (`nature-paper2ppt` Vendored Reference)

> Adapted from `nature-paper2ppt` v2.0.0 (`static/core/workflow.md`). See [`../../README.md`](../../README.md) for the 8–10 slide NWAFU 5-minute defense structure and student-defense visual rules.

Use these nine steps to create a new deck. For an existing-deck edit, reuse its source material, narrative, and assets, apply the affected authoring steps, and verify the revised deck.

## Step 1. Read and extract source material

Extract real facts only: project title, roles, business workflow, entities & cardinalities, relation schemas (PK/FK/UK/CHECK), 3NF decompositions, views/indexes, Oracle objects & row counts, real PL/SQL snippets, verified normal & error test outputs (`ORA-*`), and real troubleshooting lessons. Never invent missing numbers, screenshots, or behaviors. Lock exact identifiers in a Terminology Ledger.

## Step 2. Choose the presentation logic

For database practicum defenses, use the **methods / problem-to-solution** arc: real business friction → requirement boundary (DFD/DD) → conceptual model (E-R) → logical/physical design (3NF/views/indexes) → Oracle 19c implementation → real test verification → reflection & closing.

## Step 3. Build the Chinese presentation plan & visual rhythm

Default length: 8–10 slides (~5 minutes). Before authoring, assign each slide a visual role and a composition type (`figure-dominant`, `process-wide`, `claim-led`, `comparison`, `code-focus`, `closing`). Avoid repeating the same layout more than twice in a row. See [`../design-and-layout.md`](../design-and-layout.md).

## Step 4. Select figures as evidence, not decoration

Prioritize real visuals that carry the argument: DFD workflow, global/local E-R diagram, real PL/SQL Developer normal execution screenshot, real `ORA-*` constraint/trigger interception screenshot. Prefer one crisp large visual over multiple cramped thumbnails. See [`../figure-assets.md`](../figure-assets.md).

## Step 5. Prepare and verify figure assets

Export crisp PNG/JPEG (or high-DPI renders of `.svg`/`.edx` diagrams) ready for embedding. Inspect every figure before inserting: no clipped labels, primary-key underlines, cardinalities, column headers, or `ORA-*` error codes. Do NOT leave empty `待补截图` placeholder boxes in a finished deck—if an image is not ready, use a clean text/table summary of verified facts or stop and ask the user to supply the screenshot.

## Step 6. Write slide-by-slide content & speaker notes

Write for a student standing in front of a lecture hall:
- Natural, grounded college-student Chinese (NO buzzwords like `下沉库内`/`赋能`/`闭环`/`抓手`/`痛点 01`).
- ZERO meta-junk on slides (NO `建议用时`, NO `本页要点`, NO `待补截图`, NO `.py`/`.json`/`Typst`/`Skill` leaks).
- Large readable text (`16–18pt` body, `26–32pt` titles, `36–40pt` cover/closing, `14–16pt` tables).
- Put timing (`seconds`) and detailed oral phrasing strictly inside speaker notes (`notes`).

## Step 7. Build the real `.pptx` deck

Generate a 16:9 widescreen (`13.333" × 7.5"`) editable `.pptx` via `scripts/ppt/build_pptx.py` (or a user-provided template). Maximize balanced canvas fill with crisp alignment guides and clean academic palette (NWAFU deep green `#1B5E20` + wheat-gold accent `#B7791F` + crisp white/light-tint cards).

## Step 8. Mandatory rendered-preview self-review loop

1. Run `scripts/ppt/audit_pptx_quality.py <deck.pptx> --expected-minutes 5 --fail-on high`.
2. Run `scripts/ppt/render_pptx_preview.py <deck.pptx> --out-dir /tmp/ppt-preview` (LibreOffice headless + `pdftoppm`/`gs`) to convert every slide to PNG.
3. Visually inspect the rendered PNGs for dead whitespace, tiny unreadable text, clipped/overlapping boxes, awkward line wraps, or broken images.
4. Fix every high- and reasonable medium-severity defect in the JSON spec or layout builder, regenerate, and re-inspect. See [`../self-review.md`](../self-review.md).

## Step 9. Final verification

Reopen/audit the final `.pptx`, verify slide/media/notes counts, verify zero high-severity audit blockers (no leaks, no meta-junk, no buzzwords, no out-of-bounds shapes, no tiny body text), and delete temporary preview directories.
