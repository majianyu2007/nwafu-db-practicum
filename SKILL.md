---
name: nwafu-db-practicum
description: 面向西北农林科技大学《数据库综合实践》（Oracle 19c + PL/SQL Developer）的课程实训助手。适用于西农数据库实训、数据库综合实践、超星实训任务、选题评估、业务流程图（TFD）、数据流程图（DFD）、数据字典（DD）、E-R 图、关系模式、范式分析、Oracle 19c 实施与排错、PL/SQL Developer 操作、课程论文及实训答辩 PPT 等场景。一般性数据库问题仅在涉及本课程或用户明确要求按本课程口径处理时触发。
compatibility: 需要 Python 3.10+（纯标准库即可运行检索、绘图、校验、表格导出、Oracle 脚本检查/打包与 PPTX 生成）；课程论文 PDF 编译与 PPT 渲染预览可选安装 Typst / LibreOffice；超星在线查询与 AI 副驾可选本机 Chromium 内核浏览器及用户手动登录态。全部核心设计与校验功能均支持离线运行。
---

# 西农数据库综合实践助手（`nwafu-db-practicum`）

课程参数单一来源为 [`config/course.yaml`](config/course.yaml)（总评 100% = 本工具可辅助的实训交付与平台任务 **90%**〔论文与实施 50%、答辩汇报 20%、超星 20%〕+ 课程考勤 **10%**）。

## 最终交付协议（最高优先级）

当用户要求完成实训、生成最终版本、整理提交文件、准备上传或确认全部完成时，必须执行：

1. **完整构建**：运行 `python3 scripts/practicum.py build --dir <workspace> --encoding both`，严禁用 `--only` 局部构建替代全量构建。
2. **严格发布核验**：运行 `python3 scripts/practicum.py check --dir <workspace> --profile release --strict --json`。
3. **唯一通过条件**：仅当整体状态为 `PASS` 且所有必需检查均通过时，才能向用户声明已完成最终交付。
4. **异常分级处置**：若出现 `FAIL`、`STALE`、`UNKNOWN`、`INCOMPLETE`、`MISSING`、`CORRUPT`、`MODIFIED`，须逐项报告具体原因并优先修复可自动解决的问题，再重跑第 1–2 步。
5. **唯一清单依据**：最终提交文件范围、名称与完整性以本次成功构建生成的 `build_manifest.json` 为准。
- **用户文件保护**：未登记为本工具生成的文件默认视为用户文件；已登记生成物若内容与历史哈希不一致，视为可能经过用户手工修改，必须保留原文件并报告冲突，绝不自动删除。
- **构建失败恢复**：任一构建阶段失败时，正式交付目录及上次成功构建清单必须原样保留；各构建模块严禁在事务提交前直接修改正式交付目录。

## 一、核心执行规则

1. **按需直答与进度提示**：完成阶段性成果或用户询问进度时，结合考核要求指出尚未完成的关键任务；单点问答、局部修改与排错直接交付结果，不附加固定模板的“下一步建议”。
2. **写 JSON 直接查规范与样例**：编写 `tfd`/`dfd`/`er`/`dd.json`/`relations.json`/`project_facts.json` 时，直接对照 `schemas/`、[`references/`](references/workspace.md) 或 `scripts/qa/examples/valid_project/`，勿通读 `.py` 源码反推字段。
3. **分级知识库检索（同任务内复用已检索依据）**：勿整篇读取课堂笔记或教材，改用 `python3 scripts/kb/search_kb.py "<关键词>"`：
   - **必检**：老师提交要求、每表行数、阶段硬红线、课堂 Oracle 规范（`p0`/`p1`）。
   - **按需检索**：3NF 范式/关系理论、E-R 规范、`exp`/`imp` 导入导出细节（`p0`–`p2`）。
   - **免检**：JSON 语法修复、PPT 字号/标题调整、局部脚本排错、文本翻译与润色。
4. **权威性裁决与冲突覆盖协议**（同层冲突时取较新日期，工作区真实文件优先于内置样例）：

   | 问题类型 | 首选权威来源 | 冲突覆盖顺序 |
   |---|---|---|
   | 提交物、权重、截止日期 | 用户提供的最新教师通知 → `config/course.yaml` | 最新教师通知 > `config/course.yaml` 与 `p0` > `p1` > `p2` |
   | DFD / DD / E-R 课程规范 | `references/practicum-requirements/` 与 `official-docs/` | 最新教师通知 > `p0` > `p1` > `p2` |
   | Oracle 19c 语法与排错 | `references/course-notes/README.md` 与官方文档 | Oracle 19c 技术事实 / 最新教师通知 > `p1` > `p2` |
   | 范式与关系理论定义 | `references/textbook/`（第 6 版）与课堂笔记 | 最新教师通知 > `p1` 课堂口径 > `p2` 教材 |

5. **Oracle 19c 规则四分类与技术口径**：
   - 环境硬锁定 **Oracle 19c + PL/SQL Developer**（`VARCHAR2`/`NUMBER`/`DATE`+`TO_DATE`/`FETCH FIRST`/`IDENTITY`/独立行 `/` / 显式 `COMMIT;`，禁 MySQL 方言）。
   - 校验结果严格区分四类：**`ORACLE_ERROR`**（环境兼容性/语法或运行错误）、**`COURSE_REQUIREMENT`**（每表 10–20 行、三层 DFD、六类对象等课程要求）、**`PORTABILITY_WARNING`**（如 30 字符标识符兼容提醒）、**`STYLE_SUGGESTION`**（编码风格建议）。
   - **`ORA-04091` 精确口径**：行级触发器（无论是 `BEFORE EACH ROW` 还是 `AFTER EACH ROW`）查询或修改正在变更的本表均可能触发变异表错误；仅修改当前行本身列值时可在 `BEFORE ... FOR EACH ROW` 直接赋 `:NEW.col`，需要跨行统计或聚合本表时应使用 **`COMPOUND TRIGGER`**。详见 [`references/oracle/README.md`](references/oracle/README.md)。
6. **隐私脱敏、4 级授权与数据诚信**：
   - 运行态凭证与 Cookie 仅存 `$HOME/.nwafu-db-practicum/`（`0600`）；输出与日志统一脱敏，**绝不打印裸 `UID`、`cpi`、姓名、学校或 Cookie 值**。
   - Cookie 导入推荐 `--cookie-file <path>` 或 `--cookie-stdin`，避免把 Cookie 原文写入 shell 参数或历史记录。
   - 超星 4 级授权（浏览器与 HTTP CLI 双端一致）：**`READ`**（只读免参数）｜**`DRAFT`**（`dowork-upload`/`dowork-save-draft`/`work-save-draft`/`ai-prefill`/`dialogue-prefill`/`work-prefill`/`work-attach` 均须 `--confirm-draft`，不提交）｜**`SEND`**（`ai-send` 与 `dialogue-send` 双端均须 `--auto-send --ack-risk`）｜**`SUBMIT`**（`dialogue-submit` 须 `--confirm-submit --ack-risk`）。**严禁无人值守自动提交考试/作业/签到或绕过验证码/门禁。**
   - 每表 **10–20 行**真实业务数据（禁用 `user1`/`张三`/`test`）；不编造运行结果、耗时或踩坑心得。
7. **交付物前后台分离、零泄漏与实机截图双模式**：
   - **前台（老师看）**：论文、PPT 画面与超星提交物只讲业务、设计与验证；**后台（学生看）**：Q&A 备答、补图清单、校验日志与时长控制仅放演讲备注或独立指引文档。
   - 按语境拦截内部脚本/中间文件/元工具名/模板批注与大厂黑话（详见 [`db-practicum-adaptation.md`](references/qu-ai-wei/db-practicum-adaptation.md#6-交付物零泄漏学生口吻与实机截图协议)），不误伤“智能 Agent 服务管理”“学生技能 Skill 认证”“待办 TODO 状态”“图书馆占位预约”等正常业务选题。
   - 无法直连 Oracle 实机时：**默认**放真实核心 SQL + 预期结果表并附补图清单与页码；**用户明确要求占位时**放全宽显式补图占位框（含图号、操作与预期要点）并附清单。
8. **事实包与自适应上下文隔离**：以 `specs/project_facts.json` 作为论文与答辩 PPT 共享的业务事实包。是否启用子代理按当前 Harness 能力与任务规模决定；核心要求是**写论文/PPT 时只读事实包与成果文件，不注入构建/QA 日志或内部源码**（详见 [`references/orchestration.md`](references/orchestration.md)）。

## 二、任务路由表

| 场景 | 参考文档 | 常用入口 |
|---|---|---|
| 查规范 / 课堂口径 / 教材 | [`references/kb/README.md`](references/kb/README.md) | `python3 scripts/kb/search_kb.py "<关键词>" [--tier p0\|p1\|p2]` |
| 初始化外部工作区 / 构建 / 总检 | [`references/workspace.md`](references/workspace.md) | `python3 scripts/practicum.py init\|build\|check` |
| 事实包与上下文隔离编排 | [`references/orchestration.md`](references/orchestration.md) | `specs/project_facts.json` + 独占目录分工 |
| 选题评估 / 交付规范与权重 | [`config/course.yaml`](config/course.yaml)、[`references/practicum-requirements/README.md`](references/practicum-requirements/README.md) | — |
| 需求分析（TFD / 三层 DFD / 五表 DD） | [`references/official-docs/requirements-analysis-guide.md`](references/official-docs/requirements-analysis-guide.md)、[`references/edraw/README.md`](references/edraw/README.md) | `python3 scripts/edraw/generate_edraw.py --mode tfd\|dfd ...` |
| 概念设计（分/全局 E-R） | [`references/official-docs/conceptual-design-videos.md`](references/official-docs/conceptual-design-videos.md)、[`references/official-docs/ch07-database-design-slides.md`](references/official-docs/ch07-database-design-slides.md)、[`references/edraw/README.md`](references/edraw/README.md) | `python3 scripts/edraw/generate_edraw.py --mode er ... [--out-attrs <attrs.typ\|.md>]` |
| 逻辑与物理设计 / 3NF / 跨产物 QA | [`references/official-docs/logical-physical-design-videos.md`](references/official-docs/logical-physical-design-videos.md)、[`references/qa/README.md`](references/qa/README.md)、[`references/textbook/chapters/ch06-关系数据理论.md`](references/textbook/chapters/ch06-关系数据理论.md) | `python3 scripts/qa/check_artifacts.py --profile draft\|release ...` |
| 表格导出（Typst / MD / 5-Sheet XLSX） | [`references/render/README.md`](references/render/README.md) | `python3 scripts/render/render_tables.py --dd <dd.json> --format all` |
| Oracle 19c 校验与编码打包 | [`references/oracle/README.md`](references/oracle/README.md) | `validate_oracle_sql.py` / `package_sql.py --encoding both` |
| Oracle `exp`/`imp` 备份迁移 | [`references/official-docs/oracle-import-export.md`](references/official-docs/oracle-import-export.md) | 按文档输出命令与步骤 |
| 超星 CLI 与托管浏览器副驾 | [`scripts/chaoxing/README.md`](scripts/chaoxing/README.md)、[`references/chaoxing-api/README.md`](references/chaoxing-api/README.md)、[`references/browser/managed-browser.md`](references/browser/managed-browser.md) | `cli.py` / `launch_managed_browser.py --nwafu` / `chaoxing_copilot.py` |
| 课程论文与 Typst 排版 | [`references/paper/README.md`](references/paper/README.md)、[`references/typst/guide.md`](references/typst/guide.md) | `typst compile templates/typst/starter.typ /tmp/out.pdf` |
| 中文去 AI 味润色 | [`references/qu-ai-wei/README.md`](references/qu-ai-wei/README.md)、[`references/qu-ai-wei/db-practicum-adaptation.md`](references/qu-ai-wei/db-practicum-adaptation.md) | 先读 [`upstream-rules.md`](references/qu-ai-wei/upstream-rules.md) |
| 5 分钟答辩 PPT 与审计 | [`references/ppt/README.md`](references/ppt/README.md) | `python3 scripts/ppt/build_pptx.py --spec <deck.json> --out <deck.pptx>` |
| 安装与环境体检 | [`references/install.md`](references/install.md) | `python3 scripts/doctor.py` |

## 三、三条全局防呆硬红线（不可逾越）

1. **AI 情景对话熔断红线（纯 CLI 优先）**：严格区分任务引擎 `--tab tasks` 下的计分 **`situationalDialogue`（4%）** 与非计分的 **`--tab ai-practice`（`aiPracticeAssistant`）**。`cli.py whoami` 登录态有效时，**优先全程纯 HTTP CLI**（`cli.py ai-practice-info --course <课程> [--plan <任务名>]` 经 `task.chaoxing.com/userStudyPlan/getToStudyUrl` 直取直链，**不要启动托管浏览器或用 CDP 扒 DOM**）；每轮直接跑单次 `cli.py dialogue-send --strict-style`（内置前置校验，不通过退出码 2 不发网，**严禁拆成 `dialogue-check-style` + `dialogue-send` 两次调用**），开聊前一次性读齐事实包与本阶段 spec 摘要且勿通读 `scripts/chaoxing/*.py`。仅当 `getToStudyUrl` 也拿不到直链或连续失败 **2 次**时，必须**立刻停手**请用户在浏览器打开 `--tab tasks` 任务页并复制 URL 传给 `--url`；**严禁猜 UUID、严禁 CDP 强注 Cookie、严禁下载前端 JS 逆向**，且**严禁在已有不一致草稿时盲目提交**。
2. **数据字典防偷懒与真实验收红线**：禁止批量用 `—` 敷衍 `relation` / `range` 等实质字段；生成 `.xlsx` 后必须**实际抽查每个 Sheet 的真实单元格内容**（严禁只打印 Sheet 名），并核查 **Oracle 19c UTF-8 字节长度**（中文占 3B，如 `男`/`女` 需 ≥ `CHAR(3)`/`VARCHAR2(3)`）与业务公式一致性（避免同一科目既加又减）。
3. **亿图 / SVG 全页视觉验收与 E-R 交付红线**：必须渲染并视觉检查**全部页面**（禁止抽检）；视觉模型报错或告警必须修到通过，**严禁拿正则 bbox 脚本掩盖视觉问题**；`.edx` 为**明文 XML**，禁止用 `zipfile` 乱检或把报错强行放行。**E-R 阶段硬规（视频 `2.1`–`2.2` + 2026-12-31 教师最新课堂口径）**：含多行明细单据须拆为主表 `(1)`—组成—`(n)` 细则；分/全局 E-R 图须纯黑白细线紧凑排版、**全正交直线/折线（严禁斜线）**、图内仅画实体/联系/基数（`1:1`/`1:n`/`m:n`/`m:n:p`），**严禁提交孤立“单实体+属性”图**；**每个分 E-R 图页面正下方须在亿图内放一个属性文本框**（`XX实体的属性：<u>主码</u>，属性2，……`，全局 E-R 图保持纯骨架），且超星阶段 2 仅需把**全部分 E-R + 全局 E-R 合并打包为单个多页签 `.edx` 源文件**上传至第一题（缺源文件直接 0 分）、第一/二题分别贴含下方属性文本框的完整分图截图与全局图截图；超星任务闯关从第 2 阶段起 AI 实践须达 **≥ 75 分**（教师口播 70–75+ 分）。

## 四、关键执行协议

- **超星联网分级**：计分 AI 实践情景对话（4%）在 Cookie 有效时**默认全程纯 HTTP CLI**（`cli.py ai-practice-info --course <课程> [--plan <任务名>]` → `dialogue-init --reuse-active` → 单次 `dialogue-send --strict-style` → `dialogue-submit`，无需启动浏览器/CDP）；仅在需要首次登录/刷新 Cookie、查看签名页、交最终作业或非计分自由陪练（`ai-practice` → `aiPracticeAssistant`）时启动托管浏览器 + `sync-cookies` / `chaoxing_copilot.py`；无浏览器或受阻时改用 `cli.py import-cookies --cookie-file <path>` 或 `--cookie-stdin`，AI 对话走文本接力；核心设计与校验工具全离线可用。AI 对话发言须遵守[学生口吻规范](references/qu-ai-wei/db-practicum-adaptation.md#5-超星-ai-对话学生口吻规范)（纯文本 60–260 字、零 Markdown、两拍自然推进：先接上轮再举具体例子提 1 问，由 `dialogue-send --strict-style` 单步拦截）；AI 概念回复一律以本地官方要求与校验结果复核。
- **工作区与交付目录**：项目文件一律写在技能仓库之外，上传或拷入机房时指向自动刷新的 **`交付成品/`**；临时调试、预览截图一律放入 `/tmp/` 或 `.tmp/`。
- **排版与润色门禁**：教师模板未下发前不臆造封面版式；答辩 PPT 默认由纯标准库 `build_pptx.py` 生成 8–10 页可编辑 `.pptx`（零外部依赖并自动审计）；流水线内用 `qu-ai-wei` **内嵌模式**，严禁改动 SQL/PL-SQL、对象名、E-R 基数、3NF 推导与实测数值。
