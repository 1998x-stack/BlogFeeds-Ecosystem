# ADR-003: 最小 SQLite 持久化（同步驱动 + 单写者 + 内容指纹版本）

* 状态：**Accepted**（P1-C）
* 基线：`eaf22be9937f18480aeef16ff4fa193d51dcc69c`
* 相关：`docs/DATA_MODEL.md`、`src/blogfeeds/storage/migrations/0001_initial.sql`

## 背景

P1-B 之后引擎能可靠抓取，但结果只落到 Markdown：

* 无法回答"这篇文章以前见过吗/内容变过吗"；
* 没有运行与每次尝试的记录，失败不可审计；
* 没有原始响应留档，解析结论不可复核。

需要**最小**的持久化，而不是提前做 P3/P4 的全量检索与正文处理。

## 决策

### 1. 同步 `sqlite3` + 单写者
采集阶段异步并发；写库阶段由一个调用点**串行**完成（`Repository.ingest_source` 单事务）。

理由：

* Python 无内置异步 sqlite 驱动；`aiosqlite` 只是把同步调用丢进线程，收益有限而依赖 +1；
* 一次运行写入 ≤ 千行量级，实测写阶段 < 50ms（20 源 E2E 基准 0.02s）；
* 单写者天然避免 `database is locked`，无需重试逻辑。

代价：写阶段阻塞事件循环。已通过"写阶段不并发"+"批量小"控制在可接受范围；
若未来单次运行上万行，再迁移到 `asyncio.to_thread`（接口不变）。

### 2. 版本化 SQL 迁移
`migrations/NNNN_*.sql` 按序执行，记录在 `schema_migrations`；重复执行幂等。

理由：结构演进可审计、可复现；避免"运行时 CREATE TABLE"式的隐式 schema。

### 3. 文章身份：多键别名
`article_identities(source_id, identity_type, identity_value)` 唯一约束。
解析顺序：`external_id` → `url` 别名 → `canonical_url` → 都不命中则新建。

理由：

* 同一个源改 URL（换域名）不应产生新文章；
* 无 `external_id` 的源只能靠 URL，此时"保守规范化"（不删 query）是关键；
* **不同信源**转载同一文章保留两条记录（来源关系有价值，不能盲目合并）。

### 4. 版本 = 内容指纹
`content_hash = sha256(title|summary|url|published|updated|author)`，
`article_versions` 上 `UNIQUE(article_id, content_hash)` 与 `UNIQUE(article_id, version_number)`。

* 指纹**不含** `discovered_at`，否则每次采集都会产生新版本；
* 同一内容 → 不建版本，只更新 `last_seen_at` + 观察记录；
* 内容变化 → 新版本，旧版本保留。

### 5. 原始响应内容寻址
`data/raw/<hash[:2]>/<sha256>.xml`，原子写 + 去重 + 哈希校验 + 孤儿检测。
DB 只存 `content_hash` 引用与字节数。

理由：可复核"当时到底收到了什么"；内容相同只存一份；`data/` 已被 `.gitignore` 忽略，
不会把数据或数据库提交进仓库。

## 备选方案（未采用）

| 方案 | 不采用的原因 |
|------|--------------|
| 只用 Markdown + 文件名约定 | 无法表达"身份/版本/观察"三元关系，也不可查询 |
| 直接上 PostgreSQL | 单机单用户场景过度设计，运维成本高 |
| ORM（SQLAlchemy） | 10 张表的明确 SQL 比 ORM 更易审查，也少一个依赖 |
| 把原始正文直接存 DB BLOB | DB 膨胀、备份变慢；文件系统更合适 |

## 影响

| 方面 | 影响 |
|------|------|
| 增量处理 | 同内容不产生新版本；100 次重复导入后 articles=1 / versions=1（有测试） |
| 可审计性 | `crawl_runs` + `fetch_attempts` 可追溯每次运行的每个源 |
| 变更成本 | 每次 schema 变更都要新增迁移文件 + 更新 `docs/DATA_MODEL.md` |
| 数据位置 | `data/`（gitignored）；仓库体积不受影响 |

## 验证

* `tests/test_db.py`（20 例）：空库迁移/幂等/PRAGMA/回滚/外键/100 次重复导入/版本/孤儿检测
* `tests/test_ingestion_e2e.py`（7 例）：真实 HTTP → 入库 → 查询，`integrity_check=ok`
* 真实审计（`docs/evidence/live-source-audit.json`）：92 源 → 741 篇文章
  （**截断下限**：该次运行早于 P1 缺陷 I2 的修复，每源只入库前 10 条，见
  `docs/evidence/live-source-audit.md` 顶部警示；本文只引用其**完整性**结论），
  `integrity: ok`，`foreign_keys: []`
