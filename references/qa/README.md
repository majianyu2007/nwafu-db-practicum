# 跨产出物 QA 校验器（DFD / 数据字典 / E-R → 3NF）

> **Agent 使用提示**：完成需求分析（三层 DFD + 五表数据字典）或概念/逻辑设计（全局 E-R → 关系模式）后，直接调用零依赖脚本 `scripts/qa/check_artifacts.py` 做自动化一致性与 3NF 验证。仅依赖 Python 3 标准库，跨平台（macOS / Windows / Linux）。

---

## 1. 快速命令

```bash
# 全量联合校验（推荐：严格模式 + JSON 输出）
python3 scripts/qa/check_artifacts.py \
  --dfd-dir <dfd_json_dir> \
  --dd dd.json \
  --er er_global.json \
  --relations relations.json \
  --strict --json

# 单独校验多页/多文件 DFD（直接复用 scripts/edraw/ 的 JSON 规格）
python3 scripts/qa/check_artifacts.py --dfd dfd_l0.json --dfd dfd_l1.json

# 单独校验关系模式 PK/FK、候选码与 2NF/3NF
python3 scripts/qa/check_artifacts.py --relations relations.json --json
```

**退出码**：`0` 通过；`1` 存在 `ERROR`；`2` 仅 `--strict` 下存在 `WARNING`。

---

## 2. 三大检查项与规则码速查

### 2.1 Check 1：三层 DFD 规范（复用 `scripts/edraw/` 格式）
- **编号校验**：外部实体 `E<n>`、处理 `P0`/`P<n>`/`P<n>.<m>`、数据流 `F<n>`、存储 `S<n>`。
- **四大必检红线**：
  - `DFD-R1-NO-PROCESS`：每条流至少一端必须是 `P`（严禁 `E→E`、`E→S`、`S→S`、`S→E`）。
  - `DFD-R2-BAL-*`：父图与子图严格平衡（缺失流/多余流/方向反转/名称不一致/外部端不匹配）。
  - `DFD-R3-BLACKHOLE` / `DFD-R3-MIRACLE` / `DFD-R3-ISOLATED`：数据守恒，每个 `P` 均须有 ≥1 输入且 ≥1 输出。
  - `DFD-R4-STORE-*`（warning）：全模型内检查仅写不读 / 仅读不写 / 孤立存储。
- **指南提示（warning）**：`DFD-GUIDE-PROC-COUNT`（子处理数建议 3–8 个）、`DFD-GUIDE-UNIFORM-DEPTH`（叶子处理分解深度应均匀）。
- **边界判定**：子图 `externals` 必为边界外；共享 `stores` 若与父处理相连或显式标 `"inside_boundary": false` 亦视为边界外。

### 2.2 Check 2：五表数据字典（DD）与 DFD 交叉一致性
- **必需 5 表与列头**（对应官方表 7-1 至表 7-5）：
  1. `data_items`（`DI-n`）：`id`, `name`, `meaning`, `relation`*, `type`, `length`*, `range`
  2. `data_structures`（`DS-n`）：`id`, `name`, `meaning`, `composition`
  3. `data_flows`（`Fn`）：`id`, `name`, `description`, `source`, `target`, `composition`, `volume`, `peak_volume`
  4. `processes`（`Pn.m`，**仅限叶子处理**）：`id`, `name`, `description`, `inputs`, `logic`, `outputs`, `frequency`
  5. `data_stores`（`Sn`）：`id`, `name`, `description`, `composition`, `related_processes`
  （带 `*` 字段允许空字符串或 `"—"`）
- **引用与交叉校验**：`DS`/`F`/`S` 的 `composition` 须引用已定义 `DI`/`DS`（禁止 `DS` 循环引用 `DD-DS-CYCLE`）；与 DFD 双向核对全部 `Fn`、`Sn`、叶子 `Pn.m`（禁止出现非叶子父处理 `X-DFD-DD-PROC-NONLEAF`）及输入/输出流集合。

### 2.3 Check 3：E-R → 关系模式与精确 3NF 验证
- **E-R 映射**（复用 `scripts/edraw/` 全局 E-R JSON）：每个实体须对应一张关系（`X-ER-REL-MISSING-ENTITY`）；每个 `m:n` 或多元联系须映射为**独立**关系，不得并入实体（`X-ER-REL-MISSING-MN` / `X-ER-REL-MN-MERGED`）。可用 `"source_er": "id"` 或 `["entity_id", "rel_id"]` 显式声明。
- **PK/FK 完整性**：非空 PK；FK 列数、表名、目标列须合法，且目标列必须是目标表的 PK / 候选码 / `unique_keys`（`REL-FK-NOT-PK`）。
- **精确范式判定**：基于 Armstrong 属性闭包 `X+` 自动发现全部最小候选码、校验 PK 为最小超码，并逐表检测：
  - `REL-2NF-VIOLATION`：复合候选码存在非主属性**部分函数依赖** → 降为 `1NF`；
  - `REL-3NF-VIOLATION`：存在非超码决定的非主属性**传递函数依赖** → 降为 `2NF`；
  - `REL-BCNF-NOTE`（info）：满足 3NF 但存在非超码决定主属性（经典 3NF 非 BCNF 情形，不计为错误）。

---

## 3. 输入 JSON 骨架

### 数据字典（`dd.json`）
```json
{
  "data_items": [
    {"id": "DI-1", "name": "SupNo", "meaning": "供应商编号", "relation": "—", "type": "VARCHAR2", "length": 8, "range": "非空唯一"}
  ],
  "data_structures": [
    {"id": "DS-1", "name": "SupplierInfo", "meaning": "供应商信息", "composition": ["DI-1"]}
  ],
  "data_flows": [
    {"id": "F1", "name": "订货单", "description": "向供应商订货", "source": "P1.1", "target": "E1", "composition": ["DS-1"], "volume": "30次/月", "peak_volume": "60次/月"}
  ],
  "processes": [
    {"id": "P1.1", "name": "下订货单", "description": "生成订货单", "inputs": ["F2"], "logic": "汇总需求", "outputs": ["F1"], "frequency": "30次/月"}
  ],
  "data_stores": [
    {"id": "S1", "name": "库存账目", "description": "库存数量", "composition": ["DI-1"], "related_processes": ["P1.1"]}
  ]
}
```

### 关系模式与函数依赖（`relations.json`）
```json
{
  "relations": [
    {
      "name": "Purchase",
      "source_er": ["purchase", "r_supply"],
      "attributes": ["PurNo", "PurDate", "SupNo"],
      "primary_key": ["PurNo"],
      "unique_keys": [],
      "foreign_keys": [
        {"columns": ["SupNo"], "ref_table": "Supplier", "ref_columns": ["SupNo"]}
      ],
      "functional_dependencies": [
        {"lhs": ["PurNo"], "rhs": ["PurDate", "SupNo"]}
      ]
    }
  ]
}
```

完整正/反例见 [`../../scripts/qa/examples/`](../../scripts/qa/examples/)（`valid_project/` 通过 `--strict` 零错误零警告；`invalid_*.json` 演示父子不平衡、红线违规、DD 错配、2NF 部分依赖与 3NF 传递依赖拦截）。

## 4. 自测

```bash
python3 scripts/qa/test_qa.py
```
