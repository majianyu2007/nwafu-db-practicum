# 可见托管浏览器、CDP 控制与双模式 Co-Pilot（`references/browser/`）

> **Agent 执行协议**：当需要用户登录超星学习通、查看带前端签名的统计图表（`stat2-ans`）、打开具体课程模块，或与超星 **AI 助教 / AI 陪练**交互时，由 **Agent 主动启动或复用可见桌面 Chromium 窗口**，零第三方 Python 依赖（纯 Python 3.10+ 标准库）；严禁绕过登录表单、二维码、西农 SSO 或任何 CAPTCHA。

---

## 1. 默认配置与入口 URL

| 组件 | 默认值 | 说明 |
|---|---|---|
| 浏览器二进制 | 自动探测 Chrome / Edge / Chromium / Brave（macOS / Linux / Windows；可用 `--browser` 或 `MANAGED_BROWSER_BIN` 覆盖） | 始终启动**可见桌面窗口**（绝不 headless） |
| 独立 Profile | `$HOME/.nwafu-db-practicum/chrome-profile`（Windows：`%USERPROFILE%\.nwafu-db-practicum\chrome-profile`） | 持久化超星 Cookie，满足 **Chrome 136+** 远程调试要求 |
| 本地 CDP 地址 | `http://127.0.0.1:9222`（占用自动顺延 `9222..9239`） | 严格绑定 `127.0.0.1`，拒绝非本地 WebSocket 主机 |
| 运行态文件 | `$HOME/.nwafu-db-practicum/browser-state.json` | 供 `cdp_client.py`、`chaoxing_copilot.py`、`scripts/chaoxing/` 自动读取 |

- **西农机构登录（`--nwafu`，`fid=2298`）**：`https://passport2.chaoxing.com/login?fid=2298&newversion=true&refer=https%3A%2F%2Fi.chaoxing.com`
- **超星通用入口**：`https://i.chaoxing.com` ｜ **西农门户**：`https://nwsuaf.fanya.chaoxing.com/portal`

---

## 2. 跨平台启动与 CDP 控制

### 2.1 启动 / 复用托管浏览器（优先使用跨平台 Python 版）

```bash
# 跨平台（macOS / Windows / Linux，纯标准库，支持 --status / --json / --open-tab）
python3 scripts/browser/launch_managed_browser.py --nwafu
python3 scripts/browser/launch_managed_browser.py --status --json

# 等效 Shell 入口（macOS / Linux）
bash scripts/browser/launch_managed_browser.sh --nwafu
```

- macOS 经 `open -na <App.app> --args ...` 脱离当前 shell，Windows 经 `DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP`（尝试 `CREATE_BREAKAWAY_FROM_JOB`），Linux 经 `start_new_session=True`；同 `--profile` 已运行且 CDP 可达时幂等复用。

### 2.2 通用 CDP 读写（`scripts/browser/cdp_client.py`）

```bash
python3 scripts/browser/cdp_client.py status --json
python3 scripts/browser/cdp_client.py tabs --json
python3 scripts/browser/cdp_client.py open "<url>"          # 优先 Target.createTarget，保留完整 query 参数
python3 scripts/browser/cdp_client.py navigate "<url>" --match chaoxing
python3 scripts/browser/cdp_client.py text --match chaoxing
python3 scripts/browser/cdp_client.py cookies --domain chaoxing.com --format json
python3 scripts/browser/cdp_client.py screenshot /tmp/chaoxing-tab.png --match chaoxing
python3 scripts/browser/cdp_client.py stop
```

---

## 3. 超星双模式 Co-Pilot（`scripts/browser/chaoxing_copilot.py`）

### 3.1 半自动模式（默认安全推荐）

1. `ai-prefill` 仅将提示词写入真实输入框（兼容 React/Vue `textarea`、`contenteditable` 与 **UEditor `UE.getEditor('midTextarea')`**），**绝不自动点击发送**，方便用户目视确认后亲自点击发送。
2. 发送后由 Agent 用 `ai-wait-reply` / `ai-read` 抓取完整回复，结合本地官方文档校对后再起草下一轮提示词。

```bash
python3 scripts/browser/chaoxing_copilot.py open-module --course <classId或班级名> --tab homeworks|chapters|materials|ai|ai-practice|ai-search|ai-read|ai-writing|discussions|exams|activities
python3 scripts/browser/chaoxing_copilot.py ai-open --course <classId或班级名> --surface practice --new-tab
python3 scripts/browser/chaoxing_copilot.py ai-inspect --match aiPracticeAssistant
python3 scripts/browser/chaoxing_copilot.py ai-prefill --match aiPracticeAssistant --text "<提示词>"
python3 scripts/browser/chaoxing_copilot.py ai-wait-reply --match aiPracticeAssistant --timeout 90 --json
python3 scripts/browser/chaoxing_copilot.py ai-read --match aiPracticeAssistant --json
```

### 3.2 全自动模式（显式风控开关，默认拒绝执行）

`ai-send` **必须同时传入 `--auto-send` 与 `--ack-risk`**，否则以退出码 `2` 拒绝执行；每次发送前向 `stderr` 打印风险提示（误发风险 / 配额消耗 / 不可撤回 / 风控提醒）：

```bash
python3 scripts/browser/chaoxing_copilot.py ai-send \
  --match aiPracticeAssistant --text "<提示词>" \
  --auto-send --ack-risk --wait-reply --timeout 90
```

> **安全红线**：严禁对**考试、测验、作业最终提交、考勤签到**提供任何无人值守自动提交能力；所有非 AI 对话的写入操作一律停在用户目视确认之前。

### 3.3 未提交作业暂存（`mooc2/work/dowork`）与 AI 实践（`situationalDialogue`）

```bash
# 1. 未提交作业页（半自动预填 + 附件上传 + 门控仅存草稿；绝不自动点「提交」）
python3 scripts/browser/chaoxing_copilot.py work-inspect --match dowork
python3 scripts/browser/chaoxing_copilot.py work-prefill --match dowork --qid <qid> --text "<说明文字>"
python3 scripts/browser/chaoxing_copilot.py work-attach --match dowork --qid <qid> --file ./out/dfd.edx
python3 scripts/browser/chaoxing_copilot.py work-attach --match dowork --qid <qid> --file ./out/dd_tables.xlsx
python3 scripts/browser/chaoxing_copilot.py work-save-draft --match dowork --ack-risk   # 仅调用 saveWork() 存草稿

# 2. AI 实践情景对话（situationalDialogue；CDP Input.insertText 兼容 notAllowPaste=1，绝不自动点「结束对话」）
python3 scripts/browser/chaoxing_copilot.py dialogue-info --match situationalDialogue
python3 scripts/browser/chaoxing_copilot.py dialogue-prefill --match situationalDialogue --text "<单轮发言>"
python3 scripts/browser/chaoxing_copilot.py dialogue-read --match situationalDialogue --json
python3 scripts/browser/chaoxing_copilot.py dialogue-wait-reply --match situationalDialogue --timeout 90 --json
python3 scripts/browser/chaoxing_copilot.py dialogue-send --match situationalDialogue --text "<单轮发言>" --auto-send --ack-risk --wait-reply
```

- `work-save-draft` 缺 `--ack-risk` 以退出码 `2` 拒绝；`dialogue-send` 缺 `--auto-send` 或 `--ack-risk` 以退出码 `2` 拒绝。
- `work-attach` 从当前托管浏览器会话读取实时 Cookie 与 `#uploadEnc`/`#uploadTimeStamp`/`#userId` 令牌直传附件（支持最大 500MB，禁止 `.html`/`.gif`），避免大图/大文件经 CDP base64 膨胀；上传后仅插入编辑器并停在保存/提交之前。

---

## 4. 三层降级与无浏览器兼容协议

同学环境未安装 Chrome/Chromium 或无法打开 CDP 端口时，按以下三层自动降级（核心实训功能不受影响）：

| 层级 | 适用环境 | 可用能力与切换方式 |
|---|---|---|
| **Tier 1（默认）** | 本机有 Chrome / **Microsoft Edge（Windows 10/11 自带）** / Chromium / Brave | `python3 scripts/browser/launch_managed_browser.py --nwafu` 零依赖（无需 Playwright/pip）拉起可见窗口并启用本地 CDP；支持 `sync-cookies` 与 `chaoxing_copilot.py` 双模式控制 |
| **Tier 2（无 Chromium / SSH / Safari / Firefox / CDP 被阻断）** | 无法启动 Chromium CDP | **只读超星查询**：改用 `python3 scripts/chaoxing/cli.py import-cookies --cookie-header "..."`（从任意浏览器 DevTools 复制 `Cookie:`）、`--from-file cookies.txt --format netscape` 或 `login`（非 SSO）。<br>**AI 助教 / AI 陪练**：退化为**文本接力模式（Clipboard Relay）**——Agent 基于 `scripts/kb/search_kb.py` 起草单轮提示词 → 用户粘贴到超星 App/浏览器发送并把回复贴回 → Agent 核对权威资料后再起草下一轮 |
| **Tier 3（纯离线）** | 无网络或完全不用浏览器 | `search_kb.py`、Edraw TFD/DFD/E-R（`.edx`/`.svg`）、QA 校验、SSOT 表格渲染、Oracle 19c 校验与 UTF-8/GBK 打包、`qu-ai-wei`、Typst、零依赖 `.pptx` 构建器及 `practicum.py` **100% 离线运行** |

---

## 5. 协作闭环与排障

1. **Cookie 同步**：拉起浏览器并请用户手动登录 → `cdp_client.py tabs` 确认已离开 `passport2.chaoxing.com/login` → 运行 `python3 scripts/chaoxing/cli.py sync-cookies`（详见 [`../chaoxing-api/README.md`](../chaoxing-api/README.md)）。
2. **Chrome 136+ 端口不开放**：务必使用专用 `--profile`（通过 `launch_managed_browser.py` 启动）。
3. **直连排查**：`curl -s http://127.0.0.1:9222/json/version` 与 `/json/list`；端口冲突时自动顺延 `9222..9239` 并写回 `browser-state.json`。
