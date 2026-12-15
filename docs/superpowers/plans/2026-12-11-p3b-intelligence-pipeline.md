# P3-B 情报流水线（候选 / Triage / 深度分析 / 证据 / 综合 / 日报）— Implementation Plan

> **2026-12-15 修订：** 共享流水线保留；新增 B1–B3，旧 Task8 评测纳入 B3/D3；迁移0006，证据绑定 snapshot_id。 以 [新版实施计划](2026-12-15-p3-p5-opportunity-engine.md) 及 DATA_MODEL §8 为准；不取消原安全与测试义务。

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 把不可变 ArticleVersion 变成**可追溯的中文情报**：候选选择 → Triage → 深度分析 → 证据确定性校验 → 跨源综合 → 版本化 Daily Brief，全程受缓存与预算约束。

**Architecture:** `intelligence/*` 为纯逻辑（无 DB），`application/intelligence_service.py` 负责编排与持久化，`storage/migrations/0006_*.sql` 建 11 张表。所有 LLM 输出先经 Pydantic 校验，所有证据经**确定性校验**才可发布。

**Tech Stack:** Pydantic v2、SQLite、aiohttp、现有 `LLMProvider` / `JobQueue` / `search`

**Spec:** `docs/superpowers/specs/2026-12-11-p2-p3-design.md`（D-08、D-09、§5、§8）

## Global Constraints

- 所有分析必须引用 **不可变 `snapshot_id`** 并保留其 Feed version_id；历史 Brief 引用历史快照，不得自动指向最新版本。
- `REPORTED_FACT` / `REPORTED_FINDING` 类 claim 无 `SUPPORTED` 证据 → 不进入已发布 Brief。
- 证据 offset 用 **Unicode 字符位置**，由代码重算，不由模型给出。
- 缓存 key 必须含：`analysis_type, snapshot_id, article_version_id, input_hash, provider, model,
  prompt_hash, schema_version, generation_parameters_hash`。
- 预算：`reserve → commit/release`；无 usage 记 `NULL`；超预算不再派发新请求。
- 禁止虚构论文/GitHub 链接/实验结果；禁止根据标题编造正文。
- 截断输出（`OUTPUT_TRUNCATED`）不得保存为成功分析。

## Review Focus

- 模型给出一个确实存在但**属于另一个版本**的 quote：必须 `NOT_VERIFIED`（版本一致性校验）。
- 同一 quote 在正文中出现两次：必须 `AMBIGUOUS`，不得随便取第一个偏移。
- 预算耗尽发生在批量中途：已完成的分析必须保持 `SUCCEEDED`，未开始的必须不产生 `llm_requests` 行。
- 同一天第二次生成 Brief：必须新建 revision，旧 revision 与证据引用不变。
- 全部候选都命中缓存：`llm_requests` 新增 0 行、`briefings` 仍能生成。

---

## File Structure

```text
src/blogfeeds/storage/migrations/0006_intelligence.sql
src/blogfeeds/intelligence/candidates.py   # 候选选择 + 多样性配额
src/blogfeeds/intelligence/cache.py        # 缓存 key + 命中查询
src/blogfeeds/intelligence/budget.py       # BudgetManager（reserve/commit/release）
src/blogfeeds/intelligence/chunking.py     # 长文分块（保留代码/表格边界）
src/blogfeeds/intelligence/evidence.py     # 确定性证据校验（offset/hash/唯一性）
src/blogfeeds/intelligence/pipeline.py     # triage/analyze/synthesize/review 用例
src/blogfeeds/intelligence/brief.py        # Daily Brief 渲染（Markdown + JSON）
src/blogfeeds/application/intelligence_service.py  # 编排 + 持久化
src/blogfeeds/cli_intelligence.py          # analyze / brief / evidence / intelligence / pipeline
docs/INTELLIGENCE.md                       # 需求 §9/§60 的权威文档（Task 8 创建，P3-D Task 9 修改）
docs/evidence/P3/...
```

---

### Task 1: 迁移 0006 —— 情报相关 11 张表

**Files:**
- Create: `src/blogfeeds/storage/migrations/0006_intelligence.sql`
- Test: `tests/test_migration_0006.py`

**Interfaces:**
- Produces 表：`prompt_versions`、`llm_requests`、`llm_budget_usage`、`analysis_runs`、
  `article_analyses`、`evidence_spans`、`claims`、`claim_evidence`、`briefings`、
  `briefing_revisions`、`briefing_articles`。
- 关键约束：
  - `article_analyses(snapshot_id, analysis_type, cache_key)` UNIQUE，
    `snapshot_id` FK → `content_snapshots`，`version_id` FK → `article_versions`（必须匹配 snapshot 所属版本），`prompt_version_id` FK → `prompt_versions`；
  - `evidence_spans(analysis_id, chunk_id, start_offset, end_offset)` FK → `article_analyses`；
  - `claims(analysis_id, claim_type, text)` FK → `article_analyses`；
  - `claim_evidence(claim_id, evidence_id)` PK 复合；
  - `briefings(briefing_date, timezone)` UNIQUE；`briefing_revisions(briefing_id, revision)` UNIQUE；
  - `llm_budget_usage(run_id)` 主键，`reserved_tokens`/`committed_tokens`/`limit_tokens`。

- [ ] **Step 1: 写失败测试**

```python
def test_intelligence_tables_exist_with_fks(db: Database) -> None:
    db.migrate()
    assert db.schema_version() == 5
    tables = {r[0] for r in db.conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"prompt_versions","llm_requests","llm_budget_usage","analysis_runs",
            "article_analyses","evidence_spans","claims","claim_evidence","briefings",
            "briefing_revisions","briefing_articles"} <= tables
    assert db.foreign_key_check() == []
    assert db.integrity_check() == "ok"


def test_analysis_cannot_reference_missing_version(db: Database) -> None:
    db.migrate()
    with pytest.raises(sqlite3.IntegrityError):
        db.conn.execute("INSERT INTO article_analyses (analysis_id, version_id, analysis_type, "
                        "cache_key, prompt_version_id, created_at) VALUES ('a1','nope','deep','k','p','2026-01-01')")
```

- [ ] **Step 2: 运行确认失败** → FAIL

- [ ] **Step 3: 写 SQL**（含所有 FK/UNIQUE；`PRAGMA foreign_keys=ON` 已在 `Database` 中开启）

- [ ] **Step 4: 运行确认为绿** → PASS

- [ ] **Step 5: 提交** → `git commit -m "feat(p3b): 迁移 0006 情报表（不可变版本引用 + 简报版本化）"`

---

### Task 2: 候选选择 + 缓存 key

**Files:**
- Create: `src/blogfeeds/intelligence/candidates.py`、`src/blogfeeds/intelligence/cache.py`
- Test: `tests/test_candidates.py`、`tests/test_cache_key.py`

**Interfaces:**
- Produces:
  ```python
  @dataclass(frozen=True)
  class Candidate:
      article_id: str; version_id: str; source_id: str; title: str
      published_at: str | None; content_quality: str; reason: str   # new|updated|backlog

  @dataclass(frozen=True)
  class CandidateReport:
      selected: list[Candidate]; skipped: dict[str, int]; deferred: list[Candidate]
      def as_dict(self) -> dict[str, object]

  def select_candidates(repo, *, max_candidates: int, per_source_cap: int = 5,
                        include_backlog: bool = True) -> CandidateReport

  def cache_key(*, analysis_type: str, version_id: str, input_hash: str, provider: str,
                model: str, prompt_hash: str, schema_version: str,
                generation_parameters: Mapping[str, object]) -> str   # sha256 hex
  ```
- 规则：`per_source_cap` 防单源垄断（超出的进 `deferred`，**不丢弃**）；
  已成功分析的 `(version_id, analysis_type, cache_key)` 进 `skipped` 并计数。

- [ ] **Step 1: 写失败测试**

```python
def test_per_source_cap_defers_instead_of_dropping(repo_with_many_from_one_source) -> None:
    report = select_candidates(repo_with_many_from_one_source, max_candidates=100, per_source_cap=3)
    assert sum(1 for c in report.selected if c.source_id == "s1") == 3
    assert report.deferred and all(c.source_id == "s1" for c in report.deferred)


def test_cached_analyses_are_skipped(repo_with_cached_analysis) -> None:
    report = select_candidates(repo_with_cached_analysis, max_candidates=10)
    assert report.skipped.get("already_analyzed", 0) >= 1


def test_cache_key_changes_with_every_input() -> None:
    base = dict(analysis_type="deep", version_id="v1", input_hash="h", provider="p",
                model="iagent/standard", prompt_hash="ph", schema_version="1",
                generation_parameters={"temperature": 0.2})
    k = cache_key(**base)
    assert len(k) == 64
    for field in ("version_id", "input_hash", "model", "prompt_hash", "schema_version"):
        assert cache_key(**{**base, field: "other"}) != k
    assert cache_key(**{**base, "generation_parameters": {"temperature": 0.9}}) != k
```

- [ ] **Step 2: 运行确认失败** → FAIL

- [ ] **Step 3: 实现**

- [ ] **Step 4: 运行确认为绿** → PASS

- [ ] **Step 5: 提交** → `git commit -m "feat(p3b): 候选选择（单源配额/延期不丢弃）+ 缓存 key"`

---

### Task 3: BudgetManager（预留式、持久化）

**Files:**
- Create: `src/blogfeeds/intelligence/budget.py`
- Test: `tests/test_budget.py`

**Interfaces:**
- Produces:
  ```python
  class BudgetExhausted(BlogFeedsError): ...

  class BudgetManager:
      def __init__(self, repo, run_id: str, *, limit_tokens: int, now=None) -> None
      def reserve(self, est_tokens: int) -> str        # 返回 reservation_id；超限抛 BudgetExhausted
      def commit(self, reservation_id: str, actual_tokens: int | None) -> None
      def release(self, reservation_id: str) -> None
      def snapshot(self) -> dict[str, int | None]      # reserved/committed/limit/remaining
  ```
- 规则：`reserve` 在单事务内更新 `reserved_tokens` 并写 `llm_requests(status='reserved')`；
  `commit(actual=None)` → `committed_tokens += est`，但 `llm_requests.usage_source='unavailable'`
  且 `total_tokens` 记 `NULL`（**不记 0**）。

- [ ] **Step 1: 写失败测试**

```python
def test_reserve_fails_when_over_budget(repo, run) -> None:
    bm = BudgetManager(repo, run, limit_tokens=100)
    bm.reserve(60)
    with pytest.raises(BudgetExhausted):
        bm.reserve(60)


def test_release_returns_capacity(repo, run) -> None:
    bm = BudgetManager(repo, run, limit_tokens=100)
    rid = bm.reserve(80)
    bm.release(rid)
    bm.reserve(80)          # 不抛异常


def test_missing_usage_is_null_not_zero(repo, run) -> None:
    bm = BudgetManager(repo, run, limit_tokens=100)
    rid = bm.reserve(40)
    bm.commit(rid, None)
    row = repo.one("SELECT total_tokens, usage_source FROM llm_requests WHERE request_id=?", (rid,))
    assert row["total_tokens"] is None and row["usage_source"] == "unavailable"


def test_budget_is_persisted_across_instances(repo, run) -> None:
    BudgetManager(repo, run, limit_tokens=100).reserve(70)
    assert BudgetManager(repo, run, limit_tokens=100).snapshot()["remaining"] == 30
```

- [ ] **Step 2: 运行确认失败** → FAIL

- [ ] **Step 3: 实现**

- [ ] **Step 4: 运行确认为绿** → PASS

- [ ] **Step 5: 提交** → `git commit -m "feat(p3b): 预留式预算管理（持久化、usage 不造假）"`

---

### Task 4: 长文分块（保留结构边界）

**Files:**
- Create: `src/blogfeeds/intelligence/chunking.py`
- Test: `tests/test_chunking.py`

**Interfaces:**
- Produces:
  ```python
  @dataclass(frozen=True)
  class Chunk:
      chunk_id: str; index: int; text: str; start: int; end: int; text_hash: str
      kinds: tuple[str, ...]     # 该 chunk 覆盖的 block kind

  @dataclass(frozen=True)
  class ChunkPlan:
      chunks: tuple[Chunk, ...]; total_chars: int; processed_chars: int
      omitted: tuple[str, ...]; truncated: bool
      def coverage(self) -> float

  def plan_chunks(blocks: Sequence[TextBlock], *, max_chars: int = 6000,
                  overlap: int = 0) -> ChunkPlan
  ```
- 规则：按 `heading` 强制分界；`code`/`table` 块不得被切开（超限则整块独立成 chunk 并标 `truncated`）；
  `start/end` 是相对原始纯文本的 Unicode 下标，供证据 offset 使用。

- [ ] **Step 1: 写失败测试**

```python
def test_code_block_is_never_split() -> None:
    blocks = [TextBlock(kind="paragraph", text="a" * 100, level=None, language=None),
              TextBlock(kind="code", text="x" * 9000, level=None, language="python")]
    plan = plan_chunks(blocks, max_chars=1000)
    assert any(c.kinds == ("code",) for c in plan.chunks)
    assert plan.truncated is True


def test_offsets_point_into_original_text() -> None:
    blocks = [TextBlock(kind="paragraph", text="hello", level=None, language=None),
              TextBlock(kind="paragraph", text="world", level=None, language=None)]
    plan = plan_chunks(blocks, max_chars=5)
    full = to_plain_text(blocks)
    for chunk in plan.chunks:
        assert full[chunk.start:chunk.end] == chunk.text


def test_coverage_reports_honestly() -> None:
    plan = plan_chunks([TextBlock(kind="paragraph", text="x" * 100, level=None, language=None)], max_chars=10)
    assert 0 < plan.coverage() <= 1.0
```

- [ ] **Step 2: 运行确认失败** → FAIL

- [ ] **Step 3: 实现**

- [ ] **Step 4: 运行确认为绿** → PASS

- [ ] **Step 5: 提交** → `git commit -m "feat(p3b): 长文结构化分块（代码/表格不切分、offset 可回溯）"`

---

### Task 5: 确定性证据校验

**Files:**
- Create: `src/blogfeeds/intelligence/evidence.py`
- Test: `tests/test_evidence_verification.py`

**Interfaces:**
- Produces:
  ```python
  class VerificationStatus(str, Enum):
      SUPPORTED PARTIALLY_SUPPORTED CONTRADICTED INSUFFICIENT_EVIDENCE NOT_VERIFIED

  @dataclass(frozen=True)
  class VerifiedEvidence:
      evidence_id: str | None       # None 表示校验失败未落库
      article_id: str; version_id: str; chunk_id: str
      start_offset: int; end_offset: int; quote: str; text_hash: str
      status: VerificationStatus
      problem: str | None           # version_mismatch|quote_not_found|ambiguous|hash_mismatch|url_mismatch

  def verify_evidence(*, article_id: str, version_id: str, plan: ChunkPlan,
                      refs: Sequence[EvidenceRef], source_url: str | None,
                      known_version_ids: Sequence[str]) -> list[VerifiedEvidence]
  ```
- 规则（顺序即优先级）：article/version 存在 → version 属于该 article → quote 在 chunk 内**唯一**出现
  → 重算 `start/end` 与 `text_hash` → `source_url` 属于该 source。任一失败 → `NOT_VERIFIED` + `problem`。

- [ ] **Step 1: 写失败测试**

```python
def test_hallucinated_quote_is_not_verified() -> None:
    got = verify_evidence(article_id="a", version_id="v", plan=plan_of("真实正文内容"),
                          refs=[EvidenceRef(chunk_id="c0", quote="不存在的引用")],
                          source_url="https://e.com/p", known_version_ids=["v"])
    assert got[0].status is VerificationStatus.NOT_VERIFIED
    assert got[0].problem == "quote_not_found"


def test_version_mismatch_is_rejected() -> None:
    got = verify_evidence(article_id="a", version_id="v2", plan=plan_of("abc"),
                          refs=[EvidenceRef(chunk_id="c0", quote="abc")],
                          source_url=None, known_version_ids=["v1"])
    assert got[0].problem == "version_mismatch"


def test_duplicate_quote_is_ambiguous() -> None:
    got = verify_evidence(article_id="a", version_id="v", plan=plan_of("重复 重复"),
                          refs=[EvidenceRef(chunk_id="c0", quote="重复")],
                          source_url=None, known_version_ids=["v"])
    assert got[0].problem == "ambiguous"


def test_offsets_are_recomputed_from_text_not_from_model() -> None:
    text = "前言 **关键结论** 后记"
    got = verify_evidence(article_id="a", version_id="v", plan=plan_of(text),
                          refs=[EvidenceRef(chunk_id="c0", quote="关键结论")],
                          source_url=None, known_version_ids=["v"])
    assert text[got[0].start_offset:got[0].end_offset] == "关键结论"
    assert got[0].status is VerificationStatus.SUPPORTED
```

- [ ] **Step 2: 运行确认失败** → FAIL

- [ ] **Step 3: 实现**

- [ ] **Step 4: 运行确认为绿** → PASS（4 passed）

- [ ] **Step 5: 提交** → `git commit -m "feat(p3b): 确定性证据校验（唯一性/版本一致/offset 由代码重算）"`

---

### Task 6: 流水线用例（triage / analyze / synthesize / review）+ 持久化

**Files:**
- Create: `src/blogfeeds/intelligence/pipeline.py`、`src/blogfeeds/application/intelligence_service.py`
- Modify: `src/blogfeeds/cli_intelligence.py`、`src/blogfeeds/cli.py`（`analyze` 子命令）
- Test: `tests/test_intelligence_pipeline.py`、`tests/test_cli_intelligence.py`

**Interfaces:**
- Produces:
  ```python
  @dataclass(frozen=True)
  class AnalysisRunReport:
      run_id: str; candidates: int; triaged: int; analyzed: int; cached: int
      deferred: int; budget_exhausted: bool; failures: dict[str, int]
      token_usage: dict[str, int | None]
      def as_dict(self) -> dict[str, object]

  async def run_analysis(repo, provider, *, settings: IntelligenceSettings, budget_limit: int,
                         max_candidates: int, now=None) -> AnalysisRunReport
  ```
- 流程：`select_candidates` → 对每个候选 `reserve` → (缓存命中? 跳过) → triage →
  `decision != DEEP_ANALYSIS` 则记录并跳过 → `plan_chunks` → analysis → `verify_evidence` →
  Pydantic 校验 → 落库（单事务）→ `commit`。
- 发布门：`require_evidence=True` 时，claim 若无 `SUPPORTED` 证据 → `claims.publishable=0`
  （列在迁移里），不进入 Brief。

- [ ] **Step 1: 写失败测试**

```python
async def test_budget_exhaustion_mid_batch_keeps_completed(repo, fake_provider, settings) -> None:
    report = await run_analysis(repo, fake_provider, settings=settings, budget_limit=200, max_candidates=10)
    assert report.budget_exhausted is True
    assert repo.scalar("SELECT COUNT(*) FROM article_analyses") >= 1
    assert report.analyzed >= 1


async def test_all_cached_makes_zero_requests(repo, fake_provider, settings) -> None:
    await run_analysis(repo, fake_provider, settings=settings, budget_limit=10**6, max_candidates=10)
    before = repo.scalar("SELECT COUNT(*) FROM llm_requests")
    await run_analysis(repo, fake_provider, settings=settings, budget_limit=10**6, max_candidates=10)
    assert repo.scalar("SELECT COUNT(*) FROM llm_requests") == before


async def test_unsupported_claim_is_not_publishable(repo, fake_provider_hallucinating, settings) -> None:
    await run_analysis(repo, fake_provider_hallucinating, settings=settings, budget_limit=10**6, max_candidates=5)
    assert repo.scalar("SELECT COUNT(*) FROM claims WHERE publishable=1 AND claim_type='REPORTED_FACT'") == 0


async def test_truncated_output_is_a_failure_not_partial_success(repo, fake_provider_truncating, settings) -> None:
    report = await run_analysis(repo, fake_provider_truncating, settings=settings, budget_limit=10**6, max_candidates=1)
    assert report.failures.get("OUTPUT_TRUNCATED", 0) >= 1
    assert repo.scalar("SELECT COUNT(*) FROM article_analyses") == 0
```

- [ ] **Step 2: 运行确认失败** → FAIL

- [ ] **Step 3: 实现**

- [ ] **Step 4: 运行确认为绿** → `pytest tests/test_intelligence_pipeline.py -v` → PASS

- [ ] **Step 5: CLI `analyze`（需求 §52；P3-D 的 E2E 与 G3 演练会直接调它，必须有）**

```bash
.venv/bin/python feed.py analyze --pending --limit 5 --json   # 按候选顺序分析未分析的文章
.venv/bin/python feed.py analyze --article <ARTICLE_ID> --json # 单篇按同一套缓存/预算规则分析
```

Expected：`--pending` 输出 `AnalysisRunReport.as_dict()`（`candidates/triaged/analyzed/cached/deferred/
budget_exhausted`）；未配置 LLM → 退出码 3 + `llm_not_configured`（与 P3-A 一致，**不得**用 FakeProvider 冒充）。
两个开关**互斥**：同时传 → 退出码 2。

- [ ] **Step 6: 提交** → `git commit -m "feat(p3b): 情报流水线用例（缓存/预算/证据门/截断失败语义）+ analyze CLI"`

---

### Task 7: Daily Brief（版本化、Markdown + JSON、References）

**Files:**
- Create: `src/blogfeeds/intelligence/brief.py`、`src/blogfeeds/cli_intelligence.py`
- Test: `tests/test_brief.py`

**Interfaces:**
- Produces:
  ```python
  @dataclass(frozen=True)
  class BriefRequest:
      briefing_date: date; timezone: str = "Asia/Shanghai"; language: str = "zh-CN"

  @dataclass(frozen=True)
  class BriefArtifact:
      briefing_id: str; revision: int; markdown: str; payload: dict[str, object]
      output_dir: Path

  def build_brief(repo, *, request: BriefRequest, max_topics: int = 6) -> BriefArtifact
  def render_markdown(payload: Mapping[str, object]) -> str
  ```
- 输出目录：`data/reports/YYYY/MM/DD/revision-<n>/`，含 `daily_brief.md`、`daily_brief.json`、
  `article_analyses.jsonl`、`evidence.jsonl`、`run_manifest.json`。
- 章节固定为需求 §30 的 10 节；空章节写"本期无符合条件的内容"，**不得**编造填充。
- 同日再次生成 → `revision += 1`，旧目录保留。

- [ ] **Step 1: 写失败测试**

```python
def test_second_generation_creates_new_revision(repo_with_analyses) -> None:
    first = build_brief(repo_with_analyses, request=BriefRequest(briefing_date=date(2026, 12, 11)))
    second = build_brief(repo_with_analyses, request=BriefRequest(briefing_date=date(2026, 12, 11)))
    assert second.revision == first.revision + 1
    assert first.output_dir.exists() and second.output_dir.exists()


def test_brief_has_all_required_sections(repo_with_analyses) -> None:
    md = build_brief(repo_with_analyses, request=BriefRequest(briefing_date=date(2026, 12, 11))).markdown
    for section in ("## 今日核心观察", "## 重要技术专题", "## 值得深度阅读的文章",
                    "## 开源项目与技术工具", "## 工程启示", "## 创业机会与待验证假设",
                    "## 不同作者观点的分歧", "## 局限与未解决问题",
                    "## 信源覆盖与数据质量", "## References"):
        assert section in md


def test_empty_section_says_so_instead_of_fabricating(repo_without_analyses) -> None:
    md = build_brief(repo_without_analyses, request=BriefRequest(briefing_date=date(2026, 12, 11))).markdown
    assert "本期无符合条件的内容" in md


def test_manifest_records_model_prompt_and_usage(repo_with_analyses) -> None:
    art = build_brief(repo_with_analyses, request=BriefRequest(briefing_date=date(2026, 12, 11)))
    manifest = json.loads((art.output_dir / "run_manifest.json").read_text(encoding="utf-8"))
    assert manifest["model"] == "iagent/standard"
    assert "prompt_version" in manifest and "token_usage" in manifest
```

- [ ] **Step 2: 运行确认失败** → FAIL

- [ ] **Step 3: 实现**

- [ ] **Step 4: 运行确认为绿** → PASS

- [ ] **Step 5: CLI**

```bash
.venv/bin/python feed.py brief daily --json
.venv/bin/python feed.py evidence show <EVIDENCE_ID> --json
.venv/bin/python feed.py evidence verify <BRIEFING_ID> --json
.venv/bin/python feed.py intelligence status --json
.venv/bin/python feed.py intelligence usage --json
.venv/bin/python feed.py pipeline run --json       # Fetch→Persist→Extract→Index→Triage→Analyze→Synthesize→Verify→Export
```
Expected: 各命令 stdout 为单个 JSON 文档；`usage` 中缺失 usage 显示 `null`。
`pipeline run` **不实现第二套业务逻辑**：只按顺序调 P2-B 的 `extract_pending`、P2-C 的索引/导出、
本阶段的 `run_analysis`/`build_brief`，每段失败即整体非 0（需求 §52 “CLI 和 UI 调用同一套业务服务”）。

- [ ] **Step 6: 提交** → `git commit -m "feat(p3b): 版本化 Daily Brief（10 节 + 证据引用 + 空章节诚实处理）"`

---

### Task 8: 情报评测（冻结集，真实模型）

**Files:**
- Create: `scripts/intelligence_eval.py`、`evaluation/intelligence_set.jsonl`
- Create: `docs/evidence/P3/intelligence-evaluation.md`
- Create: `docs/INTELLIGENCE.md`（需求 §9 / §60 要求的权威文档；此前**无任何任务创建它**）

- [ ] **Step 1: 构建 20–50 篇冻结集**（复用 P2-B 的 `evaluation/extraction_set.jsonl` 选样，覆盖中英/长文/代码/矛盾观点/L0–L3）

- [ ] **Step 2: 运行评测**

```bash
.venv/bin/python scripts/intelligence_eval.py --set evaluation/intelligence_set.jsonl \
  --out docs/evidence/P3/intelligence-eval.json
```
记录：`structured_output_validity`、`evidence_resolution_rate`、`evidence_support_precision`、
`unsupported_claim_rate`、`important_info_recall`、`chinese_summary_quality`（人工 1–5 分）、
`token_usage`、`latency`、`cache_hit_rate`。

- [ ] **Step 3: 判定并披露**

目标：结构合法性 ≥99%、已发布关键 claim 引用存在率 100%、offset 校验通过率 100%、
人工抽检关键事实支持率 ≥95%、严重无依据事实 = 0、重复成功缓存任务额外调用 = 0、超预算后新请求 = 0。
**样本量与失败案例必须列出**；未达目标如实记录。

- [ ] **Step 4: 写 `docs/INTELLIGENCE.md`**（需求 §9/§60 的权威文档，**本任务创建**，P3-D Task 9 只修改）

必须覆盖：模型（`iagent/standard` 与“不假设能力”的 D-07 约束）、Prompt 版本与 `content_hash`、
分析/分块/Triage 流程、缓存 key 与失效、预留式预算（D-09，含 **“远端成功 + 本地崩溃 = 重复计费”**
这一已知风险的披露）、证据门的判定链（D-08）、**未验证就不写**的规则（模型能力未实测写 `REAL_LLM_TEST_NOT_RUN`）。

- [ ] **Step 5: 提交**

```bash
git add scripts/intelligence_eval.py evaluation/intelligence_set.jsonl docs/evidence/P3 docs/INTELLIGENCE.md
git commit -m "test(p3b): 情报冻结集评测（真实模型或 NOT_RUN 披露）+ docs/INTELLIGENCE.md"
```

## 快照契约执行检查（2026-12-15）

旧接口/测试示例中的 version_id 单独引用不足；Task1/2/4/5/6 实现时均须显式传入 snapshot_id，cache key/ChunkPlan/VerifiedEvidence/analysis row/manifest/brief references 绑定该 ID，并校验 article/version/snapshot 归属、Unicode offset/hash。增加同一 version 下 A/B 快照不同缓存、历史 A 证据仍可复核、错误归属拒绝、重复 quote 拒绝、失去租约拒写的失败测试；先调整旧示例签名再实现，不允许以可变正文完成旧测试来冒充证据门。Task3 release 只允许确认未派发或确定未计费请求，unknown usage 保守结算预留。
