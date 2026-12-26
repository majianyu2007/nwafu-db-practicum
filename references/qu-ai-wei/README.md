# `qu-ai-wei` 集成说明（`nwafu-db-practicum`）

本目录为 `nwafu-db-practicum` 集成简体中文去 AI 味规则集，用于在撰写与定稿**西北农林科技大学数据库实践/实训报告**时，剥离 AI 高频套话、空洞过渡与模板化收尾，同时严格保护 SQL 代码、表/字段命名、E-R 关系、范式推导与实验结果不失真。

## 上游来源与许可

- **上游仓库**：[LifelongLazyLearner/qu-ai-wei](https://github.com/LifelongLazyLearner/qu-ai-wei)
- **引入版本**：`v0.12.0`（commit `7489e16999fbfd71cf135af2e89c0f4a2930e618`；本目录为完全自包含的 vendored 规则集，迁移至任意机器后无需额外安装外部 `qu-ai-wei` skill 即可直接使用）
- **许可证**：MIT License，完整版权与许可文本见 [`LICENSE`](./LICENSE)（`Copyright (c) 2026 @LifelongLazyLearner`）
- **上游致谢**：上游方法受 [blader/humanizer](https://github.com/blader/humanizer) 启发，中文翻译腔规则参考 yage.ai；实证与编辑线索来源边界详见 [`pattern-catalog.md`](./pattern-catalog.md#来源与引用边界)。

> 本目录将上游 `SKILL.md` 落地为 [`upstream-rules.md`](./upstream-rules.md)（去除顶层 skill frontmatter 并调整相对路径），避免技能加载器误将子目录识别为独立 skill；其余参考文件与上游 `v0.12.0` 保持一致，并在 [`db-practicum-adaptation.md`](./db-practicum-adaptation.md) 中补充数据库实践报告专用规则。

## 文件索引与读取顺序

| 文件 | 角色 | 何时读取 |
|---|---|---|
| [`db-practicum-adaptation.md`](./db-practicum-adaptation.md) | **数据库实践报告专用适配指南**（保护清单、章节对照、改写前后示范、交稿自检表） | **必读**：改写任何数据库实践/实训报告章节前优先阅读 |
| [`upstream-rules.md`](./upstream-rules.md) | 上游 `qu-ai-wei` v0.12.0 核心执行规则、仲裁顺序、门检与输出契约 | **必读**：执行全文或章节去 AI 味重写时遵循 |
| [`pattern-catalog.md`](./pattern-catalog.md) | 上游八大简体中文模式族目录（唯一模式权威） | 诊断具体 AI 写作症状、核对触发条件与复扫动作时读取 |
| [`editing-boundaries.md`](./editing-boundaries.md) | 上游编辑判定边界（密度、语序、标点、占位符、停手检查） | 拿不准某处是否受保护、是否应拆并或降格时读取 |
| [`whitelists.md`](./whitelists.md) | 上游领域缩写与术语白名单（配合适配指南中的数据库白名单使用） | 判断英文缩写/中英括注是否保留时读取 |
| [`examples.md`](./examples.md) | 上游短案例集（含学术技术语体、因果风险、受保护引语等） | 首次执行或校准改写尺度时按需参考（勿机械套句式） |
| [`brand-voice.md`](./brand-voice.md) / [`platform-patterns.md`](./platform-patterns.md) | 上游按需参考（品牌与平台语体边界，保留以确保上游文档链接完整） | 仅在原文混入宣传口径或非报告平台残留时按需查阅 |
| [`LICENSE`](./LICENSE) | 上游 MIT 许可证原文 | 归档与版权声明 |

## 在 `nwafu-db-practicum` 中的推荐调用方式

1. **流程内嵌定稿（Embedded Mode，推荐作为报告生成流水线的默认润色步骤）**
   - 时机：完成报告草稿（需求分析、概念/逻辑设计、SQL 实现、测试验证、心得体会）后，写入 Typst 模板并编译 PDF 之前。
   - 规则：先读 [`db-practicum-adaptation.md`](./db-practicum-adaptation.md) + [`upstream-rules.md`](./upstream-rules.md)（按需查阅 [`pattern-catalog.md`](./pattern-catalog.md) 与 [`editing-boundaries.md`](./editing-boundaries.md)），以**内嵌模式**执行去 AI 味改写，仅输出干净正文与受保护的代码/Typst 片段，不向报告正文插入 `【门检】` 或 `【打磨报告】`。
   - 阻断条件：遇到未脱敏的数据库密码/账号/Cookie/Token，或发现原文缺少实验结果/踩坑事实而无法安全改写时，必须暂停并向用户确认，**绝不补造数据或经历**。

2. **交互式单章润色与审计（Normal Mode）**
   - 时机：用户主动粘贴某一段或某一章（例如「帮我把心得体会改自然一点」「检查这部分报告的 AI 味」）并希望看到改动依据。
   - 规则：按 [`upstream-rules.md`](./upstream-rules.md) 的**普通模式**输出 `【门检】`、终稿、`【打磨报告】`（以及存在逻辑/事实缺口时的 `【需作者确认】`）。

3. **合规边界**
   - 本集成仅用于提升报告的可读性、工程实录感与语言克制度，**不用于伪装 AI 痕迹或协助规避学校、学院、期刊的查重或 AIGC 检测规定**。
