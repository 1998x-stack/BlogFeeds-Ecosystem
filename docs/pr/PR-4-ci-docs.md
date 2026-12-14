# PR 4 / 4 — ci+docs: CI 门禁、文档体系与索引重建

| 项 | 值 |
|---|---|
| 分支 | `p0/ci-docs`（基于 `p0/contracts`） |
| 提交 | 见分支 HEAD |
| 基线 SHA | `811a86a5b405a0810f44086cf605667536e1c4d3` |
| 依赖前置 | PR 1、2、3 |
| 改动量 | 18 个文件（CI 1 + 文档 13 + 脚本 2 + 数据 2） |

## 问题与根因

1. **没有任何 CI**：质量完全依赖人工记忆；secret 扫描、lint、类型检查、测试都可能被跳过。
2. **没有文档体系**：设计意图只存在于历史对话与零散 md 中；`ARCHITECTURE_DESIGN.md`
   描述的 `archives/`、`backfill_crawler.py`、`daily_brief_pipeline.py` **均不存在**，
   新接手者会被误导。
3. **`index.json` 与数据不符**：声称 90 源有数据 / 883 条，实测 21 / 208（不可复现）。
4. **`.gitleaks.toml` 有两处误报**：类型注解 `clash_api_secret: Optional[Secret]`
   被当成凭据；`__pycache__/*.pyc` 被当作文本扫描。

## 改动文件

| 文件 | 改动 |
|------|------|
| `.github/workflows/ci.yml` | **新增**。6 个 job：`secret-scan`(gitleaks, fetch-depth 0) / `lint`(ruff, py3.9+3.11) / `typecheck`(mypy) / `test`(pytest 3.9+3.11+3.12 + coverage) / `cli-contract`(退出码断言) / `e2e-local-feed`(探针 + 变异 + 字节级复现 + 清单校验 + 工作树干净) |
| `.gitleaks.toml` | 规则改为**要求带引号**（消除类型注解误报）；allowlist 增加 `__pycache__`/`.pyc`/`.venv` |
| `scripts/verify_p0.sh` | **新增**。逐条执行验收命令并生成 `docs/evidence/gate-commands.md`（含真实退出码；支持 `--clean`） |
| `docs/PRD.md` | **新增**。目标/非目标/功能与非功能需求/验收标准 |
| `docs/ARCHITECTURE.md` | **新增**。分层与依赖方向、7 个关键设计决策、运行时序、扩展点、与历史代码关系 |
| `docs/DATA_MODEL.md` | **新增**。全部数据契约 + 信源指纹 + `index.json` 新旧 schema 差异 + 退出码 |
| `docs/ROADMAP.md` | **新增**。P0–P5 与 exit gate |
| `docs/phases/P0.md` | **新增**。Phase 0 交付报告：缺陷表、DoD 逐条核对、剩余风险 |
| `docs/AGENT_HANDOFF.md` | **新增**。五分钟上手、代码地图、9 条不可违反的约定、加信源流程、验证方法 |
| `docs/gotchas.md` | **新增**。21 条已知陷阱 |
| `docs/SECURITY_MODEL.md` | 补齐泄露处置与人工操作清单（PR 1 起草，本 PR 复核） |
| `docs/pr/PR-{1,2,3,4}-*.md` | **新增**。四个 PR 的完整描述与回滚方案 |
| `docs/evidence/*.md` | **新增**。baseline-repro / fixed-repro / mutation-check / gate-commands（脚本生成） |
| `docs/superpowers/specs/2026-12-11-*.md` | **新增**。设计决策记录 |
| `README.md` | 重写：快速开始、退出码、产出、配置表、开发命令、文档索引 |
| `index.json` | **重建**（92 blogs / 21 sources_with_data_on_date / 208 entries，确定性生成） |
| `index.json.bak-2026-06-19` | **归档**旧索引作为"不可复现"的证据，不删除 |
| `combined_raw_2026-06-19.md` | 由新代码重新生成（header 文案与来源数变化，数据来自未改动的 summary） |

## Before / After 证据

**索引可复现性**
```
# BEFORE：任何一次生成都不同，且与数据不符
$ python -c "...index.build('2026-12-11')" ; diff idx1 idx2
3c3
<     "generated_at": "2026-12-11T17:11:02+08:00",
>     "generated_at": "2026-12-11T17:11:05+08:00",
（且 metadata 声称 90/883，实际 21/208）

# AFTER：确定性模式两次生成逐字节一致，且与数据一致
$ BLOG_FEEDS_DETERMINISTIC=1 python feed.py --build-raw --date 2026-06-19   # ×2
$ cmp run1.json index.json && echo ok
ok
{"schema_version":1,"run_date":"2026-06-19","generated_at":"2026-06-19T00:00:00+08:00",
 "generated_at_source":"fixed","total_blogs":92,
 "sources_with_data_on_date":21,"total_entries_on_date":208}
```

**secret scanning 误报清理**
```
# BEFORE 规则（不要求引号）
$ gitleaks dir . --config .gitleaks.toml --exit-code 1
exit=1, leaks=2  （false positive: config.py:174 类型注解 + 一个 .pyc）

# AFTER
exit=0, leaks=0
# 且对基线仓库仍然报警（规则未被削弱）：
$ (in 811a86a worktree) gitleaks dir . --exit-code 1
exit=1, leaks=3
```

## 回归测试

本 PR 不新增业务测试，但新增**门禁**：
* `scripts/verify_p0.sh` 会跑全部 109 个测试 + 探针 + 变异 + gitleaks + 清单校验，
  任一条失败即整体非 0。
* CI 的 `e2e-local-feed` job 把同样的组合固化为门禁，并额外断言
  "构建不产生未跟踪改动"。

## 实际执行结果

`docs/evidence/gate-commands.md`（由 `bash scripts/verify_p0.sh --clean` 生成）：

> 本表下方的“全新环境安装 / 全新环境 pytest”两行**当时没有执行**（最初生成时未传 `--clean`，
> 文件 §1 写的是 `NOT RUN`）。2026-12-14 已在 P2-A HEAD 上补跑 `bash scripts/verify_p0.sh --clean`，
> 结论未变：两行均为 exit 0。证据以该文件 §1 的**命令与输出**为准，不以本表为准。

| 项 | 结果 |
|---|---|
| 全新虚拟环境安装（`uv sync --frozen`） | exit 0（2026-12-14 补跑确认） |
| 全新环境 pytest | exit 0 |
| ruff check / format --check | exit 0 |
| mypy (strict) | exit 0 |
| pytest（3.11 / 3.9） | exit 0 / exit 0 |
| CLI --help / --version / --list-fetchers | exit 0 |
| CLI 未知参数 / 非法日期 / 未知 fetcher | exit 2 / 2 / 2（期望 2） |
| 非法 LOG_LEVEL / 不存在的 BASE_DIR | exit 3 / 3（期望 3） |
| P0 缺陷探针 | exit 0（10/10 ABSENT） |
| 变异验证 | exit 0（9/9） |
| gitleaks | exit 0 |
| 信源清单指纹（92） | exit 0 |
| index.json 逐字节可复现 | exit 0 |
| **真实网络抓取** | **NOT RUN**（见限制） |

## 安全影响

* CI 增加 `secret-scan` job（含完整历史），泄露无法再悄悄进入主分支。
* 规则收紧后仍能抓住基线仓库的 3 处历史泄露（已对照验证），防止"为消警而削弱规则"。

## 已知限制

* **CI 未在 GitHub Actions 上实际执行过**（本环境未推送）。所有命令均在本地逐条跑过，
  但 YAML 解析、`gitleaks-action` 的许可证要求等只有在推上去后才能确认。
* **真实网络抓取未验证（NOT RUN）**：92 个真实站点的可达性、GFW 影响、
  `node_rotate` 实盘行为均未测试。
* `cli.py` 覆盖率显示 0%（CLI 走子进程测试，coverage 不跟踪子进程）。
* `node_rotate` 覆盖率 42%（需真实 ClashX）。

> 2026-12-14 补记：第一条已不成立——CI 已在 GitHub Actions 实跑并通过（run 49240886926，
> 10/10 job success；YAML 已被 Actions 解析，`gitleaks-action` 无需 `GITLEAKS_LICENSE`），
> 见 docs/evidence/ci-run.md。其余限制（含真实网络 NOT RUN）仍然成立。原文保留，以此补记为准。

## 回滚策略

```bash
git revert <PR4-sha>                    # 仅回滚 CI 与文档
git checkout 811a86a -- index.json      # 单独恢复旧索引（不推荐，会恢复不可复现的旧数据）
```
`index.json.bak-2026-06-19` 保留了旧索引，随时可对照或恢复。
