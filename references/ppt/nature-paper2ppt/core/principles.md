# Core Principles (`nature-paper2ppt` Vendored Reference)

> Adapted from `nature-paper2ppt` v2.0.0 (`static/core/principles.md`, no separate LICENSE shipped). Renamed without `SKILL.md` or YAML frontmatter. For NWAFU DB practicum defense overrides (student-defense font sizes `16–18pt` body, NO `建议用时`, NO `本页要点` footer strip, NO `待补截图` boxes), see [`../../README.md`](../../README.md).

## Purpose

Transform source project documentation, diagrams, SQL scripts, and verified test outputs into a complete Chinese, figure-integrated editable PPTX presentation with clear reporting logic.

When the user requests a deck, deliver a real `.pptx` rather than stopping at an outline or script. If the user explicitly requests only an outline, explanation, or approval stage, honor that scope. Keep supporting files minimal unless the user asks for more traceability.

## Core Principle

Use the project's technical argument as the presentation spine. The default slide logic helps the audience answer, in order:

1. Why does this problem matter?
2. What gap or bottleneck does the current workflow hit?
3. What did we design and build?
4. What is the key evidence (ER / 3NF / SQL / real test output)?
5. Why should we trust the result (constraints, triggers, rollback verification)?
6. What is notable, reusable, or clearly bounded?
7. Where are the limitations and real troubleshooting lessons?

This is more important than copying report chapter headings verbatim.

## Lean Operating Mode

Do:
- read only the source material needed to understand the system's design and evidence,
- insert only figures/tables/screenshots that will actually appear in the deck,
- create the `.pptx` as the primary deliverable,
- design slides with varied, evidence-led composition rather than rigid AI-looking card templates,
- prevent text overflow by writing shorter on-slide copy, using larger text boxes, and splitting slides when needed,
- run at least one self-audit, rendered-preview visual inspection, and correction pass on the generated PPTX,
- run structural, anti-leak, and font-size checks after revision.

Avoid by default:
- exhaustive dumping of every SQL file or table into tiny unreadable text,
- launching interactive desktop editors just to tweak boxes that belong in layout code,
- generating long markdown scripts when the user only needs a deck,
- inventing numbers, error messages, screenshots, or unmeasured performance claims.

Default output language is simplified Chinese. Preserve exact technical identifiers (table names, column names, constraints, indexes, views, procedure/trigger names, SQL/PL-SQL keywords, `ORA-*` codes) consistently across every slide and speaker note.
