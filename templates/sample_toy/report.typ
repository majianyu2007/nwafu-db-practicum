// 玩具进销存管理系统——课程论文源码（样例）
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
)
#let fonts = font-presets.at(platform, default: font-presets.macos)

#set document(title: "玩具进销存管理系统数据库设计与实现")
#set page(
  paper: "a4",
  margin: (top: 2.5cm, bottom: 2.5cm, left: 2.6cm, right: 2.6cm),
  numbering: "1",
  header: align(right, text(font: fonts.sans, size: 9pt, fill: luma(110))[玩具进销存管理系统 · 数据库综合实践课程论文]),
  footer: context align(center, text(font: fonts.sans, size: 9pt, fill: luma(110))[第 #counter(page).display("1") 页 / 共 #counter(page).final().first() 页]),
)
#set text(font: fonts.serif, size: 10.5pt, lang: "zh", region: "cn", cjk-latin-spacing: auto)
#set par(leading: 0.85em, spacing: 0.85em, justify: true, first-line-indent: (amount: 2em, all: true))
#set heading(numbering: "1.1")
#show heading: it => {
  set par(first-line-indent: 0pt, justify: false)
  set text(font: fonts.sans, weight: "bold")
  block(above: 1.0em, below: 0.5em, sticky: true, it)
}

#show figure.where(kind: table): set figure.caption(position: top)
#show figure.where(kind: image): set figure(supplement: [图])
#show figure.where(kind: table): set figure(supplement: [表])
#show figure.caption: it => {
  set par(first-line-indent: 0pt, justify: false)
  set text(font: fonts.sans, size: 9.5pt, fill: luma(80))
  [#strong[#it.supplement #context it.counter.display(it.numbering)] #h(0.4em) #it.body]
}

// SQL 等代码块关闭连字并配浅灰底色圆角样式（与起步模板保持一致）
#show raw: set text(font: fonts.mono, size: 9pt, ligatures: false)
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
  set text(size: 9pt)
  table(
    columns: columns,
    align: align,
    inset: (x: 5pt, y: 4.5pt),
    stroke: none,
    table.hline(stroke: 1.2pt),
    table.header(repeat: true, ..header.map(h => text(font: fonts.sans, weight: "bold", h))),
    table.hline(stroke: 0.6pt),
    ..cells,
    table.hline(stroke: 1.2pt),
  )
}

#align(center)[
  #set par(first-line-indent: 0pt)
  #text(font: fonts.sans, size: 18pt, weight: "bold")[玩具进销存管理系统数据库设计与实现]
  #v(0.4em)
  #text(size: 10pt, fill: luma(90))[西北农林科技大学 · 《数据库综合实践》课程论文（样例）]
  #v(0.2em)
  #text(size: 9.5pt, fill: luma(90))[作者：示例学生 · 软工示例班 / 2025000000　|　指导教师：示例指导教师]
]

= 概述与需求分析

玩具进销存管理系统面向中小型玩具门店与仓库，围绕采购入库、盘存与报损、销售出库三项核心业务开展关系数据库设计与 Oracle 19c 实现。系统边界内涉及供应商（E1）和顾客（E2）两类外部实体，其顶层数据交互关系如 @fig-dfd-l0 所示，内部维护库存账目（S1）、采购记录（S2）、报损记录（S3）和销售记录（S4）四类数据存储。

#let dfd-l0-diagram() = block(width: 100%, breakable: false)[
  #set par(first-line-indent: 0pt, justify: false, leading: 0.45em)
  #set text(font: fonts.sans, size: 8.5pt, fill: rgb("#0F172A"))
  #let ext-box(code, name) = rect(
    width: 2.35cm, height: 1.55cm,
    fill: rgb("#F8FAFC"), stroke: 1.1pt + rgb("#1E293B"),
    align(center + horizon)[#strong(code) #linebreak() #strong(name)],
  )
  #let proc-box(code, name) = rect(
    width: 4.5cm, height: 2.55cm, radius: 7pt,
    fill: rgb("#EFF6FF"), stroke: 1.1pt + rgb("#1E293B"), inset: 0pt,
    stack(
      rect(
        width: 100%, height: 0.62cm, stroke: (bottom: 0.9pt + rgb("#1E293B")),
        fill: none, align(center + horizon)[#strong(code)],
      ),
      block(width: 100%, height: 1.93cm, align(center + horizon)[#text(size: 9pt, weight: "bold", name)]),
    ),
  )
  #let flow-arrow(label, dir: "right") = block(width: 3.1cm, height: 0.56cm)[
    #place(top + center, dy: -1pt, text(size: 7.4pt, fill: rgb("#1E293B"), label))
    #place(bottom + left, dy: -3pt)[
      #line(start: (0pt, 0pt), end: (3.1cm, 0pt), stroke: 0.9pt + rgb("#334155"))
    ]
    #if dir == "right" [
      #place(bottom + right, dy: 0.5pt, polygon(fill: rgb("#334155"), (0pt, 0pt), (6.5pt, 3.5pt), (0pt, 7pt)))
    ] else [
      #place(bottom + left, dy: 0.5pt, polygon(fill: rgb("#334155"), (6.5pt, 0pt), (0pt, 3.5pt), (6.5pt, 7pt)))
    ]
  ]
  #align(center)[
    #grid(
      columns: (auto, auto, auto, auto, auto),
      align: horizon,
      column-gutter: 0pt,
      ext-box("E1", "供应商"),
      stack(spacing: 4pt,
        flow-arrow("F1 采购订货单", dir: "left"),
        flow-arrow("F2 送货单与发票", dir: "right"),
        flow-arrow("F3 货款支付凭据", dir: "left"),
      ),
      proc-box("P0", "玩具进销存管理系统"),
      stack(spacing: 8pt,
        flow-arrow("F4 购货请求与货款", dir: "left"),
        flow-arrow("F5 销售小票", dir: "right"),
      ),
      ext-box("E2", "顾客"),
    )
  ]
]

#figure(
  dfd-l0-diagram(),
  caption: [玩具进销存管理系统顶层数据流程图（0 层图）],
) <fig-dfd-l0>

从图中可以看出，供应商侧承担采购订货单（F1）、送货单与发票（F2）及货款支付凭据（F3）三类单据往来，顾客侧对应购货请求与货款（F4）和销售小票（F5）。后续第二层与第三层数据流图均围绕这 5 条边界流逐级细化，保证父子图输入输出平衡。

= 概念结构与关系模式设计

系统先按采购管理、销售与报损两个业务模块绘制局部 E-R 图，消解命名与结构差异后合并为全局 E-R 图，包含供应商（Supplier）、采购单（Purchase）、玩具商品（Toy）、报损单（Damage）、销售单（Sale）和客户（Customer）六类实体，以及供货、采购明细、报损登记、购买和销售明细五类联系。将多对多联系拆分为独立明细表后，共得到 8 张满足 BCNF（含 3NF）的关系表，核心结构汇总见 @tbl-core-schema。

#figure(
  three-line-table(
    columns: (1.20fr, 0.95fr, 1.25fr, 2.55fr),
    align: (left, left, left, left),
    header: ([表名], [中文说明], [主码（PK）], [外键与业务作用]),
    ([`Supplier`], [供应商], [`SupNo`], [维护供应商联系方式（`SupPhone` 唯一）]),
    ([`Purchase`], [采购单], [`PurNo`], [外键 `SupNo` 引用 `Supplier`]),
    ([`Toy`], [玩具商品], [`ToyNo`], [记录库存量 `StockQty` 与标准售价]),
    ([`PurchaseItem`], [采购明细], [`PurNo`, `ToyNo`], [外键关联 `Purchase` 与 `Toy`，存进价与数量]),
    ([`Damage`], [报损单], [`DmgNo`], [外键 `ToyNo` 引用 `Toy`，记录报损原因]),
    ([`Customer`], [客户], [`CustNo`], [维护客户联系方式（`Phone` 唯一）]),
    ([`Sale`], [销售单], [`SaleNo`], [外键 `CustNo` 引用 `Customer`]),
    ([`SaleItem`], [销售明细], [`SaleNo`, `ToyNo`], [外键关联 `Sale` 与 `Toy`，存售价与数量]),
  ),
  caption: [核心关系模式与约束概览],
) <tbl-core-schema>

= Oracle 19c 物理实现

数据库在 Oracle 19c 环境下创建上述 8 张核心表，每张表录入 10 行贴近门店日常经营的样本数据，并建立 3 个外键索引（`idx_purchase_supno`、`idx_sale_custno`、`idx_damage_toyno`）、2 个视图（`v_toy_sales_summary`、`v_instock_toys`）、1 个补货存储过程（`sp_restock_toy`）以及 1 个销售出库扣库存触发器（`trg_si_after_insert`）。其中触发器在新增销售明细行时自动扣减对应玩具库存：

```sql
CREATE OR REPLACE TRIGGER trg_si_after_insert
AFTER INSERT ON SaleItem
FOR EACH ROW
BEGIN
    UPDATE Toy
    SET StockQty = StockQty - :NEW.Qty
    WHERE ToyNo = :NEW.ToyNo;
END trg_si_after_insert;
/
```

= 测试与总结

通过 `04_verify.sql` 汇总全部 8 张表记录数均为 10 行，查询销售汇总视图可按商品维度正确累计销售额。系统依靠主外键与 CHECK 约束拦截负库存、空名称与非法单价等异常写入，保障库存账实一致；在更大并发场景下，还需进一步结合行级锁与库存预警阈值控制超卖。
