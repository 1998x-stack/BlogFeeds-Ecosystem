# P2 & P3 实施计划索引

> 规格：`docs/superpowers/specs/2026-12-11-p2-p3-design.md`
> 需求来源：`docs/rasks-p2-p3.prompt`
> 基线：`3908d6f`（P1 完成态）

## 计划文件

| 阶段 | 计划 | 任务数 | Gate | 主要产出 |
|------|------|--------|------|----------|
| P2-A | [repository-governance](2026-12-11-p2a-repository-governance.md) | 6 | — | `legacy/`、子包化、inventory 前后对照 |
| P2-B | [knowledge-foundation](2026-12-11-p2b-knowledge-foundation.md) | 8 | — | 身份/版本/正文提取/legacy 导入/冻结评测集 |
| P2-C | [retrieval-reliability](2026-12-11-p2c-retrieval-reliability.md) | 9 | **G2** | Job Queue、FTS5、备份、基准、采集可靠性四项 |
| P3-A | [llm-foundation](2026-12-11-p3a-llm-foundation.md) | 5 | — | iagent/standard Provider、Prompt 资源 |
| P3-B | [intelligence-pipeline](2026-12-11-p3b-intelligence-pipeline.md) | 8 | — | Triage/分析/证据/Brief |
| P3-C | [application-api](2026-12-11-p3c-application-api.md) | 6 | — | FastAPI、Jobs、SSE、API 安全 |
| P3-D | [web-workspace](2026-12-11-p3d-web-workspace.md) | 9 | **G3** | React 工作台、18 项 E2E |

合计 **51 个任务**，每个任务自带“写失败测试 → 跑 → 实现 → 跑 → 提交”闭环。

> 任务数变过：review 2026-12-14 给 P2-C 补了 Task 9（采集可靠性四项：熔断 /
> `connect_timeout_seconds` / `Retry-After` HTTP-date / raw 保留策略）——它们之前被 `docs/AGENT_HANDOFF.md` §7
> 判给 P2，但无任何计划承接。所以 50 → 51。

## 强制顺序

```text
P2-A → P2-B → P2-C → G2 → P3-A → P3-B → P3-C → P3-D → G3
```

* **G2 未 PASS 不得开始 P3 功能开发。**
* 真实模型不可用时，P3 的全部实现与确定性测试照常完成，但 G3 只能判
  **`G3 NOT COMPLETE`**（证据首行写 `REAL_LLM_TEST_NOT_RUN`）。

## 每个任务完成前必须满足

```bash
.venv/bin/ruff check . && .venv/bin/ruff format --check . && .venv/bin/mypy
.venv/bin/python -m pytest -q
.venv/bin/python scripts/reproduce_p0.py     # 10/10 ABSENT
.venv/bin/python scripts/mutation_check.py   # 9/9
gitleaks dir . --config .gitleaks.toml --redact --exit-code 1
```

前端任务额外：

```bash
cd web && npm run lint && npm run typecheck && npm run test && npm run build
```

## 不确定时怎么办

计划里每个任务的 **Interfaces** 块给出了相邻任务会依赖的精确签名。若实现中发现签名需要变化，
**先改计划文件再改代码**，并在 PR 描述中记录原因。不要把"计划与实现不一致"留到 Gate 时才暴露。
