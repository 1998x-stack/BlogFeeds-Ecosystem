# PR 2 / 4 — build: 工程基线（打包/配置/日志/退出码/原子写/测试）

| 项 | 值 |
|---|---|
| 分支 | `p0/baseline`（基于 `p0/security`） |
| 提交 | `999ec23` |
| 基线 SHA | `811a86a5b405a0810f44086cf605667536e1c4d3` |
| 依赖前置 | PR 1（`659ba3f`） |
| 建议改动量 | 约 30 个文件新增/迁移，+≈3.1k / −≈600 |

## 问题与根因

| 缺陷 | 现象 | 根因 |
|---|---|---|
| D1 | `python3 feed.py` 立刻 `TypeError: DirectFetcher.__init__() missing 1 required positional argument: 'session'` | 同步接口 + 注入式依赖，`_build_chain` 用 `cls()` 构造 |
| D2 | 没有任何代码创建/关闭 `ClientSession`；且 aiohttp≥3.9 在同步上下文无法构造 session | 同上：接口同步，但实现必须异步 |
| D3 | `--date 2026-01-01` 却写出 `summary_2026-12-11.md`，同时生成空的 `combined_raw_2026-01-01.md` | 模块级 `TODAY = datetime.now(...)` 在**导入时**求值，作为 `_save_summary` 默认参数 |
| D4 | 未知参数/非法日期照常执行；`--chain nosuch` 以 exit 0 结束并**覆盖 `index.json`** | 手工扫 `sys.argv`，零校验，无写入保护 |
| D8 | `index.json` 声称 90 个信源有数据、883 条；实测 21/208 | `index.build(today)` 忽略入参，统计"最新一份 summary"；`generated_at` 取墙钟 |
| D9 | 同日重复执行 `index.json` 必变；写入非原子 | 无确定性模式；直接 `open(..., "w")` 覆盖 |

**共同根因**：原型"能跑就行"——无配置层、无参数校验、无状态模型、无写入保护、
无测试与工具链。

## 改动文件（按职责）

**新增工程脚手架**
* `pyproject.toml`（hatchling / ruff / mypy strict / pytest / coverage）
* `uv.lock`（58 个包，锁定）
* `feed.py` 改为兼容入口（保留 `python3 feed.py` 用法）

**新增包 `src/blogfeeds/`**
| 模块 | 职责 |
|------|------|
| `errors.py` | 异常层级 + 稳定退出码 0/2/3/4/5/6 + `exit_code_for(report)` |
| `log.py` | 结构化日志（text/json，stderr，配置快照脱敏） |
| `config.py` | `Settings.from_env()`、`ENV_VARS` 白名单、`Secret` 掩码类型 |
| `models.py` | `FeedEntry` / `SourceOutcome` / `RunReport`（PR 3 再扩展状态模型） |
| `storage.py` | `atomic_write_text()`（临时文件 + `os.replace`）、summary 渲染 |
| `fetcher.py` | `BaseFetcher`（**async**）、注册表、`build_chain`（统一构造签名）、链路名校验 |
| `fetchers/*` | `direct`（单 session）、`proxy_curl`、`node_rotate`（配置驱动）、两个占位 |
| `registry.py` | `index.md` 扫描（唯一 `SKIP_DIRS`）、OPML 解析与漂移检测 |
| `core.py` | `run_async()` / `run()`：单 session、`run_date` 贯穿、逐源串行 |
| `combined.py` | 只合并当天 summary；无数据不写 |
| `index.py` | 统计绑定 `run_date`；`schema_version`；确定性时间戳；无数据不写 |
| `cli.py` | argparse 严格解析、日期/fetcher 前置校验、退出码映射 |

**测试**
* `tests/conftest.py`（本地 HTTP server + 迷你仓库 + 真实 CLI 子进程）
* `tests/test_cli_contract.py`(22)、`test_config.py`(24)、`test_date_and_stats.py`(9)、
  `test_idempotency.py`(4)、`test_fetchers.py`(9)、`test_storage.py`(7)、
  `test_registry_inventory.py`(11)、`test_secrets.py`(5)

**证据脚本**
* `scripts/reproduce_p0.py`（10 项缺陷探针，可用同一脚本测基线/修复后）
* `scripts/mutation_check.py`（把修复改回缺陷，验证测试能抓住）

## Before / After 证据

```
# BEFORE (811a86a)  —— 见 docs/evidence/baseline-repro.md
D1 PRESENT  DirectFetcher.__init__() missing 1 required positional argument: 'session'
D3 PRESENT  summary=['summary_2026-12-11.md'] combined_empty=True
D4 PRESENT  --bogus-flag→exit 1; --date 无值→exit 1; --date 非法→exit 1; --chain nosuch→exit 0; 无效参数仍改写了 index.json
D8 PRESENT  run_date=None; 请求日条目数=5（期望 2）
D9 PRESENT  不一致产物: index.json
exit code: 1

# AFTER (999ec23)
D1 ABSENT   CHAIN_OK 2
D3 ABSENT   summary/combined 均为请求日期
D4 ABSENT   4 类无效参数均被拒绝
D8 ABSENT   统计已绑定请求日期
D9 ABSENT   两次执行字节一致
（D5/D6/D7 仍 PRESENT —— 属 PR 3 范围）
```

CLI 契约实测：
```
$ python feed.py --bogus            → exit 2（"用法错误: unrecognized arguments: --bogus"）
$ python feed.py --date not-a-date  → exit 2（"非法日期 'not-a-date'"）
$ python feed.py --chain nosuch     → exit 2（"未知 fetcher: nosuch（可用: direct, proxy_curl, …）"）
$ python feed.py --list-fetchers    → exit 0（5 个 fetcher，标注 available）
BLOG_FEEDS_LOG_LEVEL=LOUD python feed.py --list-sources → exit 3
```

## 回归测试

| 缺陷 | 测试 |
|------|------|
| D1 | `test_fetchers.py::test_every_registered_fetcher_shares_one_constructor_signature`、`test_build_chain_instantiates_without_extra_args` |
| D2 | `test_exactly_one_session_per_run_and_it_is_closed`（断言恰好 1 个 session 且 `closed is True`） |
| D3 | `test_date_and_stats.py::test_summary_file_uses_requested_date`、`test_combined_uses_requested_date_and_is_not_empty` |
| D4 | `test_cli_contract.py::test_invalid_arguments_exit_usage_error`(8 参数化)、`test_invalid_arguments_do_not_touch_artifacts` |
| D8 | `test_index_stats_are_bound_to_requested_date`、`test_index_records_zero_for_date_without_data` |
| D9 | `test_deterministic_index_bytes_are_stable`、`test_full_pipeline_is_idempotent` |
| 数据完整性 | `test_registry_inventory.py`（92 源 + 指纹） |

**红-绿证据**：`scripts/mutation_check.py` 对 D1/D2/D3/D4/D8/D9 各做一次变异，
全部 `FAIL → PASS`（见 `docs/evidence/mutation-check.md`）。

## 实际执行结果

| 命令 | 结果 |
|------|------|
| `ruff check .` | All checks passed! |
| `ruff format --check .` | 30 files already formatted |
| `mypy` | Success: no issues found in 19 source files |
| `pytest -q`（3.11.18） | **88 passed** |
| `pytest -q`（3.9.6） | **88 passed** |
| `scripts/reproduce_p0.py` | 基线 9 PRESENT → 本提交 6 项转 ABSENT |
| `scripts/mutation_check.py` | 6/6 捕获 |

## 安全影响

* 无新增凭据；配置全部经 `Settings`，`Secret` 保证日志不可泄漏。
* 原子写 + "空数据不覆盖"消除了历史产物被清空的风险（原实现 `--chain nosuch` 即可清空 `index.json`）。

## 已知限制

* D5/D6/D7 未修（PR 3）。
* 逐源串行（为确定性），并发留给 P1。
* `requirements.txt` 保留为遗留兼容文件。
* mypy 目标设为 3.10（新版 mypy 不再支持 3.9），3.9 兼容由 pytest 实际运行保证。

## 回滚策略

```bash
git revert 999ec23       # 恢复旧 src/ 结构与旧 CLI 行为
```
⚠️ 回滚会使 D1–D4/D8/D9 复现，并让后续 PR 3/4 失效。
若只想回滚打包而不回滚代码：`git revert 999ec23 -- pyproject.toml uv.lock`（不推荐，会破坏 CI）。
