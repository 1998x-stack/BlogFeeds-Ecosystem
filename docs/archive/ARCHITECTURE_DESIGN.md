> **Historical only** — 不再作为当前实现规格。
> Original date: 2026-06-19。
> Superseded by: [`docs/ARCHITECTURE.md`](../ARCHITECTURE.md)（现行分层与依赖方向）。

# BlogFeeds-Ecosystem: File System Architecture Design

## 0. Modern Toolchain Standards

To ensure high performance and machine-friendly outputs for all automation scripts in this ecosystem, we adhere to the **[AI Era Toolchain Guide](tools/AI_ERA_TOOLCHAIN.md)**.

**Core Principles:**
- **Structured Output**: Prefer tools with native JSON support (e.g., `ripgrep --json`, `jc`) for reliable parsing.
- **Zero-Config Execution**: Use runtimes like `Bun` that support TypeScript natively without complex build steps.
- **Performance**: Utilize Rust/Zig-based alternatives (`fd`, `eza`, `zoxide`) for faster startup and execution.

---

## 1. Directory Structure

To support long-term storage of 92+ blogs with daily summaries, we will adopt a **Date-Centric** architecture. This structure is optimized for time-based retrieval (e.g., "What did I read on May 10th?") and efficient archiving.

```text
BlogFeeds-Ecosystem/
├── feeds.opml                  # Source of truth for blog URLs
├── index.json                  # Global metadata and quick-search index
├── ARCHITECTURE_DESIGN.md      # This document
├── backfill_crawler.py         # Historical data retrieval script
├── daily_brief_pipeline.py     # Daily summary generation script
└── archives/                   # Long-term storage
    ├── 2026/
    │   ├── 05-May/
    │   │   ├── 2026-05-10/
    │   │   │   ├── simonwillison.net.md
    │   │   │   ├── jeffgeerling.com.md
    │   │   │   └── ... (one file per active blog)
    │   │   └── 2026-05-11/
    │   │       └── ...
    │   └── 06-Jun/
    └── 2027/
```

### Naming Conventions
- **Year Folders:** `YYYY` (e.g., `2026`)
- **Month Folders:** `MM-MonthName` (e.g., `05-May`) to improve human readability.
- **Day Folders:** `YYYY-MM-DD` (e.g., `2026-05-10`) to ensure chronological sorting.
- **Blog Files:** `{domain}.md` (e.g., `simonwillison.net.md`).

## 2. Index Design (`index.json`)

The `index.json` will evolve from a simple status report into a **Searchable Inverted Index**.

### Schema
```json
{
  "metadata": {
    "last_updated": "2026-05-10T12:00:00Z",
    "total_blogs_tracked": 92,
    "total_articles_indexed": 15420
  },
  "blogs": {
    "simonwillison.net": {
      "feed_url": "https://simonwillison.net/atom/everything/",
      "first_seen": "2026-05-01",
      "last_crawled": "2026-05-10",
      "total_entries": 120
    }
  },
  "article_index": {
    "https://simonwillison.net/2026/May/8/html/": {
      "title": "The Unreasonable Effectiveness of HTML",
      "published_date": "2026-05-08",
      "source": "simonwillison.net",
      "archived_path": "archives/2026/05-May/2026-05-08/simonwillison.net.md"
    }
  }
}
```

### Retrieval Strategy
- **Find by Date:** Navigate directly to `archives/YYYY/MM-Month/YYYY-MM-DD/`.
- **Find by Article:** Look up the URL in `article_index` to find its first appearance date and source.

## 3. Archiving Strategy

### Cross-Month/Year Handling
- The `backfill_crawler.py` script will automatically create the necessary year/month/day directories based on the `published` date found in the RSS feed.
- **Retention:** Old months can be compressed into `.tar.gz` if disk space becomes an issue, though Markdown files are highly compressible.

### Deduplication
- Before writing an entry to a daily file, the script will check if the `link` already exists in that day's file using a simple regex or string match.

## 4. Integration with Existing Pipeline

### Backfill Execution
Run the backfill script once to populate the `archives/` folder with historical data (typically 1-3 months per feed):
```bash
cd /Users/xieming/.openclaw/workspace/03-Projects/BlogFeeds-Ecosystem
nohup python3 backfill_crawler.py > backfill.log 2>&1 &
```

### Daily Automation (Cron)
To integrate this into your daily workflow, you can replace or augment your existing `update_crawlers.py` logic. 

**Example Crontab Entry:**
```cron
# Run daily crawl at 8:00 AM
0 8 * * * cd /Users/xieming/.openclaw/workspace/03-Projects/BlogFeeds-Ecosystem && python3 daily_brief_pipeline.py >> /var/log/blogfeeds.log 2>&1

# Rebuild index daily at 9:00 AM
0 9 * * * cd /Users/xieming/.openclaw/workspace/03-Projects/BlogFeeds-Ecosystem && python3 build_index.py >> /var/log/blogfeeds_index.log 2>&1
```

### Migration Note
The current system uses a `BlogName/Daily/` structure. The new architecture moves to `archives/YYYY/MM/DD/`. You should eventually migrate existing files or configure the new scripts to check both locations during the transition period.
