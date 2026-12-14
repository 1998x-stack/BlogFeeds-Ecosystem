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

| 指标 | 值 |
|------|-----|
| configured / enabled | 92 / 92 |
| attempted | 92 |
| successful | 76 |
| not_modified | 0（首次运行，无历史 ETag） |
| empty | 0 |
| failed | 16 |
| cancelled | 0 |
| new_articles | 741 |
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
  未出现"把抓取时间当发布时间"的记录。
* 已知限制：本机网络环境无法代表所有部署环境；有代理时覆盖率应更高（P2 复测）。
