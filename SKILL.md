---
name: nwafu-db-practicum
description: 西农数据库实践实训助手（NWAFU Database Practicum Assistant）。以西北农林科技大学《数据库综合实践》官方 P0 规范（6 阶段进度、三层 DFD 与五表数据字典、自底向上分/全局 E-R 图、3NF 关系模式与视图索引、Oracle SQL/PL-SQL 实施与 10-20 行真实数据、课程论文与 5 分钟 PPT 汇报）为核心驱动，整合《数据库原理与应用》课堂笔记、托管浏览器协作、超星学习通任务与资料获取（chaoxing-api）、Typst 教师模板转换与编译、以及基于 qu-ai-wei 的简体中文去 AI 味润色。适用于西农数据库综合实践全周期的设计、Oracle 编码调试、任务核对、报告排版与正文打磨。
---

# 西农数据库实践实训助手（`nwafu-db-practicum`）

面向西北农林科技大学（NWAFU）《数据库综合实践》课程的全流程、可迁移 Agent Skill。**所有设计与文档产物均以官方 P0 实训规范为最高约束，全部 SQL/PL-SQL 实现严格面向 Oracle 数据库。**

> **便携与迁移约定**：本技能内全部路径引用均使用相对路径与 `$HOME` / 环境变量，不依赖特定机器目录或第三方 Python 依赖包，可直接跨 macOS / Linux / Windows 迁移使用。

---

## P0 最高优先级：官方实训规范与 6 阶段驱动流程

开始任何需求分析、建模、Oracle 编码、论文撰写或汇报准备前，**必须先读取** [`references/practicum-requirements/README.md`](references/practicum-requirements/README.md)，并按阶段对照 [`references/course-notes/README.md`](references/course-notes/README.md) 中的西农《数据库原理与应用》课堂笔记与 Oracle 教学口径。

### 成绩评定与投入优先级

$$\text{课程总评成绩} = \text{论文及成果} \times 50\% + \text{交流汇报} \times 20\% + \text{超星} \times 20\% + \text{考勤} \times 10\%$$

其中 **超星平台（20%）** = 阶段成果（60%，折合总评 12%）+ 任务点（20%，折合 4%）+ AI 实践（20%，折合 4%）。

1. **核心权重（62%）**：高质量完成阶段一至阶段四设计、12/30 与 1/1 超星阶段提交、Oracle 实施与最终课程论文。
2. **答辩权重（20%）**：1 月 8 日下午分班汇报（每人约 5 分钟，需制作精炼 PPT）。
3. **保底零失分（18%）**：按时完成机房考勤（二层中 202-A），补齐超星任务点与 AI 实践。

### 六阶段里程碑与硬性交付清单

| 阶段 | 时间节点 | 核心任务与硬性要求 | 关键参考 |
|---|---|---|---|
| **阶段一：需求分析** | **12月28日—12月30日** | 自顶向下绘制**三层数据流程图（DFD）**（顶层/二层/三层，父子图数据流守恒）；编写**五类二维表数据字典（DD）**（数据项、数据结构、数据存储、数据处理、数据流）且与 DFD 逐一对应；**12月30日下午**提交至超星学习通 | [P0 规范 §三](references/practicum-requirements/README.md)、[第11周笔记](references/course-notes/数据库原理与应用/2026-11-16%20第11周%20第三范式、数据库设计概述与故障恢复.md) |
| **阶段二：概念结构设计** | **12月31日—1月1日** | 采用**自底向上**方法：先按业务模块抽象绘制**分 E-R 图**，再消除属性/命名/结构冲突并合成**全局 E-R 图**（明确标出实体、属性、主码及 `1:1`/`1:n`/`m:n` 联系）；**1月1日下午**提交至超星学习通 | [P0 规范 §三](references/practicum-requirements/README.md)、[课程笔记索引](references/course-notes/README.md) |
| **阶段三：逻辑与物理设计** | **1月4日** | ① 全局 E-R 转关系模式（标明 PK/FK）；② 逐表写出函数依赖与范式证明，**每个关系模式必须达到 3NF**（分解须保证无损连接与保持依赖）；③ 设计外模式**视图（View）**；④ 物理设计完成**索引（Index）**规划 | [P0 规范 §三](references/practicum-requirements/README.md)、[课程笔记索引](references/course-notes/README.md) |
| **阶段四：Oracle 实施** | **1月5日—1月6日** | 严格使用 **Oracle SQL / PL-SQL** 建立二维表与三类完整性约束，导入**每张表 10–20 行真实自收集原始数据**（显式 `COMMIT`），并建立验证**索引、视图、存储过程、触发器** | [P0 规范 §三](references/practicum-requirements/README.md)、[Oracle 教学口径](references/course-notes/README.md#三nwafu-课堂-oracle-语法与设计口径备忘) |
| **阶段五：课程论文撰写** | **1月7日** | 汇总阶段一至四全套设计、SQL 脚本与实测结果，按教师官方格式转换为 Typst 排版编译，并以 `qu-ai-wei` 去 AI 味审校 | [`references/typst/guide.md`](references/typst/guide.md)、[`references/qu-ai-wei/db-practicum-adaptation.md`](references/qu-ai-wei/db-practicum-adaptation.md) |
| **阶段六：汇报与终稿提交** | **1月8日** | **1月8日下午**分班汇报交流（每人 **~5 分钟**，配精炼 **PPT**）；根据反馈修改完善课程论文并提交全部综合实践材料 | [P0 规范 §三](references/practicum-requirements/README.md) |

### Oracle 语法强制红线（严禁 MySQL 方言）

- **数据类型**：统一使用 `VARCHAR2(n)`、`CHAR(n)`、`NUMBER(p,s)`、`DATE`（配 `TO_DATE('YYYY-MM-DD', 'YYYY-MM-DD')`）、`CLOB`；严禁使用 `AUTO_INCREMENT`、`DATETIME`、`ENUM`、`LIMIT`、`DELIMITER`。
- **事务与脚本**：DDL 隐式提交，DML（数据插入）后必须显式执行 `COMMIT;`；PL/SQL 存储过程/触发器块末尾按 PL/SQL Developer / SQL*Plus 规范保留独立行 `/`；删表遇外键依赖使用 `DROP TABLE ... CASCADE CONSTRAINTS`。
- **触发器避坑**：修改本表列值必须使用 `BEFORE INSERT OR UPDATE ON tbl FOR EACH ROW` 并直接给 `:NEW.列名` 赋值，严禁在 `AFTER` 触发器中 `UPDATE` 本表（避免 Oracle mutating-table 报错）。详见 [`references/course-notes/README.md`](references/course-notes/README.md)。

---

## 支撑模块与操作流程

### 1. 托管浏览器与超星学习通协作（只读核查与资料下载）

详细规范见 [`references/browser/managed-browser.md`](references/browser/managed-browser.md) 与 [`references/chaoxing-api/README.md`](references/chaoxing-api/README.md)。所有脚本均为零第三方依赖的 Bash + Python 3.10+ 标准库实现。

1. **启动/复用可见托管浏览器**（独立 Profile `$HOME/.nwafu-db-practicum/chrome-profile`，状态写入 `$HOME/.nwafu-db-practicum/browser-state.json`，本地 CDP 端口自动分配 `9222..9239`）：
   ```bash
   # 打开超星通用登录页（支持学习通扫码 / 账号密码 / 单位账号）
   bash scripts/browser/launch_managed_browser.sh
   # 或直接打开西北农林科技大学机构登录页（fid=2298）
   bash scripts/browser/launch_managed_browser.sh --nwafu
   ```
   **登录必须由用户在可见窗口中亲自完成，助手严禁绕过验证码或登录门禁。**

2. **通过 CDP 检查页面或同步 Cookie 到超星 CLI**：
   ```bash
   python3 scripts/browser/cdp_client.py status
   python3 scripts/chaoxing/cli.py sync-cookies
   python3 scripts/chaoxing/cli.py whoami
   ```

3. **拉取课程、作业截止时间、实训任务书与附件**：
   ```bash
   python3 scripts/chaoxing/cli.py courses --filter 数据库
   python3 scripts/chaoxing/cli.py homeworks --course 数据库
   python3 scripts/chaoxing/cli.py homework-detail --course 数据库 --work 实践 --json --out /tmp/task.json
   python3 scripts/chaoxing/cli.py download --objectid <objectid> --dir ./materials
   ```
   若遇到需前端 JS 动态渲染的模块（如章节 `zj`、部分资料页 `zl`）或需最终人工确认提交阶段成果，改用 `scripts/browser/cdp_client.py` 辅助查看，并由用户在托管浏览器中亲自确认提交。

### 2. Typst 论文排版与「教师官方模板 → Typst」转换工作流

详细指南见 [`references/typst/guide.md`](references/typst/guide.md)，当前模板目录见 [`templates/typst/README.md`](templates/typst/README.md)。

- **当前状态（不臆造官方版式）**：在教师正式下发《数据库综合实践》课程论文 Word/PDF 模板前，[`templates/typst/starter.typ`](templates/typst/starter.typ) 仅作为离线零告警的最小起步/冒烟测试脚手架。
- **收到教师官方模板后**：按 [`references/typst/guide.md`](references/typst/guide.md) 的「教师模板转 Typst 重建指南」，先提取纸张与页边距、Word 字号对应 `pt`、封面网格表、中英文标题编号层级（`1.1` 或 `一、（一）1.`）、页眉页脚与图表编号规则，再在 `templates/typst/` 下落地正式模板并与官方示例逐页视觉比对。
- **跨平台字体预设编译**（编译产物输出至临时目录，切勿提交 PDF 到仓库）：
  ```bash
  # macOS（默认） / Windows / Linux / 已安装思源字体环境
  typst compile templates/typst/starter.typ /tmp/nwafu-typst-starter.pdf
  typst compile --input platform=windows templates/typst/starter.typ /tmp/nwafu-typst-starter.pdf
  typst compile --input platform=linux templates/typst/starter.typ /tmp/nwafu-typst-starter.pdf
  typst compile --input platform=source-han templates/typst/starter.typ /tmp/nwafu-typst-starter.pdf
  ```

### 3. 中文去 AI 味润色（`qu-ai-wei` 自包含规则集）

完整规则与适配说明见 [`references/qu-ai-wei/README.md`](references/qu-ai-wei/README.md)（vendored 上游 `v0.12.0`，MIT License，无需额外安装外部 skill）。

- **默认流水线模式（Embedded Mode）**：在将章节文本写入 `.typ` 编译 PDF 前，先读 [`references/qu-ai-wei/db-practicum-adaptation.md`](references/qu-ai-wei/db-practicum-adaptation.md) 与 [`references/qu-ai-wei/upstream-rules.md`](references/qu-ai-wei/upstream-rules.md)（按需查阅 [`pattern-catalog.md`](references/qu-ai-wei/pattern-catalog.md) 与 [`editing-boundaries.md`](references/qu-ai-wei/editing-boundaries.md)），以内嵌模式仅输出干净正文，**不得向 `.typ` 正文注入 `【门检】` 或 `【打磨报告】`**。
- **交互式单章审校模式（Normal Mode）**：当用户明确要求“把这段/这一章去 AI 味”或查看改动依据时，按 `upstream-rules.md` 普通模式输出 `【门检】`、终稿、`【打磨报告】`（及必要时的 `【需作者确认】`）。
- **严格保护清单**：SQL/PL-SQL 代码块、表名/列名/约束名/触发器与存储过程标识符、E-R 基数、1NF–3NF 函数依赖推导、真实执行截图/耗时数据、Typst 语法标记及专业术语必须原样保留；缺乏真实实测数据或个人踩坑事实时**立即停手向用户确认，严禁编造数据或心得体会**。
- **合规边界**：仅用于提升工程实录感与语言清晰度，不用于规避学校或课程的查重与 AIGC 规范。

---

## 安全与学术诚信红线

1. **严禁索要、输出或提交凭证**：绝不让用户在对话中发送密码、验证码、Cookie 或 Token；若文本含疑似凭证须立即停止处理；浏览器 Profile 与 Cookie 仅存放在 `$HOME/.nwafu-db-practicum/`（权限 `0600`），严禁写入或提交到仓库。
2. **严禁绕过平台门禁**：绝不绕过验证码、防刷挑战或身份认证，不代做或刷取考勤、任务点、AI 实践。
3. **坚持真实设计与真实数据**：每表 10–20 行原始数据必须贴合真实业务语境，SQL、触发器、存储过程与运行输出必须经 Oracle 实测验证，不编造不存在的运行结果。

---

## 仓库目录索引

| 路径 | 用途 |
|---|---|
| [`references/practicum-requirements/README.md`](references/practicum-requirements/README.md) | **P0 官方要求总规范**：6 阶段进度、硬性产物清单、成绩权重、机房与指导老师安排 |
| [`references/course-notes/README.md`](references/course-notes/README.md) | **课堂笔记索引**：《数据库原理与应用》18 篇笔记按实训阶段映射与 Oracle 语法口径备忘 |
| [`references/course-notes/数据库原理与应用/`](references/course-notes/数据库原理与应用/00-课堂笔记索引.md) | 完整 18 篇课堂笔记与配套板书/录屏截图（全相对路径，可离线迁移） |
| [`references/browser/managed-browser.md`](references/browser/managed-browser.md) | 可见持久化托管浏览器与 CDP 使用说明 |
| [`scripts/browser/launch_managed_browser.sh`](scripts/browser/launch_managed_browser.sh) | 跨平台托管浏览器启动/复用脚本（支持 `--nwafu`） |
| [`scripts/browser/cdp_client.py`](scripts/browser/cdp_client.py) | 零依赖 Python 3 CDP 控制工具（状态/标签页/正文/截图/Cookie 导出） |
| [`references/chaoxing-api/README.md`](references/chaoxing-api/README.md) | 超星学习通 API 架构、DOM 解析规范与 NWAFU 查询工作流 |
| [`scripts/chaoxing/cli.py`](scripts/chaoxing/cli.py) | 零依赖超星学习通只读 CLI（配套 `cdp_cookies.py`、`client.py`、[`README.md`](scripts/chaoxing/README.md)） |
| [`references/typst/guide.md`](references/typst/guide.md) | Typst 跨平台字体配置、数据库报告排版片段与**教师模板转 Typst 重建指南** |
| [`templates/typst/starter.typ`](templates/typst/starter.typ) | 离线零告警最小 Typst 起步/冒烟脚手架（说明见 [`templates/typst/README.md`](templates/typst/README.md)） |
| [`references/qu-ai-wei/README.md`](references/qu-ai-wei/README.md) | 自包含 `qu-ai-wei` v0.12.0 规则集入口及数据库实践专项适配指南 [`db-practicum-adaptation.md`](references/qu-ai-wei/db-practicum-adaptation.md) |
