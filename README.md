# 西农数据库实践实训助手（`nwafu-db-practicum`）

面向西北农林科技大学《数据库综合实践》（**Oracle 19c + PL/SQL Developer**）的跨平台 Agent Skill（macOS / Linux / Windows；Antigravity / Claude Code / Codex）。

装好后直接用自然语言提出需求即可，Agent 会自动检索内置权威资料并附上引用依据、调用工具生成与校验产出。完整路由与规则见 [`SKILL.md`](SKILL.md)。

## 常用指令示例

- 「在仓库外初始化一个新选题工作区，后续一键构建并总检」（`scripts/practicum.py init|build|check`）
- 「看看超星《数据库综合实践》的任务进度、AI 实践和待交作业」（支持 Edge/Chrome CDP、Cookie 导入、文本接力或全离线）
- 「评估这个选题，生成 TFD、多页签三层 DFD（`.edx` + `.svg`）和 5-Sheet Excel 数据字典 `dd_tables.xlsx`，并做平衡检查」
- 「画分/全局 E-R（`.edx` + `.svg`），转关系模式并验证每表达到 3NF，渲染 Typst 三线表和 Markdown 表」
- 「生成 Oracle 19c 建表、每表 15 行真实数据、视图、索引、存储过程与触发器，校验后打包为 UTF-8 + GBK/CRLF」
- 「给我 Oracle 19c `exp`/`imp` 导出与跨用户导入步骤」
- 「把老师的 Word 模板 1:1 转成 Typst 并编译 PDF」/「把这一章心得去 AI 味」
- 「生成 5 分钟可编辑 `.pptx` 答辩 PPT 和逐页讲稿（或 Typst 16:9）并做质量审计」

## 安装与体检

```bash
# macOS / Linux（默认安装到 ~/.agents/skills；支持 --harness antigravity|claude|codex|all、--copy、--update）
git clone <你的仓库地址> nwafu-db-practicum && cd nwafu-db-practicum
./scripts/install.sh
```

```powershell
# Windows PowerShell 5.1+ / 7+
git clone <你的仓库地址> nwafu-db-practicum; cd nwafu-db-practicum
.\scripts\install.ps1
```

安装后会自动运行 `python3 scripts/doctor.py`（详情见 [`references/install.md`](references/install.md)）。

## 安全边界与上游致谢

- 浏览器 Profile 与超星 Cookie 仅存 `$HOME/.nwafu-db-practicum/`（`0600`），绝不入库；超星 CLI 默认只读，写入与全自动 AI 发送均须 `--ack-risk`，绝不代交作业/考试/签到；`qu-ai-wei` 仅用于改善表达。
- 上游致谢：[LIXIYAN01/chaoxing-api](https://github.com/LIXIYAN01/chaoxing-api)（MIT）、[LifelongLazyLearner/qu-ai-wei](https://github.com/LifelongLazyLearner/qu-ai-wei) `v0.12.0`（MIT，[`LICENSE`](references/qu-ai-wei/LICENSE)）、`nature-paper2ppt` v2.0.0（[`upstream-paper2ppt.md`](references/ppt/upstream-paper2ppt.md)）、[Typst](https://typst.app/)、王珊等《数据库系统概论（第 6 版）》（仅限个人学习参考）。
