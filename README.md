# BlogFeeds-Ecosystem

面向独立开发者的本地优先技术资产与 Micro SaaS 商业机会发现引擎（目标）。当前支持 **92 个独立技术博客** RSS 增量采集、SQLite 与正文提取；机会/资产/模式/Web 尚未实现。

> 当前 P0/P0.5/P1/P2-A/P2-B.0 已完成，P2-B Task1–7 已完成；P2-C/G2 待实现，真实正文评测集未完成。
> 需求见 [PRD](docs/PRD.md) 与 [产品规格](docs/OPPORTUNITY_ENGINE_SPEC.md)，下一步见 [ROADMAP](docs/ROADMAP.md)。

## 快速开始

```bash
# 1) 安装（锁定依赖，含开发工具）
uv sync --locked --extra dev
#    或一键初始化：bash scripts/setup.sh

# 2) 自检
.venv/bin/python feed.py doctor --json

# 3) 采集（并发 8，自动增量入库）
.venv/bin/python feed.py fetch

# 4) 查询
.venv/bin/python feed.py runs list --json
.venv/bin/python feed.py articles list --new --json
.venv/bin/python feed.py sources health --json
.venv/bin/python feed.py export --format markdown

# legacy 用法（Markdown 产物）仍然可用
.venv/bin/python feed.py --date 2026-06-19        # 指定日期
.venv/bin/python feed.py --chain direct           # 只用直连
.venv/bin/python feed.py --build-raw --date 2026-06-19   # 只重建派生文件（离线）
```

> `--chain node_rotate` 已废弃（ClashX 集成在 P0.5 移除），见
> [docs/adr/ADR-001-remove-clashx.md](docs/adr/ADR-001-remove-clashx.md)。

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
config/sources.yaml                # 唯一权威信源配置（92 源）
config/acquisition.yaml            # 并发/超时/重试参数
data/blogfeeds.db                  # SQLite（运行/尝试/文章/版本，gitignored）
data/raw/<h[:2]>/<sha256>.xml      # 原始响应（内容寻址，gitignored）
data/exports/                      # legacy 路径产物：index.json/combined_raw/<folder>/Daily（gitignored）

legacy/                            # 历史数据（受版本控制，只读）
├── MANIFEST.json                  # 迁移前 sha256 清单
├── feeds.opml index.json combined_raw_2026-06-19.md
└── sources/<folder>/{index.md,Daily/summary_*.md}
```

仓库根目录**不再**有 `{blog}/` 目录、`index.json` 或 `combined_raw_*.md`；
92 个重复的 `crawler.py` 已在 P2-A 删除（证据见 `docs/evidence/P2/crawler-removal.json`）。

数据契约（含 SQLite schema）见 [docs/DATA_MODEL.md](docs/DATA_MODEL.md)。

## 架构

```
feed.py → blogfeeds.cli ─┬─ fetch  → application.fetch_service.IngestionRunner
                         │              ├─ domain.sources.SourceRegistry (config/sources.yaml)
                         │              ├─ acquisition.service.AcquisitionService（并发/预算/重试）
                         │              │     ├─ acquisition.async_http.AsyncHttpClient（逐跳 SSRF）
                         │              │     ├─ domain.url_policy / acquisition.{retry,feedparse,normalize}
                         │              │     └─ acquisition.state → storage.sqlite_state
                         │              └─ storage.repository（文章身份/版本/观察，单写者事务）
                         └─ legacy → legacy_pipeline.core → acquisition/fetchers → combined/index
```

* 默认网络模式 **DIRECT**，不依赖任何代理软件（`docs/adr/ADR-001`）。
* 有界并发（全局 8 / 每主机 2）、指数退避、ETag/304 条件请求。
* SSRF 防线：scheme 白名单、私网/回环/元数据拒绝、**每一跳重定向重新校验**。
* 详情见 [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) 与
  [docs/ACQUISITION_SPEC.md](docs/ACQUISITION_SPEC.md)。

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
.venv/bin/python -m pytest -q               # 全量 pytest（实际数量以本次输出为准）
.venv/bin/python scripts/reproduce_p0.py    # P0 缺陷探针（期望 10/10 ABSENT）
.venv/bin/python scripts/mutation_check.py  # 变异验证（期望 9/9）
bash scripts/verify_p1.sh --clean           # 完整验收 → docs/evidence/regression-results.md
.venv/bin/python scripts/live_audit.py      # 真实 92 源审计（手动，需要网络）
.venv/bin/python scripts/benchmark.py       # 基准与故障注入
```

CI：`.github/workflows/ci.yml`（secret-scan / lint / mypy / pytest 3.9+3.11+3.12 / CLI 契约 / 本地端到端）。
已于 2026-12-14 在 GitHub Actions 实跑并通过（run `49240886926`，10/10 job `success`），
逐 job 结论与复验命令见 [`docs/evidence/ci-run.md`](docs/evidence/ci-run.md)。

## 依赖

| 依赖 | 版本 | 用途 |
|------|------|------|
| Python | ≥ 3.9 | 运行时（3.9.6 / 3.11 实测） |
| aiohttp | ≥ 3.9, <4 | 采集引擎与 `direct` fetcher |
| feedparser | ≥ 6.0, <7 | Feed 解析 |
| pyyaml | ≥ 6.0, <7 | 读取 `config/*.yaml` |
| uv | 最新 | 依赖锁定与安装 |
| curl | 系统（可选） | 仅 `proxy_curl` 使用；`direct` 不需要 |

依赖唯一权威是 `pyproject.toml` + `uv.lock`（`requirements.txt` 已在 P2-A 删除）。

## 文档

| 文档 | 内容 |
|------|------|
| [docs/PRD.md](docs/PRD.md) | 需求、目标、验收标准 |
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | 分层、设计决策 |
| [docs/DATA_MODEL.md](docs/DATA_MODEL.md) | 全部数据契约 |
| [docs/ROADMAP.md](docs/ROADMAP.md) | P0–P5 阶段、现状与 exit gate |
| [docs/SECURITY.md](docs/SECURITY.md) | 威胁模型、凭据处置 |
| [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md) | 安装/运行/测试/数据目录/故障排查 |
| [docs/ACQUISITION_SPEC.md](docs/ACQUISITION_SPEC.md) | 采集行为规范（状态机/并发/重试/SSRF） |
| [docs/phases/P0.md](docs/phases/P0.md) | P0 交付报告 |
| [docs/phases/P0.5.md](docs/phases/P0.5.md) | ClashX 移除交付报告 |
| [docs/phases/P1.md](docs/phases/P1.md) | P1 交付报告 + Gate G1 核对 |
| [docs/gotchas.md](docs/gotchas.md) | 已知陷阱清单（条目以文件内的 G 编号为准，不在此处计数） |
| [docs/AGENT_HANDOFF.md](docs/AGENT_HANDOFF.md) | 交接说明（新 Agent 从这里开始） |
| [docs/evidence/](docs/evidence/) | 真实命令与退出码证据 |

历史资料已移入 [docs/archive/](docs/archive/)（每份带"已取代"banner，不追改）：
`ARCHITECTURE_DESIGN.md`、`RSS_CRAWLER_SCHEMA.md`、`BlogFeeds-系统分析报告.md`、
`开发记录_2026-06-19.md`、`AI_ERA_TOOLCHAIN.md`、`USER-GUIDE.md`。

## License

Internal tool. Not for redistribution.
