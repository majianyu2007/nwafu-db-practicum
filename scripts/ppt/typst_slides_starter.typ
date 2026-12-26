// 16:9 Typst 汇报幻灯片起步模板（零外部依赖，跨平台字体预设）
// 视觉风格与 scripts/ppt/build_pptx.py 保持一致：
//   - 大字号后排可读（正文 16pt、表格 14–15pt、标题 24–28pt、封面/封底横幅 34–38pt）
//   - 不在页面写“建议用时”、不放“本页要点”底条、不画虚线空白截图框
//
// 跨平台编译命令：
//   macOS（默认）: typst compile scripts/ppt/typst_slides_starter.typ /tmp/nwafu-slides.pdf
//   Windows:      typst compile --input platform=windows scripts/ppt/typst_slides_starter.typ /tmp/nwafu-slides.pdf
//   Linux:        typst compile --input platform=linux scripts/ppt/typst_slides_starter.typ /tmp/nwafu-slides.pdf
//   思源字体:      typst compile --input platform=source-han scripts/ppt/typst_slides_starter.typ /tmp/nwafu-slides.pdf

#let platform = sys.inputs.at("platform", default: "macos")

#let font-presets = (
  macos: (
    sans: ((name: "Helvetica Neue", covers: "latin-in-cjk"), "Arial", "PingFang SC", "Heiti SC"),
    mono: ("Menlo", "DejaVu Sans Mono", "PingFang SC"),
  ),
  windows: (
    sans: ((name: "Arial", covers: "latin-in-cjk"), "Microsoft YaHei", "SimHei"),
    mono: ("Consolas", "DejaVu Sans Mono", "Microsoft YaHei"),
  ),
  linux: (
    sans: ((name: "Liberation Sans", covers: "latin-in-cjk"), "DejaVu Sans", "Noto Sans CJK SC"),
    mono: ("DejaVu Sans Mono", "Noto Sans CJK SC"),
  ),
  source-han: (
    sans: ((name: "Helvetica Neue", covers: "latin-in-cjk"), "Arial", "DejaVu Sans", "Source Han Sans SC"),
    mono: ("DejaVu Sans Mono", "Source Han Sans SC"),
  ),
)

#let fonts = font-presets.at(platform, default: font-presets.macos)
#let font-sans = fonts.sans
#let font-mono = fonts.mono

#let c-bg = rgb("#FFFFFF")
#let c-primary = rgb("#1B5E20")
#let c-primary-dark = rgb("#144618")
#let c-primary-soft = rgb("#E8F5E9")
#let c-accent = rgb("#B7791F")
#let c-ink = rgb("#1E293B")
#let c-body = rgb("#334155")
#let c-muted = rgb("#475569")
#let c-card = rgb("#F8FAFC")
#let c-border = rgb("#CBD5E1")
#let c-warn-bg = rgb("#FFF7ED")
#let c-warn = rgb("#C2410C")

#let slide-total = 8
#let deck-title = "教学实验室耗材申领与库存管理系统"
#let school-header = "西北农林科技大学 · 《数据库综合实践》课程汇报"

#set document(title: deck-title)
#set page(
  width: 29.7cm,
  height: 16.70625cm, // 精确 16:9
  margin: (top: 1.25cm, bottom: 1.05cm, left: 1.35cm, right: 1.35cm),
  fill: c-bg,
  header: none,
  footer: context {
    let p = counter(page).get().first()
    if p > 1 and p < slide-total [
      #align(right + bottom, text(font: font-sans, size: 12pt, weight: "bold", fill: c-muted)[#p / #slide-total])
    ]
  },
)

#set text(
  font: font-sans,
  size: 16pt,
  fill: c-body,
  lang: "zh",
  region: "cn",
  cjk-latin-spacing: auto,
)

#set par(leading: 0.65em, spacing: 0.65em, justify: false)

#show raw: set text(font: font-mono, size: 12.5pt, ligatures: false)

// 内容页统一顶部标题栏（大字号、不写时长、不加底条）
#let slide-head(section, title) = {
  place(top + left, dx: -1.35cm, dy: -1.25cm, rect(width: 29.7cm, height: 0.16cm, fill: c-primary))
  text(size: 14pt, weight: "bold", fill: c-primary)[#section]
  v(-0.25em)
  text(size: 24pt, weight: "bold", fill: c-ink)[#title]
  v(0.2em)
  box(width: 100%, height: 2pt, fill: c-border)[
    #align(left, rect(width: 4.2cm, height: 3.5pt, fill: c-primary))
  ]
  v(0.55cm)
}

// 简洁表格（14.5pt 正文，15.5pt 表头）
#let defense-table(columns: auto, align: left + horizon, inset: (x: 10pt, y: 9pt), header: (), ..rows) = {
  let cells = rows.pos().map(r => if type(r) == array { r } else { (r,) }).flatten()
  set text(size: 14pt)
  table(
    columns: columns,
    align: align,
    inset: inset,
    fill: (x, y) => if y == 0 { c-primary } else if calc.odd(y) { c-card } else { white },
    stroke: (x, y) => (
      bottom: if y == 0 { 1.5pt + c-primary } else { 0.6pt + c-border },
      top: none, left: none, right: none,
    ),
    table.header(..header.map(h => text(size: 15pt, weight: "bold", fill: white, h))),
    ..cells,
  )
}

// ============================================================
// 第 1 页：封面（全宽深绿横幅）
// ============================================================
#page(margin: 0cm)[
  #rect(width: 100%, height: 0.16cm, fill: c-primary)
  #pad(x: 1.4cm, top: 0.6cm, bottom: 0.35cm)[
    #text(size: 17pt, weight: "bold", fill: c-primary)[#school-header]
  ]
  #rect(width: 100%, height: 1.2pt, fill: c-primary)
  #v(1.6cm)
  #block(width: 100%, fill: c-primary, inset: (x: 1.6cm, y: 1.9cm))[
    #align(center)[
      #text(size: 36pt, weight: "bold", fill: white)[#deck-title]
      #v(0.45cm)
      #text(size: 19pt, fill: c-primary-soft)[面向学院实验教学场景的关系建模与 Oracle 19c 实现]
    ]
  ]
  #rect(width: 100%, height: 0.2cm, fill: c-accent)
  #v(1.0cm)
  #align(center)[
    #set text(size: 17pt, fill: c-ink)
    #text(weight: "bold", fill: c-muted)[汇报人：] 姓名 · 班级 / 学号
    #v(0.35cm)
    #text(weight: "bold", fill: c-muted)[指导教师：] 教师姓名
    #v(0.35cm)
    #text(weight: "bold", fill: c-muted)[运行环境：] Oracle 19c（orcl / AL32UTF8）
  ]
]

// ============================================================
// 第 2 页：选题背景与范围
// ============================================================
#pagebreak()
#slide-head("01 · 选题背景与范围", "手工登记容易超领错账，用数据库约束拦住")

#text(size: 17pt, fill: c-body)[聚焦中小型实验室日常耗材流转，不做前端页面，把校验规则写进数据库层。]
#v(0.55cm)

#grid(
  columns: (1fr, 1fr, 1fr),
  column-gutter: 0.65cm,
  ..(("领用不查库存", "手工填写纸质领用单，库存余量全靠管理员估算。"),
     ("月底难对账", "申领单与出入库本分开记录，盘点时经常漏算。"),
     ("容易重复审批", "同一张单子被反复确认或扣成负数，事后难查。")).enumerate().map(((i, pair)) => {
    let accent = if calc.even(i) { c-primary } else { c-accent }
    block(
      width: 100%,
      height: 6.4cm,
      fill: c-card,
      stroke: (top: 3.5pt + accent, rest: 0.75pt + c-border),
      inset: 16pt,
    )[
      #v(0.6cm)
      #text(size: 19pt, weight: "bold", fill: c-ink)[#pair.at(0)]
      #v(0.45cm)
      #text(size: 16pt, fill: c-body)[#pair.at(1)]
    ]
  }),
)

#v(0.65cm)
#block(
  width: 100%,
  fill: c-primary-soft,
  stroke: (left: 4pt + c-primary, rest: 0.75pt + c-border),
  inset: (x: 16pt, y: 14pt),
)[
  - *角色范围*：教师/学生申领人、实验管理员、部门审核员三类角色。
  - *数据规模*：设计 6 张核心关系表，每表录入 10–20 行真实业务样本。
]

// ============================================================
// 第 3 页：需求分析
// ============================================================
#pagebreak()
#slide-head("02 · 需求分析", "三层数据流程图理清流向，配齐五类数据字典")

#grid(
  columns: (0.9fr, 1.3fr),
  column-gutter: 0.85cm,
  [
    #grid(
      columns: (1fr, 1fr),
      column-gutter: 0.4cm,
      block(width: 100%, fill: c-card, stroke: (top: 3.5pt + c-primary, rest: 0.75pt + c-border), inset: 14pt)[
        #align(center)[
          #text(size: 28pt, weight: "bold", fill: c-primary)[3 层]
          #v(0.15cm)
          #text(size: 14pt, fill: c-muted)[顶层 / 0 层 / 细化]
        ]
      ],
      block(width: 100%, fill: c-card, stroke: (top: 3.5pt + c-primary, rest: 0.75pt + c-border), inset: 14pt)[
        #align(center)[
          #text(size: 28pt, weight: "bold", fill: c-primary)[5 类]
          #v(0.15cm)
          #text(size: 14pt, fill: c-muted)[DI · DS · F · P · S]
        ]
      ],
    )
    #v(0.7cm)
    - *无孤立流*：每条数据流至少一端连处理逻辑 P，避免外部实体直连存储。
    - *读写分明*：数据存储 S 区分查询与更新扣减方向。
    - *字段对齐*：DI 的类型和长度与后续建表脚本逐项一致。
  ],
  [
    #block(width: 100%, fill: c-card, stroke: 0.75pt + c-border, inset: 16pt)[
      #align(center, text(size: 16.5pt, weight: "bold", fill: c-primary)[核心业务链路（L1 简化视图）])
      #v(0.35cm)
      #for (idx, item) in (
        ("P1 耗材申领登记", "申领人提交 → 写入 t_apply 与 t_apply_item", false),
        ("P2 审批与库存核验", "读取 t_consumable 余量并锁住单据状态", true),
        ("P3 出库扣减与记账", "更新库存余量，同步追加 t_stock_log 流水", false),
        ("P4 低库存预警查询", "筛选 stock_qty < safe_qty，提醒管理员补货", false),
      ).enumerate() {
        let bg = if item.at(2) { c-primary } else { white }
        let fg = if item.at(2) { white } else { c-ink }
        let sg = if item.at(2) { c-primary-soft } else { c-muted }
        block(width: 100%, fill: bg, stroke: 1.2pt + c-primary, radius: 4pt, inset: (x: 12pt, y: 11pt))[
          #align(center)[
            #text(size: 16pt, weight: "bold", fill: fg)[#item.at(0)]
            #v(0.12cm)
            #text(size: 14pt, fill: sg)[#item.at(1)]
          ]
        ]
        if idx < 3 {
          align(center, text(size: 16pt, weight: "bold", fill: c-accent)[▼])
        }
      }
    ]
  ],
)

// ============================================================
// 第 4 页：概念设计
// ============================================================
#pagebreak()
#slide-head("03 · 概念设计", "合并各子业务 E-R 图，处理三类常见冲突")

#grid(
  columns: (0.95fr, 1.25fr),
  column-gutter: 0.85cm,
  [
    #text(size: 18pt, weight: "bold", fill: c-primary)[全局 E-R 合并要点]
    #v(0.45cm)
    - *属性冲突*：申请日期和流水时间统一为 `DATE` / `TIMESTAMP`。
    - *命名冲突*：不同视图里的耗材编号统一叫 `item_id`。
    - *结构冲突*：申领单和耗材是多对多关系，单独抽成联系实体并挂 `req_qty`。
    - *冗余取舍*：`stock_qty` 留在耗材表方便查询，由触发器和过程保证一致。
  ],
  [
    #block(width: 100%, fill: c-card, stroke: (top: 3.5pt + c-primary, rest: 0.75pt + c-border), inset: 16pt)[
      #text(size: 17pt, weight: "bold", fill: c-primary)[核心实体与联系]
      #v(0.35cm)
      #for pair in (
        ("t_dept — 归属 — t_user（1:n）", "一个学院部门包含多名教师或学生账号。"),
        ("t_user — 提交 — t_apply（1:n）", "同一申领人可发起多张申领单。"),
        ("t_apply — 明细 — t_consumable（m:n）", "拆出 t_apply_item，记录单项申领数量。"),
        ("t_consumable — 记录 — t_stock_log（1:n）", "每次入库或出库追加一条流水记录。"),
      ) {
        block(width: 100%, fill: white, stroke: 0.75pt + c-border, inset: (x: 12pt, y: 11pt))[
          #text(size: 15pt, weight: "bold", fill: c-ink)[#pair.at(0)]
          #v(0.15cm)
          #text(size: 14pt, fill: c-body)[#pair.at(1)]
        ]
        v(0.28cm)
      }
    ]
  ],
)

// ============================================================
// 第 5 页：逻辑与物理设计
// ============================================================
#pagebreak()
#slide-head("04 · 逻辑与物理设计", "6 张核心表均满足 3NF，按常用查询建视图和索引")

#text(size: 16.5pt, fill: c-body)[主码与外码按 E-R 映射规则确定，PK 与 UNIQUE 自动建唯一索引，不重复建立。]
#v(0.45cm)

#defense-table(
  columns: (1.05fr, 2.3fr, 1.95fr, 0.75fr),
  align: (left + horizon, left + horizon, left + horizon, center + horizon),
  header: ("表名", "主码 / 外码 / 检查约束", "设计要点", "样本量"),
  (text(weight: "bold")[t_dept], "dept_id (PK), dept_name (NN, UQ)", "3NF · 消除部门位置重复", "10 行"),
  (text(weight: "bold")[t_user], "user_id (PK), dept_id (FK), role_code (CK)", "3NF · 部门外键引用 t_dept", "18 行"),
  (text(weight: "bold")[t_consumable], "item_id (PK), stock_qty / safe_qty >= 0", "3NF · 余量与预警阈值非负", "16 行"),
  (text(weight: "bold")[t_apply], "apply_id (PK), user_id (FK), status (CK)", "3NF · 状态受 CHECK 限制", "15 行"),
  (text(weight: "bold")[t_apply_item], "(apply_id, item_id) (PK/FK), req_qty > 0", "3NF · 拆分 m:n 多值明细", "20 行"),
  (text(weight: "bold")[t_stock_log], "log_id (PK), item_id (FK), log_time (NN)", "3NF · 流水只追加不覆盖", "20 行"),
)

#v(0.35cm)
#text(size: 14.5pt, fill: c-muted)[外模式视图：v_apply_detail、v_low_stock   |   组合索引：idx_apply_user_status、idx_stock_log_item_time]

// ============================================================
// 第 6 页：Oracle 19c 实现
// ============================================================
#pagebreak()
#slide-head("05 · Oracle 19c 实现", "行级锁审批过程配合触发器，防止超领和重复审批")

#grid(
  columns: (1.42fr, 0.92fr),
  column-gutter: 0.7cm,
  [
    #block(width: 100%, fill: c-primary-dark, inset: (x: 12pt, y: 8pt))[
      #text(font: font-mono, size: 13.5pt, weight: "bold", fill: white)[SQL · p_approve_issue.sql]
    ]
    #block(width: 100%, fill: c-ink, inset: (x: 14pt, y: 12pt))[
      #set text(font: font-mono, size: 11.8pt, fill: rgb("#F1F5F9"))
      #raw(lang: "sql", block: true,
"CREATE OR REPLACE PROCEDURE p_approve_issue(
  p_apply_id IN t_apply.apply_id%TYPE
) AS
  v_status t_apply.status%TYPE;
BEGIN
  SELECT status INTO v_status FROM t_apply
   WHERE apply_id = p_apply_id FOR UPDATE;
  IF v_status <> 'PENDING' THEN
    RAISE_APPLICATION_ERROR(-20002, '单据已处理');
  END IF;
  FOR r IN (SELECT item_id, req_qty FROM t_apply_item
             WHERE apply_id = p_apply_id) LOOP
    UPDATE t_consumable
       SET stock_qty = stock_qty - r.req_qty
     WHERE item_id = r.item_id;
    INSERT INTO t_stock_log(log_id, item_id, change_qty)
    VALUES (seq_log.NEXTVAL, r.item_id, -r.req_qty);
  END LOOP;
  UPDATE t_apply SET status = 'ISSUED'
   WHERE apply_id = p_apply_id;
  COMMIT;
END;
/")
    ]
  ],
  [
    #text(size: 18pt, weight: "bold", fill: c-primary)[关键防错设计]
    #v(0.35cm)
    #for (i, item) in (
      ("防止重复审批", "入口用 SELECT ... FOR UPDATE 锁住申领单，非待审状态立刻报错。"),
      ("触发器兜底", "trg_stock_guard 在更新前检查新库存，小于 0 就抛 ORA-20001。"),
      ("整单同时回滚", "扣减中途任一明细超领，整笔事务回滚，避免只扣一半。"),
    ).enumerate() {
      let ac = if calc.even(i) { c-primary } else { c-accent }
      block(width: 100%, fill: c-card, stroke: (left: 4pt + ac, rest: 0.75pt + c-border), inset: (x: 13pt, y: 12pt))[
        #text(size: 16pt, weight: "bold", fill: c-ink)[#item.at(0)]
        #v(0.2cm)
        #text(size: 14.5pt, fill: c-body)[#item.at(1)]
      ]
      v(0.32cm)
    }
  ],
)

// ============================================================
// 第 7 页：测试与验证
// ============================================================
#pagebreak()
#slide-head("06 · 测试与验证", "覆盖正常出库流程与三类异常报错拦截")

#grid(
  columns: (0.9fr, 1.35fr),
  column-gutter: 0.85cm,
  [
    #text(size: 18pt, weight: "bold", fill: c-primary)[测试用例安排]
    #v(0.45cm)
    - *正常出库*：调用 `p_approve_issue(101)`，确认状态变成 `ISSUED`，库存和流水一起更新。
    - *视图检查*：查 `v_low_stock`，低于安全库存的耗材马上列出。
    - *回滚检查*：超领失败后复查库存表和流水表，行数保持不变。
    - *样本边界*：当前每表 10–20 行，只验证逻辑和约束正确性。
  ],
  [
    #block(width: 100%, fill: c-card, stroke: (top: 3.5pt + c-primary, rest: 0.75pt + c-border), inset: 16pt)[
      #text(size: 17pt, weight: "bold", fill: c-primary)[预期与验证结果对照]
      #v(0.35cm)
      #for item in (
        ("正常审批出库（apply_id = 101）", "2 种耗材扣减成功，流水新增 2 条，单据改为 ISSUED。", false),
        ("ORA-02291 · 未找到父关键字", "插入不存在的 item_id = 999，被外码约束拒绝。", true),
        ("ORA-02290 · 违反检查约束条件", "插入 req_qty = 0，被 CHECK (req_qty > 0) 拦截。", true),
        ("ORA-20001 · 库存不足，禁止出库", "申领量大于库存时触发器报错，事务整体回滚。", true),
      ) {
        let bg = if item.at(2) { c-warn-bg } else { white }
        let bd = if item.at(2) { c-warn } else { c-border }
        let lc = if item.at(2) { c-warn } else { c-ink }
        block(width: 100%, fill: bg, stroke: (left: if item.at(2) { 4pt + c-warn } else { 0.75pt + c-border }, rest: 0.75pt + bd), inset: (x: 12pt, y: 11pt))[
          #text(size: 15pt, weight: "bold", fill: lc)[#item.at(0)]
          #v(0.12cm)
          #text(size: 14pt, fill: c-body)[#item.at(1)]
        ]
        v(0.28cm)
      }
    ]
  ],
)

// ============================================================
// 第 8 页：封底致谢（镜像封面横幅）
// ============================================================
#page(margin: 0cm)[
  #rect(width: 100%, height: 0.16cm, fill: c-primary)
  #pad(x: 1.4cm, top: 0.6cm, bottom: 0.35cm)[
    #text(size: 17pt, weight: "bold", fill: c-primary)[#school-header]
  ]
  #rect(width: 100%, height: 1.2pt, fill: c-primary)
  #v(2.1cm)
  #block(width: 100%, fill: c-primary, inset: (x: 1.6cm, y: 2.1cm))[
    #align(center)[
      #text(size: 42pt, weight: "bold", fill: white)[请各位老师批评指正！]
      #v(0.4cm)
      #text(size: 19pt, fill: c-primary-soft)[感谢聆听，欢迎提问交流]
    ]
  ]
  #rect(width: 100%, height: 0.2cm, fill: c-accent)
  #v(1.0cm)
  #align(center)[
    #set text(size: 17pt, fill: c-ink)
    #text(weight: "bold", fill: c-muted)[汇报人：] 姓名 · 班级 / 学号
    #v(0.35cm)
    #text(weight: "bold", fill: c-muted)[指导教师：] 教师姓名
  ]
]
