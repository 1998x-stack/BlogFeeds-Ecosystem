# AGENT_HANDOFF

> 给"从零接手本仓库"的 Agent。读完这一份即可开始工作，无需历史对话。
> 只读一节的话：读 §2 与 §9。

---

## 1. 这是什么

`BlogFeeds-Ecosystem`：抓取 **92 个独立技术博客**的 RSS/Atom，
生成每源摘要与每日合并产物，并把文章**增量**写入 SQLite。

当前状态：**P0（工程基线）、P0.5（移除 ClashX）、P1（可靠采集引擎）、P2-A（仓库治理）、
P2-B.0（关键加固，Gate **G2-B0 PASS**）、P2-B Task 1–7（身份/版本/正文提取/legacy 导入）均已完成**；
P2-B 的 **Task 8（冻结评测集）刻意延后**到 P2-C 真实源审计之后（原因见 §7b）；下一步是 P2-C。

---

## 2. 五分钟上手

```bash
cd BlogFeeds-Ecosystem
uv sync --locked --extra dev        # 锁定依赖，含开发工具
.venv/bin/python feed.py doctor --json     # 自检（配置/DB/可写性）
.venv/bin/python -m pytest -q              # 全量 pytest（当前 530 passed，取自 docs/evidence/P2/knowledge-evaluation.md §「P2-B 验收」），全离线
.venv/bin/python feed.py sources validate --json   # 92 源，ok
.venv/bin/python feed.py fetch --limit 3           # 真实抓 3 个源（需要网络）
.venv/bin/python feed.py stats --json              # 数据库统计
```

常用命令
```bash
# 质量门禁
.venv/bin/ruff check . && .venv/bin/ruff format --check . && .venv/bin/mypy
.venv/bin/python -m pytest -q

# 采集
.venv/bin/python feed.py fetch                      # 全量（并发 8）
.venv/bin/python feed.py fetch --source simonwillison-net
.venv/bin/python feed.py fetch --retry-failed        # 只重试历史失败的源
.venv/bin/python feed.py fetch --no-raw              # 不保存原始响应

# 查询
.venv/bin/python feed.py runs list --json
.venv/bin/python feed.py runs show <RUN_ID> --json
.venv/bin/python feed.py articles list --new --run <RUN_ID> --json
.venv/bin/python feed.py sources health --json       # 每源状态/连续失败
.venv/bin/python feed.py export --format markdown

# 正文提取与历史导入（P2-B）
.venv/bin/python feed.py extract --pending --limit 20 --json   # 按队列提正文（需公网）
.venv/bin/python feed.py extract --article <ARTICLE_ID> --json  # 只重提这一篇的当前版本
.venv/bin/python feed.py fetch --extract                        # 只提本轮入库的版本
.venv/bin/python feed.py migrate legacy --dry-run --json        # 历史 Markdown 导入（幂等，先看报告）
.venv/bin/python feed.py migrate legacy                         # 真跑（不伪造发布时间）
.venv/bin/python feed.py articles audit-identity --json         # 只读审计身份不稳定的存量行

# 验收与证据
bash scripts/verify_p1.sh                 # 生成 docs/evidence/regression-results.md
.venv/bin/python scripts/reproduce_p0.py  # P0 缺陷探针，期望 10/10 ABSENT
.venv/bin/python scripts/mutation_check.py# 变异验证，期望 9/9
.venv/bin/python scripts/live_audit.py    # 真实 92 源审计（手动，需要网络）
.venv/bin/python scripts/benchmark.py     # 基准与故障注入
```

---

## 3. 代码地图

| 我要… | 改这里 |
|-------|--------|
| 改"什么算成功" | `src/blogfeeds/acquisition/feedparse.py`（**唯一**判定） |
| 改采集编排/并发/重试循环 | `src/blogfeeds/acquisition/service.py` |
| 改 HTTP 行为（重定向/超时/大小） | `src/blogfeeds/acquisition/async_http.py` |
| 改 SSRF 规则 | `src/blogfeeds/domain/url_policy.py` |
| 改退避策略 | `src/blogfeeds/acquisition/retry.py` |
| 改文章规范化（URL/时间） | `src/blogfeeds/acquisition/normalize.py` |
| 改"采集 + 入库"的编排 | `src/blogfeeds/application/fetch_service.py` |
| 改数据库结构 | `src/blogfeeds/storage/migrations/`（新增 `NNNN_*.sql` + 同名 `down/NNNN_*.down.sql`，**不要改已应用的**；当前最新是 `0002_article_content.sql`） + `docs/DATA_MODEL.md` |
| 改文章身份/版本规则 | `src/blogfeeds/storage/repository.py` + `src/blogfeeds/domain/identity.py` + ADR-003 |
| 改内容等级判定 | `src/blogfeeds/domain/quality.py`（L0–L3 唯一口径，见 §7b） |
| 改正文提取（HTML→块 / 降级链） | `src/blogfeeds/processing/html.py`、`src/blogfeeds/processing/extract.py` |
| 改提取流水线（回填/不降级/续跑） | `src/blogfeeds/application/knowledge_service.py` + `src/blogfeeds/cli.py`（`extract`） |
| 改 legacy Markdown 导入 | `src/blogfeeds/application/legacy_import.py` + `src/blogfeeds/cli.py`（`migrate legacy`） |
| 改旧 Markdown 产物（combined/index） | `src/blogfeeds/legacy_pipeline/{combined,index}.py` |
| 加/改信源 | `config/sources.yaml`（唯一权威；用迁移脚本生成，见 §5） |
| 加配置项 | `src/blogfeeds/domain/config.py` + `.env.example`；采集参数改 `config/acquisition.yaml` |
| 加 CLI 子命令 | `src/blogfeeds/cli.py`（注册）+ `cli_fetch.py` / `cli_sources.py`（实现） |

依赖方向：`domain/{models,errors}` ← `domain/{config,sources,url_policy}` / `runtime/logging` /
`storage/*` ← `acquisition/*` ← `application/*` / `legacy_pipeline/*` ← `cli*.py`。
**禁止反向依赖**；`domain/models` 与 `domain/errors` 不得导入项目内其他模块。
包结构与依赖表见 `docs/ARCHITECTURE.md` §1–§2。

---

## 4. 不可违反的约定

1. `feed.py` 必须保持为可用入口（`python3 feed.py ...`）。
2. 不得删除、修改 `legacy/` 下的历史资产（`sources/<folder>/index.md`、`Daily/*.md`、
   `feeds.opml`、`index.json`、`combined_raw_*.md`）；`legacy/MANIFEST.json` 的 sha256
   比对由 `tests/test_legacy_assets.py` 守住。
   92 个 `crawler.py` **已在 P2-A 删除**（重复实现、0 引用），不得加回来
   （守卫：`tests/test_legacy_assets.py`、`docs/evidence/P2/crawler-removal.json`）。
3. 判定"成功/失败"只能通过 `FetchStatus`，禁止再引入 `len(content) > N` 之类启发式。
4. 所有出站请求必须经过 `UrlPolicy`，**重定向每一跳都要重新校验**。
5. `run_date` / `discovered_at` 必须显式传递；禁止模块级"导入时求值的时间常量"。
6. 写库必须走 `Repository`（单写者、单事务）；禁止在并发路径里直接 `conn.execute` 写入。
7. 收到非法 Feed **不得**写入新 ETag（见 gotchas G25）。
8. 内容指纹不得包含 `discovered_at`（G27）。
9. 凭据类配置一律不引入；系统当前不需要任何凭据。
10. 改 schema 必须新增迁移文件（不要改历史迁移）+ 更新 `docs/DATA_MODEL.md`。
11. 改采集行为必须先改 `docs/ACQUISITION_SPEC.md`。

---

## 5. 加 / 改信源

```bash
# 1) 直接改唯一权威配置（也可用迁移脚本从历史资产重新生成，幂等）
#    config/sources.yaml 的字段见 docs/DATA_MODEL.md §1
python3 feed.py sources list                     # 看现有条目与写法
# 2) 需要交换格式（OPML）时导出到任意路径（legacy/ 只读，不写）
python3 feed.py sources export-opml --out /tmp/feeds.opml
# 3) 由历史资产重新生成权威配置（幂等）
python3 scripts/migrate_sources.py --dry-run     # 先看报告（冲突会显式列出）
python3 scripts/migrate_sources.py --write
# 4) 校验
python3 feed.py sources validate --json
# 5) 若要改指纹断言，测试会提示
python3 -m pytest tests/test_sources.py -q
```

---

## 6. 验证是否真的完成（不要只看测试通过）

```bash
bash scripts/verify_p1.sh          # 逐条记录真实退出码
.venv/bin/python scripts/reproduce_p0.py    # 期望 "全部 P0 缺陷 ABSENT"
.venv/bin/python scripts/mutation_check.py  # 期望 "9/9"
gitleaks dir . --config .gitleaks.toml --redact --exit-code 1   # 期望 exit 0
.venv/bin/python feed.py doctor --json      # 期望 ok=true
```

**没有实际运行就不能声称通过**；未运行的项写 **NOT RUN**。

> P2-B.0 的门是 `bash scripts/verify_p2b0.sh`（四个回归套件 + 上列全部检查 + “本阶段未新增迁移编号”自证），
> 机器输出写入 `docs/evidence/P2/critical-hardening-gate.md`，结论在
> `docs/evidence/P2/critical-hardening.md` §「Gate G2-B0」。
>
> **状态：`G2-B0 PASS`**（2026-12-14，实测 HEAD `a7c18ca`；提交范围 `106b44f`..`a7c18ca`
> ＝ 四个加固修复 + 机器门）。CI 项在该次采集里是 **NOT RUN**（无 Run ID，gotchas G43）——不要把它读成 CI 绿。
> 因此 **P2-B 的 HTML 正文提取（Task 4 / 5 / 7，`--extract`）现在可以开工**；反过来，若改动让
> “本阶段未新增迁移编号”或 `tests/test_p2b0_gate.py` 的任何一条自证失效（例如新增 `0002` 却没同步
> 期望集合），G2-B0 的结论也随之作废。

---

## 7. 当前已知限制

“归属”列写**计划文件 + 任务号**，不写阶段代号 —— `P2` 这种写法曾经让四项工作无人承接：

| 限制 | 影响 | 归属（计划 + 任务） |
|------|------|------|
| 真实覆盖率 76/92（DIRECT） | 16 个源不可达：6 timeout / 4 连接错误 / 3 DNS / 2 404 / 1 malformed | `2026-12-11-p2c-retrieval-reliability.md` **Task 9 Step 5**（`scripts/live_audit.py` 复测，只承诺如实记录，不承诺一定提高） |
| 无熔断 | 连续失败源每轮仍会尝试（可用 `--retry-failed` 聚焦） | `2026-12-11-p2c-retrieval-reliability.md` **Task 9** |
| raw 目录无保留策略 | 持续增长 | `2026-12-11-p2c-retrieval-reliability.md` **Task 9**（`feed.py raw gc`，默认 dry-run） |
| 只存 Feed 摘要，不抓正文 | 无法做全文检索（正文已能提，见 §7b；但**真实网页**上的抽取质量仍未测量） | `2026-12-11-p2c-retrieval-reliability.md` **Task 4**（FTS5，前置是 P2-B 已交付的正文列）；质量测量归 **P2-C Task 9 Step 6/6b** |
| `connect_timeout_seconds` 未单独生效 | 由总超时覆盖 | `2026-12-11-p2c-retrieval-reliability.md` **Task 9** |
| Retry-After 的 HTTP-date 形式未解析 | 按退避处理 | `2026-12-11-p2c-retrieval-reliability.md` **Task 9** |
| ~~只有标题、既无 GUID 也无链接的条目每轮重复入库~~（见 gotchas [G35](gotchas.md)） | **FIXED_VERIFIED**（P2-B Task 2，commit `bc52106`）：`IncompleteIdentityError` → 跳过并计 `skipped_no_identity`，`articles` 不再增长；遗留是“跳过的条目会永远跳过”与“旧存量不自动清理”（均为人的决定） | `2026-12-11-p2b-knowledge-foundation.md` **Task 2**（已落地，`tests/test_missing_identity.py`） |
| ~~DNS 校验与实际连接之间的 TOCTOU~~（见 gotchas [G36](gotchas.md)） | **FIXED_VERIFIED**（Gate G2-B0）：解析结果钉进 session 级 `PinnedResolver`，每跳重解析；残余风险只有“注入的外部 session 若 connector 不同源”与“代理侧解析” | `2026-12-11-p2b0-critical-hardening.md` **Task 2**（已落地，`tests/test_dns_binding.py`） |
| ~~`Settings.http_proxy` 对入库路径完全无效~~（见 gotchas [G38](gotchas.md)） | **FIXED_VERIFIED**（Gate G2-B0）：入库路径 DIRECT only，`http_proxy` 非空即退出码 3 显式报错；**没有**“代理也能用”的实现 | `2026-12-11-p2b0-critical-hardening.md` **Task 2**（已落地，`tests/test_dns_binding.py::test_http_proxy_on_ingest_path_is_an_explicit_error`） |
| `per_host_concurrency` 只认配置里的主机（见 gotchas [G37](gotchas.md)） | 跳过 CDN 后该主机并发峰值可超配 | **P2-C Task 10**（待实现） |
| >5 MiB 的合法 Feed 被报成 `POLICY_BLOCKED` 且永不重试（见 gotchas [G39](gotchas.md)） | 大源静默永久失败，还会被统计成“策略拒绝”，带偏排障 | **P2-C Task 10**（待实现） |
| 整轮被预算取消时退出码是 4（见 gotchas [G40](gotchas.md)） | 调度脚本会把主动放弃当成源故障 | **P2-C Task 10**（待实现） |
| 没有任何东西报告“孤儿 raw 对象”（见 gotchas [G41](gotchas.md)） | 崩溃留下的文件占空间且无报告 | `2026-12-11-p2c-retrieval-reliability.md` **Task 6**（`db check` 加 `raw_orphans`） |
| CI 的 4 个 action 仍走 Node 20 弃用路径（`actions/checkout@v4`、`astral-sh/setup-uv@v5`、`gitleaks/gitleaks-action@v2`、`actions/upload-artifact@v4`） | 目前只有 `warning` 级注解，不影响结论；GitHub 停止强制升级后这些 job 会直接变红 | 无计划归属（维护动作：升级 action 版本，见 [`evidence/ci-run.md`](evidence/ci-run.md) §4） |
| 历史仍含旧凭据值 | 集成已下线；轮换待所有者确认 | 人工 |

**CI 已在 GitHub Actions 实跑并通过**（2026-12-14，run `49240886926`，分支 `p2a/repository-governance`，
HEAD `dda104f`，10/10 job `success`）——逐 job 结论、可复验命令与"这次运行证明了什么/没证明什么"
见 [`evidence/ci-run.md`](evidence/ci-run.md)。

完整清单见 `docs/gotchas.md`（条目以文件内 G 编号为准）与 `docs/phases/P1.md` §7。

---

## 7b. P2-B 知识基础：交付了什么、还差什么

计划：[`2026-12-11-p2b-knowledge-foundation.md`](superpowers/plans/2026-12-11-p2b-knowledge-foundation.md)。
验收实跑记录（逐项命令 + 真实输出）：
[`evidence/P2/knowledge-evaluation.md`](evidence/P2/knowledge-evaluation.md) §「P2-B 验收」；
迁移侧口径：[`evidence/P2/migration-report.md`](evidence/P2/migration-report.md)。

**已完成（Task 1–7，全量 `pytest -q` = 530 passed）**

| 任务 | 交付 | 关键不变量 |
|---|---|---|
| Task 1 | `domain/quality.py`：`ContentQuality` L0–L3 + `classify_quality` | 等级表达**覆盖度**，不表达真实性；`truncated=True` 一律压到 `L2`；只有摘要永远是 `L1` |
| Task 2 | `domain/identity.py` + `IncompleteIdentityError`；G35 修复；`articles audit-identity` | 标题**从不**参与身份判定；身份不完整→跳过并计数，不建行 |
| Task 3 | 迁移 **`0002_article_content.sql`**（`applied_versions() == [1, 2]`）+ 回滚脚本 + checksum | 一个迁移不能给自己写 checksum；`0001` 字节未改；升级不丢 `article_id`/`version_id` |
| Task 4 | `processing/html.py`：安全 HTML → 结构化块 | 丢脚本/事件属性；保留 code（缩进逐字）/table/LaTeX/中文；`max_chars` 是硬预算 |
| Task 5 | `processing/extract.py`：`feed_inline` > `trafilatura` > 降级链 | **从不自己发 HTTP**：一律经 `AsyncHttpClient`（受 `UrlPolicy` + G36 钉住约束）；被拦截→`skipped` 且**零请求** |
| Task 6 | `application/legacy_import.py` + `migrate legacy` | 幂等（真库复跑新增 0）；`combined` 重复条只计数不插入；**不伪造发布时间**；`legacy/` 字节不变 |
| Task 7 | `extract_pending` / `extract_article` / `extract_ingested` + `extract --pending/--article`、`fetch --extract` | 就地回填七列，**不产生新版本**；不降级（旧等级更高则保留）；取消即天然可续跑 |

**内容质量规则（唯一口径，别再引入第二套）**：

| 条件（按顺序命中） | `content_quality` |
|---|---|
| 正文空白 + 有非空摘要 | `L1_FEED_SUMMARY` |
| 正文空白 + 无摘要 | `L0_TITLE_ONLY` |
| 正文非空 + `truncated=True` | `L2_PARTIAL_CONTENT` |
| 正文非空 + `extractor ∈ {None, feed_inline}` | `L3_FULL_CONTENT` |
| 其余提取器 + `len(content_text) >= 400` | `L3_FULL_CONTENT` |
| 其余提取器 + 长度 < 400 | `L2_PARTIAL_CONTENT` |

`extraction_status` 由等级派生（`succeeded`/`partial`/`failed`/`skipped`/`not_attempted`），两者永远一致；
“长”不等于“完整”，`L3` 必须有真实理由。详细判据与反例见证据文件 §「P2-B Task 1-2」§2。

**还差什么（不要当成已完成）**

| 项 | 现状 | 归属 |
|---|---|---|
| **Task 8 冻结评测集**（20–50 篇真实文章，P3 复用） | **未完成，刻意延后**：库里 207 篇文章全部来自 legacy Markdown 导入（无正文/无结构块/无语言标注），而 Task 8 要求真实数据，不允许造 | `2026-12-11-p2c-retrieval-reliability.md` **Task 9 Step 6b**（92 源审计 + `extract --pending` 产出真实正文后选样标注）。本轮**没有**创建 `evaluation/extraction_set.jsonl` |
| 真实网页上的抽取质量 | **未测量（NOT RUN）**：现有数字全部来自进程内 fixture server | 同上（Step 6/6b） |
| `--pending` 无内置上限 | 不给 `--limit` 就是全量重抓；legacy 导入后可能有上万条积压 | P2-C 的调度把分批变成默认行为 |
| 同一等级内不择优 | 同为 `L3` 时新结果覆盖旧结果（不比长度/质量） | P2-C Task 11：不可变正文快照及当前投影（待实现） |

---

## 8. 安全红线

* 不引入任何凭据类配置；系统当前**不需要**凭据。
* 不要放宽 `UrlPolicy` 默认值；测试放行只能用 `allowed_hosts`，或
  `--allow-private-networks` + `BLOG_FEEDS_ENV=test`（缺标记即退出码 2）。
* 不要把 `data/` 或 `*.db` 提交进仓库。
* 提交前跑 `gitleaks protect --staged --config .gitleaks.toml`。

---

## 9. 你现在应该做什么

**刚接手**：
1. `git log --oneline -8` 看清最近的提交；
2. `bash scripts/verify_p1.sh` 确认基线仍绿；
3. 读 `docs/ROADMAP.md` 的下一阶段（P2）。

**被要求做 P2（知识基础 / 检索可靠性）**：
1. 先读本文件 §11、新产品规格与 `docs/superpowers/specs/2026-12-11-p2-p3-design.md` §4（决策 D-01..D-11）
   与 `docs/ACQUISITION_SPEC.md`、`ADR-002`；
2. 保持 `reproduce_p0.py` 与 `mutation_check.py` 全绿；
3. 真实网络改动必须在 `live_audit.py` 里留下前后对比数据。

**被要求修 bug**：
1. 先在测试里**复现**（红）；
2. 再改代码（绿）；
3. 在 `scripts/mutation_check.py` 加一条变异，证明测试能抓住它。

---

## 9b. 下一阶段（P2 / P3）的入口

| 文件 | 作用 |
|------|------|
| `docs/superpowers/specs/2026-12-11-p2-p3-design.md` | P2+P3 设计规格（11 条关键决策 D-01..D-11） |
| `docs/superpowers/plans/README.md` | 8 份实施计划索引 + 强制顺序 |
| `docs/superpowers/plans/2026-12-11-p2a-*.md` | 仓库治理与 legacy 安全迁移 |
| `docs/superpowers/plans/2026-12-11-p2b0-*.md` | **P2-B.0 关键加固**（门控阶段，Gate **G2-B0**）：迁移原子性+checksum、DNS 钉住、身份冲突、run 恢复 |
| `docs/superpowers/plans/2026-12-11-p2b-*.md` | 知识基础（身份/版本/正文提取/legacy 导入）——Task 1–7 已交付，Task 8 延后到 P2-C Task 9 Step 6b |
| `docs/rasks-p2-p3.prompt` | 需求原文（**未跟踪**，不要提交） |

**顺序是硬的**：`P2-A → P2-B.0 → P2-B → P2-C → G2`。P2-B.0 是一个**有自己计划文件的门控阶段**，
而不是“P2 里的一项工作”：G2-B0 未 PASS 前，P2-B 的 HTML 正文提取（Task 4/5/7）不开工。
G2-B0 已 PASS，P2-B Task 1–7 也已交付；**当前入口是 P2-C**（待 P2-C Task 9 Step 6 的真实源审计
跑完才有 Task 8 的评测集素材，见 §7b）。

**开始 P2 前必读**：spec §4（决策）与 §11（待确认问题 Q1–Q5）。

## 10. 关键文件速查

| 文件 | 作用 |
|------|------|
| `docs/DEVELOPMENT.md` | 安装/运行/测试/数据目录/故障排查（先读这份） |
| `docs/ACQUISITION_SPEC.md` | 采集行为规范（状态机/并发/重试/SSRF/规范化） |
| `docs/DATA_MODEL.md` | 文件 + SQLite 的全部数据契约 |
| `docs/ARCHITECTURE.md` | 包结构、依赖方向、设计决策 |
| `docs/SECURITY.md` | 资产、信任边界、威胁模型、凭据处置 |
| `docs/gotchas.md` | 陷阱清单（条目以文件内 G 编号为准，不在此处计数） |
| `docs/archive/` | 被取代的历史文档（带 banner，只作记录，不追改） |
| `docs/phases/P1.md` | P1 交付报告（Gate G1 逐条核对） |
| `docs/adr/ADR-001..003` | ClashX 移除 / HTTP 客户端 / SQLite 决策 |
| `docs/evidence/` | 真实命令、退出码、真实审计与基准 JSON |
| `scripts/verify_p1.sh` | 一键验收 |


## 独立复审补充（基线 c8bbd2c）

- G45 事务中断/嵌套 BEGIN 回滚修正：见 gotchas 与本次回归测试，实际状态以对应 CI 为准。
- G37/G39/G40 已分配 P2-C Task 10；Task 11 补不可变正文快照、结构块、原文 hash/来源及保守质量判定（G46/G47）。两任务均未实现，不得标记 G2 PASS。
- Task 11 在 Task 4 前，Task 10 在 Task 9 Step 6 前；冻结真实评测集后才执行最终检索评测，Task 8 Gate G2 最后执行。

## 11. 2026-12-15 产品方向（现行优先级）

先完成 P2-C/G2。九轮访谈确认工程复用优先、L2 抽象边界、Opportunity Database 首页、F/E/C 三类知识、成熟市场 Micro SaaS（人民币 5,000–30,000 元/月目标，非预测）、广度候选+精选研究。读 [PRD](PRD.md)、[产品规格](OPPORTUNITY_ENGINE_SPEC.md)、[新版实施计划](superpowers/plans/2026-12-15-p3-p5-opportunity-engine.md) 与 [DATA_MODEL](DATA_MODEL.md) §8。P3-C 改为资产/模式，旧 API 归 P3-D；P4 才启用外部研究。P2 仍无需凭据；P3-A 用户显式配置 BLOG_FEEDS_LLM_*，key/base URL 模板空，禁止泄露；§4/§8 的无凭据规则适用 P2 及此前，不禁止未来 P3 的明确配置。P2-C Task1 → Task11 → Task4 迁移分别 0003/0004/0005。G2 尚未通过。

## 12. P2-C Task 1 实施记录

新增 0003_jobs_and_fts.sql（仅 jobs），校验状态、尝试次数、租约字段和终态时间的一致性；幂等键按 job_type 唯一。SQL 独立 SQLite 3.46.1 实验已执行，迁移前无 jobs，迁移后合法生命周期、10 类非法更新拒绝、幂等唯一性及 integrity/FK 通过。该实验不是全仓库测试；CI 以本 PR 实际结果为准。下一任务 Task11：不可变快照（0004）。JobQueue/Worker 尚未实现，G2 NOT COMPLETE。

## 13. P2-C Task11 实施交接

Task1 PR #6 已合并（296c594）。本分支增加0004、不可变快照/块/当前投影、旧库回填、attempt 关联、Unicode 证据验证、显式 Feed content 与保守 L3 判定。网页完整性未知默认 L2，旧 L3 复核降级并保留原尝试记录；长摘要绝不认作全文。真实评测仍归 Task9 Step6b，备份恢复完整产品/FTS 投影仍归 Task4/5，G2 NOT COMPLETE。CI 未确认不得合并。下一步 Task2/3 的 guarded commit 必须把业务写和租约检查放同事务（当前快照 helper 已接受调用者事务）。
