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
#show raw: set text(font: fonts.mono, size: 9pt, ligatures: false)

#align(center)[
  #set par(first-line-indent: 0pt)
  #text(font: fonts.sans, size: 18pt, weight: "bold")[玩具进销存管理系统数据库设计与实现]
  #v(0.4em)
  #text(size: 10pt, fill: luma(90))[西北农林科技大学 · 《数据库综合实践》课程论文（样例）]
  #v(0.2em)
  #text(size: 9.5pt, fill: luma(90))[作者：示例学生 · 软工示例班 / 2025000000　|　指导教师：示例指导教师]
]

= 概述与需求分析

玩具进销存管理系统面向中小型玩具门店与仓库，围绕采购入库、盘存与报损、销售出库三项核心业务开展关系数据库设计与 Oracle 19c 实现。系统涉及供应商、顾客两类外部实体，维护库存账目（S1）、采购记录（S2）、报损记录（S3）和销售记录（S4）四类数据存储。

= 概念结构与关系模式设计

系统经局部 E-R 图合并后形成全局 E-R 图，共包含供应商（Supplier）、采购单（Purchase）、玩具商品（Toy）、报损单（Damage）、销售单（Sale）和客户（Customer）六类实体，以及供货、采购明细、报损登记、购买和销售明细五类联系。拆分多对多联系后映射为 8 张满足第三范式（3NF）的关系表。

= Oracle 19c 物理实现

数据库在 Oracle 19c 环境下创建 8 张核心表，每张表录入 10 行真实业务样本，并建立 3 个外键索引（`idx_purchase_supno`、`idx_sale_custno`、`idx_damage_toyno`）、2 个视图（`v_toy_sales_summary`、`v_instock_toys`）、1 个补货存储过程（`sp_restock_toy`）以及 1 个销售出库扣库存触发器（`trg_si_after_insert`）。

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

通过 `04_verify.sql` 汇总全部 8 张表记录数均为 10 行，查询销售汇总视图可按金额正确统计。系统依赖主外键与 CHECK 约束拦截非法数据，确保库存与账目一致。
