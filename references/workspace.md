# 统一实训工作区 CLI (`scripts/practicum.py`)

纯 Python 3 标准库、跨平台（macOS / Linux / Windows）。用于**在 Skill 仓库之外**创建干净的学生个人课题工作区，并用三条命令完成 `init → build → check`。

## 工作区目录结构

```text
<workspace>/
├── practicum.json              # 工作区清单（课题名、相对路径、Oracle 服务名、答辩时长）
├── specs/
│   ├── tfd/                    # 业务流程图 JSON 规格（TFD）
│   ├── dfd/                    # 三层数据流程图 JSON 规格（0/1/2 层 DFD）
│   ├── er/                     # Chen 氏 E-R 图 JSON 规格（建议全局图命名为 er_global.json）
│   ├── dd.json                 # 官方五表数据字典（DI / DS / F / P / S）
│   └── relations.json          # 关系模式、主外键与函数依赖
├── diagrams/                   # 自动生成的原生 Edraw .edx 与 .svg 预览
│   ├── tfd/
│   ├── dfd/
│   └── er/
├── sql/
│   ├── src/                    # 可编辑 Oracle 19c 源 SQL（01–04）
│   └── dist/                   # 打包后的 UTF-8 分步脚本与 run_all.sql（both 时含 gbk/ 镜像）
├── report/
│   ├── report.typ              # Typst 报告起步模板
│   └── tables/                 # 由 render_tables.py 生成的 .typ 与 .md 表格
└── ppt/
    ├── deck.json               # 答辩幻灯片 JSON 规格（可选）
    ├── defense.pptx            # 由 build_pptx.py 生成并审计的可编辑 16:9 PPTX
    └── slides.typ              # 可选 Typst 16:9 幻灯片起步模板
```

## 三条核心命令

### 1. 初始化外部工作区 (`init`)

```bash
# 干净空脚手架（默认拒绝写入 Skill 仓库内部）
python3 scripts/practicum.py init --title "课题名称" --out ../my-db-practicum

# 附带可通过校验的示例规格（便于立即可跑 build 与 check）
python3 scripts/practicum.py init --title "示例课题" --out /tmp/nwafu-demo --with-sample
```

常用参数：`--force`（允许非空目录）、`--service <svc>`（默认 `orcl`）、`--dmp-file <name>`（默认 `practicum_backup.dmp`）、`--expected-minutes <n>`（默认 `5`）、`--json`。

### 2. 自动构建已就绪产出物 (`build`)

按需探测已编写的规格并调用对应子工具；尚未编写的阶段自动标记 `SKIPPED`，不阻塞推进：

```bash
python3 scripts/practicum.py build --dir ../my-db-practicum --encoding both
python3 scripts/practicum.py build --dir ../my-db-practicum --only diagrams
python3 scripts/practicum.py build --dir ../my-db-practicum --only sql --encoding gbk
```

常用参数：`--encoding utf8|utf8-bom|gbk|both`（默认 `both`）、`--only diagrams|tables|sql|ppt|all`（默认 `all`）、`--strict`、`--force`、`--json`。

| 阶段 | 触发条件 | 调用子工具 |
|---|---|---|
| `diagrams` | `specs/{tfd,dfd,er}/*.json` 非空 | `scripts/edraw/generate_edraw.py` |
| `tables` | `specs/dd.json` 或 `specs/relations.json` 含数据 | `scripts/render/render_tables.py` |
| `sql` | `sql/src/` 含 `.sql` 文件 | `scripts/oracle/package_sql.py` |
| `ppt` | `ppt/deck.json` 含非空 `slides` | `scripts/ppt/build_pptx.py` |

### 3. 一键跨产出物核验 (`check`)

```bash
python3 scripts/practicum.py check --dir ../my-db-practicum
python3 scripts/practicum.py check --dir ../my-db-practicum --strict --json
```

统一输出 `PASS` / `FAIL` / `SKIPPED` 仪表盘：
- `qa` → `scripts/qa/check_artifacts.py`（核验 DFD、五表 DD、E-R 与 3NF；`er/` 下优先取 `er_global.json`）
- `oracle` → `scripts/oracle/validate_oracle_sql.py`（优先检查 `sql/dist/` 目录，自动分离并核验 `gbk/` 镜像乱码而不重复计数；无 dist 时回退检查 `sql/src/`）
- `ppt` → `scripts/ppt/audit_pptx_quality.py`（检查 `ppt/defense.pptx` 或首个 `.pptx`；默认 `--fail-on high`，`--strict` 时为 `--fail-on medium`）

仅当已执行的检查项出现 `FAIL` 时返回非零退出码。
