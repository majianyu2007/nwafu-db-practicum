# 本地低上下文知识检索与引用规范（`scripts/kb/search_kb.py`）

BM25 检索引擎，按切片精准召回规范、课堂笔记与第 6 版教材并返回紧凑引用。

## 一、层级、权重与检索元数据

| 层级 | 默认启用 | 权重 | `source_type` | `authority_tier` | 来源 |
|---|---:|---:|---|---|---|
| `p0`（`official`） | 是 | `1.45×` | `practicum_requirement` / `official_doc` / `official_video` | `p0_official` | `references/practicum-requirements/README.md`、`references/official-docs/*.md` |
| `p1`（`notes`） | 是 | `1.25×` | `course_note_ssot` / `course_note` | `p1_course_note` | `references/course-notes/README.md`（§3 口径 `1.32×`）与 18 篇课堂笔记（跳过 `00-课堂笔记索引.md`） |
| `p2`（`textbook`） | 是 | `1.00×` | `textbook` | `p2_textbook` | `references/textbook/chapters/*.md`（逐页锚定 `book p.M`；前置目录 `0.55×`） |
| `ops` | 否（`--include-ops`） | `0.90×` | `ops_reference` | `ops_tool` | `edraw`、`oracle`、`qa`、`typst`、`ppt`、`qu-ai-wei`、`chaoxing-api`、`browser`、`render`、`install.md`、`workspace.md` |

每条检索命中额外返回权威性元数据：`source_type`、`authority_tier`、`scope`（适用范围）、`updated_or_edition`（更新日期或版次）。

**冲突覆盖顺序**：`用户提供的最新教师通知 > config/course.yaml 与内置官方要求（p0）> 课堂笔记（p1）> 教材（p2）`；工作区真实文件优先于内置样例。如教师有最新变更通知，以最新通知为准。

## 二、分级检索策略与命令

- **必检**：老师提交要求、每表行数、阶段硬红线、课堂 Oracle 规范。
- **按需检索**：3NF 范式/关系理论、E-R 规范、`exp`/`imp` 导入导出细节。
- **免检**：JSON 语法修复、PPT 字号/标题调整、局部脚本排错、翻译/润色。同一任务内复用已检索依据。

**不要整篇读取 `references/course-notes/` 或 `references/textbook/chapters/`**，优先使用：

```bash
# 跨 p0/p1/p2 检索（默认 top 5，支持 --top-k 别名，单条摘录 <= 700 字符）
python3 scripts/kb/search_kb.py "DFD 父子平衡" --top 4 --max-chars 320

# 限定层级：all | p0/official | p1/notes | p2/textbook | ops
python3 scripts/kb/search_kb.py "3NF 无损连接" --tier textbook --top 3
python3 scripts/kb/search_kb.py "ORA-04091 触发器" --tier notes --top 3

# 含工具文档
python3 scripts/kb/search_kb.py "GBK 编码 乱码" --include-ops --top 3

# JSON 输出 / 展开切片 / 精确行范围
python3 scripts/kb/search_kb.py "exp imp 导入导出" --json
python3 scripts/kb/search_kb.py --expand p1-0123
python3 scripts/kb/search_kb.py --read "references/official-docs/practicum-videos.md:L18-L35"

# 统计 / 强制重建
python3 scripts/kb/search_kb.py --stats
python3 scripts/kb/search_kb.py --rebuild --stats
```

索引缓存于 `$HOME/.nwafu-db-practicum/kb-index.json`（可用 `NWAFU_KB_INDEX` 覆盖），按源文件 `mtime_ns` 与大小自动增量重建。

## 三、强制引用格式

基于知识库回答规范、DFD/E-R/3NF、Oracle 19c 语法排错或教材定义时，必须附上 `search_kb.py` 返回的 `引用`（不编造页码或行号）：

- 实训规范：`实训规范 · 逻辑与物理结构设计 (references/practicum-requirements/README.md#L35-L48)`
- 官方视频：`官方视频 1.3 · 数据流程图绘制 (references/official-docs/practicum-videos.md#L28-L44)`
- 课堂笔记：`课堂笔记 第11周 · 3NF与模式分解 (references/course-notes/数据库原理与应用/<file>.md#L58-L76)`
- 教材章节：`《数据库系统概论（第6版）》Ch06 p.186 (references/textbook/chapters/ch06-关系数据理论.md#L120-L138)`

口径优先级：`最新教师通知 > config/course.yaml 与 p0 > p1 > p2`（如教师有最新变更通知，以最新通知为准）。
