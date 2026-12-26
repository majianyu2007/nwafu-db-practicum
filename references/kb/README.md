# 本地低上下文知识检索引擎与引用规范（`references/kb/`）

`scripts/kb/search_kb.py` 是纯 Python 3 标准库、零依赖、跨平台的 BM25 知识检索引擎，用于在极小上下文预算内精确定位实训规范、课堂笔记与第 6 版教材条目，并直接生成可粘贴的紧凑引用。

## 一、知识层级与权威权重

| 层级 | 默认启用 | 权重 | 收录来源 |
|---|---:|---:|---|
| `p0`（`official`） | 是 | `1.45×` | `references/practicum-requirements/README.md`、`references/official-docs/*.md`（4 份官方文档 + 4 节教学视频） |
| `p1`（`notes`） | 是 | `1.25×` | `references/course-notes/README.md`（§3 Oracle 19c 口径 SSOT `1.32×`）与 18 篇课堂笔记（跳过重复索引 `00-课堂笔记索引.md`） |
| `p2`（`textbook`） | 是 | `1.00×` | `references/textbook/chapters/*.md`（《数据库系统概论（第6版）》20 个章节文件，逐页锚定 `book p.M`；前置目录 `0.55×`） |
| `ops` | 否（`--include-ops`） | `0.90×` | `edraw`、`oracle`、`qa`、`typst`、`ppt`、`qu-ai-wei`、`chaoxing-api`、`browser`、`render`、`install.md`、`workspace.md` |

## 二、Agent 低上下文检索命令

**默认不要整篇读取 `references/course-notes/` 或 `references/textbook/chapters/`**；优先执行以下检索命令：

```bash
# 1. 跨 p0/p1/p2 检索（默认 top 5，单条摘录严格 <= 450 字符）
python3 scripts/kb/search_kb.py "DFD 父子平衡" --top 4 --max-chars 320

# 2. 限定层级：all | p0/official | p1/notes | p2/textbook | ops
python3 scripts/kb/search_kb.py "3NF 无损连接" --tier textbook --top 3
python3 scripts/kb/search_kb.py "ORA-04091 触发器" --tier notes --top 3

# 3. 同时检索工具操作文档（edraw/oracle/qa/typst/ppt/qu-ai-wei 等）
python3 scripts/kb/search_kb.py "GBK 编码 乱码" --include-ops --top 3

# 4. 结构化 JSON 输出（适合脚本或精准消费）
python3 scripts/kb/search_kb.py "exp imp 导入导出" --json

# 5. 仅展开命中切片或精确行号（不加载整文件）
python3 scripts/kb/search_kb.py --expand p1-0123
python3 scripts/kb/search_kb.py --read "references/official-docs/practicum-videos.md:L18-L35"

# 6. 查看索引统计 / 强制重建
python3 scripts/kb/search_kb.py --stats
python3 scripts/kb/search_kb.py --rebuild --stats
```

> **缓存机制**：索引默认缓存于 `$HOME/.nwafu-db-practicum/kb-index.json`（可通过 `NWAFU_KB_INDEX` 覆盖），每次调用自动比对源文件 `mtime_ns` 与字节大小，源文件变动时自动毫秒级重建，**绝不写入仓库目录**。

## 三、强制参考依据引用协议（Mandatory Reference Citation Protocol）

凡是基于本地知识库回答规范要求、DFD/E-R/3NF 判定、Oracle 19c 语法排错或教材定义时，回复末尾或对应要点旁**必须附上 `search_kb.py` 返回的 `引用` 字段**（紧凑格式，不编造页码或行号）：

- 实训规范：`实训规范 · 逻辑与物理结构设计 (references/practicum-requirements/README.md#L35-L48)`
- 官方视频：`官方视频 1.3 · 数据流程图绘制 (references/official-docs/practicum-videos.md#L28-L44)`
- 课堂笔记：`课堂笔记 第11周 · 3NF与模式分解 (references/course-notes/数据库原理与应用/<file>.md#L58-L76)`
- 教材章节：`《数据库系统概论（第6版）》Ch06 p.186 (references/textbook/chapters/ch06-关系数据理论.md#L120-L138)`

口径优先级：`p0`（实训规范/官方文档）> `p1`（NWAFU 课堂 Oracle 19c 口径）> `p2`（教材通用理论）。
