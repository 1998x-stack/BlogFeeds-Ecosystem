# ACQUISITION_SPEC

> P1 采集引擎的行为规范。实现：`src/blogfeeds/acquisition/{service,async_http,feedparse,
> normalize,retry,state,fetcher}.py`、`src/blogfeeds/domain/url_policy.py`。
> 任何行为变更都必须先改本文件，再改代码与测试。

## 1. 组件与职责

| 组件 | 文件 | 唯一职责 |
|------|------|----------|
| `AcquisitionService` | `acquisition/service.py` | 并发编排、预算、单源重试循环、**唯一的响应→状态判定** |
| `AcquisitionPolicy` | `acquisition/service.py` | 并发/超时/重试/大小上限的强类型配置（`config/acquisition.yaml`） |
| `AsyncHttpClient` | `acquisition/async_http.py` | 单 session、逐跳 URL 校验、大小上限、错误分类、条件请求头 |
| `UrlPolicy` | `domain/url_policy.py` | scheme/凭据/私网/元数据地址判定（SSRF 防线） |
| `RetryPolicy` | `acquisition/retry.py` | 是否重试 + 退避时长（可注入随机源） |
| `feedparse` | `acquisition/feedparse.py` | Feed 解析与合法性判定（`FeedStatus` 唯一来源） |
| `normalize` | `acquisition/normalize.py` | `FeedEntry` → `ArticleCandidate`，URL/时间规范化 |
| `StateStore` | `acquisition/state.py` / `storage/sqlite_state.py` | ETag/Last-Modified/失败计数的持久化 |
| `IngestionRunner` | `application/fetch_service.py` | 采集 + 入库的编排（运行记录、尝试记录、增量写入） |

**禁止**：任何其他地方重新实现"成功/失败"判定，或跳过多带一层 `UrlPolicy` 直接发请求。

## 2. 状态机

```text
                     ┌── 2xx + 合法 Feed + ≥1 条目 ──► SUCCESS(ok)
                     ├── 2xx + 合法 Feed + 0 条目 ───► EMPTY_FEED（成功）
HTTP 响应 ───────────┤── 304 ────────────────────────► NOT_MODIFIED（成功）
                     ├── 2xx + bozo（严格模式）─────► MALFORMED（失败）
                     ├── 2xx + 非 Feed 内容 ────────► NOT_A_FEED（失败）
                     ├── 429 ───────────────────────► RATE_LIMITED（可重试）
                     └── 其它非 2xx ────────────────► HTTP_ERROR（4xx 不重试 / 5xx 可重试）
传输层 ───────────────────────────────────────────────► TIMEOUT / NETWORK_ERROR / TLS_ERROR
URL 策略 ─────────────────────────────────────────────► POLICY_BLOCKED（永不重试）
解析器自身异常 ───────────────────────────────────────► PARSE_ERROR（永不重试）
预算耗尽 / 中断 ──────────────────────────────────────► CANCELLED
```

`SUCCESS_STATUSES = {OK, EMPTY, NOT_MODIFIED}`，由 `tests/test_feed_validation.py`
锁定（改动需显式修改断言）。

## 3. 并发模型

| 参数 | 默认 | 语义 |
|------|------|------|
| `max_concurrency` | 8 | 全局在飞请求上限（信号量） |
| `per_host_concurrency` | 2 | 同一 host 在飞请求上限 |
| `run_timeout_seconds` | 180 | 整轮预算；超时取消未完成任务并标记 `CANCELLED` |
| `request_timeout_seconds` | 15 | 单请求超时（aiohttp `ClientTimeout.total`） |
| `max_redirects` | 5 | 手动 follow 的最大跳数 |
| `max_feed_bytes` | 5 MiB | **解压后**响应体上限 |

* 不使用无界 `asyncio.gather`：用 `asyncio.wait(timeout=budget)`，取消后逐个 `await`
  被取消的任务，确保信号量与 session 都被释放。
* 结果顺序 == 输入信源顺序（与完成先后无关）——这是确定性要求。
* 一个 `AsyncHttpClient` 只拥有 **一个** `aiohttp.ClientSession`，由 `async with` 关闭。
  `trust_env=False`（不隐式读取环境代理），`DummyCookieJar`（不跨请求保存 Cookie）。

## 4. 重试策略

* 可重试：`timeout`、`network_error`、`rate_limited`、`HTTP 5xx(500/502/503/504)`、`429`。
* **不可重试**：`4xx`（除 429）、`policy_blocked`、`parse_error`、`not_a_feed`、
  `malformed`、`tls_error`、`cancelled`。
* 退避：`delay = min(base * 2^(n-1), max_delay)`，叠加 `±jitter_ratio` 抖动
  （默认 ±30%，可注入 `random.Random(seed)` 实现确定性测试）。
* `Retry-After`（秒数形式）优先，且仍受 `max_delay` 封顶。
* 若剩余预算不足以下一次退避，立即返回当前失败，**不空转**。

## 5. 条件请求

```text
state = store.get(source_id)
request 带 If-None-Match(state.etag) / If-Modified-Since(state.last_modified)
  200 -> 解析 -> 成功入库后才 put(新 etag/last_modified/content_hash)
  304 -> put(只更新时间与 last_status="not_modified"，不动 etag)
  失败 -> put(失败计数 +1)，**绝不写新 etag**
```

**为什么要这么严格**：如果收到非法 Feed 却把它的 ETag 存下来，下次会一直 304，
内容永远无法恢复。

## 6. 安全边界（SSRF）

作用点：Feed URL、**每一跳重定向**、OPML/配置导入、文章 URL（后续）。

拒绝：

| 类别 | 例子 |
|------|------|
| 非 http/https | `file://`、`ftp:`、`data:`、`javascript:` |
| URL 内嵌凭据 | `https://user:pw@host/` |
| 私有网段 | `10/8`、`172.16/12`、`192.168/16` |
| 回环 | `127.0.0.0/8`、`::1` |
| 链路本地 / 元数据 | `169.254.169.254`、`metadata.google.internal` |
| IPv6 私有 / mapped | `fc00::/7`、`fe80::/10`、`::ffff:10.0.0.1` |
| 其它 | 多播、保留、未指定、超长 URL（>2048） |

* **DNS 多地址时任一私有即拒绝**（防 DNS rebinding）。
* IP 字面量在**静态阶段**即拒绝（导入配置时不需要 DNS）。
* 测试放行只有两种显式途径：`UrlPolicy(allowed_hosts={"127.0.0.1"})`（精确主机）
  或 CLI 的 `--allow-private-networks` + `BLOG_FEEDS_ENV=test`（双重开关，仅测试）。
  缺测试环境标记时该参数会被拒绝（退出码 2），详见 `docs/SECURITY.md` §4b。

## 7. 规范化规则

| 规则 | 说明 |
|------|------|
| 时间 | 只来自 Feed 的 `published`/`updated`；解析失败 → `None`；统一 aware UTC |
| 不伪造发布时间 | **禁止**用抓取时间冒充发布时间 |
| URL | 去 fragment、小写 scheme/host、去默认端口；**保留全部 query** |
| GUID | 只在同一信源内有意义；仅当它是 http(s) URL 时才可作 URL 兜底 |
| 身份 | 持久层按 `external_id → URL 别名 → canonical URL` 顺序解析；都不命中则新建 |
| 不按标题合并 | 标题只用于展示 |

## 8. 报告字段

`AcquisitionReport.as_dict()` 是 `fetch --json` 与 `live_audit.py` 的唯一数据源：
`configured/enabled/attempted/successful/not_modified/empty/failed/cancelled`
`new_articles/updated_articles/duration_seconds/peak_concurrency/failure_categories/source_results`。

每个 `source_results[i]` 含：`source_id/status/requested_url/final_url/http_status/
content_hash/content_type/elapsed_ms/attempt_count/entries/error_code/error_message`。

`elapsed_ms` **只统计实际请求耗时**，不含信号量排队时间（否则并发基准会被排队污染）。
