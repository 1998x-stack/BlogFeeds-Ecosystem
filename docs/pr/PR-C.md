# PR-C — 最小 SQLite 持久化与文章增量处理

| 项 | 值 |
|---|---|
| Branch | `p1-c/persistence` |
| Commit | `cffeea0` |
| Baseline SHA | `eaf22be9937f18480aeef16ff4fa193d51dcc69c`（父 `40d4cbc`） |
| 规模 | 11 files, +1704 / −5 |
| 类型 | Feature |
| ADR | [ADR-003](../adr/ADR-003-sqlite-persistence.md) |

## Scope

10 张表、版本化迁移、内容寻址原始响应、文章身份→指纹→版本→观察的单事务增量入库。

## Design Decision

* **同步 `sqlite3` + 单写者**：一次运行写入 ≤ 千行（实测 20 源 E2E 写阶段 0.02 s），
  不引入 `aiosqlite` 依赖；单写者天然避免 `database is locked`。
* **身份解析顺序**：`external_id` → `url` 别名 → `canonical_url` → 新建。
* **版本 = 内容指纹**：`sha256(title|summary|url|published|updated|author)`，
  **不含** `discovered_at`（否则每次采集都产生新版本）。
* **原始响应内容寻址**：`data/raw/<hh>/<sha256>.xml`，原子写 + 去重 + 校验 + 孤儿检测。
* 不同信源转载**保留两条** `articles`（来源关系有价值，不跨源合并）。

## Changed Files

```
新增 src/blogfeeds/db/migrations/0001_initial.sql   10 表 + FKs + 唯一约束
新增 src/blogfeeds/db/database.py                   PRAGMA/事务/迁移/完整性
新增 src/blogfeeds/db/raw_store.py                  内容寻址 + 原子写 + 校验 + 孤儿检测
新增 src/blogfeeds/db/repository.py                 ingest_source 单事务（身份→指纹→版本→观察）
新增 src/blogfeeds/db/sqlite_state.py               SourceState 持久化
新增 src/blogfeeds/db/__init__.py, src/blogfeeds/ingest.py
新增 tests/test_db.py (20), tests/test_ingestion_e2e.py (7)
修改 .gitignore                                     data/, *.db*
```

## Migration Impact

| 项 | 说明 |
|---|---|
| 新目录 `data/` | 自动创建；`.gitignore` 已排除（含 `*.db*`） |
| schema 迁移 | 空库 → `[1]`；重复执行 → `[]`（幂等） |
| 既有数据 | Markdown 产物不变；不删除任何历史文件 |

## Before / After Evidence

| 检查 | Before | After |
|---|---|---|
| 重复导入 100 次 | 无持久层（不可测） | `articles=1, versions=1, observations=100` |
| 内容变化 | 不可表达 | 新版本 v2，v1 保留 |
| `integrity_check` | — | `ok` |
| `foreign_key_check` | — | `[]` |
| 事务回滚 | — | `rolled_back`（基准场景） |
| 测试 | 262 | **289** |

## Actual Test Results

```
pytest -q → 289 passed（py3.11.18 / py3.9.6）
ruff / mypy → clean
tests/test_db.py::test_empty_database_migrates_to_version_1
tests/test_db.py::test_fingerprint_excludes_discovery_time
tests/test_ingestion_e2e.py::test_same_feed_imported_100_times_creates_one_article
```

## Security Impact

* 原始响应不提交进仓库；DB 不存凭据。
* 写入路径唯一（`Repository`），禁止并发路径直接写 → 降低数据损坏风险。

## Known Limitations

* 写阶段阻塞事件循环（当前量级可接受；上万行需迁到 `asyncio.to_thread`）。
* 无 raw 保留策略（持续增长）。
* 无 `article_fts`（P2）。

## Rollback Plan

```bash
git revert cffeea0 && rm -rf data/   # 仅删除运行期数据；无历史文件受影响
```
