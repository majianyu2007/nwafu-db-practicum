# `scripts/ppt/` — 汇报 PPT 生成、质检与离线 Typst 幻灯片脚本

| 文件 | 依赖 | 用途 |
|---|---|---|
| [`build_pptx.py`](./build_pptx.py) | **纯 Python 3 标准库** | 默认零依赖可编辑 16:9 `.pptx` 生成器：支持 `cover`/`bullets`/`two_col`/`table`/`code`/`summary` 六种版式、纯标准库 PNG/JPEG 等比嵌图、原生 `<a:tbl>` 表格、SQL 语法着色代码块、逐页演讲备注，并默认自动调用 `audit_pptx_quality.py` |
| [`examples/sample_defense_deck.json`](./examples/sample_defense_deck.json) | — | 8 页（~5 分钟）《数据库综合实践》答辩 JSON 示例（已通过 `qu-ai-wei` 去 AI 味与语速校验） |
| [`test_build_pptx.py`](./test_build_pptx.py) | 纯 Python 3 标准库 | `build_pptx.py` 端到端测试：验证 8 页示例、真实 PNG 嵌图、JPEG 头解析、XML 转义、OOXML 关系/Content_Types 完整性及自动审计结果 |
| [`audit_pptx_quality.py`](./audit_pptx_quality.py) | 纯 Python 3 标准库 | 校验 `.pptx` XML 结构、越界/裁剪/对齐、AI 套话（**同时扫描幻灯片正文与备注讲稿**）及 5 分钟语速估算（改编自 `nature-paper2ppt` v2.0.0） |
| [`test_audit_pptx.py`](./test_audit_pptx.py) | 纯 Python 3 标准库 | 审计器自测脚本：在临时目录构造正常与缺陷 `.pptx`，校验全部规则与退出码 |
| [`typst_slides_starter.typ`](./typst_slides_starter.typ) | Typst CLI（零 `@preview` 包） | 16:9 离线答辩幻灯片起步模板（可选 PDF 路线），沿用 `templates/typst/starter.typ` 的 `sys.inputs.platform` 跨平台字体预设 |

## 常用命令

```bash
# 1. 一键生成可编辑 16:9 PPTX（纯标准库，默认生成后自动质检；可加 --no-audit 或 --json）
python3 scripts/ppt/build_pptx.py \
  --spec scripts/ppt/examples/sample_defense_deck.json \
  --out output/defense_5min.pptx

# 2. 单独审计任意 PPTX（面向 5 分钟答辩，high 级别问题返回非零退出码）
python3 scripts/ppt/audit_pptx_quality.py output/defense_5min.pptx \
  --expected-minutes 5 \
  --report output/pptx_audit.md \
  --fail-on high

# 3. 运行生成器与审计器自测
python3 scripts/ppt/test_build_pptx.py
python3 scripts/ppt/test_audit_pptx.py

# 4. 编译可选 Typst 16:9 PDF 幻灯片模板（macOS 默认 / 可选 windows|linux|source-han）
typst compile scripts/ppt/typst_slides_starter.typ /tmp/nwafu-ppt-test.pdf
```

> 完整 5 分钟答辩适配、强制 `qu-ai-wei` 润色门禁与多格式路由见 [`../../references/ppt/README.md`](../../references/ppt/README.md)。默认生成 `.pptx` **无需安装 `python-pptx` 或 `Pillow`**，在全新 macOS/Windows/Linux Python 3 环境下开箱即用。
