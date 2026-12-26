# 西北农林科技大学《数据库综合实践》技术交付标准（P0 权威基准）

> **Agent 使用协议**：本文档是本技能对课程**全部技术交付标准、硬性质量规范与产出权重的唯一权威汇总（SSOT）**，已整合超星 4 份官方教学文档与 4 节教学视频精读（分篇详版见 [`../official-docs/README.md`](../official-docs/README.md)）。
> - **聚焦干活、按需切入**：本文不列排期表或行政事务；用户指令切入哪一模块，Agent 即按对应标准执行并在完成后给 1–3 个下一步建议。
> - **口径分工**：Oracle 19c 详细 SQL/PL-SQL 语法与 PL/SQL Developer 窗口/排错口径统一查阅 [`../course-notes/README.md`](../course-notes/README.md#三nwafu-课堂-oracle-19c-与-plsql-developer-口径备忘)；范式与设计理论查阅 [`../textbook/README.md`](../textbook/README.md)。

---

## 一、定位、选题约束与产出权重

- **任务定位**：每人独立完成一个选题的**狭义数据库设计与 Oracle 19c 实现**（以数据库设计为主、功能模块实现为辅，不要求前端界面）；官方明确鼓励**借助 AI 辅助完成数据建模与数据库实现**。
- **目标环境**：**Oracle 19c（`orcl`，字符集 `AL32UTF8`，默认表空间 `USERS`）** + **PL/SQL Developer**，另配 `exp`/`imp` 导出导入（[`../official-docs/oracle-import-export.md`](../official-docs/oracle-import-export.md)）。
- **选题 5 条约束**：① 熟悉/感兴趣领域（便于需求分析）；② **中小型规模**，事务处理过程相对简单；③ 以**数据库设计为主**、功能实现为辅；④ **一人一题，班内不重复**；⑤ **可自拟题目，但须经指导老师确认**。
- **产出质量优先级（源自官方成绩权重）**：
  - **课程论文及 Oracle 实施成果（50%）+ 超星阶段成果（占超星 20% 中的 60%，折合 12%）= 62%**：核心技术大头，重在设计规范、3NF 严谨度、Oracle 19c 对象完整度与真实数据实测；
  - **交流汇报 PPT（20%）**：~5 分钟讲清设计亮点与 Oracle 实施实测；
  - **超星任务点（4%）+ AI 实践（4%）**：可按需通过 `scripts/chaoxing/` 只读核对遗漏项（考勤另占 10%）。

---

## 二、六大技术交付模块与质量标准

### 模块一：需求分析
- **三层 DFD（自顶向下）**：顶层（`P0` 单加工 + 全部外部实体与系统边界流）→ 第二层（虚线框标 `P0`，拆主要子模块 + 共享存储）→ 第三层（细化复杂加工至基本处理 `Pn.m`）。
  - 规范与四大必检红线（详版见 [`../official-docs/requirements-analysis-guide.md`](../official-docs/requirements-analysis-guide.md)）：编号用 `E`/`P`/`F`/`S`；每框拆 **3–8 个**子处理；**每条流至少一端接 `P`**（严禁 `E→S`/`S→E`/`E→E`/`S→S`）；父子图平衡；数据守恒（无黑洞/无源流）；读 `S→P`、写/改 `P→S`；同层粒度均匀。
- **五类二维表数据字典（DD）**（采用官方标准列头，且与 DFD 逐一对应）：
  1. **数据项（`DI-n`）**：编号、名称、含义、与其它数据项关系、类型、长度、取值范围；
  2. **数据结构（`DS-n`）**：编号、名称、含义、组成（公共字段抽为 DS 复用）；
  3. **数据流（`Fn`）**：编号、名称、简述、来源、去向、组成、数据流量、高峰流量；
  4. **处理逻辑（`Pn.m`）**：编号、名称、简述、输入流、处理、输出流、处理频率（**仅写最底层基本处理**）；
  5. **数据存储（`Sn`）**：编号、名称、简述、组成、相关联的处理。
- **深度查库、出图与自动校验**：[`../official-docs/requirements-analysis-guide.md`](../official-docs/requirements-analysis-guide.md)、[`../official-docs/practicum-videos.md`](../official-docs/practicum-videos.md)（视频增量避坑：`P0` 用动词、TFD ≥3 项核心业务、`S` 须有写入流、`E` 不入 DD 等）、[`../edraw/README.md`](../edraw/README.md)（`scripts/edraw/generate_edraw.py --mode tfd|dfd` 直出 `.edx` + `.svg`）、[`../qa/README.md`](../qa/README.md)（`scripts/qa/check_artifacts.py` 自动核验 DFD/DD 平衡与对应）、[`../render/README.md`](../render/README.md)（`scripts/render/render_tables.py` 将五表 DD 零漂移渲染为 Typst 三线表、Markdown 表及 5-Sheet Excel `dd_tables.xlsx`）、[`../textbook/chapters/ch07-数据库设计.md`](../textbook/chapters/ch07-数据库设计.md)（7.1–7.2，p.201–211）。
- **超星阶段 1 提交硬性红线（实测核验 `需求分析阶段成果提交`）**：
  > **警告：交截图或 Word 文档直接给 0 分！** 必须以**两个源文件附件**提交：
  1. **单文件多页签 Edraw 源文件（`*.edx` 或 `*.eddx`）**：在同一文件内用多页签组织各层图，页签命名遵循官方范例：`第一层数据流程图`、`第二层数据流程图`，以及每张第三层图一个页签（如 `第三层——销售`、`第三层——进货`、`第三层——库存`）；
  2. **单文件 5-Sheet Excel 数据字典（`*.xlsx`）**：固定 5 个中文工作表 `数据项`、`数据结构`、`数据流`、`数据存储`、`数据处理`（官方范例 `数据项` 7 列为 `编号 | 数据项名 | 数据项含义 | 数据类型 | 长度 | 取值范围 | 约束规则`）。一键生成命令：
     ```bash
     python3 scripts/render/render_tables.py --dd dd.json --format xlsx --out-dir out/xlsx/
     ```

### 模块二：概念结构设计
- **自底向上两步法**：
  1. 从各业务模块 DFD 抽取实体、属性、主码与联系，先画**分 E-R 图**；
  2. 合并消除**属性冲突、命名冲突、结构冲突**及不必要冗余（若为查询效率保留适度冗余，需说明理由并配约束/触发器维护），合成**全局 E-R 图**。
- **符号规范**：矩形=实体、椭圆=属性（主码加下划线）、菱形=联系（标清 `1:1`/`1:n`/`m:n` 基数与方向，勿漏联系属性）。实体多时全局图可画实体+联系骨架，属性单列详表。
- **深度查库与出图**：[`../official-docs/ch07-database-design-slides.md`](../official-docs/ch07-database-design-slides.md)（§2）、[`../edraw/README.md`](../edraw/README.md)（`scripts/edraw/generate_edraw.py --mode er` 直出 Edraw 7.0 `.edx` + `.svg`）、[`第1周 09-09`](../course-notes/数据库原理与应用/2026-09-09%20第1周%20数据管理与概念模型.md)、[`第2周 09-14`](../course-notes/数据库原理与应用/2026-09-14%20第2周%20从实体联系到关系模型.md)、[`附录教务样例`](../textbook/chapters/appendix-高校本科教务管理ER与关系模式.md)。

### 模块三：逻辑结构设计与物理结构设计
- **逻辑设计（三项必做）**：
  1. **全局 E-R → 关系模式**：按官方 6 条转换规则（详见 [`../official-docs/ch07-database-design-slides.md`](../official-docs/ch07-database-design-slides.md#31-全局-e-r-图向关系模型的-6-条官方转换规则)）列出全部关系模式，清晰标注 **PK / FK**。
  2. **逐表 3NF 证明（强制要求）**：写出每表候选码与基本函数依赖集，证明满足 1NF/2NF/3NF；若不满足，按“一事一地”分解并证明**无损连接性**与**保持函数依赖**。
  3. **外模式（视图 View）**：面向角色权限隔离、用户别名习惯与简化多表查询设计视图，写明用途与基表来源。
- **物理设计（索引 Index）**：针对高频 `WHERE`、外键 `JOIN`、`ORDER BY`/`GROUP BY` 与唯一业务列设计索引，用表格列明索引名、表、列、类型与理由（注意 PK/UNIQUE 在 Oracle 中自动建唯一索引，勿重复建）。
- **深度查库与自动校验**：[`../qa/README.md`](../qa/README.md)（`scripts/qa/check_artifacts.py` 自动跑 E-R 映射、Armstrong `X+` 候选码与 2NF/3NF 判定）、[`../render/README.md`](../render/README.md)（`scripts/render/render_tables.py` 将关系模式、物理列详表与 3NF 摘要直出 Typst/MD）、[`../textbook/chapters/ch06-关系数据理论.md`](../textbook/chapters/ch06-关系数据理论.md)、[`../textbook/chapters/ch09-关系数据库存储管理.md`](../textbook/chapters/ch09-关系数据库存储管理.md)、[`第10周`](../course-notes/数据库原理与应用/2026-11-09%20第10周%20前触发器、函数依赖与第二范式.md) & [`第11周`](../course-notes/数据库原理与应用/2026-11-16%20第11周%20第三范式、数据库设计概述与故障恢复.md)、[`第4周 09-30 索引`](../course-notes/数据库原理与应用/2026-09-30%20第4周%20表结构修改与索引原理.md)、[`第7周 视图`](../course-notes/数据库原理与应用/2026-10-19%20第7周%20空值处理与视图更新.md)。

### 模块四：Oracle 19c 数据库实施
- **严格遵循 Oracle 19c + PL/SQL Developer 口径**：所有数据类型、约束、窗口分工（SQL/Command/Test Window）、独立行 `/`、`SHOW ERRORS`、`USER_ERRORS` 与 `ORA-04091` 避坑规范统一以 [`../course-notes/README.md`](../course-notes/README.md#三nwafu-课堂-oracle-19c-与-plsql-developer-口径备忘) 为唯一准绳。
- **必须落地并实测的 6 类交付物**：
  1. **二维表与三类完整性约束**：显式命名 `CONSTRAINT`（`PK`/`FK`/`NOT NULL`/`UNIQUE`/`CHECK`/`DEFAULT`）；
  2. **真实原始数据（硬性要求）**：自己收集、符合真实业务语境，**每张表 10–20 行**（禁用 `user1`/`test`/`张三`/`李四`），先父后子插入，日期用 `TO_DATE`，末尾显式 `COMMIT;`；
  3. **索引**：`CREATE [UNIQUE] INDEX ...`；
  4. **视图**：`CREATE OR REPLACE VIEW ... [WITH CHECK OPTION]` 并做查询/更新验证；
  5. **存储过程**：覆盖 `IN`/`OUT` 参数、游标、`EXCEPTION` 与事务控制；
  6. **触发器**：覆盖业务校验/联动/日志（改本表列值必须用 `BEFORE ... FOR EACH ROW` 赋 `:NEW`）。
- **自动化校验与跨系统分步打包**：通过 [`../oracle/README.md`](../oracle/README.md) 调用 `scripts/oracle/validate_oracle_sql.py`（检查方言红线、编码 hygiene/乱码 `ORC-E01`、独立行 `/`、`COMMIT;`、`ORA-04091`、每表 10–20 行与 6 类对象完整度）及 `scripts/oracle/package_sql.py --encoding both` 生成 UTF-8 主包 + 无损 GBK/CRLF 镜像、PL/SQL Developer Command Window 可一键运行的 `01_schema.sql`..`04_verify.sql`、`run_all.sql` 及显式设置 `NLS_LANG` 的 Windows `.bat` 运行/备份脚本。
- **备份与迁移**：按 [`../official-docs/oracle-import-export.md`](../official-docs/oracle-import-export.md) 使用 `exp`/`imp`（导入时“忽略创建错误”与“导入整个导出文件”均答 `yes`），同时保留纯文本 `.sql` 脚本。

### 模块五：撰写综合训练课程论文（占总评 50%）
- **推荐 6 章主干**：① 绪论/选题背景 → ② 需求分析（三层 DFD + 五表 DD）→ ③ 概念设计（分 E-R、冲突消解、全局 E-R）→ ④ 逻辑与物理设计（关系模式、逐表 3NF 证明、表结构详表、视图、索引）→ ⑤ Oracle 19c 实施与测试验证（核心脚本、数据行数与样例、实测/违约拦截截图）→ ⑥ 总结与心得体会（真实踩坑复盘）。
- **配套流水线**：[`../workspace.md`](../workspace.md)（`scripts/practicum.py init|build|check` 一键编排外部项目工作区）+ [`../render/README.md`](../render/README.md)（SSOT 表格直出 `.typ`/`.md`）+ [`../typst/guide.md`](../typst/guide.md)（教师模板转 Typst 排版编译）+ [`../qu-ai-wei/db-practicum-adaptation.md`](../qu-ai-wei/db-practicum-adaptation.md)（内嵌模式去 AI 味）。

### 模块六：汇报交流与完善提交（占总评 20%）
- **~5 分钟汇报 PPT（建议 8–10 页，严控超时）**：默认走 [`../ppt/README.md`](../ppt/README.md)（零依赖 `scripts/ppt/build_pptx.py` 由 JSON 直出可编辑 16:9 `.pptx` + 原生逐页讲稿 + **双端强制 `qu-ai-wei` 去 AI 味** + 自动 `audit_pptx_quality.py` 质量/时长审计；用户要求时亦可输出离线 16:9 Typst 幻灯片 `scripts/ppt/typst_slides_starter.typ`）。
- 汇报后根据反馈修订论文，归档全套材料（论文、Oracle SQL 脚本/`.dmp`、PPT、阶段文档）。

---

## 三、交稿前技术自检清单（Agent 按需核验）

- [ ] **选题合规**：中小型、数据库设计为主、班内唯一、自拟已获老师确认。
- [ ] **需求分析**：三层 DFD 通过 4 大必检（均接 `P`、父子平衡、数据守恒、读写方向正确）；五类二维表 DD 列头规范且与 DFD 一一对应。
- [ ] **概念设计**：自底向上先分 E-R 后全局 E-R，冲突消解与基数标注清晰。
- [ ] **逻辑与物理设计**：全部关系模式标 PK/FK，**每表均通过 3NF 论证**，配外模式视图与物理索引设计表。
- [ ] **Oracle 19c 实施**：全量脚本符合 Oracle 19c 语法并在 PL/SQL Developer 跑通；表与约束、每表 **10–20 行真实数据**、索引、视图、存储过程、触发器六类齐全。
- [ ] **论文与汇报**：课程论文（50%）图文代码一致并完成去 AI 味；备好 ~5 分钟 PPT（20%），答辩后修订归档。
