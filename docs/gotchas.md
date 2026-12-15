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

---

## 8. P2-A 复审确认、**有意暂不修复**的 7 项（已给归属，不要重复发现）

这 7 项来自 P2-A 的独立复审，逐条经代码核对确认存在，**本轮刻意不修**。
记录的目的是让下一位工程师直接引用编号，而不是重新发现、重新争论一遍。
“归属”写的是**会修它的计划 + 任务**；在这些任务落地前，“现状”就是真实行为。
行号基于 `b1dee33`（如果对不上，按函数名/符号名去找，不要以行号为准）。

**归属总表**（与 `docs/AGENT_HANDOFF.md` §7 同一套写法：计划文件 + 任务号，不写“归属 P2”）：

| 编号 | 归属 |
|------|------|
| G35 | `2026-12-11-p2b-knowledge-foundation.md` **Task 2**——**FIXED_VERIFIED**（`tests/test_missing_identity.py`，commit `bc52106`） |
| G36 | `2026-12-11-p2b0-critical-hardening.md` **Task 2**（2026-12-15 从 P2-C 改派：P2-C Task 1–9 从未覆盖它）——**FIXED_VERIFIED**（`tests/test_dns_binding.py`，Gate G2-B0） |
| G37 | **P2-C Task 10**（待实现） |
| G38 | `2026-12-11-p2b0-critical-hardening.md` **Task 2**（代理决策在那里做出：入库路径 DIRECT only）——**FIXED_VERIFIED**（`tests/test_dns_binding.py::test_http_proxy_on_ingest_path_is_an_explicit_error`，Gate G2-B0） |
| G39 | **P2-C Task 10**（待实现） |
| G40 | **P2-C Task 10**（待实现） |
| G41 | `2026-12-11-p2c-retrieval-reliability.md` **Task 6**（`db check` 加 `raw_orphans`） |
| G42 | 已修复；证据按修复后口径重跑归 `2026-12-11-p2c-retrieval-reliability.md` **Task 9 Step 6** |

G37/G39/G40 经独立复审已归入 P2-C Task 10，仍未修复；不应计入已完成项。
把它们硬塞进已写好的任务里，会得到一份“计划说做了、实际没人做”的假归属——这正是上一轮踩过的坑。

### G35. 只有标题、既无 GUID 也无链接的条目，每轮都会多插一条 `articles`
* 现象：某些 Feed 的 `<item>` 只有 `<title>`（无 `<guid>`、无 `<link>`）。这类源每抓一次，
  `articles` 就多出 N 行；`feed.py stats --json` 的文章数只增不减，`new_articles` 永远等于条目数。
* 复现：拿一个只有标题的 fixture 源连跑两轮 `feed.py fetch --source <id>`，对比 `articles` 计数。
  `tests/conftest.py::FixtureServer` 里加一种“只有标题”的 RSS 即可（RSS 允许 item 无 link/guid）。
* 根因：`Repository._resolve_article`（`src/blogfeeds/storage/repository.py:306-346`）的身份键只从
  `candidate.external_id` 与 `candidate.url` 组装（`:314-318`）。两者都缺 → `keys` 为空 → `found` 保持
  `None`；`:331` 的 `if found is None and candidate.url` 因 `url` 为空而**跳过** canonical_url 兜底；
  `:340-346` 于是无条件 `INSERT INTO articles`。`articles` 的 `UNIQUE (source_id, canonical_url)`
  （`migrations/0001_*.sql:95`）拦不住它——SQLite 里多个 NULL 视为互不相同。
  内容指纹也救不了：这里重复的是**身份**，不是内容。
* 归属与修法：**已由 P2-B Task 2 修复**（`superpowers/plans/2026-12-11-p2b-knowledge-foundation.md` 规定的
  “`external_id`、`canonical_url` 都拿不到 → 抛 `IncompleteIdentityError`，由调用方**跳过并计数**”，
  commit `bc52106`）。**没有**采用“按标题判重”这半个补丁：它会制造跨文章误合并，
  `acquisition/normalize.py` 的文档明确写了“标题从不参与身份判定”。
* 回归测试：`tests/test_missing_identity.py`——`pytest.raises(IncompleteIdentityError)`；
  “同一份只有标题的 Feed 连抓三轮 → `articles` 计数不变且跳过的条目计入报告”
  （`test_three_runs_of_a_title_only_entry_create_no_articles`，
  `test_run_report_shows_skipped_no_identity_and_articles_stay_stable`）。
  完整列表见 `docs/evidence/P2/knowledge-evaluation.md` §「P2-B Task 1-2」§3。
* 现状：**FIXED_VERIFIED**（P2-B Task 2，commit `bc52106`）。`IncompleteIdentityError` 已存在，
  `Repository._resolve_article` 在三个身份键全缺时抛出，`ingest_source` 逐条捕获后计
  `skipped_no_identity` 并继续同源其余条目；**标题仍然从不参与身份判定**。
  `pytest tests/test_missing_identity.py -q` = **13 passed**。存量审计（只读）由
  `feed.py articles audit-identity` 提供，当前库实测 `total_articles=207, unstable_articles=0`。
* 残余风险（修复之后仍然开着）：①**旧存量不会被自动清理**，也不该被自动清理——单看库无法区分
  “同一篇写了 N 次”与“恰好同名的不同文章”，要不要删是人的决定；②跳过的条目会**永远**跳过，
  运维看到 `skipped_no_identity` 长期 > 0 应联系信源或把该源移出注册表，**不要**放宽身份规则；
  ③审计只覆盖“完全没有身份”的行，有 URL 但 URL 错、GUID 被上游复用的属 BF-ID-001 的多键冲突，
  走另一条证据链（`article_identity_conflicts`）。

### G36. DNS 校验与真正连接之间是 TOCTOU（DNS rebinding）
* 现象：`UrlPolicy` 判过“公网”，实际连接却打到了内网地址。只在攻击者掌控权威 DNS 时出现；
  离线测试里不会自然复现，所以容易被当成“已经防住了”。
* 复现：需要一台权威 DNS 对同一主机名先回公网地址、再回私有地址（短 TTL/fast-flux），
  在真实网络里手动验证；进不了离线测试。
* 根因：`domain/url_policy.py` 用 `socket.getaddrinfo` 解析并校验地址（`_validate_addresses`，`:235`/`:247`），
  但**解析结果被丢弃**；`acquisition/async_http.py:203` 随后把**主机名**交给 aiohttp，由它自己再解析一次。
  两次解析之间的答案可以不同，第二次可能指到 `127.0.0.1` / `169.254.169.254`。
* 归属与修法：**P2-B.0**（`superpowers/plans/2026-12-11-p2b0-critical-hardening.md`）**Task 2**——把 `UrlPolicy`
  解析出的 IP 钉进连接器（自定义 `aiohttp.abc.AbstractResolver`，而不是“直连 IP + 手写 Host 头”：后者会把
  TLS 的 SNI 与证书校验对象变成 IP，容易退化成关校验），并保持“每一跳重定向都重新解析 + 校验”。
  2026-12-15 改派：此前记在 P2-C，但 `2026-12-11-p2c-retrieval-reliability.md` 的 Task 1–9 从未覆盖它。
* 回归测试：`tests/test_dns_binding.py`——用“两个回环地址各起一个 fixture server、连接落在哪个实例”
  作为证据（`(validated_hits, rebound_hits) == (1, 0)`），不是“策略函数被调用过”。
  核心用例 `tests/test_dns_binding.py::test_rebinding_answer_is_never_dialled`；
  另有一条公开入口冒烟 `tests/test_p2b0_gate.py::test_g36_the_pinned_resolver_never_falls_back_to_system_resolution`。
* 现状：**FIXED_VERIFIED**（P2-B.0 Task 2；Gate G2-B0 在 `a7c18ca` 上跑绿，
  `pytest tests/test_dns_binding.py -q` = 30 passed）。解析结果变成契约（`UrlPolicy.resolve_and_validate()` →
  `ResolvedTarget`），每跳钉进 session 级的 `PinnedResolver`，连接器 `use_dns_cache=False` +
  `force_close=True`；一次运行仍然只有一个 `ClientSession`。复现与机制见
  `docs/evidence/P2/critical-hardening.md` §「G36 + G38」。
* 残余风险（**这一条仍开着**，不随 FIXED_VERIFIED 一起关闭）：威胁模型上是“攻击者掌控目标域名的权威 DNS”。**不要**把它写成“SSRF 可绕过”：
  重定向路径逐跳重新校验，重定向到私有地址会被拒。修好之后剩下的窗口只有两处：
  ①注入的外部 session 若其 connector 不是用同一个 `PinnedResolver` 构造的，钉住不生效
  （生产 legacy 链路已由 `core.run_async` 建钉住 session，测试注入裸 session 只验证策略与重定向）；
  ②`proxy_curl` 走代理时解析发生在代理侧，无法钉住。
  P2-B 之后多了一个同口径的第一方调用方：正文提取器**从不自己发 HTTP**，`knowledge_service` 自己
  `async with AsyncHttpClient(settings, policy)` 建 session，所以提取路径同样受钉住保护；上面①对
  “测试注入的裸 session”仍然成立，只是不再局限于采集路径。

### G37. `per_host_concurrency` 只认**配置里的**主机，重定向换主机后配额失效
* 现象：配了 `max_concurrency: 8` / `per_host_concurrency: 2`，但如果多个源都跳到同一个 CDN，
  对该 CDN 可以同时有 8 个在飞请求。“同一 host 最多 2”实际是“每个**配置** host 最多 2”。
* 复现：两个源分别指向 `a.example`/`b.example`，两者都 302 到同一个 `cdn.example`；并发跑这两个源，
  该 CDN 会同时收到 2 个请求而配额记在 a/b 头上。用 `tests/conftest.py` 的本地 server 造一次 302 即可。
* 根因：`acquisition/service.py::_http_get`（`:457-463`）用 `urlsplit(source.feed_url).hostname` 取 host，
  在**请求前**就 `async with gate.slot(host)` 并一直持有；重定向在 `AsyncHttpClient` 内部、**信号量内部**完成，
  落点主机变了，配额仍算在初始 host 上。
* 归属与修法：**P2-C Task 10**。修法要求：每主机预算按**实际连接的主机**计（解析后按 IP/最终 host 计数，
  或在重定向每一跳重新申请配额）。注意区分：全局信号量是对的，坏的只是 per-host 的键。
  按 Task 10 执行。
* 回归测试：落地时断言“两个不同初始主机跳到同一主机时，该主机的并发峰值 ≤ 2”。
  （现 `_ConcurrencyGate.peak` 只记全局峰值，可能需要新字段——属实现细节。）
* 现状：未修。`docs/ACQUISITION_SPEC.md` §3 的表格写“同一 host 在飞请求上限”，没界定
  “配置 host”还是“任何时刻的同一主机”，读第二遍容易以为已实现。
* 残余风险：对单站点的礼貌性限流实际失效，被 CDN 限流/封 IP 的概率高于配置所示。不是安全缺陷。

### G38. `Settings.http_proxy` 对采集路径完全无效（只有 legacy 的 `proxy_curl` 用它）
* 现象：`BLOG_FEEDS_HTTP_PROXY=http://127.0.0.1:7890` 之后 `feed.py fetch` 仍然直连；
  受限网络里“配了代理还是抓不到”，且没有任何告警。
* 复现：`feed.py fetch --source <id>` 时抓包或看日志确认直连；换
  `feed.py --chain direct,proxy_curl --date ...` 才走代理。
* 根因：`AsyncHttpClient.__aenter__`（`acquisition/async_http.py:124-135`）建 `ClientSession` 时只设了
  `User-Agent`、`trust_env=False`、`DummyCookieJar`，**从未读过** `settings.http_proxy`；
  全仓唯一消费者是 `acquisition/fetchers/proxy_curl.py:26`。于是 `domain/config.py:178` 的字段
  与其校验对主路径是摆设。
* 归属与修法：**已由 `2026-12-11-p2b0-critical-hardening.md` Task 2 做出结论**（2026-12-15 改派）：
  **入库路径不支持代理** —— `AsyncHttpClient` 检测到 `settings.http_proxy` 非空就抛 `ProxyNotSupportedError`
  （退出码 3，配置错误），而不是静默直连。**不采用**“把 `http_proxy` 转发给 aiohttp”的原方案：
  远端代理**自己**解析目标，`UrlPolicy` 校验过的地址不再是实际连接的地址，那等于把 G36 的修复作废。
  legacy `proxy_curl` 路径保留（手工排障用），但它**无法**钉住地址（解析发生在代理侧），
  这一点作为 G36 的残余风险写进 `docs/evidence/P2/critical-hardening.md`。
  具体实现与回归测试见该计划 Task 2。
* 现状：**FIXED_VERIFIED**（入库路径侧）。入库路径（`feed.py fetch`）配了 `BLOG_FEEDS_HTTP_PROXY`
  就在第一次请求前以退出码 3 失败，消息指向 `--chain proxy_curl`；`.env.example` 已写明代理只影响
  legacy 链。回归测试：`tests/test_dns_binding.py::test_http_proxy_on_ingest_path_is_an_explicit_error`、
  公开入口冒烟 `tests/test_p2b0_gate.py::test_g38_http_proxy_on_the_ingest_path_is_a_config_error`；
  Gate G2-B0 在 `a7c18ca` 上跑绿（`pytest tests/test_dns_binding.py -q` = 30 passed）。
  **注意口径**：验收的是“入库路径不再静默忽略代理”，不是“代理可用”。
* 残余风险：“代理只影响 legacy 链”仍可能被误解；显式报错把“静默无效”换成了“启动即失败”，
  但没有提供任何入库路径的代理实现。

### G39. 超限响应被报成 `POLICY_BLOCKED`：>5 MiB 的**合法** Feed 永久失败，且看起来像“被安全策略拒绝”
* 现象：某源每轮都失败，`status=policy_blocked`、`error_code=response_too_large`；
  `sources health` 里它的 `consecutive_failures` 一直涨，看不出只是“文件太大”。
* 复现：`max_bytes` 调小（或让 fixture 返回 >5 MiB 的合法 XML）→ `status == "policy_blocked"`、
  `error_code == "response_too_large"`。`tests/test_acquisition.py:190-191` 现在就断言着这个映射。
* 根因：`acquisition/async_http.py:236-247` 把 `_read_body` 的截断结果映射成 `FetchStatus.POLICY_BLOCKED`
  —— 和 SSRF/非法 scheme 拒绝**同一个状态**。`retry.py` 对 `POLICY_BLOCKED` **永不重试**
  （`docs/ACQUISITION_SPEC.md` §2 状态图同此），而 `max_feed_bytes` 是全局值
  （`config/acquisition.yaml` 的 `max_feed_bytes: 5242880`）且没有按源覆盖，
  所以这个源**永远不会**成功，也没有任何“该不该调上限”的提示——静默永久失败。
* 归属与修法：**P2-C Task 10**。修法要求：
  给“超限”一个独立状态（例如 `RESPONSE_TOO_LARGE`，`SUCCESS_STATUSES` 不动），
  同步 `docs/ACQUISITION_SPEC.md` §2 状态图 / 报告字段，并提供每源上限覆盖（如 `config/sources.yaml`
  的 per-source `max_bytes`）。按 Task 10 执行。
* 回归测试：新状态的断言 + “同一 Feed 提高上限后转成功”的用例，再加一条守卫：“`POLICY_BLOCKED`
  只剩 SSRF/非法 scheme 等**策略**原因”。
* 现状：未修。目前只能靠 `error_code` 把“太大”和真正的策略拒绝区分开（日志/JSON 有，`sources health` 的聚合没有）。
* 残余风险：全量归档型站点确实存在 >5 MiB 的 Feed，这些源被静默判死，还计进“策略拒绝”，会带偏排障方向。

### G40. 整轮被预算取消时退出码是 4（“部分失败”）
* 现象：`run_timeout_seconds` 到点后所有源都是 `CANCELLED`，命令退出 4；
  脚本据此判“有源失败”，其实是主动放弃。
* 复现：`feed.py fetch --run-timeout 1`（或把 `run_timeout_seconds` 设得极小）→ `echo $?` = 4。
* 根因：`cli_fetch.py::exit_code_for_report`（`:78-86`）第一个分支把“每个 attempted 源都被取消”
  映射成 `EXIT_PARTIAL_FAILURE`（4），而 4 的契约是“部分信源失败”
  （`src/blogfeeds/domain/errors.py:28-34` 的 `EXIT_CODE_MEANINGS`）。
  整轮取消既没有成功也没有失败，落不进任何既有语义，于是被就近归到 4。
* 归属与修法：**P2-C Task 10** —— 它要求“做决定并写下来”，两种都可以：
  ① 新增独立退出码（`errors.py` 加 `EXIT_CANCELLED = 7`，同步退出码契约文档与 P0 探针）；
  ② 认定 4 就是对的，把理由写进 `docs/ACQUISITION_SPEC.md`（或本文件），并把 `EXIT_CODE_MEANINGS`
  的措辞改成“含整轮被预算取消”。**现状是映射的副作用，不是决定**——别再让它这么悬着。
  按 Task 10 执行。
* 回归测试：选定方案后加一条 CLI 子进程断言（现在 `tests/test_cli_fetch.py` 只覆盖“部分成功 → 4”）。
* 现状：未修，行为就是上面写的。
* 残余风险：CI/调度脚本按退出码判断“是否该重跑”时，会把预算取消当成源故障，触发无意义的重试。

### G41. 没有任何东西会报告“孤儿 raw 对象”
* 现象：`data/raw/` 下存在没有任何 `raw_objects` 行引用的文件（占空间），`feed.py stats` 不显示，
  也没有任何命令会提到它。
* 复现：`tests/test_db.py:255-269` 已经这么造过数据（写一个不被引用的文件 → `find_orphans(...) != []`）；
  生产侧则 `kill -9` 一次 `feed.py fetch`，再检查 `data/raw/`。
* 根因：`storage/raw_store.py::RawObjectStore.find_orphans`（`:96`）与
  `storage/repository.py::raw_referenced_hashes`（`:511`）这对 API 早已写好，但**生产代码零调用**
  （只有 `tests/test_db.py` 用）。raw 落盘与 DB 提交不在一个原子单元里：写完 raw、事务提交前崩溃
  → 文件在、引用不在，而没有任何检查环节会发现。
* 归属与修法：**P2-C Task 6 的 `db check`**（`superpowers/plans/2026-12-11-p2c-retrieval-reliability.md`，
  `blogfeeds db check --json` 的契约里加一个 `raw_orphans` 计数）。
  **为什么选 `db check` 而不是 Task 5 的备份/校验**：Task 5 的 `verify_backup` 修的是
  “备份是否完整”（备份内 raw 与清单对账）；孤儿文件是“**库外**有什么没被引用”，属只读完整性报告。
  `db check` 已经承诺给 `counts`，把两个现成 API 接上就够，不新增代码路径。**本任务只记录归属，不实现**。
* 回归测试：`test_db_check_reports_integrity` 扩展为断言干净库 `raw_orphans == 0`、塞一个孤儿文件后 > 0。
* 现状：未修；`find_orphans` / `raw_referenced_hashes` 仍是“有测试、无调用方”的状态——
  **不要**因为“看起来没人用”就把它们删掉。
* 残余风险：P2-C 落地前，崩溃留下的孤儿文件一直没人报。注意 P2-C Task 9 的 `raw gc`
  （按 `raw_referenced_hashes` 判定可删）会顺手删掉它们，但那是**删除**不是**报告**，
  仍然看不到“到底崩溃过几次”。

---

## 9. 已修复缺陷的**类型**（修过，但同一类会在别处再犯）

### G42. 展示口径的上限被当成入库上限：流水线数字被格式化需求静默封顶
* 现象：`feed.py fetch` 每个源最多只入库 10 条条目，而且**没有任何日志、报告字段或退出码提到它**。
  `new_articles` 看起来是“这轮抓到多少”，实际是“每源前 10 条之和”。真实 92 源审计里
  76 个成功源有 **70 个的 `entries_per_source` 恰好是 10**（`docs/evidence/live-source-audit.json`，
  合计 741；失败源为 0，其余为 5/6/8/9 条）——单看数字像“这些站点都只发 10 篇”。
* 根因：`acquisition/service.py` 的入库调用把**展示用**的 `Settings.max_entries_per_summary`
  （`domain/config.py:180`，默认 10）传给了 `feedparse.classify`。这个设置的本意是
  “Markdown 摘要里列几条”，采集器复用它，就等于让一个排版参数决定数据库里存多少行。
  更隐蔽的是它**不报错**：截断后的结果是一个合法的 `Inspection`，数字变小、`integrity` 依旧 `ok`。
* 已处置：`fac84f6` 给 `AcquisitionPolicy` 增加独立设置 `max_entries_per_feed`
  （默认 1000，`service.py:94`；为什么不是无限大——5 MiB 响应体可以塞十几万条微型条目，
  这个上限同时是内存护栏——写在原地注释里），入库改用它（`service.py:526`）；
  `max_entries_per_summary` 仍是 10，只服务于摘要。
  回归测试：`tests/test_ingestion_e2e.py::test_all_entries_are_ingested_beyond_display_limit`
  （`:211`，断言 25 条目的 Feed 产生 25 篇文章）+ fixture `tests/acq_server.py:55`（25 条 > 10）。
* 一般规则（这是判据，不止这一个实例）：
  1. **入库上限与展示上限必须是两个设置。** 合并成一个，就会有一方的需求悄悄改写另一方的行为；
     名字里带 `per_summary` / `per_page` / `display` 的参数**默认**不该出现在写库路径上。
  2. **任何会改变“测量值”的上限，必须写在引用该测量的证据文件里。** 本次代价是
     `docs/evidence/live-source-audit.md` 自 2026-12-11 那次运行起就把 741 当真实文章数引用，
     而文档守门测试只校验内链与根目录，不校验口径。以后证据里的数字受某个上限约束，就在该数字旁写明上限。
  3. 排查手法：拿到一个“每源计数”，先看**分布形状**。真实计数不会整齐堆在同一个值上
     （70/76 撞在 10）；撞在某个上限 = 上限生效。
* 现状：代码已修；**证据里的 741 仍是截断口径**（见 `docs/evidence/live-source-audit.md` 顶部警示），
  按修复后口径重跑归 P2-C Task 9 Step 6。
* 残余风险：`acquisition/fetcher.py::evaluate_response`（`:102` / `:108`）仍在用
  `settings.max_entries_per_summary` 产出 `inspection`。那是 `legacy_pipeline` 的 fetcher 链，
  不走入库路径，所以现在无害；但谁把 fetcher 链接回入库链路，这个缺陷就会原地复活——
  那时要给它加一个入库口径的参数，而不是改 `Settings`。

### G43. 本地等价全绿 ≠ CI 绿：workflow 是"没有任何本地命令会跑"的那份代码
* 现象：`.github/workflows/ci.yml` 自 `6114623`（新增）到 `dda104f`（首次推送并实跑）之间跨越
  **49 个提交**（`git rev-list --count 6114623..dda104f`），这期间它**从未被 Actions 解析过**；
  与此同时本地那套"等价命令"一直是全绿的，于是每一份文档都只能写"本地等价验证通过，GitHub
  Actions 尚未实际运行"。本地全绿与 CI 绿是两个独立事实，不能互相推导。
* 实证（两次，本地门禁都抓不到）：
  1. `c43dfdb` 把 legacy 产物落点从仓库根改到 `data/exports/`，同一次提交更新了
     `scripts/verify_p0.sh` 与 `scripts/reproduce_p0.py`（所以本地验收继续全绿），**但没动 ci.yml**：
     `端到端（本地确定性 Feed）` job 仍在 `cp`/`cmp` 仓库根产物、在干净检出里必红
     （`b0d3c1a` 的提交说明把这条记为 C1）。修 CI 那一份是 `b0d3c1a`，比破坏它的 `c43dfdb`
     晚了近三小时（同为 2026-12-14，10:26 → 13:15 +0800）——这期间如果有人看 CI，看到的是一个必红的 job。
  2. `d3377ca` 修的是 ci.yml 里三处旧 import（`blogfeeds.config` / `blogfeeds.db` →
     `blogfeeds.domain.config` / `blogfeeds.storage.database`）。这三行**只存在于 YAML 里**，
     没有任何本地测试执行过它们，靠人工审阅才发现。
* 一般规则（这是判据，不止这两次）：
  1. **改产物路径、模块路径或命令名时，先 `grep -rn '<旧名>' .github/workflows/`。** 同一断言在
     `scripts/` 与 `ci.yml` 各有一份的，必须一起改；能让 ci.yml 直接 `bash scripts/verify_p0.sh`
     就不要复制步骤——复制的那一刻起就有两份会漂移的真相。
  2. **"本地等价全绿"只能写成"本地等价全绿"。** 想写"CI 绿"，旁边必须贴出一个 Run ID；
     贴不出就写 NOT RUN。当前事实与复验命令见 `docs/evidence/ci-run.md`。
  3. 排查手法：拿一句 CI 结论问"它背后的 `gh run view <id>` 是什么"。答不出来 = 未验证，
     而不是"应该能过"。
* 现状：CI 已实跑通过（run `49240886926`，10/10 job `success`，HEAD `dda104f`），`端到端（本地
  确定性 Feed）` 与 `P1 契约` 两个 job 均绿；但本条规则与上面两条实证继续有效——它们正是
  "为什么必须有 Run ID"的理由。

### G44. `crawl_runs` 是"一次执行"，不是"一个预约单元"：Run 与 Job 的界线
* 现状（BF-RUN-001 之后）：`crawl_runs` 一行 = **一次进程内执行**。它在抓取**之前**创建
  （`status='running'`），抓取期间每次尝试落 `fetch_attempts`、每个源收尾刷 `attempted/failed`，
  最后 `finish_run()` 写终态。进程被 `kill -9` 之后没有任何内存里的东西可以补写，所以补救只能靠
  "下一次启动看见一个陈旧的 `running` 行"：
  `Repository.recover_stale_runs(now=..., stale_after_seconds=3600)` 把它标成既有的 `failed`，
  并把结构化证据写进 `failure_categories["abandoned"]`
  （`{detected_at, started_at, reason: "stale_running_on_startup", last_attempt_at, attempts}`）。
  只碰 `status='running'` 且 `started_at` 早于阈值的行，幂等，`completed`/`cancelled` 永不改写。
* 界线（P2-C 之前不要合并）：**Run** 可能被中断、靠恢复机制收尾；**Job** 是持久预约单元
  （租约/重试/幂等键），worker 领到 job 之后**再创建** run。两者不合并成一张表；要关联就由 P2-C
  按迁移规则新增列（本阶段刻意不新增迁移编号，`crawl_runs.status` 的 CHECK 也只有
  `running`/`completed`/`cancelled`/`failed` 四个值，两张表有外键指向它）。
* 一般规则：
  1. **"这一轮存在过"必须能在开始的那一刻被查到。** 先把行写进库、再干可能耗时/可能被杀的事；
     反过来（干完再写）在 `kill -9`、OOM、断电下都等于"从未发生"，而且**无法事后补救**——没有行就
     没有可恢复的锚点。真实代价：抓取 92 个源要 77 秒，这 77 秒里旧代码的库里什么都没有。
  2. **"永远 `running`"等于没有状态。** 任何 `running`/`pending` 这类中间态都需要一条"谁来收尾
     陈旧行"的代码路径，并且收尾要留证据（谁在什么时候、依据什么判定它死了）。
  3. **单个子步骤的失败不得冒到循环外。** 一源一事务 + 调用点 `except Exception`，失败记在该源名下；
     否则第一个坏源会让后面所有源"看起来没被尝试过"（本任务的复现里，旧代码就是这么把异常丢给
     调用方、`finish_run` 永不执行的）。
  4. `failure_categories` 的值**不全是整数**（`abandoned` 是对象、`identity_conflict_*` 是计数），
     读它的地方一律不许假设 `int`。


### G45. 事务控制异常与事务所有权
* 根因：Database.transaction 只捕获 Exception；KeyboardInterrupt/SystemExit 不在其中。BEGIN 在 try 内，嵌套 BEGIN 失败会错误回滚外层事务。
* 独立 SQLite 复现：插入一行后抛 KeyboardInterrupt，旧逻辑留下 in_transaction=True 和未提交行。不是完整仓库测试。
* 修法：仅在成功 BEGIN 后接管回滚；对 BaseException 回滚并原样传播。
* 回归：tests/test_db.py 中 test_transaction_rolls_back_on_process_control_exception（两种异常）与 test_failed_nested_begin_does_not_rollback_outer_transaction。实际结果以本 PR 的 CI 为准。

### G46. Feed 版本不等于不可变正文快照
* 根因：Repository.apply_extraction 同级重提取会 UPDATE article_versions.content_text；extraction_attempts 仅存 hash，raw_sha256 写 NULL，结构块未落库。
* 影响：同一 version_id 的证据文本可能变化；历史正文无法仅凭 hash 恢复。
* 归属：P2-C Task 11，先于 FTS 契约冻结；P3 不得将可变投影当作不可变证据。状态：OPEN（源码审查，未运行项目复现）。

### G47. 长 Feed 摘要误判为全文
* 根因：knowledge_service._to_request 把 summary 填入 feed_content；ArticleExtractor._extract_one 用原始字符串长度 >=1200 跳过网络，classify_quality 对 feed_inline 正文给 L3。
* 风险：长摘要或 HTML 噪声被当作完整正文，影响后续 LLM 分析。网页提取长度阈值也不等于完整性证明。
* 归属：P2-C Task 11，保留正文来源语义、保守分类并用真实标注样本验证。状态：OPEN（源码审查，未运行项目复现）。

### G46/G47 — Task11 实现与待验收事项

原正文被同级提取覆盖、结构块丢失、summary 长度冒充全文。Task11 增量迁移0004及快照/来源/质量实现已提交独立分支；旧网页原始字节无法恢复，迁移不伪造；原网页仅记录摘要哈希，未经许可不默认长期保存字节。网页提取完整性未知统一 L2，显式内联正文有截断/付费墙提示也只给 L2。历史 L3 重新标记覆盖等级，历史 attempt 不重写。实际精度、真实正文评测及 FTS/备份完整 gate 尚待后续，不得从 fixture 推断 G2 PASS。
