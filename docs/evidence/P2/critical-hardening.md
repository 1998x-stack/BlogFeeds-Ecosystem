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
