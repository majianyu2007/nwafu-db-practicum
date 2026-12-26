# `templates/typst/` — Typst 模板目录

本目录用于存放数据库实践实训报告的 Typst 模板文件。

## 当前状态

- **待替换官方模板**：任课教师尚未下发正式的课程实训报告格式模板，因此本目录暂不臆造固定封面与版式，仅保留最小可迁移的冒烟测试与起步脚手架 [`starter.typ`](starter.typ)。
- **后续迁移流程**：收到教师提供的官方 Word（`.docx`）或 PDF 模板后，请按照 [`../../references/typst/guide.md`](../../references/typst/guide.md) 中的「教师模板转 Typst 重建指南」提取页面尺寸、页边距、字号行距、封面字段、页眉页脚与标题编号规范，并在本目录下沉淀为正式模板（例如 `official-report.typ` + `lib.typ`）。

## 快速冒烟验证

在仓库根目录执行（编译结果输出到系统临时目录，不提交 PDF 进仓库）：

```bash
# macOS（默认，仅依赖系统内置字体，零告警）
typst compile templates/typst/starter.typ /tmp/nwafu-typst-starter.pdf

# Windows / Linux / 已安装思源字体的环境可切换字体预设
typst compile --input platform=windows templates/typst/starter.typ /tmp/nwafu-typst-starter.pdf
typst compile --input platform=linux templates/typst/starter.typ /tmp/nwafu-typst-starter.pdf
typst compile --input platform=source-han templates/typst/starter.typ /tmp/nwafu-typst-starter.pdf
```
