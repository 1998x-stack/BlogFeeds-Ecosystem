# gotchas — 已知问题、陷阱与"别踩"

> 按"会不会让人踩坑"排序。新增条目请写清：现象 → 根因 → 如何验证 → 现状。

## 1. 必须知道的三件事

### G1. 92 个 `crawler.py` **已在 P2-A 删除**，不得加回来
* 现象：历史上每个信源目录里都有一个能独立跑的 `crawler.py`，写"本地当天"的 summary。
* 已处置：它们与旧流水线逻辑重复、0 引用，P2-A 一次性删除，证据见
  `docs/evidence/P2/crawler-removal.json`；`tests/test_legacy_assets.py` 断言不再存在。
* 正确做法：用 `python3 feed.py fetch`（入库）或 `python3 feed.py --date YYYY-MM-DD`
  （旧 Markdown 产物）。想把 crawler 当工具用 = 重建一道平行实现，不要这么做。

### G2. `import blogfeeds` 不会自动注册 fetcher
* 现象：`list_fetchers()` 在未导入 `blogfeeds.acquisition.fetchers` 时返回空 dict。
* 处理：`list_fetchers()`/`get_fetcher()` 内部会惰性调用 `ensure_fetchers_loaded()`。
  自己写脚本时直接调用这两个函数即可，**不要**假设 `import blogfeeds` 已注册。

### G3. `legacy_pipeline.core.run()` 不能在已有事件循环里调用
* 现象：`RuntimeError: asyncio.run() cannot be called from a running event loop`。
* 原因：`run()` 是同步兼容包装，内部 `asyncio.run`。
* 处理：在 async 上下文（Jupyter、FastAPI）里改用 `await core.run_async(...)`；
  新代码优先走 `fetch`（`application/fetch_service.py`），它已经是 async 的。

## 2. 数据与语义陷阱

### G4. `--date` 只影响"写哪一天"，不会去抓历史
`feed.py --date 2026-01-01` 抓的是**当前** Feed 内容，只是文件名与统计口径记为 `2026-01-01`。
它不读取历史存档，也不是"回到那天"。真正的历史回填需要 P1 的 backfill 能力。

### G5. 空 Feed 是成功，不是失败
`FetchStatus.EMPTY` 属于 `SUCCESS_STATUSES`。如果看到某源"没有条目"却退出码 0，
那是设计如此。判断"有没有抓到东西"请看 `report.entries_written` 或 summary 内容，
不要看退出码。

### G6. `strict_feed_validation=1`（默认）会把"能解析但损坏"的 Feed 判失败
例如被 CDN 截断的 XML。若因此丢了有效源，可临时
`BLOG_FEEDS_STRICT_FEED_VALIDATION=0`——此时状态降级为 `OK`，但
`inspection.malformed=True` 仍会被记录。

### G7. `index.json` 里 `latest_date` 与 `run_date` 是两个东西
`run_date` 是**统计口径**（你请求的日期）；`latest_date` 是该信源**实际最新**的 summary 日期。
不要用 `latest_date` 判断"今天有没有抓到"。（legacy 路径的索引写在 `data/exports/index.json`，
`legacy/index.json` 是 2026-06-19 的归档副本。）

### G8. 没有当天 summary 时 `combined_raw` 不会生成（产物在 `data/exports/`）
这是**保护行为**：避免用空内容覆盖历史产物。日志会有
`WARNING combined.skipped reason=no_summaries`。

### G9. 没有**任何**历史 summary 时 `index.json` 不会生成
同一类保护。`index.json skipped: 仓库内没有历史 summary，拒绝用空数据覆盖`。

### G10. `--deterministic` 会把 `generated_at` 钉死为 `{run_date}T00:00:00+08:00`
它换来的是字节级可复现（CI 用它做 `cmp`）。想看真实生成时间就不要开它。

## 3. 环境与工具

### G11b. `--chain node_rotate` 会报"参数已废弃"
这是预期行为（不是 bug）。迁移方式见 `docs/adr/ADR-001-remove-clashx.md`。

### G11. `black`/`isort` 不要用
格式化与导入排序由 `ruff format` / `ruff check --fix` 负责，两套工具会互相打架。

### G12. mypy 的 `python_version` 是 3.10，但运行期下限是 3.9
新版 mypy 已不支持 `python_version = "3.9"`。3.9 兼容性由 **pytest 在 3.9 实际运行**保证
（`uv venv --python 3.9` 后 `pytest`），不是靠类型检查推断。
因此：禁止使用 3.10+ 才有的**运行期**语法（`match`、`X | Y` 注解以外的运行期用法、
`asyncio.timeout`、`tomllib`）。

### G13. 依赖唯一权威是 `pyproject.toml` + `uv.lock`
`requirements.txt` 已在 P2-A 删除（与 pyproject 重复）。改依赖必须 `uv lock` 并提交
`uv.lock`，否则 CI 的 `uv sync --locked` 会失败。安装用 `uv sync --locked --extra dev`
（不加 `--extra dev` 会把 ruff/mypy/pytest 从 `.venv` 里裁掉）。

### G14. 覆盖率里 `cli.py` 是 0%
CLI 通过**子进程**测试（真实退出码），coverage 不会跟踪子进程。这不是"没测"。

### G15. `docs/` 不参与 ruff，Markdown 里的代码块也不格式化
`extend-exclude` 里排除了 `docs` 与 `**/*.md`，避免重排历史文档正文。
因此文档里的示例代码**不会被自动校验**，写进文档的代码请手动跑一遍。

## 4. 安全

### G16. 系统不需要任何凭据（P0.5 起）
ClashX 节点轮换（连同它的 API secret）已在 P0.5 整体移除，见
`docs/adr/ADR-001-remove-clashx.md`。现在唯一与网络相关的配置是
`BLOG_FEEDS_HTTP_PROXY`（默认空 = 直连，不含凭据）。
`tests/test_clashx_removed.py` 会阻止它被悄悄加回来。

### G17. 公开仓库的历史里仍有旧凭据
工作树干净，但 `git log` 历史含旧值（该集成已下线，代码中不再有任何读取路径）。
处置见 `docs/SECURITY.md` §4。**轮换比改写历史更紧急**，且是否已轮换需所有者确认。

### G18. gitleaks 自定义规则与类型注解
`.gitleaks.toml` 的 `api_secret` 规则**要求值带引号**，否则会命中
`clash_api_secret: Optional[Secret]` 这类注解造成误报。改规则时请回归验证：
基线仓库应报 3 处，当前仓库应为 0 处。

## 5. 测试相关

### G19. 测试不使用真实网络
全部打到进程内 `127.0.0.1` 随机端口。`tests/conftest.py::FixtureServer` 提供
valid / empty / truncated / atom / notafeed 五种 fixture。加新 fixture 时注意：
**内容必须超过 200 字节**，否则会掩盖与字节长度相关的历史缺陷。

### G20. `asyncio.run` 直接写在测试里，没有 pytest-asyncio
为了减少依赖。写 async 测试时用 `asyncio.run(_coro())` 包裹。

### G21. `pytest` 配置把 warning 变成 error
`filterwarnings = ["error"]`。第三方库新增 warning 会导致测试失败——
这是刻意的，便于及早发现资源泄漏（如 `Unclosed client session`）。
如确需放行，请在 `pyproject.toml` 里精确忽略，不要全局关掉。

---

## 6. P1（采集引擎 / 持久化）新增陷阱

### G22. `feed_url` / `source_id` 在配置与数据库里都是唯一键
同一 URL 出现两次会让 `sources validate` 直接失败（不是静默去重）。
基准脚本因此给每个 fixture 源加 `?i=N` 区分——这是**有意**的摩擦，防止配置里
出现"看起来两个源、其实一个地址"。

### G23. 私有地址在**测试**里要显式放行（CLI 是双重开关）
`UrlPolicy` 默认拒绝 `127.0.0.1`。测试本地 server 必须：
* 代码内：`UrlPolicy(allowed_hosts=["127.0.0.1"])`（**只放行这一个主机**）；
* CLI：`--allow-private-networks` **并且** `BLOG_FEEDS_ENV=test`（缺一即退出码 2，
  生效时 stderr 有显眼的"警告"）。`tests/conftest.py::run_cli` 与
  `tests/test_cli_fetch.py::cli` 已默认带上该标记；要验证"非测试环境被拒"，
  传 `extra_env={"BLOG_FEEDS_ENV": ""}` 覆盖。

单独一个 `--allow-private-networks` 曾经就能关掉全部 SSRF 检查（P1 复审缺陷 I6），
它现在是测试专用能力，不构成生产开关：**不要**再给它加别的默认开启路径。

### G24. `elapsed_ms` 不含排队时间
只统计真实请求耗时。若把信号量等待算进去，并发基准会被排队时间污染
（P1 开发时踩过：p50 一度显示 15s，其实是排队）。

### G25. 非法 Feed 绝不能写入新 ETag
收到 `not_a_feed`/`malformed`/`parse_error` 时只累加失败计数。
否则下次请求会 304，内容永远无法恢复。见 `test_invalid_feed_does_not_poison_etag_state`。

### G26. 304 是成功，且不清除 ETag
`SUCCESS_STATUSES` 含 `NOT_MODIFIED`。304 只刷新 `last_checked_at`。

### G27. 内容指纹不含 `discovered_at`
否则每次运行都会生成新版本，数据库会无限膨胀。
`tests/test_db.py::test_fingerprint_excludes_discovery_time` 锁定。

### G28. 不同信源转载同一文章会保留两条 `articles` 记录
这是**刻意的**（保留来源关系）。不要为了"去重率"跨源合并。

### G29. 写库是单写者 + 单事务
不要在采集并发路径里直接写库。`Repository.ingest_source` 一次一个信源一个事务；
写阶段串行是设计选择（见 ADR-003）。若将来数据量变大，改成 `asyncio.to_thread` 而不是并发写。

### G30. `data/` 与 `*.db` 已被 gitignore
不要 `git add -f` 强制加入。原始响应与数据库都是运行时产物。

### G31. `config/sources.yaml` 与 `legacy/sources/<folder>/index.md` 并存
运行期只读 `config/sources.yaml`；`legacy/sources/<folder>/index.md` 是历史资产。
改名/删除信源要改 `config/sources.yaml`，并按需重跑迁移报告（`scripts/migrate_sources.py`）。
两者不应再出现于仓库根目录。

### G32. `--retry-failed` 依赖 `source_state.consecutive_failures`
如果数据库被删（`data/` 清理），该命令会选不到任何源——这是预期行为。

## 7. 仓库结构

### G33. 根目录只允许“项目结构”，由测试守住
`tests/test_docs_governance.py::test_root_directory_is_clean` 白名单化根目录：
新增 `index.json`、`{blog}/`、`requirements.txt` 之类的遗留文件或运行期产物会让它失败。
往白名单里加东西前先问：这是项目结构，还是又一次“先放根目录再说”？
历史文档进 `docs/archive/`（带 banner），历史数据进 `legacy/`。

### G34. `scripts/audit_repository.py` 的引用扫描是 O(files × paths)，有规模天花板
* 现象：仓库文件数涨到几千后，`scripts/audit_repository.py` 会从"秒级"变成"几十秒"。
* 根因：`find_references()` 把**每个**被审计文件的仓库相对路径拼成一条正则（交替式），
  然后对**每个**文件全文跑一遍 `finditer`；另外 `_read_text()` 先 `read_bytes()` 整份读入
  再判 NUL（内存峰值 = 最大单文件，字节量 = 整棵树）。常数不是问题，文件数×路径数才是。
* 实测（本机，Python 3.11，`time python scripts/audit_repository.py`）：

  | 文件数 | 总体积 | 耗时 |
  |---|---|---|
  | 256（本仓库实际值，`totals.files`） | 2.0 MB | 0.4 s |
  | 1 037（合成：259 个 tracked 文件 ×4） | 9.4 MB | 1.9 s |
  | 2 073（合成：×8） | 18.9 MB | 8.3 s |
  | 4 145（合成：×16） | 37.6 MB | 30.6 s |

  即约二次增长：文件数翻 4 倍，耗时翻约 16 倍。
* 天花板：本工具的设计规模是**当前仓库这一档（256 个文件，0.4 s）**，1 000 个文件仍可接受
  （≈2 s）；到 **2 000 个文件就进入十秒级**（8.3 s），4 000 个约半分钟——那时再谈重构（比如按
  文件名建立反向索引、或先按目录分桶再匹配），**现在不要**为了想象中的规模去动它。
* 如何验证：`cd <repo> && time .venv/bin/python scripts/audit_repository.py --json /tmp/inv.json`
  （脚本只审计自己所在仓库，换目录跑没用——它以 `__file__` 定位仓库根）。
