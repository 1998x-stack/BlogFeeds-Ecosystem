# P1 基线审计（BEFORE）

| 项 | 值 |
|---|---|
| 仓库 | `/Users/x/Desktop/codes/BlogFeeds-Ecosystem` |
| 基线 SHA | `eaf22be9937f18480aeef16ff4fa193d51dcc69c`（分支 `p0/ci-docs`） |
| `origin/main` | `811a86a5b405a0810f44086cf605667536e1c4d3`（落后 5 个提交） |
| 远程 `p0/*` 分支 | 无（全部为本地分支） |
| 开放 PR | 0 |
| 工作树 | clean |
| 测试 | 109 passed |
| Python | 3.9.6（系统）/ 3.11.18（.venv） |

## 进场时的问题清单（实测）

| 类别 | 发现 | 证据 |
|------|------|------|
| ClashX 运行时集成 | `node_rotate` fetcher、4 个配置项、4 个环境变量、`defaults read` 依赖、`USER-GUIDE` 整章 | `grep -rn 'clash\|node_rotate'` 命中 33 个文件 |
| 未使用依赖 | `curl-cffi`、`aiohttp-socks` 声明但**全仓 0 调用点** | `grep -rn 'curl_cffi\|aiohttp_socks' src/ tests/` 为空 |
| 信源事实来源 | `feeds.opml` 与 92 个 `index.md` 双写，已漂移 1 处（antirez.com http/https） | `registry.url_drift()` |
| 无领域模型 | 信源以裸字符串传递；无 `enabled`、无稳定 ID | `src/blogfeeds/registry.py` |
| 无 URL 安全策略 | Feed URL / 重定向 / OPML 导入均无 scheme 或 SSRF 校验 | 无 `url_policy` 模块 |
| 串行采集 | 逐源串行、无重试、无条件请求 | `core.run_async` 循环 |
| 无持久化 | 只有 Markdown 产物，无运行/尝试/文章记录 | 无 `db/` 模块 |
| 新 CLI 缺失 | 只有 `--date/--chain/--build-raw/--list-*` | `cli.py` |

## 已完成的 P0 项（进场前即 VERIFIED）

D1–D9 与 BF-001..BF-010 在 P0 已修复，`scripts/reproduce_p0.py` 进场时输出
`10/10 ABSENT`、`scripts/mutation_check.py` `9/9`（见 `docs/evidence/fixed-repro.md`）。
本轮不重复实现，但每次提交都重跑这两项以防回归。
