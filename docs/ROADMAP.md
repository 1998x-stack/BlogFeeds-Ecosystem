# ROADMAP

> 原则：**Better, not bigger.** 每个阶段都要有可验证的 exit gate；Gate 未通过不得进入下一阶段。
> 每个"已完成"都必须有对应的证据文件；没有证据的项写"未开始"。

## Phase 0 — 工程基线（已完成）

可复现构建（`pyproject.toml` + `uv.lock`）、强类型配置与稳定退出码、统一 Feed 状态判定、
原子写、结构化日志、缺陷探针、变异验证、CI（secret-scan / ruff / mypy / pytest / CLI 契约）。
9 个 P0 缺陷全部修复并留下红-绿证据。

证据：`docs/phases/P0.md`、`docs/evidence/gate-commands.md`、`scripts/reproduce_p0.py`。

**CI 状态：已验证**——2026-12-14 在 GitHub Actions 实跑并通过（run `49240886926`，
10/10 job `success`）。逐 job 结论与可复验命令见 [`docs/evidence/ci-run.md`](evidence/ci-run.md)。

## Phase 0.5 — 移除 ClashX（已完成）

节点轮换能力连同凭据读取路径整体下线，默认网络模式为 DIRECT。

证据：`docs/phases/P0.5.md`、`docs/adr/ADR-001-remove-clashx.md`、`docs/SECURITY.md` §4。

## Phase 1 — 采集引擎与持久化（已完成）

有界并发（全局 8 / 每主机 2）+ 指数退避 + ETag/304 条件请求 + 逐跳 SSRF 校验；
文章以 `articles`/`article_versions` 增量入库（单写者事务）；`blogfeeds fetch` 等子命令。

实测：并发 8 下 200ms 延迟场景 7.8× 加速；真实 92 源覆盖率 **76/92**（DIRECT）。

证据：`docs/phases/P1.md`、`docs/evidence/{live-source-audit,benchmark-results}.json`、
`docs/evidence/regression-results.md`、`docs/ACQUISITION_SPEC.md`。

## Phase 2 — 知识基础与检索可靠性（计划中）

| 子阶段 | 范围 | 状态 |
|--------|------|------|
| P2-A | 仓库治理 + 历史资产安全迁移（`legacy/` 受版本控制、子包化、文档收敛） | **进行中** |
| **P2-B.0** | **关键加固（Gate G2-B0）**：迁移原子性 + checksum、DNS 解析与连接绑定、文章身份冲突、入库失败恢复 | **已完成（G2-B0 PASS）** |
| P2-B | 身份/版本完善、正文提取（Trafilatura + 降级链）、legacy Markdown 导入、冻结评测集 | **Task 1–7 已完成**（`pytest -q` 530 passed，迁移 `0002`）；**Task 8 冻结评测集延后**：库内 207 篇均为 legacy 导入（无正文/结构块/语言），Task 8 要求真实数据，不允许伪造 → 改由 P2-C Task 9 Step 6b 承接 |
| P2-C | Job Queue、FTS5 检索、备份/恢复、基准、采集可靠性四项（熔断 / 连接超时 / `Retry-After` HTTP-date / raw 保留） | 未开始 |

**P2-B.0 是一个门控阶段，有自己的计划文件**（[计划](superpowers/plans/2026-12-11-p2b0-critical-hardening.md)，5 个任务），
承接四个已核实缺陷：BF-DB-001（迁移不是原子的、无 checksum）、G36（DNS 校验与实际连接 TOCTOU）、
BF-ID-001（身份多键指向不同文章时静默取第一个）、BF-RUN-001（`crawl_runs` 行在抓取之后才写、中断后永久 `running`）。
Exit gate **G2-B0**：四个回归套件通过 + P0 探针 10/10 ABSENT + 变异验证 9/9 + SQLite 完整性与外键 +
“本阶段未新增迁移编号”自证（迁移目录仍只有 `0001_initial.sql`、`applied_versions() == [1]`、
唯一 schema 变化是 `schema_migrations.checksum`）+ 必需 CI 通过。

**状态：`G2-B0 PASS`**（2026-12-14，实测 HEAD `a7c18ca`；提交范围 `106b44f`..`a7c18ca`
＝ 四个修复 + 机器门，计划提交 `01371ba`）。机器输出
`docs/evidence/P2/critical-hardening-gate.md`（`bash scripts/verify_p2b0.sh`，逐项真实退出码，
末尾 `gate result: PASS`），结论与“这次门没有证明什么”在 `docs/evidence/P2/critical-hardening.md`
§「Gate G2-B0」。CI 项在该次采集里是 **NOT RUN**（无 Run ID，gotchas G43），不推断为绿。

**门禁规则仍然有效**：G2-B0 是 P2-B 正文提取的前置条件，现在它已 PASS —— P2-B Task 4 / 5 / 7
（Trafilatura 提取、降级链、`--extract`）可以开工；若将来 P2-B 的改动让上述任何一条自证失效
（例如新增了 `0002` 却没同步 `tests/test_p2b0_gate.py` 的期望集合），门禁结论也随之作废。

Exit gate **G2**（整个 Phase 2）：治理前后对照、历史数据零丢失、迁移幂等、身份/版本正确、中英文 FTS 通过、
Job 恢复、备份恢复、完整性。证据写入 `docs/evidence/P2/`。

**P2-B 现状（`p2b/knowledge-foundation`）**：Task 1–7 已完成（身份/版本/正文提取/legacy 导入，
`pytest -q` = 530 passed，迁移目录 `0001` + `0002`）；**Task 8（冻结评测集）刻意延后**——
本地库 207 篇文章全部来自 legacy Markdown 导入（无正文、无结构块、无语言标注），
而 Task 8 要求真实文章与人工标注，不允许造数据。承接动作是 P2-C Task 9 Step 6b
（详见 `docs/AGENT_HANDOFF.md` §7b 与 `docs/evidence/P2/knowledge-evaluation.md` §「P2-B 验收 4. 未完成」）。

证据（P2-A 已产出部分）：`docs/evidence/P2/repository-governance.md`（治理前后对照）、
`docs/evidence/P2/inventory-before.json`、`docs/evidence/P2/crawler-removal.json`。
P2-B.0 的证据：`docs/evidence/P2/critical-hardening.md`（四个缺陷的 RED→GREEN + §「Gate G2-B0」）与 `docs/evidence/P2/critical-hardening-gate.md`（机器输出）。
P2-B 的证据：`docs/evidence/P2/knowledge-evaluation.md`（Task 1–2 / 4–5 / 7 与 §「P2-B 验收」逐项实跑）、
`docs/evidence/P2/migration-report.md`（迁移 0002 与 legacy 导入真实计数）。
计划：`docs/superpowers/plans/`（强制顺序见其 `README.md`）。

## Phase 3 — LLM 情报流水线（未开始）

| 子阶段 | 范围 | 状态 |
|--------|------|------|
| P3-A | LLM Provider 抽象、配置、Prompt 安全、真实连通性证据 | 未开始 |
| P3-B | 情报流水线与简报（确定性证据门 + Reviewer） | 未开始 |
| P3-C | FastAPI + Jobs API + SSE（`blogfeeds serve` 在这一阶段才有） | 未开始 |
| P3-D | Web Workspace + 设计系统 + 18 项浏览器 E2E | 未开始 |

Exit gate **G3**：真实 iagent/standard 调用、证据可追溯、中文 Brief、API 契约、浏览器 E2E、
无 secret 泄漏。若真实 LLM 不可用，判 **NOT COMPLETE** 并标注 `REAL_LLM_TEST_NOT_RUN`，
不用假数据充数。证据写入 `docs/evidence/P3/`。

## 现在明确**没有**的东西

| 能力 | 现状 | 归属 |
|------|------|------|
| LLM 摘要 / 简报生成 | 不存在（只有确定性 Markdown 产物） | P3-B |
| HTTP API / `blogfeeds serve` | 不存在 | P3-C |
| Web UI | 不存在（无 `web/` 目录） | P3-D |
| 全文检索（FTS5） | 不存在（只有 SQLite 结构化查询） | P2-C |
| Job Queue / 后台 worker | 不存在（`fetch` 是前台一次性进程） | P2-C |
| 正文提取（Trafilatura） | 已可运行（`feed.py extract --pending/--article`、`fetch --extract`），按等级 L0–L3 分级；**真实网页上的抽取质量未测量**（NOT RUN） | 能力归 P2-B（已完成）；真实度量与冻结评测集归 P2-C Task 9 Step 6/6b |
| `rsshub` fetcher | 占位实现：`is_available()` 返回 `False`，链路里被跳过 | **无计划归属**（只保留占位，不承诺实现） |
| `html_parse` fetcher | 占位实现：同上 | **无计划归属**（只保留占位，不承诺实现） |
| 多用户 / 鉴权 / 移动端 | 明确不做 | — |

规格：`docs/superpowers/specs/2026-12-11-p2-p3-design.md`；计划与强制顺序：
`docs/superpowers/plans/README.md`。
CLI / API 的**权威清单**与“需求章节 → 归属计划+任务”的登记表在同一份 spec 的 §3.3
（哪些做、哪些显式不做，以及为什么）。
