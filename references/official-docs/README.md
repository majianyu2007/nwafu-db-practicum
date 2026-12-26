# 超星官方教学文档与视频汇编（`references/official-docs/`）

本目录提炼自超星学习通《2026秋数据库综合实践》官方“资料”栏目的 **4 份核心技术文档**与“章节”栏目的 **4 节教学视频**（跳过二进制 `.pptx`/`.pdf`/`.rar`/`.mp4`，正文、表格、关键示意图与视频讲解均经核验后转为轻量 Markdown 供 Agent 直接检索）。

## Agent 快速路由

| 文档 | 原始资料 | 独有技术细则 | Agent 何时查阅 |
|---|---|---|---|
| [practicum-briefing.md](./practicum-briefing.md) | `2026秋数据库综合实践.pptx`（13 页） | 课程 4 项培养目标（含 AI 辅助建模）、选题 5 条硬规、产出考核权重 | 选题评估、确认交付范围与权重优先级时 |
| [requirements-analysis-guide.md](./requirements-analysis-guide.md) | `需求分析如何做.pdf`（65 页） | 需求调查 4 步、TFD 符号、DFD 标识符（`E`/`P`/`F`/`S`）与 4 大正确性红线、**五类数据字典官方标准二维表列头** | 生成或审查三层 DFD 与五表数据字典时 |
| [practicum-videos.md](./practicum-videos.md) | 4 节需求分析教学视频（`1.1`–`1.4`，约 109 分钟全量语音+关键帧精读） | **10 条视频增量实操要点**：`P0` 必为动词、TFD ≥3 项核心业务与独立矩形动作框、父子平衡与 `S` 写流守恒、同层均匀分解、`E` 不入 DD、Slide 29 印刷勘误 | 画 TFD/三层 DFD 或填五表 DD 前避坑时（与上表配合） |
| [ch07-database-design-slides.md](./ch07-database-design-slides.md) | `第7章数据库设计.pdf`（86 页） | 新奥尔良 6 阶段、分 E-R→全局 E-R 冲突消解与冗余权衡、**6 条 E-R 转关系规则**、视图三作用、索引类型与 Oracle 19c 存储参数 | 画分/全局 E-R、E-R 转关系、写冗余取舍与物理设计说明时 |
| [oracle-import-export.md](./oracle-import-export.md) | `Oracle下的导入导出命令.pdf`（4 页） | Windows + **Oracle 19c (`orcl`)** `exp` 10 步与 `imp` 9 步交互应答及等价单行命令 | 换机迁移、`.dmp` 备份导出或跨用户导入时 |

> 技术交付汇总与自检清单统一见 SSOT：[`../practicum-requirements/README.md`](../practicum-requirements/README.md)；Oracle 19c SQL/PL-SQL 口径见 [`../course-notes/README.md`](../course-notes/README.md)；教材范式证明见 [`../textbook/README.md`](../textbook/README.md)。
