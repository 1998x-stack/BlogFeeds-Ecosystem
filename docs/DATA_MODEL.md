# DATA_MODEL

> 本文档定义仓库中**所有**数据契约。改动任何格式前必须同步更新本文件与对应回归测试。

## 0. 数据资产总览

**运行期唯一权威信源配置是 `config/sources.yaml`**（P1 起）。三类位置不要混淆：
`config/` 是权威配置，`data/` 是运行期产物（gitignored），`legacy/` 是历史资产与旧派生
产物（受版本控制、只读、不被运行期读取）。

| 资产 | 位置 | 数量 | 是否事实来源 | 说明 |
|------|------|------|--------------|------|
| `sources.yaml` | `config/` | 92 条 | ✅ **是** | 运行期真正读取的信源配置 |
| `acquisition.yaml` | `config/` | 1 | ✅ **是** | 并发/超时/重试/上限参数 |
| `feeds.opml` | `legacy/` | 92 outline | 交换格式 | 仅导入/导出用 |
| `index.md` | `legacy/sources/<folder>/` | 92 | ❌ 历史资产 | 信源元数据的历史记录（含 RSS/Website） |
| `crawler.py` | — | **0（已删除）** | — | 92 份重复脚本已在 P2-A 删除，见 `docs/evidence/P2/crawler-removal.json` |
| `Daily/summary_*.md` | `legacy/sources/<folder>/` | 21（全部 `2026-06-19`） | ❌ 历史资产 | 迁移前的每日摘要 |
| `combined_raw_*.md` | `legacy/` | 1（`2026-06-19`） | ❌ 派生 | 由 summary 合并 |
| `index.json` | `legacy/` | 1 | ❌ 派生 | 由 summary 统计 |
| `index.json.bak-2026-06-19` | `legacy/` | 1 | ❌ 历史证据 | Phase 0 归档的**不可复现**旧索引，见 §5 |
| `blogfeeds.db` | `data/` | 1 | ✅ **是** | SQLite（gitignored，运行期产物） |
| `raw/<h[:2]>/<sha256>.xml` | `data/` | 0+ | ✅ **是** | 原始响应，内容寻址（gitignored） |
| `index.json`、`combined_raw_*.md`、`<folder>/Daily/summary_*.md` | `data/exports/` | 0+ | ❌ 派生 | **legacy 路径的运行期产物**（gitignored）。`legacy/` 里同名文件是 2026-06-19 的归档副本 |
| `Daily_Brief_*.md` | — | 0 | — | 历史报告中提到的 17 期**不在仓库内** |

`legacy/MANIFEST.json` 记录全部历史文件的 sha256；`tests/test_legacy_assets.py`
逐文件重算比对，任何修改都会被发现。

**信源清单指纹**（防止无声丢源）：
`sha256("\n".join("{folder}\t{rss_url}"))` = `c88f7e18ae6570858c709290f1d25ad4b34d64e62c612e1f426b630f60d89e9d`
由 `tests/test_registry_inventory.py::test_source_digest_is_unchanged` 锁定。

## 1. 信源注册表：`config/sources.yaml`

```yaml
version: 1
sources:
- id: abortretry.fail          # 唯一键；默认由 name 派生
  name: abortretry.fail
  feed_url: https://www.abortretry.fail/feed   # 唯一键
  website_url: https://abortretry.fail
  enabled: true
  folder: abortretry.fail       # 与 legacy/sources/<folder> 对应，便于回溯历史资产
```

| 规则 | 说明 |
|------|------|
| `feed_url` / `id` | 全局唯一；重复会让 `sources validate` **报错**（不静默去重） |
| `feed_url` | 必须过 `UrlPolicy`（scheme / 凭据 / 私网 / 元数据地址） |
| 缺省 `enabled` | 视为 `true`；`enabled: false` 的源参与校验但 `fetch` 会跳过 |
| 编码 | UTF-8 |

契约定义在 `src/blogfeeds/domain/sources.py`（`FeedSource` / `SourceRegistry`）。

## 1b. 历史信源元数据：`legacy/sources/<folder>/index.md`

```markdown
# {Title}

- **RSS URL**: https://example.com/feed.xml
- **Website**: https://example.com
```

| 规则 | 说明 |
|------|------|
| `folder` | 目录名；legacy 路径按它排序后作为运行顺序（`config/sources.yaml` 的 `folder` 字段与此一致）；80 个 `*.com` 域名 + 12 个特殊形态（如 `devblogs.microsoft.com_oldnewthing`、`utcc.utoronto.ca_~cks`） |
| `# ` 行 | 标题，缺省回退为目录名 |
| `- **RSS URL**:` | **必需**；缺失时该目录被忽略并记 `warning source.missing_rss_url` |
| `- **Website**:` | 可选 |
| 编码 | UTF-8 |

**不变量**
* 每个含 `index.md` 且带 RSS URL 的目录 = 一个信源。
* `src/`、`tests/`、`docs/`、`scripts/`、`Daily/`、`archives/`、`tools/`、`07-Future/`
  不参与扫描（`acquisition/registry.py` 的 `SKIP_DIRS`，**唯一定义处**）。
* 该扫描器现在只服务于**历史资产**与迁移脚本；运行期采集读 `config/sources.yaml`。

## 2. 每日摘要：`data/exports/<folder>/Daily/summary_{YYYY-MM-DD}.md`

```markdown
# {Folder Title} Daily Summary - 2026-06-19

- [Entry One](https://example.com/one)
- [Entry Two](https://example.com/two)
```

| 规则 | 说明 |
|------|------|
| 文件名 | `summary_{run_date}.md`，`run_date` **必须**是请求日期（不是"今天"） |
| 条目上限 | `BLOG_FEEDS_MAX_ENTRIES_PER_SUMMARY`（默认 10） |
| 空 Feed | 仍写文件，正文为 `*No new entries found.*`（证明"当天检查过"） |
| 转义 | 标题中的 `[` `]` 转义为 `\[` `\]`，避免破坏 Markdown 链接 |
| 写入 | 原子写（临时文件 + `os.replace`） |

**不变量**：一个 `(folder, run_date)` 至多一份文件；重复执行结果相同（幂等）。

## 3. 合并产物：`data/exports/combined_raw_{YYYY-MM-DD}.md`

```
# Combined Raw Feed Summary - {date}

*Aggregated from {N} source feeds on {date}*

---

{summary_1 全文}

---

{summary_2 全文}
...
```

**不变量**
* 只包含**同一天**的 summary，按目录名升序。
* 当天没有任何 summary 时**不写文件**（防止用空内容覆盖历史），并记 WARNING。

## 4. 索引：`data/exports/index.json`

```json
{
  "metadata": {
    "schema_version": 1,
    "run_date": "2026-06-19",
    "generated_at": "2026-06-19T00:00:00+08:00",
    "generated_at_source": "fixed",
    "total_blogs": 92,
    "sources_with_data_on_date": 21,
    "total_entries_on_date": 208,
    "description": "BlogFeeds-Ecosystem source index"
  },
  "blogs": {
    "abortretry.fail": {
      "name": "abortretry.fail",
      "total_files": 1,
      "latest_date": "2026-06-19",
      "has_data_on_date": true,
      "entries_on_date": 10
    }
  }
}
```

| 字段 | 语义 | 约束 |
|------|------|------|
| `schema_version` | 结构版本 | 结构变更必须 +1 |
| `run_date` | **统计口径** | 必须等于请求日期 |
| `generated_at` | 生成时刻 | `--deterministic` 时固定为 `{run_date}T00:00:00+08:00` |
| `generated_at_source` | `clock` / `fixed` | 与上一字段一致 |
| `total_blogs` | 扫描到的信源目录数 | 92 |
| `sources_with_data_on_date` | **当天**有 summary 的信源数 | ≤ `total_blogs` |
| `total_entries_on_date` | **当天**所有 summary 的条目总数 | 与 `blogs[*].entries_on_date` 求和一致 |
| `blogs[folder].total_files` | 该信源历史 summary 份数 | ≥ 0 |
| `blogs[folder].latest_date` | 该信源最新 summary 日期 | 与 `run_date` 无关 |
| `blogs[folder].has_data_on_date` | 当天是否有 summary | 布尔 |
| `blogs[folder].entries_on_date` | 当天条目数 | 与文件内容一致 |

**不变量**
* 同输入两次生成 → **逐字节相同**（`--deterministic`）。
* 仓库内没有任何 summary 时**不写文件**（防止清空历史索引）。
* `blogs` 的键按目录名升序。

### 4.1 与旧 schema 的差异（破坏性变更）
| 旧字段 | 新字段 | 原因 |
|--------|--------|------|
| `sources_with_data` | `sources_with_data_on_date` | 旧值实际是"最新一份 summary 有数据"，与日期无关 |
| `total_entries_today` | `total_entries_on_date` | 同上，且"today"具有误导性 |
| （无） | `run_date` | 显式记录统计口径 |
| （无） | `schema_version` | 结构演进 |
| （无） | `generated_at_source` | 区分墙钟与确定性 |

## 5. 历史归档：`legacy/index.json.bak-2026-06-19`

Phase 0 审计发现**已提交的 `index.json` 无法由仓库数据复现**：

| 项 | 已提交（旧） | 由数据实测（新） |
|----|--------------|------------------|
| `sources_with_data` | 90 | **21** |
| `total_entries_today` | 883 | **208** |
| `generated_at` | `2026-06-19T16:30:53+08:00` | 确定性固定值 |

结论：旧索引是早期脚本的产物，与实际数据不符。处置方式为**归档保留 + 用新代码重建**，
不删除任何历史数据（summary 原文未改动）。

## 6. 抓取结果契约

```python
class FetchStatus(str, Enum):
    OK = "ok"                  # 成功：2xx + 合法 Feed + ≥1 条目
    EMPTY = "empty"            # 成功：2xx + 合法 Feed + 0 条目
    MALFORMED = "malformed"    # 失败：解析器报文档损坏（如截断 XML）
    NOT_A_FEED = "not_a_feed"  # 失败：内容不是 Feed（HTML/JSON/空）
    HTTP_ERROR = "http_error"  # 失败：非 2xx
    TIMEOUT = "timeout"        # 失败：超时
    NETWORK_ERROR = "network_error"  # 失败：连接/DNS/其它传输错误
    DISABLED = "disabled"      # 未尝试：fetcher 未配置

SUCCESS_STATUSES = frozenset({OK, EMPTY})   # 唯一成功集合
```

`FetchResult` 额外携带 `fetcher`、`url`、`http_status`、`content`、`inspection`、`detail`。
`SourceOutcome.detail` 形如 `malformed:bozo=SAXParseException` / `http_error:http_status=404`。

## 6b. SQLite 契约（P1-C）

DDL 唯一来源：`src/blogfeeds/storage/migrations/`（按序执行，每份带 sha256 校验）。
当前版本 **2**：`0001_initial.sql`（P1-C 基础表）、`0002_article_content.sql`（P2-B 正文/质量/提取审计）。

`0002` 新增：

| 变更 | 内容 |
|------|------|
| `article_versions` +7 列 | `content_text`、`content_quality`（CHECK ∈ L0_TITLE_ONLY/L1_FEED_SUMMARY/L2_PARTIAL_CONTENT/L3_FULL_CONTENT，默认 `L1_FEED_SUMMARY`）、`extraction_method`、`extractor_version`、`extraction_status`（默认 `not_attempted`）、`error_reason`、`content_length` |
| `articles` +1 列 | `language`（可空） |
| `extraction_attempts` | 每次提取一行（article_id/version_id/method/extractor_version/raw_sha256/content_hash/content_length/quality/status/error_reason/created_at） |
| `article_identity_conflicts` | 身份冲突的**持久**记录（P2-B.0 只在 summary/log 里计数，0002 起落库） |
| `legacy_import_records` | legacy 导入逐文件记账（path/sha256/run id/计数） |

**内容质量语义**：等级只表达**覆盖度**，不代表真实性或可信度；`L3` 必须有理由相信正文基本完整，
不能仅凭长度判定。未知发布时间保持 `NULL`，绝不伪造。

| 表 | 关键列 | 唯一/外键约束 |


| 表 | 关键列 | 唯一/外键约束 |
|----|--------|----------------|
| `schema_migrations` | `version`, `applied_at` | PK(version) |
| `sources` | `source_id`, `name`, `feed_url`, `enabled`, `synced_at` | PK(source_id), UNIQUE(feed_url) |
| `source_state` | `etag`, `last_modified`, `content_hash`, `last_checked_at`, `last_success_at`, `consecutive_failures`, `last_status` | PK(source_id) → sources |
| `crawl_runs` | `run_id`, `started_at`, `finished_at`, `status`, 计数列, `failure_categories`(JSON) | PK(run_id) |
| `fetch_attempts` | `run_id`, `source_id`, `attempt_number`, `status`, `http_status`, `error_code`, `elapsed_ms` | FK run_id → crawl_runs |
| `raw_objects` | `content_hash`, `byte_size`, `content_type`, `stored_path` | PK(content_hash) |
| `articles` | `article_id`, `source_id`, `canonical_url`, `title`, `first_seen_at`, `last_seen_at`, `first_published_at`, `current_version_id`, `current_hash` | UNIQUE(source_id, canonical_url) |
| `article_identities` | `article_id`, `source_id`, `identity_type`, `identity_value` | PK(source_id, identity_type, identity_value) |
| `article_versions` | `article_id`, `version_number`, `content_hash`, `title`, `summary`, `published_at`, `raw_object_hash` | UNIQUE(article_id, version_number), UNIQUE(article_id, content_hash) |
| `article_observations` | `article_id`, `run_id`, `observed_at`, `seen_version_id` | UNIQUE(article_id, run_id) |

**时间**：数据库统一存 UTC，格式 `YYYY-MM-DDTHH:MM:SS.ffffffZ`；展示层再转本地时区。

**内容指纹**：`sha256(title \x1f summary \x1f url \x1f published \x1f updated \x1f author)`，
**不含** `discovered_at`（否则每次采集都会产生新版本）。

**身份解析顺序**：收集 `external_id` → `url` 别名 → `canonical_url` 的**全部**命中再判定；0 命中 → 新建，
唯一命中 → 复用并补别名，≥2 命中指向不同文章 → **身份冲突**（不覆盖、不合并、不删除，只记录证据并
跳过该条目，见 `Repository._resolve_article` 的判定表与 `docs/evidence/P2/critical-hardening.md` BF-ID-001）。

**原始响应**：`data/raw/<hash[:2]>/<sha256>.xml`，DB 只存引用；`data/` 已被 gitignore。

## 7. 退出码契约

| 码 | 语义 | 触发条件 |
|----|------|----------|
| 0 | 成功 | 无失败（空 Feed 也算成功） |
| 2 | 用法错误 | 未知参数、缺值、非法日期、未知 fetcher、空链路 |
| 3 | 配置错误 | 环境变量非法、数据目录不存在、无信源、无可用 fetcher |
| 4 | 部分失败 | 有成功且有失败 |
| 5 | 全部失败 | 所有信源失败 |
| 6 | 内部错误 | 存储失败、未预期异常 |

由 `blogfeeds.domain.errors.exit_code_for(report)` 唯一派生；`tests/test_cli_contract.py` 锁定。

## 8. P2-C / P3 / P4 增量契约（规划）

0003 jobs 已合并；0004 快照迁移在独立 PR 中实现，待 CI 验证；0005 及以后尚未实现。以下为后续编号唯一权威。新增 migration 与 down/恢复步骤，升级前备份，不改已应用 SQL。

| 版本 | 文件 | 归属 |
|---|---|---|
| 0003 | 0003_jobs_and_fts.sql（仅 jobs） | P2-C Task1 |
| 0004 | 0004_content_snapshots.sql | P2-C Task11 |
| 0005 | 0005_fts.sql | P2-C Task4 |
| 0006 | 0006_intelligence.sql | P3-B 旧 Task1 |
| 0007 | 0007_opportunities.sql | P3-B B1 |
| 0008 | 0008_assets_patterns.sql | P3-C C1/C2 共同设计后一次应用 |
| 0009+ | 按需，先更新本表 | P4 R1 起 |

### 8.1 Evidence foundation

content_snapshots(snapshot_id PK, version_id FK, normalized_text, text_hash, extraction_method, extractor_version, quality, source_kind, raw_object_ref nullable, created_at) 不可变；content_blocks(snapshot_id, block_id, ordinal, kind, start_offset, end_offset, text_hash)；current_snapshot 投影。Feed version 与提取正文分离，同一内容幂等复用，变化保留历史，缺 raw 明示。Unicode 半开区间；块边界、全文 hash 可复核。FTS 当前投影。只回填仍可访问文本，不能复原被覆盖的正文。引用历史快照及 raw 受备份/GC 保护。EvidenceSpan(snapshot_id FK, chunk_id, start_offset, end_offset, quote, text_hash, source_url, verification_status)；定位与语义支持分别存储。

### 8.2 三类逻辑实体

详细字段见 [产品规格](OPPORTUNITY_ENGINE_SPEC.md)。以下为最小逻辑关系，不要求机械拆表；实施时补 SQL、约束、索引与样例。

| 关系 | 契约 |
|---|---|
| opportunities / opportunity_revisions | stable ID、customer/problem/workflow、不可变分析修订、评分版本、coverage、核验日期 |
| opportunity_competitors / commercial_claims | 竞品、价格/周期/币种、需求/付费/营收证据等级、自述标志、证据 FK |
| opportunity_aliases / merge_events | 合并映射、理由、操作者、可撤销历史 |
| technical_assets / asset_revisions | canonical repo、平台 ID nullable、capability/component、许可、状态、观察时间 |
| engineering_patterns / pattern_revisions | problem/context/mechanism/invariants/tradeoffs/limitations、审核、证据 |
| opportunity_assets / opportunity_patterns / pattern_assets | 多对多、唯一关系键、来源与理由 |
| entity_evidence / feedback | 实体修订与证据关联（真实 FK 或 typed relation，禁止孤儿）、人工反馈 |
| research_runs / budget reservations | 任务/策略/预算/来源/状态/unknown usage/失败，P4 扩展外部研究 |

job 业务写与完成状态同事务校验 lease_token。unknown 不等于0；排序、置信、coverage 独立，MRR 情景与真实主张分开。长文本可用版本化 JSON，关系可检索。UTC 存储、配置时区显示。

### 8.3 迁移验收

0004 先于 0005，0008 两领域先共同设计后应用。空库/旧库升级、幂等、原子失败回滚、checksum、历史 ID 保留、fencing、FK/integrity、备份恢复、FTS 与当前快照一致、历史证据可复核。P2 Task5 覆盖0003–0005；P3 各 PR 验证自身迁移。未运行写 NOT RUN。

### 8.4 Task11 实施细化（待 CI 验证）

snapshot_id 为 SQLite 整数主键；(version_id, identity_hash) 幂等。identity_hash 包含文本 hash、块结构、质量、来源、提取器及原始对象/哈希，不含时间；同文本但不同原始证据可保留不同快照。current_content_snapshots 复合 FK 防止跨版本投影。旧正文回填为 legacy_unknown，块结构未知则 plain，不虚构旧原始网页；已无法确认完整的历史 L3 降为 L1/L2，历史 attempt 原记录保留。0004 专用 Python 回填在 SQL 和 marker 同一事务内，固定迁移行为不得后改。显式 feed_content 单独存储并参与新 Feed 指纹，无显式正文的旧指纹不变。网页仅记录实际字节 hash，raw_object_ref=NULL 表示未保留原始对象；Feed 有真实对象才引用。快照与块拒绝 UPDATE/DELETE/REPLACE；删除保留证据的版本需未来显式审计方案。下游 FTS 必须从 current_content_snapshots 读取，不使用可变正文投影。备份恢复为本阶段安全回退路径；全局 down 工具仍归 Task5。
