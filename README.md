# 西农数据库实践实训助手（`nwafu-db-practicum`）

面向西北农林科技大学（NWAFU）《数据库综合实践》（**Oracle 19c + PL/SQL Developer**）的 Agent Skill。

> **核心理念：你不需要读任何文档，也不需要记命令。**
> 安装软链接后，直接用自然语言和 AI 对话即可——AI 会自动查阅内置的官方技术规范、4 份超星教学文档、18 篇西农课堂笔记、《数据库系统概论（第6版）》全书文本，并代你拉起浏览器、查超星资料/作业、生成可直接用机房 **Edraw 7.0** 打开的 `.edx`/`.svg` 三层 DFD 与 Chen E-R 图、编写 Oracle 19c 脚本、转 Typst 排版和去 AI 味润色。

---

## 直接这样对 AI 说

- **查超星资料与作业**：「帮我看看超星《数据库综合实践》有哪些资料、作业、任务点和 AI 实践」
- **选题与需求分析**：「帮我评估一下这个选题合不合适，然后按官方标准生成三层 DFD（直接输出 Edraw 7.0 `.edx` + `.svg`）和五张数据字典二维表」
- **概念与逻辑设计**：「把我的需求做成自底向上的分 E-R 和全局 E-R（输出 Edraw 7.0 `.edx` + `.svg`），再转关系模式并逐表证明 3NF」
- **Oracle 19c 实装**：「生成能在 PL/SQL Developer 直接跑的 Oracle 19c 建表、每表 15 行真实数据、视图、索引、存储过程和触发器脚本」
- **数据库备份迁移**：「教我用 Oracle 19c 的 `exp`/`imp` 把当前用户的数据导出迁移到新用户」
- **论文排版与润色**：「这是老师发的 Word 论文模板，帮我 1:1 转成 Typst 并编译 PDF」/「把这一章心得体会去一下 AI 味」
- **5 分钟汇报**：「按我现在的成果生成 5 分钟答辩 PPT 大纲和讲稿」

---

## 3 行安装与跨机迁移

零第三方 Python 依赖，仓库无任何本机绝对路径，克隆到任意 macOS / Linux / Windows 机器即可复用：

```bash
git clone <你的仓库地址> nwafu-db-practicum && cd nwafu-db-practicum
mkdir -p "$HOME/.agents/skills" && ln -s "$PWD" "$HOME/.agents/skills/nwafu-db-practicum"
# 若客户端读取 ~/.gemini/config/skills，可按需补一条：ln -s "$PWD" "$HOME/.gemini/config/skills/nwafu-db-practicum"
```

**本机前置**：Python 3.10+（纯标准库）、任意 Chromium 内核浏览器（Chrome/Edge/Brave，用于超星登录）、Typst CLI（编译 PDF）、Oracle 19c + PL/SQL Developer（数据库实验环境）。

---

## 安全边界与上游致谢

- **安全与合规**：浏览器 Profile 与超星 Cookie 隔离在 `$HOME/.nwafu-db-practicum/`（权限 `0600`），绝不入库；超星脚本**严格只读**，登录、提交作业与 AI 实践均在可见浏览器窗口由本人亲自完成；`qu-ai-wei` 仅用于提升中文技术表达，不用于规避查重或 AIGC 规范。
- **致谢**：[LIXIYAN01/chaoxing-api](https://github.com/LIXIYAN01/chaoxing-api)（MIT）、[LifelongLazyLearner/qu-ai-wei](https://github.com/LifelongLazyLearner/qu-ai-wei) `v0.12.0`（MIT，见 [`references/qu-ai-wei/LICENSE`](references/qu-ai-wei/LICENSE)）、[Typst](https://typst.app/)、王珊等《数据库系统概论（第 6 版）》（仅限个人学习参考）。
- Agent 完整路由与内置知识库入口见 [`SKILL.md`](SKILL.md)。
