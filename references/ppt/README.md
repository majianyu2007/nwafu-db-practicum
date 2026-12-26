# 5 分钟答辩 PPT 工作流（`references/ppt/`）

适配 `nature-paper2ppt` v2.0.0（[`upstream-paper2ppt.md`](./upstream-paper2ppt.md)）用于《数据库综合实践》5 分钟交流汇报（8–10 页，占总评 20%）。**幻灯片正文**与**逐页口语讲稿**双端均须过 [`qu-ai-wei`](../qu-ai-wei/README.md) 门禁。

## 一、产出路由

| 需求 | 工具 | 产出物 |
|---|---|---|
| **默认**：可编辑 16:9 PPTX + 演讲备注 | [`scripts/ppt/build_pptx.py`](../../scripts/ppt/build_pptx.py)（默认自动调 [`audit_pptx_quality.py`](../../scripts/ppt/audit_pptx_quality.py)，加 `--no-audit` 可跳过） | `output/defense_5min.pptx` + 审计摘要 |
| **可选**：离线 Typst 16:9 PDF | [`scripts/ppt/typst_slides_starter.typ`](../../scripts/ppt/typst_slides_starter.typ) | `defense_5min.pdf` + 讲稿 `.md` |
| **可选**：Markdown（Marp / Reveal.js） | 按下方 8–10 页结构分页 + HTML 注释备注 | `defense_5min.md` |

`build_pptx.py` 支持 `cover`/`bullets`/`two_col`/`table`/`code`/`summary` 版式与 PNG/JPEG 嵌图（无需 `python-pptx` 或 `Pillow`）。仅需复杂图像裁剪/PDF 抽图时才在项目 `.venv`/`uv` 中按需装 `Pillow`/`PyMuPDF`。

## 二、5 分钟页序（8 页基线，最多 10 页）

总时长 **~300 秒**（30–40 s/页），讲稿约 **900–1100 字**（200 字/分钟）：

| 页码 | 主题 | 用时 | 版式 | 必放内容 |
|---:|---|---:|---|---|
| 1 | 封面 | ~15 s | `cover` | 选题名、业务一句话、Oracle 19c (`orcl`)、姓名/学号占位 |
| 2 | 背景与需求 | ~30 s | `claim-led` + 侧栏 | 2–3 个痛点、中小型范围与角色边界、四阶段概览 |
| 3 | 需求分析 | ~40 s | `figure-dominant` | 顶层/细化 DFD + 五表 DD 核心摘要 |
| 4 | 概念设计 | ~40 s | `70/30` | 全局/分 E-R + 冲突消解与冗余取舍 |
| 5 | 逻辑与物理设计 | ~45 s | `comparison` 表格 | 关系模式（PK/FK）、代表性 3NF 分解、视图与索引 |
| 6 | Oracle 19c 实施 | ~45 s | 左统计 + 右代码 | 约束与数据规模（每表 **10–20 行**）+ 1–2 个过程/触发器片段 |
| 7 | 运行效果与验证 | ~45 s | 双图 | 正常调用截图 + 约束/触发器拦截截图（`ORA-00001`/`ORA-02291`/`ORA-20001`） |
| 8 | 总结与改进 | ~40 s | `discussion` 双栏 | 真实踩坑复盘、局限性与追问预案、致谢 |

第 6/7 页内容过密时**拆页至 9–10 页**，勿缩小字号。

## 三、执行流程（5 步）

1. **术语台账**：从 JSON、SQL、`.typ` 与截图抽取对象名、行数、真实报错，全程逐字统一；缺失项保留 `[待补截图]`/`[待填]`，**不编造**。
2. **页序与节奏**：套用 8–10 页结构，避免连续复用同一版式。
3. **图表资产**：复用 `scripts/edraw/` 导出的 `.svg`/`.png` 与 PL/SQL Developer 截图，裁剪时勿切掉主码下划线、基数、`ORA-*` 报错码或表头。
4. **双端 `qu-ai-wei` 门禁（Embedded Mode）**：静默读取 [`db-practicum-adaptation.md`](../qu-ai-wei/db-practicum-adaptation.md) 与 [`upstream-rules.md`](../qu-ai-wei/upstream-rules.md)，不向备注或 `.typ` 注入 `【门检】`/`【打磨报告】`。
5. **生成与审计**：
   - PPTX：`python3 scripts/ppt/audit_pptx_quality.py output/defense_5min.pptx --expected-minutes 5 --report output/pptx_audit.md --fail-on high`（`--json` 可无参输出 stdout 或指定路径），修完 `high` 与可修 `medium` 问题后再交付；无 PowerPoint 时可用 macOS Keynote 或 LibreOffice（`soffice --headless --convert-to pdf`）做可选渲染预览。
   - Typst：`typst compile` 须 **0 errors, 0 warnings**，并附过门禁的讲稿 Markdown。

## 四、双端语体与红线

| 对象 | 语体 | 约束 | 改写示例 |
|---|---|---|---|
| 幻灯片正文 | 精炼工程短语 + 结论式标题 | 单条 ≤18 汉字，每页 2–4 条 | ❌ `值得一提的是，本系统完美满足了 3NF` → ✅ `选课 m:n 联系拆独立表 t_enroll，消除冗余，满足 3NF` |
| 逐页讲稿 | 克制自然的答辩口语书面语 | 每页 60–140 字，总计 ~900–1100 字 | ❌ `通过上述触发器赋能了库存一致性管理` → ✅ `插入借阅记录前，触发器先查库存，不够就报错拦截。` |

**红线**：不改任何表/列/约束/索引/视图/过程/触发器名、SQL/PL-SQL 与 `ORA-*` 码；不把 10–20 行小样本夸大为高并发/生产级；不编造未发生的报错或心得；发现未脱敏凭据/Cookie/Token 立即停手要求替换为 `[REDACTED]`。

相关文档：[`upstream-paper2ppt.md`](./upstream-paper2ppt.md)、[`../practicum-requirements/README.md`](../practicum-requirements/README.md)、[`../edraw/README.md`](../edraw/README.md)、[`../typst/guide.md`](../typst/guide.md)。
