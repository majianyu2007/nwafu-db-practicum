# `scripts/chaoxing/` — 超星学习通零依赖 CLI 工具集

本目录提供与 [`LIXIYAN01/chaoxing-api`](https://github.com/LIXIYAN01/chaoxing-api) 接口对齐、且原生支持受控浏览器 CDP Cookie 同步的只读辅助脚本。

## 文件说明

| 文件 | 作用 |
|------|------|
| `cdp_cookies.py` | 纯 Python 标准库 CDP WebSocket 客户端与 Cookie 存取模块（支持从 `127.0.0.1:9222` 同步 `.chaoxing.com` Cookie，也支持 JSON / Netscape `cookies.txt` / `Cookie:` 请求头导入） |
| `client.py` | `ChaoxingClient` 核心客户端：课程列表、课程动态 `enc` 提取、作业列表与截止时间、任务要求/题目解析、`ananas` `objectid` 附件解析与下载、考试/资料查询 |
| `cli.py` | 命令行入口，可直接供本技能或用户调用 |

## 依赖说明

- 仅依赖 **Python 3.10+ 标准库**，无需修改系统 Python 或 `pip install` 任何第三方包。
- 可选备选命令 `login`（AES-CBC 手机号密码登录）优先使用 `pycryptodome`，未安装时自动回退到本机 `openssl` CLI；日常推荐直接使用受控浏览器登录后执行 `sync-cookies`。

## 常用命令

```bash
# 1. 从受控浏览器同步登录态（自动读取 $HOME/.nwafu-db-practicum/browser-state.json，回退 127.0.0.1:9222）
python3 scripts/chaoxing/cli.py sync-cookies

# （或直接通过管道从 scripts/browser/cdp_client.py 导入）
python3 scripts/browser/cdp_client.py cookies --domain chaoxing.com --format json \
  | python3 scripts/chaoxing/cli.py import-cookies --from-file -

# 2. 验证登录态
python3 scripts/chaoxing/cli.py whoami

# 3. 查询课程列表（支持关键词过滤）
python3 scripts/chaoxing/cli.py courses --filter 数据库

# 4. 查看课程作业与截止时间
python3 scripts/chaoxing/cli.py homeworks --course 数据库

# 5. 获取具体实训任务要求与附件列表
python3 scripts/chaoxing/cli.py homework-detail --course 数据库 --work 实践 --json --out /tmp/task.json

# 6. 下载任务附件
python3 scripts/chaoxing/cli.py download --objectid <objectid> --dir ./materials
```

详细接口文档、DOM 规范与已知限制请参阅 [`references/chaoxing-api/README.md`](../../references/chaoxing-api/README.md)。
