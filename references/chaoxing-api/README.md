# 超星学习通 API 集成指南 (`chaoxing-api`)

本文档面向西北农林科技大学（NWAFU）数据库实践/实训工作流，记录已完成**实机只读校准**的超星学习通（mooc2-ans / mooc1 / mobilelearn / passport2）接口规范、受控浏览器 CDP 会话同步流程与配套零外部依赖 Python CLI（[`scripts/chaoxing/`](../../scripts/chaoxing/)）。

> **来源与验证状态**
> - **实机已校准（NWAFU 真实会话只读验证通过）**：CDP Cookie 同步（`sync-cookies`）、账号状态校验（`whoami` via `/mooc/accountManage`）、课程列表与多班级区分（`courses`）、课程主页动态令牌提取（`course-info`）、课程须知与考核标准（`notices`）、章节树与任务点进度（`chapters`）、课程资料及多级文件夹遍历与 UTF-8 附件下载（`materials` / `download`）、作业列表与客观题/主观 SQL 题详情解析（`homeworks` / `homework-detail`）、考试列表（`exams`）、课堂活动/考勤签到记录与 AI 实践 JSON 接口（`activities`）、AI 助教工作台只读检查（`ai-workbench`）。
> - **上游致谢**：初始接口思路参考开源项目 [`LIXIYAN01/chaoxing-api`](https://github.com/LIXIYAN01/chaoxing-api)（MIT License，commit `bbec913`），并已根据现网 `course-stu.js` 与实测响应完成全面校准与扩展。
> - **合规声明**：本工具严格**只读**，仅用于查询个人课程、任务要求、截止时间、评阅反馈与下载课程资料；**严禁**自动化答题、代刷、触发签到或绕过登录/验证码门禁。

---

## 1. 架构概览与运行环境

### 1.1 超星学习通现网架构特征

1. **SSR HTML + 模块 JSON 混合架构**：课程列表、课程主页、章节树、课程资料、课程须知、作业与考试列表均由服务端渲染 HTML 返回；课堂活动/签到记录/AI 实践则通过 `mobilelearn.chaoxing.com/v2/apis/active/student/activelist` 返回标准 JSON。
2. **多子域名共享 `.chaoxing.com` 会话 Cookie**：认证、课程列表、课程业务、课堂活动、讨论区与媒体附件分属不同子域，必须使用 **HTTPS** 请求以确保从受控 Chrome 同步的 `Secure` Cookie 正常发送。
3. **现网 `mooc2-ans` 动态令牌链路（实测校准）**：访问课程主页（`stucoursemiddle` → `mooc2-ans/mycourse/stu`）后，页面隐藏 `<input>` 会动态签发一整套模块令牌，请求子模块时须按 `course-stu.js` 规则携带：
   - 通用查询串：`courseid=<courseId>&clazzid=<classId>&cpi=<cpi>&ut=s&t=<t>&userId=<userId>&enc2=<enc2>&stuenc=<enc>`
   - 模块专属令牌：`workEnc`（作业）、`examEnc` + `openc`（考试）、`bbsid` + `showAIEnc`（讨论）、`cfid`（活动）。
   - 这些令牌每次进入课程主页都会刷新，**不可长期缓存复用**。
4. **NWAFU 多班级同课号场景**：同一 `courseId` 在课程列表中可能以多个 `classId` 出现（例如《数据库综合实践》同时存在用于考勤签到的合班与用于阶段作业/任务点的行政分班）。`courses` 会同时提取 `class_name` 与 `teacher`，后续命令可直接用 `--course <班级名>` 或 `--course <classId>` 精确指定目标班级。

### 1.2 域名清单

| 域名 | 用途 | 实测状态 |
|------|------|----------|
| `passport2.chaoxing.com` | 登录认证、账号管理（`/mooc/accountManage`） | ✅ 已验证（旧 `/mooc/account` 已 404） |
| `mooc2-ans.chaoxing.com` | 课程列表、课程主页、课程须知、章节树/任务点、课程资料/子文件夹、AI 陪练助手 | ✅ 已验证 |
| `mooc1.chaoxing.com` | 作业列表/详情、考试列表、资料直链下载（`/coursedata/downloadData`）、`ananas` 附件状态、AI 助教工作台 | ✅ 已验证 |
| `mobilelearn.chaoxing.com` | 课堂活动、签到/签退考勤历史、AI 实践（`/v2/apis/active/student/activelist`） | ✅ 已验证（标准 JSON） |
| `groupweb.chaoxing.com` | 课程讨论区（`/course/topic/topicList`） | ✅ 已验证 |
| `stat2-ans.chaoxing.com` | 学习记录壳页（`/study-data/index`）；子数据 API 需前端签名（直接请求返回 403） | ⚠️ 需受控浏览器查看图表 |
| `p.ananas.chaoxing.com` / `d0.ananas.chaoxing.com` | 附件与媒体 CDN | ✅ 已验证 |

### 1.3 本地运行时要求

- **本仓库配套脚本 (`scripts/chaoxing/`)**：仅依赖 **Python 3.10+ 标准库**（`urllib.request`、`http.cookiejar`、`html.parser`、`socket`、`json`、`re`），**无需修改系统 Python 或 `pip install` 任何第三方包**。

---

## 2. 认证与 Cookie 获取流程（受控浏览器优先）

### 2.1 方案 A：从受控浏览器同步 Cookie（NWAFU 首选）

1. 用户在受控浏览器窗口（由 `scripts/browser/launch_managed_browser.sh` 启动）中手动完成超星学习通登录（支持 NWAFU 机构账号 `fid=2298` / 统一认证 SSO、学习通 App 扫码或手机号密码，**绝不绕过验证码或登录门禁**）。
2. 受控浏览器将本地 CDP 地址写入 `$HOME/.nwafu-db-practicum/browser-state.json`（默认 `http://127.0.0.1:9222`）。
3. 执行 `sync-cookies`，脚本通过纯标准库本地 WebSocket 调用 CDP `Storage.getCookies`（回退 `Network.getAllCookies`），读取所有 `.chaoxing.com` Cookie（含 `HttpOnly` 的 `_uid`、`UID`、`JSESSIONID`、`vc3`、`uf`、`_d`、`route`、`fid`），以 `0600` 权限保存到 `$HOME/.nwafu-db-practicum/chaoxing-cookies.json`：

```bash
# 自动读取 $HOME/.nwafu-db-practicum/browser-state.json 并同步 Cookie
python3 scripts/chaoxing/cli.py sync-cookies

# 验证登录态是否有效（访问 /mooc/accountManage）
python3 scripts/chaoxing/cli.py whoami

# 也可从 scripts/browser/cdp_client.py 管道导入
python3 scripts/browser/cdp_client.py cookies --domain chaoxing.com --format json \
  | python3 scripts/chaoxing/cli.py import-cookies --from-file -
```

### 2.2 方案 B：手工导入 Cookie（备用）

```bash
python3 scripts/chaoxing/cli.py import-cookies --from-file /path/to/cookies.txt --format netscape
python3 scripts/chaoxing/cli.py import-cookies --cookie-header "_uid=<uid>; vc3=<vc3>; JSESSIONID=<sid>"
```

### 2.3 方案 C：AES-CBC 手机号密码登录（备选，无 SSO/风控账号）

- **前置请求**：`GET https://passport2.chaoxing.com/login?loginType=1&newversion=true&fid=-1&refer=http%3A%2F%2Fi.chaoxing.com`
- **登录请求**：`POST https://passport2.chaoxing.com/fanyalogin`
- **加密**：AES-128-CBC，Key = IV = `u2oh6Vu^HWe4_AES`，PKCS7 填充，Base64 输出（`cli.py login` 读取环境变量 `CHAOXING_PHONE` / `CHAOXING_PASSWORD`，优先 `pycryptodome`，缺失时自动回退系统 `openssl` CLI，绝不打印凭据）。

---

## 3. 实机已校准接口与 DOM / JSON 规范

| 模块 | 方法与 URL | 关键参数 / 请求头 | 实测响应与解析要点 |
|------|------------|-------------------|--------------------|
| 账号校验 | `GET https://passport2.chaoxing.com/mooc/accountManage` | 会话 Cookie | 200 HTML（`账号管理`）；若会话失效会 302 跳转至 `passport2.chaoxing.com/login` |
| 课程列表 | `GET https://mooc2-ans.chaoxing.com/visit/courses/list` | `v={ms}&rss=1&start=0&size=500` | 按 `<li class="course clearfix ...">` 卡片切分，提取 `courseId`、`clazzId`、课程名 `<span class="course-name">`、教师 `<p class="color3">`、班级 `<p class="overHidden1">`，按 `(courseId, classId)` 去重 |
| 课程主页 | `GET https://mooc1.chaoxing.com/visit/stucoursemiddle` | `courseid=<courseId>&clazzid=<classId>` | 跳转至 `mooc2-ans/mycourse/stu`，提取全部 `<input type="hidden">`（`courseid`、`clazzid`、`cpi`、`t`、`userId`、`enc`、`enc2`、`workEnc`、`examEnc`、`openc`、`oldenc`、`cfid`、`bbsid`、`showAIEnc`）与侧边栏 `data-url` |
| 课程须知 / 考核标准 | `GET https://mooc2-ans.chaoxing.com/mooc2-ans/mycourse/coursenotices` | `courseId`、`clazzId`、`cpi`；`X-Requested-With: XMLHttpRequest` | HTML 片段，包含课程考核权重（如签到/任务点/作业占比）与考试时间安排 |
| 章节与任务点 | `GET https://mooc2-ans.chaoxing.com/mooc2-ans/mycourse/studentcourse` | 通用 mooc2-ans 查询串（含 `enc2`、`stuenc`、`t`、`userId`） | 完整 SSR HTML；顶部含 `已完成任务点: X/Y`，每节 `<div class="chapter_item" id="cur<id>">` 含编号 `catalog_sbar`、标题及完成状态（`icon_yiwanc` = 已完成） |
| 课程资料与子文件夹 | `GET https://mooc2-ans.chaoxing.com/mooc2-ans/coursedata/stu-datalist` | 通用 mooc2-ans 查询串；进入子目录追加 `&dataId=<folderId>&type=1` | 完整 SSR HTML；每条 `<ul class="dataBody_td">` 含 `dataName`、`type`（`afolder` 表示文件夹）、`id`（`dataId`）、`objectId`、大小、创建者、日期与直链 `https://mooc1.chaoxing.com/coursedata/downloadData?dataId=...` |
| 资料与附件下载 | `GET https://mooc1.chaoxing.com/coursedata/downloadData` 或 `GET https://mooc1.chaoxing.com/ananas/status/<objectId>` | `Referer: https://mooc1.chaoxing.com/` | `downloadData` 返回二进制流（注意其 `Content-Disposition` 含原始 UTF-8 字节，客户端已做 `latin-1 → utf-8` 修复）；`ananas/status/<objectId>` 返回 JSON（含 `filename`、`length`、`download` 直链） |
| 作业列表 | `GET https://mooc1.chaoxing.com/mooc2/work/list` | `courseId`、`classId`、`cpi`、`ut=s`、`t`、`stuenc`、`enc=<workEnc>`；`X-Requested-With: XMLHttpRequest` | HTML 片段；每条 `<li data="<detail_url>" aria-label="作业名 ; 状态">` 含 `workId`、`answerId`、状态与截止/剩余时间 |
| 作业详情 | `GET <detail_url>`（自动跳转至 `/mooc-ans/mooc2/work/view` 或 `/task`） | URL 自带 `courseId`、`classId`、`cpi`、`workId`、`answerId`、`enc` | 客观题答案位于 `<span class="...stuAnswerContent">`；主观/简答/SQL 题答案位于 `<dd class="...stuAnswerContent">`（客户端同时兼容两者），并同步提取任务正文、评分与附件/`objectId` |
| 考试列表 | `GET https://mooc1.chaoxing.com/exam-ans/mooc2/exam/exam-list` | 通用 mooc2-ans 查询串 + `enc=<examEnc>&openc=<openc>`；`X-Requested-With: XMLHttpRequest` | HTML 片段；每条 `<li>` 含 `<p class="overHidden2 fl">`、`<p class="status fl">` 与 `onclick="viewExamAnswer('<examId>','<answerId>')"` |
| 课堂活动 / 考勤 / AI 实践 | `GET https://mobilelearn.chaoxing.com/v2/apis/active/student/activelist` | `fid=0&courseId=<courseId>&classId=<classId>&showNotStartedActive=0`；`X-Requested-With: XMLHttpRequest` | 标准 JSON：`data.activeList[]` 含 `id`、`activeType`（`2`=签到、`74`=签退、`77`=AI实践、`42`=随堂练习、`19`=作业、`35`=分组/个人任务、`43`=投票等）、`nameOne`、`status`（0未开始/1进行中/2已结束）、`userStatus`、`startTime` |
| AI 助教工作台 | `GET https://mooc1.chaoxing.com/course-ans/ai/getStuAiWorkBench` | `courseId`、`clazzId`、`cpi`、`ut=s`、`t`、`stuenc` | 返回工作台标签（含 `stuAiWorkBenchAgent` 与 `aiPracticeAssistant` AI 陪练入口） |

---

## 4. NWAFU 数据库综合实践常用命令

所有通用参数（`--json`、`--out`、`--cookies`、`--delay`）均可写在子命令之前或之后：

```bash
# 1. 从受控浏览器同步登录态并核验账号
python3 scripts/chaoxing/cli.py sync-cookies
python3 scripts/chaoxing/cli.py whoami

# 2. 查看数据库相关课程（显示课程名、班级名、教师、courseId 与 classId）
python3 scripts/chaoxing/cli.py courses --filter 数据库

# 3. 查看课程须知与考核标准（用班级名或 classId 区分合班与分班）
python3 scripts/chaoxing/cli.py notices --course <classId或班级名>

# 4. 查看章节目录与任务点完成进度
python3 scripts/chaoxing/cli.py chapters --course <classId或班级名>

# 5. 查看课程资料（含 PPT、实验指导书、模板）；进入子文件夹加 --folder <dataId>
python3 scripts/chaoxing/cli.py materials --course <classId或班级名>
python3 scripts/chaoxing/cli.py materials --course <classId或班级名> --folder <folderDataId>

# 6. 下载资料或作业附件（支持 downloadData 直链或 ananas objectId）
python3 scripts/chaoxing/cli.py download --objectid <objectId> --dir ./materials
python3 scripts/chaoxing/cli.py download --url "<download_url>" --dir ./materials

# 7. 查看作业/阶段成果列表与截止时间（--todo-only 仅看未交）
python3 scripts/chaoxing/cli.py homeworks --course <classId或班级名>
python3 scripts/chaoxing/cli.py homeworks --course <classId或班级名> --todo-only

# 8. 读取作业/实训任务要求、已作答 SQL/题目与附件清单
python3 scripts/chaoxing/cli.py homework-detail --course <classId或班级名> --work <作业名或workId> --json --out /tmp/task.json

# 9. 只读查看考勤签到记录或 AI 实践活动
python3 scripts/chaoxing/cli.py activities --course <考勤班级classId> --type sign
python3 scripts/chaoxing/cli.py activities --course <分班classId> --type ai

# 10. 查看考试列表与 AI 助教工作台
python3 scripts/chaoxing/cli.py exams --course <classId或班级名>
python3 scripts/chaoxing/cli.py ai-workbench --course <classId或班级名>
```

---

## 5. 与受控浏览器的分工与注意事项

1. **以下场景直接使用受控浏览器**：
   - `stat2-ans.chaoxing.com/study-data/*` 统计图表子接口（需前端 `statRequest.js` 动态签名，纯 HTTP 返回 403）及教师关闭权限的 `overall-score`。
   - 任何写入/交互操作：阶段成果提交、富文本填写、附件上传、AI 实践交互对话、课堂签到（本工具严格保持只读）。
2. **会话刷新与限流**：
   - 批量查询默认保持 `1.0s` 间隔（可用 `--delay` 调整），避免触发频率限制。
   - 若接口 302 跳转回登录页或提示无权限，请确认受控浏览器中仍处于登录态，再执行 `sync-cookies` 刷新 Cookie。
3. **排障留存**：如学习通局部页面改版，可为 `homework-detail` 附加 `--save-html /tmp/debug.html`，或使用 `scripts/browser/cdp_client.py` 对照实时 DOM 快速校准。
