# P2-B.0 关键加固证据（Gate G2-B0）

基线：`p2b0/critical-hardening` @ `01371ba`（`main` @ `5c84bf8` + 计划提交）。
每个缺陷一节，格式固定：缺陷 → 根因（`file:line`）→ RED（命令 + 原样输出）→ 修复 → GREEN → 剩余风险。

## BF-DB-001 迁移不是原子的：`executescript` 隐式 COMMIT，且 `schema_migrations` 无 checksum

### 缺陷

`Database.migrate()` 用 `sqlite3.Connection.executescript()` 跑迁移文件，之后才 `INSERT INTO
schema_migrations` 并 `commit()`。`executescript()` 在**执行脚本之前**先隐式 COMMIT 打开的事务，
随后在自动提交模式下逐条执行 —— 脚本中途失败时，前面几条语句**已经落盘**，Python 侧的
`rollback()` 无事务可回滚，marker 行也不会写。第二次启动就面对"半套 schema + 无版本记录"，
而 `migrate()` 会把它当成"这个迁移没跑过"再跑一遍。另外基线里 `schema_migrations` 只有
`(version, applied_at)`：已应用的迁移文件被改写时，没有任何东西能发现。

### 根因（改前，`git show 01371ba:src/blogfeeds/storage/database.py`）

- `src/blogfeeds/storage/database.py:132` `self.conn.executescript(sql)` —— 隐式 COMMIT 的那一行。
- `src/blogfeeds/storage/database.py:133-137` marker `INSERT` + `commit()` 在脚本**之后**，两者不在
  同一个事务里。
- `src/blogfeeds/storage/database.py:139` `self.conn.rollback()` —— 脚本已被隐式提交，此处空转。
- 默认 `isolation_level=""` 下 `sqlite3` 只为 DML 隐式开事务、**DDL 跑在自动提交模式**，
  所以"外面包一层 `BEGIN`"对 `CREATE/ALTER` 无效。

### RED（未改动的代码 + 新回归测试）

```text
$ .venv/bin/python -m pytest tests/test_migration_atomicity.py -v      # 修复前（HEAD 01371ba 的 database.py）
11 failed, 3 passed in 0.17s
```

关键失败（每条都是"通过**新连接**观察到的持久状态"）：

```text
test_failed_statement_keeps_schema_data_and_versions
E  AssertionError: assert 'half_done' not in frozenset({'article_identities', ..., 'articles', ...})
   # 第二条语句失败后，第一条 CREATE TABLE half_done 仍然留在库里

test_failed_alter_table_leaves_no_column
E  AssertionError: assert 'memo' not in frozenset({'article_id', 'canonical_url', ...})
   # ALTER TABLE articles ADD COLUMN memo 已持久化

test_failed_migration_keeps_business_values
E  assert 1 == 0
E   + where 1 = scalar(..., "SELECT COUNT(*) FROM articles WHERE title = 'clobbered'")
   # 业务行被 UPDATE 改写且未回滚

test_marker_write_failure_rolls_back_the_migration
E  AttributeError: ... has no attribute '_record_migration'   # marker 写入没有唯一出口

test_edited_migration_file_is_rejected
E  assert [] == [(1, 'c4665db...245cb22d7a5')]                # 没有 checksum 列

test_duplicate_versions_abort_before_any_statement
E  assert '0002_a.sql' in '迁移 0002_b.sql 失败: UNIQUE constraint failed: schema_migrations.version'
   # 先执行了 0002_b，撞 UNIQUE 才报错；同版本号未被前置拦截

test_missing_applied_migration_file_names_the_version
E  assert 'applied_migration_missing' in '迁移目录为空: ...'

test_legacy_database_gains_checksum_without_touching_business_rows
E  assert 'checksum' in frozenset({'applied_at', 'version'})

test_two_concurrent_migrators_apply_each_version_once
E  Left contains one more item: StorageError('迁移 0002_ok.sql 失败: table t_ok already exists')
   # 两个连接都判定"未应用"并各跑一遍 0002（没有写锁内复查），靠 CREATE TABLE 撞车才发现

test_locked_database_is_rejected_without_partial_schema
E  sqlite3.OperationalError: database is locked                  # 裸 sqlite3 异常漏出，不是 StorageError

test_baseline_sql_splits_into_one_statement_per_top_level_semicolon
E  ModuleNotFoundError: No module named 'blogfeeds.storage.migration_sql'
```

（3 条 PASS = 触发器体/字符串分号的迁移在当前 `executescript` 下本来就能跑；重复 `migrate()`
本来就幂等；空迁移目录在改前也已经报 `StorageError`。它们被保留为"不许回归"的守卫。）

### 修复

1. `src/blogfeeds/storage/migration_sql.py`（新）：`split_sql_statements()` 逐字符状态机，只在**顶层**
   分号处切 —— 覆盖 `'…'`/`"…"`/`` `…` ``/`[…]` 引号、`--` 与 `/* */` 注释、`CREATE TRIGGER … BEGIN …
   END` 体（体内 `CASE … END` 计数抵消）；**不是** `split(";")`。迁移文件的允许语法写在该模块 docstring。
2. `Database.migrate()` 重写：`BEGIN IMMEDIATE` → 逐语句 `conn.execute(stmt)` → `_record_migration()` →
   `commit()`；异常 `rollback()` 并包成 `StorageError`。`executescript` 从迁移路径彻底移除。
3. `schema_migrations.checksum TEXT` 由 `migrate()` 自举补列（`PRAGMA table_info` 探测 +
   `ALTER TABLE ADD COLUMN`），老库已应用行按"当前基线文件字节"回填；docstring 声明这是本仓**唯一**
   被批准在 `NNNN_*.sql` 之外发生的 schema 变更，且回填只代表"今天认这份基线"，不证明历史。
4. 校验前移：同版本号重复（列出两个文件名，一条都不执行）、已应用版本缺文件
   （`applied_migration_missing`）、checksum 不符（`applied_migration_checksum_mismatch`，含文件名）。
5. 并发：`BEGIN IMMEDIATE` 先拿写锁，**锁内**再读 `applied_versions()`；`busy_timeout` 到期 → `StorageError`。
   `connect()` 的 PRAGMA 也不再漏裸 `sqlite3.OperationalError`。

### GREEN

```text
$ .venv/bin/python -m pytest tests/test_migration_atomicity.py -q
14 passed in 0.11s

$ .venv/bin/python -m pytest -q
364 passed in 69.06s         # 350 -> 364（+14 条新回归）

$ .venv/bin/ruff check .            -> All checks passed!
$ .venv/bin/ruff format --check .   -> 74 files already formatted
$ .venv/bin/mypy                    -> Success: no issues found in 42 source files

$ .venv/bin/python scripts/reproduce_p0.py
合计 10 项：PRESENT=0  ABSENT=10  BLOCKED=0 / 结论: 全部 P0 缺陷 ABSENT

$ .venv/bin/python scripts/mutation_check.py
变异验证通过：9 项缺陷全部能被对应回归测试捕获

$ shasum -a 256 src/blogfeeds/storage/migrations/0001_initial.sql
c4665dbffc29889eea604accb7ecb41e3cc35a7757d32e099d27f245cb22d7a5   # 与计划基线一致，字节未改
```

真实库升级（**副本**，`data/` 未改动）：`data/blogfeeds.db` 副本升级前
`schema_migrations = (version, applied_at)`、`applied_versions() == [1]`；`migrate()` 后
`newly == []`、多出 `checksum = c4665db…d7a5`、`PRAGMA integrity_check = ok`、
`PRAGMA foreign_key_check = []`。该副本业务表为空（`articles`/`article_versions` 各 0 行），
"业务行与 article_id/version_id 存活"由
`test_legacy_database_gains_checksum_without_touching_business_rows` 用带数据的老库覆盖。

### 剩余风险

- **迁移文件语法受限**：不得含事务控制语句（`BEGIN`/`COMMIT`/`ROLLBACK`/`SAVEPOINT`/`RELEASE` 作语句首
  关键字），不得把 `BEGIN`/`END`/`CASE` 用作未加引号的标识符；不支持嵌套块注释、不支持 `[a]b]`
  形式的方括号转义。违反者报错（不是静默切错）。
- **回填 checksum 不等于历史证据**：0001 的 checksum 是"当前基线"的回填值，P1-C 交付时没有记录过
  文件内容。它只能拦住"今天之后被改写"，不能证明当年执行的就是这些字节。
- **并发上限**：靠 `BEGIN IMMEDIATE` + `busy_timeout`（默认 5s）。超时者得到 `StorageError`
  （CLI 退出码 6），不会退化成部分应用，但需要重试。
- 迁移顺序仍由文件名 4 位数字前缀决定；编号表新增 `0002+` 时必须继续遵守 spec §5。

## G36 + G38（Task 2）：DNS 校验与真正连接绑定；入库路径 DIRECT only

### 复现（同一 fixture，修复前 vs 修复后）

两个 fixture server 监听同一端口的两个回环地址（`::1` 与 `127.0.0.1`），"连接落在哪个地址"
由**哪个实例收到了请求**回答；策略侧的 resolver 只答 `::1`，同时把 `socket.getaddrinfo`
改成对 `rebind.test` 答 `127.0.0.1`（= 攻击者掌控权威 DNS）。脚本走两条路：修复前
（策略校验通过后把**主机名**交给 aiohttp）与修复后（同一个 `AsyncHttpClient`）：

```text
$ .venv/bin/python /tmp/repro_rebinding.py
修复前 (validated, rebound) = (0, 1) | host=rebind.test:55225 client_port=55226
修复后 (validated, rebound) = (1, 0) | status 200
```

修复前：URL 策略判的是 `::1`，实际连接打到了第二次解析的答案 `127.0.0.1`。
该场景已固化为 `tests/test_dns_binding.py::test_rebinding_answer_is_never_dialled`
（断言 `(validated_hits, rebound_hits) == (1, 0)`）。

### 根因（`106b44f`，改前）

- `src/blogfeeds/acquisition/async_http.py:181` `await self.policy.check_async(current)` —— 只返回
  "放行/拒绝"，**解析出的 IP 被丢弃**；
- `:203-204` 随后把主机名交给 aiohttp（默认 resolver），由它**再解析一次** → 两次解析之间可以不同；
- `src/blogfeeds/domain/url_policy.py:250` `_validate_addresses` 的结论只用于判真假，没有变成连接契约；
- legacy 旁路更宽：`fetchers/direct.py:30` 直接 `self.session.get(url)`（无策略、自动跟随重定向）；
  `fetchers/proxy_curl.py:25-26` 拉起 curl 前不做任何目标侧校验，且 `build_command()` 没有 `--resolve`，
  DNS 完全由 curl 自己解析。

### 绑定机制：为什么钉住放在 resolver 里

`PinnedResolver`（`src/blogfeeds/acquisition/pinned_resolver.py`）是
`aiohttp.abc.AbstractResolver` 的实现：连接器问"host→地址"时，它只回答**已通过 URL 策略**的地址，
未登记的 host 抛 `OSError`（**绝不**回退系统解析，失败即关闭）。只替换"解析"这一步，
SNI 与证书校验对象仍是原主机名（`async_http.default_ssl_context`：`CERT_REQUIRED` + `check_hostname`）。

钉住表是**可变的**（`PinnedResolver.pin(host, addresses)`），每跳由
`async_http.py:315` 用当跳 `resolve_and_validate()` 的结果更新，配套
`build_pinned_connector(..., use_dns_cache=False, force_close=True)`（`:79-102`）——不缓存解析结果、
不复用连接，所以"每跳重新钉住"真的生效。

为什么不再"每跳自建 connector + session"（计划原方案）：resolver 属于 connector、connector 属于
session，aiohttp 没有"每请求换 resolver"的公开能力，于是那次实现让一次运行创建 N 个 session，
与 D2 不变量（一次运行恰好一个 `ClientSession`）冲突，且注入的 session 变成"必需但不用"。
把钉住下沉到 resolver 后：**同一个 session 跨跳复用**，`AsyncHttpClient` 自己在 `__aenter__` 里
建它（`build_pinned_session`），在 `aclose()` 里关它；legacy 链由 `legacy_pipeline/core.py` 建
一个带同一钉住表的 session 并传给 fetcher（`build_chain(..., pinned_resolver=...)`）。
钉住的正确性不再依赖"谁拥有 session"，只依赖"连接器的 resolver 是不是这张表"。

钉住表里**只可能**出现通过校验的地址（唯一写入点是 `pin`），所以"连接落在表里的地址"
仍等价于"连接落在已校验地址"；并发下同一主机被多个任务连续 `pin` 也只会换成另一个**已校验**地址。

### 目标侧策略如何到达 fetcher（I2）

- `BaseFetcher` 持有 `url_policy`（默认 `UrlPolicy()` = 完整生产策略）与 `pinned_resolver`，
  由链装配点通过 `attach_target_security(url_policy=..., pinned_resolver=...)` 一次注入
  （`DirectFetcher.__init__` 的签名文本被 D1 变异探针逐字锁定，不能新增参数）；
- `build_chain(settings, session, names, url_policy, pinned_resolver)` 把同一对实例发给链上每个 fetcher；
- 生产链路自带默认值：`AcquisitionService`/`IngestionRunner`/`core.run_async()` 的 `url_policy`
  缺省都是 `None` → fetcher 用 `UrlPolicy()`；CLI 只有 `--allow-private-networks`
  **且** `BLOG_FEEDS_ENV=test` 双闸门通过时才传 `UrlPolicy(allow_private_networks=True)`；
- 测试显式注入：`tests/conftest.py::local_url_policy` = `UrlPolicy(allowed_hosts=["127.0.0.1"])`，
  传给 `core.run_async(url_policy=...)` 或 `fetcher.attach_target_security(...)`。
  没有环境变量开关，默认策略一个字节都没放宽。

装配未完成时的 RED：`13 failed, 381 passed`，其中 12 条是本地 fixture 被
`policy_blocked:private_address` 拒绝（断言本身没问题，是策略没被装配进去），
1 条是 `test_single_session_per_run` 的 `assert 2 == 1`。

### curl 路径（legacy `proxy_curl`）

`ProxyCurlFetcher.fetch()` 先过 `UrlPolicy.resolve_and_validate`，**在子进程启动之前**拒绝私有目标
（策略拒绝 → `POLICY_BLOCKED`，DNS 失败 → `NETWORK_ERROR/dns_error`）；无代理时把已校验地址传给
`curl --resolve host:port:ip`（IPv6 加方括号），并且 `build_command()` 一律带 `--max-redirs 0`、
不加 `-L`：3xx 原样回报为 HTTP 状态，不跟随，因此每一跳都必须回到 Python 侧重过策略。
`tests/test_dns_binding.py::test_proxy_curl_fetcher_validates_target_before_spawning_curl` 由红转绿。

### 代理裁定（G38）

入库路径 **DIRECT only**：`Settings.http_proxy` 非空 → `ProxyNotSupportedError`
（`exit_code = EXIT_CONFIG = 3`，配置错误而不是抓取失败），错误消息点名唯一替代路径
（`--chain proxy_curl`，仅手工排障）。不把代理转发给 aiohttp：远端代理**自己**解析目标，
校验过的地址就不再是实际连接的地址，那样做等于把 G36 作废。文档已同步：
`docs/gotchas.md` G38（现状改为已修 + 残余风险）、`.env.example`（代理说明）、
`errors.py`/`async_http.py` docstring。

### 回归测试

`tests/test_dns_binding.py`（30 条）：已校验地址就是实际连接的地址（`Host` 头与服务端命中数）、
rebinding 复现、连续两次请求按新校验重钉、不可访问网段/云元数据一律拒绝、跨主机重定向重新校验与
重钉、TLS 主机名校验仍以主机名为对象（真握手，证书只对 `good.test` 有效）、钉住解析器拒绝未登记
host、connector 不关 TLS 校验、`http_proxy` 显式报错、生产构造点不注入 session、入库路径不走 legacy
传输栈、legacy 两条 fetcher 先过策略、`--resolve`/`--max-redirs 0` 参数锁定。
`tests/test_fetchers.py`、`tests/test_acquisition.py`、`tests/test_curl_transport.py`、
`tests/test_cli_contract.py`、`tests/test_date_and_stats.py`、`tests/test_feed_validation.py`、
`tests/test_idempotency.py` 的 fixture 构造改为显式注入策略（**断言未放宽**）。

### Gate

```text
$ .venv/bin/python -m pytest -q
394 passed

$ .venv/bin/ruff check . && .venv/bin/ruff format --check . && .venv/bin/mypy
All checks passed! / 76 files already formatted / Success: no issues found in 43 source files

$ .venv/bin/python scripts/reproduce_p0.py
合计 10 项：PRESENT=0  ABSENT=10  BLOCKED=0 / 结论: 全部 P0 缺陷 ABSENT

$ .venv/bin/python scripts/mutation_check.py
变异验证通过：9 项缺陷全部能被对应回归测试捕获

$ bash scripts/verify_p1.sh 2>&1 | tail -3
[OK] gitleaks（工作树）                                  exit=0
[OK] 安全相关 pytest                                      exit=0
gate result: PASS
```

`scripts/mutation_check.py` 的 D2 探针原文字随实现更新（session 现在由
`build_pinned_session(...)` 创建，`async with` 与关闭语义不变）；D1 的
`DirectFetcher.__init__` 签名文本未改动。

### 剩余风险

- **注入 session 的钉住依赖 connector 同源**：只有用 `build_pinned_connector` + 同一个
  `PinnedResolver` 构造的 session 才真的被钉住；测试里注入的裸 `aiohttp.ClientSession` 只能证明
  "逐跳校验 + 不自动跟随"，钉不住地址（生产链路由 `core.run_async` 建钉住 session，已覆盖）。
- **代理路径钉不住**：有代理时解析发生在代理侧，`proxy_curl` 只做目标侧校验；该路径仅限手工排障。
- **钉住表是进程内共享的可变状态**：并发下同一主机的两次校验会先后覆盖表项。表里只会有
  "通过校验"的地址，所以不会连到未校验地址；代价是"某次请求实际用到的是同一主机**另一次已校验**的
  地址"这种无害错位。
- **不做连接复用**（`force_close=True`、`use_dns_cache=False`）：每跳一次握手，抓取 RT 略增；
  这是"每跳重新钉住"的必要代价。
- `check_host`/`check_async` 仍保留给不需要连接契约的调用方（配置/OPML 校验）；请求路径必须走
  `resolve_and_validate`，若将来新增请求路径却只调 `check_async`，钉住会被绕过——目前由
  `async_http.get()` 是唯一传输出口这一点保证，没有静态守卫。

---

## BF-ID-001（Task 3）：身份多键指向不同文章时静默取第一个

### 缺陷：现状 vs 应有行为

| | 现状（`HEAD` = `8b73cdb`） | 应有行为（本任务） |
|---|---|---|
| `external_id` 指 A、URL 别名指 B | 三个键**按顺序**查，命中第一个就 `break`：`external_id` 先查，所以静默复用 A，接着把 B 的 URL 通过 `COALESCE` 写到 A 的 `canonical_url` 上 | 收集**全部**命中 → 判定为冲突 → A、B 都不改，该条目跳过并计数 |
| 同上，但 A 的 `canonical_url` 已被占用 | `UPDATE articles ... canonical_url` 撞 `UNIQUE(source_id, canonical_url)` → `sqlite3.IntegrityError` → **整个信源的事务回滚**（同一源其它正常条目一起丢） | 冲突在**任何写操作之前**判定，一个条目冲突只影响它自己 |
| 历史 `canonical_url` 兜底命中第三篇 | 兜底同样 `break`，把第三篇当成这篇文章 | 归入冲突（`canonical_url_conflict` / `url_alias_collision`），不合并 |
| 冲突后的可见性 | 无任何记录：既没有异常，也没有计数，run 报告与日志里都看不出来 | `IngestSummary.identity_conflicts` + `crawl_runs.failure_categories["identity_conflict_<kind>"]` + `logger.warning("ingest.identity_conflict", extra={...})` |
| 删除/覆盖 | 不删行，但会**改写**已有文章的 `canonical_url`（数据被静默改口径） | 不覆盖、不合并、不删除、不新增版本/观察/别名 |

### 根因（改前，`git show HEAD:src/blogfeeds/storage/repository.py`）

- `:306-346` `_resolve_article()`：三段命中各自 `fetchone()`，**逐键比较、命中即 `break`**。
- `:327-329` 第一段（`article_identities` 按 `external_id` / `url`）：`found = int(row[0]); break` ——
  缺陷本体。命中之后**从不检查另一个键是否指向别处**。
- `:331-338` 第二段（`articles.canonical_url` 兜底）：同一个 `break` 语义。
- `:356-360` 复用分支：`UPDATE articles SET canonical_url = COALESCE(canonical_url, ?)` —— 把
  本次观察到的 URL 无条件写进 `articles`，与"命中已存在文章"的结论无关；也是 `IntegrityError`
  的来源。
- `:364-371` 别名补齐：`ON CONFLICT(...) DO NOTHING` —— 键已被别的文章占用时**静默丢弃**，
  两侧都不报错。这条静默丢弃正是历史库里"`canonical_url` 属 A、URL 别名属 B"形状的来源。
- `:354` 之后没有任何"多实体命中"的判定，也没有任何计数出口：`IngestSummary`（`:43-58`）只有
  new/updated/unchanged/observations 四个整型。

### 修复：`_resolve_article` 改成"收集全部命中 → 判定"（判定表已写进 docstring）

代码位置：`src/blogfeeds/storage/repository.py`（`IdentityConflictKind`、`IdentityConflict`、
`ArticleResolution`、`_resolve_article`、`_identity_article`、`_classify_conflict`、
`_owns_url_other_than`、`_record_identity_conflict`）。

`E` = `external_id` 别名命中，`U` = `url` 别名命中，`C` = 历史 `articles.canonical_url` 兜底命中，
`S = E ∪ U ∪ C`：

| `|S|` | 可观察条件 | 结果 | 该 kind 的测试 |
|---|---|---|---|---|
| 0 | — | 新建文章（`is_new=True`） | `test_guid_unchanged_url_changed_reuses_article_and_adds_alias` |
| 1 | — | 复用该文章，并把本次观察到的键补成别名 | `test_url_unchanged_guid_changed_reuses_article_and_adds_alias`、`test_same_title_different_article_is_not_merged`、`test_cross_source_republication_keeps_two_articles` |
| ≥2 | `E`、`U` 各指一篇，`E` 那篇**已有别的 URL** | `external_id_reuse` | `test_external_id_reuse_across_urls_is_a_conflict` |
| ≥2 | `E`、`U` 各指一篇，`E` 那篇**没有 URL** | `multi_key_different_entity` | `test_guid_and_url_pointing_at_different_articles_is_a_conflict`、`test_conflict_does_not_stop_the_rest_of_the_source`、`test_conflict_in_one_source_does_not_block_the_other_source` |
| ≥2 | `C` 命中 `E ∪ U` 之外的文章，且 `E` 非空 | `canonical_url_conflict` | `test_canonical_url_conflict_is_a_conflict` |
| ≥2 | `C` 命中 `E ∪ U` 之外的文章，且 `E` 为空 | `url_alias_collision` | `test_url_alias_collision_is_a_conflict` |

**为什么 `external_id_reuse` 与 `multi_key_different_entity` 是两个 kind 而不是一个**：判据不是
"判定顺序"，而是对**已存状态**的查询结论（维护者可用一条 SQL 复核）：

```sql
-- external_id_reuse：GUID 指向的那篇自己已经写着另一个 URL（GUID 此前跟着别的 URL 出现过）
SELECT canonical_url FROM articles WHERE article_id = :a;          -- 非空且 != 候选 URL
SELECT identity_value FROM article_identities
 WHERE article_id = :a AND identity_type = 'url';                  -- 或有一条 != 候选 URL
-- multi_key_different_entity：GUID 指向的那篇一个 URL 都没有（当初只靠 GUID 建起来）
-- 即上面两个查询都为空
```

**后两行（`canonical_url_conflict` / `url_alias_collision`）只在"已经存在的冲突库"里出现**：
`articles.canonical_url` 指向某篇，但同一 URL 的别名行在另一篇或根本不存在。旧实现的
"逐键 `break` + `ON CONFLICT DO NOTHING`"能写出这种形状（见根因 `:364-371`），**当前代码已
写不出**——所以这两个用例用显式 SQL 构造该历史形状（`insert_legacy_article`），并在测试 docstring
里说明。`E` 是否为空区分"还有一个 GUID 可判定归属、确实涉及三篇"与"只有 URL 可看、别名已被占用"。

`observed_at` 原样透传调用方给出的 `stamp`；`IdentityConflict.article_ids` 是全部命中
（升序去重），冲突时 `ArticleResolution.article_id is None`，**调用方跳过该条目**。

### 为什么不抛异常（而返回结果对象）

`ingest_source()` 一个信源一个事务，在事务里抛异常会把**同一信源其它正常条目**一起回滚，正好
违反"一个条目不得污染整轮"。因此冲突在**任何写操作之前**判定并返回，由 `ingest_source` 跳过并
计数（既有 `IncompleteIdentityError` 的位置留给 P2-B Task 2 的"两个键都缺"）。本任务**没有**
新增异常类型：需求给的是"抛专用异常**或**记录可复核状态"，计划选后者；加一个不会被 `raise` 的
异常类就是死代码。

### 证据的可持久化程度（本阶段 vs P2-B）

冲突在本阶段存活于三处：`IngestSummary.identity_conflicts`（当轮返回）、
`crawl_runs.failure_categories["identity_conflict_<kind>"]`（**落库、可事后查询**）、
`logger.warning("ingest.identity_conflict", extra={run_id, source_id, kind, external_id, url,
title, article_ids, observed_at})`（全部候选 `article_id` 在日志里）。**可逐条查询的冲突表归
P2-B 的迁移 0002**——本阶段不新增迁移编号（0001 已被 checksum 锁定，且 Gate 测试断言迁移目录
只有 `0001_initial.sql`）。已在 P2-B 计划的 Task 3（0002）里加了一条显式要求：0002 必须建表
持久化"P2-B.0 目前只会计数"的冲突证据，否则那张表永远不会被建。

`failure_categories` 的值形状从此不再全是整数（P2-B.0 Task 4 的 `abandoned` 会是对象）。
当前读它的地方都不假设 `int`：`cli_fetch.py:180-184`（`json.dumps` 原样输出）、
`cli_fetch.py:247`（打印原始字符串）、`scripts/live_audit.py:91`、`scripts/benchmark.py:113`
（均 `dict(...)` 透传）。`_record_identity_conflict` 自己写入时也按"非 `int` 的旧值当作 0"处理，
不会把对象值覆盖坏。

### RED（新测试 vs 旧判定）

```text
$ git worktree add /tmp/bfid001-red HEAD && cp tests/test_identity_conflict.py /tmp/bfid001-red/tests/
$ (cd /tmp/bfid001-red && .venv/bin/python -m pytest tests/test_identity_conflict.py -q)
tests/test_identity_conflict.py:39: in <module>
    from blogfeeds.storage.repository import IdentityConflictKind
E   ImportError: cannot import name 'IdentityConflictKind' from 'blogfeeds.storage.repository'
ERROR tests/test_identity_conflict.py
1 error in 0.13s          # 判定接口此前根本不存在
```

接着只把**接口**（enum/dataclass/`IngestSummary.identity_conflicts`）加上、判定仍是旧的
"逐键 `break`"（等价于 HEAD 的逻辑），行为层的 RED：

```text
$ .venv/bin/python -m pytest tests/test_identity_conflict.py -q
9 failed, 4 passed in 0.75s

E  sqlite3.IntegrityError: UNIQUE constraint failed: articles.source_id, articles.canonical_url
   # test_guid_and_url_pointing_at_different_articles_is_a_conflict：
   # 静默选中 A 后把 B 的 URL 写进 A.canonical_url，撞唯一约束 -> 整个信源事务回滚
E  AssertionError: assert {} == {'external_id_reuse': 1}
   # test_external_id_reuse_across_urls_is_a_conflict：旧逻辑静默复用 A，没有冲突记录
E  AssertionError: assert {} == {'url_alias_collision': 1}
   # test_url_alias_collision_is_a_conflict：旧逻辑静默选中 URL 别名那篇
FAILED ... test_guid_and_url_pointing_at_different_articles_is_a_conflict
FAILED ... test_external_id_reuse_across_urls_is_a_conflict
FAILED ... test_url_alias_collision_is_a_conflict
FAILED ... test_canonical_url_conflict_is_a_conflict
FAILED ... test_conflict_does_not_stop_the_rest_of_the_source
FAILED ... test_conflict_in_one_source_does_not_block_the_other_source
FAILED ... test_resolution_returns_typed_conflict_evidence_without_writing
FAILED ... test_conflict_is_readable_from_the_run_row_afterwards
FAILED ... test_run_report_shows_the_conflict_count_and_the_run_completes
```

4 条"不是冲突"的用例（GUID/URL 单键变化、同名不同文章、跨源转载）在旧逻辑下**也是绿的**——
它们是"修完别把正常复用改坏"的护栏，本来就不该在 RED 阶段失败。

### GREEN

```text
$ .venv/bin/python -m pytest tests/test_identity_conflict.py -q
13 passed in 0.63s

$ .venv/bin/python -m pytest -q
407 passed in 80.83s          # 基线 394 + 13 条新增

$ .venv/bin/ruff check . && .venv/bin/ruff format --check . && .venv/bin/mypy
All checks passed! / 77 files already formatted / Success: no issues found in 43 source files

$ .venv/bin/python scripts/reproduce_p0.py
合计 10 项：PRESENT=0  ABSENT=10  BLOCKED=0 / 结论: 全部 P0 缺陷 ABSENT

$ .venv/bin/python scripts/mutation_check.py
变异验证通过：9 项缺陷全部能被对应回归测试捕获
```

### 这次测试实际记下来的冲突（每条都是"行数 + 归属"断言）

| 用例 | 场景 | 记下的 kind | 断言要点 |
|---|---|---|---|
| `test_guid_and_url_pointing_at_different_articles_is_a_conflict` | `external_id`→A（A 没有 URL）、URL→B | `multi_key_different_entity` | 三表快照前后**逐字节相同**；`articles` 仍 2 行；`/b` 仍属 B；run 行里 `identity_conflict_multi_key_different_entity: 1` |
| `test_external_id_reuse_across_urls_is_a_conflict` | GUID 已属 A（A 有自己的 `/a`），本次带 B 的 `/b` | `external_id_reuse` | 快照不变；`/b` 属 B；`guid-G` 仍属 A |
| `test_url_alias_collision_is_a_conflict` | URL 别名属 B，同一 URL 又是 A 的历史 `canonical_url`，且本次没有 `external_id` | `url_alias_collision` | 快照不变；URL 别名**不得改挂**到 A |
| `test_canonical_url_conflict_is_a_conflict` | `external_id`→A，历史 `canonical_url` 命中第三篇 | `canonical_url_conflict` | 快照不变；第三篇不受影响 |
| `test_conflict_does_not_stop_the_rest_of_the_source` | 同源一条冲突 + 一条正常 | `multi_key_different_entity` | `new_articles == 1`，正常条目落到新 `article_id=3` |
| `test_conflict_in_one_source_does_not_block_the_other_source` | 同一轮 s1 冲突、s2 正常 | `multi_key_different_entity` | s2 的 URL 键在其作用域内落到新文章 |
| `test_conflict_is_readable_from_the_run_row_afterwards` | 同一轮两次冲突 | `multi_key_different_entity` | `crawl_runs.failure_categories` 里计数**累加**为 2 |
| `test_run_report_shows_the_conflict_count_and_the_run_completes` | 真 CLI 链路：预置冲突后跑一轮两个源 | `multi_key_different_entity` | 两个源都成功；报告与 `crawl_runs` 都有 `identity_conflict_...: 1`；新条目照常入库 |

计数并入 run 报告的位置在 `IngestionRunner.run()`（`application/fetch_service.py`），**不放**
`finish_run()`：Task 4 会重写运行生命周期，放进 `finish_run()` 的合并会被那次重写静默丢掉
（代码里留了同义注释）。

### 剩余风险

- **已存在的冲突库不会自愈，也不会被自动清理**。本任务的判定只保证"新的观测不再改写/合并/删除"，
  已经写坏的行（`canonical_url` 属 A、URL 别名属 B，或同一 URL 有两篇）仍然留在库里，读侧看到
  的仍是旧结论。人要做的事：按上面两条 SQL 找出"别名归属 ≠ canonical_url 归属"的文章对，
  逐对人工判定哪一篇是真文章，然后（P2-B 建好冲突表之后）用一次性脚本合并/改挂并留审计记录；
  **不要**直接 `DELETE` 文章——`article_versions` / `article_observations` 会跟着级联删掉。
- **冲突会让该条目在本轮"消失"**（不建版本、不记观察）。run 报告只给计数，不给每一条明细；
  逐条明细现在只有日志（`ingest.identity_conflict`）。要让运营/排障界面看到列表，得等 0002。
- **分类依赖"URL 是唯一证据"这类历史形状**：`canonical_url_conflict` / `url_alias_collision` 在
  正常写入路径下已不可能产生，只能来自旧库或人工改库。若将来有人手工清理 `article_identities`，
  这两类会重新出现——这是设计意图（宁可报冲突，不可静默合并），但需要读日志的人知道。
- **两个键都缺（只有标题）的条目仍走现状**：每轮新增一行 `articles`，归 P2-B Task 2 的
  `IncompleteIdentityError`（gotchas G35）。本任务在 `_resolve_article` 的 docstring 里指回该任务，
  没有在这里补"按标题判重"——那会制造跨文章误合并。
- **`failure_categories` 的值不再全是整数**（本轮新增 `identity_conflict_*`，Task 4 还会加
  `abandoned` 对象）。目前没有读侧假设 `int`；将来新增读侧时不得假设（已写进
  `_record_identity_conflict` 的 docstring）。

## BF-RUN-001（Task 4）：run 行在抓取之后才写；中断后永久 `running`；一个源入库失败带走整轮

### 缺陷：三件事共用一个根因——"运行记账"没有跟着执行走

| | 修复前（`HEAD` = `977c053`） | 修复后（本任务） |
|---|---|---|
| run 行的创建时机 | `await service.run()` **返回之后** 才 `_start_run(report)`（`fetch_service.py:124-128`）。92 个源全部抓完（实测 77 s）之前，库里**没有**这一轮的任何行 | 抓取**之前** `start_run(..., status='running')`；抓取期间库里查得到 |
| 抓取期崩溃 | 这轮从未存在过：无行、无尝试、无证据，"到底跑没跑过"无法回答 | run 行在；尝试行逐次落库；下一次启动标 `failed` + `abandoned` 证据 |
| 入库期崩溃 / `kill -9` | `crawl_runs.status='running'` 永远留着，**没有任何代码路径**会收尾它 | `recover_stale_runs()` 在每次 `run()` 启动时收尾（幂等、只碰 `running`） |
| 一个源入库抛错 | 异常冒出循环（`fetch_service.py:129-171` 无隔离），后面的源一个都不入库，`finish_run` 不执行 | 该源记 `ingest_failed` 尝试行 + `failure_categories["ingest_failed_<class>"]`，不推进 ETag，循环继续，run 照常收尾 |
| 入库后崩溃的可见性 | 同上：`running` 永久残留在库里，`db check` 只能说"有这个 run"，不能说它死了 | `failure_categories["abandoned"]` 带 `detected_at` / `started_at` / `reason` / `last_attempt_at` / `attempts` |

### 复现：抓取期间 `crawl_runs` 里到底有没有这一轮

探针放在 `Repository.store_raw`——它在**每个成功响应解析后、入库之前**被调用，也就是"抓取阶段正在
进行"的真实时刻。同一份脚本在两个代码树上各跑一次（`/tmp/probe_run_visibility.py`，两个源
`/ok.xml` + `/atom.xml`）：

```text
$ git worktree add -f /tmp/bf-run001-before HEAD          # 977c053，未修
$ .venv/bin/python /tmp/probe_run_visibility.py /tmp/bf-run001-before
抓取期（每个成功响应解析后）crawl_runs 快照：
    []
    []
收尾后： ('20261214T105815Z-89825d70', 'completed', '2026-12-14T10:58:15.064267Z') new_articles = 3

$ .venv/bin/python /tmp/probe_run_visibility.py .          # 修复后
抓取期（每个成功响应解析后）crawl_runs 快照：
    [('20261214T105815Z-cb578f5b', 'running', None)]
    [('20261214T105815Z-cb578f5b', 'running', None)]
收尾后： ('20261214T105815Z-cb578f5b', 'completed', '2026-12-14T10:58:15.714970Z') new_articles = 3
```

同一件事的单元级断言在 `tests/test_run_recovery.py::test_run_row_exists_while_fetching`：探针在
抓取期间读到 `status='running'` 且 `finished_at IS NULL`，并顺带验证 `note_run_progress()` 把
`attempted_sources` 刷成 `1 -> 2`（"抓取期就能看到进度"）。

### 生命周期：改前 / 改后

改前（`git show 977c053:src/blogfeeds/application/fetch_service.py:118-171`）：

```text
run()
 ├─ ensure_schema(); sync_sources()
 ├─ await service.run()                    ← 92 源全抓完（77 s），库里没有本轮任何行
 ├─ _start_run(report)                     ← 此刻之前崩溃 = 这轮从未存在过
 ├─ for result in report.source_results:
 │    ├─ record_attempt()                  ← 全部抓完之后才逐源补写
 │    ├─ ingest_source()                   ← 一个源抛错 -> 冒到 run() 外，后面的源全丢
 │    └─ commit_state()                    ← 入库后才推进 ETag（这条是对的，保留）
 └─ finish_run(report, status='completed') ← 不走完就永久 'running'，无人收尾
```

改后：

```text
run(run_id=None)
 ├─ ensure_schema()
 ├─ repository.recover_stale_runs(now=clock(), stale_after_seconds=3600)   ← 收上一轮的尸体
 ├─ repository.sync_sources()
 ├─ repository.start_run(run_id, started_at, status='running')             ← 抓取之前
 ├─ await service.run(run_id=run_id):
 │    ├─ attempt_sink  -> record_attempt()     每次尝试（含将重试的失败）各一行，独立事务
 │    ├─ raw_sink      -> raw_objects          内容寻址落盘（不变）
 │    └─ result_sink   -> note_run_progress()  该源结束即刷新 attempted/failed（不等到全轮结束）
 ├─ for result in report.source_results:
 │    ├─ skip: 失败/304/取消 -> commit_state() 这次尝试就是全部后果
 │    ├─ try: ingest_source()（一源一事务）
 │    │    except Exception: record_attempt(status='ingest_failed') + failure_categories + 不推进 ETag + continue
 │    └─ commit_state()                        ← 只有入库提交后才推进 ETag
 ├─ 合并 identity_conflicts（BF-ID-001）+ ingest_failed_* 到 report.failure_categories
 └─ finish_run(status = cancelled | failed | completed)
```

`asyncio.CancelledError` 单独处理：先 `finish_run(status='cancelled')` 再 `raise`（取消不是失败，
G40 的退出码问题不归本任务）。

### `abandoned`：为什么是 `failed` + 对象证据，而不是新状态值

`crawl_runs.status` 的 CHECK 只允许 `running` / `completed` / `cancelled` / `failed`，且
`fetch_attempts`、`article_observations` 两张表有外键指向 `crawl_runs(run_id)`——本阶段不新增迁移
编号（见计划"为什么不新增迁移编号"），所以"被 kill -9 的 run"用**既有**的 `failed` 表达，
证据放进 `failure_categories`：

```json
{"abandoned": {"detected_at": "...Z", "started_at": "...Z",
                "reason": "stale_running_on_startup",
                "last_attempt_at": "...Z" | null, "attempts": 3}}
```

下面是**真 `kill -9`** 之后捕获的真实行（`/tmp/probe_kill9.py`：父进程起 fixture server，子进程
跑一轮 `/ok.xml` + `/slow?ms=5000`，父进程 `SIGKILL` 子进程后再触发恢复）：

```text
kill -9 前的行： {'run_id': 'killed-run', 'status': 'running', 'finished_at': None}
子进程 PID： 24334 抓取进行中（/slow 睡 5s）
kill -9 之后： {'run_id': 'killed-run', 'status': 'running', 'finished_at': None}
恢复返回： [{"run_id": "killed-run", "started_at": "2026-12-14T10:58:27.007937Z",
  "last_attempt_at": "2026-12-14T10:58:27.016538Z", "attempts": 1,
  "detected_at": "2026-12-14T10:58:27.235651Z"}]
恢复后的 crawl_runs 行：
    run_id             killed-run
    status             failed
    started_at         2026-12-14T10:58:27.007937Z
    finished_at        2026-12-14T10:58:27.235651Z
    duration_ms        227
    failure_categories {"abandoned": {"attempts": 1,
        "detected_at": "2026-12-14T10:58:27.235651Z",
        "last_attempt_at": "2026-12-14T10:58:27.016538Z",
        "reason": "stale_running_on_startup",
        "started_at": "2026-12-14T10:58:27.007937Z"}}
```

同一次实验的单源版本（`/slow?ms=5000` 一个源，还没完成任何一次尝试就被杀）给出
`"attempts": 0, "last_attempt_at": null`：`attempts` 与 `last_attempt_at` 如实反映"抓到哪一步"，
不是填出来的。

判定阈值与边界：

* 触发条件 `status='running' AND started_at < now - stale_after_seconds`，默认
  `stale_after_seconds = 3600`（远大于 `run_timeout_seconds` 默认 180s：判据是"上一轮已经死透"，
  不是"这轮跑得久了"，并发长跑不能被误收）。测试注入 `0` / `3600`。
* `UPDATE ... WHERE run_id = ? AND status = 'running'`——即使判定与更新之间有人收尾了这一行，也不会
  被覆盖；`completed` / `cancelled` / `failed` 一律不动（"绝不静默改写历史"）。
* 幂等：第二次调用返回 `[]`，`tests/test_run_recovery.py::test_stale_running_run_is_recovered_as_failed_with_abandoned_evidence`
  直接断言整行 dict **逐字段相同**。
* 触发点挂在 `run()` 启动路径（`test_startup_recovers_stale_runs_before_fetching`），并打
  `logger.warning("ingest.runs_recovered", extra={count, run_ids, reason})`。

### 隔离：一个源的入库失败凭什么只影响它自己

三层，缺一不可：

1. **事务边界本来就是"一源一事务"**：`Repository.ingest_source()` 内部一个 `Database.transaction()`，
   异常由 `transaction()` 自己 `rollback()`（`database.py`）——该源的条目一行都不留，别的源还没开始。
2. **异常在调用点就地收敛**：`IngestionRunner._ingest_report()` 对每个源 `try/except Exception`，
   记三处（尝试行 / `failure_categories` / `logger.error("ingest.source_failed")`）后 `continue`。
   `except Exception` 不覆盖 `BaseException`：`KeyboardInterrupt` / `SystemExit` / `CancelledError`
   仍然向上走（真的被杀掉时，恢复机制接手，见上一节）。
3. **ETag 不推进**：`commit_state()` 只在 `try` 成功后才调用，所以"入库失败"的源下一轮还会重新抓，
   条目不会因为一次持久化失败而永久停在 304。

分类键映射写死在 `fetch_service.classify_ingest_error()`（顺序不能倒：`IntegrityError` 是
`DatabaseError` 的子类）：

| 异常 | 键 |
|---|---|
| `sqlite3.IntegrityError`（外键/唯一约束） | `ingest_failed_integrity` |
| `sqlite3.OperationalError`（含 `database is locked`、`disk is full`） | `ingest_failed_operational` |
| 其它 `sqlite3.DatabaseError` | `ingest_failed_database` |
| `StorageError` | `ingest_failed_storage` |
| `OSError`（raw store 写盘失败） | `ingest_failed_oserror` |
| 其它 | `ingest_failed_<exc.__class__.__name__.lower()>`（如 `ingest_failed_runtimeerror`） |

计数同时把该源从原来的成功桶挪到 `failed_sources`（否则同一源既算成功又算失败，报告自相矛盾）；
`status` 仍按"有取消->cancelled；尝试源全失败->failed；否则 completed"映射，所以
"一个源入库失败"的 run 仍然是 `completed` + `failed_sources=1`（`tests/…::test_one_source_ingest_failure_does_not_poison_the_run`
断言 `failed_sources == 1 and successful_sources == 1`）。

两条硬证据：

* `test_database_locked_is_a_classified_failure` **不是**注入一个写着 locked 的异常：第二个连接
  `BEGIN EXCLUSIVE` 真实持锁，`busy_timeout=50ms` 到期后 `sqlite3` 自己抛 `database is locked`；
  断言该源 `ingest_failed_operational`、ETag 未推进、下一个源 1 篇照常入库、`integrity_check() == "ok"`、
  `foreign_key_check() == []`。
* `test_one_source_ingest_failure_does_not_poison_the_run` 注入外键违约（`IntegrityError`），
  额外断言 `fetch_attempts` 里那一行的 `status='ingest_failed'` / `error_code='ingest_failed'` /
  `error_message` 带异常类名（排障不必猜）。

### 重复 `run_id`：选"续跑"，不选"报错"

`Repository.start_run()` 返回 `bool`（`True` = 新建，`False` = 该 `run_id` 已存在）。已存在时把该行
重新置为 `running`、**不**新建、**不**清空计数、**不**删文章；`run()` 打
`logger.warning("ingest.run_resumed")`。

选续跑的理由（写在 `start_run()` 的 docstring 里）：`run_id` 由调用方显式给出时，那个值就是"这一轮
的身份"；进程被 `kill -9` 之后用同一个 `run_id` 重跑是最自然的补救路径，报错会让"死在半路的这一轮"
永远无法收尾。安全性来自文章身份解析本身幂等（BF-ID-001 的判定表），外加
`article_observations` 的 `UNIQUE(article_id, run_id)`。断言：
`test_repeated_run_id_is_resumed_without_duplicates` → `crawl_runs` 1 行、`articles` 2 行、
`article_observations` 2 行、第二次 `new_articles == 0`、终态 `completed`。

### Run vs Job（这是界线，不是实现）

* **Run** = 一次进程内的采集执行（`crawl_runs` 一行）。它会中断，中断后由 `recover_stale_runs()`
  标成 `failed` + `abandoned` 证据。
* **Job** = P2-C 的持久预约单元（租约/重试/幂等键）。worker 领到 job 之后**再创建** run。
* 两者**不合并**成一张表，本阶段不新增列；将来要关联由 P2-C 按迁移规则新增列并修订 spec §5 编号表。
  同一条界线也写进 `docs/gotchas.md` G44。

### 连带修改：`tests/test_ingestion_e2e.py::test_etag_is_not_committed_when_ingest_crashes`

该用例原本 `with pytest.raises(RuntimeError)` 断言"入库崩溃会把异常丢给调用方"。BF-RUN-001 的隔离
**按设计**不再让单个源的入库异常冒出 `run()`，所以这条**期望**必须改——但它的**保证**没有放宽，
改成断言更严的三件事（`test_etag_is_not_committed_when_ingest_fails`）：

```python
failed = asyncio.run(runner.run())                      # 不再 raise
assert runner.state_store.get("src-0").etag is None     # ETag 仍不推进
assert row["finished_at"] is not None                   # run 仍然收尾
assert json.loads(row["failure_categories"])["ingest_failed_runtimeerror"] == 1   # 失败有账
assert runner.db.table_counts()["articles"] == 0
# 下一轮：不是 304、补入 2 篇、ETag 才推进
```

`test_run_records_are_queryable`（`runs[0]["new_articles"] == 2`、`finished_at` 非空）**未改动**即通过。

### RED（新测试 vs 旧代码）

先按"缺失的接口"看 RED（新测试在未改代码上一条都跑不起来）：

```text
$ git worktree add /tmp/bf-run001-red HEAD && cp tests/test_run_recovery.py /tmp/bf-run001-red/tests/
$ .venv/bin/python -m pytest tests/test_run_recovery.py -q
E   TypeError: IngestionRunner.__init__() got an unexpected keyword argument 'stale_after_seconds'
14 failed in 7.34s
```

接口缺失不是行为缺陷的证据，所以再把**接口补上、行为仍是旧的**（worktree 里给
`start_run` 加关键字计数、`note_run_progress` / `recover_stale_runs` 做成空实现、
`stale_after_seconds` 收下不用，顺序仍是"抓完才写"），行为层 RED：

```text
$ .venv/bin/python -m pytest tests/test_run_recovery.py -q      # 接口 shim + 旧的执行顺序
FAILED test_run_row_exists_while_fetching - AssertionError: 抓取期间 run 行必须已经存在
FAILED test_crash_during_fetch_keeps_recoverable_trace - AssertionError: 崩溃前 run 行必须已经落库
FAILED test_crash_inside_ingest_loop_keeps_persisted_articles - assert 'running' == 'failed'
FAILED test_one_source_ingest_failure_does_not_poison_the_run
        - sqlite3.IntegrityError: FOREIGN KEY constraint failed   ← 异常冒出 run()
FAILED test_database_locked_is_a_classified_failure
        - sqlite3.OperationalError: database is locked            ← 同上
FAILED test_stale_running_run_is_recovered_as_failed_with_abandoned_evidence
FAILED test_recovery_ignores_runs_younger_than_the_threshold
FAILED test_recovery_never_touches_finished_runs
FAILED test_startup_recovers_stale_runs_before_fetching
FAILED test_identity_conflicts_still_land_in_failure_categories
FAILED test_cancellation_finishes_the_run_as_cancelled
FAILED test_clock_is_used_for_the_run_row                           # 行时间用的是 service 的时钟
12 failed, 2 passed in 7.62s
```

通过的 2 条是**护栏**，不是缺陷复现：`test_repeated_run_id_is_resumed_without_duplicates` 与
`test_rerun_does_not_duplicate_articles`——旧代码的 `ON CONFLICT(run_id) DO NOTHING` 恰好也已经
"复用那一行"，且文章身份解析本来就幂等。它们在 RED 阶段就该绿（修完别把这两件事改坏）。

### GREEN

```text
$ .venv/bin/python -m pytest tests/test_run_recovery.py -v
14 passed in 7.54s
  test_run_row_exists_while_fetching
  test_crash_during_fetch_keeps_recoverable_trace
  test_crash_inside_ingest_loop_keeps_persisted_articles
  test_stale_running_run_is_recovered_as_failed_with_abandoned_evidence
  test_recovery_ignores_runs_younger_than_the_threshold
  test_recovery_never_touches_finished_runs
  test_startup_recovers_stale_runs_before_fetching
  test_one_source_ingest_failure_does_not_poison_the_run
  test_database_locked_is_a_classified_failure
  test_repeated_run_id_is_resumed_without_duplicates
  test_rerun_does_not_duplicate_articles
  test_identity_conflicts_still_land_in_failure_categories
  test_cancellation_finishes_the_run_as_cancelled
  test_clock_is_used_for_the_run_row

$ .venv/bin/python -m pytest -q
421 passed in 85.37s            # 基线 407 + 14

$ .venv/bin/ruff check . && .venv/bin/ruff format --check . && .venv/bin/mypy
All checks passed! / 78 files already formatted / Success: no issues found in 43 source files

$ .venv/bin/python scripts/reproduce_p0.py
合计 10 项：PRESENT=0  ABSENT=10  BLOCKED=0 / 结论: 全部 P0 缺陷 ABSENT

$ .venv/bin/python scripts/mutation_check.py
变异验证通过：9 项缺陷全部能被对应回归测试捕获

$ bash scripts/verify_p1.sh 2>&1 | tail -3
[OK] gitleaks（工作树）                                  exit=0
[OK] 安全相关 pytest                                      exit=0
gate result: PASS
```

### 剩余风险

- **`kill -9` 落在"最后一个源入库提交"与 `finish_run()` 之间**：文章已在库（事务已提交），但
  `crawl_runs` 仍是 `running` 且计数为 0。下一次启动会把它标成 `failed` + `abandoned`，于是
  "这一轮到底收了几篇"这件事在 run 行上看着像 0。可核对的口径是
  `SELECT source_id, COUNT(*) FROM article_observations WHERE run_id=?`（`crawl_runs` 的计数是
  派生数据，不是真相）；`abandoned.attempts` 说明抓取走到了哪一步。要根治需要每篇文章提交后再刷一次
  run 计数（每源一次额外写），本阶段没做——留 P2-C 的 job/run 模型一起处理更合适。
- **`note_run_progress()` 只刷 `attempted/failed`**：`successful/empty/not_modified/cancelled` 仍在
  `finish_run()` 一次性写回。被中断的 run 里这几个数会是 0，而不是"死前的中间值"。
- **恢复阈值是"进程外的判断"**：`stale_after_seconds` 默认 3600 是策略而非事实。两个进程同时跑
  （今天的 CLI 行为没有互斥锁）时，慢的那一轮可能被快的下一轮判死；反过来一个跑超过一小时的正常
  长跑，也会被下一次启动误收。当前不并发跑 fetch，故风险停留在"将来有人并发跑"。
- **`abandoned` 计数不可累加**：同一 `run_id` 被续跑并再次被杀，`failure_categories["abandoned"]`
  会被后一次覆盖（对象不是计数器）。历史痕迹仍在 `fetch_attempts` 与日志里。
- **`ingest_failed_*` 只在 `finish_run()` 落库**：本轮入库失败若紧接着进程被杀，那几条分类不会出现在
  库里（该源的 `fetch_attempts.status='ingest_failed'` 行仍然在，是它自己的持久证据）。
- **`attempt_number` 在入库失败行上 +1**：`fetch_attempts` 没有 `(run_id, source_id, attempt_number)`
  唯一约束，这一行是"抓取那次成功尝试之后的入库阶段失败"，`status='ingest_failed'` 是它的类型标记。
  想按"HTTP 尝试次数"统计的人必须过滤掉 `status='ingest_failed'`。

---

## Gate G2-B0

### 结论

**`G2-B0 PASS`**（2026-12-14T11:13:54Z 采集，分支 `p2b0/critical-hardening`，实测 HEAD `a7c18ca`）。

* 机器输出在 `docs/evidence/P2/critical-hardening-gate.md`：由 `scripts/verify_p2b0.sh` 逐项生成，
  每条都带**真实命令 + 真实退出码 + 输出摘要**，末尾 `gate result: PASS`。本节是结论与解释，
  不是替代品——数字对不上时以那份文件为准。
* 那次运行发生在**代码 + 脚本**提交 `a7c18ca` 上（本节与下游文档随后提交），所以证据指向它测量的
  代码状态，而不是"文档提交的 HEAD"。
* **CI：NOT RUN**。没有 Run ID 就写 NOT RUN（gotchas G43）：本地门禁与 CI 是两个独立事实。
  P2-A 的 run `49240886926`（`docs/evidence/ci-run.md`）**不覆盖**本阶段。
  `tests/test_p2b0_gate.py` 让 CI 一旦跑起来就自动守住本阶段的结构约定（见下"CI"行）。
* 门禁规则（与 `docs/ROADMAP.md` 同一句）：**G2-B0 未 PASS → P2-B 不启用 HTML 正文提取**——
  P2-B Task 4 / 5 / 7 不得开始，`fetch` 不得接入 `--extract`。
* 脚本名：本次任务指派为 `scripts/verify_p2b0.sh`（计划正文写作 `scripts/verify_g2b0.sh`，
  检查项与之逐条对应，见 `docs/AGENT_HANDOFF.md` §6）。

### 条件逐条

| 条件 | 状态 | 命令 | 实际输出摘要 |
|---|---|---|---|
| 迁移原子性（BF-DB-001） | PASS | `pytest tests/test_migration_atomicity.py -q` | `14 passed`。失败迁移回滚后 `sqlite_master` 对象集合 / 业务行数 / `applied_versions()` 三者不变；marker 写失败不留表；SIGKILL 中途不留半套 schema；两个进程并发只应用一次 |
| checksum（BF-DB-001） | PASS | `pytest tests/test_migration_atomicity.py -q` + Gate §4 | `0001` 的 `sha256 = c4665dbf…d7a5`；篡改已应用文件 → `StorageError`（含 checksum 与文件名）且**不应用**新迁移；老库升级补 `checksum` 列并按当前基线回填，`newly == []` |
| 本阶段未新增迁移编号 | PASS | `bash scripts/verify_p2b0.sh` §4 | 迁移目录清单 = `0001_initial.sql`（唯一）；`applied_versions() == [1]`；`verify_applied_migrations() == [1]` |
| 唯一 schema 变化 = `schema_migrations.checksum` | PASS | `pytest tests/test_p2b0_gate.py::test_only_schema_difference_from_a_pre_phase_database_is_the_checksum_column` | 10 张表逐表比较 `PRAGMA table_info`：`before == after`，唯 `schema_migrations` 由 `[version, applied_at]` 变成 `[version, applied_at, checksum]` |
| DNS 解析与连接绑定（G36） | PASS | `pytest tests/test_dns_binding.py -q` | `30 passed`。rebinding 复现 `(validated_hits, rebound_hits) == (1, 0)`；证据是"哪个实例收到请求 + `Host` 头"，不是"策略函数被调用过"；TLS 主机名校验对象仍是原主机名 |
| 代理裁定（G38） | PASS | `pytest tests/test_dns_binding.py -q` + `tests/test_p2b0_gate.py::test_g38_http_proxy_on_the_ingest_path_is_a_config_error` | `http_proxy` 非空 → `ProxyNotSupportedError`，`exit_code == EXIT_CONFIG == 3`，**在建立任何连接之前**；代理从不转发给 aiohttp |
| 身份多键冲突（BF-ID-001） | PASS | `pytest tests/test_identity_conflict.py -q` | `13 passed`。GUID 指 A、URL 指 B：A、B 都不改、不合并、不删除，`articles`/`article_identities`/`article_versions` 快照逐字段相同；kind 落 `crawl_runs.failure_categories["identity_conflict_*"]` |
| run 生命周期与恢复（BF-RUN-001） | PASS | `pytest tests/test_run_recovery.py -q` | `14 passed`。抓取期间 `crawl_runs` 已有 `status='running'` 行；真实 `kill -9` 后下一次启动把陈旧行收尾为 `failed` + `failure_categories["abandoned"]`（含 `attempts`/`last_attempt_at`）；单源入库失败只影响自己 |
| P0 探针 | PASS | `python scripts/reproduce_p0.py` | `合计 10 项：PRESENT=0  ABSENT=10  BLOCKED=0` / `结论: 全部 P0 缺陷 ABSENT` |
| 变异验证 | PASS | `python scripts/mutation_check.py` | `变异验证通过：9 项缺陷全部能被对应回归测试捕获`（9 条都标 `FAIL -> PASS`） |
| SQLite 完整性 / 外键 | PASS | `bash scripts/verify_p2b0.sh` §4 | 全新库（迁移后）`integrity_check() == "ok"`、`foreign_key_check() == []`；失败迁移、恢复、冲突路径的用例各自另断言一遍 |
| 全量测试只增不减 | PASS | `pytest -q` | `431 passed`（350 → 364 → 394 → 407 → 421 → **431**，本阶段 +81；唯一被改写的既有期望是 BF-RUN-001 §连带修改 那条，改法更严，未放宽任何保证） |
| 静态检查 | PASS | `ruff check .` / `ruff format --check .` / `mypy` | `All checks passed!` / `79 files already formatted` / `Success: no issues found in 43 source files` |
| secret 扫描 | PASS | `gitleaks dir . --config .gitleaks.toml --redact --exit-code 1` | `no leaks found` |
| CI | **NOT RUN** | `gh run view <id>`（未提供 Run ID） | 没有 Run ID 就不写"通过"。本阶段的 CI 等价物是 `tests/test_p2b0_gate.py` 的 10 条结构断言 + 全量 `pytest`，它们在 CI 的既有 `pytest` job 里执行 |

> **后续变更（P2-B Task 3，2026-12-14）——闸门断言为什么变了**：本阶段（P2-B.0）断言
> "未新增迁移编号"，当时目录确实只有 `0001_initial.sql`，这是对 P2-B.0 的如实记录，本条不改写。
> 但 P2-B **合法拥有** `0002_article_content.sql`（正文/质量/提取审计、身份冲突表、legacy 账本），
> 所以 P2-B Task 3 把 `scripts/verify_p2b0.sh` §4 与 `tests/test_p2b0_gate.py` 的期望集合改成
> "`0001` + `0002`"，全新库 `applied_versions() == [1, 2]`。阶段分离仍然成立：P2-B.0 没有新增
> 迁移、也没有改 `0001`（sha256 仍锁在 `c4665dbf…d7a5`）；新增的只有 P2-B 自己那份 0002。

四个缺陷各自的 **RED（未修复代码上的 FAIL 输出）→ GREEN** 对照在本文件上半部分逐节给出：
BF-DB-001 §RED/GREEN、G36+G38 §复现与 GREEN、BF-ID-001 §RED/GREEN、BF-RUN-001 §RED/GREEN。

### 这次门**没有**证明的东西

1. **没有任何正文提取能力**。`--extract` 不存在，`fetch` 只存 Feed 摘要；本阶段只解除"P2-B 可以开始
   提取工作"的门禁，不产出提取结果。评测集、降级链、Trafilatura 依赖全部仍未落地。
2. **没有真实网络重跑**。92 源审计（76/92）与基准数据仍是 P1 的旧值（`docs/evidence/live-source-audit.json`、
   `benchmark-results.json`）；本阶段的 DNS 钉住只在本机 fixture server 上被证明。
3. **BF-RUN-001 的 `kill -9` 窗口仍在**：被杀在"最后一个源入库已提交"与 `finish_run()` 之间时，
   文章在库、run 行仍 `running`、计数为 0，靠下一次启动标 `failed` + `abandoned` 收尾；
   "这一轮到底收了几篇"只能查 `article_observations`。
4. **`canonical_url_conflict` / `url_alias_collision` 只在"已存在的冲突库"上可达**：当前写入路径
   已写不出那种形状，相关用例用显式 SQL 构造历史形状；正常库上不会出现这两类 kind。
5. **代理路径钉不住地址**（G36/G38 的共同残余风险）：有代理时解析发生在代理侧，`proxy_curl` 只做
   目标侧校验，该路径仅限手工排障；入库路径的选择是"配了代理就报错"，不是"代理也安全"。
6. **注入的外部 session 钉不住**：只有用同一个 `PinnedResolver` 构造的 connector 才真正被钉住；
   生产链路由 `core.run_async` 建钉住 session，测试注入裸 `ClientSession` 只证明"逐跳校验 + 不自动跟随"。
7. **恢复阈值是策略不是事实**：`stale_after_seconds = 3600` 由人设定；并发跑 `fetch` 时可能误收
   慢跑的那一轮（当前 CLI 没有并发互斥）。
8. **CI 未实跑**（本节 CI 行 NOT RUN）；另外本地门禁能证明的是"这台机器上这棵树是绿的"，
   不能证明 GitHub Actions 的 job 配置等价（gotchas G43 的教训）。

### 判定

**`G2-B0 PASS`**。四个缺陷都在未修复代码上留下过 FAIL、修复后各有专属回归套件；
本阶段未新增迁移编号（目录仍只有 `0001_initial.sql`，`applied_versions() == [1]`）；
唯一的 schema 变化是 `schema_migrations.checksum`；P0 探针 10/10 ABSENT、变异验证 9/9、
SQLite 完整性全绿。**P2-B 的 HTML 正文提取（Task 4 / 5 / 7）现在可以开工**；
上面"没有证明的东西"随 P2-B 各任务逐条兑现，不得用本节的 PASS 代替它们的证据。
