# 超星学习通接口规范（`references/chaoxing-api/`）

记录超星学习通域名、动态令牌、只读/受门控 HTTP 接口、DOM 选择器及浏览器分工。CLI 用法见 [`../../scripts/chaoxing/README.md`](../../scripts/chaoxing/README.md)；托管浏览器与 AI 副驾见 [`../browser/managed-browser.md`](../browser/managed-browser.md)。

- **上游致谢**：参考 [`LIXIYAN01/chaoxing-api`](https://github.com/LIXIYAN01/chaoxing-api)（MIT）。
- **合规红线**：严禁自动答题、刷任务点、自动交作业/考试/签到，或绕过登录/验证码门禁。

## 1. 架构特征与域名

1. **混合响应**：课程/主页/须知/章节/资料/作业/考试返回 SSR HTML；活动/签到/AI 实践返回 JSON。
2. **Cookie（`.chaoxing.com` HTTPS）**：`_uid`、`UID`、`JSESSIONID`、`vc3`、`uf`、`_d`、`route`、`fid`。
3. **动态令牌（勿长期缓存）**：每次访问 `stucoursemiddle` → `mooc2-ans/mycourse/stu` 均刷新隐藏 `<input>`：`cpi`、`t`、`userId`、`enc2`、`stuenc`/`enc`、`workEnc`、`examEnc`、`openc`、`bbsid`、`showAIEnc`、`cfid`。
4. **多班级消歧**：同一 `courseId` 可能对应多班级；用 `--course <classId或班级名>` 精确指定。

| 域名 | 用途 |
|---|---|
| `passport2.chaoxing.com` | 登录与账号校验（`/mooc/accountManage`） |
| `mooc2-ans.chaoxing.com` | 课程列表、主页、须知、章节、资料、`aiPracticeAssistant` |
| `mooc1.chaoxing.com` | 作业、考试、资料下载、`ananas` 状态、`getStuAiWorkBench`、`ai-read`、`ai-writing` |
| `mobilelearn.chaoxing.com` | 活动/签到（`/v2/apis/active/student/activelist`）及任务引擎入口（`/v2/apis/active/getData`） |
| `task.chaoxing.com` | 项目式闯关任务引擎（分组解锁、作业、章节、AI 实践进度与达标标准） |
| `fanyazyk2.chaoxing.com` | 资料助手 / AI 资源库（`/aizyk2mooc/frontv3/search`） |
| `groupweb.chaoxing.com` | 课程讨论区（`/course/topic/topicList`） |
| `stat2-ans.chaoxing.com` | 学习记录（子 API 需前端 `statRequest.js` 签名，直连 403，仅托管浏览器查看） |
| `p.ananas.chaoxing.com` / `d0.ananas.chaoxing.com` | 附件与媒体 CDN |

## 2. 认证与 Cookie

- **CDP 同步**：托管浏览器手动登录后跑 `python3 scripts/chaoxing/cli.py sync-cookies`（`0600` 存 `$HOME/.nwafu-db-practicum/chaoxing-cookies.json`）。
- **手动导入**：推荐 `cli.py import-cookies --cookie-file <path> [--format netscape]` 或 `cli.py import-cookies --cookie-stdin`（从标准输入读取，避免把 Cookie 原文写入 shell 历史或进程参数；旧参数仅作兼容并会发出安全警告且绝不回显原文）。
- **脱敏承诺**：所有普通输出、JSON 输出与异常日志均经统一脱敏模块处理，默认只打印登录状态、凭证有效性与课程数/课程名，**绝不打印裸 `UID`、`cpi`、姓名、学校或 Cookie 值**。
- **密码登录（仅无 SSO/风控）**：`GET /login` → `POST /fanyalogin`（AES-128-CBC，Key = IV = `u2oh6Vu^HWe4_AES`；环境变量 `CHAOXING_PHONE`/`CHAOXING_PASSWORD`，优先 `pycryptodome`，回退 `openssl` CLI）。

## 3. 只读接口

| 模块 | 方法与 URL | 关键参数 / 头 | 解析要点 |
|---|---|---|---|
| 账号校验 | `GET https://passport2.chaoxing.com/mooc/accountManage` | 会话 Cookie | 200 HTML；失效 302 跳转登录页 |
| 课程列表 | `GET https://mooc2-ans.chaoxing.com/visit/courses/list` | `v={ms}&rss=1&start=0&size=500` | `<li class="course clearfix ...">` 去重 `(courseId, classId)` |
| 课程主页 | `GET https://mooc1.chaoxing.com/visit/stucoursemiddle` | `courseid`、`clazzid` | 跳转 `mooc2-ans/mycourse/stu`，提取隐藏令牌与 `data-url` |
| 课程须知 | `GET https://mooc2-ans.chaoxing.com/mooc2-ans/mycourse/coursenotices` | `courseId`、`clazzId`、`cpi`；XHR 头 | HTML 片段 |
| 章节与任务点 | `GET https://mooc2-ans.chaoxing.com/mooc2-ans/mycourse/studentcourse` | 通用 mooc2-ans 查询串 | `<div class="chapter_item">` 完成态 |
| 课程资料 | `GET https://mooc2-ans.chaoxing.com/mooc2-ans/coursedata/stu-datalist` | 通用串；子目录 `&dataId=<id>&type=1` | `<ul class="dataBody_td">`、`objectId`/下载直链 |
| 附件下载 | `GET https://mooc1.chaoxing.com/coursedata/downloadData` 或 `/ananas/status/<objectId>` | `Referer: https://mooc1.chaoxing.com/` | 修复 `Content-Disposition` UTF-8 文件名 |
| 作业列表 | `GET https://mooc1.chaoxing.com/mooc2/work/list` | 通用串 + `enc=<workEnc>`；XHR 头 | `<li data="<detail_url>" aria-label="...">`；`mooc2/work/view` 为只读 |
| 作业详情 | `GET <detail_url>` | URL 自带鉴权 | 兼容客观题 `<span>` 与主观 SQL 题 `<dd>` |
| 考试列表 | `GET https://mooc1.chaoxing.com/exam-ans/mooc2/exam/exam-list` | 通用串 + `enc=<examEnc>&openc=<openc>`；XHR 头 | `viewExamAnswer('<examId>','<answerId>')` |
| 活动/签到 | `GET https://mobilelearn.chaoxing.com/v2/apis/active/student/activelist` | `fid=0&courseId=<id>&classId=<id>&showNotStartedActive=0`；XHR 头 | `data.activeList[]`：`activeType` `2`=签到、`74`=签退、`77`=AI实践、`42`=练习、`19`=作业、`35`=任务、`43`=投票 |
| 任务引擎入口 | `GET https://mobilelearn.chaoxing.com/v2/apis/active/getData` | `DB_STRATEGY=DEFAULT&courseId=<cid>&classId=<clid>` | 闯关作业与 AI 实践入口；用 `cli.py tasks` 读取 |
| 任务引擎详情 | `GET https://task.chaoxing.com/api/v1/middlePageApi/jumpStudyPlanList` → `POST /userStudyTask/getTaskSpeedOfProgress`、`POST /userStudyPlan/getGroupData`、`POST /userStudyPlan/getPlanDataByGroupId`、`POST /userStudyPlan/getToStudyUrl`、`GET /userStudyPlan/getUserStandard` | `taskId=<id>&moocClassId=<clid>` → `encryTaskUserId=<enc>`、`encryptPlanId=<enc>` | 动态遍历分组、锁态、解锁条件、完成率与达标项；`getToStudyUrl?encryptPlanId=...&encryTaskUserId=...&studyJumpType=0&isInterface=false` 可纯 HTTP 直取未开始 AI 实践的 `publishRelationUuid` 直链 |
| AI 实践信息 | `GET mooc2-ans/ai-evaluate/v2/answer/answer-data-json`、`load-data`；`GET /ai-ans/ai-evaluate/v2/scene-chat/models` | `courseid`、`clazzid`、`cpi`、`publishRelationUuid` | 返回标题、时间窗、`reachStandard`、`answerCount`/`remainAnswerCount`（已发起/剩余）、`scoreCount`/`remainScoreCount`（已评分/剩余，启动页展示值）、`notAllowPaste`、未提交草稿（`recordStatus=0`、`recordUuid`、`answerUuid`、`messages[]`）与 `answerRecords` |

## 4. AI 助教工作台结构

- **入口**：侧栏 `AI助教`（`#nav_120899`）→ `mooc1.chaoxing.com/course-ans/ai/getStuAiWorkBench` → `<iframe id="customCIframe_aiAgent">` → `stuAiWorkBenchAgent`。
- **内置应用（非计分，勿与任务引擎 `situationalDialogue` 混淆）**：若课程无教师自定义智能体，则使用页面下方 `<li class="agentInfo" visiturl="...">` 平台内置应用：
  - **AI 陪练（`aiPracticeAssistant`，非计分）**：`mooc2-ans.chaoxing.com/mooc2-ans/qbank-ai/aiPracticeAssistant`（流式接口 `POST /ai-ans/chatStream` SSE `data:`）。**仅用于自由练习，不计入 AI 实践 4% 成绩**；计分任务必须从 `open-module --tab tasks` 进入 `situationalDialogue`。
    - 初始屏：`textarea#practiceTextarea` + `span.practiceBtn`（`开始练习`）。
    - 会话屏：UEditor `UE.getEditor('midTextarea')`（iframe `#ueditor_0`）+ `span.enterBtn`（`发送`）；此时 `.practiceBtn` 文案变为 `结束陪练`，自动化须**优先判定 `enterBtn`/`#ueditor_0`**。
    - 消息节点：`.midArea` 下生成题 `.questionWrap.questionDiv`、加载态 `.questionWrap.loadingDiv` / `.aiThinkingWrap`、用户 `.userAnswer`、AI `.aiAnswerWrap` / `.askQuestionWrap`（按计算样式过滤隐藏节点 `.aiScore`/`.answerWrong`）。
    - **核验提醒**：AI 陪练干扰项偶有概念混淆（如 `DI`/`DS`/`S`），以本地官方文档与 QA 校验器为准。
  - **资料助手（`fanyazyk2`）**：`searchForMooc` → `/aizyk2mooc/frontv3/search`（`input.l_search_input`，右上角显示配额徽章）。
  - **AI 阅读助手（`ai-read/home`）** / **智能编写（`edit/ai-writing/s`）**。

## 5. 作业作答页与 AI 实践情景对话

> **四级授权口径（浏览器与 HTTP CLI 双端一致）**：
> - `READ`（`whoami`/`tasks`/`list`/`inspect`/`ai-practice-info`/`dialogue-history`）：只读免风险参数；
> - `DRAFT`（`dowork-upload`/`dowork-save-draft`/`work-save-draft`/`ai-prefill`/`dialogue-prefill`/`work-prefill`/`work-attach`）：统一必须传 **`--confirm-draft`**（缺省退出码 `2`，仅暂存不发送/不提交）；
> - `SEND`（`ai-send` 与 **`dialogue-send`**）：双端统一必须同时传 `--auto-send --ack-risk`；
> - `SUBMIT`（`dialogue-submit`）：必须同时传 `--confirm-submit --ack-risk`。
> **严禁无人值守自动提交作业/考试/签到或结束对话评分。**

### 5.1 未提交作业作答页（`mooc2/work/dowork`）
- **DOM**：题块 `.questionLi.singleQuesId[typename][data="<qid>"]`（勿用 `.TiMu`）；题型 `#answertype<qid>`（`4`=简答）；编辑器 `UE.getEditor("answer<qid>")`（iframe `#ueditor_0`）。
- **附件上传**：隐藏域 `#uploadEnc`、`#uploadTimeStamp`、`#userId`、`#uploadtype`；工具栏 `#edui70.edui-for-attachment_new`。
  - `POST https://mooc1.chaoxing.com/upload-ans/ueditorupload/attachment?uploadtype=work&source=1&enc2=<uploadEnc>&t=<uploadTimeStamp>&uid=<userId>`（multipart 字段 `upfile`，上限 500MB，禁止 `.html`/`.gif`，支持 `.edx`/`.eddx`/`.xlsx`）。
  - 返回 `{"state":"SUCCESS","url":"...?objectId=<objId>","original":"<filename>","fileType":".<ext>","size":<bytes>}` 后插入 `insertCloud.html` 的 `<iframe class="attach-iframe" module="insertAttach" ...>`。
- **暂存 / 提交**：「暂时保存」为 `a.fl[onclick="saveWork();"]`（`#submitForm.action`，`pyFlag=1`，仅存草稿）；「提交」`a.completeBtn.fl[onclick="submitValidate();"]` 弹窗 `#workpop`（`#popok`），超限弹 `.verify-mask`，**须由本人确认点击**。

### 5.2 AI 实践情景对话（`mooc2-ans-vue/situationalDialogue` / `/ai-evaluate/v2/answer`，计分 4%）
- **入口区分与纯 HTTP 直链解析**：该入口位于课程**任务引擎**（计入总评 4%），区别于非计分的 `AI助教 -> AI陪练`（`aiPracticeAssistant`）。未开始的任务在 `getPlanDataByGroupId` 中的 `hyperLink` 与 `score.aiPublishRelationUuid` 均为空，但每条 plan 都自带 `encryptPlanId`；**首选纯 HTTP 调用 `POST https://task.chaoxing.com/userStudyPlan/getToStudyUrl?encryptPlanId=<encryptPlanId>&encryTaskUserId=<encryTaskUserId>&studyJumpType=0&isInterface=false`** 直接拿到 `data.url`（含 `publishRelationUuid`），无需启动浏览器或 CDP。`cli.py ai-practice-info --course <课> [--plan <名>]` 与 `dialogue-init/send/submit --course` 均已内置该纯 CLI 解析并输出无 `cpi` 的脱敏可复用直链。
- **降级与硬性熔断规则**：仅当 `getToStudyUrl` 与 `ai_publish_uuid` 均拿不到直链，或连续失败 **2 次**时，必须**立刻停手**，提示运行 `chaoxing_copilot.py open-module --course <课程> --tab tasks` 或请用户在浏览器点开任务并复制 `situationalDialogue` 完整 URL 传给 `--url`。**严禁猜 UUID（如拿 `external_data_id`/`plan_id` 拼接）、严禁 CDP 注入 Cookie、严禁下载或抓取前端 JS 逆向！**
- **路由**：`/situationalDialogue`（`button.start-button`）→ `/situationalDialogue/chat`。
- **DOM**：`textarea.input-textarea`（`notAllowPaste=1` 时 Co-Pilot 走 CDP `Input.insertText`）、`button.send-button`、`.message-list .message-row`（`.message-bubble--ai`/`.message-bubble__markdown`、`.message-bubble--user`、`.message-bubble__loading`）；`button.finish-button` **绝不自动点击**。
- **HTTP 接口（Cookie + `aiEnc`）**：
  - 只读：`GET /mooc2-ans/ai-evaluate/v2/answer/answer-data-json`、`load-data`、`GET /ai-ans/ai-evaluate/v2/scene-chat/models`。
  - 初始化：`POST /mooc2-ans/ai-evaluate/v2/answer/init`（form：`courseid`、`clazzid`、`cpi`、`publishRelationUuid`、`scene`）→ `{"data":{"recordUuid":"...","answerUuid":"...","picPreviewPrefix":"..."},"status":true}`；`dialogue-init --reuse-active` 可在 `recordStatus=0` 时直接复用未提交草稿而不新增消耗。
  - 单轮对话（SSE）：`POST /ai-ans/ai-evaluate/v2/scene-chat?<query>`（query：`courseId`、`clazzId`、`cpi`、`aiEnc`、`recordUuid`、`isPreview=0`、`isUseJson=true`、可选 `modelId`；form：`userMessage`、可选 `attachment` JSON `[objectId,...]`）。实际流帧为 `data:{"type":"text","content":"..."}`（`data:` 后无空格，首尾各带一帧 `content:""`，无 `[DONE]` 哨兵）。
  - 草稿恢复：未提交会话由 `load-data` 返回 `recordStatus=0`、`recordUuid`、`answerUuid` 与完整 `messages[]`（每项含 `role`/`messageId`/`content`）；启动页点击 `button.start-button` 会跳转 `/situationalDialogue/chat` 并恢复该草稿，不重复调用 `/answer/init`。
  - 自然对话门禁（双端统一）：发送前可跑 `cli.py dialogue-check-style --text "<草稿>" --phase opening|middle|closing [--strict-style] [--json]`；`dialogue-send` 亦支持 `--phase`（默认 `middle`，强制「接上轮 + 具体举例 + 1 个追问」两拍推进，推荐 60–260 字，规范见 [`../qu-ai-wei/db-practicum-adaptation.md`](../qu-ai-wei/db-practicum-adaptation.md#5-超星-ai-对话学生口吻规范)）、`--strip-markdown` 与 `--strict-style`。
  - 结束评分（**仅人类确认后**）：`POST /mooc2-ans/ai-evaluate/v2/answer/submit`（form：`courseid`、`clazzid`、`cpi`、`recordUuid`）→ `EventSource` 订阅 `GET /ai-ans/ai-evaluate/v2/evaluate/stream?courseId=...&clazzId=...&cpi=...&aiEnc=...&recordUuid=...&isPreview=0&useJsonScheme=true`（事件：`message`/`status`/`step`/`file`；实测 `message` 帧包裹在 `{"type":"text","content":"..."}` 中，`parse_evaluate_stream_sse` 已自动解包还原 `totalScore`/`points`/`summary`）。

## 6. 分工与排障

- 只读查询走 `scripts/chaoxing/cli.py`（默认请求间隔 `1.0s`；302 回登录页时重跑 `sync-cookies`）。
- 签名页与 AI 交互走托管浏览器 + [`chaoxing_copilot.py`](../browser/managed-browser.md)。
- 改版排障：`homework-detail --save-html /tmp/debug.html` 或 `chaoxing_copilot.py ai-inspect`。
