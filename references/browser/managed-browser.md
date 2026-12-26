# 可见托管浏览器与 CDP 控制协议（`references/browser/`）

> **Agent 执行协议**：当需要用户登录超星学习通、查看带前端签名的统计图表（`stat2-ans`）或让用户亲自提交作业/签到时，由 **Agent 主动启动或复用可见桌面 Chromium 窗口**，零第三方 Python 依赖；严禁要求用户手动拼接启动参数，也严禁绕过登录表单、二维码、短信验证码、西农 SSO 或任何 CAPTCHA。

---

## 1. 默认配置与入口 URL

| 组件 | 默认值 | 说明 |
|---|---|---|
| 浏览器二进制 | 自动探测 Chromium 系（macOS `.app`、Linux `PATH`、Windows Chrome/Edge；可用 `--browser` 或 `MANAGED_BROWSER_BIN` 覆盖） | 始终启动**可见桌面窗口**（绝不 headless） |
| 独立 Profile | `$HOME/.nwafu-db-practicum/chrome-profile` | 持久化超星 Cookie，隔离用户默认 Chrome Profile；同时满足 **Chrome 136+** 远程调试硬性要求 |
| 本地 CDP 地址 | `http://127.0.0.1:9222`（占用时自动顺延 `9222..9239`） | 严格绑定 `127.0.0.1`，`cdp_client.py` 拒绝非本地 WebSocket 主机 |
| 运行态文件 | `$HOME/.nwafu-db-practicum/browser-state.json` | 记录端口、WebSocket URL、Profile 路径与 PID，供 `cdp_client.py` 与 `scripts/chaoxing/` 自动读取 |

- **超星通用入口（默认）**：`https://i.chaoxing.com`（未登录时自动跳转 `https://passport2.chaoxing.com/login?fid=&newversion=true&refer=https%3A%2F%2Fi.chaoxing.com`，支持 App 扫码、手机号密码与单位账号）。
- **西农机构登录（`--nwafu`，`fid=2298`）**：`https://passport2.chaoxing.com/login?fid=2298&newversion=true&refer=https%3A%2F%2Fi.chaoxing.com`。
- **西农超星门户**：`https://nwsuaf.fanya.chaoxing.com/portal`。

---

## 2. Agent 调用命令

### 2.1 启动或复用托管浏览器（`scripts/browser/launch_managed_browser.sh`）

```bash
# 西农机构登录（NWAFU 推荐默认）
bash scripts/browser/launch_managed_browser.sh --nwafu

# 超星通用入口 / 指定 URL 或追加新标签页 / 自定义端口与 Profile
bash scripts/browser/launch_managed_browser.sh
bash scripts/browser/launch_managed_browser.sh --url "https://i.chaoxing.com" --open-tab
bash scripts/browser/launch_managed_browser.sh --port 9223 --profile "$HOME/.nwafu-db-practicum/chrome-profile"
```

- **生命周期特性**：macOS 通过 `open -na <App.app> --args ...`（LaunchServices）脱离当前 shell 进程组，窗口跨对话持久化；Linux/Windows 通过 `start_new_session` / `DETACHED_PROCESS` 脱离。同 `--profile` 已运行且 CDP 可达时自动复用，不重复拉起冲突进程。

### 2.2 通过 CDP 检查与控制（`scripts/browser/cdp_client.py`）

纯 Python 3.10+ 标准库（已验证 3.12+，无需 `playwright` 或 `websockets`），自动读取 `browser-state.json`：

```bash
python3 scripts/browser/cdp_client.py status                                          # 检查状态与标签页
python3 scripts/browser/cdp_client.py tabs --json                                     # 列出标签页（确认登录跳转）
python3 scripts/browser/cdp_client.py open "https://i.chaoxing.com"                   # 新开标签页
python3 scripts/browser/cdp_client.py navigate "https://i.chaoxing.com" --match chaoxing
python3 scripts/browser/cdp_client.py text --match chaoxing                           # 读取页面可见正文
python3 scripts/browser/cdp_client.py eval "document.title" --match chaoxing          # 只读 JS 评估
python3 scripts/browser/cdp_client.py cookies --domain chaoxing.com --format json     # 导出 Cookie（含 HttpOnly）
python3 scripts/browser/cdp_client.py cookies --domain chaoxing.com --format header   # 导出 Cookie 请求头
python3 scripts/browser/cdp_client.py screenshot /tmp/chaoxing-tab.png --match chaoxing
python3 scripts/browser/cdp_client.py stop                                            # 优雅关闭托管实例
```

---

## 3. 与 `scripts/chaoxing/` 协作与排障

1. **登录交接闭环**：拉起浏览器并请用户在可见窗口登录 → Agent 用 `cdp_client.py tabs` 确认 URL 已从 `passport2.chaoxing.com/login` 跳至 `i.chaoxing.com` 或 `mooc*.chaoxing.com` → 直接运行 `python3 scripts/chaoxing/cli.py sync-cookies`（或管道 `cdp_client.py cookies --domain chaoxing.com --format json | python3 scripts/chaoxing/cli.py import-cookies --from-file -`），详见 [`../chaoxing-api/README.md`](../chaoxing-api/README.md)。
2. **Chrome 136+ CDP 端口不开放**：Chrome 136+ 仅在 `--user-data-dir` 指向非默认目录时开启 `--remote-debugging-port`，务必通过 `launch_managed_browser.sh` 启动。
3. **端口占用与直连核验**：9222 被占用时脚本自动顺延至 `9222..9239` 并更新 `browser-state.json`；可用 `curl -s http://127.0.0.1:9222/json/version` 与 `curl -s http://127.0.0.1:9222/json/list` 排障。
