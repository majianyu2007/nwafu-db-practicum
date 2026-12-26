# Typst 排版、跨平台字体与教师模板重建指南

本指南服务于 `nwafu-db-practicum` 技能，覆盖三部分内容：
1. 本地 Typst 环境校验与常用编译命令（零硬编码路径，可跨机迁移）；
2. 跨平台（macOS / Windows / Linux）中文字体预设与零警告策略；
3. **收到教师官方 Word/PDF 模板后的 Typst 精确重建流程**与常用数据库报告组件片段。

---

## 1. 环境检查与常用编译命令

使用前通过 `PATH` 中的 `typst` 验证环境就绪（不硬编码 Homebrew Cellar 或个人绝对路径）：

```bash
# 1) 检查 CLI 版本与可用中文字体
typst --version
typst fonts | grep -iE "song|hei|kai|fang|ping|noto|source|sim|yahei|mono|menlo|consolas"

# 2) 运行最小起步模板冒烟测试（在技能/项目根目录执行，临时 PDF 输出到 /tmp）
typst compile templates/typst/starter.typ /tmp/nwafu-typst-starter.pdf

# 3) 编译用户报告（当报告位于子目录且 #import 上级模板时，显式指定 --root）
typst compile --root . reports/exp01/report.typ reports/exp01/report.pdf

# 4) 编辑期实时监听预览
typst watch --root . reports/exp01/report.typ /tmp/report-preview.pdf

# 5) 校验 PDF 页数与实际嵌入字体（可选，需 poppler 的 pdfinfo / pdffonts）
pdfinfo /tmp/nwafu-typst-starter.pdf
pdffonts /tmp/nwafu-typst-starter.pdf
```

**安装方式（若新迁移机器未安装 `typst`）**：
- macOS：`brew install typst`
- Windows：`winget install Typst.Typst` 或 `scoop install typst`
- Linux：`cargo install --locked typst-cli` 或发行版包管理器

**本机（macOS）已核验环境快照**：
- `typst 0.15.1`（已就绪）
- 已验证可用 CJK 字体：`Songti SC`（300/400/700/900）、`Source Han Serif SC`（250–900）、`Noto Serif SC`、`STSong`、`Source Han Sans SC`（250–900）、`PingFang SC`（100–600）、`Heiti SC`、`Kaiti SC`（400/700/900）、`STFangsong`、`FangSong_GB2312`
- 已验证可用等宽/拉丁字体：`Times New Roman`（400/700 + Italic）、`Maple Mono NF`（内置 CN 中文字形）、`JetBrainsMono NF`、`Menlo`、`DejaVu Sans Mono`（Typst 内嵌）

---

## 2. 跨平台中文字体预设与回退策略（迁移友好）

> **重要实测结论（Typst 0.15+）**：如果在字体回退数组中直接混写其他操作系统的未安装字体（例如在 macOS 上把 `"SimSun"`、`"Microsoft YaHei"` 写进数组），即使前面已有可用字体覆盖全部字形，Typst 0.15 仍会对未安装的回退项输出 `warning: unknown font family`。

为同时满足**跨平台迁移**与**零警告编译**，推荐使用 `sys.inputs` 字体预设（已在 [`templates/typst/starter.typ`](../../templates/typst/starter.typ) 落地）：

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

编译时按目标系统切换预设（macOS 默认无需参数）：

```bash
typst compile --input platform=windows templates/typst/starter.typ /tmp/starter.pdf
typst compile --input platform=linux templates/typst/starter.typ /tmp/starter.pdf
typst compile --input platform=source-han templates/typst/starter.typ /tmp/starter.pdf
```

> **排版要点**：
> - `covers: "latin-in-cjk"` 让英文字母与数字使用 Times New Roman，同时把中文引号（`“”`）、破折号（`——`）与汉字交由中文字体渲染。
> - 代码字体末尾附带中文字体回退并设置 `ligatures: false`，确保 SQL 注释（`-- 查询成绩`）零缺字，且 `>=`、`<=`、`<>`、`!=` 运算符不被编程连字替换。
> - 模板保持**零 `@preview` 外部包依赖**，确保离线与新机器开箱即用。

---

## 3. 教师官方模板 → Typst 重建指南

当任课教师下发正式的课程实验/实训报告模板（`.docx` / `.doc` / `.pdf`）后，按以下步骤将其无损重建到 `templates/typst/`：

### 第一步：提取官方模板硬性格式规格

从教师 Word/PDF 模板中逐项抄录（`.docx` 可用 `python-docx` 或解压 `word/styles.xml`、`word/document.xml` 精确读取）：
1. **页面几何**：纸张大小（通常 A4）、上下左右页边距（cm）、装订线（如有）。
2. **封面结构**：校徽/校名位置、标题字号、下划线元信息表字段顺序（学院、专业班级、姓名、学号、实验题目、指导教师、日期等）。
3. **正文与字体字号**：中文字体（宋体/仿宋/黑体）、西文字体（Times New Roman）、字号、行距（固定值 `20pt` / `22pt` 或 1.25–1.5 倍）、段前段后距、首行缩进（通常 `2em`）。
4. **标题编号层级**：工程数字式（`1` / `1.1` / `1.1.1`）或中文传统式（`一、` / `（一）` / `1.`）。
5. **页眉页脚与页码**：封面是否无页眉页脚；摘要/目录是否用罗马页码（`I, II`）；正文是否从 `1` 重新计数；奇偶页页眉是否不同。
6. **图表公式编号**：全文连续（`图 1`、`表 1`）还是按章编号（`图 2-1`、`表 2-1`）；表题在上、图题在下。

### Word 中文字号 → Typst `pt` 对照表

| Word 字号 | Typst `pt` | 常见用途 |
| :--- | :--- | :--- |
| 初号 / 小初 | `42pt` / `36pt` | 封面主标题 |
| 一号 / 小一 | `26pt` / `24pt` | 封面校名/报告类型 |
| 二号 / 小二 | `22pt` / `18pt` | 封面论文/实训题目 |
| 三号 / 小三 | `16pt` / `15pt` | 一级标题 / 摘要与目录标题 |
| 四号 / 小四 | `14pt` / `12pt` | 二级标题（四号）、正文与三级标题（小四） |
| 五号 / 小五 | `10.5pt` / `9pt` | 表格正文（五号）、页眉页脚与图注（小五） |

### 第二步：核心版式模块对照写法

#### 1) 封面页与页码重置

```typst
// 封面页隐藏页眉页脚
#page(margin: (top: 2.5cm, bottom: 2.5cm, left: 2.6cm, right: 2.6cm), header: none, footer: none)[
  #set par(first-line-indent: 0pt, justify: false)
  // ... 校名、题目 ...
  // 下划线元信息表
  #let meta-row(k, v) = (
    align(right + bottom, strong[#k：]),
    align(center + bottom, box(width: 100%, stroke: (bottom: 0.75pt), inset: (bottom: 3pt), v)),
  )
  #grid(
    columns: (32%, 68%),
    row-gutter: 14pt,
    column-gutter: 8pt,
    ..meta-row("学生姓名", "张三"),
    ..meta-row("学　　号", "2024000000"),
  )
]

// 封面后重置页码，正文从 1 开始
#counter(page).update(1)
#set page(
  numbering: "1",
  header: [
    #set text(size: 9pt)
    #grid(columns: (1fr, auto), [西北农林科技大学数据库实训报告], [课程设计])
    #v(-0.55em)
    #line(length: 100%, stroke: 0.5pt)
  ],
  footer: context align(center, text(size: 9pt)[第 #counter(page).display("1") 页 / 共 #counter(page).final().first() 页]),
)
```

#### 2) 中文标题编号（两种常见风格）

- **工程数字编号（`1` / `1.1` / `1.1.1`）**：
  ```typst
  #set heading(numbering: "1.1")
  ```
- **中文公文/传统实验报告编号（`一、` / `（一）` / `1.`）**：
  ```typst
  #set heading(numbering: (..nums) => {
    let n = nums.pos()
    if n.len() == 1 { numbering("一、", n.at(0)) }
    else if n.len() == 2 { numbering("（一）", n.at(1)) }
    else { numbering("1.", n.at(2)) }
  })
  ```
- **防孤立标题**：标题 `show` 规则的 `block` 务必加 `sticky: true`，避免标题单独落在页尾。

#### 3) 按章编号图表（如教师要求 `图 2-1` / `表 2-1`）

```typst
#show heading.where(level: 1): it => {
  counter(figure.where(kind: image)).update(0)
  counter(figure.where(kind: table)).update(0)
  it
}
#set figure(numbering: n => {
  let ch = counter(heading).get().first()
  [#ch-#n]
})
```

### 第三步：视觉逐页核对

重建完成后，将 Typst 输出的 PDF 转为 PNG（如 `pdftoppm -png -r 150 /tmp/check.pdf /tmp/page`），与教师原模板截图逐页比对页边距、封面下划线对齐、标题间距、页眉横线与页码格式，确认零告警、零缺字后再定稿。

---

## 4. 数据库报告常用内容片段

### 4.1 三线表（数据字典 / 测试用例 / `EXPLAIN` 对比）

```typst
#figure(
  three-line-table(
    columns: (1.5fr, 1.3fr, 0.8fr, 2fr),
    align: (left, left, center, left),
    header: ([字段名], [数据类型], [约束], [说明]),
    ([`user_id`], [`BIGINT`], [PK], [用户主键]),
    ([`username`], [`VARCHAR(32)`], [UNIQUE, NOT NULL], [登录名]),
  ),
  caption: [`users` 用户表数据字典],
) <tbl-users>
```

### 4.2 SQL / DDL / 触发器代码块

直接使用标准围栏语法（`sql`、`python`、`bash`），`raw.where(block: true)` 规则设置 `breakable: true` 保证长建表脚本平滑分页：

````typst
```sql
-- 为高频查询建立联合索引
CREATE INDEX idx_enrollment_offer_score
ON enrollment (offer_id, total_score DESC);
```
````

### 4.3 E-R 图 / 架构图 / 运行截图

优先导出矢量 **SVG**（draw.io、PlantUML、Mermaid），其次使用 ≥300 DPI 的 **PNG**：

```typst
#figure(
  image("assets/er-diagram.svg", width: 92%),
  caption: [系统全局 E-R 图],
) <fig-er>
```

### 4.4 关系代数与函数依赖公式

```typst
// 函数依赖
$ ("student_id", "offer_id") -> {"usual_score", "final_score", "total_score"} $

// 关系代数
$ pi_("name", "course_name") (sigma_("score" >= 90)("student" join "enrollment" join "course")) $
```

---

## 5. 常见坑点与排错清单

1. **首行缩进污染组件**：全局设置 `first-line-indent: (amount: 2em, all: true)` 后，必须在封面、表格、代码块、图注与自定义提示框内重置 `set par(first-line-indent: 0pt)`。
2. **长代码/长表造成页面大片空白**：代码块外层 `block` 须设 `breakable: true`；超过半页的长 SQL 不要包在不可跨页的 `figure(...)` 中；长表格使用 `table.header(repeat: true)` 跨页重复表头。
3. **相对路径越界报错**：当报告位于子目录且 `#import` 上级目录模板时，编译命令需传 `--root <仓库根目录>`（如 `typst compile --root . ...`）。
4. **图表题注方向与中文前缀**：中文报告规范为「表题在上、图题在下」，通过 `show figure.where(kind: table): set figure.caption(position: top)` 与 `supplement: [图]` / `[表]` 统一控制。**注意**：若 `#figure(...)` 内放的是 `box`/`grid`/自定义矢量图而非 `image(...)`，务必显式指定 `kind: image`，否则当框内出现行内代码时 Typst 会自动识别为 `kind: raw`（题注错变成「代码 1」）。
5. **SQL 编程连字误替换**：对 `raw` 设置 `ligatures: false`（`#show raw: set text(font: font-mono, ligatures: false)`），防止 `>=`、`<=`、`!=` 在某些 Nerd Font 等宽字体下被渲染成 `≥` 等非标准 SQL 符号。
6. **伪粗体问题**：部分单字重 CJK 字体（如仅 300 字重的 `STSong`）在 Typst 中不会自动合成伪粗体；确保正文字体优先使用自带 400/700 字重的 `Songti SC` 或 `Source Han Serif SC`，标题使用自带粗体的 `PingFang SC` / `Source Han Sans SC` / `Microsoft YaHei`。
7. **禁止将测试 PDF 提交进仓库**：冒烟测试一律输出至 `/tmp/`，仓库仅保留 `.typ` 源码与说明文档。
