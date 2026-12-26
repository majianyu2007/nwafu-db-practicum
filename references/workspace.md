# 统一实训工作区 CLI（`scripts/practicum.py`）

在 Skill 仓库**之外**创建个人课题工作区，用 `init → build → check` 串联全部子工具。

## 目录结构

```text
<workspace>/
├── practicum.json              # 清单（课题名、相对路径、Oracle 服务名、答辩时长）
├── build_manifest.json         # 构建清单（build_id、源 SHA-256、encoding_mode、artifacts/dist_files 溯源与哈希）
├── specs/
│   ├── tfd/                    # TFD JSON 规格
│   ├── dfd/                    # 三层 DFD JSON 规格
│   ├── er/                     # Chen E-R JSON 规格（全局图建议命名 er_global.json）
│   ├── dd.json                 # 五表数据字典（DI / DS / F / P / S）
│   ├── relations.json          # 关系模式、主外键与函数依赖
│   └── project_facts.json      # 论文与答辩 PPT 共享的权威业务事实包（含确认需求与教师反馈）
├── diagrams/{tfd,dfd,er}/      # 生成的 .edx 与 .svg（多份 DFD/TFD 自动合成 *_all_tabs.edx；受 .practicum-managed 保护）
├── sql/
│   ├── src/                    # 可编辑 Oracle 19c 源 SQL
│   └── dist/                   # sql_manifest.json + UTF8/ 与/或 GBK/（分编码镜像与 run_all.bat）
├── report/
│   ├── report.typ              # Typst 报告源码（仅 --with-sample 预设起步模板；build 编译为 .pdf）
│   └── tables/                 # render_tables.py 生成的 .typ、.md 与 5-Sheet dd_tables.xlsx
├── ppt/
│   ├── deck.json               # 答辩 PPT JSON 规格
│   ├── defense.pptx            # build_pptx.py 生成并审计的 16:9 PPTX
│   └── slides.typ              # 可选 Typst 16:9 模板（仅 --with-sample 预设；build 编译为 .pdf）
└── 交付成品/                   # 面向学生的纯净提交目录（事务式暂存替换，含 .practicum-managed 归属标记）
    ├── 01-需求分析/            # 仅含超星提交要求的 2 个文件：完整三层时命名为 三层数据流程图.edx（仅顶层草稿命名为 数据流程图_仅顶层草稿.edx）+ 数据字典.xlsx
    ├── 02-概念设计/            # 全局E-R图.edx、分E-R图_*.edx
    ├── 03-Oracle实施/          # 与 --encoding 一致的 UTF8/ 与/或 GBK/（切换编码自动清理过期镜像）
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
| `deliverables` | 前序非跳过阶段全部成功且有可提交产物 | 事务式组装至独立暂存目录（写入 `.practicum-managed`）并原子替换 `交付成品/`；任一构建阶段失败时**完整保留上一版 `交付成品/` 且不覆盖 `build_manifest.json`**。`--only deliverables` 执行有效性前置校验：清单缺失/损坏、产物缺失/损坏或对应源文件已删除时拒绝复用旧产物 |

**统一课程配置源**：校验与构建参数统一读取 [`config/course.yaml`](../config/course.yaml)（支持工作区覆盖或环境变量 `NWAFU_COURSE_CONFIG`），如每表行数 `rows_per_table.min/max`、DFD 层数、范式目标、答辩时长与考核权重。

**并发构建锁**：`build` 启动时在工作区获取原子锁文件 `.practicum.lock`（`O_CREAT | O_EXCL` 写入 PID/时间戳/`build_id`，退出时自动清理）；同一工作区发生并发构建时串行等待或明确拒绝冲突，避免暂存目录与清单互相踩踏。

**源文件删除保护**：清单记录生成产物的 `producer`、`inputs` 与 `origin`（`generated` / `imported`）；若任一源文件被删除且非外部导入产物，构建不再复用旧生成物，检查阶段将其标记为 `STALE`。

### 3. `check` — 一键核验仪表盘

```bash
python3 scripts/practicum.py check --dir ../my-db-practicum
python3 scripts/practicum.py check --dir ../my-db-practicum --profile draft --strict
python3 scripts/practicum.py check --dir ../my-db-practicum --profile release --strict --json
```

支持状态枚举：`PASS` / `FAIL` / `SKIPPED` / `STALE` / `UNKNOWN` / `INCOMPLETE` / `MISSING` / `CORRUPT` / `MODIFIED`（任一非 `PASS`/`SKIPPED` 异常均不会被聚合为 `PASS`）。
- `qa` → `scripts/qa/check_artifacts.py --profile draft|release --validate-schemas`（完整传入 `--tfd-dir`、`--dfd-dir`/bundle、`--dd`、`--er`、`--relations`、`--sql-dir`、`--deck`、`--facts`、`--practicum`；JSON 损坏直接 `FAIL`）
- `oracle` → `scripts/oracle/validate_oracle_sql.py --encoding auto`（分开校验 `sql/src/` 与 `sql/dist/`，并对比 `sql_manifest.json` 哈希标记 `STALE`）
- `ppt` → `scripts/ppt/audit_pptx_quality.py --json`（`draft` 默认 `--fail-on high`，`--strict` 或 `release` 用 `--fail-on medium`）
- `freshness` → 对比当前源码 SHA-256 与 `build_manifest.json`（及 `sql_manifest.json`），源码变动或删除未重建时标记 **`STALE`**
- `artifact_integrity` → 独立核验 `build_manifest.json` 与交付产物：清单缺失/损坏报 `MISSING`/`CORRUPT`；交付文件不存在报 `MISSING`；0 字节或 `.xlsx`/`.pptx` ZIP 结构损坏报 `CORRUPT`；SHA-256 与清单不一致报 `MODIFIED`；`release` 下必需交付子目录缺失或为空报 `INCOMPLETE`；非导入产物的 `inputs` 源文件被删除报 `STALE`
- `release` → `--profile release` 下强制核验全部必需交付物（TFD、完整三层 DFD L0+L1+>=1 L2、DD、ER、无 `UNKNOWN` 范式的 Relations、新鲜 SQL、论文 PDF、PPTX 及必需工具 `typst`），缺项或 `STALE`/`UNKNOWN`/`INCOMPLETE`/`MISSING`/`CORRUPT`/`MODIFIED`/`SKIPPED` 均返回非零退出码。

**路径与归属保护**：`practicum.json` 中全部配置路径须经 `resolve()` 限定在工作区内部，`deliverables_dir` 不得与源码/构建输出目录重叠；删除操作校验 `.practicum-managed` 归属标记，拒绝清空未受管目录。
