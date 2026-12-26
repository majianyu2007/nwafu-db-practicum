# Design and Layout (`nature-paper2ppt` Vendored Reference)

> Adapted from `nature-paper2ppt` v2.0.0 (`references/design-and-layout.md`), calibrated with NWAFU classroom-defense readability standards (larger back-row fonts, full-canvas balance, zero slide meta-junk).

## Plan Visual Rhythm Before Authoring

Assign each slide a distinct visual role so the deck never feels like a copy-pasted AI template:

- `cover`: full-width solid primary banner with bold white title + crisp metadata lines below (mirrors `closing`).
- `claim-led` / `bullets`: big section lead + 2–3 tall clean cards OR crisp large-font bullets filling the slide height evenly.
- `figure-dominant`: hero diagram/screenshot owns 55–70% of the canvas; short text rail explains what to look at.
- `process-wide`: full-width workflow / layered diagram or wide stacked flow with bold stage titles.
- `comparison` / `table`: full-width clean native table (`14–16pt` cells!) with generous row heights filling the canvas cleanly.
- `code-focus`: dark slate monospace SQL/PL-SQL panel (~62% width) + 2–3 tall crisp explanation cards on the right.
- `summary`: balanced foreground two-column wrap-up (real debugging lessons & core achievements vs. known limitations & future improvements). **Q&A prep belongs strictly in speaker notes, never on the slide.**
- `closing`: full-width solid primary banner reading **「请各位老师批评指正！」** + clean group/course line below.

Do NOT build the entire deck from one repeated layout family, and NEVER repeat identical `three cards + takeaway footer` on every slide.

## NWAFU Classroom-Defense Typography System

Unlike small PDF readers on a laptop screen, lecture-hall slides must be effortless to read from the back row:

| Role | Size Range | Weight / Style |
|---|---|---|
| Cover / Closing Main Title | **36–40 pt** | Bold, white on solid `#1B5E20` banner |
| Slide Header Title | **26–32 pt** | Bold, `#1B5E20` or `#1E293B` |
| Section Kicker / Sub-header | **16–20 pt** | Bold, `#1B5E20` / `#B7791F` |
| Body Bullets / Card Content | **16–18 pt** | Regular (`bold` lead phrase), generous `1.28–1.35` line spacing |
| Table Headers / Cells | **15–16 pt** header, **14–15 pt** body | Crisp horizontal padding, alternating soft tint |
| Diagram Nodes / Callout Cards | **14–16 pt** title, **14 pt** detail | Zero tiny `9–12pt` ants |
| SQL / PL-SQL Code Block | **12–14 pt** mono | Dark slate `#1E293B` background with high-contrast syntax colors |
| Figure Captions | **14 pt** | Muted slate `#475569`, placed right below figure |
| Slide Number (corner only) | **12 pt** | Bottom-right corner only — subtle, never competing with content |

## Full-Canvas Balance (Eliminating Dead Whitespace)

- Canvas: `13.333" × 7.5"` (16:9 widescreen).
- Use strong, stable margins (`0.55"–0.65"` left/right) and a crisp thin top rule (`y ≈ 1.15"–1.25"`).
- Content area runs cleanly from `y ≈ 1.45"` down to `y ≈ 6.95"` — giving **`~5.5 inches` (`~73%` vertical canvas)** to real content instead of leaving the bottom 35% blank.
- **Size containers to their content**: when a slide has only 2 short items per card (e.g., a brief `summary` or `bullets` slide), tighten card heights and center the group gently rather than stretching hollow rectangles across the whole canvas. Avoid nesting 4-sided bordered boxes inside outer bordered boxes — use whitespace and thin horizontal hairlines instead.
- Remove ALL meta-junk banners:
  - NO `建议用时 30 s` badges on slides (timing lives only in speaker notes).
  - NO `本页要点：` takeaway footer strips (put the conclusion directly in the slide title or highlight key words inline!).
  - NO dashed `待补截图` placeholder rectangles, NO `连库实跑后可换...截图` prompts, and NO `常见提问` / `Q&A` cheat-sheet cards on foreground slides.

## On-Slide Text Budget

Write for the projector, not for the paper. Detailed stories live in speaker notes:

- Slide title: 1 concise line with natural sentence rhythm — mix short noun phrases, plain questions, and concrete conclusions (e.g., `选课表怎么避免数据冗余`, `8 张表结构与 3NF 检查`). Do NOT force every slide into a symmetrical `数字 + 动作，数字 + 结论` couplet.
- Normal bullet slide: 2–4 points, ~14–22 Chinese characters per bullet.
- Card body: 1–2 short, concrete lines mentioning real tables, columns, or `ORA-*` codes.
- Code snippet: show the 10–22 lines that actually enforce the key rule; omit boilerplate DDL headers.

## Alignment & Consistency Guides

Build every slide on fixed shared guides:
- Left/right outer edges identical across header rule, tables, cards, and code panels.
- Near-miss alignment (2–8 pt off) looks accidental — either snap edges exactly or separate clearly.
- Keep one restrained palette across the whole deck:
  - Primary: NWAFU deep forest green `#1B5E20` (dark `#144618`, soft tint `#E8F5E9`)
  - Accent: warm wheat gold `#B7791F` (soft tint `#FEF7E6`)
  - Alert / `ORA-*` error highlight: crisp terracotta `#C2410C` on `#FFF7ED`
  - Ink / body / muted: `#1E293B` / `#334155` / `#475569`
  - Canvas: pure white `#FFFFFF` with soft `#F8FAFC` panels and `#CBD5E1` hairlines.

## Natural Student-Voice Chinese (Zero AI Buzzwords)

Write the way a sophomore software-engineering student actually speaks during a course defense. If a phrase sounds like a corporate pitch deck or an AI template, replace it with concrete database facts:

- ❌ `人工台账易错账超员，业务约束须下沉库内` → ✅ `手工记账容易超领错账，用触发器和约束在数据库里拦住`
- ❌ `痛点 01 / 痛点 02 / 痛点 03` → ✅ `领用不查库存 / 月底难对账 / 容易重复审批`
- ❌ `赋能 / 抓手 / 闭环 / 颗粒度` → ✅ `完成建表、插数、测试一整套流程` / `控制库存不能为负`
- ❌ `值得注意的是 / 总的来说 / 一句话总结 / 不是……而是……` → ✅ state the table, constraint, or test result directly.
