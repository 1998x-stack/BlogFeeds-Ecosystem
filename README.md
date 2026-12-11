# BlogFeeds-Ecosystem

抓取 **92 个独立技术博客** 的 RSS，每天生成每源摘要、合并产物与元数据索引。

> 当前状态：**Phase 0（工程基线）完成**。下一步见 [docs/ROADMAP.md](docs/ROADMAP.md)。

## 快速开始

```bash
# 1) 安装（锁定依赖，含开发工具）
uv sync --extra dev

# 2) 检查环境
.venv/bin/python feed.py --version
.venv/bin/python feed.py --list-sources     # 92 个信源
.venv/bin/python feed.py --list-fetchers

# 3) 抓取（默认北京时间当天）
.venv/bin/python feed.py

# 4) 其它常用用法
.venv/bin/python feed.py --date 2026-06-19        # 指定日期
.venv/bin/python feed.py --chain direct           # 只用直连
.venv/bin/python feed.py --build-raw --date 2026-06-19   # 只重建派生文件（离线）
.venv/bin/python feed.py --deterministic          # 输出可字节级复现
```

兼容入口：`python3 feed.py ...` 与 `python3 -m blogfeeds ...` 等价（前者会自动把
`src/` 加入 `sys.path`，未安装包时也能跑）。

## 退出码

| 码 | 含义 |
|----|------|
| 0 | 成功（合法空 Feed 也算成功） |
| 2 | 命令行用法错误 |
| 3 | 配置错误 |
| 4 | 部分信源失败 |
| 5 | 全部信源失败 |
| 6 | 内部错误 |

参数错误**一定发生在任何写入之前**，不会污染历史数据。

## 产出

```
{blog}/
├── index.md                       # 信源元数据（事实来源）
├── Daily/summary_{date}.md        # 每源每日摘要（≤10 条）
└── crawler.py                     # 历史遗留脚本，已不再被流水线调用
combined_raw_{date}.md             # 当天全部摘要的合并
index.json                         # 元数据索引（统计绑定 run_date）
```

数据契约见 [docs/DATA_MODEL.md](docs/DATA_MODEL.md)。

## 架构

```
feed.py → blogfeeds.cli → blogfeeds.core → registry / fetcher(s) / storage → combined / index
                                              ↓
                                   feedparse（唯一合法性判定）
                                   curl_transport（唯一 curl 实现）
```

* 默认网络模式 **DIRECT**，不依赖任何代理软件（见 `docs/adr/ADR-001-remove-clashx.md`）。
* fetcher 可插拔，统一 `(settings, session)` 构造、`async def fetch()` 接口。
* 一次运行只创建一个 `aiohttp.ClientSession`，退出时保证关闭。
* 详情见 [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)。

## 配置

全部通过环境变量，模板见 [.env.example](.env.example)。真实凭据只写进 `.env`
（已被 `.gitignore` 忽略）。

| 变量 | 默认 | 说明 |
|------|------|------|
| `BLOG_FEEDS_BASE_DIR` | 仓库根 | 数据根目录 |
| `BLOG_FEEDS_LOG_LEVEL` | `INFO` | `DEBUG/INFO/WARNING/ERROR` |
| `BLOG_FEEDS_LOG_FORMAT` | `text` | `text` / `json` |
| `BLOG_FEEDS_HTTP_TIMEOUT` | `15` | 单请求超时（秒） |
| `BLOG_FEEDS_HTTP_PROXY` | 空（直连） | 出站代理 |
| `BLOG_FEEDS_MAX_ENTRIES_PER_SUMMARY` | `10` | 每源每日条目上限 |
| `BLOG_FEEDS_STRICT_FEED_VALIDATION` | `1` | 损坏 Feed 判失败 |
| `BLOG_FEEDS_DETERMINISTIC` | `0` | 固定 `generated_at` |

## 开发

```bash
.venv/bin/ruff check . && .venv/bin/ruff format --check .
.venv/bin/mypy
.venv/bin/python -m pytest -q            # 109 个用例，全离线（本地 HTTP server）
.venv/bin/python scripts/reproduce_p0.py # P0 缺陷探针
.venv/bin/python scripts/mutation_check.py
bash scripts/verify_p0.sh --clean        # 完整验收，生成 docs/evidence/gate-commands.md
```

CI：`.github/workflows/ci.yml`（secret-scan / lint / mypy / pytest 3.9+3.11+3.12 / CLI 契约 / 本地端到端）。

## 依赖

| 依赖 | 版本 | 用途 |
|------|------|------|
| Python | ≥ 3.9 | 运行时（3.9.6 / 3.11 实测） |
| aiohttp | ≥ 3.9, <4 | `direct` fetcher |
| feedparser | ≥ 6.0, <7 | Feed 解析 |
| uv | 最新 | 依赖锁定与安装 |
| curl | 系统（可选） | 仅 `proxy_curl` 使用；`direct` 不需要 |

`requirements.txt` 为遗留文件，仅作兼容；依赖以 `pyproject.toml` + `uv.lock` 为准。

## 文档

| 文档 | 内容 |
|------|------|
| [docs/PRD.md](docs/PRD.md) | 需求、目标、验收标准 |
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | 分层、设计决策 |
| [docs/DATA_MODEL.md](docs/DATA_MODEL.md) | 全部数据契约 |
| [docs/ROADMAP.md](docs/ROADMAP.md) | P0–P5 规划与 exit gate |
| [docs/SECURITY_MODEL.md](docs/SECURITY_MODEL.md) | 威胁模型、凭据处置 |
| [docs/phases/P0.md](docs/phases/P0.md) | Phase 0 交付报告 |
| [docs/gotchas.md](docs/gotchas.md) | 21 条已知陷阱 |
| [docs/AGENT_HANDOFF.md](docs/AGENT_HANDOFF.md) | 交接说明（新 Agent 从这里开始） |
| [docs/evidence/](docs/evidence/) | 真实命令与退出码证据 |

历史资料（保留，不再作为运行期依据）：`ARCHITECTURE_DESIGN.md`、`RSS_CRAWLER_SCHEMA.md`、
`BlogFeeds-系统分析报告.md`、`开发记录_2026-06-19.md`、`AI_ERA_TOOLCHAIN.md`、`USER-GUIDE.md`。

## License

Internal tool. Not for redistribution.
