// 最小可迁移 Typst 起步与环境冒烟测试脚手架（零外部包依赖，跨平台零告警）
// 说明：正式报告版式待教师下发官方模板后，按 references/typst/guide.md 重建。
//
// 跨平台切换字体预设（避免 Typst 0.15 对未安装字体报 unknown font family 告警）：
//   macOS（默认，仅用系统内置字体）: typst compile templates/typst/starter.typ /tmp/starter.pdf
//   Windows:                         typst compile --input platform=windows templates/typst/starter.typ /tmp/starter.pdf
//   Linux (Noto CJK):                typst compile --input platform=linux templates/typst/starter.typ /tmp/starter.pdf
//   思源字体（跨平台统一印刷观感）:    typst compile --input platform=source-han templates/typst/starter.typ /tmp/starter.pdf

#let platform = sys.inputs.at("platform", default: "macos")

#let font-presets = (
  macos: (
    serif: ((name: "Times New Roman", covers: "latin-in-cjk"), "Songti SC", "STSong"),
    sans: ((name: "Times New Roman", covers: "latin-in-cjk"), "PingFang SC", "Heiti SC"),
    mono: ("Menlo", "DejaVu Sans Mono", "PingFang SC"),
  ),
  windows: (
    serif: ((name: "Times New Roman", covers: "latin-in-cjk"), "SimSun"),
    sans: ((name: "Times New Roman", covers: "latin-in-cjk"), "Microsoft YaHei", "SimHei"),
    mono: ("Consolas", "DejaVu Sans Mono", "Microsoft YaHei"),
  ),
  linux: (
    serif: ((name: "Liberation Serif", covers: "latin-in-cjk"), "Noto Serif CJK SC"),
    sans: ((name: "Liberation Sans", covers: "latin-in-cjk"), "Noto Sans CJK SC"),
    mono: ("DejaVu Sans Mono", "Noto Sans CJK SC"),
  ),
  source-han: (
    serif: ((name: "Times New Roman", covers: "latin-in-cjk"), "Source Han Serif SC"),
    sans: ((name: "Times New Roman", covers: "latin-in-cjk"), "Source Han Sans SC"),
    mono: ("DejaVu Sans Mono", "Source Han Sans SC"),
  ),
)

#let fonts = font-presets.at(platform, default: font-presets.macos)
#let font-serif = fonts.serif
#let font-sans = fonts.sans
#let font-mono = fonts.mono

#set document(title: "数据库实践实训报告（Typst 环境冒烟测试）")
#set page(
  paper: "a4",
  margin: (top: 2.5cm, bottom: 2.5cm, left: 2.6cm, right: 2.6cm),
  numbering: "1",
  header: align(right, text(size: 9pt, fill: luma(110))[数据库实践实训 · Typst 起步脚手架]),
  footer: context align(center, text(size: 9pt, fill: luma(110))[第 #counter(page).display("1") 页 / 共 #counter(page).final().first() 页]),
)

#set text(
  font: font-serif,
  size: 10.5pt, // 五号字；正式模板按教师要求调整（常见小四 12pt）
  lang: "zh",
  region: "cn",
  cjk-latin-spacing: auto,
)

#set par(
  leading: 0.85em,
  spacing: 0.9em,
  justify: true,
  first-line-indent: (amount: 2em, all: true),
)

#set heading(numbering: "1.1")
#show heading: it => {
  set par(first-line-indent: 0pt, justify: false)
  set text(font: font-sans, weight: "bold")
  block(above: 1.0em, below: 0.55em, sticky: true, it)
}

#show figure.where(kind: table): set figure.caption(position: top)
#show figure.where(kind: image): set figure(supplement: [图])
#show figure.where(kind: table): set figure(supplement: [表])
#show figure.caption: it => {
  set par(first-line-indent: 0pt, justify: false)
  set text(font: font-sans, size: 9.5pt, fill: luma(80))
  [#strong[#it.supplement #context it.counter.display(it.numbering)] #h(0.4em) #it.body]
}

// 宽复杂图（如 dfd_l1、er_global）独立 A4 横版大图页辅助函数
#let landscape-figure-page(img-path, caption, label-name: none) = {
  page(flipped: true, margin: (x: 1.5cm, y: 1.4cm))[
    #set par(first-line-indent: 0pt)
    #align(center + horizon)[
      #let fig = figure(
        image(img-path, width: 98%, height: 84%, fit: "contain"),
        caption: caption,
      )
      #if label-name != none [#fig #label(label-name)] else [#fig]
    ]
  ]
}

// 短 SQL 代码块防跨页断尾辅助函数（避免末尾 1–2 行孤悬下一页顶部）
#let keep-code(body) = block(width: 100%, breakable: false, body)

// SQL 等代码块关闭连字，确保 >= / <= / <> / != 原样显示
#show raw: set text(font: font-mono, size: 9pt, ligatures: false)
#show raw.where(block: true): it => {
  set par(first-line-indent: 0pt, justify: false, leading: 0.6em)
  let lines = it.text.split("\n").len()
  block(
    width: 100%,
    breakable: lines > 28,
    fill: luma(246),
    stroke: (left: 2pt + luma(90), rest: 0.4pt + luma(215)),
    inset: 8pt,
    radius: (right: 2pt),
    it,
  )
}

#let three-line-table(columns: auto, align: left + horizon, header: (), ..rows) = {
  let cells = rows.pos().map(r => if type(r) == array { r } else { (r,) }).flatten()
  set par(first-line-indent: 0pt, justify: false, leading: 0.65em)
  set text(size: 9.5pt)
  table(
    columns: columns,
    align: align,
    inset: (x: 6pt, y: 5pt),
    stroke: none,
    table.hline(stroke: 1.2pt),
    table.header(repeat: true, ..header.map(h => text(font: font-sans, weight: "bold", h))),
    table.hline(stroke: 0.6pt),
    ..cells,
    table.hline(stroke: 1.2pt),
  )
}

#align(center)[
  #set par(first-line-indent: 0pt)
  #text(font: font-sans, size: 16pt, weight: "bold")[数据库实践实训报告（起步脚手架）]
  #v(0.3em)
  #text(size: 9.5pt, fill: luma(100))[用于验证本地 Typst CLI、跨平台中文字体、三线表、SQL 高亮与数学公式渲染]
]

#v(0.6em)

= 环境与核心组件验证

本文件作为 `nwafu-db-practicum` 的最小可迁移 Typst 冒烟测试模板，不预设具体学院封面版式；待教师提供官方模板后，再按 `references/typst/guide.md` 精确还原页面规格与元信息表。

== 数据字典三线表示例

核心字段定义见 @tbl-sample-schema，支持跨页自动重复表头且表题位于表格上方。

#figure(
  three-line-table(
    columns: (1.3fr, 1.3fr, 1.2fr, 1.8fr),
    align: (left, left, center, left),
    header: ([字段名], [数据类型], [约束], [业务说明]),
    ([`student_id`], [`CHAR(10)`], [PK], [学生学号]),
    ([`course_id`], [`VARCHAR(16)`], [PK, FK], [课程编号]),
    ([`score`], [`DECIMAL(5,2)`], [`CHECK (0..100)`], [课程总评成绩]),
  ),
  caption: [选课成绩表示例数据字典],
) <tbl-sample-schema>

== SQL 代码块与函数依赖示例

SQL 代码块支持语法高亮、自动跨页以及中文注释与字符串渲染：

```sql
-- 统计各课程平均分并筛选高于 85 分的课程
SELECT course_id, ROUND(AVG(score), 2) AS avg_score
FROM enrollment
WHERE score IS NOT NULL
GROUP BY course_id
HAVING AVG(score) >= 85.00
ORDER BY avg_score DESC;
```

选课关系的函数依赖可表示为：

$ ("student_id", "course_id") -> {"score", "enroll_time"} $

== 图示占位与交叉引用

实际报告中可将 draw.io、PlantUML 或 Mermaid 导出的 SVG/PNG 放入同级 `assets/` 目录并通过 `#image("assets/er.svg", width: 90%)` 引入，如 @fig-sample-er 所示。

#figure(
  kind: image,
  box(
    width: 85%,
    inset: 10pt,
    stroke: (dash: "dashed", paint: luma(140)),
    radius: 2pt,
    align(center, text(font: font-sans, size: 9.5pt, fill: luma(100))[E-R 图 / 关系模式图占位区（正式报告替换为 `#image(...)`）]),
  ),
  caption: [概念模型 E-R 图占位示例],
) <fig-sample-er>

// 学术规范顺序（GB/T 7714）：正文章节 -> 参考文献 -> 附录
#pagebreak()
#heading(numbering: none)[参考文献]

#[
  #set par(first-line-indent: 0pt, hanging-indent: 2em, leading: 0.7em, spacing: 0.55em)
  [1] 王珊, 杜小勇, 陈红. 数据库系统概论[M]. 6版. 北京: 高等教育出版社, 2023.
  [2] Oracle Corporation. Oracle Database SQL Language Reference, 19c[EB/OL]. [2026-12-26]. https://docs.oracle.com/en/database/oracle/oracle-database/19/sqlrf/index.html.
]

#pagebreak()
#heading(numbering: none)[附录 A 补充图表与说明]

#[
  #set par(first-line-indent: 2em)
  正文与图注须使用客观学术设计陈述，严禁出现修订变更日志口吻（如“已拆分”“已补齐”“已解除 NOT NULL”“消除假双线”）或规格文件内部字段名。宽幅补充图可调用 `landscape-figure-page(...)` 独立置于横版页。
]
