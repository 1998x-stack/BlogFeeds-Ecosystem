# BlogFeeds-Ecosystem

A pluggable RSS feed aggregation system that monitors **92+ independent tech blogs**, generates daily summaries, and produces a consolidated intelligence brief.

## Architecture

```
feed.py ──► src/fetchers/    (pluggable fetch strategies)
        │        │
        │        ├── direct.py      aiohttp direct (fastest)
        │        ├── proxy_curl.py  curl + HTTP proxy
        │        ├── node_rotate.py ClashX multi-node rotation
        │        ├── rsshub.py      RSSHub bridge (future)
        │        └── html_parse.py  HTML fallback (future)
        │
        └──► src/core.py      orchestration pipeline
         ──► src/combined.py  combined_raw generation
         ──► src/index.py     metadata index builder
         ──► src/registry.py  feed source registry
```

### Fetcher Chain

Fetchers run in priority order. If one fails, the next in chain takes over:

```
direct → proxy_curl → node_rotate → rsshub → html_parse
```

Each fetcher is a self-contained class registered via `@register_fetcher` decorator. Adding a new strategy is trivial:

```python
from src.fetcher import BaseFetcher, FetchResult, register_fetcher

@register_fetcher("my_fetcher")
class MyFetcher(BaseFetcher):
    def fetch(self, url: str) -> FetchResult:
        # ... your logic ...
        return FetchResult.ok(content, self.fetcher_name)
```

## Quick Start

```bash
# 1. Install dependencies
pip3 install -r requirements.txt

# 2. (Optional) List configured sources
python3 feed.py --list-sources

# 3. (Optional) List available fetchers
python3 feed.py --list-fetchers

# 4. Run full crawl
python3 feed.py

# 5. Run with custom fetcher chain
python3 feed.py --chain direct,proxy_curl

# 6. Run for a specific date (backfill)
python3 feed.py --date 2026-06-13

# 7. Only rebuild combined_raw + index (from existing summaries)
python3 feed.py --build-raw
```

## Data Model

### Source Directory

```
{blog_folder}/
├── index.md              # Feed metadata
│   # [Title]
│   # - **RSS URL**: https://...
│   # - **Website**: https://...
│
├── Daily/                # Daily summary files
│   ├── summary_2026-06-19.md
│   └── summary_2026-06-18.md
└── crawler.py            # Legacy (one per blog, no longer used by pipeline)
```

### Repository Root

```
BlogFeeds-Ecosystem/
├── feed.py               # Main CLI entry point
├── requirements.txt
├── README.md
├── USER-GUIDE.md
│
├── src/                  # Modular library
│   ├── core.py           # Orchestration
│   ├── registry.py       # Source discovery
│   ├── fetcher.py        # Fetcher interface
│   ├── combined.py       # Combined raw output
│   ├── index.py          # Metadata index
│   └── fetchers/         # Strategy implementations
│       ├── direct.py
│       ├── proxy_curl.py
│       └── node_rotate.py
│
├── feeds.opml            # Source of truth (92 feeds)
├── index.json            # Auto-generated metadata index
│
├── {blog}/               # 92 blog source directories
│
├── combined_raw_{date}.md  # Merged daily output
└── Daily_Brief_{date}.md   # LLM-generated briefing (separate step)
```

## Peer Dependencies

| Dependency | Version | Purpose |
|-----------|---------|---------|
| Python    | ≥ 3.9   | Runtime |
| aiohttp   | ≥ 3.9   | Async HTTP for direct fetcher |
| feedparser| ≥ 6.0   | RSS/Atom parser |
| curl-cffi | ≥ 0.13  | Browser-impersonation fetcher (future) |
| curl      | system  | Fallback via subprocess (proxy_curl, node_rotate) |
| ClashX    | ≥ 1.x   | Proxy with REST API (node_rotate fetcher) |

## Node Rotation (ClashX)

The `node_rotate` fetcher automatically switches ClashX proxy nodes across 6 regions. Configured via defaults stored in macOS:

```bash
defaults read com.west2online.ClashX apiPort     # → 49496
defaults read com.west2online.ClashX api-secret  # → ***
```

## Output Files

### `combined_raw_{date}.md`
Merged feed from all successful sources. Intended as LLM input for briefing generation.

### `Daily/summary_{date}.md` (per blog)
Top 10 entries from each successful feed, written to each blog's `Daily/` directory.

### `index.json`
Machine-readable metadata: source count, last update, entry counts per blog.

## Adding a New Fetcher

1. Create `src/fetchers/your_name.py`
2. Subclass `BaseFetcher`, implement `fetch(url) -> FetchResult`
3. Decorate with `@register_fetcher("your_name")`
4. Add to chain in `feed.py --chain your_name,...`

## Troubleshooting

| Symptom | Likely Cause | Fix |
|---------|-------------|-----|
| All feeds fail with SSL reset | Blocked by GFW | Use proxy_curl or node_rotate fetcher |
| ClashX node rotation not working | API port changed | Run `defaults read com.west2online.ClashX apiPort` |
| Some feeds always fail | Per-site blocking | Deploy RSSHub (docker) or accept as limitation |
| "No module named 'aiohttp'" | Missing deps | `pip3 install -r requirements.txt` |

## License

Internal tool. Not for redistribution.
