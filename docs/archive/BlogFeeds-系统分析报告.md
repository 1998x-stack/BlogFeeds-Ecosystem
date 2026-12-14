> **Historical only** — 不再作为当前实现规格。
> Original date: 2026-06-19。
> Superseded by: [`docs/ARCHITECTURE.md`](../ARCHITECTURE.md) 与 [`docs/DATA_MODEL.md`](../DATA_MODEL.md)（文中统计的是迁移前根目录布局）。

# BlogFeeds-Ecosystem 系统性分析报告

> 生成于：2026-06-19 15:40 CST
> 项目路径：`~/.openclaw/workspace/03-Projects/BlogFeeds-Ecosystem`

---

## 一、全景图谱

### 1.1 数据规模

| 指标 | 数值 |
|------|------|
| 博客总数 | **92** 个 |
| 已生成 Daily_Brief | **17** 期（2026-05-10 ~ 2026-06-13） |
| 已生成 combined_raw | **19** 期（2026-05-10 ~ 2026-06-13） |
| 各博客 crawler.py | 92/92 ✅ |
| 各博客 index.md + RSS URL | 92/92 ✅ |
| index.json | 存在（含 92 个博客的 metadata） |
| feeds.opml | 存在（92 个 RSS feed） |

### 1.2 博客类型分布

| 类别 | 数量 | 示例 |
|------|------|------|
| 个人技术博客 | ~60+ | simonwillison.net, computer.rip, paulgraham.com |
| 安全/反欺诈 | ~5 | krebsonsecurity.com, troyhunt.com, derekthompson.org |
| Substack 独立写作 | ~4 | lcamtuf.substack.com, gwern.net, garymarcus.substack.com |
| 科技媒体/评论 | ~5 | daringfireball.net, pluralistic.net, tedium.co |
| 工程/架构 | ~10 | mitchellh.com, jeffgeerling.com, matduggan.com |
| 硬件/逆向 | ~5 | righto.com, rachelbythebay.com, oldvcr.blogspot.com |
| 设计/写作 | ~3 | refactoringenglish.com, blog.jim-nielsen.com |

### 1.3 协议分布

| 协议 | 数量 |
|------|------|
| HTTPS | 90 |
| HTTP（明文） | 2（antirez.com, aaronsw.com/pgessays） |
| RSS 格式 | ~79 |
| Atom 格式 | ~6 |
| Substack | 4 |

---

## 二、技术架构现状

### 2.1 目录结构

```
BlogFeeds-Ecosystem/
├── {blog_domain}/          # 92 个博客目录
│   ├── index.md            # RSS URL + 网站链接
│   ├── crawler.py          # 单博客爬虫（每个博客自身运行）
│   └── Daily/              # 日更摘要
│       ├── summary_2026-06-13.md
│       └── summary_2026-06-19.md
├── tools/                  # AI Era Toolchain 文档
├── Daily/                  # 旧归档（空）
├── archives/               # 旧设计稿中的长期存储（未使用）
├── daily_brief_pipeline.py # 主爬虫调度器（今日修复版）
├── setup_feeds.py          # 初始化工具（从 OPML 生成目录）
├── update_crawlers.py      # 批量更新 crawler.py 模板
├── build_index.py          # 生成 index.json
├── backfill_crawler.py     # 历史数据回填（已废弃，缺 aiohttp）
├── combined_raw_*.md       # 合并的 raw feed（17 期）
├── Daily_Brief_*.md        # LLM 生成的每日简报（17 期）
├── index.json              # 92 个博客的全局索引
├── feeds.opml              # 源 OPML（92 个 RSS URL）
└── ARCHITECTURE_DESIGN.md  # 架构设计文档
```

### 2.2 数据流

```
feeds.opml (92 RSS URLs)
    ↓ setup_feeds.py / update_crawlers.py
92 × {index.md, crawler.py}
    ↓ daily_brief_pipeline.py (今日修复)
92 × Daily/summary_{date}.md (当前: 42/92)
    ↓ (手动/外部 LLM 合并)
combined_raw_{date}.md
    ↓ (手动/外部 LLM 生成)
Daily_Brief_{date}.md
```

### 2.3 关键修复

今日完成：
- **Bug 1**: 异步串号——每个 task 返回 `(folder, content)` 元组，消除索引映射依赖
- **Bug 2**: 非博客目录——增加 `SKIP_DIRS = {'tools', 'Daily', 'archives', '07-Future', '__pycache__'}`
- **Bug 3**: 语法错误——`for...else` 结构修正
- **网络策略**: 直连优先 → curl+代理补抓失败项

---

## 三、可访问性分析

### 3.1 当前网络状态

| 状态 | 数量 | 占比 |
|------|------|------|
| ✅ 可访问（直连+代理） | **42** | 45.7% |
| ❌ 不可达（直连+代理均失败） | **50** | 54.3% |
| 其中：有历史数据 | 50 | 100% |
| 其中：完全无数据 | 0 | 0% |

### 3.2 失败原因分类

| 失败原因 | 数量 | 典型站点 |
|----------|------|----------|
| SSL/连接被 Reset | ~20 | simonwillison.net, computer.rip, pluralistic.net, daringfireball.net |
| DNS 解析失败/域名不通 | ~10 | rachelbythebay.com, chiark, antirez.com (HTTP) |
| 代理也无法穿透（Substack 等） | ~8 | lcamtuf.substack.com, garymarcus.substack.com, gwern.substack.com |
| Cloudflare/边缘安全拦截 | ~7 | krebsonsecurity.com, troyhunt.com, jeffgeerling.com |
| 其他超时/无响应 | ~5 | mjg59.dreamwidth.org, oldvcr.blogspot.com |

### 3.3 在 ClashX（比特云香港节点）下

- 代理对部分站有效（约 24 个额外成功）
- 但对很多站代理和直连效果相似——说明不是 GFW 而是服务端配置/Cloudflare 问题
- 子站成功率低于主站

---

## 四、主要问题清单

### 问题 1：50/92 的博客 RSS 不可达（最高优先级）

**表现**：直连和代理都无法拉通这些 RSS feed。这些站点包括大量知名博客（simonwillison.net, computer.rip 等），直接影响每日 coverage 从 100% 降到 45%。

**根因**：多种因素叠加——部分被 GFW 阻断，部分使用 Cloudflare 严格规则，部分 SSL 配置过时（rachelbythebay.com 的 TLS 协议版本不被现代 curl 接受），部分纯属国外小站无可用路由。

**解决方案矩阵**：

| 方案 | 预期成功率 | 成本 | 说明 |
|------|-----------|------|------|
| 转发代理（更换节点） | ~70-80% | 低 | 更换 ClashX 节点（如新加坡/日本专线） |
| curl_cffi / 浏览器模拟 | ~60-70% | 中 | 绕过 Cloudflare 等反爬 |
| 备用 RSS 源（如 RSS-Bridge） | ~80-90% | 高 | 自建 RSS 代理桥 |
| 直接爬取 HTML（feed 不可用时） | ~50% | 高 | 解析首页/存档页的 link 标签 |
| 接受 42/92 + 定期轮换 | 45% | 零 | 维持现状 |

**推荐短期方案**：更换 ClashX 代理节点（现在选的是"🏆 比特云"->手动选香港/新加坡专线），或者尝试不同策略组合。

### 问题 2：combined_raw 和 Daily_Brief 未自动化

**表现**：combined_raw_*.md 和 Daily_Brief_*.md 目前只有 17 期历史数据，完全没有"今天"（2026-06-19）的数据。且 pipeline 只产出各博客的 summary 文件，不负责后续合并和 LLM 摘要生成。

**根因**：daily_brief_pipeline.py 最初的 scope 只到抓取 RSS + 写 summary 文件。combined_raw 和 daily brief 的生成是手动/外部流程完成的（可能由 Claude/OpenClaw agent 每天执行）。

**解决方案**：
- 将全部流程集成到 pipeline 中：抓取 → 合并 combined_raw → 调用 LLM 生成 Daily_Brief
- 或保留现有 pipeline 产出 summary，在外部脚本中完成合并+生成

### 问题 3：backfill_crawler.py 已失效

**表现**：缺少 `aiohttp` 依赖，且 import 顺序错误（async before standard library）。项目没有 `requirements.txt` 或虚拟环境管理。

### 问题 4：无定时调度

**表现**：整个 pipeline 需要手动触发。没有 crontab / GitHub Actions / OpenClaw cron 定时运行。

### 问题 5：冗余的旧设计

**表现**：
- `archives/` 目录按设计稿是"长期存储"，但未被使用
- `Daily/` 根目录下的空文件夹
- 每个博客有自己的 `crawler.py`（7 种不同大小版本），但实际主调度器 `daily_brief_pipeline.py` 自己实现了抓取逻辑，不再调用它们
- `tools/` 目录只放了工具链指南文档

---

## 五、推荐路线图

### 短期（今天 ~ 本周末）

| 序号 | 任务 | 优先级 | 预估 | 说明 |
|------|------|--------|------|------|
| 1 | **生成今天的 combined_raw + Daily_Brief** | 🔴 最高 | 30min | 用现有 42 个成功抓取的数据生成，不接受空窗 |
| 2 | **修复 50 个不可达 RSS** | 🔴 高 | 2-3h | 尝试方案：更换代理节点、安装 curl_cffi |
| 3 | **替换 HTTP 源** | 🟡 中 | 10min | antirez.com (HTTP) → HTTPS 版 |
| 4 | **安装依赖管理** | 🟡 中 | 10min | 添加 `requirements.txt`，安装 `aiohttp` 等 |

### 中期（下周）

| 序号 | 任务 | 优先级 | 说明 |
|------|------|--------|------|
| 5 | **Pipeline 自动化：combined_raw + Daily_Brief** | 🔴 高 | 集成到 pipeline，每日自动生成 |
| 6 | **定时调度（cron / OpenClaw 定时任务）** | 🔴 高 | 每日 08:00 自动跑 |
| 7 | **清理冗余代码和目录** | 🟡 中 | 废弃 backfill_crawler.py，清理 archices/Daily |
| 8 | **失败 RSS 的 fallback 策略** | 🟡 中 | 备用抓取方案、网站 HTML 解析 |

### 长期（持续优化）

| 序号 | 任务 | 优先级 | 说明 |
|------|------|--------|------|
| 9 | **博客质量评估和淘汰机制** | 🟢 低 | 对长期不可达/零更新的源做清理 |
| 10 | **增量 topic 聚类（AI、安全、开源）** | 🟢 低 | 自动分类，生成分专题简报 |
| 11 | **多格式输出（邮件/Telegram/Feishu）** | 🟢 低 | 直接推送到你常用的平台 |
| 12 | **可视化数据面板** | 🟢 低 | 抓取覆盖率变化图、热词趋势 |

---

## 六、数据价值评估

### 6.1 内容覆盖质量

这 92 个博客的选择**质量极高**——涵盖了 tech/SaaS/AI/security/open source/retro 等多个领域的头部独立博主。`Daily_Brief` 如果覆盖完整，内容密度和深度远超大厂 AI 资讯产品（类似 every.to、stratechery 等）。

### 6.2 已产生的内容资产

- 17 期 Daily_Brief（多篇 30KB+），内容质量高
- 每期含：概览 → 核心专题（1-4个）→ 交叉印证 → 批判性观察
- 风格介于 Stratechery 和 AI newsletter 之间，有独立判断

### 6.3 瓶颈

**核心瓶颈是 RSS 可达性**——每天只有 42-51 个源可用，意味着约一半的高价值博客（simonwillison.net, computer.rip, krebsonsecurity.com）的信息会缺失。这直接限制了每日简报的内容覆盖面和信息密度。

解决网络可达性问题后，这个系统的内容质量可以再上一个数量级。

---

## 七、总结

| 维度 | 评分（1-5） | 备注 |
|------|------------|------|
| 博客选源质量 | ⭐⭐⭐⭐⭐ | 顶尖独立技术博客精选 |
| 代码质量 | ⭐⭐⭐ | 今日修复了两个 bug，但仍需进一步工程化 |
| 自动化程度 | ⭐⭐ | 依赖手动执行，combined_raw/简报生成未集成 |
| 网络可达性 | ⭐⭐ | 只有 45% 的源可每日抓取 |
| 内容产出质量 | ⭐⭐⭐⭐⭐ | Daily_Brief 内容质量极高 |
| 可维护性 | ⭐⭐⭐ | 冗余代码多，依赖管理缺失 |

**最优先做的两件事**：
1. 🔴 **修复 RSS 可达性**——更换 ClashX 节点后重跑，尝试 curl_cffi
2. 🔴 **生成 2026-06-19 的 combined_raw + Daily_Brief**——不让今天的数据空窗
