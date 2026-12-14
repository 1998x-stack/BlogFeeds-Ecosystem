# DEVELOPMENT — 开发、运行与故障排查

> 本文档取代根目录的 `USER-GUIDE.md`（原文见
> [`docs/archive/USER-GUIDE.md`](archive/USER-GUIDE.md)）。
> 术语与数据契约见 [`DATA_MODEL.md`](DATA_MODEL.md)，分层见 [`ARCHITECTURE.md`](ARCHITECTURE.md)。

## 1. 安装

```bash
uv sync --locked --extra dev     # 锁定版本安装运行时 + 开发工具（ruff/mypy/pytest）
```

* **依赖权威是 `pyproject.toml` + `uv.lock`**，仓库内不再有 `requirements.txt`。
  改依赖必须 `uv lock` 并把 `uv.lock` 一起提交，否则 CI 的 `uv sync --locked` 会失败。
* 也可以直接跑 `bash scripts/setup.sh`：检查 Python/uv/curl、安装依赖、统计信源数。
* Python 下限 **3.9**；3.9 兼容性由 pytest 在 3.9 上实跑保证，不靠类型检查推断
  （mypy 的 `python_version` 是 3.10，因为新版 mypy 不再支持 3.9 目标）。

## 2. 运行

三个入口等价：`python3 feed.py …`、`python3 -m blogfeeds …`、安装后的 `blogfeeds …`
（`feed.py` 会先把 `src/` 注入 `sys.path`，未装包也能跑）。

```bash
python3 feed.py doctor --json                      # 自检：配置 / DB / 可写性
python3 feed.py fetch                              # 全量采集 + 增量入库（并发 8）
python3 feed.py fetch --source simonwillison-net   # 只抓一个源
python3 feed.py fetch --retry-failed               # 只重试历史失败的源
python3 feed.py runs list --json                   # 运行记录
python3 feed.py articles list --new --json         # 本次新发现的文章
python3 feed.py sources list                       # 列出 92 个信源
python3 feed.py sources validate --json            # 校验 config/sources.yaml
python3 feed.py sources health --json              # 每源状态 / 连续失败次数
python3 feed.py export --format markdown           # 导出文章
python3 feed.py stats --json                       # 数据库统计
```

legacy Markdown 产物（迁移前的流水线，代码在 `src/blogfeeds/legacy_pipeline/`）：

```bash
python3 feed.py --date 2026-06-19                    # 指定日期（会真实抓取，写入 data/exports/）
python3 feed.py --build-raw --date 2026-06-19        # 只重建 combined_raw + index.json（离线）
python3 feed.py --chain direct,proxy_curl            # 指定 fetcher 链
```

> `--date` 只决定**写到哪一天**，抓到的仍是**当前** Feed 内容，不是"回到那天"。
> `--chain node_rotate` 已废弃（ClashX 集成在 P0.5 移除），见 `adr/ADR-001-remove-clashx.md`。

**`blogfeeds serve`（Web/API）目前不存在**：HTTP API 与 Web Workspace 属于 P3-C / P3-D，
计划见 [`docs/superpowers/plans/`](superpowers/plans/)。在那之前不要按本文档以外的说明
尝试启动服务。

### fetcher 链

按顺序尝试，一个成功即停止。

| 优先级 | 策略 | 原理 | 状态 |
|--------|------|------|------|
| 1 | `direct` | aiohttp 直连（默认） | 已实现 |
| 2 | `proxy_curl` | 子进程 curl，可走 `BLOG_FEEDS_HTTP_PROXY` | 已实现 |
| 3 | `rsshub` | RSSHub 桥接 | 占位，`is_available()` 返回 False 被跳过（无计划归属，占位实现；见 ROADMAP「现在明确没有的东西」） |
| 4 | `html_parse` | 从首页 HTML 发现 Feed | 占位，同上（无计划归属，占位实现） |

代理只走环境变量：`BLOG_FEEDS_HTTP_PROXY=http://host:port`。默认 **DIRECT**，
不需要任何代理软件；系统不需要任何凭据。全部环境变量见 [`.env.example`](../.env.example)。

## 3. 测试与质量门禁

```bash
.venv/bin/python -m pytest -q                    # 全量（全离线，打到进程内 HTTP server）
.venv/bin/ruff check . && .venv/bin/ruff format --check .
.venv/bin/mypy
.venv/bin/python scripts/reproduce_p0.py         # P0 缺陷探针，期望 10/10 ABSENT
.venv/bin/python scripts/mutation_check.py       # 变异验证，期望 9/9
bash scripts/verify_p0.sh                        # 全套验收 → docs/evidence/gate-commands.md
bash scripts/verify_p1.sh                        # 全套验收 → docs/evidence/regression-results.md
```

测试约定（踩坑细节见 [`gotchas.md`](gotchas.md) §5）：

* 测试**从不**访问真实网络；`tests/conftest.py::FixtureServer` 提供 valid / empty /
  truncated / atom / notafeed 五个 fixture，本地 server 必须显式放行 `127.0.0.1`。
* 没有 pytest-asyncio：async 测试用 `asyncio.run(_coro())` 包裹。
* `filterwarnings = ["error"]`：第三方 warning 会让测试失败，这是刻意的。
* CLI 通过子进程测试真实退出码，因此 `cli.py` 的覆盖率显示 0% 属正常。

### CI（GitHub Actions）

CI 与上面那套本地命令是**两份独立的东西**：本地全绿不保证 CI 绿（理由与实例见
[`gotchas.md`](gotchas.md) G43）。

* 配置：`.github/workflows/ci.yml`（10 个 job：secret-scan / ruff ×2 / mypy / pytest ×3 /
  CLI 契约 / 本地端到端 / P1 契约）。
* 状态：**已验证**——2026-12-14 在 GitHub Actions 实跑并通过（run `49240886926`，HEAD `dda104f`，
  10/10 job `success`）。逐 job 结论、注解与可复验命令见 [`evidence/ci-run.md`](evidence/ci-run.md)。
* 刻意**不进** CI 的：`scripts/live_audit.py`（真实网络）与 `scripts/benchmark.py`（性能），
  两者仍需人工跑并写入 `docs/evidence/`。

## 4. 数据目录

| 路径 | 内容 | 是否入库 |
|------|------|----------|
| `config/sources.yaml` | **唯一权威**信源配置（92 源） | ✅ |
| `config/acquisition.yaml` | 并发/超时/重试/上限参数 | ✅ |
| `data/blogfeeds.db` | SQLite（运行/尝试/文章/版本） | ❌ gitignored |
| `data/raw/<h[:2]>/<sha256>.xml` | 原始响应（内容寻址） | ❌ gitignored |
| `data/exports/` | legacy 路径产物（`index.json`、`combined_raw_*.md`、`<folder>/Daily/summary_*.md`） | ❌ gitignored |
| `legacy/` | 历史数据：`feeds.opml`、`index.json`、`combined_raw_*.md`、`sources/<folder>/{index.md,Daily/summary_*.md}` | ✅（受版本控制，只读） |
| `legacy/MANIFEST.json` | 历史文件 sha256 清单（完整性守卫） | ✅ |

* `data/` 是纯运行期产物：`rm -rf data/` 只丢缓存，历史数据在 `legacy/` 里不会丢。
* `legacy/` 是**历史资产**：不修改、不删除、不参与 lint（见 `tests/test_legacy_assets.py`）。
* 想从历史资产重建信源配置：`python3 scripts/migrate_sources.py --write`（幂等）。

## 5. 故障排查

| 现象 | 原因 / 处理 |
|------|-------------|
| 很多源抓不到 | 网络现实（受限网络下境外站点不可达）。设 `BLOG_FEEDS_HTTP_PROXY`、或部署到境外 VPS。失败会按 `http_error`/`timeout`/`network_error`/`not_a_feed`/`malformed` 分类，不笼统说"失败" |
| 某源"没抓到东西"但退出码 0 | `EMPTY`（合法空 Feed）算**成功**。看 `report.entries_written` 或 summary 正文，别用退出码判断 |
| `combined_raw` / `index.json` 没生成 | 保护行为：当天没有任何 summary 时不写文件，避免用空内容覆盖历史（`WARNING combined.skipped`） |
| `--chain node_rotate` 报"参数已废弃" | 预期行为，见 `adr/ADR-001-remove-clashx.md` |
| `--retry-failed` 选不到任何源 | 依赖 `source_state.consecutive_failures`；`data/` 被清空后必然为空 |
| `doctor` 报找不到 `config/sources.yaml` | 从任意 cwd 运行都必须能找到它；`BLOG_FEEDS_BASE_DIR` 指向仓库根 |
| 根目录出现 `index.json` / `{blog}/` 目录 | 旧布局回流。跑 `python3 -m pytest tests/test_docs_governance.py tests/test_package_layout.py -q` 定位 |
| 想确认改动没污染历史数据 | `python3 -m pytest tests/test_legacy_assets.py -q`（sha256 清单比对） |

退出码：`0` 成功（含合法空 Feed）/ `2` 用法错误 / `3` 配置错误 / `4` 部分失败 /
`5` 全部失败 / `6` 内部错误。参数错误一定发生在任何写入之前。
