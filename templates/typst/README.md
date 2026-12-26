# `templates/typst/` — Typst 模板目录

- **当前状态（待教师正式模板落地）**：在任课教师正式下发课程论文 Word（`.docx`）/ PDF 模板前，不提前臆造封面与版式，本目录仅保留跨平台零警告、零外部包依赖的最小起步/冒烟脚手架 [`starter.typ`](starter.typ)。
- **Agent 模板重建协议**：收到教师官方模板后，Agent 直接按 [`../../references/typst/guide.md`](../../references/typst/guide.md) 提取页面几何、字号、封面、标题编号、页眉页脚与图表规则，在本目录重建正式模板（如 `official-report.typ` + `lib.typ`），编译至 `/tmp/` 并逐页视觉核验。
- **冒烟验证**：`typst compile templates/typst/starter.typ /tmp/nwafu-typst-starter.pdf`（跨平台字体预设与完整命令见 [`../../references/typst/guide.md`](../../references/typst/guide.md#1-环境校验与编译命令)，绝不提交 PDF 进仓库）。
