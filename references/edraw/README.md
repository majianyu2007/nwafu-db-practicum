# Edraw 7.0（亿图图示专家 7.0）原生 `.edx` 与 SVG 绘图生成器

> **用途**：为《数据库综合实践》自动生成原生 `.edx` 矢量图与高清 `.svg` 预览图。纯 Python 3 标准库实现，零第三方依赖。
> **版本兼容性**：生成的 `.edx` 同时原生兼容机房 **Edraw 7.0** 与新版 **EdrawMax 8–14**，同步输出的 `.svg` 可直接导入新版 EdrawMax 或嵌入 Typst 论文与 PPT。

---

## 1. 实测课程安装包（`亿图7.0.rar`）格式规范

经提取并核验超星课程资料 `亿图7.0.rar`（`EdrawMax 7.0.0.0`）可执行文件与内置模板库，得出以下硬规格：

1. **原生文件扩展名为 `.edx`（不是 `.eddx`）**：
   - Edraw 7.0 仅支持打开 **`.edx`**（`Edraw XML Files`）与 `.edxz`（压缩 XML），**不支持 `.eddx`**（`.eddx` 为 EdrawMax 8+ 引入的 ZIP 格式）。
   - 生成的 `.edx` 可在机房 **Edraw 7.0** 原生打开编辑，同时向后兼容 EdrawMax 8–14。
   - Edraw 7.0 仅内置 `SVGExporter.dll` / `PDFExporter.dll`（支持导出 SVG/PDF，不支持导入 SVG）。
2. **XML 结构与坐标单位**：
   - 根元素 `<Document Version="6.6">`（与内置 `config/blank.edx` 一致），支持单页与多页 `<Page>`（如 0/1/2 层 DFD 合并为同一 `.edx` 的多个标签页）。
   - 内部单位：`4 Edraw units = 1 mm`（A4 横向 `297×210 mm` 对应 `1188×840`），左上角原点，Y 轴向下。
3. **中文与下划线编码**：
   - 图元文字存于 `<Text Rtf="..."/>`，由 Windows RichEdit 解析；脚本统一按 `\ansicpg936` + `\fcharset134`（宋体）+ GBK 十六进制转义输出，避免乱码。
   - Chen E-R 主码属性同时写入 RTF `\ul...\ulnone` 与 `<FontUnderline>TRUE</FontUnderline>`。
4. **连接线吸附（Gluing）**：
   - 所有数据流（`Type="ConnectLine"`）与 E-R 边（`Type="Line"`）均写入 `<Connects><Connect .../></Connects>` 与 `Parent.LOCALX/Y(ShapeN.WORLDX/Y(...))` 公式，在 Edraw 7.0 中拖动节点时连线自动跟随。

---

## 2. CLI 调用方式

```bash
# 1. 生成 DFD（原生 .edx + .svg 预览，自动执行 DFD 四大红线检查）
python3 scripts/edraw/generate_edraw.py \
  --mode dfd \
  --spec scripts/edraw/examples/sample_dfd_l1.json \
  --out-edx out/dfd_l1.edx \
  --out-svg out/dfd_l1.svg

# 2. 生成 Chen 氏分 E-R 图或全局 E-R 图
python3 scripts/edraw/generate_edraw.py \
  --mode er \
  --spec scripts/edraw/examples/sample_er_local.json \
  --out-edx out/er_local.edx \
  --out-svg out/er_local.svg

# 3. 生成 TFD 业务流程图（角色泳道 + 独立矩形操作框 + 波浪底单据 + 台账存档 + 检验分支）
python3 scripts/edraw/generate_edraw.py \
  --mode tfd \
  --spec scripts/edraw/examples/sample_tfd.json \
  --out-edx out/tfd_lingliao.edx \
  --out-svg out/tfd_lingliao.svg

# 4. 仅做语义校验（DFD 红线 / E-R 引用与主码 / TFD 角色与长箭头标签检查），加 --strict 将告警也视为失败
python3 scripts/edraw/generate_edraw.py --mode dfd --spec my_dfd.json --validate-only --strict
```

- **多页打包**：在 JSON 顶层写 `{"pages": [page1_spec, page2_spec, ...]}`（每页可各自设 `"mode": "dfd"`、`"er"` 或 `"tfd"`），输出单个多标签 `.edx` 与 `<stem>_p1.svg`、`<stem>_p2.svg`...；实训建议至少准备 **3 个核心业务**的 TFD（可打包为同一 `.edx` 的多个标签页）。

---

## 3. JSON 规格 Schema

### 3.1 `--mode dfd`（三层自顶向下 DFD）

| 字段 | 必填 | 说明 |
|---|---|---|
| `title` / `page_name` | 否 | 图标题 / Edraw 页签名称 |
| `process_style` | 否 | `"rounded"`（默认，圆角矩形+顶部编号栏）或 `"circle"`（圆形加工） |
| `boundary` | 否 | 2/3 层父加工虚线框，如 `{"id": "P0", "label": "P0 系统名"}` |
| `externals` | 是 | 外部实体列表：`{"id": "E1", "name": "供应商", "side": "left\|right"}`（可选 `x`/`y`） |
| `processes` | 是 | 处理框列表：`{"id": "P1", "name": "采购管理"}`（可选 `x`/`y`） |
| `stores` | 否 | 数据存储列表：`{"id": "S1", "name": "库存账目", "inside_boundary": true}`（可选 `x`/`y`） |
| `flows` | 是 | 数据流列表：`{"id": "F1", "from": "P1", "to": "E1", "label": "采购订货单"}`（可选 `bidirectional`, `dashed`） |

**内置校核**：自动拒绝违反 DFD 红线 1（两端均非 `P`）及引用缺失节点的规格；自动提示黑洞/无源处理框（红线 3）。

### 3.2 `--mode er`（Chen 氏分 E-R / 全局 E-R）

| 字段 | 必填 | 说明 |
|---|---|---|
| `title` / `page_name` | 否 | 图标题 / Edraw 页签名称 |
| `show_attributes` | 否 | `true`（默认，分 E-R 带属性椭圆）；设为 `false` 生成全局 E-R 骨架 |
| `entities` | 是 | 实体列表：`{"id": "student", "name": "学生", "weak": false, "attributes": [{"name": "学号", "pk": true}, ...]}` |
| `relationships` | 是 | 联系列表：`{"id": "sc", "name": "选课", "identifying": false, "ends": [{"entity": "student", "card": "m"}, {"entity": "course", "card": "n"}], "attributes": [...]}` |

属性项支持 `pk: true`（下划线主码）、`multivalued: true`（双椭圆）、`derived: true`（虚线椭圆）；支持二元/三元及自联系。完整示例见 `scripts/edraw/examples/`。

---

### 3.3 `--mode tfd`（业务流程图 / TFD）

对齐课程教学视频与 PDF 规范：**独立矩形操作框**（而非把动词说明堆在箭头上）、波浪底单据（支持多联叠层）、右敞口台账存档、左上切角统计卡片、菱形条件/检验分支，支持横向角色泳道或经典圆圈角色两种风格。

| 字段 | 必填 | 说明 |
|---|---|---|
| `title` / `page_name` | 否 | 图标题 / Edraw 页签名称 |
| `roles`（或 `lanes`） | 否 | 角色/部门泳道列表：`{"id": "wh", "name": "仓库管理"}`；省略时进入无泳道自由流模式（可用 `type: "actor"` 画圆圈单位） |
| `nodes` | 是 | 节点列表：`{"id": "A1", "type": "action", "role": "wh", "name": "开领料单"}`（可选 `code`, `col`, `x`, `y`；`document` 支持 `"copies": 1..3` 表示一式多联） |
| `flows`（或 `edges`） | 是 | 有向流程线列表：`{"from": "Q1", "to": "A4", "label": "充足"}`（可选 `dashed`, `bidirectional`；`label` 仅写简短条件/联次，避免长句动词） |

**`nodes[].type` 符号映射**：
- `action`（默认，别名 `process`/`step`）：独立矩形操作框
- `decision`（别名 `check`/`branch`）：菱形检验/条件分支
- `document`（别名 `form`/`report`/`doc`）：波浪底单据/报表（`copies: 1..3` 叠层）
- `ledger`（别名 `archive`/`store`/`file`）：右敞口台账/存档框
- `card`（别名 `stat`/`stats`）：左上切角收集/统计数据卡片
- `actor`（别名 `role`/`unit`/`department`）：圆圈业务处理单位/人员

**内置校核**：自动拒绝缺失/重复 ID、未知 `type`/`role` 或悬空连线；当缺少独立 `action` 操作框或箭头 `label` 超过 14 字符时给出规范告警。完整示例见 [`scripts/edraw/examples/sample_tfd.json`](../../scripts/edraw/examples/sample_tfd.json)。

---

## 4. 机房 Edraw 7.0 协作流

1. Agent 根据需求分析 / 概念设计 JSON 生成 `.edx` 与 `.svg`。
2. 先在本地检查 `.svg`（确认中文无重叠、箭头/基数/主码下划线无误），无须修改时可直接将 `.svg` 嵌入 Typst 论文与 PPT。
3. 需要手工微调或按要求提交亿图源文件时，将 `.edx` 直接拖入机房 **Edraw 7.0** 打开：图元、连线吸附、中文文本、主码下划线均可直接编辑，完成后 `文件 -> 导出` 为 PNG/SVG/PDF 即可。
