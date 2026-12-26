# `qu-ai-wei` 集成说明（`references/qu-ai-wei/`）

本目录为 `nwafu-db-practicum` 自包含 vendored 的简体中文去 AI 味规则集（上游 [LifelongLazyLearner/qu-ai-wei](https://github.com/LifelongLazyLearner/qu-ai-wei) `v0.12.0`，commit `7489e16999fbfd71cf135af2e89c0f4a2930e618`，MIT License 见 [`LICENSE`](./LICENSE)；上游受 [blader/humanizer](https://github.com/blader/humanizer) 启发，中文翻译腔规则参考 yage.ai，来源边界见 [`pattern-catalog.md`](./pattern-catalog.md#来源与引用边界)）。

> 上游 `SKILL.md` 已落地为 [`upstream-rules.md`](./upstream-rules.md)（移除嵌套 frontmatter 避免加载器误识别为独立 skill），其余上游文件保持原样，另在 [`db-practicum-adaptation.md`](./db-practicum-adaptation.md) 提供面向 NWAFU Oracle 19c 数据库实践报告的专项适配。

## Agent 读取顺序

| 文件 | 角色 | 何时读取 |
|---|---|---|
| [`db-practicum-adaptation.md`](./db-practicum-adaptation.md) | **数据库实践报告专项适配**（Oracle 19c 受保护清单、5 章改写对照、8 项交稿自检） | **必读**：改写任何数据库实践章节前先读 |
| [`upstream-rules.md`](./upstream-rules.md) | 上游 `v0.12.0` 核心规则、仲裁顺序、门检与输出契约 | **必读**：执行全文或单章重写前读 |
| [`pattern-catalog.md`](./pattern-catalog.md) | 八大简体中文模式族目录（唯一模式权威） | 诊断具体 AI 症状与复扫核对时按需读 |
| [`editing-boundaries.md`](./editing-boundaries.md) | 编辑判定边界（密度、语序、标点、占位符、停手检查） | 判定受保护片段或拆并尺度时按需读 |
| [`whitelists.md`](./whitelists.md) / [`examples.md`](./examples.md) | 领域术语白名单 / 短案例集 | 核对缩写保留或校准尺度时按需读 |
| [`brand-voice.md`](./brand-voice.md) / [`platform-patterns.md`](./platform-patterns.md) | 品牌与平台语体边界（保持上游链接完整） | 原文混入宣传腔或平台残留时按需读 |

## Agent 调用模式与红线

1. **流程内嵌模式（Embedded Mode，报告写入 `.typ` 前默认使用）**：静默读取 `db-practicum-adaptation.md` + `upstream-rules.md`，仅输出干净正文与原样保留的代码/Typst 标记，**绝不向 `.typ` 注入 `【门检】` 或 `【打磨报告】`**。
2. **交互式单章审校（Normal Mode，用户主动要求润色/检查某段）**：按 `upstream-rules.md` 输出 `【门检】`、终稿、`【打磨报告】`（缺事实依据时附 `【需作者确认】`）。
3. **阻断与合规红线**：发现未脱敏密码/Cookie/Token 或缺乏真实实测数据/踩坑事实时立即暂停请用户确认，**绝不编造数据或经历**；仅用于提升可读性与工程实录感，不用于规避学校查重或 AIGC 规范。
