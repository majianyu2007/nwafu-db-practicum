# 本地低上下文知识检索与引用规范（`scripts/kb/search_kb.py`）

BM25 检索引擎，按切片精准召回规范、课堂笔记与第 6 版教材并返回紧凑引用。

## 一、层级与权重

| 层级 | 默认启用 | 权重 | 来源 |
|---|---:|---:|---|
| `p0`（`official`） | 是 | `1.45×` | `references/practicum-requirements/README.md`、`references/official-docs/*.md` |
| `p1`（`notes`） | 是 | `1.25×` | `references/course-notes/README.md`（§3 口径 `1.32×`）与 18 篇课堂笔记（跳过 `00-课堂笔记索引.md`） |
| `p2`（`textbook`） | 是 | `1.00×` | `references/textbook/chapters/*.md`（逐页锚定 `book p.M`；前置目录 `0.55×`） |
| `ops` | 否（`--include-ops`） | `0.90×` | `edraw`、`oracle`、`qa`、`typst`、`ppt`、`qu-ai-wei`、`chaoxing-api`、`browser`、`render`、`install.md`、`workspace.md` |

## 二、检索命令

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

口径优先级：`p0` > `p1` > `p2`。
