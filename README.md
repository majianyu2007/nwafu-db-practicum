# 西农数据库实践实训助手（`nwafu-db-practicum`）

面向西北农林科技大学（NWAFU）《数据库综合实践》课程的**实用型、可迁移** Agent Skill 与零依赖工具集。

本技能坚持**指令优先、按需切入、主动推荐可执行操作**（不死板卡时间节点或固定阶段顺序），以官方《数据库综合实践》质量要求（三层 DFD + 五表数据字典、自底向上分/全局 E-R 图、3NF 关系模式与视图索引、**Oracle** SQL/PL-SQL 实施、课程论文与 5 分钟 PPT 汇报）为参考基准，整合课堂笔记、可见托管浏览器、超星学习通只读 CLI、Typst 排版与教师模板转换指南，以及自包含的 `qu-ai-wei` 中文去 AI 味规则集。

## 核心特性

- **官方质量参考与按需清单**（[`references/practicum-requirements/README.md`](references/practicum-requirements/README.md)）：汇总 6 大核心模块交付标准、成绩权重公式（论文及成果 50% + 交流汇报 20% + 超星 20% + 考勤 10%）、课程参考进度（仅作背景信息）与机房/指导老师安排，随时按需核查。
- **随行课堂笔记与 Oracle 口径**（[`references/course-notes/README.md`](references/course-notes/README.md)）：内置《数据库原理与应用》第 1–11 周全部 18 篇课堂笔记及 227 张板书/录屏截图（全相对路径），并按实践模块建立索引与 Oracle 语法速查。
- **可见持久化托管浏览器**（[`scripts/browser/`](scripts/browser/launch_managed_browser.sh) & [`references/browser/managed-browser.md`](references/browser/managed-browser.md)）：零第三方 Python 依赖，自动启动独立 Profile（`$HOME/.nwafu-db-practicum/chrome-profile`）并开放本地 CDP 端口，支持用户亲自完成超星/西农机构登录（`--nwafu` / `fid=2298`）并持久复用会话。
- **超星学习通只读 CLI**（[`scripts/chaoxing/`](scripts/chaoxing/README.md) & [`references/chaoxing-api/README.md`](references/chaoxing-api/README.md)）：基于 Python 3.10+ 标准库，直接从托管浏览器同步 Cookie，查询课程、作业截止时间、实践任务要求并下载 `ananas` 附件。
- **Typst 排版与教师模板转换**（[`references/typst/guide.md`](references/typst/guide.md) & [`templates/typst/`](templates/typst/README.md)）：内置跨平台字体预设（`macos` / `windows` / `linux` / `source-han`）、最小冒烟脚手架 `starter.typ` 与详细的「教师官方 Word/PDF 模板转 Typst 重建指南」，收到正式模板后可快速 1:1 复刻。
- **自包含 `qu-ai-wei` 去 AI 味规则集**（[`references/qu-ai-wei/README.md`](references/qu-ai-wei/README.md)）：内置上游 `v0.12.0` 完整规则与数据库实训报告专项适配指南 [`db-practicum-adaptation.md`](references/qu-ai-wei/db-practicum-adaptation.md)，保护 SQL、表/字段命名、范式推导与实测结果，消除模板化套话。
- **零硬编码、跨设备可迁移**：仓库内不硬编码任何本机绝对路径，运行态 Profile 与 Cookie 均隔离在 `$HOME/.nwafu-db-practicum/`，支持跨 macOS / Linux / Windows 无缝迁移。

## 目录结构

```text
nwafu-db-practicum/
├── SKILL.md                               # Agent Skill 主入口（按需切入工作流与模块导航）
├── README.md                              # 项目说明文档
├── .gitignore                             # 忽略系统垃圾、Python 缓存、凭证与编译 PDF
├── references/
│   ├── practicum-requirements/
│   │   └── README.md                      # 官方质量标准、按需模块清单、成绩权重与参考进度
│   ├── course-notes/
│   │   ├── README.md                      # 18 篇课堂笔记按模块索引与 Oracle 语法口径
│   │   └── 数据库原理与应用/               # 18 篇笔记 + 227 张离线截图
│   ├── browser/
│   │   └── managed-browser.md             # 托管浏览器与 CDP 协作指南
│   ├── chaoxing-api/
│   │   └── README.md                      # 超星 API 架构、DOM 规范与 NWAFU 工作流
│   ├── typst/
│   │   └── guide.md                       # Typst 字体预设、数据库排版片段与教师模板转换指南
│   └── qu-ai-wei/
│       ├── README.md                      # qu-ai-wei v0.12.0 集成说明
│       ├── db-practicum-adaptation.md     # 数据库实践报告专项适配指南
│       ├── upstream-rules.md              # 上游核心规则（无嵌套 skill frontmatter）
│       ├── pattern-catalog.md             # 八大模式族目录
│       ├── editing-boundaries.md          # 编辑边界与停手判定
│       ├── whitelists.md / examples.md / brand-voice.md / platform-patterns.md
│       └── LICENSE                        # 上游 MIT 许可证
├── scripts/
│   ├── browser/
│   │   ├── launch_managed_browser.sh      # 跨平台可见托管浏览器启动/复用脚本
│   │   └── cdp_client.py                  # 纯标准库 CDP HTTP/WebSocket 控制客户端
│   └── chaoxing/
│       ├── README.md                      # 超星 CLI 快速上手
│       ├── cli.py                         # 命令行入口（sync-cookies/courses/homeworks/download 等）
│       ├── client.py                      # ChaoxingClient 核心实现
│       └── cdp_cookies.py                 # 本地 CDP Cookie 同步与读写模块
└── templates/
    ├── typst/
    │   ├── README.md                      # 模板状态说明（待教师正式模板落地）
    │   └── starter.typ                    # 离线零告警最小冒烟/起步模板
```

## 安装与跨机器迁移

克隆本仓库后，只需将仓库根目录软链接到本地 Agent 技能目录（无需安装额外 Python 依赖）：

```bash
# 通用 Agent Skill 目录（Antigravity / Codex / 兼容 ~/.agents/skills 的客户端均可自动发现）
mkdir -p "$HOME/.agents/skills"
ln -s "$PWD" "$HOME/.agents/skills/nwafu-db-practicum"

# 若使用的客户端仅读取 ~/.gemini/config/skills，也可按需建立软链接：
# mkdir -p "$HOME/.gemini/config/skills"
# ln -s "$PWD" "$HOME/.gemini/config/skills/nwafu-db-practicum"
```

环境依赖要求：
- **Python 3.10+**（托管浏览器 CDP 客户端与超星 CLI 均仅用标准库）
- **Chromium 内核浏览器**（Chrome / Edge / Chromium / Brave，用于可见托管浏览器登录）
- **Typst CLI**（如 `typst 0.15+`，用于编译实训报告 PDF）

## 快速开始

```bash
# 1. 启动可见托管浏览器并打开超星学习通（可用 --nwafu 直达西农机构登录页）
bash scripts/browser/launch_managed_browser.sh --nwafu

# 2. 在弹出的浏览器窗口中亲自完成登录后，同步 Cookie 并查询数据库实践课程与作业
python3 scripts/chaoxing/cli.py sync-cookies
python3 scripts/chaoxing/cli.py whoami
python3 scripts/chaoxing/cli.py courses --filter 数据库
python3 scripts/chaoxing/cli.py homeworks --course 数据库

# 3. 冒烟验证本机 Typst 编译环境（输出到临时目录，不污染仓库）
typst compile templates/typst/starter.typ /tmp/nwafu-typst-starter.pdf
```

## 安全与合规说明

- 浏览器持久化 Profile 与超星 Cookie 仅保存在 `$HOME/.nwafu-db-practicum/`（Cookie 文件权限 `0600`），且 `.gitignore` 已屏蔽常见凭证、会话文件与编译产物，**切勿将个人账号信息或 Cookie 提交至 Git 仓库**。
- 本项目不提供任何绕过验证码、登录门禁或自动化刷课/代签功能，所有平台认证与成果提交均由用户在可见浏览器中亲自完成。
- `qu-ai-wei` 规则集仅用于改善中文技术报告的可读性与准确度，不用于规避学校查重或 AIGC 管理规范。

## 致谢与上游许可

- 超星接口参考与对齐：[LIXIYAN01/chaoxing-api](https://github.com/LIXIYAN01/chaoxing-api)（MIT License）
- 简体中文去 AI 味规则集：[LifelongLazyLearner/qu-ai-wei](https://github.com/LifelongLazyLearner/qu-ai-wei) `v0.12.0`（MIT License，许可证全文见 [`references/qu-ai-wei/LICENSE`](references/qu-ai-wei/LICENSE)）
- 学术排版引擎：[Typst](https://typst.app/)
