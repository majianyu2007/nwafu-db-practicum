# 跨平台安装、迁移与环境体检

## 1. 一行安装

### macOS / Linux（[`scripts/install.sh`](../scripts/install.sh)）

```bash
./scripts/install.sh                       # 自动检测已安装 Harness，默认软链接（回退 agents）
./scripts/install.sh --harness all         # 挂载到 agents / antigravity / claude / codex
./scripts/install.sh --harness claude      # 指定单个 Harness
./scripts/install.sh --target ~/my-skills  # 自定义目录（自动拼接 nwafu-db-practicum）
./scripts/install.sh --copy                # 独立复制（排除 .git、Cookie、Profile）
./scripts/install.sh --update              # 工作区干净时 git pull --ff-only 后校验
./scripts/install.sh --dry-run             # 仅预览
./scripts/install.sh --uninstall           # 卸载
```

### Windows PowerShell 5.1+ / 7+（[`scripts/install.ps1`](../scripts/install.ps1)）

```powershell
.\scripts\install.ps1                      # 默认 Directory Junction（失败自动回退 -Copy）
.\scripts\install.ps1 -Harness all
.\scripts\install.ps1 -Harness codex -Copy
.\scripts\install.ps1 -Target D:\skills
.\scripts\install.ps1 -Update
.\scripts\install.ps1 -DryRun
.\scripts\install.ps1 -Uninstall -Harness agents
```

策略限制时可临时加 `-ExecutionPolicy Bypass`（`powershell -ExecutionPolicy Bypass -File .\scripts\install.ps1`）。

## 2. Harness 路径映射

| `--harness` / `-Harness` | macOS / Linux | Windows |
|---|---|---|
| `agents`（默认） | `~/.agents/skills/nwafu-db-practicum` | `%USERPROFILE%\.agents\skills\nwafu-db-practicum` |
| `antigravity` | `~/.gemini/config/skills/nwafu-db-practicum` | `%USERPROFILE%\.gemini\config\skills\nwafu-db-practicum` |
| `claude` | `~/.claude/skills/nwafu-db-practicum` | `%USERPROFILE%\.claude\skills\nwafu-db-practicum` |
| `codex` | `~/.codex/skills/nwafu-db-practicum` | `%USERPROFILE%\.codex\skills\nwafu-db-practicum` |

## 3. 环境体检（[`scripts/doctor.py`](../scripts/doctor.py)）

```bash
python3 scripts/doctor.py               # Windows 可用 python 或 py -3
python3 scripts/doctor.py --json
python3 scripts/doctor.py --no-network  # 跳过本地 CDP 探测
```

- **核心项（决定退出码 `0`/`1`）**：`python`（`>= 3.10`）、`repo`（关键文件与脚本完整性）。
- **可选项（仅提示）**：`browser`、`chaoxing_cookies`（仅查存在性、年龄、权限与条目数，不读凭证值）、`typst`（版本与 CJK 字体预设）、`python_pptx`、`installations`。
- 输出自动将用户主目录脱敏为 `~`。

## 4. 跨机迁移

1. 新机仅 `git clone` 后跑 `install.sh` / `install.ps1`，勿拷贝 `~/.nwafu-db-practicum/`。
2. 换机后按 [`browser/managed-browser.md`](browser/managed-browser.md) 重新登录一次超星。
3. 实装环境仍为 **Oracle 19c + PL/SQL Developer**；`.edx` 兼容 Edraw 7.0 与 8–14。

## 5. 常见排障

| 现象 | 处理 |
|---|---|
| `--update` / `-Update` 拒绝拉取 | 存在未提交改动；先提交/暂存/恢复。 |
| Windows `python` 弹出微软商店 | 关闭“设置 → 应用执行别名”，或改用 `py -3`。 |
| Windows 无法建软链接 | 默认用 Junction（失败回退 `-Copy`）；卸载 Junction 用 `Directory.Delete($path, $false)`，不删仓库本体。 |
| Typst 报 `unknown font family` | 用 `doctor.py` 查看 `matched_presets`，传 `--input platform=windows\|linux\|source-han` 或装思源/Noto CJK。 |
| `chaoxing_cookies` 权限过宽 | macOS/Linux 执行 `chmod 600 ~/.nwafu-db-practicum/chaoxing-cookies.json`。 |
| 已有同名非本技能目录 | 脚本自动跳过；确认后手动清理或改用 `--target`。 |
