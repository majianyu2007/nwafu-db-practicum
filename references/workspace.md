# 统一实训工作区 CLI（`scripts/practicum.py`）

在 Skill 仓库**之外**创建个人课题工作区，用 `init → build → check` 串联全部子工具。

## 目录结构

```text
<workspace>/
├── practicum.json              # 清单（课题名、相对路径、Oracle 服务名、答辩时长）
├── specs/
│   ├── tfd/                    # TFD JSON 规格
│   ├── dfd/                    # 三层 DFD JSON 规格
│   ├── er/                     # Chen E-R JSON 规格（全局图建议命名 er_global.json）
│   ├── dd.json                 # 五表数据字典（DI / DS / F / P / S）
│   └── relations.json          # 关系模式、主外键与函数依赖
├── diagrams/{tfd,dfd,er}/      # 生成的 .edx 与 .svg（多份 DFD/TFD 自动合成 *_all_tabs.edx）
├── sql/
│   ├── src/                    # 可编辑 Oracle 19c 源 SQL
│   └── dist/                   # 打包后的 UTF-8 分步脚本与 run_all.sql（both 含 gbk/）
├── report/
│   ├── report.typ              # Typst 报告源码（仅 --with-sample 预设起步模板；build 编译为 .pdf）
│   └── tables/                 # render_tables.py 生成的 .typ、.md 与 5-Sheet dd_tables.xlsx
├── ppt/
│   ├── deck.json               # 答辩 PPT JSON 规格
│   ├── defense.pptx            # build_pptx.py 生成并审计的 16:9 PPTX
│   └── slides.typ              # 可选 Typst 16:9 模板（仅 --with-sample 预设；build 编译为 .pdf）
└── 交付成品/                   # 面向学生的纯净提交目录（build 自动刷新，零中间文件）
    ├── 01-需求分析/            # 仅含超星提交要求的 2 个文件：三层数据流程图.edx、数据字典.xlsx（TFD 留存 diagrams/tfd/ 供论文插图）
    ├── 02-概念设计/            # 全局E-R图.edx、分E-R图_*.edx
    ├── 03-Oracle实施/          # UTF8/ 与 GBK/（分步 SQL、run_all.sql、.bat）
    └── 04-论文与汇报/          # 课程论文.pdf、答辩PPT.pptx、答辩PPT.pdf（可选）
```

> **交付与整洁规则**：向同学指引超星上传或 Windows 虚拟机拷贝文件时，一律指向 **`交付成品/`**。严禁将调试输出、SSE 抓包、临时脚本、预览截图等中间文件写入项目根目录；临时文件一律放到 `/tmp/` 或 `.tmp/`。

## 三条核心命令

### 1. `init` — 初始化外部工作区

```bash
python3 scripts/practicum.py init --title "课题名称" --out ../my-db-practicum
python3 scripts/practicum.py init --title "示例课题" --out /tmp/nwafu-demo --with-sample
```

参数：`--force`（允许非空目录）、`--service <svc>`（默认 `orcl`）、`--dmp-file <name>`（默认 `practicum_backup.dmp`）、`--expected-minutes <n>`（默认 `5`）、`--json`。默认拒绝写入 Skill 仓库内部。

### 2. `build` — 自动构建已就绪产出物

未编写的阶段自动 `SKIPPED`：

```bash
python3 scripts/practicum.py build --dir ../my-db-practicum --encoding both
python3 scripts/practicum.py build --dir ../my-db-practicum --only diagrams
python3 scripts/practicum.py build --dir ../my-db-practicum --only sql --encoding gbk
```

参数：`--encoding utf8|utf8-bom|gbk|both`（默认 `both`）、`--only diagrams|tables|sql|ppt|typst|deliverables|all`（默认 `all`）、`--strict`、`--force`、`--json`。

| 阶段 | 触发条件 | 子工具 / 行为 |
|---|---|---|
| `diagrams` | `specs/{tfd,dfd,er}/*.json` 非空（或 `specs/{dfd,tfd}_bundle.json`） | `scripts/edraw/generate_edraw.py`；多份 DFD/TFD 单页规格按 `第一层 → 第二层 → 第三层`（TFD 自然序）自动合成单文件多页签 `dfd_all_tabs.edx` / `tfd_all_tabs.edx` 及各页 `.svg`（不输出冗余单页 `.edx`，并自动忽略目录内 `*_bundle.json`） |
| `tables` | `specs/dd.json` 或 `specs/relations.json` 含数据 | `scripts/render/render_tables.py`；含 `dd.json` 时传 `--format all`（产出 `.typ`、`.md` 与 5-Sheet `dd_tables.xlsx`），仅含 `relations.json` 时传 `--format both`；`emitted` 仅记录本次新建或更新的文件 |
| `sql` | `sql/src/` 含 `.sql` 文件 | `scripts/oracle/package_sql.py` |
| `ppt` | `ppt/deck.json` 含非空 `slides` | `scripts/ppt/build_pptx.py` |
| `typst` | `report/*.typ` 或 `ppt/*.typ` 存在（不含 `report/tables/*.typ` 片段）且 `typst` 在 `PATH` | `typst compile --root <workspace_dir> <file.typ> <file.pdf>`（可直接引用 `../diagrams/*.svg`） |
| `deliverables` | 已有可提交成品产出 | 清空重建 `交付成品/{01-需求分析,02-概念设计,03-Oracle实施,04-论文与汇报}`（优选自定义 `*_report.pdf` / `*slides*.pdf`，绝不拷贝重复空白模板或 `.json`/`.typ`/`.svg`） |

### 3. `check` — 一键核验仪表盘

```bash
python3 scripts/practicum.py check --dir ../my-db-practicum
python3 scripts/practicum.py check --dir ../my-db-practicum --strict --json
```

输出 `PASS` / `FAIL` / `SKIPPED`：
- `qa` → `scripts/qa/check_artifacts.py`（`er/` 下优先取 `er_global.json`）
- `oracle` → `scripts/oracle/validate_oracle_sql.py`（优先检查 `sql/dist/`，无则回退 `sql/src/`；存在 `specs/relations.json` 时自动传入 `--relations` 交叉核验）
- `ppt` → `scripts/ppt/audit_pptx_quality.py --json`（默认 `--fail-on high`，`--strict` 用 `--fail-on medium`）

仅当已执行项出现 `FAIL` 时返回非零退出码。
