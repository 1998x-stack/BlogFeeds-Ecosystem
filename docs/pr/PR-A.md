# PR-A — 统一 Source Registry 与 URL 安全策略

| 项 | 值 |
|---|---|
| Branch | `p1-a/source-registry` |
| Commit | `66d9386` |
| Baseline SHA | `eaf22be9937f18480aeef16ff4fa193d51dcc69c`（父 `2263a36`） |
| 规模 | 10 files, +2337 |
| 类型 | Feature / Refactor |

## Scope

1. `config/sources.yaml` 成为**唯一权威**信源配置（92 源），OPML 降为导入/导出格式。
2. 领域模型 `FeedSource`（不可变）+ `SourceRegistry`（一次性汇总全部校验问题）。
3. 稳定信源身份 `source_id`：由名称派生，URL 变更不改变身份。
4. 历史资产迁移：`feeds.opml` + 92 个 `index.md` → `sources.yaml`，幂等、可 dry-run、冲突显式。
5. SSRF 防线 `url_policy.py`。

## Design Decision

* **不删除** OPML 与 `index.md`：它们是历史资产与交换格式，保留且交叉校验。
* 冲突不静默取舍：`antirez.com` 的 http/https 漂移作为**显式冲突**记录在迁移报告中，以 `index.md` 为准。
* `source_id` 从 name 派生而非从 URL：URL 会因为换域名而变，身份不应随 URL 漂移。
* IP 字面量在**静态阶段**就拒绝（导入配置时不需要 DNS 解析）。
* 测试放行私网只有两个显式入口（`allowed_hosts` / `--allow-private-networks`），**无环境变量开关**。

## Changed Files

```
新增 src/blogfeeds/url_policy.py       scheme/凭据/私网/元数据/长度策略
新增 src/blogfeeds/sources.py          FeedSource / SourceRegistry / derive_source_id
新增 src/blogfeeds/cli_sources.py      sources list|validate|export-opml|migrate --json
新增 config/sources.yaml               92 源
新增 scripts/migrate_sources.py        幂等迁移（--dry-run/--write/--opml-out/--json）
新增 tests/test_sources.py (48), tests/test_cli_sources.py (10)
修改 src/blogfeeds/cli.py              子命令注册；legacy 顶层参数保留
```

## Migration Impact

* `python3 scripts/migrate_sources.py --dry-run` → 报告（0 新增 / 0 删除 / 1 冲突）。
* `--write` 幂等：重复执行字节级不变（有测试）。
* `index.md` / `feeds.opml` / 92 个 `crawler.py` **全部保留**；92 源指纹由
  `tests/test_registry_inventory.py` 锁定（count=92, sha256=`c88f7e18…`）。

## Before / After Evidence

| 项 | Before | After |
|---|---|---|
| 信源事实来源 | OPML + 92 index.md 双写，已漂移 | 单一 `sources.yaml`，漂移被显式报告 |
| 信源校验 | 无（裸字符串） | 全部问题一次汇总 |
| SSRF | 无 | scheme/凭据/私网/IPv6/元数据/长度 |
| 测试 | 118 | **176** |

## Actual Test Results

```
pytest -q     → 176 passed（py3.11; py3.9 同）
feed.py sources validate --json  → ok, 92 sources
feed.py sources migrate --dry-run --json → 0 变更（幂等）
```

## Security Impact

新增出站 URL 安全边界，覆盖 Feed URL、OPML/配置导入、后续重定向（在 PR-B 逐跳生效）。

## Known Limitations

* DNS 校验是"解析后判定"，不做 TOCTOU 加固（连接时不再二次校验 IP）。
* `allowed_hosts` 是测试用精确放行，不做通配。

## Rollback Plan

```bash
git revert 66d9386   # sources.yaml 与 url_policy 一起回退；历史资产未改动，无数据损失
```
