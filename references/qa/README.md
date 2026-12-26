# 跨产出物 QA 校验器（DFD / DD / E-R → 3NF）

校验三层 DFD、五表数据字典与全局 E-R → 关系模式的一致性及精确 3NF。

## 1. CLI 命令

```bash
# 全量联合校验
python3 scripts/qa/check_artifacts.py \
  --dfd-dir <dfd_json_dir> --dd dd.json --er er_global.json --relations relations.json \
  --strict --json

# 单独校验 DFD 或关系模式
python3 scripts/qa/check_artifacts.py --dfd dfd_l0.json --dfd dfd_l1.json
python3 scripts/qa/check_artifacts.py --relations relations.json --json

# 单元测试
python3 scripts/qa/test_qa.py
```

**退出码**：`0` 通过；`1` 存在 `ERROR`；`2` `--strict` 下存在 `WARNING`。

## 2. 规则码速查

### 2.1 三层 DFD（复用 `scripts/edraw/` 格式）
- **编号**：`E<n>`、`P0`/`P<n>`/`P<n>.<m>`、`F<n>`、`S<n>`。
- `DFD-R1-NO-PROCESS`：每条流至少一端须为 `P`。
- `DFD-R2-BAL-*`：父子图平衡（缺失/多余/方向反转/名称或外部端不匹配）。
- `DFD-R3-BLACKHOLE` / `DFD-R3-MIRACLE` / `DFD-R3-ISOLATED`：每个 `P` 须 ≥1 输入且 ≥1 输出。
- `DFD-R4-STORE-*`（warning）：仅写不读 / 仅读不写 / 孤立存储。
- `DFD-GUIDE-PROC-COUNT` / `DFD-GUIDE-UNIFORM-DEPTH`（warning）：子处理 3–8 个、叶子深度均匀。
- **边界**：子图 `externals` 必在边界外；与父处理相连或标 `"inside_boundary": false` 的共享 `stores` 也在边界外。
- **bundle 共存**：`--dfd-dir` 检测到拆页 JSON 时自动跳过多页封装（`*_bundle.json` 或仅含顶层 `pages` 数组的文件）；显式 `--dfd` 仍严格校验。

### 2.2 五表数据字典（DD）与 DFD 交叉校验
1. `data_items`（`DI-n`）：`id`, `name`, `meaning`, `relation`*（兼容 `constraints` / `约束规则`）, `type`, `length`*, `range`
2. `data_structures`（`DS-n`）：`id`, `name`, `meaning`, `composition`
3. `data_flows`（`Fn`）：`id`, `name`, `description`, `source`, `target`, `composition`, `volume`, `peak_volume`
4. `processes`（`Pn.m`，**仅叶子**）：`id`, `name`, `description`, `inputs`, `logic`, `outputs`, `frequency`
5. `data_stores`（`Sn`）：`id`, `name`, `description`, `composition`, `related_processes`

带 `*` 允许空串或 `"—"`。校验 `DI`/`DS` 引用与无环（`DD-DS-CYCLE`）、禁止截断省略号（`DD-TRUNCATED`：`description`/`logic`/`meaning` 不得含 `…` 或末尾 `...`），以及与 DFD 的 `Fn`/`Sn`/叶子 `Pn.m`（禁非叶子 `X-DFD-DD-PROC-NONLEAF`）和输入输出流集合双向一致。

### 2.3 E-R → 关系模式与 3NF
- 全局 E-R 须连通：`ER-ISOLATED-ENTITY`（warning：零联系的孤立实体）、`ER-DISCONNECTED-COMP`（warning：存在多个不连通分量）。
- 实体须有对应关系（`X-ER-REL-MISSING-ENTITY`）；`m:n` / 多元联系须独立建表（`X-ER-REL-MISSING-MN` / `X-ER-REL-MN-MERGED`）；支持 `"source_er": "id"` 或 `["entity_id", "rel_id"]`。
- 非空 PK；FK 目标须为目标表 PK / 候选码 / `unique_keys`（`REL-FK-NOT-PK`）。
- 基于 Armstrong 闭包 `X+` 自动发现全部最小候选码并判定：
  - `REL-2NF-VIOLATION`：复合候选码存在非主属性部分依赖 → `1NF`；
  - `REL-3NF-VIOLATION`：存在非超码决定的非主属性传递依赖 → `2NF`；
  - `REL-BCNF-NOTE`（info）：满足 3NF 但存在非超码决定主属性。

## 3. JSON 字段速查表与骨架（直接按此或样例写，勿翻 `.py` 源码）

完整过检样例见 [`../../scripts/qa/examples/valid_project/`](../../scripts/qa/examples/valid_project/)（`dfd_*.json`、`er_global.json`、`dd.json`、`relations.json`）。带 `*` 为必填，括号内为可选。

```text
dfd_*.json     : externals*[id,name], processes*[id,name], flows*[id,from,to,label] | stores[id,name,inside_boundary], boundary({id,label}|str), pages([...])
er_global.json : entities*[id,name], relationships*[id,name,ends[{entity,card}]] | show_attributes, pages([...])
dd.json        : data_items*[id,name,meaning,type,range | relation/constraints/约束规则, length]
                 data_structures*[id,name,meaning,composition(list)]
                 data_flows*[id,name,description,source,target,composition(list),volume,peak_volume]
                 processes*[id(叶子),name,description,inputs(list),logic,outputs(list),frequency]
                 data_stores*[id,name,description,composition(list),related_processes(list)]
relations.json : relations*[name*, attributes*(list), primary_key*(list) | source_er(str|list), unique_keys(list[list]),
                 foreign_keys([{columns,ref_table,ref_columns}]), functional_dependencies([{lhs,rhs}])]
```

### `dd.json`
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

### `relations.json`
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

正反例见 [`../../scripts/qa/examples/`](../../scripts/qa/examples/)。
