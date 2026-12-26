# SSOT 表格渲染器（`dd.json` / `relations.json` → Typst 三线表、Markdown 表 & 5-Sheet Excel `.xlsx`）

> **Agent 使用提示**：完成 `scripts/qa/check_artifacts.py` 校验后，直接调用零依赖脚本 `scripts/render/render_tables.py`，从同一份 JSON 事实源（SSOT）生成 **Typst 学术三线表（`.typ`）**、**GFM Markdown 表格（`.md`）** 与 **官方 5-Sheet Excel 数据字典工作簿（`dd_tables.xlsx`）**，杜绝手抄改表导致的数据漂移。仅依赖 Python 3 标准库（无 `openpyxl` / `pandas` 依赖），跨平台（macOS / Windows / Linux）。

---

## 1. 快速命令

```bash
# 同时渲染数据字典五表 + 逻辑/物理模式与 3NF 汇总（Typst 片段 + Markdown）
python3 scripts/render/render_tables.py \
  --dd dd.json \
  --relations relations.json \
  --format both \
  --out-dir out/tables/

# 仅生成可独立编译的 Typst 文档（自带跨平台字体预设与页面边距）
python3 scripts/render/render_tables.py \
  --dd dd.json \
  --relations relations.json \
  --format typst \
  --standalone-typst \
  --out-dir out/typst_standalone/

# 一键导出超星第一阶段（需求分析）必交的 5-Sheet Excel 数据字典（dd_tables.xlsx）
python3 scripts/render/render_tables.py \
  --dd dd.json \
  --format xlsx \
  --out-dir out/xlsx/

# 全部输出：Typst + Markdown + 5-Sheet Excel 工作簿（`--format all`）
python3 scripts/render/render_tables.py \
  --dd dd.json \
  --relations relations.json \
  --format all \
  --out-dir out/all/

# 仅渲染关系模式与 3NF 汇总为 Markdown，并在 DD 组成列展开编号中文名
python3 scripts/render/render_tables.py \
  --dd dd.json \
  --format md \
  --expand-refs \
  --out-dir out/md/
```

---

## 2. CLI 参数速查

| 参数 | 必填 | 默认值 | 说明 |
|---|---|---|---|
| `--dd <dd.json>` | 与 `--relations` 至少其一 | — | 官方五表数据字典 JSON；若同时传入 `--relations`，会自动按列名匹配 `data_items` 补齐 Oracle 19c 类型与说明 |
| `--relations <relations.json>` | 与 `--dd` 至少其一 | — | 关系模式与函数依赖 JSON；自动复用 `scripts/qa/schema_checker.py` 做精确闭包与 2NF/3NF/BCNF 判定 |
| `--format typst\|md\|both\|xlsx\|all` | 否 | `both` | 输出格式：`both` = Typst + MD；`xlsx` = 仅生成 5-Sheet `dd_tables.xlsx`（须传 `--dd`）；`all` = Typst + MD + XLSX |
| `--out-dir <dir>` | 是 | — | 输出目录（不存在时自动创建） |
| `--standalone-typst` | 否 | `false` | 输出带页面与字体预设、可直接 `typst compile` 的独立 `.typ` 文件；默认输出适合 `#include` 的纯净片段 |
| `--platform macos\|windows\|linux\|source-han` | 否 | `macos` | 仅在 `--standalone-typst` 下设定默认字体预设（编译时仍可用 `typst compile --input platform=...` 覆盖） |
| `--expand-refs` | 否 | `false` | 在 DD 的组成/输入输出流/相关处理列中把 `DI-1` 展开为 `DI-1（SupNo）` |

---

## 3. 输出文件与排版特性

| 输入 | 生成文件 | 内容与特性 |
|---|---|---|
| `--dd` | `dd_tables.typ` / `dd_tables.md` | 官方五张二维表（`DI-n` 数据项、`DS-n` 数据结构、`Fn` 数据流、`Pn.m` 处理逻辑、`Sn` 数据存储），严格使用 `references/official-docs/requirements-analysis-guide.md` 官方列头；Typst 启用 `breakable: true` + `table.header(repeat: true, ...)` 跨页重复表头 |
| `--dd`（`xlsx` / `all`） | `dd_tables.xlsx` | 纯标准库 OOXML 工作簿，严格包含超星官方 5 个中文页签：`数据项`、`数据结构`、`数据流`、`数据存储`、`数据处理`（`数据项` 采用官方 7 列：`编号 \| 数据项名 \| 数据项含义 \| 数据类型 \| 长度 \| 取值范围 \| 约束规则`，自动汇总可选 `constraints`/`约束规则`/`primary_key`/`unique`/`nullable`/`relation` 与 `range` 提示）；冻结首行、筛选器、浅绿加粗表头、细边框、自动换列与按 CJK 宽度估算行高列宽，完整兼容 Excel / WPS |
| `--relations` | `schema_tables.typ` / `schema_tables.md` | ① 关系模式概览列表（主码加粗下划线、外键上标 `FK`）；② 逐表物理结构表（`列名` / `数据类型(Oracle 19c)` / `约束` / `说明`）；③ 函数依赖与 3NF 范式判定汇总表 |

### Typst 报告集成方式

默认生成的 `.typ` 为无页面设置的纯净片段（内部辅助函数名以 `_ssot-` 为前缀，避免与用户模板冲突），可直接在报告中 `#include`：

```typst
= 需求分析：数据字典
#include "out/tables/dd_tables.typ"

= 逻辑与物理设计
#include "out/tables/schema_tables.typ"
```

如需直接单独预览 PDF：

```bash
typst compile out/typst_standalone/dd_tables.typ /tmp/dd_tables.pdf
```

### 特殊字符转义

- **Typst 输出**：自动转义 `#`, `$`, `<`, `>`, `*`, `_`, `\`, `~`, `@`, `[`, `]`, `` ` ``, `//` 及行首 `=`/`+`/`-`，换行转为 `#linebreak()`，标识符/Oracle 类型经 `#raw("...")` 安全渲染（关闭连字）。
- **Markdown 输出**：自动转义表格分隔符 `|` 为 `\|`，换行转为 `<br>`，行内代码动态选择反引号围栏长度。
- **Excel（`.xlsx`）输出**：经 `xml.etree.ElementTree` 标准序列化写入 `inlineStr` 单元格（自动转义 `&`、`<`、`>`、`"`、`'`，剥离非法 XML 1.0 控制字符，保留 `\n` 换行并启用 `xml:space="preserve"`）。

---

## 4. `relations.json` 可选物理列元数据

标准 QA 结构（`name` / `attributes` / `primary_key` / `unique_keys` / `foreign_keys` / `functional_dependencies`）开箱即用；若需覆盖或补充物理列类型与约束，可在关系对象中按需增加 `description` 与 `column_specs`（不会影响 `check_artifacts.py` 校验）：

```json
{
  "name": "Account",
  "description": "账户信息表",
  "attributes": ["AcctNo", "Balance"],
  "primary_key": ["AcctNo"],
  "column_specs": {
    "AcctNo": {"type": "CHAR", "length": 12, "description": "账户编号"},
    "Balance": {"type": "NUMBER", "length": "14,2", "default": "0", "check": "Balance >= 0", "description": "账户余额"}
  }
}
```

---

## 5. 自测

```bash
python3 scripts/render/test_render.py
```

自测覆盖官方正例 `valid_project/`、60 行 `DI-n` 特殊字符压力测试、2NF/3NF 违规渲染、`column_specs` 物理字段渲染，以及 `#include` 包装编译与 `--standalone-typst` 的实时 `typst compile` 零告警验证。
