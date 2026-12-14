# P2-B 迁移报告

> 本文件记录 P2-B 各迁移的 **DDL、升级路径实测、checksum 与兼容口径**。数字全部来自真实执行，
> 没有跑过的项标 NOT RUN。计划中的其它主题（legacy 导入映射、去重）由 Task 6 的评测证据记录，
> 本文件只在本节说明迁移为它准备了什么。

---

## P2-B Task 3 — 迁移 0002

分支 `p2b/knowledge-foundation`，代码提交 `11a9aae`（`feat(p2b): 迁移 0002 …`）。
`0001_initial.sql` **字节未改**，本任务只新增 `0002_article_content.sql`，并让 `Repository`
把身份冲突同时写进新表。

### 1. 结论

| 项 | 结果 |
|---|---|
| 全新库 | `migrate() == [1, 2]`，`applied_versions() == [1, 2]`，`integrity_check() == "ok"`，`foreign_key_check() == []` |
| v1 老库升级 | `migrate() == [2]`；`article_id` / `version_id` 与行数全部不变；新列取默认值 |
| 迁移重复执行 | 第二次 `migrate() == []`，schema、marker、业务行均不变 |
| 新增测试 | `tests/test_migration_0002.py` **11 passed** |
| 全量测试 | **465 passed**（454 基线 + 11） |
| 静态检查 | `ruff check .` / `ruff format --check .` / `mypy` 全绿 |
| P0 探针 / 变异验证 | 10/10 ABSENT；9/9 变异被捕获 |
| Gate | `bash scripts/verify_p2b0.sh` → `gate result: PASS` |

### 2. DDL 摘要（`0002_article_content.sql`）

**`article_versions` 追加列**（正文挂在不可变版本上，不另建 `article_contents`——版本本来就是
一次快照的载体，拆表只多一次 JOIN）：

| 列 | 类型/约束 | 旧行取值 |
|---|---|---|
| `content_text` | `TEXT` | `NULL`（未知，不等于空正文） |
| `content_quality` | `TEXT NOT NULL DEFAULT 'L1_FEED_SUMMARY'`，CHECK 四值 | `L1_FEED_SUMMARY` |
| `extraction_method` | `TEXT` | `NULL` |
| `extractor_version` | `TEXT` | `NULL` |
| `extraction_status` | `TEXT NOT NULL DEFAULT 'not_attempted'`，CHECK 五值 | `not_attempted` |
| `error_reason` | `TEXT` | `NULL` |
| `content_length` | `INTEGER`，CHECK `IS NULL OR >= 0` | `NULL` |

**`articles`**：追加 `language TEXT`（可空；旧行与未知语言保留 `NULL`）。

**`extraction_attempts`**（一次提取调用一行）：`attempt_id` 自增主键；
`article_id` / `version_id` 外键（`ON DELETE CASCADE`）；`method`、`extractor_version`、
`raw_sha256`、`content_hash`、`content_length`、`quality`（四值 CHECK）、`status`（四值 CHECK）、
`error_reason`、`created_at`；两个索引按 `(version_id, created_at)` 与 `(article_id, created_at)`。

**`article_identity_conflicts`**（BF-ID-001 的持久欠账）：`conflict_id` 自增主键；
`run_id` 外键（`ON DELETE SET NULL`，run 清理后证据仍存活）；`source_id` 外键（`CASCADE`）；
`kind` 四值 CHECK；`external_id` / `url` / `title` 是**候选**身份字段；`article_ids` 是 JSON
数组文本（如 `[1, 2]`，保留被同时命中的文章）；`detected_at`；两个索引。

**`legacy_import_records`**（Task 6 的逐文件账本，本次只建表）：`record_id` 自增主键；
`run_id` 外键（`ON DELETE SET NULL`）；`path`、`sha256`、`parsed_entries`、`inserted_articles`、
`inserted_versions`、`deduplicated`、`skipped`、`created_at`；计数字段均 CHECK `>= 0`；按
`(path, created_at)` 建索引。

> 计划正文（第 221 行）把 `article_versions` 的列写作 `extraction_version`；本任务的交付口径是
> `extractor_version`，与 `ExtractionResult.extractor_version` 及 `extraction_attempts.extractor_version`
> 同名同义。只用一个拼写，避免下游两套名字。

### 3. 升级路径（fixture 实测）

用 P1-C 当年的写法造 v1 库（`0001` 的 schema + 两列 `schema_migrations`），塞入 2 篇文章 /
2 个版本（`article_id = 7, 8`；`version_id = 11, 12`），再用今天的 `Database.migrate()` 升级：

```text
migrate() -> [2]
applied_versions -> [1, 2]
before articles(article_id,current_version_id): [(7, 11), (8, 12)]
after  articles(article_id,current_version_id): [(7, 11), (8, 12)]
before version_ids: [11, 12]
after  version_ids: [11, 12]
before counts: {'articles': 2, 'article_versions': 2, 'article_identities': 0, 'article_observations': 0}
after  counts: {'articles': 2, 'article_versions': 2, 'article_identities': 0, 'article_observations': 0}
after version defaults: [(11, 7, 'L1_FEED_SUMMARY', 'not_attempted', None, None),
                         (12, 8, 'L1_FEED_SUMMARY', 'not_attempted', None, None)]
integrity: ok fk: []
```

### 4. Checksum

| 文件 | sha256 |
|---|---|
| `0001_initial.sql` | `c4665dbffc29889eea604accb7ecb41e3cc35a7757d32e099d27f245cb22d7a5`（未改，与 P2-B.0 基线一致） |
| `0002_article_content.sql` | `bc31229a5f095e15292b6ec7cfd04089585d059383bf4fd4a060bc78d75f381f` |

`Database.migrate()` 把两个摘要分别写进 `schema_migrations.checksum`；v1 老库先回填 0001 的
基线摘要，再应用 0002。篡改已应用文件的回归仍由 `tests/test_migration_atomicity.py` 覆盖。

### 5. 旧行兼容口径

* `content_quality` / `extraction_status` 是 **NOT NULL DEFAULT**：SQLite 的 `ALTER TABLE ADD COLUMN`
  会把默认值写进既有行，所以老版本不会出现 `NULL` 枚举；下游无需为空值写分支。
* `content_text` / `content_length` 保持 `NULL` = **未知**，不伪装成 `''` / `0`；"是否有正文"
  仍然由正文是否为空与 `content_quality` 判断。
* 老版本一律 `L1_FEED_SUMMARY` + `not_attempted`：这是"手里只有 Feed 摘要、还没提取"的如实描述；
  后续提取成功会由 `Repository.apply_extraction`（Task 5/7 接入）覆盖版本行并追加 attempt。
* `articles.language` 为 `NULL` 表示未知，不回填任何猜测值。
* 冲突证据有两个层次：`IngestSummary.identity_conflicts` / `failure_categories` / 日志仍是当轮汇总
  （P2-B.0 行为原样保留）；`article_identity_conflicts` 是新增的逐条持久记录，两者在同一次
  `ingest_source` 事务里写入。

### 6. Gate 断言变更（故意为之）

P2-B.0 的 Gate 断言"迁移目录只有 `0001_initial.sql`"（`applied_versions() == [1]`）。本任务把
`scripts/verify_p2b0.sh` §4 与 `tests/test_p2b0_gate.py` 的期望改成 **`0001` + `0002`**
（`applied_versions() == [1, 2]`），理由：**P2-B 合法拥有 0002**，而 P2-B.0 本身既没新增迁移、
也没改 0001。阶段分离没有被放宽——0001 的 sha256 仍被硬编码断言锁住。变更说明同时写进
`docs/evidence/P2/critical-hardening.md` §「Gate G2-B0」与 `critical-hardening-gate.md` §4。

### 7. 剩余风险

1. **没有回滚脚本**：计划 Task 3 的文件清单提到 `down/0002_article_content.down.sql` 与
   `Database.apply_down_script`；本任务的交付范围是迁移内容、冲突持久化与 Gate 断言，现有
   `Database` 也没有 down API。回滚能力仍是欠账（SQLite 的 `DROP COLUMN` 版本约束也需先决定）。
2. **`article_ids` 是 JSON 文本**：逐条查询需要 `json_extract`/应用层解析，未加 `json_valid` CHECK
   （避免绑定较老 SQLite 的 JSON1 可用性）；写入方只有 `Repository`，格式可控。
3. **Task 6 必须对齐账本列**：`legacy_import_records` 先建表，列名/计数含义（`parsed_entries`、
   `inserted_*`、`deduplicated`、`skipped`）一旦被 Task 6 使用就不宜再改；本任务不写任何行。
4. **提取尝试的 `method` 是自由文本**：没有枚举 CHECK，因为 Task 6 的 `legacy_markdown` 等方法尚未
   全部确定；`quality` / `status` 的枚举已锁住。
5. **旧行没有正文回填**：老版本 `content_text` 为 `NULL`，`L1_FEED_SUMMARY` 只表示"有摘要"；
   若要把摘要搬进正文列，必须由一次显式、可审计的提取/回填任务完成，迁移不做静默搬运。
