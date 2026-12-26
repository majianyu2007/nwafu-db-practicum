# 西农数据库实践实训助手（`nwafu-db-practicum`）

面向西北农林科技大学（NWAFU）《数据库综合实践》（**Oracle 19c + PL/SQL Developer**）的跨平台 Agent Skill（支持 macOS / Linux / Windows 及 Antigravity / Claude Code / Codex）。

> **核心理念：你不需要读任何文档，也不需要记命令。**
> 运行一条安装脚本后，直接用自然语言和 AI 对话即可——AI 会通过内置低上下文 BM25 检索引擎（`scripts/kb/search_kb.py`）精准查阅官方技术规范、超星 4 份教学文档与 4 节实践视频精读、18 篇课堂笔记、《数据库系统概论（第6版）》全书文本并在回复中附上引用依据；通过统一工作区 CLI（`init`/`build`/`check`）编排三层降级浏览器协作（Edge/Chrome CDP、Cookie 导入/文本接力、纯离线）、超星只读查询/AI 陪练副驾、**Edraw 7.0 & 8–14 原生 `.edx` + `.svg`**（TFD/DFD/E-R）、SSOT Typst/Markdown 表格渲染、DFD/DD/3NF 自动化 QA、Oracle 19c SQL 静态校验与跨系统 **UTF-8/GBK** 打包、Typst 论文排版、零依赖可编辑 `.pptx` 5 分钟答辩 PPT 及 `qu-ai-wei` 去 AI 味润色。

---

## 直接这样对 AI 说

- **一键建项目工作区**：「在技能仓库外帮我初始化一个新选题工作区，后面帮我一键构建所有图表/SQL/PPT 并出总检报告」（底层调用 `scripts/practicum.py init|build|check`）
- **查超星任务引擎、资料、作业与 AI 实践（没装 Chrome 也可用）**：「帮我看看超星《数据库综合实践》的动态任务进度、AI 实践要求和待交作业」（支持 Edge/Chrome CDP 副驾 `work-*`/`dialogue-*`、无浏览器 Cookie 纯 HTTP CLI、文本接力或全离线推进）
- **选题、需求分析与阶段一提交**：「评估一下这个选题，按官方标准生成 TFD、多页签三层 DFD（直出 Edraw `.edx` + `.svg`）和 5-Sheet Excel（`dd_tables.xlsx`）五表数据字典，并自动做平衡与一致性检查」
- **概念、逻辑设计与 3NF 核验**：「画出分 E-R 和全局 E-R（`.edx` + `.svg`），转关系模式并用 Armstrong 闭包自动验证每表达到 3NF，再直接渲染成论文用的 Typst 三线表和 Markdown 表」
- **Oracle 19c 实装与跨系统打包**：「生成能在 PL/SQL Developer 直接跑的 Oracle 19c 建表、每表 15 行真实数据、视图、索引、存储过程与触发器，跑完静态校验再打包成 UTF-8 主包 + Windows GBK/CRLF 镜像脚本包」
- **数据库备份迁移**：「给我 Oracle 19c 的 `exp`/`imp` 导出与跨用户导入步骤」
- **论文排版与去 AI 味**：「把老师发的 Word 论文模板 1:1 转成 Typst 并编译 PDF」/「把这一章心得体会去一下 AI 味」
- **5 分钟答辩 PPT**：「按我现在的成果零依赖直出一份 5 分钟可编辑 `.pptx` 答辩 PPT 和逐页讲稿（也可改出 Typst 16:9），顺便跑一遍质量与时长检查」

---

## 一键安装、跨机迁移与体检

零第三方 Python 依赖，仓库无任何本机绝对路径（详见 [`references/install.md`](references/install.md)）：

```bash
# macOS / Linux（默认安装到 ~/.agents/skills，支持 --harness antigravity|claude|codex|all、--copy、--update）
git clone <你的仓库地址> nwafu-db-practicum && cd nwafu-db-practicum
./scripts/install.sh
```

```powershell
# Windows PowerShell 5.1+ / 7+（优先 Directory Junction，无权限自动回退 -Copy）
git clone <你的仓库地址> nwafu-db-practicum; cd nwafu-db-practicum
.\scripts\install.ps1
```

安装完成后会自动运行 `python3 scripts/doctor.py` 检查 Python 3.10+、浏览器/CDP、Typst 与中文字体、可选 `python-pptx` 及已注册技能状态。

---

## 安全边界与上游致谢

- **安全与合规**：浏览器 Profile 与超星 Cookie 隔离在 `$HOME/.nwafu-db-practicum/`（权限 `0600`），绝不入库；超星 CLI 严格只读，AI 副驾默认半自动预填（全自动发送需显式风险确认），绝不代交作业/考试/签到；`qu-ai-wei` 仅用于改善中文表达，不用于规避查重或 AIGC 规范。
- **致谢**：[LIXIYAN01/chaoxing-api](https://github.com/LIXIYAN01/chaoxing-api)（MIT）、[LifelongLazyLearner/qu-ai-wei](https://github.com/LifelongLazyLearner/qu-ai-wei) `v0.12.0`（MIT，见 [`references/qu-ai-wei/LICENSE`](references/qu-ai-wei/LICENSE)）、`nature-paper2ppt` v2.0.0（方法论与审计脚本集成见 [`references/ppt/upstream-paper2ppt.md`](references/ppt/upstream-paper2ppt.md)）、[Typst](https://typst.app/)、王珊等《数据库系统概论（第 6 版）》（仅限个人学习参考）。
- Agent 完整路由与内置知识库入口见 [`SKILL.md`](SKILL.md)。
