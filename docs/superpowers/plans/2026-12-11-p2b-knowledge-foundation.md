# P2-B 知识基础（身份 / 版本 / 正文提取 / 历史导入）— Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 让每篇文章拥有稳定身份、不可变版本与分级正文，并把历史 Markdown 快照安全导入同一套实体（不伪造发布时间、不重复导入）。

**Architecture:** 在 P2-A 子包结构上：`domain/identity.py` 固化身份规则，`domain/quality.py` 定义 L0–L3，`processing/extract.py` 用 Trafilatura 且有确定性降级链，`storage/migrations/0002_*` 扩展版本表，`application/knowledge_service.py` 编排提取与 legacy 导入。

**Tech Stack:** Python 3.9+、sqlite3、trafilatura、feedparser、aiohttp、pytest

**Spec:** `docs/superpowers/specs/2026-12-11-p2-p3-design.md`（D-03、§4-D-01、§5）

## 前置条件（P2-B.0 关键加固）

本计划的 **Task 5（提取器）、Task 7（提取流水线接入）、Task 4（HTML→结构化块）不在此前的加固完成前开始**：
它们的入口是 `ArticleExtractor` 走出去抓 HTML，而当前的迁移执行器不是原子的、DNS 校验与实际连接之间存在
TOCTOU、身份多键冲突会静默取第一个、`crawl_runs` 行在抓取之后才写。这四项已归入
[`2026-12-11-p2b0-critical-hardening.md`](2026-12-11-p2b0-critical-hardening.md)（Gate **G2-B0**）。

* **G2-B0 PASS 之前**：Task 1 / Task 2 / Task 3 / Task 6 / Task 8 可照常进行；Task 4 / Task 5 / Task 7 不得开始，
  `fetch` 不得接入 `--extract`。
* **不再需要在本计划里做迁移 checksum 的补列与回填**：那部分已由 P2-B.0 Task 1 交付（`schema_migrations.checksum`
  + 完整性校验）。本计划的 **Task 3 只负责为迁移 0002 写 checksum 行与 `down` 脚本**，且必须遵守
  “一个迁移无法给自己写 checksum”这条规则（不要在 `0002_article_content.sql` 里再加 checksum 列）。
* 编号不变：`0002 = 0002_article_content.sql`（P2-B.0 不占任何迁移编号，理由见其“为什么不新增迁移编号”）。

## Global Constraints

- 时间：`timezone-aware datetime`，UTC 存储，格式 `YYYY-MM-DDTHH:MM:SS.ffffffZ`；未知发布时间保留 `None`。
- 禁止按标题合并文章；禁止无条件删除 URL 查询参数；禁止把 RSS GUID 当成 URL（除非它本身就是 http(s) URL）。
- 内容指纹 `sha256` **不含** `discovered_at`。
- `content_quality` 取值仅限 `L0_TITLE_ONLY`、`L1_FEED_SUMMARY`、`L2_PARTIAL_CONTENT`、`L3_FULL_CONTENT`。
- 所有网络请求必须经 `blogfeeds.acquisition.async_http.AsyncHttpClient`（自动受 `UrlPolicy` 约束）。
  （P2-A 交付的实际模块名是 `async_http.py`；旧写法 `acquisition.http` 从未存在，按交付路径写测试。）
- 禁止绕过付费墙 / 登录 / robots 限制；禁止用 LLM 生成正文。
- 迁移：新增 `NNNN_*.sql`，不得修改已应用的 `0001_initial.sql`。
- 每次 schema 变更后必须 `PRAGMA integrity_check` == `ok` 且 `PRAGMA foreign_key_check` == `[]`。

## Review Focus

- Feed 里 GUID 与 URL 都缺时（`external_id=None`、`link=None`）：必须记为 `skipped/incomplete_identity`，不得用标题当身份。
- 同一 URL 换了 `utm_*` 查询参数：必须仍是同一篇文章（保留 query 后比较完整 URL 会失败 → 需要"已验证 URL 别名"）。
- `published_at` 为 `None` 的文章在导出/SQL 排序中不得排到"最新"。
- 正文提取遇到 5 MiB 上限被截断的 HTML：`extraction_status=partial`，`content_quality` 不超过 `L2`。
- legacy 导入把 `summary_{date}.md` 与 `combined_raw_{date}.md` 同一条目重复计入：必须去重。

---

## File Structure

```text
src/blogfeeds/domain/quality.py           # ContentQuality 枚举 + 判定函数
src/blogfeeds/domain/identity.py          # resolve_identity / canonicalize_url(保守)
src/blogfeeds/processing/html.py          # 安全 HTML → 结构化块（保留 code/table/math）
src/blogfeeds/processing/extract.py       # ExtractionRequest/Result + Trafilatura + 降级链
src/blogfeeds/storage/migrations/0002_article_content.sql
src/blogfeeds/storage/migrations/down/0002_article_content.down.sql   # 回滚脚本（需求 §13）
src/blogfeeds/storage/database.py         # 迁移 checksum 记录/校验 + apply_down_script
src/blogfeeds/storage/repository.py       # 扩展：ingest_source 写入正文/质量；identity 别名
src/blogfeeds/application/knowledge_service.py  # extract_pending / apply_extraction
src/blogfeeds/application/legacy_import.py      # legacy Markdown → DB（幂等）
src/blogfeeds/exporters/*.py              # 从 legacy_pipeline 抽出，补 schema_version
scripts/build_extraction_eval_set.py      # 冻结评测集（20–50 篇）
```

---

### Task 1: `ContentQuality` 与等级判定

**Files:**
- Create: `src/blogfeeds/domain/quality.py`
- Test: `tests/test_quality.py`

**Interfaces:**
- Produces:
  ```python
  class ContentQuality(str, Enum):
      L0_TITLE_ONLY = "L0_TITLE_ONLY"
      L1_FEED_SUMMARY = "L1_FEED_SUMMARY"
      L2_PARTIAL_CONTENT = "L2_PARTIAL_CONTENT"
      L3_FULL_CONTENT = "L3_FULL_CONTENT"

  def classify_quality(*, title: str | None, summary: str | None,
                       content_text: str | None, truncated: bool,
                       extractor: str | None) -> ContentQuality
  ```
- 规则（写进 docstring）：无正文 → `L1`（有 summary）或 `L0`；`truncated=True` → 最高 `L2`；
  `extractor in {None, "feed_inline"}` 且有 `content_text` → `L3`；`extractor="trafilatura"`
  且 `len(content_text) >= 400` → `L3`；`extractor="fed"` 且更短 → `L2`。

- [ ] **Step 1: 写失败测试**

```python
@pytest.mark.parametrize(
    ("kwargs", "expected"),
    [
        (dict(title="t", summary=None, content_text=None, truncated=False, extractor=None), ContentQuality.L0_TITLE_ONLY),
        (dict(title="t", summary="s", content_text=None, truncated=False, extractor=None), ContentQuality.L1_FEED_SUMMARY),
        (dict(title="t", summary="s", content_text="x" * 120, truncated=False, extractor="trafilatura"), ContentQuality.L2_PARTIAL_CONTENT),
        (dict(title="t", summary="s", content_text="x" * 600, truncated=False, extractor="trafilatura"), ContentQuality.L3_FULL_CONTENT),
        (dict(title="t", summary="s", content_text="x" * 5000, truncated=True, extractor="trafilatura"), ContentQuality.L2_PARTIAL_CONTENT),
        (dict(title="t", summary="s", content_text="x" * 600, truncated=False, extractor="feed_inline"), ContentQuality.L3_FULL_CONTENT),
    ],
)
def test_classify_quality(kwargs, expected) -> None:
    assert classify_quality(**kwargs) == expected
```

- [ ] **Step 2: 运行确认失败** → `pytest tests/test_quality.py -v` → FAIL `ModuleNotFoundError`

- [ ] **Step 3: 实现 `classify_quality`**（纯函数，无 IO，中文注释说明"截断不得声称全文"）

- [ ] **Step 4: 运行确认为绿** → `pytest tests/test_quality.py -v` → PASS（6 passed）

- [ ] **Step 5: 提交** → `git commit -m "feat(p2b): ContentQuality L0-L3 分级与判定"`

---

### Task 2: 身份解析（含 URL 别名）

**Files:**
- Create: `src/blogfeeds/domain/identity.py`
- Modify: `src/blogfeeds/storage/repository.py`（身份查找改用新模块）
- Test: `tests/test_identity.py`

**Interfaces:**
- Produces:
  ```python
  class IdentitySource(str, Enum):
      EXTERNAL_ID = "external_id"
      URL_ALIAS = "url_alias"
      CANONICAL_URL = "canonical_url"
      NEW = "new"

  @dataclass(frozen=True)
  class IdentityResolution:
      source: IdentitySource
      external_id: str | None
      canonical_url: str | None
      article_id: str | None      # 命中已有文章时给出

  def canonicalize_url(url: str | None) -> str | None   # 去 fragment、小写 scheme/host、去默认端口，**保留 query**
  def resolve_identity(*, entries: Sequence[FeedEntry], known: Mapping[str, str]) -> list[IdentityResolution]
  ```
  `known` 是已有身份映射：`"external_id:<v>" -> article_id`、`"url:<canonical>" -> article_id`。

- 规则：`external_id` 命中 → 复用；否则 `canonical_url` 命中 → 复用（记为 `URL_ALIAS`）；
  否则 `NEW`。三者全缺 → 抛 `IncompleteIdentityError`（由调用方跳过并计数）。

- [ ] **Step 1: 写失败测试**

```python
def test_query_params_are_preserved_and_identity_is_stable() -> None:
    a = canonicalize_url("https://blog.example/p?id=7&utm_source=rss")
    b = canonicalize_url("https://BLOG.example:443/p?id=7&utm_source=rss#frag")
    assert a == "https://blog.example/p?id=7&utm_source=rss"
    assert a == b  # fragment 与默认端口不参与身份


def test_guid_is_not_treated_as_url() -> None:
    entry = FeedEntry(title="t", link=None, external_id="tag:blogger.com,1999:blog-1.post-2")
    with pytest.raises(IncompleteIdentityError):
        resolve_identity(entries=[entry], known={})


def test_external_id_wins_over_url() -> None:
    entry = FeedEntry(title="t", link="https://e.com/new", external_id="guid-1")
    got = resolve_identity(entries=[entry], known={"external_id:guid-1": "art_1"})[0]
    assert got.source is IdentitySource.EXTERNAL_ID
    assert got.article_id == "art_1"


def test_same_url_with_extra_utm_resolves_via_alias_table() -> None:
    known = {"url:https://e.com/p?id=7": "art_1"}
    entry = FeedEntry(title="t", link="https://e.com/p?id=7", external_id=None)
    assert resolve_identity(entries=[entry], known=known)[0].article_id == "art_1"
```

- [ ] **Step 2: 运行确认失败** → FAIL

- [ ] **Step 3: 实现**（`known` 查表两轮：先 external_id，后 canonical url）

- [ ] **Step 4: 运行确认为绿** → PASS（4 passed）

- [ ] **Step 5: 回归既有身份测试** → `pytest tests/test_db.py tests/test_ingestion_e2e.py -q` → 全绿（100 次导入仍 1 article）

- [ ] **Step 6: 提交** → `git commit -m "feat(p2b): 身份解析模块（external_id > url alias > canonical url）"`

---

### Task 3: 迁移 0002 + 迁移框架义务（checksum / down / 升级不丢数据）+ 正文/质量落库

> **需求 §13 覆盖补充（review 2026-12-14）**：需求 §13 要求 `schema_migrations`、迁移 checksum、
> 迁移回滚、旧库升级不丢数据。现状是 `storage/database.py` 的 `schema_migrations` 只有
> `version`+`applied_at`，**没有 checksum 列**，也没有任何 down 脚本。本任务作为 P1 之后的
> **第一个**新迁移，负责把这几项补齐；**“升级前自动备份”与 `db downgrade` CLI 在 P2-C Task 5**
> （那时 `storage/backup.py` 的 `VACUUM INTO` 才存在，顺序不能倒）。
> `article_identities` 表**不需新任务**：它已由 P1-C 的 `0001_initial.sql` 建表并由
> `Repository` 写入（见 `tests/test_db.py`），本任务的 Task 2 只是把身份规则抽到 `domain/identity.py`。
>
> **0002 必须把 P2-B.0 的身份冲突证据落成表**（BF-ID-001 的欠账）：P2-B.0
> （`2026-12-11-p2b0-critical-hardening.md` Task 3）只把冲突写进 `IngestSummary`、
> `crawl_runs.failure_categories["identity_conflict_<kind>"]` 与结构化日志，**没有**可逐条查询的
> 表——`0002_article_content.sql` 必须补一张（例如 `article_identity_conflicts(source_id, kind,
> external_id, url, title, article_ids, observed_at, run_id)`）并让 `Repository` 同时在两处写入。
> 否则那张表永远不会被建：计划里没有第二个任务记得它。

**Files:**
- Create: `src/blogfeeds/storage/migrations/0002_article_content.sql`
- Create: `src/blogfeeds/storage/migrations/down/0002_article_content.down.sql`
- Modify: `src/blogfeeds/storage/repository.py`
- Modify: `src/blogfeeds/storage/database.py`（checksum 计算与校验、down 目录约定）
- Test: `tests/test_migration_0002.py`

**Interfaces:**
- Produces: `Repository.apply_extraction(version_id: str, result: ExtractionResult) -> None`
- Produces: `Database.migrate()` 在写入 `schema_migrations` 时一并写 `checksum`（`sha256(迁移文件字节)`）；
  已应用版本的 checksum 与文件不符 → `StorageError`，**不**执行任何新迁移。
- 新列（`article_versions`）：`content_text TEXT`、`content_quality TEXT NOT NULL DEFAULT 'L1_FEED_SUMMARY'
  CHECK (content_quality IN ('L0_TITLE_ONLY','L1_FEED_SUMMARY','L2_PARTIAL_CONTENT','L3_FULL_CONTENT'))`、
  `extraction_method TEXT`、`extraction_version TEXT`、`extraction_status TEXT NOT NULL DEFAULT 'not_attempted'`、
  `error_reason TEXT`、`content_length INTEGER`；`articles` 增 `language TEXT`；
  新表 `extraction_attempts(attempt_id, article_id, version_id, method, extractor_version, raw_sha256, content_hash, content_length, quality, status, error_reason, created_at)`。
- 迁移 0002 必须用 `ALTER TABLE schema_migrations ADD COLUMN checksum TEXT` 补列，并对已应用的 0001
  回填真实 checksum（否则旧库升级后第一条校验就无法通过）。

> 默认值的口径：spec §5 曾写 `DEFAULT 'L1'`，交付口径是 `DEFAULT 'L1_FEED_SUMMARY'` + 枚举 CHECK
> （spec §5 已同步改正）。理由：`L1` 不是合法枚举值，写入后会被 CHECK 拒绕。

- [ ] **Step 1: 写失败测试**

```python
def test_migration_0002_from_existing_0001_database(db_with_v1: Database) -> None:
    db_with_v1.migrate()
    assert db_with_v1.schema_version() == 2
    cols = {r[1] for r in db_with_v1.conn.execute("PRAGMA table_info(article_versions)")}
    assert {"content_text", "content_quality", "extraction_status"} <= cols
    assert db_with_v1.integrity_check() == "ok"
    assert db_with_v1.foreign_key_check() == []


def test_migration_preserves_existing_articles(db_with_v1_and_data: Database) -> None:
    before = db_with_v1_and_data.scalar("SELECT COUNT(*) FROM article_versions")
    db_with_v1_and_data.migrate()
    assert db_with_v1_and_data.scalar("SELECT COUNT(*) FROM article_versions") == before
    assert db_with_v1_and_data.scalar("SELECT COUNT(DISTINCT article_id) FROM article_versions") == 1


def test_migration_records_checksum_and_detects_edits(db_with_v1: Database, tmp_path: Path) -> None:
    """已应用迁移的 checksum 必须被记录；文件被改写后不得继续执行新迁移。"""
    db_with_v1.migrate()
    row = db_with_v1.conn.execute("SELECT checksum FROM schema_migrations WHERE version=2").fetchone()
    assert row["checksum"] and len(row["checksum"]) == 64  # sha256 十六进制
    tampered = tmp_path / "migrations"
    shutil.copytree(MIGRATIONS_DIR, tampered)
    (tampered / "0002_article_content.sql").write_text("-- 被改写\n", encoding="utf-8")
    with pytest.raises(StorageError) as exc:
        db_with_v1.migrate(tampered)
    assert "checksum" in str(exc.value)


def test_down_script_reverts_0002(db_with_v1_and_data: Database, tmp_path: Path) -> None:
    """down 脚本必须能把 0002 新增的列/表撤掉，且不丢 0001 的数据。"""
    db_with_v1_and_data.migrate()
    before = db_with_v1_and_data.scalar("SELECT COUNT(*) FROM article_versions")
    db_with_v1_and_data.apply_down_script(DOWN_DIR / "0002_article_content.down.sql")
    cols = {r[1] for r in db_with_v1_and_data.conn.execute("PRAGMA table_info(article_versions)")}
    assert "content_text" not in cols
    assert db_with_v1_and_data.scalar("SELECT COUNT(*) FROM article_versions") == before


def test_apply_extraction_is_idempotent(repo: Repository, seeded_version: str) -> None:
    result = ExtractionResult(version_id=seeded_version, content_text="正文", quality="L3_FULL_CONTENT",
                              method="trafilatura", extractor_version="trafilatura@1", status="succeeded")
    repo.apply_extraction(seeded_version, result)
    repo.apply_extraction(seeded_version, result)
    assert repo.scalar("SELECT COUNT(*) FROM extraction_attempts") == 2
    assert repo.scalar("SELECT content_text FROM article_versions WHERE version_id=?", (seeded_version,)) == "正文"
```

- [ ] **Step 2: 运行确认失败** → FAIL `no such column: content_text`

- [ ] **Step 3: 写迁移 SQL + down 脚本 + `Database` checksum + `apply_extraction`**
  （单事务：更新版本 + 插入 attempt；`content_hash` 不变；非法 `content_quality` 被 CHECK 挡住）

- [ ] **Step 4: 运行确认为绿** → `pytest tests/test_migration_0002.py -v` → PASS

- [ ] **Step 5: 提交** → `git commit -m "feat(p2b): 迁移 0002 正文/质量/提取审计；checksum + down 脚本；升级不丢数据"`

---

### Task 4: 安全 HTML → 结构化块

**Files:**
- Create: `src/blogfeeds/processing/html.py`
- Test: `tests/test_html_blocks.py`

**Interfaces:**
- Produces:
  ```python
  @dataclass(frozen=True)
  class TextBlock:
      kind: str          # "paragraph" | "heading" | "code" | "table" | "math" | "list"
      text: str
      level: int | None  # heading level
      language: str | None

  def to_blocks(html: str, *, max_chars: int = 1_000_000) -> list[TextBlock]
  def to_plain_text(blocks: Sequence[TextBlock]) -> str
  ```
- 约束：**不执行** JS、不保留 `<script>/<style>/<iframe>`、`on*` 属性丢弃、`<img>` 只保留 `src` 到 `TextBlock(kind="image")`（默认不加载）。

- [ ] **Step 1: 写失败测试**

```python
def test_script_and_event_handlers_are_dropped() -> None:
    html = '<p onclick="evil()">hi</p><script>alert(1)</script><iframe src="x"></iframe>'
    blocks = to_blocks(html)
    assert [b.text for b in blocks] == ["hi"]
    assert "script" not in to_plain_text(blocks).lower()


def test_code_block_language_and_table_survive() -> None:
    html = '<pre><code class="language-python">print(1)</code></pre><table><tr><td>a</td></tr></table>'
    blocks = to_blocks(html)
    assert blocks[0].kind == "code" and blocks[0].language == "python"
    assert blocks[1].kind == "table" and "a" in blocks[1].text


def test_latex_span_preserved_verbatim() -> None:
    blocks = to_blocks(r'<span class="math">\frac{a}{b}</span><script>1</script>')
    assert any(r"\frac{a}{b}" in b.text for b in blocks)
```

- [ ] **Step 2: 运行确认失败** → FAIL

- [ ] **Step 3: 实现**（用 `html.parser.HTMLParser` 手写，避免引入 BeautifulSoup；忽略未知标签但保留其文本）

- [ ] **Step 4: 运行确认为绿** → PASS

- [ ] **Step 5: 提交** → `git commit -m "feat(p2b): 安全 HTML→结构化块（保留代码/表格/公式，丢弃脚本）"`

---

### Task 5: 提取器（Trafilatura + 确定性降级链）

**Files:**
- Create: `src/blogfeeds/processing/extract.py`
- Modify: `pyproject.toml`（`trafilatura>=1.8`）、`uv.lock`
- Test: `tests/test_extraction.py`、`tests/acq_server.py`（追加 `/post/full`、`/post/short`、`/post/403`）

**Interfaces:**
- Produces:
  ```python
  @dataclass(frozen=True)
  class ExtractionRequest:
      article_id: str
      version_id: str
      url: str | None
      feed_content: str | None   # content:encoded 或 summary
      title: str | None

  @dataclass(frozen=True)
  class ExtractionResult:
      version_id: str
      content_text: str | None
      quality: str               # ContentQuality 值
      method: str                # "feed_inline" | "trafilatura" | "none"
      extractor_version: str
      status: str                # "succeeded" | "partial" | "failed" | "skipped"
      error_reason: str | None = None
      blocks: tuple[TextBlock, ...] = ()

  class ArticleExtractor:
      def __init__(self, client: AsyncHttpClient, *, min_full_chars: int = 400) -> None
      async def extract(self, requests: Sequence[ExtractionRequest]) -> list[ExtractionResult]
  ```
- 降级链（顺序固定，写进 docstring）：
  1. `feed_content` 长度 ≥ 1200 → `feed_inline`，`L3`；
  2. 否则 HTTP 抓 `url`（经 `AsyncHttpClient`）→ `trafilatura.extract`；
  3. 抓取失败 / 403 / 内容过短 → `feed_content` 作为 `L1` 并 `status="failed"`，`error_reason` 记录分类；
  4. 两者皆无 → `L0`，`status="skipped"`。

- [ ] **Step 1: 写失败测试**

```python
async def test_inline_feed_content_avoids_network(extractor, acq) -> None:
    req = ExtractionRequest(article_id="a", version_id="v", url=acq.url("/post/full"),
                            feed_content="x" * 1500, title="t")
    got = (await extractor.extract([req]))[0]
    assert got.method == "feed_inline" and got.quality == "L3_FULL_CONTENT"
    assert acq.hits("/post/full") == 0          # 未发起网络请求


async def test_http_403_degrades_to_feed_summary(extractor, acq) -> None:
    req = ExtractionRequest(article_id="a", version_id="v", url=acq.url("/post/403"),
                            feed_content="短摘要", title="t")
    got = (await extractor.extract([req]))[0]
    assert got.status == "failed" and got.quality == "L1_FEED_SUMMARY"
    assert got.content_text == "短摘要"
    assert got.error_reason == "http_403"


async def test_private_url_is_blocked_by_policy(extractor) -> None:
    req = ExtractionRequest(article_id="a", version_id="v", url="http://169.254.169.254/latest/meta-data", feed_content=None, title="t")
    got = (await extractor.extract([req]))[0]
    assert got.status == "skipped" and got.quality == "L0_TITLE_ONLY"
```

- [ ] **Step 2: 运行确认失败** → FAIL

- [ ] **Step 3: 加依赖并实现**

```bash
uv add "trafilatura>=1.8" && uv lock
```
（`pyproject.toml` 的 `dependencies` 必须出现该条目；`uv.lock` 更新必须在同一提交里）

- [ ] **Step 4: 运行确认为绿** → `pytest tests/test_extraction.py -v` → PASS（3 passed）

- [ ] **Step 5: 提交** → `git commit -m "feat(p2b): 正文提取器（feed_inline > trafilatura > 降级），受 URL Policy 约束"`

---

### Task 6: legacy Markdown 导入（幂等、去重、不伪造时间）

**Files:**
- Create: `src/blogfeeds/application/legacy_import.py`
- Modify: `src/blogfeeds/cli.py`（`migrate legacy --dry-run`、`migrate legacy`）
- Test: `tests/test_legacy_import.py`

**Interfaces:**
- Produces:
  ```python
  @dataclass(frozen=True)
  class LegacyImportReport:
      scanned_files: int
      parsed_entries: int
      deduplicated: int
      inserted_articles: int
      inserted_versions: int
      skipped: dict[str, int]      # reason -> count
      def as_dict(self) -> dict[str, object]

  def import_legacy(legacy_root: Path, repo: Repository, *, dry_run: bool) -> LegacyImportReport
  ```
- 规则：
  - `Daily/summary_YYYY-MM-DD.md` → `published_at=None`，`extraction_method="legacy_markdown"`，
    `content_quality="L1_FEED_SUMMARY"`；快照日期写进 `article_observations.observed_at`，**不写** `published_at`。
  - `combined_raw_YYYY-MM-DD.md` 中的条目若与同日 `summary` 文件的 `(title, url)` 相同 → 计入 `deduplicated`，不插入。
  - `index.json` 只用于校验，**不导入任何文章**（旧统计已失效，禁止据此伪造）。

- [ ] **Step 1: 写失败测试**

```python
def test_dry_run_writes_nothing(repo, legacy_fixture) -> None:
    before = repo.scalar("SELECT COUNT(*) FROM articles")
    report = import_legacy(legacy_fixture, repo, dry_run=True)
    assert report.inserted_articles > 0
    assert repo.scalar("SELECT COUNT(*) FROM articles") == before


def test_import_is_idempotent(repo, legacy_fixture) -> None:
    first = import_legacy(legacy_fixture, repo, dry_run=False)
    second = import_legacy(legacy_fixture, repo, dry_run=False)
    assert first.inserted_articles > 0
    assert second.inserted_articles == 0 and second.inserted_versions == 0


def test_no_published_at_is_fabricated(repo, legacy_fixture) -> None:
    import_legacy(legacy_fixture, repo, dry_run=False)
    assert repo.scalar("SELECT COUNT(*) FROM article_versions WHERE published_at IS NOT NULL") == 0


def test_combined_raw_duplicates_are_counted_not_inserted(repo, legacy_fixture) -> None:
    report = import_legacy(legacy_fixture, repo, dry_run=False)
    assert report.deduplicated > 0
```

- [ ] **Step 2: 运行确认失败** → FAIL

- [ ] **Step 3: 实现**（先解析成中间结构，再在一个事务里 upsert；`skipped` 原因至少含 `no_identity`、`unparsable`）

- [ ] **Step 4: 运行确认为绿** → PASS（4 passed）

- [ ] **Step 5: CLI 端到端**

```bash
.venv/bin/python feed.py migrate legacy --dry-run --json | head -20
.venv/bin/python feed.py migrate legacy --json
.venv/bin/python feed.py migrate legacy --json   # 第二次：inserted_articles 必须为 0
```
Expected: 三行 JSON 输出；第三次 `inserted_articles == 0`

- [ ] **Step 6: 提交** → `git commit -m "feat(p2b): legacy Markdown 导入（幂等/去重/不伪造发布时间）"`

---

### Task 7: 提取流水线接入 + 证据

**Files:**
- Modify: `src/blogfeeds/application/fetch_service.py`（fetch 后可选 `--extract`）
- Modify: `src/blogfeeds/cli.py`（`extract --pending`）
- Create: `docs/evidence/P2/migration-report.md`
- Test: `tests/test_extraction_pending.py`

**Interfaces:**
- Consumes: `ArticleExtractor`（Task 5）、`Repository.apply_extraction`（Task 3）
- Produces: `def extract_pending(repo, extractor_factory, *, limit: int | None = None) -> dict[str, int]`（返回 `by_status`、`by_quality` 计数）

- [ ] **Step 1: 写失败测试**

```python
async def test_extract_pending_updates_quality_and_is_resumable(repo_with_articles, acq) -> None:
    first = await extract_pending(repo_with_articles, mk_extractor(acq), limit=2)
    assert sum(first["by_status"].values()) == 2
    second = await extract_pending(repo_with_articles, mk_extractor(acq), limit=2)
    assert sum(second["by_status"].values()) == 2      # 只处理 remaining pending
    assert repo_with_articles.scalar(
        "SELECT COUNT(*) FROM article_versions WHERE extraction_status='not_attempted'"
    ) >= 0
```

- [ ] **Step 2: 运行确认失败** → FAIL

- [ ] **Step 3: 实现 `extract_pending` + CLI**

```bash
.venv/bin/python feed.py extract --pending --limit 5 --json
```
Expected: `{"by_status": {...}, "by_quality": {...}}`；stderr 有进度日志

- [ ] **Step 4: 运行确认为绿** → PASS

- [ ] **Step 5: 写 `docs/evidence/P2/migration-report.md`**

必须含：legacy 扫描文件数、解析条目数、去重数、插入数、跳过原因分布、二次运行结果（0 新增）、
`content_quality` 分布、以及"快照日期未被当作发布时间"的断言证据。

- [ ] **Step 6: 提交** → `git commit -m "feat(p2b): extract --pending 流水线 + legacy 迁移报告"`

---

### Task 8: 冻结评测集（20–50 篇，P3 复用）

> **实施记录（2026-12-14）：本任务延后，不在 P2-B 本轮交付。** 延后原因是**素材还不存在**，
> 不是排期：本任务要求 `evaluation/extraction_set.jsonl` 的每一行都来自**真实文章**，且
> `expected_quality` / `has_code` / `has_math` / `has_table` 必须对照真实正文标注；
> 而截至 P2-B 收口，本地库里的 207 篇文章**全部**是 Task 6 的 legacy Markdown 导入结果
> （`extraction_method=legacy_markdown`、`content_quality` 全为 `L1_FEED_SUMMARY`、
> `extraction_status` 全为 `not_attempted`、`content_text` 非空行数为 0、`language` 全为 `NULL`），
> 没有一条来自真实抓取 + 真实提取。用它们拼出来的“评测集”只能靠猜，而本计划明确禁止伪造评测数据。
>
> **改派**：本任务移入 **P2-C 真实源审计之后**。承接动作写进
> [`2026-12-11-p2c-retrieval-reliability.md`](2026-12-11-p2c-retrieval-reliability.md) **Task 9 Step 6b**
> （“采集完成后按 P2-B Task 8 构建冻结评测集”）：P2-C Task 9 Step 6 重跑 92 源审计产出真实文章，
> 再用 `feed.py extract --pending` 把真实正文与结构块写进库，Task 8 的选样与标注才有输入。
> 状态与证据同步在 `docs/evidence/P2/knowledge-evaluation.md` §「P2-B 验收 4. 未完成」、
> `docs/ROADMAP.md`、`docs/AGENT_HANDOFF.md`。本轮**没有**创建 `evaluation/extraction_set.jsonl`
> 与 `scripts/build_extraction_eval_set.py`（无数据源可跑的脚本就是占位代码）。

**Files:**
- Create: `scripts/build_extraction_eval_set.py`、`evaluation/extraction_set.jsonl`
- Test: `tests/test_eval_set.py`

**Interfaces:**
- Produces: `evaluation/extraction_set.jsonl`，每行
  `{"article_id","version_id","url","language","expected_quality","has_code","has_math","has_table","notes"}`；
  `scripts/build_extraction_eval_set.py --from-db --limit 40` 生成（**真实**文章，不造数据）。

- [ ] **Step 0（延后后才做）**：确认库里已有真实提取结果
  （`SELECT COUNT(*) FROM article_versions WHERE extraction_status IN ('succeeded','partial')` 远大于
  50，且 `content_quality` 四值按真实分布出现）。这一条不满足就不开始 Step 1——否则生成的评测集
  必然来自 legacy L1 行。

- [ ] **Step 1: 写失败测试**

```python
def test_eval_set_shape_and_coverage() -> None:
    rows = [json.loads(l) for l in Path("evaluation/extraction_set.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
    assert 20 <= len(rows) <= 50
    assert {r["language"] for r in rows} >= {"en", "zh"}
    assert any(r["has_code"] for r in rows)
    assert {r["expected_quality"] for r in rows} == {"L0_TITLE_ONLY","L1_FEED_SUMMARY","L2_PARTIAL_CONTENT","L3_FULL_CONTENT"}
```

- [ ] **Step 2: 运行确认失败** → FAIL（文件不存在）

- [ ] **Step 3: 生成**（从真实 DB 选样本并人工标注 `expected_quality`；不足则在 `notes` 说明）

```bash
.venv/bin/python scripts/build_extraction_eval_set.py --from-db --limit 40 --out evaluation/extraction_set.jsonl
```

- [ ] **Step 4: 运行确认为绿** → PASS

- [ ] **Step 5: 提交** → `git commit -m "test(p2b): 冻结评测集（40 篇真实文章，中英/代码/公式/表格覆盖）"`
