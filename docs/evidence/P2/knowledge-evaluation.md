# P2-B 知识基础：评估与证据

本文件是 P2-B（`docs/superpowers/plans/2026-12-11-p2b-knowledge-foundation.md`）各任务的
**机器输出与判定证据**，按任务追加小节。结论之外一律写"实际跑出来的数字"——没有跑过的项
标明 NOT RUN，不做推断。

---

## P2-B Task 1-2

> 分支 `p2b/knowledge-foundation`，本小节覆盖 **Task 1（`ContentQuality`）** 与
> **Task 2（gotchas G35：既无 GUID 也无链接的条目）**。两项都不新增迁移、不改
> `0001_initial.sql`、不新增依赖。

### 1. 结论

| 项 | 结果 |
|---|---|
| Task 1 `ContentQuality` L0–L3 + `classify_quality` | 交付；`tests/test_quality.py` **10 passed**（计划 6 条用例 + 4 条守卫） |
| Task 2 G35（只有标题的条目每轮多插一条） | **已修**；`tests/test_missing_identity.py` **13 passed** |
| 全量测试 | **454 passed**（431 基线 + 10 + 13） |
| `ruff check` / `ruff format --check` / `mypy --strict` | 全绿（45 source files） |
| `scripts/reproduce_p0.py` | `PRESENT=0  ABSENT=10`（10/10 ABSENT） |
| `scripts/mutation_check.py` | 9/9 变异全部被捕获 |
| `bash scripts/verify_p2b0.sh` | `gate result: PASS`（18 项 OK + CI 项 NOT RUN） |
| 迁移目录 | 仍只有 `0001_initial.sql`（本任务不动 schema） |

`verify_p2b0.sh` 会**重写** `docs/evidence/P2/critical-hardening-gate.md`（那是 P2-B.0 阶段的
记录，头部写死了分支/HEAD）。本次只把它当作"门还开着"的检查：跑完确认 PASS 后把该文件还原，
不把 P2-B 的 HEAD 写进 P2-B.0 的证据里。校验口径未改动一个字。

### 2. Task 1：内容等级判定规则（`src/blogfeeds/domain/quality.py`）

等级表达的是**覆盖（coverage）**，不是真实性、不是可信度、也不是写作质量。判定顺序即约束：

| 条件（按顺序命中即返回） | 等级 |
|---|---|
| 正文为空白，且有非空摘要 | `L1_FEED_SUMMARY` |
| 正文为空白，且无摘要 | `L0_TITLE_ONLY` |
| 正文非空且 `truncated=True` | `L2_PARTIAL_CONTENT` |
| 正文非空、未截断，`extractor ∈ {None, "feed_inline"}` | `L3_FULL_CONTENT` |
| 其余提取器，`len(content_text) >= 400` | `L3_FULL_CONTENT` |
| 其余提取器，`len(content_text) < 400` | `L2_PARTIAL_CONTENT` |

两条刻意写进 docstring 的举证责任：

* `L3` 只在**有真实理由相信正文基本完整**时给出——"文本很长"不算理由（一页导航栏可以很长）；
* `truncated=True`（抓取撞上 5 MiB / 长度上限）一律压到 `L2`，无论文本多长、无论哪个提取器；
  不认识的 `extractor` 一律按长度阈值保守判定，不允许自证完整。

标题**不参与**判定（`classify_quality` 保留 `title` 参数只是为了"这条至少还有标题"这个语义
在签名上可见）。摘要不冒充正文：只有摘要的条目永远是 `L1`。

RED / GREEN（原样命令）：

```bash
$ .venv/bin/python -m pytest tests/test_quality.py -q
# RED:
# E   ModuleNotFoundError: No module named 'blogfeeds.domain.quality'
# !!!! Interrupted: 1 error during collection !!!!
# 1 error in 0.04s
$ .venv/bin/python -m pytest tests/test_quality.py -q
# GREEN:
# ..........                                                               [100%]
# 10 passed in 0.01s
```

### 3. Task 2：G35 —— 既无 GUID 也无链接的条目

#### 3.1 修复前（复现，RED）

脚本（未入库，临时文件 `/tmp/g35_repro.py`）：一条 `external_id=None, url=None`、只有标题的
`ArticleCandidate`，在三个不同 `run_id` 下各 `ingest_source()` 一次，打印 `articles` 计数。

```text
run1: new=1 skipped=n/a articles=1
run2: new=1 skipped=n/a articles=2
run3: new=1 skipped=n/a articles=3
rows: [(1, None, '只有标题'), (2, None, '只有标题'), (3, None, '只有标题')]
identities: 0
```

根因与 gotchas G35 一致：身份键只从 `external_id` / `url` 组装，两者都缺 -> 无键命中 ->
无条件 `INSERT INTO articles`；`UNIQUE (source_id, canonical_url)` 挡不住它，因为 SQLite 把多个
NULL 视为互不相同。三条行的 `canonical_url` 全为 NULL、`article_identities` 为 0。

#### 3.2 修复后（同一脚本，GREEN）

```text
run1: new=0 skipped=1 articles=0
run2: new=0 skipped=1 articles=0
run3: new=0 skipped=1 articles=0
rows: []
identities: 0
```

#### 3.3 契约与落点

* `src/blogfeeds/domain/errors.py`：新增 `IncompleteIdentityError`（`BlogFeedsError` 子类）。
  它是**入库层的控制信号**，不是给用户看的错误；若逃到 CLI，说明调用方漏了拦截，按内部错误
  （退出码 6）处理。
* `src/blogfeeds/domain/identity.py`：身份规则的唯一出处。
  `resolve_identity_keys(external_id=..., url=...)` 把原始字段收敛成 `IdentityKeys`
  （`external_id` 去空白；URL 走 `normalize.canonicalize_url`，`"#"` / `"tag:..."` 折成 None），
  两个键都缺则抛 `IncompleteIdentityError`。常量 `SKIPPED_NO_IDENTITY = "skipped_no_identity"`
  是报告键名的唯一拼写。**不按标题判重、不从标题猜 URL、不用内容指纹冒充身份。**
* `Repository._resolve_article`：任何查询之前先 `resolve_identity_keys`（因此"两个键都缺"根本
  进不了那张冲突判定表）；后面的键查找、冲突证据、`INSERT`、别名补齐统一用收敛后的键。
* `Repository.ingest_source`：逐条 `try/except IncompleteIdentityError` -> 计
  `IngestSummary.skipped_no_identity`、写 `crawl_runs.failure_categories["skipped_no_identity"]`、
  打一条 `ingest.skipped_no_identity` 结构化日志（`run_id` / `source_id` / `title` /
  `observed_at` / `reason=missing_external_id_and_url`），然后 `continue`。
  跳过的条目**一行都不写**：没有 `article_id` 就写不了 `article_observations`（外键要求文章存在），
  可留的观察证据就是上面这三处。
* `IngestionRunner.run()`：`skipped_no_identity` 并入 `report.failure_categories`（与 P2-B.0 的
  `identity_conflicts` 合并**同一位置**，`finish_run()` 仍然只负责把字典写出去）；
  `failure_categories` 的值不全是 `int`（`abandoned` 是对象），新增的累加走同一条
  `_bump_category`（非 `int` 旧值按 0 处理）。`fetch --json` 的 `ingest` 段多一个
  `skipped_no_identity` 计数字段。
* 跳过的条目**不是源级失败**：源的 `successful_sources` 不变，退出码不会因它变 4/5。

RED / GREEN（原样命令）：

```bash
$ git stash push -u -- src/ && .venv/bin/python -m pytest tests/test_missing_identity.py -q
# RED（修复前）：collection 就失败
# E   ImportError: cannot import name 'IncompleteIdentityError' from 'blogfeeds.domain.errors'
# ERROR tests/test_missing_identity.py —— 1 error in 0.14s
$ git stash pop
$ .venv/bin/python -m pytest tests/test_missing_identity.py -q
# GREEN：
# .............                                                            [100%]
# 13 passed in 0.92s
```

`tests/test_missing_identity.py` 覆盖：三轮同一条只有标题的条目 -> 0 篇文章 / 0 个身份 / 0 个版本 /
0 条观察；跳过计入运行行与运行报告；同批其余条目照常入库；跳过不碰同源已有文章（逐表快照相等）；
结构化日志留证；整轮两跑（`/title-only.xml`：2 条只有标题 + 1 条正常）文章数稳定为 1 且
`failure_categories == {"skipped_no_identity": 2}`。

### 4. 存量只读审计：`feed.py articles audit-identity`

**为什么需要**：修复只能让**将来**不再产生不稳定行；每个跑过旧代码的安装都可能已经有一批
`canonical_url IS NULL` 且没有任何身份别名的重复行。

**判据**（与 `_resolve_article` 的三个身份键严格互补，SQL 见 `repository._UNSTABLE_IDENTITY_WHERE`）：
一条 `articles` 行**没有任何** `article_identities`（`external_id` 或 `url`），且 `canonical_url`
不是可用 URL（NULL，或非 http(s) 的占位值）-> 身份不稳定。能被任意一个身份键重新命中的行都不算。

**只读**：全部是 `SELECT`；不合并、不删除、不改写，也没有 `--fix` 开关。存量怎么处置是人的决定
（见 §6）。

fixture 数据库（3 条不稳定 + 1 条稳定，`/tmp/bfaudit`）：

```bash
$ BLOG_FEEDS_BASE_DIR=/tmp/bfaudit PYTHONPATH=src .venv/bin/python feed.py articles audit-identity
total_articles=4 unstable_articles=3（只读审计，未改动任何行）
  s1                                       3
  article 1  s1  只有标题 0
  article 2  s1  只有标题 1
  article 3  s1  只有标题 2
```

`--json`（同一份库，节选）：

```json
{
  "ok": true,
  "total_articles": 4,
  "unstable_articles": 3,
  "by_source": [{"source_id": "s1", "unstable_articles": 3}],
  "samples": [
    {"article_id": 1, "source_id": "s1", "title": "只有标题 0", "canonical_url": null,
     "first_seen_at": "2026-12-11T00:00:00.000000Z", "last_seen_at": "2026-12-11T00:00:00.000000Z",
     "observations": 0, "versions": 0}
  ],
  "read_only": true
}
```

"只读"是被测试锁住的，不是口号：`tests/test_missing_identity.py` 在审计前后对
`articles` / `article_identities` / `article_versions` / `article_observations` 做逐行快照并断言相等，
另有一条子进程用例走真实 CLI（`feed.py articles audit-identity --json`）后重新打开库比对快照。

### 5. 门禁复跑（本树，2026-12-14）

```text
$ .venv/bin/python -m pytest -q
454 passed in 87.08s (0:01:27)

$ .venv/bin/ruff check .            -> All checks passed!
$ .venv/bin/ruff format --check .   -> 83 files already formatted
$ .venv/bin/mypy                    -> Success: no issues found in 45 source files
$ .venv/bin/python scripts/reproduce_p0.py   -> PRESENT=0  ABSENT=10（10/10 ABSENT）
$ .venv/bin/python scripts/mutation_check.py -> 变异验证通过：9 项
$ bash scripts/verify_p2b0.sh 2>&1 | tail -1
gate result: PASS
```

### 6. 剩余风险（必须在 P2-B 之后处理的事）

1. **存量不稳定行不会被自动清理，也不应该自动清理。** 修复只保证不再产生新行。旧行是"同一个
   只有标题的条目"的重复，但单看库**无法**区分"同一篇被写了 N 次"与"恰好同名的不同文章"——
   按标题判重正是本任务拒绝做的事。人工动作：
   `feed.py articles audit-identity --json > audit.json`（只读）后逐源判断；
   删除前先备份库（`VACUUM INTO` 归 P2-C Task 5，在此之前手工 `cp`）。
2. **审计的可见范围是"完全没有身份"的行。** 有真实 URL 但 URL 错了、或 GUID 被上游复用的行，
   属于 BF-ID-001 的多键冲突（有独立证据链），不在这份审计里。
3. **跳过的条目会一直跳过。** 如果上游永远不发 GUID 也不发链接，这些条目永远不会入库（这是
   刻意的：宁可缺，不可错并）。运维看到 `skipped_no_identity` 长期 > 0 时应联系信源或考虑
   把该源移出注册表，而不是放宽身份规则。
4. **文档状态尚未改口**：`docs/gotchas.md` §G35 与 `docs/AGENT_HANDOFF.md` §7 仍写着"现状：未修"。
   本任务只写本证据文件，状态区的改口留给计划收尾那次统一更新（与 P2-B.0 给 G36/G38 加
   `FIXED_VERIFIED` 的做法一致）。
