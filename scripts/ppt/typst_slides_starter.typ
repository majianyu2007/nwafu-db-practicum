// 16:9 Typst 汇报幻灯片起步模板（零外部 @preview 依赖，跨平台零警告）
// 用途：当用户明确选择 Typst 产出《数据库综合实践》5 分钟答辩幻灯片时使用。
// 默认交付仍为可编辑 .pptx（见 references/ppt/README.md）；本文件提供轻量离线 PDF 备选。
//
// 跨平台字体预设（与 templates/typst/starter.typ 保持同一 sys.inputs 约定）：
//   macOS（默认）: typst compile scripts/ppt/typst_slides_starter.typ /tmp/nwafu-ppt-test.pdf
//   Windows:      typst compile --input platform=windows scripts/ppt/typst_slides_starter.typ /tmp/nwafu-ppt-test.pdf
//   Linux:        typst compile --input platform=linux scripts/ppt/typst_slides_starter.typ /tmp/nwafu-ppt-test.pdf
//   思源字体:      typst compile --input platform=source-han scripts/ppt/typst_slides_starter.typ /tmp/nwafu-ppt-test.pdf

#let platform = sys.inputs.at("platform", default: "macos")

#let font-presets = (
  macos: (
    serif: ((name: "Times New Roman", covers: "latin-in-cjk"), "Songti SC", "STSong"),
    sans: ((name: "Helvetica Neue", covers: "latin-in-cjk"), "Arial", "PingFang SC", "Heiti SC"),
    mono: ("Menlo", "DejaVu Sans Mono", "PingFang SC"),
  ),
  windows: (
    serif: ((name: "Times New Roman", covers: "latin-in-cjk"), "SimSun"),
    sans: ((name: "Arial", covers: "latin-in-cjk"), "Microsoft YaHei", "SimHei"),
    mono: ("Consolas", "DejaVu Sans Mono", "Microsoft YaHei"),
  ),
  linux: (
    serif: ((name: "Liberation Serif", covers: "latin-in-cjk"), "Noto Serif CJK SC"),
    sans: ((name: "Liberation Sans", covers: "latin-in-cjk"), "DejaVu Sans", "Noto Sans CJK SC"),
    mono: ("DejaVu Sans Mono", "Noto Sans CJK SC"),
  ),
  source-han: (
    serif: ((name: "Times New Roman", covers: "latin-in-cjk"), "Source Han Serif SC"),
    sans: ((name: "Helvetica Neue", covers: "latin-in-cjk"), "Arial", "DejaVu Sans", "Source Han Sans SC"),
    mono: ("DejaVu Sans Mono", "Source Han Sans SC"),
  ),
)

#let fonts = font-presets.at(platform, default: font-presets.macos)
#let font-sans = fonts.sans
#let font-mono = fonts.mono

// 克制学术配色（白底 + 深灰正文 + 墨蓝主色 + 浅灰辅助）
#let c-bg = rgb("#FFFFFF")
#let c-ink = rgb("#1F2933")
#let c-muted = rgb("#5B6670")
#let c-accent = rgb("#1D4E6E")
#let c-accent-soft = rgb("#EEF4F8")
#let c-line = rgb("#D5DCE2")
#let c-warn = rgb("#9A5B13")

#let slide-total = 8
#let deck-title = "[选题名称] 数据库设计与 Oracle 19c 实现"
#let deck-meta = "西北农林科技大学《数据库综合实践》汇报  ·  Oracle 19c / PL/SQL Developer"

#set document(title: deck-title)
#set page(
  width: 29.7cm,
  height: 16.70625cm, // 精确 16:9
  margin: (top: 1.55cm, bottom: 1.15cm, left: 1.6cm, right: 1.6cm),
  fill: c-bg,
  header: none,
  footer: context {
    let p = counter(page).get().first()
    if p > 1 [
      #line(length: 100%, stroke: 0.5pt + c-line)
      #v(0.18em)
      #grid(
        columns: (1fr, auto),
        align: (left + horizon, right + horizon),
        text(font: font-sans, size: 8.5pt, fill: c-muted)[#deck-title],
        text(font: font-sans, size: 8.5pt, fill: c-muted)[#p / #slide-total],
      )
    ]
  },
)

#set text(
  font: font-sans,
  size: 13pt,
  fill: c-ink,
  lang: "zh",
  region: "cn",
  cjk-latin-spacing: auto,
)

#set par(leading: 0.65em, spacing: 0.65em, justify: false)

#show raw: set text(font: font-mono, size: 10.5pt, ligatures: false)
#show raw.where(block: true): it => {
  block(
    width: 100%,
    fill: rgb("#F6F8FA"),
    stroke: (left: 2.5pt + c-accent, rest: 0.5pt + c-line),
    inset: (x: 10pt, y: 8pt),
    radius: (right: 2pt),
    it,
  )
}

// 统一幻灯片标题头（结论式标题 + 右上角时长提示）
#let slide-head(section, title, pace: "") = {
  grid(
    columns: (1fr, auto),
    align: (left + bottom, right + bottom),
    [
      #text(size: 9.5pt, weight: "bold", fill: c-accent)[#section]
      #v(-0.4em)
      #text(size: 21pt, weight: "bold", fill: c-ink)[#title]
    ],
    if pace != "" {
      text(size: 9.5pt, fill: c-muted)[建议用时 #pace]
    },
  )
  v(0.25em)
  line(length: 100%, stroke: 1.2pt + c-accent)
  v(0.55em)
}

// 底部单行要点条（保持克制，不堆叠多余卡片）
#let takeaway-strip(body) = {
  v(1fr)
  block(
    width: 100%,
    fill: c-accent-soft,
    stroke: (left: 3pt + c-accent),
    inset: (x: 10pt, y: 6pt),
    text(size: 11pt, fill: c-ink)[#body],
  )
}

// 图片/截图占位框（正式汇报替换为 #image("assets/...", width: 100%)）
#let asset-frame(label, detail, height: 9.5cm) = {
  box(
    width: 100%,
    height: height,
    fill: rgb("#FAFBFC"),
    stroke: (dash: "dashed", paint: c-line, thickness: 1pt),
    radius: 3pt,
    align(center + horizon)[
      #text(size: 13pt, weight: "bold", fill: c-accent)[#label]
      #v(0.35em)
      #text(size: 10pt, fill: c-muted)[#detail]
    ],
  )
}

// 简洁三线表
#let compact-table(columns: auto, align: left + horizon, inset: (x: 7pt, y: 4.5pt), header: (), ..rows) = {
  let cells = rows.pos().map(r => if type(r) == array { r } else { (r,) }).flatten()
  set text(size: 10pt)
  table(
    columns: columns,
    align: align,
    inset: inset,
    stroke: none,
    table.hline(stroke: 1.2pt + c-accent),
    table.header(..header.map(h => text(weight: "bold", fill: c-accent, h))),
    table.hline(stroke: 0.6pt + c-line),
    ..cells,
    table.hline(stroke: 1.2pt + c-accent),
  )
}

// ============================================================
// 第 1 页：封面（~15 s）
// ============================================================
#page(margin: (x: 2.2cm, y: 2.2cm))[
  #v(1.6cm)
  #line(length: 2.6cm, stroke: 3.5pt + c-accent)
  #v(0.6cm)
  #text(size: 32pt, weight: "bold", fill: c-ink)[#deck-title]
  #v(0.45cm)
  #text(size: 15pt, fill: c-muted)[[一句具体业务场景说明，例如：覆盖预约、发放与核销的数据管理]]
  #v(1fr)
  #line(length: 100%, stroke: 0.6pt + c-line)
  #v(0.35cm)
  #grid(
    columns: (1fr, auto),
    text(size: 11.5pt, fill: c-muted)[汇报人：[姓名]  ·  学号：[学号占位]  ·  指导教师：[教师占位]],
    text(size: 11pt, weight: "bold", fill: c-accent)[Oracle 19c · orcl · AL32UTF8],
  )
]

// ============================================================
// 第 2 页：选题背景与核心业务需求（~30 s）
// ============================================================
#slide-head("01 · 选题背景", "[用结论句概括要解决的具体数据管理痛点]", pace: "30 s")

#grid(
  columns: (1.15fr, 0.85fr),
  column-gutter: 1.1cm,
  [
    #text(size: 12pt, weight: "bold", fill: c-accent)[原有流程问题]
    - [痛点 1：如手工登记导致编号重复或状态不一致]
    - [痛点 2：如跨表核对依赖人工，统计容易漏算]
    - [痛点 3：如权限与修改痕迹缺失，难追溯]

    #v(0.8cm)
    #text(size: 12pt, weight: "bold", fill: c-accent)[本次实践范围]
    - 核心定位：以数据库设计为主，不做前端界面
    - 角色覆盖：[角色 A] / [角色 B] / [管理员]
    - 关键约束：每表 10–20 行真实业务数据
  ],
  [
    #block(
      width: 100%,
      fill: c-accent-soft,
      inset: 12pt,
      radius: 3pt,
      [
        #text(size: 11.5pt, weight: "bold", fill: c-accent)[交付闭环概览]
        #v(0.4em)
        #compact-table(
          columns: (0.9fr, 1.3fr),
          header: ([阶段], [关键产物]),
          ([需求分析], [三层 DFD + 五类 DD]),
          ([概念设计], [分 E-R → 全局 E-R]),
          ([逻辑/物理], [关系模式 · 3NF · 视图 · 索引]),
          ([Oracle 实施], [表/约束/数据/过程/触发器]),
        )
      ],
    )
  ],
)

#takeaway-strip[本页讲清：题目规模适中、业务边界明确，重点落在关系建模与库内一致性控制。]

// ============================================================
// 第 3 页：需求分析（~40 s）
// ============================================================
#pagebreak()
#slide-head("02 · 需求分析", "三层 DFD 边界清楚，五类数据字典一一对应", pace: "40 s")

#asset-frame(
  "顶层 / 细化 DFD 示意图占位",
  "正式汇报替换为 scripts/edraw/ 导出的 SVG 或高清 PNG：#image(\"assets/dfd_l1.svg\", width: 100%)",
  height: 6.0cm,
)

#v(0.3cm)
#compact-table(
  columns: (0.8fr, 0.7fr, 1.6fr, 1.3fr),
  align: (left, center, left, left),
  inset: (x: 7pt, y: 3.8pt),
  header: ([DD 类别], [示例编号], [记录核心], [对应校验]),
  ([数据项 DI], [`DI-1`], [类型、长度、取值范围], [与建表字段一致]),
  ([数据结构 DS], [`DS-1`], [复用公共字段组], [引用已定义 `DI`]),
  ([数据流 F], [`F1`], [来源、去向、流量], [均有一端接 `P`]),
  ([处理逻辑 P], [`P1.1`], [仅写最底层基本处理], [无黑洞/无源流]),
  ([数据存储 S], [`S1`], [组成与关联处理], [读写方向 `S→P`/`P→S`]),
)

// ============================================================
// 第 4 页：概念设计（~40 s）
// ============================================================
#pagebreak()
#slide-head("03 · 概念设计", "自底向上合并分 E-R，消解三类冲突", pace: "40 s")

#grid(
  columns: (1.55fr, 0.85fr),
  column-gutter: 0.9cm,
  [
    #asset-frame(
      "全局 E-R 图占位（Chen 氏表示法）",
      "替换为 #image(\"assets/er_global.svg\", width: 100%)；主码下划线，标清 1:1 / 1:n / m:n 基数",
      height: 10.1cm,
    )
    #v(0.15em)
    #text(size: 8.5pt, fill: c-muted)[来源：整理自课程论文概念设计章节（Edraw 7.0 原生 `.edx` 导出）]
  ],
  [
    #text(size: 12pt, weight: "bold", fill: c-accent)[冲突消解摘要]
    #v(0.2em)
    - *属性冲突*：[例如：日期统一为 `DATE`]
    - *命名冲突*：[例如：统一编号命名]
    - *结构冲突*：[例如：某实体合并/拆出]

    #v(0.6cm)
    #text(size: 12pt, weight: "bold", fill: c-accent)[冗余取舍]
    #v(0.2em)
    - [说明是否保留冗余字段；如保留，由触发器或约束同步维护]

    #v(0.6cm)
    #text(size: 12pt, weight: "bold", fill: c-accent)[核心联系]
    #v(0.2em)
    - [示例：`实体 A — 联系 — 实体 B`（`m:n`）]
    - [示例：`实体 C — 联系 — 实体 D`（`1:n`）]
  ],
)

// ============================================================
// 第 5 页：逻辑与物理设计（~45 s）
// ============================================================
#pagebreak()
#slide-head("04 · 逻辑与物理设计", "核心模式均达 3NF，并按查询特征配置视图与索引", pace: "45 s")

#compact-table(
  columns: (1.05fr, 1.75fr, 0.95fr, 0.9fr),
  header: ([关系模式], [主要属性与约束], [函数依赖亮点], [范式]),
  ([`t_parent`], [`parent_id` (PK), `name` (NN)], [`parent_id -> ...`], [3NF]),
  ([`t_child`], [`child_id` (PK), `parent_id` (FK)], [无传递依赖], [3NF]),
  ([`t_rel`], [`(a_id, b_id)` (PK/FK), `created_at`], [`m:n` 拆独立表], [3NF]),
)

#v(0.55cm)
#grid(
  columns: (1fr, 1fr),
  column-gutter: 0.9cm,
  [
    #text(size: 12pt, weight: "bold", fill: c-accent)[外模式视图（View）]
    - `v_[role_query]`：简化多表连接，隔离敏感列
    - `v_[active_list]`：带 `WITH CHECK OPTION` 约束写入范围
  ],
  [
    #text(size: 12pt, weight: "bold", fill: c-accent)[物理索引（Index）]
    - 高频 `WHERE` / 外键 `JOIN` / `ORDER BY` 列建 B+树索引
    - `PK` 与 `UNIQUE` 已自动建唯一索引，不重复创建
  ],
)

#takeaway-strip[3NF 核查要点：先找候选码与基本函数依赖集，消除部分依赖与传递依赖；必要时说明分解无损连接。]

// ============================================================
// 第 6 页：Oracle 19c 实施亮点（~45 s）
// ============================================================
#pagebreak()
#slide-head("05 · Oracle 19c 实施", "约束、真实数据与核心 PL/SQL 对象均在库内落地", pace: "45 s")

#grid(
  columns: (0.85fr, 1.45fr),
  column-gutter: 0.9cm,
  [
    #text(size: 12pt, weight: "bold", fill: c-accent)[对象与数据规模]
    #v(0.2em)
    #compact-table(
      columns: (1.2fr, 0.8fr),
      align: (left, center),
      header: ([交付项], [规模/状态]),
      ([核心表与约束], [`[N]` 张表]),
      ([真实数据量], [每表 10–20 行]),
      ([索引 / 视图], [`[I]` / `[V]` 个]),
      ([存储过程], [`[P]` 个（含异常）]),
      ([触发器], [`[T]` 个]),
    )
    #v(0.45cm)
    #text(size: 10.5pt, fill: c-muted)[建表按父子顺序执行，脚本末尾显式 `COMMIT;`，PL/SQL 对象后带独立行 `/`。]
  ],
  [
    #text(size: 11.5pt, weight: "bold", fill: c-accent)[核心触发器 / 存储过程片段示例（替换实际代码）]
    ```sql
    CREATE OR REPLACE TRIGGER trg_demo_check
      BEFORE INSERT ON t_rel
      FOR EACH ROW
    DECLARE
      v_cnt NUMBER;
    BEGIN
      -- 示例：校验业务条件，违规抛出自定义错误
      SELECT COUNT(*) INTO v_cnt FROM t_parent
       WHERE parent_id = :NEW.parent_id;
      IF v_cnt = 0 THEN
        RAISE_APPLICATION_ERROR(-20001, '父记录不存在');
      END IF;
    END;
    /
    ```
  ],
)

// ============================================================
// 第 7 页：PL/SQL Developer 运行效果与验证（~45 s）
// ============================================================
#pagebreak()
#slide-head("06 · 测试与验证", "覆盖正常路径、约束拦截与触发器联动", pace: "45 s")

#grid(
  columns: (1.15fr, 1.15fr),
  column-gutter: 0.7cm,
  [
    #asset-frame(
      "a) 正常查询 / 存储过程调用截图",
      "替换为 PL/SQL Developer Test/SQL Window 实测截图",
      height: 8.6cm,
    )
    #v(0.15em)
    #text(size: 9pt, fill: c-muted)[图 a：[填写命令与预期结果，勿编造未测耗时]]
  ],
  [
    #asset-frame(
      "b) 约束 / 触发器拦截报错截图",
      "替换为 ORA-00001 / ORA-02291 / ORA-20001 真实拦截截图",
      height: 8.6cm,
    )
    #v(0.15em)
    #text(size: 9pt, fill: c-muted)[图 b：[说明触发条件与事务回滚行为]]
  ],
)

#takeaway-strip[答辩提示：只展示真实跑通的截图和行数；小样本测试不外推为“高并发性能提升”。]

// ============================================================
// 第 8 页：总结、不足与改进方向（~40 s）
// ============================================================
#pagebreak()
#slide-head("07 · 总结与追问预案", "完成建模与库内验证，后续可补齐并发与权限细分", pace: "40 s")

#grid(
  columns: (1fr, 1fr),
  column-gutter: 1.0cm,
  [
    #text(size: 12pt, weight: "bold", fill: c-accent)[真实排错复盘（按实际经历替换）]
    - *问题 1*：[如外码导入顺序引发 `ORA-02291`] → 先父后子插入并显式 `COMMIT`
    - *问题 2*：[如触发器读本表引发 `ORA-04091`] → 改写校验逻辑或调整时机

    #v(0.6cm)
    #text(size: 12pt, weight: "bold", fill: c-accent)[当前不足与改进方向]
    - 仅以 10–20 行样本验证，未做大表执行计划对比
    - 角色级细粒度授权（DCL）与备份恢复演练可继续完善
  ],
  [
    #text(size: 12pt, weight: "bold", fill: c-accent)[答辩高频追问预案]
    #compact-table(
      columns: (1.0fr, 1.3fr),
      header: ([可能追问], [回应要点]),
      ([为何拆这张表？], [指向 `m:n` 或传递依赖]),
      ([为何选这个索引？], [指向高频 `WHERE`/`JOIN` 列]),
      ([遇到 `ORA-04091`？], [改 `BEFORE` 赋 `:NEW` 或改过程]),
      ([如何跨机迁移？], [`exp`/`imp` + `.sql` 双保留]),
    )
  ],
)

#takeaway-strip[感谢各位老师与同学聆听，欢迎指正。]
