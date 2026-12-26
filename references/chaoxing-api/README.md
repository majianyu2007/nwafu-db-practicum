# 超星学习通 API 集成指南 (`chaoxing-api`)

本文档面向西北农林科技大学（NWAFU）数据库实践/实训报告工作流，整理并适配了上游开源项目 [`LIXIYAN01/chaoxing-api`](https://github.com/LIXIYAN01/chaoxing-api) 的接口规范、认证与 Cookie 复用机制、常见学习通实训数据抓取流程，以及配套零外部依赖 Python CLI 工具（[`scripts/chaoxing/`](../../scripts/chaoxing/)）。

> **上游归属与声明**
> - 上游仓库：<https://github.com/LIXIYAN01/chaoxing-api>（MIT License，核查版本 `bbec913`）
> - 本目录文档与 `scripts/chaoxing/` 工具仅用于**只读**查询个人课程、实践任务要求、截止时间、题目/评阅反馈与下载课程附件，辅助撰写与核对个人实验/实训报告。
> - **严禁**用于自动化答题、代刷、绕过登录/验证码风控或任何违反学术诚信与平台服务条款的行为。

---

## 1. 架构概览与运行环境

### 1.1 超星学习通平台架构特征

1. **服务端渲染 HTML 为主**：超星学习通并非纯 JSON SPA，绝大多数接口返回完整 HTML 页面或 HTML 片段，需要结构化解析。
2. **多子域名分工**：认证、课程列表、课程主页/作业/考试、统计成绩、讨论区、课堂活动、媒体附件分别部署在不同子域，需通过跨 `.chaoxing.com` 域的共享 Cookie 会话访问。
3. **动态 `enc` 模块令牌**：每次访问课程主页时，服务端在隐藏 `<input>` 字段中动态签发 32 位十六进制令牌（`enc`、`workEnc`、`examEnc`、`openc` 等）。令牌**按模块隔离且不可长期缓存复用**，每次查询子模块前都应先刷新课程主页上下文。

### 1.2 域名清单

| 域名 | 用途 | 备注 |
|------|------|------|
| `passport2.chaoxing.com` | 登录认证、个人账号页 | 支持手机号登录、学校单位/SSO 跳转 |
| `mooc2-ans.chaoxing.com` | 课程列表、新版课程资料 | `i.chaoxing.com` 下的旧课程列表接口返回 404，必须走此域名 |
| `mooc1.chaoxing.com` | 课程主页、作业列表/详情、考试列表、AI 工作台、`ananas` 附件状态 | 核心业务域名 |
| `stat2-ans.chaoxing.com` | 综合成绩、学习统计 | 部分统计/图谱子页可能返回 403 |
| `groupweb.chaoxing.com` | 课程讨论区 | 需课程主页 `bbsid` + `enc` |
| `mobilelearn.chaoxing.com` | 课堂活动（签到、投票等只读列表） | 需 `fid` |
| `i.chaoxing.com` | 个人空间主页 | 登录后默认落地页 |
| `p.ananas.chaoxing.com` / `d0.ananas.chaoxing.com` | 附件与媒体 CDN | 作业/资料中的 PDF、DOCX、SQL、图片 |

### 1.3 本地运行时要求

- **本仓库配套脚本 (`scripts/chaoxing/`)**：仅使用 **Python 3.10+ 标准库**（`urllib.request`、`http.cookiejar`、`html.parser`、`socket`、`json`、`re`），**无需修改系统 Python 或 `pip install` 第三方包**即可直接运行。
- **可选上游原版脚本依赖**：若需直接运行上游仓库中的独立脚本（如 `chaoxing_extract.py` 导出 `.xlsx`），可使用 `uv` 临时隔离环境运行，避免污染系统 Python：
  ```bash
  uv run --with requests --with pycryptodome --with openpyxl python3 <script.py>
  ```

---

## 2. 认证与 Cookie 获取流程（推荐与受控浏览器配合）

### 2.1 方案 A：从受控浏览器同步 Cookie（NWAFU 首选）

高校学生账号（含西北农林科技大学统一身份认证/机构账号、扫码登录、短信验证码或触发滑块风控的账号）通常无法或不适合使用明文密码接口直连。本技能推荐的认证链路为：

1. 用户在受控浏览器窗口中手动完成超星学习通登录（支持单位账号 SSO 如 NWAFU `fid=2298` / `https://nwsuaf.fanya.chaoxing.com/portal`、学习通 App 扫码、手机号密码等任意官方方式，**绝不绕过验证码或登录门禁**）。
2. 受控浏览器（由 `scripts/browser/launch_managed_browser.sh` 启动）在本地暴露 Chrome DevTools Protocol（CDP，默认 `http://127.0.0.1:9222`，并将实际端口写入 `$HOME/.nwafu-db-practicum/browser-state.json`）。
3. `scripts/chaoxing/cli.py sync-cookies` 自动读取 `$HOME/.nwafu-db-practicum/browser-state.json`（或 `--cdp-url` / `NWAFU_CDP_URL`），通过纯标准库本地 WebSocket 客户端调用 CDP `Storage.getCookies`（必要时回退 `Network.getAllCookies`），读取当前浏览器中所有 `.chaoxing.com` Cookie（含 `HttpOnly` 的 `_uid`、`UID`、`JSESSIONID`、`vc3`、`uf`、`_d`、`route`、`fid` 等），以 `0600` 权限保存到：
   ```text
   $HOME/.nwafu-db-practicum/chaoxing-cookies.json
   ```
4. 后续所有纯 HTTP API 请求自动加载该 Cookie 文件，并优先使用 **HTTPS** 请求超星各子域名，确保浏览器中带 `Secure` 标志的 Cookie 正常携带。

**常用命令**：
```bash
# 自动读取 $HOME/.nwafu-db-practicum/browser-state.json 并同步 Cookie
python3 scripts/chaoxing/cli.py sync-cookies

# 或从 scripts/browser/cdp_client.py 直接管道导入
python3 scripts/browser/cdp_client.py cookies --domain chaoxing.com --format json \
  | python3 scripts/chaoxing/cli.py import-cookies --from-file -

# 若受控浏览器使用其他端口（如 9223）
python3 scripts/chaoxing/cli.py sync-cookies --cdp-url http://127.0.0.1:9223

# 验证登录态是否有效（返回 _uid 与账户页摘要）
python3 scripts/chaoxing/cli.py whoami
```

### 2.2 方案 B：手工导入 Cookie（备用）

若浏览器未开启 CDP，可导出 Cookie JSON、Netscape `cookies.txt` 或浏览器请求头中的 `Cookie:` 字符串导入：
```bash
python3 scripts/chaoxing/cli.py import-cookies --from-file /path/to/cookies.txt --format netscape
python3 scripts/chaoxing/cli.py import-cookies --cookie-header "_uid=...; vc3=...; JSESSIONID=..."
```

### 2.3 方案 C：上游 AES-CBC 手机号密码登录（仅限无风控的普通账号）

上游 `chaoxing-api` 逆向记录的直连登录参数如下（仅在用户明确提供凭证且非校内 SSO 时作为备选）：

- **前置请求**：`GET https://passport2.chaoxing.com/login?loginType=1&newversion=true&fid=-1&refer=http%3A%2F%2Fi.chaoxing.com`
- **登录请求**：`POST https://passport2.chaoxing.com/fanyalogin`
- **加密算法**：AES-128-CBC，Key = `u2oh6Vu^HWe4_AES`（16 字节），IV = 同 Key，PKCS7 填充，Base64 输出。
- **表单字段**：`fid=-1`、`uname=AES(手机号)`、`password=AES(密码)`、`refer=http%3A%2F%2Fi.chaoxing.com`、`t=true`、`forbidotherlogin=0`。
- **成功判定**：返回 JSON `{"status": true}` 且 Cookie 含 `_uid`。

`scripts/chaoxing/cli.py login` 支持通过环境变量 `CHAOXING_PHONE` / `CHAOXING_PASSWORD` 登录（优先使用 `pycryptodome`，缺失时自动调用本机 `openssl enc -aes-128-cbc`），**脚本绝不打印明文密码或敏感 Cookie**。

---

## 3. 核心 API 接口与解析规范

| 模块 | 方法与 URL | 关键参数 / 请求头 | 响应与解析要点 |
|------|------------|-------------------|----------------|
| 账号信息 | `GET https://passport2.chaoxing.com/mooc/account` | 会话 Cookie | HTML，含姓名、学号、学校等信息，用于验证登录态 |
| 课程列表 | `GET https://mooc2-ans.chaoxing.com/visit/courses/list` | `v={ms}&rss=1&start=0&size=500` | 同时返回**进行中与已结束**课程；须用配对正则同时提取 `stucoursemiddle` 链接与课程 `<span title="...">`，并按 `(courseId, classId)` 去重（避免分别匹配导致课程名错位） |
| 课程主页 | `GET https://mooc1.chaoxing.com/visit/stucoursemiddle` | `courseid={cid}&clazzid={clid}` | 提取 `<input type="hidden">`（`courseid`/`courseId`、`clazzid`/`classId`、`cpi`、`enc`、`workEnc`、`examEnc`、`openc`、`fid`、`bbsid`、`userId`）与侧边栏 `data-url` |
| 作业列表 | `GET https://mooc1.chaoxing.com/mooc2/work/list`（或主页 `title="作业"` 的 `data-url`） | `courseId`、`classId`、`enc={workEnc}`；Header：`X-Requested-With: XMLHttpRequest` + `Referer` | HTML 片段；每个 `<li data="{detail_url}" aria-label="作业名 ; 状态">` 包含完整详情 URL（含 `workId`、`answerId`、单项 `enc`），内部常含截止/剩余时间元素 |
| 作业详情 / 实训任务书 | `GET <detail_url>`（如 `/mooc-ans/mooc2/work/task` 或 `/mooc-ans/work/doHomeWorkNew`） | URL 自带 `courseId`、`classId`、`cpi`、`workId`、`answerId`、`enc` | 已提交/已批阅作业含 `div.questionLi`（题型 `colorShallow`、题干 `qtContent`、选项 `ul.mark_letter li.workTextWrap`、学生答案 `stuAnswerContent`、正确答案 `rightAnswerContent`、得分 `totalScore`、标记 `marking_dui/cuo/bandui`）；未提交的实训/报告作业同时包含任务要求正文与附件链接 / `objectid` |
| 答题记录 | `GET https://mooc1.chaoxing.com/mooc-ans/mooc2/work/answer-list` | `courseId`、`classId`、`cpi`、`workId`、`answerId`、`enc` | 历次提交记录与总分 |
| 附件元数据解析 | `GET https://mooc1.chaoxing.com/ananas/status/{objectid}` | `Referer: https://mooc1.chaoxing.com/` | 返回 JSON，包含 `filename`、`size`、`download`（直链）等字段，用于下载作业/资料内嵌附件 |
| 考试列表 | `GET https://mooc1.chaoxing.com/exam-ans/mooc2/exam/exam-list` | `courseId`、`classId`、`enc={examEnc}`；Header：`X-Requested-With: XMLHttpRequest` | HTML 片段，包含考试名称、状态与时间 |
| 课程资料 | `GET https://mooc2-ans.chaoxing.com/mooc2-ans/coursedata/stu-datalist` | `courseid`、`clazzid`、`cpi`、`ut=s` | 尝试解析资料列表与 `objectid`；部分课程由前端 JS 动态构造，失败时改用受控浏览器查看 |
| 综合成绩 | `GET https://stat2-ans.chaoxing.com/stat2/overall-score/stu-score` | `courseid`、`clazzid`、`cpi`、`ut=s` | HTML 页面，含各项权重与综合成绩 |
| 课程讨论区 | `GET https://groupweb.chaoxing.com/course/topic/topicList` | `courseId`、`clazzid`、`bbsid`、`cpi`、`enc` | HTML 页面，含教师公告/答疑帖 |
| 课堂活动 | `GET https://mobilelearn.chaoxing.com/page/active/stuActiveList` | `courseId`、`classId`、`fid` | 只读课堂活动列表 |

### 3.1 课程主页常见隐藏字段

```text
courseid / courseId   课程 ID
clazzid  / classId    班级 ID
cpi                   平台用户课程标识
enc                   课程级通用动态加密串
workEnc               作业列表专用加密串
examEnc               考试列表专用加密串
openc                 章节模块加密串
oldenc                旧版兼容加密串
fid                   学校/机构 ID
bbsid                 讨论区 ID
cfid                  课程分类 ID
userId                当前用户 ID
heardUt               用户角色（s=学生, t=教师）
```

---

## 4. NWAFU 数据库实践报告常用工作流

以下为本技能读取数据库课程任务书、截止时间和附件的标准步骤：

### 步骤 1：同步受控浏览器登录态并检查账户

```bash
python3 scripts/chaoxing/cli.py sync-cookies
python3 scripts/chaoxing/cli.py whoami
```

### 步骤 2：定位「数据库」相关课程

```bash
python3 scripts/chaoxing/cli.py courses --filter 数据库
# 或导出全部课程 JSON
python3 scripts/chaoxing/cli.py courses --json --out /tmp/chaoxing-courses.json
```

### 步骤 3：查看该课程的实践作业、状态与截止时间

```bash
# --course 支持课程名关键词模糊匹配，也支持直接传 courseId
python3 scripts/chaoxing/cli.py homeworks --course 数据库

# 仅看未完成/待交任务
python3 scripts/chaoxing/cli.py homeworks --course 数据库 --todo-only
```

### 步骤 4：读取某次实训/实验任务要求、题目与附件清单

```bash
# 按课程 + 作业名称关键词（或 workId）读取
python3 scripts/chaoxing/cli.py homework-detail \
  --course 数据库 \
  --work 实践 \
  --json --out /tmp/practicum-task.json

# 或直接使用 homeworks 输出中的 detail_url
python3 scripts/chaoxing/cli.py homework-detail \
  --url "<detail_url>" \
  --save-html /tmp/practicum-task.html
```

输出会同时给出：
- `questions`：若页面含 `questionLi` 题目块，提取题型、题干、选项、答案、得分与解析；
- `prompt_text`：清洗后的任务书/评分要求纯文本（适用于无选择题的开放式实训报告任务）；
- `attachments`：页面内提取到的附件直链与 `ananas` `objectid` 列表。

### 步骤 5：下载任务书/模板/数据集附件

```bash
# 通过 ananas objectid 下载（自动解析真实文件名）
python3 scripts/chaoxing/cli.py download --objectid "<objectid>" --dir ./materials

# 或直接通过附件 URL 下载（自动附带学习通 Cookie 与 Referer）
python3 scripts/chaoxing/cli.py download --url "<download_url>" --dir ./materials
```

### 步骤 6：检查讨论区补充通知或考试安排

```bash
python3 scripts/chaoxing/cli.py exams --course 数据库
python3 scripts/chaoxing/cli.py materials --course 数据库
```

---

## 5. 已知限制与浏览器回退策略

1. **JS 动态渲染模块**：章节树（`zj`: `/mooc2-ans/mycourse/studentcourse`）、部分课程的资料页（`zl`: `/mooc2-ans/coursedata/stu-datalist`）以及 `stat2-ans.chaoxing.com/study-data/index` 等页面依赖前端 JS 或额外 Referer/签名，纯 HTTP 请求可能返回空列表或 `403`。遇到此类情况时，直接切回受控浏览器页面查看 DOM 或下载。
2. **未提交的富文本/附件作业提交**：本工具严格保持**只读**，不自动提交作业。数据库实训报告编译为 PDF 并自检后，由用户在受控浏览器中人工复核并上传提交。
3. **频率限制与会话过期**：
   - 批量遍历多门课程时，`ChaoxingClient` 默认保留 `1.0s` 以上的请求间隔，避免触发限流。
   - 若接口重定向回 `passport2.chaoxing.com/login` 或提示 `enc` 失效，请确认受控浏览器登录态未过期，再重新执行 `sync-cookies`。
4. **编码与输出**：所有文件输出强制使用 UTF-8，复杂结果建议配合 `--json --out <path>` 落盘后再由工具读取，避免终端截断。
