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
| P2-B | 身份/版本完善、正文提取（Trafilatura + 降级链）、legacy Markdown 导入、冻结评测集 | 未开始 |
| P2-C | Job Queue、FTS5 检索、备份/恢复、基准、采集可靠性四项（熔断 / 连接超时 / `Retry-After` HTTP-date / raw 保留） | 未开始 |

Exit gate **G2**：治理前后对照、历史数据零丢失、迁移幂等、身份/版本正确、中英文 FTS 通过、
Job 恢复、备份恢复、完整性。证据写入 `docs/evidence/P2/`。

证据（P2-A 已产出部分）：`docs/evidence/P2/repository-governance.md`（治理前后对照）、
`docs/evidence/P2/inventory-before.json`、`docs/evidence/P2/crawler-removal.json`。
计划：`docs/superpowers/plans/`。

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
| 正文提取（Trafilatura） | 不存在（只存 Feed 摘要） | P2-B |
| `rsshub` fetcher | 占位实现：`is_available()` 返回 `False`，链路里被跳过 | **无计划归属**（只保留占位，不承诺实现） |
| `html_parse` fetcher | 占位实现：同上 | **无计划归属**（只保留占位，不承诺实现） |
| 多用户 / 鉴权 / 移动端 | 明确不做 | — |

规格：`docs/superpowers/specs/2026-12-11-p2-p3-design.md`；计划与强制顺序：
`docs/superpowers/plans/README.md`。
CLI / API 的**权威清单**与“需求章节 → 归属计划+任务”的登记表在同一份 spec 的 §3.3
（哪些做、哪些显式不做，以及为什么）。
