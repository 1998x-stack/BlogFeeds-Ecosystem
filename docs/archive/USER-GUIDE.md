> **Historical only** — 不再作为当前实现规格。
> Original date: 2026-06-19。
> Superseded by: [`docs/DEVELOPMENT.md`](../DEVELOPMENT.md)（内容已并入该文档）。

# BlogFeeds-Ecosystem 用户手册

> 当前版本：v3.0（P0.5：ClashX 已移除；默认直连）
> 更新时间：P0.5
> 变更说明见 `docs/adr/ADR-001-remove-clashx.md`。

---

## 一、简介

每日抓取 92 个全球技术博客的 RSS，生成各博客摘要 → 合并 raw feed → 元数据索引。

### 你能得到什么

- **每日摘要**：每个博客的最近条目（默认上限 10 条）
- **合并 raw feed**：全部博客摘要合并为一个 Markdown 文件（可作为 AI 输入）
- **索引 JSON**：机器可读的元数据索引（统计口径绑定运行日期）
- **可插拔策略**：抓取方式自动链式尝试，最大化成功率

---

## 二、快速上手

### 2.1 首次使用

```bash
cd BlogFeeds-Ecosystem

# 安装依赖（推荐 uv，锁定版本）
uv sync --extra dev
# 或者：pip3 install -r requirements.txt

# 查看全部博客源
python3 feed.py --list-sources

# 查看可用的抓取策略
python3 feed.py --list-fetchers
```

### 2.2 每天运行

```bash
python3 feed.py
```

运行后生成：

```
{blog}/Daily/summary_{日期}.md     # 各博客摘要
combined_raw_{日期}.md             # 合并产物
index.json                         # 元数据索引
```

### 2.3 指定抓取策略

```bash
python3 feed.py --chain direct                 # 只直连（默认，最快）
python3 feed.py --chain direct,proxy_curl      # 直连失败后走 HTTP 代理补抓
```

### 2.4 回填指定日期

```bash
python3 feed.py --date 2026-06-13
```

> 注意：`--date` 只决定**文件写到哪一天**，抓到的仍是**当前** Feed 内容，不是"回到那天"。

### 2.5 只重建派生文件（不抓取）

```bash
python3 feed.py --build-raw --date 2026-06-19
```

---

## 三、抓取策略详解

系统采用**链式工厂模式**：按顺序尝试，一个成功就停止。

| 优先级 | 策略名 | 原理 | 说明 |
|--------|--------|------|------|
| 1 | `direct` | aiohttp 直连 | 默认首选；不需要任何代理软件 |
| 2 | `proxy_curl` | 子进程 curl，可选走 HTTP 代理 | 需要系统安装 `curl` |
| 3 | `rsshub` | RSSHub 桥接 | 预留，尚未实现（会被跳过） |
| 4 | `html_parse` | 解析首页 HTML 找 RSS | 预留，尚未实现（会被跳过） |

### 策略选择建议

| 你的场景 | 推荐 chain |
|----------|-----------|
| 海外 / VPS / 无封锁 | `direct`（默认） |
| 需要 HTTP 代理 | 设置 `BLOG_FEEDS_HTTP_PROXY`，用 `direct,proxy_curl` |
| 只想快速验证链路 | `--chain direct` |

### 关于代理

* 默认 **DIRECT**（直连），不依赖任何代理软件。
* 如需代理：`export BLOG_FEEDS_HTTP_PROXY=http://host:port`。
* 代理配置不含任何凭据；不在日志中输出认证信息；不修改系统全局网络状态；不切换节点。

---

## 四、已移除的能力（ClashX 节点轮换）

早期版本曾提供 `node_rotate` 策略：通过 ClashX REST API 自动切换代理节点。

**该能力已在 P0.5 整体移除**，原因与迁移路径见 `docs/adr/ADR-001-remove-clashx.md`。

```bash
# 旧用法（现在会得到明确的弃用提示，而不是静默失败）
python3 feed.py --chain node_rotate
# blogfeeds: 用法错误: 参数已废弃 —— node_rotate: node_rotate 已在 P0.5 移除...
```

替代方案：

1. 直接使用系统级代理（`HTTPS_PROXY` 环境变量对你的网络环境生效时，`direct` 也会走代理）。
2. 或显式设置 `BLOG_FEEDS_HTTP_PROXY` 并用 `proxy_curl`。

---

## 五、常见问题

### Q: 为什么很多源抓不到？

A: 这是网络环境的现实（部分境外站点在受限网络下不可达）。可选：
1. 设置 `BLOG_FEEDS_HTTP_PROXY` 使用 HTTP 代理；
2. 部署到境外 VPS 直连；
3. 自建 RSSHub（`rsshub` 策略实现后可用）。

失败原因会在日志与报告中明确分类（`http_error` / `timeout` / `network_error` /
`not_a_feed` / `malformed`），不会笼统地显示"失败"。

### Q: 如何判断某个源是真的失败，还是"今天没有新文章"？

* `EMPTY`（合法空 Feed）算**成功**，退出码 0；
* 具体原因看 `index.json` 的 `entries_on_date`，或日志中该源的 `detail`。

### Q: 如何添加新博客？

1. 建目录 `{域名}/`，写 `index.md`：

```markdown
# example.com

- **RSS URL**: https://example.com/feed.xml
- **Website**: https://example.com
```

2. 同步把该源加入 `feeds.opml`。
3. 跑 `python3 -m pytest tests/test_registry_inventory.py -q`，按提示更新信源指纹。

### Q: 为什么 `--chain node_rotate` 报"参数已废弃"？

见第四节。该策略已整体移除，不再存在任何节点切换逻辑。

---

## 六、退出码

| 码 | 含义 |
|----|------|
| 0 | 成功（含合法空 Feed） |
| 2 | 命令行用法错误 |
| 3 | 配置错误 |
| 4 | 部分信源失败 |
| 5 | 全部信源失败 |
| 6 | 内部错误 |

参数错误一定发生在任何写入之前，不会污染历史数据。
