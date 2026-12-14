# P2-B 迁移报告

> 本文件记录 P2-B 各迁移的 **DDL、升级路径实测、checksum 与兼容口径**。数字全部来自真实执行，
> 没有跑过的项标 NOT RUN。Task 3 一节说明 0002 为 legacy 导入准备了什么，Task 6 一节记录
> 真实 `legacy/` 树的导入实测（文件数、去重、幂等、只读性与剩余风险）。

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

---

## P2-B Task 6 — legacy 导入

分支 `p2b/knowledge-foundation`。入口 `import_legacy(legacy_root, repo, *, dry_run=False)`
（`src/blogfeeds/application/legacy_import.py`），CLI `feed.py migrate legacy [--dry-run] [--json]`。
下列数字全部来自本仓库**真实 `legacy/` 树**在本机 `data/blogfeeds.db` 上的实测输出，不是估算。

### 1. 结论

| 项 | 结果 |
|---|---|
| 发现/解析文件 | 22 / 22（21 份 `sources/*/Daily/summary_2026-06-19.md` + 1 份 `combined_raw_2026-06-19.md`） |
| 发现条目 | 416（208 条 summary + 208 条 combined，后者是同源逐字拼接） |
| 去重（不插入） | 208（combined 的每一条都与同日 summary 同标题同链接） |
| 无身份跳过 | 1（`bernsteinbear.com` 的 `[Sorry for marking all the posts as unread](rss-only-post-1)`：RSS-only 占位不是 URL） |
| 首次导入 | 207 篇文章 / 207 个版本 / 207 条观察记录 / 22 条账本行 |
| 第二次运行 | 新增 0 篇 / 0 版（账本再追加 22 行，run_id 独立） |
| 未注册来源 | 0（21 个来源目录全部在 `config/sources.yaml` 的注册表里，`pending_sources == []`） |
| 解析错误 / 身份冲突 | 0 / 0 |
| `published_at` 非空行数 | 0（快照日期只进 `article_observations.observed_at`） |
| `legacy/` 完整性 | 209 条 `MANIFEST.json` 摘要全部仍然吻合；`git status legacy/` 为空 |
| 新增测试 | `tests/test_legacy_import.py` **18 passed** |
| 全量测试 | **530 passed**（512 基线 + 18） |
| 静态检查 | `ruff check .` / `ruff format --check .` / `mypy` 全绿 |
| P0 探针 / 变异验证 | 10/10 ABSENT；9/9 变异被捕获 |
| Gate | `bash scripts/verify_p2b0.sh` → `gate result: PASS`（CI 一项 NOT-RUN，未提供 `GH_RUN_ID`） |

`legacy/index.json` 的 `total_entries_on_date` 实测也是 208，但它**只用于核对**：导入的文章数是
207，两者的差额正是那条无身份条目。索引本身不进库——它数的是 `- [` 前缀行数，标题里带方括号的
行（如 `Don't Trip[wire] Yourself`）会被它算成一条，本就只是粗略统计。

### 2. 首次导入（真实输出）

```console
$ .venv/bin/python feed.py migrate legacy --json
{
  "ok": true,
  "run_id": "legacy-20261214T123628Z-e3fe9348",
  "dry_run": false,
  "files_discovered": 22,
  "files_parsed": 22,
  "records_discovered": 416,
  "records_accepted": 207,
  "records_imported": 207,
  "versions_inserted": 207,
  "records_deduplicated": 208,
  "records_skipped": 1,
  "identity_conflicts": 0,
  "missing_timestamps": 207,
  "parse_errors": 0,
  "skipped_by_reason": { "skipped_no_identity": 1 },
  "pending_sources": []
}
```

报告自洽（测试锁定）：`records_discovered(416) == records_accepted(207) +
records_deduplicated(208) + records_skipped(1)`。

### 3. dry-run 与真跑的对照

`--dry-run` **不是"少写几行"**：它把真库 `VACUUM INTO` 到临时目录，在**影子库**上跑完全相同的导入
代码，因此报告与真跑逐字段一致，而真库一行导入数据都不变。

| 时点 | `records_imported` | 真库 `articles` / `article_versions` / `article_observations` / `legacy_import_records` / `crawl_runs` |
|---|---|---|
| `migrate legacy --dry-run`（空库） | 207 | 0 / 0 / 0 / 0 / 0 |
| `migrate legacy`（真跑） | 207 | 207 / 207 / 207 / 22 / 1 |
| `migrate legacy --dry-run`（已导入后） | 0 | 207 / 207 / 207 / 44 / 2 |

第一次 dry-run 与真跑的 13 个计数字段（除 `run_id`/`dry_run`）逐个相等，已由
`test_real_tree_dry_run_writes_nothing_and_matches_real_run` 锁定。CLI 的 `--dry-run` 仍会把
**注册表快照**（`sources`，92 行）写进库——那是配置镜像、不是导入数据，且子命令本来就会创建/迁移
数据库文件；没有它就无法判定信源作用域，报告只能把 21 个来源全报成"未注册"。

### 4. 幂等与再入证明

```console
$ .venv/bin/python feed.py migrate legacy --json     # 第二次
  "run_id": "legacy-20261214T123629Z-0ca7194d",
  "records_imported": 0,
  "versions_inserted": 0,
```

* 每次运行一个独立 `run_id`（`legacy-<UTC 时间戳>-<8 位随机>`，写进 `crawl_runs` 与账本）；
* 两次账本各 22 行（`SELECT run_id, COUNT(*) FROM legacy_import_records GROUP BY 1` → 22 / 22），
  第二次的合计是 `SUM(parsed_entries)=416, SUM(inserted_articles)=0, SUM(deduplicated)=208, SUM(skipped)=1`；
* `article_observations` 从 207 增到 414：每个 run 记一次观察（唯一键是 `(article_id, run_id)`），
  这正是"再入一次 = 又多看见一次"的如实记账，不是重复创建文章。

### 5. 不伪造发布时间

| 断言 | 实测 |
|---|---|
| `article_versions WHERE published_at IS NOT NULL` | 0 |
| `articles WHERE first_published_at IS NOT NULL` | 0 |
| `article_observations.observed_at` 取值 | 只有 `2026-06-19T00:00:00.000000Z` |
| `article_versions.content_quality` | `L1_FEED_SUMMARY` × 207 |
| `article_versions.extraction_method` | `legacy_markdown` × 207 |
| `article_versions.extraction_status` | `not_attempted` × 207（正文仍待 `extract --pending`） |

快照日期是"这份文件哪天生成"，不是文章哪天发布。Markdown 里根本不存在发布时间，所以一律留
`None`；日期落在 `article_observations.observed_at` 与 `articles.first_seen_at`/`last_seen_at`
（同一天也解释了为何它们是 `2026-06-19T00:00:00Z`）。导出的版本仍 `not_attempted`：历史文件只有
标题，真正的正文要靠 Task 7 的提取流水线，导入不冒充"已提取"。

### 6. `legacy/` 只读与账本可核对

* 导入前后对 `MANIFEST.json` 的 209 条 sha256 逐条比对：**现存的 117 个文件全部吻合**
  （其余 92 条是 P2-A Task 3 有意删除的 `crawler.py`，见 `crawler-removal.json`）；
* `git status legacy/` 为空，`tests/test_legacy_assets.py` 的守卫照旧通过；
* 账本里的摘要与 `MANIFEST.json` **逐字相同**，读者可以据此确认"这一轮读的文件就是清单里的那一份"：

  | 文件 | `legacy_import_records.sha256` 前缀 | `MANIFEST.json` |
  |---|---|---|
  | `combined_raw_2026-06-19.md` | `c067f8629875…` | `c067f8629875580bb5eb4d8e66ed68095797cc5f5056f71e44f5704172b9f7ec` |
  | `sources/abortretry.fail/Daily/summary_2026-06-19.md` | `12464428592e…` | `12464428592ed0f9744115973665b98b84896e5f9d4abdccccba4571caafef45` |

* 账本逐文件的计数示例（第二次运行）：`combined_raw_2026-06-19.md` = 解析 208、导入 0、去重 208；
  每份 `summary_*.md` = 解析 10（`bogdanthegeek.github.io` 为 8）、导入 0、去重 0——重复文件被
  **计数**而不是被插入，两者在账本里可分辨。

### 7. 跳过原因分布

| 原因 | 条数 | 含义与处置 |
|---|---|---|
| `skipped_no_identity` | 1 | 非 http(s) 的 RSS-only 占位链接不是身份（沿用 P2-B Task 2 的 `IncompleteIdentityError` 规则，**不**用标题兜底） |
| `missing_source` | 0 | 来源目录不在注册表 → 保持 pending（不建行、不静默丢弃），注册后重跑即导入；合成树测试覆盖这条路径 |
| `unparsable` | 0 | 读不到/非 UTF-8/括号不配对的条目 → 计数，不猜标题与链接；合成树测试覆盖 |

### 8. 剩余风险

1. **真正的发布时间无法恢复**：Markdown 快照里没有任何发布/更新时间戳。虽然若干 URL 自带日期
   （`anildash.com/2026/03/13/…`），但从 URL 反推发布时间属于推断，本任务不做；这些文章的
   `published_at` 会一直是 `NULL`，在"按时间排序"的视图里不会排到最新（不会挤掉真实时间线），
   直到 `extract --pending` 抓到原页面里的 `article:published_time` 之类元数据。
2. **只有标题，没有摘要正文**：summary 行只有 `[标题](链接)`，所以导入版本的 `summary` 也是
   `NULL`、`content_quality` 只能是 `L1_FEED_SUMMARY`（"有标题+链接"）。历史正文内容本身不在
   归档里，不可恢复，只能重新抓取。
3. **`legacy/index.json` 的旧统计不可用于校验到条**：它数的是 `- [` 前缀行数，标题里带方括号的
   行也会被算进去；本报告因此只把它当量级核对（208 vs 导入 207，差额=无身份条目）。
4. **缺失的信源目录不可见**：`legacy/sources` 里 71 个信源只有 `index.md`、没有 `summary`，说明
   历史归档只保留了 2026-06-19 这一天的 21 个信源数据。更早的日期无从导入（文件不存在），
   这不是本任务的缺陷，但"历史只保留了一天"应当在任何"历史全量"的叙述里被说清。
5. **`missing_source` 的处置是"保持 pending"**：如果某个来源目录被永久移出注册表，每次运行都会
   报 `pending_sources` 并让 CLI 退出码为 4（部分失败）。这是刻意的可见性，不是死循环隐患——
   它不写任何行，也不阻塞其它来源。
6. **dry-run 依赖 SQLite 的 `VACUUM INTO`**（3.27+；本机 3.54.1）。若将来要在更老的 SQLite 上
   运行，需换成"备份文件 + 打开副本"的等价实现，否则 `--dry-run` 会直接报错（不会静默降级成
   估算报告）。
