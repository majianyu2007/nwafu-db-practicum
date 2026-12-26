# 跨平台安装、迁移与环境体检（`references/install.md`）

> **Agent-First 原则**：本技能零第三方 Python 依赖，仓库无任何硬编码本机路径。克隆到任意 macOS / Linux / Windows 机器后，执行一条安装脚本即可完成多客户端挂载与环境自检。

---

## 1. 一行安装（自动识别客户端）

### macOS / Linux（[`scripts/install.sh`](../scripts/install.sh)）

```bash
./scripts/install.sh                      # 自动检测已存在的 Harness，默认软链接（找不到时回退 agents）
./scripts/install.sh --harness all        # 同时挂载到 agents / antigravity / claude / codex
./scripts/install.sh --harness claude     # 指定单个 Harness
./scripts/install.sh --target ~/my-skills # 自定义目录（自动拼接 nwafu-db-practicum）
./scripts/install.sh --copy               # 独立复制（自动排除 .git、Cookie、Profile 等隐私/运行态文件）
./scripts/install.sh --update             # 工作区干净时先执行 git pull --ff-only，再校验安装
./scripts/install.sh --dry-run            # 仅预览操作，不改动磁盘
./scripts/install.sh --uninstall          # 卸载软链接或已校验的副本
```

### Windows PowerShell 5.1+ / 7+（[`scripts/install.ps1`](../scripts/install.ps1)）

```powershell
.\scripts\install.ps1                     # 默认创建 Directory Junction（无需管理员/开发者模式）
.\scripts\install.ps1 -Harness all        # 同时挂载到全部 4 个常见 Harness
.\scripts\install.ps1 -Harness codex -Copy
.\scripts\install.ps1 -Target D:\skills
.\scripts\install.ps1 -Update
.\scripts\install.ps1 -DryRun
.\scripts\install.ps1 -Uninstall -Harness agents
```

> 若系统策略禁止执行脚本，可临时加上 `-ExecutionPolicy Bypass`（例如 `powershell -ExecutionPolicy Bypass -File .\scripts\install.ps1`）。若目录联接（Junction）在特定磁盘/网络盘失败，脚本会自动回退到 `-Copy` 模式。

---

## 2. 支持的 Harness 路径映射

| `--harness` / `-Harness` | macOS / Linux | Windows |
|---|---|---|
| `agents`（通用默认） | `~/.agents/skills/nwafu-db-practicum` | `%USERPROFILE%\.agents\skills\nwafu-db-practicum` |
| `antigravity` | `~/.gemini/config/skills/nwafu-db-practicum` | `%USERPROFILE%\.gemini\config\skills\nwafu-db-practicum` |
| `claude` | `~/.claude/skills/nwafu-db-practicum` | `%USERPROFILE%\.claude\skills\nwafu-db-practicum` |
| `codex` | `~/.codex/skills/nwafu-db-practicum` | `%USERPROFILE%\.codex\skills\nwafu-db-practicum` |

---

## 3. 环境体检（[`scripts/doctor.py`](../scripts/doctor.py)）

安装脚本结束时会自动运行非破坏性体检，也可随时手动执行：

```bash
python3 scripts/doctor.py          # 人类可读报告（Windows 可用 python 或 py -3）
python3 scripts/doctor.py --json   # 供 Agent 读取的结构化 JSON
python3 scripts/doctor.py --no-network  # 跳过本地 127.0.0.1 CDP 探测
```

**检查项与退出码**：
- **核心项（决定退出码 `0`/`1`）**：`python`（需 `>= 3.10`，纯标准库）、`repo`（核心文件与脚本完整性、可选模块探测）。
- **可选项（仅提示，不阻断核心）**：`browser`（Chrome/Edge/Chromium/Brave 与本地 CDP 状态）、`chaoxing_cookies`（仅检查存在性、文件年龄、权限与条目数，**绝不读取或打印凭证值**）、`typst`（版本与 CJK 字体预设匹配，见 [`templates/typst/README.md`](../templates/typst/README.md)）、`python_pptx`（仅 Python PPTX 生成需要）、`installations`（4 个已知 Harness 挂载状态）。
- 输出中自动将用户主目录脱敏为 `~`，可直接粘贴排障而无用户名路径泄漏风险。

---

## 4. 跨机迁移清单（Mac ↔ 虚拟机 ↔ Windows 同学）

1. **代码走 Git**：新机器只需 `git clone` 并运行 `install.sh` / `install.ps1`；不要直接打包拷贝 `.nwafu-db-practicum/`。
2. **凭证本地隔离**：超星 Cookie 与独立浏览器 Profile 仅保存在各自机器的 `~/.nwafu-db-practicum/`，换机后按 [`browser/managed-browser.md`](browser/managed-browser.md) 在可见窗口重新登录一次即可。
3. **机房/实验环境**：数据库实装仍以 **Oracle 19c + PL/SQL Developer** 为唯一口径；`.edx` 绘图产物兼容机房 Edraw 7.0 及新版 EdrawMax。

---

## 5. 常见排障

| 现象 | 原因与处理 |
|---|---|
| `--update` / `-Update` 拒绝拉取 | 工作区存在未提交改动；先提交、暂存或恢复后再更新。 |
| Windows 输入 `python` 弹出微软商店 | 系统启用了 WindowsApps 应用执行别名；在“设置 → 应用执行别名”关闭，或使用 `py -3 scripts/doctor.py`。 |
| Windows 下无法创建软链接 | 未开开发者模式；`install.ps1` 默认使用 Directory Junction，失败时自动回退 `-Copy`。卸载 Junction 时脚本使用 `Directory.Delete($path, $false)`，**不会误删仓库本体**。 |
| Typst 报 `unknown font family` | 用 `doctor.py` 查看 `matched_presets`，编译时传入 `--input platform=windows|linux|source-han` 或安装思源/Noto CJK 字体。 |
| `chaoxing_cookies` 提示权限过宽 | macOS/Linux 执行 `chmod 600 ~/.nwafu-db-practicum/chaoxing-cookies.json`。 |
| 已有同名目录被跳过 | 为避免误覆盖，安装脚本拒绝静默删除非本技能目录；确认可删除后再手动清理或改用 `--target`。 |
