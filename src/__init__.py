"""
BlogFeeds-Ecosystem — Pluggable RSS Feed Fetcher Framework.

Architecture:

    User-facing Scripts
    ┌─────────────────────────────────────────────┐
    │  feed.py       CLI entry point              │
    │  setup.py      One-time initialization       │
    │  update.py     Refresh index / crawlers      │
    └──────────┬──────────────────────────────────┘
               │ calls
    ┌──────────▼──────────────────────────────────┐
    │  src/                                       │
    │  ├── core.py          Pipeline orchestrator  │
    │  ├── fetcher.py       Fetcher interface      │
    │  ├── fetchers/                              │
    │  │   ├── direct.py        aiohttp direct     │
    │  │   ├── proxy_curl.py    curl + HTTP proxy  │
    │  │   ├── node_rotate.py   ClashX node rotate │
    │  │   ├── rsshub.py        RSSHub bridge      │
    │  │   └── html_parse.py    Fallback HTML      │
    │  ├── registry.py    Source registry (OPML)   │
    │  ├── index.py       Blog index management    │
    │  └── combined.py    combined_raw generation  │
    └──────────────────────────────────────────────┘

    Data Layer
    ┌──────────────────────────────────────────────┐
    │  {blog}/                                    │
    │  ├── index.md                       metadata │
    │  └── Daily/summary_{date}.md        results │
    ├── combined_raw_{date}.md                    │
    ├── index.json                                │
    └── feeds.opml                                │
    └──────────────────────────────────────────────┘
"""
