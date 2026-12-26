# 5 分钟答辩 PPT 工作流（`references/ppt/`）

> **零依赖直出 `.pptx`**：**直接运行内置纯标准库 `scripts/ppt/build_pptx.py` 生成 `.pptx`（无需安装 `python-pptx`）**！

本目录内嵌完整 `nature-paper2ppt` 设计与自审规范（[`nature-paper2ppt/`](./nature-paper2ppt/core/workflow.md)），并针对西北农林科技大学《数据库综合实践》5 分钟课程答辩（8–10 页，占总评 20%）做了**课堂大字号、满画布、去 AI 味、零泄漏**覆盖。

## 一、内嵌 `nature-paper2ppt` 参考

| 文件 | 核心内容 |
|---|---|
| [`nature-paper2ppt/core/principles.md`](./nature-paper2ppt/core/principles.md) | 论点驱动、精益模式、真实证据原则 |
| [`nature-paper2ppt/core/workflow.md`](./nature-paper2ppt/core/workflow.md) | 9 步端到端工作流（含强制渲染预览自审回环） |
| [`nature-paper2ppt/core/output-and-quality.md`](./nature-paper2ppt/core/output-and-quality.md) | 交付规范与诚实性红线 |
| [`nature-paper2ppt/core/toolchain.md`](./nature-paper2ppt/core/toolchain.md) | 跨平台零依赖 Python 工具链快路径 |
| [`nature-paper2ppt/design-and-layout.md`](./nature-paper2ppt/design-and-layout.md) | 视觉节奏、大字号层级、满画布排版、大学生自然口吻 |
| [`nature-paper2ppt/figure-assets.md`](./nature-paper2ppt/figure-assets.md) | 图表选材、原生表格 vs 截图、裁剪硬门禁 |
| [`nature-paper2ppt/self-review.md`](./nature-paper2ppt/self-review.md) | 渲染预览自审清单与 `high`/`medium`/`low` 缺陷分级 |

## 二、产出路由

| 需求 | 工具 | 产出物 |
|---|---|---|
| **默认**：可编辑 16:9 PPTX + 演讲备注 | [`scripts/ppt/build_pptx.py`](../../scripts/ppt/build_pptx.py)（支持 `cover`/`bullets`/`two_col`/`table`/`code`/`summary`/`closing`） | `答辩PPT.pptx` |
| **强制自审**：逐页渲染 PNG | [`scripts/ppt/render_pptx_preview.py`](../../scripts/ppt/render_pptx_preview.py)（LibreOffice + `pdftoppm`/`gs`） | `/tmp/ppt-preview/slide-*.png` |
| **可选**：离线 Typst 16:9 PDF | [`scripts/ppt/typst_slides_starter.typ`](../../scripts/ppt/typst_slides_starter.typ) | `答辩PPT.pdf` |

## 三、课堂答辩视觉硬规范（覆写小字号期刊默认）

- **字号下限（后排清晰可读）**：封面/封底横幅 **36–44 pt**，页标题 **24–28 pt**，卡片与要点正文 **16–18.5 pt**，表格表头 **16 pt** / 正文 **14–14.5 pt**，图注 **14 pt**，代码 **11.5–13.5 pt**；**仅右下角页码允许 12 pt**。
- **满画布无废留白**：正文区 `1.43" → 6.95"`（占画布垂直高度约 74%），通过拉高卡片、表格行高和代码区均匀填满，杜绝底部空掉 35%。
- **前后台受众物理分离（铁律）**：
  - **前台（老师看）**：PPT 画面、课程论文正文、超星上传文件 —— 仅呈现系统业务、数据库设计、SQL 实现、验证结果与项目自身局限；
  - **后台（学生看）**：Q&A 备答思路、截图替换操作清单、脚本校验报告、演讲时长控制 —— **仅写入演讲备注（`notes`）或独立的学生操作指引文档**，绝不进入前台幻灯片或正文。
- **页面零元信息垃圾与零小抄**：严禁在画面出现 `建议用时`、`本页要点`、`待补截图`、`占位`、`微调间距`、`TODO`、`连库实跑后可换`、`替换为真实截图`，以及 `常见提问`/`提问准备`/`Q/A` 小抄；`seconds` 仅用于演讲备注 pacing 估算，`takeaway` 旧字段静默忽略。
- **封底致谢页**：统一使用 `closing` 版式（深绿全宽横幅「请各位老师批评指正！」），与封面呼应。

## 四、5 分钟页序（9 页基线，8–10 页弹性）

| 页码 | 主题 | 版式 | 必放内容 |
|---:|---|---|---|
| 1 | 封面 | `cover` | 深绿横幅选题名、副标题、汇报人/教师/Oracle 19c 环境 |
| 2 | 背景与范围 | `bullets` | 3 张高卡片写清实际麻烦 + 底部角色与数据规模条 |
| 3 | 需求分析 | `two_col` | 3 层/5 类统计 + 主业务流程图（或嵌入 Edraw 导出 PNG） |
| 4 | 概念设计 | `two_col` | 合并冲突处理 + 核心实体基数（或嵌入全局 E-R PNG） |
| 5 | 逻辑与物理设计 | `table` | 全宽原生表格：主外码、约束、3NF 要点、样本量（10–20 行） |
| 6 | Oracle 19c 实现 | `code` | 全高 SQL/PL-SQL 关键片段 + 右侧 3 张防错说明卡 |
| 7 | 测试与验证 | `two_col` | 正常路径 + `ORA-*` 异常拦截对照（有截图则直接嵌图） |
| 8 | 总结与改进 | `summary` | 调试复盘与核心成果 + 已知局限与后续改进（**Q&A 备答只放演讲备注**） |
| 9 | 封底致谢 | `closing` | 全宽深绿横幅「请各位老师批评指正！」 |

## 五、自动审计硬阻断（`audit_pptx_quality.py --fail-on high`）

正文与**演讲备注双端**均扫描，命中以下任一项直接以 `high` 阻断退出：
- **只讲你的系统业务与数据库设计，绝不汇报“怎么画图/怎么导出/怎么排版”**：严禁在答辩页面或讲稿中吹嘘双竖线重复存储、减少跨线交叉、画图规范、同源字典、导出五表 Excel、双编码/GBK 镜像或三线表排版；改讲真实业务流程、实体关系、范式分解及 SQL/触发器/视图实现。
- **内部工具/脚本泄漏（上下文感知）**：`.py`、`.json`、`check_artifacts`、`package_sql`、`validate_oracle`、`render_tables`、`generate_edraw`、`build_pptx`、`practicum.py`、`search_kb`、`SSOT`、`Typst 编译`、`qu-ai-wei`、`AI Agent Skill`、`本 Skill`（不误伤“智能 Agent 服务管理”“学生技能 Skill 认证”等正常业务语境）。
- **页面元信息垃圾（上下文感知）**：`建议用时`、`本页要点`、`待补截图`、`此处占位`、`占位图`、`微调间距`、`[TODO]`/`TODO:`、`连库实跑`、`可换/替换截图提示`（不误伤“待办 TODO 状态”“图书馆座位占位预约”等正常业务语境）。
- **前台小抄阻断（`slide_qa_cheatsheet`，仅扫画面不扫备注）**：`常见提问`、`提问准备`、`追问准备`、`Q/A`、`Q&A`。
- **画稿/讲稿数字一致性（`slide_note_number_mismatch`）**：同一页画面与演讲备注对`数据存储`/`实体`/`联系`/`数据流`/`数据表`/`视图`/`索引`/`触发器`/`存储过程`的数量不一致直接阻断。
- **制图/导出元夸耀（`meta_craft_brag`）**：`减少跨线交叉`、`双竖线`、`画图规范`、`同源一致`、`同源字典`、`导出五表`、`五表 Excel`、`双编码`、`GBK 镜像`、`三线表排版`。
- **AI / 架构师黑话**：`下沉库内`、`赋能`、`抓手`、`闭环`、`颗粒度`、`痛点 01`–`痛点 03`。
- **过小不可读字号**：非页码正文 `< 12 pt`（`high`）、`12–13.9 pt`（`medium`）；代码 `< 11 pt`（`high`）。

## 六、执行流程

1. 锁定表名、列名、约束、行数和真实 `ORA-*` 码，全文逐字一致；**不编造未测结果**；默认不放空占位框（改放核心 SQL + 预期结果表），仅当用户明确要求「截图只占位并告知放什么」时放全宽显式补图占位框（含图号、窗口/操作、预期画面要点）并附编号清单。
2. 撰写正常大二本科生口吻的 JSON 稿（讲稿 900–1100 字，对应 ~5 分钟）。
3. 运行 `build_pptx.py --spec <deck.json> --out <deck.pptx>`（自动触发 `audit_pptx_quality.py`）。
4. 运行 `render_pptx_preview.py <deck.pptx> --out-dir /tmp/ppt-preview`，**逐页看图检查**留白、折行、遮挡与字号。
5. 修复全部问题后重生成、复审，并清理 `/tmp/ppt-preview`。

相关文档：[`upstream-paper2ppt.md`](./upstream-paper2ppt.md)、[`../qu-ai-wei/db-practicum-adaptation.md`](../qu-ai-wei/db-practicum-adaptation.md)、[`../edraw/README.md`](../edraw/README.md)。
