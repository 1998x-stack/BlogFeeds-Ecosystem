# P2-C 检索与可靠性（Job Queue / FTS5 / 备份 / G2）— Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 提供持久任务队列、中英文全文检索、一致性备份与恢复，并以真实基准与故障注入数据填充 Gate G2 证据。

**Architecture:** 全部落在 SQLite：`storage/jobs.py` 实现租约式 at-least-once 队列；`storage/migrations/0005_*.sql` 建 FTS5 双索引与触发器同步；`retrieval/search.py` 做查询路由 + 参数化 FTS + BM25；`storage/backup.py` 用 `VACUUM INTO`；`runtime/worker.py` 驱动任务。

**Tech Stack:** SQLite（FTS5、trigram、`VACUUM INTO`）、Python `sqlite3`、pytest

**Spec:** `docs/superpowers/specs/2026-12-11-p2-p3-design.md`（D-04、D-05、D-06、§8）

## Global Constraints

- 不引入 Redis / Celery / Kafka / 向量数据库。
- 队列语义 **at-least-once**；业务幂等由唯一约束保证（`UNIQUE(job_type, idempotency_key)`）。
- 不使用 `RETURNING`（SQLite <3.35 兼容）；用 `changes()` 判定领取结果。
- FTS5 `bm25()` **越小越相关**，必须 `ORDER BY bm25(...) ASC`。
- 所有 FTS 查询必须参数化；用户输入不得直接拼进 `MATCH`。
- 备份必须 `VACUUM INTO`，禁止 `cp` 主库文件。
- 每次 schema 变更后 `PRAGMA integrity_check == "ok"`、`PRAGMA foreign_key_check == []`。

## Review Focus

- `jobs` 表被两个 worker 同时领同一任务（模拟：并发 `claim()`）——只能有一个 `changes()==1`。
- Worker 崩溃后租约过期，任务被回收；**旧 worker** 的迟到 `mark_succeeded` 必须被拒绝且不改变状态。
- 中文 2 字查询（"智能"）在 trigram 索引下的行为与结果数量；不能抛异常。
- 用户输入含 FTS 特殊字符（`"`, `*`, `(`, `NEAR`, `-`）不得导致 SQL 错误。
- 备份时并发写入：备份出的快照必须 `integrity_check=ok` 且能通过恢复后查询。

---

## 与 P2-B.0 的边界（gotchas G36–G41 的归属）

本计划的强制前驱多了一个阶段：[`2026-12-11-p2b0-critical-hardening.md`](2026-12-11-p2b0-critical-hardening.md)
（P2-B.0，Gate **G2-B0**）。它改动了本计划原先承接的范围，逐条记录以免两处各说各的：

| 条目 | P2-B.0 之后的归属 | 说明 |
|------|-------------------|------|
| **G36**（DNS 校验与实际连接 TOCTOU） | **P2-B.0 Task 2**（不在本计划） | 把校验过的地址钉进连接器（自定义 `AbstractResolver`）+ 逐跳重解析；本计划**不再**承接 |
| **G38**（`Settings.http_proxy` 对采集路径无效） | **决策已在 P2-B.0 Task 2 做出**：入库路径 **DIRECT only**，`http_proxy` 非空即抛 `ProxyNotSupportedError`（退出码 3）；**不**转发给 aiohttp | 原计划 Task 9 之外的“接上代理”方案被否：远端代理自己解析目标，等于把 G36 的修复作废。本计划**不再**实现代理接入 |
| **G37**（重定向后主机并发配额） | **Task 10** | 每跳实际请求主机配额及取消释放 |
| **G39**（超限状态） | **Task 10** | 独立状态、每源受限配置及报告口径 |
| **G40**（取消退出码） | **Task 10** | 明确退出码及兼容契约 |
| **G41**（孤儿 raw 对象无报告） | **本计划 Task 6**（`db check` 的 `raw_orphans` 计数） | 不变 |

另：P2-B.0 的 Task 4 给 `crawl_runs` 加了“陈旧 `running` → `failed` + `failure_categories.abandoned` 证据” 的恢复机制，且**不新增状态值**。因此 Task 6 的 `db check` 若读 `crawl_runs.failure_categories`，**不得**假设每个值都是整数（`abandoned` 是对象）。

另：**P2-B Task 8（冻结评测集）改派到本计划**。P2-B 收口时库里的文章全部来自 legacy Markdown 导入
（无正文、无结构块、无语言标注），而 Task 8 要求真实数据，所以在 P2-B 延后；承接动作是本计划
**Task 9 Step 6b**（先 92 源审计 + `extract --pending` 产出真实正文，再选样标注）。

---

## 执行依赖（独立复审补充）

Task 11 必须先于 Task 4 的索引契约冻结；Task 10 必须先于 Task 9 Step 6 的真实信源审计。Task 9 Step 6b 的冻结样本完成后才执行 Task 7 的最终质量评测。Task 8（Gate G2）最后执行，不得按编号提前验收。

## File Structure

```text
src/blogfeeds/storage/migrations/0003_jobs_and_fts.sql
src/blogfeeds/storage/migrations/0004_content_snapshots.sql
src/blogfeeds/storage/migrations/0005_fts.sql
src/blogfeeds/storage/migrations/down/{0003_jobs_and_fts,0004_content_snapshots,0005_fts}.down.sql   # 回滚脚本（需求 §13）
src/blogfeeds/storage/jobs.py        # JobQueue：enqueue/claim/renew/complete/fail/cancel/recover
src/blogfeeds/storage/backup.py      # create/verify/restore(plan)
src/blogfeeds/storage/raw_retention.py  # raw 保留策略（Task 9）
src/blogfeeds/retrieval/search.py    # SearchQuery/SearchHit/search + route
src/blogfeeds/runtime/worker.py      # Worker 循环 + 优雅退出
src/blogfeeds/application/jobs_service.py  # 任务类型白名单 → handler 注册
src/blogfeeds/cli_jobs.py            # jobs / search / db / backup 子命令
src/blogfeeds/exporters/*.py         # markdown / json / jsonl / opml（含 schema_version）
scripts/benchmark_p2.py              # 1k/10k/100k 基准
scripts/search_eval.py               # Recall@20 评测
```

---

### Task 1: 迁移 0003 —— jobs 表

**Files:**
- Create: `src/blogfeeds/storage/migrations/0003_jobs_and_fts.sql`（本任务只加 jobs，FTS 在 Task 4）
- Test: `tests/test_migration_0003.py`

**Interfaces:**
- Produces 表 `jobs`：`job_id TEXT PK`、`job_type TEXT NOT NULL`、`payload_json TEXT NOT NULL`、
  `idempotency_key TEXT`、`state TEXT NOT NULL`、`priority INTEGER NOT NULL DEFAULT 0`、
  `attempt_count INTEGER NOT NULL DEFAULT 0`、`max_attempts INTEGER NOT NULL DEFAULT 3`、
  `available_at TEXT NOT NULL`、`lease_owner TEXT`、`lease_until TEXT`、`lease_token TEXT`、
  `last_error TEXT`、`progress_json TEXT`、`created_at TEXT NOT NULL`、`updated_at TEXT NOT NULL`、
  `completed_at TEXT`；
  约束 `CHECK(state IN ('PENDING','RUNNING','RETRY_WAIT','SUCCEEDED','FAILED','CANCELLED','DEAD_LETTER'))`、
  `UNIQUE(job_type, idempotency_key)`、索引 `idx_jobs_claim(state, available_at, priority)`。

- [ ] **Step 1: 写失败测试**

```python
def test_jobs_table_shape(db: Database) -> None:
    db.migrate()
    assert db.schema_version() == 3
    cols = {r[1]: r for r in db.conn.execute("PRAGMA table_info(jobs)")}
    assert {"job_id","job_type","payload_json","idempotency_key","state","priority",
            "attempt_count","max_attempts","available_at","lease_owner","lease_until",
            "lease_token","last_error","progress_json","created_at","updated_at","completed_at"} <= set(cols)
    assert db.integrity_check() == "ok"


def test_invalid_state_is_rejected(db: Database) -> None:
    db.migrate()
    with pytest.raises(sqlite3.IntegrityError):
        db.conn.execute("INSERT INTO jobs (job_id, job_type, payload_json, state, available_at, created_at, updated_at) "
                        "VALUES ('j1','FETCH_FEEDS','{}','BOGUS','2026-01-01T00:00:00.000000Z',"
                        "'2026-01-01T00:00:00.000000Z','2026-01-01T00:00:00.000000Z')")
```

- [ ] **Step 2: 运行确认失败** → FAIL `no such table: jobs`

- [ ] **Step 3: 写迁移 SQL**（含 CHECK/UNIQUE/索引；本任务不建 FTS）

- [ ] **Step 4: 运行确认为绿** → PASS

- [ ] **Step 5: 提交** → `git commit -m "feat(p2c): 迁移 0003 jobs 表（状态机约束 + 领取索引）"`

---

### Task 2: `JobQueue`（租约 / 重试 / 回收 / 取消）

**Files:**
- Create: `src/blogfeeds/storage/jobs.py`
- Test: `tests/test_jobs.py`

**Interfaces:**
- Produces:
  ```python
  class JobState(str, Enum): PENDING RUNNING RETRY_WAIT SUCCEEDED FAILED CANCELLED DEAD_LETTER

  @dataclass(frozen=True)
  class Job:
      job_id: str; job_type: str; payload: dict[str, object]; state: JobState
      priority: int; attempt_count: int; max_attempts: int
      available_at: str; lease_owner: str | None; lease_until: str | None
      lease_token: str | None; last_error: str | None
      progress: dict[str, object] | None

  class JobQueue:
      def __init__(self, db: Database, *, now: Callable[[], datetime] | None = None) -> None
      def enqueue(self, job_type: str, payload: Mapping[str, object], *,
                  idempotency_key: str | None = None, priority: int = 0,
                  max_attempts: int = 3, available_at: datetime | None = None) -> Job
      def claim(self, *, owner: str, lease_seconds: int = 60) -> Job | None
      def renew(self, job_id: str, token: str, *, lease_seconds: int = 60) -> bool
      def complete(self, job_id: str, token: str, *, progress: Mapping[str, object] | None = None) -> bool
      def fail(self, job_id: str, token: str, *, error: str, retryable: bool = True) -> bool
      def cancel(self, job_id: str) -> bool
      def recover_expired(self) -> int
      def set_progress(self, job_id: str, token: str, progress: Mapping[str, object]) -> bool
      def get(self, job_id: str) -> Job | None
      def list(self, *, states: Sequence[JobState] | None = None, limit: int = 50) -> list[Job]
      def dead_letters(self, limit: int = 50) -> list[Job]
  ```
- 契约细节（实现必须遵守）：
  - `enqueue` 幂等：同 `(job_type, idempotency_key)` 已存在 → 返回既有 `Job`，不报错。
  - `claim`：单事务；租约内 `lease_token=uuid4().hex`；`attempt_count += 1`；`changes()==0` → `None`。
  - `complete/fail/set_progress/renew`：`WHERE job_id=? AND lease_token=? AND state='RUNNING'`；
    `changes()==0` → 返回 `False`（stale worker 写入被拒）。
  - `fail(retryable=True)` 且 `attempt_count < max_attempts` → `RETRY_WAIT` + `available_at = now + backoff`；
    否则 → `DEAD_LETTER`。
  - `cancel` 只对 `PENDING|RETRY_WAIT` 生效（`RUNNING` 需 worker 协作，返回 `False` 并由 worker 观察取消标记）。

- [ ] **Step 1: 写失败测试**

```python
def test_only_one_concurrent_claim_wins(queue: JobQueue) -> None:
    queue.enqueue("FETCH_FEEDS", {"limit": 1}, idempotency_key="k1")
    a = queue.claim(owner="w1")
    b = queue.claim(owner="w2")
    assert a is not None and b is None


def test_stale_worker_cannot_complete(queue: JobQueue, clock: FakeClock) -> None:
    job = queue.enqueue("FETCH_FEEDS", {})
    claimed = queue.claim(owner="w1", lease_seconds=10)
    assert claimed is not None
    clock.advance(seconds=11)
    assert queue.recover_expired() == 1
    assert queue.complete(job.job_id, claimed.lease_token) is False
    assert queue.get(job.job_id).state is JobState.PENDING


def test_retry_then_dead_letter(queue: JobQueue) -> None:
    job = queue.enqueue("ANALYZE_ARTICLE", {"id": "a"}, max_attempts=2)
    for _ in range(2):
        claimed = queue.claim(owner="w")
        assert claimed is not None
        assert queue.fail(job.job_id, claimed.lease_token, error="boom", retryable=True) is True
    assert queue.get(job.job_id).state is JobState.DEAD_LETTER


def test_enqueue_is_idempotent(queue: JobQueue) -> None:
    a = queue.enqueue("FETCH_FEEDS", {"x": 1}, idempotency_key="same")
    b = queue.enqueue("FETCH_FEEDS", {"x": 2}, idempotency_key="same")
    assert a.job_id == b.job_id == queue.enqueue("FETCH_FEEDS", {}, idempotency_key="same").job_id
    assert queue.list() and len(queue.list()) == 1
```

- [ ] **Step 2: 运行确认失败** → FAIL `ImportError`

- [ ] **Step 3: 实现**（`FakeClock` 由测试注入 `now`）

- [ ] **Step 4: 运行确认为绿** → `pytest tests/test_jobs.py -v` → PASS（4 passed）

- [ ] **Step 5: 崩溃恢复集成测试**

```python
def test_worker_crash_recovery_end_to_end(db, queue) -> None:
    """模拟 worker 进程被杀：租约过期 → 另一 worker 接手 → 任务成功。"""
    job = queue.enqueue("FETCH_FEEDS", {}, max_attempts=3)
    first = queue.claim(owner="w1", lease_seconds=5)
    queue.recover_expired()          # 时间已推进（由 clock 控制）
    second = queue.claim(owner="w2")
    assert second is not None and second.job_id == job.job_id
    assert queue.complete(job.job_id, second.lease_token) is True
    assert queue.get(job.job_id).state is JobState.SUCCEEDED
```

- [ ] **Step 6: 提交** → `git commit -m "feat(p2c): 租约式 SQLite 任务队列（at-least-once、stale 写入拒绝、DLQ）"`

---

### Task 3: Worker 与任务类型白名单

**Files:**
- Create: `src/blogfeeds/runtime/worker.py`、`src/blogfeeds/application/jobs_service.py`
- Test: `tests/test_worker.py`

**Interfaces:**
- Produces:
  ```python
  JobHandler = Callable[[Job, ProgressReporter], None]

  class ProgressReporter(Protocol):
      def stage(self, name: str) -> None: ...
      def advance(self, current: int, total: int | None, item: str | None = None) -> None: ...

  JOB_TYPES: frozenset[str]   # FETCH_FEEDS EXTRACT_ARTICLE INDEX_ARTICLE TRIAGE_ARTICLE
                              # ANALYZE_ARTICLE SYNTHESIZE_BRIEF VERIFY_EVIDENCE EXPORT_BRIEF
                              # TEST_SOURCE
  class Worker:
      def __init__(self, queue: JobQueue, handlers: Mapping[str, JobHandler], *,
                   owner: str, lease_seconds: int = 60, poll_interval: float = 1.0) -> None
      def run_once(self) -> bool          # 领到并处理一个任务返回 True
      def run_until_idle(self, *, max_jobs: int | None = None) -> int
      def request_stop(self, *, timeout: float = 30.0) -> None   # 优雅退出：不再领取新任务
  ```
- `JOB_TYPES` 是**唯一权威白名单**（9 个），P3-C 的 `POST /api/v1/jobs` 直接 `from
  blogfeeds.application.jobs_service import JOB_TYPES`，不得再抄第二份。`TEST_SOURCE` 在本任务
  必须**有 handler**（需求 §34 的 `POST /sources/{id}/test` 入队的就是它）：探针式抓一次 Feed URL，
  只把状态/耗时/HTTP 码写进 `progress_json`，不写文章、不改 `source_state`。
  若只把 `TEST_SOURCE` 放进 API 白名单而没有 handler，任务会立刻落 `DEAD_LETTER`——那是死信，不是“测试”。
- 约束：`JOB_TYPES` 之外的任务类型 → `DEAD_LETTER` + `last_error="unknown_job_type"`；
  客户端**不能**提交任意 handler 名（API 层只接受同一个常量，见 P3-C）。

- [ ] **Step 1: 写失败测试**

```python
def test_unknown_job_type_goes_to_dead_letter(queue) -> None:
    job = queue.enqueue("DROP_TABLES", {})
    worker = Worker(queue, handlers={}, owner="w")
    worker.run_once()
    assert queue.get(job.job_id).state is JobState.DEAD_LETTER
    assert "unknown_job_type" in (queue.get(job.job_id).last_error or "")


def test_progress_is_persisted_from_real_work(queue) -> None:
    job = queue.enqueue("FETCH_FEEDS", {"sources": 3})
    seen = []
    def handler(j, progress):
        progress.stage("fetching")
        for i in range(1, 4):
            progress.advance(i, 3, f"source-{i}")
            seen.append(queue.get(j.job_id).progress)
    Worker(queue, {"FETCH_FEEDS": handler}, owner="w").run_once()
    assert seen[-1] == {"stage": "fetching", "completed": 3, "total": 3, "item": "source-3"}
    assert queue.get(job.job_id).state is JobState.SUCCEEDED


def test_source_probe_job_reports_without_writing_articles(queue, handlers) -> None:
    """`TEST_SOURCE` 是白名单里的真任务：探一把并写进度，不新建文章。"""
    job = queue.enqueue("TEST_SOURCE", {"source_id": "simonwillison-net"})
    before = queue.db.scalar("SELECT COUNT(*) FROM articles")
    Worker(queue, handlers, owner="w").run_once()
    assert queue.get(job.job_id).state is JobState.SUCCEEDED
    assert queue.db.scalar("SELECT COUNT(*) FROM articles") == before
    assert queue.get(job.job_id).progress["stage"] == "probe"


def test_handler_exception_marks_retry_wait(queue) -> None:
    job = queue.enqueue("FETCH_FEEDS", {}, max_attempts=3)
    def boom(j, p): raise RuntimeError("network down")
    Worker(queue, {"FETCH_FEEDS": boom}, owner="w").run_once()
    assert queue.get(job.job_id).state is JobState.RETRY_WAIT
```

- [ ] **Step 2: 运行确认失败** → FAIL

- [ ] **Step 3: 实现**

- [ ] **Step 4: 运行确认为绿** → PASS

- [ ] **Step 5: 提交** → `git commit -m "feat(p2c): worker（真实进度持久化、白名单、优雅退出）"`

---

### Task 4: FTS5 双索引 + 查询路由 + 高亮

**Files:**
- Create: `src/blogfeeds/storage/migrations/0005_fts.sql`
- Create: `src/blogfeeds/retrieval/search.py`
- Test: `tests/test_search.py`

**Interfaces:**
- Produces:
  ```python
  @dataclass(frozen=True)
  class SearchQuery:
      text: str
      source_ids: tuple[str, ...] = ()
      date_from: str | None = None      # ISO date
      date_to: str | None = None
      language: str | None = None
      min_quality: str | None = None
      limit: int = 20
      offset: int = 0

  @dataclass(frozen=True)
  class SearchHit:
      article_id: str; version_id: str; snapshot_id: str; title: str; source_name: str
      published_at: str | None; language: str | None
      content_quality: str; score: float; snippet: str
      highlights: tuple[str, ...]   # 在 title/snippet 中真实出现的检索词（去重保序）

  def build_match_query(text: str) -> tuple[str, str]      # (fts_query, table)  table ∈ {"article_fts","article_fts_trigram"}
  def search(db: Database, query: SearchQuery) -> tuple[list[SearchHit], int]   # (hits, total)
  ```
- `highlights` 的用途与契约：从 query 的检索词中取出**实际命中**的词（大小写不敏感，去重保序），
  供 UI 用 `<mark>` 渲染；**不得**返回 HTML 片段（CLI 输出纯文本，API 序列化为 `list[str]`）。
  本字段是 P3-D 搜索页 E2E/单测的依据（P3-D API 的 `/api/v1/search` 直接透传），
  **不要**在 P3-D 里另造一套客户端高亮规则。
- 路由规则（写进 docstring）：
  - 含 CJK 且去空白长度 ≥ 3 → `article_fts_trigram`，查询串用双引号短语（trigram 需 ≥3 字符）；
  - 纯 ASCII → `article_fts`（按空白切词，每个词加前缀 `*`）；
  - CJK 且长度 ≤ 2 → `article_fts_trigram`（`LIKE` 兜底：`WHERE content_text LIKE '%智能%'`，
    因为 trigram 无法匹配 <3 字符）。
- 特殊字符清洗：`"` 转义成 `""`，去掉 `(`,`)`,`*`（ASCII 分支除外前缀），`NEAR`/`OR`/`AND`/`NOT` 作为普通词处理。
- `ORDER BY bm25(...) ASC`；`score = -bm25(...)`（对外为正数，越大越相关）。
- 索引同步：文章当前 snapshot 投影变更时事务内更新 FTS；title/summary/author/source 与该版本对应。保留历史快照但不默认索引旧正文。选择独立 FTS 表，明确 INSERT/DELETE，验证当前投影与索引一致。

- [ ] **Step 1: 写失败测试**

```python
@pytest.mark.parametrize("query", ['"unclosed', "C++", "NEAR(a b)", "a*b", "(x)", "ai OR sqlite"])
def test_special_characters_do_not_raise(db_with_articles, query) -> None:
    hits, total = search(db_with_articles, SearchQuery(text=query))
    assert total >= 0


def test_bm25_direction_best_first(db_with_articles) -> None:
    hits, _ = search(db_with_articles, SearchQuery(text="SQLite"))
    assert hits[0].score >= hits[-1].score
    assert "sqlite" in hits[0].title.lower() or "sqlite" in hits[0].snippet.lower()


def test_highlights_are_real_terms_without_html(db_with_articles) -> None:
    hits, _ = search(db_with_articles, SearchQuery(text="SQLite"))
    assert "SQLite" in hits[0].highlights or "sqlite" in hits[0].highlights
    assert all("<" not in term for term in hits[0].highlights)   # 不返回 HTML


@pytest.mark.parametrize("term", ["人工智能", "智能体", "数据库", "AI", "C++", "SQLite", "LLM", "Agent Runtime"])
def test_cjk_and_technical_terms_are_findable(db_with_articles, term) -> None:
    hits, total = search(db_with_articles, SearchQuery(text=term))
    assert total >= 1, term


def test_two_char_chinese_query_uses_like_fallback(db_with_articles) -> None:
    fts_query, table = build_match_query("智能")
    assert table == "article_fts_trigram"
    assert fts_query == ""      # LIKE 兜底，无 MATCH 串
```

- [ ] **Step 2: 运行确认失败** → FAIL

- [ ] **Step 3: 实现迁移 + `search`**

> 实现提示：trigram 表使用 `tokenize='trigram'`；独立表 + 明确 INSERT/DELETE，与当前 snapshot 投影同事务。短 CJK 查询参数化 LIKE 兜底，限制扫描预算，区分排序策略，不伪造 BM25。

- [ ] **Step 4: 运行确认为绿** → `pytest tests/test_search.py -v` → PASS

- [ ] **Step 5: CLI**

```bash
.venv/bin/python feed.py search "AI Agent" --json
.venv/bin/python feed.py search "游戏引擎" --json
```
Expected: `{"total": N, "hits": [...]}`，命中含 `snippet`（高亮用 `<mark>` 由前端渲染，**CLI 输出纯文本**）

- [ ] **Step 6: 提交** → `git commit -m "feat(p2c): FTS5 双索引（unicode61 + trigram）+ 查询路由 + BM25 正确方向"`

---

### Task 5: 备份 / 校验 / 恢复

**Files:**
- Create: `src/blogfeeds/storage/backup.py`
- Create: `src/blogfeeds/storage/migrations/down/0003_jobs_and_fts.down.sql`、`.../0004_content_snapshots.down.sql`、`.../0005_fts.down.sql`
- Modify: `src/blogfeeds/cli.py`、`src/blogfeeds/cli_jobs.py`（`db upgrade` / `db downgrade`）
- Test: `tests/test_backup.py`、`tests/test_db_upgrade.py`

**Interfaces:**
- Produces:
  ```python
  @dataclass(frozen=True)
  class BackupManifest:
      schema_version: int; created_at: str; tool_version: str
      db_sha256: str; raw_objects: dict[str, str]   # relpath -> sha256
      counts: dict[str, int]

  def create_backup(db: Database, raw_root: Path, dest: Path) -> BackupManifest
  def verify_backup(dest: Path) -> tuple[bool, list[str]]     # (ok, problems)
  def plan_restore(dest: Path, db_path: Path, raw_root: Path) -> dict[str, object]
  def apply_restore(dest: Path, db_path: Path, raw_root: Path) -> None
  ```
- 约束：`create_backup` 内部 `VACUUM INTO`；`verify_backup` 重算全部哈希 + `integrity_check` +
  `foreign_key_check` + 计数比对；`apply_restore` 先把现有库改名为 `*.pre-restore-<ts>`，
  **不删除**旧 raw（合并式恢复）。
- **需求 §13 覆盖补充（review 2026-12-14）——“升级前建立可恢复备份” + “迁移回滚”在这里落地**：
  - `blogfeeds db upgrade`：有 pending 迁移时**先** `create_backup` 到 `data/backups/upgrade-<ts>/`，
    备份 `verify_backup` 不过则**不升级**（退出码 3）；升级失败保留备份路径并打到 stderr。
  - `blogfeeds db downgrade --to N`：按 `migrations/down/NNNN_*.down.sql` **逆序**应用，同样先备份；
    无 down 脚本的版本必须显式报错（`no_down_script`），**不**静默跳过。
  - 先核查 0002 down 脚本是否真实存在（不可仅据 P2-B 计划宣称交付），缺失需补齐；本任务验证 0003/0004/0005 的 down 与备份恢复。

- [ ] **Step 1: 写失败测试**

```python
def test_backup_is_consistent_snapshot_with_concurrent_writes(db, raw_root, tmp_path) -> None:
    manifest = create_backup(db, raw_root, tmp_path / "b1")
    ok, problems = verify_backup(tmp_path / "b1")
    assert ok, problems
    assert manifest.counts["articles"] > 0


def test_corrupted_backup_is_detected(db, raw_root, tmp_path) -> None:
    create_backup(db, raw_root, tmp_path / "b1")
    (tmp_path / "b1/blogfeeds.db").write_bytes(b"garbage")
    ok, problems = verify_backup(tmp_path / "b1")
    assert not ok and any("sha256" in p for p in problems)


def test_restore_dry_run_does_not_touch_database(db, raw_root, tmp_path) -> None:
    create_backup(db, raw_root, tmp_path / "b1")
    before = db.path.read_bytes()
    plan_restore(tmp_path / "b1", db.path, raw_root)
    assert db.path.read_bytes() == before


def test_upgrade_backs_up_before_applying_pending_migrations(tmp_data_dir) -> None:
    """`db upgrade` 遇到 pending 迁移必须先落一份可校验的备份。"""
    r = subprocess.run([sys.executable, "feed.py", "db", "upgrade", "--json"],
                       capture_output=True, text=True)
    payload = json.loads(r.stdout)
    assert r.returncode == 0
    assert payload["backup"]["verified"] is True and Path(payload["backup"]["path"]).is_dir()


def test_downgrade_without_down_script_is_an_error(tmp_data_dir) -> None:
    r = subprocess.run([sys.executable, "feed.py", "db", "downgrade", "--to", "0"],
                       capture_output=True, text=True)
    assert r.returncode == 3
    assert "no_down_script" in (r.stdout + r.stderr)
```

- [ ] **Step 2: 运行确认失败** → FAIL

- [ ] **Step 3: 实现**

- [ ] **Step 4: 运行确认为绿** → PASS

- [ ] **Step 5: 端到端恢复验证**

```bash
.venv/bin/python feed.py backup create --json
.venv/bin/python feed.py backup verify --json
.venv/bin/python feed.py backup restore --dry-run --json
```
Expected: 三者均 exit 0；`verify` 输出 `{"ok": true, "problems": []}`

- [ ] **Step 6: 提交** → `git commit -m "feat(p2c): 一致性备份（VACUUM INTO）+ 校验 + 可 dry-run 恢复 + db upgrade/downgrade（升级前备份）"`

---

### Task 6: 导出格式 + P2 CLI 补齐（`db check` / `articles show|versions` / `jobs`）

**Files:**
- Create: `src/blogfeeds/exporters/{__init__,json_export,opml}.py`、`src/blogfeeds/cli_jobs.py`
- Modify: `src/blogfeeds/cli.py`、`src/blogfeeds/exporters/markdown.py`
- Test: `tests/test_export_formats.py`、`tests/test_cli_p2.py`

**Interfaces:**
- Produces CLI：
  ```bash
  blogfeeds export --format markdown|json|jsonl|opml [--out PATH] [--article ID ...]
  blogfeeds db check --json              # integrity_check + foreign_key_check + 计数
  blogfeeds articles show ARTICLE_ID --json
  blogfeeds articles versions ARTICLE_ID --json
  blogfeeds jobs list --json [--state S]
  blogfeeds jobs retry JOB_ID
  blogfeeds jobs cancel JOB_ID
  ```
- 导出契约（所有格式共有）：`schema_version`、`article_id`、`version_id`、UTF-8、UTC ISO-8601、
  原始来源 URL、`content_quality`、`extraction_method`、可追溯元数据。
  `jsonl` 每行一个 JSON 对象；`opml` 导出信源（`<outline xmlUrl=...>`），**不导出文章正文**。
- `db check --json` 输出：`{"schema_version": n, "integrity": "ok", "foreign_keys": [], "counts": {...}, "ok": true}`。

- [ ] **Step 1: 写失败测试**

```python
def test_jsonl_export_is_one_object_per_line(tmp_db_with_articles, tmp_path) -> None:
    out = tmp_path / "export.jsonl"
    export_dataset(tmp_db_with_articles, out, fmt="jsonl")
    lines = [json.loads(l) for l in out.read_text(encoding="utf-8").splitlines() if l.strip()]
    assert lines and all({"schema_version", "article_id", "version_id", "content_quality"} <= set(o) for o in lines)


def test_opml_export_contains_all_sources_and_no_content(tmp_db_with_articles, tmp_path) -> None:
    out = tmp_path / "sources.opml"
    export_opml_all(tmp_db_with_articles, out)
    text = out.read_text(encoding="utf-8")
    assert text.count("<outline") == 92
    assert "content_text" not in text


def test_db_check_reports_integrity(tmp_data_dir) -> None:
    r = subprocess.run([sys.executable, "feed.py", "db", "check", "--json"], capture_output=True, text=True)
    payload = json.loads(r.stdout)
    assert payload["integrity"] == "ok" and payload["foreign_keys"] == [] and payload["ok"] is True


def test_unimplemented_command_is_not_faked(tmp_data_dir) -> None:
    """未实现的功能必须报错而不是返回成功。"""
    r = subprocess.run([sys.executable, "feed.py", "jobs", "pause", "x"], capture_output=True, text=True)
    assert r.returncode == 2
```

- [ ] **Step 2: 运行确认失败** → FAIL

- [ ] **Step 3: 实现**（导出写文件用原子写；`--out` 缺省为 stdout 仅限 `json`/`jsonl`）

- [ ] **Step 4: 运行确认为绿** → `pytest tests/test_export_formats.py tests/test_cli_p2.py -v` → PASS

- [ ] **Step 5: 提交** → `git commit -m "feat(p2c): 导出四格式（含 schema_version）+ db check/articles/jobs CLI"`

---

### Task 7: 基准与检索评测

**Files:**
- Create: `scripts/benchmark_p2.py`、`scripts/search_eval.py`
- Create: `docs/evidence/P2/benchmark.md`、`docs/evidence/P2/evaluation.md`
- Test: 无新增单测（脚本产出证据）

**Interfaces:**
- Consumes: `Repository`、`search`、`create_backup`
- Produces: `docs/evidence/P2/benchmark.json`（1k/10k/100k × 指标）、`docs/evidence/P2/search-eval.json`

- [ ] **Step 1: 实现基准脚本**

必须测量并记录：`ingestion_throughput`（articles/s）、`duplicate_ingestion_throughput`、
`index_build_seconds`、`search_p50/p95/p99_ms`、`db_size_bytes`、`peak_rss_mb`、
`backup_seconds`、`recovery_seconds`。数据集用**合成但确定**的内容（固定 seed），
在报告中**明确标注 "synthetic dataset"**。

- [ ] **Step 2: 运行基准**

```bash
.venv/bin/python scripts/benchmark_p2.py --sizes 1000,10000 --out docs/evidence/P2/benchmark.json
.venv/bin/python scripts/benchmark_p2.py --sizes 100000 --out docs/evidence/P2/benchmark-100k.json
```
Expected: 生成 JSON；10 万规模 `search_p95_ms` 被测出（是否 ≤300ms **如实记录**）

- [ ] **Step 3: 检索评测（Recall@20）**

冻结检索集：20 个查询（中英各半，含 `C++`、`SQLite`、`Agent Runtime`、`人工智能`、`游戏引擎`），
每个查询由人工标注"应命中的 article_id 集合"（写入 `evaluation/search_queries.json`）。
`scripts/search_eval.py` 计算 Recall@20。

```bash
.venv/bin/python scripts/search_eval.py --queries evaluation/search_queries.json --out docs/evidence/P2/search-eval.json
```
Expected: 输出每个查询的 recall 与总体均值（目标 ≥85%，未达标**如实记录偏差**）

- [ ] **Step 4: 提交**

```bash
git add scripts/benchmark_p2.py scripts/search_eval.py evaluation/search_queries.json docs/evidence/P2
git commit -m "test(p2c): P2 基准（1k/10k/100k）与检索 Recall@20 评测"
```

---

### Task 8: Gate G2 报告

**Files:**
- Create: `docs/evidence/P2/gate-g2-report.md`
- Modify: `docs/AGENT_HANDOFF.md`、`docs/gotchas.md`、`docs/ROADMAP.md`、`docs/DATA_MODEL.md`

- [ ] **Step 1: 逐条核对 G2 的 16 项**（见 Spec §6 / 需求 §20），每项写：`条件 | 状态 | 证据命令 | 实际输出摘要`

- [ ] **Step 2: 全量门禁**

```bash
.venv/bin/ruff check . && .venv/bin/ruff format --check . && .venv/bin/mypy
.venv/bin/python -m pytest -q
.venv/bin/python scripts/reproduce_p0.py
.venv/bin/python scripts/mutation_check.py
gitleaks dir . --config .gitleaks.toml --redact --exit-code 1
.venv/bin/python feed.py db check --json
```
Expected: 全部 exit 0

- [ ] **Step 3: 判定**

只有原 16 项全部满足，且 Task10/11 的真实回归、不可变快照/证据回溯、短词检索与迁移/恢复契约均通过，才写 `G2 PASS`；任何一项 NOT_RUN 或失败 → `G2 NOT COMPLETE`，
并列出阻塞项。**不得**为了让流程继续而降低判据。

- [ ] **Step 4: 更新 gotchas**（新增条目必须含 Problem / Symptom / Reproduction / Root cause / Fix / Regression test / Actual result / Remaining risk）

- [ ] **Step 5: 提交**

```bash
git add -A docs
git commit -m "docs(p2c): Gate G2 报告与文档同步"
```

---

### Task 9: 采集可靠性四项（熔断 / `connect_timeout_seconds` / `Retry-After` HTTP-date / raw 保留策略）

> **需求覆盖补充（review 2026-12-14）**：`docs/AGENT_HANDOFF.md` §7 把下面四项判给 P2，
> 但此前 7 份计划**没有一份**提到它们（`docs/phases/P1.md` §7 的 R4/R5/R7/R8 同源）。
> 本节把归属落到可执行任务：`docs/AGENT_HANDOFF.md` §7 的“归属”列指向本任务，两边不得再各说各的。
> 四项都是 P1 留下的**已知限制**，不是新功能；每项都要有失败测试。

**Files:**
- Modify: `src/blogfeeds/acquisition/retry.py`（HTTP-date 形式 `Retry-After`）
- Modify: `src/blogfeeds/acquisition/async_http.py`（`_parse_retry_after` 接受 HTTP-date；连接超时与总超时分开）
- Modify: `src/blogfeeds/acquisition/service.py`（熔断判定；把 `connect_timeout_seconds` 传给客户端）
- Modify: `src/blogfeeds/acquisition/state.py`、`src/blogfeeds/storage/sqlite_state.py`（只读现有 `consecutive_failures` / `last_checked_at`）
- Modify: `config/acquisition.yaml`（`breaker_failure_threshold`、`breaker_cooldown_seconds`、`raw_retention_days`）
- Create: `src/blogfeeds/storage/raw_retention.py`（`plan_gc` / `apply_gc`）
- Modify: `src/blogfeeds/cli.py`、`src/blogfeeds/cli_fetch.py`（`raw gc --dry-run|--apply`）
- Test: `tests/test_retry_and_normalize.py`（HTTP-date）、`tests/test_acquisition.py`（熔断、连接超时）、
  `tests/test_raw_retention.py`

**Interfaces:**
- Produces:
  ```python
  def _parse_retry_after(value: str | None) -> float | None   # 秒数 或 HTTP-date（RFC 7231），过去时间 → 0
  class CircuitBreaker:
      """连续失败到阈值 → OPEN，cooldown 内跳过该源；成功后归零回 CLOSED。"""
      def should_skip(self, state: SourceState, *, now: datetime) -> bool: ...
  def plan_gc(raw_root: Path, *, keep_days: int, referenced: set[str], now: datetime) -> list[Path]
  def apply_gc(paths: Sequence[Path], *, raw_root: Path) -> int   # 只删 plan 给出的文件，返回删除数
  ```
- 熔断边界：**只跳过**开局就失败的源，不跳过用户显式 `--source`/`--limit` 指定的源（人工点名即视为 override）；
  跳过的源在报告里计一个新字段 `AcquisitionReport.skipped_open_circuit`，**不得**算作成功或失败。
  熔断状态**不新增表也不新增列**：复用 P1 已有的 `source_state.consecutive_failures` +
  `source_state.last_checked_at`（`--retry-failed` 也依赖前者）。
  判据：`consecutive_failures >= breaker_failure_threshold` 且 `now - last_checked_at < breaker_cooldown_seconds`
  → 本轮跳过；一旦开跑并成功，P1 既有语义就把 `consecutive_failures` 归零。
  本 Task9 不新增迁移编号；Task1/11/4 分别占0003/0004/0005，P3-B 从0006开始，见 DATA_MODEL §8。
- `connect_timeout_seconds`：`aiohttp.ClientTimeout(total=request_timeout, connect=connect_timeout)`，
  两者不再共用一个值；`tests/test_acquisition.py` 用"连接不响应 + 小 connect 超时"锁定。
- raw 保留策略：内容寻址目录只允许删**没有任何 `raw_objects` 行引用**且超过 `raw_retention_days`
  的对象；默认 `--dry-run`，`--apply` 才删；被引用对象永不删除（`ON DELETE SET NULL` 之后仍有行）。

- [ ] **Step 1: 写失败测试**

```python
def test_retry_after_http_date_is_parsed() -> None:
    now = datetime(2026, 12, 14, 12, 0, 0, tzinfo=timezone.utc)
    header = "Wed, 21 Oct 2026 07:28:00 GMT"
    assert _parse_retry_after(header, now=now) == 0.0        # 过去 → 立即重试
    assert _parse_retry_after("120") == 120.0


def test_open_breaker_skips_source_without_counting_it_as_failure() -> None:
    report = run_with_breaker(consecutive_failures=5, threshold=3)
    assert report.skipped_open_circuit == 1
    assert report.failed_sources == 0


def test_raw_gc_never_deletes_referenced_objects(tmp_path: Path) -> None:
    referenced, orphan = seed_raw_objects(tmp_path)
    plan = plan_gc(tmp_path / "raw", keep_days=0, referenced={referenced}, now=datetime.now(timezone.utc))
    assert plan == [tmp_path / "raw" / orphan[:2] / (orphan + ".xml")]
```

- [ ] **Step 2: 运行确认失败** → FAIL
- [ ] **Step 3: 实现四项**（每项单独一个 commit，便于回滚）
- [ ] **Step 4: 运行确认为绿** → `pytest tests/test_retry_and_normalize.py tests/test_acquisition.py tests/test_raw_retention.py -q`
- [ ] **Step 5: 实测证据** → `bash scripts/verify_p1.sh` 的 `[OK]/[FAIL]` 尾行 +
  `live_audit.py --limit 20` 的前后对比，写进 `docs/evidence/P2/` 并在 `docs/gotchas.md` 追加条目
- [ ] **Step 6: 修复后重跑 92 源审计，更新 `live-source-audit.json` 与本文引用到的文章数**
  现有证据是**截断口径**：`docs/evidence/live-source-audit.md` 顶部警示记明，那次运行早于 P1 缺陷 I2
  的修复（`max_entries_per_feed` 之前复用展示用的 `max_entries_per_summary=10`），76 个成功源里
  70 个恰好 10 条，`new_articles = 741` **只是下限**。重跑：
  `python3 scripts/live_audit.py --json-out docs/evidence/live-source-audit.json`（**需公网**；
  会覆盖现有 JSON — 先确认失败分布变化已如实记下来，这是有意覆盖，不是抹证据）。
  然后同步新的 `new_articles` 到 `docs/evidence/live-source-audit.md` 的汇总表与顶部警示
  （把警示改写为“已按修复后口径重跑于 <时间>/<commit>”，**不要直接删掉**）、
  `docs/adr/ADR-003-sqlite-persistence.md` 的验证段。
  口径变化就如实写：文章数会变大；失败分布可能变好也可能不变，**不承诺变好**（`live_audit.py`
  仍受本机 DIRECT 网络限制）。`docs/pr/`、`docs/phases/` 是冻结历史，**不追改**：
  `docs/pr/PR-D.md`、`docs/phases/P1.md` 里的 741 保持原样，以证据文件为准。
- [ ] **Step 6b: 采集完成后按 P2-B Task 8 构建冻结评测集**（这是 P2-B Task 8 的**承接步骤**，不是新增功能）
  Step 6 的重跑产出真实文章后，继续：（1）`python3 feed.py extract --pending --json`（**需公网**，
  按 `--limit` 分批）把真实正文与结构块写进库；（2）按 P2-B Task 8 实现
  `scripts/build_extraction_eval_set.py --from-db --limit 40`，从**真实**库里选 20–50 篇并人工标注
  `expected_quality` / `has_code` / `has_math` / `has_table`，输出 `evaluation/extraction_set.jsonl`；
  （3）跑 `tests/test_eval_set.py` 确认中英覆盖与四值齐全。
  **禁止**用 legacy 导入行（`extraction_method=legacy_markdown`、`content_quality=L1_FEED_SUMMARY`）
  或任何手写样本充数：P2-B 把它延后的全部原因就是“评测数据不许伪造”，到这里就必须是真数据。
  顺带在 `docs/evidence/P2/knowledge-evaluation.md` §「P2-B 验收 4. 未完成」把它改判为已完成，
  并同步 `docs/ROADMAP.md` / `docs/AGENT_HANDOFF.md` 的“Task 8 未完成”行。
- [ ] **Step 7: 更新 `docs/AGENT_HANDOFF.md` §7 的“归属”列**（改成指向本任务）。
  `docs/phases/P1.md` §7 是**冻结历史**，不追改：它的 R4/R5/R7/R8 写的是“归属 P2”，由本任务承接。
- [ ] **Step 8: 提交** → `git commit -m "feat(p2c): 采集可靠性四项（熔断/连接超时/Retry-After HTTP-date/raw 保留）"`


### Task 10: 采集可靠性缺口 G37 / G39 / G40

- [ ] G37：全局并发预算保持有界，每次 HTTP 请求（含重定向）按实际目标 hostname 获取并释放主机配额；不得同时持有两跳的主机配额。使用多个初始主机重定向至同一 fixture 的测试，实测峰值不超上限，并验证取消释放。
- [ ] G39：独立 RESPONSE_TOO_LARGE 状态（保持 SUCCESS_STATUSES 不变）；全局硬上限内允许每源配置；同步 JSON、健康度与文档，超限不冒充 SSRF 拒绝。验证压缩后超限、调高合法上限可成功。
- [ ] G40：先明确取消退出码与既有脚本兼容策略；整轮取消、部分成功后取消、真实失败分别做 CLI 子进程测试，不静默改变已有契约。
- [ ] 更新 gotchas、HANDOFF、采集规格和回归报告；真实源审计前完成。

### Task 11: 不可变正文快照与证据契约（G46 / G47）

当前 article_versions.content_text 可同级覆盖，extraction_attempts 只有正文 hash 且 raw_sha256 恒为 NULL；TextBlock 未持久化。Feed 指纹不代表网页正文 hash。必须在 G2 和 P3 之前修复，不能仅凭 version_id 引用可变正文。

- [ ] 先更新 DATA_MODEL、P2/P3 spec、尚未应用的迁移编号及下游接口；不改已应用 0001/0002。选最小独立、不可变的正文快照 ID，保留 Feed version_id 及当前正文投影，记录 normalized text hash、结构块及统一 Unicode offset、原始对象引用或明确缺失、提取器版本和来源。
- [ ] 迁移仅回填仍可访问的正文；已被覆盖的旧正文不伪造、不声称可恢复。原始网页需按内容许可和保留策略存储；不存在时标记不可验证。
- [ ] 修正质量判定：区分 Feed 正文与 summary，不能用摘要 HTML 字符数 >=1200 自动认定全文；长摘要、纯标签、付费墙/截断页面使用保守等级，真实样本人工评测。若现有 feed parser 丢失内容来源，向上游补充契约。
- [ ] 测试 A→B→A 正文变化、同等级重提取、相同内容复用、失败不降级、旧快照可按原 offset/hash 复核、备份恢复与 FTS 当前投影一致；下游 P3 证据绑定快照 ID 而非可变版本投影。
- [ ] 完成必要迁移、冻结真实评测集和验收证据。不得将这一计划描述为已经实现。

## 2026-12-15 迁移及顺序补充（现行权威）

Task1 建0003 jobs；Task11 建0004_content_snapshots.sql 与回滚/备份测试，完成证据快照与保守质量判定；Task2/3/4（0005_fts.sql）随后，FTS 当前投影来自 snapshot。Task5 回滚与恢复覆盖0003/0004/0005，Task6 检查历史证据 FK/hash。Task10 在 Task9 Step6 前；Task9 Step6/6b 在 Task7 前；Task8 G2 最后。0001/0002 不改。Task4 的1–2字符查询不可走 trigram MATCH，unicode61 或参数化有界子串兜底，测试短中文、AI、C++ 及查询预算。业务写入与 job 完成状态同租约校验事务。此补充优先于上文旧编号与例；P3 修订不扩大 P2 范围。

### Task11 实施状态补充

代码分支 feat/p2c-immutable-content：0004、immutable snapshots、结构块、初始/历史投影、提取尝试关联、显式 feed_content 与保守覆盖等级均已实现；新增迁移与快照回归。CI 待核实；真实冻结集仍归 Task9 Step6b，FTS/备份产品化归 Task4/5。不提前打勾 G2 或声称真实质量达标。
