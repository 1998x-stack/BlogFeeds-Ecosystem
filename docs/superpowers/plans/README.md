# P2–P5 实施计划索引

> [产品规格](../../OPPORTUNITY_ENGINE_SPEC.md) / [PRD](../../PRD.md) / [新版实施计划](2026-12-15-p3-p5-opportunity-engine.md)。
> 基线 6dc76a4，G2 NOT COMPLETE。P2 工程约束仍见 [旧规格](../specs/2026-12-11-p2-p3-design.md)，产品范围/阶段/迁移以新规格和 DATA_MODEL §8 为准。

| 阶段 | 计划 | 任务及产出 |
|---|---|---|
| P2-A | [governance](2026-12-11-p2a-repository-governance.md) | 6；已完成 |
| P2-B.0 | [hardening](2026-12-11-p2b0-critical-hardening.md) | 5；G2-B0 PASS |
| P2-B | [knowledge](2026-12-11-p2b-knowledge-foundation.md) | 8；1–7 完成，8 延至 P2-C Task9 Step6b |
| P2-C | [retrieval](2026-12-11-p2c-retrieval-reliability.md) | 11；G2 待实现 |
| P3-A | [LLM](2026-12-11-p3a-llm-foundation.md) | 原5项，共享 Provider |
| P3-B | [旧 intelligence](2026-12-11-p3b-intelligence-pipeline.md) + 新计划 B1–B3 | 原8项共享基础、产品机会；Task8 评测并入 B3/D3 |
| P3-C | 新计划 C1–C3 | 开源资产、工程模式 |
| P3-D | [旧 API](2026-12-11-p3c-application-api.md) 原6项 + [旧 Web](2026-12-11-p3d-web-workspace.md) 原9项 + D1–D3 | API/SSE/机会首页/G3 |
| P4 | 新计划 R1–R3 | 引用追踪、主动搜索、反馈/G4 |
| P5 | 新计划 H1–H2 | 生产加固/G5 |

旧计划保留可复用技术步骤，不是第二套产品任务；冲突时新计划覆盖，不重复计算旧 Task8/G3。

## 强制顺序
P2-A → P2-B.0 → P2-B → P2-C → G2 → P3-A → P3-B → P3-C → P3-D → G3 → P4 → G4 → P5 → G5。
G2-B0 未 PASS 不得启用 P2-B HTML 提取。
P2-C Task1 → Task11 → Tasks2/3/4/5/6；Task10 在 Task9 Step6 前；真实92源与冻结集在最终 Task7 前；Task8 最后。0003 jobs、0004 snapshots、0005 FTS、0006 intelligence、0007 opportunities、0008 assets/patterns，[DATA_MODEL](../../DATA_MODEL.md) §8 为唯一权威。
G2 未 PASS 不开始 P3 功能。真实模型不可用时确定性测试照常，G3 NOT COMPLETE（REAL_LLM_TEST_NOT_RUN）。P4 外部研究不提前。
 
## 每个任务完成前
```bash
.venv/bin/ruff check . && .venv/bin/ruff format --check . && .venv/bin/mypy
.venv/bin/python -m pytest -q
.venv/bin/python scripts/reproduce_p0.py
.venv/bin/python scripts/mutation_check.py
gitleaks dir . --config .gitleaks.toml --redact --exit-code 1
```
前端额外 npm ci/lint/typecheck/test/build 与 Playwright；未执行标 NOT RUN。P2-B.0 门为 scripts/verify_p2b0.sh；不追改历史证据。相邻任务接口变化先改计划再实现，PR 描述记录理由，不降低门禁。
