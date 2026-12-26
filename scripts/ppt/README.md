# `scripts/ppt/` — 汇报 PPT 质检与离线 Typst 幻灯片起步脚本

| 文件 | 依赖 | 用途 |
|---|---|---|
| [`audit_pptx_quality.py`](./audit_pptx_quality.py) | 纯 Python 3 标准库 | 校验 `.pptx` XML 结构、越界/裁剪/对齐、AI 套话（**同时扫描幻灯片正文与备注讲稿**）及 5 分钟语速估算（改编自 `nature-paper2ppt` v2.0.0） |
| [`test_audit_pptx.py`](./test_audit_pptx.py) | 纯 Python 3 标准库 | 自测脚本：在临时目录构造正常与缺陷 `.pptx`，校验全部规则与退出码 |
| [`typst_slides_starter.typ`](./typst_slides_starter.typ) | Typst CLI（零 `@preview` 包） | 16:9 离线答辩幻灯片起步模板，沿用 `templates/typst/starter.typ` 的 `sys.inputs.platform` 跨平台字体预设 |

## 常用命令

```bash
# 1. 审计可编辑 PPTX（默认面向 5 分钟答辩，high 级别问题返回非零退出码）
python3 scripts/ppt/audit_pptx_quality.py output/defense_5min.pptx \
  --expected-minutes 5 \
  --report output/pptx_audit.md \
  --fail-on high

# 2. 运行 PPTX 审计器自测
python3 scripts/ppt/test_audit_pptx.py

# 3. 编译 Typst 16:9 幻灯片模板（macOS 默认 / 可选 windows|linux|source-han）
typst compile scripts/ppt/typst_slides_starter.typ /tmp/nwafu-ppt-test.pdf
```

> 完整 5 分钟答辩适配、强制 `qu-ai-wei` 润色门禁与多格式路由见 [`../../references/ppt/README.md`](../../references/ppt/README.md)。生成 `.pptx` 需要可选包 `python-pptx`（建议在独立 `.venv` 或 `uv` 环境中按需安装，勿改动系统 Python）。
