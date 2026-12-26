# Typst 排版、跨平台字体与教师模板重建指南

测试 PDF 一律输出到 `/tmp/`，不提交进 Git 仓库。模板保持零 `@preview` 外部包依赖。

## 1. 环境校验与编译命令

```bash
typst --version
typst fonts | grep -iE "song|hei|kai|fang|ping|noto|source|sim|yahei|mono|menlo|consolas"

# 默认 macOS；跨平台传 --input platform=windows|linux|source-han
typst compile templates/typst/starter.typ /tmp/nwafu-typst-starter.pdf
typst compile --input platform=windows templates/typst/starter.typ /tmp/nwafu-typst-starter.pdf
typst compile --input platform=linux templates/typst/starter.typ /tmp/nwafu-typst-starter.pdf
typst compile --input platform=source-han templates/typst/starter.typ /tmp/nwafu-typst-starter.pdf

# 子目录报告导入上级模板或引用 ../diagrams/*.svg 须传 --root
typst compile --root . reports/exp01/report.typ /tmp/report.pdf
typst compile --root <project_dir> <project_dir>/report/main.typ /tmp/report.pdf
typst watch --root . reports/exp01/report.typ /tmp/report-preview.pdf

# 可选页数与字体检查（poppler）
pdfinfo /tmp/nwafu-typst-starter.pdf && pdffonts /tmp/nwafu-typst-starter.pdf
```

安装 CLI：macOS `brew install typst`；Windows `winget install Typst.Typst` / `scoop install typst`；Linux `cargo install --locked typst-cli`。

## 2. 跨平台中文字体预设

混写未安装字体会触发 `warning: unknown font family`，须按 `sys.inputs.platform` 分离预设（见 [`../../templates/typst/starter.typ`](../../templates/typst/starter.typ)）：

```typst
#let platform = sys.inputs.at("platform", default: "macos")

#let font-presets = (
  macos: (
    serif: ((name: "Times New Roman", covers: "latin-in-cjk"), "Songti SC", "STSong"),
    sans:  ((name: "Times New Roman", covers: "latin-in-cjk"), "PingFang SC", "Heiti SC"),
    kai:   ((name: "Times New Roman", covers: "latin-in-cjk"), "Kaiti SC", "STKaiti"),
    mono:  ("Menlo", "DejaVu Sans Mono", "PingFang SC"),
  ),
  windows: (
    serif: ((name: "Times New Roman", covers: "latin-in-cjk"), "SimSun"),
    sans:  ((name: "Times New Roman", covers: "latin-in-cjk"), "Microsoft YaHei", "SimHei"),
    kai:   ((name: "Times New Roman", covers: "latin-in-cjk"), "KaiTi"),
    mono:  ("Consolas", "DejaVu Sans Mono", "Microsoft YaHei"),
  ),
  linux: (
    serif: ((name: "Liberation Serif", covers: "latin-in-cjk"), "Noto Serif CJK SC"),
    sans:  ((name: "Liberation Sans", covers: "latin-in-cjk"), "Noto Sans CJK SC"),
    kai:   ((name: "Liberation Serif", covers: "latin-in-cjk"), "FZKai-Z03", "Noto Serif CJK SC"),
    mono:  ("DejaVu Sans Mono", "Noto Sans CJK SC"),
  ),
  source-han: (
    serif: ((name: "Times New Roman", covers: "latin-in-cjk"), "Source Han Serif SC"),
    sans:  ((name: "Times New Roman", covers: "latin-in-cjk"), "Source Han Sans SC"),
    kai:   ((name: "Times New Roman", covers: "latin-in-cjk"), "Kaiti SC", "Source Han Serif SC"),
    mono:  ("DejaVu Sans Mono", "Source Han Sans SC"),
  ),
)
```

`covers: "latin-in-cjk"` 让英文数字走 Times New Roman、汉字与中文标点走中文字体；代码字体加中文字体回退并设 `ligatures: false`。

## 3. 教师 Word / PDF 模板 → Typst 重建

### 3.1 提取 6 项规格（`.docx` 可读 `word/styles.xml` / `word/document.xml`）
1. **页面几何**：纸张尺寸、四边页边距、装订线。
2. **封面结构**：校徽/校名、标题字号、元信息字段顺序。
3. **正文排版**：字体、字号、行距、段距、首行缩进（常 `2em`）。
4. **标题编号**：数字式（`1`/`1.1`）或中文式（`一、`/`（一）`/`1.`）。
5. **页眉页脚与页码**：封面隐藏、目录罗马码、正文从 `1` 起算、奇偶页眉差异。
6. **图表公式编号**：连续或按章（`图 2-1`/`表 2-1`）；表题在上、图题在下。

### 3.2 Word 字号 → Typst `pt`

| Word 字号 | Typst `pt` | 常见用途 |
|---|---|---|
| 初号 / 小初 | `42pt` / `36pt` | 封面主标题 |
| 一号 / 小一 | `26pt` / `24pt` | 校名 / 报告类型 |
| 二号 / 小二 | `22pt` / `18pt` | 论文 / 实训题目 |
| 三号 / 小三 | `16pt` / `15pt` | 一级标题 / 摘要与目录 |
| 四号 / 小四 | `14pt` / `12pt` | 二级标题 / 正文与三级标题 |
| 五号 / 小五 | `10.5pt` / `9pt` | 表格正文 / 页眉页脚与图注 |

### 3.3 核心版式片段

```typst
// 封面与正文页码重置
#page(margin: (top: 2.5cm, bottom: 2.5cm, left: 2.6cm, right: 2.6cm), header: none, footer: none)[
  #set par(first-line-indent: 0pt, justify: false)
  #let meta-row(k, v) = (
    align(right + bottom, strong[#k：]),
    align(center + bottom, box(width: 100%, stroke: (bottom: 0.75pt), inset: (bottom: 3pt), v)),
  )
  #grid(
    columns: (32%, 68%), row-gutter: 14pt, column-gutter: 8pt,
    ..meta-row("学生姓名", "[姓名]"),
    ..meta-row("学　　号", "[学号]"),
  )
]

#counter(page).update(1)
#set page(
  numbering: "1",
  header: [
    #set text(size: 9pt)
    #grid(columns: (1fr, auto), [西北农林科技大学数据库综合实践课程论文], [课程设计])
    #v(-0.55em)
    #line(length: 100%, stroke: 0.5pt)
  ],
  footer: context align(center, text(size: 9pt)[第 #counter(page).display("1") 页 / 共 #counter(page).final().first() 页]),
)
```

```typst
// 标题编号（heading block 加 sticky: true 防孤立）
#set heading(numbering: "1.1")
// 或中文式：
#set heading(numbering: (..nums) => {
  let n = nums.pos()
  if n.len() == 1 { numbering("一、", n.at(0)) }
  else if n.len() == 2 { numbering("（一）", n.at(1)) }
  else { numbering("1.", n.at(2)) }
})

// 按章编号图表
#show heading.where(level: 1): it => {
  counter(figure.where(kind: image)).update(0)
  counter(figure.where(kind: table)).update(0)
  it
}
#set figure(numbering: n => [#counter(heading).get().first()-#n])
```

### 3.4 逐页视觉核对
`pdftoppm -png -r 150 /tmp/check.pdf /tmp/page`，逐页对照原模板检查页边距、封面下划线、标题间距、页眉横线与页码，确认零告警零缺字。

## 4. Oracle 19c 报告常用片段

```typst
// 三线表
#figure(
  three-line-table(
    columns: (1.5fr, 1.4fr, 1fr, 2fr),
    align: (left, left, center, left),
    header: ([字段名], [Oracle 19c 类型], [约束], [说明]),
    ([`stu_id`], [`CHAR(10)`], [PK], [学生学号]),
    ([`stu_name`], [`VARCHAR2(32)`], [NOT NULL], [学生姓名]),
    ([`credit_sum`], [`NUMBER(5,1)`], [CHECK >= 0], [已修总学分]),
  ),
  caption: [`T_STUDENT` 学生表结构],
) <tbl-student>

// 图表（优先 SVG，其次 >=300 DPI PNG）
#figure(image("assets/global-er.svg", width: 92%), caption: [系统全局 E-R 图]) <fig-er>

// 宽复杂图（如 dfd_l1、er_global）独立 A4 横版大图页，结束后自动恢复竖版
#page(flipped: true, margin: (x: 1.5cm, y: 1.4cm))[
  #set par(first-line-indent: 0pt)
  #align(center + horizon)[
    #figure(
      image("assets/dfd_l1.svg", width: 98%, height: 84%, fit: "contain"),
      caption: [系统 1 层数据流图（DFD-L1）],
    ) <fig-dfd-l1>
  ]
]

// 短代码块防跨页断尾（避免 END; / 孤悬下一页顶部）
#block(breakable: false)[
  ```sql
  CREATE OR REPLACE TRIGGER trg_demo ...
  END;
  /
  ```
]

// 函数依赖与关系代数
$ ("stu_id", "course_id") -> {"usual_score", "final_score", "total_score"} $
$ pi_("stu_name", "course_name") (sigma_("total_score" >= 90)("t_student" join "t_enrollment" join "t_course")) $
```

## 5. 常见坑点

1. **首行缩进污染组件**：封面、表格、代码块、图注与提示框内重置 `set par(first-line-indent: 0pt)`。
2. **整页空白与短代码断尾**：超长代码块设 `breakable: true` 且超半页 SQL 勿包进 `figure(...)`；**短代码块（约 ≤ 25 行）或核心触发器/过程片段用 `#block(breakable: false)[...]` 包裹**，避免末尾 1–2 行孤悬下一页顶部；长表用 `table.header(repeat: true)`。
3. **宽复杂图横版放大展示（`#page(flipped: true)`）**：`dfd_l1`、`er_global` 等横向宽图或节点密集图，若在竖版 A4 中缩放后字号过小、肉眼难以辨认，**必须单独起 A4 横版页**（`#page(flipped: true, margin: (x: 1.5cm, y: 1.5cm))[#figure(image(..., width: 96%), caption: [...])]`），切回竖版只需关闭该 `#page[...]` 块，严禁把密图硬压进竖版半页。
4. **相对路径越界与 SQL 折行**：`report/*.typ` 引用 `../diagrams/*.svg` 或 `#import` 上级模板时必传 `--root <project_dir>`；正文 SQL 代码行建议 **≤76 字符**，避免长字符串字面量被硬折行劈开。
5. **题注方向与类型**：表题在上、图题在下（`show figure.where(kind: table): set figure.caption(position: top)`）；自定义 `box`/`grid` 矢量图包 `#figure` 时显式设 `kind: image`。
6. **编程连字**：对 `raw` 设 `ligatures: false`，防 `>=`/`<=`/`!=` 变形。
7. **伪粗体**：正文优先用自带 400/700 字重的 `Songti SC` / `Source Han Serif SC`，标题用 `PingFang SC` / `Source Han Sans SC` / `Microsoft YaHei`。
8. **摘要与参考文献层级**：目录前须设独立 `摘 要` + `关键词` 页；文末 `参考文献` 用 `#heading(numbering: none)[参考文献]`（与章同级、无编号），严禁挂成 `6.1 参考文献`。

## 6. 论文交付口径与双模式实机截图规范

1. **零内部信息泄漏**：编译后的课程论文 PDF 严禁出现工具/元术语（`Typst`、`SSOT`、`qu-ai-wei`、`Skill`、`Agent`）、内部脚本与 `.json` 文件名（如 `check_artifacts.py`、`dd.json`）及开发批注（`微调间距`、`TODO`；默认模式下亦禁现`待补截图`/`占位`）；统一改写为学生工程表达（如「经函数依赖与范式分析，各关系表均满足 3NF/BCNF」「SQL 脚本按建表、导数、对象、验证四步组织」）。
2. **正常大学生口吻**：禁用 `下沉库内`、`收敛`、`赋能`、`抓手`、`闭环`、`颗粒度`、`痛点 01`、`消解`、`演进` 等架构黑话，详见 [`../qu-ai-wei/db-practicum-adaptation.md`](../qu-ai-wei/db-practicum-adaptation.md#6-交付物零泄漏学生口吻与实机截图协议)。
3. **实机截图双模式（按用户指令二选一）**：无法直连 Oracle 19c / PL/SQL Developer 时：
   - **默认（用户未要求留空占位时）**：不放丑陋小框，用**真实核心 SQL + 三线表格式的预期结果表**撑满页面，并在对话中给出补图清单与可替换页码；
   - **用户明确要求「截图只占位并告知放什么」时**：在论文对应位置放规范的**全宽显式补图占位框**（写明图号、窗口/操作、预期画面要点），并在最终回复输出逐项编号的补图清单供用户一键对照替换。
