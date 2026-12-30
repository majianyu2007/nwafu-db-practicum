# 可见托管浏览器、CDP 控制与双模式 Co-Pilot

用于登录超星、查看签名页（`stat2-ans`）或与 **AI 助教 / AI 陪练**交互。始终启动可见桌面窗口；严禁绕过登录表单、二维码、西农 SSO 或 CAPTCHA。

## 1. 默认配置与入口

| 组件 | 默认值 | 说明 |
|---|---|---|
| 浏览器 | 自动探测 Chrome / Edge / Chromium / Brave（可用 `--browser` 或 `MANAGED_BROWSER_BIN` 覆盖） | 仅可见桌面窗口（非 headless） |
| Profile | `$HOME/.nwafu-db-practicum/chrome-profile`（Windows：`%USERPROFILE%\.nwafu-db-practicum\chrome-profile`） | Chrome 136+ 远程调试要求独立目录 |
| CDP 地址 | `http://127.0.0.1:9222`（冲突自动顺延 `9222..9239`） | 仅绑定 `127.0.0.1` |
| 状态文件 | `$HOME/.nwafu-db-practicum/browser-state.json` | 供 `cdp_client.py`、`chaoxing_copilot.py`、`scripts/chaoxing/` 读取 |

- 西农登录（`--nwafu`，`fid=2298`）：`https://passport2.chaoxing.com/login?fid=2298&newversion=true&refer=https%3A%2F%2Fi.chaoxing.com`
- 通用入口：`https://i.chaoxing.com` ｜ 西农门户：`https://nwsuaf.fanya.chaoxing.com/portal`

## 2. 启动与 CDP 读写

```bash
# 启动 / 复用托管浏览器（macOS / Windows / Linux；等效 Shell：bash scripts/browser/launch_managed_browser.sh --nwafu）
python3 scripts/browser/launch_managed_browser.py --nwafu
python3 scripts/browser/launch_managed_browser.py --status --json

# 通用 CDP 控制
python3 scripts/browser/cdp_client.py status --json
python3 scripts/browser/cdp_client.py tabs --json
python3 scripts/browser/cdp_client.py open "<url>"
python3 scripts/browser/cdp_client.py navigate "<url>" --match chaoxing
python3 scripts/browser/cdp_client.py text --match chaoxing
python3 scripts/browser/cdp_client.py cookies --domain chaoxing.com --format json
python3 scripts/browser/cdp_client.py screenshot /tmp/chaoxing-tab.png --match chaoxing
python3 scripts/browser/cdp_client.py stop
```

## 3. 双模式 Co-Pilot（`scripts/browser/chaoxing_copilot.py`）

### 3.1 半自动模式（默认）
`ai-prefill` 仅写入输入框（兼容 React/Vue `textarea`、`contenteditable` 与 UEditor `midTextarea`），**不点击发送**；用户确认发送后用 `ai-wait-reply` / `ai-read` 读取回复。

```bash
python3 scripts/browser/chaoxing_copilot.py open-module --course <classId或班级名> --tab tasks|homeworks|chapters|materials|ai|ai-practice|ai-search|ai-read|ai-writing|discussions|exams|activities
python3 scripts/browser/chaoxing_copilot.py ai-open --course <classId或班级名> --surface practice --new-tab
python3 scripts/browser/chaoxing_copilot.py ai-inspect --match aiPracticeAssistant
python3 scripts/browser/chaoxing_copilot.py ai-prefill --match aiPracticeAssistant --text "<提示词>" --confirm-draft
python3 scripts/browser/chaoxing_copilot.py ai-wait-reply --match aiPracticeAssistant --timeout 90 --json
python3 scripts/browser/chaoxing_copilot.py ai-read --match aiPracticeAssistant --json
```

> **⚠️ 两个 AI 入口严禁混淆（且计分任务优先走纯 HTTP CLI，不必启浏览器）**：
> - **计分 4% `situationalDialogue`（任务引擎）**：登录态有效时，**直接跑纯 HTTP CLI**（`python3 scripts/chaoxing/cli.py ai-practice-info --course <课> [--plan <名>]` 经 `task.chaoxing.com/userStudyPlan/getToStudyUrl` 直取直链，再 `dialogue-init`/`dialogue-send --strict-style`），**不要先启浏览器或用 CDP 扒任务页**。仅在直链解析失败时降级用 `open-module --tab tasks` 打开任务页手动点进复制 URL。
> - **`open-module --tab ai-practice` / `ai-open --surface practice` → `aiPracticeAssistant`（非计分）**：AI助教工作台里的自由陪练工具，**不计入 AI 实践成绩**。
>
> **硬性熔断规则**：调用 `ai-practice-info` 拿不到直链，或任意入口连续失败 **2 次**，必须**立刻停手**请求用户在浏览器打开任务页并提供 `situationalDialogue` URL。**严禁猜 UUID、严禁 CDP 注入 Cookie、严禁抓前端 JS 逆向！**

### 3.2 四级授权模型（浏览器与 HTTP CLI 双端一致）
- **`READ`**：只读查询与检查（免风险参数）；
- **`DRAFT`**：`ai-prefill`、`dialogue-prefill`、`work-prefill`、`work-attach`、`work-save-draft` 及 HTTP CLI `dowork-upload`/`dowork-save-draft` 统一须传 **`--confirm-draft`**（缺省退出码 `2`，声明仅暂存不发送/不提交）；
- **`SEND`**：`ai-send` 与 **`dialogue-send`** 双端统一须同时传 `--auto-send --ack-risk`（缺一退出码 `2`）；
- **`SUBMIT`**：`dialogue-submit` 须同时传 `--confirm-submit --ack-risk`（仅人工确认后触发）。

```bash
python3 scripts/browser/chaoxing_copilot.py ai-send \
  --match aiPracticeAssistant --text "<提示词>" \
  --auto-send --ack-risk --wait-reply --timeout 90
```

**脱敏与红线**：输出、JSON 与异常日志统一脱敏（绝不打印裸 `UID`、`cpi`、姓名、学校或 Cookie 值）。严禁对考试、测验、作业最终提交或考勤签到提供无人值守自动提交。

### 3.3 作业暂存与 AI 实践情景对话

```bash
# 未提交作业（全部 DRAFT 写入/暂存操作须传 --confirm-draft，仅存草稿不提交）
python3 scripts/browser/chaoxing_copilot.py work-inspect --match dowork
python3 scripts/browser/chaoxing_copilot.py work-prefill --match dowork --qid <qid> --text "<说明文字>" --confirm-draft
python3 scripts/browser/chaoxing_copilot.py work-attach --match dowork --qid <qid> --file ./out/dfd.edx --confirm-draft
python3 scripts/browser/chaoxing_copilot.py work-save-draft --match dowork --confirm-draft

# 情景对话（CDP Input.insertText 兼容 notAllowPaste=1；dialogue-prefill 须 --confirm-draft；dialogue-send 缺 --auto-send/--ack-risk 退出码 2；不点「结束对话」）
python3 scripts/browser/chaoxing_copilot.py dialogue-info --match situationalDialogue
python3 scripts/browser/chaoxing_copilot.py dialogue-prefill --match situationalDialogue --text "<单轮发言>" --confirm-draft
python3 scripts/browser/chaoxing_copilot.py dialogue-read --match situationalDialogue --json
python3 scripts/browser/chaoxing_copilot.py dialogue-wait-reply --match situationalDialogue --timeout 90 --json
python3 scripts/browser/chaoxing_copilot.py dialogue-send --match situationalDialogue --text "<单轮发言>" --auto-send --ack-risk --wait-reply
```

`dialogue-prefill` 先经 `execCommand('delete')`（回退原生 setter）清空输入，再调用 CDP `Input.insertText` 写入，兼容 `notAllowPaste=1` 与多行换行并触发 Vue 校验启用 `button.send-button`；启动页展示的“已练习/剩余练习次数”对应 `scoreCount`/`remainScoreCount`，`dialogue-info` 同时输出 `started_quota`（`answerCount`/`remainAnswerCount`）与 `active_record_uuid`。

发往 AI 陪练/情景对话的消息须遵循[超星 AI 对话学生口吻规范](../qu-ai-wei/db-practicum-adaptation.md#5-超星-ai-对话学生口吻规范)（「一答一问一举例」两拍推进、纯文本零 Markdown、推荐 60–260 字、超 320 字告警）；`ai-prefill`/`ai-send`/`dialogue-prefill`/`dialogue-send` 均支持 `--phase opening|middle|closing`（默认 `middle`）、`--strip-markdown` 与 `--strict-style`（退出码 `2`），并默认输出 `STYLE_WARN`/`STYLE_HINT`（JSON 含 `style_warnings` 与 `style_check`）。发送前可用 `python3 scripts/chaoxing/cli.py dialogue-check-style --text "<草稿>" --phase middle --strict-style --json` 离线自检。

`work-attach` 读取实时 Cookie 与 `#uploadEnc`/`#uploadTimeStamp`/`#userId` 直传（上限 500MB，禁止 `.html`/`.gif`），仅插入编辑器并停在保存/提交前。

## 4. 三层降级协议

| 层级 | 适用环境 | 切换方式 |
|---|---|---|
| Tier 1（默认） | Chrome / Edge / Chromium / Brave | `launch_managed_browser.py --nwafu` + `sync-cookies` / `chaoxing_copilot.py` |
| Tier 2 | 无 Chromium / SSH / Safari / Firefox / CDP 受阻 | 查询改走 `cli.py import-cookies --cookie-file <path>` 或 `--cookie-stdin`（避免把 Cookie 暴露在 shell 历史或进程参数中；非 SSO 可用 `login`）；AI 陪练走**文本接力**（起草 → 用户发送并贴回回复） |
| Tier 3 | 全离线 | `search_kb.py`、Edraw、QA、SSOT 渲染、Oracle 校验/打包、`qu-ai-wei`、Typst、`.pptx` 构建器及 `practicum.py` 均可离线运行 |

## 5. 排障

1. 登录态同步：确认标签页已离开 `passport2.chaoxing.com/login` 后跑 `python3 scripts/chaoxing/cli.py sync-cookies`（[`../chaoxing-api/README.md`](../chaoxing-api/README.md)）。
2. Chrome 136+ 端口未开放：必须通过 `launch_managed_browser.py` 使用独立 `--profile`。
3. 探测端口：`curl -s http://127.0.0.1:9222/json/version` 与 `/json/list`；实际端口记录于 `browser-state.json`。
