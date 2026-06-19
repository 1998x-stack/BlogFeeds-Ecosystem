# BlogFeeds-Ecosystem 用户手册

> 当前版本：v2.0（Pluggable Fetcher Factory）
> 更新时间：2026-06-19

---

## 一、简介

每日自动爬取 92 个全球顶尖技术博客的 RSS，生成各博客摘要 → 合并 raw feed → 生成中文科技深度观察日报。

### 你能得到什么

- **每日摘要**：每个博客的 top 10 最新文章
- **合并 raw feed**：全部博客的摘要合并为一个 Markdown 文件（可作为 AI 输入）
- **指数 JSON**：机器可读的元数据索引
- **可插拔策略**：5 种抓取方式自动链式尝试，最大化成功率

---

## 二、快速上手

### 2.1 首次使用

```bash
cd ~/.openclaw/workspace/03-Projects/BlogFeeds-Ecosystem

# 安装依赖（只需一次）
pip3 install -r requirements.txt

# 查看所有可用的博客源
python3 feed.py --list-sources

# 查看所有可用的抓取策略
python3 feed.py --list-fetchers
```

### 2.2 每天运行

```bash
# 一键跑完全流程（推荐）
python3 feed.py

# 运行后会自动生成：
# - 92 个博客各自的 Daily/summary_{今天日期}.md
# - combined_raw_{今天日期}.md
# - index.json（自动更新）
```

### 2.3 指定抓取策略

```bash
# 只用直连（最快但覆盖率低）
python3 feed.py --chain direct

# 直连 + 代理补抓（推荐日常配置）
python3 feed.py --chain direct,proxy_curl

# 完整链式尝试（最全但最慢）
python3 feed.py --chain direct,proxy_curl,node_rotate

# 只走 ClashX 节点轮换（境外不可达站点）
python3 feed.py --chain node_rotate
```

### 2.4 回填历史数据

```bash
python3 feed.py --date 2026-06-13
```

### 2.5 只重建合并文件（不重新抓取）

```bash
python3 feed.py --build-raw
```

---

## 三、抓取策略详解

系统采用 **链式工厂模式**。按优先级依次尝试，一个成功就停止。

| 优先级 | 策略名 | 原理 | 成功率 | 速度 |
|--------|--------|------|--------|------|
| 1 | `direct` | Python aiohttp 直连 | ~20%（取决于网络环境） | ⚡ 最快 |
| 2 | `proxy_curl` | curl + HTTP 代理 (127.0.0.1:7890) | ~25% | ⚡ 快 |
| 3 | `node_rotate` | ClashX API 切换 6 地区节点轮换 | ~15% | 🐢 慢 |
| 4 | `rsshub` | RSSHub 自建桥接（预留） | TODO | - |
| 5 | `html_parse` | 解析首页 HTML 找 RSS link（预留） | TODO | - |

### 策略选择建议

| 你的场景 | 推荐 chain |
|----------|-----------|
| 国内用户，有稳定代理 | `direct,proxy_curl` |
| 国内用户，有 ClashX | `direct,proxy_curl,node_rotate` |
| 海外/VPS | `direct` 即可达到 90%+ |
| 网络极差 | `node_rotate` 专治各种封锁 |

---

## 四、ClashX 节点轮换（进阶）

`node_rotate` 策略通过 ClashX 的 REST API 自动切换代理节点。

### 工作原理

1. 通过 `http://127.0.0.1:49496/proxies` 读取当前节点
2. 遍历新加坡、日本、美国、台湾、香港、韩国 6 个地区的节点
3. 每个节点切换后，用 curl + 代理尝试抓取

### 验证 ClashX API 是否可用

```bash
# 查看 API 端口
defaults read com.west2online.ClashX apiPort

# 查看 API Secret（用于认证）
defaults read com.west2online.ClashX api-secret

# 测试 API
curl -s http://127.0.0.1:49496/proxies/🏆%20比特云
```

### 节点配置

节点列表在 `src/fetchers/node_rotate.py` 的 `NODE_CANDIDATES` 中定义。可自行增删：

- **专线节点**（倍率3）：延迟更低但流量计费更高
- **普通节点**：适合日常抓取

---

## 五、常见问题

### Q: 为什么很多源抓不到？

A: 这是国内网络环境的现实。约 50% 的境外技术博客 RSS 被 GFW 阻断。解决方案：
1. 用 `proxy_curl`/`node_rotate` 策略（推荐）
2. 自建 RSSHub Docker
3. 部署到境外 VPS

### Q: 如何添加新博客？

1. 在 `feeds.opml` 中添加 `<outline>` 节点
2. 运行 `python3 setup_feeds.py` 自动创建目录和 index.md
3. 或者手动创建 `{文件夹}/index.md`：

```markdown
# 博客名

- **RSS URL**: https://example.com/feed.xml
- **Website**: https://example.com
```

### Q: 如何添加新的抓取策略？

1. 在 `src/fetchers/` 下创建新文件
2. 继承 `BaseFetcher` 并实现 `fetch(url) -> FetchResult`
3. 用 `@register_fetcher("name")` 注册
4. 在 `feed.py --chain` 中引用

完整示例见 `src/fetchers/direct.py`。

### Q: index.json 是干什么的？

机器可读的元数据索引，包含：
- 总博客数、今日成功数、总条目数
- 每个博客的文件总数、最新日期和条目数
- `combined_raw_{date}.md` 和 `Daily_Brief_{date}.md` 的生成信息

### Q: Daily_Brief 怎么生成？

`combined_raw_{date}.md` 是给 LLM 的输入材料。用一个示例 prompt：

```
以下是今日的 42 个科技博客合辑。请分析并生成一份中文深度科技观察日报，
格式请参考历史 Daily_Brief_{date}.md。格式包括：
- 🌍 全球科技深度观察日报
- 📊 今日概览
- 🔥 核心专题（2-4个）
- 📰 领域要闻
```

---

## 六、目录结构速查

```
BlogFeeds-Ecosystem/
├── feed.py              # 🚀 主入口（你只需要这个）
├── requirements.txt     # 依赖管理
├── README.md            # 英文文档
├── USER-GUIDE.md        # 本手册
│
├── src/                 # 核心代码（不用改）
├── feeds.opml           # 源列表（如需增删改这里）
├── index.json           # 自动生成的索引
│
├── {blog_name}/         # 博客数据目录
│   └── Daily/           # 每日摘要
│       └── summary_2026-06-19.md
│
├── combined_raw_*.md    # 合并 raw feed
└── Daily_Brief_*.md     # LLM 生成的日报
```

---

## 七、版本历史

| 版本 | 日期 | 说明 |
|------|------|------|
| v2.0 | 2026-06-19 | Pluggable Factory 重构：chain fetcher, CLI, README, USER-GUIDE |
| v1.1 | 2026-06-19 | Bug fix: async misalignment, SKIP_DIRS, syntax err |
| v1.0 | 2026-05-10 | Initial: 92 blogs, OPML-driven setup |
