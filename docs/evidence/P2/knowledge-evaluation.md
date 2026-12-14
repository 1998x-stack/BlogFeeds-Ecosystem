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

---

## P2-B Task 4-5 — 正文提取

> 分支 `p2b/knowledge-foundation`。本节覆盖 **Task 4（安全 HTML → 结构化块，
> `src/blogfeeds/processing/html.py`）** 与 **Task 5（提取器，`src/blogfeeds/processing/extract.py`）**。
> Task 5 新增依赖 `trafilatura`（计划要求的唯一新依赖），因此本节同时记录版本与 3.9 下界的核查结果。

### 1. 结论

| 项 | 结果 |
|---|---|
| Task 4 `to_blocks` / `to_plain_text`（手写 `html.parser`，无 BeautifulSoup） | 交付；`tests/test_html_blocks.py` **17 passed**（计划 3 条 + 14 条安全/结构守卫） |
| Task 5 `ArticleExtractor`（固定降级链） | 交付；`tests/test_extraction.py` **17 passed**（计划 3 条 + 14 条分支/证明用例） |
| 全量测试 | **499 passed**（465 基线 + 17 + 17） |
| `ruff check` / `ruff format --check` / `mypy --strict` | 全绿（89 files / 48 source files） |
| `scripts/reproduce_p0.py` | `PRESENT=0  ABSENT=10`（10/10 ABSENT） |
| `scripts/mutation_check.py` | 9/9 变异全部被捕获 |
| `bash scripts/verify_p2b0.sh` | `gate result: PASS` |
| `uv lock --check` / `uv sync --locked --extra dev` | 均成功（77 packages 解析一致，locked sync 无变更） |
| 新增依赖 | `trafilatura>=1.8`；锁定 **2.0.0**（最后一个支持 Python 3.9 的版本，见 §5） |

`verify_p2b0.sh` 会重写 `docs/evidence/P2/critical-hardening-gate.md`（那个文件写死了 P2-B.0 的分支/HEAD）。
本次与 Task 1-2 一样：跑完确认 `gate result: PASS` 后把该文件还原，不把 P2-B 的 HEAD 写进 P2-B.0 的证据。

### 2. 降级链：每条分支的真实抓取结果

探针（未入库，`/tmp/p2b_extract_probe.py`）启动进程内 fixture server，用**同一个** `AsyncHttpClient`
跑一批 6 条请求，原样输出：

```text
trafilatura_version: trafilatura@2.0.0
hits_before: 0
hits_after_batch: 4

version_id         method        status    quality            error_reason       chars   kinds
----------------------------------------------------------------------------------------------
v1-inline          feed_inline   succeeded L3_FULL_CONTENT    -                  1861    code,heading,math,paragraph,table
v2-trafilatura     trafilatura   succeeded L3_FULL_CONTENT    -                  474     heading,paragraph
v3-degrade-403     feed_inline   failed    L1_FEED_SUMMARY    http_403           3       paragraph
v4-skip-metadata   none          skipped   L0_TITLE_ONLY      cloud_metadata_host 0       -
v5-partial-short   trafilatura   partial   L2_PARTIAL_CONTENT content_too_short  31      paragraph
v6-zh              trafilatura   succeeded L3_FULL_CONTENT    -                  456     heading,paragraph

v1_plain_contains: True
v6_zh_excerpt: 中文正文

中文内容必须原样保留，不能变成乱码。
inline_only: status=succeeded method=feed_inline hits_delta=0
```

| 分支（顺序固定） | 条件 | 实测一条 | `method` / `status` / `quality` |
|---|---|---|---|
| 1 | `feed_content` ≥ 1200 字 → 不发请求 | `v1-inline`（带代码/表格/公式的 Feed 全文） | `feed_inline` / `succeeded` / `L3_FULL_CONTENT` |
| 2 | 否则经 `AsyncHttpClient` 抓取 + `trafilatura` 抽正文 ≥ 400 字 | `v2-trafilatura`（`/post/full`） | `trafilatura` / `succeeded` / `L3_FULL_CONTENT` |
| 2b | 抽到了正文但不足 400 字，且没有可退的摘要 | `v5-partial-short`（`/post/short`） | `trafilatura` / `partial` / `L2_PARTIAL_CONTENT`（`content_too_short`） |
| 3 | 抓取失败 / 非 200 / 无正文 / 过短 → 降级到 Feed 摘要 | `v3-degrade-403`（`/post/403` + 摘要） | `feed_inline` / `failed` / `L1_FEED_SUMMARY`（`http_403`） |
| 4 | 两者皆无 | `v4-skip-metadata`（`169.254.169.254`） | `none` / `skipped` / `L0_TITLE_ONLY`（`cloud_metadata_host`） |

`method` 记的是"这段正文是谁产出的"：分支 3 交付的是 Feed 摘要，所以仍是 `feed_inline`（但 `status=failed`
与 `error_reason` 说明它是降级结果，不是全文）。`status` 由 `quality` 派生
（`L3→succeeded` / `L2→partial` / `L1→failed` / `L0→skipped`），两者不可能各说各话。

### 3. 零网络证明：正文随 Feed 下发时一个请求都不发

证据是 **fixture server 的请求计数**（`AcqServer.hits()`），而不是"我们没调用某个函数"：

```text
inline_only: status=succeeded method=feed_inline hits_delta=0     # 只放 feed_inline 的一批
hits_before: 0 → hits_after_batch: 4                              # 6 条里 4 条真的抓了
```

6 条批次里 `hits_after_batch==4` 也对得上：`v1`（inline）与 `v4`（被 URL 策略拦下）没有产生任何连接，
`v2/v3/v5/v6` 各一次。测试侧的对应断言：

* `test_inline_feed_content_avoids_network`：`acq.hits() == 0`；
* `test_policy_blocked_fixture_url_issues_no_request`：用一个**真实可达**的 `127.0.0.1` 文章 URL +
  默认（拒绝回环）策略，结果 `skipped`/`L0` 且 `acq.hits() == 0`；
* `test_extraction_is_deterministic`：两次运行后 `acq.hits() == 4`（每条恰好一次，没有隐藏重试）。

### 4. fixture 上的质量分布

同一批 fixture，每条都跑两遍（**带** Feed 摘要 / **不带**），`/tmp/p2b_quality_probe.py` 原样输出：

```text
fixture                method        status    quality            error_reason         chars
----------------------------------------------------------------------------------------------------
with-summary/post/full trafilatura   succeeded L3_FULL_CONTENT    -                    474
no-summary/post/full   trafilatura   succeeded L3_FULL_CONTENT    -                    474
with-summary/post/rich trafilatura   succeeded L3_FULL_CONTENT    -                    405
no-summary/post/rich   trafilatura   succeeded L3_FULL_CONTENT    -                    405
with-summary/post/short feed_inline   failed    L1_FEED_SUMMARY    content_too_short    13
no-summary/post/short  trafilatura   partial   L2_PARTIAL_CONTENT content_too_short    31
with-summary/post/zh   trafilatura   succeeded L3_FULL_CONTENT    -                    456
no-summary/post/zh     trafilatura   succeeded L3_FULL_CONTENT    -                    456
with-summary/post/403  feed_inline   failed    L1_FEED_SUMMARY    http_403             13
no-summary/post/403    none          skipped   L0_TITLE_ONLY      http_403             0
with-summary/ok.xml    feed_inline   failed    L1_FEED_SUMMARY    extract_empty        13
no-summary/ok.xml      none          skipped   L0_TITLE_ONLY      extract_empty        0
with-summary/404       feed_inline   failed    L1_FEED_SUMMARY    http_404             13
no-summary/404         none          skipped   L0_TITLE_ONLY      http_404             0

quality: {'L3_FULL_CONTENT': 6, 'L1_FEED_SUMMARY': 4, 'L2_PARTIAL_CONTENT': 1, 'L0_TITLE_ONLY': 3}
status: {'succeeded': 6, 'failed': 4, 'partial': 1, 'skipped': 3}
```

四个等级都出现了，且判定与"手里到底有什么"一致：

* `/post/short` 在**带摘要**时降级成 `L1`（摘要不冒充正文），**不带摘要**时保留那 31 字真实正文记 `L2`
  （若判成 `L0` 就等于把已有正文说成没有——`classify_quality` 的举证责任不允许）；
* `/ok.xml`（拿到的是 RSS 而不是文章页）与 `/404`/`/403` 都是"抓取/解析失败"，有摘要 → `L1`，无摘要 → `L0`。

### 5. trafilatura 版本与 Python 3.9 下界（必须先查再动手）

`pyproject.toml` 声明 `requires-python = ">=3.9"`，而：

```text
$ curl -s https://pypi.org/pypi/trafilatura/json | ...   # 逐个版本读 requires_python
2.0.0 {'>=3.8'}   2.1.0 {'>=3.10'}   2.2.0 {'>=3.10'}
2.3.0 {'>=3.10'}  2.3.1 {'>=3.10'}   2.4.0 {'>=3.10'}
```

结论：**2.0.0 是最后一个支持 3.9 的版本**（1.x 全部 `>=3.6`，2.1 起抬到 `>=3.10`）。因此没有触发
"需要升 Python 下界 -> 先写 ADR"的条件，也不需要给 `requires-python` 打补丁：`uv` 的 universal lock
在 `>=3.9` 上把 `trafilatura` 解析成 **2.0.0**，并为 `python_full_version < '3.10'` 单独解析了更老的
`courlan 1.3.2` / `htmldate 1.9.4` / `urllib3 2.6.3`（marker 见 `uv.lock` 的 `trafilatura` 条目），
3.9 与 3.11 各自都能装上。

```
$ uv lock --check            -> Resolved 77 packages
$ uv sync --locked --extra dev -> Checked 29 packages（无变更）
$ .venv/bin/python -c "import trafilatura; print(trafilatura.__version__)"
2.0.0
```

一处**必须**记录的环境细节：`trafilatura -> courlan -> urllib3.contrib.socks` 在 **import 时**对"未装
PySocks"发 `DependencyWarning`，而本项目的 pytest 策略是"警告即错误"（`filterwarnings = error`）。
入库路径是 DIRECT only（G38），本项目从不使用 SOCKS 代理，因此按"消息 + 类别"精确忽略这一条
（`pyproject.toml` 的 `[tool.pytest.ini_options].filterwarnings`），其余警告仍然是错误。
**不是**全局放宽：新增的忽略项只匹配 `SOCKS support in urllib3`。

### 6. Task 4 的安全边界（每条都有测试）

| 规则 | 实现 | 测试 |
|---|---|---|
| 不执行任何东西（无 JS 引擎、无网络、无文件系统、不加载图片） | 手写 `html.parser.HTMLParser` 状态机 | `test_image_keeps_only_the_src_and_is_never_loaded` |
| `<script>`/`<style>`/`<iframe>`/`<head>` **连内容**丢弃 | `_DROPPED_TAGS` 深度计数 | `test_script_and_event_handlers_are_dropped`、`test_style_and_head_content_never_reach_the_blocks` |
| 属性一律不保留（`on*`、`style`、`javascript:`） | 只读 `class`（代码语言）与 `img src` | `test_event_handler_attributes_never_survive` |
| 代码块保留语言 | `language-xxx` / `lang-xxx`；`pre` 里套 `code` | `test_code_block_language_and_table_survive`、`test_code_indentation_is_preserved_verbatim` |
| 表格保留 | 每行一拍，单元格以竖线连接；兼容 trafilatura 的 `row`/`cell` | `test_trafilatura_table_markup_is_understood` |
| LaTeX 原样保留 | `<math>` 与 `class=math/latex` 容器**不折叠空白** | `test_latex_span_preserved_verbatim` |
| 未闭合/畸形 HTML 不得抛异常 | 解析异常只记日志，返回已收口的块 | `test_malformed_html_does_not_raise` |
| 资源上限 | `max_chars` 是硬预算（最后一块按剩余预算截断） | `test_max_chars_is_a_hard_budget`、`test_max_chars_must_be_positive` |

Task 5 端到端的那条链条由 `test_technical_structure_survives_end_to_end` 锁住：
feed HTML（`<pre><code class="language-python">` + `<table>` + `<span class="math">`）→
`extract` → `blocks`（`code` 带 `language="python"`、`table`、`math`）→ `to_plain_text` 同时包含
`print(1)` / `alpha` / `\frac{a}{b}`。抓取路径同样保留结构（`test_extracted_page_keeps_code_table_and_latex`：
`trafilatura` 以 `output_format="html"` 输出，代码/表格仍是标签，才能变成块）。

### 7. RED / GREEN（原样命令）

```bash
# RED（实现之前；两个文件都因模块不存在而在 collection 失败）
$ .venv/bin/python -m pytest tests/test_html_blocks.py tests/test_extraction.py -q
# E   ModuleNotFoundError: No module named 'blogfeeds.processing'
# ERROR tests/test_html_blocks.py
# ERROR tests/test_extraction.py
# !!!! Interrupted: 2 errors during collection !!!!
# 2 errors in 0.09s

# GREEN
$ .venv/bin/python -m pytest tests/test_html_blocks.py tests/test_extraction.py -q
# ..................................                                       [100%]
# 34 passed in 7.30s
```

### 8. 剩余风险

1. **真实页面上的抽取质量尚未测量。** 本节所有数字都来自本进程 fixture server（刻意构造的
   `<article>` 页面）。`trafilatura` 在真实博客上的召回/精度（导航噪声、付费墙截断页、
   SPA 空壳页）要等真实信源审计（P2-C）才有数据；在此之前 `L3` 只代表"提取器与阈值认为够长"，
   不代表"内容正确"。
2. **`/post/short` 的实测里混进了 `home` 这类导航词。** boilerplate 剔除不是零成本：极短页面上
   `trafilatura` 会把导航文字一起带出来。这些页面进 `L2/partial`，不会污染 `L3`，但"摘要级"
   文本里可能有噪声。
3. **MathJax 渲染后的 DOM 不会被还原成 LaTeX。** 本模块只保留**源码形态**的公式
   （`class=math` 容器、MathML 的 `<math>` 及其 annotation）。只提供 `mjx-*` 渲染 DOM 的站点，
   拿到的是渲染文本而不是 `\frac{a}{b}`。
4. **`Repository.apply_extraction` 仍不存在。** Task 3 的计划接口（`apply_extraction(version_id,
   result)`）在当前 HEAD 上只有迁移与 SQL 级测试，没有实现；Task 5 只负责**产出**
   `ExtractionResult`，落库由 Task 7 接线时补齐。这一点不阻塞本任务的验收（`extract` 不写库），
   但 Task 7 开工前必须先补上，否则 `extract --pending` 无处回填。
5. **`method` 在降级分支上仍是 `feed_inline`。** 这是刻意的（"这段正文是谁产出的"），但读库的人
   必须同时看 `status`/`error_reason` 才能知道它是降级结果——导出/展示侧不能只看 `method`。

---

## P2-B Task 7 — 提取流水线

> 分支 `p2b/knowledge-foundation`。本小节覆盖 **`Repository.apply_extraction`**、
> **`application/knowledge_service.py`（`extract_pending` / `extract_article` / `extract_ingested`）**
> 与 **`feed.py extract`**。不新增迁移、不新增依赖（`extraction_attempts` 由 0002 提供）。

### 1. 结论

| 项 | 结果 |
|---|---|
| `tests/test_extraction_pipeline.py` | **13 passed** |
| 全量测试 | **512 passed**（499 基线 + 13） |
| `ruff check` / `ruff format --check` / `mypy --strict` | 全绿（`ruff format` 检查 91 个文件，`mypy` 检查 49 个源文件） |
| `scripts/reproduce_p0.py` | `PRESENT=0  ABSENT=10`（10/10 ABSENT） |
| `scripts/mutation_check.py` | 9/9 变异全部被捕获 |
| `bash scripts/verify_p2b0.sh` | `gate result: PASS`（跑完还原该脚本重写的 `critical-hardening-gate.md`） |
| 迁移目录 | 仍只有 `0001_initial.sql` + `0002_article_content.sql`（本任务不动 schema） |

**RED 阶段未单独捕获**（NOT RUN，如实标注）：本任务的实现与测试同批落地，没有留下"实现前先看到
失败"的原始输出。下面全部是 GREEN 的真实命令与真实输出。

### 2. CLI 契约

```text
feed.py extract --pending [--limit N] [--json]
feed.py extract --article ARTICLE_ID [--json]
feed.py fetch   [...] [--extract]
```

| 契约 | 取值 / 行为 |
|---|---|
| `--pending` / `--article` | **互斥且必填**（两个都不给或都给 → 用法错误，退出码 2） |
| stdout | `--json` 时**只有一份 JSON**，键固定为 `ok` / `processed` / `by_status` / `by_quality` / `kept` / `errors` |
| stderr | 进度与结构化日志（`extract.batch_done` 等），不污染 stdout |
| 退出码 | 0 = 处理完成（**含空批次**）；2 = 用法错误（未知文章 `article_not_found`）；4 / 5 = 有 `errors`（被隔离的异常）且部分 / 全部未处理成功；6 = 内部错误 |
| `status=failed` / `skipped` | 是**提取结论**（降级到摘要 / 无正文可提），不是命令失败——退出码仍是 0 |
| `--limit` | 只对 `--pending` 有意义（默认不限）；处理顺序按 `version_id` 升序 |
| `--article` | 提**当前版本**，**不看** `extraction_status`：显式点名 = 就算已经终态也再来一次 |
| `--extract`（fetch） | 只提**本轮入库**的版本（依据 `article_observations.seen_version_id`），**不退化成** `extract_pending`：一轮采集不该顺手把历史积压全抓一遍。它**不改变** `fetch` 的退出码（那个码描述的是采集，契约已锁定），提取异常在 `payload["extraction"]["errors"]` 里 |

### 3. 真实捕获输出（fixture server，5 条版本，不为证据造数据）

夹具库：本地 `AcqServer`（`/post/full` 完整页、`/post/zh` 中文页、`/post/403`、`/post/short`），
5 条版本按 A/B/C/D/E 顺序插入，覆盖降级链四个分支。

```bash
$ export BLOG_FEEDS_BASE_DIR=/tmp/bf-evidence/repo BLOG_FEEDS_ENV=test PYTHONPATH=src
$ .venv/bin/python feed.py extract --pending --limit 2 --json --allow-private-networks
{
  "ok": true,
  "processed": 2,
  "by_status": {
    "succeeded": 2
  },
  "by_quality": {
    "L3_FULL_CONTENT": 2
  },
  "kept": 0,
  "errors": 0
}
# exit=0
# stderr（stdout 之外，含进度日志）：
# blogfeeds: 警告: --allow-private-networks 已生效 —— 私有/回环/链路本地/云元数据地址一律放行，仅限本地 fixture server（BLOG_FEEDS_ENV=test），绝不可用于生产。
# 2026-12-14T20:17:11+0800 INFO    extract.batch_done report="{'processed': 2, 'by_status': {'succeeded': 2}, 'by_quality': {'L3_FULL_CONTENT': 2}, 'kept': 0, 'errors': 0}"

$ .venv/bin/python feed.py extract --pending --limit 2 --json --allow-private-networks
{
  "ok": true,
  "processed": 2,
  "by_status": {
    "failed": 1,
    "partial": 1
  },
  "by_quality": {
    "L1_FEED_SUMMARY": 1,
    "L2_PARTIAL_CONTENT": 1
  },
  "kept": 0,
  "errors": 0
}
# exit=0

$ .venv/bin/python feed.py extract --pending --json --allow-private-networks
{
  "ok": true,
  "processed": 1,
  "by_status": {
    "skipped": 1
  },
  "by_quality": {
    "L0_TITLE_ONLY": 1
  },
  "kept": 0,
  "errors": 0
}
# exit=0

$ .venv/bin/python feed.py extract --pending --json --allow-private-networks   # 真正的空批次
{
  "ok": true,
  "processed": 0,
  "by_status": {},
  "by_quality": {},
  "kept": 0,
  "errors": 0
}
# exit=0（空批次是成功，不是错误）

$ .venv/bin/python feed.py extract --article 1 --json --allow-private-networks
{
  "ok": true,
  "processed": 1,
  "by_status": {
    "succeeded": 1
  },
  "by_quality": {
    "L3_FULL_CONTENT": 1
  },
  "kept": 0,
  "errors": 0
}
# exit=0

$ .venv/bin/python feed.py extract --article 987654 --json
{
  "ok": false,
  "error": "article_not_found",
  "article_id": 987654
}
# exit=2

$ .venv/bin/python feed.py extract --json
# exit=2（既没有 --pending 也没有 --article：argparse 互斥组必填）
```

落库结果（同一夹具库，`sqlite3` 直读，非推断）：

```text
-- article_versions（七列）
(1, '完整文章页', 'succeeded', 'L3_FULL_CONTENT', 'trafilatura', 'trafilatura@2.0.0', None, 474)
(2, '正文随 Feed 下发', 'succeeded', 'L3_FULL_CONTENT', 'feed_inline', 'feed_inline@1', None, 1500)
(3, '付费墙 403', 'failed', 'L1_FEED_SUMMARY', 'feed_inline', 'feed_inline@1', 'http_403', 6)
(4, '摘要页', 'partial', 'L2_PARTIAL_CONTENT', 'trafilatura', 'trafilatura@2.0.0', 'content_too_short', 31)
(5, '只有标题', 'skipped', 'L0_TITLE_ONLY', 'none', 'none@1', 'no_url', None)
-- 等级分布：L0_TITLE_ONLY 1 / L1_FEED_SUMMARY 1 / L2_PARTIAL_CONTENT 1 / L3_FULL_CONTENT 2
-- 状态分布：failed 1 / partial 1 / skipped 1 / succeeded 2
```

### 4. 续跑证据

续跑**没有游标表**：处理过的版本写成终态后就不再是 `not_attempted`，所以同样的 `--limit 2`
第二次调用拿到的是下一批。上面三次 `--pending` 的真实输出即证据：

| 调用 | 处理 | `by_status` | `by_quality` |
|---|---|---|---|
| 1 | 2 | `succeeded: 2` | `L3_FULL_CONTENT: 2` |
| 2 | 2 | `failed: 1, partial: 1` | `L1_FEED_SUMMARY: 1, L2_PARTIAL_CONTENT: 1` |
| 3 | 1 | `skipped: 1` | `L0_TITLE_ONLY: 1` |
| 4 | 0 | `{}` | `{}` |

三次 `--limit 2` 合计处理 5 条、没有重复、没有遗漏。测试同口径断言：
`test_extract_pending_processes_next_batches_and_is_resumable`（逐批断言
`statuses(repo)` 与 `by_*`，并断言 `acq.hits() == 3`——B 的正文随 Feed 下发，一个请求都不发）。

### 5. 绝不降级（规则 + 测试）

规则（写进 `Repository.apply_extraction` 的 docstring）：**存量版本的 `content_quality` 高于本次结果时，
只写 `extraction_attempts` 一行，版本行的 `content_text` / `content_quality` / `content_length`
（连同 `extraction_status` / `extraction_method` / `extractor_version` / `error_reason`）一律不动**——
已经有了 `L3` 全文，一次 `L1` 的失败重试不得把全文掘成摘要。等级比较按 `L0 < L1 < L2 < L3`。

例外（同一条规则的另一半，必须一起读）：`extraction_status='not_attempted'` 的行**不受**该规则保护。
那个状态意味着"还没有任何一次提取结论"，它的 `L1` 只是 0002 迁移写给旧行的**默认值**，不是内容。
若把它当成"更好的存量"，一次 `L0/skipped`（既无正文也无摘要）就永远写不进去，该行会永远停在
`not_attempted`、反复占用 `--pending` 的窗口（`ORDER BY version_id LIMIT n` 下会把后面真正待处理
的版本饿死）。夹具库的第 5 条即此例：默认 `L1` → 应用 `L0/skipped`，`content_length=NULL`。

测试：`test_no_downgrade_keeps_full_content_and_records_attempt`
（存量 `L3` + 传入 `L1/http_403` → `content_text` 仍是全文、`content_quality` 仍是 `L3`、
`extraction_status` 仍是 `succeeded`/`error_reason` 仍为空，同时 `extraction_attempts` 第 2 行
如实记录 `L1/failed/http_403`）；反方向升级由 `test_upgrade_from_summary_to_full_content_is_applied`
兜住；批次报告里 `kept` 计数由 `test_extract_pending_counts_no_downgrade_as_kept` 覆盖。

### 6. `apply_extraction` 的落库口径

| 列 | 取值 |
|---|---|
| `content_text` | `ExtractionResult.content_text`（`None` 保持 NULL；**不**用空字符串冒充"有正文"） |
| `content_quality` | `ExtractionResult.quality`（`L0`–`L3`） |
| `extraction_method` | `feed_inline` / `trafilatura` / `none` |
| `extractor_version` | 如 `trafilatura@2.0.0` / `feed_inline@1` |
| `extraction_status` | `succeeded` / `partial` / `failed` / `skipped`（由等级派生，与等级永远一致） |
| `error_reason` | `http_403` / `content_too_short` / `no_url` / `cloud_metadata_host` … |
| `content_length` | `len(content_text)`（**字符数**，与 400/1200 阈值同一口径，不是字节数） |
| `content_hash` | **不动**：那是 Feed 内容指纹（身份/版本规则的输入），重跑提取不得让它变化 |
| `extraction_attempts` | 每次调用一行；`content_hash` 记的是**抽出来的正文**的 sha256（可对比两次尝试是否抽到同一段正文），`raw_sha256` 留 NULL（本层没有响应体） |

幂等：同一份 `result` 重复应用，版本行逐字段相同、`content_hash` 不变、每次调用只多一条 attempt
（`test_apply_extraction_writes_seven_columns_and_is_idempotent`）。

### 7. 单条失败 / 取消

| 场景 | 行为 | 证据 |
|---|---|---|
| 403（付费墙形态） | 降级到摘要，`failed` + `http_403`，正文位置放摘要 | `test_per_item_failure_is_isolated_and_records_its_reason` |
| 被 URL 策略拦截（`169.254.169.254`） | `skipped` + `cloud_metadata_host`，**一个请求都不发** | 同上 |
| 回填抛异常 | 只隔离那一条（`errors += 1`），版本仍是 `not_attempted`，其余照常 | 同上 |
| 外层取消（`CancelledError`） | **整批停止**，已回填的保留、没轮到的仍是 `not_attempted`（即"取消 = 天然可续跑"） | 实现与 docstring；无自动化测试（取消必须能停住 `fetch`/`extract`，所以刻意不吞） |

### 8. 剩余风险

1. **`--pending` 没有内置上限。** 不给 `--limit` 就是"把全量 `not_attempted` 都提一遍"，每条都要真的
   抓一次页面。历史积压（legacy 导入之后可能上万条）必须靠 `--limit` 分批，P2-C 的调度要把它变成
   默认行为，而不是依赖运维记得加参数。
2. **"不降级"只比较等级，不比较内容。** 同为 `L3` 时新结果会覆盖旧结果；`L3(474 字)` 被
   `L3(400 字)` 覆盖在规则上完全允许。要不要引入"同一等级内按长度/质量择优"是 P2-C 的策略决定，
   本任务不猜。
3. **`extraction_attempts` 的 `attempt_id` 顺序 = 完成顺序。** 并发（默认 4）下它不与
   `version_id` 同序；它是日志，不是快照，读它推断批次顺序会错。批次顺序看 `version_id`。
4. **`content_length` 是字符数。** 统计磁盘/展示宽度要用 `length(content_text)` 之外的换算，
   不要把它当字节数。
5. **`fetch --extract` 不影响 `fetch` 的退出码。** 采集成功而提取全部炸掉时进程仍退 0，异常只在
   `payload["extraction"]["errors"]` 里。这是刻意保持既有退出码契约（`test_cli_contract` 锁定 4/5），
   但意味着"绿灯"不等于"提取成功"，看板必须读那段 JSON。
6. **不写 `articles.language`、不重算 `content_hash`、不产生新版本。** 提取是**就地回填**同一行版本
   （版本不可变指的是 Feed 内容维度）；正文变化不会触发版本号变化，需要"正文历史"时只能读
   `extraction_attempts`。
7. **真实网页上的抽取质量仍未测量**（沿用 Task 4-5 的剩余风险 1）。本小节的数字全部来自本进程
   fixture server。

---

## P2-B 验收

> 分支 `p2b/knowledge-foundation`，采集时 HEAD `d54d815`（本节的唯一代码改动就是它：给 P1 的
> 100 次重复导入测试补上主键稳定性断言，见 §2）。
> 本节是**计划各验收项的实跑记录**，每一行都能用表里的命令原样重跑；没跑过的项写 NOT RUN，
> 不写"应当通过"。测试全部离线（fixture server / tmp_path），不依赖公网。

### 1. 验收项逐条实跑

| 项 | 命令 | 实际输出 | 结论 |
|---|---|---|---|
| 原子迁移（BF-DB-001） | `.venv/bin/python -m pytest -q tests/test_migration_atomicity.py` | `14 passed in 0.12s` | 通过：失败语句/失败 ALTER/业务值/标记写入失败四类回滚都在，外加"两个并发迁移者各版本只应用一次"、"被改过的迁移文件被拒"、"锁库不留半截 schema" |
| 稳定身份（GUID 不变、URL 变 / 无 GUID 只靠 URL） | `.venv/bin/python -m pytest -q tests/test_db.py -k "identity_by_external_id_survives_url_change or identity_by_url_when_no_external_id"` | `2 passed, 19 deselected in 0.03s` | 通过：换 URL 复用同一 `article_id` 并累积 URL 别名；无 GUID 时按规范化 URL 命中 |
| 身份冲突处理（BF-ID-001） | `.venv/bin/python -m pytest -q tests/test_identity_conflict.py` | `13 passed in 0.66s` | 通过：多键指向不同文章 → 不覆盖/不合并/不删除，只留证据（当轮汇总 + `article_identity_conflicts` 持久行），且不影响同批其余条目与另一个源 |
| 缺失身份处理（G35） | `.venv/bin/python -m pytest -q tests/test_missing_identity.py` | `13 passed in 0.92s` | 通过：连跑三轮只标题的条目 `articles` 计数不变，跳过计入 `skipped_no_identity`，且不按标题判重 |
| 版本不可变 | `.venv/bin/python -m pytest -q tests/test_db.py::test_content_change_creates_new_version` | `1 passed in 0.04s` | 通过：v1→v2 后版本表是 `[1, 2]`，`versions[0].summary` 仍是 `v1`（旧行未被改写） |
| 内容回退 A→B→A | `.venv/bin/python -m pytest -q tests/test_db.py::test_content_revert_reuses_existing_version` | `1 passed in 0.04s` | 通过：版本仍是 `[A, B]` 两行，`current_version_id` 指回第 1 行，观察记录 3 条，`integrity_check()==ok` |
| 正文提取 + 质量分级 + 技术结构保留（code / table / LaTeX / 中文） | `.venv/bin/python -m pytest -q tests/test_extraction.py tests/test_html_blocks.py tests/test_quality.py` | `44 passed in 7.39s` | 通过：`test_extracted_page_keeps_code_table_and_latex`、`test_technical_structure_survives_end_to_end`、`test_chinese_content_survives_without_mojibake` 全绿；结构块层面 17 条（含脚本/事件属性被丢弃、代码缩进逐字保留、`max_chars` 是硬预算） |
| 提取时的安全 URL 抓取（被策略拦截 → `skipped` 且**一个请求都不发**） | `.venv/bin/python -m pytest -q tests/test_extraction.py -k "policy_blocked or private_url"` | `2 passed, 15 deselected in 1.10s` | 通过：`test_policy_blocked_fixture_url_issues_no_request` 断言 `acq.hits() == 0`（请求计数为 0，不是"发了但被拒"）；`169.254.169.254` → `skipped` + `cloud_metadata_host` |
| 同上，流水线层 | `.venv/bin/python -m pytest -q tests/test_extraction_pipeline.py -k per_item_failure` | `1 passed, 12 deselected in 0.63s` | 通过：一条被拦截只隔离那一条，其余照常回填 |
| legacy 迁移幂等 + `legacy/` 清单完整性 | `.venv/bin/python -m pytest -q tests/test_legacy_import.py tests/test_legacy_assets.py` | `26 passed in 1.75s` | 通过：真实 `legacy/` 树二次导入 0 新增、`combined` 重复条目只计数不插入、`legacy/` 树导入前后逐字节一致、`MANIFEST.json` 的 sha256 比对通过 |
| legacy 幂等（真实库复跑，只读） | `.venv/bin/python feed.py migrate legacy --dry-run --json` | `"records_discovered": 416, "records_accepted": 207, "records_imported": 0, "versions_inserted": 0, "records_deduplicated": 208, "records_skipped": 1` | 通过：真库已导入 207 条后再跑，**新增 0 篇 / 0 版本** |
| 存量身份只读审计 | `.venv/bin/python feed.py articles audit-identity --json` | `"total_articles": 207, "unstable_articles": 0, "read_only": true` | 通过：无身份不稳定存量（G35 修复后入库的 207 条都可解析） |
| `legacy/` 未被本次工作改动 | `git status --short legacy/` | （无输出） | 通过 |
| **100× 同 Feed 导入** | `.venv/bin/python -m pytest tests/test_db.py::test_duplicate_import_100_times_is_stable -v` | `tests/test_db.py::test_duplicate_import_100_times_is_stable PASSED` / `1 passed in 0.03s` | 通过：1 篇文章 / 1 个版本 / 1 条观察 / 2 条身份，且 `article_id`、`version_id`、`content_hash` 与第 1 次导入逐字相同（见 §2） |

### 2. 100× 同 Feed 导入：这一步补了一条断言

P1 的 `tests/test_db.py::test_duplicate_import_100_times_is_stable` 原先**只断言行数**
（`articles==1`、`article_versions==1`、`article_observations==1`、`article_identities==2`）。
"行数不变"不等于"还是同一行"：只要旧行被删掉重建，行数照样是 1，但外部引用（导出、书签、
`current_version_id`、`extraction_attempts`）全部指向已经消失的 id。本任务因此**补了一条主键稳定性断言**
（本次唯一的代码改动就是这一处测试断言，`src/` 一个字未动）：

```python
def _identity_snapshot(db: Database) -> tuple:
    """取文章/版本的主键与内容指纹，用来断言"重复导入不改写既有行"。"""
    rows = db.conn.execute(
        "SELECT a.article_id, v.version_id, v.content_hash"
        " FROM articles a JOIN article_versions v ON v.article_id = a.article_id"
        " ORDER BY a.article_id, v.version_id"
    ).fetchall()
    return tuple(tuple(row) for row in rows)

    ...
    repository.ingest_source("run-1", "s1", [candidate()])
    # 首次导入之后的主键就是"既有实体"：后续 99 次必须复用它们，不得重建。
    after_first = _identity_snapshot(db)
    for _ in range(99):
        repository.ingest_source("run-1", "s1", [candidate()])
    ...
    # 100 次导入后 article_id / version_id / content_hash 与第 1 次完全一致
    assert _identity_snapshot(db) == after_first
```

真实取值（同一逻辑，独立脚本跑出来，非断言信息）：

```text
after 1st import : ((1, 1, '289b77ed6c0c2ae764f049e3d96091f008e7cca8cd4e4e43f5529866a4b1787c'),)
after 100 imports: ((1, 1, '289b77ed6c0c2ae764f049e3d96091f008e7cca8cd4e4e43f5529866a4b1787c'),)
counts           : {'articles': 1, 'article_identities': 2, 'article_versions': 1, 'article_observations': 1}
identical        : True
```

断言不是恒真（对照实验，同一脚本）：插入一篇**真正不同**的文章
（`external_id="guid-2"`, `url=.../b`）后 `_identity_snapshot` 变化为
`((1,1,...), (1,3,...), (2,2,...))`，即 `changed snapshot: True`——它能区分"复用旧行"与"重建新行"。

### 3. 门禁（本树实跑）

```text
$ .venv/bin/python -m pytest -q
530 passed in 104.90s (0:01:44)

$ .venv/bin/ruff check . && .venv/bin/ruff format --check . && .venv/bin/mypy
All checks passed!
93 files already formatted
Success: no issues found in 50 source files

$ .venv/bin/python scripts/reproduce_p0.py
合计 10 项：PRESENT=0  ABSENT=10  BLOCKED=0
结论: 全部 P0 缺陷 ABSENT

$ .venv/bin/python scripts/mutation_check.py
变异验证通过：9 项缺陷全部能被对应回归测试捕获

$ bash scripts/verify_p2b0.sh 2>&1 | tail -4
[OK] 全新库 integrity_check()==ok 且 foreign_key_check()==[] exit=0
[OK] gitleaks（工作树）                                  exit=0
[NOT-RUN] CI（gh run view，未提供 GH_RUN_ID）                exit=-
gate result: PASS
```

`verify_p2b0.sh` 会重写 `docs/evidence/P2/critical-hardening-gate.md`（头部写死分支/HEAD）。
跑完已 `git checkout --` 还原，不把 P2-B 的 HEAD 写进 P2-B.0 的证据里；G2-B0 的校验口径未改动。
CI 项仍是 **NOT RUN**（未提供 `GH_RUN_ID`，gotchas G43）——`gate result: PASS` 不含 CI。

### 4. 未完成：Task 8 冻结评测集（延后到 P2-C 真实源审计之后）

**结论：Task 8 未做，且不在 P2-B 本轮补做。** 原因不是"没时间"，是**素材还不存在**：

* 本地库实测（`feed.py stats --json`）：`articles = 207`、`article_versions = 207`、
  `article_observations = 414`，**全部来自 Task 6 的 legacy Markdown 导入**
  （`extraction_method = legacy_markdown` × 207、`content_quality = L1_FEED_SUMMARY` × 207、
  `extraction_status = not_attempted` × 207、`content_text` 非空行数 = 0、`language` 全为 `NULL`）。
* Task 8 要的行是 `{"article_id","version_id","url","language","expected_quality","has_code","has_math","has_table","notes"}`，
  其中 `has_code / has_math / has_table` 只能来自**真实抓取 + 真实提取**的结构块，
  `expected_quality` 必须人工核对真实正文。legacy 导入的 L1 行没有正文、没有结构信息、
  没有语言标注，用它生成的"评测集"只能靠猜——那正是要求禁止的伪造评测数据。
* 因此 Task 8 移到 **P2-C 真实源审计（`2026-12-11-p2c-retrieval-reliability.md` Task 9 Step 6/6b）
  之后**：先让真实 92 源采集 + `extract --pending` 跑出真实正文，再从真实库里选 20–50 篇标注。
* 本轮**没有**创建 `evaluation/extraction_set.jsonl`，也没有创建 `scripts/build_extraction_eval_set.py`
  （一个没有数据源可跑的脚本只会变成占位代码）。计划文件里已写下这条"实施记录"。
