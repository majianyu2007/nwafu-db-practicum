# Typst 排版、跨平台字体与教师模板重建指南（`references/typst/`）

> **Agent 执行协议**：当用户要求编译报告或提供教师官方 Word（`.docx`/`.doc`）/ PDF 模板要求转 Typst 时，Agent 按本指南自动检测 `typst` CLI、选择跨平台字体预设、提取模板硬规格、在 `templates/typst/` 重建并视觉核对，不要求用户手动记忆 Typst 语法或命令。冒烟测试 PDF 一律输出至 `/tmp/`，绝不提交进 Git 仓库。

---

## 1. 环境校验与编译命令

通过 `PATH` 中的 `typst` 直接调用（不硬编码 Homebrew Cellar 或个人绝对路径）：

```bash
# 1) 校验版本与可用中文字体
typst --version
typst fonts | grep -iE "song|hei|kai|fang|ping|noto|source|sim|yahei|mono|menlo|consolas"

# 2) 最小模板冒烟测试（默认 macOS 预设；跨平台可传 --input platform=windows|linux|source-han）
typst compile templates/typst/starter.typ /tmp/nwafu-typst-starter.pdf
typst compile --input platform=windows templates/typst/starter.typ /tmp/nwafu-typst-starter.pdf
typst compile --input platform=linux templates/typst/starter.typ /tmp/nwafu-typst-starter.pdf
typst compile --input platform=source-han templates/typst/starter.typ /tmp/nwafu-typst-starter.pdf

# 3) 子目录报告导入上级模板时显式指定 --root
typst compile --root . reports/exp01/report.typ /tmp/report.pdf
typst watch --root . reports/exp01/report.typ /tmp/report-preview.pdf

# 4) 页数与嵌入字体核验（可选，poppler）
pdfinfo /tmp/nwafu-typst-starter.pdf && pdffonts /tmp/nwafu-typst-starter.pdf
```

- **缺 CLI 时的安装命令**：macOS `brew install typst`；Windows `winget install Typst.Typst` / `scoop install typst`；Linux `cargo install --locked typst-cli`。
- **零 `@preview` 外部包依赖**：模板保持纯本地源码，离线与新机迁移开箱即用。

---

## 2. 跨平台中文字体预设（零警告策略）

> **Typst 0.15+ 实测结论**：在字体回退数组中混写其他系统未安装的字体（如 macOS 下写 `"SimSun"`），即使前面字体已覆盖全部字形，Typst 仍会输出 `warning: unknown font family`。因此必须按 `sys.inputs.platform` 分离预设（已在 [`../../templates/typst/starter.typ`](../../templates/typst/starter.typ) 落地）：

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

- `covers: "latin-in-cjk"`：英文与数字用 Times New Roman，中文引号（`“”`）、破折号（`——`）与汉字交由中文字体渲染。
- 代码字体附中文字体回退并设 `ligatures: false`，避免 SQL 中文注释缺字及 `>=`/`<=`/`<>`/`!=` 被等宽连字误替换。

---

## 3. 教师官方 Word/PDF 模板 → Typst 精确重建流程

### 第一步：提取 6 项硬性规格
从教师模板读取（`.docx` 可解压 `word/styles.xml` / `word/document.xml` 或用 `python-docx` 精确提取）：
1. **页面几何**：纸张尺寸（通常 A4）、上下左右页边距（cm）、装订线。
2. **封面结构**：校徽/校名位置、标题字号、下划线元信息表字段顺序（学院、专业班级、姓名、学号、题目、指导教师、日期等）。
3. **正文排版**：中/西文字体、字号、行距（固定 `20pt`/`22pt` 或 1.25–1.5 倍）、段前段后距、首行缩进（通常 `2em`）。
4. **标题编号**：工程数字式（`1`/`1.1`/`1.1.1`）或中文传统式（`一、`/`（一）`/`1.`）。
5. **页眉页脚与页码**：封面是否隐藏、摘要/目录是否罗马页码（`I, II`）、正文从 `1` 重新计数、奇偶页页眉差异。
6. **图表公式编号**：全文连续（`图 1`/`表 1`）或按章编号（`图 2-1`/`表 2-1`）；表题在上、图题在下。

### Word 中文字号 → Typst `pt` 对照表

| Word 字号 | Typst `pt` | 常见用途 |
|---|---|---|
| 初号 / 小初 | `42pt` / `36pt` | 封面主标题 |
| 一号 / 小一 | `26pt` / `24pt` | 封面校名 / 报告类型 |
| 二号 / 小二 | `22pt` / `18pt` | 封面论文 / 实训题目 |
| 三号 / 小三 | `16pt` / `15pt` | 一级标题 / 摘要与目录标题 |
| 四号 / 小四 | `14pt` / `12pt` | 二级标题（四号）、正文与三级标题（小四） |
| 五号 / 小五 | `10.5pt` / `9pt` | 表格正文（五号）、页眉页脚与图注（小五） |

### 第二步：核心版式模块代码片段

#### 1) 封面页与正文页码重置
```typst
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

#### 2) 中文标题编号（两种风格，标题 `block` 务必加 `sticky: true` 防孤立）
```typst
// 工程数字式
#set heading(numbering: "1.1")

// 中文传统式（一、/（一）/ 1.）
#set heading(numbering: (..nums) => {
  let n = nums.pos()
  if n.len() == 1 { numbering("一、", n.at(0)) }
  else if n.len() == 2 { numbering("（一）", n.at(1)) }
  else { numbering("1.", n.at(2)) }
})
```

#### 3) 按章编号图表（`图 2-1` / `表 2-1`）
```typst
#show heading.where(level: 1): it => {
  counter(figure.where(kind: image)).update(0)
  counter(figure.where(kind: table)).update(0)
  it
}
#set figure(numbering: n => [#counter(heading).get().first()-#n])
```

### 第三步：逐页视觉比对
编译后运行 `pdftoppm -png -r 150 /tmp/check.pdf /tmp/page`，使用视觉工具逐页对照教师原模板核验页边距、封面下划线对齐、标题间距、页眉横线与页码格式，确认零告警、零缺字后再交付。

---

## 4. Oracle 19c 数据库报告常用内容片段

### 4.1 三线表（数据字典 / 表结构 / 测试用例）
```typst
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
```

### 4.2 SQL / PL-SQL 代码块（`raw.where(block: true)` 须设 `breakable: true`）
````typst
```sql
CREATE INDEX idx_enroll_course_score
ON t_enrollment (course_id, total_score DESC);
```
````

### 4.3 E-R / DFD 图与运行截图（优先矢量 SVG，其次 ≥300 DPI PNG）
```typst
#figure(image("assets/global-er.svg", width: 92%), caption: [系统全局 E-R 图]) <fig-er>
```

### 4.4 函数依赖与关系代数公式
```typst
$ ("stu_id", "course_id") -> {"usual_score", "final_score", "total_score"} $
$ pi_("stu_name", "course_name") (sigma_("total_score" >= 90)("t_student" join "t_enrollment" join "t_course")) $
```

---

## 5. 常见坑点与排错清单

1. **首行缩进污染组件**：全局设 `first-line-indent: (amount: 2em, all: true)` 后，在封面、表格、代码块、图注与提示框内务必重置 `set par(first-line-indent: 0pt)`。
2. **长代码/长表造成整页空白**：代码块外层设 `breakable: true`；超半页 SQL 勿包进不可跨页的 `figure(...)`；长表用 `table.header(repeat: true)` 重复表头。
3. **相对路径越界**：子目录报告 `#import` 上级模板时，编译必传 `--root <仓库根目录>`。
4. **图表题注方向与类型误判**：表题在上、图题在下（`show figure.where(kind: table): set figure.caption(position: top)`）；若 `#figure(...)` 内嵌自定义 `box`/`grid` 矢量图，务必显式设 `kind: image`，防止内部行内代码触发 `kind: raw`（错标成「代码 1」）。
5. **SQL 编程连字误替换**：对 `raw` 设 `ligatures: false`，防 `>=`/`<=`/`!=` 被渲染成非标准符号。
6. **伪粗体问题**：单字重字体（如 `STSong`）不会自动合成伪粗体；正文优先选自带 400/700 字重的 `Songti SC` / `Source Han Serif SC`，标题用自带粗体的 `PingFang SC` / `Source Han Sans SC` / `Microsoft YaHei`。
