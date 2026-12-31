# 西农数据库实践实训助手（`nwafu-db-practicum`）

面向西北农林科技大学《数据库综合实践》（**Oracle 19c + PL/SQL Developer**）的跨平台 Agent Skill（macOS / Linux / Windows；Claude Code / Codex / Antigravity）。

装好之后，在 Agent 里说一句“帮我做《XX 管理系统》的数据库综合实践”，它就会按西农的课程规范与考核要求，从选题、建模、Oracle 实施一路推进到论文、答辩 PPT 和最终交付校验。课程总评 100% = 论文与实施 **50%** + 答辩汇报 **20%** + 超星 **20%** + 考勤 **10%**，其中前 **90%** 为本 Skill 可辅助的实训交付与平台任务。

核心检索、绘图、校验、表格导出、SQL 打包与 PPTX 生成工具仅依赖 **Python 3.10+ 标准库**，可离线运行。课程论文 PDF 编译与预览可选安装 Typst / LibreOffice；超星在线查询与 AI 陪练可选本机 Chromium 内核浏览器及手动登录态。完整路由与规则见 [`SKILL.md`](SKILL.md)。

## 它能帮你做什么

| 环节 | 它能做什么 | 主要产出 |
|---|---|---|
| **选题与查规范** | 对照课程 5 条选题硬规评估题目；内置教师要求、课堂笔记、教材的本地知识库，按关键词检索并给出处 | 选题判断、规范依据 |
| **需求分析** | 生成业务流程图（TFD）、三层 DFD（`.edx` + `.svg`）和 5-Sheet 数据字典（数据项 / 数据结构 / 数据流 / 数据存储 / 数据处理），自动检查 DFD 红线、父子平衡与 DD 交叉一致 | `三层数据流程图.edx`、`数据字典.xlsx` |
| **概念设计** | 先分 E-R 再全局 Chen E-R，生成 Edraw `.edx` 与 `.svg`，辅助冲突消解、连通性与基数检查 | `全局E-R图.edx`、`分E-R图_*.edx` |
| **逻辑设计** | E-R 转关系模式（PK/FK），Armstrong 闭包自动验证 3NF，渲染 Typst 三线表 / Markdown / Excel | `relations.json`、各类表格 |
| **Oracle 19c 实施** | 生成 4 步脚本：建表与三类约束、每表 **10–20 行**真实业务数据、索引/序列/视图/存储过程/触发器、验证脚本；按四类规则静态校验，打包 UTF-8 与 GBK/CRLF 并附 `exp`/`imp` 备份恢复脚本 | 可直接拷入 PL/SQL Developer 的脚本包 |
| **课程论文** | 按教师 Word 模板版式用 Typst 排版编译 PDF，整合图表、公式、代码与参考文献；可配合去 AI 味润色，但不改事实与数据 | `课程论文.pdf` |
| **答辩 PPT** | 生成 8–10 页 16:9 可编辑 `.pptx` + 逐页演讲备注；自动审计字号、前后台泄漏、数据一致性；可选逐页预览与 Typst PDF | `答辩PPT.pptx`、`答辩PPT.pdf` |
| **超星学习通** | 复用本机浏览器登录态查询课程、须知、资料、作业、考试、任务点与 AI 实践活动；支持 AI 情景对话草稿风格检查；`READ`/`DRAFT`/`SEND`/`SUBMIT` 4 级授权，绝不代交 | 待办清单、资料下载、提交辅助 |
| **打包与总检** | `build` 事务式构建 + `check --profile release --strict` 一键核验，输出带哈希溯源的 `build_manifest.json` 与可直接提交的 `交付成品/`；失败保留上一版 | `交付成品/`、`build_manifest.json` |
| **排错** | Oracle 19c 语法与 `ORA-*`（如 `ORA-04091` 变异表、`ORA-00979`）、PL/SQL Developer 操作、`exp`/`imp` 导入导出、中文编码与长度 | 定位与修复建议 |

## 三步用起来

### 1. 安装

```bash
# macOS / Linux（默认安装到 ~/.agents/skills；支持 --harness antigravity|claude|codex|all、--copy、--update）
git clone https://github.com/majianyu2007/nwafu-db-practicum.git nwafu-db-practicum && cd nwafu-db-practicum
./scripts/install.sh
```

```powershell
# Windows PowerShell 5.1+ / 7+
git clone https://github.com/majianyu2007/nwafu-db-practicum.git nwafu-db-practicum; cd nwafu-db-practicum
.\scripts\install.ps1
```

安装脚本会自动检测已安装的 Agent Harness 并挂载本 Skill，随后运行 `python3 scripts/doctor.py` 体检。路径映射、卸载、迁移与排障见 [`references/install.md`](references/install.md)。

### 2. 在 Agent 里直接说要做什么

在 Claude Code / Codex / Antigravity 里用自然语言描述任务即可（提到西农数据库综合实践或具体交付物时会自动匹配本 Skill）。例如：

- “帮我评估选题《校园二手交易管理》是否符合数据库综合实践的选题要求。”
- “用 `nwafu-db-practicum` 初始化《XX 管理系统》工作区，先做需求分析：TFD、三层 DFD 和五表数据字典。”
- “把 E-R 转成关系模式，逐表检查 3NF，并导出三线表。”
- “生成 Oracle 19c 的建表、数据、视图、索引、存储过程、触发器，校验后打包成 UTF-8 和 GBK。”
- “按教师模板写课程论文并编译 PDF，再生成一份 5 分钟答辩 PPT。”
- “查一下超星上数据库综合实践还有哪些作业没交。”

### 3. 生成与交付

工作区默认创建在技能仓库之外（例如 `../my-db-practicum`）。Skill 会自动调用 `init → build → check`，也可以手动执行：

```bash
python3 scripts/practicum.py init --title "我的课题名称" --out ../my-db-practicum
python3 scripts/practicum.py build --dir ../my-db-practicum --encoding both
python3 scripts/practicum.py check --dir ../my-db-practicum --profile release --strict --json
```

只有 `check --profile release --strict` 整体 `PASS` 才算完成最终交付；上传超星或拷去机房时只拿工作区里的 **`交付成品/`**。

## 产出的工作区长什么样

不同选题只会改变文件里的业务内容，目录结构一致（下图为通用结构，不含具体选题内容）：

```text
<你的课题工作区>/
├── 交付成品/                          ← 上传超星 / 拷去机房只用这个目录
│   ├── 01-需求分析/
│   │   ├── 三层数据流程图.edx          # 单文件多页签：L0 / L1 / 各 L2
│   │   └── 数据字典.xlsx               # 固定 5 个 Sheet
│   ├── 02-概念设计/
│   │   ├── E-R图合集.zip              # 超星第一题直传附件：打包好的单文件多页签 E-R图合集.edx
│   │   ├── E-R图合集.edx              # 单文件多页签：全部分 E-R（含下方属性框）+ 全局 E-R
│   │   ├── 分E-R图_<模块>.png         # 高清成品截图（图 + 下方属性文本框，直贴第一题）
│   │   ├── 全局E-R图.png              # 高清成品截图（纯骨架，直贴第二题）
│   │   ├── 全局E-R图.edx
│   │   ├── 分E-R图_<模块>.edx
│   │   └── 分E-R图属性清单.md         # 教材 P226–227 格式图下属性文字（主码下划线）
│   ├── 03-Oracle实施/
│   │   ├── UTF8/                      # 01_schema / 02_data / 03_objects / 04_verify + run_all + exp/imp
│   │   └── GBK/                       # 同上，GBK + CRLF，适配机房环境
│   └── 04-论文与汇报/
│       ├── 课程论文.pdf
│       ├── 答辩PPT.pptx
│       └── 答辩PPT.pdf                # 可选
├── specs/                            # 各阶段 JSON 源稿：tfd/ dfd/ er/ dd.json relations.json project_facts.json
├── diagrams/{tfd,dfd,er}/            # Edraw .edx 源文件与 .svg 预览
├── sql/
│   ├── src/                          # 可编辑 Oracle 19c 源脚本（4 步）
│   └── dist/                         # 打包产物 sql_manifest.json + UTF8/ + GBK/
├── report/                           # report.typ 论文源码、report.pdf、tables/（三线表、dd_tables.xlsx）
├── ppt/                              # deck.json、defense.pptx、assets/
├── practicum.json                    # 工作区配置（标题、路径、Oracle 服务名等）
└── build_manifest.json               # 构建清单（build_id、SHA-256、交付文件溯源）
```

## 常用命令行入口

```bash
# 初始化独立工作区并运行完整构建与发布核验
python3 scripts/practicum.py init --title "我的课题名称" --out ../my-db-practicum
python3 scripts/practicum.py build --dir ../my-db-practicum --encoding both
python3 scripts/practicum.py check --dir ../my-db-practicum --profile release --strict --json

# 环境体检（离线）
python3 scripts/doctor.py --no-network

# 检索内置规则与规范（p0 官方 / p1 课堂笔记 / p2 教材）
python3 scripts/kb/search_kb.py "DFD 父子平衡"
```

各阶段子工具（`generate_edraw.py`、`render_tables.py`、`check_artifacts.py`、`validate_oracle_sql.py`、`package_sql.py`、`build_pptx.py`、`cli.py` 等）入口与参数见 [`SKILL.md`](SKILL.md) 的任务路由表，通常由 Agent 自动调用。

## 文档地图

| 文档 | 内容 |
|---|---|
| [`SKILL.md`](SKILL.md) | Skill 总规则、任务路由表与红线 |
| [`references/workspace.md`](references/workspace.md) | 工作区 `init / build / check` 细节与状态枚举 |
| [`references/practicum-requirements/README.md`](references/practicum-requirements/README.md) | 六大交付模块标准、硬性红线与成绩权重 |
| [`config/course.yaml`](config/course.yaml) | 课程参数单一来源（每表行数、DFD 层数、权重等） |
| [`references/install.md`](references/install.md) | 安装、Harness 路径映射、跨机迁移与体检 |
| [`references/oracle/README.md`](references/oracle/README.md) | Oracle 19c 四类校验规则与打包 |
| [`references/ppt/README.md`](references/ppt/README.md) | 5 分钟答辩 PPT 工作流与审计 |
| [`references/paper/README.md`](references/paper/README.md) | 课程论文写作与排版指南 |
| [`scripts/chaoxing/README.md`](scripts/chaoxing/README.md) | 超星 CLI 命令速查 |

## 安全边界与已验证范围

- **隐私与凭证**：浏览器 Profile 与超星 Cookie 仅存 `$HOME/.nwafu-db-practicum/`（权限 `0600`），不入仓；Cookie 导入建议使用 `--cookie-file <path>` 或 `--cookie-stdin`，避免原文留在命令历史。
- **超星 4 级授权**（HTTP CLI 与浏览器副驾口径一致）：
  - `READ`：只读查询，免确认参数；
  - `DRAFT`：`dowork-upload`、`dowork-save-draft`、`ai-prefill`、`dialogue-prefill`、`work-prefill`、`work-attach` 等草稿/预填动作须 `--confirm-draft`（`--ack-risk` 可选，不执行最终提交）；
  - `SEND`：`ai-send`、`dialogue-send` 须同时传 `--auto-send --ack-risk`；
  - `SUBMIT`：`dialogue-submit` 须同时传 `--confirm-submit --ack-risk`。
  - 绝不代交最终作业、考试或签到，不绕过登录或验证码。
- **未验证边界**：仓库自动化测试均为离线或合成样本校验，**不包含真实 Oracle 19c 机房实例实跑验证**，也**不包含真实超星平台写操作/提交验证**。正式提交前需自行在 Oracle 19c / PL/SQL Developer 与浏览器中复核运行结果和附件。

## 持续集成（CI）

[`.github/workflows/ci.yml`](.github/workflows/ci.yml) 包含两组测试：
- 基础矩阵：`ubuntu-latest`、`macos-latest`、`windows-latest` × Python `3.10` / `3.12` / `3.14`（纯标准库测试、回归用例与非 UTF-8 环境冒烟）；
- 完整发布链路：`ubuntu-latest` + Python `3.12` + Typst（端到端 `init` → `build --encoding both` → `check --profile release --strict`）。

## 上游致谢与许可证

- 本仓库原创代码与文档采用 [MIT License](LICENSE)。
- 上游方法与参考：
  - [LIXIYAN01/chaoxing-api](https://github.com/LIXIYAN01/chaoxing-api)（MIT）
  - [LifelongLazyLearner/qu-ai-wei](https://github.com/LifelongLazyLearner/qu-ai-wei) `v0.12.0`（MIT，[`references/qu-ai-wei/LICENSE`](references/qu-ai-wei/LICENSE)）
  - `nature-paper2ppt` v2.0.0（[`references/ppt/upstream-paper2ppt.md`](references/ppt/upstream-paper2ppt.md)，源包未随附独立许可证与仓库链接）
  - `academic-paper` v3.2.0（maintainer: Cheng-I Wu，[`references/paper/README.md`](references/paper/README.md)，源包未随附独立许可证与仓库链接）
  - [Typst](https://typst.app/)
