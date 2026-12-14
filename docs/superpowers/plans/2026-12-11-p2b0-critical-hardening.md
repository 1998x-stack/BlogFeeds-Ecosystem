# P2-B.0 关键加固（迁移原子性 / DNS 绑定 / 身份冲突 / 入库恢复）— Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 在 P2-B 的正文提取启用**之前**，把四个已被独立复审确认的工程缺陷逐个**先复现、再修好**，并以 Gate **G2-B0** 判定；G2-B0 未通过，P2-B 不得启用 HTML 正文提取。

**Architecture:** 四处改动全部落在既有分层里，不新增子包：`storage/database.py` 把迁移执行器从"`executescript` + 事后插 marker"改成"显式事务 + 逐语句执行 + 同一事务内写 marker 与 checksum"；`domain/url_policy.py` 把"解析结果"从副作用变成契约，`acquisition/async_http.py` 用 aiohttp 自定义 resolver 把连接钉在校验过的地址上；`storage/repository.py::_resolve_article` 从"首个命中即 `break`"改成"收集全部命中再判定"；`application/fetch_service.py` 把 `crawl_runs` 行提前到抓取**之前**，并补一个启动期恢复。

**Tech Stack:** Python 3.9+、标准库 `sqlite3`、`aiohttp` 3.14、pytest

**Spec:** `docs/superpowers/specs/2026-12-11-p2-p3-design.md`（§5 迁移规则与编号表、§6 Gate）

**Baseline:** `main` @ `5c84bf8`（P0 / P0.5 / P1 / P2-A 已完成，350 tests green，CI run `49240886926`）

## Global Constraints

- **先红后绿**：每个缺陷都要有一条在**未改动的代码上**跑出 FAIL 的回归测试。没有"红"这一步的修复不算修好（证据文件里必须贴 FAIL→PASS 对照）。
- 不得修改 `0001_initial.sql` 的**字节**。当前值 `sha256 = c4665dbffc29889eea604accb7ecb41e3cc35a7757d32e099d27f245cb22d7a5`，Gate 任务用一条测试钉住它（"基线文件不变"是 checksum 语义成立的前提）。
- **不得关闭 TLS 校验**：禁止 `ssl=False`、`CERT_NONE`、`check_hostname=False`；也不得把"钉地址"实现成"直连 IP 且丢掉 SNI"。
- 不得放宽 `UrlPolicy` 默认值；测试放行仍只走 `allowed_hosts=["127.0.0.1"]`（见 gotchas G23）。
- 测试不碰真实网络（G19/G20）：DNS 一律**注入 resolver**，HTTP 一律打 `tests/acq_server.py` 或 `tests/conftest.py::FixtureServer` 的进程内 `127.0.0.1`。
- 禁止按标题判定身份或合并文章（`acquisition/normalize.py` 的既有约定，P2-B Task 2 同）。
- **失败必须记账**：任何"跳过 / 放弃 / 中断 / 冲突"都要在返回值或 DB 里有字段，不允许只打一行日志。
- 任何写操作之后都要能量出 `PRAGMA integrity_check == "ok"` 且 `PRAGMA foreign_key_check == []`。
- 时间与格式沿用既有约定：`timezone-aware datetime`、UTC、`YYYY-MM-DDTHH:MM:SS.ffffffZ`（`storage/repository.py::format_ts`）。

## Review Focus

- 迁移失败后要比对**三样东西**：`sqlite_master` 里的对象集合、业务表行数、`applied_versions()`——三者逐项相同才算原子，只比"没抛异常"不算。
- 迁移 SQL 里可能出现 `BEGIN` / `COMMIT`、触发器体 `BEGIN … END`、字符串里的分号、`--` 与 `/* */` 注释：任何 `split(";")` 都是错的。
- 两个进程同时 `migrate()`：只允许一个真正应用，另一个要么等待后看到"已应用"，要么被明确拒绝；不得出现半套 schema。
- "连接打到了哪个地址"必须由**证据**回答：注入 resolver 的调用次数、服务端收到的 `Host` 头、以及"第二跳是否重新解析"。断言"策略函数被调用过"不算证据。
- 重定向每一跳都要重新解析 + 重新校验；`Location` 指向私有地址必须被拒（`/redirect-private` fixture 已覆盖）。
- 身份冲突：GUID 指 A、URL 指 B 时既不能改 A、也不能改 B、也不能删任何一行；冲突证据必须可查且带 kind。
- 入库恢复：`kill -9` 之后库里不得留下 `status='running'` 的行；重跑不得重复插入文章；一个源失败不得让整轮没有 `fetch_attempts` 记录。

---

## 缺陷编号与任务对照

| 编号 | 缺陷 | 任务 | 回归入口 |
|------|------|------|----------|
| BF-DB-001 | 迁移不是原子的；`executescript` 隐式 COMMIT；无 checksum | **Task 1** | `tests/test_migration_atomicity.py` |
| G36 | DNS 校验与实际连接之间是 TOCTOU（DNS rebinding） | **Task 2** | `tests/test_dns_pinning.py` |
| BF-ID-001 | 身份多键指向不同文章时静默取第一个 | **Task 3** | `tests/test_identity_conflict.py` |
| BF-RUN-001 | `crawl_runs` 行在抓取**之后**才写；中断后永久 `running` | **Task 4** | `tests/test_run_recovery.py` |
| — | Gate G2-B0 验收与证据 | **Task 5** | `scripts/verify_g2b0.sh`、`tests/test_p2b0_gate.py` |

## 为什么不新增迁移编号

本阶段**刻意不新增任何 `NNNN_*.sql`**。两处 schema 变化都绕开了新编号，理由逐条写下（这是决定，不是借口）：

1. **`schema_migrations.checksum` 用"框架自举补列"，不是迁移。**
   一个迁移无法给自己的记录写 checksum：要写"这个文件的 sha256 是 X"的那一行，需要先有"记录 checksum 的列"，而这一列只能由**定义记录格式的那段代码**提供。`schema_migrations` 本身已经是自举元数据——`Database.migrate()` 今天就用 `CREATE TABLE IF NOT EXISTS schema_migrations(version, applied_at)` 建它（`src/blogfeeds/storage/database.py:118-121`）。因此"用 `PRAGMA table_info` 探测缺列 → `ALTER TABLE schema_migrations ADD COLUMN checksum TEXT`"是**同一类动作**，不是为省事新开的例外。
   > **唯一性声明**：这是本仓库**唯一**被批准的"迁移文件之外的 schema 变更"。任何其它 schema 变更（新增表、新增列、改 CHECK、加索引）仍然**必须**是 `migrations/NNNN_*.sql` + 对应 `down/` 脚本 + checksum。
2. **`crawl_runs` 的"被中断"标记不新增状态值。**
   `crawl_runs.status` 带 CHECK（`0001_initial.sql:44-45`，合法值 `running/completed/cancelled/failed`），而 `fetch_attempts.run_id`（`:62`）与 `article_observations.run_id`（`:135`）两条外键都指向该表。为加一个 `abandoned` 值重建这张表，代价远大于缺陷本身，而需求要的是**恢复机制**，不是新的状态机。因此恢复把陈旧 `running` 记为既有合法值 `failed`，并把可区分"被恢复标记"与"运行中失败"的**结构化证据**写进已有的 `crawl_runs.failure_categories`（JSON 文本列）。

**什么会改变这个答案**：若将来某阶段确实需要真正的状态机变更（例如 P2-C 的队列要把 run 状态升格为可观测契约），那一次变更**自己**占一个迁移编号，并在同一提交里修订 spec §5 的编号表；届时 `0002` 起的所有编号按表顺延。spec §5 的编号表继续是唯一权威，本阶段不重排。

配套义务（写进 Task 5 的验收项，让审阅者**验证**而不是**相信**）：P2-B.0 前后 `applied_versions()` 必须一致，迁移目录里的 `NNNN_*.sql` 集合必须不变，`schema_migrations` 的唯一结构变化是多了 `checksum` 列。

---

## File Structure

```text
src/blogfeeds/storage/migration_sql.py     # 迁移 SQL 逐语句切分（尊重注释/字符串/触发器体）
src/blogfeeds/storage/database.py          # 迁移执行器重写：显式事务、checksum、完整性校验、并发锁、恢复入口
src/blogfeeds/domain/url_policy.py         # resolve_and_validate()：把解析结果变成契约
src/blogfeeds/acquisition/pinned_resolver.py  # aiohttp AbstractResolver 实现：只解析到已校验地址
src/blogfeeds/acquisition/async_http.py    # 每跳自建 pinned connector；逐跳重解析；代理决策
src/blogfeeds/acquisition/curl_transport.py    # curl 侧钉住（--resolve）+ 代理不可钉住的说明
src/blogfeeds/acquisition/fetchers/direct.py   # legacy 直连改走 AsyncHttpClient（不再自动跟随重定向）
src/blogfeeds/acquisition/fetchers/proxy_curl.py  # legacy curl 也受 UrlPolicy 约束
src/blogfeeds/acquisition/fetcher.py       # BaseFetcher/build_chain 接受 UrlPolicy
src/blogfeeds/storage/repository.py        # 身份冲突收集与判定；run 生命周期方法；陈旧 run 恢复
src/blogfeeds/application/fetch_service.py # run 生命周期：抓取前建行、逐源落库、单源失败隔离、恢复
src/blogfeeds/acquisition/service.py       # 每次尝试/每个源完成时的回调（供持久层实时记账）
src/blogfeeds/domain/errors.py             # ProxyNotSupportedError（配置错误，退出码 3）
scripts/verify_g2b0.sh                     # Gate 脚本
tests/test_migration_atomicity.py
tests/test_dns_pinning.py
tests/test_identity_conflict.py
tests/test_run_recovery.py
tests/test_p2b0_gate.py
docs/evidence/P2/critical-hardening.md     # Gate 证据（Task 5 产出）
```

---

### Task 1: BF-DB-001 —— 迁移原子性 + checksum

**Files:**
- Create: `src/blogfeeds/storage/migration_sql.py`
- Modify: `src/blogfeeds/storage/database.py`（`migrate()` 重写、checksum、完整性校验、并发锁）
- Test: `tests/test_migration_atomicity.py`

**Interfaces:**
- Produces:
  ```python
  # storage/migration_sql.py
  def split_sql_statements(sql: str) -> list[str]:
      """把迁移脚本切成可逐条执行的语句（只在**顶层**分号处切）。

      状态机覆盖：'…' / "…" / `…` / [ … ] 引号、-- 行注释、/* */ 块注释、
      CREATE TRIGGER 的 BEGIN … END 体（体内分号不切）。
      不做的：不解析 SQL 语法树、不重排语句、不剥离注释内容（只剥离用于判断"是否在语句内"的状态）。
      """
  ```
  ```python
  # storage/database.py
  def migrate(self, migrations_dir: Optional[Path] = None) -> List[int]
  def _read_migration(self, path: Path) -> Tuple[str, str]
      # 返回 (SQL 文本, sha256(文件字节) 十六进制)。checksum 必须由**字节**算出，
      # 不能由解码后的文本重编码（换行符/BOM 会改变字节）
  def _record_migration(self, conn, version: int, applied_at: str, checksum: str) -> None   # 单条写 marker 的唯一出口（测试注入失败用）
  def verify_applied_migrations(self, migrations_dir: Optional[Path] = None) -> List[int]   # 只校验，不应用
  ```
- 新 schema 事实：`schema_migrations` 变为 `(version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL, checksum TEXT)`；旧库由 `migrate()` 启动时补列。
- `checksum` 语义（**要写进 docstring 与证据文件**）：
  * 新应用的迁移：`checksum = sha256(该文件字节)`，与实际执行的内容同源。
  * **回填**给已应用的 0001：`checksum = sha256(当前被接受为基线的 0001_initial.sql 字节)`。这**只**说明"本仓今天认这一份基线"，**不是**"当年实际执行的就是这些字节"的证据——P1-C 交付时的文件内容没有被记录过，任何相反的说法都是伪造历史。

**为什么是"逐语句执行"而不是"让迁移文件自己写 `BEGIN/COMMIT`"**（本任务的核心取舍，写进代码注释）：

`sqlite3.Connection.executescript()` 在执行脚本**之前**先隐式 COMMIT（本机实测：脚本里第一条 `INSERT` 成功、第二条失败后 `rollback()`，行数仍为 1）。即使脚本自己写了 `BEGIN … COMMIT`，也只能让**脚本内部**原子，无法把随后由 Python 写入的 `INSERT INTO schema_migrations`（marker）包进同一事务——schema 与 marker 仍可能分离。第二个来源是默认 `isolation_level=""` 下 `sqlite3` **只为 DML 隐式开事务，DDL 跑在自动提交模式**，每条 `CREATE/ALTER` 立即持久化。因此必须由**调用方**开事务、逐语句执行：`BEGIN IMMEDIATE` → `for stmt in split_sql_statements(sql): conn.execute(stmt)` → `_record_migration(...)` → `commit()`；异常 `rollback()` 并把 `sqlite3.Error` 包成 `StorageError`。

**其余四条义务：**

1. **重复版本检测**：装配迁移文件列表后先校验版本号唯一；`0002_a.sql` 与 `0002_b.sql` 并存 → `StorageError`，消息里列出两个文件名，且**一条都不执行**。
2. **已应用迁移完整性校验**：对所有已应用版本，若目录里存在同名版本文件而 checksum 与记录不符 → `StorageError`（消息含 `checksum` 与版本号），**不执行任何新迁移**；若某已应用版本在目录里**找不到文件** → `StorageError`（`applied_migration_missing`）。
3. **并发迁移**：`applied_versions()` 必须在 `BEGIN IMMEDIATE` **之后**读（写锁先拿到，再决定要不要应用），第二个进程要么等到锁后看到"已应用"而空转，要么在 `busy_timeout` 到期后被拒绝并包成 `StorageError`；不允许两个进程各应用一半。
4. **0001 不得被悄悄改写**：`migrate()` 不重写任何已有文件；`verify_applied_migrations()` 会因 checksum 不符而失败。

- [ ] **Step 1: 写失败测试**

```python
# tests/test_migration_atomicity.py
def test_failed_migration_leaves_schema_and_data_untouched(db_with_v1_and_data, tmp_migrations):
    """CREATE TABLE 成功、下一条语句失败：schema / 业务数据 / 已应用版本三者都不得变。"""
    before = (schema_objects(db_with_v1_and_data), table_counts(db_with_v1_and_data),
              db_with_v1_and_data.applied_versions())
    write_migration(tmp_migrations, "0002_half_bad.sql",
                    "CREATE TABLE half_done(x INTEGER);\nINSERT INTO no_such_table VALUES (1);")
    with pytest.raises(StorageError):
        db_with_v1_and_data.migrate(tmp_migrations)
    assert schema_objects(db_with_v1_and_data) == before[0]
    assert "half_done" not in before[0]           # 显式再断言一次（可读性）
    assert table_counts(db_with_v1_and_data) == before[1]
    assert db_with_v1_and_data.applied_versions() == before[2] == [1]


def test_failed_alter_table_is_rolled_back(db_with_v1, tmp_migrations):
    write_migration(tmp_migrations, "0002_half_alter.sql",
                    "ALTER TABLE articles ADD COLUMN memo TEXT;\nSELECT * FROM nope;")
    with pytest.raises(StorageError):
        db_with_v1.migrate(tmp_migrations)
    assert "memo" not in {r[1] for r in db_with_v1.conn.execute("PRAGMA table_info(articles)")}


def test_failed_migration_does_not_keep_business_updates(db_with_v1_and_data, tmp_migrations):
    write_migration(tmp_migrations, "0002_half_update.sql",
                    "UPDATE articles SET title = 'clobbered';\nINSERT INTO nope VALUES (1);")
    with pytest.raises(StorageError):
        db_with_v1_and_data.migrate(tmp_migrations)
    assert db_with_v1_and_data.scalar("SELECT COUNT(*) FROM articles WHERE title='clobbered'") == 0


def test_marker_write_failure_rolls_back_schema(db_with_v1, tmp_migrations, monkeypatch):
    """marker 写失败 = 迁移没发生：不允许"表建好了但没有版本记录"。"""
    write_migration(tmp_migrations, "0002_ok.sql", "CREATE TABLE t_ok(x INTEGER);")
    monkeypatch.setattr(db_with_v1, "_record_migration", boom)
    with pytest.raises(StorageError):
        db_with_v1.migrate(tmp_migrations)
    assert "t_ok" not in schema_objects(db_with_v1)
    assert db_with_v1.applied_versions() == [1]


def test_checksum_mismatch_blocks_new_migrations(db_with_v1, tmp_migrations):
    db_with_v1.migrate(tmp_migrations)                       # 应用 0001，记录 checksum
    tamper(tmp_migrations / "0001_initial.sql", "-- edited\n")
    write_migration(tmp_migrations, "0002_ok.sql", "CREATE TABLE t_ok(x INTEGER);")
    with pytest.raises(StorageError) as exc:
        db_with_v1.migrate(tmp_migrations)
    assert "checksum" in str(exc.value)
    assert "t_ok" not in schema_objects(db_with_v1)


def test_duplicate_versions_are_rejected_before_any_apply(db_with_v1, tmp_migrations):
    write_migration(tmp_migrations, "0002_a.sql", "CREATE TABLE t_a(x INTEGER);")
    write_migration(tmp_migrations, "0002_b.sql", "CREATE TABLE t_b(x INTEGER);")
    with pytest.raises(StorageError) as exc:
        db_with_v1.migrate(tmp_migrations)
    assert "0002_a.sql" in str(exc.value) and "0002_b.sql" in str(exc.value)
    assert {"t_a", "t_b"}.isdisjoint(schema_objects(db_with_v1))


def test_two_concurrent_migrators_apply_exactly_once(tmp_path):
    """两个进程同时 migrate：只有一个写入 marker，另一个不得应用第二次。"""
    with concurrent_migrators(tmp_path, migration="0002_ok.sql") as rc:
        assert sorted(rc) in ([0, 0], [0, 3])                # 0 = 应用了；3 = 忙/配置错误
    db = Database(tmp_path / "c.db")
    assert db.applied_versions() == [1, 2]
    assert db.conn.execute("SELECT COUNT(*) FROM schema_migrations WHERE version=2").fetchone()[0] == 1
    assert db.integrity_check() == "ok"


def test_missing_applied_migration_file_is_an_error(db_with_v1, tmp_migrations):
    db_with_v1.migrate(tmp_migrations)
    (tmp_migrations / "0001_initial.sql").unlink()
    with pytest.raises(StorageError) as exc:
        db_with_v1.migrate(tmp_migrations)
    assert "applied_migration_missing" in str(exc.value)


def test_upgrade_from_existing_0001_database_backfills_checksum(tmp_path):
    """模拟 P1-C 交付的老库（只有 version/applied_at，无 checksum 列）。"""
    path = tmp_path / "old.db"
    make_legacy_0001_database(path, applied=(1,))            # 老的两列表 + 老的行
    db = Database(path)
    db.migrate()
    cols = {r[1] for r in db.conn.execute("PRAGMA table_info(schema_migrations)")}
    assert "checksum" in cols
    row = db.conn.execute("SELECT checksum FROM schema_migrations WHERE version=1").fetchone()
    assert row["checksum"] == sha256_file(MIGRATIONS_DIR / "0001_initial.sql")
    assert db.applied_versions() == [1]                      # 没有额外迁移被应用
    assert db.integrity_check() == "ok"


def test_process_killed_mid_migration_leaves_no_partial_state(tmp_path):
    """事务进行中被 SIGKILL：重开后既无 marker，也无半套表。"""
    with killed_migrator(tmp_path) as before_exit:
        assert before_exit is True                           # 子进程确实死在事务中途
    db = Database(tmp_path / "k.db")
    assert db.applied_versions() == [1]
    assert "t_bulk" not in schema_objects(db)
    assert db.integrity_check() == "ok"
```

- [ ] **Step 2: 运行确认失败** → `pytest tests/test_migration_atomicity.py -v`
  期望：原子性 4 条 FAIL（`executescript` 隐式提交，`half_done` / `memo` / `clobbered` 被留下）、checksum 4 条 FAIL（`no such column` / 无差分检测）、并发与 SIGKILL 各 1 条 FAIL。

- [ ] **Step 3: 实现**
  - `migration_sql.split_sql_statements()`：逐字符状态机（引号 / 注释 / 触发器体），空语句丢弃；对 `0001_initial.sql` 断言"切出的语句条数 == 顶层分号数"作为自检。
  - `Database.migrate()` 重写：bootstrap（`CREATE TABLE IF NOT EXISTS` 含 checksum 列 → `PRAGMA table_info` 探测缺列 → `ALTER TABLE … ADD COLUMN checksum TEXT`，对已应用版本回填当前文件 checksum）→ 装配与去重校验 → 已应用完整性校验 → 每个未应用版本：`BEGIN IMMEDIATE` → 逐语句 → `_record_migration` → `commit()`。
  - `verify_applied_migrations()` 独立成方法（Task 5 的 Gate 直接调它）。
  - 把 `executescript` 从迁移路径里彻底移除（其它地方若还有，单独说明）。

- [ ] **Step 4: 运行确认为绿** → `pytest tests/test_migration_atomicity.py -v` → PASS（10 passed）

- [ ] **Step 5: 回归** → `pytest tests/test_db.py tests/test_storage.py tests/test_ingestion_e2e.py -q` → 全绿；
  `python -c` 直查一个真实 `data/` 库升级后 `PRAGMA integrity_check` / `foreign_key_check`（有库则跑，无库写 NOT RUN）

- [ ] **Step 6: 提交** → `git commit -m "fix(p2b0): 迁移原子性 + checksum（BF-DB-001）"`

---

### Task 2: G36 —— DNS 解析与实际连接绑定

**Files:**
- Create: `src/blogfeeds/acquisition/pinned_resolver.py`
- Modify: `src/blogfeeds/domain/url_policy.py`、`src/blogfeeds/acquisition/async_http.py`
- Modify: `src/blogfeeds/domain/errors.py`（`ProxyNotSupportedError`）
- Modify: `src/blogfeeds/acquisition/curl_transport.py`、`acquisition/fetcher.py`,
  `acquisition/fetchers/direct.py`、`acquisition/fetchers/proxy_curl.py`（legacy 审计结论的落地）
- Test: `tests/test_dns_pinning.py`、`tests/acq_server.py`（追加一个回显 `Host` 头与客户端源端口的端点）

**Interfaces:**
- Produces:
  ```python
  # domain/url_policy.py
  @dataclass(frozen=True)
  class ResolvedTarget:
      target: UrlTarget
      addresses: tuple[str, ...]      # 已通过网段校验的地址；连接**只能**落在其中

  async def resolve_and_validate(self, url: str) -> ResolvedTarget   # = check_static + check_host_async
  ```
  ```python
  # acquisition/pinned_resolver.py
  class PinnedResolver(aiohttp.abc.AbstractResolver):
      """把 (host, port) 钉在预先校验过的地址上；**未登记的 host 一律失败**，绝不回退到系统解析。"""
      def __init__(self, pinned: Mapping[str, Sequence[str]]) -> None
      async def resolve(self, host: str, port: int = 0,
                        family: socket.AddressFamily = socket.AF_INET) -> list[aiohttp.abc.ResolveResult]
      async def close(self) -> None
  ```
  ```python
  # domain/errors.py
  class ProxyNotSupportedError(BlogFeedsError):
      """入库路径不支持代理（见"代理决策"）；exit_code = EXIT_CONFIG（3）。"""
  ```
- **为什么是自定义 resolver，而不是"直连 IP + 手写 Host 头"**：直连 IP 会把 TLS 的 SNI 与证书主机名对象换成 IP，必须手工构造 `SSLContext` 并传 `server_hostname`，一旦写错就退化成"关掉主机名校验"。`aiohttp.abc.AbstractResolver` 是公开扩展点（本机 aiohttp 3.14.5 实测签名 `resolve(self, host, port=0, family=socket.AF_INET)`），只替换"解析"这一步，TLS 参数与证书校验对象**保持原样**（仍是原始主机名）。
- **为什么每跳自建 connector/session**：`resolver` 属于 `TCPConnector`，connector 属于 `ClientSession`，aiohttp 没有"每请求换 resolver"的能力（唯一途径是私有 `_resolve_host`）。因此 `AsyncHttpClient.get()` 在**每一跳**用当跳的 `ResolvedTarget` 新建 `TCPConnector(resolver=PinnedResolver({host: addresses}), force_close=True)` 与一个短命 `ClientSession`。重定向本来就换主机，连接池跨跳复用收益接近 0，这个代价可以接受；换来的是"当跳只可能连到当跳校验过的地址"这一可断言的事实。
- `AsyncHttpClient(..., session=…)` 的注入路径**不做**连接层钉住（外部 session 的 connector 不受我们控制），注释里必须写明"仅供测试替换传输层；生产路径（`acquisition/service.py` 的构造处）不传 session"。这条要在测试里被钉住（见 Step 1 最后两条）。

**代理决策（G38，必须写进 docstring 与证据）**：`Settings.http_proxy` 目前对入库路径**完全无效**——全仓唯一消费者是 `acquisition/fetchers/proxy_curl.py:26`。本任务的处置是：

- **入库路径 = DIRECT only，代理显式不支持**：`AsyncHttpClient` 检测到 `settings.http_proxy` 非空即抛 `ProxyNotSupportedError`（退出码 3，配置错误，而不是"静默直连"）。
- **不把 `http_proxy` 转发给 aiohttp**：远端代理**自己**解析目标，`UrlPolicy` 校验过的地址不再是实际连接的地址——那样做等于把本任务的修复作废。
- **legacy `proxy_curl` 路径仍可用，但只做"目标侧校验"**：它先过 `UrlPolicy.check_static` + `check_host_async`（拒绝把私有 IP 直接写进 URL、拒绝目标域名解析到私有网段），无代理时用 `curl --resolve host:port:ip` 把已校验地址钉进 curl；**有代理时无法钉住**（解析发生在代理侧），这一条作为 G36/G38 的**残余风险**写进证据与 gotchas，并在仓库根的 `.env.example` 说明里点明“代理路径只用于手工排障”。

**legacy 审计结论（三个已核实的洞，都不许留成旁路）**：

1. `fetchers/direct.py:29` 直接 `self.session.get(url)`：既没有 `UrlPolicy`，且 `allow_redirects` 未传（默认 `True`）→ 连"逐跳校验"都没有，比 G36 更宽。
   处置：`fetch()` 改走 `AsyncHttpClient`（自建 pinned 连接、逐跳校验、`allow_redirects=False`），`__init__` 的签名文本**保持原样**（`scripts/mutation_check.py` 的 D1 变异依赖这一行文本，且 `test_every_registered_fetcher_shares_one_constructor_signature` 断言 `instance.session is session`），但 docstring 必须写明"`session` 为链装配契约保留，抓取不使用它——钉住要求每跳自建 connector"。
2. `fetchers/proxy_curl.py:24-27` 经子进程 curl，DNS 由 curl 解析；`curl_transport.build_command()` 没有 `--resolve`。
   处置：`build_command(..., resolve: Optional[Tuple[str, int, str]] = None)`，无代理时传已校验地址；`fetch()` 前先过 `UrlPolicy`。
3. 两条路径只被 `legacy_pipeline/core.py` 的 Markdown 链使用，**不在** `feed.py fetch` 的入库路径上（入库只经 `AsyncHttpClient`）。加一条守卫测试把这句话变成断言。

- [ ] **Step 1: 写失败测试**

```python
# tests/test_dns_pinning.py

def test_connection_uses_the_validated_address_and_never_re_resolves(acq_server):
    """校验时解析到的地址就是实际连接的地址；连接器**零次**自行解析。"""
    calls: list[str] = []
    def resolver(host: str) -> list[str]:
        calls.append(host)
        return ["127.0.0.1"] if len(calls) == 1 else ["192.0.2.1"]   # 第二次答案不可路由

    policy = UrlPolicy(resolver=resolver, allowed_hosts=["127.0.0.1"])
    client = AsyncHttpClient(settings, policy)
    resp = asyncio.run(_get(client, "http://pinned.test:%d/echo-host" % acq_server.port))
    assert resp.status == 200
    assert acq_server.last_host_header() == "pinned.test:%d" % acq_server.port  # SNI/Host 未被换成 IP
    assert calls == ["pinned.test"]          # 只有校验那一次；连接器没有第二次解析


def test_second_resolution_answer_is_never_dialled(acq_server):
    """rebinding 场景：第二次解析给出**本机放行集合之外**的地址，必须打不到那个地址。"""
    other = AcqServer()                       # 第二个 server，用 127.0.0.2 绑定（同机不同地址）
    ...
    assert other.hits() == 0                  # 实际连接从未落到"第二次答案"


def test_redirect_hop_is_revalidated_and_pinned(acq_server):
    resp = asyncio.run(_get(client, acq_server.url("/redirect")))   # -> /ok.xml，同主机
    assert resp.status == 200 and resp.redirect_hops == 1
    assert resolver_hosts.count("127.0.0.1") >= 1                    # 每跳都解析


def test_redirect_to_private_address_is_still_blocked(acq_server):
    resp = asyncio.run(_get(client, acq_server.url("/redirect-private")))
    assert resp.failure is FetchStatus.POLICY_BLOCKED and resp.error_code == "private_address"


def test_unknown_host_is_never_resolved_by_fallback(acq_server):
    """PinnedResolver 只认登记过的 host：connector 若被要求解析别的名字，必须失败而不是回退。"""
    with pytest.raises(Exception):           # aiohttp 包装后的解析失败
        asyncio.run(_get(client, "http://not-registered.test:%d/ok.xml" % acq_server.port))


def test_tls_verification_is_not_disabled(acq_server):
    connector = build_pinned_connector(ResolvedTarget(target=..., addresses=("127.0.0.1",)))
    assert connector._ssl is not False                       # aiohttp 内部字段：False 才是关校验
    assert connector._ssl.verify_mode == ssl.CERT_REQUIRED
    assert connector._ssl.check_hostname is True


def test_proxy_config_on_ingest_path_is_an_explicit_error(tmp_path):
    settings = Settings.from_env(environ={"BLOG_FEEDS_BASE_DIR": str(tmp_path),
                                          "BLOG_FEEDS_HTTP_PROXY": "http://127.0.0.1:7890"})
    with pytest.raises(ProxyNotSupportedError) as exc:
        asyncio.run(_enter(AsyncHttpClient(settings, UrlPolicy())))
    assert "proxy_curl" in str(exc.value)          # 错误消息给出唯一可用替代


def test_production_client_is_never_given_an_external_session():
    """钉住：只有测试会注入 session；生产构造点必须 session=None。"""
    src = Path("src/blogfeeds/acquisition/service.py").read_text(encoding="utf-8")
    assert "session=" not in src.split("AsyncHttpClient(")[1].split(")")[0]


def test_direct_fetcher_goes_through_url_policy(mini_repo, acq_server):
    fetcher = DirectFetcher(settings=make_settings(mini_repo), session=DummySession())
    result = asyncio.run(fetcher.fetch("http://169.254.169.254/latest/meta-data"))
    assert result.status is FetchStatus.POLICY_BLOCKED and result.error_code == "cloud_metadata_host"


def test_proxy_curl_pins_resolved_address(tmp_path):
    cmd = build_command("https://example.com/feed", None, 5.0, resolve=("example.com", 443, "203.0.113.7"))
    assert "--resolve" in cmd and "example.com:443:203.0.113.7" in cmd
    assert "--max-redirs" in cmd and cmd[cmd.index("--max-redirs") + 1] == "0"   # 不跟随重定向
```

- [ ] **Step 2: 运行确认失败**
  期望：`test_connection_uses…` / `test_second_resolution…` FAIL（旧实现把 hostname 交给 aiohttp，`pinned.test` 被系统 DNS 解析失败或落到第二次答案）；`test_proxy_config…` FAIL（`http_proxy` 被静默忽略）；legacy 两条 FAIL（无 `--resolve`、无策略）。

- [ ] **Step 3: 实现**
  - `UrlPolicy.resolve_and_validate()`；`check_async()` 复用它（保持既有调用方不变）。
  - `PinnedResolver`；`AsyncHttpClient.get()` 每跳新建 connector + session，`ssl` 用 `ssl.create_default_context()`（默认校验）。
  - `http_proxy` 非空 → `ProxyNotSupportedError`；错误消息点明 legacy 替代路径。
  - legacy：`DirectFetcher.fetch()` 改走 `AsyncHttpClient`（`resp.failure is not None` 时直接用该失败构造 `FetchResult.fail(...)`，否则才调既有的 `evaluate_response()`，这样策略拒绝不会被误报成数据问题）；`build_command()` 支持 `resolve` 与 `--max-redirs 0`；`BaseFetcher`/`build_chain` 增加 `url_policy: Optional[UrlPolicy] = None`（默认 `UrlPolicy()`）；`legacy_pipeline/core.py` 传入（测试注入 `allowed_hosts=["127.0.0.1"]`）。
  - 允许为这些改动**调整既有测试的构造**（例如 `tests/test_fetchers.py`、`tests/test_curl_transport.py` 里对本地 fixture 的构造），但**不得放宽任何断言**；`DirectFetcher.__init__` 的签名文本与"`session=None` 抛 `ValueError`"的行为必须保持（D1 变异依赖）。

- [ ] **Step 4: 运行确认为绿** → `pytest tests/test_dns_pinning.py tests/test_acquisition.py tests/test_fetchers.py tests/test_curl_transport.py -q`

- [ ] **Step 5: 回归** → `pytest -q`（全量）+ `python scripts/mutation_check.py`（必须仍 9/9；D1/D2 变异都触达本次改动过的文件）

- [ ] **Step 6: 提交** → `git commit -m "fix(p2b0): 把已校验的 DNS 地址钉进连接；代理显式不支持（G36/G38）"`

---

### Task 3: BF-ID-001 —— 文章身份冲突

**Files:**
- Modify: `src/blogfeeds/storage/repository.py`（`_resolve_article` 重写为"收集全部命中 → 判定"）
- Test: `tests/test_identity_conflict.py`

**Interfaces:**
- Produces:
  ```python
  class IdentityConflictKind(str, Enum):
      MULTI_KEY_DIFFERENT_ENTITY = "multi_key_different_entity"   # external_id 指 A、url 指 B
      CANONICAL_URL_CONFLICT = "canonical_url_conflict"           # 历史 canonical_url 兜底命中第三篇
      URL_ALIAS_COLLISION = "url_alias_collision"                 # url 别名已被另一篇占用
      EXTERNAL_ID_REUSE = "external_id_reuse"                     # 同一 external_id 已指向别处

  @dataclass(frozen=True)
  class IdentityConflict:
      source_id: str
      external_id: str | None
      url: str | None
      title: str
      article_ids: tuple[int, ...]        # 全部候选，升序；保留证据
      kind: IdentityConflictKind
      observed_at: str                    # 调用方传入的 stamp 原样透传

  @dataclass(frozen=True)
  class ArticleResolution:
      article_id: int | None              # 冲突时必须是 None（调用方跳过该条目）
      is_new: bool
      conflict: IdentityConflict | None
  ```
- `IngestSummary` 增加 `identity_conflicts: Dict[str, int]`（kind → 次数，`merge()` 相加），`Repository.ingest_source()` 把冲突计数写进 `crawl_runs.failure_categories`（键前缀 `identity_conflict_<kind>`，与既有整型计数值同构）。
- 判定规则（**写进 `_resolve_article` 的 docstring**，逐条对应测试）：
  1. 先收集**全部**命中：`external_id` 别名集合 `E`、`url` 别名集合 `U`、历史 `articles.canonical_url` 兜底集合 `C`。
  2. `E ∪ U ∪ C == ∅` → 新建文章（`is_new=True`）。
  3. `E ∪ U ∪ C == {A}` → 复用 A；把本次观测到的键补成别名（这是"同一实体的多个身份键"，不是合并两个实体）。
  4. `|E ∪ U ∪ C| >= 2` → **冲突**：`article_id=None`；**不**写身份别名、**不**改 `canonical_url`、**不**新增版本、**不**删任何行；证据进 `IngestSummary` 与 `crawl_runs.failure_categories`；调用方跳过该条目并继续处理其余条目。
  5. 只命中 `C`（别名表里没有这条 URL，但历史 `canonical_url` 相同）→ 复用 A 并补别名（现状行为保留，但**同时**被 4 覆盖：C 命中 A 而 E/U 命中 B 时按 4 处理）。
- **为什么返回结果对象而不是抛异常**：`ingest_source()` 一个信源一个事务；在事务里抛异常会把同一信源的**其它正常条目**一起回滚，恰恰违反"一个源的一个条目不得污染整轮"。因此冲突在**任何写操作之前**判定并返回，由调用方跳过并计数。测试直接调 `repo._resolve_article(...)` 断言 `conflict.kind`。
- **不可判别的两种情形照实说**："GUID 不变但 URL 变了"与"GUID 被复用"在单次观测里无法区分；"URL 不变但 GUID 变了"同理。本任务的判据**只有一条**：是否产生"多实体命中"。不产生就复用（并补别名），产生就冲突。**严禁**退回按标题判重——那会制造跨文章误合并（`acquisition/normalize.py` 已写明"标题从不参与身份判定"）。
- **不在本任务范围**：两个键都缺（只有标题）的条目仍走现状，由 **P2-B Task 2** 的 `IncompleteIdentityError` 处理（gotchas G35）。本任务在代码里留一行注释指回该任务，避免两处各写一套。

- [ ] **Step 1: 写失败测试**

```python
# tests/test_identity_conflict.py
def test_guid_unchanged_url_changed_reuses_article_and_adds_alias(repo):
    first = repo.ingest_source(...candidates=[cand(external_id="guid-1", url="https://e.com/a")])
    second = repo.ingest_source(...candidates=[cand(external_id="guid-1", url="https://e.com/a2")])
    assert repo.scalar("SELECT COUNT(*) FROM articles") == 1
    assert second.identity_conflicts == {}
    assert repo.scalar("SELECT COUNT(*) FROM article_identities WHERE identity_type='url'") == 2


def test_url_unchanged_guid_changed_reuses_article_and_adds_alias(repo):
    ...  # 同上镜像：URL 不变、GUID 变 → 1 篇；external_id 别名 2 条；无冲突


def test_guid_and_url_pointing_at_different_articles_is_a_conflict(repo):
    """核心缺陷：external_id 指 A、url 指 B，必须既不覆盖也不删除任何一篇。"""
    repo.ingest_source(...candidates=[cand(external_id="guid-A", url=None, title="A")])
    repo.ingest_source(...candidates=[cand(external_id=None, url="https://e.com/b", title="B")])
    before = snapshot(repo)                     # articles / article_identities / article_versions 三表快照
    third = repo.ingest_source(...candidates=[cand(external_id="guid-A", url="https://e.com/b", title="A")])
    assert third.identity_conflicts == {"multi_key_different_entity": 1}
    assert snapshot(repo) == before             # 不新增行、不改行、不删行
    assert third.new_articles == third.updated_articles == 0


def test_same_title_different_article_is_not_merged(repo):
    repo.ingest_source(...candidates=[cand(external_id="g1", url="https://e.com/1", title="同名")])
    repo.ingest_source(...candidates=[cand(external_id="g2", url="https://e.com/2", title="同名")])
    assert repo.scalar("SELECT COUNT(*) FROM articles") == 2


def test_cross_source_republication_keeps_two_articles(repo_two_sources):
    ...  # G28：不同 source_id，同 URL 同 GUID → 2 篇；且不产生冲突


def test_external_id_reuse_across_urls_is_a_conflict(repo):
    """GUID 复用：guid 已属 A（canonical /a），新条目 guid=G、url=/b 已被 B 占用。"""
    ...
    assert report.identity_conflicts == {"multi_key_different_entity": 1}


def test_url_alias_collision_is_a_conflict(repo):
    """url 别名已属 B，而 external_id 属 A：不得把 url 别名改挂到 A 身上。"""
    ...
    assert repo.scalar("SELECT article_id FROM article_identities "
                       "WHERE identity_type='url' AND identity_value='https://e.com/b'") == id_b


def test_conflict_does_not_stop_the_rest_of_the_source(repo):
    """一个条目冲突，同源其余条目必须照常入库（这是"不得污染整轮"的单元级证明）。"""
    report = repo.ingest_source(...candidates=[conflicting, cand(external_id="g-new", url="https://e.com/n")])
    assert report.identity_conflicts == {"multi_key_different_entity": 1}
    assert report.new_articles == 1
```

- [ ] **Step 2: 运行确认失败** → 期望：`test_guid_and_url_pointing…`、`test_external_id_reuse…`、`test_url_alias_collision…` FAIL（现状 `break` 后静默取第一个，`snapshot` 会变）；`IngestSummary` 无 `identity_conflicts` 属性 → `AttributeError`。

- [ ] **Step 3: 实现**：收集三段命中（各用一条 SELECT）+ 判定 + `IngestSummary.identity_conflicts` + `failure_categories` 落库 + `logger.warning("ingest.identity_conflict", extra={...})`（带全部候选 `article_ids`，便于事后取证）。

- [ ] **Step 4: 运行确认为绿** → `pytest tests/test_identity_conflict.py -v` → PASS（8 passed）

- [ ] **Step 5: 回归** → `pytest tests/test_db.py tests/test_ingestion_e2e.py tests/test_idempotency.py -q` → 全绿（100 次导入仍 1 article）

- [ ] **Step 6: 提交** → `git commit -m "fix(p2b0): 身份多键冲突不覆盖不合并，保留证据（BF-ID-001）"`

---

### Task 4: BF-RUN-001 —— 入库失败恢复

**Files:**
- Modify: `src/blogfeeds/application/fetch_service.py`、`src/blogfeeds/acquisition/service.py`
- Modify: `src/blogfeeds/storage/repository.py`（`start_run` 签名、`note_run_progress`、`recover_stale_runs`）
- Test: `tests/test_run_recovery.py`

**Interfaces:**
- Produces:
  ```python
  # storage/repository.py
  def start_run(self, run_id: str, started_at: datetime, *,
                configured_sources: int, enabled_sources: int) -> None      # 抓取**之前**调用
  def note_run_progress(self, run_id: str, *, attempted: int, failed: int) -> None
  def recover_stale_runs(self, *, now: datetime, stale_after_seconds: float) -> list[dict[str, object]]
  ```
  ```python
  # acquisition/service.py
  #: 每**次尝试**结束即回调（重试的每一次都要落到 fetch_attempts，而不是只记最后一次）
  attempt_sink: Optional[Callable[[FetchResult], None]]
  #: 每个**源**最终结果回调（成功/失败/取消都调一次），供持久层即时记账
  result_sink: Optional[Callable[[FetchResult], None]]
  ```
- **run 生命周期（新顺序，写进 `IngestionRunner.run()` 的 docstring）**：
  1. `ensure_schema()` → `recover_stale_runs(...)`（见下）→ `sync_sources()`；
  2. **先生成/接受 `run_id` 并 `start_run(..., status='running')`**，然后才 `await service.run(run_id=run_id)`（现状是 `service.run()` 返回后 `_start_run(report)`，77 秒的抓取期间库里根本没有这个 run）；
  3. 抓取阶段：`attempt_sink` 把**每次尝试**写进 `fetch_attempts`（各自独立事务）；`result_sink` 在源结束时刷新 `crawl_runs` 的 `attempted_sources` / `failed_sources`；
  4. 入库阶段：逐源 `ingest_source()`（一个源一个事务，既有行为）→ 成功才 `service.commit_state()` 推进 ETag；任何入库异常**只影响该源**：`record_attempt` 记 `error_code=ingest_failed`、`failure_categories["ingest_failed_<class>"] += 1`、**不**推进 ETag、继续下一个源；
  5. 收尾：`finish_run(report, status=…)`，状态映射：有取消 → `cancelled`；全部尝试源失败 → `failed`；否则 `completed`。`asyncio.CancelledError` 也要先 `finish_run(status='cancelled')` 再 `raise`（取消不是失败，G40 的退出码问题不在本任务）。
- **恢复机制（不新增状态值，见"为什么不新增迁移编号"）**：
  - 触发：`status='running'` 且 `started_at` 早于 `now - stale_after_seconds`（默认 `stale_after_seconds = 3600`，远大于 `run_timeout_seconds` 默认 180s，避免把并发的长跑误判；测试注入 `0`）。
  - 动作：`UPDATE crawl_runs SET status='failed', finished_at=<detected_at>, failure_categories=… WHERE status='running' AND started_at < cutoff`——**只**碰 `running` 行，`completed` / `cancelled` / `failed` 一律不动（"绝不静默改写历史"）。
  - 证据形状（写死在代码与测试里）：`failure_categories` 里多一个对象键
    ```json
    {"abandoned": {"detected_at": "...Z", "started_at": "...Z",
                    "reason": "stale_running_on_startup",
                    "last_attempt_at": "...Z" | null, "attempts": 3}}
    ```
    `last_attempt_at` 取该 run 的 `MAX(fetch_attempts.created_at)`。注意：`AcquisitionReport.failure_categories` 是 `Dict[str, int]`（计数通道），`abandoned` 由 `recover_stale_runs` **直接写 SQL**，不经过该通道；读 `crawl_runs.failure_categories` 的代码**不得**假设值一定是整数（这条规矩写进 docstring，P2-C 的 `db check` 会读它）。
- **Run 与 Job 的界线（写进本文档与 gotchas，不含实现）**：`crawl_runs` 是**一次进程内执行**的记账，可能被中断，靠本任务的恢复机制标记；P2-C 的 `jobs` 是**持久预约单元**（租约/重试/幂等键），worker 领到 job 之后**再创建** run。两者不合并成一张表；将来若要关联，由 P2-C 按迁移规则新增列并修订 spec §5 编号表。

- [ ] **Step 1: 写失败测试**

```python
# tests/test_run_recovery.py
def test_run_row_exists_before_fetching(tmp_path, acq_server, monkeypatch):
    """抓取进行中就能查到 status='running' 的行（现状：抓完才写，抓取期间查不到）。"""
    runner = build(tmp_path, acq_server, ["/ok.xml"])
    seen = []
    original = runner.repository.record_attempt

    def spy(**kwargs):                     # 每次尝试落库时顺便看一眼 crawl_runs
        seen.append(runner.db.scalar("SELECT COUNT(*) FROM crawl_runs WHERE status='running'"))
        return original(**kwargs)

    monkeypatch.setattr(runner.repository, "record_attempt", spy)
    asyncio.run(runner.run())
    assert seen and all(n == 1 for n in seen)


def test_one_source_failure_does_not_poison_the_run(tmp_path, acq_server, monkeypatch):
    """一个源入库时抛错：其余源照常入库，run 有 status 与失败计数，不留 running。"""
    ...
    assert result.ingest.new_articles == 2
    assert run_row["status"] == "completed"
    assert json.loads(run_row["failure_categories"])["ingest_failed_operational"] == 1


def test_database_locked_marks_source_failed_and_keeps_etag(tmp_path, acq_server):
    """第二个连接 `BEGIN EXCLUSIVE` 制造 locked：该源失败记账、ETag 不推进、其它源成功。"""
    ...
    assert runner.state_store.get("src-0").etag is None
    assert run_row["failed_sources"] == 1 and run_row["status"] == "completed"


def test_raw_write_failure_is_recorded(tmp_path, acq_server, monkeypatch):
    monkeypatch.setattr(runner.repository, "store_raw", boom_oserror)
    ...
    assert "ingest_failed_oserror" in json.loads(run_row["failure_categories"])
    assert runner.db.foreign_key_check() == []          # 不留悬空 raw_object 引用


def test_disk_full_class_failure_is_recorded(tmp_path, acq_server, monkeypatch):
    monkeypatch.setattr(runner.repository, "ingest_source", boom(sqlite3.OperationalError("database or disk is full")))
    ...
    assert "ingest_failed_operational" in json.loads(run_row["failure_categories"])


def test_foreign_key_failure_is_recorded(tmp_path, acq_server, monkeypatch):
    monkeypatch.setattr(runner.repository, "ingest_source", boom(sqlite3.IntegrityError("FOREIGN KEY constraint failed")))
    ...
    assert "ingest_failed_integrity" in json.loads(run_row["failure_categories"])


def test_cancellation_leaves_cancelled_not_running(tmp_path, acq_server):
    """asyncio 取消：run 记 cancelled，然后异常继续向上抛（取消不是失败）。"""
    ...


def test_process_termination_leaves_recoverable_run(tmp_path, acq_server):
    """子进程 kill -9：下次启动把该行标 failed + abandoned 证据；重跑不重复插文章。"""
    killed = run_and_kill(tmp_path, acq_server, "/slow?ms=5000")
    runner = build(tmp_path, acq_server, ["/ok.xml"])
    recovered = runner.repository.recover_stale_runs(now=utcnow(), stale_after_seconds=0)
    assert [r["run_id"] for r in recovered] == [killed.run_id]
    row = runner.repository.get_run(killed.run_id)
    assert row["status"] == "failed"
    payload = json.loads(row["failure_categories"])["abandoned"]
    assert payload["reason"] == "stale_running_on_startup" and payload["started_at"]
    second = asyncio.run(runner.run())
    assert second.ingest.new_articles == 2
    assert runner.db.scalar("SELECT COUNT(*) FROM articles") == 2      # 不重复


def test_recovery_never_touches_finished_runs(tmp_path, acq_server):
    ...
    assert runner.repository.recover_stale_runs(now=utcnow(), stale_after_seconds=0) == []
    assert runner.repository.get_run(done_run_id)["status"] == "completed"


def test_repeated_run_id_does_not_duplicate(tmp_path, acq_server):
    runner = build(tmp_path, acq_server, ["/ok.xml"])
    first = asyncio.run(runner.run(run_id="fixed-run"))
    second = asyncio.run(runner.run(run_id="fixed-run"))
    assert runner.db.scalar("SELECT COUNT(*) FROM crawl_runs") == 1
    assert runner.db.scalar("SELECT COUNT(*) FROM articles") == 2
    assert second.ingest.new_articles == 0


def test_etag_persistence_failure_does_not_lose_articles(tmp_path, acq_server, monkeypatch):
    """ETag 落盘失败：文章已在库、ETag 未推进；下一轮重新抓取但**不重复插入**。"""
    ...
    assert runner.db.scalar("SELECT COUNT(*) FROM articles") == 2
    assert runner.state_store.get("src-0").etag is None
    again = asyncio.run(runner.run())           # 恢复后重跑
    assert again.report.source_results[0].status is FetchStatus.OK   # 不是 304
    assert runner.db.scalar("SELECT COUNT(*) FROM articles") == 2
```

- [ ] **Step 2: 运行确认失败** → 期望：`test_run_row_exists_before_fetching` FAIL（抓取期间 0 行）、`test_one_source_failure…` FAIL（异常直接冒出 `run()`，`crawl_runs` 无终态）、`test_process_termination…` FAIL（`recover_stale_runs` 不存在）、`test_repeated_run_id…` FAIL（第二次 `start_run` 因 run 已 completed 而不会重开）等。

- [ ] **Step 3: 实现**（顺序不能倒：先 `start_run` 再抓取；然后 `attempt_sink`/`result_sink`；最后逐源隔离与 `finish_run`）
  - `Repository.start_run()` 签名改为显式计数（现签名 `start_run(run_id, started_at, report_like)` 依赖 `getattr`）；同步全部调用点与 `tests/test_db.py`。
  - 失败分类键的映射写死在一个 helper 里（不进错误消息）：`sqlite3.OperationalError → operational`、
    `sqlite3.IntegrityError → integrity`、`sqlite3.DatabaseError → database`、`OSError → oserror`、
    `StorageError → storage`、其余 `exc.__class__.__name__.lower()`；键名形如 `ingest_failed_<class>`。
  - `recover_stale_runs()` + `IngestionRunner.run()` 启动时调用并 `logger.warning("ingest.runs_recovered", ...)`。

- [ ] **Step 4: 运行确认为绿** → `pytest tests/test_run_recovery.py -v` → PASS（11 passed）

- [ ] **Step 5: 回归** → `pytest tests/test_ingestion_e2e.py tests/test_db.py tests/test_cli_fetch.py tests/test_date_and_stats.py -q` → 全绿
  （尤其 `test_etag_is_not_committed_when_ingest_crashes` 与 `test_run_records_are_queryable` 不许放宽）

- [ ] **Step 6: 提交** → `git commit -m "fix(p2b0): run 生命周期前移到抓取之前 + 陈旧 run 恢复（BF-RUN-001）"`

---

### Task 5: Gate G2-B0 验收

**Files:**
- Create: `scripts/verify_g2b0.sh`
- Create: `docs/evidence/P2/critical-hardening.md`
- Test: `tests/test_p2b0_gate.py`

**Interfaces:**
- Produces 一个**机器可跑**的门与一份**可核对**的证据；Gate 结论只有三态：`G2-B0 PASS` / `G2-B0 FAIL` / `G2-B0 NOT RUN`（没跑就是没跑，不许写"应该能过"）。
- Gate 脚本的固定检查项（顺序即执行顺序，任一失败立即非零退出）：
  1. `pytest tests/test_migration_atomicity.py tests/test_dns_pinning.py tests/test_identity_conflict.py tests/test_run_recovery.py -q`（四个回归套件）
  2. `pytest -q`（全量不减；基线 350 → 本阶段只许增）
  3. `ruff check . && ruff format --check . && mypy`
  4. `python scripts/reproduce_p0.py`（10/10 ABSENT）
  5. `python scripts/mutation_check.py`（9/9）
  6. `python -c` 直查：`PRAGMA integrity_check == "ok"`、`PRAGMA foreign_key_check == []`
  7. **"本阶段没新增迁移编号"自证**：迁移目录 `NNNN_*.sql` 集合仍只有 `0001_initial.sql`；`0001_initial.sql` 的 `sha256` 仍是 `c4665dbf…d7a5`；`applied_versions()` 在 P2-B.0 前后一致；`schema_migrations` 的唯一结构变化是多了 `checksum` 列
  8. CI：`gh run view <id>` 的结论 + Run ID。**没有 Run ID 就写 `NOT RUN`**（gotchas G43）
- 门禁规则（要写进证据文件首段，也要写进 `docs/ROADMAP.md`）：
  **G2-B0 未 PASS → P2-B 不启用 HTML 正文提取**：P2-B Task 4 / Task 5 / Task 7 不得开始，`fetch` 不得接入 `--extract`。

- [ ] **Step 1: 写失败测试**

```python
# tests/test_p2b0_gate.py
def test_the_four_regression_suites_exist_and_are_not_empty():
    for name in ("test_migration_atomicity.py", "test_dns_pinning.py",
                 "test_identity_conflict.py", "test_run_recovery.py"):
        path = Path("tests") / name
        assert path.is_file() and path.stat().st_size > 1000, name


def test_no_new_migration_number_in_this_phase(db):
    """P2-B.0 不新增迁移文件（见计划的"为什么不新增迁移编号"）。
    P2-B Task 3 落地 0002 时必须同步把期望集合改成 {0001, 0002}——这是刻意的绊线。"""
    names = sorted(p.name for p in MIGRATIONS_DIR.glob("[0-9][0-9][0-9][0-9]_*.sql"))
    assert names == ["0001_initial.sql"]


def test_baseline_migration_bytes_are_unchanged():
    assert sha256_file(MIGRATIONS_DIR / "0001_initial.sql") == (
        "c4665dbffc29889eea604accb7ecb41e3cc35a7757d32e099d27f245cb22d7a5")


def test_only_schema_change_is_the_checksum_column(db):
    db.migrate()
    cols = [r[1] for r in db.conn.execute("PRAGMA table_info(schema_migrations)")]
    assert cols == ["version", "applied_at", "checksum"]      # 顺序与内容都锁定
    assert db.applied_versions() == [1]
    assert db.verify_applied_migrations() == [1]


def test_evidence_file_records_every_gate_item():
    text = Path("docs/evidence/P2/critical-hardening.md").read_text(encoding="utf-8")
    for needle in ("G2-B0", "BF-DB-001", "G36", "BF-ID-001", "BF-RUN-001",
                   "FAIL → PASS", "Run ID", "本阶段未新增迁移编号"):
        assert needle in text, needle
```

- [ ] **Step 2: 运行确认失败** → FAIL（`scripts/verify_g2b0.sh` 与证据文件都不存在）

- [ ] **Step 3: 写脚本与证据**
  - `scripts/verify_g2b0.sh`：逐项执行并打印 `[OK]/[FAIL]`，末尾打印 `G2-B0 PASS` / `G2-B0 FAIL`；风格对齐 `scripts/verify_p0.sh` / `scripts/verify_p1.sh`。
  - `docs/evidence/P2/critical-hardening.md` 必含小节：①结论与 Run ID（无 ID 写 `NOT RUN`）；②四个缺陷各一节：复现方式（含**未修复代码上**的 FAIL 输出摘录）、修法要点、回归测试名、残余风险；③"本阶段未新增迁移编号"的自证（迁移目录清单 + `0001` 的 sha256 + `applied_versions()` 前后值 + `schema_migrations` 列清单）；④Gate 检查项逐条结果；⑤明确写一句"若 G2-B0 未 PASS，P2-B 不启用 HTML 正文提取"。

- [ ] **Step 4: 运行确认为绿** → `bash scripts/verify_g2b0.sh` → 末尾 `G2-B0 PASS`；`pytest tests/test_p2b0_gate.py -v` → PASS（5 passed）

- [ ] **Step 5: 提交** → `git commit -m "docs(p2b0): Gate G2-B0 验收脚本与关键加固证据"`

---

## 完成标准（本计划整体）

- 四个缺陷各自的回归测试在**未修复**代码上都 FAIL、修复后 PASS，两组输出都进了 `docs/evidence/P2/critical-hardening.md`。
- `pytest -q` 全绿且数量只增不减；`reproduce_p0.py` 10/10 ABSENT；`mutation_check.py` 9/9。
- 迁移目录里依然只有 `0001_initial.sql`；`schema_migrations` 多出的唯一一列是 `checksum`。
- G2-B0 通过前，P2-B 的正文提取（Task 4/5/7）不开始。
