# zlibrary-cli

[English](README.md) | **简体中文**

已在 [skills.sh](https://www.skills.sh/naecoo/zlibrary-cli) 收录 — 安装：`npx skills add naecoo/zlibrary-cli`。

![CI](https://github.com/naecoo/zlibrary-cli/actions/workflows/ci.yml/badge.svg)

> 从 Z-Library 检索、查看详情、下载图书的命令行工具，同时打包成可直接被 AI Agent 调用的 skill。

按关键词就能检索，不必先有书籍链接；登录走 API 网关，**不需要过验证码**：

```bash
zlib login -e you@example.com            # 走 API 网关，纯 HTTP，无浏览器
zlib search "钱的第四维" --lang zh        # 搜索
zlib get "钱的第四维" --format epub       # 搜索 + 自动挑选 + 下载
zlib download 25314781/aa05a1 -f pdf
```

---

## 特性

- 🔎 **检索**：标题 / 作者 / ISBN，支持语言、格式、年份、排序、翻页
- ⚡ **纯 HTTP**：登录、搜索、详情、下载直链全部走站点的 `/eapi` JSON 接口，通常 <1s 返回，不启动浏览器
- 🧱 **分层容错**：API 网关（`zlib.li`、`z-library.ec` 等）被拒时自动切换下一个网关；正文站有人机验证墙（DiamWall）时降级为真实浏览器，并提示你点一次
- 📦 **格式选择**：`--format epub|pdf|mobi|…`，自动列出可用格式；下载后嗅探文件头纠正错误后缀
- 🧾 **可脚本化**：全部命令支持 `--json`（stdout 只有 JSON），退出码语义化（0 成功 / 2 未找到 / 3 未登录 / 4 被墙 / 5 下载失败 / 6 缺 Chromium / 7 配置错误）
- 🤖 **Agent skill**：附带 `SKILL.md`，AI 直接知道该跑哪条命令、怎么读 JSON

## 工作原理

站点分成两层，本项目按层使用：

```text
                      ┌──────────────────────────────┐
  zlib login  ───────►│ API 网关  zlib.li / *.ec      │  纯 HTTP，无人机验证
  zlib search         │  /eapi/user/login            │  → 返回 remix_userid/key
  zlib info     ─────►│  /eapi/book/search           │
  zlib download       │  /eapi/book/{id}/{hash}/file  │  → 一次性下载直链
                      └──────────────────────────────┘
                                     │ 直链在正文站
                                     ▼
                      ┌──────────────────────────────┐
                      │ 正文站  z-library.sk / 1lib.sk│  人机验证墙（DiamWall）
                      │  httpx 直连 → 被墙则开浏览器   │  只需人工过一次
                      └──────────────────────────────┘
```

下载直链是**一次性 URL**：用 `remix-userid` / `remix-userkey` 请求头 + cookie 直接 GET 即可，不需要点页面按钮。只有当直链所在正文站要求人机验证时，才退回浏览器（`--browser`）。

## 安装

```bash
git clone <this-repo> zlibrary-cli && cd zlibrary-cli

uv sync                        # 或: pip install -e .
uv tool install --editable .   # 让 zlib 进 PATH（可选）
uv run playwright install chromium   # 仅在需要浏览器兜底时用到
```

要求 Python ≥ 3.10。没有 `uv` 也可以用 venv + `pip install -e .`。

## 快速开始

```bash
# 0) 没有账号？先注册（邮箱验证码流程，同样不需要浏览器）
zlib register -e you@example.com       # 发验证码到邮箱 → 输入验证码 → 直接登录

# 1) 登录（推荐：非交互，无需浏览器）
zlib login -e you@example.com          # 密码会提示输入；也可 -p 直接给
zlib login                             # 想手动在浏览器里登录时用这个

# 2) 搜索
zlib search "designing data-intensive applications" --lang en --ext epub --limit 5

# 3) 下载（ref 支持四种写法，见下）
zlib download 1234567/abcdef --format epub -o ~/Books

# 4) 一条命令：搜索 + 挑选最匹配 + 下载
zlib get "认知觉醒" --format epub
```

### 书籍引用（ref）的四种写法

```text
1234567/abcdef                                     ← 搜索结果里的 ref（最稳）
https://z-library.sk/book/1234567/abcdef/title     ← 完整书籍 URL
https://zlib.li/book/oDvlxJJEO6/title.html         ← 短 token URL
oDvlxJJEO6                                          ← 纯 token
```

`info` / `formats` 用的是**公开元数据接口**，不登录也能查；`search` 和 `download` 需要登录。

## 命令参考

| 命令 | 说明 |
| --- | --- |
| `zlib register [-e 邮箱] [--name] [-p 密码] [--code 验证码] [--browser]` | 注册新账号（邮箱验证码；`--browser` 走浏览器） |
| `zlib login [-e 邮箱] [-p 密码] [--browser] [--refresh] [--cookie-file f]` | 登录（默认 API 方式）/ 浏览器登录 / 校验会话 / 导入 storage_state |
| `zlib logout` | 删除本地会话 |
| `zlib whoami` | 账号信息 + 今日剩余下载额度 |
| `zlib search <query> [--limit --page --lang --ext --year-from --year-to --order]` | 检索 |
| `zlib info <ref> [--no-formats]` | 详情（含可用格式） |
| `zlib formats <ref>` | 只列可用格式 |
| `zlib download <ref> [--format -f] [--out -o] [--name -n] [--force] [--dry-run] [--browser]` | 下载 |
| `zlib get <query> [--format] [--pick N] [--yes] [--out]` | 搜索 + 挑选 + 下载 |
| `zlib domains [--probe]` | 列出 API 网关与正文镜像；`--probe` 逐个探测是否可直接用（非验证墙） |
| `zlib config show \| set <key> <value> \| path` | 配置 |
| `zlib doctor` | 环境、网关、账号自检 |

所有命令都支持 `--json` / `-j`、`--domain`、`--verbose`。

### JSON 输出示例

```bash
$ zlib search "sre" --limit 1 --json
{
  "query": "sre",
  "page": 1,
  "total": 87,
  "per_page": 1,
  "books": [
    {
      "id": "1234567",
      "hash": "abcdef",
      "ref": "1234567/abcdef",
      "title": "Site Reliability Engineering",
      "authors": ["Niall Richard Murphy"],
      "author": "Niall Richard Murphy",
      "year": "2016",
      "language": "english",
      "extension": "epub",
      "filesize": "3.4 MB",
      "rating": "4.6",
      "url": "https://z-library.sk/book/1234567/abcdef"
    }
  ]
}
```

```bash
$ zlib download 1234567/abcdef --json
{"path": "/Users/me/Downloads/zlibrary/Site Reliability Engineering (Niall Richard Murphy) [2016].epub",
 "bytes": 3563211, "extension": "epub", "skipped": false, "book": {...}}
```

### 退出码

| 码 | 含义 | 建议 |
| --- | --- | --- |
| 0 | 成功 | — |
| 2 | 未找到 | 换关键词 / 放宽过滤 |
| 3 | 未登录 | `zlib login -e <邮箱>` |
| 4 | 被反爬拦截 | `zlib login --browser --headed`，或 `zlib download <ref> --browser` |
| 5 | 下载失败 | 换 `--format`（先 `zlib formats <ref>`） |
| 6 | 未安装 Chromium | `playwright install chromium` |
| 7 | 配置错误 | `zlib config show` |

## 配置

配置文件 `~/.zlibrary/config.json`（`ZLIBRARY_HOME` 可改目录）：

| 键 | 默认 | 说明 |
| --- | --- | --- |
| `api_host` | 自动 | 当前 API 网关 |
| `api_hosts` | `zlib.li,z-library.ec,article.sk,articles.sk` | 网关候选 |
| `domain` | `z-library.sk` | 正文镜像（页面与下载直链） |
| `formats` | `epub,pdf,mobi,…` | 默认格式优先级 |
| `download_dir` | `~/Downloads/zlibrary` | 下载目录 |
| `search_limit` | `20` | 默认每页条数 |
| `order` | `popular` | `popular` / `date_created` / `date_updated` |
| `timeout` | `60` | 请求超时（秒） |
| `retries` | `3` | 传输中断后的重试次数（每次重新取直链并续传） |
| `browser_wait` | `180` | 浏览器兜底时，等待人工过验证墙的秒数 |
| `proxy` | — | 例：`http://127.0.0.1:7890`、`socks5://127.0.0.1:9050` |

```bash
zlib config set formats epub,pdf
zlib config set api_host zlib.li
ZLIBRARY_DOMAIN=z-lib.gs zlib search "test"     # 临时覆盖正文镜像
```

敏感文件：`~/.zlibrary/session.json`（cookie + token，权限 600）、`~/.zlibrary/browser_profile/`（浏览器指纹）。

## 作为 AI Skill 使用

仓库根目录的 `SKILL.md` 就是 skill 定义，所以这个仓库本身也是一个 Agent Skill。直接从 registry 安装：

```bash
npx skills add naecoo/zlibrary-cli             # 只装到当前项目
npx skills add naecoo/zlibrary-cli -g          # 全局，自动识别已装的 agent
```

安装会把整个工程（含 `scripts/zlib`）一起拷贝过去，所以即使 `zlib` 不在 PATH 上也能用。也可以手工软链：

```bash
ln -s "$PWD" ~/.pi/agent/skills/zlibrary       # pi
ln -s "$PWD" ~/.claude/skills/zlibrary         # Claude Code
```

安装后直接说：

```text
帮我找《钱的第四维》并下载 epub
搜一下 "database internals"，把评分最高的那本下载下来
```

Agent 会调用 `zlib search --json` → 解析 `ref` → `zlib download <ref> --json`。
若包没装进 PATH，skill 目录里的 `scripts/zlib` 会用 `uv run` 启动。

## 常见问题

**登录失败 / 密码错误？** 密码里含特殊字符时用交互式 `zlib login -e you@example.com`（会隐藏输入）。也确认账号能在网页端登录。

**网关连不上会怎样？** 自动轮换到下一个网关，并把可用的那个写进配置（下次启动直接用）。zlib.li 这类网关偶尔会整体不可达，轮换是常态，不用手动改。

**搜索报 `Access denied`？** 说明 token 失效：`zlib login --refresh` 重新校验；仍失败就重新登录。

**下载被墙（exit 4）？** 直链所在正文站要求人机验证。运行 `zlib download <ref> --browser`，在弹出的窗口里点一次验证即可；之后同一会话内会复用。

**镜像打不开？** `zlib domains --probe` 会逐个探测（`usable` / `walled`）；登录成功时也会自动把 `domain` 切到探测可用的那个。`zlib domains` 查看网关与正文镜像，`zlib config set domain <域名>` 或 `zlib config set api_host <网关>`。需要代理时 `zlib config set proxy http://127.0.0.1:7890`。

**没有账号？** `zlib register -e 你的邮箱`：站点用两步邮箱验证（`/papi/.../send-code` 发码 → `/rpc.php` 校验建号），注册成功即自动登录并保存会话。注意 `@example.com` 这类保留/一次性域名会被拒绝；收不到验证码就换邮箱或用 `--browser` 在网页里注册。

**不登录能用吗？** `zlib info` / `zlib formats` 可以（公开元数据）；`search` / `download` 需要登录。

**同一格式有多个文件怎么办？** 站点的 `/formats` 会返回同一本书的多份上传（例如 4 个 EPUB、4 个 PDF，大小不同）。默认取站点排序里的第一个；想选别的先用 `zlib formats <ref>` 看大小。

**下载到一半断了？** 会自动重试：每次重新申请一次性直链，已下载的字节用 `Range` 续传（服务器不支持就从头下），默认 3 次，可用 `--retries 5` 加大。三次都失败会保留 `.part` 文件。

**额度用完？** `zlib whoami` 查看剩余额度，免费账号每日约 10 本。

**搜索明明有书却没结果？** 去掉 `--lang` / `--ext`，或换 `--order newest`；接口异常时会自动回退到 HTML 页面解析。

**能离线测试吗？** `uv run pytest` —— 56 个离线单测，不访问站点、不需要账号。

## 安全

凭据只存在 `~/.zlibrary/`（权限 600/700），密码不落盘，无遥测。漏洞请走私密通道：见 [SECURITY.md](SECURITY.md)。

## 免责声明

本项目仅用于技术学习与个人已获授权内容的管理。请遵守当地法律与版权规定，支持正版阅读。作者不对使用者的行为承担责任。

## License

MIT
