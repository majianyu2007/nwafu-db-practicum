# Edraw 7.0 / 8–14 原生 `.edx` 与 SVG 绘图生成器

生成同时兼容机房 **Edraw 7.0** 与新版 **EdrawMax 8–14** 的原生 `.edx` 矢量图及 `.svg` 预览图。

## 1. Edraw 7.0 格式规格

1. **扩展名须为 `.edx`（非 `.eddx`）**：Edraw 7.0 仅打开 `.edx`/`.edxz`，不支持 EdrawMax 8+ 的 `.eddx`；仅支持导出 SVG/PDF，不支持导入 SVG。
2. **明文 XML（非 ZIP 容器）与单位**：`.edx` 是 UTF-8 **明文 XML** 文件（根元素 `<Document Version="6.6">`，支持多页 `<Page>`），**不是** `.zip` 压缩包（不同于 `.eddx`/`.docx`/`.xlsx`），切勿用 `unzip` 或 `zipfile` 校验 `.edx`（应使用 XML 解析器校验）；`4 Edraw units = 1 mm`（A4 横向 `297×210 mm` 对应 `1188×840`），左上原点，Y 向下。
3. **中文与下划线**：`<Text Rtf="..."/>` 按 `\ansicpg936` + `\fcharset134`（宋体）+ GBK 十六进制转义；Chen E-R 主码同时写 RTF `\ul...\ulnone` 与 `<FontUnderline>TRUE</FontUnderline>`。
4. **连线吸附**：数据流（`ConnectLine`）与 E-R 边（`Line`）写 `<Connects>` 与 `Parent.LOCALX/Y(ShapeN.WORLDX/Y(...))`，拖动节点时自动跟随。
5. **纯黑白工程图与标准符号规范（教师硬性要求）**：所有 TFD / DFD / E-R 的 `.edx` 与 `.svg` 一律采用**纯黑白无彩色样式**（纯白填充 `#FFFFFF` 或无填充、纯黑描边 `#000000`、纯黑文字 `#000000`），禁用任何彩色或浅蓝/浅黄/浅灰底纹填充；边标签白底衬与交叉断口仅保留纯白 `#FFFFFF` 以确保可读。DFD 外部实体（`E`）统一使用**严格正方形**（`width == height`）并在框外左上角绘制纯黑对称 L 形拐角，处理框（`P`）统一使用**直角矩形**加顶栏横线（不带圆角），与课程视频 `1.3`「统一 4 符号」完全一致。

## 2. CLI 用法

```bash
# DFD（自动执行 DFD 四大红线检查）
python3 scripts/edraw/generate_edraw.py --mode dfd --spec scripts/edraw/examples/sample_dfd_l1.json --out-edx out/dfd_l1.edx --out-svg out/dfd_l1.svg

# Chen 氏分/全局 E-R（实训推荐骨架模式 + 自动导出教材 P226–227 图下属性文字清单）
python3 scripts/edraw/generate_edraw.py --mode er --spec scripts/edraw/examples/sample_er_local.json --out-edx out/er_local.edx --out-svg out/er_local.svg --out-attrs out/er_local_attrs.typ

# TFD 业务流程图
python3 scripts/edraw/generate_edraw.py --mode tfd --spec scripts/edraw/examples/sample_tfd.json --out-edx out/tfd_lingliao.edx --out-svg out/tfd_lingliao.svg

# 仅语义校验（--strict 将告警视为失败）
python3 scripts/edraw/generate_edraw.py --mode dfd --spec my_dfd.json --validate-only --strict

# 禁用自动重复数据存储（默认开启，用教材双左竖线 || 就近复制跨行共享存储）
python3 scripts/edraw/generate_edraw.py --mode dfd --spec my_dfd.json --no-dup-stores --out-edx out/dfd.edx --out-svg out/dfd.svg
```

**多页打包**：JSON 顶层写 `{"pages": [page1, page2, ...]}`（每页可设 `"mode": "dfd"|"er"|"tfd"`），输出单文件多页签 `.edx` 与 `<stem>_p1.svg`、`<stem>_p2.svg`...。课程至少需 **3 个核心业务**的 TFD。

## 3. JSON 字段速查表（直接按表或样例写，勿翻 `.py` 源码）

完整可过检样例见 [`../../scripts/qa/examples/valid_project/`](../../scripts/qa/examples/valid_project/) 与 [`../../scripts/edraw/examples/`](../../scripts/edraw/examples/)。

```text
DFD (dfd_*.json)
  root      : externals*, processes*, flows* | stores, boundary({id,label}|str), title, page_name, process_style("rect"|"circle"), duplicate_stores(bool)
  externals : id*(E<n>), name* | side("left"|"right"), x, y
  processes : id*(P0/P<n>/P<n>.<m>), name* | x, y
  stores    : id*(S<n>), name* | inside_boundary(bool), x, y
  flows     : id*(F<n>), from*, to*, label* | bidirectional(bool), dashed(bool)

E-R (er_*.json)
  root          : entities*, relationships* | title, page_name, role("global"|"local"), show_attributes(bool), show_attr_box(bool)
  entities      : id*, name* | weak(bool), attributes([{name*, pk, multivalued, derived}]), x, y
  relationships : id*, name*, ends*([{entity*, card*, role}]) | identifying(bool), attributes([...]), x, y
  说明          : 当 role="local" 且 show_attributes=false 时，默认自动在图正下方生成原生纯黑白属性文本框（含主码 RTF 真下划线），与 2026-12-31 教师课堂提交要求一致；role="global" 默认不生成。

TFD (tfd_*.json)
  root  : nodes*, flows*(别名 edges) | roles(别名 lanes: [{id*, name*}]), title, page_name
  nodes : id*, type*, name* | role(别名 lane), code, copies(1..3), col, x, y
  flows : from*, to* | label, dashed(bool), bidirectional(bool)
```

### 3.1 `--mode dfd`

| 字段 | 必填 | 说明 |
|---|---|---|
| `title` / `page_name` | 否 | 图标题 / 页签名称。**口径必须统一**：以下两套编号均可（`0层DFD` / `1层DFD` / `2层DFD-P<n>`，或 `第一层数据流程图` / `第二层数据流程图` / `第三层——<模块>`），但**同一套图内**的 `page_name` 与 `title` 严禁混用（如页签写 `1层DFD` 而图题写 `第二层`） |
| `process_style` | 否 | `"rect"`（默认，直角矩形加顶栏横线；兼容旧值 `"rounded"` 同样输出直角矩形）或 `"circle"` |
| `duplicate_stores` | 否 | `true`（默认，**按需收敛**）：仅当某数据存储连接 `>= 3` 个处理，或连接 2 个处理且行/秩跨距 `>= 2` 时，才自动生成教材双左竖线 `||` 重复副本；相邻 2 个处理默认保持单份共享（也可加 `--no-dup-stores` 全局关闭） |
| `boundary` | 否 | 父加工虚线框：`{"id": "P0", "label": "P0 系统名"}` |
| `externals` | 是 | `{"id": "E1", "name": "供应商", "side": "left\|right"}`（可选 `x`/`y`） |
| `processes` | 是 | `{"id": "P1", "name": "采购管理"}`（可选 `x`/`y`） |
| `stores` | 否 | `{"id": "S1", "name": "库存账目", "inside_boundary": false}`（可选 `x`/`y`）。L2 子图引用外层/上级已有数据存储时**必须写 `false`**（画在父处理虚线框外）；仅当存储真正隶属当前父处理内部时才写 `true` |
| `flows` | 是 | `{"id": "F1", "from": "P1", "to": "E1", "label": "采购订货单"}`（可选 `bidirectional`, `dashed`） |

自动拦截违反红线 1（两端均非 `P`）及悬空引用；告警黑洞/无源处理框（红线 3）。连线采用独立正交轨道（最小间距 `14px`）并自动清理 `<= 8px` 微抖回折，SVG 预览在垂直交叉点自动绘制白色断口（crossing gap-break）以便逐线追踪；重复数据存储（`||`）在 `.edx` 与 `.svg` 中均同步渲染纯黑白双左竖线（`#000000` 描边、`#FFFFFF` 白底，间距 `10` 单位，不加彩色填充）并保持相同可见编号与名称。

### 3.2 `--mode er`

| 字段 | 必填 | 说明 |
|---|---|---|
| `title` / `page_name` | 否 | 图标题 / 页签名称 |
| `show_attributes` | 否 | `true`（默认，向后兼容教学示例带属性椭圆）；**本课程实训分/全局 E-R 推荐设 `false`**（图内仅画实体、联系与基数，并配合 `--out-attrs <file.md\|.typ>` 导出教材 P226–227 格式图下文字属性清单，严禁把属性文字画进亿图画布） |
| `entities` | 是 | `{"id": "student", "name": "学生", "weak": false, "attributes": [{"name": "学号", "pk": true}]}` |
| `relationships` | 是 | `{"id": "sc", "name": "选课", "identifying": false, "ends": [{"entity": "student", "card": "m"}, {"entity": "course", "card": "n"}], "attributes": [...]}` |

**视频 `2.1`–`2.2` 对齐规则与自动校验**：
- **全正交折线（禁斜线）**：所有实体↔联系连线强制正交直线/折线（`er_entity` 左右端口对齐 `Height*0.50` 零微阶梯，枢纽实体单侧 `≥4` 条腿自动均匀分配独立粘连端口）。
- **基数规范**：二元固定 `1:1`、`1:n`、`m:n`，三元及以上引入 `p`（`m:n:p`）；漏标 `card` 或非规范字母（如 `1:m`、`p:n`）自动告警。
- **自联系规范画法**：同一实体集内部自联系（如 `职工 — 1/n — 领导`）自动生成同侧双平行直线并粘连至菱形对称斜边。
- **实训红线拦截**：自动告警孤立“单实体+属性”图（`relationships` 为空）、多实体图中的孤立实体、缺失 `pk: true`、以及重名多对多/多元联系。
- `ends[]` 可选 `role`；属性支持 `pk: true`（下划线）、`multivalued: true`（双椭圆）、`derived: true`（虚线椭圆）；支持二元/三元及自联系。示例见 `scripts/edraw/examples/`。

### 3.3 `--mode tfd`

| 字段 | 必填 | 说明 |
|---|---|---|
| `title` / `page_name` | 否 | 图标题 / 页签名称 |
| `roles`（或 `lanes`） | 否 | 泳道列表：`{"id": "wh", "name": "仓库管理"}`；省略时为无泳道自由流 |
| `nodes` | 是 | `{"id": "A1", "type": "action", "role": "wh", "name": "开领料单"}`（可选 `lane`、`code`、`col`、`x`、`y`；`document` 支持 `copies: 1..3`） |
| `flows`（或 `edges`） | 是 | `{"from": "Q1", "to": "A4", "label": "充足"}`（可选 `dashed`, `bidirectional`） |

`nodes[].type` 映射：`action`（别名 `process`/`step`，独立矩形）、`decision`（`check`/`branch`，菱形）、`document`（`form`/`report`/`doc`，波浪底单据）、`ledger`（`archive`/`store`/`file`，右敞口台账）、`card`（`stat`/`stats`，左上切角卡片）、`actor`（`role`/`unit`/`department`，圆圈单位）。缺少独立 `action` 框或箭头标签 >14 字符时告警。示例见 [`scripts/edraw/examples/sample_tfd.json`](../../scripts/edraw/examples/sample_tfd.json)。

## 4. 机房协作流与全页视觉验收

1. 由 JSON 生成 `.edx` 与 `.svg`。
2. **必须逐页全检所有生成的 `.svg`（严禁抽检）**：检查无文字压框、无标签互叠、无折线微抖/穿透、箭头方向/基数/下划线正确、L2 外部存储位于虚线框外、页签与图题层级口径一致。若预览/渲染工具报错，须换工具复核，**严禁拿正则 bbox 校验替代视觉验收**。
3. 校验 `.edx` 容器时使用 XML 解析器（如 `xml.etree.ElementTree.parse`），**不要将其当作 `.zip` 压缩包**。
4. 需微调或提交源文件时，用机房 **Edraw 7.0** 直接打开 `.edx` 编辑并导出 PNG/SVG/PDF（`.edx` 已设 `ConLineFixCode=1` 尽量保持路由折线，`ScrollX=0`/`ScrollY=0` 从左上角标题处打开）。
