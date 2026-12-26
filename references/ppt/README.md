# NWAFU《数据库综合实践》5 分钟答辩 PPT 工作流（`references/ppt/`）

> **Agent 使用协议**：本目录将本地 `nature-paper2ppt` v2.0.0 汇报方法论（见 [`upstream-paper2ppt.md`](./upstream-paper2ppt.md)）适配为**西北农林科技大学《数据库综合实践》（Oracle 19c + PL/SQL Developer）5 分钟交流汇报（约 8–10 页，占总评 20%）**专用流水线，并在**幻灯片正文**与**逐页口语讲稿**两端强制接入 [`qu-ai-wei`](../qu-ai-wei/README.md) 去 AI 味门禁。

---

## 一、多格式产出路由

| 用户需求 | 默认/可选工具 | 产出物 | 依赖说明 |
|---|---|---|---|
| **默认（推荐）**：可编辑答辩 PPT + 内嵌演讲备注 | [`scripts/ppt/build_pptx.py`](../../scripts/ppt/build_pptx.py)（基于 JSON 规格，见 [`sample_defense_deck.json`](../../scripts/ppt/examples/sample_defense_deck.json)）+ 自动调用 [`audit_pptx_quality.py`](../../scripts/ppt/audit_pptx_quality.py) | `output/defense_5min.pptx` + 质检摘要 | **纯 Python 3 标准库（零第三方依赖）**，无需 `python-pptx` 或 `Pillow`；PNG/JPEG 等比嵌图与 XML 质检均为纯标准库 |
| **可选（用户点名 Typst）**：轻量离线 PDF 幻灯片 | [`scripts/ppt/typst_slides_starter.typ`](../../scripts/ppt/typst_slides_starter.typ) | `defense_5min.pdf` + 独立讲稿 `.md` | 仅需本地 `typst` CLI，**零 `@preview` 外网依赖** |
| **可选（用户点名 Marp / Reveal.js）**：Markdown 幻灯片 | 按本页 8–10 页结构输出 Markdown（`<!-- _class: ... -->` 或 `---` 分页）+ HTML 注释备注 | `defense_5min.md` | 不强制预装 Node 工具 |

> **环境原则**：默认 `.pptx` 生成器 `build_pptx.py` 仅使用 Python 3 标准库，支持 `cover`、`bullets`、`two_col`、`table`、`code`、`summary` 六种 16:9 版式并自动执行 `audit_pptx_quality.py` 质检（加 `--no-audit` 可跳过，`--json` 输出机器可读摘要）。仅当需要超出该范围的复杂图裁剪/PDF 抽图时，才建议在项目 `.venv` 或 `uv` 环境按需安装 `Pillow` / `PyMuPDF`，绝不修改系统 Python。

---

## 二、5 分钟核心页序（8 页基线，最多扩至 10 页）

按 `methods`（**problem-to-solution**）主线组织，总时长控制在 **~300 秒**（约 **30–40 s/页**），口语讲稿总量约 **900–1100 汉字/词**（按 200 字/分钟估算）：

| 页码 | 主题 | 建议用时 | 建议版式 | 必放核心内容 |
|---:|---|---:|---|---|
| 1 | 封面 | ~15 s | `cover` | 选题名、核心业务场景一句话、Oracle 19c (`orcl`)、姓名/学号占位 |
| 2 | 选题背景与核心业务需求 | ~30 s | `claim-led` + 侧栏概览 | 原有流程 2–3 个具体痛点、中小型范围与角色边界、四阶段交付总览 |
| 3 | 需求分析 | ~40 s | `figure-dominant` | 顶层/细化 DFD（优先复用 `scripts/edraw/` SVG/PNG）+ 五表数据字典核心摘要 |
| 4 | 概念设计 | ~40 s | 不对称 `70/30` | 全局 E-R 图（或核心分 E-R 合并对照）+ 属性/命名/结构冲突消解与冗余取舍 |
| 5 | 逻辑与物理设计 | ~45 s | `comparison` 表格 + 双要点 | 核心关系模式（PK/FK）、代表性 3NF 分解亮点、外模式视图与物理索引策略 |
| 6 | Oracle 19c 实施亮点 | ~45 s | 左统计 + 右代码 | 表约束与真实数据规模（每表 **10–20 行**）+ 1–2 个高含金量存储过程/触发器片段 |
| 7 | PL/SQL Developer 运行效果与关键验证 | ~45 s | 双图并列 / 上下 | 正常路径/过程调用截图 + 约束/触发器拦截报错截图（如 `ORA-00001`/`ORA-02291`/`ORA-20001`） |
| 8 | 总结、不足与改进方向 | ~40 s | `discussion` 双栏 | 真实踩坑复盘（无则克制汇总并提醒补充）、局限性 + **答辩高频追问预案**、致谢 |

**扩展规则（9–10 页）**：当第 6 页 PL/SQL 代码或第 7 页运行截图过密、导致字号偏小或图注拥挤时，**拆页**而不是缩小字号——可拆为「存储过程演示 / 触发器演示」或单列「答辩追问预案/致谢」备用页。

---

## 三、Agent-First 执行流程（5 步闭环）

1. **汇总事实与建立术语台账**：从已完成的项目材料（DFD/E-R JSON、DDL/PL-SQL 脚本、论文 `.typ`、实测截图）抽取对象名、表行数、真实报错与设计亮点，建立 Terminology Ledger（表名、列名、约束名、视图/索引/过程/触发器名全程逐字统一；缺失数据保留 `[待补截图]`/`[待填]`，**绝不编造**）。
2. **规划页序与视觉节奏**：套用上方 8–10 页结构，为每页指定结论式标题与版式角色，避免连续多页复用同一“左图右栏”或“三等分卡片”模板。
3. **准备图表资产**：复用 `scripts/edraw/` 导出的 `.svg`/`.png` 与 PL/SQL Developer 实测截图，写入 `output/assets/figures/` 并做裁剪 QA（严禁裁掉主码下划线、基数、`ORA-*` 报错码、表头或列标题）。
4. **双端强制 `qu-ai-wei` 门禁（Embedded Mode，详见第四节）**：生成每页的**标题/要点/图注/takeaway**和**逐页口语讲稿**后，在写入 `.pptx` 或 `.typ` 前静默过一遍去 AI 味规则，确保术语零漂移、零 AI 套话、口语自然不超时。
5. **生成与质检回环**：
   - `.pptx` 交付：运行 `python3 scripts/ppt/audit_pptx_quality.py output/defense_5min.pptx --expected-minutes 5 --report output/pptx_audit.md --fail-on high`，修复所有 `high` 及可修 `medium` 问题后再交付，摘要写入 `output/qa_report.md`。
   - Typst 交付：运行 `typst compile` 校验 **0 errors, 0 warnings**（可切换 `--input platform=windows|linux|source-han`），并单独交付一份过完 `qu-ai-wei` 门禁的逐页讲稿 Markdown。

---

## 四、强制 `qu-ai-wei` 门禁（幻灯片正文 + 逐页讲稿双覆盖）

执行任何幻灯片或讲稿定稿前，Agent **必须**静默读取并使用 **Embedded Mode**（不向幻灯片备注或 `.typ` 注入 `【门检】`/`【打磨报告】`）：

1. [`../qu-ai-wei/db-practicum-adaptation.md`](../qu-ai-wei/db-practicum-adaptation.md)（受保护要素、Oracle 19c 术语白名单、凭据红线、零编造铁律）
2. [`../qu-ai-wei/upstream-rules.md`](../qu-ai-wei/upstream-rules.md)（仲裁顺序、AI 句式清理与停手边界）

**双端不同语体要求**：

| 对象 | 目标语体 | 长度与硬约束 | 典型改写示例 |
|---|---|---|---|
| **幻灯片正文**（标题 / 要点 / 图注 / 结论条） | 精炼工程短语 + 结论式标题 | 单条要点建议 ≤18 汉字，每页 2–4 条；不写整段话 | ❌ `值得一提的是，本系统不仅实现了数据解耦，更完美满足了 3NF` → ✅ `选课 m:n 联系拆独立表 t_enroll，消除冗余，满足 3NF` |
| **5 分钟逐页讲稿**（PPTX Notes / 伴随讲稿） | 克制自然的答辩口语书面语 | 每页 60–140 字，总计 ~900–1100 字（≈4.5–5.5 min）；可自然口语转场，不念字面、不堆“各位老师值得注意的是” | ❌ `总的来说，通过上述触发器赋能了库存一致性管理` → ✅ `这一步的重点是防止超借。插入借阅记录前，触发器先查库存，不够就直接报错拦截。` |

**绝对红线**：
- 严禁改动任何表名、列名、约束名、索引名、视图名、过程/触发器名、SQL/PL-SQL 片段与 `ORA-*` 报错码。
- 严禁把 10–20 行小样本验证夸大为“支持高并发/生产级/大幅提升查询性能”。
- 严禁替学生编造没发生过的调试报错或熬夜心得。
- 发现未脱敏密码、真实连接串、Cookie 或 Token 立即停手并要求替换为 `[REDACTED]`。

---

## 五、相关文档

- [`upstream-paper2ppt.md`](./upstream-paper2ppt.md)：`nature-paper2ppt` v2.0.0 核心方法论、版式预算、图表裁剪门禁、自检分级与术语台账规则
- [`../practicum-requirements/README.md`](../practicum-requirements/README.md)：官方技术交付标准（模块六：~5 分钟交流汇报 PPT，占总评 20%）
- [`../edraw/README.md`](../edraw/README.md)：DFD / Chen E-R `.edx` + `.svg` 图源生成
- [`../typst/guide.md`](../typst/guide.md)：跨平台 Typst 字体预设与编译规范
