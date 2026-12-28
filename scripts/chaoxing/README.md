# `scripts/chaoxing/` — 超星学习通 CLI 速查

通用参数（`--json`、`--out`、`--cookies`、`--delay`）可置于子命令前或后。托管浏览器与 AI 交互见 [`../../references/browser/managed-browser.md`](../../references/browser/managed-browser.md)，接口规范见 [`../../references/chaoxing-api/README.md`](../../references/chaoxing-api/README.md)。

## 模块

| 文件 | 职责 |
|---|---|
| `cdp_cookies.py` | 本地 CDP WebSocket 客户端与 Cookie 存取（读 `$HOME/.nwafu-db-practicum/browser-state.json`，`0600` 存 `chaoxing-cookies.json`；支持 Netscape / `Cookie:` 头 / stdin） |
| `client.py` | `ChaoxingClient`：课程消歧、令牌提取、须知、章节、资料/下载、作业、考试、活动/签到、`task.chaoxing.com` 任务引擎、`situationalDialogue` 信息、AI 工作台 |
| `dialogue_style.py` | 统一学生自然对话风格检查器（`check_student_chat_style`、`strip_markdown_for_chat`），供 HTTP CLI 与浏览器副驾复用 |
| `cli.py` | CLI 入口（`login` 优先 `pycryptodome`，回退系统 `openssl`） |

## 命令速查

```bash
# 1. 同步托管浏览器登录态并校验（失效时先运行 launch_managed_browser.py --nwafu）
python3 scripts/chaoxing/cli.py sync-cookies
python3 scripts/chaoxing/cli.py whoami

# 2. 查课程（同课号多班级时用 classId 或班级名指定 --course）
python3 scripts/chaoxing/cli.py courses --filter 数据库

# 3. 须知、章节、资料（--folder 进入子目录）
python3 scripts/chaoxing/cli.py notices --course <classId或班级名>
python3 scripts/chaoxing/cli.py chapters --course <classId或班级名>
python3 scripts/chaoxing/cli.py materials --course <classId或班级名> [--folder <dataId>]

# 4. 作业（--todo-only 仅未交）、详情（--save-html 排障）、考试
python3 scripts/chaoxing/cli.py homeworks --course <classId或班级名> [--todo-only]
python3 scripts/chaoxing/cli.py homework-detail --course <classId或班级名> --work <作业名或workId> --json --out /tmp/task.json
python3 scripts/chaoxing/cli.py exams --course <classId或班级名>

# 5. 任务引擎、签到、AI 实践活动与工作台
#   区分：open-module --tab tasks 打开任务引擎(含计分 4% situationalDialogue)
#         open-module --tab ai-practice 打开非计分 AI 助教陪练(aiPracticeAssistant)
python3 scripts/browser/chaoxing_copilot.py open-module --course <classId或班级名> --tab tasks
python3 scripts/chaoxing/cli.py tasks --course <classId或班级名> [--json]
python3 scripts/chaoxing/cli.py ai-practice-info --url "<situationalDialogue_url>" [--json]
python3 scripts/chaoxing/cli.py activities --course <classId或班级名> --type sign
python3 scripts/chaoxing/cli.py activities --course <classId或班级名> --type ai
python3 scripts/chaoxing/cli.py ai-workbench --course <classId或班级名>
#   硬性熔断规则：未开始任务的 hyper_link 与 ai_publish_uuid 均为空；拿不到直链或连续 2 次失败
#   必须立刻停手请用户在浏览器点击任务并传 --url。严禁猜 UUID、CDP 注入 Cookie、抓前端 JS 逆向！

# 6. 纯 HTTP AI 实践情景对话 & 未提交作业暂存（发送前建议先 dialogue-check-style 自检；dialogue-send 须 --auto-send --ack-risk；dowork-upload / dowork-save-draft 须 --confirm-draft，绝不代交最终作业）
python3 scripts/chaoxing/cli.py dialogue-check-style --text "<单轮草稿>" --phase opening|middle|confirm|closing [--strict-style] [--json]
python3 scripts/chaoxing/cli.py dialogue-init --url "<situationalDialogue_url>" [--reuse-active] --ack-risk --json
python3 scripts/chaoxing/cli.py dialogue-send --url "<situationalDialogue_url>" --record-uuid "<uuid>" --text "<单轮发言>" --phase middle --auto-send --ack-risk --json
python3 scripts/chaoxing/cli.py dialogue-submit --url "<situationalDialogue_url>" --record-uuid "<uuid>" --confirm-submit --ack-risk --json
python3 scripts/chaoxing/cli.py dowork-inspect --url "<dowork_url>" [--json]
python3 scripts/chaoxing/cli.py dowork-upload --url "<dowork_url>" --file ./out/dfd.edx --confirm-draft --json
python3 scripts/chaoxing/cli.py dowork-save-draft --url "<dowork_url>" --qid <qid> --text "<说明>" --file ./out/dfd.edx --file ./out/dd_tables.xlsx --confirm-draft --json

# 7. 下载资料或附件
python3 scripts/chaoxing/cli.py download --objectid <objectId> --dir /tmp/materials
python3 scripts/chaoxing/cli.py download --url "<download_url>" --dir /tmp/materials

# 8. 手动导入 Cookie（推荐 --cookie-file 或 --cookie-stdin，避免原文留在命令历史）
python3 scripts/chaoxing/cli.py import-cookies --cookie-file <path|-> [--format netscape]
printf '%s\n' "_uid=<uid>; vc3=<vc3>; JSESSIONID=<sid>" | python3 scripts/chaoxing/cli.py import-cookies --cookie-stdin
```
