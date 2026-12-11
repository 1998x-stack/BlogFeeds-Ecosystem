# ROADMAP

> 原则：**Better, not bigger.** 每个阶段都要有可验证的 exit gate；
> Gate 未通过不得进入下一阶段。

## Phase 0 — 工程基线（当前，已完成）

**目标**：让系统"可运行、可复现、可测试、可交接"。

交付物：
* 可复现构建（`pyproject.toml` + `uv.lock`）、强类型配置、显式异常与退出码
* Feed 状态模型 + 统一判定（`feedparse`）、原子写、结构化日志
* 109 个离线回归测试、缺陷探针、变异验证、CI（ruff/mypy/pytest/gitleaks）
* 9 个 P0 缺陷全部修复并有红-绿证据

Exit gate：见 `docs/phases/P0.md` §DoD 与 `docs/evidence/gate-commands.md`。

---

## Phase 1 — 抓取可靠性与并发（已完成）

> 交付记录见 `docs/phases/P1.md`；规范见 `docs/ACQUISITION_SPEC.md`。
> 实测：并发 8 下 200ms 延迟场景 7.8× 加速；真实 92 源覆盖率 76/92（DIRECT）。

**动机**：Phase 0 刻意串行（92 源串行 ≈ 分钟级），且没有重试/退避。

计划
1. 有界并发（`asyncio.Semaphore`），同时保证 `RunReport.outcomes` 顺序稳定。
2. 重试与退避：区分可重试（`timeout`/`network_error`/`5xx`）与不可重试（`4xx`/`not_a_feed`）。
3. `--dry-run` 与 `--limit N`，便于调试与低成本验证。
4. 每源独立超时 + 全局运行预算。
5. 真实网络冒烟：在有代理的环境跑全量，记录成功率基线（Phase 0 未执行，见 NOT RUN 项）。

Exit gate：并发模式下产物与串行模式**逐字节一致**；真实网络基线成功率被记录。

**P1 实际结果**：见 `docs/evidence/{live-source-audit,benchmark-results}.json`。
**遗留到 P2**：熔断/退避上限、raw 保留策略、正文抓取、Retry-After HTTP-date。

---

## Phase 2 / 3 的详细计划

规格：`docs/superpowers/specs/2026-12-11-p2-p3-design.md`
计划：`docs/superpowers/plans/`（P2-A/B/C + P3-A/B/C/D，共 50 个任务，带 Gate G2/G3）
需求原文：`docs/rasks-p2-p3.prompt`

## Phase 2 — 抓取能力补全

1. `rsshub` 实装（Cloudflare 站点）。
2. `html_parse` 实装（无 Feed 的站点，从 `<link rel=alternate>` 发现）。
3. Feed 去重（同一 URL 多次出现）与"新增条目"识别（对比前一日）。
4. 站点级配置（每源单独指定 fetcher 顺序/超时）。

Exit gate：至少 3 个原本失败的源被新策略救回，且有回归测试。

---

## Phase 3 — LLM Intelligence Pipeline

1. `Daily_Brief_{date}.md` 生成（基于 `combined_raw`）。
2. 提示词版本化、输出 schema 校验、成本上限与超时。
3. 缓存与幂等（同一 `combined_raw` 不重复付费）。

Exit gate：brief 生成可复现（固定输入 + 固定提示词 → 结构一致），成本有上限。

---

## Phase 4 — 存储演进（仅在 Phase 0–3 数据量证明必要时）

1. 引入 SQLite（`articles` / `fetches` / `runs`），Markdown 保留为导出格式。
2. 迁移脚本 + 双向校验（文件 ↔ DB 条数、URL 集合一致）。
3. `index.json` 由 DB 派生（保持 schema 兼容）。

**约束**：迁移前必须证明文件方案已到瓶颈（例如全量重建耗时 > 5 分钟）。

Exit gate：迁移脚本可重复执行、可回滚，且文件方案仍可产出同样的产物。

---

## Phase 5 — Web UI / API（暂不启动）

仅在 Phase 0–4 全部通过后评估。优先只读检索，不做多用户鉴权。

---

## 明确暂不做

* 多用户与权限模型
* 移动端
* 全文搜索索引（除非 Phase 4 的 DB 已经存在）
