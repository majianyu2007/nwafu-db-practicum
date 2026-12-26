# `scripts/chaoxing/` — 超星学习通零依赖只读 CLI 工具集

本目录提供与受控浏览器 CDP 会话无缝配合的超星学习通只读 CLI 工具，已完成 NWAFU 真实超星会话的逐项接口校准。

## 文件说明

| 文件 | 作用 |
|------|------|
| `cdp_cookies.py` | 纯 Python 标准库本地 CDP WebSocket 客户端与 Cookie 存取模块（自动读取 `$HOME/.nwafu-db-practicum/browser-state.json`，同步 `.chaoxing.com` Cookie 至 `0600` 权限 JSON，亦支持 Netscape `cookies.txt`、`Cookie:` 请求头及 stdin 导入） |
| `client.py` | `ChaoxingClient` 核心客户端：账号核验、课程列表（含班级/教师消歧）、课程动态令牌提取、课程须知、章节与任务点进度、课程资料（含子文件夹遍历与 UTF-8 文件名安全下载）、作业列表/详情（兼容客观题与主观 SQL 题）、考试列表、`mobilelearn` 活动/签到记录/AI 实践 JSON 查询、AI 助教工作台只读检查 |
| `cli.py` | 命令行入口（`--json`、`--out`、`--cookies`、`--delay` 支持放在子命令前后） |

## 依赖说明

- 仅依赖 **Python 3.10+ 标准库**，无需修改系统 Python 或 `pip install` 任何第三方包。
- 备选 `login` 命令优先使用 `pycryptodome`，缺失时自动回退系统 `openssl` CLI；日常推荐先在受控浏览器登录，再运行 `sync-cookies`。

## 常用命令

```bash
# 1. 从受控浏览器同步登录态并核验账号
python3 scripts/chaoxing/cli.py sync-cookies
python3 scripts/chaoxing/cli.py whoami

# 2. 列出课程（含班级名与教师，便于区分同课号多班级）
python3 scripts/chaoxing/cli.py courses --filter 数据库

# 3. 查看课程须知/考核标准、章节任务点、课程资料（支持 --folder 进入子目录）
python3 scripts/chaoxing/cli.py notices --course <classId或班级名>
python3 scripts/chaoxing/cli.py chapters --course <classId或班级名>
python3 scripts/chaoxing/cli.py materials --course <classId或班级名>
python3 scripts/chaoxing/cli.py materials --course <classId或班级名> --folder <dataId>

# 4. 查看作业与任务详情、考试、考勤签到与 AI 实践（严格只读）
python3 scripts/chaoxing/cli.py homeworks --course <classId或班级名>
python3 scripts/chaoxing/cli.py homework-detail --course <classId或班级名> --work <作业名或workId> --json --out /tmp/task.json
python3 scripts/chaoxing/cli.py exams --course <classId或班级名>
python3 scripts/chaoxing/cli.py activities --course <classId或班级名> --type sign
python3 scripts/chaoxing/cli.py activities --course <classId或班级名> --type ai
python3 scripts/chaoxing/cli.py ai-workbench --course <classId或班级名>

# 5. 下载资料或作业附件（自动修复中文文件名编码）
python3 scripts/chaoxing/cli.py download --objectid <objectId> --dir ./materials
python3 scripts/chaoxing/cli.py download --url "<download_url>" --dir ./materials
```

详细接口规范与与受控浏览器分工请参阅 [`references/chaoxing-api/README.md`](../../references/chaoxing-api/README.md)。
