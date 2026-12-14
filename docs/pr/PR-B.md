# PR-B — 有界异步采集引擎（并发 / 重试 / 条件请求 / SSRF 逐跳）

| 项 | 值 |
|---|---|
| Branch | `p1-b/acquisition` |
| Commit | `40d4cbc` |
| Baseline SHA | `eaf22be9937f18480aeef16ff4fa193d51dcc69c`（父 `66d9386`） |
| 规模 | 14 files, +2407 / −11 |
| 类型 | Feature |
| ADR | [ADR-002](../adr/ADR-002-async-http-client.md) |

## Scope

把"逐源串行 + 无重试 + 无条件请求"替换为：单 session、有界并发、指数退避、
ETag/Last-Modified/304、16 态 `FetchStatus`、逐跳 SSRF 校验、整轮预算。

## Design Decision

* **一个客户端一个 session**（`async with` 保证关闭），`trust_env=False`，`DummyCookieJar`。
* **双层信号量**：全局 `max_concurrency`(8) + 每主机 `per_host_concurrency`(2)。
* **手动 follow 重定向**：每一跳重新执行 `UrlPolicy`（302→内网是最常见绕过）。
* **16 态 `FetchStatus`** 由唯一 `_classify()` 决定；`SUCCESS_STATUSES={OK,EMPTY,NOT_MODIFIED}`。
* **非法 Feed 不写 ETag**（否则下次 304，内容永久无法恢复）。
* 结果顺序 == 输入顺序；抖动随机源与时间来源可注入 → 并发下仍确定性。
* `elapsed_ms` 只算真实请求耗时，**不含**信号量排队。

## Changed Files

```
新增 src/blogfeeds/async_http.py    AsyncHttpClient（逐跳策略/大小上限/错误分类）
新增 src/blogfeeds/retry.py         RetryPolicy（瞬时错误/指数退避/Retry-After）
新增 src/blogfeeds/acquisition.py   AcquisitionService（并发门/预算/唯一判定/条件请求状态机）
新增 src/blogfeeds/normalize.py     ArticleCandidate（aware UTC、不伪造时间、URL 保守规范化）
新增 src/blogfeeds/state.py         SourceState / StateStore / InMemoryStateStore
新增 config/acquisition.yaml        并发/超时/重试/大小上限
新增 tests/acq_server.py            17 个真实 HTTP 端点（本地 server）
新增 tests/test_acquisition.py (37), tests/test_retry_and_normalize.py (49)
修改 src/blogfeeds/{models,feedparse}.py  状态扩展 / FeedEntry 富化 / DeprecationWarning 修复
```

## Migration Impact

* 无数据迁移；无破坏性接口变更（`FetchResult` 新字段全部有默认值）。
* 新增 `config/acquisition.yaml`；缺省时使用与文件一致的代码内默认值。

## Before / After Evidence

| 场景 | Before | After |
|---|---|---|
| 200ms 延迟 × 40 源 | 8.22 s（串行） | **1.05 s**（并发 8，7.8×） |
| 瞬时超时 | 直接失败 | 重试后成功；永久错误不浪费预算 |
| 304 | 无支持 | `NOT_MODIFIED`（成功），ETag 保留 |
| 302 → 127.0.0.1 | 自动跟随（SSRF） | `policy_blocked` |
| 5 MiB 压缩炸弹 | 无上限 | 解压后截断 → `policy_blocked` |
| 整轮超时 | 挂起 | 预算内 CANCELLED，0.50 s 结束 |
| 测试 | 176 | **262**（py3.11 + py3.9） |

## Actual Test Results

```
pytest -q  → 262 passed（py3.11.18 / py3.9.6 各一次）
ruff check / format --check / mypy → clean
tests/test_acquisition.py::test_single_session_per_run        → 1 session, closed
tests/test_acquisition.py::test_peak_concurrency_is_bounded   → peak <= 8
```

## Security Impact

* SSRF 防线在**每一跳重定向**生效；解压后大小上限；TLS 校验保持开启；不执行 Feed 内 HTML/JS。
* 仍不连接受 TLS 要求（自签站点会 `tls_error` 失败）——这是有意的。

## Known Limitations

| # | 限制 | 归属 |
|---|---|---|
| 1 | `connect_timeout_seconds` 未单独生效（aiohttp 单值总超时） | P2 |
| 2 | `Retry-After` 的 HTTP-date 形式未解析（按退避处理） | P2 |
| 3 | DNS 校验与连接之间存在理论 TOCTOU 窗口 | P2 |
| 4 | 无熔断：连续失败源每轮仍尝试 | P2 |

## Rollback Plan

```bash
git revert 40d4cbc   # 回到串行采集；SQLite 与 CLI 不受影响（PR-C/D 依赖其接口，需一并回退）
```
