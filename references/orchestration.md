# 业务事实包与上下文隔离编排（`references/orchestration.md`）

是否启用多子代理应根据**当前 Harness 能力与任务规模**灵活决定：复杂全流程并行任务（且 Harness 支持子代理）可按目录独占并行；单点修改、小规模课题或单代理环境顺序执行即可。核心目标是**前后台物理分离**与**防止构建/QA 日志污染课程论文与答辩 PPT**。

## 1. 权威业务事实包：`specs/project_facts.json`

为避免隔离上下文导致丢失用户确认需求、教师最新意见或关键设计取舍，课程论文与答辩 PPT 统一读取 **`specs/project_facts.json`** 作为共享的权威业务事实包（正式 Schema 见 `schemas/project-facts.schema.json`）。

必备顶层字段：

| 字段 | 类型 | 用途与内容 |
|---|---|---|
| `project_title` | `string` | 最终确认的课题名称（与 `practicum.json`、论文、PPT 一致） |
| `business_scope` | `object / string` | 服务对象、业务边界与核心流程范围（明确不含前端界面等边界） |
| `confirmed_requirements` | `array` | 用户与教师确认的功能、数据规模及业务规则清单 |
| `design_decisions` | `array` | 关键设计取舍与原因（如保留冗余、函数唯一索引、`COMPOUND TRIGGER`） |
| `implemented_features` | `array` | 实际落地的库表、视图、索引、序列、存储过程、触发器清单 |
| `verified_results` | `array` | 已实际验证的正向用例、异常拦截错误码与样本行数（禁编造） |
| `known_limitations` | `array` | 已知限制、小样本边界与后续改进项 |
| `teacher_feedback` | `array` | 教师评阅/答辩前反馈及对应修改记录（最高覆盖优先级） |
| `evidence` | `array` | 事实对应的本地证据文件或图表相对路径（供核查，不直接写入前台） |

> 每次用户确认新需求、教师提出修改意见或 SQL/图表定稿后，先更新 `specs/project_facts.json`，再撰写或修订论文与 PPT。

## 2. 前后台物理分离与最小输入白名单

- **前台（老师看）**：PPT 画面、课程论文正文、超星上传文件 —— 仅呈现系统业务、数据库设计、SQL 实现、验证结果与项目自身局限；
- **后台（学生看）**：Q&A 备答思路、截图替换操作清单、校验报告、演讲时长控制 —— **仅写入演讲备注或独立的学生操作指引文档**，绝不进入前台页面或论文正文。

撰写或修订课程论文 / 答辩 PPT 时，严守最小输入白名单：

- **允许读取（Allowlist）**：
  - `specs/project_facts.json`（含确认需求、设计取舍与教师意见）
  - 定稿后的业务产物：`specs/relations.json`、`report/tables/*.typ`、`diagrams/*/*.svg` 或高分辨率 PNG、核心 SQL 与核验结果表
  - 对应的写作规范（论文传 [`paper/README.md`](./paper/README.md) + [`typst/guide.md`](./typst/guide.md)；PPT 传 [`ppt/README.md`](./ppt/README.md)；两者均附 [`qu-ai-wei/db-practicum-adaptation.md`](./qu-ai-wei/db-practicum-adaptation.md)）
- **严禁注入（Denylist）**：
  - 内部脚本源码与执行/构建/QA 日志（`check_artifacts.py`、`package_sql.py`、`validate_oracle_sql.py`、`generate_edraw.py`、`render_tables.py`、`search_kb.py`）
  - 绘图算法/布局细节、编码镜像构建过程与历史排错对话
  - 与课题业务无关的工具元信息

> **注**：写 PPT 时仍按规范调用 `build_pptx.py` 与 `render_pptx_preview.py` 完成渲染和逐页视觉自审，但不得把这些工具名或审计过程写入幻灯片与讲稿。

## 3. 目录归属矩阵（并行与顺序通用）

同一阶段并行时，每个任务**各自独占目录**，禁止两个任务同时写入同一文件或目录。

| 波次 | 角色 | 独占写入目录 | 最小输入依赖 | 产出与退出条件 |
|---|---|---|---|---|
| **Wave 1a** | 需求建模 | `specs/tfd/`、`specs/dfd/` | 课题需求与业务规则 | 冻结 `F/P/S` 编号及三层 DFD |
| **Wave 1b** | 并行双路（`F/P/S` 冻结后） | `specs/dd.json` ∥ `specs/er/`、`specs/relations.json` | 冻结的 `F/P/S`、业务规则 | 五表 DD 与分/全局 E-R、关系模式定稿；同步 `specs/project_facts.json` 并运行 `render_tables.py` 生成 `report/tables/` 与图表 |
| **Wave 2①** | Oracle 实施 | `sql/src/` | `specs/relations.json`、`references/oracle/README.md` | 4 步 Oracle 19c 脚本（每表 10–20 行真实数据、六类对象） |
| **Wave 2②** | **课程论文（干净上下文）** | `report/`（不改 `report/tables/`） | `specs/project_facts.json`、`report/tables/*.typ`、`diagrams/*/*.svg`、核心 SQL 与结果、[`paper/README.md`](./paper/README.md)、[`db-practicum-adaptation.md`](./qu-ai-wei/db-practicum-adaptation.md)、[`typst/guide.md`](./typst/guide.md) | 零泄漏大学生口吻 `.typ` 与编译 `.pdf` |
| **Wave 2③** | **答辩 PPT（干净上下文）** | `ppt/` | `specs/project_facts.json`、渲染后图表 PNG、核心 SQL 与结果、[`ppt/README.md`](./ppt/README.md)、[`db-practicum-adaptation.md`](./qu-ai-wei/db-practicum-adaptation.md) | `deck.json`、`defense.pptx` 及逐页视觉自审（清理 `/tmp/` 预览图） |
| **Wave 3** | 终审与打包 | 无源码写入（仅刷新 `交付成品/` 与 `/tmp/` 预览） | 工作区路径、`references/workspace.md` | `practicum.py build --encoding both` + `check --strict` + 交付物 PNG/PDF 抽检 |

> **SQL 同步策略**：若 `sql/src/` 尚未定稿，优先完成 `Wave 2①` 并更新 `specs/project_facts.json` 的 `implemented_features` 与 `verified_results`，再启动 `Wave 2②` / `Wave 2③`，避免代码与文稿漂移。

## 4. 干净上下文交接模板（子代理与手动切换通用）

派发 `课程论文` 或 `答辩 PPT` 任务时，直接按以下模板传递，**不粘贴主会话构建/QA 日志**：

```text
角色：独立干净上下文的{课程论文 | 答辩PPT}作者（平实的本科生工程口吻，只讲业务与数据库设计）。
独占写入：{report/（不动 report/tables/） | ppt/}；禁止改动其他目录或 Skill 仓库。
仅读取白名单：{specs/project_facts.json + 图表 SVG/PNG + report/tables/*.typ 或关键 SQL/结果 + 对应写作指南路径}。
严格禁止：提及任何内部脚本名、中间 JSON 文件、制图/导出/排版技巧、无依据编造数据、前台小抄或大厂黑话。
完成标准：{Typst 编译零报错且 PDF 可读 | build_pptx.py 审计 high=0 且 render_pptx_preview.py 逐页看图无遮挡/溢出}，仅回报交付路径与关键核验结果。
```

## 5. 自适应执行指引

- **支持子代理且全量交付**：按 `Wave 2①` → 并行 `Wave 2② ∥ Wave 2③` → `Wave 3` 推进。
- **单代理或小规模局部修订**：按 `Wave 1a → Wave 1b → Wave 2① → Wave 2② → Wave 2③ → Wave 3` 顺序执行；写 `report/` 与 `ppt/` 前只对照 `specs/project_facts.json`、成果文件与写作指南，不复述脚本日志或历史排错细节。
