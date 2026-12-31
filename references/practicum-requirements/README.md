# 《数据库综合实践》技术交付标准（P0 权威基准）

本文件汇总课程全部技术交付标准、硬性红线与成绩权重。分篇细则见 [`../official-docs/README.md`](../official-docs/README.md)；Oracle 19c 语法口径见 [`../course-notes/README.md`](../course-notes/README.md#三nwafu-课堂-oracle-19c-与-plsql-developer-口径备忘)；理论证明见 [`../textbook/README.md`](../textbook/README.md)。

## 一、定位、选题约束与权重

- **定位**：每人独立完成一个**狭义数据库设计与 Oracle 19c 实现**（设计为主、功能实现为辅，不要求前端）；鼓励借助 AI 辅助建模与实现。
- **环境**：**Oracle 19c（`orcl`，`AL32UTF8`，默认表空间 `USERS`）** + **PL/SQL Developer**，`exp`/`imp` 备份迁移（[`../official-docs/oracle-import-export.md`](../official-docs/oracle-import-export.md)）。
- **选题 5 条硬规**：① 熟悉/感兴趣领域；② **中小型规模**，事务简单；③ 以**数据库设计为主**；④ **一人一题，班内不重复**；⑤ **自拟题目须经指导老师确认**。
- **成绩权重**（单一来源见 [`../../config/course.yaml`](../../config/course.yaml)，总评 **100%** = 本工具可辅助的实训交付与平台任务 **90%** + 课程考勤 **10%**）：
  - **课程论文及实施成果 50%** + **交流汇报 PPT 20%**（~5 分钟）+ **超星 20%**（阶段成果 60% = 12%、任务点 20% = 4%、AI 实践 20% = 4%）= **90%**；
  - **课程考勤 10%**（合计 **100%**；若教师发布最新方案，以最新通知为准）。

## 二、六大交付模块标准

### 模块一：需求分析
- **三层 DFD（自顶向下）**：顶层（`P0` 单加工 + 全部 `E` 与边界流）→ 第二层（虚线框 `P0` 拆子模块 + 共享存储）→ 第三层（细化至基本处理 `Pn.m`）。
  - 规范与四大红线（[`../official-docs/requirements-analysis-guide.md`](../official-docs/requirements-analysis-guide.md)）：编号 `E`/`P`/`F`/`S`；每框拆 **3–8 个**子处理；**每条流至少一端接 `P`**（禁 `E→S`/`S→E`/`E→E`/`S→S`）；父子图平衡；数据守恒；读 `S→P`、写/改 `P→S`；同层粒度均匀。
  - 视频增量避坑（[`../official-docs/practicum-videos.md`](../official-docs/practicum-videos.md)）：`P0` 用动词、TFD ≥3 项核心业务、`S` 须有写入流、`E` 不入 DD。
- **五类二维表数据字典（DD）**：
  1. 数据项（`DI-n`）：编号、名称、含义、与其它数据项关系、类型、长度、取值范围；
  2. 数据结构（`DS-n`）：编号、名称、含义、组成；
  3. 数据流（`Fn`）：编号、名称、简述、来源、去向、组成、数据流量、高峰流量；
  4. 处理逻辑（`Pn.m`）：编号、名称、简述、输入流、处理、输出流、处理频率（**仅写最底层基本处理**）；
  5. 数据存储（`Sn`）：编号、名称、简述、组成、相关联的处理。
- **工具**：[`../edraw/README.md`](../edraw/README.md)（`generate_edraw.py --mode tfd|dfd`）、[`../qa/README.md`](../qa/README.md)（`check_artifacts.py`）、[`../render/README.md`](../render/README.md)（`render_tables.py`）。
- **阶段 1 提交红线（`需求分析阶段成果提交`）**：
  > **交截图或 Word 文档直接 0 分！** 必须提交**两个源文件附件**：
  1. **单文件多页签 Edraw 源文件（`*.edx` 或 `*.eddx`）**：页签与图题层级口径须全文统一（可选 `第一层数据流程图` / `第二层数据流程图` / `第三层——销售`，或统一采用 `0层DFD` / `1层DFD` / `2层DFD-P<n>`，严禁混用）。**教师硬性要求**：所有 TFD / DFD / E-R 亿图图件一律采用纯黑白（黑线白底 `#000000`/`#FFFFFF`、不加彩色填充或底纹），重复数据存储仅用黑白双左竖线 `||` 标识，DFD 外部实体 `E` 为**严格正方形**加左上角 L 形拐角，处理框 `P` 为顶栏横线**直角矩形**（无圆角）；
  2. **单文件 5-Sheet Excel（`*.xlsx`）**：固定工作表 `数据项`、`数据结构`、`数据流`、`数据存储`、`数据处理`（`数据项` 7 列：`数据项编号 | 数据项名 | 数据项含义 | 与其它数据项关系 | 类型 | 长度 | 取值范围`）。生成命令：
     ```bash
     python3 scripts/render/render_tables.py --dd dd.json --format xlsx --out-dir out/xlsx/
     ```

### 模块二：概念结构设计
- **自底向上两步法**：基于第 3 层 DFD 与 DD（去重并舍弃临时流转不入库的数据流，行为/事件/单据均可抽象为实体；勿把嵌套数据结构整块塞入单一实体属性），先按业务模块画**分 E-R 图**，再按共有核心实体合并，消除**属性冲突、命名冲突、结构冲突**及不必要冗余（保留效率冗余须说明理由并配约束/触发器维护），合成为**全局 E-R 图**。
- **实体/属性两条划分准则与主从拆分（教材 P224–227）**：能作属性尽量作属性，但属性必须**不可再分**且**不与其他实体有联系**；凡含多行明细的业务单据（销售单/采购单/入库单/出库单/订单/处方单/借书单等）必须拆成「主单据 `(1)` — 组成 — `(n)` 细则」，并由细则关联商品/药品/图书实体。
- **符号与基数规范**：矩形=实体、菱形=联系、椭圆=属性（码属性加下划线，联系属性连菱形）；基数字母固定 `1:1`、`1:n`、`m:n`，三元及以上且满足“核心实体与其余各实体同类型联系”时引入 `p`（`m:n:p`）；自联系画同侧双平行直线。全局 E-R 须全部连通（禁零联系孤立实体）。
- **阶段 2 交付与画图红线（视频 `2.1`–`2.2` + 2026-12-31 教师最新课堂口径）**：
  1. **只交一个多页签 `.edx` 源文件 + 完整截图（缺源文件直接 0 分！）**：将全部**分 E-R 图**与**全局 E-R 图**放入**同一个亿图（`.edx`）文件的不同页签（Page）**并规范命名，打包上传至超星第一题附件；第一题同时贴各分 E-R 图完整截图，第二题直接贴全局 E-R 图截图；**严禁提交“单实体+几个属性”的孤立属性图**；
  2. **图内只画骨架 + 分图下方放属性文本框**：分/全局 E-R 图内**不画椭圆属性**（`show_attributes: false`），只画实体、联系与基数；**每个分 E-R 图正下方须在亿图页面内放置一个文本框**，用文字描述该分图全部实体与联系属性（如 `学生实体的属性：<u>学号</u>，姓名，……`，主码加下划线；`layout_er.py` 默认对 `role: "local"` 自动生成并支持 `--out-attrs` 同步导出论文文本），**截图时必须将上方图形与下方属性文本框文字一并完整截全**；全局 E-R 图保持纯骨架无需重复属性框；
  3. **样式与排版**：纯黑白细线紧凑排版、优先直线直连少折弯，实体与联系之间一律使用**直线或正交折线，严禁斜线**；
  4. **超星任务闯关与 AI 实践门槛**：超星按任务闯关模式解锁（上一阶段视频 + AI 实践 + 作业全部完成才可进入下一阶段）；**自第 2 阶段起 AI 实践需达到 ≥ 75 分**（教师口播 70–75 分以上，按 75 分稳妥把关）。
- **参考与工具**：[`../official-docs/conceptual-design-videos.md`](../official-docs/conceptual-design-videos.md)（视频 `2.1`–`2.2` 详记）、[`../official-docs/ch07-database-design-slides.md`](../official-docs/ch07-database-design-slides.md)（§2）、[`../edraw/README.md`](../edraw/README.md)（`--mode er --out-attrs`）、[`附录教务样例`](../textbook/chapters/appendix-高校本科教务管理ER与关系模式.md)。

### 模块三：逻辑与物理结构设计
- **逻辑设计（详见 [`../official-docs/logical-physical-design-videos.md`](../official-docs/logical-physical-design-videos.md)）**：
  1. **E-R → 关系模式**：按 [`ch07` §3.1 规则](../official-docs/ch07-database-design-slides.md#31-全局-e-r-图向关系模型的-6-条官方转换规则) 与视频 `3.1` 5 条核心规则转换（实体 1 对 1 建表、`m:n` 与三元及以上多元联系一律独立建表、`1:n` 优先并入 `n` 端、`1:1` 优先并入任一端）；书面口径用**实线下划线**标主码（PK）、**波浪线**（电子排版可用上标 `FK`）标外码（FK）；
  2. **逐表 3NF 证明（必做）**：列出候选码与基本函数依赖集，证明 1NF/2NF/3NF；需分解时证明**无损连接性**与**保持函数依赖**；
  3. **外模式（视图 View）**：立足用户便利（别名、按级别隐藏敏感数据、简化复杂查询），**无固定数量硬要求**，依业务需求而定。
- **物理设计（Oracle 19c 索引与存储，视频 `4.1`）**：
  - **索引 5 条原则**：聚焦大表高频 `WHERE`（检索行 `< 15%`）、`ORDER BY` 排序列、外键连接列；限制单表索引数，避开小表与频繁更新列；**`PRIMARY KEY` 与 `UNIQUE` 已由 Oracle 间接自动建唯一索引，严禁重复创建**（`ORA-01408`）；表格列出索引名、表、列/表达式、类型（B-Tree / 位图 / 反向键 / 基于函数；唯一/非唯一；单列/复合）与理由。
  - **存储结构参数**：课程环境默认使用表空间 `USERS` 与系统默认存储参数（`PCTFREE=10` 等），教师明确提示初学者勿盲目修改底层物理存储参数。
- **工具**：[`../qa/README.md`](../qa/README.md)（Armstrong `X+` 闭包自动判定）、[`../render/README.md`](../render/README.md)、[`ch06`](../textbook/chapters/ch06-关系数据理论.md)、[`ch09`](../textbook/chapters/ch09-关系数据库存储管理.md)。

### 模块四：Oracle 19c 数据库实施
语法与 PL/SQL Developer 排错口径见 [`../course-notes/README.md`](../course-notes/README.md#三nwafu-课堂-oracle-19c-与-plsql-developer-口径备忘)。必须落地 6 类交付物：
1. **表与三类完整性约束**：显式命名 `CONSTRAINT`（`PK`/`FK`/`NOT NULL`/`UNIQUE`/`CHECK`/`DEFAULT`），标识符 ≤ 30 字符，补齐中文 `COMMENT ON TABLE/COLUMN`；中文列显式用 `VARCHAR2(n CHAR)` 或确保 `AL32UTF8` 字节余量充足；禁止为躲多行查询而给订单表误加过严约束（如 `UNIQUE(CardNo)` 限制一卡一单）。
2. **真实原始数据**：符合业务语境，**每表 10–20 行**（禁用 `user1`/`test`/`张三`/`李四`），先父后子插入，日期用 `TO_DATE`，末尾显式 `COMMIT;`；
3. **索引与序列**：`CREATE [UNIQUE] INDEX ...`；自动生成主键/单号须用 `SEQUENCE.NEXTVAL` 或 `IDENTITY`（禁 `COUNT(*)+1`/`MAX(...)+1`）；
4. **视图**：`CREATE OR REPLACE VIEW ... [WITH CHECK OPTION]`（`GROUP BY` 表达式与 `SELECT`/`ORDER BY` 严格一致防 `ORA-00979`，视图内勿无故写 `ORDER BY`）；
5. **存储过程**：覆盖 `IN`/`OUT`、游标、`EXCEPTION` 与事务控制；
6. **触发器**：仅改当前行本身列值用 `BEFORE ... FOR EACH ROW` 直接赋 `:NEW`；行级触发器（含 `BEFORE`/`AFTER`）查询或更新本表仍可能触发 `ORA-04091`，跨行统计应改用 `COMPOUND TRIGGER`；测试脚本 `04_verify.sql` 用 `SAVEPOINT` / `ROLLBACK TO` 安全回滚测试数据。

校验与打包见 [`../oracle/README.md`](../oracle/README.md)（`validate_oracle_sql.py` + `package_sql.py --encoding both`）；`exp`/`imp` 备份迁移见 [`../official-docs/oracle-import-export.md`](../official-docs/oracle-import-export.md)（导入时“忽略创建错误”与“导入整个导出文件”均答 `yes`），并保留纯文本 `.sql` 脚本。

### 模块五：课程论文（50%）
- **推荐 6 章**：① 绪论/选题背景 → ② 需求分析（三层 DFD + 五表 DD）→ ③ 概念设计（分/全局 E-R 与冲突消解）→ ④ 逻辑与物理设计（关系模式、3NF 证明、表结构、视图、索引）→ ⑤ Oracle 19c 实施与测试（核心脚本、行数与样例、实测/拦截截图）→ ⑥ 总结与心得（仅写实际踩坑）。
- **工具**：[`../workspace.md`](../workspace.md)、[`../render/README.md`](../render/README.md)、[`../typst/guide.md`](../typst/guide.md)、[`../qu-ai-wei/db-practicum-adaptation.md`](../qu-ai-wei/db-practicum-adaptation.md)。
- **表达与截图红线**：严禁出现内部脚本/`.json`/元工具术语、模板批注（`微调间距`/`待补截图`）或大厂黑话（上下文感知判定，不误伤“智能 Agent 服务管理”“学生技能 Skill 认证”“待办 TODO 状态”“图书馆座位占位预约”等正常业务选题）；无法直连实机时**禁放空 `[待补截图]` 框**，须先用真实核心 SQL + 预期结果表填充，并向用户给出 3–4 张 PL/SQL Developer 截图清单及待替换页码（详见 [`db-practicum-adaptation.md` §6](../qu-ai-wei/db-practicum-adaptation.md#6-交付物零泄漏学生口吻与实机截图协议)）。

### 模块六：交流汇报与归档（20%）
- **~5 分钟 PPT（8–10 页）**：默认 [`../ppt/README.md`](../ppt/README.md)（`build_pptx.py` 可编辑 16:9 `.pptx` + 讲稿，双端强制过 `qu-ai-wei` 与 `audit_pptx_quality.py`）；可选 `typst_slides_starter.typ`。幻灯片**禁现 `建议用时`、`本页要点` 及小于 14pt 正文**（计时仅放讲稿），并遵守模块五的零泄漏、大学生口吻与实机截图协议。答辩后修订论文并归档全套材料（论文、`.sql`/`.dmp`、PPT、阶段文档）。

## 三、交稿前自检清单

- [ ] 选题：中小型、设计为主、班内唯一、自拟已确认。
- [ ] 需求分析：三层 DFD 通过 4 大红线；五表 DD 列头规范且与 DFD 对应。
- [ ] 概念设计：分 E-R + 全局 E-R 齐全并合入同一多页签 `.edx`（打包 `.zip` 交第一题，无源文件 0 分；无孤立单实体属性图）、主从单据已拆分、图内纯黑白细线全正交无斜线、基数规范（`1:1`/`1:n`/`m:n`/`m:n:p`）、各分图正下方亿图内附属性文本框（主码下划线）且截图完整包含下方文字、AI 实践达 ≥ 75 分。
- [ ] 逻辑与物理设计：全表标 PK/FK、通过 3NF 论证，配视图与索引表。
- [ ] Oracle 19c 实施：PL/SQL Developer 跑通，6 类对象齐全，每表 **10–20 行真实数据**。
- [ ] 论文与汇报：图文代码一致并去 AI 味；备好 ~5 分钟 PPT 并答辩后归档。
- [ ] 零内部泄漏与学生口吻：论文、PPT、讲稿及超星提交物无内部脚本/`.json`/元工具术语、模板批注或大厂黑话（正常业务语境词汇不误伤）；PPT 无 `建议用时`、`本页要点` 及小于 14pt 正文。
- [ ] 实机截图规范：未接入实机前无空白 `[待补截图]` 占位框，已用真实核心 SQL + 预期结果表填实并向用户提供 3–4 张截图清单与替换页码。
