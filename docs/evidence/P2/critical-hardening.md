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
