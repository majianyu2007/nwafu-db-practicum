# 超星官方教学文档与视频汇编（`references/official-docs/`）

## 路由表

| 文档 | 原始资料 | 核心内容 | 何时查阅 |
|---|---|---|---|
| [practicum-briefing.md](./practicum-briefing.md) | `2026秋数据库综合实践.pptx` | 培养目标（含 AI 辅助建模）、选题 5 条硬规、成绩权重 | 选题评估、确认交付优先级 |
| [requirements-analysis-guide.md](./requirements-analysis-guide.md) | `需求分析如何做.pdf` | 需求调查 4 步、TFD 符号、DFD 标识符（`E`/`P`/`F`/`S`）与 4 大红线、五类 DD 标准列头 | 生成或审查三层 DFD 与五表 DD |
| [practicum-videos.md](./practicum-videos.md) | 教学视频 `1.1`–`4.1` | 需求分析 10 条实操增量要点与全套视频总索引 | 画 TFD/DFD/E-R、填 DD、做逻辑/物理设计前避坑 |
| [conceptual-design-videos.md](./conceptual-design-videos.md) | 教学视频 `2.1`–`2.2` | 概念结构设计全流程详记：行为/单据抽实体、主从单据拆分、三类联系与基数规范（`1:1`/`1:n`/`m:n`/`m:n:p`）、实训“骨架图+图下文字属性”硬规、禁斜线紧凑排版与 8 套案例正反例 | 抽取实体、画分/全局 E-R、写图下属性说明 |
| [logical-physical-design-videos.md](./logical-physical-design-videos.md) | 教学视频 `3.1`–`4.1` + `物理结构设计.pptx` | 逻辑与物理结构设计全流程详记：E-R 转关系 5 条规则（含多元联系独立建表、实线主码/波浪线外码标注）、3NF 优化、视图三原则（无固定数量硬限）、Oracle 19c 索引分类与 5 条基本原则、表存储参数界面与初学者默认存储忠告 | E-R 转关系模式、设计视图、规划 Oracle 19c 非冗余索引与写物理设计说明 |
| [ch07-database-design-slides.md](./ch07-database-design-slides.md) | `第7章数据库设计.pdf` | 新奥尔良 6 阶段、分→全局 E-R 冲突消解与冗余权衡、6 条 E-R 转关系规则、视图三作用、Oracle 19c 参数 | 画 E-R、转关系、物理设计说明 |
| [oracle-import-export.md](./oracle-import-export.md) | `Oracle下的导入导出命令.pdf` | Oracle 19c (`orcl`) `exp` 10 步与 `imp` 9 步交互应答及单行命令 | 换机迁移、`.dmp` 备份或跨用户导入 |

汇总基准见 [`../practicum-requirements/README.md`](../practicum-requirements/README.md)；Oracle 19c 语法口径见 [`../course-notes/README.md`](../course-notes/README.md)；教材理论见 [`../textbook/README.md`](../textbook/README.md)。
