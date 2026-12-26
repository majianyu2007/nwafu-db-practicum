# `qu-ai-wei` 中文去 AI 味规则集

上游来源：[LifelongLazyLearner/qu-ai-wei](https://github.com/LifelongLazyLearner/qu-ai-wei) `v0.12.0`（MIT License，[`LICENSE`](./LICENSE)；模式边界见 [`pattern-catalog.md`](./pattern-catalog.md#来源与引用边界)）。

## 读取顺序

| 文件 | 何时读取 |
|---|---|
| [`db-practicum-adaptation.md`](./db-practicum-adaptation.md) | **必读**：Oracle 19c 报告受保护清单、分章改写对照、交稿自检 |
| [`upstream-rules.md`](./upstream-rules.md) | **必读**：核心规则、仲裁顺序、门检与输出契约 |
| [`pattern-catalog.md`](./pattern-catalog.md) | 按需：八大简体中文模式族目录 |
| [`editing-boundaries.md`](./editing-boundaries.md) | 按需：编辑判定边界与停手检查 |
| [`whitelists.md`](./whitelists.md) / [`examples.md`](./examples.md) | 按需：术语白名单 / 短案例 |
| [`brand-voice.md`](./brand-voice.md) / [`platform-patterns.md`](./platform-patterns.md) | 按需：品牌与平台语体残留 |

## 调用模式与红线

1. **内嵌模式（Embedded Mode，写入 `.typ`/`.pptx` 默认）**：仅输出干净正文，**绝不写入 `【门检】`/`【打磨报告】`**。
2. **普通模式（Normal Mode，单章润色/审查）**：按 `upstream-rules.md` 输出 `【门检】`、终稿、`【打磨报告】`（缺事实附 `【需作者确认】`）。
3. **红线**：见未脱敏密码/Cookie/Token 或缺实测数据时立即暂停请用户确认，不编造数据或经历；仅用于改善可读性，不用于规避查重或 AIGC 规范。
