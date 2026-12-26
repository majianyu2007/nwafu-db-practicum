# `scripts/ppt/` — 汇报 PPT 生成与审计脚本

完整流程与 `qu-ai-wei` 双端门禁见 [`../../references/ppt/README.md`](../../references/ppt/README.md)。

| 文件 | 用途 |
|---|---|
| [`build_pptx.py`](./build_pptx.py) | 零依赖可编辑 16:9 `.pptx` 生成器（`cover`/`bullets`/`two_col`/`table`/`code`/`summary`、PNG/JPEG 嵌图、原生表格、SQL 着色、演讲备注；默认自动审计） |
| [`examples/sample_defense_deck.json`](./examples/sample_defense_deck.json) | 8 页 ~5 分钟答辩 JSON 示例 |
| [`audit_pptx_quality.py`](./audit_pptx_quality.py) | `.pptx` 结构、越界/裁剪/对齐、AI 套话（正文+讲稿）与语速审计 |
| [`typst_slides_starter.typ`](./typst_slides_starter.typ) | 离线 Typst 16:9 幻灯片模板（`sys.inputs.platform` 跨平台字体预设） |
| [`test_build_pptx.py`](./test_build_pptx.py) / [`test_audit_pptx.py`](./test_audit_pptx.py) | 生成器与审计器单元测试 |

## 常用命令

```bash
# 生成可编辑 16:9 PPTX（可加 --no-audit 或 --json）
python3 scripts/ppt/build_pptx.py --spec scripts/ppt/examples/sample_defense_deck.json --out output/defense_5min.pptx

# 单独审计 PPTX
python3 scripts/ppt/audit_pptx_quality.py output/defense_5min.pptx --expected-minutes 5 --report output/pptx_audit.md --fail-on high

# 编译可选 Typst 16:9 幻灯片（--input platform=windows|linux|source-han）
typst compile scripts/ppt/typst_slides_starter.typ /tmp/nwafu-ppt-test.pdf

# 单元测试
python3 scripts/ppt/test_build_pptx.py && python3 scripts/ppt/test_audit_pptx.py
```
