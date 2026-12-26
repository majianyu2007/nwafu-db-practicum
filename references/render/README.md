# SSOT 表格渲染器（`scripts/render/render_tables.py`）

从 `dd.json` / `relations.json` 直出 **Typst 三线表（`.typ`）**、**Markdown 表（`.md`）** 与 **官方 5-Sheet Excel（`dd_tables.xlsx`）**。

## 1. CLI 命令

```bash
# Typst 片段 + Markdown
python3 scripts/render/render_tables.py --dd dd.json --relations relations.json --format both --out-dir out/tables/

# 可独立编译的 Typst
python3 scripts/render/render_tables.py --dd dd.json --relations relations.json --format typst --standalone-typst --out-dir out/typst_standalone/

# 阶段 1 必交 5-Sheet Excel（dd_tables.xlsx）
python3 scripts/render/render_tables.py --dd dd.json --format xlsx --out-dir out/xlsx/

# 全部输出（Typst + MD + XLSX）
python3 scripts/render/render_tables.py --dd dd.json --relations relations.json --format all --out-dir out/all/

# DD 组成列展开编号名称
python3 scripts/render/render_tables.py --dd dd.json --format md --expand-refs --out-dir out/md/

# 单元测试
python3 scripts/render/test_render.py
```

## 2. 参数

| 参数 | 必填 | 默认 | 说明 |
|---|---|---|---|
| `--dd <dd.json>` | 与 `--relations` 至少其一 | — | 五表 DD JSON；与 `--relations` 同传时自动补齐 Oracle 19c 类型与说明 |
| `--relations <relations.json>` | 与 `--dd` 至少其一 | — | 关系模式与 FD JSON；自动调用 `schema_checker.py` 判定 2NF/3NF/BCNF |
| `--format typst\|md\|both\|xlsx\|all` | 否 | `both` | `xlsx` / `all` 须传 `--dd` |
| `--out-dir <dir>` | 是 | — | 输出目录（自动创建） |
| `--standalone-typst` | 否 | `false` | 输出可单独 `typst compile` 的 `.typ`；默认输出供 `#include` 的片段 |
| `--platform macos\|windows\|linux\|source-han` | 否 | `macos` | 仅 `--standalone-typst` 默认字体预设 |
| `--expand-refs` | 否 | `false` | 把 `DI-1` 展开为 `DI-1（SupNo）` |

## 3. 输出文件

| 输入 | 文件 | 内容 |
|---|---|---|
| `--dd` | `dd_tables.typ` / `dd_tables.md` | 官方五表（`DI-n`/`DS-n`/`Fn`/`Pn.m`/`Sn`），Typst 启用跨页重复表头 |
| `--dd`（`xlsx`/`all`） | `dd_tables.xlsx` | 5 个中文页签：`数据项`、`数据结构`、`数据流`、`数据存储`、`数据处理`（`数据项` 7 列：`编号 \| 数据项名 \| 数据项含义 \| 数据类型 \| 长度 \| 取值范围 \| 约束规则`），兼容 Excel/WPS |
| `--relations` | `schema_tables.typ` / `schema_tables.md` | 关系模式概览（PK 下划线、FK 上标）、逐表物理结构表、FD 与 3NF 判定汇总 |

### `dd.json` 字段映射（`relation` 与 `约束规则`）
- **Excel（`数据项` 第 7 列 `约束规则`）**：按顺序汇总 `约束规则` / `constraints` / `constraint`（支持字符串或数组）、布尔标志（`primary_key` → `主键`、`nullable: false` → `非空`、`unique` → `唯一`）及 `relation`（自动加前缀 `关系：`）；若上述均为空，则从 `range` 提取 `非空`/`唯一` 兜底，最终去重后以 `、` 连接。
- **Typst / Markdown（`数据项` 第 4 列 `与其它数据项关系`）**：保留官方标准表头的同时，统一读取 `relation` 以及 `constraints` / `约束规则` / `constraint` / 布尔约束标志（两者并存时以 `；` 分隔），避免跨格式丢失约束信息。

### Typst 排版与防重叠策略
- 默认片段内部函数前缀为 `_ssot-`，可直接 `#include`：
  - `_ssot-code("...")` 在 `_ , + / → ;` 后插入 `#sym.zws` 软断点（不向等宽字体写入 U+200B），防止长表名/列名越界覆盖邻列。
  - 正文单元格在 `_ + / , →` 处插入 `#sym.zws;` 软断点（如 `OpenDate+DurationDays`）。
  - 数据行逐格包裹 `block(breakable: false, ...)` 防止跨页腰斩；`<= 14` 行的小表整体 `breakable: false`，长表启用 `table.header(repeat: true)` 并为表题施加 `sticky: true`，杜绝孤儿表题。

```typst
= 需求分析：数据字典
#include "out/tables/dd_tables.typ"
= 逻辑与物理设计
#include "out/tables/schema_tables.typ"
```

单独预览：`typst compile out/typst_standalone/dd_tables.typ /tmp/dd_tables.pdf`。

### 转义
- **Typst**：转义 `# $ < > * _ \ ~ @ [ ] \` //` 及行首 `= + -`，换行转 `#linebreak()`，标识符/类型用 `#_ssot-code("...")`（关闭连字并支持软断行）。
- **Markdown**：转义 `|` 为 `\|`，换行转 `<br>`，动态反引号围栏。
- **Excel**：`inlineStr` 自动转义 XML 特殊字符、剥离非法控制字符并保留换行。

## 4. JSON 字段速查表（直接按此或样例写，勿翻 `.py` 源码）

完整样例见 [`../../scripts/qa/examples/valid_project/`](../../scripts/qa/examples/valid_project/)。带 `*` 为必填，`|` 后为可选：

```text
dd.json        : data_items*[id,name,meaning,type,range | relation, length, constraints/constraint/约束规则, primary_key, nullable, unique]
                 data_structures*[id,name,meaning,composition] | data_flows*[id,name,description,source,target,composition,volume,peak_volume]
                 processes*[id,name,description,inputs,logic,outputs,frequency] | data_stores*[id,name,description,composition,related_processes]
relations.json : relations*[name*, attributes*, primary_key* | source_er, description/comment, unique_keys,
                 foreign_keys([{columns,ref_table,ref_columns}]), functional_dependencies([{lhs,rhs}]), column_specs]
column_specs.* : type, length, nullable, primary_key, unique, default, check, description/meaning/comment
```

`relations.json` 物理元数据示例：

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
