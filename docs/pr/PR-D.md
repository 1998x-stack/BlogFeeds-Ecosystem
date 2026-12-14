# PR-D — CLI 命令面、真实信源审计、基准与文档收敛

| 项 | 值 |
|---|---|
| Branch | `p1-d/cli-verify` |
| Commit | `032dd66` |
| Baseline SHA | `eaf22be9937f18480aeef16ff4fa193d51dcc69c`（父 `cffeea0`） |
| 规模 | 28 files, +4211 / −175 |
| 类型 | Feature + Docs + Evidence |

## Scope

`fetch / runs / articles / stats / doctor / export / sources health` 全部支持 `--json`；
真实 92 源审计；10 场景基准与故障注入；一键验收脚本；文档收敛。

## Design Decision

* **stdout 只输出机器可读 JSON，日志走 stderr**；退出码 `0/2/3/4/5/6` 由
  `errors.exit_code_for(report)` 统一派生（0 含 EMPTY）。
* 真实网络脚本（`live_audit.py`）**不进 CI**（第三方站点不可控），作为手动证据。
* `verify_p1.sh` 记录每条命令的**真实退出码**而非"看起来通过"。

## Changed Files

```
新增 src/blogfeeds/cli_fetch.py            fetch/runs/articles/stats/doctor/export/health
修改 src/blogfeeds/cli.py                  子命令注册
新增 tests/test_cli_fetch.py (11)
新增 scripts/live_audit.py                 真实 92 源审计 → JSON
新增 scripts/benchmark.py                  10 场景基准 + 故障注入 → JSON
新增 scripts/verify_p1.sh                  一键验收（26 项）
新增 docs/ACQUISITION_SPEC.md, docs/phases/P1.md
新增 docs/adr/ADR-002, ADR-003
新增 docs/evidence/{baseline.md,live-source-audit.json,live-source-audit.md,benchmark-results.json,regression-results.md}
修改 .github/workflows/ci.yml              新增 p1-contracts job；uv sync --locked
修改 .gitleaks.toml                        需求文档路径豁免（已核对为空占位符）
修改 docs/{ARCHITECTURE,DATA_MODEL,SECURITY_MODEL,ROADMAP,gotchas,AGENT_HANDOFF}.md, README
```

## Before / After Evidence（真实运行）

**真实 92 源审计**（`docs/evidence/live-source-audit.json`）

| 指标 | 值 |
|---|---|
| attempted / success | 92 / **76（82.6%）** |
| failed | 16（timeout 6, 连接错误 4, DNS 3, 404 2, malformed 1） |
| new_articles | **741** |
| duration / peak_concurrency | 77.0 s / 8 |
| integrity / foreign_keys | `ok` / `[]` |

**基准**（`docs/evidence/benchmark-results.json`）

| 场景 | 结果 |
|---|---|
| 200ms 延迟 × 40 源 | 串行 8.22 s → 并发 8 **1.05 s**（7.8×） |
| 30% / 50% / 100% 失败 | 28/12、20/20、0/40（真实失败，未被掩盖） |
| 预算中断（0.5 s） | 0.50 s 结束，40 CANCELLED |
| DB 事务失败 | `rolled_back`，integrity ok |
| raw 写入失败 | `raised_oserror`（显式失败） |
| fd 增长 | +9（非持续增长） |

## Actual Test Results

```
pytest -q                    → 300 passed（py3.11.18 与 py3.9.6 各一次）
ruff check / format --check  → All checks passed / 61 files already formatted
mypy                         → Success: no issues found in 36 source files
scripts/reproduce_p0.py      → 10/10 ABSENT, exit 0
scripts/mutation_check.py    → 9/9, exit 0
gitleaks dir .               → no leaks, exit 0
bash scripts/verify_p1.sh    → gate result: PASS（26/26 OK）
```

## Security Impact

* CI 新增 `p1-contracts` job：`sources validate`（生产策略）、DB 完整性、弃用退出码、SSRF 集成测试。
* `uv sync --locked`：锁定依赖，禁止隐式解析。
* `.gitleaks.toml` 的豁免是**路径级且带证据说明**，并有 `test_secrets.py` 守卫该文件不得被跟踪。

## Known Limitations

* **CI 未在 GitHub Actions 实跑**（未推送）→ 本地等价全绿，但 YAML 未经 Actions 解析。
* 真实网络审计不进入 CI。
* `elapsed_ms` 口径变更后，历史 JSON 与当前指标不可直接比较（已在 spec 中说明）。

> 2026-12-14 补记：第一条已不成立——CI 已在 GitHub Actions 实跑并通过（run 49240886926，
> 10/10 job success，含本 PR 新增的 `P1 契约` job），见 docs/evidence/ci-run.md。
> 其余两条（含“真实网络审计不进入 CI”）仍然成立。原文保留，以此补记为准。

## Rollback Plan

```bash
git revert 032dd66   # 仅移除 CLI/脚本/文档；采集与持久化能力保留
```
