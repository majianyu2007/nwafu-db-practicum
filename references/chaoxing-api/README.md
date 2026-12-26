# 超星学习通只读接口规范（`references/chaoxing-api/`）

> **Agent 使用协议**：本文档记录已完成 **NWAFU 真实会话只读校准**的超星学习通域名、动态令牌链路、HTTP 接口/DOM/JSON 规范与浏览器分工边界。日常调用直接跑 [`../../scripts/chaoxing/cli.py`](../../scripts/chaoxing/README.md)（零外部 Python 依赖，命令与参数速查见 [`../../scripts/chaoxing/README.md`](../../scripts/chaoxing/README.md)）；**仅在排障、解析字段核对或接口改版校准时深度阅读本文**。
> - **上游致谢**：初始思路参考 [`LIXIYAN01/chaoxing-api`](https://github.com/LIXIYAN01/chaoxing-api)（MIT License，commit `bbec913`），已基于现网 `course-stu.js` 实测响应全面校准扩展。
> - **严格只读合规**：仅用于查询个人课程、任务要求、截止时间、评阅反馈与下载资料；严禁自动化答题、刷任务点、触发签到或绕过登录/验证码门禁。

---

## 1. 现网架构特征与域名清单

1. **SSR HTML + JSON 混合**：课程列表、主页、须知、章节树、资料、作业、考试均返回服务端渲染 HTML；课堂活动/签到/AI 实践由 `mobilelearn` 返回标准 JSON。
2. **多子域 `.chaoxing.com` Cookie（必须 HTTPS）**：需全程走 HTTPS 才能携带从托管 Chrome 同步的 `Secure` / `HttpOnly` Cookie（`_uid`、`UID`、`JSESSIONID`、`vc3`、`uf`、`_d`、`route`、`fid`）。
3. **动态令牌链路（`course-stu.js`，不可长期缓存）**：每次访问课程主页（`stucoursemiddle` → `mooc2-ans/mycourse/stu`）均会刷新隐藏 `<input>` 令牌：
   - 通用查询串：`courseid=<courseId>&clazzid=<classId>&cpi=<cpi>&ut=s&t=<t>&userId=<userId>&enc2=<enc2>&stuenc=<enc>`
   - 模块专属令牌：`workEnc`（作业）、`examEnc` + `openc`（考试）、`bbsid` + `showAIEnc`（讨论）、`cfid`（活动）。
4. **NWAFU 同课号多班级消歧**：同一 `courseId` 常对应多个 `classId`（如合班考勤班 + 行政分班作业班）；`courses` 会提取 `class_name` 与 `teacher`，调用子命令时用 `--course <classId或班级名>` 精确消歧。

| 域名 | 用途 | 实测状态 |
|---|---|---|
| `passport2.chaoxing.com` | 登录认证、账号校验（`/mooc/accountManage`，旧 `/mooc/account` 已 404） | ✅ 已验证 |
| `mooc2-ans.chaoxing.com` | 课程列表、课程主页、须知、章节任务点、资料/子文件夹、AI 陪练助手 | ✅ 已验证 |
| `mooc1.chaoxing.com` | 作业列表/详情、考试列表、资料直链下载（`/coursedata/downloadData`）、`ananas` 附件状态、AI 助教工作台 | ✅ 已验证 |
| `mobilelearn.chaoxing.com` | 课堂活动、考勤签到/签退、AI 实践（`/v2/apis/active/student/activelist`） | ✅ 标准 JSON |
| `groupweb.chaoxing.com` | 课程讨论区（`/course/topic/topicList`） | ✅ 已验证 |
| `stat2-ans.chaoxing.com` | 学习记录壳页（`/study-data/index`）；子数据 API 需前端 `statRequest.js` 签名（直连返回 403） | ⚠️ 仅托管浏览器查看 |
| `p.ananas.chaoxing.com` / `d0.ananas.chaoxing.com` | 附件与媒体 CDN | ✅ 已验证 |

---

## 2. 认证与 Cookie 同步方式

- **首选（托管浏览器 CDP 同步）**：通过 [`../browser/managed-browser.md`](../browser/managed-browser.md) 启动可见浏览器由用户手动登录，随后执行 `cli.py sync-cookies`（纯标准库本地 WebSocket 调 CDP `Storage.getCookies`，回退 `Network.getAllCookies`，`0600` 权限保存至 `$HOME/.nwafu-db-practicum/chaoxing-cookies.json`）。
- **备用导入**：`cli.py import-cookies --from-file <path|-> [--format netscape]` 或 `--cookie-header "<header>"`。
- **备选账号密码登录（仅无 SSO/风控场景）**：前置 `GET https://passport2.chaoxing.com/login?loginType=1&newversion=true&fid=-1&refer=http%3A%2F%2Fi.chaoxing.com` → `POST https://passport2.chaoxing.com/fanyalogin`（AES-128-CBC，Key = IV = `u2oh6Vu^HWe4_AES`，PKCS7 + Base64；`cli.py login` 读环境变量 `CHAOXING_PHONE`/`CHAOXING_PASSWORD`，优先 `pycryptodome`，缺失回退 `openssl` CLI，绝不打印凭据）。

---

## 3. 实机已校准接口与解析规范

| 模块 | 方法与 URL | 关键参数 / 请求头 | 解析要点 |
|---|---|---|---|
| 账号校验 | `GET https://passport2.chaoxing.com/mooc/accountManage` | 会话 Cookie | 200 HTML（`账号管理`）；失效时 302 跳转 `passport2.chaoxing.com/login` |
| 课程列表 | `GET https://mooc2-ans.chaoxing.com/visit/courses/list` | `v={ms}&rss=1&start=0&size=500` | 解析 `<li class="course clearfix ...">`，提取 `courseId`/`clazzId`/`<span class="course-name">`/`<p class="color3">`/`<p class="overHidden1">`，按 `(courseId, classId)` 去重 |
| 课程主页 | `GET https://mooc1.chaoxing.com/visit/stucoursemiddle` | `courseid`、`clazzid` | 跳转 `mooc2-ans/mycourse/stu`，提取全部 `<input type="hidden">`（`cpi`/`t`/`userId`/`enc`/`enc2`/`workEnc`/`examEnc`/`openc`/`oldenc`/`cfid`/`bbsid`/`showAIEnc`）与侧边栏 `data-url` |
| 课程须知 | `GET https://mooc2-ans.chaoxing.com/mooc2-ans/mycourse/coursenotices` | `courseId`、`clazzId`、`cpi`；`X-Requested-With: XMLHttpRequest` | HTML 片段，含考核权重与考试安排 |
| 章节与任务点 | `GET https://mooc2-ans.chaoxing.com/mooc2-ans/mycourse/studentcourse` | 通用 mooc2-ans 查询串 | 顶部含 `已完成任务点: X/Y`；每节 `<div class="chapter_item" id="cur<id>">` 含 `catalog_sbar` 与完成态（`icon_yiwanc`） |
| 课程资料 | `GET https://mooc2-ans.chaoxing.com/mooc2-ans/coursedata/stu-datalist` | 通用查询串；子目录追加 `&dataId=<folderId>&type=1` | `<ul class="dataBody_td">` 含 `dataName`、`type`（`afolder`=文件夹）、`id`（`dataId`）、`objectId`、大小、创建者、日期与 `downloadData` 直链 |
| 附件下载 | `GET https://mooc1.chaoxing.com/coursedata/downloadData` 或 `/ananas/status/<objectId>` | `Referer: https://mooc1.chaoxing.com/` | `downloadData` 的 `Content-Disposition` 含原始 UTF-8 字节（客户端自动 `latin-1 → utf-8` 修复）；`ananas/status` 返回含 `filename`/`length`/`download` 的 JSON |
| 作业列表 | `GET https://mooc1.chaoxing.com/mooc2/work/list` | `courseId`/`classId`/`cpi`/`ut=s`/`t`/`stuenc`/`enc=<workEnc>`；XHR 头 | `<li data="<detail_url>" aria-label="作业名 ; 状态">` 含 `workId`/`answerId`/状态/剩余时间 |
| 作业详情 | `GET <detail_url>`（跳转 `/mooc-ans/mooc2/work/view` 或 `/task`） | URL 自带鉴权参数 | 客观题答案在 `<span class="...stuAnswerContent">`，主观/SQL 题在 `<dd class="...stuAnswerContent">`（客户端双兼容），同步提取正文/评分/附件 `objectId` |
| 考试列表 | `GET https://mooc1.chaoxing.com/exam-ans/mooc2/exam/exam-list` | 通用查询串 + `enc=<examEnc>&openc=<openc>`；XHR 头 | `<li>` 含 `<p class="overHidden2 fl">`、`<p class="status fl">` 与 `viewExamAnswer('<examId>','<answerId>')` |
| 活动 / 考勤 / AI 实践 | `GET https://mobilelearn.chaoxing.com/v2/apis/active/student/activelist` | `fid=0&courseId=<id>&classId=<id>&showNotStartedActive=0`；XHR 头 | JSON `data.activeList[]`：`activeType`（`2`=签到、`74`=签退、`77`=AI实践、`42`=随堂练习、`19`=作业、`35`=任务、`43`=投票）、`nameOne`、`status`（0/1/2）、`userStatus`、`startTime` |
| AI 助教工作台 | `GET https://mooc1.chaoxing.com/course-ans/ai/getStuAiWorkBench` | `courseId`/`clazzId`/`cpi`/`ut=s`/`t`/`stuenc` | 返回工作台标签（含 `stuAiWorkBenchAgent` 与 `aiPracticeAssistant`） |

---

## 4. 与托管浏览器的分工边界及排障

- **必须转交可见托管浏览器（由用户亲自操作）**：`stat2-ans.chaoxing.com/study-data/*` 签名统计图表、教师关闭权限的 `overall-score`，以及所有写入操作（提交阶段成果、上传附件、AI 实践对话、课堂签到）。
- **限流与刷新**：批量请求默认 `1.0s` 间隔（`--delay` 可调）；遇到 302 回登录页时先确认浏览器仍在登录态，再执行 `cli.py sync-cookies` 刷新。
- **改版排障**：`homework-detail` 支持 `--save-html /tmp/debug.html`，或配合 `scripts/browser/cdp_client.py` 对照实时 DOM 定位变更。
