# 多子代理并行与干净上下文隔离（`references/orchestration.md`）

适用于支持子代理的 Harness（Antigravity / Claude Code / Codex / `omp` 等）。单代理 Harness 按相同目录边界**顺序执行**即可；核心收益是**提速**与**物理阻断 Skill 内部上下文污染**。

## 1. 核心原则：前后台受众物理分离与干净上下文隔离

- **前台（老师看）**：PPT 画面、课程论文正文、超星上传文件 —— 仅呈现系统业务、数据库设计、SQL 实现、验证结果与项目自身局限；
- **后台（学生看）**：Q&A 备答思路、截图替换操作清单、脚本校验报告、演讲时长控制 —— **仅写入演讲备注或独立的学生操作指引文档**，绝不进入前台页面或论文正文 Schema。

在主会话连续跑完建模、画图、QA 与打包脚本后，直接续写论文或 PPT 极易把脚本名、检查日志、制图/导出细节带进交付物。**只要 Harness 支持子代理，撰写课程论文或答辩 PPT 时必须新建干净上下文子代理**，严守最小输入白名单：

- **允许传入（Allowlist）**：
  - 课题业务简述（目标、角色、核心业务流程、数据规模、考核要求）
  - 定稿后的业务产物：`specs/relations.json`、`report/tables/*.typ`、`diagrams/*/*.svg` 或高分辨率 PNG、核心 SQL 与核验结果表
  - 仅对应的写作规范（论文传 `references/paper/README.md` + `references/typst/guide.md`；PPT 传 `references/ppt/README.md`；两者均附 `references/qu-ai-wei/db-practicum-adaptation.md`）
- **严禁传入（Denylist）**：
  - Skill 内部脚本源码与执行日志（`check_artifacts.py`、`package_sql.py`、`validate_oracle_sql.py`、`generate_edraw.py`、`render_tables.py`、`search_kb.py`）
  - 绘图算法/符号布局细节（如重复存储避线算法、轨道间距、gap-break）、编码镜像构建过程与历史排错对话
  - 任何与学生课题业务无关的工程元信息

> **注**：PPT 子代理自身按规范调用 `build_pptx.py` 与 `render_pptx_preview.py` 完成渲染和逐页看图自审，但不得把这些工具名或审计过程写入幻灯片与讲稿。

## 2. 并行波次与目录归属矩阵（零文件冲突）

同一波次内的子代理**各自独占目录**，禁止两个子代理同时写入同一文件或目录。

| 波次 | 子代理角色 | 独占写入目录 | 最小输入依赖 | 产出与退出条件 |
|---|---|---|---|---|
| **Wave 1a** | 主代理 / 需求建模 | `specs/tfd/`、`specs/dfd/` | 课题需求与业务规则 | 冻结 `F/P/S` 编号及三层 DFD |
| **Wave 1b** | 并行双路（`F/P/S` 冻结后） | `specs/dd.json` ∥ `specs/er/`、`specs/relations.json` | 冻结的 `F/P/S`、业务规则 | 五表 DD 与分/全局 E-R、关系模式定稿；主代理执行一次 `render_tables.py` 生成 `report/tables/` 及图表 PNG/SVG |
| **Wave 2①** | Oracle 实施子代理 | `sql/src/` | `specs/relations.json`、`references/oracle/README.md` | 4 步 Oracle 19c 脚本（每表 10–20 行真实数据、六类对象） |
| **Wave 2②** | **课程论文子代理（干净上下文）** | `report/`（不改 `report/tables/`） | 业务简述、`report/tables/*.typ`、`diagrams/*/*.svg`、核心 SQL 与预期/实测结果、[`paper/README.md`](./paper/README.md)、[`db-practicum-adaptation.md`](./qu-ai-wei/db-practicum-adaptation.md)、[`typst/guide.md`](./typst/guide.md) | 零泄漏大学生口吻 `.typ` 与编译 `.pdf` |
| **Wave 2③** | **答辩 PPT 子代理（干净上下文）** | `ppt/` | 业务简述、渲染后图表 PNG、核心 SQL 与结果、[`ppt/README.md`](./ppt/README.md)、[`db-practicum-adaptation.md`](./qu-ai-wei/db-practicum-adaptation.md) | `deck.json`、`defense.pptx` 及逐页视觉自审（清理 `/tmp/` 预览图） |
| **Wave 3** | 只读终审子代理 | 无源码写入（仅刷新 `交付成品/` 与 `/tmp/` 预览） | 工作区路径、`references/workspace.md` | `practicum.py build --encoding both` + `check --strict` + 交付物 PNG/PDF 抽检 |

> **SQL 同步策略**：若 `sql/src/` 尚未定稿，优先让 `Wave 2①` 先落盘再并行启动 `Wave 2② ∥ Wave 2③`，或让论文/PPT 先写业务与设计章节，待 `sql/src/` 定稿后只读摘取最终 SQL 与结果表回填，避免代码与文稿漂移。

## 3. 干净上下文交接模板（5 行）

启动 `课程论文` 或 `答辩 PPT` 新子代理时，直接按以下 5 行派发，**不粘贴主会话构建/QA 日志**：

```text
角色：独立干净上下文的{课程论文 | 答辩PPT}作者（正常大二本科生口吻，只讲业务与数据库设计）。
独占写入：{report/（不动 report/tables/） | ppt/}；禁止改动其他目录或 Skill 仓库。
仅读取白名单：{业务简述 + 图表 SVG/PNG + report/tables/*.typ 或关键 SQL/结果 + 对应指南路径}。
严格禁止：提及任何脚本名、JSON 文件、制图/导出/排版技巧、待补占位框、建议用时或大厂黑话。
完成标准：{Typst 编译零报错且 PDF 可读 | build_pptx.py 审计 high=0 且 render_pptx_preview.py 逐页看图无遮挡/溢出}，仅回报交付路径与关键核验结果。
```

## 4. 单代理 Harness 退化规则

无子代理能力时，按 `Wave 1a → Wave 1b → Wave 2① → Wave 2② → Wave 2③ → Wave 3` 顺序执行；写 `report/` 与 `ppt/` 前显式清空对脚本日志和排错细节的复述，严格以白名单文件和 [`db-practicum-adaptation.md`](./qu-ai-wei/db-practicum-adaptation.md#6-交付物零泄漏学生口吻与实机截图协议) 作为输入边界。
