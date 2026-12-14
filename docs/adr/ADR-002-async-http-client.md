# ADR-002: 采集层使用单一长生命周期 aiohttp session + 有界并发

* 状态：**Accepted**（P1-B）
* 基线：`eaf22be9937f18480aeef16ff4fa193d51dcc69c`
* 相关：`docs/ACQUISITION_SPEC.md`

## 背景

P0 的采集是"逐源串行 + 每源一次请求 + 无重试 + 无条件请求"。由此带来四个问题：

1. 92 个源串行抓取耗时与源数线性相关（真实环境 3 分钟以上）。
2. 瞬时失败（超时/5xx/429）直接记为失败，没有恢复机会。
3. 每次运行都全量拉取，对站点不友好，也浪费带宽。
4. 没有任何 SSRF 防护：URL 来自配置文件，重定向完全由 aiohttp 自动跟随。

## 决策

### 1. 一个客户端 = 一个 session
`AsyncHttpClient` 在 `async with` 内创建**恰好一个** `aiohttp.ClientSession`，
退出时保证关闭。理由：

* 连接复用（TLS 握手成本高）；
* 生命周期只有一处，可被测试断言（`test_single_session_per_run`）；
* 避免"每个请求新建 session/事件循环"导致 fd 泄漏。

### 2. 有界并发（全局 + 每主机）
`asyncio.Semaphore` 双层：`max_concurrency`（全局）与 `per_host_concurrency`（按 host）。
不使用无界 `gather`。理由：

* 对单个站点保持礼貌（默认每主机 2）；
* 峰值并发可观测（`report.peak_concurrency`），可被基准验证。

### 3. 手动 follow 重定向
禁用 aiohttp 自动重定向，改为循环 + **每一跳重新执行 URL 策略**。理由：

* 自动重定向无法逐跳做 SSRF 校验（302 → 内网是最典型的绕过手法）；
* 跳数上限与错误分类由我们自己控制（`too_many_redirects`）。

### 4. 失败分类而非布尔
引入 16 态 `FetchStatus`，由**一处** `_classify()` 决定。理由：

* 重试策略需要区分瞬时/永久（P0 的 `success: bool` 做不到）；
* 报告需要"为什么失败"，而不是"失败了"。

### 5. 输出确定性
结果顺序 == 输入顺序；抖动随机源可注入；时间来源可注入。理由：

* 并发下仍可做逐字节回归与稳定断言；
* 基准结果可重复。

## 备选方案（未采用）

| 方案 | 不采用的原因 |
|------|--------------|
| 保留串行 + 缩短超时 | 不解决根本吞吐问题；超时过短会误杀慢站点 |
| 无界 `gather` | 92 源同时打出去容易触发限流/封禁，且峰值不可控 |
| 第三方并发 HTTP 框架（httpx/aiometer） | 多一个依赖，且需要在框架内部再插 SSRF 校验，边界更模糊 |
| `trust_env=True`（读取环境代理） | 隐式走代理会让"直连失败"的诊断失真，且可能走到不受控代理 |

## 影响

| 方面 | 影响 |
|------|------|
| 吞吐 | 本地 200ms 延迟基准：串行 8.22s → 并发 8 为 1.05s（**7.8×**，实测） |
| 可靠性 | 瞬时错误自动恢复；永久错误不再浪费预算（`failure_30pct` 场景 12 个真实失败仍是 12） |
| 安全 | 补齐 SSRF/凭据/大小上限；逐跳校验 |
| 复杂度 | 引入 4 个新模块（http/retry/policy/normalize），但各自单一职责、可独立测试 |
| 资源 | 单 session + 信号量释放路径受测试与 fd 增长检查保护 |

## 验证

* `tests/test_acquisition.py`（37 例，真实 HTTP fixture）
* `tests/test_retry_and_normalize.py`（49 例）
* `scripts/benchmark.py` → `docs/evidence/benchmark-results.json`
* `tests/test_acquisition.py::test_single_session_per_run` 断言"1 个 session 且已关闭"
* `tests/test_acquisition.py::test_peak_concurrency_is_bounded` 断言峰值不超过配置
