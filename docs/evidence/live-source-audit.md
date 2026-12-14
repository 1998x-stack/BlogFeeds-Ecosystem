# 真实信源审计（P1，92 源）

> 原始 JSON：`docs/evidence/live-source-audit.json`（由 `scripts/live_audit.py` 生成）
> 执行环境：本机 macOS（无代理软件），DIRECT 直连，并发 8、单请求超时 15s、轮次预算 300s
> （`scripts/live_audit.py` 的 `--run-timeout` 默认值；下面的命令未传该参数，所以生效的是 300s。
> 实测总耗时 77.0s，预算未实际生效）。

## 命令

```bash
python3 scripts/live_audit.py --json-out docs/evidence/live-source-audit.json
```

## 汇总（来自真实运行）

> ⚠️ **先读这条：`new_articles` 是截断后的下限，不是真实文章数。**
>
> 本次运行发生在 `2026-12-11T103117Z`（JSON 里 `baseline_sha = cffeea00`），**早于** `fac84f6`
> （2026-12-14）对 P1 缺陷 I2 的修复。修复前 `acquisition/service.py` 把**展示口径**
> `Settings.max_entries_per_summary`（默认 **10**）当成入库上限传给 `feedparse.classify`，
> 于是**每个源最多只入库前 10 条条目**；修复后入库用独立设置
> `AcquisitionPolicy.max_entries_per_feed`（默认 1000，`service.py:94`，调用点 `:526`）。
>
> 截断在 JSON 里留有硬证据：76 个成功源中 **70 个的 `entries_per_source` 恰好是 10**
> （其余为 9/8/6/5 条，16 个失败源为 0），`entries_per_source` 合计正好 741。
> 真实计数不会整齐堆在同一个值上——**撞在上限 = 上限生效**。所以下表的
> `new_articles` 以及 JSON 里所有**按条目**统计的量
> （`database.counts.articles` / `article_versions` / `article_observations`、
> `published_at_count`、`published_at_range`）都只代表“每源前 10 条”这一口径，
> 真实值应 ≥ 741，需按修复后口径重跑才能给出（步骤已落到
> `docs/superpowers/plans/2026-12-11-p2c-retrieval-reliability.md` **P2-C Task 9 Step 6**）。
>
> **不受影响、仍然有效的部分：** 76 成功 / 16 失败、`failure_categories`
> （6 `timeout` / 4 `ClientConnectorError` / 3 `dns_error` / 2 `http_404` / 1 `malformed`）、
> 覆盖率 76/92 = 82.6%、`latency_ms`、`raw_objects: 76` 全部是**按源**计数的一次传输层结论，
> 与单个源保留多少条目无关，截断不改变它们。**截断改变的是文章数，不是连通性与失败分布。**
>
> 本文件与 JSON 的**数字一律保持原样**（JSON 是 `scripts/live_audit.py` 的原样产物，不手改）：
> 上面这段是新增的注解，不是对历史记录的改写。

| 指标 | 值 |
|------|-----|
| configured / enabled | 92 / 92 |
| attempted | 92 |
| successful | 76 |
| not_modified | 0（首次运行，无历史 ETag） |
| empty | 0 |
| failed | 16 |
| cancelled | 0 |
| new_articles | 741（⚠️ **截断下限**：每源只入库前 10 条，真实值 ≥ 741，见上框） |
| updated_articles | 0 |
| duration | 77.0 s |
| peak_concurrency | 8 |
| DB integrity / FK | `ok` / `[]` |

失败分类（`failure_categories`）：

| 分类 | 数量 | 说明 |
|------|------|------|
| `timeout` | 6 | 15s 内未完成（多为被阻断或极慢站点） |
| `ClientConnectorError` | 4 | 连接被拒/重置 |
| `dns_error` | 3 | DNS 解析失败 |
| `http_404` | 2 | 源地址失效 |
| `malformed` | 1 | Feed 本身损坏（bozo） |

## 结论

* **覆盖率 76/92 = 82.6%**（DIRECT 无代理环境）。
* 未成功的 16 个源**全部保留在注册表中**，未为了"好看"而删除；状态可在
  `python3 feed.py sources health --json` 中逐源查看。
* 发布时间分布来自 Feed 真实字段（`published_at_range` 见 JSON），
  未出现“把抓取时间当发布时间”的记录。
* 已知限制：本机网络环境无法代表所有部署环境；有代理时覆盖率应更高（P2 复测）。
* 口径限制：`new_articles = 741` 是“每源前 10 条”的**截断下限**（见顶部警示），
  按修复后口径的完整重跑归 **P2-C Task 9 Step 6**。
