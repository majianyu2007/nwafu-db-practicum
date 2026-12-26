# 超星学习通接口规范与 AI 工作台实测（`references/chaoxing-api/`）

> **Agent 使用协议**：本文档记录已完成 **NWAFU 真实会话校准**的超星学习通域名、动态令牌链路、只读 HTTP 接口/DOM/JSON 规范、AI 工作台实测结构及浏览器分工边界。日常只读查询直接跑 [`../../scripts/chaoxing/cli.py`](../../scripts/chaoxing/README.md)，浏览器交互与 AI 双模式协助走 [`../../scripts/browser/chaoxing_copilot.py`](../browser/managed-browser.md)。
> - **上游致谢**：初始思路参考 [`LIXIYAN01/chaoxing-api`](https://github.com/LIXIYAN01/chaoxing-api)（MIT License，commit `bbec913`）。
> - **合规红线**：严禁自动答题、刷任务点、自动交作业/考试/签到，或绕过登录/验证码门禁。

---

## 1. 现网架构特征与域名清单

1. **SSR HTML + JSON 混合**：课程列表、主页、须知、章节树、资料、作业、考试返回 HTML；活动/签到/AI 实践由 `mobilelearn` 返回 JSON。
2. **多子域 `.chaoxing.com` Cookie（全程 HTTPS）**：`Secure` / `HttpOnly` 会话 Cookie（`_uid`、`UID`、`JSESSIONID`、`vc3`、`uf`、`_d`、`route`、`fid`）。
3. **动态令牌链路（`course-stu.js`，不可长期缓存）**：每次进入课程主页（`stucoursemiddle` → `mooc2-ans/mycourse/stu`）均刷新隐藏 `<input>`：`cpi`、`t`、`userId`、`enc2`、`stuenc`/`enc`、`workEnc`、`examEnc`、`openc`、`bbsid`、`showAIEnc`、`cfid`。
4. **同课号多班级消歧**：同一 `courseId` 常对应合班考勤班与行政分班；调用 CLI 时用 `--course <classId或班级名>` 精确消歧。

| 域名 | 用途 | 实测状态 |
|---|---|---|
| `passport2.chaoxing.com` | 登录认证、账号校验（`/mooc/accountManage`） | ✅ 已验证 |
| `mooc2-ans.chaoxing.com` | 课程列表、主页、须知、章节、资料、`aiPracticeAssistant` | ✅ 已验证 |
| `mooc1.chaoxing.com` | 作业、考试、资料直链下载、`ananas` 状态、`getStuAiWorkBench`、`ai-read`、`ai-writing` | ✅ 已验证 |
| `mobilelearn.chaoxing.com` | 课堂活动、签到/签退（`/v2/apis/active/student/activelist`）及任务引擎入口（`/v2/apis/active/getData`） | ✅ 标准 JSON |
| `task.chaoxing.com` | 项目式学习/闯关任务引擎（分组解锁、作业、章节、AI 实践进度与达标标准） | ✅ 已验证 |
| `fanyazyk2.chaoxing.com` | 资料助手 / AI 资源库（`/aizyk2mooc/frontv3/search`） | ✅ 已验证 |
| `groupweb.chaoxing.com` | 课程讨论区（`/course/topic/topicList`） | ✅ 已验证 |
| `stat2-ans.chaoxing.com` | 学习记录壳页（子 API 需前端 `statRequest.js` 签名，直连 403） | ⚠️ 仅托管浏览器查看 |
| `p.ananas.chaoxing.com` / `d0.ananas.chaoxing.com` | 附件与媒体 CDN | ✅ 已验证 |

---

## 2. 认证与 Cookie 同步

- **首选（CDP 同步）**：经 [`../browser/managed-browser.md`](../browser/managed-browser.md) 拉起可见浏览器并由用户手动登录 → `python3 scripts/chaoxing/cli.py sync-cookies`（`0600` 保存至 `$HOME/.nwafu-db-practicum/chaoxing-cookies.json`）。
- **备用导入**：`cli.py import-cookies --from-file <path|-> [--format netscape]` 或 `--cookie-header "<header>"`。
- **备选密码登录（仅无 SSO/风控）**：`GET /login` → `POST /fanyalogin`（AES-128-CBC，Key = IV = `u2oh6Vu^HWe4_AES`；读取 `CHAOXING_PHONE`/`CHAOXING_PASSWORD`，优先 `pycryptodome`，回退 `openssl` CLI，绝不打印凭据）。

---

## 3. 实机已校准只读接口

| 模块 | 方法与 URL | 关键参数 / 头 | 解析要点 |
|---|---|---|---|
| 账号校验 | `GET https://passport2.chaoxing.com/mooc/accountManage` | 会话 Cookie | 200 HTML；失效 302 跳转登录页 |
| 课程列表 | `GET https://mooc2-ans.chaoxing.com/visit/courses/list` | `v={ms}&rss=1&start=0&size=500` | `<li class="course clearfix ...">` 去重 `(courseId, classId)` |
| 课程主页 | `GET https://mooc1.chaoxing.com/visit/stucoursemiddle` | `courseid`、`clazzid` | 跳转 `mooc2-ans/mycourse/stu`，提取全部隐藏令牌与 `data-url` |
| 课程须知 | `GET https://mooc2-ans.chaoxing.com/mooc2-ans/mycourse/coursenotices` | `courseId`、`clazzId`、`cpi`；XHR 头 | HTML 片段 |
| 章节与任务点 | `GET https://mooc2-ans.chaoxing.com/mooc2-ans/mycourse/studentcourse` | 通用 mooc2-ans 查询串 | 顶部任务点汇总；`<div class="chapter_item">` 完成态 |
| 课程资料 | `GET https://mooc2-ans.chaoxing.com/mooc2-ans/coursedata/stu-datalist` | 通用查询串；子目录 `&dataId=<id>&type=1` | `<ul class="dataBody_td">` 文件/文件夹/`objectId`/下载直链 |
| 附件下载 | `GET https://mooc1.chaoxing.com/coursedata/downloadData` 或 `/ananas/status/<objectId>` | `Referer: https://mooc1.chaoxing.com/` | 自动修复 `Content-Disposition` UTF-8 文件名 |
| 作业列表 | `GET https://mooc1.chaoxing.com/mooc2/work/list` | 通用串 + `enc=<workEnc>`；XHR 头 | `<li data="<detail_url>" aria-label="...">`；已完成详情页（`mooc2/work/view`）为纯只读 DOM，无表单/提交按钮 |
| 作业详情 | `GET <detail_url>` | URL 自带鉴权 | 兼容客观题 `<span>` 与主观 SQL 题 `<dd>` 答案 |
| 考试列表 | `GET https://mooc1.chaoxing.com/exam-ans/mooc2/exam/exam-list` | 通用串 + `enc=<examEnc>&openc=<openc>`；XHR 头 | `viewExamAnswer('<examId>','<answerId>')` |
| 活动/签到/任务入口 | `GET https://mobilelearn.chaoxing.com/v2/apis/active/student/activelist` | `fid=0&courseId=<id>&classId=<id>&showNotStartedActive=0`；XHR 头 | JSON `data.activeList[]`：`activeType` `2`=签到、`74`=签退、`77`=AI实践、`42`=练习、`19`=作业、`35`=任务、`43`=投票 |
| **任务引擎入口（重要）** | `GET https://mobilelearn.chaoxing.com/v2/apis/active/getData` | `DB_STRATEGY=DEFAULT&courseId=<cid>&classId=<clid>` | 部分课程把闯关作业与 AI 实践放在 `task.chaoxing.com` 而非经典 `mooc2/work/list`；用 `cli.py tasks` 读取 |
| **任务引擎详情** | `GET https://task.chaoxing.com/api/v1/middlePageApi/jumpStudyPlanList` → `POST /userStudyTask/getTaskSpeedOfProgress`、`POST /userStudyPlan/getGroupData`、`POST /userStudyPlan/getPlanDataByGroupId`、`GET /userStudyPlan/getUserStandard` | `taskId=<id>&moocClassId=<clid>` → `encryTaskUserId=<enc>` | 动态遍历全部分组与计划（不写死分组数/数量）；返回锁态、解锁条件、完成率与达标项 |
| **AI 实践（情景对话）只读信息** | `GET mooc2-ans/ai-evaluate/v2/answer/answer-data-json`、`load-data` 与 `GET /ai-ans/ai-evaluate/v2/scene-chat/models` | `courseid`、`clazzid`、`cpi`、`publishRelationUuid` | 返回任务标题、时间窗、达标分（`reachStandard`）、配额（`remainAnswerCount`/`answerCountLimit`）、禁粘贴标识（`notAllowPaste`）、角色设定与历史记录；用 `cli.py ai-practice-info --url "<url>"` 读取 |

---

## 4. AI 助教工作台实测结构（LIVE 校准）

- **入口**：侧栏 `AI助教`（`#nav_120899`）加载 `mooc1.chaoxing.com/course-ans/ai/getStuAiWorkBench`，内嵌 `<iframe id="customCIframe_aiAgent">` → `stuAiWorkBenchAgent`。
- **教师自定义智能体**：实测当前课程显示「暂无智能体 / 教师暂未创建智能体或设置可见范围」；页面下方提供 11 个平台内置 `<li class="agentInfo" visiturl="...">` 应用：
  - **AI 陪练（`aiPracticeAssistant`）**：`mooc2-ans.chaoxing.com/mooc2-ans/qbank-ai/aiPracticeAssistant`（**完整多轮交互页**，`version=doubao`，流式接口 `POST /ai-ans/chatStream` SSE `data:`）：
    - 初始出题屏：`textarea#practiceTextarea` + `span.practiceBtn`（`开始练习`）。
    - 生成后会话屏：UEditor `UE.getEditor('midTextarea')`（iframe `#ueditor_0`）+ `span.enterBtn`（`发送`）；注意此时 `.practiceBtn` 仍可见但文案变为 `结束陪练`，故自动化必须**优先判定 `enterBtn`/`#ueditor_0`**。
    - 消息与加载态：`.midArea` 下生成题为 `.questionWrap.questionDiv`、加载占位为 `.questionWrap.loadingDiv` / `.aiThinkingWrap`、用户消息为 `.userAnswer`、AI 回复为 `.aiAnswerWrap` / `.askQuestionWrap`（隐藏状态节点如 `.aiScore` / `.answerWrong` 需按计算样式过滤）。
    - **事实核验提示**：实测平台 AI 陪练会在选项干扰项中混用缩写含义（例如将课程 `DI=数据项、DS=数据结构、S=数据存储` 误写），使用 AI 陪练回复时务必以本仓库官方文档与 QA 校验器为准。
  - **资料助手（`fanyazyk2`）**：`searchForMooc` 重定向至 `/aizyk2mooc/frontv3/search`，输入框 `input.l_search_input`，右上角可见数字配额徽章（实测可见值 `50`）。
  - **AI 阅读助手（`ai-read/home`）** / **智能编写（`edit/ai-writing/s`）**：章节文档阅读与 Coze 报告草稿入口。

---

## 5. 作业作答页（`mooc2/work/dowork`）与 AI 实践（`situationalDialogue`）现网规范

> 均已通过现网只读核验；所有写操作仅在可见托管浏览器中经 [`chaoxing_copilot.py`](../browser/managed-browser.md) 分步执行，**严禁自动最终提交作业或结束对话评分**。

### 5.1 未提交作业作答页（`mooc2/work/dowork`）

- **题目与编辑器 DOM**：题块 `.questionLi.singleQuesId[typename][data="<qid>"]`（勿用 `.TiMu`，会匹配外层容器），题型隐藏域 `#answertype<qid>`（`4`=简答题），UEditor 实例 `UE.getEditor("answer<qid>")`（iframe `#ueditor_0`）。
- **附件上传（`attachment_new`）**：页面顶部隐藏域提供 `#uploadEnc`、`#uploadTimeStamp`、`#userId`、`#uploadtype`；工具栏按钮 `#edui70.edui-for-attachment_new` 内嵌 WebUploader iframe。上传接口为：
  - `POST https://mooc1.chaoxing.com/upload-ans/ueditorupload/attachment?uploadtype=work&source=1&enc2=<uploadEnc>&t=<uploadTimeStamp>&uid=<userId>`（multipart 字段 `upfile`，上限 500MB，本地上传禁止 `.html`/`.gif`，支持 `.edx`/`.eddx`/`.xlsx`）。
  - 返回 `{"state":"SUCCESS","url":"...?objectId=<objId>","original":"<filename>","fileType":".<ext>","size":<bytes>}` 后，按 `uploadCommon.js:addFileToEditor` 插入 `insertCloud.html` 的 `<iframe class="attach-iframe" module="insertAttach" ...>`。
- **暂存与提交**：
  - 「暂时保存」：`a.fl[onclick="saveWork();"]`，同步 UEditor 后 AJAX `POST` 至 `#submitForm.action`（`pyFlag=1`），仅覆盖草稿，绝不提交。
  - 「提交」：`a.completeBtn.fl[onclick="submitValidate();"]`，弹窗 `#workpop` 确认（`#popok`），超过限次弹出 `.verify-mask` 验证码；**必须由学生本人目视确认并点击**。

### 5.2 AI 实践情景对话（`mooc2-ans-vue/situationalDialogue`）

- **页面路由**：`/situationalDialogue`（预启动页，`button.start-button`）→ `/situationalDialogue/chat`（对话页）。
- **对话 DOM（静态核验，0 次配额消耗）**：输入框 `textarea.input-textarea`（若 `notAllowPaste=1` 会拦截 DOM `paste` 事件，Co-Pilot 改用标准 CDP `Input.insertText` 键盘输入，不篡改页面事件监听器）；发送按钮 `button.send-button`；消息列表 `.message-list .message-row`（AI 气泡 `.message-bubble--ai` / `.message-bubble__markdown`，用户气泡 `.message-bubble--user`，加载态 `.message-bubble__loading`）；结束评分按钮 `button.finish-button`（**绝不自动点击**）。
- **后端接口（静态核验，纯 Cookie + `aiEnc` 即可调用，无额外前端签名！）**：
  - 只读：`GET /mooc2-ans/ai-evaluate/v2/answer/answer-data-json`、`GET /mooc2-ans/ai-evaluate/v2/answer/load-data`（取 `aiEnc`/`scene`/`publishSetting`）、`GET /ai-ans/ai-evaluate/v2/scene-chat/models`。
  - 初始化会话：`POST /mooc2-ans/ai-evaluate/v2/answer/init`（`application/x-www-form-urlencoded`：`courseid`、`clazzid`、`cpi`、`publishRelationUuid`、`scene`）→ 返回 `data.recordUuid`。
  - 发送单轮对话（SSE 流式）：`POST /ai-ans/ai-evaluate/v2/scene-chat?<query>`（query：`courseId`、`clazzId`、`cpi`、`aiEnc`、`recordUuid`、`isPreview=0`、`isUseJson=true`、可选 `modelId`；urlencoded body：`userMessage`、可选 JSON 字符串 `attachment` `[objectId,...]`）。
  - 结束并评分（**仅人类确认后执行**）：`POST /mooc2-ans/ai-evaluate/v2/answer/submit`（`application/x-www-form-urlencoded`：`courseid`、`clazzid`、`cpi`、`recordUuid`）→ `EventSource` 订阅 `GET /ai-ans/ai-evaluate/v2/evaluate/stream?courseId=...&clazzId=...&cpi=...&aiEnc=...&recordUuid=...&isPreview=0&useJsonScheme=true`（事件：`message`/`status`/`step`/`file`）。

---

## 6. 分工边界与排障

- **只读数据抓取**：用 `scripts/chaoxing/cli.py`（默认 `1.0s` 请求间隔，302 回登录页时重跑 `sync-cookies`）。
- **签名统计与 AI 交互**：交由托管浏览器与 [`scripts/browser/chaoxing_copilot.py`](../browser/managed-browser.md)（半自动预填默认，全自动 `ai-send` 须显式 `--auto-send --ack-risk`）。
- **改版排障**：`homework-detail --save-html /tmp/debug.html` 或 `cdp_client.py` / `chaoxing_copilot.py ai-inspect` 核对实时 DOM。
