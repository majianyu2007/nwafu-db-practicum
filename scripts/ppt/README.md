# `scripts/ppt/` — 汇报 PPT 生成、预览渲染与审计脚本

完整流程、设计规范与 `nature-paper2ppt` 视觉方法见 [`../../references/ppt/README.md`](../../references/ppt/README.md)。

| 文件 | 用途 |
|---|---|
| [`build_pptx.py`](./build_pptx.py) | 零依赖可编辑 16:9 `.pptx` 生成器（`cover`/`bullets`/`two_col`/`table`/`code`/`summary`/`closing`；后排可读大字号、满画布排版、无 `建议用时`/无 `本页要点`/无虚线占位框；默认自动审计） |
| [`render_pptx_preview.py`](./render_pptx_preview.py) | 跨平台无头预览/PDF 导出器（LibreOffice `soffice` + `pdftoppm`/`gs`，支持 `--pdf-out` 导出与 PPTX 1:1 一致的 PDF 及 `--out-dir` 导出 `slide-01.png`...） |
| [`audit_pptx_quality.py`](./audit_pptx_quality.py) | `.pptx` 结构、字号下限（正文 `<14pt` 预警/`<12pt` 阻断）、内部脚本/Skill 泄漏阻断、元信息垃圾与 AI 热词阻断、语速估算审计 |
| [`examples/sample_defense_deck.json`](./examples/sample_defense_deck.json) | 9 页 ~5 分钟答辩 JSON 示例（含 `closing` 致谢横幅页） |
| [`typst_slides_starter.typ`](./typst_slides_starter.typ) | 离线 Typst 16:9 幻灯片模板（与 PPTX 保持一致的大字号与横幅风格） |
| [`test_build_pptx.py`](./test_build_pptx.py) / [`test_audit_pptx.py`](./test_audit_pptx.py) | 生成器与审计器单元测试 |

## 常用命令

```bash
# 生成可编辑 16:9 PPTX（默认自动运行审计）
python3 scripts/ppt/build_pptx.py --spec scripts/ppt/examples/sample_defense_deck.json --out output/defense_5min.pptx

# 渲染每页 PNG 和/或 1:1 同源 PDF（需要本机安装 LibreOffice；PNG 额外需 pdftoppm/gs）
python3 scripts/ppt/render_pptx_preview.py output/defense_5min.pptx --out-dir /tmp/ppt-preview
python3 scripts/ppt/render_pptx_preview.py output/defense_5min.pptx --pdf-out output/defense_5min.pdf

# 单独审计 PPTX
python3 scripts/ppt/audit_pptx_quality.py output/defense_5min.pptx --expected-minutes 5 --report output/pptx_audit.md --fail-on high

# 编译可选 Typst 16:9 幻灯片（--input platform=windows|linux|source-han）
typst compile scripts/ppt/typst_slides_starter.typ /tmp/nwafu-ppt-test.pdf

# 单元测试
python3 scripts/ppt/test_build_pptx.py && python3 scripts/ppt/test_audit_pptx.py
```
