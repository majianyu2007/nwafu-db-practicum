# `scripts/chaoxing/` — 超星学习通零依赖只读 CLI 速查

> **Agent 执行协议**：纯 **Python 3.10+ 标准库**（无需安装第三方包），完成 NWAFU 真实会话校准。所有通用参数（`--json`、`--out`、`--cookies`、`--delay`）可置于子命令前或后。用户无需手动运行这些命令——由 Agent 自动调用并仅汇报整理后的结果。
> 如需在可见托管浏览器中打开课程模块或与 **AI 助教 / AI 陪练**进行半自动预填/全自动（须显式风险确认）交互，请调用 [`../browser/chaoxing_copilot.py`](../../references/browser/managed-browser.md)（跨平台启动器：`scripts/browser/launch_managed_browser.py`）。

## 模块结构

| 文件 | 职责 |
|---|---|
| `cdp_cookies.py` | 纯标准库本地 CDP WebSocket 客户端与 Cookie 存取（读 `$HOME/.nwafu-db-practicum/browser-state.json`，以 `0600` 权限存至 `$HOME/.nwafu-db-practicum/chaoxing-cookies.json`；支持 Netscape / `Cookie:` 头 / stdin 导入） |
| `client.py` | `ChaoxingClient`：账号核验、多班级课程消歧、动态令牌提取、须知、章节任务点、资料/子目录遍历与 UTF-8 安全下载、作业列表/详情（兼容客观题与主观 SQL 题）、考试、`mobilelearn` 活动/签到/AI 实践、`task.chaoxing.com` 动态任务引擎（分组/闯关/达标标准）、`situationalDialogue` AI 实践元信息、AI 助教工作台 |
| `cli.py` | 命令行入口（备选 `login` 优先 `pycryptodome`，缺失自动回退系统 `openssl` CLI） |

## 命令速查（严格只读）

```bash
# 1. 同步托管浏览器登录态并校验（过期时先运行 launch_managed_browser.py --nwafu 请用户登录）
python3 scripts/chaoxing/cli.py sync-cookies
python3 scripts/chaoxing/cli.py whoami

# 2. 查课程（返回 courseId、classId、班级名与教师；同课号多班级时用 classId 或班级名指定 --course）
python3 scripts/chaoxing/cli.py courses --filter 数据库

# 3. 查须知/考核、章节任务点、课程资料（--folder 进入子目录）
python3 scripts/chaoxing/cli.py notices --course <classId或班级名>
python3 scripts/chaoxing/cli.py chapters --course <classId或班级名>
python3 scripts/chaoxing/cli.py materials --course <classId或班级名> [--folder <dataId>]

# 4. 查作业（--todo-only 仅未交）、作业详情（--save-html 排障）、考试
python3 scripts/chaoxing/cli.py homeworks --course <classId或班级名> [--todo-only]
python3 scripts/chaoxing/cli.py homework-detail --course <classId或班级名> --work <作业名或workId> --json --out /tmp/task.json
python3 scripts/chaoxing/cli.py exams --course <classId或班级名>

# 5. 查任务引擎（task.chaoxing.com 动态分组/闯关进度）、考勤签到、AI 实践活动与 AI 助教工作台
python3 scripts/chaoxing/cli.py tasks --course <classId或班级名> [--json]
python3 scripts/chaoxing/cli.py ai-practice-info --url "<situationalDialogue_url>" [--json]
python3 scripts/chaoxing/cli.py activities --course <classId或班级名> --type sign
python3 scripts/chaoxing/cli.py activities --course <classId或班级名> --type ai
python3 scripts/chaoxing/cli.py ai-workbench --course <classId或班级名>

# 6. 纯 HTTP（无需 CDP）AI 实践情景对话 & 未提交作业暂存（均设显式风险门禁，缺旗标退出码 2）
python3 scripts/chaoxing/cli.py dialogue-init --url "<situationalDialogue_url>" --ack-risk --json
python3 scripts/chaoxing/cli.py dialogue-send --url "<situationalDialogue_url>" --record-uuid "<uuid>" --text "<单轮发言>" --ack-risk --json
python3 scripts/chaoxing/cli.py dialogue-submit --url "<situationalDialogue_url>" --record-uuid "<uuid>" --confirm-submit --ack-risk --json
python3 scripts/chaoxing/cli.py dowork-inspect --url "<dowork_url>" [--json]
python3 scripts/chaoxing/cli.py dowork-upload --url "<dowork_url>" --file ./out/dfd.edx --ack-risk --json
python3 scripts/chaoxing/cli.py dowork-save-draft --url "<dowork_url>" --qid <qid> --text "<说明>" --file ./out/dfd.edx --file ./out/dd_tables.xlsx --ack-risk --json  # 仅存草稿，绝不最终提交

# 6. 下载资料或作业附件（自动修复中文文件名 UTF-8 编码）
python3 scripts/chaoxing/cli.py download --objectid <objectId> --dir /tmp/materials
python3 scripts/chaoxing/cli.py download --url "<download_url>" --dir /tmp/materials

# 7. 手动导入 Cookie（备用）
python3 scripts/chaoxing/cli.py import-cookies --from-file <path|-> [--format netscape]
python3 scripts/chaoxing/cli.py import-cookies --cookie-header "_uid=<uid>; vc3=<vc3>; JSESSIONID=<sid>"
```

详细 HTTP 接口规范、AI 工作台实测结构与双模式 Co-Pilot 分工见 [`../../references/chaoxing-api/README.md`](../../references/chaoxing-api/README.md) 与 [`../../references/browser/managed-browser.md`](../../references/browser/managed-browser.md)。
