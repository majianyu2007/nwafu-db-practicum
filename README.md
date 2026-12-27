# 西农数据库实践实训助手（`nwafu-db-practicum`）

面向西北农林科技大学《数据库综合实践》（**Oracle 19c + PL/SQL Developer**）的跨平台 Agent Skill（macOS / Linux / Windows；Antigravity / Claude Code / Codex）。

核心检索、绘图、校验、表格导出、SQL 打包与 PPTX 生成工具仅依赖 **Python 3.10+ 标准库**，可离线运行。课程论文 PDF 编译与预览可选安装 Typst / LibreOffice；超星在线查询与 AI 陪练可选本机 Chromium 内核浏览器及手动登录态。完整路由与规则见 [`SKILL.md`](SKILL.md)。

## 主要功能

- **外部工作区与总检**：`scripts/practicum.py init --title "<选题名>" --out <目录> [--with-sample]` 初始化独立工作区，后续执行 `build --dir <目录> --encoding both` 与 `check --dir <目录> --profile release --strict --json` 校验。
- **需求与概念建模**：按规范生成 TFD、三层 DFD（`.edx` + `.svg`）、分/全局 E-R 图及 5-Sheet Excel 数据字典 `dd_tables.xlsx`，并做父子图平衡检查。
- **逻辑设计与表格渲染**：将 E-R 转为关系模式并检查 3NF，渲染 Typst 三线表、Markdown 表与 Excel。
- **Oracle 19c 实施与打包**：生成建表、每表 **10–20 行**真实业务数据（内置样例默认每表 10 行）、视图、索引、存储过程与触发器，校验后打包为 UTF-8 与 GBK/CRLF。另附 Oracle 19c `exp`/`imp` 导入导出操作步骤参考。
- **课程论文与润色**：按 [`references/typst/guide.md`](references/typst/guide.md) 与 `templates/typst/starter.typ` 辅助重建教师 Word 模板版式并编译 PDF（仓库不含自动 `.docx` → `.typ` 转换脚本）；配合 `qu-ai-wei` 规则改善课程论文表达。
- **答辩 PPT**：生成可编辑 `.pptx`（16:9，零外部依赖）与逐页演讲备注，或使用 Typst 16:9 模板，并运行 `scripts/ppt/audit_pptx_quality.py` 审计。
- **超星辅助**：支持 Chromium CDP 同步、Cookie 文件/标准输入导入、文本接力或全离线模式，查询任务进度、资料、待交作业与 AI 实践。

## 安装与环境检查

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

安装后会自动运行 `python3 scripts/doctor.py`（详情见 [`references/install.md`](references/install.md)）。

## 常用命令行入口

```bash
# 1. 初始化独立工作区并运行完整构建与发布核验
python3 scripts/practicum.py init --title "玩具进销存管理系统" --out /tmp/my_ws --with-sample
python3 scripts/practicum.py build --dir /tmp/my_ws --encoding both
python3 scripts/practicum.py check --dir /tmp/my_ws --profile release --strict --json

# 2. 环境体检（离线）
python3 scripts/doctor.py --no-network

# 3. 检索内置规则与规范
python3 scripts/kb/search_kb.py "DFD 父子平衡"
```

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
